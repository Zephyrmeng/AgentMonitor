"""Regression tests for Codex Astra 6.3 R3 Swarm settlement locks & turn-remap isolation (V136-R3-01..04)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import time as _time

import pytest

from collector._antigravity_swarm_store import get_swarm_settled
from collector.adapters import antigravity_hook
from collector.antigravity_swarm import invalidate_antigravity_swarm_cache
from collector.outbox import Outbox
from collector.redactor import Redactor, alias
from collector.telemetry_loop import TelemetryLoop
from desktop_runtime._hook_ipc_fallback import deliver_hook_via_ipc, ingest_sandbox_hook_payload
from desktop_runtime._route_config import write_route_config
from hook_ipc_support import _route, board_route, sandbox_route  # noqa: F401
from shared.protocol import Reducer, validate_event


def _db_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f+00:00")


def _v1_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _board_time(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _setup_swarm(ag_dir: Path, coord_cid: str, members: dict, board: list[dict], rows: list[dict], mtime: float) -> Path:
    ag_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(ag_dir / "conversation_summaries.db")
    con.execute(
        "CREATE TABLE IF NOT EXISTS conversation_summaries ("
        "conversation_id TEXT PRIMARY KEY, title TEXT, agent_name TEXT, "
        "parent_conversation_id TEXT, nesting_depth INTEGER, status TEXT, "
        "killed INTEGER, not_fully_idle INTEGER, workspace_uris TEXT, "
        "last_modified_time TEXT, last_user_input_time TEXT)"
    )
    con.execute("DELETE FROM conversation_summaries")
    for r in rows:
        con.execute(
            "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                r["cid"], r.get("title", "Swarm"), r.get("agent_name"), r.get("parent_cid", ""),
                r.get("depth", 0), r.get("status", "CASCADE_RUN_STATUS_IDLE"),
                int(bool(r.get("killed", False))), int(bool(r.get("not_fully_idle", False))),
                json.dumps(r.get("workspace_uris", [])), r.get("last_modified_time"), r.get("last_user_input_time"),
            ),
        )
    con.commit()
    con.close()
    sdir = ag_dir / "brain" / coord_cid / ".system_generated" / "swarm"
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "swarm.json").write_text(json.dumps({"version": 1, "swarm_id": coord_cid}), encoding="utf-8")
    (sdir / "members.json").write_text(json.dumps({"title": "R3 Swarm", "members": members}), encoding="utf-8")
    (sdir / "board.jsonl").write_text("".join(json.dumps(b, ensure_ascii=False) + "\n" for b in board), encoding="utf-8")
    for p in (sdir / "swarm.json", sdir / "members.json", sdir / "board.jsonl"):
        os.utime(p, (mtime, mtime))
    invalidate_antigravity_swarm_cache()
    return sdir


def _wire_loopback_ipc(monkeypatch, core) -> list[dict]:
    """Route `deliver_hook_via_ipc` directly into `ingest_sandbox_hook_payload` without opening OS sockets."""
    st = core.controller.state
    st.core_pid = os.getpid()
    write_route_config(
        core.controller.state_path.parent,
        ipc_port=49152,
        ipc_bearer="tok-r3",
        state_path=core.controller.state_path,
        version="1.3.8",
        launch_id=st.launch_id,
        pid=os.getpid(),
    )
    captured: list[dict] = []

    def _fake_http(port, method, path, bearer, payload_bytes, timeout=0.8):
        assert (port, method, path, bearer) == (49152, "POST", "/ipc/v1/hooks/ingest", "tok-r3")
        doc = json.loads(payload_bytes.decode("utf-8"))
        captured.append(doc)
        ingest_sandbox_hook_payload(core, doc)
        return 200, b'{"accepted":1,"monitoring":true}'

    monkeypatch.setattr("desktop_runtime._hook_ipc_fallback.loopback_http_request", _fake_http)
    return captured


def test_r3_01_empty_outbox_settled_lock_survives_32kib_monitor_eviction_until_genuine_followup(tmp_path):
    """V136-R3-01: Empty Outbox scanning a settled Swarm must not emit turn.started after >32 KiB monitor eviction."""
    ag_dir = tmp_path / "ag"
    t0 = 1_768_000_000.0
    now = [t0]
    coord_cid, w_cid = "coord-r3-01", "worker-r3-01"
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "wake_mode": "mentions", "killed": False},
        "analyst": {"conversation_id": w_cid, "role": "worker", "wake_mode": "mentions", "killed": False},
    }
    board = [
        {"seq": 1, "agent": "coordinator", "text": "@analyst audit", "time": _board_time(t0 - 30)},
        {"seq": 2, "agent": "coordinator", "text": "[done] historical swarm complete", "time": _board_time(t0 - 10)},
    ]
    sdir = _setup_swarm(
        ag_dir, coord_cid, members, board,
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
          "last_modified_time": _db_utc(t0 - 10), "last_user_input_time": _db_utc(t0 - 40)}],
        mtime=t0 - 10,
    )
    run_id = alias("run", "antigravity", coord_cid)
    loop = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, clock=lambda: now[0])

    with Outbox(":memory:", clock=lambda: _v1_utc(now[0])) as q:
        # 1) First scan on brand-new empty Outbox records hook_swarm_settled without creating hook_sessions
        assert loop.sweep_stale_codex(q, 10.0) == []
        assert q.db.execute("SELECT 1 FROM hook_sessions WHERE run=?", (run_id,)).fetchone() is None
        assert get_swarm_settled(q.db, run_id) == (pytest.approx(t0 - 10), 2)

        # 2) Auxiliary monitor floods >36 KiB pushing seq=2 `[done]` out of 32 KiB tail -> MUST STILL NOT start!
        now[0] = t0 + 15.0
        spam = [
            {"seq": idx, "agent": "monitor", "text": "hb-" + ("m" * 900), "time": _board_time(now[0])}
            for idx in range(3, 48)
        ]
        (sdir / "board.jsonl").write_text("".join(json.dumps(b) + "\n" for b in (board + spam)), encoding="utf-8")
        assert (sdir / "board.jsonl").stat().st_size > 38_000
        os.utime(sdir / "members.json", (now[0], now[0]))
        invalidate_antigravity_swarm_cache()
        assert loop.sweep_stale_codex(q, 25.0) == []
        assert q.db.execute("SELECT 1 FROM hook_sessions WHERE run=?", (run_id,)).fetchone() is None

        # 3) Genuine new user follow-up strictly after settled_at clears lock and discovers active Swarm
        now[0] = t0 + 30.0
        _setup_swarm(
            ag_dir, coord_cid, members, board + spam,
            [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True,
              "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0])}],
            mtime=now[0],
        )
        discovered = loop.sweep_stale_codex(q, 40.0)
        assert len(discovered) == 1 and discovered[0]["event_type"] == "turn.started"
        assert get_swarm_settled(q.db, run_id) is None


def test_r3_02_sandbox_ipc_delivers_swarm_settled_atomically_and_rejects_unaccepted_or_malformed(
    board_route, tmp_path, monkeypatch,
):
    """V136-R3-02: Sandbox IPC `deliver_hook_via_ipc` persists `hook_swarm_settled` on accepted Stop only."""
    core, host = board_route
    ag_dir = tmp_path / "ag"
    monkeypatch.setenv("AGENT_MONITOR_ANTIGRAVITY_DIR", str(ag_dir))
    captured = _wire_loopback_ipc(monkeypatch, core)
    st = core.controller.state
    t0 = 1_768_100_000.0
    now = [t0]
    host._now = lambda: _v1_utc(now[0])
    coord_cid, w_cid = "coord-r3-ipc", "worker-r3-ipc"
    run_id = alias("run", "antigravity", coord_cid)
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "wake_mode": "mentions", "killed": False},
        "coder": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }
    board = [{"seq": 1, "agent": "coordinator", "text": "@coder build", "time": _board_time(t0)}]
    _setup_swarm(
        ag_dir, coord_cid, members, board,
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True,
          "last_modified_time": _db_utc(t0), "last_user_input_time": _db_utc(t0 - 2)}],
        mtime=t0,
    )
    assert deliver_hook_via_ipc(
        {"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "t-ipc-1"},
        "antigravity", core.controller.state_path, observed_state=st,
    )

    # Settle Swarm with `[done]` and deliver Stop strictly over sandbox loopback IPC
    now[0] = t0 + 5.0
    settled_board = board + [{"seq": 2, "agent": "coordinator", "text": "[done] shipped", "time": _board_time(now[0])}]
    sdir = _setup_swarm(
        ag_dir, coord_cid, members, settled_board,
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
          "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(t0 - 2)}],
        mtime=now[0],
    )
    assert deliver_hook_via_ipc(
        {"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "t-ipc-1", "terminationReason": "NO_TOOL_CALL"},
        "antigravity", core.controller.state_path, observed_state=st,
    )
    assert "hook_swarm_settled" in captured[-1]
    for ev in captured[-1]["events"]:
        validate_event(ev)
        assert "hook_swarm_settled" not in ev and "hook_swarm_settled" not in ev["payload"]
    persisted = get_swarm_settled(host.db, run_id)
    assert persisted is not None and persisted[1] == 2

    # >32 KiB auxiliary flood must NOT reopen coordinator on authoritative host Outbox
    now[0] = t0 + 20.0
    spam = [{"seq": i, "agent": "monitor", "text": "z" * 900, "time": _board_time(now[0])} for i in range(3, 48)]
    (sdir / "board.jsonl").write_text("".join(json.dumps(b) + "\n" for b in (settled_board + spam)), encoding="utf-8")
    os.utime(sdir / "members.json", (now[0], now[0]))
    invalidate_antigravity_swarm_cache()
    loop = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, clock=lambda: now[0])
    assert loop.sweep_stale_codex(host, 30.0) == []

    # Guard: Unrelated / unaccepted runs or conflicted terminals MUST NOT write `hook_swarm_settled`
    other_run = alias("run", "antigravity", "coord-unaccepted")
    ingest_sandbox_hook_payload(core, {
        **_route(core), "events": [], "hook_sessions": [],
        "hook_swarm_settled": {other_run: {"settled_at": now[0] + 10.0, "done_seq": 99}},
    })
    assert get_swarm_settled(host.db, other_run) is None

    fail_cid = "coord-conflict-term"
    fail_run = alias("run", "antigravity", fail_cid)
    ident_f = Redactor().independent("antigravity", fail_cid, None)
    ev_f_start = host.observe_hook(ident_f, "turn.started", raw_session_id=fail_cid)
    ftid = ev_f_start["payload"]["turn_id"]
    host.observe_hook(ident_f, "turn.failed", turn=ftid, failure_reason="api_error", raw_session_id=fail_cid)
    with Outbox(":memory:", clock=lambda: _v1_utc(now[0] + 5.0)) as sb:
        sb.observe_hook(ident_f, "turn.started", turn=ftid, raw_session_id=fail_cid)
        conflicting_end = sb.observe_hook(ident_f, "turn.ended", turn=ftid, raw_session_id=fail_cid)
    ingest_sandbox_hook_payload(core, {
        **_route(core), "events": [conflicting_end], "hook_sessions": [],
        "hook_swarm_settled": {fail_run: {"settled_at": now[0] + 5.0, "done_seq": 77}},
    })
    assert get_swarm_settled(host.db, fail_run) is None

    for bad in (None, {other_run: {"settled_at": -1.0, "done_seq": 1}}, {other_run: {"settled_at": 1.0, "done_seq": -2}},
                {other_run: {"settled_at": 1.0, "done_seq": 1, "extra": 1}}):
        with pytest.raises(ValueError):
            ingest_sandbox_hook_payload(core, {**_route(core), "events": [], "hook_swarm_settled": bad})


@pytest.mark.parametrize("mode", ["direct", "ipc"])
def test_r3_03_late_retired_turn_events_preserve_active_reopened_turn_mapping_direct_and_ipc(
    mode, board_route, tmp_path, monkeypatch,
):
    """V136-R3-03: Late PostToolUse/Stop from retired task A must NOT delete active task B's reopened turn mapping."""
    ag_dir = tmp_path / f"ag-{mode}"
    # Use near-real wall-clock base so `deliver_hook_via_ipc` subprocess Outbox (`now_utc`) orders monotonically
    t0 = float(int(_time.time()) - 100)
    redactor = Redactor()
    now = [t0]
    coord_cid, w_cid = f"coord-r3-03-{mode}", f"w-r3-03-{mode}"
    run_id = alias("run", "antigravity", coord_cid)
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "killed": False},
        "w": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }
    if mode == "direct":
        q = Outbox(":memory:", clock=lambda: _v1_utc(now[0]))
        send = lambda rec: antigravity_hook.observe(rec, redactor, q, antigravity_dir=ag_dir)
    else:
        core, q = board_route
        q._now = lambda: _v1_utc(now[0])
        monkeypatch.setenv("AGENT_MONITOR_ANTIGRAVITY_DIR", str(ag_dir))
        monkeypatch.setattr("collector.outbox.now_utc", lambda: _v1_utc(now[0]))
        _wire_loopback_ipc(monkeypatch, core)
        send = lambda rec: deliver_hook_via_ipc(
            rec, "antigravity", core.controller.state_path, observed_state=core.controller.state,
        )

    # Task A runs and retires cleanly
    _setup_swarm(
        ag_dir, coord_cid, members,
        [{"seq": 1, "agent": "coordinator", "text": "[done] A done", "time": _board_time(now[0])}],
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
          "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0] - 5)}],
        mtime=now[0],
    )
    send({"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-A"})
    now[0] += 1.0
    send({"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-A", "terminationReason": "NO_TOOL_CALL"})

    # Task B starts, suffers premature turn.ended, and self-heals to active_B
    now[0] += 10.0
    _setup_swarm(
        ag_dir, coord_cid, members,
        [{"seq": 1, "agent": "coordinator", "text": "[done] A done", "time": _board_time(t0)},
         {"seq": 2, "agent": "coordinator", "text": "@w start B", "time": _board_time(now[0])}],
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True,
          "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0])},
         {"cid": w_cid, "parent_cid": coord_cid, "depth": 1, "status": "CASCADE_RUN_STATUS_RUNNING",
          "not_fully_idle": True, "last_modified_time": _db_utc(now[0])}],
        mtime=now[0],
    )
    send({"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-B"})
    now[0] += 1.0
    q.observe_hook(redactor.independent("antigravity", coord_cid, None), "turn.ended",
                   turn=alias("turn", coord_cid, "turn-B"), raw_session_id=coord_cid)
    now[0] += 5.0
    loop = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, clock=lambda: now[0])
    healed = loop.sweep_stale_codex(q, 15.0)
    assert len(healed) == 1
    active_b = healed[0]["payload"]["turn_id"]

    # Late out-of-order PostToolUse AND ERROR Stop from retired Task A arrive -> MUST NOT delete Task B mapping!
    now[0] += 1.0
    send({"hookEventName": "PostToolUse", "conversationId": coord_cid, "turnId": "turn-A", "toolName": "read_file"})
    send({"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-A",
          "terminationReason": "ERROR", "error": "late A error"})
    if mode == "ipc":
        # Also test worst-case race where subprocess missed preload and submitted raw retired `turn-A` directly to host tx
        with Outbox(":memory:", clock=lambda: _v1_utc(now[0] + 0.1)) as cold_sb:
            raw_late_ev = antigravity_hook.observe(
                {"hookEventName": "PreToolUse", "conversationId": coord_cid, "turnId": "turn-A", "toolName": "read_file"},
                redactor, cold_sb, antigravity_dir=ag_dir,
            )
        ingest_sandbox_hook_payload(core, {**_route(core), "events": [raw_late_ev], "hook_sessions": []})
    mapping_row = q.db.execute("SELECT source_turn, active_turn FROM hook_reopened_turns WHERE run=?", (run_id,)).fetchone()
    assert mapping_row == (alias("turn", coord_cid, "turn-B"), active_b)

    # Real Task B ERROR Stop still remaps cleanly to active_B and fails the run
    now[0] += 1.0
    send({"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-B",
          "terminationReason": "ERROR", "error": "real B failure"})
    all_evs = [json.loads(r[0]) for r in q.db.execute("SELECT body FROM queue ORDER BY position").fetchall()]
    assert all_evs[-1]["event_type"] == "turn.failed" and all_evs[-1]["payload"]["turn_id"] == active_b
    reducer = Reducer()
    for ev in all_evs:
        validate_event(ev)
        reducer.apply_event(ev)
    assert {r["run_id"]: r for r in reducer.build_snapshot(_v1_utc(now[0]))["runs"]}[run_id]["work_state"] == "failed"

    # Brand-new Task C clears stale Task B mapping
    now[0] += 10.0
    send({"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-C"})
    assert q.db.execute("SELECT 1 FROM hook_reopened_turns WHERE run=?", (run_id,)).fetchone() is None
    if mode == "direct":
        q.db.close()


