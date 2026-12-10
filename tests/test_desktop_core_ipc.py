"""Real loopback desktop IPC, pinned LAN delivery, and remote routing."""
import asyncio
from contextlib import asynccontextmanager, closing
import json
import os
from pathlib import Path
import signal
import sqlite3
import ssl
import sys
from threading import Event
from uuid import uuid4
import zipfile

import pytest
pytest.importorskip("cryptography")
pytest.importorskip("zeroconf")

from cryptography import x509
from cryptography.hazmat.primitives import serialization
import httpx
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedError

from desktop_runtime import diagnostics
from desktop_runtime.core import DesktopCore
from desktop_runtime.identity import certificate_fingerprint
from desktop_runtime.lan_server import _EmbeddedServer, bind_listener
from desktop_runtime.profiles import read_runtime_state
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.secrets import SecretStore
from relay.app import create_app


def _headers(token):
    return {"Authorization": "Bearer " + token}


class _Autostart:
    def __init__(self):
        self.enabled = False

    def is_enabled(self):
        return self.enabled

    def enable(self, executable, args):
        self.enabled = True

    def disable(self):
        self.enabled = False


def _core(tmp_path, **options):
    home = tmp_path / "isolated agent home"
    home.mkdir(exist_ok=True)
    data = tmp_path / "桌面 data"
    return DesktopCore(data, secret_store=SecretStore(data, use_keychain=False),
                       env={"HOME": str(home), "USERPROFILE": str(home), "PATH": ""},
                       home_dir=home, lan_host="127.0.0.1", lan_port=0, advertise=False,
                       autostart=_Autostart(), **options)


async def _until(read, predicate, timeout=8):
    async def poll():
        while True:
            result = await read()
            if predicate(result):
                return result
            await asyncio.sleep(0.025)
    return await asyncio.wait_for(poll(), timeout)


@asynccontextmanager
async def _running(core):
    await core.start()
    try:
        record = json.loads(core.runtime_path.read_bytes())
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{record['port']}/ipc/v1",
                                     headers=_headers(record["bearer"]), trust_env=False) as client:
            yield client, record
    finally:
        await core.close()


async def _hook(core, hook_event, session_id, *, should_observe=True, installed_command=None):
    record = {"hook_event_name": hook_event, "session_id": session_id,
              "cwd": str(core.home / "private project"), "prompt": "private synthetic prompt"}
    streams = {"stdin": asyncio.subprocess.PIPE, "stdout": asyncio.subprocess.PIPE,
               "stderr": asyncio.subprocess.PIPE}
    if installed_command is None:
        helper = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "desktop_runtime.hook_entry", "--source", "claude_code",
            "--state", str(core.controller.state_path), **streams,
        )
    else:
        helper = await asyncio.create_subprocess_shell(installed_command, cwd=core.home, **streams)
    stdout, stderr = await asyncio.wait_for(helper.communicate(json.dumps(record).encode()), 5)
    assert (helper.returncode, stdout.splitlines(), stderr) == (0, [b"{}"], b"")
    if not should_observe:
        assert not read_runtime_state(core.controller.state_path).collection_enabled


async def _pin(core, offer):
    pem = core.identity.certificate.public_bytes(serialization.Encoding.PEM).decode()
    context = ssl.create_default_context(cadata=pem)
    # This connection uses the offer's exact cert, SPKI fingerprint, and device UUID.
    context.check_hostname = False
    _, writer = await asyncio.open_connection(offer["host"], offer["port"], ssl=context)
    certificate = x509.load_der_x509_certificate(writer.get_extra_info("ssl_object").getpeercert(binary_form=True))
    writer.close()
    await writer.wait_closed()
    assert certificate_fingerprint(certificate) == offer["fp"]
    san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.UniformResourceIdentifier) == [f"urn:uuid:{offer['device_id']}"]
    return context


