"""Ask the configured local core to finish before a Windows upgrade."""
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
