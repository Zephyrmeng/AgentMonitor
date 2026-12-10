"""Private 0600 numeric-only cache for stale-while-idle online quota snapshots.

Stores strictly allowlisted numeric quota window/balance fields inside AgentMonitor's own
`state_dir/online_quota_cache.json`. Never stores tokens, API keys, paths, or session IDs.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets

from collector.claude_statusline_bridge import format_utc, parse_timestamp, resolve_claude_rate_limits_dirs
from collector.redactor import sanitize_display_text
from collector.usage_online_creds import read_readonly_text
from collector.usage_probe_common import mark_expired_windows, normalize_antigravity_buckets
from shared.protocol.telemetry import SOURCES, _DEFS, _valid

ONLINE_QUOTA_CACHE_FILENAME = "online_quota_cache.json"
MAX_QUOTA_FUTURE_SKEW_S = 60.0
_MAX_CACHE_BYTES = 262144
_CACHE_FIELDS = (
    "quota_kind", "quota_state", "source_updated_at", "plan_label", "credits_unit",
    "window_5h_used_pct", "window_7d_used_pct", "cycle_used_pct", "credits_remaining",
    "credits_total", "window_5h_reset_at", "window_7d_reset_at", "cycle_reset_at",
    "cycle_window_kind", "buckets",
)


def stamp_received_overlay(overlay: dict, received_at: datetime) -> dict:
    """Replace an implausible source clock once, before caching or merging the sample."""
    observed = parse_timestamp(overlay.get("source_updated_at"))
    if observed and (observed - received_at).total_seconds() > MAX_QUOTA_FUTURE_SKEW_S:
        return {**overlay, "source_updated_at": format_utc(received_at)}
    return overlay


def sanitize_cached_overlay(overlay: object) -> dict | None:
    """Isolate malformed records before normalization, using the V1 field types."""
    if not isinstance(overlay, dict) or not isinstance(overlay.get("quota_kind"), str):
        return None
    fields = _DEFS["UsageSourceSummary"]["properties"]
    clean = {k: overlay[k] for k in _CACHE_FIELDS if k in overlay}
    try:
        if not all(_valid(val, fields[k]) for k, val in clean.items()):
            return None
    except (ValueError, OverflowError):
        return None
    clean["quota_state"] = clean.get("quota_state") or "fresh"
    for key in ("plan_label", "credits_unit"):
        if key in clean:
            clean[key] = sanitize_display_text(clean[key], max_len=64)
    if clean.get("buckets"):
        clean["buckets"] = normalize_antigravity_buckets(clean["buckets"])
    return clean


def refresh_cached_overlay_expiry(overlay: dict, now_dt: datetime) -> dict:
    return mark_expired_windows(deepcopy(overlay), now_dt)


def resolve_online_quota_cache_path(
    state_dir: str | Path | None = None,
    *,
    allow_default_home: bool = False,
) -> tuple[Path | None, bool]:
    """Resolve `(cache_path, may_create_dir)` inside AgentMonitor's own state_dir."""
    if state_dir is not None:
        raw = str(state_dir).strip()
        return ((Path(raw).expanduser() / ONLINE_QUOTA_CACHE_FILENAME), True) if raw else (None, False)
    if "AGENT_MONITOR_STATE_DIR" in os.environ:
        raw = os.environ["AGENT_MONITOR_STATE_DIR"].strip()
        return ((Path(raw).expanduser() / ONLINE_QUOTA_CACHE_FILENAME), True) if raw else (None, False)
    if not allow_default_home:
        return None, False
    for cand_dir in resolve_claude_rate_limits_dirs(None):
        try:
            if cand_dir.is_dir() and not cand_dir.is_symlink():
                return cand_dir / ONLINE_QUOTA_CACHE_FILENAME, False
        except OSError:
            continue
    return None, False


def _discard_legacy_reset_estimates(entry: dict) -> None:
    """V1 cache writers replaced some elapsed readings with full quota."""
    if entry.get("quota_state") == "window_reset":
        for slot in ("window_5h", "window_7d", "cycle"):
            pct = f"{slot}_used_pct"
            if entry.get(pct) == 0 and entry.get(f"{slot}_reset_at") is None:
                entry[pct] = None
                if slot == "cycle" and entry.get("credits_remaining") == entry.get("credits_total"):
                    entry.pop("credits_remaining", None)
    for bucket in entry.get("buckets") or ():
        if bucket.get("used_pct") == 0 and bucket.get("reset_at") is None:
            bucket["used_pct"] = None


def load_online_quota_cache(
    path: Path | None,
    *,
    allowed_sources: frozenset[str] | set[str] | None = None,
    now: datetime | None = None,
) -> dict[str, dict]:
    """Load persisted sanitized quota overlays read-only via O_NOFOLLOW."""
    if path is None:
        return {}
    try:
        if path.is_symlink() or not path.exists():
            return {}
        parent = path.parent
        if parent.is_symlink() or not parent.is_dir():
            return {}
        text = read_readonly_text(path, base_resolved=parent.resolve(strict=True), max_bytes=_MAX_CACHE_BYTES)
        if not text:
            return {}
        doc = json.loads(text, parse_int=lambda digits: int(digits) if len(digits) < 310 else float("inf"))
    except (OSError, ValueError, RecursionError):
        return {}
    raw_sources = doc.get("sources") if isinstance(doc, dict) else None
    if not isinstance(raw_sources, dict):
        return {}
    now_dt = now or datetime.now(timezone.utc)
    loaded: dict[str, dict] = {}
    for src, raw_item in raw_sources.items():
        if src not in SOURCES or (allowed_sources is not None and src not in allowed_sources):
            continue
        clean = sanitize_cached_overlay(raw_item)
        if clean is not None:
            if doc.get("version", 1) == 1:
                _discard_legacy_reset_estimates(clean)
            loaded[src] = mark_expired_windows(clean, now_dt)
    return loaded


def save_online_quota_cache(
    path: Path | None,
    overlays: Mapping[str, dict | None],
    *,
    may_create_dir: bool = False,
) -> None:
    """Atomically persist 0600 sanitized numeric quota overlays into state_dir."""
    if path is None:
        return
    parent = path.parent
    try:
        if parent.is_symlink():
            return
        if not parent.exists():
            if not may_create_dir:
                return
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not parent.is_dir() or (path.exists() and path.is_symlink()):
            return
        sanitized: dict[str, dict] = {}
        for src, item in overlays.items():
            if isinstance(src, str) and (clean := sanitize_cached_overlay(item)) is not None:
                sanitized[src] = clean
        payload = json.dumps({"version": 2, "sources": sanitized}, separators=(",", ":")).encode("utf-8")
        tmp_path = parent / f".{ONLINE_QUOTA_CACHE_FILENAME}.{secrets.token_hex(6)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp_path, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.replace(tmp_path, path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        return
