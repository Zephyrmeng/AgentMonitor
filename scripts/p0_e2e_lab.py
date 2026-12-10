"""TLS loopback Relay, Collector and simulated viewer used by the P0 end-to-end scenarios."""
import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, suppress
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
from urllib.parse import urlencode

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from collector.outbox import Outbox, now_utc
from collector.sender import Sender, http_transport
from desktop_runtime._diag_redactor import redact_diagnostic_text
from relay import create_app
from shared.protocol import merge_remote_snapshot

ROOT = Path(__file__).resolve().parents[1]
WINDOW = 0.3
CANARY = "private-probe-" + secrets.token_hex(16)
LEAK = re.compile(r"/(?:Users|home|private|tmp|var|Volumes|opt|Applications)/|~/|[A-Za-z]:\\|"
                  r"-----BEGIN [A-Z ]*PRIVATE KEY|Bearer\s+\S+|sk-[A-Za-z0-9_-]{16,}", re.I)


def check(condition, label):
    if not condition:
        raise AssertionError(label)


def check_clean(value, sensitive=()):
    data = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    check(not LEAK.search(data) and all(x not in data for x in (CANARY, *sensitive)),
          "redaction check failed")


def ms(start, end):
    return round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000, 3)


def relay_factory():
    """Uvicorn child entry. The parent passes a bound loopback socket and ephemeral secrets."""
    return create_app(os.environ["P0_DB"], collector_token=os.environ["P0_WRITER"],
                      viewer_tokens=os.environ["P0_READER"], normal_coalesce_seconds=WINDOW,
                      stale_after_seconds=int(os.environ["P0_STALE"]),
                      drain_defer_timeout_seconds=float(os.environ["P0_DEFER"]))


def tls_files(folder):
    cert, key = folder / "cert.pem", folder / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=p0-loopback", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", key, "-out", cert], check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    return cert, key


def authorization(value):
    return {"Authorization": "Bearer " + value}


class _SyncAsyncWs:
    """Keep handshake, reads, and close on one asyncio thread."""

    def __init__(self, url, *, tls, headers):
        self.url, self.tls, self.headers = url, tls, headers
        self._ready = Future()

    async def _session(self):
        async with connect(self.url, ssl=self.tls, additional_headers=self.headers, proxy=None,
                           open_timeout=10, close_timeout=2) as connection:
            close_requested = asyncio.Event()
            self._ready.set_result((asyncio.get_running_loop(), close_requested, connection))
            await close_requested.wait()

    def _run(self):
        try:
            # Close the coroutine even if asyncio.run fails to create its event loop.
            with closing(self._session()) as session:
                asyncio.run(session)
        except BaseException as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
            raise

    @staticmethod
    def _request_close(ready):
        if ready.exception() is None:
            loop, close_requested, _ = ready.result()
            loop.call_soon_threadsafe(close_requested.set)

    def __enter__(self):
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="p0-websocket")
        try:
            self._finished = self._worker.submit(self._run)
            self._loop, _, self._connection = self._ready.result()
        except BaseException:
            # An interrupted caller may leave a handshake in flight.
            self._ready.add_done_callback(self._request_close)
            self._worker.shutdown()
            raise
        return self

    async def _recv(self, timeout):
        receive = asyncio.create_task(self._connection.recv())
        try:
            done, _ = await asyncio.wait((receive,), timeout=timeout)
            if not done:
                raise TimeoutError
            return receive.result()
        finally:
            if not receive.done():
                receive.cancel()
                with suppress(asyncio.CancelledError):
                    await receive

    def recv(self, timeout=None):
        return asyncio.run_coroutine_threadsafe(self._recv(timeout), self._loop).result()

    def __exit__(self, *_):
        try:
            self._request_close(self._ready)
            self._finished.result()
        finally:
            self._worker.shutdown()


