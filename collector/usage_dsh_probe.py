"""Read-only DeepSeek Harness local session_projcache token probe and opt-in /user/balance probe."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import stat
import time

from collector._dsh_online_creds import DEEPSEEK_BALANCE_URL, DEEPSEEK_OFFICIAL_HOST, discover_deepseek_credentials
from collector.claude_statusline_bridge import format_utc, parse_timestamp, resolve_claude_rate_limits_dirs
from collector.local_titles_dsh import (
    is_safe_dsh_session_id, parse_dsh_projcache_doc, read_dsh_projcache_file, resolve_dsh_dir,
)
from collector.redactor import sanitize_display_text
from collector.usage_online_creds import read_readonly_text
from collector.usage_probe import resolve_local_day_bounds
from collector.usage_probe_common import MAX_COUNT, base_source_summary, no_symlink_between, nonneg_int, nonneg_number

DSH_SOURCE = "deepseek_harness"
DSH_BASELINE_FILENAME = "dsh_usage_baseline.json"

_MAX_BASELINE_BYTES = 524288
_MAX_BASELINE_SESSIONS = 512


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


def _load_baseline_state(path: Path | None):
    if path is None:
        return None, {}, {}, {}, None
    try:
        if path.is_symlink() or not path.exists():
            return None, {}, {}, {}, None
        parent = path.parent
        if parent.is_symlink() or not parent.is_dir():
            return None, {}, {}, {}, None
        parent_res = parent.resolve(strict=True)
        text = read_readonly_text(path, base_resolved=parent_res, max_bytes=_MAX_BASELINE_BYTES)
        if not text:
            return None, {}, {}, {}, None
        obj = json.loads(text)
    except (OSError, ValueError):
        return None, {}, {}, {}, None
    if not isinstance(obj, dict):
        return None, {}, {}, {}, None
    cur_day = obj.get("current_day") if isinstance(obj.get("current_day"), str) else None

    def counters(field):
        values = obj.get(field)
        if not isinstance(values, dict):
            return {}
        return {key: parsed for key, raw in values.items() if (parsed := _parse_tuple4(raw)) is not None}

    latest = counters("latest_totals")
    if obj.get("version") == 2:
        return cur_day, counters("previous_totals"), latest, counters("today_counts"), parse_timestamp(obj.get("updated_at"))
    # V1 stored a day-start baseline and the most recent lifetime counters.
    baseline = counters("baselines")
    counts = {k: tuple(max(0, c - b) for c, b in zip(v, baseline.get(k, v))) for k, v in latest.items()}
    return cur_day, {}, latest, counts, None


def _save_baseline_state(
    path: Path | None, *, may_create_dir: bool, day_key: str, previous: dict, latest: dict, counts: dict, updated_at,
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

        saved_latest = dict(list(latest.items())[-_MAX_BASELINE_SESSIONS:])
        saved_previous = dict(list(previous.items())[-_MAX_BASELINE_SESSIONS:])

        payload = json.dumps({
            "version": 2, "current_day": day_key, "previous_totals": saved_previous,
            "latest_totals": saved_latest, "today_counts": {k: counts[k] for k in saved_latest if k in counts},
            "updated_at": format_utc(updated_at),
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
    now_dt, captured_at, day_start_ts, day_end_ts = bounds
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
    baseline_path, may_create = _resolve_baseline_path(
        state_dir, explicit_dsh_dir=(dsh_dir is not None or "AGENT_MONITOR_DSH_DIR" in os.environ),
    )
    old_day, previous, latest, counts, updated_at = _load_baseline_state(baseline_path)
    orig_snapshot = (old_day, previous.copy(), latest.copy(), counts.copy(), updated_at)
    if old_day != day_key:
        updated_at = None
        # Only the immediately preceding natural day's observations are anchors.
        # The instant before midnight also selects the right side of a DST change.
        zone = local_tz or (now_dt.tzinfo if now is not None and not isinstance(now, (int, float)) else None)
        prior_bounds = resolve_local_day_bounds(now=day_start_ts - 1, local_tz=zone)
        prior_key = format_utc(datetime.fromtimestamp(prior_bounds[2], tz=timezone.utc))
        previous, latest, counts = latest if old_day == prior_key else {}, {}, {}

    use_mtime_prune = now is None
    candidates = []
    missing_boundaries = previous.keys() - latest.keys()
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
                if not stat.S_ISREG(st.st_mode):
                    continue
                sid_hash = hashlib.sha256(f"dsh:{sid}".encode("utf-8")).hexdigest()[:24]
                boundary = st.st_mtime < day_start_ts and sid_hash in missing_boundaries
                if use_mtime_prune and st.st_mtime < day_start_ts - 60 and not boundary:
                    continue
                candidates.append((boundary, st.st_mtime, sid, sid_hash, Path(entry.path)))
    except OSError:
        return None

    candidates.sort(reverse=True)

    zero = (0, 0, 0, 0)
    for _, _, sid, sid_hash, file_path in candidates:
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
        created_dt = parse_timestamp(proj.created_at_ms)
        prompt_dt = parse_timestamp(proj.last_prompt_at_ms)
        obs_epoch = prompt_dt.timestamp() if prompt_dt is not None else mtime

        created_today = created_dt is not None and (day_start_ts <= created_dt.timestamp() < day_end_ts)
        if obs_epoch >= day_end_ts:
            continue
        if obs_epoch < day_start_ts:
            # Inactive files can supply a more recent end-of-yesterday reading.
            latest[sid_hash] = cur
            continue
        anchor = latest.get(sid_hash, previous.get(sid_hash))
        if anchor is None:
            anchor = zero if created_today else cur
        delta = counts.get(sid_hash, zero)
        if all(c >= p for c, p in zip(cur, anchor)):
            delta = tuple(min(MAX_COUNT, d + c - p) for d, c, p in zip(delta, cur, anchor))
        # If a counter rolled back, retain confirmed increments and start the
        # next comparison at the new reading. Repeated polls add nothing.
        latest[sid_hash], counts[sid_hash] = cur, delta
        if delta[3] > 0 and (updated_at is None or obs_epoch > updated_at.timestamp()):
            updated_at = datetime.fromtimestamp(obs_epoch, tz=timezone.utc)

    if (previous or latest or counts) and (day_key, previous, latest, counts, updated_at) != orig_snapshot:
        _save_baseline_state(
            baseline_path, may_create_dir=may_create, day_key=day_key, previous=previous, latest=latest, counts=counts, updated_at=updated_at,
        )

    if time.monotonic() >= deadline or not counts:
        return None
    today_in, today_cr, today_out, today_tot = (min(sum(column), MAX_COUNT) for column in zip(*counts.values()))
    if today_tot <= 0:
        return None
    updated_iso = format_utc(updated_at) or captured_at
    return base_source_summary(
        DSH_SOURCE, quota_kind="local_usage_only", quota_state="fresh", source_updated_at=updated_iso,
        today_total=today_tot, today_input=today_in, today_output=today_out, today_cached=today_cr,
    )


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
