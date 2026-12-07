"""Forward-compatible V1 telemetry extensions: claude_code, activity, usage_summary and negotiation."""

from copy import deepcopy
import json
import sqlite3

from fastapi.testclient import TestClient
import pytest

from test_display_protocol import LABELS, LEGACY_WIRE, TITLED_VIEWER, observation
from test_reducer import NOW, SCHEMA, WIRE, events, step, validator
from test_relay import COLLECTOR, VIEWER, app, post
from shared.protocol import (
    ACTIVITY_KINDS, DISPLAY_FIELDS, FAILURE_REASONS, TELEMETRY_FIELDS, Reducer,
    merge_remote_snapshot, strip_display_fields_event, strip_display_fields_snapshot,
    strip_telemetry_fields_event, strip_telemetry_fields_snapshot, validate_event,
)

FULL_VIEWER = {**VIEWER, "X-Agent-Monitor-Features": " other , DiSpLaY_TiTlEs , LiVe_TeLeMeTrY "}
TELEMETRY_ONLY_VIEWER = {**VIEWER, "X-Agent-Monitor-Features": "LIVE_TELEMETRY"}


def _v096_wire():
    defs = deepcopy(SCHEMA["$defs"])
    defs["Source"]["enum"] = ["codex_cli", "codex_desktop", "antigravity"]
    for name in ("RunPayload", "Run"):
        for key in TELEMETRY_FIELDS:
            defs[name]["properties"].pop(key, None)
    defs["HeartbeatPayload"]["properties"].pop("usage_summary", None)
    defs["MonitorSnapshot"]["properties"].pop("usage_summary", None)
    return WIRE.evolve(schema={**SCHEMA, "$defs": defs})


V096_WIRE = _v096_wire()

SAMPLE_USAGE = {
    "captured_at": "2026-12-04T04:01:00Z",
    "sources": [
        {
            "source": "codex_cli", "window_5h_used_pct": 42.5,
            "window_5h_reset_at": "2026-12-04T08:00:00Z", "window_7d_used_pct": 18,
            "window_7d_reset_at": "2026-12-10T00:00:00Z", "today_total_tokens": 128400,
            "today_input_tokens": 90000, "today_output_tokens": 18400, "today_cached_input_tokens": 20000,
        },
        {
            "source": "claude_code", "window_5h_used_pct": None, "window_5h_reset_at": None,
            "window_7d_used_pct": 0.0, "window_7d_reset_at": None, "today_total_tokens": 4096,
            "today_input_tokens": None, "today_output_tokens": None, "today_cached_input_tokens": None,
        },
    ],
}


def hb_event(seq: int, observed_at: str = "2026-12-04T04:01:00Z", *, stream: str = "mac", **payload):
    return {
        "protocol_version": 1, "event_id": f"{stream}-hb-{seq}", "producer_id": stream,
        "producer_epoch": "boot-1", "seq": seq, "observed_at": observed_at,
        "event_type": "collector.heartbeat", "payload": {"status": "alive", **payload},
    }


def test_source_and_activity_schema_parity():
    assert ACTIVITY_KINDS == (
        "thinking", "reading", "searching", "editing",
        "executing", "testing", "browsing", "delegating",
    )
    assert FAILURE_REASONS == (
        "tool_error", "rate_limited", "quota_exceeded", "max_turns",
        "api_error", "context_overflow", "interrupted", "unknown",
    )
    assert TELEMETRY_FIELDS == ("activity", "activity_detail", "failure_reason")

    for src in (
        "codex_cli", "codex_desktop", "antigravity", "claude_code",
        "workbuddy", "kimi_code", "zcode", "qwen_code", "qoder", "deepseek_harness",
    ):
        ev = observation(1, source=src)
        validate_event(ev)
        WIRE.validate(ev)

    for act in (None, *ACTIVITY_KINDS):
        for detail in (None, "编辑 outbox.py · 🚀", "进" * 80):
            ev = observation(1, source="claude_code", activity=act, activity_detail=detail)
            validate_event(ev)
            WIRE.validate(ev)
            reducer = Reducer()
            reducer.apply_event(ev)
            snap = reducer.build_snapshot(NOW)
            WIRE.validate(snap)
            assert merge_remote_snapshot(None, snap, NOW)["runs"] == snap["runs"]

    for bad_act in ("coding", "IDLE", "", "thinking ", 1, True, []):
        ev = observation(1, activity=bad_act)
        assert not WIRE.is_valid(ev)
        with pytest.raises(ValueError):
            validate_event(ev)

    for bad_detail in ("", " ", " 前导空格", "尾随空格 ", "多行\n进度", "控制\x00字符", "超" * 81, 42, True):
        ev = observation(1, activity="editing", activity_detail=bad_detail)
        assert not WIRE.is_valid(ev)
        with pytest.raises(ValueError):
            validate_event(ev)


