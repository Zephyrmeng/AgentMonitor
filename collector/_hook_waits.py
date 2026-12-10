"""Correlate redacted hook request keys across separate collector invocations."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from time import time_ns
from uuid import uuid4

from collector.redactor import alias

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS hook_waits (
        run TEXT NOT NULL, turn TEXT NOT NULL, kind TEXT NOT NULL,
        request TEXT NOT NULL, keys TEXT NOT NULL, tool TEXT, resolved INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (run, turn, kind, request))""",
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


def hook_settlements(db, event, context, previous_state):
    """Resolve only a matched request. Keyed results without turn metadata may arrive late."""
    kind, payload = event["event_type"], event["payload"]
    run, turn, request = payload["run_id"], payload["turn_id"], payload["request_id"]
    direct_kind = _RESOLUTION_TO_WAIT.get(kind)
    if not context.settle and direct_kind is None:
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
    return resolves, turn, request


def _prune_history(db):
    # Older settlements still disambiguate tool-only results while a parallel wait is open.
    db.execute("""
        DELETE FROM hook_waits WHERE rowid IN (
            SELECT old.rowid FROM (
                SELECT rowid, run, kind, keys FROM hook_waits WHERE resolved > 0
                ORDER BY resolved DESC, rowid DESC LIMIT -1 OFFSET ?
            ) old WHERE NOT EXISTS (
                SELECT 1 FROM hook_waits live, json_each(live.keys) lk, json_each(old.keys) ok
                WHERE live.resolved=0 AND live.run=old.run AND live.kind=old.kind AND lk.value=ok.value
            )
        )
    """, (_HISTORY_LIMIT,))


def init_schema(db):
    """Migrate the queue marker and replay history in the same writer transaction."""
    had_wait_events = bool(db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hook_wait_events'",
    ).fetchone())
    for statement in SCHEMA:
        db.execute(statement)
    had_wait_applied = any(row[1] == "wait_applied" for row in db.execute("PRAGMA table_info(queue)"))
    if not had_wait_applied:
        db.execute("ALTER TABLE queue ADD COLUMN wait_applied INTEGER NOT NULL DEFAULT 0")
        # Mark only queued rows that already belong to tracked hook wait/session state so plain
        # enqueue(ev) rows without wait metadata can still accept first-time hints after upgrade.
        kinds = (*_WAIT_TO_RESOLUTION, *_RESOLUTION_TO_WAIT, *_RUN_TERMINALS, *_TURN_TERMINALS)
        placeholders = ",".join("?" for _ in kinds)
        db.execute(
            "UPDATE queue SET wait_applied=1 WHERE "
            f"CASE WHEN json_valid(body) THEN json_extract(body,'$.event_type') END IN ({placeholders}) "
            "AND (id IN (SELECT event_id FROM hook_wait_events) "
            "OR CASE WHEN json_valid(body) THEN json_extract(body,'$.payload.run_id') END IN ("
            "SELECT run FROM hook_sessions UNION SELECT run FROM hook_waits))",
            kinds,
        )
    if not had_wait_events or not had_wait_applied:
        backfill_wait_events(db)


def backfill_wait_events(db):
    """Populate replay history from queued wait/resolution envelopes on schema upgrade."""
    eligible = (*_WAIT_TO_RESOLUTION, *_RESOLUTION_TO_WAIT)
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
        if isinstance(ev, dict) and ev.get("event_type") in eligible:
            seen.append((event_id, base - idx))
            if len(seen) >= _HISTORY_LIMIT:
                break
    if seen:
        db.executemany("INSERT OR IGNORE INTO hook_wait_events(event_id,seen_at) VALUES(?,?)", seen)
        db.execute("DELETE FROM hook_wait_events WHERE event_id IN (SELECT event_id FROM hook_wait_events "
                   "ORDER BY seen_at DESC, event_id DESC LIMIT -1 OFFSET ?)", (_HISTORY_LIMIT,))


def apply_queued_wait(db, event, context):
    key = (event["event_id"],)
    row = db.execute("SELECT wait_applied FROM queue WHERE id=?", key).fetchone()
    if row is not None and not row[0]:
        db.execute("UPDATE queue SET wait_applied=1 WHERE id=?", key)
        apply_imported_wait(db, event, context)


