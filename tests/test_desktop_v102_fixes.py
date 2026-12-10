"""Regression tests for v1.0.2 Mac desktop & runtime UX/networking fixes."""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from desktop_runtime.diagnostics import VERSION
from desktop_runtime.pairing_uri import valid_name
from platform_adapters.network import (
    LanInterface,
    firewall_hints,
    is_virtual_address,
    list_lan_interfaces,
    select_preferred_interface,
)
from platform_adapters.secrets import SecretStore


def _require_desktop_core():
    pytest.importorskip("cryptography")
    from desktop_runtime.core import DesktopCore, _default_display_name

    return DesktopCore, _default_display_name


def _adapter(name: str, value, index: int = 1, description: str = ""):
    return SimpleNamespace(name=name, nice_name=description, index=index, ips=[SimpleNamespace(ip=value)])


def test_tun_fake_ip_filtered_and_physical_interface_preferred(monkeypatch, tmp_path):
    assert is_virtual_address("198.18.0.1") is True
    assert is_virtual_address("198.19.255.254") is True
    assert is_virtual_address("192.168.31.70") is False

    adapters = [
        _adapter("lo0", "127.0.0.1", 1),
        _adapter("awdl0", ("fe80::10", 0, 8), 8),
        _adapter("llw0", ("fe80::20", 0, 9), 9),
        _adapter("utun4", "198.18.0.1", 15),
        _adapter("en5", "198.18.0.2", 16),  # Fake-IP bound even on non-utun name
        _adapter("en0", ("fe80::aede:48ff:fe00:1122", 0, 4), 4),
        _adapter("en0", "192.168.31.70", 4),
    ]
    # Simulate Clash/Surge TUN hijacking the default route to 198.18.0.1
    monkeypatch.setattr("platform_adapters.network._default_addresses", lambda: {"198.18.0.1"})

    physical = list_lan_interfaces(adapters=adapters)
    assert LanInterface("en0", "192.168.31.70", 4) in physical
    assert all(not item.name.startswith("utun") and not is_virtual_address(item.address) for item in physical)

    all_ifaces = list_lan_interfaces(adapters=adapters, include_virtual=True)
    preferred = select_preferred_interface(all_ifaces)
    assert preferred == LanInterface("en0", "192.168.31.70", 4)
    assert "AgentMonitor" in firewall_hints()[0]

    DesktopCore, _ = _require_desktop_core()
    monkeypatch.setattr(
        "platform_adapters.network.list_lan_interfaces",
        lambda *, include_virtual=False, adapters=adapters: (
            all_ifaces if include_virtual else physical
        ),
    )
    core = DesktopCore(
        tmp_path / "data",
        secret_store=SecretStore(tmp_path / "sec", use_keychain=False),
        advertise=False,
    )
    core._initialize()
    listing = core.interfaces()["interfaces"]
    by_key = {(i["name"], i["ip"]): i for i in listing}
    assert by_key[("en0", "192.168.31.70")]["is_default"] is True
    assert by_key[("en0", "192.168.31.70")]["is_virtual"] is False
    assert by_key[("utun4", "198.18.0.1")]["is_default"] is False
    assert by_key[("utun4", "198.18.0.1")]["is_virtual"] is True


def test_default_display_name_uses_sanitized_hostname_and_fallbacks(tmp_path):
    DesktopCore, _default_display_name = _require_desktop_core()
    assert _default_display_name(platform="darwin", hostname="Zephyrs-MacBook-Pro.local") == "Zephyrs-MacBook-Pro"
    assert _default_display_name(platform="darwin", hostname="Studio-Mac.LAN") == "Studio-Mac"
    assert _default_display_name(platform="darwin", hostname="localhost") == "My Mac"
    assert _default_display_name(platform="linux", hostname="localhost.localdomain") == "AgentMonitor Host"
    assert _default_display_name(platform="win32", hostname="") == "AgentMonitor Host"
    long_host = "A" * 60 + ".local"
    trimmed = _default_display_name(platform="darwin", hostname=long_host)
    assert len(trimmed) == 40 and valid_name(trimmed)

    core = DesktopCore(
        tmp_path / "data",
        secret_store=SecretStore(tmp_path / "sec", use_keychain=False),
        advertise=False,
    )
    core._initialize()
    assert valid_name(core.display_name)
    assert core.display_name != "Agent Monitor"


