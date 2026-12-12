"""Transactional, bounded SQLite FIFO. Network I/O never holds a writer lock."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import re
import sqlite3
from uuid import uuid4

from collector import _hook_waits
from collector._hook_session_sync import SessionSync
from collector._relay_sources import migrate_legacy_attempts
from collector._outbox_identity import (
    _parse_utc_epoch, is_blocked_event, mark_positions_evicted, owner_evicted, passive_identity, position_conflict,
    remember_event, resolve_hook_payload, seen_event, resolve_passive_identity, store_passive_identity,
)
from desktop_runtime.outbox_paths import profile_outbox_path
from shared.protocol import DISPLAY_FIELDS, FAILURE_REASONS, run_identity, validate_event

# Preserve both sides of waits and all terminal outcomes, including cancellation.
EVICTABLE = {"collector.heartbeat", "run.observed", "tool.started", "tool.finished",
             "tool.failed", "run.started", "turn.started", "run.idle"}
_TERMINAL_EVENTS = _hook_waits.TERMINALS
_FAILED_EVENTS = {"run.failed", "turn.failed", "stop_failure"}
_ACTIVE_TELEMETRY_FIELDS = ("activity", "activity_detail")
_RECONCILE_EVENTS = {"run.cancelled", "turn.ended", "run.idle"}
_TERMINAL_STATES = {"turn_ended", "completed", "failed", "cancelled"}
_HOOK_SESSION_EXTRA_COLS = (
    ("last_active_at", "TEXT"),
    ("state", "TEXT"),
    ("raw_session_id", "TEXT"),
)
_SAFE_RAW_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


def now_utc():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Outbox:
    def __init__(self, path, max_queue_size=4096, producer_id="mac-collector", *, timeout=0.15, clock=None,
                 defer_terminal_waits=False):
        if type(max_queue_size) is not int or max_queue_size < 1:
            raise ValueError("Invalid queue capacity")
        self.capacity = max_queue_size
        self.producer = producer_id
        self._now = now_utc if clock is None else clock
        self.epoch = uuid4().hex
        self.seq = 0
        self._defer_terminal_waits = defer_terminal_waits
        self._peek_cache = None
        self.db = sqlite3.connect(path, timeout=timeout, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS queue (
                position INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL,
                evictable INTEGER NOT NULL, body TEXT NOT NULL, validated_v1 INTEGER NOT NULL DEFAULT 0,
                wait_applied INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS eviction_order ON queue(evictable, position);
            CREATE INDEX IF NOT EXISTS heartbeat_eviction_order ON queue(position)
                WHERE evictable=1 AND
                      CASE WHEN json_valid(body) THEN json_extract(body,'$.event_type') END='collector.heartbeat';
            CREATE TABLE IF NOT EXISTS in_flight (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), last_position INTEGER, size INTEGER);
            CREATE TABLE IF NOT EXISTS quarantined_queue (
                position INTEGER NOT NULL, event_id TEXT NOT NULL, body TEXT NOT NULL, reason TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS counts (name TEXT PRIMARY KEY, n INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS hook_sessions (
                run TEXT PRIMARY KEY, identity TEXT NOT NULL, turn TEXT NOT NULL, closed INTEGER NOT NULL,
                last_active_at TEXT, state TEXT, raw_session_id TEXT);
            CREATE TABLE IF NOT EXISTS retry (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), failures INTEGER, next_at REAL);
            INSERT OR IGNORE INTO retry VALUES(1,0,0);
        """)

        with self.transaction():
            # Old collectors INSERT explicit columns. Their rows are checked on first read.
            if not self._has_validation_column():
                self.db.execute("ALTER TABLE queue ADD COLUMN validated_v1 INTEGER NOT NULL DEFAULT 0")
            for col, decl in self._missing_hook_session_columns():
                self.db.execute(f"ALTER TABLE hook_sessions ADD COLUMN {col} {decl}")
            _hook_waits.init_schema(self.db)
        migrate_legacy_attempts(self)

        self.db.execute("""
            CREATE TRIGGER IF NOT EXISTS revalidate_queue_edit AFTER UPDATE OF body,id ON queue
            WHEN NEW.validated_v1 != 0 BEGIN
                UPDATE queue SET validated_v1=0 WHERE position=NEW.position;
            END
        """)

    def _has_validation_column(self):
        return any(row[1] == "validated_v1" for row in self.db.execute("PRAGMA table_info(queue)"))

    def _missing_hook_session_columns(self):
        existing = {row[1] for row in self.db.execute("PRAGMA table_info(hook_sessions)")}
        return [(col, decl) for col, decl in _HOOK_SESSION_EXTRA_COLS if col not in existing]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    @contextmanager
    def transaction(self, *, immediate=True):
        self.db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def _count(self, name, n=1):
        self.db.execute("INSERT INTO counts VALUES(?,?) ON CONFLICT(name) DO UPDATE SET n=n+excluded.n",
                        (name, n))

    def stats(self):
        return dict(self.db.execute("SELECT name,n FROM counts"))

    def _prepare_event(self, event):
        validate_event(event)
        return json.dumps(event, separators=(",", ":"), sort_keys=True)

    def _insert(self, event, body=None, *, conflict=False, clash=False):
        if body is None:
            body = self._prepare_event(event)
        existing = self.db.execute("SELECT body FROM queue WHERE id=?", (event["event_id"],)).fetchone()
        if existing:
            if existing[0] == body:
                return True
            # An old Launcher import may still be queued when the same receipt is
            # imported after upgrade. Keep the original (possibly in-flight) bytes.
            if event["producer_id"] == "mac-launcher" and event.get("is_replay"):
                legacy_payload = {k: v for k, v in event["payload"].items() if k not in DISPLAY_FIELDS}
                legacy = {**event, "payload": legacy_payload}
                if existing[0] == json.dumps(legacy, separators=(",", ":"), sort_keys=True):
                    return True
            raise ValueError("Conflicting event ID")
        if clash:
            if owner_evicted(self.db, event):
                # The position owner never reached the relay; forwarding an orphan clash would apply it.
                remember_event(self.db, event, conflict=True, blocked=True)
                self._count("rejected_normal")
                return False
            # Lock any queued owner at the same producer position so Relay always observes it first.
            pos = (event["producer_id"], event["producer_epoch"], event["seq"])
            self.db.execute(
                "UPDATE queue SET evictable=0 WHERE json_valid(body) AND json_extract(body,'$.producer_id')=? "
                "AND json_extract(body,'$.producer_epoch')=? AND json_extract(body,'$.seq')=?", pos,
            )
        excess = self.db.execute("SELECT count(*) FROM queue").fetchone()[0] + 1 - self.capacity
        if excess > 0:
            flight = self.db.execute("SELECT last_position FROM in_flight").fetchone()
            protected = flight[0] if flight else 0
            # A periodic heartbeat or conflicting envelope must never push a business observation out.
            if event["event_type"] == "collector.heartbeat" or clash:
                victims = self.db.execute(
                    "SELECT position,id FROM queue INDEXED BY heartbeat_eviction_order "
                    "WHERE evictable=1 AND position>? AND CASE WHEN json_valid(body) THEN "
                    "json_extract(body,'$.event_type') END='collector.heartbeat' ORDER BY position LIMIT ?",
                    (protected, excess)
                ).fetchall()
            else:
                victims = self.db.execute(
                    "SELECT position,id FROM queue WHERE evictable=1 AND position>? ORDER BY position LIMIT ?",
                    (protected, excess)
                ).fetchall()
            if len(victims) < excess:
                if clash:
                    remember_event(self.db, event, conflict=True, blocked=True)
                self._count("rejected_normal" if (event["event_type"] in EVICTABLE or clash) else "rejected_critical")
                return False
            self.db.executemany("DELETE FROM queue WHERE position=?", [(pos,) for pos, _ in victims])
            mark_positions_evicted(self.db, [vid for _, vid in victims])
            self._count("evicted_normal", excess)
        # Mark conflicts consumed and evictable so they cannot project locally or evict real events.
        self.db.execute("INSERT INTO queue(id,evictable,body,validated_v1,wait_applied) VALUES(?,?,?,1,?)",
                        (event["event_id"], (event["event_type"] in EVICTABLE) or clash, body, int(conflict)))
        remember_event(self.db, event, conflict=conflict)
        return True

    def enqueue(self, event, *, hook_wait_hints=None):
        """Import a complete envelope without regenerating replay metadata."""
        body = self._prepare_event(event)
        with self.transaction():
            return self.insert_imported(event, body, hook_wait_hints=hook_wait_hints)

    def import_status(self, event):
        """Check under the FIFO writer lock, before any hook effects or terminal expansion."""
        eid = event["event_id"]
        if self.db.execute("SELECT 1 FROM queue WHERE id=?", (eid,)).fetchone():
            return "queued"
        if is_blocked_event(self.db, eid):
            return "blocked"
        if position_conflict(self.db, event):
            return "conflict"
        if seen_event(self.db, eid):
            return "seen"
        return None

    def insert_imported(self, event, body=None, *, hook_wait_hints=None, session=None):
        """Insert a validated import and its wait inside the caller's transaction."""
        status = self.import_status(event)
        if status == "blocked":
            self._count("rejected_normal")
            return False
        if status in ("seen", "conflict"):
            return self._insert(event, body, conflict=True, clash=status == "conflict")
        if not self._insert(event, body):
            return False
        # Only a plain import may enrich a queued request with first-time hints.
        if status == "queued" and session:
            return True
        if session and event["event_type"] not in _hook_waits.TRACKED_EVENTS:
            session.apply(self.db, event)
        elif session or hook_wait_hints is not None or _hook_waits.tracks_plain_import(self.db, event):
            _hook_waits.apply_queued_wait(self.db, event, hook_wait_hints, session)
        return True

    def import_identity(self, run_id):
        return passive_identity(self.db, run_id) or self.frozen_identity(run_id)

    def enqueue_passive(self, event):
        with self.transaction():
            ident, frozen = resolve_passive_identity(self.db, event)
            if not self._insert(frozen):
                return False
            store_passive_identity(self.db, ident)
            event["payload"] = frozen["payload"]
        return True

    def _make_envelope(self, kind, payload):
        self.seq += 1
        return dict(protocol_version=1, event_id=uuid4().hex, producer_id=self.producer,
                    producer_epoch=self.epoch, seq=self.seq, observed_at=self._now(),
                    event_type=kind, payload=payload)

    def emit(self, kind, payload):
        event = self._make_envelope(kind, payload)
        body = self._prepare_event(event)
        with self.transaction():
            return event if self._insert(event, body) else None

    def frozen_identity(self, run_id):
        if not isinstance(run_id, str) or not run_id:
            return None
        row = self.db.execute("SELECT identity FROM hook_sessions WHERE run=?", (run_id,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    tracks_hook_waits = True

    def observe_hook(self, identity, kind, *, turn=None, request=None, error=None, failure_reason=None,
                     new_turn=False, raw_session_id=None, wait_context=None):
        """Serialize fallback turn boundaries and freeze first-seen identity across CLI calls."""
        run = identity["run_id"]
        if wait_context is None and kind in _hook_waits.WAIT_EVENTS:
            wait_context = _hook_waits.WaitContext((request,) if request else (), None,
                                                   explicit_turn=turn is not None, explicit_request=bool(request))
        display = {k: identity[k] for k in DISPLAY_FIELDS if identity.get(k) is not None}
        eff_reason = failure_reason if failure_reason is not None else identity.get("failure_reason")
        if kind in _FAILED_EVENTS:
            telemetry = {"failure_reason": eff_reason} if eff_reason in FAILURE_REASONS else {}
        elif kind in _TERMINAL_EVENTS or kind == "run.idle":
            telemetry = {}
        else:
            telemetry = {k: identity[k] for k in _ACTIVE_TELEMETRY_FIELDS if identity.get(k) is not None}
            if "activity" not in telemetry:
                telemetry.pop("activity_detail", None)
        valid_sid = isinstance(raw_session_id, str) and _SAFE_RAW_SESSION_ID.fullmatch(raw_session_id)
        clean_raw_sid = raw_session_id if valid_sid else None
        ownership = run_identity(identity)
        base_identity = {**ownership, "capabilities": identity["capabilities"]}

        # Pre-validate and serialize outside the SQLite write lock for the common non-racing path.
        pre_row = self.db.execute(
            "SELECT identity,turn,closed,last_active_at,state,raw_session_id FROM hook_sessions WHERE run=?",
            (run,),
        ).fetchone()
        _, pre_turn, pre_raw_sid, pre_payload = resolve_hook_payload(
            base_identity, ownership, display, telemetry, clean_raw_sid,
            pre_row, kind, turn, request, error, new_turn,
        )
        pre_event = self._make_envelope(kind, pre_payload)
        pre_body = self._prepare_event(pre_event)

        with self.transaction():
            row = self.db.execute(
                "SELECT identity,turn,closed,last_active_at,state,raw_session_id FROM hook_sessions WHERE run=?",
                (run,),
            ).fetchone()
            passive = (passive_identity(self.db, run)
                       if row is None and identity["source"] == "deepseek_harness" else None)
            if row == pre_row and passive is None:
                resolved_turn, eff_raw_sid = pre_turn, pre_raw_sid
                event, body = pre_event, pre_body
            else:
                _, resolved_turn, eff_raw_sid, payload = resolve_hook_payload(
                    {**base_identity, **(passive or {})}, passive or ownership, display, telemetry, clean_raw_sid,
                    row, kind, turn, request, error, new_turn,
                )
                event, body = dict(pre_event, payload=payload), None
            session = SessionSync(eff_raw_sid)
            if kind in _TERMINAL_EVENTS:
                track_waits = not self._defer_terminal_waits
            else:
                track_waits = wait_context is not None or kind == "activity.confirmed"
            if track_waits:
                previous_state = row[4] if row and row[1] == resolved_turn and not row[2] else None
                return _hook_waits.persist_hook_events(self, event, wait_context, previous_state, session)
            if not self._insert(event, body):
                return None
            if kind not in _TERMINAL_EVENTS or not _hook_waits.terminal_rejected(self.db, kind, run, resolved_turn):
                session.apply(self.db, event)
            return event

    def open_hook_sessions(self, *, sources=None):
        """Return currently active non-terminal hook sessions for liveness and state reconciliation."""
        allowed = set(sources) if sources is not None else None
        rows = self.db.execute(
            "SELECT run,identity,turn,closed,last_active_at,state,raw_session_id "
            "FROM hook_sessions WHERE closed=0"
        ).fetchall()
        sessions = {}
        for run_id, raw_identity, turn, closed, last_active_at, state, raw_sid in rows:
            if closed or state in _TERMINAL_STATES or not last_active_at:
                continue
            try:
                frozen = json.loads(raw_identity)
            except ValueError:
                continue
            source = frozen.get("source") if isinstance(frozen, dict) else None
            if not isinstance(source, str) or (allowed is not None and source not in allowed):
                continue
            sessions[run_id] = dict(
                identity=frozen, source=source, session_id=frozen.get("session_id"),
                raw_session_id=raw_sid, turn_id=turn, closed=False,
                work_state=state or "running", last_seen_at=last_active_at,
            )
        return sessions

    def open_codex_sessions(self):
        return self.open_hook_sessions(sources=("codex_cli", "codex_desktop"))

    def reconcile_hook_session(self, run_id, kind="run.cancelled", *, cutoff_epoch=None, allowed_sources=None,
                               expected_turn=None, expected_guard=None):
        """Emit run.cancelled / turn.ended / run.idle if the session remains open and stale."""
        if kind not in _RECONCILE_EVENTS:
            raise ValueError("Unsupported reconciliation event")
        allowed = set(allowed_sources) if allowed_sources is not None else None
        with self.transaction():
            row = self.db.execute(
                "SELECT identity,turn,closed,last_active_at,state,raw_session_id FROM hook_sessions WHERE run=?",
                (run_id,),
            ).fetchone()
            if not row or row[2] or row[4] in _TERMINAL_STATES:
                return None
            raw_identity, turn, _, last_active_at, state, _ = row
            if (expected_turn is not None and turn != expected_turn) or (expected_guard and not expected_guard(self.db)):
                return None
            if kind == "run.idle" and (state or "running") != "running":
                return None
            if cutoff_epoch is not None:
                last_ts = _parse_utc_epoch(last_active_at)
                if last_ts is None or last_ts > cutoff_epoch:
                    return None
            try:
                frozen = json.loads(raw_identity)
            except ValueError:
                return None
            if not isinstance(frozen, dict) or (allowed is not None and frozen.get("source") not in allowed):
                return None
            event = self._make_envelope(kind, dict(frozen, turn_id=turn, request_id=None, activity=None))
            return _hook_waits.persist_hook_events(self, event, None, state)

    def cancel_stale_session(self, run_id, *, cutoff_epoch=None, expected_turn=None, expected_guard=None):
        return self.reconcile_hook_session(
            run_id, "run.cancelled", cutoff_epoch=cutoff_epoch,
            allowed_sources=("codex_cli", "codex_desktop"), expected_turn=expected_turn, expected_guard=expected_guard,
        )

    def _decode_rows(self, rows):
        # Decode and check legacy envelopes outside the reservation transaction.
        events, invalid = [], []
        for position, eid, body, validated in rows:
            try:
                event = json.loads(body)
                if not validated:
                    validate_event(event)
                if event["event_id"] != eid:
                    raise ValueError("Mismatched queue ID")
                events.append(event)
            except (ValueError, RecursionError):
                invalid.append((position, eid, body))
        if invalid:
            with self.transaction():
                for position, eid, body in invalid:
                    removed = self.db.execute("DELETE FROM queue WHERE position=? AND id=? AND body=?",
                                              (position, eid, body)).rowcount
                    if removed:
                        self.db.execute("INSERT INTO quarantined_queue VALUES(?,?,?,?)",
                                        (position, eid, body, "Invalid V1 MonitorEvent"))
                        self._count("quarantined_invalid")
                self._refresh_flight()
            return None  # Re-read the FIFO after quarantine.
        return events

    def peek(self):
        while True:
            rows = self.db.execute("SELECT position,id,body,validated_v1 FROM queue ORDER BY position LIMIT 1").fetchall()
            events = self._decode_rows(rows)
            if events is not None:
                return events[0] if events else None

    def peek_batch(self, limit):
        """Reserve the FIFO prefix across HTTP, backoff and sender restarts."""
        if type(limit) is not int or not 1 <= limit <= 256:
            raise ValueError("Invalid batch size (expected 1..256)")
        while True:
            rows = batch = None
            with self.transaction(immediate=False):
                flight = self.db.execute("SELECT last_position,size FROM in_flight").fetchone()
                if flight:
                    cand_rows = self.db.execute(
                        "SELECT position,id,body,validated_v1 FROM queue ORDER BY position LIMIT ?",
                        (flight[1] + 1,),
                    ).fetchall()
                    cand_batch = [row for row in cand_rows[:flight[1]] if row[0] <= flight[0]]
                    if cand_batch:
                        rows, batch = cand_rows, cand_batch
            if batch is None:
                with self.transaction():
                    # An older writer can evict the reserved prefix without updating in_flight.
                    self._discard_empty_flight()
                    flight = self.db.execute("SELECT last_position,size FROM in_flight").fetchone()
                    size = flight[1] if flight else limit
                    rows = self.db.execute(
                        "SELECT position,id,body,validated_v1 FROM queue ORDER BY position LIMIT ?", (size + 1,)
                    ).fetchall()
                    if flight:
                        batch = [row for row in rows[:size] if row[0] <= flight[0]]
                    else:
                        batch = rows[:size]
                        if batch:
                            self.db.execute("INSERT INTO in_flight VALUES(1,?,?)", (batch[-1][0], len(batch)))
            target_rows = rows[:len(batch) + 1]
            cache_key = tuple(target_rows)
            if self._peek_cache is not None and self._peek_cache[0] == cache_key:
                checked = self._peek_cache[1]
                return list(checked[:len(batch)]), len(checked) > len(batch)
            # Check the lookahead too: an invalid final row must not advertise
            # another batch and leave the last real wait waiting for a timeout.
            checked = self._decode_rows(target_rows)
            if checked is not None:
                if all(row[3] for row in target_rows):
                    self._peek_cache = (cache_key, checked)
                return list(checked[:len(batch)]), len(checked) > len(batch)

    def limit_flight(self, size):
        # last_position still fences the tail against concurrent producer eviction.
        self.db.execute("UPDATE in_flight SET size=min(size,?)", (size,))

    def quarantine_oversize(self, event_id):
        self.db.execute("INSERT INTO quarantined_queue SELECT position,id,body,? FROM queue WHERE id=?",
                        ("Relay rejected single event (HTTP 413)", event_id))
        self._count("quarantined_oversize")
        self.remove_acknowledged([event_id])

    def _discard_empty_flight(self):
        self.db.execute("DELETE FROM in_flight WHERE NOT EXISTS "
                        "(SELECT 1 FROM queue WHERE position <= in_flight.last_position)")

    def _refresh_flight(self):
        self._discard_empty_flight()
        # If quarantine or an ID-only ACK removed part of the reserved prefix,
        # a later INSERT may reuse its tail rowid. Keep only surviving members.
        self.db.execute("UPDATE in_flight SET (last_position,size) = "
                        "(SELECT max(position),min(in_flight.size,count(*)) FROM queue WHERE position <= in_flight.last_position)")

    def retry_state(self):
        return self.db.execute("SELECT failures,next_at FROM retry WHERE singleton=1").fetchone()

    def defer(self, deadline, failures):
        self.db.execute("UPDATE retry SET failures=?,next_at=? WHERE singleton=1", (failures, deadline))

    def acknowledge(self, event_id):
        self.acknowledge_many([event_id])

    def acknowledge_many(self, event_ids):
        with self.transaction():
            self.remove_acknowledged(event_ids)

    def remove_acknowledged(self, event_ids):
        """Remove a delivered prefix inside the caller's acknowledgement transaction."""
        self.db.executemany("DELETE FROM queue WHERE id=?", ((eid,) for eid in event_ids))
        self._refresh_flight()
        _hook_waits._prune_history(self.db)
        self.defer(0, 0)
