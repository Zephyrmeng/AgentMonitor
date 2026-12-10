"""Signal extraction and archived-session reader for DeepSeek Harness `session_projcache`."""
from __future__ import annotations

from dataclasses import dataclass
import json, os, stat
from pathlib import Path

from collector.local_titles_dsh import DshProjectedSession, is_safe_dsh_session_id, parse_dsh_projcache_doc
from collector.redactor import alias, sanitize_display_text
from collector.usage_probe_common import no_symlink_between, nonneg_int
from shared.protocol.telemetry import FAILURE_REASONS, classify_failure_reason

_ENDED_STATUSES = frozenset({"completed", "complete", "turn_ended", "ended", "finished", "done", "stopped"})
_IDLE_STATUSES = frozenset({"idle", "waiting", "ready", "disposed"})
_FAILED_TURN_KINDS = frozenset({"error", "blocked", "max-tokens", "max_tokens", "max-turns", "max_turns"})
_MAX_LIMIT_KINDS = frozenset({"max-tokens", "max_tokens", "max-turns", "max_turns"})
_CANCELLED_TURN_KINDS = frozenset({"aborted", "interrupted", "cancelled", "canceled"})
_ACTIVE_QUESTION_STATES = frozenset({"open", "continued"})
_MAX_WORKSPACE_BYTES = 1048576


@dataclass
class _ProjSignals:
    projected: DshProjectedSession
    seq: int | None
    parent_sid: str | None
    subagent_id: str | None
    subagent_label: str | None
    is_subagent: bool
    explicit_terminal: str | None
    failure_reason: str | None = None
    turn_open: bool | None = None
    open_turn_start_seq: int | None = None
    last_turn_end_kind: str | None = None
    awaiting_reply: bool | None = None
    reply_request_id: str | None = None
    goal_phase: str | None = None
    origin: str | None = None


def _row_val(rows: dict, key: str) -> object:
    cell = rows.get(key)
    return cell.get("val") if isinstance(cell, dict) and "val" in cell else cell


def classify_status_text(raw: object) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    low = raw.strip().lower()
    return "turn.ended" if low in _ENDED_STATUSES else ("run.idle" if low in _IDLE_STATUSES else None)


def _map_turn_failure_reason(kind: str, reason_obj: object) -> str:
    classified = classify_failure_reason(reason_obj if isinstance(reason_obj, dict) else None, reason=kind)
    if kind in _MAX_LIMIT_KINDS:
        return classified if classified != "unknown" else "max_turns"
    if kind == "error":
        return classified if classified in FAILURE_REASONS and classified != "unknown" else "api_error"
    return classified if classified in FAILURE_REASONS else "unknown"


def _extract_origin(*dicts: dict) -> str | None:
    for d in dicts:
        raw = d.get("origin")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
        if isinstance(raw, dict):
            for k in ("kind", "type", "source"):
                sub = raw.get(k)
                if isinstance(sub, str) and sub.strip():
                    return sub.strip()
    return None


def _extract_goal_phase(rows: dict) -> str | None:
    g_val = _row_val(rows, "goal")
    if not isinstance(g_val, dict):
        return None
    cur = g_val.get("current")
    candidates = (
        cur.get("goal", {}).get("phase") if isinstance(cur, dict) and isinstance(cur.get("goal"), dict) else None,
        cur.get("phase") if isinstance(cur, dict) else None,
        g_val.get("goal", {}).get("phase") if isinstance(g_val.get("goal"), dict) else None,
        g_val.get("phase"),
    )
    for cand in candidates:
        if isinstance(cand, str) and cand.strip():
            return cand.strip().lower()
    return None


