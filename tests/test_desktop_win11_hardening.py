"""Regression tests for Windows 11 hardware findings (#213/#214): ProcessLock RuntimeError, GUID NICs, dsh.cmd, 620px."""
from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from collector.outbox import Outbox, profile_outbox_path
from desktop_runtime._agent_dsh_profiles import detect_dsh_cli_version
from desktop_runtime.agent_manager import AgentManager
from desktop_runtime.hook_entry import run_hook_helper
from desktop_runtime.profiles import routing_lock
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.network import (
    list_lan_interfaces,
    resolve_interface_display_name,
    select_preferred_interface,
)


def _write(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, data.encode("utf-8") if isinstance(data, str) else data)


@pytest.mark.parametrize(("error_code", "expected"), [(None, 0), ("cleanup_conflict", 1)])
def test_uninstall_cleanup_online(tmp_path, monkeypatch, error_code, expected):
    from desktop_ui import installer_control
    from desktop_ui.ipc_transport import VERSION, Endpoint, IpcError, IpcResult, Runtime

    data_dir = tmp_path / "data"
    _write(data_dir / "ipc-runtime.json", json.dumps({
        "version": VERSION, "port": 16945, "bearer": "test-bearer", "pid": 123, "launch_id": "test-launch",
    }))
    monkeypatch.setenv("AGENT_MONITOR_DATA_DIR", str(data_dir))
    monkeypatch.setattr(installer_control, "is_pid_alive", lambda pid: pid == 123)
    calls = []

    def request(runtime, endpoint):
        calls.append((runtime, endpoint))
        if error_code:
            return IpcResult(error=IpcError(error_code, "Synthetic cleanup conflict"))
        return IpcResult(data={"preserved_data": True})

    offline_calls = []
    monkeypatch.setattr(installer_control, "request", request)
    monkeypatch.setattr(installer_control, "_cleanup_offline", offline_calls.append)
    assert installer_control.uninstall_cleanup() == expected
    assert calls == [(Runtime(16945, "test-bearer", 123, "test-launch"), Endpoint.CLEANUP)]
    assert offline_calls == []


@pytest.mark.parametrize("failure", [None, "hook", "secret"])
def test_uninstall_cleanup_offline(tmp_path, monkeypatch, failure):
    from desktop_runtime import _core_autostart, agent_manager
    from desktop_runtime._quota_settings import (
        apply_claude_statusline_bridge,
        load_kimi_quota_key,
        save_kimi_quota_key,
    )
    from desktop_ui import installer_control
    from platform_adapters import secrets

    data_dir, home = tmp_path / "data", tmp_path / "home"
    exe = tmp_path / "app" / "AgentMonitor.exe"
    helper = exe.with_name("agent-monitor-hook.exe")
    state_path = data_dir / "runtime-state.json"
    _write(helper, "stub")
    manager = AgentManager(data_dir, helper, state_path, home_dir=home, platform="win32", env={"PATH": ""})
    original = {
        "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo custom-hook"}]}]},
        "statusLine": {"type": "command", "command": "echo custom-status", "padding": 1},
    }
    claude_path = manager.paths["claude"]
    _write(claude_path, json.dumps(original))
    assert manager.enable("claude")["status"] == "connected_idle"
    apply_claude_statusline_bridge(
        data_dir=data_dir, claude_settings_path=claude_path, claude_installed=True,
        enabled=True, frozen=True, executable=exe,
    )
    desktop_settings = data_dir / "desktop-settings.json"
    _write(desktop_settings, json.dumps({"theme": "dark", "claude_statusline_bridge_enabled": True}))
    store = secrets.SecretStore(data_dir, use_keychain=False)
    save_kimi_quota_key(store, "test-quota-key")
    if failure == "hook":
        codex_path = manager.paths["codex"]
        _write(codex_path, "{}")
        assert manager.enable("codex")["status"] == "awaiting_trust"
        _write(codex_path, "{invalid JSON")
    if failure == "secret":
        def fail_delete(_name):
            raise PermissionError("Synthetic secret storage failure")

        monkeypatch.setattr(store, "delete", fail_delete)

    def isolated_manager(actual_data_dir, actual_helper, actual_state_path):
        assert (actual_data_dir, actual_helper, actual_state_path) == (data_dir, helper, state_path)
        return manager

    def isolated_store(actual_data_dir):
        assert actual_data_dir == data_dir
        return store

    autostart_disabled = []

    class FakeAutostart:
        def __init__(self, executable, actual_data_dir):
            assert (executable, actual_data_dir) == (exe, data_dir)

        def disable(self):
            autostart_disabled.append(True)

    monkeypatch.setenv("AGENT_MONITOR_DATA_DIR", str(data_dir))
    monkeypatch.setattr(installer_control, "sys", SimpleNamespace(executable=str(exe), platform="win32"))
    monkeypatch.setattr(agent_manager, "AgentManager", isolated_manager)
    monkeypatch.setattr(secrets, "SecretStore", isolated_store)
    monkeypatch.setattr(_core_autostart, "DesktopAutostart", FakeAutostart)

    assert installer_control.uninstall_cleanup() == (1 if failure else 0)
    assert json.loads(claude_path.read_text(encoding="utf-8")) == original
    assert json.loads(desktop_settings.read_text(encoding="utf-8")) == {
        "theme": "dark", "claude_statusline_bridge_enabled": False,
    }
    assert load_kimi_quota_key(store) == ("test-quota-key" if failure == "secret" else None)
    assert autostart_disabled == [True]
    records = json.loads(manager.manifest.read_text(encoding="utf-8"))["agents"]
    assert set(records) == ({"codex"} if failure == "hook" else set())
    if failure == "hook":
        assert codex_path.read_text(encoding="utf-8") == "{invalid JSON"


