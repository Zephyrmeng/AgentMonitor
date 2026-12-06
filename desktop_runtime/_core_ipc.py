"""Frozen local GUI IPC routes. The LAN app never imports these routes."""
import asyncio
from datetime import datetime, timezone
from functools import partial
import json
import secrets

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from ._legacy_install import MigrationConflict
from .diagnostics import check_github_updates, export_sanitized_bundle
from .pairing_uri import valid_name
from .profiles import _json_object


class IPCError(Exception):
    def __init__(self, status, code, message, action, retryable):
        super().__init__(message)
        self.status = status
        self.body = {"code": code, "message": message, "action": action, "retryable": retryable}


_REMOTE_FIELDS = {"viewer_token": str, "label": str, "test_only": bool}
_MIGRATION_FIELDS = {"confirm_manual_stopped": bool, "plan_id": str, "migration_id": str}
_SETTINGS_FIELDS = {"autostart": bool, "theme": str, "display_name": str}


async def _body(request, required=None, optional=None):
    required = required or {}
    fields = {**required, **(optional or {})}

    async def receive():
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 16 * 1024:
                raise IPCError(413, "body_too_large", "The request body is too large.",
                               "Reduce the size of the request.", False)
            raw.extend(chunk)
        data = json.loads(raw, object_pairs_hook=_json_object) if raw else {}
        if (not isinstance(data, dict) or required.keys() - data.keys()
                or any(key not in fields or (type(value) is not fields[key] and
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


def create_ipc_app(core, port, bearer):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    host = f"127.0.0.1:{port}".encode("ascii")
    authorization = f"Bearer {bearer}".encode("ascii")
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
        if len(supplied) != 1 or not secrets.compare_digest(supplied[0], authorization):
            return _error(IPCError(401, "ipc_unauthorized", "The local IPC credential is missing or invalid.",
                                   "Reload the current desktop runtime connection.", True))
        try:
            response = await call_next(request)
        except IPCError as exc:
            return _error(exc)
        except MigrationConflict as exc:
            return _error(IPCError(409, "migration_conflict", str(exc),
                                   "Review the migration plan and resolve the conflict.", True))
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

    @app.post(path + "/agents/{agent_id}/{action}")
    async def agent_action(agent_id: str, action: str):
        if action not in ("enable", "check", "repair", "disable"):
            raise IPCError(404, "agent_action_unknown", "Unknown agent action.", "Check the action name.", False)
        return await locked(core.agent_action, agent_id, action)

    @app.get(path + "/phones")
    async def phones():
        return await locked(core.phones)

    @app.post(path + "/pair/start")
    async def pair_start():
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

    @app.get(path + "/migration/detect")
    async def detect():
        return await locked(core.migration.detect)

    @app.post(path + "/migration/plan")
    async def plan(request: Request):
        data = await _body(request, optional=_MIGRATION_FIELDS)

        def create_plan():
            confirmed = data.get("confirm_manual_stopped", False)
            preview = core.migration.plan(confirm_manual_stopped=confirmed)
            core.migration_plan = (preview["plan_id"], confirmed) if preview["can_apply"] else None
            return preview
        return await locked(create_plan)

    @app.post(path + "/migration/apply")
    async def apply(request: Request):
        data = await _body(request, optional=_MIGRATION_FIELDS)

        def apply_plan():
            if core.monitoring:
                raise MigrationConflict("Stop desktop monitoring before migrating the legacy setup.")
            planned = core.migration_plan
            if planned is None or data.get("plan_id") != planned[0]:
                raise MigrationConflict("Generate and review a migration plan before applying it.")
            result = core.migration.apply(confirm_manual_stopped=planned[1], plan_id=planned[0])
            core.migration_plan = None
            return {**result, "migration_id": result["profile_id"]}
        return await locked(apply_plan)

    @app.post(path + "/migration/rollback")
    async def rollback(request: Request):
        data = await _body(request, optional=_MIGRATION_FIELDS)

        async def undo():
            if core.monitoring:
                raise MigrationConflict("Stop desktop monitoring before rolling back.")
            record = core.migration.detect()["migration"]
            migration_id = data.get("migration_id")
            if migration_id is not None and (not record or record["profile_id"] != migration_id):
                raise MigrationConflict("This migration record is no longer current.")
            result = await asyncio.to_thread(core.migration.rollback)
            if record and core.settings["active_profile_id"] == record["profile_id"]:
                await core.switch_profile(core.settings["lan_profile_id"])
            return result
        return await locked(undo)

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

    @app.post(path + "/diagnostics/export")
    async def export():
        def write():
            directory = core.data_dir / "diagnostics"
            directory.mkdir(mode=0o700, exist_ok=True)
            name = datetime.now(timezone.utc).strftime("agent-monitor-%Y%m%dT%H%M%S.%fZ.zip")
            exported = export_sanitized_bundle(core.data_dir, directory / name, core.status())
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

    return app
