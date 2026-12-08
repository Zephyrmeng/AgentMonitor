"""Read-only local offline usage probes for Antigravity, Claude, Kimi, WorkBuddy, ZCode, Qwen, and Qoder."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import stat
import time

from collector.claude_statusline_bridge import format_utc, parse_timestamp, read_claude_rate_limits_cache
from collector.usage_probe_common import (
    MAX_COUNT, MAX_JSONL_READ_BYTES, base_source_summary, nonneg_int,
    normalize_antigravity_buckets, read_jsonl_tail_raw, resolve_single_dir,
    select_antigravity_primary_bucket, walk_jsonl_files,
)
from collector.usage_sqlite_probes import probe_workbuddy_local_usage, probe_zcode_local_usage
from collector.usage_codebuddy_probe import probe_codebuddy_local_usage

_ANTIGRAVITY_REL_DIRS = (".gemini/antigravity", ".gemini/antigravity-cli", ".gemini/antigravity-ide")


def _day_context(now, local_tz):
    from collector.usage_probe import resolve_local_day_bounds
    return resolve_local_day_bounds(now=now, local_tz=local_tz)


def _read_lines(path: Path, base_resolved: Path) -> list[str]:
    res = read_jsonl_tail_raw(path, base_resolved, MAX_JSONL_READ_BYTES)
    return res[0] if res is not None else []


def probe_antigravity_local_usage(
    *, antigravity_dir: str | Path | None = None, now=None, local_tz=None, time_budget: float = 0.12,
) -> dict | None:
    """Scan local Antigravity brain transcript.jsonl PLANNER_RESPONSE records for today's tokens."""
    ctx = _day_context(now, local_tz)
    if ctx is None or time_budget <= 0:
        return None
    _, captured_at, day_start_ts, day_end_ts = ctx
    use_mtime_prune = now is None
    min_mtime = (day_start_ts - 60.0) if use_mtime_prune else None
    deadline = time.monotonic() + float(time_budget)

    if antigravity_dir is not None or "AGENT_MONITOR_ANTIGRAVITY_DIR" in os.environ:
        single = resolve_single_dir(antigravity_dir, "AGENT_MONITOR_ANTIGRAVITY_DIR", ".gemini/antigravity")
        bases = [single] if single is not None else []
    else:
        home = Path.home()
        bases = [home / rel for rel in _ANTIGRAVITY_REL_DIRS]

    seen_inodes: set[tuple[int, int]] = set()
    today_in = today_cached = today_out = today_tot = 0
    latest_epoch: float | None = None

    for base in bases:
        if time.monotonic() >= deadline:
            break
        try:
            if not base.is_dir() or base.is_symlink():
                continue
            base_resolved = base.resolve(strict=True)
            brain_dir = base / "brain"
            if brain_dir.is_symlink() or not brain_dir.is_dir():
                continue
            with os.scandir(brain_dir) as it:
                conv_dirs = [Path(e.path) for e in it if not e.is_symlink() and e.is_dir()]
        except OSError:
            continue

        tx_files: list[tuple[float, tuple[int, int], Path]] = []
        for conv_dir in conv_dirs:
            if time.monotonic() >= deadline:
                break
            sys_dir, logs_dir = conv_dir / ".system_generated", conv_dir / ".system_generated" / "logs"
            tx_path = logs_dir / "transcript.jsonl"
            try:
                if sys_dir.is_symlink() or logs_dir.is_symlink() or tx_path.is_symlink():
                    continue
                st = os.stat(tx_path, follow_symlinks=False)
                if stat.S_ISREG(st.st_mode) and (min_mtime is None or st.st_mtime >= min_mtime):
                    tx_files.append((st.st_mtime, (st.st_dev, st.st_ino), tx_path))
            except OSError:
                continue

        tx_files.sort(key=lambda item: item[0], reverse=True)
        for file_mtime, inode, tx_path in tx_files:
            if time.monotonic() >= deadline:
                break
            if inode in seen_inodes:
                continue
            seen_inodes.add(inode)
            for line in _read_lines(tx_path, base_resolved):
                if "PLANNER_RESPONSE" not in line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                body = obj.get("payload") if obj.get("type") != "PLANNER_RESPONSE" and isinstance(obj.get("payload"), dict) else obj
                if body.get("type") != "PLANNER_RESPONSE":
                    continue
                rec_dt = parse_timestamp(body.get("created_at") or body.get("timestamp") or obj.get("created_at"))
                rec_epoch = rec_dt.timestamp() if rec_dt is not None else (file_mtime if use_mtime_prune else None)
                if rec_epoch is None or not (day_start_ts <= rec_epoch < day_end_ts):
                    continue

                raw_in = nonneg_int(body.get("input_tokens"))
                cc = nonneg_int(body.get("cache_creation_tokens") or body.get("cache_creation_input_tokens"))
                cr = nonneg_int(body.get("cache_read_tokens") or body.get("cache_read_input_tokens"))
                out_tok = nonneg_int(body.get("output_tokens"))
                if raw_in is None and cc is None and cr is None and out_tok is None:
                    continue
                in_sum = (raw_in or 0) + (cc or 0) + (cr or 0)
                cr_v, out_v = cr or 0, out_tok or 0
                raw_tot = nonneg_int(body.get("total_tokens"))
                tot_v = raw_tot if (raw_tot is not None and raw_tot >= in_sum + out_v) else (in_sum + out_v)
                if tot_v <= 0:
                    continue
                today_in = min(today_in + in_sum, MAX_COUNT)
                today_cached = min(today_cached + cr_v, MAX_COUNT)
                today_out = min(today_out + out_v, MAX_COUNT)
                today_tot = min(today_tot + tot_v, MAX_COUNT)
                if latest_epoch is None or rec_epoch > latest_epoch:
                    latest_epoch = rec_epoch

    if today_tot <= 0:
        return None
    updated = format_utc(datetime.fromtimestamp(latest_epoch, tz=timezone.utc)) if latest_epoch is not None else captured_at
    return base_source_summary(
        "antigravity", source_updated_at=updated,
        today_total=today_tot, today_input=today_in, today_output=today_out, today_cached=today_cached,
    )


