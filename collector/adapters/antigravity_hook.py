"""Antigravity 2.38 protojson. Invocation boundaries need not be conversation turns."""
from __future__ import annotations

import inspect
import re

from collector.activity import ACTIVITY_KINDS, classify_tool_activity, sanitize_activity_detail
from collector.local_titles import AntigravityLocalMetadata
from collector.redactor import alias, sanitize_display_text
from shared.protocol.telemetry import classify_failure_reason

_VALID_TOOL_ERROR_CODES = ("timeout", "nonzero_exit", "denied", "unavailable", "other")
_FAILED_STOP_REASONS = frozenset({
    "ERROR",
    "MAX_INVOCATIONS",
    "MAX_FORCED_INVOCATIONS",
    "MAX_TOKEN_BUDGET_EXCEEDED",
})
_TIMEOUT_RE = re.compile(r"\b(?:timed?\s*out|timeout|deadline\s+exceeded)\b", re.I)
_NONZERO_EXIT_RE = re.compile(
    r"\b(?:exit\s+(?:status|code)\s+[1-9]\d*|exited\s+with\s+(?:status|code)\s+[1-9]\d*|non-?zero)\b",
    re.I,
)
_DENIED_RE = re.compile(r"\b(?:denied|permission|blocked|not\s+allowed|unauthorized|forbidden|rejected)\b", re.I)
_UNAVAILABLE_RE = re.compile(r"\b(?:not\s+found|unavailable|connection\s+refused|unreachable|enoent)\b", re.I)


def _extract_tool_call(record: dict):
    tool_call = record.get("toolCall") if isinstance(record.get("toolCall"), dict) else {}
    tool_name = (
        record.get("toolName") or record.get("tool_name")
        or tool_call.get("name") or tool_call.get("toolName") or tool_call.get("tool_name")
    )
    if "toolInput" in record:
        tool_input = record.get("toolInput")
    elif "tool_input" in record:
        tool_input = record.get("tool_input")
    elif "args" in tool_call:
        tool_input = tool_call.get("args")
    elif "arguments" in tool_call:
        tool_input = tool_call.get("arguments")
    else:
        tool_input = tool_call.get("input")
    return tool_name, tool_input


def _extract_cwd(record: dict) -> str | None:
    cwd = record.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return cwd
    workspaces = record.get("workspacePaths")
    if isinstance(workspaces, list):
        for path in workspaces:
            if isinstance(path, str) and path.strip():
                return path
    return None


def classify_antigravity_error(raw_error: object) -> str | None:
    """Map Antigravity PostToolUse error into a closed V1 ToolErrorCode without leaking text."""
    if raw_error is None or raw_error is False:
        return None
    if isinstance(raw_error, dict):
        code = raw_error.get("error_code") or raw_error.get("code")
        if code in _VALID_TOOL_ERROR_CODES:
            return code
        if raw_error.get("timed_out") is True:
            return "timeout"
        exit_code = raw_error.get("exit_code", raw_error.get("exitCode"))
        if type(exit_code) is int and exit_code != 0:
            return "nonzero_exit"
        raw_text = raw_error.get("message") or raw_error.get("error") or ""
        if not isinstance(raw_text, str) or not raw_text.strip():
            return "other"
    elif isinstance(raw_error, str):
        raw_text = raw_error.strip()
        if not raw_text:
            return None
        if raw_text in _VALID_TOOL_ERROR_CODES:
            return raw_text
    else:
        return "other"

    if _TIMEOUT_RE.search(raw_text):
        return "timeout"
    if _NONZERO_EXIT_RE.search(raw_text):
        return "nonzero_exit"
    if _DENIED_RE.search(raw_text):
        return "denied"
    if _UNAVAILABLE_RE.search(raw_text):
        return "unavailable"
    return "other"


def _has_stop_error(raw_error: object) -> bool:
    if raw_error is None or isinstance(raw_error, bool):
        return False
    if isinstance(raw_error, str):
        return bool(raw_error.strip())
    if isinstance(raw_error, dict):
        for val in raw_error.values():
            if _has_stop_error(val):
                return True
        return False
    if isinstance(raw_error, (list, tuple, set)):
        return any(_has_stop_error(item) for item in raw_error)
    return True


def _resolve_stop_outcome(record: dict, *, is_subagent: bool = False) -> tuple[str, str | None]:
    raw_reason = record.get("terminationReason")
    reason = ""
    if isinstance(raw_reason, str) and raw_reason.strip():
        reason = raw_reason.strip().upper().removeprefix("EXECUTOR_TERMINATION_REASON_")
    if reason == "USER_CANCELED":
        return "run.cancelled", None
    raw_error = record.get("error")
    has_error = _has_stop_error(raw_error)
    if reason in _FAILED_STOP_REASONS or has_error:
        return "turn.failed", classify_failure_reason(
            raw_error if has_error else None,
            reason=reason or None,
            error_type=record.get("errorType") or record.get("error_type"),
            status_code=record.get("statusCode") or record.get("status_code"),
        )
    if reason == "TERMINAL_CUSTOM_HOOK":
        return "run.idle", None
    fully_idle = record.get("fullyIdle")
    continuation_active = record.get("continuationActive") is True
    if fully_idle is False:
        return ("run.observed", None) if (continuation_active or is_subagent) else ("run.idle", None)
    if fully_idle is None and continuation_active:
        return "run.observed", None
    return "turn.ended", None


