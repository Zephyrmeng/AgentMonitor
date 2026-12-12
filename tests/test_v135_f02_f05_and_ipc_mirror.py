"""Regression tests for v1.3.5 Step 4: F02 Phase A, F05 L2 timeline cap, and Candidate A IPC rowid mirror."""
from __future__ import annotations

import asyncio
import ctypes
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from collector._win_codex_liveness import (
    CODEX_HOST_EXE_RE,
    find_stale_windows_codex_sessions,
    has_lease_table,
    is_codex_host_exe_name,
    load_host_leases,
    observe_record_with_lease,
)
from collector.hook_cli import observe_record
from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor
from collector.telemetry_loop import TelemetryLoop
from desktop_runtime import _hook_ipc_fallback as ipc_fb
from desktop_runtime._status_board import (
    OUTBOX_MIRROR_TIMELINE_LIMIT,
    STALE_SILENCE_HINT_ZH,
    BoardMirror,
    build_board_summary,
)
from platform_adapters import process
from relay.store import EventStore
from relay.stream import Relay
from shared.protocol.reducer import Reducer


def _load_windows_module_with_fake_kernel(monkeypatch, kernel, last_error_fn=lambda: 0):
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=kernel), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", last_error_fn, raising=False)
    name = "platform_adapters._windows_test_f02"
    win_path = Path(process.__file__).with_name("_windows.py")
    spec = importlib.util.spec_from_file_location(name, win_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _set_filetime(ft_ptr, ticks: int) -> None:
    ft = ctypes.cast(ft_ptr, ctypes.POINTER(ctypes.wintypes.FILETIME)).contents
    ft.dwHighDateTime = (ticks >> 32) & 0xFFFFFFFF
    ft.dwLowDateTime = ticks & 0xFFFFFFFF


def _v1_event(seq: int, kind: str = "run.started", *, run_id: str = "run-1",
              observed_at: str = "2026-12-10T10:00:00Z", request_id: str | None = None) -> dict:
    payload = {
        "source": "codex_cli",
        "project_id": "proj-demo",
        "worktree_id": None,
        "task_id": None,
        "task_id_confirmed": False,
        "run_id": run_id,
        "parent_run_id": None,
        "session_id": f"sess-{run_id}",
        "turn_id": "turn-1",
        "request_id": request_id,
        "capabilities": {"approval_wait": "supported", "parent_relation": "supported"},
    }
    return {
        "protocol_version": 1,
        "event_id": f"ev-{run_id}-{seq}",
        "producer_id": "test-producer",
        "producer_epoch": "epoch-1",
        "seq": seq,
        "observed_at": observed_at,
        "event_type": kind,
        "payload": payload,
    }


def _redactor() -> Redactor:
    return Redactor({"alias_salt": "test-salt-step4", "projects": []})


def test_windows_codex_exe_regex_and_toolhelp32_ancestor_discovery(monkeypatch):
    for valid_name in (
        "codex.exe",
        "Codex.exe",
        "CODEX.EXE",
        "codex-x86_64-pc-windows-msvc.exe",
        "codex-aarch64-pc-windows-msvc.exe",
        r"C:\Users\dev\AppData\Roaming\npm\node_modules\@openai\codex\vendor\codex-x86_64-pc-windows-msvc.exe",
    ):
        assert is_codex_host_exe_name(valid_name), valid_name

    for forbidden_name in (
        "powershell.exe", "pwsh.exe", "cmd.exe", "node.exe", "python.exe",
        "WindowsTerminal.exe", "Antigravity.exe", "Code.exe", "mycodex.exe",
        "codex.cmd", "codex.ps1", "codex-.exe", "",
    ):
        assert not is_codex_host_exe_name(forbidden_name), forbidden_name
        assert not CODEX_HOST_EXE_RE.fullmatch(forbidden_name)

    # Simulate Win32 Toolhelp32 snapshot:
    # Antigravity.exe(10) -> WindowsTerminal.exe(20) -> node.exe(30)
    #   -> codex-x86_64-pc-windows-msvc.exe(40) -> powershell.exe(50) -> agent-monitor-hook.exe(60)
    proc_rows = [
        (10, 4, "Antigravity.exe"),
        (20, 10, "WindowsTerminal.exe"),
        (30, 20, "node.exe"),
        (40, 30, "codex-x86_64-pc-windows-msvc.exe"),
        (50, 40, "powershell.exe"),
        (60, 50, "agent-monitor-hook.exe"),
        (70, 20, "pwsh.exe"),
        (80, 70, "cmd.exe"),
        (90, 80, "agent-monitor-hook.exe"),
    ]
    cursor = {"idx": 0}
    kernel = Mock()
    kernel.CreateToolhelp32Snapshot.return_value = 777
    kernel.CloseHandle.return_value = 1

    def _fill_entry(entry_ptr, row):
        pid, ppid, exe = row
        # Write via module structure once loaded
        entry = ctypes.cast(entry_ptr, ctypes.POINTER(win._ProcessEntry32W)).contents
        entry.th32ProcessID = pid
        entry.th32ParentProcessID = ppid
        entry.szExeFile = exe

    def _first(snap, entry_ptr):
        assert snap == 777
        cursor["idx"] = 0
        _fill_entry(entry_ptr, proc_rows[0])
        return 1

    def _next(snap, entry_ptr):
        cursor["idx"] += 1
        if cursor["idx"] >= len(proc_rows):
            return 0
        _fill_entry(entry_ptr, proc_rows[cursor["idx"]])
        return 1

    expected_ticks = 133780000000001234
    kernel.Process32FirstW.side_effect = _first
    kernel.Process32NextW.side_effect = _next
    kernel.OpenProcess.side_effect = lambda access, inherit, pid: 888 if pid == 40 else 0
    kernel.GetProcessTimes.side_effect = lambda h, c_ptr, e_ptr, k_ptr, u_ptr: (_set_filetime(c_ptr, expected_ticks) or 1)

    win = _load_windows_module_with_fake_kernel(monkeypatch, kernel)
    assert win.find_codex_ancestor_lease(start_pid=60) == (40, str(expected_ticks))
    # Tree without Codex ancestor (90 -> cmd -> pwsh -> WindowsTerminal -> Antigravity) MUST NOT bind shell/IDE!
    assert win.find_codex_ancestor_lease(start_pid=90) is None


def test_windows_probe_process_instance_alive_pid_reuse_and_access_denied(monkeypatch):
    state = {"handle": 555, "err": 0, "ticks": 9001, "wait": 258, "times_ok": 1}
    kernel = Mock()
    kernel.CloseHandle.return_value = 1
    kernel.OpenProcess.side_effect = lambda access, inherit, pid: state["handle"]
    kernel.WaitForSingleObject.side_effect = lambda h, ms: state["wait"]

    def _get_times(h, c_ptr, e_ptr, k_ptr, u_ptr):
        if not state["times_ok"]:
            return 0
        _set_filetime(c_ptr, state["ticks"])
        return 1

    kernel.GetProcessTimes.side_effect = _get_times
    win = _load_windows_module_with_fake_kernel(monkeypatch, kernel, last_error_fn=lambda: state["err"])

    # 1. Same PID & same creation time, still running (WAIT_TIMEOUT=258) -> True
    assert win.probe_process_instance_alive(1001, "9001") is True

    # 2. PID reused by another process (WAIT_TIMEOUT=258, but creation time changed 9999 != 9001) -> False
    state["ticks"] = 9999
    assert win.probe_process_instance_alive(1001, "9001") is False

    # 3. Same creation time, signalled exited (WAIT_OBJECT_0=0) -> False
    state["ticks"] = 9001
    state["wait"] = 0
    assert win.probe_process_instance_alive(1001, "9001") is False

    # 4. Process already vanished from kernel table (ERROR_INVALID_PARAMETER=87) -> False
    state["handle"] = 0
    state["err"] = 87
    assert win.probe_process_instance_alive(1001, "9001") is False

    # 5. Cross-privilege ERROR_ACCESS_DENIED=5 -> conservative None (never false-kill)
    state["handle"] = 0
    state["err"] = 5
    assert win.probe_process_instance_alive(1001, "9001") is None

    # 6. Running process where GetProcessTimes fails -> conservative None
    state["handle"] = 555
    state["err"] = 0
    state["wait"] = 258
    state["times_ok"] = 0
    assert win.probe_process_instance_alive(1001, "9001") is None


def test_companion_lease_table_sweep_pid_reuse_no_host_pid_safety_and_cleanup(tmp_path):
    db_path = tmp_path / "outbox.sqlite"
    redactor = _redactor()
    now_t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    clock_box = [now_t0]

    def _clock_iso():
        return clock_box[0].isoformat().replace("+00:00", "Z")

    with Outbox(db_path, producer_id="desktop-collector", clock=_clock_iso) as queue:
        # Session A: bound to (1001, "9001") and enters approval_requested
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "UserPromptSubmit", "session_id": "sess-a", "cwd": "/repo", "prompt": "Task A"},
            "codex_cli", redactor, queue, lease=(1001, "9001"),
        )
        # Subsequent PreToolUse / PermissionRequest without passing a new lease must NOT wipe companion lease!
        observe_record(
            {"hook_event_name": "PermissionRequest", "session_id": "sess-a", "cwd": "/repo", "tool_name": "Bash"},
            "codex_cli", redactor, queue,
        )
        # Session B: bound to (1002, "9002"), stays alive
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "UserPromptSubmit", "session_id": "sess-b", "cwd": "/repo", "prompt": "Task B"},
            "codex_cli", redactor, queue, lease=(1002, "9002"),
        )
        # Session C: bound to (1003, "9003"), ACCESS_DENIED -> probe returns None -> must NOT cancel
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "UserPromptSubmit", "session_id": "sess-c", "cwd": "/repo", "prompt": "Task C"},
            "codex_cli", redactor, queue, lease=(1003, "9003"),
        )
        # Session D: no host_pid recorded -> must NEVER be cancelled even after 24h!
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "UserPromptSubmit", "session_id": "sess-d", "cwd": "/repo", "prompt": "Task D"},
            "codex_cli", redactor, queue, lease=None,
        )

        open_map = queue.open_codex_sessions()
        assert len(open_map) == 4
        by_raw = {info["raw_session_id"]: rid for rid, info in open_map.items()}
        leases = load_host_leases(queue.db)
        assert leases == {
            by_raw["sess-a"]: (1001, "9001"),
            by_raw["sess-b"]: (1002, "9002"),
            by_raw["sess-c"]: (1003, "9003"),
        }
        assert by_raw["sess-d"] not in leases

        # Advance 24 hours; simulate 1001 dead/PID-reused (False), 1002 alive (True), 1003 ACCESS_DENIED (None)
        clock_box[0] = now_t0 + timedelta(hours=24)
        probe_outcomes = {(1001, "9001"): False, (1002, "9002"): True, (1003, "9003"): None}
        stale = find_stale_windows_codex_sessions(
            open_map, leases, instance_probe=lambda p, k: probe_outcomes[(p, k)],
            now=clock_box[0].timestamp(), grace_seconds=45.0,
        )
        assert stale == [by_raw["sess-a"]]

        loop = TelemetryLoop(
            liveness_probe=lambda: None,
            win_instance_probe=lambda p, k: probe_outcomes[(p, k)],
            clock=lambda: clock_box[0].timestamp(),
        )
        emitted = loop.sweep_stale_codex(queue, 100.0)
        assert len(emitted) == 1
        assert emitted[0]["event_type"] == "run.cancelled"
        assert emitted[0]["payload"]["run_id"] == by_raw["sess-a"]

        # Cancelled Session A lease is cleaned up; B, C, D remain open!
        remaining_open = queue.open_codex_sessions()
        assert set(remaining_open.keys()) == {by_raw["sess-b"], by_raw["sess-c"], by_raw["sess-d"]}
        assert by_raw["sess-a"] not in load_host_leases(queue.db)

        # Normal terminal hook on Session B cleans up its companion lease immediately
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "SessionEnd", "session_id": "sess-b", "cwd": "/repo"},
            "codex_cli", redactor, queue, lease=(1002, "9002"),
        )
        assert by_raw["sess-b"] not in load_host_leases(queue.db)


