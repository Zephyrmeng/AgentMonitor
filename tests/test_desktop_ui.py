"""Offscreen Qt tests using the frozen IPC contract over a real loopback socket."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"
pytest.importorskip("PySide6")
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton

from desktop_runtime.pairing_uri import build_uri
from desktop_runtime.qr import MAX_QR_BYTES
from desktop_ui.ipc_client import CoreProcessSupervisor, CoreState
from desktop_ui.ipc_transport import Endpoint, IpcError, Runtime, request
from desktop_ui.main_window import MainWindow
from desktop_ui.qr_widget import QrCodeWidget


def eventually(test, timeout=6500):
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if test():
            return
        # Release the GIL so both the Python HTTP server and the Qt IPC worker can run.
        time.sleep(0.01)
    assert test()


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    return app


@pytest.fixture
def ipc_server():
    agents = [
        dict(id=key, name=name, status=status, installed=status != "not_installed",
             can_enable=status == "not_enabled", can_repair=status == "error", can_disable=False)
        for key, name, status in [
            ("codex", "Codex CLI / Desktop", "awaiting_trust"),
            ("example0", "Agent D", "connected_idle"),
            ("claude", "Claude Code", "not_installed"),
            ("antigravity", "Antigravity", "connected_active"),
            ("example", "Agent E", "not_enabled"),
            ("example2", "Agent F", "error"),
        ]
    ]
    state = dict(monitoring=True, mode="lan", agents_connected=["antigravity"],
                 paired_phone_count=1, recent_events=[{"kind": "run.started", "source": "codex_cli"}])
    phones = [{"phone_id": "phone-test", "device_name": "测试手机", "last_seen_at": None, "revoked_at": None}]
    settings = {"autostart": False, "theme": "system", "display_name": "测试电脑"}
    calls = []
    delay_offer = threading.Event()
    delay_offer.set()
    offer = None
    errors = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.dispatch()

        def do_POST(self):
            self.dispatch()

        def dispatch(self):
            nonlocal offer
            actual = (self.headers.get("Authorization"), self.headers.get("Host"), self.headers.get("Origin"))
            expected = ("Bearer test-secret", f"127.0.0.1:{self.server.server_port}", None)
            if actual != expected:
                errors.append("Invalid authorization, Host or Origin")
                self.reply({"code": "denied"}, 403)
                return
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            assert self.path.startswith("/ipc/v1/")
            route = self.path.removeprefix("/ipc/v1/")
            calls.append((self.command, route, json.loads(body or b"{}")))
            if route == "status":
                self.reply(state)
            elif route in {"monitoring/start", "monitoring/stop"}:
                state["monitoring"] = route == "monitoring/start"
                self.reply(state)
            elif route == "agents":
                self.reply({"agents": agents})
            elif route == "phones":
                self.reply({"phones": phones, "active_offer": offer})
            elif route == "profiles":
                self.reply({"active_profile_id": "lan-test", "profiles": [{"mode": "lan", "profile_id": "lan-test"}]})
            elif route == "network/interfaces":
                self.reply({"selected_ip": "", "interfaces": [{"name": "Wi-Fi", "ip": "192.0.2.23"}]})
            elif route == "settings":
                if self.command == "POST":
                    settings.update(json.loads(body))
                self.reply(settings)
            elif route == "pair/start":
                delay_offer.wait(5)
                exp = int(time.time()) + 300
                offer = {"uri": pairing_uri(exp), "exp": exp}
                self.reply(offer)
            elif route == "pair/cancel":
                offer = None
                self.reply({"cancelled": True})
            elif route == "phones/phone-test/revoke":
                phones[0]["revoked_at"] = 1
                state["paired_phone_count"] = 0
                self.reply({"revoked": True, "disconnected_streams": 1})
            elif route == "migration/detect":
                self.reply({"detected": True, "migration": None})
            elif route == "migration/plan":
                confirmed = json.loads(body)["confirm_manual_stopped"]
                self.reply({"requires_confirmation": not confirmed, "can_apply": confirmed,
                            "plan_id": "planned" if confirmed else None})
            elif route == "migration/apply":
                self.reply({"migration_id": "migration-test"})
            elif route == "migration/rollback":
                self.reply({"rolled_back": True})
            elif route == "updates/check":
                self.reply({"code": "rate_limit", "message": "Try later", "action": "retry", "retryable": True}, 429)
            elif route == "shutdown":
                self.reply({"ok": True})
            else:
                errors.append(f"Unexpected route {route}")
                self.reply({"code": "unexpected"}, 404)

        def reply(self, data, status=200):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        runner = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        runner.start()
        try:
            yield Runtime(server.server_port, "test-secret", os.getpid(), "launch-test"), calls, delay_offer
        finally:
            delay_offer.set()
            server.shutdown()
            runner.join()
    assert not errors


@pytest.fixture
def window(app, ipc_server):
    win = MainWindow()
    win.show()
    win.set_core_state(CoreState("ready", 0, ipc_server[0]))
    try:
        eventually(lambda: win.status.toggle.isEnabled())
        yield win
    finally:
        win.quit_application()
        eventually(lambda: win.exit_ready)
        win.deleteLater()
        QApplication.processEvents()


def pairing_uri(exp=None):
    return build_uri(
        device_id="830ff514-d524-4ef9-b9c7-9071496ff45c", name="书房 Test Computer",
        host="192.0.2.23", port=8765, fp="sha256:" + "A" * 43, secret="B" * 42 + "A",
        exp=exp or int(time.time()) + 300,
    )


def clicks(widget, text):
    return next(button for button in widget.findChildren(QPushButton)
                if button.isVisible() and button.text() == text)


def routes(calls):
    return Counter(path for _, path, _ in calls)


def test_headless_entry_dispatch_never_imports_qt(tmp_path):
    work = Path(__file__).resolve().parents[1]
    entry = work / "desktop_ui/entry.py"
    command = """