def test_r3_04_killed_workers_followup_and_subsecond_rapid_followup_vs_same_second_settle(tmp_path):
    """V136-R3-04: Killed-worker follow-up, 0.35s/1.0s rapid follow-up reopen, and same-second settle stability."""
    ag_dir = tmp_path / "ag"
    redactor = Redactor()

    # Part A: All prior business workers killed, then user sends a new follow-up before new workers are spawned
    t_kill = 1_768_300_000.0
    now_a = [t_kill]
    cid_a = "coord-r3-kill"
    killed_members = {
        "coordinator": {"conversation_id": cid_a, "role": "coordinator", "killed": False},
        "old-worker": {"conversation_id": "w-dead", "role": "worker", "killed": True},
    }
    _setup_swarm(
        ag_dir, cid_a, killed_members, [],
        [{"cid": cid_a, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
          "last_modified_time": _db_utc(t_kill), "last_user_input_time": _db_utc(t_kill - 20)},
         {"cid": "w-dead", "parent_cid": cid_a, "depth": 1, "killed": True, "last_modified_time": _db_utc(t_kill)}],
        mtime=t_kill,
    )
    loop_a = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, clock=lambda: now_a[0])
    with Outbox(":memory:", clock=lambda: _v1_utc(now_a[0])) as qa:
        antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": cid_a, "turnId": "tk-1"},
            redactor, qa, antigravity_dir=ag_dir,
        )
        ev_end_a = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": cid_a, "turnId": "tk-1", "terminationReason": "NO_TOOL_CALL"},
            redactor, qa, antigravity_dir=ag_dir,
        )
        assert ev_end_a["event_type"] == "turn.ended"

        # 1.0s later user sends follow-up (even if host updates coordinator last_modified_time simultaneously,
        # and even before coordinator DB status flips or new worker is spawned)
        now_a[0] = t_kill + 1.0
        con = sqlite3.connect(ag_dir / "conversation_summaries.db")
        con.execute(
            "UPDATE conversation_summaries SET last_user_input_time=?, last_modified_time=?, not_fully_idle=1 WHERE conversation_id=?",
            (_db_utc(now_a[0]), _db_utc(now_a[0]), cid_a),
        )
        con.commit()
        con.close()
        invalidate_antigravity_swarm_cache()
        reopened_a = loop_a.sweep_stale_codex(qa, 10.0)
        assert len(reopened_a) == 1 and reopened_a[0]["event_type"] == "turn.started"
        # Interim Stop during new follow-up must keep running (`run.observed`), NOT close due to old killed worker
        ev_mid_a = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": cid_a, "turnId": "tk-2", "terminationReason": "NO_TOOL_CALL"},
            redactor, qa, antigravity_dir=ag_dir,
        )
        assert ev_mid_a["event_type"] == "run.observed"

    # Part B & C: Same-second settle (`T+0.10s` input -> `T+0.25s` [done] Stop) stays settled,
    # while both `T+0.60s` (sub-second) and `T+1.00s` (next-second) rapid follow-ups reopen cleanly!
    for followup_offset, label in ((None, "stay-settled"), (0.60, "subsec"), (1.00, "nextsec")):
        t_sec = 1_768_400_000.0  # Exact integer second
        now_b = [t_sec + 0.10]
        cid_b = f"coord-r3-{label}"
        members_b = {
            "coordinator": {"conversation_id": cid_b, "role": "coordinator", "killed": False},
            "w": {"conversation_id": f"w-{label}", "role": "worker", "wake_mode": "mentions", "killed": False},
        }
        # User input at T+0.10s, `[done]` posted at T+0.25s (board.jsonl truncates time to T+0.00s!)
        _setup_swarm(
            ag_dir, cid_b, members_b,
            [{"seq": 1, "agent": "coordinator", "text": "[done] fast reply", "time": _board_time(t_sec + 0.25)}],
            [{"cid": cid_b, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
              "last_modified_time": _db_utc(t_sec + 0.24), "last_user_input_time": _db_utc(t_sec + 0.10)}],
            mtime=t_sec + 0.24,
        )
        loop_b = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, clock=lambda: now_b[0])
        with Outbox(":memory:", clock=lambda: _v1_utc(now_b[0])) as qb:
            antigravity_hook.observe(
                {"hookEventName": "PreInvocation", "conversationId": cid_b, "turnId": "tf-1"},
                redactor, qb, antigravity_dir=ag_dir,
            )
            now_b[0] = t_sec + 0.25
            ev_stop = antigravity_hook.observe(
                {"hookEventName": "Stop", "conversationId": cid_b, "turnId": "tf-1", "terminationReason": "NO_TOOL_CALL"},
                redactor, qb, antigravity_dir=ag_dir,
            )
            assert ev_stop["event_type"] == "turn.ended"

            if followup_offset is None:
                now_b[0] = t_sec + 5.0
                assert loop_b.sweep_stale_codex(qb, 10.0) == []
            else:
                now_b[0] = t_sec + followup_offset
                con = sqlite3.connect(ag_dir / "conversation_summaries.db")
                con.execute(
                    "UPDATE conversation_summaries SET last_user_input_time=?, last_modified_time=?, not_fully_idle=1 WHERE conversation_id=?",
                    (_db_utc(now_b[0]), _db_utc(now_b[0]), cid_b),
                )
                con.commit()
                con.close()
                invalidate_antigravity_swarm_cache()
                reopened_b = loop_b.sweep_stale_codex(qb, 10.0)
                assert len(reopened_b) == 1 and reopened_b[0]["event_type"] == "turn.started"