def test_uninstall_cleanup_leaves_offline_work_to_core_lock_owner(tmp_path, monkeypatch):
    from desktop_ui import installer_control
    from desktop_ui.ipc_transport import Endpoint, IpcError, IpcResult, Runtime
    from platform_adapters.locks import ProcessLock

    monkeypatch.setenv("AGENT_MONITOR_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(installer_control, "read_runtime", lambda _: Runtime(16945, "test", os.getpid(), "test"))

    def unavailable(_runtime, endpoint):
        assert endpoint is Endpoint.CLEANUP
        return IpcResult(error=IpcError("ipc_unavailable", "Synthetic IPC timeout"))

    offline_calls = []
    monkeypatch.setattr(installer_control, "request", unavailable)
    monkeypatch.setattr(installer_control, "_cleanup_offline", offline_calls.append)
    with ProcessLock(tmp_path / "core.lock"):
        assert installer_control.uninstall_cleanup() == 1
        assert offline_calls == []


def test_real_process_lock_runtime_error_triggers_sandbox_ipc_fallback(tmp_path, monkeypatch):
    """P0 regression: unmocked ProcessLock/RoutingLock raises RuntimeError('locking unavailable') on read-only dir."""
    pytest.importorskip("cryptography")
    pytest.importorskip("zeroconf")
    from desktop_runtime.core import DesktopCore

    data_dir = tmp_path / "host-data"
    ro_sandbox_view = tmp_path / "sandbox-ro-state"
    home_dir = tmp_path / "home"
    proj_dir = home_dir / "work/win11-sandbox-repo"
    proj_dir.mkdir(parents=True)
    helper = tmp_path / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    _write(helper, "#!/bin/sh\nprintf '{}\\n'\n")
    if os.name != "nt":
        helper.chmod(0o700)

    async def _scenario():
        core = DesktopCore(
            data_dir, helper_executable=(str(helper),), home_dir=home_dir,
            env={"HOME": str(home_dir), "PATH": ""}, lan_host="127.0.0.1", lan_port=0, advertise=False,
        )
        await core.start()
        try:
            _write(data_dir / "mapping.json", json.dumps({
                "projects": {str(proj_dir): "proj-w11"},
                "project_names": {"proj-w11": "Win11SandboxRepo"},
            }))
            await core.monitor_start()

            # Mirror readable runtime-state.json & ipc-runtime.json into a sandbox view where
            # routing.lock cannot be opened (directory at lock path + read-only dir on POSIX) ->
            # unmocked ProcessLock.acquire() genuinely raises RuntimeError("locking unavailable")!
            ro_sandbox_view.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copy2(data_dir / "runtime-state.json", ro_sandbox_view / "runtime-state.json")
            shutil.copy2(data_dir / "ipc-runtime.json", ro_sandbox_view / "ipc-runtime.json")
            (ro_sandbox_view / "routing.lock").mkdir(exist_ok=True)
            sandbox_state = ro_sandbox_view / "runtime-state.json"
            if os.name != "nt" and not (hasattr(os, "geteuid") and os.geteuid() == 0):
                ro_sandbox_view.chmod(0o555)

            try:
                with pytest.raises(RuntimeError, match="locking unavailable"):
                    with routing_lock(sandbox_state, timeout=0.05):
                        pass

                payload = {
                    "hook_event_name": "UserPromptSubmit",
                    "session_id": "real-lock-sess-01",
                    "cwd": str(proj_dir),
                    "prompt": "Verify unmocked RuntimeError IPC fallback",
                }
                out_buf = io.StringIO()
                monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode("utf-8"))))
                monkeypatch.setattr("sys.stdout", out_buf)
                rc = await asyncio.to_thread(
                    run_hook_helper, ["--source", "deepseek_harness", "--state", str(sandbox_state)],
                )
                assert rc == 0 and out_buf.getvalue() == "{}\n"
            finally:
                if os.name != "nt":
                    ro_sandbox_view.chmod(0o700)

            outbox_file = profile_outbox_path(data_dir / "profiles", core.selected.profile_id)
            with Outbox(outbox_file) as host_q:
                rows = [json.loads(b) for (b,) in host_q.db.execute("SELECT body FROM queue").fetchall()]
            assert any(e.get("payload", {}).get("source") == "deepseek_harness" for e in rows)
            board = core.status()["board_summary"]
            assert board["running_count"] >= 1
            assert any(
                r["source"] == "deepseek_harness" and r["work_state"] == "running"
                for r in board["running_items"]
            )
        finally:
            await core.close()

    asyncio.run(_scenario())


