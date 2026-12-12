"""V1 wire examples and behavioral invariants shared by collector, relay and client."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

from jsonschema import Draft202012Validator, FormatChecker
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # Support the standalone pytest console script.
from shared.protocol import Reducer, link_health, merge_remote_snapshot, validate_event
from shared.protocol.telemetry import _utc

SCHEMA = json.loads((ROOT / "shared/protocol/schema.json").read_text())
FORMATS = FormatChecker()


@FORMATS.checks("date-time", raises=ValueError)
def valid_calendar_date(value):
    # jsonschema's optional RFC3339 plugin is not installed in the project venv.
    if isinstance(value, str):
        _utc(value)
    return True


WIRE = Draft202012Validator(SCHEMA, format_checker=FORMATS)
FILES = sorted((ROOT / "fixtures/events").glob("*.json"))
NOW = "2026-12-04T04:05:00Z"


def validator(name):
    return WIRE.evolve(schema={"$defs": SCHEMA["$defs"], "$ref": f"#/$defs/{name}"})


def events(name):
    return json.loads((ROOT / "fixtures/events" / f"{name}.json").read_text())


def reduce_all(samples):
    reducer = Reducer()
    results = [reducer.apply_event(event) for event in samples]
    return reducer, results


def state(reducer, run_id="alpha"):
    return next(run["work_state"] for run in reducer.build_snapshot(NOW)["runs"]
                if run["run_id"] == run_id)


def step(event, n, kind, **payload):
    return {**event, "event_id": f"extra-{n}", "seq": n, "event_type": kind,
            "payload": {**event["payload"], **payload}}


def test_closed_schema_and_example_inventory():
    Draft202012Validator.check_schema(SCHEMA)
    assert {"MonitorEvent", "MonitorSnapshot", "HeartbeatPayload", "FutureCommandRequest",
            "FutureCommandReceipt"} <= SCHEMA["$defs"].keys()
    assert {f.stem for f in FILES} >= {
        "parallel_projects", "bound_waits", "turn_outcomes", "tool_error", "late_and_duplicate",
        "heartbeat_reconnect", "unknown_sources", "resolution_first",
    }


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_every_fixture_and_each_intermediate_snapshot_conform(path):
    samples = json.loads(path.read_text())
    assert samples
    reducer = Reducer()
    for sample in samples:
        WIRE.validate(sample)
        validator("MonitorEvent").validate(sample)
        validate_event(sample)
        reducer.apply_event(sample)
        snap = reducer.build_snapshot(NOW)
        WIRE.validate(snap)
        validator("MonitorSnapshot").validate(snap)
        assert snap["read_only"] is True


def test_parallel_projects_three_tasks_and_alert_priority():
    reducer, result = reduce_all(events("parallel_projects"))
    s = reducer.build_snapshot(NOW)
    assert s["summary"] == dict(total_runs=3, running_count=1, pending_attention_count=2,
                                recent_ended_count=0, failed_count=0)
    assert [(p["project_id"], [t["task_id"] for t in p["tasks"]]) for p in s["projects"]] == [
        ("project-one", ["task-alpha", "task-beta"]), ("project-two", ["task-gamma"])]
    assert s["runs"][1]["parent_run_id"] == "alpha"
    assert s["runs"][2]["worktree_id"] == "tree-two"
    assert [v["work_state"] for v in s["pending_items"]] == ["approval_requested", "awaiting_reply"]
    assert [r.should_alert for r in result] == [False, False, False, True, True, False]
    assert [r.alert_level for r in result] == ["normal"] * 3 + ["critical"] * 2 + ["normal"]


def test_exact_resolution_and_parallel_requests_survive_run_activity():
    samples = events("bound_waits")
    reducer = Reducer()
    for i, event in enumerate(samples):
        result = reducer.apply_event(event)
        snap = reducer.build_snapshot(NOW)
        keys = [item["request_id"] for item in snap["pending_items"]]
        if i == 0:
            assert keys == ["a"]
        elif i < 8:
            assert keys == ["a", "b"]
            assert state(reducer) == "approval_requested"
        elif i < 10:
            assert keys == ["b"]
            assert state(reducer) == ("awaiting_reply" if i == 8 else "turn_ended")
        else:
            assert keys == []
            assert state(reducer) == "turn_ended"
        assert result.should_alert == (i in (0, 1, 9))


def test_other_turn_and_other_session_with_null_ids():
    base = events("bound_waits")[0]
    reducer, _ = reduce_all([step(base, 1, "reply.requested", request_id=None)])
    for n, p in enumerate([dict(session_id="another"), dict(turn_id="another"),
                           dict(request_id="some-id")], start=2):
        reducer.apply_event(step(base, n, "reply.received", **{"request_id": None, **p}))
        assert len(reducer.build_snapshot(NOW)["pending_items"]) == 1
    reducer.apply_event(step(base, 5, "reply.received", request_id=None))
    assert not reducer.build_snapshot(NOW)["pending_items"]


def test_turn_end_and_explicit_completion_then_new_turn():
    reducer = Reducer()
    for sample, expected in zip(events("turn_outcomes"),
                                ["running", "turn_ended", "completed", "running", "cancelled"],
                                strict=True):
        result = reducer.apply_event(sample)
        assert state(reducer) == expected
        assert result.should_alert == (expected in ("turn_ended", "completed"))
    assert reducer.build_snapshot(NOW)["summary"]["recent_ended_count"] == 1
    assert reducer.build_snapshot("2026-12-05T04:05:00Z")["summary"]["recent_ended_count"] == 0


@pytest.mark.parametrize("kind", ["turn.failed", "run.failed", "stop_failure"])
def test_tool_error_retained_without_failing_task(kind):
    samples = events("tool_error")
    reducer, results = reduce_all(samples[:3])
    run = reducer.build_snapshot(NOW)["runs"][0]
    assert run["work_state"] == "running"
    assert run["last_tool_error"] == dict(event_id=samples[1]["event_id"], turn_id="turn-1",
                                          observed_at=samples[1]["observed_at"],
                                          error_code="nonzero_exit")
    assert all(not result.should_alert for result in results)
    assert reducer.apply_event({**samples[3], "event_type": kind}).should_alert
    assert state(reducer) == "failed"
    assert reducer.build_snapshot(NOW)["runs"][0]["last_tool_error"] is None
    assert reducer.build_snapshot(NOW)["summary"]["failed_count"] == 1


def test_tool_error_self_heals_on_progress_turn_switch_and_resists_out_of_order():
    base = events("tool_error")[0]
    r = Reducer()

    def emit(seq, sec, kind, *, stream="a", turn_id="turn-1", **payload):
        ev = step(base, seq, kind, turn_id=turn_id, **payload)
        ev.update(producer_id=stream, event_id=f"{stream}-{seq}-{kind}",
                  observed_at=f"2026-12-04T04:00:{sec:02d}Z")
        return r.apply_event(ev)

    emit(1, 1, "turn.started")
    emit(3, 3, "tool.failed", error_code="timeout")
    assert r.build_snapshot(NOW)["runs"][0]["last_tool_error"]["error_code"] == "timeout"

    # Out-of-order older tool.finished must NOT mark a newer tool.failed as healed.
    emit(2, 2, "tool.finished")
    emit(4, 4, "turn.failed")
    assert r.build_snapshot(NOW)["runs"][0]["last_tool_error"]["error_code"] == "timeout"

    # New turn clears prior unhealed last_tool_error; subsequent tool.finished heals transient error before terminal/idle.
    emit(5, 5, "turn.started", turn_id="turn-2")
    assert r.build_snapshot(NOW)["runs"][0]["last_tool_error"] is None
    emit(6, 6, "tool.failed", turn_id="turn-2", error_code="unavailable")
    emit(7, 7, "tool.finished", turn_id="turn-2")
    assert not emit(1, 6, "tool.failed", stream="b", turn_id="turn-2", error_code="denied").applied
    emit(8, 8, "run.idle", turn_id="turn-2")
    assert r.build_snapshot(NOW)["runs"][0]["last_tool_error"] is None

    # activity.confirmed also marks transient tool.failed healed upon terminal failure, while keeping failure_reason.
    emit(9, 9, "turn.started", turn_id="turn-2")
    emit(10, 10, "tool.failed", turn_id="turn-2", error_code="nonzero_exit")
    emit(11, 11, "activity.confirmed", turn_id="turn-2")
    emit(12, 12, "turn.failed", turn_id="turn-2", failure_reason="max_turns")
    failed_run = r.build_snapshot(NOW)["runs"][0]
    assert failed_run["work_state"] == "failed"
    assert failed_run["failure_reason"] == "max_turns"
    assert failed_run["last_tool_error"] is None

    # Unhealed tool.failed (no subsequent tool.finished/activity.confirmed/turn.started) stays visible on terminal failure.
    emit(13, 13, "turn.started", turn_id="turn-3")
    assert "failure_reason" not in r.build_snapshot(NOW)["runs"][0]
    emit(14, 14, "tool.failed", turn_id="turn-3", error_code="denied")
    emit(15, 15, "turn.failed", turn_id="turn-3", failure_reason="tool_error")
    unhealed_run = r.build_snapshot(NOW)["runs"][0]
    assert unhealed_run["failure_reason"] == "tool_error"
    assert unhealed_run["last_tool_error"]["error_code"] == "denied"


def test_duplicate_old_turn_and_new_epoch():
    samples = events("late_and_duplicate")
    reducer = Reducer()
    results = []
    states = []
    for sample in samples:
        results.append(reducer.apply_event(sample))
        states.append(state(reducer))
    duplicate = results[2]
    assert (duplicate.applied, duplicate.duplicate, duplicate.should_alert) == (False, True, False)
    assert duplicate.cursor_seq == results[1].cursor_seq
    assert results[3].out_of_order
    assert not results[6].out_of_order  # Restarted producer, seq=1.
    assert not any(r.should_alert for r in results[2:8])
    assert states == ["running", "turn_ended", "turn_ended", "turn_ended", "turn_ended",
                      "turn_ended", "running", "running", "awaiting_reply"]
    assert len(reducer.timeline) == len(samples) - 1
    assert reducer.build_snapshot(NOW)["cursor_seq"] == reducer.timeline[-1]["cursor_seq"]


@pytest.mark.parametrize(("terminal", "remaining"), [
    ("run.completed", []), ("run.cancelled", []), ("run.failed", []),
    ("turn.ended", ["b"]), ("turn.failed", ["b"]), ("stop_failure", ["b"]),
])
def test_terminal_seals_turn_and_settles_its_scope(terminal, remaining):
    a, b = events("bound_waits")[:2]
    reducer, _ = reduce_all([a, b])
    reducer.apply_event(step(a, 3, terminal))
    before = state(reducer)
    for n, kind in enumerate(["tool.started", "tool.finished", "approval.requested"], start=4):
        result = reducer.apply_event(step(a, n, kind, request_id="late"))
        assert not result.applied and not result.should_alert
        assert state(reducer) == before
    assert [i["request_id"] for i in reducer.build_snapshot(NOW)["pending_items"]] == remaining
    reducer.apply_event(dict(step(a, 7, "turn.started", turn_id="next"), observed_at=NOW))
    assert state(reducer) == "running"
    assert [i["request_id"] for i in reducer.build_snapshot(NOW)["pending_items"]] == remaining


def test_independent_streams_partial_order_and_sequence_collision():
    a = events("tool_error")[0]
    reducer, _ = reduce_all([dict(a, seq=90)])
    low = dict(step(a, 1, "run.idle"), producer_id="other", observed_at="2026-12-04T04:00:30Z")
    assert reducer.apply_event(low).applied and state(reducer) == "idle"
    late = dict(step(a, 91, "tool.started"), observed_at="2026-12-04T04:00:02Z")
    assert not reducer.apply_event(late).applied and state(reducer) == "idle"
    collision = dict(low, event_id="conflict", event_type="run.failed")
    result = reducer.apply_event(collision)
    assert result.out_of_order and not result.applied and not result.should_alert
    assert len(reducer.timeline) == 4


def test_out_of_order_does_not_discard_independent_run_or_revive_resolved_request():
    samples = events("resolution_first")
    reducer, results = reduce_all(samples)
    assert not results[1].applied and not results[1].should_alert
    assert results[2].applied and results[2].out_of_order and results[2].should_alert
    assert not results[4].applied and not results[4].should_alert
    assert not reducer.build_snapshot(NOW)["pending_items"]
    independent = step(samples[0], 1, "approval.requested", run_id="new", session_id="separate")
    assert reducer.apply_event(independent).should_alert


def test_ignored_terminal_history_does_not_block_new_turn_from_another_stream():
    a = events("turn_outcomes")[1]
    reducer, _ = reduce_all([a])
    late = dict(step(a, 4, "tool.started"), observed_at=NOW)
    assert not reducer.apply_event(late).applied
    fresh = dict(step(a, 1, "turn.started", turn_id="next"), producer_epoch="next-boot",
                 observed_at="2026-12-04T04:00:04Z")
    assert reducer.apply_event(fresh).applied
    assert state(reducer) == "running"


def test_capability_unknown_and_explicit_independent_session_grouping():
    reducer, _ = reduce_all(events("unknown_sources"))
    s = reducer.build_snapshot(NOW)
    assert s["projects"] == [dict(project_id="project-one", tasks=[], independent_sessions=[
        dict(session_id="session-desktop", run_ids=["desktop"]),
        dict(session_id="session-swarm", run_ids=["swarm"])])]
    desktop, swarm = s["runs"]
    assert desktop["work_state"] == "idle" and swarm["work_state"] == "unknown"
    assert swarm["capabilities"] == dict(approval_wait="unknown", parent_relation="unknown")
    assert all(r["task_id"] is r["parent_run_id"] is None for r in s["runs"])
    assert s["capabilities_summary"]["approval_wait"] == dict(supported=1, unsupported=0, unknown=1)


def test_heartbeat_boundary_client_disconnect_and_snapshot_replacement():
    h, wait, closed, started, replay, next_h = events("heartbeat_reconnect")
    reducer = Reducer()
    empty = reducer.build_snapshot(NOW)
    assert empty["link_health"] == "unsynced" and empty["data_as_of"] is None
    reducer.apply_event(h)
    reducer.apply_event(wait)
    t = _utc(h["observed_at"])
    online = reducer.build_snapshot(t + timedelta(seconds=90))
    stale = reducer.build_snapshot(t + timedelta(seconds=90, microseconds=1))
    assert stale["cursor_seq"] == online["cursor_seq"] == 2
    assert stale["snapshot_version"] > online["snapshot_version"]
    assert (online["link_health"], stale["link_health"]) == ("online", "collector_stale")
    assert stale["runs"] == online["runs"]
    assert link_health(NOW, h["observed_at"], relay_connected=False) == "relay_disconnected"
    assert link_health(NOW, h["observed_at"], synced=False) == "unsynced"
    local = merge_remote_snapshot(None, stale, NOW)
    assert local["received_at"] == NOW
    assert merge_remote_snapshot(local, online, NOW) is local
    assert merge_remote_snapshot(local, stale, t) is local
    assert reducer.apply_event(closed, is_replay=True).should_alert is False
    reducer.apply_event(started, is_replay=True)
    result = reducer.apply_event(replay)
    assert result.applied and result.alert_level == "critical" and not result.should_alert
    assert not reducer.timeline[-1]["should_alert"] and reducer.timeline[-1]["is_replay"]
    reducer.apply_event(next_h)
    new = reducer.build_snapshot("2026-12-04T04:03:00Z")
    recovered = merge_remote_snapshot(local, new, NOW)
    assert new["link_health"] == "online" and new["mac_last_seen_at"] == next_h["observed_at"]
    assert new["data_as_of"] == replay["observed_at"] and new["cursor_seq"] == 6
    assert [i["request_id"] for i in recovered["pending_items"]] == ["still-open"]
    assert "received_at" not in new
    recovered["pending_items"].clear()
    assert len(new["pending_items"]) == 1 and len(local["pending_items"]) == 1


def test_replay_argument_also_suppresses_a_live_shaped_critical_event():
    reducer = Reducer()
    result = reducer.apply_event(events("bound_waits")[0], is_replay=True)
    assert result.applied and not result.should_alert and len(reducer.timeline) == 1
    assert state(reducer) == "approval_requested"


def test_waiting_order_with_equal_priority_and_tie_breaker():
    a = events("bound_waits")[0]
    reducer = Reducer()
    for n, sec in [(1, 3), (2, 1), (3, 1)]:
        item = step(a, n, "approval.requested", request_id=f"r-{n}")
        reducer.apply_event(dict(item, observed_at=f"2026-12-04T04:00:0{sec}Z"))
    assert [i["request_id"] for i in reducer.build_snapshot(NOW)["pending_items"]] == [
        "r-2", "r-3", "r-1"]


@pytest.mark.parametrize(("field", "value"), [
    ("command", "synthetic"), ("env", {}), ("prompt", "synthetic"), ("source_code", "synthetic"),
    ("project_id", "/private/example"), ("worktree_id", r"C:\private\example"),
    ("source", "other"), ("task_id_confirmed", False), ("capabilities", {"approval_wait": True}),
])
def test_redaction_closed_payload_and_atomic_rejection(field, value):
    reducer = Reducer()
    sample = events("tool_error")[0]
    sample["payload"][field] = value
    assert not WIRE.is_valid(sample)
    with pytest.raises(ValueError):
        reducer.apply_event(sample)
    assert not reducer.timeline and reducer.build_snapshot(NOW)["cursor_seq"] == 0


@pytest.mark.parametrize(("field", "value"), [
    ("seq", True), ("seq", 0), ("protocol_version", True), ("observed_at", "2026-12-04T04:00:01+00:00"),
    ("observed_at", "2026-02-30T04:00:00Z"), ("observed_at", "2026-12-04T04:00:01"),
    ("event_type", "shell.execute"), ("token", "synthetic"), ("event_id", "synthetic\n"),
])
def test_envelope_and_time_validation(field, value):
    sample = {**events("tool_error")[0], field: value}
    assert not WIRE.is_valid(sample)
    with pytest.raises(ValueError):
        validate_event(sample)


def test_read_only_reserved_schemas_rejected_as_wire_events():
    for name, fields in [("FutureCommandRequest", {"requested_at": NOW}),
                         ("FutureCommandReceipt", {"recorded_at": NOW, "status": "unsupported"})]:
        reserved = {"read_only_v1": True, "request_id": "example", **fields}
        validator(name).validate(reserved)
        assert not WIRE.is_valid(reserved)
        assert not validator(name).is_valid(dict(reserved, command="execute"))
        with pytest.raises(ValueError):
            Reducer().apply_event(reserved)
    snapshot = Reducer(snapshot_version=8).build_snapshot(datetime.now(timezone.utc))
    assert snapshot["snapshot_version"] == 9
    unsafe = deepcopy(snapshot)
    unsafe["read_only"] = False
    with pytest.raises(ValueError):
        merge_remote_snapshot(snapshot, unsafe, NOW)


def test_late_wait_on_previous_open_turn_remains_actionable_until_matched():
    a = events("bound_waits")[0]
    reducer, _ = reduce_all([step(a, 1, "turn.started"), step(a, 4, "turn.started", turn_id="next")])
    late = reducer.apply_event(step(a, 2, "approval.requested"))
    assert late.applied and not late.should_alert and state(reducer) == "running"
    assert reducer.build_snapshot(NOW)["pending_items"][0]["turn_id"] == "turn-1"
    assert reducer.apply_event(step(a, 3, "approval.resolved")).applied
    assert not reducer.build_snapshot(NOW)["pending_items"]


def test_cross_turn_resolution_first_does_not_steal_current_or_block_new_turn():
    a = events("bound_waits")[0]
    reducer, _ = reduce_all([a])
    reducer.apply_event(step(a, 5, "approval.resolved", turn_id="next"))
    result = reducer.apply_event(step(a, 3, "approval.requested", turn_id="next"))
    assert not result.applied and not result.should_alert
    assert state(reducer) == "approval_requested"
    reducer.apply_event(step(a, 6, "turn.started", turn_id="next"))
    snap = reducer.build_snapshot(NOW)
    assert snap["runs"][0]["turn_id"] == "next" and snap["runs"][0]["work_state"] == "running"
    assert len(snap["pending_items"]) == 1 and snap["pending_items"][0]["turn_id"] == "turn-1"


def test_restart_rebuilds_original_cursors_and_resumes_above_published_version():
    stream = events("late_and_duplicate")
    server, _ = reduce_all(stream)
    prior = server.build_snapshot(NOW)
    restored = Reducer(snapshot_version=prior["snapshot_version"])
    for event in stream:
        assert not restored.apply_event(event, is_replay=True).should_alert
    next_snapshot = restored.build_snapshot(NOW)
    assert next_snapshot == {**prior, "snapshot_version": prior["snapshot_version"] + 1}
    assert restored.apply_event(stream[-1]).duplicate


def test_new_heartbeat_with_older_observation_does_not_hide_staleness():
    original = events("heartbeat_reconnect")[0]
    reducer = Reducer(stale_after_seconds=2)
    reducer.apply_event(original)
    older = dict(original, seq=2, event_id="older", observed_at="2026-12-04T04:00:00Z")
    assert not reducer.apply_event(older, is_replay=True).applied
    s = reducer.build_snapshot("2026-12-04T04:00:04Z")
    assert s["link_health"] == "collector_stale"
    assert s["mac_last_seen_at"] == original["observed_at"] and s["data_as_of"] is None


def test_only_complete_schema_conforming_snapshot_replaces_local_state():
    reducer, _ = reduce_all(events("parallel_projects"))
    local = merge_remote_snapshot(None, reducer.build_snapshot(NOW), NOW)
    bad = reducer.build_snapshot(NOW)
    bad["runs"][0]["secret"] = "synthetic"
    with pytest.raises(ValueError):
        merge_remote_snapshot(local, bad, NOW)
    assert len(local["pending_items"]) == 2 and "secret" not in local["runs"][0]


@pytest.mark.parametrize("kind, extra", [
    ("tool.failed", {}), ("tool.failed", {"error_code": "raw-detail"}),
    ("tool.finished", {"error_code": "timeout"}), ("collector.heartbeat", {}),
    ("tool.started", {"wait_state": "approval_requested"}),
    ("activity.confirmed", {"wait_state": "running"}),
    ("tool.started", {"failure_reason": "api_error"}),
    ("turn.ended", {"failure_reason": "max_turns"}),
    ("turn.failed", {"failure_reason": "raw-stacktrace"}),
])
def test_payload_discriminator_and_redacted_error_categories(kind, extra):
    event = step(events("tool_error")[0], 1, kind, **extra)
    assert not WIRE.is_valid(event)
    with pytest.raises(ValueError):
        validate_event(event)


def assert_live_and_replayed_waits(samples, expected):
    live = Reducer()
    for event, states in zip(samples, expected, strict=True):
        WIRE.validate(event)
        live.apply_event(event)
        assert [p["work_state"] for p in live.build_snapshot(NOW)["pending_items"]] == states
    before = live.build_snapshot(NOW)
    restored = Reducer(snapshot_version=before["snapshot_version"])
    for event in samples:
        assert not restored.apply_event(event, is_replay=True).should_alert
    assert restored.build_snapshot(NOW) == {**before, "snapshot_version": before["snapshot_version"] + 1}
    return live


def test_activity_confirmed_selects_exact_wait_type_on_live_and_replay():
    a = events("bound_waits")[0]
    approval, reply = "approval_requested", "awaiting_reply"
    samples = [
        step(a, 1, "activity.confirmed"),  # No open waits: neither type is resolved.
        step(a, 2, "approval.requested"),
        step(a, 3, "reply.requested"),
        step(a, 4, "activity.confirmed"),  # Ambiguous: leave both open.
        step(a, 5, "activity.confirmed", wait_state=reply),
        step(a, 6, "reply.requested"),
        step(a, 7, "activity.confirmed"),  # Exactly one open wait.
        step(a, 8, "approval.requested"),
        step(a, 9, "reply.requested", request_id="other"),
        step(a, 10, "activity.confirmed", request_id="other"),
        step(a, 11, "approval.requested", request_id="other"),  # No tombstone for approval.
        step(a, 12, "activity.confirmed", request_id="other", wait_state=approval),
        step(a, 13, "activity.confirmed", request_id="early", wait_state=approval),
        step(a, 14, "approval.requested", request_id="early"),
        step(a, 15, "reply.requested", request_id="early"),
    ]
    assert_live_and_replayed_waits(samples, [
        [], [approval], [approval, reply], [approval, reply], [approval], [approval], [],
        [], [reply], [], [approval], [], [], [], [reply],
    ])


@pytest.mark.parametrize(("terminal", "outcome"), [
    ("run.completed", "completed"), ("run.failed", "failed"), ("run.cancelled", "cancelled"),
])
def test_active_run_terminal_clears_all_turns_and_fences_delayed_requests(terminal, outcome):
    a = events("bound_waits")[0]
    approval, reply = "approval_requested", "awaiting_reply"
    keyed = step(a, 1, "approval.requested")
    unkeyed = step(a, 2, "reply.requested", request_id=None)
    samples = [
        keyed, unkeyed, step(a, 4, "reply.requested", turn_id="next"),
        step(a, 5, terminal, turn_id="next", request_id=None),
        step(a, 6, "approval.requested"),  # Same keyed wait with a fresh ID and sequence.
        dict(unkeyed, event_id="late-unkeyed", seq=3),
    ]
    reducer = assert_live_and_replayed_waits(samples, [[approval], [approval, reply], [approval, reply, reply],
                                                      [], [], []])
    assert state(reducer) == outcome


def test_late_run_terminal_clears_only_the_retired_turn():
    a = events("bound_waits")[0]
    approval, reply = "approval_requested", "awaiting_reply"
    samples = [
        a, step(a, 4, "reply.requested", turn_id="next"), step(a, 3, "run.completed", request_id=None),
    ]
    reducer = assert_live_and_replayed_waits(samples, [[approval], [approval, reply], [reply]])
    snapshot = reducer.build_snapshot(NOW)
    assert snapshot["pending_items"][0]["turn_id"] == "next"
    assert snapshot["runs"][0]["work_state"] == reply


def test_conflicting_terminal_preserves_original_wait_on_live_and_replay():
    a = events("bound_waits")[0]
    samples = [a, step(a, 2, "turn.failed", request_id="other"), step(a, 3, "run.completed")]
    reducer = assert_live_and_replayed_waits(samples, [["approval_requested"]] * 3)
    assert state(reducer) == "failed"
    conflict = reducer.timeline[-1]
    assert not conflict["applied"] and not conflict["should_alert"]


@pytest.mark.parametrize("initial", ["run.started", "approval.requested"])
def test_other_turn_observed_preserves_current_turn_and_progress(initial):
    base = events("bound_waits")[0]
    reducer, _ = reduce_all([step(base, 1, initial)])
    before = reducer.build_snapshot(NOW)
    observation = step(base, 10, "run.observed", turn_id="other",
                       capabilities={"approval_wait": "unknown", "parent_relation": "unknown"})
    assert not reducer.apply_event(observation).applied
    after = reducer.build_snapshot(NOW)
    assert after["runs"] == before["runs"]
    assert after["pending_items"] == before["pending_items"]
    followup = "approval.resolved" if initial == "approval.requested" else "run.idle"
    assert reducer.apply_event(step(base, 2, followup)).applied
    assert state(reducer) == ("running" if initial == "approval.requested" else "idle")
    assert not reducer.build_snapshot(NOW)["pending_items"]


def test_snapshot_authority_validation_and_explicit_switch():
    old = Reducer(snapshot_version=5, authority_id="old").build_snapshot(NOW)
    new = Reducer(authority_id="new").build_snapshot(NOW)
    legacy = Reducer().build_snapshot(NOW)
    assert "authority_id" not in legacy
    for invalid in ("", "_bad", "a" * 97, "a\n", "非", 12):
        with pytest.raises(ValueError):
            Reducer(authority_id=invalid)
        assert not validator("MonitorSnapshot").is_valid({**new, "authority_id": invalid})
        with pytest.raises(ValueError):
            merge_remote_snapshot(old, {**new, "authority_id": invalid}, NOW)
    for current, incoming in ((old, new), (new, old), (legacy, old), (old, legacy)):
        assert merge_remote_snapshot(current, incoming, NOW) is current
        merged = merge_remote_snapshot(current, incoming, NOW, allow_authority_reset=True)
        assert merged == {**incoming, "received_at": NOW}
    rolled_back = {**old, "snapshot_version": 1}
    assert merge_remote_snapshot(old, rolled_back, NOW, allow_authority_reset=True) is old


@pytest.mark.parametrize("authority", [None, "same-relay"])
def test_higher_version_lower_cursor_preserves_received_at(authority):
    base = Reducer(authority_id=authority).build_snapshot(NOW)
    current = merge_remote_snapshot(None, {**base, "snapshot_version": 8, "cursor_seq": 12}, NOW)
    incoming = {**base, "snapshot_version": 9, "cursor_seq": 3}
    later = "2026-12-04T04:06:00Z"
    for allow_reset in (False, True):
        merged = merge_remote_snapshot(current, incoming, later, allow_authority_reset=allow_reset)
        assert merged is current and merged["received_at"] == NOW
    assert merge_remote_snapshot(None, incoming, later) == {**incoming, "received_at": later}
    same_cursor = {**incoming, "cursor_seq": 12}
    assert merge_remote_snapshot(current, same_cursor, later) == {**same_cursor, "received_at": later}


def test_wire_signed_int64_boundaries():
    limit = 2**63 - 1
    event = {**events("bound_waits")[0], "seq": limit}
    validate_event(event)
    overflow = {**event, "seq": limit + 1}
    assert not validator("MonitorEvent").is_valid(overflow)
    with pytest.raises(ValueError):
        validate_event(overflow)
    snapshot = {**Reducer().build_snapshot(NOW), "cursor_seq": limit}
    assert merge_remote_snapshot(None, snapshot, NOW)["cursor_seq"] == limit
    overflow = {**snapshot, "cursor_seq": limit + 1}
    assert not validator("MonitorSnapshot").is_valid(overflow)
    with pytest.raises(ValueError):
        merge_remote_snapshot(None, overflow, NOW)
    reducer = Reducer(snapshot_version=limit - 1)
    assert reducer.build_snapshot(NOW)["snapshot_version"] == limit
    with pytest.raises(ValueError, match="exhausted"):
        reducer.build_snapshot(NOW)
    assert reducer.snapshot_version == limit


def _unkeyed_step(seq, second, kind, *, producer="hooks", **fields):
    event = step(events("bound_waits")[0], seq, kind, request_id=None, **fields)
    return dict(event, producer_id=producer, observed_at=f"2026-12-04T04:00:{second:02d}Z")


@pytest.mark.parametrize("producer", ["desktop-hook-settlement", "another-hook"])
def test_delayed_unkeyed_resolution_cannot_clear_reopened_wait(producer):
    reducer, _ = reduce_all([
        _unkeyed_step(1, 1, "reply.requested"), _unkeyed_step(2, 2, "reply.received"),
        _unkeyed_step(4, 4, "reply.requested"),
    ])
    delayed = _unkeyed_step(3, 3, "reply.received", producer=producer)
    assert not reducer.apply_event(delayed).applied
    pending, = reducer.build_snapshot(NOW)["pending_items"]
    assert pending["waiting_since"] == "2026-12-04T04:00:04Z"
    # An explicit higher sequence from the opening stream takes precedence over clock skew.
    assert reducer.apply_event(_unkeyed_step(5, 3, "reply.received")).applied
    assert reducer.build_snapshot(NOW)["pending_items"] == []


def test_companion_preserves_idle_time_activity_and_work_watermark():
    reducer, _ = reduce_all([_unkeyed_step(1, 1, "run.idle"), _unkeyed_step(2, 2, "reply.requested")])
    event = _unkeyed_step(4, 4, "reply.received", producer="desktop-hook-settlement", activity="thinking")
    assert reducer.apply_event(event).applied
    snapshot = reducer.build_snapshot(NOW)
    run, = snapshot["runs"]
    assert snapshot["pending_items"] == [] and "activity" not in run
    assert (run["work_state"], run["state_observed_at"]) == ("idle", "2026-12-04T04:00:01Z")
    assert reducer.apply_event(_unkeyed_step(3, 3, "turn.started", turn_id="C", producer="other")).applied
    assert reducer.build_snapshot(NOW)["runs"][0]["turn_id"] == "C"


@pytest.mark.parametrize("replay", [True, False])
def test_run_closure_seals_first_late_wait_even_after_new_turn(replay):
    reducer = Reducer()
    def apply(seq, second, kind, turn):
        return reducer.apply_event(_unkeyed_step(seq, second, kind, turn_id=turn), is_replay=replay)
    apply(1, 1, "turn.started", "A")
    apply(2, 2, "turn.started", "B")
    apply(3, 3, "run.completed", "B")
    assert not apply(4, 4, "reply.requested", "A").applied
    assert reducer.build_snapshot(NOW)["pending_items"] == []
    apply(5, 5, "turn.started", "C")
    apply(6, 6, "approval.requested", "C")
    for turn, second in [("A", 7), ("never-seen", 2)]:
        assert not apply(6 + second, second, "reply.requested", turn).applied
    pending, = reducer.build_snapshot(NOW)["pending_items"]
    assert pending["turn_id"] == "C"


def test_companion_before_first_observation_only_records_resolution():
    base = events("bound_waits")[0]
    companion = dict(step(base, 3, "reply.received"), producer_id="desktop-hook-settlement")
    reducer, _ = reduce_all([companion])
    assert reducer.build_snapshot(NOW)["runs"] == []
    assert not reducer.apply_event(step(base, 2, "reply.requested")).applied
    assert reducer.build_snapshot(NOW)["pending_items"] == []
    assert reducer.apply_event(step(base, 4, "run.idle")).applied
    assert state(reducer) == "idle"


def test_resolution_arriving_between_two_unkeyed_open_observations():
    reducer, _ = reduce_all([_unkeyed_step(1, 1, "reply.requested"), _unkeyed_step(4, 4, "reply.requested")])
    assert reducer.build_snapshot(NOW)["pending_items"][0]["waiting_since"].endswith("01Z")
    reducer.apply_event(_unkeyed_step(2, 2, "reply.received"))
    pending, = reducer.build_snapshot(NOW)["pending_items"]
    assert pending["waiting_since"].endswith("04Z")


@pytest.mark.parametrize("kind", ["turn.started", "run.started", "reply.requested"])
@pytest.mark.parametrize("at", [7, 8])
def test_run_refinement_seals_earlier_or_equal_turn_and_allows_a_future_start(kind, at):
    reducer, _ = reduce_all([_unkeyed_step(2, 2, "turn.ended"), _unkeyed_step(8, 8, "run.completed")])
    assert not reducer.apply_event(_unkeyed_step(9, at, kind, turn_id="late")).applied
    # Later clock time alone cannot undo retirement or bypass the refinement's stream sequence.
    assert not reducer.apply_event(_unkeyed_step(10, 10, "turn.started", turn_id="late")).applied
    assert not reducer.apply_event(_unkeyed_step(6, 11, "turn.started", turn_id="stale-seq")).applied
    assert state(reducer) == "completed"
    assert reducer.apply_event(_unkeyed_step(11, 11, "turn.started", turn_id="future")).applied
    assert state(reducer) == "running"


@pytest.mark.parametrize("producer", ["hooks", "another", "desktop-hook-settlement"])
def test_repeated_unkeyed_wait_starts_at_earliest_surviving_open(producer):
    reducer, _ = reduce_all([_unkeyed_step(n * 2, n, "reply.requested") for n in (1, 4, 3)])
    for seq, expected in [(2, "03Z"), (3, "04Z"), (5, None)]:
        event = _unkeyed_step(seq * 2 + 1, seq, "reply.received", producer=producer)
        reducer.apply_event(event)
        pending = reducer.build_snapshot(NOW)["pending_items"]
        if expected:
            assert len(pending) == 1 and pending[0]["waiting_since"].endswith(expected)
        else:
            assert pending == []
