"""SQLite persistence and sandbox-IPC sync helpers for Antigravity Swarm settlement and reopened turns."""
from __future__ import annotations

import math
import re
import sqlite3

from collector._hook_waits import TERMINALS
from collector._outbox_identity import _parse_utc_epoch

_SAFE_TOKEN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")
_MAX_DONE_SEQ = 1 << 62


def record_swarm_settled(db, run_id: str, settled_at: float | None, done_seq: int) -> None:
    if db is None or not run_id or settled_at is None:
        return
    try:
        ts = float(settled_at)
        if not math.isfinite(ts) or ts <= 0:
            return
        db.execute(
            "CREATE TABLE IF NOT EXISTS hook_swarm_settled ("
            "run TEXT PRIMARY KEY, settled_at REAL NOT NULL, done_seq INTEGER NOT NULL) WITHOUT ROWID"
        )
        eff_seq = max(0, int(done_seq))
        if eff_seq > 0:
            db.execute(
                "INSERT INTO hook_swarm_settled VALUES(?,?,?) ON CONFLICT(run) DO UPDATE SET "
                "settled_at=excluded.settled_at, done_seq=excluded.done_seq "
                "WHERE excluded.done_seq > hook_swarm_settled.done_seq "
                "OR (excluded.done_seq = hook_swarm_settled.done_seq AND excluded.settled_at > hook_swarm_settled.settled_at "
                "AND hook_swarm_settled.done_seq = 0)",
                (run_id, ts, eff_seq),
            )
        else:
            db.execute("INSERT OR IGNORE INTO hook_swarm_settled VALUES(?,?,0)", (run_id, ts))
    except (sqlite3.Error, TypeError, ValueError):
        pass


def get_swarm_settled(db, run_id: str) -> tuple[float, int] | None:
    if db is None or not run_id:
        return None
    try:
        row = db.execute("SELECT settled_at, done_seq FROM hook_swarm_settled WHERE run=?", (run_id,)).fetchone()
        return (float(row[0]), int(row[1])) if row is not None else None
    except sqlite3.Error:
        return None


def clear_swarm_settled(db, run_id: str) -> None:
    if db is None or not run_id:
        return
    try:
        db.execute("DELETE FROM hook_swarm_settled WHERE run=?", (run_id,))
    except sqlite3.Error:
        pass


def _is_known_historical_turn(db, run_id: str, turn_id: str) -> bool:
    if db is None or not run_id or not turn_id:
        return False
    for table in ("hook_seen_turns", "hook_closed_turns"):
        try:
            if db.execute(f"SELECT 1 FROM {table} WHERE run=? AND turn=? LIMIT 1", (run_id, turn_id)).fetchone():
                return True
        except sqlite3.Error:
            continue
    return False


def record_reopened_turn(db, run_id: str, old_turn: str | None, new_turn: str | None) -> None:
    if db is None or not old_turn or not new_turn or old_turn == new_turn:
        return
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS hook_reopened_turns ("
            "run TEXT PRIMARY KEY, source_turn TEXT NOT NULL, active_turn TEXT NOT NULL) WITHOUT ROWID"
        )
        prev = db.execute("SELECT source_turn, active_turn FROM hook_reopened_turns WHERE run=?", (run_id,)).fetchone()
        origin = prev[0] if (prev and prev[1] == old_turn) else old_turn
        db.execute("INSERT OR REPLACE INTO hook_reopened_turns VALUES(?,?,?)", (run_id, origin, new_turn))
    except sqlite3.Error:
        pass


def clear_reopened_turn(db, run_id: str) -> None:
    if db is None or not run_id:
        return
    try:
        db.execute("DELETE FROM hook_reopened_turns WHERE run=?", (run_id,))
    except sqlite3.Error:
        pass


def resolve_reopened_turn(
    queue, run_id: str, turn_alias: str | None, *, clear_all: bool = False, is_terminal: bool = False,
) -> str | None:
    db = getattr(queue, "db", None)
    if db is None:
        return turn_alias
    try:
        if clear_all and turn_alias is None:
            db.execute("DELETE FROM hook_reopened_turns WHERE run=?", (run_id,))
            return None
        if turn_alias is None:
            return None
        row = db.execute("SELECT source_turn, active_turn FROM hook_reopened_turns WHERE run=?", (run_id,)).fetchone()
        if not row:
            return turn_alias
        source_turn, active_turn = row
        if turn_alias == source_turn:
            return source_turn if (clear_all and getattr(queue, "_defer_terminal_waits", False)) else active_turn
        if clear_all and turn_alias == active_turn:
            db.execute("DELETE FROM hook_reopened_turns WHERE run=?", (run_id,))
            return turn_alias
        if turn_alias != active_turn and not is_terminal and not _is_known_historical_turn(db, run_id, turn_alias):
            db.execute("DELETE FROM hook_reopened_turns WHERE run=?", (run_id,))
    except sqlite3.Error:
        return turn_alias
    return turn_alias