def test_single_instance_runtime_authorization_and_restart(tmp_path, monkeypatch):
    monkeypatch.setattr("desktop_runtime._core_ipc.check_github_updates", lambda: {"update_available": False})
    async def exercise():
        core = _core(tmp_path)
        async with _running(core) as (ipc, runtime):
            assert runtime.keys() == {"port", "bearer", "pid", "launch_id", "version"}
            assert (runtime["pid"], runtime["version"]) == (os.getpid(), "1.3.2")
            if os.name == "posix":
                assert core.runtime_path.stat().st_mode & 0o777 == 0o600
            runtime_bytes = core.runtime_path.read_bytes()
            duplicate = _core(tmp_path)
            with pytest.raises(RuntimeError, match="already locked"):
                await duplicate.start()
            assert core.runtime_path.read_bytes() == runtime_bytes

            async with httpx.AsyncClient(base_url=str(ipc.base_url), trust_env=False) as anonymous:
                assert (await anonymous.get("status")).status_code == 401
            for headers, expected in [
                ({"Authorization": "Bearer wrong"}, 401),
                ({"Host": f"localhost:{runtime['port']}"}, 403),
                ({"Host": "127.0.0.1"}, 403),
                ({"Origin": ""}, 403),
                ({"Origin": f"http://127.0.0.1:{runtime['port']}"}, 403),
            ]:
                forbidden = await ipc.get("status", headers=headers)
                assert forbidden.status_code == expected
                assert forbidden.json().keys() == {"code", "message", "action", "retryable"}
            duplicate_auth = [(b"authorization", f"Bearer {runtime['bearer']}".encode()),
                              (b"authorization", b"Bearer wrong")]
            assert (await ipc.get("status", headers=duplicate_auth)).status_code == 401
            status = (await ipc.get("status")).json()
            assert status.keys() == {
                "monitoring", "mode", "active_profile_id", "device_id", "display_name", "lan_running",
                "lan_host", "lan_port", "lan_fp", "mdns_active", "paired_phone_count", "agents_connected",
                "agents_awaiting_trust", "recent_events", "last_error", "board_summary",
                "core_pid", "restart_count", "version",
            }
            assert status["monitoring"] is False and status["mode"] == "lan"
            assert status["agents_awaiting_trust"] == []
            assert status["recent_events"] == [] and status["restart_count"] == 0
            assert (await ipc.post("pair/start")).status_code == 409
            assert (await ipc.get("nonexistent")).json()["code"] == "ipc_route_unavailable"
            for removed_route in ("migration/detect", "migration/plan", "migration/apply", "migration/rollback"):
                method = ipc.get if removed_route.endswith("detect") else ipc.post
                removed = await method(removed_route)
                assert removed.status_code == 404
                assert removed.json()["code"] == "ipc_route_unavailable"
            assert (await ipc.get("updates/check")).json() == {"update_available": False}
            for body in [{"theme": "unknown"}, {"autostart": "false"}, {"prompt": "secret"}]:
                assert (await ipc.post("settings", json=body)).status_code == 400
        assert not core.runtime_path.exists()

        reopened = _core(tmp_path)
        async with _running(reopened) as (ipc, second):
            status_again = (await ipc.get("status")).json()
            assert second["bearer"] != runtime["bearer"] and second["launch_id"] != runtime["launch_id"]
            assert status_again["device_id"] == status["device_id"]
            assert status_again["active_profile_id"] == status["active_profile_id"]
            assert status_again["restart_count"] == 1
            assert (await ipc.get("status", headers=_headers(runtime["bearer"]))).status_code == 401

    asyncio.run(exercise())


