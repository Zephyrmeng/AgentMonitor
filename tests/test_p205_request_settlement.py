"""Regression coverage for concurrent hook requests and late keyed results."""
from __future__ import annotations

import json

import pytest

from collector.adapters import claude_hook, codebuddy_hook, codex_hook, deepseek_harness_hook, workbuddy_hook
from collector.outbox import Outbox
from collector.redactor import Redactor
from shared.protocol import Reducer
from desktop_runtime._hook_ipc_fallback import ingest_sandbox_hook_payload
from hook_ipc_support import _sandbox_submission, assert_hook_projection, sandbox_route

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

        def history_size():
            return queue.db.execute("SELECT COUNT(*) FROM hook_waits WHERE resolved>0").fetchone()[0]

        assert history_size() == 3  # All three keys belong to a live session.
        observe("ApprovalResolved", tool_use_id="shared")
        observe("ApprovalResolved", request_id="A", tool_use_id="shared")
        reducer = Reducer()
        for event in queue.peek_batch(32)[0]:
            reducer.apply_event(event)
        pending, = reducer.build_snapshot(NOW)["pending_items"]
        assert pending["request_id"] == second["payload"]["request_id"]
        observe("ApprovalResolved", request_id="B")
        assert history_size() == 4
        queue.acknowledge_many([row[0] for row in queue.db.execute("SELECT id FROM queue").fetchall()])
        assert history_size() == 4  # Active, without an open wait or queued evidence.
        observe("ApprovalResolved", request_id="last")
        observe("SessionEnd")
        assert history_size() == 5  # Closed but still queued.
        queue.acknowledge_many([row[0] for row in queue.db.execute("SELECT id FROM queue").fetchall()])
        assert history_size() == 1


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


@pytest.mark.parametrize(("host", "source", "originator", "tool", "pre", "settlement_at"), [
    ("codex_cli", " exec ", None, "request_user_input_async", "tool.started", None),
    ("codex_cli", None, " codex_exec ", "request_user_input_async", "tool.started", None),
    ("codex", None, None, "request_user_input_async", "tool.started", None),  # SQLite metadata only
    ("codex_cli", "cli", "codex_cli_rs", "request_user_input_async", "reply.requested", "Stop"),
    ("codex_desktop", "vscode", "Codex Desktop", "request_user_input_async", "reply.requested", "SessionEnd"),
    ("codex_cli", "exec", "codex_exec", "request_user_input", "reply.requested", "PostToolUse"),
])
def test_codex_input_tool_lifecycle(tmp_path, monkeypatch, host, source, originator, tool, pre, settlement_at):
    from collector.hook_cli import observe_record
    from test_local_titles import _make_codex_state_db

    monkeypatch.setenv("AGENT_MONITOR_CODEX_DIR", str(tmp_path))
    monkeypatch.delenv("AGENT_MONITOR_CODEX_SOURCE", raising=False)
    if host == "codex":
        _make_codex_state_db(tmp_path / "state_5.sqlite", [("session", "exec", "codex_exec", None, None, None)])
    record = {"session_id": "session", "turn_id": "turn", "source": source, "originator": originator}
    with Outbox(":memory:") as queue:
        def observe(name, **fields):
            observe_record({**record, "hook_event_name": name, **fields}, host, Redactor(), queue)

        observe("UserPromptSubmit")
        call = {"tool_name": tool, "tool_use_id": "call"}
        observe("PreToolUse", **call)
        observe("PostToolUse", **call, tool_response={"accepted": True})
        if settlement_at != "SessionEnd":
            observe("Stop")
        observe("SessionEnd")
        events = queue.peek_batch(16)[0]
        expected = ["turn.started", pre, "reply.received" if settlement_at == "PostToolUse" else "tool.finished"]
        if settlement_at in ("Stop", "SessionEnd"):
            expected.append("reply.received")
        if settlement_at != "SessionEnd":
            expected.append("turn.ended")
        assert [ev["event_type"] for ev in events] == [*expected, "run.completed"]
        if settlement_at:
            resolution, = [ev for ev in events if ev["event_type"] == "reply.received"]
            assert resolution["payload"]["request_id"] == events[1]["payload"]["request_id"]
        assert queue.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)


