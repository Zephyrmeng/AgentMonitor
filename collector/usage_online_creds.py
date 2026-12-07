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
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

from collector.claude_statusline_bridge import parse_timestamp
from collector.usage_probe_common import no_symlink_between, resolve_single_dir

_MAX_CRED_BYTES = 65536
_KIMI_OVERSEAS_RE = re.compile(r"(?:^|[^a-z0-9])(?:ai|intl|international|global|overseas)(?:$|[^a-z0-9])", re.I)
_ZCODE_OFFICIAL_HOSTS = ("api.z.ai", "z.ai", "open.bigmodel.cn", "bigmodel.cn", "chatglm.cn")
_THIRD_PARTY_BYOK_HINTS = (
    "openai.com", "anthropic.com", "openrouter.ai", "deepseek.com",
    "siliconflow", "together.xyz", "groq.com", "volces.com", "aliyuncs.com",
)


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
        fd = os.open(resolved, flags)
    except (OSError, ValueError):
        return None
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not (0 < st.st_size <= max_bytes):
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
    return raw.decode("utf-8-sig", errors="ignore")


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


def _parse_kimi_config_toml(text: str) -> tuple[str | None, str | None]:
    base_url = token = None
    if tomllib is not None:
        try:
            doc = tomllib.loads(text)
            providers = doc.get("providers") if isinstance(doc.get("providers"), dict) else {}
            for name in ("managed:kimi-code", "kimi-code", "kimi", "moonshot", *providers.keys()):
                p = providers.get(name)
                if not isinstance(p, dict):
                    continue
                b_url = p.get("base_url") if isinstance(p.get("base_url"), str) else None
                key = clean_token(p.get("api_key"))
                if not key and isinstance(p.get("api_key_env"), str):
                    key = clean_token(os.environ.get(p["api_key_env"].strip()))
                if key:
                    return b_url, key
                if b_url and base_url is None:
                    base_url = b_url
        except Exception:
            pass
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("base_url") and "=" in s and base_url is None:
            base_url = s.split("=", 1)[1].strip().strip("\"'")
        elif s.startswith("api_key") and "api_key_env" not in s and "=" in s and token is None:
            token = clean_token(s.split("=", 1)[1].strip().strip("\"'"))
    return base_url, token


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
    base = resolve_single_dir(kimi_dir, "AGENT_MONITOR_KIMI_DIR", ".kimi-code", ("KIMI_CODE_HOME",))
    dirs = [base] if (explicit or base is None) else [base, Path.home() / ".kimi"]

    region_host = "api.kimi.com"
    cfg_url = cfg_token = valid_oauth_tok = None
    saw_expired_oauth = False

    for cand_dir in dirs:
        if cand_dir is None:
            continue
        try:
            if not cand_dir.is_dir() or cand_dir.is_symlink():
                continue
            base_res = cand_dir.resolve(strict=True)
        except OSError:
            continue

        reg_text = read_readonly_text(base_res / "region", base_resolved=base_res, max_bytes=256)
        if reg_text and _KIMI_OVERSEAS_RE.search(reg_text):
            region_host = "api.kimi.ai"

        cfg_text = read_readonly_text(base_res / "config.toml", base_resolved=base_res)
        if cfg_text:
            u, t = _parse_kimi_config_toml(cfg_text)
            cfg_url = cfg_url or u
            cfg_token = cfg_token or t
            if cfg_url and "api.kimi.ai" in cfg_url:
                region_host = "api.kimi.ai"

        cred_dir = base_res / "credentials"
        if valid_oauth_tok is None and not cred_dir.is_symlink() and cred_dir.is_dir():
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
                valid_oauth_tok = tok
                break

    override_tok = clean_token(override_api_key)
    if override_tok:
        return {"mode": "coding", "url": f"https://{region_host}/coding/v1/usages", "token": override_tok}

    env_kimi_tok = (
        clean_token(eff_env.get("KIMI_CODE_API_KEY") or eff_env.get("KIMI_API_KEY"))
        if use_env
        else None
    )
    if env_kimi_tok:
        return {"mode": "coding", "url": f"https://{region_host}/coding/v1/usages", "token": env_kimi_tok}

    if cfg_token:
        if cfg_url and ("moonshot.cn" in cfg_url or "moonshot.ai" in cfg_url) and not cfg_token.startswith("sk-kimi-"):
            host = "api.moonshot.ai" if "moonshot.ai" in cfg_url else "api.moonshot.cn"
            unit = "$" if host == "api.moonshot.ai" else "¥"
            return {"mode": "moonshot_balance", "url": f"https://{host}/v1/users/me/balance", "token": cfg_token, "unit": unit}
        return {"mode": "coding", "url": f"https://{region_host}/coding/v1/usages", "token": cfg_token}

    if valid_oauth_tok:
        return {"mode": "coding", "url": f"https://{region_host}/coding/v1/usages", "token": valid_oauth_tok}

    env_ms_tok = clean_token(eff_env.get("MOONSHOT_API_KEY")) if use_env else None
    if env_ms_tok:
        if env_ms_tok.startswith("sk-kimi-") or (cfg_url and "coding" in cfg_url):
            return {"mode": "coding", "url": f"https://{region_host}/coding/v1/usages", "token": env_ms_tok}
        return {"mode": "moonshot_balance", "url": "https://api.moonshot.cn/v1/users/me/balance", "token": env_ms_tok, "unit": "¥"}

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
    host = "open.bigmodel.cn"
    token = org_id = proj_id = None

    rel_candidates = (
        ("auth.json",), ("setting.json",), ("settings.json",), ("config.json",), ("credentials.json",),
        ("cli", "auth.json"), ("cli", "setting.json"), ("cli", "settings.json"),
        ("cli", "config.json"), ("cli", "credentials.json"),
    )
    for base in bases:
        if token is not None:
            break
        try:
            if not base.is_dir() or base.is_symlink():
                continue
            base_res = base.resolve(strict=True)
            for rel_parts in rel_candidates:
                obj = read_readonly_json(base_res.joinpath(*rel_parts), base_resolved=base_res)
                if not obj:
                    continue
                b_url = str(obj.get("base_url") or obj.get("baseUrl") or obj.get("endpoint") or obj.get("apiBase") or "").lower()
                prov = str(obj.get("provider") or obj.get("model_provider") or "").lower()
                if any(hint in b_url or hint in prov for hint in _THIRD_PARTY_BYOK_HINTS) and not any(
                    h in b_url for h in _ZCODE_OFFICIAL_HOSTS
                ):
                    return {"is_byok": True}
                if "z.ai" in b_url or prov in ("zai", "z.ai"):
                    host = "api.z.ai"
                elif "bigmodel.cn" in b_url:
                    host = "open.bigmodel.cn"
                for k in ("api_key", "apiKey", "access_token", "accessToken", "token", "glm_api_key"):
                    cand = clean_token(obj.get(k))
                    if cand and token is None:
                        token = cand
                org_id = org_id or clean_token(obj.get("organization") or obj.get("org_id"))
                proj_id = proj_id or clean_token(obj.get("project") or obj.get("project_id"))
        except OSError:
            continue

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
    headers: dict[str, str] = {}
    if org_id:
        headers["bigmodel-organization"] = org_id
    if proj_id:
        headers["bigmodel-project"] = proj_id
    return {"is_byok": False, "url": f"https://{host}/api/monitor/usage/quota/limit", "token": token, "headers": headers}


def discover_deepseek_credentials(*, dsh_dir: str | Path | None = None, env=None) -> dict | None:
    from collector.usage_dsh_probe import discover_deepseek_credentials as _discover
    return _discover(dsh_dir=dsh_dir, env=env)
