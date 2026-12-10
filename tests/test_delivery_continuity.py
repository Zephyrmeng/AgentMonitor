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


def test_legacy_binding_is_scoped_to_destination_and_survives_idle_month(tmp_path):
    from shared.protocol import Reducer

    identity = Redactor().independent("qwen_code", "same-session", None)
    authority = Reducer()
    with Outbox(tmp_path / "outbox") as queue:
        def legacy(body):
            event, = body["events"]
            if event["payload"]["source"] == "qwen_code":
                return 422
            assert authority.apply_event(event).applied
            return 204

        sender = Sender(queue, legacy, destination="relay-A", clock=lambda: 100)
        sender.next_heartbeat = float("inf")
        queue.observe_hook(identity, "run.started", turn="t")
        assert asyncio.run(_ProfileSender(sender, None)._tick())

        def modern(body):
            assert body["events"][0]["payload"]["source"] == "qwen_code"
            return 204

        sender = Sender(queue, modern, destination="relay-B", clock=lambda: 101)
        sender.next_heartbeat = float("inf")
        queue.observe_hook(identity, "turn.started", turn="t")
        assert sender.tick()

        def upgraded(body):
            event, = body["events"]
            assert authority.apply_event(event).applied
            return 204

        sender = Sender(queue, upgraded, destination="relay-A", clock=lambda: 100 + 31 * 86400)
        sender.next_heartbeat = float("inf")
        terminal = queue.observe_hook(identity, "turn.failed", turn="t")
        assert sender.tick()
        run, = authority.build_snapshot(terminal["observed_at"])["runs"]
        assert (run["source"], run["work_state"]) == ("codex_cli", "failed")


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
        assert queue.db.execute("SELECT source FROM relay_run_sources").fetchall() == [("qwen_code",)]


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
        submission = {"launch_id": state.launch_id, "generation": 2, "profile_id": profile_id, "events": [end],
                      "hook_sessions": list(_dump_hook_sessions(sandbox).values())}
        assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 0
        assert queue.open_hook_sessions()[ident["run_id"]]["work_state"] == "running"
        queue.acknowledge(start["event_id"])
        assert ingest_sandbox_hook_payload(core, submission)["accepted"] == 1
        assert queue.peek() == end
        assert queue.db.execute("SELECT closed,state FROM hook_sessions").fetchone() == (1, "turn_ended")


def test_native_run_keeps_identity_in_mixed_legacy_fallback():
    from shared.protocol import Reducer

    reducer = Reducer()
    def relay(body):
        if any(ev["payload"]["source"] == "deepseek_harness" for ev in body["events"]):
            return 422
        for event in body["events"]:
            assert reducer.apply_event(event).applied
        return 204

    native = Redactor().independent("qwen_code", "native", None)
    legacy = Redactor().independent("deepseek_harness", "legacy", None)
    with Outbox(":memory:") as queue:
        sender = Sender(queue, relay)
        sender.next_heartbeat = float("inf")
        queue.observe_hook(native, "run.started", turn="t")
        assert sender.tick()
        end = queue.observe_hook(native, "turn.failed", turn="t", failure_reason="tool_error")
        queue.observe_hook(legacy, "run.started")
        while queue.peek():
            assert sender.tick()
        runs = {r["run_id"]: r for r in reducer.build_snapshot(end["observed_at"])["runs"]}
        assert (runs[native["run_id"]]["source"], runs[native["run_id"]]["work_state"]) == ("qwen_code", "failed")
        assert runs[native["run_id"]]["failure_reason"] == "tool_error"
        assert runs[legacy["run_id"]]["source"] == "codex_cli"