def test_ipc_lan_hook_snapshot_stop_revoke_and_diagnostics(tmp_path):
    async def exercise():
        core = _core(tmp_path, login_executable=sys.executable)
        cfg = core.home / ".claude/settings.json"
        cfg.parent.mkdir()
        atomic_write(cfg, "{}")
        async with _running(core) as (ipc, runtime):
            assert (await ipc.get("agents")).json()["agents"][0]["status"] == "not_enabled"
            assert (await ipc.post("agents/claude/enable")).json()["status"] == "connected_idle"
            assert (await ipc.post("agents/claude/repair")).json()["status"] == "connected_idle"
            named = await ipc.post("settings", json={"display_name": str(core.home)[-35:],
                                                      "theme": "dark", "autostart": True})
            assert named.is_success and (await ipc.get("settings")).json()["theme"] == "dark"
            assert core.autostart.is_enabled()
            assert (await ipc.get("network/interfaces")).is_success
            assert (await ipc.post("network/interface", json={"ip": "192.0.2.123"})).status_code == 400
            assert (await ipc.post("network/interface", json={"ip": ""})).is_success
            assert (await ipc.post("monitoring/start")).json() == {"monitoring": True}
            cancelled = (await ipc.post("pair/start")).json()
            assert (await ipc.post("pair/cancel")).json() == {"cancelled": True}
            assert (await ipc.get("phones")).json()["active_offer"] is None
            offer = (await ipc.post("pair/start")).json()
            assert offer.keys() == {"uri", "exp", "host", "port", "name", "fp", "device_id", "initial_scope"}
            assert offer["initial_scope"] == "read_only"
            assert (await ipc.get("phones")).json()["active_offer"] == offer
            from urllib.parse import parse_qs, urlsplit
            context = await _pin(core, offer)
            authority = f"127.0.0.1:{offer['port']}"
            async with httpx.AsyncClient(base_url=f"https://{authority}", verify=context, trust_env=False) as viewer:
                body = {"device_id": offer["device_id"], "device_name": "Isolated test phone"}
                old_secret = parse_qs(urlsplit(cancelled["uri"]).query)["secret"][0]
                assert (await viewer.post("/api/v1/pair/redeem", json={**body, "secret": old_secret})).status_code == 403
                secret = parse_qs(urlsplit(offer["uri"]).query)["secret"][0]
                result = await viewer.post("/api/v1/pair/redeem", json={**body, "secret": secret})
                assert result.status_code == 201
                phone = result.json()
                viewer.headers.update({**_headers(phone["viewer_token"]),
                                       "X-Agent-Monitor-Features": "live_telemetry, display_titles"})
                assert (await ipc.get("phones")).json()["active_offer"] is None
                assert (await viewer.get("/ipc/v1/status")).status_code == 404
                command = json.loads(cfg.read_bytes())["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
                await _hook(core, "UserPromptSubmit", "local-session", installed_command=command)

                async def snapshot():
                    response = await viewer.get("/api/v1/snapshot")
                    assert response.is_success
                    return response.json()

                snap = await _until(snapshot, lambda data: any(
                    run.get("source") == "claude_code" for run in data.get("runs", [])))
                assert snap["cursor_seq"] > 0
                assert (await ipc.post("agents/claude/check")).json()["status"] == "connected_active"
                assert (await ipc.get("status")).json()["recent_events"][0]["source"] == "claude_code"
                async with connect(f"wss://{authority}/ws/v1/stream", ssl=context,
                                   additional_headers=_headers(phone["viewer_token"]), proxy=None) as stream:
                    assert json.loads(await asyncio.wait_for(stream.recv(), 2))["type"] == "snapshot"
                    revoked = await ipc.post(f"phones/{phone['phone_id']}/revoke")
                    assert revoked.json() == {"revoked": True, "disconnected_streams": 1}
                    with pytest.raises(ConnectionClosedError) as closed:
                        await asyncio.wait_for(stream.recv(), 2)
                    assert closed.value.rcvd.code == 1008
                assert (await viewer.get("/api/v1/snapshot")).status_code == 401
                assert (await ipc.get("status")).json()["paired_phone_count"] == 0
                # Revoke is also available after stopping, even with no listener.
                assert (await ipc.post("monitoring/stop")).json() == {"monitoring": False}
                assert (await ipc.post(f"phones/{phone['phone_id']}/revoke")).json()["disconnected_streams"] == 0
                queue = core.controller.state.profiles_root + "/" + core.selected.profile_id + "/outbox.sqlite"
                with closing(sqlite3.connect(queue)) as db:
                    count = db.execute("SELECT count(*) FROM hook_sessions").fetchone()
                    await _hook(core, "UserPromptSubmit", "after-stop", should_observe=False,
                                installed_command=command)
                    assert db.execute("SELECT count(*) FROM hook_sessions").fetchone() == count
                    assert db.execute("SELECT count(*) FROM queue").fetchone() == (0,)

                exported = (await ipc.post("diagnostics/export")).json()
                assert exported["redacted"]
                with zipfile.ZipFile(exported["path"]) as bundle:
                    assert bundle.namelist() == ["diagnostics.json"]
                    raw = bundle.read("diagnostics.json")
                for forbidden in (runtime["bearer"], phone["viewer_token"], secret, str(core.home),
                                  str(tmp_path), "private synthetic prompt", "PRIVATE KEY"):
                    assert forbidden.encode() not in raw
                assert json.loads(raw)["status"]["paired_phone_count"] == 0

            codex_cfg = core.home / ".codex/hooks.json"
            codex_cfg.parent.mkdir()
            atomic_write(codex_cfg, "{}")
            assert (await ipc.post("agents/codex/enable")).json()["status"] == "awaiting_trust"
            assert (await ipc.get("status")).json()["agents_awaiting_trust"] == ["codex"]
            assert (await ipc.post("agents/claude/disable")).json()["status"] == "not_enabled"
            await ipc.post("agents/claude/enable")
            assert (await ipc.post("uninstall-cleanup")).json() == {
                "removed_agents": ["claude", "codex"], "autostart_removed": True, "preserved_data": True,
            }
            assert (await ipc.post("monitoring/start")).is_success
            assert (await ipc.post("shutdown")).json() == {"monitoring": False, "shutdown": True}
            await _hook(core, "UserPromptSubmit", "after-shutdown", should_observe=False)
        assert not core.runtime_path.exists()
    asyncio.run(exercise())


@asynccontextmanager
async def _remote_relay(tmp_path):
    server = _EmbeddedServer(uvicorn.Config(
        create_app(tmp_path / "remote.sqlite", collector_token="test-writer", viewer_tokens="test-reader",
                   normal_coalesce_seconds=0),
        access_log=False, log_config=None,
    ))
    with bind_listener("127.0.0.1", 0) as listener:
        task = asyncio.create_task(server.serve(sockets=[listener]))
        async def watching():
            if task.done():
                await task
                raise RuntimeError("Remote test listener stopped")
            return server.started
        try:
            await _until(watching, bool)
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            await task


def test_remote_credentials_probe_profile_switch_and_isolated_queues(tmp_path):
    async def exercise():
        core = _core(tmp_path)
        async with _remote_relay(tmp_path) as endpoint, _running(core) as (ipc, _):
            init = (await ipc.get("profiles")).json()
            lan = init["active_profile_id"]
            credentials = {"endpoint": endpoint, "write_token": "test-writer", "viewer_token": "test-reader",
                           "label": "Loopback relay"}
            probe = await ipc.post("profiles/remote", json={**credentials, "test_only": True})
            assert probe.json()["ok"] and (await ipc.get("profiles")).json() == init
            invalid = await ipc.post("profiles/remote", json={**credentials, "write_token": "test-bad"})
            assert invalid.json()["ok"] is False
            result = await ipc.post("profiles/remote", json=credentials)
            remote = result.json()["profile_id"]
            assert result.json()["ok"]
            profiles = (await ipc.get("profiles")).json()
            assert any(item["label"] == "Loopback relay" for item in profiles["profiles"])
            assert "test-writer" not in json.dumps(profiles) and "test-reader" not in json.dumps(profiles)
            assert core.secret_store.load(f"viewer-{remote}") == "test-reader"

            await ipc.post("monitoring/start")
            await _hook(core, "UserPromptSubmit", "lan-session")
            assert (await ipc.post("profiles/switch", json={"profile_id": remote})).json() == {
                "active_profile_id": remote, "mode": "remote",
            }
            assert not (await ipc.get("status")).json()["lan_running"]
            await _hook(core, "UserPromptSubmit", "remote-session")
            async with httpx.AsyncClient(base_url=endpoint, headers=_headers("test-reader"), trust_env=False) as viewer:
                async def observe():
                    return (await viewer.get("/api/v1/snapshot")).json()
                await _until(observe, lambda data: len(data.get("runs", [])) == 1)
            outboxes = core.data_dir / "profiles"
            for profile in (lan, remote):
                with closing(sqlite3.connect(outboxes / profile / "outbox.sqlite")) as db:
                    assert db.execute("SELECT count(*) FROM hook_sessions").fetchone() == (1,)
            assert (await ipc.post("profiles/switch", json={"profile_id": lan})).json()["mode"] == "lan"
            assert (await ipc.get("status")).json()["lan_running"]
    asyncio.run(exercise())


def test_stalled_remote_transport_cannot_overlap_lan_delivery(tmp_path):
    started, release = Event(), Event()

    def transport(endpoint, token):
        def post(batch):
            started.set()
            release.wait(timeout=10)
            return 200
        return post

    async def exercise():
        from desktop_runtime.profiles import Profile
        core = _core(tmp_path, remote_transport=transport)
        try:
            async with _running(core) as (ipc, _):
                lan = (await ipc.get("profiles")).json()["active_profile_id"]
                remote = str(uuid4())
                core.secret_store.store("test-remote-ref", "test-writer")
                core.store.save(Profile(remote, "remote", endpoint="https://example.test", cred_ref="test-remote-ref"))
                assert (await ipc.post("profiles/switch", json={"profile_id": remote})).is_success
                assert (await ipc.post("monitoring/start")).is_success
                assert await asyncio.to_thread(started.wait, 2)
                fenced = await ipc.post("profiles/switch", json={"profile_id": lan})
                assert fenced.status_code == 409 and fenced.json()["code"] == "switch_fenced"
                assert not (await ipc.get("status")).json()["monitoring"]
                assert core.lan.app.state.relay.store.cursor == 0
                assert (await ipc.post("profiles/switch", json={"profile_id": lan})).is_success
                assert (await ipc.post("monitoring/start")).is_success
                await _hook(core, "UserPromptSubmit", "lan-after-switch")
                assert (await ipc.post("monitoring/stop")).is_success
            replacement = _core(tmp_path)
            async with _running(replacement) as (ipc, _):
                assert (await ipc.post("monitoring/start")).is_success
                assert replacement.lan.app.state.relay.store.cursor == 0
                release.set()

                async def cursor():
                    return replacement.lan.app.state.relay.store.cursor

                assert await _until(cursor, lambda cursor: cursor > 1)
                with closing(sqlite3.connect(core.data_dir / "profiles" / remote / "outbox.sqlite")) as db:
                    assert db.execute("SELECT count(*) FROM queue").fetchone() == (1,)
        finally:
            release.set()
    asyncio.run(exercise())


@pytest.mark.skipif(os.name == "nt", reason="POSIX signal exit verification")
def test_cli_sigterm_removes_runtime_and_disables_hooks(tmp_path):
    async def exercise():
        core = _core(tmp_path)
        env = {**os.environ, "HOME": str(core.home), "USERPROFILE": str(core.home), "CODEX_HOME": str(core.home / ".codex"),
               "CLAUDE_CONFIG_DIR": str(core.home / ".claude")}
        # Execute the module entry point with a disposable file-backed SecretStore.
        cli = ("from desktop_runtime._core_cli import run_core; "
               "from desktop_runtime.core import DesktopCore; "
               "from platform_adapters.secrets import SecretStore; import sys; "
               "factory = lambda data_dir, **kw: DesktopCore(data_dir, "
               "secret_store=SecretStore(data_dir, use_keychain=False), "
               "lan_host='127.0.0.1', lan_port=0, advertise=False, **kw); "
               "raise SystemExit(run_core(factory, sys.argv[1:]))")
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", cli, "--data-dir", str(core.data_dir), env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )

        async def runtime():
            return core.runtime_path.is_file() or process.returncode is not None
        try:
            await _until(runtime, bool)
            assert core.runtime_path.is_file()
            record = json.loads(core.runtime_path.read_bytes())
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{record['port']}/ipc/v1",
                                         headers=_headers(record["bearer"]), trust_env=False) as ipc:
                assert (await ipc.post("monitoring/start")).json() == {"monitoring": True}
            assert read_runtime_state(core.data_dir / "runtime-state.json").collection_enabled
            process.send_signal(signal.SIGTERM)
            stdout, stderr = await asyncio.wait_for(process.communicate(), 8)
            assert process.returncode == 0, (stdout, stderr)
            assert not core.runtime_path.exists()
            assert not read_runtime_state(core.data_dir / "runtime-state.json").collection_enabled
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
    asyncio.run(exercise())


