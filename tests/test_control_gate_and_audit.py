"""Durable audit, crash-safe command accounting, and real DesktopCore control-v2 integration."""

import asyncio
import json
import os
import sqlite3
import ssl
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from desktop_runtime import control_audit
from desktop_runtime.control_audit import AuditUnavailableError, ControlAuditLog
from desktop_runtime.control_dispatch import ControlCommandStore
from desktop_runtime.control_gate import ApprovalGate, ControlGateError
from desktop_runtime.pairing_store import PairingStore
from shared.protocol.control import parse_utc_timestamp, utc_now_iso

SECRETS = (
    "Bearer topsecret999",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig123",
    "amv_secretTokenValue123456",
    "sk-liveSecretKey999999",
    "api_key=mysecretvalue",
)


def _action(action_id, *, created_at=None, expires_at=None):
    return {
        "action_id": action_id, "run_id": f"run-{action_id}", "source": "claude_code",
        "action_kind": "approval", "title": "Pending approval",
        "created_at": created_at or utc_now_iso(),
        "expires_at": expires_at or utc_now_iso(time.time() + 120),
    }


def _paired(store, scope):
    offer = store.create_offer(initial_scope=scope)
    return store.redeem_offer(offer.secret, "Test Phone", "127.0.0.1", device_id=store.device_id)


def _auth(cred):
    return {"Authorization": f"Bearer {cred.viewer_token}"}


def _boom(fd):
    raise OSError("simulated fsync failure")


def test_audit_fsync_per_record_and_recent_order(tmp_path, monkeypatch):
    synced = []
    monkeypatch.setattr(control_audit.os, "fsync", lambda fd: synced.append(fd))
    log = ControlAuditLog(tmp_path / "audit")
    log.append_pending(command_id="cmd-1", action_id="act-1", phone_id="phone-1", kind="approve", scope="control")
    log.append_outcome("aud_1", status="applied", delivered="confirmed", command_id="cmd-1")
    assert len(synced) == 2
    for name in ("first", "second", "third"):
        log.append_event("marker", name=name)
    recent = log.read_recent(limit=10)
    assert [entry["name"] for entry in recent[:3]] == ["third", "second", "first"]


def test_audit_redacts_credentials_on_disk(tmp_path):
    log = ControlAuditLog(tmp_path)
    log.append_pending(
        command_id="cmd-secret", action_id="act-secret", phone_id="phone-secret", kind="reply", scope="control",
        title=SECRETS[0], summary=SECRETS[1], detail=" | ".join(SECRETS),
    )
    raw = (tmp_path / "control-audit.jsonl").read_text(encoding="utf-8")
    for secret in SECRETS:
        assert secret not in raw
    assert json.loads(raw)["title"] == "Question response"


def test_audit_rotation_caps_archives_and_permissions(tmp_path):
    root = tmp_path / "rotation"
    log = ControlAuditLog(root, max_entries=3, max_archives=2)
    for index in range(10):
        log.append_event("marker", seq=index)
    archives = [
        path for path in root.iterdir()
        if path != log.path and path.name.startswith("control-audit.") and path.name.endswith(".jsonl")
    ]
    assert len(archives) <= 2
    assert log.path.exists()
    if os.name == "posix":
        assert stat.S_IMODE(log.path.stat().st_mode) == 0o600
        for archive in archives:
            assert stat.S_IMODE(archive.stat().st_mode) == 0o600


