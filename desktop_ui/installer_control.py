"""Installer/uninstaller lifecycle control: graceful stop and ownership-checked cleanup."""
from pathlib import Path
import sys
import time

from desktop_ui.ipc_transport import Endpoint, read_runtime, request
from platform_adapters.locks import ProcessLock
from platform_adapters.paths import checked_data_dir, user_data_dir
from platform_adapters.process import is_pid_alive


def stop_running_core() -> int:
    try:
        data_dir = checked_data_dir(user_data_dir())
    except (OSError, ValueError):
        return 1
    try:
        runtime = read_runtime(data_dir)
    except (FileNotFoundError, ValueError):
        runtime = None
    except OSError:
        return 1
    if runtime is None or not is_pid_alive(runtime.pid):
        if not data_dir.exists():
            return 0
        try:
            with ProcessLock(data_dir / "core.lock"):
                return 0
        except RuntimeError:
            return 1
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
    try:
        data_dir = checked_data_dir(user_data_dir())
    except (OSError, ValueError):
        return 1
    try:
        runtime = read_runtime(data_dir)
    except (OSError, ValueError):
        runtime = None
    if runtime is not None and is_pid_alive(runtime.pid):
        res = request(runtime, Endpoint.CLEANUP)
        if res.error is None:
            return 0
        if res.error.code != "ipc_unavailable":
            return 1
    try:
        data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        # IPC may have timed out while the core was still running cleanup.
        with ProcessLock(data_dir / "core.lock"):
            return _cleanup_offline(data_dir)
    except Exception:
        return 1


def _cleanup_offline(data_dir: Path) -> int:
    from desktop_runtime._agent_hooks import json_bytes
    from desktop_runtime._core_autostart import DesktopAutostart
    from desktop_runtime._quota_settings import apply_claude_statusline_bridge, clear_kimi_quota_key
    from desktop_runtime.agent_manager import AgentManager
    from desktop_runtime.profiles import _read_json
    from platform_adapters.atomic_fs import atomic_write
    from platform_adapters.secrets import SecretStore

    executable = Path(sys.executable)
    helper = executable.with_name("agent-monitor-hook.exe" if sys.platform == "win32" else "agent-monitor-hook")
    manager = AgentManager(data_dir, helper, data_dir / "runtime-state.json")
    statuses = manager.cleanup_all()
    conflict = any(item.get("status") == "error" for item in statuses.values())
    try:
        apply_claude_statusline_bridge(
            data_dir=data_dir, claude_settings_path=manager.paths["claude"],
            claude_installed=manager._installed("claude"), enabled=False,
        )
        settings_path = data_dir / "desktop-settings.json"
        try:
            settings = _read_json(settings_path)
        except FileNotFoundError:
            settings = {}
        if settings.get("claude_statusline_bridge_enabled"):
            settings["claude_statusline_bridge_enabled"] = False
            atomic_write(settings_path, json_bytes(settings))
    except Exception:
        conflict = True
    try:
        clear_kimi_quota_key(SecretStore(data_dir))
    except Exception:
        conflict = True
    DesktopAutostart(executable, data_dir).disable()
    return 1 if conflict else 0
