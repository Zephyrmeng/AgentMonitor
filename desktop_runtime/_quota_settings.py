"""Opt-in quota settings schema, TelemetryLoop hot-reload forwarding, and Claude statusLine bridge."""
from __future__ import annotations

from dataclasses import dataclass
import inspect
import json
from pathlib import Path
import shlex
import sys

from collector.claude_statusline_bridge import (
    plan_claude_statusline_unwrap,
    plan_claude_statusline_wrap,
)
from collector.telemetry_loop import TelemetryLoop
from platform_adapters.atomic_fs import atomic_write, timestamped_backup
from platform_adapters.locks import RoutingLock

from ._agent_hooks import HookConflict, digest, json_bytes, read_document, read_raw_file

ONLINE_QUOTA_SOURCES = ("antigravity", "kimi_code", "qoder", "zcode")
MIN_ONLINE_QUOTA_INTERVAL_S = 300
MAX_ONLINE_QUOTA_INTERVAL_S = 86400
_REPO_ROOT = Path(__file__).resolve().parents[1]
_STATUSLINE_SCRIPT = Path(__file__).with_name("_statusline_script.py").resolve()
_BRIDGE_MARKERS = (
    "collector.claude_statusline_bridge",
    "claude_statusline_bridge.py",
    "_statusline_script.py",
    "--claude-statusline-bridge",
)


@dataclass(frozen=True)
class QuotaSettings:
    online_quota_enabled: bool = False
    online_quota_sources: tuple[str, ...] = ()
    online_quota_interval_s: int = MIN_ONLINE_QUOTA_INTERVAL_S
    claude_statusline_bridge_enabled: bool = False

    def to_public_dict(self) -> dict:
        return {
            "online_quota_enabled": self.online_quota_enabled,
            "online_quota_sources": list(self.online_quota_sources),
            "online_quota_interval_s": self.online_quota_interval_s,
            "claude_statusline_bridge_enabled": self.claude_statusline_bridge_enabled,
        }


def clamp_online_quota_interval(value: object) -> int:
    if type(value) is not int:
        return MIN_ONLINE_QUOTA_INTERVAL_S
    return max(MIN_ONLINE_QUOTA_INTERVAL_S, min(MAX_ONLINE_QUOTA_INTERVAL_S, value))


def normalize_online_quota_sources(raw_sources: object, *, strict: bool = False) -> tuple[str, ...]:
    if raw_sources is None:
        return ()
    if not isinstance(raw_sources, (list, tuple)):
        if strict:
            raise ValueError("Invalid online_quota_sources list.")
        return ()
    seen: set[str] = set()
    for item in raw_sources:
        if type(item) is not str or item not in ONLINE_QUOTA_SOURCES:
            if strict:
                raise ValueError(f"Unsupported online quota source: {item!r}")
            continue
        seen.add(item)
    return tuple(src for src in ONLINE_QUOTA_SOURCES if src in seen)


def load_quota_settings(settings_dict: dict | None) -> QuotaSettings:
    """Load QuotaSettings from persisted desktop-settings.json with safe defaults for older configs."""
    data = settings_dict if isinstance(settings_dict, dict) else {}
    raw_interval = data.get("online_quota_interval_s", MIN_ONLINE_QUOTA_INTERVAL_S)
    interval = clamp_online_quota_interval(raw_interval) if type(raw_interval) is int and raw_interval > 0 else MIN_ONLINE_QUOTA_INTERVAL_S
    return QuotaSettings(
        online_quota_enabled=data.get("online_quota_enabled") is True,
        online_quota_sources=normalize_online_quota_sources(data.get("online_quota_sources"), strict=False),
        online_quota_interval_s=interval,
        claude_statusline_bridge_enabled=data.get("claude_statusline_bridge_enabled") is True,
    )


def validate_quota_settings_patch(changes: dict) -> dict:
    """Validate and normalize incoming IPC /settings fields; clamp interval >= 300s."""
    cleaned = dict(changes)
    if "online_quota_sources" in cleaned:
        norm_sources = normalize_online_quota_sources(cleaned["online_quota_sources"], strict=True)
        cleaned["online_quota_sources"] = list(norm_sources)
    if "online_quota_interval_s" in cleaned:
        val = cleaned["online_quota_interval_s"]
        if type(val) is not int or val <= 0 or val > MAX_ONLINE_QUOTA_INTERVAL_S:
            raise ValueError("Invalid online_quota_interval_s.")
        cleaned["online_quota_interval_s"] = clamp_online_quota_interval(val)
    return cleaned


