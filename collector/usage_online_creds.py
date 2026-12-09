"""Read-only O_NOFOLLOW credential discovery for Phase 2 opt-in online quota probes.

Strictly read-only: never refreshes OAuth tokens, never writes or mutates any user credential file.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlparse
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 fallback
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

from collector.claude_statusline_bridge import parse_timestamp
from collector.usage_probe_common import no_symlink_between, resolve_single_dir

_MAX_CRED_BYTES = 65536
_KIMI_OVERSEAS_RE = re.compile(r"(?:^|[^a-z0-9])(?:ai|intl|international|global|overseas)(?:$|[^a-z0-9])", re.I)
_KIMI_NAMES = ("managed:kimi-code", "kimi-code", "kimi", "moonshot")
_KIMI_ENV_KEYS = ("KIMI_CODE_API_KEY", "KIMI_API_KEY", "MOONSHOT_API_KEY")
_KIMI_HOSTS = {"api.kimi.com", "api.kimi.ai", "api.moonshot.cn", "api.moonshot.ai"}
_ZCODE_OFFICIAL_HOSTS = {"api.z.ai", "z.ai", "open.bigmodel.cn", "bigmodel.cn", "chatglm.cn"}
_ZCODE_PROVIDERS = {"zcode", "zai", "z.ai", "bigmodel", "zhipu", "glm"}


def official_https_host(value: object, hosts: set[str]) -> str | None:
    if not isinstance(value, str) or not value or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    try:
        url = urlparse(value)
        if (url.scheme == "https" and url.hostname in hosts and url.username is None
                and url.port in (None, 443) and url.netloc.lower() in (url.hostname, f"{url.hostname}:443")):
            return url.hostname
    except ValueError:
        pass
    return None


def read_readonly_text(
    path: Path, *, base_resolved: Path | None = None, max_bytes: int = _MAX_CRED_BYTES,
) -> str | None:
    """Safely read a regular non-symlink UTF-8 file with O_NOFOLLOW."""
    try:
        if path.is_symlink():
            return None
        resolved = path.resolve(strict=True)
        if base_resolved is not None and (
            not resolved.is_relative_to(base_resolved) or not no_symlink_between(base_resolved, resolved)
        ):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
    except (OSError, ValueError):
        return None
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(max_bytes + 1)
    except OSError:
        return None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > max_bytes:
        return None
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def read_readonly_json(path: Path, *, base_resolved: Path | None = None) -> dict | None:
    text = read_readonly_text(path, base_resolved=base_resolved)
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def clean_token(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    tok = value.strip()
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    if not tok or len(tok) < 6 or any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in tok):
        return None
    return tok


_TOML_PART = r"""(?:[A-Za-z0-9_-]+|"[^"\\]+"|'[^']+')"""
_TOML_SECTION = re.compile(rf"\[ *({_TOML_PART}(?: *\. *{_TOML_PART})*) *\] *(?:#.*)?")
_TOML_ARRAY_SECTION = re.compile(rf"\[\[ *({_TOML_PART}(?: *\. *{_TOML_PART})*) *\]\] *(?:#.*)?")


def _scan_multiline_delim(line: str, delim: str) -> bool:
    """Return True if an unescaped closing triple-quote delimiter appears in line."""
    i, n = 0, len(line)
    while i < n:
        if delim == '"""' and line[i] == "\\":
            i += 2
            continue
        if line.startswith(delim, i):
            return True
        i += 1
    return False


