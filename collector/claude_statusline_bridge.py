"""Read-only cache helpers and optional chain-wrap bridge for Claude Code statusLine rate_limits."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import subprocess
import sys

from collector.redactor import sanitize_display_text

CLAUDE_RATE_LIMITS_FILENAME = "claude_rate_limits.json"
_BRIDGE_MARKERS = ("collector.claude_statusline_bridge", "claude_statusline_bridge.py", "--claude-statusline-bridge")
_MAX_STDIN_BYTES = 262144
_MAX_CACHE_BYTES = 65536
_ISO_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$")
_DEFAULT_STATE_REL_DIRS = (
    "Library/Application Support/AgentMonitor",
    "Library/Application Support/AgentMonitor-P0",
)


def parse_timestamp(value) -> datetime | None:
    """Parse Unix epoch (s/ms/us/ns) or ISO-8601 string into timezone-aware datetime (Python 3.10+)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        ts = float(value)
        if not math.isfinite(ts):
            return None
        abs_ts = abs(ts)
        if abs_ts > 1e17:
            ts /= 1e9
        elif abs_ts > 1e14:
            ts /= 1e6
        elif abs_ts > 1e11:
            ts /= 1e3
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.isdigit():
            return parse_timestamp(int(text))
        if not _ISO_TS_RE.fullmatch(text):
            return None
        norm = re.sub(
            r"\.(\d+)",
            lambda m: "." + m.group(1)[:6].ljust(6, "0"),
            text[:-1] + "+00:00" if text.endswith("Z") else text,
        )
        try:
            dt = datetime.fromisoformat(norm)
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def format_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    utc = dt.astimezone(timezone.utc).replace(microsecond=0)
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ") if 1 <= utc.year <= 9999 else None


def normalize_pct(value) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    if not math.isfinite(val) or val < 0.0:
        return None
    rounded = round(min(100.0, val), 2)
    return int(rounded) if rounded.is_integer() else rounded


def resolve_claude_rate_limits_dirs(state_dir: str | Path | None = None) -> list[Path]:
    """Resolve candidate AgentMonitor state directories for claude_rate_limits.json."""
    if state_dir is not None:
        raw = str(state_dir).strip()
        return [Path(raw).expanduser()] if raw else []
    if "AGENT_MONITOR_STATE_DIR" in os.environ:
        raw = os.environ["AGENT_MONITOR_STATE_DIR"].strip()
        return [Path(raw).expanduser()] if raw else []
    candidates: list[Path] = []
    data_env = os.environ.get("AGENT_MONITOR_DATA_DIR", "").strip()
    if data_env:
        candidates.append(Path(data_env).expanduser())
    home = Path.home()
    for rel in _DEFAULT_STATE_REL_DIRS:
        cand = home / rel
        if cand not in candidates:
            candidates.append(cand)
    return candidates


def _extract_slot(raw_slot) -> dict | None:
    if not isinstance(raw_slot, dict):
        return None
    pct = None
    for key in ("used_percentage", "used_percent", "used_pct", "percentage"):
        pct = normalize_pct(raw_slot.get(key))
        if pct is not None:
            break
    reset_dt = parse_timestamp(raw_slot.get("resets_at", raw_slot.get("reset_at")))
    reset_iso = format_utc(reset_dt)
    if pct is None and reset_iso is None:
        return None
    return {"used_percentage": pct, "resets_at": reset_iso}


def extract_claude_rate_limits(payload: object, *, now=None) -> dict | None:
    """Extract allowlisted rate_limits fields from Claude statusLine stdin JSON without private metadata."""
    if not isinstance(payload, dict):
        return None
    raw_rl = payload.get("rate_limits") if isinstance(payload.get("rate_limits"), dict) else payload
    five_hour = _extract_slot(raw_rl.get("five_hour") or raw_rl.get("5h") or raw_rl.get("primary"))
    seven_day = _extract_slot(raw_rl.get("seven_day") or raw_rl.get("7d") or raw_rl.get("secondary"))
    if five_hour is None and seven_day is None:
        return None

    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    captured_iso = (
        format_utc(parse_timestamp(payload.get("captured_at") or payload.get("updated_at")))
        or format_utc(now_dt)
    )
    if captured_iso is None:
        return None

    raw_plan = (
        raw_rl.get("plan_type")
        or raw_rl.get("plan")
        or raw_rl.get("plan_label")
        or payload.get("plan_type")
        or payload.get("plan_label")
    )
    plan_label = sanitize_display_text(raw_plan, max_len=64) if isinstance(raw_plan, str) else None
    record: dict = {
        "captured_at": captured_iso,
        "rate_limits": {
            "five_hour": five_hour,
            "seven_day": seven_day,
        },
    }
    if plan_label:
        record["plan_label"] = plan_label
    return record


