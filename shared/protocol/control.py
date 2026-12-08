"""Closed vocabulary and strict payload validation for the V1.3 control-v2 feature."""

from __future__ import annotations

from datetime import datetime, timezone
import re

FEATURE_CONTROL_V2 = "control_v2"
CONTROL_SCOPES = ("read_only", "answer_only", "control")
CONTROL_KINDS = ("approve", "deny", "reply", "cancel")
ACTION_KINDS = ("approval", "question")
DELIVERY_STATES = ("confirmed", "none", "unknown")
COMMAND_STATUSES = (
    "reserved",
    "dispatching",
    "applied",
    "rejected",
    "expired",
    "already_resolved",
    "unknown",
)
RISK_LEVELS = ("low", "medium", "high")

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")
_UTC_RE = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,6}))?Z\Z"
)
_DEFAULT_KINDS = {"approval": ("approve", "deny", "cancel"), "question": ("reply", "cancel")}
_COMMAND_FIELDS = frozenset(
    {"command_id", "action_id", "kind", "expected_created_at", "answer_text", "reason", "client_sent_at"}
)
_ACTION_FIELDS = frozenset(
    {
        "action_id", "run_id", "source", "action_kind", "title", "created_at", "expires_at",
        "request_id", "tool_name", "summary", "detail", "options", "allowed_kinds",
        "risk_level", "project_name", "can_fallback_local",
    }
)


