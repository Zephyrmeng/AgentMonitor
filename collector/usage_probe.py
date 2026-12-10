"""Read-only local Codex rollout JSONL quota probe and multi-agent offline usage aggregator."""
from __future__ import annotations

from datetime import datetime, time as midnight, timedelta, timezone
from itertools import count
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

from collector.claude_statusline_bridge import format_utc as _format_utc, normalize_pct as _normalize_pct, parse_timestamp as _parse_datetime
from collector.usage_probe_common import (
    MAX_COUNT as _MAX_COUNT, format_plan_label as _format_plan_label,
    nonneg_int as _nonneg_int, nonneg_number as _nonneg_number,
    mark_expired_windows, normalize_antigravity_buckets, read_jsonl_tail_raw,
    select_antigravity_primary_bucket, walk_jsonl_files,
)

_DEFAULT_TAIL_BYTES = 262144
_DEFAULT_TIME_BUDGET = 0.15
_DEFAULT_ALL_TIME_BUDGET = 0.45
_MAX_CONFIG_BYTES = 65536
_RECENT_LOOKBACK_SECONDS = 7 * 86400
_MINUTE_CUTOFF_5H_VS_7D = 1440  # <= 24h maps to 5h slot; > 24h maps to 7d slot
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_SQLITE_HOME_LINE_RE = re.compile(r'^\s*sqlite_home\s*=\s*(?:"([^"\\]*(?:\\.[^"\\]*)*)"|\'([^\']*)\')\s*(?:#.*)?$')


def resolve_codex_dir(explicit=None) -> Path | None:
    """Resolve Codex home directory: explicit > AGENT_MONITOR_CODEX_DIR > CODEX_HOME > ~/.codex."""
    if explicit is not None:
        raw = str(explicit).strip()
        return Path(raw).expanduser() if raw else None
    if "AGENT_MONITOR_CODEX_DIR" in os.environ:
        raw = os.environ["AGENT_MONITOR_CODEX_DIR"].strip()
        return Path(raw).expanduser() if raw else None
    codex_home = os.environ.get("CODEX_HOME", "").strip()
    return Path(codex_home).expanduser() if codex_home else (Path.home() / ".codex")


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
        if (match := _SQLITE_HOME_LINE_RE.match(line)):
            val = match.group(1) if match.group(1) is not None else match.group(2)
            return val.strip() if val and val.strip() else None
    return None


def resolve_codex_sqlite_dir(explicit=None, *, codex_dir=None) -> Path | None:
    """Resolve Codex SQLite state directory: explicit > CODEX_SQLITE_HOME > config.toml > codex_dir."""
    if explicit is not None:
        raw = str(explicit).strip()
        return Path(raw).expanduser() if raw else None
    sqlite_env = os.environ.get("CODEX_SQLITE_HOME", "").strip()
    if sqlite_env:
        return Path(sqlite_env).expanduser()
    base = resolve_codex_dir(codex_dir)
    if base is None:
        return None
    if (cfg_val := _read_config_sqlite_home(base)):
        cand = Path(cfg_val).expanduser()
        return cand if cand.is_absolute() else (base / cand)
    return base


def _current_local_now() -> datetime:
    return datetime.now()


def resolve_local_day_bounds(now=None, *, local_tz=None) -> tuple[datetime, str, float, float] | None:
    """Resolve current instant, wire UTC timestamp, and [day_start_ts, day_end_ts) in local calendar time."""
    instant = _current_local_now() if now is None else _parse_datetime(now)
    if instant is None:
        return None
    # Naive midnight.timestamp() consults the OS timezone separately for each date.
    system_local = local_tz is None and (instant.tzinfo is None or isinstance(now, (int, float)))
    now_dt = instant.astimezone(local_tz) if local_tz is not None or system_local else instant
    tz = None if system_local else now_dt.tzinfo
    day = now_dt.date()
    start = datetime.combine(day, midnight.min, tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), midnight.min, tzinfo=tz)
    return now_dt, _format_utc(now_dt), start.timestamp(), end.timestamp()


def _extract_usage_tuple(raw) -> tuple[int, int, int, int] | None:
    if not isinstance(raw, dict):
        return None
    inp, out = _nonneg_int(raw.get("input_tokens")), _nonneg_int(raw.get("output_tokens"))
    cached, total = _nonneg_int(raw.get("cached_input_tokens")), _nonneg_int(raw.get("total_tokens"))
    if inp is None and out is None and cached is None and total is None:
        return None
    inp_v, cached_v, out_v = inp or 0, cached or 0, out or 0
    return inp_v, cached_v, out_v, total if total is not None else min(inp_v + out_v, _MAX_COUNT)


