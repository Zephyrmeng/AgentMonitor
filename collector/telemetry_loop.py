"""Throttled read-only Codex usage probing and fail-safe zombie session sweeping."""
from __future__ import annotations

from copy import deepcopy
import math
import time

from .liveness import find_stale_codex_sessions, probe_live_codex_jsonl
from .usage_probe import probe_codex_usage


def _validate_positive_finite(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"Invalid {name}")
    return float(value)


class TelemetryLoop:
    """Coordinate periodic read-only local probes without ever blocking the sender loop."""

    def __init__(
        self,
        *,
        enable_default_probes: bool = False,
        usage_probe=None,
        usage_interval: float = 60.0,
        liveness_probe=None,
        liveness_interval: float = 30.0,
        stale_grace_seconds: float = 45.0,
        codex_dir=None,
        clock=time.time,
    ):
        self.usage_interval = _validate_positive_finite(usage_interval, "usage_interval")
        self.liveness_interval = _validate_positive_finite(liveness_interval, "liveness_interval")
        self.stale_grace_seconds = _validate_positive_finite(stale_grace_seconds, "stale_grace_seconds")
        self.codex_dir = codex_dir
        self.clock = clock

        if usage_probe is not None:
            self.usage_probe = usage_probe
        elif enable_default_probes:
            self.usage_probe = lambda: probe_codex_usage(codex_dir=self.codex_dir)
        else:
            self.usage_probe = None

        if liveness_probe is not None:
            self.liveness_probe = liveness_probe
        elif enable_default_probes:
            self.liveness_probe = probe_live_codex_jsonl
        else:
            self.liveness_probe = None

        self._next_usage_at: float | None = None
        self._cached_usage: dict | None = None
        self._next_liveness_at: float | None = None

    def invalidate_usage_cache(self) -> None:
        self._cached_usage = None

    def heartbeat_payload(self, now_monotonic: float) -> dict:
        """Build a V1 HeartbeatPayload, refreshing cached usage_summary at most once per window."""
        if self.usage_probe is None:
            return {"status": "alive"}
        if self._next_usage_at is None or now_monotonic >= self._next_usage_at:
            self._next_usage_at = now_monotonic + self.usage_interval
            try:
                probed = self.usage_probe()
                if isinstance(probed, dict):
                    self._cached_usage = deepcopy(probed)
                elif probed is None:
                    self._cached_usage = None
            except Exception:
                pass  # Never let quota probing fail or delay heartbeat delivery.
        if self._cached_usage is not None:
            return {"status": "alive", "usage_summary": deepcopy(self._cached_usage)}
        return {"status": "alive"}

    def sweep_stale_codex(self, outbox, now_monotonic: float) -> list[dict]:
        """Cancel open Codex sessions past grace_seconds only when lsof positively proves absence."""
        if self.liveness_probe is None:
            return []
        if self._next_liveness_at is not None and now_monotonic < self._next_liveness_at:
            return []
        self._next_liveness_at = now_monotonic + self.liveness_interval
        try:
            open_sessions = outbox.open_codex_sessions()
            if not open_sessions:
                return []
            live_paths = self.liveness_probe()
            # Fail-safe invariant: None means lsof failed/timed out/errored — never cancel anything.
            if live_paths is None:
                return []
            now_ts = float(self.clock())
            stale_runs = find_stale_codex_sessions(
                open_sessions,
                live_paths,
                codex_dir=self.codex_dir,
                now=now_ts,
                grace_seconds=self.stale_grace_seconds,
            )
            cutoff = now_ts - self.stale_grace_seconds
            cancelled: list[dict] = []
            for run_id in stale_runs:
                event = outbox.cancel_stale_session(run_id, cutoff_epoch=cutoff)
                if event is not None:
                    cancelled.append(event)
            return cancelled
        except Exception:
            return []
