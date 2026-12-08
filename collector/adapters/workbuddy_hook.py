"""WorkBuddy read-only hook observation. Never emits approvals, blocks, or control actions."""
from __future__ import annotations

import inspect
import os
import re

from collector.activity import ACTIVITY_KINDS, classify_tool_activity, sanitize_activity_detail
from collector.local_titles_extra import WorkBuddyLocalMetadata
from collector.redactor import alias, extract_prompt_title, sanitize_display_text

WORKBUDDY_SOURCE = "workbuddy"

_HOOK_EVENT_MAP = {
    "SessionStart": "run.started",
    "UserPromptSubmit": "turn.started",
    "PreToolUse": "tool.started",
    "PostToolUse": "tool.finished",
    "PostToolUseFailure": "tool.failed",
    "PermissionRequest": "approval.requested",
    "Stop": "turn.ended",
    "StopFailure": "stop_failure",
    "SubagentStart": "run.started",
    "SubagentStop": "turn.ended",
    "SessionEnd": "run.completed",
}

_ASK_USER_TOOLS = frozenset({
    "askuserquestion",
    "ask_user_question",
    "askfollowupquestion",
    "ask_followup_question",
    "pick_location",
})
_REPLY_NOTIFICATIONS = frozenset({"elicitation_dialog", "agent_needs_input"})
_VALID_TOOL_ERROR_CODES = ("timeout", "nonzero_exit", "denied", "unavailable", "other")
_TIMEOUT_RE = re.compile(r"\b(?:timed?\s*out|timeout|deadline\s+exceeded)\b", re.I)
_NONZERO_EXIT_RE = re.compile(
    r"\b(?:exit\s+(?:status|code)\s+[1-9]\d*|exited\s+with\s+(?:status|code)\s+[1-9]\d*|non-?zero)\b", re.I,
)
_DENIED_RE = re.compile(r"\b(?:denied|permission|blocked|not\s+allowed|unauthorized|forbidden|rejected)\b", re.I)
_UNAVAILABLE_RE = re.compile(r"\b(?:not\s+found|unavailable|connection\s+refused|unreachable|enoent)\b", re.I)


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
    """Classify a WorkBuddy PostToolUse / PostToolUseFailure error into a V1 ToolErrorCode."""
    result = record.get("tool_response")
    if not isinstance(result, dict):
        result = {}
    for fields in (result, record):
        for key in ("error_code", "tool_error_code"):
            code = fields.get(key)
            if code in _VALID_TOOL_ERROR_CODES:
                return code
        if fields.get("timed_out") is True:
            return "timeout"
        exit_code = fields.get("exit_code", fields.get("exitCode"))
        if type(exit_code) is int and exit_code != 0:
            return "nonzero_exit"
        for text_key in ("error", "tool_error_code", "tool_error_name"):
            raw_err = fields.get(text_key)
            if isinstance(raw_err, str) and raw_err.strip():
                return _classify_error_text(raw_err, is_interrupt=fields.get("is_interrupt") is True)
        if (fields.get("isError") is True or fields.get("is_error") is True
                or fields.get("success") is False or fields.get("error")):
            return "other"
    return None


def _is_ask_tool(tool_name: object) -> bool:
    return isinstance(tool_name, str) and tool_name.strip().lower() in _ASK_USER_TOOLS