def test_secret_store_reports_honest_storage_kind(tmp_path, monkeypatch):
    file_store = SecretStore(tmp_path / "file_sec", use_keychain=False)
    assert file_store.storage_kind() == ("dpapi_file" if os.name == "nt" else "protected_file")

    kc_store = SecretStore(tmp_path / "kc_sec", use_keychain=False)
    monkeypatch.setattr(kc_store, "_keychain", True)
    monkeypatch.setattr(kc_store, "_can_persist_in_keychain", lambda: True)
    assert kc_store.storage_kind() == "keychain"

    DesktopCore, _ = _require_desktop_core()
    core = DesktopCore(tmp_path / "data", secret_store=file_store, advertise=False)
    core._initialize()
    assert core.public_settings()["kimi_key_storage"] == "none"


def _require_qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from desktop_ui.app import DesktopApplication

    app = QApplication.instance() or DesktopApplication([])
    app.setQuitOnLastWindowClosed(False)
    return app


def test_devices_network_combo_hides_virtual_and_shows_active_interface():
    _require_qt()
    from desktop_ui.pages_devices import DevicesPage, PairingDialog

    page = DevicesPage(
        perform=lambda *a, **kw: True,
        submit=lambda *a, **kw: None,
        refresh_phones=lambda: None,
        configure_remote=lambda **kw: None,
        report_error=lambda *a: None,
    )
    page.render_network({
        "selected_ip": "",
        "interfaces": [
            {"name": "awdl0", "ip": "fe80::10%8", "is_default": False, "is_virtual": True},
            {"name": "utun4", "ip": "198.18.0.1", "is_default": False, "is_virtual": True},
            {"name": "en0", "ip": "fe80::aede%4", "is_default": False, "is_virtual": False},
            {"name": "en0", "ip": "192.168.31.70", "is_default": True, "is_virtual": False},
        ],
    })
    items = [page.interface.itemText(i) for i in range(page.interface.count())]
    assert items == [
        "自动选择（当前 en0 · 192.168.31.70）",
        "en0 · 192.168.31.70 · 首选",
    ]

    dlg = PairingDialog(page.widget)
    try:
        from PySide6.QtWidgets import QLabel

        texts = " ".join(lbl.text() for lbl in dlg.findChildren(QLabel))
        assert "AgentMonitor" in texts
        assert "Agent Monitor" not in texts
    finally:
        dlg.close()


def test_dsh_missing_bridge_wraps_and_exposes_one_click_copy():
    app = _require_qt()
    from desktop_ui.pages_agents import AgentsPage

    dsh_err = (
        "DeepSeek Harness hook bridge '@deepseek-ai/dsh-hooks-claude-code' is not installed. "
        "Run: dsh plugin --profile default add @deepseek-ai/dsh-hooks-claude-code"
    )
    expected_cmd = "dsh plugin --profile default add @deepseek-ai/dsh-hooks-claude-code"
    not_enabled_doc = {
        "id": "deepseek_harness",
        "name": "DeepSeek Harness",
        "status": "not_enabled",
        "installed": True,
        "can_enable": True,
        "can_repair": False,
        "can_disable": False,
        "detail": "Agent Monitor hooks are disabled.",
        "config_path": "/tmp/dsh/cordis.patch.yml",
    }
    bridge_installed = {"ok": False}

    def fake_perform(ep, *, on_success=None, **kw):
        if on_success:
            if bridge_installed["ok"]:
                on_success({
                    **not_enabled_doc,
                    "status": "connected_idle",
                    "can_enable": False,
                    "can_disable": True,
                    "detail": "",
                })
            else:
                on_success({
                    **not_enabled_doc,
                    "status": "error",
                    "detail": dsh_err,
                })
        # Simulate MainWindow.perform() immediately triggering refresh() -> GET /ipc/v1/agents
        if not bridge_installed["ok"]:
            page.render([dict(not_enabled_doc)])
        return True

    page = AgentsPage(fake_perform)
    page.render([dict(not_enabled_doc)])
    card = page._cards["deepseek_harness"]
    assert card.error_label.isHidden()
    assert card.fix_cmd_wrap.isHidden()

    # End-to-end: click Enable from not_enabled -> preflight fails -> subsequent poll returns not_enabled
    card.action_buttons["enable"].click()
    # Even after polling resets status to not_enabled, wrapped error & Copy Command bar stay visible!
    assert card._agent["status"] == "not_enabled"
    assert not card.error_label.isHidden()
    assert card.error_label.wordWrap() is True
    assert expected_cmd in card.error_label.text()
    assert not card.fix_cmd_wrap.isHidden()
    assert card.fix_cmd_label.text() == expected_cmd
    assert "请核对上方详情" in card.action_feedback.text()

    # Additional 1.8s background polls returning not_enabled keep the command bar pinned
    page.render([dict(not_enabled_doc)])
    assert not card.error_label.isHidden()
    assert not card.fix_cmd_wrap.isHidden()

    app.clipboard().clear()
    card.copy_fix_cmd_btn.click()
    assert app.clipboard().text() == expected_cmd

    # Once user installs the bridge and clicks Enable again, latched error clears cleanly
    bridge_installed["ok"] = True
    card.action_buttons["enable"].click()
    assert card.error_label.isHidden()
    assert card.fix_cmd_wrap.isHidden()


