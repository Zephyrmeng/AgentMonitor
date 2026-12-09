"""Read-only local SQLite usage probes for WorkBuddy and ZCode."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import time

from collector.claude_statusline_bridge import format_utc, parse_timestamp
from collector.usage_probe_common import (
    MAX_COUNT,
    base_source_summary,
    nonneg_int,
    nonneg_number,
    open_readonly_sqlite,
    resolve_single_dir,
)


def _day_context(now, local_tz):
    from collector.usage_probe import resolve_local_day_bounds
    return resolve_local_day_bounds(now=now, local_tz=local_tz)


def _day_query(column, start, end):
    # SQLite columns may mix seconds, milliseconds, microseconds, nanoseconds
    # and timezone-bearing ISO strings. Use indexable ranges for numeric rows.
    ranges = [f"({column} >= ? AND {column} < ?)" for _ in range(4)]
    params = [bound * scale for scale in (1, 1000, 10**6, 10**9) for bound in (start, end)]
    # Text offsets can cross the UTC date. Keep adjacent dates and non-ISO
    # strings for the same precise Python timestamp check as the numeric rows.
    lower = datetime.fromtimestamp(start, timezone.utc).date() - timedelta(days=1)
    upper = datetime.fromtimestamp(end, timezone.utc).date() + timedelta(days=1)
    date_prefix = f"substr(trim({column}), 1, 10)"
    ranges.append(f"({column} >= '' AND typeof({column}) = 'text' AND "
                  f"(substr({column}, 5, 1) != '-' OR {date_prefix} BETWEEN ? AND ?))")
    return " OR ".join(ranges), [*params, lower.isoformat(), upper.isoformat()]


def _sum_credit_json(raw_credit_json: object) -> float:
    if not isinstance(raw_credit_json, str) or not raw_credit_json.strip():
        return 0.0
    try:
        parsed = json.loads(raw_credit_json)
    except ValueError:
        return 0.0
    if isinstance(parsed, dict):
        total = 0.0
        for item in parsed.values():
            num = nonneg_number(item.get("credits", item.get("credit"))) if isinstance(item, dict) else nonneg_number(item)
            if num is not None:
                total += float(num)
        return total
    single = nonneg_number(parsed)
    return float(single) if single is not None else 0.0


def probe_workbuddy_local_usage(
    *, workbuddy_dir: str | Path | None = None, now=None, local_tz=None, time_budget: float = 0.10,
) -> dict | None:
    """Read-only query on ~/.workbuddy/workbuddy.db session_usage.credit_json for today's credits."""
    ctx = _day_context(now, local_tz)
    if ctx is None or time_budget <= 0:
        return None
    _, captured_at, day_start_ts, day_end_ts = ctx
    deadline = time.monotonic() + float(time_budget)
    base = resolve_single_dir(
        workbuddy_dir, "AGENT_MONITOR_WORKBUDDY_DIR", ".workbuddy", ("WORKBUDDY_CONFIG_DIR",),
    )
    if base is None:
        return None
    try:
        if not base.is_dir() or base.is_symlink():
            return None
        base_resolved = base.resolve(strict=True)
    except OSError:
        return None

    con = open_readonly_sqlite(base / "workbuddy.db", base_resolved)
    if con is None:
        return None
    total_credits = 0.0
    latest_epoch: float | None = None
    try:
        con.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        cols = {row[1] for row in con.execute("PRAGMA table_info(session_usage)").fetchall()}
        if "credit_json" not in cols or "updated_at" not in cols:
            return None
        where, params = _day_query("updated_at", day_start_ts, day_end_ts)
        cur = con.execute(f"SELECT updated_at, credit_json FROM session_usage WHERE ({where}) "
                          "AND credit_json IS NOT NULL AND credit_json != ''", params)
        for updated_raw, credit_raw in cur:
            if time.monotonic() >= deadline:
                return None
            dt = parse_timestamp(updated_raw)
            if dt is None or not (day_start_ts <= dt.timestamp() < day_end_ts):
                continue
            val = _sum_credit_json(credit_raw)
            if val > 0.0:
                total_credits += val
                latest_epoch = max(latest_epoch or dt.timestamp(), dt.timestamp())
    except sqlite3.Error:
        return None
    finally:
        con.close()

    rounded = nonneg_number(total_credits)
    if rounded is None or rounded <= 0:
        return None
    updated = format_utc(datetime.fromtimestamp(latest_epoch, tz=timezone.utc)) if latest_epoch is not None else captured_at
    return base_source_summary("workbuddy", source_updated_at=updated, today_used_credits=rounded, credits_unit="Credits")