import sys
from importlib.abc import MetaPathFinder
import runpy

class NoQt(MetaPathFinder):
    def find_spec(self, fullname, *args):
        assert not fullname.startswith("PySide6"), fullname

sys.meta_path.insert(0, NoQt())
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    result = subprocess.run(
        [sys.executable, "-c", command, str(entry), "--hook-helper", "--source", "codex_cli",
         "--state", str(tmp_path / "missing-state.json")],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(work)}, input="{}",
        capture_output=True, text=True, timeout=10,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "{}\n", "")


def test_pages_close_to_tray_and_start_stop(window, ipc_server):
    _, calls, _ = ipc_server
    assert [window.tabs.tabText(i) for i in range(4)] == ["状态", "Agent", "手机与连接", "设置"]
    assert window.status.toggle.text() == "停止监控"
    assert window.tray_toggle.text() == "停止监控"
    assert "开始运行" in window.status.events.text()
    window.close()
    assert not window.isVisible()
    assert not window.exit_ready
    assert not (routes(calls).keys() & {"monitoring/stop", "shutdown"})
    window.reveal()
    QTest.mouseClick(window.status.toggle, Qt.MouseButton.LeftButton)
    eventually(lambda: window.status.toggle.text() == "开启监控" and window.status.toggle.isEnabled())
    assert window.isVisible()
    window.tray_toggle.trigger()
    eventually(lambda: window.status.toggle.text() == "停止监控")
    assert routes(calls)["monitoring/stop"] == routes(calls)["monitoring/start"] == 1


def test_agent_status_and_actions_follow_core(window):
    window.tabs.setCurrentIndex(1)
    eventually(lambda: len(window.agents.widget.findChildren(QPushButton)) == 24)
    labels = {label.text()[2:] for label in window.agents.widget.findChildren(QLabel) if label.property("pill")}
    assert labels == {"未安装", "未启用", "等待信任确认", "已接入，等待活动", "运行中", "异常"}
    assert any("/hooks" in label.text() for label in window.agents.widget.findChildren(QLabel))
    controls = {button.accessibleName(): button for button in window.agents.widget.findChildren(QPushButton)}
    assert controls["Claude Code · 检查接入"].isEnabled() is False
    assert controls["Codex CLI / Desktop · 检查接入"].isEnabled()
    assert controls["Agent E · 启用"].isEnabled()
    assert controls["Agent F · 修复"].isEnabled()


def test_full_v2_qr_renders_and_copies(app):
    uri = pairing_uri()
    assert "v=2" in uri and "exp=" in uri
    widget = QrCodeWidget(uri)
    widget.show()
    try:
        assert widget.matrix and len(widget.matrix) > 21
        image = widget.grab().toImage()
        found = {image.pixelColor(x, y).rgba() for x in range(0, image.width(), 3)
                 for y in range(0, image.height() - 40, 3)}
        assert QColor("white").rgba() in found and QColor("black").rgba() in found
        QTest.mouseClick(widget.copy_button, Qt.MouseButton.LeftButton)
        assert app.clipboard().text() == uri
    finally:
        app.clipboard().clear()
        widget.close()