def test_qformlayout_fields_expand_across_620_960_1280_widths():
    app = _require_qt()
    from desktop_ui.main_window import MainWindow

    win = MainWindow()
    try:
        win.show()
        win.tabs.setCurrentIndex(3)
        widths_endpoint = []
        widths_name = []
        for win_w in (620, 960, 1280):
            win.resize(win_w, 720)
            app.processEvents()
            widths_endpoint.append(win.settings.endpoint.width())
            widths_name.append(win.settings.display_name.width())
        assert widths_endpoint[0] < widths_endpoint[1] < widths_endpoint[2]
        assert widths_endpoint[1] >= 460
        assert widths_endpoint[2] >= 740
        assert widths_name[0] < widths_name[1] < widths_name[2]

        win.tabs.setCurrentIndex(2)
        app.processEvents()
        win.resize(960, 720)
        app.processEvents()
        assert win.devices.mode.width() >= 460
        assert win.devices.interface.width() >= 460
    finally:
        win.timer.stop()
        win.close()


def test_toast_deduplication_no_vertical_squashing_and_single_settings_feedback():
    app = _require_qt()
    from PySide6.QtWidgets import QWidget
    from desktop_ui.motion import ToastHost
    from desktop_ui.pages_settings import SettingsPage

    host_parent = QWidget()
    host_parent.resize(840, 720)
    toasts = ToastHost(host_parent)

    # Rapid identical notifications coalesce in place
    toasts.show_toast("设置已保存", tone="good")
    toasts.show_toast("设置已保存", tone="good")
    toasts.show_toast("设置已保存", tone="good")
    assert len(toasts._items) == 1

    # Distinct multi-line notifications stack without vertical squashing
    toasts.show_toast(
        "DeepSeek Harness 启用未完成：未检测到桥接插件 @deepseek-ai/dsh-hooks-claude-code，请先执行安装命令",
        tone="error",
    )
    toasts.show_toast(
        "Codex CLI / Desktop 仍在等待信任确认，请前往 Codex Hooks 设置允许后重新检查接入状态",
        tone="warn",
    )
    app.processEvents()
    assert len(toasts._items) == 3
    for item in toasts._items:
        assert item.height() >= 38
    assert toasts._items[1].height() >= 52
    assert toasts.height() >= sum(it.height() for it in toasts._items)

    # SettingsPage emits only toast (no duplicate persistent green top banner); Quota card emits only inline banner
    toast_calls = []
    settings_page = SettingsPage(
        lambda ep, *, body=None, on_success=None, **kw: (on_success(body or {}) if on_success else None) or True,
        on_toast=lambda msg, **kw: toast_calls.append((msg, kw)),
    )
    settings_page.render({
        "autostart": False,
        "theme": "system",
        "display_name": "Studio-Mac",
        "kimi_key_storage": "protected_file",
        "has_kimi_quota_key": False,
    })
    settings_page._save_theme(1)
    assert len(toast_calls) == 1
    assert settings_page.feedback.text() == ""

    toast_calls.clear()
    settings_page.quota.kimi_key_input.setText("sk-kimi-valid-key-12345")
    settings_page.quota._on_save_kimi_key()
    assert toast_calls == []
    assert settings_page.quota.feedback.text() == "Kimi 长效配额 Key 已保存。"


