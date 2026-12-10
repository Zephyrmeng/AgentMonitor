"""Read-only loopback IPC fallback for sandboxed hooks (Codex / Claude / DSH workspace-write)."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from collector.hook_cli import INVALID_HOOK_TIME, hook_observed_at, observe_record
from collector._outbox_identity import (
    can_update_hook_turn, freeze_imported_payload, remember_hook_turn, store_hook_session,
)
from collector._hook_waits import TRACKED_SOURCES, WaitContext, requested_hints, validate_hints, waiting_state
from collector.outbox import Outbox, _parse_utc_epoch, _TERMINAL_STATES, profile_outbox_path
from collector.redactor import Redactor
from platform_adapters.process import is_pid_alive
from shared.protocol import run_identity, validate_event

from ._route_config import loopback_http_request, read_route_config
from .profiles import _read_json, read_runtime_state, routing_lock

_MAX_INGEST_EVENTS = 32
_MAX_INGEST_SESSIONS = 32
_WAIT_EVENTS = {
    "approval_requested": ("approval.requested", "approval.resolved"),
    "awaiting_reply": ("reply.requested", "reply.received"),
}
_KEYED_WAIT_EVENTS = frozenset(kind for pair in _WAIT_EVENTS.values() for kind in pair)
_ALLOWED_HOOK_STATES = frozenset({
    "running", "idle", "approval_requested", "awaiting_reply",
    "turn_ended", "completed", "failed", "cancelled", "deferred",
})
_SAFE_RAW_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SAFE_TOKEN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")


class HookRouteChanged(Exception):
    """The producer snapshot no longer belongs to the collecting route."""


def _preload_readonly_hook_sessions(outbox_file: Path, mem_queue: Outbox) -> None:
    if not outbox_file.is_file():
        return
    base_uri = outbox_file.resolve().as_uri()
    rows, waits = None, []
    for suffix in ("?mode=ro", "?mode=ro&immutable=1"):
        try:
            with closing(sqlite3.connect(base_uri + suffix, uri=True, timeout=0.08)) as ro_db:
                rows = ro_db.execute(
                    "SELECT run,identity,turn,closed,last_active_at,state,raw_session_id FROM hook_sessions"
                ).fetchall()
                if ro_db.execute("SELECT 1 FROM sqlite_master WHERE name='hook_waits'").fetchone():
                    waits = ro_db.execute("SELECT run,turn,kind,request,keys,tool,resolved FROM hook_waits").fetchall()
            break
        except Exception:
            continue
    if not rows:
        return
    with mem_queue.transaction():
        mem_queue.db.executemany(
            "INSERT OR REPLACE INTO hook_sessions"
            "(run,identity,turn,closed,last_active_at,state,raw_session_id) VALUES(?,?,?,?,?,?,?)",
            rows,
        )
        mem_queue.db.executemany("INSERT OR IGNORE INTO hook_waits VALUES(?,?,?,?,?,?,?)", waits)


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
        out[run_id] = {
            "run": run_id,
            "identity": ident,
            "turn": turn,
            "closed": bool(closed),
            "last_active_at": active_at,
            "state": state,
            "raw_session_id": raw_sid,
        }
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
    if (
        type(port) is not int or not (1 <= port <= 65535)
        or not isinstance(bearer, str) or not bearer
        or ipc.get("pid") != state.core_pid
        or ipc.get("launch_id") != state.launch_id
    ):
        return None
    return port, bearer


def deliver_hook_via_ipc(
    record: dict, source: str, state_path: Path, *, route_path: Path | None = None, timeout: float = 0.8,
    observed_state=None,
) -> bool:
    """Transform and redact a hook record in-memory, then POST proxy-free to local DesktopCore IPC."""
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
    ) as mem_queue:
        _preload_readonly_hook_sessions(outbox_file, mem_queue)
        before_sessions = _dump_hook_sessions(mem_queue)
        observe_record(record, source, redactor, mem_queue)
        events = [
            json.loads(body)
            for (body,) in mem_queue.db.execute("SELECT body FROM queue ORDER BY position").fetchall()
        ]
        after_sessions = _dump_hook_sessions(mem_queue)
        wait_hints = requested_hints(mem_queue.db, events)
    changed_sessions = [row for run_id, row in after_sessions.items() if before_sessions.get(run_id) != row]
    if not events and not changed_sessions:
        return True

    payload_bytes = json.dumps(
        {"profile_id": state.active_profile_id, "generation": state.generation,
         "launch_id": state.launch_id, "events": events, "hook_sessions": changed_sessions,
         **({"hook_wait_hints": wait_hints} if wait_hints else {})},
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


def _merge_hook_session(queue, session, starts, resolved_waits):
    run, identity, turn, closed, active_at, state, raw_sid = session
    current = queue.db.execute(
        "SELECT identity,turn,closed,last_active_at,state,raw_session_id FROM hook_sessions WHERE run=?", (run,),
    ).fetchone()
    current_turn = current[1] if current else None
    old_time = _parse_utc_epoch(current[3]) if current else None
    start_time = starts.get((run, turn))
    starts_turn = not closed and start_time is not None and (old_time is None or start_time >= old_time)
    if starts_turn and turn != current_turn:
        starts_turn = queue.db.execute(
            "SELECT 1 FROM hook_seen_turns WHERE run=? AND turn=?", (run, turn),
        ).fetchone() is None
    if not can_update_hook_turn(current_turn, turn, starts_turn=starts_turn):
        remember_hook_turn(queue.db, run, current_turn)
        return

    ident = json.loads(current[0] if current else identity)
    ident.update(queue.import_identity(run) or {})
    if current:
        raw_sid = current[5] or raw_sid
    if turn == current_turn:
        _, _, current_closed, current_active_at, current_state, _ = current
        new_time = _parse_utc_epoch(active_at)
        if old_time is not None and (new_time is None or new_time < old_time):
            active_at = current_active_at
            if not closed or (current_closed and current_state in _TERMINAL_STATES):
                state = current_state
        if current_closed:
            if not closed or state not in _TERMINAL_STATES:
                state = current_state if current_state in _TERMINAL_STATES else "turn_ended"
            closed = 1
    if not closed:
        active_wait = waiting_state(queue.db, run, turn)
        if active_wait:
            state = active_wait
        elif state in _WAIT_EVENTS:
            wait_kind, resolution = _WAIT_EVENTS[state]
            if (run, turn, resolution) in resolved_waits or queue.db.execute(
                "SELECT 1 FROM hook_waits WHERE run=? AND turn=? AND kind=? AND resolved>0 LIMIT 1",
                (run, turn, wait_kind),
            ).fetchone():
                state = "running"
    store_hook_session(queue.db, (run, json.dumps(ident), turn, closed, active_at, state, raw_sid), current_turn)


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

    controller = getattr(core, "controller", None)
    if controller is None:
        raise HookRouteChanged()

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
                rejected_runs = set()
                starts = {}
                resolved_waits = set()
                for ev in events:
                    payload = ev["payload"]
                    frozen = queue.import_identity(payload.get("run_id"))
                    if frozen:
                        ev = {**ev, "payload": freeze_imported_payload(payload, frozen)}
                    hint = None
                    kind = ev["event_type"]
                    request = payload.get("request_id")
                    if ev["payload"].get("source") in TRACKED_SOURCES or (request and kind in _KEYED_WAIT_EVENTS):
                        hint = validated_hints.get(ev["event_id"]) or WaitContext(
                            (request,) if request else (), None, explicit_request=bool(request),
                        )
                    new_start = kind == "turn.started" and queue.db.execute(
                        "SELECT 1 FROM queue WHERE id=?", (ev["event_id"],),
                    ).fetchone() is None
                    if queue.insert_imported(ev, hook_wait_hints=hint):
                        accepted.append(ev)
                        if hint is not None and kind in ("approval.resolved", "reply.received"):
                            resolved_waits.add((payload["run_id"], payload["turn_id"], kind))
                        if new_start:
                            key = (payload["run_id"], payload["turn_id"])
                            at = _parse_utc_epoch(ev["observed_at"])
                            starts[key] = max(at, starts.get(key, at))
                    else:
                        rejected_runs.add(payload.get("run_id"))
                for session in validated_sessions:
                    if session[0] not in rejected_runs:
                        _merge_hook_session(queue, session, starts, resolved_waits)
                # A sandbox batch can carry multiple starts but only its final session snapshot.
                for run, turn in starts:
                    if run not in rejected_runs:
                        remember_hook_turn(queue.db, run, turn)
            try:
                queue.db.execute("PRAGMA wal_checkpoint(PASSIVE)")
            except sqlite3.Error:
                pass

    _observe_lan_queue(core, st.active_profile_id, accepted)
    if accepted:
        from ._core_control_ops import core_observe_local_resolution
        core_observe_local_resolution(core, accepted)
    return {"accepted": len(accepted), "monitoring": True}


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
            max_row = queue.db.execute("SELECT COALESCE(MAX(position), 0) FROM queue").fetchone()
            prev_max = int(max_row[0]) if max_row else 0
            observe_record(record, source, redactor, queue, observed_at=observed_at)
            rows = queue.db.execute(
                "SELECT body FROM queue WHERE position > ? ORDER BY position", (prev_max,),
            ).fetchall()
            for (body,) in rows:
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
