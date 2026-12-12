"""Regression tests for v1.3.5 Step 2: F01 Antigravity semantic disable, runtime opt-out gates, and Candidate B."""
from __future__ import annotations

import asyncio
from dataclasses import asdict
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from collector.outbox import Outbox, profile_outbox_path
from desktop_runtime import _agent_antigravity_ops as agy_ops
from desktop_runtime import hook_entry
from desktop_runtime._agent_antigravity_ops import antigravity_plugin_dir
from desktop_runtime._agent_hooks import hook_command
from desktop_runtime._agent_opt_out import is_agent_opted_out, opt_out_sentinel_path, set_agent_opt_out
from desktop_runtime._control_hook_bridge import run_permission_hook_bridge
from desktop_runtime._core_ipc import create_ipc_app
from desktop_runtime._hook_ipc_fallback import deliver_hook_via_ipc
from desktop_runtime._quota_settings import _make_dsh_passive_callbacks
from desktop_runtime._route_config import write_route_config
from desktop_runtime.agent_manager import AgentManager
from desktop_runtime.control_gate import ApprovalGate
from desktop_runtime.core import DesktopCore
from desktop_runtime.diagnostics import VERSION
from desktop_runtime.lan_server import LanRuntime
from desktop_runtime.pairing_store import PairingStore
from desktop_runtime.profiles import RuntimeState, core_lease_path
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.locks import ProcessLock
from relay.store import EventStore
from relay.stream import Relay
from shared.protocol.control import utc_now_iso

_WORKTREE_ROOT = Path(__file__).resolve().parents[1]


def _make_stub_helper(root: Path) -> Path:
    helper = root / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text("#!/bin/sh\nprintf '{}\\n'\n", encoding="utf-8")
    if os.name != "nt":
        helper.chmod(0o755)
    return helper


def _action(action_id: str, *, source: str = "deepseek_harness", kind: str = "approval", now: float | None = None) -> dict:
    import time
    base = time.time() if now is None else now
    return {
        "action_id": action_id, "run_id": f"run-{action_id}", "source": source, "action_kind": kind,
        "title": f"Action {action_id}", "created_at": utc_now_iso(base), "expires_at": utc_now_iso(base + 60.0),
        "request_id": f"req-{action_id}", "allowed_kinds": ["approve", "deny"] if kind == "approval" else ["reply"],
        "can_fallback_local": True,
    }


@pytest.fixture
def isolated_agy_lock(tmp_path: Path, monkeypatch):
    lock_file = tmp_path / "isolated-agy-plugin.lock"
    monkeypatch.setattr(agy_ops, "_antigravity_mutation_lock_path", lambda: lock_file)
    return lock_file