def test_usage_summary_schema_and_offline_validator_parity():
    minimal = {"captured_at": NOW, "sources": [{"source": "codex_cli"}]}
    sixteen = {
        "captured_at": NOW,
        "sources": [{"source": "codex_cli", "window_5h_used_pct": i * 6.25} for i in range(16)],
    }
    for usage in (None, SAMPLE_USAGE, minimal, {"captured_at": NOW, "sources": []}, sixteen):
        ev = hb_event(1, usage_summary=usage)
        validate_event(ev)
        WIRE.validate(ev)
        reducer = Reducer()
        reducer.apply_event(ev)
        snap = reducer.build_snapshot(NOW)
        WIRE.validate(snap)
        merge_remote_snapshot(None, snap, NOW)

    snap_null = {**Reducer().build_snapshot(NOW), "usage_summary": None}
    WIRE.validate(snap_null)
    merge_remote_snapshot(None, snap_null, NOW)

    bad_sources = [
        {"window_5h_used_pct": 10}, {"source": None}, {"source": "cursor"}, {"source": "codex_cli", "extra": 1},
        {"source": "codex_cli", "window_5h_used_pct": -0.1}, {"source": "codex_cli", "window_5h_used_pct": 100.01},
        {"source": "codex_cli", "window_7d_used_pct": True}, {"source": "codex_cli", "window_7d_used_pct": "50"},
        {"source": "codex_cli", "today_total_tokens": -1}, {"source": "codex_cli", "today_input_tokens": 2**63},
        {"source": "codex_cli", "today_output_tokens": 1.5}, {"source": "codex_cli", "today_cached_input_tokens": False},
        {"source": "codex_cli", "window_5h_reset_at": "2026-12-04T08:00:00+00:00"},
        {"source": "codex_cli", "window_7d_reset_at": "2026-02-30T00:00:00Z"},
    ]
    for bad_src in bad_sources:
        ev = hb_event(1, usage_summary={"captured_at": NOW, "sources": [bad_src]})
        assert not WIRE.is_valid(ev)
        with pytest.raises(ValueError):
            validate_event(ev)

    for non_finite in (float("nan"), float("inf"), float("-inf")):
        bad_nf = {"captured_at": NOW, "sources": [{"source": "codex_cli", "window_5h_used_pct": non_finite}]}
        with pytest.raises(ValueError):
            validate_event(hb_event(1, usage_summary=bad_nf))

    too_many = {"captured_at": NOW, "sources": [{"source": "codex_cli"} for _ in range(17)]}
    for bad_summary in (
        too_many, {"captured_at": "bad", "sources": []}, {"captured_at": NOW},
        {"sources": []}, {"captured_at": NOW, "sources": [], "extra": True},
    ):
        ev = hb_event(1, usage_summary=bad_summary)
        assert not WIRE.is_valid(ev)
        with pytest.raises(ValueError):
            validate_event(ev)
        bad_snap = {**Reducer().build_snapshot(NOW), "usage_summary": bad_summary}
        assert not validator("MonitorSnapshot").is_valid(bad_snap)
        with pytest.raises(ValueError):
            merge_remote_snapshot(None, bad_snap, NOW)

    with pytest.raises(ValueError):
        validate_event(observation(1, usage_summary=SAMPLE_USAGE))
    with pytest.raises(ValueError):
        validate_event(hb_event(2, activity="thinking"))


