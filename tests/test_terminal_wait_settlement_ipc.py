"""Terminal settlement across the sandbox and the authoritative desktop queue."""
import pytest

from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor
from hook_ipc_support import _route, _sandbox_submission, assert_hook_projection, board_route, sandbox_route
from shared.protocol import Reducer

NOW = "2026-12-09T00:00:00Z"


@pytest.mark.parametrize("preloaded", [False, True])
def test_sandbox_terminal_settles_wait_committed_after_preload(board_route, preloaded):
    from collector._hook_waits import WaitContext
    from desktop_runtime._hook_ipc_fallback import _dump_hook_sessions, ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("codex_cli", "concurrent", None)
    profile = core.controller.state.active_profile_id
    with Outbox(":memory:", clock=lambda: NOW) as sandbox:
        # This subprocess saw either no waits or just the approval. Both now exist on the host.
        mapped = {**ident, "project_id": "changed-project"}
        if preloaded:
            seen = sandbox.observe_hook(mapped, "approval.requested", turn="A", request="same",
                                        wait_context=WaitContext(("same",), None))
            sandbox.acknowledge(seen["event_id"])
        terminal = sandbox.observe_hook(mapped, "turn.failed", turn="A", failure_reason="api_error")
        submission = {**_route(core), "events": sandbox.peek_batch(8)[0],
                      "hook_sessions": list(_dump_hook_sessions(sandbox).values())}

    for kind in ("approval.requested", "reply.requested"):
        wait = host.observe_hook(ident, kind, turn="A", request="same", wait_context=WaitContext(("same",), None))
        core._board_mirror.observe_batch([wait], profile_id=profile)
    assert len(core._board_mirror.resolve_snapshot(core)["pending_items"]) == 2
    assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 3
    events = host.peek_batch(8)[0]
    assert [ev["event_type"] for ev in events[2:]] == ["approval.resolved", "reply.received", "turn.failed"]
    for replay in (False, True):
        reducer = Reducer()
        results = [reducer.apply_event(ev, is_replay=replay) for ev in events]
        assert results[-1].should_alert == (not replay)
    assert len({ev["event_id"] for ev in events}) == len(events)
    assert len({(ev["producer_id"], ev["producer_epoch"], ev["seq"]) for ev in events}) == len(events)
    assert all(ev["observed_at"] == terminal["observed_at"] and ev["payload"]["project_id"] == ident["project_id"]
               for ev in events[2:])
    assert host.db.execute("SELECT COUNT(*) FROM hook_waits WHERE resolved>0").fetchone() == (2,)
    snapshot = core._board_mirror.resolve_snapshot(core)
    assert snapshot["pending_items"] == [] and snapshot["runs"][0]["work_state"] == "failed"
    assert ingest_sandbox_hook_payload(core, submission)["accepted"] == len(submission["events"])
    assert host.peek_batch(8)[0] == events


def test_large_sandbox_terminal_is_accepted_over_loopback_ipc(tmp_path, monkeypatch):
    import asyncio
    from collector._hook_waits import WaitContext
    from desktop_runtime._hook_ipc_fallback import deliver_hook_via_ipc
    from test_desktop_core_ipc import _core, _running

    monkeypatch.setenv("AGENT_MONITOR_CODEX_DIR", str(tmp_path))

    async def exercise():
        core = _core(tmp_path)
        async with _running(core) as (ipc, _):
            assert (await ipc.post("monitoring/start")).is_success
            host = core.controller._sender.sender.outbox
            ident = Redactor().independent("codex_cli", "fanout", None)
            for n in range(33):
                key = f"pending-{n}"
                host.observe_hook(ident, "reply.requested", turn="A", request=key, wait_context=WaitContext((key,), None))
            record = {"session_id": "fanout", "hook_event_name": "Stop"}
            assert await asyncio.to_thread(deliver_hook_via_ipc, record, "codex_cli", core.controller.state_path,
                                          timeout=5)
            assert host.db.execute("SELECT COUNT(*) FROM hook_waits WHERE resolved>0").fetchone() == (33,)
            assert host.db.execute("SELECT closed,state FROM hook_sessions WHERE run=?",
                                   (ident["run_id"],)).fetchone() == (1, "turn_ended")
    asyncio.run(exercise())


def test_ipc_terminal_capacity_failure_rolls_back_subprocess_and_core_resolutions(board_route):
    from collector._hook_waits import WaitContext
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    core.controller.state.mapping_path.write_text('{"max_queue_size": 4}', encoding="utf-8")
    ident = Redactor().independent("codex_cli", "full", None)
    with Outbox(":memory:") as sandbox:
        partial = sandbox.observe_hook(ident, "approval.resolved", turn="A", request="approval")
        terminal = sandbox.observe_hook(ident, "turn.ended", turn="A")
    for kind, request in [("approval.requested", "approval"), ("reply.requested", "reply")]:
        host.observe_hook(ident, kind, turn="A", request=request, wait_context=WaitContext((request,), None))
    before = host.peek_batch(8)[0]
    session = host.open_hook_sessions()
    result = ingest_sandbox_hook_payload(core, {**_route(core), "events": [partial, terminal]})
    assert result["accepted"] == 0
    assert host.stats()["rejected_hook_settlement"] == 1
    assert host.peek_batch(8)[0] == before and host.open_hook_sessions() == session
    assert host.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (2,)