def test_audit_rejects_unsafe_paths(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    if os.name == "posix":
        os.chmod(root, 0o700)
        target = tmp_path / "outside.jsonl"
        target.write_text("{}", encoding="utf-8")
        os.symlink(target, root / "control-audit.jsonl")
        with pytest.raises(AuditUnavailableError):
            ControlAuditLog(root)
        (root / "control-audit.jsonl").unlink()
        (root / "control-audit.jsonl").write_text("{}", encoding="utf-8")
        os.chmod(root / "control-audit.jsonl", 0o644)
        with pytest.raises(AuditUnavailableError):
            ControlAuditLog(root)
        (root / "control-audit.jsonl").unlink()

    log = ControlAuditLog(root)
    monkeypatch.setattr(control_audit.os, "fsync", _boom)
    with pytest.raises(AuditUnavailableError):
        log.append_event("probe")


def test_audit_unavailable_refuses_action_without_record(tmp_path, monkeypatch):
    gate = ApprovalGate(tmp_path / "gate", enabled=True)
    gate.register_client("client-1", "phone-1", "control")
    action = _action("act-1")
    assert gate.admit_and_register(action)["admitted"] is True

    monkeypatch.setattr(control_audit.os, "fsync", _boom)
    direct = {"command_id": "cmd-direct", "action_id": "act-1", "kind": "approve",
              "expected_created_at": action["created_at"]}
    with pytest.raises(ControlGateError) as refused:
        gate.submit_command(direct, phone_id="phone-1", device_scope="control")
    assert (refused.value.status_code, refused.value.error_code) == (503, "AUDIT_UNAVAILABLE")
    assert gate.get_command("cmd-direct") is None
    pending = [item["action_id"] for item in gate.project_state_for_device("control")["pending_actions"]]
    assert pending == ["act-1"]

    from desktop_runtime.lan_server import create_lan_app
    store = PairingStore(tmp_path / "pairings.sqlite", device_id=str(uuid4()))
    cred = _paired(store, "control")
    with TestClient(create_lan_app(tmp_path / "relay.sqlite", store, control_gate=gate)) as client:
        result = client.post("/api/v2/control/commands", json={**direct, "command_id": "cmd-lan"},
                             headers=_auth(cred))
        assert result.status_code == 503 and result.json()["error"] == "AUDIT_UNAVAILABLE"
        state = client.get("/api/v2/control/state", headers=_auth(cred)).json()
        assert [item["action_id"] for item in state["pending_actions"]] == ["act-1"]


def test_concurrent_same_action_yields_one_winner(tmp_path):
    gate = ApprovalGate(tmp_path / "gate", enabled=True)
    gate.register_client("client-1", "phone-1", "control")
    action = _action("act-1")
    assert gate.admit_and_register(action)["admitted"] is True

    def submit(index):
        payload = {"command_id": f"cmd-{index}", "action_id": "act-1", "kind": "approve",
                   "expected_created_at": action["created_at"]}
        try:
            return "applied", gate.submit_command(payload, phone_id="phone-1", device_scope="control")
        except ControlGateError as exc:
            return "error", exc

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(submit, range(10)))
    winners = [value for tag, value in results if tag == "applied"]
    errors = [value for tag, value in results if tag == "error"]
    assert len(winners) == 1 and len(errors) == 9
    assert (winners[0]["status"], winners[0]["delivered"]) == ("dispatching", "none")
    for error in errors:
        assert (error.status_code, error.error_code) == (409, "ALREADY_RESOLVED")
        assert (error.command["status"], error.command["delivered"]) == ("already_resolved", "none")


def test_idempotent_replay_and_stale_pin(tmp_path):
    gate = ApprovalGate(tmp_path / "gate", enabled=True)
    gate.register_client("client-1", "phone-1", "control")
    action = _action("act-1")
    assert gate.admit_and_register(action)["admitted"] is True
    payload = {"command_id": "cmd-1", "action_id": "act-1", "kind": "approve",
               "expected_created_at": action["created_at"]}
    first = gate.submit_command(payload, phone_id="phone-1", device_scope="control")
    assert (first["status"], first["delivered"]) == ("dispatching", "none")
    assert gate.submit_command(dict(payload), phone_id="phone-1", device_scope="control") == first

    with pytest.raises(ControlGateError) as conflict:
        gate.submit_command(dict(payload), phone_id="phone-2", device_scope="control")
    assert (conflict.value.status_code, conflict.value.error_code) == (409, "COMMAND_ID_CONFLICT")

    second = _action("act-2")
    assert gate.admit_and_register(second)["admitted"] is True
    stale = {"command_id": "cmd-2", "action_id": "act-2", "kind": "approve",
             "expected_created_at": utc_now_iso(time.time() + 1)}
    with pytest.raises(ControlGateError) as pinned:
        gate.submit_command(stale, phone_id="phone-1", device_scope="control")
    assert (pinned.value.status_code, pinned.value.error_code) == (409, "STALE_ACTION_PIN")
    assert pinned.value.command["delivered"] == "none"


