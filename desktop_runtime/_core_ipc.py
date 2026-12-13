"""Frozen local GUI IPC routes. The LAN app never imports these routes."""
import asyncio
from datetime import datetime, timezone
from functools import partial
import json
import secrets

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from ._agent_opt_out import is_source_opted_out
from ._core_v12_ops import (
    core_diagnostics_summary, core_run_doctor, core_run_doctor_probe, snapshot_core_for_doctor,
)
from ._hook_ipc_fallback import HookRouteChanged, ingest_raw_hook_record, ingest_sandbox_hook_payload
from .diagnostics import check_github_updates, export_sanitized_bundle
from .pairing_uri import valid_name
from .profiles import _json_object


class IPCError(Exception):
    def __init__(self, status, code, message, action, retryable):
        super().__init__(message)
        self.status = status
        self.body = {"code": code, "message": message, "action": action, "retryable": retryable}


_REMOTE_FIELDS = {"viewer_token": str, "label": str, "test_only": bool}
_SETTINGS_FIELDS = {
    "autostart": bool, "theme": str, "display_name": str,
    "online_quota_enabled": bool, "online_quota_sources": list,
    "online_quota_interval_s": int, "claude_statusline_bridge_enabled": bool,
    "kimi_quota_api_key": str, "clear_kimi_quota_api_key": bool,
    "onboarding_collapsed": bool, "initial_onboarding_done": bool,
}
_HOOK_ALLOWED_PATHS = frozenset({
    "/ipc/v1/hooks/raw",
    "/ipc/v1/hooks/ingest",
    "/ipc/v2/hook-gate/admit",
    "/ipc/v2/hook-gate/wait",
    "/ipc/v2/hook-gate/confirm",
    "/ipc/v2/hook-gate/renew",
    "/ipc/v2/hook-gate/resolve",
})


def _matches(value, kind):
    """Type check supporting single types and tuples; `bool` never matches `int`/`float`."""
    if isinstance(kind, tuple):
        return type(value) in kind
    return type(value) is kind


async def _body(request, required=None, optional=None, *, max_bytes=16 * 1024):
    required = required or {}
    fields = {**required, **(optional or {})}

    async def receive():
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > max_bytes:
                raise IPCError(413, "body_too_large", "The request body is too large.",
                               "Reduce the size of the request.", False)
            raw.extend(chunk)
        data = json.loads(raw, object_pairs_hook=_json_object) if raw else {}
        if (not isinstance(data, dict) or required.keys() - data.keys()
                or any(key not in fields or (not _matches(value, fields[key]) and
                       (value is not None or key in required)) for key, value in data.items())):
            raise ValueError("Invalid IPC input")
        return {key: value for key, value in data.items() if value is not None}

    try:
        return await asyncio.wait_for(receive(), timeout=5)
    except (ValueError, RecursionError, asyncio.TimeoutError):
        raise IPCError(400, "invalid_request", "The request body is invalid.",
                       "Check the settings and retry.", False) from None


def _error(error):
    return JSONResponse(error.body, status_code=error.status, headers={"Cache-Control": "no-store"})


