"""Offscreen Qt control-plane tests: IPC methods, settings card, device scopes, chips, audit log."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from desktop_runtime.pairing_uri import build_uri
from desktop_ui.app import DesktopApplication
from desktop_ui.control_audit_dialog import ControlAuditDialog, normalize_audit_entries
from desktop_ui.control_settings_card import ControlSettingsSection
from desktop_ui.ipc_client import CoreState, IpcClient
from desktop_ui.ipc_transport import Endpoint, IpcError, Runtime, format_ipc_error_text, request
from desktop_ui.main_window import MainWindow


def eventually(test, timeout=6500):
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if test():
            return
        time.sleep(0.01)
    assert test()


def routes(calls):
    return Counter(call[1] for call in calls)


def bodies(calls, route):
    return [call[2] for call in calls if call[1] == route]


def pairing_uri(exp):
    return build_uri(device_id="830ff514-d524-4ef9-b9c7-9071496ff45c", name="书房 Test Computer",
                     host="192.0.2.23", port=8765, fp="sha256:" + "A" * 43, secret="B" * 42 + "A", exp=exp)


@pytest.fixture(scope="module")
def app():
    existing = QApplication.instance()
    instance = existing if existing is not None else DesktopApplication([])
    instance.setQuitOnLastWindowClosed(False)
    return instance


def test_pairing_dialog_survives_theme_switches(app):
    from desktop_ui._devices_dialogs import PairingDialog
    from desktop_ui.theme import apply_theme, current_palette

    previous_theme = "dark" if current_palette().dark else "light"
    parent = QWidget()
    dialog = PairingDialog(parent)
    try:
        dialog.show()
        assert apply_theme(app, "dark").dark is True
        assert apply_theme(app, "light").dark is False
        assert dialog.layout() is not None
    finally:
        dialog.close()
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        apply_theme(app, previous_theme)


@pytest.fixture
def ipc_server():
    phones = [
        {"phone_id": "phone-1", "device_name": "工作手机", "last_seen_at": None, "revoked_at": None, "scope": "read_only"},
        {"phone_id": "phone-2", "device_name": "备用机", "last_seen_at": None, "revoked_at": None, "scope": "answer_only"},
        {"phone_id": "phone-3", "device_name": "平板", "last_seen_at": None, "revoked_at": None, "scope": "control"},
        {"phone_id": "phone-gone", "device_name": "离线手机", "last_seen_at": None, "revoked_at": None, "scope": "answer_only"},
        {"phone_id": "phone-old", "device_name": "旧手机", "last_seen_at": None, "revoked_at": 1, "scope": "control"},
    ]
    status = {"monitoring": True, "mode": "lan", "active_profile_id": "lan-test", "agents_connected": [],
              "paired_phone_count": 4, "board_summary": {}, "recent_events": []}
    profiles = {"active_profile_id": "lan-test", "profiles": [
        {"mode": "lan", "profile_id": "lan-test", "label": None, "has_viewer_token": False}]}
    control = {"control_enabled": False, "has_controllable_phone": True, "online_controllable_clients": 0,
               "pending_actions": [], "in_resume_grace": False}
    state = {"audit_entries": [], "audit_fail": False}
    calls, errors = [], []
    gate = threading.Event()
    gate.set()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.dispatch()

        def do_POST(self):
            self.dispatch()

        def dispatch(self):
            headers = (self.headers.get("Authorization"), self.headers.get("Host"),
                       self.headers.get("Origin"))
            if headers != ("Bearer test-secret", f"127.0.0.1:{self.server.server_port}", None):
                errors.append("Invalid authorization, Host or Origin")
                self.reply({"code": "denied"}, 403)
                return
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            payload = json.loads(raw) if raw else {}
            parts = urlsplit(self.path)
            assert parts.path.startswith("/ipc/v1/")
            route = parts.path.removeprefix("/ipc/v1/")
            query = {key: value[0] for key, value in parse_qs(parts.query).items()}
            calls.append((self.command, route, payload, query))
            if route == "status":
                self.reply(status)
            elif route == "phones":
                self.reply({"phones": phones})
            elif route == "profiles":
                self.reply(profiles)
            elif route == "settings":
                self.reply({"autostart": False, "theme": "system", "display_name": "测试电脑"})
            elif route == "network/interfaces":
                self.reply({"selected_ip": "", "interfaces": []})
            elif route == "control/state":
                gate.wait(5)
                self.reply(control)
            elif route == "control/audit":
                if state["audit_fail"]:
                    self.reply({"code": "audit_unavailable", "message": "Audit store offline"}, 503)
                else:
                    self.reply({"entries": state["audit_entries"]})
            elif route == "control/toggle":
                enabled = payload.get("enabled") is True
                control.update(control_enabled=enabled,
                               online_controllable_clients=1 if enabled else 0)
                extra = {} if enabled else {"handed_back": ["act-1", "act-2"]}
                self.reply({**control, **extra})
            elif route == "pair/start":
                exp = int(time.time()) + 300
                self.reply({"uri": pairing_uri(exp), "exp": exp})
            elif route == "pair/cancel":
                self.reply({"cancelled": True})
            elif route.startswith("devices/") and route.endswith("/scope"):
                phone = next((item for item in phones
                              if route == f"devices/{item['phone_id']}/scope"), None)
                if phone is None or phone["phone_id"] == "phone-gone":
                    self.reply({"code": "phone_not_found", "message": "Phone not found",
                                "retryable": False}, 404)
                else:
                    phone["scope"] = payload["scope"]
                    self.reply({"phone_id": phone["phone_id"], "scope": phone["scope"]})
            else:
                errors.append(f"Unexpected route {route}")
                self.reply({"code": "unexpected"}, 404)

        def reply(self, data, status_code=200):
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        runner = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        runner.start()
        try:
            yield {"runtime": Runtime(server.server_port, "test-secret", os.getpid(), "launch-test"),
                   "calls": calls, "control": control, "state": state, "gate": gate}
        finally:
            gate.set()
            server.shutdown()
            runner.join()
    assert not errors


@pytest.fixture
def window(app, ipc_server):
    win = MainWindow()
    if isinstance(app, DesktopApplication):
        app.window = win
    win.show()
    win.set_core_state(CoreState("ready", 0, ipc_server["runtime"]))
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


def test_ipc_client_control_endpoints_and_local_validation(app, ipc_server):
    calls = ipc_server["calls"]
    client = IpcClient()
    client.runtime = ipc_server["runtime"]
    results = []
    try:
        client.toggle_control(True, results.append, reason="user_ui")
        client.set_device_scope("phone-1", "answer_only", results.append)
        client.get_control_state(results.append)
        client.get_control_audit(limit=50, callback=results.append)
        client.start_pairing(results.append, initial_scope="control")
        eventually(lambda: len(results) == 5)
        assert all(result.error is None for result in results)
    finally:
        client.deleteLater()
    assert ("POST", "control/toggle", {"enabled": True, "reason": "user_ui"}, {}) in calls
    assert ("POST", "devices/phone-1/scope", {"scope": "answer_only"}, {}) in calls
    assert ("GET", "control/state", {}, {}) in calls
    assert ("GET", "control/audit", {}, {"limit": "50"}) in calls
    assert ("POST", "pair/start", {"initial_scope": "control"}, {}) in calls

    before = len(calls)
    for bad in ("../bad", "", "a/b"):
        result = request(ipc_server["runtime"], Endpoint.DEVICE_SCOPE,
                         {"scope": "read_only"}, item=bad)
        assert result.error is not None and result.error.code == "invalid_request"
    assert len(calls) == before

    audit_error = IpcError("audit_unavailable", "offline")
    assert "控制审计日志暂不可用" in format_ipc_error_text(Endpoint.CONTROL_AUDIT, audit_error)
    missing = IpcError("phone_not_found", "missing")
    assert "未找到该手机记录" in format_ipc_error_text(Endpoint.DEVICE_SCOPE, missing)


def test_control_settings_section_render_optimistic_rollback_and_handback(app):
    host = QWidget()
    toggles = []
    section = ControlSettingsSection(
        lambda target, rollback: toggles.append((target, rollback)), lambda: None, parent_widget=host)
    section.attach_to(QVBoxLayout(host))
    try:
        assert section.control_enabled is False and not section.toggle_switch.isChecked()
        assert "已关闭 · 仅只读" in section.status_pill.text()

        section.render({"control_enabled": True, "has_controllable_phone": False})
        assert "前往「手机与连接」" in section.state_banner.text()
        assert section.state_banner._own_label.property("bannerTone") == "warn"

        section.render({"control_enabled": True, "has_controllable_phone": True,
                        "online_controllable_clients": 1,
                        "pending_actions": [{"action_id": "a-1"}, {"action_id": "a-2"}]})
        assert "在线可控制设备 1 台" in section.state_banner.text()
        assert "挂起请求 2 条" in section.state_banner.text()
        assert section.status_pill.text() == "● 已开启"

        section.render({"control_enabled": False})
        assert "已关闭 · 仅只读" in section.status_pill.text()
        section.toggle_switch.click()
        assert toggles[-1][0] is True
        assert section.control_enabled is True and section.toggle_switch.isChecked()
        assert section.status_pill.text() == "● 已开启"
        toggles[-1][1]()
        assert section.control_enabled is False and not section.toggle_switch.isChecked()
        assert "已关闭 · 仅只读" in section.status_pill.text()
        section.render({"control_enabled": False}, handed_back_count=2)
        assert "已将 2 条挂起请求交还本地处理" in section.state_banner.text()
    finally:
        host.deleteLater()


def test_devices_pairing_scope_and_downgrade_flow(window, ipc_server):
    page, calls = window.devices, ipc_server["calls"]
    window.tabs.setCurrentIndex(2)
    eventually(lambda: page.hero_title.text() == "添加新手机" and not window._busy)

    page.render_profiles({"active_profile_id": "remote-x", "profiles": [
        {"mode": "remote", "profile_id": "remote-x", "label": "自建", "has_viewer_token": True}]})
    assert page.pair_scope_row_wrap.isHidden()
    page.render_profiles({"active_profile_id": "lan-test", "profiles": [
        {"mode": "lan", "profile_id": "lan-test", "label": None, "has_viewer_token": False}]})
    assert not page.pair_scope_row_wrap.isHidden()

    index = page.initial_scope.findData("answer_only")
    assert index >= 0 and page.initial_scope.itemText(index) == "仅回复提问"
    page.initial_scope.setCurrentIndex(index)
    page.add.click()
    eventually(lambda: routes(calls)["pair/start"] == 1 and page.dialog is not None)
    assert bodies(calls, "pair/start")[-1] == {"initial_scope": "answer_only"}
    page.dialog.close()
    eventually(lambda: page.dialog is None)

    eventually(lambda: {"phone-1", "phone-2", "phone-3"} <= set(page._phone_rows)
               and not window._busy)
    rows = page._phone_rows
    assert "phone-old" not in rows
    assert [rows[f"phone-{i}"].scope_combo.currentData() for i in (1, 2, 3)] == [
        "read_only", "answer_only", "control"]
    assert all(rows[f"phone-{i}"].scope_combo.isEnabled() for i in (1, 2, 3))

    def switch(phone_id, scope):
        row = page._phone_rows[phone_id]
        target_index = row.scope_combo.findData(scope)
        row.scope_combo.setCurrentIndex(target_index)
        row.scope_combo.activated.emit(target_index)

    switch("phone-1", "control")
    eventually(lambda: routes(calls)["devices/phone-1/scope"] == 1 and not window._busy)
    assert bodies(calls, "devices/phone-1/scope") == [{"scope": "control"}]
    eventually(lambda: page._phone_rows["phone-1"].scope_combo.currentData() == "control")

    switch("phone-1", "read_only")
    eventually(lambda: len(bodies(calls, "devices/phone-1/scope")) == 2 and not window._busy)
    assert bodies(calls, "devices/phone-1/scope") == [
        {"scope": "control"}, {"scope": "read_only"}]

    assert page._phone_rows["phone-gone"].scope_combo.currentData() == "answer_only"
    switch("phone-gone", "control")
    eventually(lambda: len(bodies(calls, "devices/phone-gone/scope")) == 1 and not window._busy)
    assert bodies(calls, "devices/phone-gone/scope") == [{"scope": "control"}]
    eventually(lambda: page._phone_rows["phone-gone"].scope_combo.currentData() == "answer_only")
    assert "未找到该手机记录" in window.feedback.text()


def test_main_window_toggle_syncs_control_panels(window, ipc_server):
    calls, gate = ipc_server["calls"], ipc_server["gate"]
    section, devices = window.settings.control, window.devices
    eventually(lambda: not window._busy and not window._pending)
    assert section.control_enabled is False and "已关闭 · 仅只读" in section.status_pill.text()
    assert "只读" in window.mode_chip.text()

    section.toggle_switch.click()
    eventually(lambda: "控制已开启" in window.mode_chip.text()
               and not window._busy and not window._pending)
    assert section.status_pill.text() == "● 已开启"
    assert devices.control_summary_pill.text() == "● 控制已开启"
    assert bodies(calls, "control/toggle") == [{"enabled": True}]

    before = routes(calls)
    gate.clear()
    try:
        section.toggle_switch.click()
        eventually(lambda: devices.control_summary_pill.text() == "○ 控制已关闭 · 仅只读"
                   and not window._busy)
        assert "已将 2 条挂起请求交还本地处理" in section.state_banner.text()
        assert "只读" in window.mode_chip.text() and "控制已开启" not in window.mode_chip.text()
        assert bodies(calls, "control/toggle")[-1] == {"enabled": False}
    finally:
        gate.set()
    eventually(lambda: routes(calls)["status"] > before["status"]
               and routes(calls)["phones"] > before["phones"]
               and routes(calls)["control/state"] > before["control/state"])


def test_normalize_audit_entries_merges_pending_outcome_and_redacts():
    assert normalize_audit_entries([]) == []
    merged = normalize_audit_entries([
        {"audit_id": "a-1", "phase": "pending", "kind": "approve", "phone_id": "phone-1",
         "recorded_at": "2026-12-08T10:00:00Z"},
        {"audit_id": "a-1", "phase": "outcome", "status": "applied",
         "recorded_at": "2026-12-08T10:00:00.250Z"},
    ], {"phone-1": "工作手机"})[0]
    assert merged["elapsed_text"] == "250 ms" and merged["status_text"] == "已生效"
    assert merged["action_text"] == "批准" and merged["device_text"] == "工作手机"

    slow = normalize_audit_entries([
        {"audit_id": "a-2", "phase": "pending", "kind": "reply", "recorded_at": "2026-12-08T10:00:00Z"},
        {"audit_id": "a-2", "phase": "outcome", "status": "rejected", "recorded_at": "2026-12-08T10:00:02.500Z"},
    ])[0]
    assert slow["elapsed_text"] == "2.50 s"
    flat = normalize_audit_entries([{"audit_id": "a-3", "status": "expired", "kind": "cancel"}])[0]
    assert flat["elapsed_text"] == "—" and flat["device_text"] == "本机桌面"
    assert flat["status_text"] == "已过期" and flat["action_text"] == "中止"

    secret = normalize_audit_entries([{
        "audit_id": "a-4", "status": "applied", "kind": "approve", "phone_id": "0123456789abcdef",
        "summary": "回放 amc_secret123 与 Bearer tok_abc 的 agentmonitor://pair?v=2&t=1",
    }])[0]
    assert secret["device_text"] == "0123456789ab"
    text = secret["detail_text"]
    assert "[凭据已隐藏]" in text and "[配对串已隐藏]" in text
    assert "amc_secret123" not in text and "tok_abc" not in text
    assert "agentmonitor://" not in text

    statuses = {"applied": "已生效", "rejected": "已拒绝", "expired": "已过期", "conflict": "已由本地处理",
                "already_resolved": "已由本地处理", "unknown": "结果不确定"}
    rows = normalize_audit_entries([{"audit_id": key, "status": key} for key in statuses])
    assert {row["status_code"]: row["status_text"] for row in rows} == statuses

    actions = {"approve": "批准", "deny": "拒绝", "reply": "回复", "cancel": "中止"}
    rows = normalize_audit_entries([{"audit_id": key, "kind": key} for key in actions])
    assert {row["action_text"] for row in rows} == set(actions.values())

    events = normalize_audit_entries([
        {"audit_id": "ev-on", "event_type": "control_toggled", "control_enabled": True},
        {"audit_id": "ev-off", "event_type": "control_toggled", "control_enabled": False},
        {"audit_id": "ev-scope", "event_type": "device_scope_updated", "scope": "control"},
    ])
    assert {row["detail_text"] for row in events} == {
        "远程控制已开启", "远程控制已关闭", "权限更新为可控制"}
    assert all(row["status_text"] == "状态记录" for row in events)
    assert {row["action_text"] for row in events} == {"总开关变更", "设备权限变更"}


def test_control_audit_dialog_empty_refresh_error_and_redaction(app, ipc_server):
    calls, state = ipc_server["calls"], ipc_server["state"]

    def fetch(limit, callback):
        callback(request(ipc_server["runtime"], Endpoint.CONTROL_AUDIT, {"limit": limit}))

    dialog = ControlAuditDialog(None, fetch)
    try:
        assert dialog.count_label.text() == "共 0 条记录"
        assert not dialog.empty_label.isHidden()
        assert "暂无控制审计记录" in dialog.empty_label.text()

        state["audit_entries"] = [
            {"audit_id": "s-1", "status": "applied", "kind": "approve", "phone_id": "phone-1",
             "summary": "确认 amc_secret123 与 Bearer tok_abc 后继续"},
            {"audit_id": "s-2", "status": "rejected", "kind": "deny",
             "source": "agentmonitor://pair?v=2&secret=1", "detail": "已拒绝"},
        ]
        dialog.refresh_btn.click()
        assert dialog.count_label.text() == "共 2 条记录"
        text = " ".join(label.text() for label in dialog.findChildren(QLabel))
        assert "amc_secret123" not in text and "tok_abc" not in text
        assert "agentmonitor://pair" not in text
        assert "[凭据已隐藏]" in text and "[配对串已隐藏]" in text

        state["audit_fail"] = True
        dialog.refresh_btn.click()
        assert "控制审计日志暂不可用" in dialog.error_banner.text()

        audits = [call for call in calls if call[1] == "control/audit"]
        assert audits and all(call[0] == "GET" and call[3] == {"limit": "100"}
                              for call in audits)
    finally:
        dialog.reject()
        dialog.deleteLater()
