"""Read-only O_NOFOLLOW metadata reader for DeepSeek Harness session_projcache."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import stat
import urllib.parse

from collector.redactor import sanitize_display_text
from collector.usage_probe_common import MAX_COUNT, no_symlink_between, nonneg_int

_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_MAX_PROJCACHE_BYTES = 262144
_MAX_WORKSPACE_SCAN = 64


@dataclass(frozen=True)
class DshProjectedSession:
    session_id: str
    title: str | None = None
    cwd: str | None = None
    created_at_ms: int | float | None = None
    last_prompt_at_ms: int | float | None = None
    projcache_mtime: float | None = None
    is_seeded: bool = False
    token_totals: tuple[int, int, int, int] | None = None


def is_safe_dsh_session_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(_SAFE_SESSION_ID_RE.fullmatch(value))
        and ".." not in value
    )


def resolve_dsh_dir(
    explicit: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Resolve DSH home directory: explicit > AGENT_MONITOR_DSH_DIR > DSH_HOME > ~/.dsh."""
    if explicit is not None:
        raw = str(explicit).strip()
        return Path(raw).expanduser() if raw else None
    eff_env = os.environ if env is None else env
    if "AGENT_MONITOR_DSH_DIR" in eff_env:
        raw = str(eff_env["AGENT_MONITOR_DSH_DIR"]).strip()
        return Path(raw).expanduser() if raw else None
    dsh_home = str(eff_env.get("DSH_HOME", "")).strip()
    if dsh_home:
        return Path(dsh_home).expanduser()
    return Path.home() / ".dsh"


def read_dsh_projcache_file(
    path: Path,
    *,
    base_resolved: Path,
    max_bytes: int = _MAX_PROJCACHE_BYTES,
) -> tuple[dict, float] | None:
    """Read a plain UTF-8 JSON projection file safely using O_NOFOLLOW."""
    try:
        if path.is_symlink():
            return None
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(base_resolved) or not no_symlink_between(base_resolved, resolved):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(resolved, flags)
    except (OSError, ValueError):
        return None
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not (0 < st.st_size <= max_bytes):
            return None
        mtime = float(st.st_mtime)
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(max_bytes + 1)
    except OSError:
        return None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > max_bytes:
        return None
    try:
        doc = json.loads(raw.decode("utf-8-sig", errors="ignore"))
    except ValueError:
        return None
    return (doc, mtime) if isinstance(doc, dict) else None


def _finite_epoch(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _epoch_or_iso_ms(value: object) -> int | float | None:
    num = _finite_epoch(value)
    if num is not None:
        return num
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    iso = (s[:-1] + "+00:00") if s.endswith(("Z", "z")) else s
    iso = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), iso)
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ms = dt.timestamp() * 1000.0
    return ms if math.isfinite(ms) else None


def _extract_row_val(rows: dict, key: str) -> object:
    cell = rows.get(key)
    return cell.get("val") if isinstance(cell, dict) and "val" in cell else cell