def _extract_user_questions(sid: str, rows: dict, fallback_seq: int | None) -> tuple[bool | None, str | None]:
    uq_cell = rows.get("userQuestions")
    uq_seq = nonneg_int(uq_cell.get("seq")) if isinstance(uq_cell, dict) else None
    uq_val = _row_val(rows, "userQuestions")
    active = uq_val.get("active") if isinstance(uq_val, dict) else None
    if not isinstance(active, list):
        return None, None
    missing_state = False
    for idx, item in enumerate(active):
        state = item.get("state") if isinstance(item, dict) else None
        if not isinstance(state, str) or not state.strip():
            missing_state = True
            continue
        if state.strip().lower() not in _ACTIVE_QUESTION_STATES:
            continue
        raw_qid = None
        for key in ("id", "questionId", "question_id", "requestId", "request_id", "callId", "call_id"):
            val = item.get(key)
            if isinstance(val, (str, int)) and not isinstance(val, bool) and str(val).strip():
                raw_qid = str(val).strip()
                break
        if raw_qid is None:
            raw_qid = f"uq:{uq_seq if uq_seq is not None else (fallback_seq or 0)}:{idx}"
        return True, alias("request", sid, raw_qid)
    return (None if missing_state else False), None


def _extract_turn_boundary(rows: dict) -> tuple[bool | None, int | None, str | None, str | None, str | None]:
    tb = _row_val(rows, "turnBoundary")
    if not isinstance(tb, dict):
        app_st = _row_val(rows, "approvalState")
        if isinstance(app_st, dict) and isinstance(app_st.get("turnOpen"), bool):
            return app_st["turnOpen"], None, None, None, None
        return None, None, None, None, None
    if "openTurnStartSeq" not in tb and "lastTurnEnd" not in tb:
        return None, None, None, None, None
    raw_open = tb.get("openTurnStartSeq")
    if raw_open is not None and not isinstance(raw_open, bool):
        return True, nonneg_int(raw_open), None, None, None
    lte = tb.get("lastTurnEnd")
    r_obj = lte.get("reason") if isinstance(lte, dict) else None
    rk_raw = r_obj.get("kind") if isinstance(r_obj, dict) else (
        r_obj if isinstance(r_obj, str) else (lte.get("kind") if isinstance(lte, dict) else None)
    )
    rk = rk_raw.strip().lower() if isinstance(rk_raw, str) and rk_raw.strip() else None
    if rk in _ENDED_STATUSES:
        return False, None, rk, "turn.ended", None
    if rk in _FAILED_TURN_KINDS:
        return False, None, rk, "turn.failed", _map_turn_failure_reason(rk, r_obj)
    if rk in _CANCELLED_TURN_KINDS:
        return False, None, rk, "run.cancelled", None
    return False, None, rk, "run.idle", None


