"""Projection and control regressions at idle and terminal boundaries."""
import json
from types import SimpleNamespace

import pytest

from collector.hook_cli import observe_record
from collector.outbox import Outbox
from collector.dsh_projcache_poller import DshProjcachePoller
from collector.redactor import Redactor, alias
from desktop_runtime._core_control_ops import core_observe_local_resolution, core_observe_raw_hook_settlement
from desktop_runtime.control_gate import ApprovalGate
from shared.protocol import Reducer


@pytest.mark.parametrize("idle_frame", [
    {"status": "idle"},
    {"rows": {"turnBoundary": {"val": {"openTurnStartSeq": None, "lastTurnEnd": {"reason": {"kind": "other-pause"}}}}}},
])
def test_idle_projection_settles_only_an_explicitly_cleared_question(tmp_path, idle_frame):
    sessions = tmp_path / "storages/session_projcache/sessions"
    sessions.mkdir(parents=True)
    path = sessions / "session.json"
    poller = DshProjcachePoller(dsh_dir=tmp_path)
    reducer = Reducer()
    assert poller.poll(now=100) == []
    path.write_text(json.dumps({"seq": 1, "rows": {"userQuestions": {"active": [{"id": "q", "state": "open"}]}}}))
    opened = poller.poll(now=101)
    assert opened[-1]["event_type"] == "reply.requested"
    for e in opened:
        reducer.apply_event(e)
    pending, = reducer.build_snapshot("2026-12-09T00:00:00Z")["pending_items"]
    path.write_text(json.dumps({"seq": 2, "status": "running"}))
    assert poller.poll(now=101.5) == []
    path.write_text(json.dumps({"seq": 2, **idle_frame}))
    assert poller.poll(now=102) == []
    rows = idle_frame.get("rows", {})
    path.write_text(json.dumps({"seq": 3, **idle_frame, "rows": {**rows, "userQuestions": {"active": [{"id": "q"}]}}}))
    assert poller.poll(now=102.5) == []
    path.write_text(json.dumps({"seq": 4, **idle_frame, "rows": {**rows, "userQuestions": {"active": []}}}))
    events = poller.poll(now=103)
    assert [e["event_type"] for e in events] == ["reply.received", "run.idle"]
    for field in ("turn_id", "request_id"):
        assert events[0]["payload"][field] == pending[field]
    for e in events:
        reducer.apply_event(e)
    snapshot = reducer.build_snapshot("2026-12-09T00:00:00Z")
    assert snapshot["pending_items"] == []
    assert snapshot["runs"][0]["work_state"] == "idle"


@pytest.mark.parametrize("invalid_time", ["unparseable", "", None, 123, "2099-01-01T00:00:00Z"])
def test_invalid_raw_terminal_time_preserves_run_approvals(tmp_path, invalid_time, monkeypatch):
    gate = ApprovalGate(tmp_path, enabled=True, clock=lambda: 2000.0)
    run = alias("run", "deepseek_harness", "session")
    for key in ("A", "B"):
        ack = gate.admit_and_register({
            "action_id": key, "request_id": key, "run_id": run, "source": "deepseek_harness",
            "action_kind": "approval", "title": "Pending", "created_at": "2026-12-09T00:00:00Z",
            "expires_at": "2026-12-09T00:02:00Z",
        }, has_online_client=True, bind=True)
        assert ack["admitted"]
    core = SimpleNamespace(control_gate=gate)
    record = {"session_id": "session", "hook_event_name": "Stop", "tool_use_id": "B", "observed_at": invalid_time}
    monkeypatch.setenv("AGENT_MONITOR_DSH_DIR", str(tmp_path / "dsh"))
    with Outbox(tmp_path / "queue.sqlite", clock=lambda: "2026-12-09T00:00:10Z") as queue:
        observe_record(record, "dsh", Redactor(), queue)
    with Outbox(tmp_path / "queue.sqlite") as queue:
        event, = queue.peek_batch(8)[0]
    assert event["event_type"] == "turn.ended" and event["payload"]["run_id"] == run
    assert core_observe_raw_hook_settlement(core, "dsh", record, [event]) == []
    core._raw_hook_settled_at.clear()
    assert core_observe_local_resolution(core, [event]) == []
    assert {a["action_id"] for a in gate.project_state_for_device("control")["pending_actions"]} == {"A", "B"}
    assert core_observe_raw_hook_settlement(core, "dsh", {**record, "request_id": "A"}) == ["A"]
    assert gate.resolve_locally(run_id=run, terminal=True, admission_id=ack["admission_id"],
                                control_epoch=ack["control_epoch"], settled_at="unparseable") == ["B"]
