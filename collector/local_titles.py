"""Read-only local metadata lookup for all 8 supported local agents."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from collector.local_titles_extra import (
    WorkBuddyLocalMetadata, _extract_claude_index_title, _extract_claude_jsonl_title,
    _open_ro_sqlite_file, _read_bounded as _read_bounded_file, _read_qwen_sidecar,
    _resolve_with_fallbacks, _safe_child, _safe_under, _scan_projects,
    is_kimi_session_lock_alive, lookup_claude_title, lookup_codebuddy_metadata, lookup_kimi_title, lookup_qwen_code_title,
    lookup_workbuddy_metadata, lookup_workbuddy_title, lookup_zcode_title, read_kimi_session_lock,
)
from collector.redactor import extract_prompt_title, sanitize_display_text

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_STATE_DB = re.compile(r"^state_(\d+)\.sqlite$")
_SQLITE_TIMEOUT = 0.08
_LOOKUP_BUDGET_SECONDS = 0.18
_MAX_STATE_DBS = 2
_MAX_PBTXT_BYTES = 65536
_MAX_CONFIG_TOML_BYTES = 65536
_ANTIGRAVITY_REL_DIRS = (".gemini/antigravity", ".gemini/antigravity-cli", ".gemini/antigravity-ide")
_IGNORED_CODEX_SUBAGENTS = frozenset({"review", "compact", "memory_consolidation"})

_CLI_SOURCES = {"cli", "exec"}
_CLI_ORIGINATORS = {"codex_exec", "codex_cli_rs", "codex_cli"}
_DESKTOP_ORIGINATORS = {"codex desktop", "codex_work_desktop", "codex_bar_account", "codex_bar_activity"}


@dataclass(frozen=True)
class AntigravityLocalMetadata:
    title: str | None = None
    agent_name: str | None = None
    parent_conversation_id: str | None = None
    nesting_depth: int | None = None
    status: str | None = None
    killed: bool | None = None


@dataclass(frozen=True)
class CodexLocalMetadata:
    source: str | None = None
    curated_title: str | None = None
    catalog_title: str | None = None
    fallback_title: str | None = None
    ignored: bool = False
    non_interactive: bool = False


def _safe_id(value):
    return isinstance(value, str) and bool(_SAFE_ID.fullmatch(value)) and ".." not in value


def _decode_pbtxt_string(raw):
    out = bytearray()
    i = 0
    n = len(raw)
    escapes = {"n": 0x0A, "r": 0x0D, "t": 0x09, '"': 0x22, "'": 0x27, "\\": 0x5C}
    while i < n:
        ch = raw[i]
        if ch != "\\":
            out.extend(ch.encode("utf-8", errors="ignore"))
            i += 1
            continue
        i += 1
        if i >= n:
            break
        nxt = raw[i]
        if nxt in escapes:
            out.append(escapes[nxt])
            i += 1
        elif nxt in "01234567":
            end = min(i + 3, n)
            j = i
            while j < end and raw[j] in "01234567":
                j += 1
            out.append(int(raw[i:j], 8) & 0xFF)
            i = j
        elif nxt == "x" and i + 2 < n:
            try:
                out.append(int(raw[i + 1:i + 3], 16))
                i += 3
            except ValueError:
                out.extend(b"x")
                i += 1
        elif nxt == "u" and i + 4 < n:
            try:
                cp = int(raw[i + 1:i + 5], 16)
                out.extend(chr(cp).encode("utf-8", errors="ignore"))
                i += 5
            except ValueError:
                out.extend(b"u")
                i += 1
        else:
            out.extend(nxt.encode("utf-8", errors="ignore"))
            i += 1
    return out.decode("utf-8", errors="ignore")


def _extract_top_level_pbtxt_title_raw(text):
    """Scan pbtxt at brace depth 0, skipping # comments and nested message blocks."""
    if not isinstance(text, str):
        return None
    i = 0
    n = len(text)
    depth = 0
    while i < n:
        ch = text[i]
        if ch == "#":
            nl = text.find("\n", i)
            if nl == -1:
                break
            i = nl + 1
            continue
        if ch in ('"', "'"):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch in "{<":
            depth += 1
            i += 1
            continue
        if ch in "}>":
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0 and (ch.isalpha() or ch == "_"):
            start = i
            while i < n and (text[i].isalnum() or text[i] == "_"):
                i += 1
            ident = text[start:i]
            while i < n and text[i] in " \t":
                i += 1
            if ident == "title" and i < n and text[i] == ":":
                i += 1
                while i < n and text[i] in " \t":
                    i += 1
                if i < n and text[i] == '"':
                    i += 1
                    val_start = i
                    while i < n:
                        if text[i] == "\\":
                            i += 2
                            continue
                        if text[i] == '"':
                            return _decode_pbtxt_string(text[val_start:i])
                        i += 1
                    return None
            continue
        i += 1
    return None


