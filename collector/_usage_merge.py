"""Merge independent quota observations and calendar-day local usage into V1 summaries."""
from copy import deepcopy
from datetime import datetime, timezone

from collector.claude_statusline_bridge import format_utc, parse_timestamp
from collector.usage_online_cache import MAX_QUOTA_FUTURE_SKEW_S, refresh_cached_overlay_expiry
from collector.usage_probe_common import base_source_summary, mark_expired_windows

_DAILY = ("today_total_tokens", "today_input_tokens", "today_output_tokens",
          "today_cached_input_tokens", "today_used_credits")
_QUOTA_GROUPS = (
    ("window_5h_used_pct", "window_5h_reset_at"),
    ("window_7d_used_pct", "window_7d_reset_at"),
    ("cycle_used_pct", "cycle_reset_at", "cycle_window_kind"),
    ("credits_remaining", "credits_total", "credits_unit"),
    ("buckets",),
)
_ERRORS = ("auth_expired", "probe_error", "stale")


def retained_local_sources(previous, now, day_start, day_end):
    if previous is None:
        return {}
    captured = parse_timestamp(previous["captured_at"])
    same_day = captured is not None and day_start <= captured.timestamp() < day_end
    result = {}
    for item in previous["sources"]:
        entry = deepcopy(item)
        if not same_day:
            for key in _DAILY:
                if key in entry:
                    entry[key] = None
            if not any(entry.get(k) is not None for group in _QUOTA_GROUPS for k in group
                       if k not in ("credits_unit", "cycle_window_kind")):
                continue
        result[entry["source"]] = mark_expired_windows(entry, now)
    return result


def _merge_quota(local, online, now):
    # Local daily counters never participate in quota precedence. A local-only
    # token timestamp therefore cannot disqualify an independent online quota.
    local_time = parse_timestamp(local.get("source_updated_at"))
    online_time = parse_timestamp(online.get("source_updated_at"))
    local_quota = any(local.get(k) is not None for group in _QUOTA_GROUPS for k in group
                      if k not in ("credits_unit", "cycle_window_kind"))
    prefer_online = not local_quota or (online_time is not None and
                                        (local_time is None or online_time >= local_time))
    # V1 has one observation clock for all windows. Replacing one window
    # cannot advance the clock of a different window retained from local data.
    local_windows = False
    online_windows = False
    if online.get("quota_kind"):
        for group in _QUOTA_GROUPS:
            has_local = any(local.get(k) is not None for k in group)
            has_online = any(online.get(k) is not None for k in group)
            uses_online = has_online and (prefer_online or not has_local)
            if group[0] != "credits_remaining":
                local_windows |= has_local and not uses_online
                online_windows |= uses_online
            if not has_online:
                continue
            if not uses_online:
                if group[0] == "credits_remaining" and (not local.get("credits_unit")
                                                        or local["credits_unit"] == online.get("credits_unit")):
                    for key in group:
                        if local.get(key) is None and online.get(key) is not None:
                            local[key] = online[key]
                continue
            for key in group:
                if key in online or key in local:
                    local[key] = online.get(key)
        if (prefer_online or online_windows) and not local_windows:
            local["source_updated_at"] = online.get("source_updated_at")
            for key in ("quota_kind", "quota_state"):
                if online.get(key) is not None:
                    local[key] = online[key]
        if local_windows and online_windows:
            if online_time is None or local_time is None:
                local["source_updated_at"] = None
                if local.get("quota_state") not in _ERRORS:
                    local["quota_state"] = "stale"
            elif online_time < local_time:
                local["source_updated_at"] = online["source_updated_at"]
        if online.get("plan_label") and (prefer_online or not local.get("plan_label")):
            local["plan_label"] = online["plan_label"]
    if online.get("quota_state") in _ERRORS:
        local["quota_state"] = online["quota_state"]
    return mark_expired_windows(local, now)


def merge_local_and_online_usage(local_summary: dict | None, online_overlays: dict[str, dict], *, now=None):
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    by_source = {item["source"]: refresh_cached_overlay_expiry(item, now_dt)
                 for item in (local_summary or {}).get("sources", [])}
    for source, overlay in online_overlays.items():
        if not isinstance(overlay, dict):
            continue
        if source not in by_source:
            by_source[source] = base_source_summary(source, source_updated_at=overlay.get("source_updated_at"))
        _merge_quota(by_source[source], deepcopy(overlay), now_dt)
    if by_source or local_summary is not None:
        if local_summary is not None:
            captured = local_summary["captured_at"]
        else:
            observed = (parse_timestamp(item.get("source_updated_at")) for item in by_source.values())
            trusted = (stamp for stamp in observed if stamp and (stamp - now_dt).total_seconds() <= MAX_QUOTA_FUTURE_SKEW_S)
            captured = format_utc(min(trusted, default=now_dt))
        return {"captured_at": captured, "sources": list(by_source.values())}
    return None