def test_soft_glass_switch_full_row_hit_area():
    app = _require_qt()
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QVBoxLayout, QWidget
    from desktop_ui.controls import SoftGlassSwitch

    container = QWidget()
    container.resize(800, 80)
    box = QVBoxLayout(container)
    sw = SoftGlassSwitch("Claude Code 本地配额旁路（零外网）")
    box.addWidget(sw)
    container.show()
    app.processEvents()
    try:
        assert sw.width() >= 700
        far_right = QPoint(sw.width() - 20, sw.height() // 2)
        assert sw.hitButton(far_right) is True
        assert sw.isChecked() is False
        QTest.mouseClick(sw, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, far_right)
        assert sw.isChecked() is True
    finally:
        container.close()


def test_status_subtle_stop_terminology_version_honest_kimi_and_cleanup_dialog():
    app = _require_qt()
    from PySide6.QtWidgets import QLabel
    from desktop_ui.main_window import MainWindow
    from desktop_ui.pages_status import EVENT_NAMES, StatusPage
    from desktop_ui.widgets import SoftGlassConfirmDialog

    assert EVENT_NAMES["approval.requested"] == "待审批"
    assert EVENT_NAMES["reply.requested"] == "待答复"
    assert EVENT_NAMES["run.failed"] == "失败"
    assert EVENT_NAMES["turn.ended"] == "本轮已结束"

    status = StatusPage(lambda: None, lambda: None)
    status.render({"monitoring": False, "mode": "lan"})
    assert status.toggle.property("primary") is True
    assert status.toggle.property("subtleStop") is False
    status.render({"monitoring": True, "mode": "lan"})
    assert status.toggle.property("primary") is False
    assert status.toggle.property("subtleStop") is True

    win = MainWindow()
    try:
        chips = [lbl.text() for lbl in win.findChildren(QLabel) if f"v{VERSION}" in lbl.text()]
        assert len(chips) >= 2
        assert f"AgentMonitor v{VERSION}" in win.settings.version_label.text()

        # Honest Kimi storage wording for protected_file vs keychain
        win.settings.render({"kimi_key_storage": "protected_file", "has_kimi_quota_key": True})
        assert "本机受保护文件" in win.settings.quota.kimi_desc_label.text()
        assert win.settings.quota.kimi_key_badge.text() == "✓ 已存本机受保护文件"

        win.settings.render({"kimi_key_storage": "keychain", "has_kimi_quota_key": True})
        assert "系统钥匙串" in win.settings.quota.kimi_desc_label.text()
        assert win.settings.quota.kimi_key_badge.text() == "✓ 已存入系统钥匙串"

        # Cleanup confirmation dialog lists Claude statusLine and Kimi key
        win.settings.cleanup()
        app.processEvents()
        dialogs = [w for w in app.topLevelWidgets() if isinstance(w, SoftGlassConfirmDialog)]
        assert dialogs
        dlg_text = " ".join(lbl.text() for lbl in dialogs[-1].findChildren(QLabel))
        assert "statusLine" in dlg_text
        assert "Kimi 长效配额 Key" in dlg_text
        for d in dialogs:
            d.reject()
    finally:
        win.timer.stop()
        win.close()


def test_theme_startup_emits_zero_missing_font_alias_warnings():
    _require_qt()
    code = (
        "import os; os.environ['QT_QPA_PLATFORM']='offscreen'; "
        "from desktop_ui.app import DesktopApplication; "
        "from desktop_ui.main_window import MainWindow; "
        "from desktop_ui.theme import apply_theme; "
        "app = DesktopApplication([]); "
        "win = MainWindow(); "
        "apply_theme(app, 'light'); apply_theme(app, 'dark'); "
        "win.timer.stop(); win.close()"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "Populating font family aliases" not in proc.stderr
    assert "Replace uses of missing font family" not in proc.stderr


def test_v111_tray_popover_layout_non_overlap_and_fair_running_selection():
    app = _require_qt()
    from desktop_ui.theme import apply_theme
    from desktop_ui.tray_popover import TrayQuickPopover, _select_popover_items

    def _it(rid: str, st: str) -> dict:
        return {"run_id": rid, "source": "codex", "title": rid, "work_state": st, "state_label": st}

    # 1) Fair slot allocation: historical failures never starve active running tasks
    sel_2run = _select_popover_items(
        [_it("f1", "failed"), _it("f2", "failed"), _it("f3", "failed"), _it("f4", "failed")],
        [_it("r1", "running"), _it("r2", "running")],
        limit=4,
    )
    assert [x["run_id"] for x in sel_2run] == ["r1", "r2", "f1", "f2"]

    sel_mixed = _select_popover_items(
        [_it("p1", "approval_requested"), _it("f1", "failed"), _it("f2", "failed"), _it("f3", "failed")],
        [_it("r1", "running"), _it("r2", "running"), _it("r3", "running")],
        limit=4,
    )
    assert [x["run_id"] for x in sel_mixed] == ["p1", "r1", "r2", "f1"]

    sel_4pend = _select_popover_items(
        [_it(f"p{i}", "awaiting_reply") for i in range(4)],
        [_it("r1", "running"), _it("r2", "running")],
        limit=4,
    )
    assert [x["run_id"] for x in sel_4pend] == ["p0", "p1", "p2", "p3"]

    sel_fill_run = _select_popover_items(
        [_it("f1", "failed")],
        [_it("r1", "running"), _it("r2", "running"), _it("r3", "running"), _it("r4", "running")],
        limit=4,
    )
    assert [x["run_id"] for x in sel_fill_run] == ["r1", "r2", "r3", "f1"]

    # 2) Startup order reproduction: instantiate parentless TrayQuickPopover BEFORE apply_theme
    pop = TrayQuickPopover(
        on_open_status=lambda: None, on_open_quota=lambda: None, on_open_main=lambda: None,
        on_open_pairing=lambda: None, on_toggle_monitoring=lambda: None, on_quit=lambda: None, parent=None,
    )
    try:
        full_snap = {
            "monitoring": True,
            "mode": "lan",
            "board_summary": {
                "pending_count": 1, "failed_count": 3, "running_count": 2,
                "listen_endpoint": "192.168.31.218:8765",
                "attention_items": [_it("p1", "approval_requested"), _it("f1", "failed"), _it("f2", "failed"), _it("f3", "failed")],
                "running_items": [_it("r1", "running"), _it("r2", "running")],
                "quota_items": [{"label": "Codex", "display_value": "78%"}],
            },
        }
        for mode in ("light", "dark"):
            apply_theme(app, mode)
            pop.update_snapshot(full_snap, can_toggle=True, can_pair=True)
            pop.show()
            app.processEvents()
            assert pop.state_pill.text() == "● 运行中 · 2"
            assert [r.title_lbl.text() for r in pop.rows if r.isVisible()] == ["p1", "r1", "r2", "f1"]
            g1, g2 = pop.open_main_btn.geometry(), pop.pair_btn.geometry()
            g3, g4 = pop.toggle_btn.geometry(), pop.quit_btn.geometry()
            assert (g1.height(), g2.height(), g3.height(), g4.height()) == (32, 32, 32, 32)
            assert g3.y() - (g1.y() + g1.height()) >= 7
            assert g4.y() - (g2.y() + g2.height()) >= 7
            assert g2.x() - (g1.x() + g1.width()) >= 7
            assert pop.height() - (g3.y() + g3.height()) >= 12

        pop.update_snapshot({"monitoring": True, "board_summary": {"running_count": 0}}, can_toggle=True, can_pair=True)
        assert pop.state_pill.text() == "● 监控中"
        pop.update_snapshot({"monitoring": False, "board_summary": {"running_count": 2}}, can_toggle=True, can_pair=True)
        assert pop.state_pill.text() == "○ 已停止"
    finally:
        pop.close()
        pop.deleteLater()
        app.processEvents()