def test_expired_action_returns_410(tmp_path):
    tick = [1000.0]
    gate = ApprovalGate(tmp_path / "gate", enabled=True,
                        clock=lambda: 1_700_000_000.0, monotonic=lambda: tick[0])
    gate.register_client("client-1", "phone-1", "control")
    created = utc_now_iso(1_700_000_000.0)
    action = _action("act-1", created_at=created, expires_at=utc_now_iso(1_700_000_001.0))
    assert gate.admit_and_register(action)["admitted"] is True
    tick[0] += 2
    payload = {"command_id": "cmd-1", "action_id": "act-1", "kind": "approve", "expected_created_at": created}
    with pytest.raises(ControlGateError) as expired:
        gate.submit_command(payload, phone_id="phone-1", device_scope="control")
    assert (expired.value.status_code, expired.value.error_code) == (410, "EXPIRED")
    assert (expired.value.command["status"], expired.value.command["delivered"]) == ("expired", "none")


def test_command_store_recovers_and_prunes(tmp_path):
    root = tmp_path / "state"
    store = ControlCommandStore(root)
    for command_id in ("cmd-reserved", "cmd-dispatching", "cmd-old"):
        store.reserve_command(command_id=command_id, action_id="act-1", phone_id="phone-1",
                              kind="approve", audit_id="aud-1")
    store.mark_dispatching("cmd-dispatching")
    store.finalize_command("cmd-old", status="applied", delivered="confirmed")
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE control_commands SET updated_at=? WHERE command_id='cmd-old'",
                   (time.time() - 25 * 3600,))

    reopened = ControlCommandStore(root)
    reserved = reopened.get_command("cmd-reserved")
    assert (reserved["status"], reserved["delivered"]) == ("unknown", "unknown")
    assert reopened.get_command("cmd-dispatching")["status"] == "unknown"
    assert reopened.get_command("cmd-old") is None
    assert ApprovalGate(root).get_command("cmd-reserved")["status"] == "unknown"


