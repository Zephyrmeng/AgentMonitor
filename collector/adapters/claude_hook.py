"""Claude Code read-only hook observation. Never emits approvals, blocks, or control actions."""
from __future__ import annotations

from collector.activity import ACTIVITY_KINDS, sanitize_activity_detail
from collector.redactor import alias, extract_prompt_title, sanitize_display_text

CLAUDE_SOURCE = "claude_code"

_HOOK_EVENT_MAP = {
    "SessionStart": "run.started",
    "UserPromptSubmit": "turn.started",
    "PreToolUse": "tool.started",
    "PostToolUse": "tool.finished",
    "PermissionRequest": "approval.requested",
    "Stop": "turn.ended",
    "SubagentStart": "run.started",
    "SubagentStop": "turn.ended",
}

_VALID_TOOL_ERROR_CODES = ("timeout", "nonzero_exit", "denied", "unavailable", "other")


def tool_error(record: dict) -> str | None:
    """Classify a PostToolUse failure into a V1 ToolErrorCode without leaking output."""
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
        if (fields.get("isError") is True or fields.get("is_error") is True
                or fields.get("success") is False or fields.get("error")):
            return "other"
    return None


def _subagent_id(record: dict) -> str | None:
    for key in ("agent_id", "subagent_id"):
        value = record.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _resolve_title(record: dict, name: str, session: str, *, is_subagent: bool, title_lookup) -> str | None:
    for key in ("run_title", "title"):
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
    elif kind in ("turn.started", "tool.finished"):
        identity["activity"] = "thinking"


def observe(record, redactor, queue, *, activity_classifier=None, title_lookup=None):
    """Map one Claude Code hook stdin JSON object to a redacted V1 read-only observation."""
    if not isinstance(record, dict):
        return None
    session = record.get("session_id")
    name = record.get("hook_event_name")
    kind = _HOOK_EVENT_MAP.get(name)
    if not kind or not isinstance(session, str) or not session:
        return None

    is_subagent = name in ("SubagentStart", "SubagentStop")
    child = _subagent_id(record) if is_subagent else None
    if is_subagent and not child:
        return None  # Child identity is required so subagent events never close the parent run.

    identity, project_name = redactor.independent_with_project_name(CLAUDE_SOURCE, session, record.get("cwd"))
    identity["project_name"] = project_name

    if is_subagent:
        identity["parent_run_id"] = identity["run_id"]
        identity["run_id"] = alias("child", CLAUDE_SOURCE, session, child)
        identity["capabilities"]["parent_relation"] = "supported"

    title = _resolve_title(record, name, session, is_subagent=is_subagent, title_lookup=title_lookup)
    if title is not None:
        identity["run_title"] = title

    if name == "PreToolUse" and record.get("tool_name") == "AskUserQuestion":
        kind = "reply.requested"

    error = tool_error(record) if name == "PostToolUse" else None
    if error:
        kind = "tool.failed"

    _apply_activity(identity, record, name, kind, activity_classifier)

    turn = record.get("turn_id")
    request = record.get("request_id")
    if not request and kind in ("reply.requested", "approval.requested"):
        request = record.get("tool_use_id")

    return queue.observe_hook(
        identity,
        kind,
        turn=alias("turn", session, turn) if isinstance(turn, str) and turn else None,
        request=alias("request", request) if isinstance(request, str) and request else None,
        error=error,
        new_turn=name == "UserPromptSubmit",
    )
