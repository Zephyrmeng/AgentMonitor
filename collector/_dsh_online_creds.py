"""Read-only DeepSeek credential discovery for the official balance endpoint."""
from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path
import re
import stat

from collector.local_titles_dsh import resolve_dsh_dir
from collector.usage_online_creds import clean_token, official_https_host

DEEPSEEK_OFFICIAL_HOST = "api.deepseek.com"
DEEPSEEK_BALANCE_URL = f"https://{DEEPSEEK_OFFICIAL_HOST}/user/balance"
_DEEPSEEK_HOSTS = {DEEPSEEK_OFFICIAL_HOST}
_MAX_CRED_YAML_BYTES = 65536
_KEY_FIELD_NAMES = frozenset({"apikey", "api_key", "deepseek_api_key", "accesstoken", "access_token", "token"})
_URL_FIELD_NAMES = frozenset({"baseurl", "base_url", "apibase", "api_base", "deepseek_base_url", "deepseek_api_base", "endpoint"})


_FIELD = re.compile(r"""( *)(["']?)([\w.-]+)\2 *:(?: +|$)(.*)""")
_SCALAR = re.compile(r"""(?:"([^"\\]*)"|'([^']*)'|([\w./+~-][^\s]*(?: +[\w./+~-][^\s]*)*)) *(?:#.*)?""")


def _scan_dsh_yaml_fields(text: str) -> tuple[str | None, bool]:
    """Accept simple YAML block mappings. Ambiguous routes cannot authorize a request."""
    parents: list[tuple[int, str]] = []
    root_token = deepseek_token = None
    root_indent = None
    for line in text.splitlines():
        line = line.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if root_indent is None:
            if line == "---":
                continue
            root_indent = len(line) - len(line.lstrip(" "))
        field = _FIELD.fullmatch(line)
        if not field:
            # A simple scalar list (e.g. enabled features) cannot contain routing fields.
            entry = line.lstrip(" ")
            if (entry.startswith("- ") and parents and len(line) - len(entry) >= parents[-1][0]
                    and re.fullmatch(r"- [\w.-]+ *(?:#.*)?", entry)):
                continue
            return None, True
        indent, _, key, raw = field.groups()
        depth = len(indent)
        key = key.lower()
        while parents and depth <= parents[-1][0]:
            parents.pop()
        if depth < root_indent or (depth != root_indent and not parents):
            return None, True
        if not raw or raw.startswith("#"):
            if key in _URL_FIELD_NAMES:
                return None, True
            parents.append((depth, key))
            continue
        if raw in ("[]", "{}") and key not in _URL_FIELD_NAMES:
            continue
        scalar = _SCALAR.fullmatch(raw)
        if not scalar:
            return None, True
        value = next(v for v in scalar.groups() if v is not None)
        if key in _URL_FIELD_NAMES and value and not official_https_host(value, _DEEPSEEK_HOSTS):
            return None, True
        if key in _KEY_FIELD_NAMES:
            path = tuple(name for _, name in parents)
            if path in (("deepseek",), ("providers", "deepseek")):
                deepseek_token = deepseek_token or clean_token(value)
            elif not path:
                root_token = root_token or clean_token(value)
    return deepseek_token or root_token, False


def _read_yaml(path: Path, *, private: bool) -> tuple[str | None, bool]:
    """Distinguish absent files from rejected ones and validate the same fd that is read."""
    try:
        if path.is_symlink():
            return None, True
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_CRED_YAML_BYTES:
                return None, True
            if private and os.name == "posix" and hasattr(os, "getuid") and (
                st.st_uid != os.getuid() or st.st_mode & 0o077
            ):
                return None, True
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(_MAX_CRED_YAML_BYTES + 1)
            if len(raw) > _MAX_CRED_YAML_BYTES:
                return None, True
            return raw.decode("utf-8-sig"), False
        finally:
            os.close(fd)
    except FileNotFoundError:
        return None, False
    except (OSError, ValueError):
        return None, True


def discover_deepseek_credentials(
    *, dsh_dir: str | Path | None = None, env: Mapping[str, str] | None = None,
) -> dict | None:
    """Discover DeepSeek official API credentials read-only; blocks custom base URLs and non-0600 files."""
    eff_env = os.environ if env is None else env
    explicit_dir = dsh_dir is not None or "AGENT_MONITOR_DSH_DIR" in eff_env
    use_env_vars = (env is not None) or (not explicit_dir)

    for name in ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_BASE"):
        url = eff_env.get(name)
        if url and not official_https_host(url, _DEEPSEEK_HOSTS):
            return {"custom_base_url": True}

    base = resolve_dsh_dir(dsh_dir, env=eff_env)
    if base is None:
        return None

    file_token: str | None = None
    rejected_cred_file = False
    try:
        if base.is_symlink():
            return None
        if base.is_dir():
            base_res = base.resolve(strict=True)
            settings_text, unreadable = _read_yaml(base_res / "settings.yaml", private=False)
            if unreadable or (settings_text and _scan_dsh_yaml_fields(settings_text)[1]):
                return {"custom_base_url": True}

            cred_text, rejected_cred_file = _read_yaml(base_res / ".credentials.yaml", private=True)
            if cred_text:
                cand_token, custom_in_creds = _scan_dsh_yaml_fields(cred_text)
                if custom_in_creds:
                    return {"custom_base_url": True}
                file_token = cand_token
    except OSError:
        return None

    token = file_token
    if token is None and not rejected_cred_file and use_env_vars:
        token = clean_token(eff_env.get("DEEPSEEK_API_KEY"))

    if not token:
        return None
    return {"url": DEEPSEEK_BALANCE_URL, "token": token, "custom_base_url": False}
