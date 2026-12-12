"""Queue-lifetime and post-acknowledgement replay of hook wait side effects."""
from datetime import datetime, timezone
import json
import sqlite3

import pytest

from collector._hook_waits import WaitContext, waiting_state
from collector.adapters import kimi_hook, workbuddy_hook
from collector.outbox import Outbox, profile_outbox_path
from collector.reconciler import find_reconcilable_sessions
from collector.redactor import Redactor
from collector.telemetry_loop import TelemetryLoop
from desktop_runtime._hook_ipc_fallback import _dump_hook_sessions, ingest_sandbox_hook_payload
from desktop_runtime._status_board import build_board_summary
from shared.protocol import Reducer
from hook_ipc_support import assert_hook_projection, board_route, _route, _submit_adapter_hook, sandbox_route


OPENED = "2026-12-01T00:00:00Z"
SETTLED = "2026-12-01T00:00:01Z"
IDLE = "2026-12-01T00:00:02Z"
LATER = "2026-12-01T00:00:04Z"
SWEEP_AT = datetime(2026, 12, 1, 0, 2, tzinfo=timezone.utc).timestamp()
UNKEYED = WaitContext((), None)


def _roll_history(core):
    identity = Redactor().independent("kimi_code", "filler", None)
    with Outbox(":memory:", clock=lambda: "2026-12-01T00:00:03Z") as source:
        for batch in range(32):
            events = [
                source.observe_hook(identity, kind, turn="A", request=f"request-{request}")
                for request in range(16 * batch, 16 * (batch + 1))
                for kind in ("approval.requested", "approval.resolved")
            ]
            assert ingest_sandbox_hook_payload(core, {**_route(core), "events": events})["accepted"] == 32


def _wait(host, event):
    payload = event["payload"]
    return waiting_state(host.db, payload["run_id"], payload["turn_id"])


def _board_state(core, run):
    snapshot = core._board_mirror.resolve_snapshot(core)
    return next(row["work_state"] for row in snapshot["runs"] if row["run_id"] == run)


def _evidence(core, host, run):
    session = _dump_hook_sessions(host)[run]
    return {
        "queue_count": host.db.execute("SELECT count(*) FROM queue").fetchone()[0],
        "session": session,
        "waits": host.db.execute("SELECT * FROM hook_waits WHERE run=? ORDER BY turn,kind,request", (run,)).fetchall(),
        "open_session_state": host.open_hook_sessions()[run]["work_state"],
        "board_pending_count": build_board_summary(core, core._board_mirror)["pending_count"],
        "board_work_state": _board_state(core, run),
    }


def _queued_row(host, event):
    return host.db.execute(
        "SELECT body,validated_v1 FROM queue WHERE id=?", (event["event_id"],)
    ).fetchone()


def _in_history(host, event):
    return host.db.execute(
        "SELECT 1 FROM hook_wait_events WHERE event_id=?", (event["event_id"],)
    ).fetchone() is not None


@pytest.mark.parametrize("ack", [False, True], ids=["queued", "acknowledged"])
@pytest.mark.parametrize("key", [None, "first-request"], ids=["unkeyed", "keyed"])
def test_replay_keeps_new_wait_after_result(board_route, ack, key):
    core, host = board_route
    fields = {"request_id": key} if key else {}
    opened = _submit_adapter_hook(core, kimi_hook, "PermissionRequest", OPENED, **fields)
    settled = _submit_adapter_hook(core, kimi_hook, "PermissionResult", SETTLED, **fields)
    event = opened["events"][0]
    assert _wait(host, event) is None
    if ack:
        host.acknowledge_many([e["event_id"] for e in opened["events"] + settled["events"]])
    assert ingest_sandbox_hook_payload(core, opened)["accepted"] == 1
    assert _wait(host, event) is None

    later_fields = {"request_id": "other-request"} if key else {}
    _submit_adapter_hook(core, kimi_hook, "PermissionRequest", LATER, **later_fields)
    assert _wait(host, event) == "approval_requested"
    assert ingest_sandbox_hook_payload(core, settled)["accepted"] == 1
    assert _wait(host, event) == "approval_requested"


@pytest.mark.parametrize("resolution", [False, True], ids=["request-revival", "resolution-clears-new-wait"])
def test_queued_duplicate_after_history_rollover(board_route, resolution):
    core, host = board_route
    opened = _submit_adapter_hook(core, kimi_hook, "PermissionRequest", OPENED)
    settled = _submit_adapter_hook(core, kimi_hook, "PermissionResult", SETTLED)
    assert _wait(host, opened["events"][0]) is None
    _roll_history(core)
    if resolution:
        _submit_adapter_hook(core, kimi_hook, "PermissionRequest", LATER)
    duplicate = settled if resolution else opened
    event = duplicate["events"][0]
    assert host.db.execute("SELECT count(*) FROM hook_wait_events").fetchone() == (1024,)
    assert not _in_history(host, event)
    queued = _queued_row(host, event)
    assert queued is not None
    run = event["payload"]["run_id"]
    before = _evidence(core, host, run)
    expected = "approval_requested" if resolution else None
    assert _wait(host, event) == expected
    assert ingest_sandbox_hook_payload(core, duplicate)["accepted"] == 1
    assert _queued_row(host, event) == queued
    assert _evidence(core, host, run) == before
    assert _wait(host, event) == expected


