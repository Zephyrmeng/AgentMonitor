"""Exercise the optional V1 labels through the same wire interfaces used by clients."""
import json
import sqlite3

from fastapi.testclient import TestClient
import pytest

from test_reducer import NOW, ROOT, WIRE, events, step
from test_relay import app, VIEWER, post
from collector.adapters import codex_hook
from collector.outbox import Outbox
from collector.redactor import Redactor
from shared.protocol import (Reducer, merge_remote_snapshot, strip_display_fields_event,
                             strip_display_fields_snapshot, validate_event)


LABELS = {"project_name": "手机 Monitor", "task_title": "支持中文 · V1", "run_title": "实现与验证 🚀"}


# Frozen from 5127982, independently of the schema accepted by the current Relay.
LEGACY_WIRE = WIRE.evolve(schema=json.loads((ROOT / "fixtures/schema-v0.8.1.json").read_text()))
TITLED_VIEWER = {**VIEWER, "X-Agent-Monitor-Features": "other, DiSpLaY_TiTlEs ,next"}


def observation(seq, **payload):
    return step(events("parallel_projects")[0], seq, "run.observed", **payload)


def snapshot(event):
    reducer = Reducer()
    reducer.apply_event(event)
    return reducer.build_snapshot(NOW)


@pytest.mark.parametrize(("field", "limit"), [("project_name", 64), ("task_title", 80), ("run_title", 80)])
def test_event_and_snapshot_label_schema(field, limit):
    for value in (None, LABELS[field], "界" * limit, "🚀" * limit):
        event = observation(1, **{field: value})
        validate_event(event)
        WIRE.validate(event)
        view = snapshot(event)
        view["runs"][0][field] = value
        if field == "project_name":
            view["projects"][0][field] = value
        elif field == "task_title":
            view["projects"][0]["tasks"][0][field] = value
        WIRE.validate(view)
        assert merge_remote_snapshot(None, view, NOW)["runs"] == view["runs"]

    invalid = ["x" * (limit + 1), "", " ", " a", "a\u3000", "\ta", "a\n", "a\r", 3]
    invalid += ["中" + c + "文" for c in "\r\n\t\x00\x1f\x7f\x85\x9f\u2028\u2029\ud800"]
    for value in invalid:
        event = observation(1, **{field: value})
        assert not WIRE.is_valid(event)
        with pytest.raises(ValueError):
            validate_event(event)
        view = snapshot(observation(1))
        view["runs"][0][field] = value
        assert not WIRE.is_valid(view)
        with pytest.raises(ValueError):
            merge_remote_snapshot(None, view, NOW)


def test_unconfirmed_task_and_closed_objects():
    event = observation(1, task_id=None, task_id_confirmed=False, task_title=None)
    validate_event(event)
    view = snapshot(event)
    event["payload"]["task_title"] = "假任务"
    view["runs"][0]["task_title"] = "假任务"
    for item, validate in [(event, validate_event), (view, lambda s: merge_remote_snapshot(None, s, NOW))]:
        assert not WIRE.is_valid(item)
        with pytest.raises(ValueError):
            validate(item)
    for extra in ("title", "project_title", "command"):
        with pytest.raises(ValueError):
            validate_event(observation(2, **{extra: "示例"}))


def test_absent_and_null_preserve_original_projection():
    event = observation(1)
    blank = {k: None for k in LABELS}
    old = snapshot(event)
    assert snapshot(observation(1, **blank)) == old
    run, = old["runs"]
    assert run == {k: v for k, v in {
        **event["payload"], "work_state": "unknown", "last_tool_error": None,
        "state_observed_at": event["observed_at"],
    }.items() if k != "request_id"}
    assert old["projects"] == [{"project_id": "project-one", "independent_sessions": [],
                                "tasks": [{"task_id": "task-alpha", "run_ids": ["alpha"]}]}]


def test_field_clocks_do_not_move_turns_or_alert():
    r = Reducer()
    def apply(seq, second, *, stream="a", kind="run.observed", replay=False, **payload):
        event = observation(seq, **payload)
        event.update(producer_id=stream, event_id=f"{stream}-{seq}-{kind}",
                     observed_at=f"2026-12-04T04:00:{second:02d}Z", event_type=kind)
        return r.apply_event(event, is_replay=replay)

    apply(1, 1)
    first = apply(5, 10, **LABELS)
    assert first.applied and not first.should_alert
    assert not apply(6, 20, **dict.fromkeys(LABELS)).applied
    assert not apply(3, 30, run_title="旧序号").applied
    assert not apply(1, 9, stream="b", run_title="旧时间").applied
    assert not apply(2, 10, stream="b", run_title="跨流同时刻").applied
    assert apply(7, 8, run_title="同流按序号").applied
    assert apply(3, 12, stream="b", turn_id="future", run_title="跨流更新").applied
    assert not apply(4, 40, run_title="早于已接受的同流序号").applied
    # A title-only observation on a different turn must not switch the active turn.
    assert r.build_snapshot(NOW)["runs"][0]["turn_id"] == "turn-1"
    assert apply(8, 15, kind="turn.started", turn_id="second", task_title="第二回合").applied
    assert not apply(9, 21, session_id="wrong", **LABELS).applied
    assert not apply(9, 22, kind="run.started", **LABELS).applied  # conflicting producer position
    observed = apply(10, 23, kind="reply.received", run_title="纯标题更新", turn_id="second")
    assert observed.applied and not observed.should_alert
    replay = apply(11, 24, kind="turn.ended", run_title="静默补齐", turn_id="second", replay=True)
    assert replay.applied and not replay.should_alert
    run, = r.build_snapshot(NOW)["runs"]
    assert (run["run_id"], run["turn_id"], run["work_state"]) == ("alpha", "second", "turn_ended")
    assert {k: run[k] for k in LABELS} == {**LABELS, "task_title": "第二回合", "run_title": "静默补齐"}


