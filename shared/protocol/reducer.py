"""Single-writer reference projection for the read-only Agent Monitor V1 wire format."""

from __future__ import annotations

from collections import defaultdict, deque
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from ._ordering import IPC_SETTLEMENT_PRODUCER, _DisplayField, _Order, _Stamp, _UnkeyedResolutions
from ._snapshot_retention import DEFAULT_MAX_HISTORY_RUNS, prune_snapshot_runs, validate_max_history_runs
from .telemetry import (
    DISPLAY_FIELDS, TELEMETRY_FIELDS, _DEFS, _parse_iso_utc, _utc, _valid, _validate, _wire_time, validate_event,
)

_TURN_TERMINALS = {"turn.ended": "turn_ended", "turn.failed": "failed", "stop_failure": "failed"}
_RUN_TERMINALS = {"run.completed": "completed", "run.failed": "failed", "run.cancelled": "cancelled"}
_TERMINAL = {**_TURN_TERMINALS, **_RUN_TERMINALS}
_ACTIVITY = {
    "run.started": "running", "turn.started": "running", "tool.started": "running",
    "tool.finished": "running", "tool.failed": "running", "run.idle": "idle",
}
_WAIT = {"approval.requested": "approval_requested", "reply.requested": "awaiting_reply"}
_RESOLVES = {
    "approval.resolved": ("approval_requested",), "reply.received": ("awaiting_reply",),
    "activity.confirmed": (),  # Selected from the explicit type or the open requests.
}
_CRITICAL = set(_WAIT) | (set(_TERMINAL) - {"run.cancelled"})
_IDENTITY = ("source", "project_id", "worktree_id", "task_id", "task_id_confirmed",
             "run_id", "parent_run_id", "session_id")


def run_identity(payload):
    """Return the immutable V1 ownership fields, independent of display metadata."""
    return {key: payload[key] for key in _IDENTITY}


def binding_turn(payload):
    """A collector cannot use a conflicting run identity as evidence for closing a wait."""
    return (*(payload[key] for key in _IDENTITY), payload["turn_id"])


def requested_wait(event):
    return _WAIT.get(event["event_type"])


def terminal_rejected(terminal, kind):
    return bool(terminal and (terminal != "turn_ended" or kind == "turn.ended"))


def wait_effects(event, terminal, open_states):
    """Return the accepted terminal transition and types closed at this exact request key."""
    kind, payload = event["event_type"], event["payload"]
    if kind in _TERMINAL:
        target = _TERMINAL[kind]
        if terminal_rejected(terminal, kind):
            return None, ()
        return target, _WAIT.values()
    if kind == "activity.confirmed":
        if "wait_state" in payload:
            return None, (payload["wait_state"],)
        return None, open_states if len(open_states) == 1 else ()
    return None, _RESOLVES.get(kind, ())


def merge_remote_snapshot(current: dict | None, incoming: dict, received_at, *,
                          allow_authority_reset=False) -> dict:
    """Atomically replace a client view; a rejected version preserves its receipt time."""
    _validate(incoming, "MonitorSnapshot")
    if current is not None:
        if current.get("authority_id") != incoming.get("authority_id"):
            if not allow_authority_reset:
                return current
        elif (incoming["snapshot_version"] <= current["snapshot_version"]
              or incoming["cursor_seq"] < current["cursor_seq"]):
            return current
    return {**deepcopy(incoming), "received_at": _wire_time(_utc(received_at))}


def link_health(now_utc, mac_last_seen_at, *, relay_connected=True, synced=True,
                stale_after_seconds=90) -> str:
    """Client transport overrides freshness of the last observed Mac heartbeat."""
    now = _utc(now_utc)
    if not relay_connected:
        return "relay_disconnected"
    if not synced or mac_last_seen_at is None:
        return "unsynced"
    if now - _utc(mac_last_seen_at) > timedelta(seconds=stale_after_seconds):
        return "collector_stale"
    return "online"


@dataclass(frozen=True)
class ApplyResult:
    """applied describes projection changes; cursor_seq orders unique timeline entries."""

    applied: bool
    duplicate: bool
    should_alert: bool
    alert_level: str
    cursor_seq: int
    out_of_order: bool