def test_replayed_queued_wait_cannot_cancel_idle_workbuddy(board_route, tmp_path):
    core, host = board_route
    opened = _submit_adapter_hook(core, workbuddy_hook, "PermissionRequest", OPENED)
    _submit_adapter_hook(core, workbuddy_hook, "PermissionResolved", SETTLED)
    _submit_adapter_hook(core, workbuddy_hook, "Notification", IDLE, notification_type="idle_prompt")
    run = opened["events"][0]["payload"]["run_id"]
    _roll_history(core)
    before = _evidence(core, host, run)
    assert before["session"]["state"] == before["board_work_state"] == "idle"
    workbuddy_dir = tmp_path / "no-workbuddy"
    assert find_reconcilable_sessions(
        host.open_hook_sessions(), now=SWEEP_AT, workbuddy_dir=workbuddy_dir, live_cli_sources=set()
    ) == []
    assert ingest_sandbox_hook_payload(core, opened)["accepted"] == 1
    after_replay = _evidence(core, host, run)
    loop = TelemetryLoop(clock=lambda: SWEEP_AT, process_probe=set, state_dir=tmp_path, workbuddy_dir=workbuddy_dir)
    emitted = loop.sweep_stale_codex(host, now_monotonic=0)
    core._board_mirror.observe_batch(emitted, profile_id=core.controller.state.active_profile_id)
    assert emitted == []
    assert _board_state(core, run) == "idle"
    assert after_replay == before


def test_queued_import_accepts_late_hints_once(sandbox_route):
    core, host = sandbox_route
    identity = Redactor().independent("kimi_code", "late-hints", None)
    with Outbox(":memory:", clock=lambda: OPENED) as source:
        event = source.observe_hook(identity, "reply.requested", turn="A")
    assert host.enqueue(event)
    queued = _queued_row(host, event)
    assert queued is not None and queued[1] == 1
    assert _wait(host, event) is None
    with host.transaction():
        assert host.insert_imported(event, hook_wait_hints=UNKEYED)
    assert _wait(host, event) == "awaiting_reply"
    assert _in_history(host, event)
    host.observe_hook(identity, "reply.received", turn="A", wait_context=UNKEYED)
    _roll_history(core)
    assert not _in_history(host, event)
    assert host.enqueue(event, hook_wait_hints=UNKEYED)
    assert _wait(host, event) is None
    assert _queued_row(host, event) == queued


@pytest.mark.parametrize(("wait_kind", "resolution", "state"), [
    ("approval.requested", "approval.resolved", "approval_requested"),
    ("reply.requested", "reply.received", "awaiting_reply"),
])
def test_upgrade_protects_queued_request_and_resolution(sandbox_route, wait_kind, resolution, state):
    core, host = sandbox_route
    st = core.controller.state
    path = profile_outbox_path(st.profiles_root, st.active_profile_id)
    identity = Redactor().independent("kimi_code", "legacy", None)
    opened = host.observe_hook(identity, wait_kind, turn="A", wait_context=UNKEYED)
    settled = host.observe_hook(identity, resolution, turn="A", wait_context=UNKEYED)
    assert _wait(host, opened) is None
    host.db.execute("DROP TABLE hook_wait_events")
    host.db.execute("ALTER TABLE queue DROP COLUMN wait_applied")
    with Outbox(path) as upgraded:
        assert _in_history(upgraded, opened) and _in_history(upgraded, settled)
        _roll_history(core)
        assert not _in_history(upgraded, opened) and not _in_history(upgraded, settled)
        assert upgraded.enqueue(opened, hook_wait_hints=UNKEYED)
        assert _wait(upgraded, opened) is None
        upgraded.observe_hook(identity, wait_kind, turn="A", wait_context=UNKEYED)
        assert upgraded.enqueue(settled, hook_wait_hints=UNKEYED)
        assert _wait(upgraded, opened) == state


def test_native_hook_and_generated_settlement_are_protected(sandbox_route):
    core, host = sandbox_route
    identity = Redactor().independent("kimi_code", "direct", None)
    opened = host.observe_hook(identity, "approval.requested", turn="A", wait_context=UNKEYED)
    host.observe_hook(identity, "tool.finished", turn="A", wait_context=WaitContext(
        (), None, settle=("approval.resolved",), unkeyed_progress=True
    ))
    events, _ = host.peek_batch(3)
    assert [e["event_type"] for e in events] == ["approval.requested", "approval.resolved", "tool.finished"]
    _roll_history(core)
    assert host.enqueue(opened, hook_wait_hints=UNKEYED)
    assert _wait(host, opened) is None
    host.observe_hook(identity, "approval.requested", turn="A", wait_context=UNKEYED)
    assert host.enqueue(events[1], hook_wait_hints=UNKEYED)
    assert _wait(host, opened) == "approval_requested"