@pytest.mark.parametrize("via_ipc", [False, True])
@pytest.mark.parametrize("known", [True, False])
def test_retired_run_terminal_preserves_authoritative_current_wait(board_route, via_ipc, known):
    from collector._hook_waits import WaitContext
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("codex_cli", "retired", None)
    run = ident["run_id"]
    host.observe_hook(ident, "reply.requested", turn="A", request="old", wait_context=WaitContext(("old",), None))
    submission = _sandbox_submission(core, ident, "run.completed", turn="A")
    host.observe_hook(ident, "turn.started", turn="B")
    host.observe_hook(ident, "reply.requested", turn="B", request="new", wait_context=WaitContext(("new",), None))
    if not known:
        host.db.execute("DELETE FROM hook_seen_turns WHERE turn='A'")
    if via_ipc:
        assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 2
    else:
        host.observe_hook(ident, "run.completed", turn="A")
    assert host.db.execute("SELECT turn,request FROM hook_waits WHERE resolved=0").fetchall() == [("B", "new")]
    reducer = Reducer()
    for ev in host.peek_batch(8)[0]:
        reducer.apply_event(ev)
    pending, = reducer.build_snapshot(NOW)["pending_items"]
    assert (pending["turn_id"], pending["request_id"]) == ("B", "new")
    assert host.open_hook_sessions()[run]["work_state"] == "awaiting_reply"


@pytest.mark.parametrize("via_ipc", [True, False])
@pytest.mark.parametrize(("initial", "last", "state", "settled"), [
    ("turn.failed", "run.completed", "failed", False),
    ("turn.ended", "turn.ended", "turn_ended", False),
    ("turn.ended", "run.completed", "completed", True),
])
def test_terminal_admission_precedes_companions_and_session_snapshot(board_route, via_ipc, initial, last, state, settled):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("claude_code", "conflict", None)
    host.observe_hook(ident, "reply.requested", turn="A", request="old")
    host.observe_hook(ident, "turn.started", turn="B")
    host.observe_hook(ident, initial, turn="B")
    if via_ipc:
        submission = _sandbox_submission(core, ident, last, turn="B", at="2026-12-01T10:01:00Z")
        assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1 + int(settled)
    else:
        assert host.observe_hook(ident, last, turn="B")
    events = host.peek_batch(8)[0]
    assert [ev["event_type"] for ev in events[3:]] == (["reply.received", last] if settled else [last])
    assert host.db.execute("SELECT closed,state FROM hook_sessions").fetchone() == (1, state)
    assert host.db.execute("SELECT request FROM hook_waits WHERE resolved=0").fetchall() == ([] if settled else [("old",)])
    reducer = Reducer()
    for ev in events:
        reducer.apply_event(ev)
    assert [item["request_id"] for item in reducer.build_snapshot(NOW)["pending_items"]] == ([] if settled else ["old"])


@pytest.mark.parametrize("kind", ["turn.ended", "run.completed"])
def test_ipc_oversized_settlement_includes_terminal_on_first_delivery(board_route, kind):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    core.controller.state.mapping_path.write_text('{"max_queue_size": 2}')
    ident = Redactor().independent("claude_code", "bounded", None)
    for n in range(3):
        wait = host.observe_hook(ident, "reply.requested", turn="A", request=str(n))
        host.acknowledge(wait["event_id"])
    submission = _sandbox_submission(core, ident, kind, at="2026-12-01T10:01:00Z")
    result = ingest_sandbox_hook_payload(core, submission)
    batch = host.peek_batch(3)[0]
    assert result["accepted"] == 2 and [ev["event_type"] for ev in batch] == ["reply.received", kind]
    assert batch[-1]["event_id"] == submission["events"][0]["event_id"]
    assert host.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)
    assert host.db.execute("SELECT closed FROM hook_sessions").fetchone() == (1,)


def test_batched_first_wait_owns_current_turn_before_unseen_old_terminal(board_route):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("claude_code", "unseen", None)
    with Outbox(":memory:") as sandbox:
        opened = sandbox.observe_hook(ident, "reply.requested", turn="B", request="live")
        stale = sandbox.observe_hook(ident, "run.completed", turn="A")
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": [opened, stale]})["accepted"] == 2
    assert host.db.execute("SELECT turn,state FROM hook_sessions").fetchone() == ("B", "awaiting_reply")
    assert host.db.execute("SELECT turn,request FROM hook_waits WHERE resolved=0").fetchall() == [("B", "live")]
    reducer = Reducer()
    for ev in host.peek_batch(8)[0]:
        reducer.apply_event(ev, is_replay=True)
    snapshot = reducer.build_snapshot(NOW)
    assert snapshot["runs"][0]["turn_id"] == snapshot["pending_items"][0]["turn_id"] == "B"


@pytest.mark.parametrize("capacity", [1, 2])
def test_oversized_legacy_prefix_reserves_terminal_slot(board_route, capacity):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    core.controller.state.mapping_path.write_text(f'{{"max_queue_size": {capacity}}}')
    ident = Redactor().independent("kimi_code", "legacy-batch", None)
    for key in ("a", "b", "c"):
        wait = host.observe_hook(ident, "reply.requested", turn="A", request=key)
        host.acknowledge(wait["event_id"])
    with Outbox(":memory:", clock=lambda: NOW) as sandbox:
        prefix = sandbox.observe_hook(ident, "reply.received", turn="A", request="a")
        terminal = sandbox.observe_hook(ident, "turn.ended", turn="A")
    submission = {**_route(core), "events": [prefix, terminal]}
    result = ingest_sandbox_hook_payload(core, submission)
    delivered = host.peek_batch(8)[0]
    assert result["accepted"] == len(submission["events"])
    if capacity == 2:
        assert len(delivered) == 2 and delivered[1] == terminal
        assert delivered[0]["event_type"] == "reply.received"
        assert delivered[0]["producer_id"] == "desktop-hook-settlement"
        assert delivered[0]["payload"]["request_id"] == "a"
    else:
        assert delivered == [terminal]
    assert host.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)


