"""TLS-only LAN transport. Local observations enter through an in-process API."""
import asyncio
from contextlib import asynccontextmanager, nullcontext
import errno
import ipaddress
import json
from pathlib import Path
import socket
import time

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect
import uvicorn

from platform_adapters.network import select_preferred_interface
from relay.app import _READ_ONLY, bearer, parse_features, read_history
from relay.store import EventStore
from relay.stream import RecoveryUnavailable, Relay, wire_time
from shared.protocol import project_snapshot_for_features, validate_event
from ._control_lan_routes import mount_control_lan_routes, serve_lan_viewer_stream
from .pairing_store import PairingForbidden, PairingRateLimited, PairingStore

_PRIVATE = {"Cache-Control": "no-store", "Vary": "Authorization"}
_VIEW = {**_PRIVATE, "Vary": "Authorization, X-Agent-Monitor-Features"}
_PAIRING_LIMIT = 1024


def _unique_object(items):
    result = dict(items)
    if len(items) != len(result):
        raise ValueError("Duplicate JSON key")
    return result


async def _pairing_body(request):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > _PAIRING_LIMIT:
            raise ValueError("Pairing request too large")
        raw.extend(chunk)
    body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(body, dict):
        raise ValueError("Invalid pairing request")
    keys = set(body)
    if keys not in ({"device_id", "secret"}, {"device_id", "secret", "device_name"}):
        raise ValueError("Invalid pairing request")
    return {
        "device_id": body["device_id"],
        "secret": body["secret"],
        "device_name": body["device_name"] if "device_name" in body else "Android Phone",
    }


class LanRuntime:
    def __init__(self, relay, pairings, control_gate=None):
        self.relay = relay
        self.pairings = pairings
        self.control_gate = control_gate
        self.authorization_gate = asyncio.Lock()

    async def ingest_local_events(self, events, *, drain_more=False):
        if type(drain_more) is not bool or not isinstance(events, (list, tuple)) or not 1 <= len(events) <= 256:
            raise ValueError("Invalid local event batch")
        for event in events:
            validate_event(event)
        return await self.relay.ingest(events, wire_time(), drain_more=drain_more)

    async def authenticate(self, headers):
        return await asyncio.to_thread(self.pairings.authenticate_viewer, bearer(headers.get("authorization")))

    async def revoke_phone(self, phone_id):
        # Keep the transaction and stream cutoff together even if the IPC caller disconnects.
        async def revoke():
            async with self.authorization_gate:
                await asyncio.to_thread(self.pairings.revoke_phone, phone_id)
                if self.control_gate is not None:
                    self.control_gate.revoke_phone(phone_id)
                targets = await self.relay.begin_phone_revocation(phone_id)
            return await self.relay.finish_phone_revocation(targets)
        return await asyncio.shield(revoke())

    async def require_viewer(self, request):
        async with self.authorization_gate:
            if await self.authenticate(request.headers) is None:
                raise HTTPException(401, "Unauthorized", headers={**_PRIVATE, "WWW-Authenticate": "Bearer"})

    async def require_viewer_with_scope(self, request):
        async with self.authorization_gate:
            return await self.require_viewer_with_scope_locked(request)

    async def require_viewer_with_scope_locked(self, request):
        """Caller holds authorization_gate through any operation authorized by this scope."""
        phone_id = await self.authenticate(request.headers)
        if phone_id is None:
            raise HTTPException(401, "Unauthorized", headers={**_PRIVATE, "WWW-Authenticate": "Bearer"})
        scope = await asyncio.to_thread(self.pairings.get_phone_scope, phone_id)
        if scope is None:
            raise HTTPException(401, "Unauthorized", headers={**_PRIVATE, "WWW-Authenticate": "Bearer"})
        return phone_id, scope

    async def update_phone_scope(self, phone_id, scope):
        async def update():
            async with self.authorization_gate:
                updated = await asyncio.to_thread(self.pairings.update_phone_scope, phone_id, scope)
                if updated and self.control_gate is not None:
                    self.control_gate.update_phone_scope(phone_id, scope)
                return updated

        return await asyncio.shield(update())