@pytest.mark.parametrize("terminal", ["turn.ended", "run.cancelled"])
@pytest.mark.parametrize("capacity", [4, 5, 12])
def test_reconciler_writes_settlements_and_session_atomically(terminal, capacity):
    from collector._hook_waits import WaitContext

    ident = Redactor().independent("codex_cli", "stale", None)
    run = ident["run_id"]
    with Outbox(":memory:", capacity) as queue:
        for turn, kind, request in [("A", "reply.requested", "old"), ("B", "reply.requested", "key"),
                                    ("B", "approval.requested", "key")]:
            if turn == "B" and kind == "reply.requested":
                queue.observe_hook(ident, "turn.started", turn=turn)
            queue.observe_hook(ident, kind, turn=turn, request=request, wait_context=WaitContext((request,), None))
        before = queue.open_hook_sessions()[run]
        if terminal == "run.cancelled":
            result = queue.cancel_stale_session(run)
        else:
            result = queue.reconcile_hook_session(run, terminal)
        events = queue.peek_batch(16)[0]
        pending = queue.db.execute("SELECT request FROM hook_waits WHERE resolved=0 ORDER BY request").fetchall()
        if capacity < 6:
            assert result is None and queue.open_hook_sessions()[run] == before
            assert [e["event_type"] for e in events] == ["reply.requested", "turn.started", "reply.requested",
                                                        "approval.requested"]
            assert pending == [("key",), ("key",), ("old",)]
        else:
            assert result == events[-1] and run not in queue.open_hook_sessions()
            expected = [("approval.resolved", "B"), ("reply.received", "B")]
            if terminal == "run.cancelled":
                expected.insert(0, ("reply.received", "A"))
            assert [(e["event_type"], e["payload"]["turn_id"]) for e in events[4:]] == [*expected, (terminal, "B")]
            assert all(e["observed_at"] == result["observed_at"] for e in events[4:])
            assert pending == ([] if terminal == "run.cancelled" else [("old",)])
            assert queue.db.execute("SELECT COUNT(*) FROM hook_waits WHERE resolved>0").fetchone() == (len(expected),)


def test_historical_lan_relay_rebuild_without_reply_received(tmp_path):
    from contextlib import closing
    from relay.store import EventStore

    path = tmp_path / "lan-relay.sqlite"
    with Outbox(":memory:") as source, closing(EventStore(path)) as store:
        ident = Redactor().independent("codex_cli", "historical-exec", None)
        history = [source.emit(kind, dict(ident, turn_id="A", request_id=request)) for kind, request in [
            ("turn.started", None), ("reply.requested", "async-call"), ("tool.finished", "async-call"),
            ("turn.ended", None), ("run.completed", None),
        ]]
        store.append(history, NOW)
    with closing(EventStore(path)) as restored:
        reducer = restored.restore_reducer(stale_seconds=90)
        snapshot = reducer.build_snapshot(NOW)
        assert snapshot["pending_items"] == [] and snapshot["runs"][0]["work_state"] == "completed"
        assert all(row["is_replay"] and not row["should_alert"] for row in reducer.timeline)


@pytest.mark.parametrize("kind", ["turn.ended", "run.completed"])
def test_unkeyed_terminal_update_retains_keyed_history_and_removes_unkeyed_rows(kind):
    from collector._hook_waits import WaitContext, update_wait

    ident = Redactor().independent("codex_cli", "raw", None)
    with Outbox(":memory:") as queue:
        for turn in ("A", "B"):
            queue.observe_hook(ident, "turn.started", turn=turn)
            for key in (None, "known"):
                queue.observe_hook(ident, "reply.requested", turn=turn, request=key, wait_context=WaitContext((), None))
        event = queue._make_envelope(kind, dict(ident, turn_id="B", request_id=None))
        with queue.transaction():
            update_wait(queue.db, event)
        rows = queue.db.execute("SELECT turn,request,resolved>0 FROM hook_waits ORDER BY turn,request").fetchall()
        expected = [("A", "known", 1)] if kind == "run.completed" else [("A", "", 0), ("A", "known", 0)]
        assert rows == [*expected, ("B", "known", 1)]


