"""Worker-thread IPC and lifecycle supervision for the Qt desktop."""
from collections import deque
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Any, Callable, Sequence

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from desktop_ui.ipc_transport import Endpoint, IpcError, IpcResult, Runtime, read_runtime, request
from platform_adapters.process import is_pid_alive, terminate_process_tree


@dataclass(frozen=True)
class CoreState:
    phase: str
    restarts: int
    runtime: Runtime | None = None
    detail: str = ""


class CoreProcessSupervisor(QObject):
    state_changed = Signal(object)
    finished = Signal()
    START_TIMEOUT = 12.0
    SHUTDOWN_TIMEOUT = 8.0
    BACKOFF = (0.4, 1.0, 2.0)
    RESTART_WINDOW = 600.0

    def __init__(self, data_dir: Path, core_command: Sequence[str]):
        super().__init__()
        self.data_dir = Path(data_dir)
        self.core_command = tuple(core_command)
        self._exit = threading.Event()
        self._retry = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="AgentMonitor core supervisor")
            self._thread.start()

    def retry(self) -> None:
        self._retry.set()

    def shutdown(self) -> None:
        self._exit.set()

    def _run(self) -> None:
        restarts: deque[float] = deque()
        restart_pending = False
        detail = ""
        process = None
        runtime = None
        try:
            while not self._exit.is_set():
                if restart_pending:
                    now = time.monotonic()
                    while restarts and now - restarts[0] >= self.RESTART_WINDOW:
                        restarts.popleft()
                    if len(restarts) >= len(self.BACKOFF):
                        self._retry.clear()
                        self.state_changed.emit(CoreState("error", len(restarts), detail=detail))
                        while not self._exit.is_set():
                            if self._retry.wait(0.1):
                                while restarts and time.monotonic() - restarts[0] >= self.RESTART_WINDOW:
                                    restarts.popleft()
                                if len(restarts) < len(self.BACKOFF):
                                    break
                                self._retry.clear()
                                self.state_changed.emit(CoreState(
                                    "error", len(restarts), detail="restart_window; " + detail))
                        if self._exit.is_set():
                            break
                    self.state_changed.emit(CoreState("restarting", len(restarts), detail=detail))
                    if self._exit.wait(self.BACKOFF[len(restarts)]):
                        break
                    restarts.append(time.monotonic())
                self.state_changed.emit(CoreState("starting", len(restarts)))
                attached = self._attach_existing()
                if attached is not None:
                    runtime = attached
                    self.state_changed.emit(CoreState("ready", len(restarts), runtime))
                    while is_pid_alive(runtime.pid) and not self._exit.wait(0.15):
                        pass
                    if self._exit.is_set():
                        break
                    detail = "core_exit (detached)"
                    runtime = None
                    restart_pending = True
                    continue
                try:
                    process = subprocess.Popen(
                        self.core_command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        env={**os.environ, "AGENT_MONITOR_DATA_DIR": str(self.data_dir.absolute()),
                             "PYINSTALLER_RESET_ENVIRONMENT": "1"},
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except OSError as exc:
                    detail = f"core_launch_error ({type(exc).__name__})"
                    restart_pending = True
                    continue
                runtime = self._await_runtime(process)
                if runtime:
                    self.state_changed.emit(CoreState("ready", len(restarts), runtime))
                    while process.poll() is None and not self._exit.wait(0.15):
                        pass
                if self._exit.is_set():
                    break
                if process.poll() is None:
                    detail = "core_start_timeout"
                    self._terminate(process, runtime)
                else:
                    if runtime is not None and process.returncode == 0:
                        # A local installer can request the same graceful shutdown.
                        break
                    detail = f"core_exit ({process.returncode})"
                process = runtime = None
                restart_pending = True
        finally:
            if process is not None and process.poll() is None:
                self._terminate(process, runtime)
            elif runtime is not None and is_pid_alive(runtime.pid):
                self._shutdown_attached(runtime)
            self.finished.emit()

    def _attach_existing(self) -> Runtime | None:
        """Reattach to a surviving core instance after a GUI crash so Stop/Quit stay functional."""
        try:
            candidate = read_runtime(self.data_dir)
        except (OSError, ValueError):
            return None
        if not is_pid_alive(candidate.pid):
            return None
        probe = request(candidate, Endpoint.STATUS)
        if probe.error is None and isinstance(probe.data, dict) and probe.data.get("core_pid") == candidate.pid:
            return candidate
        return None

    def _shutdown_attached(self, runtime: Runtime) -> None:
        deadline = time.monotonic() + self.SHUTDOWN_TIMEOUT
        request(runtime, Endpoint.SHUTDOWN)
        while time.monotonic() < deadline:
            if not is_pid_alive(runtime.pid):
                return
            time.sleep(0.1)
        terminate_process_tree(runtime.pid)

    def _await_runtime(self, process: subprocess.Popen) -> Runtime | None:
        deadline = time.monotonic() + self.START_TIMEOUT
        while process.poll() is None and time.monotonic() < deadline:
            try:
                runtime = read_runtime(self.data_dir)
                if runtime.pid == process.pid:
                    return runtime
            except (OSError, ValueError):
                pass
            if self._exit.wait(0.1):
                break
        return None

    def _terminate(self, process: subprocess.Popen, runtime: Runtime | None) -> None:
        if runtime is None:
            try:
                candidate = read_runtime(self.data_dir)
                if candidate.pid == process.pid:
                    runtime = candidate
            except (OSError, ValueError):
                pass
        deadline = time.monotonic() + self.SHUTDOWN_TIMEOUT
        if runtime is not None:
            request(runtime, Endpoint.SHUTDOWN)
            try:
                process.wait(timeout=max(0.0, deadline - time.monotonic()))
                return
            except subprocess.TimeoutExpired:
                pass
        if process.poll() is None and not terminate_process_tree(process.pid):
            try:
                process.kill()
            except ProcessLookupError:
                pass
        process.wait()


Callback = Callable[[IpcResult], None]


class _Request(QRunnable):
    def __init__(self, owner, ticket, runtime, endpoint, body, item, action):
        super().__init__()
        self.owner = owner
        self.ticket = ticket
        self.runtime = runtime
        self.args = (endpoint, body, item, action)

    def run(self):
        endpoint, body, item, action = self.args
        if self.runtime is None:
            result = IpcResult(error=IpcError("core_not_ready", "监控服务尚未就绪", "retry", True))
        else:
            result = request(self.runtime, endpoint, body, item=item, action=action)
        self.owner.completed.emit(self.ticket, result)


class IpcClient(QObject):
    completed = Signal(int, object)
    drained = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.runtime: Runtime | None = None
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._ticket = 0
        self._closing = False
        self._callbacks: dict[int, Callback] = {}
        self.completed.connect(self._deliver)

    def submit(self, endpoint: Endpoint, callback: Callback, body: dict[str, Any] | None = None,
               *, item: str = "", action: str = "") -> None:
        if self._closing:
            return
        self._ticket += 1
        self._callbacks[self._ticket] = callback
        self._pool.start(_Request(self, self._ticket, self.runtime, endpoint, body, item, action))

    def dismiss_failed(
        self,
        run_ids: Sequence[str] | None = None,
        callback: Callback | None = None,
    ) -> None:
        body: dict[str, Any] = {"run_ids": list(run_ids)} if run_ids is not None else {}
        self.submit(Endpoint.DISMISS_FAILED, callback or (lambda _: None), body=body)

    def toggle_control(
        self,
        enabled: bool,
        callback: Callback | None = None,
        *,
        reason: str | None = None,
    ) -> None:
        body: dict[str, Any] = {"enabled": bool(enabled)}
        if isinstance(reason, str) and reason:
            body["reason"] = reason
        self.submit(Endpoint.CONTROL_TOGGLE, callback or (lambda _: None), body=body)

    def set_device_scope(
        self,
        phone_id: str,
        scope: str,
        callback: Callback | None = None,
    ) -> None:
        self.submit(
            Endpoint.DEVICE_SCOPE, callback or (lambda _: None),
            body={"scope": scope}, item=phone_id,
        )

    def get_control_state(self, callback: Callback | None = None) -> None:
        self.submit(Endpoint.CONTROL_STATE, callback or (lambda _: None))

    def get_control_audit(self, limit: int = 100, callback: Callback | None = None) -> None:
        body = {"limit": max(1, min(500, int(limit)))}
        self.submit(Endpoint.CONTROL_AUDIT, callback or (lambda _: None), body=body)

    def start_pairing(
        self,
        callback: Callback | None = None,
        *,
        initial_scope: str | None = None,
    ) -> None:
        body = {"initial_scope": initial_scope} if initial_scope is not None else None
        self.submit(Endpoint.PAIR_START, callback or (lambda _: None), body=body)

    def drain(self) -> None:
        self._closing = True
        if not self._callbacks:
            self.drained.emit()

    @Slot(int, object)
    def _deliver(self, ticket: int, result: IpcResult) -> None:
        callback = self._callbacks.pop(ticket)
        if self._closing:
            if not self._callbacks:
                self.drained.emit()
        else:
            callback(result)
