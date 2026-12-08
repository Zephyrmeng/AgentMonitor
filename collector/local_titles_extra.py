"""Read-only local metadata/title helpers for Claude Code, WorkBuddy, Kimi Code, ZCode, Qwen Code, and Qoder."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import socket
import sqlite3
import stat
import time

from collector.redactor import extract_prompt_title, sanitize_display_text

_SQLITE_TIMEOUT = 0.08
_LOOKUP_BUDGET_SECONDS = 0.18
_MAX_HEAD_BYTES, _MAX_TAIL_BYTES = 32768, 262144
_MAX_SIDECAR_BYTES, _MAX_STATE_JSON_BYTES, _MAX_INDEX_BYTES = 16384, 65536, 524288
_MAX_SCAN_PROJECTS = 64


@dataclass(frozen=True)
class WorkBuddyLocalMetadata:
    title: str | None = None
    cwd: str | None = None
    status: str | None = None
    transport: str | None = None


def _is_safe_id(value: object) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 128 and ".." not in value
            and value[0].isalnum() and all(c.isalnum() or c in "_.-" for c in value))


def _resolve_with_fallbacks(
    explicit: str | Path | None, env_key: str, default_rel: str, fallback_envs: tuple[str, ...] = (),
) -> Path | None:
    if explicit is not None:
        raw = str(explicit).strip()
        return Path(raw).expanduser() if raw else None
    if env_key in os.environ:
        raw = os.environ[env_key].strip()
        return Path(raw).expanduser() if raw else None
    for key in fallback_envs:
        raw = os.environ.get(key, "").strip()
        if raw:
            return Path(raw).expanduser()
    return Path.home() / default_rel


def _no_symlink_walk(root: Path, rel: Path) -> bool:
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    return True


def _safe_child(base: Path, *parts: str) -> Path | None:
    try:
        if not base.is_dir() or base.is_symlink() or not _no_symlink_walk(base, Path(*parts)):
            return None
        cur = base.joinpath(*parts)
        if not cur.exists():
            return None
        resolved = cur.resolve(strict=True)
        return resolved if resolved.is_relative_to(base.resolve(strict=True)) else None
    except OSError:
        return None


def _safe_under(base: Path, candidate: str | Path | None, *, expect_dir: bool = False) -> Path | None:
    if not candidate:
        return None
    try:
        if not base.is_dir() or base.is_symlink():
            return None
        base_resolved, raw = base.resolve(strict=True), Path(candidate)
        if not raw.is_absolute() or raw.is_symlink():
            return None
        for root in (base, base_resolved):
            if raw.is_relative_to(root):
                if not _no_symlink_walk(root, raw.relative_to(root)):
                    return None
                break
        resolved = raw.resolve(strict=True)
        if not resolved.is_relative_to(base_resolved) or not _no_symlink_walk(base_resolved, resolved.relative_to(base_resolved)):
            return None
        st = os.lstat(resolved)
        return resolved if (stat.S_ISDIR(st.st_mode) if expect_dir else stat.S_ISREG(st.st_mode)) else None
    except (OSError, ValueError):
        return None


def _open_regular(path: Path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return None, None
        return os.fdopen(fd, "rb"), st
    except BaseException:
        os.close(fd)
        raise


def _read_bounded(path: Path, limit: int) -> bytes:
    fh, _ = _open_regular(path)
    if fh is None:
        return b""
    with fh:
        return fh.read(limit)


def _read_json_dict(path: Path, limit: int) -> dict | None:
    try:
        parsed = json.loads(_read_bounded(path, limit).decode("utf-8", errors="ignore"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError):
        return None


def _read_jsonl_slices(path: Path, *, head: int = _MAX_HEAD_BYTES, tail: int = _MAX_TAIL_BYTES) -> list[str]:
    fh, st = _open_regular(path)
    if fh is None or st is None:
        return []
    with fh:
        if st.st_size <= head + tail:
            return fh.read(head + tail).decode("utf-8", errors="ignore").splitlines()
        head_raw = fh.read(head)
        fh.seek(max(0, st.st_size - tail))
        tail_raw = fh.read(tail)
    return (head_raw.decode("utf-8", errors="ignore").splitlines()[:-1]
            + tail_raw.decode("utf-8", errors="ignore").splitlines()[1:])


def _iter_jsonl_dicts(path: Path, *, head: int = _MAX_HEAD_BYTES, tail: int = _MAX_TAIL_BYTES):
    try:
        lines = _read_jsonl_slices(path, head=head, tail=tail)
    except OSError:
        return
    for line in lines:
        if line.strip().startswith("{"):
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                yield obj


def _open_ro_sqlite_file(path: Path | None, *, timeout: float = _SQLITE_TIMEOUT) -> sqlite3.Connection | None:
    if path is None:
        return None
    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return None
        return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=max(0.01, timeout))
    except (OSError, sqlite3.Error):
        return None


def _scan_projects(projects_dir: Path, deadline: float, probe):
    try:
        dirs = [e for e in projects_dir.iterdir() if not e.is_symlink() and e.is_dir()][:_MAX_SCAN_PROJECTS]
    except OSError:
        return False, None
    for proj in dirs:
        if time.monotonic() >= deadline:
            break
        found, value = probe(proj)
        if found:
            return True, value
    return False, None


def _extract_claude_jsonl_title(path: Path) -> tuple[bool, str | None]:
    found: dict[str, str] = {}
    for obj in _iter_jsonl_dicts(path):
        kind = obj.get("type")
        key = {"custom-title": "customTitle", "ai-title": "aiTitle", "summary": "summary"}.get(kind)
        if key and isinstance(obj.get(key), str) and obj[key].strip():
            found[kind] = obj[key]
    for kind in ("custom-title", "ai-title", "summary"):
        if kind in found:
            return True, sanitize_display_text(found[kind], max_len=80)
    return False, None


def _extract_claude_index_title(index_path: Path, session_id: str) -> tuple[bool, str | None]:
    data = _read_json_dict(index_path, _MAX_INDEX_BYTES)
    entries = data.get("entries") if data else None
    if not isinstance(entries, list):
        return False, None
    for entry in entries:
        if isinstance(entry, dict) and entry.get("sessionId") == session_id:
            for key in ("customTitle", "summary"):
                val = entry.get(key)
                if isinstance(val, str) and val.strip():
                    return True, sanitize_display_text(val, max_len=80)
    return False, None


def lookup_claude_title(
    session_id: str, *, transcript_path: str | Path | None = None, claude_dir: str | Path | None = None,
) -> str | None:
    """Read-only Claude Code title lookup via transcript JSONL and sessions-index.json."""
    if not _is_safe_id(session_id):
        return None
    base = _resolve_with_fallbacks(claude_dir, "AGENT_MONITOR_CLAUDE_DIR", ".claude", ("CLAUDE_CONFIG_DIR",))
    projects_dir = _safe_child(base, "projects") if base is not None else None
    if projects_dir is None or not projects_dir.is_dir():
        return None
    deadline = time.monotonic() + _LOOKUP_BUDGET_SECONDS

    def probe_dir(folder: Path, explicit_jsonl: Path | None = None) -> tuple[bool, str | None]:
        jsonl = explicit_jsonl or _safe_child(folder, f"{session_id}.jsonl")
        if jsonl is not None and jsonl.is_file():
            found, title = _extract_claude_jsonl_title(jsonl)
            if found:
                return True, title
        idx = _safe_child(folder, "sessions-index.json")
        return _extract_claude_index_title(idx, session_id) if idx is not None and idx.is_file() else (False, None)

    safe_tx = _safe_under(projects_dir, transcript_path)
    if safe_tx is not None:
        found, title = probe_dir(safe_tx.parent, safe_tx)
        if found:
            return title
    return _scan_projects(projects_dir, deadline, probe_dir)[1]


def _extract_workbuddy_jsonl_title(path: Path) -> tuple[bool, str | None]:
    ai_title = None
    for obj in _iter_jsonl_dicts(path):
        if obj.get("type") == "ai-title":
            val = obj.get("aiTitle") or obj.get("title")
            if isinstance(val, str) and val.strip():
                ai_title = val
    return (True, sanitize_display_text(ai_title, max_len=80)) if ai_title is not None else (False, None)


def lookup_workbuddy_metadata(
    session_id: str, *, transcript_path: str | Path | None = None, workbuddy_dir: str | Path | None = None,
) -> WorkBuddyLocalMetadata:
    """Read-only metadata lookup from ~/.workbuddy/workbuddy.db and projects/<slug>/<id>.jsonl."""
    if not _is_safe_id(session_id):
        return WorkBuddyLocalMetadata()
    base = _resolve_with_fallbacks(
        workbuddy_dir, "AGENT_MONITOR_WORKBUDDY_DIR", ".workbuddy",
        ("WORKBUDDY_CONFIG_DIR",),
    )
    if base is None or not base.is_dir() or base.is_symlink():
        return WorkBuddyLocalMetadata()
    deadline = time.monotonic() + _LOOKUP_BUDGET_SECONDS
    cwd = status = transport = title = None
    explicit_title_seen = False

    con = _open_ro_sqlite_file(_safe_child(base, "workbuddy.db"), timeout=_SQLITE_TIMEOUT)
    if con is not None:
        try:
            cols = {row[1] for row in con.execute("PRAGMA table_info(sessions)").fetchall()}
            select_cols = [c for c in ("cwd", "custom_title", "title", "status", "transport") if c in cols]
            if "id" in cols and select_cols:
                where = "id = ? AND deleted_at IS NULL" if "deleted_at" in cols else "id = ?"
                row = con.execute(
                    f"SELECT {', '.join(select_cols)} FROM sessions WHERE {where} LIMIT 1", (session_id,),
                ).fetchone()
                if row:
                    m = dict(zip(select_cols, row))
                    cwd = m.get("cwd") if isinstance(m.get("cwd"), str) and m["cwd"].strip() else None
                    status = m.get("status") if isinstance(m.get("status"), str) else None
                    transport = m.get("transport") if isinstance(m.get("transport"), str) else None
                    for key in ("custom_title", "title"):
                        if isinstance(m.get(key), str) and m[key].strip():
                            explicit_title_seen, title = True, sanitize_display_text(m[key], max_len=80)
                            break
        except (OSError, sqlite3.Error):
            pass
        finally:
            con.close()

    if not explicit_title_seen and time.monotonic() < deadline:
        projects_dir = _safe_child(base, "projects")
        if projects_dir is not None and projects_dir.is_dir():
            safe_tx = _safe_under(projects_dir, transcript_path)
            if safe_tx is not None:
                found, j_title = _extract_workbuddy_jsonl_title(safe_tx)
                if found:
                    title, explicit_title_seen = j_title, True
            if not explicit_title_seen:
                found, j_title = _scan_projects(
                    projects_dir, deadline,
                    lambda proj: (
                        _extract_workbuddy_jsonl_title(cand)
                        if (cand := _safe_child(proj, f"{session_id}.jsonl")) is not None and cand.is_file()
                        else (False, None)
                    ),
                )
                if found:
                    title = j_title
    return WorkBuddyLocalMetadata(title=title, cwd=cwd, status=status, transport=transport)


def lookup_workbuddy_title(
    session_id: str, *, transcript_path: str | Path | None = None, workbuddy_dir: str | Path | None = None,
) -> str | None:
    return lookup_workbuddy_metadata(
        session_id, transcript_path=transcript_path, workbuddy_dir=workbuddy_dir,
    ).title


def _extract_kimi_wire_title(wire_path: Path) -> tuple[bool, str | None]:
    found_title = None
    for obj in _iter_jsonl_dicts(wire_path, head=16384, tail=131072):
        for key in ("session_title", "sessionTitle", "title"):
            if isinstance(obj.get(key), str) and obj[key].strip():
                found_title = obj[key]
                break
        if found_title is None and obj.get("type") == "TurnBegin":
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
            user_input = payload.get("user_input") or payload.get("prompt")
            if isinstance(user_input, str):
                found_title = extract_prompt_title(user_input) or found_title
    return (True, sanitize_display_text(found_title, max_len=80)) if found_title is not None else (False, None)


def _find_kimi_session_dir(base: Path, sessions_dir: Path, session_id: str) -> Path | None:
    idx = _safe_child(base, "session_index.jsonl")
    if idx is None or not idx.is_file():
        return None
    try:
        lines = _read_jsonl_slices(idx, head=65536, tail=_MAX_INDEX_BYTES)
    except OSError:
        return None
    for line in reversed(lines):
        if session_id not in line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("sessionId") == session_id:
            sdir = _safe_under(sessions_dir, obj.get("sessionDir"), expect_dir=True)
            if sdir is not None:
                return sdir
    return None


def lookup_kimi_title(
    session_id: str, *, transcript_path: str | Path | None = None, kimi_dir: str | Path | None = None,
) -> str | None:
    """Read-only Kimi Code title lookup from state.json and wire.jsonl."""
    if not _is_safe_id(session_id):
        return None
    base = _resolve_with_fallbacks(kimi_dir, "AGENT_MONITOR_KIMI_DIR", ".kimi-code", ("KIMI_CODE_HOME",))
    sessions_dir = _safe_child(base, "sessions") if base is not None else None
    if sessions_dir is None or not sessions_dir.is_dir():
        return None
    wire_path = _safe_under(sessions_dir, transcript_path)
    session_dir = (_safe_under(sessions_dir, wire_path.parents[2], expect_dir=True)
                   if wire_path is not None and len(wire_path.parents) >= 3 else None)
    if session_dir is None:
        session_dir = _find_kimi_session_dir(base, sessions_dir, session_id)
    if session_dir is not None:
        state_file = _safe_child(session_dir, "state.json")
        state_obj = _read_json_dict(state_file, _MAX_STATE_JSON_BYTES) if state_file and state_file.is_file() else None
        if state_obj:
            if isinstance(state_obj.get("title"), str) and state_obj["title"].strip():
                return sanitize_display_text(state_obj["title"], max_len=80)
            if isinstance(state_obj.get("lastPrompt"), str) and state_obj["lastPrompt"].strip():
                extracted = extract_prompt_title(state_obj["lastPrompt"])
                if extracted:
                    return extracted
        if wire_path is None:
            wire_path = _safe_child(session_dir, "agents", "main", "wire.jsonl")
    return _extract_kimi_wire_title(wire_path)[1] if wire_path is not None and wire_path.is_file() else None


def read_kimi_session_lock(session_id: str, *, kimi_dir: str | Path | None = None) -> dict | None:
    """Read-only parser for ~/.kimi-code/locks/sessions/<sessionId>.lock."""
    if not _is_safe_id(session_id):
        return None
    base = _resolve_with_fallbacks(kimi_dir, "AGENT_MONITOR_KIMI_DIR", ".kimi-code", ("KIMI_CODE_HOME",))
    lock_file = _safe_child(base, "locks", "sessions", f"{session_id}.lock") if base is not None else None
    return _read_json_dict(lock_file, _MAX_SIDECAR_BYTES) if lock_file is not None and lock_file.is_file() else None


def is_kimi_session_lock_alive(
    session_id: str, *, kimi_dir: str | Path | None = None, hostname: str | None = None,
) -> bool | None:
    """Fail-safe liveness probe using Kimi Code's session lock file. Returns None if inconclusive."""
    if not _is_safe_id(session_id) or os.environ.get("KIMI_CODE_SESSION_LOCK", "").strip().lower() in ("false", "0", "no"):
        return None
    base = _resolve_with_fallbacks(kimi_dir, "AGENT_MONITOR_KIMI_DIR", ".kimi-code", ("KIMI_CODE_HOME",))
    locks_dir = _safe_child(base, "locks", "sessions") if base is not None else None
    if locks_dir is None or not locks_dir.is_dir():
        return None
    candidate = locks_dir / f"{session_id}.lock"
    if candidate.is_symlink():
        return None
    if not candidate.exists():
        return False
    holder = read_kimi_session_lock(session_id, kimi_dir=base)
    if holder is None:
        return None
    local_host, lock_host = hostname or socket.gethostname(), holder.get("hostname")
    if isinstance(lock_host, str) and lock_host and local_host and lock_host != local_host:
        return True
    pid = holder.get("pid")
    if type(pid) is not int or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None


