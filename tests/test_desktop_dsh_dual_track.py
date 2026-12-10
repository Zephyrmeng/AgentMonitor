"""v1.1.0 tests for DSH dual-track monitoring, Windows pwsh syntax, sandbox IPC fallback, and zh-CN Win11 NICs."""
from __future__ import annotations

import asyncio
import http.client
import io
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
import urllib.error

import pytest

from collector.outbox import Outbox, profile_outbox_path
from desktop_runtime._agent_dsh_lifecycle import DSH_HOOKS_FILENAME, DSH_PATCH_FILENAME
from desktop_runtime._agent_hooks import hook_command
from desktop_runtime._agent_hooks_dsh import format_dsh_cordis_block
from desktop_runtime._agent_ownership import is_instance_handler
from desktop_runtime.agent_manager import AgentManager
from desktop_runtime.hook_entry import run_hook_helper
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.network import list_lan_interfaces, select_preferred_interface


def _write(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    atomic_write(path, raw)


def _install_bridge(dsh_home: Path, profile: str, version: str) -> Path:
    pkg = dsh_home / "profiles" / profile / "node_modules/@deepseek-ai/dsh-hooks-claude-code/package.json"
    _write(pkg, json.dumps({"name": "@deepseek-ai/dsh-hooks-claude-code", "version": version}) + "\n")
    return pkg


def _install_fake_dsh_cli(bin_dir: Path, version: str = "0.2.2-rc.5") -> Path:
    pkg_root = bin_dir / "node_modules/@deepseek-ai/dsh"
    _write(pkg_root / "package.json", json.dumps({"name": "@deepseek-ai/dsh", "version": version}) + "\n")
    cli = bin_dir / ("dsh.cmd" if os.name == "nt" else "dsh")
    _write(cli, "@echo off\r\n" if os.name == "nt" else "#!/bin/sh\nexit 0\n")
    if os.name != "nt":
        cli.chmod(0o755)
    return cli


def _make_helper(tmp_path: Path) -> Path:
    helper = tmp_path / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    _write(helper, "#!/bin/sh\nprintf '{}\\n'\n")
    if os.name != "nt":
        helper.chmod(0o700)
    return helper


def test_windows_dsh_hook_command_uses_native_pwsh_call_syntax(tmp_path):
    state = Path(r"C:\Users\alice's pc\AppData\Local\AgentMonitor\runtime-state.json")
    exe = [r"C:\Program Files\AgentMonitor\agent-monitor-hook.exe"]

    dsh_cmd = hook_command(exe, state, "deepseek_harness", "win32")
    # Must be valid direct PowerShell statements for `pwsh -Command "...; <cmd>"` without leading quoted exe string.
    assert not dsh_cmd.lstrip().startswith('"')
    assert "-EncodedCommand" not in dsh_cmd
    assert "& 'C:\\Program Files\\AgentMonitor\\agent-monitor-hook.exe'" in dsh_cmd
    assert "'--source' 'deepseek_harness'" in dsh_cmd
    assert "'--state' 'C:\\Users\\alice''s pc\\AppData\\Local\\AgentMonitor\\runtime-state.json'" in dsh_cmd
    assert "Write-Output '{}'" in dsh_cmd

    # Cross-version corrupt-salvage ownership matcher recognizes upgraded native PowerShell DSH commands
    upgraded_cmd = hook_command([r"D:\AgentMonitor\agent-monitor-hook.exe"], state, "deepseek_harness", "win32")
    assert is_instance_handler("deepseek_harness", dsh_cmd, state, upgraded_cmd) is True
    other_state = Path(r"C:\Users\bob\AppData\Local\AgentMonitor\runtime-state.json")
    assert is_instance_handler("deepseek_harness", dsh_cmd, other_state, upgraded_cmd) is False

    # Other win32 agents (cmd.exe hosts) MUST preserve the `"powershell.exe" ... -EncodedCommand ...` wrapper!
    for other_src in ("codex", "claude", "workbuddy", "kimi_code", "qwen_code", "qoder"):
        cmd_str = hook_command(exe, state, other_src, "win32")
        assert cmd_str.startswith('"') and "powershell.exe" in cmd_str and "-EncodedCommand " in cmd_str


def test_sandbox_permission_error_delivers_via_loopback_ipc_and_enforces_auth(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    pytest.importorskip("zeroconf")
    from desktop_runtime.core import DesktopCore

    data_dir = tmp_path / "core-data"
    home_dir = tmp_path / "home"
    proj_dir = home_dir / "work/demo-app"
    proj_dir.mkdir(parents=True)
    helper = _make_helper(tmp_path)

    async def _scenario():
        core = DesktopCore(
            data_dir, helper_executable=(str(helper),), home_dir=home_dir,
            env={"HOME": str(home_dir), "PATH": ""}, lan_host="127.0.0.1", lan_port=0, advertise=False,
        )
        await core.start()
        try:
            _write(data_dir / "mapping.json", json.dumps({
                "projects": [{"project_id": "proj-demo", "name": "DemoApp", "paths": [str(proj_dir)]}],
            }))
            await core.monitor_start()
            runtime = json.loads((data_dir / "ipc-runtime.json").read_text(encoding="utf-8"))
            port, bearer = runtime["port"], runtime["bearer"]
            state_path = data_dir / "runtime-state.json"

            # 1) Auth & validation gates on /ipc/v1/hooks/ingest (run off-thread so uvicorn event loop can serve)
            def _raw_post_sync(body: dict, headers: dict) -> int:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                try:
                    conn.request("POST", "/ipc/v1/hooks/ingest", body=json.dumps(body).encode("utf-8"), headers=headers)
                    resp = conn.getresponse()
                    resp.read()
                    return resp.status
                finally:
                    conn.close()

            assert await asyncio.to_thread(
                _raw_post_sync, {"events": []}, {"Host": f"127.0.0.1:{port}", "Authorization": "Bearer wrong"},
            ) == 401
            assert await asyncio.to_thread(
                _raw_post_sync, {"events": []},
                {"Host": f"127.0.0.1:{port}", "Authorization": f"Bearer {bearer}", "Origin": "http://evil.local"},
            ) == 403
            assert await asyncio.to_thread(
                _raw_post_sync, {"events": [{"not_a_valid_v1_event": True}]},
                {"Host": f"127.0.0.1:{port}", "Authorization": f"Bearer {bearer}", "Content-Type": "application/json"},
            ) == 400

            # 2) Simulate workspace-write sandbox denying routing_lock in hook_entry.py ( but allow host thread )
            import desktop_runtime.hook_entry as hook_entry_mod

            def _sandbox_denied_lock(*_a, **_kw):
                raise PermissionError(13, "Access is denied by workspace-write sandbox")

            monkeypatch.setattr(hook_entry_mod, "routing_lock", _sandbox_denied_lock)

            for idx, hook_payload in enumerate((
                {
                    "hook_event_name": "UserPromptSubmit",
                    "session_id": "dsh-sess-sandbox-01",
                    "cwd": str(proj_dir),
                    "prompt": "Fix Windows sandbox delivery",
                },
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "dsh-sess-sandbox-01",
                    "cwd": str(proj_dir),
                    "tool_name": "Bash",
                    "tool_input": {"command": "pytest -q"},
                },
            )):
                out_buf = io.StringIO()
                raw_in = json.dumps(hook_payload).encode("utf-8")
                monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=io.BytesIO(raw_in)))
                monkeypatch.setattr("sys.stdout", out_buf)
                rc = await asyncio.to_thread(
                    run_hook_helper, ["--source", "deepseek_harness", "--state", str(state_path)],
                )
                assert rc == 0 and out_buf.getvalue() == "{}\n", f"call {idx} broke neutral contract"

            # Verify events landed in active host Outbox, preserved turn continuity, redacted raw path, & updated board!
            outbox_file = profile_outbox_path(data_dir / "profiles", core.selected.profile_id)
            with Outbox(outbox_file) as host_q:
                queued = [
                    json.loads(b)
                    for (b,) in host_q.db.execute("SELECT body FROM queue ORDER BY position").fetchall()
                ]
                open_dsh = host_q.open_hook_sessions(sources=("deepseek_harness",))
            dsh_events = [e for e in queued if e.get("payload", {}).get("source") == "deepseek_harness"]
            assert len(dsh_events) >= 2
            turns = {e["payload"]["turn_id"] for e in dsh_events}
            assert len(turns) == 1, f"Expected turn continuity across sandbox calls, got {turns}"
            serialized = json.dumps(dsh_events)
            assert str(proj_dir) not in serialized and "dsh-sess-sandbox-01" not in serialized
            assert len(open_dsh) == 1

            status = core.status()
            running_items = status["board_summary"]["running_items"]
            assert any(r["source"] == "deepseek_harness" for r in running_items)
        finally:
            await core.close()

    asyncio.run(_scenario())