def utc_now_iso(now_ts: float | None = None) -> str:
    """Return the current (or supplied) UTC instant with microsecond precision and a Z suffix."""
    moment = datetime.now(timezone.utc) if now_ts is None else datetime.fromtimestamp(now_ts, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_utc_timestamp(value: object) -> datetime:
    """Parse a strict UTC ISO-8601 string ending in Z; anything else raises ValueError."""
    if type(value) is not str:
        raise ValueError("UTC timestamp must be a string")
    match = _UTC_RE.fullmatch(value)
    if match is None:
        raise ValueError("Invalid UTC timestamp")
    base, frac = match.groups()
    return datetime.fromisoformat(base + (f".{frac.ljust(6, '0')}+00:00" if frac else "+00:00"))


def _require_text(value: object, *, name: str, max_len: int, min_len: int = 1) -> str:
    if type(value) is not str or not min_len <= len(value) <= max_len or "\x00" in value:
        raise ValueError(f"Invalid {name}")
    return value


def _require_enum(value: object, allowed: tuple[str, ...], name: str) -> str:
    if type(value) is not str or value not in allowed:
        raise ValueError(f"Invalid {name}")
    return value


def _require_id(value: object, *, name: str, max_len: int = 128) -> str:
    pattern = _RUN_ID_RE if max_len > 128 else _ID_RE
    if type(value) is not str or pattern.fullmatch(value) is None:
        raise ValueError(f"Invalid {name}")
    return value


def _require_utc(value: object, name: str) -> str:
    if type(value) is not str:
        raise ValueError(f"Invalid {name}")
    parse_utc_timestamp(value)
    return value


def validate_scope(scope: object) -> str:
    """Return a CONTROL_SCOPES member or raise ValueError."""
    return _require_enum(scope, CONTROL_SCOPES, "scope")


def scope_allows_kind(scope: object, kind: object) -> bool:
    """Return True when the device scope permits the control kind; never raises."""
    if type(scope) is not str or type(kind) is not str or kind not in CONTROL_KINDS:
        return False
    if scope == "control":
        return True
    return scope == "answer_only" and kind == "reply"


def allowed_kinds_for_action(
    action_kind: str,
    scope: str,
    action_allowed_kinds: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Return the action's ordered allowed kinds filtered by the device scope."""
    base = tuple(action_allowed_kinds) if action_allowed_kinds is not None else _DEFAULT_KINDS.get(action_kind, ())
    return [kind for kind in base if scope_allows_kind(scope, kind)]


def validate_control_command(payload: object) -> dict:
    """Validate and normalize one phone-originated control command (strict whitelist)."""
    if not isinstance(payload, dict):
        raise ValueError("Control command must be an object")
    if any(type(key) is not str or key not in _COMMAND_FIELDS for key in payload):
        raise ValueError("Unknown control command field")
    for name in ("command_id", "action_id", "kind", "expected_created_at"):
        if name not in payload:
            raise ValueError(f"Missing {name}")
    command = {
        "command_id": _require_id(payload["command_id"], name="command_id"),
        "action_id": _require_id(payload["action_id"], name="action_id"),
        "kind": _require_enum(payload["kind"], CONTROL_KINDS, "kind"),
        "expected_created_at": _require_utc(payload["expected_created_at"], "expected_created_at"),
    }
    answer = payload.get("answer_text")
    if command["kind"] == "reply":
        answer = _require_text(answer, name="answer_text", max_len=4096)
        if not answer.strip():
            raise ValueError("Invalid answer_text")
        command["answer_text"] = answer
    elif answer is not None:
        raise ValueError("answer_text is only allowed for reply commands")
    reason = payload.get("reason")
    if reason is not None:
        command["reason"] = _require_text(reason, name="reason", max_len=512, min_len=0)
    sent_at = payload.get("client_sent_at")
    if sent_at is not None:
        command["client_sent_at"] = _require_utc(sent_at, "client_sent_at")
    return command


def validate_pending_action(action: object) -> dict:
    """Validate and normalize one pending action surfaced to phones (strict whitelist)."""
    if not isinstance(action, dict):
        raise ValueError("Pending action must be an object")
    if any(type(key) is not str or key not in _ACTION_FIELDS for key in action):
        raise ValueError("Unknown pending action field")
    for name in ("action_id", "run_id", "source", "action_kind", "title", "created_at", "expires_at"):
        if name not in action:
            raise ValueError(f"Missing {name}")
    created_at = _require_utc(action["created_at"], "created_at")
    expires_at = _require_utc(action["expires_at"], "expires_at")
    if parse_utc_timestamp(expires_at) < parse_utc_timestamp(created_at):
        raise ValueError("expires_at precedes created_at")
    result = {
        "action_id": _require_id(action["action_id"], name="action_id"),
        "run_id": _require_id(action["run_id"], name="run_id", max_len=256),
        "source": _require_text(action["source"], name="source", max_len=64),
        "action_kind": _require_enum(action["action_kind"], ACTION_KINDS, "action_kind"),
        "title": _require_text(action["title"], name="title", max_len=256),
        "created_at": created_at,
        "expires_at": expires_at,
        "can_fallback_local": True,
    }
    if action.get("request_id") is not None:
        result["request_id"] = _require_id(action["request_id"], name="request_id")
    for name, limit in (("tool_name", 128), ("summary", 1024), ("detail", 2048), ("project_name", 128)):
        if action.get(name) is not None:
            result[name] = _require_text(action[name], name=name, max_len=limit, min_len=0)
    options = action.get("options")
    if options is not None:
        if not isinstance(options, list) or len(options) > 16:
            raise ValueError("Invalid options")
        result["options"] = [
            _require_text(item, name="options item", max_len=256, min_len=0) for item in options
        ]
    allowed = action.get("allowed_kinds")
    if allowed is None:
        result["allowed_kinds"] = list(_DEFAULT_KINDS[result["action_kind"]])
    else:
        if not isinstance(allowed, list) or not allowed:
            raise ValueError("Invalid allowed_kinds")
        result["allowed_kinds"] = [
            _require_enum(kind, CONTROL_KINDS, "allowed_kinds item") for kind in allowed
        ]
    if action.get("risk_level") is not None:
        result["risk_level"] = _require_enum(action["risk_level"], RISK_LEVELS, "risk_level")
    fallback = action.get("can_fallback_local", True)
    if type(fallback) is not bool:
        raise ValueError("Invalid can_fallback_local")
    result["can_fallback_local"] = fallback
    return result
