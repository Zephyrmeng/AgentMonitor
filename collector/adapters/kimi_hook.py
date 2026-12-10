"""Kimi Code read-only hook observation. Never emits approvals, blocks, or control actions."""
from __future__ import annotations

import inspect
import re

from collector._hook_waits import WaitContext
from collector.activity import ACTIVITY_KINDS, classify_tool_activity, sanitize_activity_detail
from collector.redactor import alias, extract_prompt_title, sanitize_display_text

KIMI_SOURCE = "kimi_code"

_HOOK_EVENT_MAP = {
    "SessionStart": "run.started",
    "TurnStarted": "turn.started",
    "UserPromptSubmit": "turn.started",  # Backward compatibility with legacy kimi-cli.
    "PreToolUse": "tool.started",
    "PostToolUse": "tool.finished",
    "PostToolUseFailure": "tool.failed",
    "PermissionRequest": "approval.requested",
    "PermissionResult": "approval.resolved",
    "Stop": "turn.ended",
    "StopFailure": "stop_failure",
    "Interrupt": "run.cancelled",
    "SessionEnd": "run.completed",
}

_KNOWN_CLIENT_TYPES = frozenset({"kimi_code_cli", "kimi_code_desktop", "kimi_code_vscode"})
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


def classify_kimi_error(raw_error: object) -> str:
    """Normalize KimiErrorPayload dict or string into a closed V1 ToolErrorCode."""
    if isinstance(raw_error, dict):
        for key in ("error_code", "code", "name", "message"):
            val = raw_error.get(key)
            if isinstance(val, str) and val.strip():
                classified = _classify_error_text(val)
                if classified != "other" or val.strip() == "other":
                    return classified
        return "other"
    return _classify_error_text(raw_error)


def _post_tool_error(record: dict) -> str | None:
    for key in ("tool_response", "tool_output"):
        val = record.get(key)
        if isinstance(val, dict):
            code = val.get("error_code")
            if code in _VALID_TOOL_ERROR_CODES:
                return code
            if val.get("timed_out") is True:
                return "timeout"
            exit_code = val.get("exit_code", val.get("exitCode"))
            if type(exit_code) is int and exit_code != 0:
                return "nonzero_exit"
            if val.get("isError") is True or val.get("is_error") is True or val.get("success") is False:
                return classify_kimi_error(val.get("error"))
    return None


def _extract_prompt_text(prompt: object) -> str | None:
    if isinstance(prompt, str):
        return prompt
    if isinstance(prompt, list):
        parts = [
            item.get("text", "")
            for item in prompt
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        ]
        joined = "\n".join(p for p in parts if p.strip())
        return joined or None
    return None


def _is_main_stop_transcript(transcript_path: object) -> bool:
    if not isinstance(transcript_path, str) or not transcript_path.strip():
        return True
    normalized = transcript_path.strip().replace("\\", "/")
    return normalized.endswith("/agents/main/wire.jsonl")


def _is_sync_ask_question(record: dict) -> bool:
    tool_name = record.get("tool_name")
    if not isinstance(tool_name, str) or tool_name.strip().lower() not in _ASK_TOOLS:
        return False
    tool_input = record.get("tool_input")
    if isinstance(tool_input, dict) and tool_input.get("background") is True:
        return False
    return True


def _normalize_turn(value: object) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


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


def _observe_hook(queue, identity, kind, turn, request, **extra):
    key = alias("request", request) if isinstance(request, str) and request else None
    if getattr(queue, "tracks_hook_waits", False):
        extra["wait_context"] = WaitContext((key,) if key else (), None, explicit_turn=turn is not None,
                                            explicit_request=key is not None)
    return queue.observe_hook(identity, kind, turn=turn, request=key, **extra)


def observe(record, redactor, queue, *, activity_classifier=classify_tool_activity, title_lookup=None):
    """Map one Kimi Code hook stdin JSON object to a redacted V1 read-only observation."""
    if not isinstance(record, dict):
        return None
    session = record.get("session_id")
    name = record.get("hook_event_name")
    kind = _HOOK_EVENT_MAP.get(name)
    if not kind or not isinstance(session, str) or not session:
        return None

    # Guard main run against subagent Stop hooks (transcript_path ends with /agents/<subId>/wire.jsonl).
    if name == "Stop" and not _is_main_stop_transcript(record.get("transcript_path")):
        return None

    # Validate optional client_type metadata without splitting V1 source enum.
    client_type = record.get("client_type")
    if isinstance(client_type, str) and client_type.strip():
        _ = client_type.strip() in _KNOWN_CLIENT_TYPES

    identity, project_name = redactor.independent_with_project_name(KIMI_SOURCE, session, record.get("cwd"))
    identity["project_name"] = project_name
    identity["capabilities"] = {"approval_wait": "supported", "parent_relation": "unsupported"}

    title = None
    for key in ("session_title", "run_title", "title"):
        cand = sanitize_display_text(record.get(key), max_len=80)
        if cand:
            title = cand
            break
    if title is None and name in ("TurnStarted", "UserPromptSubmit"):
        prompt_text = _extract_prompt_text(record.get("prompt"))
        if prompt_text:
            title = extract_prompt_title(prompt_text)
    if title is None and title_lookup is not None:
        title = sanitize_display_text(title_lookup(session), max_len=80)
    if title is not None:
        identity["run_title"] = title

    turn_str = _normalize_turn(record.get("turn_id"))
    turn_alias = alias("turn", session, turn_str) if turn_str is not None else None
    extra = {"raw_session_id": session} if _supports_raw_session_id(queue) else {}

    sync_ask = _is_sync_ask_question(record)
    if name == "PreToolUse" and sync_ask:
        kind = "reply.requested"

    error = None
    if name == "PostToolUseFailure":
        error = classify_kimi_error(record.get("error"))
    elif name == "PostToolUse":
        error = _post_tool_error(record)
        if error:
            kind = "tool.failed"
    elif name == "SessionEnd" and record.get("reason") == "cancelled":
        kind = "run.cancelled"

    request = None
    if name in ("PermissionRequest", "PermissionResult"):
        request = (record.get("id") or record.get("request_id")
                   or record.get("tool_call_id") or record.get("tool_use_id"))
    elif name == "PreToolUse" and kind == "reply.requested":
        request = record.get("request_id") or record.get("tool_call_id") or record.get("tool_use_id")

    if name in ("PostToolUse", "PostToolUseFailure") and sync_ask:
        ask_req = record.get("request_id") or record.get("tool_call_id") or record.get("tool_use_id")
        if name == "PostToolUse" and error is None:
            kind = "reply.received"
            request = ask_req
        else:
            _observe_hook(queue, dict(identity), "reply.received", turn_alias, ask_req, **extra)

    _apply_activity(identity, record, name, kind, activity_classifier)
    return _observe_hook(
        queue, identity, kind, turn_alias, request,
        error=error,
        new_turn=name in ("TurnStarted", "UserPromptSubmit"),
        **extra,
    )
