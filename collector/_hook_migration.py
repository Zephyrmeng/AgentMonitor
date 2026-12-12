"""Recover hook ordering evidence once, under the Outbox initialization writer lock."""
import json

from collector import _unkeyed_waits
from collector._outbox_identity import _parse_utc_epoch, remember_event, remember_hook_turn
from shared.protocol import validate_event
from shared.protocol.reducer import Reducer, _RUN_TERMINALS, _TERMINAL


def _queued_events(db):
    for eid, body in db.execute("SELECT id,body FROM queue ORDER BY position"):
        try:
            event = json.loads(body)
            validate_event(event)
        except (TypeError, ValueError, RecursionError):
            # Leave quarantine to the normal FIFO reader.
            continue
        if event["event_id"] == eid:
            yield event


def _closure(db, run, turn, kind, at, *, allow_run_close=True):
    closed_at = _parse_utc_epoch(at) if (allow_run_close and kind in _RUN_TERMINALS) else None
    db.execute("INSERT INTO hook_closed_turns VALUES(?,?,?,?) ON CONFLICT(run,turn) DO UPDATE SET "
               "kind=excluded.kind,closed_at=excluded.closed_at "
               "WHERE hook_closed_turns.kind='turn.ended' AND excluded.kind!='turn.ended'",
               (run, turn, kind, closed_at))
    remember_hook_turn(db, run, turn)


def backfill(db, existing, *, work_migrated=False):
    altered = False
    for table, extra_cols in (
        ("hook_producer_positions", (("run", "TEXT"), ("evicted", "INTEGER NOT NULL DEFAULT 0"))),
        ("hook_seen_events", (("run", "TEXT"), ("blocked", "INTEGER NOT NULL DEFAULT 0"))),
    ):
        cols = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for col, decl in extra_cols:
            if cols and col not in cols:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                altered = True
    new_history = altered or not {"hook_producer_positions", "hook_seen_events", "hook_pruned_ranges"} <= existing
    new_closures = "hook_closed_turns" not in existing
    new_work = "hook_turn_work" not in existing or work_migrated
    current_turns = {run: turn for run, turn in db.execute("SELECT run,turn FROM hook_sessions")}
    closed = {(run, turn): (state, at) for run, turn, state, at in db.execute(
        "SELECT s.run,s.turn,s.state,s.last_active_at FROM hook_sessions s WHERE s.closed=1 "
        "AND s.state IN ('completed','cancelled','turn_ended','failed') AND NOT EXISTS "
        "(SELECT 1 FROM hook_closed_turns c WHERE c.run=s.run AND c.turn=s.turn)")}
    openings = {binding: None for binding in db.execute(
        "SELECT run,turn,kind FROM hook_waits WHERE request='' AND resolved=0 AND opened IS NULL")}
    if not (new_history or new_closures or new_work or closed or openings):
        return

    positions = set()
    reducer = Reducer() if new_work else None
    for event in _queued_events(db):
        position = event["producer_id"], event["producer_epoch"], event["seq"]
        owner_row = db.execute(
            "SELECT event_id FROM hook_producer_positions WHERE producer_id=? AND producer_epoch=? AND seq=?",
            position,
        ).fetchone()
        is_conflict = (position in positions) or (owner_row is not None and owner_row[0] != event["event_id"])
        if new_history or new_closures or closed:
            remember_event(db, event, conflict=is_conflict)
        if reducer is not None:
            reducer.apply_event(event, is_replay=True)
        if is_conflict:
            positions.add(position)
            continue
        positions.add(position)
        if event["event_type"] == "collector.heartbeat":
            continue
        p, kind = event["payload"], event["event_type"]
        run, turn = p["run_id"], p["turn_id"]
        if kind in _TERMINAL and (new_closures or (run, turn) in closed):
            allow_run_close = run not in current_turns or current_turns[run] == turn
            _closure(db, run, turn, kind, event["observed_at"], allow_run_close=allow_run_close)
        binding = run, turn, kind
        if binding in openings and p["request_id"] is None:
            openings[binding], _ = _unkeyed_waits.add_opening(event, openings[binding])

    if reducer is not None:
        for run_id, run_state in reducer._runs.items():
            for tid, turn_state in run_state.turns.items():
                act = run_state.activity if tid == run_state.current else None
                det = run_state.activity_detail if tid == run_state.current else None
                db.execute(
                    "INSERT INTO hook_turn_work VALUES(?,?,?,?,?) "
                    "ON CONFLICT(run,turn) DO UPDATE SET "
                    "state=CASE WHEN excluded.state!='unknown' THEN excluded.state ELSE hook_turn_work.state END, "
                    "activity=COALESCE(excluded.activity, hook_turn_work.activity), "
                    "activity_detail=COALESCE(excluded.activity_detail, hook_turn_work.activity_detail)",
                    (run_id, tid, turn_state.state, act, det),
                )
    for (run, turn), (state, at) in closed.items():
        # A queued run.failed is stronger evidence than an ambiguous legacy 'failed'.
        if not db.execute("SELECT 1 FROM hook_closed_turns WHERE run=? AND turn=?", (run, turn)).fetchone():
            kind = {"failed": "turn.failed", "turn_ended": "turn.ended"}.get(state, "run." + state)
            _closure(db, run, turn, kind, at)
    for binding, opened in openings.items():
        if opened is None:
            opened = _unkeyed_waits.legacy_opening(db, binding[0])
            if opened is None:
                continue
        db.execute("UPDATE hook_waits SET opened=? WHERE run=? AND turn=? AND kind=? AND request='' AND resolved=0",
                   (opened, *binding))
