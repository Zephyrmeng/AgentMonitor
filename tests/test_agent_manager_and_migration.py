"""Agent hook lifecycle, ownership journals, and Codex trust verification in isolated directories."""
from datetime import datetime, timezone
import base64
import json
import os
import subprocess

import pytest

from desktop_runtime._agent_hooks import codex_key, codex_trust_hash
from desktop_runtime.agent_manager import AgentManager
from platform_adapters.atomic_fs import atomic_write


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, data)


def _json(path, data):
    _write(path, json.dumps(data).encode())


def _read(path):
    return json.loads(path.read_bytes())


@pytest.fixture
def agent_home(tmp_path):
    home = tmp_path / "测试 home"
    helper = tmp_path / "应用's Name" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    state = tmp_path / "状态 space" / "runtime-state.json"
    _write(helper, b"#!/bin/sh\nprintf '{}\\n'\n")
    if os.name != "nt":
        helper.chmod(0o700)
    return home, helper, state


@pytest.mark.parametrize(("agent", "target", "container", "key"), [
    ("claude", "Claude 配置/settings.json", "hooks", "SessionStart"),
    ("codex", "Codex 配置/hooks.json", "hooks", "SessionStart"),
    ("antigravity", ".gemini/config/hooks.json", None, "agent_monitor_desktop"),
])
def test_agent_lifecycle_conflict_repair_and_cleanup(tmp_path, agent_home, agent, target, container, key):
    home, helper, state = agent_home
    signals = {}
    manager = AgentManager(tmp_path / "data", helper, state, home_dir=home, platform="test",
                           env={"CLAUDE_CONFIG_DIR": "~/Claude 配置", "CODEX_HOME": "~/Codex 配置", "PATH": ""},
                           last_signal=lambda agent: signals.get(agent, (None, False)))
    assert manager.check(agent)["status"] == "not_installed"
    if container:
        unrelated = {"hooks": [{"type": "command", "command": "existing user hook"}]}
        before = {container: {key: [unrelated]}, "other_user_setting": True} if agent == "claude" else {
            container: {key: [unrelated]}
        }
    else:
        before = {"agent_monitor": {"enabled": True, "Stop": [{"command": "legacy user hook"}]}}
    path = home / target
    _json(path, before)
    assert manager.check(agent)["status"] == "not_enabled"
    result = manager.enable(agent)
    assert result["status"] == ("awaiting_trust" if agent == "codex" else "connected_idle")
    if agent == "codex":
        assert "Codex CLI /hooks" in result["guidance"]
        assert "Codex Desktop Settings → Hooks" in result["guidance"]
    owned = _read(manager.manifest)["agents"][agent]
    assert owned["path"] == str(path)
    assert len(owned["digest"]) == 64
    assert "2>/dev/null || printf" in owned["command"]
    if os.name != "nt":
        run = subprocess.run(["/bin/sh", "-c", owned["command"]], capture_output=True, input=b"{}",
                             timeout=3, check=True)
        assert run.stdout == b"{}\n"
        assert b"test" not in run.stderr
    original = path.read_bytes()
    backups = list(path.parent.glob(path.name + ".*.bak"))
    assert len(backups) == 1 and _read(backups[0]) == before
    if os.name == "posix":
        assert backups[0].stat().st_mode & 0o777 == 0o600
    assert manager.enable(agent)["status"] == result["status"]
    assert path.read_bytes() == original
    assert list(path.parent.glob(path.name + ".*.bak")) == backups

    if agent == "codex":
        config = path.with_name("config.toml")
        entries = []
        for event, slot in owned["slots"].items():
            trust_key = codex_key(path, event, slot["index"])
            trust_hash = codex_trust_hash(event, slot["group"])
            entries.append(f"[hooks.state.{json.dumps(trust_key, ensure_ascii=False)}]\n"
                           f'trusted_hash = "{trust_hash}"\n')
        _write(config, "\n".join(entries).encode())
        trust_bytes = config.read_bytes()
        assert manager.check("codex_cli")["status"] == "connected_idle"
        assert manager.check("codex_desktop")["status"] == "connected_idle"

    signals[agent] = (datetime.now(timezone.utc).isoformat(), True)
    assert manager.check(agent)["status"] == "connected_active"
    doc = _read(path)
    if container:
        doc[container][key][-1]["hooks"][0]["command"] = "manually changed handler"
    else:
        doc[key]["enabled"] = False
    _json(path, doc)
    for operation in (manager.enable, manager.check, manager.repair, manager.disable):
        assert operation(agent)["status"] == "error"
    assert _read(path) == doc
    atomic_write(path, original)
    doc = _read(path)
    if container:
        doc[container][key].pop()
    else:
        del doc[key]
    _json(path, doc)
    assert manager.check(agent)["can_repair"]
    assert manager.repair(agent)["status"] in ("awaiting_trust", "connected_idle")
    assert manager.cleanup_all()[agent]["status"] == "not_enabled"
    assert _read(path) == before
    if agent == "codex":
        assert config.read_bytes() == trust_bytes


