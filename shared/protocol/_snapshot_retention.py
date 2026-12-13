"""Bounded history-run retention for V1 MonitorSnapshot projections (Python 3.10+ compatible)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

DEFAULT_MAX_HISTORY_RUNS = 100
MAX_ANCESTOR_DEPTH = 32
ACTIVE_WORK_STATES = frozenset({"running", "approval_requested", "awaiting_reply"})
RECENT_FAILED_WINDOW = timedelta(hours=24)


def validate_max_history_runs(value: int | None) -> int | None:
    """Validate optional non-negative integer cap for non-active snapshot runs."""
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError("Invalid history run retention capacity")
    return value


def prune_snapshot_runs(
    runs: list[dict],
    pending_items: list[dict],
    now: datetime,
    *,
    max_history_runs: int | None = DEFAULT_MAX_HISTORY_RUNS,
    utc_parser: Callable[[object], datetime],
) -> list[dict]:
    """Bound historical (ended / idle) runs while preserving all active runs, waits, and active ancestors."""
    cap = validate_max_history_runs(max_history_runs)
    if cap is None or not runs:
        return runs

    by_id = {r["run_id"]: r for r in runs}
    seeds = {
        item["run_id"]
        for item in pending_items
        if isinstance(item.get("run_id"), str) and item["run_id"] in by_id
    }
    for run in runs:
        if run.get("work_state") in ACTIVE_WORK_STATES:
            seeds.add(run["run_id"])

    protected_ids = set(seeds)
    for seed_id in seeds:
        cur = by_id[seed_id].get("parent_run_id")
        seen = {seed_id}
        depth = 0
        while isinstance(cur, str) and cur in by_id and cur not in seen and depth < MAX_ANCESTOR_DEPTH:
            protected_ids.add(cur)
            seen.add(cur)
            cur = by_id[cur].get("parent_run_id")
            depth += 1

    history = [r for r in runs if r["run_id"] not in protected_ids]
    if len(history) <= cap:
        return runs
    if cap == 0:
        return [r for r in runs if r["run_id"] in protected_ids]

    scored: list[tuple[tuple[int, datetime, str], str]] = []
    for run in history:
        obs_dt = utc_parser(run["state_observed_at"])
        is_recent_failed = run.get("work_state") == "failed" and (now - obs_dt) <= RECENT_FAILED_WINDOW
        scored.append(((1 if is_recent_failed else 0, obs_dt, run["run_id"]), run["run_id"]))
    scored.sort(key=lambda item: item[0], reverse=True)
    kept_ids = protected_ids | {run_id for _, run_id in scored[:cap]}
    return [r for r in runs if r["run_id"] in kept_ids]