def _extract_assistant_message_usage(obj: dict) -> tuple[str | None, datetime | None, tuple[int, int, int, int]] | None:
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else None
    obj_type = obj.get("type") or (msg.get("role") if msg else None) or obj.get("role")
    usage = msg.get("usage") if (msg and isinstance(msg.get("usage"), dict)) else (
        obj["usage"] if obj_type in ("assistant", "model") and isinstance(obj.get("usage"), dict) else None
    )
    if usage is None:
        return None
    if obj_type not in (None, "assistant", "message", "model") and (msg is None or msg.get("role") not in (None, "assistant")):
        return None

    raw_in = nonneg_int(usage.get("input_tokens") if "input_tokens" in usage else usage.get("prompt_tokens"))
    cc = nonneg_int(usage.get("cache_creation_input_tokens") or usage.get("cache_creation_tokens"))
    has_anthropic_cache = "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage
    cr = nonneg_int(
        usage.get("cache_read_input_tokens")
        if "cache_read_input_tokens" in usage
        else usage.get("cached_input_tokens", usage.get("cached_tokens"))
    )
    out_tok = nonneg_int(usage.get("output_tokens") if "output_tokens" in usage else usage.get("completion_tokens"))
    raw_tot = nonneg_int(usage.get("total_tokens"))
    if raw_in is None and cc is None and cr is None and out_tok is None and raw_tot is None:
        return None

    in_v, cc_v, cr_v, out_v = raw_in or 0, cc or 0, cr or 0, out_tok or 0
    total_in = (in_v + cc_v + cr_v) if (
        has_anthropic_cache or cc_v > 0 or in_v < cr_v or (raw_tot is not None and cr_v > 0 and raw_tot >= in_v + cc_v + cr_v + out_v)
    ) else in_v
    tot_v = raw_tot if (raw_tot is not None and raw_tot >= total_in + out_v) else (total_in + out_v)

    msg_id = next(
        (cid.strip() for cid in (msg.get("id") if msg else None, obj.get("messageId"), obj.get("message_id"))
         if isinstance(cid, str) and cid.strip()),
        None,
    )
    rec_dt = parse_timestamp(
        obj.get("timestamp") or obj.get("createdAt") or obj.get("created_at") or (msg.get("created_at") if msg else None)
    )
    return msg_id, rec_dt, (total_in, cr_v, out_v, tot_v)