def test_keyed_terminal_covers_both_exact_types_and_deduplicates_other_settlements():
    from collector._hook_waits import WaitContext

    ident = Redactor().independent("codex_cli", "keyed", None)
    with Outbox(":memory:") as queue:
        for key in ("exact", "other"):
            for kind in ("reply.requested", "approval.requested"):
                queue.observe_hook(ident, kind, turn="A", request=key, wait_context=WaitContext((key,), None))
        queue.observe_hook(ident, "turn.ended", turn="A", request="exact",
                           wait_context=WaitContext(("other",), None, settle=("approval.resolved",)))
        tail = queue.peek_batch(8)[0][4:]
        assert [(ev["event_type"], ev["payload"]["request_id"]) for ev in tail] == [
            ("approval.resolved", "other"), ("reply.received", "other"), ("turn.ended", "exact")]
        assert queue.db.execute("SELECT count(*) FROM hook_waits WHERE resolved>0").fetchone() == (4,)


@pytest.mark.parametrize("capacity", [1, 2])
@pytest.mark.parametrize("kind", ["turn.ended", "turn.failed", "stop_failure", "run.completed", "run.failed", "run.cancelled"])
def test_acked_waits_outnumber_empty_fifo(capacity, kind):
    ident = Redactor().independent("claude_code", "bounded", None)
    reducer = Reducer()
    with Outbox(":memory:", capacity) as queue:
        for n in range(3):
            wait = queue.observe_hook(ident, "reply.requested", turn="A", request=str(n))
            reducer.apply_event(wait)
            queue.acknowledge(wait["event_id"])
        event = queue.observe_hook(ident, kind, turn="A")
        batch, _ = queue.peek_batch(8)
        assert [ev["event_type"] for ev in batch] == ["reply.received"] * (capacity - 1) + [kind]
        assert event == batch[-1]
        results = [reducer.apply_event(ev) for ev in batch]
        assert results[-1].applied and results[-1].should_alert == (kind != "run.cancelled")
        assert queue.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)
        pending = reducer.build_snapshot(NOW)["pending_items"]
        expected = [] if kind.startswith("run.") else [str(n) for n in range(capacity - 1, 3)]
        assert [item["request_id"] for item in pending] == expected


def test_direct_import_keyed_run_terminal_settles_scope_and_rejects_late_requests():
    from collector._hook_waits import WaitContext

    ident = Redactor().independent("claude_code", "import", None)
    with Outbox(":memory:") as queue:
        for turn in ("A", "B"):
            queue.observe_hook(ident, "turn.started", turn=turn)
            for request in (None, "exact", "other"):
                queue.observe_hook(ident, "reply.requested", turn=turn, request=request, wait_context=WaitContext((), None))
        terminal = queue._make_envelope("run.completed", dict(ident, turn_id="B", request_id="exact"))
        assert queue.enqueue(terminal)
        assert queue.db.execute("SELECT turn,state,closed FROM hook_sessions").fetchone() == ("B", "completed", 1)
        for turn in ("B", "A"):
            late = queue._make_envelope("approval.requested", dict(ident, turn_id=turn, request_id="late"))
            assert queue.enqueue(late, hook_wait_hints=WaitContext(("late",), None))
        rows = queue.db.execute("SELECT turn,request,resolved>0 FROM hook_waits ORDER BY turn,request,kind").fetchall()
        assert rows == [("A", "exact", 1), ("A", "other", 1), ("B", "exact", 1), ("B", "exact", 1), ("B", "other", 1)]


def test_qwen_stop_settles_direct_keyed_question():
    from collector.adapters import qwen_hook

    with Outbox(":memory:") as queue:
        record = {"session_id": "qwen", "tool_name": "ask_user_question", "request_id": "q1"}
        wait = qwen_hook.observe(dict(record, hook_event_name="PreToolUse"), Redactor(), queue)
        assert queue.db.execute("SELECT request FROM hook_waits WHERE resolved=0").fetchall() == [(wait["payload"]["request_id"],)]
        qwen_hook.observe({"session_id": "qwen", "hook_event_name": "Stop"}, Redactor(), queue)
        batch = queue.peek_batch(4)[0]
        assert [ev["event_type"] for ev in batch] == ["reply.requested", "reply.received", "turn.ended"]
        assert batch[1]["payload"]["request_id"] == wait["payload"]["request_id"]
        assert queue.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)


