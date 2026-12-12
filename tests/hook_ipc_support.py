"""In-process hook IPC fixtures using temporary profile databases."""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from collector._hook_waits import requested_hints
from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor
from desktop_runtime._hook_ipc_fallback import (
    _dump_hook_sessions, _preload_readonly_hook_sessions, ingest_sandbox_hook_payload,
)
from desktop_runtime._status_board import BoardMirror


def _route(core):
    state = core.controller.state
    return {"profile_id": state.active_profile_id, "launch_id": state.launch_id, "generation": state.generation}


@pytest.fixture
def sandbox_route(tmp_path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    state = SimpleNamespace(active_profile_id=str(uuid4()), launch_id=str(uuid4()), generation=1,
                            mapping_path=mapping, profiles_root=tmp_path, collection_enabled=True)
    core = SimpleNamespace(monitoring=True, controller=SimpleNamespace(state=state, state_path=tmp_path / "state"))
    path = profile_outbox_path(tmp_path, state.active_profile_id)
    path.parent.mkdir(parents=True)
    with Outbox(path, clock=lambda: "2026-12-01T10:00:00Z") as host:
        yield core, host


def _sandbox_submission(core, ident, kind="turn.started", *, turn="A", at="2026-12-01T09:00:00Z", request=None):
    with Outbox(":memory:", clock=lambda: at) as sandbox:
        event = sandbox.observe_hook(ident, kind, turn=turn, request=request)
        return {**_route(core), "events": [event], "hook_sessions": list(_dump_hook_sessions(sandbox).values())}


def _submit_adapter_hook(core, adapter, name, at, **fields):
    state = core.controller.state
    path = profile_outbox_path(state.profiles_root, state.active_profile_id)
    with Outbox(":memory:", clock=lambda: at) as sandbox:
        _preload_readonly_hook_sessions(path, sandbox)
        record = {"session_id": "hooks", "turn_id": "A", "hook_event_name": name, **fields}
        event = adapter.observe(record, Redactor(), sandbox)
        data = {**_route(core), "events": [event], "hook_sessions": list(_dump_hook_sessions(sandbox).values()),
                "hook_wait_hints": requested_hints(sandbox.db, [event])}
    assert ingest_sandbox_hook_payload(core, data)["accepted"] == 1
    return data


@pytest.fixture
def board_route(sandbox_route):
    core, host = sandbox_route
    profile = core.controller.state.active_profile_id
    core.settings = {"lan_profile_id": profile}
    core.selected = SimpleNamespace(mode="lan", profile_id=profile)
    core._board_mirror = BoardMirror(profile)
    return core, host


def assert_hook_projection(db, reducer, *events):
    """Compare the visible projection and the work watermark, which can differ from state_observed_at."""
    from collector._outbox_identity import _parse_utc_epoch

    for event in events:
        reducer.apply_event(event)
    snapshot = reducer.build_snapshot("2026-12-12T00:00:00Z")
    terminals = {"turn_ended", "failed", "completed", "cancelled"}
    sessions = db.execute("SELECT run,turn,closed,state,last_active_at FROM hook_sessions ORDER BY run").fetchall()
    assert [(run, turn, closed, state) for run, turn, closed, state, _ in sessions] == [
        (r["run_id"], r["turn_id"], int(r["work_state"] in terminals), r["work_state"]) for r in snapshot["runs"]
    ]
    for run, turn, _, _, at in sessions:
        projection = reducer._runs[run]
        last = projection.order.last
        assert _parse_utc_epoch(at) == last.at.timestamp()
        row = db.execute("SELECT producer_id,producer_epoch,seq,observed_at,streams_json "
                         "FROM hook_turn_order WHERE run=?", (run,)).fetchone()
        assert row[:4] == (*last.stream, last.seq, last.at.timestamp())
        assert json.loads(row[4]) == {"\0".join(k): seq for k, seq in projection.order.seq.items()}
        assert {r[0] for r in db.execute("SELECT turn FROM hook_seen_turns WHERE run=?", (run,))} == {
            tid for tid, t in projection.turns.items() if tid == turn or t.retired or t.ended
        }
        closures = dict(db.execute("SELECT turn,closed_at FROM hook_closed_turns WHERE run=?", (run,)))
        assert set(closures) == {tid for tid, t in projection.turns.items() if t.ended or t.sealed}
        assert max((at for at in closures.values() if at is not None), default=None) == (
            projection.closed_at.timestamp() if projection.closed_at else None)
    kinds = {"approval_requested": "approval.requested", "awaiting_reply": "reply.requested"}
    assert sorted(db.execute("SELECT run,turn,kind,request FROM hook_waits WHERE resolved=0")) == sorted(
        (w["run_id"], w["turn_id"], kinds[w["work_state"]], w["request_id"] or "") for w in snapshot["pending_items"]
    )
