import asyncio
from contextlib import closing

import pytest

from collector.outbox import Outbox
from collector.redactor import Redactor
from collector.sender import Sender
from desktop_runtime.profiles import _ProfileSender
from relay.store import EventStore


@pytest.mark.parametrize(("terminal", "state"), [
    ("turn.failed", "failed"), ("turn.ended", "turn_ended"), ("run.cancelled", "cancelled"),
])
def test_refused_terminal_preserves_open_turn_for_retry_or_reconciliation(terminal, state):
    identity = Redactor().independent("codex_cli", "active", None)
    first_seen = "2026-12-01T00:00:00Z"
    now = [first_seen]
    with Outbox(":memory:", 1, clock=lambda: now[0]) as queue:
        start = queue.observe_hook(identity, "turn.started", turn="current")
        assert queue.peek_batch(1) == ([start], False)
        now[0] = "2026-12-02T00:00:00Z"
        assert queue.observe_hook(identity, terminal) is None
        unseen = Redactor().independent("codex_cli", "unseen", None)
        assert queue.observe_hook(unseen, terminal) is None
        assert queue.db.execute("SELECT run,turn,closed,state,last_active_at FROM hook_sessions").fetchall() == [
            (identity["run_id"], "current", 0, "running", first_seen),
        ]
        assert queue.open_codex_sessions()[identity["run_id"]]["work_state"] == "running"
        queue.acknowledge(start["event_id"])
        if terminal == "run.cancelled":
            recovered = queue.cancel_stale_session(identity["run_id"], cutoff_epoch=1796083200)  # first_seen
        else:
            recovered = queue.observe_hook(identity, terminal)
        assert recovered == queue.peek()
        assert (recovered["event_type"], recovered["payload"]["turn_id"]) == (terminal, "current")
        assert queue.db.execute("SELECT closed,state,last_active_at FROM hook_sessions").fetchone() == (1, state, now[0])


@pytest.mark.parametrize("lost_ack", [False, True])
def test_legacy_source_survives_relay_upgrade_and_sender_restart(tmp_path, lost_ack):
    outbox_path, relay_path = tmp_path / "outbox", tmp_path / "relay"
    old_run = Redactor().independent("qwen_code", "before-upgrade", None)
    new_run = Redactor().independent("qwen_code", "after-upgrade", None)
    attempts = []
    with closing(EventStore(relay_path)) as store, Outbox(outbox_path) as queue:
        def old_relay(body):
            events = body["events"]
            attempts.append([e["payload"]["source"] for e in events])
            if "qwen_code" in attempts[-1]:
                return 422
            store.append(events, events[0]["observed_at"])
            if lost_ack:
                raise ConnectionResetError()
            return 204

        start = queue.observe_hook(old_run, "run.started", turn="first")
        sender = Sender(queue, old_relay, clock=lambda: 10)
        sender.next_heartbeat = float("inf")
        assert sender.tick() is (not lost_ack)
        assert attempts == [["qwen_code"], ["codex_cli"]]
        assert store.cursor == 1
        authority = store.authority_id

    with closing(EventStore(relay_path)) as store, Outbox(outbox_path) as queue:
        reducer = store.restore_reducer(stale_seconds=90)
        assert store.authority_id == authority

        def upgraded(body):
            events = body["events"]
            store.append(events, events[0]["observed_at"])
            for event in events:
                result = reducer.apply_event(event)
                if event["event_id"] == start["event_id"]:
                    assert lost_ack and result.duplicate and event["payload"]["source"] == "codex_cli"
                else:
                    assert result.applied
            return 200

        sender = Sender(queue, upgraded, clock=lambda: 12)
        sender.next_heartbeat = float("inf")
        fail = queue.observe_hook(old_run, "turn.failed", failure_reason="tool_error")
        queue.observe_hook(new_run, "run.started")
        if lost_ack:
            assert sender.tick()  # Acknowledge the exact in-flight event before advancing.
        assert sender.tick() and queue.peek() is None
        stored = [event for _, event, _ in store.arrivals()]
        assert [event["payload"]["source"] for event in stored] == ["codex_cli", "codex_cli", "qwen_code"]
        assert stored[1]["event_id"] == fail["event_id"]
        runs = {r["run_id"]: r for r in reducer.build_snapshot(fail["observed_at"])["runs"]}
        assert runs[old_run["run_id"]]["work_state"] == "failed"
        assert runs[old_run["run_id"]]["failure_reason"] == "tool_error"
        assert runs[new_run["run_id"]]["work_state"] == "running"


