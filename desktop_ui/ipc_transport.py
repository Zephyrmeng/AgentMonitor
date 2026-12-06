"""Qt-free client for the authenticated loopback control plane."""
from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx


class Endpoint(Enum):
    STATUS = ("GET", "status")
    START = ("POST", "monitoring/start")
    STOP = ("POST", "monitoring/stop")
    SHUTDOWN = ("POST", "shutdown")
    AGENTS = ("GET", "agents")
    AGENT_ACTION = ("POST", "agents/{item}/{action}")
    PHONES = ("GET", "phones")
    PAIR_START = ("POST", "pair/start")
    PAIR_CANCEL = ("POST", "pair/cancel")
    PHONE_REVOKE = ("POST", "phones/{item}/revoke")
    INTERFACES = ("GET", "network/interfaces")
    INTERFACE = ("POST", "network/interface")
    PROFILES = ("GET", "profiles")
    PROFILE_SWITCH = ("POST", "profiles/switch")
    REMOTE = ("POST", "profiles/remote")
    MIGRATION_DETECT = ("GET", "migration/detect")
    MIGRATION_PLAN = ("POST", "migration/plan")
    MIGRATION_APPLY = ("POST", "migration/apply")
    MIGRATION_ROLLBACK = ("POST", "migration/rollback")
    SETTINGS = ("GET", "settings")
    SAVE_SETTINGS = ("POST", "settings")
    DIAGNOSTICS = ("POST", "diagnostics/export")
    CLEANUP = ("POST", "uninstall-cleanup")
    UPDATES = ("GET", "updates/check")


@dataclass(frozen=True)
class IpcError:
    code: str
    message: str
    action: str = ""
    retryable: bool = False


@dataclass(frozen=True)
class IpcResult:
    data: dict[str, Any] | None = None
    error: IpcError | None = None


@dataclass(frozen=True)
class Runtime:
    port: int
    bearer: str
    pid: int
    launch_id: str


def read_runtime(data_dir: Path) -> Runtime:
    with (data_dir / "ipc-runtime.json").open("rb") as stream:
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError("Oversized runtime descriptor")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("version") != "0.11.0":
        raise ValueError("Invalid runtime descriptor")
    port, bearer, pid, launch_id = (data.get(k) for k in ("port", "bearer", "pid", "launch_id"))
    if (type(port) is not int or not 1 <= port <= 65535
            or type(pid) is not int or not 0 < pid <= 0x7FFFFFFF
            or not isinstance(bearer, str) or not bearer or not bearer.isascii()
            or not all(c.isalnum() or c in "-_." for c in bearer)
            or not isinstance(launch_id, str) or not launch_id):
        raise ValueError("Invalid runtime descriptor")
    return Runtime(port, bearer, pid, launch_id)


def request(runtime: Runtime, endpoint: Endpoint, body: dict[str, Any] | None = None,
            *, item: str = "", action: str = "") -> IpcResult:
    method, path = endpoint.value
    if (endpoint is Endpoint.AGENT_ACTION and action not in {"enable", "check", "repair", "disable"}
            or endpoint in {Endpoint.AGENT_ACTION, Endpoint.PHONE_REVOKE} and (
                not item or item in {".", ".."} or "/" in item or "\\" in item)):
        return IpcResult(error=IpcError("invalid_request", "无法执行此操作"))
    path = path.format(item=quote(item, safe=""), action=action)
    # Local mutations can include a bounded remote connection test or backup.
    read_timeout = {
        Endpoint.REMOTE: 12.0, Endpoint.UPDATES: 8.0,
        Endpoint.MIGRATION_APPLY: 12.0, Endpoint.MIGRATION_ROLLBACK: 12.0,
    }.get(endpoint, 4.0)
    try:
        with httpx.Client(trust_env=False, follow_redirects=False,
                          timeout=httpx.Timeout(read_timeout, connect=0.8)) as client:
            response = client.request(
                method, f"http://127.0.0.1:{runtime.port}/ipc/v1/{path}",
                headers={"Authorization": f"Bearer {runtime.bearer}"},
                **({"json": body if body is not None else {}} if method == "POST" else {}),
            )
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("Invalid response")
    except httpx.RequestError:
        return IpcResult(error=IpcError("ipc_unavailable", "暂时无法连接监控服务", "retry", True))
    except ValueError:
        return IpcResult(error=IpcError("ipc_invalid_response", "监控服务返回了无法读取的结果", "retry", True))
    if response.is_success:
        return IpcResult(data=data)
    return IpcResult(error=IpcError(
        str(data.get("code", "ipc_error")), str(data.get("message", "")),
        str(data.get("action", "")), data.get("retryable") is True,
    ))