def test_acked_old_terminal_after_history_rollover_preserves_current_wait(board_route, monkeypatch):
    from collector import _hook_waits
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    monkeypatch.setattr(_hook_waits, "_HISTORY_LIMIT", 2)
    core, host = board_route
    ident = Redactor().independent("codex_cli", "rollover", None)
    old = _sandbox_submission(core, ident, "run.completed", turn="A")
    eid = old["events"][0]["event_id"]
    assert ingest_sandbox_hook_payload(core, old)["accepted"] == 1
    host.acknowledge(eid)
    host.observe_hook(ident, "turn.started", turn="B")
    for key in ("one", "two", "three"):
        host.observe_hook(ident, "reply.requested", turn="B", request=key)
    host.db.execute("DELETE FROM hook_seen_turns WHERE turn='A'")
    host.db.execute("DELETE FROM hook_closed_turns WHERE turn='A'")  # Simulate legacy session history.
    assert host.db.execute("SELECT 1 FROM hook_wait_events WHERE event_id=?", (eid,)).fetchone() is None
    assert ingest_sandbox_hook_payload(core, old)["accepted"] == 1
    assert host.db.execute("SELECT turn,state FROM hook_sessions").fetchone() == ("B", "awaiting_reply")
    assert host.db.execute("SELECT COUNT(*) FROM hook_waits WHERE turn='B' AND resolved=0").fetchone() == (3,)


@pytest.mark.parametrize("via_ipc", [True, False])
def test_closed_noncurrent_turn_cannot_supersede_live_wait(board_route, via_ipc):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("codex_cli", "late-start", None)
    host.observe_hook(ident, "turn.started", turn="B")
    host.observe_hook(ident, "reply.requested", turn="B")
    for kind in ["run.completed", "turn.started"]:
        if via_ipc:
            submission = _sandbox_submission(core, ident, kind, at=NOW)
            assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
        else:
            host.observe_hook(ident, kind, turn="A")
    assert host.db.execute("SELECT turn,state FROM hook_sessions").fetchall() == [("B", "awaiting_reply")]
    assert host.db.execute("SELECT turn FROM hook_seen_turns ORDER BY turn").fetchall() == [("A",), ("B",)]


@pytest.mark.parametrize("via_ipc", [True, False])
def test_conflict_preserves_old_wait_and_does_not_fence_future_start(board_route, via_ipc):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("codex_cli", "conflict-clock", None)
    seconds = iter([1, 2, 3, 8, 6])
    host._now = lambda: f"2026-12-01T00:00:0{next(seconds)}Z"
    host.observe_hook(ident, "reply.requested", turn="A", request="old")
    host.observe_hook(ident, "turn.started", turn="B")
    failed = host.observe_hook(ident, "turn.failed", turn="B")
    if via_ipc:
        at = host._now()
        submission = _sandbox_submission(core, ident, "run.completed", turn="B", at=at)
        prefix = _sandbox_submission(core, ident, "reply.received", turn="A", request="old", at=at)["events"][0]
        submission["events"].insert(0, prefix)
        assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 2
        assert prefix not in host.peek_batch(8)[0]
    else:
        host.observe_hook(ident, "run.completed", turn="B")
    assert host.db.execute("SELECT state,last_active_at FROM hook_sessions").fetchone() == ("failed", failed["observed_at"])
    assert host.db.execute("SELECT turn,request FROM hook_waits WHERE resolved=0").fetchall() == [("A", "old")]
    host.observe_hook(ident, "turn.started", turn="C")
    assert host.db.execute("SELECT turn,state FROM hook_sessions").fetchone() == ("C", "running")


@pytest.mark.parametrize("via_ipc", [True, False])
def test_qwen_keyed_stop_settles_unkeyed_permission_request(board_route, via_ipc):
    from collector.adapters import qwen_hook
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    record = {"session_id": "qwen", "turn_id": "A"}
    with Outbox(":memory:", defer_terminal_waits=True) as sandbox:
        for name, fields in [("PermissionRequest", {}), ("Stop", {"request_id": "stop-key"})]:
            ev = qwen_hook.observe(dict(record, hook_event_name=name, **fields), Redactor(), sandbox if via_ipc else host)
            if via_ipc:
                assert ingest_sandbox_hook_payload(core, {**_route(core), "events": [ev]})["accepted"] >= 1
            if name == "PermissionRequest":
                assert host.db.execute("SELECT request FROM hook_waits WHERE resolved=0").fetchone() == ("",)
    batch = host.peek_batch(8)[0]
    assert [ev["event_type"] for ev in batch] == ["approval.requested", "approval.resolved", "turn.ended"]
    assert batch[1]["payload"]["request_id"] is None and batch[2]["payload"]["request_id"]
    assert host.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)
    reducer = Reducer()
    for ev in batch:
        reducer.apply_event(ev)
    assert reducer.build_snapshot(NOW)["pending_items"] == []


def test_legacy_expansion_for_retired_turn_cannot_settle_current_wait(board_route):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("codex_cli", "old-prefix", None)
    for turn in ("A", "B"):
        host.observe_hook(ident, "turn.started", turn=turn)
    host.observe_hook(ident, "reply.requested", turn="B", request="live")
    terminal = _sandbox_submission(core, ident, "run.completed", turn="A", at=NOW)
    prefix = _sandbox_submission(core, ident, "reply.received", turn="B", request="live", at=NOW)["events"][0]
    terminal["events"].insert(0, prefix)
    assert ingest_sandbox_hook_payload(core, terminal)["accepted"] == 2
    assert host.db.execute("SELECT turn,request FROM hook_waits WHERE resolved=0").fetchall() == [("B", "live")]
    assert host.db.execute("SELECT 1 FROM queue WHERE id=?", (prefix["event_id"],)).fetchone() is None


