"""Companion host-process lease tracking and fail-safe liveness sweep for Windows Codex sessions."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import ntpath
import os
import re
import sqlite3
import time

from collector._hook_session_sync import observe_session_projections

CODEX_HOST_EXE_RE = re.compile(r"^codex(?:-[a-z0-9_]+)*\.exe$", re.IGNORECASE)
CODEX_HOOK_SOURCES = frozenset({"codex", "codex_cli", "codex_desktop"})
CODEX_CANONICAL_SOURCES = frozenset({"codex_cli", "codex_desktop"})
_TERMINAL_STATES = frozenset({"turn_ended", "completed", "failed", "cancelled"})
_SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")
_START_KEY_RE = re.compile(r"^[0-9]{1,32}$")
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$")
_TIMESTAMP_KEYS = (
    "last_seen_at", "state_observed_at", "observed_at", "updated_at",
    "last_activity_at", "started_at", "timestamp",
)
LEASE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS hook_host_leases (
    run TEXT PRIMARY KEY,
    turn TEXT NOT NULL,
    host_pid INTEGER NOT NULL,
    host_start_key TEXT NOT NULL,
    lease_at INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID
"""
_UPSERT_MONOTONIC_LEASE_SQL = """
INSERT INTO hook_host_leases(run, turn, host_pid, host_start_key, lease_at)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(run) DO UPDATE SET
    turn = excluded.turn,
    host_pid = excluded.host_pid,
    host_start_key = excluded.host_start_key,
    lease_at = excluded.lease_at
WHERE hook_host_leases.turn != excluded.turn
   OR excluded.lease_at > hook_host_leases.lease_at
"""


def is_codex_host_exe_name(exe_name: object) -> bool:
    if not isinstance(exe_name, str) or not exe_name:
        return False
    return bool(CODEX_HOST_EXE_RE.fullmatch(ntpath.basename(exe_name.strip())))


def is_valid_host_lease(pid: object, start_key: object) -> bool:
    return (
        type(pid) is int
        and 1 <= pid <= 0xFFFFFFFF
        and isinstance(start_key, str)
        and bool(_START_KEY_RE.fullmatch(start_key))
    )


def has_lease_table(db: sqlite3.Connection) -> bool:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hook_host_leases'"
    ).fetchone()
    return row is not None


def _lease_table_columns(db: sqlite3.Connection) -> set[str]:
    return {row[1] for row in db.execute("PRAGMA table_info(hook_host_leases)").fetchall()}


def _lease_table_has_turn(db: sqlite3.Connection) -> bool:
    return "turn" in _lease_table_columns(db)


def ensure_lease_table(db: sqlite3.Connection) -> None:
    db.execute(LEASE_TABLE_SQL)
    cols = _lease_table_columns(db)
    if "turn" not in cols:
        db.execute("ALTER TABLE hook_host_leases ADD COLUMN turn TEXT NOT NULL DEFAULT ''")
        db.execute("DELETE FROM hook_host_leases WHERE turn = ''")
    if "lease_at" not in cols:
        db.execute("ALTER TABLE hook_host_leases ADD COLUMN lease_at INTEGER NOT NULL DEFAULT 0")


def cleanup_closed_host_leases(db: sqlite3.Connection) -> None:
    """Delete companion leases for runs that closed, left hook_sessions, or advanced to another turn."""
    if not has_lease_table(db):
        return
    if not _lease_table_has_turn(db):
        db.execute("DELETE FROM hook_host_leases")
        return
    db.execute(
        "DELETE FROM hook_host_leases WHERE turn = '' OR NOT EXISTS ("
        "SELECT 1 FROM hook_sessions "
        "WHERE hook_sessions.run = hook_host_leases.run "
        "AND hook_sessions.closed = 0 "
        "AND hook_sessions.turn = hook_host_leases.turn)"
    )


def lease_matches_in_tx(
    db: sqlite3.Connection, run_id: str, expected_turn: str, expected_pid: int, expected_start_key: str,
) -> bool:
    """Re-verify inside the cancellation write transaction that the probed dead lease was not rebound."""
    if not has_lease_table(db) or not _lease_table_has_turn(db):
        return False
    row = db.execute(
        "SELECT turn, host_pid, host_start_key FROM hook_host_leases WHERE run = ?", (run_id,),
    ).fetchone()
    return bool(row and row[0] == expected_turn and row[1] == expected_pid and row[2] == expected_start_key)