def test_activity_lifecycle_freshness_idle_terminal_and_turn_switch():
    r = Reducer()
    base = events("parallel_projects")[0]

    def emit(seq, sec, kind, *, stream="a", turn_id="turn-1", **payload):
        ev = step(base, seq, kind, turn_id=turn_id, **payload)
        ev.update(producer_id=stream, event_id=f"{stream}-{seq}-{kind}",
                  observed_at=f"2026-12-04T04:00:{sec:02d}Z")
        return r.apply_event(ev)

    emit(1, 1, "run.started", activity=None, activity_detail=None)
    run, = r.build_snapshot(NOW)["runs"]
    assert "activity" not in run and "activity_detail" not in run

    assert emit(2, 2, "tool.started", activity="editing", activity_detail="编辑 outbox.py").applied
    run, = r.build_snapshot(NOW)["runs"]
    assert (run["activity"], run["activity_detail"]) == ("editing", "编辑 outbox.py")

    assert emit(3, 3, "run.observed", project_name="AgentMonitor").applied
    run, = r.build_snapshot(NOW)["runs"]
    assert (run["activity"], run["activity_detail"], run["project_name"]) == ("editing", "编辑 outbox.py", "AgentMonitor")

    # Switching activity without detail clears stale detail from the previous tool.
    assert emit(5, 10, "tool.finished", activity="thinking").applied
    run, = r.build_snapshot(NOW)["runs"]
    assert run["activity"] == "thinking" and "activity_detail" not in run

    # Out-of-order events do not rewind telemetry, while missing display titles still backfill.
    late_same = emit(4, 15, "tool.started", activity="reading", activity_detail="旧同流", run_title="补录标题")
    assert late_same.applied and late_same.out_of_order
    assert not emit(1, 9, "tool.started", stream="b", activity="searching", activity_detail="旧跨流").applied
    assert not emit(2, 10, "tool.started", stream="b", activity="searching", activity_detail="同时刻跨流").applied
    run, = r.build_snapshot(NOW)["runs"]
    assert run["activity"] == "thinking" and "activity_detail" not in run and run["run_title"] == "补录标题"

    assert emit(6, 11, "tool.started", activity="testing", activity_detail="运行 pytest").applied
    assert emit(7, 12, "run.observed", activity_detail="运行 pytest -q").applied
    assert r.build_snapshot(NOW)["runs"][0]["activity_detail"] == "运行 pytest -q"
    assert emit(8, 13, "run.observed", activity_detail=None).applied
    run, = r.build_snapshot(NOW)["runs"]
    assert run["activity"] == "testing" and "activity_detail" not in run

    # run.idle clears telemetry unconditionally; idle run ignores observation telemetry.
    assert emit(9, 14, "run.idle", activity="editing", activity_detail="不应保留").applied
    run, = r.build_snapshot(NOW)["runs"]
    assert run["work_state"] == "idle" and "activity" not in run and "activity_detail" not in run
    assert not emit(10, 15, "run.observed", activity="thinking").applied
    assert "activity" not in r.build_snapshot(NOW)["runs"][0]

    assert emit(11, 16, "approval.requested", request_id="req-1", activity="executing", activity_detail="等待授权").applied
    run, = r.build_snapshot(NOW)["runs"]
    assert (run["work_state"], run["activity"], run["activity_detail"]) == ("approval_requested", "executing", "等待授权")
    assert emit(12, 17, "approval.resolved", request_id="req-1", activity="thinking").applied
    assert r.build_snapshot(NOW)["runs"][0]["activity"] == "thinking"

    # Switching to a new open turn clears prior turn's telemetry; retired turns cannot clobber active turn.
    assert emit(13, 18, "tool.started", activity="browsing", activity_detail="查阅文档").applied
    assert emit(14, 19, "turn.started", turn_id="turn-2").applied
    run, = r.build_snapshot(NOW)["runs"]
    assert run["turn_id"] == "turn-2" and "activity" not in run and "activity_detail" not in run

    assert emit(15, 20, "tool.started", turn_id="turn-2", activity="delegating", activity_detail="派发子任务").applied
    emit(16, 21, "turn.ended", turn_id="turn-1")
    run, = r.build_snapshot(NOW)["runs"]
    assert (run["turn_id"], run["activity"], run["activity_detail"]) == ("turn-2", "delegating", "派发子任务")


@pytest.mark.parametrize("terminal", [
    "turn.ended", "run.completed", "run.failed", "turn.failed", "stop_failure", "run.cancelled",
])
def test_every_terminal_clears_activity_and_resists_late_events(terminal):
    r = Reducer()
    base = events("parallel_projects")[0]
    r.apply_event(step(base, 1, "tool.started", activity="executing", activity_detail="构建包"))
    assert r.build_snapshot(NOW)["runs"][0]["activity"] == "executing"
    r.apply_event(step(base, 3, terminal, activity="executing", activity_detail="终态不应保留"))
    run, = r.build_snapshot(NOW)["runs"]
    assert "activity" not in run and "activity_detail" not in run
    assert not r.apply_event(step(base, 2, "tool.started", activity="reading", activity_detail="迟到")).applied
    run, = r.build_snapshot(NOW)["runs"]
    assert "activity" not in run and "activity_detail" not in run


