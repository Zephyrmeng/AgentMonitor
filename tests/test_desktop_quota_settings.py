"""End-to-end isolated tests for Phase 2 desktop quota settings, TelemetryLoop forwarding, and UI."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import subprocess
import sys

import httpx
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from desktop_runtime._quota_settings import (
    KIMI_QUOTA_SECRET_SLOT, ONLINE_QUOTA_SOURCES, QuotaSettings, apply_claude_statusline_bridge,
    configure_sender_telemetry, has_kimi_quota_key, is_claude_statusline_bridge_active,
    load_kimi_quota_key, load_quota_settings,
)
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.secrets import SecretStore


@pytest.fixture(scope="module")
def app():
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from desktop_ui.app import DesktopApplication

    existing = QtWidgets.QApplication.instance()
    instance = existing if existing is not None else DesktopApplication([])
    instance.setQuitOnLastWindowClosed(False)
    return instance


class _NoAutostart:
    def __init__(self):
        self._enabled = False

    def is_enabled(self):
        return self._enabled

    def enable(self, *args):
        self._enabled = True

    def disable(self):
        self._enabled = False


def _make_isolated_core(tmp_path: Path):
    pytest.importorskip("cryptography")
    pytest.importorskip("zeroconf")
    from desktop_runtime.core import DesktopCore

    data_dir = tmp_path / "data"
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    helper = tmp_path / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    helper.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(helper, b"#!/bin/sh\nprintf '{}\\n'\n")
    if os.name != "nt":
        helper.chmod(0o700)
    store = SecretStore(data_dir, use_keychain=False)
    return DesktopCore(
        data_dir, helper_executable=helper, secret_store=store, autostart=_NoAutostart(),
        home_dir=home_dir, env={"HOME": str(home_dir), "USERPROFILE": str(home_dir), "PATH": ""},
        lan_host="127.0.0.1", lan_port=0, advertise=False,
    )


@asynccontextmanager
async def _ipc_client(core):
    from desktop_runtime._core_ipc import create_ipc_app

    await core.start()
    runtime = json.loads(core.runtime_path.read_text(encoding="utf-8"))
    ipc_app = create_ipc_app(core, runtime["port"], runtime["bearer"])
    transport = httpx.ASGITransport(app=ipc_app)
    headers = {
        "Host": f"127.0.0.1:{runtime['port']}",
        "Authorization": f"Bearer {runtime['bearer']}",
    }
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url=f"http://127.0.0.1:{runtime['port']}/ipc/v1/", headers=headers,
        ) as client:
            yield client
    finally:
        await core.close()


def test_legacy_settings_defaults_interval_clamping_and_telemetry_hot_reload(tmp_path):
    # 1) Legacy desktop-settings.json without Phase 2 keys loads safe defaults (all False / () / 300).
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    atomic_write(data_dir / "desktop-settings.json", json.dumps({
        "theme": "dark", "display_name": "Legacy Mac",
    }).encode("utf-8"))

    legacy = load_quota_settings(json.loads((data_dir / "desktop-settings.json").read_text(encoding="utf-8")))
    assert legacy == QuotaSettings(False, (), 300, False)

    async def exercise():
        core = _make_isolated_core(tmp_path)
        async with _ipc_client(core) as ipc:
            initial = (await ipc.get("settings")).json()
            assert initial["theme"] == "dark"
            assert initial["online_quota_enabled"] is False
            assert initial["online_quota_sources"] == []
            assert initial["online_quota_interval_s"] == 300
            assert initial["claude_statusline_bridge_enabled"] is False
            assert initial["agy_cli_installed"] is False
            assert initial["codex_cli_installed"] is False
            assert initial["has_kimi_quota_key"] is False

            # Finder minimal PATH="" still detects ~/.local/bin/agy without leaking paths in settings JSON.
            local_agy = core.home / ".local/bin" / ("agy.cmd" if os.name == "nt" else "agy")
            local_agy.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(local_agy, b"#!/bin/sh\nexit 0\n")
            if os.name != "nt":
                local_agy.chmod(0o755)
            after_agy = (await ipc.get("settings")).json()
            assert after_agy["agy_cli_installed"] is True
            assert str(core.home) not in json.dumps(after_agy)

            # Invalid source names, negative intervals, or malformed Kimi keys return 400 invalid_request.
            for invalid in (
                {"online_quota_sources": ["codex"]},
                {"online_quota_sources": [123]},
                {"online_quota_interval_s": 0},
                {"online_quota_interval_s": -10},
                {"online_quota_enabled": "yes"},
                {"kimi_quota_api_key": "   "},
                {"kimi_quota_api_key": "sk-kimi-bad space"},
                {"kimi_quota_api_key": "sk-kimi-123", "clear_kimi_quota_api_key": True},
            ):
                resp = await ipc.post("settings", json=invalid)
                assert resp.status_code == 400, (invalid, resp.text)

            # Start monitoring -> verify TelemetryLoop starts with online_quota_enabled=False.
            assert (await ipc.post("monitoring/start")).status_code == 200
            sender = core.controller._sender.sender
            assert sender.telemetry.online_quota_enabled is False
            assert tuple(sender.telemetry.online_quota_sources) == ()
            assert float(sender.telemetry.online_quota_interval_s) == 300.0

            # Locked 6-source order, interval >= 300s clamping, and Kimi SecretStore key (zero plaintext leak).
            assert ONLINE_QUOTA_SOURCES == (
                "codex_cli", "antigravity", "kimi_code", "qoder", "zcode", "deepseek_harness",
            )
            secret_key = "sk-kimi-long-lived-quota-secret-98765"
            updated_resp = await ipc.post("settings", json={
                "online_quota_enabled": True,
                "online_quota_sources": ["deepseek_harness", "zcode", "codex_cli", "antigravity", "zcode", "kimi_code"],
                "online_quota_interval_s": 60,
                "kimi_quota_api_key": f"  {secret_key}  ",
            })
            assert updated_resp.status_code == 200
            saved = updated_resp.json()
            assert saved["online_quota_enabled"] is True
            assert saved["online_quota_sources"] == [
                "codex_cli", "antigravity", "kimi_code", "zcode", "deepseek_harness",
            ]
            assert saved["online_quota_interval_s"] == 300
            assert saved["has_kimi_quota_key"] is True
            assert secret_key not in json.dumps(saved)
            assert secret_key not in core.settings_path.read_text(encoding="utf-8")
            assert secret_key not in (core.data_dir / "profiles.json").read_text(encoding="utf-8")
            assert load_kimi_quota_key(core.secret_store) == secret_key

            diag_resp = await ipc.post("diagnostics/export")
            assert diag_resp.status_code == 200
            assert secret_key.encode("utf-8") not in Path(diag_resp.json()["path"]).read_bytes()

            # Active TelemetryLoop received hot-reloaded 6-source configuration & live Kimi key provider!
            live_loop = core.controller._sender.sender.telemetry
            assert live_loop.online_quota_enabled is True
            assert tuple(live_loop.online_quota_sources) == (
                "codex_cli", "antigravity", "kimi_code", "zcode", "deepseek_harness",
            )
            assert float(live_loop.online_quota_interval_s) == 300.0
            assert Path(live_loop.state_dir) == core.data_dir
            if hasattr(getattr(live_loop, "online_quota", None), "kimi_api_key_provider") and callable(
                live_loop.online_quota.kimi_api_key_provider
            ):
                assert live_loop.online_quota.kimi_api_key_provider() == secret_key

            # Clearing Kimi key removes it from SecretStore; uninstall-cleanup also purges any stored key.
            cleared = (await ipc.post("settings", json={"clear_kimi_quota_api_key": True})).json()
            assert cleared["has_kimi_quota_key"] is False and has_kimi_quota_key(core.secret_store) is False
            await ipc.post("settings", json={"kimi_quota_api_key": secret_key})
            assert has_kimi_quota_key(core.secret_store) is True
            assert (await ipc.post("uninstall-cleanup")).status_code == 200
            assert core.secret_store.load(KIMI_QUOTA_SECRET_SLOT) is None

    asyncio.run(exercise())


def test_configure_sender_telemetry_passes_kwargs_to_telemetry_loop_signature(tmp_path, monkeypatch):
    """Ensure locked online_quota_* kwargs are passed directly when TelemetryLoop accepts them."""
    captured = {}

    class _FakeLoop:
        def __init__(
            self, *, enable_default_probes=False, state_dir=None,
            online_quota_enabled=False, online_quota_sources=(), online_quota_interval_s=300.0, **extra,
        ):
            captured.update(
                enable_default_probes=enable_default_probes,
                state_dir=state_dir,
                online_quota_enabled=online_quota_enabled,
                online_quota_sources=online_quota_sources,
                online_quota_interval_s=online_quota_interval_s,
            )

    class _DummySender:
        telemetry = None
        clock = None

    monkeypatch.setattr("desktop_runtime._quota_settings.TelemetryLoop", _FakeLoop)
    dummy = _DummySender()
    q = QuotaSettings(
        online_quota_enabled=True,
        online_quota_sources=("antigravity", "qoder"),
        online_quota_interval_s=600,
    )
    configure_sender_telemetry(dummy, tmp_path / "state", q, home_dir=tmp_path / "home")
    assert captured == {
        "enable_default_probes": True,
        "state_dir": (tmp_path / "state").resolve(),
        "online_quota_enabled": True,
        "online_quota_sources": ("antigravity", "qoder"),
        "online_quota_interval_s": 600.0,
    }


def test_claude_statusline_bridge_wrap_backup_unwrap_cleanup_and_headless_entry(tmp_path):
    async def exercise():
        core = _make_isolated_core(tmp_path)
        claude_cfg = core.home / ".claude" / "settings.json"
        async with _ipc_client(core) as ipc:
            # 1) Enabling when Claude is not installed returns 409 claude_not_installed and touches NO disk files.
            not_inst = await ipc.post("settings", json={"claude_statusline_bridge_enabled": True})
            assert not_inst.status_code == 409
            assert not_inst.json()["code"] == "claude_not_installed"
            assert not claude_cfg.exists()
            assert (await ipc.get("settings")).json()["claude_statusline_bridge_enabled"] is False

            # 2) Seed user's existing statusLine (with custom padding) in isolated tmp_path.
            delegate_cmd = f'"{sys.executable}" -c "import sys; sys.stdout.write(\'my-bar\')"' if os.name == "nt" else "printf 'my-bar'"
            original_doc = {"model": "claude-sonnet-4-6", "statusLine": {"type": "command", "command": delegate_cmd, "padding": 2}}
            claude_cfg.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(claude_cfg, (json.dumps(original_doc, indent=2) + "\n").encode("utf-8"))

            # Startup & GET /settings never mutate settings.json silently!
            before_bytes = claude_cfg.read_bytes()
            assert (await ipc.get("settings")).json()["claude_statusline_bridge_enabled"] is False
            assert claude_cfg.read_bytes() == before_bytes

            # 3) Explicit opt-in wraps statusLine atomically, writes 0600 backup, preserves delegate & padding.
            on_resp = await ipc.post("settings", json={"claude_statusline_bridge_enabled": True})
            assert on_resp.status_code == 200 and on_resp.json()["claude_statusline_bridge_enabled"] is True
            assert is_claude_statusline_bridge_active(claude_cfg, core.data_dir) is True
            backups = list(claude_cfg.parent.glob("settings.json.*.bak"))
            assert len(backups) == 1
            if os.name == "posix":
                assert backups[0].stat().st_mode & 0o777 == 0o600
            wrapped_doc = json.loads(claude_cfg.read_text(encoding="utf-8"))
            assert wrapped_doc["model"] == "claude-sonnet-4-6"
            assert wrapped_doc["statusLine"]["padding"] == 2
            wrapped_cmd = wrapped_doc["statusLine"]["command"]
            assert "--delegate-cmd" in wrapped_cmd and "my-bar" in wrapped_cmd

            # Execute wrapped command -> caches rate_limits in core.data_dir and forwards delegate stdout!
            sample_stdin = json.dumps({
                "rate_limits": {
                    "five_hour": {"used_percentage": 22.5, "resets_at": "2026-12-08T00:00:00Z"},
                    "seven_day": {"used_percentage": 41.0, "resets_at": "2026-12-13T00:00:00Z"},
                }
            })
            proc = subprocess.run(
                wrapped_cmd, input=sample_stdin, shell=True, capture_output=True, text=True, timeout=8, check=True,
            )
            assert proc.stdout == "my-bar"
            assert (core.data_dir / "claude_rate_limits.json").is_file()

            # 4) Turning off unwraps and restores exact original statusLine + padding.
            off_resp = await ipc.post("settings", json={"claude_statusline_bridge_enabled": False})
            assert off_resp.status_code == 200 and off_resp.json()["claude_statusline_bridge_enabled"] is False
            assert json.loads(claude_cfg.read_text(encoding="utf-8")) == original_doc

            # 5) Re-enable then run /ipc/v1/uninstall-cleanup -> automatically restores original statusLine!
            assert (await ipc.post("settings", json={"claude_statusline_bridge_enabled": True})).status_code == 200
            cleanup_resp = await ipc.post("uninstall-cleanup")
            assert cleanup_resp.status_code == 200
            assert json.loads(claude_cfg.read_text(encoding="utf-8")) == original_doc
            assert (await ipc.get("settings")).json()["claude_statusline_bridge_enabled"] is False

    asyncio.run(exercise())

    # 6) Frozen-mode wrap/unwrap & headless entry.py --claude-statusline-bridge never imports PySide6!
    frozen_cfg = tmp_path / "frozen-claude" / "settings.json"
    frozen_state = tmp_path / "frozen-state"
    frozen_cfg.parent.mkdir(parents=True)
    atomic_write(frozen_cfg, b'{"theme": "dark"}\n')
    fake_exe = tmp_path / "bundle" / "AgentMonitor"
    fake_exe.parent.mkdir(parents=True)
    atomic_write(fake_exe, b"")
    apply_claude_statusline_bridge(
        data_dir=frozen_state, claude_settings_path=frozen_cfg, claude_installed=True,
        enabled=True, frozen=True, executable=fake_exe,
    )
    fdoc = json.loads(frozen_cfg.read_text(encoding="utf-8"))
    assert "--claude-statusline-bridge" in fdoc["statusLine"]["command"]
    apply_claude_statusline_bridge(
        data_dir=frozen_state, claude_settings_path=frozen_cfg, claude_installed=True,
        enabled=False, frozen=True, executable=fake_exe,
    )
    assert json.loads(frozen_cfg.read_text(encoding="utf-8")) == {"theme": "dark"}

    repo_root = Path(__file__).resolve().parents[1]
    entry_py = repo_root / "desktop_ui" / "entry.py"
    no_qt_driver = (
        "import sys, runpy\n"
        "from importlib.abc import MetaPathFinder\n"
        "class NoQt(MetaPathFinder):\n"
        "    def find_spec(self, name, *a):\n"
        "        assert not name.startswith('PySide6'), name\n"
        "sys.meta_path.insert(0, NoQt())\n"
        "sys.argv.pop(0)\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", no_qt_driver, str(entry_py), "--claude-statusline-bridge", "--state-dir", str(frozen_state)],
        input='{"rate_limits": {"five_hour": {"used_percentage": 12}}}',
        env={**os.environ, "PYTHONPATH": str(repo_root)},
        capture_output=True, text=True, timeout=10,
    )
    assert res.returncode == 0 and res.stderr == ""
    assert (frozen_state / "claude_rate_limits.json").is_file()


def test_windows_claude_statusline_list2cmdline_roundtrip(monkeypatch):
    from pathlib import PureWindowsPath
    import shlex
    import desktop_runtime._claude_bridge_ops as ops

    monkeypatch.setattr(ops.os, "name", "nt")
    exe = r"C:\Program Files\AgentMonitor\agent-monitor-hook.exe"
    cases = [
        (r"C:\Users\Alice\data", r'"C:\Program Files\MyBar\bar.exe" --mode compact'),
        (r"C:\Users\Alice\data", 'python -c "print(1)"'),
        (r"C:\Users\Alice\data", "echo 'hi'"),
        ("C:\\Users\\O'Brien\\my data\\", '"C:\\Tools\\O\'Brien\\status.cmd" --quote "\\"ok\\""'),
    ]
    for state_raw, delegate in cases:
        state_path = PureWindowsPath(state_raw)
        orig = {"model": "sonnet", "statusLine": {"type": "command", "command": delegate, "padding": 1}}
        wrapped = ops._plan_frozen_wrap(orig, exe, state_path)
        cmd = wrapped["statusLine"]["command"]
        rec_state, rec_delegate = ops._extract_bridge_args(cmd)
        assert rec_state == state_raw.rstrip("\\") and rec_delegate == delegate
        assert ops._bridge_owned_by_instance(cmd, state_path) is True
        assert ops._bridge_owned_by_instance(cmd, PureWindowsPath(r"C:\Users\Other\data")) is False
        assert ops._plan_frozen_wrap(wrapped, exe, state_path) == wrapped
        assert ops._plan_any_unwrap(wrapped, state_path) == orig
    legacy_posix = " ".join(shlex.quote(p) for p in (
        r"C:\Python312\python.exe", "-IB", r"C:\repo\collector\claude_statusline_bridge.py",
        "--state-dir", r"C:\Users\O'Brien\data", "--delegate-cmd", "echo 'hi'",
    ))
    assert ops._extract_bridge_args(legacy_posix) == (r"C:\Users\O'Brien\data", "echo 'hi'")


def test_settings_page_quota_card_interactions_optimistic_rollback_and_no_overflow(app):
    from PySide6.QtWidgets import QApplication, QScrollArea
    from desktop_ui.ipc_transport import Endpoint, IpcError
    from desktop_ui.main_window import MainWindow
    from desktop_ui.pages_settings import SettingsPage

    calls: list[dict] = []
    toasts: list[tuple[str, str]] = []

    def fake_perform(endpoint, on_success=None, body=None, on_error=None, **target):
        calls.append({"endpoint": endpoint, "body": body, "on_success": on_success, "on_error": on_error})
        return True

    page = SettingsPage(fake_perform, on_toast=lambda m, tone="good": toasts.append((m, tone)))
    page.render({
        "autostart": False, "theme": "light", "display_name": "Mac",
        "online_quota_enabled": False, "online_quota_sources": [],
        "online_quota_interval_s": 300, "claude_statusline_bridge_enabled": False,
    })

    q = page.quota
    assert q.claude_bridge.isChecked() is False
    assert q.online_enabled.isChecked() is False
    assert all(not sw.isEnabled() for sw in q.source_switches.values())
    assert not q.interval_combo.isEnabled()
    assert set(q.source_switches.keys()) == set(ONLINE_QUOTA_SOURCES)

    # 1) Claude bridge optimistic toggle rolls back cleanly when Claude is not installed
    q.claude_bridge.click()
    assert q.claude_bridge.isChecked() is True
    req = calls.pop()
    assert req["endpoint"] == Endpoint.SAVE_SETTINGS and req["body"] == {"claude_statusline_bridge_enabled": True}
    req["on_error"](IpcError("claude_not_installed", "missing", "", False))
    assert q.claude_bridge.isChecked() is False
    assert "未检测到已安装的 Claude Code" in q.feedback.text()

    # 2) Enabling online quota master switch unlocks the 4 agent toggles and interval selector
    q.online_enabled.click()
    assert q.online_enabled.isChecked() is True
    assert all(sw.isEnabled() for sw in q.source_switches.values())
    assert q.interval_combo.isEnabled()
    req = calls.pop()
    req["on_success"]({
        "autostart": False, "theme": "light", "display_name": "Mac",
        "online_quota_enabled": True, "online_quota_sources": [], "online_quota_interval_s": 300,
        "claude_statusline_bridge_enabled": False,
    })
    assert "请勾选" in q.feedback.text()

    # 3) Toggling Codex app-server + DeepSeek Harness persists exact 6-source contract, agy guide & Kimi key UI
    assert q.agy_guide_wrap.isHidden() is False and q.agy_ready_label.isHidden() is True
    assert "Codex 实时同步（app-server）" in q.source_switches["codex_cli"].text()
    assert "DeepSeek Harness（官方余额）" in q.source_switches["deepseek_harness"].text()
    q.source_switches["codex_cli"].click()
    calls.pop()["on_success"]({
        "online_quota_enabled": True, "online_quota_sources": ["codex_cli"], "online_quota_interval_s": 300,
        "agy_cli_installed": True,
    })
    assert q.agy_ready_label.isHidden() is False and q.agy_guide_wrap.isHidden() is True
    q.source_switches["deepseek_harness"].click()
    req = calls.pop()
    assert req["body"] == {
        "online_quota_enabled": True,
        "online_quota_sources": ["codex_cli", "deepseek_harness"],
        "online_quota_interval_s": 300,
    }
    req["on_success"]({
        "online_quota_enabled": True,
        "online_quota_sources": ["codex_cli", "deepseek_harness"],
        "online_quota_interval_s": 300,
    })
    assert "已启用 2 个来源" in q.feedback.text()

    # Kimi key password field rejects blank/space input locally, saves cleanly, clears input, and enables Clear
    assert q.clear_kimi_key_btn.isEnabled() is False
    q.kimi_key_input.setText("bad key with spaces")
    q.save_kimi_key_btn.click()
    assert not calls and "有效的 Kimi" in q.feedback.text()
    q.kimi_key_input.setText("sk-kimi-valid-key-999")
    q.save_kimi_key_btn.click()
    kreq = calls.pop()
    assert kreq["body"] == {"kimi_quota_api_key": "sk-kimi-valid-key-999"}
    kreq["on_success"]({"has_kimi_quota_key": True, "online_quota_enabled": True, "online_quota_sources": ["codex_cli"]})
    assert q.kimi_key_input.text() == "" and q.clear_kimi_key_btn.isEnabled() is True
    q.clear_kimi_key_btn.click()
    creq = calls.pop()
    assert creq["body"] == {"clear_kimi_quota_api_key": True}
    creq["on_success"]({"has_kimi_quota_key": False, "online_quota_enabled": True, "online_quota_sources": ["codex_cli"]})
    assert q.clear_kimi_key_btn.isEnabled() is False

    # 4) Verify zero horizontal clipping/overflow inside MainWindow scroll area at both 840px and min 620px
    win = MainWindow()
    win.timer.stop()
    win.show()
    try:
        win.tabs.setCurrentIndex(3)
        win._render_settings({
            "autostart": False, "theme": "light", "display_name": "Mac",
            "online_quota_enabled": True,
            "online_quota_sources": list(ONLINE_QUOTA_SOURCES),
            "online_quota_interval_s": 600,
            "claude_statusline_bridge_enabled": True,
        })
        scroll: QScrollArea = win.tabs._stack.widget(3)
        for test_w, test_h in ((840, 720), (620, 540)):
            win.resize(test_w, test_h)
            QApplication.processEvents()
            vp_w = scroll.viewport().width()
            assert win.settings.quota.card.minimumSizeHint().width() <= vp_w
            assert win.settings.quota.card.width() <= vp_w
    finally:
        from PySide6.QtCore import QCoreApplication, QEvent

        win.tray.hide()
        win.timer.stop()
        win.hide()
        win.deleteLater()
        page.widget.hide()
        page.widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
