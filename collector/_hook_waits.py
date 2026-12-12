"""Correlate redacted hook request keys across separate collector invocations."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from time import time_ns
from uuid import uuid4

from collector._hook_session_sync import SessionSync, wait_closed, waiting_state as waiting_state
from collector._outbox_identity import OUTBOX_IDENTITY_SCHEMA, _parse_utc_epoch, remember_hook_turn
from collector.redactor import alias
from collector import _hook_migration, _unkeyed_waits
from shared.protocol.reducer import IPC_SETTLEMENT_PRODUCER, terminal_rejected as rejects_state, wait_effects

SCHEMA = (
    _unkeyed_waits.SCHEMA,
    """CREATE TABLE IF NOT EXISTS hook_waits (
        run TEXT NOT NULL, turn TEXT NOT NULL, kind TEXT NOT NULL,
        request TEXT NOT NULL, keys TEXT NOT NULL, tool TEXT, resolved INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (run, turn, kind, request))""",
    # Keep terminal evidence after ACK and after the current session advances to a different turn.
    "CREATE TABLE IF NOT EXISTS hook_closed_turns (run TEXT, turn TEXT, kind TEXT, closed_at REAL, PRIMARY KEY(run,turn)) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS hook_run_closures ON hook_closed_turns(run,closed_at) WHERE closed_at IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS hook_waits_pending ON hook_waits(run,kind) WHERE resolved=0",
    "CREATE INDEX IF NOT EXISTS hook_waits_history ON hook_waits(resolved) WHERE resolved > 0",
    "CREATE TABLE IF NOT EXISTS hook_wait_events (event_id TEXT PRIMARY KEY, seen_at INTEGER NOT NULL) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS hook_wait_events_age ON hook_wait_events(seen_at)",
)
_HISTORY_LIMIT = 1024
TRACKED_SOURCES = frozenset({
    "claude_code", "codex_cli", "codex_desktop", "workbuddy", "codebuddy", "deepseek_harness", "kimi_code",
})
_WAIT_TO_RESOLUTION = {
    "approval.requested": "approval.resolved", "reply.requested": "reply.received",
}
_RESOLUTION_TO_WAIT = {value: key for key, value in _WAIT_TO_RESOLUTION.items()}
_RUN_TERMINALS = frozenset({"run.completed", "run.failed", "run.cancelled"})
_TURN_TERMINALS = frozenset({"turn.ended", "turn.failed", "stop_failure"})
TERMINALS = _TURN_TERMINALS | _RUN_TERMINALS
WAIT_EVENTS = frozenset(_WAIT_TO_RESOLUTION) | _RESOLUTION_TO_WAIT.keys()
TRACKED_EVENTS = WAIT_EVENTS | TERMINALS | {"activity.confirmed"}
_HASH_ID = re.compile(r"[0-9a-f]{32}\Z")


@dataclass(frozen=True)
class WaitContext:
    keys: tuple[str, ...]
    tool: str | None
    settle: tuple[str, ...] = ()
    unkeyed_progress: bool = False
    explicit_turn: bool = False
    explicit_request: bool = False


def request_keys(record, *, question=False):
    fields = ("request_id", "elicitation_id", "tool_use_id", "call_id") if question else (
        "request_id", "tool_use_id", "call_id")
    return tuple(dict.fromkeys(
        alias("request", value.strip()) for field in fields
        if isinstance(value := record.get(field), str) and value.strip()
    ))


def observe_with_waits(queue, identity, kind, record, *, turn=None, error=None,
                       settle=(), unkeyed_progress=False, **extra):
    """Supply request metadata to Outbox without exposing raw keys or tool names."""
    question = kind in ("reply.requested", "reply.received") or "reply.received" in settle
    keys = request_keys(record, question=question)
    request = keys[0] if keys else None
    if getattr(queue, "tracks_hook_waits", False):
        name = record.get("tool_name")
        tool = alias("tool", name.strip().lower()) if isinstance(name, str) and name.strip() else None
        if kind in _WAIT_TO_RESOLUTION and not keys and tool:
            request = alias("request", uuid4().hex)
        primary = record.get("request_id")
        extra["wait_context"] = WaitContext(keys, tool, settle, unkeyed_progress, turn is not None,
                                            isinstance(primary, str) and bool(primary.strip()))
    return queue.observe_hook(identity, kind, turn=turn, request=request, error=error, **extra)


def read_waits(db, run, turn=None, *, include_resolved=False):
    sql = "SELECT turn,kind,request,keys,tool FROM hook_waits WHERE run=?"
    if not include_resolved:
        sql += " AND resolved=0"
    if turn is not None:
        return db.execute(sql + " AND turn=?", (run, turn)).fetchall()
    return db.execute(sql, (run,)).fetchall()


def _matching_wait(rows, kind, context, turn, *, direct):
    candidates = [row for row in rows if row[1] == kind]
    if context.keys:
        if context.explicit_request:
            primary = [row for row in candidates if row[2] == context.keys[0]]
            if primary:
                return primary
            known = [row for row in candidates if context.keys[0] in json.loads(row[3])]
            if known:
                return known
        keys = set(context.keys)
        matches = [row for row in candidates if row[2] in keys or keys.intersection(json.loads(row[3]))]
        if context.explicit_request and len(matches) == 1 and matches[0][2] not in keys:
            # Both records name different requests. Sharing a tool is insufficient.
            return []
        return matches
    if direct or context.unkeyed_progress:
        return [row for row in candidates if row[0] == turn and not json.loads(row[3])
                and (row[4] is None or row[4] == context.tool)]
    return []


def _session(db, run):
    return db.execute("SELECT turn,closed,state FROM hook_sessions WHERE run=?", (run,)).fetchone()


def terminal_rejected(db, kind, run, turn):
    row = _session(db, run)
    if row and row[0] == turn and row[1] and rejects_state(row[2], kind):
        return True
    prior = db.execute("SELECT kind FROM hook_closed_turns WHERE run=? AND turn=?", (run, turn)).fetchone()
    return bool(prior and prior[0] and (prior[0] != "turn.ended" or kind == "turn.ended"))


def _terminal_scope(db, kind, run, turn):
    if kind in _RUN_TERMINALS:
        row = _session(db, run)
        if row and row[0] == turn:
            return "run=? AND (turn=? OR turn IN (SELECT turn FROM hook_seen_turns WHERE run=?))", (run, turn, run), True
    return "run=? AND turn=?", (run, turn), False


def terminal_settlements(db, event):
    payload = event["payload"]
    turn, request = payload["turn_id"], payload["request_id"]
    kind, run = event["event_type"], payload["run_id"]
    if terminal_rejected(db, kind, run, turn):
        return []
    scope, args, _ = _terminal_scope(db, kind, run, turn)
    rows = db.execute(f"SELECT turn, kind, request FROM hook_waits WHERE {scope} AND resolved=0 "
                      "ORDER BY turn, kind, request", args)
    # The original envelope settles both types at its own binding, including a null key.
    return [(_WAIT_TO_RESOLUTION[kind], tid, key or None) for tid, kind, key in rows
            if (tid, key) != (turn, request or "")]


def hook_settlements(db, event, context, previous_state):
    """Match ordinary results by key and complete the known waits in a terminal scope."""
    kind, payload = event["event_type"], event["payload"]
    run, turn, request = payload["run_id"], payload["turn_id"], payload["request_id"]
    direct_kind = _RESOLUTION_TO_WAIT.get(kind)
    if kind in TERMINALS:
        return terminal_settlements(db, event), turn, request
    if not context or (not context.settle and direct_kind is None):
        return [], turn, request
    all_turns = context.keys and not context.explicit_turn
    rows = read_waits(db, run, None if all_turns else turn, include_resolved=bool(context.keys))
    resolves = []
    for resolution in context.settle:
        wait_kind = _RESOLUTION_TO_WAIT[resolution]
        matches = _matching_wait(rows, wait_kind, context, turn, direct=False)
        if len(matches) == 1:
            matched_turn, _, key, _, _ = matches[0]
            resolves.append((resolution, matched_turn, key or None))
        elif not rows and previous_state == "approval_requested" and wait_kind == "approval.requested":
            # The pre-upgrade session summary did not preserve request keys.
            # An exact key or legacy null key still cannot close any other request.
            resolves.append((resolution, turn, context.keys[0] if context.keys else None))
    if direct_kind is not None:
        matches = _matching_wait(rows, direct_kind, context, turn, direct=True)
        if len(matches) == 1:
            return resolves, matches[0][0], matches[0][2] or None
        if len(matches) > 1:
            return resolves, None, None  # Ambiguous results must not settle even an unkeyed wait.
    return list(dict.fromkeys(resolves)), turn, request


def _prune_history(db):
    # Protect the whole run, including aliases shared with any parallel wait.
    db.execute("""
        DELETE FROM hook_waits WHERE rowid IN (
            SELECT old.rowid FROM (
                SELECT rowid, run FROM hook_waits WHERE resolved > 0
                ORDER BY resolved DESC, rowid DESC LIMIT -1 OFFSET ?
            ) old WHERE NOT EXISTS (
                SELECT 1 FROM hook_sessions WHERE run=old.run AND closed=0
            ) AND NOT EXISTS (
                SELECT 1 FROM hook_waits WHERE run=old.run AND resolved=0
            ) AND NOT EXISTS (
                SELECT 1 FROM queue WHERE json_valid(body) AND CAST(json_extract(body,'$.payload.run_id') AS TEXT)=old.run
            )
        )
    """, (_HISTORY_LIMIT,))


def init_schema(db):
    """Migrate the queue marker and replay history in the same writer transaction."""
    existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    # executescript would implicitly commit the migration before its backfill.
    for statement in OUTBOX_IDENTITY_SCHEMA.strip().rstrip(";").split(";"):
        db.execute(statement)
    work_columns = {row[1] for row in db.execute("PRAGMA table_info(hook_turn_work)")}
    work_migrated = not {"activity", "activity_detail"} <= work_columns
    for name in ("activity", "activity_detail"):
        if name not in work_columns:
            db.execute(f"ALTER TABLE hook_turn_work ADD COLUMN {name} TEXT")
    for statement in SCHEMA:
        db.execute(statement)
    columns = {row[1] for row in db.execute("PRAGMA table_info(hook_waits)")}
    if "hint_event" not in columns:
        db.execute("ALTER TABLE hook_waits ADD COLUMN hint_event TEXT")
    if "opened" not in columns:
        db.execute("ALTER TABLE hook_waits ADD COLUMN opened TEXT")
    had_wait_applied = any(row[1] == "wait_applied" for row in db.execute("PRAGMA table_info(queue)"))
    if not had_wait_applied:
        db.execute("ALTER TABLE queue ADD COLUMN wait_applied INTEGER NOT NULL DEFAULT 0")
        # Mark only queued rows that already belong to tracked hook wait/session state so plain
        # enqueue(ev) rows without wait metadata can still accept first-time hints after upgrade.
        kinds = tuple(TRACKED_EVENTS)
        placeholders = ",".join("?" for _ in kinds)
        db.execute(
            "UPDATE queue SET wait_applied=1 WHERE "
            f"CASE WHEN json_valid(body) THEN json_extract(body,'$.event_type') END IN ({placeholders}) "
            "AND (id IN (SELECT event_id FROM hook_wait_events) "
            "OR CASE WHEN json_valid(body) THEN json_extract(body,'$.payload.run_id') END IN ("
            "SELECT run FROM hook_sessions UNION SELECT run FROM hook_waits))",
            kinds,
        )
    _hook_migration.backfill(db, existing, work_migrated=work_migrated)
    if "hook_wait_events" not in existing or not had_wait_applied:
        backfill_wait_events(db)


def backfill_wait_events(db):
    """Populate replay history from queued wait/resolution envelopes on schema upgrade."""
    rows = db.execute(
        "SELECT id, body FROM queue WHERE wait_applied=1 ORDER BY position DESC LIMIT ?",
        (_HISTORY_LIMIT * 4,),
    ).fetchall()
    seen, base = [], time_ns()
    for idx, (event_id, raw) in enumerate(rows):
        try:
            ev = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(ev, dict) and ev.get("event_type") in TRACKED_EVENTS:
            seen.append((event_id, base - idx))
            if len(seen) >= _HISTORY_LIMIT:
                break
    if seen:
        db.executemany("INSERT OR IGNORE INTO hook_wait_events(event_id,seen_at) VALUES(?,?)", seen)
        db.execute("DELETE FROM hook_wait_events WHERE event_id IN (SELECT event_id FROM hook_wait_events "
                   "ORDER BY seen_at DESC, event_id DESC LIMIT -1 OFFSET ?)", (_HISTORY_LIMIT,))


def tracks_plain_import(db, event):
    kind = event["event_type"]
    if kind in TERMINALS or kind in _RESOLUTION_TO_WAIT:
        return True
    if kind not in _WAIT_TO_RESOLUTION:
        return False
    run = event["payload"]["run_id"]
    return db.execute("SELECT 1 FROM hook_sessions WHERE run=? UNION ALL SELECT 1 FROM hook_waits WHERE run=? "
                      "UNION ALL SELECT 1 FROM hook_unkeyed_order WHERE run=? LIMIT 1", (run, run, run)).fetchone() is not None


def apply_queued_wait(db, event, context, session=None):
    key = (event["event_id"],)
    row = db.execute("SELECT wait_applied FROM queue WHERE id=?", key).fetchone()
    if row is not None and not row[0]:
        db.execute("UPDATE queue SET wait_applied=1 WHERE id=?", key)
        apply_imported_wait(db, event, context, session)
    if context is not None and event["event_type"] in _WAIT_TO_RESOLUTION:
        p = event["payload"]
        db.execute("UPDATE hook_waits SET keys=?,tool=?,hint_event=NULL WHERE run=? AND turn=? AND kind=? "
                   "AND request=? AND resolved=0 AND hint_event=?",
                   (json.dumps(context.keys), context.tool, p["run_id"], p["turn_id"], event["event_type"],
                    p["request_id"] or "", event["event_id"]))


def apply_imported_wait(db, event, context, session):
    # Retain separate wait history for legacy imports and late hints on plain queue entries.
    kind = event["event_type"]
    if kind in TRACKED_EVENTS:
        inserted = db.execute("INSERT OR IGNORE INTO hook_wait_events(event_id,seen_at) VALUES(?,?)",
                              (event["event_id"], time_ns()))
        if inserted.rowcount != 1:
            return
        db.execute("DELETE FROM hook_wait_events WHERE event_id IN (SELECT event_id FROM hook_wait_events "
                   "ORDER BY seen_at DESC, event_id DESC LIMIT -1 OFFSET ?)", (_HISTORY_LIMIT,))
    changed = update_wait(db, event, context, session=session)
    if session and kind not in TERMINALS and changed is not None:
        session.apply(db, event, wait_changed=changed)


def update_wait(db, event, context=None, *, session=None):
    """Return whether pending work changed, or None for a suppressed opening."""
    kind = event["event_type"]
    payload = event["payload"]
    run, turn, request = payload["run_id"], payload["turn_id"], payload["request_id"] or ""
    if kind in _WAIT_TO_RESOLUTION:
        binding = (run, turn, kind)
        if request:
            if db.execute("SELECT 1 FROM hook_waits WHERE run=? AND turn=? AND kind=? AND request=? AND resolved>0",
                          (*binding, request)).fetchone():
                return None
        elif not _unkeyed_waits.allows(db, binding, event):
            return None
        if wait_closed(db, event, project=session is not None):
            return None
        keys = context.keys if context else ((request,) if request else ())
        tool = context.tool if context else None
        opened = None if request else _unkeyed_waits.add_opening(event)[0]
        hint_event = event["event_id"] if context is None else None
        inserted = db.execute("INSERT OR IGNORE INTO hook_waits (run,turn,kind,request,keys,tool,opened,hint_event) "
                              "VALUES(?,?,?,?,?,?,?,?)", (run, turn, kind, request, json.dumps(keys), tool, opened, hint_event))
        if opened and not inserted.rowcount:
            previous, = db.execute("SELECT opened FROM hook_waits WHERE run=? AND turn=? AND kind=? AND request=''",
                                   binding).fetchone()
            opened, earlier = _unkeyed_waits.add_opening(event, previous)
            db.execute("UPDATE hook_waits SET opened=?,hint_event=? WHERE run=? AND turn=? AND kind=? AND request=''",
                       (opened, hint_event, *binding))
            return earlier
        return bool(inserted.rowcount)
    if kind in TERMINALS:
        if terminal_rejected(db, kind, run, turn):
            return
        scope, args, covers_retired = _terminal_scope(db, kind, run, turn)
        record_closure = kind in _RUN_TERMINALS and (covers_retired or _session(db, run) is None)
        closed_at = _parse_utc_epoch(event["observed_at"]) if record_closure else None
        (session or SessionSync()).apply(db, event)
        if covers_retired:
            db.execute("INSERT OR IGNORE INTO hook_closed_turns(run,turn) "
                       "SELECT run,turn FROM hook_seen_turns WHERE run=? UNION ALL "
                       "SELECT run,turn FROM hook_turn_work WHERE run=?", (run, run))
        db.execute("INSERT OR REPLACE INTO hook_closed_turns VALUES(?,?,?,?)", (run, turn, kind, closed_at))
        remember_hook_turn(db, run, turn)
        kinds = _WAIT_TO_RESOLUTION
    elif kind in _RESOLUTION_TO_WAIT:
        kinds = (_RESOLUTION_TO_WAIT[kind],)
    elif kind == "activity.confirmed":
        states = {"approval_requested": "approval.requested", "awaiting_reply": "reply.requested"}
        open_kinds = {r[1] for r in read_waits(db, run, turn) if r[2] == request}
        pending = [state for state, name in states.items() if name in open_kinds]
        _, resolves = wait_effects(event, None, pending)
        kinds = [states[state] for state in resolves]
    else:
        return False
    changed = False
    for wait_kind in kinds:
        if request:
            binding = (run, turn, wait_kind, request)
            previous = db.execute("SELECT keys,resolved FROM hook_waits WHERE run=? AND turn=? AND kind=? AND request=?",
                                  binding).fetchone()
            changed |= bool(previous and not previous[1])
            keys = json.loads(previous[0]) if previous else []
            if context and (not previous or not previous[1]):
                keys = list(dict.fromkeys([*keys, *context.keys]))
            # Old databases use 1 for settled. Positive timestamps retain that meaning and order eviction.
            db.execute("INSERT INTO hook_waits (run,turn,kind,request,keys,resolved) VALUES(?,?,?,?,?,?) "
                       "ON CONFLICT(run,turn,kind,request) DO UPDATE SET resolved=excluded.resolved, keys=excluded.keys",
                       (*binding, json.dumps(keys), time_ns()))
        else:
            changed |= _unkeyed_waits.resolve(db, (run, turn, wait_kind), event)

    if kind in TERMINALS and (not request or kind in _RUN_TERMINALS):
        if kind in _RUN_TERMINALS:
            db.execute(f"DELETE FROM hook_waits WHERE {scope} AND request=''", args)
        db.execute(f"UPDATE hook_waits SET resolved=? WHERE {scope} AND request!='' AND resolved=0", (time_ns(), *args))
    if request or kind in TERMINALS:
        _prune_history(db)
    return changed


def requested_hints(db, events):
    hints = {}
    for event in events:
        kind = event["event_type"]
        if kind not in _WAIT_TO_RESOLUTION:
            continue
        payload = event["payload"]
        row = db.execute("SELECT keys,tool FROM hook_waits WHERE run=? AND turn=? AND kind=? AND request=? AND resolved=0",
                         (payload["run_id"], payload["turn_id"], kind, payload["request_id"] or "")).fetchone()
        if row is not None:
            hints[event["event_id"]] = {"keys": json.loads(row[0]), "tool": row[1]}
    return hints


def validate_hints(hints, request):
    if not isinstance(hints, dict) or set(hints) != {"keys", "tool"}:
        raise ValueError("Invalid hook wait correlation metadata.")
    keys, tool = hints["keys"], hints["tool"]
    if (not isinstance(keys, list) or len(keys) > 4 or (bool(keys) and keys[0] != request)
            or any(not _is_alias(key, "request-") for key in keys)
            or (tool is not None and not _is_alias(tool, "tool-"))):
        raise ValueError("Invalid hook wait correlation key.")
    return WaitContext(tuple(keys), tool)


def _is_alias(value, prefix):
    return (isinstance(value, str) and value.startswith(prefix)
            and _HASH_ID.fullmatch(value[len(prefix):]) is not None)


def persist_hook_events(queue, event, context, previous_state, session=SessionSync()):
    settlements, turn, request = hook_settlements(queue.db, event, context, previous_state)
    if turn is None:
        return None
    payload = event["payload"]
    if (turn, request) != (payload["turn_id"], payload["request_id"]):
        event = {**event, "payload": {**payload, "turn_id": turn, "request_id": request}}
    accepted, _ = _write_settled_events(queue, event, settlements, context, session)
    return accepted


def import_terminal(queue, event, context, *, session, reserved=0):
    """Import the original envelope once, expanding against the locked core database."""
    settlements = terminal_settlements(queue.db, event)
    return _write_settled_events(queue, event, settlements, context, session, imported=True, reserved=reserved)


def _write_settled_events(queue, event, settlements, context, session, *, imported=False, reserved=0):
    kind = event["event_type"]
    slots = queue.capacity - reserved
    if slots <= 0:
        return None, []
    if not settlements:
        if not queue._insert(event):
            return None, []
        apply_queued_wait(queue.db, event, context, session)
        return event, [event]
    if kind in TERMINALS:
        settlements = settlements[:slots - 1]
    queue.db.execute("SAVEPOINT hook_settlement")
    written = []
    clean = {k: v for k, v in event["payload"].items() if k not in ("error_code", "failure_reason")}
    for kind, turn, key in settlements:
        extra = queue._make_envelope(kind, dict(clean, turn_id=turn, request_id=key))
        extra["observed_at"] = event["observed_at"]
        if imported:
            extra["producer_id"] = IPC_SETTLEMENT_PRODUCER
        if not queue._insert(extra):
            break
        # A terminal's request aliases do not identify other waits in its scope.
        apply_queued_wait(queue.db, extra, None if event["event_type"] in TERMINALS else context, session)
        written.append(extra)
    else:
        if written and not imported:
            queue.seq += 1
            event["seq"] = queue.seq
        if queue._insert(event):
            apply_queued_wait(queue.db, event, context, session)
            queue.db.execute("RELEASE hook_settlement")
            return event, [*written, event]
        if event["event_type"] in ("tool.started", "tool.finished", "tool.failed"):
            # The exact settlement takes precedence over tool telemetry when the queue is full.
            queue.db.execute("RELEASE hook_settlement")
            return written[-1], written
    queue.db.execute("ROLLBACK TO hook_settlement")
    queue.db.execute("RELEASE hook_settlement")
    queue._count("rejected_hook_settlement")
    return None, []
