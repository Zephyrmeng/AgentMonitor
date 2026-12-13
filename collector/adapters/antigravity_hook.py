"""Antigravity 2.38 protojson. Invocation boundaries need not be conversation turns."""
from __future__ import annotations

import inspect
import re

from collector._antigravity_swarm_store import (
    clear_swarm_settled, record_swarm_settled, resolve_reopened_turn,
)
from collector._outbox_identity import _parse_utc_epoch
from collector.activity import ACTIVITY_KINDS, classify_tool_activity, sanitize_activity_detail
from collector.local_titles import AntigravityLocalMetadata, lookup_antigravity_metadata
from collector.redactor import UNMAPPED_PROJECT, alias, sanitize_display_text
from shared.protocol import run_identity
from shared.protocol.telemetry import classify_failure_reason

_VALID_TOOL_ERROR_CODES = ("timeout", "nonzero_exit", "denied", "unavailable", "other")
_FAILED_STOP_REASONS = frozenset({
    "ERROR",
    "MAX_INVOCATIONS",
    "MAX_FORCED_INVOCATIONS",
    "MAX_TOKEN_BUDGET_EXCEEDED",
})
_PARK_STOP_REASONS = frozenset({"TERMINAL_CUSTOM_HOOK", "TERMINAL_STEP_TYPE"})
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
        return any(_has_stop_error(val) for val in raw_error.values())
    if isinstance(raw_error, (list, tuple, set)):
        return any(_has_stop_error(item) for item in raw_error)
    return True


def _normalize_stop_reason(record: dict) -> str:
    raw_reason = record.get("terminationReason")
    if not (isinstance(raw_reason, str) and raw_reason.strip()):
        raw_reason = record.get("stopReason")
    if isinstance(raw_reason, str) and raw_reason.strip():
        return raw_reason.strip().upper().removeprefix("EXECUTOR_TERMINATION_REASON_")
    return ""


def _resolve_stop_outcome(
    record: dict, *, is_subagent: bool = False, meta: AntigravityLocalMetadata | None = None,
) -> tuple[str, str | None]:
    reason = _normalize_stop_reason(record)
    if reason == "USER_CANCELED":
        return "run.cancelled", None
    eff_meta = meta or AntigravityLocalMetadata()
    swarm_cluster, swarm_member = eff_meta.swarm, eff_meta.swarm_member
    if (swarm_member is not None and swarm_member.killed) or eff_meta.killed is True:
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

    # Proto3 StopHookArgs.fully_idle is a plain scalar bool omitted when false;
    # only `fully_idle is True` explicitly asserts full session idleness.
    fully_idle = record.get("fullyIdle")
    continuation_active = record.get("continuationActive") is True
    bg_busy = fully_idle is False or (
        fully_idle is None and (continuation_active or eff_meta.not_fully_idle is True)
    )

    if swarm_cluster is not None:
        role = swarm_member.role if swarm_member is not None else "coordinator"
        if role == "coordinator":
            return ("run.observed" if swarm_cluster.is_active else swarm_cluster.coordinator_target_kind), None
        if reason in _PARK_STOP_REASONS:
            return "run.idle", None
        return ("run.observed" if bg_busy else "run.idle"), None

    if reason in _PARK_STOP_REASONS:
        return "run.idle", None
    if bg_busy:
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
    identity: dict, record: dict, name: str, kind: str, activity_classifier, *,
    is_subagent: bool = False, meta: AntigravityLocalMetadata | None = None,
) -> None:
    eff_meta = meta or AntigravityLocalMetadata()
    swarm_cluster, swarm_member = eff_meta.swarm, eff_meta.swarm_member
    is_swarm_coord = swarm_cluster is not None and (swarm_member is None or swarm_member.role == "coordinator")

    if name == "Stop" and kind == "run.observed":
        if is_swarm_coord and swarm_cluster.is_active:
            identity["activity"] = "delegating"
            clean_det = sanitize_activity_detail(swarm_cluster.activity_detail)
            if clean_det:
                identity["activity_detail"] = clean_det
            return
        fully_idle = record.get("fullyIdle")
        if fully_idle is False or (
            fully_idle is None and record.get("continuationActive") is not True and eff_meta.not_fully_idle is True
        ):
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
        if is_swarm_coord and swarm_cluster.is_active and swarm_cluster.active_worker_count > 0:
            identity["activity"] = "delegating"
            if clean_det := sanitize_activity_detail(swarm_cluster.activity_detail):
                identity["activity_detail"] = clean_det
        else:
            identity["activity"] = "thinking"
    elif name == "PostInvocation" and kind == "run.observed" and is_swarm_coord and swarm_cluster.is_active:
        identity["activity"] = "delegating"
        if clean_det := sanitize_activity_detail(swarm_cluster.activity_detail):
            identity["activity_detail"] = clean_det


