"""LAN control-v2 HTTP routes plus the control-aware viewer WebSocket stream."""
from __future__ import annotations

import asyncio
import json
import secrets

import anyio
from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from relay.app import ViewerSession, parse_cursor, parse_features, serve_viewer_stream
from relay.stream import RecoveryUnavailable, project_envelope
from shared.protocol.control import FEATURE_CONTROL_V2

from .control_gate import ControlGateError

_PRIVATE = {"Cache-Control": "no-store", "Vary": "Authorization"}
_VIEW = {**_PRIVATE, "Vary": "Authorization, X-Agent-Monitor-Features"}
_MAX_CONTROL_BYTES = 16 * 1024


def _unique_pairs(items):
    result = dict(items)
    if len(items) != len(result):
        raise ValueError("Duplicate JSON key")
    return result


async def _read_control_body(request, max_bytes=_MAX_CONTROL_BYTES):
    async def receive():
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > max_bytes:
                raise ValueError("Control request too large")
            raw.extend(chunk)
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
        if not isinstance(data, dict):
            raise ValueError("Invalid control request")
        return data

    try:
        return await asyncio.wait_for(receive(), timeout=5)
    except (ValueError, UnicodeDecodeError, RecursionError, asyncio.TimeoutError, ClientDisconnect):
        raise HTTPException(400, "Invalid control request", headers=_PRIVATE) from None


async def _await_host_receipt(gate, command: dict) -> dict:
    if command["status"] not in ("reserved", "dispatching"):
        return command
    loop = asyncio.get_running_loop()
    changed = asyncio.Event()
    unsubscribe = gate.subscribe_state_change(lambda: _safe_set(loop, changed))
    deadline = loop.time() + 0.75
    try:
        while True:
            changed.clear()
            record = await asyncio.to_thread(gate.get_command, command["command_id"])
            if record is None:
                return command
            if record["status"] not in ("reserved", "dispatching"):
                return record
            try:
                await asyncio.wait_for(changed.wait(), timeout=max(0, deadline - loop.time()))
            except asyncio.TimeoutError:
                return record
    finally:
        unsubscribe()


def mount_control_lan_routes(app):
    @app.get("/api/v2/control/state")
    async def control_state(request: Request):
        _phone_id, scope = await app.state.lan.require_viewer_with_scope(request)
        gate = getattr(app.state, "control_gate", None)
        if gate is None:
            return JSONResponse({
                "control_enabled": False, "device_scope": scope, "online_controllable_clients": 0,
                "in_resume_grace": False, "pending_actions": [],
            }, headers=_VIEW)
        return JSONResponse(gate.project_state_for_device(scope), headers=_VIEW)

    @app.post("/api/v2/control/commands")
    async def control_command(request: Request):
        body = await _read_control_body(request)
        runtime = app.state.lan

        async def authorized_submit():
            async with runtime.authorization_gate:
                phone_id, scope = await runtime.require_viewer_with_scope_locked(request)
                gate = app.state.control_gate
                if gate is None:
                    raise ControlGateError(403, "CONTROL_DISABLED", "Remote control is unavailable.")
                return await asyncio.to_thread(gate.submit_command, body, phone_id=phone_id, device_scope=scope)

        try:
            # A cancelled HTTP task must not release the lock while its worker is still submitting.
            cmd = await asyncio.shield(authorized_submit())
        except ControlGateError as exc:
            payload = {"error": exc.error_code, "message": exc.message}
            if exc.command is not None:
                payload["command"] = exc.command
            return JSONResponse(payload, status_code=exc.status_code, headers=_PRIVATE)
        return JSONResponse(await _await_host_receipt(app.state.control_gate, cmd), status_code=200, headers=_PRIVATE)

    @app.get("/api/v2/control/commands/{command_id}")
    async def control_command_status(command_id: str, request: Request):
        phone_id, _scope = await app.state.lan.require_viewer_with_scope(request)
        gate = getattr(app.state, "control_gate", None)
        cmd = None if gate is None else await asyncio.to_thread(gate.get_command, command_id)
        if cmd is None or cmd.get("phone_id") != phone_id:
            return JSONResponse({"error": "COMMAND_NOT_FOUND", "message": "Control command not found."},
                                status_code=404, headers=_PRIVATE)
        return JSONResponse(cmd, status_code=200, headers=_PRIVATE)


