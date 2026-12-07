"""Installer/uninstaller lifecycle control: graceful stop and ownership-checked cleanup."""
from pathlib import Path
import sys
import time

from desktop_ui.ipc_transport import Endpoint, read_runtime, request
from platform_adapters.paths import user_data_dir
from platform_adapters.process import is_pid_alive


def stop_running_core() -> int:
    try:
        runtime = read_runtime(user_data_dir())
    except FileNotFoundError:
        return 0
    except (OSError, ValueError):
        return 1
    if not is_pid_alive(runtime.pid):
        return 0
    result = request(runtime, Endpoint.SHUTDOWN)
    if result.error and result.error.code != "ipc_unavailable":
        return 1
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not is_pid_alive(runtime.pid):
            return 0
        time.sleep(0.1)
    return 1


def uninstall_cleanup() -> int:
    """Remove only AgentMonitor-owned hooks and autostart; return non-zero on conflict."""
    data_dir = user_data_dir()
    try:
        runtime = read_runtime(data_dir)
    except (OSError, ValueError):
        runtime = None
    if runtime is not None and is_pid_alive(runtime.pid):
        res = request(runtime, Endpoint.UNINSTALL_CLEANUP)
        if res.error is None:
            return 0
        if res.error.code != "ipc_unavailable":
            return 1
    try:
        from desktop_runtime._quota_settings import apply_claude_statusline_bridge, clear_kimi_quota_key
        from desktop_runtime.agent_manager import AgentManager
        from platform_adapters.autostart import AutostartManager
        from platform_adapters.secrets import SecretStore

        helper = Path(sys.executable).with_name(
            "agent-monitor-hook.exe" if sys.platform == "win32" else "agent-monitor-hook"
        )
        manager = AgentManager(data_dir, helper, data_dir / "runtime-state.json")
        statuses = manager.cleanup_all()
        conflict = any(item.get("status") == "error" for item in statuses.values())
        try:
            apply_claude_statusline_bridge(
                data_dir=data_dir, claude_settings_path=manager.paths["claude"],
                claude_installed=manager._installed("claude"), enabled=False,
            )
        except Exception:
            conflict = True
        try:
            clear_kimi_quota_key(SecretStore(data_dir))
        except Exception:
            pass
        AutostartManager(sys.executable).disable()
        return 1 if conflict else 0
    except Exception:
        return 1