def parse_pbtxt_title(text):
    raw = _extract_top_level_pbtxt_title_raw(text)
    return sanitize_display_text(raw, max_len=80) if raw is not None else None


def _resolve_dir(explicit, env_key, default_rel):
    return _resolve_with_fallbacks(explicit, env_key, default_rel)


def _open_readonly_sqlite(base, *parts, timeout=_SQLITE_TIMEOUT):
    return _open_ro_sqlite_file(_safe_child(base, *parts), timeout=timeout)


def _antigravity_candidate_dirs(antigravity_dir, artifact_dir, transcript_path):
    if antigravity_dir is not None or "AGENT_MONITOR_ANTIGRAVITY_DIR" in os.environ:
        base = _resolve_dir(antigravity_dir, "AGENT_MONITOR_ANTIGRAVITY_DIR", ".gemini/antigravity")
        return [base] if base is not None else []
    home = Path.home()
    candidates = [home / rel for rel in _ANTIGRAVITY_REL_DIRS]
    hinted = []
    for hint, is_dir in ((artifact_dir, True), (transcript_path, False)):
        if not hint:
            continue
        for base in candidates:
            if _safe_under(base, hint, expect_dir=is_dir) is not None and base not in hinted:
                hinted.append(base)
    return hinted + [base for base in candidates if base not in hinted]


def _lookup_antigravity_in_dir(base, conversation_id):
    ann_found = False
    ann_title = None
    ann = _safe_child(base, "annotations", f"{conversation_id}.pbtxt")
    if ann is not None and ann.is_file():
        try:
            raw_text = _read_bounded_file(ann, _MAX_PBTXT_BYTES).decode("utf-8", errors="ignore")
            raw_title = _extract_top_level_pbtxt_title_raw(raw_text)
            if raw_title is not None and raw_title.strip():
                ann_found = True
                ann_title = sanitize_display_text(raw_title, max_len=80)
        except OSError:
            pass

    db_found = False
    db_title = agent_name = parent_id = status = None
    nesting_depth = killed = None
    con = None
    try:
        con = _open_readonly_sqlite(base, "conversation_summaries.db")
        if con is not None:
            cols = {row[1] for row in con.execute("PRAGMA table_info(conversation_summaries)").fetchall()}
            if "conversation_id" in cols:
                want = ("title", "agent_name", "parent_conversation_id", "nesting_depth", "status", "killed")
                present = [col for col in want if col in cols]
                if present:
                    row = con.execute(
                        f"SELECT {', '.join(present)} FROM conversation_summaries WHERE conversation_id = ? LIMIT 1",
                        (conversation_id,),
                    ).fetchone()
                    if row:
                        db_found = True
                        mapped = dict(zip(present, row))
                        raw_db_title = mapped.get("title")
                        raw_agent = mapped.get("agent_name")
                        if isinstance(raw_db_title, str) and raw_db_title.strip():
                            db_title = sanitize_display_text(raw_db_title, max_len=80)
                        elif isinstance(raw_agent, str) and raw_agent.strip():
                            db_title = sanitize_display_text(raw_agent, max_len=80)
                        agent_name = sanitize_display_text(raw_agent, max_len=80)
                        raw_parent = mapped.get("parent_conversation_id")
                        if isinstance(raw_parent, str) and raw_parent.strip() and raw_parent != conversation_id:
                            parent_id = raw_parent.strip()
                        if type(mapped.get("nesting_depth")) is int:
                            nesting_depth = mapped["nesting_depth"]
                        if isinstance(mapped.get("status"), str) and mapped["status"].strip():
                            status = mapped["status"].strip()
                        if mapped.get("killed") in (0, 1, False, True):
                            killed = bool(mapped["killed"])
    except (OSError, sqlite3.Error):
        pass
    finally:
        if con is not None:
            con.close()

    if not ann_found and not db_found:
        return None
    final_title = ann_title if ann_found else db_title
    return AntigravityLocalMetadata(
        title=final_title,
        agent_name=agent_name,
        parent_conversation_id=parent_id,
        nesting_depth=nesting_depth,
        status=status,
        killed=killed,
    )


def lookup_antigravity_metadata(conversation_id, *, antigravity_dir=None, artifact_dir=None, transcript_path=None):
    """Best-effort read-only metadata lookup across Antigravity App / CLI / IDE data dirs."""
    if not _safe_id(conversation_id):
        return AntigravityLocalMetadata()
    for base in _antigravity_candidate_dirs(antigravity_dir, artifact_dir, transcript_path):
        meta = _lookup_antigravity_in_dir(base, conversation_id)
        if meta is not None:
            return meta
    return AntigravityLocalMetadata()


