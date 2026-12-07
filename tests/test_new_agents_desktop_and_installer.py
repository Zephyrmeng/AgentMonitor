"""Isolated tests for all 7 agents in AgentManager, existing 3-agent fixes, TOML editor, and hook_installer."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import tomllib

import pytest

from collector.hook_installer import (
    BACKUP_PREFIX,
    build_hook_command,
    build_zcode_process_handler,
    install_agent_hooks,
    load_patch_plan,
    main as installer_main,
    resolve_default_target,
    rollback,
    uninstall_agent_hooks,
)
from desktop_runtime._agent_hooks import codex_key, codex_state, codex_trust_hash, expected_groups, known_apps, read_document
from desktop_runtime._agent_hooks_toml import (
    TomlHookError,
    format_kimi_hook_block,
    plan_kimi_install_toml,
    plan_kimi_uninstall_toml,
)
from desktop_runtime.agent_manager import AgentManager
from platform_adapters.atomic_fs import atomic_write


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, data)


def _json(path: Path, data: dict) -> None:
    _write(path, (json.dumps(data, indent=2) + "\n").encode("utf-8"))


def _read_json(path: Path) -> dict:
    return json.loads(path.read_bytes().decode("utf-8-sig"))


@pytest.fixture
def isolated_env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    helper = tmp_path / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    _write(helper, b"#!/bin/sh\nprintf '{}\\n'\n")
    if os.name != "nt":
        helper.chmod(0o700)
    state = tmp_path / "state" / "runtime-state.json"
    return home, helper, state


def test_patch_plans_match_official_specs_and_safety_redlines():
    wb = load_patch_plan("workbuddy")
    assert wb["source"] == "workbuddy" and len(wb["events"]) == 10
    assert set(wb["matcher_events"]) == {"PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest"}

    km = load_patch_plan("kimi_code")
    assert km["source"] == "kimi_code" and km["format"] == "toml_array_of_tables" and len(km["events"]) == 11
    assert set(km["allowed_keys"]) == {"event", "command", "timeout", "matcher"}

    zc = load_patch_plan("zcode")
    assert zc["source"] == "zcode" and zc["enable_hooks"] is True and len(zc["events"]) == 7
    assert zc["flat_group"]["hooks"][0]["type"] == "process"
    assert zc["flat_group"]["hooks"][0]["timeoutMs"] == 2000
    assert zc["flat_group"]["hooks"][0]["onError"] == "allow"

    qw = load_patch_plan("qwen_code")
    assert qw["source"] == "qwen_code" and len(qw["events"]) == 12
    assert "MessageDisplay" not in qw["events"]
    for grp_key in ("flat_group", "matcher_group"):
        h = qw[grp_key]["hooks"][0]
        assert h["timeout"] == 2 and "async" not in h

    qd = load_patch_plan("qoder")
    assert qd["source"] == "qoder" and len(qd["events"]) == 13
    assert set(qd["matcher_events"]) == {
        "PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest", "PermissionDenied", "Notification",
    }
    for grp_key in ("flat_group", "matcher_group"):
        h = qd[grp_key]["hooks"][0]
        assert h["timeout"] == 2 and "async" not in h


def test_antigravity_fixes_agy_detection_bom_matcher_and_dual_group_guard(tmp_path, isolated_env):
    home, helper, state = isolated_env
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    agy = fake_bin / "agy"
    _write(agy, b"#!/bin/sh\nexit 0\n")
    if os.name != "nt":
        agy.chmod(0o755)

    # 1) which("agy") detects Antigravity even before hooks.json exists.
    mgr = AgentManager(tmp_path / "d1", helper, state, home_dir=home, platform="test", env={"PATH": str(fake_bin)})
    assert mgr.check("antigravity")["installed"] is True
    assert mgr.check("antigravity")["status"] == "not_enabled"

    # 2) Windows UTF-8 BOM in hooks.json is tolerated without JSONDecodeError.
    hooks_path = home / ".gemini/config/hooks.json"
    bom_payload = b"\xef\xbb\xbf" + json.dumps({"other_tool": {"enabled": True}}).encode("utf-8")
    _write(hooks_path, bom_payload)
    raw, doc = read_document(hooks_path)
    assert raw == bom_payload and doc == {"other_tool": {"enabled": True}}
    assert mgr.enable("antigravity")["status"] == "connected_idle"
    assert _read_json(hooks_path)["other_tool"] == {"enabled": True}

    # 3) Active manual `agent_monitor` group containing AgentMonitor command triggers duplicate-emission conflict.
    mgr2 = AgentManager(tmp_path / "d2", helper, state, home_dir=home, platform="test", env={"PATH": ""})
    _json(hooks_path, {
        "agent_monitor": {
            "enabled": True,
            "Stop": [{"type": "command", "command": "/usr/bin/python3 -IB /repo/collector/hook_cli.py antigravity db map", "timeout": 2}],
        }
    })
    err = mgr2.enable("antigravity")
    assert err["status"] == "error" and "duplicate events" in err["detail"]

    # 4) expected_groups wraps both PreToolUse and PostToolUse with matcher + hooks.
    ag_grp = expected_groups("antigravity", "obs")["agent_monitor_desktop"]
    assert ag_grp["PostToolUse"][0]["matcher"] == "*" and "hooks" in ag_grp["PostToolUse"][0]


def test_codex_fixes_events_trust_hash_features_hooks_and_requirements(tmp_path, isolated_env):
    home, helper, state = isolated_env
    codex_dir = home / ".codex"
    hooks_path = codex_dir / "hooks.json"
    _json(hooks_path, {"hooks": {}})
    req_path = tmp_path / "requirements.toml"

    mgr = AgentManager(
        tmp_path / "data", helper, state, home_dir=home, platform="test",
        env={"PATH": "", "AGENT_MONITOR_CODEX_REQUIREMENTS": str(req_path)},
    )
    res = mgr.enable("codex")
    assert res["status"] == "awaiting_trust"
    installed = _read_json(hooks_path)["hooks"]
    assert "StopFailure" not in installed
    assert {"SessionEnd", "Interrupt"}.issubset(installed.keys())

    # Normalized trust hash: clamps SessionEnd/Interrupt timeout > 3 to 3, strips commandWindows, keeps matcher for supported events.
    h_clamp = codex_trust_hash("SessionEnd", {"hooks": [{"type": "command", "command": "x", "timeout": 10, "commandWindows": "w"}]})
    h_norm = codex_trust_hash("SessionEnd", {"hooks": [{"type": "command", "command": "x", "timeout": 3}]})
    assert h_clamp == h_norm
    h_match = codex_trust_hash("PreToolUse", {"matcher": "Bash", "hooks": [{"type": "command", "command": "x", "timeout": 2}]})
    h_nomatch = codex_trust_hash("PreToolUse", {"hooks": [{"type": "command", "command": "x", "timeout": 2}]})
    assert h_match != h_nomatch

    # features.hooks = true wins over deprecated codex_hooks = false; hooks.enabled is NOT misread.
    owned = _read_json(mgr.manifest)["agents"]["codex"]
    trust_lines = ["[features]", "hooks = true", "codex_hooks = false", "[hooks]", "enabled = false"]
    for ev, slot in owned["slots"].items():
        tk = codex_key(hooks_path, ev, slot["index"])
        th = codex_trust_hash(ev, slot["group"])
        trust_lines.append(f"[hooks.state.{json.dumps(tk)}]\ntrusted_hash = \"{th}\"")
    _write(codex_dir / "config.toml", ("\n".join(trust_lines) + "\n").encode("utf-8"))
    assert mgr.check("codex")["status"] == "connected_idle"

    # requirements.toml allow_managed_hooks_only = true blocks user hooks.
    _write(req_path, b"allow_managed_hooks_only = true\n")
    _, disabled = codex_state(hooks_path, platform="test", env={"AGENT_MONITOR_CODEX_REQUIREMENTS": str(req_path)})
    assert disabled is True
    assert mgr.check("codex")["status"] == "error"


def test_claude_fixes_15_events_onfailure_macos_app_and_managed_policy(tmp_path, isolated_env):
    home, helper, state = isolated_env
    roots = (home / "Applications",)
    # macOS detects Claude.app (NOT legacy Claude Code.app).
    (home / "Applications/Claude Code.app").mkdir(parents=True)
    assert known_apps("claude", home, {}, "darwin", app_roots=roots) is False
    (home / "Applications/Claude.app").mkdir(parents=True)
    assert known_apps("claude", home, {}, "darwin", app_roots=roots) is True
    assert known_apps("workbuddy", home, {}, "darwin", app_roots=roots) is False
    (home / "Applications/WorkBuddy.app").mkdir(parents=True)
    assert known_apps("workbuddy", home, {}, "darwin", app_roots=roots) is True
    (home / "Applications/Kimi Code.app").mkdir(parents=True)
    (home / "Applications/ZCode.app").mkdir(parents=True)
    assert known_apps("kimi_code", home, {}, "darwin", app_roots=roots) is True
    assert known_apps("zcode", home, {}, "darwin", app_roots=roots) is True

    managed = tmp_path / "managed-settings.json"
    custom_claude = home / "custom-claude"
    _json(custom_claude / "settings.json", {"model": "sonnet"})
    mgr = AgentManager(
        tmp_path / "data", helper, state, home_dir=home, platform="test",
        env={"CLAUDE_CONFIG_DIR": str(custom_claude), "PATH": "", "AGENT_MONITOR_CLAUDE_MANAGED_SETTINGS": str(managed)},
    )
    res = mgr.enable("claude_code")
    assert res["id"] == "claude" and res["status"] == "connected_idle"
    hooks = _read_json(custom_claude / "settings.json")["hooks"]
    assert len(hooks) == 15
    assert hooks["PostToolUseFailure"][0]["matcher"] == "*"
    assert hooks["SessionEnd"][0]["hooks"][0]["onFailure"] == "continue"

    _json(managed, {"allowManagedHooksOnly": True})
    assert mgr.check("claude")["status"] == "error"


def test_workbuddy_zcode_qwen_code_lifecycle_and_policies(tmp_path, isolated_env):
    home, helper, state = isolated_env
    signals = {}
    wb_dir = home / "wb-custom"
    _json(wb_dir / "settings.json", {"enabledPlugins": ["demo"], "sandbox": {"mode": "on"}})
    _json(home / ".zcode/cli/config.json", {"mcp": {"servers": {}}, "hooks": {"enabled": False, "events": {}}})
    _json(home / ".qwen/settings.json", {"theme": "dark"})

    mgr = AgentManager(
        tmp_path / "data", helper, state, home_dir=home, platform="test",
        env={"WORKBUDDY_CONFIG_DIR": str(wb_dir), "PATH": ""},
        last_signal=lambda ag: signals.get(ag, (None, False)),
    )
    all_agents = mgr.detect_all()
    assert [a["id"] for a in all_agents] == [
        "claude", "codex", "antigravity", "workbuddy", "kimi_code", "zcode", "qwen_code", "qoder",
    ]

    # WorkBuddy: enable, idempotent re-enable, policy block, disable lossless.
    assert mgr.enable("workbuddy")["status"] == "connected_idle"
    wb_doc = _read_json(wb_dir / "settings.json")
    assert wb_doc["enabledPlugins"] == ["demo"] and len(wb_doc["hooks"]) == 10
    assert mgr.enable("workbuddy")["status"] == "connected_idle"
    wb_doc["disableAllHooks"] = True
    _json(wb_dir / "settings.json", wb_doc)
    assert mgr.check("workbuddy")["status"] == "error"
    wb_doc.pop("disableAllHooks")
    _json(wb_dir / "settings.json", wb_doc)
    assert mgr.disable("workbuddy")["status"] == "not_enabled"
    assert _read_json(wb_dir / "settings.json") == {"enabledPlugins": ["demo"], "sandbox": {"mode": "on"}, "hooks": {}}

    # ZCode: enables hooks.enabled=true, writes 7 process hooks, detects disabled policy, restores enabled=false on disable.
    assert mgr.enable("zcode")["status"] == "connected_idle"
    zc_doc = _read_json(home / ".zcode/cli/config.json")
    assert zc_doc["mcp"] == {"servers": {}}
    assert zc_doc["hooks"]["enabled"] is True
    assert set(zc_doc["hooks"]["events"].keys()) == {
        "SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest",
        "PostToolUse", "PostToolUseFailure", "Stop",
    }
    proc_h = zc_doc["hooks"]["events"]["PreToolUse"][0]["hooks"][0]
    assert proc_h["type"] == "process" and proc_h["timeoutMs"] == 2000 and proc_h["onError"] == "allow"
    assert zc_doc["hooks"]["events"]["PreToolUse"][0]["matcher"] == "*"
    zc_doc["hooks"]["enabled"] = False
    _json(home / ".zcode/cli/config.json", zc_doc)
    assert mgr.check("zcode")["status"] == "error"
    assert mgr.repair("zcode")["status"] == "connected_idle"
    assert mgr.disable("zcode")["status"] == "not_enabled"
    assert _read_json(home / ".zcode/cli/config.json") == {
        "mcp": {"servers": {}}, "hooks": {"enabled": False, "events": {}},
    }

    # Qwen Code: 12 events, strictly NO async: true, disableAllHooks guard, signal active.
    assert mgr.enable("qcode")["status"] == "connected_idle"
    qw_doc = _read_json(home / ".qwen/settings.json")
    assert qw_doc["theme"] == "dark" and len(qw_doc["hooks"]) == 12
    for groups in qw_doc["hooks"].values():
        for grp in groups:
            for h in grp["hooks"]:
                assert "async" not in h and h["timeout"] == 2
    signals["qwen_code"] = (datetime.now(timezone.utc).isoformat(), True)
    assert mgr.check("qwen")["status"] == "connected_active"
    assert mgr.disable("qwen_code")["status"] == "not_enabled"


def test_kimi_code_lossless_toml_lifecycle_repair_conflict_and_strict_schema(tmp_path, isolated_env):
    home, helper, state = isolated_env
    kimi_home = home / "kimi-custom"
    toml_path = kimi_home / "config.toml"
    original_toml = (
        "# User Kimi Code config\n"
        "[providers.moonshot]\n"
        'api_base = "https://api.kimi.com"\n'
        'note = """\n'
        "[[hooks]]\n"
        'not_a_real_hook = true\n'
        '"""\n\n'
        "[[hooks]]\n"
        'event = "PreToolUse"\n'
        'matcher = "Bash"\n'
        'command = "user-guard.sh"\n'
        "timeout = 10\n"
    )
    _write(toml_path, original_toml.encode("utf-8"))

    # Strict schema rejects matcher="*".
    with pytest.raises(TomlHookError, match="matcher"):
        format_kimi_hook_block({"event": "PreToolUse", "command": "obs", "timeout": 2, "matcher": "*"})

    mgr = AgentManager(
        tmp_path / "data", helper, state, home_dir=home, platform="test",
        env={"KIMI_CODE_HOME": str(kimi_home), "PATH": ""},
    )
    assert mgr.check("kimi")["status"] == "not_enabled"
    assert mgr.enable("kimi_code")["status"] == "connected_idle"
    after_enable = toml_path.read_text(encoding="utf-8")
    assert "# User Kimi Code config" in after_enable
    parsed = tomllib.loads(after_enable)
    assert parsed["providers"]["moonshot"]["api_base"] == "https://api.kimi.com"
    assert parsed["hooks"][0] == {"event": "PreToolUse", "matcher": "Bash", "command": "user-guard.sh", "timeout": 10}
    managed_hooks = parsed["hooks"][1:]
    assert len(managed_hooks) == 11
    for entry in managed_hooks:
        assert set(entry.keys()) == {"event", "command", "timeout"}
        assert "matcher" not in entry and entry["timeout"] == 2

    # Idempotent re-enable makes zero edits and creates no extra backups.
    backups = list(kimi_home.glob("config.toml.*.bak"))
    assert len(backups) == 1
    assert mgr.enable("kimi_code")["status"] == "connected_idle"
    assert toml_path.read_text(encoding="utf-8") == after_enable
    assert list(kimi_home.glob("config.toml.*.bak")) == backups

    # Removing one managed [[hooks]] entry marks can_repair=True and repair restores it.
    trimmed = after_enable.replace(
        format_kimi_hook_block(managed_hooks[0]), "", 1,
    )
    _write(toml_path, trimmed.encode("utf-8"))
    checked = mgr.check("kimi_code")
    assert checked["status"] == "error" and checked["can_repair"] is True
    assert mgr.repair("kimi_code")["status"] == "connected_idle"
    assert len(tomllib.loads(toml_path.read_text(encoding="utf-8"))["hooks"]) == 12

    # Editing a managed entry triggers HookConflict without overwriting user edit.
    before_edit = toml_path.read_text(encoding="utf-8")
    encoded_cmd = json.dumps(managed_hooks[1]["command"], ensure_ascii=False)
    edited = before_edit.replace(encoded_cmd, '"user-edited-cmd"', 1)
    assert edited != before_edit
    _write(toml_path, edited.encode("utf-8"))
    assert mgr.check("kimi_code")["status"] == "error"
    assert mgr.disable("kimi_code")["status"] == "error"
    assert toml_path.read_text(encoding="utf-8") == edited

    # Restore valid state and disable cleanly -> preserves comments, multiline strings, and user [[hooks]].
    _write(toml_path, after_enable.encode("utf-8"))
    assert mgr.disable("kimi_code")["status"] == "not_enabled"
    final_text = toml_path.read_text(encoding="utf-8")
    assert final_text == original_toml
    assert tomllib.loads(final_text) == tomllib.loads(original_toml)


