"""Input identity and display projection for desktop control admissions."""

import asyncio
from dataclasses import dataclass, field
import hashlib
import json
import math
import secrets
from copy import deepcopy

from collector.redactor import _contains_credential, alias, sanitize_display_text
from shared.protocol.control import allowed_kinds_for_action, parse_utc_timestamp, scope_allows_kind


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