def create_lan_app(db_path, pairing_store=None, *, device_id=None, normal_coalesce_seconds=10.0,
                   stale_after_seconds=90, control_gate=None):
    if str(db_path) == ":memory:" and pairing_store is None:
        raise ValueError("An in-memory relay requires an explicit pairing store")
    if pairing_store is not None and device_id is not None:
        pairing_store.bind_device(device_id)
    @asynccontextmanager
    async def lifespan(app):
        store = EventStore(db_path)
        try:
            pairings = pairing_store
            if pairings is None:
                bound = device_id or getattr(app.state, "bound_device_id", None)
                pairings = PairingStore(Path(db_path).with_name(Path(db_path).name + ".pairings.sqlite"),
                                        device_id=bound)
            elif getattr(app.state, "bound_device_id", None) is not None and pairings.device_id is None:
                pairings.bind_device(app.state.bound_device_id)
            relay = Relay(store, normal_seconds=normal_coalesce_seconds, stale_seconds=stale_after_seconds)
            app.state.relay = relay
            app.state.control_gate = control_gate
            app.state.lan = LanRuntime(relay, pairings, control_gate=control_gate)
            try:
                yield
            finally:
                await relay.close()
        finally:
            store.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    @app.exception_handler(RecoveryUnavailable)
    async def unavailable(request, exc):
        return JSONResponse({"status": "unavailable"}, status_code=503, headers=_PRIVATE)

    @app.get("/healthz")
    async def health():
        await app.state.relay.health()
        return JSONResponse({"status": "ok", "read_only": True}, headers=_PRIVATE)

    @app.get("/api/v1/lan/ping")
    async def lan_ping():
        bound_id = app.state.lan.pairings.device_id or getattr(app.state, "bound_device_id", None)
        return JSONResponse({"ok": True, "device_id": bound_id}, headers=_PRIVATE)

    @app.post("/api/v1/pair/redeem")
    async def redeem(request: Request):
        pairings = app.state.lan.pairings
        peer = request.client.host if request.client else ""
        try:
            await asyncio.to_thread(pairings.check_rate_limit, peer)
            body = await asyncio.wait_for(_pairing_body(request), timeout=5)
            credential = await asyncio.to_thread(
                pairings._consume_offer, body["secret"], body["device_name"], device_id=body["device_id"]
            )
        except PairingRateLimited as exc:
            raise HTTPException(429, "Pairing rate limit exceeded",
                                headers={**_PRIVATE, "Retry-After": str(exc.retry_after)}) from None
        except PairingForbidden:
            raise HTTPException(403, "Pairing offer unavailable", headers=_PRIVATE) from None
        except (ValueError, RecursionError, ClientDisconnect, asyncio.TimeoutError):
            raise HTTPException(400, "Invalid pairing request", headers=_PRIVATE) from None
        return JSONResponse({"phone_id": credential.phone_id, "viewer_token": credential.viewer_token},
                            status_code=201, headers=_PRIVATE)

    @app.get("/api/v1/snapshot")
    async def snapshot(request: Request):
        await app.state.lan.require_viewer(request)
        view = await app.state.relay.snapshot()
        return JSONResponse(project_snapshot_for_features(view, parse_features(request.headers)), headers=_VIEW)

    @app.get("/api/v1/events")
    async def history(request: Request):
        await app.state.lan.require_viewer(request)
        return JSONResponse(await read_history(request), headers=_VIEW)

    @app.post("/api/v1/commands")
    async def commands(request: Request):
        await app.state.lan.require_viewer(request)
        return JSONResponse(_READ_ONLY, status_code=403, headers=_PRIVATE)

    @app.websocket("/ws/v1/stream")
    async def stream(ws: WebSocket):
        await serve_lan_viewer_stream(ws, app.state.lan, app.state.control_gate)

    mount_control_lan_routes(app)

    return app