def write_claude_rate_limits_cache(
    state_dir: str | Path,
    payload: object,
    *,
    now=None,
) -> Path | None:
    """Atomically write allowlisted Claude rate_limits cache (0600, O_NOFOLLOW) inside state_dir."""
    record = extract_claude_rate_limits(payload, now=now)
    if record is None:
        return None
    base = Path(state_dir).expanduser()
    try:
        if base.exists():
            if base.is_symlink() or not base.is_dir():
                return None
        else:
            base.mkdir(parents=True, mode=0o700, exist_ok=True)
        if base.is_symlink():
            return None
        base_resolved = base.resolve(strict=True)
        target = base_resolved / CLAUDE_RATE_LIMITS_FILENAME
        if target.is_symlink():
            return None
        tmp_path = base_resolved / f".{CLAUDE_RATE_LIMITS_FILENAME}.{secrets.token_hex(6)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp_path, flags, 0o600)
    except OSError:
        return None

    try:
        data = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        if target.is_symlink():
            tmp_path.unlink(missing_ok=True)
            return None
        os.replace(tmp_path, target)
        return target
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def _read_cache_file(path: Path, base_resolved: Path) -> dict | None:
    try:
        if path.is_symlink():
            return None
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(base_resolved):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(resolved, flags)
    except (OSError, ValueError):
        return None
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not (0 < st.st_size <= _MAX_CACHE_BYTES):
            return None
        mtime_dt = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(_MAX_CACHE_BYTES + 1)
    except OSError:
        return None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > _MAX_CACHE_BYTES:
        return None
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    if "captured_at" not in obj and "updated_at" not in obj:
        obj = {**obj, "captured_at": format_utc(mtime_dt)}
    return obj


def _normalize_window_with_expiry(
    slot: dict | None,
    now_dt: datetime,
) -> tuple[int | float | None, str | None, bool]:
    if not isinstance(slot, dict):
        return None, None, False
    pct = None
    for key in ("used_percentage", "used_percent", "used_pct", "percentage"):
        pct = normalize_pct(slot.get(key))
        if pct is not None:
            break
    reset_dt = parse_timestamp(slot.get("resets_at", slot.get("reset_at")))
    if pct is None and reset_dt is None:
        return None, None, False
    if reset_dt is not None and reset_dt <= now_dt:
        return 0.0, None, True
    return pct, format_utc(reset_dt), False


def read_claude_rate_limits_cache(
    state_dir: str | Path | None = None,
    *,
    cache_path: str | Path | None = None,
    now=None,
) -> dict | None:
    """Read optional local Claude statusLine rate_limits cache and zero out expired windows."""
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        return None

    eff_cache_path = cache_path
    if eff_cache_path is None:
        env_cache = os.environ.get("AGENT_MONITOR_CLAUDE_RATE_LIMITS_PATH", "").strip()
        if env_cache:
            eff_cache_path = env_cache

    raw_obj: dict | None = None
    if eff_cache_path is not None:
        cand = Path(eff_cache_path).expanduser()
        parent = cand.parent
        try:
            if not parent.is_symlink() and parent.is_dir():
                raw_obj = _read_cache_file(cand, parent.resolve(strict=True))
        except OSError:
            raw_obj = None
    else:
        best_dt: datetime | None = None
        for cand_dir in resolve_claude_rate_limits_dirs(state_dir):
            try:
                if cand_dir.is_symlink() or not cand_dir.is_dir():
                    continue
                base_res = cand_dir.resolve(strict=True)
            except OSError:
                continue
            loaded = _read_cache_file(base_res / CLAUDE_RATE_LIMITS_FILENAME, base_res)
            if loaded is None:
                continue
            ts = parse_timestamp(loaded.get("captured_at") or loaded.get("updated_at"))
            if raw_obj is None or (ts is not None and (best_dt is None or ts > best_dt)):
                raw_obj = loaded
                best_dt = ts

    if raw_obj is None:
        return None
    extracted = extract_claude_rate_limits(raw_obj, now=now_dt)
    if extracted is None:
        return None

    rl = extracted["rate_limits"]
    w5_pct, w5_reset, w5_expired = _normalize_window_with_expiry(rl.get("five_hour"), now_dt)
    w7_pct, w7_reset, w7_expired = _normalize_window_with_expiry(rl.get("seven_day"), now_dt)
    if w5_pct is None and w5_reset is None and w7_pct is None and w7_reset is None:
        return None

    return {
        "window_5h_used_pct": w5_pct,
        "window_5h_reset_at": w5_reset,
        "window_7d_used_pct": w7_pct,
        "window_7d_reset_at": w7_reset,
        "quota_state": "window_reset" if (w5_expired or w7_expired) else "fresh",
        "source_updated_at": extracted["captured_at"],
        "plan_label": extracted.get("plan_label"),
    }


