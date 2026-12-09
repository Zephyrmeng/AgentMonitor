"""Exercise the relay through its authenticated HTTP and WebSocket interfaces."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
from time import monotonic, sleep

from fastapi.testclient import TestClient
import httpcore
import httpx
import pytest
from starlette.websockets import WebSocketDisconnect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from relay import cli, create_app
from relay.stream import Relay
from scripts import android_test_harness
from shared.protocol import merge_remote_snapshot

COLLECTOR = {"Authorization": "Bearer collector-test"}
VIEWER = {"Authorization": "Bearer viewer-test"}
READ_ONLY = {
    "error": "READ_ONLY_V1", "read_only": True, "control_supported": False,
    "message": "V1 is strictly read-only",
}


def app(path=":memory:", *, window=0.15, stale=90, drain_timeout=5.0):
    return create_app(path, collector_token="collector-test", viewer_tokens=["viewer-test"],
                      normal_coalesce_seconds=window, stale_after_seconds=stale,
                      drain_defer_timeout_seconds=drain_timeout)


def fixture(name):
    return json.loads((ROOT / "fixtures/events" / f"{name}.json").read_text())


def post(client, value):
    response = client.post("/api/v1/events", headers=COLLECTOR, json=value)
    assert response.status_code == 200, response.text
    return response.json()["results"]


def sample(seq, kind, **payload):
    base = fixture("bound_waits")[0]
    return {**base, "event_id": f"relay-e-{seq}", "seq": seq, "event_type": kind,
            "payload": {**base["payload"], **payload}}


def heartbeat(seq, *, age=0):
    observed = datetime.now(timezone.utc) - timedelta(seconds=age)
    return {"producer_id": "mac", "producer_epoch": "boot-1", "event_id": f"mac-{seq}",
            "seq": seq, "observed_at": observed.isoformat().replace("+00:00", "Z")}


from shared.protocol.telemetry import _utc as _parse_utc


def assert_utc_order(received, broadcast):
    assert _parse_utc(received) <= _parse_utc(broadcast)


def test_utc_order_across_fractional_second_boundary():
    assert_utc_order("2026-12-04T00:00:00Z", "2026-12-04T00:00:00.123456Z")


def test_separate_roles_and_commands_deny_all():
    with TestClient(app()) as client:
        anon_health = client.get("/healthz")
        assert anon_health.status_code == 200
        assert anon_health.json() == {"status": "ok", "read_only": True}
        assert "no-store" in anon_health.headers.get("cache-control", "")
        assert "authorization" in anon_health.headers.get("vary", "").lower()
        assert client.get("/healthz", headers=VIEWER).json()["read_only"] is True
        for url in ("/api/v1/snapshot", "/api/v1/events"):
            assert client.get(url).status_code == 401
            assert client.get(url, headers=COLLECTOR).status_code == 200
            assert client.get(url, headers=VIEWER).status_code == 200
        for url in ("/api/v1/events", "/api/v1/heartbeat"):
            assert client.post(url, headers=VIEWER).status_code == 403
        for credentials in (VIEWER, COLLECTOR):
            refusal = client.post("/api/v1/commands", headers=credentials, content="{bad")
            assert refusal.status_code == 403 and refusal.json() == READ_ONLY
        assert client.post("/api/v1/commands").status_code == 401
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/v1/stream?token=invalid"):
                pytest.fail("unauthorized stream connected")
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/v1/stream?token=viewer-test", headers={
                "Authorization": "Bearer invalid",
            }):
                pytest.fail("invalid header was overridden by the query credential")
        with client.websocket_connect("/ws/v1/stream", headers=VIEWER) as ws:
            assert ws.receive_json()["type"] == "snapshot"
            ws.send_json({"type": "command"})
            assert ws.receive()["code"] == 1008


def test_invalid_event_never_echoed_and_whole_batch_rejected():
    valid = sample(1, "run.started")
    secret = "confidential-unredacted-command"
    invalid = {**valid, "payload": {**valid["payload"], "cmd": secret}}
    with TestClient(app()) as client:
        cases = (
            {"events": [valid, invalid]}, {"events": [valid], "extra": secret},
            {"events": []}, "incorrect", {**valid, "observed_at": "2026-02-31T00:00:00Z"},
        )
        for value in cases:
            response = client.post("/api/v1/events", headers=COLLECTOR, json=value)
            assert response.status_code == 422
            assert secret not in response.text
        response = client.post("/api/v1/events", headers=COLLECTOR, content="{bad")
        assert response.status_code == 422
        assert client.get("/healthz", headers=VIEWER).json()["cursor_seq"] == 0
        for value in ("-1", "bad", "10000000000000000000"):
            assert client.get("/api/v1/events", headers=VIEWER,
                              params={"after_cursor": value}).status_code == 422


def test_batch_limit_rejects_257_events_and_accepts_256():
    batch = [sample(i, "tool.finished") for i in range(1, 258)]
    with TestClient(app()) as client:
        assert client.post("/api/v1/events", headers=COLLECTOR, json={"events": batch}).status_code == 422
        assert client.get("/healthz", headers=VIEWER).json()["cursor_seq"] == 0
        results = post(client, {"events": batch[:256]})
        assert len(results) == results[-1]["cursor_seq"] == 256


def test_heartbeat_both_ingress_paths_and_clock_health_without_work_reset():
    with TestClient(app(window=0.02, stale=1)) as client:
        post(client, sample(1, "run.started"))
        initial = client.get("/healthz", headers=VIEWER).json()
        assert initial["link_health"] == "unsynced" and initial["mac_last_seen_at"] is None
        with client.websocket_connect("/ws/v1/stream", headers=VIEWER) as ws:
            assert ws.receive_json()["snapshot"]["link_health"] == "unsynced"
            hb = heartbeat(1)
            response = client.post("/api/v1/heartbeat", headers=COLLECTOR, json=hb)
            assert response.status_code == 200
            assert client.get("/healthz", headers=VIEWER).json()["mac_last_seen_at"] == hb["observed_at"]
            frame = ws.receive_json()
            if frame["cursor_seq"] < 2:  # Coalesced timer from seq=1 may land after ws subscribe on slow CI.
                assert frame["type"] == "snapshot_update" and frame["snapshot"]["link_health"] == "unsynced"
                frame = ws.receive_json()
            assert frame["type"] == "snapshot_update" and frame["cursor_seq"] == 2
            online = frame["snapshot"]
            assert online["link_health"] == "online"
            stale = ws.receive_json()["snapshot"]
            assert stale["link_health"] == "collector_stale"
            assert stale["snapshot_version"] > online["snapshot_version"]
            assert stale["runs"] == online["runs"]
            assert stale["data_as_of"] == online["data_as_of"]
            old = {**heartbeat(2, age=120), "protocol_version": 1,
                   "event_type": "collector.heartbeat", "payload": {"status": "alive"}}
            assert post(client, old)[0]["applied"] is False
            assert client.get("/healthz", headers=VIEWER).json()["mac_last_seen_at"] == hb["observed_at"]


def test_normal_window_coalesces_latest_state():
    with TestClient(app(window=0.15)) as client:
        with client.websocket_connect("/ws/v1/stream", headers=VIEWER) as ws:
            initial = ws.receive_json()
            start = monotonic()
            post(client, {"events": [sample(1, "run.started"), sample(2, "tool.finished")]})
            update = ws.receive_json()
            elapsed = monotonic() - start
            assert elapsed >= 0.12
            assert update["type"] == "snapshot_update" and update["cursor_seq"] == 2
            assert update["snapshot"]["snapshot_version"] > initial["snapshot"]["snapshot_version"]
            assert update["snapshot"]["summary"]["running_count"] == 1


def test_critical_fans_out_immediately_and_consumes_pending_normal_window():
    window = 0.4
    with TestClient(app(window=window)) as client:
        with client.websocket_connect("/ws/v1/stream", headers=VIEWER) as first:
            with client.websocket_connect("/ws/v1/stream", headers=VIEWER) as second:
                assert first.receive_json()["type"] == second.receive_json()["type"] == "snapshot"
                approval = sample(2, "approval.requested", request_id="approve")
                post(client, sample(1, "run.started"))
                start = monotonic()
                post(client, approval)
                critical = first.receive_json()
                assert monotonic() - start < window
                assert critical == second.receive_json()
                assert critical["type"] == "critical_update"
                assert critical["alert_event"] == approval
                assert critical["snapshot"]["summary"]["pending_attention_count"] == 1
                assert_utc_order(critical["server_received_at"], critical["server_broadcast_at"])
                assert post(client, approval)[0]["duplicate"]
                sleep(window + 0.03)  # Give any uncancelled timer a chance to emit a stray frame.
                post(client, sample(3, "reply.requested", request_id="reply"))
                assert first.receive_json()["cursor_seq"] == second.receive_json()["cursor_seq"] == 3


def test_timeline_only_arrival_is_queryable_without_a_state_broadcast():
    window = 0.10
    with TestClient(app(window=window)) as client:
        with client.websocket_connect("/ws/v1/stream", headers=VIEWER) as ws:
            assert ws.receive_json()["type"] == "snapshot"
            post(client, sample(1, "turn.ended"))
            assert ws.receive_json()["cursor_seq"] == 1
            event = sample(2, "tool.finished")
            result = post(client, event)[0]
            assert not result["applied"] and not result["duplicate"] and not result["should_alert"]
            entries = client.get("/api/v1/events?after_cursor=1", headers=VIEWER).json()
            assert entries["cursor_seq"] == 2 and entries["events"][0]["event"] == event
            sleep(window + 0.03)
            post(client, sample(3, "run.completed"))
            next_frame = ws.receive_json()
            assert next_frame["type"] == "critical_update" and next_frame["cursor_seq"] == 3


def test_restart_preserves_wire_arrivals_version_floor_and_silent_reconnect(tmp_path):
    path = tmp_path / "relay.sqlite"
    first_event = sample(1, "run.started")
    wait = sample(2, "approval.requested", request_id="approve")
    with TestClient(app(path)) as client:
        assert [r["cursor_seq"] for r in post(client, {"events": [first_event, wait, wait]})] == [1, 2, 2]
        old = client.get("/api/v1/snapshot", headers=VIEWER).json()
        assert old["summary"]["pending_attention_count"] == 1
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT cursor_seq, event_id, event_json, received_at FROM events ORDER BY cursor_seq").fetchall()
        assert [(r[0], r[1], json.loads(r[2])) for r in rows] == [
            (1, first_event["event_id"], first_event), (2, wait["event_id"], wait)
        ]
        assert all(r[3].endswith("Z") for r in rows)
        assert db.execute("SELECT value FROM meta WHERE key = 'snapshot_version'").fetchone() == (old["snapshot_version"],)

    with TestClient(app(path)) as client:
        late = sample(3, "reply.requested", request_id="reply")
        post(client, {**late, "is_replay": True})
        with client.websocket_connect("/ws/v1/stream?after_cursor=1", headers=VIEWER) as ws:
            history = ws.receive_json()
            assert history["type"] == "replay_events" and history["should_alert"] is False
            assert [entry["cursor_seq"] for entry in history["events"]] == [2, 3]
            assert all(entry["is_replay"] and not entry["should_alert"] for entry in history["events"])
            snapshot = ws.receive_json()["snapshot"]
            assert snapshot["cursor_seq"] == 3 and len(snapshot["pending_items"]) == 2
            assert merge_remote_snapshot(old, snapshot, received_at=snapshot["generated_at"])["snapshot_version"] > old["snapshot_version"]
            duplicate = post(client, wait)[0]
            assert duplicate["duplicate"] and duplicate["cursor_seq"] == 2 and not duplicate["should_alert"]
            assert not post(client, sample(4, "approval.resolved", request_id="approve"))[0]["should_alert"]
            update = ws.receive_json()
            assert update["type"] == "snapshot_update"
            if update["cursor_seq"] == 3:  # Replay can coalesce before the resolution arrives.
                update = ws.receive_json()
            assert update["cursor_seq"] == 4
            history = client.get("/api/v1/events?after_cursor=3", headers=VIEWER).json()
            assert history["cursor_seq"] == 4 and [e["cursor_seq"] for e in history["events"]] == [4]


@pytest.mark.parametrize("fault", ["version_write", "projection"])
def test_committed_batch_recovers_before_independent_request(tmp_path, monkeypatch, fault):
    path = tmp_path / "relay.sqlite"
    application = app(path)
    batch = {"events": [sample(1, "approval.requested"), sample(2, "reply.requested")]}
    with TestClient(application, raise_server_exceptions=False) as client, sqlite3.connect(path) as db:
        relay = application.state.relay
        with client.websocket_connect("/ws/v1/stream", headers=VIEWER) as ws:
            initial = ws.receive_json()["snapshot"]
            if fault == "version_write":
                db.execute("""CREATE TRIGGER fail_version BEFORE UPDATE ON meta
                              BEGIN SELECT RAISE(ABORT, 'test version failure'); END""")
            else:
                original_apply = relay.reducer.apply_event

                def fail_second(event, **kwargs):
                    if event == batch["events"][1]:
                        raise RuntimeError("test projection failure")
                    return original_apply(event, **kwargs)

                monkeypatch.setattr(relay.reducer, "apply_event", fail_second)
            failed = client.post("/api/v1/events", headers=COLLECTOR, json=batch)
            assert failed.status_code == 500
            assert db.execute("SELECT max(cursor_seq) FROM events").fetchone() == (2,)
            assert db.execute("SELECT value FROM meta WHERE key = 'snapshot_version'").fetchone() == (initial["snapshot_version"],)
            assert ws.receive()["code"] == 1013  # Neither staged alert was published.
        if fault == "version_write":
            db.execute("DROP TRIGGER fail_version")

        # No read that could repair projection, and no batch retry, before this POST.
        independent = sample(3, "approval.requested", request_id="new")
        assert post(client, independent)[0]["cursor_seq"] == 3
        staged_count = 2 if fault == "version_write" else 1
        published, = db.execute("SELECT value FROM meta WHERE key = 'snapshot_version'").fetchone()
        assert published > initial["snapshot_version"] + staged_count
        history = client.get("/api/v1/events", headers=VIEWER).json()
        snapshot = client.get("/api/v1/snapshot", headers=VIEWER).json()
        durable, = db.execute("SELECT max(cursor_seq) FROM events").fetchone()
        assert durable == history["cursor_seq"] == snapshot["cursor_seq"] == 3
        assert [e["event"] for e in history["events"]] == [*batch["events"], independent]
        assert all(not e["should_alert"] for e in history["events"])
        assert len(snapshot["pending_items"]) == 3
        assert snapshot["snapshot_version"] > initial["snapshot_version"]
        assert all(r["duplicate"] and not r["should_alert"] for r in post(client, batch))


@pytest.fixture
def double_fault(tmp_path, monkeypatch):
    # Ensure only the selected first public request can perform the next recovery.
    async def idle_watcher(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(Relay, "_watch_link", idle_watcher)
    path = tmp_path / "relay.sqlite"
    application = app(path)
    waits = fixture("bound_waits")[:2]
    with TestClient(application) as client, sqlite3.connect(path) as db:
        relay = application.state.relay
        original_apply = relay.reducer.apply_event
        original_arrivals = relay.store.arrivals
        def fail_second(event, **kwargs):
            if event == waits[1]:
                raise RuntimeError("second projection failed")
            return original_apply(event, **kwargs)

        def failed_read(*args):
            raise sqlite3.OperationalError("temporary read failure")

        monkeypatch.setattr(relay.reducer, "apply_event", fail_second)
        monkeypatch.setattr(relay.store, "arrivals", failed_read)
        response = client.post("/api/v1/events", headers=COLLECTOR, json={"events": waits})
        assert response.status_code == 503
        durable = db.execute("SELECT event_json FROM events ORDER BY cursor_seq").fetchall()
        assert [json.loads(row[0]) for row in durable] == waits

        def restore_reads():
            monkeypatch.setattr(relay.store, "arrivals", original_arrivals)

        yield client, db, restore_reads


@pytest.mark.parametrize("first", ["/api/v1/snapshot", "/healthz"])
def test_first_read_recovers_after_projection_and_sqlite_failure(double_fault, first):
    client, db, restore_reads = double_fault
    restore_reads()
    response = client.get(first, headers=VIEWER)
    assert response.status_code == 200
    view = response.json()
    assert view["cursor_seq"] == db.execute("SELECT max(cursor_seq) FROM events").fetchone()[0] == 2
    assert view["snapshot_version"] == db.execute("SELECT value FROM meta WHERE key = 'snapshot_version'").fetchone()[0]
    if first == "/healthz":
        assert view["status"] == "ok"
        # Inspect the snapshot used for this health response before any further request.
        view = client.app.state.relay._snapshot
    ids = [json.loads(row[0])["payload"]["request_id"] for row in db.execute("SELECT event_json FROM events")]
    assert len(view["pending_items"]) == view["summary"]["pending_attention_count"] == 2
    assert {item["request_id"] for item in view["pending_items"]} == set(ids)


def test_unavailable_recovery_blocks_reads_writes_and_subscription(double_fault):
    client, db, restore_reads = double_fault
    anon_503 = client.get("/healthz")
    assert anon_503.status_code == 503 and anon_503.json() == {"status": "unavailable"}
    assert "no-store" in anon_503.headers.get("cache-control", "")
    assert "authorization" in anon_503.headers.get("vary", "").lower()
    for route in ("/api/v1/snapshot", "/healthz", "/api/v1/events"):
        response = client.get(route, headers=VIEWER)
        assert response.status_code == 503
        assert response.json() == {"status": "unavailable"}
    with client.websocket_connect("/ws/v1/stream?after_cursor=0", headers=VIEWER) as ws:
        assert ws.receive()["code"] == 1013
    event = sample(3, "run.completed")
    assert client.post("/api/v1/events", headers=COLLECTOR, json=event).status_code == 503
    assert db.execute("SELECT max(cursor_seq) FROM events").fetchone() == (2,)
    restore_reads()
    anon_200 = client.get("/healthz")
    assert anon_200.status_code == 200 and anon_200.json() == {"status": "ok", "read_only": True}
    assert post(client, event)[0]["cursor_seq"] == 3


@pytest.mark.parametrize(("path", "headers"), [
    ("/ws/v1/stream?token=viewer-test", {}), ("/ws/v1/stream", COLLECTOR),
    ("/ws/v1/stream?token=collector-test", VIEWER),
])
def test_websocket_requires_only_viewer_header(path, headers):
    with TestClient(app()) as client, pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(path, headers=headers):
            pytest.fail("invalid stream credential accepted")
    assert exc.value.code == 1008


@pytest.mark.parametrize("url", [
    "http://remote.example", "http://127.0.0.2", "http://localhost.example",
    "https://user:pass@remote.example", "http://localhost@remote.example",
    "https://remote.example/?q=1", "https://remote.example/#fragment", "ws://localhost",
])
def test_write_clients_reject_unsafe_url_before_network(url, monkeypatch):
    def unexpected_client(*args, **kwargs):
        pytest.fail("HTTP client created for rejected URL")

    monkeypatch.setattr(cli.httpx, "Client", unexpected_client)
    monkeypatch.setattr(android_test_harness.httpx, "AsyncClient", unexpected_client)
    monkeypatch.setenv("AGENT_MONITOR_COLLECTOR_TOKEN", "test-collector")
    monkeypatch.setattr(sys, "argv", ["relay", "replay", "--url", url])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    with pytest.raises(ValueError):
        asyncio.run(android_test_harness.phone_demo(url, 0, "test-collector"))


@pytest.mark.parametrize("url", ["http://127.0.0.1", "http://localhost", "http://[::1]", "https://remote.example"])
def test_write_endpoint_accepts_https_and_explicit_loopback(url):
    assert str(cli.credential_endpoint(url)) == url


@pytest.mark.parametrize("client_kind", ["sync", "async"])
def test_loopback_write_transport_bypasses_environment_proxy(monkeypatch, client_kind):
    for name in ("http_proxy", "all_proxy", "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://proxy.example:8080")
    base = "http://127.0.0.1:8765"
    target = httpx.URL(base + "/api/v1/events")

    def check_route(client, direct_pool):
        # Inspect the pool selected for this URL, including HTTPX proxy mounts.
        assert type(client._transport_for_url(target)._pool) is direct_pool
        assert client.follow_redirects is False

    if client_kind == "sync":
        with cli.build_write_client(base, "test-collector") as client:
            check_route(client, httpcore.ConnectionPool)
    else:
        async def check_async():
            async with android_test_harness.build_async_write_client(base) as client:
                check_route(client, httpcore.AsyncConnectionPool)

        asyncio.run(check_async())


@pytest.mark.parametrize("kind,close", [("approval.requested", "approval.resolved"),
                                        ("reply.requested", "reply.received")])
@pytest.mark.parametrize("open_ids,closed", [(("A",), True), (("B",), False), (("A", "B"), True)])
def test_batch_publishes_only_surviving_waits(kind, close, open_ids, closed):
    events = [sample(i, kind, request_id=key) for i, key in enumerate(open_ids, 1)]
    if closed:
        events.append(sample(3, close, request_id="A"))
    expected = [key for key in open_ids if key != "A" or not closed]
    with TestClient(app(window=0.01)) as client, client.websocket_connect("/ws/v1/stream", headers=VIEWER) as ws:
        initial = ws.receive_json()
        post(client, {"events": events})
        alerts = []
        while True:
            frame = ws.receive_json()
            assert frame["authority_id"] == frame["snapshot"]["authority_id"] == initial["authority_id"]
            if frame["type"] == "critical_update":
                alerts.append(frame["alert_event"]["payload"]["request_id"])
            if frame["cursor_seq"] == len(events):
                break
        assert alerts == expected
        assert [i["request_id"] for i in frame["snapshot"]["pending_items"]] == expected
        assert frame["snapshot"]["summary"]["pending_attention_count"] == len(expected)
        assert [r["event"] for r in client.get("/api/v1/events", headers=VIEWER).json()["events"]] == events


def test_sql_history_pages_tail_and_ws_handoff():
    with TestClient(app()) as client:
        url = "/api/v1/events"
        def page(**params):
            return client.get(url, params=params, headers=VIEWER).raise_for_status().json()
        assert page(tail=True)["page_last_cursor"] == 0
        post(client, {"events": [sample(i, "tool.started") for i in range(1, 251)]})
        def verify(start, end, more, **params):
            data = page(**params)
            assert data["cursor_valid"] and not data["reset_required"] and data["cursor_seq"] == 250
            assert data["page_last_cursor"] == end and data["has_more"] is more
            assert [e["cursor_seq"] for e in data["events"]] == list(range(start, end + 1))
        verify(1, 100, True)
        verify(101, 250, False, after_cursor=100, limit=200)
        verify(251, 250, False, after_cursor=250)
        verify(248, 250, False, tail=True, limit=3)
        for params in (dict(limit=0), dict(limit=201), dict(limit="2.0"), dict(limit="x"),
                       dict(tail="maybe"), dict(tail=True, after_cursor=1)):
            assert client.get(url, params=params, headers=VIEWER).status_code == 422
        auth = page()["authority_id"]
        with client.websocket_connect(f"/ws/v1/stream?after_cursor=0&authority_id={auth}", headers=VIEWER) as ws:
            for start, end in [(1, 100), (101, 200), (201, 250)]:
                frame = ws.receive_json()
                assert frame["type"] == "replay_events" and not frame["should_alert"]
                assert frame["authority_id"] == auth
                assert [r["cursor_seq"] for r in frame["events"]] == list(range(start, end + 1))
                if start == 1:
                    post(client, sample(251, "reply.requested"))
            assert ws.receive_json()["snapshot"]["cursor_seq"] == 250
            assert ws.receive_json()["cursor_seq"] == 251


def test_restore_old_database_and_replace_authority(tmp_path):
    import shutil

    path = tmp_path / "relay.db"
    backup = tmp_path / "backup.db"
    with TestClient(app(path)) as client:
        post(client, sample(1, "run.started"))
        old = client.get("/api/v1/snapshot", headers=VIEWER).json()
    shutil.copyfile(path, backup)
    with TestClient(app(path)) as client:
        post(client, sample(2, "approval.requested"))
        current = client.get("/api/v1/snapshot", headers=VIEWER).json()
        assert current["authority_id"] == old["authority_id"]
        assert current["snapshot_version"] > old["snapshot_version"]

    for reason in ("cursor_ahead", "authority_mismatch"):
        if reason == "cursor_ahead":
            shutil.copyfile(backup, path)
        else:
            path.unlink()
        with TestClient(app(path)) as client:
            health = client.get("/healthz", headers=VIEWER).json()
            auth, end = health["authority_id"], health["cursor_seq"]
            assert (auth == old["authority_id"]) == (reason == "cursor_ahead")
            cursor = current["cursor_seq"] if reason == "cursor_ahead" else 0
            query = f"after_cursor={cursor}&authority_id={current['authority_id']}"
            data = client.get("/api/v1/events?" + query, headers=VIEWER).json()
            assert data == dict(authority_id=auth, cursor_seq=end, page_last_cursor=None, events=[],
                                has_more=False, cursor_valid=False, reset_required=True)
            with client.websocket_connect("/ws/v1/stream?" + query, headers=VIEWER) as ws:
                reset, snapshot = ws.receive_json(), ws.receive_json()
                assert reset == dict(type="cursor_reset_required", authority_id=auth, cursor_seq=end,
                                     reason=reason, snapshot=snapshot["snapshot"])
                assert snapshot["type"] == "snapshot" and snapshot["authority_id"] == auth
                post(client, sample(3, "reply.requested"))
                assert ws.receive_json()["type"] == "critical_update"


def test_event_post_rejects_seq_above_int64_max():
    with TestClient(app()) as client:
        event = sample(2**63 - 1, "run.started")
        overflow = {**event, "seq": 2**63}
        assert client.post("/api/v1/events", headers=COLLECTOR, json=overflow).status_code == 422
        assert client.get("/healthz", headers=VIEWER).json()["cursor_seq"] == 0
        assert post(client, event)[0]["cursor_seq"] == 1


@pytest.mark.parametrize("flag", [0, 1, None, "true", [], {}])
def test_drain_hint_only_accepts_boolean_on_batch(flag):
    wait = sample(1, "approval.requested")
    with TestClient(app()) as client:
        for value in ({"events": [wait], "drain_more": flag}, {**wait, "drain_more": True},
                      {"events": [{**wait, "drain_more": False}]}):
            assert client.post("/api/v1/events", headers=COLLECTOR, json=value).status_code == 422
        assert client.get("/healthz", headers=VIEWER).json()["cursor_seq"] == 0


@pytest.mark.parametrize("close,overrides,survives", [
    ("approval.resolved", {}, False), ("reply.received", {}, True),
    ("activity.confirmed", {"wait_state": "approval_requested"}, False),
    ("activity.confirmed", {"wait_state": "awaiting_reply"}, True),
    ("activity.confirmed", {}, False), ("run.cancelled", {}, False),
    ("turn.ended", {"request_id": None}, True), ("turn.ended", {}, False),
    ("approval.resolved", {"turn_id": "other"}, True),
    ("approval.resolved", {"run_id": "other"}, True),
    ("approval.resolved", {"session_id": "other"}, True),
    ("approval.resolved", {"project_id": "other"}, True),
])
def test_deferred_wait_exact_binding_and_terminal_bypass(close, overrides, survives):
    wait = sample(1, "approval.requested", request_id="A")
    edge = sample(2, close, **{"request_id": "A", **overrides})
    marker = sample(3, "run.completed", run_id="marker")
    with TestClient(app(window=30)) as client, client.websocket_connect("/ws/v1/stream", headers=VIEWER) as ws:
        assert ws.receive_json()["type"] == "snapshot"
        post(client, {"events": [wait], "drain_more": True})
        result, = post(client, {"events": [edge], "drain_more": True})
        if result["should_alert"]:
            assert ws.receive_json()["alert_event"] == edge
        post(client, {"events": [wait], "drain_more": False})  # Duplicate final batch.
        post(client, marker)
        if survives:
            frame = ws.receive_json()
            assert frame["alert_event"] == wait and frame["cursor_seq"] == 2
        assert ws.receive_json()["alert_event"] == marker


def frames_through(ws, cursor):
    while True:
        frame = ws.receive_json()
        yield frame
        if frame["cursor_seq"] == cursor:
            return


def test_business_batches_renew_drain_idle_timeout():
    with TestClient(app(window=0.01, drain_timeout=0.45)) as client, client.websocket_connect(
        "/ws/v1/stream", headers=VIEWER
    ) as ws:
        assert ws.receive_json()["type"] == "snapshot"
        post(client, {"events": [sample(1, "approval.requested", request_id="A")], "drain_more": True})
        for seq in range(2, 6):
            sleep(0.15)
            post(client, {"events": [sample(seq, "tool.started", run_id="other")], "drain_more": True})
        post(client, {"events": [sample(6, "approval.resolved", request_id="A")], "drain_more": False})
        frames = list(frames_through(ws, 6))
        assert all(frame["type"] == "snapshot_update" for frame in frames)
        assert frames[-1]["snapshot"]["summary"]["pending_attention_count"] == 0


def post_heartbeat(client, seq, route, drain_more=False):
    beat = heartbeat(seq)
    if route == "/api/v1/heartbeat":
        assert client.post(route, headers=COLLECTOR, json=beat).status_code == 200
    else:
        event = dict(beat, protocol_version=1, event_type="collector.heartbeat", payload={"status": "alive"})
        post(client, {"events": [event], "drain_more": drain_more})


@pytest.mark.parametrize("route", ["/api/v1/heartbeat", "/api/v1/events"])
def test_heartbeat_does_not_flush_business_drain(route):
    with TestClient(app(window=0.01)) as client, client.websocket_connect("/ws/v1/stream", headers=VIEWER) as ws:
        assert ws.receive_json()["type"] == "snapshot"
        post(client, {"events": [sample(1, "approval.requested", request_id="A")], "drain_more": True})
        post_heartbeat(client, 1, route)
        before = list(frames_through(ws, 2))
        assert all(frame["type"] == "snapshot_update" for frame in before)
        assert before[-1]["snapshot"]["summary"]["pending_attention_count"] == 1
        post(client, {"events": [sample(2, "approval.resolved", request_id="A")], "drain_more": False})
        after = list(frames_through(ws, 3))
        assert all(frame["type"] == "snapshot_update" for frame in after)
        assert after[-1]["snapshot"]["summary"]["pending_attention_count"] == 0


def test_periodic_heartbeats_do_not_renew_drain_idle_timeout():
    with TestClient(app(window=0.01, drain_timeout=0.25)) as client, client.websocket_connect(
        "/ws/v1/stream", headers=VIEWER
    ) as ws:
        assert ws.receive_json()["type"] == "snapshot"
        wait = sample(1, "approval.requested", request_id="A")
        post(client, {"events": [wait], "drain_more": True})
        for seq in range(1, 7):
            sleep(0.075)
            route = "/api/v1/heartbeat" if seq % 2 else "/api/v1/events"
            post_heartbeat(client, seq, route, drain_more=True)
        frames = list(frames_through(ws, 7))
        alert, = [frame for frame in frames if frame["type"] == "critical_update"]
        assert alert["alert_event"] == wait
        elapsed = _parse_utc(alert["server_broadcast_at"]) - _parse_utc(alert["server_received_at"])
        # Allow Windows 15.6ms clock tick and CI scheduling jitter while proving heartbeats did not renew the 0.25s deadline.
        assert 0.22 <= elapsed.total_seconds() < 0.58
        assert frames[-1]["snapshot"]["summary"]["pending_attention_count"] == 1


def test_healthy_websocket_receives_129_deferred_waits_in_order():
    waits = [sample(i, "approval.requested", request_id=f"request-{i}") for i in range(1, 130)]
    with TestClient(app(window=30)) as client, client.websocket_connect("/ws/v1/stream", headers=VIEWER) as ws:
        assert ws.receive_json()["type"] == "snapshot"
        post(client, {"events": waits[:64], "drain_more": True})
        post(client, {"events": waits[64:128], "drain_more": True})
        post(client, {"events": waits[128:], "drain_more": False})
        # A later publication delimits the burst, including any missing or duplicate alerts.
        marker = sample(130, "run.completed", run_id="marker")
        post(client, marker)
        frames = list(frames_through(ws, 130))
        assert all(frame["type"] == "critical_update" for frame in frames)
        assert [frame["alert_event"] for frame in frames] == [*waits, marker]
        versions = [frame["snapshot"]["snapshot_version"] for frame in frames]
        assert versions == sorted(set(versions))
        snapshot = client.get("/api/v1/snapshot", headers=VIEWER).json()
        assert len(snapshot["pending_items"]) == snapshot["summary"]["pending_attention_count"] == 129


def test_slow_subscriber_does_not_block_ingest_or_fast_subscriber():
    import asyncio
    from time import monotonic
    from relay.store import EventStore
    from relay.stream import Relay, wire_time

    async def run():
        store = EventStore(":memory:")
        relay = Relay(store, normal_seconds=30.0, stale_seconds=90)
        try:
            _, fast_q = await relay.subscribe(None)
            _, slow_q = await relay.subscribe(None)
            fast_received = []
            slow_received = []
            slow_stop = asyncio.Event()

            async def consume_fast():
                while len(fast_received) < 161:
                    frame = await asyncio.wait_for(fast_q.get(), timeout=1.0)
                    assert frame is not None
                    fast_received.append(frame)

            async def consume_slow():
                while not slow_stop.is_set():
                    try:
                        frame = await asyncio.wait_for(slow_q.get(), timeout=0.05)
                    except TimeoutError:
                        continue
                    assert frame is not None
                    slow_received.append(frame)
                    await asyncio.sleep(0.18)

            fast_task = asyncio.create_task(consume_fast())
            slow_task = asyncio.create_task(consume_slow())
            try:
                waits = [sample(i, "approval.requested", request_id=f"req-{i}") for i in range(1, 161)]
                await relay.ingest(waits[:64], wire_time(), drain_more=True)
                await relay.ingest(waits[64:128], wire_time(), drain_more=True)
                await relay.ingest(waits[128:], wire_time(), drain_more=False)
                marker = sample(161, "run.completed", run_id="marker")
                t0 = monotonic()
                await relay.ingest([marker], wire_time(), drain_more=False)
                await asyncio.wait_for(fast_task, timeout=1.0)
                elapsed = monotonic() - t0
                assert elapsed < 0.5
                assert store.cursor == 161
                assert len(fast_received) == 161
                assert [f["alert_event"] for f in fast_received] == [*waits, marker]
                assert slow_q in relay.subscribers
                assert len(slow_received) >= 1
            finally:
                slow_stop.set()
                fast_task.cancel()
                await asyncio.gather(fast_task, slow_task, return_exceptions=True)
        finally:
            await relay.close()
            store.close()

    asyncio.run(run())


def test_stalled_subscriber_overflow_disconnects_only_stalled_client():
    import asyncio
    from relay.store import EventStore
    from relay.stream import Relay, wire_time

    async def run():
        store = EventStore(":memory:")
        relay = Relay(store, normal_seconds=30.0, stale_seconds=90, subscriber_queue_size=4)
        try:
            _, fast_q = await relay.subscribe(None)
            _, dead_q = await relay.subscribe(None)
            fast_received = []
            for i in range(1, 7):
                await relay.ingest([sample(i, "run.completed", run_id=f"r-{i}")], wire_time())
                fast_received.append(fast_q.get_nowait())
            assert len(fast_received) == 6
            assert fast_q in relay.subscribers
            assert dead_q not in relay.subscribers
            assert dead_q.get_nowait() is None
        finally:
            await relay.close()
            store.close()

    asyncio.run(run())


def test_version_fault_discards_deferred_waits(tmp_path):
    path = tmp_path / "relay.sqlite"
    with TestClient(app(path, window=60), raise_server_exceptions=False) as client, sqlite3.connect(path) as db:
        wait = sample(1, "approval.requested")
        with client.websocket_connect("/ws/v1/stream", headers=VIEWER) as ws:
            ws.receive_json()
            post(client, {"events": [wait], "drain_more": True})
            db.execute("""CREATE TRIGGER fail_version BEFORE UPDATE ON meta
                          BEGIN SELECT RAISE(ABORT, 'test failure'); END""")
            assert client.post("/api/v1/events", headers=COLLECTOR, json=wait).status_code == 500
            assert ws.receive()["code"] == 1013
            db.execute("DROP TRIGGER fail_version")
        with client.websocket_connect("/ws/v1/stream", headers=VIEWER) as ws:
            assert len(ws.receive_json()["snapshot"]["pending_items"]) == 1
            post(client, wait)
            marker = sample(2, "run.completed", run_id="marker")
            post(client, marker)
            assert ws.receive_json()["alert_event"] == marker


def test_old_relay_quarantines_overflow_and_rebuilds_contiguous_history(tmp_path):
    path = tmp_path / "relay.sqlite"
    with TestClient(app(path)) as client:
        old = client.get("/healthz", headers=VIEWER).json()["authority_id"]
    bad = sample(2**63, "approval.requested")
    good = sample(2, "reply.requested", request_id="valid")
    received = "2026-12-04T01:02:03Z"
    raw = json.dumps(bad, indent=2)
    with sqlite3.connect(path) as db:
        db.executemany("INSERT INTO events VALUES(?,?,?,?)", [
            (1, bad["event_id"], raw, received), (2, good["event_id"], json.dumps(good), received)])
    with TestClient(app(path)) as client:
        health = client.get("/healthz", headers=VIEWER).json()
        assert health["quarantined_count"] == health["cursor_seq"] == 1 and health["authority_id"] != old
        assert client.get("/api/v1/events", params={"authority_id": old}, headers=VIEWER).json()["reset_required"]
        item, = client.get("/api/v1/snapshot", headers=VIEWER).json()["pending_items"]
        assert item["request_id"] == "valid"
        row, = client.get("/api/v1/events", headers=VIEWER).json()["events"]
        assert (row["cursor_seq"], row["event"], row["received_at"]) == (1, good, received)
        assert post(client, good)[0]["duplicate"]
        assert post(client, sample(3, "run.completed"))[0]["cursor_seq"] == 2
        assert client.post("/api/v1/events", headers=COLLECTOR, json=bad).status_code == 422
    with TestClient(app(path)) as client, sqlite3.connect(path) as db:
        view = client.get("/healthz", headers=VIEWER).json()
        assert (view["authority_id"], view["quarantined_count"], view["cursor_seq"]) == (health["authority_id"], 1, 2)
        assert db.execute("SELECT * FROM quarantined_events").fetchall() == [
            (old, 1, bad["event_id"], raw, received, "Invalid V1 MonitorEvent")]


def test_event_store_exclusive_flock_rejects_second_instance(tmp_path):
    import subprocess
    from relay.store import EventStore

    db_path = tmp_path / "mode=memory-relay.sqlite"
    symlink_alias = tmp_path / "alias-relay.sqlite"
    first = EventStore(db_path)
    symlink_alias.symlink_to(db_path)
    try:
        with pytest.raises(RuntimeError, match="already locked"):
            EventStore(db_path)
        with pytest.raises(RuntimeError, match="already locked"):
            EventStore(symlink_alias)
        # Verify true cross-process enforcement against both direct path and symlink alias.
        for target in (db_path, symlink_alias):
            proc = subprocess.run(
                [sys.executable, "-c",
                 "import sys; from relay.store import EventStore; EventStore(sys.argv[1])",
                 str(target)],
                cwd=ROOT, capture_output=True, text=True,
            )
            assert proc.returncode != 0 and "already locked" in proc.stderr
    finally:
        first.close()
    reopened = EventStore(db_path)
    try:
        assert reopened.authority_id.startswith("auth-")
    finally:
        reopened.close()


def test_event_store_init_failure_closes_db_and_releases_lock(tmp_path, monkeypatch):
    import relay.store as store_mod

    db_path = tmp_path / "init-fail.sqlite"
    closed = {"called": False}

    class _BoomConn:
        def executescript(self, _sql):
            raise RuntimeError("schema boom")

        def close(self):
            closed["called"] = True
            raise RuntimeError("close boom")

    monkeypatch.setattr(store_mod.sqlite3, "connect", lambda *a, **kw: _BoomConn())
    with pytest.raises(RuntimeError, match="close boom"):
        store_mod.EventStore(db_path)
    assert closed["called"] is True

    monkeypatch.undo()
    reopened = store_mod.EventStore(db_path)
    try:
        assert reopened.authority_id.startswith("auth-")
    finally:
        reopened.close()


def test_relay_cli_secret_file_resolution_and_dual_config_rejection(tmp_path):
    from relay.cli import parse_viewer_tokens, resolve_secret

    collector_file = tmp_path / "collector.secret"
    collector_file.write_text("amc_secret_value_01\n", encoding="utf-8")
    viewer_file = tmp_path / "viewers.secret"
    viewer_file.write_text("amv_first_token_01,\namv_second_token_02\n", encoding="utf-8")

    env = {
        "AGENT_MONITOR_COLLECTOR_TOKEN_FILE": str(collector_file),
        "AGENT_MONITOR_VIEWER_TOKENS_FILE": str(viewer_file),
    }
    assert resolve_secret("AGENT_MONITOR_COLLECTOR_TOKEN", "AGENT_MONITOR_COLLECTOR_TOKEN_FILE", environ=env) == "amc_secret_value_01"
    viewers_raw = resolve_secret("AGENT_MONITOR_VIEWER_TOKENS", "AGENT_MONITOR_VIEWER_TOKENS_FILE", environ=env)
    assert parse_viewer_tokens(viewers_raw) == ["amv_first_token_01", "amv_second_token_02"]

    ambiguous = {
        "AGENT_MONITOR_COLLECTOR_TOKEN": "amc_env",
        "AGENT_MONITOR_COLLECTOR_TOKEN_FILE": str(collector_file),
    }
    with pytest.raises(ValueError, match="not both"):
        resolve_secret("AGENT_MONITOR_COLLECTOR_TOKEN", "AGENT_MONITOR_COLLECTOR_TOKEN_FILE", environ=ambiguous)


def test_future_heartbeat_uses_durable_receipt_for_live_and_restored_health(tmp_path):
    path = tmp_path / "skew.sqlite"
    future = heartbeat(1, age=-1800)
    for first_start in (True, False):
        application = app(path, stale=90)
        with TestClient(application) as client:
            if first_start:
                assert client.post("/api/v1/heartbeat", headers=COLLECTOR, json=future).status_code == 200
            arrival, = client.get("/api/v1/events", headers=VIEWER).json()["events"]
            assert arrival["event"]["observed_at"] == future["observed_at"]
            assert client.get("/healthz", headers=VIEWER).json()["mac_last_seen_at"] == arrival["received_at"]
            reducer = application.state.relay.reducer
            received = _parse_utc(arrival["received_at"])
            assert reducer.build_snapshot(received + timedelta(seconds=90))["link_health"] == "online"
            assert reducer.build_snapshot(received + timedelta(seconds=91))["link_health"] == "collector_stale"


@pytest.mark.parametrize("path", ["/api/v1/events", "/api/v1/heartbeat"])
def test_relay_stream_limit_rejects_chunked_body_before_reading_tail(path, monkeypatch):
    import importlib

    monkeypatch.setattr(importlib.import_module("relay.app"), "MAX_BODY_BYTES", 40)

    async def send():
        async def chunks():
            yield b" " * 25
            yield b" " * 16
            pytest.fail("oversized request continued reading")

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app()), base_url="http://test") as client:
            response = await client.post(path, headers=COLLECTOR, content=chunks())
        assert response.status_code == 413
        assert response.request.headers["transfer-encoding"] == "chunked"
        assert "content-length" not in response.request.headers

    asyncio.run(send())
