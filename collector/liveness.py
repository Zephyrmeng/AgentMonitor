"""Process-level liveness probe for local Codex rollout JSONL sessions."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import posixpath
import re
import shutil
import sqlite3
import stat
import subprocess
import time

from collector._win_codex_liveness import find_stale_windows_codex_sessions
from collector.redactor import alias
from collector.usage_probe import resolve_codex_dir, resolve_codex_sqlite_dir

LSOF_COMMAND = ("/usr/sbin/lsof", "-nP", "-c", "codex", "-c", "Codex", "-Fpcfan")
CODEX_SOURCES = frozenset({"codex_cli", "codex_desktop"})
_TERMINAL_STATES = frozenset({"turn_ended", "completed", "failed", "cancelled"})
_DEFERRED_STATES = frozenset({"deferred", "idle"})
_STATE_DB_RE = re.compile(r"^state_(\d+)\.sqlite$")
_PERSIST_SCAN_BUDGET = 0.08
_MAX_PERSIST_DEPTH = 6
_TIMESTAMP_KEYS = (
    "last_seen_at",
    "state_observed_at",
    "observed_at",
    "updated_at",
    "last_activity_at",
    "started_at",
    "timestamp",
)
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_ROLLOUT_PREFIX_RE = re.compile(r"^rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-(.+)$")
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$")
_MAX_META_LINE_BYTES = 4096


def _normalize_abs_path(raw: str) -> str | None:
    if not isinstance(raw, str) or not raw or "\x00" in raw or not raw.startswith("/"):
        return None
    norm = posixpath.normpath(raw)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm if norm.startswith("/") else None


def parse_lsof_writable_jsonl(output: str) -> set[str]:
    """Parse `lsof -nP -c codex -c Codex -Fpcfan` output for writable Codex `.jsonl` paths."""
    if not isinstance(output, str) or not output:
        return set()
    paths: set[str] = set()
    proc_is_codex = False
    fd_writable = False
    for line in output.splitlines():
        if not line:
            continue
        tag, value = line[0], line[1:]
        if tag == "p":
            proc_is_codex = False
            fd_writable = False
        elif tag == "c":
            proc_is_codex = value.lower().startswith("codex")
            fd_writable = False
        elif tag == "f":
            fd_writable = False
        elif tag == "a":
            fd_writable = value in ("w", "u")
        elif tag == "n":
            is_writable = fd_writable
            fd_writable = False
            if not (proc_is_codex and is_writable):
                continue
            norm = _normalize_abs_path(value)
            if norm is not None and norm.endswith(".jsonl"):
                paths.add(norm)
    return paths


def _run_lsof_default(cmd: list[str], timeout: float) -> tuple[int, str, str] | None:
    resolved_cmd = list(cmd)
    if resolved_cmd and resolved_cmd[0] == "/usr/sbin/lsof" and not Path(resolved_cmd[0]).exists():
        alt = shutil.which("lsof")
        if alt:
            resolved_cmd[0] = alt
    try:
        proc = subprocess.Popen(
            resolved_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
        )
    except OSError:
        return None
    try:
        out_bytes, err_bytes = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.communicate(timeout=1.0)
        except Exception:
            pass
        return None
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
        return None
    stdout = (out_bytes or b"").decode("utf-8", errors="replace")
    stderr = (err_bytes or b"").decode("utf-8", errors="replace")
    return proc.returncode, stdout, stderr


def _decode_stream(value: object) -> str | None:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    return None


def _unpack_runner_result(result: object) -> tuple[int, str, str] | None:
    if result is None:
        return None
    if hasattr(result, "returncode") and hasattr(result, "stdout") and hasattr(result, "stderr"):
        code = result.returncode
        raw_out = result.stdout
        raw_err = result.stderr
    elif isinstance(result, (tuple, list)) and len(result) == 3:
        code, raw_out, raw_err = result
    else:
        return None
    if type(code) is not int:
        return None
    stdout = _decode_stream(raw_out)
    stderr = _decode_stream(raw_err)
    if stdout is None or stderr is None:
        return None
    return code, stdout, stderr


def probe_live_codex_jsonl(*, timeout: float = 2.0, runner=None) -> set[str] | None:
    """Return writable Codex `.jsonl` paths or None when liveness cannot be verified safely."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        return None
    cmd = list(LSOF_COMMAND)
    if runner is None:
        if os.name == "nt":
            return None  # No native lsof proof of writable rollout files.
        outcome = _run_lsof_default(cmd, float(timeout))
    else:
        try:
            raw_result = runner(cmd, timeout=float(timeout))
        except (subprocess.TimeoutExpired, TimeoutError, OSError):
            return None
        outcome = _unpack_runner_result(raw_result)
    if outcome is None:
        return None
    returncode, stdout, stderr = outcome
    if stderr:
        return None
    if returncode == 0:
        return parse_lsof_writable_jsonl(stdout)
    if returncode == 1 and not stdout and not stderr:
        return set()
    return None