def create_ipc_app(core, port, bearer, *, hook_bearer=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    host = f"127.0.0.1:{port}".encode("ascii")
    authorization = f"Bearer {bearer}".encode("ascii")
    hook_authorization = f"Bearer {hook_bearer}".encode("ascii") if hook_bearer else None
    path = "/ipc/v1"

    @app.middleware("http")
    async def authenticate(request, call_next):
        raw = request.scope["headers"]
        if [value for name, value in raw if name == b"host"] != [host] or any(
            name == b"origin" for name, _ in raw
        ):
            return _error(IPCError(403, "ipc_forbidden", "This request is forbidden on the local IPC listener.",
                                   "Use the desktop application's local connection.", False))
        supplied = [value for name, value in raw if name == b"authorization"]
        if len(supplied) == 1 and secrets.compare_digest(supplied[0], authorization):
            caller_role = "gui"
        elif (len(supplied) == 1 and hook_authorization is not None
              and secrets.compare_digest(supplied[0], hook_authorization)):
            caller_role = "hook"
        else:
            return _error(IPCError(401, "ipc_unauthorized", "The local IPC credential is missing or invalid.",
                                   "Reload the current desktop runtime connection.", True))
        if caller_role == "hook" and request.url.path not in _HOOK_ALLOWED_PATHS:
            return _error(IPCError(403, "ipc_scope_forbidden",
                                   "This local IPC route requires the desktop GUI credential.",
                                   "Use the desktop GUI bearer token.", False))
        try:
            response = await call_next(request)
        except IPCError as exc:
            return _error(exc)
        except ValueError:
            return _error(IPCError(400, "invalid_request", "The requested settings or identifiers are invalid.",
                                   "Review the input or refresh desktop state.", False))
        except Exception:
            return _error(IPCError(500, "operation_failed", "The desktop operation failed.",
                                   "Check local permissions and storage, then retry.", True))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(HTTPException)
    async def route_error(request, exc):
        message = "This local IPC route or method is unavailable."
        return _error(IPCError(exc.status_code, "ipc_route_unavailable", message, "Check the IPC route.", False))

    async def locked(operation, *args, **kwargs):
        async with core.gate:
            if core.shutdown_requested.is_set():
                raise IPCError(503, "shutting_down", "The desktop core is shutting down.",
                               "Reconnect after Agent Monitor restarts.", True)
            if asyncio.iscoroutinefunction(operation):
                return await operation(*args, **kwargs)
            return await asyncio.to_thread(partial(operation, *args, **kwargs))

    @app.get(path + "/status")
    async def status():
        return await locked(core.status)

    @app.post(path + "/board/dismiss-failed")
    async def dismiss_failed(request: Request):
        data = await _body(request, optional={"run_ids": list})
        run_ids = data.get("run_ids")
        if run_ids is not None and any(type(item) is not str or not item.strip() for item in run_ids):
            raise ValueError("Invalid run_ids.")
        return await locked(core.dismiss_failed_runs, run_ids)

    @app.post(path + "/monitoring/start")
    async def start():
        return await locked(core.monitor_start)

    @app.post(path + "/monitoring/stop")
    async def stop():
        return await locked(core.monitor_stop)

    @app.post(path + "/shutdown")
    async def shutdown():
        return await locked(core.shutdown)

    @app.get(path + "/agents")
    async def agents():
        return {"agents": await locked(core.list_agents)}

    @app.post(path + "/agents/enable-all")
    async def enable_all():
        return await locked(core.enable_all_agents)

    @app.get(path + "/agents/health")
    async def agents_health():
        return await locked(core.hook_health)

    @app.post(path + "/agents/{agent_id}/{action}")
    async def agent_action(agent_id: str, action: str):
        if action not in ("enable", "check", "repair", "disable"):
            raise IPCError(404, "agent_action_unknown", "Unknown agent action.", "Check the action name.", False)
        return await locked(core.agent_action, agent_id, action)

    @app.get(path + "/phones")
    async def phones():
        return await locked(core.phones)

    @app.post(path + "/pair/start")
    async def pair_start(request: Request):
        data = await _body(request, optional={"initial_scope": str})
        if "initial_scope" in data:
            return await locked(core.create_offer, initial_scope=data["initial_scope"])
        return await locked(core.create_offer)

    @app.post(path + "/pair/cancel")
    async def pair_cancel():
        return await locked(core.cancel_offer)

    @app.post(path + "/phones/{phone_id}/revoke")
    async def revoke_phone(phone_id: str):
        return await locked(core.revoke_phone, phone_id)

    @app.get(path + "/network/interfaces")
    async def interfaces():
        return await locked(core.interfaces)

    @app.post(path + "/network/interface")
    async def select_interface(request: Request):
        data = await _body(request, {"ip": str})
        return await locked(core.set_interface, data["ip"])

    @app.get(path + "/profiles")
    async def profiles():
        return await locked(core.profiles)

    @app.post(path + "/profiles/switch")
    async def switch_profile(request: Request):
        data = await _body(request, {"profile_id": str})
        return await locked(core.switch_profile, data["profile_id"])

    @app.post(path + "/profiles/remote")
    async def remote(request: Request):
        data = await _body(request, {"endpoint": str, "write_token": str}, _REMOTE_FIELDS)
        return await locked(core.remote_profile, **data)

    @app.post(path + "/profiles/{profile_id}/delete")
    async def delete_profile(profile_id: str):
        return await locked(core.delete_profile, profile_id)

    @app.post(path + "/profiles/{profile_id}/remote-qr")
    async def remote_qr(profile_id: str):
        return await locked(core.remote_qr, profile_id)

    @app.get(path + "/settings")
    async def settings():
        return await locked(core.public_settings)

    @app.post(path + "/settings")
    async def save_settings(request: Request):
        data = await _body(request, optional=_SETTINGS_FIELDS)
        if (data.get("theme", "system") not in ("system", "light", "dark")
                or "display_name" in data and not valid_name(data["display_name"])):
            raise ValueError("Invalid desktop settings.")
        return await locked(core.update_settings, data)

    @app.get(path + "/doctor")
    async def doctor(verbose: bool = False):
        ctx = await locked(snapshot_core_for_doctor, core)
        return await asyncio.to_thread(core_run_doctor, ctx, verbose=bool(verbose))

    @app.post(path + "/doctor/probe")
    async def doctor_probe():
        ctx = await locked(snapshot_core_for_doctor, core)
        return await asyncio.to_thread(core_run_doctor_probe, ctx)

    @app.get(path + "/diagnostics/summary")
    async def diagnostics_summary():
        ctx = await locked(snapshot_core_for_doctor, core)
        return await asyncio.to_thread(core_diagnostics_summary, ctx)

    @app.post(path + "/diagnostics/export")
    async def export():
        def write():
            directory = core.data_dir / "diagnostics"
            directory.mkdir(mode=0o700, exist_ok=True)
            name = datetime.now(timezone.utc).strftime("agent-monitor-%Y%m%dT%H%M%S.%fZ.zip")
            exported = export_sanitized_bundle(core.data_dir, directory / name, core.status(), core=core)
            return {"path": str(exported), "redacted": True}
        return await locked(write)

    @app.post(path + "/uninstall-cleanup")
    async def cleanup():
        async def uninstall():
            await core.monitor_stop()

            def remove():
                owned = {item["id"] for item in core.agents.detect_all() if item["can_disable"]}
                results = core.agents.cleanup_all()
                removed = [agent for agent in results if agent in owned and results[agent]["status"] != "error"]
                try:
                    core.disable_claude_statusline_bridge()
                except Exception:
                    failures = [agent for agent, item in results.items() if item["status"] == "error"]
                    failures.append("claude_statusline")
                    raise IPCError(409, "cleanup_conflict", "Some Agent Monitor hooks need manual review.",
                                   "Check the agent page for conflicts, then retry cleanup.", True) from None
                was_enabled = core.autostart.is_enabled()
                if was_enabled:
                    core.autostart.disable()
                failures = [agent for agent, item in results.items() if item["status"] == "error"]
                if failures:
                    raise IPCError(409, "cleanup_conflict", "Some Agent Monitor hooks need manual review.",
                                   "Check the agent page for conflicts, then retry cleanup.", True)
                return {"removed_agents": removed,
                        "autostart_removed": was_enabled and not core.autostart.is_enabled(),
                        "preserved_data": True}
            return await asyncio.to_thread(remove)
        return await locked(uninstall)

    @app.get(path + "/updates/check")
    async def updates():
        return await asyncio.to_thread(check_github_updates)

    @app.post(path + "/hooks/ingest")
    async def hooks_ingest(request: Request):
        data = await _body(
            request, {"events": list, "profile_id": str, "generation": int, "launch_id": str},
            {"hook_sessions": list, "hook_wait_hints": dict, "hook_host_leases": dict, "hook_swarm_settled": dict},
            max_bytes=64 * 1024,
        )
        try:
            result = await locked(ingest_sandbox_hook_payload, core, data)
        except HookRouteChanged:
            raise IPCError(409, "hook_route_changed", "The collecting profile or route generation changed.",
                           "Discard this stale hook submission.", False) from None
        if result["accepted"] < len(data["events"]):  # Terminal batches also count core-generated settlements.
            raise IPCError(503, "hook_queue_full", "The hook queue could not accept the full batch.",
                           "Allow the current batch to drain.", True)
        return result

    @app.post(path + "/hooks/raw")
    async def hooks_raw(request: Request):
        data = await _body(request, {"source": str, "record": dict}, max_bytes=64 * 1024)
        return await locked(ingest_raw_hook_record, core, data)

    @app.post(path + "/control/toggle")
    async def control_toggle(request: Request):
        data = await _body(request, {"enabled": bool}, {"reason": str})
        return await locked(core.toggle_control, data["enabled"], reason=data.get("reason"))

    @app.post(path + "/devices/{phone_id}/scope")
    async def device_scope(phone_id: str, request: Request):
        data = await _body(request, {"scope": str})
        return await locked(core.set_device_scope, phone_id, data["scope"])

    @app.get(path + "/control/audit")
    async def control_audit(limit: int = 100):
        return await asyncio.to_thread(core.control_audit, limit)

    @app.get(path + "/control/state")
    async def control_state():
        return await asyncio.to_thread(core.control_state)

    gate_path = "/ipc/v2/hook-gate"

    def admit_while_monitoring(data):
        if not core.monitoring or core.selected.mode != "lan":
            return {"admitted": False, "decision": "handback", "reason": "monitoring_inactive"}
        if is_source_opted_out(core.data_dir, data["action"].get("source")):
            return {"admitted": False, "decision": "handback", "reason": "agent_opted_out"}
        return core.control_gate.admit_and_register(data["action"], bind=data.get("bind", False))

    @app.post(gate_path + "/admit")
    async def hook_admit(request: Request):
        data = await _body(request, {"action": dict}, {"bind": bool}, max_bytes=32 * 1024)
        result = await locked(admit_while_monitoring, data)
        return {**result, "launch_id": core.controller.state.launch_id}

    @app.post(gate_path + "/wait")
    async def hook_wait(request: Request):
        data = await _body(request, {"action_id": str},
                           {"timeout_seconds": (int, float), "bind": bool, "control_epoch": int, "admission_id": str})
        if core.shutdown_requested.is_set():
            raise IPCError(503, "shutting_down", "The desktop core is shutting down.",
                           "Reconnect after Agent Monitor restarts.", True)
        result = await core.control_gate.wait_for_decision(
            data["action_id"], timeout_seconds=float(data.get("timeout_seconds", 60.0)),
            control_epoch=data.get("control_epoch"), admission_id=data.get("admission_id"))
        return {**result, "launch_id": core.controller.state.launch_id}

    @app.post(gate_path + "/renew")
    async def hook_renew(request: Request):
        data = await _body(request, {"action_id": str},
                           {"ttl_seconds": (int, float), "bind": bool, "control_epoch": int, "admission_id": str})
        result = await asyncio.to_thread(core.control_gate.renew_action, data["action_id"],
                                         ttl_seconds=float(data.get("ttl_seconds", 60.0)),
                                         control_epoch=data.get("control_epoch"), admission_id=data.get("admission_id"))
        return {**result, "launch_id": core.controller.state.launch_id}

    @app.post(gate_path + "/confirm")
    async def hook_confirm(request: Request):
        data = await _body(request, {"action_id": str, "command_id": str, "control_epoch": int,
                                     "admission_id": str})
        confirmed = await asyncio.to_thread(core.control_gate.confirm_delivery, **data)
        return {"confirmed": confirmed, "launch_id": core.controller.state.launch_id}

    @app.post(gate_path + "/resolve")
    async def hook_resolve(request: Request):
        data = await _body(request, optional={"action_id": str, "run_id": str, "request_id": str,
                                              "reason": str, "bind": bool, "control_epoch": int, "admission_id": str})
        removed = await asyncio.to_thread(
            core.control_gate.resolve_locally, action_id=data.get("action_id"), run_id=data.get("run_id"),
            request_id=data.get("request_id"), reason=data.get("reason", "local_settled"), from_hook=True,
            control_epoch=data.get("control_epoch"), admission_id=data.get("admission_id"))
        return {"resolved": removed}

    return app