@pytest.mark.parametrize(("status", "payload", "latest", "available"), [
    (200, {"tag_name": "v1.4.0", "html_url": diagnostics._RELEASES + "/tag/v1.4.0"}, "1.4.0", True),
    (200, {"tag_name": "1.3.2-rc.1", "html_url": "https://example.test"}, "1.3.2-rc.1", False),
    (404, {}, None, False),
    (None, {}, None, False),
])
def test_release_check_is_read_only_and_handles_offline(monkeypatch, status, payload, latest, available):
    class GitHub:
        def __init__(self, host, *, timeout):
            assert (host, timeout) == ("api.github.com", 5)

        def request(self, method, path, *, headers):
            assert (method, path) == ("GET", "/repos/Zephyrmeng/AgentMonitor/releases/latest")
            assert "Authorization" not in headers
            if status is None:
                raise OSError("offline")

        def getresponse(self):
            self.status = status
            return self

        def read(self, _):
            return json.dumps(payload).encode()

        def close(self):
            pass

    monkeypatch.setattr(diagnostics.http.client, "HTTPSConnection", GitHub)
    result = diagnostics.check_github_updates()
    assert result == {"current_version": "1.3.2", "latest_version": latest, "update_available": available,
                      "release_url": diagnostics._RELEASES + ("/tag/v1.4.0" if available else "")}