def test_conflicting_bytes_and_full_queue_preserve_wait_and_session():
    identity = Redactor().independent("kimi_code", "capacity", None)
    with Outbox(":memory:", max_queue_size=1) as host, Outbox(":memory:") as source:
        event = host.observe_hook(identity, "approval.requested", turn="A", wait_context=UNKEYED)
        resolution = source.observe_hook(identity, "approval.resolved", turn="A")
        waits = host.db.execute("SELECT * FROM hook_waits").fetchall()
        sessions = host.db.execute("SELECT * FROM hook_sessions").fetchall()
        queued = _queued_row(host, event)
        with pytest.raises(ValueError, match="^Conflicting event ID$"):
            host.enqueue({**resolution, "event_id": event["event_id"]}, hook_wait_hints=UNKEYED)
        assert not host.enqueue(resolution, hook_wait_hints=UNKEYED)
        assert not _in_history(host, resolution)
        assert host.db.execute("SELECT * FROM hook_waits").fetchall() == waits
        assert host.db.execute("SELECT * FROM hook_sessions").fetchall() == sessions
        assert _queued_row(host, event) == queued
        assert _queued_row(host, resolution) is None


def test_upgrade_from_existing_history_table_preserves_late_hints_and_direct_ack_protection(tmp_path):
    # Case 1: plain enqueue(ev) with no wait/session metadata keeps wait_applied=0 after upgrade.
    p1 = tmp_path / "late-hints.sqlite"
    identity = Redactor().independent("claude_code", "upgrade-late", None)
    with Outbox(":memory:") as source:
        ev = source.observe_hook(identity, "reply.requested", turn="A")
    with Outbox(p1) as old:
        assert old.enqueue(ev)
        old.db.execute("ALTER TABLE queue DROP COLUMN wait_applied")
    with Outbox(p1) as upgraded:
        assert upgraded.enqueue(ev, hook_wait_hints=UNKEYED)
        assert _wait(upgraded, ev) == "awaiting_reply"
        assert _in_history(upgraded, ev)

    # Case 2: 0809dd8 direct approval+resolution had hook_wait_events table present but empty.
    p2 = tmp_path / "direct-ack.sqlite"
    ident2 = Redactor().independent("kimi_code", "upgrade-direct", None)
    with Outbox(p2) as old:
        opened = old.observe_hook(ident2, "approval.requested", turn="A", wait_context=UNKEYED)
        settled = old.observe_hook(ident2, "approval.resolved", turn="A", wait_context=UNKEYED)
        assert _wait(old, opened) is None
        old.db.execute("DELETE FROM hook_wait_events")
        old.db.execute("ALTER TABLE queue DROP COLUMN wait_applied")
    with Outbox(p2) as upgraded:
        assert _in_history(upgraded, opened) and _in_history(upgraded, settled)
        upgraded.acknowledge_many([opened["event_id"], settled["event_id"]])
        assert upgraded.enqueue(opened, hook_wait_hints=UNKEYED)
        assert _wait(upgraded, opened) is None


def test_existing_run_plain_enqueue_accepts_late_aliases_only_once():
    ident = Redactor().independent("claude_code", "plain-aliases", None)
    with Outbox(":memory:") as queue:
        queue.observe_hook(ident, "turn.started", turn="A")
        wait = queue._make_envelope("reply.requested", dict(ident, turn_id="A", request_id="primary"))
        assert queue.enqueue(wait)
        assert _wait(queue, wait) == "awaiting_reply"
        for call in ("first-call", "later-hint"):
            assert queue.enqueue(wait, hook_wait_hints=WaitContext(("primary", call), None))
        result = queue.observe_hook(ident, "reply.received", turn="A", request="first-call")
        assert result["payload"]["request_id"] == "primary" and _wait(queue, wait) is None
        assert queue.enqueue(wait, hook_wait_hints=WaitContext(("primary", "another"), None))
        assert _wait(queue, wait) is None


def _time(second):
    return f"2026-12-01T00:00:{second:02d}Z"


def test_other_run_history_cannot_revive_early_settlement():
    ident = Redactor().independent("codex_cli", "live", None)
    other = Redactor().independent("codex_cli", "filler", None)
    reducer = Reducer()
    with Outbox(":memory:", 4096) as host:
        def observe(identity, kind, turn, request, second):
            host._now = lambda: _time(second)
            event = host.observe_hook(identity, kind, turn=turn, request=request)
            reducer.apply_event(event)
            return event

        live = observe(ident, "reply.requested", "A", "live", 1)
        observe(ident, "reply.received", "B", "x", 2)
        for i in range(1024):
            observe(other, "reply.received", "C", str(i), 2)
        observe(ident, "reply.requested", "B", "x", 3)
        assert_hook_projection(host.db, reducer)
        observe(ident, "run.completed", "B", None, 4)
        assert_hook_projection(host.db, reducer)
        assert reducer.wait_is_pending(live)
        assert host.db.execute("SELECT count(*) FROM queue").fetchone() == (1028,)


