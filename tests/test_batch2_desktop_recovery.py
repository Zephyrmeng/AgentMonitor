"""Batch 2 regressions across DesktopCore restarts and delivery boundaries."""
import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from collector._hook_waits import WaitContext, requested_hints, waiting_state
from collector.adapters import claude_hook, kimi_hook
from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor
from collector.telemetry_loop import TelemetryLoop
from desktop_runtime._hook_ipc_fallback import (
    _dump_hook_sessions, _preload_readonly_hook_sessions, ingest_raw_hook_record, ingest_sandbox_hook_payload,
)
from desktop_runtime._status_board import build_board_summary
from desktop_runtime.profiles import Profile
from shared.protocol import Reducer
from test_desktop_core_ipc import _core, _running, _until
from test_status_board_dismiss import _event


def _route(core):
    state = core.controller.state
    return {"profile_id": state.active_profile_id, "launch_id": state.launch_id, "generation": state.generation}


def test_sandbox_route_requires_all_fields_after_restart_at_same_generation(tmp_path):
    async def exercise():
        core = _core(tmp_path)
        async with _running(core):
            await core.monitor_start()
            previous = {**_route(core), "events": []}
        core = _core(tmp_path)
        async with _running(core) as (ipc, _):
            await core.monitor_start()
            current = {**_route(core), "events": []}
            assert current["generation"] == previous["generation"]
            assert current["profile_id"] == previous["profile_id"] and current["launch_id"] != previous["launch_id"]
            for key in ("launch_id", "generation", "profile_id"):
                assert (await ipc.post("hooks/ingest", json={k: v for k, v in previous.items() if k != key})).status_code == 400
            assert (await ipc.post("hooks/ingest", json=previous)).status_code == 409
            assert (await ipc.post("hooks/ingest", json=current)).status_code == 200
    asyncio.run(exercise())


