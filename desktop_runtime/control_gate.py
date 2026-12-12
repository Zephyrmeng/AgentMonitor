"""In-process approval gate for the V1.3 control-v2 plane; nothing here executes agent code."""
from __future__ import annotations

import asyncio, threading, time
from contextlib import suppress
from copy import deepcopy
from pathlib import Path
from typing import Callable

from shared.protocol.control import (
    CONTROL_SCOPES, allowed_kinds_for_action, parse_utc_timestamp, scope_allows_kind,
    utc_now_iso, validate_control_command, validate_pending_action, validate_scope)
from ._control_gate_helpers import (
    PendingEntry, action_fingerprint, admission_result, agent_opt_out_targets, check_command_target,
    device_pending_actions, redact_action_display, remember_limited, remember_set_limited,
    renew_entry_locked, select_local_resolution_targets, unclaimed_phone_targets, valid_duration, wake_waiters)
from .control_audit import AuditUnavailableError, ControlAuditLog
from .control_dispatch import ControlCommandStore

RESUME_WAIT_SECONDS = 120.0
_CONTROLLABLE = ("answer_only", "control")
_MEMORY_LIMIT = 512
_RECEIPT_SECONDS = 30.0


class ControlGateError(Exception):
    """Structured control-plane refusal carrying the terminal command snapshot."""
    def __init__(self, status_code: int, error_code: str, message: str, command: dict | None = None) -> None:
        super().__init__(message)
        self.status_code, self.error_code, self.message, self.command = status_code, error_code, message, command


