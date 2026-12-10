"""Comprehensive isolated unit tests for DeepSeek Harness (9th agent) 1A Cordis dual-file onboarding."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import stat

import pytest

from collector.hook_installer import (
    build_hook_command,
    install_agent_hooks,
    resolve_default_target,
    uninstall_agent_hooks,
)
from collector.outbox import Outbox
from collector.redactor import Redactor
from desktop_runtime import _core_status, diagnostics
from desktop_runtime._agent_hooks import known_apps
from desktop_runtime._agent_hooks_dsh import (
    DSH_BRIDGE_MISSING_DETAIL,
    DSH_EVENTS,
    DSH_HOOKS_FILENAME,
    DSH_HOOKS_UNOWNED_DETAIL,
    DSH_PATCH_DUPLICATED_DETAIL,
    DSH_PATCH_EDITED_DETAIL,
    DSH_PATCH_FILENAME,
    DSH_PATCH_LAYOUT_DETAIL,
    DSH_PATCH_UNOWNED_DETAIL,
    format_dsh_cordis_block,
    has_dsh_hook_bridge,
)
from desktop_runtime.agent_manager import AgentManager
from desktop_runtime.hook_entry import run_hook_helper
from platform_adapters.atomic_fs import atomic_write


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, data)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_bytes().decode("utf-8-sig"))


@pytest.fixture
def dsh_env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    helper = tmp_path / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    _write(helper, b"#!/bin/sh\nprintf '{}\\n'\n")
    if os.name != "nt":
        helper.chmod(0o700)
    state = tmp_path / "state" / "runtime-state.json"
    return home, helper, state


def _install_fake_bridge(dsh_home: Path, profile: str = "web", version: str = "0.2.2-rc.5") -> Path:
    pkg_dir = dsh_home / "profiles" / profile / "node_modules/@deepseek-ai/dsh-hooks-claude-code"
    payload = {"name": "@deepseek-ai/dsh-hooks-claude-code", "version": version}
    _write(pkg_dir / "package.json", (json.dumps(payload) + "\n").encode("utf-8"))
    return pkg_dir


def test_dsh_detection_bridge_preflight_and_zero_dangling_writes(tmp_path, dsh_env):
    home, helper, state = dsh_env
    roots = (home / "Applications",)
    assert known_apps("deepseek_harness", home, {}, "darwin", app_roots=roots) is False
    (home / "Applications/DeepSeek Harness.app").mkdir(parents=True)
    assert known_apps("deepseek_harness", home, {}, "darwin", app_roots=roots) is True

    # 1) Env resolution order: AGENT_MONITOR_DSH_DIR > DSH_HOME > ~/.dsh
    custom_dsh = tmp_path / "custom-dsh"
    assert resolve_default_target("dsh", home=home, env={"DSH_HOME": str(custom_dsh)}) == custom_dsh / DSH_PATCH_FILENAME
    assert resolve_default_target("deepseek", home=home, env={}) == home / ".dsh" / DSH_PATCH_FILENAME

    # 2) DSH CLI detected on PATH without bridge package -> enable succeeds in plugin-free passive_projcache mode!
    fake_bin = tmp_path / "dshbin"
    fake_bin.mkdir()
    dsh_bin = fake_bin / ("dsh.cmd" if os.name == "nt" else "dsh")
    _write(dsh_bin, b"@echo off\r\nexit /b 0\r\n" if os.name == "nt" else b"#!/bin/sh\nexit 0\n")
    if os.name != "nt":
        dsh_bin.chmod(0o755)

    clean_home = tmp_path / "clean-home"
    clean_home.mkdir()
    mgr = AgentManager(
        tmp_path / "data", helper, state, home_dir=clean_home, platform="test",
        env={"PATH": str(fake_bin), "DSH_HOME": str(custom_dsh)},
    )
    st = mgr.check("dsh")
    assert st["id"] == "deepseek_harness" and st["installed"] is True and st["status"] == "not_enabled"

    passive = mgr.enable("deepseek-harness")
    assert passive["status"] == "connected_idle"
    assert passive["dsh_mode"] == "passive_projcache"
    assert "--profile default" not in passive.get("optional_command", "")
    assert not (custom_dsh / DSH_PATCH_FILENAME).exists()
    assert not (custom_dsh / DSH_HOOKS_FILENAME).exists()
    assert mgr.disable("deepseek-harness")["status"] == "not_enabled"

    # 3) Global npm tree bridge detection next to resolved `dsh` binary / `.cmd` shim also passes preflight
    global_nm = tmp_path / "npm-global/lib/node_modules"
    global_bin = tmp_path / "npm-global/bin"
    global_bin.mkdir(parents=True)
    real_cli = global_nm / "@deepseek-ai/dsh/bin/dsh.js"
    _write(real_cli, b"#!/usr/bin/env node\n")
    _write(global_nm / "@deepseek-ai/dsh-hooks-claude-code/package.json", b'{"version": "0.2.2-rc.5"}\n')
    if os.name == "nt":
        _write(global_bin / "dsh.cmd", f'@echo off\r\nnode "{real_cli}" %*\r\n'.encode("utf-8"))
    else:
        real_cli.chmod(0o755)
        (global_bin / "dsh").symlink_to(real_cli)
    assert has_dsh_hook_bridge(custom_dsh, clean_home, {"PATH": str(global_bin)}) is True


def test_dsh_lossless_cordis_lifecycle_user_comments_empty_array_and_cleanup(tmp_path, dsh_env):
    home, helper, state = dsh_env
    dsh_home = home / ".dsh"
    _install_fake_bridge(dsh_home, "web")
    root_patch_path = dsh_home / DSH_PATCH_FILENAME
    patch_path = dsh_home / "profiles/web" / DSH_PATCH_FILENAME
    hooks_path = dsh_home / DSH_HOOKS_FILENAME

    # Case A: Brand-new $DSH_HOME with web bridge -> enable writes ONLY profile patch + hooks json, never root!
    signals = {}
    mgr = AgentManager(
        tmp_path / "data-a", helper, state, home_dir=home, platform="test", env={"PATH": ""},
        last_signal=lambda ag: signals.get(ag, (None, False)),
    )
    assert mgr.enable("dsh")["status"] == "connected_idle"
    assert patch_path.is_file() and hooks_path.is_file()
    assert not root_patch_path.exists()
    if os.name != "nt":
        assert stat.S_IMODE(hooks_path.stat().st_mode) == 0o600
    hooks_doc = _read_json(hooks_path)
    assert set(hooks_doc["hooks"].keys()) == set(DSH_EVENTS)
    for ev in ("PreToolUse", "PostToolUse"):
        assert hooks_doc["hooks"][ev][0]["matcher"] == "*"
        assert "--source deepseek_harness" in hooks_doc["hooks"][ev][0]["hooks"][0]["command"]
    for ev in ("SessionStart", "UserPromptSubmit", "Stop", "SubagentStart", "SubagentStop"):
        assert "matcher" not in hooks_doc["hooks"][ev][0]
        assert hooks_doc["hooks"][ev][0]["hooks"][0]["timeout"] == 2

    signals["deepseek_harness"] = (datetime.now(timezone.utc).isoformat(), True)
    assert mgr.check("deepseek_harness")["status"] == "connected_active"
    assert mgr.disable("dsh")["status"] == "not_enabled"
    assert not patch_path.exists() and not hooks_path.exists()

    # Case B: Existing cordis.patch.yml with `---`, user comments, and user plugins -> preserved byte-for-byte!
    original_yaml = (
        "---\n"
        "# User custom Cordis patch configuration\n"
        "- insert:\n"
        "    - id: user-mcp-router\n"
        "      name: '@user/dsh-mcp-router'\n"
        "      config:\n"
        "        endpoint: 'http://127.0.0.1:4100'\n\n"
        "# Keep trailing plugin comment\n"
        "- enable:\n"
        "    id: builtin-telemetry\n"
    )
    _write(patch_path, original_yaml.encode("utf-8"))
    mgr_b = AgentManager(tmp_path / "data-b", helper, state, home_dir=home, platform="test", env={"PATH": ""})
    assert mgr_b.enable("deepseek_harness")["status"] == "connected_idle"
    after_enable = patch_path.read_text(encoding="utf-8")
    assert original_yaml.rstrip("\n") in after_enable
    assert format_dsh_cordis_block(hooks_path) in after_enable

    # Idempotent re-enable creates zero additional backups and makes zero edits
    backups = sorted(patch_path.parent.glob("cordis.patch.yml.*.bak"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == original_yaml
    assert mgr_b.enable("dsh")["status"] == "connected_idle"
    assert sorted(patch_path.parent.glob("cordis.patch.yml.*.bak")) == backups

    # Disable restores user's original cordis.patch.yml without deleting the file
    assert mgr_b.disable("deepseek_harness")["status"] == "not_enabled"
    assert patch_path.read_text(encoding="utf-8") == original_yaml
    assert not hooks_path.exists()

    # Case C: Empty `[]` cordis.patch.yml round-trips back to `[]\n`
    _write(patch_path, b"# Empty patch list\n[]\n")
    mgr_c = AgentManager(tmp_path / "data-c", helper, state, home_dir=home, platform="test", env={"PATH": ""})
    assert mgr_c.enable("dsh")["status"] == "connected_idle"
    assert "[]" not in patch_path.read_text(encoding="utf-8")
    assert mgr_c.disable("dsh")["status"] == "not_enabled"
    assert patch_path.read_text(encoding="utf-8") == "# Empty patch list\n[]\n"


def test_dsh_repair_tamper_conflicts_and_corrupt_manifest_salvage(tmp_path, dsh_env):
    home, helper, state = dsh_env
    dsh_home = home / "path with 'quote'"
    _install_fake_bridge(dsh_home, "tui")
    patch_path = dsh_home / "profiles/tui" / DSH_PATCH_FILENAME
    hooks_path = dsh_home / DSH_HOOKS_FILENAME

    mgr = AgentManager(
        tmp_path / "data", helper, state, home_dir=home, platform="test",
        env={"DSH_HOME": str(dsh_home), "PATH": ""},
    )
    assert mgr.enable("deepseek_harness")["status"] == "connected_idle"
    good_patch = patch_path.read_bytes()
    good_hooks = hooks_path.read_bytes()

    # 1) Deleting agent-monitor-hooks.json or managed block marks can_repair=True; repair rebuilds cleanly
    hooks_path.unlink()
    missing_st = mgr.check("dsh")
    assert missing_st["status"] == "error" and missing_st["can_repair"] is True
    assert mgr.repair("dsh")["status"] == "connected_idle" and hooks_path.is_file()

    _write(patch_path, b"# user wiped managed block\n")
    missing_patch_st = mgr.check("dsh")
    assert missing_patch_st["status"] == "error" and missing_patch_st["can_repair"] is True
    assert mgr.repair("dsh")["status"] == "connected_idle"
    assert format_dsh_cordis_block(hooks_path) in patch_path.read_text(encoding="utf-8")

    # 2) External tampering of managed block in cordis.patch.yml raises HookConflict without overwriting
    tampered = patch_path.read_text(encoding="utf-8").replace(
        "@deepseek-ai/dsh-hooks-claude-code", "@other/hijacked-plugin",
    )
    _write(patch_path, tampered.encode("utf-8"))
    err_tamper = mgr.check("dsh")
    assert err_tamper["status"] == "error" and err_tamper["detail"] == DSH_PATCH_EDITED_DETAIL
    assert mgr.disable("dsh")["status"] == "error"
    assert patch_path.read_text(encoding="utf-8") == tampered

    # Duplicate managed block detection
    _write(patch_path, good_patch + b"\n" + format_dsh_cordis_block(hooks_path).encode("utf-8"))
    assert mgr.check("dsh")["detail"] == DSH_PATCH_DUPLICATED_DETAIL

    # Unsupported top-level mapping YAML layout is safely rejected
    _write(patch_path, b"plugins:\n  invalid_root_map: true\n")
    assert mgr.check("dsh")["detail"] == DSH_PATCH_LAYOUT_DETAIL

    # 3) Corrupt / truncated managed-hooks.json (with backups removed) discovers live DSH hooks and self-heals!
    _write(patch_path, good_patch)
    _write(hooks_path, good_hooks)
    for bak in mgr.data_dir.glob("managed-hooks.json.*.bak"):
        bak.unlink()
    _write(mgr.manifest, b"{corrupt-truncated-json")

    corrupt_st = mgr.check("dsh")
    assert corrupt_st["status"] == "error"
    assert corrupt_st["can_repair"] is True and corrupt_st["can_disable"] is True
    assert mgr.repair("dsh")["status"] == "connected_idle"

    # Unowned conflict checks on a fresh manager without ownership record
    mgr_other = AgentManager(
        tmp_path / "other-data", helper, state, home_dir=home, platform="test",
        env={"DSH_HOME": str(dsh_home), "PATH": ""},
    )
    assert mgr_other.check("dsh")["detail"] == DSH_PATCH_UNOWNED_DETAIL
    _write(patch_path, b"")
    assert mgr_other.check("dsh")["detail"] == DSH_HOOKS_UNOWNED_DETAIL


def test_dsh_hook_helper_neutral_output_installer_cli_and_diagnostics(tmp_path, monkeypatch):
    # 1) Packaged hook_entry accepts deepseek_harness / dsh and emits strictly neutral `{}\n` + exit 0
    missing_state = tmp_path / "missing-runtime-state.json"
    for alias in ("deepseek_harness", "dsh", "deepseek", "deepseek-harness"):
        buf = io.StringIO()
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"{}")))
        monkeypatch.setattr("sys.stdout", buf)
        rc = run_hook_helper(["--source", alias, "--state", str(missing_state)])
        assert rc == 0 and buf.getvalue() == "{}\n"

    # 2) collector.hook_installer preflight blocks missing bridge, then succeeds after bridge exists
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(Path, "home", lambda: empty_home)
    target = tmp_path / "dsh-inst" / DSH_PATCH_FILENAME
    initial_patch = b"# keep user header\n"
    _write(target, initial_patch)
    cmd = build_hook_command("deepseek_harness", tmp_path / "repo", tmp_path / "db.sqlite", tmp_path / "map.json")

    with pytest.raises(ValueError, match="dsh-hooks-claude-code"):
        install_agent_hooks("dsh", target, cmd, apply=True)
    assert not target.with_name(DSH_HOOKS_FILENAME).exists() and target.read_bytes() == initial_patch

    _install_fake_bridge(target.parent, "default")
    dry = install_agent_hooks("dsh", target, cmd, apply=False)
    assert dry.changed is True and dry.applied is False and not target.with_name(DSH_HOOKS_FILENAME).exists()

    applied = install_agent_hooks("dsh", target, cmd, apply=True)
    assert applied.applied is True and len(applied.events_touched) == 7
    assert target.with_name(DSH_HOOKS_FILENAME).is_file()
    assert install_agent_hooks("dsh", target, cmd, apply=True).changed is False

    un = uninstall_agent_hooks("deepseek_harness", target, apply=True)
    assert un.applied is True and target.read_bytes() == initial_patch
    assert not target.with_name(DSH_HOOKS_FILENAME).exists()

    # 3) _core_status and diagnostics recognize deepseek_harness
    q_db = tmp_path / "dsh-outbox.sqlite"
    with Outbox(q_db):
        pass
    now = datetime.now(timezone.utc).isoformat()
    with closing(sqlite3.connect(q_db)) as db:
        db.execute(
            "INSERT INTO queue (id, evictable, body, validated_v1) VALUES (?, 0, ?, 1)",
            ("ev-dsh-1", json.dumps({
                "event_id": "ev-dsh-1", "event_type": "run.started", "observed_at": now,
                "payload": {"source": "deepseek_harness"},
            })),
        )
        db.commit()
    last_sigs, recent = _core_status.inspect_activity(q_db, None, True)
    assert "deepseek_harness" in last_sigs and any(e["source"] == "deepseek_harness" for e in recent)

    bundle = diagnostics.export_sanitized_bundle(tmp_path, "dsh-diag.json", {
        "monitoring": True, "mode": "lan", "agents_connected": ["deepseek_harness", "qoder"],
    })
    assert _read_json(bundle)["status"]["agents_connected"] == ["deepseek_harness", "qoder"]


def test_windows_v101_plugin_free_passive_migration_all_residual_variants(tmp_path):
    import base64
    import hashlib
    from desktop_runtime._agent_hooks import expected_groups, hook_command

    home = tmp_path / "win-home"
    helper = tmp_path / "app/agent-monitor-hook.exe"
    _write(helper, b"MZ")
    state = tmp_path / "state/runtime-state.json"

    # Build genuine v1.0.1 Windows -EncodedCommand hook command for deepseek_harness
    tmpl_cmd = hook_command([str(helper)], state, "claude", "win32", {"SystemRoot": r"C:\Windows"})
    prefix, raw_b64 = tmpl_cmd.rsplit("-EncodedCommand ", 1)
    v101_ps = base64.b64decode(raw_b64).decode("utf-16-le").replace("'claude'", "'deepseek_harness'")
    v101_cmd = prefix + "-EncodedCommand " + base64.b64encode(v101_ps.encode("utf-16-le")).decode("ascii")
    v101_desired = expected_groups("deepseek_harness", v101_cmd)
    v101_hooks_bytes = (json.dumps({"hooks": {ev: [grp] for ev, grp in v101_desired.items()}}) + "\n").encode("utf-8")

    def _make_v101_rec(root_patch: Path, hooks_path: Path, *, existed_before: bool = False) -> dict:
        return {
            "path": str(root_patch),
            "hooks_path": str(hooks_path),
            "command": v101_cmd,
            "digest": hashlib.sha256(v101_cmd.encode()).hexdigest(),
            "patch_existed_before": existed_before,
            "slots": {ev: {"index": 0, "group": grp} for ev, grp in v101_desired.items()},
            "registered_at": "2026-12-01T00:00:00+00:00",
        }

    # Variant A: legacy_v101 record + root cordis.patch.yml present (with user rules) + NO bridge plugin -> check & repair
    dsh_a = tmp_path / "dsh-a"
    (dsh_a / "profiles/desktop").mkdir(parents=True)
    root_a, hooks_a = dsh_a / DSH_PATCH_FILENAME, dsh_a / DSH_HOOKS_FILENAME
    user_yaml = "# keep user rule\n- enable:\n    id: custom-log\n"
    _write(root_a, (user_yaml + "\n" + format_dsh_cordis_block(hooks_a)).encode("utf-8"))
    _write(hooks_a, v101_hooks_bytes)
    mgr_a = AgentManager(
        tmp_path / "data-a", (str(helper),), state, home_dir=home, platform="win32",
        env={"USERPROFILE": str(home), "DSH_HOME": str(dsh_a), "PATH": ""},
    )
    _write(mgr_a.manifest, json.dumps({"agents": {"deepseek_harness": _make_v101_rec(root_a, hooks_a, existed_before=True)}}).encode("utf-8"))
    chk_a = mgr_a.check("dsh")
    assert chk_a["status"] == "error" and chk_a["can_repair"] is True
    rep_a = mgr_a.repair("dsh")
    assert rep_a["status"] == "connected_idle" and rep_a["dsh_mode"] == "passive_projcache"
    assert root_a.read_text(encoding="utf-8") == user_yaml and not hooks_a.exists()
    assert mgr_a.check("dsh")["status"] == "connected_idle"

    # Variant B: legacy_v101 record + user already deleted root cordis.patch.yml + NO bridge plugin -> enable succeeds
    dsh_b = tmp_path / "dsh-b"
    dsh_b.mkdir(parents=True)
    root_b, hooks_b = dsh_b / DSH_PATCH_FILENAME, dsh_b / DSH_HOOKS_FILENAME
    _write(hooks_b, v101_hooks_bytes)  # root_b is missing!
    mgr_b = AgentManager(
        tmp_path / "data-b", (str(helper),), state, home_dir=home, platform="win32",
        env={"USERPROFILE": str(home), "DSH_HOME": str(dsh_b), "PATH": ""},
    )
    _write(mgr_b.manifest, json.dumps({"agents": {"deepseek_harness": _make_v101_rec(root_b, hooks_b)}}).encode("utf-8"))
    en_b = mgr_b.enable("deepseek_harness")
    assert en_b["status"] == "connected_idle" and en_b["dsh_mode"] == "passive_projcache"
    assert not root_b.exists() and not hooks_b.exists()

    # Variant C: NO manifest record, residual root patch + instance hooks on disk -> plugin-free enable, then bridge upgrade
    dsh_c = tmp_path / "dsh-c"
    root_c, hooks_c = dsh_c / DSH_PATCH_FILENAME, dsh_c / DSH_HOOKS_FILENAME
    _write(root_c, format_dsh_cordis_block(hooks_c).encode("utf-8"))
    _write(hooks_c, v101_hooks_bytes)
    mgr_c = AgentManager(
        tmp_path / "data-c", (str(helper),), state, home_dir=home, platform="win32",
        env={"USERPROFILE": str(home), "DSH_HOME": str(dsh_c), "PATH": ""},
    )
    assert mgr_c.check("dsh")["status"] == "not_enabled"
    en_c = mgr_c.enable("dsh")
    assert en_c["status"] == "connected_idle" and en_c["dsh_mode"] == "passive_projcache"
    assert not root_c.exists() and not hooks_c.exists()
    # Even if our own stale hooks file reappears before user installs 0.2.2-rc.5 bridge, repair adopts it cleanly
    _write(hooks_c, v101_hooks_bytes)
    _install_fake_bridge(dsh_c, "web", "0.2.2-rc.5")
    up_c = mgr_c.repair("dsh")
    assert up_c["status"] == "connected_idle" and up_c["dsh_mode"] == "profile_hooks"
    assert (dsh_c / "profiles/web" / DSH_PATCH_FILENAME).is_file()
    # Third-party hooks file when unowned is still strictly rejected
    dsh_3p = tmp_path / "dsh-3p"
    _install_fake_bridge(dsh_3p, "web", "0.2.2-rc.5")
    _write(dsh_3p / DSH_HOOKS_FILENAME, b'{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"other","timeout":2}]}]}}\n')
    mgr_3p = AgentManager(
        tmp_path / "data-3p", (str(helper),), state, home_dir=home, platform="win32",
        env={"USERPROFILE": str(home), "DSH_HOME": str(dsh_3p), "PATH": ""},
    )
    assert mgr_3p.enable("dsh")["detail"] == DSH_HOOKS_UNOWNED_DETAIL

    # Variant D: legacy_v101 record when DSH was completely uninstalled (dsh_home missing, no CLI) -> clears orphan record
    dsh_d = tmp_path / "dsh-uninstalled"
    mgr_d = AgentManager(
        tmp_path / "data-d", (str(helper),), state, home_dir=home, platform="win32",
        env={"USERPROFILE": str(home), "DSH_HOME": str(dsh_d), "PATH": ""},
    )
    _write(mgr_d.manifest, json.dumps({"agents": {"deepseek_harness": _make_v101_rec(dsh_d / DSH_PATCH_FILENAME, dsh_d / DSH_HOOKS_FILENAME)}}).encode("utf-8"))
    rep_d = mgr_d.repair("dsh")
    assert rep_d["status"] == "not_installed" and "deepseek_harness" not in _read_json(mgr_d.manifest)["agents"]


@pytest.mark.parametrize("conflict", ["mixed_hooks", "foreign_patch"])
def test_corrupt_dsh_record_bridge_repair_preflights_user_files(tmp_path, dsh_env, conflict):
    home, helper, state = dsh_env
    dsh_home = home / ".dsh"
    _install_fake_bridge(dsh_home)
    mgr = AgentManager(tmp_path / "data", helper, state, home_dir=home, platform="test",
                       env={"DSH_HOME": str(dsh_home), "PATH": ""})
    assert mgr.enable("dsh")["dsh_mode"] == "profile_hooks"
    journal = _read_json(mgr.manifest)
    journal["agents"]["deepseek_harness"].pop("digest")
    _write(mgr.manifest, json.dumps(journal).encode())
    hooks_path = dsh_home / DSH_HOOKS_FILENAME
    mixed = _read_json(hooks_path)
    if conflict == "mixed_hooks":
        mixed["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "user-handler"}]})
        _write(hooks_path, json.dumps(mixed).encode())
        detail = DSH_HOOKS_UNOWNED_DETAIL
    else:
        patch = dsh_home / "profiles/web" / DSH_PATCH_FILENAME
        _write(patch, format_dsh_cordis_block(hooks_path.with_name("foreign.json")).encode())
        detail = DSH_PATCH_EDITED_DETAIL
    root = dsh_home / DSH_PATCH_FILENAME
    _write(root, format_dsh_cordis_block(hooks_path).encode())
    before = {p: p.read_bytes() for p in dsh_home.rglob("*") if p.is_file()}
    manifest = mgr.manifest.read_bytes()

    result = mgr.repair("dsh")
    assert result["status"] == "error" and result["detail"] == detail
    assert {p: p.read_bytes() for p in dsh_home.rglob("*") if p.is_file()} == before
    assert mgr.manifest.read_bytes() == manifest


@pytest.mark.parametrize("block", ["foreign_plugin", "foreign_route", "duplicated", "unrecognizable", "flow", "separate_items", "owned"])
def test_corrupt_manifest_preflights_every_observer_before_repair(tmp_path, dsh_env, block):
    from desktop_runtime._agent_dsh_discovery import format_dsh_observer_cordis_block
    from desktop_runtime._route_config import route_config_path

    home, helper, state = dsh_env
    dsh_home = home / ".dsh"
    _install_fake_bridge(dsh_home)
    mgr = AgentManager(tmp_path / "data", helper, state, home_dir=home, platform="test",
                       env={"DSH_HOME": str(dsh_home), "PATH": ""})
    assert mgr.enable("dsh")["dsh_mode"] == "profile_hooks"
    root = dsh_home / DSH_PATCH_FILENAME
    _write(root, format_dsh_cordis_block(dsh_home / DSH_HOOKS_FILENAME).encode())
    for profile in ("first", "last"):
        folder = dsh_home / "profiles" / profile
        _write(folder / "cordis.yml", b"plugins: []\n")
        _write(folder / "package.json", b'{"name":"@deepseek-ai/dsh-profile-test"}')
    plugin = mgr.data_dir / "managed-plugins" / "dsh-observer"
    route = route_config_path(mgr.data_dir)
    patch = folder / DSH_PATCH_FILENAME
    text = format_dsh_observer_cordis_block(tmp_path / "another-plugin" if block == "foreign_plugin" else plugin,
                                            tmp_path / "another-route" if block == "foreign_route" else route)
    if block == "duplicated":
        text += text
    elif block == "unrecognizable":
        text = text.replace("routePath:", "unknown:")
    elif block == "flow":
        text = "- insert:\n    - {'id': 'agent-monitor-observer', name: foreign, config: {routePath: elsewhere}}\n"
    elif block == "separate_items":
        text = text.replace("      name:", "    - name:")
    _write(patch, text.encode())
    for backup in mgr.data_dir.glob("managed-hooks.json.*.bak"):
        backup.unlink()
    _write(mgr.manifest, b"{truncated")

    before = {p: p.read_bytes() for p in dsh_home.rglob("*") if p.is_file()}
    result = mgr.repair("dsh")
    if block == "owned":
        assert result["dsh_mode"] == "dsh_observer"
        assert not root.exists() and (plugin / "index.mjs").is_file()
        assert patch.read_text() == text and (patch.parent.parent / "first" / DSH_PATCH_FILENAME).is_file()
    else:
        assert result["status"] == "error"
        assert result["detail"] == (DSH_PATCH_DUPLICATED_DETAIL if block == "duplicated" else DSH_PATCH_UNOWNED_DETAIL)
        assert {p: p.read_bytes() for p in dsh_home.rglob("*") if p.is_file()} == before
        assert not plugin.exists() and mgr.manifest.read_bytes() == b"{truncated"