@pytest.mark.parametrize("agent", ["workbuddy", "kimi_code", "zcode", "qwen_code", "qoder"])
def test_hook_installer_supports_all_four_new_agents_dry_run_apply_uninstall_rollback(tmp_path, agent):
    ext = ".toml" if agent == "kimi_code" else ".json"
    target = tmp_path / f"{agent}{ext}"
    if agent == "kimi_code":
        initial = b'# keep comment\n[models]\ndefault = "kimi-k2"\n'
    elif agent == "zcode":
        initial = b'{"ui": {"theme": "dark"}}\n'
    else:
        initial = b'{"custom": true}\n'
    target.write_bytes(initial)

    cmd = (build_zcode_process_handler(tmp_path / "repo", tmp_path / "db.sqlite", tmp_path / "map.json")
           if agent == "zcode" else build_hook_command(agent, tmp_path / "repo", tmp_path / "db.sqlite", tmp_path / "map.json"))

    dry = install_agent_hooks(agent, target, cmd, apply=False)
    assert dry.changed is True and dry.applied is False and target.read_bytes() == initial

    applied = install_agent_hooks(agent, target, cmd, apply=True)
    assert applied.applied is True and applied.backup_path is not None
    assert stat.S_IMODE(applied.backup_path.stat().st_mode) == 0o600
    assert applied.backup_path.read_bytes() == initial

    noop = install_agent_hooks(agent, target, cmd, apply=True)
    assert noop.changed is False and noop.applied is False

    un = uninstall_agent_hooks(agent, target, apply=True)
    assert un.applied is True and un.changed is True

    rb = rollback(target, applied.backup_path, apply=True)
    assert rb.applied is True and target.read_bytes() == initial

    # CLI default target env resolution works cleanly for all agents without touching real home.
    env = {
        "WORKBUDDY_CONFIG_DIR": str(tmp_path / "env-wb"),
        "KIMI_CODE_HOME": str(tmp_path / "env-kimi"),
        "ZCODE_CONFIG_DIR": str(tmp_path / "env-zcode"),
        "QWEN_HOME": str(tmp_path / "env-qwen"),
        "QODER_CONFIG_DIR": str(tmp_path / "env-qoder"),
    }
    assert resolve_default_target(agent, home=tmp_path, env=env).parent.name.startswith("env-")
    rc = installer_main(["install", "--agent", agent, "--target", str(target), "--repo-root", str(tmp_path)])
    assert rc == 0 and target.read_bytes() == initial


