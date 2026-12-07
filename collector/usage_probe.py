"""Read-only local Codex rollout JSONL token and quota window probe."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import stat
import time
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

_DEFAULT_TAIL_BYTES = 262144
_DEFAULT_TIME_BUDGET = 0.15
_MAX_SCAN_DEPTH = 8
_MAX_CONFIG_BYTES = 65536
_MAX_COUNT = 9223372036854775807
_RECENT_LOOKBACK_SECONDS = 7 * 86400
_MINUTE_CUTOFF_5H_VS_7D = 1440  # <= 24h maps to 5h slot; > 24h maps to 7d slot
_ISO_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_SQLITE_HOME_LINE_RE = re.compile(r'^\s*sqlite_home\s*=\s*(?:"([^"\\]*(?:\\.[^"\\]*)*)"|\'([^\']*)\')\s*(?:#.*)?$')


def resolve_codex_dir(explicit=None) -> Path | None:
    """Resolve Codex home directory: explicit > AGENT_MONITOR_CODEX_DIR > CODEX_HOME > ~/.codex."""
    if explicit is not None:
        raw = str(explicit).strip()
        return Path(raw).expanduser() if raw else None
    env_val = os.environ.get("AGENT_MONITOR_CODEX_DIR")
    if env_val is not None:
        raw = env_val.strip()
        return Path(raw).expanduser() if raw else None
    codex_home = os.environ.get("CODEX_HOME")
    if isinstance(codex_home, str) and codex_home.strip():
        return Path(codex_home.strip()).expanduser()
    return Path.home() / ".codex"


_resolve_codex_dir = resolve_codex_dir


def _read_config_sqlite_home(codex_dir: Path) -> str | None:
    try:
        if not codex_dir.is_dir() or codex_dir.is_symlink():
            return None
        cfg = codex_dir / "config.toml"
        if cfg.is_symlink() or not cfg.exists():
            return None
        resolved = cfg.resolve(strict=True)
        if not resolved.is_relative_to(codex_dir.resolve(strict=True)):
            return None
        fd = os.open(resolved, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except (OSError, ValueError):
        return None
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not (0 < st.st_size <= _MAX_CONFIG_BYTES):
            return None
        fh = os.fdopen(fd, "rb")
        with fh:
            text = fh.read(_MAX_CONFIG_BYTES).decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if tomllib is not None:
        try:
            val = tomllib.loads(text).get("sqlite_home")
            return val.strip() if isinstance(val, str) and val.strip() else None
        except Exception:
            return None
    for line in text.splitlines():
        if line.strip().startswith("["):
            break
        match = _SQLITE_HOME_LINE_RE.match(line)
        if match:
            val = match.group(1) if match.group(1) is not None else match.group(2)
            return val.strip() if val and val.strip() else None
    return None


def resolve_codex_sqlite_dir(explicit=None, *, codex_dir=None) -> Path | None:
    """Resolve Codex SQLite state directory: explicit > CODEX_SQLITE_HOME > config.toml > codex_dir."""
    if explicit is not None:
        raw = str(explicit).strip()
        return Path(raw).expanduser() if raw else None
    sqlite_env = os.environ.get("CODEX_SQLITE_HOME")
    if isinstance(sqlite_env, str) and sqlite_env.strip():
        return Path(sqlite_env.strip()).expanduser()
    base = resolve_codex_dir(codex_dir)
    if base is None:
        return None
    cfg_val = _read_config_sqlite_home(base)
    if cfg_val:
        candidate = Path(cfg_val).expanduser()
        return candidate if candidate.is_absolute() else (base / candidate)
    return base


def _parse_datetime(value) -> datetime | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        ts = float(value)
        if not math.isfinite(ts):
            return None
        if abs(ts) > 1e11:  # normalize milliseconds if encountered
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text or not _ISO_TS_RE.fullmatch(text):
            return None
        norm = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"),
                      text[:-1] + "+00:00" if text.endswith("Z") else text)
        try:
            dt = datetime.fromisoformat(norm)
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _format_utc(dt: datetime) -> str | None:
    utc = dt.astimezone(timezone.utc).replace(microsecond=0)
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ") if 1 <= utc.year <= 9999 else None


def _nonneg_int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return min(value, _MAX_COUNT)


def _extract_usage_tuple(raw) -> tuple[int, int, int, int] | None:
    if not isinstance(raw, dict):
        return None
    inp, out = _nonneg_int(raw.get("input_tokens")), _nonneg_int(raw.get("output_tokens"))
    cached, total = _nonneg_int(raw.get("cached_input_tokens")), _nonneg_int(raw.get("total_tokens"))
    if inp is None and out is None and cached is None and total is None:
        return None
    inp_v, cached_v, out_v = inp or 0, cached or 0, out or 0
    return inp_v, cached_v, out_v, total if total is not None else min(inp_v + out_v, _MAX_COUNT)


def _normalize_pct(value) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    if not math.isfinite(val) or val < 0.0:
        return None
    val = min(100.0, val)
    rounded = round(val, 2)
    return int(rounded) if rounded.is_integer() else rounded


def _parse_window_entry(entry) -> tuple[int | float | None, str | None, float | None]:
    if not isinstance(entry, dict):
        return None, None, None
    pct = _normalize_pct(entry.get("used_percent"))
    reset_dt = _parse_datetime(entry.get("resets_at"))
    reset_iso = _format_utc(reset_dt) if reset_dt is not None else None
    raw_mins = entry.get("window_minutes")
    mins = None
    if not isinstance(raw_mins, bool) and isinstance(raw_mins, (int, float)) and math.isfinite(raw_mins) and raw_mins > 0:
        mins = float(raw_mins)
    return pct, reset_iso, mins


def _extract_rate_limits(raw_rl) -> tuple[int, int | float | None, str | None, int | float | None, str | None] | None:
    if not isinstance(raw_rl, dict):
        return None
    limit_id = raw_rl.get("limit_id")
    # Priority 2 for primary codex quota, 1 for other model-specific quotas.
    priority = 2 if limit_id in (None, "", "codex") else 1

    w5_pct: int | float | None = None
    w5_reset: str | None = None
    w7_pct: int | float | None = None
    w7_reset: str | None = None

    for slot_name in ("primary", "secondary"):
        pct, reset_iso, mins = _parse_window_entry(raw_rl.get(slot_name))
        if pct is None and reset_iso is None:
            continue
        if mins is not None:
            target = "5h" if mins <= _MINUTE_CUTOFF_5H_VS_7D else "7d"
        else:
            target = "5h" if slot_name == "primary" else "7d"
        if target == "5h" and w5_pct is None and w5_reset is None:
            w5_pct, w5_reset = pct, reset_iso
        elif target == "7d" and w7_pct is None and w7_reset is None:
            w7_pct, w7_reset = pct, reset_iso

    if w5_pct is None and w5_reset is None and w7_pct is None and w7_reset is None:
        return None
    return priority, w5_pct, w5_reset, w7_pct, w7_reset


def _collect_jsonl_files(
    base_dir: Path,
    *,
    deadline: float,
    min_mtime: float | None,
) -> list[tuple[float, tuple[int, int], Path]]:
    try:
        if not base_dir.is_dir() or base_dir.is_symlink():
            return []
        base_resolved = base_dir.resolve(strict=True)
    except OSError:
        return []

    found: list[tuple[float, tuple[int, int], Path]] = []
    seen_dirs: set[tuple[int, int]] = set()
    stack: list[tuple[Path, int]] = []
    for sub in ("sessions", "archived_sessions"):
        sub_path = base_dir / sub
        try:
            st = os.stat(sub_path, follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                continue
            resolved = sub_path.resolve(strict=True)
            if not resolved.is_relative_to(base_resolved):
                continue
            stack.append((resolved, 0))
        except OSError:
            continue

    while stack and time.monotonic() < deadline:
        cur_dir, depth = stack.pop()
        if depth > _MAX_SCAN_DEPTH:
            continue
        try:
            dir_st = os.stat(cur_dir, follow_symlinks=False)
        except OSError:
            continue
        dir_key = (dir_st.st_dev, dir_st.st_ino)
        if dir_key in seen_dirs:
            continue
        seen_dirs.add(dir_key)

        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    if time.monotonic() >= deadline:
                        break
                    try:
                        if entry.is_symlink():
                            continue
                        st = os.stat(entry.path, follow_symlinks=False)
                    except OSError:
                        continue
                    if getattr(st, "st_file_attributes", 0) & 0x400:
                        continue  # Windows reparse point (including junctions).
                    if stat.S_ISDIR(st.st_mode):
                        if depth < _MAX_SCAN_DEPTH:
                            stack.append((Path(entry.path), depth + 1))
                    elif stat.S_ISREG(st.st_mode) and entry.name.endswith(".jsonl"):
                        if min_mtime is not None and st.st_mtime < min_mtime:
                            continue
                        found.append((st.st_mtime, (st.st_dev, st.st_ino), Path(entry.path)))
        except OSError:
            continue

    found.sort(key=lambda item: item[0], reverse=True)
    return found


def _read_tail_lines(path: Path, base_resolved: Path, tail_bytes: int) -> tuple[list[str], bool] | None:
    try:
        if path.is_symlink():
            return None
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(base_resolved):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(resolved, flags)
    except (OSError, ValueError):
        return None
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
            return None
        fh = os.fdopen(fd, "rb")
        with fh:
            truncated = st.st_size > tail_bytes
            if truncated:
                fh.seek(st.st_size - tail_bytes)
            raw = fh.read(tail_bytes)
    except OSError:
        return None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if truncated:
        nl = raw.find(b"\n")
        raw = raw[nl + 1:] if nl != -1 else b""
    if not raw:
        return [], truncated
    return raw.decode("utf-8", errors="ignore").splitlines(), truncated


def _extract_token_record(obj: dict) -> tuple[dict | None, dict | None, datetime | None]:
    obj_type = obj.get("type")
    if obj_type == "event_msg":
        payload = obj.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "token_count":
            return None, None, None
        body = payload
    elif obj_type == "token_count":
        body = obj
    elif obj_type in (None, "rate_limits") and isinstance(obj.get("rate_limits"), dict):
        body = obj
    else:
        return None, None, None

    info = body.get("info") if isinstance(body.get("info"), dict) else None
    rl = body.get("rate_limits") if isinstance(body.get("rate_limits"), dict) else None
    if info is None and rl is None:
        return None, None, None
    ts = _parse_datetime(obj.get("timestamp")) or _parse_datetime(body.get("timestamp"))
    return info, rl, ts


def _session_key_from_path(path: Path) -> str | None:
    matches = _UUID_RE.findall(path.name)
    return matches[-1].lower() if matches else None


def probe_codex_usage(
    *,
    codex_dir=None,
    now=None,
    tail_bytes: int = _DEFAULT_TAIL_BYTES,
    time_budget: float = _DEFAULT_TIME_BUDGET,
) -> dict | None:
    """Scan local Codex session JSONL files read-only for today's tokens and rate limits."""
    if (isinstance(tail_bytes, bool) or not isinstance(tail_bytes, int) or tail_bytes < 1
            or isinstance(time_budget, bool) or not isinstance(time_budget, (int, float))
            or not math.isfinite(time_budget) or time_budget <= 0):
        return None
    base_dir = _resolve_codex_dir(codex_dir)
    if base_dir is None:
        return None
    try:
        if not base_dir.is_dir() or base_dir.is_symlink():
            return None
        base_resolved = base_dir.resolve(strict=True)
    except OSError:
        return None

    now_dt = _parse_datetime(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        return None
    captured_at = _format_utc(now_dt)
    if captured_at is None:
        return None

    day_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    day_start_ts = day_start.timestamp()
    day_end_ts = day_end.timestamp()
    use_mtime_prune = now is None
    min_mtime = (now_dt.timestamp() - _RECENT_LOOKBACK_SECONDS) if use_mtime_prune else None

    deadline = time.monotonic() + float(time_budget)
    files = _collect_jsonl_files(base_dir, deadline=deadline, min_mtime=min_mtime)
    if not files:
        return None

    seen_inodes: set[tuple[int, int]] = set()
    seen_sessions: set[str] = set()

    today_input = 0
    today_cached = 0
    today_output = 0
    today_total = 0
    has_today_tokens = False

    best_rl_key: tuple[int, float, int] | None = None
    best_rl: tuple[int | float | None, str | None, int | float | None, str | None] | None = None

    for file_mtime, inode, path in files:
        if time.monotonic() >= deadline:
            break
        if use_mtime_prune and best_rl_key is not None and best_rl_key[0] == 2 and file_mtime < day_start_ts - 60:
            break
        if inode in seen_inodes:
            continue
        seen_inodes.add(inode)
        sess_key = _session_key_from_path(path)
        if sess_key is not None:
            if sess_key in seen_sessions:
                continue
            seen_sessions.add(sess_key)

        tail = _read_tail_lines(path, base_resolved, tail_bytes)
        if tail is None:
            continue
        lines, truncated = tail
        prev_total: tuple[int, int, int, int] | None = None
        prev_last_sig: tuple[float | None, tuple[int, int, int, int]] | None = None

        for line_idx, line in enumerate(lines):
            if "token_count" not in line and "rate_limits" not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            info, rl, rec_ts = _extract_token_record(obj)
            if info is None and rl is None:
                continue

            if rl is not None:
                parsed_rl = _extract_rate_limits(rl)
                if parsed_rl is not None:
                    priority, w5_pct, w5_reset, w7_pct, w7_reset = parsed_rl
                    rec_epoch = rec_ts.timestamp() if rec_ts is not None else file_mtime
                    candidate_key = (priority, rec_epoch, line_idx)
                    if best_rl_key is None or candidate_key > best_rl_key:
                        best_rl_key = candidate_key
                        best_rl = (w5_pct, w5_reset, w7_pct, w7_reset)

            if info is None:
                continue
            total_usage = _extract_usage_tuple(info.get("total_token_usage"))
            last_usage = _extract_usage_tuple(info.get("last_token_usage"))
            if total_usage is None and last_usage is None:
                continue

            if rec_ts is not None:
                rec_epoch = rec_ts.timestamp()
                in_today = day_start_ts <= rec_epoch < day_end_ts
            else:
                in_today = use_mtime_prune and (day_start_ts <= file_mtime < day_end_ts)

            delta: tuple[int, int, int, int] | None = None
            if total_usage is not None:
                if prev_total is None:
                    if not truncated:
                        delta = total_usage
                    elif last_usage is not None:
                        delta = last_usage
                elif total_usage == prev_total:
                    delta = None
                elif all(c >= p for c, p in zip(total_usage, prev_total)):
                    delta = tuple(c - p for c, p in zip(total_usage, prev_total))  # type: ignore[assignment]
                else:
                    delta = last_usage if last_usage is not None else total_usage
                prev_total = total_usage
            elif last_usage is not None:
                sig = (rec_ts.timestamp() if rec_ts is not None else None, last_usage)
                if sig != prev_last_sig:
                    delta = last_usage
                    prev_last_sig = sig

            if in_today and delta is not None:
                has_today_tokens = True
                today_input = min(today_input + delta[0], _MAX_COUNT)
                today_cached = min(today_cached + delta[1], _MAX_COUNT)
                today_output = min(today_output + delta[2], _MAX_COUNT)
                today_total = min(today_total + delta[3], _MAX_COUNT)

    if best_rl is None and not has_today_tokens:
        return None
    w5_pct, w5_reset, w7_pct, w7_reset = best_rl if best_rl is not None else (None, None, None, None)
    return {
        "captured_at": captured_at,
        "sources": [{
            "source": "codex_cli",
            "window_5h_used_pct": w5_pct, "window_5h_reset_at": w5_reset,
            "window_7d_used_pct": w7_pct, "window_7d_reset_at": w7_reset,
            "today_total_tokens": today_total if has_today_tokens else None,
            "today_input_tokens": today_input if has_today_tokens else None,
            "today_output_tokens": today_output if has_today_tokens else None,
            "today_cached_input_tokens": today_cached if has_today_tokens else None,
        }],
    }
