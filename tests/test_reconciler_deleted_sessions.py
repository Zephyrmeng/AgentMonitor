"""Regression tests for reconciling deleted Antigravity conversations and archived/error WorkBuddy sessions."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector._antigravity_swarm_signals import antigravity_local_artifacts_exist
from collector.adapters import antigravity_hook, workbuddy_hook
from collector.antigravity_swarm import invalidate_antigravity_swarm_cache
from collector.outbox import Outbox
from collector.reconciler import find_reconcilable_sessions
from collector.redactor import Redactor
from collector.telemetry_loop import TelemetryLoop
from shared.protocol import Reducer, validate_event


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _create_ag_db(base: Path, rows: list[tuple]) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    db_path = base / "conversation_summaries.db"
    con = sqlite3.connect(db_path)
    con.execute(
        "CREATE TABLE IF NOT EXISTS conversation_summaries ("
        "conversation_id TEXT PRIMARY KEY, title TEXT, agent_name TEXT, "
        "parent_conversation_id TEXT, nesting_depth INTEGER, status TEXT, "
        "not_fully_idle INTEGER, killed INTEGER)"
    )
    con.execute("DELETE FROM conversation_summaries")
    con.executemany("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()
    invalidate_antigravity_swarm_cache()
    return db_path


def _create_wb_db(base: Path, rows: list[tuple[str, str | None, str]]) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    db_path = base / "workbuddy.db"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, deleted_at TEXT, status TEXT)")
    con.execute("DELETE FROM sessions")
    con.executemany("INSERT INTO sessions VALUES (?, ?, ?)", rows)
    con.commit()
    con.close()
    return db_path


def test_deleted_antigravity_conversation_reconciles_to_cancelled_end_to_end(tmp_path):
    """Deleting an active Antigravity conversation without a Stop hook must settle from running to cancelled."""
    ag_dir = tmp_path / "ag"
    t0 = 1_797_254_560.0
    _create_ag_db(ag_dir, [
        ("other-live-conv", "正常对话", "", "", 0, "CASCADE_RUN_STATUS_RUNNING", 1, 0),
    ])

    redactor = Redactor()
    reducer = Reducer()
    with Outbox(":memory:", clock=lambda: _iso(t0)) as q:
        ev_start = antigravity_hook.observe(
            {"hookEventName": "SessionStart", "conversationId": "deleted-conv-1"}, redactor, q,
        )
        ev_turn = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "deleted-conv-1", "turnId": "t1"}, redactor, q,
        )
        run_id = ev_start["payload"]["run_id"]
        for ev in (ev_start, ev_turn):
            validate_event(ev)
            reducer.apply_event(ev)
        batch, _ = q.peek_batch(16)
        q.acknowledge_many([e["event_id"] for e in batch])

        assert find_reconcilable_sessions(
            q.open_hook_sessions(), now=t0 + 30.0, grace_seconds=45.0, antigravity_dir=ag_dir,
        ) == []

        now_after = t0 + 120.0
        loop = TelemetryLoop(
            antigravity_dir=ag_dir, liveness_interval=5.0, stale_grace_seconds=45.0, clock=lambda: now_after,
        )
        emitted = loop.sweep_stale_codex(q, now_monotonic=100.0)
        assert len(emitted) == 1
        assert emitted[0]["event_type"] == "run.cancelled"
        assert emitted[0]["payload"]["run_id"] == run_id
        validate_event(emitted[0])
        reducer.apply_event(emitted[0])

        snap = reducer.build_snapshot(_iso(now_after))
        target = next(r for r in snap["runs"] if r["run_id"] == run_id)
        assert target["work_state"] == "cancelled"
        assert snap["summary"]["running_count"] == 0
        assert q.open_hook_sessions(sources=("antigravity",)) == {}


def test_deleted_antigravity_empty_authoritative_db_still_reconciles(tmp_path):
    """When the last conversation is deleted, an empty but readable conversation_summaries table is still authoritative."""
    ag_dir = tmp_path / "ag"
    _create_ag_db(ag_dir, [])
    open_sessions = {
        "r-last-deleted": {
            "source": "antigravity",
            "raw_session_id": "last-conv-deleted",
            "work_state": "running",
            "last_seen_at": 100.0,
        },
    }
    assert find_reconcilable_sessions(
        open_sessions, now=200.0, grace_seconds=45.0, antigravity_dir=ag_dir,
    ) == [("r-last-deleted", "run.cancelled")]


def test_antigravity_missing_from_db_failsafe_artifacts_db_locks_symlinks_junctions_and_swarm(tmp_path, monkeypatch):
    """Never false-cancel when local artifacts, DB locks/errors, symlinks/junctions, or Swarm membership apply."""
    ag_dir = tmp_path / "ag"
    _create_ag_db(ag_dir, [
        ("other-conv", "其他", "", "", 0, "CASCADE_RUN_STATUS_IDLE", 0, 0),
    ])

    (ag_dir / "conversations").mkdir(parents=True)
    (ag_dir / "conversations" / "has-db-file.db").write_bytes(b"")
    (ag_dir / "conversations" / "has-pb-file.pb").write_bytes(b"")
    (ag_dir / "brain" / "has-brain-dir").mkdir(parents=True)
    (ag_dir / "annotations").mkdir(parents=True)
    (ag_dir / "annotations" / "has-ann-file.pbtxt").write_text('title:"still here"', encoding="utf-8")

    # Swarm worker in members.json before summary DB row lands must keep_running, not false-cancel.
    swarm_dir = ag_dir / "brain" / "coord-live" / ".system_generated" / "swarm"
    swarm_dir.mkdir(parents=True)
    (swarm_dir / "swarm.json").write_text(json.dumps({"swarm_id": "coord-live"}), encoding="utf-8")
    (swarm_dir / "members.json").write_text(json.dumps({
        "title": "Live Swarm",
        "members": {
            "coordinator": {"conversation_id": "coord-live", "role": "coordinator", "wake_mode": "mentions"},
            "coder": {"conversation_id": "swarm-worker-new", "role": "worker", "wake_mode": "working"},
        },
    }), encoding="utf-8")
    (swarm_dir / "board.jsonl").write_text("", encoding="utf-8")
    os.utime(swarm_dir / "members.json", (195.0, 195.0))
    invalidate_antigravity_swarm_cache()

    open_sessions = {
        "r-db": {"source": "antigravity", "raw_session_id": "has-db-file", "work_state": "running", "last_seen_at": 100.0},
        "r-pb": {"source": "antigravity", "raw_session_id": "has-pb-file", "work_state": "running", "last_seen_at": 100.0},
        "r-brain": {"source": "antigravity", "raw_session_id": "has-brain-dir", "work_state": "running", "last_seen_at": 100.0},
        "r-ann": {"source": "antigravity", "raw_session_id": "has-ann-file", "work_state": "running", "last_seen_at": 100.0},
        "r-no-raw": {"source": "antigravity", "session_id": "session-legacy-only", "work_state": "running", "last_seen_at": 100.0},
        "r-swarm-w": {"source": "antigravity", "raw_session_id": "swarm-worker-new", "work_state": "running", "last_seen_at": 100.0},
        "r-gone": {"source": "antigravity", "raw_session_id": "truly-deleted", "work_state": "running", "last_seen_at": 100.0},
    }
    actions = dict(find_reconcilable_sessions(
        open_sessions, now=200.0, grace_seconds=45.0, antigravity_dir=ag_dir,
    ))
    assert actions == {"r-gone": "run.cancelled"}

    # Empty bases or all absent bases -> fail-safe True (cannot prove absence).
    assert antigravity_local_artifacts_exist("truly-deleted", []) is True
    assert antigravity_local_artifacts_exist("truly-deleted", [tmp_path / "missing-a"]) is True
    assert find_reconcilable_sessions(
        {"r-gone": open_sessions["r-gone"]}, now=200.0, grace_seconds=45.0, antigravity_dir="",
    ) == []

    # Absent DB, 0-byte file, missing table, corrupt file, and EXCLUSIVE write lock -> never cancel.
    for case_name in ("no-db", "zero-byte", "missing-table", "corrupt"):
        d = tmp_path / case_name
        d.mkdir()
        if case_name == "zero-byte":
            (d / "conversation_summaries.db").write_bytes(b"")
        elif case_name == "missing-table":
            con = sqlite3.connect(d / "conversation_summaries.db")
            con.execute("CREATE TABLE unrelated (id TEXT)")
            con.commit()
            con.close()
        elif case_name == "corrupt":
            (d / "conversation_summaries.db").write_text("not a sqlite file", encoding="utf-8")
        assert find_reconcilable_sessions(
            {"r-gone": open_sessions["r-gone"]}, now=200.0, grace_seconds=45.0, antigravity_dir=d,
        ) == [], case_name

    locked_dir = tmp_path / "locked"
    locked_db = _create_ag_db(locked_dir, [("other", "x", "", "", 0, "CASCADE_RUN_STATUS_IDLE", 0, 0)])
    locker = sqlite3.connect(locked_db, isolation_level=None)
    try:
        locker.execute("BEGIN EXCLUSIVE")
        assert find_reconcilable_sessions(
            {"r-gone": open_sessions["r-gone"]}, now=200.0, grace_seconds=45.0, antigravity_dir=locked_dir,
        ) == []
    finally:
        locker.execute("ROLLBACK")
        locker.close()

    # Symlinked base, DB, or conversations subdir must fail-safe (never cancel).
    sym_base = tmp_path / "sym-base"
    sym_base.symlink_to(ag_dir)
    assert find_reconcilable_sessions(
        {"r-gone": open_sessions["r-gone"]}, now=200.0, grace_seconds=45.0, antigravity_dir=sym_base,
    ) == []

    sym_db_dir = tmp_path / "sym-db"
    sym_db_dir.mkdir()
    (sym_db_dir / "conversation_summaries.db").symlink_to(ag_dir / "conversation_summaries.db")
    assert find_reconcilable_sessions(
        {"r-gone": open_sessions["r-gone"]}, now=200.0, grace_seconds=45.0, antigravity_dir=sym_db_dir,
    ) == []

    sym_conv_dir = tmp_path / "sym-conv"
    _create_ag_db(sym_conv_dir, [])
    (sym_conv_dir / "conversations").symlink_to(ag_dir / "conversations")
    assert find_reconcilable_sessions(
        {"r-gone": open_sessions["r-gone"]}, now=200.0, grace_seconds=45.0, antigravity_dir=sym_conv_dir,
    ) == []

    # Simulated Windows NTFS Junction on secondary dir or conversations subdir must fail-safe.
    fake_home = tmp_path / "home"
    primary = fake_home / ".gemini" / "antigravity"
    secondary = fake_home / ".gemini" / "antigravity-cli"
    _create_ag_db(primary, [("explicit-killed", "", "", "", 0, "CASCADE_RUN_STATUS_IDLE", 0, 1)])
    secondary.mkdir(parents=True)
    monkeypatch.delenv("AGENT_MONITOR_ANTIGRAVITY_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    real_isjunction = getattr(os.path, "isjunction", lambda _p: False)
    monkeypatch.setattr(os.path, "isjunction", lambda p: Path(p) == secondary or real_isjunction(p), raising=False)
    multi_open = {
        "r-killed": {"source": "antigravity", "raw_session_id": "explicit-killed", "work_state": "running", "last_seen_at": 100.0},
        "r-maybe-cli": {"source": "antigravity", "raw_session_id": "cli-only-session", "work_state": "running", "last_seen_at": 100.0},
    }
    assert dict(find_reconcilable_sessions(multi_open, now=200.0, grace_seconds=45.0)) == {
        "r-killed": "run.cancelled",
    }


def test_workbuddy_archived_error_and_waiting_states_reconcile_safely(tmp_path):
    """WorkBuddy archived/error statuses settle running & waiting sessions without masking process-exit fallback."""
    wb_dir = tmp_path / "wb"
    _create_wb_db(wb_dir, [
        ("wb-active", None, "active"),
        ("wb-archived-run", None, "archived"),
        ("wb-archived-wait", None, "archived"),
        ("wb-completed-wait", None, "completed"),
        ("wb-error", None, "error"),
    ])

    open_wb = {
        "r-active": {"source": "workbuddy", "raw_session_id": "wb-active", "work_state": "running", "last_seen_at": 100.0},
        "r-archived-run": {"source": "workbuddy", "raw_session_id": "wb-archived-run", "work_state": "running", "last_seen_at": 100.0},
        "r-archived-idle": {"source": "workbuddy", "raw_session_id": "wb-archived-run", "work_state": "idle", "last_seen_at": 100.0},
        "r-archived-wait": {"source": "workbuddy", "raw_session_id": "wb-archived-wait", "work_state": "approval_requested", "last_seen_at": 100.0},
        "r-completed-wait": {"source": "workbuddy", "raw_session_id": "wb-completed-wait", "work_state": "awaiting_reply", "last_seen_at": 100.0},
        "r-error": {"source": "workbuddy", "raw_session_id": "wb-error", "work_state": "running", "last_seen_at": 100.0},
    }
    # While WorkBuddy app is alive: archived/error settle immediately; completed+waiting stays open until app exits.
    live_actions = dict(find_reconcilable_sessions(
        open_wb, now=200.0, grace_seconds=45.0, workbuddy_dir=wb_dir, live_cli_sources={"workbuddy"},
    ))
    assert live_actions == {
        "r-archived-run": "run.idle",
        "r-archived-wait": "run.cancelled",
        "r-error": "run.cancelled",
    }
    # Once WorkBuddy exits: completed+waiting is NOT blocked by 'alive' and settles via process-exit fallback.
    exited_actions = dict(find_reconcilable_sessions(
        open_wb, now=200.0, grace_seconds=45.0, workbuddy_dir=wb_dir, live_cli_sources=set(),
    ))
    assert exited_actions == {
        "r-archived-run": "run.idle",
        "r-archived-wait": "run.cancelled",
        "r-completed-wait": "run.cancelled",
        "r-error": "run.cancelled",
    }

    # End-to-end Outbox + TelemetryLoop + Reducer: archived waiting session settles pending approval cleanly.
    t0 = 1_797_255_000.0
    redactor, reducer = Redactor(), Reducer()
    with Outbox(":memory:", clock=lambda: _iso(t0)) as q:
        ev_wait = workbuddy_hook.observe(
            {"hook_event_name": "PermissionRequest", "session_id": "wb-archived-wait", "tool_name": "Bash"},
            redactor, q,
        )
        validate_event(ev_wait)
        reducer.apply_event(ev_wait)
        batch, _ = q.peek_batch(16)
        q.acknowledge_many([e["event_id"] for e in batch])

        now_after = t0 + 120.0
        loop = TelemetryLoop(
            workbuddy_dir=wb_dir, process_probe=lambda: {"workbuddy"},
            liveness_interval=5.0, stale_grace_seconds=45.0, clock=lambda: now_after,
        )
        emitted = loop.sweep_stale_codex(q, now_monotonic=100.0)
        assert len(emitted) == 1 and emitted[0]["event_type"] == "run.cancelled"
        queued, _ = q.peek_batch(16)
        assert [ev["event_type"] for ev in queued] == ["approval.resolved", "run.cancelled"]
        assert queued[0]["payload"]["request_id"] == ev_wait["payload"]["request_id"]
        for ev in queued:
            validate_event(ev)
            reducer.apply_event(ev)
        snap = reducer.build_snapshot(_iso(now_after))
        assert snap["pending_items"] == []
        assert next(r for r in snap["runs"] if r["run_id"] == ev_wait["payload"]["run_id"])["work_state"] == "cancelled"