def test_heartbeat_usage_summary_freshness_retention_and_detachment():
    r = Reducer()
    assert "usage_summary" not in r.build_snapshot(NOW)
    assert r.apply_event(hb_event(1, "2026-12-04T04:00:10Z", usage_summary=None)).applied
    assert "usage_summary" not in r.build_snapshot(NOW)

    assert r.apply_event(hb_event(2, "2026-12-04T04:01:00Z", usage_summary=SAMPLE_USAGE)).applied
    snap1 = r.build_snapshot(NOW)
    assert snap1["usage_summary"] == SAMPLE_USAGE
    snap1["usage_summary"]["sources"].clear()
    assert len(r.build_snapshot(NOW)["usage_summary"]["sources"]) == 2

    # Plain heartbeat advances mac_last_seen_at without wiping usage_summary.
    assert r.apply_event(hb_event(3, "2026-12-04T04:01:30Z")).applied
    snap2 = r.build_snapshot(NOW)
    assert snap2["mac_last_seen_at"] == "2026-12-04T04:01:30Z" and snap2["usage_summary"] == SAMPLE_USAGE

    stale_capture = {**SAMPLE_USAGE, "captured_at": "2026-12-04T04:00:30Z", "sources": []}
    assert r.apply_event(hb_event(4, "2026-12-04T04:02:00Z", usage_summary=stale_capture)).applied
    assert r.build_snapshot(NOW)["usage_summary"] == SAMPLE_USAGE
    assert not r.apply_event(hb_event(5, "2026-12-04T04:00:20Z", usage_summary=stale_capture)).applied

    updated = {
        "captured_at": SAMPLE_USAGE["captured_at"],
        "sources": [{**SAMPLE_USAGE["sources"][0], "today_total_tokens": 256000}],
    }
    assert r.apply_event(hb_event(6, "2026-12-04T04:02:30Z", usage_summary=updated)).applied
    assert r.build_snapshot(NOW)["usage_summary"] == updated


def test_strip_helpers_detach_and_downgrade_claude_source():
    ev = observation(1, source="claude_code", **LABELS, activity="editing", activity_detail="编辑 app.py")
    hb = hb_event(2, usage_summary=SAMPLE_USAGE)
    r = Reducer()
    r.apply_event(ev)
    r.apply_event(hb)
    snap = r.build_snapshot(NOW)

    stripped_ev = strip_telemetry_fields_event(ev)
    stripped_hb = strip_telemetry_fields_event(hb)
    stripped_snap = strip_telemetry_fields_snapshot(snap)
    V096_WIRE.validate(stripped_ev)
    V096_WIRE.validate(stripped_hb)
    V096_WIRE.validate(stripped_snap)
    assert stripped_ev["payload"]["source"] == "codex_cli"
    assert stripped_snap["runs"][0]["source"] == "codex_cli"
    assert "usage_summary" not in stripped_hb["payload"] and "usage_summary" not in stripped_snap

    keep_src = strip_telemetry_fields_event(ev, compat_source=False)
    assert keep_src["payload"]["source"] == "claude_code"
    assert not any(k in keep_src["payload"] for k in TELEMETRY_FIELDS)

    v081_ev = strip_display_fields_event(stripped_ev)
    v081_snap = strip_display_fields_snapshot(stripped_snap)
    LEGACY_WIRE.validate(v081_ev)
    LEGACY_WIRE.validate(v081_snap)
    v081_ev["payload"]["capabilities"].clear()
    v081_snap["runs"][0]["capabilities"].clear()
    assert ev["payload"]["source"] == "claude_code" and ev["payload"]["activity"] == "editing"
    assert snap["usage_summary"] == SAMPLE_USAGE and snap["runs"][0]["source"] == "claude_code"

    for new_src in ("workbuddy", "kimi_code", "zcode", "qwen_code", "qoder"):
        new_ev = observation(10, source=new_src, **LABELS, activity="reading", activity_detail="阅读 main.py")
        r_new = Reducer()
        r_new.apply_event(new_ev)
        new_snap = r_new.build_snapshot(NOW)
        s_ev = strip_telemetry_fields_event(new_ev)
        s_snap = strip_telemetry_fields_snapshot(new_snap)
        V096_WIRE.validate(s_ev)
        V096_WIRE.validate(s_snap)
        assert s_ev["payload"]["source"] == "codex_cli"
        assert s_snap["runs"][0]["source"] == "codex_cli"
        LEGACY_WIRE.validate(strip_display_fields_event(s_ev))
        LEGACY_WIRE.validate(strip_display_fields_snapshot(s_snap))


