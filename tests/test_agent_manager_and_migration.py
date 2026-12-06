"""Agent hooks and legacy migration use only isolated user directories."""
from contextlib import closing
from datetime import datetime, timezone
import base64
import hashlib
import json
import os
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import sys
from uuid import uuid4

import pytest

from collector.outbox import Outbox
from desktop_runtime._agent_hooks import codex_key, codex_trust_hash
from desktop_runtime._legacy_install import MigrationConflict, SERVICE
from desktop_runtime.agent_manager import AgentManager
from desktop_runtime.migration import MigrationManager
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.secrets import SecretStore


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


class _LegacyCommands:
    def __init__(self, plist, args):
        self.path, self.args = plist, args
        self.loaded = True
        self.cwd = str(self.path.parent.parent)
        self.foreign = False
        self.fail_detach = False
        self.calls = []

    def __call__(self, argv, **_):
        assert (argv[0] in ("/bin/launchctl", "/bin/ps")
                or argv[0].lower().endswith(r"\windowspowershell\v1.0\powershell.exe")), argv[0]
        self.calls.append(argv[1])
        operation = argv[1]
        if operation == "print":
            if not self.loaded:
                return subprocess.CompletedProcess(argv, 113, "", f'Could not find service "{SERVICE}"')
            owner = self.path.with_name("unrelated.plist") if self.foreign else self.path
            args = "\n".join("\t\t" + arg for arg in self.args)
            info = (f"{_legacy_domain()}/{SERVICE} = {{\n\tpath = {owner}\n\tprogram = {self.args[0]}\n"
                    f"\tworking directory = {self.cwd}\n\targuments = {{\n{args}\n\t}}\n}}\n")
            return subprocess.CompletedProcess(argv, 0, info, "")
        if operation == "bootout":
            if self.fail_detach:
                return subprocess.CompletedProcess(argv, 1, "", "busy")
            self.loaded = False
        if operation == "bootstrap":
            assert self.path.is_file()
            self.loaded = True
        return subprocess.CompletedProcess(argv, 0, "", "")


def _legacy_domain():
    return f"gui/{os.getuid()}" if hasattr(os, "getuid") else ""


def _legacy_fixture(tmp_path, platform):
    home = tmp_path / "home"
    local = home / "AppData/Local"
    legacy = (local if platform == "win32" else home / "Library/Application Support") / "AgentMonitor-P0"
    _json(legacy / "mapping.json", {"workspaces": {"demo": {"project_id": "test-app"}}})
    _write(legacy / "relay-endpoint", b"https://example.test/api/v1/events\n")
    _write(legacy / "relay-write.secret", b"test-collector-only\n")
    _write(legacy / "relay-viewer-remote.secret", b"test-viewer-only\n")
    with Outbox(legacy / "outbox.sqlite") as outbox:
        acked = outbox.emit("collector.heartbeat", {"status": "alive"})
        pending = outbox.emit("collector.heartbeat", {"status": "alive"})
        outbox.acknowledge_many([acked["event_id"]])
        outbox.peek_batch(64)
        outbox.defer(1_900_000_000, 4)
    if os.name == "posix":
        legacy.chmod(0o700)
    plist = home / "Library/LaunchAgents" / f"{SERVICE}.plist"
    install_id = str(uuid4())
    args = [str(Path(sys.executable)), "-m", "collector.sender", "--install-id", install_id,
            "--db", str(legacy / "outbox.sqlite"), "--endpoint", "http://127.0.0.1:8765/api/v1/events"]
    if platform == "darwin":
        _write(plist, plistlib.dumps({
            "Label": SERVICE, "ProgramArguments": args, "WorkingDirectory": str(plist.parent.parent),
            "EnvironmentVariables": {"AGENT_MONITOR_INSTALL_ID": install_id,
                                     "AGENT_MONITOR_WRITE_BEARER_FILE": str(legacy / "relay-write.secret")},
        }))
        _json(legacy / "install-backup/manifest.json", {
            "install_id": install_id, "program_arguments": args,
            "plist_sha256": hashlib.sha256(plist.read_bytes()).hexdigest(),
            "service_ownership": {"domain": _legacy_domain(), "working_directory": str(plist.parent.parent),
                                  "program": args[0], "plist_path": str(plist)},
        })
    commands = _LegacyCommands(plist, args)
    data = tmp_path / "desktop"
    _json(data / "mapping.json", {"workspaces": {}})
    secrets = SecretStore(data, use_keychain=False)
    manager = MigrationManager(data, env={"USERPROFILE": str(home), "HOME": str(home), "LOCALAPPDATA": str(local)},
                               platform=platform, secret_store=secrets, command_runner=commands)
    return manager, secrets, legacy, plist, commands, pending


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_migration_plan_apply_rollback_without_shared_queue(tmp_path, platform):
    manager, secrets, legacy, plist, commands, pending = _legacy_fixture(tmp_path, platform)
    loaded = plist.read_bytes() if plist.is_file() else None
    assert manager.detect()["detected"]
    if platform == "win32":
        plan = manager.plan()
        assert plan["requires_confirmation"] and not plan["can_apply"]
    plan = manager.plan(confirm_manual_stopped=platform == "win32")
    assert plan["can_apply"] and len(plan["steps"]) >= 4
    assert not manager.journal.exists()
    assert "bootout" not in commands.calls and manager.store.list_profiles() == []
    # Install a legacy hook pointing to legacy outbox alongside an unrelated user hook.
    claude_cfg = manager.home / ".claude/settings.json"
    unrelated = {"hooks": [{"type": "command", "command": "echo keep-me"}]}
    legacy_hook = {"hooks": [{"type": "command", "command": f"python -m collector.hook_cli claude_code {legacy / 'outbox.sqlite'}"}]}
    _json(claude_cfg, {"hooks": {"SessionStart": [unrelated, legacy_hook]}})
    result = manager.apply(confirm_manual_stopped=platform == "win32", plan_id=plan["plan_id"])
    assert result["applied"] and result["phase"] == "applied"
    assert _read(claude_cfg)["hooks"]["SessionStart"] == [unrelated]
    assert not plist.exists()
    if loaded:
        assert not commands.loaded
        assert commands.calls.count("bootout") == 1
    profile = manager.store.get(result["profile_id"])
    manager.assert_profile_safe(profile.profile_id)
    assert profile.mode == "remote" and profile.endpoint == "https://example.test/api/v1/events"
    assert secrets.load(profile.cred_ref) == "test-collector-only"
    assert secrets.load("viewer-" + profile.profile_id) == "test-viewer-only"
    assert "test-collector-only" not in manager.store.path.read_text(encoding="utf-8")
    assert _read(manager.mapping) == _read(legacy / "mapping.json")
    bundle = manager.data_dir / "migration-backups" / result["backup"]
    assert (bundle / "relay-write.secret").is_file()
    if os.name == "posix":
        assert (bundle / "relay-write.secret").stat().st_mode & 0o777 == 0o600
    queue_path = manager._queue(profile.profile_id)
    assert queue_path != legacy / "outbox.sqlite"
    # Rollback must refuse to strand unacknowledged events while the migrated queue is non-empty.
    with pytest.raises(MigrationConflict, match="unacknowledged events"):
        manager.rollback()
    assert manager.store.get(profile.profile_id) is not None
    assert secrets.load(profile.cred_ref) == "test-collector-only"
    with Outbox(queue_path) as queue:
        assert queue.retry_state() == (0, 0)
        assert queue.peek_batch(64)[0] == [pending]
        queue.acknowledge_many([pending["event_id"]])
    with Outbox(legacy / "outbox.sqlite") as queue:
        assert queue.peek_batch(64)[0] == [pending]
    assert manager.rollback()["rolled_back"]
    assert manager.rollback()["rolled_back"]
    assert _read(claude_cfg)["hooks"]["SessionStart"] == [unrelated, legacy_hook]
    assert _read(manager.mapping) == {"workspaces": {}}
    assert manager.store.list_profiles() == []
    assert secrets.load(profile.cred_ref) is None
    assert queue_path.is_file() and (bundle / "cutover-outbox.sqlite").is_file()
    if loaded:
        assert commands.loaded and plist.read_bytes() == loaded
        assert commands.calls.count("bootstrap") == 1


