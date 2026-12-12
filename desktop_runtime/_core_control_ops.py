"""Control-plane helpers for DesktopCore, kept out of core.py to honour its line budget."""
from __future__ import annotations

import asyncio

from collector.hook_cli import INVALID_HOOK_TIME, RECEIPT_TIME_PRODUCER, hook_observed_at
from collector.redactor import alias
from shared.protocol.control import validate_scope

from ._agent_opt_out import is_source_opted_out
from ._core_ipc import IPCError
from ._route_config import write_route_config
from .control_audit import AuditUnavailableError
from .control_gate import ApprovalGate
from .diagnostics import VERSION

_SETTLED_EVENT_TYPES = frozenset({
    "run.completed", "run.failed", "run.cancelled", "run.running",
    "turn.completed", "turn.ended", "turn.failed", "stop_failure",
    "tool.finished", "tool.failed",
    "approval.resolved", "question.answered", "reply.received",
})
_SESSION_TERMINAL = {"run.completed", "run.failed", "run.cancelled", "turn.completed", "turn.ended", "turn.failed",
                     "stop_failure"}
_RAW_TERMINAL = {"Stop", "StopFailure", "SessionEnd", "Interrupt"}
_RAW_SETTLEMENT_HOOK_EVENTS = frozenset({
    "PostToolUse", "PostToolUseFailure", "PermissionDenied", "ApprovalResolved", "PermissionResolved",
    "ElicitationResult",
}) | _RAW_TERMINAL
_SOURCE_RUN_ALIASES = {
    "codebuddy": ("codebuddy",), "cbc": ("codebuddy",),
    "claude": ("claude_code",), "claude_code": ("claude_code",),
    "codex": ("codex_cli", "codex_desktop"),
    "codex_cli": ("codex_cli",), "codex_desktop": ("codex_desktop",),
    "dsh": ("deepseek_harness",), "deepseek": ("deepseek_harness",),
    "deepseek_harness": ("deepseek_harness",), "deepseek-harness": ("deepseek_harness",),
}


def _normalized_sources(source) -> tuple[str, ...]:
    if not isinstance(source, str):
        return ()
    key = source.strip().lower()
    return _SOURCE_RUN_ALIASES.get(key, (key,))


def _event_run_id(event) -> str | None:
    if not isinstance(event, dict):
        return None
    payload = event.get("payload")
    run_id = (payload.get("run_id") if isinstance(payload, dict) else None) or event.get("run_id")
    return run_id if isinstance(run_id, str) and run_id else None


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def init_core_control(core):
    """Attach a disabled-by-default approval gate before the LAN app is built."""
    core.control_gate = ApprovalGate(
        core.data_dir, enabled=False,
        source_blocked=lambda src: is_source_opted_out(core.data_dir, src),
    )
    return core.control_gate


def core_agent_action(core, agent_id, action):
    core._activity()
    res = getattr(core.agents, action)(agent_id)
    if (
        action == "disable"
        and getattr(core, "control_gate", None) is not None
        and (res.get("opted_out") is True or is_source_opted_out(core.data_dir, agent_id))
    ):
        core.control_gate.handback_agent(agent_id, reason="agent_opted_out")
    return res


def sync_route_control_state(core):
    """Rewrite route.json with the hook bearer and live control flag once IPC is ready."""
    if core._ipc_port is None or not core._hook_bearer or core.controller is None:
        return
    write_route_config(
        core.data_dir, ipc_port=core._ipc_port, ipc_bearer=core._hook_bearer,
        state_path=core.controller.state_path, version=VERSION,
        launch_id=core.controller.state.launch_id, control_enabled=core.control_gate.is_enabled(),
    )


