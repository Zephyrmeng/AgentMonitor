"""Regression coverage for concurrent hook requests and late keyed results."""
from __future__ import annotations

import pytest

from collector.adapters import claude_hook, codebuddy_hook, codex_hook, deepseek_harness_hook, workbuddy_hook
from collector.outbox import Outbox
from collector.redactor import Redactor
from shared.protocol import Reducer

NOW = "2026-12-09T00:00:00Z"


@pytest.mark.parametrize("adapter", [claude_hook, codex_hook, workbuddy_hook, codebuddy_hook, deepseek_harness_hook])
def test_parallel_approvals_use_persisted_exact_request_keys(tmp_path, adapter):
    db = tmp_path / "outbox.sqlite"
    redactor = Redactor()

    def observe(name, **fields):
        record = {"hook_event_name": name, "session_id": "session", "tool_name": "Bash", **fields}
        args = ("codex_cli", redactor) if adapter is codex_hook else (redactor,)
        with Outbox(db) as queue:
            return adapter.observe(record, *args, queue)

    first = observe("PermissionRequest", request_id="request-a", tool_use_id="call-a")
    second = observe("PermissionRequest")
    third = observe("PermissionRequest", request_id="request-c")
    observe("UserPromptSubmit")
    observe("PostToolUse", tool_use_id="call-a")
    observe("PostToolUse", tool_use_id="call-a")  # Duplicate must leave the unkeyed approval open.

    reducer = Reducer()
    with Outbox(db) as queue:
        events, _ = queue.peek_batch(32)
    for event in events:
        reducer.apply_event(event)
    pending = {item["request_id"] for item in reducer.build_snapshot(NOW)["pending_items"]}
    assert pending == {event["payload"]["request_id"] for event in (second, third)}
    assert first["payload"]["request_id"] not in pending

    result = observe("ApprovalResolved", request_id="request-c")
    assert result["payload"]["turn_id"] == third["payload"]["turn_id"]
    reducer.apply_event(result)
    assert {item["request_id"] for item in reducer.build_snapshot(NOW)["pending_items"]} == {
        second["payload"]["request_id"],
    }


@pytest.mark.parametrize("adapter", [claude_hook, codex_hook, workbuddy_hook, codebuddy_hook, deepseek_harness_hook])
def test_parallel_questions_settle_only_the_result_request(tmp_path, adapter):
    with Outbox(tmp_path / "outbox.sqlite") as queue:
        def observe(name, **fields):
            record = {"hook_event_name": name, "session_id": "session", **fields}
            args = ("codex_cli", Redactor()) if adapter is codex_hook else (Redactor(),)
            return adapter.observe(record, *args, queue)

        first = observe("Elicitation", request_id="req-a", elicitation_id="question-a")
        second = observe("Elicitation", request_id="req-b", elicitation_id="question-b")
        result = observe("ElicitationResult", elicitation_id="question-b")
        assert result["payload"]["request_id"] == second["payload"]["request_id"]
        reducer = Reducer()
        for event in queue.peek_batch(32)[0]:
            reducer.apply_event(event)
        pending, = reducer.build_snapshot(NOW)["pending_items"]
        assert pending["request_id"] == first["payload"]["request_id"]


def test_dsh_permission_denied_emits_valid_tool_failed_and_settles_approval(tmp_path):
    with Outbox(tmp_path / "outbox.sqlite") as queue:
        redactor = Redactor()
        req = deepseek_harness_hook.observe(
            {"hook_event_name": "PermissionRequest", "session_id": "dsh-s1",
             "tool_name": "Bash", "request_id": "req-deny", "tool_use_id": "call-deny"},
            redactor, queue,
        )
        assert req is not None
        denied = deepseek_harness_hook.observe(
            {"hook_event_name": "PermissionDenied", "session_id": "dsh-s1",
             "tool_name": "Bash", "tool_use_id": "call-deny"},
            redactor, queue,
        )
        assert denied is not None
        assert denied["event_type"] == "tool.failed"
        assert denied["payload"]["error_code"] == "denied"
        reducer = Reducer()
        for event in queue.peek_batch(16)[0]:
            reducer.apply_event(event)
        assert reducer.build_snapshot(NOW)["pending_items"] == []