def build_statusline_bridge_command(
    python_executable: str | Path,
    repo_root: str | Path,
    state_dir: str | Path,
    *,
    delegate_command: str | None = None,
) -> str:
    """Build a shell-quoted statusLine command that caches rate_limits and optionally chains delegate."""
    script = Path(repo_root) / "collector" / "claude_statusline_bridge.py"
    parts = [str(python_executable), "-IB", str(script), "--state-dir", str(state_dir)]
    if isinstance(delegate_command, str) and delegate_command.strip():
        parts.extend(["--delegate-cmd", delegate_command.strip()])
    return " ".join(shlex.quote(part) for part in parts)


def plan_claude_statusline_wrap(
    settings: dict,
    *,
    python_executable: str | Path,
    repo_root: str | Path,
    state_dir: str | Path,
) -> dict:
    """Pure in-memory helper returning a new settings dict with chain-wrapped statusLine (never touches disk)."""
    if not isinstance(settings, dict):
        raise ValueError("Expected settings dict")
    updated = json.loads(json.dumps(settings))
    existing = updated.get("statusLine")
    delegate: str | None = None
    padding = None
    if isinstance(existing, dict):
        cmd = existing.get("command")
        padding = existing.get("padding")
        if isinstance(cmd, str) and cmd.strip():
            if any(m in cmd for m in _BRIDGE_MARKERS):
                try:
                    tokens = shlex.split(cmd)
                    if "--delegate-cmd" in tokens:
                        idx = tokens.index("--delegate-cmd")
                        if idx + 1 < len(tokens):
                            delegate = tokens[idx + 1]
                except ValueError:
                    delegate = None
            else:
                delegate = cmd.strip()
    new_cmd = build_statusline_bridge_command(
        python_executable, repo_root, state_dir, delegate_command=delegate,
    )
    status_obj: dict = {"type": "command", "command": new_cmd}
    if type(padding) is int:
        status_obj["padding"] = padding
    updated["statusLine"] = status_obj
    return updated


def plan_claude_statusline_unwrap(settings: dict) -> dict:
    """Pure in-memory helper restoring original statusLine command if wrapped by AgentMonitor."""
    if not isinstance(settings, dict):
        raise ValueError("Expected settings dict")
    updated = json.loads(json.dumps(settings))
    existing = updated.get("statusLine")
    if not isinstance(existing, dict):
        return updated
    cmd = existing.get("command")
    if not isinstance(cmd, str) or not any(m in cmd for m in _BRIDGE_MARKERS):
        return updated
    delegate: str | None = None
    try:
        tokens = shlex.split(cmd)
        if "--delegate-cmd" in tokens:
            idx = tokens.index("--delegate-cmd")
            if idx + 1 < len(tokens):
                delegate = tokens[idx + 1]
    except ValueError:
        delegate = None
    if delegate:
        restored: dict = {"type": "command", "command": delegate}
        if type(existing.get("padding")) is int:
            restored["padding"] = existing["padding"]
        updated["statusLine"] = restored
    else:
        updated.pop("statusLine", None)
    return updated


def run_chained_statusline(
    stdin_bytes: bytes,
    *,
    state_dir: str | Path | None = None,
    delegate_command: str | None = None,
    timeout: float = 2.0,
) -> tuple[int, bytes]:
    """Cache rate_limits from stdin_bytes best-effort, then forward stdin to optional delegate command."""
    bounded = stdin_bytes[:_MAX_STDIN_BYTES]
    try:
        payload = json.loads(bounded.decode("utf-8", errors="ignore"))
        target_dirs = resolve_claude_rate_limits_dirs(state_dir)
        if target_dirs and isinstance(payload, dict):
            write_claude_rate_limits_cache(target_dirs[0], payload)
    except Exception:
        pass

    if not isinstance(delegate_command, str) or not delegate_command.strip():
        return 0, b""
    try:
        proc = subprocess.run(
            delegate_command,
            input=stdin_bytes,
            shell=True,
            capture_output=True,
            timeout=max(0.1, float(timeout)),
            check=False,
        )
        return proc.returncode, proc.stdout
    except Exception:
        return 0, b""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--delegate-cmd", default=None)
    parser.add_argument("--timeout", type=float, default=2.0)
    args = parser.parse_args(argv)
    try:
        raw_in = sys.stdin.buffer.read(_MAX_STDIN_BYTES + 1)
    except Exception:
        raw_in = b""
    rc, out = run_chained_statusline(
        raw_in,
        state_dir=args.state_dir,
        delegate_command=args.delegate_cmd,
        timeout=args.timeout,
    )
    if out:
        try:
            sys.stdout.buffer.write(out)
            sys.stdout.buffer.flush()
        except Exception:
            pass
    return 0 if rc == 0 else rc


if __name__ == "__main__":
    raise SystemExit(main())
