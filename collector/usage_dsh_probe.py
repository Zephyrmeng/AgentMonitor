"""Read-only DeepSeek Harness local session_projcache token probe and opt-in /user/balance probe."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import time
import urllib.parse

from collector.claude_statusline_bridge import format_utc, parse_timestamp, resolve_claude_rate_limits_dirs
from collector.local_titles_dsh import (
    is_safe_dsh_session_id, parse_dsh_projcache_doc, read_dsh_projcache_file, resolve_dsh_dir,
)
from collector.redactor import sanitize_display_text
from collector.usage_online_creds import clean_token, read_readonly_text
from collector.usage_probe import resolve_local_day_bounds
from collector.usage_probe_common import MAX_COUNT, base_source_summary, no_symlink_between, nonneg_int, nonneg_number

DSH_SOURCE = "deepseek_harness"
DSH_BASELINE_FILENAME = "dsh_usage_baseline.json"
DEEPSEEK_OFFICIAL_HOST = "api.deepseek.com"
DEEPSEEK_BALANCE_URL = "https://api.deepseek.com/user/balance"

_MAX_BASELINE_BYTES = 524288
_MAX_BASELINE_SESSIONS = 512
_MAX_CRED_YAML_BYTES = 65536
_YAML_KV_RE = re.compile(r"^(?P<indent>[ \t]*)(?:-\s*)?(?P<key>[A-Za-z0-9_.-]+)\s*:\s*(?P<val>.*?)\s*$")
_OTHER_PROVIDERS = frozenset({
    "openai", "anthropic", "claude", "openrouter", "siliconflow", "moonshot",
    "kimi", "qwen", "dashscope", "zhipu", "bigmodel", "zai", "gemini", "google", "ollama",
})
_KEY_FIELD_NAMES = frozenset({"apikey", "api_key", "deepseek_api_key", "accesstoken", "access_token", "token"})
_URL_FIELD_NAMES = frozenset({"baseurl", "base_url", "apibase", "api_base", "deepseek_base_url", "endpoint"})


def _unquote_yaml_scalar(raw: str) -> str:
    val = raw.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1].strip()
    hash_idx = val.find(" #")
    if hash_idx != -1:
        val = val[:hash_idx].rstrip()
    return "" if val in ("null", "~", "{}", "[]") else val


def _is_non_official_base_url(raw_url: object) -> bool:
    if not isinstance(raw_url, str) or not raw_url.strip():
        return False
    text = raw_url.strip()
    candidate = text if "://" in text else f"https://{text}"
    try:
        parsed = urllib.parse.urlsplit(candidate)
    except ValueError:
        return True
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    return host != DEEPSEEK_OFFICIAL_HOST


def _scan_dsh_yaml_fields(text: str) -> tuple[str | None, bool]:
    """Extract DeepSeek API key and detect non-official base URLs without PyYAML."""
    section_stack: list[tuple[int, str]] = []
    deepseek_token: str | None = None
    root_token: str | None = None

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _YAML_KV_RE.match(raw_line)
        if not match:
            continue
        indent = len(match.group("indent").expandtabs(2))
        key_low = match.group("key").strip().lower()
        val_raw = match.group("val")

        while section_stack and indent <= section_stack[-1][0]:
            section_stack.pop()

        if not val_raw or val_raw.startswith("#"):
            section_stack.append((indent, key_low))
            continue

        scalar = _unquote_yaml_scalar(val_raw)
        if not scalar:
            continue

        ancestors = {sec for _, sec in section_stack}
        in_other_provider = bool(ancestors & _OTHER_PROVIDERS) and "deepseek" not in ancestors
        in_deepseek = "deepseek" in ancestors or key_low.startswith("deepseek")

        if key_low in _URL_FIELD_NAMES and not in_other_provider:
            if _is_non_official_base_url(scalar):
                return None, True

        if key_low in _KEY_FIELD_NAMES and not in_other_provider:
            tok = clean_token(scalar)
            if tok:
                if in_deepseek and deepseek_token is None:
                    deepseek_token = tok
                elif root_token is None:
                    root_token = tok

    return (deepseek_token or root_token), False


def _read_private_yaml_nofollow(path: Path, *, base_resolved: Path) -> tuple[str | None, bool]:
    """Read a strictly private (0600/0400, same-UID, regular non-symlink) YAML file on one fd."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None, False
    except OSError:
        return None, True
    try:
        if path.is_symlink():
            return None, True
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(base_resolved) or not no_symlink_between(base_resolved, resolved):
            return None, True
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(resolved, flags)
    except (OSError, ValueError):
        return None, True
    fh = None
    try:
        st = os.fstat(fd)
        posix_perm_invalid = (
            os.name == "posix"
            and hasattr(os, "getuid")
            and (st.st_uid != os.getuid() or (st.st_mode & 0o077) != 0)
        )
        if not stat.S_ISREG(st.st_mode) or posix_perm_invalid or not (0 < st.st_size <= _MAX_CRED_YAML_BYTES):
            return None, True
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(_MAX_CRED_YAML_BYTES + 1)
    except OSError:
        return None, True
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > _MAX_CRED_YAML_BYTES:
        return None, True
    return raw.decode("utf-8-sig", errors="ignore"), False