def test_dsh_dual_track_profile_isolation_version_gate_and_v101_migration(tmp_path):
    home = tmp_path / "home"
    dsh_home = home / ".dsh"
    bin_dir = tmp_path / "npm-bin"
    _install_fake_dsh_cli(bin_dir, version="0.2.2-rc.5")
    helper = _make_helper(tmp_path)
    state = tmp_path / "state/runtime-state.json"
    env = {"HOME": str(home), "PATH": str(bin_dir), "DSH_HOME": str(dsh_home)}

    # 1) Zero bridge plugins -> Enable succeeds directly in passive_projcache mode with exact @0.2.2-rc.5 guidance
    (dsh_home / "profiles/desktop").mkdir(parents=True)
    mgr = AgentManager(tmp_path / "data-1", helper, state, home_dir=home, platform="test", env=env)
    enabled_passive = mgr.enable("deepseek_harness")
    assert enabled_passive["status"] == "connected_idle"
    assert enabled_passive["dsh_mode"] == "passive_projcache"
    assert enabled_passive["optional_command"] == (
        "dsh plugin --profile web add @deepseek-ai/dsh-hooks-claude-code@0.2.2-rc.5"
    )
    assert "--profile default" not in enabled_passive["optional_command"]
    assert not (dsh_home / DSH_PATCH_FILENAME).exists()
    assert not (dsh_home / "profiles/desktop" / DSH_PATCH_FILENAME).exists()
    assert not (dsh_home / DSH_HOOKS_FILENAME).exists()

    # 2) Incompatible 0.0.1-rc.5 plugin installed in profiles/web -> REFUSED for Cordis injection, stays safe passive!
    _install_bridge(dsh_home, "web", "0.0.1-rc.5")
    mgr_bad = AgentManager(tmp_path / "data-bad", helper, state, home_dir=home, platform="test", env=env)
    res_bad = mgr_bad.enable("dsh")
    assert res_bad["status"] == "connected_idle"
    assert res_bad["dsh_mode"] == "passive_projcache"
    assert "0.0.1-rc.5" in res_bad["guidance"]
    assert "@0.2.2-rc.5" in res_bad["optional_command"]
    assert not (dsh_home / "profiles/web" / DSH_PATCH_FILENAME).exists()
    assert not (dsh_home / DSH_PATCH_FILENAME).exists()

    # 3) Compatible 0.2.2-rc.5 in profiles/web + unconfigured profiles/desktop -> ONLY profiles/web is patched!
    _install_bridge(dsh_home, "web", "0.2.2-rc.5")
    mgr_iso = AgentManager(tmp_path / "data-iso", helper, state, home_dir=home, platform="test", env=env)
    res_iso = mgr_iso.enable("deepseek_harness")
    assert res_iso["status"] == "connected_idle"
    assert res_iso["dsh_mode"] == "profile_hooks"
    assert (dsh_home / "profiles/web" / DSH_PATCH_FILENAME).is_file()
    assert (dsh_home / DSH_HOOKS_FILENAME).is_file()
    assert not (dsh_home / "profiles/desktop" / DSH_PATCH_FILENAME).exists()
    assert not (dsh_home / DSH_PATCH_FILENAME).exists()

    # If user later downgrades profiles/web to 0.0.1-rc.5, check warns & repair cleanly reverts to passive_projcache!
    _install_bridge(dsh_home, "web", "0.0.1-rc.5")
    degraded = mgr_iso.check("dsh")
    assert degraded["status"] == "error" and degraded["can_repair"] is True
    healed = mgr_iso.repair("dsh")
    assert healed["status"] == "connected_idle" and healed["dsh_mode"] == "passive_projcache"
    assert not (dsh_home / "profiles/web" / DSH_PATCH_FILENAME).exists()
    assert not (dsh_home / DSH_HOOKS_FILENAME).exists()

    # 4) v1.0.1 legacy global $DSH_HOME/cordis.patch.yml migration preserves user blocks and unblocks desktop!
    _install_bridge(dsh_home, "web", "0.2.2-rc.5")
    hooks_path = dsh_home / DSH_HOOKS_FILENAME
    user_root_yaml = (
        "# User global Cordis rule\n"
        "- enable:\n"
        "    id: builtin-logger\n"
    )
    root_patch = dsh_home / DSH_PATCH_FILENAME
    _write(root_patch, user_root_yaml + "\n" + format_dsh_cordis_block(hooks_path))
    mgr_mig = AgentManager(tmp_path / "data-mig", helper, state, home_dir=home, platform="test", env=env)
    # Write a genuine v1.0.1 ownership record (no "mode" key, path pointing at root cordis.patch.yml)
    cmd, desired = mgr_mig._command_and_desired("deepseek_harness")
    import hashlib
    v101_rec = {
        "path": str(root_patch),
        "hooks_path": str(hooks_path),
        "command": cmd,
        "digest": hashlib.sha256(cmd.encode()).hexdigest(),
        "patch_existed_before": True,
        "slots": {ev: {"index": 0, "group": grp} for ev, grp in desired.items()},
        "registered_at": "2026-12-01T00:00:00+00:00",
    }
    _write(mgr_mig.manifest, json.dumps({"agents": {"deepseek_harness": v101_rec}}))
    _write(hooks_path, json.dumps({"hooks": {ev: [grp] for ev, grp in desired.items()}}))

    chk_v101 = mgr_mig.check("dsh")
    assert chk_v101["status"] == "error" and chk_v101["can_repair"] is True
    migrated = mgr_mig.repair("dsh")
    assert migrated["status"] == "connected_idle" and migrated["dsh_mode"] == "profile_hooks"
    assert root_patch.read_text(encoding="utf-8") == user_root_yaml
    assert "agent-monitor-hooks" not in root_patch.read_text(encoding="utf-8")
    assert format_dsh_cordis_block(hooks_path) in (dsh_home / "profiles/web" / DSH_PATCH_FILENAME).read_text(encoding="utf-8")