def test_desktop_core_control_end_to_end(tmp_path):
    from desktop_runtime.core import DesktopCore
    from platform_adapters.secrets import SecretStore

    class Autostart:
        def __init__(self):
            self.enabled = False

        def is_enabled(self):
            return self.enabled

        def enable(self, executable, args):
            self.enabled = True

        def disable(self):
            self.enabled = False

    async def exercise():
        home = tmp_path / "agent-home"
        home.mkdir()
        data = tmp_path / "core-data"
        core = DesktopCore(
            data, secret_store=SecretStore(data, use_keychain=False),
            env={"HOME": str(home), "USERPROFILE": str(home), "PATH": ""}, home_dir=home,
            lan_host="127.0.0.1", lan_port=0, advertise=False, autostart=Autostart(),
        )
        waits = []
        try:
            await core.start()
            runtime = json.loads(core.runtime_path.read_bytes())
            route_path = core.data_dir / "route.json"
            route = json.loads(route_path.read_bytes())
            gui_bearer, hook_bearer = runtime["bearer"], route["ipc_bearer"]
            assert gui_bearer and hook_bearer and gui_bearer != hook_bearer
            root = f"http://127.0.0.1:{runtime['port']}"
            async with (
                httpx.AsyncClient(base_url=root, headers={"Authorization": "Bearer " + gui_bearer},
                                  trust_env=False) as gui,
                httpx.AsyncClient(base_url=root, headers={"Authorization": "Bearer " + hook_bearer},
                                  trust_env=False) as hook,
                httpx.AsyncClient(base_url=root, headers={"Authorization": "Bearer wrong"},
                                  trust_env=False) as wrong,
            ):
                for method, path, body in (
                    ("GET", "/ipc/v1/status", None),
                    ("POST", "/ipc/v1/control/toggle", {"enabled": True}),
                    ("POST", "/ipc/v1/devices/phone-x/scope", {"scope": "control"}),
                    ("GET", "/ipc/v1/control/audit", None),
                    ("GET", "/ipc/v1/control/state", None),
                    ("POST", "/ipc/v1/pair/start", None),
                ):
                    response = await hook.request(method, path, json=body)
                    assert response.status_code == 403, (path, response.status_code)
                assert (await wrong.get("/ipc/v1/status")).status_code == 401

                assert (await gui.post("/ipc/v1/control/toggle", json={"enabled": True})).is_success
                assert (await gui.post("/ipc/v1/monitoring/start")).is_success
                assert json.loads(route_path.read_bytes())["control_enabled"] is True
                await gui.get("/ipc/v1/status")

                offer = core.pairings.create_offer(initial_scope="answer_only")
                cred = core.pairings.redeem_offer(offer.secret, "E2E Phone", "127.0.0.1",
                                                  device_id=core.identity.device_id)
                phone_id = cred.phone_id
                assert core.pairings.get_phone_scope(phone_id) == "answer_only"
                core.control_gate.register_client("client-e2e", phone_id, "answer_only")

                created = utc_now_iso()
                expires = utc_now_iso(time.time() + 300)
                approval = _action("act-approve", created_at=created, expires_at=expires)
                question = {**_action("act-question", created_at=created, expires_at=expires),
                            "action_kind": "question", "options": ["Yes", "No"],
                            "allowed_kinds": ["reply", "cancel"]}
                admitted = (await hook.post("/ipc/v2/hook-gate/admit", json={"action": approval})).json()
                assert admitted["admitted"] is False and admitted["launch_id"] == route["launch_id"]
                assert admitted["reason"] == "no_online_client"
                core.control_gate.register_client("client-e2e-control", "other-phone", "control")
                assert (await hook.post("/ipc/v2/hook-gate/admit", json={"action": approval})).json()["admitted"] is True
                assert (await hook.post("/ipc/v2/hook-gate/admit",
                                        json={"action": question})).json()["admitted"] is True

                waits.extend([
                    asyncio.create_task(hook.post(
                        "/ipc/v2/hook-gate/wait", json={"action_id": "act-approve", "timeout_seconds": 10})),
                    asyncio.create_task(hook.post(
                        "/ipc/v2/hook-gate/wait", json={"action_id": "act-question", "timeout_seconds": 10})),
                ])
                await asyncio.sleep(0.15)
                started = time.monotonic()
                status = await gui.get("/ipc/v1/status")
                assert status.status_code == 200 and time.monotonic() - started < 0.2
                renew = await hook.post("/ipc/v2/hook-gate/renew",
                                        json={"action_id": "act-approve", "ttl_seconds": 60})
                assert renew.json()["renewed"] is True

                started = time.monotonic()
                assert (await gui.post("/ipc/v1/control/toggle", json={"enabled": False})).is_success
                responses = await asyncio.wait_for(asyncio.gather(*waits), timeout=1.0)
                assert time.monotonic() - started < 1.0
                for response in responses:
                    outcome = response.json()
                    assert outcome["launch_id"] == route["launch_id"]
                    assert (outcome["outcome"], outcome["reason"]) == ("handback", "control_disabled")
                assert json.loads(route_path.read_bytes())["control_enabled"] is False

                assert (await gui.post("/ipc/v1/control/toggle", json={"enabled": True})).is_success
                scope = await gui.post(f"/ipc/v1/devices/{phone_id}/scope", json={"scope": "control"})
                assert scope.is_success and scope.json()["scope"] == "control"

                final = _action("act-final", created_at=utc_now_iso(), expires_at=utc_now_iso(time.time() + 300))
                bound = (await hook.post("/ipc/v2/hook-gate/admit", json={"action": final, "bind": True})).json()
                assert bound["admitted"] is True
                binding = {k: bound[k] for k in ("control_epoch", "admission_id")}
                refused = await hook.post("/ipc/v2/hook-gate/wait", json={"action_id": "act-final", "timeout_seconds": 0.1})
                assert refused.json()["reason"] == "action_id_conflict"
                final_wait = asyncio.create_task(hook.post(
                    "/ipc/v2/hook-gate/wait", json={"action_id": "act-final", "timeout_seconds": 10, **binding}))
                waits.append(final_wait)
                await asyncio.sleep(0.15)

                transport = httpx.ASGITransport(app=core.lan.app)
                async with httpx.AsyncClient(transport=transport, base_url="https://127.0.0.1") as lan_client:
                    st = await lan_client.get("/api/v2/control/state",
                                        headers={"Authorization": "Bearer " + cred.viewer_token})
                    assert st.status_code == 200 and [a["action_id"] for a in st.json()["pending_actions"]] == ["act-final"]
                    res = await lan_client.post(
                        "/api/v2/control/commands",
                        json={"command_id": "cmd-e2e", "action_id": "act-final", "kind": "approve",
                              "expected_created_at": final["created_at"]},
                        headers={"Authorization": "Bearer " + cred.viewer_token},
                    )
                    assert res.status_code == 200
                    q = await lan_client.get("/api/v2/control/commands/cmd-e2e",
                                       headers={"Authorization": "Bearer " + cred.viewer_token})
                    assert q.status_code == 200 and q.json()["delivered"] == "none"
                decided = (await asyncio.wait_for(final_wait, timeout=2.0)).json()
                assert decided["launch_id"] == route["launch_id"]
                assert (decided["outcome"], decided["kind"]) == ("decided", "approve")
                receipt = await hook.post("/ipc/v2/hook-gate/confirm", json={
                    "action_id": "act-final", "command_id": "cmd-e2e", **binding,
                })
                assert receipt.status_code == 200 and receipt.json()["confirmed"]
                assert core.control_gate.get_command("cmd-e2e")["delivered"] == "confirmed"

                assert (await gui.get("/ipc/v1/control/audit")).json()["entries"]
                assert (await gui.get("/ipc/v1/control/state")).json()["control_enabled"] is True
                assert (await gui.post("/ipc/v1/monitoring/stop")).is_success
                refusal = await hook.post("/ipc/v2/hook-gate/admit", json={"action": final})
                assert refusal.json()["admitted"] is False
        finally:
            await core.close()
            for task in waits:
                task.cancel()
            await asyncio.gather(*waits, return_exceptions=True)

    asyncio.run(exercise())