def _legacy_db(path, kind, state, second, ack):
    """Create the original tables directly, without running any new Outbox initialization."""
    ident = Redactor().independent("codex_cli", "legacy", None)
    run, at = ident["run_id"], _time(second)
    event = dict(protocol_version=1, event_id="legacy-event", producer_id="P", producer_epoch="S", seq=7,
                 event_type=kind, observed_at=at, payload=dict(ident, turn_id="A", request_id=None))
    db = sqlite3.connect(path)
    with db:
        db.executescript("""
            CREATE TABLE queue(position INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, evictable INTEGER NOT NULL,
                               body TEXT NOT NULL, validated_v1 INTEGER NOT NULL DEFAULT 0,
                               wait_applied INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE hook_sessions(run TEXT PRIMARY KEY, identity TEXT NOT NULL, turn TEXT NOT NULL,
                                       closed INTEGER NOT NULL, last_active_at TEXT, state TEXT, raw_session_id TEXT);
            CREATE TABLE hook_waits(run TEXT NOT NULL, turn TEXT NOT NULL, kind TEXT NOT NULL, request TEXT NOT NULL,
                                    keys TEXT NOT NULL, tool TEXT, resolved INTEGER NOT NULL DEFAULT 0,
                                    PRIMARY KEY(run,turn,kind,request));
            CREATE TABLE hook_wait_events(event_id TEXT PRIMARY KEY, seen_at INTEGER NOT NULL) WITHOUT ROWID;
        """)
        waiting = kind == "reply.requested"
        db.execute("INSERT INTO hook_sessions VALUES(?,?,'A',?,?,?,NULL)", (run, json.dumps(ident), not waiting, at, state))
        if waiting:
            db.execute("INSERT INTO hook_waits VALUES(?,'A',?,'','[]',NULL,0)", (run, kind))
        if not ack:
            db.execute("INSERT INTO queue VALUES(1,?,0,?,1,1)", (event["event_id"], json.dumps(event)))
    db.close()
    return ident, event


def _compare_legacy(host, reducer, event):
    reducer.apply_event(event)
    snapshot = reducer.build_snapshot(LATER)
    run, = snapshot["runs"]
    assert host.db.execute("SELECT turn,state,last_active_at FROM hook_sessions").fetchone() == (
        run["turn_id"], run["work_state"], reducer._runs[run["run_id"]].order.last.at.isoformat().replace("+00:00", "Z"))
    assert host.db.execute("SELECT turn,request FROM hook_waits WHERE resolved=0").fetchall() == [
        (w["turn_id"], w["request_id"] or "") for w in snapshot["pending_items"]]


@pytest.mark.parametrize("ack", [False, True])
@pytest.mark.parametrize("late_wait", [False, True])
def test_legacy_run_closure_fences_equal_start_and_late_wait(tmp_path, ack, late_wait):
    path = tmp_path / "legacy.sqlite"
    ident, event = _legacy_db(path, "run.completed", "completed", 5, ack)
    reducer = Reducer()
    with Outbox(path) as host:
        _compare_legacy(host, reducer, event)
        if late_wait:
            host._now = lambda: _time(7)
            _compare_legacy(host, reducer, host.observe_hook(ident, "tool.started", turn="D"))
            host._now = lambda: _time(3)
            _compare_legacy(host, reducer, host.observe_hook(ident, "reply.requested", turn="B", request="r"))
        else:
            host._now = lambda: _time(5)
            _compare_legacy(host, reducer, host.observe_hook(ident, "turn.started", turn="B"))
        if not ack:
            assert host.db.execute("SELECT event_id FROM hook_producer_positions WHERE seq=7").fetchone() == ("legacy-event",)
            assert host.db.execute("SELECT 1 FROM hook_seen_events WHERE event_id='legacy-event'").fetchone()


@pytest.mark.parametrize("ack", [False, True])
@pytest.mark.parametrize("result_at", [10, 11])
def test_legacy_unkeyed_wait_preserves_opening_through_upgrade(tmp_path, ack, result_at):
    path = tmp_path / "legacy.sqlite"
    ident, event = _legacy_db(path, "reply.requested", "awaiting_reply", 10, ack)
    reducer = Reducer()
    for _ in range(2):
        with Outbox(path) as host:
            _compare_legacy(host, reducer, event)
            opened, = host.db.execute("SELECT opened FROM hook_waits").fetchone()
            assert json.loads(opened) == dict(producer_id="legacy" if ack else "P",
                                              producer_epoch="upgrade" if ack else "S",
                                              seq=0 if ack else 7, observed_at=_time(10))
    with Outbox(path) as host:
        for second in (5, result_at):
            host._now = lambda: _time(second)
            _compare_legacy(host, reducer, host.observe_hook(ident, "reply.received", turn="A"))
        assert _wait(host, event) is None


@pytest.mark.parametrize("kind,state,ack,expected", [
    ("run.failed", "failed", False, "run.failed"),
    ("run.failed", "failed", True, "turn.failed"),
    ("turn.ended", "turn_ended", True, "turn.ended"),
    ("run.cancelled", "cancelled", True, "run.cancelled"),
])
def test_legacy_closure_uses_strongest_available_evidence(tmp_path, kind, state, ack, expected):
    path = tmp_path / "legacy.sqlite"
    _legacy_db(path, kind, state, 5, ack)
    with Outbox(path) as host:
        assert host.db.execute("SELECT kind,closed_at IS NOT NULL FROM hook_closed_turns").fetchone() == (
            expected, int(expected.startswith("run.")))