def _write_dsh_proj_v3(dsh_home: Path, sid: str, *, cwd: str, title: str, seq: int, prompt_ms: int) -> Path:
    path = dsh_home / "storages/session_projcache/sessions" / f"{sid}.json"
    _write(path, json.dumps({
        "identity": {"formatVersion": 3, "createdAt": prompt_ms - 1000, "cwd": cwd, "isSeeded": False},
        "rows": {
            "title": {"seq": seq, "val": title},
            "sessionListMetadata": {"seq": seq, "val": {"lastPromptAt": prompt_ms}},
        },
    }))
    return path


def test_core_telemetry_loop_dsh_passive_events_and_hook_dedup(tmp_path):
    pytest.importorskip("cryptography")
    pytest.importorskip("zeroconf")
    from desktop_runtime.core import DesktopCore

    data_dir = tmp_path / "core-data"
    home_dir = tmp_path / "home"
    dsh_home = home_dir / ".dsh"
    proj_dir = home_dir / "work/alpha"
    proj_dir.mkdir(parents=True)
    # Pre-existing cold session before enabling must NOT be replayed
    _write_dsh_proj_v3(
        dsh_home, "old_sess", cwd=str(proj_dir), title="Historical Task", seq=3, prompt_ms=1765100000000,
    )
    fake_bin = tmp_path / "bin"
    _install_fake_dsh_cli(fake_bin, "0.2.2-rc.5")
    helper = _make_helper(tmp_path)

    async def _scenario():
        core = DesktopCore(
            data_dir, helper_executable=(str(helper),), home_dir=home_dir,
            env={"HOME": str(home_dir), "PATH": str(fake_bin), "DSH_HOME": str(dsh_home)},
            lan_host="127.0.0.1", lan_port=0, advertise=False,
        )
        await core.start()
        try:
            _write(data_dir / "mapping.json", json.dumps({
                "projects": [{"project_id": "proj-alpha", "name": "Alpha", "paths": [str(proj_dir)]}],
            }))
            en = core.agent_action("deepseek_harness", "enable")
            assert en["status"] == "connected_idle" and en["dsh_mode"] == "passive_projcache"
            await core.monitor_start()

            sender = core.controller._sender.sender
            t0 = time.monotonic() + 20.0
            # Tick 1 ensures cold baseline is established (zero historical replay for old_sess)
            assert sender.telemetry.poll_dsh_passive(t0, outbox=sender.outbox) == []

            # Tick 2: new Web/Desktop session appears in storages/session_projcache/sessions -> emitted & on board!
            _write_dsh_proj_v3(
                dsh_home, "live_web_sess", cwd=str(proj_dir), title="Web Passive Run", seq=2, prompt_ms=1765160005000,
            )
            emitted = sender.telemetry.poll_dsh_passive(t0 + 6.0, outbox=sender.outbox)
            assert len(emitted) >= 1
            assert all(ev["payload"]["source"] == "deepseek_harness" for ev in emitted)
            board = core.status()["board_summary"]
            assert any(r["source"] == "deepseek_harness" for r in board["running_items"])

            # Tick 3: session already managed by live Hook (in open_hook_sessions) is yielded/skipped by passive poller!
            from collector.hook_cli import observe_record
            from collector.redactor import Redactor
            red = Redactor.load(data_dir / "mapping.json")
            observe_record(
                {"hook_event_name": "UserPromptSubmit", "session_id": "hook_live_sess", "cwd": str(proj_dir)},
                "deepseek_harness", red, sender.outbox,
            )
            _write_dsh_proj_v3(
                dsh_home, "hook_live_sess", cwd=str(proj_dir), title="Hook Managed Run", seq=4, prompt_ms=1765160009000,
            )
            assert sender.telemetry.poll_dsh_passive(t0 + 12.0, outbox=sender.outbox) == []
        finally:
            await core.close()

    asyncio.run(_scenario())