def test_f01_compact_reformatted_hooks_disable_removes_plugin_and_blocks_real_helper(
    tmp_path: Path, isolated_agy_lock,
) -> None:
    home, data = tmp_path / "home", tmp_path / "data"
    (home / ".gemini" / "antigravity").mkdir(parents=True)
    data.mkdir(mode=0o700)
    state_path, mapping = data / "runtime-state.json", data / "mapping.json"
    atomic_write(mapping, "{}")
    profile_id = str(uuid4())
    state = RuntimeState(1, True, profile_id, 1, str(uuid4()), os.getpid(), str(mapping), str(data / "profiles"))
    atomic_write(state_path, json.dumps(asdict(state)))
    env = {"HOME": str(home), "PATH": "", "AGENT_MONITOR_AGY_NATIVE_PLUGIN": "1"}
    mgr = AgentManager(
        data, [sys.executable, "-m", "desktop_runtime.hook_entry"], state_path,
        home_dir=home, platform="darwin", env=env, last_signal=lambda _: (None, False),
    )
    queue_path = profile_outbox_path(state.profiles_root, profile_id)
    queue_path.parent.mkdir(parents=True, mode=0o700)

    with ProcessLock(core_lease_path(state_path, state)):
        enabled = mgr.enable("antigravity")
        assert enabled["status"] == "connected_idle" and enabled["opted_out"] is False
        plug_dir = antigravity_plugin_dir(home, env)
        hooks_path, plug_path = plug_dir / "hooks.json", plug_dir / "plugin.json"
        doc = json.loads(hooks_path.read_text(encoding="utf-8"))
        command = doc["agent_monitor_desktop"]["SessionStart"][0]["command"]

        # Reformat to compact JSON (changing raw bytes while keeping identical parsed document).
        atomic_write(hooks_path, json.dumps(doc, separators=(",", ":")))
        assert mgr.check("antigravity")["status"] == "error"

        disabled = mgr.disable("antigravity")
        assert disabled["status"] == "not_enabled" and disabled["opted_out"] is True
        assert not hooks_path.exists() and not plug_path.exists() and not plug_dir.exists()
        assert "antigravity" not in json.loads(mgr.manifest.read_text(encoding="utf-8"))["agents"]
        assert mgr.check("antigravity")["status"] == "not_enabled"

        # Even if an already-running host invokes the cached command, opt-out blocks delivery.
        proc = subprocess.run(
            ["/bin/sh", "-c", command],
            input=json.dumps({"hookEventName": "SessionStart", "conversationId": "conv-after-disable",
                              "cwd": str(tmp_path / "proj")}),
            text=True, capture_output=True, timeout=8, cwd=_WORKTREE_ROOT,
            env={**os.environ, "PYTHONPATH": str(_WORKTREE_ROOT)},
        )
        assert proc.returncode == 0 and proc.stdout.strip() == "{}"
        with Outbox(queue_path, producer_id="desktop-collector") as queue:
            assert queue.peek() is None


