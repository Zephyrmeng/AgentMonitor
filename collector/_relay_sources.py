"""Wire source bindings for one destination of a collector outbox."""


class RelaySources:
    # Turns can reopen under the same run_id. Keep the binding across turn
    # boundaries, then expire it after 30 days without an acknowledged event.
    RETENTION = 30 * 86400

    def __init__(self, outbox, destination):
        self.outbox = outbox
        self.db = outbox.db
        self.destination = destination
        self.next_cleanup = 0
        self.new_attempts = []
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS relay_run_sources (
                destination TEXT, run TEXT, source TEXT NOT NULL, last_ack REAL NOT NULL,
                PRIMARY KEY(destination, run));
            CREATE INDEX IF NOT EXISTS relay_source_expiry ON relay_run_sources(last_ack);
            CREATE TABLE IF NOT EXISTS relay_attempt_sources (
                event_id TEXT, destination TEXT, source TEXT NOT NULL, PRIMARY KEY(event_id, destination));
            CREATE TRIGGER IF NOT EXISTS forget_relay_attempt AFTER DELETE ON queue BEGIN
                DELETE FROM relay_attempt_sources WHERE event_id=OLD.id;
            END;
        """)

    def project(self, batch, now):
        self.new_attempts.clear()
        if now >= self.next_cleanup:
            self.db.execute("DELETE FROM relay_run_sources WHERE last_ack < ?", (now - self.RETENTION,))
            self.next_cleanup = now + 3600
        runs = {event["payload"]["run_id"] for event in batch if "run_id" in event["payload"]}
        if not runs:
            return batch
        placeholders = ",".join("?" for _ in runs)
        published = dict(self.db.execute(
            f"SELECT run,source FROM relay_run_sources WHERE destination=? AND run IN ({placeholders})",
            (self.destination, *runs),
        ))
        ids = [event["event_id"] for event in batch]
        placeholders = ",".join("?" for _ in ids)
        attempted = dict(self.db.execute(
            f"SELECT event_id,source FROM relay_attempt_sources WHERE destination=? AND event_id IN ({placeholders})",
            (self.destination, *ids),
        ))
        projected = []
        for event in batch:
            payload = event["payload"]
            source = attempted.get(event["event_id"]) or published.get(payload.get("run_id"))
            if source is not None:
                event = {**event, "payload": {**payload, "source": source}}
            projected.append(event)
        return projected

    def reserve(self, previous, projected):
        # The relay may commit and lose the response. Journal this flight's
        # identity before the POST so a restarted sender can safely replay it.
        changes = [(event["event_id"], self.destination, event["payload"]["source"])
                   for old, event in zip(previous, projected)
                   if old["payload"].get("source") != event["payload"].get("source")]
        if changes:
            with self.outbox.transaction():
                self.db.executemany("INSERT OR REPLACE INTO relay_attempt_sources VALUES(?,?,?)", changes)
            self.new_attempts = [(eid, target) for eid, target, _ in changes]

    def reject(self):
        # Only forget projections first attempted in this round. An earlier
        # ambiguous POST may already have committed an older reservation.
        if self.new_attempts:
            with self.outbox.transaction():
                self.db.executemany("DELETE FROM relay_attempt_sources WHERE event_id=? AND destination=?",
                                    self.new_attempts)

    def confirm(self, original, delivered, now):
        # Called inside the queue ACK transaction. Only acknowledged changes
        # become run-wide bindings; attempt rows disappear with their envelopes.
        bindings = {(self.destination, event["payload"]["run_id"], event["payload"]["source"], now)
                    for old, event in zip(original, delivered)
                    if old["payload"].get("source") != event["payload"].get("source")}
        self.db.executemany("INSERT OR REPLACE INTO relay_run_sources VALUES(?,?,?,?)", bindings)