def test_upgrade_repairs_partially_migrated_opening_and_work_columns(tmp_path):
    path = tmp_path / "legacy.sqlite"
    ident, event = _legacy_db(path, "reply.requested", "awaiting_reply", 10, False)
    db = sqlite3.connect(path)
    with db:
        db.execute("ALTER TABLE hook_waits ADD COLUMN opened TEXT")
        db.execute("CREATE TABLE hook_turn_work(run TEXT,turn TEXT,state TEXT,PRIMARY KEY(run,turn)) WITHOUT ROWID")
        db.execute("INSERT INTO hook_turn_work VALUES(?,'A','idle')", (ident["run_id"],))
        db.execute("INSERT INTO queue VALUES(2,'bad',1,'{',0,0)")
    db.close()
    with Outbox(path) as host:
        assert host.db.execute("SELECT state,activity,activity_detail FROM hook_turn_work").fetchone() == (
            "idle", None, None)
        assert host.db.execute("SELECT event_id FROM hook_seen_events").fetchall() == [(event["event_id"],)]
        assert json.loads(host.db.execute("SELECT opened FROM hook_waits").fetchone()[0])["seq"] == event["seq"]


def test_bounded_replay_indexes_protect_active_runs_and_prune_closed_noise():
    ident = Redactor().independent("codex_cli", "horizon", None)
    with Outbox(":memory:", 4098) as queue:
        opening = queue.observe_hook(ident, "reply.requested", turn="A", request="r")
        # Heartbeats never pollute bounded replay tables.
        for _ in range(16):
            hb = queue.emit("collector.heartbeat", {"status": "alive"})
            queue.acknowledge(hb["event_id"])
        assert queue.db.execute("SELECT count(*) FROM hook_seen_events").fetchone() == (1,)
        # 4096 closed unrelated business events + 1 event from another closed run prune old closed noise
        # while protecting active/open A.
        other = Redactor().independent("codex_cli", "closed-noise", None)
        first_noise = None
        for idx in range(4097):
            ev = queue.observe_hook(other, "run.completed", turn=f"t-{idx}")
            queue.acknowledge(ev["event_id"])
            if first_noise is None:
                first_noise = ev
        other2 = Redactor().independent("codex_cli", "closed-noise-2", None)
        ev2 = queue.observe_hook(other2, "run.completed", turn="t-0")
        queue.acknowledge(ev2["event_id"])
        for table in ("hook_seen_events", "hook_producer_positions"):
            assert queue.db.execute(f"SELECT 1 FROM {table} WHERE event_id=?", (opening["event_id"],)).fetchone()
            assert queue.db.execute(f"SELECT 1 FROM {table} WHERE event_id=?", (first_noise["event_id"],)).fetchone() is None
            # 1 protected active/open A + 4096 capped unprotected other + 1 other2 = 4098
            # (plus 16 independent heartbeat position rows in hook_producer_positions).
            expected = 4098 if table == "hook_seen_events" else 4098 + 16
            assert queue.db.execute(f"SELECT count(*) FROM {table}").fetchone() == (expected,)
        assert queue.import_status(opening) == "queued"
        conflict = dict(opening, event_id="collision", event_type="reply.received")
        assert queue.enqueue(conflict)
        assert _wait(queue, opening) == "awaiting_reply"


def test_full_fifo_clash_never_evicts_position_owner_for_relay():
    from relay.store import EventStore

    ident = Redactor().independent("codex_cli", "full-clash", None)
    with Outbox(":memory:", 2) as q:
        a = q.observe_hook(ident, "reply.requested", turn="A", request="live")
        b = q.observe_hook(ident, "tool.started", turn="A")
        clash = dict(b, event_type="run.completed", event_id="clash-id",
                     payload=dict(b["payload"], request_id=None))
        assert q.import_status(clash) == "conflict"
        assert q.enqueue(clash) is False
        events = q.peek_batch(4)[0]
        assert [e["event_id"] for e in events] == [a["event_id"], b["event_id"]]
        store = EventStore(":memory:")
        store.append(events, clash["observed_at"])
        red = store.restore_reducer(stale_seconds=90)
        assert red.wait_is_pending(a) is True
        assert q.db.execute("SELECT state FROM hook_sessions").fetchone() == ("awaiting_reply",)

    # When the position owner was already evicted before the clash arrives, repeated enqueue stays blocked.
    with Outbox(":memory:", 2) as q2:
        a = q2.observe_hook(ident, "reply.requested", turn="A", request="live")
        b = q2.observe_hook(ident, "tool.started", turn="A")
        q2.observe_hook(ident, "tool.finished", turn="A")  # evicts b
        clash = dict(b, event_type="run.completed", event_id="clash-evicted",
                     payload=dict(b["payload"], request_id=None))
        assert q2.enqueue(clash) is False
        assert q2.enqueue(clash) is False
        store2 = EventStore(":memory:")
        store2.append(q2.peek_batch(2)[0], clash["observed_at"])
        assert store2.restore_reducer(stale_seconds=90).wait_is_pending(a) is True
        assert q2.open_hook_sessions()[ident["run_id"]]["work_state"] == "awaiting_reply"

    # Evicted heartbeat clash stays permanently blocked even after 4096 new heartbeats prune hb positions.
    with Outbox(":memory:", 2) as q3:
        store3 = EventStore(":memory:")

        def flush():
            batch = q3.peek_batch(2)[0]
            if batch:
                store3.append(batch, batch[-1]["observed_at"])
                q3.acknowledge_many([e["event_id"] for e in batch])

        a = q3.observe_hook(ident, "reply.requested", turn="A", request="live")
        hb0 = q3.emit("collector.heartbeat", {"status": "alive"})
        q3.observe_hook(ident, "tool.finished", turn="A")  # evicts hb0
        clash = dict(hb0, event_id="hb-evicted-clash", event_type="run.completed",
                     payload=dict(ident, turn_id="A", request_id=None))
        assert q3.import_status(clash) == "conflict" and q3.enqueue(clash) is False
        flush()
        for _ in range(4096):
            q3.emit("collector.heartbeat", {"status": "alive"})
            flush()
        assert q3.import_status(clash) == "blocked" and q3.enqueue(clash) is False
        # Even a brand-new clash arriving for the first time after 4096 pruned heartbeats stays blocked.
        clash_first = dict(hb0, event_id="hb-evicted-first-after-4096", event_type="run.completed",
                           payload=dict(ident, turn_id="A", request_id=None))
        assert q3.import_status(clash_first) == "conflict" and q3.enqueue(clash_first) is False
        assert q3.import_status(clash_first) == "blocked"
        flush()
        assert store3.restore_reducer(stale_seconds=90).wait_is_pending(a) is True


