"""Qt-free client for the authenticated loopback control plane."""
from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from desktop_runtime.diagnostics import VERSION


class Endpoint(Enum):
    STATUS = ("GET", "status")
    DISMISS_FAILED = ("POST", "board/dismiss-failed")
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
    PROFILE_DELETE = ("POST", "profiles/{item}/delete")
    REMOTE_QR = ("POST", "profiles/{item}/remote-qr")
    SETTINGS = ("GET", "settings")
    SAVE_SETTINGS = ("POST", "settings")
    DIAGNOSTICS = ("POST", "diagnostics/export")
    DIAGNOSTICS_SUMMARY = ("GET", "diagnostics/summary")
    DOCTOR = ("GET", "doctor")
    DOCTOR_PROBE = ("POST", "doctor/probe")
    ENABLE_ALL_AGENTS = ("POST", "agents/enable-all")
    AGENTS_HEALTH = ("GET", "agents/health")
    CLEANUP = ("POST", "uninstall-cleanup")
    UPDATES = ("GET", "updates/check")
    CONTROL_TOGGLE = ("POST", "control/toggle")
    DEVICE_SCOPE = ("POST", "devices/{item}/scope")
    CONTROL_STATE = ("GET", "control/state")
    CONTROL_AUDIT = ("GET", "control/audit")


READ_ERRORS = {
    Endpoint.STATUS: "无法读取监控状态",
    Endpoint.AGENTS: "无法读取 Agent 接入状态",
    Endpoint.AGENTS_HEALTH: "无法读取 Agent 健康巡检状态",
    Endpoint.PHONES: "无法读取配对记录",
    Endpoint.PROFILES: "无法读取连接方式",
    Endpoint.INTERFACES: "无法读取局域网网卡",
    Endpoint.SETTINGS: "无法读取桌面设置",
    Endpoint.DOCTOR: "无法运行端到端健康体检",
    Endpoint.DIAGNOSTICS_SUMMARY: "无法生成脱敏诊断摘要",
    Endpoint.CONTROL_STATE: "无法读取手机控制状态",
    Endpoint.CONTROL_AUDIT: "无法读取控制审计日志",
}
ACTION_ERRORS = {
    Endpoint.START: "无法开启监控",
    Endpoint.STOP: "无法停止监控",
    Endpoint.AGENT_ACTION: "未能完成 Agent 接入操作",
    Endpoint.ENABLE_ALL_AGENTS: "未能完成一键批量接入",
    Endpoint.PAIR_START: "无法创建配对二维码。请确认监控已开启，电脑与手机在同一局域网。",
    Endpoint.PAIR_CANCEL: "未能确认配对已取消。配对串会在有效期结束时失效。",
    Endpoint.PHONE_REVOKE: "无法解除手机配对",
    Endpoint.INTERFACE: "无法更改局域网网卡",
    Endpoint.PROFILE_SWITCH: "无法切换连接方式",
    Endpoint.REMOTE: "未能保存远程连接",
    Endpoint.PROFILE_DELETE: "无法删除远程连接配置",
    Endpoint.REMOTE_QR: "无法生成远程配对二维码",
    Endpoint.SAVE_SETTINGS: "未能保存桌面设置",
    Endpoint.DOCTOR: "无法运行端到端健康体检",
    Endpoint.DOCTOR_PROBE: "无法完成端到端信号自测",
    Endpoint.DIAGNOSTICS_SUMMARY: "无法生成脱敏诊断摘要",
    Endpoint.DISMISS_FAILED: "未能将失败提醒标为已读",
    Endpoint.CONTROL_TOGGLE: "无法切换手机交互控制开关",
    Endpoint.DEVICE_SCOPE: "无法更新手机控制权限",
}


def format_ipc_error_text(endpoint: Endpoint, error: "IpcError") -> str:
    if error.code == "autostart_unavailable":
        return "请在已打包的 AgentMonitor 应用中设置登录时启动"
    if error.code == "viewer_token_missing":
        return "当前远程中继尚未保存只读查看凭据，请先前往「设置」补充查看凭据"
    if error.code == "claude_not_installed":
        return "未检测到已安装的 Claude Code，请先安装后再开启本地配额旁路"
    if error.code == "claude_statusline_conflict":
        return "无法更新 Claude Code 的 settings.json，请检查配置文件格式与权限"
    if error.code == "audit_unavailable":
        return "控制审计日志暂不可用，请检查本地存储权限后重试"
    if error.code == "phone_not_found":
        return "未找到该手机记录，请刷新已配对手机列表"
    return READ_ERRORS.get(endpoint) or ACTION_ERRORS.get(endpoint) or "未能完成操作"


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
    if not isinstance(data, dict) or data.get("version") != VERSION:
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
            or endpoint in {
                Endpoint.AGENT_ACTION, Endpoint.PHONE_REVOKE, Endpoint.DEVICE_SCOPE,
                Endpoint.PROFILE_DELETE, Endpoint.REMOTE_QR,
            } and (not item or item in {".", ".."} or "/" in item or "\\" in item)):
        return IpcResult(error=IpcError("invalid_request", "无法执行此操作"))
    path = path.format(item=quote(item, safe=""), action=action)
    # Local mutations and subprocess-backed diagnostics use bounded read timeouts.
    read_timeout = {
        Endpoint.ENABLE_ALL_AGENTS: 15.0,
        Endpoint.REMOTE: 12.0,
        Endpoint.DOCTOR: 10.0,
        Endpoint.DOCTOR_PROBE: 10.0,
        Endpoint.DIAGNOSTICS_SUMMARY: 10.0,
        Endpoint.AGENTS_HEALTH: 8.0,
        Endpoint.UPDATES: 8.0,
    }.get(endpoint, 4.0)
    req_kwargs: dict[str, Any] = {}
    if method == "POST":
        req_kwargs["json"] = body if body is not None else {}
    elif isinstance(body, dict) and body:
        req_kwargs["params"] = body
    try:
        with httpx.Client(trust_env=False, follow_redirects=False,
                          timeout=httpx.Timeout(read_timeout, connect=0.8)) as client:
            response = client.request(
                method, f"http://127.0.0.1:{runtime.port}/ipc/v1/{path}",
                headers={"Authorization": f"Bearer {runtime.bearer}"},
                **req_kwargs,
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
