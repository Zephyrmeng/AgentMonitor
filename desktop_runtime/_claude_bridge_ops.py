"""Atomic Claude Code statusLine chain-wrap/unwrap helpers for desktop quota bridge."""
from __future__ import annotations

import json
from pathlib import Path
import shlex
import sys

from collector.claude_statusline_bridge import (
    plan_claude_statusline_unwrap,
    plan_claude_statusline_wrap,
)
from platform_adapters.atomic_fs import atomic_write, timestamped_backup
from platform_adapters.locks import RoutingLock

from ._agent_hooks import HookConflict, digest, json_bytes, read_document, read_raw_file

_REPO_ROOT = Path(__file__).resolve().parents[1]
_STATUSLINE_SCRIPT = Path(__file__).with_name("_statusline_script.py").resolve()
_BRIDGE_MARKERS = (
    "collector.claude_statusline_bridge",
    "claude_statusline_bridge.py",
    "_statusline_script.py",
    "--claude-statusline-bridge",
)


def _is_bridge_cmd(cmd: object) -> bool:
    return isinstance(cmd, str) and any(marker in cmd for marker in _BRIDGE_MARKERS)


def _extract_bridge_args(cmd: str) -> tuple[str | None, str | None]:
    """Return (recorded_state_dir, delegate_cmd) parsed from a wrapped statusLine command."""
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        return None, None
    state_val = None
    delegate_val = None
    for idx, tok in enumerate(tokens[:-1]):
        if tok == "--state-dir" and state_val is None:
            state_val = tokens[idx + 1]
        elif tok == "--delegate-cmd" and delegate_val is None:
            delegate_val = tokens[idx + 1]
    return state_val, delegate_val


def _bridge_owned_by_instance(cmd: str, state_dir: Path) -> bool:
    if not _is_bridge_cmd(cmd):
        return False
    rec_state, _ = _extract_bridge_args(cmd)
    if rec_state is None:
        return True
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


def _plan_frozen_wrap(doc: dict, helper_executable: str | Path, state_dir: Path) -> dict:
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
    parts = [str(helper_executable), "--claude-statusline-bridge", "--state-dir", str(Path(state_dir).resolve())]
    if delegate:
        parts.extend(["--delegate-cmd", delegate])
    status_obj: dict = {"type": "command", "command": " ".join(shlex.quote(p) for p in parts)}
    if type(padding) is int:
        status_obj["padding"] = padding
    updated["statusLine"] = status_obj
    return updated


def _plan_source_wrap(doc: dict, python_exe: Path, state_dir: Path) -> dict:
    clean_base = _plan_any_unwrap(doc, state_dir)
    planned = plan_claude_statusline_wrap(
        clean_base, python_executable=python_exe, repo_root=_REPO_ROOT, state_dir=state_dir,
    )
    bridge_py = str(_REPO_ROOT / "collector" / "claude_statusline_bridge.py")
    cmd = planned["statusLine"]["command"]
    tokens = [str(_STATUSLINE_SCRIPT) if tok == bridge_py else tok for tok in shlex.split(cmd)]
    planned["statusLine"]["command"] = " ".join(shlex.quote(t) for t in tokens)
    return planned


def _plan_any_unwrap(doc: dict, state_dir: Path) -> dict:
    existing = doc.get("statusLine")
    cmd = existing.get("command") if isinstance(existing, dict) else None
    if not isinstance(cmd, str) or not _bridge_owned_by_instance(cmd, state_dir):
        return json.loads(json.dumps(doc))
    if "--claude-statusline-bridge" not in cmd and "_statusline_script.py" not in cmd:
        return plan_claude_statusline_unwrap(doc)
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
                helper_cand = exe_path.with_name("agent-monitor-hook.exe" if sys.platform == "win32" else "agent-monitor-hook")
                helper_bin = helper_cand if helper_cand.is_file() else exe_path
                planned = _plan_frozen_wrap(doc, helper_bin, state_dir)
            else:
                planned = _plan_source_wrap(doc, exe_path, state_dir)
        else:
            if raw is None:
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