def _lookup_frozen_identity(queue, run_id: str) -> dict | None:
    for attr in ("import_identity", "frozen_identity"):
        fn = getattr(queue, attr, None)
        if callable(fn):
            res = fn(run_id)
            if isinstance(res, dict):
                return res
    return None


def _align_worker_project(identity: dict, session: str, meta: AntigravityLocalMetadata, redactor, queue, frozen) -> None:
    """Align isolated-worktree Swarm workers to coordinator project_id while preserving worker worktree_id."""
    if isinstance(frozen, dict):
        cwd_pid = identity.get("project_id")
        try:
            identity.update(run_identity(frozen))
        except KeyError:
            for key in ("source", "project_id", "worktree_id", "task_id", "task_id_confirmed",
                        "run_id", "parent_run_id", "session_id"):
                if key in frozen:
                    identity[key] = frozen[key]
        if identity.get("parent_run_id"):
            identity["capabilities"]["parent_relation"] = "supported"
        frozen_pid = identity.get("project_id")
        if frozen_pid != cwd_pid:
            identity.pop("project_name", None)
        if isinstance(frozen.get("project_name"), str) and frozen["project_name"].strip():
            identity["project_name"] = sanitize_display_text(frozen["project_name"], max_len=64)
        elif isinstance(frozen_pid, str) and frozen_pid and frozen_pid != UNMAPPED_PROJECT:
            if meta.swarm and meta.swarm.coordinator_workspace_path:
                c_ident, cname = redactor.independent_with_project_name(
                    "antigravity", meta.swarm.swarm_id, meta.swarm.coordinator_workspace_path,
                )
                if c_ident.get("project_id") == frozen_pid and cname:
                    identity["project_name"] = cname
            if not identity.get("project_name"):
                if cname := redactor.project_name(None, project_id=frozen_pid):
                    identity["project_name"] = cname
        return

    swarm_cluster = meta.swarm
    is_worker = bool(identity.get("parent_run_id")) or (meta.swarm_member is not None and meta.swarm_member.role == "worker")
    if not is_worker:
        return
    if swarm_cluster is not None and swarm_cluster.coordinator_workspace_path:
        c_ident, c_name = redactor.independent_with_project_name(
            "antigravity", swarm_cluster.swarm_id, swarm_cluster.coordinator_workspace_path,
        )
        if c_ident.get("project_id") != UNMAPPED_PROJECT or identity.get("project_id") == UNMAPPED_PROJECT:
            identity["project_id"] = c_ident["project_id"]
            if c_name:
                identity["project_name"] = c_name
            return
    parent_run = identity.get("parent_run_id")
    if parent_run:
        p_frozen = _lookup_frozen_identity(queue, parent_run)
        p_pid = p_frozen.get("project_id") if isinstance(p_frozen, dict) else None
        if isinstance(p_pid, str) and p_pid and p_pid != UNMAPPED_PROJECT:
            identity["project_id"] = p_pid
            if c_name := redactor.project_name(None, project_id=p_pid):
                identity["project_name"] = c_name


