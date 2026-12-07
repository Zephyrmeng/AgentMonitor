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


def test_codex_v011_8_event_record_upgrades_and_disables_preserving_trust_and_slots(tmp_path, agent_home):
    """v0.11 8-event Codex ownership records must never deadlock check/repair/disable on 10-event runtime."""
    home, helper, state = agent_home
    manager = AgentManager(tmp_path / "data", helper, state, home_dir=home, env={"PATH": ""}, platform="test")
    path = home / ".codex/hooks.json"
    config = path.with_name("config.toml")

    # Seed v0.12 full install first to obtain exact command & group format, then downgrade to v0.11 8-event snapshot
    # surrounded by pre-existing user hooks before (indices 0..2) and after (index 4).
    user_before = [{"hooks": [{"type": "command", "command": f"user-pre-{i}"}]} for i in range(3)]
    user_after = {"hooks": [{"type": "command", "command": "user-post-tail"}]}
    legacy_events = (
        "SessionStart", "UserPromptSubmit", "PermissionRequest", "PreToolUse",
        "PostToolUse", "Stop", "SubagentStart", "SubagentStop",
    )
    command, desired_v12 = manager._command_and_desired("codex")
    hooks_doc = {
        ev: [*user_before, desired_v12[ev], user_after]
        for ev in legacy_events
    }
    # Pre-populate an old trust state at session_end:0:0 to verify repair pads placeholder & picks index 1.
    trust_lines = ['[hooks.state."placeholder"]\ntrusted_hash = "sha256:00"']
    legacy_slots = {}
    for ev in legacy_events:
        legacy_slots[ev] = {"index": 3, "group": desired_v12[ev]}
        tk = codex_key(path, ev, 3)
        th = codex_trust_hash(ev, desired_v12[ev])
        trust_lines.append(f"[hooks.state.{json.dumps(tk, ensure_ascii=False)}]\ntrusted_hash = \"{th}\"")
    stale_se_key = codex_key(path, "SessionEnd", 0)
    trust_lines.append(f"[hooks.state.{json.dumps(stale_se_key, ensure_ascii=False)}]\ntrusted_hash = \"sha256:old\"")

    _json(path, {"hooks": hooks_doc})
    _write(config, ("\n".join(trust_lines) + "\n").encode("utf-8"))
    legacy_manifest = {
        "agents": {
            "codex": {
                "path": str(path),
                "command": command,
                "digest": _read_sha256(command),
                "slots": legacy_slots,
                "registered_at": "2026-12-06T10:32:29+00:00",
            }
        }
    }
    _json(manager.manifest, legacy_manifest)

    # 1) Check reports actionable upgrade (can_repair=True, can_disable=True), NOT corrupt deadlock!
    checked = manager.check("codex")
    assert checked["status"] == "error"
    assert checked["detail"] == "Managed hooks need an update for this version."
    assert checked["can_repair"] is True and checked["can_disable"] is True

    # 2) Direct disable from 8-event snapshot cleanly leaves {"hooks": []} at non-trailing index 3.
    disabled = manager.disable("codex")
    assert disabled["status"] == "not_enabled"
    after_dis = _read(path)["hooks"]
    for ev in legacy_events:
        assert after_dis[ev] == [*user_before, {"hooks": []}, user_after]
    assert "codex" not in _read(manager.manifest)["agents"]

    # 3) Restore 8-event snapshot and run repair -> keeps index 3 on all 8 legacy events & adds SessionEnd/Interrupt.
    _json(path, {"hooks": hooks_doc})
    _json(manager.manifest, legacy_manifest)
    repaired = manager.repair("codex")
    assert repaired["status"] == "awaiting_trust"
    repaired_slots = _read(manager.manifest)["agents"]["codex"]["slots"]
    assert set(repaired_slots.keys()) == set(desired_v12.keys())
    for ev in legacy_events:
        assert repaired_slots[ev]["index"] == 3
    # SessionEnd skipped occupied trust index 0 via {"hooks": []} placeholder -> landed at index 1!
    assert repaired_slots["SessionEnd"]["index"] == 1
    assert _read(path)["hooks"]["SessionEnd"][0] == {"hooks": []}
    assert repaired_slots["Interrupt"]["index"] == 0

    # Once user approves the 2 newly added hooks in Codex, check immediately turns connected_idle.
    for ev in ("SessionEnd", "Interrupt"):
        slot = repaired_slots[ev]
        tk = codex_key(path, ev, slot["index"])
        th = codex_trust_hash(ev, slot["group"])
        trust_lines.append(f"[hooks.state.{json.dumps(tk, ensure_ascii=False)}]\ntrusted_hash = \"{th}\"")
    _write(config, ("\n".join(trust_lines) + "\n").encode("utf-8"))
    assert manager.check("codex")["status"] == "connected_idle"


