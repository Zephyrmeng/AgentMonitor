"""Project accepted hook envelopes inside the same SQLite transaction as the FIFO."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json

from collector._outbox_identity import (
    _parse_utc_epoch, passive_identity, remember_hook_turn, seal_if_closed_turn, store_hook_session,
)
from shared.protocol._ordering import IPC_SETTLEMENT_PRODUCER, _Order, _Stamp
from shared.protocol.reducer import _ACTIVITY, _RESOLVES, _RUN_TERMINALS, _TERMINAL, run_identity
from shared.protocol.telemetry import _utc


def _load_order(db, table, run):
    row = db.execute(f"SELECT producer_id,producer_epoch,seq,observed_at,streams_json FROM {table} WHERE run=?",
                     (run,)).fetchone()
    if not row:
        return _Order()
    producer, epoch, seq, at, streams = row
    last = _Stamp((producer, epoch), seq, datetime.fromtimestamp(at, timezone.utc))
    return _Order({tuple(k.split("\0")): v for k, v in json.loads(streams).items()}, last)


def _record_order(db, table, run, order, stamp):
    order.record(stamp)
    streams = json.dumps({"\0".join(k): v for k, v in order.seq.items()}, separators=(",", ":"))
    db.execute(f"INSERT OR REPLACE INTO {table} VALUES(?,?,?,?,?,?)",
               (run, *stamp.stream, stamp.seq, stamp.at.timestamp(), streams))


def _allows(order, stamp, current, kind):
    if order.last or not current:
        return order.allows(stamp)
    # A pre-upgrade row has no stream evidence. Preserve its explicit-start tie rule.
    baseline = _parse_utc_epoch(current[3])
    at = stamp.at.timestamp()
    return baseline is None or at > baseline or (kind == "turn.started" and at == baseline)


def _switch_allowed(db, run, current, turn, stamp, kind, newer):
    if kind in _RESOLVES:
        # A result alone creates a known turn in Reducer. It can still open
        # later, but a run closure in between must seal it.
        db.execute("INSERT OR IGNORE INTO hook_turn_work(run,turn,state) VALUES(?,?,'unknown')", (run, turn))
        return False
    if kind in _RUN_TERMINALS or kind == "run.observed":
        return False
    remember_hook_turn(db, run, current[1])
    if db.execute("SELECT 1 FROM hook_seen_turns WHERE run=? AND turn=? UNION ALL "
                  "SELECT 1 FROM hook_closed_turns WHERE run=? AND turn=? LIMIT 1",
                  (run, turn, run, turn)).fetchone():
        return False
    if seal_if_closed_turn(db, run, turn, stamp.at.timestamp()) or not newer:
        remember_hook_turn(db, run, turn)
        return False
    return True


def wait_closed(db, event, *, project):
    """Check closure before opening. Only a hook observation can retire a new turn."""
    p = event["payload"]
    run, turn = p["run_id"], p["turn_id"]
    if db.execute("SELECT 1 FROM hook_closed_turns WHERE run=? AND turn=?", (run, turn)).fetchone():
        return True
    current = db.execute("SELECT identity,turn,closed,last_active_at,state FROM hook_sessions WHERE run=?",
                         (run,)).fetchone()
    if current and current[1] == turn:
        return bool(current[2])
    stamp = _Stamp.from_event(event)
    blocked = db.execute("SELECT 1 FROM hook_closed_turns WHERE run=? AND closed_at>=? LIMIT 1",
                         (run, stamp.at.timestamp())).fetchone()
    if not blocked and current and current[2] and current[4] in ("completed", "cancelled", "failed"):
        # A failed turn need not seal the run. Legacy rows may lack terminal history.
        row = db.execute("SELECT kind FROM hook_closed_turns WHERE run=? AND turn=?", (run, current[1])).fetchone()
        if not row or row[0] in _RUN_TERMINALS:
            blocked = db.execute("SELECT 1 FROM hook_seen_turns WHERE run=? AND turn=?", (run, turn)).fetchone()
            if project and row and not blocked:
                blocked = not _allows(_load_order(db, "hook_turn_order", run), stamp, current, event["event_type"])
    if blocked and project:
        remember_hook_turn(db, run, turn)
        db.execute("INSERT OR IGNORE INTO hook_closed_turns(run,turn) VALUES(?,?)", (run, turn))
    return bool(blocked)


def waiting_state(db, run, turn):
    kinds = {row[0] for row in db.execute(
        "SELECT kind FROM hook_waits WHERE run=? AND turn=? AND resolved=0", (run, turn))}
    if "approval.requested" in kinds:
        return "approval_requested"
    if "reply.requested" in kinds:
        return "awaiting_reply"
    return None


_PROJECTION_OBSERVER: ContextVar = ContextVar("hook_session_projection_observer", default=None)
_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_ONE_MICROSECOND = timedelta(microseconds=1)


@contextmanager
def observe_session_projections(callback):
    token = _PROJECTION_OBSERVER.set(callback)
    try:
        yield
    finally:
        _PROJECTION_OBSERVER.reset(token)


@dataclass(frozen=True)
class SessionSync:
    """Only local metadata can come from the sandbox. Work state comes from envelopes."""

    raw_sid: str | None = None
    deferred: bool = False
    on_apply: object = None

    def apply(self, db, event, *, wait_changed=False):
        p, kind = event["payload"], event["event_type"]
        if kind == "collector.heartbeat" or (event["producer_id"] == IPC_SETTLEMENT_PRODUCER and kind in _RESOLVES):
            return
        run, turn = p["run_id"], p["turn_id"]
        current = db.execute(
            "SELECT identity,turn,closed,last_active_at,state,raw_session_id FROM hook_sessions WHERE run=?",
            (run,),
        ).fetchone()
        switched = not current or current[1] != turn
        was_ended = not switched and bool(current[2])
        if was_ended and kind not in _TERMINAL:
            return
        stamp = _Stamp.from_event(event)
        order = _load_order(db, "hook_turn_order", run)
        newer = _allows(order, stamp, current, kind)
        if current and switched and not _switch_allowed(db, run, current, turn, stamp, kind, newer):
            return

        # Reducer keeps separate run and current-turn orders. A producer returning
        # from a previous turn can be fresh locally without advancing the run.
        activity = detail = None
        if switched:
            local, base = _Order(), "unknown"
        else:
            local = _load_order(db, "hook_active_order", run)
            base = current[4] or "running"
            work = db.execute("SELECT state,activity,activity_detail FROM hook_turn_work WHERE run=? AND turn=?",
                              (run, turn)).fetchone()
            if work:
                _, activity, detail = work
            if base in ("approval_requested", "awaiting_reply"):
                base = work[0] if work else "unknown"
        fresh = local.allows(stamp) if switched else _allows(local, stamp, current, kind)
        closed = kind in _TERMINAL
        changed = closed or wait_changed
        if closed:
            base = _TERMINAL[kind]
            activity = detail = None
        elif fresh and kind in _ACTIVITY:
            base = "deferred" if self.deferred and kind == "run.started" else _ACTIVITY[kind]
            changed = True
        elif fresh and kind in _RESOLVES and wait_changed:
            base = "running"
        waiting = None if closed else waiting_state(db, run, turn)
        if fresh and not closed:
            old = activity, detail
            if kind == "run.idle" or (base == "idle" and waiting is None):
                activity = detail = None
            elif "activity" in p or "activity_detail" in p:
                activity = p.get("activity", activity)
                detail = p.get("activity_detail", None if "activity" in p else detail)
            changed |= old != (activity, detail)
        advanced = fresh and (changed or switched or kind == "run.observed")
        if advanced:
            _record_order(db, "hook_active_order", run, local, stamp)
        advance_run = newer and (kind in _RUN_TERMINALS or (advanced and not was_ended))
        if advance_run:
            _record_order(db, "hook_turn_order", run, order, stamp)
        db.execute("INSERT OR REPLACE INTO hook_turn_work(run,turn,state,activity,activity_detail) VALUES(?,?,?,?,?)",
                   (run, turn, base, activity, detail))
        state = waiting or base
        active_at = event["observed_at"] if advance_run or not current else current[3]
        if current:
            identity, raw_sid = current[0], current[5] or self.raw_sid
        else:
            frozen = passive_identity(db, run) or run_identity(p)
            identity = json.dumps(dict(frozen, capabilities=p["capabilities"]))
            raw_sid = self.raw_sid
        store_hook_session(db, (run, identity, turn, int(closed), active_at, state, raw_sid),
                           current[1] if current else None)
        prev_at = None
        if current and current[3]:
            try:
                prev_at = _utc(current[3])
            except ValueError:
                prev_at = None
        lease_replaceable = bool(
            not closed and (not current or (advance_run and (switched or prev_at is None or stamp.at > prev_at)))
        )
        lease_backfillable = bool(not closed and (lease_replaceable or advance_run))
        stamp_us = (stamp.at - _UNIX_EPOCH) // _ONE_MICROSECOND
        info = (db, run, identity, turn, bool(closed), bool(switched), lease_replaceable, lease_backfillable, stamp_us)
        if callable(self.on_apply):
            self.on_apply(*info)
        observer = _PROJECTION_OBSERVER.get()
        if callable(observer):
            observer(*info)