def _resolve_stop_kind(record: dict) -> str:
    return _resolve_stop_outcome(record)[0]


def _accepted_hook_kwargs(queue) -> tuple[bool, bool]:
    if hasattr(queue, "open_hook_sessions"):
        return True, True
    try:
        params = inspect.signature(queue.observe_hook).parameters
    except (TypeError, ValueError):
        return False, False
    has_var = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    return (has_var or "raw_session_id" in params), (has_var or "failure_reason" in params)


def _apply_activity(
    identity: dict, record: dict, name: str, kind: str, activity_classifier, *, is_subagent: bool = False,
) -> None:
    if name == "Stop" and kind == "run.observed" and is_subagent and record.get("fullyIdle") is False:
        identity["activity"] = "executing"
        identity["activity_detail"] = "等待后台任务完成"
        return
    if activity_classifier is None:
        return
    if name in ("PreToolUse", "PostToolUse") and kind in ("tool.started", "tool.finished"):
        tool_name, tool_input = _extract_tool_call(record)
        if isinstance(tool_name, str) and tool_name.strip():
            classified = activity_classifier(tool_name, tool_input)
            if isinstance(classified, (tuple, list)) and len(classified) == 2:
                act, detail = classified
                if act in ACTIVITY_KINDS:
                    identity["activity"] = act
                    clean_detail = sanitize_activity_detail(detail)
                    if clean_detail:
                        identity["activity_detail"] = clean_detail
                    return
        if kind == "tool.finished":
            identity["activity"] = "thinking"
    elif kind == "turn.started":
        identity["activity"] = "thinking"


def observe(
    record, redactor, queue, *, title_lookup=None, metadata_lookup=None, activity_classifier=classify_tool_activity,
):
    if not isinstance(record, dict):
        return None
    name = record.get("hookEventName")
    session = record.get("conversationId")
    if not isinstance(session, str) or not session:
        return None
    kind = {
        "SessionStart": "run.started",
        "PreInvocation": "turn.started",
        "PostInvocation": "run.observed",
        "PreToolUse": "tool.started",
        "PostToolUse": "tool.finished",
        "Stop": "turn.ended",
    }.get(name)
    if not kind:
        return None

    meta_loaded = False
    cached_meta = AntigravityLocalMetadata()

    def local_meta() -> AntigravityLocalMetadata:
        nonlocal meta_loaded, cached_meta
        if not meta_loaded:
            meta_loaded = True
            if metadata_lookup is not None:
                res = metadata_lookup(session)
                if isinstance(res, AntigravityLocalMetadata):
                    cached_meta = res
        return cached_meta

    identity, project_name = redactor.independent_with_project_name("antigravity", session, _extract_cwd(record))
    identity["project_name"] = project_name

    raw_parent = record.get("parentConversationId") or record.get("parent_conversation_id")
    frozen = queue.frozen_identity(identity["run_id"]) if hasattr(queue, "frozen_identity") else None
    if isinstance(raw_parent, str) and raw_parent.strip() and raw_parent.strip() != session:
        identity["parent_run_id"] = alias("run", "antigravity", raw_parent.strip())
        identity["capabilities"]["parent_relation"] = "supported"
    elif isinstance(frozen, dict):
        if frozen.get("parent_run_id"):
            identity["parent_run_id"] = frozen["parent_run_id"]
            identity["capabilities"]["parent_relation"] = "supported"
    else:
        meta_parent = local_meta().parent_conversation_id
        if isinstance(meta_parent, str) and meta_parent.strip() and meta_parent.strip() != session:
            identity["parent_run_id"] = alias("run", "antigravity", meta_parent.strip())
            identity["capabilities"]["parent_relation"] = "supported"

    is_subagent = bool(identity.get("parent_run_id"))
    if not is_subagent and name == "Stop":
        depth = local_meta().nesting_depth
        is_subagent = isinstance(depth, int) and depth > 0
    failure_reason = None
    if name == "Stop":
        kind, failure_reason = _resolve_stop_outcome(record, is_subagent=is_subagent)

    for key in ("runTitle", "conversationTitle", "taskTitle", "title"):
        title = sanitize_display_text(record.get(key), max_len=80)
        if title:
            identity["run_title"] = title
            break
    if "run_title" not in identity:
        meta_title = sanitize_display_text(local_meta().title, max_len=80)
        if meta_title:
            identity["run_title"] = meta_title
        elif title_lookup is not None:
            title = sanitize_display_text(title_lookup(session), max_len=80)
            if title:
                identity["run_title"] = title

    error = classify_antigravity_error(record.get("error")) if name == "PostToolUse" else None
    if error is not None:
        kind = "tool.failed"
        failure_reason = None

    _apply_activity(identity, record, name, kind, activity_classifier, is_subagent=is_subagent)
    # A tool named ask_question is evidence of a tool call only.
    turn = record.get("turnId")
    turn_alias = alias("turn", session, turn) if isinstance(turn, str) and turn else None
    accept_raw_sid, accept_failure_reason = _accepted_hook_kwargs(queue)
    extra = {}
    if accept_raw_sid:
        extra["raw_session_id"] = session
    if accept_failure_reason and failure_reason is not None:
        extra["failure_reason"] = failure_reason
    return queue.observe_hook(identity, kind, turn=turn_alias, error=error, **extra)