def test_qr_overflow_keeps_full_copy(app):
    uri = "agentmonitor://pair?v=2&name=" + "中" * MAX_QR_BYTES
    widget = QrCodeWidget(uri)
    assert widget.matrix is None
    assert any("配对串过长" in child.text() for child in widget.findChildren(QLabel))
    try:
        widget.copy_button.click()
        assert app.clipboard().text() == uri
    finally:
        app.clipboard().clear()


def test_pair_modal_close_and_revoke_phone(window, ipc_server):
    _, calls, _ = ipc_server
    window.show_pairing()
    eventually(lambda: window.devices.dialog and window.devices.dialog.findChild(QrCodeWidget))
    dialog = window.devices.dialog
    assert dialog.isModal()
    assert dialog.countdown.text().startswith("剩余时间 ")
    assert dialog.findChild(QrCodeWidget).matrix is not None
    dialog.close()
    eventually(lambda: routes(calls)["pair/cancel"] == 1 and window.devices.dialog is None)
    revoke = clicks(window.devices.widget, "解除配对")
    revoke.click()
    decision = window.findChild(QMessageBox)
    decision.button(QMessageBox.StandardButton.Yes).click()
    eventually(lambda: routes(calls)["phones/phone-test/revoke"] == 1)
    eventually(lambda: not any(button.isVisible() and button.text() == "解除配对"
                               for button in window.devices.widget.findChildren(QPushButton)))
    eventually(lambda: window.status.phones.text().endswith("0"))


def test_close_pairing_while_start_request_is_in_flight_does_not_block(window, ipc_server):
    _, calls, release = ipc_server
    release.clear()
    window.show_pairing()
    eventually(lambda: routes(calls)["pair/start"] == 1)
    timer_fired = []
    QTimer.singleShot(0, lambda: timer_fired.append(True))
    try:
        window.devices.dialog.close()
        eventually(lambda: timer_fired)
        assert window.devices.dialog is None and routes(calls)["pair/cancel"] == 0
    finally:
        release.set()
    eventually(lambda: routes(calls)["pair/cancel"] == 1)
    assert window.devices.dialog is None


def test_ipc_bypasses_proxies_and_preserves_structured_errors(ipc_server, monkeypatch):
    runtime, _, _ = ipc_server
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    result = request(runtime, Endpoint.UPDATES)
    assert result.error == IpcError("rate_limit", "Try later", "retry", True)


def test_supervisor_caps_three_restarts_in_ten_minutes(app, tmp_path, monkeypatch):
    launches = tmp_path / "launches"
    command = [
        sys.executable, "-c",
        "import sys; open(sys.argv[1], 'a').write('launch\\n'); sys.exit(7)", str(launches),
    ]
    supervisor = CoreProcessSupervisor(tmp_path, command)
    monkeypatch.setattr(supervisor, "BACKOFF", (0.005, 0.005, 0.005))
    assert supervisor.RESTART_WINDOW == 600.0
    states = []
    finished = []
    supervisor.state_changed.connect(states.append)
    supervisor.finished.connect(lambda: finished.append(True))
    supervisor.start()
    try:
        eventually(lambda: states and states[-1].phase == "error")
        assert states[-1].restarts == 3
        assert states[-1].detail == "core_exit (7)"
        assert launches.read_text().splitlines() == ["launch"] * 4
        supervisor.retry()
        eventually(lambda: states[-1].detail.startswith("restart_window"))
        assert launches.read_text().splitlines() == ["launch"] * 4
    finally:
        supervisor.shutdown()
        eventually(lambda: finished)


def test_explicit_quit_sends_shutdown_and_waits_for_child(app, tmp_path, ipc_server):
    runtime, calls, _ = ipc_server
    descriptor = tmp_path / "ipc-runtime.json"
    release = tmp_path / "finish-shutdown"
    command = [
        sys.executable, "-c", """
import json, os, sys, time
from pathlib import Path
descriptor, release = map(Path, sys.argv[1:3])
tmp = descriptor.with_suffix('.tmp')
tmp.write_text(json.dumps(dict(port=int(sys.argv[3]), bearer=sys.argv[4], launch_id='core',
                               pid=os.getpid(), version='0.11.0')))
tmp.replace(descriptor)
while not release.exists():
    time.sleep(0.015)
descriptor.unlink()
""", str(descriptor), str(release), str(runtime.port), runtime.bearer,
    ]
    supervisor = CoreProcessSupervisor(tmp_path, command)
    window = MainWindow(supervisor)
    window.show()
    supervisor.start()
    try:
        eventually(lambda: window.status.toggle.isEnabled())
        window.quit_application()
        eventually(lambda: routes(calls)["shutdown"] == 1)
        assert descriptor.is_file()
        assert not window.exit_ready
        release.touch()
        eventually(lambda: window.exit_ready)
        assert not descriptor.exists()
    finally:
        release.touch()
        supervisor.shutdown()
        eventually(lambda: window.exit_ready)
        window.deleteLater()
        QApplication.processEvents()


