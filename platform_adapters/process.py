"""Process status and termination for processes owned by the desktop app."""
import math
import os
import signal
import subprocess
import time


def probe_pid_liveness(pid: int) -> bool | None:
    if type(pid) is not int or not 0 < pid <= 0x7FFFFFFF:
        return False
    if os.name == "nt":
        from ._windows import probe_pid_liveness as windows_probe
        return windows_probe(pid)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return None


def is_pid_alive(pid: int) -> bool:
    return probe_pid_liveness(pid) is True


def _process_table(timeout):
    rows = subprocess.check_output(["ps", "-ax", "-o", "pid=,ppid=,stat="], text=True, timeout=timeout)
    return {int(pid): (int(parent), status) for pid, parent, status in map(str.split, rows.splitlines())}


def terminate_process_tree(pid: int, timeout=3.0) -> bool:
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Invalid process termination timeout")
    if pid == os.getpid():
        raise ValueError("Cannot terminate the current process")
    if not is_pid_alive(pid):
        return True
    deadline = time.monotonic() + timeout
    if os.name == "nt":
        for force, budget in (([], timeout / 2), (["/F"], None)):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", *force],
                               timeout=min(budget or remaining, remaining), capture_output=True)
            except (OSError, subprocess.TimeoutExpired):
                pass
            if not is_pid_alive(pid):
                return True
        return False

    try:
        table = _process_table(timeout)
    except (OSError, subprocess.SubprocessError):
        return False
    children = {}
    for member, (parent, _) in table.items():
        children.setdefault(parent, []).append(member)
    tree = [pid]
    for parent in tree:
        tree.extend(children.get(parent, ()))
    live = set(tree)
    for sig, limit in ((signal.SIGTERM, deadline - timeout / 2), (signal.SIGKILL, deadline)):
        for member in reversed(tree):
            if member in live:
                try:
                    os.kill(member, sig)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    return False
        while (remaining := min(limit, deadline) - time.monotonic()) > 0:
            try:
                table = _process_table(remaining)
            except (OSError, subprocess.SubprocessError):
                break
            live.intersection_update(member for member, (_, status) in table.items() if not status.startswith("Z"))
            if not live:
                return True
            time.sleep(min(0.025, remaining))
    return False