def test_f01_mixed_handlers_surgical_strip_and_corrupt_or_missing_manifest_recovery(
    tmp_path: Path, isolated_agy_lock,
) -> None:
    home = tmp_path / "home"
    (home / ".gemini" / "antigravity").mkdir(parents=True)
    env = {"HOME": str(home), "PATH": "", "AGENT_MONITOR_AGY_NATIVE_PLUGIN": "1"}

    def make_mgr(name: str) -> AgentManager:
        root = tmp_path / name
        return AgentManager(root / "data", _make_stub_helper(root), root / "state.json",
                            home_dir=home, platform="darwin", env=env, last_signal=lambda _: (None, False))

    first, second = make_mgr("first"), make_mgr("second")
    assert first.enable("antigravity")["status"] == "connected_idle"
    plug_dir = antigravity_plugin_dir(home, env)
    hooks_path, plug_path = plug_dir / "hooks.json", plug_dir / "plugin.json"

    # Inject a second instance handler and a custom user handler into hooks.json.
    cmd1 = hook_command(first.helper, first.state_file, "antigravity", "darwin")
    cmd2 = hook_command(second.helper, second.state_file, "antigravity", "darwin")
    own = {"type": "command", "command": cmd1, "timeout": 2}
    foreign = {"type": "command", "command": cmd2, "timeout": 2}
    user_h = {"type": "command", "command": "/usr/local/bin/user-hook", "timeout": 2}
    atomic_write(hooks_path, json.dumps({
        "agent_monitor_desktop": {
            "enabled": True,
            "SessionStart": [own],
            "Stop": [own, foreign],
            "PostToolUse": [{"matcher": "*", "hooks": [own, foreign, user_h]}],
        },
    }))

    assert first.disable("antigravity")["status"] == "not_enabled"
    after_first = json.loads(hooks_path.read_text(encoding="utf-8"))
    assert "SessionStart" not in after_first["agent_monitor_desktop"]
    assert after_first["agent_monitor_desktop"]["Stop"] == [foreign]
    assert after_first["agent_monitor_desktop"]["PostToolUse"] == [{"matcher": "*", "hooks": [foreign, user_h]}]
    assert plug_path.is_file()

    # Corrupt manifest recovery for `second` must tag `mode="native_plugin"` and clean `second` handlers.
    second.manifest.write_text("{corrupt-manifest", encoding="utf-8")
    chk_corrupt = second.check("antigravity")
    assert chk_corrupt["status"] == "error" and chk_corrupt["can_disable"] and chk_corrupt["can_repair"]
    salvaged, is_corrupt = second._load_journal()
    assert is_corrupt and salvaged["agents"]["antigravity"]["mode"] == "native_plugin"
    assert salvaged["agents"]["antigravity"]["path"] == str(hooks_path)

    assert second.disable("antigravity")["status"] == "not_enabled"
    after_second = json.loads(hooks_path.read_text(encoding="utf-8"))
    assert after_second == {"agent_monitor_desktop": {"enabled": True, "PostToolUse": [{"matcher": "*", "hooks": [user_h]}]}}

    # Complete manifest loss (`record is None`) with only first's live hooks on disk still detects & cleans.
    hooks_path.unlink()
    plug_path.unlink()
    assert first.enable("antigravity")["status"] == "connected_idle"
    first.manifest.unlink()
    chk_missing = first.check("antigravity")
    assert chk_missing["status"] == "error" and chk_missing["can_disable"] and chk_missing["can_repair"]
    assert first.disable("antigravity")["status"] == "not_enabled"
    assert not hooks_path.exists() and not plug_path.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_f01_corrupt_json_and_live_symlink_report_conflict_preserving_ownership(
    tmp_path: Path, isolated_agy_lock,
) -> None:
    home = tmp_path / "home"
    (home / ".gemini" / "antigravity").mkdir(parents=True)
    env = {"HOME": str(home), "PATH": "", "AGENT_MONITOR_AGY_NATIVE_PLUGIN": "1"}

    def make_mgr(name: str) -> AgentManager:
        root = tmp_path / name
        return AgentManager(root / "data", _make_stub_helper(root), root / "state.json",
                            home_dir=home, platform="darwin", env=env, last_signal=lambda _: (None, False))

    first, unowned = make_mgr("first"), make_mgr("unowned")
    assert first.enable("antigravity")["status"] == "connected_idle"
    plug_dir = antigravity_plugin_dir(home, env)
    hooks_path = plug_dir / "hooks.json"
    live_bytes = hooks_path.read_bytes()

    # 1. Corrupt JSON while owned -> Disable reports error, retains ownership, does NOT set opt_out.
    hooks_path.write_bytes(b"{broken-json")
    err_res = first.disable("antigravity")
    assert err_res["status"] == "error" and err_res["can_disable"] is True
    assert "antigravity" in json.loads(first.manifest.read_text(encoding="utf-8"))["agents"]
    assert is_agent_opted_out(first.data_dir, "antigravity") is False

    # 2. Live symlink pointing to real file containing first's hooks -> conflict & retain ownership.
    ext_own = tmp_path / "external-own-hooks.json"
    ext_own.write_bytes(live_bytes)
    hooks_path.unlink()
    hooks_path.symlink_to(ext_own)
    sym_err = first.disable("antigravity")
    assert sym_err["status"] == "error" and sym_err["can_disable"] is True
    assert ext_own.read_bytes() == live_bytes
    assert "antigravity" in json.loads(first.manifest.read_text(encoding="utf-8"))["agents"]

    # 3. Unowned instance encountering a foreign symlink must NOT raise HookConflict.
    ext_foreign = tmp_path / "external-foreign.json"
    ext_foreign.write_text('{"foreign_plugin": true}', encoding="utf-8")
    hooks_path.unlink()
    hooks_path.symlink_to(ext_foreign)
    unowned_res = unowned.disable("antigravity")
    assert unowned_res["status"] == "not_enabled"
    assert hooks_path.is_symlink() and ext_foreign.is_file()


