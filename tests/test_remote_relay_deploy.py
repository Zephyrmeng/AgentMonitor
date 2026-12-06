"""Tests for Mac sender relay-endpoint override and deploy/relay verification tooling."""
import asyncio
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import os
from pathlib import Path
import socket
import ssl
import sys
from threading import Thread
import time

import pytest
import uvicorn
import websockets

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.outbox import Outbox
from collector.redactor import Redactor
from collector.sender import Sender, http_transport, resolve_endpoint, validate_endpoint
from relay import create_app


def _load_verifier():
    spec = importlib.util.spec_from_file_location(
        "agent_monitor_verify_remote_relay",
        ROOT / "deploy/relay/verify_remote_relay.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


verifier = _load_verifier()


def _private_dir(tmp_path, name="state"):
    d = tmp_path / name
    d.mkdir(mode=0o700)
    d.chmod(0o700)
    return d


def test_resolve_endpoint_uses_cli_when_override_absent_or_memory(tmp_path):
    state = _private_dir(tmp_path)
    default = "http://127.0.0.1:8765/api/v1/events"
    assert resolve_endpoint(default, state / "outbox.sqlite") == default
    assert resolve_endpoint(default, ":memory:") == default


def test_resolve_endpoint_accepts_private_0600_https_override(tmp_path):
    state = _private_dir(tmp_path)
    override = state / "relay-endpoint"
    override.write_text("https://monitor.example.com/api/v1/events\n", encoding="utf-8")
    override.chmod(0o600)
    assert resolve_endpoint(
        "http://127.0.0.1:8765/api/v1/events", state / "outbox.sqlite",
    ) == "https://monitor.example.com/api/v1/events"


@pytest.mark.parametrize("bad_url", [
    "http://monitor.example.com/api/v1/events",
    "ftp://monitor.example.com/api/v1/events",
    "https://user:pass@monitor.example.com/api/v1/events",
    "https://monitor.example.com/api/v1/events?a=1",
    "https://monitor.example.com/api/v1/events#frag",
    "https://monitor.example.com/api/v1/events trailing",
    "https://monitor.example.com\\api",
    "https://monitor.example.com/api/v1/events\x1b",
    "https://monitor.example.com/api/v1/events\x01",
    "https://monitor.example.com/api/v1/events\x7f",
    "https://monitor.example.com/api/v1/events\x85",
    "https://monitor.example.com:abc/api/v1/events",
    "https://monitor.example.com:99999/api/v1/events",
    "https://monitor.example.com:0/api/v1/events",
    "",
])
def test_validate_endpoint_and_override_reject_unsafe_urls_and_ports(tmp_path, bad_url):
    with pytest.raises(ValueError):
        validate_endpoint(bad_url)
    with pytest.raises(ValueError):
        http_transport(bad_url)
    state = _private_dir(tmp_path)
    override = state / "relay-endpoint"
    override.write_text(bad_url + "\n", encoding="utf-8")
    override.chmod(0o600)
    with pytest.raises(ValueError):
        resolve_endpoint("http://127.0.0.1:8765/api/v1/events", state / "outbox.sqlite")


def test_resolve_endpoint_fail_closed_on_parent_symlink_bad_perms_uid_broken_link_dir_and_fifo(tmp_path, monkeypatch):
    default = "http://127.0.0.1:8765/api/v1/events"

    # Parent directory symlink must be rejected even if file inside is 0600
    real_state = _private_dir(tmp_path, "real_state")
    ov_real = real_state / "relay-endpoint"
    ov_real.write_text("https://monitor.example.com/api/v1/events\n", encoding="utf-8")
    ov_real.chmod(0o600)
    sym_parent = tmp_path / "sym_state"
    sym_parent.symlink_to(real_state)
    with pytest.raises(ValueError):
        resolve_endpoint(default, sym_parent / "outbox.sqlite")

    # Too-permissive file mode (0644 / 0640 / 0604)
    for mode in (0o644, 0o640, 0o604):
        state = _private_dir(tmp_path, f"perm_{oct(mode)}")
        ov = state / "relay-endpoint"
        ov.write_text("https://monitor.example.com/api/v1/events\n", encoding="utf-8")
        ov.chmod(mode)
        with pytest.raises(ValueError):
            resolve_endpoint(default, state / "outbox.sqlite")

    # Group/other writable parent dir
    writable_dir = tmp_path / "writable_parent"
    writable_dir.mkdir()
    writable_dir.chmod(0o775)
    ov = writable_dir / "relay-endpoint"
    ov.write_text("https://monitor.example.com/api/v1/events\n", encoding="utf-8")
    ov.chmod(0o600)
    with pytest.raises(ValueError):
        resolve_endpoint(default, writable_dir / "outbox.sqlite")

    # Symlink, broken symlink, directory, FIFO
    state_sym = _private_dir(tmp_path, "sym")
    real_f = state_sym / "real"
    real_f.write_text("https://monitor.example.com/api/v1/events\n", encoding="utf-8")
    real_f.chmod(0o600)
    (state_sym / "relay-endpoint").symlink_to(real_f)
    with pytest.raises(ValueError):
        resolve_endpoint(default, state_sym / "outbox.sqlite")

    state_broken = _private_dir(tmp_path, "broken")
    (state_broken / "relay-endpoint").symlink_to(state_broken / "nonexistent")
    with pytest.raises(ValueError):
        resolve_endpoint(default, state_broken / "outbox.sqlite")

    state_dir = _private_dir(tmp_path, "dir_override")
    (state_dir / "relay-endpoint").mkdir(mode=0o700)
    with pytest.raises(ValueError):
        resolve_endpoint(default, state_dir / "outbox.sqlite")

    state_fifo = _private_dir(tmp_path, "fifo")
    os.mkfifo(state_fifo / "relay-endpoint", 0o600)
    with pytest.raises(ValueError):
        resolve_endpoint(default, state_fifo / "outbox.sqlite")

    # Empty, whitespace-only, multi-line, oversized, invalid UTF-8
    for name, payload in (
        ("empty", b""),
        ("blank", b"   \n\t\n"),
        ("multi", b"https://a.example.com/api/v1/events\nhttps://b.example.com/api/v1/events\n"),
        ("big", b"https://monitor.example.com/" + b"a" * 1100 + b"\n"),
        ("bin", b"\xff\xfe\n"),
    ):
        st = _private_dir(tmp_path, f"bad_{name}")
        f = st / "relay-endpoint"
        f.write_bytes(payload)
        f.chmod(0o600)
        with pytest.raises(ValueError):
            resolve_endpoint(default, st / "outbox.sqlite")

    # Owner uid mismatch rejected
    monkeypatch.setattr(os, "getuid", lambda: os.stat(real_state).st_uid + 1)
    with pytest.raises(ValueError):
        resolve_endpoint(default, real_state / "outbox.sqlite")


def test_http_transport_https_timeout_and_ssl_error_backoff(monkeypatch):
    recorded = {}

    class FakeHTTPS:
        def __init__(self, host, port, timeout=None, context=None):
            recorded.update(host=host, port=port, timeout=timeout, has_ctx=isinstance(context, ssl.SSLContext))

        def request(self, *args, **kwargs):
            raise ssl.SSLError("certificate verify failed")

        def close(self):
            recorded["closed"] = True

    monkeypatch.setattr("http.client.HTTPSConnection", FakeHTTPS)
    post = http_transport("https://monitor.example.com/api/v1/events", "secret")
    with Outbox(":memory:") as queue:
        identity = Redactor().independent("codex_cli", "s1", None)
        queue.observe_hook(identity, "run.started")
        sender = Sender(queue, post, clock=lambda: 100.0, monotonic=lambda: 100.0)
        sender.next_heartbeat = float("inf")
        assert sender.tick() is False
        assert queue.retry_state() == (1, 101.0)
    assert recorded == {
        "host": "monitor.example.com", "port": None, "timeout": 10, "has_ctx": True, "closed": True,
    }


@pytest.mark.parametrize("bad_origin", [
    "http://monitor.example.com",
    "https://monitor.example.com/subpath",
    "https://monitor.example.com?",
    "https://monitor.example.com#",
    "https://monitor.example.com/?a=1",
    "https://monitor.example.com/#frag",
    "https://user:pass@monitor.example.com",
    "https://monitor.example.com extra",
    "https://monitor.example.com\x1b",
    "https://monitor.example.com:abc",
    "https://monitor.example.com:70000",
    "https://monitor.example.com:0",
])
def test_verify_remote_relay_origin_validation_and_normalization(bad_origin):
    with pytest.raises(ValueError):
        verifier.validate_relay_origin(bad_origin)
    assert verifier.validate_relay_origin("HTTPS://Monitor.Example.Com/") == "https://monitor.example.com"
    assert verifier.validate_relay_origin("HTTP://[::1]:8765/") == "http://[::1]:8765"


def test_verify_remote_relay_end_to_end_and_redirect_rejection(tmp_path, capsys):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    app = create_app(
        tmp_path / "relay.sqlite",
        collector_token="test-collector-token-01",
        viewer_tokens="test-viewer-token-01",
    )
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5.0
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started
        summary = verifier.verify_relay(f"HTTP://127.0.0.1:{port}/", "test-viewer-token-01", timeout=5.0)
        assert summary["ws_verified"] is True
        assert summary["tls_verified"] is False
        assert summary["wss_verified"] is False
        assert summary["read_only_verified"] is True
        assert summary["authority_id"].startswith("auth-")

        # Wrong token and invalid control-char token never leak raw token to stderr
        secret_tok = "viewer-secret-do-not-print-999"
        bad_file = tmp_path / "tok.secret"
        bad_file.write_text(secret_tok + "\x00", encoding="utf-8")
        assert verifier.main([f"http://127.0.0.1:{port}", "--token-file", str(bad_file)]) == 1
        err = capsys.readouterr().err
        assert secret_tok not in err

        wrong_file = tmp_path / "wrong.secret"
        wrong_file.write_text(secret_tok, encoding="utf-8")
        assert verifier.main([f"http://127.0.0.1:{port}", "--token-file", str(wrong_file)]) == 1
        err2 = capsys.readouterr().err
        assert secret_tok not in err2
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)

    # Redirecting HTTP/1.1 & WSS server must be rejected (no redirect following)
    hits = []

    class RedirectHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{rport}/redirected")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), RedirectHandler) as redir:
        rport = redir.server_port
        t = Thread(target=redir.serve_forever, daemon=True)
        t.start()
        try:
            with pytest.raises(RuntimeError, match="expected 200, got 302"):
                verifier.verify_relay(f"http://127.0.0.1:{rport}", "test-viewer-token-01", timeout=3.0)
            hits.clear()
            with pytest.raises(websockets.exceptions.InvalidStatus) as exc_info:
                asyncio.run(verifier.verify_wss(f"HTTP://127.0.0.1:{rport}/", "test-viewer-token-01", 3.0))
            assert exc_info.value.response.status_code == 302
            assert hits == ["/ws/v1/stream"]
        finally:
            redir.shutdown()
            t.join(timeout=3.0)


