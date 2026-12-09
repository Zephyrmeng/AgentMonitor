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
