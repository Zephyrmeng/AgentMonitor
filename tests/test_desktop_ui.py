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
from urllib.parse import urlsplit

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"
pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent, QTimer, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QSystemTrayIcon

from collector.pairing import build_pairing_uri
from desktop_runtime.pairing_uri import build_uri
from desktop_runtime.qr import MAX_QR_BYTES
from desktop_ui.app import DesktopApplication
from desktop_ui.ipc_client import CoreProcessSupervisor, CoreState
from desktop_ui.ipc_transport import Endpoint, IpcError, Runtime, request
from desktop_ui.main_window import MainWindow
from desktop_ui.pages_agents import AgentCardWidget
from desktop_ui.pages_devices import PairingDialog, RemotePairingDialog
from desktop_ui.qr_widget import QrCodeWidget
from desktop_ui.widgets import SoftGlassConfirmDialog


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
    existing = QApplication.instance()
    instance = existing if existing is not None else DesktopApplication([])
    instance.setQuitOnLastWindowClosed(False)
    return instance


@pytest.fixture
def ipc_server():
    agents = [
        dict(
            id=key, name=name, status=status, installed=status != "not_installed",
            can_enable=status == "not_enabled", can_repair=status == "error", can_disable=False,
            **(
                {"detail": "Managed hooks are missing.", "config_path": "/tmp/amc_secret123/hooks.json"}
                if status == "error" else {}
            ),
        )
        for key, name, status in [
            ("codex", "Codex CLI / Desktop", "awaiting_trust"),
            ("example0", "Agent D", "connected_idle"),
            ("claude", "Claude Code", "not_installed"),
            ("antigravity", "Antigravity", "connected_active"),
            ("example", "Agent E", "not_enabled"),
            ("example2", "Agent F", "error"),
        ]
    ]
    state = dict(
        monitoring=True, mode="lan", active_profile_id="lan-test",
        agents_connected=["antigravity"], agents_awaiting_trust=["codex"],
        paired_phone_count=1, recent_events=[{"kind": "run.started", "source": "codex_cli"}],
    )
    phones = [{"phone_id": "phone-test", "device_name": "测试手机", "last_seen_at": None, "revoked_at": None}]
    profiles_data = {
        "active_profile_id": "lan-test",
        "profiles": [{"mode": "lan", "profile_id": "lan-test", "label": None, "has_viewer_token": False}],
    }
    remote_viewer = {"token": None}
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
            payload = json.loads(body or b"{}")
            calls.append((self.command, route, payload))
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
                self.reply(profiles_data)
            elif route == "profiles/switch":
                pid = payload["profile_id"]
                match = next(item for item in profiles_data["profiles"] if item["profile_id"] == pid)
                profiles_data["active_profile_id"] = pid
                state["active_profile_id"] = pid
                state["mode"] = match["mode"]
                self.reply({"active_profile_id": pid, "mode": match["mode"]})
            elif route == "profiles/remote":
                ep = payload["endpoint"]
                wt = payload["write_token"]
                vt = payload.get("viewer_token")
                if "unreachable" in ep:
                    self.reply({"ok": False, "profile_id": None,
                                "detail": "Could not reach the relay. Verify the endpoint and HTTPS configuration."})
                elif wt == "bad-writer":
                    self.reply({"ok": False, "profile_id": None,
                                "detail": "The relay did not accept the collector credential for V1 events."})
                elif vt == "bad-viewer":
                    self.reply({"ok": False, "profile_id": None,
                                "detail": "The relay did not accept the viewer credential."})
                else:
                    parsed = urlsplit(ep)
                    origin = f"{parsed.scheme}://{parsed.netloc}"
                    label_val = payload.get("label") or parsed.hostname or "remote"
                    if vt:
                        remote_viewer["token"] = vt
                    existing = next(
                        (p for p in profiles_data["profiles"] if p["mode"] == "remote" and p.get("endpoint") == origin),
                        None,
                    )
                    if existing:
                        existing.update(label=label_val, has_viewer_token=bool(remote_viewer["token"]))
                        self.reply({"ok": True, "profile_id": existing["profile_id"], "updated": True})
                    else:
                        profiles_data["profiles"].append({
                            "mode": "remote", "profile_id": "remote-test", "endpoint": origin,
                            "label": label_val, "has_viewer_token": bool(remote_viewer["token"]),
                        })
                        self.reply({"ok": True, "profile_id": "remote-test", "updated": False})
            elif route == "profiles/remote-test/remote-qr":
                remote_prof = next(
                    (p for p in profiles_data["profiles"] if p["profile_id"] == "remote-test"), None
                )
                if not remote_prof or not remote_viewer["token"]:
                    self.reply({"code": "viewer_token_missing", "message": "Missing viewer token",
                                "action": "settings", "retryable": False}, 409)
                else:
                    uri = build_pairing_uri(
                        remote_prof["endpoint"], remote_viewer["token"], label=remote_prof["label"],
                    )
                    self.reply({"uri": uri, "origin": remote_prof["endpoint"], "label": remote_prof["label"]})
            elif route == "profiles/remote-test/delete":
                profiles_data["profiles"] = [
                    p for p in profiles_data["profiles"] if p["profile_id"] != "remote-test"
                ]
                profiles_data["active_profile_id"] = "lan-test"
                state["active_profile_id"] = "lan-test"
                state["mode"] = "lan"
                state["monitoring"] = False
                remote_viewer["token"] = None
                self.reply({"deleted": True, "profile_id": "remote-test",
                            "active_profile_id": "lan-test", "mode": "lan"})
            elif route == "network/interfaces":
                self.reply({"selected_ip": "", "interfaces": [{"name": "Wi-Fi", "ip": "192.0.2.23"}]})
            elif route == "settings":
                if self.command == "POST":
                    settings.update(payload)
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
            elif route == "updates/check":
                self.reply({"code": "rate_limit", "message": "Try later", "action": "retry", "retryable": True}, 429)
            elif route == "control/state":
                self.reply({"control_enabled": False, "device_scope": "control",
                            "online_controllable_clients": 0, "in_resume_grace": False,
                            "pending_actions": [], "has_controllable_phone": False})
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
            yield Runtime(server.server_port, "test-secret", os.getpid(), "launch-test"), calls, delay_offer, state
        finally:
            delay_offer.set()
            server.shutdown()
            runner.join()
    assert not errors