def _scan_assistant_project_dirs(
    bases: list[Path], *, day_start_ts: float, day_end_ts: float, use_mtime_prune: bool, deadline: float,
) -> tuple[int, int, int, int, float | None]:
    min_mtime = (day_start_ts - 60.0) if use_mtime_prune else None
    seen_inodes: set[tuple[int, int]] = set()
    records: dict[str | tuple[tuple[int, int], int], tuple[float, tuple[int, int, int, int]]] = {}

    for base in bases:
        if time.monotonic() >= deadline:
            break
        try:
            if not base.is_dir() or base.is_symlink():
                continue
            base_resolved = base.resolve(strict=True)
            projects_dir = base / "projects"
            if projects_dir.is_symlink() or not projects_dir.is_dir():
                continue
        except OSError:
            continue

        for file_mtime, inode, path in walk_jsonl_files(
            projects_dir, base_resolved=base_resolved, deadline=deadline, min_mtime=min_mtime, max_depth=4,
        ):
            if time.monotonic() >= deadline:
                break
            if inode in seen_inodes:
                continue
            seen_inodes.add(inode)
            for line_idx, line in enumerate(_read_lines(path, base_resolved)):
                if "usage" not in line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                parsed = _extract_assistant_message_usage(obj)
                if parsed is None:
                    continue
                msg_id, rec_dt, counts = parsed
                if rec_dt is not None:
                    rec_epoch = rec_dt.timestamp()
                elif use_mtime_prune:
                    rec_epoch = file_mtime
                else:
                    continue
                key: str | tuple[tuple[int, int], int] = msg_id if msg_id is not None else (inode, line_idx)
                prev = records.get(key)
                if prev is None or counts[3] >= prev[1][3]:
                    records[key] = (rec_epoch, counts)

    today_in = today_cached = today_out = today_tot = 0
    latest_epoch: float | None = None
    for rec_epoch, (in_v, cr_v, out_v, tot_v) in records.values():
        if day_start_ts <= rec_epoch < day_end_ts and tot_v > 0:
            today_in = min(today_in + in_v, MAX_COUNT)
            today_cached = min(today_cached + cr_v, MAX_COUNT)
            today_out = min(today_out + out_v, MAX_COUNT)
            today_tot = min(today_tot + tot_v, MAX_COUNT)
            if latest_epoch is None or rec_epoch > latest_epoch:
                latest_epoch = rec_epoch
    return today_in, today_cached, today_out, today_tot, latest_epoch


