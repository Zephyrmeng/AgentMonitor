"""End-to-end ASGI IPC and symmetry regression tests for Codex Astra 6.3 R4 (V136-R4-01..03)."""
from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import time as _time
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from collector._antigravity_swarm_store import get_swarm_settled
from collector.adapters import antigravity_hook
from collector.antigravity_swarm import invalidate_antigravity_swarm_cache
from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor, alias
from collector.telemetry_loop import TelemetryLoop
from desktop_runtime._core_ipc import create_ipc_app
from desktop_runtime._hook_ipc_fallback import deliver_hook_via_ipc
from desktop_runtime._route_config import write_route_config
from desktop_runtime._status_board import BoardMirror
from desktop_runtime.profiles import RuntimeState
from platform_adapters.atomic_fs import atomic_write


def _db_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f+00:00")


def _v1_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _board_time(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _setup_swarm(ag_dir: Path, coord_cid: str, members: dict, board: list[dict], rows: list[dict], mtime: float) -> Path:
    ag_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(ag_dir / "conversation_summaries.db")
    con.execute(
        "CREATE TABLE IF NOT EXISTS conversation_summaries ("
        "conversation_id TEXT PRIMARY KEY, title TEXT, agent_name TEXT, "
        "parent_conversation_id TEXT, nesting_depth INTEGER, status TEXT, "
        "killed INTEGER, not_fully_idle INTEGER, workspace_uris TEXT, "
        "last_modified_time TEXT, last_user_input_time TEXT)"
    )
    con.execute("DELETE FROM conversation_summaries")
    for r in rows:
        con.execute(
            "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                r["cid"], r.get("title", "Swarm"), r.get("agent_name"), r.get("parent_cid", ""),
                r.get("depth", 0), r.get("status", "CASCADE_RUN_STATUS_IDLE"),
                int(bool(r.get("killed", False))), int(bool(r.get("not_fully_idle", False))),
                json.dumps(r.get("workspace_uris", [])), r.get("last_modified_time"), r.get("last_user_input_time"),
            ),
        )
    con.commit()
    con.close()
    sdir = ag_dir / "brain" / coord_cid / ".system_generated" / "swarm"
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "swarm.json").write_text(json.dumps({"version": 1, "swarm_id": coord_cid}), encoding="utf-8")
    (sdir / "members.json").write_text(json.dumps({"title": "R4 Swarm", "members": members}), encoding="utf-8")
    (sdir / "board.jsonl").write_text("".join(json.dumps(b, ensure_ascii=False) + "\n" for b in board), encoding="utf-8")
    for p in (sdir / "swarm.json", sdir / "members.json", sdir / "board.jsonl"):
        os.utime(p, (mtime, mtime))
    invalidate_antigravity_swarm_cache()
    return sdir


def _build_real_asgi_ipc(tmp_path: Path, monkeypatch):
    """Create a real FastAPI `create_ipc_app()` TestClient and bridge `deliver_hook_via_ipc` over HTTP bytes."""
    data_dir = tmp_path / "ipc_data"
    data_dir.mkdir(mode=0o700, parents=True)
    mapping = data_dir / "mapping.json"
    atomic_write(mapping, "{}")
    state_path = data_dir / "runtime-state.json"
    profile_id, launch_id = str(uuid4()), str(uuid4())
    state = RuntimeState(1, True, profile_id, 1, launch_id, os.getpid(), str(mapping), str(data_dir / "profiles"))
    atomic_write(state_path, json.dumps(asdict(state)))
    outbox_path = profile_outbox_path(state.profiles_root, profile_id)
    outbox_path.parent.mkdir(parents=True, mode=0o700)

    core = SimpleNamespace(
        data_dir=data_dir,
        monitoring=True,
        selected=SimpleNamespace(mode="lan", profile_id=profile_id),
        settings={"lan_profile_id": profile_id},
        controller=SimpleNamespace(state=state, state_path=state_path),
        _board_mirror=BoardMirror(profile_id),
        shutdown_requested=asyncio.Event(),
        gate=asyncio.Lock(),
    )
    port, hook_bearer = 18791, "hook-secret-r4"
    route_path = write_route_config(
        data_dir, ipc_port=port, ipc_bearer=hook_bearer, state_path=state_path,
        version="1.3.9", launch_id=launch_id, pid=os.getpid(),
    )
    client = TestClient(create_ipc_app(core, port, "gui-secret-r4", hook_bearer=hook_bearer))
    exchanges: list[tuple[int, dict, dict]] = []

    def _asgi_http(req_port, method, path, bearer, payload_bytes, timeout=0.8):
        resp = client.request(
            method, path,
            headers={"Host": f"127.0.0.1:{req_port}", "Authorization": f"Bearer {bearer}", "Content-Type": "application/json"},
            content=payload_bytes,
        )
        exchanges.append((resp.status_code, json.loads(payload_bytes.decode("utf-8")), resp.json()))
        return resp.status_code, resp.content

    monkeypatch.setattr("desktop_runtime._hook_ipc_fallback.loopback_http_request", _asgi_http)
    return core, state, state_path, route_path, outbox_path, client, exchanges, {"Host": f"127.0.0.1:{port}", "Authorization": f"Bearer {hook_bearer}"}