def load_host_leases(db: sqlite3.Connection, run_ids=None, *, include_turn: bool = False):
    if not has_lease_table(db) or not _lease_table_has_turn(db):
        return {}
    allowed = set(run_ids) if run_ids is not None else None
    has_sessions = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hook_sessions'"
    ).fetchone() is not None
    if has_sessions:
        rows = db.execute(
            "SELECT L.run, L.turn, L.host_pid, L.host_start_key "
            "FROM hook_host_leases AS L "
            "JOIN hook_sessions AS S ON S.run = L.run AND S.closed = 0 AND S.turn = L.turn "
            "WHERE L.turn != ''"
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT run, turn, host_pid, host_start_key FROM hook_host_leases WHERE turn != ''"
        ).fetchall()
    leases = {}
    for run_id, turn, pid, start_key in rows:
        if allowed is not None and run_id not in allowed:
            continue
        if isinstance(run_id, str) and isinstance(turn, str) and turn and is_valid_host_lease(pid, start_key):
            leases[run_id] = (pid, start_key, turn) if include_turn else (pid, start_key)
    return leases


def capture_codex_host_lease(source: object) -> tuple[int, str] | None:
    src = source.strip().lower() if isinstance(source, str) else ""
    if src not in CODEX_HOOK_SOURCES or os.name != "nt":
        return None
    try:
        from platform_adapters._windows import find_codex_ancestor_lease
        found = find_codex_ancestor_lease()
    except Exception:
        return None
    if isinstance(found, tuple) and len(found) == 2 and is_valid_host_lease(found[0], found[1]):
        return found
    return None


def observe_record_with_lease(
    observe_fn, record: dict, source: str, redactor, queue, *,
    lease: tuple[int, str] | None = None,
):
    """Run observe_fn and persist/clean this invocation's own Codex host lease inside the same SQLite write tx."""
    src = source.strip().lower() if isinstance(source, str) else ""
    if src not in CODEX_HOOK_SOURCES or getattr(queue, "db", None) is None:
        return observe_fn(record, source, redactor, queue)

    effective_lease = lease if lease is not None else capture_codex_host_lease(src)
    if effective_lease is not None and not is_valid_host_lease(*effective_lease):
        effective_lease = None
    target_db = queue.db

    def _sync_in_tx(
        db, run_id, raw_ident, turn, closed, _switched, lease_replaceable, lease_backfillable, stamp_us=0,
    ):
        if db is not target_db or not isinstance(run_id, str) or not run_id:
            return
        try:
            ident = json.loads(raw_ident)
        except (TypeError, ValueError):
            return
        if not isinstance(ident, dict) or ident.get("source") not in CODEX_CANONICAL_SOURCES:
            return
        if closed:
            if has_lease_table(db):
                db.execute("DELETE FROM hook_host_leases WHERE run = ?", (run_id,))
            return
        if not isinstance(turn, str) or not turn:
            return
        if effective_lease is not None:
            if lease_replaceable:
                ensure_lease_table(db)
                db.execute(
                    _UPSERT_MONOTONIC_LEASE_SQL,
                    (run_id, turn, effective_lease[0], effective_lease[1], int(stamp_us)),
                )
            elif lease_backfillable:
                ensure_lease_table(db)
                db.execute("DELETE FROM hook_host_leases WHERE run = ? AND (turn = '' OR turn != ?)", (run_id, turn))
                db.execute(
                    "INSERT OR IGNORE INTO hook_host_leases(run, turn, host_pid, host_start_key, lease_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (run_id, turn, effective_lease[0], effective_lease[1], int(stamp_us)),
                )
        elif has_lease_table(db):
            if not _lease_table_has_turn(db):
                db.execute("DELETE FROM hook_host_leases WHERE run = ?", (run_id,))
            else:
                db.execute("DELETE FROM hook_host_leases WHERE run = ? AND (turn = '' OR turn != ?)", (run_id, turn))

    with observe_session_projections(_sync_in_tx):
        return observe_fn(record, source, redactor, queue)


def build_ipc_host_leases(
    changed_sessions: list[dict], source: str, *, lease: tuple[int, str] | None = None,
) -> dict[str, list]:
    effective = lease if lease is not None else capture_codex_host_lease(source)
    if effective is None or not is_valid_host_lease(*effective):
        return {}
    out: dict[str, list] = {}
    for row in changed_sessions:
        if not isinstance(row, dict) or row.get("closed"):
            continue
        ident = row.get("identity")
        run_id = row.get("run")
        if (
            isinstance(run_id, str)
            and _SAFE_RUN_ID.fullmatch(run_id)
            and isinstance(ident, dict)
            and ident.get("source") in CODEX_CANONICAL_SOURCES
        ):
            out[run_id] = [effective[0], effective[1]]
    return out


def validate_ipc_host_leases(raw_leases: object, *, max_entries: int = 32) -> dict[str, tuple[int, str]]:
    if not isinstance(raw_leases, dict) or len(raw_leases) > max_entries:
        raise ValueError("Invalid hook_host_leases dictionary.")
    validated: dict[str, tuple[int, str]] = {}
    for run_id, pair in raw_leases.items():
        if not isinstance(run_id, str) or not _SAFE_RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid hook_host_leases run_id.")
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("Invalid hook_host_leases entry.")
        pid, start_key = pair[0], pair[1]
        if not is_valid_host_lease(pid, start_key):
            raise ValueError("Invalid hook_host_leases pid or start_key.")
        validated[run_id] = (pid, start_key)
    return validated