def test_four_way_feature_negotiation_and_sqlite_restart(tmp_path):
    db = tmp_path / "telemetry.sqlite"
    claude_wait = {
        **observation(1, source="claude_code", **LABELS, activity="executing", activity_detail="请求执行 Bash"),
        "event_type": "approval.requested",
    }
    hb = hb_event(1, "2026-12-04T04:01:00Z", usage_summary=SAMPLE_USAGE)
    progress = observation(
        2, source="claude_code", **{**LABELS, "run_title": "Claude 实时进度"},
        activity="testing", activity_detail="运行 pytest",
    )
    failed = {
        **observation(
            3, source="claude_code", **{**LABELS, "run_title": "Claude 失败告警"},
            activity="testing", activity_detail="终态归空", failure_reason="rate_limited",
        ),
        "event_type": "run.failed",
    }

    def verify_event(event, *, titles: bool, telemetry: bool):
        (WIRE if telemetry else (V096_WIRE if titles else LEGACY_WIRE)).validate(event)
        p = event["payload"]
        if event["event_type"] == "collector.heartbeat":
            assert ("usage_summary" in p) is telemetry
            return
        assert (p["source"] == "claude_code") is telemetry
        if not telemetry:
            assert p["source"] == "codex_cli" and not any(k in p for k in TELEMETRY_FIELDS)
        for key in DISPLAY_FIELDS:
            assert (key in p) is titles

    def verify_snapshot(snap, *, titles: bool, telemetry: bool, expect_active: bool):
        (WIRE if telemetry else (V096_WIRE if titles else LEGACY_WIRE)).validate(snap)
        assert ("usage_summary" in snap) is telemetry
        run, = snap["runs"]
        assert (run["source"] == "claude_code") is telemetry
        if telemetry and expect_active:
            assert "activity" in run and "activity_detail" in run
            assert "failure_reason" not in run
        elif telemetry and run["work_state"] == "failed":
            assert run.get("failure_reason") == "rate_limited"
            assert "activity" not in run and "activity_detail" not in run
        else:
            assert not any(k in run for k in TELEMETRY_FIELDS)
        for key in DISPLAY_FIELDS:
            assert (key in run) is titles

    matrix = (
        (VIEWER, False, False), (TITLED_VIEWER, True, False),
        (TELEMETRY_ONLY_VIEWER, False, True), (FULL_VIEWER, True, True),
    )

    with TestClient(app(db, window=0.01)) as client:
        post(client, claude_wait)
        assert client.post("/api/v1/heartbeat", headers=COLLECTOR, json=hb).status_code == 200
        split_headers = [
            ("Authorization", VIEWER["Authorization"]),
            ("X-Agent-Monitor-Features", "display_titles"),
            ("X-Agent-Monitor-Features", "live_telemetry"),
        ]
        verify_snapshot(
            client.get("/api/v1/snapshot", headers=split_headers).json(),
            titles=True, telemetry=True, expect_active=True,
        )
        for headers, titles, telemetry in matrix:
            res = client.get("/api/v1/snapshot", headers=headers)
            assert res.status_code == 200 and res.headers["Vary"] == "X-Agent-Monitor-Features"
            verify_snapshot(res.json(), titles=titles, telemetry=telemetry, expect_active=True)
            rows = client.get("/api/v1/events", headers=headers).json()["events"]
            assert len(rows) == 2
            for row in rows:
                verify_event(row["event"], titles=titles, telemetry=telemetry)

        with (
            client.websocket_connect("/ws/v1/stream?after_cursor=0", headers=VIEWER) as ws_legacy,
            client.websocket_connect("/ws/v1/stream?after_cursor=0", headers=TITLED_VIEWER) as ws_titled,
            client.websocket_connect("/ws/v1/stream?after_cursor=0", headers=TELEMETRY_ONLY_VIEWER) as ws_telem,
            client.websocket_connect("/ws/v1/stream?after_cursor=0", headers=FULL_VIEWER) as ws_full,
        ):
            conns = (
                (ws_legacy, False, False), (ws_titled, True, False),
                (ws_telem, False, True), (ws_full, True, True),
            )
            for ws, titles, telemetry in conns:
                replay = ws.receive_json()
                assert replay["type"] == "replay_events" and len(replay["events"]) == 2
                for entry in replay["events"]:
                    verify_event(entry["event"], titles=titles, telemetry=telemetry)
                init = ws.receive_json()
                assert init["type"] == "snapshot"
                verify_snapshot(init["snapshot"], titles=titles, telemetry=telemetry, expect_active=True)

            post(client, progress)
            for ws, titles, telemetry in conns:
                upd = ws.receive_json()
                assert upd["type"] == "snapshot_update" and upd["cursor_seq"] == 3
                verify_snapshot(upd["snapshot"], titles=titles, telemetry=telemetry, expect_active=True)

            post(client, failed)
            for ws, titles, telemetry in conns:
                crit = ws.receive_json()
                assert crit["type"] == "critical_update" and crit["cursor_seq"] == 4
                verify_event(crit["alert_event"], titles=titles, telemetry=telemetry)
                verify_snapshot(crit["snapshot"], titles=titles, telemetry=telemetry, expect_active=False)

        with (
            client.websocket_connect("/ws/v1/stream?after_cursor=99", headers=TITLED_VIEWER) as ws_titled,
            client.websocket_connect("/ws/v1/stream?after_cursor=99", headers=FULL_VIEWER) as ws_full,
        ):
            for ws, titles, telemetry in ((ws_titled, True, False), (ws_full, True, True)):
                reset, snap_frame = ws.receive_json(), ws.receive_json()
                assert reset["type"] == "cursor_reset_required" and snap_frame["type"] == "snapshot"
                verify_snapshot(reset["snapshot"], titles=titles, telemetry=telemetry, expect_active=False)
                verify_snapshot(snap_frame["snapshot"], titles=titles, telemetry=telemetry, expect_active=False)

    with sqlite3.connect(db) as conn:
        stored_first, = conn.execute("SELECT event_json FROM events WHERE cursor_seq=1").fetchone()
        assert json.loads(stored_first) == claude_wait
    with TestClient(app(db)) as client:
        restored = client.get("/api/v1/snapshot", headers=FULL_VIEWER).json()
        assert restored["usage_summary"] == SAMPLE_USAGE
        assert restored["runs"][0]["source"] == "claude_code"
        assert restored["runs"][0]["work_state"] == "failed" and "activity" not in restored["runs"][0]
        assert restored["runs"][0]["failure_reason"] == "rate_limited"