class Lab:
    def __init__(self, folder, cert, key, stale, outbox):
        self.folder, self.cert, self.key, self.stale = folder, cert, key, stale
        self.queue = outbox
        self.writer, self.viewer = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.viewer_headers = {**authorization(self.viewer), "X-Agent-Monitor-Features": "display_titles"}
        self.tls = ssl.create_default_context(cafile=str(cert))
        self.port, self.process, self.url = 0, None, None
        self.log_path = folder / "uvicorn.log"
        self.post_started = {}
        self.defer_seconds = 5.0

    def start(self):
        try:
            self._start_relay()
        except Exception as exc:
            diagnostics = self._diagnostics()
            self.stop()
            raise RuntimeError(f"relay startup failed ({type(exc).__name__}), {diagnostics}") from None

    def _start_relay(self):
        # Inherit the bound socket to avoid a race with another concurrent test.
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", self.port))
            self.port = listener.getsockname()[1]
            self.url = f"https://127.0.0.1:{self.port}"
            env = {**os.environ, "P0_WRITER": self.writer, "P0_READER": self.viewer,
                   "P0_DEFER": str(self.defer_seconds), "P0_DB": str(self.folder / "relay.sqlite"), "P0_STALE": str(self.stale)}
            with self.log_path.open("wb") as log:
                self.process = subprocess.Popen(
                    [sys.executable, "-B", "-m", "uvicorn", "scripts.run_p0_e2e:relay_factory",
                     "--factory", "--fd", str(listener.fileno()), "--ssl-certfile", self.cert,
                     "--ssl-keyfile", self.key, "--no-access-log", "--log-level", "info"],
                    cwd=ROOT, pass_fds=(listener.fileno(),), env=env, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT)
        with httpx.Client(verify=self.tls, trust_env=False, timeout=0.5) as probe:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and self.process.poll() is None:
                try:
                    if probe.get(self.url + "/healthz").status_code == 200:
                        return
                except httpx.TransportError:
                    pass
                time.sleep(0.025)
        raise RuntimeError("relay did not become ready")

    def _diagnostics(self):
        process = self.process.poll() if self.process is not None else "not started"
        health = "unavailable"
        if self.url is not None:
            try:
                with httpx.Client(verify=self.tls, trust_env=False, timeout=0.5) as probe:
                    health = f"HTTP {probe.get(self.url + '/healthz').status_code}"
            except httpx.TransportError:
                pass
        try:
            with self.log_path.open("rb") as log:
                size = log.seek(0, os.SEEK_END)
                log.seek(max(0, size - 8192))
                if log.tell():
                    log.readline()  # Discard a potentially partial credential.
                tail = log.read(8192).rpartition(b"\n")[0].decode("utf-8", errors="replace")
        except OSError:
            tail = ""
        for secret in (self.viewer, self.writer, CANARY):
            tail = tail.replace(secret, "[REDACTED]")
        tail = redact_diagnostic_text(tail, extra_paths=(self.folder, ROOT))
        tail = re.sub(r"\bBearer[ \t]+\S+", "[REDACTED]", tail, flags=re.I)
        lines = [line.strip()[:160] for line in tail.splitlines()
                 if line.strip() and "authorization" not in line.casefold()]
        return f"relay poll={process}, /healthz={health}, uvicorn tail=" + (" | ".join(lines[-5:]) or "(empty)")

    def stop(self):
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process = None

    def configure_sender(self, batch_size=64):
        post = http_transport(self.url + "/api/v1/events", self.writer)

        def timed_post(body):
            check_clean(body, (self.writer, self.viewer))
            started = now_utc()
            for event in body.get("events", [body]):
                self.post_started[event["event_id"]] = started
            return post(body)

        self.sender = Sender(self.queue, timed_post, batch_size=batch_size)

    def drain(self):
        while self.queue.peek() is not None:
            check(self.sender.tick(), "sender did not advance FIFO")

    def get(self, path):
        response = self.http.get("/api/v1/" + path)
        response.raise_for_status()
        data = response.json()
        check_clean(data, (self.viewer, self.writer))
        return data

    @contextmanager
    def ws(self, cursor=None, authority_id=None):
        params = {"after_cursor": cursor, "authority_id": authority_id}
        encoded = urlencode({k: v for k, v in params.items() if v is not None})
        query = "?" + encoded if encoded else ""
        connection = _SyncAsyncWs(f"wss://127.0.0.1:{self.port}/ws/v1/stream{query}",
                                  tls=self.tls, headers=self.viewer_headers)
        with ExitStack() as stack:
            try:
                ws = stack.enter_context(connection)
            except (OSError, WebSocketException) as exc:
                raise RuntimeError(
                    f"WebSocket connection failed ({type(exc).__name__}), {self._diagnostics()}"
                ) from None
            yield ws