def apply_ipc_host_leases_in_tx(
    db: sqlite3.Connection,
    leases: dict[str, tuple[int, str]],
    *,
    rejected_runs: set,
    allowed_runs: set[str] | None = None,
    expected_turns: dict[str, str] | None = None,
    replace_runs: set[str] | None = None,
    lease_timestamps_us: dict[str, int] | None = None,
) -> None:
    if leases:
        replace_rows: list[tuple[str, str, int, str, int]] = []
        insert_only_rows: list[tuple[str, str, int, str, int]] = []
        ts_map = lease_timestamps_us or {}
        for run_id, (pid, start_key) in leases.items():
            if run_id in rejected_runs or (allowed_runs is not None and run_id not in allowed_runs):
                continue
            row = db.execute(
                "SELECT identity, closed, turn FROM hook_sessions WHERE run=?", (run_id,)
            ).fetchone()
            if not row or row[1] or not isinstance(row[2], str) or not row[2]:
                continue
            db_turn = row[2]
            if expected_turns is not None and run_id in expected_turns and expected_turns[run_id] != db_turn:
                continue
            try:
                ident = json.loads(row[0])
            except ValueError:
                continue
            if isinstance(ident, dict) and ident.get("source") in CODEX_CANONICAL_SOURCES:
                stamp_us = int(ts_map.get(run_id, 0))
                target = replace_rows if (replace_runs is None or run_id in replace_runs) else insert_only_rows
                target.append((run_id, db_turn, pid, start_key, stamp_us))
        if replace_rows or insert_only_rows:
            ensure_lease_table(db)
            cleanup_closed_host_leases(db)
            if replace_rows:
                db.executemany(_UPSERT_MONOTONIC_LEASE_SQL, replace_rows)
            if insert_only_rows:
                db.executemany(
                    "INSERT OR IGNORE INTO hook_host_leases(run, turn, host_pid, host_start_key, lease_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    insert_only_rows,
                )
    cleanup_closed_host_leases(db)


def _parse_ts(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        return ts if math.isfinite(ts) else None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    if isinstance(value, str):
        text = value.strip()
        if not text or not _ISO_UTC_RE.fullmatch(text):
            return None
        try:
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            iso = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), iso)
            return datetime.fromisoformat(iso).timestamp()
        except ValueError:
            return None
    return None


def default_probe_process_instance_alive(pid: int, start_key: str) -> bool | None:
    if os.name != "nt":
        return None
    try:
        from platform_adapters._windows import probe_process_instance_alive
        return probe_process_instance_alive(pid, start_key)
    except Exception:
        return None


def find_stale_windows_codex_sessions(
    open_sessions: dict[str, dict],
    host_leases: dict[str, tuple[int, str]],
    *,
    instance_probe=None,
    now: float | None = None,
    grace_seconds: float = 45.0,
) -> list[str]:
    """Return open Codex run_ids past grace_seconds whose bound (host_pid, host_start_key) is confirmed dead.

    Fail-safe invariant: sessions without a bound host_pid lease, or where instance_probe returns None/True,
    are NEVER cancelled.
    """
    if not isinstance(open_sessions, dict) or not open_sessions:
        return []
    if not isinstance(host_leases, dict) or not host_leases:
        return []
    if isinstance(grace_seconds, bool) or not isinstance(grace_seconds, (int, float)) or not math.isfinite(grace_seconds):
        return []
    now_ts = _parse_ts(now) if now is not None else time.time()
    if now_ts is None:
        return []

    probe = instance_probe if instance_probe is not None else default_probe_process_instance_alive
    stale: list[str] = []
    for run_id, info in open_sessions.items():
        if not isinstance(run_id, str) or not run_id or not isinstance(info, dict):
            continue
        identity = info.get("identity") if isinstance(info.get("identity"), dict) else {}
        source = info.get("source") or identity.get("source")
        if source not in CODEX_CANONICAL_SOURCES:
            continue
        if info.get("closed") is True or info.get("work_state") in _TERMINAL_STATES:
            continue
        last_ts = None
        for key in _TIMESTAMP_KEYS:
            if key in info:
                last_ts = _parse_ts(info.get(key))
                if last_ts is not None:
                    break
        if last_ts is None or (now_ts - last_ts) < grace_seconds:
            continue
        lease = host_leases.get(run_id)
        if not isinstance(lease, tuple) or len(lease) not in (2, 3) or not is_valid_host_lease(lease[0], lease[1]):
            continue
        if len(lease) == 3 and (not isinstance(lease[2], str) or not lease[2] or lease[2] != info.get("turn_id")):
            continue
        try:
            alive = probe(lease[0], lease[1])
        except Exception:
            alive = None
        if alive is False:
            stale.append(run_id)
    return stale