def test_codex_hook_installer_upgrade_default_uninstall_and_trailing_slot_preservation(tmp_path):
    target = tmp_path / "hooks.json"
    _json(target, {"hooks": {}})
    plan_without_source = {k: v for k, v in load_patch_plan("codex").items() if k not in ("source", "marker")}
    cmd1 = build_hook_command("codex", tmp_path / "repo-v1", tmp_path / "db.sqlite", tmp_path / "map.json")
    cmd2 = build_hook_command("codex_cli", tmp_path / "repo-v2", tmp_path / "db.sqlite", tmp_path / "map.json")

    first = install_agent_hooks("codex", target, cmd1, apply=True, plan=plan_without_source)
    assert first.applied is True and len(first.events_touched) == 10
    assert install_agent_hooks("codex", target, cmd1, apply=True, plan=plan_without_source).changed is False

    # Upgrading in place must NOT duplicate SessionStart (remains 1 group) even when plan omits source/marker.
    upgraded = install_agent_hooks("codex", target, cmd2, apply=True, plan=plan_without_source)
    assert upgraded.applied is True and len(upgraded.events_touched) == 10
    doc = _read_json(target)
    assert len(doc["hooks"]["SessionStart"]) == 1
    assert doc["hooks"]["SessionStart"][0]["hooks"][0]["command"] == cmd2

    # Append a user group AFTER the managed slot on SessionStart, and prepend one BEFORE on Stop.
    user_after = {"hooks": [{"type": "command", "command": "user-after.sh"}]}
    user_before = {"hooks": [{"type": "command", "command": "user-before.sh"}]}
    doc["hooks"]["SessionStart"].append(user_after)
    doc["hooks"]["Stop"].insert(0, user_before)
    _json(target, doc)

    # Default uninstall (no --command) must remove all 10 managed slots, keep trailing user slot at index 1,
    # and cleanly drop managed slots at the tail without leaving trailing placeholders.
    removed = uninstall_agent_hooks("codex", target, apply=True, plan=plan_without_source)
    assert removed.applied is True and len(removed.events_touched) == 10
    after = _read_json(target)["hooks"]
    assert after["SessionStart"] == [{"hooks": []}, user_after]
    assert after["Stop"] == [user_before]
    assert "PreToolUse" not in after

    # Second default uninstall is an idempotent no-op.
    again = uninstall_agent_hooks("codex", target, apply=True, plan=plan_without_source)
    assert again.changed is False and again.events_touched == ()


