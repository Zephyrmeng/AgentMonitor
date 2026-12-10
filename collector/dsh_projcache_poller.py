"""Track-A zero-plugin read-only `session_projcache` poller for DeepSeek Harness."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
import json, math, os, stat, time
from pathlib import Path
from uuid import uuid4

from collector._dsh_projcache_signals import (
    _ProjSignals,
    classify_status_text as _classify_status_text,
    extract_proj_signals as _extract_proj_signals,
    load_archived_session_ids,
)
from collector.local_titles_dsh import (
    is_safe_dsh_session_id,
    read_dsh_projcache_file,
    resolve_dsh_dir,
)
from collector.redactor import Redactor, alias
from collector.usage_probe_common import no_symlink_between
from shared.protocol import DISPLAY_FIELDS, run_identity, validate_event

DSH_SOURCE = "deepseek_harness"
_PRIME_CONTENT_LIMIT = 64
_MAX_MAPPING_BYTES = 1048576
_CORE_ID_KEYS = (
    "source", "project_id", "worktree_id", "task_id", "task_id_confirmed",
    "run_id", "parent_run_id", "session_id", "capabilities",
)
_OPEN_PHASES = ("running", "awaiting_reply", "inferred_idle")
_TERMINAL_PHASE_MAP = {
    "turn.ended": "ended",
    "turn.failed": "failed",
    "run.cancelled": "cancelled",
    "run.idle": "idle",
}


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
    turn_id: str | None = None
    last_progress_at: float = 0.0
    identity_base: dict | None = None
    open_turn_start_seq: int | None = None
    pending_reply_req_id: str | None = None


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


class DshProjcachePoller:
    """Zero-plugin read-only poller converting DSH `session_projcache` advances into V1 events."""

    def __init__(
        self, *, dsh_dir=None, redactor: Redactor | None = None, mapping_path=None,
        state_dir=None, idle_seconds: float = 25.0, producer_id: str = "dsh-projcache-poller", clock=time.time,
    ):
        self.dsh_dir, self._explicit_redactor = dsh_dir, redactor
        self.mapping_path, self.state_dir = mapping_path, state_dir
        self.idle_seconds = (
            max(5.0, float(idle_seconds))
            if isinstance(idle_seconds, (int, float)) and math.isfinite(idle_seconds)
            else 25.0
        )
        self.producer_id, self.producer_epoch, self.clock = producer_id, uuid4().hex, clock
        self._seq, self._primed = 0, False
        self._tracked: dict[str, _TrackedSession] = {}
        self._cached_redactor: tuple[int | None, Redactor] | None = None
        self._cached_archived: tuple[int, int, frozenset[str]] | None = None

    def reset_baseline(self) -> None:
        self._primed = False
        self._tracked.clear()
        self._cached_archived = None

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

    @staticmethod
    def _run_id(sid: str, sig: _ProjSignals) -> str:
        if sig.is_subagent and sig.subagent_id:
            return alias("child", DSH_SOURCE, sig.parent_sid or sid, sig.subagent_id)
        return alias("run", DSH_SOURCE, sid)

    def _parent_run_id(self, sid, base_res, paths, known_runs):
        if sid not in known_runs:
            tr = self._tracked.get(sid)
            if tr is not None and tr.ever_started and tr.identity_base is not None:
                known_runs[sid] = tr.identity_base["run_id"]
            else:
                loaded = read_dsh_projcache_file(paths[sid], base_resolved=base_res) if sid in paths else None
                if loaded:
                    known_runs[sid] = self._run_id(sid, _extract_proj_signals(sid, *loaded))
        return known_runs.get(sid)

    def _build_identity(self, sid: str, sig: _ProjSignals, redactor: Redactor, parent_run_id: str | None):
        ident, proj_name = redactor.independent_with_project_name(DSH_SOURCE, sid, sig.projected.cwd)
        ident["capabilities"] = {"approval_wait": "unsupported", "parent_relation": "supported"}
        ident["run_id"], ident["parent_run_id"] = self._run_id(sid, sig), parent_run_id
        if proj_name:
            ident["project_name"] = proj_name
        eff_title = sig.projected.title if not sig.is_subagent else (sig.projected.title or sig.subagent_label)
        if eff_title:
            ident["run_title"] = eff_title
        return ident, eff_title

    def _emit_to(
        self,
        out: list[dict],
        kind: str,
        ident_base: dict,
        turn_id: str,
        observed_iso: str,
        *,
        active: bool,
        request_id: str | None = None,
        failure_reason: str | None = None,
    ) -> None:
        self._seq += 1
        payload = {k: ident_base[k] for k in _CORE_ID_KEYS}
        payload.update(turn_id=turn_id, request_id=request_id)
        for dk in DISPLAY_FIELDS:
            if ident_base.get(dk) is not None:
                payload[dk] = ident_base[dk]
        if active:
            payload["activity"] = "thinking"
        if failure_reason is not None and kind in ("turn.failed", "run.failed", "stop_failure"):
            payload["failure_reason"] = failure_reason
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

    def _sync_reply_wait(
        self, events: list[dict], tr: _TrackedSession, sig: _ProjSignals, ident: dict, tid: str, obs_iso: str,
    ) -> bool:
        """Emit reply.requested / reply.received edges within an open turn; return True if emitted."""
        emitted = False
        if sig.awaiting_reply:
            req_id = sig.reply_request_id or alias("request", tid, "uq")
            if tr.phase == "awaiting_reply" and tr.pending_reply_req_id == req_id:
                return False
            if tr.pending_reply_req_id is not None and tr.pending_reply_req_id != req_id:
                self._emit_to(events, "reply.received", ident, tid, obs_iso, active=True, request_id=tr.pending_reply_req_id)
            self._emit_to(events, "reply.requested", ident, tid, obs_iso, active=False, request_id=req_id)
            tr.pending_reply_req_id = req_id
            tr.phase = "awaiting_reply"
            emitted = True
        elif sig.awaiting_reply is False and tr.pending_reply_req_id is not None:
            self._emit_to(events, "reply.received", ident, tid, obs_iso, active=True, request_id=tr.pending_reply_req_id)
            tr.pending_reply_req_id = None
            tr.phase = "running"
            emitted = True
        return emitted

    def poll(self, *, now: float | None = None, active_hook_sessions: Iterable[str] = ()) -> list[dict]:
        """Scan `session_projcache` incrementally and emit redacted V1 events without touching disk."""
        try:
            now_ts = float(now) if now is not None else float(self.clock())
            obs_iso = datetime.fromtimestamp(now_ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            hook_set = {s.strip() for s in (active_hook_sessions or ()) if isinstance(s, str) and s.strip()}
            scanned = self._scan_session_entries()
            archived_sids: frozenset[str] = frozenset()
            if scanned is not None:
                archived_sids, self._cached_archived = load_archived_session_ids(scanned[0], self._cached_archived)

            if not self._primed:
                self._primed = True
                if scanned is not None:
                    base_res, entries = scanned
                    primed_reads = 0
                    for mt_ns, fsize, sid, fpath in entries:
                        if sid in archived_sids:
                            self._tracked[sid] = _TrackedSession(mtime_ns=mt_ns, file_size=fsize, phase="archived", last_progress_at=now_ts)
                            continue
                        tr = _TrackedSession(mtime_ns=mt_ns, file_size=fsize, phase="baseline", last_progress_at=now_ts)
                        if primed_reads < _PRIME_CONTENT_LIMIT and (loaded := read_dsh_projcache_file(fpath, base_resolved=base_res)):
                            primed_reads += 1
                            sig = _extract_proj_signals(sid, loaded[0], loaded[1])
                            tr.fingerprinted, tr.seq, tr.last_prompt_at_ms = True, sig.seq, sig.projected.last_prompt_at_ms
                            tr.token_totals, tr.title = sig.projected.token_totals, sig.projected.title
                            tr.open_turn_start_seq = sig.open_turn_start_seq
                        self._tracked[sid] = tr
                return []

            events: list[dict] = []
            seen_sids: set[str] = set()
            redactor = self._resolve_redactor()

            if scanned is not None:
                base_res, entries = scanned
                paths = {sid: path for _, _, sid, path in entries}
                known_runs: dict[str, str] = {}
                for mt_ns, fsize, sid, fpath in entries:
                    seen_sids.add(sid)
                    tr = self._tracked.get(sid)
                    if sid in archived_sids:
                        if tr is not None and tr.phase in _OPEN_PHASES:
                            if tr.identity_base is not None:
                                tid = tr.turn_id
                                self._emit_to(
                                    events, "turn.ended", tr.identity_base, tid, obs_iso,
                                    active=False, request_id=tr.pending_reply_req_id,
                                )
                            tr.pending_reply_req_id = None
                        if tr is None:
                            self._tracked[sid] = _TrackedSession(mtime_ns=mt_ns, file_size=fsize, phase="archived", last_progress_at=now_ts)
                        else:
                            tr.mtime_ns, tr.file_size, tr.phase = mt_ns, fsize, "archived"
                        continue
                    if sid in hook_set or alias("session", sid) in hook_set:
                        if tr is None:
                            self._tracked[sid] = _TrackedSession(mtime_ns=mt_ns, file_size=fsize, phase="hook_managed", last_progress_at=now_ts)
                        else:
                            tr.mtime_ns, tr.file_size, tr.phase, tr.pending_reply_req_id = mt_ns, fsize, "hook_managed", None
                        continue
                    if tr is not None and mt_ns == tr.mtime_ns and fsize == tr.file_size:
                        continue
                    if (loaded := read_dsh_projcache_file(fpath, base_resolved=base_res)) is None:
                        continue
                    sig = _extract_proj_signals(sid, loaded[0], loaded[1])
                    p = sig.projected
                    is_empty_new = (
                        tr is None
                        and sig.turn_open is not True
                        and not sig.awaiting_reply
                        and p.last_prompt_at_ms is None
                        and p.token_totals is None
                        and (
                            (p.is_seeded and sig.seq in (None, 0))
                            or (sig.explicit_terminal == "run.idle" and sig.last_turn_end_kind is None)
                        )
                    )
                    if is_empty_new:
                        self._tracked[sid] = _TrackedSession(
                            mtime_ns=mt_ns, file_size=fsize, fingerprinted=True, seq=sig.seq,
                            phase="baseline", last_progress_at=now_ts, open_turn_start_seq=sig.open_turn_start_seq,
                        )
                        continue
                    parent_run_id = None
                    if sig.is_subagent and sig.parent_sid:
                        parent_run_id = self._parent_run_id(sig.parent_sid, base_res, paths, known_runs)
                        if parent_run_id is None and (tr is None or not tr.ever_started):
                            continue  # The parent could itself be a subagent whose run ID has not been seen.
                    elif sig.is_subagent and sig.subagent_id:
                        parent_run_id = alias("run", DSH_SOURCE, sid)
                    is_new = tr is None
                    if tr is None:
                        tr = _TrackedSession(mtime_ns=mt_ns, file_size=fsize, fingerprinted=True, phase="baseline", last_progress_at=now_ts)
                        self._tracked[sid] = tr

                    prompt_adv = p.last_prompt_at_ms is not None and (
                        tr.last_prompt_at_ms is None or float(p.last_prompt_at_ms) > float(tr.last_prompt_at_ms)
                    )
                    open_seq_adv = (
                        sig.open_turn_start_seq is not None
                        and tr.open_turn_start_seq is not None
                        and sig.open_turn_start_seq > tr.open_turn_start_seq
                    )
                    seq_adv = sig.seq is not None and (tr.seq is None or sig.seq > tr.seq)
                    tok_adv = p.token_totals is not None and p.token_totals != tr.token_totals
                    progressed = is_new or prompt_adv or open_seq_adv or seq_adv or tok_adv or (not tr.fingerprinted)
                    ident, eff_title = self._build_identity(sid, sig, redactor, parent_run_id)
                    if tr.ever_started:
                        ident.update(run_identity(tr.identity_base))
                    title_changed = bool(eff_title and eff_title != tr.title)
                    tr.mtime_ns, tr.file_size, tr.fingerprinted = mt_ns, fsize, True
                    tr.seq, tr.last_prompt_at_ms, tr.token_totals, tr.identity_base = (
                        sig.seq, p.last_prompt_at_ms, p.token_totals, ident,
                    )
                    if sig.open_turn_start_seq is not None or sig.turn_open is False:
                        tr.open_turn_start_seq = sig.open_turn_start_seq
                    if eff_title:
                        tr.title = eff_title

                    term_kind = sig.explicit_terminal
                    if term_kind == "run.idle" and (
                        sig.last_turn_end_kind is None or tr.pending_reply_req_id is not None
                    ):
                        if tr.phase == "awaiting_reply" and sig.awaiting_reply is not None:
                            self._sync_reply_wait(events, tr, sig, ident, tr.turn_id, obs_iso)
                        if tr.phase == "running":
                            self._emit_to(events, "run.idle", ident, tr.turn_id, obs_iso, active=False)
                            tr.phase = "inferred_idle" if sig.last_turn_end_kind is None else "idle"
                        continue
                    if term_kind is not None:
                        fail_rsn = sig.failure_reason if term_kind == "turn.failed" else None
                        if is_new or prompt_adv:
                            if tr.pending_reply_req_id is not None:
                                self._emit_to(events, "reply.received", ident, tr.turn_id, obs_iso,
                                              active=True, request_id=tr.pending_reply_req_id)
                            tid = tr.turn_id = uuid4().hex
                            if not tr.ever_started:
                                self._emit_to(events, "run.started", ident, tid, obs_iso, active=False)
                            tr.ever_started = True
                            self._emit_to(events, "turn.started", ident, tid, obs_iso, active=True)
                            self._emit_to(events, term_kind, ident, tid, obs_iso, active=False, failure_reason=fail_rsn)
                        elif tr.phase in _OPEN_PHASES:
                            tid = tr.turn_id
                            self._emit_to(
                                events, term_kind, ident, tid, obs_iso,
                                active=False, request_id=tr.pending_reply_req_id, failure_reason=fail_rsn,
                            )
                        tr.pending_reply_req_id = None
                        tr.phase = _TERMINAL_PHASE_MAP.get(term_kind, "idle")
                        continue

                    active_signal = progressed or sig.turn_open is True or sig.awaiting_reply
                    if not active_signal and tr.phase not in _OPEN_PHASES:
                        continue
                    if not tr.ever_started:
                        tr.ever_started, tr.turn_id, tr.phase = True, uuid4().hex, "running"
                        tr.last_progress_at = now_ts
                        tid = tr.turn_id
                        self._emit_to(events, "run.started", ident, tid, obs_iso, active=False)
                        self._emit_to(events, "turn.started", ident, tid, obs_iso, active=True)
                        self._sync_reply_wait(events, tr, sig, ident, tid, obs_iso)
                    elif tr.phase not in _OPEN_PHASES or prompt_adv or open_seq_adv:
                        if tr.pending_reply_req_id is not None:
                            old_tid = tr.turn_id
                            self._emit_to(events, "reply.received", ident, old_tid, obs_iso, active=True, request_id=tr.pending_reply_req_id)
                            tr.pending_reply_req_id = None
                        tr.turn_id = uuid4().hex
                        tr.phase = "running"
                        tr.last_progress_at = now_ts
                        tid = tr.turn_id
                        self._emit_to(events, "turn.started", ident, tid, obs_iso, active=True)
                        self._sync_reply_wait(events, tr, sig, ident, tid, obs_iso)
                    else:
                        if progressed:
                            tr.last_progress_at = now_ts
                            if tr.phase == "inferred_idle":
                                tr.phase = "running"
                                self._emit_to(events, "run.started", ident, tr.turn_id, obs_iso, active=True)
                        tid = tr.turn_id
                        wait_emitted = self._sync_reply_wait(events, tr, sig, ident, tid, obs_iso)
                        if wait_emitted:
                            tr.last_progress_at = now_ts
                        elif title_changed:
                            self._emit_to(events, "run.observed", ident, tid, obs_iso, active=(tr.phase == "running"))

            for sid, tr in list(self._tracked.items()):
                if tr.phase not in _OPEN_PHASES:
                    continue
                if sid in hook_set or alias("session", sid) in hook_set:
                    tr.phase, tr.pending_reply_req_id = "hook_managed", None
                elif scanned is not None and (sid in archived_sids or sid not in seen_sids):
                    tr.phase = "archived" if sid in archived_sids else "ended"
                    if tr.identity_base is not None:
                        self._emit_to(
                            events, "turn.ended", tr.identity_base, tr.turn_id,
                            obs_iso, active=False, request_id=tr.pending_reply_req_id,
                        )
                    tr.pending_reply_req_id = None
                elif tr.phase == "running" and (now_ts - tr.last_progress_at) >= self.idle_seconds:
                    tr.phase = "inferred_idle"
                    if tr.identity_base is not None:
                        self._emit_to(events, "run.idle", tr.identity_base, tr.turn_id, obs_iso, active=False)
            return events
        except Exception:
            return []