def test_corrupt_ownership_record_and_manifest_recover_via_repair_and_disable(tmp_path, agent_home):
    """Truly corrupt records or corrupt managed-hooks.json without backups remain repairable and removable."""
    home, helper, state = agent_home
    manager = AgentManager(tmp_path / "data", helper, state, home_dir=home, env={"PATH": ""}, platform="test")
    codex_path = home / ".codex/hooks.json"
    ag_path = home / ".gemini/config/hooks.json"
    kimi_path = home / ".kimi-code/config.toml"
    _json(codex_path, {"hooks": {}})
    _json(ag_path, {})
    _write(kimi_path, b'# header comment\n[models]\ndefault = "k2"\n')

    assert manager.enable("codex")["status"] == "awaiting_trust"
    assert manager.enable("antigravity")["status"] == "connected_idle"
    assert manager.enable("kimi_code")["status"] == "connected_idle"

    # Append a trailing user hook on SessionStart and a foreign-instance AgentMonitor hook on Stop.
    cdoc = _read(codex_path)
    user_tail = {"hooks": [{"type": "command", "command": "user-tail-hook"}]}
    foreign_am = {"hooks": [{"type": "command", "command": f"{helper} --source codex --state /tmp/other/state.json"}]}
    cdoc["hooks"]["SessionStart"].append(user_tail)
    cdoc["hooks"]["Stop"].insert(0, foreign_am)
    # Fix recorded Stop index to 1 before corrupting digest so on-disk layout has foreign hook at 0, ours at 1.
    manifest_doc = _read(manager.manifest)
    manifest_doc["agents"]["codex"]["slots"]["Stop"]["index"] = 1
    _json(codex_path, cdoc)

    # Case A: Corrupt single-agent record (bad digest, no backups needed) while hooks.json already has all 10 events.
    manifest_doc["agents"]["codex"]["digest"] = "0" * 64
    _json(manager.manifest, manifest_doc)
    for bak in manager.data_dir.glob("managed-hooks.json.*.bak"):
        bak.unlink()

    st_corrupt = manager.check("codex")
    assert st_corrupt["status"] == "error"
    assert "corrupt" in st_corrupt["detail"]
    assert st_corrupt["can_repair"] is True and st_corrupt["can_disable"] is True

    # Repair adopts existing slots in-place and rewrites valid manifest even when hooks.json bytes need no change!
    rep = manager.repair("codex")
    assert rep["status"] == "awaiting_trust"
    rebuilt = _read(manager.manifest)["agents"]["codex"]
    assert rebuilt["slots"]["SessionStart"]["index"] == 0
    assert rebuilt["slots"]["Stop"]["index"] == 1
    assert _read(codex_path)["hooks"]["Stop"][0] == foreign_am

    # Corrupt slots structure and run disable -> preserves non-trailing {"hooks": []} before user_tail, keeps foreign_am!
    manifest_doc = _read(manager.manifest)
    manifest_doc["agents"]["codex"]["slots"] = "broken-not-a-dict"
    _json(manager.manifest, manifest_doc)
    dis = manager.disable("codex")
    assert dis["status"] == "not_enabled"
    after_hooks = _read(codex_path)["hooks"]
    assert after_hooks["SessionStart"] == [{"hooks": []}, user_tail]
    assert after_hooks["Stop"] == [foreign_am]
    assert "PreToolUse" not in after_hooks

    # Case B: Entire managed-hooks.json is truncated invalid JSON, with NO backup files at all.
    # Re-enable codex so antigravity + codex + kimi_code all have live hooks on disk while other 5 agents are uninstalled.
    assert manager.enable("codex")["status"] == "awaiting_trust"
    for bak in manager.data_dir.glob("managed-hooks.json.*.bak"):
        bak.unlink()
    _write(manager.manifest, b"{truncated-json")

    # 1A: detect_all() ONLY flags agents that actually have live instance hooks; uninstalled agents stay not_installed!
    detected = {item["id"]: item for item in manager.detect_all()}
    for live_id in ("antigravity", "codex", "kimi_code"):
        assert detected[live_id]["status"] == "error"
        assert detected[live_id]["can_repair"] is True and detected[live_id]["can_disable"] is True
    for uninst_id in ("claude", "workbuddy", "zcode", "qwen_code", "qoder"):
        assert detected[uninst_id]["status"] == "not_installed"
        assert detected[uninst_id]["can_repair"] is False and detected[uninst_id]["can_disable"] is False

    # 1B: Repairing the first agent ("antigravity") MUST NOT lock out remaining connected agents ("codex", "kimi_code")!
    assert manager.repair("antigravity")["status"] == "connected_idle"
    codex_after_first = manager.check("codex")
    assert codex_after_first["status"] == "error"
    assert codex_after_first["can_repair"] is True and codex_after_first["can_disable"] is True
    kimi_after_first = manager.check("kimi_code")
    assert kimi_after_first["status"] == "error"
    assert kimi_after_first["can_repair"] is True and kimi_after_first["can_disable"] is True

    assert manager.repair("codex")["status"] == "awaiting_trust"
    assert manager.repair("kimi_code")["status"] == "connected_idle"
    assert manager.disable("kimi_code")["status"] == "not_enabled"
    assert "# header comment" in kimi_path.read_text(encoding="utf-8")


def _read_sha256(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