def bind_listener(host, port=8765, *, allow_fallback=True):
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    listener = socket.socket(family, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        elif hasattr(socket, "SO_REUSEADDR"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        try:
            listener.bind((host, port))
        except OSError as exc:
            # Windows can report WSAEACCES when another socket bound with exclusive access.
            address_in_use = exc.errno in (errno.EADDRINUSE, 10048) or (
                hasattr(socket, "SO_EXCLUSIVEADDRUSE") and getattr(exc, "winerror", None) == 10013
            )
            if not allow_fallback or port != 8765 or not address_in_use:
                raise
            listener.bind((host, 0))
        listener.listen(socket.SOMAXCONN)
        listener.setblocking(False)
        return listener
    except BaseException:
        listener.close()
        raise


class _TLSConfig(uvicorn.Config):
    @property
    def is_ssl(self):
        return getattr(self, "ssl", None) is not None or super().is_ssl


class _EmbeddedServer(uvicorn.Server):
    # Uvicorn owns the listener, while the desktop owns process signals.
    def capture_signals(self):
        return nullcontext()


class LanServer:
    def __init__(self, app, identity, *, host=None, port=8765, alias="AgentMonitor", advertise=True):
        self.app, self.identity = app, identity
        app.state.bound_device_id = identity.device_id
        self.host, self.preferred_port = host, port
        self.alias, self.advertise = alias, advertise
        self.port = None
        self.bound_host = None
        self.extra_bound_hosts = ()
        self._server = self._task = self._advertiser = self._identity_lease = None
        self._lifecycle = asyncio.Lock()
        self.discovery_error = None

    async def _serialized(self, operation, *args):
        async def run():
            async with self._lifecycle:
                return await operation(*args)
        task = asyncio.create_task(run())
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Let the in-progress lifecycle operation settle before handing control back.
            await asyncio.gather(task, return_exceptions=True)
            raise

    async def start(self):
        return await self._serialized(self._start)

    async def _start(self):
        if self._task is not None:
            raise RuntimeError("LAN listener already started")
        from .identity import identity_session_lock
        self._identity_lease = identity_session_lock(self.identity._data_dir).acquire()
        try:
            await self._start_listener()
        except BaseException:
            await self._stop()
            raise
        return self

    async def _start_listener(self):
        self.discovery_error = None
        interface = select_preferred_interface() if self.host is None else None
        host = self.host if self.host is not None else interface.bind_host if interface else None
        if not host or not host.strip():
            raise RuntimeError("No suitable active LAN interface")
        try:
            if ipaddress.ip_address(host.split("%", 1)[0]).is_unspecified:
                raise ValueError("Bind the LAN listener to a concrete address")
        except ValueError as exc:
            if "concrete address" in str(exc):
                raise
        config = _TLSConfig(self.app, workers=1, access_log=False, proxy_headers=False, lifespan="on",
                            log_config=None, timeout_graceful_shutdown=2, ws_max_size=1024)
        config.load()
        config.ssl = self.identity.ssl_context()
        server = _EmbeddedServer(config)
        listener = bind_listener(host, self.preferred_port)
        sockets = [listener]
        extra_hosts = []
        try:
            port = listener.getsockname()[1]
            is_loopback = False
            try:
                is_loopback = ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
            except ValueError:
                is_loopback = host.lower() == "localhost"
            if not is_loopback:
                from ._tailscale import list_physical_rfc1918_ips, list_tailscale_interface_ips
                cand_ips = list_tailscale_interface_ips() + (list_physical_rfc1918_ips() if self.host is None else [])
                for extra_ip in cand_ips:
                    if extra_ip == host or extra_ip in extra_hosts:
                        continue
                    try:
                        extra_sock = bind_listener(extra_ip, port, allow_fallback=False)
                        sockets.append(extra_sock)
                        extra_hosts.append(extra_ip)
                    except OSError:
                        continue
        except BaseException:
            for sock in sockets:
                sock.close()
            raise

        async def serve():
            try:
                await server.serve(sockets=sockets)
            except SystemExit as exc:
                raise RuntimeError("LAN listener startup failed") from exc
            finally:
                for sock in sockets:
                    sock.close()

        self._server = server
        self._task = asyncio.create_task(serve())
        deadline = time.monotonic() + 5
        while not server.started:
            if self._task.done():
                await self._task
                raise RuntimeError("LAN listener stopped during startup")
            if time.monotonic() >= deadline:
                raise TimeoutError("LAN listener startup timed out")
            await asyncio.sleep(0.01)
        self.bound_host, self.port, self.extra_bound_hosts = host, port, tuple(extra_hosts)
        if self.advertise:
            from .mdns import LanAdvertiser
            try:
                self._advertiser = LanAdvertiser(self.identity.device_id, self.alias, self.identity.fp)
                await asyncio.to_thread(self._advertiser.publish, host, port, tls_bound=server.started)
            except Exception:
                self.discovery_error = "mDNS publication unavailable"

    async def stop(self):
        return await self._serialized(self._stop)

    async def _stop(self):
        task, self._task = self._task, None
        try:
            try:
                if self._advertiser is not None:
                    await asyncio.to_thread(self._advertiser.stop)
            finally:
                if task is not None:
                    self._server.should_exit = True
                    await task
        finally:
            self._advertiser = self._server = self.port = self.bound_host = None
            self.extra_bound_hosts = ()
            if self._identity_lease is not None:
                self._identity_lease.release()
                self._identity_lease = None

    async def rebind(self, host):
        async def update():
            await self._stop()
            self.host = host
            return await self._start()
        return await self._serialized(update)

    async def reset_identity(self):
        async def rotate():
            from .identity import reset_identity
            pairs = self.app.state.lan.pairings
            previous = self.identity
            await self._stop()
            self.identity = await asyncio.to_thread(reset_identity, previous._data_dir, pairs,
                                                    secret_store=previous._secrets)
            await self._start()
            return self.identity
        return await self._serialized(rotate)

    async def ingest_local_events(self, events, *, drain_more=False):
        if self.port is None or self._task is None or self._task.done():
            raise RuntimeError("LAN listener inactive")
        return await self.app.state.lan.ingest_local_events(events, drain_more=drain_more)

    async def revoke_phone(self, phone_id):
        return await self.app.state.lan.revoke_phone(phone_id)

    async def update_phone_scope(self, phone_id, scope):
        return await self.app.state.lan.update_phone_scope(phone_id, scope)
