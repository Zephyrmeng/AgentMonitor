"""Read-only loopback IPC fallback for sandboxed hooks (Codex / Claude / DSH workspace-write)."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from collector._antigravity_swarm_store import (
    apply_ipc_swarm_settled_in_tx, apply_preloaded_swarm_state, export_ipc_swarm_settled_delta,
    preload_swarm_state_ro, remap_reopened_event_in_tx, snapshot_swarm_settled, validate_ipc_swarm_settled,
)
from collector.hook_cli import INVALID_HOOK_TIME, hook_observed_at, observe_record
from collector._hook_session_sync import SessionSync
from collector._outbox_identity import freeze_imported_payload, seen_event
from collector._win_codex_liveness import (
    apply_ipc_host_leases_in_tx, build_ipc_host_leases, validate_ipc_host_leases,
)
from collector._hook_waits import (
    TERMINALS, TRACKED_SOURCES, WAIT_EVENTS, WaitContext, _RUN_TERMINALS, import_terminal, requested_hints,
    terminal_rejected, validate_hints,
)
from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor
from platform_adapters.process import is_pid_alive
from shared.protocol import run_identity, validate_event

from ._agent_opt_out import is_source_opted_out
from ._route_config import loopback_http_request, read_route_config
from .profiles import _read_json, read_runtime_state, routing_lock

_MAX_INGEST_EVENTS = 32
_MAX_INGEST_SESSIONS = 32
_ALLOWED_HOOK_STATES = frozenset({
    "running", "idle", "approval_requested", "awaiting_reply",
    "turn_ended", "completed", "failed", "cancelled", "deferred", "unknown",
})
_SAFE_RAW_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SAFE_TOKEN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")


class HookRouteChanged(Exception):
    """The producer snapshot no longer belongs to the collecting route."""


def _preload_readonly_hook_sessions(outbox_file: Path, mem_queue: Outbox) -> None:
    if not outbox_file.is_file():
        return
    base_uri = outbox_file.resolve().as_uri()
    rows, waits, orders, swarm_state = None, [], [], None
    for suffix in ("?mode=ro", "?mode=ro&immutable=1"):
        try:
            with closing(sqlite3.connect(base_uri + suffix, uri=True, timeout=0.08)) as ro_db:
                rows = ro_db.execute(
                    "SELECT run,identity,turn,closed,last_active_at,state,raw_session_id FROM hook_sessions"
                ).fetchall()
                if ro_db.execute("SELECT 1 FROM sqlite_master WHERE name='hook_waits'").fetchone():
                    columns = {row[1] for row in ro_db.execute("PRAGMA table_info(hook_waits)")}
                    opening = "opened" if "opened" in columns else "NULL"
                    waits = ro_db.execute(f"SELECT run,turn,kind,request,keys,tool,resolved,{opening} FROM hook_waits").fetchall()
                if ro_db.execute("SELECT 1 FROM sqlite_master WHERE name='hook_unkeyed_order'").fetchone():
                    orders = ro_db.execute("SELECT run,turn,kind,producer,epoch,seq,observed_at FROM hook_unkeyed_order").fetchall()
                swarm_state = preload_swarm_state_ro(ro_db)
            break
        except Exception:
            continue
    if rows is None:
        return
    with mem_queue.transaction():
        mem_queue.db.executemany(
            "INSERT OR REPLACE INTO hook_sessions"
            "(run,identity,turn,closed,last_active_at,state,raw_session_id) VALUES(?,?,?,?,?,?,?)",
            rows,
        )
        mem_queue.db.executemany("INSERT OR IGNORE INTO hook_waits(run,turn,kind,request,keys,tool,resolved,opened) "
                                 "VALUES(?,?,?,?,?,?,?,?)", waits)
        mem_queue.db.executemany("INSERT INTO hook_unkeyed_order VALUES(?,?,?,?,?,?,?)", orders)
        apply_preloaded_swarm_state(mem_queue.db, swarm_state)


def _dump_hook_sessions(queue: Outbox) -> dict[str, dict]:
    rows = queue.db.execute(
        "SELECT run,identity,turn,closed,last_active_at,state,raw_session_id FROM hook_sessions"
    ).fetchall()
    out: dict[str, dict] = {}
    for run_id, raw_ident, turn, closed, active_at, state, raw_sid in rows:
        try:
            ident = json.loads(raw_ident)
        except ValueError:
            continue
        out[run_id] = {"run": run_id, "identity": ident, "turn": turn, "closed": bool(closed),
                       "last_active_at": active_at, "state": state, "raw_session_id": raw_sid}
    return out


def _resolve_ipc_endpoint(state_path: Path, state, *, route_path: Path | None = None) -> tuple[int, str] | None:
    if route_path is not None:
        rdoc = read_route_config(route_path)
        if isinstance(rdoc, dict):
            r_port, r_bearer = rdoc.get("ipc_port"), rdoc.get("ipc_bearer")
            if type(r_port) is int and 1 <= r_port <= 65535 and isinstance(r_bearer, str) and r_bearer:
                return r_port, r_bearer
    cand_route = Path(state_path).with_name("route.json")
    rdoc = read_route_config(cand_route)
    if isinstance(rdoc, dict):
        r_port, r_bearer = rdoc.get("ipc_port"), rdoc.get("ipc_bearer")
        if (
            type(r_port) is int and 1 <= r_port <= 65535
            and isinstance(r_bearer, str) and r_bearer
            and (not rdoc.get("pid") or rdoc.get("pid") == state.core_pid)
        ):
            return r_port, r_bearer
    ipc_path = Path(state_path).with_name("ipc-runtime.json")
    if not ipc_path.is_file():
        return None
    ipc = _read_json(ipc_path)
    if not isinstance(ipc, dict):
        return None
    port, bearer = ipc.get("port"), ipc.get("bearer")
    if (type(port) is not int or not (1 <= port <= 65535) or not isinstance(bearer, str) or not bearer
            or ipc.get("pid") != state.core_pid or ipc.get("launch_id") != state.launch_id):
        return None
    return port, bearer


def deliver_hook_via_ipc(
    record: dict, source: str, state_path: Path, *, route_path: Path | None = None, timeout: float = 0.8,
    observed_state=None,
) -> bool:
    """Transform and redact a hook record in-memory, then POST proxy-free to local DesktopCore IPC."""
    if is_source_opted_out(Path(state_path).parent, source):
        return True
    state = observed_state if observed_state is not None else read_runtime_state(state_path)
    if not state.collection_enabled or not state.active_profile_id or not is_pid_alive(state.core_pid):
        return False
    resolved_ipc = _resolve_ipc_endpoint(state_path, state, route_path=route_path)
    if resolved_ipc is None:
        return False
    port, bearer = resolved_ipc
    mapping = _read_json(state.mapping_path)
    if not isinstance(mapping, dict):
        return False
    redactor = Redactor(mapping)
    outbox_file = profile_outbox_path(state.profiles_root, state.active_profile_id)
    with Outbox(
        ":memory:", redactor.config.get("max_queue_size", 4096), producer_id="desktop-collector",
        defer_terminal_waits=True,  # Only the core can expand a terminal against authoritative waits.
    ) as mem_queue:
        _preload_readonly_hook_sessions(outbox_file, mem_queue)
        before_sessions, before_settled = _dump_hook_sessions(mem_queue), snapshot_swarm_settled(mem_queue.db)
        observe_record(record, source, redactor, mem_queue)
        events = [json.loads(b) for (b,) in mem_queue.db.execute("SELECT body FROM queue ORDER BY position").fetchall()]
        after_sessions = _dump_hook_sessions(mem_queue)
        wait_hints = requested_hints(mem_queue.db, events)
        settled_ipc = export_ipc_swarm_settled_delta(mem_queue.db, before_settled)
    changed_sessions = [row for run_id, row in after_sessions.items() if before_sessions.get(run_id) != row]
    if not events and not changed_sessions and not settled_ipc:
        return True
    host_leases = build_ipc_host_leases(changed_sessions, source)
    payload_bytes = json.dumps(
        {"profile_id": state.active_profile_id, "generation": state.generation,
         "launch_id": state.launch_id, "events": events, "hook_sessions": changed_sessions,
         **({"hook_wait_hints": wait_hints} if wait_hints else {}),
         **({"hook_host_leases": host_leases} if host_leases else {}),
         **({"hook_swarm_settled": settled_ipc} if settled_ipc else {})},
        separators=(",", ":"),
    ).encode("utf-8")
    status, _ = loopback_http_request(
        port, "POST", "/ipc/v1/hooks/ingest", bearer, payload_bytes, timeout=timeout,
    )
    return 200 <= status < 300


def _validate_hook_session_entry(entry: object) -> tuple[str, str, str, int, str | None, str | None, str | None]:
    if not isinstance(entry, dict):
        raise ValueError("Invalid hook session entry.")
    allowed_keys = {"run", "identity", "turn", "closed", "last_active_at", "state", "raw_session_id"}
    if set(entry.keys()) - allowed_keys:
        raise ValueError("Unexpected field in hook session entry.")
    run_id = entry.get("run")
    turn_id = entry.get("turn")
    ident = entry.get("identity")
    closed = entry.get("closed")
    active_at = entry.get("last_active_at")
    state = entry.get("state")
    raw_sid = entry.get("raw_session_id")
    if not isinstance(run_id, str) or not _SAFE_TOKEN_ID.fullmatch(run_id):
        raise ValueError("Invalid hook session run_id.")
    if not isinstance(turn_id, str) or not _SAFE_TOKEN_ID.fullmatch(turn_id):
        raise ValueError("Invalid hook session turn_id.")
    if not isinstance(ident, dict) or ident.get("run_id") != run_id:
        raise ValueError("Invalid hook session identity.")
    core_ident = run_identity(ident)
    caps = ident.get("capabilities")
    if not isinstance(caps, dict) or set(ident.keys()) != (set(core_ident.keys()) | {"capabilities"}):
        raise ValueError("Invalid hook session frozen identity fields.")
    if type(closed) is not bool:
        raise ValueError("Invalid hook session closed flag.")
    if active_at is not None and (not isinstance(active_at, str) or not (1 <= len(active_at) <= 64)):
        raise ValueError("Invalid hook session timestamp.")
    if state is not None and (not isinstance(state, str) or state not in _ALLOWED_HOOK_STATES):
        raise ValueError("Invalid hook session state.")
    if raw_sid is not None and (not isinstance(raw_sid, str) or not _SAFE_RAW_SESSION_ID.fullmatch(raw_sid)):
        raise ValueError("Invalid hook session raw_session_id.")
    return (
        run_id, json.dumps(ident, separators=(",", ":"), sort_keys=True),
        turn_id, int(closed), active_at, state, raw_sid,
    )


def _observe_lan_queue(core, profile_id, events):
    mirror = getattr(core, "_board_mirror", None)
    if mirror is not None and events and core.settings.get("lan_profile_id") == profile_id:
        mirror.observe_batch(events, profile_id=profile_id)


def _terminal_batch(events):
    """Hold contiguous pre-expanded resolutions until their terminal is checked against live authority."""
    companions = {}
    run_group, contiguous = None, []
    for index, ev in enumerate(events):
        kind, p = ev["event_type"], ev["payload"]
        group = (p.get("run_id"), ev["observed_at"])
        if kind in ("approval.resolved", "reply.received"):
            contiguous = [*contiguous, index] if group == run_group else [index]
            run_group = group
        elif kind in TERMINALS:
            if group == run_group:
                if kind in _RUN_TERMINALS:
                    companions[index] = contiguous
                else:
                    # A turn-level terminal can only pre-expand resolutions for its own turn.
                    tail = []
                    for pos in reversed(contiguous):
                        if events[pos]["payload"].get("turn_id") != p.get("turn_id"):
                            break
                        tail.append(pos)
                    companions[index] = list(reversed(tail))
            else:
                companions[index] = []
            run_group, contiguous = None, []
        else:
            run_group, contiguous = None, []
    deferred = {index for prefix in companions.values() for index in prefix}
    for index, ev in enumerate(events):
        if index in deferred:
            continue
        # The host re-expands companions against its own pending requests.
        yield ev, len(companions.get(index, ()))


def _check_queued_import(queue, event):
    """A retry can carry either the wire payload or its original, pre-freeze identity."""
    body, = queue.db.execute("SELECT body FROM queue WHERE id=?", (event["event_id"],)).fetchone()
    queued = json.loads(body)
    if queued == event:
        return
    payload = event["payload"]
    frozen = queue.import_identity(payload.get("run_id"))
    if not frozen or queued != {**event, "payload": freeze_imported_payload(payload, frozen)}:
        raise ValueError("Conflicting event ID")


def ingest_sandbox_hook_payload(core, data: dict) -> dict:
    """Validate V1 events from sandboxed hooks and append them to the active DesktopCore Outbox."""
    if not isinstance(data, dict):
        raise ValueError("Invalid hook ingest payload.")
    events = data.get("events")
    raw_sessions = data.get("hook_sessions", [])
    if not isinstance(events, list) or len(events) > _MAX_INGEST_EVENTS:
        raise ValueError("Invalid hook ingest events list.")
    if not isinstance(raw_sessions, list) or len(raw_sessions) > _MAX_INGEST_SESSIONS:
        raise ValueError("Invalid hook ingest sessions list.")
    for ev in events:
        if not isinstance(ev, dict):
            raise ValueError("Hook event must be a JSON object.")
        validate_event(ev)
    validated_sessions = [_validate_hook_session_entry(item) for item in raw_sessions]
    hints = data.get("hook_wait_hints", {})
    requests = {ev["event_id"]: ev["payload"]["request_id"] for ev in events
                if ev["event_type"] in ("approval.requested", "reply.requested")}
    if not isinstance(hints, dict) or hints.keys() - requests.keys():
        raise ValueError("Invalid hook wait correlation metadata.")
    validated_hints = {key: validate_hints(hint, requests[key]) for key, hint in hints.items()}
    validated_leases = validate_ipc_host_leases(data.get("hook_host_leases", {}), max_entries=_MAX_INGEST_SESSIONS)
    validated_settled = validate_ipc_swarm_settled(data.get("hook_swarm_settled", {}), max_entries=_MAX_INGEST_SESSIONS)

    controller = getattr(core, "controller", None)
    if controller is None:
        raise HookRouteChanged()
    data_dir = getattr(core, "data_dir", None) or controller.state_path.parent
    raw_sids = {}
    deferred = set()
    session_meta: dict[str, tuple[str, str | None]] = {}
    opted_out_runs: set[str] = set()
    for run, ident_json, turn, closed_flag, at, state, sid in validated_sessions:
        if is_source_opted_out(data_dir, json.loads(ident_json).get("source")):
            opted_out_runs.add(run)
            continue
        if not closed_flag:
            session_meta[run] = (turn, at)
        if sid:
            raw_sids.setdefault(run, sid)
        if state == "deferred":
            deferred.add((run, turn, at))

    accepted: list[dict] = []
    with routing_lock(controller.state_path, timeout=0.5):
        st = controller.state
        if (not core.monitoring or not st.collection_enabled or not st.active_profile_id
                or data.get("profile_id") != st.active_profile_id
                or type(data.get("generation")) is not int or data["generation"] != st.generation
                or data.get("launch_id") != st.launch_id):
            raise HookRouteChanged()
        mapping = _read_json(st.mapping_path)
        capacity = mapping.get("max_queue_size", 4096) if isinstance(mapping, dict) else 4096
        outbox_path = profile_outbox_path(st.profiles_root, st.active_profile_id)
        outbox_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with Outbox(outbox_path, capacity, producer_id="desktop-collector", timeout=0.25) as queue:
            with queue.transaction():
                terminal_batch = any(ev["event_type"] in TERMINALS for ev in events)
                conflicted_ids = set()
                supplied_resolutions = set()
                acknowledged = 0
                rejected_runs = set(opted_out_runs)
                backfill_turns: dict[str, str] = {}
                replace_lease_runs: set[str] = set()
                lease_ts_us: dict[str, int] = {}

                def _on_projected(_db, p_run, _ident, p_turn, p_closed, _sw, p_replace, p_backfill, p_us=0):
                    if p_closed:
                        backfill_turns.pop(p_run, None)
                        replace_lease_runs.discard(p_run)
                        lease_ts_us.pop(p_run, None)
                    elif isinstance(p_run, str) and isinstance(p_turn, str) and p_turn:
                        if p_replace:
                            backfill_turns[p_run] = p_turn
                            replace_lease_runs.add(p_run)
                            lease_ts_us[p_run] = max(lease_ts_us.get(p_run, p_us), p_us)
                        elif p_backfill:
                            backfill_turns[p_run] = p_turn
                            lease_ts_us.setdefault(p_run, p_us)

                for ev, skipped in _terminal_batch(events):
                    ev = remap_reopened_event_in_tx(queue.db, ev)
                    payload = ev["payload"]
                    run, turn = payload.get("run_id"), payload.get("turn_id")
                    if is_source_opted_out(data_dir, payload.get("source")):
                        acknowledged += 1 + skipped
                        rejected_runs.add(run)
                        continue
                    eid, kind = ev["event_id"], ev["event_type"]
                    status = queue.import_status(ev)
                    if status == "queued":
                        _check_queued_import(queue, ev)
                    if status in ("queued", "seen", "blocked") or seen_event(queue.db, eid):
                        acknowledged += 1 + skipped
                        continue
                    resolution = kind in ("approval.resolved", "reply.received")
                    if status == "conflict":
                        # Preserve the original envelope when space permits, never evicting real work.
                        queue._insert(ev, conflict=True, clash=True)
                        acknowledged += 1 + skipped
                        continue
                    else:
                        frozen = queue.import_identity(run)
                        if frozen:
                            ev = {**ev, "payload": freeze_imported_payload(payload, frozen)}
                        hint = None
                        request = payload.get("request_id")
                        if ev["payload"].get("source") in TRACKED_SOURCES or kind in WAIT_EVENTS:
                            hint = validated_hints.get(eid) or WaitContext(
                                (request,) if request else (), None, explicit_request=bool(request),
                            )
                        session = SessionSync(
                            raw_sids.get(run), (run, turn, ev["observed_at"]) in deferred, _on_projected,
                        )
                        if kind in TERMINALS:
                            if terminal_rejected(queue.db, kind, run, turn):
                                conflicted_ids.add(eid)
                            _, written = import_terminal(queue, ev, hint, session=session, reserved=len(supplied_resolutions))
                        else:
                            written = [ev] if queue.insert_imported(ev, hook_wait_hints=hint, session=session) else []
                    if written:
                        accepted.extend(written)
                        if skipped:
                            acknowledged += max(0, skipped - max(0, len(written) - 1))
                        if terminal_batch and resolution:
                            supplied_resolutions.add(ev["event_id"])
                    elif terminal_batch:
                        # The subprocess may already have supplied some of this terminal's resolutions.
                        queue.db.rollback()
                        queue._count("rejected_hook_settlement")
                        return {"accepted": 0, "monitoring": True}
                    else:
                        rejected_runs.add(payload.get("run_id"))
                projected_runs = {ev["payload"].get("run_id") for ev in accepted}
                for run, sid in raw_sids.items():
                    if run not in rejected_runs and (not events or run in projected_runs):
                        queue.db.execute("UPDATE hook_sessions SET raw_session_id=? "
                                         "WHERE run=? AND raw_session_id IS NULL", (sid, run))
                if events:
                    allowed_lease_runs, expected_turns, replace_runs = set(backfill_turns), backfill_turns, replace_lease_runs
                else:
                    allowed_lease_runs, expected_turns, replace_runs = set(), {}, set()
                    for run, (s_turn, s_at) in session_meta.items():
                        row = queue.db.execute(
                            "SELECT turn, last_active_at FROM hook_sessions WHERE run=? AND closed=0", (run,)
                        ).fetchone()
                        if row and row[0] == s_turn and (not row[1] or (s_at is not None and s_at >= row[1])):
                            allowed_lease_runs.add(run)
                            expected_turns[run] = s_turn
                effective_leases = {} if is_source_opted_out(data_dir, "codex") else validated_leases
                apply_ipc_host_leases_in_tx(
                    queue.db, effective_leases, rejected_runs=rejected_runs, allowed_runs=allowed_lease_runs,
                    expected_turns=expected_turns, replace_runs=replace_runs, lease_timestamps_us=lease_ts_us,
                )
                apply_ipc_swarm_settled_in_tx(
                    queue.db, validated_settled, accepted, rejected_runs=rejected_runs, conflicted_ids=conflicted_ids,
                )
            try:
                queue.db.execute("PRAGMA wal_checkpoint(PASSIVE)")
            except sqlite3.Error:
                pass

    _observe_lan_queue(core, st.active_profile_id, accepted)
    local_events = [ev for ev in accepted if ev["event_id"] not in conflicted_ids]
    if local_events:
        from ._core_control_ops import core_observe_local_resolution
        core_observe_local_resolution(core, local_events)
    return {"accepted": acknowledged + len(accepted), "monitoring": True}


_RAW_ALLOWED_SOURCES = frozenset({
    "codex", "codex_cli", "codex_desktop", "claude", "claude_code", "antigravity",
    "workbuddy", "codebuddy", "cbc", "kimi", "kimi_code", "zcode", "qwen", "qwen_code", "qcode",
    "qoder", "qoder_cli", "qoder-cn", "qoder_cn", "qodercn", "qoderclicn",
    "dsh", "deepseek", "deepseek_harness", "deepseek-harness",
})


def ingest_raw_hook_record(core, data: dict) -> dict:
    """Redact and observe an in-process plugin record (e.g. `@agent-monitor/dsh-observer`) over loopback IPC."""
    if not isinstance(data, dict):
        raise ValueError("Invalid raw hook payload.")
    source = data.get("source")
    record = data.get("record")
    if not isinstance(source, str) or source not in _RAW_ALLOWED_SOURCES or not isinstance(record, dict):
        raise ValueError("Invalid raw hook source or record.")

    controller = getattr(core, "controller", None)
    if not core.monitoring or controller is None or not controller.state.collection_enabled:
        return {"accepted": 0, "monitoring": False}
    data_dir = getattr(core, "data_dir", None) or controller.state_path.parent
    if is_source_opted_out(data_dir, source):
        return {"accepted": 0, "monitoring": True}

    new_events: list[dict] = []
    with routing_lock(controller.state_path, timeout=0.5):
        st = controller.state
        if not st.collection_enabled or not st.active_profile_id:
            return {"accepted": 0, "monitoring": False}
        mapping = _read_json(st.mapping_path)
        if not isinstance(mapping, dict):
            return {"accepted": 0, "monitoring": False}
        redactor = Redactor(mapping)
        capacity = redactor.config.get("max_queue_size", 4096)
        outbox_path = profile_outbox_path(st.profiles_root, st.active_profile_id)
        outbox_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        observed_at = hook_observed_at(record)
        raw_clock = None
        if source in {"deepseek_harness", "dsh", "deepseek", "deepseek-harness"} and observed_at not in (None, INVALID_HOOK_TIME):
            raw_clock = lambda: observed_at
        with Outbox(outbox_path, capacity, producer_id="desktop-collector", timeout=0.25, clock=raw_clock) as queue:
            prev_ids = {eid for (eid,) in queue.db.execute("SELECT id FROM queue").fetchall()}
            observe_record(record, source, redactor, queue, observed_at=observed_at)
            rows = queue.db.execute("SELECT id, body FROM queue ORDER BY position").fetchall()
            for eid, body in rows:
                if eid in prev_ids:
                    continue
                try:
                    new_events.append(json.loads(body))
                except ValueError:
                    continue
            try:
                queue.db.execute("PRAGMA wal_checkpoint(PASSIVE)")
            except sqlite3.Error:
                pass

    _observe_lan_queue(core, st.active_profile_id, new_events)
    from ._core_control_ops import core_observe_raw_hook_settlement
    core_observe_raw_hook_settlement(core, source, record, new_events, settled_at=observed_at)
    return {"accepted": len(new_events), "monitoring": True}