@pytest.mark.parametrize(("host", "source", "originator", "expected"), [
    ("codex_desktop", None, None, "reply.requested"),
    ("codex", " CODEX_DESKTOP ", None, "reply.requested"),
    ("codex", " CODEX DESKTOP ", None, "reply.requested"),
    ("codex", None, " CODEX DESKTOP ", "reply.requested"),
    ("codex", "cli", None, "reply.requested"),
    ("codex", "vscode", None, "reply.requested"),
    ("codex", {}, "codex_cli_rs", "reply.requested"),
    ("codex", {}, "codex_cli", "reply.requested"),
    ("codex", {}, "Codex Desktop", "reply.requested"),
    ("codex_desktop", " ExEc ", "Codex Desktop", "tool.started"),
    ("codex", "vscode", " CODEX_EXEC ", "tool.started"),
    ("codex", {}, None, "tool.started"),
])
def test_codex_current_mode_precedes_historical_exec(host, source, originator, expected, monkeypatch):
    from collector.local_titles import CodexLocalMetadata

    monkeypatch.delenv("AGENT_MONITOR_CODEX_SOURCE", raising=False)
    with Outbox(":memory:") as queue:
        event = codex_hook.observe(
            {"session_id": "mode", "source": source, "originator": originator,
             "hook_event_name": "PreToolUse", "tool_name": "request_user_input_async"},
            host, Redactor(), queue, metadata_lookup=lambda _: CodexLocalMetadata(source="codex_cli", non_interactive=True),
        )
        assert event["event_type"] == expected


@pytest.mark.parametrize("producer", ["desktop-hook-settlement", "late-hook"])
@pytest.mark.parametrize("early_close", [True, False])
def test_imported_resolution_preserves_newer_unkeyed_wait(producer, early_close):
    from collector._hook_waits import WaitContext

    ident = Redactor().independent("codex_cli", "reopened", None)
    with Outbox(":memory:") as queue:
        for second, kind in [(1, "reply.requested"), (2, "reply.received"), (4, "reply.requested"), (3, "reply.received")]:
            if second == 2 and not early_close:
                continue
            ev = queue._make_envelope(kind, dict(ident, turn_id="A", request_id=None))
            ev["observed_at"] = f"2026-12-01T00:00:0{second}Z"
            if second == 3:
                ev["producer_id"] = producer
            queue.enqueue(ev, hook_wait_hints=WaitContext((), None))
        assert queue.db.execute("SELECT request FROM hook_waits WHERE resolved=0").fetchall() == [("",)]


def test_collector_rejects_first_unseen_historical_request_after_run_reopens():
    ident = Redactor().independent("codex_cli", "cutoff", None)
    seconds = iter([1, 3, 5, 2, 6])
    with Outbox(":memory:", clock=lambda: f"2026-12-01T00:00:0{next(seconds)}Z") as queue:
        queue.observe_hook(ident, "turn.started", turn="A")
        queue.observe_hook(ident, "run.completed", turn="A")
        queue.observe_hook(ident, "turn.started", turn="B")
        queue.observe_hook(ident, "reply.requested", turn="old", request="late")
        queue.observe_hook(ident, "reply.requested", turn="B", request="current")
        assert queue.db.execute("SELECT turn,request FROM hook_waits WHERE resolved=0").fetchall() == [("B", "current")]


def test_capacity_one_run_terminal_with_more_than_a_thousand_acked_waits():
    ident = Redactor().independent("codex_cli", "large-run", None)
    with Outbox(":memory:", 1) as queue:
        for n in range(1025):
            wait = queue.observe_hook(ident, "reply.requested", turn="A", request=str(n))
            queue.acknowledge(wait["event_id"])
        end = queue.observe_hook(ident, "run.completed", turn="A")
        assert end and queue.peek_batch(2)[0] == [end]
        assert queue.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)
        assert queue.db.execute("SELECT closed,state FROM hook_sessions").fetchone() == (1, "completed")


