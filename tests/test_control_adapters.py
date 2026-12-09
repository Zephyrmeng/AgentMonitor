"""Adapter-level tests: blocking permission bridge, auto-withdrawal and split hook timeouts."""

from __future__ import annotations

import asyncio
import base64
import http.server
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from collector.redactor import alias

from desktop_runtime._agent_hooks import codex_trust_hash, expected_groups, hook_command
from desktop_runtime._agent_hooks_extended import (
    normalize_codex_handler_for_hash,
    upgrade_codex_permission_group,
    with_control_wait_arg,
)
from desktop_runtime._control_hook_bridge import build_hook_pending_action, run_permission_hook_bridge
from desktop_runtime._core_control_ops import core_observe_local_resolution, core_toggle_control
from desktop_runtime._hook_ipc_fallback import ingest_raw_hook_record
from desktop_runtime._route_config import write_route_config
from desktop_runtime.control_gate import ApprovalGate
from desktop_runtime.hook_entry import run_hook_helper
from shared.protocol.control import validate_pending_action

ROOT = Path(__file__).resolve().parents[1]
ALLOW = {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}
DENY_DEFAULT = "已在移动端拒绝此操作"
PERMISSION = "PermissionRequest"
BINDING = {"launch_id": "test-launch", "control_epoch": 1, "admission_id": "test-admission"}


def _record(*, event=PERMISSION, session="sess-1", turn="turn-1", tool_name="Bash", tool_input=None):
    return {
        "hook_event_name": event, "session_id": session, "turn_id": turn, "tool_name": tool_name,
        "tool_input": tool_input if tool_input is not None else {"command": "ls -la"},
        "cwd": "/tmp/agent-monitor-project", "permission_mode": "default",
        "model": "test-model", "permission_suggestions": []}


class _Stub:
    def __init__(self, *, token="hook-secret", admit_status=200, admit_body=None,
                 wait_seq=None, slow_admit=0.0):
        self.token, self.admit_status, self.admit_body = token, admit_status, admit_body
        self.wait_seq, self.slow_admit, self.port, self.lock = list(wait_seq or []), slow_admit, 0, threading.Lock()
        self.paths, self.actions, self.resolves, self.renews, self.bad_requests = [], [], [], [], []
        self.wait_started, self.resolve_event = threading.Event(), threading.Event()

    def handle(self, path, body):
        name = path.rsplit("/", 1)[-1]
        with self.lock:
            self.paths.append(path)
        if name == "admit":
            with self.lock:
                self.actions.append(body["action"])
            if self.slow_admit:
                time.sleep(self.slow_admit)
            if self.admit_status != 200:
                return self.admit_status, {}
            if self.admit_body is not None:
                return 200, dict(self.admit_body)
            return 200, {**BINDING, "admitted": True, "action_id": body["action"]["action_id"]}
        if name == "wait":
            self.wait_started.set()
            with self.lock:
                outcome = self.wait_seq.pop(0) if self.wait_seq else None
            if outcome is not None:
                return 200, dict(outcome)
            self.resolve_event.wait(8)
            return 200, {"outcome": "handback", "reason": "timeout"}
        with self.lock:
            if name == "renew":
                self.renews.append(body)
                return 200, {"renewed": True, "launch_id": "test-launch"}
            if name == "resolve":
                self.resolves.append(body)
        if name == "resolve":
            self.resolve_event.set()
            return 200, {"resolved": []}
        return 404, {}


