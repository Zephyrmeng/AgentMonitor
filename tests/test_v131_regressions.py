"""Regression tests for v1.3.1 fixes discovered during fresh-install dogfooding."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import io
import json
import multiprocessing
import os
import sys
import tempfile

import pytest
from pathlib import Path
from types import SimpleNamespace

from desktop_runtime import _agent_antigravity_ops as agy_ops
from desktop_runtime._agent_antigravity_ops import antigravity_plugin_dir
from desktop_runtime.agent_manager import AgentManager
from desktop_runtime.doctor import run_doctor
from desktop_ui._agent_ai_prompt import build_doctor_ai_prompt


def _make_helper(tmp_path: Path) -> Path:
    helper = tmp_path / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text("#!/bin/sh\nprintf '{}\\n'\n", encoding="utf-8")
    if os.name != "nt":
        helper.chmod(0o755)
    return helper


@pytest.fixture
def private_plugin_lock(tmp_path, monkeypatch):
    path = tmp_path / "native-plugin.lock"
    monkeypatch.setattr(agy_ops, "_antigravity_mutation_lock_path", lambda: path)
    return path


@pytest.fixture
def native_plugin_install(tmp_path, private_plugin_lock):
    home = tmp_path / "home"
    (home / ".gemini/antigravity").mkdir(parents=True)
    env = {"HOME": str(home), "PATH": "", "AGENT_MONITOR_AGY_NATIVE_PLUGIN": "1"}

    def manager(instance):
        root = tmp_path / instance
        return AgentManager(root / "data", _make_helper(root), root / "state.json",
                            home_dir=home, platform="darwin", env=env)

    first = manager("first")
    assert first.enable("antigravity")["status"] == "connected_idle"
    return first, manager, antigravity_plugin_dir(home, env)


def test_native_plugin_disable_after_takeover_preserves_both_files(native_plugin_install):
    first, manager, directory = native_plugin_install
    hooks, plugin = directory / "hooks.json", directory / "plugin.json"
    first_hooks, manifest = hooks.read_bytes(), plugin.read_bytes()
    second = manager("second")
    assert second.enable("antigravity")["status"] == "connected_idle"
    second_hooks = hooks.read_bytes()
    assert first_hooks != second_hooks and plugin.read_bytes() == manifest

    assert first.disable("antigravity")["status"] == "not_enabled"
    assert (hooks.read_bytes(), plugin.read_bytes()) == (second_hooks, manifest)
    assert second.check("antigravity")["status"] == "connected_idle"


@pytest.mark.parametrize(("action", "case_alias"), [("enable", False), ("repair", False), ("enable", True)])
def test_native_plugin_takeover_contends_during_disable(native_plugin_install, monkeypatch, action, case_alias):
    first, manager, directory = native_plugin_install
    second = manager("second")
    if case_alias:
        base = directory.parent.parent
        alternate = base.with_name(base.name.capitalize())
        if not alternate.exists() or not alternate.samefile(base):
            pytest.skip("requires a case-insensitive test directory")
        second.env["GEMINI_CONFIG_DIR"] = str(alternate)
    takeover = getattr(second, action)
    backup = agy_ops.mirror_private_backup
    lock = agy_ops.RoutingLock
    monkeypatch.setattr(agy_ops, "RoutingLock", lambda path: lock(path, timeout=0))
    attempts = []

    def backup_while_contended(data_dir, agent, path, raw):
        if data_dir == first.data_dir and path.name == "hooks.json":
            # Both ownership reads have completed. Attempt the takeover before the first unlink.
            attempts.append(takeover(agent)["status"])
        return backup(data_dir, agent, path, raw)

    monkeypatch.setattr(agy_ops, "mirror_private_backup", backup_while_contended)
    assert first.disable("antigravity")["status"] == "not_enabled"
    assert attempts == ["error"]
    assert takeover("antigravity")["status"] == "connected_idle"
    assert (directory / "hooks.json").is_file() and (directory / "plugin.json").is_file()
    assert second.check("antigravity")["status"] == "connected_idle"


def _disable_in_child(manager, lock_path):
    paths = []
    lock = agy_ops.RoutingLock

    def record_lock(path):
        paths.append(path)
        return lock(path, timeout=0)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(agy_ops, "_antigravity_mutation_lock_path", lambda: lock_path)
        patch.setattr(agy_ops, "RoutingLock", record_lock)
        return manager.disable("antigravity")["status"], paths


@pytest.mark.parametrize("platform,local_appdata", [("posix", None), ("nt", "configured"), ("nt", None)])
def test_native_plugin_lock_path_is_independent_of_temp(tmp_path, monkeypatch, platform, local_appdata):
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(agy_ops, "os", SimpleNamespace(name=platform, environ=os.environ, getuid=lambda: 123))
    if local_appdata:
        parent = tmp_path / local_appdata
        monkeypatch.setenv("LOCALAPPDATA", str(parent))
    else:
        parent = home / "AppData" / "Local"
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
    expected = (Path("/tmp/agent-monitor-u123-agy-native-plugin.lock") if platform == "posix"
                else parent / "agent-monitor-agy-native-plugin.lock")
    for name in ("tmp-a", "tmp-b"):
        root = tmp_path / name
        root.mkdir()
        for key in ("TMPDIR", "TEMP", "TMP"):
            monkeypatch.setenv(key, str(root))
        monkeypatch.setattr(tempfile, "tempdir", None)
        assert agy_ops._antigravity_mutation_lock_path() == expected
    if platform == "nt":
        assert parent.is_dir()


def test_first_plugin_install_holds_lock_across_parent_creation(native_plugin_install, private_plugin_lock,
                                                               monkeypatch, tmp_path):
    _, manager, _ = native_plugin_install
    first, second = manager("installer"), manager("contender")
    config = tmp_path / "new-config"
    config.mkdir()
    alternate = config.with_name(config.name.upper())
    data_alias = Path("/System/Volumes/Data") / config.resolve().relative_to(config.anchor)
    if sys.platform == "darwin" and data_alias.exists() and data_alias.samefile(config):
        alternate = data_alias
    elif not alternate.exists() or not alternate.samefile(config):
        alternate = tmp_path / "home" / ".." / config.name
    assert str(alternate) != str(config)
    assert alternate.samefile(config) and not (config / "plugins").exists()
    first.env["GEMINI_CONFIG_DIR"], second.env["GEMINI_CONFIG_DIR"] = str(config), str(alternate)
    lock_paths = []
    lock, write = agy_ops.RoutingLock, agy_ops.atomic_write

    def record_lock(path):
        lock_paths.append(path)
        return lock(path, timeout=0)

    monkeypatch.setattr(agy_ops, "RoutingLock", record_lock)
    expected = private_plugin_lock
    attempts = []
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        def write_during_enable(path, raw):
            if path.name == "plugin.json":
                assert (config / "plugins").is_dir()
                attempts.append(pool.submit(_disable_in_child, second, expected).result(timeout=15))
            write(path, raw)

        monkeypatch.setattr(agy_ops, "atomic_write", write_during_enable)
        assert first.enable("antigravity")["status"] == "connected_idle"
        assert attempts == [("error", [expected])]
        assert pool.submit(_disable_in_child, second, expected).result(timeout=15) == ("not_enabled", [expected])
    assert lock_paths == [expected]


@pytest.mark.parametrize("anchor", ["owned", "missing"])
def test_native_plugin_disable_cleans_owned_files_and_directory(native_plugin_install, anchor):
    first, _, directory = native_plugin_install
    hooks, plugin = directory / "hooks.json", directory / "plugin.json"
    expected = {path.name: path.read_bytes() for path in (hooks, plugin)}
    if anchor == "missing":
        hooks.unlink()
        del expected[hooks.name]
    assert first.disable("antigravity")["status"] == "not_enabled"
    assert not directory.exists()
    backups = first.data_dir / "backups" / "antigravity"
    for name, raw in expected.items():
        backup, = backups.glob(f"{name}.*.bak")
        assert backup.read_bytes() == raw


@pytest.mark.parametrize("anchor", ["edited", "dangling_symlink", "directory"])
def test_native_plugin_disable_preserves_unowned_anchor_and_manifest(native_plugin_install, anchor):
    first, _, directory = native_plugin_install
    hooks, plugin = directory / "hooks.json", directory / "plugin.json"
    manifest = plugin.read_bytes()
    hooks.unlink()
    if anchor == "edited":
        hooks.write_bytes(b'{"user": true}')
    elif anchor == "directory":
        hooks.mkdir()
    else:
        try:
            hooks.symlink_to("missing-target")
        except OSError:
            if os.name == "nt":
                pytest.skip("Windows symlink privilege unavailable")
            raise
    assert first.disable("antigravity")["status"] == "not_enabled"
    assert plugin.read_bytes() == manifest
    if anchor == "edited":
        assert hooks.read_bytes() == b'{"user": true}'
    elif anchor == "directory":
        assert hooks.is_dir()
    else:
        assert hooks.readlink() == Path("missing-target")


def test_native_plugin_disable_preserves_user_edited_manifest(native_plugin_install):
    first, _, directory = native_plugin_install
    plugin = directory / "plugin.json"
    plugin.write_bytes(b'{"user": true}')
    assert first.disable("antigravity")["status"] == "not_enabled"
    assert not (directory / "hooks.json").exists()
    assert plugin.read_bytes() == b'{"user": true}'


def test_antigravity_native_plugin_wraps_hooks_under_named_top_key_and_migrates_flat_legacy(tmp_path, private_plugin_lock):
    home, data_dir, state_file = tmp_path / "home", tmp_path / "data", tmp_path / "state.json"
    (home / ".gemini" / "antigravity").mkdir(parents=True)
    helper = _make_helper(tmp_path)
    env = {"HOME": str(home), "PATH": "", "AGENT_MONITOR_AGY_NATIVE_PLUGIN": "1"}
    mgr = AgentManager(data_dir, helper, state_file, home_dir=home, platform="darwin", env=env)

    # Simulate broken v1.2.0/v1.3.0 flat hooks.json without top-level "agent_monitor_desktop" key.
    plug_dir = antigravity_plugin_dir(home, env)
    plug_dir.mkdir(parents=True)
    (plug_dir / "plugin.json").write_text('{"name":"agent-monitor","version":"1.2.0"}\n', encoding="utf-8")
    (plug_dir / "hooks.json").write_text(json.dumps({
        "enabled": True,
        "Stop": [{"type": "command", "command": f"{helper} --source antigravity --state {state_file}", "timeout": 2}],
    }), encoding="utf-8")

    en = mgr.enable("antigravity")
    assert en["status"] == "connected_idle" and en.get("install_mode") == "native_plugin"
    hooks_doc = json.loads((plug_dir / "hooks.json").read_text(encoding="utf-8"))
    assert list(hooks_doc.keys()) == ["agent_monitor_desktop"]
    grp = hooks_doc["agent_monitor_desktop"]
    assert grp["enabled"] is True
    for ev in ("SessionStart", "PreInvocation", "PostInvocation", "PostToolUse", "Stop"):
        assert ev in grp and isinstance(grp[ev], list) and grp[ev]

    # Re-checking must remain clean and connected (no drift).
    assert mgr.check("antigravity")["status"] == "connected_idle"


@pytest.mark.parametrize("source", ["codex", "codex_cli", "codex_desktop"])
def test_codex_permission_hook_only_observes(tmp_path, monkeypatch, capsys, source):
    from desktop_runtime import hook_entry
    from desktop_runtime._control_hook_bridge import normalize_control_source

    record = {"hook_event_name": "PermissionRequest", "session_id": "session"}
    state = tmp_path / "runtime-state.json"
    state.write_text("{}", encoding="utf-8")
    observed, bridged = [], []
    monkeypatch.setattr(hook_entry, "_observe_direct", lambda *args: observed.append(args[2:4]))
    monkeypatch.setattr(hook_entry, "run_permission_hook_bridge", lambda *args, **kw: bridged.append(args))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(record).encode())))
    assert normalize_control_source(source) is None
    assert not hook_entry.is_control_hook_candidate(source, record)
    assert hook_entry.run_hook_helper(["--source", source, "--state", str(state), "--control-wait-sec", "115"]) == 0
    output = capsys.readouterr()
    assert (observed, bridged, output.out.strip(), output.err) == ([(record, source)], [], "{}", "")


def test_doctor_treats_real_desktop_core_as_non_isolated_and_allows_codex_control_timeout(
    tmp_path: Path, monkeypatch,
) -> None:
    seen_custom_env: list[bool] = []
    import desktop_runtime.doctor as doctor_mod

    real_probe = doctor_mod._probe_binaries

    def spy_probe(home, env, custom_env, installed_map, verbose):
        seen_custom_env.append(custom_env)
        return real_probe(home, env, custom_env, installed_map, verbose)

    monkeypatch.setattr(doctor_mod, "_probe_binaries", spy_probe)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    real_home = Path.home().resolve()

    fake_core = SimpleNamespace(
        monitoring=True,
        helper=_make_helper(tmp_path),
        selected=SimpleNamespace(mode="lan", profile_id="00000000-0000-4000-8000-000000000001", device_id="d1"),
        lan_running=False,
        lan=SimpleNamespace(bound_host="127.0.0.1", port=0, discovery_error=None, _advertiser=False, _server=None, app=None),
        list_agents=lambda: [],
        status=lambda: {"monitoring": True, "mode": "lan"},
    )

    # 1. Real desktop core (core is not None and home_dir == Path.home()) -> custom_env must be False
    run_doctor(data_dir, core=fake_core, home_dir=real_home, env={"HOME": str(real_home), "PATH": "/usr/bin:/bin"})
    assert seen_custom_env[-1] is False

    # 2. Isolated test core (home_dir != Path.home()) -> custom_env remains True
    iso_home = tmp_path / "iso_home"
    iso_home.mkdir()
    run_doctor(data_dir, core=fake_core, home_dir=iso_home, env={"HOME": str(iso_home), "PATH": ""})
    assert seen_custom_env[-1] is True

    # 3. Codex PermissionRequest with --control-wait-sec and timeout 120 must not trigger codex_hook_blocking_risk
    codex_dir = iso_home / ".codex"
    codex_dir.mkdir()
    (codex_dir / "config.toml").write_text("[features]\nhooks = true\n", encoding="utf-8")
    (codex_dir / "hooks.json").write_text(json.dumps({
        "hooks": {
            "PermissionRequest": [{
                "hooks": [{
                    "type": "command",
                    "command": "agent-monitor-hook --source codex --state /tmp/s.json --control-wait-sec 115",
                    "timeout": 120,
                }],
            }],
        },
    }), encoding="utf-8")
    rep = run_doctor(data_dir, home_dir=iso_home, env={"HOME": str(iso_home), "PATH": ""})
    codex_chk = next(c for c in rep["checks"] if c["id"] == "codex_hooks_status")
    assert codex_chk["category"] != "codex_hook_blocking_risk"


def test_ai_prompt_guardrail_reflects_v13_opt_in_control_boundary() -> None:
    prompt = build_doctor_ai_prompt({"overall_status": "PASS", "counts": {"pass": 1, "warn": 0, "fail": 0}, "checks": []})
    assert "默认只读监控" in prompt
    assert "仅在桌面端主动开启总开关后支持局域网轻量交互控制" in prompt


@pytest.mark.parametrize("registered", [False, True])
def test_antigravity_disable_checks_native_ownership_and_ignores_manual_conflict(tmp_path, registered, private_plugin_lock):
    from desktop_runtime._agent_hooks import hook_command

    home, data_dir, state = tmp_path / "home", tmp_path / "data", tmp_path / "state.json"
    (home / ".gemini/antigravity").mkdir(parents=True)
    helper = _make_helper(tmp_path)
    env = {"HOME": str(home), "PATH": "", "AGENT_MONITOR_AGY_NATIVE_PLUGIN": "1"}
    manager = AgentManager(data_dir, helper, state, home_dir=home, platform="darwin", env=env)
    directory = antigravity_plugin_dir(home, env)
    hooks, plugin = directory / "hooks.json", directory / "plugin.json"
    if registered:
        assert manager.enable("antigravity")["status"] == "connected_idle"
    else:
        directory.mkdir(parents=True)
        hooks.write_text('{"enabled": true, "Stop": []}')
        plugin.write_text('{"name": "user-plugin"}')
    before = [path.read_bytes() for path in (hooks, plugin)]

    win_command = hook_command([r"C:\Program Files\agent-monitor-hook.exe"], state, "antigravity", "win32")
    assert "-EncodedCommand" in win_command
    group = {"enabled": True, "Stop": [{"type": "command", "command": win_command}]}
    global_hooks = directory.parent.parent / "hooks.json"
    global_hooks.write_text(json.dumps({"agent_monitor": group, "agent_monitor_desktop": group}))
    assert manager.disable("antigravity")["status"] == "not_enabled"
    assert json.loads(global_hooks.read_text()) == {"agent_monitor": group}
    if registered:
        assert not hooks.exists() and not plugin.exists()
    else:
        assert [path.read_bytes() for path in (hooks, plugin)] == before


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_legacy_antigravity_cleanup_preserves_other_instance_in_mixed_groups(tmp_path, platform):
    from desktop_runtime._agent_antigravity_ops import clean_legacy_antigravity_global_hooks
    from desktop_runtime._agent_hooks import hook_command

    path = tmp_path / "hooks.json"
    state = tmp_path / "instance one's state.json"
    def handler(target):
        return {"type": "command", "command": hook_command(["agent-monitor-hook"], target, "antigravity", platform)}

    own, foreign = handler(state), handler(state.with_suffix(".json.old"))
    user = {"type": "command", "command": "user-handler"}
    path.write_text(json.dumps({"agent_monitor_desktop": {"enabled": True,
        "Stop": [own, foreign, {"matcher": "*", "hooks": [foreign, own, user]}]}}))
    assert clean_legacy_antigravity_global_hooks(path, state, tmp_path / "data")
    assert json.loads(path.read_bytes()) == {"agent_monitor_desktop": {"enabled": True,
        "Stop": [foreign, {"matcher": "*", "hooks": [foreign, user]}]}}
    assert not clean_legacy_antigravity_global_hooks(path, state, tmp_path / "data")


def test_native_plugin_version_upgrade_avoids_false_helper_error_and_reports_true_drift(
    native_plugin_install, monkeypatch,
):
    from desktop_runtime import _agent_antigravity_ops as ag_ops
    from desktop_runtime._agent_ownership import UPGRADE_DETAIL

    mgr, _, directory = native_plugin_install
    plugin_path = directory / "plugin.json"
    hooks_path = directory / "hooks.json"

    # 1. Simulate app upgrade (e.g., 1.3.7 -> 9.9.9) where hooks.json & helper are unchanged
    #    and only plugin.json holds the prior owned version string: read-only check stays clean & read-only.
    old_version = json.loads(plugin_path.read_text(encoding="utf-8"))["version"]
    monkeypatch.setattr(ag_ops, "VERSION", "9.9.9")
    checked = mgr.check("antigravity")
    assert checked["status"] == "connected_idle" and checked.get("install_mode") == "native_plugin"
    assert json.loads(plugin_path.read_text(encoding="utf-8"))["version"] == old_version

    # 2. Controlled enable/repair refreshes plugin.json cleanly to the new app version without false errors.
    assert mgr.enable("antigravity")["status"] == "connected_idle"
    assert json.loads(plugin_path.read_text(encoding="utf-8"))["version"] == "9.9.9"
    monkeypatch.setattr(ag_ops, "VERSION", "10.0.0")
    assert mgr.check("antigravity")["status"] == "connected_idle"
    assert mgr.repair("antigravity")["status"] == "connected_idle"
    assert json.loads(plugin_path.read_text(encoding="utf-8"))["version"] == "10.0.0"

    # 3. External edit to plugin.json (digest mismatch) still flags repair with UPGRADE_DETAIL (helper intact).
    plugin_path.write_text('{"name":"agent-monitor","version":"1.0.0","description":"tampered"}\n', encoding="utf-8")
    tampered = mgr.check("antigravity")
    assert tampered["status"] == "error" and tampered["detail"] == UPGRADE_DETAIL

    # 4. Restore plugin.json, then drift hooks.json (e.g. future schema change) -> UPGRADE_DETAIL, not helper error.
    assert mgr.repair("antigravity")["status"] == "connected_idle"
    hooks_doc = json.loads(hooks_path.read_text(encoding="utf-8"))
    hooks_doc["agent_monitor_desktop"].pop("PostInvocation", None)
    hooks_path.write_text(json.dumps(hooks_doc), encoding="utf-8")
    drifted = mgr.check("antigravity")
    assert drifted["status"] == "error" and drifted["detail"] == UPGRADE_DETAIL

    # 5. True missing/unavailable helper still reports the packaged helper error accurately.
    assert mgr.repair("antigravity")["status"] == "connected_idle"
    Path(mgr.helper[0]).unlink()
    missing_helper = mgr.check("antigravity")
    assert missing_helper["status"] == "error"
    assert missing_helper["detail"] == "The packaged helper command has changed or is unavailable."