def test_legacy_migration_requires_preview_and_uses_reviewed_plan(window, ipc_server):
    _, calls, _ = ipc_server
    window.status.toggle.click()
    eventually(lambda: not window._status["monitoring"] and window.status.toggle.isEnabled())
    window.tabs.setCurrentIndex(3)
    page = window.settings
    assert not page.apply.isEnabled()

    page.detect()
    eventually(lambda: page.preview.isEnabled())
    page.preview.click()
    eventually(lambda: any(dialog.isVisible() for dialog in window.findChildren(QMessageBox)))
    decision = next(dialog for dialog in window.findChildren(QMessageBox) if dialog.isVisible())
    assert not page.apply.isEnabled()
    decision.button(QMessageBox.StandardButton.Yes).click()
    eventually(lambda: page.apply.isEnabled())
    assert ("POST", "migration/plan", {"confirm_manual_stopped": True}) in calls

    page.apply.click()
    next(dialog for dialog in window.findChildren(QMessageBox) if dialog.isVisible()).button(
        QMessageBox.StandardButton.Yes).click()
    eventually(lambda: routes(calls)["migration/apply"] == 1 and not window._busy)
    assert ("POST", "migration/apply", {"plan_id": "planned"}) in calls

    page.rollback()
    next(dialog for dialog in window.findChildren(QMessageBox) if dialog.isVisible()).button(
        QMessageBox.StandardButton.Yes).click()
    eventually(lambda: routes(calls)["migration/rollback"] == 1 and not window._busy)
    assert ("POST", "migration/rollback", {"migration_id": "migration-test"}) in calls


