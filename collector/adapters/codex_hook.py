"""Codex stdin observation. No approvals or resolutions are returned to the caller."""
from collector.activity import ACTIVITY_KINDS, classify_tool_activity, sanitize_activity_detail
from collector.local_titles import CodexLocalMetadata, classify_codex_source
from collector.redactor import alias, extract_prompt_title, sanitize_display_text


def tool_error(record):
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


def _apply_activity(identity, record, name, kind, activity_classifier):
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


def observe(record, source, redactor, queue, *, metadata_lookup=None, activity_classifier=classify_tool_activity):
    session = record.get("session_id")
    name = record.get("hook_event_name")
    kind = {"SessionStart": "run.started", "UserPromptSubmit": "turn.started",
            "PreToolUse": "tool.started", "PostToolUse": "tool.finished",
            "PermissionRequest": "approval.requested", "Stop": "turn.ended",
            "StopFailure": "stop_failure", "SubagentStart": "run.started",
            "SubagentStop": "turn.ended"}.get(name)
    if not kind or not session:
        return
    is_subagent = name in ("SubagentStart", "SubagentStop")
    child = record.get("agent_id") if is_subagent else None
    if is_subagent and not child:
        return  # Child identity is required to avoid accidentally closing the parent.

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
                return
            source = looked.source or classify_codex_source(
                record.get("source"), record.get("originator"),
            )
    if source not in ("codex_cli", "codex_desktop"):
        return

    identity, project_name = redactor.independent_with_project_name(source, session, record.get("cwd"))
    identity["project_name"] = project_name
    title = sanitize_display_text(record.get("run_title") or record.get("title"), max_len=80)
    if is_subagent:
        identity["parent_run_id"] = identity["run_id"]
        identity["run_id"] = alias("child", source, session, child)
        identity["capabilities"]["parent_relation"] = "supported"
        if title is None:
            title = (sanitize_display_text(record.get("agent_role"), max_len=80)
                     or sanitize_display_text(record.get("description"), max_len=80))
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
    if name == "PreToolUse" and record.get("tool_name") in ("request_user_input", "request_user_input_async"):
        kind = "reply.requested"
    error = tool_error(record) if name == "PostToolUse" else None
    if error:
        kind = "tool.failed"
    _apply_activity(identity, record, name, kind, activity_classifier)
    turn = record.get("turn_id")
    request = record.get("request_id")
    if not request and kind in ("reply.requested", "approval.requested"):
        request = record.get("tool_use_id")
    extra = {"raw_session_id": session} if hasattr(queue, "open_codex_sessions") else {}
    return queue.observe_hook(identity, kind, turn=alias("turn", session, turn) if turn else None,
                              request=alias("request", request) if request else None,
                              error=error, new_turn=name == "UserPromptSubmit", **extra)