def probe_zcode_local_usage(
    *, zcode_dir: str | Path | None = None, now=None, local_tz=None, time_budget: float = 0.10,
) -> dict | None:
    """Read-only query on ~/.zcode/cli/db/db.sqlite model_usage table for today's tokens."""
    ctx = _day_context(now, local_tz)
    if ctx is None or time_budget <= 0:
        return None
    _, captured_at, day_start_ts, day_end_ts = ctx
    deadline = time.monotonic() + float(time_budget)

    con = None
    if zcode_dir is None and "AGENT_MONITOR_ZCODE_DIR" not in os.environ:
        env_db = os.environ.get("ZCODE_SESSION_DB_PATH", "").strip()
        if env_db:
            con = open_readonly_sqlite(Path(env_db).expanduser())
    if con is None:
        base = resolve_single_dir(zcode_dir, "AGENT_MONITOR_ZCODE_DIR", ".zcode/cli", ("ZCODE_STORAGE_DIR",))
        if base is None:
            return None
        try:
            if not base.is_dir() or base.is_symlink():
                return None
            base_resolved = base.resolve(strict=True)
        except OSError:
            return None
        for rel_parts in (("db", "db.sqlite"), ("cli", "db", "db.sqlite"), ("db.sqlite",), ("cli", "db.sqlite")):
            con = open_readonly_sqlite(base.joinpath(*rel_parts), base_resolved)
            if con is not None:
                break
    if con is None:
        return None

    today_in = today_cached = today_out = today_tot = 0
    latest_epoch: float | None = None
    try:
        con.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        cols = {row[1] for row in con.execute("PRAGMA table_info(model_usage)").fetchall()}
        ts_col = next((c for c in ("time_created", "created_at", "timestamp", "updated_at", "time_updated", "time", "date") if c in cols), None)
        in_col = next((c for c in ("input_tokens", "prompt_tokens", "inputTokens", "promptTokens", "tokens_input") if c in cols), None)
        cc_col = next((c for c in ("cache_creation_input_tokens", "cache_write_tokens", "cache_creation_tokens", "cacheCreationInputTokens") if c in cols), None)
        cr_col = next((c for c in ("cache_read_input_tokens", "cached_input_tokens", "cache_read_tokens", "cached_tokens", "cacheReadInputTokens", "cachedInputTokens") if c in cols), None)
        out_col = next((c for c in ("output_tokens", "completion_tokens", "outputTokens", "completionTokens", "tokens_output") if c in cols), None)
        tot_col = next((c for c in ("total_tokens", "totalTokens", "tokens_total") if c in cols), None)
        if ts_col is None or (in_col is None and out_col is None and tot_col is None):
            return None
        select_cols = [c for c in (ts_col, in_col, cc_col, cr_col, out_col, tot_col) if c is not None]
        is_sep_cache = cr_col in ("cache_read_input_tokens", "cache_read_tokens", "cacheReadInputTokens")
        where, params = _day_query(ts_col, day_start_ts, day_end_ts)
        for row in con.execute(f"SELECT {', '.join(select_cols)} FROM model_usage WHERE {where}", params):
            if time.monotonic() >= deadline:
                return None
            mapped = dict(zip(select_cols, row))
            dt = parse_timestamp(mapped.get(ts_col))
            if dt is None or not (day_start_ts <= dt.timestamp() < day_end_ts):
                continue
            in_v = (nonneg_int(mapped.get(in_col)) or 0) if in_col else 0
            cc_v = (nonneg_int(mapped.get(cc_col)) or 0) if cc_col else 0
            cr_v = (nonneg_int(mapped.get(cr_col)) or 0) if cr_col else 0
            out_v = (nonneg_int(mapped.get(out_col)) or 0) if out_col else 0
            raw_tot = nonneg_int(mapped.get(tot_col)) if tot_col else None
            total_in = (in_v + cc_v + cr_v) if (
                is_sep_cache or cc_v > 0 or in_v < cr_v or (raw_tot is not None and cr_v > 0 and raw_tot >= in_v + cc_v + cr_v + out_v)
            ) else in_v
            tot_v = raw_tot if (raw_tot is not None and raw_tot >= total_in + out_v) else (total_in + out_v)
            if tot_v <= 0:
                continue
            today_in = min(today_in + total_in, MAX_COUNT)
            today_cached = min(today_cached + cr_v, MAX_COUNT)
            today_out = min(today_out + out_v, MAX_COUNT)
            today_tot = min(today_tot + tot_v, MAX_COUNT)
            latest_epoch = max(latest_epoch or dt.timestamp(), dt.timestamp())
    except sqlite3.Error:
        return None
    finally:
        con.close()

    if today_tot <= 0:
        return None
    updated = format_utc(datetime.fromtimestamp(latest_epoch, tz=timezone.utc)) if latest_epoch is not None else captured_at
    return base_source_summary(
        "zcode", source_updated_at=updated,
        today_total=today_tot, today_input=today_in, today_output=today_out, today_cached=today_cached,
    )