def test_orphan_opt_out_sentinel_auto_healed_on_owned_check_and_idempotent_enable(
    tmp_path: Path, isolated_agy_lock,
) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    (home / ".gemini" / "antigravity").mkdir(parents=True)
    (home / ".codebuddy").mkdir(parents=True)
    (home / ".codebuddy" / "settings.json").write_text("{}", encoding="utf-8")
    env = {"HOME": str(home), "PATH": "", "AGENT_MONITOR_AGY_NATIVE_PLUGIN": "1"}
    mgr = AgentManager(tmp_path / "data", _make_stub_helper(tmp_path), tmp_path / "state.json",
                       home_dir=home, platform="darwin", env=env, last_signal=lambda _: (None, False))

    assert mgr.enable("claude")["status"] == "connected_idle"
    assert mgr.enable("antigravity")["status"] == "connected_idle"
    assert mgr.disable("cbc")["status"] == "not_enabled"
    assert is_agent_opted_out(mgr.data_dir, "codebuddy") is True

    # Simulate legacy orphan `.off` sentinels left on already-connected agents.
    set_agent_opt_out(mgr.data_dir, "claude", True)
    set_agent_opt_out(mgr.data_dir, "antigravity", True)
    assert opt_out_sentinel_path(mgr.data_dir, "claude").is_file()

    # Idempotent `enable()` on already-owned drift-free JSON agent must clear the orphan sentinel.
    re_en = mgr.enable("claude")
    assert re_en["status"] == "connected_idle" and re_en["opted_out"] is False
    assert not is_agent_opted_out(mgr.data_dir, "claude")

    # `check()` / `detect_all()` on valid owned connected agents also heals orphan sentinels,
    # while preserving legitimate opt-out on disabled `codebuddy`.
    set_agent_opt_out(mgr.data_dir, "claude", True)
    set_agent_opt_out(mgr.data_dir, "antigravity", True)
    by_id = {item["id"]: item for item in mgr.detect_all()}
    assert by_id["claude"]["status"] == "connected_idle" and by_id["claude"]["opted_out"] is False
    assert by_id["antigravity"]["status"] == "connected_idle" and by_id["antigravity"]["opted_out"] is False
    assert not is_agent_opted_out(mgr.data_dir, "claude") and not is_agent_opted_out(mgr.data_dir, "antigravity")
    assert by_id["codebuddy"]["status"] == "not_enabled" and by_id["codebuddy"]["opted_out"] is True
    assert is_agent_opted_out(mgr.data_dir, "codebuddy") is True