def test_windows_guid_adapter_names_humanized_via_friendly_name_or_description(monkeypatch):
    """P1-2 regression: Windows ifaddr `{GUID}` adapter names never leak into LanInterface.name or UI."""
    eth_guid = "{356590D4-5C30-45AE-BF20-681CE934E03D}"
    bt_guid = "{AAAABBBB-1111-2222-3333-444455556666}"
    wfd_guid = "{CCCCDDDD-1111-2222-3333-444455556666}"
    wlan_guid = "{EEEEFFFF-1111-2222-3333-444455556666}"

    def _ad(name, ip, index, nice_name):
        return SimpleNamespace(name=name, nice_name=nice_name, index=index, ips=[SimpleNamespace(ip=ip)])

    fake_ifaddr = [
        _ad(wfd_guid, "169.254.12.34", 11, "Microsoft Wi-Fi Direct Virtual Adapter"),
        _ad(bt_guid, "169.254.56.78", 12, "Bluetooth Device (Personal Area Network)"),
        _ad(wlan_guid, "169.254.90.12", 13, "Intel(R) Wi-Fi 6E AX211 160MHz"),
        _ad(eth_guid, "192.168.31.218", 5, "Intel(R) I211 Gigabit Network Connection"),
    ]
    # 1) With Win32 GetAdaptersAddresses FriendlyName metadata (3-tuple active map)
    active_map = {
        wfd_guid: (71, 11, "本地连接* 1"),
        bt_guid: (6, 12, "蓝牙网络连接"),
        wlan_guid: (71, 13, "WLAN"),
        eth_guid: (6, 5, "以太网"),
    }
    monkeypatch.setattr("platform_adapters._interfaces.active_interfaces", lambda: active_map)
    import sys as _sys
    monkeypatch.setitem(_sys.modules, "ifaddr", SimpleNamespace(get_adapters=lambda: fake_ifaddr))
    monkeypatch.setattr("platform_adapters.network._default_addresses", lambda: {"192.168.31.218"})

    ifaces = list_lan_interfaces()
    assert len(ifaces) == 1
    assert ifaces[0].name == "以太网" and ifaces[0].address == "192.168.31.218"
    assert "{" not in ifaces[0].name
    pref = select_preferred_interface(ifaces)
    assert pref is not None and pref.name == "以太网"

    # 2) Fallback when explicit adapters= are passed without FriendlyName: GUID still humanizes cleanly!
    no_friendly = list_lan_interfaces(adapters=fake_ifaddr)
    assert len(no_friendly) == 1
    assert no_friendly[0].name == "Ethernet" and "{" not in no_friendly[0].name
    assert resolve_interface_display_name(wlan_guid, "Intel(R) Wi-Fi 6E AX211 160MHz") == "Wi-Fi"