def test_supervisor_reattaches_surviving_core_and_shuts_it_down(app, tmp_path):
    """After a GUI crash, a reopened GUI reattaches to the surviving core instead of stranding Stop/Quit."""
    release = tmp_path / "release-survivor"
    survivor = subprocess.Popen(
        [sys.executable, "-c",
         "from pathlib import Path; import sys, time\n"
         "p = Path(sys.argv[1])\n"
         "while not p.exists(): time.sleep(0.02)", str(release)],
    )
    seen = []

    class SurvivorHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append(("GET", self.path))
            body = json.dumps({"core_pid": survivor.pid}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            seen.append(("POST", self.path))
            if self.path == "/ipc/v1/shutdown":
                release.touch()
                survivor.wait(timeout=2)
            body = json.dumps({"shutdown": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    try:
        with ThreadingHTTPServer(("127.0.0.1", 0), SurvivorHandler) as srv:
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                (tmp_path / "ipc-runtime.json").write_text(json.dumps({
                    "port": srv.server_port, "bearer": "survive-secret",
                    "launch_id": "surviving-core", "pid": survivor.pid, "version": "0.11.0",
                }), encoding="utf-8")
                # Command exits non-zero if launched, proving supervisor attached instead of spawning a duplicate.
                supervisor = CoreProcessSupervisor(tmp_path, [sys.executable, "-c", "import sys; sys.exit(99)"])
                states, finished = [], []
                supervisor.state_changed.connect(states.append)
                supervisor.finished.connect(lambda: finished.append(True))
                supervisor.start()
                try:
                    eventually(lambda: any(s.phase == "ready" and s.runtime and s.runtime.pid == survivor.pid
                                           for s in states))
                finally:
                    supervisor.shutdown()
                    eventually(lambda: finished)
                assert ("POST", "/ipc/v1/shutdown") in seen
                assert survivor.wait(timeout=5) == 0
            finally:
                srv.shutdown()
    finally:
        release.touch()
        if survivor.poll() is None:
            survivor.kill()
            survivor.wait(timeout=2)


def test_soft_glass_nav_keyboard_drawer_and_theme_switch(window):
    # Keyboard left/right on gliding capsule nav switches tabs identically to pointer clicks.
    window.tabs.setCurrentIndex(0)
    QTest.keyClick(window.tabs.nav, Qt.Key.Key_Right)
    assert window.tabs.currentIndex() == 1
    QTest.keyClick(window.tabs.nav, Qt.Key.Key_Left)
    assert window.tabs.currentIndex() == 0

    # Collapsible diagnostics drawer toggles visibility and arrow glyph cleanly.
    assert not window._diag_collapse.isVisible()
    window.drawer.click()
    assert window._diag_collapse.isVisible()
    assert window.drawer.text().startswith("▾")
    window.drawer.click()
    assert not window._diag_collapse.isVisible()
    assert window.drawer.text().startswith("▸")

    # Switching light and dark Soft Glass palettes updates current_palette without errors.
    from desktop_ui.theme import DARK_PALETTE, LIGHT_PALETTE, current_palette

    window._theme = "dark"
    window.update_theme()
    assert current_palette() == DARK_PALETTE
    window._theme = "light"
    window.update_theme()
    assert current_palette() == LIGHT_PALETTE

    # SoftGlassSwitch keeps thumb position synchronized even when updated under QSignalBlocker.
    window.settings.render({"autostart": True, "theme": "light", "display_name": "测试电脑"})
    assert window.settings.autostart.isChecked() is True
    assert window.settings.autostart._pos == 1.0
    window.settings.render({"autostart": False, "theme": "light", "display_name": "测试电脑"})
    assert window.settings.autostart.isChecked() is False
    assert window.settings.autostart._pos == 0.0


def test_animated_tab_switches_controls_and_os_reduced_motion(window, monkeypatch):
    from PySide6.QtCore import QAbstractAnimation, QCoreApplication, QEvent, QPropertyAnimation
    from desktop_ui.controls import SoftGlassButton, SoftGlassSwitch
    from desktop_ui.motion import SCALE_PRESS, prefers_reduced_motion

    class _FakeAccessibility:
        def motionPreference(self):
            return Qt.MotionPreference.ReducedMotion

    class _FakeHints:
        def accessibility(self):
            return _FakeAccessibility()

    class _FakeApp:
        def styleHints(self):
            return _FakeHints()

    # OS reduced-motion preference is read safely without C++ wrapper lifetime errors.
    monkeypatch.delenv("AGENT_MONITOR_REDUCE_MOTION", raising=False)
    monkeypatch.setenv("QT_QPA_PLATFORM", "cocoa")
    assert isinstance(prefers_reduced_motion(), bool)
    monkeypatch.setattr("desktop_ui.motion.QApplication.instance", lambda: _FakeApp())
    assert prefers_reduced_motion() is True
    monkeypatch.undo()

    # Rapid round-trip tab switches under AGENT_MONITOR_REDUCE_MOTION=0 leave zero leaked animations/effects.
    monkeypatch.setenv("AGENT_MONITOR_REDUCE_MOTION", "0")
    assert prefers_reduced_motion() is False
    for idx in (0, 1, 0, 2, 1):
        window.tabs.setCurrentIndex(idx)
        QApplication.processEvents()
    eventually(lambda: window.tabs._fade_anim is None)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not window.tabs.findChildren(QPropertyAnimation, options=Qt.FindChildOption.FindDirectChildrenOnly)
    assert window.tabs.currentIndex() == 1
    assert all(window.tabs._stack.widget(i).graphicsEffect() is None for i in range(4))

    # SoftGlassSwitch and SoftGlassButton animated paths + Return/Space key gating.
    switch = SoftGlassSwitch("动画测试")
    btn = SoftGlassButton("确认")
    btn.setAutoDefault(False)
    btn.setDefault(False)
    switch.show()
    btn.show()
    try:
        switch.setChecked(True)
        eventually(lambda: switch._pos == 1.0)
        switch.setChecked(False)
        eventually(lambda: switch._pos == 0.0)

        targets = []
        orig_animate = btn._animate_scale

        def _track_scale(target):
            targets.append(target)
            orig_animate(target)

        monkeypatch.setattr(btn, "_animate_scale", _track_scale)

        QTest.keyPress(btn, Qt.Key.Key_Return)
        QTest.keyRelease(btn, Qt.Key.Key_Return)
        assert targets == [] and btn._anim.state() == QAbstractAnimation.State.Stopped and btn._scale == 1.0

        QTest.keyPress(btn, Qt.Key.Key_Space)
        assert SCALE_PRESS in targets and btn._anim.endValue() == SCALE_PRESS
        QTest.keyRelease(btn, Qt.Key.Key_Space)
        eventually(lambda: abs(btn._scale - 1.0) < 0.001)

        targets.clear()
        btn.setAutoDefault(True)
        QTest.keyPress(btn, Qt.Key.Key_Return)
        assert SCALE_PRESS in targets
        QTest.keyRelease(btn, Qt.Key.Key_Return)
        eventually(lambda: abs(btn._scale - 1.0) < 0.001)
    finally:
        switch.close()
        btn.close()
        switch.deleteLater()
        btn.deleteLater()
        QApplication.processEvents()


