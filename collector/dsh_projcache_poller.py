"""Track-A zero-plugin read-only `session_projcache` poller for DeepSeek Harness."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
import json, math, os, stat, time
from pathlib import Path
from uuid import uuid4

from collector.local_titles_dsh import (
    DshProjectedSession, is_safe_dsh_session_id, parse_dsh_projcache_doc,
    read_dsh_projcache_file, resolve_dsh_dir,
)
from collector.redactor import Redactor, alias, sanitize_display_text
from collector.usage_probe_common import no_symlink_between, nonneg_int
from shared.protocol import DISPLAY_FIELDS, validate_event

DSH_SOURCE = "deepseek_harness"
_ENDED_STATUSES = frozenset({"completed", "turn_ended", "ended", "finished", "done", "stopped"})
_IDLE_STATUSES = frozenset({"idle", "waiting", "ready", "disposed"})
_PRIME_CONTENT_LIMIT = 64
_MAX_MAPPING_BYTES = 1048576
_CORE_ID_KEYS = (
    "source", "project_id", "worktree_id", "task_id", "task_id_confirmed",
    "run_id", "parent_run_id", "session_id", "capabilities",
)


@dataclass
class _ProjSignals:
    projected: DshProjectedSession
    seq: int | None
    parent_sid: str | None
    subagent_id: str | None
    subagent_label: str | None
    is_subagent: bool
    explicit_terminal: str | None


@dataclass
class _TrackedSession:
    mtime_ns: int
    file_size: int = 0
    fingerprinted: bool = False
    seq: int | None = None
    last_prompt_at_ms: int | float | None = None
    token_totals: tuple[int, int, int, int] | None = None
    title: str | None = None
    phase: str = "baseline"
    ever_started: bool = False
    turn_seq: int = 0
    last_progress_at: float = 0.0
    identity_base: dict | None = None


def _load_mapping_redactor(path: Path) -> Redactor | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        if path.is_symlink():
            return None
        fd = os.open(path, flags)
    except OSError:
        return None
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_MAPPING_BYTES:
            return None
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(_MAX_MAPPING_BYTES + 1)
    except OSError:
        return None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > _MAX_MAPPING_BYTES:
        return None
    try:
        text = raw.decode("utf-8-sig").strip()
        if not text:
            return Redactor()
        cfg = json.loads(text)
    except (UnicodeDecodeError, ValueError):
        return None
    return Redactor(cfg) if isinstance(cfg, dict) else None
def _classify_status_text(raw: object) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    low = raw.strip().lower()
    return "turn.ended" if low in _ENDED_STATUSES else ("run.idle" if low in _IDLE_STATUSES else None)


def _extract_proj_signals(sid: str, doc: dict, mtime: float) -> _ProjSignals:
    proj = parse_dsh_projcache_doc(sid, doc, mtime=mtime)
    identity = doc.get("identity") if isinstance(doc.get("identity"), dict) else {}
    rows = doc.get("rows") if isinstance(doc.get("rows"), dict) else {}
    m_cell = rows.get("sessionListMetadata")
    meta = m_cell.get("val") if isinstance(m_cell, dict) and isinstance(m_cell.get("val"), dict) else {}

    seqs = [
        v for r in (doc.get("seq"), doc.get("lastSeq"), doc.get("watermark"), doc.get("eventCount"), identity.get("seq"))
        if (v := nonneg_int(r)) is not None
    ]
    seqs.extend(v for c in rows.values() if isinstance(c, dict) and (v := nonneg_int(c.get("seq"))) is not None)
    seq = max(seqs) if seqs else None

    parent_sid = sub_id = sub_label = None
    for src_d in (identity, meta, doc):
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
    is_sub = bool(parent_sid or sub_id or identity.get("isSubagent") is True or doc.get("isSubagent") is True)

    explicit_term = None
    for rk in ("status", "turnState", "runState", "agentState", "lifecycle"):
        cell = rows.get(rk)
        if (explicit_term := _classify_status_text(cell.get("val") if isinstance(cell, dict) and "val" in cell else cell)):
            break
    if explicit_term is None:
        explicit_term = _classify_status_text(meta.get("status")) or _classify_status_text(doc.get("status"))
    return _ProjSignals(proj, seq, parent_sid, sub_id, sub_label, is_sub, explicit_term)


class DshProjcachePoller:
    """Zero-plugin read-only poller converting DSH `session_projcache` advances into V1 events."""

    def __init__(
        self, *, dsh_dir=None, redactor: Redactor | None = None, mapping_path=None,
        state_dir=None, idle_seconds: float = 25.0, producer_id: str = "dsh-projcache-poller", clock=time.time,
    ):
        self.dsh_dir, self._explicit_redactor = dsh_dir, redactor
        self.mapping_path, self.state_dir = mapping_path, state_dir
        self.idle_seconds = max(5.0, float(idle_seconds)) if isinstance(idle_seconds, (int, float)) and math.isfinite(idle_seconds) else 25.0
        self.producer_id, self.producer_epoch, self.clock = producer_id, uuid4().hex, clock
        self._seq, self._primed = 0, False
        self._tracked: dict[str, _TrackedSession] = {}
        self._cached_redactor: tuple[int | None, Redactor] | None = None

    def reset_baseline(self) -> None:
        self._primed = False
        self._tracked.clear()

    def _resolve_redactor(self) -> Redactor:
        if self._explicit_redactor is not None:
            return self._explicit_redactor
        cand = Path(str(self.mapping_path)).expanduser() if self.mapping_path else (
            (Path(str(self.state_dir)).expanduser() / "mapping.json") if self.state_dir else None
        )
        if cand is not None:
            try:
                lst = os.lstat(cand)
                if not stat.S_ISLNK(lst.st_mode) and stat.S_ISREG(lst.st_mode):
                    mt = int(lst.st_mtime_ns)
                    if self._cached_redactor is not None and self._cached_redactor[0] == mt:
                        return self._cached_redactor[1]
                    if (loaded := _load_mapping_redactor(cand)) is not None:
                        self._cached_redactor = (mt, loaded)
                        return loaded
            except OSError:
                pass
        if self._cached_redactor is None or self._cached_redactor[0] is not None:
            self._cached_redactor = (None, Redactor())
        return self._cached_redactor[1]

    def _scan_session_entries(self) -> tuple[Path, list[tuple[int, int, str, Path]]] | None:
        base = resolve_dsh_dir(self.dsh_dir)
        if base is None:
            return None
        try:
            if not base.is_dir() or base.is_symlink():
                return None
            base_res = base.resolve(strict=True)
            s_dir = base_res / "storages" / "session_projcache" / "sessions"
            if not s_dir.is_dir() or s_dir.is_symlink() or not no_symlink_between(base_res, s_dir):
                return None
            items: list[tuple[int, int, str, Path]] = []
            with os.scandir(s_dir) as it:
                for e in it:
                    if not e.is_symlink() and e.name.endswith(".json") and is_safe_dsh_session_id(sid := e.name[:-5]):
                        try:
                            st = os.stat(e.path, follow_symlinks=False)
                            if stat.S_ISREG(st.st_mode):
                                items.append((int(st.st_mtime_ns), int(st.st_size), sid, Path(e.path)))
                        except OSError:
                            continue
            items.sort(key=lambda t: t[0], reverse=True)
            return base_res, items
        except OSError:
            return None

    def _build_identity(self, sid: str, sig: _ProjSignals, redactor: Redactor) -> tuple[dict, str | None]:
        ident, proj_name = redactor.independent_with_project_name(DSH_SOURCE, sid, sig.projected.cwd)
        ident["capabilities"] = {"approval_wait": "unsupported", "parent_relation": "supported"}
        if sig.parent_sid:
            ident["parent_run_id"] = redactor.independent(DSH_SOURCE, sig.parent_sid, sig.projected.cwd)["run_id"]
            if sig.subagent_id:
                ident["run_id"] = alias("child", DSH_SOURCE, sig.parent_sid, sig.subagent_id)
        elif sig.is_subagent and sig.subagent_id:
            ident["parent_run_id"], ident["run_id"] = ident["run_id"], alias("child", DSH_SOURCE, sid, sig.subagent_id)
        if proj_name:
            ident["project_name"] = proj_name
        eff_title = sig.projected.title if not sig.is_subagent else (sig.projected.title or sig.subagent_label)
        if eff_title:
            ident["run_title"] = eff_title
        return ident, eff_title

    def _emit_to(self, out: list[dict], kind: str, ident_base: dict, turn_id: str, observed_iso: str, *, active: bool) -> None:
        self._seq += 1
        payload = {k: ident_base[k] for k in _CORE_ID_KEYS}
        payload.update(turn_id=turn_id, request_id=None)
        for dk in DISPLAY_FIELDS:
            if ident_base.get(dk) is not None:
                payload[dk] = ident_base[dk]
        if active:
            payload["activity"] = "thinking"
        ev = {
            "protocol_version": 1, "event_id": uuid4().hex, "producer_id": self.producer_id,
            "producer_epoch": self.producer_epoch, "seq": self._seq, "observed_at": observed_iso,
            "event_type": kind, "payload": payload,
        }
        try:
            validate_event(ev)
            out.append(ev)
        except Exception:
            return

    def poll(self, *, now: float | None = None, active_hook_sessions: Iterable[str] = ()) -> list[dict]:
        """Scan `session_projcache` incrementally and emit redacted V1 events without touching disk."""
        try:
            now_ts = float(now) if now is not None else float(self.clock())
            obs_iso = datetime.fromtimestamp(now_ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            hook_set = {s.strip() for s in (active_hook_sessions or ()) if isinstance(s, str) and s.strip()}
            scanned = self._scan_session_entries()

            if not self._primed:
                self._primed = True
                if scanned is not None:
                    base_res, entries = scanned
                    for idx, (mt_ns, fsize, sid, fpath) in enumerate(entries):
                        tr = _TrackedSession(mtime_ns=mt_ns, file_size=fsize, phase="baseline", last_progress_at=now_ts)
                        if idx < _PRIME_CONTENT_LIMIT and (loaded := read_dsh_projcache_file(fpath, base_resolved=base_res)):
                            sig = _extract_proj_signals(sid, loaded[0], loaded[1])
                            tr.fingerprinted, tr.seq, tr.last_prompt_at_ms = True, sig.seq, sig.projected.last_prompt_at_ms
                            tr.token_totals, tr.title = sig.projected.token_totals, sig.projected.title
                        self._tracked[sid] = tr
                return []

            events: list[dict] = []
            seen_sids: set[str] = set()
            redactor = self._resolve_redactor()

            if scanned is not None:
                base_res, entries = scanned
                for mt_ns, fsize, sid, fpath in entries:
                    seen_sids.add(sid)
                    tr = self._tracked.get(sid)
                    if sid in hook_set or alias("session", sid) in hook_set:
                        if tr is None:
                            self._tracked[sid] = _TrackedSession(mtime_ns=mt_ns, file_size=fsize, phase="hook_managed", last_progress_at=now_ts)
                        else:
                            tr.mtime_ns, tr.file_size, tr.phase = mt_ns, fsize, "hook_managed"
                        continue
                    if tr is not None and mt_ns == tr.mtime_ns and fsize == tr.file_size:
                        continue
                    if (loaded := read_dsh_projcache_file(fpath, base_resolved=base_res)) is None:
                        continue
                    sig = _extract_proj_signals(sid, loaded[0], loaded[1])
                    p = sig.projected
                    if tr is None and p.is_seeded and sig.seq in (None, 0) and p.last_prompt_at_ms is None and p.token_totals is None:
                        self._tracked[sid] = _TrackedSession(
                            mtime_ns=mt_ns, file_size=fsize, fingerprinted=True, seq=sig.seq, phase="baseline", last_progress_at=now_ts,
                        )
                        continue
                    is_new = tr is None
                    if tr is None:
                        tr = _TrackedSession(mtime_ns=mt_ns, file_size=fsize, fingerprinted=True, phase="baseline", last_progress_at=now_ts)
                        self._tracked[sid] = tr

                    prompt_adv = p.last_prompt_at_ms is not None and (tr.last_prompt_at_ms is None or float(p.last_prompt_at_ms) > float(tr.last_prompt_at_ms))
                    seq_adv = sig.seq is not None and (tr.seq is None or sig.seq > tr.seq)
                    tok_adv = p.token_totals is not None and p.token_totals != tr.token_totals
                    progressed = is_new or prompt_adv or seq_adv or tok_adv or (not tr.fingerprinted)
                    ident, eff_title = self._build_identity(sid, sig, redactor)
                    title_changed = bool(eff_title and eff_title != tr.title)
                    tr.mtime_ns, tr.file_size, tr.fingerprinted = mt_ns, fsize, True
                    tr.seq, tr.last_prompt_at_ms, tr.token_totals, tr.identity_base = sig.seq, p.last_prompt_at_ms, p.token_totals, ident
                    if eff_title:
                        tr.title = eff_title

                    if sig.explicit_terminal is not None:
                        if not tr.ever_started and is_new:
                            tr.ever_started, tr.turn_seq = True, 1
                            tid = alias("turn", sid, "1")
                            for knd, act in (("run.started", False), ("turn.started", True), (sig.explicit_terminal, False)):
                                self._emit_to(events, knd, ident, tid, obs_iso, active=act)
                        elif tr.phase == "running":
                            self._emit_to(events, sig.explicit_terminal, ident, alias("turn", sid, str(max(1, tr.turn_seq))), obs_iso, active=False)
                        tr.phase = "ended" if sig.explicit_terminal == "turn.ended" else "idle"
                        continue
                    if not progressed:
                        if tr.phase == "running" and title_changed:
                            self._emit_to(events, "run.observed", ident, alias("turn", sid, str(max(1, tr.turn_seq))), obs_iso, active=True)
                        continue
                    tr.last_progress_at = now_ts
                    if not tr.ever_started:
                        tr.ever_started, tr.turn_seq, tr.phase = True, 1, "running"
                        tid = alias("turn", sid, "1")
                        self._emit_to(events, "run.started", ident, tid, obs_iso, active=False)
                        self._emit_to(events, "turn.started", ident, tid, obs_iso, active=True)
                    elif tr.phase != "running" or prompt_adv:
                        tr.turn_seq += 1
                        tr.phase = "running"
                        self._emit_to(events, "turn.started", ident, alias("turn", sid, str(tr.turn_seq)), obs_iso, active=True)
                    elif title_changed:
                        self._emit_to(events, "run.observed", ident, alias("turn", sid, str(max(1, tr.turn_seq))), obs_iso, active=True)

            for sid, tr in list(self._tracked.items()):
                if tr.phase != "running":
                    continue
                if sid in hook_set or alias("session", sid) in hook_set:
                    tr.phase = "hook_managed"
                elif sid not in seen_sids and scanned is not None:
                    tr.phase = "ended"
                    if tr.identity_base is not None:
                        self._emit_to(events, "turn.ended", tr.identity_base, alias("turn", sid, str(max(1, tr.turn_seq))), obs_iso, active=False)
                elif (now_ts - tr.last_progress_at) >= self.idle_seconds:
                    tr.phase = "idle"
                    if tr.identity_base is not None:
                        self._emit_to(events, "run.idle", tr.identity_base, alias("turn", sid, str(max(1, tr.turn_seq))), obs_iso, active=False)
            return events
        except Exception:
            return []