class ApprovalGate:
    """Admission, resume grace, idempotent dispatch and crash-safe command accounting."""

    def __init__(self, data_dir: Path | str, *, audit_log: ControlAuditLog | None = None,
                 command_store: ControlCommandStore | None = None, enabled: bool = False,
                 clock=time.time, monotonic=time.monotonic,
                 resume_wait_seconds: float = RESUME_WAIT_SECONDS,
                 source_blocked: Callable[[str], bool] | None = None) -> None:
        self.data_dir = Path(data_dir)
        self._clock, self._monotonic = clock, monotonic
        self._source_blocked = source_blocked
        self._resume_wait_seconds = max(0.0, float(resume_wait_seconds))
        self._enabled = bool(enabled)
        self.control_epoch = 1
        self.audit_log = audit_log if audit_log is not None else ControlAuditLog(self.data_dir)
        self.command_store = command_store if command_store is not None else ControlCommandStore(self.data_dir)
        self._lock = threading.RLock()
        self._entries: dict[str, PendingEntry] = {}
        self._clients: dict[str, tuple[str, str]] = {}
        self._resume_grace_until = 0.0
        self._resolved_actions: dict[str, str] = {}
        self._expired_actions: set[str] = set()
        self._decided_actions: dict[str, PendingEntry] = {}
        self._subscribers: list[Callable[[], None]] = []

    def is_enabled(self) -> bool: return self._enabled
    @property
    def enabled(self) -> bool: return self._enabled
    def _notify(self) -> None:
        with self._lock:
            subscribers = list(self._subscribers)
        for callback in subscribers:
            with suppress(Exception):
                callback()
    def subscribe_state_change(self, cb: Callable[[], None]) -> Callable[[], None]:
        with self._lock:
            self._subscribers.append(cb)
        def unsubscribe() -> None:
            with self._lock, suppress(ValueError):
                self._subscribers.remove(cb)
        return unsubscribe
    def _remember_expired_locked(self, action_id: str) -> None:
        remember_set_limited(_MEMORY_LIMIT, self._expired_actions, action_id)
    def _is_blocked_locked(self, entry: PendingEntry) -> bool:
        return bool(self._source_blocked is not None and self._source_blocked(entry.action.get("source", "")))
    def _cleanup_expired_locked(self, now: float):
        waiters, expired = [], []
        for action_id, entry in list(self._entries.items()):
            if entry.state != "pending" or now < entry.expires_mono:
                continue
            entry.state = "expired"
            waiters.extend(entry.waiters)
            entry.waiters.clear()
            del self._entries[action_id]
            self._remember_expired_locked(action_id)
            expired.append(action_id)
        for action_id, entry in list(self._decided_actions.items()):
            if now >= entry.expires_mono:
                self._discard_decision_locked(action_id, "host_receipt_timeout")
                expired.append(action_id)
        return waiters, expired
    def _sweep(self) -> None:
        with self._lock:
            waiters, expired = self._cleanup_expired_locked(self._monotonic())
        wake_waiters(waiters)
        if expired:
            self._notify()
    def _handback_locked(self, targets, reason: str):
        removed, waiters = [], []
        for action_id, entry in targets:
            entry.state, entry.handback_reason = "handback", reason
            waiters.extend(entry.waiters)
            entry.waiters.clear()
            self._entries.pop(action_id, None)
            self._discard_decision_locked(action_id, reason)
            remember_limited(_MEMORY_LIMIT, self._resolved_actions, action_id, reason)
            removed.append(action_id)
        return removed, waiters
    def _discard_decision_locked(self, action_id: str, reason: str) -> None:
        entry = self._decided_actions.pop(action_id, None)
        if entry is not None:
            decision = entry.decision
            entry.state, entry.handback_reason = "handback", reason
            with suppress(Exception):  # Invalidate in memory even if the journal cannot be written.
                self._finalize(decision, decision["audit_id"], decision["phone_id"],
                               status="unknown", delivered="unknown", reason=reason)
    def _controllable_count_locked(self, action: dict | None = None) -> int:
        return sum(
            scope in _CONTROLLABLE if action is None else
            bool(allowed_kinds_for_action(action["action_kind"], scope, action["allowed_kinds"]))
            for _, scope in self._clients.values()
        )
    def _maybe_start_grace_locked(self) -> None:
        now = self._monotonic()
        waiters, _ = self._cleanup_expired_locked(now)
        wake_waiters(waiters)
        if self._controllable_count_locked() > 0:
            return
        if not (pending := [e for e in self._entries.values() if e.state == "pending"]):
            return
        self._resume_grace_until = until = max(self._resume_grace_until, now + self._resume_wait_seconds)
        wall_expiry = utc_now_iso(self._clock() + (until - now))
        for entry in pending:
            if entry.expires_mono < until:
                entry.expires_mono = until
                if parse_utc_timestamp(entry.action["expires_at"]) < parse_utc_timestamp(wall_expiry):
                    entry.action["expires_at"] = wall_expiry
    def set_enabled(self, enabled: bool, *, reason: str = "control_disabled") -> dict:
        removed, waiters = [], []
        with self._lock:
            self._enabled = bool(enabled)
            if not self._enabled:
                self.control_epoch += 1
                for action_id in list(self._decided_actions):
                    self._discard_decision_locked(action_id, reason)
                    remember_limited(_MEMORY_LIMIT, self._resolved_actions, action_id, "control_disabled")
                self._resume_grace_until = 0.0
                targets = [(aid, entry) for aid, entry in self._entries.items() if entry.state == "pending"]
                removed, waiters = self._handback_locked(targets, reason)
        wake_waiters(waiters)
        with suppress(AuditUnavailableError):
            self.audit_log.append_event("control_toggled", control_enabled=self._enabled, reason=reason)
        self._notify()
        return {"control_enabled": self._enabled, "handed_back": removed}
    def register_client(self, client_id: str, phone_id: str, scope: str) -> None:
        scope = validate_scope(scope)
        with self._lock:
            previous = self._clients.get(str(client_id))
            self._clients[str(client_id)] = (str(phone_id), scope)
            if scope in _CONTROLLABLE:
                self._resume_grace_until = 0.0
            elif previous is not None and previous[1] in _CONTROLLABLE:
                self._maybe_start_grace_locked()
        self._notify()
    def unregister_client(self, client_id: str) -> None:
        with self._lock:
            removed = self._clients.pop(str(client_id), None)
            if removed is not None and removed[1] in _CONTROLLABLE:
                self._maybe_start_grace_locked()
        self._notify()
    def update_phone_scope(self, phone_id: str, scope: str) -> None:
        scope = validate_scope(scope)
        with self._lock:
            matched = [cid for cid, (pid, _old) in self._clients.items() if pid == str(phone_id)]
            for cid in matched:
                self._clients[cid] = (str(phone_id), scope)
            removed, waiters = self._handback_locked(
                unclaimed_phone_targets(self._decided_actions, phone_id, new_scope=scope), "scope_downgraded")
            if matched and scope in _CONTROLLABLE:
                self._resume_grace_until = 0.0
            elif matched:
                self._maybe_start_grace_locked()
        wake_waiters(waiters)
        if matched or removed:
            self._notify()
    def revoke_phone(self, phone_id: str, *, reason: str = "device_revoked") -> list[str]:
        with self._lock:
            popped = [self._clients.pop(cid)[1] for cid, (pid, _) in list(self._clients.items()) if pid == str(phone_id)]
            had_ctrl = any(scope in _CONTROLLABLE for scope in popped)
            removed, waiters = self._handback_locked(unclaimed_phone_targets(self._decided_actions, phone_id), reason)
            if had_ctrl:
                self._maybe_start_grace_locked()
        wake_waiters(waiters)
        if popped or removed:
            self._notify()
        return removed
    def has_online_controllable_client(self) -> bool: return self.online_controllable_count() > 0
    def online_controllable_count(self) -> int:
        with self._lock:
            return self._controllable_count_locked()
    def in_resume_grace(self) -> bool: return self._resume_grace_until > self._monotonic()
    def admit_and_register(self, action: dict, *, has_online_client: bool | None = None, bind: bool = False) -> dict:
        with self._lock:
            epoch = self.control_epoch
            if not self._enabled:
                return {"admitted": False, "decision": "handback", "reason": "control_disabled"}
        validated = validate_pending_action(action)
        if self._source_blocked is not None and self._source_blocked(validated.get("source", "")):
            return {"admitted": False, "decision": "handback", "reason": "agent_opted_out"}
        fingerprint = action_fingerprint(validated)
        redact_action_display(validated)
        self._sweep()
        with self._lock:
            if not self._enabled or self.control_epoch != epoch:
                return {"admitted": False, "decision": "handback", "reason": "control_disabled"}
            now = self._monotonic()
            ttl = parse_utc_timestamp(validated["expires_at"]).timestamp() - self._clock()
            if ttl <= 0:
                return {"admitted": False, "decision": "handback", "reason": "expired"}
            if self._clients or has_online_client is None:
                online = self._controllable_count_locked(validated) > 0
            else:
                online = has_online_client
            grace = not self._controllable_count_locked() and self._resume_grace_until > now
            if not online and not grace:
                return {"admitted": False, "decision": "handback", "reason": "no_online_client"}
            action_id = validated["action_id"]
            entry = self._entries.get(action_id)
            if entry is not None or action_id in self._decided_actions:
                if entry is None or entry.fingerprint != fingerprint or entry.bound != bind:
                    return {"admitted": False, "decision": "handback", "reason": "action_id_conflict"}
                return admission_result(entry)
            self._resolved_actions.pop(action_id, None)
            self._expired_actions.discard(action_id)
            entry = PendingEntry(validated, fingerprint, epoch, now + ttl, bind)
            self._entries[action_id] = entry
            result = admission_result(entry)
        self._notify()
        return result
    def renew_action(self, action_id: str, ttl_seconds: float = 60.0, *, control_epoch: int | None = None,
                     admission_id: str | None = None) -> dict:
        if not valid_duration(ttl_seconds, 300.0):
            raise ValueError("Invalid renew ttl")
        self._sweep()
        with self._lock:
            result, waiters, changed = renew_entry_locked(self, action_id, ttl_seconds, control_epoch, admission_id)
        if waiters:
            wake_waiters(waiters)
        if changed:
            self._notify()
        return result
    async def wait_for_decision(self, action_id: str, timeout_seconds: float = 60.0,
                                *, control_epoch: int | None = None, admission_id: str | None = None) -> dict:
        if not valid_duration(timeout_seconds, 300.0):
            raise ValueError("Invalid wait timeout")
        loop, event = asyncio.get_running_loop(), asyncio.Event()
        waiter, deadline = (loop, event), self._monotonic() + float(timeout_seconds)
        self._sweep()
        blocked_waiters = []
        with self._lock:
            epoch = self.control_epoch if control_epoch is None else control_epoch
            disabled = {"outcome": "handback", "action_id": action_id, "reason": "control_disabled"}
            if not self._enabled or epoch != self.control_epoch:
                return disabled
            entry = self._entries.get(action_id) or self._decided_actions.get(action_id)
            if entry is None:
                reason = (self._resolved_actions.get(action_id) or
                          ("expired" if action_id in self._expired_actions else "handback"))
                return {"outcome": "handback", "action_id": action_id, "reason": reason}
            if not entry.accepts_binding(control_epoch, admission_id):
                return {"outcome": "handback", "action_id": action_id, "reason": "action_id_conflict"}
            if entry.state in ("pending", "decided") and self._is_blocked_locked(entry):
                _, blocked_waiters = self._handback_locked([(action_id, entry)], "agent_opted_out")
            else:
                entry.waiters.append(waiter)
        if blocked_waiters or entry.state == "handback" and entry.handback_reason == "agent_opted_out":
            wake_waiters(blocked_waiters)
            self._notify()
            return {"outcome": "handback", "action_id": action_id, "reason": "agent_opted_out"}
        expired, opted_out = False, False
        try:
            while True:
                with self._lock:
                    if not self._enabled or entry.epoch != self.control_epoch:
                        return disabled
                    if entry.state in ("pending", "decided") and self._is_blocked_locked(entry):
                        _, blocked_waiters = self._handback_locked([(action_id, entry)], "agent_opted_out")
                        opted_out = True
                        break
                    if entry.state == "decided" and self._decided_actions.get(action_id) is entry:
                        now = self._monotonic()
                        if now >= entry.expires_mono:
                            self._discard_decision_locked(action_id, "host_receipt_timeout")
                            return {"outcome": "handback", "action_id": action_id, "reason": "expired"}
                        entry.state, entry.expires_mono = "claimed", now + _RECEIPT_SECONDS
                        return {"outcome": "decided", **entry.decision}
                    if entry.state == "claimed":
                        return {"outcome": "handback", "action_id": action_id, "reason": "already_resolved"}
                    if entry.state == "expired":
                        break
                    if entry.state == "handback":
                        return {"outcome": "handback", "action_id": action_id,
                                "reason": entry.handback_reason or "handback"}
                    now = self._monotonic()
                    if now >= entry.expires_mono:
                        entry.state, expired = "expired", True
                        self._entries.pop(action_id, None)
                        self._remember_expired_locked(action_id)
                        break
                    if now >= deadline:
                        return {"outcome": "handback", "action_id": action_id, "reason": "timeout"}
                    event.clear()
                    remaining = min(entry.expires_mono, deadline) - now
                try:
                    await asyncio.wait_for(event.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    continue
        finally:
            with self._lock, suppress(ValueError):
                entry.waiters.remove(waiter)
        if opted_out:
            wake_waiters(blocked_waiters)
            self._notify()
            return {"outcome": "handback", "action_id": action_id, "reason": "agent_opted_out"}
        if expired:
            self._notify()
        return {"outcome": "handback", "action_id": action_id, "reason": "expired"}
    def confirm_delivery(self, action_id: str, command_id: str, *, control_epoch: int, admission_id: str) -> bool:
        """Record the host adapter's receipt of the claimed decision."""
        with self._lock:
            entry = self._decided_actions.get(action_id)
            if (not self._enabled or control_epoch != self.control_epoch or entry is None
                    or entry.state != "claimed" or self._monotonic() >= entry.expires_mono
                    or not entry.accepts_binding(control_epoch, admission_id)
                    or entry.decision["command_id"] != command_id):
                return False
            decision = entry.decision
            self._finalize(decision, decision["audit_id"], decision["phone_id"],
                           status="applied", delivered="confirmed", reason="host_confirmed")
            del self._decided_actions[action_id]
        self._notify()
        return True

    def resolve_locally(self, *, action_id: str | None = None, run_id: str | None = None,
                        request_id: str | None = None, reason: str = "local_settled",
                        control_epoch: int | None = None, admission_id: str | None = None,
                        from_hook: bool = False, settled_at: str | None = None,
                        terminal: bool = False, request_is_alias: bool = False) -> list[str]:
        if action_id is None and request_id is None and (not terminal or run_id is None):
            return []
        self._sweep()
        with self._lock:
            targets = select_local_resolution_targets(
                self._entries, self._decided_actions, current_epoch=self.control_epoch,
                action_id=action_id, run_id=run_id, request_id=request_id, control_epoch=control_epoch,
                admission_id=admission_id, from_hook=from_hook, settled_at=settled_at,
                terminal=terminal, request_is_alias=request_is_alias)
            removed, waiters = self._handback_locked(targets, reason)
        wake_waiters(waiters)
        if removed:
            self._notify()
        return removed
    def handback_agent(self, agent_id: str, *, reason: str = "agent_opted_out") -> list[str]:
        self._sweep()
        with self._lock:
            removed, waiters = self._handback_locked(
                agent_opt_out_targets(self._entries, self._decided_actions, agent_id), reason)
        wake_waiters(waiters)
        if removed:
            self._notify()
        return removed
    def handback_all(self, reason: str = "control_disabled", *, clear_grace: bool = False) -> list[str]:
        self._sweep()
        with self._lock:
            self.control_epoch += 1
            for action_id in list(self._decided_actions):
                self._discard_decision_locked(action_id, reason)
            if clear_grace:
                self._resume_grace_until = 0.0
            targets = [(aid, entry) for aid, entry in self._entries.items() if entry.state == "pending"]
            removed, waiters = self._handback_locked(targets, reason)
        wake_waiters(waiters)
        if removed or clear_grace:
            self._notify()
        return removed
    def _finalize(self, cmd: dict, audit_id: str, phone_id: str, *, status: str, delivered: str, reason: str) -> dict:
        final_cmd = self.command_store.finalize_command(
            cmd["command_id"], status=status, delivered=delivered, reason=reason)
        with suppress(AuditUnavailableError):
            self.audit_log.append_outcome(
                audit_id, status=status, delivered=delivered, command_id=cmd["command_id"],
                action_id=cmd["action_id"], phone_id=phone_id, kind=cmd["kind"], reason=reason)
        return final_cmd
    def submit_command(self, payload: dict, *, phone_id: str, device_scope: str,
                       dispatch_hook: Callable[[dict], None] | None = None) -> dict:
        try:
            cmd = validate_control_command(payload)
        except ValueError as exc:
            raise ControlGateError(400, "INVALID_COMMAND", str(exc)) from exc
        with self._lock:
            epoch = self.control_epoch
            if not self._enabled:
                raise ControlGateError(403, "CONTROL_DISABLED", "Remote control is disabled.")
        if not scope_allows_kind(device_scope, cmd["kind"]):
            raise ControlGateError(403, "SCOPE_FORBIDDEN", "Device scope does not allow this control command.")
        existing = self.get_command(cmd["command_id"])
        if existing is not None:
            if existing["phone_id"] != phone_id:
                raise ControlGateError(409, "COMMAND_ID_CONFLICT", "command_id belongs to another phone.")
            return existing
        with self._lock:
            context = dict(self._entries[cmd["action_id"]].action) if cmd["action_id"] in self._entries else {}
        try:
            audit_id = self.audit_log.append_pending(
                command_id=cmd["command_id"], action_id=cmd["action_id"], phone_id=phone_id, kind=cmd["kind"],
                scope=device_scope, run_id=context.get("run_id", ""), source=context.get("source", ""))
        except AuditUnavailableError as exc:
            raise ControlGateError(503, "AUDIT_UNAVAILABLE",
                                   "Audit log is unavailable; control action refused.") from exc
        reserved, record = self.command_store.reserve_command(
            command_id=cmd["command_id"], action_id=cmd["action_id"], phone_id=phone_id,
            kind=cmd["kind"], audit_id=audit_id, expected_created_at=cmd["expected_created_at"])
        if not reserved:
            conflict = record["phone_id"] != phone_id
            with suppress(AuditUnavailableError):
                self.audit_log.append_outcome(
                    audit_id, status="rejected" if conflict else record["status"],
                    delivered="none" if conflict else record["delivered"],
                    command_id=cmd["command_id"], action_id=cmd["action_id"], phone_id=phone_id,
                    kind=cmd["kind"], reason="command_id_conflict" if conflict else "duplicate_command_replay")
            if conflict:
                raise ControlGateError(409, "COMMAND_ID_CONFLICT", "command_id belongs to another phone.")
            return record
        failure, waiters, expired = None, [], []
        with self._lock:
            waiters, expired = self._cleanup_expired_locked(self._monotonic())
            if not self._enabled or self.control_epoch != epoch:
                failure = (403, "CONTROL_DISABLED", "Remote control is disabled.", "rejected", "control_disabled")
            else:
                entry = self._entries.get(cmd["action_id"])
                if entry is not None and entry.state == "pending" and self._is_blocked_locked(entry):
                    hb, extra = self._handback_locked([(cmd["action_id"], entry)], "agent_opted_out")
                    expired.extend(hb)
                    waiters.extend(extra)
                    entry = None
                failure = check_command_target(entry, cmd, self._resolved_actions)
                if failure is None:
                    decision = {"action_id": cmd["action_id"], "command_id": cmd["command_id"],
                                "kind": cmd["kind"], "answer_text": cmd.get("answer_text"),
                                "reason": cmd.get("reason"), "phone_id": phone_id, "audit_id": audit_id}
                    accepted = self._finalize(cmd, audit_id, phone_id, status="dispatching",
                                              delivered="none", reason="accepted")
                    entry.state, entry.decision = "decided", decision
                    self._entries.pop(cmd["action_id"], None)
                    remember_limited(_MEMORY_LIMIT, self._resolved_actions, cmd["action_id"], "accepted")
                    entry.expires_mono = min(entry.expires_mono, self._monotonic() + 300.0)
                    if len(self._decided_actions) >= _MEMORY_LIMIT:
                        self._discard_decision_locked(next(iter(self._decided_actions)), "receipt_capacity")
                    self._decided_actions[cmd["action_id"]] = entry
                    waiters.extend(entry.waiters)
                    entry.waiters.clear()
        if failure is not None:
            code, error_code, message, status, reason = failure
            try:
                final_cmd = self._finalize(cmd, audit_id, phone_id, status=status, delivered="none", reason=reason)
            finally:
                wake_waiters(waiters)
                if waiters or expired: self._notify()
            raise ControlGateError(code, error_code, message, command=final_cmd)
        if dispatch_hook is not None:
            try:
                dispatch_hook(deepcopy(cmd))
            except Exception as exc:
                with self._lock:
                    if entry.state == "decided" and self._decided_actions.get(cmd["action_id"]) is entry:
                        self._handback_locked([(cmd["action_id"], entry)], "dispatch_uncertain")
                final_cmd = self.get_command(cmd["command_id"])
                wake_waiters(waiters)
                self._notify()
                raise ControlGateError(503, "DISPATCH_UNCERTAIN",
                                       "Control command delivery is uncertain.", command=final_cmd) from exc
        wake_waiters(waiters)
        self._notify()
        return accepted
    def get_command(self, command_id: str) -> dict | None:
        self._sweep()
        return self.command_store.get_command(command_id)
    def project_state_for_device(self, device_scope: str) -> dict:
        scope = device_scope if type(device_scope) is str and device_scope in CONTROL_SCOPES else "read_only"
        self._sweep()
        with self._lock:
            enabled, online = self._enabled, self._controllable_count_locked()
            grace = self._resume_grace_until > self._monotonic()
            pending = device_pending_actions(self._entries.values(), scope) if enabled else []
        return {"control_enabled": bool(enabled), "device_scope": scope,
                "online_controllable_clients": online, "in_resume_grace": grace,
                "pending_actions": pending}
