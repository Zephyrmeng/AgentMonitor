"""Offline unit tests for v1.2.0 M3: diagnostic redactor, hooks-errors.log, Doctor, probe, and CLI."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta, timezone
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import stat
import subprocess
import sys
import types
from uuid import uuid4

import pytest
import uvicorn

from collector.outbox import Outbox, profile_outbox_path
from desktop_runtime._agent_hooks import codex_key, codex_trust_hash, json_bytes
from desktop_runtime._core_ipc import create_ipc_app
from desktop_runtime._diag_redactor import (
    HOOK_ERRORS_FILENAME,
    MAX_HOOK_ERROR_LINES,
    append_hook_error,
    read_recent_hook_errors,
    redact_diagnostic_structure,
    redact_diagnostic_text,
)
from desktop_runtime._hook_cli_commands import (
    _default_helper_command,
    is_management_cli_invocation,
    run_management_cli,
)
from desktop_runtime._status_board import BoardMirror, build_board_summary
from desktop_runtime.agent_manager import AgentManager
from desktop_runtime.doctor import (
    evaluate_codex_hooks_list_response,
    run_doctor,
    run_synthetic_loopback_probe,
)
from desktop_runtime.profiles import Profile, ProfileController
from platform_adapters.atomic_fs import atomic_write
from relay.store import EventStore
from relay.stream import Relay, wire_time


class _LiveCoreHarness:
    """Real loopback IPC + ProfileController + Outbox + EventStore + Relay + BoardMirror (no cryptography needed)."""

    def __init__(self, data_dir: Path, home_dir: Path, env: dict[str, str]) -> None:
        self.data_dir = data_dir.resolve()
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.mapping_path = self.data_dir / "mapping.json"
        atomic_write(self.mapping_path, "{}\n")
        self.relay_path = self.data_dir / "lan-relay.sqlite"
        self.runtime_path = self.data_dir / "ipc-runtime.json"
        self.gate = asyncio.Lock()
        self.shutdown_requested = asyncio.Event()
        self._board_mirror = BoardMirror()
        self.helper = _default_helper_command()
        self.store_db = EventStore(self.relay_path)
        self.relay_obj = Relay(self.store_db, normal_seconds=10.0, stale_seconds=90)
        self.lan = types.SimpleNamespace(
            bound_host="127.0.0.1",
            port=8765,
            app=types.SimpleNamespace(state=types.SimpleNamespace(relay=self.relay_obj)),
        )
        self.lan_running = True
        self.controller = ProfileController(
            self.data_dir, self.mapping_path, local_ingest=self._ingest_local,
            home_dir=home_dir, env=env, board_observer=self._board_mirror.observe_batch,
        )
        self.profile = Profile(str(uuid4()), "lan", device_id=str(uuid4()))
        self.controller.profiles.save(self.profile)
        self.controller._publish(active_profile_id=self.profile.profile_id)
        self.agents = AgentManager(
            self.data_dir, self.helper, self.controller.state_path, home_dir=home_dir, env=env,
        )

    @property
    def selected(self) -> Profile:
        return self.profile

    @property
    def monitoring(self) -> bool:
        return self.controller.state.collection_enabled

    async def _ingest_local(self, batch, *, drain_more=False):
        res = await self.relay_obj.ingest(batch, wire_time(), drain_more=drain_more)
        self._board_mirror.observe_batch(batch)
        return res

    def list_agents(self):
        return self.agents.detect_all()

    def agent_action(self, agent_id: str, action: str):
        return getattr(self.agents, action)(agent_id)

    def status(self) -> dict:
        return {
            "monitoring": self.monitoring, "mode": "lan", "active_profile_id": self.profile.profile_id,
            "lan_running": True, "lan_host": "127.0.0.1", "lan_port": 8765, "lan_fp": "sha256:testfp",
            "board_summary": build_board_summary(self, self._board_mirror), "core_pid": os.getpid(),
        }


@asynccontextmanager
async def _running_core_harness(data_dir: Path, home_dir: Path, env: dict[str, str], *, start_monitoring: bool = True):
    core = _LiveCoreHarness(data_dir, home_dir, env)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(64)
    sock.setblocking(False)
    port = sock.getsockname()[1]
    bearer = secrets.token_urlsafe(24)
    app = create_ipc_app(core, port, bearer)
    server = uvicorn.Server(uvicorn.Config(app, workers=1, access_log=False, log_config=None, ws="none"))
    server.capture_signals = lambda: closing(types.SimpleNamespace(close=lambda: None))  # type: ignore[method-assign]
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)
    if start_monitoring:
        await core.controller.switch_profile(core.profile.profile_id)
    atomic_write(core.runtime_path, json_bytes({
        "port": port, "bearer": bearer, "pid": os.getpid(), "launch_id": core.controller.state.launch_id,
    }))
    try:
        yield core
    finally:
        core.runtime_path.unlink(missing_ok=True)
        await core.controller.stop()
        await core.relay_obj.close()
        core.store_db.close()
        server.should_exit = True
        await task
        sock.close()


def _assert_no_private_leak(text: str, tmp_path: Path) -> None:
    real_user = getpass.getuser()
    assert str(tmp_path) not in text
    assert str(tmp_path.resolve()) not in text
    assert str(Path.home()) not in text
    assert "/private/var/folders/" not in text
    assert "/var/folders/" not in text
    assert "pytest-of-" not in text
    if len(real_user) >= 3 and real_user.lower() not in ("root", "user", "test", "runner"):
        component = rf"""[/\\]{re.escape(real_user)}(?=[/\\\s"'`\)\]}},:;>?#]|$)"""
        assert re.search(component, text) is None


def test_no_private_leak_allows_public_agent_monitor_path(tmp_path, monkeypatch):
    monkeypatch.setattr(getpass, "getuser", lambda: "agent")
    _assert_no_private_leak("<HOME>/.gemini/config/plugins/agent-monitor/hooks.json", tmp_path)


@pytest.mark.parametrize("leak", [
    "/Users/agent/.claude/settings.json",
    "/home/agent/.codex/hooks.json",
    r"C:\Users\agent\AppData\Local\AgentMonitor",
    "/tmp/pytest-of-agent/case/file.json",
    ".../agent",
    'path=".../agent"',
    "path .../agent, config missing",
    "file:///mnt/profiles/agent?view=1",
    "file:///mnt/profiles/agent#top",
])
def test_no_private_leak_rejects_agent_as_path_component(tmp_path, monkeypatch, leak):
    monkeypatch.setattr(getpass, "getuser", lambda: "agent")
    with pytest.raises(AssertionError):
        _assert_no_private_leak(leak, tmp_path)


def test_redactor_scrubs_all_credentials_and_paths(tmp_path: Path) -> None:
    jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTYifQ.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    pem = "-----BEGIN EC PRIVATE KEY-----\nMHcCAQEEIFakePrivateKeyMaterial1234567890==\n-----END EC PRIVATE KEY-----"
    raw = (
        f"url1=https://alice:s3cr3tPass@relay.example.com:8443/v1?token=tok123&api_key=k99&sig=mysig&access_token=at88&ok=1\n"
        f"hdr=Authorization: Bearer super_secret_header_tok\n"
        f"b1=Bearer standalone_bearer_998877 b2=Basic dXNlcjpwYXNzd29yZA== keep=Basic configuration\n"
        f"tokens=amv_viewerSecret99 amc_collectorSecret88 amc1-v1token777 sk-proj-1234567890abcdef "
        f"ghp_1234567890abcdef ghs_abcdef1234567890 AIzaSyA1234567890abcdefghijk AKIAIOSFODNN7EXAMPLE\n"
        f"jwt={jwt}\n{pem}\nmail=dev.ops+alert@company.internal.io\n"
        f"p1={Path.home()}/.claude/settings.json p2=/Users/johndoe/.codex/hooks.json "
        f"p3=/home/janedoe/.dsh/cordis.yml p4=C:\\Users\\winuser\\AppData\\Local\\AgentMonitor "
        f"p5=/tmp/pytest-of-johndoe/pytest-9/test_case0/file.json p6={tmp_path}/sub/secret.txt\n"
        f'compound={{"csrfToken": "deadbeef123456", "ipc_bearer": "abc123bearer999", "pairing_secret": "s3cr3tPairing777"}} '
        f"csrfToken=deadbeef654321 ipc_bearer=abc987bearer111 hub_token: \"hubSecret888\" auth_token=authSecret666 "
        f"secret=12345678-abcd-ef01-2345-6789abcdef01 token=98765432-dead-beef-1234-567890abcdef token=0"
    )
    out = redact_diagnostic_text(raw, extra_paths=(tmp_path,))
    for forbidden in (
        "alice:s3cr3tPass", "tok123", "k99", "mysig", "at88", "super_secret_header_tok",
        "standalone_bearer_998877", "dXNlcjpwYXNzd29yZA==", "amv_viewerSecret99",
        "amc_collectorSecret88", "amc1-v1token777", "sk-proj-1234567890abcdef",
        "ghp_1234567890abcdef", "ghs_abcdef1234567890", "AIzaSyA1234567890abcdefghijk",
        "AKIAIOSFODNN7EXAMPLE", jwt, "MHcCAQEEIFakePrivateKeyMaterial",
        "dev.ops+alert@company.internal.io", "johndoe", "janedoe", "winuser",
        "deadbeef123456", "deadbeef654321", "abc123bearer999", "abc987bearer111",
        "s3cr3tPairing777", "hubSecret888", "authSecret666",
        "12345678-abcd-ef01-2345-6789abcdef01", "98765432-dead-beef-1234-567890abcdef",
    ):
        assert forbidden not in out
    assert "token=0" in out
    assert "https://[REDACTED]@relay.example.com:8443" in out
    assert "ok=1" in out and "Basic configuration" in out
    assert "~/.claude/settings.json" in out and "<TMP>/sub/secret.txt" in out
    _assert_no_private_leak(out, tmp_path)

    nested = {"path": tmp_path / "cfg.json", "items": ["mailto:bob@example.org", ("sk-abcdefgh12345678", 42, True)]}
    clean_json = json.dumps(redact_diagnostic_structure(nested, extra_paths=(tmp_path,)))
    assert "bob@example.org" not in clean_json and "sk-abcdefgh12345678" not in clean_json
    _assert_no_private_leak(clean_json, tmp_path)


def test_hook_errors_log_rotation_permissions_fail_open_and_24h_filter(tmp_path: Path, capsys) -> None:
    data_dir = tmp_path / "data"
    for idx in range(225):
        append_hook_error(
            data_dir, source="claude_code", stage="outbox", category=f"err_{idx % 3}",
            summary=f"Failed at {tmp_path}/db with Bearer secret_tok_{idx} and sk-1234567890abcdef",
        )
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""

    log_path = data_dir / HOOK_ERRORS_FILENAME
    assert log_path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(log_path.stat().st_mode) == 0o600
    raw_log = log_path.read_text(encoding="utf-8")
    assert len(raw_log.strip().splitlines()) == MAX_HOOK_ERROR_LINES
    assert "secret_tok_" not in raw_log and "sk-1234567890abcdef" not in raw_log
    _assert_no_private_leak(raw_log, tmp_path)

    now_dt = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
    old_ts = (now_dt - timedelta(hours=30)).isoformat().replace("+00:00", "Z")
    fresh_ts = (now_dt - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    log_path.write_text(
        json.dumps({"ts": old_ts, "source": "codex", "stage": "ipc", "category": "stale_err", "summary": "old"}) + "\n"
        + json.dumps({"ts": fresh_ts, "source": "codex", "stage": "ipc", "category": "fresh_err", "summary": "new"}) + "\n",
        encoding="utf-8",
    )
    recent = read_recent_hook_errors(data_dir, within_seconds=86400.0, now=now_dt.timestamp())
    assert len(recent) == 1 and recent[0]["category"] == "fresh_err"

    sym_dir = tmp_path / "sym_data"
    sym_dir.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("untouched", encoding="utf-8")
    (sym_dir / HOOK_ERRORS_FILENAME).symlink_to(victim)
    append_hook_error(sym_dir, source="codex", stage="outbox", category="sqlite_busy", summary="boom")
    assert victim.read_text(encoding="utf-8") == "untouched" and read_recent_hook_errors(sym_dir) == []
    assert capsys.readouterr().out == ""


def test_doctor_groups_collapse_binary_checks_and_hook_conflicts(tmp_path: Path, monkeypatch) -> None:
    data_dir, home_dir, bin_dir = tmp_path / "data", tmp_path / "home", tmp_path / "bin"
    for d in (data_dir, home_dir, bin_dir):
        d.mkdir(parents=True)
    env = {"HOME": str(home_dir), "USERPROFILE": str(home_dir), "PATH": str(bin_dir)}

    claude_dir = home_dir / ".claude"
    claude_dir.mkdir()
    (claude_dir / "settings.json").write_text(json.dumps({
        "hooks": {"PermissionRequest": [{"matcher": "*", "hooks": [{"type": "command", "command": "/bin/ext-gate"}]}]}
    }), encoding="utf-8")

    ag_dir = home_dir / ".gemini" / "config"
    ag_dir.mkdir(parents=True)
    (ag_dir / "hooks.json").write_text(json.dumps({
        "agent_monitor": {"enabled": True, "Stop": [{"type": "command", "command": "python3 collector/hook_cli.py"}]},
        "agent_monitor_desktop": {"enabled": True, "Stop": [{"type": "command", "command": "python3 _hook_script.py"}]},
    }), encoding="utf-8")

    append_hook_error(data_dir, source="claude_code", stage="ipc", category="ipc_unreachable", summary="offline")
    outbox_file = profile_outbox_path(data_dir / "profiles", "11111111-1111-4111-8111-111111111111")
    outbox_file.parent.mkdir(parents=True)
    with Outbox(outbox_file) as q, q.transaction():
        q.db.execute("INSERT INTO quarantined_queue VALUES(1,'bad-1','{}','corrupt')")

    rep = run_doctor(data_dir, home_dir=home_dir, env=env, verbose=False)
    assert rep["schema_version"] == 1 and set(rep["groups"].keys()) == {"Core", "Network", "Agents", "Hooks"}
    expanded_agents = [c for c in rep["groups"]["Agents"] if c["id"].startswith("agent_")]
    assert rep["collapsed_uninstalled_count"] >= 1 and len(expanded_agents) + rep["collapsed_uninstalled_count"] == 10
    _assert_no_private_leak(json.dumps(rep), tmp_path)

    cats = {c["id"]: c["category"] for c in rep["checks"]}
    assert cats["outbox_health"] == "outbox_quarantined"
    assert cats["hooks_delivery_log"] == "hooks_delivery_errors"
    assert cats["external_hook_conflict_check"] == "hook_conflict_and_duplicate_pathway"
    assert cats["binary_shadow_check_claude"] == "binary_missing"

    rep_verbose = run_doctor(data_dir, home_dir=home_dir, env=env, verbose=True)
    assert rep_verbose["collapsed_uninstalled_count"] == 0
    assert any(c["category"] == "agent_not_installed" for c in rep_verbose["groups"]["Agents"])

    claude_bin = bin_dir / "claude"
    claude_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    claude_bin.chmod(0o755)
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and str(cmd[0]).endswith("claude") and "--version" in cmd:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=1.5)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    rep_timeout = run_doctor(data_dir, home_dir=home_dir, env=env, verbose=False)
    by_id = {c["id"]: c for c in rep_timeout["checks"]}
    assert by_id["binary_shadow_check_claude"]["category"] == "claude_unanswered"
    assert by_id["binary_shadow_check_claude"]["status"] == "WARN"
    claude_bin.chmod(0o644)  # Non-executable broken shim in PATH -> binary_shadowed
    rep_shadow = run_doctor(data_dir, home_dir=home_dir, env=env, verbose=False)
    assert next(c for c in rep_shadow["checks"] if c["id"] == "binary_shadow_check_claude")["category"] == "binary_shadowed"


def test_doctor_codex_trust_tailscale_and_macos_3s_timeout(tmp_path: Path, monkeypatch) -> None:
    data_dir, home_dir, bin_dir = tmp_path / "data", tmp_path / "home", tmp_path / "bin"
    for d in (data_dir, home_dir, bin_dir):
        d.mkdir(parents=True)
    env = {"HOME": str(home_dir), "PATH": str(bin_dir)}

    codex_dir = home_dir / ".codex"
    codex_dir.mkdir()
    (codex_dir / "config.toml").write_text("[features]\nhooks = true\n", encoding="utf-8")
    mgr = AgentManager(data_dir, _default_helper_command(), data_dir / "runtime-state.json", home_dir=home_dir, env=env)
    mgr.enable("codex")

    rep_untrusted = run_doctor(data_dir, home_dir=home_dir, env=env)
    codex_chk = next(c for c in rep_untrusted["groups"]["Hooks"] if c["id"] == "codex_hooks_status")
    assert codex_chk["category"] == "codex_awaiting_trust" and codex_chk["status"] == "WARN"

    hooks_path = mgr.paths["codex"]
    hooks_doc = json.loads(hooks_path.read_text(encoding="utf-8"))
    toml_lines = ["[features]", "hooks = true", ""]
    for ev_name, grp_list in hooks_doc["hooks"].items():
        key = codex_key(hooks_path, ev_name, 0)
        toml_lines.extend([f'[hooks.state."{key}"]', "enabled = true", f'trusted_hash = "{codex_trust_hash(ev_name, grp_list[0])}"', ""])
    (codex_dir / "config.toml").write_text("\n".join(toml_lines), encoding="utf-8")

    fake_ts = types.ModuleType("desktop_runtime._tailscale")
    fake_ts.inspect_tailscale_status = lambda **kw: {"installed": True, "running": True, "ips": ["100.88.1.2"]}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "desktop_runtime._tailscale", fake_ts)

    rep_trusted = run_doctor(data_dir, home_dir=home_dir, env=env)
    codex_ok = next(c for c in rep_trusted["groups"]["Hooks"] if c["id"] == "codex_hooks_status")
    ts_ok = next(c for c in rep_trusted["groups"]["Network"] if c["id"] == "tailscale_status")
    assert codex_ok["status"] == "PASS" and codex_ok["category"] == "codex_hooks_verified"
    assert ts_ok["status"] == "PASS" and ts_ok["category"] == "tailscale_active"

    eval_ok = evaluate_codex_hooks_list_response({
        "result": {"enabled": True, "hooks": [{"event": "SessionStart", "command": "python3 _hook_script.py", "trusted": True}]}
    })
    assert eval_ok["ok"] is True and eval_ok["status"] == "PASS"
    eval_untr = evaluate_codex_hooks_list_response({"hooks": [{"event": "Stop", "command": "agent-monitor-hook", "trusted": False}]})
    assert eval_untr["ok"] is False and eval_untr["category"] == "codex_hooks_untrusted"

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    fake_frozen_exe = "/Applications/AgentMonitor.app/Contents/MacOS/AgentMonitor"
    monkeypatch.setattr(sys, "executable", fake_frozen_exe)
    real_popen = subprocess.Popen
    seen_stat_cmds: list[list[str]] = []

    def frozen_safe_popen(cmd, *args, **kwargs):
        assert not (isinstance(cmd, list) and cmd and cmd[0] == fake_frozen_exe), "Must never spawn frozen sys.executable!"
        if isinstance(cmd, list) and cmd and "stat" in str(cmd[0]):
            seen_stat_cmds.append(list(cmd))
        return real_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", frozen_safe_popen)
    rep_mac_ok = run_doctor(data_dir, home_dir=home_dir, env=env)
    assert seen_stat_cmds and seen_stat_cmds[0][1:3] == ["-f", "%m"]
    assert not any(c["category"] == "macos_path_probe_timeout" for c in rep_mac_ok["checks"])

    monkeypatch.setattr("desktop_runtime.doctor._macos_stat_timed_out", lambda *a, **kw: True)
    rep_mac_to = run_doctor(data_dir, home_dir=home_dir, env=env)
    assert any(c["category"] == "macos_path_probe_timeout" and c["status"] == "WARN" for c in rep_mac_to["checks"])


def test_synthetic_loopback_probe_offline_and_live_zero_residue(tmp_path: Path) -> None:
    data_dir, home_dir = tmp_path / "data", tmp_path / "home"
    data_dir.mkdir()
    home_dir.mkdir()

    offline_res = run_synthetic_loopback_probe(data_dir)
    assert offline_res["synthetic"] is True and offline_res["status"] == "WARN" and offline_res["mode"] == "sandbox"
    assert offline_res["stages"]["ingest"] and offline_res["stages"]["outbox"] and offline_res["stages"]["board"]

    async def run_live_checks() -> None:
        async with _running_core_harness(data_dir, home_dir, {"HOME": str(home_dir), "PATH": ""}) as core:
            real_ev = {
                "protocol_version": 1, "event_id": "evt-real-1", "producer_id": "real-prod", "producer_epoch": "ep-1",
                "seq": 1, "observed_at": "2026-12-08T12:00:00Z", "event_type": "run.started",
                "payload": {"source": "codex_cli", "project_id": "proj-1", "worktree_id": None, "task_id": None,
                            "task_id_confirmed": False, "run_id": "run-real-1", "parent_run_id": None,
                            "session_id": "s-1", "turn_id": "t-1", "request_id": None, "run_title": "Real Work",
                            "capabilities": {"approval_wait": "supported", "parent_relation": "unknown"}},
            }
            await core.relay_obj.ingest([real_ev], wire_time())
            cur_before = core.store_db.cursor
            assert cur_before >= 1

            res_direct = run_synthetic_loopback_probe(data_dir, core=core)
            assert res_direct["synthetic"] is True and res_direct["status"] == "PASS" and res_direct["cleaned"] is True
            assert all(res_direct["stages"].values())

            old_proxy = os.environ.get("HTTP_PROXY")
            os.environ["HTTP_PROXY"] = "http://127.0.0.1:1"
            try:
                res_ipc = await asyncio.to_thread(run_synthetic_loopback_probe, data_dir, timeout=2.5)
                rc_cli = await asyncio.to_thread(
                    run_management_cli, ["doctor", "--json", "--probe", "--data-dir", str(data_dir)],
                    home_dir=home_dir, env={"HOME": str(home_dir), "PATH": ""},
                )
            finally:
                if old_proxy is None:
                    os.environ.pop("HTTP_PROXY", None)
                else:
                    os.environ["HTTP_PROXY"] = old_proxy
            assert res_ipc["status"] == "PASS" and res_ipc["cleaned"] is True and rc_cli == 0

            # Durable arrival cursor invariant on lan-relay.sqlite remains intact (no tear)
            assert core.store_db.cursor >= cur_before
            real_ev2 = {**real_ev, "event_id": "evt-real-2", "seq": 2}
            await core.relay_obj.ingest([real_ev2], wire_time())
            assert core.store_db.cursor >= cur_before + 1

            # Remote mode never writes synthetic events to remote outbox or sends over network
            rem_prof = Profile(str(uuid4()), "remote", endpoint="https://relay.prod.example.com")
            core.profile = rem_prof
            rem_probe = run_synthetic_loopback_probe(data_dir, core=core)
            assert rem_probe["mode"] == "remote" and rem_probe["status"] == "PASS" and rem_probe["cleaned"] is True
            rem_outbox = profile_outbox_path(data_dir / "profiles", rem_prof.profile_id)
            assert not rem_outbox.exists()
            core.profile = Profile(core.controller.state.active_profile_id, "lan", device_id=str(uuid4()))

            outbox_file = profile_outbox_path(data_dir / "profiles", core.selected.profile_id)
            with closing(sqlite3.connect(outbox_file.resolve().as_uri() + "?mode=ro", uri=True)) as odb:
                q_rows = odb.execute("SELECT body FROM queue").fetchall()
                s_rows = odb.execute("SELECT run FROM hook_sessions").fetchall()
            assert not any("doctor-synthetic" in r[0] for r in q_rows)
            assert not any("doctor-synthetic" in r[0] for r in s_rows)

            with closing(sqlite3.connect(core.relay_path.resolve().as_uri() + "?mode=ro", uri=True)) as rdb:
                e_rows = rdb.execute("SELECT event_json FROM events").fetchall()
            assert not any("doctor-synthetic" in r[0] for r in e_rows)

            direct_id = res_direct["run_id"]
            assert direct_id not in core._board_mirror._reducer._runs
            assert direct_id not in core.lan.app.state.relay.reducer._runs
            assert direct_id not in json.dumps(core.status()["board_summary"])

    asyncio.run(run_live_checks())


def test_management_cli_doctor_and_setup_offline_and_ipc(tmp_path: Path, capsys) -> None:
    assert is_management_cli_invocation(["doctor"]) is True
    assert is_management_cli_invocation(["setup", "inspect"]) is True
    assert is_management_cli_invocation(["--source", "codex", "--state", "/x"]) is False
    assert is_management_cli_invocation([]) is False

    data_dir, home_dir, bin_dir = tmp_path / "data", tmp_path / "home", tmp_path / "bin"
    for d in (data_dir, home_dir, bin_dir):
        d.mkdir()
    (home_dir / ".claude").mkdir()
    (home_dir / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    env = {"HOME": str(home_dir), "PATH": str(bin_dir)}

    rc = run_management_cli(["setup", "inspect", "--json", "--data-dir", str(data_dir)], home_dir=home_dir, env=env)
    out = capsys.readouterr().out
    assert rc == 0 and not out.strip().endswith("{}")
    parsed = json.loads(out)
    assert parsed["command"] == "setup.inspect" and parsed["via"] == "local"
    _assert_no_private_leak(out, tmp_path)

    assert run_management_cli(["setup", "verify", "claude", "--data-dir", str(data_dir)], home_dir=home_dir, env=env) == 1
    capsys.readouterr()

    rc_rep = run_management_cli(["setup", "repair", "claude", "--json", "--data-dir", str(data_dir)], home_dir=home_dir, env=env)
    rep_out = capsys.readouterr().out
    assert rc_rep == 0
    rep_doc = json.loads(rep_out)
    assert rep_doc["via"] == "local" and rep_doc["agent"]["status"].startswith("connected_")
    assert isinstance(json.loads((data_dir / "managed-hooks.json").read_text(encoding="utf-8")).get("agents"), dict)

    rc_ver = run_management_cli(["setup", "verify", "claude", "--data-dir", str(data_dir)], home_dir=home_dir, env=env)
    ver_txt = capsys.readouterr().out
    assert rc_ver == 0 and "[connected_" in ver_txt and not ver_txt.strip().endswith("{}")
    _assert_no_private_leak(ver_txt, tmp_path)

    rc_doc = run_management_cli(["doctor", "--json", "--probe", "--data-dir", str(data_dir)], home_dir=home_dir, env=env)
    doc_out = capsys.readouterr().out
    assert rc_doc == 0
    doc_json = json.loads(doc_out)
    assert doc_json["schema_version"] == 1 and doc_json["probe"]["synthetic"] is True
    _assert_no_private_leak(doc_out, tmp_path)

    rc_txt = run_management_cli(["doctor", "--verbose", "--data-dir", str(data_dir)], home_dir=home_dir, env=env)
    txt_out = capsys.readouterr().out
    assert rc_txt == 0 and "Agent Monitor Doctor:" in txt_out and not txt_out.strip().endswith("{}")
    _assert_no_private_leak(txt_out, tmp_path)

    async def check_live_cli_ipc() -> None:
        async with _running_core_harness(data_dir, home_dir, env) as _core:
            rc_i = await asyncio.to_thread(
                run_management_cli, ["setup", "verify", "claude", "--json", "--data-dir", str(data_dir)],
                home_dir=home_dir, env=env,
            )
            assert rc_i == 0

    asyncio.run(check_live_cli_ipc())
    ipc_out = json.loads(capsys.readouterr().out)
    assert ipc_out["via"] == "ipc" and ipc_out["agent"]["id"] == "claude"