def test_disable_and_remote_switch_clear_resume_grace_window(tmp_path):
    now = [100.0]
    gate = ApprovalGate(tmp_path / "data", enabled=True, monotonic=lambda: now[0], resume_wait_seconds=120.0)
    gate.register_client("ws-1", "phone-1", "control")
    act = _action("act-grace", created_at=utc_now_iso(), expires_at=utc_now_iso(time.time() + 60))
    assert gate.admit_and_register(act)["admitted"] is True

    # Phone disconnects -> enters 120s resume grace window
    gate.unregister_client("ws-1")
    assert gate.in_resume_grace() is True

    # Disabling control must clear grace window so re-enabling with 0 phones cannot admit
    res = gate.set_enabled(False, reason="control_disabled")
    assert res["handed_back"] == ["act-grace"]
    assert gate.in_resume_grace() is False
    gate.set_enabled(True, reason="control_enabled")
    assert gate.in_resume_grace() is False
    act2 = _action("act-no-phone", created_at=utc_now_iso(), expires_at=utc_now_iso(time.time() + 60))
    denied = gate.admit_and_register(act2)
    assert denied["admitted"] is False and denied["reason"] == "no_online_client"

    # Explicit clear_grace on remote profile switch also clears grace window
    gate.register_client("ws-2", "phone-1", "control")
    assert gate.admit_and_register(act2)["admitted"] is True
    gate.unregister_client("ws-2")
    assert gate.in_resume_grace() is True
    assert gate.handback_all("switched_to_remote", clear_grace=True) == ["act-no-phone"]
    assert gate.in_resume_grace() is False


