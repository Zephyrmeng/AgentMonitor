"""ZCode read-only hook observation. Never emits approvals, blocks, or control actions."""
from __future__ import annotations

import inspect
import re

from collector.activity import ACTIVITY_KINDS, classify_tool_activity, sanitize_activity_detail
from collector.redactor import alias, extract_prompt_title, sanitize_display_text

ZCODE_SOURCE = "zcode"

_HOOK_EVENT_MAP = {
    "SessionStart": "run.started",
    "UserPromptSubmit": "turn.started",
    "PreToolUse": "tool.started",
    "PermissionRequest": "approval.requested",
    "PostToolUse": "tool.finished",
    "PostToolUseFailure": "tool.failed",
    "Stop": "turn.ended",
}

_ASK_TOOLS = frozenset({"askuserquestion", "ask_user_question"})
_VALID_TOOL_ERROR_CODES = ("timeout", "nonzero_exit", "denied", "unavailable", "other")
_TIMEOUT_RE = re.compile(r"\b(?:timed?\s*out|timeout|deadline\s+exceeded)\b", re.I)
_NONZERO_EXIT_RE = re.compile(
    r"\b(?:exit\s+(?:status|code)\s+[1-9]\d*|exited\s+with\s+(?:status|code)\s+[1-9]\d*|non-?zero)\b", re.I,
)
_DENIED_RE = re.compile(r"\b(?:denied|permission|blocked|not\s+allowed|unauthorized|forbidden|rejected)\b", re.I)
_UNAVAILABLE_RE = re.compile(r"\b(?:not\s+found|unavailable|connection\s+refused|unreachable|enoent)\b", re.I)


def _classify_error_text(raw: object) -> str:
    if isinstance(raw, str):
        text = raw.strip()
        if text in _VALID_TOOL_ERROR_CODES:
            return text
        if text:
            if _TIMEOUT_RE.search(text):
                return "timeout"
            if _NONZERO_EXIT_RE.search(text):
                return "nonzero_exit"
            if _DENIED_RE.search(text):
                return "denied"
            if _UNAVAILABLE_RE.search(text):
                return "unavailable"
    return "other"


def classify_zcode_failure(record: dict) -> str:
    """Classify ZCode PostToolUseFailure into a closed V1 ToolErrorCode without leaking text."""
    if record.get("isInterrupt") is True or record.get("is_interrupt") is True:
        return "other"
    details = record.get("error_details") if isinstance(record.get("error_details"), dict) else {}
    for candidate in (details.get("type"), record.get("error"), details.get("message")):
        if isinstance(candidate, str) and candidate.strip():
            code = _classify_error_text(candidate)
            if code != "other":
                return code
    return "other"


def _post_tool_error(record: dict) -> str | None:
    resp = record.get("toolResponse") if "toolResponse" in record else record.get("tool_response")
    if not isinstance(resp, dict):
        return None
    code = resp.get("error_code")
    if code in _VALID_TOOL_ERROR_CODES:
        return code
    if resp.get("timed_out") is True:
        return "timeout"
    exit_code = resp.get("exit_code", resp.get("exitCode"))
    if type(exit_code) is int and exit_code != 0:
        return "nonzero_exit"
    if resp.get("isError") is True or resp.get("is_error") is True or resp.get("success") is False:
        return _classify_error_text(resp.get("error"))
    return None


def _pending_hook_state(queue, run_id: str, expected_turn: str | None) -> str | None:
    db = getattr(queue, "db", None)
    if db is None:
        return None
    try:
        row = db.execute("SELECT turn, closed, state FROM hook_sessions WHERE run=?", (run_id,)).fetchone()
    except Exception:
        return None
    if not row or row[1]:
        return None
    if expected_turn is not None and row[0] != expected_turn:
        return None
    return row[2]


