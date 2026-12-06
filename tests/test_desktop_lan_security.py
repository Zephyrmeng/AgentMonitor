"""Desktop LAN and profile routing integration, with real loopback TLS and WSS."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import hashlib
import json
import os
import socket
import sqlite3
import ssl
from threading import Event
from time import monotonic, time
from uuid import uuid4

import pytest
pytest.importorskip("cryptography")
pytest.importorskip("zeroconf")

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedError, InvalidStatus

from collector.outbox import Outbox, profile_outbox_path
from collector.pairing import (
    MAX_QR_BYTES, build_lan_pairing_uri, build_pairing_uri, encode_qr_matrix,
    parse_pairing_uri, parse_pairing_uri_any,
)
from desktop_runtime.identity import load_or_create_identity, reset_identity
from desktop_runtime.lan_server import LanServer, bind_listener, create_lan_app
from desktop_runtime.mdns import LanAdvertiser, SERVICE_TYPE
from desktop_runtime.pairing_store import PairingForbidden, PairingRateLimited, PairingStore
from desktop_runtime.pairing_uri import base64url
from desktop_runtime.profiles import Profile, ProfileController, RuntimeState, core_lease_path, read_runtime_state
from platform_adapters.locks import ProcessLock
from platform_adapters.secrets import SecretStore
from test_pairing import _decode_qr_matrix_ecc_l


@pytest.fixture
def secrets(tmp_path):
    return SecretStore(tmp_path, use_keychain=False)


def _authenticate(viewer_token):
    return {"Authorization": f"Bearer {viewer_token}"}


def test_identity_persist_tamper_and_reset(tmp_path, secrets):
    identity = load_or_create_identity(tmp_path, secret_store=secrets)
    reopened = load_or_create_identity(tmp_path, secret_store=secrets)
    assert (identity.device_id, identity.fp, identity.cert_der) == (reopened.device_id, reopened.fp, reopened.cert_der)
    path = tmp_path / "identity.json"
    original = json.loads(path.read_text(encoding="utf-8"))
    assert "PRIVATE KEY" not in path.read_text(encoding="utf-8")
    path.write_text(json.dumps({**original, "fp": "sha256:" + "A" * 43}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="verification failed"):
        load_or_create_identity(tmp_path, secret_store=secrets)
    path.write_text(json.dumps({**original, "device_id": str(uuid4())}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="verification failed"):
        load_or_create_identity(tmp_path, secret_store=secrets)

    path.write_text(json.dumps(original), encoding="utf-8")
    pairings = PairingStore(tmp_path / "pairings.sqlite", device_id=identity.device_id)
    offer = pairings.create_offer()
    credential = pairings.redeem_offer(offer.secret, "Old phone", "127.0.0.1", device_id=identity.device_id)
    old_offer = pairings.create_offer()
    rotated = reset_identity(tmp_path, pairings, secret_store=secrets)
    assert rotated.device_id == identity.device_id
    assert rotated.fp != identity.fp and secrets.load(original["key_ref"]) is None
    assert pairings.authenticate_viewer(credential.viewer_token) is None
    with pytest.raises(PairingForbidden):
        pairings.redeem_offer(old_offer.secret, "Replay", "127.0.0.1", device_id=identity.device_id)


def test_lan_pairing_uri_qr_roundtrip_and_credential_rejection():
    now = int(time())
    device, fp, secret = str(uuid4()), "sha256:" + "A" * 43, "B" * 42 + "A"
    uri = build_lan_pairing_uri(device, "办公电脑📱" * 8, "192.168.100.200", 8765, fp, secret, now + 300, now=now)
    matrix = encode_qr_matrix(uri)
    assert len(matrix) >= 17 + 4 * 11
    assert _decode_qr_matrix_ecc_l(matrix).decode() == uri
    assert parse_pairing_uri_any(uri, now=now) == {
        "version": 2, "mode": "lan", "device_id": device, "name": "办公电脑📱" * 8,
        "host": "192.168.100.200", "port": 8765, "fp": fp, "secret": secret, "exp": now + 300,
    }
    longest = "M" * MAX_QR_BYTES
    max_matrix = encode_qr_matrix(longest)
    assert len(max_matrix) == 77 and _decode_qr_matrix_ecc_l(max_matrix).decode() == longest
    with pytest.raises(ValueError):
        encode_qr_matrix(longest + "x")
    for prefix in ("AmC_", "AMc1-"):
        with pytest.raises(ValueError):
            parse_pairing_uri_any(uri.replace(secret, prefix + "A" * (43 - len(prefix))), now=now)
    for malformed in (uri + "#", uri + "&v=2", uri + "&token=unexpected",
                      uri.replace("192.168.100.200", "2001%3A%3A1%25eth0")):
        with pytest.raises(ValueError):
            parse_pairing_uri_any(malformed, now=now)
    with pytest.raises(ValueError, match="expired"):
        parse_pairing_uri_any(uri, now=now + 300)
    remote = build_pairing_uri("https://example.test", "test_viewer_12345")
    assert parse_pairing_uri_any(remote) == parse_pairing_uri(remote)


def test_offer_http_concurrency_and_persisted_hash(tmp_path):
    desktop_id = str(uuid4())
    pairings = PairingStore(tmp_path / "pairings.sqlite", device_id=desktop_id)
    app = create_lan_app(tmp_path / "relay.sqlite", pairings)
    offer = pairings.create_offer()
    with TestClient(app) as client:
        # Wrong device_id returns uniform 403 without consuming the offer.
        assert client.post("/api/v1/pair/redeem", json={"device_id": str(uuid4()), "secret": offer.secret}).status_code == 403
        with ThreadPoolExecutor(max_workers=2) as callers:
            def pair(idx):
                # Android clients send exact {"device_id", "secret"} (optional device_name supported).
                payload = {"device_id": desktop_id, "secret": offer.secret}
                if idx == 2:
                    payload["device_name"] = "Phone 2"
                return client.post("/api/v1/pair/redeem", json=payload)
            results = list(callers.map(pair, (1, 2)))
    assert sorted(item.status_code for item in results) == [201, 403]
    result = next(item.json() for item in results if item.status_code == 201)
    with sqlite3.connect(pairings.path) as database:
        stored, = database.execute("SELECT token_hash FROM paired_phones").fetchone()
        assert stored == hashlib.sha256(result["viewer_token"].encode()).digest()
        assert database.execute("SELECT count(*) FROM pairing_offers").fetchone() == (0,)
    assert pairings.authenticate_viewer(result["viewer_token"]) == result["phone_id"]


def test_expired_cancelled_and_http_body_limit_with_rate_limit(tmp_path):
    now = [2_000_000_000]
    desktop_id = str(uuid4())
    pairings = PairingStore(tmp_path / "pairings.sqlite", clock=lambda: now[0], device_id=desktop_id)
    with TestClient(create_lan_app(tmp_path / "relay.sqlite", pairings, device_id=desktop_id)) as client:
        route = "/api/v1/pair/redeem"
        expired = pairings.create_offer()
        now[0] = expired.exp
        assert client.post(route, json={"device_id": desktop_id, "secret": expired.secret}).status_code == 403
        cancelled = pairings.create_offer()
        pairings.cancel_offer()
        assert client.post(route, json={"device_id": desktop_id, "secret": cancelled.secret}).status_code == 403
        assert client.post(route, json={"secret": cancelled.secret, "device_name": "Phone"}).status_code == 400
        assert client.post(route, content=b"x" * 1025).status_code == 400
        assert client.post(route, content=b'{"device_id":"x","secret":"one","secret":"two"}').status_code == 400
        limited = client.post(route, json=[], headers={"X-Forwarded-For": "10.0.0.50"})
        assert limited.status_code == 429 and limited.headers["Retry-After"] == "60"
        now[0] += 60
        assert client.post(route, json=[]).status_code == 400


def test_global_pairing_rate_limit_and_active_offer_replacement(tmp_path):
    now = [2_000_000_000]
    desktop_id = str(uuid4())
    pairings = PairingStore(tmp_path / "pairings.sqlite", clock=lambda: now[0], device_id=desktop_id)
    replaced = pairings.create_offer()
    current = pairings.create_offer()
    with pytest.raises(PairingForbidden):
        pairings.redeem_offer(replaced.secret, "Wrong offer", "10.0.1.1", device_id=desktop_id)
    for peer in range(1, 30):
        pairings.check_rate_limit(f"192.168.1.{peer}")
    with pytest.raises(PairingRateLimited) as blocked:
        pairings.redeem_offer(current.secret, "Phone", "10.0.1.2", device_id=desktop_id)
    assert blocked.value.retry_after == 60
    now[0] += 60
    assert pairings.redeem_offer(current.secret, "Phone", "10.0.1.2", device_id=desktop_id).viewer_token.startswith("amv_")


def test_real_https_wss_spki_reader_routes_and_phone_revocation(tmp_path, secrets, monkeypatch):
    async def exercise():
        identity = load_or_create_identity(tmp_path, secret_store=secrets)
        pairs = PairingStore(tmp_path / "pairings.sqlite")
        relay_path = tmp_path / "relay.sqlite"
        server = LanServer(create_lan_app(relay_path, pairs, normal_coalesce_seconds=0),
                           identity, host="127.0.0.1", port=0, advertise=False)
        from starlette.websockets import WebSocket
        original_send = WebSocket.send_json
        replay_started = asyncio.Event()
        replay_cancelled = asyncio.Event()

        async def hold_replay(websocket, data, **options):
            if data["type"] == "replay_events":
                replay_started.set()
                try:
                    await asyncio.Future()
                finally:
                    replay_cancelled.set()
            await original_send(websocket, data, **options)

        monkeypatch.setattr(WebSocket, "send_json", hold_replay)
        await server.start()
        with pytest.raises(RuntimeError, match="already locked"):
            reset_identity(tmp_path, pairs, secret_store=secrets)
        pem = identity.certificate.public_bytes(serialization.Encoding.PEM).decode()
        context = ssl.create_default_context(cadata=pem)
        # LAN trust is scoped to this pinned leaf and its device UUID.
        context.check_hostname = False
        base = f"127.0.0.1:{server.port}"
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", server.port, ssl=context)
            der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
            cert = x509.load_der_x509_certificate(der)
            public = cert.public_key()
            assert isinstance(public.curve, ec.SECP256R1)
            spki = public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            assert identity.fp == "sha256:" + base64url(hashlib.sha256(spki).digest())
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            assert san.get_values_for_type(x509.UniformResourceIdentifier) == [f"urn:uuid:{identity.device_id}"]
            writer.close()
            await writer.wait_closed()
            async with httpx.AsyncClient(base_url=f"https://{base}", verify=context, trust_env=False) as client:
                async def pair(name):
                    offer = pairs.create_offer()
                    response = await client.post(
                        "/api/v1/pair/redeem",
                        json={"device_id": identity.device_id, "secret": offer.secret, "device_name": name},
                    )
                    assert response.status_code == 201
                    return response.json()
                a, b = await pair("A"), await pair("B")
                header_a, header_b = _authenticate(a["viewer_token"]), _authenticate(b["viewer_token"])
                health = await client.get("/healthz", headers=header_a)
                assert health.json() == {"status": "ok", "read_only": True}
                assert health.headers["Cache-Control"] == "no-store" and health.headers["Vary"] == "Authorization"
                assert (await client.post("/api/v1/events", headers=header_a)).status_code in (404, 405)
                assert (await client.post("/api/v1/commands")).status_code == 401
                commands = await client.post("/api/v1/commands", headers=header_a)
                assert commands.status_code == 403 and commands.json()["error"] == "READ_ONLY_V1"
                assert (await client.get("/docs")).status_code == 404

                stream = f"wss://{base}/ws/v1/stream"
                async with (
                    connect(stream, ssl=context, additional_headers=header_a, proxy=None) as phone_a,
                    connect(stream + "?after_cursor=0", ssl=context, additional_headers=header_a, proxy=None) as a_replay,
                    connect(stream, ssl=context, additional_headers=header_b, proxy=None) as phone_b,
                ):
                    assert json.loads(await phone_a.recv())["type"] == "snapshot"
                    await asyncio.wait_for(replay_started.wait(), 2)
                    assert json.loads(await phone_b.recv())["type"] == "snapshot"
                    assert await server.revoke_phone(a["phone_id"]) == 2
                    assert replay_cancelled.is_set()
                    for closed in (phone_a, a_replay):
                        with pytest.raises(ConnectionClosedError) as revoked:
                            await asyncio.wait_for(closed.recv(), 2)
                        assert revoked.value.rcvd.code == 1008
                    assert (await client.get("/api/v1/snapshot", headers=header_a)).status_code == 401
                    assert (await client.get("/api/v1/events", headers=header_a)).status_code == 401
                    with pytest.raises(InvalidStatus):
                        async with connect(stream, ssl=context, additional_headers=header_a, proxy=None):
                            pytest.fail("Revoked phone reconnected")
                    with Outbox(tmp_path / "queue.sqlite") as outbox:
                        observation = outbox.emit("collector.heartbeat", {"status": "alive"})
                    await server.ingest_local_events([observation])
                    assert json.loads(await asyncio.wait_for(phone_b.recv(), 2))["snapshot"]["cursor_seq"] == 1
                    assert (await client.get("/api/v1/events", headers=header_b)).json()["cursor_seq"] == 1
        finally:
            await server.stop()

    asyncio.run(exercise())


def test_dynamic_port_binding_and_mdns_lifecycle():
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        with pytest.raises(OSError):
            bind_listener("127.0.0.1", port)
    try:
        occupied = bind_listener("127.0.0.1", 8765)
    except OSError:
        pytest.skip("Default-port collision setup requires loopback TCP 8765 access")
    with occupied, bind_listener("127.0.0.1", 8765) as fallback:
        assert fallback.getsockname()[1] not in (0, 8765)
    operations = []

    class Discovery:
        def __init__(self, **kwargs):
            self.interfaces = kwargs["interfaces"]
        def register_service(self, info):
            operations.append(("register", self.interfaces, info))
        def unregister_service(self, info):
            operations.append(("withdraw", self.interfaces, info))
        def close(self):
            operations.append(("close", self.interfaces, None))

    device = str(uuid4())
    service = LanAdvertiser(device, "Test Box", "sha256:" + "A" * 43, zeroconf_factory=Discovery)
    with pytest.raises(ValueError):
        service.publish("192.168.2.10", 8765, tls_bound=False)
    service.publish("192.168.2.10", 8765, tls_bound=True)
    service.publish("192.168.2.11", 9010, tls_bound=True)
    service.stop()
    assert [item[0] for item in operations] == ["register", "withdraw", "close", "register", "withdraw", "close"]
    info = operations[3][2]
    assert info.type == SERVICE_TYPE and info.port == 9010
    assert info.properties == {b"v": b"1", b"did": device.encode(), b"name": b"Test Box", b"fp": b"A" * 12}


@pytest.mark.parametrize("within_drain", [False, True])
def test_profile_switch_bounded_drain_acknowledges_only_old_queue(tmp_path, secrets, within_drain):
    async def exercise():
        mapping = tmp_path / "映射 file.json"
        mapping.write_text("{}")
        secrets.store("old-write-credential", "collector-key-test")
        remote_entered, remote_release, remote_complete = Event(), Event(), Event()
        lan_entered, lan_release = asyncio.Event(), asyncio.Event()

        def transport(endpoint, bearer):
            assert endpoint == "https://relay.test/api/v1/events" and bearer == "collector-key-test"
            def post(payload):
                remote_entered.set()
                assert remote_release.wait(8)
                remote_complete.set()
                return 200
            return post

        async def ingest(events, *, drain_more):
            lan_entered.set()
            await lan_release.wait()

        core = ProfileController(tmp_path, mapping, local_ingest=ingest,
                                 secret_store=secrets, remote_transport=transport)
        remote = Profile(str(uuid4()), "remote", endpoint="https://relay.test", cred_ref="old-write-credential")
        lan = Profile(str(uuid4()), "lan", device_id=str(uuid4()))
        for profile in (remote, lan):
            core.profiles.save(profile)
        old_path = profile_outbox_path(core.state.profiles_root, remote.profile_id)
        new_path = profile_outbox_path(core.state.profiles_root, lan.profile_id)
        for path in (old_path, new_path):
            path.parent.mkdir(parents=True)
        with Outbox(old_path) as old_queue, Outbox(new_path) as new_queue:
            observation = old_queue.emit("collector.heartbeat", {"status": "alive"})
            new_queue.enqueue(observation)
        assert "collector-key-test" not in core.profiles.path.read_text(encoding="utf-8")
        try:
            await core.switch_profile(remote.profile_id)
            assert await asyncio.to_thread(remote_entered.wait, 2)
            start = monotonic()
            switching = asyncio.create_task(core.switch_profile(lan.profile_id))
            while read_runtime_state(core.state_path).collection_enabled:
                assert monotonic() - start < 1
                await asyncio.sleep(0.01)
            disabled = read_runtime_state(core.state_path)
            assert disabled.active_profile_id == remote.profile_id and disabled.generation == 2
            assert not lan_entered.is_set()
            if within_drain:
                remote_release.set()
                ready = await asyncio.wait_for(switching, 3)
                limit = monotonic() - start
                assert limit < 1.8
                assert ready.active_profile_id == lan.profile_id and ready.collection_enabled
                assert ready.generation == disabled.generation
                await asyncio.wait_for(lan_entered.wait(), 2)
                assert await asyncio.to_thread(remote_complete.wait, 2)
            else:
                with pytest.raises(RuntimeError, match="switch deadline"):
                    await asyncio.wait_for(switching, 4)
                limit = monotonic() - start
                assert 1.8 <= limit <= 4
                assert not lan_entered.is_set()
                assert not read_runtime_state(core.state_path).collection_enabled
                remote_release.set()
                assert await asyncio.to_thread(remote_complete.wait, 2)
            # Same event IDs in both namespaces make a misdirected acknowledgement visible.
            with Outbox(old_path) as queue:
                count, = queue.db.execute("SELECT count(*) FROM queue WHERE id=?", (observation["event_id"],)).fetchone()
                assert count == (0 if within_drain else 1)
            with Outbox(new_path) as queue:
                assert queue.peek()["event_id"] == observation["event_id"]
        finally:
            remote_release.set()
            lan_release.set()
            await core.stop()
        with Outbox(old_path) as queue:
            count, = queue.db.execute("SELECT count(*) FROM queue WHERE id=?", (observation["event_id"],)).fetchone()
            assert count == (0 if within_drain else 1)
        with Outbox(new_path) as queue:
            if within_drain:
                assert queue.peek() is None
            else:
                assert queue.peek()["event_id"] == observation["event_id"]

    asyncio.run(exercise())


@pytest.mark.parametrize("condition", ["disabled", "dead", "missing", "corrupt", "stale", "active"])
def test_hook_helper_neutral_while_stopped_and_routed_when_active(tmp_path, monkeypatch, capsys, condition):
    from io import BytesIO
    from types import SimpleNamespace
    from desktop_runtime import hook_entry

    data = tmp_path / "中文 空格"
    data.mkdir()
    profile = str(uuid4())
    mapping, state = data / "映射.json", data / "runtime-state.json"
    mapping.write_text("{}")
    outbox = profile_outbox_path(data / "profiles", profile)
    runtime = RuntimeState(1, condition != "disabled", profile, 1, str(uuid4()), os.getpid(),
                           str(mapping), str(data / "profiles"))
    if condition != "missing":
        state.write_text(json.dumps(asdict(runtime)) if condition != "corrupt" else "{beta", encoding="utf-8")
    if condition == "dead":
        monkeypatch.setattr(hook_entry, "is_pid_alive", lambda pid: False)
    record = {"hook_event_name": "SessionStart", "session_id": "test-session", "cwd": str(data)}
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=BytesIO(json.dumps(record).encode())))
    from contextlib import nullcontext
    lease = ProcessLock(core_lease_path(state, runtime)) if condition != "stale" else nullcontext()
    with lease:
        assert hook_entry.run_hook_helper(["--source", "codex_cli", "--state", str(state)]) == 0
    assert capsys.readouterr().out == "{}\n"
    assert outbox.is_file() == (condition == "active")
    if condition == "active":
        with Outbox(outbox) as queue:
            assert queue.peek()["event_type"] == "run.started"


def test_outbox_namespaces_reject_traversal_and_symlink(tmp_path):
    root = tmp_path / "profiles"
    root.mkdir()
    profile = str(uuid4())
    assert profile_outbox_path(root, profile) == root.resolve() / profile / "outbox.sqlite"
    for invalid in ("../outside", profile.upper(), str(uuid4()).replace("-", "")):
        with pytest.raises(ValueError):
            profile_outbox_path(root, invalid)
    if os.name == "posix":
        (root / profile).symlink_to(tmp_path, target_is_directory=True)
        with pytest.raises(ValueError):
            profile_outbox_path(root, profile)


def test_identity_missing_with_existing_pairings_and_immutable_profile_destination(tmp_path, secrets):
    identity = load_or_create_identity(tmp_path, secret_store=secrets)
    pairings = PairingStore(tmp_path / "pairings.sqlite", device_id=identity.device_id)
    offer = pairings.create_offer()
    pairings.redeem_offer(offer.secret, "Phone", "127.0.0.1", device_id=identity.device_id)
    (tmp_path / "identity.json").unlink()
    with pytest.raises(RuntimeError, match="Established LAN identity is missing"):
        load_or_create_identity(tmp_path, secret_store=secrets)

    from desktop_runtime.profiles import ProfileStore
    store = ProfileStore(tmp_path)
    pid = str(uuid4())
    p1 = Profile(pid, "remote", endpoint="https://relay-a.test", cred_ref="cred-a")
    store.save(p1)
    with pytest.raises(ValueError, match="Cannot alter destination"):
        store.save(Profile(pid, "remote", endpoint="https://relay-b.test", cred_ref="cred-a"))

    async def check_ipv6_unspecified():
        app = create_lan_app(tmp_path / "r2.sqlite", pairings, device_id=identity.device_id)
        server = LanServer(app, identity, host="0:0:0:0:0:0:0:0", port=0, advertise=False)
        with pytest.raises(ValueError, match="concrete address"):
            await server.start()

    asyncio.run(check_ipv6_unspecified())