def _safe_set(loop, event):
    try:
        loop.call_soon_threadsafe(event.set)
    except RuntimeError:
        pass


async def _control_viewer_traffic(ws, runtime, gate, phone_id, frames, queue, changed):
    features = parse_features(ws.headers)
    send_lock = asyncio.Lock()
    first_done = asyncio.Event()

    async def send_frame(frame):
        async with send_lock:
            await ws.send_json(project_envelope(frame, features))

    async def send_control_state():
        cur_scope = await asyncio.to_thread(runtime.pairings.get_phone_scope, phone_id) or "read_only"
        payload = {"type": "control_state", **gate.project_state_for_device(cur_scope)}
        async with send_lock:
            await ws.send_json(payload)

    client_sent_data = False
    async with anyio.create_task_group() as group:
        async def send_v1():
            try:
                for frame in frames:
                    await send_frame(frame)
                    await asyncio.sleep(0)
                await send_control_state()
                first_done.set()
                while (frame := await queue.get()) is not None:
                    await send_frame(frame)
                await ws.close(code=1013)
            except (WebSocketDisconnect, OSError):
                pass
            finally:
                group.cancel_scope.cancel()

        async def send_v2():
            try:
                await first_done.wait()
                while True:
                    await changed.wait()
                    changed.clear()
                    await send_control_state()
            except (WebSocketDisconnect, OSError):
                pass
            finally:
                group.cancel_scope.cancel()

        group.start_soon(send_v1)
        group.start_soon(send_v2)
        try:
            client_sent_data = (await ws.receive())["type"] == "websocket.receive"
        finally:
            group.cancel_scope.cancel()
    return client_sent_data


async def serve_lan_viewer_stream(ws: WebSocket, runtime, control_gate) -> None:
    if "token" in ws.query_params:
        await ws.close(code=1008)
        return
    features = parse_features(ws.headers)
    if FEATURE_CONTROL_V2 not in features or control_gate is None:
        await serve_viewer_stream(ws, authorization_gate=runtime.authorization_gate,
                                  authenticate=lambda: runtime.authenticate(ws.headers))
        return
    param = ws.query_params.get("after_cursor")
    try:
        cursor = parse_cursor(param) if param is not None else None
    except ValueError:
        await ws.close(code=1008)
        return
    state = ws.app.state.relay
    session = ViewerSession()
    queue = client_id = unsub = None
    try:
        async with runtime.authorization_gate:
            phone_id = await runtime.authenticate(ws.headers)
            if phone_id is None:
                await ws.close(code=1008)
                return
            scope = await asyncio.to_thread(runtime.pairings.get_phone_scope, phone_id) or "read_only"
            await ws.accept()
            try:
                frames, queue = await state.subscribe(cursor, ws.query_params.get("authority_id"),
                                                      phone_id=phone_id, session=session)
            except RecoveryUnavailable:
                await ws.close(code=1013)
                return
            client_id = f"ws-{secrets.token_hex(8)}"
            control_gate.register_client(client_id, phone_id, scope)
            changed = asyncio.Event()
            loop = asyncio.get_running_loop()
            unsub = control_gate.subscribe_state_change(lambda: _safe_set(loop, changed))
            session.task = asyncio.create_task(
                _control_viewer_traffic(ws, runtime, control_gate, phone_id, frames, queue, changed)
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
        if unsub is not None:
            unsub()
        if client_id is not None:
            control_gate.unregister_client(client_id)
        try:
            if session.revoked:
                await ws.close(code=1008)
        except (WebSocketDisconnect, OSError, RuntimeError):
            pass
        finally:
            if queue is not None:
                state.unsubscribe(queue)
            session.closed.set()
