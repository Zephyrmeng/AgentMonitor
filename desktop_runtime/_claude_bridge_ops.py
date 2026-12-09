"""Atomic Claude Code statusLine chain-wrap/unwrap helpers for desktop quota bridge."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

from platform_adapters.atomic_fs import atomic_write, timestamped_backup
from platform_adapters.locks import RoutingLock

from ._agent_hooks import HookConflict, digest, json_bytes, read_document, read_raw_file

_STATUSLINE_SCRIPT = Path(__file__).with_name("_statusline_script.py").resolve()
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_POSIX_STATEDIR_RE = re.compile(r"(?:^|\s)--state-dir\s+'")
_BRIDGE_MARKERS = (
    "collector.claude_statusline_bridge",
    "claude_statusline_bridge.py",
    "_statusline_script.py",
    "--claude-statusline-bridge",
)


def _is_bridge_cmd(cmd: object) -> bool:
    return isinstance(cmd, str) and any(marker in cmd for marker in _BRIDGE_MARKERS)


def _split_windows_cmdline(cmd: str) -> list[str]:
    """Exact inverse of subprocess.list2cmdline following MSVC C runtime argv rules."""
    args: list[str] = []
    i, n = 0, len(cmd)
    while i < n:
        while i < n and cmd[i] in (" ", "\t"):
            i += 1
        if i >= n:
            break
        buf: list[str] = []
        in_quotes = False
        while i < n:
            ch = cmd[i]
            if ch == "\\":
                bs = 0
                while i < n and cmd[i] == "\\":
                    bs += 1
                    i += 1
                if i < n and cmd[i] == '"':
                    buf.append("\\" * (bs // 2))
                    if bs % 2 == 0:
                        in_quotes = not in_quotes
                    else:
                        buf.append('"')
                    i += 1
                else:
                    buf.append("\\" * bs)
            elif ch == '"':
                in_quotes = not in_quotes
                i += 1
            elif not in_quotes and ch in (" ", "\t"):
                break
            else:
                buf.append(ch)
                i += 1
        if in_quotes:
            raise ValueError("No closing quotation")
        args.append("".join(buf))
    return args


def _split_cmd_tokens(cmd: str) -> list[str]:
    if os.name == "nt":
        if cmd.lstrip().startswith("'") or _POSIX_STATEDIR_RE.search(cmd):
            return shlex.split(cmd, posix=True)
        return _split_windows_cmdline(cmd)
    return shlex.split(cmd, posix=True)


def _format_cmd_tokens(parts: list[str]) -> str:
    return subprocess.list2cmdline(parts) if os.name == "nt" else " ".join(shlex.quote(p) for p in parts)


def _resolve_state_str(state_dir: str | Path) -> str:
    raw = str(state_dir)
    if os.name == "nt" and os.sep != "\\" and _WIN_DRIVE_RE.match(raw):
        return raw.replace("/", "\\").rstrip("\\")
    try:
        return str(Path(state_dir).resolve())
    except OSError:
        return raw


def _norm_win_path(text: str) -> str:
    return text.replace("/", "\\").rstrip("\\").lower()


def _extract_bridge_args(cmd: str) -> tuple[str | None, str | None]:
    """Return (recorded_state_dir, delegate_cmd) parsed from a wrapped statusLine command."""
    try:
        tokens = _split_cmd_tokens(cmd)
    except ValueError:
        return None, None
    if "--state-dir" not in tokens:
        return None, None
    pos = tokens.index("--state-dir")
    prefix, args = tokens[:pos], tokens[pos + 1:]
    if not prefix or len(args) not in (1, 3) or (len(args) == 3 and args[1] != "--delegate-cmd"):
        return None, None
    exe = prefix[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    is_python = exe in {"python", "python3", "py"} or exe.startswith(("python3.", "python2."))
    script = prefix[-1].replace("\\", "/")
    frozen = exe in {"agentmonitor", "agent-monitor-hook"} and prefix[1:] == ["--claude-statusline-bridge"]
    source = (is_python and prefix[1:-1] == ["-IB"] and script.endswith(("/desktop_runtime/_statusline_script.py",
                                                                         "/collector/claude_statusline_bridge.py")))
    module = is_python and prefix[1:] in (["-m", "collector.claude_statusline_bridge"],
                                          ["-IB", "-m", "collector.claude_statusline_bridge"])
    if not args[0] or not (frozen or source or module):
        return None, None
    return args[0], args[2] if len(args) == 3 else None


def _bridge_owned_by_instance(cmd: str, state_dir: Path) -> bool:
    if not _is_bridge_cmd(cmd):
        return False
    rec_state, _ = _extract_bridge_args(cmd)
    if rec_state is None:
        return False
    if os.name == "nt":
        return _norm_win_path(_resolve_state_str(rec_state)) == _norm_win_path(_resolve_state_str(state_dir))
    try:
        return Path(rec_state).resolve() == Path(state_dir).resolve()
    except OSError:
        return rec_state == str(state_dir)


def is_claude_statusline_bridge_active(claude_settings_path: Path, state_dir: Path) -> bool:
    """Read-only inspection of whether Claude settings.json currently wraps this instance's bridge."""
    try:
        raw, doc = read_document(Path(claude_settings_path))
    except Exception:
        return False
    if raw is None or not isinstance(doc, dict):
        return False
    sl = doc.get("statusLine")
    cmd = sl.get("command") if isinstance(sl, dict) else None
    return isinstance(cmd, str) and _bridge_owned_by_instance(cmd, state_dir)