def test_r4_01_real_asgi_create_ipc_app_accepts_swarm_settled_end_to_end_and_rejects_bad_schema(tmp_path, monkeypatch):
    """V136-R4-01: Real `create_ipc_app()` `/ipc/v1/hooks/ingest` accepts `hook_swarm_settled` (HTTP 200) and persists lock."""
    ag_dir = tmp_path / "ag_r4_01"
    monkeypatch.setenv("AGENT_MONITOR_ANTIGRAVITY_DIR", str(ag_dir))
    _, state, state_path, route_path, outbox_path, client, exchanges, headers = _build_real_asgi_ipc(tmp_path, monkeypatch)

    t0 = float(int(_time.time()) - 60)
    now = [t0]
    monkeypatch.setattr("collector.outbox.now_utc", lambda: _v1_utc(now[0]))
    coord_cid, w_cid = "coord-r4-01", "worker-r4-01"
    run_id = alias("run", "antigravity", coord_cid)
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "killed": False},
        "w": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }
    board = [{"seq": 1, "agent": "coordinator", "text": "@w go", "time": _board_time(t0)}]
    _setup_swarm(
        ag_dir, coord_cid, members, board,
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True,
          "last_modified_time": _db_utc(t0), "last_user_input_time": _db_utc(t0 - 2)}],
        mtime=t0,
    )
    assert deliver_hook_via_ipc(
        {"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "t-r4-1"},
        "antigravity", state_path, route_path=route_path, observed_state=state,
    ) is True
    assert exchanges[-1][0] == 200

    now[0] = t0 + 3.0
    settled_board = board + [{"seq": 2, "agent": "coordinator", "text": "[done] finished", "time": _board_time(now[0])}]
    sdir = _setup_swarm(
        ag_dir, coord_cid, members, settled_board,
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
          "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(t0 - 2)}],
        mtime=now[0],
    )
    assert deliver_hook_via_ipc(
        {"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "t-r4-1", "terminationReason": "NO_TOOL_CALL"},
        "antigravity", state_path, route_path=route_path, observed_state=state,
    ) is True
    status_code, sent_doc, resp_doc = exchanges[-1]
    assert status_code == 200 and resp_doc["accepted"] == 1
    assert "hook_swarm_settled" in sent_doc and run_id in sent_doc["hook_swarm_settled"]

    with Outbox(outbox_path, producer_id="desktop-collector", clock=lambda: _v1_utc(now[0] + 20.0)) as host_q:
        assert get_swarm_settled(host_q.db, run_id) is not None
        assert get_swarm_settled(host_q.db, run_id)[1] == 2
        spam = [{"seq": i, "agent": "monitor", "text": "p" * 900, "time": _board_time(now[0] + 20.0)} for i in range(3, 48)]
        (sdir / "board.jsonl").write_text("".join(json.dumps(b) + "\n" for b in (settled_board + spam)), encoding="utf-8")
        os.utime(sdir / "members.json", (now[0] + 20.0, now[0] + 20.0))
        invalidate_antigravity_swarm_cache()
        loop = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, clock=lambda: now[0] + 20.0)
        assert loop.sweep_stale_codex(host_q, 30.0) == []

    # FastAPI `_body` whitelist still rejects unknown keys or bad `hook_swarm_settled` types/values with HTTP 400
    base_req = {"profile_id": state.active_profile_id, "generation": state.generation, "launch_id": state.launch_id, "events": []}
    assert client.post("/ipc/v1/hooks/ingest", headers=headers, json={**base_req, "unknown_extra_field": {}}).status_code == 400
    assert client.post("/ipc/v1/hooks/ingest", headers=headers, json={**base_req, "hook_swarm_settled": []}).status_code == 400
    assert client.post(
        "/ipc/v1/hooks/ingest", headers=headers,
        json={**base_req, "hook_swarm_settled": {run_id: {"settled_at": 1.0, "done_seq": -1}}},
    ).status_code == 400
    # V136-R5-03: Huge integer `settled_at` causing float() OverflowError must return HTTP 400, never HTTP 500
    assert client.post(
        "/ipc/v1/hooks/ingest", headers=headers,
        json={**base_req, "hook_swarm_settled": {run_id: {"settled_at": 10**320, "done_seq": 1}}},
    ).status_code == 400


@pytest.mark.parametrize("mode", ["direct", "asgi_ipc"])
def test_r4_02_late_retired_preinvocation_and_stop_preserve_authoritative_settlement_lock(mode, tmp_path, monkeypatch):
    """V136-R4-02: Late retired PreInvocation(turn=A) must not clear Task B lock; late Stop(turn=A) must not lock active Task C."""
    ag_dir = tmp_path / f"ag_r4_02_{mode}"
    t0 = float(int(_time.time()) - 120)
    now = [t0]
    monkeypatch.setattr("collector.outbox.now_utc", lambda: _v1_utc(now[0]))
    coord_cid, w_cid = f"coord-r4-02-{mode}", f"w-r4-02-{mode}"
    run_id = alias("run", "antigravity", coord_cid)
    redactor = Redactor()
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "killed": False},
        "w": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }

    if mode == "direct":
        host_q = Outbox(":memory:", clock=lambda: _v1_utc(now[0]))
        send = lambda rec: antigravity_hook.observe(rec, redactor, host_q, antigravity_dir=ag_dir)
        read_lock = lambda: get_swarm_settled(host_q.db, run_id)
    else:
        monkeypatch.setenv("AGENT_MONITOR_ANTIGRAVITY_DIR", str(ag_dir))
        _, state, state_path, route_path, outbox_path, client, _, headers = _build_real_asgi_ipc(tmp_path, monkeypatch)
        send = lambda rec: deliver_hook_via_ipc(rec, "antigravity", state_path, route_path=route_path, observed_state=state)

        def read_lock():
            with Outbox(outbox_path, producer_id="desktop-collector") as q:
                return get_swarm_settled(q.db, run_id)

    # 1) Task A runs and retires
    _setup_swarm(
        ag_dir, coord_cid, members,
        [{"seq": 1, "agent": "coordinator", "text": "[done] A", "time": _board_time(now[0])}],
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
          "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0] - 5)}],
        mtime=now[0],
    )
    send({"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-A"})
    now[0] += 1.0
    send({"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-A", "terminationReason": "NO_TOOL_CALL"})

    # 2) Task B runs and settles with seq=3 `[done]`
    now[0] += 10.0
    board_b = [
        {"seq": 1, "agent": "coordinator", "text": "[done] A", "time": _board_time(t0)},
        {"seq": 2, "agent": "coordinator", "text": "@w B", "time": _board_time(now[0])},
    ]
    _setup_swarm(
        ag_dir, coord_cid, members, board_b,
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True,
          "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0])}],
        mtime=now[0],
    )
    send({"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-B"})
    now[0] += 2.0
    board_b_done = board_b + [{"seq": 3, "agent": "coordinator", "text": "[done] B settled", "time": _board_time(now[0])}]
    sdir = _setup_swarm(
        ag_dir, coord_cid, members, board_b_done,
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
          "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0] - 2)}],
        mtime=now[0],
    )
    send({"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-B", "terminationReason": "NO_TOOL_CALL"})
    assert read_lock() is not None and read_lock()[1] == 3

    # 3) Monitor floods >36 KiB evicting `[done]`, then LATE PreInvocation(turn=A) arrives -> MUST NOT clear Task B lock!
    now[0] += 10.0
    spam = [{"seq": i, "agent": "monitor", "text": "k" * 900, "time": _board_time(now[0])} for i in range(4, 49)]
    (sdir / "board.jsonl").write_text("".join(json.dumps(b) + "\n" for b in (board_b_done + spam)), encoding="utf-8")
    os.utime(sdir / "members.json", (now[0], now[0]))
    invalidate_antigravity_swarm_cache()
    send({"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-A"})
    assert read_lock() is not None and read_lock()[1] == 3

    # 4) Genuine Task C starts (clears lock), then LATE Stop(turn=A) arrives -> MUST NOT lock active Task C!
    now[0] += 15.0
    _setup_swarm(
        ag_dir, coord_cid, members, board_b_done + spam + [{"seq": 50, "agent": "coordinator", "text": "@w C", "time": _board_time(now[0])}],
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True,
          "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0])}],
        mtime=now[0],
    )
    send({"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-C"})
    assert read_lock() is None

    now[0] += 1.0
    if mode == "direct":
        send({"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-A", "terminationReason": "NO_TOOL_CALL"})
    else:
        with Outbox(":memory:", clock=lambda: _v1_utc(now[0])) as cold:
            ident_c = redactor.independent("antigravity", coord_cid, None)
            cold.observe_hook(ident_c, "turn.started", turn=alias("turn", coord_cid, "turn-A"), raw_session_id=coord_cid)
            late_end = cold.observe_hook(ident_c, "turn.ended", turn=alias("turn", coord_cid, "turn-A"), raw_session_id=coord_cid)
        resp = client.post("/ipc/v1/hooks/ingest", headers=headers, json={
            "profile_id": state.active_profile_id, "generation": state.generation, "launch_id": state.launch_id,
            "events": [late_end], "hook_swarm_settled": {run_id: {"settled_at": now[0], "done_seq": 88}},
        })
        assert resp.status_code == 200
    assert read_lock() is None
    if mode == "direct":
        host_q.db.close()


