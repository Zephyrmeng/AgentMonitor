"""Throttled read-only multi-agent local usage probing and fail-safe zombie session sweeping."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import math
import os
import sqlite3
import threading
import time

from ._usage_merge import merge_local_and_online_usage, retained_local_sources
from ._win_codex_liveness import (
    cleanup_closed_host_leases,
    find_stale_windows_codex_sessions,
    lease_matches_in_tx,
    load_host_leases,
)
from .antigravity_swarm import is_source_opted_out, sync_active_antigravity_swarms
from .claude_statusline_bridge import format_utc
from .dsh_projcache_poller import DshProjcachePoller
from .liveness import find_stale_codex_sessions, probe_live_codex_jsonl
from .local_titles import _extract_top_level_pbtxt_title_raw
from .reconciler import CLI_PROCESS_SOURCES, find_reconcilable_sessions, probe_live_cli_sources
from .usage_online_probes import (
    MIN_ONLINE_QUOTA_INTERVAL_S,
    OnlineQuotaCoordinator,
    _UNSET,
    clamp_online_quota_interval,
    normalize_online_quota_sources,
)
from .usage_probe import LocalUsageRotation, probe_all_local_usage, probe_codex_usage, resolve_local_day_bounds


def _validate_positive_finite(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"Invalid {name}")
    return float(value)


def enqueue_passive_prefix(outbox, events):
    """Acknowledge the FIFO prefix committed before queue pressure or a SQLite error."""
    if outbox is None:
        return 0
    enqueue = getattr(outbox, "enqueue_passive", None) or outbox.enqueue
    for index, event in enumerate(events):
        try:
            if not enqueue(event):
                return index
        except sqlite3.Error:
            return index
    return len(events)


class TelemetryLoop:
    """Coordinate periodic read-only local probes without ever blocking the sender loop."""

    def __init__(
        self, *, enable_default_probes: bool = False, usage_probe=None, usage_interval: float = 60.0,
        liveness_probe=None, liveness_interval: float = 30.0, stale_grace_seconds: float = 45.0,
        codex_dir=None, antigravity_dir=None, claude_dir=None, kimi_dir=None, workbuddy_dir=None,
        codebuddy_dir=None, zcode_dir=None, qwen_dir=None, qoder_dir=None, dsh_dir=None, state_dir=None,
        online_quota_enabled: bool = False, online_quota_sources: tuple[str, ...] | list[str] | set[str] = (),
        online_quota_interval_s: float = MIN_ONLINE_QUOTA_INTERVAL_S, kimi_api_key_provider=None,
        online_quota_coordinator: OnlineQuotaCoordinator | None = None, process_probe=None,
        enable_reconciler: bool | None = None, dsh_passive_enabled=None, dsh_passive_interval_s: float = 5.0,
        on_passive_events=None, active_hook_sessions=None, mapping_path=None,
        dsh_passive_poller: DshProjcachePoller | None = None, win_instance_probe=None, clock=time.time,
    ):
        self.usage_interval = _validate_positive_finite(usage_interval, "usage_interval")
        self.liveness_interval = _validate_positive_finite(liveness_interval, "liveness_interval")
        self.stale_grace_seconds = _validate_positive_finite(stale_grace_seconds, "stale_grace_seconds")
        self.dsh_passive_interval_s = _validate_positive_finite(dsh_passive_interval_s, "dsh_passive_interval_s")
        self.codex_dir = codex_dir
        self.antigravity_dir = antigravity_dir
        self.claude_dir = claude_dir
        self.kimi_dir = kimi_dir
        self.workbuddy_dir = workbuddy_dir
        self.codebuddy_dir = codebuddy_dir
        self.zcode_dir = zcode_dir
        self.qwen_dir = qwen_dir
        self.qoder_dir = qoder_dir
        self.dsh_dir = dsh_dir
        self.state_dir = state_dir
        self.clock = clock
        self._enable_default_probes = bool(enable_default_probes)
        self._usage_rotation = LocalUsageRotation()
        self._custom_usage_probe = usage_probe is not None
        self._usage_day = None
        self._published_usage = False

        if usage_probe is not None:
            self.usage_probe = usage_probe
        elif enable_default_probes:
            self.usage_probe = lambda: probe_all_local_usage(
                previous=self._cached_usage, rotation=self._usage_rotation,
                now=None if self.clock is time.time else self.clock(),
                codex_dir=self.codex_dir, antigravity_dir=self.antigravity_dir, claude_dir=self.claude_dir,
                kimi_dir=self.kimi_dir, workbuddy_dir=self.workbuddy_dir, codebuddy_dir=self.codebuddy_dir,
                zcode_dir=self.zcode_dir,
                qwen_dir=self.qwen_dir, qoder_dir=self.qoder_dir, dsh_dir=self.dsh_dir, state_dir=self.state_dir,
            )
        else:
            self.usage_probe = None

        if liveness_probe is not None:
            self.liveness_probe = liveness_probe
        elif enable_default_probes:
            self.liveness_probe = probe_live_codex_jsonl
        else:
            self.liveness_probe = None
        self.win_instance_probe = win_instance_probe

        self.enable_reconciler = (
            bool(enable_reconciler)
            if enable_reconciler is not None
            else bool(
                enable_default_probes
                or process_probe is not None
                or antigravity_dir is not None
                or kimi_dir is not None
                or workbuddy_dir is not None
                or dsh_dir is not None
            )
        )
        if process_probe is not None:
            self.process_probe = process_probe
        elif self.enable_reconciler:
            self.process_probe = probe_live_cli_sources
        else:
            self.process_probe = None

        self._next_usage_at: float | None = None
        self._cached_usage: dict | None = None
        self._next_liveness_at: float | None = None
        self._dsh_passive_enabled = dsh_passive_enabled
        self.on_passive_events = on_passive_events
        self._active_hook_sessions = active_hook_sessions
        self.mapping_path = mapping_path
        self._dsh_passive_was_enabled = False
        self._next_dsh_passive_at: float | None = None
        self._dsh_passive_lock = threading.RLock()
        self._pending_passive_events: list[dict] = []
        self.dsh_passive_poller = (
            dsh_passive_poller
            if dsh_passive_poller is not None
            else DshProjcachePoller(
                dsh_dir=self.dsh_dir, mapping_path=self.mapping_path,
                state_dir=self.state_dir, clock=self.clock,
            )
        )
        self.online_quota = (
            online_quota_coordinator
            if online_quota_coordinator is not None
            else OnlineQuotaCoordinator(
                enabled=online_quota_enabled,
                sources=online_quota_sources,
                interval_s=online_quota_interval_s,
                codex_dir=self.codex_dir,
                kimi_dir=self.kimi_dir,
                qoder_dir=self.qoder_dir,
                zcode_dir=self.zcode_dir,
                dsh_dir=self.dsh_dir,
                state_dir=self.state_dir,
                kimi_api_key_provider=kimi_api_key_provider,
                clock=self.clock,
            )
        )

    @property
    def online_quota_enabled(self) -> bool:
        return self.online_quota.enabled

    @online_quota_enabled.setter
    def online_quota_enabled(self, value: bool) -> None:
        self.online_quota.configure(enabled=bool(value))

    @property
    def online_quota_sources(self) -> tuple[str, ...]:
        return self.online_quota.sources

    @online_quota_sources.setter
    def online_quota_sources(self, value) -> None:
        self.online_quota.configure(sources=normalize_online_quota_sources(value))

    @property
    def online_quota_interval_s(self) -> float:
        return self.online_quota.interval_s

    @online_quota_interval_s.setter
    def online_quota_interval_s(self, value) -> None:
        self.online_quota.configure(interval_s=clamp_online_quota_interval(value))

    @property
    def kimi_api_key_provider(self):
        return self.online_quota.kimi_api_key_provider

    @kimi_api_key_provider.setter
    def kimi_api_key_provider(self, value) -> None:
        self.online_quota.configure(kimi_api_key_provider=value)

    def configure_online_quota(
        self,
        *,
        enabled: bool | None = None,
        sources=None,
        interval_s: float | None = None,
        kimi_api_key_provider=_UNSET,
    ) -> None:
        self.online_quota.configure(
            enabled=enabled, sources=sources, interval_s=interval_s, kimi_api_key_provider=kimi_api_key_provider,
        )

    def invalidate_usage_cache(self) -> None:
        self._cached_usage = None
        self._usage_rotation.checked.clear()
        self.online_quota.invalidate()

    def _is_dsh_passive_enabled(self) -> bool:
        if callable(self._dsh_passive_enabled):
            try:
                return bool(self._dsh_passive_enabled())
            except Exception:
                return False
        return bool(self._dsh_passive_enabled)

    def configure_dsh_passive(
        self, *, enabled=_UNSET, interval_s: float | None = None,
        on_passive_events=_UNSET, active_hook_sessions=_UNSET, mapping_path=_UNSET,
    ) -> None:
        if enabled is not _UNSET:
            self._dsh_passive_enabled = enabled
        if interval_s is not None:
            self.dsh_passive_interval_s = _validate_positive_finite(interval_s, "dsh_passive_interval_s")
        if on_passive_events is not _UNSET:
            self.on_passive_events = on_passive_events
        if active_hook_sessions is not _UNSET:
            self._active_hook_sessions = active_hook_sessions
        if mapping_path is not _UNSET:
            self.mapping_path = mapping_path
            self.dsh_passive_poller.mapping_path = mapping_path

    def _collect_active_dsh_hook_sessions(self, outbox=None) -> set[str]:
        active: set[str] = set()
        raw_src = self._active_hook_sessions
        try:
            items = raw_src() if callable(raw_src) else raw_src
            if items is not None:
                for val in items:
                    if isinstance(val, str) and val.strip():
                        active.add(val.strip())
        except Exception:
            pass
        if outbox is not None and hasattr(outbox, "open_hook_sessions"):
            try:
                open_dsh = outbox.open_hook_sessions(sources=("deepseek_harness",))
                for info in open_dsh.values():
                    for k in ("raw_session_id", "session_id"):
                        v = info.get(k)
                        if isinstance(v, str) and v.strip():
                            active.add(v.strip())
            except Exception:
                pass
        return active

    def _flush_pending_passive(self, *, outbox=None) -> None:
        if not self._pending_passive_events:
            return
        if callable(self.on_passive_events):
            # Counted sinks acknowledge a FIFO prefix. Legacy observers consume
            # the whole batch and return None.
            accepted = self.on_passive_events(list(self._pending_passive_events))
        else:
            accepted = enqueue_passive_prefix(outbox, self._pending_passive_events)
        del self._pending_passive_events[:accepted]

    def poll_dsh_passive(self, now_monotonic: float, *, outbox=None) -> list[dict]:
        """Drive Track-A `session_projcache` polling on a 5s throttle without blocking the sender."""
        try:
            with self._dsh_passive_lock:
                if not self._is_dsh_passive_enabled():
                    if self._dsh_passive_was_enabled:
                        self._dsh_passive_was_enabled = False
                        self._next_dsh_passive_at = None
                        self.dsh_passive_poller.reset_baseline()
                    return []
                if not self._dsh_passive_was_enabled:
                    self._dsh_passive_was_enabled = True
                    self._next_dsh_passive_at = None
                    self.dsh_passive_poller.reset_baseline()
                if self._pending_passive_events:
                    self._flush_pending_passive(outbox=outbox)
                    if self._pending_passive_events:
                        return []  # Backpressure: retain at most one poll's output.
                if self._next_dsh_passive_at is not None:
                    if self._next_dsh_passive_at - now_monotonic > self.dsh_passive_interval_s:
                        self._next_dsh_passive_at = now_monotonic + self.dsh_passive_interval_s
                    if now_monotonic < self._next_dsh_passive_at:
                        return []
                self._next_dsh_passive_at = now_monotonic + self.dsh_passive_interval_s
                now_ts = float(self.clock())
                hook_sids = self._collect_active_dsh_hook_sessions(outbox=outbox)
                events = self.dsh_passive_poller.poll(now=now_ts, active_hook_sessions=hook_sids)
                if not events or (outbox is None and not callable(self.on_passive_events)):
                    return events
                self._pending_passive_events.extend(events)
                try:
                    self._flush_pending_passive(outbox=outbox)
                except Exception:
                    pass
                return events
        except Exception:
            return []

    def heartbeat_payload(self, now_monotonic: float) -> dict:
        """Build a V1 HeartbeatPayload, refreshing local usage and optional low-frequency online quota."""
        has_online = self.online_quota.enabled and bool(self.online_quota.sources)
        if self.usage_probe is None and not has_online and not self._published_usage:
            return {"status": "alive"}
        wall_time = self.clock()
        now = datetime.fromtimestamp(wall_time).astimezone()
        day = now.date()
        rolled = self._usage_day is not None and self._usage_day != day
        self._usage_day = day
        if rolled and self._cached_usage is not None:
            _, captured, start, end = resolve_local_day_bounds(now=wall_time)
            entries = retained_local_sources(self._cached_usage, now, start, end)
            self._cached_usage = {"captured_at": captured, "sources": list(entries.values())}
        if self.usage_probe is not None and (self._next_usage_at is None or now_monotonic >= self._next_usage_at):
            self._next_usage_at = now_monotonic + self.usage_interval
            try:
                probed = self.usage_probe()
                if isinstance(probed, dict):
                    self._cached_usage = deepcopy(probed)
                elif probed is None and not rolled:
                    self._cached_usage = {"captured_at": format_utc(now), "sources": []} if self._custom_usage_probe else None
            except Exception:
                pass  # Never let quota probing fail or delay heartbeat delivery.
        merged = (
            self.online_quota.enrich_usage_summary(self._cached_usage, now_monotonic)
            if has_online
            else merge_local_and_online_usage(self._cached_usage, {}, now=now)
        )
        if merged is None and (self._published_usage or self.usage_probe is not None and rolled):
            merged = {"captured_at": format_utc(now), "sources": []}
        if merged is not None:
            self._published_usage = True
            return {"status": "alive", "usage_summary": merged}
        return {"status": "alive"}

    def _reconcile_non_codex(self, outbox, now_ts: float, cutoff: float) -> list[dict]:
        if not self.enable_reconciler or not hasattr(outbox, "open_hook_sessions"):
            return []
        open_all = outbox.open_hook_sessions()
        non_codex = {
            rid: info for rid, info in open_all.items()
            if info.get("source") not in ("codex_cli", "codex_desktop")
            and not is_source_opted_out(self.state_dir, info.get("source"))
        }
        emitted: list[dict] = []
        if non_codex:
            needs_ps = any(info.get("source") in CLI_PROCESS_SOURCES for info in non_codex.values())
            live_cli = self.process_probe() if (needs_ps and self.process_probe is not None) else None
            actions = find_reconcilable_sessions(
                non_codex,
                now=now_ts,
                grace_seconds=self.stale_grace_seconds,
                antigravity_dir=self.antigravity_dir,
                kimi_dir=self.kimi_dir,
                workbuddy_dir=self.workbuddy_dir,
                dsh_dir=self.dsh_dir,
                live_cli_sources=live_cli,
            )
            for run_id, kind in actions:
                event = outbox.reconcile_hook_session(run_id, kind, cutoff_epoch=cutoff)
                if event is not None:
                    emitted.append(event)
        if not is_source_opted_out(self.state_dir, "antigravity"):
            emitted.extend(
                sync_active_antigravity_swarms(
                    outbox,
                    antigravity_dir=self.antigravity_dir,
                    state_dir=self.state_dir,
                    mapping_path=self.mapping_path,
                    allow_default_dirs=self._enable_default_probes,
                    pbtxt_title_extractor=_extract_top_level_pbtxt_title_raw,
                    now_ts=now_ts,
                )
            )
        return emitted

    def sweep_stale_codex(self, outbox, now_monotonic: float) -> list[dict]:
        """Reconcile stale open Codex and multi-agent sessions on the throttled liveness cadence."""
        self.poll_dsh_passive(now_monotonic, outbox=outbox)
        use_win_leases = self.win_instance_probe is not None or (
            self.liveness_probe is probe_live_codex_jsonl and os.name == "nt"
        )
        if self.liveness_probe is None and not self.enable_reconciler and not use_win_leases:
            return []
        if self._next_liveness_at is not None and now_monotonic < self._next_liveness_at:
            return []
        self._next_liveness_at = now_monotonic + self.liveness_interval
        emitted: list[dict] = []
        try:
            now_ts = float(self.clock())
            cutoff = now_ts - self.stale_grace_seconds
            if (self.liveness_probe is not None or use_win_leases) and not is_source_opted_out(self.state_dir, "codex"):
                open_sessions = outbox.open_codex_sessions()
                if open_sessions:
                    live_paths = self.liveness_probe() if self.liveness_probe is not None else None
                    probed_leases: dict[str, tuple[int, str, str]] = {}
                    # Fail-safe invariant: None means lsof failed/timed out/errored — never cancel anything.
                    if live_paths is not None:
                        stale_runs = find_stale_codex_sessions(
                            open_sessions,
                            live_paths,
                            codex_dir=self.codex_dir,
                            now=now_ts,
                            grace_seconds=self.stale_grace_seconds,
                        )
                    elif use_win_leases and getattr(outbox, "db", None) is not None:
                        leases = load_host_leases(outbox.db, open_sessions.keys(), include_turn=True)
                        probed_leases = {rid: item for rid, item in leases.items() if len(item) == 3}
                        stale_runs = find_stale_windows_codex_sessions(
                            open_sessions,
                            leases,
                            instance_probe=self.win_instance_probe,
                            now=now_ts,
                            grace_seconds=self.stale_grace_seconds,
                        )
                    else:
                        stale_runs = []
                    for run_id in stale_runs:
                        kw = {"cutoff_epoch": cutoff}
                        if run_id in probed_leases:
                            p_pid, p_sk, p_turn = probed_leases[run_id]
                            kw["expected_turn"] = p_turn
                            kw["expected_guard"] = (
                                lambda db, r=run_id, t=p_turn, p=p_pid, k=p_sk: lease_matches_in_tx(db, r, t, p, k)
                            )
                        event = outbox.cancel_stale_session(run_id, **kw)
                        if event is not None:
                            emitted.append(event)
                    if stale_runs and getattr(outbox, "db", None) is not None:
                        with outbox.transaction():
                            cleanup_closed_host_leases(outbox.db)
            emitted.extend(self._reconcile_non_codex(outbox, now_ts, cutoff))
            return emitted
        except Exception:
            return emitted