@pytest.mark.parametrize("current", [None, "A"])
def test_run_terminal_expands_only_over_registered_turns(current):
    from collector._hook_waits import WaitContext

    ident = Redactor().independent("codex_cli", "scope", None)
    with Outbox(":memory:") as queue:
        if current:
            for turn in ("retired", current):
                queue.observe_hook(ident, "turn.started", turn=turn)
        for turn in ("A", "B", "retired"):
            wait = queue._make_envelope("reply.requested", dict(ident, turn_id=turn, request_id="key"))
            assert queue.enqueue(wait, hook_wait_hints=WaitContext(("key",), None))
        if current:
            queue.observe_hook(ident, "approval.requested", turn="A")
        terminal = queue.observe_hook(ident, "run.completed", turn="A")
        batch = queue.peek_batch(16)[0]
        assert batch[-1] == terminal
        resolved = [(ev["event_type"], ev["payload"]["turn_id"]) for ev in batch
                    if ev["event_type"] in ("reply.received", "approval.resolved")]
        covered = ["A", "retired"] if current else ["A"]
        assert resolved == [("reply.received", turn) for turn in covered]
        assert queue.db.execute("SELECT turn FROM hook_closed_turns ORDER BY turn").fetchall() == [(t,) for t in covered]
        pending = queue.db.execute("SELECT turn FROM hook_waits WHERE resolved=0 ORDER BY turn").fetchall()
        assert pending == ([("B",)] if current else [("B",), ("retired",)])


@pytest.mark.parametrize("resolution,wait_kind", [("reply.received", "reply.requested"),
                                                 ("approval.resolved", "approval.requested")])
@pytest.mark.parametrize("same_stream", [False, True])
def test_resolution_first_survives_restart_and_admits_only_newer_unkeyed_request(tmp_path, resolution, wait_kind, same_stream):
    path = tmp_path / "order.sqlite"
    ident = Redactor().independent("qwen_code", "resolution-first", None)
    with Outbox(path) as source:
        closed = source._make_envelope(resolution, dict(ident, turn_id="A", request_id=None))
        closed.update(seq=5, observed_at="2026-12-01T00:00:05Z")
        assert source.enqueue(closed)
        source.acknowledge(closed["event_id"])
    with Outbox(path) as queue:
        for seq, second, expected in [(4, 8 if same_stream else 5, []), (6, 1 if same_stream else 6, [("",)])]:
            wait = queue._make_envelope(wait_kind, closed["payload"])
            wait.update(seq=seq, observed_at=f"2026-12-01T00:00:0{second}Z")
            if same_stream:
                wait["producer_epoch"] = closed["producer_epoch"]
            assert queue.enqueue(wait)
            assert queue.db.execute("SELECT request FROM hook_waits WHERE resolved=0").fetchall() == expected


def test_early_unkeyed_turn_terminal_keeps_later_cross_stream_open():
    ident = Redactor().independent("qwen_code", "order", None)
    with Outbox(":memory:", clock=lambda: "2026-12-01T00:00:05Z") as queue:
        queue.observe_hook(ident, "reply.requested", turn="A")
        terminal = queue._make_envelope("turn.ended", dict(ident, turn_id="A", request_id=None))
        terminal.update(producer_epoch="other", observed_at="2026-12-01T00:00:04Z")
        assert queue.enqueue(terminal)
        assert queue.db.execute("SELECT request FROM hook_waits WHERE resolved=0").fetchall() == [("",)]