def probe_claude_local_usage(
    *, claude_dir: str | Path | None = None, state_dir: str | Path | None = None,
    rate_limits_path: str | Path | None = None, now=None, local_tz=None, time_budget: float = 0.12,
) -> dict | None:
    """Scan local Claude Code JSONL transcripts (deduped by message.id) and optional statusLine cache."""
    ctx = _day_context(now, local_tz)
    if ctx is None or time_budget <= 0:
        return None
    now_dt, captured_at, day_start_ts, day_end_ts = ctx
    deadline = time.monotonic() + float(time_budget)

    base = resolve_single_dir(claude_dir, "AGENT_MONITOR_CLAUDE_DIR", ".claude", ("CLAUDE_CONFIG_DIR",))
    today_in, today_cached, today_out, today_tot, latest_epoch = _scan_assistant_project_dirs(
        [base] if base is not None else [],
        day_start_ts=day_start_ts, day_end_ts=day_end_ts, use_mtime_prune=(now is None), deadline=deadline,
    )
    has_tokens = today_tot > 0
    rl_cache = None
    has_env_cache = bool(
        os.environ.get("AGENT_MONITOR_CLAUDE_RATE_LIMITS_PATH", "").strip()
        or "AGENT_MONITOR_STATE_DIR" in os.environ
    )
    if rate_limits_path is not None or state_dir is not None or claude_dir is None or has_env_cache:
        rl_cache = read_claude_rate_limits_cache(state_dir=state_dir, cache_path=rate_limits_path, now=now_dt)
    if rl_cache is None and not has_tokens:
        return None

    tok_dt = datetime.fromtimestamp(latest_epoch, tz=timezone.utc) if latest_epoch is not None else None
    cache_dt = parse_timestamp(rl_cache.get("source_updated_at")) if rl_cache else None
    updated = format_utc(max((d for d in (tok_dt, cache_dt) if d is not None), default=now_dt)) or captured_at
    if rl_cache is not None:
        return base_source_summary(
            "claude_code", quota_kind="rolling_windows", quota_state=rl_cache["quota_state"], source_updated_at=updated,
            w5_pct=rl_cache["window_5h_used_pct"], w5_reset=rl_cache["window_5h_reset_at"],
            w7_pct=rl_cache["window_7d_used_pct"], w7_reset=rl_cache["window_7d_reset_at"],
            today_total=today_tot if has_tokens else None, today_input=today_in if has_tokens else None,
            today_output=today_out if has_tokens else None, today_cached=today_cached if has_tokens else None,
            plan_label=rl_cache.get("plan_label"),
        )
    return base_source_summary(
        "claude_code", source_updated_at=updated,
        today_total=today_tot, today_input=today_in, today_output=today_out, today_cached=today_cached,
    )


def probe_kimi_local_usage(
    *, kimi_dir: str | Path | None = None, now=None, local_tz=None, time_budget: float = 0.12,
) -> dict | None:
    """Scan local Kimi Code sessions/**/wire.jsonl usage.record entries for today's tokens."""
    ctx = _day_context(now, local_tz)
    if ctx is None or time_budget <= 0:
        return None
    _, captured_at, day_start_ts, day_end_ts = ctx
    use_mtime_prune = now is None
    min_mtime = (day_start_ts - 60.0) if use_mtime_prune else None
    deadline = time.monotonic() + float(time_budget)

    base = resolve_single_dir(kimi_dir, "AGENT_MONITOR_KIMI_DIR", ".kimi-code", ("KIMI_CODE_HOME",))
    if base is None:
        return None
    try:
        if not base.is_dir() or base.is_symlink():
            return None
        base_resolved = base.resolve(strict=True)
        sessions_dir = base / "sessions"
        if sessions_dir.is_symlink() or not sessions_dir.is_dir():
            return None
    except OSError:
        return None

    seen_inodes: set[tuple[int, int]] = set()
    today_in = today_cached = today_out = today_tot = 0
    latest_epoch: float | None = None
    for file_mtime, inode, path in walk_jsonl_files(
        sessions_dir, base_resolved=base_resolved, deadline=deadline, min_mtime=min_mtime,
        max_depth=6, filename_filter=lambda name: name == "wire.jsonl",
    ):
        if time.monotonic() >= deadline:
            break
        if inode in seen_inodes:
            continue
        seen_inodes.add(inode)
        for line in _read_lines(path, base_resolved):
            if "usage.record" not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            body = obj.get("payload") if obj.get("type") != "usage.record" and isinstance(obj.get("payload"), dict) else obj
            usage = body.get("usage") if body.get("type") == "usage.record" else None
            if not isinstance(usage, dict):
                continue
            rec_dt = parse_timestamp(body.get("time") if "time" in body else obj.get("time", obj.get("timestamp")))
            rec_epoch = rec_dt.timestamp() if rec_dt is not None else (file_mtime if use_mtime_prune else None)
            if rec_epoch is None or not (day_start_ts <= rec_epoch < day_end_ts):
                continue
            in_other, in_cc = nonneg_int(usage.get("inputOther")), nonneg_int(usage.get("inputCacheCreation"))
            in_cr, out_tok = nonneg_int(usage.get("inputCacheRead")), nonneg_int(usage.get("output"))
            if in_other is None and in_cc is None and in_cr is None and out_tok is None:
                continue
            in_sum = (in_other or 0) + (in_cc or 0) + (in_cr or 0)
            cr_v, out_v = in_cr or 0, out_tok or 0
            tot_v = in_sum + out_v
            if tot_v <= 0:
                continue
            today_in = min(today_in + in_sum, MAX_COUNT)
            today_cached = min(today_cached + cr_v, MAX_COUNT)
            today_out = min(today_out + out_v, MAX_COUNT)
            today_tot = min(today_tot + tot_v, MAX_COUNT)
            if latest_epoch is None or rec_epoch > latest_epoch:
                latest_epoch = rec_epoch

    if today_tot <= 0:
        return None
    updated = format_utc(datetime.fromtimestamp(latest_epoch, tz=timezone.utc)) if latest_epoch is not None else captured_at
    return base_source_summary(
        "kimi_code", source_updated_at=updated,
        today_total=today_tot, today_input=today_in, today_output=today_out, today_cached=today_cached,
    )