def _parse_window_entry(entry) -> tuple[int | float | None, datetime | None, float | None]:
    if not isinstance(entry, dict):
        return None, None, None
    pct = _normalize_pct(entry.get("used_percent"))
    reset_dt = _parse_datetime(entry.get("resets_at"))
    raw_mins = entry.get("window_minutes")
    mins = float(raw_mins) if (
        not isinstance(raw_mins, bool) and isinstance(raw_mins, (int, float)) and math.isfinite(raw_mins) and raw_mins > 0
    ) else None
    return pct, reset_dt, mins


def _extract_codex_credits(raw_credits) -> int | float | None:
    if not isinstance(raw_credits, dict) or raw_credits.get("unlimited") is True:
        return None
    bal = _nonneg_number(raw_credits.get("balance"))
    if bal is None or (raw_credits.get("has_credits") is False and bal <= 0):
        return None
    return bal


def _extract_rate_limits(raw_rl) -> dict | None:
    if not isinstance(raw_rl, dict):
        return None
    priority = 2 if raw_rl.get("limit_id") in (None, "", "codex") else 1
    w5_pct = w5_reset_dt = w7_pct = w7_reset_dt = None
    for slot_name in ("primary", "secondary"):
        pct, reset_dt, mins = _parse_window_entry(raw_rl.get(slot_name))
        if pct is None and reset_dt is None:
            continue
        target = ("5h" if mins <= _MINUTE_CUTOFF_5H_VS_7D else "7d") if mins is not None else (
            "5h" if slot_name == "primary" else "7d"
        )
        if target == "5h" and w5_pct is None and w5_reset_dt is None:
            w5_pct, w5_reset_dt = pct, reset_dt
        elif target == "7d" and w7_pct is None and w7_reset_dt is None:
            w7_pct, w7_reset_dt = pct, reset_dt

    credits_rem = _extract_codex_credits(raw_rl.get("credits"))
    plan_label = _format_plan_label(raw_rl.get("plan_type"))
    has_windows = any(x is not None for x in (w5_pct, w5_reset_dt, w7_pct, w7_reset_dt))
    if not has_windows and credits_rem is None:
        return None
    return {
        "priority": priority, "has_windows": has_windows,
        "w5_pct": w5_pct, "w5_reset_dt": w5_reset_dt, "w7_pct": w7_pct, "w7_reset_dt": w7_reset_dt,
        "credits_remaining": credits_rem, "plan_label": plan_label,
    }