def test_queued_heartbeat_does_not_pause_pruning_of_closed_history():
    with Outbox(":memory:", 4200) as q:
        q.emit("collector.heartbeat", {"status": "alive"})  # stays queued with NULL run_id
        other = Redactor().independent("codex_cli", "closed-bulk", None)
        for idx in range(4100):
            ev = q.observe_hook(other, "run.completed", turn=f"t-{idx}")
            q.acknowledge(ev["event_id"])
        trigger = Redactor().independent("codex_cli", "closed-trigger", None)
        ev_t = q.observe_hook(trigger, "run.completed", turn="t-0")
        q.acknowledge(ev_t["event_id"])
        assert q.db.execute("SELECT count(*) FROM hook_seen_events").fetchone() == (4097,)


def test_upgrade_backfill_restores_telemetry_and_ignores_noncurrent_run_closure(tmp_path):
    from collector import _hook_migration

    path = tmp_path / "legacy-mig.sqlite"
    ident = Redactor().independent("codex_cli", "mig-r1-r2", None)
    with Outbox(path) as q:
        q._now = lambda: "2026-12-01T00:00:01Z"
        q.observe_hook(dict(ident, activity="thinking"), "turn.started", turn="A")
        q._now = lambda: "2026-12-01T00:00:02Z"
        q.observe_hook(ident, "reply.requested", turn="A", request="live")
        # Non-current turn B run.completed queued before upgrade must not become run-level closed_at.
        ev_b = q._make_envelope("run.completed", dict(ident, turn_id="B", request_id=None))
        ev_b["observed_at"] = "2026-12-01T00:00:10Z"
        q.db.execute("INSERT INTO queue(id,evictable,body,validated_v1,wait_applied) VALUES(?,0,?,1,1)",
                     (ev_b["event_id"], json.dumps(ev_b)))
        # Simulate pre-upgrade tables missing hook_turn_work and hook_closed_turns.
        for tbl in ("hook_turn_work", "hook_closed_turns", "hook_turn_order", "hook_active_order"):
            q.db.execute(f"DROP TABLE {tbl}")
    with Outbox(path) as upgraded:
        assert upgraded.db.execute(
            "SELECT state,activity,activity_detail FROM hook_turn_work WHERE run=? AND turn='A'",
            (ident["run_id"],),
        ).fetchone() == ("running", "thinking", None)
        assert upgraded.db.execute(
            "SELECT kind,closed_at FROM hook_closed_turns WHERE run=? AND turn='B'",
            (ident["run_id"],),
        ).fetchone() == ("run.completed", None)


