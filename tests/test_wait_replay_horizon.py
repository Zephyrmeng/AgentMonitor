"""Queue-lifetime and post-acknowledgement replay of hook wait side effects."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from collector._hook_waits import WaitContext, waiting_state
from collector.adapters import kimi_hook, workbuddy_hook
from collector.outbox import Outbox, profile_outbox_path
from collector.reconciler import find_reconcilable_sessions
from collector.redactor import Redactor
from collector.telemetry_loop import TelemetryLoop
from desktop_runtime._hook_ipc_fallback import _dump_hook_sessions, ingest_sandbox_hook_payload
from desktop_runtime._status_board import BoardMirror, build_board_summary
from test_batch2_desktop_recovery import _route, _submit_adapter_hook, sandbox_route


OPENED = "2026-12-01T00:00:00Z"
SETTLED = "2026-12-01T00:00:01Z"
IDLE = "2026-12-01T00:00:02Z"
LATER = "2026-12-01T00:00:04Z"
SWEEP_AT = datetime(2026, 12, 1, 0, 2, tzinfo=timezone.utc).timestamp()
UNKEYED = WaitContext((), None)


@pytest.fixture
def board_route(sandbox_route):
    core, host = sandbox_route
    profile = core.controller.state.active_profile_id
    core.settings = {"lan_profile_id": profile}
    core.selected = SimpleNamespace(mode="lan", profile_id=profile)
    core._board_mirror = BoardMirror(profile)
    return core, host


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
    with Outbox(":memory:") as source:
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