def lookup_zcode_title(session_id: str, *, zcode_dir: str | Path | None = None) -> str | None:
    """Read-only title lookup from ~/.zcode/cli/db/db.sqlite session table."""
    if not _is_safe_id(session_id):
        return None
    db_path: Path | None = None
    if zcode_dir is None and "AGENT_MONITOR_ZCODE_DIR" not in os.environ:
        env_db = os.environ.get("ZCODE_SESSION_DB_PATH", "").strip()
        if env_db:
            cand = Path(env_db).expanduser()
            if not cand.is_symlink() and cand.is_file():
                db_path = cand
    if db_path is None:
        base = _resolve_with_fallbacks(zcode_dir, "AGENT_MONITOR_ZCODE_DIR", ".zcode/cli", ("ZCODE_STORAGE_DIR",))
        db_path = (_safe_child(base, "db", "db.sqlite") or _safe_child(base, "db.sqlite")) if base is not None else None
    con = _open_ro_sqlite_file(db_path, timeout=_SQLITE_TIMEOUT)
    if con is None:
        return None
    try:
        cols = {row[1] for row in con.execute("PRAGMA table_info(session)").fetchall()}
        if "id" not in cols or "title" not in cols:
            return None
        select = "title, title_source" if "title_source" in cols else "title, NULL"
        where = "id = ? AND time_deleted IS NULL" if "time_deleted" in cols else "id = ?"
        row = con.execute(f"SELECT {select} FROM session WHERE {where} LIMIT 1", (session_id,)).fetchone()
        if not row:
            return None
        raw_title, title_source = row
        if title_source == "default" or not isinstance(raw_title, str) or not raw_title.strip():
            return None
        if title_source in ("custom", "generated"):
            return sanitize_display_text(raw_title, max_len=80)
        return extract_prompt_title(raw_title) or sanitize_display_text(raw_title, max_len=80)
    except (OSError, sqlite3.Error):
        return None
    finally:
        con.close()


