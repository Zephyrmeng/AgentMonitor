"""Shared O_NOFOLLOW file/SQLite helpers and Antigravity bucket rules for offline usage probes."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import time

from collector.claude_statusline_bridge import format_utc, normalize_pct, parse_timestamp
from collector.redactor import sanitize_display_text

MAX_COUNT = 9223372036854775807
MAX_JSONL_READ_BYTES = 4 * 1024 * 1024
SQLITE_TIMEOUT = 0.05
_BUCKET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}\Z")
_VALID_BUCKET_WINDOWS = frozenset({"5h", "7d", "daily", "monthly", "rolling", "credits"})
_PLAN_LABELS = {
    "free": "Free", "lite": "Lite", "plus": "Plus", "pro": "Pro", "prolite": "Pro Lite",
    "pro_lite": "Pro Lite", "pro+": "Pro+", "team": "Team", "business": "Business",
    "enterprise": "Enterprise", "edu": "Edu", "ultra": "Ultra", "max": "Max",
    "advanced": "Advanced", "personal": "Personal", "professional": "Pro", "standard": "Standard",
}


def nonneg_int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return min(value, MAX_COUNT)


def nonneg_number(value) -> int | float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    try:
        val = float(value)
    except (ValueError, OverflowError, TypeError):
        return None
    if not math.isfinite(val) or val < 0.0:
        return None
    rounded = round(val, 4)
    return int(rounded) if rounded.is_integer() else rounded


def format_plan_label(raw_plan) -> str | None:
    if not isinstance(raw_plan, str) or not raw_plan.strip():
        return None
    clean = raw_plan.strip()
    mapped = _PLAN_LABELS.get(clean.lower())
    return mapped if mapped is not None else sanitize_display_text(clean, max_len=64)


def resolve_single_dir(
    explicit: str | Path | None, env_key: str | None, default_rel: str, fallback_envs: tuple[str, ...] = (),
) -> Path | None:
    if explicit is not None:
        raw = str(explicit).strip()
        return Path(raw).expanduser() if raw else None
    if isinstance(env_key, str) and env_key in os.environ:
        raw = os.environ[env_key].strip()
        return Path(raw).expanduser() if raw else None
    for key in fallback_envs:
        raw = os.environ.get(key, "").strip()
        if raw:
            return Path(raw).expanduser()
    return Path.home() / default_rel


def no_symlink_between(base_resolved: Path, target: Path) -> bool:
    try:
        rel = target.relative_to(base_resolved)
    except ValueError:
        return False
    cur = base_resolved
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    return True


def read_jsonl_tail_raw(path: Path, base_resolved: Path, tail_bytes: int) -> tuple[list[str], bool] | None:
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
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
            return None
        fh = os.fdopen(fd, "rb")
        with fh:
            truncated = st.st_size > tail_bytes
            partial_line = False
            if truncated:
                fh.seek(st.st_size - tail_bytes - 1)
                partial_line = fh.read(1) != b"\n"
            raw = fh.read(tail_bytes)
    except OSError:
        return None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if partial_line:
        nl = raw.find(b"\n")
        raw = raw[nl + 1:] if nl != -1 else b""
    if not raw:
        return [], truncated
    return raw.decode("utf-8", errors="ignore").splitlines(), truncated


def walk_jsonl_files(
    root_dir: Path,
    *,
    base_resolved: Path,
    deadline: float,
    min_mtime: float | None,
    max_depth: int = 8,
    filename_filter=None,
    clock_monotonic=time.monotonic,
) -> list[tuple[float, tuple[int, int], Path]]:
    found: list[tuple[float, tuple[int, int], Path]] = []
    seen_dirs: set[tuple[int, int]] = set()
    stack: list[tuple[Path, int]] = [(root_dir, 0)]
    while stack and clock_monotonic() < deadline:
        cur_dir, depth = stack.pop()
        if depth > max_depth:
            continue
        try:
            dir_st = os.stat(cur_dir, follow_symlinks=False)
            if stat.S_ISLNK(dir_st.st_mode) or not stat.S_ISDIR(dir_st.st_mode):
                continue
        except OSError:
            continue
        dir_key = (dir_st.st_dev, dir_st.st_ino)
        if dir_key in seen_dirs:
            continue
        seen_dirs.add(dir_key)
        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    if clock_monotonic() >= deadline:
                        break
                    try:
                        if entry.is_symlink():
                            continue
                        st = os.stat(entry.path, follow_symlinks=False)
                    except OSError:
                        continue
                    if getattr(st, "st_file_attributes", 0) & 0x400:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        if depth < max_depth:
                            stack.append((Path(entry.path), depth + 1))
                    elif stat.S_ISREG(st.st_mode) and entry.name.endswith(".jsonl"):
                        if filename_filter is not None and not filename_filter(entry.name):
                            continue
                        if min_mtime is not None and st.st_mtime < min_mtime:
                            continue
                        cand = Path(entry.path)
                        if cand.is_relative_to(base_resolved):
                            found.append((st.st_mtime, (st.st_dev, st.st_ino), cand))
        except OSError:
            continue
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def open_readonly_sqlite(db_path: Path, base_resolved: Path | None = None) -> sqlite3.Connection | None:
    try:
        if db_path.is_symlink():
            return None
        st = os.lstat(db_path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return None
        resolved = db_path.resolve(strict=True)
        if base_resolved is not None and (
            not resolved.is_relative_to(base_resolved) or not no_symlink_between(base_resolved, resolved)
        ):
            return None
    except OSError:
        return None
    uri_base = resolved.as_uri()
    for query in ("mode=ro", "mode=ro&immutable=1"):
        try:
            con = sqlite3.connect(f"{uri_base}?{query}", uri=True, timeout=SQLITE_TIMEOUT)
            con.execute("PRAGMA query_only = ON")
            return con
        except sqlite3.Error:
            continue
    return None


def mark_expired_windows(entry: dict, now: datetime) -> dict:
    """Mark elapsed reset predictions while retaining every observed quota value."""
    if entry.get("quota_state") in ("stale", "auth_expired", "probe_error"):
        return entry
    resets = [entry.get(k) for k in ("window_5h_reset_at", "window_7d_reset_at", "cycle_reset_at")]
    resets.extend(b.get("reset_at") for b in entry.get("buckets") or ())
    if any((dt := parse_timestamp(value)) is not None and dt <= now for value in resets):
        entry["quota_state"] = "window_reset"
    return entry


def base_source_summary(
    source: str,
    *,
    quota_kind: str = "local_usage_only",
    quota_state: str = "fresh",
    source_updated_at: str | None = None,
    w5_pct: int | float | None = None,
    w5_reset: str | None = None,
    w7_pct: int | float | None = None,
    w7_reset: str | None = None,
    today_total: int | None = None,
    today_input: int | None = None,
    today_output: int | None = None,
    today_cached: int | None = None,
    **extra,
) -> dict:
    summary: dict = {
        "source": source,
        "window_5h_used_pct": w5_pct,
        "window_5h_reset_at": w5_reset,
        "window_7d_used_pct": w7_pct,
        "window_7d_reset_at": w7_reset,
        "today_total_tokens": today_total,
        "today_input_tokens": today_input,
        "today_output_tokens": today_output,
        "today_cached_input_tokens": today_cached,
        "quota_kind": quota_kind,
        "quota_state": quota_state,
        "source_updated_at": source_updated_at,
    }
    for key, val in extra.items():
        if val is not None:
            summary[key] = val
    return summary


def _is_gemini_bucket(bucket_id: str, bucket_label: str) -> bool:
    combined = f"{bucket_id} {bucket_label}".lower()
    return "gemini" in combined and "claude" not in combined and "gpt" not in combined


def _sanitize_bucket_id(raw_id: object, fallback: str) -> str:
    if isinstance(raw_id, str):
        cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "_", raw_id.strip()).strip("_.:-")
        if cleaned and cleaned[0].isalnum() and _BUCKET_ID_RE.fullmatch(cleaned[:96]):
            return cleaned[:96]
    return fallback


_WINDOW_SORT_ORDER = {"7d": 0, "5h": 1, "daily": 2, "monthly": 3, "rolling": 4, "credits": 5}
_POOL_SUFFIX_RE = re.compile(r"_(?:5h|7d|daily|monthly|rolling|credits)\Z", re.I)


def _bucket_pool_key(bucket_id: str, bucket_label: str, is_gemini: bool) -> str:
    if is_gemini:
        return "gemini"
    head = bucket_label.split("·", 1)[0].strip().lower()
    if head:
        return re.sub(r"[^a-z0-9]+", "_", head).strip("_") or bucket_id.lower()
    return _POOL_SUFFIX_RE.sub("", bucket_id.lower())


def normalize_antigravity_buckets(buckets: object, *, now=None) -> list[dict]:
    """Normalize and sort Antigravity quota buckets, keeping Gemini primary and multi-window IDs distinct."""
    if not isinstance(buckets, (list, tuple)):
        return []
    parsed_items: list[tuple[int, bool, bool, bool, str, dict]] = []
    pool_first_idx: dict[str, int] = {}
    for idx, raw in enumerate(buckets):
        if not isinstance(raw, dict):
            continue
        raw_id = raw.get("bucket_id") or raw.get("id") or f"bucket_{idx + 1}"
        raw_label = raw.get("bucket_label") or raw.get("label") or str(raw_id)
        explicit_win = bool(
            (isinstance(raw_id, str) and _POOL_SUFFIX_RE.search(raw_id.strip()))
            or (isinstance(raw_label, str) and "·" in raw_label)
        )
        bid = _sanitize_bucket_id(raw_id, f"bucket_{idx + 1}")
        blabel = sanitize_display_text(str(raw_label), max_len=64) or f"Pool {idx + 1}"
        wkind = raw.get("window_kind") if isinstance(raw.get("window_kind"), str) and raw["window_kind"] in _VALID_BUCKET_WINDOWS else "rolling"
        pct = normalize_pct(
            raw.get("used_pct") if "used_pct" in raw else raw.get("used_percent", raw.get("used_percentage"))
        )
        reset_dt = parse_timestamp(raw.get("reset_at") if "reset_at" in raw else raw.get("resets_at"))
        is_gem = _is_gemini_bucket(bid, blabel)
        pool_key = _bucket_pool_key(bid, blabel, is_gem)
        pool_first_idx.setdefault(pool_key, idx)
        entry = {
            "bucket_id": bid, "bucket_label": blabel, "window_kind": wkind,
            "is_primary_bucket": False, "used_pct": pct, "reset_at": format_utc(reset_dt),
        }
        parsed_items.append((idx, is_gem, raw.get("is_primary_bucket") is True, explicit_win, pool_key, entry))

    if not parsed_items:
        return []
    gemini_indices = [i for i, (_, is_gem, _, _, _, _) in enumerate(parsed_items) if is_gem]
    if len(gemini_indices) == 1:
        pos = gemini_indices[0]
        gem_entry = parsed_items[pos][5]
        if parsed_items[pos][3]:
            gem_entry["is_primary_bucket"] = True
        else:
            gem_entry.update(bucket_id="gemini", bucket_label="Gemini", is_primary_bucket=True)
    elif len(gemini_indices) > 1:
        marked_gem = next((i for i in gemini_indices if parsed_items[i][2]), None)
        if marked_gem is None:
            marked_gem = min(gemini_indices, key=lambda i: (_WINDOW_SORT_ORDER.get(parsed_items[i][5]["window_kind"], 9), parsed_items[i][0]))
        parsed_items[marked_gem][5]["is_primary_bucket"] = True
    else:
        primary_pos = next((i for i, (_, _, marked, _, _, _) in enumerate(parsed_items) if marked), None)
        if primary_pos is not None:
            parsed_items[primary_pos][5]["is_primary_bucket"] = True

    ordered = sorted(
        parsed_items,
        key=lambda item: (
            0 if item[1] else 1,
            pool_first_idx[item[4]],
            _WINDOW_SORT_ORDER.get(item[5]["window_kind"], 9),
            item[0],
        ),
    )
    seen_ids: set[str] = set()
    result: list[dict] = []
    for _, _, _, _, _, entry in ordered[:6]:
        bid = entry["bucket_id"]
        if bid in seen_ids:
            suffix = 2
            while True:
                sfx = f"_{suffix}"
                cand = f"{bid[:96 - len(sfx)]}{sfx}"
                if cand not in seen_ids:
                    entry["bucket_id"] = cand
                    break
                suffix += 1
        seen_ids.add(entry["bucket_id"])
        result.append(entry)
    return result


def select_antigravity_primary_bucket(buckets: object, *, now=None) -> dict | None:
    """Return the Gemini primary bucket (or fallback first bucket) for Antigravity overview display."""
    normalized = normalize_antigravity_buckets(buckets, now=now)
    if not normalized:
        return None
    return next((b for b in normalized if b.get("is_primary_bucket") is True), normalized[0])


def _nvm_version_sort_key(dir_name: str) -> tuple[int, ...]:
    nums = [int(part) for part in re.findall(r"\d+", dir_name)[:4]]
    return tuple(nums) if nums else (0,)


def _candidate_cli_bin_dirs(
    extra_dirs: Sequence[Path | str] | None = None,
    *,
    home: Path | None = None,
    include_system_dirs: bool = True,
) -> list[Path]:
    eff_home = Path(home).expanduser() if home is not None else Path.home()
    candidates: list[Path] = []
    if extra_dirs:
        for item in extra_dirs:
            if item is not None and str(item).strip():
                candidates.append(Path(str(item).strip()).expanduser())
    candidates.append(eff_home / ".local" / "bin")
    if include_system_dirs and os.name != "nt":
        candidates.extend((Path("/opt/homebrew/bin"), Path("/usr/local/bin")))
    candidates.extend((
        eff_home / ".bun" / "bin",
        eff_home / ".volta" / "bin",
        eff_home / ".cargo" / "bin",
        eff_home / ".npm-global" / "bin",
    ))
    nvm_nodes = eff_home / ".nvm" / "versions" / "node"
    try:
        if nvm_nodes.is_dir() and not nvm_nodes.is_symlink():
            ver_dirs = [
                Path(e.path) for e in os.scandir(nvm_nodes)
                if not e.is_symlink() and e.is_dir(follow_symlinks=False)
            ]
            ver_dirs.sort(key=lambda p: _nvm_version_sort_key(p.name), reverse=True)
            for vdir in ver_dirs[:8]:
                candidates.append(vdir / "bin")
    except OSError:
        pass
    if os.name == "nt" or "APPDATA" in os.environ or "LOCALAPPDATA" in os.environ:
        appdata = os.environ.get("APPDATA", "").strip()
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if appdata and include_system_dirs:
            candidates.append(Path(appdata) / "npm")
        if local_app and include_system_dirs:
            candidates.extend((
                Path(local_app) / "Programs" / "Antigravity" / "bin",
                Path(local_app) / "Programs" / "codex" / "bin",
            ))
    deduped: list[Path] = []
    seen: set[str] = set()
    for d in candidates:
        key = str(d)
        if key not in seen:
            seen.add(key)
            deduped.append(d)
    return deduped


def build_augmented_cli_path(
    base_path: str | None = None,
    *,
    home: Path | None = None,
    extra_dirs: Sequence[Path | str] | None = None,
) -> str:
    """Build a deduplicated PATH string enriched with standard user/Homebrew/nvm CLI directories."""
    raw_base = os.environ.get("PATH", "") if base_path is None else base_path
    parts: list[str] = [p for p in raw_base.split(os.pathsep) if p]
    seen = set(parts)
    for cand in _candidate_cli_bin_dirs(extra_dirs, home=home, include_system_dirs=(home is None)):
        s = str(cand)
        if s not in seen:
            try:
                if cand.is_dir():
                    seen.add(s)
                    parts.append(s)
            except OSError:
                continue
    return os.pathsep.join(parts)


def find_cli_binary(
    name: str,
    extra_dirs: Sequence[Path | str] | None = None,
    *,
    path_env: str | None = None,
    home: Path | None = None,
) -> str | None:
    """Locate an executable CLI binary across PATH and common macOS/Linux/Windows user bin directories."""
    if not isinstance(name, str) or not name.strip():
        return None
    clean = name.strip()
    if "/" in clean or "\\" in clean or "\x00" in clean:
        return None
    eff_path = os.environ.get("PATH") if path_env is None else path_env
    if eff_path:
        direct = shutil.which(clean, path=eff_path)
        if isinstance(direct, str) and direct.strip():
            return direct.strip()
    exts = (".exe", ".cmd", ".bat", "") if os.name == "nt" else ("",)
    for bin_dir in _candidate_cli_bin_dirs(extra_dirs, home=home, include_system_dirs=(home is None)):
        for ext in exts:
            cand = bin_dir / f"{clean}{ext}"
            try:
                if cand.is_file() and (os.name == "nt" or os.access(cand, os.X_OK)):
                    return str(cand)
            except OSError:
                continue
    return None
