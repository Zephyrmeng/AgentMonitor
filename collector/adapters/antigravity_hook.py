"""Antigravity 2.38 protojson. Invocation boundaries need not be conversation turns."""
from collector.activity import ACTIVITY_KINDS, classify_tool_activity, sanitize_activity_detail
from collector.redactor import alias, sanitize_display_text


def _extract_tool_call(record):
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


def observe(record, redactor, queue, *, title_lookup=None, activity_classifier=classify_tool_activity):
    name = record.get("hookEventName")
    session = record.get("conversationId")
    kind = {"SessionStart": "run.started", "PreInvocation": "turn.started",
            "PostInvocation": "run.observed", "PreToolUse": "tool.started",
            "PostToolUse": "tool.finished", "Stop": "turn.ended"}.get(name)
    if not kind or not session:
        return
    identity, project_name = redactor.independent_with_project_name("antigravity", session, record.get("cwd"))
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
    error = None
    if name == "PostToolUse" and record.get("error"):
        kind, error = "tool.failed", "other"
    if activity_classifier is not None:
        if name == "PreToolUse" and kind == "tool.started":
            tool_name, tool_input = _extract_tool_call(record)
            classified = activity_classifier(tool_name, tool_input)
            if isinstance(classified, (tuple, list)) and len(classified) == 2:
                act, detail = classified
                if act in ACTIVITY_KINDS:
                    identity["activity"] = act
                    clean_detail = sanitize_activity_detail(detail)
                    if clean_detail:
                        identity["activity_detail"] = clean_detail
        elif kind in ("turn.started", "tool.finished"):
            identity["activity"] = "thinking"
    # A tool named ask_question is evidence of a tool call only.
    turn = record.get("turnId")
    return queue.observe_hook(identity, kind, turn=alias("turn", session, turn) if turn else None,
                              error=error)
