"""Desktop projection of observed quota windows and their freshness."""
from datetime import datetime, timezone

from collector.claude_statusline_bridge import parse_timestamp
from collector.redactor import sanitize_display_text

from ._quota_settings import MIN_ONLINE_QUOTA_INTERVAL_S

ALL_QUOTA_BRANDS: tuple[tuple[str, str, str], ...] = (
    ("antigravity", "antigravity", "Antigravity"),
    ("codex", "codex_cli", "Codex"),
    ("claude", "claude_code", "Claude Code"),
    ("workbuddy", "workbuddy", "WorkBuddy"),
    ("codebuddy", "codebuddy", "CodeBuddy CLI"),
    ("kimi_code", "kimi_code", "Kimi Code"),
    ("zcode", "zcode", "ZCode"),
    ("qwen_code", "qwen_code", "Qwen Code"),
    ("qoder", "qoder", "Qoder"),
    ("deepseek_harness", "deepseek_harness", "DeepSeek"),
)
_CYCLE_LABELS = {"daily": "日度", "weekly": "7d", "monthly": "月度", "custom": "周期"}
_STATE_BADGES = {"stale": "缓存", "auth_expired": "登录过期", "probe_error": "查询失败",
                 "window_reset": "待刷新"}
_MAX_FUTURE_SKEW_S = 60.0


def _fmt_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def _extract_source_entry(sources_obj: object, brand_id: str, proto_key: str) -> dict:
    if isinstance(sources_obj, dict):
        cand = sources_obj.get(proto_key) or sources_obj.get(brand_id)
        return cand if isinstance(cand, dict) else {}
    if isinstance(sources_obj, list):
        for item in sources_obj:
            if isinstance(item, dict) and item.get("source") in (proto_key, brand_id):
                return item
    return {}


def _quota_windows(entry: dict, now: datetime) -> tuple[list[tuple[str, float]], list[str]]:
    pools, expired = [], []
    reset_reported = entry.get("quota_state") == "window_reset"

    def add(label, used, reset_at):
        deadline = parse_timestamp(reset_at)
        if (deadline and deadline <= now) or (reset_reported and reset_at is None and type(used) in (float, int) and used == 0):
            expired.append(label)
        elif isinstance(used, (float, int)) and not isinstance(used, bool):
            pools.append((label, round(max(0.0, min(100.0, 100.0 - used)), 1)))

    buckets = entry.get("buckets")
    if isinstance(buckets, list) and buckets:
        for bucket in buckets:
            if isinstance(bucket, dict):
                label = sanitize_display_text(bucket.get("bucket_label") or bucket.get("bucket_id"), max_len=24)
                add(label or "额度", bucket.get("used_pct"), bucket.get("reset_at"))
        return pools, expired

    for slot, label in (("window_5h", "5h"), ("window_7d", "7d"),
                        ("cycle", _CYCLE_LABELS.get(entry.get("cycle_window_kind"), "周期"))):
        add(label, entry.get(f"{slot}_used_pct"), entry.get(f"{slot}_reset_at"))
    if not (pools or expired or reset_reported):
        rem, total = entry.get("credits_remaining"), entry.get("credits_total")
        if type(rem) in (int, float) and type(total) in (int, float) and total > 0:
            pools.append(("额度", round(max(0.0, min(100.0, rem / total * 100)), 1)))
    return pools, expired


def project_quota_items(usage_summary: dict | None, *, now: datetime | None = None, cached=False,
                        freshness_s=MIN_ONLINE_QUOTA_INTERVAL_S) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    sources_raw = usage_summary.get("sources") if isinstance(usage_summary, dict) else None
    captured_at = (usage_summary or {}).get("captured_at")
    captured = parse_timestamp(captured_at)
    if captured and (captured - now).total_seconds() > _MAX_FUTURE_SKEW_S:
        captured = None
    # A source update must be plausible both now and when its summary was captured.
    source_reference = min(now, captured) if captured else now
    ranked: list[tuple[tuple, dict]] = []
    for order_idx, (brand_id, proto_key, short_name) in enumerate(ALL_QUOTA_BRANDS):
        entry = _extract_source_entry(sources_raw, brand_id, proto_key)
        quota_state = str(entry.get("quota_state") or "fresh")
        pools, expired = _quota_windows(entry, now)
        observed_at = entry.get("source_updated_at")
        if entry and quota_state == "fresh":
            # An explicit null marks retained quota with unknown age in a newly captured summary.
            observed = parse_timestamp(observed_at) if "source_updated_at" in entry else captured
            if observed is not None and (observed - source_reference).total_seconds() > _MAX_FUTURE_SKEW_S:
                observed = captured
            if expired and not cached and observed_at is None and captured_at is None:
                quota_state = "window_reset"
            elif cached or observed is None or (now - observed).total_seconds() > freshness_s:
                quota_state = "stale"
            elif expired:
                quota_state = "window_reset"
        state_badge = _STATE_BADGES.get(quota_state, "")

        min_pool_label = ""
        min_remaining_pct: float | None = None
        if pools:
            min_pool_label, min_remaining_pct = min(pools, key=lambda pair: pair[1])

        today_tokens = entry.get("today_total_tokens")
        today_int = today_tokens if isinstance(today_tokens, int) and not isinstance(today_tokens, bool) else 0
        cred_rem = entry.get("credits_remaining")
        has_balance = isinstance(cred_rem, (int, float)) and not isinstance(cred_rem, bool)

        if min_remaining_pct is not None:
            pct_num = int(round(min_remaining_pct))
            display_value = f"{min_pool_label} 剩 {pct_num}%" if min_pool_label else f"剩 {pct_num}%"
        elif expired or quota_state == "window_reset":
            display_value = "待刷新"
        elif has_balance:
            unit = str(entry.get("credits_unit") or "").strip()
            sym = {"CNY": "¥", "RMB": "¥", "USD": "$"}.get(unit.upper(), "")
            val_txt = f"{cred_rem:.2f}" if isinstance(cred_rem, float) else str(cred_rem)
            display_value = f"余额 {sym}{val_txt}" if sym else f"余额 {val_txt} {unit}".strip()
        elif today_int > 0:
            display_value = f"今日 {_fmt_tokens(today_int)}"
        elif state_badge:
            display_value = state_badge
        else:
            display_value = "暂无记录"

        if expired:
            pending_text = f"{'、'.join(expired)} 待刷新"
            display_value = f"{pending_text} · {display_value}" if pools else pending_text

        is_alert = (
            (min_remaining_pct is not None and min_remaining_pct <= 20.0)
            or quota_state in ("auth_expired", "probe_error")
        )
        if min_remaining_pct is not None:
            tier, metric_sort = 0, min_remaining_pct
        elif has_balance or state_badge:
            tier, metric_sort = 1, 0.0
        elif today_int > 0:
            tier, metric_sort = 2, float(-today_int)
        else:
            tier, metric_sort = 3, 0.0

        item = {
            "brand_id": brand_id,
            "source": proto_key,
            "label": short_name,
            "min_remaining_pct": min_remaining_pct,
            "min_pool_label": min_pool_label,
            "display_value": display_value,
            "quota_state": quota_state,
            "state_badge": state_badge,
            "source_updated_at": observed_at if entry else None,
            "today_total_tokens": today_int,
            "is_low": bool(min_remaining_pct is not None and min_remaining_pct <= 20.0),
            "is_alert": is_alert,
        }
        ranked.append(((0 if is_alert else 1, tier, metric_sort, order_idx), item))

    ranked.sort(key=lambda pair: pair[0])
    return [item for _, item in ranked]