def test_pending_identity_and_one_time_delivery(tmp_path):
    gate = ApprovalGate(tmp_path, enabled=True)
    action = {**_action("act-1"), "summary": SECRETS[0]}
    gate.register_client("ws", "phone", "control")

    async def exercise():
        admitted = gate.admit_and_register(action)
        assert admitted["admitted"] and admitted["control_epoch"] == 1
        waits = [asyncio.create_task(gate.wait_for_decision("act-1")) for _ in range(2)]
        await asyncio.sleep(0)
        assert gate.renew_action("act-1")["renewed"]
        assert gate.admit_and_register(dict(action))["admitted"]
        for change in ({"summary": SECRETS[1]}, {"created_at": utc_now_iso(parse_utc_timestamp(action["created_at"]).timestamp() + 0.001)}):
            assert gate.admit_and_register({**action, **change}) == {
                "admitted": False, "decision": "handback", "reason": "action_id_conflict"}
        gate.submit_command({"kind": "approve", "command_id": "cmd-1", "action_id": "act-1",
                             "expected_created_at": action["created_at"]}, phone_id="phone", device_scope="control")
        assert sorted(item["outcome"] for item in await asyncio.gather(*waits)) == ["decided", "handback"]
        assert (await gate.wait_for_decision("act-1"))["outcome"] == "handback"

    asyncio.run(exercise())


def test_disable_invalidates_waiters_and_unclaimed_decisions(tmp_path):
    gate = ApprovalGate(tmp_path, enabled=True)
    gate.register_client("ws", "phone", "control")
    action = _action("act-1")

    async def exercise():
        admitted = gate.admit_and_register(action)
        waiter = asyncio.create_task(gate.wait_for_decision("act-1"))
        await asyncio.sleep(0)
        gate.submit_command({"kind": "approve", "command_id": "cmd", "action_id": "act-1",
                             "expected_created_at": action["created_at"]}, phone_id="phone", device_scope="control")
        gate.set_enabled(False)
        assert (await gate.wait_for_decision("act-1"))["reason"] == "control_disabled"
        gate.set_enabled(True)
        assert (await waiter)["reason"] == "control_disabled"
        assert (await gate.wait_for_decision("act-1"))["reason"] == "control_disabled"
        assert gate.admit_and_register(_action("act-1"))["control_epoch"] > admitted["control_epoch"]
        assert not gate.renew_action("act-1", control_epoch=admitted["control_epoch"])["renewed"]
        assert gate.resolve_locally(action_id="act-1", control_epoch=admitted["control_epoch"]) == []
        result = await gate.wait_for_decision("act-1", control_epoch=admitted["control_epoch"])
        assert result["outcome"] == "handback" and result["reason"] == "control_disabled"

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "posix", reason="POSIX filesystem links and permissions")
@pytest.mark.parametrize("kind", ["root", "writable", "symlink", "hardlink", "directory", "-wal", "-shm", "-journal"])
def test_command_store_preflights_paths_before_sqlite_or_chmod(tmp_path, kind):
    root = tmp_path / "state"
    external = tmp_path / "external"
    external.write_bytes(b"preserve")
    external.chmod(0o640)
    root.mkdir()
    db = root / "control-state.sqlite"
    if kind == "root":
        alias = tmp_path / "alias"
        alias.symlink_to(root, target_is_directory=True)
        root = alias
    elif kind == "writable":
        root.chmod(0o777)
    elif kind == "hardlink":
        os.link(external, db)
    elif kind == "directory":
        db.mkdir()
    else:
        db.with_name(db.name + ("" if kind == "symlink" else kind)).symlink_to(external)
    with pytest.raises(PermissionError):
        ControlCommandStore(root)
    assert external.read_bytes() == b"preserve" and stat.S_IMODE(external.stat().st_mode) == 0o640
    if kind == "root" or kind.startswith("-"):
        assert not db.exists()


def test_legacy_dsh_question_title_never_reaches_audit(tmp_path):
    gate = ApprovalGate(tmp_path, enabled=True)
    private = "Which customer requested the confidential change?"
    action = {**_action("old-plugin"), "source": "deepseek_harness", "action_kind": "question", "title": private}
    assert gate.admit_and_register(action, has_online_client=True)["admitted"]
    gate.submit_command(dict(kind="reply", command_id="reply-1", action_id="old-plugin", answer_text="Yes",
                             expected_created_at=action["created_at"]), phone_id="phone", device_scope="control")
    raw = gate.audit_log.path.read_text()
    assert private not in raw
    assert json.loads(raw.splitlines()[0])["title"] == "Question response"