def test_diagnostics_uses_only_safe_structured_values(tmp_path):
    private = "C:\\Users\\private-user\\secret.txt"
    report = diagnostics.export_sanitized_bundle(tmp_path, "safe.json", {
        "last_error": private, "mode": "free text prompt", "display_name": private,
        "recent_events": [{"payload": {"prompt": "full confidential text"}}],
        "agents_connected": ["claude", "amv_syntheticSecret", private],
        "key": "-----BEGIN PRIVATE KEY-----", "token": "opaque-bearer",
    })
    raw = report.read_text(encoding="utf-8")
    parsed = json.loads(raw)
    assert parsed["status"] == {"mode": None, "agents_connected": ["claude"], "recent_event_count": 1,
                                "has_error": True}
    for secret in ("private-user", "syntheticSecret", "opaque-bearer", "PRIVATE KEY", "confidential"):
        assert secret not in raw


def test_remote_upsert_default_label_remote_qr_and_safe_delete(tmp_path):
    from collector.pairing import parse_pairing_uri

    async def exercise():
        core = _core(tmp_path)
        async with _remote_relay(tmp_path) as endpoint, _running(core) as (ipc, _):
            lan_id = (await ipc.get("profiles")).json()["active_profile_id"]
            assert (await ipc.post(f"profiles/{lan_id}/delete")).status_code == 409
            assert (await ipc.post(f"profiles/{lan_id}/remote-qr")).status_code == 409

            # Save without label or viewer_token -> auto-defaults label to hostname, QR returns 409 viewer_token_missing.
            first = await ipc.post("profiles/remote", json={"endpoint": endpoint, "write_token": "test-writer"})
            assert first.json()["ok"] is True and first.json()["updated"] is False
            remote_id = first.json()["profile_id"]
            profiles = (await ipc.get("profiles")).json()["profiles"]
            remote_entry = next(item for item in profiles if item["profile_id"] == remote_id)
            assert remote_entry["endpoint"] == endpoint
            assert remote_entry["label"] == "127.0.0.1"
            assert remote_entry["has_viewer_token"] is False
            missing_qr = await ipc.post(f"profiles/{remote_id}/remote-qr")
            assert missing_qr.status_code == 409 and missing_qr.json()["code"] == "viewer_token_missing"

            # Upsert with /api/v1/events path + viewer_token -> updates existing profile in place (no duplicate UUID).
            second = await ipc.post("profiles/remote", json={
                "endpoint": f"{endpoint}/api/v1/events",
                "write_token": "test-writer",
                "viewer_token": "test-reader",
            })
            assert second.json()["ok"] is True and second.json()["updated"] is True
            assert second.json()["profile_id"] == remote_id
            profiles_after = (await ipc.get("profiles")).json()["profiles"]
            assert [item["profile_id"] for item in profiles_after if item["mode"] == "remote"] == [remote_id]
            updated_entry = next(item for item in profiles_after if item["profile_id"] == remote_id)
            assert updated_entry["has_viewer_token"] is True

            # Generate read-only v=1 pairing QR without exposing write token.
            qr = await ipc.post(f"profiles/{remote_id}/remote-qr")
            assert qr.is_success
            qr_data = qr.json()
            assert qr_data["origin"] == endpoint and qr_data["label"] == "127.0.0.1"
            assert "test-writer" not in qr_data["uri"]
            parsed = parse_pairing_uri(qr_data["uri"])
            assert parsed == {
                "version": 1, "relay_url": endpoint, "viewer_token": "test-reader", "label": "127.0.0.1",
            }

            # Deleting an active remote profile stops remote delivery cleanly, switches back to LAN, and wipes secrets.
            assert (await ipc.post("profiles/switch", json={"profile_id": remote_id})).is_success
            assert (await ipc.post("monitoring/start")).json() == {"monitoring": True}
            deleted = await ipc.post(f"profiles/{remote_id}/delete")
            assert deleted.is_success
            assert deleted.json() == {
                "deleted": True, "profile_id": remote_id, "active_profile_id": lan_id, "mode": "lan",
            }
            status = (await ipc.get("status")).json()
            assert status["mode"] == "lan" and status["monitoring"] is False
            assert core.secret_store.load(f"collector-{remote_id}") is None
            assert core.secret_store.load(f"viewer-{remote_id}") is None
            assert [item["profile_id"] for item in (await ipc.get("profiles")).json()["profiles"]] == [lan_id]

    asyncio.run(exercise())