def configure_sender_telemetry(
    sender,
    data_dir: Path,
    quota: QuotaSettings | None,
    *,
    home_dir: Path | None = None,
) -> TelemetryLoop:
    """Build or hot-update a TelemetryLoop with locked online_quota_* settings."""
    active_quota = quota if quota is not None else QuotaSettings()
    resolved_data_dir = Path(data_dir).resolve()
    existing = getattr(sender, "telemetry", None)
    if (
        isinstance(existing, TelemetryLoop)
        and getattr(existing, "state_dir", None) == resolved_data_dir
        and getattr(existing, "usage_probe", None) is not None
        and hasattr(existing, "configure_online_quota")
    ):
        existing.configure_online_quota(
            enabled=bool(active_quota.online_quota_enabled),
            sources=tuple(active_quota.online_quota_sources),
            interval_s=float(clamp_online_quota_interval(active_quota.online_quota_interval_s)),
        )
        return existing

    kwargs: dict = {
        "enable_default_probes": True,
        "state_dir": resolved_data_dir,
        "clock": getattr(sender, "clock", None),
    }
    if kwargs["clock"] is None:
        kwargs.pop("clock")
    if existing is not None:
        kwargs["usage_interval"] = existing.usage_interval
        kwargs["liveness_interval"] = existing.liveness_interval
        kwargs["stale_grace_seconds"] = existing.stale_grace_seconds
        kwargs["codex_dir"] = existing.codex_dir
    if home_dir is not None:
        base = Path(home_dir).resolve()
        kwargs.setdefault("codex_dir", base / ".codex")
        kwargs["claude_dir"] = base / ".claude"
        kwargs["kimi_dir"] = base / ".kimi-code"
        kwargs["workbuddy_dir"] = base / ".workbuddy"
        kwargs["zcode_dir"] = base / ".zcode"
        kwargs["qwen_dir"] = base / ".qwen"
        kwargs["qoder_dir"] = base / ".qoder"

    accepted = inspect.signature(TelemetryLoop.__init__).parameters
    takes_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in accepted.values())
    online_kwargs = {
        "online_quota_enabled": bool(active_quota.online_quota_enabled),
        "online_quota_sources": tuple(active_quota.online_quota_sources),
        "online_quota_interval_s": float(clamp_online_quota_interval(active_quota.online_quota_interval_s)),
    }
    for key, val in online_kwargs.items():
        if takes_var_kw or key in accepted:
            kwargs[key] = val

    loop = TelemetryLoop(**kwargs)
    for key, val in online_kwargs.items():
        if not hasattr(loop, key):
            setattr(loop, key, val)
    sender.telemetry = loop
    return loop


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
    # Unwrap any prior AgentMonitor bridge variant first so re-wrapping is strictly idempotent.
    clean_base = _plan_any_unwrap(doc, state_dir)
    planned = plan_claude_statusline_wrap(
        clean_base, python_executable=python_exe, repo_root=_REPO_ROOT, state_dir=state_dir,
    )
    bridge_py = str(_REPO_ROOT / "collector" / "claude_statusline_bridge.py")
    cmd = planned["statusLine"]["command"]
    tokens = shlex.split(cmd)
    tokens = [str(_STATUSLINE_SCRIPT) if tok == bridge_py else tok for tok in tokens]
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


def disable_core_claude_bridge(core) -> bool:
    removed = apply_claude_statusline_bridge(
        data_dir=core.data_dir,
        claude_settings_path=core.agents.paths["claude"],
        claude_installed=core.agents._installed("claude"),
        enabled=False,
    )
    if core.settings.get("claude_statusline_bridge_enabled"):
        core._save_settings(claude_statusline_bridge_enabled=False)
    return removed


async def update_core_settings(core, changes: dict, ipc_error_cls) -> dict:
    changed = validate_quota_settings_patch(changes)
    startup = changed.pop("autostart", None)
    bridge = changed.get("claude_statusline_bridge_enabled")
    previous_startup = core.autostart.is_enabled()
    bridge_mutated = False
    if startup is not None and startup != previous_startup:
        core._set_autostart(startup)
    if bridge is not None:
        try:
            bridge_mutated = apply_claude_statusline_bridge(
                data_dir=core.data_dir,
                claude_settings_path=core.agents.paths["claude"],
                claude_installed=core.agents._installed("claude"),
                enabled=bridge,
            )
        except FileNotFoundError:
            if startup is not None and startup != previous_startup:
                core._set_autostart(previous_startup)
            raise ipc_error_cls(
                409, "claude_not_installed", "Claude Code is not installed.",
                "Install Claude Code before enabling the statusLine quota bridge.", False,
            ) from None
        except (HookConflict, OSError, ValueError):
            if startup is not None and startup != previous_startup:
                core._set_autostart(previous_startup)
            raise ipc_error_cls(
                409, "claude_statusline_conflict", "Could not update Claude Code settings.json.",
                "Verify ~/.claude/settings.json is valid JSON and writable.", True,
            ) from None
    try:
        if "display_name" in changed and changed["display_name"] != core.display_name:
            await core._change_lan(host=core.lan.host, alias=changed["display_name"], **changed)
        elif changed:
            core._save_settings(**changed)
        core.controller.apply_quota_settings(load_quota_settings(core.settings))
    except Exception:
        if bridge_mutated:
            try:
                apply_claude_statusline_bridge(
                    data_dir=core.data_dir,
                    claude_settings_path=core.agents.paths["claude"],
                    claude_installed=core.agents._installed("claude"),
                    enabled=not bridge,
                )
            except Exception:
                pass
        if startup is not None and startup != previous_startup:
            core._set_autostart(previous_startup)
        raise
    return core.public_settings()
