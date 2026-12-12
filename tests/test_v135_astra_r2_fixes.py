"""Regression tests for Codex Astra 6.3 R2 & R3 signoff findings (R2-01, R2-02, R2-05, R3-01, R3-02, R3-03)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from collector._win_codex_liveness import load_host_leases, observe_record_with_lease
from collector.hook_cli import observe_record
from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor
from collector.telemetry_loop import TelemetryLoop
from desktop_runtime import _hook_ipc_fallback as ipc_fb
from desktop_runtime._status_board import BoardMirror
from desktop_runtime.control_gate import ApprovalGate, ControlGateError
from shared.protocol.control import utc_now_iso


def _build_codex_ipc_event(
    *,
    session_id: str,
    hook_event_name: str,
    observed_at: str,
    producer_epoch: str,
    redactor: Redactor,
    preload_from: Path | None = None,
    extra: dict | None = None,
) -> tuple[dict, list[dict]]:
    with Outbox(
        ":memory:", producer_id="desktop-collector", defer_terminal_waits=True, clock=lambda: observed_at,
    ) as mem_q:
        mem_q.epoch = producer_epoch
        if preload_from is not None and preload_from.is_file():
            ipc_fb._preload_readonly_hook_sessions(preload_from, mem_q)
        before = ipc_fb._dump_hook_sessions(mem_q)
        rec = {"hook_event_name": hook_event_name, "session_id": session_id, "cwd": "/repo", **(extra or {})}
        observe_record(rec, "codex_cli", redactor, mem_q, observed_at=observed_at)
        ev = json.loads(mem_q.db.execute("SELECT body FROM queue ORDER BY position DESC LIMIT 1").fetchone()[0])
        after = ipc_fb._dump_hook_sessions(mem_q)
        changed = [row for rid, row in after.items() if before.get(rid) != row]
    return ev, changed


def test_r2_01_late_out_of_order_same_turn_ipc_event_cannot_overwrite_or_backfill_live_lease(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    profiles_root = data_dir / "profiles"
    state_path = data_dir / "runtime-state.json"
    mapping_path = data_dir / "mapping.json"
    prof_id = str(uuid4())
    data_dir.mkdir(parents=True)
    mapping_cfg = {"alias_salt": "r2-01-salt", "projects": []}
    mapping_path.write_text(json.dumps(mapping_cfg), encoding="utf-8")
    redactor = Redactor(mapping_cfg)

    st = SimpleNamespace(
        collection_enabled=True, active_profile_id=prof_id, generation=1,
        core_pid=23456, launch_id="launch-r2-01", profiles_root=str(profiles_root), mapping_path=str(mapping_path),
    )
    core = SimpleNamespace(
        data_dir=data_dir,
        monitoring=True,
        settings={"lan_profile_id": prof_id},
        controller=SimpleNamespace(state_path=state_path, state=st),
        _board_mirror=BoardMirror(prof_id),
    )
    outbox_file = profile_outbox_path(profiles_root, prof_id)

    # 1. Newer event at 10:00:10Z from live host (42, "420") arrives first and establishes the turn
    ev_new, sess_new = _build_codex_ipc_event(
        session_id="sbx-ooo-1",
        hook_event_name="UserPromptSubmit",
        observed_at="2026-12-12T10:00:10Z",
        producer_epoch="epoch-live-host",
        redactor=redactor,
        extra={"prompt": "start turn"},
    )
    run_id = ev_new["payload"]["run_id"]
    turn_id = ev_new["payload"]["turn_id"]

    res_new = ipc_fb.ingest_sandbox_hook_payload(core, {
        "profile_id": prof_id, "generation": 1, "launch_id": "launch-r2-01",
        "events": [ev_new], "hook_sessions": sess_new, "hook_host_leases": {run_id: [42, "420"]},
    })
    assert res_new["accepted"] == 1

    # 2. First-time (unseen event_id) older event at 10:00:05Z in the SAME turn arrives late with dead lease (13, "130")
    ev_late, sess_late = _build_codex_ipc_event(
        session_id="sbx-ooo-1",
        hook_event_name="PreToolUse",
        observed_at="2026-12-12T10:00:05Z",
        producer_epoch="epoch-dead-host",
        redactor=redactor,
        preload_from=outbox_file,
        extra={"tool_name": "Bash"},
    )
    assert ev_late["event_id"] != ev_new["event_id"]
    assert ev_late["payload"]["run_id"] == run_id
    assert ev_late["payload"]["turn_id"] == turn_id

    res_late = ipc_fb.ingest_sandbox_hook_payload(core, {
        "profile_id": prof_id, "generation": 1, "launch_id": "launch-r2-01",
        "events": [ev_late], "hook_sessions": sess_late, "hook_host_leases": {run_id: [13, "130"]},
    })
    assert res_late["accepted"] == 1

    t_scan = datetime(2026, 12, 12, 10, 1, 15, tzinfo=timezone.utc).timestamp()
    with Outbox(outbox_file, producer_id="desktop-collector") as q:
        assert q.open_codex_sessions()[run_id]["last_seen_at"] == "2026-12-12T10:00:10Z"
        assert load_host_leases(q.db, include_turn=True) == {run_id: (42, "420", turn_id)}
        probes = {(13, "130"): False, (42, "420"): True}
        loop = TelemetryLoop(
            liveness_probe=lambda: None,
            win_instance_probe=lambda pid, sk: probes[(pid, sk)],
            clock=lambda: t_scan,
        )
        assert loop.sweep_stale_codex(q, 100.0) == []
        assert run_id in q.open_codex_sessions()

    # 3. Sub-case: newer event at 10:00:20Z starts an unleased session, late 10:00:15Z event must NOT backfill dead lease
    ev_unleased, sess_unleased = _build_codex_ipc_event(
        session_id="sbx-ooo-2",
        hook_event_name="UserPromptSubmit",
        observed_at="2026-12-12T10:00:20Z",
        producer_epoch="epoch-unleased",
        redactor=redactor,
        extra={"prompt": "unleased turn"},
    )
    run2 = ev_unleased["payload"]["run_id"]
    assert ipc_fb.ingest_sandbox_hook_payload(core, {
        "profile_id": prof_id, "generation": 1, "launch_id": "launch-r2-01",
        "events": [ev_unleased], "hook_sessions": sess_unleased,
    })["accepted"] == 1

    ev_late2, sess_late2 = _build_codex_ipc_event(
        session_id="sbx-ooo-2",
        hook_event_name="PreToolUse",
        observed_at="2026-12-12T10:00:15Z",
        producer_epoch="epoch-old-dead",
        redactor=redactor,
        preload_from=outbox_file,
        extra={"tool_name": "Bash"},
    )
    assert ipc_fb.ingest_sandbox_hook_payload(core, {
        "profile_id": prof_id, "generation": 1, "launch_id": "launch-r2-01",
        "events": [ev_late2], "hook_sessions": sess_late2, "hook_host_leases": {run2: [13, "130"]},
    })["accepted"] == 1

    with Outbox(outbox_file, producer_id="desktop-collector") as q:
        assert run2 not in load_host_leases(q.db)


def test_r2_02_concurrent_interleaved_direct_codex_hooks_never_cross_pollinate_host_leases(
    tmp_path: Path,
) -> None:
    redactor = Redactor({"alias_salt": "r2-02-salt", "projects": []})
    t0 = datetime(2026, 12, 12, 11, 0, 0, tzinfo=timezone.utc)
    iso0 = t0.isoformat().replace("+00:00", "Z")
    db_path = tmp_path / "shared-outbox.sqlite"

    # Deterministic interleaving reproducing the exact pre-tx / post-tx race window across two independent CLI processes:
    # While Host A (dead-to-be lease 13/"130") is inside `observe_record_with_lease`, Host B (live lease 42/"420")
    # commits its own session on a separate SQLite connection before Host A writes its session & lease.
    with Outbox(db_path, producer_id="cli-host-a", clock=lambda: iso0) as queue_a:
        def interleaved_observe_a(rec, src, red, q):
            with Outbox(db_path, producer_id="cli-host-b", clock=lambda: iso0) as queue_b:
                observe_record_with_lease(
                    observe_record,
                    {"hook_event_name": "UserPromptSubmit", "session_id": "sess-host-b", "cwd": "/repo", "prompt": "B"},
                    "codex_cli", redactor, queue_b, lease=(42, "420"),
                )
            return observe_record(rec, src, red, q)

        observe_record_with_lease(
            interleaved_observe_a,
            {"hook_event_name": "UserPromptSubmit", "session_id": "sess-host-a", "cwd": "/repo", "prompt": "A"},
            "codex_cli", redactor, queue_a, lease=(13, "130"),
        )

    with Outbox(db_path, producer_id="verifier", clock=lambda: iso0) as q:
        open_map = q.open_codex_sessions()
        by_sid = {info["raw_session_id"]: rid for rid, info in open_map.items()}
        run_a, run_b = by_sid["sess-host-a"], by_sid["sess-host-b"]
        leases = load_host_leases(q.db)
        assert leases == {
            run_a: (13, "130"),
            run_b: (42, "420"),
        }

        # When Host A dies and Host B stays alive, ONLY Host A is cancelled!
        probes = {(13, "130"): False, (42, "420"): True}
        loop = TelemetryLoop(
            liveness_probe=lambda: None,
            win_instance_probe=lambda pid, sk: probes[(pid, sk)],
            clock=lambda: (t0 + timedelta(seconds=120)).timestamp(),
        )
        emitted = loop.sweep_stale_codex(q, 100.0)
        assert len(emitted) == 1
        assert emitted[0]["event_type"] == "run.cancelled"
        assert emitted[0]["payload"]["run_id"] == run_a
        assert set(q.open_codex_sessions().keys()) == {run_b}


def test_r2_05_submit_command_on_opted_out_pending_without_active_waiter_notifies_subscribers(
    tmp_path: Path,
) -> None:
    opted_out = False
    gate = ApprovalGate(
        tmp_path / "gate", enabled=True,
        source_blocked=lambda src: opted_out and src == "codebuddy",
    )
    gate.register_client("ws-1", "phone-1", "control")

    now_ts = time.time()
    action = {
        "action_id": "act-no-waiter",
        "run_id": "run-no-waiter",
        "request_id": "req-no-waiter",
        "source": "codebuddy",
        "action_kind": "approval",
        "title": "Approve Bash",
        "created_at": utc_now_iso(now_ts),
        "expires_at": utc_now_iso(now_ts + 90.0),
        "can_fallback_local": True,
    }
    adm = gate.admit_and_register(action, bind=True)
    assert adm["admitted"] is True
    assert len(gate.project_state_for_device("control")["pending_actions"]) == 1

    notifications = []
    gate.subscribe_state_change(lambda: notifications.append(1))
    opted_out = True

    with pytest.raises(ControlGateError) as exc_info:
        gate.submit_command(
            {
                "command_id": "cmd-opted-out",
                "action_id": "act-no-waiter",
                "kind": "approve",
                "expected_created_at": action["created_at"],
            },
            phone_id="phone-1",
            device_scope="control",
        )
    assert exc_info.value.status_code == 409
    assert exc_info.value.error_code == "ALREADY_RESOLVED"
    assert exc_info.value.command is not None
    assert exc_info.value.command["reason"] == "agent_opted_out"
    assert gate.project_state_for_device("control")["pending_actions"] == []
    assert len(notifications) >= 1


def test_r3_02_legacy_three_column_lease_table_no_lease_hook_does_not_rollback_observation(
    tmp_path: Path,
) -> None:
    redactor = Redactor({"alias_salt": "r3-02-salt", "projects": []})
    clock = ["2026-12-12T12:00:00Z"]
    db_path = tmp_path / "legacy-3col.sqlite"

    with Outbox(db_path, producer_id="desktop-collector", clock=lambda: clock[0]) as q:
        with q.transaction():
            q.db.execute(
                "CREATE TABLE hook_host_leases (run TEXT PRIMARY KEY, host_pid INTEGER NOT NULL, "
                "host_start_key TEXT NOT NULL) WITHOUT ROWID"
            )
        # First Codex hook with lease=None against an existing 3-column legacy table must succeed without OperationalError
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "UserPromptSubmit", "session_id": "leg-r3-1", "cwd": "/repo", "prompt": "start"},
            "codex_cli", redactor, q, lease=None,
        )
        open_map = q.open_codex_sessions()
        assert len(open_map) == 1
        run_id = next(iter(open_map))

        # Pre-populate a legacy 3-column row for this run_id, then send another unleased hook advancing last_active_at
        with q.transaction():
            q.db.execute("INSERT INTO hook_host_leases(run, host_pid, host_start_key) VALUES (?, ?, ?)", (run_id, 777, "888"))
        clock[0] = "2026-12-12T12:00:10Z"
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "PreToolUse", "session_id": "leg-r3-1", "cwd": "/repo", "tool_name": "Bash"},
            "codex_cli", redactor, q, lease=None,
        )
        assert q.open_codex_sessions()[run_id]["last_seen_at"] == "2026-12-12T12:00:10Z"
        assert q.db.execute("SELECT COUNT(*) FROM hook_host_leases WHERE run = ?", (run_id,)).fetchone()[0] == 0
        queued = q.db.execute("SELECT COUNT(*) FROM queue").fetchone()[0]
        assert queued == 2


def test_r3_03_sweep_stale_codex_aborts_cancel_when_same_turn_rebinds_to_live_host_during_probe(
    tmp_path: Path,
) -> None:
    redactor = Redactor({"alias_salt": "r3-03-salt", "projects": []})
    db_path = tmp_path / "toctou.sqlite"
    clock = ["2026-12-12T13:00:00Z"]

    with Outbox(db_path, producer_id="cli-1", clock=lambda: clock[0]) as q:
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "UserPromptSubmit", "session_id": "toctou-s1", "cwd": "/repo", "prompt": "run"},
            "codex_cli", redactor, q, lease=(13, "130"),
        )
        run_id = next(iter(q.open_codex_sessions()))
        turn_id = q.open_codex_sessions()[run_id]["turn_id"]

        # During the probe callback of dead host (13, "130"), another writer rebinds the SAME turn to live host (42, "420")
        # at 13:00:10Z (which is still older than the 13:01:30Z - 45s = 13:00:45Z cutoff!).
        def _probe_with_concurrent_rebind(pid: int, sk: str) -> bool:
            if (pid, sk) == (13, "130"):
                with Outbox(db_path, producer_id="cli-2", clock=lambda: "2026-12-12T13:00:10Z") as q2:
                    observe_record_with_lease(
                        observe_record,
                        {"hook_event_name": "PreToolUse", "session_id": "toctou-s1", "cwd": "/repo", "tool_name": "Bash"},
                        "codex_cli", redactor, q2, lease=(42, "420"),
                    )
                return False
            return True

        scan_ts = datetime(2026, 12, 12, 13, 1, 30, tzinfo=timezone.utc).timestamp()
        loop = TelemetryLoop(
            liveness_probe=lambda: None,
            win_instance_probe=_probe_with_concurrent_rebind,
            clock=lambda: scan_ts,
        )
        assert loop.sweep_stale_codex(q, 100.0) == []
        assert run_id in q.open_codex_sessions()
        assert load_host_leases(q.db, include_turn=True) == {run_id: (42, "420", turn_id)}


def test_r3_01_same_stream_higher_seq_non_advancing_timestamp_cannot_overwrite_lease_but_can_backfill_empty(
    tmp_path: Path,
) -> None:
    mapping_cfg = {"alias_salt": "r3-01-salt", "projects": []}
    redactor = Redactor(mapping_cfg)

    # Part A: Direct Outbox path reusing the SAME Outbox instance (same producer_id + producer_epoch, increasing seq)
    clock = ["2026-12-12T14:00:10Z"]
    with Outbox(tmp_path / "direct-same-stream.sqlite", producer_id="desktop-collector", clock=lambda: clock[0]) as q:
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "UserPromptSubmit", "session_id": "dir-1", "cwd": "/repo", "prompt": "t1"},
            "codex_cli", redactor, q, lease=(42, "420"),
        )
        run1 = next(iter(q.open_codex_sessions()))

        # Higher seq on the same stream, but regressed/equal timestamps -> must NOT overwrite (42, "420")
        for non_adv_ts in ("2026-12-12T14:00:08Z", "2026-12-12T14:00:10Z"):
            clock[0] = non_adv_ts
            observe_record_with_lease(
                observe_record,
                {"hook_event_name": "PreToolUse", "session_id": "dir-1", "cwd": "/repo", "tool_name": "Bash"},
                "codex_cli", redactor, q, lease=(13, "130"),
            )
        assert load_host_leases(q.db)[run1] == (42, "420")

        # Empty lease on a second session CAN still be backfilled via INSERT OR IGNORE at equal timestamp
        clock[0] = "2026-12-12T14:00:20Z"
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "UserPromptSubmit", "session_id": "dir-2", "cwd": "/repo", "prompt": "t1"},
            "codex_cli", redactor, q, lease=None,
        )
        by_sid = {info["raw_session_id"]: rid for rid, info in q.open_codex_sessions().items()}
        run2 = by_sid["dir-2"]
        assert run2 not in load_host_leases(q.db)
        observe_record_with_lease(
            observe_record,
            {"hook_event_name": "PreToolUse", "session_id": "dir-2", "cwd": "/repo", "tool_name": "Bash"},
            "codex_cli", redactor, q, lease=(55, "550"),
        )
        assert load_host_leases(q.db)[run2] == (55, "550")

    # Part B: Sandbox IPC path on the SAME producer_epoch with higher seq
    data_dir = tmp_path / "ipc-data"
    profiles_root = data_dir / "profiles"
    state_path = data_dir / "runtime-state.json"
    mapping_path = data_dir / "mapping.json"
    prof_id = str(uuid4())
    data_dir.mkdir(parents=True)
    mapping_path.write_text(json.dumps(mapping_cfg), encoding="utf-8")
    st = SimpleNamespace(
        collection_enabled=True, active_profile_id=prof_id, generation=1,
        core_pid=34567, launch_id="launch-r3-01", profiles_root=str(profiles_root), mapping_path=str(mapping_path),
    )
    core = SimpleNamespace(
        data_dir=data_dir, monitoring=True, settings={"lan_profile_id": prof_id},
        controller=SimpleNamespace(state_path=state_path, state=st), _board_mirror=BoardMirror(prof_id),
    )
    outbox_file = profile_outbox_path(profiles_root, prof_id)

    ev1, sess1 = _build_codex_ipc_event(
        session_id="ipc-ss-1", hook_event_name="UserPromptSubmit",
        observed_at="2026-12-12T14:10:10Z", producer_epoch="same-epoch", redactor=redactor, extra={"prompt": "go"},
    )
    ipc_run1 = ev1["payload"]["run_id"]
    assert ipc_fb.ingest_sandbox_hook_payload(core, {
        "profile_id": prof_id, "generation": 1, "launch_id": "launch-r3-01",
        "events": [ev1], "hook_sessions": sess1, "hook_host_leases": {ipc_run1: [42, "420"]},
    })["accepted"] == 1

    ev2, sess2 = _build_codex_ipc_event(
        session_id="ipc-ss-1", hook_event_name="PreToolUse",
        observed_at="2026-12-12T14:10:08Z", producer_epoch="same-epoch", redactor=redactor,
        preload_from=outbox_file, extra={"tool_name": "Bash"},
    )
    ev2 = {**ev2, "seq": ev1["seq"] + 1}
    assert ev2["payload"]["turn_id"] == ev1["payload"]["turn_id"]
    assert ipc_fb.ingest_sandbox_hook_payload(core, {
        "profile_id": prof_id, "generation": 1, "launch_id": "launch-r3-01",
        "events": [ev2], "hook_sessions": sess2, "hook_host_leases": {ipc_run1: [13, "130"]},
    })["accepted"] == 1

    # Unleased ipc-ss-2 backfills via INSERT OR IGNORE on same-stream higher seq + equal timestamp
    ev3, sess3 = _build_codex_ipc_event(
        session_id="ipc-ss-2", hook_event_name="UserPromptSubmit",
        observed_at="2026-12-12T14:10:30Z", producer_epoch="same-epoch-2", redactor=redactor, extra={"prompt": "go"},
    )
    ipc_run2 = ev3["payload"]["run_id"]
    assert ipc_fb.ingest_sandbox_hook_payload(core, {
        "profile_id": prof_id, "generation": 1, "launch_id": "launch-r3-01",
        "events": [ev3], "hook_sessions": sess3,
    })["accepted"] == 1

    ev4, sess4 = _build_codex_ipc_event(
        session_id="ipc-ss-2", hook_event_name="PreToolUse",
        observed_at="2026-12-12T14:10:30Z", producer_epoch="same-epoch-2", redactor=redactor,
        preload_from=outbox_file, extra={"tool_name": "Bash"},
    )
    ev4 = {**ev4, "seq": ev3["seq"] + 1}
    assert ev4["payload"]["turn_id"] == ev3["payload"]["turn_id"]
    assert ipc_fb.ingest_sandbox_hook_payload(core, {
        "profile_id": prof_id, "generation": 1, "launch_id": "launch-r3-01",
        "events": [ev4], "hook_sessions": sess4, "hook_host_leases": {ipc_run2: [66, "660"]},
    })["accepted"] == 1

    with Outbox(outbox_file, producer_id="desktop-collector") as q:
        assert load_host_leases(q.db) == {
            ipc_run1: (42, "420"),
            ipc_run2: (66, "660"),
        }
