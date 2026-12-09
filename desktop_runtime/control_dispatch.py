"""Idempotent SQLite command journal with crash recovery for the V1.3 control gate."""

from __future__ import annotations

from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
import stat
import threading
import time

_SCHEMA = """
CREATE TABLE IF NOT EXISTS control_commands (
    command_id TEXT PRIMARY KEY,
    action_id TEXT NOT NULL,
    phone_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    delivered TEXT NOT NULL,
    audit_id TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    expected_created_at TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_control_commands_updated ON control_commands(updated_at);
"""


class ControlCommandStore:
    """Single-file command journal: reserve -> dispatching -> terminal, idempotent by command_id."""

    def __init__(self, data_dir: Path | str, *, clock=time.time, ttl_seconds: float = 86400.0) -> None:
        self.root = Path(data_dir).absolute()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.root / "control-state.sqlite"
        self._clock = clock
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self._lock = threading.RLock()
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)
        self._harden_permissions()
        self.recover_and_prune()

    def _verify_paths(self) -> None:
        directory = self.root.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or (os.name == "posix" and
                (directory.st_uid != os.getuid() or directory.st_mode & 0o022))):
            raise PermissionError("Unsafe control command directory")
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                info = self.path.with_name(self.path.name + suffix).lstat()
            except FileNotFoundError:
                continue
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or (os.name == "posix" and info.st_uid != os.getuid())):
                raise PermissionError("Unsafe control command file")

    def _harden_permissions(self) -> None:
        if os.name != "posix":
            return
        self._verify_paths()
        try:
            os.chmod(self.root, 0o700)
            os.chmod(self.path, 0o600)
        except OSError as exc:
            raise RuntimeError("Unable to secure the control command store") from exc

    def _connect(self) -> sqlite3.Connection:
        self._verify_paths()
        db = sqlite3.connect(self.path, timeout=2.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA busy_timeout=2000")
        return db

    @contextmanager
    def _write(self):
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def _fetch(self, db: sqlite3.Connection, command_id: str) -> dict | None:
        row = db.execute("SELECT * FROM control_commands WHERE command_id=?", (command_id,)).fetchone()
        return dict(row) if row is not None else None

    def get_command(self, command_id: str) -> dict | None:
        if type(command_id) is not str:
            return None
        with self._lock, closing(self._connect()) as db:
            return self._fetch(db, command_id)

    def reserve_command(self, *, command_id: str, action_id: str, phone_id: str, kind: str,
                        audit_id: str, expected_created_at: str = "") -> tuple[bool, dict]:
        now = float(self._clock())
        with self._lock, self._write() as db:
            existing = self._fetch(db, command_id)
            if existing is not None:
                return False, existing
            db.execute(
                "INSERT INTO control_commands(command_id, action_id, phone_id, kind, status, delivered, "
                "audit_id, reason, expected_created_at, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, 'reserved', 'none', ?, '', ?, ?, ?)",
                (command_id, action_id, phone_id, kind, audit_id, expected_created_at, now, now),
            )
            created = self._fetch(db, command_id)
            assert created is not None
            return True, created

    def mark_dispatching(self, command_id: str) -> dict | None:
        with self._lock, self._write() as db:
            db.execute(
                "UPDATE control_commands SET status='dispatching', updated_at=? "
                "WHERE command_id=? AND status='reserved'",
                (float(self._clock()), command_id),
            )
            return self._fetch(db, command_id)

    def finalize_command(self, command_id: str, *, status: str, delivered: str,
                         reason: str = "") -> dict | None:
        with self._lock, self._write() as db:
            db.execute(
                "UPDATE control_commands SET status=?, delivered=?, reason=?, updated_at=? WHERE command_id=?",
                (status, delivered, reason, float(self._clock()), command_id),
            )
            return self._fetch(db, command_id)

    def list_recent_commands(self, limit: int = 50) -> list[dict]:
        count = max(1, min(500, int(limit)))
        with self._lock, closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM control_commands ORDER BY updated_at DESC, command_id ASC LIMIT ?", (count,)
            ).fetchall()
            return [dict(row) for row in rows]

    def recover_and_prune(self) -> dict:
        now = float(self._clock())
        cutoff = now - self.ttl_seconds
        with self._lock, self._write() as db:
            recovered = db.execute(
                "UPDATE control_commands SET status='unknown', delivered='unknown', "
                "reason='process_restarted', updated_at=? WHERE status IN ('reserved', 'dispatching')",
                (now,),
            ).rowcount
            pruned = db.execute("DELETE FROM control_commands WHERE updated_at < ?", (cutoff,)).rowcount
        return {"recovered": int(recovered), "pruned": int(pruned)}