def test_chinese_windows_11_ethernet_priority_and_apipa_bluetooth_filtering(monkeypatch):
    def _ad(name, ip, index=1, desc=""):
        return SimpleNamespace(name=name, nice_name=desc, index=index, ips=[SimpleNamespace(ip=ip)])

    win11_zh_adapters = [
        _ad("本地连接* 1", "169.254.11.22", 11, "Microsoft Wi-Fi Direct Virtual Adapter"),
        _ad("本地连接* 2", "169.254.33.44", 12, "Microsoft Wi-Fi Direct Virtual Adapter #2"),
        _ad("蓝牙网络连接", "169.254.55.66", 13, "Bluetooth Device (Personal Area Network)"),
        _ad("WLAN", "169.254.77.88", 14, "Intel(R) Wi-Fi 6E AX211 160MHz"),
        _ad("vEthernet (WSL)", "172.24.80.1", 15, "Hyper-V Virtual Ethernet Adapter"),
        _ad("以太网", "192.168.31.218", 5, "Realtek Gaming 2.5GbE Family Controller"),
    ]
    monkeypatch.setattr("platform_adapters.network._default_addresses", lambda: {"192.168.31.218"})
    clean_ifaces = list_lan_interfaces(adapters=win11_zh_adapters)
    assert [i.name for i in clean_ifaces] == ["以太网"]
    assert [i.address for i in clean_ifaces] == ["192.168.31.218"]

    all_ifaces = list_lan_interfaces(adapters=win11_zh_adapters, include_virtual=True)
    preferred = select_preferred_interface(all_ifaces)
    assert preferred is not None and preferred.name == "以太网" and preferred.address == "192.168.31.218"


