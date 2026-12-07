"""Codex stdin observation. No approvals or resolutions are returned to the caller."""
from __future__ import annotations

import inspect

from collector.activity import ACTIVITY_KINDS, classify_tool_activity, sanitize_activity_detail
from collector.local_titles import CodexLocalMetadata, classify_codex_source
from collector.redactor import alias, extract_prompt_title, sanitize_display_text
from shared.protocol.telemetry import classify_failure_reason

_HOOK_EVENT_MAP = {
    "SessionStart": "run.started",
    "SessionEnd": "run.completed",
    "UserPromptSubmit": "turn.started",
    "PreToolUse": "tool.started",
    "PostToolUse": "tool.finished",
    "PermissionRequest": "approval.requested",
    "Stop": "turn.ended",
    "StopFailure": "stop_failure",
    "Interrupt": "run.cancelled",
    "SubagentStart": "run.started",
    "SubagentStop": "turn.ended",
}
_SESSION_START_SOURCES = frozenset({"startup", "resume", "clear", "compact", "fork"})
_DEFERRED_START_SOURCES = frozenset({"startup", "clear", "fork"})
_BLOCKING_INPUT_TOOL = "request_user_input"
_ASYNC_INPUT_TOOL = "request_user_input_async"


def tool_error(record: dict) -> str | None:
    result = record.get("tool_response")
    if not isinstance(result, dict):
        result = {}
    for fields in (result, record):
        code = fields.get("error_code")
        if code in ("timeout", "nonzero_exit", "denied", "unavailable", "other"):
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
    value = record.get("agent_id")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _pending_hook_state(queue, run_id: str, expected_turn: str | None) -> str | None:
    db = getattr(queue, "db", None)
    if db is None:
        return None
    try:
        row = db.execute(
            "SELECT turn, closed, state FROM hook_sessions WHERE run=?",
            (run_id,),
        ).fetchone()
    except Exception:
        return None
    if not row or row[1]:
        return None
    if expected_turn is not None and row[0] != expected_turn:
        return None
    return row[2]


def _mark_deferred_session(queue, run_id: str) -> None:
    db = getattr(queue, "db", None)
    if db is None:
        return
    try:
        with queue.transaction():
            db.execute(
                "UPDATE hook_sessions SET state='deferred' WHERE run=? AND closed=0 AND state='running'",
                (run_id,),
            )
    except Exception:
        pass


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