def probe_qwen_local_usage(
    *, qwen_dir: str | Path | None = None, now=None, local_tz=None, time_budget: float = 0.12,
) -> dict | None:
    """Scan local Qwen Code ~/.qwen/projects/*/chats/*.jsonl usageMetadata for today's tokens."""
    ctx = _day_context(now, local_tz)
    if ctx is None or time_budget <= 0:
        return None
    _, captured_at, day_start_ts, day_end_ts = ctx
    use_mtime_prune = now is None
    min_mtime = (day_start_ts - 60.0) if use_mtime_prune else None
    deadline = time.monotonic() + float(time_budget)

    base = resolve_single_dir(qwen_dir, "AGENT_MONITOR_QWEN_DIR", ".qwen", ("QWEN_RUNTIME_DIR", "QWEN_HOME"))
    if base is None:
        return None
    try:
        if not base.is_dir() or base.is_symlink():
            return None
        base_resolved = base.resolve(strict=True)
        projects_dir = base / "projects"
        if projects_dir.is_symlink() or not projects_dir.is_dir():
            return None
    except OSError:
        return None

    seen_inodes: set[tuple[int, int]] = set()
    records: dict[str | tuple[tuple[int, int], int], tuple[float, tuple[int, int, int, int]]] = {}
    for file_mtime, inode, path in walk_jsonl_files(
        projects_dir, base_resolved=base_resolved, deadline=deadline, min_mtime=min_mtime, max_depth=4,
    ):
        if time.monotonic() >= deadline:
            break
        if inode in seen_inodes:
            continue
        seen_inodes.add(inode)
        for line_idx, line in enumerate(_read_lines(path, base_resolved)):
            if "usageMetadata" not in line and "usage_metadata" not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else None
            resp = obj.get("response") if isinstance(obj.get("response"), dict) else None
            meta = obj.get("usageMetadata") or obj.get("usage_metadata") or (
                msg.get("usageMetadata") if msg else None
            ) or (resp.get("usageMetadata") if resp else None)
            if not isinstance(meta, dict):
                continue
            rec_dt = parse_timestamp(
                obj.get("timestamp") or obj.get("createdAt") or obj.get("created_at")
                or obj.get("time") or (msg.get("timestamp") if msg else None)
            )
            rec_epoch = rec_dt.timestamp() if rec_dt is not None else (file_mtime if use_mtime_prune else None)
            if rec_epoch is None:
                continue
            prompt = nonneg_int(meta.get("promptTokenCount") if "promptTokenCount" in meta else meta.get("input_tokens"))
            cands = nonneg_int(meta.get("candidatesTokenCount") if "candidatesTokenCount" in meta else meta.get("output_tokens"))
            thoughts = nonneg_int(meta.get("thoughtsTokenCount")) or 0
            cached = nonneg_int(meta.get("cachedContentTokenCount") if "cachedContentTokenCount" in meta else meta.get("cached_tokens"))
            raw_tot = nonneg_int(meta.get("totalTokenCount") if "totalTokenCount" in meta else meta.get("total_tokens"))
            if prompt is None and cands is None and raw_tot is None:
                continue
            cr_v = cached or 0
            in_v = (prompt or 0) + (cr_v if (prompt or 0) < cr_v else 0)
            out_v = (cands or 0) + (thoughts if raw_tot is None else 0)
            tot_v = raw_tot if (raw_tot is not None and raw_tot >= in_v + (cands or 0)) else (in_v + out_v)
            msg_id = next(
                (cid.strip() for cid in (obj.get("uuid"), obj.get("id"), obj.get("messageId"), msg.get("id") if msg else None)
                 if isinstance(cid, str) and cid.strip()), None,
            )
            key: str | tuple[tuple[int, int], int] = msg_id if msg_id is not None else (inode, line_idx)
            prev = records.get(key)
            if prev is None or tot_v >= prev[1][3]:
                records[key] = (rec_epoch, (in_v, cr_v, out_v, tot_v))

    today_in = today_cached = today_out = today_tot = 0
    latest_epoch: float | None = None
    for rec_epoch, (in_v, cr_v, out_v, tot_v) in records.values():
        if day_start_ts <= rec_epoch < day_end_ts and tot_v > 0:
            today_in = min(today_in + in_v, MAX_COUNT)
            today_cached = min(today_cached + cr_v, MAX_COUNT)
            today_out = min(today_out + out_v, MAX_COUNT)
            today_tot = min(today_tot + tot_v, MAX_COUNT)
            latest_epoch = max(latest_epoch or rec_epoch, rec_epoch)
    if today_tot <= 0:
        return None
    updated = format_utc(datetime.fromtimestamp(latest_epoch, tz=timezone.utc)) if latest_epoch is not None else captured_at
    return base_source_summary(
        "qwen_code", source_updated_at=updated,
        today_total=today_tot, today_input=today_in, today_output=today_out, today_cached=today_cached,
    )