def test_pruned_ranges_preserve_eviction_gaps_and_blocked_across_4096():
    from relay.store import EventStore

    def payload(name, req=None):
        return dict(Redactor().independent("codex_cli", name, None), turn_id="A", request_id=req)

    # 1. Capacity=4097: queued hb0 is never pruned before eviction, so late clash stays blocked.
    with Outbox(":memory:", 4097) as q:
        store = EventStore(":memory:")

        def drain():
            while (batch := q.peek_batch(256)[0]):
                store.append(batch, batch[-1]["observed_at"])
                q.acknowledge_many([e["event_id"] for e in batch])

        p = payload("cap-4097")
        a = q.emit("reply.requested", dict(p, request_id="r"))
        drain()
        hb0 = q.emit("collector.heartbeat", {"status": "alive"})
        for _ in range(4097):
            q.emit("collector.heartbeat", {"status": "alive"})
        drain()
        # Trigger post-drain pruning so hb0 folds from hook_producer_positions into hook_pruned_ranges(evicted=1).
        q.acknowledge(q.emit("collector.heartbeat", {"status": "alive"})["event_id"])
        assert q.db.execute(
            "SELECT 1 FROM hook_producer_positions WHERE event_id=?", (hb0["event_id"],)
        ).fetchone() is None
        assert q.db.execute(
            "SELECT evicted,lo,hi FROM hook_pruned_ranges WHERE evicted=1 AND lo<=? AND hi>=?",
            (hb0["seq"], hb0["seq"]),
        ).fetchone() == (1, hb0["seq"], hb0["seq"])
        clash = dict(hb0, event_id="clash-4097", event_type="run.completed", payload=p)
        assert q.import_status(clash) == "conflict" and q.enqueue(clash) is False
        assert q.import_status(clash) == "blocked"
        drain()
        assert store.restore_reducer(stale_seconds=90).wait_is_pending(a) is True
        assert q.db.execute("SELECT count(*) FROM hook_pruned_ranges").fetchone()[0] <= 2

    # 2. Business history pruning (>4096 closed runs) never deletes blocked=1 or evicted business positions.
    with Outbox(":memory:", 1) as q:
        store = EventStore(":memory:")

        def drain():
            while (batch := q.peek_batch(256)[0]):
                store.append(batch, batch[-1]["observed_at"])
                q.acknowledge_many([e["event_id"] for e in batch])

        p = payload("cap-1")
        a = q.emit("reply.requested", dict(p, request_id="r"))
        drain()
        owner = q.emit("tool.started", p)
        q.emit("tool.finished", p)  # evicts owner
        clash = dict(owner, event_id="clash-biz", event_type="run.completed", payload=p)
        assert q.enqueue(clash) is False and q.import_status(clash) == "blocked"
        drain()
        noise = payload("noise-biz")
        for i in range(4096):
            q.emit("run.completed", dict(noise, turn_id=f"n-{i}"))
            drain()
        q.emit("run.completed", payload("trigger-biz"))
        drain()
        assert q.import_status(clash) == "blocked" and q.enqueue(clash) is False
        clash_new = dict(owner, event_id="clash-biz-new", event_type="run.completed", payload=p)
        assert q.import_status(clash_new) == "conflict" and q.enqueue(clash_new) is False
        drain()
        assert store.restore_reducer(stale_seconds=90).wait_is_pending(a) is True

    # 3. V1 legal lower-seq gap backfill stays allowed after both ACKed and evicted higher-seq heartbeats.
    from collector._hook_waits import WaitContext, waiting_state

    for evict_hb in (False, True):
        for mode in ("plain", "hints", "session"):
            with Outbox(":memory:", 1) as q, Outbox(":memory:") as src:
                p = payload(f"gap-{evict_hb}-{mode}")
                if mode == "session":
                    q.acknowledge(q.observe_hook(p, "turn.started", turn="A")["event_id"])
                a = src.emit("reply.requested", dict(p, request_id="r"))
                hb_hi = src.emit("collector.heartbeat", {"status": "alive"})
                assert q.enqueue(hb_hi) is True
                if not evict_hb:
                    q.acknowledge(hb_hi["event_id"])
                for _ in range(4097):
                    q.acknowledge(q.emit("collector.heartbeat", {"status": "alive"})["event_id"])
                assert q.import_status(a) is None
                hints = WaitContext(("r",), None, explicit_request=True) if mode == "hints" else None
                assert q.enqueue(a, hook_wait_hints=hints) is True
                assert q.import_status(a) == "queued"
                if mode in ("hints", "session"):
                    assert waiting_state(q.db, p["run_id"], "A") == "awaiting_reply"
                store = EventStore(":memory:")
                store.append(q.peek_batch(8)[0], a["observed_at"])
                assert store.restore_reducer(stale_seconds=90).wait_is_pending(a) is True


def test_upgrade_adds_new_replay_columns_and_is_idempotent(tmp_path):
    path = tmp_path / "legacy-replay-cols.sqlite"
    with Outbox(path) as q:
        q.db.execute("DROP TABLE hook_producer_positions")
        q.db.execute("DROP TABLE hook_seen_events")
        q.db.execute("DROP TABLE hook_pruned_ranges")
        q.db.executescript("""
            CREATE TABLE hook_producer_positions (
                producer_id TEXT NOT NULL, producer_epoch TEXT NOT NULL, seq INTEGER NOT NULL,
                event_id TEXT NOT NULL, seen_at INTEGER NOT NULL,
                PRIMARY KEY(producer_id,producer_epoch,seq)
            ) WITHOUT ROWID;
            CREATE TABLE hook_seen_events (
                event_id TEXT PRIMARY KEY, seen_at INTEGER NOT NULL
            ) WITHOUT ROWID;
            INSERT INTO hook_producer_positions VALUES('p','e',1,'ev-1',100);
            INSERT INTO hook_seen_events VALUES('ev-1',100);
        """)
    for _ in range(2):
        with Outbox(path) as upgraded:
            pos_cols = {r[1] for r in upgraded.db.execute("PRAGMA table_info(hook_producer_positions)")}
            seen_cols = {r[1] for r in upgraded.db.execute("PRAGMA table_info(hook_seen_events)")}
            assert {"run", "evicted"} <= pos_cols
            assert {"run", "blocked"} <= seen_cols
            assert upgraded.db.execute("SELECT run,evicted FROM hook_producer_positions WHERE event_id='ev-1'").fetchone() == (None, 0)
            assert upgraded.db.execute("SELECT run,blocked FROM hook_seen_events WHERE event_id='ev-1'").fetchone() == (None, 0)
            assert upgraded.db.execute("SELECT count(*) FROM hook_pruned_ranges").fetchone() == (0,)