class Phone:
    def __init__(self, lab):
        self.lab = lab
        self.local = None
        self.alerts = []

    def install(self, snapshot):
        self.local = merge_remote_snapshot(self.local, snapshot, received_at=now_utc())
        return self.local

    def read(self, ws, timeout=5):
        raw = ws.recv(timeout=timeout)
        self.received = now_utc()
        frame = json.loads(raw)
        previous = self.local
        if "snapshot" in frame:
            self.install(frame["snapshot"])
        self.merged = now_utc()
        check_clean(frame, (self.lab.writer, self.lab.viewer))
        if frame["type"] == "critical_update":
            check(self.local is not previous, "critical snapshot could not be installed")
            self.alerts.append(frame["alert_event"]["event_id"])
        return frame

    def refresh(self):
        return self.install(self.lab.get("snapshot"))

    def runs(self):
        return {r["run_id"]: r for r in self.local["runs"]}

    def verify_silent_updates(self, ws):
        """An armed coalescer may flush after a newer HTTP snapshot was installed."""
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                frame = self.read(ws, timeout=WINDOW * 1.4)
            except TimeoutError:
                return
            check(frame["type"] == "snapshot_update" and self.local["summary"]["pending_attention_count"] == 0,
                  "history triggered an alert or reactivated a wait")
        raise AssertionError("normal updates did not settle")


def quiet(ws):
    try:
        ws.recv(timeout=WINDOW * 1.4)
    except TimeoutError:
        return
    raise AssertionError("unexpected additional broadcast")


@contextmanager
def laboratory(stale=90):
    with ExitStack() as stack:
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="agent-monitor-e2e-"))).resolve()
        cert, key = tls_files(folder)
        # Production sender uses the standard library trust store; scope trust to this run.
        stack.enter_context(patch.dict(os.environ, {"SSL_CERT_FILE": str(cert)}))
        queue = stack.enter_context(Outbox(folder / "outbox.sqlite"))
        lab = Lab(folder, cert, key, stale, queue)
        stack.callback(lab.stop)
        lab.start()
        lab.http = stack.enter_context(httpx.Client(base_url=lab.url, verify=lab.tls, trust_env=False,
                                                    headers=lab.viewer_headers))
        lab.configure_sender()
        phone = Phone(lab)
        with lab.ws() as ws:
            phone.read(ws)
            check(lab.sender.tick(), "initial sender heartbeat failed")
            phone.read(ws)
            check(phone.local["link_health"] == "online", "initial heartbeat missing")
        yield lab, phone


def payload(run="sample", **overrides):
    return dict({"source": "codex_cli", "project_id": "project-one", "worktree_id": "tree-one",
                 "task_id": None, "task_id_confirmed": False, "parent_run_id": None, "run_id": run,
                 "session_id": "session-" + run, "turn_id": "turn-1", "request_id": None,
                 "capabilities": {"approval_wait": "supported", "parent_relation": "unknown"}},
                **overrides)


def emit(lab, kind, data):
    event = lab.queue.emit(kind, data)
    check(event is not None, "outbox rejected observation")
    return event