def extract_proj_signals(sid: str, doc: dict, mtime: float) -> _ProjSignals:
    proj = parse_dsh_projcache_doc(sid, doc, mtime=mtime)
    identity = doc.get("identity") if isinstance(doc.get("identity"), dict) else {}
    rows = doc.get("rows") if isinstance(doc.get("rows"), dict) else {}
    row_hdr = _row_val(rows, "header")
    header = doc.get("header") if isinstance(doc.get("header"), dict) else (row_hdr if isinstance(row_hdr, dict) else {})
    m_val = _row_val(rows, "sessionListMetadata")
    meta = m_val if isinstance(m_val, dict) else {}

    seqs = [
        v for r in (doc.get("seq"), doc.get("lastSeq"), doc.get("watermark"), doc.get("eventCount"), identity.get("seq"))
        if (v := nonneg_int(r)) is not None
    ]
    seqs.extend(v for c in rows.values() if isinstance(c, dict) and (v := nonneg_int(c.get("seq"))) is not None)
    seq = max(seqs) if seqs else None

    sources = (identity, header, meta, doc)
    origin = _extract_origin(*sources)
    parent_sid = sub_id = sub_label = None
    for src_d in sources:
        if parent_sid is None:
            for k in ("parentSessionId", "parent_session_id", "parentId"):
                cand = src_d.get(k)
                if isinstance(cand, str) and is_safe_dsh_session_id(cand.strip()) and cand.strip() != sid:
                    parent_sid = cand.strip()
                    break
        for k in ("agentId", "agent_id", "subagentId", "subagent_id"):
            v = src_d.get(k)
            if isinstance(v, str) and v.strip():
                sub_id = sub_id or v.strip()
        for k in ("agentType", "agent_type", "agentRole", "role"):
            v = src_d.get(k)
            if isinstance(v, str) and v.strip():
                sub_label = sub_label or sanitize_display_text(v, max_len=80)

    explicit_sub_flag = any(d.get("isSubagent") is True for d in sources)
    is_sub = (
        ((origin.lower() == "subagent") or bool(sub_id) or explicit_sub_flag)
        if origin is not None
        else bool(parent_sid or sub_id or explicit_sub_flag)
    )

    turn_open, open_seq, end_kind, tb_term, tb_fail = _extract_turn_boundary(rows)
    awaiting_reply, reply_req_id = _extract_user_questions(sid, rows, seq)
    goal_phase = _extract_goal_phase(rows)

    explicit_term = failure_reason = None
    if turn_open is not True:
        explicit_term, failure_reason = tb_term, tb_fail
        if explicit_term is None:
            for rk in ("status", "turnState", "runState", "agentState", "lifecycle"):
                if (explicit_term := classify_status_text(_row_val(rows, rk))):
                    break
            if explicit_term is None:
                explicit_term = classify_status_text(meta.get("status")) or classify_status_text(doc.get("status"))
        if (explicit_term is None or (explicit_term == "run.idle" and end_kind is None)) and not awaiting_reply:
            if goal_phase in ("complete", "completed"):
                explicit_term, failure_reason = "turn.ended", None
            elif goal_phase == "blocked":
                explicit_term, failure_reason = "turn.failed", "unknown"

    return _ProjSignals(
        proj, seq, parent_sid, sub_id, sub_label, is_sub, explicit_term, failure_reason,
        turn_open, open_seq, end_kind, awaiting_reply, reply_req_id, goal_phase, origin,
    )


def load_archived_session_ids(
    base_resolved: Path,
    cache: tuple[int, int, frozenset[str]] | None = None,
) -> tuple[frozenset[str], tuple[int, int, frozenset[str]] | None]:
    """Safely read `<dsh_dir>/storages/workspace.json` (`O_NOFOLLOW` + bounded + `mtime_ns` cached)."""
    ws_path = base_resolved / "storages" / "workspace.json"
    try:
        s_dir = ws_path.parent
        if not s_dir.is_dir() or s_dir.is_symlink() or not no_symlink_between(base_resolved, s_dir):
            return frozenset(), None
        lst = os.lstat(ws_path)
        if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode) or not (0 < lst.st_size <= _MAX_WORKSPACE_BYTES):
            return frozenset(), None
        mt_ns, fsize = int(lst.st_mtime_ns), int(lst.st_size)
        if cache is not None and cache[0] == mt_ns and cache[1] == fsize:
            return cache[2], cache
        fd = os.open(ws_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return frozenset(), None
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not (0 < st.st_size <= _MAX_WORKSPACE_BYTES):
            return frozenset(), None
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(_MAX_WORKSPACE_BYTES + 1)
    except OSError:
        return frozenset(), None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > _MAX_WORKSPACE_BYTES:
        return frozenset(), None
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return frozenset(), None
    if not isinstance(doc, dict):
        return frozenset(), None
    glob = doc.get("global")
    raw_ids = glob.get("archivedSessionIds") if isinstance(glob, dict) else doc.get("archivedSessionIds")
    items = [k for k, v in raw_ids.items() if v] if isinstance(raw_ids, dict) else (raw_ids if isinstance(raw_ids, list) else [])
    archived = frozenset(s.strip() for s in items if isinstance(s, str) and is_safe_dsh_session_id(s.strip()))
    return archived, (int(st.st_mtime_ns), int(st.st_size), archived)