def test_handback_all_invalidates_unclaimed_bound_decision(tmp_path):
    gate = ApprovalGate(tmp_path, enabled=True)
    action = _action("act")
    ack = gate.admit_and_register(action, bind=True, has_online_client=True)
    binding = {key: ack[key] for key in ("control_epoch", "admission_id")}
    gate.submit_command(dict(kind="approve", command_id="cmd", action_id="act",
                             expected_created_at=action["created_at"]), phone_id="phone", device_scope="control")
    assert not gate.renew_action("act", **{**binding, "admission_id": "other"})["renewed"]
    assert not gate.renew_action("act", **{**binding, "control_epoch": 0})["renewed"]
    assert gate.renew_action("act", **binding)["decided"]
    gate.handback_all("switched_to_remote")
    assert gate.control_epoch > ack["control_epoch"] and not gate.renew_action("act", **binding)["renewed"]
    assert asyncio.run(gate.wait_for_decision("act", **binding))["outcome"] == "handback"
    assert gate.admit_and_register(action, has_online_client=True)["admitted"]


def test_desktop_core_rejects_symlink_root_before_writes(tmp_path):
    from desktop_runtime.core import DesktopCore

    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "data"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic link"):
        DesktopCore(link)
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("raw_source", ["deepseek_harness", "dsh", "deepseek", "deepseek-harness"])
@pytest.mark.parametrize("future", [False, True])
def test_late_dsh_terminal_event_cannot_withdraw_newer_turn_approval(tmp_path, raw_source, future):
    from types import SimpleNamespace
    from collector.outbox import Outbox
    from collector.redactor import alias
    from desktop_runtime._core_control_ops import core_observe_local_resolution
    from desktop_runtime._hook_ipc_fallback import ingest_raw_hook_record

    now = time.time()
    gate = ApprovalGate(tmp_path / "gate", enabled=True, clock=lambda: now)
    run_id = alias("run", "deepseek_harness", "dsh-sess-1")
    newer = {**_action("act-turn2", created_at=utc_now_iso(now - 5), expires_at=utc_now_iso(now + 55)),
             "run_id": run_id, "source": "deepseek_harness"}
    assert gate.admit_and_register(newer, has_online_client=True, bind=True)["admitted"]
    mapping_path = tmp_path / "mapping.json"
    mapping_path.write_text("{}", encoding="utf-8")
    profiles_root = tmp_path / "profiles"
    state_path = tmp_path / "runtime-state.json"
    profile_id = str(uuid4())
    state = SimpleNamespace(collection_enabled=True, active_profile_id=profile_id, mapping_path=mapping_path, profiles_root=profiles_root)
    core = SimpleNamespace(monitoring=True, control_gate=gate, _board_mirror=None,
                           controller=SimpleNamespace(state=state, state_path=state_path))
    late_record = {"hook_event_name": "Stop", "session_id": "dsh-sess-1", "observed_at": utc_now_iso(now - 10)}
    if future:
        late_record["observed_at"] = "2099-01-01T00:00:00Z"
    assert ingest_raw_hook_record(core, {"source": raw_source, "record": late_record})["accepted"] >= 1
    with Outbox(profiles_root / profile_id / "outbox.sqlite") as q:
        persisted = [json.loads(body) for (body,) in q.db.execute("SELECT body FROM queue ORDER BY position").fetchall()]
    assert len(gate.project_state_for_device("control")["pending_actions"]) == 1
    if future:
        from collector.hook_cli import RECEIPT_TIME_PRODUCER
        assert persisted[-1]["producer_id"] == RECEIPT_TIME_PRODUCER
        from shared.protocol.control import parse_utc_timestamp
        assert now - 1 <= parse_utc_timestamp(persisted[-1]["observed_at"]).timestamp() <= time.time()
    else:
        assert persisted[-1]["observed_at"] == late_record["observed_at"]
    # Even after flushing/evicting the in-memory cache completely, replay still preserves newer approval.
    setattr(core, "_raw_hook_settled_at", {})
    assert core_observe_local_resolution(core, persisted) == []
    assert len(gate.project_state_for_device("control")["pending_actions"]) == 1
    fresh_stop = {"event_id": "ev-fresh-stop", "event_type": "turn.ended", "observed_at": utc_now_iso(now),
                  "payload": {"source": "deepseek_harness", "run_id": run_id}}
    assert core_observe_local_resolution(core, [fresh_stop]) == ["act-turn2"]