def test_group_labels_follow_each_fields_observation():
    r = Reducer()
    def observe(seq, time, run_id, **payload):
        event = observation(seq, run_id=run_id, **payload)
        event["observed_at"] = f"2026-12-04T04:00:{time:02d}Z"
        return r.apply_event(event)

    observe(1, 1, "a", project_name="甲", task_title="首项")
    observe(2, 2, "b", project_name="乙", task_title="次项")
    observe(3, 3, "a", project_name="甲", run_title="更名")
    observe(4, 4, "c", task_id=None, task_id_confirmed=False, project_name="独立项目名")
    observe(5, 5, "a", task_id="other", task_title="身份冲突")
    project, = r.build_snapshot(NOW)["projects"]
    assert project["project_name"] == "独立项目名"
    task, = project["tasks"]
    assert task == {"task_id": "task-alpha", "run_ids": ["a", "b"], "task_title": "次项"}
    # A refresh of the same value may change the group winner. A tie uses the greater run ID.
    assert observe(6, 6, "b", project_name="乙", task_title="次项").applied
    observe(7, 6, "a", project_name="甲", task_title="首项")
    observe(8, 8, "d", task_id="separate", task_title="另一组")
    project, = r.build_snapshot(NOW)["projects"]
    assert project["project_name"] == "乙"
    assert {t["task_id"]: t["task_title"] for t in project["tasks"]} == {
        "task-alpha": "次项", "separate": "另一组"}


def test_late_event_fills_only_its_missing_field_and_suppressed_terminal_stays_silent():
    r = Reducer()
    current = observation(5, run_title="当前实例")
    r.apply_event({**current, "event_type": "run.completed"})
    result = r.apply_event(observation(2, project_name="补录项目", run_title="旧实例"))
    assert result.applied and result.out_of_order and not result.should_alert
    later = observation(6, task_title="补录任务")
    result = r.apply_event({**later, "event_type": "run.failed"})
    assert result.applied and result.alert_level == "critical" and not result.should_alert
    run, = r.build_snapshot(NOW)["runs"]
    assert (run["project_name"], run["run_title"], run["task_title"], run["work_state"]) == (
        "补录项目", "当前实例", "补录任务", "completed")


def test_http_websocket_sqlite_restart(tmp_path):
    db = tmp_path / "relay.sqlite"
    initial = observation(1)
    titled = observation(2, **LABELS)
    with TestClient(app(db, window=0.01)) as client:
        with client.websocket_connect("/ws/v1/stream", headers=TITLED_VIEWER) as ws:
            assert ws.receive_json()["type"] == "snapshot"
            post(client, initial)
            assert ws.receive_json()["cursor_seq"] == 1
            result, = post(client, titled)
            assert result["applied"] and not result["should_alert"]
            frame = ws.receive_json()
            assert frame["type"] == "snapshot_update"
            assert frame["snapshot"]["runs"][0].items() >= LABELS.items()

    with sqlite3.connect(db) as conn:
        body, = conn.execute("SELECT event_json FROM events WHERE cursor_seq=2").fetchone()
        assert all(value in body for value in LABELS.values())
        assert json.loads(body) == titled
    with TestClient(app(db)) as client:
        assert client.get("/api/v1/events", headers=TITLED_VIEWER).json()["events"][1]["event"] == titled
        view = client.get("/api/v1/snapshot", headers=TITLED_VIEWER).json()
        assert view["projects"][0]["tasks"][0]["task_title"] == LABELS["task_title"]
        assert view["projects"][0]["project_name"] == LABELS["project_name"]
        assert view["runs"] == frame["snapshot"]["runs"] and view["read_only"] is True
        with client.websocket_connect("/ws/v1/stream?after_cursor=1", headers=TITLED_VIEWER) as ws:
            history = ws.receive_json()
            assert history["type"] == "replay_events" and not history["should_alert"]
            assert history["events"][0]["event"] == titled
            assert ws.receive_json()["snapshot"]["runs"] == view["runs"]