def _build_wrapped_doc(doc: dict, prefix_argv: list[str], state_dir: Path) -> dict:
    updated = json.loads(json.dumps(doc))
    existing = updated.get("statusLine")
    delegate: str | None = None
    padding = None
    if isinstance(existing, dict):
        cmd = existing.get("command")
        padding = existing.get("padding")
        if isinstance(cmd, str) and cmd.strip():
            if _is_bridge_cmd(cmd):
                _, delegate = _extract_bridge_args(cmd)
            else:
                delegate = cmd.strip()
    parts = [*prefix_argv, "--state-dir", _resolve_state_str(state_dir)]
    if delegate:
        parts.extend(["--delegate-cmd", delegate])
    status_obj: dict = {"type": "command", "command": _format_cmd_tokens(parts)}
    if type(padding) is int:
        status_obj["padding"] = padding
    updated["statusLine"] = status_obj
    return updated


def _plan_frozen_wrap(doc: dict, helper_executable: str | Path, state_dir: Path) -> dict:
    return _build_wrapped_doc(doc, [str(helper_executable), "--claude-statusline-bridge"], state_dir)


def _plan_source_wrap(doc: dict, python_exe: Path, state_dir: Path) -> dict:
    return _build_wrapped_doc(doc, [str(python_exe), "-IB", str(_STATUSLINE_SCRIPT)], state_dir)


def _plan_any_unwrap(doc: dict, state_dir: Path) -> dict:
    existing = doc.get("statusLine")
    cmd = existing.get("command") if isinstance(existing, dict) else None
    if not isinstance(cmd, str) or not _bridge_owned_by_instance(cmd, state_dir):
        return json.loads(json.dumps(doc))
    updated = json.loads(json.dumps(doc))
    _, delegate = _extract_bridge_args(cmd)
    if delegate:
        restored: dict = {"type": "command", "command": delegate}
        if type(existing.get("padding")) is int:
            restored["padding"] = existing["padding"]
        updated["statusLine"] = restored
    else:
        updated.pop("statusLine", None)
    return updated


def apply_claude_statusline_bridge(
    *,
    data_dir: Path,
    claude_settings_path: Path,
    claude_installed: bool,
    enabled: bool,
    frozen: bool | None = None,
    executable: str | Path | None = None,
) -> bool:
    """Atomically wrap or unwrap Claude Code statusLine with timestamped 0600 backup."""
    state_dir = Path(data_dir).resolve()
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = Path(claude_settings_path)
    is_frozen = getattr(sys, "frozen", False) if frozen is None else bool(frozen)
    exe_path = Path(executable or sys.executable)

    with RoutingLock(state_dir / "managed-hooks.lock"):
        raw, doc = read_document(target)
        if not isinstance(doc, dict):
            raise HookConflict("Claude Code settings.json is not a JSON object.")
        if enabled:
            if not claude_installed and raw is None:
                raise FileNotFoundError("Claude Code is not installed.")
            existing_sl = doc.get("statusLine")
            existing_cmd = existing_sl.get("command") if isinstance(existing_sl, dict) else None
            if isinstance(existing_cmd, str) and _is_bridge_cmd(existing_cmd) and not _bridge_owned_by_instance(existing_cmd, state_dir):
                raise HookConflict("Claude statusLine is already managed by another AgentMonitor instance.")
            if is_frozen:
                is_win = os.name == "nt" or sys.platform == "win32"
                helper_cand = exe_path.with_name("agent-monitor-hook.exe" if is_win else "agent-monitor-hook")
                helper_bin = helper_cand if helper_cand.is_file() else exe_path
                planned = _plan_frozen_wrap(doc, helper_bin, state_dir)
            else:
                planned = _plan_source_wrap(doc, exe_path, state_dir)
        else:
            status_line = doc.get("statusLine")
            command = status_line.get("command") if isinstance(status_line, dict) else None
            if not isinstance(command, str) or not _bridge_owned_by_instance(command, state_dir):
                return False
            planned = _plan_any_unwrap(doc, state_dir)

        new_bytes = json_bytes(planned)
        if digest(raw) == digest(new_bytes):
            return False
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if read_raw_file(target) != raw:
            raise HookConflict("Claude settings.json changed during the update. Retry.")
        if raw is not None:
            timestamped_backup(target)
        atomic_write(target, new_bytes)
        return True