@contextmanager
def _gate_server(**kwargs):
    stub = _Stub(**kwargs)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if (self.headers.get("Host") != f"127.0.0.1:{stub.port}" or
                    self.headers.get("Authorization") != f"Bearer {stub.token}"):
                stub.bad_requests.append(self.path)
                self.send_error(403)
                return
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = {}
            status, payload = stub.handle(self.path, body if isinstance(body, dict) else {})
            data = json.dumps({"launch_id": "test-launch", **payload}).encode()
            try:
                self.send_response(status)
                for key, value in (("Content-Type", "application/json"),
                                   ("Content-Length", str(len(data)))):
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    stub.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield stub
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _write_route(root, port, token="hook-secret", *, control=True, mode=0o600):
    route = write_route_config(root, ipc_port=port, ipc_bearer=token,
                               state_path=root / "runtime-state.json", version="test",
                               control_enabled=control, launch_id="test-launch")
    (root / "runtime-state.json").write_text(json.dumps({"core_pid": os.getpid(), "launch_id": "test-launch"}))
    (root / "runtime-state.json").chmod(0o600)
    if mode != 0o600 and os.name == "posix":
        os.chmod(route, mode)
    return route


def _feed_stdin(monkeypatch, record):
    monkeypatch.setattr(
        sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(record).encode()), encoding="utf-8"))


@pytest.mark.parametrize("source", ["codebuddy", "claude_code"])
def test_controllable_sources_exact_allow_deny_schema(tmp_path, monkeypatch, source):
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    record = _record(tool_input={
        "command": "cat /srv/example/.env", "file_path": "/opt/example/.ssh/id_rsa",
        "url": "https://example.com/cb?token=sk-liveSecretKey999999",
        "env": "Authorization: Bearer abcdefghijklmnop"})
    assert len(record) == 9 and not {"call_id", "tool_use_id", "request_id"} & set(record)
    outcomes = [{"outcome": "decided", "kind": "approve"},
                {"outcome": "decided", "kind": "deny", "reason": "Blocked  by\tpolicy"},
                {"outcome": "decided", "kind": "deny"}]
    with _gate_server(wait_seq=outcomes) as stub:
        route = _write_route(tmp_path, stub.port, stub.token)
        allow, deny, deny_default = [
            run_permission_hook_bridge(record, source, route_path=route, max_wait_seconds=5,
                                       segment_seconds=1, install_signals=False) for _ in range(3)]
        assert allow == ALLOW and set(allow["hookSpecificOutput"]["decision"]) == {"behavior"}
        assert deny == {"hookSpecificOutput": {"hookEventName": PERMISSION,
                                               "decision": {"behavior": "deny", "message": "Blocked by policy"}}}
        assert deny_default == {"hookSpecificOutput": {"hookEventName": PERMISSION,
                                                       "decision": {"behavior": "deny",
                                                                    "message": DENY_DEFAULT}}}
        for payload in (deny, deny_default):
            assert set(payload["hookSpecificOutput"]["decision"]) == {"behavior", "message"}
            for forbidden in ("interrupt", "updatedInput", "updatedPermissions"):
                assert forbidden not in json.dumps(payload)
        assert stub.bad_requests == [] and len(stub.actions) == 3
        assert [p.rsplit("/", 1)[-1] for p in stub.paths] == ["admit", "wait"] * 3
        for action in stub.actions:
            assert validate_pending_action(action) == action
            raw = json.dumps(action, ensure_ascii=False)
            for marker in ("Bearer", "sk-live", "abcdefghijklmnop", "/srv/", "/opt/"):
                assert marker not in raw
        assert len({a["action_id"] for a in stub.actions}) == len(stub.actions)


