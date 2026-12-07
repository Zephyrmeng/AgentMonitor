"""Private 0600 numeric-only cache for stale-while-idle online quota snapshots.

Stores strictly allowlisted numeric quota window/balance fields inside AgentMonitor's own
`state_dir/online_quota_cache.json`. Never stores tokens, API keys, paths, or session IDs.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import secrets

from collector.claude_statusline_bridge import format_utc, normalize_pct, parse_timestamp, resolve_claude_rate_limits_dirs
from collector.redactor import sanitize_display_text
from collector.usage_online_creds import read_readonly_text
from collector.usage_probe_common import nonneg_number, normalize_antigravity_buckets

ONLINE_QUOTA_CACHE_FILENAME = "online_quota_cache.json"
_MAX_CACHE_BYTES = 262144
_VALID_QUOTA_KINDS = frozenset({"rolling_windows", "credits_pool", "multi_bucket", "balance_only", "local_usage_only"})
_VALID_QUOTA_STATES = frozenset({"fresh", "window_reset", "stale", "auth_expired", "probe_error"})
_VALID_CYCLE_WINDOWS = frozenset({"daily", "weekly", "monthly", "custom"})


def sanitize_cached_overlay(overlay: object) -> dict | None:
    """Keep strictly allowlisted numeric/display quota fields; drop any extraneous keys."""
    if not isinstance(overlay, dict):
        return None
    kind = overlay.get("quota_kind")
    if kind not in _VALID_QUOTA_KINDS:
        return None
    state = overlay.get("quota_state") if overlay.get("quota_state") in _VALID_QUOTA_STATES else "fresh"
    clean: dict = {"quota_kind": kind, "quota_state": state}

    updated_dt = parse_timestamp(overlay.get("source_updated_at"))
    if updated_dt is not None:
        clean["source_updated_at"] = format_utc(updated_dt)
    plan = sanitize_display_text(overlay.get("plan_label"), max_len=64)
    if plan:
        clean["plan_label"] = plan

    for pct_key in ("window_5h_used_pct", "window_7d_used_pct", "cycle_used_pct"):
        if pct_key in overlay:
            pct_val = normalize_pct(overlay.get(pct_key))
            if pct_val is not None or overlay.get(pct_key) is None:
                clean[pct_key] = pct_val
    for rst_key in ("window_5h_reset_at", "window_7d_reset_at", "cycle_reset_at"):
        if rst_key in overlay:
            rst_dt = parse_timestamp(overlay.get(rst_key))
            clean[rst_key] = format_utc(rst_dt) if rst_dt is not None else None
    if overlay.get("cycle_window_kind") in _VALID_CYCLE_WINDOWS:
        clean["cycle_window_kind"] = overlay["cycle_window_kind"]

    for num_key in ("credits_remaining", "credits_total"):
        num_val = nonneg_number(overlay.get(num_key))
        if num_val is not None:
            clean[num_key] = num_val
    unit = sanitize_display_text(overlay.get("credits_unit"), max_len=64)
    if unit:
        clean["credits_unit"] = unit
    if isinstance(overlay.get("buckets"), list):
        buckets = normalize_antigravity_buckets(overlay["buckets"])
        if buckets:
            clean["buckets"] = buckets
    return clean


def refresh_cached_overlay_expiry(overlay: dict, now_dt: datetime) -> dict:
    """Zero out any quota window whose `reset_at <= now_dt` (restoring 100% remaining)."""
    refreshed = deepcopy(overlay)
    expired = False
    for pct_key, rst_key in (
        ("window_5h_used_pct", "window_5h_reset_at"),
        ("window_7d_used_pct", "window_7d_reset_at"),
        ("cycle_used_pct", "cycle_reset_at"),
    ):
        rst_dt = parse_timestamp(refreshed.get(rst_key))
        if rst_dt is not None and rst_dt <= now_dt:
            refreshed[pct_key], refreshed[rst_key], expired = 0.0, None, True
    if isinstance(refreshed.get("buckets"), list):
        refreshed["buckets"] = normalize_antigravity_buckets(refreshed["buckets"], now=now_dt)
    if expired and refreshed.get("quota_state") == "fresh":
        refreshed["quota_state"] = "window_reset"
    return refreshed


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


def load_online_quota_cache(
    path: Path | None,
    *,
    allowed_sources: frozenset[str] | set[str] | None = None,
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
        doc = json.loads(text)
    except (OSError, ValueError):
        return {}
    raw_sources = doc.get("sources") if isinstance(doc, dict) else None
    if not isinstance(raw_sources, dict):
        return {}
    loaded: dict[str, dict] = {}
    for src, raw_item in raw_sources.items():
        if not isinstance(src, str) or (allowed_sources is not None and src not in allowed_sources):
            continue
        clean = sanitize_cached_overlay(raw_item)
        if clean is not None:
            loaded[src] = clean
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
        payload = json.dumps({"version": 1, "sources": sanitized}, separators=(",", ":")).encode("utf-8")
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