def test_sandbox_ipc_syncs_and_validates_hook_host_leases_and_cleans_on_terminal(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    profiles_root = data_dir / "profiles"
    state_path = data_dir / "runtime-state.json"
    mapping_path = data_dir / "mapping.json"
    prof_id = str(uuid4())
    data_dir.mkdir(parents=True)
    mapping_path.write_text(json.dumps({"alias_salt": "ipc-salt", "projects": []}), encoding="utf-8")
    st = SimpleNamespace(
        collection_enabled=True, active_profile_id=prof_id, generation=1,
        core_pid=12345, launch_id="launch-1", profiles_root=str(profiles_root), mapping_path=str(mapping_path),
    )
    (data_dir / "ipc-runtime.json").write_text(
        json.dumps({"port": 19876, "bearer": "tok", "pid": 12345, "launch_id": "launch-1"}), encoding="utf-8",
    )

    core = SimpleNamespace(
        monitoring=True,
        settings={"lan_profile_id": prof_id},
        controller=SimpleNamespace(state_path=state_path, state=st),
        _board_mirror=BoardMirror(prof_id),
    )
    captured_payloads: list[dict] = []

    def _fake_http(port, method, path, bearer, body, *, timeout=0.8):
        assert path == "/ipc/v1/hooks/ingest"
        decoded = json.loads(body.decode("utf-8"))
        captured_payloads.append(decoded)
        ipc_fb.ingest_sandbox_hook_payload(core, decoded)
        return 200, b'{"accepted":1}'

    monkeypatch.setattr(ipc_fb, "is_pid_alive", lambda pid: True)
    monkeypatch.setattr(ipc_fb, "loopback_http_request", _fake_http)
    monkeypatch.setattr(
        "collector._win_codex_liveness.capture_codex_host_lease",
        lambda source: (4242, "13378999999") if "codex" in str(source) else None,
    )

    ok = ipc_fb.deliver_hook_via_ipc(
        {"hook_event_name": "UserPromptSubmit", "session_id": "sbx-1", "cwd": "/repo", "prompt": "Sandbox run"},
        "codex_cli", state_path, observed_state=st,
    )
    assert ok is True
    assert "hook_host_leases" in captured_payloads[0]
    run_id = next(iter(captured_payloads[0]["hook_host_leases"].keys()))
    assert captured_payloads[0]["hook_host_leases"][run_id] == [4242, "13378999999"]

    outbox_file = profile_outbox_path(profiles_root, prof_id)
    with Outbox(outbox_file, producer_id="desktop-collector") as queue:
        assert has_lease_table(queue.db)
        assert load_host_leases(queue.db) == {run_id: (4242, "13378999999")}

    # Invalid lease bounds/types must be rejected by ingest_sandbox_hook_payload
    base_payload = dict(captured_payloads[0], events=[], hook_sessions=[])
    for bad_leases in (
        None,
        {run_id: [0, "123"]},
        {run_id: [0x100000000, "123"]},
        {run_id: [True, "123"]},
        {run_id: [4242, "123abc"]},
        {run_id: [4242, ""]},
        {run_id: [4242, 12345]},
        {"../bad-id": [4242, "123"]},
    ):
        with pytest.raises(ValueError):
            ipc_fb.ingest_sandbox_hook_payload(core, {**base_payload, "hook_host_leases": bad_leases})

    # Delivering terminal event over sandbox IPC cleans up companion lease row
    assert ipc_fb.deliver_hook_via_ipc(
        {"hook_event_name": "SessionEnd", "session_id": "sbx-1", "cwd": "/repo"},
        "codex_cli", state_path, observed_state=st,
    ) is True
    with Outbox(outbox_file, producer_id="desktop-collector") as queue:
        assert load_host_leases(queue.db) == {}


def test_desktop_status_board_gentle_stale_hint_preserves_work_state():
    mirror = BoardMirror("prof-1")
    assert mirror._reducer._max_timeline == OUTBOX_MIRROR_TIMELINE_LIMIT == 4096
    t0 = datetime(2026, 12, 10, 8, 0, 0, tzinfo=timezone.utc)
    ts0 = "2026-12-10T08:00:00Z"
    mirror.observe_batch([
        _v1_event(1, "run.started", run_id="r-run", observed_at=ts0),
        _v1_event(2, "approval.requested", run_id="r-wait", observed_at=ts0, request_id="req-w"),
    ], profile_id="prof-1")
    core = SimpleNamespace(selected=SimpleNamespace(mode="remote", profile_id="prof-1", endpoint=""))

    # At 29m59s: neither running nor approval_requested shows the stale hint
    b_29m = build_board_summary(core, mirror, now=t0 + timedelta(seconds=1799))
    assert STALE_SILENCE_HINT_ZH not in b_29m["running_items"][0]["summary"]
    assert STALE_SILENCE_HINT_ZH not in b_29m["attention_items"][0]["summary"]

    # At 30m00s: running gets gentle hint while work_state remains 'running'; approval (< 2h) still clean
    b_30m = build_board_summary(core, mirror, now=t0 + timedelta(seconds=1800))
    assert STALE_SILENCE_HINT_ZH in b_30m["running_items"][0]["summary"]
    assert b_30m["running_items"][0]["work_state"] == "running"
    assert STALE_SILENCE_HINT_ZH not in b_30m["attention_items"][0]["summary"]

    # At 2h00m: approval_requested gets gentle hint while work_state remains 'approval_requested'
    b_2h = build_board_summary(core, mirror, now=t0 + timedelta(seconds=7200))
    assert STALE_SILENCE_HINT_ZH in b_2h["attention_items"][0]["summary"]
    assert b_2h["attention_items"][0]["work_state"] == "approval_requested"


def test_f05_reducer_timeline_cap_cursor_snapshot_parity_and_relay_recovery(tmp_path):
    unlimited = Reducer(authority_id="auth-test")
    zero_tl = Reducer(authority_id="auth-test", max_timeline_entries=0)
    ring_tl = Reducer(authority_id="auth-test", max_timeline_entries=4096)

    total = 4120
    for seq in range(1, total + 1):
        ev = _v1_event(
            seq,
            "tool.started" if seq % 2 else "tool.finished",
            run_id=f"run-{seq % 5}",
            observed_at=f"2026-12-10T10:{(seq // 60) % 60:02d}:{seq % 60:02d}Z",
        )
        r_u = unlimited.apply_event(ev)
        r_z = zero_tl.apply_event(ev)
        r_b = ring_tl.apply_event(ev)
        assert r_u.cursor_seq == r_z.cursor_seq == r_b.cursor_seq == seq

    # Duplicate event_id must return original cursor without advancing cursor_seq
    dup = _v1_event(1, "tool.started", run_id="run-1", observed_at="2026-12-10T10:00:01Z")
    assert zero_tl.apply_event(dup).cursor_seq == 1
    assert zero_tl.cursor_seq == unlimited.cursor_seq == ring_tl.cursor_seq == total
    assert zero_tl.timeline == []
    assert len(ring_tl.timeline) == 4096
    assert ring_tl.timeline[0]["cursor_seq"] == total - 4096 + 1
    assert ring_tl.timeline[-1]["cursor_seq"] == total

    now_iso = "2026-12-10T12:00:00Z"
    assert zero_tl.build_snapshot(now_iso) == unlimited.build_snapshot(now_iso) == ring_tl.build_snapshot(now_iso)

    # Verify production Relay runs with max_timeline_entries=0 and passes _recover_locked()
    async def _check_relay():
        store = EventStore(tmp_path / "relay.sqlite")
        relay = Relay(store, normal_seconds=60.0, stale_seconds=90)
        try:
            assert relay.reducer.timeline == []
            batch = [_v1_event(i, "run.started", run_id=f"r-{i}") for i in range(1, 6)]
            await relay.ingest(batch, received_at=now_iso)
            assert relay.reducer.timeline == []
            assert relay.reducer.cursor_seq == 5
            snap = await relay.snapshot()
            assert snap["cursor_seq"] == 5
            page = await relay.history(after_cursor=2, limit=10)
            assert [row["cursor_seq"] for row in page["events"]] == [3, 4, 5]

            # Force recovery rebuild and verify restored.cursor_seq == durable_cursor
            relay._needs_recovery = True
            relay._recover_locked()
            assert relay.reducer.timeline == []
            assert relay.reducer.cursor_seq == 5
        finally:
            await relay.close()
            store.close()

    asyncio.run(_check_relay())


def test_candidate_a_raw_hook_ingest_survives_sqlite_rowid_reuse(tmp_path):
    data_dir = tmp_path / "data"
    profiles_root = data_dir / "profiles"
    state_path = data_dir / "runtime-state.json"
    mapping_path = data_dir / "mapping.json"
    prof_id = str(uuid4())
    data_dir.mkdir(parents=True)
    mapping_path.write_text(json.dumps({"alias_salt": "raw-salt", "projects": []}), encoding="utf-8")
    st = SimpleNamespace(
        collection_enabled=True, active_profile_id=prof_id, generation=1,
        core_pid=12345, launch_id="launch-raw", profiles_root=str(profiles_root), mapping_path=str(mapping_path),
    )
    mirror = BoardMirror(prof_id)
    core = SimpleNamespace(
        monitoring=True,
        settings={"lan_profile_id": prof_id},
        controller=SimpleNamespace(state_path=state_path, state=st),
        _board_mirror=mirror,
        authorization_gate=None,
    )

    outbox_file = profile_outbox_path(profiles_root, prof_id)
    outbox_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    sqlite_max_rowid = (1 << 63) - 1
    seed_ev = _v1_event(1, "run.started", run_id="seed-run")
    with Outbox(outbox_file, producer_id="desktop-collector") as queue:
        with queue.transaction():
            queue.db.execute(
                "INSERT INTO queue(position,id,evictable,body,validated_v1,wait_applied) VALUES(?,?,?,?,1,0)",
                (sqlite_max_rowid, seed_ev["event_id"], 1, json.dumps(seed_ev, separators=(",", ":"))),
            )

    # Because position == SQLITE_MAX_ROWID already exists, SQLite's next auto-assigned rowid wraps around
    # to a small positive integer (< prev_max). Set-difference capture must still mirror the new event!
    res = ipc_fb.ingest_raw_hook_record(core, {
        "source": "codex_cli",
        "record": {"hook_event_name": "UserPromptSubmit", "session_id": "wrap-sess", "cwd": "/repo", "prompt": "Hi"},
    })
    assert res == {"accepted": 1, "monitoring": True}
    with Outbox(outbox_file, producer_id="desktop-collector") as queue:
        rows = queue.db.execute("SELECT position, id FROM queue ORDER BY position").fetchall()
        assert len(rows) == 2
        assert rows[0][0] < sqlite_max_rowid  # Confirmed rowid wraparound (< prev_max)!

    snap = mirror.resolve_snapshot(SimpleNamespace(selected=SimpleNamespace(mode="remote", profile_id=prof_id)))
    assert snap is not None
    assert len(snap["runs"]) == 1