def test_bound_local_resolve_releases_unclaimed_decided_action_for_retry(tmp_path):
    gate = ApprovalGate(tmp_path, enabled=True)
    action = {**_action("act-retry"), "source": "deepseek_harness"}
    ack = gate.admit_and_register(action, has_online_client=True, bind=True)
    binding = {"control_epoch": ack["control_epoch"], "admission_id": ack["admission_id"]}
    gate.submit_command(
        {"command_id": "cmd-retry", "action_id": "act-retry", "kind": "approve",
         "expected_created_at": action["created_at"]},
        phone_id="phone-1", device_scope="control",
    )
    assert gate.resolve_locally(action_id="act-retry", reason="local_settled", from_hook=True, **binding) == ["act-retry"]
    assert gate.admit_and_register(action, has_online_client=True, bind=True)["admitted"]


def test_absolute_expiry_and_grace_never_resurrect_expired_action(tmp_path):
    wall, tick = [1_700_000_000.0], [100.0]
    gate = ApprovalGate(tmp_path, enabled=True, clock=lambda: wall[0], monotonic=lambda: tick[0])
    gate.register_client("ws", "phone", "control")
    created = utc_now_iso(wall[0] - 120)
    late = _action("late", created_at=created, expires_at=utc_now_iso(wall[0] - 1))
    assert gate.admit_and_register(late)["reason"] == "expired"
    action = _action("one-second", created_at=created, expires_at=utc_now_iso(wall[0] + 1))
    assert gate.admit_and_register(action)["admitted"]
    tick[0] += 2
    gate.unregister_client("ws")
    assert not gate.in_resume_grace()
    assert not gate.renew_action("one-second")["renewed"]
    assert not gate.project_state_for_device("control")["pending_actions"]


def test_claim_requires_bound_receipt_and_expires_when_receipt_is_missing(tmp_path):
    tick = [100.0]
    gate = ApprovalGate(tmp_path, enabled=True, monotonic=lambda: tick[0])
    gate.register_client("ws", "phone", "control")
    action = _action("receipt")
    admission = gate.admit_and_register(action, bind=True)
    binding = {key: admission[key] for key in ("control_epoch", "admission_id")}
    gate.submit_command({"kind": "approve", "command_id": "receipt-cmd", "action_id": "receipt",
                         "expected_created_at": action["created_at"]}, phone_id="phone", device_scope="control")
    assert not gate.confirm_delivery("receipt", "receipt-cmd", **binding)
    assert gate.renew_action("receipt", **binding)["decided"]
    assert asyncio.run(gate.wait_for_decision("receipt", **binding))["outcome"] == "decided"
    assert gate.get_command("receipt-cmd")["delivered"] == "none"
    assert not gate.confirm_delivery("receipt", "wrong-cmd", **binding)
    tick[0] += 60
    assert gate.get_command("receipt-cmd")["delivered"] == "unknown"
    assert not gate.confirm_delivery("receipt", "receipt-cmd", **binding)
    assert gate.admit_and_register(action, bind=True)["admitted"]


def test_request_resolution_is_exact_and_run_withdrawal_requires_terminal(tmp_path):
    gate = ApprovalGate(tmp_path, enabled=True)
    gate.register_client("ws", "phone", "control")
    for aid, run, key in (("first", "same", "key-a"), ("second", "same", "key-b"), ("other", "else", "key-a")):
        assert gate.admit_and_register({**_action(aid), "run_id": run, "request_id": key})["admitted"]
    assert gate.resolve_locally(request_id="key-a") == []
    assert gate.resolve_locally(run_id="same") == []
    assert gate.resolve_locally(run_id="same", request_id="key-a", settled_at=utc_now_iso(1_700_000_000)) == []
    assert gate.resolve_locally(run_id="same", request_id="key-a") == ["first"]
    assert gate.resolve_locally(run_id="same", terminal=True) == ["second"]
    assert [action["action_id"] for action in gate.project_state_for_device("control")["pending_actions"]] == ["other"]
