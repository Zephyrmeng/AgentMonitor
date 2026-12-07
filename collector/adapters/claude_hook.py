"""Claude Code read-only hook observation. Never emits approvals, blocks, or control actions."""
from __future__ import annotations

import inspect
import re

from collector.activity import ACTIVITY_KINDS, sanitize_activity_detail
from collector.redactor import alias, extract_prompt_title, sanitize_display_text
from shared.protocol.telemetry import classify_failure_reason

CLAUDE_SOURCE = "claude_code"

_HOOK_EVENT_MAP = {
    "SessionStart": "run.started",
    "UserPromptSubmit": "turn.started",
    "PreToolUse": "tool.started",
    "PostToolUse": "tool.finished",
    "PostToolUseFailure": "tool.failed",
    "PermissionRequest": "approval.requested",
    "PermissionDenied": "tool.failed",
    "Elicitation": "reply.requested",
    "ElicitationResult": "reply.received",
    "Stop": "turn.ended",
    "StopFailure": "stop_failure",
    "SubagentStart": "run.started",
    "SubagentStop": "turn.ended",
    "SessionEnd": "run.completed",
}

_VALID_TOOL_ERROR_CODES = ("timeout", "nonzero_exit", "denied", "unavailable", "other")
_TIMEOUT_RE = re.compile(r"\b(?:timed?\s*out|timeout|deadline\s+exceeded)\b", re.I)
_NONZERO_EXIT_RE = re.compile(
    r"\b(?:exit\s+(?:status|code)\s+[1-9]\d*|exited\s+with\s+(?:status|code)\s+[1-9]\d*|non-?zero)\b",
    re.I,
)
_DENIED_RE = re.compile(r"\b(?:denied|permission|blocked|not\s+allowed|unauthorized|forbidden|rejected)\b", re.I)
_UNAVAILABLE_RE = re.compile(r"\b(?:not\s+found|unavailable|connection\s+refused|unreachable|enoent)\b", re.I)
_WAIT_TOOLS = {"AskUserQuestion": "reply.requested", "ExitPlanMode": "approval.requested"}
_WAIT_RESOLVES = {"AskUserQuestion": "reply.received", "ExitPlanMode": "approval.resolved"}
_REPLY_NOTIFICATIONS = frozenset({"elicitation_dialog", "elicitation_url_dialog", "agent_needs_input"})


def _classify_error_text(raw: object, *, is_interrupt: bool = False) -> str:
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
    return "other" if is_interrupt else "other"


def tool_error(record: dict) -> str | None:
    """Classify a PostToolUse / PostToolUseFailure error into a V1 ToolErrorCode."""
    result = record.get("tool_response")
    if not isinstance(result, dict):
        result = {}
    for fields in (result, record):
        code = fields.get("error_code")
        if code in _VALID_TOOL_ERROR_CODES:
            return code
        if fields.get("timed_out") is True:
            return "timeout"
        exit_code = fields.get("exit_code", fields.get("exitCode"))
        if type(exit_code) is int and exit_code != 0:
            return "nonzero_exit"
        raw_err = fields.get("error")
        if isinstance(raw_err, str) and raw_err.strip():
            return _classify_error_text(raw_err, is_interrupt=fields.get("is_interrupt") is True)
        if (fields.get("isError") is True or fields.get("is_error") is True
                or fields.get("success") is False or raw_err):
            return "other"
    return None


