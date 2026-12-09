"""In-process approval gate for the V1.3 control-v2 plane; nothing here executes agent code."""

from __future__ import annotations

import asyncio, math, secrets, threading, time
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from shared.protocol.control import (
    CONTROL_SCOPES, allowed_kinds_for_action, parse_utc_timestamp, scope_allows_kind,
    utc_now_iso, validate_control_command, validate_pending_action, validate_scope)
from ._control_gate_helpers import action_fingerprint, redact_action_display
from .control_audit import AuditUnavailableError, ControlAuditLog
from .control_dispatch import ControlCommandStore

RESUME_WAIT_SECONDS = 120.0
_CONTROLLABLE = ("answer_only", "control")
_MEMORY_LIMIT = 512


class ControlGateError(Exception):
    """Structured control-plane refusal carrying the terminal command snapshot."""

    def __init__(self, status_code: int, error_code: str, message: str, command: dict | None = None) -> None:
        super().__init__(message)
        self.status_code, self.error_code, self.message, self.command = status_code, error_code, message, command


@dataclass
class _PendingEntry:
    action: dict
    fingerprint: bytes
    epoch: int
    expires_mono: float
    bound: bool
    admission_id: str = field(default_factory=lambda: secrets.token_hex(16))
    state: str = "pending"
    decision: dict | None = None
    handback_reason: str | None = None
    waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = field(default_factory=list)

    def accepts_binding(self, epoch: int | None, admission_id: str | None) -> bool:
        if self.bound or admission_id is not None:
            return self.admission_id == admission_id and self.epoch == epoch
        return epoch is None or self.epoch == epoch


def _valid_duration(value: object, maximum: float) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 < value <= maximum