def read_reopened_turns_ro(ro_db) -> list[tuple[str, str, str]]:
    try:
        if ro_db.execute("SELECT 1 FROM sqlite_master WHERE name='hook_reopened_turns'").fetchone():
            return ro_db.execute("SELECT run,source_turn,active_turn FROM hook_reopened_turns").fetchall()
    except sqlite3.Error:
        pass
    return []


def apply_preloaded_reopened_turns(mem_db, rows: list[tuple[str, str, str]]) -> None:
    if not rows:
        return
    mem_db.execute(
        "CREATE TABLE IF NOT EXISTS hook_reopened_turns ("
        "run TEXT PRIMARY KEY, source_turn TEXT NOT NULL, active_turn TEXT NOT NULL) WITHOUT ROWID"
    )
    mem_db.executemany("INSERT OR REPLACE INTO hook_reopened_turns VALUES(?,?,?)", rows)


def preload_swarm_state_ro(ro_db) -> tuple[list[tuple[str, str, str]], list[tuple[str, str]]]:
    reopened = read_reopened_turns_ro(ro_db)
    if not reopened:
        return [], []
    runs = tuple({row[0] for row in reopened if isinstance(row[0], str) and row[0]})
    seen: list[tuple[str, str]] = []
    if not runs:
        return reopened, seen
    marks = ",".join("?" for _ in runs)
    for table in ("hook_seen_turns", "hook_closed_turns"):
        try:
            if ro_db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                seen.extend(ro_db.execute(f"SELECT run,turn FROM {table} WHERE run IN ({marks})", runs).fetchall())
        except sqlite3.Error:
            continue
    return reopened, seen


def apply_preloaded_swarm_state(
    mem_db, state: tuple[list[tuple[str, str, str]], list[tuple[str, str]]] | None,
) -> None:
    if not state:
        return
    reopened, seen = state
    apply_preloaded_reopened_turns(mem_db, reopened)
    if seen:
        mem_db.executemany("INSERT OR IGNORE INTO hook_seen_turns(run,turn) VALUES(?,?)", seen)


def remap_reopened_event_in_tx(db, ev: dict) -> dict:
    payload = ev.get("payload")
    if db is None or not isinstance(payload, dict):
        return ev
    run, turn = payload.get("run_id"), payload.get("turn_id")
    if not isinstance(run, str) or not run:
        return ev
    kind = ev.get("event_type")
    if kind == "run.started" and (not isinstance(turn, str) or not turn):
        clear_reopened_turn(db, run)
        return ev
    if not isinstance(turn, str) or not turn:
        return ev
    try:
        row = db.execute("SELECT source_turn, active_turn FROM hook_reopened_turns WHERE run=?", (run,)).fetchone()
    except sqlite3.Error:
        return ev
    if not row:
        return ev
    source_turn, active_turn = row
    if kind == "run.started":
        if turn == source_turn:
            return {**ev, "payload": {**payload, "turn_id": active_turn}}
        if turn == active_turn or not _is_known_historical_turn(db, run, turn):
            clear_reopened_turn(db, run)
        return ev
    if turn == source_turn:
        return {**ev, "payload": {**payload, "turn_id": active_turn}}
    if turn != active_turn and kind not in TERMINALS and not _is_known_historical_turn(db, run, turn):
        clear_reopened_turn(db, run)
    return ev


def snapshot_swarm_settled(db) -> dict[str, tuple[float, int]]:
    if db is None:
        return {}
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='hook_swarm_settled'").fetchone():
            return {}
        return {
            str(run): (float(ts), int(seq))
            for run, ts, seq in db.execute("SELECT run, settled_at, done_seq FROM hook_swarm_settled").fetchall()
        }
    except sqlite3.Error:
        return {}


def export_ipc_swarm_settled_delta(db, before: dict[str, tuple[float, int]]) -> dict[str, dict]:
    after = snapshot_swarm_settled(db)
    return {
        run: {"settled_at": ts, "done_seq": seq}
        for run, (ts, seq) in after.items()
        if before.get(run) != (ts, seq)
    }


