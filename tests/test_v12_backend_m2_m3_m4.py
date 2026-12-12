"""Comprehensive isolated tests for v1.2 M2 (5-tier discovery, route.json, Antigravity plugin, OpenCode shim, batch enable-all) & M4/M5 (multi-endpoint alt URI, Tailscale, /api/v1/lan/ping, scope)."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
import sqlite3
import stat
from types import SimpleNamespace
import urllib.request
from uuid import uuid4

import pytest

from collector.pairing import MAX_QR_BYTES, build_lan_pairing_uri, parse_pairing_uri_any
from desktop_runtime._agent_antigravity_ops import (
    antigravity_plugin_dir,
    is_agent_opted_out,
    probe_antigravity_desktop_daemons,
)
from desktop_runtime._agent_codex_and_batch import (
    OPENCODE_SHIM_HEADER,
    ensure_codex_hooks_feature_preserving_trust,
    inspect_opencode_shim,
    install_opencode_shim,
    remove_opencode_shim,
    resolve_opencode_plugin_path,
)
from desktop_runtime._agent_hooks import HookConflict, codex_key, codex_trust_hash, windows_powershell
from desktop_runtime._route_config import (
    build_route_hook_command,
    loopback_http_request,
    read_route_config,
    write_route_config,
)
from desktop_runtime._tailscale import (
    collect_pairing_alt_endpoints,
    inspect_tailscale_status,
    list_tailscale_interface_ips,
)
from desktop_runtime.agent_manager import AgentManager
from desktop_runtime.pairing_store import PairingStore
from desktop_runtime.pairing_uri import build_uri
from platform_adapters._shell_path import (
    capture_login_shell_path,
    reset_login_shell_path_cache,
    resolve_agent_binary,
    unwrap_windows_shim,
)
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.secrets import SecretStore


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, data)


def test_pairing_uri_v2_alt_endpoints_byte_compat_ipv6_dedup_and_qr_budget():
    now = 1_800_000_000
    dev = str(uuid4())
    fp = "sha256:" + "A" * 43
    sec = "B" * 42 + "A"

    # 1. Single-endpoint output is byte-for-byte identical (no `alt` param, exact 9 keys on parse)
    u_single = build_uri(dev, "Studio Mac", "192.168.1.20", 8765, fp, sec, now + 300, now=now)
    assert "&alt=" not in u_single
    assert build_lan_pairing_uri(dev, "Studio Mac", "192.168.1.20", 8765, fp, sec, now + 300, now=now) == u_single
    p_single = parse_pairing_uri_any(u_single, now=now)
    assert "alt" not in p_single and "alt_endpoints" not in p_single

    # 2. Multi-endpoint `alt` with Tailscale IPv4, MagicDNS, IPv6, custom port, loopback/dup filtering
    u_multi = build_uri(
        dev,
        "Studio Mac",
        "192.168.1.20",
        8765,
        fp,
        sec,
        now + 300,
        now=now,
        alt_endpoints=[
            {"kind": "ts", "host": "100.88.10.5", "port": 8765},
            {"kind": "ts", "host": "studio.tail99.ts.net", "port": 8765},
            {"kind": "lan", "host": "192.168.50.8", "port": 9443},
            {"kind": "ts", "host": "fd7a:115c:a1e0::12", "port": 8765},
            {"kind": "lan", "host": "192.168.1.20", "port": 8765},  # dup of primary -> dropped
            {"kind": "lan", "host": "127.0.0.1", "port": 8765},     # loopback -> dropped
            {"kind": "lan", "host": "0.0.0.0", "port": 8765},       # unspecified -> dropped
        ],
    )
    assert "&alt=" in u_multi and len(u_multi.encode("utf-8")) <= MAX_QR_BYTES
    parsed = parse_pairing_uri_any(u_multi, now=now)
    assert parsed["alt_endpoints"] == [
        {"kind": "ts", "host": "100.88.10.5", "port": 8765},
        {"kind": "lan", "host": "192.168.50.8", "port": 9443},
        {"kind": "ts", "host": "studio.tail99.ts.net", "port": 8765},
        {"kind": "ts", "host": "fd7a:115c:a1e0::12", "port": 8765},
    ]

    # 3. Malformed `alt` strictly rejected
    for bad_alt in (
        "", "relay:10.0.0.2", "lan:127.0.0.1", "lan:0.0.0.0", "lan:224.0.0.1",
        "ts:[::1]", "lan:10.0.0.2:0", "lan:10.0.0.2:70000", "lan:10.0.0.2,",
        "ts:fd7a:115c::1",  # unbracketed IPv6
        ",".join(f"lan:10.0.0.{i}" for i in range(1, 8)),  # 7 items > max 6
    ):
        from urllib.parse import quote
        bad_uri = u_single + "&alt=" + quote(bad_alt, safe="")
        with pytest.raises(ValueError):
            parse_pairing_uri_any(bad_uri, now=now)

    # 4. MAX_QR_BYTES overflow trims tail while keeping top `ts` + `lan`
    long_alts = [
        {"kind": "ts", "host": "very-long-magicdns-" + "a" * 30 + ".tailnet.ts.net", "port": 8765},
        {"kind": "lan", "host": "192.168.100.201", "port": 8765},
        *[{"kind": "ts", "host": f"node-{i}-" + "b" * 35 + ".tailnet.ts.net", "port": 8765} for i in range(4)],
    ]
    u_trimmed = build_uri(dev, "办公主机名称很长" * 4, "192.168.1.20", 8765, fp, sec, now + 300, now=now, alt_endpoints=long_alts)
    assert len(u_trimmed.encode("utf-8")) <= MAX_QR_BYTES
    p_trimmed = parse_pairing_uri_any(u_trimmed, now=now)
    kinds = [e["kind"] for e in p_trimmed["alt_endpoints"]]
    assert "ts" in kinds and "lan" in kinds


def test_tailscale_discovery_lan_ping_and_pairing_store_scope_migration(tmp_path: Path):
    def _ad(name, ip, desc=""):
        return SimpleNamespace(name=name, nice_name=desc, index=1, ips=[SimpleNamespace(ip=ip)])

    # Carrier CGNAT on physical en0 MUST NOT be mistaken for Tailscale; utun7 in 100.64/10 MUST match!
    adapters = [
        _ad("en0", "100.70.12.34", "Wi-Fi"),
        _ad("en1", "192.168.31.50", "Ethernet"),
        _ad("utun7", "100.101.202.55", "Tailscale Tunnel"),
    ]
    assert list_tailscale_interface_ips(adapters=adapters) == ["100.101.202.55"]

    fake_bin = tmp_path / "tailscale"
    _write(fake_bin, b"#!/bin/sh\nexit 0\n")
    if os.name != "nt":
        fake_bin.chmod(0o755)
    env = {"AGENT_MONITOR_TAILSCALE_BIN": str(fake_bin), "PATH": ""}

    # Classify not_installed / not_running / no_magicdns / ready
    st_none = inspect_tailscale_status(env={"PATH": ""}, platform="test", adapters=[_ad("en1", "192.168.31.50")])
    assert st_none["status"] == "not_installed"

    st_stopped = inspect_tailscale_status(
        env=env, platform="test", adapters=[], runner=lambda b, e: (0, json.dumps({"BackendState": "Stopped"})),
    )
    assert st_stopped["status"] == "not_running"

    st_nomagic = inspect_tailscale_status(
        env=env, platform="test", adapters=adapters,
        runner=lambda b, e: (0, json.dumps({
            "BackendState": "Running",
            "Self": {"TailscaleIPs": ["100.101.202.55"], "DNSName": ""},
            "CurrentTailnet": {"MagicDNSEnabled": False},
        })),
    )
    assert st_nomagic["status"] == "no_magicdns" and st_nomagic["ipv4"] == "100.101.202.55"

    st_ready = inspect_tailscale_status(
        env=env, platform="test", adapters=adapters,
        runner=lambda b, e: (0, json.dumps({
            "BackendState": "Running",
            "Self": {"TailscaleIPs": ["100.101.202.55"], "DNSName": "devbox.tail123.ts.net."},
            "CurrentTailnet": {"MagicDNSEnabled": True},
        })),
    )
    assert st_ready["status"] == "ready" and st_ready["magic_dns"] == "devbox.tail123.ts.net"
    alts = collect_pairing_alt_endpoints("192.168.31.10", 8765, ts_status=st_ready, adapters=adapters)
    assert alts == [
        {"kind": "ts", "host": "100.101.202.55", "port": 8765},
        {"kind": "ts", "host": "devbox.tail123.ts.net", "port": 8765},
        {"kind": "lan", "host": "192.168.31.50", "port": 8765},
    ]

    # PairingStore legacy v1.1 table auto-migrates `scope='read_only'` + GET /api/v1/lan/ping returns bound device_id
    db_file = tmp_path / "legacy_pairings.sqlite"
    with sqlite3.connect(db_file) as db:
        db.execute(
            "CREATE TABLE paired_phones ("
            "phone_id TEXT PRIMARY KEY, device_name TEXT NOT NULL, token_hash BLOB UNIQUE, "
            "created_at INTEGER NOT NULL, last_seen_at INTEGER, revoked_at INTEGER)"
        )
        db.execute("INSERT INTO paired_phones VALUES ('p-old', 'Xiaomi 17 Pro', X'AA', 100, NULL, NULL)")
        db.commit()
    dev_id = str(uuid4())
    store = PairingStore(db_file, device_id=dev_id)
    phones = store.list_phones()
    assert phones[0]["scope"] == "read_only"


def test_lan_ping_unauthenticated_probe_returns_bound_device_id(tmp_path: Path):
    pytest.importorskip("cryptography")
    from fastapi.testclient import TestClient
    from desktop_runtime.lan_server import create_lan_app

    dev_id = str(uuid4())
    store = PairingStore(tmp_path / "pairings.sqlite", device_id=dev_id)
    with TestClient(create_lan_app(tmp_path / "lan.sqlite", store, device_id=dev_id)) as client:
        resp = client.get("/api/v1/lan/ping")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "device_id": dev_id}


def test_5tier_binary_discovery_login_shell_sentinel_timeout_and_broken_shim(tmp_path: Path):
    reset_login_shell_path_cache()
    if os.name != "nt":
        # Noisy shell printing MOTD before PATH -> sentinel cleanly extracts PATH
        noisy_shell = tmp_path / "noisy_sh"
        target_bin_dir = tmp_path / "nvm_bin"
        target_bin_dir.mkdir()
        fake_codex = target_bin_dir / "codex"
        _write(fake_codex, b"#!/bin/sh\nexit 0\n")
        fake_codex.chmod(0o755)
        _write(
            noisy_shell,
            f"#!/bin/sh\necho 'Welcome to ZSH banner noise'\nPATH=\"{target_bin_dir}:/usr/bin\"\nshift $(($# - 1))\neval \"$1\"\n".encode(),
        )
        noisy_shell.chmod(0o755)
        captured, err = capture_login_shell_path(shell=str(noisy_shell), use_cache=False)
        assert err is None and str(target_bin_dir) in (captured or "")

        # Hanging shell -> 3s process-group kill returns timeout swiftly without hanging
        hang_shell = tmp_path / "hang_sh"
        _write(hang_shell, b"#!/bin/sh\nsleep 15\n")
        hang_shell.chmod(0o755)
        cap_hang, err_hang = capture_login_shell_path(shell=str(hang_shell), timeout=0.25, use_cache=False)
        assert cap_hang is None and err_hang == "timeout"

    # Windows `.cmd` broken shim skipped in favor of healthy binary in later PATH entry
    bad_dir = tmp_path / "bad_npm"
    good_dir = tmp_path / "good_app"
    bad_dir.mkdir()
    good_dir.mkdir()
    broken_cmd = bad_dir / "claude.cmd"
    _write(broken_cmd, b'@echo off\r\nnode "%~dp0\\node_modules\\@anthropic\\claude\\cli.js" %*\r\n')
    _, healthy = unwrap_windows_shim(broken_cmd)
    assert healthy is False

    good_cmd = good_dir / "claude.cmd"
    real_js = good_dir / "node_modules/@anthropic/claude/cli.js"
    _write(real_js, b"console.log('ok');\n")
    _write(good_cmd, b'@echo off\r\nnode "%~dp0\\node_modules\\@anthropic\\claude\\cli.js" %*\r\n')
    resolved = resolve_agent_binary(
        "claude", home=tmp_path, env={"PATH": f"{bad_dir}{os.pathsep}{good_dir}"}, platform="win32",
    )
    assert resolved.path == str(good_cmd)


def test_route_json_proxy_bypass_codex_trust_preservation_antigravity_plugin_and_opencode_shim(
    tmp_path: Path, monkeypatch
):
    data_dir = tmp_path / "am_data"
    home = tmp_path / "home"
    home.mkdir()
    helper = tmp_path / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    _write(helper, b"#!/bin/sh\nprintf '{}\\n'\n")
    if os.name != "nt":
        helper.chmod(0o700)
    state_file = data_dir / "runtime-state.json"

    # 1. route.json 0600 permissions + ProxyHandler({}) ignores poisonous HTTP_PROXY!
    r_path = write_route_config(
        data_dir, ipc_port=19876, ipc_bearer="tok-abc", state_path=state_file, version="1.3.4",
    )
    if os.name == "posix":
        assert stat.S_IMODE(r_path.stat().st_mode) == 0o600
    rdoc = read_route_config(r_path)
    assert rdoc is not None and rdoc["control_enabled"] is False and "hooks_raw_v1" in rdoc["protocol_capabilities"]

    pos_cmd = build_route_hook_command(
        [str(helper)], r_path, "claude_code", "darwin", windows_powershell_fn=windows_powershell,
    )
    win_cmd = build_route_hook_command(
        [str(helper)], r_path, "claude_code", "win32", windows_powershell_fn=windows_powershell,
    )
    assert "--route" in pos_cmd and "-EncodedCommand" in win_cmd

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    status_unreachable, _ = loopback_http_request(1, "GET", "/ipc/v1/status", "tok", timeout=0.2)
    assert status_unreachable == 0

    # 2. Codex `[hooks.state."..."]` trusted_hash preserved even if `codex features enable hooks` rewrites config.toml!
    codex_dir = home / ".codex"
    hooks_json = codex_dir / "hooks.json"
    config_toml = codex_dir / "config.toml"
    grp = {"hooks": [{"type": "command", "command": "obs", "timeout": 2}]}
    t_key = codex_key(hooks_json, "SessionStart", 0)
    t_hash = codex_trust_hash("SessionStart", grp)
    initial_toml = (
        '[model]\nname = "gpt-5"\n\n'
        f'[hooks.state.{json.dumps(t_key)}]\ntrusted_hash = "{t_hash}"\n'
    )
    _write(config_toml, initial_toml.encode("utf-8"))

    def destructive_codex_cli(_bin: str) -> int:
        # Simulate a CLI rewrite that overwrote config.toml with [features] hooks = true and dropped [hooks.state]!
        _write(config_toml, b'[model]\nname = "gpt-5"\n\n[features]\nhooks = true\n')
        return 0

    res_codex = ensure_codex_hooks_feature_preserving_trust(
        hooks_json, data_dir=data_dir, home=home, env={}, platform="darwin", cli_runner=destructive_codex_cli,
    )
    assert res_codex["restored_trust_entries"] == 1
    assert t_hash in config_toml.read_text(encoding="utf-8")

    # 3. Antigravity native plugin directory + dotfiles symlink preservation + daemon hub_<port>.json probe
    monkeypatch.setattr(
        "desktop_runtime._agent_antigravity_ops._antigravity_mutation_lock_path",
        lambda: tmp_path / "agy-native-plugin.lock",
    )
    real_dotfiles_hooks = tmp_path / "dotfiles/agy_hooks.json"
    _write(real_dotfiles_hooks, json.dumps({
        "user_keep": {"enabled": True},
        "agent_monitor_desktop": {
            "enabled": True,
            "Stop": [{"type": "command", "command": f"{helper} --source antigravity --state {state_file}", "timeout": 2}],
        },
    }).encode("utf-8"))
    global_hooks = home / ".gemini/config/hooks.json"
    global_hooks.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        global_hooks.symlink_to(real_dotfiles_hooks)
    else:
        _write(global_hooks, real_dotfiles_hooks.read_bytes())

    mgr = AgentManager(
        data_dir, helper, state_file, home_dir=home, platform="darwin",
        env={"PATH": "", "AGENT_MONITOR_AGY_NATIVE_PLUGIN": "1"},
    )
    en_agy = mgr.enable("antigravity")
    assert en_agy["status"] == "connected_idle" and en_agy.get("install_mode") == "native_plugin"
    p_dir = antigravity_plugin_dir(home, mgr.env)
    assert (p_dir / "plugin.json").is_file() and (p_dir / "hooks.json").is_file()
    p_hooks = json.loads((p_dir / "hooks.json").read_text(encoding="utf-8"))
    assert "agent_monitor_desktop" in p_hooks and p_hooks["agent_monitor_desktop"]["enabled"] is True
    # Legacy group removed WITHOUT breaking user's dotfiles symlink!
    if os.name != "nt":
        assert global_hooks.is_symlink()
    cleaned_global = json.loads(real_dotfiles_hooks.read_text(encoding="utf-8") if os.name != "nt" else global_hooks.read_text(encoding="utf-8"))
    assert cleaned_global == {"user_keep": {"enabled": True}}
    if os.name != "nt":
        sym_cfg = tmp_path / "custom_gemini_cfg"
        (sym_cfg / "plugins").mkdir(parents=True)
        (sym_cfg / "plugins" / "agent-monitor").symlink_to(tmp_path)
        sym_mgr = AgentManager(
            tmp_path / "sym_data", helper, state_file, home_dir=home, platform="darwin",
            env={"PATH": "", "GEMINI_CONFIG_DIR": str(sym_cfg), "AGENT_MONITOR_AGY_NATIVE_PLUGIN": "1"},
        )
        assert sym_mgr.enable("antigravity")["status"] == "error"

    # Daemon hub_<port>.json probe (0600 + O_NOFOLLOW + Go zero-time guard + live TCP)
    daemon_dir = home / ".gemini/antigravity/daemon"
    daemon_dir.mkdir(parents=True, exist_ok=True)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        live_port = srv.getsockname()[1]
        hub_file = daemon_dir / f"hub_{live_port}.json"
        _write(hub_file, json.dumps({
            "port": live_port, "pid": os.getpid(), "csrfToken": "secret-csrf-never-leak",
            "startedAt": "0001-01-01 00:00:00+00:00",
        }).encode("utf-8"))
        if os.name == "posix":
            hub_file.chmod(0o600)
        probe_res = probe_antigravity_desktop_daemons(home)
        assert probe_res["running"] is True and live_port in probe_res["live_ports"]
        assert "secret-csrf" not in json.dumps(probe_res)

    # 4. OpenCode 2-line ownership shim refuses foreign files and backs up to private dir
    oc_target = resolve_opencode_plugin_path(home)
    _write(oc_target, b"// Custom user OpenCode plugin\nexport default {};\n")
    assert inspect_opencode_shim(oc_target) == "foreign"
    with pytest.raises(HookConflict, match="Foreign OpenCode"):
        install_opencode_shim(oc_target, r_path, data_dir=data_dir)
    oc_target.unlink()
    inst = install_opencode_shim(oc_target, r_path, data_dir=data_dir)
    assert inst["line_count"] == 2 and inspect_opencode_shim(oc_target) == "owned"
    assert oc_target.read_text(encoding="utf-8").splitlines()[0] == OPENCODE_SHIM_HEADER
    assert not list(oc_target.parent.glob("*.bak"))
    assert remove_opencode_shim(oc_target, data_dir=data_dir)["status"] == "removed"


def test_ipc_enable_all_opt_out_claude_defer_hint_hook_health_and_raw_ingest(tmp_path: Path):
    pytest.importorskip("cryptography")
    from desktop_runtime.core import DesktopCore

    home = tmp_path / "home"
    data_dir = tmp_path / "data"
    helper = tmp_path / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    _write(helper, b"#!/bin/sh\nprintf '{}\\n'\n")
    if os.name != "nt":
        helper.chmod(0o700)

    # Pre-install Claude (with active recent transcript!) + WorkBuddy + ZCode; opt-out ZCode
    _write(home / ".claude/settings.json", b"{}\n")
    _write(home / ".claude/projects/demo/active.jsonl", b'{"type":"user"}\n')
    _write(home / ".workbuddy/settings.json", b"{}\n")
    _write(home / ".zcode/cli/config.json", b"{}\n")

    async def scenario():
        core = DesktopCore(
            data_dir,
            helper_executable=(str(helper),),
            secret_store=SecretStore(data_dir, use_keychain=False),
            home_dir=home,
            env={"HOME": str(home), "USERPROFILE": str(home), "PATH": ""},
            lan_host="127.0.0.1",
            lan_port=0,
            advertise=False,
        )
        await core.start()
        core.agents.platform = "test"
        try:
            rt = json.loads((data_dir / "ipc-runtime.json").read_text(encoding="utf-8"))
            assert (data_dir / "route.json").is_file()

            async def call_ipc(method: str, suffix: str, body=None):
                raw = json.dumps(body).encode("utf-8") if body is not None else None
                code, resp = await asyncio.to_thread(
                    loopback_http_request, rt["port"], method, f"/ipc/v1/{suffix}", rt["bearer"], raw, timeout=4.0,
                )
                return code, json.loads(resp.decode("utf-8"))

            # Explicitly disable zcode first -> creates opt-out sentinel
            await call_ipc("POST", "agents/zcode/disable")
            assert is_agent_opted_out(data_dir, "zcode") is True

            code, batch = await call_ipc("POST", "agents/enable-all")
            assert code == 200
            assert "claude" in batch["enabled"] and "workbuddy" in batch["enabled"]
            assert "zcode" not in batch["enabled"]
            assert any(s["id"] == "zcode" and s["reason"] == "opted_out" for s in batch["skipped"])
            assert "claude" in batch["defer_hints"]
            assert batch["initial_onboarding_done"] is True

            # Status board_summary & GET /ipc/v1/agents expose `opted_out` + `probe_attempts` and exclude opted_out from enableable_agents
            _, agents_resp = await call_ipc("GET", "agents")
            by_id = {a["id"]: a for a in agents_resp["agents"]}
            assert by_id["zcode"]["opted_out"] is True and isinstance(by_id["zcode"]["probe_attempts"], list)
            assert by_id["claude"]["opted_out"] is False
            _, st = await call_ipc("GET", "status")
            assert "tailscale_status" in st["board_summary"] and st["board_summary"]["initial_onboarding_done"] is True
            assert "zcode" not in st["board_summary"]["enableable_agents"]
            assert st["board_summary"]["enableable_agents"] == []
            _, ifaces = await call_ipc("GET", "network/interfaces")
            assert "tailscale_status" in ifaces
            _, health = await call_ipc("GET", "agents/health")
            assert health["checked_count"] == 10

            # Start monitoring & test /ipc/v1/hooks/raw (used by `@agent-monitor/dsh-observer`)
            await call_ipc("POST", "monitoring/start")
            r_code, r_body = await call_ipc("POST", "hooks/raw", {
                "source": "deepseek_harness",
                "record": {
                    "hook_event_name": "PermissionRequest",
                    "session_id": "dsh-plugin-live-1",
                    "cwd": str(home / "dsh-repo"),
                    "tool_name": "Bash",
                },
            })
            assert r_code == 200 and r_body["accepted"] >= 1
            _, st_after = await call_ipc("GET", "status")
            assert st_after["board_summary"]["pending_count"] == 1

            # Doctor GET + synthetic probe POST + Diagnostics v2 summary & export over real IPC
            d_code, doc_rep = await call_ipc("GET", "doctor")
            assert d_code == 200 and set(doc_rep["groups"].keys()) == {"Core", "Network", "Agents", "Hooks"}
            p_code, probe_rep = await call_ipc("POST", "doctor/probe")
            assert p_code == 200 and probe_rep["probe"]["status"] == "PASS" and probe_rep["probe"]["cleaned"] is True
            # Confirm synthetic probe left ZERO residue on board_summary
            _, st_clean = await call_ipc("GET", "status")
            assert all("doctor-synthetic" not in it["run_id"] for it in st_clean["board_summary"]["running_items"])

            s_code, diag_sum = await call_ipc("GET", "diagnostics/summary")
            assert s_code == 200 and "AgentMonitor Diagnostics" in diag_sum["summary"]
            assert rt["bearer"] not in diag_sum["summary"] and str(home) not in diag_sum["summary"]

            e_code, exp_res = await call_ipc("POST", "diagnostics/export")
            assert e_code == 200 and exp_res["redacted"] is True
            import zipfile
            with zipfile.ZipFile(exp_res["path"]) as zf:
                v2_doc = json.loads(zf.read("diagnostics.json").decode("utf-8"))
            assert v2_doc["schema_version"] == 2 and "doctor_report" in v2_doc and "agents" in v2_doc
            raw_v2 = json.dumps(v2_doc)
            assert rt["bearer"] not in raw_v2 and str(tmp_path) not in raw_v2
        finally:
            await core.close()
        # After close(), route.json zeroes out ephemeral bearer
        after_route = read_route_config(data_dir / "route.json")
        assert after_route is not None and after_route["ipc_bearer"] == ""

    asyncio.run(scenario())