def test_windows_v101_encoded_to_v110_native_pwsh_upgrade_and_unowned_root_dup_guard(tmp_path):
    import hashlib
    from desktop_runtime._agent_dsh_profiles import clean_legacy_root_cordis_patch
    from desktop_runtime._agent_hooks import expected_groups

    home = tmp_path / "win-home"
    dsh_home = home / ".dsh"
    _install_bridge(dsh_home, "web", "0.2.2-rc.5")
    helper_v1 = tmp_path / "app-v1/agent-monitor-hook.exe"
    helper_v2 = tmp_path / "app-v2/agent-monitor-hook.exe"
    _write(helper_v1, "MZ")
    _write(helper_v2, "MZ")
    # Include Unicode curly apostrophe ’ in state path to verify symmetric escaping & ownership matching
    state = tmp_path / "alice’s state/runtime-state.json"
    env = {"USERPROFILE": str(home), "DSH_HOME": str(dsh_home), "PATH": "", "SystemRoot": r"C:\Windows"}

    # Build genuine v1.0.1 Windows `-EncodedCommand` command (borrowing non-DSH win32 encoder + replacing source)
    v101_win_cmd = hook_command([str(helper_v1)], state, "claude", "win32", env)
    # Re-encode with `--source deepseek_harness` as v1.0.1 did before native pwsh syntax existed
    import base64
    raw_b64 = v101_win_cmd.rsplit("-EncodedCommand ", 1)[1]
    v101_script = base64.b64decode(raw_b64).decode("utf-16-le").replace("'claude'", "'deepseek_harness'")
    v101_dsh_cmd = (
        v101_win_cmd.rsplit("-EncodedCommand ", 1)[0]
        + "-EncodedCommand "
        + base64.b64encode(v101_script.encode("utf-16-le")).decode("ascii")
    )
    v101_desired = expected_groups("deepseek_harness", v101_dsh_cmd)
    hooks_path = dsh_home / DSH_HOOKS_FILENAME
    root_patch = dsh_home / DSH_PATCH_FILENAME
    user_root = "# Keep user root block\n- enable:\n    id: user-plugin\n"
    full_root = user_root + "\n" + format_dsh_cordis_block(hooks_path)
    _write(root_patch, full_root)
    _write(hooks_path, json.dumps({"hooks": {ev: [grp] for ev, grp in v101_desired.items()}}))

    # 1) Guard: unowned duplicated root patch must NOT be wiped by clean_legacy_root_cordis_patch
    dup_patch = tmp_path / "unowned-dup-cordis.patch.yml"
    tampered_blk = format_dsh_cordis_block(Path("/custom/other-hooks.json"))
    dup_content = format_dsh_cordis_block(hooks_path) + "\n" + tampered_blk
    _write(dup_patch, dup_content)
    assert clean_legacy_root_cordis_patch(dup_patch, hooks_path, legacy_record=None) is False
    assert dup_patch.read_text(encoding="utf-8") == dup_content

    # 2) Windows v1.0.1 -> v1.1.0 migration: preflight failure must NOT delete root patch prematurely!
    data_dir = tmp_path / "win-data"
    mgr = AgentManager(data_dir, (str(helper_v1),), state, home_dir=home, platform="win32", env=env)
    v101_rec = {
        "path": str(root_patch), "hooks_path": str(hooks_path), "command": v101_dsh_cmd,
        "digest": hashlib.sha256(v101_dsh_cmd.encode()).hexdigest(), "patch_existed_before": True,
        "slots": {ev: {"index": 0, "group": grp} for ev, grp in v101_desired.items()},
        "registered_at": "2026-12-01T00:00:00+00:00",
    }
    _write(mgr.manifest, json.dumps({"agents": {"deepseek_harness": v101_rec}}))
    web_patch = dsh_home / "profiles/web" / DSH_PATCH_FILENAME
    _write(web_patch, tampered_blk)  # Pre-existing unowned conflict in profiles/web
    blocked = mgr.repair("dsh")
    assert blocked["status"] == "error"
    assert root_patch.read_text(encoding="utf-8") == full_root  # Untouched on preflight error!

    # Resolve conflict -> repair upgrades cleanly to native pwsh command + profile_hooks!
    web_patch.unlink()
    repaired = mgr.repair("dsh")
    assert repaired["status"] == "connected_idle" and repaired["dsh_mode"] == "profile_hooks"
    assert root_patch.read_text(encoding="utf-8") == user_root
    new_hooks_text = hooks_path.read_text(encoding="utf-8")
    assert "-EncodedCommand" not in new_hooks_text and "$ProgressPreference=" in new_hooks_text

    # 3) valid_profile_hooks helper path upgrade (app-v1 -> app-v2) marks can_repair=True (not tampered) & repairs!
    mgr_v2 = AgentManager(data_dir, (str(helper_v2),), state, home_dir=home, platform="win32", env=env)
    chk_v2 = mgr_v2.check("dsh")
    assert chk_v2["status"] == "error" and chk_v2["can_repair"] is True
    assert mgr_v2.repair("dsh")["status"] == "connected_idle"
    assert "app-v2" in hooks_path.read_text(encoding="utf-8")


