"""Durable wire source bindings for one destination of a collector outbox."""

from shared.protocol import TELEMETRY_ONLY_SOURCES, strip_telemetry_fields_event


def migrate_legacy_attempts(outbox):
    """Attach run IDs before any producer may evict an old queue row."""
    db = outbox.db

    def columns():
        return {row[1] for row in db.execute("PRAGMA table_info(relay_attempt_sources)")}

    existing = columns()
    if not existing or "run" in existing:
        return
    with outbox.transaction():
        if "run" in columns():
            return
        db.execute("ALTER TABLE relay_attempt_sources ADD COLUMN run TEXT")
        db.execute("UPDATE relay_attempt_sources SET run=(SELECT json_extract(body,'$.payload.run_id') "
                   "FROM queue WHERE id=relay_attempt_sources.event_id AND json_valid(body))")
        db.execute("CREATE TABLE IF NOT EXISTS relay_source_metadata (name TEXT PRIMARY KEY)")
        db.execute("INSERT OR IGNORE INTO relay_source_metadata VALUES('missing_native_acks')")
        db.execute("DROP TRIGGER IF EXISTS forget_relay_attempt")
        db.execute("DROP INDEX IF EXISTS relay_source_expiry")


class RelaySources:
    def __init__(self, outbox, destination):
        self.outbox = outbox
        self.db = outbox.db
        self.destination = destination
        self.bound = {}
        self.new_attempts = []
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS relay_run_sources (
                destination TEXT, run TEXT, source TEXT NOT NULL, last_ack REAL NOT NULL,
                PRIMARY KEY(destination, run));
            CREATE TABLE IF NOT EXISTS relay_attempt_sources (
                event_id TEXT, destination TEXT, source TEXT NOT NULL, run TEXT,
                PRIMARY KEY(event_id, destination));
            CREATE TABLE IF NOT EXISTS relay_source_metadata (name TEXT PRIMARY KEY);
            CREATE INDEX IF NOT EXISTS relay_attempt_run ON relay_attempt_sources(destination,run);
        """)
        self.missing_native_acks = self.db.execute(
            "SELECT 1 FROM relay_source_metadata WHERE name='missing_native_acks'").fetchone() is not None

    def project(self, batch):
        self.new_attempts = []
        self.bound = {}
        runs = {ev["payload"]["run_id"] for ev in batch if "run_id" in ev["payload"]}
        self.mutable_runs = {ev["payload"]["run_id"] for ev in batch
                             if ev["payload"].get("source") in TELEMETRY_ONLY_SOURCES}
        self.retry_native = None
        if not runs:
            return batch
        args = (self.destination, *runs)
        where = "WHERE destination=? AND run IN (" + ",".join("?" for _ in runs) + ")"
        # An earlier POST may have committed even if another destination later
        # drained the queue. Confirmed bindings take precedence over reservations.
        attempts = self.db.execute(f"SELECT run,source,event_id FROM relay_attempt_sources {where}", args)
        for run, source, eid in attempts:
            self.bound[run] = source
            if len(batch) == 1 and eid == batch[0]["event_id"] and source in TELEMETRY_ONLY_SOURCES:
                self.retry_native = run
        confirmed = dict(self.db.execute(f"SELECT run,source FROM relay_run_sources {where}", args))
        self.bound.update(confirmed)
        if self.retry_native in confirmed:
            self.retry_native = None
        projected = []
        for event in batch:
            payload = event["payload"]
            if payload.get("run_id") in self.bound:
                event = {**event, "payload": {**payload, "source": self.bound[payload["run_id"]]}}
            projected.append(event)
        return projected

    def downgrade(self, batch):
        return [strip_telemetry_fields_event(ev, compat_source=ev["payload"].get("run_id") not in self.bound)
                for ev in batch]

    def reserve(self, batch):
        # Journal mutable sources before sending, including the first native POST.
        rows = {}
        for event in batch:
            payload = event["payload"]
            run = payload.get("run_id")
            if run in self.mutable_runs and run not in self.bound:
                rows.setdefault(run, (event["event_id"], self.destination, payload["source"], run))
        if rows:
            with self.outbox.transaction():
                self.db.executemany("INSERT INTO relay_attempt_sources(event_id,destination,source,run) VALUES(?,?,?,?)",
                                    rows.values())
            self.new_attempts = [(eid, target) for eid, target, _, _ in rows.values()]

    def retry_single_native(self, event):
        # An ambiguous native POST may never have reached an older relay. Only
        # renegotiate its own envelope after all native forms got an isolated 422.
        if self.retry_native is None:
            return None
        projected = strip_telemetry_fields_event(event)
        self.db.execute("UPDATE relay_attempt_sources SET source=? WHERE event_id=? AND destination=?",
                        (projected["payload"]["source"], event["event_id"], self.destination))
        self.new_attempts = [(event["event_id"], self.destination)]
        return projected

    def reject(self):
        if self.new_attempts:
            with self.outbox.transaction():
                self.db.executemany("DELETE FROM relay_attempt_sources WHERE event_id=? AND destination=?",
                                    self.new_attempts)
            self.new_attempts = []

    def confirm(self, delivered, now):
        # The binding, destination-specific cleanup and queue ACK share a transaction.
        bindings = [(self.destination, payload["run_id"], payload["source"], now)
                    for payload in (event["payload"] for event in delivered) if "run_id" in payload]
        self.db.executemany("INSERT INTO relay_run_sources VALUES(?,?,?,?) ON CONFLICT(destination,run) "
                            "DO UPDATE SET last_ack=excluded.last_ack", bindings)
        self.db.executemany("DELETE FROM relay_attempt_sources WHERE destination=? AND run=?",
                            ((target, run) for target, run, _, _ in bindings))