def test_disabled_or_unsafe_route_and_observer_events_never_block(tmp_path, monkeypatch, capsys):
    with _gate_server() as stub:
        disabled = _write_route(tmp_path / "disabled", stub.port, stub.token, control=False)
        started = time.monotonic()
        assert run_permission_hook_bridge(_record(), "codebuddy", route_path=disabled,
                                          max_wait_seconds=5) == {}
        assert time.monotonic() - started < 0.1 and stub.paths == []
        assert run_permission_hook_bridge(_record(), "codebuddy",
                                          route_path=tmp_path / "missing-route.json") == {}
        assert stub.paths == []
        if os.name == "posix":
            unsafe = _write_route(tmp_path / "unsafe", stub.port, stub.token, control=True)
            os.chmod(unsafe, 0o644)
            assert run_permission_hook_bridge(_record(), "codebuddy", route_path=unsafe) == {}
            assert stub.paths == []
        enabled = _write_route(tmp_path / "enabled", stub.port, stub.token, control=True)
        for event in ("PreToolUse", "PostToolUse", "Stop"):
            started = time.monotonic()
            assert run_permission_hook_bridge(_record(event=event), "codebuddy",
                                              route_path=enabled) == {}
            assert time.monotonic() - started < 0.1
        assert stub.paths == []
        _feed_stdin(monkeypatch, _record())
        assert run_hook_helper(["--source", "codebuddy", "--route", str(disabled)]) == 0
        assert capsys.readouterr().out.strip() == "{}"
        _feed_stdin(monkeypatch, _record(event="PreToolUse"))
        assert run_hook_helper(["--source", "codebuddy", "--route", str(enabled)]) == 0
        assert capsys.readouterr().out.strip() == "{}" and stub.paths == []


def test_admit_refusal_unreachable_and_slow_server_fail_closed(tmp_path):
    refused = ({"admit_body": {"admitted": False, "decision": "handback",
                               "reason": "no_online_client"}}, 0.1)
    for kwargs, limit in (refused, ({"admit_status": 503}, 0.5)):
        with _gate_server(**kwargs) as stub:
            route = _write_route(tmp_path, stub.port, stub.token)
            started = time.monotonic()
            assert run_permission_hook_bridge(_record(), "codebuddy", route_path=route,
                                              max_wait_seconds=5) == {}
            assert time.monotonic() - started < limit
            assert [p.rsplit("/", 1)[-1] for p in stub.paths] == ["admit"]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    route = _write_route(tmp_path, closed_port, "hook-secret")
    started = time.monotonic()
    assert run_permission_hook_bridge(_record(), "codebuddy", route_path=route,
                                      max_wait_seconds=5) == {}
    assert time.monotonic() - started < 0.5
    with _gate_server(slow_admit=3.0) as stub:
        route = _write_route(tmp_path, stub.port, stub.token)
        started = time.monotonic()
        assert run_permission_hook_bridge(_record(), "codebuddy", route_path=route,
                                          max_wait_seconds=5) == {}
        assert 1.0 <= time.monotonic() - started < 3.0


def test_handback_segments_renew_and_max_wait_resolve(tmp_path):
    route = _write_route(tmp_path, 9, "hook-secret")
    clock, waits, renews, resolves = [0.0], [], [], []

    def post(port, path, bearer, payload, **timings):
        name = path.rsplit("/", 1)[-1]
        if name == "admit":
            return 200, {**BINDING, "admitted": True, "action_id": payload["action"]["action_id"]}
        if name == "renew":
            renews.append(clock[0])
            return 200, {"renewed": True, "launch_id": "test-launch"}
        if name == "resolve":
            resolves.append(payload["reason"])
            return 200, {"resolved": []}
        assert payload["admission_id"] == BINDING["admission_id"] and payload["control_epoch"] == 1
        waits.append(payload["timeout_seconds"])
        clock[0] += float(payload["timeout_seconds"])
        if not renews:
            return 200, {"launch_id": "test-launch", "outcome": "handback", "reason": "timeout"}
        return 200, {"launch_id": "test-launch", "outcome": "decided", "kind": "approve"}

    out = run_permission_hook_bridge(
        _record(), "codebuddy", route_path=route, max_wait_seconds=115, segment_seconds=20,
        renew_interval_seconds=25, http_post=post, getppid=lambda: 100,
        monotonic=lambda: clock[0], install_signals=False)
    assert out == ALLOW and renews == [25.0] and len(waits) == 3 and resolves == []

    scenarios = (("control_disabled", 115, []), ("local_settled", 115, []),
                 ("expired", 115, []), ("timeout", 45, ["hook_timeout"]))
    for reason, max_wait, expected in scenarios:
        clock_n, names, resolved_n = [0.0], [], []

        def scripted(port, path, bearer, payload, _c=clock_n, _n=names, _r=resolved_n,
                     _reason=reason, **timings):
            name = path.rsplit("/", 1)[-1]
            _n.append(name)
            if name == "admit":
                return 200, {**BINDING, "admitted": True, "action_id": payload["action"]["action_id"]}
            if name == "renew":
                return 200, {"renewed": True, "launch_id": "test-launch"}
            if name == "resolve":
                _r.append(payload["reason"])
                return 200, {"resolved": []}
            _c[0] += float(payload["timeout_seconds"])
            return 200, {"launch_id": "test-launch", "outcome": "handback", "reason": _reason}

        assert run_permission_hook_bridge(
            _record(), "codebuddy", route_path=route, max_wait_seconds=max_wait, segment_seconds=20,
            renew_interval_seconds=25, http_post=scripted, getppid=lambda: 100,
            monotonic=lambda: clock_n[0], install_signals=False) == {}
        assert resolved_n == expected