@dataclass
class _Turn:
    retired: bool = False
    sealed: bool = False
    state: str = "unknown"
    order: _Order = field(default_factory=_Order)
    state_at: datetime | None = None

    @property
    def ended(self):
        return self.state in _TERMINAL.values()


def _priority(item):
    return (item["work_state"] != "approval_requested", _utc(item["waiting_since"]),
            item["run_id"], item["turn_id"], item["request_id"] or "")


class _Run:
    def __init__(self, payload):
        self.identity = run_identity(payload)
        self.display = defaultdict(_DisplayField)
        self.capabilities = payload["capabilities"].copy()
        self.current = None
        self.closed_at: datetime | None = None
        self.turns = {}
        self.order = _Order()
        self.pending = {}
        self.resolved = set()
        self.resolved_unkeyed = defaultdict(_UnkeyedResolutions)
        self.repeated_open = {}
        self.error_order = _Order()
        self.last_tool_error = None
        self.error_healed = False
        self.failure_reason = None
        self.activity = None
        self.activity_detail = None

    def _clear_telemetry(self) -> bool:
        if self.activity is None and self.activity_detail is None:
            return False
        self.activity = self.activity_detail = None
        return True

    def apply(self, event, stamp):
        p = event["payload"]
        if any(p[k] != v for k, v in self.identity.items()):
            return False, False
        kind = event["event_type"]
        if stamp.stream[0] == IPC_SETTLEMENT_PRODUCER and kind in ("approval.resolved", "reply.received"):
            key = (p["turn_id"], p["request_id"])
            return self._resolve(((*key, state) for state in _RESOLVES[kind]), stamp, companion=True), False
        changed, alert = self._apply_work(event, stamp)
        for name in DISPLAY_FIELDS:
            value = p.get(name)
            if value is not None and self.display[name].observe(value, stamp, group_label=name != "run_title"):
                changed = True
        return changed, alert

    def _resolve(self, bindings, stamp, *, companion=False, run_terminal=False):
        changed = False
        for binding in bindings:
            wait_turn, request, state = binding
            if request is not None:
                self.resolved.add(binding)
            else:
                self.resolved_unkeyed[(wait_turn, state)].record(stamp)
                opened = self.pending.get(binding)
                opens = self.repeated_open.pop(binding, ())
                if opened and not run_terminal:
                    remaining = [s for s in (opens or (opened,)) if not stamp.settles(s, companion=companion)]
                    if remaining:
                        self.pending[binding] = remaining[0]
                        if len(remaining) > 1:
                            self.repeated_open[binding] = remaining
                        changed |= remaining[0] != opened
                        continue
            if self.pending.pop(binding, None) is not None:
                changed = True

        return changed

    def _apply_work(self, event, stamp):
        p = event["payload"]
        kind, tid = event["event_type"], p["turn_id"]
        if kind == "run.observed" and self.current is not None and tid != self.current:
            return False, False
        key = (tid, p["request_id"])
        if kind in _WAIT:
            wait_state = _WAIT[kind]
            if p["request_id"] is not None:
                if (*key, wait_state) in self.resolved:
                    return False, False
            else:
                unkeyed_order = self.resolved_unkeyed.get((tid, wait_state))
                if unkeyed_order is not None and not unkeyed_order.allows(stamp):
                    return False, False
        # A previously seen, superseded turn can never become current again.
        previous = self.current
        newer = self.order.allows(stamp)
        turn = self.turns.setdefault(tid, _Turn())
        was_ended = turn.ended
        if self.current is None:
            self.current = tid
        elif (tid != self.current and not turn.retired and not turn.sealed and not was_ended
              and kind not in _RESOLVES and kind not in _RUN_TERMINALS):
            if self.closed_at is not None and stamp.at <= self.closed_at:
                turn.retired = turn.sealed = True
            elif newer:
                self.turns[self.current].retired = True
                self.current = tid
            else:
                turn.retired = True
        switched = previous != self.current
        active = self.current == tid
        fresh = turn.order.allows(stamp)
        if turn.state_at is None:
            turn.state_at = stamp.at

        changed = alert = False
        if switched:
            changed = self._clear_telemetry() or self.last_tool_error is not None or self.failure_reason is not None
            self.last_tool_error = self.failure_reason = None
            self.error_healed = False
        open_states = [state for state in _WAIT.values() if (*key, state) in self.pending]
        target, resolves = wait_effects(event, turn.state if was_ended else None, open_states)
        if kind in _TERMINAL:
            if target is None:
                return False, False
            turn.state, turn.state_at = target, stamp.at
            if active:
                if kind in _RUN_TERMINALS:
                    self.closed_at = max(self.closed_at or stamp.at, stamp.at)
                    for known in self.turns.values():
                        known.sealed = True
                self._clear_telemetry()
                self.failure_reason = p.get("failure_reason") if target == "failed" else None
                if self.error_healed:
                    self.last_tool_error = None
                self.error_healed = False
            changed, alert = True, active and fresh
        bindings = {(*key, state) for state in resolves}
        if kind in _RUN_TERMINALS:
            bindings.update(item for item in self.pending if active or item[0] == tid)
        changed = self._resolve(bindings, stamp, run_terminal=kind in _RUN_TERMINALS) or changed

        if kind in _WAIT and not turn.ended:
            if not active and (turn.sealed or self.turns[self.current].sealed
                               or (self.closed_at is not None and stamp.at <= self.closed_at)):
                turn.sealed = True
                return False, False
            state = _WAIT[kind]
            binding = (*key, state)
            if binding not in self.pending:
                self.pending[binding] = stamp
                changed, alert = True, active
            elif p["request_id"] is None:
                # Repeated opens keep the displayed start, but can straddle an in-flight resolution.
                opens = self.repeated_open.setdefault(binding, [self.pending[binding]])
                stamp.insert_by_time(opens)
                changed |= opens[0] != self.pending[binding]
                self.pending[binding] = opens[0]
        elif active and not turn.ended and fresh:
            target = _ACTIVITY.get(kind)
            if kind in _RESOLVES and changed:
                target = "running"
            if target:
                turn.state, turn.state_at = target, stamp.at
                changed = True

        if active and not turn.ended and fresh:
            has_open_wait = any(t == self.current for (t, _, _) in self.pending)
            if kind == "run.idle" or (turn.state == "idle" and not has_open_wait):
                if self._clear_telemetry():
                    changed = True
                if self.error_healed and self.last_tool_error is not None:
                    self.last_tool_error = None
                    self.error_healed = False
                    changed = True
            elif "activity" in p or "activity_detail" in p:
                new_act = p["activity"] if "activity" in p else self.activity
                new_det = p["activity_detail"] if "activity_detail" in p else (
                    None if "activity" in p else self.activity_detail
                )
                if (new_act, new_det) != (self.activity, self.activity_detail):
                    self.activity, self.activity_detail = new_act, new_det
                    changed = True

        if active and not turn.ended and self.error_order.allows(stamp):
            if kind == "tool.failed":
                self.last_tool_error = {
                    "event_id": event["event_id"], "turn_id": tid, "observed_at": _wire_time(stamp.at),
                    "error_code": p["error_code"],
                }
                self.error_healed = False
                self.error_order.record(stamp)
                changed = True
            elif kind == "turn.started":
                self.error_order.record(stamp)
                self.error_healed = False
                if self.last_tool_error is not None:
                    self.last_tool_error = None
                    changed = True
            elif kind in ("tool.finished", "activity.confirmed"):
                self.error_order.record(stamp)
                if self.last_tool_error is not None:
                    self.error_healed = True

        # Historical and already-resolved observations must not move the active
        # watermark past a legitimate new turn. Capability-only observations count.
        observation = kind == "run.observed" and not turn.ended
        advanced = fresh and (changed or switched or observation)
        if advanced:
            turn.order.record(stamp)
        if active and newer and (kind in _RUN_TERMINALS or (advanced and not was_ended)):
            self.order.record(stamp)
            if p["capabilities"] != self.capabilities:
                self.capabilities = p["capabilities"].copy()
                changed = True
        return changed or switched, alert

    def pending_items(self, turn=None):
        for (tid, request, state), opened in self.pending.items():
            if turn is None or turn == tid:
                yield {"project_id": self.identity["project_id"], "run_id": self.identity["run_id"],
                       "session_id": self.identity["session_id"], "turn_id": tid, "request_id": request,
                       "work_state": state, "waiting_since": _wire_time(opened.at)}

    def view(self):
        turn = self.turns[self.current]
        state, at = turn.state, turn.state_at
        if not turn.ended:
            first = min(self.pending_items(self.current), key=_priority, default=None)
            if first:
                state, at = first["work_state"], _utc(first["waiting_since"])
        labels = {key: item.value for key, item in self.display.items()}
        telemetry = {
            k: v for k, v in (
                ("activity", self.activity), ("activity_detail", self.activity_detail),
                ("failure_reason", self.failure_reason if state == "failed" else None),
            ) if v is not None
        }
        return {**self.identity, **labels, **telemetry, "turn_id": self.current, "work_state": state,
                "state_observed_at": _wire_time(at), "capabilities": self.capabilities.copy(),
                "last_tool_error": deepcopy(self.last_tool_error)}