def test_all_runtime_entries_enforce_per_agent_opt_out(tmp_path: Path, monkeypatch, capsys) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(mode=0o700)
    mapping = data_dir / "mapping.json"
    atomic_write(mapping, "{}")
    state_path = data_dir / "runtime-state.json"
    profile_id, launch_id = str(uuid4()), str(uuid4())
    state = RuntimeState(1, True, profile_id, 1, launch_id, os.getpid(), str(mapping), str(data_dir / "profiles"))
    atomic_write(state_path, json.dumps(asdict(state)))
    queue_path = profile_outbox_path(state.profiles_root, profile_id)
    queue_path.parent.mkdir(parents=True, mode=0o700)

    gate = ApprovalGate(data_dir / "gate", enabled=True)
    gate.register_client("ws-1", "phone-1", "control")
    fake_core = SimpleNamespace(
        data_dir=data_dir,
        monitoring=True,
        selected=SimpleNamespace(mode="lan", profile_id=profile_id),
        settings={"lan_profile_id": profile_id},
        controller=SimpleNamespace(state=state, state_path=state_path),
        control_gate=gate,
        _board_mirror=None,
        shutdown_requested=asyncio.Event(),
        gate=asyncio.Lock(),
    )
    ipc_app = create_ipc_app(fake_core, 18765, "gui-secret", hook_bearer="hook-secret")
    client = TestClient(ipc_app)
    headers = {"Host": "127.0.0.1:18765", "Authorization": "Bearer hook-secret"}
    route_path = write_route_config(
        data_dir, ipc_port=18765, ipc_bearer="hook-secret", state_path=state_path,
        version=VERSION, launch_id=launch_id, control_enabled=True,
    )

    with ProcessLock(core_lease_path(state_path, state)):
        # 1. Opt out `cbc` -> `codebuddy`: direct hook_entry, deliver_hook_via_ipc, and permission bridge drop cleanly.
        set_agent_opt_out(data_dir, "cbc", True)
        cb_rec = {"hook_event_name": "PermissionRequest", "session_id": "cb-s1", "tool_name": "Bash"}
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(cb_rec).encode("utf-8"))))
        assert hook_entry.run_hook_helper(["--source", "cbc", "--state", str(state_path)]) == 0
        assert capsys.readouterr().out.strip() == "{}"
        assert deliver_hook_via_ipc(cb_rec, "cbc", state_path, route_path=route_path) is True
        assert run_permission_hook_bridge(cb_rec, "cbc", state_path=state_path, route_path=route_path) == {}

        # 2. Sandbox `/ipc/v1/hooks/ingest` acknowledges opted-out events (no HTTP 503) without enqueuing them.
        with Outbox(":memory:", producer_id="desktop-collector") as tmp_q:
            from collector.hook_cli import observe_record
            from collector.redactor import Redactor
            observe_record({"hook_event_name": "SessionStart", "session_id": "cb-s2"}, "cbc", Redactor({}), tmp_q)
            ev = json.loads(tmp_q.db.execute("SELECT body FROM queue").fetchone()[0])
        resp_ingest = client.post("/ipc/v1/hooks/ingest", headers=headers, json={
            "profile_id": profile_id, "generation": 1, "launch_id": launch_id, "events": [ev],
        })
        assert resp_ingest.status_code == 200 and resp_ingest.json()["accepted"] == 1
        with Outbox(queue_path, producer_id="desktop-collector") as q:
            assert q.peek() is None

        # 3. Opt out `deepseek_harness`: `/ipc/v1/hooks/raw`, `/ipc/v2/hook-gate/admit`, and `_quota_settings` cache bypass.
        manifest_path = data_dir / "managed-hooks.json"
        atomic_write(manifest_path, json.dumps({"agents": {"deepseek_harness": {"path": "/tmp/dsh"}}}))
        is_dsh_enabled, _, _ = _make_dsh_passive_callbacks(SimpleNamespace(outbox=None), data_dir)
        assert is_dsh_enabled() is True  # primes mtime cache

        set_agent_opt_out(data_dir, "deepseek_harness", True)
        assert is_dsh_enabled() is False  # penetrates mtime cache immediately

        resp_raw = client.post("/ipc/v1/hooks/raw", headers=headers, json={
            "source": "dsh", "record": {"hook_event_name": "SessionStart", "session_id": "dsh-1"},
        })
        assert resp_raw.status_code == 200 and resp_raw.json()["accepted"] == 0
        with Outbox(queue_path, producer_id="desktop-collector") as q:
            assert q.peek() is None

        dsh_action = _action("dsh-act-1", source="deepseek_harness")
        resp_admit = client.post("/ipc/v2/hook-gate/admit", headers=headers, json={"action": dsh_action, "bind": True})
        assert resp_admit.status_code == 200
        assert resp_admit.json()["admitted"] is False and resp_admit.json()["reason"] == "agent_opted_out"

        # Re-enabling clears opt-out and admits normally.
        set_agent_opt_out(data_dir, "deepseek_harness", False)
        assert is_dsh_enabled() is True
        resp_admit_ok = client.post("/ipc/v2/hook-gate/admit", headers=headers, json={"action": dsh_action, "bind": True})
        assert resp_admit_ok.status_code == 200 and resp_admit_ok.json()["admitted"] is True

        # 4. Cross-step integration: `/ipc/v1/hooks/ingest` accepts `hook_host_leases` over HTTP when enabled,
        #    and drops both events and `hook_host_leases` when `codex` is opted out.
        from collector._win_codex_liveness import load_host_leases
        with Outbox(":memory:", producer_id="desktop-collector") as cx_q:
            from collector.hook_cli import observe_record
            from collector.redactor import Redactor
            observe_record({"hook_event_name": "UserPromptSubmit", "session_id": "cx-1"}, "codex_cli", Redactor({}), cx_q)
            cx_ev = json.loads(cx_q.db.execute("SELECT body FROM queue").fetchone()[0])
        cx_run = cx_ev["payload"]["run_id"]
        set_agent_opt_out(data_dir, "codex", True)
        r_opt = client.post("/ipc/v1/hooks/ingest", headers=headers, json={
            "profile_id": profile_id, "generation": 1, "launch_id": launch_id,
            "events": [cx_ev], "hook_host_leases": {cx_run: [4242, "133700000000000000"]},
        })
        assert r_opt.status_code == 200 and r_opt.json()["accepted"] == 1
        with Outbox(queue_path, producer_id="desktop-collector") as q:
            assert q.peek() is None and load_host_leases(q.db) == {}
        set_agent_opt_out(data_dir, "codex", False)
        r_live = client.post("/ipc/v1/hooks/ingest", headers=headers, json={
            "profile_id": profile_id, "generation": 1, "launch_id": launch_id,
            "events": [cx_ev], "hook_host_leases": {cx_run: [4242, "133700000000000000"]},
        })
        assert r_live.status_code == 200 and r_live.json()["accepted"] == 1
        with Outbox(queue_path, producer_id="desktop-collector") as q:
            assert load_host_leases(q.db) == {cx_run: (4242, "133700000000000000")}