@pytest.fixture
def window(app, ipc_server):
    win = MainWindow()
    if isinstance(app, DesktopApplication):
        app.window = win
    win.show()
    win.set_core_state(CoreState("ready", 0, ipc_server[0]))
    try:
        eventually(lambda: win.status.toggle.isEnabled())
        yield win
    finally:
        if isinstance(app, DesktopApplication) and app.window is win:
            app.window = None
        win.quit_application()
        eventually(lambda: win.exit_ready)
        win.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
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


def test_pages_close_to_tray_dock_reopen_and_platform_tray_menu(app, window, ipc_server, monkeypatch):
    _, calls, _, _ = ipc_server
    assert [window.tabs.tabText(i) for i in range(4)] == ["状态", "Agent", "手机与连接", "设置"]
    assert window.status.toggle.text() == "停止监控"
    assert window.tray_toggle.text() == "停止监控"
    assert "开始运行" in window.status.events.text()
    window.close()
    assert not window.isVisible()
    assert not window.exit_ready
    assert not (routes(calls).keys() & {"monitoring/stop", "shutdown"})

    # macOS Dock click (ApplicationActivate) reveals a hidden window when not quitting.
    if isinstance(app, DesktopApplication):
        QApplication.sendEvent(app, QEvent(QEvent.Type.ApplicationActivate))
        assert window.isVisible()
        window.close()
        assert not window.isVisible()

    # Windows/Linux single-click Trigger wakes the window; macOS requires DoubleClick.
    monkeypatch.setattr("desktop_ui.main_window.sys.platform", "win32")
    window._tray_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert window.isVisible()
    non_mac = MainWindow()
    try:
        assert non_mac.menuBar().actions() == []
    finally:
        non_mac.tray.hide()
        non_mac.timer.stop()
        non_mac.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    monkeypatch.undo()

    # First non-offscreen close to a visible tray shows the background tip exactly once per run.
    shown_tips = []
    monkeypatch.setenv("QT_QPA_PLATFORM", "cocoa")
    monkeypatch.setattr("desktop_ui.main_window.QGuiApplication.platformName", lambda: "cocoa")
    monkeypatch.setattr(window.tray, "isVisible", lambda: True)
    monkeypatch.setattr(window.tray, "showMessage", lambda title, msg, *a: shown_tips.append((title, msg)))
    window.close()
    window.reveal()
    window.close()
    window.reveal()
    assert shown_tips == [("AgentMonitor", "已退回状态栏后台监控，点击图标可重新打开主窗口。")]
    monkeypatch.undo()

    QTest.mouseClick(window.status.toggle, Qt.MouseButton.LeftButton)
    eventually(lambda: window.status.toggle.text() == "开启监控" and window.status.toggle.isEnabled())
    assert window.isVisible()
    window.tray_toggle.trigger()
    eventually(lambda: window.status.toggle.text() == "停止监控")
    assert routes(calls)["monitoring/stop"] == routes(calls)["monitoring/start"] == 1