def test_enqueue_passive_rejection_does_not_persist_unaccepted_identity(tmp_path):
    from collector._outbox_identity import passive_identity
    from shared.protocol import validate_event

    with Outbox(tmp_path / "full.sqlite", 1) as queue:
        ok = queue.emit("collector.heartbeat", {"status": "alive"})
        assert ok is not None
        queue.peek_batch(1)  # Mark the single entry in-flight so it cannot be evicted.
        passive = queue._make_envelope("turn.failed", {
            "source": "deepseek_harness", "project_id": "project-unmapped",
            "worktree_id": None, "task_id": None, "task_id_confirmed": False,
            "session_id": "s-p", "run_id": "r-passive-rejected",
            "turn_id": "turn-1", "request_id": None, "parent_run_id": None,
            "capabilities": {"approval_wait": "unsupported", "parent_relation": "supported"},
            "failure_reason": "unknown",
        })
        validate_event(passive)
        assert queue.enqueue_passive(passive) is False
        assert passive_identity(queue.db, "r-passive-rejected") is None


@pytest.mark.parametrize("adapter", [claude_hook, codex_hook, workbuddy_hook, codebuddy_hook, deepseek_harness_hook])
def test_replayed_resolution_preserves_parallel_approval_on_same_tool(tmp_path, adapter):
    db = tmp_path / "outbox.sqlite"

    def observe(name, **fields):
        record = {"hook_event_name": name, "session_id": "session", "tool_use_id": "shared", **fields}
        args = ("codex_cli", Redactor()) if adapter is codex_hook else (Redactor(),)
        with Outbox(db) as queue:
            return adapter.observe(record, *args, queue)

    first = observe("PermissionRequest", request_id="A")["payload"]
    second = observe("PermissionRequest", request_id="B")["payload"]
    for _ in range(2):
        result = observe("ApprovalResolved", request_id="A")["payload"]
        assert (result["turn_id"], result["request_id"]) == (first["turn_id"], first["request_id"])
    observe("ApprovalResolved")  # The shared tool key alone is ambiguous even after A closes.
    observe("PostToolUse")
    reducer = Reducer()
    with Outbox(db) as queue:
        for event in queue.peek_batch(32)[0]:
            reducer.apply_event(event)
    pending, = reducer.build_snapshot(NOW)["pending_items"]
    assert pending["request_id"] == second["request_id"]
    assert observe("ApprovalResolved", request_id="B")["payload"]["request_id"] == second["request_id"]


def test_history_eviction_keeps_settled_key_while_its_tool_is_shared(tmp_path, monkeypatch):
    from collector import _hook_waits

    monkeypatch.setattr(_hook_waits, "_HISTORY_LIMIT", 1)
    with Outbox(tmp_path / "outbox.sqlite") as queue:
        def observe(kind, **fields):
            return claude_hook.observe({"hook_event_name": kind, "session_id": "s", **fields}, Redactor(), queue)

        observe("PermissionRequest", request_id="A", tool_use_id="shared")
        second = observe("PermissionRequest", request_id="B", tool_use_id="shared")
        observe("ApprovalResolved", request_id="A")
        for request in ("other1", "other2"):
            observe("ApprovalResolved", request_id=request)
        assert queue.db.execute("SELECT COUNT(*) FROM hook_waits WHERE resolved>0").fetchone() == (2,)
        observe("ApprovalResolved", tool_use_id="shared")
        observe("ApprovalResolved", request_id="A", tool_use_id="shared")
        reducer = Reducer()
        for event in queue.peek_batch(32)[0]:
            reducer.apply_event(event)
        pending, = reducer.build_snapshot(NOW)["pending_items"]
        assert pending["request_id"] == second["payload"]["request_id"]
        observe("ApprovalResolved", request_id="B")
        assert queue.db.execute("SELECT COUNT(*) FROM hook_waits WHERE resolved>0").fetchone() == (1,)


def test_unknown_primary_cannot_claim_the_tool_only_wait_on_a_shared_call(tmp_path):
    with Outbox(tmp_path / "outbox.sqlite") as queue:
        def observe(name, **fields):
            return claude_hook.observe({"hook_event_name": name, "session_id": "s", "tool_use_id": "shared",
                                        **fields}, Redactor(), queue)
        observe("PermissionRequest", request_id="A")
        tool_only = observe("PermissionRequest")
        observe("ApprovalResolved", request_id="A")
        observe("ApprovalResolved", request_id="unseen")
        reducer = Reducer()
        for event in queue.peek_batch(16)[0]:
            reducer.apply_event(event)
        pending, = reducer.build_snapshot(NOW)["pending_items"]
        assert pending["request_id"] == tool_only["payload"]["request_id"]