@pytest.mark.skipif(os.name != "posix", reason="SIGTERM semantics require POSIX")
def test_subprocess_sigterm_withdraws_card(tmp_path):
    with _gate_server() as stub:
        route = _write_route(tmp_path, stub.port, stub.token)
        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "desktop_runtime.hook_entry", "--source", "codebuddy",
             "--route", str(route), "--control-wait-sec", "30"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)})
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(_record()))
        proc.stdin.close()
        proc.stdin = None
        assert stub.wait_started.wait(5)
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=2)
        assert time.monotonic() - started < 2
        assert (proc.returncode, out.strip(), err) == (0, "{}", "")
        assert stub.resolves and stub.resolves[-1]["reason"] == "hook_signal"


def test_claude_ppid_change_withdraws_card(tmp_path):
    route = _write_route(tmp_path, 9, "hook-secret")
    paths, resolves, ppids = [], [], iter([1000, 1])

    def post(port, path, bearer, payload, **timings):
        paths.append(path)
        if path.endswith("/admit"):
            return 200, {**BINDING, "admitted": True, "action_id": payload["action"]["action_id"]}
        if path.endswith("/resolve"):
            resolves.append(payload)
            return 200, {"resolved": []}
        raise AssertionError("wait must not run once the parent has changed")

    assert run_permission_hook_bridge(
        _record(), "claude", route_path=route, http_post=post,
        getppid=lambda: next(ppids), install_signals=False) == {}
    assert [p.rsplit("/", 1)[-1] for p in paths] == ["admit", "resolve"]
    assert resolves[0]["reason"] == "parent_exited"