def _collect_jsonl_files(base_dir: Path, *, deadline: float, min_mtime: float | None):
    try:
        if not base_dir.is_dir() or base_dir.is_symlink():
            return []
        base_resolved = base_dir.resolve(strict=True)
    except OSError:
        return []
    found = []
    for sub in ("sessions", "archived_sessions"):
        sub_path = base_dir / sub
        try:
            st = os.stat(sub_path, follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                continue
            resolved = sub_path.resolve(strict=True)
            if resolved.is_relative_to(base_resolved):
                found.extend(walk_jsonl_files(
                    resolved, base_resolved=base_resolved, deadline=deadline,
                    min_mtime=min_mtime, clock_monotonic=time.monotonic,
                ))
        except OSError:
            continue
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def _read_tail_lines(path: Path, base_resolved: Path, tail_bytes: int) -> tuple[list[str], bool] | None:
    return read_jsonl_tail_raw(path, base_resolved, tail_bytes)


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
    return info, rl, (_parse_datetime(obj.get("timestamp")) or _parse_datetime(body.get("timestamp")))


def _session_key_from_path(path: Path) -> str | None:
    matches = _UUID_RE.findall(path.name)
    return matches[-1].lower() if matches else None


def _probe_codex_source(
    *, codex_dir=None, now=None, local_tz=None, tail_bytes: int = _DEFAULT_TAIL_BYTES, time_budget: float = _DEFAULT_TIME_BUDGET,
) -> tuple[str, dict] | None:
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

    bounds = resolve_local_day_bounds(now=now, local_tz=local_tz)
    if bounds is None:
        return None
    now_dt, captured_at, day_start_ts, day_end_ts = bounds
    use_mtime_prune = now is None
    min_mtime = (now_dt.timestamp() - _RECENT_LOOKBACK_SECONDS) if use_mtime_prune else None
    deadline = time.monotonic() + float(time_budget)
    files = _collect_jsonl_files(base_dir, deadline=deadline, min_mtime=min_mtime)
    if not files:
        return None

    seen_inodes: set[tuple[int, int]] = set()
    seen_sessions: set[str] = set()
    today_input = today_cached = today_output = today_total = 0
    has_today_tokens = False
    complete_day = True
    latest_obs_epoch: float | None = None
    best_rl_key: tuple[int, float, int] | None = None
    best_rl: dict | None = None
    best_rl_epoch: float | None = None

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
        missing_baseline = truncated and (not use_mtime_prune or file_mtime >= day_start_ts)
        prev_total: tuple[int, int, int, int] | None = None
        prev_last_sig: tuple[float | None, tuple[int, int, int, int]] | None = None

        for line_idx, line in enumerate(lines):
            if time.monotonic() >= deadline:
                break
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
                    rec_epoch = rec_ts.timestamp() if rec_ts is not None else file_mtime
                    candidate_key = (parsed_rl["priority"], rec_epoch, line_idx)
                    if best_rl_key is None or candidate_key > best_rl_key:
                        best_rl_key, best_rl, best_rl_epoch = candidate_key, parsed_rl, rec_epoch
            if info is None:
                continue
            total_usage = _extract_usage_tuple(info.get("total_token_usage"))
            last_usage = _extract_usage_tuple(info.get("last_token_usage"))
            if total_usage is None and last_usage is None:
                continue
            rec_epoch = rec_ts.timestamp() if rec_ts is not None else file_mtime
            in_today = (day_start_ts <= rec_epoch < day_end_ts) if rec_ts is not None else (
                use_mtime_prune and (day_start_ts <= file_mtime < day_end_ts)
            )
            if rec_ts is not None and rec_epoch < day_start_ts and total_usage is not None:
                missing_baseline = False  # This chronological tail contains the pre-midnight counter.
            delta: tuple[int, int, int, int] | None = None
            if total_usage is not None:
                if prev_total is None:
                    delta = total_usage if not truncated else last_usage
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
                    delta, prev_last_sig = last_usage, sig

            if in_today and delta is not None:
                has_today_tokens = True
                today_input = min(today_input + delta[0], _MAX_COUNT)
                today_cached = min(today_cached + delta[1], _MAX_COUNT)
                today_output = min(today_output + delta[2], _MAX_COUNT)
                today_total = min(today_total + delta[3], _MAX_COUNT)
                if latest_obs_epoch is None or rec_epoch > latest_obs_epoch:
                    latest_obs_epoch = rec_epoch

        if missing_baseline:
            complete_day = False

    has_today_tokens = has_today_tokens and complete_day and time.monotonic() < deadline
    if best_rl is None and not has_today_tokens:
        return None
    w5_pct = w5_reset = w7_pct = w7_reset = credits_rem = plan_label = None
    quota_kind = "local_usage_only"
    if best_rl is not None:
        credits_rem, plan_label = best_rl["credits_remaining"], best_rl["plan_label"]
        if best_rl["has_windows"]:
            quota_kind = "rolling_windows"
            r5_dt, r7_dt = best_rl["w5_reset_dt"], best_rl["w7_reset_dt"]
            w5_pct, w5_reset = best_rl["w5_pct"], _format_utc(r5_dt)
            w7_pct, w7_reset = best_rl["w7_pct"], _format_utc(r7_dt)
        elif credits_rem is not None:
            quota_kind = "balance_only"

    # When quota exists, its observation clock must be independent of token activity.
    epoch = best_rl_epoch if best_rl_epoch is not None else latest_obs_epoch
    source_updated_at = _format_utc(datetime.fromtimestamp(epoch, tz=timezone.utc)) if epoch is not None else captured_at
    entry: dict = {
        "source": "codex_cli",
        "window_5h_used_pct": w5_pct, "window_5h_reset_at": w5_reset,
        "window_7d_used_pct": w7_pct, "window_7d_reset_at": w7_reset,
        "today_total_tokens": today_total if has_today_tokens else None,
        "today_input_tokens": today_input if has_today_tokens else None,
        "today_output_tokens": today_output if has_today_tokens else None,
        "today_cached_input_tokens": today_cached if has_today_tokens else None,
        "quota_kind": quota_kind, "source_updated_at": source_updated_at,
        "quota_state": "fresh",
        **({"plan_label": plan_label} if plan_label is not None else {}),
        **({"credits_remaining": credits_rem, "credits_unit": "Credits"} if credits_rem is not None else {}),
    }
    return captured_at, mark_expired_windows(entry, now_dt)


def probe_codex_usage(
    *, codex_dir=None, now=None, local_tz=None, tail_bytes: int = _DEFAULT_TAIL_BYTES, time_budget: float = _DEFAULT_TIME_BUDGET,
) -> dict | None:
    """Scan local Codex session JSONL files read-only for today's tokens and rate limits."""
    probed = _probe_codex_source(
        codex_dir=codex_dir, now=now, local_tz=local_tz, tail_bytes=tail_bytes, time_budget=time_budget,
    )
    return {"captured_at": probed[0], "sources": [probed[1]]} if probed is not None else None


class LocalUsageRotation:
    """Each telemetry loop tracks its own progress through a budget-limited sweep."""
    def __init__(self):
        self.cursor = count()
        self.day_start = None
        self.attempted = set()
        self.checked = set()

    def start(self, day_start, size):
        if self.day_start != day_start:
            self.attempted.clear()
            self.checked.clear()
            self.day_start = day_start
        return next(self.cursor) % size


_DEFAULT_ROTATION = count()


def probe_all_local_usage(
    *, now=None, local_tz=None, time_budget: float = _DEFAULT_ALL_TIME_BUDGET,
    codex_dir=None, antigravity_dir=None, claude_dir=None, kimi_dir=None,
    workbuddy_dir=None, codebuddy_dir=None, zcode_dir=None, qwen_dir=None, qoder_dir=None, dsh_dir=None,
    state_dir=None, claude_rate_limits_path=None, previous=None, rotation=None,
) -> dict | None:
    """Rotate the first probe; replace attempted sources and retain skipped observations."""
    if isinstance(time_budget, bool) or not isinstance(time_budget, (int, float)) or not math.isfinite(time_budget) or time_budget <= 0:
        return None
    bounds = resolve_local_day_bounds(now=now, local_tz=local_tz)
    if bounds is None:
        return None
    now_dt, captured_at, day_start, day_end = bounds
    eff_now = None if now is None else now_dt
    eff_tz = local_tz
    if isinstance(now, (int, float)) and local_tz is None:
        eff_now = now

    from collector.usage_dsh_probe import probe_deepseek_harness_local_usage
    from collector.usage_local_probes import (
        probe_antigravity_local_usage, probe_claude_local_usage, probe_codebuddy_local_usage, probe_kimi_local_usage,
        probe_qoder_local_usage, probe_qwen_local_usage, probe_workbuddy_local_usage, probe_zcode_local_usage,
    )

    deadline = time.monotonic() + float(time_budget)
    runners = {
        "codex_cli": lambda b: (_probe_codex_source(codex_dir=codex_dir, now=eff_now, local_tz=eff_tz, time_budget=b) or (None, None))[1],
        "antigravity": lambda b: probe_antigravity_local_usage(antigravity_dir=antigravity_dir, now=eff_now, local_tz=eff_tz, time_budget=b),
        "claude_code": lambda b: probe_claude_local_usage(
            claude_dir=claude_dir, state_dir=state_dir, rate_limits_path=claude_rate_limits_path, now=eff_now, local_tz=eff_tz, time_budget=b,
        ),
        "kimi_code": lambda b: probe_kimi_local_usage(kimi_dir=kimi_dir, now=eff_now, local_tz=eff_tz, time_budget=b),
        "workbuddy": lambda b: probe_workbuddy_local_usage(workbuddy_dir=workbuddy_dir, now=eff_now, local_tz=eff_tz, time_budget=b),
        "codebuddy": lambda b: probe_codebuddy_local_usage(codebuddy_dir=codebuddy_dir, now=eff_now, local_tz=eff_tz, time_budget=b),
        "zcode": lambda b: probe_zcode_local_usage(zcode_dir=zcode_dir, now=eff_now, local_tz=eff_tz, time_budget=b),
        "qwen_code": lambda b: probe_qwen_local_usage(qwen_dir=qwen_dir, now=eff_now, local_tz=eff_tz, time_budget=b),
        "qoder": lambda b: probe_qoder_local_usage(qoder_dir=qoder_dir, now=eff_now, local_tz=eff_tz, time_budget=b),
        "deepseek_harness": lambda b: probe_deepseek_harness_local_usage(dsh_dir=dsh_dir, state_dir=state_dir, now=eff_now, local_tz=eff_tz, time_budget=b),
    }
    from collector._usage_merge import retained_local_sources

    sources = retained_local_sources(previous, now_dt, day_start, day_end)
    order = list(runners)
    start = next(_DEFAULT_ROTATION) % len(order) if rotation is None else rotation.start(day_start, len(order))
    for source in order[start:] + order[:start]:
        started = time.monotonic()
        remaining = deadline - started
        if remaining <= 0:
            break
        if rotation is not None:
            rotation.attempted.add(source)
        try:
            budget = min(0.15, remaining)
            attempt_deadline = started + budget
            item = runners[source](budget)
        except Exception:
            continue
        if item is not None:
            sources[source] = item
        elif time.monotonic() >= attempt_deadline:
            continue
        else:
            sources.pop(source, None)
        if rotation is not None:
            rotation.checked.add(source)
    if sources or previous is not None or (rotation is not None and rotation.attempted == runners.keys()):
        return {"captured_at": captured_at, "sources": [sources[k] for k in order if k in sources]}
    return None