@pytest.mark.parametrize("old_target", [False, True])
def test_other_destination_ack_keeps_ambiguous_run_after_queue_row_is_gone(tmp_path, old_target):
    from shared.protocol import Reducer

    authority = Reducer()
    identity = Redactor().independent("qwen_code", "ambiguous", None)
    def lose_response(body):
        event, = body["events"]
        if old_target and event["payload"]["source"] == "qwen_code":
            return 422
        assert authority.apply_event(event).applied
        raise ConnectionResetError()

    path = tmp_path / "queue"
    with Outbox(path) as queue:
        sender = Sender(queue, lose_response, destination="A", clock=lambda: 1)
        sender.next_heartbeat = float("inf")
        queue.observe_hook(identity, "turn.started", turn="t")
        assert not sender.tick()
    with Outbox(path) as queue:
        sender = Sender(queue, lambda _: 200, destination="B", clock=lambda: 3)
        sender.next_heartbeat = float("inf")
        assert sender.tick() and queue.peek() is None

    def resumed(body):
        for ev in body["events"]:
            if ev["payload"]["source"] == "deepseek_harness":
                return 422
        for ev in body["events"]:
            authority.apply_event(ev)
        return 204

    with Outbox(path) as queue:
        sender = Sender(queue, resumed, destination="A")
        sender.next_heartbeat = float("inf")
        end = queue.observe_hook(identity, "turn.failed", turn="t")
        queue.observe_hook(Redactor().independent("deepseek_harness", "other", None), "run.started")
        while queue.peek():
            assert sender.tick()
        runs = authority.build_snapshot(end["observed_at"])["runs"]
        run = next(r for r in runs if r["run_id"] == identity["run_id"])
        assert (run["source"], run["work_state"]) == ("codex_cli" if old_target else "qwen_code", "failed")
        assert not queue.db.execute("SELECT 1 FROM relay_attempt_sources").fetchone()


def test_sender_caps_actual_encoded_fifo_and_sets_final_drain_hint():
    import json
    from collector.sender import _wire_bytes
    from relay.app import MAX_BODY_BYTES
    from fastapi.testclient import TestClient
    from test_relay import app, COLLECTOR, VIEWER

    buckets = [{"bucket_id": f"b{i}", "bucket_label": "配额窗口" * 8, "window_kind": "7d"} for i in range(6)]
    sources = [{"source": src, "buckets": buckets} for src in (
        "codex_cli", "antigravity", "claude_code", "qwen_code", "workbuddy", "deepseek_harness")]
    usage = {"captured_at": "2026-05-10T12:00:00Z", "sources": sources}
    observed, drain, sizes = [], [], []
    def accept(body):
        encoded = _wire_bytes(body)
        assert json.loads(encoded) == body and len(encoded) < MAX_BODY_BYTES
        observed.extend(ev["event_id"] for ev in body["events"])
        drain.append(body["drain_more"])
        sizes.append(len(encoded))
        return client.post("/api/v1/events", headers=COLLECTOR, content=encoded).status_code

    with TestClient(app()) as client, Outbox(":memory:") as queue:
        events = [queue.emit("collector.heartbeat", {"status": "alive", "usage_summary": usage}) for _ in range(256)]
        oversized = _wire_bytes({"events": events, "drain_more": False})
        assert len(oversized) > MAX_BODY_BYTES
        assert client.post("/api/v1/events", headers=COLLECTOR, content=oversized).status_code == 413
        sender = Sender(queue, accept, batch_size=256)
        sender.next_heartbeat = float("inf")
        while queue.peek():
            assert sender.tick()
        assert observed == [ev["event_id"] for ev in events]
        assert client.get("/api/v1/snapshot", headers=VIEWER).json()["cursor_seq"] == 256
        assert len(sizes) >= 2 and drain == [True] * (len(sizes) - 1) + [False]


def test_413_reduces_reserved_prefix_across_restart_and_quarantines_only_rejected_single(tmp_path):
    seen, attempts = [], []
    with Outbox(tmp_path / "queue", max_queue_size=4) as queue:
        events = [queue.emit("collector.heartbeat", {"status": "alive"}) for _ in range(4)]
        first = events[0]["event_id"]
        def post(body):
            ids = [ev["event_id"] for ev in body["events"]]
            attempts.append(ids)
            if len(ids) > 2 or first in ids:
                return 413
            seen.extend(ids)
            return 204

        sender = Sender(queue, post)
        sender.next_heartbeat = float("inf")
        assert sender.tick()
        # All four originally reserved events remain protected during resizing.
        with Outbox(tmp_path / "queue", max_queue_size=4) as producer:
            assert producer.emit("collector.heartbeat", {"status": "alive"}) is None
    with Outbox(tmp_path / "queue") as queue:
        sender = Sender(queue, post)
        sender.next_heartbeat = float("inf")
        while queue.peek():
            assert asyncio.run(_ProfileSender(sender, None)._tick())
        assert list(map(len, attempts[:3])) == [4, 2, 1]
        assert seen == [ev["event_id"] for ev in events[1:]]
        assert queue.db.execute("SELECT event_id FROM quarantined_queue").fetchall() == [(first,)]
        assert queue.stats()["quarantined_oversize"] == 1


