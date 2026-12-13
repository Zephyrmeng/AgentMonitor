"""Bounded read-only filesystem and SQLite signal extractors for Antigravity native Swarm."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import unquote, urlparse

from collector._outbox_identity import _parse_utc_epoch
from collector.local_titles_extra import (
    _open_regular, _open_ro_sqlite_file, _read_bounded, _read_json_dict,
    _resolve_with_fallbacks, _safe_child, _safe_under,
)
from collector.redactor import sanitize_display_text
from platform_adapters.process import probe_pid_liveness

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_AUX_MEMBER_RE = re.compile(r"^(?:monitor|narrator)(?:-\d+)?$", re.I)
_MENTION_RE = re.compile(r"(?:^|[\s(\[{,;:])@([A-Za-z0-9][A-Za-z0-9_-]{0,31})")
_ANTIGRAVITY_REL_DIRS = (".gemini/antigravity", ".gemini/antigravity-cli", ".gemini/antigravity-ide")
_SQLITE_TIMEOUT = 0.08
MAX_SWARM_JSON_BYTES = 65536
MAX_BOARD_TAIL_BYTES = 32768


@dataclass(frozen=True)
class SwarmMemberInfo:
    name: str
    conversation_id: str
    role: str
    wake_mode: str | None = None
    killed: bool = False
    is_auxiliary: bool = False
    db_status: str | None = None
    not_fully_idle: bool = False


@dataclass(frozen=True)
class SwarmClusterSnapshot:
    swarm_id: str
    title: str | None
    members_by_cid: dict[str, SwarmMemberInfo]
    active_worker_count: int
    total_worker_count: int
    last_done_seq: int
    last_assign_seq: int
    last_board_epoch: float | None
    latest_activity_epoch: float | None
    coordinator_workspace_path: str | None
    is_active: bool
    coordinator_target_kind: str
    activity_detail: str | None


@dataclass(frozen=True)
class AntigravityLocalMetadata:
    title: str | None = None
    agent_name: str | None = None
    parent_conversation_id: str | None = None
    nesting_depth: int | None = None
    status: str | None = None
    killed: bool | None = None
    not_fully_idle: bool | None = None
    workspace_path: str | None = None
    last_user_input_epoch: float | None = None
    swarm: SwarmClusterSnapshot | None = None
    swarm_member: SwarmMemberInfo | None = None


def is_safe_ag_id(value) -> bool:
    return isinstance(value, str) and bool(_SAFE_ID.fullmatch(value)) and ".." not in value


def is_auxiliary_member_name(name: str) -> bool:
    return bool(_AUX_MEMBER_RE.fullmatch(name))


def antigravity_candidate_dirs(antigravity_dir, artifact_dir, transcript_path) -> list[Path]:
    if antigravity_dir is not None or "AGENT_MONITOR_ANTIGRAVITY_DIR" in os.environ:
        base = _resolve_with_fallbacks(antigravity_dir, "AGENT_MONITOR_ANTIGRAVITY_DIR", ".gemini/antigravity")
        return [base] if base is not None else []
    candidates = [Path.home() / rel for rel in _ANTIGRAVITY_REL_DIRS]
    hinted = [
        base for hint, is_dir in ((artifact_dir, True), (transcript_path, False)) if hint
        for base in candidates if _safe_under(base, hint, expect_dir=is_dir) is not None
    ]
    deduped = list(dict.fromkeys(hinted))
    return deduped + [b for b in candidates if b not in deduped]


def parse_db_epoch(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value) / 1000.0 if value > 1e12 else float(value)
    return _parse_utc_epoch(value.strip()) if isinstance(value, str) and value.strip() else None


def parse_board_epoch(value) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z") or "+" in raw[10:] or (len(raw) > 19 and "-" in raw[19:]):
        return _parse_utc_epoch(raw)
    try:
        return datetime.fromisoformat(raw).astimezone().timestamp()
    except (ValueError, OSError):
        return None


def extract_workspace_path(raw_uris) -> str | None:
    if isinstance(raw_uris, list):
        items = raw_uris
    elif isinstance(raw_uris, str) and raw_uris.strip():
        text = raw_uris.strip()
        try:
            parsed = json.loads(text) if text.startswith("[") else None
        except ValueError:
            parsed = None
        items = parsed if isinstance(parsed, list) else [p.strip() for p in re.split(r"[\r\n,]+", text) if p.strip()]
    else:
        return None
    for item in items:
        if not isinstance(item, str) or not item.strip() or "\x00" in item:
            continue
        tok = item.strip()
        if tok.startswith("file://"):
            decoded = unquote(urlparse(tok).path or "")
            decoded = decoded[1:] if re.match(r"^/[A-Za-z]:[/\\]", decoded) else decoded
            if decoded and "\x00" not in decoded:
                return decoded
        elif tok.startswith("/") or re.match(r"^[A-Za-z]:[/\\]", tok):
            return tok
    return None


def read_json_dict_safe(path: Path | None, limit: int) -> dict | None:
    return _read_json_dict(path, limit) if path is not None else None


def probe_daemons_alive(base: Path) -> bool | None:
    daemon_dir = _safe_child(base, "daemon")
    if daemon_dir is None or not daemon_dir.is_dir():
        return None
    try:
        entries = sorted(os.scandir(daemon_dir), key=lambda e: e.name)[:16]
    except OSError:
        return None
    checked = 0
    for entry in entries:
        if entry.name.startswith("hub_") and entry.name.endswith(".json"):
            doc = read_json_dict_safe(_safe_child(daemon_dir, entry.name), 16384)
            pid = doc.get("pid") if isinstance(doc, dict) else None
            if type(pid) is int and pid > 0:
                checked += 1
                if probe_pid_liveness(pid) is not False:
                    return True
    return False if checked > 0 else None


def read_db_rows_by_cid(base: Path, cids: set[str] | None = None) -> dict[str, dict]:
    con = _open_ro_sqlite_file(_safe_child(base, "conversation_summaries.db"), timeout=_SQLITE_TIMEOUT)
    if con is None:
        return {}
    out: dict[str, dict] = {}
    try:
        cols = {row[1] for row in con.execute("PRAGMA table_info(conversation_summaries)").fetchall()}
        if "conversation_id" not in cols:
            return {}
        want = ("conversation_id", "title", "agent_name", "parent_conversation_id", "nesting_depth",
                "status", "killed", "not_fully_idle", "workspace_uris", "last_modified_time", "last_user_input_time")
        present = [col for col in want if col in cols]
        if cids is not None:
            valid = [cid for cid in cids if is_safe_ag_id(cid)]
            if not valid:
                return {}
            q = f"SELECT {', '.join(present)} FROM conversation_summaries WHERE conversation_id IN ({','.join('?' for _ in valid)})"
            rows = con.execute(q, tuple(valid)).fetchall()
        else:
            rows = con.execute(f"SELECT {', '.join(present)} FROM conversation_summaries").fetchall()
        for row in rows:
            mapped = dict(zip(present, row))
            cid = mapped.get("conversation_id")
            if isinstance(cid, str) and cid.strip() and cid.strip() not in out:
                out[cid.strip()] = mapped
    except (OSError, sqlite3.Error):
        return out
    finally:
        con.close()
    return out


def read_pbtxt_title(base: Path, cid: str, extractor) -> tuple[bool, str | None]:
    ann = _safe_child(base, "annotations", f"{cid}.pbtxt")
    if ann is not None and ann.is_file() and callable(extractor):
        try:
            raw = extractor(_read_bounded(ann, MAX_SWARM_JSON_BYTES).decode("utf-8", errors="ignore"))
            if raw is not None and raw.strip():
                return True, sanitize_display_text(raw, max_len=80)
        except OSError:
            pass
    return False, None


def read_board_signals(swarm_dir: Path, business_names: set[str]) -> tuple[int, int, float | None, int, float | None]:
    """Read tail of board.jsonl returning (head_seq, assign_seq, board_epoch, done_seq, done_epoch) without retaining text."""
    board_path = _safe_child(swarm_dir, "board.jsonl")
    if board_path is None:
        return 0, 0, None, 0, None
    raw, mtime_epoch, partial = b"", None, False
    try:
        fh, st = _open_regular(board_path)
        if fh is None or st is None:
            return 0, 0, None, 0, None
        with fh:
            mtime_epoch = float(st.st_mtime)
            if st.st_size > MAX_BOARD_TAIL_BYTES:
                fh.seek(st.st_size - MAX_BOARD_TAIL_BYTES, os.SEEK_SET)
                partial = True
            raw = fh.read(MAX_BOARD_TAIL_BYTES)
    except OSError:
        return 0, 0, mtime_epoch, 0, None
    if partial:
        nl = raw.find(b"\n")
        raw = raw[nl + 1:] if nl >= 0 else b""
    head_seq = assign_seq = done_seq = 0
    board_epoch, done_epoch = mtime_epoch, None
    lower_biz = {n.lower() for n in business_names}
    for line in raw.decode("utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        seq = obj.get("seq") if isinstance(obj, dict) else None
        if type(seq) is not int or seq <= 0:
            continue
        msg_epoch = parse_board_epoch(obj.get("time"))
        if seq >= head_seq:
            head_seq = seq
            if msg_epoch is not None:
                board_epoch = max(board_epoch, msg_epoch) if board_epoch is not None else msg_epoch
        if obj.get("agent") == "coordinator" and isinstance(obj.get("text"), str):
            text = obj["text"]
            if text.lstrip()[:6].lower() == "[done]":
                if seq >= done_seq:
                    done_seq, done_epoch = seq, (msg_epoch if msg_epoch is not None else mtime_epoch)
            else:
                mentions = {m.lower() for m in _MENTION_RE.findall(text)}
                if any(m == "all" or m in lower_biz or any(b.startswith(f"{m}-") for b in lower_biz) for m in mentions):
                    assign_seq = max(assign_seq, seq)
    return head_seq, assign_seq, board_epoch, done_seq, done_epoch