def test_earlier_resolution_from_another_stream_retains_its_sequence_fence():
    ident = Redactor().independent("codex_cli", "two-resolvers", None)
    with Outbox(":memory:") as queue:
        reducer = Reducer()
        for producer, seq, at, kind in [("B", 1, 5, "reply.received"), ("A", 8, 4, "reply.received"),
                                       ("A", 7, 6, "reply.requested"), ("A", 9, 7, "reply.requested")]:
            ev = queue._make_envelope(kind, dict(ident, turn_id="turn", request_id=None))
            ev.update(producer_id=producer, seq=seq, observed_at=f"2026-12-01T00:00:0{at}Z")
            assert queue.enqueue(ev)
            reducer.apply_event(ev)
            count = queue.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone()[0]
            assert count == len(reducer.build_snapshot(NOW)["pending_items"]) == int(seq == 9)


def test_cross_stream_resolution_only_removes_openings_with_eligible_timestamps():
    from collector._hook_waits import WaitContext

    ident = Redactor().independent("qwen_code", "skew", None)
    with Outbox(":memory:") as queue:
        reducer = Reducer()
        for producer, seq, at, kind in [("A", 1, 8, "reply.requested"), ("A", 2, 4, "reply.requested"),
                                       ("B", 1, 6, "reply.received"), ("A", 3, 3, "reply.received")]:
            ev = queue._make_envelope(kind, dict(ident, turn_id="A", request_id=None))
            ev.update(producer_id=producer, seq=seq, observed_at=f"2026-12-01T00:00:0{at}Z")
            assert queue.enqueue(ev, hook_wait_hints=WaitContext((), None))
            reducer.apply_event(ev)
            expected = int(seq != 3)
            assert len(reducer.build_snapshot(NOW)["pending_items"]) == expected
            assert queue.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (expected,)


def test_collector_seals_equal_or_earlier_turn_starts_after_run_closure():
    ident = Redactor().independent("codex_cli", "seal-parity", None)
    # Case 1: equal timestamp turn.started after run.completed
    t1 = iter([1, 5, 5, 6])
    with Outbox(":memory:", clock=lambda: f"2026-12-01T00:00:0{next(t1)}Z") as q:
        q.observe_hook(ident, "turn.started", turn="A")
        q.observe_hook(ident, "run.completed", turn="A")
        q.observe_hook(ident, "turn.started", turn="B")
        q.observe_hook(ident, "reply.requested", turn="B", request="r-b")
        red = Reducer()
        for ev in q.peek_batch(16)[0]:
            red.apply_event(ev)
        assert q.db.execute("SELECT turn,state FROM hook_sessions").fetchone() == ("A", "completed")
        assert q.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)
        snap = red.build_snapshot(NOW)
        assert snap["pending_items"] == [] and snap["runs"][0]["work_state"] == "completed"

    # Case 2: future D@7 opens, then late B@3 starts and requests at @8
    t2 = iter([1, 5, 7, 3, 8])
    with Outbox(":memory:", clock=lambda: f"2026-12-01T00:00:0{next(t2)}Z") as q:
        q.observe_hook(ident, "turn.started", turn="A")
        q.observe_hook(ident, "run.completed", turn="A")
        q.observe_hook(ident, "turn.started", turn="D")
        q.observe_hook(ident, "turn.started", turn="B")
        q.observe_hook(ident, "reply.requested", turn="B", request="r-late")
        red = Reducer()
        for ev in q.peek_batch(16)[0]:
            red.apply_event(ev)
        assert q.db.execute("SELECT turn,state FROM hook_sessions").fetchone() == ("D", "running")
        assert q.db.execute("SELECT count(*) FROM hook_waits WHERE resolved=0").fetchone() == (0,)
        snap = red.build_snapshot(NOW)
        assert snap["pending_items"] == [] and snap["runs"][0]["turn_id"] == "D"


def test_direct_rejected_keyed_terminal_records_rejected_critical():
    ident = Redactor().independent("codex_cli", "direct-reject-count", None)
    with Outbox(":memory:", max_queue_size=1, clock=lambda: NOW) as q:
        assert q.observe_hook(ident, "approval.requested", turn="A", request="k1") is not None
        assert q.observe_hook(ident, "turn.failed", turn="A", request="k1") is None
        assert q.stats() == {"rejected_critical": 1}