def test_unconfirmed_native_after_network_outage_can_negotiate_an_isolated_retry(tmp_path):
    attempts = []
    def post(body):
        source = body["events"][0]["payload"]["source"]
        attempts.append(source)
        if len(attempts) == 1:
            raise ConnectionRefusedError()
        return 422 if source == "qwen_code" else 204

    path = tmp_path / "queue"
    with Outbox(path) as queue:
        sender = Sender(queue, post, clock=lambda: 1)
        sender.next_heartbeat = float("inf")
        queue.observe_hook(Redactor().independent("qwen_code", "offline", None), "turn.started")
        assert not sender.tick()
    with Outbox(path) as queue:
        sender = Sender(queue, post, clock=lambda: 3)
        sender.next_heartbeat = float("inf")
        assert sender.tick() and queue.peek() is None
        assert attempts == ["qwen_code", "qwen_code", "codex_cli"]


def test_upgrade_negotiates_missing_native_ack_and_keeps_legacy_attempt_after_other_target_ack(tmp_path):
    from shared.protocol import Reducer

    authority = Reducer()
    native = Redactor().independent("qwen_code", "published-before-upgrade", None)
    ambiguous = Redactor().independent("qwen_code", "lost-before-upgrade", None)
    with Outbox(tmp_path / "queue") as old:
        start = old.observe_hook(native, "run.started", turn="t")
        assert authority.apply_event(start).applied
        old.acknowledge(start["event_id"])  # Legacy Sender didn't journal native ACKs.
        unknown = old.observe_hook(ambiguous, "run.started", turn="t")
        old.db.executescript("""
            CREATE TABLE relay_attempt_sources(event_id TEXT, destination TEXT, source TEXT NOT NULL,
                                               PRIMARY KEY(event_id,destination));
            CREATE TRIGGER forget_relay_attempt AFTER DELETE ON queue BEGIN
                DELETE FROM relay_attempt_sources WHERE event_id=OLD.id;
            END;
        """)
        old.db.execute("INSERT INTO relay_attempt_sources VALUES(?,?,?)", (unknown["event_id"], "A", "codex_cli"))
        assert authority.apply_event({**unknown, "payload": {**unknown["payload"], "source": "codex_cli"}}).applied

    with Outbox(tmp_path / "queue") as queue:
        sender = Sender(queue, lambda _: 204, destination="B")
        sender.next_heartbeat = float("inf")
        assert sender.tick()
        queue.observe_hook(native, "turn.failed", turn="t", failure_reason="tool_error")
        queue.observe_hook(Redactor().independent("deepseek_harness", "too-new", None), "run.started")
        end = queue.observe_hook(ambiguous, "turn.failed", turn="t")

    def partial_relay(body):
        if any(e["payload"]["source"] == "deepseek_harness" or "failure_reason" in e["payload"] for e in body["events"]):
            return 422
        for event in body["events"]:
            assert authority.apply_event(event).applied
        return 204

    with Outbox(tmp_path / "queue") as queue:
        sender = Sender(queue, partial_relay, destination="A")
        sender.next_heartbeat = float("inf")
        while queue.peek():
            assert sender.tick()
    runs = {r["run_id"]: r for r in authority.build_snapshot(end["observed_at"])["runs"]}
    assert (runs[native["run_id"]]["source"], runs[native["run_id"]]["work_state"]) == ("qwen_code", "failed")
    assert (runs[ambiguous["run_id"]]["source"], runs[ambiguous["run_id"]]["work_state"]) == ("codex_cli", "failed")