def test_agent_status_error_detail_and_codex_dual_guidance(window):
    window.tabs.setCurrentIndex(1)
    eventually(lambda: len(window.agents.widget.findChildren(AgentCardWidget)) == 6)
    labels = {lbl.text()[2:] for lbl in window.agents.widget.findChildren(QLabel) if lbl.property("pill")}
    assert labels == {"未安装", "未启用", "等待信任确认", "已接入，等待活动", "运行中", "异常"}
    texts = [lbl.text() for lbl in window.agents.widget.findChildren(QLabel)]
    assert any("Codex CLI" in t and "/hooks" in t and "Codex Desktop" in t and "Settings → Hooks" in t for t in texts)
    assert any("托管的 Hook 条目缺失" in t and "[凭据已隐藏]" in t and "amc_secret123" not in t for t in texts)
    controls = {btn.accessibleName(): btn for btn in window.agents.widget.findChildren(QPushButton) if btn.accessibleName()}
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


def test_pair_modal_three_step_guidance_auto_start_and_revoke(window, ipc_server):
    _, calls, _, _ = ipc_server
    # Stop monitoring first -> DevicesPage switches primary button to "开启监控并连接手机" and auto-starts on click.
    window.status.toggle.click()
    eventually(lambda: window.status.toggle.text() == "开启监控" and not window._busy)
    window.tabs.setCurrentIndex(2)
    eventually(lambda: window.devices.add.text() == "开启监控并连接手机")
    assert "二选一投递" in window.devices.mode_note.text()

    window.devices.add.click()
    eventually(lambda: isinstance(window.devices.dialog, PairingDialog) and window.devices.dialog.findChild(QrCodeWidget))
    dialog = window.devices.dialog
    assert dialog.isModal()
    assert routes(calls)["monitoring/start"] == 1 and routes(calls)["pair/start"] == 1
    dialog_texts = [lbl.text() for lbl in dialog.findChildren(QLabel)]
    assert any("3. 在手机确认卡片上点「确认连接」" in t and "请勿提前关闭" in t for t in dialog_texts)
    assert dialog.close_btn.text() == "取消本次配对"
    assert not dialog.close_btn.autoDefault() and not dialog.close_btn.isDefault()
    assert dialog.close_btn.focusPolicy() == Qt.FocusPolicy.TabFocus
    assert not dialog.close_btn.hasFocus()
    assert dialog.countdown.text().startswith("剩余时间 ")
    assert dialog.findChild(QrCodeWidget).matrix is not None

    dialog.close()
    eventually(lambda: routes(calls)["pair/cancel"] == 1 and window.devices.dialog is None)
    revoke = clicks(window.devices.widget, "解除配对")
    revoke.click()
    decision = window.findChild(SoftGlassConfirmDialog)
    assert decision is not None
    decision.confirm_button.click()
    eventually(lambda: routes(calls)["phones/phone-test/revoke"] == 1)
    eventually(lambda: not any(btn.isVisible() and btn.text() == "解除配对"
                               for btn in window.devices.widget.findChildren(QPushButton)))
    eventually(lambda: window.status.phones.text().endswith("0"))


