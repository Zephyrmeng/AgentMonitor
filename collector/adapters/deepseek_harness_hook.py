"""DeepSeek Harness (@deepseek-ai/dsh) read-only hook observation.

Strictly read-only V1 contract: never emits permission decisions, blocks, or control fields.
"""
from __future__ import annotations

import inspect
import re

from collector.activity import ACTIVITY_KINDS, classify_tool_activity, sanitize_activity_detail
from collector.redactor import alias, extract_prompt_title, sanitize_display_text
from shared.protocol.telemetry import classify_failure_reason

DSH_SOURCE = "deepseek_harness"

_HOOK_EVENT_MAP = {
    "SessionStart": "run.started",
    "UserPromptSubmit": "turn.started",
    "PreToolUse": "tool.started",
    "PostToolUse": "tool.finished",
    "PostToolUseFailure": "tool.failed",
    "PermissionRequest": "approval.requested",
    "ApprovalResolved": "approval.resolved",
    "PermissionResolved": "approval.resolved",
    "PermissionDenied": "tool.failed",
    "Elicitation": "reply.requested",
    "ElicitationResult": "reply.received",
    "Interrupt": "run.cancelled",
    "Notification": "run.observed",
    "JobRegistered": "run.observed",
    "JobSettled": "run.observed",
    "Stop": "turn.ended",
    "StopFailure": "stop_failure",
    "SubagentStart": "run.started",
    "SubagentStop": "turn.ended",
    "SessionEnd": "run.completed",
}