def test_migration_refuses_foreign_launch_job_and_recovers_partial_apply(tmp_path, monkeypatch):
    manager, secrets, legacy, plist, commands, pending = _legacy_fixture(tmp_path, "darwin")
    original = plist.read_bytes()
    commands.foreign = True
    assert not manager.plan()["can_apply"]
    with pytest.raises(MigrationConflict, match="different job"):
        manager.apply()
    assert "bootout" not in commands.calls
    commands.foreign = False
    cwd = commands.cwd
    commands.cwd = str(tmp_path)
    assert not manager.plan()["can_apply"]
    assert "bootout" not in commands.calls
    commands.cwd = cwd

    original_store = secrets.store
    def fail_viewer(name, value):
        if name.startswith("viewer-"):
            raise OSError("injected credential write failure")
        return original_store(name, value)
    monkeypatch.setattr(secrets, "store", fail_viewer)
    with pytest.raises(OSError, match="injected"):
        manager.apply()
    record = manager.detect()["migration"]
    assert record["phase"] == "rolled_back" and manager.store.list_profiles() == []
    assert secrets.load(f"collector-{record['profile_id']}") is None
    assert plist.read_bytes() == original and commands.loaded
    assert (legacy / "outbox.sqlite").is_file()


def test_migration_backup_contains_committed_wal_rows(tmp_path):
    manager, _, legacy, _, _, pending = _legacy_fixture(tmp_path, "win32")
    with Outbox(legacy / "outbox.sqlite") as outbox:
        outbox.db.execute("PRAGMA wal_autocheckpoint=0")
        another = outbox.emit("collector.heartbeat", {"status": "alive"})
        result = manager.apply(confirm_manual_stopped=True)
        with closing(sqlite3.connect(manager._queue(result["profile_id"]))) as db:
            assert [row[0] for row in db.execute("SELECT id FROM queue ORDER BY position")] == [
                pending["event_id"], another["event_id"],
            ]


def test_migration_stale_plan_and_rollback_conflict_leave_original_state(tmp_path):
    manager, _, legacy, plist, commands, _ = _legacy_fixture(tmp_path, "darwin")
    plan = manager.plan()
    assert plan["can_apply"]
    _write(legacy / "relay-endpoint", b"https://second.example.test/api/v1/events\n")
    with pytest.raises(MigrationConflict, match="fresh migration plan"):
        manager.apply(plan_id=plan["plan_id"])
    assert commands.loaded and plist.is_file()
    assert not manager.journal.exists()
    result = manager.apply(plan_id=manager.plan()["plan_id"])
    with Outbox(manager._queue(result["profile_id"])) as queue:
        pending_rows, _ = queue.peek_batch(64)
        queue.acknowledge_many([row["event_id"] for row in pending_rows])
    _json(manager.mapping, {"workspaces": {"edited": True}})
    with pytest.raises(MigrationConflict, match="edited after migration"):
        manager.rollback()
    assert manager.store.get(result["profile_id"]).mode == "remote"
    assert manager.detect()["migration"]["phase"] == "applied"
    assert not commands.loaded and not plist.exists()