def test_legacy_projections_are_detached():
    event = observation(1, **LABELS)
    view = snapshot(event)
    legacy_event = strip_display_fields_event(event)
    legacy_snapshot = strip_display_fields_snapshot(view)
    LEGACY_WIRE.validate(legacy_event)
    LEGACY_WIRE.validate(legacy_snapshot)
    legacy_event["payload"]["capabilities"].clear()
    legacy_snapshot["projects"][0]["tasks"][0]["run_ids"].clear()
    legacy_snapshot["runs"][0]["capabilities"].clear()
    assert event == observation(1, **LABELS)
    assert view == snapshot(event)


def test_mixed_version_simultaneous_readers(tmp_path):
    def check_event(event, titles):
        (WIRE if titles else LEGACY_WIRE).validate(event)
        if titles:
            assert event["payload"].items() >= titles.items()

    def check_view(view, titles):
        (WIRE if titles else LEGACY_WIRE).validate(view)
        if titles:
            run, = view["runs"]
            project, = view["projects"]
            assert run.items() >= titles.items()
            assert project["project_name"] == titles["project_name"]
            assert project["tasks"][0]["task_title"] == titles["task_title"]

    def read_frames(kind, titles, cursor):
        for ws, expected in ((old, None), (new, titles)):
            frame = ws.receive_json()
            assert (frame["type"], frame["cursor_seq"]) == (kind, cursor)
            if kind == "replay_events":
                entry, = frame["events"]
                check_event(entry["event"], expected)
                assert not frame["should_alert"] and not entry["should_alert"]
            else:
                check_view(frame["snapshot"], expected)
            if kind == "critical_update":
                check_event(frame["alert_event"], expected)

    def connect(query, headers):
        return client.websocket_connect("/ws/v1/stream?" + query, headers=headers)

    with TestClient(app(tmp_path / "mixed.sqlite", window=0.01)) as client:
        post(client, {**observation(1, **LABELS), "event_type": "approval.requested"})
        for headers, expected in ((VIEWER, None), (TITLED_VIEWER, LABELS),
                                  ({**VIEWER, "X-Agent-Monitor-Features": "no_display_titles"}, None)):
            check_view(client.get("/api/v1/snapshot", headers=headers).json(), expected)
            row, = client.get("/api/v1/events", headers=headers).json()["events"]
            check_event(row["event"], expected)

        with connect("after_cursor=0", VIEWER) as old, connect("after_cursor=0", TITLED_VIEWER) as new:
            read_frames("replay_events", LABELS, 1)
            read_frames("snapshot", LABELS, 1)
            normal = {**LABELS, "run_title": "普通更新"}
            post(client, observation(2, **normal))
            read_frames("snapshot_update", normal, 2)
            critical = {**LABELS, "run_title": "关键更新"}
            post(client, {**observation(3, **critical), "event_type": "run.failed"})
            read_frames("critical_update", critical, 3)

        with connect("after_cursor=99", VIEWER) as old, connect("after_cursor=99", TITLED_VIEWER) as new:
            read_frames("cursor_reset_required", critical, 3)
            read_frames("snapshot", critical, 3)


def test_field_high_water_survives_cross_stream_loss_and_sqlite_replay(tmp_path):
    def timed(stream, seq, second, **labels):
        return {**observation(seq, **labels), "producer_id": stream, "event_id": f"{stream}-{seq}",
                "observed_at": f"2026-12-04T04:00:{second:02d}Z"}

    sequence = [timed("a", 1, 10, run_title="甲", project_name="甲"),
                timed("b", 1, 30, run_title="乙", project_name="乙"),
                timed("a", 10, 20, run_title="较早观察", project_name="较早观察"),
                timed("a", 9, 40, run_title="同流迟到", project_name="同流迟到", task_title="迟到补齐")]

    def check(client):
        view = client.get("/api/v1/snapshot", headers=TITLED_VIEWER).json()
        assert view["cursor_seq"] == 4
        assert view["runs"][0].items() >= dict(run_title="乙", project_name="乙", task_title="迟到补齐").items()
        assert view["projects"][0]["project_name"] == "乙"
        assert view["projects"][0]["tasks"][0]["task_title"] == "迟到补齐"

    db = tmp_path / "order.sqlite"
    with TestClient(app(db)) as client:
        results = post(client, {"events": sequence})
        assert not results[2]["applied"]
        assert results[3]["out_of_order"] and results[3]["applied"]
        check(client)
    with TestClient(app(db)) as client:
        check(client)


def test_unmapped_directories_keep_names_on_their_own_runs():
    reducer = Reducer()
    with Outbox(":memory:") as queue:
        for name in ("Alpha", "Beta"):
            event = codex_hook.observe(dict(session_id=name, cwd="/examples/" + name,
                                            hook_event_name="SessionStart"), "codex_cli", Redactor(), queue)
            reducer.apply_event(event)
            view = reducer.build_snapshot(NOW)
            run = next(r for r in view["runs"] if r["run_id"] == event["payload"]["run_id"])
            assert run["project_name"] == name
            group, = view["projects"]
            assert group["project_id"] == "project-unmapped" and "project_name" not in group
    assert {r["project_name"] for r in view["runs"]} == {"Alpha", "Beta"}