_ASK_TOOLS = frozenset({"askuserquestion", "ask_user_question", "ask_user", "ask_question", "question"})
_STOP_ERROR_REASONS = frozenset({
    "error", "api_error", "quota_exceeded", "rate_limited",
    "context_overflow", "max_turns", "tool_error", "insufficient_balance",
})
_VALID_TOOL_ERROR_CODES = ("timeout", "nonzero_exit", "denied", "unavailable", "other")
_TIMEOUT_RE = re.compile(r"\b(?:timed?\s*out|timeout|deadline\s+exceeded)\b", re.I)
_NONZERO_EXIT_RE = re.compile(
    r"\b(?:exit\s+(?:status|code)\s+[1-9]\d*|exited\s+with\s+(?:status|code)\s+[1-9]\d*|non-?zero)\b",
    re.I,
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
    elif isinstance(raw, dict):
        for key in ("error_code", "code", "name", "message", "error"):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                classified = _classify_error_text(val)
                if classified != "other" or val.strip() == "other":
                    return classified
    return "other"


def tool_error(record: dict) -> str | None:
    """Classify inline PostToolUse / PostToolUseFailure error payloads into a V1 ToolErrorCode."""
    candidates: list[dict] = []
    for key in ("tool_response", "tool_output", "tool_result"):
        val = record.get(key)
        if isinstance(val, dict):
            candidates.append(val)
    candidates.append(record)

    for fields in candidates:
        code = fields.get("error_code")
        if code in _VALID_TOOL_ERROR_CODES:
            return code
        if fields.get("timed_out") is True:
            return "timeout"
        exit_code = fields.get("exit_code", fields.get("exitCode", fields.get("returncode")))
        if type(exit_code) is int and exit_code != 0:
            return "nonzero_exit"
        raw_err = fields.get("error")
        if (isinstance(raw_err, str) and raw_err.strip()) or (isinstance(raw_err, dict) and raw_err):
            return _classify_error_text(raw_err)
        if (fields.get("isError") is True or fields.get("is_error") is True
                or fields.get("success") is False or raw_err):
            for text_key in ("stderr", "message", "content", "output"):
                text_val = fields.get(text_key)
                if isinstance(text_val, str) and text_val.strip():
                    return _classify_error_text(text_val)
            for resp_key in ("tool_response", "tool_output", "tool_result"):
                resp_val = record.get(resp_key)
                if isinstance(resp_val, str) and resp_val.strip():
                    return _classify_error_text(resp_val)
            return "other"
    return None


def _subagent_id(record: dict) -> str | None:
    for key in ("agent_id", "subagent_id", "child_session_id"):
        val = record.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_prompt_text(prompt: object) -> str | None:
    if isinstance(prompt, str):
        return prompt
    if isinstance(prompt, list):
        parts = [
            item.get("text", "")
            for item in prompt
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        joined = "\n".join(p for p in parts if p.strip())
        return joined or None
    return None


def _is_sync_ask_tool(record: dict) -> bool:
    tool_name = record.get("tool_name")
    if not isinstance(tool_name, str) or tool_name.strip().lower() not in _ASK_TOOLS:
        return False
    tool_input = record.get("tool_input")
    if isinstance(tool_input, dict) and tool_input.get("background") is True:
        return False
    return True


def _has_stop_error(record: dict) -> bool:
    if record.get("is_error") is True or record.get("isError") is True:
        return True
    status_code = record.get("status_code", record.get("statusCode"))
    if type(status_code) is int and status_code >= 400:
        return True
    for key in ("error", "error_details", "failure_reason"):
        val = record.get(key)
        if (isinstance(val, str) and val.strip()) or (isinstance(val, dict) and bool(val)):
            return True
    for key in ("stop_reason", "reason", "error_type"):
        val = record.get(key)
        if isinstance(val, str) and val.strip().lower() in _STOP_ERROR_REASONS:
            return True
    return False


def _normalize_turn(value: object) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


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


def _resolve_title(
    record: dict,
    name: str,
    session: str,
    *,
    is_subagent: bool,
    projected,
    title_lookup,
) -> str | None:
    for key in ("run_title", "session_title", "title"):
        title = sanitize_display_text(record.get(key), max_len=80)
        if title:
            return title
    if is_subagent:
        for key in ("agent_type", "agent_role", "agent_name", "description"):
            title = sanitize_display_text(record.get(key), max_len=80)
            if title:
                return title
        return None
    if name == "UserPromptSubmit":
        prompt_text = _extract_prompt_text(record.get("prompt"))
        if prompt_text:
            prompt_title = extract_prompt_title(prompt_text)
            if prompt_title:
                return prompt_title
    if projected is not None and getattr(projected, "title", None):
        proj_title = sanitize_display_text(projected.title, max_len=80)
        if proj_title:
            return proj_title
    if callable(title_lookup):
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


def _pending_hook_state(queue, run_id: str) -> str | None:
    db = getattr(queue, "db", None)
    if db is None:
        return None
    try:
        row = db.execute("SELECT closed, state FROM hook_sessions WHERE run=?", (run_id,)).fetchone()
        return row[1] if row and not row[0] else None
    except Exception:
        return None


def observe(
    record,
    redactor,
    queue,
    *,
    activity_classifier=classify_tool_activity,
    metadata_lookup=None,
    title_lookup=None,
):
    """Map one DeepSeek Harness hook stdin JSON object to a redacted V1 read-only observation."""
    if not isinstance(record, dict):
        return None
    session = record.get("session_id")
    name = record.get("hook_event_name")
    kind = _HOOK_EVENT_MAP.get(name) if isinstance(name, str) else None
    if not kind or not isinstance(session, str) or not session.strip():
        return None
    session = session.strip()

    explicit_subagent = name in ("SubagentStart", "SubagentStop")
    child = _subagent_id(record)
    if explicit_subagent and not child:
        return None  # Require explicit child identity so subagent events never close the parent run.
    is_subagent = explicit_subagent or (child is not None)

    projected = None
    if callable(metadata_lookup):
        try:
            projected = metadata_lookup(session)
        except Exception:
            projected = None

    raw_cwd = record.get("cwd")
    eff_cwd = (
        raw_cwd
        if isinstance(raw_cwd, str) and raw_cwd.strip()
        else (getattr(projected, "cwd", None) if projected is not None else None)
    )
    is_native_observer = (
        record.get("native_observer") is True
        or "supports_remote_control" in record
        or name in ("PermissionRequest", "ApprovalResolved", "PermissionResolved", "Elicitation", "ElicitationResult")
    )
    identity, project_name = redactor.independent_with_project_name(DSH_SOURCE, session, eff_cwd)
    identity["project_name"] = project_name
    identity["capabilities"] = {
        "approval_wait": "supported" if is_native_observer else "unsupported",
        "parent_relation": "supported",
    }

    if is_subagent:
        identity["parent_run_id"] = identity["run_id"]
        identity["run_id"] = alias("child", DSH_SOURCE, session, child)

    title = _resolve_title(
        record, name, session, is_subagent=is_subagent, projected=projected, title_lookup=title_lookup,
    )
    if title is not None:
        identity["run_title"] = title

    turn_str = _normalize_turn(record.get("turn_id") or record.get("prompt_id"))
    turn_alias = alias("turn", session, turn_str) if turn_str is not None else None

    sync_ask = _is_sync_ask_tool(record)
    if name == "PreToolUse" and sync_ask:
        kind = "reply.requested"
    elif name == "Stop" and _has_stop_error(record):
        kind = "stop_failure"

    error = None
    if name == "PostToolUseFailure":
        error = tool_error(record) or _classify_error_text(record.get("error"))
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
            reason=record.get("stop_reason") or record.get("reason") or record.get("failure_reason"),
            error_type=record.get("error_type"),
            is_interrupt=record.get("is_interrupt") is True,
            status_code=record.get("status_code", record.get("statusCode")),
        )

    request = record.get("request_id") or record.get("call_id")
    if name in ("PreToolUse", "PermissionRequest", "Elicitation") and not request:
        request = record.get("tool_use_id")

    prev_state = _pending_hook_state(queue, identity["run_id"])
    if name in ("PostToolUse", "PostToolUseFailure"):
        wait_req = request or record.get("tool_use_id")
        wait_req_alias = alias("request", wait_req) if isinstance(wait_req, str) and wait_req else None
        if sync_ask or prev_state == "awaiting_reply":
            if name == "PostToolUse" and error is None and sync_ask:
                kind = "reply.received"
                request = wait_req
            else:
                queue.observe_hook(dict(identity), "reply.received", turn=turn_alias, request=wait_req_alias, **extra)
        elif prev_state == "approval_requested":
            queue.observe_hook(dict(identity), "approval.resolved", turn=turn_alias, request=wait_req_alias, **extra)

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