def _supports_raw_session_id(queue) -> bool:
    if hasattr(queue, "open_codex_sessions"):
        return True
    try:
        params = inspect.signature(queue.observe_hook).parameters
    except (TypeError, ValueError):
        return False
    return "raw_session_id" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _apply_activity(identity: dict, tool_name, tool_input, name: str, kind: str, activity_classifier) -> None:
    if activity_classifier is None:
        return
    if name == "PreToolUse" and kind == "tool.started":
        classified = activity_classifier(tool_name, tool_input)
        if isinstance(classified, (tuple, list)) and len(classified) == 2:
            act, detail = classified
            if act in ACTIVITY_KINDS:
                identity["activity"] = act
                clean_detail = sanitize_activity_detail(detail)
                if clean_detail:
                    identity["activity_detail"] = clean_detail
    elif kind in ("turn.started", "tool.finished", "reply.received", "approval.resolved"):
        identity["activity"] = "thinking"


def observe(record, redactor, queue, *, activity_classifier=classify_tool_activity, title_lookup=None):
    """Map one ZCode hook stdin JSON object (camelCase/snake_case) to a V1 read-only observation."""
    if not isinstance(record, dict):
        return None
    name = record.get("hookEventName") or record.get("hook_event_name")
    session = record.get("sessionId") or record.get("session_id")
    kind = _HOOK_EVENT_MAP.get(name)
    if not kind or not isinstance(session, str) or not session:
        return None

    if name == "SessionStart" and record.get("source") == "compact":
        kind = "run.observed"

    identity, project_name = redactor.independent_with_project_name(ZCODE_SOURCE, session, record.get("cwd"))
    identity["project_name"] = project_name
    identity["capabilities"] = {"approval_wait": "supported", "parent_relation": "unknown"}

    title = None
    for key in ("runTitle", "sessionTitle", "run_title", "session_title", "title"):
        cand = sanitize_display_text(record.get(key), max_len=80)
        if cand:
            title = cand
            break
    if title is None and name == "UserPromptSubmit":
        title = extract_prompt_title(record.get("prompt"))
    if title is None and title_lookup is not None:
        title = sanitize_display_text(title_lookup(session), max_len=80)
    if title is not None:
        identity["run_title"] = title

    turn = record.get("turnId") or record.get("turn_id")
    turn_alias = alias("turn", session, turn) if isinstance(turn, str) and turn else None
    tool_name = record.get("toolName") or record.get("tool_name")
    tool_input = record.get("toolInput") if "toolInput" in record else record.get("tool_input")
    tool_call_id = record.get("toolCallId") or record.get("tool_use_id")
    raw_req_id = record.get("requestId") or record.get("request_id")
    is_ask = isinstance(tool_name, str) and tool_name.strip().lower() in _ASK_TOOLS

    # ZCode AskUserQuestion emits PreToolUse -> PermissionRequest -> PostToolUse.
    # Keep PreToolUse as tool.started and map PermissionRequest(AskUserQuestion) to reply.requested.
    if name == "PermissionRequest" and is_ask:
        kind = "reply.requested"

    error = None
    if name == "PostToolUseFailure":
        error = classify_zcode_failure(record)
    elif name == "PostToolUse":
        error = _post_tool_error(record)
        if error:
            kind = "tool.failed"

    extra = {"raw_session_id": session} if _supports_raw_session_id(queue) else {}

    # Align wait resolution on toolCallId so approval_requested / awaiting_reply clears immediately on tool finish.
    if name in ("PostToolUse", "PostToolUseFailure"):
        wait_req = tool_call_id if isinstance(tool_call_id, str) and tool_call_id else (
            raw_req_id if isinstance(raw_req_id, str) and raw_req_id else None
        )
        wait_alias = alias("request", wait_req) if wait_req else None
        pending_state = _pending_hook_state(queue, identity["run_id"], turn_alias)
        if is_ask:
            queue.observe_hook(dict(identity), "reply.received", turn=turn_alias, request=wait_alias, **extra)
        elif pending_state in ("approval_requested", "awaiting_reply"):
            queue.observe_hook(dict(identity), "activity.confirmed", turn=turn_alias, request=wait_alias, **extra)

    request = None
    if name == "PermissionRequest":
        request = tool_call_id or raw_req_id

    _apply_activity(identity, tool_name, tool_input, name, kind, activity_classifier)
    request_alias = alias("request", request) if isinstance(request, str) and request else None
    return queue.observe_hook(
        identity,
        kind,
        turn=turn_alias,
        request=request_alias,
        error=error,
        new_turn=name == "UserPromptSubmit",
        **extra,
    )