def test_windows_dsh_cmd_shim_version_discovery(tmp_path):
    """P1-3 regression: penetrate both cross-directory pnpm/npm `.cmd` shims and standalone `dsh.cmd`."""
    home = tmp_path / "home"
    dsh_home = home / ".dsh"
    helper = tmp_path / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    _write(helper, "#!/bin/sh\nprintf '{}\\n'\n")
    if os.name != "nt":
        helper.chmod(0o700)

    # Case A: pnpm/fnm `.cmd` shim pointing to an external store directory via `%~dp0`
    shim_dir = tmp_path / "pnpm-bin"
    store_pkg = tmp_path / "pnpm-store/5/node_modules/@deepseek-ai/dsh"
    _write(store_pkg / "package.json", json.dumps({"name": "@deepseek-ai/dsh", "version": "0.2.2-rc.5"}))
    _write(store_pkg / "bin/dsh.js", "// cli\n")
    _write(
        shim_dir / "dsh.cmd",
        f'@ECHO off\r\n"%_prog%" "{store_pkg / "bin/dsh.js"}" %*\r\n',
    )
    assert detect_dsh_cli_version(dsh_home, home, {"PATH": str(shim_dir)}, platform="win32") == "0.2.2-rc.5"

    # Case B: Standalone `dsh.cmd` without adjacent node_modules (echoing version string)
    dsh_home.mkdir(parents=True, exist_ok=True)
    standalone_dir = tmp_path / "standalone-bin"
    _write(standalone_dir / "dsh.cmd", "@echo off\r\necho 0.2.2-rc.5\r\n")
    mgr = AgentManager(
        tmp_path / "data", helper, tmp_path / "state/runtime-state.json",
        home_dir=home, platform="win32",
        env={"USERPROFILE": str(home), "PATH": str(standalone_dir), "DSH_HOME": str(dsh_home)},
    )
    res = mgr.enable("deepseek_harness")
    assert res["status"] == "connected_idle"
    assert res["optional_command"] == "dsh plugin --profile web add @deepseek-ai/dsh-hooks-claude-code@0.2.2-rc.5"