def test_candidate_b_revoke_and_scope_downgrade_handback_unclaimed_preserving_claimed(tmp_path: Path) -> None:
    gate = ApprovalGate(tmp_path / "gate", enabled=True)
    gate.register_client("c1", "phone-1", "control")
    gate.register_client("c2", "phone-2", "control")

    async def exercise_gate():
        # 1. Scope downgrade: `control` -> `answer_only` drops unclaimed `approve` but keeps unclaimed `reply`.
        a_app = _action("a-approve", kind="approval")
        a_rep = _action("a-reply", kind="question")
        b_app = gate.admit_and_register(a_app, bind=True)
        b_rep = gate.admit_and_register(a_rep, bind=True)
        gate.submit_command({"command_id": "cmd-a1", "action_id": "a-approve", "kind": "approve",
                             "expected_created_at": a_app["created_at"]}, phone_id="phone-1", device_scope="control")
        gate.submit_command({"command_id": "cmd-a2", "action_id": "a-reply", "kind": "reply", "answer_text": "yes",
                             "expected_created_at": a_rep["created_at"]}, phone_id="phone-1", device_scope="control")

        gate.update_phone_scope("phone-1", "answer_only")
        out_app = await gate.wait_for_decision("a-approve", control_epoch=b_app["control_epoch"], admission_id=b_app["admission_id"])
        assert out_app["outcome"] == "handback" and out_app["reason"] == "scope_downgraded"
        out_rep = await gate.wait_for_decision("a-reply", control_epoch=b_rep["control_epoch"], admission_id=b_rep["admission_id"])
        assert out_rep["outcome"] == "decided" and out_rep["kind"] == "reply"

        # 2. Revocation: unclaimed `decided` from phone-1 is handed back; already-`claimed` from phone-1 and
        #    unclaimed `decided` from phone-2 remain intact.
        gate.update_phone_scope("phone-1", "control")
        act_unclaimed = _action("unclaimed")
        act_claimed = _action("claimed")
        act_other = _action("other-phone")
        u_adm = gate.admit_and_register(act_unclaimed, bind=True)
        c_adm = gate.admit_and_register(act_claimed, bind=True)
        o_adm = gate.admit_and_register(act_other, bind=True)

        gate.submit_command({"command_id": "cmd-u", "action_id": "unclaimed", "kind": "approve",
                             "expected_created_at": act_unclaimed["created_at"]}, phone_id="phone-1", device_scope="control")
        gate.submit_command({"command_id": "cmd-c", "action_id": "claimed", "kind": "approve",
                             "expected_created_at": act_claimed["created_at"]}, phone_id="phone-1", device_scope="control")
        gate.submit_command({"command_id": "cmd-o", "action_id": "other-phone", "kind": "approve",
                             "expected_created_at": act_other["created_at"]}, phone_id="phone-2", device_scope="control")

        # Host claims `act_claimed` BEFORE phone-1 is revoked.
        claimed_res = await gate.wait_for_decision("claimed", control_epoch=c_adm["control_epoch"], admission_id=c_adm["admission_id"])
        assert claimed_res["outcome"] == "decided"

        removed = gate.revoke_phone("phone-1")
        assert removed == ["unclaimed"]

        unclaimed_res = await gate.wait_for_decision("unclaimed", control_epoch=u_adm["control_epoch"], admission_id=u_adm["admission_id"])
        assert unclaimed_res["outcome"] == "handback" and unclaimed_res["reason"] == "device_revoked"
        assert gate.get_command("cmd-u")["status"] == "unknown"

        # Already-claimed decision from phone-1 still confirms cleanly to `applied` / `confirmed`.
        assert gate.confirm_delivery("claimed", "cmd-c", control_epoch=c_adm["control_epoch"], admission_id=c_adm["admission_id"]) is True
        cmd_c = gate.get_command("cmd-c")
        assert cmd_c["status"] == "applied" and cmd_c["delivered"] == "confirmed"

        # Phone-2's unclaimed decision is untouched.
        other_res = await gate.wait_for_decision("other-phone", control_epoch=o_adm["control_epoch"], admission_id=o_adm["admission_id"])
        assert other_res["outcome"] == "decided" and other_res["kind"] == "approve"

    asyncio.run(exercise_gate())