def validate_ipc_swarm_settled(raw: object, *, max_entries: int = 32) -> dict[str, tuple[float, int]]:
    if not isinstance(raw, dict) or len(raw) > max_entries:
        raise ValueError("Invalid hook swarm settled map.")
    out: dict[str, tuple[float, int]] = {}
    for run_id, entry in raw.items():
        if not isinstance(run_id, str) or not _SAFE_TOKEN_ID.fullmatch(run_id) or not isinstance(entry, dict):
            raise ValueError("Invalid hook swarm settled entry.")
        if set(entry.keys()) != {"settled_at", "done_seq"}:
            raise ValueError("Unexpected fields in hook swarm settled entry.")
        ts, seq = entry.get("settled_at"), entry.get("done_seq")
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            raise ValueError("Invalid hook swarm settled timestamp.")
        try:
            fts = float(ts)
        except OverflowError as exc:
            raise ValueError("Invalid hook swarm settled timestamp.") from exc
        if not math.isfinite(fts) or fts <= 0:
            raise ValueError("Invalid hook swarm settled timestamp.")
        if type(seq) is not int or not (0 <= seq <= _MAX_DONE_SEQ):
            raise ValueError("Invalid hook swarm settled done_seq.")
        out[run_id] = (fts, seq)
    return out


def _hook_session_projection(db, run_id: str) -> tuple[str | None, bool] | None:
    try:
        row = db.execute("SELECT turn, closed FROM hook_sessions WHERE run=?", (run_id,)).fetchone()
        return (row[0] if isinstance(row[0], str) else None, bool(row[1])) if row is not None else None
    except sqlite3.Error:
        return None


def apply_ipc_swarm_settled_in_tx(
    db, validated: dict[str, tuple[float, int]], accepted_events: list[dict], *,
    rejected_runs: set[str], conflicted_ids: set[str],
) -> None:
    if db is None:
        return
    terminal_turns: dict[str, set[str]] = {}
    started_turns: dict[str, set[str]] = {}
    for ev in accepted_events:
        if ev.get("event_id") in conflicted_ids:
            continue
        payload = ev.get("payload")
        run = payload.get("run_id") if isinstance(payload, dict) else None
        turn = payload.get("turn_id") if isinstance(payload, dict) else None
        if not isinstance(run, str) or not run or run in rejected_runs:
            continue
        kind = ev.get("event_type")
        if kind in TERMINALS:
            terminal_turns.setdefault(run, set()).update((turn,) if isinstance(turn, str) and turn else ())
        elif kind in ("run.started", "turn.started"):
            started_turns.setdefault(run, set()).update((turn,) if isinstance(turn, str) and turn else ())
    for run, turns in started_turns.items():
        if run not in validated:
            proj = _hook_session_projection(db, run)
            if proj is not None and not proj[1] and bool(turns) and proj[0] in turns:
                clear_swarm_settled(db, run)
    for run, (settled_at, done_seq) in validated.items():
        if run in rejected_runs or run not in terminal_turns:
            continue
        proj = _hook_session_projection(db, run)
        turns = terminal_turns[run]
        if proj is not None and proj[1] and bool(turns) and proj[0] in turns:
            record_swarm_settled(db, run, settled_at, done_seq)


def query_closed_watermark(db, run_id: str, last_active_at: str | None) -> float | None:
    stamps = [ts for ts in (_parse_utc_epoch(last_active_at),) if ts is not None]
    for sql in (
        "SELECT MAX(closed_at) FROM hook_closed_turns WHERE run=? AND closed_at IS NOT NULL",
        "SELECT observed_at FROM hook_active_order WHERE run=?",
        "SELECT observed_at FROM hook_turn_order WHERE run=?",
    ):
        try:
            row = db.execute(sql, (run_id,)).fetchone()
            if row and isinstance(row[0], (int, float)):
                stamps.append(float(row[0]))
        except sqlite3.Error:
            continue
    return max(stamps) if stamps else None


def evaluate_watermark_triggers(
    db, run_id: str, last_active_at: str | None, is_closed_row: bool,
    persisted_settled: tuple[float, int] | None, cluster,
) -> tuple[float | None, bool, bool]:
    closed_ts = query_closed_watermark(db, run_id, last_active_at) if is_closed_row else None
    watermark = closed_ts
    if persisted_settled is not None:
        watermark = max(closed_ts, persisted_settled[0]) if closed_ts is not None else persisted_settled[0]
    if watermark is None:
        return None, False, False
    newer_user = False
    u_ts = cluster.coord_user_input_epoch
    if u_ts is not None and u_ts > watermark:
        if not cluster.settled:
            newer_user = True
        else:
            prev_done_seq = persisted_settled[1] if persisted_settled is not None else 0
            newer_user = cluster.last_done_seq <= prev_done_seq and (
                cluster.last_done_epoch is None or int(cluster.last_done_epoch) <= int(watermark)
            )
    newer_assign = (
        cluster.last_assign_epoch is not None
        and cluster.last_assign_epoch > watermark
        and (cluster.last_done_seq <= 0 or cluster.last_assign_seq > cluster.last_done_seq)
        and (persisted_settled is None or persisted_settled[1] <= 0 or cluster.last_assign_seq > persisted_settled[1])
    )
    return watermark, newer_user, newer_assign