def test_qoder_cn_detection_installer_upgrade_lifecycle_and_policies(tmp_path, isolated_env):
    from collector.outbox import Outbox
    from collector.redactor import Redactor
    from desktop_runtime import _core_status, diagnostics

    home, helper, state = isolated_env
    roots = (home / "Applications",)
    assert known_apps("qoder", home, {}, "darwin", app_roots=roots) is False
    (home / "Applications/Qoder.app").mkdir(parents=True)
    assert known_apps("qoder", home, {}, "darwin", app_roots=roots) is True

    # 1) Smart default target resolution: ~/.qoder-cn auto-detected when ~/.qoder is absent; env vars win.
    cn_home = tmp_path / "cn-home"
    (cn_home / ".qoder-cn").mkdir(parents=True)
    assert resolve_default_target("qoder", home=cn_home, env={"PATH": ""}) == cn_home / ".qoder-cn/settings.json"
    assert resolve_default_target("qoder-cn", home=home, env={"PATH": ""}) == home / ".qoder-cn/settings.json"
    assert resolve_default_target("qoder", home=cn_home, env={"QODERCN_CONFIG_DIR": str(tmp_path / "custom-cn")}) == tmp_path / "custom-cn/settings.json"
    assert resolve_default_target("qoder", home=cn_home, env={"QODER_CONFIG_DIR": str(tmp_path / "custom-intl")}) == tmp_path / "custom-intl/settings.json"

    # 2) Full hook_installer lifecycle: install -> reinstall(changed=False) -> upgrade (qoder_cli -> qoder) -> default uninstall -> rollback.
    target = cn_home / ".qoder-cn/settings.json"
    initial = b'{"theme": "emerald", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "user-keep.sh"}]}]}}\n'
    target.write_bytes(initial)
    cmd_v1 = build_hook_command("qoder_cli", tmp_path / "repo-v1", tmp_path / "db.sqlite", tmp_path / "map.json")
    cmd_v2 = build_hook_command("qoder", tmp_path / "repo-v2", tmp_path / "db.sqlite", tmp_path / "map.json")

    first = install_agent_hooks("qoder", target, cmd_v1, apply=True)
    assert first.applied is True and first.changed is True and len(first.events_touched) == 13
    reinstall = install_agent_hooks("qoder", target, cmd_v1, apply=True)
    assert reinstall.changed is False and reinstall.applied is False
    upgraded = install_agent_hooks("qoder", target, cmd_v2, apply=True)
    assert upgraded.applied is True and upgraded.changed is True and len(upgraded.events_touched) == 13
    up_doc = _read_json(target)
    assert up_doc["theme"] == "emerald" and len(up_doc["hooks"]["PreToolUse"]) == 2
    assert up_doc["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "user-keep.sh"
    assert up_doc["hooks"]["PreToolUse"][1]["hooks"][0]["command"] == cmd_v2
    assert len(up_doc["hooks"]["Notification"]) == 1 and up_doc["hooks"]["Notification"][0]["matcher"] == "*"
    for groups in up_doc["hooks"].values():
        for grp in groups:
            for h in grp["hooks"]:
                if h["command"] == cmd_v2:
                    assert h["timeout"] == 2 and "async" not in h

    uninstalled = uninstall_agent_hooks("qoder", target, apply=True)
    assert uninstalled.applied is True and uninstalled.changed is True and len(uninstalled.events_touched) == 13
    after_un = _read_json(target)
    assert list(after_un["hooks"].keys()) == ["PreToolUse"]
    assert after_un["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "user-keep.sh"
    assert uninstall_agent_hooks("qoder", target, apply=True).changed is False

    rb = rollback(target, first.backup_path, apply=True)
    assert rb.applied is True and target.read_bytes() == initial

    # 3) AgentManager detects which("qodercli") / ~/.qoder-cn, manages enable/idempotent/policy/disable.
    fake_bin = tmp_path / "qoderbin"
    fake_bin.mkdir()
    qcli = fake_bin / "qodercli"
    _write(qcli, b"#!/bin/sh\nexit 0\n")
    if os.name != "nt":
        qcli.chmod(0o755)
    bare_home = tmp_path / "bare-home"
    bare_home.mkdir()
    mgr_bin = AgentManager(tmp_path / "d-bin", helper, state, home_dir=bare_home, platform="test", env={"PATH": str(fake_bin)})
    assert mgr_bin.check("qoder")["installed"] is True and mgr_bin.check("qoder")["status"] == "not_enabled"

    signals = {}
    mgr_cn = AgentManager(
        tmp_path / "d-cn", helper, state, home_dir=cn_home, platform="test", env={"PATH": ""},
        last_signal=lambda ag: signals.get(ag, (None, False)),
    )
    assert mgr_cn.paths["qoder"] == (cn_home / ".qoder-cn/settings.json").resolve()
    assert mgr_cn.enable("qoder-cn")["status"] == "connected_idle"
    assert mgr_cn.enable("qoder_cli")["status"] == "connected_idle"
    cn_doc = _read_json(target)
    assert len(cn_doc["hooks"]) == 13 and cn_doc["theme"] == "emerald"
    cn_doc["allowManagedHooksOnly"] = True
    _json(target, cn_doc)
    assert mgr_cn.check("qoder")["status"] == "error"
    cn_doc.pop("allowManagedHooksOnly")
    _json(target, cn_doc)
    signals["qoder"] = (datetime.now(timezone.utc).isoformat(), True)
    assert mgr_cn.check("qoder")["status"] == "connected_active"
    assert mgr_cn.disable("qoder")["status"] == "not_enabled"

    # 4) _core_status & diagnostics recognize qoder as a first-class 8th agent.
    q_db = tmp_path / "qoder-outbox.sqlite"
    with Outbox(q_db) as q:
        q.observe_hook(Redactor().independent("qoder", "qd-status-1", None), "run.started")
    last_sigs, recent = _core_status.inspect_activity(q_db, None, True)
    assert "qoder" in last_sigs and any(e["source"] == "qoder" for e in recent)
    bundle = diagnostics.export_sanitized_bundle(tmp_path, "qoder-diag.json", {
        "monitoring": True, "mode": "lan", "agents_connected": ["qoder", "qwen_code"],
    })
    assert _read_json(bundle)["status"]["agents_connected"] == ["qoder", "qwen_code"]