def test_candidate_b_online_lan_and_offline_core_revoke_both_handback_unclaimed(tmp_path: Path) -> None:
    async def exercise_paths():
        # Path 1: Online `LanRuntime.revoke_phone`
        online_dev_id = str(uuid4())
        pairings_on = PairingStore(tmp_path / "online-pairings.sqlite", device_id=online_dev_id)
        offer_on = pairings_on.create_offer(initial_scope="control")
        cred_on = pairings_on._consume_offer(offer_on.secret, "Phone Online", device_id=online_dev_id)
        gate_on = ApprovalGate(tmp_path / "gate-on", enabled=True)
        gate_on.register_client("ws-on", cred_on.phone_id, "control")
        store_on = EventStore(":memory:")
        relay_on = Relay(store_on, normal_seconds=60.0, stale_seconds=90)
        try:
            lan_rt = LanRuntime(relay_on, pairings_on, control_gate=gate_on)
            act1 = _action("online-act")
            adm1 = gate_on.admit_and_register(act1, bind=True)
            gate_on.submit_command({"command_id": "cmd-on", "action_id": "online-act", "kind": "approve",
                                    "expected_created_at": act1["created_at"]}, phone_id=cred_on.phone_id, device_scope="control")
            await lan_rt.revoke_phone(cred_on.phone_id)
            out1 = await gate_on.wait_for_decision("online-act", control_epoch=adm1["control_epoch"], admission_id=adm1["admission_id"])
            assert out1["outcome"] == "handback" and out1["reason"] == "device_revoked"
        finally:
            await relay_on.close()
            store_on.close()

        # Path 2: Offline `DesktopCore.revoke_phone` (`lan_running == False`)
        core_dir = tmp_path / "core-data"
        core_dir.mkdir(mode=0o700)
        core = DesktopCore(
            core_dir, helper_executable=_make_stub_helper(tmp_path),
            home_dir=tmp_path / "core-home", env={"HOME": str(tmp_path / "core-home"), "PATH": ""},
            advertise=False,
        )
        core._initialize()
        try:
            offer_off = core.pairings.create_offer(initial_scope="control")
            cred_off = core.pairings._consume_offer(offer_off.secret, "Phone Offline", device_id=core.identity.device_id)
            core.control_gate.set_enabled(True)
            act2 = _action("offline-act")
            adm2 = core.control_gate.admit_and_register(act2, has_online_client=True, bind=True)
            core.control_gate.submit_command(
                {"command_id": "cmd-off", "action_id": "offline-act", "kind": "approve",
                 "expected_created_at": act2["created_at"]},
                phone_id=cred_off.phone_id, device_scope="control",
            )
            assert not core.lan_running
            res = await core.revoke_phone(cred_off.phone_id)
            assert res == {"revoked": True, "disconnected_streams": 0}
            out2 = await core.control_gate.wait_for_decision(
                "offline-act", control_epoch=adm2["control_epoch"], admission_id=adm2["admission_id"],
            )
            assert out2["outcome"] == "handback" and out2["reason"] == "device_revoked"
        finally:
            await core.controller.stop()

    asyncio.run(exercise_paths())
