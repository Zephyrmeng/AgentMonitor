"""High-fidelity tests for Antigravity native Swarm detection and paired Hook + Reconciler state machine."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

from collector.adapters import antigravity_hook
from collector.antigravity_swarm import invalidate_antigravity_swarm_cache
from collector.hook_cli import observe_record
from collector.outbox import Outbox
from collector.redactor import Redactor, alias
from collector.telemetry_loop import TelemetryLoop
from shared.protocol import Reducer, validate_event

SECRET_CANARY = "SECRET_SWARM_BOARD_TEXT_sk-9876543210abcdef"


def _db_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f+00:00")


def _v1_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _local_board_time(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _init_ag_db(ag_dir: Path, rows: list[dict]) -> Path:
    ag_dir.mkdir(parents=True, exist_ok=True)
    db_path = ag_dir / "conversation_summaries.db"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE IF NOT EXISTS conversation_summaries ("
                "conversation_id TEXT PRIMARY KEY, title TEXT, agent_name TEXT, "
                "parent_conversation_id TEXT, nesting_depth INTEGER, status TEXT, "
                "killed INTEGER, not_fully_idle INTEGER, workspace_uris TEXT, "
                "last_modified_time TEXT, last_user_input_time TEXT)")
    con.execute("DELETE FROM conversation_summaries")
    for r in rows:
        con.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            r["cid"], r.get("title"), r.get("agent_name"), r.get("parent_cid", ""), r.get("depth", 0),
            r.get("status", "CASCADE_RUN_STATUS_IDLE"), int(bool(r.get("killed", False))),
            int(bool(r.get("not_fully_idle", False))), json.dumps(r.get("workspace_uris", [])),
            r.get("last_modified_time"), r.get("last_user_input_time"),
        ))
    con.commit()
    con.close()
    invalidate_antigravity_swarm_cache()
    return db_path


def _write_swarm_files(
    ag_dir: Path, coord_cid: str, *, title: str, members: dict[str, dict], board: list[dict], mtime: float,
) -> Path:
    swarm_dir = ag_dir / "brain" / coord_cid / ".system_generated" / "swarm"
    swarm_dir.mkdir(parents=True, exist_ok=True)
    (swarm_dir / "swarm.json").write_text(
        json.dumps({"version": 1, "backend": "local", "swarm_id": coord_cid, "created_at": _v1_utc(mtime)}),
        encoding="utf-8",
    )
    (swarm_dir / "members.json").write_text(json.dumps({"title": title, "members": members}), encoding="utf-8")
    (swarm_dir / "plan.json").write_text(json.dumps({"items": []}), encoding="utf-8")
    board_path = swarm_dir / "board.jsonl"
    board_path.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in board), encoding="utf-8")
    for p in (swarm_dir / "swarm.json", swarm_dir / "members.json", board_path):
        os.utime(p, (mtime, mtime))
    invalidate_antigravity_swarm_cache()
    return swarm_dir


def _project_all(outbox: Outbox, reducer: Reducer, now_epoch: float) -> dict:
    while True:
        batch, _ = outbox.peek_batch(64)
        if not batch:
            break
        for ev in batch:
            validate_event(ev)
            assert SECRET_CANARY not in json.dumps(ev, ensure_ascii=False)
            reducer.apply_event(ev)
        outbox.acknowledge_many([ev["event_id"] for ev in batch])
    return reducer.build_snapshot(_v1_utc(now_epoch))


def test_proto3_omitted_fully_idle_ordinary_background_and_normal_turn_end(tmp_path):
    """Proto3 omits `fullyIdle` when false; verify local `not_fully_idle` keeps bg session running without regressing normal turns."""
    ag_dir = tmp_path / "ag"
    ws = str(tmp_path / "workspace")
    t0 = 1_765_500_000.0
    _init_ag_db(ag_dir, [
        {"cid": "ord-bg", "title": "普通后台命令会话", "status": "CASCADE_RUN_STATUS_IDLE",
         "not_fully_idle": True, "workspace_uris": [f"file://{ws}"], "last_modified_time": _db_utc(t0)},
        {"cid": "ord-plain", "title": "普通单轮问答", "status": "CASCADE_RUN_STATUS_IDLE",
         "not_fully_idle": False, "workspace_uris": [f"file://{ws}"], "last_modified_time": _db_utc(t0)},
    ])
    redactor = Redactor({"workspaces": {ws: {"project_id": "proj-ord", "project_name": "OrdinaryRepo"}}})
    reducer = Reducer()
    with Outbox(":memory:", clock=lambda: _v1_utc(t0)) as q:
        antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "ord-bg", "cwd": ws},
            redactor, q, antigravity_dir=ag_dir,
        )
        # Real protojson payload when fully_idle == false omits "fullyIdle" completely.
        ev_bg_stop = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "ord-bg", "cwd": ws, "terminationReason": "NO_TOOL_CALL"},
            redactor, q, antigravity_dir=ag_dir,
        )
        assert ev_bg_stop["event_type"] == "run.observed"
        assert ev_bg_stop["payload"]["activity"] == "executing"
        assert ev_bg_stop["payload"]["activity_detail"] == "等待后台任务完成"

        antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "ord-plain", "cwd": ws},
            redactor, q, antigravity_dir=ag_dir,
        )
        ev_plain_stop = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "ord-plain", "cwd": ws,
             "terminationReason": "NO_TOOL_CALL", "fullyIdle": True},
            redactor, q, antigravity_dir=ag_dir,
        )
        assert ev_plain_stop["event_type"] == "turn.ended"

        snap = _project_all(q, reducer, t0 + 5)
        by_run = {r["run_id"]: r for r in snap["runs"]}
        assert by_run[alias("run", "antigravity", "ord-bg")]["work_state"] == "running"
        assert by_run[alias("run", "antigravity", "ord-plain")]["work_state"] == "turn_ended"


def test_native_swarm_full_lifecycle_worktree_inheritance_handoff_aux_and_reuse(tmp_path, monkeypatch):
    """End-to-end native /swarm lifecycle through real hook_cli.observe_record + TelemetryLoop paired reconciliation."""
    ag_dir = tmp_path / "antigravity"
    monkeypatch.setenv("AGENT_MONITOR_ANTIGRAVITY_DIR", str(ag_dir))
    main_ws, worker_clone_ws = tmp_path / "AgentMonitor-main", tmp_path / "AgentMonitor-branch-worker"
    main_ws.mkdir()
    worker_clone_ws.mkdir()
    mapping_path = tmp_path / "mapping.json"
    mapping_cfg = {"workspaces": {str(main_ws): {"project_id": "proj-agentmonitor", "project_name": "AgentMonitor"}}}
    mapping_path.write_text(json.dumps(mapping_cfg), encoding="utf-8")
    redactor = Redactor(mapping_cfg)

    now = [1_765_600_000.0]
    monkeypatch.setattr("collector.antigravity_swarm.time.time", lambda: now[0])
    coord_cid, w1_cid, w2_cid, mon_cid = "coord-uuid-001", "worker-core-001", "worker-ui-002", "worker-mon-003"
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "wake_mode": "mentions", "killed": False},
        "core-analyst": {"conversation_id": w1_cid, "role": "worker", "wake_mode": "working", "killed": False},
        "client-analyst": {"conversation_id": w2_cid, "role": "worker", "wake_mode": "mentions", "killed": False},
        "monitor": {"conversation_id": mon_cid, "role": "worker", "wake_mode": "mentions", "killed": False},
    }
    board = [
        {"seq": 1, "agent": "coordinator", "text": f"@core-analyst 排查根因 {SECRET_CANARY}", "time": _local_board_time(now[0])},
        {"seq": 2, "agent": "coordinator", "text": f"@client-analyst 核对 UI {SECRET_CANARY}", "time": _local_board_time(now[0])},
    ]
    _init_ag_db(ag_dir, [
        {"cid": coord_cid, "title": "Swarm 根因修复总控", "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": True,
         "workspace_uris": [main_ws.as_uri()], "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0] - 5)},
        # Omit w1_cid from SQLite initially to verify first-hook pre-DB race recovery via members.json + rootConversationId.
        {"cid": w2_cid, "agent_name": "client-analyst", "parent_cid": coord_cid, "depth": 1,
         "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(now[0])},
        {"cid": mon_cid, "agent_name": "monitor", "parent_cid": coord_cid, "depth": 1,
         "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(now[0])},
    ])
    _write_swarm_files(ag_dir, coord_cid, title="AgentMonitor v1.3.6 Swarm", members=members, board=board, mtime=now[0])
    reducer = Reducer()
    with Outbox(str(tmp_path / "outbox.sqlite"), clock=lambda: _v1_utc(now[0])) as q:
        # 1) Coordinator Turn 1 spawns swarm and ends turn with NO_TOOL_CALL and Proto3 omitted fullyIdle
        observe_record(
            {"hookEventName": "PreInvocation", "conversationId": coord_cid, "cwd": str(main_ws),
             "artifactDirectoryPath": str(ag_dir / "brain" / coord_cid)},
            "antigravity", redactor, q,
        )
        observe_record(
            {"hookEventName": "PostToolUse", "conversationId": coord_cid, "cwd": str(main_ws),
             "toolCall": {"name": "swarm", "args": {"action": "add", "name": "core-analyst", "brief": SECRET_CANARY}}},
            "antigravity", redactor, q,
        )
        now[0] += 1.0
        observe_record(
            {"hookEventName": "Stop", "conversationId": coord_cid, "cwd": str(main_ws),
             "artifactDirectoryPath": str(ag_dir / "brain" / coord_cid), "terminationReason": "NO_TOOL_CALL"},
            "antigravity", redactor, q,
        )

        # 2) Worker 1 fires hooks from an isolated clone BEFORE its SQLite row exists, then parks via swarm_wait
        observe_record(
            {"hookEventName": "PreInvocation", "conversationId": w1_cid, "rootConversationId": coord_cid,
             "agentName": "core-analyst", "cwd": str(worker_clone_ws), "artifactDirectoryPath": str(ag_dir / "brain" / w1_cid)},
            "antigravity", redactor, q,
        )
        observe_record(
            {"hookEventName": "PostToolUse", "conversationId": w1_cid, "rootConversationId": coord_cid,
             "agentName": "core-analyst", "cwd": str(worker_clone_ws),
             "toolCall": {"name": "post_message", "args": {"text": f"@coordinator progress {SECRET_CANARY}"}}},
            "antigravity", redactor, q,
        )
        now[0] += 1.0
        observe_record(
            {"hookEventName": "Stop", "conversationId": w1_cid, "rootConversationId": coord_cid,
             "agentName": "core-analyst", "cwd": str(worker_clone_ws),
             "terminationReason": "EXECUTOR_TERMINATION_REASON_TERMINAL_STEP_TYPE"},
            "antigravity", redactor, q,
        )

        snap1 = _project_all(q, reducer, now[0])
        by_run = {r["run_id"]: r for r in snap1["runs"]}
        coord_run_id = alias("run", "antigravity", coord_cid)
        w1_run_id = alias("run", "antigravity", w1_cid)
        assert by_run[coord_run_id]["work_state"] == "running"
        assert by_run[coord_run_id]["activity"] == "delegating"
        assert by_run[coord_run_id]["activity_detail"] == "Swarm 协同 · 1/2 成员运行中"
        assert by_run[w1_run_id]["project_id"] == "proj-agentmonitor"
        assert by_run[w1_run_id]["project_name"] == "AgentMonitor"
        assert by_run[w1_run_id]["parent_run_id"] == coord_run_id
        assert by_run[w1_run_id]["run_title"] == "Swarm · core-analyst"
        assert by_run[w1_run_id]["work_state"] == "idle"

        # 3) Handoff gap: all members briefly IDLE & not_fully_idle=0, no [done] yet, 90s elapsed (< 600s)
        now[0] += 90.0
        members["core-analyst"]["wake_mode"] = "mentions"
        _init_ag_db(ag_dir, [
            {"cid": coord_cid, "title": "Swarm 根因修复总控", "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
             "workspace_uris": [main_ws.as_uri()], "last_modified_time": _db_utc(now[0] - 80), "last_user_input_time": _db_utc(now[0] - 95)},
            {"cid": w1_cid, "agent_name": "core-analyst", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(now[0] - 80)},
            {"cid": w2_cid, "agent_name": "client-analyst", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(now[0] - 80)},
            {"cid": mon_cid, "agent_name": "monitor", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(now[0] - 80)},
        ])
        _write_swarm_files(ag_dir, coord_cid, title="AgentMonitor v1.3.6 Swarm", members=members, board=board, mtime=now[0] - 80)

        loop = TelemetryLoop(
            antigravity_dir=ag_dir, mapping_path=mapping_path, liveness_interval=10.0,
            stale_grace_seconds=45.0, clock=lambda: now[0],
        )
        loop.sweep_stale_codex(q, 100.0)
        snap2 = _project_all(q, reducer, now[0])
        by_run2 = {r["run_id"]: r for r in snap2["runs"]}
        assert by_run2[coord_run_id]["work_state"] == "running"
        assert by_run2[coord_run_id]["activity_detail"] == "Swarm 协同 · 等待成员响应（2 成员）"

        # 4) Top-level [done] posted (even mentioning @core-analyst in summary!) -> settles to turn_ended
        now[0] += 60.0
        board.append({"seq": 3, "agent": "coordinator",
                      "text": f"[done] 已合入 @core-analyst 与 @client-analyst 的修复 {SECRET_CANARY}",
                      "time": _local_board_time(now[0])})
        _write_swarm_files(ag_dir, coord_cid, title="AgentMonitor v1.3.6 Swarm", members=members, board=board, mtime=now[0])
        loop.sweep_stale_codex(q, 200.0)
        snap3 = _project_all(q, reducer, now[0])
        assert {r["run_id"]: r for r in snap3["runs"]}[coord_run_id]["work_state"] == "turn_ended"

        # 5) Auxiliary `monitor` wakes up on its 3-minute cron -> MUST NOT flip settled coordinator back to running
        now[0] += 180.0
        _init_ag_db(ag_dir, [
            {"cid": coord_cid, "title": "Swarm 根因修复总控", "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
             "workspace_uris": [main_ws.as_uri()], "last_modified_time": _db_utc(now[0] - 180), "last_user_input_time": _db_utc(now[0] - 335)},
            {"cid": w1_cid, "agent_name": "core-analyst", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(now[0] - 180)},
            {"cid": w2_cid, "agent_name": "client-analyst", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(now[0] - 180)},
            {"cid": mon_cid, "agent_name": "monitor", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True, "last_modified_time": _db_utc(now[0])},
        ])
        assert loop.sweep_stale_codex(q, 400.0) == []
        snap4 = _project_all(q, reducer, now[0])
        assert {r["run_id"]: r for r in snap4["runs"]}[coord_run_id]["work_state"] == "turn_ended"

        # 6) Multi-round Swarm reuse: user sends follow-up & coordinator posts seq=4 @core-analyst -> re-enters running
        now[0] += 30.0
        board.append({"seq": 4, "agent": "coordinator", "text": f"@core-analyst 启动第二阶段验证 {SECRET_CANARY}",
                      "time": _local_board_time(now[0])})
        _init_ag_db(ag_dir, [
            {"cid": coord_cid, "title": "Swarm 根因修复总控", "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": True,
             "workspace_uris": [main_ws.as_uri()], "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0] - 2)},
            {"cid": w1_cid, "agent_name": "core-analyst", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True, "last_modified_time": _db_utc(now[0])},
            {"cid": w2_cid, "agent_name": "client-analyst", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(now[0] - 200)},
            {"cid": mon_cid, "agent_name": "monitor", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(now[0] - 30)},
        ])
        _write_swarm_files(ag_dir, coord_cid, title="AgentMonitor v1.3.6 Swarm", members=members, board=board, mtime=now[0])
        reopened = loop.sweep_stale_codex(q, 500.0)
        assert len(reopened) == 1 and reopened[0]["event_type"] == "turn.started"
        snap5 = _project_all(q, reducer, now[0])
        by_run5 = {r["run_id"]: r for r in snap5["runs"]}
        assert by_run5[coord_run_id]["work_state"] == "running"
        assert by_run5[coord_run_id]["activity_detail"] == "Swarm 协同 · 1/2 成员运行中"


def test_mid_swarm_discovery_opt_out_large_board_tail_and_stall_or_daemon_offline_downgrade(tmp_path):
    """Verify mid-run passive discovery, idempotency, opt-out sentinel, >32KiB board tail seek, and 600s/offline downgrade."""
    ag_dir, state_dir, ws = tmp_path / "ag", tmp_path / "state", tmp_path / "repo"
    opt_out_file = state_dir / "opt-out" / "antigravity.off"
    opt_out_file.parent.mkdir(parents=True)
    ws.mkdir()
    now = [1_765_700_000.0]
    coord_cid, w_cid = "coord-mid-01", "worker-mid-01"

    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "wake_mode": "mentions", "killed": False},
        "builder": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }
    filler = [
        {"seq": idx, "agent": "builder", "text": f"log-{idx}-" + ("x" * 900) + SECRET_CANARY, "time": _local_board_time(now[0] - 20)}
        for idx in range(1, 55)
    ]
    filler.append({"seq": 55, "agent": "coordinator", "text": f"@builder Final slice {SECRET_CANARY}", "time": _local_board_time(now[0])})
    _init_ag_db(ag_dir, [
        {"cid": coord_cid, "title": "中途接入主控", "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": True,
         "workspace_uris": [ws.as_uri()], "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0] - 30)},
        {"cid": w_cid, "agent_name": "builder", "parent_cid": coord_cid, "depth": 1,
         "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True, "last_modified_time": _db_utc(now[0])},
    ])
    _write_swarm_files(ag_dir, coord_cid, title="中途接入 Swarm", members=members, board=filler, mtime=now[0])
    assert (ag_dir / "brain" / coord_cid / ".system_generated" / "swarm" / "board.jsonl").stat().st_size > 40_000
    reducer = Reducer()
    with Outbox(str(tmp_path / "mid.sqlite"), clock=lambda: _v1_utc(now[0])) as q:
        loop = TelemetryLoop(
            antigravity_dir=ag_dir, state_dir=state_dir, liveness_interval=5.0,
            stale_grace_seconds=45.0, clock=lambda: now[0],
        )
        opt_out_file.write_text("disabled", encoding="utf-8")
        assert loop.sweep_stale_codex(q, 10.0) == []

        opt_out_file.unlink()
        discovered = loop.sweep_stale_codex(q, 20.0)
        assert len(discovered) == 1 and discovered[0]["event_type"] == "turn.started"
        now[0] += 10.0
        assert loop.sweep_stale_codex(q, 30.0) == []

        snap = _project_all(q, reducer, now[0])
        coord_run = alias("run", "antigravity", coord_cid)
        assert {r["run_id"]: r for r in snap["runs"]}[coord_run]["work_state"] == "running"

        # Case A: Daemon hub exists with dead PID -> downgrades unsettled idle Swarm to run.idle
        daemon_dir = ag_dir / "daemon"
        daemon_dir.mkdir()
        (daemon_dir / "hub_59999.json").write_text(json.dumps({"pid": 999_999_991}), encoding="utf-8")
        now[0] += 60.0
        _init_ag_db(ag_dir, [
            {"cid": coord_cid, "title": "中途接入主控", "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
             "workspace_uris": [ws.as_uri()], "last_modified_time": _db_utc(now[0] - 50)},
            {"cid": w_cid, "agent_name": "builder", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(now[0] - 50)},
        ])
        _write_swarm_files(ag_dir, coord_cid, title="中途接入 Swarm", members=members, board=filler, mtime=now[0] - 50)
        downgraded = loop.sweep_stale_codex(q, 100.0)
        assert any(ev["event_type"] == "run.idle" and ev["payload"]["run_id"] == coord_run for ev in downgraded)
        assert {r["run_id"]: r for r in _project_all(q, reducer, now[0])["runs"]}[coord_run]["work_state"] == "idle"

        # Case B: Daemon alive, re-activated, then 650s (>= 600s) complete silence without [done] -> run.idle
        (daemon_dir / "hub_59999.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
        now[0] += 10.0
        _init_ag_db(ag_dir, [
            {"cid": coord_cid, "title": "中途接入主控", "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": True,
             "workspace_uris": [ws.as_uri()], "last_modified_time": _db_utc(now[0])},
            {"cid": w_cid, "agent_name": "builder", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True, "last_modified_time": _db_utc(now[0])},
        ])
        _write_swarm_files(ag_dir, coord_cid, title="中途接入 Swarm", members=members, board=filler, mtime=now[0])
        assert len(loop.sweep_stale_codex(q, 120.0)) == 1
        _project_all(q, reducer, now[0])

        stalled_base = now[0]
        now[0] += 650.0
        members["builder"]["wake_mode"] = "mentions"
        _init_ag_db(ag_dir, [
            {"cid": coord_cid, "title": "中途接入主控", "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
             "workspace_uris": [ws.as_uri()], "last_modified_time": _db_utc(stalled_base)},
            {"cid": w_cid, "agent_name": "builder", "parent_cid": coord_cid, "depth": 1,
             "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(stalled_base)},
        ])
        _write_swarm_files(ag_dir, coord_cid, title="中途接入 Swarm", members=members, board=filler, mtime=stalled_base)
        stalled_events = loop.sweep_stale_codex(q, 800.0)
        assert any(ev["event_type"] == "run.idle" and ev["payload"]["run_id"] == coord_run for ev in stalled_events)
        assert {r["run_id"]: r for r in _project_all(q, reducer, now[0])["runs"]}[coord_run]["work_state"] == "idle"

        # Case C: Killed worker converges to run.cancelled
        antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": w_cid, "parentConversationId": coord_cid,
             "agentName": "builder", "cwd": str(ws)},
            Redactor(), q, antigravity_dir=ag_dir,
        )
        members["builder"]["killed"] = True
        _write_swarm_files(ag_dir, coord_cid, title="中途接入 Swarm", members=members, board=filler, mtime=now[0])
        now[0] += 60.0
        killed_events = loop.sweep_stale_codex(q, 900.0)
        w_run = alias("run", "antigravity", w_cid)
        assert any(ev["event_type"] == "run.cancelled" and ev["payload"]["run_id"] == w_run for ev in killed_events)


def test_premature_close_self_heal_all_workers_killed_settle_worktree_id_and_symlink_defense(tmp_path):
    """Verify self-healing from closed=1, settlement when all business workers are killed, worktree_id retention, and symlink safety."""
    ag_dir = tmp_path / "ag"
    main_ws = tmp_path / "main_repo"
    wt_ws = tmp_path / "wt_worker"
    main_ws.mkdir()
    wt_ws.mkdir()
    t0 = 1_765_800_000.0
    coord_cid, w_cid = "coord-heal-01", "worker-heal-01"

    redactor = Redactor({"workspaces": {
        str(main_ws): {"project_id": "proj-main", "project_name": "AgentMonitor"},
        str(wt_ws): {"project_id": "proj-other-wt", "worktree_id": "wt-feature-3"},
    }})
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "wake_mode": "mentions", "killed": False},
        "coder": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }
    board = [{"seq": 1, "agent": "coordinator", "text": "@coder implement fix", "time": _local_board_time(t0)}]
    _init_ag_db(ag_dir, [
        {"cid": coord_cid, "title": "自愈测试主控", "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
         "workspace_uris": [main_ws.as_uri()], "last_modified_time": _db_utc(t0)},
        {"cid": w_cid, "agent_name": "coder", "parent_cid": coord_cid, "depth": 1,
         "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True, "last_modified_time": _db_utc(t0)},
    ])
    swarm_dir = _write_swarm_files(ag_dir, coord_cid, title="自愈 Swarm", members=members, board=board, mtime=t0)

    now = [t0]
    reducer = Reducer()
    with Outbox(":memory:", clock=lambda: _v1_utc(now[0])) as q:
        # Simulate coordinator having been prematurely closed (turn.ended) before Swarm state was observed
        coord_ident, _ = redactor.independent_with_project_name("antigravity", coord_cid, str(main_ws))
        q.observe_hook(coord_ident, "turn.started", raw_session_id=coord_cid)
        now[0] += 1.0
        q.observe_hook(coord_ident, "turn.ended", raw_session_id=coord_cid)
        assert q.open_hook_sessions(sources=("antigravity",)) == {}

        # TelemetryLoop self-heals closed=1 coordinator back to running
        now[0] += 5.0
        loop = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, stale_grace_seconds=45.0, clock=lambda: now[0])
        healed = loop.sweep_stale_codex(q, 10.0)
        assert len(healed) == 1 and healed[0]["event_type"] == "turn.started"

        # Worker in separate worktree inherits coordinator project_id while keeping its own worktree_id
        ev_w = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": w_cid, "parentConversationId": coord_cid,
             "agentName": "coder", "cwd": str(wt_ws)},
            redactor, q, antigravity_dir=ag_dir,
        )
        assert ev_w["payload"]["project_id"] == "proj-main"
        assert ev_w["payload"]["project_name"] == "AgentMonitor"
        assert ev_w["payload"]["worktree_id"] == "wt-feature-3"
        assert ev_w["payload"]["run_title"] == "Swarm · coder"

        # Coordinator kills all business workers without posting [done], then stops -> settles to turn.ended
        now[0] += 10.0
        members["coder"]["killed"] = True
        _init_ag_db(ag_dir, [
            {"cid": coord_cid, "title": "自愈测试主控", "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
             "workspace_uris": [main_ws.as_uri()], "last_modified_time": _db_utc(now[0])},
            {"cid": w_cid, "agent_name": "coder", "parent_cid": coord_cid, "depth": 1, "killed": True,
             "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False, "last_modified_time": _db_utc(now[0])},
        ])
        _write_swarm_files(ag_dir, coord_cid, title="自愈 Swarm", members=members, board=board, mtime=now[0])
        ev_settled = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": coord_cid, "cwd": str(main_ws), "terminationReason": "NO_TOOL_CALL"},
            redactor, q, antigravity_dir=ag_dir,
        )
        assert ev_settled["event_type"] == "turn.ended"
        snap = _project_all(q, reducer, now[0])
        assert {r["run_id"]: r for r in snap["runs"]}[alias("run", "antigravity", coord_cid)]["work_state"] == "turn_ended"

    # Symlinked board.jsonl or members.json is safely ignored via O_NOFOLLOW / _safe_child
    secret_target = tmp_path / "outside_secret.jsonl"
    secret_target.write_text(json.dumps({"seq": 99, "agent": "coordinator", "text": f"@coder {SECRET_CANARY}"}) + "\n", encoding="utf-8")
    (swarm_dir / "board.jsonl").unlink()
    (swarm_dir / "board.jsonl").symlink_to(secret_target)
    invalidate_antigravity_swarm_cache()
    with Outbox(":memory:", clock=lambda: _v1_utc(now[0])) as q2:
        ev_sym = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": coord_cid, "cwd": str(main_ws)},
            redactor, q2, antigravity_dir=ag_dir,
        )
        assert SECRET_CANARY not in json.dumps(ev_sym, ensure_ascii=False)

