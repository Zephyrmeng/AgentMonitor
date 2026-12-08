"""Opt-in read-only Codex `app-server` stdio JSON-RPC `account/rateLimits/read` probe.

Falls back to `None` quietly on missing binary, timeout, or RPC failure so local rollout JSONL
windows and token totals are never overwritten with error states.
"""
from __future__ import annotations

from datetime import datetime, timezone
import inspect
import json
import math
import os
from pathlib import Path
import queue
import subprocess
import threading
import time

from collector.claude_statusline_bridge import format_utc, normalize_pct, parse_timestamp
from collector.usage_probe_common import (
    build_augmented_cli_path,
    find_cli_binary,
    format_plan_label,
    nonneg_number,
)

MAX_CODEX_RPC_TIMEOUT_S = 6.0
_MAX_RPC_LINE_BYTES = 131072
_MAX_RPC_FRAMES = 64
_MINUTE_CUTOFF_5H_VS_7D = 1440.0


def _extract_slot_Duration_mins(slot: dict) -> float | None:
    for key, scale in (
        ("windowDurationMins", 1.0),
        ("window_duration_mins", 1.0),
        ("windowMinutes", 1.0),
        ("window_minutes", 1.0),
        ("windowDurationSecs", 1.0 / 60.0),
        ("window_duration_secs", 1.0 / 60.0),
        ("windowSeconds", 1.0 / 60.0),
        ("window_seconds", 1.0 / 60.0),
    ):
        raw = slot.get(key)
        if not isinstance(raw, bool) and isinstance(raw, (int, float)) and math.isfinite(raw) and raw > 0:
            return float(raw) * scale
    return None


def _parse_rpc_window_slot(slot: object) -> tuple[int | float | None, datetime | None, float | None]:
    if not isinstance(slot, dict):
        return None, None, None
    pct = normalize_pct(slot.get("usedPercent", slot.get("used_percent", slot.get("used_pct"))))
    if pct is None:
        rem = slot.get("remainingPercent", slot.get("remaining_percent", slot.get("remaining_pct")))
        if not isinstance(rem, bool) and isinstance(rem, (int, float)) and math.isfinite(rem):
            pct = normalize_pct(max(0.0, 100.0 - float(rem)))
    reset_dt = parse_timestamp(slot.get("resetsAt", slot.get("resets_at", slot.get("reset_at"))))
    return pct, reset_dt, _extract_slot_Duration_mins(slot)


def _extract_rpc_credits(raw_credits: object) -> int | float | None:
    if not isinstance(raw_credits, dict) or raw_credits.get("unlimited") is True:
        return None
    bal = nonneg_number(raw_credits.get("balance", raw_credits.get("remaining")))
    has_flag = raw_credits.get("hasCredits", raw_credits.get("has_credits"))
    if bal is None or (has_flag is False and float(bal) <= 0.0):
        return None
    return bal


def _select_rate_limits_dict(result: dict) -> dict | None:
    by_id = result.get("rateLimitsByLimitId") or result.get("rate_limits_by_limit_id")
    if isinstance(by_id, dict):
        if isinstance(by_id.get("codex"), dict):
            return by_id["codex"]
        first_dict = next((v for v in by_id.values() if isinstance(v, dict)), None)
        if first_dict is not None and not isinstance(result.get("rateLimits") or result.get("rate_limits"), dict):
            return first_dict
    direct = result.get("rateLimits") or result.get("rate_limits")
    if isinstance(direct, dict):
        return direct
    if any(k in result for k in ("primary", "secondary", "credits")):
        return result
    return None


def parse_codex_app_server_rate_limits(result: dict, *, now=None) -> dict | None:
    """Parse `account/rateLimits/read` JSON-RPC result into a V1 quota overlay with expiry zeroing."""
    if not isinstance(result, dict):
        return None
    rl = _select_rate_limits_dict(result)
    if not isinstance(rl, dict):
        return None
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        return None

    w5_pct = w5_reset_dt = w7_pct = w7_reset_dt = None
    for slot_name in ("primary", "secondary"):
        pct, reset_dt, mins = _parse_rpc_window_slot(rl.get(slot_name))
        if pct is None and reset_dt is None:
            continue
        target = ("5h" if mins <= _MINUTE_CUTOFF_5H_VS_7D else "7d") if mins is not None else (
            "5h" if slot_name == "primary" else "7d"
        )
        if target == "5h" and w5_pct is None and w5_reset_dt is None:
            w5_pct, w5_reset_dt = pct, reset_dt
        elif target == "7d" and w7_pct is None and w7_reset_dt is None:
            w7_pct, w7_reset_dt = pct, reset_dt

    credits_rem = _extract_rpc_credits(rl.get("credits") if "credits" in rl else result.get("credits"))
    plan_label = format_plan_label(
        rl.get("planType") or rl.get("plan_type") or result.get("planType") or result.get("plan_type")
    )
    has_windows = any(x is not None for x in (w5_pct, w5_reset_dt, w7_pct, w7_reset_dt))
    if not has_windows and credits_rem is None:
        return None

    w5_reset = w7_reset = None
    w5_exp = w7_exp = False
    if has_windows:
        if w5_reset_dt is not None and w5_reset_dt <= now_dt:
            w5_pct, w5_reset, w5_exp = 0.0, None, True
        else:
            w5_reset = format_utc(w5_reset_dt)
        if w7_reset_dt is not None and w7_reset_dt <= now_dt:
            w7_pct, w7_reset, w7_exp = 0.0, None, True
        else:
            w7_reset = format_utc(w7_reset_dt)

    overlay: dict = {
        "quota_kind": "rolling_windows" if has_windows else "balance_only",
        "quota_state": "window_reset" if (has_windows and (w5_exp or w7_exp)) else "fresh",
        "source_updated_at": format_utc(now_dt),
        "window_5h_used_pct": w5_pct,
        "window_5h_reset_at": w5_reset,
        "window_7d_used_pct": w7_pct,
        "window_7d_reset_at": w7_reset,
    }
    if plan_label is not None:
        overlay["plan_label"] = plan_label
    if credits_rem is not None:
        overlay["credits_remaining"] = credits_rem
        overlay["credits_unit"] = "Credits"
    return overlay