def test_ipc_keeps_separated_resolution_and_skips_local_control_for_conflicted_terminal(board_route, monkeypatch):
    from desktop_runtime import _core_control_ops
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("codex_cli", "sep-res", None)
    host.observe_hook(ident, "reply.requested", turn="A", request="old")
    host.observe_hook(ident, "turn.started", turn="B")
    host.observe_hook(ident, "turn.failed", turn="B")
    seen_local: list[dict] = []
    monkeypatch.setattr(_core_control_ops, "core_observe_local_resolution", lambda _c, evs: seen_local.extend(evs))

    with Outbox(":memory:", clock=lambda: NOW) as sandbox:
        e_res = sandbox.observe_hook(ident, "reply.received", turn="A", request="old")
        e_tool = sandbox.observe_hook(ident, "tool.finished", turn="B")
        e_conf = sandbox.observe_hook(ident, "run.completed", turn="B")
    res = ingest_sandbox_hook_payload(core, {**_route(core), "events": [e_res, e_tool, e_conf]})
    assert res["accepted"] == 3
    assert host.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)
    assert any(ev["event_id"] == e_res["event_id"] for ev in host.peek_batch(16)[0])
    assert all(ev["event_id"] != e_conf["event_id"] for ev in seen_local)


def test_legacy_ipc_companion_reexpanded_without_advancing_idle_state_or_watermark(board_route):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("codex_cli", "idle-legacy", None)
    t = iter(["2026-12-01T00:00:01Z", "2026-12-01T00:00:02Z"])
    host._now = lambda: next(t)
    ev_idle = host.observe_hook(ident, "run.idle", turn="A")
    ev_wait = host.observe_hook(ident, "reply.requested", turn="A", request="req-1")
    with Outbox(":memory:", clock=lambda: "2026-12-01T00:00:08Z") as sandbox:
        prefix = sandbox.observe_hook(ident, "reply.received", turn="A", request="req-1")
        terminal = sandbox.observe_hook(ident, "turn.failed", turn="A")
    ingest_sandbox_hook_payload(core, {**_route(core), "events": [prefix, terminal]})
    queued = host.peek_batch(8)[0]
    comp = [e for e in queued if e["event_type"] == "reply.received"][-1]
    assert comp["producer_id"] == "desktop-hook-settlement"
    # Companion alone must leave run.idle intact and not advance work watermark.
    red = Reducer()
    red.apply_event(ev_idle)
    red.apply_event(ev_wait)
    red.apply_event(comp)
    snap = red.build_snapshot(NOW)
    assert snap["pending_items"] == []
    assert snap["runs"][0]["work_state"] == "idle"


@pytest.mark.parametrize("batched", [False, True])
def test_ipc_seals_late_start_even_without_session_snapshot_change(board_route, batched):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("codex_cli", f"ipc-seal-empty-{batched}", None)
    for kind, turn, sec in [
        ("turn.started", "A", 1),
        ("run.completed", "A", 5),
        ("turn.started", "D", 7),
    ]:
        sub = _sandbox_submission(core, ident, kind, turn=turn, at=f"2026-12-01T00:00:0{sec}Z")
        assert ingest_sandbox_hook_payload(core, sub)["accepted"] == 1
    # Late B.started@3 arrives with empty hook_sessions (sandbox already saw D@7 unchanged).
    late_start = _sandbox_submission(core, ident, "turn.started", turn="B", at="2026-12-01T00:00:03Z")
    late_wait = _sandbox_submission(core, ident, "reply.requested", turn="B", request="r-b", at="2026-12-01T00:00:08Z")
    if batched:
        combined = {**_route(core), "events": [*late_start["events"], *late_wait["events"]], "hook_sessions": []}
        assert ingest_sandbox_hook_payload(core, combined)["accepted"] == 2
    else:
        late_start["hook_sessions"] = []
        late_wait["hook_sessions"] = []
        assert ingest_sandbox_hook_payload(core, late_start)["accepted"] == 1
        assert ingest_sandbox_hook_payload(core, late_wait)["accepted"] == 1
    red = Reducer()
    for ev in host.peek_batch(16)[0]:
        red.apply_event(ev)
    assert red.build_snapshot(NOW)["pending_items"] == []
    assert host.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)


def test_ipc_adjacent_cross_turn_resolution_not_swallowed_by_turn_ended(board_route):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("codex_cli", "adj-cross-turn", None)
    host.observe_hook(ident, "reply.requested", turn="A", request="a")
    host.observe_hook(ident, "turn.started", turn="B")
    with Outbox(":memory:", clock=lambda: NOW) as sandbox:
        e_res = sandbox.observe_hook(ident, "reply.received", turn="A", request="a")
        e_end = sandbox.observe_hook(ident, "turn.ended", turn="B")
    res = ingest_sandbox_hook_payload(core, {**_route(core), "events": [e_res, e_end]})
    assert res["accepted"] == 2
    assert any(ev["event_id"] == e_res["event_id"] for ev in host.peek_batch(16)[0])
    assert host.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)