def test_prepared_sandbox_hook_rejected_after_profile_switch_or_new_generation(tmp_path, monkeypatch):
    from desktop_runtime import _hook_ipc_fallback as fallback
    from desktop_runtime.profiles import Profile, profile_outbox_path

    captured = {}

    def hold_request(port, method, path, bearer, payload, *, timeout):
        assert method == "POST" and path == "/ipc/v1/hooks/ingest"
        captured.update(json.loads(payload))
        return 0, b""

    monkeypatch.setattr(fallback, "loopback_http_request", hold_request)

    async def exercise():
        core = _core(tmp_path, remote_transport=lambda endpoint, token: lambda body: 204)
        async with _running(core) as (ipc, _):
            remote = str(uuid4())
            core.secret_store.store("remote-test", "test-writer")
            core.store.save(Profile(remote, "remote", endpoint="https://example.test", cred_ref="remote-test"))
            assert (await ipc.post("monitoring/start")).is_success
            state = read_runtime_state(core.controller.state_path)
            record = {"hook_event_name": "UserPromptSubmit", "session_id": "sandbox", "cwd": str(core.home)}
            assert not fallback.deliver_hook_via_ipc(record, "claude_code", core.controller.state_path)
            assert (captured["profile_id"], captured["generation"]) == (state.active_profile_id, state.generation)
            assert captured["events"] and captured["hook_sessions"]

            async def submit(data):
                return await ipc.post("hooks/ingest", json=data)

            for field in ("profile_id", "generation"):
                assert (await submit({k: v for k, v in captured.items() if k != field})).status_code == 400
            assert (await submit({**captured, "generation": True})).status_code == 400
            assert (await submit({**captured, "launch_id": str(uuid4())})).status_code == 409
            accepted = await submit(captured)
            assert accepted.status_code == 200 and accepted.json()["accepted"] == len(captured["events"])
            for target in (remote, state.active_profile_id):
                assert (await ipc.post("profiles/switch", json={"profile_id": target})).is_success
                current = read_runtime_state(core.controller.state_path)
                assert current.active_profile_id == target and current.generation > state.generation
                rejected = await submit(captured)
                assert rejected.status_code == 409 and rejected.json()["code"] == "hook_route_changed"
                if target == remote:
                    # Isolate the profile check even with the correct current generation.
                    assert (await submit({**captured, "generation": current.generation})).status_code == 409
                    path = profile_outbox_path(current.profiles_root, remote)
                    with closing(sqlite3.connect(path)) as db:
                        assert db.execute("SELECT count(*) FROM hook_sessions").fetchone() == (0,)
                        assert db.execute("SELECT count(*) FROM queue WHERE id=?",
                                          (captured["events"][0]["event_id"],)).fetchone() == (0,)
            assert (await ipc.post("monitoring/stop")).is_success
            disabled = read_runtime_state(core.controller.state_path)
            assert (await ipc.post("profiles/switch", json={"profile_id": remote})).is_success
            assert read_runtime_state(core.controller.state_path).generation > disabled.generation

    asyncio.run(exercise())