def lookup_antigravity_title(conversation_id, *, antigravity_dir=None, artifact_dir=None, transcript_path=None):
    """Best-effort read-only title lookup from Antigravity annotations and summary DB."""
    return lookup_antigravity_metadata(
        conversation_id, antigravity_dir=antigravity_dir, artifact_dir=artifact_dir, transcript_path=transcript_path,
    ).title


def _is_ignored_codex_source(source_value):
    if isinstance(source_value, str) and source_value.strip().startswith("{"):
        try:
            parsed = json.loads(source_value)
        except ValueError:
            return False
        if isinstance(parsed, dict):
            if "internal" in parsed:
                return True
            sub = parsed.get("subagent")
            if isinstance(sub, dict) and "other" in sub:
                return True
            if isinstance(sub, str) and sub in _IGNORED_CODEX_SUBAGENTS:
                return True
    return False


def is_codex_exec_session(source_value, originator):
    return ((isinstance(source_value, str) and source_value.strip().lower() == "exec")
            or (isinstance(originator, str) and originator.strip().lower() == "codex_exec"))


def classify_codex_source(source_value, originator, *, has_tui_marker=False, source_kind=None, thread_source=None):
    """Classify local Codex host as codex_cli / codex_desktop, or None when internal/unknown."""
    if _is_ignored_codex_source(source_value):
        return None
    if has_tui_marker:
        return "codex_cli"
    if isinstance(source_value, str) and source_value.strip().lower() in _CLI_SOURCES:
        return "codex_cli"
    if isinstance(originator, str):
        orig = originator.strip().lower()
        if orig in _CLI_ORIGINATORS:
            return "codex_cli"
        if orig in _DESKTOP_ORIGINATORS:
            return "codex_desktop"
    if isinstance(source_value, str) and source_value.strip().lower() in {"vscode", "codex_desktop", "codex desktop"}:
        return "codex_desktop"
    if isinstance(source_kind, str):
        kind = source_kind.strip().lower()
        if kind in _CLI_SOURCES:
            return "codex_cli"
        if kind == "vscode" and thread_source in (None, "", "user"):
            return "codex_desktop"
    return None


def _state_dbs(base):
    found = []
    try:
        if not base.is_dir() or base.is_symlink():
            return []
        for entry in base.iterdir():
            if entry.is_symlink():
                continue
            match = _STATE_DB.fullmatch(entry.name)
            if match and entry.is_file():
                found.append((int(match.group(1)), entry.name))
    except OSError:
        return []
    found.sort(key=lambda item: item[0], reverse=True)
    return [name for _, name in found[:_MAX_STATE_DBS]]


def _resolve_codex_sqlite_dirs(base, *, allow_env):
    dirs = []
    if allow_env:
        raw_env = os.environ.get("CODEX_SQLITE_HOME", "").strip()
        if raw_env:
            cand = Path(raw_env).expanduser()
            if cand.is_dir() and not cand.is_symlink():
                dirs.append(cand)
    cfg = _safe_child(base, "config.toml")
    if cfg is not None and cfg.is_file():
        try:
            import tomllib
            parsed = tomllib.loads(_read_bounded_file(cfg, _MAX_CONFIG_TOML_BYTES).decode("utf-8-sig"))
            raw_home = parsed.get("sqlite_home") if isinstance(parsed, dict) else None
            if isinstance(raw_home, str) and raw_home.strip():
                cand = Path(raw_home.strip()).expanduser()
                if cand.is_dir() and not cand.is_symlink() and cand not in dirs:
                    dirs.append(cand)
        except Exception:
            pass
    if base not in dirs:
        dirs.append(base)
    return dirs


