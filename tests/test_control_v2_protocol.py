"""Closed vocabulary, strict payload validation, and control-v2 LAN/WS isolation tests."""

import json
import sqlite3
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from desktop_runtime.control_gate import ApprovalGate
from desktop_runtime.pairing_store import PairingStore
from shared.protocol import control as protocol_control
from shared.protocol import (
    ACTION_KINDS, COMMAND_STATUSES, CONTROL_KINDS, CONTROL_SCOPES, DELIVERY_STATES,
    FEATURE_CONTROL_V2, scope_allows_kind, utc_now_iso,
    validate_control_command, validate_pending_action,
)

VALID_AT = "2026-12-08T00:00:00.000000Z"
CONTROL_KEYS = {
    "control_enabled", "device_scope", "pending_actions", "online_controllable_clients",
    "in_resume_grace", "control_state",
}


def _lan_app(*args, **kwargs):
    from desktop_runtime.lan_server import create_lan_app
    return create_lan_app(*args, **kwargs)


def _paired(pairings, scope):
    offer = pairings.create_offer(initial_scope=scope)
    return pairings.redeem_offer(offer.secret, "Test Phone", "127.0.0.1", device_id=pairings.device_id)


def _auth(cred):
    return {"Authorization": f"Bearer {cred.viewer_token}"}