def test_legacy_binding_is_scoped_to_destination_and_expires(tmp_path):
    identity = Redactor().independent("qwen_code", "same-session", None)
    with Outbox(tmp_path / "outbox") as queue:
        statuses = iter([422, 204])
        sender = Sender(queue, lambda _: next(statuses), destination="relay-A", clock=lambda: 100)
        sender.next_heartbeat = float("inf")
        queue.observe_hook(identity, "run.started")
        assert asyncio.run(_ProfileSender(sender, None)._tick())

        def modern(body):
            assert body["events"][0]["payload"]["source"] == "qwen_code"
            return 204

        for target, now in [("relay-B", 101), ("relay-A", 100 + 31 * 86400)]:
            sender = Sender(queue, modern, destination=target, clock=lambda: now)
            sender.next_heartbeat = float("inf")
            queue.observe_hook(identity, "turn.started", new_turn=True)
            assert sender.tick()
        assert queue.db.execute("SELECT count(*) FROM relay_run_sources").fetchone() == (0,)


def test_rejected_downgrade_does_not_publish_a_run_binding(tmp_path):
    identity = Redactor().independent("qwen_code", "refused", None)
    path = tmp_path / "outbox"
    attempted = []

    def reject(body):
        attempted.append(body["events"][0]["payload"]["source"])
        return 422

    with Outbox(path) as queue:
        start = queue.observe_hook(identity, "run.started")
        sender = Sender(queue, reject, clock=lambda: 10)
        sender.next_heartbeat = float("inf")
        assert not sender.tick()
        assert attempted == ["qwen_code", "codex_cli"]
        assert queue.peek() == start

    with Outbox(path) as queue:
        delivered = []
        def accept(body):
            delivered.extend(body["events"])
            return 200

        sender = Sender(queue, accept, clock=lambda: 12)
        sender.next_heartbeat = float("inf")
        assert sender.tick() and delivered == [start]
        assert queue.db.execute("SELECT count(*) FROM relay_run_sources").fetchone() == (0,)


def test_sandbox_session_snapshot_waits_for_terminal_queue_admission(tmp_path):
    from types import SimpleNamespace
    from uuid import uuid4
    from desktop_runtime._hook_ipc_fallback import _dump_hook_sessions, ingest_sandbox_hook_payload
    from desktop_runtime.profiles import profile_outbox_path

    mapping = tmp_path / "mapping.json"
    mapping.write_text('{"max_queue_size": 1}', encoding="utf-8")
    profile_id = str(uuid4())
    state = SimpleNamespace(active_profile_id=profile_id, generation=2, launch_id=str(uuid4()),
                            collection_enabled=True, mapping_path=mapping, profiles_root=tmp_path)
    core = SimpleNamespace(monitoring=True, controller=SimpleNamespace(state=state, state_path=tmp_path / "state"))
    path = profile_outbox_path(tmp_path, profile_id)
    path.parent.mkdir(parents=True)
    ident = Redactor().independent("claude_code", "sandbox", None)
    with Outbox(path, 1) as queue, Outbox(":memory:") as sandbox:
        start = queue.observe_hook(ident, "turn.started", turn="current")
        assert queue.peek_batch(1) == ([start], False)
        end = sandbox.observe_hook(ident, "turn.ended", turn="current")
        submission = {"generation": 2, "profile_id": profile_id, "events": [end],
                      "hook_sessions": list(_dump_hook_sessions(sandbox).values())}
        assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 0
        assert queue.open_hook_sessions()[ident["run_id"]]["work_state"] == "running"
        queue.acknowledge(start["event_id"])
        assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
        assert queue.peek() == end
        assert queue.db.execute("SELECT closed,state FROM hook_sessions").fetchone() == (1, "turn_ended")