@pytest.mark.parametrize("with_session", [True, False])
def test_ipc_subagent_resume_without_turn_started_reopens_session_preserving_raw_sid(board_route, with_session):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    raw_sid = "01a2613f-fcc3-7590-8c5e-74166bd3f6ed"
    ident = Redactor().independent("codex_cli", raw_sid, None)
    t = iter(["2026-12-10T18:44:26Z", "2026-12-10T18:47:09Z"])
    host._now = lambda: next(t)
    host.observe_hook(ident, "run.started", turn="t1", raw_session_id=raw_sid)
    host.observe_hook(ident, "turn.ended", turn="t1", raw_session_id=raw_sid)
    assert host.open_codex_sessions() == {}

    sub = _sandbox_submission(core, ident, "tool.started", turn="t2", at="2026-12-10T18:53:25Z")
    if not with_session:
        sub["hook_sessions"] = []
    assert ingest_sandbox_hook_payload(core, sub)["accepted"] == 1
    open_sessions = host.open_codex_sessions()
    assert ident["run_id"] in open_sessions
    assert open_sessions[ident["run_id"]]["turn_id"] == "t2"
    assert open_sessions[ident["run_id"]]["raw_session_id"] == raw_sid


@pytest.mark.parametrize("snapshot", [True, False])
@pytest.mark.parametrize("prefix", [1, 2, 3, 4])
def test_ipc_retirement_in_arrival_order_at_every_batch_prefix(board_route, snapshot, prefix):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    reducer = Reducer()
    ident = Redactor().independent("codex_cli", "arrival", None)
    initial = _sandbox_submission(core, ident, "run.completed", at="2026-12-01T00:00:05Z")
    assert ingest_sandbox_hook_payload(core, initial)["accepted"] == 1
    assert_hook_projection(host.db, reducer, *initial["events"])
    submissions = [
        _sandbox_submission(core, ident, kind, turn=turn, request=request, at=f"2026-12-01T00:00:{second}Z")
        for second, (kind, turn, request) in enumerate([
            ("tool.started", "B", None), ("reply.requested", "C", "r"),
            ("tool.finished", "B", None), ("run.completed", "B", None),
        ], 10)
    ][:prefix]
    events = [s["events"][0] for s in submissions]
    data = {**_route(core), "events": events, "hook_sessions": submissions[-1]["hook_sessions"] if snapshot else []}
    assert ingest_sandbox_hook_payload(core, data)["accepted"] == prefix
    assert_hook_projection(host.db, reducer, *events)
    if prefix == 3:
        terminal = _sandbox_submission(core, ident, "run.completed", turn="B", at="2026-12-01T00:00:13Z")
        assert ingest_sandbox_hook_payload(core, terminal)["accepted"] == 1
        assert_hook_projection(host.db, reducer, *terminal["events"])


@pytest.mark.parametrize("cross_stream", [False, True])
def test_ipc_late_then_newer_implicit_open_in_one_batch(board_route, cross_stream):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    reducer = Reducer()
    ident = Redactor().independent("codex_cli", "clock", None)
    first = _sandbox_submission(core, ident, "turn.started", turn="B", at="2026-12-01T00:00:10Z")
    assert ingest_sandbox_hook_payload(core, first)["accepted"] == 1
    assert_hook_projection(host.db, reducer, *first["events"])
    epoch = "other" if cross_stream else first["events"][0]["producer_epoch"]
    events = []
    for seq, second in enumerate((5, 12), 2):
        ev, = _sandbox_submission(core, ident, "tool.finished", at=f"2026-12-01T00:00:{second:02d}Z")["events"]
        events.append(dict(ev, producer_epoch=epoch, seq=seq))
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": events})["accepted"] == 2
    assert_hook_projection(host.db, reducer, *events)


@pytest.mark.parametrize("snapshot", [True, False])
def test_duplicate_activity_never_overwrites_idle_even_with_snapshot(board_route, snapshot):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    reducer = Reducer()
    ident = Redactor().independent("codex_cli", "duplicate", None)
    tool = _sandbox_submission(core, ident, "tool.started", at=NOW)
    idle = _sandbox_submission(core, ident, "run.idle", at=NOW)
    idle["events"][0].update(producer_epoch=tool["events"][0]["producer_epoch"], seq=2)
    for data in (tool, idle, tool):
        if not snapshot:
            data["hook_sessions"] = []
        assert ingest_sandbox_hook_payload(core, data)["accepted"] == 1
        assert_hook_projection(host.db, reducer, *data["events"])
    assert host.db.execute("SELECT count(*) FROM queue").fetchone() == (2,)
    assert host.db.execute("SELECT state FROM hook_sessions").fetchone() == ("idle",)


@pytest.mark.parametrize("prefix", [1, 2, 3])
def test_first_ipc_batch_keeps_first_raw_sid_despite_conflicting_terminal(board_route, prefix):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    reducer = Reducer()
    ident = Redactor().independent("codex_cli", "raw", None)
    with Outbox(":memory:", clock=lambda: NOW) as sandbox:
        events = [sandbox.observe_hook(ident, kind, turn="A")
                  for kind in ("turn.started", "turn.failed", "run.completed")][:prefix]
    stale, = _sandbox_submission(core, ident, "run.completed", at=NOW)["hook_sessions"]
    snapshots = [dict(stale, raw_session_id=sid) for sid in ("first", "second")]
    data = {**_route(core), "events": events, "hook_sessions": snapshots}
    assert ingest_sandbox_hook_payload(core, data)["accepted"] == prefix
    assert_hook_projection(host.db, reducer, *events)
    assert host.db.execute("SELECT raw_session_id FROM hook_sessions").fetchone() == ("first",)


def test_returning_stream_must_clear_both_sequence_and_time_fences(board_route):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("codex_cli", "returning", None)
    reducer = Reducer()
    for turn, second, epoch, seq in [
        ("A", 1, "x", 5), ("B", 2, "y", 1), ("C", 3, "x", 4), ("C", 4, "x", 6), ("D", 5, "x", 7),
    ]:
        data = _sandbox_submission(core, ident, "turn.started", turn=turn, at=f"2026-12-01T00:00:0{second}Z")
        data["events"][0].update(producer_epoch=epoch, seq=seq)
        assert ingest_sandbox_hook_payload(core, data)["accepted"] == 1
        assert_hook_projection(host.db, reducer, *data["events"])


