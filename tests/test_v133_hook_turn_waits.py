"""Direct turn ordering and durable wait replay regressions."""
import pytest

from collector._hook_waits import WaitContext, waiting_state
from collector.adapters import claude_hook, kimi_hook
from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor
from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload
from hook_ipc_support import _submit_adapter_hook, assert_hook_projection, sandbox_route
from shared.protocol import Reducer


def test_same_stream_tool_finish_and_new_turn_follow_sequence_despite_clock_rollback():
    ident = Redactor().independent("claude_code", "late-tool", None)
    reducer = Reducer()
    at = "2026-12-01T10:00:20Z"
    with Outbox(":memory:", clock=lambda: at) as host:
        start = host.observe_hook(ident, "turn.started", turn="B")
        assert_hook_projection(host.db, reducer, start)
        wait = host.observe_hook(ident, "approval.requested", turn="B", wait_context=WaitContext((), None))
        assert_hook_projection(host.db, reducer, wait)
        assert host.open_hook_sessions()[ident["run_id"]]["work_state"] == "approval_requested"
        at = "2026-12-01T10:00:00Z"
        progress = WaitContext((), None, settle=("approval.resolved",), unkeyed_progress=True)
        host.observe_hook(ident, "tool.finished", turn="B", wait_context=progress)
        assert_hook_projection(host.db, reducer, *host.peek_batch(8)[0][2:])
        at = "2026-12-01T10:00:10Z"
        assert_hook_projection(host.db, reducer, host.observe_hook(ident, "turn.started", turn="A"))
        session = host.open_hook_sessions()[ident["run_id"]]
        assert (session["turn_id"], session["last_seen_at"], session["work_state"]) == ("A", at, "running")
        assert waiting_state(host.db, ident["run_id"], "B") is None


@pytest.mark.parametrize("cross_stream", [True, False])
def test_direct_turn_start_remembers_order_decision_on_later_repeat(cross_stream):
    ident = Redactor().independent("kimi_code", "repeated-start", None)
    at = "2026-12-01T10:00:20Z"
    reducer = Reducer()
    with Outbox(":memory:", clock=lambda: at) as host:
        assert_hook_projection(host.db, reducer, host.observe_hook(ident, "turn.started", turn="B"))
        before = host.open_hook_sessions()[ident["run_id"]]
        if cross_stream:
            host.epoch = "other"
        for at in ("2026-12-01T10:00:10Z", "2026-12-01T10:00:30Z"):
            assert_hook_projection(host.db, reducer, host.observe_hook(ident, "turn.started", turn="A"))
            if cross_stream:
                assert host.open_hook_sessions()[ident["run_id"]] == before
            else:
                assert host.open_hook_sessions()[ident["run_id"]]["turn_id"] == "A"
            assert host.db.execute("SELECT 1 FROM hook_seen_turns WHERE run=? AND turn='A'",
                                   (ident["run_id"],)).fetchone() == (1,)


@pytest.mark.parametrize("ack", [False, True], ids=["queued", "acknowledged"])
@pytest.mark.parametrize("adapter,opened_name,result,state", [
    (kimi_hook, "PermissionRequest", "PermissionResult", "approval_requested"),
    (claude_hook, "Elicitation", "ElicitationResult", "awaiting_reply"),
])
def test_replaying_unkeyed_wait_preserves_current_state(sandbox_route, adapter, opened_name, result, state, ack):
    core, host = sandbox_route
    opened = _submit_adapter_hook(core, adapter, opened_name, "2026-12-01T10:00:00Z")
    settled = _submit_adapter_hook(core, adapter, result, "2026-12-01T10:00:10Z")
    event = opened["events"][0]
    run, turn = event["payload"]["run_id"], event["payload"]["turn_id"]
    assert event["payload"]["request_id"] is settled["events"][0]["payload"]["request_id"] is None
    assert waiting_state(host.db, run, turn) is None
    if ack:
        host.acknowledge_many([event["event_id"], settled["events"][0]["event_id"]])
        assert host.peek() is None
    assert ingest_sandbox_hook_payload(core, opened)["accepted"] == 1
    assert waiting_state(host.db, run, turn) is None
    assert host.open_hook_sessions()[run]["work_state"] == "running"
    fresh = _submit_adapter_hook(core, adapter, opened_name, "2026-12-01T10:00:20Z")
    assert fresh["events"][0]["event_id"] != event["event_id"]
    assert waiting_state(host.db, run, turn) == state
    assert ingest_sandbox_hook_payload(core, settled)["accepted"] == 1
    assert waiting_state(host.db, run, turn) == host.open_hook_sessions()[run]["work_state"] == state


def test_upgrade_backfills_hook_wait_events_from_preexisting_queue(sandbox_route):
    core, host = sandbox_route
    opened = _submit_adapter_hook(core, kimi_hook, "PermissionRequest", "2026-12-01T10:00:00Z")
    settled = _submit_adapter_hook(core, kimi_hook, "PermissionResult", "2026-12-01T10:00:10Z")
    event = opened["events"][0]
    run, turn = event["payload"]["run_id"], event["payload"]["turn_id"]
    assert waiting_state(host.db, run, turn) is None

    # Simulate opening a pre-upgrade outbox DB where hook_wait_events did not yet exist.
    host.db.execute("DROP TABLE hook_wait_events")
    st = core.controller.state
    with Outbox(profile_outbox_path(st.profiles_root, st.active_profile_id)) as upgraded:
        upgraded.acknowledge_many([event["event_id"], settled["events"][0]["event_id"]])
        assert upgraded.peek() is None
        assert ingest_sandbox_hook_payload(core, opened)["accepted"] == 1
        assert waiting_state(upgraded.db, run, turn) is None
        assert upgraded.open_hook_sessions()[run]["work_state"] == "running"