def _sync_control_hook_timeouts(core):
    """Align PermissionRequest timeouts (2s vs 120s) for owned Claude/CodeBuddy hooks without touching Codex."""
    agents = getattr(core, "agents", None)
    if agents is None:
        return []
    synced = []
    for agent_id in ("claude", "codebuddy"):
        try:
            status = agents.check(agent_id)
            if status.get("can_disable") and status.get("can_repair"):
                updated = agents.repair(agent_id)
                if updated.get("status") != "error":
                    synced.append(agent_id)
        except Exception:
            continue
    return synced


def core_toggle_control(core, enabled, *, reason=None):
    if type(enabled) is not bool:
        raise ValueError("Control toggle requires a boolean.")
    result = core.control_gate.set_enabled(
        enabled, reason=reason or ("control_enabled" if enabled else "control_disabled"))
    sync_route_control_state(core)
    _sync_control_hook_timeouts(core)
    return {**result, "has_controllable_phone": core.pairings.has_controllable_phone()}


async def core_set_device_scope(core, phone_id, scope):
    scope = validate_scope(scope)
    if await asyncio.to_thread(core.pairings.get_phone_scope, phone_id) is None:
        raise IPCError(404, "phone_not_found", "This phone was not found.",
                       "Refresh paired phones.", False)
    if core.lan_running:
        updated = await core.lan.update_phone_scope(phone_id, scope)
    else:
        updated = await asyncio.to_thread(core.pairings.update_phone_scope, phone_id, scope)
        if updated:
            core.control_gate.update_phone_scope(phone_id, scope)
    if not updated:
        raise IPCError(404, "phone_not_found", "This phone was not found.",
                       "Refresh paired phones.", False)
    try:
        core.control_gate.audit_log.append_event("device_scope_updated", phone_id=phone_id, scope=scope)
    except AuditUnavailableError:
        pass
    return {"phone_id": phone_id, "scope": scope,
            "has_controllable_phone": core.pairings.has_controllable_phone()}


async def core_revoke_phone(core, phone_id):
    if not any(phone["phone_id"] == phone_id for phone in core.pairings.list_phones()):
        raise IPCError(404, "phone_not_found", "This phone was not found.", "Refresh paired phones.", False)
    if core.lan_running:
        disconnected = await core.lan.revoke_phone(phone_id)
    else:
        core.pairings.revoke_phone(phone_id)
        if core.control_gate is not None:
            core.control_gate.revoke_phone(phone_id)
        disconnected = 0
    return {"revoked": True, "disconnected_streams": disconnected}


def core_control_audit(core, limit=100):
    try:
        entries = core.control_gate.audit_log.read_recent(limit=limit)
    except AuditUnavailableError as exc:
        raise IPCError(503, "audit_unavailable", "The control audit log is unavailable.",
                       "Check local storage and retry.", True) from exc
    return {"entries": entries}


def core_control_state(core):
    state = core.control_gate.project_state_for_device("control")
    return {**state, "has_controllable_phone": core.pairings.has_controllable_phone()}


def _remember_raw_settled_at(core, events, settled_at: str | None) -> None:
    if not isinstance(settled_at, str) or not settled_at or not isinstance(events, (list, tuple)):
        return
    cache = getattr(core, "_raw_hook_settled_at", None)
    if not isinstance(cache, dict):
        cache = {}
        setattr(core, "_raw_hook_settled_at", cache)
    for ev in events:
        if isinstance(ev, dict) and isinstance(ev.get("event_id"), str) and ev["event_id"]:
            cache[ev["event_id"]] = settled_at
    while len(cache) > 256:
        cache.pop(next(iter(cache)), None)


