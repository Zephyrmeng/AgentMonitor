"""Offline schema validation and mixed-version feature projection helpers for V1."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from math import isfinite
from pathlib import Path
import re

from .control import FEATURE_CONTROL_V2

_DEFS = json.loads(Path(__file__).with_name("schema.json").read_text(encoding="utf-8"))["$defs"]
DISPLAY_FIELDS = ("project_name", "task_title", "run_title")
TELEMETRY_FIELDS = ("activity", "activity_detail", "failure_reason")
ACTIVITY_KINDS = tuple(_DEFS["ActivityKind"]["enum"])
FAILURE_REASONS = tuple(_DEFS["FailureReason"]["enum"])
SOURCES = tuple(_DEFS["Source"]["enum"])
USAGE_SOURCE_V1_FIELDS = (
    "source",
    "window_5h_used_pct",
    "window_5h_reset_at",
    "window_7d_used_pct",
    "window_7d_reset_at",
    "today_total_tokens",
    "today_input_tokens",
    "today_output_tokens",
    "today_cached_input_tokens",
)
USAGE_SOURCE_EXT_FIELDS = tuple(
    key for key in _DEFS["UsageSourceSummary"]["properties"] if key not in USAGE_SOURCE_V1_FIELDS
)
QUOTA_KINDS = tuple(_DEFS["UsageSourceSummary"]["properties"]["quota_kind"]["anyOf"][0]["enum"])
QUOTA_STATES = tuple(_DEFS["UsageSourceSummary"]["properties"]["quota_state"]["anyOf"][0]["enum"])
BUCKET_WINDOW_KINDS = tuple(_DEFS["UsageBucket"]["properties"]["window_kind"]["enum"])
CYCLE_WINDOW_KINDS = tuple(_DEFS["UsageSourceSummary"]["properties"]["cycle_window_kind"]["anyOf"][0]["enum"])
FEATURE_DISPLAY_TITLES = "display_titles"
FEATURE_LIVE_TELEMETRY = "live_telemetry"
_LEGACY_SOURCE_FALLBACK = {
    "claude_code": "codex_cli",
    "workbuddy": "codex_cli",
    "codebuddy": "codex_cli",
    "kimi_code": "codex_cli",
    "zcode": "codex_cli",
    "qwen_code": "codex_cli",
    "qoder": "codex_cli",
    "deepseek_harness": "codex_cli",
}
TELEMETRY_ONLY_SOURCES = frozenset(_LEGACY_SOURCE_FALLBACK)

_TYPES = {
    "object": dict,
    "array": list,
    "integer": int,
    "string": str,
    "null": type(None),
    "boolean": bool,
}

_UTC_RE = re.compile(
    r"^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,6}))?Z\Z"
)
_CONTEXT_OVERFLOW_RE = re.compile(
    r"(?:context[_\s-]*(?:length|window|overflow|limit)|prompt\s+is\s+too\s+long|"
    r"maximum\s+context|too\s+many\s+tokens)",
    re.I,
)
_QUOTA_EXCEEDED_RE = re.compile(
    r"(?:insufficient[_\s-]*(?:quota|balance)|quota[_\s-]*exceeded|usage[_\s-]*limit|credit\s+balance|"
    r"billing|budget[_\s-]*exceeded|plan\s+limit|\b402\b)",
    re.I,
)
_RATE_LIMITED_RE = re.compile(
    r"(?:rate[_\s-]*limit|too\s+many\s+requests|\b429\b|\b529\b|\boverloaded\b)",
    re.I,
)
_MAX_TURNS_RE = re.compile(
    r"(?:max[_\s-]*(?:turns|invocations|forced[_\s-]*invocations|iterations|steps)|"
    r"turn\s+limit|loop[_\s-]*detected)",
    re.I,
)
_INTERRUPTED_RE = re.compile(
    r"\b(?:interrupted|aborted|user[_\s-]*cancel(?:led|ed)?)\b",
    re.I,
)
_TOOL_ERROR_RE = re.compile(r"\btool[_\s-]*(?:error|failed|failure)\b", re.I)
_API_ERROR_RE = re.compile(
    r"(?:\bapi[_\s-]*error\b|auth(?:entication)?[_\s-]*(?:error|failed)|invalid[_\s-]*api[_\s-]*key|"
    r"\bunauthorized\b|\bforbidden\b|internal\s+server\s+error|bad\s+gateway|service\s+unavailable|"
    r"gateway\s+timeout|connection\s+(?:error|refused|reset)|network\s+error|\b(?:401|403|500|502|503|504)\b)",
    re.I,
)
_REASON_MAP = {
    "MAX_INVOCATIONS": "max_turns",
    "MAX_FORCED_INVOCATIONS": "max_turns",
    "MAX_TURNS": "max_turns",
    "MAX_ITERATIONS": "max_turns",
    "LOOP_DETECTED": "max_turns",
    "MAX_TOKEN_BUDGET_EXCEEDED": "quota_exceeded",
    "QUOTA_EXCEEDED": "quota_exceeded",
    "INSUFFICIENT_QUOTA": "quota_exceeded",
    "BILLING_ERROR": "quota_exceeded",
    "CONTEXT_OVERFLOW": "context_overflow",
    "CONTEXT_LENGTH_EXCEEDED": "context_overflow",
    "PROMPT_TOO_LONG": "context_overflow",
    "RATE_LIMIT": "rate_limited",
    "RATE_LIMITED": "rate_limited",
    "RATE_LIMIT_EXCEEDED": "rate_limited",
    "OVERLOADED": "rate_limited",
    "INTERRUPTED": "interrupted",
    "ABORTED": "interrupted",
    "USER_CANCELED": "interrupted",
    "CANCELLED": "interrupted",
    "TOOL_ERROR": "tool_error",
    "API_ERROR": "api_error",
    "AUTH_ERROR": "api_error",
    "AUTHENTICATION_FAILED": "api_error",
    "SERVER_ERROR": "api_error",
}


def classify_failure_reason(
    raw_error: object = None,
    *,
    reason: object = None,
    error_type: object = None,
    is_interrupt: bool = False,
    status_code: object = None,
) -> str:
    """Map terminal failure metadata into a closed V1 FailureReason without leaking raw text."""
    if is_interrupt is True:
        return "interrupted"

    texts: list[str] = []
    for candidate in (reason, error_type):
        if isinstance(candidate, str) and candidate.strip():
            norm = candidate.strip()
            low = norm.lower()
            if low in FAILURE_REASONS:
                return low
            mapped = _REASON_MAP.get(norm.upper().removeprefix("EXECUTOR_TERMINATION_REASON_"))
            if mapped:
                return mapped
            texts.append(norm)

    if isinstance(raw_error, dict):
        if raw_error.get("is_interrupt") is True or raw_error.get("isInterrupt") is True:
            return "interrupted"
        if status_code is None:
            status_code = raw_error.get("status_code", raw_error.get("statusCode", raw_error.get("status")))
        for key in ("failure_reason", "error_type", "type", "error_code", "code", "name", "message", "error"):
            val = raw_error.get(key)
            if isinstance(val, str) and val.strip():
                low = val.strip().lower()
                if low in FAILURE_REASONS:
                    return low
                mapped = _REASON_MAP.get(val.strip().upper())
                if mapped:
                    return mapped
                texts.append(val.strip())
    elif isinstance(raw_error, str) and raw_error.strip():
        low = raw_error.strip().lower()
        if low in FAILURE_REASONS:
            return low
        mapped = _REASON_MAP.get(raw_error.strip().upper())
        if mapped:
            return mapped
        texts.append(raw_error.strip())

    if type(status_code) is int:
        if status_code in (429, 529):
            return "rate_limited"
        if status_code == 402:
            return "quota_exceeded"
        if status_code == 413:
            return "context_overflow"
        if status_code in (401, 403, 500, 502, 503, 504):
            return "api_error"

    for text in texts:
        if _CONTEXT_OVERFLOW_RE.search(text):
            return "context_overflow"
        if _QUOTA_EXCEEDED_RE.search(text):
            return "quota_exceeded"
        if _RATE_LIMITED_RE.search(text):
            return "rate_limited"
        if _MAX_TURNS_RE.search(text):
            return "max_turns"
        if _INTERRUPTED_RE.search(text):
            return "interrupted"
        if _TOOL_ERROR_RE.search(text):
            return "tool_error"
        if _API_ERROR_RE.search(text):
            return "api_error"

    if isinstance(reason, str) and reason.strip().upper().removeprefix("EXECUTOR_TERMINATION_REASON_") == "ERROR":
        return "api_error"
    return "unknown"


def _parse_iso_utc(value: str) -> datetime:
    match = _UTC_RE.fullmatch(value)
    if not match:
        raise ValueError("Invalid UTC timestamp")
    base, frac = match.groups()
    return datetime.fromisoformat(base + (f".{frac.ljust(6, '0')}+00:00" if frac else "+00:00"))


def _valid(value, rule) -> bool:
    """Evaluate only the closed vocabulary used by our bundled schema, offline."""
    if "$ref" in rule:
        return _valid(value, _DEFS[rule["$ref"].split("/")[-1]])
    if "anyOf" in rule:
        return any(_valid(value, option) for option in rule["anyOf"])
    if "type" in rule:
        expected = rule["type"]
        if expected == "number":
            if type(value) not in (int, float) or not isfinite(value):
                return False
        elif type(value) is not _TYPES[expected]:
            return False
    if "allOf" in rule and not all(_valid(value, part) for part in rule["allOf"]):
        return False
    if "not" in rule and _valid(value, rule["not"]):
        return False
    if "if" in rule:
        branch = "then" if _valid(value, rule["if"]) else "else"
        if not _valid(value, rule.get(branch, {})):
            return False
    if "const" in rule:
        return type(value) is type(rule["const"]) and value == rule["const"]
    if "enum" in rule:
        return value in rule["enum"]
    if isinstance(value, dict) and "required" in rule and not all(k in value for k in rule["required"]):
        return False
    if isinstance(value, dict) and "properties" in rule:
        properties = rule["properties"]
        if rule.get("additionalProperties") is False and value.keys() - properties.keys():
            return False
        if not all(_valid(value[k], sub) for k, sub in properties.items() if k in value):
            return False
    if isinstance(value, list):
        if "minItems" in rule and len(value) < rule["minItems"]:
            return False
        if "maxItems" in rule and len(value) > rule["maxItems"]:
            return False
        if "items" in rule and not all(_valid(item, rule["items"]) for item in value):
            return False
    if "minimum" in rule and value < rule["minimum"]:
        return False
    if "maximum" in rule and value > rule["maximum"]:
        return False
    if "minLength" in rule and len(value) < rule["minLength"]:
        return False
    if "maxLength" in rule and len(value) > rule["maxLength"]:
        return False
    if "pattern" in rule and not re.fullmatch(rule["pattern"], value):
        return False
    if rule.get("format") == "date-time":
        try:
            _parse_iso_utc(value)
        except ValueError:
            return False
    return True


def _validate(value, name: str) -> None:
    if not _valid(value, _DEFS[name]):
        raise ValueError(f"Invalid V1 {name}")  # Never echo an untrusted payload.


def validate_event(event: dict) -> None:
    """Reject non-allowlisted fields and malformed envelopes before any mutation."""
    _validate(event, "MonitorEvent")


def _utc(value) -> datetime:
    if isinstance(value, str) and _valid(value, _DEFS["UtcTime"]):
        return _parse_iso_utc(value)
    if isinstance(value, datetime) and value.utcoffset() == timedelta(0):
        return value.astimezone(timezone.utc)
    raise ValueError("Expected a UTC timestamp")


def _wire_time(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value is not None else None


def _remove_fields(obj: dict, keys: tuple[str, ...]) -> None:
    for key in keys:
        obj.pop(key, None)


def _downgrade_source(obj: dict) -> None:
    source = obj.get("source")
    if source in _LEGACY_SOURCE_FALLBACK:
        obj["source"] = _LEGACY_SOURCE_FALLBACK[source]


def _strip_display_event_inplace(event: dict) -> None:
    _remove_fields(event["payload"], DISPLAY_FIELDS)


def _strip_display_snapshot_inplace(snapshot: dict) -> None:
    for run in snapshot["runs"]:
        _remove_fields(run, DISPLAY_FIELDS)
    for project in snapshot["projects"]:
        _remove_fields(project, DISPLAY_FIELDS)
        for task in project["tasks"]:
            _remove_fields(task, DISPLAY_FIELDS)


def _strip_telemetry_event_inplace(event: dict, *, compat_source: bool = True) -> None:
    payload = event["payload"]
    _remove_fields(payload, TELEMETRY_FIELDS)
    payload.pop("usage_summary", None)
    if compat_source:
        _downgrade_source(payload)


def _strip_telemetry_snapshot_inplace(snapshot: dict, *, compat_source: bool = True) -> None:
    snapshot.pop("usage_summary", None)
    for run in snapshot["runs"]:
        _remove_fields(run, TELEMETRY_FIELDS)
        if compat_source:
            _downgrade_source(run)


def _strip_usage_extensions_summary_inplace(usage: object) -> None:
    if not isinstance(usage, dict):
        return
    sources = usage.get("sources")
    if not isinstance(sources, list):
        return
    for item in sources:
        if isinstance(item, dict):
            _remove_fields(item, USAGE_SOURCE_EXT_FIELDS)


def has_usage_extensions_event(event: dict) -> bool:
    """Return True when a heartbeat event carries post-V1.0 UsageSourceSummary extension keys."""
    usage = event.get("payload", {}).get("usage_summary")
    if not isinstance(usage, dict):
        return False
    sources = usage.get("sources")
    if not isinstance(sources, list):
        return False
    return any(
        isinstance(item, dict) and any(k in item for k in USAGE_SOURCE_EXT_FIELDS)
        for item in sources
    )


def strip_usage_extensions_event(event: dict) -> dict:
    """Return a detached event keeping the original 9 V1 UsageSourceSummary fields only."""
    result = deepcopy(event)
    _strip_usage_extensions_summary_inplace(result.get("payload", {}).get("usage_summary"))
    return result


def strip_usage_extensions_snapshot(snapshot: dict) -> dict:
    """Return a detached snapshot keeping the original 9 V1 UsageSourceSummary fields only."""
    result = deepcopy(snapshot)
    _strip_usage_extensions_summary_inplace(result.get("usage_summary"))
    return result


def strip_display_fields_event(event: dict) -> dict:
    """Return a detached event without natural-language display labels."""
    result = deepcopy(event)
    _strip_display_event_inplace(result)
    return result


def strip_display_fields_snapshot(snapshot: dict) -> dict:
    """Return a detached snapshot without natural-language display labels."""
    result = deepcopy(snapshot)
    _strip_display_snapshot_inplace(result)
    return result


def strip_telemetry_fields_event(event: dict, *, compat_source: bool = True) -> dict:
    """Return a detached event without live telemetry extensions for older V1 peers."""
    result = deepcopy(event)
    _strip_telemetry_event_inplace(result, compat_source=compat_source)
    return result


def strip_telemetry_fields_snapshot(snapshot: dict, *, compat_source: bool = True) -> dict:
    """Return a detached snapshot without live telemetry extensions for older V1 viewers."""
    result = deepcopy(snapshot)
    _strip_telemetry_snapshot_inplace(result, compat_source=compat_source)
    return result


def project_event_for_features(event: dict, features: set[str] | frozenset[str]) -> dict:
    """Project one wire event to match the viewer's negotiated feature set."""
    keep_titles = FEATURE_DISPLAY_TITLES in features
    keep_telemetry = FEATURE_LIVE_TELEMETRY in features
    if keep_titles and keep_telemetry:
        return event
    result = deepcopy(event)
    if not keep_telemetry:
        _strip_telemetry_event_inplace(result, compat_source=True)
    if not keep_titles:
        _strip_display_event_inplace(result)
    return result


def project_snapshot_for_features(snapshot: dict, features: set[str] | frozenset[str]) -> dict:
    """Project one wire snapshot to match the viewer's negotiated feature set."""
    keep_titles = FEATURE_DISPLAY_TITLES in features
    keep_telemetry = FEATURE_LIVE_TELEMETRY in features
    if keep_titles and keep_telemetry:
        return snapshot
    result = deepcopy(snapshot)
    if not keep_telemetry:
        _strip_telemetry_snapshot_inplace(result, compat_source=True)
    if not keep_titles:
        _strip_display_snapshot_inplace(result)
    return result