def test_close_pairing_while_start_request_is_in_flight_does_not_block(window, ipc_server):
    _, calls, release, _ = ipc_server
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


def test_remote_profile_errors_switch_qr_dialog_and_delete(window, ipc_server):
    _, calls, _, _ = ipc_server
    window.tabs.setCurrentIndex(3)
    page = window.settings
    button_texts = {btn.text() for btn in page.widget.findChildren(QPushButton)}
    assert not (button_texts & {"检测旧安装", "预览计划", "备份并迁移", "回滚迁移"})

    # Specific Chinese probe error mapping.
    page.endpoint.setText("https://unreachable.example.com")
    page.write_token.setText("amc_valid_writer_token")
    clicks(page.widget, "测试连接并保存").click()
    eventually(lambda: "无法访问远程中继" in page.remote_feedback.text() and not window._busy)

    page.endpoint.setText("https://relay.example.com")
    page.write_token.setText("bad-writer")
    clicks(page.widget, "测试连接并保存").click()
    eventually(lambda: "拒绝了写入凭据" in page.remote_feedback.text() and not window._busy)

    # Save without viewer token -> endpoint echoed (tokens never echoed), quick switch appears.
    page.write_token.setText("amc_valid_writer_token")
    clicks(page.widget, "测试连接并保存").click()
    eventually(lambda: page.switch_remote_btn.isVisible() and page.delete_remote_btn.isVisible() and not window._busy)
    assert page.endpoint.text() == "https://relay.example.com"
    assert page.write_token.text() == "" and page.viewer_token.text() == ""

    page.switch_remote_btn.click()
    eventually(lambda: routes(calls)["profiles/switch"] == 1 and not window._busy)

    # Devices page in remote mode without viewer token prompts jumping back to Settings.
    window.tabs.setCurrentIndex(2)
    eventually(lambda: window.devices.hero_title.text() == "扫码连接远程中继")
    assert window.devices.add.text() == "前往设置补充查看凭据"
    window.devices.add.click()
    assert window.tabs.currentIndex() == 3

    # Upsert viewer token -> Devices page generates native v=1 RemotePairingDialog.
    page.write_token.setText("amc_valid_writer_token")
    page.viewer_token.setText("amv_valid_viewer_token")
    clicks(page.widget, "测试连接并保存").click()
    eventually(lambda: "已更新" in page.remote_feedback.text() and not window._busy)

    window.tabs.setCurrentIndex(2)
    eventually(lambda: window.devices.add.text() == "生成远程配对二维码")
    window.devices.add.click()
    eventually(lambda: isinstance(window.devices.dialog, RemotePairingDialog))
    rdialog = window.devices.dialog
    assert "长期只读凭据" in rdialog.warn_banner.text()
    assert "v=1" in rdialog.uri and "amv_valid_viewer_token" in rdialog.uri and "amc_" not in rdialog.uri
    assert rdialog.findChild(QrCodeWidget).matrix is not None
    rdialog.close()
    eventually(lambda: window.devices.dialog is None)

    # Delete remote profile with confirmation -> safely switches back to LAN.
    window.tabs.setCurrentIndex(3)
    eventually(lambda: page.delete_remote_btn.isVisible())
    page.delete_remote_btn.click()
    decision = next(d for d in window.findChildren(SoftGlassConfirmDialog) if d.isVisible())
    decision.confirm_button.click()
    eventually(lambda: routes(calls)["profiles/remote-test/delete"] == 1 and not window._busy)
    assert page.endpoint.text() == ""
    assert not page.delete_remote_btn.isVisible()


