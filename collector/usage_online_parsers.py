"""Pure response parsers for Phase 2 opt-in online quota queries (Antigravity CLI, Kimi, Qoder, ZCode)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re

from collector.claude_statusline_bridge import format_utc, normalize_pct, parse_timestamp
from collector.usage_dsh_probe import discover_deepseek_credentials, parse_deepseek_balance
from collector.usage_online_creds import (
    discover_kimi_credentials,
    discover_qoder_credentials,
    discover_zcode_credentials,
    read_readonly_json,
    read_readonly_text,
)
from collector.usage_probe_common import format_plan_label, nonneg_number, normalize_antigravity_buckets

_AUTH_ERROR_TEXT_RE = re.compile(
    r"\b(?:not\s+logged\s+in|login\s+required|please\s+(?:sign|log)\s+in|unauthenticated|"
    r"authentication\s+(?:failed|required|expired)|token\s+expired|unauthorized)\b",
    re.I,
)
_PCT_LINE_RE = re.compile(
    r"(?P<label>[A-Za-z0-9/+&_ .()-]{2,44}?)[\s:|–-]+(?P<pct>\d{1,3}(?:\.\d+)?)\s*%\s*"
    r"(?P<dir>remaining|left|available|used|consumed|剩余|可用|已用)?",
    re.I,
)
_CREDITS_TEXT_RE = re.compile(
    r"(?:ai\s+)?credits?(?:\s+(?:remaining|balance|left))?\s*[:=-]?\s*"
    r"(?P<rem>\d+(?:\.\d+)?)(?:\s*/\s*(?P<tot>\d+(?:\.\d+)?))?",
    re.I,
)
_PLAN_TEXT_RE = re.compile(r"\bplan\s*[:=-]\s*(?P<plan>[A-Za-z0-9 +._-]{2,32})", re.I)
_RESET_IN_RE = re.compile(
    r"resets?\s+in\s+(?:(?P<d>\d+)\s*d)?\s*(?:(?P<h>\d+)\s*h)?\s*(?:(?P<m>\d+)\s*m)?",
    re.I,
)


def is_auth_error_text(text: str) -> bool:
    return bool(isinstance(text, str) and _AUTH_ERROR_TEXT_RE.search(text))


def _apply_expiry(
    pct: int | float | None, reset_raw: object, now_dt: datetime,
) -> tuple[int | float | None, str | None, bool]:
    reset_dt = parse_timestamp(reset_raw)
    if pct is None and reset_dt is None:
        return None, None, False
    if reset_dt is not None and reset_dt <= now_dt:
        return 0.0, None, True
    return pct, format_utc(reset_dt), False


def _ratio_to_pct(used: object, limit: object, fallback_pct: object = None) -> int | float | None:
    direct = normalize_pct(fallback_pct)
    if direct is not None:
        return direct
    u_num, l_num = nonneg_number(used), nonneg_number(limit)
    if u_num is not None and l_num is not None and float(l_num) > 0.0:
        return normalize_pct((float(u_num) / float(l_num)) * 100.0)
    return None


def _extract_json_object(text: str) -> dict | None:
    stripped = text.strip()
    start, end = stripped.find("{"), stripped.rfind("}")
    if 0 <= start < end:
        try:
            obj = json.loads(stripped[start:end + 1])
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    return None


def parse_antigravity_cli_usage_output(output: str, *, now=None) -> dict | None:
    """Parse JSON or TUI text output from official `agy -p "/usage"`, keeping Gemini bucket primary."""
    if not isinstance(output, str) or not output.strip():
        return None
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        return None
    if is_auth_error_text(output):
        return {"quota_state": "auth_expired", "source_updated_at": format_utc(now_dt)}

    obj = _extract_json_object(output)
    raw_buckets: list[dict] = []
    credits_rem = credits_tot = plan_label = None

    if obj is not None:
        data = obj.get("data") if isinstance(obj.get("data"), dict) else obj
        plan_label = format_plan_label(data.get("plan") or data.get("plan_type") or data.get("tier"))
        raw_list = data.get("buckets") or data.get("pools") or data.get("quotas") or data.get("models")
        if isinstance(raw_list, list):
            for idx, item in enumerate(raw_list):
                if not isinstance(item, dict):
                    continue
                used = item.get("used_pct", item.get("used_percent", item.get("used_percentage")))
                if used is None and item.get("remaining_pct", item.get("remaining_percent")) is not None:
                    rem_val = nonneg_number(item.get("remaining_pct", item.get("remaining_percent")))
                    if rem_val is not None:
                        used = max(0.0, 100.0 - float(rem_val))
                if used is None:
                    used = _ratio_to_pct(item.get("used"), item.get("limit"))
                raw_buckets.append({
                    "bucket_id": item.get("bucket_id") or item.get("id") or item.get("name") or f"pool_{idx + 1}",
                    "bucket_label": item.get("bucket_label") or item.get("label") or item.get("name") or f"Pool {idx + 1}",
                    "window_kind": item.get("window_kind") or item.get("window") or "rolling",
                    "is_primary_bucket": item.get("is_primary_bucket") is True or item.get("primary") is True,
                    "used_pct": used,
                    "reset_at": item.get("reset_at") or item.get("resets_at") or item.get("resetTime"),
                })
        cr = data.get("credits") or data.get("ai_credits")
        if isinstance(cr, dict):
            credits_rem = nonneg_number(cr.get("remaining", cr.get("balance")))
            credits_tot = nonneg_number(cr.get("total", cr.get("limit")))
        elif cr is not None:
            credits_rem = nonneg_number(cr)

    if not raw_buckets and credits_rem is None:
        if (pm := _PLAN_TEXT_RE.search(output)):
            plan_label = format_plan_label(pm.group("plan"))
        if (cm := _CREDITS_TEXT_RE.search(output)):
            credits_rem = nonneg_number(cm.group("rem"))
            credits_tot = nonneg_number(cm.group("tot")) if cm.group("tot") else None
        for line in output.splitlines():
            clean_line = line.strip(" \t*•|-")
            if not clean_line or "credit" in clean_line.lower():
                continue
            m = _PCT_LINE_RE.search(clean_line)
            if not m:
                continue
            label = m.group("label").strip()
            val = nonneg_number(m.group("pct"))
            if val is None or val > 100:
                continue
            direction = (m.group("dir") or "remaining").lower()
            used_pct = float(val) if direction in ("used", "consumed", "已用") else max(0.0, 100.0 - float(val))
            reset_iso = None
            if (rm := _RESET_IN_RE.search(clean_line)):
                d, h, mn = int(rm.group("d") or 0), int(rm.group("h") or 0), int(rm.group("m") or 0)
                if d or h or mn:
                    reset_iso = format_utc(now_dt + timedelta(days=d, hours=h, minutes=mn))
            low = clean_line.lower()
            wkind = "5h" if "5h" in low else ("7d" if ("7d" in low or "week" in low) else "rolling")
            raw_buckets.append({
                "bucket_id": label.lower(), "bucket_label": label,
                "window_kind": wkind, "used_pct": used_pct, "reset_at": reset_iso,
            })

    buckets = normalize_antigravity_buckets(raw_buckets, now=now_dt)
    if not buckets and credits_rem is None:
        return None
    result: dict = {
        "quota_kind": "multi_bucket" if buckets else "balance_only",
        "quota_state": "fresh",
        "source_updated_at": format_utc(now_dt),
    }
    if buckets:
        result["buckets"] = buckets
    if plan_label:
        result["plan_label"] = plan_label
    if credits_rem is not None:
        result["credits_remaining"] = credits_rem
        result["credits_unit"] = "Credits"
        if credits_tot is not None:
            result["credits_total"] = credits_tot
    return result


def parse_kimi_coding_usages(payload: dict, *, now=None) -> dict | None:
    """Parse `GET https://api.kimi.com/coding/v1/usages` JSON into 5h/7d UsageSourceSummary overlay."""
    if not isinstance(payload, dict):
        return None
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload

    raw_level = ((data.get("user") or {}).get("membership") or {}).get("level") if isinstance(data.get("user"), dict) else None
    if isinstance(raw_level, str) and raw_level.upper().startswith("LEVEL_"):
        raw_level = raw_level[6:]
    plan_label = format_plan_label(raw_level or data.get("plan_type") or data.get("plan"))

    w5_pct = w5_reset = w7_pct = w7_reset = None
    w5_exp = w7_exp = False
    limits = data.get("limits")
    if isinstance(limits, list):
        for item in limits:
            if not isinstance(item, dict):
                continue
            win = item.get("window") if isinstance(item.get("window"), dict) else {}
            det = item.get("detail") if isinstance(item.get("detail"), dict) else item
            dur = nonneg_number(win.get("duration"))
            unit = str(win.get("timeUnit") or "").upper()
            mins = float(dur) * (60.0 if "HOUR" in unit else (1440.0 if "DAY" in unit else 1.0)) if dur is not None else 300.0
            pct = _ratio_to_pct(det.get("used"), det.get("limit"), det.get("used_pct", det.get("used_percent", det.get("percentage"))))
            p_val, r_iso, exp = _apply_expiry(pct, det.get("resetTime") or det.get("resets_at") or det.get("reset_at"), now_dt)
            if mins <= 1440.0 and w5_pct is None and w5_reset is None:
                w5_pct, w5_reset, w5_exp = p_val, r_iso, exp
            elif mins > 1440.0 and w7_pct is None and w7_reset is None:
                w7_pct, w7_reset, w7_exp = p_val, r_iso, exp

    top_usage = data.get("usage")
    if isinstance(top_usage, dict) and w7_pct is None and w7_reset is None:
        pct = _ratio_to_pct(top_usage.get("used"), top_usage.get("limit"), top_usage.get("used_pct", top_usage.get("percentage")))
        w7_pct, w7_reset, w7_exp = _apply_expiry(pct, top_usage.get("resetTime") or top_usage.get("resets_at"), now_dt)

    if w5_pct is None and w5_reset is None and w7_pct is None and w7_reset is None:
        return None
    res: dict = {
        "quota_kind": "rolling_windows",
        "quota_state": "window_reset" if (w5_exp or w7_exp) else "fresh",
        "source_updated_at": format_utc(now_dt),
        "window_5h_used_pct": w5_pct, "window_5h_reset_at": w5_reset,
        "window_7d_used_pct": w7_pct, "window_7d_reset_at": w7_reset,
    }
    if plan_label:
        res["plan_label"] = plan_label
    return res


def parse_moonshot_balance(payload: dict, *, currency_unit: str = "¥", now=None) -> dict | None:
    if not isinstance(payload, dict):
        return None
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    avail = data.get("available_balance", data.get("balance"))
    bal = nonneg_number(max(0.0, float(avail))) if (isinstance(avail, (int, float)) and not isinstance(avail, bool)) else nonneg_number(avail)
    if bal is None:
        return None
    return {
        "quota_kind": "balance_only", "quota_state": "fresh",
        "source_updated_at": format_utc(now_dt),
        "credits_remaining": bal, "credits_unit": currency_unit,
    }


def parse_qoder_usage_info(payload: dict, *, now=None) -> dict | None:
    """Parse Qoder SDK `get_usage_info()` / REST usage response into monthly credits_pool fields."""
    if not isinstance(payload, dict):
        return None
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    plan_label = format_plan_label(data.get("userType") or data.get("plan") or data.get("planName"))
    uq = data.get("userQuota") if isinstance(data.get("userQuota"), dict) else {}
    addon = data.get("addOnQuota") if isinstance(data.get("addOnQuota"), dict) else {}

    base_tot = nonneg_number(uq.get("total", data.get("credits_total")))
    base_rem = nonneg_number(uq.get("remaining", data.get("credits_remaining")))
    base_used = nonneg_number(uq.get("used"))
    if base_rem is None and base_tot is not None and base_used is not None:
        base_rem = nonneg_number(max(0.0, float(base_tot) - float(base_used)))

    add_tot = nonneg_number(addon.get("total")) or 0
    add_rem = nonneg_number(addon.get("remaining")) or 0
    credits_tot = nonneg_number(float(base_tot) + float(add_tot)) if base_tot is not None else None
    credits_rem = nonneg_number(float(base_rem) + float(add_rem)) if base_rem is not None else None

    raw_pct = data.get("totalUsagePercentage", uq.get("percentage", data.get("cycle_used_pct")))
    pct = _ratio_to_pct(
        (float(credits_tot) - float(credits_rem)) if (credits_tot is not None and credits_rem is not None) else base_used,
        credits_tot if credits_tot is not None else base_tot,
        raw_pct,
    )
    if pct is None and data.get("isQuotaExceeded") is True:
        pct = 100.0

    reset_raw = (
        uq.get("resetAt") or uq.get("resetsAt") or uq.get("expireAt") or uq.get("expiresAt")
        or data.get("resetAt") or data.get("expireAt") or data.get("periodEnd") or data.get("nextResetTime")
    )
    cycle_pct, cycle_reset, expired = _apply_expiry(pct, reset_raw, now_dt)
    if expired and credits_tot is not None:
        credits_rem = credits_tot
    if cycle_pct is None and credits_rem is None:
        return None
    res: dict = {
        "quota_kind": "credits_pool",
        "quota_state": "window_reset" if expired else "fresh",
        "source_updated_at": format_utc(now_dt),
        "cycle_used_pct": cycle_pct, "cycle_reset_at": cycle_reset, "cycle_window_kind": "monthly",
    }
    if plan_label:
        res["plan_label"] = plan_label
    if credits_rem is not None:
        res["credits_remaining"], res["credits_unit"] = credits_rem, "Credits"
    if credits_tot is not None:
        res["credits_total"] = credits_tot
    return res


def parse_zcode_quota_limit(payload: dict, *, now=None) -> dict | None:
    """Parse Z.ai / BigModel `/api/monitor/usage/quota/limit` response into UsageSourceSummary overlay."""
    if not isinstance(payload, dict) or payload.get("success") is False:
        return None
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    raw_level = data.get("level") or data.get("plan")
    if isinstance(raw_level, str) and raw_level.upper() == "PROFESSIONAL":
        raw_level = "Pro"
    plan_label = format_plan_label(raw_level)

    limits = data.get("limits")
    if not isinstance(limits, list) or not limits:
        return None
    token_limits = [x for x in limits if isinstance(x, dict) and x.get("type") == "TOKENS_LIMIT"]
    candidates = token_limits if token_limits else [x for x in limits if isinstance(x, dict)]

    w5_pct = w5_reset = w7_pct = w7_reset = cyc_pct = cyc_reset = cyc_kind = None
    any_exp = False
    for item in candidates:
        pct = _ratio_to_pct(item.get("currentValue"), item.get("limitValue"), item.get("percentage", item.get("used_pct")))
        p_val, r_iso, exp = _apply_expiry(pct, item.get("nextResetTime") or item.get("resetTime") or item.get("resets_at"), now_dt)
        if p_val is None and r_iso is None:
            continue
        any_exp = any_exp or exp
        unit, num = item.get("unit"), nonneg_number(item.get("number")) or 1
        if unit == 3 and float(num) <= 24:
            if w5_pct is None and w5_reset is None:
                w5_pct, w5_reset = p_val, r_iso
        elif (unit == 6 and 2 <= float(num) <= 14) or (unit == 3 and 24 < float(num) <= 336):
            if w7_pct is None and w7_reset is None:
                w7_pct, w7_reset = p_val, r_iso
        elif cyc_pct is None and cyc_reset is None:
            cyc_pct, cyc_reset = p_val, r_iso
            cyc_kind = "daily" if (unit == 6 and float(num) == 1) else ("monthly" if (unit in (5, 7) or float(num) >= 28) else "custom")

    if all(x is None for x in (w5_pct, w5_reset, w7_pct, w7_reset, cyc_pct, cyc_reset)):
        return None
    res: dict = {
        "quota_kind": "rolling_windows",
        "quota_state": "window_reset" if any_exp else "fresh",
        "source_updated_at": format_utc(now_dt),
    }
    if w5_pct is not None or w5_reset is not None:
        res["window_5h_used_pct"], res["window_5h_reset_at"] = w5_pct, w5_reset
    if w7_pct is not None or w7_reset is not None:
        res["window_7d_used_pct"], res["window_7d_reset_at"] = w7_pct, w7_reset
    if cyc_pct is not None or cyc_reset is not None:
        res["cycle_used_pct"], res["cycle_reset_at"], res["cycle_window_kind"] = cyc_pct, cyc_reset, cyc_kind
    if plan_label:
        res["plan_label"] = plan_label
    return res


__all__ = [
    "discover_deepseek_credentials",
    "discover_kimi_credentials",
    "discover_qoder_credentials",
    "discover_zcode_credentials",
    "is_auth_error_text",
    "parse_antigravity_cli_usage_output",
    "parse_deepseek_balance",
    "parse_kimi_coding_usages",
    "parse_moonshot_balance",
    "parse_qoder_usage_info",
    "parse_zcode_quota_limit",
    "read_readonly_json",
    "read_readonly_text",
]