def _resolve_baseline_path(state_dir: str | Path | None, *, explicit_dsh_dir: bool) -> tuple[Path | None, bool]:
    """Return `(baseline_file_path, may_create_dir)` strictly inside AgentMonitor state_dir."""
    if state_dir is not None:
        raw = str(state_dir).strip()
        return ((Path(raw).expanduser() / DSH_BASELINE_FILENAME), True) if raw else (None, False)
    if "AGENT_MONITOR_STATE_DIR" in os.environ:
        raw = os.environ["AGENT_MONITOR_STATE_DIR"].strip()
        return ((Path(raw).expanduser() / DSH_BASELINE_FILENAME), True) if raw else (None, False)
    if explicit_dsh_dir:
        return None, False
    for cand_dir in resolve_claude_rate_limits_dirs(None):
        try:
            if cand_dir.is_dir() and not cand_dir.is_symlink():
                return cand_dir / DSH_BASELINE_FILENAME, False
        except OSError:
            continue
    return None, False


def _parse_tuple4(raw: object) -> tuple[int, int, int, int] | None:
    if not isinstance(raw, list) or len(raw) != 4:
        return None
    vals = [nonneg_int(x) for x in raw]
    if any(v is None for v in vals):
        return None
    return (vals[0], vals[1], vals[2], vals[3])  # type: ignore[return-value]


def _load_baseline_state(path: Path | None) -> tuple[str | None, dict[str, tuple[int, int, int, int]], dict[str, tuple[int, int, int, int]]]:
    if path is None:
        return None, {}, {}
    try:
        if path.is_symlink() or not path.exists():
            return None, {}, {}
        parent = path.parent
        if parent.is_symlink() or not parent.is_dir():
            return None, {}, {}
        parent_res = parent.resolve(strict=True)
        text = read_readonly_text(path, base_resolved=parent_res, max_bytes=_MAX_BASELINE_BYTES)
        if not text:
            return None, {}, {}
        obj = json.loads(text)
    except (OSError, ValueError):
        return None, {}, {}
    if not isinstance(obj, dict):
        return None, {}, {}
    cur_day = obj.get("current_day") if isinstance(obj.get("current_day"), str) else None
    baselines: dict[str, tuple[int, int, int, int]] = {}
    latest: dict[str, tuple[int, int, int, int]] = {}
    if isinstance(obj.get("baselines"), dict):
        for k, v in obj["baselines"].items():
            if isinstance(k, str) and (parsed := _parse_tuple4(v)) is not None:
                baselines[k] = parsed
    if isinstance(obj.get("latest_totals"), dict):
        for k, v in obj["latest_totals"].items():
            if isinstance(k, str) and (parsed := _parse_tuple4(v)) is not None:
                latest[k] = parsed
    return cur_day, baselines, latest


def _save_baseline_state(
    path: Path | None, *, may_create_dir: bool, day_key: str,
    baselines: dict[str, tuple[int, int, int, int]], latest: dict[str, tuple[int, int, int, int]],
) -> None:
    if path is None:
        return
    parent = path.parent
    try:
        if parent.is_symlink():
            return
        if not parent.exists():
            if not may_create_dir:
                return
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not parent.is_dir() or (path.exists() and path.is_symlink()):
            return
        trimmed_keys = list(latest.keys())[-_MAX_BASELINE_SESSIONS:]
        keep = set(trimmed_keys)
        payload = json.dumps({
            "version": 1, "current_day": day_key,
            "baselines": {k: list(v) for k, v in baselines.items() if k in keep or len(baselines) <= _MAX_BASELINE_SESSIONS},
            "latest_totals": {k: list(latest[k]) for k in trimmed_keys},
        }, separators=(",", ":")).encode("utf-8")
        tmp_path = parent / f".{DSH_BASELINE_FILENAME}.{secrets.token_hex(6)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp_path, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.replace(tmp_path, path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        return


