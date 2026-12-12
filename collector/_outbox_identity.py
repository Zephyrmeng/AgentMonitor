"""Freeze run ownership for hook and passive observations."""
from datetime import datetime, timezone
import json
import re
from time import time_ns
from uuid import uuid4

from collector.redactor import UNMAPPED_PROJECT
from shared.protocol import DISPLAY_FIELDS, TELEMETRY_FIELDS, run_identity

_STRICT_CORE_IDENTITY = ("source", "run_id", "session_id")
_REPLAY_LIMIT = 4096
_MAX_SEQ = (1 << 63) - 1
OUTBOX_IDENTITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS passive_run_identity (run TEXT PRIMARY KEY, identity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hook_seen_turns (
    run TEXT NOT NULL, turn TEXT NOT NULL, PRIMARY KEY (run, turn)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hook_turn_order (
    run TEXT PRIMARY KEY, producer_id TEXT NOT NULL, producer_epoch TEXT NOT NULL,
    seq INTEGER NOT NULL, observed_at REAL NOT NULL, streams_json TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hook_active_order (
    run TEXT PRIMARY KEY, producer_id TEXT NOT NULL, producer_epoch TEXT NOT NULL,
    seq INTEGER NOT NULL, observed_at REAL NOT NULL, streams_json TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hook_turn_work (
    run TEXT NOT NULL, turn TEXT NOT NULL, state TEXT NOT NULL,
    activity TEXT, activity_detail TEXT, PRIMARY KEY(run,turn)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hook_producer_positions (
    producer_id TEXT NOT NULL, producer_epoch TEXT NOT NULL, seq INTEGER NOT NULL,
    event_id TEXT NOT NULL, seen_at INTEGER NOT NULL, run TEXT, evicted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(producer_id,producer_epoch,seq)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS hook_positions_age ON hook_producer_positions(seen_at);
CREATE TABLE IF NOT EXISTS hook_seen_events (
    event_id TEXT PRIMARY KEY, seen_at INTEGER NOT NULL, run TEXT, blocked INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hook_pruned_ranges (
    producer_id TEXT NOT NULL, producer_epoch TEXT NOT NULL,
    evicted INTEGER NOT NULL, lo INTEGER NOT NULL, hi INTEGER NOT NULL,
    PRIMARY KEY(producer_id,producer_epoch,evicted,lo)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS hook_seen_age ON hook_seen_events(seen_at);
CREATE INDEX IF NOT EXISTS queue_producer_position ON queue(
    json_extract(body,'$.producer_id'),json_extract(body,'$.producer_epoch'),json_extract(body,'$.seq')
) WHERE json_valid(body);
CREATE INDEX IF NOT EXISTS queue_run ON queue(CAST(json_extract(body,'$.payload.run_id') AS TEXT))
    WHERE json_valid(body);
"""


def _position(event):
    return event["producer_id"], event["producer_epoch"], event["seq"]


def _in_pruned_range(db, pid, ep, seq, evicted):
    row = db.execute(
        "SELECT hi FROM hook_pruned_ranges WHERE producer_id=? AND producer_epoch=? "
        "AND evicted=? AND lo<=? ORDER BY lo DESC LIMIT 1",
        (pid, ep, evicted, seq),
    ).fetchone()
    return bool(row and row[0] >= seq)


def _record_pruned_ranges(db, rows):
    grouped = {}
    for pid, ep, seq, evicted in rows:
        grouped.setdefault((pid, ep, 1 if evicted else 0), []).append(seq)
    for (pid, ep, ev), seqs in grouped.items():
        seqs = sorted(set(seqs))
        lo = hi = seqs[0]
        spans = []
        for s in seqs[1:]:
            if s <= hi + 1:
                hi = s
            else:
                spans.append((lo, hi))
                lo = hi = s
        spans.append((lo, hi))
        for slo, shi in spans:
            adj = db.execute(
                "SELECT lo,hi FROM hook_pruned_ranges WHERE producer_id=? AND producer_epoch=? "
                "AND evicted=? AND hi>=? AND lo<=?",
                (pid, ep, ev, max(0, slo - 1), min(shi + 1, _MAX_SEQ)),
            ).fetchall()
            nlo = min([slo, *(a[0] for a in adj)])
            nhi = max([shi, *(a[1] for a in adj)])
            if len(adj) == 1 and adj[0] == (nlo, nhi):
                continue
            if adj:
                db.executemany(
                    "DELETE FROM hook_pruned_ranges WHERE producer_id=? AND producer_epoch=? "
                    "AND evicted=? AND lo=?",
                    [(pid, ep, ev, a[0]) for a in adj],
                )
            db.execute("INSERT INTO hook_pruned_ranges VALUES(?,?,?,?,?)", (pid, ep, ev, nlo, nhi))


def position_conflict(db, event):
    """The FIFO can outlive the bounded position history, including during rolling upgrades."""
    position = _position(event)
    row = db.execute("SELECT event_id FROM hook_producer_positions WHERE producer_id=? AND producer_epoch=? AND seq=?",
                     position).fetchone()
    if not row:
        row = db.execute("SELECT id FROM queue WHERE json_valid(body) AND json_extract(body,'$.producer_id')=? "
                         "AND json_extract(body,'$.producer_epoch')=? AND json_extract(body,'$.seq')=? "
                         "ORDER BY position LIMIT 1", position).fetchone()
    if row:
        return row[0] != event["event_id"]
    pruned = _in_pruned_range(db, *position, 0) or _in_pruned_range(db, *position, 1)
    return bool(pruned and not seen_event(db, event["event_id"]))


def is_blocked_event(db, eid):
    row = db.execute("SELECT blocked FROM hook_seen_events WHERE event_id=?", (eid,)).fetchone()
    return bool(row and row[0])


def owner_evicted(db, event):
    """Return True if the recorded owner of this producer position was evicted before delivery."""
    position = _position(event)
    row = db.execute(
        "SELECT event_id,evicted FROM hook_producer_positions WHERE producer_id=? AND producer_epoch=? AND seq=?",
        position,
    ).fetchone()
    if row:
        return bool(row[1]) and db.execute("SELECT 1 FROM queue WHERE id=?", (row[0],)).fetchone() is None
    return _in_pruned_range(db, *position, 1)


def mark_positions_evicted(db, event_ids):
    if event_ids:
        db.executemany("UPDATE hook_producer_positions SET evicted=1 WHERE event_id=?", [(eid,) for eid in event_ids])


def seen_event(db, eid):
    # Include pre-upgrade wait history, which may already have left the FIFO.
    return db.execute("SELECT 1 FROM hook_seen_events WHERE event_id=? UNION ALL "
                      "SELECT 1 FROM hook_wait_events WHERE event_id=? LIMIT 1", (eid, eid)).fetchone() is not None


def remember_event(db, event, *, conflict=False, blocked=False):
    eid, now = event["event_id"], time_ns()
    is_hb = event.get("event_type") == "collector.heartbeat"
    payload = event.get("payload")
    run = None if is_hb else (payload.get("run_id") if isinstance(payload, dict) else None)
    if not is_hb:
        db.execute(
            "INSERT INTO hook_seen_events VALUES(?,?,?,?) "
            "ON CONFLICT(event_id) DO UPDATE SET "
            "run=COALESCE(hook_seen_events.run,excluded.run), blocked=MAX(blocked,excluded.blocked)",
            (eid, now, run, int(blocked)),
        )
    if not conflict:
        db.execute(
            "INSERT INTO hook_producer_positions VALUES(?,?,?,?,?,?,0) "
            "ON CONFLICT(producer_id,producer_epoch,seq) DO UPDATE SET "
            "run=COALESCE(hook_producer_positions.run,excluded.run), evicted=0 WHERE event_id=excluded.event_id",
            (*_position(event), eid, now, run),
        )
    if is_hb:
        hb_guard = "run IS NULL AND NOT EXISTS (SELECT 1 FROM queue q WHERE q.id=t.event_id)"
        excess = db.execute(
            f"SELECT count(*) FROM hook_producer_positions t WHERE {hb_guard}"
        ).fetchone()[0] - _REPLAY_LIMIT
        if excess > 0:
            victims = db.execute(
                f"SELECT producer_id,producer_epoch,seq,evicted FROM hook_producer_positions t "
                f"WHERE {hb_guard} ORDER BY seen_at LIMIT ?", (excess,),
            ).fetchall()
            _record_pruned_ranges(db, victims)
            db.executemany(
                "DELETE FROM hook_producer_positions WHERE producer_id=? AND producer_epoch=? AND seq=?",
                [(pid, ep, seq) for pid, ep, seq, _ in victims],
            )
        return
    guard = (
        "run IS NOT NULL AND NOT EXISTS (SELECT 1 FROM hook_sessions s WHERE s.run=t.run AND s.closed=0) "
        "AND NOT EXISTS (SELECT 1 FROM hook_waits w WHERE w.run=t.run AND w.resolved=0) "
        "AND NOT EXISTS (SELECT 1 FROM queue q WHERE json_valid(q.body) "
        "AND CAST(json_extract(q.body,'$.payload.run_id') AS TEXT)=t.run)"
    )
    seen_guard = f"blocked=0 AND {guard}"
    excess = db.execute(f"SELECT count(*) FROM hook_seen_events t WHERE {seen_guard}").fetchone()[0] - _REPLAY_LIMIT
    if excess > 0:
        db.execute(
            f"DELETE FROM hook_seen_events WHERE event_id IN "
            f"(SELECT event_id FROM hook_seen_events t WHERE {seen_guard} ORDER BY seen_at LIMIT ?)",
            (excess,),
        )
    pos_guard = f"{guard} AND NOT EXISTS (SELECT 1 FROM queue q WHERE q.id=t.event_id)"
    excess = db.execute(f"SELECT count(*) FROM hook_producer_positions t WHERE {pos_guard}").fetchone()[0] - _REPLAY_LIMIT
    if excess > 0:
        victims = db.execute(
            f"SELECT producer_id,producer_epoch,seq,evicted FROM hook_producer_positions t "
            f"WHERE {pos_guard} ORDER BY seen_at LIMIT ?", (excess,),
        ).fetchall()
        _record_pruned_ranges(db, victims)
        db.executemany(
            "DELETE FROM hook_producer_positions WHERE producer_id=? AND producer_epoch=? AND seq=?",
            [(pid, ep, seq) for pid, ep, seq, _ in victims],
        )


def _filter_frozen_fields(frozen, ownership, disp, telem, raw_sid=None):
    frozen_id = run_identity(frozen)
    if frozen_id != ownership:
        strict_mismatch = any(frozen_id[k] != ownership[k] for k in _STRICT_CORE_IDENTITY)
        fp, op = frozen_id["parent_run_id"], ownership["parent_run_id"]
        if strict_mismatch or (op is not None and op != fp):
            disp.clear()
            if strict_mismatch or fp is not None:
                telem.clear()
                raw_sid = None
        else:
            same_mapped_project = (
                frozen_id["project_id"] == ownership["project_id"]
                and frozen_id["project_id"] != UNMAPPED_PROJECT
            )
            unmapped_refinement = (
                frozen_id["project_id"] == UNMAPPED_PROJECT
                and frozen_id["worktree_id"] in (None, ownership["worktree_id"])
            )
            same_project = same_mapped_project or unmapped_refinement
            if not same_project:
                disp.pop("project_name", None)
            if (not same_project
                    or not frozen_id["task_id_confirmed"]
                    or not ownership["task_id_confirmed"]
                    or frozen_id["task_id"] != ownership["task_id"]):
                disp.pop("task_title", None)
    return raw_sid


def freeze_imported_payload(payload, frozen):
    display = {k: payload[k] for k in DISPLAY_FIELDS if k in payload}
    telemetry = {k: payload[k] for k in TELEMETRY_FIELDS if k in payload}
    _filter_frozen_fields(frozen, run_identity(payload), display, telemetry)
    base = {k: v for k, v in payload.items() if k not in DISPLAY_FIELDS and k not in TELEMETRY_FIELDS}
    return {**base, **frozen, **display, **telemetry}


def resolve_hook_payload( base_identity, ownership, display, telemetry, clean_raw_sid,
                          row, kind, turn, request, error, new_turn):
    ident = base_identity
    disp = dict(display)
    telem = dict(telemetry)
    raw_sid = clean_raw_sid
    if row:
        frozen = json.loads(row[0])
        raw_sid = _filter_frozen_fields(frozen, ownership, disp, telem, raw_sid)
        ident = frozen
    if not ident["task_id_confirmed"]:
        disp.pop("task_title", None)
    resolved_turn = turn
    if resolved_turn is None:
        resolved_turn = uuid4().hex if not row or new_turn or (row[2] and kind == "turn.started") else row[1]
    payload = dict(ident, **disp, **telem, turn_id=resolved_turn, request_id=request)
    if error is not None:
        payload["error_code"] = error
    return ident, resolved_turn, raw_sid, payload


def _parse_utc_epoch(value):
    if not isinstance(value, str) or not value:
        return None
    iso = value[:-1] + "+00:00" if value.endswith("Z") else value
    iso = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), iso)
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def seal_if_closed_turn(db, run, incoming_turn, start_time):
    """Seal a never-seen turn whose start arrives at or before a run-level closure."""
    if start_time is None:
        return False
    if db.execute("SELECT 1 FROM hook_seen_turns WHERE run=? AND turn=?", (run, incoming_turn)).fetchone():
        return False
    closed_row = db.execute(
        "SELECT MAX(closed_at) FROM hook_closed_turns WHERE run=? AND closed_at IS NOT NULL", (run,),
    ).fetchone()
    if closed_row and closed_row[0] is not None and start_time <= closed_row[0]:
        db.execute("INSERT OR IGNORE INTO hook_closed_turns(run,turn) VALUES(?,?)", (run, incoming_turn))
        return True
    return False


def remember_hook_turn(db, run, turn):
    db.execute("INSERT OR IGNORE INTO hook_seen_turns VALUES(?,?)", (run, turn))


def store_hook_session(db, session, previous_turn):
    run, _, turn, *_ = session
    if previous_turn is not None and previous_turn != turn:
        # Capture a pre-upgrade session before its only record is overwritten.
        remember_hook_turn(db, run, previous_turn)
    remember_hook_turn(db, run, turn)
    db.execute("INSERT OR REPLACE INTO hook_sessions"
               "(run,identity,turn,closed,last_active_at,state,raw_session_id) VALUES(?,?,?,?,?,?,?)", session)


def passive_identity(db, run):
    row = db.execute("SELECT identity FROM passive_run_identity WHERE run=?", (run,)).fetchone()
    return json.loads(row[0]) if row is not None else None


def resolve_passive_identity(db, event):
    payload = event["payload"]
    ident = run_identity(payload)
    existing = passive_identity(db, ident["run_id"])
    if existing is not None:
        return existing, {**event, "payload": {**payload, **existing}}
    hook = db.execute("SELECT identity FROM hook_sessions WHERE run=?", (ident["run_id"],)).fetchone()
    if hook is not None:
        ident = run_identity(json.loads(hook[0]))
    return ident, {**event, "payload": {**payload, **ident}}


def store_passive_identity(db, ident):
    # Persisted only after the observation is accepted into the queue transaction.
    db.execute("INSERT OR IGNORE INTO passive_run_identity VALUES(?,?)",
               (ident["run_id"], json.dumps(ident)))