def observe(record, source, redactor, queue, *, metadata_lookup=None, activity_classifier=classify_tool_activity):
    if not isinstance(record, dict):
        return None
    session = record.get("session_id")
    name = record.get("hook_event_name")
    kind = _HOOK_EVENT_MAP.get(name)
    if not kind or not isinstance(session, str) or not session:
        return None
    if name == "PreToolUse" and record.get("review_only") is True:
        return None

    explicit_subagent_event = name in ("SubagentStart", "SubagentStop")
    child = _subagent_id(record)
    if explicit_subagent_event and not child:
        return None  # Child identity is required to avoid accidentally closing the parent.
    is_subagent = explicit_subagent_event or (child is not None)

    meta = None

    def local_meta():
        nonlocal meta
        if meta is None:
            meta = metadata_lookup(session) if metadata_lookup is not None else CodexLocalMetadata()
            if not isinstance(meta, CodexLocalMetadata):
                meta = CodexLocalMetadata()
        return meta

    if source == "codex":
        # A shared global registration cannot distinguish hosts from cwd or binary version.
        source = redactor.codex_source(session)
        if source not in ("codex_cli", "codex_desktop"):
            looked = local_meta()
            if looked.ignored:
                return None
            raw_source = record.get("source")
            host_source = None if (name == "SessionStart" or raw_source in _SESSION_START_SOURCES) else raw_source
            source = looked.source or classify_codex_source(host_source, record.get("originator"))
    if source not in ("codex_cli", "codex_desktop"):
        return None

    identity, project_name = redactor.independent_with_project_name(source, session, record.get("cwd"))
    identity["project_name"] = project_name
    title = sanitize_display_text(record.get("run_title") or record.get("title"), max_len=80)
    if is_subagent:
        identity["parent_run_id"] = identity["run_id"]
        identity["run_id"] = alias("child", source, session, child)
        identity["capabilities"]["parent_relation"] = "supported"
        if title is None:
            for key in ("agent_type", "agent_role", "description"):
                title = sanitize_display_text(record.get(key), max_len=80)
                if title:
                    break
    else:
        if title is None:
            title = sanitize_display_text(local_meta().curated_title, max_len=80)
        if title is None and name == "UserPromptSubmit":
            title = extract_prompt_title(record.get("prompt"))
        if title is None:
            title = sanitize_display_text(local_meta().catalog_title, max_len=80)
        if title is None:
            title = sanitize_display_text(local_meta().fallback_title, max_len=80)
    if title is not None:
        identity["run_title"] = title

    tool_name = record.get("tool_name")
    if name == "PreToolUse" and tool_name in (_BLOCKING_INPUT_TOOL, _ASYNC_INPUT_TOOL):
        kind = "reply.requested"

    error = tool_error(record) if name == "PostToolUse" else None
    if error:
        kind = "tool.failed"

    turn = record.get("turn_id")
    turn_alias = alias("turn", session, turn) if isinstance(turn, str) and turn else None
    extra = {"raw_session_id": session} if hasattr(queue, "open_codex_sessions") else {}
    call_extra = dict(extra)
    if kind == "stop_failure":
        accept_reason = hasattr(queue, "open_hook_sessions")
        if not accept_reason:
            try:
                params = inspect.signature(queue.observe_hook).parameters
                accept_reason = "failure_reason" in params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                )
            except (TypeError, ValueError):
                accept_reason = False
        if accept_reason:
            call_extra["failure_reason"] = classify_failure_reason(
                record.get("error") if "error" in record else record.get("error_details"),
                reason=record.get("reason"),
                error_type=record.get("error_type"),
                is_interrupt=record.get("is_interrupt") is True,
                status_code=record.get("status_code"),
            )

    # Resolve any open unkeyed PermissionRequest wait once execution demonstrably resumes.
    is_progress_after_approval = (
        name == "PostToolUse"
        or (name == "PreToolUse" and kind == "tool.started" and isinstance(tool_name, str) and bool(tool_name.strip()))
    )
    if is_progress_after_approval and _pending_hook_state(queue, identity["run_id"], turn_alias) == "approval_requested":
        queue.observe_hook(dict(identity), "approval.resolved", turn=turn_alias, request=None, **extra)

    request = record.get("request_id")
    if name == "PreToolUse" and kind == "reply.requested" and not request:
        request = record.get("tool_use_id")

    # Blocking request_user_input resolves on its paired PostToolUse; async does NOT.
    if name == "PostToolUse" and tool_name == _BLOCKING_INPUT_TOOL:
        reply_req = request or record.get("tool_use_id")
        reply_req_alias = alias("request", reply_req) if isinstance(reply_req, str) and reply_req else None
        if error is None:
            kind = "reply.received"
            request = reply_req
        else:
            queue.observe_hook(dict(identity), "reply.received", turn=turn_alias, request=reply_req_alias, **extra)

    _apply_activity(identity, record, name, kind, activity_classifier)
    request_alias = alias("request", request) if isinstance(request, str) and request else None
    event = queue.observe_hook(
        identity,
        kind,
        turn=turn_alias,
        request=request_alias,
        error=error,
        new_turn=name == "UserPromptSubmit",
        **call_extra,
    )
    if (event is not None and name == "SessionStart" and not is_subagent and turn_alias is None
            and record.get("source") in (None, *_DEFERRED_START_SOURCES)):
        _mark_deferred_session(queue, identity["run_id"])
    return event
