"""Regression tests for Codex Astra 6.3 R1 signoff findings (R02, R03, R04, R12, R18)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

from collector._win_codex_liveness import (
    ensure_lease_table,
    find_stale_windows_codex_sessions,
    has_lease_table,
    load_host_leases,
    observe_record_with_lease,
)
from collector.hook_cli import observe_record
from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor
from collector.telemetry_loop import TelemetryLoop
from desktop_runtime import _hook_ipc_fallback as ipc_fb
from desktop_runtime._agent_opt_out import set_agent_opt_out
from desktop_runtime._control_hook_bridge import run_permission_hook_bridge
from desktop_runtime._core_ipc import create_ipc_app
from desktop_runtime._route_config import write_route_config
from desktop_runtime._status_board import BoardMirror
from desktop_runtime.control_gate import ApprovalGate
from desktop_runtime.core import DesktopCore
from shared.protocol.control import utc_now_iso


def _make_action(action_id: str, source: str, *, now_ts: float | None = None) -> dict:
    base = time.time() if now_ts is None else now_ts
    return {
        "action_id": action_id,
        "run_id": f"run-{action_id}",
        "request_id": f"req-{action_id}",
        "source": source,
        "action_kind": "approval",
        "title": f"Approve {action_id}",
        "created_at": utc_now_iso(base),
        "expires_at": utc_now_iso(base + 90.0),
        "can_fallback_local": True,
    }


def _make_helper_script(tmp_path: Path) -> Path:
    helper = tmp_path / "agent-monitor-helper"
    helper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    helper.chmod(0o755)
    return helper


def test_r02_single_agent_disable_withdraws_pending_and_unclaimed_decided_preserving_other_and_claimed(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text("{}\n", encoding="utf-8")
    (home / ".codebuddy").mkdir(parents=True)
    (home / ".codebuddy" / "settings.json").write_text("{}\n", encoding="utf-8")
    helper = _make_helper_script(tmp_path)

    async def scenario() -> None:
        core = DesktopCore(
            tmp_path / "data", helper_executable=str(helper), home_dir=home,
            env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, advertise=False, lan_port=0,
        )
        await core.start()
        try:
            assert core.agent_action("claude", "enable")["status"].startswith("connected_")
            assert core.agent_action("codebuddy", "enable")["status"].startswith("connected_")
            core.toggle_control(True)
            gate = core.control_gate
            gate.register_client("ws-1", "phone-1", "control")

            now_ts = time.time()
            a_pending = _make_action("claude-pending", "claude_code", now_ts=now_ts)
            a_decided = _make_action("claude-decided", "claude_code", now_ts=now_ts)
            a_claimed = _make_action("claude-claimed", "claude_code", now_ts=now_ts)
            b_pending = _make_action("cbc-pending", "codebuddy", now_ts=now_ts)

            adm_pending = gate.admit_and_register(a_pending, bind=True)
            adm_decided = gate.admit_and_register(a_decided, bind=True)
            adm_claimed = gate.admit_and_register(a_claimed, bind=True)
            adm_other = gate.admit_and_register(b_pending, bind=True)
            assert all(x["admitted"] for x in (adm_pending, adm_decided, adm_claimed, adm_other))

            # Start an active waiter on claude-pending before disable
            pending_wait_task = asyncio.create_task(
                gate.wait_for_decision(
                    "claude-pending", timeout_seconds=30.0,
                    control_epoch=adm_pending["control_epoch"], admission_id=adm_pending["admission_id"],
                )
            )
            await asyncio.sleep(0.02)

            # Decide claude-decided (leave unclaimed) and decide + claim claude-claimed
            gate.submit_command(
                {
                    "command_id": "cmd-decided", "action_id": "claude-decided",
                    "kind": "approve", "expected_created_at": a_decided["created_at"],
                },
                phone_id="phone-1", device_scope="control",
            )
            gate.submit_command(
                {
                    "command_id": "cmd-claimed", "action_id": "claude-claimed",
                    "kind": "approve", "expected_created_at": a_claimed["created_at"],
                },
                phone_id="phone-1", device_scope="control",
            )
            claimed_out = await gate.wait_for_decision(
                "claude-claimed", timeout_seconds=5.0,
                control_epoch=adm_claimed["control_epoch"], admission_id=adm_claimed["admission_id"],
            )
            assert claimed_out["outcome"] == "decided" and claimed_out["command_id"] == "cmd-claimed"

            # Disabling `claude` must immediately withdraw claude-pending and unclaimed claude-decided
            dis = core.agent_action("claude", "disable")
            assert dis["status"] == "not_enabled" and dis["opted_out"] is True

            wait_res = await asyncio.wait_for(pending_wait_task, timeout=2.0)
            assert wait_res == {"outcome": "handback", "action_id": "claude-pending", "reason": "agent_opted_out"}

            decided_wait_res = await gate.wait_for_decision(
                "claude-decided", timeout_seconds=2.0,
                control_epoch=adm_decided["control_epoch"], admission_id=adm_decided["admission_id"],
            )
            assert decided_wait_res == {
                "outcome": "handback", "action_id": "claude-decided", "reason": "agent_opted_out",
            }
            cmd_decided_state = gate.get_command("cmd-decided")
            assert cmd_decided_state is not None
            assert cmd_decided_state["status"] == "unknown"
            assert cmd_decided_state["reason"] == "agent_opted_out"

            # Other agent's pending card remains active, and already-claimed action can still confirm delivery
            projected_ids = [item["action_id"] for item in gate.project_state_for_device("control")["pending_actions"]]
            assert projected_ids == ["cbc-pending"]
            assert gate.confirm_delivery(
                "claude-claimed", "cmd-claimed",
                control_epoch=adm_claimed["control_epoch"], admission_id=adm_claimed["admission_id"],
            ) is True
            assert gate.get_command("cmd-claimed")["status"] == "applied"
        finally:
            await core.close()

    asyncio.run(scenario())


def test_r02_ipc_hook_gate_wait_renew_and_bridge_recheck_opt_out_before_returning_decided(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    state_path = data_dir / "runtime-state.json"
    launch_id = "launch-r02"
    live_pid = os.getpid()
    state_path.write_text(
        json.dumps({"core_pid": live_pid, "launch_id": launch_id, "collection_enabled": True}),
        encoding="utf-8",
    )
    gate = ApprovalGate(
        data_dir, enabled=True,
        source_blocked=lambda src: ipc_fb.is_source_opted_out(data_dir, src),
    )
    gate.register_client("ws-1", "phone-1", "control")
    core = SimpleNamespace(
        data_dir=data_dir,
        monitoring=True,
        selected=SimpleNamespace(mode="lan", profile_id="prof-lan"),
        controller=SimpleNamespace(state=SimpleNamespace(launch_id=launch_id), state_path=state_path),
        control_gate=gate,
        shutdown_requested=asyncio.Event(),
        gate=asyncio.Lock(),
    )
    app = create_ipc_app(core, 19999, "gui-tok", hook_bearer="hook-tok")
    headers = {"Authorization": "Bearer hook-tok", "Host": "127.0.0.1:19999"}

    with TestClient(app, base_url="http://127.0.0.1:19999") as client:
        now_ts = time.time()
        act_wait = _make_action("cbc-wait", "codebuddy", now_ts=now_ts)
        act_renew = _make_action("cbc-renew", "codebuddy", now_ts=now_ts)

        r1 = client.post("/ipc/v2/hook-gate/admit", headers=headers, json={"action": act_wait, "bind": True}).json()
        r2 = client.post("/ipc/v2/hook-gate/admit", headers=headers, json={"action": act_renew, "bind": True}).json()
        assert r1["admitted"] is True and r2["admitted"] is True

        gate.submit_command(
            {"command_id": "cmd-w", "action_id": "cbc-wait", "kind": "approve", "expected_created_at": act_wait["created_at"]},
            phone_id="phone-1", device_scope="control",
        )
        gate.submit_command(
            {"command_id": "cmd-r", "action_id": "cbc-renew", "kind": "approve", "expected_created_at": act_renew["created_at"]},
            phone_id="phone-1", device_scope="control",
        )

        # External opt-out marker lands AFTER decision was accepted, BEFORE `/wait` or `/renew` claims it
        set_agent_opt_out(data_dir, "codebuddy", True)

        wait_resp = client.post("/ipc/v2/hook-gate/wait", headers=headers, json={
            "action_id": "cbc-wait", "timeout_seconds": 1.0,
            "control_epoch": r1["control_epoch"], "admission_id": r1["admission_id"],
        }).json()
        assert wait_resp["outcome"] == "handback" and wait_resp["reason"] == "agent_opted_out"
        assert gate.get_command("cmd-w")["reason"] == "agent_opted_out"

        renew_resp = client.post("/ipc/v2/hook-gate/renew", headers=headers, json={
            "action_id": "cbc-renew", "ttl_seconds": 30.0,
            "control_epoch": r2["control_epoch"], "admission_id": r2["admission_id"],
        }).json()
        assert renew_resp["renewed"] is False
        assert gate.get_command("cmd-r")["reason"] == "agent_opted_out"

        # Host bridge loop also checks opt-out between segments and resolves neutrally (`{}`)
        set_agent_opt_out(data_dir, "codebuddy", False)
        route_path = write_route_config(
            data_dir, ipc_port=19999, ipc_bearer="hook-tok", state_path=state_path,
            version="1.3.5", launch_id=launch_id, control_enabled=True, pid=live_pid,
        )
        resolved_reasons: list[str] = []

        def fake_post(port, path, bearer, payload, **kw):
            if path.endswith("/admit"):
                set_agent_opt_out(data_dir, "codebuddy", True)
                return 200, {
                    "admitted": True, "action_id": payload["action"]["action_id"],
                    "control_epoch": 1, "admission_id": "adm-1", "launch_id": launch_id,
                }
            if path.endswith("/resolve"):
                resolved_reasons.append(payload.get("reason", ""))
                return 200, {"resolved": [payload.get("action_id")]}
            raise AssertionError(f"Unexpected bridge call after opt-out: {path}")

        bridge_out = run_permission_hook_bridge(
            {"hook_event_name": "PermissionRequest", "session_id": "s-1", "tool_name": "Bash"},
            "codebuddy", route_path=route_path, state_path=state_path, redactor=Redactor({}),
            http_post=fake_post, install_signals=False,
        )
        assert bridge_out == {}
        assert resolved_reasons == ["agent_opted_out"]


def test_r03_windows_codex_lease_binds_to_turn_clears_on_unleased_new_turn_and_migrates_legacy_table(
    tmp_path: Path,
) -> None:
    redactor = Redactor({"alias_salt": "r03-salt", "projects": []})
    t0 = datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc)
    clock_box = [t0]

    def _clock_iso() -> str:
        return clock_box[0].isoformat().replace("+00:00", "Z")

    with Outbox(tmp_path / "outbox.sqlite", producer_id="desktop-collector", clock=_clock_iso) as queue:
        # Turn 1 records lease (123, "321")
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "UserPromptSubmit", "session_id": "win-s1", "cwd": "/repo", "prompt": "turn 1"},
            "codex_cli", redactor, queue, lease=(123, "321"),
        )
        open_t1 = queue.open_codex_sessions()
        run_id = next(iter(open_t1))
        turn_1 = open_t1[run_id]["turn_id"]
        assert load_host_leases(queue.db, include_turn=True) == {run_id: (123, "321", turn_1)}

        # Turn 1 finishes normally, then Turn 2 starts via `observe_record_with_lease(..., lease=None)`
        clock_box[0] = t0 + timedelta(seconds=5)
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "Stop", "session_id": "win-s1", "cwd": "/repo"},
            "codex_cli", redactor, queue, lease=None,
        )
        clock_box[0] = t0 + timedelta(seconds=10)
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "UserPromptSubmit", "session_id": "win-s1", "cwd": "/repo", "prompt": "turn 2"},
            "codex_cli", redactor, queue, lease=None,
        )
        open_t2 = queue.open_codex_sessions()
        assert open_t2[run_id]["turn_id"] != turn_1
        assert load_host_leases(queue.db) == {}
        assert load_host_leases(queue.db, include_turn=True) == {}

        # Old PID (123, "321") dies; after 120s Turn 2 must NOT be cancelled
        clock_box[0] = t0 + timedelta(seconds=130)
        loop = TelemetryLoop(
            liveness_probe=lambda: None,
            win_instance_probe=lambda pid, sk: False,
            clock=lambda: clock_box[0].timestamp(),
        )
        assert loop.sweep_stale_codex(queue, 100.0) == []
        assert run_id in queue.open_codex_sessions()

        # Bind Turn 2 to (222, "333"), then advance directly via raw `observe_record` to Turn 3 without wrapper
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "PermissionRequest", "session_id": "win-s1", "cwd": "/repo", "tool_name": "Bash"},
            "codex_cli", redactor, queue, lease=(222, "333"),
        )
        turn_2 = queue.open_codex_sessions()[run_id]["turn_id"]
        assert load_host_leases(queue.db, include_turn=True) == {run_id: (222, "333", turn_2)}

        clock_box[0] = t0 + timedelta(seconds=140)
        observe_record({"hook_event_name": "Stop", "session_id": "win-s1", "cwd": "/repo"}, "codex_cli", redactor, queue)
        clock_box[0] = t0 + timedelta(seconds=145)
        observe_record(
            {"hook_event_name": "UserPromptSubmit", "session_id": "win-s1", "cwd": "/repo", "prompt": "turn 3"},
            "codex_cli", redactor, queue,
        )
        assert load_host_leases(queue.db) == {}
        assert find_stale_windows_codex_sessions(
            queue.open_codex_sessions(),
            {run_id: (222, "333", turn_2)},
            instance_probe=lambda _p, _k: False,
            now=(t0 + timedelta(seconds=300)).timestamp(),
        ) == []
        clock_box[0] = t0 + timedelta(seconds=300)
        assert loop.sweep_stale_codex(queue, 200.0) == []
        assert run_id in queue.open_codex_sessions()

    # Legacy 3-column `hook_host_leases` schema auto-migrates safely without mis-killing active turns
    with Outbox(tmp_path / "legacy.sqlite", producer_id="desktop-collector", clock=_clock_iso) as leg_q:
        observe_record(
            {"hook_event_name": "UserPromptSubmit", "session_id": "leg-1", "cwd": "/repo", "prompt": "legacy"},
            "codex_cli", redactor, leg_q,
        )
        leg_run = next(iter(leg_q.open_codex_sessions()))
        with leg_q.transaction():
            leg_q.db.execute(
                "CREATE TABLE hook_host_leases (run TEXT PRIMARY KEY, host_pid INTEGER NOT NULL, "
                "host_start_key TEXT NOT NULL) WITHOUT ROWID"
            )
            leg_q.db.execute("INSERT INTO hook_host_leases VALUES (?, ?, ?)", (leg_run, 777, "888"))
        assert has_lease_table(leg_q.db)
        assert load_host_leases(leg_q.db, include_turn=True) == {}
        clock_box[0] = t0 + timedelta(seconds=400)
        leg_loop = TelemetryLoop(
            liveness_probe=lambda: None, win_instance_probe=lambda _p, _k: False,
            clock=lambda: clock_box[0].timestamp(),
        )
        assert leg_loop.sweep_stale_codex(leg_q, 100.0) == []
        with leg_q.transaction():
            ensure_lease_table(leg_q.db)
        cols = {row[1] for row in leg_q.db.execute("PRAGMA table_info(hook_host_leases)").fetchall()}
        assert "turn" in cols


def test_r04_replayed_or_session_only_ipc_batches_cannot_overwrite_current_turn_lease(
    tmp_path: Path, monkeypatch,
) -> None:
    data_dir = tmp_path / "data"
    profiles_root = data_dir / "profiles"
    state_path = data_dir / "runtime-state.json"
    mapping_path = data_dir / "mapping.json"
    prof_id = str(uuid4())
    data_dir.mkdir(parents=True)
    mapping_path.write_text(json.dumps({"alias_salt": "r04-salt", "projects": []}), encoding="utf-8")
    st = SimpleNamespace(
        collection_enabled=True, active_profile_id=prof_id, generation=1,
        core_pid=12345, launch_id="launch-r04", profiles_root=str(profiles_root), mapping_path=str(mapping_path),
    )
    (data_dir / "ipc-runtime.json").write_text(
        json.dumps({"port": 19877, "bearer": "tok", "pid": 12345, "launch_id": "launch-r04"}), encoding="utf-8",
    )
    core = SimpleNamespace(
        data_dir=data_dir,
        monitoring=True,
        settings={"lan_profile_id": prof_id},
        controller=SimpleNamespace(state_path=state_path, state=st),
        _board_mirror=BoardMirror(prof_id),
    )
    captured: list[dict] = []
    current_lease: list[tuple[int, str] | None] = [(13, "130")]

    def _fake_http(port, method, path, bearer, body, *, timeout=0.8):
        decoded = json.loads(body.decode("utf-8"))
        captured.append(decoded)
        ipc_fb.ingest_sandbox_hook_payload(core, decoded)
        return 200, b'{"accepted":1}'

    monkeypatch.setattr(ipc_fb, "is_pid_alive", lambda _pid: True)
    monkeypatch.setattr(ipc_fb, "loopback_http_request", _fake_http)
    monkeypatch.setattr("collector._win_codex_liveness.capture_codex_host_lease", lambda _src: current_lease[0])

    # Turn 1 with dead-to-be host (13, "130"), then Stop, then Turn 2 with live host (42, "420")
    assert ipc_fb.deliver_hook_via_ipc(
        {"hook_event_name": "UserPromptSubmit", "session_id": "sbx-r04", "cwd": "/repo", "prompt": "turn 1"},
        "codex_cli", state_path, observed_state=st,
    ) is True
    pkt_turn1 = deepcopy_json(captured[-1])

    assert ipc_fb.deliver_hook_via_ipc(
        {"hook_event_name": "Stop", "session_id": "sbx-r04", "cwd": "/repo"},
        "codex_cli", state_path, observed_state=st,
    ) is True

    current_lease[0] = (42, "420")
    assert ipc_fb.deliver_hook_via_ipc(
        {"hook_event_name": "UserPromptSubmit", "session_id": "sbx-r04", "cwd": "/repo", "prompt": "turn 2"},
        "codex_cli", state_path, observed_state=st,
    ) is True
    pkt_turn2 = deepcopy_json(captured[-1])
    run_id = next(iter(pkt_turn2["hook_host_leases"]))
    outbox_file = profile_outbox_path(profiles_root, prof_id)

    with Outbox(outbox_file, producer_id="desktop-collector") as q:
        turn_2 = q.open_codex_sessions()[run_id]["turn_id"]
        assert load_host_leases(q.db, include_turn=True) == {run_id: (42, "420", turn_2)}

    # 1. Replay Turn 1 packet carrying old lease (13, "130") -> must NOT overwrite (42, "420")
    ipc_fb.ingest_sandbox_hook_payload(core, pkt_turn1)
    # 2. Replay Turn 2 packet (already seen event) forged with dead lease (13, "130") -> must NOT overwrite
    forged_seen = {**deepcopy_json(pkt_turn2), "hook_host_leases": {run_id: [13, "130"]}}
    ipc_fb.ingest_sandbox_hook_payload(core, forged_seen)
    # 3. Session-only packet (events=[]) carrying dead lease (13, "130") -> must NOT overwrite
    session_only = {**deepcopy_json(pkt_turn2), "events": [], "hook_host_leases": {run_id: [13, "130"]}}
    ipc_fb.ingest_sandbox_hook_payload(core, session_only)

    with Outbox(outbox_file, producer_id="desktop-collector") as q:
        assert load_host_leases(q.db, include_turn=True) == {run_id: (42, "420", turn_2)}
        probes = {(13, "130"): False, (42, "420"): True}
        loop = TelemetryLoop(
            liveness_probe=lambda: None,
            win_instance_probe=lambda pid, sk: probes[(pid, sk)],
            clock=lambda: time.time() + 120.0,
        )
        assert loop.sweep_stale_codex(q, 100.0) == []
        assert run_id in q.open_codex_sessions()

    # 4. Turn 3 over IPC without a lease clears Turn 2's lease automatically
    current_lease[0] = None
    assert ipc_fb.deliver_hook_via_ipc(
        {"hook_event_name": "Stop", "session_id": "sbx-r04", "cwd": "/repo"},
        "codex_cli", state_path, observed_state=st,
    ) is True
    assert ipc_fb.deliver_hook_via_ipc(
        {"hook_event_name": "UserPromptSubmit", "session_id": "sbx-r04", "cwd": "/repo", "prompt": "turn 3"},
        "codex_cli", state_path, observed_state=st,
    ) is True
    with Outbox(outbox_file, producer_id="desktop-collector") as q:
        assert load_host_leases(q.db) == {}


def deepcopy_json(obj: dict) -> dict:
    return json.loads(json.dumps(obj))


def test_r12_revoke_phone_removes_all_connections_for_same_phone_id_without_short_circuit(tmp_path: Path) -> None:
    gate = ApprovalGate(tmp_path / "gate", enabled=True)
    gate.register_client("ws-1a", "phone-1", "control")
    gate.register_client("ws-1b", "phone-1", "control")
    gate.register_client("ws-1c", "phone-1", "answer_only")
    gate.register_client("ws-1r", "phone-1", "read_only")
    assert gate.online_controllable_count() == 3

    adm = gate.admit_and_register(_make_action("act-r12", "claude_code"))
    assert adm["admitted"] is True

    gate.revoke_phone("phone-1")
    assert gate.online_controllable_count() == 0
    assert gate.has_online_controllable_client() is False
    assert all(pid != "phone-1" for pid, _ in gate._clients.values())
    assert gate.in_resume_grace() is True

    # Also verify revoking a multi-connection phone leaves another phone's connection untouched
    gate.register_client("ws-1x", "phone-1", "control")
    gate.register_client("ws-1y", "phone-1", "answer_only")
    gate.register_client("ws-2a", "phone-2", "control")
    assert gate.online_controllable_count() == 3
    gate.revoke_phone("phone-1")
    assert gate.online_controllable_count() == 1
    assert list(gate._clients.items()) == [("ws-2a", ("phone-2", "control"))]


def test_r18_ci_stability_module_imports_and_runs_non_qt_test_without_pyside6(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "PySide6", None)
    monkeypatch.setitem(sys.modules, "shiboken6", None)
    test_path = Path(__file__).with_name("test_v135_ci_stability.py")
    spec = importlib.util.spec_from_file_location("_ci_stability_no_qt", test_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.test_control_gate_explicit_microsecond_change_rejects_under_frozen_wall_clock(tmp_path)