class ApprovalGate:
    """Admission, resume grace, idempotent dispatch and crash-safe command accounting."""

    def __init__(self, data_dir: Path | str, *, audit_log: ControlAuditLog | None = None,
                 command_store: ControlCommandStore | None = None, enabled: bool = False,
                 clock=time.time, monotonic=time.monotonic,
                 resume_wait_seconds: float = RESUME_WAIT_SECONDS) -> None:
        self.data_dir = Path(data_dir)
        self._clock, self._monotonic = clock, monotonic
        self._resume_wait_seconds = max(0.0, float(resume_wait_seconds))
        self._enabled = bool(enabled)
        self.control_epoch = 1
        self.audit_log = audit_log if audit_log is not None else ControlAuditLog(self.data_dir)
        self.command_store = command_store if command_store is not None else ControlCommandStore(self.data_dir)
        self._lock = threading.RLock()
        self._entries: dict[str, _PendingEntry] = {}
        self._clients: dict[str, tuple[str, str]] = {}
        self._resume_grace_until = 0.0
        self._resolved_actions: dict[str, str] = {}
        self._expired_actions: set[str] = set()
        self._decided_actions: dict[str, _PendingEntry] = {}
        self._subscribers: list[Callable[[], None]] = []

    def is_enabled(self) -> bool: return self._enabled
    @property
    def enabled(self) -> bool: return self._enabled
    def _notify(self) -> None:
        with self._lock:
            subscribers = list(self._subscribers)
        for callback in subscribers:
            try:
                callback()
            except Exception:
                continue
    @staticmethod
    def _wake(waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]) -> None:
        for loop, event in waiters:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                continue
    def subscribe_state_change(self, cb: Callable[[], None]) -> Callable[[], None]:
        with self._lock:
            self._subscribers.append(cb)
        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._subscribers.remove(cb)
                except ValueError:
                    pass
        return unsubscribe
    def _remember_locked(self, store: dict, key: str, value) -> None:
        store[key] = value
        while len(store) > _MEMORY_LIMIT:
            store.pop(next(iter(store)))
    def _remember_expired_locked(self, action_id: str) -> None:
        self._expired_actions.add(action_id)
        while len(self._expired_actions) > _MEMORY_LIMIT:
            self._expired_actions.pop()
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
        return waiters, expired
    def _sweep(self) -> None:
        with self._lock:
            waiters, expired = self._cleanup_expired_locked(self._monotonic())
        self._wake(waiters)
        if expired:
            self._notify()
    def _handback_locked(self, targets, reason: str):
        removed, waiters = [], []
        for action_id, entry in targets:
            entry.state, entry.handback_reason = "handback", reason
            waiters.extend(entry.waiters)
            entry.waiters.clear()
            self._entries.pop(action_id, None)
            self._remember_locked(self._resolved_actions, action_id, reason)
            removed.append(action_id)
        return removed, waiters
    def _controllable_count_locked(self) -> int:
        return sum(1 for _phone, scope in self._clients.values() if scope in _CONTROLLABLE)
    def _maybe_start_grace_locked(self) -> None:
        if self._controllable_count_locked() > 0:
            return
        if not (pending := [e for e in self._entries.values() if e.state == "pending"]):
            return
        now = self._monotonic()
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
                for action_id in self._decided_actions:
                    self._remember_locked(self._resolved_actions, action_id, "control_disabled")
                self._decided_actions.clear()
                self._resume_grace_until = 0.0
                targets = [(aid, entry) for aid, entry in self._entries.items() if entry.state == "pending"]
                removed, waiters = self._handback_locked(targets, reason)
        self._wake(waiters)
        try:
            self.audit_log.append_event("control_toggled", control_enabled=self._enabled, reason=reason)
        except AuditUnavailableError:
            pass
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
            if matched and scope in _CONTROLLABLE:
                self._resume_grace_until = 0.0
            elif matched:
                self._maybe_start_grace_locked()
        if matched:
            self._notify()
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
        fingerprint = action_fingerprint(validated)
        redact_action_display(validated)
        with self._lock:
            if not self._enabled or self.control_epoch != epoch:
                return {"admitted": False, "decision": "handback", "reason": "control_disabled"}
            online = self._controllable_count_locked() > 0 if has_online_client is None else bool(has_online_client)
            if not online and self._resume_grace_until <= self._monotonic():
                return {"admitted": False, "decision": "handback", "reason": "no_online_client"}
            now = self._monotonic()
            ttl = max(0.05, (parse_utc_timestamp(validated["expires_at"])
                             - parse_utc_timestamp(validated["created_at"])).total_seconds())
            action_id = validated["action_id"]
            entry = self._entries.get(action_id)
            if entry is not None or action_id in self._decided_actions:
                if entry is None or entry.fingerprint != fingerprint or entry.bound != bind:
                    return {"admitted": False, "decision": "handback", "reason": "action_id_conflict"}
                return {"admitted": True, "action_id": action_id, "action": deepcopy(entry.action),
                        "control_epoch": epoch, "admission_id": entry.admission_id}
            self._resolved_actions.pop(action_id, None)
            self._expired_actions.discard(action_id)
            entry = _PendingEntry(validated, fingerprint, epoch, now + ttl, bind)
            self._entries[action_id] = entry
            result = {"admitted": True, "action_id": action_id, "action": deepcopy(validated),
                      "control_epoch": epoch, "admission_id": entry.admission_id}
        self._notify()
        return result
    def renew_action(self, action_id: str, ttl_seconds: float = 60.0, *, control_epoch: int | None = None,
                     admission_id: str | None = None) -> dict:
        if not _valid_duration(ttl_seconds, 300.0):
            raise ValueError("Invalid renew ttl")
        self._sweep()
        with self._lock:
            entry = self._entries.get(action_id)
            if entry is None:
                decided = self._decided_actions.get(action_id)
                if (self._enabled and decided is not None and decided.epoch == self.control_epoch
                        and decided.accepts_binding(control_epoch, admission_id)):
                    return {"renewed": True, "decided": True, "action_id": action_id}
            if entry is None or not entry.accepts_binding(control_epoch, admission_id):
                return {"renewed": False, "action_id": action_id}
            now = self._monotonic()
            entry.expires_mono = max(entry.expires_mono, now + float(ttl_seconds))
            entry.action["expires_at"] = utc_now_iso(self._clock() + (entry.expires_mono - now))
            result = {"renewed": True, "action_id": action_id, "expires_at": entry.action["expires_at"]}
        self._notify()
        return result
    async def wait_for_decision(self, action_id: str, timeout_seconds: float = 60.0,
                                *, control_epoch: int | None = None, admission_id: str | None = None) -> dict:
        if not _valid_duration(timeout_seconds, 300.0):
            raise ValueError("Invalid wait timeout")
        loop, event = asyncio.get_running_loop(), asyncio.Event()
        waiter, deadline = (loop, event), self._monotonic() + float(timeout_seconds)
        self._sweep()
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
            entry.waiters.append(waiter)
        expired = False
        try:
            while True:
                with self._lock:
                    if not self._enabled or entry.epoch != self.control_epoch:
                        return disabled
                    if entry.state == "applied":
                        if self._decided_actions.get(action_id) is not entry:
                            return {"outcome": "handback", "action_id": action_id, "reason": "already_resolved"}
                        del self._decided_actions[action_id]
                        return {"outcome": "decided", **entry.decision}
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
            with self._lock:
                try:
                    entry.waiters.remove(waiter)
                except ValueError:
                    pass
        if expired:
            self._notify()
        return {"outcome": "handback", "action_id": action_id, "reason": "expired"}
    def resolve_locally(self, *, action_id: str | None = None, run_id: str | None = None,
                        request_id: str | None = None, reason: str = "local_settled",
                        control_epoch: int | None = None, admission_id: str | None = None,
                        from_hook: bool = False, settled_at: str | None = None) -> list[str]:
        if action_id is None and run_id is None and request_id is None:
            return []
        settled_dt = None
        if action_id is None and request_id is None and isinstance(settled_at, str) and settled_at:
            try:
                settled_dt = parse_utc_timestamp(settled_at)
            except ValueError:
                settled_dt = None
        self._sweep()
        with self._lock:
            if control_epoch is not None and self.control_epoch != control_epoch:
                return []
            targets = []
            for aid, entry in self._entries.items():
                if (from_hook or admission_id is not None) and not entry.accepts_binding(control_epoch, admission_id):
                    continue
                if action_id is not None:
                    matches = aid == action_id
                else:
                    matches = (entry.action["run_id"] == run_id and
                               (request_id is None or request_id == entry.action.get("request_id")))
                    if matches and settled_dt is not None and parse_utc_timestamp(entry.action["created_at"]) > settled_dt:
                        matches = False
                if matches:
                    targets.append((aid, entry))
            removed, waiters = self._handback_locked(targets, reason)
            if action_id is not None and action_id in self._decided_actions:
                decided = self._decided_actions[action_id]
                if not (from_hook or admission_id is not None) or decided.accepts_binding(control_epoch, admission_id):
                    self._decided_actions.pop(action_id, None)
                    self._remember_locked(self._resolved_actions, action_id, reason)
                    if action_id not in removed:
                        removed.append(action_id)
        self._wake(waiters)
        if removed:
            self._notify()
        return removed
    def handback_all(self, reason: str = "control_disabled", *, clear_grace: bool = False) -> list[str]:
        self._sweep()
        with self._lock:
            self.control_epoch += 1
            self._decided_actions.clear()
            if clear_grace:
                self._resume_grace_until = 0.0
            targets = [(aid, entry) for aid, entry in self._entries.items() if entry.state == "pending"]
            removed, waiters = self._handback_locked(targets, reason)
        self._wake(waiters)
        if removed or clear_grace:
            self._notify()
        return removed
    def _finalize(self, cmd: dict, audit_id: str, phone_id: str, *, status: str, delivered: str,
                  reason: str) -> dict:
        final_cmd = self.command_store.finalize_command(
            cmd["command_id"], status=status, delivered=delivered, reason=reason)
        try:
            self.audit_log.append_outcome(
                audit_id, status=status, delivered=delivered, command_id=cmd["command_id"],
                action_id=cmd["action_id"], phone_id=phone_id, kind=cmd["kind"], reason=reason)
        except AuditUnavailableError:
            pass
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
        existing = self.command_store.get_command(cmd["command_id"])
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
            try:
                self.audit_log.append_outcome(
                    audit_id, status="rejected" if conflict else record.get("status", "applied"),
                    delivered="none" if conflict else record.get("delivered", "confirmed"),
                    command_id=cmd["command_id"], action_id=cmd["action_id"], phone_id=phone_id,
                    kind=cmd["kind"], reason="command_id_conflict" if conflict else "duplicate_command_replay")
            except AuditUnavailableError:
                pass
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
                if entry is None or entry.state != "pending":
                    if cmd["action_id"] in self._resolved_actions:
                        failure = (409, "ALREADY_RESOLVED", "Action is already resolved.",
                                   "already_resolved", self._resolved_actions[cmd["action_id"]])
                    else:
                        failure = (410, "EXPIRED", "Action has expired or is unavailable.", "expired", "expired")
                elif entry.action["created_at"] != cmd["expected_created_at"]:
                    failure = (409, "STALE_ACTION_PIN", "Action created_at does not match expected_created_at.",
                               "rejected", "expected_created_at_mismatch")
                elif cmd["kind"] not in entry.action["allowed_kinds"]:
                    failure = (400, "UNSUPPORTED_KIND", "Command kind is not allowed for this action.",
                               "rejected", "kind_not_allowed_for_action")
                else:
                    decision = {"action_id": cmd["action_id"], "command_id": cmd["command_id"],
                                "kind": cmd["kind"], "answer_text": cmd.get("answer_text"),
                                "reason": cmd.get("reason"), "phone_id": phone_id, "audit_id": audit_id}
                    entry.state, entry.decision = "applied", decision
                    self._entries.pop(cmd["action_id"], None)
                    self._remember_locked(self._resolved_actions, cmd["action_id"], "applied")
                    self._remember_locked(self._decided_actions, cmd["action_id"], entry)
                    waiters.extend(entry.waiters)
                    entry.waiters.clear()
        if failure is not None:
            code, error_code, message, status, reason = failure
            final_cmd = self._finalize(cmd, audit_id, phone_id, status=status, delivered="none", reason=reason)
            self._wake(waiters)
            if waiters or expired:
                self._notify()
            raise ControlGateError(code, error_code, message, command=final_cmd)
        self.command_store.mark_dispatching(cmd["command_id"])
        if dispatch_hook is not None:
            try:
                dispatch_hook(deepcopy(cmd))
            except Exception as exc:
                final_cmd = self._finalize(cmd, audit_id, phone_id, status="unknown",
                                           delivered="unknown", reason="dispatch_uncertain")
                self._wake(waiters)
                self._notify()
                raise ControlGateError(503, "DISPATCH_UNCERTAIN",
                                       "Control command delivery is uncertain.", command=final_cmd) from exc
        final_cmd = self._finalize(cmd, audit_id, phone_id, status="applied",
                                   delivered="confirmed", reason="applied")
        self._wake(waiters)
        self._notify()
        return final_cmd
    def get_command(self, command_id: str) -> dict | None:
        return self.command_store.get_command(command_id)
    def project_state_for_device(self, device_scope: str) -> dict:
        scope = device_scope if type(device_scope) is str and device_scope in CONTROL_SCOPES else "read_only"
        self._sweep()
        with self._lock:
            enabled, online = self._enabled, self._controllable_count_locked()
            grace = self._resume_grace_until > self._monotonic()
            pending: list[dict] = []
            if enabled and scope != "read_only":
                for entry in self._entries.values():
                    kinds = allowed_kinds_for_action(
                        entry.action["action_kind"], scope, entry.action["allowed_kinds"])
                    if entry.state == "pending" and kinds:
                        projected = deepcopy(entry.action)
                        projected["allowed_kinds"] = kinds
                        pending.append(projected)
            pending.sort(key=lambda item: (item.get("created_at", ""), item.get("action_id", "")))
        return {"control_enabled": bool(enabled), "device_scope": scope,
                "online_controllable_clients": online, "in_resume_grace": grace,
                "pending_actions": pending}