def _parse_timestamp(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        return ts if math.isfinite(ts) else None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    if isinstance(value, str):
        text = value.strip()
        if not text or not _ISO_UTC_RE.fullmatch(text):
            return None
        try:
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            iso = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), iso)
            return datetime.fromisoformat(iso).timestamp()
        except ValueError:
            return None
    return None


def _read_session_meta_id(path_str: str, base_dir: Path) -> str | None:
    try:
        if not base_dir.is_dir() or base_dir.is_symlink():
            return None
        base_resolved = base_dir.resolve(strict=True)
        candidate = Path(path_str)
        if not candidate.is_absolute() or candidate.is_symlink():
            return None
        resolved = candidate.resolve(strict=True)
        if not resolved.is_relative_to(base_resolved):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(resolved, flags)
    except (OSError, ValueError):
        return None
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        fh = os.fdopen(fd, "rb")
        with fh:
            first_line = fh.readline(_MAX_META_LINE_BYTES)
    except OSError:
        return None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    try:
        record = json.loads(first_line.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("type") != "session_meta":
        return None
    payload = record.get("payload")
    sid = payload.get("id") if isinstance(payload, dict) else None
    return sid if isinstance(sid, str) and sid.strip() else None


def _build_live_index(live_paths: set[str], codex_dir=None) -> tuple[list[str], set[str], set[str]]:
    norm_paths: list[str] = []
    live_raw_ids: set[str] = set()
    live_aliases: set[str] = set()
    base_dir = Path(str(codex_dir).strip()).expanduser() if codex_dir is not None and str(codex_dir).strip() else None

    for raw in live_paths:
        if not isinstance(raw, str) or not raw:
            continue
        norm = _normalize_abs_path(raw) or raw
        norm_paths.append(norm)
        name = posixpath.basename(norm)
        stem = name[:-6] if name.endswith(".jsonl") else name
        candidates: set[str] = set()
        if stem:
            candidates.add(stem)
        match = _ROLLOUT_PREFIX_RE.fullmatch(stem)
        if match:
            candidates.add(match.group(1))
        for uid in _UUID_RE.findall(name):
            candidates.add(uid)
            candidates.add(uid.lower())
        if base_dir is not None:
            meta_id = _read_session_meta_id(norm, base_dir)
            if meta_id:
                candidates.add(meta_id)
                live_raw_ids.add(meta_id)
        for cand in candidates:
            live_aliases.add(alias("session", cand))
    return norm_paths, live_raw_ids, live_aliases


def _is_session_live(
    candidates: list[str],
    norm_paths: list[str],
    live_raw_ids: set[str],
    live_aliases: set[str],
) -> bool:
    for cand in candidates:
        if cand in live_raw_ids or cand in live_aliases:
            return True
        pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(cand)}(?![A-Za-z0-9])")
        for path in norm_paths:
            if pattern.search(path):
                return True
    return False


def _state_db_has_rollout(candidates: list[str], sqlite_dir: Path | None) -> bool:
    if sqlite_dir is None:
        return False
    try:
        if not sqlite_dir.is_dir() or sqlite_dir.is_symlink():
            return False
        base_resolved = sqlite_dir.resolve(strict=True)
        dbs: list[tuple[int, Path]] = []
        for entry in sqlite_dir.iterdir():
            if entry.is_symlink() or not entry.is_file():
                continue
            match = _STATE_DB_RE.fullmatch(entry.name)
            if match:
                dbs.append((int(match.group(1)), entry))
        dbs.sort(key=lambda item: item[0], reverse=True)
    except OSError:
        return False

    for _, db_path in dbs[:2]:
        con = None
        try:
            resolved = db_path.resolve(strict=True)
            if not resolved.is_relative_to(base_resolved):
                continue
            con = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True, timeout=0.05)
            for cand in candidates:
                row = con.execute(
                    "SELECT rollout_path FROM threads WHERE id = ? LIMIT 1",
                    (cand,),
                ).fetchone()
                if row and isinstance(row[0], str) and row[0].strip():
                    target = Path(row[0].strip())
                    if target.is_absolute() and not target.is_symlink() and target.is_file():
                        return True
        except (OSError, sqlite3.Error, ValueError):
            continue
        finally:
            if con is not None:
                con.close()
    return False