def _contains_control_key(obj):
    if isinstance(obj, dict):
        return any(key in CONTROL_KEYS for key in obj) or any(_contains_control_key(v) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return any(_contains_control_key(v) for v in obj)
    return False


def test_closed_constants_and_scope_matrix():
    assert FEATURE_CONTROL_V2 == "control_v2"
    assert CONTROL_SCOPES == ("read_only", "answer_only", "control")
    assert CONTROL_KINDS == ("approve", "deny", "reply", "cancel")
    assert ACTION_KINDS == ("approval", "question")
    assert DELIVERY_STATES == ("confirmed", "none", "unknown")
    assert COMMAND_STATUSES == (
        "reserved", "dispatching", "applied", "rejected", "expired", "already_resolved", "unknown",
    )
    for name in (
        "FEATURE_CONTROL_V2", "CONTROL_SCOPES", "CONTROL_KINDS", "ACTION_KINDS",
        "DELIVERY_STATES", "COMMAND_STATUSES",
    ):
        assert getattr(protocol_control, name) == globals()[name]

    for kind in CONTROL_KINDS:
        assert scope_allows_kind("read_only", kind) is False
    assert scope_allows_kind("answer_only", "reply") is True
    for kind in ("approve", "deny", "cancel"):
        assert scope_allows_kind("answer_only", kind) is False
    for kind in CONTROL_KINDS:
        assert scope_allows_kind("control", kind) is True
    for scope, kind in (("bogus", "approve"), ("control", "bogus"), (None, "reply"), ("control", None)):
        assert scope_allows_kind(scope, kind) is False


def test_control_command_strict_whitelist():
    base = {"command_id": "cmd-1", "action_id": "act-1", "kind": "approve", "expected_created_at": VALID_AT}
    assert validate_control_command(base) == dict(base)
    optional = validate_control_command({**base, "reason": "ok", "client_sent_at": VALID_AT})
    assert optional["reason"] == "ok" and optional["client_sent_at"] == VALID_AT
    assert validate_control_command({**base, "kind": "reply", "answer_text": "yes"})["answer_text"] == "yes"

    invalid = (
        {k: v for k, v in base.items() if k != "kind"},
        {**base, "unknown": 1},
        {**base, "kind": "reply"},
        {**base, "kind": "reply", "answer_text": "   "},
        {**base, "answer_text": "not-allowed"},
        {**base, "expected_created_at": "2026-12-08T00:00:00+00:00"},
        {**base, "reason": "bad\x00reason"},
        {**base, "reason": "x" * 513},
        {**base, "kind": "reply", "answer_text": "x" * 4097},
        {**base, "client_sent_at": "not-a-time"},
        {**base, "command_id": "bad id"},
    )
    for payload in invalid:
        with pytest.raises(ValueError):
            validate_control_command(payload)


def test_pending_action_strict_whitelist():
    base = {
        "action_id": "act-1", "run_id": "run-1", "source": "claude_code", "action_kind": "approval",
        "title": "Approve shell command", "created_at": VALID_AT, "expires_at": "2026-12-08T00:01:00.000000Z",
    }
    approval = validate_pending_action(base)
    assert approval["allowed_kinds"] == ["approve", "deny", "cancel"]
    assert approval["can_fallback_local"] is True
    question = validate_pending_action({**base, "action_kind": "question"})
    assert question["allowed_kinds"] == ["reply", "cancel"]
    assert validate_pending_action({**base, "expires_at": VALID_AT})["expires_at"] == VALID_AT

    invalid = (
        {**base, "expires_at": "2026-12-07T23:59:59.000000Z"},
        {**base, "unknown": True},
        {**base, "can_fallback_local": 1},
        {**base, "options": ["option"] * 17},
        {**base, "action_kind": "approve"},
        {**base, "risk_level": "critical"},
    )
    for payload in invalid:
        with pytest.raises(ValueError):
            validate_pending_action(payload)


def test_pairing_store_scope_migration_and_management(tmp_path):
    path = tmp_path / "pairings.sqlite"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE pairing_offers (singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
            "secret_hash BLOB NOT NULL, exp INTEGER NOT NULL)"
        )
        db.execute("INSERT INTO pairing_offers VALUES (1, ?, ?)", (b"legacy-secret", 2_000_000_000))

    store = PairingStore(path, device_id=str(uuid4()))
    with sqlite3.connect(path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(pairing_offers)")}
        legacy = db.execute(
            "SELECT secret_hash, exp, initial_scope FROM pairing_offers WHERE singleton=1"
        ).fetchone()
    assert "initial_scope" in columns
    assert legacy == (b"legacy-secret", 2_000_000_000, "read_only")

    default = _paired(store, "read_only")
    answered = _paired(store, "answer_only")
    controlled = _paired(store, "control")
    assert store.get_phone_scope(default.phone_id) == "read_only"
    assert store.get_phone_scope(answered.phone_id) == "answer_only"
    assert store.get_phone_scope(controlled.phone_id) == "control"
    assert store.has_controllable_phone() is True

    assert store.update_phone_scope(answered.phone_id, "control") is True
    assert store.get_phone_scope(answered.phone_id) == "control"
    assert store.update_phone_scope(controlled.phone_id, "read_only") is True
    with pytest.raises(ValueError):
        store.update_phone_scope(default.phone_id, "bogus")
    with pytest.raises(ValueError):
        store.create_offer(initial_scope="bogus")

    assert store.revoke_phone(controlled.phone_id) is True
    assert store.get_phone_scope(controlled.phone_id) is None
    assert store.update_phone_scope(controlled.phone_id, "control") is False


def test_v1_http_surface_ignores_control_gate(tmp_path):
    store = PairingStore(tmp_path / "pairings.sqlite", device_id=str(uuid4()))
    cred = _paired(store, "read_only")
    gate = ApprovalGate(tmp_path / "gate-http", enabled=True)
    with TestClient(_lan_app(tmp_path / "relay.sqlite", store, control_gate=gate)) as client:
        health = client.get("/healthz")
        assert health.json() == {"status": "ok", "read_only": True}
        commands = client.post("/api/v1/commands", headers=_auth(cred))
        assert commands.status_code == 403 and commands.json()["error"] == "READ_ONLY_V1"
        snapshot = client.get("/api/v1/snapshot", headers=_auth(cred)).json()
        assert not _contains_control_key(snapshot)


def test_v1_websocket_never_emits_control_state(tmp_path):
    store = PairingStore(tmp_path / "pairings.sqlite", device_id=str(uuid4()))
    cred = _paired(store, "read_only")
    gate = ApprovalGate(tmp_path / "gate-v1", enabled=False)
    with TestClient(_lan_app(tmp_path / "relay.sqlite", store, control_gate=gate)) as client:
        with client.websocket_connect("/ws/v1/stream", headers=_auth(cred)) as ws:
            assert ws.receive_json()["type"] == "snapshot"
            gate.set_enabled(True, reason="probe")
            ws.send_text("ping")
            while True:
                message = ws.receive()
                if message.get("type") != "websocket.send":
                    assert message["code"] == 1008
                    break
                assert json.loads(message["text"]).get("type") != "control_state"


def test_control_v2_websocket_streams_live_state(tmp_path):
    store = PairingStore(tmp_path / "pairings.sqlite", device_id=str(uuid4()))
    cred = _paired(store, "control")
    gate = ApprovalGate(tmp_path / "gate-v2", enabled=True)
    headers = {**_auth(cred), "X-Agent-Monitor-Features": "display_titles, control_v2"}
    created = utc_now_iso()
    action = {
        "action_id": "act-approval-1", "run_id": "run-control-1", "source": "claude_code",
        "action_kind": "approval", "title": "Approve shell command",
        "created_at": created, "expires_at": utc_now_iso(time.time() + 120),
    }
    with TestClient(_lan_app(tmp_path / "relay.sqlite", store, control_gate=gate)) as client:
        with client.websocket_connect("/ws/v1/stream", headers=headers) as ws:
            assert ws.receive_json()["type"] == "snapshot"
            state = ws.receive_json()
            assert state["type"] == "control_state" and state["control_enabled"] is True
            assert state["device_scope"] == "control"
            assert state["online_controllable_clients"] == 1
            assert state["pending_actions"] == []

            assert gate.admit_and_register(action)["admitted"] is True
            state = ws.receive_json()
            assert state["type"] == "control_state"
            assert [item["action_id"] for item in state["pending_actions"]] == ["act-approval-1"]
            assert state["pending_actions"][0]["allowed_kinds"] == ["approve", "deny", "cancel"]

            assert store.update_phone_scope(cred.phone_id, "answer_only") is True
            gate.update_phone_scope(cred.phone_id, "answer_only")
            state = ws.receive_json()
            assert state["type"] == "control_state"
            assert state["device_scope"] == "answer_only" and state["pending_actions"] == []

        deadline = time.monotonic() + 2
        while gate.online_controllable_count() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert gate.online_controllable_count() == 0
        assert gate.in_resume_grace() is True