def test_verify_remote_relay_rejects_missing_vary_or_mismatched_authority(monkeypatch):
    class FakeResp:
        def __init__(self, status_code, body, headers=None):
            self.status_code = status_code
            self._body = body
            self.headers = headers or {}

        def json(self):
            return self._body

    def make_client(vary_header, ws_authority, *, health_vary="Authorization"):
        class FakeClient:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def get(self, path, headers=None):
                if path == "/healthz":
                    h = {"cache-control": "no-store"}
                    if health_vary:
                        h["vary"] = health_vary
                    if not headers:
                        return FakeResp(200, {"status": "ok", "read_only": True}, h)
                    return FakeResp(200, {"status": "ok", "read_only": True, "authority_id": "auth-1"}, h)
                if path == "/api/v1/snapshot":
                    if not headers:
                        return FakeResp(401, {})
                    return FakeResp(
                        200,
                        {"read_only": True, "protocol_version": 1, "authority_id": "auth-1",
                         "snapshot_version": 1, "link_health": "online", "runs": []},
                        {"vary": vary_header} if vary_header else {},
                    )
                raise AssertionError(path)

            def post(self, path, headers=None, json=None):
                if path == "/api/v1/commands":
                    return FakeResp(403, {"error": "READ_ONLY_V1"})
                if path == "/api/v1/events":
                    return FakeResp(403, {})
                raise AssertionError(path)

        async def fake_wss(origin, token, timeout):
            return {"authority_id": ws_authority, "snapshot_version": 1}

        return FakeClient, fake_wss

    fc_hv, fw_hv = make_client("X-Agent-Monitor-Features", "auth-1", health_vary="")
    monkeypatch.setattr(verifier.httpx, "Client", fc_hv)
    monkeypatch.setattr(verifier, "verify_wss", fw_hv)
    with pytest.raises(RuntimeError, match="Vary: Authorization"):
        verifier.verify_relay("https://monitor.example.com", "tok-1")

    fc, fw = make_client("", "auth-1")
    monkeypatch.setattr(verifier.httpx, "Client", fc)
    monkeypatch.setattr(verifier, "verify_wss", fw)
    with pytest.raises(RuntimeError, match="Vary: X-Agent-Monitor-Features"):
        verifier.verify_relay("https://monitor.example.com", "tok-1")

    fc2, fw2 = make_client("X-Agent-Monitor-Features", "auth-other")
    monkeypatch.setattr(verifier.httpx, "Client", fc2)
    monkeypatch.setattr(verifier, "verify_wss", fw2)
    with pytest.raises(RuntimeError, match="authority_id"):
        verifier.verify_relay("https://monitor.example.com", "tok-1")

    fc_ok, fw_ok = make_client("X-Agent-Monitor-Features", "auth-1")
    monkeypatch.setattr(verifier.httpx, "Client", fc_ok)
    monkeypatch.setattr(verifier, "verify_wss", fw_ok)
    ok_summary = verifier.verify_relay("https://monitor.example.com", "tok-1")
    assert ok_summary["tls_verified"] is True
    assert ok_summary["wss_verified"] is True
    assert ok_summary["ws_verified"] is True