def probe_deepseek_harness_local_usage(
    *, dsh_dir=None, state_dir=None, now=None, local_tz=None, time_budget: float = 0.12,
) -> dict | None:
    """Aggregate today's DeepSeek Harness token usage read-only from session_projcache."""
    if isinstance(time_budget, bool) or not isinstance(time_budget, (int, float)) or not math.isfinite(time_budget) or time_budget <= 0:
        return None
    bounds = resolve_local_day_bounds(now=now, local_tz=local_tz)
    if bounds is None:
        return None
    _, captured_at, day_start_ts, day_end_ts = bounds
    day_key = format_utc(datetime.fromtimestamp(day_start_ts, tz=timezone.utc)) or str(int(day_start_ts))

    base = resolve_dsh_dir(dsh_dir)
    if base is None:
        return None
    try:
        if not base.is_dir() or base.is_symlink():
            return None
        base_res = base.resolve(strict=True)
        sessions_dir = base_res / "storages" / "session_projcache" / "sessions"
        if not sessions_dir.is_dir() or sessions_dir.is_symlink() or not no_symlink_between(base_res, sessions_dir):
            return None
    except OSError:
        return None

    deadline = time.monotonic() + float(time_budget)
    use_mtime_prune = now is None
    candidates: list[tuple[float, str, Path]] = []
    try:
        with os.scandir(sessions_dir) as it:
            for entry in it:
                if time.monotonic() >= deadline:
                    break
                if entry.is_symlink() or not entry.name.endswith(".json"):
                    continue
                sid = entry.name[:-5]
                if not is_safe_dsh_session_id(sid):
                    continue
                try:
                    st = os.stat(entry.path, follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode) and (not use_mtime_prune or st.st_mtime >= (day_start_ts - 60.0)):
                    candidates.append((float(st.st_mtime), sid, Path(entry.path)))
    except OSError:
        return None

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)

    baseline_path, may_create = _resolve_baseline_path(
        state_dir, explicit_dsh_dir=(dsh_dir is not None or "AGENT_MONITOR_DSH_DIR" in os.environ),
    )
    old_day, loaded_baselines, loaded_latest = _load_baseline_state(baseline_path)
    if old_day == day_key:
        baselines = dict(loaded_baselines)
        latest = dict(loaded_latest)
    else:
        baselines = dict(loaded_latest)
        latest = dict(loaded_latest)
    orig_snapshot = (old_day, dict(loaded_baselines), dict(loaded_latest))

    today_in = today_cr = today_out = today_tot = 0
    has_today = False
    latest_obs_epoch: float | None = None

    for file_mtime, sid, file_path in candidates:
        if time.monotonic() >= deadline:
            break
        loaded = read_dsh_projcache_file(file_path, base_resolved=base_res)
        if loaded is None:
            continue
        doc, mtime = loaded
        proj = parse_dsh_projcache_doc(sid, doc, mtime=mtime)
        if proj.token_totals is None:
            continue
        cur = proj.token_totals
        sid_hash = hashlib.sha256(f"dsh:{sid}".encode("utf-8")).hexdigest()[:24]
        created_dt = parse_timestamp(proj.created_at_ms)
        prompt_dt = parse_timestamp(proj.last_prompt_at_ms)
        obs_epoch = prompt_dt.timestamp() if prompt_dt is not None else mtime

        created_today = created_dt is not None and (day_start_ts <= created_dt.timestamp() < day_end_ts)
        if created_today:
            baselines[sid_hash] = (0, 0, 0, 0)
            latest[sid_hash] = cur
            delta = cur
        else:
            if not (day_start_ts <= obs_epoch < day_end_ts):
                baselines.setdefault(sid_hash, cur)
                latest[sid_hash] = cur
                continue
            if sid_hash in baselines:
                b = baselines[sid_hash]
                if cur[3] >= b[3] and all(c >= p for c, p in zip(cur, b)):
                    delta = (cur[0] - b[0], cur[1] - b[1], cur[2] - b[2], cur[3] - b[3])
                else:
                    baselines[sid_hash] = cur
                    delta = cur
            else:
                baselines[sid_hash] = cur
                delta = (0, 0, 0, 0)
            latest[sid_hash] = cur

        if delta[3] > 0:
            has_today = True
            today_in = min(today_in + delta[0], MAX_COUNT)
            today_cr = min(today_cr + delta[1], MAX_COUNT)
            today_out = min(today_out + delta[2], MAX_COUNT)
            today_tot = min(today_tot + delta[3], MAX_COUNT)
            if latest_obs_epoch is None or obs_epoch > latest_obs_epoch:
                latest_obs_epoch = obs_epoch

    if (day_key, baselines, latest) != orig_snapshot:
        _save_baseline_state(
            baseline_path, may_create_dir=may_create, day_key=day_key, baselines=baselines, latest=latest,
        )

    if not has_today or today_tot <= 0:
        return None
    updated_iso = format_utc(datetime.fromtimestamp(latest_obs_epoch, tz=timezone.utc)) if latest_obs_epoch is not None else captured_at
    return base_source_summary(
        DSH_SOURCE, quota_kind="local_usage_only", quota_state="fresh", source_updated_at=updated_iso,
        today_total=today_tot, today_input=today_in, today_output=today_out, today_cached=today_cr,
    )