@pytest.mark.parametrize("kind,expected", [("turn.started", "B"), ("tool.started", "A")])
def test_pre_upgrade_session_uses_time_only_until_first_order_record(board_route, kind, expected):
    core, host = board_route
    ident = Redactor().independent("codex_cli", "upgrade", None)
    host.observe_hook(ident, "turn.started", turn="A")
    for table in ("hook_turn_order", "hook_active_order", "hook_turn_work"):
        host.db.execute(f"DELETE FROM {table}")
    host.observe_hook(ident, kind, turn="B")
    assert host.db.execute("SELECT turn FROM hook_sessions").fetchone() == (expected,)
    host.observe_hook(ident, "turn.started", turn="C")
    assert host.db.execute("SELECT seq FROM hook_turn_order").fetchone() == (3,)


@pytest.mark.parametrize("path", ["direct", "snapshot", "no-snapshot"])
@pytest.mark.parametrize("already_thinking", [False, True])
def test_codex_unmatched_reply_uses_telemetry_watermark(board_route, path, already_thinking):
    from collector.adapters import codex_hook
    from desktop_runtime._hook_ipc_fallback import _dump_hook_sessions, ingest_sandbox_hook_payload

    core, host = board_route
    reducer = Reducer()
    actions = [
        ("Elicitation", "A", 1, {"request_id": "r"}),
        ("ElicitationResult", "A", 10, {"request_id": "x"}),
        ("PreToolUse", "B", 5, {"tool_name": "Read"}),
        ("SessionEnd", "B", 12, {}),
    ]
    if already_thinking:
        actions.insert(0, ("UserPromptSubmit", "A", 0, {}))
    originals = []
    for name, turn, second, fields in actions:
        record = dict(hook_event_name=name, session_id="watermark", turn_id=turn, **fields)
        # Each invocation has an independent producer epoch, even on the direct path.
        db = profile_outbox_path(core.controller.state.profiles_root, core.controller.state.active_profile_id)
        at = f"2026-12-01T00:00:{second:02d}Z"
        with Outbox(db if path == "direct" else ":memory:", clock=lambda: at) as writer:
            event = codex_hook.observe(record, "codex_cli", Redactor(), writer)
            snapshots = list(_dump_hook_sessions(writer).values()) if path == "snapshot" else []
        if path != "direct":
            ingest_sandbox_hook_payload(core, {**_route(core), "events": [event], "hook_sessions": snapshots})
        originals.append(event)
        assert_hook_projection(host.db, reducer, event)
        if name == "ElicitationResult":
            assert event["payload"]["activity"] == "thinking"
            assert host.db.execute("SELECT last_active_at FROM hook_sessions").fetchone() == (
                "2026-12-01T00:00:01Z" if already_thinking else at,)
        projected, = reducer._runs.values()
        assert host.db.execute("SELECT activity,activity_detail FROM hook_turn_work WHERE turn=?",
                               (projected.current,)).fetchone() == (projected.activity, projected.activity_detail)
    # Only the unchanged case admits B, whose run-level terminal then legitimately settles A.
    if not already_thinking:
        assert host.peek_batch(8)[0] == originals
        assert reducer.wait_is_pending(originals[0])


@pytest.mark.parametrize("owner", ["batch", "direct-acked", "queue-only"])
def test_ipc_position_conflict_is_timeline_only(board_route, monkeypatch, owner):
    from desktop_runtime import _core_control_ops
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    local = []
    monkeypatch.setattr(_core_control_ops, "core_observe_local_resolution", lambda _, events: local.extend(events))
    ident = Redactor().independent("codex_cli", "position", None)
    host._now = lambda: "2026-12-01T00:00:01Z"
    if owner == "batch":
        opening = host._make_envelope("reply.requested", dict(ident, turn_id="A", request_id="r"))
    else:
        opening = host.observe_hook(ident, "reply.requested", turn="A", request="r")
        if owner == "direct-acked":
            host.acknowledge(opening["event_id"])
        else:
            host.db.execute("DELETE FROM hook_producer_positions")
    terminal = dict(opening, event_id="other-id", event_type="run.completed", observed_at="2026-12-01T00:00:02Z",
                    payload=dict(opening["payload"], request_id=None))
    batch = [opening, terminal] if owner == "batch" else [terminal]
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": batch})["accepted"] == len(batch)
    assert host.peek_batch(8)[0] == ([terminal] if owner == "direct-acked" else [opening, terminal])
    assert local == ([opening] if owner == "batch" else [])
    assert_hook_projection(host.db, Reducer(), opening, terminal)


def test_ipc_replayed_rejected_activity_after_ack_and_clock_rollback(board_route, monkeypatch):
    from desktop_runtime import _core_control_ops
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    local = []
    monkeypatch.setattr(_core_control_ops, "core_observe_local_resolution", lambda _, events: local.extend(events))
    ident = Redactor().independent("codex_cli", "rollback", None)
    events = []
    for kind, turn, epoch, seq, second in [
        ("turn.started", "A", "S", 1, 10), ("tool.finished", "A", "T", 1, 5),
        ("run.idle", "A", "S", 2, 2), ("run.completed", "B", "U", 1, 12),
    ]:
        ev = host._make_envelope(kind, dict(ident, turn_id=turn, request_id=None))
        events.append(dict(ev, producer_epoch=epoch, seq=seq, observed_at=f"2026-12-01T00:00:{second:02d}Z"))
    reducer = Reducer()
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": events[:3]})["accepted"] == 3
    assert_hook_projection(host.db, reducer, *events[:3])
    host.acknowledge_many([ev["event_id"] for ev in events[:3]])
    local.clear()
    replay = [events[1], events[3]]
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": replay})["accepted"] == 2
    assert_hook_projection(host.db, reducer, *replay)
    assert local == [events[3]]
    assert host.db.execute("SELECT turn,state,last_active_at FROM hook_sessions").fetchone() == (
        "A", "idle", events[2]["observed_at"])