def test_late_start_for_previously_admitted_turn_does_not_seal_it():
    ident = Redactor().independent("codex_cli", "no-retro-seal", None)
    times = iter([1, 5, 7, 9, 3, 10])
    with Outbox(":memory:", clock=lambda: f"2026-12-01T00:00:{next(times):02d}Z") as q:
        q.observe_hook(ident, "turn.started", turn="A")
        q.observe_hook(ident, "run.completed", turn="A")
        q.observe_hook(ident, "turn.started", turn="D")
        q.observe_hook(ident, "turn.started", turn="E")
        q.observe_hook(ident, "turn.started", turn="D")
        q.observe_hook(ident, "reply.requested", turn="D", request="r-d")
        red = Reducer()
        for ev in q.peek_batch(16)[0]:
            red.apply_event(ev)
        assert len(red.build_snapshot(NOW)["pending_items"]) == 1
        assert q.db.execute("SELECT turn,request FROM hook_waits WHERE resolved=0").fetchall() == [("D", "r-d")]


def test_subagent_resume_without_turn_started_reopens_hook_session_for_liveness():
    from collector.liveness import find_stale_codex_sessions

    times = iter([
        "2026-12-10T18:44:26Z",
        "2026-12-10T18:47:09Z",
        "2026-12-10T18:53:25Z",
        "2026-12-10T18:53:30Z",
        "2026-12-10T18:55:00Z",
    ])
    redactor = Redactor()
    with Outbox(":memory:", clock=lambda: next(times)) as q:
        base = {"session_id": "01a2613f-fcc3-7590-8c5e-74166bd3f6ed", "agent_id": "sub-1", "agent_type": "default"}
        ev1 = codex_hook.observe({**base, "hook_event_name": "SubagentStart", "turn_id": "t1"}, "codex_cli", redactor, q)
        codex_hook.observe({**base, "hook_event_name": "SubagentStop", "turn_id": "t1"}, "codex_cli", redactor, q)
        assert q.open_codex_sessions() == {}
        # Subagent resumes on a brand-new turn_id directly via PreToolUse/PostToolUse (no UserPromptSubmit).
        ev2 = codex_hook.observe(
            {**base, "hook_event_name": "PreToolUse", "turn_id": "t2", "tool_name": "exec_command"},
            "codex_cli", redactor, q,
        )
        codex_hook.observe(
            {**base, "hook_event_name": "PostToolUse", "turn_id": "t2", "tool_name": "exec_command"},
            "codex_cli", redactor, q,
        )
        open_sessions = q.open_codex_sessions()
        run_id = ev1["payload"]["run_id"]
        assert run_id in open_sessions
        assert open_sessions[run_id]["turn_id"] == ev2["payload"]["turn_id"]
        assert open_sessions[run_id]["raw_session_id"] == "01a2613f-fcc3-7590-8c5e-74166bd3f6ed"
        stale = find_stale_codex_sessions(open_sessions, set(), now="2026-12-10T18:55:00Z", grace_seconds=45.0)
        assert stale == [run_id]
        cancelled = q.cancel_stale_session(run_id)
        assert cancelled is not None and cancelled["payload"]["turn_id"] == ev2["payload"]["turn_id"]
        red = Reducer()
        for ev in q.peek_batch(16)[0]:
            red.apply_event(ev)
        assert red.build_snapshot("2026-12-10T18:55:00Z")["runs"][0]["work_state"] == "cancelled"