def probe_qoder_local_usage(
    *, qoder_dir: str | Path | list[str | Path] | tuple[str | Path, ...] | None = None,
    now=None, local_tz=None, time_budget: float = 0.12,
) -> dict | None:
    """Scan local Qoder (~/.qoder and ~/.qoder-cn) JSONL transcripts (deduped by message.id)."""
    ctx = _day_context(now, local_tz)
    if ctx is None or time_budget <= 0:
        return None
    _, captured_at, day_start_ts, day_end_ts = ctx
    deadline = time.monotonic() + float(time_budget)

    if isinstance(qoder_dir, (list, tuple)):
        bases = [Path(str(p).strip()).expanduser() for p in qoder_dir if str(p).strip()]
    elif qoder_dir is not None or "AGENT_MONITOR_QODER_DIR" in os.environ:
        single = resolve_single_dir(qoder_dir, "AGENT_MONITOR_QODER_DIR", ".qoder")
        bases = [single] if single is not None else []
    else:
        env_dirs = [
            Path(val).expanduser() for key in ("QODER_CONFIG_DIR", "QODERCN_CONFIG_DIR", "QODER_HOME")
            if (val := os.environ.get(key, "").strip())
        ]
        home = Path.home()
        bases = list(dict.fromkeys([*env_dirs, home / ".qoder", home / ".qoder-cn"]))

    today_in, today_cached, today_out, today_tot, latest_epoch = _scan_assistant_project_dirs(
        bases, day_start_ts=day_start_ts, day_end_ts=day_end_ts, use_mtime_prune=(now is None), deadline=deadline,
    )
    if today_tot <= 0:
        return None
    updated = format_utc(datetime.fromtimestamp(latest_epoch, tz=timezone.utc)) if latest_epoch is not None else captured_at
    return base_source_summary(
        "qoder", source_updated_at=updated,
        today_total=today_tot, today_input=today_in, today_output=today_out, today_cached=today_cached,
    )
