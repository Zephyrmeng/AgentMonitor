"""Native Antigravity Swarm state evaluation, 2s lookup cache, and paired Outbox recovery."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import stat
import threading
import time

from collector._antigravity_swarm_signals import (
    MAX_SWARM_JSON_BYTES,
    AntigravityLocalMetadata,
    SwarmClusterSnapshot,
    SwarmMemberInfo,
    antigravity_candidate_dirs,
    default_hook_owned_by_instance,
    extract_workspace_path,
    is_auxiliary_member_name,
    is_safe_ag_id,
    is_source_opted_out,
    parse_db_epoch,
    probe_daemons_alive,
    read_board_signals,
    read_db_rows_by_cid,
    read_json_dict_safe,
    read_pbtxt_title,
)
from collector._antigravity_swarm_store import (
    clear_reopened_turn,
    clear_swarm_settled,
    evaluate_watermark_triggers,
    get_swarm_settled,
    record_reopened_turn,
    record_swarm_settled,
)
from collector._outbox_identity import _parse_utc_epoch
from collector.local_titles_extra import _safe_child
from collector.redactor import Redactor, alias, sanitize_display_text

_MAX_BRAIN_SCAN = 64
_SWARM_CACHE_TTL_S = 2.0
_SWARM_RING_GRACE_S = 45.0
_SWARM_STALL_TIMEOUT_S = 600.0
_DAEMON_OFFLINE_GRACE_S = 15.0
_DETAIL_UPDATE_THROTTLE_S = 5.0
_EXPLICIT_CLOSED_STATES = frozenset({"cancelled", "failed", "completed"})

_SWARM_CACHE_LOCK = threading.Lock()
_SWARM_CACHE: dict[str, tuple[float, dict[str, SwarmClusterSnapshot], dict[str, tuple[SwarmClusterSnapshot, SwarmMemberInfo]]]] = {}

__all__ = [
    "AntigravityLocalMetadata",
    "SwarmClusterSnapshot",
    "SwarmMemberInfo",
    "antigravity_candidate_dirs",
    "invalidate_antigravity_swarm_cache",
    "is_safe_ag_id",
    "is_source_opted_out",
    "lookup_antigravity_in_dir",
    "reconcile_antigravity_swarm_session",
    "sync_active_antigravity_swarms",
]


def invalidate_antigravity_swarm_cache() -> None:
    with _SWARM_CACHE_LOCK:
        _SWARM_CACHE.clear()


def _member_from_db(name: str, mcid: str, role: str, entry: dict, db_row: dict, latest_epochs: list[float]) -> SwarmMemberInfo:
    is_aux = role != "coordinator" and is_auxiliary_member_name(name)
    st_raw = db_row.get("status")
    st_str = st_raw.strip() if isinstance(st_raw, str) and st_raw.strip() else None
    if not is_aux and (mod_ts := parse_db_epoch(db_row.get("last_modified_time"))) is not None:
        latest_epochs.append(mod_ts)
    return SwarmMemberInfo(
        name=sanitize_display_text(name, max_len=48) or name, conversation_id=mcid, role=role,
        wake_mode=entry.get("wake_mode") if isinstance(entry.get("wake_mode"), str) else None,
        killed=bool(entry.get("killed") is True or db_row.get("killed") in (1, True)),
        is_auxiliary=is_aux, db_status=st_str, not_fully_idle=bool(db_row.get("not_fully_idle") in (1, True)),
    )


def _build_cluster_snapshot(
    coord_cid: str, swarm_dir: Path, members_doc: dict, db_rows: dict[str, dict], daemons_alive: bool | None, now_ts: float,
) -> SwarmClusterSnapshot | None:
    raw_members = members_doc.get("members")
    if not isinstance(raw_members, dict) or not raw_members:
        return None
    swarm_doc = read_json_dict_safe(_safe_child(swarm_dir, "swarm.json"), MAX_SWARM_JSON_BYTES)
    raw_sid = swarm_doc.get("swarm_id") if isinstance(swarm_doc, dict) else None
    swarm_id = raw_sid if is_safe_ag_id(raw_sid) else coord_cid
    coord_db = db_rows.get(swarm_id, {})
    title = sanitize_display_text(members_doc.get("title"), max_len=80) or sanitize_display_text(coord_db.get("title"), max_len=80)

    roster_board_epochs: list[float] = []
    coord_epochs: list[float] = []
    members_mtime: float | None = None
    try:
        members_mtime = float(os.lstat(swarm_dir / "members.json").st_mtime)
        roster_board_epochs.append(members_mtime)
    except OSError:
        pass
    members_by_cid = {swarm_id: _member_from_db("coordinator", swarm_id, "coordinator", {}, coord_db, coord_epochs)}
    business_names: set[str] = set()
    for raw_name, entry in raw_members.items():
        if not isinstance(raw_name, str) or not raw_name.strip() or not isinstance(entry, dict):
            continue
        name = raw_name.strip()
        mcid = entry.get("conversation_id") if is_safe_ag_id(entry.get("conversation_id")) else (swarm_id if name == "coordinator" else None)
        if not is_safe_ag_id(mcid):
            continue
        role = "coordinator" if (name == "coordinator" or entry.get("role") == "coordinator" or mcid == swarm_id) else "worker"
        target_epochs = coord_epochs if role == "coordinator" else roster_board_epochs
        minfo = _member_from_db(name, mcid, role, entry, db_rows.get(mcid, {}), target_epochs)
        members_by_cid[mcid] = minfo
        if role != "coordinator" and not minfo.is_auxiliary:
            business_names.add(name)

    board_nonempty, _, assign_seq, assign_epoch, biz_board_epoch, done_seq, done_epoch = read_board_signals(
        swarm_dir, business_names,
    )
    roster_board_epochs.extend(ts for ts in (biz_board_epoch, assign_epoch, done_epoch) if ts is not None)
    last_roster_board_epoch = max(roster_board_epochs) if roster_board_epochs else None
    user_input_epoch = parse_db_epoch(coord_db.get("last_user_input_time"))
    all_epochs = [*roster_board_epochs, *coord_epochs, *([user_input_epoch] if user_input_epoch is not None else [])]
    latest_activity = max(all_epochs) if all_epochs else None

    coord_info = members_by_cid[swarm_id]
    biz_workers = [m for m in members_by_cid.values() if m.role != "coordinator" and not m.is_auxiliary]
    live_biz = [m for m in biz_workers if not m.killed]
    total_cnt = len(live_biz)
    daemon_dead = daemons_alive is False and (latest_activity is None or (now_ts - latest_activity) >= _DAEMON_OFFLINE_GRACE_S)
    stalled = latest_activity is None or (now_ts - latest_activity) >= _SWARM_STALL_TIMEOUT_S

    # Never fall back to members_mtime when board.jsonl is non-empty (e.g. filled by auxiliary monitor posts).
    ring_ref_epoch = biz_board_epoch if biz_board_epoch is not None else (None if board_nonempty else members_mtime)
    actual_biz_running = 0
    ringing_biz = 0
    if not daemon_dead and not stalled:
        for m in live_biz:
            if m.db_status == "CASCADE_RUN_STATUS_RUNNING" or m.not_fully_idle:
                actual_biz_running += 1
            elif (
                m.wake_mode == "working"
                and m.db_status != "CASCADE_RUN_STATUS_IDLE"
                and ring_ref_epoch is not None
                and (now_ts - ring_ref_epoch) < _SWARM_RING_GRACE_S
            ):
                ringing_biz += 1
    active_cnt = actual_biz_running + ringing_biz
    coord_running = not (daemon_dead or stalled) and (
        coord_info.db_status == "CASCADE_RUN_STATUS_RUNNING" or coord_info.not_fully_idle
    )
    eff_done_epoch = done_epoch if done_epoch is not None else biz_board_epoch
    killed_settled = (
        len(biz_workers) > 0
        and total_cnt == 0
        and not coord_running
        and (
            user_input_epoch is None
            or (
                last_roster_board_epoch is not None
                and (last_roster_board_epoch >= user_input_epoch or int(last_roster_board_epoch) == int(user_input_epoch))
            )
        )
    )
    done_covers_input = (
        user_input_epoch is None
        or eff_done_epoch is None
        or eff_done_epoch >= user_input_epoch
        or (not coord_running and actual_biz_running == 0 and int(eff_done_epoch) == int(user_input_epoch))
    )
    settled = killed_settled or (done_seq > 0 and done_seq >= assign_seq and done_covers_input)
    if coord_info.killed:
        is_active, target_kind, detail = False, "run.cancelled", None
    elif daemon_dead or daemons_alive is False:
        is_active, target_kind, detail = False, ("turn.ended" if settled else "run.idle"), None
    elif stalled:
        is_active, target_kind, detail = False, ("turn.ended" if settled else "run.idle"), None
    elif settled and actual_biz_running == 0 and not coord_running:
        is_active, target_kind, detail = False, "turn.ended", None
    elif active_cnt > 0 or coord_running:
        is_active, target_kind = True, "run.observed"
        detail = (
            f"Swarm 协同 · {active_cnt}/{total_cnt} 成员运行中" if (total_cnt > 0 and active_cnt > 0)
            else (f"Swarm 协同 · 主控编排中（{total_cnt} 成员）" if total_cnt > 0 else "Swarm 协同 · 编排准备中")
        )
    else:
        is_active, target_kind = True, "run.observed"
        detail = f"Swarm 协同 · 等待成员响应（{total_cnt} 成员）" if total_cnt > 0 else "Swarm 协同 · 编排准备中"
    return SwarmClusterSnapshot(
        swarm_id=swarm_id, title=title, members_by_cid=members_by_cid,
        active_worker_count=active_cnt, total_worker_count=total_cnt,
        last_done_seq=done_seq, last_assign_seq=assign_seq, last_board_epoch=biz_board_epoch,
        latest_activity_epoch=latest_activity,
        coordinator_workspace_path=extract_workspace_path(coord_db.get("workspace_uris")),
        is_active=is_active, coordinator_target_kind=target_kind, activity_detail=detail,
        last_assign_epoch=assign_epoch, last_done_epoch=eff_done_epoch, coord_user_input_epoch=user_input_epoch,
        settled=settled, daemon_dead=bool(daemon_dead or daemons_alive is False), is_stalled=stalled,
    )


def _scan_swarms_in_dir(
    base: Path, now_ts: float, *, force_refresh: bool = False,
) -> tuple[dict[str, SwarmClusterSnapshot], dict[str, tuple[SwarmClusterSnapshot, SwarmMemberInfo]]]:
    key, now_mono = str(base), time.monotonic()
    if not force_refresh:
        with _SWARM_CACHE_LOCK:
            if (cached := _SWARM_CACHE.get(key)) is not None and now_mono < cached[0]:
                return cached[1], cached[2]
    brain_dir = _safe_child(base, "brain")
    if brain_dir is None or not brain_dir.is_dir():
        return {}, {}
    scored: list[tuple[float, str]] = []
    try:
        for entry in os.scandir(brain_dir):
            if is_safe_ag_id(entry.name):
                try:
                    st = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode):
                        scored.append((float(st.st_mtime), entry.name))
                except OSError:
                    continue
    except OSError:
        return {}, {}
    scored.sort(reverse=True)
    candidates: list[tuple[str, Path, dict]] = []
    needed_cids: set[str] = set()
    for _, coord_cid in scored[:_MAX_BRAIN_SCAN]:
        swarm_dir = _safe_child(brain_dir, coord_cid, ".system_generated", "swarm")
        members_doc = read_json_dict_safe(_safe_child(swarm_dir, "members.json") if swarm_dir else None, MAX_SWARM_JSON_BYTES)
        if swarm_dir is None or not isinstance(members_doc, dict) or not isinstance(members_doc.get("members"), dict):
            continue
        needed_cids.add(coord_cid)
        needed_cids.update(
            item["conversation_id"] for item in members_doc["members"].values()
            if isinstance(item, dict) and is_safe_ag_id(item.get("conversation_id"))
        )
        candidates.append((coord_cid, swarm_dir, members_doc))
    if not candidates:
        with _SWARM_CACHE_LOCK:
            _SWARM_CACHE[key] = (now_mono + _SWARM_CACHE_TTL_S, {}, {})
        return {}, {}
    db_rows, daemons_alive = read_db_rows_by_cid(base, needed_cids), probe_daemons_alive(base)
    by_swarm: dict[str, SwarmClusterSnapshot] = {}
    by_member: dict[str, tuple[SwarmClusterSnapshot, SwarmMemberInfo]] = {}
    for coord_cid, swarm_dir, members_doc in candidates:
        if (snap := _build_cluster_snapshot(coord_cid, swarm_dir, members_doc, db_rows, daemons_alive, now_ts)) is not None:
            by_swarm[snap.swarm_id] = snap
            for mcid, minfo in snap.members_by_cid.items():
                if (prev := by_member.get(mcid)) is None or (snap.is_active and not prev[0].is_active):
                    by_member[mcid] = (snap, minfo)
    with _SWARM_CACHE_LOCK:
        _SWARM_CACHE[key] = (now_mono + _SWARM_CACHE_TTL_S, by_swarm, by_member)
    return by_swarm, by_member


def lookup_antigravity_in_dir(
    base: Path, conversation_id: str, *, pbtxt_title_extractor=None, hint_parent_id: str | None = None, now_ts: float | None = None,
) -> AntigravityLocalMetadata | None:
    eff_now = float(now_ts) if now_ts is not None else time.time()
    ann_found, ann_title = read_pbtxt_title(base, conversation_id, pbtxt_title_extractor)
    mapped = read_db_rows_by_cid(base, {conversation_id}).get(conversation_id)
    db_title = agent_name = parent_id = status = ws_path = None
    nesting_depth = killed = not_fully_idle = user_input_epoch = None
    if mapped is not None:
        raw_t, raw_a = mapped.get("title"), mapped.get("agent_name")
        db_title = sanitize_display_text(raw_t if isinstance(raw_t, str) and raw_t.strip() else raw_a, max_len=80)
        agent_name = sanitize_display_text(raw_a, max_len=80)
        raw_p = mapped.get("parent_conversation_id")
        parent_id = raw_p.strip() if isinstance(raw_p, str) and raw_p.strip() and raw_p.strip() != conversation_id else None
        nesting_depth = mapped["nesting_depth"] if type(mapped.get("nesting_depth")) is int else None
        status = mapped["status"].strip() if isinstance(mapped.get("status"), str) and mapped["status"].strip() else None
        killed = bool(mapped["killed"]) if mapped.get("killed") in (0, 1, False, True) else None
        not_fully_idle = bool(mapped["not_fully_idle"]) if mapped.get("not_fully_idle") in (0, 1, False, True) else None
        ws_path = extract_workspace_path(mapped.get("workspace_uris"))
        user_input_epoch = parse_db_epoch(mapped.get("last_user_input_time"))

    _, by_member = _scan_swarms_in_dir(base, eff_now)
    hit = by_member.get(conversation_id)
    if hit is None:
        for cand in (hint_parent_id, parent_id, conversation_id):
            if is_safe_ag_id(cand) and (m := _safe_child(base, "brain", cand, ".system_generated", "swarm", "members.json")) and m.is_file():
                hit = _scan_swarms_in_dir(base, eff_now, force_refresh=True)[1].get(conversation_id)
                break
    swarm_snap, member_info = hit if hit is not None else (None, None)
    if not ann_found and mapped is None and swarm_snap is None:
        return None
    if member_info is not None:
        if member_info.role == "worker":
            agent_name = agent_name or member_info.name
            if not parent_id and swarm_snap is not None and swarm_snap.swarm_id != conversation_id:
                parent_id = swarm_snap.swarm_id
        if killed is None:
            killed = member_info.killed
    swarm_title = swarm_snap.title if (member_info and member_info.role == "coordinator" and swarm_snap) else None
    return AntigravityLocalMetadata(
        title=ann_title if ann_found else (db_title or swarm_title),
        agent_name=agent_name, parent_conversation_id=parent_id, nesting_depth=nesting_depth,
        status=status, killed=killed, not_fully_idle=not_fully_idle, workspace_path=ws_path,
        last_user_input_epoch=user_input_epoch, swarm=swarm_snap, swarm_member=member_info,
    )


def reconcile_antigravity_swarm_session(cid: str, info: dict, *, antigravity_dir=None, now_ts: float | None = None) -> str | None:
    if not is_safe_ag_id(cid):
        return None
    eff_now = float(now_ts) if now_ts is not None else time.time()
    for base in antigravity_candidate_dirs(antigravity_dir, None, None):
        if (hit := _scan_swarms_in_dir(base, eff_now, force_refresh=True)[1].get(cid)) is None:
            continue
        cluster, member = hit
        if member.killed:
            return "run.cancelled"
        if member.role == "coordinator":
            return "keep_running" if cluster.is_active else cluster.coordinator_target_kind
        if cluster.daemon_dead or cluster.is_stalled:
            return "run.idle" if info.get("work_state", "running") == "running" else "keep_idle"
        if not member.not_fully_idle and member.db_status == "CASCADE_RUN_STATUS_IDLE":
            return "run.idle" if info.get("work_state", "running") == "running" else "keep_idle"
        return "keep_running"
    return None


def _can_reopen_closed_coordinator(
    state: str | None, persisted_settled: tuple[float, int] | None, cluster: SwarmClusterSnapshot, *,
    newer_user: bool, newer_assign: bool,
) -> tuple[bool, bool]:
    coord_info = cluster.members_by_cid.get(cluster.swarm_id)
    if (coord_info and coord_info.killed) or cluster.daemon_dead or cluster.is_stalled:
        return False, False
    has_newer_trigger = newer_user or newer_assign
    if cluster.settled and not has_newer_trigger:
        return False, False
    if state in _EXPLICIT_CLOSED_STATES or persisted_settled is not None:
        return has_newer_trigger, False
    coord_busy = bool(coord_info and (coord_info.db_status == "CASCADE_RUN_STATUS_RUNNING" or coord_info.not_fully_idle))
    allowed = has_newer_trigger or cluster.active_worker_count > 0 or coord_busy
    return allowed, bool(allowed and not newer_user)


def sync_active_antigravity_swarms(
    outbox, *, antigravity_dir=None, state_dir=None, mapping_path=None, allow_default_dirs: bool = False,
    pbtxt_title_extractor=None, now_ts: float | None = None,
) -> list[dict]:
    if outbox is None or getattr(outbox, "db", None) is None or not hasattr(outbox, "observe_hook"):
        return []
    if is_source_opted_out(state_dir, "antigravity"):
        return []
    has_explicit_dir = antigravity_dir is not None or "AGENT_MONITOR_ANTIGRAVITY_DIR" in os.environ
    try:
        existing_ag_cids = {
            raw_sid for raw_ident, raw_sid in outbox.db.execute("SELECT identity, raw_session_id FROM hook_sessions").fetchall()
            if isinstance(raw_ident, str) and '"antigravity"' in raw_ident and is_safe_ag_id(raw_sid)
        }
    except sqlite3.Error:
        return []
    can_discover_new = has_explicit_dir or (allow_default_dirs and default_hook_owned_by_instance(state_dir))
    if not can_discover_new and not existing_ag_cids:
        return []

    eff_now = float(now_ts) if now_ts is not None else time.time()
    redactor, emitted = None, []
    for base in antigravity_candidate_dirs(antigravity_dir, None, None):
        by_swarm, _ = _scan_swarms_in_dir(base, eff_now, force_refresh=True)
        for coord_cid, cluster in sorted(by_swarm.items()):
            if not can_discover_new and coord_cid not in existing_ag_cids:
                continue
            run_id = alias("run", "antigravity", coord_cid)
            row = outbox.db.execute(
                "SELECT identity,turn,closed,last_active_at,state FROM hook_sessions WHERE run=?", (run_id,),
            ).fetchone()
            persisted_settled = get_swarm_settled(outbox.db, run_id)
            is_closed_row = bool(row is not None and row[2])
            watermark, newer_user, newer_assign = evaluate_watermark_triggers(
                outbox.db, run_id, row[3] if row is not None else None, is_closed_row, persisted_settled, cluster,
            )
            coord_info = cluster.members_by_cid.get(cluster.swarm_id)
            can_run = not ((coord_info and coord_info.killed) or cluster.daemon_dead or cluster.is_stalled)
            has_newer_trigger = (newer_user or newer_assign) and can_run
            if cluster.settled and not has_newer_trigger:
                settled_stamp = cluster.latest_activity_epoch or eff_now
                if is_closed_row and watermark is not None:
                    settled_stamp = max(settled_stamp, watermark)
                record_swarm_settled(outbox.db, run_id, settled_stamp, cluster.last_done_seq)
            if not cluster.is_active and not has_newer_trigger:
                continue
            eff_detail = cluster.activity_detail or (
                f"Swarm 协同 · 主控编排中（{cluster.total_worker_count} 成员）"
                if cluster.total_worker_count > 0 else "Swarm 协同 · 编排准备中"
            )
            target_turn = old_closed_turn = None
            same_turn_heal = False
            if row is not None:
                raw_ident, turn, closed, last_active_at, state = row
                if not closed and state in ("approval_requested", "awaiting_reply"):
                    continue
                if closed:
                    allowed, same_turn_heal = _can_reopen_closed_coordinator(
                        state, persisted_settled, cluster, newer_user=newer_user, newer_assign=newer_assign,
                    )
                    if not allowed:
                        continue
                    kind, old_closed_turn = "turn.started", turn
                elif state == "running":
                    work = outbox.db.execute(
                        "SELECT activity,activity_detail FROM hook_turn_work WHERE run=? AND turn=?", (run_id, turn),
                    ).fetchone()
                    cur_act, cur_det = (work[0], work[1]) if work else (None, None)
                    if (cur_act, cur_det) == ("delegating", eff_detail):
                        continue
                    last_ts = _parse_utc_epoch(last_active_at)
                    if last_ts is not None and (eff_now - last_ts) < _DETAIL_UPDATE_THROTTLE_S and cur_act not in (None, "delegating"):
                        continue
                    kind, target_turn = "run.observed", turn
                else:
                    kind, target_turn = "turn.started", turn
                try:
                    identity = dict(json.loads(raw_ident))
                except ValueError:
                    continue
            else:
                if persisted_settled is not None and not has_newer_trigger:
                    continue
                kind = "turn.started"
                if redactor is None:
                    try:
                        redactor = Redactor.load(mapping_path) if mapping_path and Path(mapping_path).is_file() else Redactor()
                    except (OSError, ValueError):
                        redactor = Redactor()
                identity, proj_name = redactor.independent_with_project_name("antigravity", coord_cid, cluster.coordinator_workspace_path)
                if proj_name:
                    identity["project_name"] = proj_name
            if title := (read_pbtxt_title(base, coord_cid, pbtxt_title_extractor)[1] or cluster.title):
                identity["run_title"] = title
            identity["activity"] = "delegating"
            if eff_detail:
                identity["activity_detail"] = eff_detail
            ev = outbox.observe_hook(identity, kind, turn=target_turn, raw_session_id=coord_cid)
            if ev is not None:
                if old_closed_turn:
                    if same_turn_heal:
                        record_reopened_turn(outbox.db, run_id, old_closed_turn, ev["payload"].get("turn_id"))
                    else:
                        clear_reopened_turn(outbox.db, run_id)
                        clear_swarm_settled(outbox.db, run_id)
                elif persisted_settled is not None:
                    clear_reopened_turn(outbox.db, run_id)
                    clear_swarm_settled(outbox.db, run_id)
                emitted.append(ev)
    return emitted