def test_v132_without_binding_tables_keeps_qwen_terminal_in_codebuddy_usage_batch(tmp_path):
    from shared.protocol import Reducer

    path = tmp_path / "queue"
    reducer = Reducer()
    ident = Redactor().independent("qwen_code", "v132-session", None)
    with Outbox(path) as old:
        start = old.observe_hook(ident, "turn.started", turn="t")
        assert reducer.apply_event(start).applied
        old.acknowledge(start["event_id"])
        # Released v1.3.2 had neither source bindings nor attempt reservations.
        assert not old.db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'relay_%'").fetchall()
    attempts = []
    def relay(body):
        events = body["events"]
        attempts.append(events)
        if any(item["source"] == "codebuddy" for ev in events
               for item in ev["payload"].get("usage_summary", {}).get("sources", [])):
            return 422
        for event in events:
            assert reducer.apply_event(event).applied
        return 204

    with Outbox(path) as queue:
        end = queue.observe_hook(ident, "turn.failed", turn="t", failure_reason="tool_error")
        hb = queue.emit("collector.heartbeat", {"status": "alive", "usage_summary": {
            "captured_at": end["observed_at"], "sources": [{"source": "codebuddy", "today_total_tokens": 2}]}})
        sender = Sender(queue, relay)
        sender.next_heartbeat = float("inf")
        assert sender.tick() and queue.peek() is None
        assert attempts[0] == [end, hb]
        assert attempts[-1][0] == end and "usage_summary" not in attempts[-1][1]["payload"]
        run, = reducer.build_snapshot(end["observed_at"])["runs"]
        assert (run["source"], run["work_state"]) == ("qwen_code", "failed")


def test_return_to_old_destination_renegotiates_after_first_event_drained_elsewhere(tmp_path):
    ident = Redactor().independent("qwen_code", "switched", None)
    path = tmp_path / "queue"
    first_attempts = []
    def offline(body):
        event, = body["events"]
        first_attempts.append(event)
        if "run_title" in event["payload"]:
            return 422
        raise ConnectionRefusedError()

    with Outbox(path) as queue:
        queue.observe_hook({**ident, "run_title": "Title"}, "turn.started", turn="t")
        sender = Sender(queue, offline, destination="A", clock=lambda: 1)
        sender.next_heartbeat = float("inf")
        assert not sender.tick()
        assert [ev["payload"]["source"] for ev in first_attempts] == ["qwen_code", "qwen_code"]
    with Outbox(path) as queue:
        sender = Sender(queue, lambda _: 204, destination="B", clock=lambda: 3)
        sender.next_heartbeat = float("inf")
        assert sender.tick() and queue.peek() is None
    attempts = []
    def old_relay(body):
        event, = body["events"]
        attempts.append(event)
        return 422 if event["payload"]["source"] == "qwen_code" else 204

    with Outbox(path) as queue:
        end = queue.observe_hook(ident, "turn.failed", turn="t", failure_reason="tool_error")
        sender = Sender(queue, old_relay, destination="A")
        sender.next_heartbeat = float("inf")
        assert sender.tick() and queue.peek() is None
        assert [ev["payload"]["source"] for ev in attempts] == ["qwen_code", "qwen_code", "codex_cli"]
        assert attempts[0] == end and "failure_reason" not in attempts[1]["payload"]
        assert {ev["event_id"] for ev in attempts} == {end["event_id"]}
        assert dict(queue.db.execute("SELECT destination,source FROM relay_run_sources")) == {"A": "codex_cli", "B": "qwen_code"}
        assert not queue.db.execute("SELECT 1 FROM relay_attempt_sources").fetchone()


def test_confirmed_native_binding_survives_isolated_422(tmp_path):
    ident = Redactor().independent("qwen_code", "confirmed", None)
    path = tmp_path / "queue"
    with Outbox(path) as queue:
        queue.observe_hook(ident, "turn.started", turn="t")
        sender = Sender(queue, lambda _: 204, destination="A")
        sender.next_heartbeat = float("inf")
        assert sender.tick()

    attempts = []
    def old_relay(body):
        event, = body["events"]
        attempts.append(event)
        return 422 if event["payload"]["source"] == "qwen_code" else 204

    with Outbox(path) as queue:
        end = queue.observe_hook(ident, "turn.failed", turn="t", failure_reason="tool_error")
        sender = Sender(queue, old_relay, destination="A")
        sender.next_heartbeat = float("inf")
        assert not sender.tick() and queue.peek() == end
        assert attempts[0] == end and "failure_reason" not in attempts[-1]["payload"]
        assert all(ev["payload"]["source"] == "qwen_code" for ev in attempts)