def test_deploy_templates_enforce_security_and_websocket_invariants():
    service = (ROOT / "deploy/relay/agent-monitor-relay.service.template").read_text(encoding="utf-8")
    for required in ("-B -m relay serve", "--host 127.0.0.1", "UMask=0077", "NoNewPrivileges=yes",
                     "PrivateDevices=yes", "ProtectSystem=strict", "ProtectHome=yes",
                     "CapabilityBoundingSet=", "EnvironmentFile=/etc/agent-monitor-relay/relay.env"):
        assert required in service
    assert "--workers" not in service

    nginx = (ROOT / "deploy/relay/nginx-agent-monitor-relay.conf.template").read_text(encoding="utf-8")
    for required in ("location = /ws/v1/stream", "proxy_http_version 1.1;",
                     "proxy_set_header Upgrade $http_upgrade;", "proxy_buffering off;",
                     "proxy_pass http://127.0.0.1:8765;", "client_max_body_size 2m;",
                     "return 301 https://monitor.example.com$request_uri;"):
        assert required in nginx
    assert "monitor.example.com" in nginx

    reqs = (ROOT / "deploy/relay/requirements-relay.txt").read_text(encoding="utf-8")
    assert "websockets>=15.0" in reqs

    dockerfile = (ROOT / "deploy/relay/Dockerfile").read_text(encoding="utf-8")
    for required in ("USER 10001:10001", "HEALTHCHECK", "-B", "-m", "relay", "THIRD_PARTY_NOTICES.md"):
        assert required in dockerfile
    assert "--workers" not in dockerfile

    compose = (ROOT / "deploy/relay/docker-compose.yml").read_text(encoding="utf-8")
    for required in ("read_only: true", "no-new-privileges:true", "127.0.0.1:8765:8765",
                     "AGENT_MONITOR_COLLECTOR_TOKEN_FILE: /run/secrets/collector_token",
                     "AGENT_MONITOR_VIEWER_TOKENS_FILE: /run/secrets/viewer_tokens"):
        assert required in compose