def discover_deepseek_credentials(
    *, dsh_dir: str | Path | None = None, env: Mapping[str, str] | None = None,
) -> dict | None:
    """Discover DeepSeek official API credentials read-only; blocks custom base URLs and non-0600 files."""
    eff_env = os.environ if env is None else env
    explicit_dir = dsh_dir is not None or "AGENT_MONITOR_DSH_DIR" in eff_env
    use_env_vars = (env is not None) or (not explicit_dir)

    if use_env_vars:
        for url_env in ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_BASE"):
            if _is_non_official_base_url(eff_env.get(url_env)):
                return {"custom_base_url": True}

    base = resolve_dsh_dir(dsh_dir, env=eff_env)
    if base is None:
        return None

    file_token: str | None = None
    rejected_cred_file = False
    try:
        if base.is_dir() and not base.is_symlink():
            base_res = base.resolve(strict=True)
            settings_text = read_readonly_text(
                base_res / "settings.yaml", base_resolved=base_res, max_bytes=_MAX_CRED_YAML_BYTES,
            )
            if settings_text:
                _, custom_in_settings = _scan_dsh_yaml_fields(settings_text)
                if custom_in_settings:
                    return {"custom_base_url": True}

            cred_text, rejected_cred_file = _read_private_yaml_nofollow(
                base_res / ".credentials.yaml", base_resolved=base_res,
            )
            if cred_text:
                cand_token, custom_in_creds = _scan_dsh_yaml_fields(cred_text)
                if custom_in_creds:
                    return {"custom_base_url": True}
                file_token = cand_token
    except OSError:
        pass

    token = file_token
    if token is None and not rejected_cred_file and use_env_vars:
        token = clean_token(eff_env.get("DEEPSEEK_API_KEY"))

    if not token:
        return None
    return {"url": DEEPSEEK_BALANCE_URL, "token": token, "custom_base_url": False}


def parse_deepseek_balance(data: dict, *, now=None) -> dict | None:
    """Parse DeepSeek official `GET /user/balance` response into a `balance_only` overlay."""
    if not isinstance(data, dict):
        return None
    infos = data.get("balance_infos")
    if not isinstance(infos, list) or not infos:
        return None
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        return None

    parsed_items: list[tuple[str, int | float]] = []
    for item in infos:
        if not isinstance(item, dict):
            continue
        bal = nonneg_number(item.get("total_balance"))
        if bal is None:
            continue
        raw_cur = str(item.get("currency") or "CNY").strip().upper()
        parsed_items.append((raw_cur, bal))

    if not parsed_items:
        return None

    chosen = next(
        ((cur, bal) for cur, bal in parsed_items if float(bal) > 0.0),
        next(((cur, bal) for cur, bal in parsed_items if cur == "CNY"), parsed_items[0]),
    )
    cur_code, balance_val = chosen
    unit = "¥" if cur_code == "CNY" else ("$" if cur_code == "USD" else (sanitize_display_text(cur_code, max_len=16) or "Credits"))
    return {
        "quota_kind": "balance_only", "quota_state": "fresh", "source_updated_at": format_utc(now_dt),
        "credits_remaining": balance_val, "credits_unit": unit,
    }


def probe_deepseek_online_quota(
    *, dsh_dir=None, env: Mapping[str, str] | None = None, now=None, http_get=None, http_timeout: float = 4.0,
) -> dict | None:
    """Opt-in read-only DeepSeek official `/user/balance` query (skips custom third-party endpoints)."""
    from collector.usage_online_probes import MAX_HTTP_TIMEOUT_S, _status_to_error_overlay, default_https_get_json

    eff_get = default_https_get_json if http_get is None else http_get
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    now_iso = format_utc(now_dt) or "1970-01-01T00:00:00Z"

    cred = discover_deepseek_credentials(dsh_dir=dsh_dir, env=env)
    if cred is None or cred.get("custom_base_url") is True:
        return None
    headers = {"Authorization": f"Bearer {cred['token']}"}
    status, data = eff_get(cred["url"], headers, timeout=min(MAX_HTTP_TIMEOUT_S, float(http_timeout)))
    if not (200 <= status < 300) or not isinstance(data, dict):
        return _status_to_error_overlay(status, now_iso)
    parsed = parse_deepseek_balance(data, now=now_dt)
    return parsed if parsed is not None else _status_to_error_overlay(status, now_iso, data)