def apply_imported_wait(db, event, context):
    # After ACK removes the queue row, request/resolution replay protection is bounded to _HISTORY_LIMIT.
    kind = event["event_type"]
    if kind in _WAIT_TO_RESOLUTION or kind in _RESOLUTION_TO_WAIT:
        inserted = db.execute("INSERT OR IGNORE INTO hook_wait_events(event_id,seen_at) VALUES(?,?)",
                              (event["event_id"], time_ns()))
        if inserted.rowcount != 1:
            return
        db.execute("DELETE FROM hook_wait_events WHERE event_id IN (SELECT event_id FROM hook_wait_events "
                   "ORDER BY seen_at DESC, event_id DESC LIMIT -1 OFFSET ?)", (_HISTORY_LIMIT,))
    update_wait(db, event, context)


def update_wait(db, event, context=None):
    kind = event["event_type"]
    payload = event["payload"]
    run, turn, request = payload["run_id"], payload["turn_id"], payload["request_id"] or ""
    if kind in _WAIT_TO_RESOLUTION:
        keys = context.keys if context else ((request,) if request else ())
        tool = context.tool if context else None
        db.execute("INSERT OR IGNORE INTO hook_waits (run,turn,kind,request,keys,tool) VALUES(?,?,?,?,?,?)",
                   (run, turn, kind, request, json.dumps(keys), tool))
        return
    if kind in _RUN_TERMINALS or kind in _TURN_TERMINALS:
        kinds = _WAIT_TO_RESOLUTION.keys()
    elif kind in _RESOLUTION_TO_WAIT:
        kinds = (_RESOLUTION_TO_WAIT[kind],)
    else:
        return
    for wait_kind in kinds:
        if request:
            binding = (run, turn, wait_kind, request)
            previous = db.execute("SELECT keys,resolved FROM hook_waits WHERE run=? AND turn=? AND kind=? AND request=?",
                                  binding).fetchone()
            keys = json.loads(previous[0]) if previous else []
            if context and (not previous or not previous[1]):
                keys = list(dict.fromkeys([*keys, *context.keys]))
            # Old databases use 1 for settled. Positive timestamps retain that meaning and order eviction.
            db.execute("INSERT INTO hook_waits (run,turn,kind,request,keys,resolved) VALUES(?,?,?,?,?,?) "
                       "ON CONFLICT(run,turn,kind,request) DO UPDATE SET resolved=excluded.resolved, keys=excluded.keys",
                       (*binding, json.dumps(keys), time_ns()))
            _prune_history(db)
        else:
            db.execute("DELETE FROM hook_waits WHERE run=? AND turn=? AND kind=? AND request=''",
                       (run, turn, wait_kind))


def waiting_state(db, run, turn):
    kinds = {row[1] for row in read_waits(db, run, turn)}
    if "approval.requested" in kinds:
        return "approval_requested"
    if "reply.requested" in kinds:
        return "awaiting_reply"
    return None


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


def persist_hook_events(queue, event, context, previous_state):
    settlements, turn, request = hook_settlements(queue.db, event, context, previous_state)
    if turn is None:
        return None
    payload = event["payload"]
    if (turn, request) != (payload["turn_id"], payload["request_id"]):
        event = {**event, "payload": {**payload, "turn_id": turn, "request_id": request}}
    if not settlements:
        if not queue._insert(event):
            return None
        apply_queued_wait(queue.db, event, context)
        return event
    queue.db.execute("SAVEPOINT hook_settlement")
    for kind, turn, key in settlements:
        clean = {k: v for k, v in payload.items() if k not in ("error_code", "failure_reason")}
        extra = queue._make_envelope(kind, dict(clean, turn_id=turn, request_id=key))
        extra["observed_at"] = event["observed_at"]
        if not queue._insert(extra):
            break
        apply_queued_wait(queue.db, extra, context)
    else:
        queue.seq += 1
        event["seq"] = queue.seq
        if queue._insert(event):
            apply_queued_wait(queue.db, event, context)
            queue.db.execute("RELEASE hook_settlement")
            return event
        if event["event_type"] in ("tool.started", "tool.finished", "tool.failed"):
            # The exact settlement takes precedence over tool telemetry when the queue is full.
            queue.db.execute("RELEASE hook_settlement")
            return extra
    queue.db.execute("ROLLBACK TO hook_settlement")
    queue.db.execute("RELEASE hook_settlement")
    queue._count("rejected_hook_settlement")
    return None
