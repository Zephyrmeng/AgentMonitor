"""Durable arrival log and published snapshot version floor."""

from collections.abc import Iterator
import json
import os
from pathlib import Path
import secrets
import sqlite3

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

from shared.protocol import Reducer, validate_event


def _is_memory_db(path: str | Path) -> bool:
    return str(path) == ":memory:"


def _acquire_process_lock(path: str | Path) -> int | None:
    """Hold an exclusive non-blocking flock on canonical path so two relays cannot share one SQLite DB."""
    if fcntl is None or _is_memory_db(path):
        return None
    canonical = Path(os.path.realpath(os.fspath(path)))
    if canonical.parent:
        canonical.parent.mkdir(parents=True, exist_ok=True)
    lock_path = canonical.with_name(canonical.name + ".lock")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise RuntimeError(
            "Relay database is already locked by another single-authority instance"
        ) from None
    except OSError:
        os.close(fd)
        raise
    return fd


class EventStore:
    def __init__(self, path: str | Path):
        self._lock_fd = _acquire_process_lock(path)
        self.db = None
        try:
            self.db = sqlite3.connect(path)
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS events (
                    cursor_seq INTEGER PRIMARY KEY,
                    event_id TEXT NOT NULL UNIQUE,
                    event_json TEXT NOT NULL,
                    received_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS quarantined_events (
                    authority_id TEXT NOT NULL, cursor_seq INTEGER NOT NULL, event_id TEXT NOT NULL,
                    body TEXT NOT NULL, received_at TEXT NOT NULL, reason TEXT NOT NULL,
                    PRIMARY KEY(authority_id, cursor_seq)
                );
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value INTEGER NOT NULL
                );
            """)
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('authority_id', ?)",
                                ("auth-" + secrets.token_hex(8),))
                self.authority_id, = self.db.execute(
                    "SELECT value FROM meta WHERE key = 'authority_id'"
                ).fetchone()
            self.cursor = self.db.execute(
                "SELECT coalesce(max(cursor_seq), 0) FROM events"
            ).fetchone()[0]
        except BaseException:
            try:
                if self.db is not None:
                    try:
                        self.db.close()
                    finally:
                        self.db = None
            finally:
                self._release_lock()
            raise

    def _release_lock(self):
        fd = getattr(self, "_lock_fd", None)
        if fd is not None:
            self._lock_fd = None
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def close(self):
        try:
            self.db.close()
        finally:
            self._release_lock()

    def last_version(self) -> int:
        row = self.db.execute(
            "SELECT value FROM meta WHERE key = 'snapshot_version'"
        ).fetchone()
        return row[0] if row else 0

    def restore_reducer(self, *, stale_seconds: int, version_floor: int = 0) -> Reducer:
        def rebuild():
            reducer = Reducer(snapshot_version=max(version_floor, self.last_version()),
                              stale_after_seconds=stale_seconds, authority_id=self.authority_id)
            for cursor, event, _ in self.arrivals():
                if reducer.apply_event(event, is_replay=True).cursor_seq != cursor:
                    raise RuntimeError("Invalid durable arrival order")
            return reducer

        try:
            return rebuild()
        except (ValueError, RecursionError):
            if not self._quarantine_invalid():
                raise
            return rebuild()

    def _quarantine_invalid(self):
        # The mobile history protocol requires contiguous cursors. Compact valid
        # arrivals under a fresh authority so old client cursors cannot skip them.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            invalid = []
            for cursor, eid, body, received in self.db.execute(
                "SELECT cursor_seq,event_id,event_json,received_at FROM events ORDER BY cursor_seq"
            ):
                try:
                    validate_event(json.loads(body))
                except (ValueError, RecursionError):
                    invalid.append((self.authority_id, cursor, eid, body, received, "Invalid V1 MonitorEvent"))
            if not invalid:
                return False
            self.db.executemany("INSERT INTO quarantined_events VALUES(?,?,?,?,?,?)", invalid)
            self.db.executemany("DELETE FROM events WHERE cursor_seq=?", ((row[1],) for row in invalid))
            cursors = self.db.execute("SELECT cursor_seq FROM events ORDER BY cursor_seq").fetchall()
            self.db.executemany("UPDATE events SET cursor_seq=? WHERE cursor_seq=?",
                                ((new, old) for new, (old,) in enumerate(cursors, 1) if new != old))
            authority = "auth-" + secrets.token_hex(8)
            self.db.execute("UPDATE meta SET value=? WHERE key='authority_id'", (authority,))
        self.authority_id = authority
        self.cursor = len(cursors)
        return True

    @property
    def quarantined_count(self):
        return self.db.execute("SELECT count(*) FROM quarantined_events").fetchone()[0]

    def save_version(self, version: int):
        with self.db:
            self.db.execute("""
                INSERT INTO meta(key, value) VALUES ('snapshot_version', ?)
                ON CONFLICT(key) DO UPDATE SET value = max(value, excluded.value)
            """, (version,))

    def append(self, events: list[dict], received_at: str) -> list[int]:
        """Commit the whole validated batch before changing any in-memory projection."""
        cursor = self.cursor
        positions = []
        with self.db:
            for event in events:
                event_id = event["event_id"]
                row = self.db.execute(
                    "SELECT cursor_seq FROM events WHERE event_id = ?", (event_id,)
                ).fetchone()
                if row:
                    positions.append(row[0])
                    continue
                cursor += 1
                self.db.execute(
                    "INSERT INTO events VALUES (?, ?, ?, ?)",
                    (cursor, event_id, json.dumps(event, ensure_ascii=False, separators=(",", ":")), received_at),
                )
                positions.append(cursor)
        self.cursor = cursor
        return positions

    def arrivals(self, after_cursor: int = 0, *, limit: int = -1, tail: bool = False
                 ) -> Iterator[tuple[int, dict, str]]:
        # SQLite LIMIT -1 is the streaming rebuild path. Public history reads are bounded.
        sql = """
            SELECT cursor_seq, event_json, received_at FROM events
            WHERE cursor_seq > ? ORDER BY cursor_seq ASC LIMIT ?
        """
        if tail:
            sql = """SELECT * FROM (
                SELECT cursor_seq, event_json, received_at FROM events
                WHERE cursor_seq > ? ORDER BY cursor_seq DESC LIMIT ?
            ) ORDER BY cursor_seq ASC"""
        for cursor, event_json, received_at in self.db.execute(sql, (after_cursor, limit)):
            yield cursor, json.loads(event_json), received_at
