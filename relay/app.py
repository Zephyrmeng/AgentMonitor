"""FastAPI transport for the single-authority V1 simulation relay."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict
import json
from math import isfinite
from pathlib import Path
import re
from secrets import compare_digest

from anyio import create_task_group
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from shared.protocol import (
    FEATURE_DISPLAY_TITLES,
    FEATURE_LIVE_TELEMETRY,
    project_snapshot_for_features,
    validate_event,
)

from .store import EventStore
from .stream import RecoveryUnavailable, Relay, legacy_envelope, project_envelope, wire_time

MAX_BATCH_EVENTS = 256
MAX_BODY_BYTES = 2 * 1024 * 1024
FEATURE_HEADER = "X-Agent-Monitor-Features"
_READ_ONLY = {
    "error": "READ_ONLY_V1", "read_only": True, "control_supported": False,
    "message": "V1 is strictly read-only",
}
_HEARTBEAT_FIELDS = {"event_id", "producer_id", "producer_epoch", "seq", "observed_at", "is_replay"}


def parse_features(headers) -> frozenset[str]:
    return frozenset(
        token.strip().lower()
        for value in headers.getlist(FEATURE_HEADER)
        for token in value.split(",")
        if token.strip()
    )


def wants_display_titles(headers):
    return FEATURE_DISPLAY_TITLES in parse_features(headers)


def wants_live_telemetry(headers):
    return FEATURE_LIVE_TELEMETRY in parse_features(headers)


def bearer(header: str | None) -> str | None:
    if header:
        scheme, _, token = header.partition(" ")
        if scheme.lower() == "bearer" and token and not any(c.isspace() for c in token):
            return token
    return None


def parse_cursor(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,19}", value) or int(value) > 2**63 - 1:
        raise ValueError("Invalid cursor")
    return int(value)


async def read_events(request: Request, *, heartbeat=False) -> tuple[list[dict], bool]:
    raw = bytearray()
    async for chunk in request.stream():
        if len(chunk) > MAX_BODY_BYTES - len(raw):
            raise HTTPException(413, "V1 observation body too large")
        raw.extend(chunk)
    try:
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError
        if heartbeat:
            if set(body) <= _HEARTBEAT_FIELDS:
                body = {**body, "protocol_version": 1, "event_type": "collector.heartbeat",
                        "payload": {"status": "alive"}}
            if body.get("event_type") != "collector.heartbeat":
                raise ValueError
        drain_more = False
        if not heartbeat and "events" in body:
            drain_more = body.get("drain_more", False)
            if type(drain_more) is not bool or body.keys() - {"events", "drain_more"}:
                raise ValueError
            events = body["events"]
            if not isinstance(events, list) or not 1 <= len(events) <= MAX_BATCH_EVENTS:
                raise ValueError
        else:
            events = [body]
        for event in events:
            validate_event(event)
    except (ValueError, RecursionError):
        raise HTTPException(422, "Invalid V1 observation") from None
    return events, drain_more


def create_app(
    db_path: str | Path = "relay/agent-monitor.sqlite", *,
    collector_token: str, viewer_tokens: str | tuple[str, ...] | list[str] | set[str],
    drain_defer_timeout_seconds: float = 5.0,
    normal_coalesce_seconds: float = 10.0, stale_after_seconds: int = 90,
) -> FastAPI:
    viewers = (viewer_tokens,) if isinstance(viewer_tokens, str) else tuple(viewer_tokens)
    if not viewers or collector_token in viewers or any(
        not token or any(c.isspace() for c in token) for token in (collector_token, *viewers)
    ):
        raise ValueError("Configure distinct, non-empty collector and viewer tokens")
    if not isfinite(normal_coalesce_seconds) or normal_coalesce_seconds < 0:
        raise ValueError("Invalid coalesce window")
    if not isfinite(drain_defer_timeout_seconds) or drain_defer_timeout_seconds <= 0:
        raise ValueError("Invalid drain defer timeout")
    if type(stale_after_seconds) is not int or stale_after_seconds < 0:
        raise ValueError("Invalid heartbeat threshold")
    collector_key = collector_token.encode()
    viewer_keys = tuple(token.encode() for token in viewers)

    def role(token: str | None) -> str | None:
        if token is None:
            return None
        key = token.encode()
        if compare_digest(key, collector_key):
            return "collector"
        if any(compare_digest(key, viewer) for viewer in viewer_keys):
            return "viewer"
        return None

    def require(request: Request, *, write=False):
        actual = role(bearer(request.headers.get("authorization")))
        if actual is None:
            raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": "Bearer"})
        if write and actual != "collector":
            raise HTTPException(403, "Collector credential required")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store = EventStore(db_path)
        try:
            state = Relay(store, normal_seconds=normal_coalesce_seconds, stale_seconds=stale_after_seconds,
                          drain_defer_timeout_seconds=drain_defer_timeout_seconds)
            app.state.relay = state
            try:
                yield
            finally:
                await state.close()
        finally:
            store.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RecoveryUnavailable)
    async def unavailable(request: Request, exc: RecoveryUnavailable):
        return JSONResponse(
            {"status": "unavailable"},
            status_code=503,
            headers={"Cache-Control": "no-store", "Vary": "Authorization"},
        )

    @app.post("/api/v1/events")
    @app.post("/api/v1/heartbeat")
    async def ingest(request: Request):
        require(request, write=True)
        received_at = wire_time()
        events, drain_more = await read_events(request, heartbeat=request.url.path.endswith("/heartbeat"))
        results = await request.app.state.relay.ingest(events, received_at, drain_more=drain_more)
        return {"results": [asdict(result) for result in results]}

    @app.get("/api/v1/snapshot")
    async def snapshot(request: Request, response: Response):
        require(request)
        response.headers["Vary"] = FEATURE_HEADER
        view = await request.app.state.relay.snapshot()
        return project_snapshot_for_features(view, parse_features(request.headers))

    @app.get("/api/v1/events")
    async def events(request: Request, response: Response):
        require(request)
        response.headers["Vary"] = FEATURE_HEADER
        return await read_history(request)

    @app.post("/api/v1/commands")
    async def commands(request: Request):
        require(request)
        return JSONResponse(_READ_ONLY, status_code=403)

    @app.get("/healthz")
    async def health(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Authorization"
        # Evaluate relay readiness first so RecoveryUnavailable surfaces 503 to anonymous probes too.
        data = await request.app.state.relay.health()
        if role(bearer(request.headers.get("authorization"))) is None:
            return {"status": "ok", "read_only": True}
        return data

    @app.websocket("/ws/v1/stream")
    async def stream(ws: WebSocket):
        if "token" in ws.query_params or role(bearer(ws.headers.get("authorization"))) != "viewer":
            await ws.close(code=1008)
            return
        param = ws.query_params.get("after_cursor")
        try:
            cursor = parse_cursor(param) if param is not None else None
        except ValueError:
            await ws.close(code=1008)
            return

        state = ws.app.state.relay
        await ws.accept()
        try:
            frames, queue = await state.subscribe(cursor, ws.query_params.get("authority_id"))
        except RecoveryUnavailable:
            await ws.close(code=1013)
            return
        try:
            if await _viewer_traffic(ws, frames, queue):
                await ws.close(code=1008)
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            state.unsubscribe(queue)

    return app


async def read_history(request: Request):
    try:
        cursor = parse_cursor(request.query_params.get("after_cursor", "0"))
        limit = parse_cursor(request.query_params.get("limit", "100"))
        tail = request.query_params.get("tail", "false").lower()
        if not 1 <= limit <= 200 or tail not in ("true", "false", "1", "0"):
            raise ValueError
        tail = tail in ("true", "1")
        if tail and cursor:
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Invalid pagination parameters") from None
    page = await request.app.state.relay.history(cursor, limit, tail, request.query_params.get("authority_id"))
    return project_envelope(page, parse_features(request.headers))


class ViewerSession:
    def __init__(self):
        self.task = None
        self.revoked = False
        self.closed = asyncio.Event()

    def begin_revocation(self):
        self.revoked = True
        self.task.cancel()


async def _viewer_traffic(ws, frames, queue, *, revocable=False):
    client_sent_data = False
    async with create_task_group() as group:
        async def send():
            try:
                await send_frames(ws, frames, queue, cooperative_replay=revocable)
            except (WebSocketDisconnect, OSError):
                pass
            finally:
                group.cancel_scope.cancel()

        group.start_soon(send)
        client_sent_data = (await ws.receive())["type"] == "websocket.receive"
        group.cancel_scope.cancel()
    return client_sent_data


async def serve_viewer_stream(ws: WebSocket, *, authorization_gate, authenticate):
    """Register LAN sessions while holding the same gate used to revoke them."""
    param = ws.query_params.get("after_cursor")
    try:
        cursor = parse_cursor(param) if param is not None else None
    except ValueError:
        await ws.close(code=1008)
        return
    state = ws.app.state.relay
    session = ViewerSession()
    queue = None
    try:
        async with authorization_gate:
            phone_id = await authenticate()
            if phone_id is None:
                await ws.close(code=1008)
                return
            await ws.accept()
            try:
                frames, queue = await state.subscribe(cursor, ws.query_params.get("authority_id"),
                                                      phone_id=phone_id, session=session)
            except RecoveryUnavailable:
                await ws.close(code=1013)
                return
            session.task = asyncio.create_task(
                _viewer_traffic(ws, frames, queue, revocable=True)
            )
        try:
            client_sent_data = await session.task
        except asyncio.CancelledError:
            if not session.revoked:
                raise
        else:
            if client_sent_data and not session.revoked:
                await ws.close(code=1008)
    except (WebSocketDisconnect, OSError):
        pass
    finally:
        try:
            if session.revoked:
                await ws.close(code=1008)
        except (WebSocketDisconnect, OSError, RuntimeError):
            pass
        finally:
            if queue is not None:
                state.unsubscribe(queue)
            session.closed.set()


async def send_frames(ws: WebSocket, initial, queue: asyncio.Queue, *, cooperative_replay=False):
    features = parse_features(ws.headers)
    for frame in initial:
        await ws.send_json(project_envelope(frame, features))
        if cooperative_replay:
            await asyncio.sleep(0)
    while (frame := await queue.get()) is not None:
        await ws.send_json(project_envelope(frame, features))
    await ws.close(code=1013)