def test_windows_agy_guidance_and_620px_wide_font_zero_overflow(monkeypatch):
    """P2 regression: Windows hides macOS `| bash` agy command and wide CJK fonts never exceed 620px viewport."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    QtGui = pytest.importorskip("PySide6.QtGui")
    from desktop_ui.main_window import MainWindow
    from desktop_ui.quota_settings_card import QuotaSettingsSection, agy_platform_texts

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    ready_w, guide_w, cmd_w = agy_platform_texts("win32")
    assert "Antigravity.app" not in ready_w and "Antigravity.app" not in guide_w and cmd_w == ""
    _, _, cmd_mac = agy_platform_texts("darwin")
    assert "| bash" in cmd_mac

    monkeypatch.setattr("desktop_ui.quota_settings_card.sys.platform", "win32")
    parent = QtWidgets.QWidget()
    sec = QuotaSettingsSection(lambda *a, **kw: True, parent_widget=parent)
    sec.render({"agy_cli_installed": False, "online_quota_enabled": True, "online_quota_sources": ["antigravity"]})
    assert sec.agy_cmd_row_wrap.isHidden() is True
    assert "Antigravity.app" not in sec.agy_guide_label.text()

    # Simulate wider Windows Microsoft YaHei glyph metrics by bumping stretch/point size inside 620px MainWindow
    orig_font = app.font()
    wide_font = QtGui.QFont(orig_font)
    wide_font.setStretch(115)
    app.setFont(wide_font)
    win = MainWindow()
    win.timer.stop()
    win.show()
    try:
        win.resize(620, 640)
        win._render_settings({
            "autostart": False, "theme": "light", "display_name": "Win11Host",
            "online_quota_enabled": True,
            "online_quota_sources": ["codex_cli", "antigravity", "kimi_code", "qoder", "zcode", "deepseek_harness"],
            "online_quota_interval_s": 300,
            "claude_statusline_bridge_enabled": True,
        })
        win.agents.render([{
            "id": "codex", "name": "Codex CLI / Desktop", "status": "error", "installed": True,
            "can_enable": False, "can_repair": True, "can_disable": True,
            "detail": "An active manual 'agent_monitor' hook group exists in hooks.json and would duplicate events with 'agent_monitor_desktop'. Remove the manual group before enabling desktop hooks.",
            "config_path": r"C:\Users\alice\.codex\hooks.json",
        }])
        for tab_idx, target_widget in (
            (1, win.agents._cards["codex"]),
            (3, win.settings.quota.card),
        ):
            win.tabs.setCurrentIndex(tab_idx)
            app.processEvents()
            scroll = win.tabs._stack.widget(tab_idx)
            vp_w = scroll.viewport().width()
            assert target_widget.minimumSizeHint().width() <= vp_w
            assert target_widget.width() <= vp_w
    finally:
        app.setFont(orig_font)
        win.tray.hide()
        win.hide()
        win.deleteLater()
        parent.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("descriptor", ["corrupt", "missing", "dead-pid"])
def test_stop_without_live_descriptor_uses_core_lock(tmp_path, monkeypatch, descriptor):
    from desktop_ui import installer_control
    from platform_adapters.locks import ProcessLock

    monkeypatch.setattr(installer_control, "user_data_dir", lambda: tmp_path)
    if descriptor == "corrupt":
        (tmp_path / "ipc-runtime.json").write_bytes(b"not JSON")
    elif descriptor == "dead-pid":
        from desktop_ui.ipc_transport import VERSION
        (tmp_path / "ipc-runtime.json").write_text(json.dumps(
            dict(version=VERSION, port=9, bearer="test", pid=1, launch_id="previous")))
        monkeypatch.setattr(installer_control, "is_pid_alive", lambda pid: False)
    with ProcessLock(tmp_path / "core.lock"):
        assert installer_control.stop_running_core() == 1
    assert installer_control.stop_running_core() == 0


@pytest.mark.parametrize("command", [
    None, "user-status", "python _statusline_script.py", "python 'claude_statusline_bridge.py",
    "agent-monitor-hook --claude-statusline-bridge --state-dir other",
    "echo -IB -m collector.claude_statusline_bridge --state-dir {state_dir}",
    "echo -IB /tmp/desktop_runtime/_statusline_script.py --state-dir {state_dir}",
    "python3.11-config -IB -m collector.claude_statusline_bridge --state-dir {state_dir}"])
def test_uninstall_preserves_unowned_claude_settings_bytes(tmp_path, command):
    from desktop_runtime._claude_bridge_ops import apply_claude_statusline_bridge

    config = tmp_path / "claude" / "settings.json"
    config.parent.mkdir()
    data_dir = tmp_path / "data"
    fields = {"model": "example"}
    if command:
        fields["statusLine"] = {"command": command.format(state_dir=data_dir.resolve())}
    original = (json.dumps(fields, separators=(",", ":")) + "\r\n").encode("utf-8-sig")
    config.write_bytes(original)
    assert not apply_claude_statusline_bridge(data_dir=data_dir, claude_installed=True,
                                               claude_settings_path=config, enabled=False)
    assert config.read_bytes() == original and list(config.parent.iterdir()) == [config]



def test_installer_rejects_symlink_root_before_cleanup(tmp_path, monkeypatch):
    from desktop_ui import installer_control

    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(installer_control, "user_data_dir", lambda: link)
    assert installer_control.stop_running_core() == 1
    assert installer_control.uninstall_cleanup() == 1
    assert list(target.iterdir()) == []