def test_cold_start_checklist_awaiting_trust_and_clickable_tiles(window, ipc_server):
    _, _, _, state = ipc_server
    # Initial fixture has antigravity connected + monitoring=True + 1 paired phone -> checklist hidden, codex awaiting shown.
    assert not window.status.onboarding_card.isVisible()
    assert window.status.agents.text() == "Antigravity、Codex CLI / Desktop（待信任）"

    # Cold-start state: no connected agent (only codex awaiting_trust), monitoring stopped, 0 phones.
    state.update(monitoring=False, mode="lan", agents_connected=[], agents_awaiting_trust=["codex"], paired_phone_count=0)
    window.refresh()
    eventually(lambda: window.status.onboarding_card.isVisible())
    assert window.status.agents.text() == "Codex CLI / Desktop（待信任）"
    assert window.status.onboarding_chip.text() == "0 / 3 已完成"

    # Checklist buttons and clickable meta_tiles navigate cleanly.
    window.status.step_agents_btn.click()
    assert window.tabs.currentIndex() == 1
    window.tabs.setCurrentIndex(0)
    window.status.step_devices_btn.click()
    assert window.tabs.currentIndex() == 2
    window.tabs.setCurrentIndex(0)
    QTest.mouseClick(window.status.agents_tile, Qt.MouseButton.LeftButton)
    assert window.tabs.currentIndex() == 1
    window.tabs.setCurrentIndex(0)
    QTest.mouseClick(window.status.phones_tile, Qt.MouseButton.LeftButton)
    assert window.tabs.currentIndex() == 2


def test_ipc_bypasses_proxies_and_preserves_structured_errors(ipc_server, monkeypatch):
    runtime, _, _, _ = ipc_server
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
    runtime, calls, _, _ = ipc_server
    descriptor = tmp_path / "ipc-runtime.json"
    release = tmp_path / "finish-shutdown"
    command = [
        sys.executable, "-c", """
import json, os, sys, time
from pathlib import Path
descriptor, release = map(Path, sys.argv[1:3])
tmp = descriptor.with_suffix('.tmp')
tmp.write_text(json.dumps(dict(port=int(sys.argv[3]), bearer=sys.argv[4], launch_id='core',
                               pid=os.getpid(), version='1.3.1')))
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
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()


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
                    "launch_id": "surviving-core", "pid": survivor.pid, "version": "1.3.1",
                }), encoding="utf-8")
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

    # Collapsible diagnostics drawer now lives cleanly inside Settings -> 维护与诊断.
    window.tabs.setCurrentIndex(3)
    assert not window._diag_collapse.isVisible()
    window.drawer.click()
    assert window._diag_collapse.isVisible()
    assert window.drawer.isChecked()
    eventually(lambda: window.drawer.chevron_angle() >= 179.0)
    assert "core: ready" in window.diagnostics.toPlainText()
    window.drawer.click()
    assert not window.drawer.isChecked()
    eventually(lambda: not window._diag_collapse.isVisible())
    assert window.drawer.chevron_angle() <= 1.0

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
    from PySide6.QtCore import QAbstractAnimation, QCoreApplication, QPropertyAnimation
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

    monkeypatch.delenv("AGENT_MONITOR_REDUCE_MOTION", raising=False)
    monkeypatch.setenv("QT_QPA_PLATFORM", "cocoa")
    assert isinstance(prefers_reduced_motion(), bool)
    monkeypatch.setattr("desktop_ui.motion.QApplication.instance", lambda: _FakeApp())
    assert prefers_reduced_motion() is True
    monkeypatch.undo()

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
        assert targets == [] and not btn._scale_spring.running and btn._scale == 1.0

        QTest.keyPress(btn, Qt.Key.Key_Space)
        assert SCALE_PRESS in targets and btn._scale_spring.target == SCALE_PRESS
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