def _fallback_kimi_providers(text: str) -> dict | None:
    """Read simple TOML tables on 3.10. Ambiguous syntax invalidates discovery."""
    providers: dict = {}
    current = None
    ml_delim: str | None = None
    for raw in text.split("\n"):
        line = raw.strip()
        if ml_delim is not None:
            if _scan_multiline_delim(line, ml_delim):
                ml_delim = None
            continue
        if not line or line.startswith("#"):
            continue
        array_section = _TOML_ARRAY_SECTION.fullmatch(line)
        section = array_section or _TOML_SECTION.fullmatch(line)
        if section:
            current = None
            path = [part[1:-1] if part[0] in ("'", '"') else part for part in re.findall(_TOML_PART, section[1])]
            if array_section:
                if path[0] == "providers":
                    return None
                continue
            if path[0] == "providers" and len(path) >= 3 and path[2] in ("base_url", "api_key", "api_key_env"):
                return None
            if path[0] == "providers" and len(path) == 2:
                name = path[1]
                if name in providers:
                    return None
                providers[name] = current = {}
            continue
        if current is None:
            if re.match(r"""^(?:"providers"|'providers'|providers)\s*(?:\.|=)""", line):
                return None
            # Fail closed on escaped first-segment quoted keys that could spell "providers".
            if re.match(r'^"[^"]*\\[^"]*"\s*(?:\.|=)', line):
                return None
            skip_part = r"""(?:[A-Za-z0-9_-]+|"(?:[^"\\]|\\.)*"|'[^']*')"""
            dotted = rf"{skip_part}(?:\s*\.\s*{skip_part})*"
            ml = re.match(rf'^{dotted}\s*=\s*("""|\'\'\')(.*)$', line)
            if ml:
                delim, rest = ml.group(1), ml.group(2)
                if not _scan_multiline_delim(rest, delim):
                    ml_delim = delim
                continue
            if re.match(rf'^{dotted}\s*=', line):
                continue
        assignment = re.fullmatch(
            r"""([\w-]+)\s*=\s*(?:"([^"\\]*)"|'([^']*)'|([\w.+:-]+))\s*(?:#.*)?""", line,
        )
        if not assignment:
            # Model capabilities and similar settings often use single-line arrays.
            array = re.fullmatch(r"([\w-]+)\s*=\s*(\[.*\])\s*(?:#.*)?", line)
            if not array or array[1] in ("api_key", "api_key_env", "base_url"):
                return None
            try:
                json.loads(array[2])
            except (ValueError, RecursionError):
                return None
            continue
        if current is not None:
            key, double, single, bare = assignment.groups()
            if key in current or (bare is not None and key in ("base_url", "api_key", "api_key_env")):
                return None
            current[key] = next(v for v in (double, single, bare) if v is not None)
    return None if ml_delim is not None else providers


def _kimi_credential(host: str, token: str) -> dict:
    if host in {"api.moonshot.cn", "api.moonshot.ai"}:
        return {"mode": "moonshot_balance", "url": f"https://{host}/v1/users/me/balance",
                "token": token, "unit": "$" if host.endswith(".ai") else "¥"}
    return {"mode": "coding", "url": f"https://{host}/coding/v1/usages", "token": token}


def _parse_kimi_config_toml(
    text: str, region_host: str, env: Mapping[str, str], rejected: set[str],
) -> dict[str, dict] | None:
    if tomllib is None:
        providers = _fallback_kimi_providers(text)
    else:
        try:
            providers = tomllib.loads(text).get("providers", {})
        except (ValueError, RecursionError):
            return None
    if not isinstance(providers, dict):
        return None
    configured = {}
    # Prefer canonical names. An alias must establish ownership via its own HTTPS URL.
    for name in sorted(providers, key=lambda n: _KIMI_NAMES.index(n) if n in _KIMI_NAMES else len(_KIMI_NAMES)):
        record = providers[name]
        if not isinstance(record, dict):
            continue
        host = official_https_host(record.get("base_url"), _KIMI_HOSTS)
        if "base_url" not in record and name in _KIMI_NAMES:
            host = "api.moonshot.cn" if name == "moonshot" else region_host
        key = clean_token(record.get("api_key"))
        env_name = record.get("api_key_env")
        env_name = env_name.strip() if isinstance(env_name, str) else ""
        if not host:
            # These values may also appear in a lower-priority default environment slot.
            if key:
                rejected.add(key)
            if env_name and (env_key := clean_token(env.get(env_name))):
                rejected.add(env_key)
            continue
        if not key and env_name:
            key = clean_token(env.get(env_name))
        if key:
            configured.setdefault(key, _kimi_credential(host, key))
    return configured