def test_windows_command_and_userprofile_resolution(tmp_path, agent_home):
    home, helper, state = agent_home
    directory = home / "自定义 settings"
    _json(directory / "settings.json", {})
    manager = AgentManager(tmp_path / "data", [helper, "--hook-helper"], state, platform="win32",
                           env={"USERPROFILE": str(home), "CLAUDE_CONFIG_DIR": "%USERPROFILE%/自定义 settings",
                                "SystemRoot": r"C:\Windows", "PATH": ""})
    status = manager.enable("claude")
    assert status["config_path"] == str(directory / "settings.json")
    assert status["status"] == "connected_idle"
    command = _read(manager.manifest)["agents"]["claude"]["command"]
    argv = command.split()
    assert argv[:8] == [
        r'"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"', "-NoProfile", "-NonInteractive",
        "-InputFormat", "Text", "-OutputFormat", "Text", "-EncodedCommand",
    ]
    script = base64.b64decode(argv[-1]).decode("utf-16-le")
    assert "$ProgressPreference='SilentlyContinue';" in script
    escaped = str(helper).replace("'", "''")
    assert f"& '{escaped}' '--hook-helper' '--source' 'claude_code' '--state' '{state}'" in script
    assert "[Console]::In.ReadBlock(" in script
    assert "2>$null; if ($LASTEXITCODE -ne 0)" in script
    assert "Write-Output '{}'" in script


def test_codex_partial_untrusted_slots_stay_awaiting_trust_even_with_recent_signal(tmp_path, agent_home):
    home, helper, state = agent_home
    path = home / ".codex/hooks.json"
    _json(path, {"hooks": {}})
    signal_at = [None]
    manager = AgentManager(tmp_path / "data", helper, state, home_dir=home, env={"PATH": ""},
                           platform="test", last_signal=lambda _: (signal_at[0], bool(signal_at[0])))
    assert manager.enable("codex")["status"] == "awaiting_trust"
    signal_at[0] = datetime.now(timezone.utc).isoformat()
    checked = manager.check("codex")
    assert checked["status"] == "awaiting_trust"
    assert checked["last_signal_at"] == signal_at[0]
    assert "not all managed hooks are trusted" in checked["detail"]


def test_codex_preserves_later_group_slot_and_refuses_unowned_duplicate(tmp_path, agent_home):
    home, helper, state = agent_home
    manager = AgentManager(tmp_path / "data", helper, state, home_dir=home, env={"PATH": ""},
                           platform="test")
    path = home / ".codex/hooks.json"
    _json(path, {"hooks": {}})
    assert manager.enable("codex")["status"] == "awaiting_trust"
    doc = _read(path)
    unowned = {"hooks": [{"type": "command", "command": "user handler"}]}
    doc["hooks"]["SessionStart"].append(unowned)
    _json(path, doc)
    other = AgentManager(tmp_path / "other", helper, state, home_dir=home, env={"PATH": ""}, platform="test")
    assert other.enable("codex")["status"] == "error"
    assert other.disable("codex")["status"] == "not_enabled"
    assert _read(path) == doc
    assert manager.disable("codex")["status"] == "not_enabled"
    assert _read(path)["hooks"]["SessionStart"] == [{"hooks": []}, unowned]