def test_ipc_conflict_replay_survives_4096_heartbeats_and_closed_runs(board_route):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload
    from relay.store import EventStore

    core, host = board_route
    ident = Redactor().independent("codex_cli", "clash-rollover", None)
    host._now = lambda: "2026-12-01T00:00:01Z"
    ev_req = host.observe_hook(ident, "reply.requested", turn="A", request="live")
    host._now = lambda: "2026-12-01T00:00:02Z"
    ev_tool = host.observe_hook(ident, "tool.started", turn="A")
    clash = dict(ev_tool, event_id="clash-term", event_type="run.completed",
                 observed_at="2026-12-01T00:00:12Z", payload=dict(ev_tool["payload"], request_id=None))
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": [clash]})["accepted"] == 1
    delivered = host.peek_batch(8)[0]
    host.acknowledge_many([e["event_id"] for e in delivered])
    # Flood 4096 heartbeats plus closed unrelated runs.
    for _ in range(4096):
        hb = host.emit("collector.heartbeat", {"status": "alive"})
        host.acknowledge(hb["event_id"])
    other = Redactor().independent("codex_cli", "noise-ipc", None)
    for idx in range(10):
        ev = host.observe_hook(other, "run.completed", turn=f"n-{idx}")
        host.acknowledge(ev["event_id"])
    # Replaying the conflicted terminal must stay `seen` and never expand companions.
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": [clash]})["accepted"] == 1
    assert host.peek_batch(8)[0] == []
    store = EventStore(":memory:")
    store.append(delivered, clash["observed_at"])
    red = store.restore_reducer(stale_seconds=90)
    assert red.wait_is_pending(ev_req) is True
    assert host.db.execute("SELECT state FROM hook_sessions").fetchone() == ("awaiting_reply",)


def test_ipc_acked_heartbeat_position_blocks_conflicting_terminal_expansion(board_route):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload
    from relay.store import EventStore

    core, host = board_route
    ident = Redactor().independent("codex_cli", "hb-clash", None)
    ev_req = host.observe_hook(ident, "reply.requested", turn="A", request="live")
    ev_hb = host.emit("collector.heartbeat", {"status": "alive"})
    delivered = host.peek_batch(8)[0]
    host.acknowledge_many([ev_req["event_id"], ev_hb["event_id"]])
    clash = dict(ev_hb, event_id="hb-clash-term", event_type="run.completed",
                 payload=dict(ident, turn_id="A", request_id=None))
    assert host.import_status(clash) == "conflict"
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": [clash]})["accepted"] == 1
    queued = host.peek_batch(8)[0]
    assert queued == [clash]
    host.acknowledge(clash["event_id"])
    store = EventStore(":memory:")
    store.append([*delivered, *queued], clash["observed_at"])
    red = store.restore_reducer(stale_seconds=90)
    assert red.wait_is_pending(ev_req) is True
    assert host.db.execute("SELECT state FROM hook_sessions").fetchone() == ("awaiting_reply",)

    # Even after 4096 new heartbeats prune ev_hb from hook_producer_positions, hook_pruned_ranges still blocks new clashes.
    for _ in range(4096):
        h = host.emit("collector.heartbeat", {"status": "alive"})
        host.acknowledge(h["event_id"])
    clash2 = dict(ev_hb, event_id="hb-clash-after-4096", event_type="run.completed",
                  payload=dict(ident, turn_id="A", request_id=None))
    assert host.import_status(clash2) == "conflict"
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": [clash2]})["accepted"] == 1
    queued2 = host.peek_batch(8)[0]
    assert queued2 == [clash2]
    store.append(queued2, clash2["observed_at"])
    assert store.restore_reducer(stale_seconds=90).wait_is_pending(ev_req) is True
    assert host.db.execute("SELECT state FROM hook_sessions").fetchone() == ("awaiting_reply",)


def test_ipc_telemetry_detail_idle_and_switch_match_reducer(board_route):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    ident = Redactor().independent("codex_cli", "detail", None)
    reducer = Reducer()
    for second, (kind, turn, fields) in enumerate([
        ("turn.started", "A", {"activity": "reading", "activity_detail": "first"}),
        ("reply.received", "A", {"activity_detail": "second"}),
        ("reply.received", "A", {"activity_detail": "second"}),
        ("reply.received", "A", {"activity": "reading"}),
        ("run.idle", "A", {}),
        ("reply.received", "A", {"activity": "thinking"}),
        ("reply.requested", "A", {"activity": "reading"}),
        ("reply.received", "A", {"activity": "thinking"}),
        ("turn.started", "B", {}),
        ("tool.started", "B", {"activity": "reading"}),
        ("turn.ended", "B", {}),
    ], 1):
        request = "r" if kind == "reply.requested" else "x" if kind == "reply.received" else None
        ev = host._make_envelope(kind, dict(ident, turn_id=turn, request_id=request, **fields))
        ev["observed_at"] = f"2026-12-01T00:00:{second:02d}Z"
        assert ingest_sandbox_hook_payload(core, {**_route(core), "events": [ev]})["accepted"] == 1
        assert_hook_projection(host.db, reducer, ev)
        run = reducer._runs[ident["run_id"]]
        assert host.db.execute("SELECT activity,activity_detail FROM hook_turn_work WHERE turn=?",
                               (turn,)).fetchone() == (run.activity, run.activity_detail)
        assert host.db.execute("SELECT seq FROM hook_active_order").fetchone() == (run.turns[turn].order.last.seq,)