@pytest.mark.parametrize("mode", ["direct", "asgi_ipc"])
def test_r4_03_turnless_session_start_clears_reopened_alias_while_late_retired_session_start_preserves_it(
    mode, tmp_path, monkeypatch,
):
    """V136-R4-03: TurnId-less SessionStart clears reopened alias over both direct & ASGI IPC; late retired SessionStart(turn=A) preserves it."""
    ag_dir = tmp_path / f"ag_r4_03_{mode}"
    t0 = float(int(_time.time()) - 90)
    now = [t0]
    monkeypatch.setattr("collector.outbox.now_utc", lambda: _v1_utc(now[0]))
    coord_cid, w_cid = f"coord-r4-03-{mode}", f"w-r4-03-{mode}"
    run_id = alias("run", "antigravity", coord_cid)
    redactor = Redactor()
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "killed": False},
        "w": {"conversation_id": w_cid, "role": "worker", "wake_mode": "working", "killed": False},
    }

    if mode == "direct":
        host_q = Outbox(":memory:", clock=lambda: _v1_utc(now[0]))
        send = lambda rec: antigravity_hook.observe(rec, redactor, host_q, antigravity_dir=ag_dir)
        read_alias = lambda: host_q.db.execute("SELECT source_turn, active_turn FROM hook_reopened_turns WHERE run=?", (run_id,)).fetchone()
    else:
        monkeypatch.setenv("AGENT_MONITOR_ANTIGRAVITY_DIR", str(ag_dir))
        _, state, state_path, route_path, outbox_path, _, _, _ = _build_real_asgi_ipc(tmp_path, monkeypatch)
        send = lambda rec: deliver_hook_via_ipc(rec, "antigravity", state_path, route_path=route_path, observed_state=state)

        def read_alias():
            with Outbox(outbox_path, producer_id="desktop-collector") as q:
                return q.db.execute("SELECT source_turn, active_turn FROM hook_reopened_turns WHERE run=?", (run_id,)).fetchone()

    # Retire Task A, then start Task B -> premature close -> self-heal to active_B
    _setup_swarm(
        ag_dir, coord_cid, members,
        [{"seq": 1, "agent": "coordinator", "text": "[done] A", "time": _board_time(now[0])}],
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
          "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0] - 5)}],
        mtime=now[0],
    )
    send({"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-A"})
    now[0] += 1.0
    send({"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "turn-A", "terminationReason": "NO_TOOL_CALL"})

    now[0] += 10.0
    _setup_swarm(
        ag_dir, coord_cid, members,
        [{"seq": 1, "agent": "coordinator", "text": "[done] A", "time": _board_time(t0)},
         {"seq": 2, "agent": "coordinator", "text": "@w B", "time": _board_time(now[0])}],
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_RUNNING", "not_fully_idle": True,
          "last_modified_time": _db_utc(now[0]), "last_user_input_time": _db_utc(now[0])},
         {"cid": w_cid, "parent_cid": coord_cid, "depth": 1, "status": "CASCADE_RUN_STATUS_RUNNING",
          "not_fully_idle": True, "last_modified_time": _db_utc(now[0])}],
        mtime=now[0],
    )
    send({"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "turn-B"})
    now[0] += 1.0
    if mode == "direct":
        host_q.observe_hook(redactor.independent("antigravity", coord_cid, None), "turn.ended",
                            turn=alias("turn", coord_cid, "turn-B"), raw_session_id=coord_cid)
        now[0] += 5.0
        healed = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, clock=lambda: now[0]).sweep_stale_codex(host_q, 15.0)
    else:
        with Outbox(outbox_path, producer_id="desktop-collector", clock=lambda: _v1_utc(now[0])) as q:
            q.observe_hook(redactor.independent("antigravity", coord_cid, None), "turn.ended",
                           turn=alias("turn", coord_cid, "turn-B"), raw_session_id=coord_cid)
            now[0] += 5.0
            q._now = lambda: _v1_utc(now[0])
            healed = TelemetryLoop(antigravity_dir=ag_dir, liveness_interval=5.0, clock=lambda: now[0]).sweep_stale_codex(q, 15.0)
    assert len(healed) == 1
    active_b = healed[0]["payload"]["turn_id"]
    assert read_alias() == (alias("turn", coord_cid, "turn-B"), active_b)

    # 1) Late SessionStart carrying retired `turn-A` MUST NOT clear Task B alias
    now[0] += 1.0
    send({"hookEventName": "SessionStart", "conversationId": coord_cid, "turnId": "turn-A"})
    assert read_alias() == (alias("turn", coord_cid, "turn-B"), active_b)

    # 2) V136-R5-02: Explicit SessionStart carrying active source `turn-B` remaps to `active_B` and PRESERVES Task B alias
    now[0] += 1.0
    send({"hookEventName": "SessionStart", "conversationId": coord_cid, "turnId": "turn-B"})
    assert read_alias() == (alias("turn", coord_cid, "turn-B"), active_b)

    # 3) Standard turnId-less SessionStart MUST clear Task B alias even when IPC preloads `active_B` into payload.turn_id
    now[0] += 2.0
    send({"hookEventName": "SessionStart", "conversationId": coord_cid})
    assert read_alias() is None
    if mode == "direct":
        host_q.db.close()


def test_r5_01_direct_preinvocation_clears_settled_lock_even_beyond_64_brain_dirs(tmp_path):
    """V136-R5-01: Direct PreInvocation clears `hook_swarm_settled` on authoritative open turn even when >64 brain dirs hide `meta.swarm`."""
    ag_dir = tmp_path / "ag_r5_01"
    t0 = 1_768_500_000.0
    now = [t0]
    coord_cid = "coord-rank-65"
    run_id = alias("run", "antigravity", coord_cid)
    redactor = Redactor()
    members = {
        "coordinator": {"conversation_id": coord_cid, "role": "coordinator", "killed": False},
        "w": {"conversation_id": "w-65", "role": "worker", "wake_mode": "mentions", "killed": False},
    }
    _setup_swarm(
        ag_dir, coord_cid, members,
        [{"seq": 1, "agent": "coordinator", "text": "[done] old round", "time": _board_time(t0)}],
        [{"cid": coord_cid, "status": "CASCADE_RUN_STATUS_IDLE", "not_fully_idle": False,
          "last_modified_time": _db_utc(t0), "last_user_input_time": _db_utc(t0 - 5)}],
        mtime=t0,
    )
    os.utime(ag_dir / "brain" / coord_cid, (t0, t0))

    with Outbox(":memory:", clock=lambda: _v1_utc(now[0])) as q:
        antigravity_hook.observe({"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "t1"}, redactor, q, antigravity_dir=ag_dir)
        now[0] = t0 + 1.0
        antigravity_hook.observe({"hookEventName": "Stop", "conversationId": coord_cid, "turnId": "t1", "terminationReason": "NO_TOOL_CALL"}, redactor, q, antigravity_dir=ag_dir)
        assert get_swarm_settled(q.db, run_id) is not None

        # Create 68 newer brain conversation directories so `coord-rank-65` falls outside top-64 scan (`meta.swarm is None`)
        for idx in range(68):
            newer_dir = ag_dir / "brain" / f"newer-conv-{idx:03d}"
            newer_dir.mkdir(parents=True, exist_ok=True)
            os.utime(newer_dir, (t0 + 10.0 + idx, t0 + 10.0 + idx))
        invalidate_antigravity_swarm_cache()

        now[0] = t0 + 100.0
        antigravity_hook.observe({"hookEventName": "PreInvocation", "conversationId": coord_cid, "turnId": "t2"}, redactor, q, antigravity_dir=ag_dir)
        assert get_swarm_settled(q.db, run_id) is None