@pytest.fixture
def sandbox_route(tmp_path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    state = SimpleNamespace(active_profile_id=str(uuid4()), launch_id=str(uuid4()), generation=1,
                            mapping_path=mapping, profiles_root=tmp_path, collection_enabled=True)
    core = SimpleNamespace(monitoring=True, controller=SimpleNamespace(state=state, state_path=tmp_path / "state"))
    path = profile_outbox_path(tmp_path, state.active_profile_id)
    path.parent.mkdir(parents=True)
    with Outbox(path, clock=lambda: "2026-12-01T10:00:00Z") as host:
        yield core, host


def _sandbox_submission(core, ident, kind="turn.started", *, turn="A", at="2026-12-01T09:00:00Z", request=None):
    with Outbox(":memory:", clock=lambda: at) as sandbox:
        event = sandbox.observe_hook(ident, kind, turn=turn, request=request)
        return {**_route(core), "events": [event], "hook_sessions": list(_dump_hook_sessions(sandbox).values())}


@pytest.mark.parametrize(("terminal", "state"), [
    ("turn.ended", "turn_ended"), ("run.completed", "completed"),
    ("run.failed", "failed"), ("run.cancelled", "cancelled"),
])
def test_late_sandbox_start_and_duplicate_preserve_terminal_through_liveness(sandbox_route, tmp_path, terminal, state):
    core, host = sandbox_route
    ident = Redactor().independent("claude_code", "closed", None)
    submission = _sandbox_submission(core, ident)
    host.observe_hook(ident, terminal, turn="A", raw_session_id="host-session")
    before = _dump_hook_sessions(host)[ident["run_id"]]
    assert before["state"] == state and before["closed"]

    ingest_sandbox_hook_payload(core, submission)
    ingest_sandbox_hook_payload(core, submission)
    event_id = submission["events"][0]["event_id"]
    assert host.db.execute("SELECT count(*) FROM queue WHERE id=?", (event_id,)).fetchone() == (1,)
    # The same sweep must cancel a genuinely abandoned run and leave the closed run alone.
    orphan = Redactor().independent("claude_code", "orphan", None)
    host.observe_hook(orphan, "turn.started")
    now = datetime(2026, 12, 1, 10, 15, tzinfo=timezone.utc)
    loop = TelemetryLoop(clock=now.timestamp, process_probe=set, state_dir=tmp_path)
    emitted = loop.sweep_stale_codex(host, now_monotonic=0)
    assert [(e["payload"]["run_id"], e["event_type"]) for e in emitted] == [(orphan["run_id"], "run.cancelled")]
    assert _dump_hook_sessions(host)[ident["run_id"]] == before


def test_same_turn_terminal_snapshots_merge_by_instant(sandbox_route):
    core, host = sandbox_route
    ident = Redactor().independent("claude_code", "failed", None)
    host.observe_hook(ident, "run.failed", turn="A")
    submission = _sandbox_submission(core, ident, "turn.ended")
    row = submission["hook_sessions"][0]
    row["last_active_at"] = "2026-12-01T11:00:00+02:00"  # 09:00 UTC, before the host failure.
    ingest_sandbox_hook_payload(core, submission)
    session = _dump_hook_sessions(host)[ident["run_id"]]
    assert (session["closed"], session["state"], session["last_active_at"]) == (True, "failed", "2026-12-01T10:00:00Z")

    later = _sandbox_submission(core, ident, "run.completed", at="2026-12-01T10:05:00Z")
    ingest_sandbox_hook_payload(core, later)
    session = _dump_hook_sessions(host)[ident["run_id"]]
    assert (session["closed"], session["state"], session["last_active_at"]) == (True, "completed", "2026-12-01T10:05:00Z")


@pytest.mark.parametrize(("kind", "expected", "at"), [
    ("approval.requested", "approval_requested", "2026-12-01T10:00:05Z"),
    ("reply.requested", "awaiting_reply", "2026-12-01T10:00:05Z"),
    ("run.idle", "idle", "2026-12-01T09:00:00Z"),
])
def test_sandbox_activity_preserves_host_wait_facts_and_newer_open_state(sandbox_route, kind, expected, at):
    core, host = sandbox_route
    ident = Redactor().independent("claude_code", "active", None)
    event = host.observe_hook(ident, kind, turn="A", wait_context=WaitContext((), None))
    submission = _sandbox_submission(core, ident, kind="tool.started", at=at)
    assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
    session = host.open_hook_sessions()[ident["run_id"]]
    assert session["work_state"] == expected
    assert session["last_seen_at"] == max(at, event["observed_at"])


def test_new_sandbox_turn_reopens_with_frozen_identity_and_raw_session(sandbox_route):
    core, host = sandbox_route
    ident = Redactor().independent("claude_code", "closed", None)
    host.observe_hook(ident, "turn.ended", turn="A", raw_session_id="host-session")
    frozen = host.frozen_identity(ident["run_id"])
    submission = _sandbox_submission(core, {**ident, "project_id": "other"}, turn="B", at="2026-12-01T10:00:10Z")
    assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
    session = host.open_hook_sessions()[ident["run_id"]]
    assert (session["turn_id"], session["work_state"], session["identity"], session["raw_session_id"]) == (
        "B", "running", frozen, "host-session")


@pytest.mark.parametrize("replay", [True, False], ids=["replayed-start", "delayed-first-start"])
def test_sandbox_start_cannot_restore_superseded_turn(sandbox_route, replay):
    core, host = sandbox_route
    ident = Redactor().independent("claude_code", "reordered", None)
    first = _sandbox_submission(core, ident)
    if replay:
        assert ingest_sandbox_hook_payload(core, first)["accepted"] == 1
    # Equal clocks isolate duplicate detection. A delayed first delivery needs the clock guard.
    at = first["events"][0]["observed_at"] if replay else "2026-12-01T09:00:10Z"
    second = _sandbox_submission(core, ident, turn="B", at=at)
    assert ingest_sandbox_hook_payload(core, second)["accepted"] == 1
    before = _dump_hook_sessions(host)[ident["run_id"]]
    assert before["turn"] == "B"
    assert ingest_sandbox_hook_payload(core, first)["accepted"] == 1
    assert _dump_hook_sessions(host)[ident["run_id"]] == before


@pytest.mark.parametrize("direct", [False, True], ids=["sandbox", "direct"])
def test_acknowledged_start_cannot_restore_equal_timestamp_turn(sandbox_route, direct):
    core, host = sandbox_route
    ident = Redactor().independent("claude_code", "acked-start", None)
    submissions = []
    for turn in ("A", "B"):
        if direct:
            event = host.observe_hook(ident, "turn.started", turn=turn)
            submission = {**_route(core), "events": [event], "hook_sessions": list(_dump_hook_sessions(host).values())}
        else:
            submission = _sandbox_submission(core, ident, turn=turn)
            assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
        submissions.append(submission)
    first, second = submissions
    assert first["events"][0]["observed_at"] == second["events"][0]["observed_at"]
    event_id = first["events"][0]["event_id"]
    host.acknowledge(event_id)
    assert host.db.execute("SELECT 1 FROM queue WHERE id=?", (event_id,)).fetchone() is None
    current = _dump_hook_sessions(host)[ident["run_id"]]
    assert current["turn"] == "B"
    assert ingest_sandbox_hook_payload(core, first)["accepted"] == 1
    assert _dump_hook_sessions(host)[ident["run_id"]] == current


def _submit_adapter_hook(core, adapter, name, at, **fields):
    state = core.controller.state
    path = profile_outbox_path(state.profiles_root, state.active_profile_id)
    with Outbox(":memory:", clock=lambda: at) as sandbox:
        _preload_readonly_hook_sessions(path, sandbox)
        record = {"session_id": "hooks", "turn_id": "A", "hook_event_name": name, **fields}
        event = adapter.observe(record, Redactor(), sandbox)
        data = {**_route(core), "events": [event], "hook_sessions": list(_dump_hook_sessions(sandbox).values()),
                "hook_wait_hints": requested_hints(sandbox.db, [event])}
    assert ingest_sandbox_hook_payload(core, data)["accepted"] == 1
    return data


@pytest.mark.parametrize("replay", [True, False], ids=["acknowledged-replay", "older-first-delivery"])
def test_direct_kimi_start_preserves_newer_ipc_turn(sandbox_route, replay):
    core, host = sandbox_route
    at = "2026-12-01T10:00:00Z"
    if replay:
        first = _submit_adapter_hook(core, kimi_hook, "TurnStarted", at)
    second = _submit_adapter_hook(core, kimi_hook, "TurnStarted", at if replay else "2026-12-01T10:00:01Z", turn_id="B")
    run = second["events"][0]["payload"]["run_id"]
    current = _dump_hook_sessions(host)[run]
    assert current["turn"] == second["events"][0]["payload"]["turn_id"]
    if replay:
        event_id = first["events"][0]["event_id"]
        host.acknowledge(event_id)
        assert host.db.execute("SELECT 1 FROM queue WHERE id=?", (event_id,)).fetchone() is None
    else:
        host.db.execute("DELETE FROM hook_seen_turns")  # Simulate a pre-upgrade session.
    record = {"session_id": "hooks", "turn_id": "A", "hook_event_name": "TurnStarted"}
    assert kimi_hook.observe(record, Redactor(), host)["observed_at"] == at
    assert _dump_hook_sessions(host)[run] == current
    assert host.db.execute("SELECT 1 FROM hook_seen_turns WHERE run=? AND turn=?", (run, current["turn"])).fetchone()


def test_newest_admitted_start_in_batch_can_advance_turn(sandbox_route):
    core, host = sandbox_route
    ident = Redactor().independent("claude_code", "batched-starts", None)
    host.observe_hook(ident, "turn.started", turn="A")
    latest = "2026-12-01T10:00:10Z"
    submission = _sandbox_submission(core, ident, turn="B", at=latest)
    submission["events"].extend(_sandbox_submission(core, ident, turn="B")["events"])
    assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 2
    session = _dump_hook_sessions(host)[ident["run_id"]]
    assert (session["turn"], session["last_active_at"]) == ("B", latest)


@pytest.mark.parametrize("kind,resolution,other_kind,remaining", [
    ("approval.requested", "approval.resolved", "reply.requested", "awaiting_reply"),
    ("reply.requested", "reply.received", "approval.requested", "approval_requested"),
])
@pytest.mark.parametrize("other_wait", [False, True], ids=["last-wait", "another-wait"])
def test_older_sandbox_resolution_preserves_activity_and_remaining_waits(
    sandbox_route, kind, resolution, other_kind, remaining, other_wait,
):
    core, host = sandbox_route
    ident = Redactor().independent("claude_code", "waiting", None)
    ingest_sandbox_hook_payload(core, _sandbox_submission(core, ident, kind, request="first", at="2026-12-01T09:59:50Z"))
    if other_wait:
        ingest_sandbox_hook_payload(core, _sandbox_submission(core, ident, other_kind, request="second",
                                                             at="2026-12-01T09:59:51Z"))
    activity = host.observe_hook(ident, "tool.started", turn="A", wait_context=WaitContext((), None))
    before = _dump_hook_sessions(host)[ident["run_id"]]
    assert before["state"] in ("approval_requested", "awaiting_reply")
    submission = _sandbox_submission(core, ident, resolution, request="first", at="2026-12-01T09:59:55Z")
    assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
    session = _dump_hook_sessions(host)[ident["run_id"]]
    assert session["state"] == (remaining if other_wait else "running")
    assert session["last_active_at"] == activity["observed_at"]


@pytest.mark.parametrize("opened_kind,result_kind,fields,wait_state", [
    ("PermissionRequest", "ApprovalResolved", {"request_id": "first"}, "approval_requested"),
    ("Elicitation", "ElicitationResult", {}, "awaiting_reply"),
])
def test_claude_tool_only_replay_respects_settlement(sandbox_route, opened_kind, result_kind, fields, wait_state):
    core, host = sandbox_route

    def submit(name, seconds, **record):
        return _submit_adapter_hook(core, claude_hook, name, f"2026-12-01T09:00:{seconds}Z", **record)

    opened = submit(opened_kind, "00", **fields)["events"][0]["payload"]
    run, turn = opened["run_id"], opened["turn_id"]
    assert bool(opened["request_id"]) == bool(fields)
    activity = submit("PreToolUse", "10", tool_name="Bash")
    assert activity["hook_sessions"][0]["state"] == _dump_hook_sessions(host)[run]["state"] == wait_state
    submit(result_kind, "05", **fields)
    assert waiting_state(host.db, run, turn) is None
    session = _dump_hook_sessions(host)[run]
    assert (session["state"], session["last_active_at"]) == ("running", activity["events"][0]["observed_at"])
    assert ingest_sandbox_hook_payload(core, activity)["accepted"] == 1
    assert _dump_hook_sessions(host)[run] == session
    submit(opened_kind, "11", **({"request_id": "second"} if fields else {}))
    assert waiting_state(host.db, run, turn) == _dump_hook_sessions(host)[run]["state"] == wait_state


@pytest.mark.parametrize("direct", [True, False], ids=["direct-result", "ipc-result"])
def test_kimi_permission_result_then_ipc_tool_and_new_unkeyed_request(sandbox_route, direct):
    core, host = sandbox_route

    def submit(name, at, **fields):
        return _submit_adapter_hook(core, kimi_hook, name, at, **fields)["events"][0]["payload"]

    opened = submit("PermissionRequest", "2026-12-01T09:00:00Z", id="permission", request_id="other")
    run, turn = opened["run_id"], opened["turn_id"]
    assert _dump_hook_sessions(host)[run]["state"] == "approval_requested"
    if direct:
        record = {"session_id": "hooks", "turn_id": "A", "hook_event_name": "PermissionResult", "id": "permission"}
        result = kimi_hook.observe(record, Redactor(), host)["payload"]
    else:
        result = submit("PermissionResult", "2026-12-01T10:00:00Z", id="permission")
    assert result["request_id"] == opened["request_id"]
    assert _dump_hook_sessions(host)[run]["state"] == "running"
    submit("PreToolUse", "2026-12-01T10:00:01Z", tool_name="Bash")
    assert _dump_hook_sessions(host)[run]["state"] == "running"
    assert waiting_state(host.db, run, turn) is None
    assert submit("PermissionRequest", "2026-12-01T10:00:02Z")["request_id"] is None
    assert waiting_state(host.db, run, turn) == _dump_hook_sessions(host)[run]["state"] == "approval_requested"


def test_reply_settlement_preserves_unkeyed_approval(sandbox_route):
    core, host = sandbox_route
    ident = Redactor().independent("kimi_code", "mixed-waits", None)
    approval = _sandbox_submission(core, ident, "approval.requested", at="2026-12-01T09:00:10Z")
    reply = _sandbox_submission(core, ident, "reply.received", request="question", at="2026-12-01T09:00:05Z")
    for submission in (approval, reply, approval):
        ingest_sandbox_hook_payload(core, submission)
        assert _dump_hook_sessions(host)[ident["run_id"]]["state"] == "approval_requested"


@pytest.mark.parametrize("parallel", [False, True], ids=["last-permission", "another-permission"])
def test_kimi_keyed_permission_results_preserve_host_activity(sandbox_route, parallel):
    core, host = sandbox_route
    redactor = Redactor()

    def submit(name, key, at):
        record = {"hook_event_name": name, "session_id": "kimi-permissions", "turn_id": "1", "id": key}
        with Outbox(":memory:", clock=lambda: at) as sandbox:
            event = kimi_hook.observe(record, redactor, sandbox)
            submission = {**_route(core), "events": [event], "hook_sessions": list(_dump_hook_sessions(sandbox).values())}
        assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
        return event["payload"]

    opened = submit("PermissionRequest", "first", "2026-12-01T09:00:00Z")
    if parallel:
        submit("PermissionRequest", "second", "2026-12-01T09:00:01Z")
    run = opened["run_id"]
    activity_at = "2026-12-01T09:00:10Z"
    submit("PreToolUse", "tool-call", activity_at)
    assert _dump_hook_sessions(host)[run]["state"] == "approval_requested"
    submit("PermissionResult", "first", "2026-12-01T09:00:05Z")
    session = _dump_hook_sessions(host)[run]
    assert (session["state"], session["last_active_at"]) == (
        "approval_requested" if parallel else "running", activity_at)
    if parallel:
        submit("PermissionResult", "second", "2026-12-01T09:00:06Z")
        assert _dump_hook_sessions(host)[run]["state"] == "running"


def test_partial_admission_cannot_replace_closed_turn(sandbox_route):
    core, host = sandbox_route
    ident = Redactor().independent("claude_code", "closed", None)
    host.observe_hook(ident, "turn.ended", turn="A")
    before = _dump_hook_sessions(host)
    core.controller.state.mapping_path.write_text('{"max_queue_size": 2}', encoding="utf-8")
    submission = _sandbox_submission(core, ident, turn="B")
    assert host.enqueue(submission["events"][0])
    assert len(host.peek_batch(2)[0]) == 2  # Both queue slots are in flight.
    submission["events"] += _sandbox_submission(core, ident, "tool.started", turn="B")["events"]
    assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
    assert _dump_hook_sessions(host) == before


@pytest.mark.parametrize("first_source", ["passive", "hook"])
def test_sandbox_snapshot_import_uses_authoritative_ownership_for_event_and_session(tmp_path, first_source):

    async def exercise():
        core = _core(tmp_path)
        async with _running(core):
            await core.monitor_start()
            host = core.controller._sender.sender.outbox
            ident = Redactor().independent("deepseek_harness", "same-session", None)
            with Outbox(":memory:") as sandbox:
                # Sandbox creates a terminal with a newly mapped project. The passive
                # observation commits on the host after preparation and before import.
                mapped = {**ident, "project_id": "new-project", "worktree_id": "new-tree",
                          "task_id_confirmed": True, "task_id": "new-task", "task_title": "New mapped task"}
                end = sandbox.observe_hook(mapped, "turn.failed", turn="t")
                sessions = list(_dump_hook_sessions(sandbox).values())
                assert end["payload"]["task_title"] == "New mapped task"
                if first_source == "passive":
                    with Outbox(":memory:") as passive:
                        start = passive.observe_hook(ident, "turn.started", turn="t")
                    assert host.enqueue_passive(start)
                else:
                    start = host.observe_hook(ident, "turn.started", turn="t")
                prior_session = host.frozen_identity(ident["run_id"])
                reducer = Reducer()
                assert reducer.apply_event(start).applied
                host.acknowledge(start["event_id"])

                submission = {**_route(core), "events": [end], "hook_sessions": sessions}
                conflict = {**end, "event_type": "run.completed"}
                with pytest.raises(ValueError, match="Conflicting event ID"):
                    ingest_sandbox_hook_payload(core, {**submission, "events": [end, conflict]})
                assert host.db.execute("SELECT 1 FROM queue WHERE id=?", (end["event_id"],)).fetchone() is None
                assert host.frozen_identity(ident["run_id"]) == prior_session

                assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
                raw, = host.db.execute("SELECT body FROM queue WHERE id=?", (end["event_id"],)).fetchone()
                accepted = json.loads(raw)
                assert "task_title" not in accepted["payload"]
                assert reducer.apply_event(accepted).applied
                run, = reducer.build_snapshot(end["observed_at"])["runs"]
                assert (run["work_state"], run["project_id"]) == ("failed", "project-unmapped")
                session = host.frozen_identity(ident["run_id"])
                for key in ("source", "run_id", "project_id", "worktree_id", "session_id"):
                    assert accepted["payload"][key] == session[key] == ident[key]
    asyncio.run(exercise())


def test_stopped_lan_after_core_restart_combines_history_with_partial_mirror(tmp_path):
    async def exercise():
        core = _core(tmp_path)
        stamp = "2026-12-01T12:00:00Z"
        wait = _event(1, "historical", stamp, event_type="approval.requested", request_id="open")
        async with _running(core):
            await core.monitor_start()
            await core._ingest_local([wait])
        core = _core(tmp_path)
        async with _running(core):
            await core.monitor_start()
            heartbeat = {**_event(2, "unused", stamp), "event_type": "collector.heartbeat", "payload": {"status": "alive"}}
            await core._ingest_local([heartbeat])
            mirror = core._board_mirror
            await core.lan.app.state.relay.snapshot()
            assert build_board_summary(core, mirror)["pending_count"] == 1
            await core.monitor_stop()
            stopped = build_board_summary(core, mirror)
            assert stopped["pending_count"] == 1 and stopped["attention_items"][0]["request_id"] == "open"
            # A late local resolution still supersedes the durable open wait.
            mirror.observe_batch([_event(3, "historical", stamp, event_type="approval.resolved", request_id="open")])
            assert build_board_summary(core, mirror)["pending_count"] == 0
    asyncio.run(exercise())


def test_remote_passive_raw_and_sandbox_use_only_confirmed_wire_source(tmp_path):
    async def exercise():
        core = _core(tmp_path)
        received = []
        def legacy(body):
            if any(ev["payload"].get("source") == "deepseek_harness" for ev in body["events"]):
                return 422
            received.extend(body["events"])
            return 204

        core.remote_transport = lambda endpoint, bearer: legacy
        async with _running(core):
            pid = str(uuid4())
            core.secret_store.store("test-remote", "test-token")
            core.store.save(Profile(pid, "remote", endpoint="https://example.test", cred_ref="test-remote"))
            await core.switch_profile(pid)
            await core.monitor_start()
            sender = core.controller._sender.sender
            # Let the background worker finish its already-reserved startup heartbeat.
            async def head():
                return sender.outbox.peek()
            await _until(head, lambda event: event is None)
            core.controller.apply_quota_settings(core.controller.quota_settings)
            sender.next_heartbeat = float("inf")
            ident = Redactor().independent("deepseek_harness", "remote-dsh", None)
            with Outbox(":memory:") as sandbox:
                passive = sandbox.observe_hook(ident, "run.started", turn="t")
                assert sender.telemetry.on_passive_events([passive]) == 1
                assert not (core._board_mirror.resolve_snapshot(core) or {}).get("runs")
                assert sender.tick()
                first, = core._board_mirror.resolve_snapshot(core)["runs"]
                assert (first["source"], first["work_state"]) == ("codex_cli", "running")
                raw = {"source": "deepseek_harness", "record": {
                    "hook_event_name": "SessionStart", "session_id": "raw-session", "cwd": str(core.home)}}
                assert ingest_raw_hook_record(core, raw)["accepted"] >= 1
                end = sandbox.observe_hook(ident, "turn.failed", turn="t")
                assert ingest_sandbox_hook_payload(core, {**_route(core), "events": [end],
                    "hook_sessions": list(_dump_hook_sessions(sandbox).values())})["accepted"] == 1
                snap = core._board_mirror.resolve_snapshot(core)
                assert snap["runs"] == [first]
                while sender.outbox.peek():
                    assert sender.tick()
                runs = core._board_mirror.resolve_snapshot(core)["runs"]
                assert len(runs) == 2 and {r["source"] for r in runs} == {"codex_cli"}
                assert next(r for r in runs if r["run_id"] == ident["run_id"])["work_state"] == "failed"
                assert [e["event_id"] for e in received if e["payload"].get("run_id") == ident["run_id"]] == [
                    passive["event_id"], end["event_id"]]
    asyncio.run(exercise())


@pytest.mark.parametrize("new_turn_closed", [False, True])
def test_late_sandbox_terminal_keeps_authoritative_new_turn(tmp_path, new_turn_closed):
    async def exercise():
        core = _core(tmp_path)
        async with _running(core):
            await core.monitor_start()
            state = core.controller.state
            host = core.controller._sender.sender.outbox
            ident = Redactor().independent("deepseek_harness", "session", None)
            run = ident["run_id"]
            host.observe_hook(ident, "turn.started", turn="A")
            with Outbox(":memory:") as sandbox:
                _preload_readonly_hook_sessions(profile_outbox_path(state.profiles_root, state.active_profile_id), sandbox)
                end = sandbox.observe_hook(ident, "turn.ended")
                submission = {**_route(core), "events": [end], "hook_sessions": list(_dump_hook_sessions(sandbox).values())}
            host.observe_hook(ident, "turn.started", turn="B")
            if new_turn_closed:
                host.observe_hook(ident, "turn.failed", turn="B")
            before = _dump_hook_sessions(host)[run]
            assert before["turn"] == "B" and before["closed"] is new_turn_closed
            assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
            body, = host.db.execute("SELECT body FROM queue WHERE id=?", (end["event_id"],)).fetchone()
            assert json.loads(body)["payload"]["turn_id"] == "A"
            assert _dump_hook_sessions(host)[run] == before
    asyncio.run(exercise())
