"""Control-plane helpers for DesktopCore, kept out of core.py to honour its line budget."""
from __future__ import annotations

import asyncio

from shared.protocol.control import validate_scope

from ._core_ipc import IPCError
from ._route_config import write_route_config
from .control_audit import AuditUnavailableError
from .control_gate import ApprovalGate
from .diagnostics import VERSION

_SETTLED_EVENT_TYPES = frozenset({
    "run.completed", "run.failed", "run.cancelled", "run.running",
    "turn.completed", "approval.resolved", "question.answered",
})


def init_core_control(core):
    """Attach a disabled-by-default approval gate before the LAN app is built."""
    core.control_gate = ApprovalGate(core.data_dir, enabled=False)
    return core.control_gate


def sync_route_control_state(core):
    """Rewrite route.json with the hook bearer and live control flag once IPC is ready."""
    if core._ipc_port is None or not core._hook_bearer or core.controller is None:
        return
    write_route_config(
        core.data_dir, ipc_port=core._ipc_port, ipc_bearer=core._hook_bearer,
        state_path=core.controller.state_path, version=VERSION,
        launch_id=core.controller.state.launch_id, control_enabled=core.control_gate.is_enabled(),
    )


def core_toggle_control(core, enabled, *, reason=None):
    if type(enabled) is not bool:
        raise ValueError("Control toggle requires a boolean.")
    result = core.control_gate.set_enabled(
        enabled, reason=reason or ("control_enabled" if enabled else "control_disabled"))
    sync_route_control_state(core)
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


def core_observe_local_resolution(core, events):
    """Best-effort auto-withdraw of pending cards when a local terminal event settles an action."""
    gate = getattr(core, "control_gate", None)
    if gate is None or not isinstance(events, (list, tuple)):
        return
    for event in events:
        if not isinstance(event, dict) or event.get("event_type") not in _SETTLED_EVENT_TYPES:
            continue
        payload = event.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        try:
            gate.resolve_locally(
                run_id=payload.get("run_id") or event.get("run_id"),
                request_id=payload.get("request_id"), reason="local_settled")
        except Exception:
            continue