def test_failure_reason_schema_validation_strip_and_422_sender_downgrade():
    from collector.outbox import Outbox
    from collector.redactor import Redactor
    from collector.sender import Sender

    base = events("parallel_projects")[0]
    for reason in (None, *FAILURE_REASONS):
        for kind in ("run.failed", "turn.failed", "stop_failure"):
            ev = step(base, 1, kind, failure_reason=reason)
            validate_event(ev)
            WIRE.validate(ev)
            r = Reducer()
            r.apply_event(ev)
            snap = r.build_snapshot(NOW)
            WIRE.validate(snap)
            assert snap["runs"][0].get("failure_reason") == reason
            stripped_ev = strip_telemetry_fields_event(ev)
            stripped_snap = strip_telemetry_fields_snapshot(snap)
            V096_WIRE.validate(stripped_ev)
            V096_WIRE.validate(stripped_snap)
            assert "failure_reason" not in stripped_ev["payload"]
            assert "failure_reason" not in stripped_snap["runs"][0]

    for bad in ("", "RATE_LIMITED", "boom", 123, True, []):
        bad_ev = step(base, 2, "turn.failed", failure_reason=bad)
        assert not WIRE.is_valid(bad_ev)
        with pytest.raises(ValueError):
            validate_event(bad_ev)

    posted: list[list[dict]] = []
    statuses = iter([422, 200])

    def old_relay(body: dict) -> int:
        posted.append(body["events"])
        return next(statuses)

    with Outbox(":memory:") as q:
        ident = Redactor().independent("antigravity", "ag-fail-compat", None)
        q.observe_hook(ident, "turn.failed", failure_reason="max_turns")
        sender = Sender(q, old_relay)
        sender.next_heartbeat = float("inf")
        assert sender.tick() is True and len(posted) == 2
        assert posted[0][0]["payload"]["failure_reason"] == "max_turns"
        assert "failure_reason" not in posted[1][0]["payload"]
        V096_WIRE.validate(posted[1][0])