def lookup_codex_metadata(session_id, *, codex_dir=None):
    """Best-effort read-only host classification and title lookup for local Codex sessions."""
    if not _safe_id(session_id):
        return CodexLocalMetadata()
    base = _resolve_with_fallbacks(codex_dir, "AGENT_MONITOR_CODEX_DIR", ".codex", ("CODEX_HOME",))
    if base is None or not base.is_dir() or base.is_symlink():
        return CodexLocalMetadata()

    deadline = time.monotonic() + _LOOKUP_BUDGET_SECONDS
    marker = _safe_child(base, "tui-thread-reference-capabilities", session_id)
    has_tui = marker is not None and marker.is_file()

    detected_source = "codex_cli" if has_tui else None
    curated = catalog_title = fallback = non_interactive = None

    allow_env_sqlite = codex_dir is None and "AGENT_MONITOR_CODEX_DIR" not in os.environ
    found_state = False
    for db_dir in _resolve_codex_sqlite_dirs(base, allow_env=allow_env_sqlite):
        if found_state:
            break
        for db_name in _state_dbs(db_dir):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            con = None
            try:
                con = _open_readonly_sqlite(db_dir, db_name, timeout=min(_SQLITE_TIMEOUT, remaining))
                if con is None:
                    continue
                row = con.execute(
                    "SELECT source, originator, name, title, first_user_message FROM threads WHERE id = ? LIMIT 1",
                    (session_id,),
                ).fetchone()
                if row:
                    src_val, orig_val, name_val, title_val, first_msg = row
                    if _is_ignored_codex_source(src_val):
                        return CodexLocalMetadata(ignored=True)
                    state_source = classify_codex_source(src_val, orig_val)
                    detected_source = detected_source or state_source
                    if state_source is not None or is_codex_exec_session(src_val, orig_val):
                        non_interactive = is_codex_exec_session(src_val, orig_val)
                    curated = sanitize_display_text(name_val, max_len=80)
                    fallback = extract_prompt_title(title_val) or extract_prompt_title(first_msg)
                    found_state = True
                    break
            except (OSError, sqlite3.Error):
                continue
            finally:
                if con is not None:
                    con.close()

    remaining = deadline - time.monotonic()
    if remaining > 0 and (detected_source is None or curated is None or non_interactive is None):
        con = None
        try:
            con = _open_readonly_sqlite(base, "sqlite", "codex.db", timeout=min(_SQLITE_TIMEOUT, remaining))
            if con is not None:
                row = con.execute(
                    "SELECT source_kind, thread_source, display_title "
                    "FROM local_thread_catalog WHERE thread_id = ? LIMIT 1",
                    (session_id,),
                ).fetchone()
                if row:
                    skind, tsrc, dtitle = row
                    if non_interactive is None:
                        non_interactive = is_codex_exec_session(skind, None)
                    if detected_source is None:
                        detected_source = classify_codex_source(
                            None, None, has_tui_marker=has_tui, source_kind=skind, thread_source=tsrc,
                        )
                    catalog_title = sanitize_display_text(dtitle, max_len=80)
        except (OSError, sqlite3.Error):
            pass
        finally:
            if con is not None:
                con.close()

    return CodexLocalMetadata(
        source=detected_source, curated_title=curated, catalog_title=catalog_title,
        fallback_title=fallback, non_interactive=bool(non_interactive),
    )


def _qoder_candidate_dirs(qoder_dir, transcript_path):
    if qoder_dir is not None or "AGENT_MONITOR_QODER_DIR" in os.environ:
        base = _resolve_dir(qoder_dir, "AGENT_MONITOR_QODER_DIR", ".qoder")
        return [base] if base is not None else []
    env_dirs = [Path(v).expanduser() for k in ("QODER_CONFIG_DIR", "QODERCN_CONFIG_DIR", "QODER_HOME")
                if (v := os.environ.get(k, "").strip())]
    candidates = list(dict.fromkeys([*env_dirs, Path.home() / ".qoder", Path.home() / ".qoder-cn"]))
    if transcript_path:
        hinted = [b for b in candidates if _safe_under(b, transcript_path) is not None]
        return hinted + [b for b in candidates if b not in hinted]
    return candidates


def lookup_qoder_title(session_id, *, transcript_path=None, qoder_dir=None):
    """Read-only Qoder / Qoder CN title lookup across ~/.qoder and ~/.qoder-cn projects."""
    if not _safe_id(session_id):
        return None
    deadline = time.monotonic() + _LOOKUP_BUDGET_SECONDS

    def probe_dir(folder, explicit_jsonl=None):
        jsonl = explicit_jsonl or _safe_child(folder, f"{session_id}.jsonl")
        sidecar_name = (jsonl.name[:-6] + ".title.json"
                        if jsonl is not None and jsonl.name.endswith(".jsonl") else f"{session_id}.title.json")
        sc = _safe_child(folder, sidecar_name)
        if sc is not None and sc.is_file():
            found, title = _read_qwen_sidecar(sc)
            if found:
                return True, title
        if jsonl is not None and jsonl.is_file():
            found, title = _extract_claude_jsonl_title(jsonl)
            if found:
                return True, title
        idx = _safe_child(folder, "sessions-index.json")
        return _extract_claude_index_title(idx, session_id) if idx is not None and idx.is_file() else (False, None)

    for base in _qoder_candidate_dirs(qoder_dir, transcript_path):
        projects_dir = _safe_child(base, "projects")
        if projects_dir is None or not projects_dir.is_dir():
            continue
        safe_tx = _safe_under(projects_dir, transcript_path)
        if safe_tx is not None:
            found, title = probe_dir(safe_tx.parent, safe_tx)
            if found:
                return title
        found, title = _scan_projects(projects_dir, deadline, probe_dir)
        if found:
            return title
    return None