def _read_qwen_sidecar(sidecar: Path) -> tuple[bool, str | None]:
    obj = _read_json_dict(sidecar, _MAX_SIDECAR_BYTES)
    display = obj.get("displayName") if obj else None
    return (True, sanitize_display_text(display, max_len=80)) if isinstance(display, str) and display.strip() else (False, None)


def lookup_qwen_code_title(
    session_id: str, *, transcript_path: str | Path | None = None, qwen_dir: str | Path | None = None,
) -> str | None:
    """Read-only title lookup from Qwen Code's <sessionId>.title.json sidecar."""
    if not _is_safe_id(session_id):
        return None
    base = _resolve_with_fallbacks(qwen_dir, "AGENT_MONITOR_QWEN_DIR", ".qwen", ("QWEN_RUNTIME_DIR", "QWEN_HOME"))
    projects_dir = _safe_child(base, "projects") if base is not None else None
    if projects_dir is None or not projects_dir.is_dir():
        return None
    safe_tx = _safe_under(projects_dir, transcript_path)
    if safe_tx is not None:
        name = safe_tx.name[:-6] + ".title.json" if safe_tx.name.endswith(".jsonl") else f"{session_id}.title.json"
        sidecar = _safe_child(safe_tx.parent, name)
        if sidecar is not None and sidecar.is_file():
            found, title = _read_qwen_sidecar(sidecar)
            if found:
                return title
    return _scan_projects(
        projects_dir, time.monotonic() + _LOOKUP_BUDGET_SECONDS,
        lambda proj: (_read_qwen_sidecar(sc) if (sc := _safe_child(proj, "chats", f"{session_id}.title.json"))
                      and sc.is_file() else (False, None)),
    )[1]


# Imported last so local_titles_codebuddy can reuse the helpers defined above without a cycle.
from collector.local_titles_codebuddy import lookup_codebuddy_metadata  # noqa: E402
