"""Bounded read-only filesystem, SQLite signal extractors, and turn-remap helpers for Antigravity native Swarm."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import stat
from urllib.parse import unquote, urlparse

from collector._outbox_identity import _parse_utc_epoch
from collector.local_titles_extra import (
    _open_regular, _open_ro_sqlite_file, _read_bounded, _read_json_dict,
    _resolve_with_fallbacks, _safe_child, _safe_under,
)
from collector.redactor import alias, sanitize_display_text
from platform_adapters.process import probe_pid_liveness

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_AUX_MEMBER_RE = re.compile(r"^(?:monitor|narrator)(?:-\d+)?$", re.I)
_MENTION_RE = re.compile(r"(?:^|[\s(\[{,;:])@([A-Za-z0-9][A-Za-z0-9_-]{0,31})")
_ANTIGRAVITY_REL_DIRS = (".gemini/antigravity", ".gemini/antigravity-cli", ".gemini/antigravity-ide")
_CANONICAL_OPT_OUT_AGENTS = frozenset({
    "antigravity", "claude", "codex", "codebuddy", "deepseek_harness",
    "kimi_code", "qoder", "qwen_code", "workbuddy", "zcode",
})
_OPT_OUT_ALIASES = {
    "claude_code": "claude", "codex_cli": "codex", "codex_desktop": "codex",
    "cbc": "codebuddy", "kimi": "kimi_code", "qwen": "qwen_code", "qcode": "qwen_code",
    "qoder_cli": "qoder", "qoder-cn": "qoder", "qoder_cn": "qoder", "qodercn": "qoder",
    "qoderclicn": "qoder", "dsh": "deepseek_harness", "deepseek": "deepseek_harness",
    "deepseek-harness": "deepseek_harness",
}
_AM_CMD_MARKERS = (
    "collector/hook_cli.py", "collector.hook_cli", "agent-monitor-hook",
    "--hook-helper", "_hook_script.py", "desktop_runtime.hook_entry",
)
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
    last_assign_epoch: float | None = None
    last_done_epoch: float | None = None
    coord_user_input_epoch: float | None = None
    settled: bool = False
    daemon_dead: bool = False
    is_stalled: bool = False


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


def is_source_opted_out(state_dir, source: object) -> bool:
    if not state_dir or not isinstance(source, str) or not source.strip():
        return False
    raw = source.strip().lower()
    canonical = _OPT_OUT_ALIASES.get(raw, raw)
    if canonical not in _CANONICAL_OPT_OUT_AGENTS:
        return False
    try:
        base = Path(state_dir).expanduser().resolve(strict=True)
    except (OSError, ValueError):
        return False
    sentinel = _safe_child(base, "opt-out", f"{canonical}.off")
    return sentinel is not None and sentinel.is_file()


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


def _is_link_or_junction(st: os.stat_result, path: Path) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    is_junction = getattr(os.path, "isjunction", None)
    if callable(is_junction):
        try:
            if is_junction(path):
                return True
        except OSError:
            return True
    mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return bool(mount_tag and getattr(st, "st_reparse_tag", 0) == mount_tag)


def _inspect_real_entry(path: Path, *, expect_dir: bool | None = None) -> str:
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return "absent"
    except OSError:
        return "error"
    if _is_link_or_junction(st, path):
        return "error"
    if expect_dir is True:
        return "ok" if stat.S_ISDIR(st.st_mode) else "error"
    if expect_dir is False:
        return "ok" if stat.S_ISREG(st.st_mode) else "error"
    return "ok"


def read_db_rows_by_cid_checked(base: Path, cids: set[str] | None = None) -> tuple[dict[str, dict], str]:
    """Read conversation_summaries rows and return `(rows, status)` where status is 'ok', 'absent', or 'error'."""
    if (dir_state := _inspect_real_entry(base, expect_dir=True)) != "ok":
        return {}, dir_state
    if (db_state := _inspect_real_entry(base / "conversation_summaries.db", expect_dir=False)) != "ok":
        return {}, db_state
    con = _open_ro_sqlite_file(_safe_child(base, "conversation_summaries.db"), timeout=_SQLITE_TIMEOUT)
    if con is None:
        return {}, "error"
    out: dict[str, dict] = {}
    try:
        cols = {row[1] for row in con.execute("PRAGMA table_info(conversation_summaries)").fetchall()}
        if "conversation_id" not in cols:
            return {}, "error"
        want = ("conversation_id", "title", "agent_name", "parent_conversation_id", "nesting_depth",
                "status", "killed", "not_fully_idle", "workspace_uris", "last_modified_time", "last_user_input_time")
        present = [col for col in want if col in cols]
        if cids is not None:
            valid = [cid for cid in cids if is_safe_ag_id(cid)]
            if not valid:
                return {}, "ok"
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
        return out, "error"
    finally:
        con.close()
    return out, "ok"


def read_db_rows_by_cid(base: Path, cids: set[str] | None = None) -> dict[str, dict]:
    return read_db_rows_by_cid_checked(base, cids)[0]


def read_antigravity_summary_index(
    antigravity_dir=None,
) -> tuple[dict[str, tuple[str | None, bool, bool, int]], dict[str, str], list[Path], bool]:
    """Return `(by_cid, by_alias, candidate_dirs, summary_complete)` across candidate Antigravity dirs."""
    by_cid: dict[str, tuple[str | None, bool, bool, int]] = {}
    by_alias: dict[str, str] = {}
    bases = antigravity_candidate_dirs(antigravity_dir, None, None)
    ok_dbs = err_dbs = 0
    for base in bases:
        rows, db_status = read_db_rows_by_cid_checked(base)
        ok_dbs += int(db_status == "ok")
        err_dbs += int(db_status == "error")
        for clean_cid, row in rows.items():
            if clean_cid in by_cid:
                continue
            raw_st = row.get("status")
            norm_status = raw_st.strip() if isinstance(raw_st, str) and raw_st.strip() else None
            depth = row.get("nesting_depth")
            by_cid[clean_cid] = (
                norm_status,
                row.get("killed") in (1, True),
                row.get("not_fully_idle") in (1, True),
                depth if type(depth) is int else 0,
            )
            by_alias[alias("session", clean_cid)] = clean_cid
    return by_cid, by_alias, bases, (ok_dbs > 0 and err_dbs == 0)


def antigravity_local_artifacts_exist(cid: str, bases: list[Path]) -> bool:
    """Return True if any local Antigravity artifact for `cid` exists or cannot be proved absent."""
    if not is_safe_ag_id(cid) or not bases:
        return True
    rel_paths = (("conversations", f"{cid}.db"), ("conversations", f"{cid}.pb"),
                 ("brain", cid), ("annotations", f"{cid}.pbtxt"))
    checked_bases = 0
    for base in bases:
        dir_state = _inspect_real_entry(base, expect_dir=True)
        if dir_state == "absent":
            continue
        if dir_state == "error":
            return True
        checked_bases += 1
        for parts in rel_paths:
            cur, absent = base, False
            for idx, part in enumerate(parts):
                cur = cur / part
                state = _inspect_real_entry(cur, expect_dir=(True if idx < len(parts) - 1 else None))
                if state == "absent":
                    absent = True
                    break
                if state == "error":
                    return True
            if not absent:
                return True
    return checked_bases == 0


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


def read_board_signals(
    swarm_dir: Path, business_names: set[str],
) -> tuple[bool, int, int, float | None, float | None, int, float | None]:
    """Read tail of board.jsonl returning (nonempty, head_seq, assign_seq, assign_epoch, biz_epoch, done_seq, done_epoch)."""
    board_path = _safe_child(swarm_dir, "board.jsonl")
    if board_path is None:
        return False, 0, 0, None, None, 0, None
    raw, partial, nonempty = b"", False, False
    try:
        fh, st = _open_regular(board_path)
        if fh is None or st is None:
            return False, 0, 0, None, None, 0, None
        nonempty = st.st_size > 0
        with fh:
            if st.st_size > MAX_BOARD_TAIL_BYTES:
                fh.seek(st.st_size - MAX_BOARD_TAIL_BYTES - 1, os.SEEK_SET)
                partial = fh.read(1) != b"\n"
            raw = fh.read(MAX_BOARD_TAIL_BYTES)
    except OSError:
        return False, 0, 0, None, None, 0, None
    if partial:
        nl = raw.find(b"\n")
        raw = raw[nl + 1:] if nl >= 0 else b""
    head_seq = assign_seq = done_seq = 0
    assign_epoch = biz_board_epoch = done_epoch = None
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
        raw_agent = obj.get("agent")
        agent = raw_agent.strip() if isinstance(raw_agent, str) else ""
        msg_epoch = parse_board_epoch(obj.get("time"))
        if seq >= head_seq:
            head_seq = seq
        if msg_epoch is not None and not (agent and is_auxiliary_member_name(agent)):
            biz_board_epoch = max(biz_board_epoch, msg_epoch) if biz_board_epoch is not None else msg_epoch
        if agent == "coordinator" and isinstance(obj.get("text"), str):
            text = obj["text"]
            if text.lstrip()[:6].lower() == "[done]":
                if seq >= done_seq:
                    done_seq, done_epoch = seq, msg_epoch
            else:
                mentions = {m.lower() for m in _MENTION_RE.findall(text)}
                if any(m == "all" or m in lower_biz or any(b.startswith(f"{m}-") for b in lower_biz) for m in mentions):
                    if seq >= assign_seq:
                        assign_seq, assign_epoch = seq, msg_epoch
    return nonempty or head_seq > 0, head_seq, assign_seq, assign_epoch, biz_board_epoch, done_seq, done_epoch


def _filter_enabled_hook_tree(node: object) -> object:
    if isinstance(node, dict):
        if node.get("enabled") is False:
            return {}
        return {k: _filter_enabled_hook_tree(v) for k, v in node.items() if not (isinstance(v, dict) and v.get("enabled") is False)}
    return [_filter_enabled_hook_tree(x) for x in node] if isinstance(node, list) else node


def _iter_commands(node: object):
    if isinstance(node, dict):
        if node.get("enabled") is False:
            return
        cmd = node.get("command")
        if isinstance(cmd, str) and cmd:
            yield cmd
        for k, v in node.items():
            if k != "command":
                yield from _iter_commands(v)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_commands(item)


def _cmd_matches_state_or_cli(raw: str, state_files: tuple[Path, ...]) -> bool:
    script = raw
    if "-EncodedCommand " in raw:
        try:
            script = base64.b64decode(raw.rsplit("-EncodedCommand ", 1)[1].strip().split()[0]).decode("utf-16-le")
        except Exception:
            return False
    if not any(m in script for m in _AM_CMD_MARKERS):
        return False
    if not state_files:
        return "--state" not in script and ("collector/hook_cli.py" in script or "collector.hook_cli" in script)
    if "-EncodedCommand " in raw or "$ProgressPreference=" in raw:
        for sf in state_files:
            esc = re.sub(r"['‘’‚‛]", lambda m: m[0] * 2, str(sf))
            if f"'--state' '{esc}'" in script:
                return True
        return False
    try:
        argv = shlex.split(raw.split("||", 1)[0])
    except ValueError:
        return False
    targets = {str(sf) for sf in state_files}
    return any(argv[i] == "--state" and argv[i + 1] in targets for i in range(len(argv) - 1))


def hook_config_owned_by_instance(doc: object, state_files: tuple[Path, ...]) -> bool:
    if not isinstance(doc, dict):
        return False
    clean_doc = _filter_enabled_hook_tree(doc)
    if not isinstance(clean_doc, dict) or not clean_doc:
        return False
    if state_files:
        try:
            from desktop_runtime._agent_opt_out import doc_has_instance_antigravity_hooks
            roots = [clean_doc]
            if isinstance(clean_doc.get("hooks"), dict):
                roots.append(clean_doc["hooks"])
            return any(doc_has_instance_antigravity_hooks(sub, sf) for sub in roots for sf in state_files)
        except ImportError:
            pass
    return any(_cmd_matches_state_or_cli(cmd, state_files) for cmd in _iter_commands(clean_doc))


def default_hook_owned_by_instance(state_dir) -> bool:
    cfg_base = _resolve_with_fallbacks(None, "AGENT_MONITOR_GEMINI_CONFIG_DIR", ".gemini/config")
    if cfg_base is None or not cfg_base.is_dir():
        return False
    state_files: tuple[Path, ...] = ()
    if state_dir:
        try:
            sbase = Path(state_dir).expanduser().resolve(strict=True)
            state_files = (sbase / "runtime-state.json", sbase / "state.json")
        except (OSError, ValueError):
            return False
    for parts in (("plugins", "agent-monitor", "hooks.json"), ("hooks.json",)):
        path = _safe_child(cfg_base, *parts)
        if path is not None and path.is_file():
            try:
                doc = json.loads(_read_bounded(path, MAX_SWARM_JSON_BYTES).decode("utf-8-sig", errors="ignore"))
            except (OSError, ValueError):
                continue
            if hook_config_owned_by_instance(doc, state_files):
                return True
    return False


from collector._antigravity_swarm_store import (  # noqa: E402, F401
    apply_preloaded_reopened_turns,
    clear_reopened_turn,
    clear_swarm_settled,
    get_swarm_settled,
    read_reopened_turns_ro,
    record_reopened_turn,
    record_swarm_settled,
    remap_reopened_event_in_tx,
    resolve_reopened_turn,
)