def test_upgrade_recovers_missing_queued_positions_and_blocks_eviction_clash(tmp_path):
    from collector._hook_waits import waiting_state
    from relay.store import EventStore

    path = tmp_path / "legacy-missing-queued-pos.sqlite"
    ident = Redactor().independent("codex_cli", "upgrade-pos", None)
    with Outbox(path, 1) as q:
        a = q.observe_hook(ident, "reply.requested", turn="A", request="r")
        q.acknowledge(a["event_id"])
        hb0 = q.emit("collector.heartbeat", {"status": "alive"})
        q.db.executescript("""
            DROP TABLE hook_pruned_ranges;
            ALTER TABLE hook_producer_positions DROP COLUMN run;
            ALTER TABLE hook_producer_positions DROP COLUMN evicted;
            ALTER TABLE hook_seen_events DROP COLUMN run;
            ALTER TABLE hook_seen_events DROP COLUMN blocked;
            DELETE FROM hook_producer_positions WHERE event_id IN (SELECT id FROM queue);
        """)
    # Reopen twice to verify recovery and idempotency before evicting hb0.
    for _ in range(2):
        with Outbox(path, 1) as q:
            assert q.db.execute(
                "SELECT event_id,evicted FROM hook_producer_positions WHERE producer_id=? AND producer_epoch=? AND seq=?",
                (hb0["producer_id"], hb0["producer_epoch"], hb0["seq"]),
            ).fetchone() == (hb0["event_id"], 0)
    with Outbox(path, 1) as q:
        clash = dict(hb0, event_id="clash-after-upgrade", event_type="run.completed",
                     payload=dict(ident, turn_id="A", request_id=None))
        assert q.import_status(clash) == "conflict"
        q.acknowledge(q.emit("collector.heartbeat", {"status": "alive"})["event_id"])  # evicts hb0
        assert q.import_status(clash) == "conflict" and q.enqueue(clash) is False
        assert q.import_status(clash) == "blocked" and q.enqueue(clash) is False
        assert waiting_state(q.db, ident["run_id"], "A") == "awaiting_reply"
        store = EventStore(":memory:")
        store.append([a] + q.peek_batch(8)[0], clash["observed_at"])
        assert store.restore_reducer(stale_seconds=90).wait_is_pending(a) is True


def test_max_int64_seq_pruned_ranges_never_overflows():
    from collector._outbox_identity import _MAX_SEQ, _in_pruned_range, _record_pruned_ranges

    with Outbox(":memory:", 1) as q:
        _record_pruned_ranges(q.db, [
            ("p", "e", _MAX_SEQ, 0),
            ("p", "e", _MAX_SEQ - 1, 0),
            ("p", "e", _MAX_SEQ, 0),
            ("p", "e", _MAX_SEQ, 1),
        ])
        assert q.db.execute(
            "SELECT evicted,lo,hi FROM hook_pruned_ranges WHERE producer_id='p' ORDER BY evicted,lo"
        ).fetchall() == [(0, _MAX_SEQ - 1, _MAX_SEQ), (1, _MAX_SEQ, _MAX_SEQ)]
        assert _in_pruned_range(q.db, "p", "e", _MAX_SEQ, 0) is True
        assert _in_pruned_range(q.db, "p", "e", _MAX_SEQ, 1) is True

        # Real 4096 heartbeat pruning crossing MAX_SEQ keeps admitting new heartbeats.
        ev_max = dict(q._make_envelope("collector.heartbeat", {"status": "alive"}), seq=_MAX_SEQ)
        assert q.enqueue(ev_max) is True
        q.acknowledge(ev_max["event_id"])
        for _ in range(4096):
            q.acknowledge(q.emit("collector.heartbeat", {"status": "alive"})["event_id"])
        for _ in range(2):
            assert q.emit("collector.heartbeat", {"status": "alive"}) is not None

    # Real 4096 closed business pruning crossing MAX_SEQ keeps admitting new business requests.
    with Outbox(":memory:", 1) as q:
        ident = Redactor().independent("codex_cli", "max-seq-biz", None)
        ev_max_biz = dict(
            q._make_envelope("run.completed", dict(ident, turn_id="T0", request_id=None)),
            seq=_MAX_SEQ,
        )
        assert q.enqueue(ev_max_biz) is True
        q.acknowledge(ev_max_biz["event_id"])
        noise = Redactor().independent("codex_cli", "max-seq-noise", None)
        for i in range(4096):
            q.acknowledge(q.emit("run.completed", dict(noise, turn_id=f"n-{i}", request_id=None))["event_id"])
        live = Redactor().independent("codex_cli", "max-seq-live", None)
        assert q.emit("reply.requested", dict(live, turn_id="A", request_id="r")) is not None
