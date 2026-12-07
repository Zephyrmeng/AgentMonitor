"""Offline schema validation and mixed-version feature projection helpers for V1."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from math import isfinite
from pathlib import Path
import re

_DEFS = json.loads(Path(__file__).with_name("schema.json").read_text(encoding="utf-8"))["$defs"]
DISPLAY_FIELDS = ("project_name", "task_title", "run_title")
TELEMETRY_FIELDS = ("activity", "activity_detail")
ACTIVITY_KINDS = tuple(_DEFS["ActivityKind"]["enum"])
SOURCES = tuple(_DEFS["Source"]["enum"])
FEATURE_DISPLAY_TITLES = "display_titles"
FEATURE_LIVE_TELEMETRY = "live_telemetry"
_LEGACY_SOURCE_FALLBACK = {
    "claude_code": "codex_cli",
    "workbuddy": "codex_cli",
    "kimi_code": "codex_cli",
    "zcode": "codex_cli",
    "qwen_code": "codex_cli",
    "qoder": "codex_cli",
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