def _terminate_process_safely(proc: subprocess.Popen) -> None:
    if proc.stdin is not None:
        try:
            proc.stdin.close()
        except Exception:
            pass
    if proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=0.25)
            except Exception:
                pass
    if proc.stdout is not None:
        try:
            proc.stdout.close()
        except Exception:
            pass


def default_codex_rpc_runner(
    codex_bin: str,
    *,
    timeout: float = MAX_CODEX_RPC_TIMEOUT_S,
    codex_dir=None,
) -> dict | None:
    """Query `codex app-server` over stdio JSON-RPC 2.0 with strict <=6s budget and zero orphan processes."""
    bounded = min(MAX_CODEX_RPC_TIMEOUT_S, max(0.1, float(timeout)))
    deadline = time.monotonic() + bounded
    env = dict(os.environ)
    env["PATH"] = build_augmented_cli_path(extra_dirs=[Path(codex_bin).parent])
    if codex_dir is not None and str(codex_dir).strip():
        env["CODEX_HOME"] = str(Path(str(codex_dir).strip()).expanduser())

    proc = subprocess.Popen(
        [codex_bin, "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        shell=False,
        env=env,
    )
    msg_queue: queue.Queue[dict | None] = queue.Queue()

    def _reader() -> None:
        out = proc.stdout
        if out is None:
            msg_queue.put(None)
            return
        frames = 0
        try:
            while frames < _MAX_RPC_FRAMES:
                raw_line = out.readline(_MAX_RPC_LINE_BYTES + 1)
                if not raw_line:
                    break
                if len(raw_line) > _MAX_RPC_LINE_BYTES:
                    continue
                frames += 1
                try:
                    parsed = json.loads(raw_line.decode("utf-8", errors="ignore"))
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    msg_queue.put(parsed)
        except Exception:
            pass
        finally:
            msg_queue.put(None)

    threading.Thread(target=_reader, name="am-codex-rpc-reader", daemon=True).start()

    def _wait_for_id(target_id: int) -> dict | None:
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return None
            try:
                item = msg_queue.get(timeout=rem)
            except queue.Empty:
                return None
            if item is None:
                return None
            if item.get("id") == target_id:
                return item

    try:
        if proc.stdin is None:
            return None
        init_req = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "agent-monitor", "version": "1.2.0"}, "capabilities": {}},
        }) + "\n"
        proc.stdin.write(init_req.encode("utf-8"))
        proc.stdin.flush()

        init_resp = _wait_for_id(1)
        if init_resp is None or "error" in init_resp:
            return None

        batch_cmds = (
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}}) + "\n"
        )
        proc.stdin.write(batch_cmds.encode("utf-8"))
        proc.stdin.flush()

        rl_resp = _wait_for_id(2)
        if rl_resp is None or "error" in rl_resp:
            return None
        result = rl_resp.get("result")
        return result if isinstance(result, dict) else None
    finally:
        _terminate_process_safely(proc)


def probe_codex_online_quota(
    *,
    codex_dir=None,
    now=None,
    which_resolver=find_cli_binary,
    rpc_runner=default_codex_rpc_runner,
    rpc_timeout: float = MAX_CODEX_RPC_TIMEOUT_S,
) -> dict | None:
    """Opt-in Codex `app-server` quota probe; returns None quietly on any error to keep local JSONL data."""
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        return None
    codex_bin = which_resolver("codex") if callable(which_resolver) else None
    if not isinstance(codex_bin, str) or not codex_bin.strip():
        return None
    bounded = min(MAX_CODEX_RPC_TIMEOUT_S, max(0.1, float(rpc_timeout)))
    try:
        params = inspect.signature(rpc_runner).parameters
        accepts_dir = "codex_dir" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        result = (
            rpc_runner(codex_bin.strip(), timeout=bounded, codex_dir=codex_dir)
            if accepts_dir
            else rpc_runner(codex_bin.strip(), timeout=bounded)
        )
    except Exception:
        return None
    if not isinstance(result, dict):
        return None
    return parse_codex_app_server_rate_limits(result, now=now_dt)
