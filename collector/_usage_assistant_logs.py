"""Bounded JSONL reads and deduplicated assistant-message usage for Claude and Qoder."""
from datetime import datetime
import json
from pathlib import Path
import time

from collector.claude_statusline_bridge import parse_timestamp
from collector.usage_probe_common import MAX_COUNT, MAX_JSONL_READ_BYTES, nonneg_int, read_jsonl_tail_raw, walk_jsonl_files


def _read_lines(path: Path, base_resolved: Path) -> list[str] | None:
    res = read_jsonl_tail_raw(path, base_resolved, MAX_JSONL_READ_BYTES)
    if res is None:
        return []
    return None if res[1] else res[0]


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
            lines = _read_lines(path, base_resolved)
            if lines is None:
                return 0, 0, 0, 0, None
            for line_idx, line in enumerate(lines):
                if time.monotonic() >= deadline:
                    return 0, 0, 0, 0, None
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
    if time.monotonic() >= deadline:
        return 0, 0, 0, 0, None
    return today_in, today_cached, today_out, today_tot, latest_epoch
