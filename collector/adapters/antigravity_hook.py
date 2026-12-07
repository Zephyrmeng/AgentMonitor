"""Antigravity 2.38 protojson. Invocation boundaries need not be conversation turns."""
from __future__ import annotations

import re

from collector.activity import ACTIVITY_KINDS, classify_tool_activity, sanitize_activity_detail
from collector.redactor import alias, sanitize_display_text

_VALID_TOOL_ERROR_CODES = ("timeout", "nonzero_exit", "denied", "unavailable", "other")
_FAILED_STOP_REASONS = frozenset({
    "ERROR",
    "MAX_INVOCATIONS",
    "MAX_FORCED_INVOCATIONS",
    "MAX_TOKEN_BUDGET_EXCEEDED",
    "TERMINAL_CUSTOM_HOOK",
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


def _resolve_stop_kind(record: dict) -> str:
    raw_reason = record.get("terminationReason")
    reason = ""
    if isinstance(raw_reason, str) and raw_reason.strip():
        reason = raw_reason.strip().upper().removeprefix("EXECUTOR_TERMINATION_REASON_")
    if reason == "USER_CANCELED":
        return "run.cancelled"
    raw_error = record.get("error")
    has_error = (isinstance(raw_error, str) and bool(raw_error.strip())) or (
        raw_error is not None and not isinstance(raw_error, (str, bool))
    )
    if reason in _FAILED_STOP_REASONS or has_error:
        return "turn.failed"
    fully_idle = record.get("fullyIdle")
    continuation_active = record.get("continuationActive") is True
    if fully_idle is False:
        return "run.observed"
    if fully_idle is None and continuation_active:
        return "run.observed"
    return "turn.ended"


def _apply_activity(identity: dict, record: dict, name: str, kind: str, activity_classifier) -> None:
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


def observe(record, redactor, queue, *, title_lookup=None, activity_classifier=classify_tool_activity):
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

    if name == "Stop":
        kind = _resolve_stop_kind(record)

    identity, project_name = redactor.independent_with_project_name("antigravity", session, _extract_cwd(record))
    identity["project_name"] = project_name
    for key in ("runTitle", "conversationTitle", "taskTitle", "title"):
        title = sanitize_display_text(record.get(key), max_len=80)
        if title:
            identity["run_title"] = title
            break
    if "run_title" not in identity and title_lookup is not None:
        title = sanitize_display_text(title_lookup(session), max_len=80)
        if title:
            identity["run_title"] = title

    error = classify_antigravity_error(record.get("error")) if name == "PostToolUse" else None
    if error is not None:
        kind = "tool.failed"

    _apply_activity(identity, record, name, kind, activity_classifier)
    # A tool named ask_question is evidence of a tool call only.
    turn = record.get("turnId")
    turn_alias = alias("turn", session, turn) if isinstance(turn, str) and turn else None
    return queue.observe_hook(identity, kind, turn=turn_alias, error=error)