def parse_dsh_projcache_doc(
    session_id: str,
    doc: dict,
    *,
    mtime: float | None = None,
) -> DshProjectedSession:
    """Extract sanitized display title, cwd, timestamps, and token totals from a projcache JSON doc."""
    identity = doc.get("identity") if isinstance(doc.get("identity"), dict) else {}
    rows = doc.get("rows") if isinstance(doc.get("rows"), dict) else {}
    list_meta = _extract_row_val(rows, "sessionListMetadata")
    meta_dict = list_meta if isinstance(list_meta, dict) else {}

    cwd = None
    for cand_cwd in (identity.get("cwd"), meta_dict.get("cwd"), doc.get("cwd")):
        if isinstance(cand_cwd, str) and cand_cwd.strip():
            cwd = cand_cwd.strip()
            break
    created_at_ms = _epoch_or_iso_ms(identity.get("createdAt"))
    if created_at_ms is None:
        created_at_ms = _epoch_or_iso_ms(doc.get("createdAt"))
    is_seeded = identity.get("isSeeded") is True or doc.get("isSeeded") is True

    raw_title = _extract_row_val(rows, "title")
    if not isinstance(raw_title, str) or not raw_title.strip():
        raw_title = doc.get("title")
    title = sanitize_display_text(raw_title, max_len=80)

    last_prompt_at_ms = None
    for src_map in (meta_dict, identity, doc):
        for ts_key in ("lastPromptAt", "updatedAt", "lastActiveAt"):
            last_prompt_at_ms = _epoch_or_iso_ms(src_map.get(ts_key))
            if last_prompt_at_ms is not None:
                break
        if last_prompt_at_ms is not None:
            break

    token_val = _extract_row_val(rows, "tokenUsage")
    totals_obj = token_val.get("totals") if isinstance(token_val, dict) else None
    token_totals: tuple[int, int, int, int] | None = None
    if isinstance(totals_obj, dict):
        uncached = nonneg_int(totals_obj.get("uncachedInputTokens"))
        cache_read = nonneg_int(totals_obj.get("cacheReadTokens"))
        cache_write = nonneg_int(totals_obj.get("cacheWriteTokens"))
        out = nonneg_int(totals_obj.get("outputTokens"))
        if any(v is not None for v in (uncached, cache_read, cache_write, out)):
            in_tok = min((uncached or 0) + (cache_write or 0) + (cache_read or 0), MAX_COUNT)
            cached_tok = min(cache_read or 0, MAX_COUNT)
            out_tok = min(out or 0, MAX_COUNT)
            tot_tok = min(in_tok + out_tok, MAX_COUNT)
            token_totals = (in_tok, cached_tok, out_tok, tot_tok)

    return DshProjectedSession(
        session_id=session_id,
        title=title,
        cwd=cwd,
        created_at_ms=created_at_ms,
        last_prompt_at_ms=last_prompt_at_ms,
        projcache_mtime=mtime,
        is_seeded=is_seeded,
        token_totals=token_totals,
    )


def read_dsh_projcache_session(
    session_id: str,
    *,
    dsh_dir: str | Path | None = None,
) -> DshProjectedSession | None:
    """Read projected metadata for one DeepSeek Harness session without touching raw .zstd logs."""
    if not isinstance(session_id, str):
        return None
    sid = session_id.strip()
    if not is_safe_dsh_session_id(sid):
        return None
    base = resolve_dsh_dir(dsh_dir)
    if base is None:
        return None
    try:
        if not base.is_dir() or base.is_symlink():
            return None
        base_res = base.resolve(strict=True)
    except OSError:
        return None
    target = base_res / "storages" / "session_projcache" / "sessions" / f"{sid}.json"
    loaded = read_dsh_projcache_file(target, base_resolved=base_res)
    if loaded is None:
        return None
    doc, mtime = loaded
    return parse_dsh_projcache_doc(sid, doc, mtime=mtime)


def lookup_dsh_title(session_id: str, *, dsh_dir: str | Path | None = None) -> str | None:
    """Return sanitized display title for a DeepSeek Harness session from session_projcache."""
    projected = read_dsh_projcache_session(session_id, dsh_dir=dsh_dir)
    return projected.title if projected is not None else None


def read_dsh_session_latest_mtime(
    session_id: str,
    *,
    dsh_dir: str | Path | None = None,
) -> float | None:
    """Return latest mtime across session_projcache and matching raw session log files (stat-only)."""
    projected = read_dsh_projcache_session(session_id, dsh_dir=dsh_dir)
    if projected is None or projected.projcache_mtime is None:
        return None
    latest = projected.projcache_mtime
    base = resolve_dsh_dir(dsh_dir)
    if base is None:
        return latest
    try:
        base_res = base.resolve(strict=True)
        sessions_root = base_res / "sessions"
        if not sessions_root.is_dir() or sessions_root.is_symlink() or not no_symlink_between(base_res, sessions_root):
            return latest
        sid = projected.session_id
        encoded_sid = urllib.parse.quote(sid, safe="")
        scanned = 0
        with os.scandir(sessions_root) as ws_it:
            for ws_entry in ws_it:
                if scanned >= _MAX_WORKSPACE_SCAN:
                    break
                if ws_entry.is_symlink() or not ws_entry.is_dir(follow_symlinks=False):
                    continue
                scanned += 1
                ws_path = Path(ws_entry.path)
                for folder_name in {sid, encoded_sid}:
                    sid_dir = ws_path / folder_name
                    if sid_dir.is_symlink() or not sid_dir.is_dir():
                        continue
                    for fname in ("session.v4.jsonl.zstd", "session.v4.jsonl"):
                        cand = sid_dir / fname
                        try:
                            st = os.lstat(cand)
                            if stat.S_ISREG(st.st_mode):
                                latest = max(latest, float(st.st_mtime))
                        except OSError:
                            continue
    except OSError:
        return latest
    return latest
