"""Regression tests for V1 MonitorSnapshot 100-history-run automatic retention."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from desktop_runtime.lan_server import create_lan_app
from desktop_runtime.pairing_store import PairingStore
from relay.app import create_app
from relay.store import EventStore
from shared.protocol import DEFAULT_MAX_HISTORY_RUNS, Reducer, merge_remote_snapshot
from shared.protocol._snapshot_retention import MAX_ANCESTOR_DEPTH, prune_snapshot_runs
from shared.protocol.telemetry import _utc, _validate


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _mk_event(
    seq: int,
    event_type: str,
    run_id: str,
    observed_at: str,
    *,
    turn_id: str = "t1",
    project_id: str = "proj-main",
    project_name: str | None = "MainProj",
    task_id: str | None = None,
    parent_run_id: str | None = None,
    request_id: str | None = None,
    run_title: str | None = None,
) -> dict:
    payload = {
        "source": "codex_cli",
        "project_id": project_id,
        "worktree_id": None,
        "task_id": task_id,
        "task_id_confirmed": task_id is not None,
        "run_id": run_id,
        "parent_run_id": parent_run_id,
        "session_id": f"sess-{run_id}",
        "turn_id": turn_id,
        "request_id": request_id,
        "capabilities": {
            "approval_wait": "supported",
            "parent_relation": "supported" if parent_run_id else "unknown",
        },
    }
    if project_name is not None:
        payload["project_name"] = project_name
    if run_title is not None:
        payload["run_title"] = run_title
    if event_type in ("run.failed", "turn.failed"):
        payload["failure_reason"] = "tool_error"
    return {
        "protocol_version": 1,
        "event_id": f"ev-{seq:06d}-{run_id}-{event_type}",
        "producer_id": "prod-retention",
        "producer_epoch": "ep-1",
        "seq": seq,
        "observed_at": observed_at,
        "event_type": event_type,
        "payload": payload,
    }


def _assert_android_snapshot_invariants(snap: dict) -> None:
    """Enforce every invariant checked by V1 JSON Schema and Android `SnapshotValidator.kt`."""
    _validate(snap, "MonitorSnapshot")
    run_ids = {r["run_id"] for r in snap["runs"]}
    assert len(run_ids) == len(snap["runs"])
    assert snap["summary"]["total_runs"] == len(snap["runs"])
    assert snap["summary"]["pending_attention_count"] == len(snap["pending_items"])
    assert snap["summary"]["running_count"] == sum(r["work_state"] == "running" for r in snap["runs"])
    assert snap["summary"]["failed_count"] == sum(r["work_state"] == "failed" for r in snap["runs"])

    grouped: list[str] = []
    for proj in snap["projects"]:
        proj_runs: list[str] = []
        assert proj["tasks"] or proj["independent_sessions"]
        for t in proj["tasks"]:
            assert t["run_ids"]
            proj_runs.extend(t["run_ids"])
        for s in proj["independent_sessions"]:
            assert s["run_ids"]
            proj_runs.extend(s["run_ids"])
        grouped.extend(proj_runs)
    assert len(grouped) == len(set(grouped))
    assert set(grouped) == run_ids
    for item in snap["pending_items"]:
        assert item["run_id"] in run_ids
    for dim, counts in snap["capabilities_summary"].items():
        assert sum(counts.values()) == len(snap["runs"]), f"Capability count mismatch on {dim}"


def test_572_mixed_runs_prune_to_100_history_preserving_active_ancestors_recent_failed_and_revival():
    """Verify the real 572-run accumulation scenario converges to 100 history runs + protected active runs."""
    assert DEFAULT_MAX_HISTORY_RUNS == 100
    now = datetime(2026, 12, 13, 8, 0, 0, tzinfo=timezone.utc)
    reducer = Reducer(authority_id="auth-572")
    seq = 0

    def emit(kind: str, run_id: str, dt: datetime, **kw) -> dict:
        nonlocal seq
        seq += 1
        ev = _mk_event(seq, kind, run_id, _iso(dt), **kw)
        reducer.apply_event(ev)
        return ev

    # 1) Old completed parent (72h ago) whose child is actively running right now -> parent MUST be protected!
    emit("run.completed", "run-active-parent", now - timedelta(hours=72), project_id="proj-live", run_title="Old Parent")
    emit(
        "turn.started", "run-active-child", now - timedelta(minutes=2),
        project_id="proj-live", parent_run_id="run-active-parent", run_title="Active Worker",
    )
    # 2) Pending approval run -> MUST be protected!
    emit(
        "approval.requested", "run-pending-wait", now - timedelta(minutes=10),
        project_id="proj-live", request_id="req-1",
    )

    # 3) 469 stale historical runs (>24h ago: 10 old failed + 459 completed/turn_ended/cancelled in an obsolete project/task)
    first_stale_end = None
    for i in range(469):
        rid = f"run-stale-{i:03d}"
        dt = now - timedelta(hours=30) - timedelta(minutes=i)
        kind = "run.failed" if i < 10 else ("turn.ended" if i % 3 == 0 else ("run.cancelled" if i % 3 == 1 else "run.completed"))
        ev = emit(
            kind, rid, dt,
            project_id="proj-obsolete", project_name="ObsoleteProj",
            task_id="task-obsolete" if i % 2 == 0 else None,
            run_title=f"Stale {i}",
        )
        if i == 0:
            first_stale_end = ev

    # 4) 5 recent failed runs (20h ago — OLDER than the 55 recent ended & 40 recent idle runs below,
    #    yet Tier-0 priority MUST keep all 5 recent failed runs ahead of newer ordinary ended/idle runs!)
    recent_failed_ids = set()
    for i in range(5):
        rid = f"run-recent-fail-{i}"
        recent_failed_ids.add(rid)
        # Include slight positive collector clock skew (+2s) on index 0 to ensure Tier-0 never drops fresh skewed failures
        skew_dt = (now + timedelta(seconds=2)) if i == 0 else (now - timedelta(hours=20, minutes=i))
        emit("turn.failed", rid, skew_dt, project_id="proj-main")

    # 5) 55 recent ordinary ended runs (1h..3h ago) + 40 recent idle runs (3h..6h ago) -> 95 ordinary + 5 recent failed = 100
    #    Add 5 extra ordinary idle runs at 8h ago so total runs before pruning = 3 + 469 + 5 + 55 + 40 = 572!
    for i in range(55):
        emit("turn.ended", f"run-recent-end-{i:02d}", now - timedelta(minutes=60 + i), project_id="proj-main")
    for i in range(40):
        emit("run.idle", f"run-recent-idle-{i:02d}", now - timedelta(minutes=200 + i), project_id="proj-main")

    assert len(reducer._runs) == 572
    snap = reducer.build_snapshot(_iso(now))
    _assert_android_snapshot_invariants(snap)

    kept_ids = {r["run_id"] for r in snap["runs"]}
    protected = {"run-active-parent", "run-active-child", "run-pending-wait"}
    assert protected.issubset(kept_ids)
    assert len(kept_ids - protected) == 100
    assert len(snap["runs"]) == 103

    # All 5 recent (<24h) failed runs kept despite being older (20h) than evicted 5h-old idle runs!
    assert recent_failed_ids.issubset(kept_ids)
    assert not any(rid.startswith("run-stale-") for rid in kept_ids)
    # Obsolete project & task completely pruned from `projects`
    assert "proj-obsolete" not in {p["project_id"] for p in snap["projects"]}
    # Client snapshot merge accepts the pruned snapshot cleanly
    merged = merge_remote_snapshot(None, snap, _iso(now))
    assert merged["summary"]["total_runs"] == 103

    # Duplicate replay of evicted run does NOT resurrect it
    assert first_stale_end is not None
    reducer.apply_event(first_stale_end)
    snap2 = reducer.build_snapshot(_iso(now + timedelta(seconds=1)))
    assert "run-stale-000" not in {r["run_id"] for r in snap2["runs"]}

    # Genuine new turn on previously evicted run immediately revives it with its original frozen identity & title!
    emit(
        "turn.started", "run-stale-000", now + timedelta(seconds=5),
        turn_id="t2", project_id="proj-obsolete", project_name="ObsoleteProj", task_id="task-obsolete",
    )
    snap3 = reducer.build_snapshot(_iso(now + timedelta(seconds=6)))
    _assert_android_snapshot_invariants(snap3)
    by_id3 = {r["run_id"]: r for r in snap3["runs"]}
    assert "run-stale-000" in by_id3
    assert by_id3["run-stale-000"]["work_state"] == "running"
    assert by_id3["run-stale-000"]["project_id"] == "proj-obsolete"
    assert by_id3["run-stale-000"]["run_title"] == "Stale 0"


def test_ancestor_cycle_depth_cap_and_parameter_validation_modes():
    """Verify cycle safety, MAX_ANCESTOR_DEPTH=32 bound, max_history_runs=0/None, and bad parameter rejection."""
    for bad in (-1, -100, True, False, "100", 1.5):
        with pytest.raises(ValueError):
            Reducer(max_history_runs=bad)  # type: ignore[arg-type]

    now = datetime(2026, 12, 13, 9, 0, 0, tzinfo=timezone.utc)
    # Build synthetic run views with self-cycle, 2-node cycle, and a 36-level deep ancestor chain
    chain = [
        {
            "run_id": f"chain-{idx:02d}",
            "parent_run_id": f"chain-{idx + 1:02d}" if idx < 36 else None,
            "work_state": "running" if idx == 0 else "completed",
            "state_observed_at": _iso(now - timedelta(days=10, minutes=idx)),
        }
        for idx in range(37)
    ]
    cyclic = [
        {"run_id": "cycle-a", "parent_run_id": "cycle-b", "work_state": "running", "state_observed_at": _iso(now)},
        {"run_id": "cycle-b", "parent_run_id": "cycle-a", "work_state": "completed", "state_observed_at": _iso(now - timedelta(days=5))},
        {"run_id": "self-loop", "parent_run_id": "self-loop", "work_state": "running", "state_observed_at": _iso(now)},
    ]
    pruned_zero = prune_snapshot_runs(chain + cyclic, [], now, max_history_runs=0, utc_parser=_utc)
    zero_ids = {r["run_id"] for r in pruned_zero}
    # Active `chain-00` + exactly 32 ancestors (`chain-01`..`chain-32`) + `cycle-a` + `cycle-b` + `self-loop`
    assert "chain-00" in zero_ids and "chain-32" in zero_ids
    assert "chain-33" not in zero_ids and "chain-36" not in zero_ids
    assert len([x for x in zero_ids if x.startswith("chain-")]) == 1 + MAX_ANCESTOR_DEPTH
    assert {"cycle-a", "cycle-b", "self-loop"}.issubset(zero_ids)

    # `max_history_runs=None` disables pruning altogether
    unlimited = Reducer(max_history_runs=None)
    for i in range(115):
        unlimited.apply_event(_mk_event(i + 1, "run.completed", f"u-{i:03d}", _iso(now - timedelta(minutes=i))))
    assert len(unlimited.build_snapshot(_iso(now))["runs"]) == 115


def test_relay_and_lan_http_snapshot_endpoints_enforce_100_history_cap_end_to_end(tmp_path):
    """Verify both remote Relay and desktop LAN `/api/v1/snapshot` return bounded <=100 history runs."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    events = [
        _mk_event(i + 1, "turn.ended", f"hist-{i:03d}", _iso(now - timedelta(minutes=200 - i)))
        for i in range(135)
    ] + [
        _mk_event(136, "turn.started", "live-1", _iso(now - timedelta(seconds=10))),
        _mk_event(137, "reply.requested", "live-2", _iso(now - timedelta(seconds=5)), request_id="q1"),
    ]

    # 1) Remote Relay (`relay.app.create_app`) including cold `EventStore` restore
    relay_db = tmp_path / "remote_relay.sqlite"
    store = EventStore(relay_db)
    store.append(events, _iso(now))
    store.close()
    with TestClient(create_app(relay_db, collector_token="c-tok", viewer_tokens=("v-tok",))) as r_client:
        resp = r_client.get("/api/v1/snapshot", headers={"Authorization": "Bearer v-tok"})
        assert resp.status_code == 200
        r_snap = resp.json()
        _assert_android_snapshot_invariants(r_snap)
        assert len(r_snap["runs"]) == 102
        assert {"live-1", "live-2", "hist-134", "hist-035"}.issubset({r["run_id"] for r in r_snap["runs"]})
        assert "hist-034" not in {r["run_id"] for r in r_snap["runs"]}

    # 2) Desktop LAN Relay (`desktop_runtime.lan_server.create_lan_app`)
    lan_db = tmp_path / "lan_relay.sqlite"
    l_store = EventStore(lan_db)
    l_store.append(events, _iso(now))
    l_store.close()
    dev_id = str(uuid4())
    p_store = PairingStore(tmp_path / "pairings.sqlite", device_id=dev_id)
    offer = p_store.create_offer()
    cred = p_store._consume_offer(offer.secret, "Xiaomi 17 Pro", device_id=dev_id)
    with TestClient(create_lan_app(lan_db, pairing_store=p_store, device_id=dev_id)) as l_client:
        l_resp = l_client.get("/api/v1/snapshot", headers={"Authorization": f"Bearer {cred.viewer_token}"})
        assert l_resp.status_code == 200
        l_snap = l_resp.json()
        _assert_android_snapshot_invariants(l_snap)
        assert len(l_snap["runs"]) == 102
        assert l_snap["summary"]["total_runs"] == 102