@pytest.mark.parametrize("ack", [False, True])
def test_ipc_duplicate_terminal_never_notifies_control_again(board_route, monkeypatch, ack):
    from desktop_runtime import _core_control_ops
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload

    core, host = board_route
    local = []
    monkeypatch.setattr(_core_control_ops, "core_observe_local_resolution", lambda _, events: local.extend(events))
    ident = Redactor().independent("codex_cli", "duplicate-end", None)
    data = _sandbox_submission(core, ident, "run.completed")
    assert ingest_sandbox_hook_payload(core, data)["accepted"] == 1
    assert local == data["events"]
    if ack:
        host.acknowledge(local[0]["event_id"])
    local.clear()
    assert ingest_sandbox_hook_payload(core, data)["accepted"] == 1
    assert local == []
    assert host.db.execute("SELECT count(*) FROM queue").fetchone() == (int(not ack),)


@pytest.mark.parametrize("evict_hb", [False, True])
def test_ipc_v1_lower_seq_gap_backfill_projects_wait_after_hb_pruning(board_route, evict_hb):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload
    from relay.store import EventStore

    core, host = board_route
    host.capacity = 1
    ident = Redactor().independent("codex_cli", f"ipc-gap-{evict_hb}", None)
    with Outbox(":memory:") as src:
        req = src.emit("reply.requested", dict(ident, turn_id="A", request_id="live"))
        hb_hi = src.emit("collector.heartbeat", {"status": "alive"})
    assert host.enqueue(hb_hi) is True
    if not evict_hb:
        host.acknowledge(hb_hi["event_id"])
    for _ in range(4097):
        host.acknowledge(host.emit("collector.heartbeat", {"status": "alive"})["event_id"])
    assert host.import_status(req) is None
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": [req]})["accepted"] == 1
    assert host.db.execute("SELECT state FROM hook_sessions WHERE run=?", (ident["run_id"],)).fetchone() == ("awaiting_reply",)
    assert host.db.execute("SELECT count(*) FROM hook_waits WHERE run=? AND resolved=0", (ident["run_id"],)).fetchone() == (1,)
    store = EventStore(":memory:")
    queued = host.peek_batch(8)[0]
    assert queued == [req]
    store.append(queued, req["observed_at"])
    assert store.restore_reducer(stale_seconds=90).wait_is_pending(req) is True


def test_ipc_evicted_hb_in_large_fifo_never_forwards_clash_after_4096(board_route):
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload
    from relay.store import EventStore

    core, host = board_route
    host.capacity = 4097
    store = EventStore(":memory:")

    def drain():
        while (batch := host.peek_batch(256)[0]):
            store.append(batch, batch[-1]["observed_at"])
            host.acknowledge_many([e["event_id"] for e in batch])

    ident = Redactor().independent("codex_cli", "ipc-4097", None)
    ev_req = host.observe_hook(ident, "reply.requested", turn="A", request="live")
    drain()
    hb0 = host.emit("collector.heartbeat", {"status": "alive"})
    for _ in range(4097):
        host.emit("collector.heartbeat", {"status": "alive"})
    drain()
    clash = dict(hb0, event_id="ipc-clash-4097", event_type="run.completed",
                 payload=dict(ident, turn_id="A", request_id=None))
    assert host.import_status(clash) == "conflict"
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": [clash]})["accepted"] == 1
    assert host.peek_batch(8)[0] == []
    assert host.import_status(clash) == "blocked"
    assert store.restore_reducer(stale_seconds=90).wait_is_pending(ev_req) is True
    assert host.db.execute("SELECT state FROM hook_sessions WHERE run=?", (ident["run_id"],)).fetchone() == ("awaiting_reply",)


def test_ipc_upgrade_recovers_missing_queued_position_before_eviction(board_route):
    from collector._hook_waits import init_schema
    from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload
    from relay.store import EventStore

    core, host = board_route
    host.capacity = 1
    ident = Redactor().independent("codex_cli", "ipc-upgrade-pos", None)
    ev_req = host.observe_hook(ident, "reply.requested", turn="A", request="live")
    host.acknowledge(ev_req["event_id"])
    hb0 = host.emit("collector.heartbeat", {"status": "alive"})
    host.db.executescript("""
        DROP TABLE hook_pruned_ranges;
        ALTER TABLE hook_producer_positions DROP COLUMN run;
        ALTER TABLE hook_producer_positions DROP COLUMN evicted;
        ALTER TABLE hook_seen_events DROP COLUMN run;
        ALTER TABLE hook_seen_events DROP COLUMN blocked;
        DELETE FROM hook_producer_positions WHERE event_id IN (SELECT id FROM queue);
    """)
    for _ in range(2):
        with host.transaction():
            init_schema(host.db)
    host.acknowledge(host.emit("collector.heartbeat", {"status": "alive"})["event_id"])  # evicts hb0
    clash = dict(hb0, event_id="ipc-clash-after-upgrade", event_type="run.completed",
                 payload=dict(ident, turn_id="A", request_id=None))
    assert host.import_status(clash) == "conflict"
    assert ingest_sandbox_hook_payload(core, {**_route(core), "events": [clash]})["accepted"] == 1
    assert host.peek_batch(8)[0] == []
    assert host.import_status(clash) == "blocked"
    store = EventStore(":memory:")
    store.append([ev_req], clash["observed_at"])
    assert store.restore_reducer(stale_seconds=90).wait_is_pending(ev_req) is True
    assert host.db.execute("SELECT state FROM hook_sessions WHERE run=?", (ident["run_id"],)).fetchone() == ("awaiting_reply",)
