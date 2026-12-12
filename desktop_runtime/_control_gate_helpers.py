"""Input identity and display projection for desktop control admissions."""

import asyncio
from dataclasses import dataclass, field
import hashlib
import json
import math
import secrets
from copy import deepcopy

from collector.redactor import _contains_credential, alias, sanitize_display_text
from shared.protocol.control import (
    allowed_kinds_for_action, parse_utc_timestamp, scope_allows_kind, utc_now_iso,
)

from ._agent_opt_out import canonical_agent_id


def action_fingerprint(action: dict) -> bytes:
    """Keep the identity of the original payload across redaction and lease renewal."""
    encoded = json.dumps(action, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).digest()


def redact_action_display(action: dict) -> None:
    if any(_contains_credential(action.get(key, "")) for key in ("action_id", "run_id", "request_id")):
        raise ValueError("Unsafe control action identifier")
    action["source"] = sanitize_display_text(action["source"], max_len=64) or "unknown"
    action["title"] = sanitize_display_text(action["title"], max_len=256) or "Pending action"
    for name, limit in (("summary", 1024), ("detail", 2048), ("project_name", 128), ("tool_name", 128)):
        if name in action:
            safe = sanitize_display_text(action[name], max_len=limit)
            if safe is None:
                del action[name]
            else:
                action[name] = safe
    if "options" in action:
        action["options"] = [safe for option in action["options"]
                             if (safe := sanitize_display_text(option, max_len=256))]


@dataclass
class PendingEntry:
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


def valid_duration(value: object, maximum: float) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 < value <= maximum


def target_matches(entry, *, action_id, run_id, request_id, terminal, settled_at, request_is_alias):
    action = entry.action
    if action_id is not None:
        return action["action_id"] == action_id
    if run_id is not None and action["run_id"] != run_id:
        return False
    if settled_at is not None and parse_utc_timestamp(action["created_at"]) > settled_at:
        return False
    if request_id is not None:
        key = action.get("request_id")
        return key is not None and request_id == (alias("request", key) if request_is_alias else key)
    return terminal and run_id is not None


def device_pending_actions(entries, scope):
    pending = []
    for entry in entries:
        kinds = allowed_kinds_for_action(entry.action["action_kind"], scope, entry.action["allowed_kinds"])
        if entry.state == "pending" and kinds:
            pending.append({**deepcopy(entry.action), "allowed_kinds": kinds})
    return sorted(pending, key=lambda item: (item["created_at"], item["action_id"]))


def admission_result(entry):
    return {"admitted": True, "action_id": entry.action["action_id"], "action": deepcopy(entry.action),
            "control_epoch": entry.epoch, "admission_id": entry.admission_id}


def wake_waiters(waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]) -> None:
    for loop, event in waiters:
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            continue


def remember_limited(limit, store, key, value):
    store[key] = value
    while len(store) > limit:
        store.pop(next(iter(store)))


def remember_set_limited(limit: int, store: set[str], value: str) -> None:
    store.add(value)
    while len(store) > limit:
        store.pop()


def unclaimed_phone_targets(decided_actions: dict, phone_id: str, *, new_scope: str | None = None):
    """Return `(action_id, entry)` pairs still in `'decided'` (unclaimed) invalidated by revoke or scope downgrade."""
    pid = str(phone_id)
    targets = []
    for action_id, entry in list(decided_actions.items()):
        if entry.state != "decided" or not isinstance(entry.decision, dict):
            continue
        if entry.decision.get("phone_id") != pid:
            continue
        if new_scope is None or not scope_allows_kind(new_scope, entry.decision.get("kind")):
            targets.append((action_id, entry))
    return targets


def agent_opt_out_targets(entries: dict, decided_actions: dict, agent_id: str):
    """Return `(action_id, entry)` pairs in `'pending'` or unclaimed `'decided'` owned by `agent_id`."""
    target = canonical_agent_id(agent_id)
    if not target:
        return []
    targets = []
    for action_id, entry in list((entries | decided_actions).items()):
        if entry.state in ("pending", "decided") and canonical_agent_id(entry.action.get("source")) == target:
            targets.append((action_id, entry))
    return targets


def select_local_resolution_targets(
    entries: dict, decided_actions: dict, *, current_epoch: int, action_id, run_id, request_id,
    control_epoch, admission_id, from_hook: bool, settled_at, terminal: bool, request_is_alias: bool,
):
    if control_epoch is not None and current_epoch != control_epoch:
        return []
    try:
        settled_dt = parse_utc_timestamp(settled_at) if settled_at is not None else None
    except ValueError:
        if admission_id is None and (request_id is None or action_id is not None):
            return []
        settled_dt = None
    targets = [
        (aid, entry) for aid, entry in (entries | decided_actions).items()
        if (not (from_hook or admission_id is not None) or entry.accepts_binding(control_epoch, admission_id))
        and target_matches(entry, action_id=action_id, run_id=run_id, request_id=request_id,
                           terminal=terminal, settled_at=settled_dt, request_is_alias=request_is_alias)
    ]
    if (run_id is None or (settled_at is not None and settled_dt is None)) and len(targets) > 1:
        return []
    return targets


def renew_entry_locked(gate, action_id: str, ttl_seconds: float, control_epoch, admission_id):
    entry = gate._entries.get(action_id)
    if entry is None:
        decided = gate._decided_actions.get(action_id)
        if (gate._enabled and decided is not None and decided.state == "decided"
                and decided.epoch == gate.control_epoch and decided.accepts_binding(control_epoch, admission_id)):
            if gate._is_blocked_locked(decided):
                _, waiters = gate._handback_locked([(action_id, decided)], "agent_opted_out")
                return {"renewed": False, "action_id": action_id}, waiters, True
            return {"renewed": True, "decided": True, "action_id": action_id}, [], False
    if entry is not None and entry.accepts_binding(control_epoch, admission_id) and gate._is_blocked_locked(entry):
        _, waiters = gate._handback_locked([(action_id, entry)], "agent_opted_out")
        return {"renewed": False, "action_id": action_id}, waiters, True
    if entry is None or not entry.accepts_binding(control_epoch, admission_id):
        return {"renewed": False, "action_id": action_id}, [], False
    now = gate._monotonic()
    if now >= entry.expires_mono:
        return {"renewed": False, "action_id": action_id}, [], False
    entry.expires_mono = max(entry.expires_mono, now + float(ttl_seconds))
    entry.action["expires_at"] = utc_now_iso(gate._clock() + (entry.expires_mono - now))
    return {"renewed": True, "action_id": action_id, "expires_at": entry.action["expires_at"]}, [], True


def check_command_target(entry, cmd: dict, resolved_actions: dict):
    if entry is None or entry.state != "pending":
        if cmd["action_id"] in resolved_actions:
            return (409, "ALREADY_RESOLVED", "Action is already resolved.",
                    "already_resolved", resolved_actions[cmd["action_id"]])
        return (410, "EXPIRED", "Action has expired or is unavailable.", "expired", "expired")
    if entry.action["created_at"] != cmd["expected_created_at"]:
        return (409, "STALE_ACTION_PIN", "Action created_at does not match expected_created_at.",
                "rejected", "expected_created_at_mismatch")
    if cmd["kind"] not in entry.action["allowed_kinds"]:
        return (400, "UNSUPPORTED_KIND", "Command kind is not allowed for this action.",
                "rejected", "kind_not_allowed_for_action")
    return None
