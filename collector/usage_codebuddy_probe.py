"""Read-only CodeBuddy local usage probe from ~/.codebuddy/projects/*/*.jsonl providerData."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import time
from pathlib import Path

from collector.claude_statusline_bridge import format_utc, parse_timestamp
from collector.usage_probe_common import (
    MAX_COUNT,
    base_source_summary,
    nonneg_int,
    nonneg_number,
    read_jsonl_tail_raw,
    resolve_single_dir,
    walk_jsonl_files,
)

_DEFAULT_TAIL_BYTES = 262144
_DEFAULT_TIME_BUDGET = 0.15


def _day_context(now, local_tz):
    from collector.usage_probe import resolve_local_day_bounds
    return resolve_local_day_bounds(now=now, local_tz=local_tz)


def _provider_usage(obj: dict) -> tuple[dict | None, dict | None]:
    message = obj.get("message") if isinstance(obj.get("message"), dict) else None
    provider = obj.get("providerData")
    if not isinstance(provider, dict) and message is not None:
        provider = message.get("providerData")
    if not isinstance(provider, dict):
        return None, None
    raw = provider.get("rawUsage")
    return (raw if isinstance(raw, dict) else None), provider


def _credit_value(raw: dict, provider: dict) -> int | float:
    for holder, key in ((raw, "credit"), (raw, "credits"), (provider, "credit"), (provider, "credits")):
        value = nonneg_number(holder.get(key))
        if value is not None:
            return value
    return 0.0


def _message_usage(obj: dict) -> tuple[str | None, tuple[int, int, int, int, int | float]] | None:
    if obj.get("type") != "message":
        return None
    message = obj.get("message") if isinstance(obj.get("message"), dict) else None
    role = obj.get("role") or (message.get("role") if message is not None else None)
    if role != "assistant":
        return None
    raw, provider = _provider_usage(obj)
    if raw is None or provider is None:
        return None

    prompt = nonneg_int(raw.get("prompt_tokens") if "prompt_tokens" in raw else raw.get("input_tokens")) or 0
    completion = nonneg_int(
        raw.get("completion_tokens") if "completion_tokens" in raw else raw.get("output_tokens")
    ) or 0
    cached = nonneg_int(
        raw.get("cache_read_input_tokens") if "cache_read_input_tokens" in raw else raw.get("cached_input_tokens")
    ) or 0
    raw_total = nonneg_int(raw.get("total_tokens"))
    total = raw_total if raw_total is not None else prompt + completion
    message_id = None
    for candidate in (obj.get("id"), message.get("id") if message is not None else None, obj.get("uuid")):
        if isinstance(candidate, str) and candidate.strip():
            message_id = candidate.strip()
            break
    return message_id, (
        min(prompt, MAX_COUNT), min(completion, MAX_COUNT), min(total, MAX_COUNT),
        min(cached, MAX_COUNT), _credit_value(raw, provider),
    )


def _record_epoch(obj: dict) -> float | None:
    parsed = parse_timestamp(obj.get("timestamp") or obj.get("created_at") or obj.get("createdAt"))
    return parsed.timestamp() if parsed is not None else None


def probe_codebuddy_local_usage(
    *, codebuddy_dir: str | Path | None = None, now=None, local_tz=None, time_budget: float = _DEFAULT_TIME_BUDGET,
) -> dict | None:
    """Scan local CodeBuddy message JSONL providerData.rawUsage records for today's tokens and credits."""
    if (isinstance(time_budget, bool) or not isinstance(time_budget, (int, float))
            or not math.isfinite(time_budget) or time_budget <= 0):
        return None
    ctx = _day_context(now, local_tz)
    if ctx is None:
        return None
    _, captured_at, day_start_ts, day_end_ts = ctx
    base = resolve_single_dir(codebuddy_dir, "AGENT_MONITOR_CODEBUDDY_DIR", ".codebuddy", ("CODEBUDDY_CONFIG_DIR",))
    if base is None:
        return None
    try:
        if not base.is_dir() or base.is_symlink():
            return None
        base_resolved = base.resolve(strict=True)
        projects_dir = base / "projects"
        if projects_dir.is_symlink() or not projects_dir.is_dir():
            return None
    except OSError:
        return None

    use_mtime_prune = now is None
    min_mtime = (day_start_ts - 60.0) if use_mtime_prune else None
    deadline = time.monotonic() + float(time_budget)
    records: dict[str, list] = {}
    today_in = today_cached = today_out = today_tot = 0
    total_credits = 0.0
    latest_epoch: float | None = None

    for file_mtime, _inode, path in walk_jsonl_files(
        projects_dir, base_resolved=base_resolved, deadline=deadline, min_mtime=min_mtime, max_depth=4,
    ):
        if time.monotonic() >= deadline:
            break
        tail = read_jsonl_tail_raw(path, base_resolved, _DEFAULT_TAIL_BYTES)
        if tail is None:
            continue
        if tail[1]:
            return None
        for line in tail[0]:
            if time.monotonic() >= deadline:
                break
            if "providerData" not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            parsed = _message_usage(obj)
            if parsed is None:
                continue
            rec_epoch = _record_epoch(obj)
            if rec_epoch is None:
                if not use_mtime_prune:
                    continue
                rec_epoch = file_mtime
            if not (day_start_ts <= rec_epoch < day_end_ts):
                continue
            message_id, (in_v, out_v, tot_v, cached_v, credit_v) = parsed
            if message_id is None:
                today_in = min(today_in + in_v, MAX_COUNT)
                today_out = min(today_out + out_v, MAX_COUNT)
                today_tot = min(today_tot + tot_v, MAX_COUNT)
                today_cached = min(today_cached + cached_v, MAX_COUNT)
                total_credits += float(credit_v)
                latest_epoch = max(latest_epoch or rec_epoch, rec_epoch)
                continue
            prev = records.get(message_id)
            if prev is None:
                records[message_id] = [in_v, out_v, tot_v, cached_v, credit_v, rec_epoch]
            else:
                for idx, value in enumerate((in_v, out_v, tot_v, cached_v, credit_v)):
                    prev[idx] = max(prev[idx], value)
                prev[5] = max(prev[5], rec_epoch)

    if time.monotonic() >= deadline:
        return None
    for in_v, out_v, tot_v, cached_v, credit_v, rec_epoch in records.values():
        today_in = min(today_in + in_v, MAX_COUNT)
        today_out = min(today_out + out_v, MAX_COUNT)
        today_tot = min(today_tot + tot_v, MAX_COUNT)
        today_cached = min(today_cached + cached_v, MAX_COUNT)
        total_credits += float(credit_v)
        latest_epoch = max(latest_epoch or rec_epoch, rec_epoch)

    rounded_credits = nonneg_number(total_credits)
    if rounded_credits is not None and rounded_credits <= 0:
        rounded_credits = None
    if today_tot <= 0 and (rounded_credits is None or rounded_credits <= 0):
        return None
    updated = (
        format_utc(datetime.fromtimestamp(latest_epoch, tz=timezone.utc)) if latest_epoch is not None else captured_at
    )
    return base_source_summary(
        "codebuddy", source_updated_at=updated,
        today_total=today_tot, today_input=today_in, today_output=today_out, today_cached=today_cached,
        today_used_credits=rounded_credits, credits_unit=("Credits" if rounded_credits is not None else None),
    )
