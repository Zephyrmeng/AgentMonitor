"""Regression tests for Codex Astra 6.3 R2 Swarm, runtime-state/Win32 ownership, and IPC turn remapping (V136-R2-01..05, 08)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

import pytest

from collector.adapters import antigravity_hook
from collector.antigravity_swarm import invalidate_antigravity_swarm_cache
from collector.outbox import Outbox
from collector.redactor import Redactor, alias
from collector.telemetry_loop import TelemetryLoop
from desktop_runtime._agent_hooks import hook_command
from desktop_runtime._hook_ipc_fallback import (
    _dump_hook_sessions,
    _preload_readonly_hook_sessions,
    ingest_sandbox_hook_payload,
)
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
    (sdir / "members.json").write_text(json.dumps({"title": "R2 Swarm", "members": members}), encoding="utf-8")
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


@pytest.mark.parametrize("platform_name", ["darwin", "win32"])
def test_r2_01_default_discovery_matches_runtime_state_posix_and_win32_base64_and_rejects_old_suffix(
    tmp_path, monkeypatch, platform_name,
):
    """V136-R2-01: Production ProfileController uses `runtime-state.json` and Win32 UTF-16LE `-EncodedCommand`."""
    fake_home = tmp_path / "home"
    ag_dir = fake_home / ".gemini" / "antigravity"
    plugin_hooks = fake_home / ".gemini" / "config" / "plugins" / "agent-monitor" / "hooks.json"
    plugin_hooks.parent.mkdir(parents=True)
    state_dir = tmp_path / "app_support"
    state_dir.mkdir(parents=True)
    runtime_state = state_dir.resolve() / "runtime-state.json"
    runtime_state.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.delenv("AGENT_MONITOR_ANTIGRAVITY_DIR", raising=False)
    monkeypatch.delenv("AGENT_MONITOR_GEMINI_CONFIG_DIR", raising=False)

    t0 = 1_767_000_000.0
    coord_cid, w_cid = f"coord-{platform_name}", f"worker-{platform_name}"
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "wake_mode": "mentions", "killed": False},
        "coder": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }
    _setup_swarm(
        ag_dir, coord_cid, members,
        [{"seq": 1, "agent": "coordinator", "text": "@coder go", "time": _board_time(t0)}],
        [
            {"cid": coord_cid, "not_fully_idle": True, "last_modified_time": _db_utc(t0)},
            {"cid": w_cid, "parent_cid": coord_cid, "depth": 1, "status": "CASCADE_RUN_STATUS_RUNNING",
             "not_fully_idle": True, "last_modified_time": _db_utc(t0)},
        ],
        mtime=t0,
    )

    helper = [r"C:\Program Files\AgentMonitor\AgentMonitor.exe", "--hook-helper"] if platform_name == "win32" else ["/Applications/AgentMonitor.app/Contents/MacOS/AgentMonitor", "--hook-helper"]
    # 1) Similar prefix `runtime-state.json.old` MUST NOT be falsely claimed by this instance
    wrong_cmd = hook_command(helper, Path(str(runtime_state) + ".old"), "antigravity", platform_name)
    plugin_hooks.write_text(json.dumps({"hooks": {"Stop": [{"type": "command", "command": wrong_cmd}]}}), encoding="utf-8")

    loop = TelemetryLoop(enable_default_probes=True, state_dir=state_dir, liveness_interval=5.0, clock=lambda: t0)
    with Outbox(":memory:", clock=lambda: _v1_utc(t0)) as q:
        assert loop.sweep_stale_codex(q, 10.0) == []

        # 2) Real `runtime-state.json` command (including Win32 UTF-16LE -EncodedCommand) is recognized cleanly
        real_cmd = hook_command(helper, runtime_state, "antigravity", platform_name)
        if platform_name == "win32":
            assert "-EncodedCommand " in real_cmd
        plugin_hooks.write_text(
            json.dumps({"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": real_cmd}]}]}}),
            encoding="utf-8-sig",
        )
        discovered = loop.sweep_stale_codex(q, 20.0)
        assert len(discovered) == 1 and discovered[0]["event_type"] == "turn.started"


def test_r2_02_r2_03_and_r2_05_settled_eviction_failed_upgrade_watermark_and_cross_task_alias_isolation(tmp_path):
    """Verify >32KiB [done] eviction persistence (R2-02), turn.ended->turn.failed watermark (R2-03), and cross-task isolation (R2-05)."""
    ag_dir = tmp_path / "ag"
    now = [1_767_100_000.0]
    coord_cid, w_cid = "coord-r22", "worker-r22"
    # Worker intentionally has NO DB row and stale wake_mode="working" to test R2-02 ring_ref_epoch & settled persistence
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "wake_mode": "mentions", "killed": False},
        "ghost-worker": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }
    board = [
        {"seq": 1, "agent": "coordinator", "text": "@ghost-worker run", "time": _board_time(now[0] - 10)},
        {"seq": 2, "agent": "coordinator", "text": "[done] phase 1 done", "time": _board_time(now[0])},
    ]
    sdir = _setup_swarm(
        ag_dir, coord_cid, members, board,
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
          "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0] - 20)}],
        mtime=now[0],
    )
    redactor = Redactor()
    reducer = Reducer()
    loop = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, stale_grace_seconds=45.0, clock=lambda: now[0])

    with Outbox(":memory:", clock=lambda: _v1_utc(now[0])) as q:
        antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-phase1"},
            redactor, q, antigravity_dir=ag_dir,
        )
        now[0] += 1.0
        ev_end = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-phase1", "terminationReason": "NO_TOOL_CALL"},
            redactor, q, antigravity_dir=ag_dir,
        )
        assert ev_end["event_type"] == "turn.ended"

        # R2-02: Append >36 KiB of auxiliary monitor posts to push seq=2 `[done]` completely out of 32 KiB tail,
        # and touch members.json mtime right now -> MUST NOT reopen settled coordinator!
        now[0] += 20.0
        aux_spam = [
            {"seq": idx, "agent": "monitor-1", "text": "m-" + ("x" * 900), "time": _board_time(now[0])}
            for idx in range(3, 48)
        ]
        (sdir / "board.jsonl").write_text("".join(json.dumps(b) + "\n" for b in (board + aux_spam)), encoding="utf-8")
        assert (sdir / "board.jsonl").stat().st_size > 38_000
        os.utime(sdir / "members.json", (now[0], now[0]))
        invalidate_antigravity_swarm_cache()
        assert loop.sweep_stale_codex(q, 30.0) == []

        # R2-05: User submits brand-new prompt (now[0] + 30) & new assignment -> legitimately reopens new task,
        # AND late `ERROR Stop` carrying old `turn-phase1` MUST NOT map into or fail the new task!
        now[0] += 30.0
        new_board = board + aux_spam + [{"seq": 48, "agent": "coordinator", "text": "@ghost-worker phase 2", "time": _board_time(now[0])}]
        _setup_swarm(
            ag_dir, coord_cid, members, new_board,
            [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": True,
              "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0])}],
            mtime=now[0],
        )
        reopened = loop.sweep_stale_codex(q, 60.0)
        assert len(reopened) == 1 and reopened[0]["event_type"] == "turn.started"
        phase2_tid = reopened[0]["payload"]["turn_id"]

        now[0] += 1.0
        late_old_err = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-phase1",
             "terminationReason": "ERROR", "error": "late error from phase 1"},
            redactor, q, antigravity_dir=ag_dir,
        )
        assert late_old_err["payload"]["turn_id"] != phase2_tid
        snap_p2 = _drain(q, reducer, now[0])
        assert {r["run_id"]: r for r in snap_p2["runs"]}[alias("run", "antigravity", coord_cid)]["work_state"] == "running"

    # R2-03: Same turn T+1 turn.ended -> T+5 assignment -> T+10 same-turn upgrade to turn.failed -> T+20 sweep MUST NOT reopen!
    c2 = "coord-r23"
    t_base = 1_767_200_000.0
    now2 = [t_base]
    loop2 = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, clock=lambda: now2[0])
    with Outbox(":memory:", clock=lambda: _v1_utc(now2[0])) as q2:
        ident2 = redactor.independent("antigravity", c2, None)
        ev_s = q2.observe_hook(ident2, "turn.started", raw_session_id=c2)
        tid2 = ev_s["payload"]["turn_id"]
        now2[0] = t_base + 1.0
        q2.observe_hook(ident2, "turn.ended", turn=tid2, raw_session_id=c2)
        _setup_swarm(
            ag_dir, c2,
            {"coordinator": {"conversation_id": c2, "role": "coordinator", "killed": False},
             "w": {"conversation_id": "w-r23", "role": "worker", "wake_mode": "working", "killed": False}},
            [{"seq": 1, "agent": "coordinator", "text": "@w mid-assign", "time": _board_time(t_base + 5.0)}],
            [{"cid": c2, "not_fully_idle": True, "last_modified_time": _db_utc(t_base + 5.0),
              "last_user_input_time": _db_utc(t_base - 5.0)},
             {"cid": "w-r23", "parent_cid": c2, "depth": 1, "status": "CASCADE_RUN_STATUS_RUNNING",
              "not_fully_idle": True, "last_modified_time": _db_utc(t_base + 5.0)}],
            mtime=t_base + 5.0,
        )
        now2[0] = t_base + 10.0
        q2.observe_hook(ident2, "turn.failed", turn=tid2, failure_reason="api_error", raw_session_id=c2)
        now2[0] = t_base + 20.0
        assert loop2.sweep_stale_codex(q2, 50.0) == []


def test_r2_04_ipc_fallback_preloads_and_remaps_reopened_turns_and_r2_08_passive_session_id(board_route, tmp_path):
    """V136-R2-04 (IPC fallback preload + authoritative ingest turn remap) & V136-R2-08 (passive session_id & cwd name)."""
    core, host = board_route
    ag_dir = tmp_path / "ag"
    t0 = 1_767_300_000.0
    now = [t0]
    host._now = lambda: _v1_utc(now[0])
    coord_cid = "coord-ipc-01"
    _setup_swarm(
        ag_dir, coord_cid,
        {"coordinator": {"conversation_id": coord_cid, "role": "coordinator", "killed": False},
         "w": {"conversation_id": "w-ipc", "role": "worker", "wake_mode": "working", "killed": False}},
        [{"seq": 1, "agent": "coordinator", "text": "@w go", "time": _board_time(t0)}],
        [{"cid": coord_cid, "not_fully_idle": True, "last_modified_time": _db_utc(t0)},
         {"cid": "w-ipc", "parent_cid": coord_cid, "depth": 1, "status": "CASCADE_RUN_STATUS_RUNNING",
          "not_fully_idle": True, "last_modified_time": _db_utc(t0)}],
        mtime=t0,
    )
    redactor = Redactor({"workspaces": {"/other_cwd": {"project_id": "proj-other", "project_name": "WrongProjectName"}}})

    # Start explicit turn-ipc-A on host, prematurely close it, and self-heal via TelemetryLoop
    ev1 = antigravity_hook.observe(
        {"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-ipc-A"},
        redactor, host, antigravity_dir=ag_dir,
    )
    old_tid = ev1["payload"]["turn_id"]
    now[0] += 1.0
    host.observe_hook(redactor.independent("antigravity", coord_cid, None), "turn.ended", turn=old_tid, raw_session_id=coord_cid)
    now[0] += 5.0
    loop = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, clock=lambda: now[0])
    healed = loop.sweep_stale_codex(host, 10.0)
    assert len(healed) == 1
    active_tid = healed[0]["payload"]["turn_id"]
    profile = core.controller.state.active_profile_id
    core._board_mirror.observe_batch(host.peek_batch(16)[0], profile_id=profile)

    # Subprocess sandbox runs WITHOUT preloaded table (worst-case race before disk preload) and emits ERROR Stop with old turnId
    now[0] += 2.0
    with Outbox(":memory:", clock=lambda: _v1_utc(now[0])) as sandbox:
        outbox_path = Path(host.db.execute("PRAGMA database_list").fetchall()[0][2])
        if outbox_path.is_file():
            _preload_readonly_hook_sessions(outbox_path, sandbox)
        antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-ipc-A",
             "terminationReason": "ERROR", "error": "503 unavailable"},
            redactor, sandbox, antigravity_dir=ag_dir,
        )
        submission = {**_route(core), "events": sandbox.peek_batch(8)[0],
                      "hook_sessions": list(_dump_hook_sessions(sandbox).values())}
    assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
    all_evs = [json.loads(r[0]) for r in host.db.execute("SELECT body FROM queue ORDER BY position").fetchall()]
    assert all_evs[-1]["event_type"] == "turn.failed" and all_evs[-1]["payload"]["turn_id"] == active_tid
    reducer = Reducer()
    for ev in all_evs:
        reducer.apply_event(ev)
    assert {r["run_id"]: r for r in reducer.build_snapshot(_v1_utc(now[0]))["runs"]}[
        alias("run", "antigravity", coord_cid)
    ]["work_state"] == "failed"

    # R2-08: Passive frozen identity with custom session_id & nameless project strips conflicting cwd project_name
    p_cid = "passive-ag-01"
    p_run = alias("run", "antigravity", p_cid)
    with Outbox(":memory:", clock=lambda: _v1_utc(t0)) as qp:
        qp.enqueue_passive({
            "protocol_version": 1, "event_id": "p-ev-1", "producer_id": "p", "producer_epoch": "e", "seq": 1,
            "observed_at": _v1_utc(t0), "event_type": "run.started",
            "payload": {
                "source": "antigravity", "project_id": "proj-frozen-nameless", "worktree_id": None,
                "task_id": None, "task_id_confirmed": False, "run_id": p_run, "parent_run_id": None,
                "session_id": "session-custom-frozen-id", "turn_id": "tp1", "request_id": None,
                "capabilities": {"approval_wait": "unknown", "parent_relation": "unknown"},
            },
        })
        ev_p = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": p_cid, "cwd": "/other_cwd"},
            redactor, qp,
        )
        assert ev_p["payload"]["session_id"] == "session-custom-frozen-id"
        assert ev_p["payload"]["project_id"] == "proj-frozen-nameless"
        assert "project_name" not in ev_p["payload"]
        rp = Reducer()
        for ev in qp.peek_batch(8)[0]:
            validate_event(ev)
            rp.apply_event(ev)