def test_reducer_utc_parser_supports_python310_z_and_variable_fractional_seconds():
    from shared.protocol.reducer import _parse_iso_utc, _utc

    assert _utc("2026-12-05T11:15:35Z").microsecond == 0
    assert _utc("2026-12-05T11:15:35.5Z").microsecond == 500000
    assert _utc("2026-12-05T11:15:35.12Z").microsecond == 120000
    assert _utc("2026-12-05T11:15:35.123Z").microsecond == 123000
    assert _utc("2026-12-05T11:15:35.1234Z").microsecond == 123400
    assert _utc("2026-12-05T11:15:35.12345Z").microsecond == 123450
    assert _utc("2026-12-05T11:15:35.123456Z").microsecond == 123456
    for bad in (
        "2026-02-30T11:15:35Z",
        "2026-12-05T25:00:00Z",
        "2026-12-05T11:15:60Z",
        "2026-12-05T11:15:35Z\n",
        "２０２６-12-05T11:15:35Z",
        "2026-12-05T11:15:35.1234567Z",
        "2026-12-05 11:15:35Z",
        "2026-12-05T11:15:35z",
        "2026-12-05T11:15:35+00:00",
        "2026-12-05T11:15:35+08:00",
        "2026-12-05T11:15:35",
    ):
        with pytest.raises(ValueError):
            _parse_iso_utc(bad)
        with pytest.raises(ValueError):
            _utc(bad)