def discover_kimi_credentials(
    kimi_dir: str | Path | None = None,
    *,
    now=None,
    override_api_key: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict | None:
    """Discover read-only Kimi Code long-lived API key or OAuth token without mutating files.

    Priority: explicit override_api_key > KIMI_CODE_API_KEY / KIMI_API_KEY > config.toml key
    > unexpired OAuth token > MOONSHOT_API_KEY > {'idle_oauth_expired': True}.
    """
    eff_env = os.environ if env is None else env
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    explicit = kimi_dir is not None or "AGENT_MONITOR_KIMI_DIR" in eff_env
    use_env = (env is not None) or (not explicit)
    location = kimi_dir if kimi_dir is not None else eff_env.get("AGENT_MONITOR_KIMI_DIR")
    if location is None:
        location = eff_env.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code"
    base = Path(str(location).strip()).expanduser() if str(location).strip() else None
    dirs = [base] if (explicit or base is None) else [base, Path.home() / ".kimi"]

    default_region = None
    configured: dict[str, dict] = {}
    rejected: set[str] = set()
    oauth_credentials = []
    saw_expired_oauth = False

    for cand_dir in dirs:
        if cand_dir is None:
            continue
        try:
            if cand_dir.is_symlink():
                return None
            if not cand_dir.is_dir():
                continue
            base_res = cand_dir.resolve(strict=True)
        except OSError:
            continue

        reg_text = read_readonly_text(base_res / "region", base_resolved=base_res, max_bytes=256)
        region_host = "api.kimi.ai" if reg_text and _KIMI_OVERSEAS_RE.search(reg_text) else "api.kimi.com"
        default_region = default_region or region_host

        config_path = base_res / "config.toml"
        cfg_text = read_readonly_text(config_path, base_resolved=base_res)
        if cfg_text is not None:
            bindings = _parse_kimi_config_toml(cfg_text, region_host, eff_env, rejected)
            if bindings is None:
                return None
            for token, credential in bindings.items():
                configured.setdefault(token, credential)
        elif os.path.lexists(config_path):
            return None

        cred_dir = base_res / "credentials"
        if not cred_dir.is_symlink() and cred_dir.is_dir():
            for fname in ("kimi-code.json", "credentials.json", "oauth.json"):
                cred_obj = read_readonly_json(cred_dir / fname, base_resolved=base_res)
                if not cred_obj:
                    continue
                tok = clean_token(cred_obj.get("access_token") or cred_obj.get("api_key") or cred_obj.get("token"))
                if not tok:
                    continue
                exp_dt = parse_timestamp(cred_obj.get("expires_at"))
                if now_dt is not None and exp_dt is not None and exp_dt <= now_dt:
                    saw_expired_oauth = True
                    continue
                oauth_credentials.append(_kimi_credential(region_host, tok))

    region_host = default_region or "api.kimi.com"
    priority_keys = [clean_token(override_api_key)]
    if use_env:
        priority_keys.extend(clean_token(eff_env.get(name)) for name in _KIMI_ENV_KEYS[:2])
    for key in priority_keys:
        if key and key not in rejected:
            return configured.get(key) or _kimi_credential(region_host, key)
    for token, credential in configured.items():
        if token not in rejected:
            return credential
    for credential in oauth_credentials:
        if credential["token"] not in rejected:
            return credential

    moonshot = clean_token(eff_env.get("MOONSHOT_API_KEY")) if use_env else None
    if moonshot and moonshot not in rejected:
        return _kimi_credential(region_host if moonshot.startswith("sk-kimi-") else "api.moonshot.cn", moonshot)

    if saw_expired_oauth:
        return {"idle_oauth_expired": True}
    return None


def discover_qoder_credentials(qoder_dir: str | Path | list | tuple | None = None) -> dict | None:
    """Discover read-only Qoder token and regional endpoint (.qoder vs .qoder-cn)."""
    explicit = qoder_dir is not None or "AGENT_MONITOR_QODER_DIR" in os.environ
    env_tok = None if explicit else clean_token(
        os.environ.get("QODER_PERSONAL_ACCESS_TOKEN") or os.environ.get("QODER_ACCESS_TOKEN")
    )
    if isinstance(qoder_dir, (list, tuple)):
        bases = [Path(str(p).strip()).expanduser() for p in qoder_dir if str(p).strip()]
    elif explicit:
        single = resolve_single_dir(qoder_dir, "AGENT_MONITOR_QODER_DIR", ".qoder")
        bases = [single] if single is not None else []
    else:
        home = Path.home()
        bases = [home / ".qoder", home / ".qoder-cn"]

    for base in bases:
        if base is None:
            continue
        host = "api.qoder.com.cn" if "qoder-cn" in base.name.lower() else "api.qoder.com"
        try:
            if not base.is_dir() or base.is_symlink():
                continue
            base_res = base.resolve(strict=True)
        except OSError:
            continue
        for rel in ("auth.json", "credentials.json", ".credentials.json", "user.json", "config.json"):
            obj = read_readonly_json(base_res / rel, base_resolved=base_res)
            if not obj:
                continue
            if isinstance(obj.get("region"), str) and "cn" in obj["region"].lower():
                host = "api.qoder.com.cn"
            for key in ("personal_access_token", "access_token", "accessToken", "token", "api_key"):
                tok = clean_token(obj.get(key))
                if tok:
                    return {"url": f"https://{host}/api/v1/cloud/usage", "token": tok, "is_cn": host.endswith(".cn")}

    if env_tok:
        is_cn = bool(os.environ.get("QODERCN_CONFIG_DIR", "").strip())
        host = "api.qoder.com.cn" if is_cn else "api.qoder.com"
        return {"url": f"https://{host}/api/v1/cloud/usage", "token": env_tok, "is_cn": is_cn}
    return None


def _zcode_routing(config: dict) -> str | None:
    """Any custom route vetoes discovery, including secondary aliases and profiles."""
    pending = [config]
    host = ""
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
            continue
        if not isinstance(item, dict):
            continue
        for key, value in item.items():
            if key in ("base_url", "baseUrl", "endpoint", "apiBase") and value not in ("", None):
                parsed = official_https_host(value, _ZCODE_OFFICIAL_HOSTS)
                if not parsed:
                    return None
                if item is config:
                    host = "api.z.ai" if parsed in ("api.z.ai", "z.ai") else "open.bigmodel.cn"
            elif key in ("provider", "model_provider"):
                if not isinstance(value, str) or value.strip().lower() not in _ZCODE_PROVIDERS:
                    return None
                if item is config and not host and value.strip().lower() in ("zai", "z.ai"):
                    host = "api.z.ai"
            elif isinstance(value, (dict, list)):
                pending.append(value)
    return host


def discover_zcode_credentials(zcode_dir: str | Path | None = None) -> dict | None:
    """Discover ZCode GLM Coding Plan credentials; return {'is_byok': True} for third-party BYOK."""
    explicit = zcode_dir is not None or "AGENT_MONITOR_ZCODE_DIR" in os.environ
    has_storage_env = bool(os.environ.get("ZCODE_STORAGE_DIR", "").strip())
    if explicit or has_storage_env:
        base = resolve_single_dir(zcode_dir, "AGENT_MONITOR_ZCODE_DIR", ".zcode/cli", ("ZCODE_STORAGE_DIR",))
        bases = [base] if base is not None else []
    else:
        home = Path.home()
        bases = [home / ".zcode/cli", home / ".zcode"]
    host = None
    token = org_id = proj_id = None

    rel_candidates = (
        ("auth.json",), ("setting.json",), ("settings.json",), ("config.json",), ("credentials.json",),
        ("cli", "auth.json"), ("cli", "setting.json"), ("cli", "settings.json"),
        ("cli", "config.json"), ("cli", "credentials.json"),
    )
    for base in bases:
        try:
            if base.is_symlink():
                return {"is_byok": True}
            if not base.is_dir():
                continue
            base_res = base.resolve(strict=True)
            for rel_parts in rel_candidates:
                path = base_res.joinpath(*rel_parts)
                if path.parent.is_symlink():
                    return {"is_byok": True}
                try:
                    path.lstat()
                except FileNotFoundError:
                    continue
                obj = read_readonly_json(path, base_resolved=base_res)
                if obj is None:
                    return {"is_byok": True}
                routing = _zcode_routing(obj)
                if routing is None or (routing and host and routing != host):
                    return {"is_byok": True}
                host = routing or host
                for k in ("api_key", "apiKey", "access_token", "accessToken", "token", "glm_api_key"):
                    cand = clean_token(obj.get(k))
                    if cand and token is None:
                        token = cand
                org_id = org_id or clean_token(obj.get("organization") or obj.get("org_id"))
                proj_id = proj_id or clean_token(obj.get("project") or obj.get("project_id"))
        except (OSError, RecursionError):
            return {"is_byok": True}

    if token is None and not explicit:
        zai_tok = clean_token(os.environ.get("ZAI_API_KEY"))
        if zai_tok:
            token, host = zai_tok, "api.z.ai"
        else:
            bm_tok = clean_token(os.environ.get("ZHIPU_API_KEY") or os.environ.get("BIGMODEL_API_KEY"))
            if bm_tok:
                token, host = bm_tok, "open.bigmodel.cn"

    if not token:
        return None
    host = host or "open.bigmodel.cn"
    headers: dict[str, str] = {}
    if org_id:
        headers["bigmodel-organization"] = org_id
    if proj_id:
        headers["bigmodel-project"] = proj_id
    return {"is_byok": False, "url": f"https://{host}/api/monitor/usage/quota/limit", "token": token, "headers": headers}


def discover_deepseek_credentials(*, dsh_dir: str | Path | None = None, env=None) -> dict | None:
    from collector.usage_dsh_probe import discover_deepseek_credentials as _discover
    return _discover(dsh_dir=dsh_dir, env=env)
