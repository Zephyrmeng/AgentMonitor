"""Read-only local metadata lookup for Antigravity and Codex hook enrichment."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from collector.redactor import extract_prompt_title, sanitize_display_text

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_STATE_DB = re.compile(r"^state_(\d+)\.sqlite$")
_SQLITE_TIMEOUT = 0.08
_LOOKUP_BUDGET_SECONDS = 0.18
_MAX_STATE_DBS = 2
_MAX_PBTXT_BYTES = 65536

_CLI_SOURCES = {"cli", "exec"}
_CLI_ORIGINATORS = {"codex_exec", "codex_cli_rs", "codex_cli"}
_DESKTOP_ORIGINATORS = {"Codex Desktop", "codex_work_desktop", "codex_bar_account", "codex_bar_activity"}


@dataclass(frozen=True)
class CodexLocalMetadata:
    source: str | None = None
    curated_title: str | None = None
    catalog_title: str | None = None
    fallback_title: str | None = None
    ignored: bool = False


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
    if explicit is not None:
        raw = str(explicit).strip()
        return Path(raw).expanduser() if raw else None
    env_val = os.environ.get(env_key)
    if env_val is not None:
        raw = env_val.strip()
        return Path(raw).expanduser() if raw else None
    return Path.home() / default_rel


def _safe_child(base, *parts):
    """Resolve child under base while rejecting symlinks at every path segment."""
    try:
        if not base.is_dir() or base.is_symlink():
            return None
        base_resolved = base.resolve(strict=True)
        cur = base
        for part in parts:
            cur = cur / part
            if cur.is_symlink():
                return None
        if not cur.exists():
            return None
        resolved = cur.resolve(strict=True)
        if not resolved.is_relative_to(base_resolved):
            return None
        return resolved
    except OSError:
        return None


def _read_bounded_file(path, limit):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        fh = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with fh:
        return fh.read(limit)


def _open_readonly_sqlite(base, *parts, timeout=_SQLITE_TIMEOUT):
    target = _safe_child(base, *parts)
    if target is None or not target.is_file():
        return None
    return sqlite3.connect(f"{target.as_uri()}?mode=ro", uri=True, timeout=max(0.01, timeout))


def lookup_antigravity_title(conversation_id, *, antigravity_dir=None):
    """Best-effort read-only title lookup from Antigravity annotations and summary DB."""
    if not _safe_id(conversation_id):
        return None
    base = _resolve_dir(antigravity_dir, "AGENT_MONITOR_ANTIGRAVITY_DIR", ".gemini/antigravity")
    if base is None:
        return None

    ann = _safe_child(base, "annotations", f"{conversation_id}.pbtxt")
    if ann is not None and ann.is_file():
        try:
            raw_text = _read_bounded_file(ann, _MAX_PBTXT_BYTES).decode("utf-8", errors="ignore")
            raw_title = _extract_top_level_pbtxt_title_raw(raw_text)
            if raw_title is not None and raw_title.strip():
                # An explicit title was present: return it if safe, else refuse fallback.
                return sanitize_display_text(raw_title, max_len=80)
        except OSError:
            pass

    con = None
    try:
        con = _open_readonly_sqlite(base, "conversation_summaries.db")
        if con is not None:
            row = con.execute(
                "SELECT title, agent_name FROM conversation_summaries WHERE conversation_id = ? LIMIT 1",
                (conversation_id,),
            ).fetchone()
            if row:
                db_title, agent_name = row
                if isinstance(db_title, str) and db_title.strip():
                    return sanitize_display_text(db_title, max_len=80)
                return sanitize_display_text(agent_name, max_len=80)
    except (OSError, sqlite3.Error):
        pass
    finally:
        if con is not None:
            con.close()
    return None


def _is_ignored_codex_source(source_value):
    if isinstance(source_value, str) and source_value.strip().startswith("{"):
        try:
            parsed = json.loads(source_value)
        except ValueError:
            return False
        sub = parsed.get("subagent") if isinstance(parsed, dict) else None
        if isinstance(sub, dict) and "other" in sub:
            return True
    return False


def classify_codex_source(source_value, originator, *, has_tui_marker=False, source_kind=None, thread_source=None):
    """Classify local Codex host as codex_cli / codex_desktop, or None when internal/unknown."""
    if _is_ignored_codex_source(source_value):
        return None
    if has_tui_marker:
        return "codex_cli"
    if isinstance(source_value, str) and source_value.strip() in _CLI_SOURCES:
        return "codex_cli"
    if isinstance(originator, str):
        orig = originator.strip()
        if orig in _CLI_ORIGINATORS:
            return "codex_cli"
        if orig in _DESKTOP_ORIGINATORS:
            return "codex_desktop"
    if isinstance(source_value, str) and source_value.strip() == "vscode":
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


def lookup_codex_metadata(session_id, *, codex_dir=None):
    """Best-effort read-only host classification and title lookup for local Codex sessions."""
    if not _safe_id(session_id):
        return CodexLocalMetadata()
    base = _resolve_dir(codex_dir, "AGENT_MONITOR_CODEX_DIR", ".codex")
    if base is None or not base.is_dir() or base.is_symlink():
        return CodexLocalMetadata()

    deadline = time.monotonic() + _LOOKUP_BUDGET_SECONDS
    marker = _safe_child(base, "tui-thread-reference-capabilities", session_id)
    has_tui = marker is not None and marker.is_file()

    detected_source = "codex_cli" if has_tui else None
    curated = None
    catalog_title = None
    fallback = None

    for db_name in _state_dbs(base):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        con = None
        try:
            con = _open_readonly_sqlite(base, db_name, timeout=min(_SQLITE_TIMEOUT, remaining))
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
                if detected_source is None:
                    detected_source = classify_codex_source(src_val, orig_val, has_tui_marker=has_tui)
                curated = sanitize_display_text(name_val, max_len=80)
                fallback = extract_prompt_title(title_val) or extract_prompt_title(first_msg)
                break
        except (OSError, sqlite3.Error):
            continue
        finally:
            if con is not None:
                con.close()

    remaining = deadline - time.monotonic()
    if remaining > 0 and (detected_source is None or curated is None):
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
        source=detected_source,
        curated_title=curated,
        catalog_title=catalog_title,
        fallback_title=fallback,
    )