def test_qt_dsh_passive_card_optional_command_and_devices_apipa_dropdown(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from desktop_ui.pages_agents import AgentCardWidget
    from desktop_ui.pages_devices import DevicesPage

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    card = AgentCardWidget("deepseek_harness", lambda *_: None)
    card.show()
    card.update_data({
        "id": "deepseek_harness",
        "name": "DeepSeek Harness",
        "installed": True,
        "status": "connected_idle",
        "dsh_mode": "passive_projcache",
        "detail": "Plugin-free session_projcache monitoring enabled.",
        "guidance": "已开启免插件只读监控（覆盖 Web / Desktop / CLI 会话与回复状态）。",
        "optional_command": "dsh plugin --profile web add @deepseek-ai/dsh-hooks-claude-code@0.2.2-rc.5",
        "config_path": "/tmp/.dsh",
        "can_enable": False,
        "can_repair": False,
        "can_disable": True,
        "last_signal_at": None,
    })
    app.processEvents()
    assert "免插件只读监控" in card.guidance_label.text()
    assert card.fix_cmd_wrap.isVisible() is True
    assert "@0.2.2-rc.5" in card.fix_cmd_label.text()
    assert card.error_label.isVisible() is False

    dev_page = DevicesPage(lambda *a, **kw: None, lambda *a, **kw: None, lambda: None, lambda **kw: None, lambda *a: None)
    dev_page.render_network({
        "selected_ip": "",
        "interfaces": [
            {"name": "以太网", "ip": "192.168.31.218", "is_default": True, "is_virtual": False},
            {"name": "本地连接* 1", "ip": "169.254.11.22", "is_default": False, "is_virtual": True},
            {"name": "蓝牙网络连接", "ip": "169.254.55.66", "is_default": False, "is_virtual": True},
            {"name": "WLAN", "ip": "169.254.77.88", "is_default": False, "is_virtual": False},
            {"name": "以太网", "ip": "fe80::1234%5", "is_default": False, "is_virtual": False},
        ],
    })
    items = [dev_page.interface.itemText(i) for i in range(dev_page.interface.count())]
    assert items == [
        "自动选择（当前 以太网 · 192.168.31.218）",
        "以太网 · 192.168.31.218 · 首选",
    ]



def test_dsh_same_named_profiles_keep_path_metadata_and_detect_content_upgrade(tmp_path, monkeypatch):
    from desktop_runtime import _agent_dsh_discovery, _agent_dsh_lifecycle

    home, data = tmp_path / "home", tmp_path / "data"
    dsh_home = tmp_path / "dsh"
    profiles = [base / "profiles" / "same" for base in (dsh_home, tmp_path / "secondary")]
    for profile in profiles:
        _write(profile / "cordis.yml", "plugins: []\n")
        _write(profile / "package.json", '{"name":"@deepseek-ai/dsh-profile-same"}')
    patches = [profile / DSH_PATCH_FILENAME for profile in profiles]
    _write(patches[1], "[]\n")
    foreign = dsh_home / DSH_HOOKS_FILENAME
    _write(foreign, '{"hooks":{"Stop":[{"command":"third-party"}]}}')
    manager = AgentManager(data, _make_helper(tmp_path), tmp_path / "state.json", home_dir=home,
                           platform="darwin", env={"HOME": str(home), "DSH_HOME": str(dsh_home), "PATH": ""})
    monkeypatch.setattr(_agent_dsh_lifecycle, "scan_dsh_profiles", lambda *_a, **_k:
                        _agent_dsh_lifecycle.DshBridgeScan(None, (), (), observer_profiles=tuple(("same", path) for path in patches)))
    assert manager.enable("dsh")["dsh_mode"] == "dsh_observer"
    installed = data / "managed-plugins" / "dsh-observer" / "index.mjs"
    updated = installed.read_bytes() + b"\n// same-version update\n"
    monkeypatch.setattr(_agent_dsh_lifecycle, "bundled_dsh_observer_bytes", lambda: updated)
    monkeypatch.setattr(_agent_dsh_discovery, "bundled_dsh_observer_bytes", lambda *_: updated)
    status = manager.check("dsh")
    assert status["status"] == "error" and status["can_repair"]
    assert manager.repair("dsh")["dsh_mode"] == "dsh_observer"
    assert installed.read_bytes() == updated
    assert manager.check("dsh")["status"] == "connected_idle"
    previous = foreign.read_bytes()
    manager.disable("dsh")
    assert foreign.read_bytes() == previous
    assert not patches[0].exists()
    assert patches[1].read_text().strip() == "[]"