def test_raw_hook_and_event_settlement_withdraw_cards(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_MONITOR_CODEBUDDY_DIR", str(tmp_path / "empty-cb"))
    (tmp_path / "empty-cb").mkdir()
    gate = ApprovalGate(tmp_path / "gate", enabled=True)
    gate.register_client("c1", "p1", "control")
    state_path, mapping_path = tmp_path / "runtime-state.json", tmp_path / "mapping.json"
    state_path.write_text("{}", encoding="utf-8")
    mapping_path.write_text(json.dumps({"workspaces": {}}), encoding="utf-8")
    profiles_root = tmp_path / "profiles"
    profiles_root.mkdir()
    state = SimpleNamespace(collection_enabled=True, active_profile_id="00000000-0000-4000-8000-000000000001",
                            state_path=state_path, mapping_path=mapping_path,
                            profiles_root=profiles_root)
    core = SimpleNamespace(monitoring=True, _board_mirror=None, control_gate=gate,
                           controller=SimpleNamespace(state=state, state_path=state_path))

    async def exercise():
        for event in ("PostToolUse", "PostToolUseFailure", "Stop", "StopFailure", "SessionEnd"):
            record = {**_record(event=event, session=f"sess-{event}"), "tool_use_id": "tool-local"}
            action = build_hook_pending_action(record, "codebuddy")
            assert action is not None and gate.admit_and_register(action)["admitted"] is True
            waiter = asyncio.create_task(gate.wait_for_decision(action["action_id"], timeout_seconds=10))
            await asyncio.sleep(0.02)
            result = await asyncio.to_thread(
                ingest_raw_hook_record, core, {"source": "codebuddy", "record": record})
            assert result["monitoring"] is True and result["accepted"] >= 1
            outcome = await asyncio.wait_for(waiter, timeout=2)
            assert outcome == {"outcome": "handback", "action_id": action["action_id"],
                               "reason": "local_settled"}
            assert gate.project_state_for_device("control")["pending_actions"] == []

    asyncio.run(exercise())
    for event_type in ("tool.finished", "turn.ended", "reply.received"):
        record = {**_record(session=f"evt-{event_type}"), "tool_use_id": "wire-tool"}
        action = build_hook_pending_action(record, "codebuddy")
        assert gate.admit_and_register(action)["admitted"] is True
        removed = core_observe_local_resolution(
            core, [{"event_type": event_type, "payload": {"run_id": action["run_id"],
                  "request_id": alias("request", action["request_id"])}}])
        assert action["action_id"] in removed
        assert gate.project_state_for_device("control")["pending_actions"] == []


def test_hook_timeout_split_codex_trust_hash_and_plans():
    cmd = "agent-monitor-hook --hook-helper 2>/dev/null || printf '{}'"
    disabled = expected_groups("codebuddy", cmd)
    assert len(disabled) == 10
    for group in disabled.values():
        assert group["hooks"][0]["timeout"] == 2
        assert "--control-wait-sec" not in group["hooks"][0]["command"]

    enabled = expected_groups("codebuddy", cmd, control_enabled=True)
    observed = [event for event in enabled if event != PERMISSION]
    assert len(observed) == 9
    for event in observed:
        hook = enabled[event]["hooks"][0]
        assert (hook["timeout"], hook["command"], "--control-wait-sec" in hook["command"]) == (2, cmd, False)
    permission = enabled[PERMISSION]["hooks"][0]
    assert permission["command"] == with_control_wait_arg(cmd) and permission["timeout"] == 120
    assert "--control-wait-sec 115" in permission["command"]

    claude = expected_groups("claude", cmd, control_enabled=True)
    assert len(claude) == 15
    for event, group in claude.items():
        hook = group["hooks"][0]
        assert hook["onFailure"] == "continue"
        if event == PERMISSION:
            assert hook["timeout"] == 120 and "--control-wait-sec 115" in hook["command"]
        else:
            assert hook["timeout"] == 2 and "--control-wait-sec" not in hook["command"]
    claude_off = expected_groups("claude", cmd, control_enabled=False)[PERMISSION]["hooks"][0]
    assert claude_off["timeout"] == 2 and "--control-wait-sec" not in claude_off["command"]

    posix = with_control_wait_arg(cmd)
    assert "--control-wait-sec 115" in posix and posix.endswith(" 2>/dev/null || printf '{}'")
    assert with_control_wait_arg(posix) == posix
    win = hook_command(["agent-monitor-hook", "--hook-helper"], Path("C:/agent-monitor/runtime-state.json"),
                       "claude", "win32", env={"SystemRoot": "C:\\Windows"})
    win_upgraded = with_control_wait_arg(win)
    assert "-EncodedCommand" in win_upgraded and win_upgraded != win
    script = base64.b64decode(win_upgraded.rsplit(" ", 1)[1]).decode("utf-16-le")
    assert "'--control-wait-sec' '115'" in script and "'--hook-helper'" in script

    base = expected_groups("codex", cmd)
    codex_on = expected_groups("codex", cmd, control_enabled=True)
    assert codex_on == base
    for event in base:
        assert base[event]["hooks"][0]["timeout"] == 2
        assert codex_trust_hash(event, codex_on[event]) == codex_trust_hash(event, base[event])
    upgraded_groups = expected_groups("codex", cmd, codex_permission_timeout=120)
    assert upgraded_groups[PERMISSION]["hooks"][0]["timeout"] == 120
    assert all(upgraded_groups[event] == base[event] for event in base if event != PERMISSION)
    upgraded = upgraded_groups[PERMISSION]
    assert codex_trust_hash(PERMISSION, upgraded) == codex_trust_hash(
        PERMISSION, upgrade_codex_permission_group(base[PERMISSION], timeout=120))
    normalized = normalize_codex_handler_for_hash(PERMISSION, upgraded)
    assert normalized["event_name"] == "permission_request"
    assert normalized["hooks"][0]["timeout"] == 120
    assert normalized == normalize_codex_handler_for_hash(
        PERMISSION, upgrade_codex_permission_group(upgraded, timeout=120))

    for name in ("codebuddy", "claude"):
        plan = json.loads(
            (ROOT / "collector" / "install_plan" / f"{name}_hooks_patch_plan.json").read_text("utf-8"))
        assert all(plan[key]["hooks"][0]["timeout"] == 2 for key in ("flat_group", "matcher_group"))
        control = plan["control_permission_group"]["hooks"][0]
        assert control["timeout"] == 120 and "--control-wait-sec 115" in control["command"]
        assert plan["control_timeout_split"] == {"event": PERMISSION, "enabled_timeout": 120,
                                                 "disabled_timeout": 2, "control_wait_sec": 115}
        if name == "claude":
            assert control["onFailure"] == "continue"


def test_core_toggle_control_syncs_owned_claude_and_codebuddy_permission_timeouts_only(tmp_path):
    from desktop_runtime.agent_manager import AgentManager

    home = tmp_path / "home"
    for rel, filename in ((".claude", "settings.json"), (".codebuddy", "settings.json"), (".codex", "hooks.json")):
        d = home / rel
        d.mkdir(parents=True)
        (d / filename).write_text("{}", encoding="utf-8")
    helper = tmp_path / "agent-monitor-hook"
    helper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    helper.chmod(0o755)
    gate = ApprovalGate(tmp_path / "data", enabled=False)
    agents = AgentManager(
        tmp_path / "data", [str(helper)], tmp_path / "state.json",
        home_dir=home, env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        platform="darwin", control_enabled_provider=gate.is_enabled,
    )
    assert agents.enable("claude")["status"] == "connected_idle"
    assert agents.enable("codebuddy")["status"] == "connected_idle"
    assert agents.enable("codex")["status"] in ("connected_idle", "awaiting_trust")
    codex_before = (home / ".codex" / "hooks.json").read_bytes()

    core = SimpleNamespace(
        control_gate=gate, agents=agents, data_dir=tmp_path / "data",
        _ipc_port=None, _hook_bearer=None, controller=None,
        pairings=SimpleNamespace(has_controllable_phone=lambda: False),
    )

    def _perm_timeout(cfg_path):
        doc = json.loads(cfg_path.read_text("utf-8"))
        return doc["hooks"]["PermissionRequest"][0]["hooks"][0]["timeout"]

    assert _perm_timeout(home / ".claude" / "settings.json") == 2
    assert _perm_timeout(home / ".codebuddy" / "settings.json") == 2

    core_toggle_control(core, True)
    assert _perm_timeout(home / ".claude" / "settings.json") == 120
    assert _perm_timeout(home / ".codebuddy" / "settings.json") == 120
    assert agents.check("claude")["status"] == "connected_idle"
    assert agents.check("codebuddy")["status"] == "connected_idle"
    assert (home / ".codex" / "hooks.json").read_bytes() == codex_before

    core_toggle_control(core, False)
    assert _perm_timeout(home / ".claude" / "settings.json") == 2
    assert _perm_timeout(home / ".codebuddy" / "settings.json") == 2
    assert agents.check("claude")["status"] == "connected_idle"
    assert agents.check("codebuddy")["status"] == "connected_idle"
    assert (home / ".codex" / "hooks.json").read_bytes() == codex_before


@pytest.mark.parametrize("bridge", ["python", "dsh"])
@pytest.mark.parametrize("fault", ["none", "missing-state", "stale-state", "stale-admit", "stale-renew", "stale-wait"])
def test_current_launch_claims_decision_between_wait_and_renew(tmp_path, bridge, fault):
    from test_v12_dsh_m1 import _GateServer, _run_driver

    gate = ApprovalGate(tmp_path / "gate", enabled=True)
    gate.register_client("ws", "phone", "control")
    paths, actions, bindings = [], [], []

    def respond(path, body, _index):
        if path == "/ipc/v1/hooks/raw":
            return 200, {"accepted": 1}
        step = path.rsplit("/", 1)[-1]
        paths.append(step)
        if step == "admit":
            action = body["action"]
            ack = gate.admit_and_register(action, bind=body["bind"])
            actions.append(action)
            bindings.append({k: ack[k] for k in ("control_epoch", "admission_id")})
        else:
            if step == "resolve":
                return 200, {}
            binding = {k: body[k] for k in ("control_epoch", "admission_id")}
            assert binding == bindings[0] and (step == "confirm" or bridge == "python" or body.get("bind") is True)
            aid = body["action_id"]
            if step == "confirm":
                ack = {"confirmed": gate.confirm_delivery(aid, body["command_id"], **binding)}
            elif step == "renew":
                ack = gate.renew_action(aid, **binding)
                assert ack == {"renewed": True, "decided": True, "action_id": aid}
            else:
                ack = asyncio.run(gate.wait_for_decision(aid, body["timeout_seconds"], **binding))
                if ack.get("reason") == "timeout":
                    gate.submit_command(dict(kind="approve", command_id="cmd", action_id=aid,
                                             expected_created_at=actions[0]["created_at"]),
                                        phone_id="phone", device_scope="control")
        return 200, {**ack, "launch_id": "previous" if fault == f"stale-{step}" else "test-launch"}

    server = _GateServer(respond)
    try:
        route = _write_route(tmp_path, server.port)
        state = tmp_path / "runtime-state.json"
        if fault == "missing-state":
            state.unlink()
        if fault == "stale-state":
            state.write_text(json.dumps({"core_pid": os.getpid(), "launch_id": "previous"}))
        if bridge == "python":
            outcome = run_permission_hook_bridge(_record(), "claude", route_path=route, segment_seconds=0.05,
                                                 renew_interval_seconds=0.05, max_wait_seconds=2,
                                                 delivery_receipts=(receipts := []))
            for confirm in receipts:
                confirm()
            assert outcome == (ALLOW if fault == "none" else {})
        else:
            scenario = """
const { ctx, listeners } = makeCtx();
mod.apply(ctx, { routePath, waitSegmentSeconds: 0.05, renewIntervalSeconds: 0.05 });
const result = await listeners.get("approval/request")[0]({ sessionId: "session", toolName: "Read" },
  delayedNext({}, { source: "local" }, 500));
await flush();
out(result);
"""
            result = _run_driver(tmp_path, scenario, route, tmp_path / "missing")
            assert result["source"] == ("remote" if fault == "none" else "local")
            if fault == "none":
                assert result["decision"] == "allow"
        expected = {"none": ["admit", "wait", "renew", "wait"], "missing-state": [], "stale-state": [],
                    "stale-admit": ["admit"], "stale-wait": ["admit", "wait"],
                    "stale-renew": ["admit", "wait", "renew"]}
        assert [step for step in paths if step != "resolve"] == expected[fault] + (["confirm"] if fault == "none" else [])
        if fault == "none":
            assert gate.get_command("cmd")["delivered"] == "confirmed"
    finally:
        server.close()


def test_dsh_simultaneous_requests_without_ids_bind_independently(tmp_path):
    from test_v12_dsh_m1 import _GateServer, _run_driver
    from desktop_runtime._core_control_ops import core_observe_raw_hook_settlement

    gate = ApprovalGate(tmp_path / "gate", enabled=True)
    gate.register_client("ws", "phone", "control")

    def respond(path, body, _index):
        if path.endswith("/admit"):
            return 200, gate.admit_and_register(body["action"], bind=body["bind"])
        if path.endswith("/wait"):
            return "block"
        if path.endswith("/resolve"):
            fields = {k: body[k] for k in ("action_id", "request_id", "run_id", "control_epoch", "admission_id")}
            return 200, {"resolved": gate.resolve_locally(**fields, from_hook=True)}
        return 200, {}

    server = _GateServer(respond)
    try:
        route = _write_route(tmp_path, server.port)
        scenario = """
const {ctx, listeners} = makeCtx();
mod.apply(ctx, {routePath});
const approval = listeners.get("approval/request")[0];
const req = {sessionId: "same", toolName: "Read"};
const jobs = [approval(req, delayedNext({}, "local", 180)), approval(req, delayedNext({}, "local", 280))];
out(await Promise.all(jobs)); await flush();
"""
        assert _run_driver(tmp_path, scenario, route, tmp_path / "missing") == ["local", "local"]
        actions = [body["action"] for body in server.bodies("/ipc/v2/hook-gate/admit")]
        assert len(actions) == 2 and actions[0]["action_id"] != actions[1]["action_id"]
        assert all(a["request_id"].startswith("req-") and len(a["request_id"]) == 36 for a in actions)
        assert not gate.project_state_for_device("control")["pending_actions"]
        # Old plugins submit all three selectors without a binding. Their raw
        # settlement event also travels through the V1 outbox after resolution.
        for a in actions:
            gate.admit_and_register(a)
        first, second = actions
        ids = {k: first[k] for k in ("action_id", "run_id", "request_id")}
        assert gate.resolve_locally(**ids, from_hook=True) == [first["action_id"]]
        record = dict(hook_event_name="PostToolUse", session_id="same", request_id=first["request_id"])
        event = {"event_type": "tool.finished", "payload": {"source": "deepseek_harness", "run_id": first["run_id"]}}
        assert core_observe_raw_hook_settlement(SimpleNamespace(control_gate=gate), "dsh", record, [event]) == []
        assert [a["action_id"] for a in gate.project_state_for_device("control")["pending_actions"]] == [second["action_id"]]
        rebound = gate.admit_and_register(first, bind=True)
        assert rebound["admitted"]
        assert core_observe_raw_hook_settlement(SimpleNamespace(control_gate=gate), "dsh", record, [event]) == []
        assert gate.renew_action(first["action_id"], control_epoch=rebound["control_epoch"],
                                 admission_id=rebound["admission_id"])["renewed"]
        assert gate.resolve_locally(action_id=first["action_id"]) == [first["action_id"]]
        assert gate.resolve_locally(run_id=first["run_id"], request_id=first["request_id"]) == []
        assert gate.resolve_locally(run_id=second["run_id"], request_id=second["request_id"]) == [second["action_id"]]
    finally:
        server.close()


def test_dsh_run_id_matches_python_fixed_vectors():
    from collector.redactor import alias

    vectors = {"session-42": "run-6a651e4fdf0e83fed920f17f94b17925",
               "中文会话🌊": "run-dd9e0f927c619789da7946a90b12f0e7",
               'a,"\\\t\x7fz': "run-dce02708819c098ad56bfdf962a55d0f"}
    code = """import {aliasId} from './collector/dsh_plugin/index.mjs';
const ids = JSON.parse(process.argv[1]);
console.log(JSON.stringify(ids.map(sid => aliasId("run", "deepseek_harness", sid))));"""
    result = subprocess.run(["node", "--input-type=module", "-e", code, json.dumps(list(vectors))],
                            cwd=ROOT, text=True, check=True, capture_output=True)
    assert json.loads(result.stdout) == list(vectors.values()) == [alias("run", "deepseek_harness", s) for s in vectors]