def observe(
    record, redactor, queue, *, title_lookup=None, metadata_lookup=None,
    activity_classifier=classify_tool_activity, antigravity_dir=None,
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

    if metadata_lookup is None and antigravity_dir is not None:
        artifact_dir = record.get("artifactDirectoryPath")
        transcript = record.get("transcriptPath") or record.get("transcript_path")
        hint_parent = record.get("rootConversationId") or record.get("parentConversationId")
        metadata_lookup = lambda cid: lookup_antigravity_metadata(
            cid, antigravity_dir=antigravity_dir, artifact_dir=artifact_dir,
            transcript_path=transcript, hint_parent_id=hint_parent,
        )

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
    raw_root = record.get("rootConversationId") or record.get("root_conversation_id")
    raw_agent_name = sanitize_display_text(record.get("agentName") or record.get("agent_name"), max_len=64)
    frozen = _lookup_frozen_identity(queue, identity["run_id"])
    if isinstance(frozen, dict):
        if frozen.get("parent_run_id"):
            identity["parent_run_id"] = frozen["parent_run_id"]
            identity["capabilities"]["parent_relation"] = "supported"
        elif "parent_run_id" in frozen:
            identity["parent_run_id"] = None
    elif isinstance(raw_parent, str) and raw_parent.strip() and raw_parent.strip() != session:
        identity["parent_run_id"] = alias("run", "antigravity", raw_parent.strip())
        identity["capabilities"]["parent_relation"] = "supported"
    else:
        meta_parent = local_meta().parent_conversation_id
        fallback_root = (
            raw_root.strip()
            if (isinstance(raw_root, str) and raw_root.strip() and raw_root.strip() != session
                and (raw_agent_name or (local_meta().swarm_member and local_meta().swarm_member.role == "worker")))
            else None
        )
        eff_parent = meta_parent if (isinstance(meta_parent, str) and meta_parent.strip() and meta_parent.strip() != session) else fallback_root
        if eff_parent:
            identity["parent_run_id"] = alias("run", "antigravity", eff_parent.strip())
            identity["capabilities"]["parent_relation"] = "supported"

    meta = local_meta() if metadata_lookup is not None else AntigravityLocalMetadata()
    _align_worker_project(identity, session, meta, redactor, queue, frozen)

    is_subagent = bool(identity.get("parent_run_id")) or bool(meta.swarm_member and meta.swarm_member.role == "worker")
    if not is_subagent and name == "Stop":
        depth = meta.nesting_depth
        is_subagent = isinstance(depth, int) and depth > 0
    failure_reason = None
    if name == "Stop":
        kind, failure_reason = _resolve_stop_outcome(record, is_subagent=is_subagent, meta=meta)

    for key in ("runTitle", "conversationTitle", "taskTitle", "title"):
        if title := sanitize_display_text(record.get(key), max_len=80):
            identity["run_title"] = title
            break
    if "run_title" not in identity:
        if meta.swarm_member is not None and meta.swarm_member.role == "worker":
            member_label = raw_agent_name or meta.swarm_member.name or meta.agent_name
            if member_label and (sw_title := sanitize_display_text(f"Swarm · {member_label}", max_len=80)):
                identity["run_title"] = sw_title
        if "run_title" not in identity:
            if meta_title := sanitize_display_text(meta.title, max_len=80):
                identity["run_title"] = meta_title
            elif raw_agent_name:
                identity["run_title"] = raw_agent_name
            elif title_lookup is not None and (title := sanitize_display_text(title_lookup(session), max_len=80)):
                identity["run_title"] = title

    error = classify_antigravity_error(record.get("error")) if name == "PostToolUse" else None
    if error is not None:
        kind = "tool.failed"
        failure_reason = None

    _apply_activity(identity, record, name, kind, activity_classifier, is_subagent=is_subagent, meta=meta)
    turn = record.get("turnId")
    raw_turn_alias = alias("turn", session, turn) if isinstance(turn, str) and turn else None
    turn_alias = resolve_reopened_turn(
        queue, identity["run_id"], raw_turn_alias,
        clear_all=(name == "SessionStart"),
        is_terminal=(kind in ("turn.ended", "turn.failed", "run.cancelled")),
    )
    accept_raw_sid, accept_failure_reason = _accepted_hook_kwargs(queue)
    extra = {}
    if accept_raw_sid:
        extra["raw_session_id"] = session
    if accept_failure_reason and failure_reason is not None:
        extra["failure_reason"] = failure_reason
    ev = queue.observe_hook(identity, kind, turn=turn_alias, error=error, **extra)
    db = getattr(queue, "db", None)
    if ev is not None and db is not None:
        ev_turn = ev.get("payload", {}).get("turn_id") if isinstance(ev, dict) else None
        try:
            s_row = db.execute("SELECT turn, closed FROM hook_sessions WHERE run=?", (identity["run_id"],)).fetchone()
        except Exception:
            s_row = None
        is_auth = s_row is None or (isinstance(ev_turn, str) and s_row[0] == ev_turn)
        if name in ("SessionStart", "PreInvocation") and is_auth and s_row is not None and not bool(s_row[1]):
            clear_swarm_settled(db, identity["run_id"])
        elif (
            name == "Stop"
            and kind == "turn.ended"
            and meta.swarm is not None
            and (meta.swarm_member is None or meta.swarm_member.role == "coordinator")
            and meta.swarm.settled
            and is_auth
            and (s_row is None or bool(s_row[1]))
        ):
            now_fn = getattr(queue, "_now", None)
            obs_ts = _parse_utc_epoch(ev.get("observed_at")) if isinstance(ev, dict) else None
            if obs_ts is None and callable(now_fn):
                obs_ts = _parse_utc_epoch(now_fn())
            act_ts = meta.swarm.latest_activity_epoch
            settled_ts = (
                max(act_ts, obs_ts)
                if (act_ts is not None and obs_ts is not None and 0.0 <= obs_ts - act_ts <= 60.0)
                else (act_ts if act_ts is not None else obs_ts)
            )
            record_swarm_settled(db, identity["run_id"], settled_ts, meta.swarm.last_done_seq)
    return ev
