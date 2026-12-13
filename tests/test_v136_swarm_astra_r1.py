"""Regression tests for Codex Astra 6.3 R1 Antigravity native Swarm findings (V136-R1-01..06, 12, 13)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

from collector._antigravity_swarm_signals import MAX_BOARD_TAIL_BYTES
from collector.adapters import antigravity_hook
from collector.antigravity_swarm import invalidate_antigravity_swarm_cache
from collector.outbox import Outbox
from collector.redactor import Redactor, alias
from collector.telemetry_loop import TelemetryLoop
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
    (sdir / "members.json").write_text(json.dumps({"title": "R1 Swarm", "members": members}), encoding="utf-8")
    (sdir / "board.jsonl").write_text("".join(json.dumps(b, ensure_ascii=False) + "\n" for b in board), encoding="utf-8")
    for p in (sdir / "swarm.json", sdir / "members.json", sdir / "board.jsonl"):
        os.utime(p, (mtime, mtime))
    invalidate_antigravity_swarm_cache()
    return sdir


def _drain(outbox: Outbox, reducer: Reducer, now_epoch: float) -> dict:
    while True:
        batch, _ = outbox.peek_batch(64)
        if not batch:
            break
        for ev in batch:
            validate_event(ev)
            reducer.apply_event(ev)
        outbox.acknowledge_many([ev["event_id"] for ev in batch])
    return reducer.build_snapshot(_v1_utc(now_epoch))


def test_r1_01_and_r1_02_default_home_discovery_and_opt_out_silences_open_reconciler(tmp_path, monkeypatch):
    """V136-R1-02 (no explicit antigravity_dir, enable_default_probes=True) & V136-R1-01 (opt-out silences open reconciler)."""
    fake_home = tmp_path / "home"
    ag_dir = fake_home / ".gemini" / "antigravity"
    plugin_hooks = fake_home / ".gemini" / "config" / "plugins" / "agent-monitor" / "hooks.json"
    plugin_hooks.parent.mkdir(parents=True)
    state_dir = tmp_path / "desktop_state"
    state_dir.mkdir(parents=True)
    (state_dir / "runtime-state.json").write_text("{}", encoding="utf-8")
    plugin_hooks.write_text(
        json.dumps({"hooks": {"Stop": [{"command": f"agent-monitor-hook --state {state_dir.resolve() / 'runtime-state.json'}"}]}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.delenv("AGENT_MONITOR_ANTIGRAVITY_DIR", raising=False)
    monkeypatch.delenv("AGENT_MONITOR_GEMINI_CONFIG_DIR", raising=False)

    now = [1_766_000_000.0]
    coord_cid, w_cid = "coord-def-01", "worker-def-01"
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "wake_mode": "mentions", "killed": False},
        "coder": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }
    board = [{"seq": 1, "agent": "coordinator", "text": "@coder go", "time": _board_time(now[0])}]
    _setup_swarm(
        ag_dir, coord_cid, members, board,
        [
            {"cid": coord_cid, "not_fully_idle": True, "last_modified_time": _db_utc(now[0])},
            {"cid": w_cid, "parent_cid": coord_cid, "depth": 1, "status": "CASCADE_RUN_STATUS_RUNNING",
             "not_fully_idle": True, "last_modified_time": _db_utc(now[0])},
        ],
        mtime=now[0],
    )

    # Notice: antigravity_dir is NOT passed (None)! Exercises the exact production default path.
    loop = TelemetryLoop(
        enable_default_probes=True, state_dir=state_dir, liveness_interval=5.0,
        stale_grace_seconds=45.0, clock=lambda: now[0],
    )
    reducer = Reducer()
    with Outbox(":memory:", clock=lambda: _v1_utc(now[0])) as q:
        emitted = loop.sweep_stale_codex(q, 10.0)
        assert len(emitted) == 1 and emitted[0]["event_type"] == "turn.started"
        _drain(q, reducer, now[0])

        # Now user disables Antigravity monitoring mid-session -> opt-out/antigravity.off written.
        # Even if coordinator is later killed in DB, reconciler MUST NOT read/emit anything for opted-out source!
        opt_out = state_dir / "opt-out" / "antigravity.off"
        opt_out.parent.mkdir(parents=True, exist_ok=True)
        opt_out.write_text("off\n", encoding="utf-8")
        members["coordinator"]["killed"] = True
        _setup_swarm(
            ag_dir, coord_cid, members, board,
            [{"cid": coord_cid, "killed": True, "last_modified_time": _db_utc(now[0])}],
            mtime=now[0],
        )
        now[0] += 60.0
        assert loop.sweep_stale_codex(q, 80.0) == []
        assert q.peek() is None

        # Re-enabling Antigravity allows reconciler to emit run.cancelled
        opt_out.unlink()
        resumed = loop.sweep_stale_codex(q, 100.0)
        assert len(resumed) == 1 and resumed[0]["event_type"] == "run.cancelled"


def test_r1_03_and_r1_04_stall_overrides_stuck_flags_for_worker_and_aux_monitor_never_flips_settled(tmp_path):
    """V136-R1-03 (600s stall beats stuck RUNNING/not_fully_idle for both coordinator & worker) & V136-R1-04 (aux cron immunity)."""
    ag_dir = tmp_path / "ag"
    now = [1_766_100_000.0]
    coord_cid, w_cid, mon_cid = "coord-r3", "worker-r3", "mon-r3"
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "wake_mode": "working", "killed": False},
        "worker-a": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
        "monitor-2": {"conversation_id": mon_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }
    board = [{"seq": 1, "agent": "coordinator", "text": "@worker-a work", "time": _board_time(now[0])}]
    # Both coordinator and worker-a have stuck RUNNING + not_fully_idle=True in DB
    _setup_swarm(
        ag_dir, coord_cid, members, board,
        [
            {"cid": coord_cid, "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True, "last_modified_time": _db_utc(now[0])},
            {"cid": w_cid, "parent_cid": coord_cid, "depth": 1, "status": "CASCADE_RUN_STATUS_RUNNING",
             "not_fully_idle": True, "last_modified_time": _db_utc(now[0])},
            {"cid": mon_cid, "parent_cid": coord_cid, "depth": 1, "status": "CASCADE_RUN_STATUS_IDLE",
             "not_fully_idle": False, "last_modified_time": _db_utc(now[0])},
        ],
        mtime=now[0],
    )
    redactor = Redactor()
    reducer = Reducer()
    with Outbox(":memory:", clock=lambda: _v1_utc(now[0])) as q:
        antigravity_hook.observe({"hookEventName": "PreInvocation", "conversationId": coord_cid}, redactor, q, antigravity_dir=ag_dir)
        antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": w_cid, "parentConversationId": coord_cid},
            redactor, q, antigravity_dir=ag_dir,
        )
        _drain(q, reducer, now[0])

        # Advance 650s (>= 600s); even if monitor-2 posts on board & updates board.jsonl mtime right now,
        # business activity is stalled >= 600s -> BOTH coordinator and worker-a downgrade to idle!
        stalled_origin = now[0]
        now[0] += 650.0
        board.append({"seq": 2, "agent": "monitor-2", "text": "[stall] ping", "time": _board_time(now[0])})
        sdir = ag_dir / "brain" / coord_cid / ".system_generated" / "swarm"
        (sdir / "board.jsonl").write_text("".join(json.dumps(b) + "\n" for b in board), encoding="utf-8")
        os.utime(sdir / "board.jsonl", (now[0], now[0]))
        invalidate_antigravity_swarm_cache()

        loop = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, stale_grace_seconds=45.0, clock=lambda: now[0])
        evs = loop.sweep_stale_codex(q, 50.0)
        idle_runs = {ev["payload"]["run_id"] for ev in evs if ev["event_type"] == "run.idle"}
        assert idle_runs == {alias("run", "antigravity", coord_cid), alias("run", "antigravity", w_cid)}
        snap = _drain(q, reducer, now[0])
        assert all(r["work_state"] == "idle" for r in snap["runs"])

        # V136-R1-04: Coordinator settles with [done], worker-a has stale wake_mode="working" in members.json
        # while DB says IDLE + not_fully_idle=0; monitor-2 posts fresh board message -> stays turn_ended!
        now[0] += 10.0
        board.append({"seq": 3, "agent": "coordinator", "text": "[done] finished", "time": _board_time(now[0])})
        _setup_swarm(
            ag_dir, coord_cid, members, board,
            [
                {"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
                 "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(stalled_origin)},
                {"cid": w_cid, "parent_cid": coord_cid, "depth": 1, "status": "CASCADE_RUN_STATUS_IDLE",
                 "not_fully_idle": False, "last_modified_time": _db_utc(now[0])},
            ],
            mtime=now[0],
        )
        now[0] += 60.0
        settled_evs = loop.sweep_stale_codex(q, 120.0)
        assert any(ev["event_type"] == "turn.ended" and ev["payload"]["run_id"] == alias("run", "antigravity", coord_cid) for ev in settled_evs)
        _drain(q, reducer, now[0])

        # 3 minutes later monitor-2 posts on board (within 45s ring window!) while worker-a still has wake_mode="working"
        now[0] += 180.0
        board.append({"seq": 4, "agent": "monitor-2", "text": "heartbeat", "time": _board_time(now[0])})
        (sdir / "board.jsonl").write_text("".join(json.dumps(b) + "\n" for b in board), encoding="utf-8")
        os.utime(sdir / "board.jsonl", (now[0], now[0]))
        invalidate_antigravity_swarm_cache()
        assert loop.sweep_stale_codex(q, 320.0) == []


def test_r1_05_and_r1_06_respect_cancelled_failed_preserve_idle_turn_and_remap_reopened_turn(tmp_path):
    """V136-R1-05 (do not reopen cancelled/failed without newer trigger) & V136-R1-06 (same turn on idle; remap old turnId)."""
    ag_dir = tmp_path / "ag"
    now = [1_766_200_000.0]
    coord_cid, w_cid = "coord-r56", "worker-r56"
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "wake_mode": "mentions", "killed": False},
        "coder": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }
    board = [{"seq": 1, "agent": "coordinator", "text": "@coder step 1", "time": _board_time(now[0])}]
    _setup_swarm(
        ag_dir, coord_cid, members, board,
        [
            {"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": True,
             "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0] - 5)},
            {"cid": w_cid, "parent_cid": coord_cid, "depth": 1, "status": "CASCADE_RUN_STATUS_RUNNING",
             "not_fully_idle": True, "last_modified_time": _db_utc(now[0])},
        ],
        mtime=now[0],
    )
    redactor = Redactor()
    reducer = Reducer()
    loop = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, stale_grace_seconds=45.0, clock=lambda: now[0])

    with Outbox(":memory:", clock=lambda: _v1_utc(now[0])) as q:
        # 1) Unclosed idle coordinator resumes on the EXACT same turn_id (R1-06 part 1)
        ev_t1 = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-idle-1"},
            redactor, q, antigravity_dir=ag_dir,
        )
        orig_tid = ev_t1["payload"]["turn_id"]
        now[0] += 1.0
        antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-idle-1",
             "terminationReason": "TERMINAL_CUSTOM_HOOK"},
            redactor, q, antigravity_dir=ag_dir,
        )
        # Note: coordinator Stop in active Swarm already emits run.observed, so force an idle envelope to test unclosed idle recovery
        now[0] += 1.0
        q.observe_hook(redactor.independent("antigravity", coord_cid, None), "run.idle", turn=orig_tid, raw_session_id=coord_cid)
        now[0] += 5.0
        resumed_idle = loop.sweep_stale_codex(q, 10.0)
        assert len(resumed_idle) == 1 and resumed_idle[0]["payload"]["turn_id"] == orig_tid

        # 2) User cancels coordinator (USER_CANCELED -> run.cancelled) -> sweep MUST NOT reopen without newer trigger (R1-05)
        now[0] += 2.0
        antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-idle-1",
             "terminationReason": "USER_CANCELED"},
            redactor, q, antigravity_dir=ag_dir,
        )
        now[0] += 10.0
        assert loop.sweep_stale_codex(q, 25.0) == []
        _drain(q, reducer, now[0])
        assert {r["run_id"]: r for r in reducer.build_snapshot(_v1_utc(now[0]))["runs"]}[
            alias("run", "antigravity", coord_cid)
        ]["work_state"] == "cancelled"

        # 3) Newer user input + new assignment reopens; then test premature turn.ended self-heal + explicit turnId remapping (R1-06 part 2)
        now[0] += 20.0
        ev_explicit = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-A"},
            redactor, q, antigravity_dir=ag_dir,
        )
        closed_tid = ev_explicit["payload"]["turn_id"]
        now[0] += 1.0
        q.observe_hook(redactor.independent("antigravity", coord_cid, None), "turn.ended", turn=closed_tid, raw_session_id=coord_cid)

        now[0] += 5.0
        healed = loop.sweep_stale_codex(q, 40.0)
        assert len(healed) == 1 and healed[0]["event_type"] == "turn.started"
        active_tid = healed[0]["payload"]["turn_id"]
        assert active_tid != closed_tid

        # Subsequent same-invocation hooks still carry turnId="turn-A" -> remapped to active_tid so Reducer applies them!
        now[0] += 1.0
        ev_tool = antigravity_hook.observe(
            {"hookEventName": "PreToolUse", "conversationId": coord_cid, "turnId": "turn-A",
             "toolName": "read_file", "toolInput": {"Path": "README.md"}},
            redactor, q, antigravity_dir=ag_dir,
        )
        assert ev_tool["payload"]["turn_id"] == active_tid

        now[0] += 1.0
        ev_err = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-A",
             "terminationReason": "ERROR", "error": "HTTP 429 rate limited"},
            redactor, q, antigravity_dir=ag_dir,
        )
        assert ev_err["event_type"] == "turn.failed" and ev_err["payload"]["turn_id"] == active_tid
        snap_failed = _drain(q, reducer, now[0])
        coord_view = {r["run_id"]: r for r in snap_failed["runs"]}[alias("run", "antigravity", coord_cid)]
        assert coord_view["work_state"] == "failed" and coord_view["failure_reason"] == "rate_limited"

        # R1-05: Failed state is also NOT reopened without newer trigger
        now[0] += 10.0
        assert loop.sweep_stale_codex(q, 60.0) == []

        # Brand-new explicit turnId="turn-B" clears mapping and opens fresh turn normally
        now[0] += 5.0
        ev_tb = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-B"},
            redactor, q, antigravity_dir=ag_dir,
        )
        assert ev_tb["payload"]["turn_id"] == alias("turn", coord_cid, "turn-B")


def test_r1_12_exact_32kib_boundary_newline_and_r1_13_passive_identity_import(tmp_path):
    """V136-R1-12 (exact 32 KiB boundary at line start keeps leading [done]) & V136-R1-13 (passive_identity alignment)."""
    ag_dir = tmp_path / "ag"
    t0 = 1_766_300_000.0
    coord_cid, w_cid = "coord-r12", "worker-r13"
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "wake_mode": "mentions", "killed": False},
        "helper": {"conversation_id": w_cid, "role": "worker", "wake_mode": "mentions", "killed": False},
    }
    first_line = json.dumps({"seq": 1, "agent": "coordinator", "text": "@helper start", "time": _board_time(t0 - 10)}) + "\n"
    done_line = json.dumps({"seq": 2, "agent": "coordinator", "text": "[done] exact boundary", "time": _board_time(t0)}) + "\n"
    pad_needed = MAX_BOARD_TAIL_BYTES - len(done_line.encode("utf-8"))
    tail_line_prefix = '{"seq": 3, "agent": "helper", "text": "'
    tail_line_suffix = '"}\n'
    filler_len = pad_needed - len(tail_line_prefix.encode("utf-8")) - len(tail_line_suffix.encode("utf-8"))
    tail_line = tail_line_prefix + ("a" * filler_len) + tail_line_suffix
    full_bytes = (first_line + done_line + tail_line).encode("utf-8")
    assert len(full_bytes) - MAX_BOARD_TAIL_BYTES == len(first_line.encode("utf-8"))
    assert full_bytes[len(full_bytes) - MAX_BOARD_TAIL_BYTES - 1:len(full_bytes) - MAX_BOARD_TAIL_BYTES] == b"\n"

    sdir = _setup_swarm(
        ag_dir, coord_cid, members, [],
        [
            {"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(t0)},
            {"cid": w_cid, "parent_cid": coord_cid, "depth": 1, "status": "CASCADE_RUN_STATUS_IDLE",
             "not_fully_idle": False, "last_modified_time": _db_utc(t0)},
        ],
        mtime=t0,
    )
    (sdir / "board.jsonl").write_bytes(full_bytes)
    os.utime(sdir / "board.jsonl", (t0, t0))
    invalidate_antigravity_swarm_cache()

    redactor = Redactor({"workspaces": {"/main": {"project_id": "proj-main", "project_name": "Main"}}})
    reducer = Reducer()
    with Outbox(":memory:", clock=lambda: _v1_utc(t0)) as q:
        # Exact 32 KiB boundary preserves done_line -> coordinator Stop emits turn.ended!
        ev_stop = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": coord_cid, "terminationReason": "NO_TOOL_CALL"},
            redactor, q, antigravity_dir=ag_dir,
        )
        assert ev_stop["event_type"] == "turn.ended"

        # R1-13: Pre-seeded passive_run_identity is respected by first hook via queue.import_identity
        w_run = alias("run", "antigravity", w_cid)
        w_sid = alias("session", w_cid)
        passive_ev = {
            "protocol_version": 1, "event_id": "passive-seed-1", "producer_id": "passive-p",
            "producer_epoch": "ep1", "seq": 1, "observed_at": _v1_utc(t0), "event_type": "run.started",
            "payload": {
                "source": "antigravity", "project_id": "proj-passive", "worktree_id": "wt-passive",
                "task_id": None, "task_id_confirmed": False, "run_id": w_run, "parent_run_id": None,
                "session_id": w_sid, "turn_id": "t-passive", "request_id": None,
                "capabilities": {"approval_wait": "unknown", "parent_relation": "unknown"},
            },
        }
        assert q.enqueue_passive(passive_ev) is True
        ev_hook = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": w_cid, "parentConversationId": coord_cid, "cwd": "/main"},
            redactor, q, antigravity_dir=ag_dir,
        )
        assert ev_hook["payload"]["project_id"] == "proj-passive"
        assert ev_hook["payload"]["worktree_id"] == "wt-passive"
        assert ev_hook["payload"]["parent_run_id"] is None
        _drain(q, reducer, t0 + 1)