def _subagent_id(record: dict) -> str | None:
    for key in ("agent_id", "subagent_id"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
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
    if ntype in _REPLY_NOTIFICATIONS:
        if _pending_hook_state(queue, run_id, turn_alias) == "awaiting_reply":
            return None
        return "reply.requested"
    return None  # Ignore permission_prompt when PermissionRequest is subscribed to prevent duplicates.


def observe(
    record, redactor, queue, *, activity_classifier=classify_tool_activity, title_lookup=None, metadata_lookup=None,
    source: str = WORKBUDDY_SOURCE,
):
    """Map one WorkBuddy hook stdin JSON object to a redacted V1 read-only observation."""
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
        return None
    is_subagent = explicit_subagent or (child is not None)

    meta_loaded = False
    cached_meta = WorkBuddyLocalMetadata()

    def local_meta() -> WorkBuddyLocalMetadata:
        nonlocal meta_loaded, cached_meta
        if not meta_loaded:
            meta_loaded = True
            lookup = metadata_lookup or title_lookup
            if lookup is not None:
                res = lookup(session)
                if isinstance(res, WorkBuddyLocalMetadata):
                    cached_meta = res
                elif isinstance(res, str):
                    cached_meta = WorkBuddyLocalMetadata(title=res)
        return cached_meta

    cwd = record.get("cwd")
    if not isinstance(cwd, str) or not cwd.strip():
        cwd = os.environ.get("CODEBUDDY_PROJECT_DIR") or os.environ.get("CLAUDE_PROJECT_DIR") or None
    if not isinstance(cwd, str) or not cwd.strip():
        cwd = local_meta().cwd

    identity, project_name = redactor.independent_with_project_name(source, session, cwd)
    identity["project_name"] = project_name
    identity["capabilities"]["approval_wait"] = "supported"

    if is_subagent:
        identity["parent_run_id"] = identity["run_id"]
        identity["run_id"] = alias("child", source, session, child)
        identity["capabilities"]["parent_relation"] = "supported"

    turn = record.get("turn_id") or record.get("prompt_id")
    turn_alias = alias("turn", session, turn) if isinstance(turn, str) and turn else None

    if is_notification:
        kind = _resolve_notification_kind(record, queue, identity["run_id"], turn_alias)
        if not kind:
            return None
    elif name == "SessionEnd" and record.get("reason") in ("cancelled", "prompt_input_exit", "interrupt"):
        kind = "run.cancelled"

    title = None
    for key in ("run_title", "session_title", "title"):
        cand = sanitize_display_text(record.get(key), max_len=80)
        if cand:
            title = cand
            break
    if title is None and is_subagent:
        for key in ("agent_type", "agent_role", "description"):
            cand = sanitize_display_text(record.get(key), max_len=80)
            if cand:
                title = cand
                break
    elif title is None:
        if name == "UserPromptSubmit" and record.get("is_internal_continuation") is not True:
            title = extract_prompt_title(record.get("prompt"))
        if title is None:
            title = sanitize_display_text(local_meta().title, max_len=80)
    if title is not None:
        identity["run_title"] = title

    tool_name = record.get("tool_name")
    is_ask = _is_ask_tool(tool_name)
    if name == "PreToolUse" and is_ask:
        kind = "reply.requested"

    error = None
    if name == "PostToolUseFailure":
        error = tool_error(record) or _classify_error_text(
            record.get("error"), is_interrupt=record.get("is_interrupt") is True,
        )
    elif name == "PostToolUse":
        error = tool_error(record)
        if error:
            kind = "tool.failed"

    extra = {"raw_session_id": session} if _supports_raw_session_id(queue) else {}
    raw_req = record.get("request_id") or record.get("tool_use_id") or record.get("call_id")

    # Resolve open PermissionRequest approval wait when execution resumes or tool completes.
    is_progress = (
        name in ("PostToolUse", "PostToolUseFailure")
        or (name == "PreToolUse" and kind == "tool.started" and isinstance(tool_name, str) and bool(tool_name.strip()))
    )
    if is_progress and _pending_hook_state(queue, identity["run_id"], turn_alias) == "approval_requested":
        resolve_req = (
            alias("request", raw_req)
            if name in ("PostToolUse", "PostToolUseFailure") and isinstance(raw_req, str) and raw_req
            else None
        )
        queue.observe_hook(dict(identity), "approval.resolved", turn=turn_alias, request=resolve_req, **extra)

    request = None
    if kind in ("approval.requested", "reply.requested"):
        request = raw_req

    if name in ("PostToolUse", "PostToolUseFailure") and is_ask:
        wait_req_alias = alias("request", raw_req) if isinstance(raw_req, str) and raw_req else None
        if name == "PostToolUse" and error is None:
            kind = "reply.received"
            request = raw_req
        else:
            queue.observe_hook(dict(identity), "reply.received", turn=turn_alias, request=wait_req_alias, **extra)

    _apply_activity(identity, record, name, kind, activity_classifier)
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