class Reducer:
    """One ordered caller per authority. Persist its event log and snapshot version floor."""

    def __init__(self, *, snapshot_version=0, stale_after_seconds=90, authority_id=None,
                 max_timeline_entries: int | None = None, max_history_runs: int | None = DEFAULT_MAX_HISTORY_RUNS):
        if authority_id is not None:
            _validate(authority_id, "Id")
        self.authority_id = authority_id
        if not _valid(snapshot_version, _DEFS["Count"]):
            raise ValueError("Invalid snapshot version floor")
        if type(stale_after_seconds) is not int or stale_after_seconds < 0:
            raise ValueError("Invalid heartbeat threshold")
        if max_timeline_entries is not None and (type(max_timeline_entries) is not int or max_timeline_entries < 0):
            raise ValueError("Invalid timeline capacity")
        self._max_history_runs = validate_max_history_runs(max_history_runs)
        self._version, self._stale_after, self._max_timeline = snapshot_version, stale_after_seconds, max_timeline_entries
        self._runs, self._ids, self._positions, self._high_seq = {}, {}, set(), {}
        self._cursor_seq = 0
        self._timeline = deque(maxlen=max_timeline_entries) if max_timeline_entries else []
        self._mac_seen = self._data_as_of = self._usage_summary = self._usage_stamp = None

    @property
    def cursor_seq(self) -> int:
        return self._cursor_seq

    @property
    def snapshot_version(self):
        return self._version

    @property
    def timeline(self):
        """Detached unique events in relay arrival order, including suppressed history."""
        return deepcopy(list(self._timeline))

    def wait_is_pending(self, event):
        """Check the exact wait binding in the current projection without building a snapshot."""
        state = _WAIT[event["event_type"]]
        p = event["payload"]
        run = self._runs.get(p["run_id"])
        return (run is not None and run.identity["session_id"] == p["session_id"]
                and (p["turn_id"], p["request_id"], state) in run.pending)

    def apply_event(self, event: dict, *, is_replay=False, received_at=None) -> ApplyResult:
        """Ingest one redacted observation. Only live, actionable critical edges alert."""
        validate_event(event)
        eid, kind = event["event_id"], event["event_type"]
        level = "critical" if kind in _CRITICAL else "normal"
        if eid in self._ids:
            return ApplyResult(False, True, False, level, self._ids[eid], False)

        stream = event["producer_id"], event["producer_epoch"]
        seq = event["seq"]
        at = _utc(event["observed_at"])
        if kind == "collector.heartbeat":
            receipt = _utc(received_at) if received_at is not None else datetime.now(timezone.utc)
            heartbeat_at = min(at, receipt)
        high = self._high_seq.get(stream, 0)
        self._cursor_seq += 1
        cursor = self._cursor_seq
        applied = alert = False
        if (stream, seq) not in self._positions:
            self._positions.add((stream, seq))
            self._high_seq[stream] = max(high, seq)
            if kind == "collector.heartbeat":
                if self._mac_seen is None or heartbeat_at > self._mac_seen:
                    self._mac_seen, applied = heartbeat_at, True
                usage = event["payload"].get("usage_summary")
                if usage is not None:
                    usage_stamp = (min(_utc(usage["captured_at"]), receipt), heartbeat_at)
                    if self._usage_stamp is None or usage_stamp > self._usage_stamp:
                        self._usage_stamp = usage_stamp
                        if usage != self._usage_summary:
                            self._usage_summary = deepcopy(usage)
                            applied = True
            else:
                p = event["payload"]
                if p["run_id"] not in self._runs:
                    self._runs[p["run_id"]] = _Run(p)
                applied, alert = self._runs[p["run_id"]].apply(event, _Stamp(stream, seq, at))
                if self._data_as_of is None or at > self._data_as_of:
                    self._data_as_of = at

        replay = bool(is_replay or event.get("is_replay"))
        result = ApplyResult(applied, False, alert and level == "critical" and not replay,
                             level, cursor, seq <= high)
        self._ids[eid] = cursor
        if self._max_timeline != 0:
            self._timeline.append({"cursor_seq": cursor, "event": deepcopy(event), "is_replay": replay,
                                   "applied": applied, "should_alert": result.should_alert})
        return result

    def _group_label(self, field, run_ids):
        newest = max((self._runs[r] for r in run_ids if field in self._runs[r].display),
                     key=lambda r: (r.display[field].applied.at, r.identity["run_id"]),
                     default=None)
        return {field: newest.display[field].value} if newest else {}

    def build_snapshot(self, now_utc) -> dict:
        """Emit a new authoritative version, including heartbeat-only time transitions."""
        now = _utc(now_utc)
        runs = [self._runs[k].view() for k in sorted(self._runs) if self._runs[k].current is not None]
        pending = sorted((v for r in self._runs.values() for v in r.pending_items()), key=_priority)
        runs = prune_snapshot_runs(runs, pending, now, max_history_runs=self._max_history_runs, utc_parser=_utc)
        groups = defaultdict(lambda: {"run_ids": [], "tasks": defaultdict(list), "independent_sessions": defaultdict(list)})
        counts = {k: dict(supported=0, unsupported=0, unknown=0) for k in ("approval_wait", "parent_relation")}
        for run in runs:
            group = groups[run["project_id"]]
            group["run_ids"].append(run["run_id"])
            if run["task_id_confirmed"]:
                group["tasks"][run["task_id"]].append(run["run_id"])
            else:
                group["independent_sessions"][run["session_id"]].append(run["run_id"])
            for k in counts:
                counts[k][run["capabilities"][k]] += 1
        projects = [
            {"project_id": project,
             **(self._group_label("project_name", g["run_ids"]) if project != "project-unmapped" else {}),
             "tasks": [{"task_id": k, "run_ids": v, **self._group_label("task_title", v)}
                       for k, v in sorted(g["tasks"].items())],
             "independent_sessions": [{"session_id": k, "run_ids": v}
                                      for k, v in sorted(g["independent_sessions"].items())]}
            for project, g in sorted(groups.items())
        ]
        summary = {
            "pending_attention_count": len(pending),
            "running_count": sum(r["work_state"] == "running" for r in runs),
            "failed_count": sum(r["work_state"] == "failed" for r in runs),
            "recent_ended_count": sum(r["work_state"] in _TERMINAL.values()
                                      and timedelta(0) <= now - _utc(r["state_observed_at"])
                                      <= timedelta(hours=24) for r in runs),
            "total_runs": len(runs),
        }
        if self._version == _DEFS["PositiveInteger"]["maximum"]:
            raise ValueError("V1 snapshot version exhausted")
        self._version += 1
        return {
            **({"authority_id": self.authority_id} if self.authority_id is not None else {}),
            "protocol_version": 1, "read_only": True, "snapshot_version": self._version,
            "generated_at": _wire_time(now), "mac_last_seen_at": _wire_time(self._mac_seen),
            "data_as_of": _wire_time(self._data_as_of), "cursor_seq": self._cursor_seq,
            "link_health": link_health(now, self._mac_seen, stale_after_seconds=self._stale_after),
            **({"usage_summary": deepcopy(self._usage_summary)} if self._usage_summary is not None else {}),
            "projects": projects, "runs": runs, "pending_items": pending, "summary": summary,
            "capabilities_summary": counts,
        }