def _subagent_id(record: dict) -> str | None:
    for key in ("agent_id", "subagent_id"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _hook_session_row(queue, run_id: str):
    db = getattr(queue, "db", None)
    if db is None:
        return None
    try:
        return db.execute(
            "SELECT turn, closed, state FROM hook_sessions WHERE run=?",
            (run_id,),
        ).fetchone()
    except Exception:
        return None


def _pending_hook_state(queue, run_id: str, expected_turn: str | None) -> str | None:
    row = _hook_session_row(queue, run_id)
    if not row or row[1]:
        return None
    if expected_turn is not None and row[0] != expected_turn:
        return None
    return row[2]


def _accepted_hook_kwargs(queue) -> tuple[bool, bool]:
    if hasattr(queue, "open_hook_sessions"):
        return True, True
    has_raw = hasattr(queue, "open_codex_sessions")
    try:
        params = inspect.signature(queue.observe_hook).parameters
    except (TypeError, ValueError):
        return has_raw, False
    has_var = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    return (has_raw or has_var or "raw_session_id" in params), (has_var or "failure_reason" in params)


def _resolve_title(record: dict, name: str, session: str, *, is_subagent: bool, title_lookup) -> str | None:
    for key in ("run_title", "session_title", "title"):
        title = sanitize_display_text(record.get(key), max_len=80)
        if title:
            return title
    if is_subagent:
        for key in ("agent_type", "agent_role", "description"):
            title = sanitize_display_text(record.get(key), max_len=80)
            if title:
                return title
        return None
    if name == "UserPromptSubmit":
        prompt_title = extract_prompt_title(record.get("prompt"))
        if prompt_title:
            return prompt_title
    if title_lookup is not None:
        return sanitize_display_text(title_lookup(session), max_len=80)
    return None


def _apply_activity(identity: dict, record: dict, name: str, kind: str, activity_classifier) -> None:
    if activity_classifier is None:
        return
    if name == "PreToolUse" and kind == "tool.started":
        classified = activity_classifier(record.get("tool_name"), record.get("tool_input"))
        if isinstance(classified, (tuple, list)) and len(classified) == 2:
            act, detail = classified
            if act in ACTIVITY_KINDS:
                identity["activity"] = act
                clean_detail = sanitize_activity_detail(detail)
                if clean_detail:
                    identity["activity_detail"] = clean_detail
    elif kind in ("turn.started", "tool.finished", "reply.received", "approval.resolved"):
        identity["activity"] = "thinking"


def _resolve_notification_kind(record: dict, queue, run_id: str, turn_alias: str | None) -> str | None:
    ntype = record.get("notification_type")
    if ntype == "idle_prompt":
        return "run.idle"
    if ntype == "permission_prompt":
        if _pending_hook_state(queue, run_id, turn_alias) == "approval_requested":
            return None
        return "approval.requested"
    if ntype in _REPLY_NOTIFICATIONS:
        if _pending_hook_state(queue, run_id, turn_alias) == "awaiting_reply":
            return None
        return "reply.requested"
    return None


def observe(record, redactor, queue, *, activity_classifier=None, title_lookup=None):
    """Map one Claude Code hook stdin JSON object to a redacted V1 read-only observation."""
    if not isinstance(record, dict):
        return None
    session = record.get("session_id")
    name = record.get("hook_event_name")
    if not isinstance(name, str) or not isinstance(session, str) or not session:
        return None

    is_notification = name == "Notification"
    kind = None if is_notification else _HOOK_EVENT_MAP.get(name)
    if not is_notification and not kind:
        return None

    explicit_subagent = name in ("SubagentStart", "SubagentStop")
    child = _subagent_id(record)
    if explicit_subagent and not child:
        return None  # Child identity is required so subagent events never close the parent run.
    is_subagent = explicit_subagent or (child is not None)

    identity, project_name = redactor.independent_with_project_name(CLAUDE_SOURCE, session, record.get("cwd"))
    identity["project_name"] = project_name

    if is_subagent:
        identity["parent_run_id"] = identity["run_id"]
        identity["run_id"] = alias("child", CLAUDE_SOURCE, session, child)
        identity["capabilities"]["parent_relation"] = "supported"

    # Filter out internal Claude Code prompt-suggestion / /btw ghost SubagentStop events.
    if name == "SubagentStop" and "agent_type" in record:
        raw_agent_type = record.get("agent_type")
        if isinstance(raw_agent_type, str) and not raw_agent_type.strip():
            if _hook_session_row(queue, identity["run_id"]) is None:
                return None

    turn = record.get("turn_id") or record.get("prompt_id")
    turn_alias = alias("turn", session, turn) if isinstance(turn, str) and turn else None

    if is_notification:
        kind = _resolve_notification_kind(record, queue, identity["run_id"], turn_alias)
        if not kind:
            return None
    elif name == "SessionEnd" and record.get("reason") == "prompt_input_exit":
        kind = "run.cancelled"

    title = _resolve_title(record, name, session, is_subagent=is_subagent, title_lookup=title_lookup)
    if title is not None:
        identity["run_title"] = title

    tool_name = record.get("tool_name")
    if name == "PreToolUse" and tool_name in _WAIT_TOOLS:
        kind = _WAIT_TOOLS[tool_name]

    error = None
    if name == "PermissionDenied":
        error = "denied"
    elif name == "PostToolUseFailure":
        error = tool_error(record) or _classify_error_text(
            record.get("error"), is_interrupt=record.get("is_interrupt") is True,
        )
    elif name == "PostToolUse":
        error = tool_error(record)
        if error:
            kind = "tool.failed"

    accept_raw_sid, accept_failure_reason = _accepted_hook_kwargs(queue)
    extra = {"raw_session_id": session} if accept_raw_sid else {}
    call_extra = dict(extra)
    if kind == "stop_failure" and accept_failure_reason:
        call_extra["failure_reason"] = classify_failure_reason(
            record.get("error") if "error" in record else record.get("error_details"),
            reason=record.get("reason"),
            error_type=record.get("error_type"),
            is_interrupt=record.get("is_interrupt") is True,
            status_code=record.get("status_code"),
        )

    # Clear unkeyed PermissionRequest / permission_prompt wait once execution resumes.
    is_progress = (
        name in ("PostToolUse", "PostToolUseFailure", "PermissionDenied")
        or (name == "PreToolUse" and kind == "tool.started" and isinstance(tool_name, str) and bool(tool_name.strip()))
    )
    if is_progress and _pending_hook_state(queue, identity["run_id"], turn_alias) == "approval_requested":
        queue.observe_hook(dict(identity), "approval.resolved", turn=turn_alias, request=None, **extra)

    request = record.get("request_id")
    if name in ("Elicitation", "ElicitationResult") and not request:
        request = record.get("elicitation_id")
    elif name == "PreToolUse" and kind in ("reply.requested", "approval.requested") and not request:
        request = record.get("tool_use_id")

    # Resolve AskUserQuestion / ExitPlanMode waits on their paired PostToolUse / PostToolUseFailure.
    if name in ("PostToolUse", "PostToolUseFailure") and tool_name in _WAIT_RESOLVES:
        resolve_kind = _WAIT_RESOLVES[tool_name]
        wait_req = request or record.get("tool_use_id")
        wait_req_alias = alias("request", wait_req) if isinstance(wait_req, str) and wait_req else None
        if name == "PostToolUse" and error is None:
            kind = resolve_kind
            request = wait_req
        else:
            queue.observe_hook(dict(identity), resolve_kind, turn=turn_alias, request=wait_req_alias, **extra)

    _apply_activity(identity, record, name, kind, activity_classifier)
    request_alias = alias("request", request) if isinstance(request, str) and request else None
    return queue.observe_hook(
        identity,
        kind,
        turn=turn_alias,
        request=request_alias,
        error=error,
        new_turn=name == "UserPromptSubmit",
        **call_extra,
    )