def core_observe_local_resolution(core, events, *, settled_at_override: str | None = None) -> list[str]:
    """Best-effort auto-withdraw of pending cards when a local terminal event settles an action."""
    gate = getattr(core, "control_gate", None)
    if gate is None or not isinstance(events, (list, tuple)):
        return []
    raw_times = getattr(core, "_raw_hook_settled_at", None)
    removed: list[str] = []
    for event in events:
        if not isinstance(event, dict) or event.get("event_type") not in _SETTLED_EVENT_TYPES:
            continue
        payload = event.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        request_id = payload.get("request_id")
        terminal = event["event_type"] in _SESSION_TERMINAL
        if payload.get("source") == "deepseek_harness":
            # Per-request V1 observations carry hashed IDs. The raw hook and the
            # bound resolve carry the corresponding control-plane request ID.
            if not terminal:
                continue
        ev_id = event.get("event_id")
        eff_settled_at = settled_at_override
        if not eff_settled_at and isinstance(raw_times, dict) and isinstance(ev_id, str):
            eff_settled_at = raw_times.get(ev_id)
        if not eff_settled_at:
            eff_settled_at = hook_observed_at(event)
        if event.get("producer_id") == RECEIPT_TIME_PRODUCER:
            eff_settled_at = INVALID_HOOK_TIME
        if terminal and eff_settled_at == INVALID_HOOK_TIME:
            # A normalized request key can also be a tool alias. Only the raw hook identifies its explicit request.
            continue
        try:
            removed.extend(gate.resolve_locally(
                run_id=payload.get("run_id") or event.get("run_id"),
                request_id=None if terminal else request_id, reason="local_settled",
                settled_at=eff_settled_at, terminal=terminal, request_is_alias=True))
        except Exception:
            continue
    return _dedupe(removed)


def core_observe_raw_hook_settlement(core, source: str, record: dict, events=None, *, settled_at=None) -> list[str]:
    """Best-effort auto-withdraw for raw hook records that settle locally without producing events."""
    if settled_at is None:
        settled_at = hook_observed_at(record)
    event_batch = events if isinstance(events, (list, tuple)) else ()
    if settled_at:
        _remember_raw_settled_at(core, event_batch, settled_at)
    removed = list(core_observe_local_resolution(core, event_batch, settled_at_override=settled_at))
    gate = getattr(core, "control_gate", None)
    if gate is None or not isinstance(record, dict):
        return _dedupe(removed)
    if record.get("hook_event_name") not in _RAW_SETTLEMENT_HOOK_EVENTS:
        return _dedupe(removed)
    run_ids = [rid for rid in (_event_run_id(event) for event in event_batch) if rid]
    session_id = record.get("session_id")
    if isinstance(session_id, str) and session_id:
        agent_id = record.get("agent_id") or record.get("subagent_id") or record.get("child_session_id")
        for norm_src in _normalized_sources(source):
            try:
                if isinstance(agent_id, str) and agent_id.strip():
                    run_ids.append(alias("child", norm_src, session_id, agent_id.strip()))
                else:
                    run_ids.append(alias("run", norm_src, session_id))
            except Exception:
                continue
    terminal = record["hook_event_name"] in _RAW_TERMINAL
    dsh_request = "deepseek_harness" in _normalized_sources(source) and not terminal
    fields = (("request_id", "elicitation_id", "call_id", "tool_use_id") if dsh_request
              else ("call_id", "tool_use_id", "request_id", "elicitation_id"))
    request_id = next((value.strip() for key in fields
                       if isinstance(value := record.get(key), str) and value.strip()), None)
    if not terminal and not request_id:
        return _dedupe(removed)
    if not settled_at:
        settled_at = next(
            (ev.get("observed_at") for ev in event_batch if isinstance(ev, dict) and isinstance(ev.get("observed_at"), str)),
            None,
        )
    if terminal:
        explicit = record.get("request_id")
        request_id = (explicit.strip() if settled_at == INVALID_HOOK_TIME and isinstance(explicit, str) else None) or None
    for run_id in dict.fromkeys(run_ids):
        try:
            removed.extend(gate.resolve_locally(run_id=run_id, request_id=request_id,
                                                reason="local_settled", from_hook=dsh_request,
                                                settled_at=settled_at, terminal=terminal))
        except Exception:
            continue
    return _dedupe(removed)