@pytest.mark.parametrize("path", ["direct", "ipc", "ipc-no-snapshot"])
@pytest.mark.parametrize("steps,expected", [
    pytest.param([("run.completed", "A", 5), ("tool.started", "B", 10), ("reply.requested", "C", 11),
                  ("tool.finished", "B", 12), ("run.completed", "B", 13)], ("C", "awaiting_reply"), id="H1"),
    pytest.param([("turn.started", "A", 1), ("turn.ended", "A", 2), ("tool.finished", "A", 10),
                  ("tool.started", "B", 5, "other")], ("B", "running"), id="H2"),
    pytest.param([("turn.started", "B", 10), ("tool.started", "C", 10, "other"),
                  ("tool.started", "C", 11, "other")], ("B", "running"), id="H3-A"),
    pytest.param([("turn.started", "B", 10), ("tool.finished", "A", 5),
                  ("tool.finished", "A", 12)], ("A", "running"), id="H3-B-same"),
    pytest.param([("turn.started", "B", 10), ("tool.finished", "A", 5, "other"),
                  ("tool.finished", "A", 12, "other")], ("B", "running"), id="H3-B-cross"),
    pytest.param([("run.completed", "A", 5), ("tool.started", "B", 5),
                  ("reply.requested", "B", 8)], ("A", "completed"), id="H4-equal"),
    pytest.param([("run.completed", "A", 5), ("tool.started", "D", 7), ("reply.requested", "B", 3),
                  ("reply.requested", "B", 9)], ("D", "running"), id="H4-late"),
    pytest.param([("turn.started", "A", 1), ("reply.received", "B", 2),
                  ("reply.requested", "B", 3)], ("A", "running"), id="H5-key"),
    pytest.param([("turn.started", "A", 1), ("turn.ended", "A", 2), ("reply.received", "C", 3),
                  ("reply.requested", "C", 4)], ("A", "turn_ended"), id="H5-closed"),
    pytest.param([("turn.started", "A", 1), ("approval.resolved", "B", 4),
                  ("approval.requested", "B", 3, "other")], ("A", "running"), id="H5-unkeyed"),
    pytest.param([("turn.started", "B", 10), ("reply.requested", "C", 10, "other"),
                  ("run.completed", "B", 12)], ("B", "completed"), id="M1"),
    pytest.param([("reply.requested", "B", 2), ("reply.received", "B", 3)], ("B", "running"), id="M2"),
    pytest.param([("run.idle", "A", 1), ("reply.requested", "A", 4),
                  ("reply.received", "A", 3, "other")], ("A", "idle"), id="stale-resolution"),
    pytest.param([("approval.requested", "A", 2), ("approval.requested", "A", 8),
                  ("approval.requested", "A", 4), ("approval.resolved", "A", 5, "other"),
                  ("approval.resolved", "A", 9)], ("A", "running"), id="repeated-unkeyed-order"),
    pytest.param([("turn.started", "A", 1), ("reply.received", "B", 2), ("run.completed", "A", 3),
                  ("tool.started", "B", 4)], ("A", "completed"), id="seal-result-only-turn"),
    pytest.param([("turn.started", "A", 1), ("reply.received", "B", 2),
                  ("tool.started", "B", 3)], ("B", "running"), id="result-does-not-retire-turn"),
    pytest.param([("turn.started", "A", 1), ("turn.ended", "A", 2), ("run.completed", "A", 3),
                  ("run.failed", "A", 4)], ("A", "completed"), id="terminal-refinement"),
])
def test_hook_projection_after_each_arrival(sandbox_route, path, steps, expected):
    core, host = sandbox_route
    ident = Redactor().independent("codex_cli", "progress", None)
    reducer = Reducer()
    position = 0
    for index, (kind, turn, second, *stream) in enumerate(steps, 1):
        at = f"2026-12-01T00:00:{second:02d}Z"
        key = "r" if kind.startswith("reply.") else None
        epoch = stream[0] if stream else "main"
        if path == "direct":
            host.epoch = epoch
            host._now = lambda: at
            assert host.observe_hook(ident, kind, turn=turn, request=key)
        else:
            submission = _sandbox_submission(core, ident, kind, turn=turn, at=at, request=key)
            submission["events"][0].update(producer_epoch=epoch, seq=index)
            if path == "ipc-no-snapshot":
                submission.pop("hook_sessions")
            assert ingest_sandbox_hook_payload(core, submission)["accepted"] >= 1
        # Include any generated settlements in their actual FIFO order.
        arrivals = host.db.execute("SELECT position,body FROM queue WHERE position>? ORDER BY position",
                                   (position,)).fetchall()
        assert arrivals and json.loads(arrivals[-1][1])["event_type"] == kind
        position = arrivals[-1][0]
        assert_hook_projection(host.db, reducer, *(json.loads(body) for _, body in arrivals))
    assert host.db.execute("SELECT turn,state FROM hook_sessions").fetchone() == expected