def _sessions_dir_has_rollout(candidates: list[str], codex_dir: Path | None) -> bool:
    if codex_dir is None:
        return False
    try:
        if not codex_dir.is_dir() or codex_dir.is_symlink():
            return False
        base_resolved = codex_dir.resolve(strict=True)
    except OSError:
        return False

    cand_set = set(candidates)
    patterns = [re.compile(rf"(?<![A-Za-z0-9]){re.escape(c)}(?![A-Za-z0-9])") for c in candidates]
    stack: list[tuple[Path, int]] = []
    for sub in ("sessions", "archived_sessions"):
        sub_path = codex_dir / sub
        try:
            if sub_path.is_symlink() or not sub_path.is_dir():
                continue
            resolved = sub_path.resolve(strict=True)
            if resolved.is_relative_to(base_resolved):
                stack.append((resolved, 0))
        except OSError:
            continue

    deadline = time.monotonic() + _PERSIST_SCAN_BUDGET
    while stack and time.monotonic() < deadline:
        cur_dir, depth = stack.pop()
        if depth > _MAX_PERSIST_DEPTH:
            continue
        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    if time.monotonic() >= deadline:
                        return False
                    try:
                        if entry.is_symlink():
                            continue
                        st = os.stat(entry.path, follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        if depth < _MAX_PERSIST_DEPTH:
                            stack.append((Path(entry.path), depth + 1))
                    elif stat.S_ISREG(st.st_mode) and entry.name.endswith(".jsonl"):
                        name = entry.name
                        if any(p.search(name) for p in patterns):
                            return True
                        stem = name[:-6]
                        name_cands = {stem}
                        match = _ROLLOUT_PREFIX_RE.fullmatch(stem)
                        if match:
                            name_cands.add(match.group(1))
                        for uid in _UUID_RE.findall(name):
                            name_cands.add(uid)
                            name_cands.add(uid.lower())
                        if any(alias("session", nc) in cand_set for nc in name_cands):
                            return True
        except OSError:
            continue
    return False


def _has_persisted_rollout(candidates: list[str], codex_dir: Path | None, sqlite_dir: Path | None) -> bool:
    return _state_db_has_rollout(candidates, sqlite_dir) or _sessions_dir_has_rollout(candidates, codex_dir)


def find_stale_codex_sessions(
    open_sessions: dict[str, dict],
    live_paths: set[str] | None,
    *,
    codex_dir=None,
    now: float | None = None,
    grace_seconds: float = 45.0,
) -> list[str]:
    """Identify open Codex runs past grace_seconds whose session_id has no live writable `.jsonl`."""
    if live_paths is None or not isinstance(open_sessions, dict) or not open_sessions:
        return []
    if (isinstance(grace_seconds, bool) or not isinstance(grace_seconds, (int, float))
            or not math.isfinite(grace_seconds)):
        return []
    now_ts = _parse_timestamp(now) if now is not None else time.time()
    if now_ts is None:
        return []

    effective_codex_dir = resolve_codex_dir(codex_dir)
    sqlite_dir = resolve_codex_sqlite_dir(codex_dir=effective_codex_dir)
    norm_paths, live_raw_ids, live_aliases = _build_live_index(live_paths, codex_dir=effective_codex_dir)
    stale: list[str] = []

    for run_id, info in open_sessions.items():
        if not isinstance(run_id, str) or not run_id or not isinstance(info, dict):
            continue
        identity = info.get("identity") if isinstance(info.get("identity"), dict) else {}
        source = info.get("source") or identity.get("source")
        if source not in CODEX_SOURCES:
            continue
        if info.get("closed") is True or info.get("work_state") in _TERMINAL_STATES:
            continue

        last_ts = None
        for key in _TIMESTAMP_KEYS:
            if key in info:
                last_ts = _parse_timestamp(info.get(key))
                if last_ts is not None:
                    break
        if last_ts is None or (now_ts - last_ts) < grace_seconds:
            continue

        candidates = []
        for raw_cand in (info.get("raw_session_id"), info.get("session_id"), identity.get("session_id")):
            if isinstance(raw_cand, str) and raw_cand.strip() and raw_cand.strip() not in candidates:
                candidates.append(raw_cand.strip())
        if not candidates:
            continue

        if not _is_session_live(candidates, norm_paths, live_raw_ids, live_aliases):
            is_deferred = (
                info.get("deferred_creation") is True
                or info.get("work_state") in _DEFERRED_STATES
            )
            if is_deferred and not _has_persisted_rollout(candidates, effective_codex_dir, sqlite_dir):
                continue
            stale.append(run_id)
    return stale
