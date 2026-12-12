"""Codex `trusted_hash` preservation, OpenCode 2-line ownership shim, batch enable-all, and HookHealthCheck."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import time

from platform_adapters._shell_path import resolve_agent_binary
from platform_adapters.atomic_fs import atomic_write

from ._agent_antigravity_ops import is_agent_opted_out, set_agent_opt_out
from ._agent_hooks import HookConflict, NAMES, plain_file, read_raw_file
from ._diag_redactor import redact_diagnostic_text
from ._route_config import mirror_private_backup

OPENCODE_SHIM_HEADER = "// @agent-monitor-managed-shim v1"
_CREATE_NO_WINDOW = 0x08000000
_HOOKS_STATE_BLOCK_RE = re.compile(
    r"(?ms)^\[hooks\.state\.[^\r\n]+\]\r?\n(?:(?!\[)[^\r\n]*\r?\n?)*"
)
_FEATURES_SECTION_RE = re.compile(r"(?m)^\[features\]\s*$")
_HOOKS_BOOL_LINE_RE = re.compile(r"(?m)^\s*hooks\s*=\s*(true|false)\s*(?:#.*)?$")


def extract_codex_trust_blocks(toml_text: str) -> dict[str, str]:
    """Extract raw `[hooks.state.\"..."]` TOML sections keyed by header line."""
    blocks: dict[str, str] = {}
    for match in _HOOKS_STATE_BLOCK_RE.finditer(toml_text):
        chunk = match.group(0).rstrip("\r\n") + "\n"
        header = chunk.splitlines()[0].strip()
        blocks[header] = chunk
    return blocks


def ensure_codex_hooks_feature_preserving_trust(
    hooks_json_path: Path,
    *,
    data_dir: Path,
    home: Path,
    env: dict[str, str],
    platform: str,
    cli_runner=None,
) -> dict[str, object]:
    """Enable Codex hooks via `codex features enable hooks` (if present) while preserving `[hooks.state]` hashes."""
    config_toml = hooks_json_path.with_name("config.toml")
    orig_raw = read_raw_file(config_toml) if config_toml.exists() else None
    orig_text = orig_raw.decode("utf-8-sig") if orig_raw is not None else ""
    saved_trust_blocks = extract_codex_trust_blocks(orig_text)

    cli_invoked = False
    cli_ok = False
    if platform != "test":
        res = resolve_agent_binary("codex", home=home, env=env, platform=platform)
        if res.path or cli_runner is not None:
            cli_invoked = True
            try:
                if cli_runner is not None:
                    rc = cli_runner(res.path or "codex")
                else:
                    kw: dict = {
                        "stdin": subprocess.DEVNULL,
                        "capture_output": True,
                        "timeout": 1.8,
                        "env": {**os.environ, **env},
                    }
                    if os.name == "nt":
                        kw["creationflags"] = _CREATE_NO_WINDOW
                    proc = subprocess.run([str(res.path), "features", "enable", "hooks"], **kw)
                    rc = proc.returncode
                cli_ok = rc == 0
            except Exception:
                cli_ok = False

    after_raw = read_raw_file(config_toml) if config_toml.exists() else None
    after_text = after_raw.decode("utf-8-sig") if after_raw is not None else ""
    current_blocks = extract_codex_trust_blocks(after_text)

    missing_blocks = [blk for hdr, blk in saved_trust_blocks.items() if hdr not in current_blocks]
    updated_text = after_text
    restored_count = 0

    if missing_blocks:
        sep = "" if (not updated_text or updated_text.endswith("\n")) else "\n"
        extra_nl = "\n" if updated_text.strip() else ""
        updated_text = updated_text + sep + extra_nl + "\n".join(b.rstrip("\n") for b in missing_blocks) + "\n"
        restored_count = len(missing_blocks)

    if updated_text != after_text:
        mirror_private_backup(data_dir, "codex", config_toml, after_raw or orig_raw)
        config_toml.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(config_toml, updated_text.encode("utf-8"))

    return {
        "cli_invoked": cli_invoked,
        "cli_succeeded": cli_ok,
        "preserved_trust_entries": len(saved_trust_blocks),
        "restored_trust_entries": restored_count,
    }


def resolve_opencode_plugin_path(home: Path, env: dict[str, str] | None = None) -> Path:
    eff = env or {}
    custom = (eff.get("OPENCODE_CONFIG_DIR") or "").strip()
    base = Path(custom).expanduser() if custom else (home / ".config" / "opencode")
    return base / "plugins" / "agent-monitor.js"


def format_opencode_two_line_shim(route_path: Path) -> str:
    escaped = str(route_path).replace("\\", "\\\\").replace('"', '\\"')
    return (
        f"{OPENCODE_SHIM_HEADER}\n"
        f'export const AgentMonitorObserver = async () => ({{ route: "{escaped}", readOnly: true }});\n'
    )


def inspect_opencode_shim(target_path: Path) -> str:
    """Return `'absent' | 'owned' | 'foreign'` without ever modifying disk."""
    try:
        if target_path.is_symlink():
            return "foreign"
        if not target_path.exists():
            return "absent"
        if not plain_file(target_path):
            return "foreign"
        raw = read_raw_file(target_path)
    except Exception:
        return "foreign"
    if raw is None:
        return "absent"
    try:
        lines = raw.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        return "foreign"
    if lines and lines[0].strip() == OPENCODE_SHIM_HEADER:
        return "owned"
    return "foreign"


def install_opencode_shim(target_path: Path, route_path: Path, *, data_dir: Path) -> dict[str, object]:
    """Write a 2-line ownership-tagged OpenCode shim; refuse with `'foreign'` on any non-owned file."""
    state = inspect_opencode_shim(target_path)
    if state == "foreign":
        raise HookConflict(f"Foreign OpenCode plugin exists at {target_path}; refusing to overwrite.")
    desired = format_opencode_two_line_shim(route_path).encode("utf-8")
    existing = read_raw_file(target_path) if state == "owned" else None
    if existing != desired:
        if existing is not None:
            # Back up strictly to AgentMonitor private backup dir — NEVER inside OpenCode's plugins/ dir!
            mirror_private_backup(data_dir, "opencode", target_path, existing)
        target_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(target_path, desired)
    return {"status": "installed", "ownership": "owned", "path": str(target_path), "line_count": 2}


def remove_opencode_shim(target_path: Path, *, data_dir: Path) -> dict[str, object]:
    state = inspect_opencode_shim(target_path)
    if state == "foreign":
        raise HookConflict(f"Foreign OpenCode plugin exists at {target_path}; refusing to delete.")
    if state == "owned":
        mirror_private_backup(data_dir, "opencode", target_path, read_raw_file(target_path))
        target_path.unlink(missing_ok=True)
        return {"status": "removed", "ownership": "absent", "path": str(target_path)}
    return {"status": "noop", "ownership": "absent", "path": str(target_path)}


def is_claude_config_in_use(
    claude_settings_path: Path,
    *,
    recent_signal_active: bool = False,
    active_window_s: float = 45.0,
    now: float | None = None,
) -> bool:
    """Detect an active Claude Code session in this config dir so onboarding hints deferred activation."""
    if recent_signal_active:
        return True
    projects_dir = claude_settings_path.parent / "projects"
    try:
        if not projects_dir.is_dir() or projects_dir.is_symlink():
            return False
        now_ts = time.time() if now is None else float(now)
        scanned = 0
        for proj in projects_dir.iterdir():
            if scanned >= 24:
                break
            if not proj.is_dir() or proj.is_symlink():
                continue
            scanned += 1
            for entry in proj.iterdir():
                if entry.suffix == ".jsonl" and not entry.is_symlink():
                    try:
                        if (now_ts - entry.stat().st_mtime) <= active_window_s:
                            return True
                    except OSError:
                        continue
    except OSError:
        return False
    return False


def enable_all_installed_agents(mgr, *, respect_opt_out: bool = True) -> dict[str, object]:
    """Batch-enable all installed & unenabled agents, respecting user opt-out and emitting Claude defer_hint."""
    enabled: list[str] = []
    skipped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    defer_hints: dict[str, str] = {}

    for agent in NAMES:
        current = mgr.check(agent)
        st = current["status"]
        if not current.get("installed"):
            skipped.append({"id": agent, "reason": "not_installed"})
            continue
        if st.startswith("connected_") or st == "awaiting_trust":
            skipped.append({"id": agent, "reason": "already_enabled"})
            continue
        if respect_opt_out and is_agent_opted_out(mgr.data_dir, agent):
            skipped.append({"id": agent, "reason": "opted_out"})
            continue
        if st != "not_enabled":
            errors.append({"id": agent, "detail": str(current.get("detail") or st)})
            continue

        if agent == "claude":
            _, recent_active = mgr.last_signal("claude")
            if is_claude_config_in_use(mgr.paths["claude"], recent_signal_active=bool(recent_active)):
                defer_hints["claude"] = "检测到 Claude Code 当前存在运行中会话，新接入配置将在下次空闲或新建/重启会话后生效。"

        res = mgr.enable(agent)
        if res["status"].startswith("connected_") or res["status"] == "awaiting_trust":
            enabled.append(agent)
        else:
            errors.append({"id": agent, "detail": str(res.get("detail") or res["status"])})

    return {
        "enabled": enabled,
        "skipped": skipped,
        "errors": errors,
        "defer_hints": defer_hints,
        "agents": mgr.detect_all(),
    }


def attach_agent_discovery_fields(mgr, agent: str, status_dict: dict[str, object]) -> dict[str, object]:
    """Attach `opted_out` and sanitized `probe_attempts` to an AgentManager status payload."""
    status_dict["opted_out"] = is_agent_opted_out(mgr.data_dir, agent)
    res = resolve_agent_binary(agent, home=mgr.home, env=mgr.env, platform=mgr.platform)
    extra = (mgr.data_dir, mgr.home)
    status_dict["probe_attempts"] = [
        {
            "tier": att.tier,
            "binary": redact_diagnostic_text(att.binary, extra_paths=extra),
            "outcome": att.outcome,
            "reason": redact_diagnostic_text(att.reason, extra_paths=extra),
        }
        for att in res.attempts[:8]
    ]
    return status_dict


def sync_agent_opt_out(data_dir: Path, agent: str, action: str, result: dict[str, object]) -> dict[str, object]:
    st = str(result.get("status") or "")
    connected = st.startswith("connected_") or st == "awaiting_trust"
    if action == "disable" and st in ("not_enabled", "not_installed"):
        set_agent_opt_out(data_dir, agent, True)
    elif connected and (action in ("enable", "repair") or result.get("can_disable") is True):
        set_agent_opt_out(data_dir, agent, False)
    result["opted_out"] = is_agent_opted_out(data_dir, agent)
    return result


def inspect_all_hook_health(mgr) -> dict[str, object]:
    """Read-only `HookHealthCheck` classifying all 9 agents without mutating user files."""
    items: list[dict[str, object]] = []
    needs_repair_ids: list[str] = []
    for agent in NAMES:
        info = mgr.check(agent)
        opted_out = is_agent_opted_out(mgr.data_dir, agent)
        st = info["status"]
        if st in ("connected_active", "connected_idle"):
            health = "current"
        elif st == "awaiting_trust":
            health = "awaiting_trust"
        elif st == "not_installed":
            health = "not_installed"
        elif st == "not_enabled":
            health = "opted_out" if opted_out else "not_enabled"
        else:
            health = "outdated" if info.get("can_repair") else "conflict"
            if info.get("can_repair") and not opted_out:
                needs_repair_ids.append(agent)
        items.append({
            "id": agent,
            "name": info["name"],
            "installed": info["installed"],
            "status": st,
            "health_state": health,
            "opted_out": opted_out,
            "can_repair": bool(info.get("can_repair")),
            "detail": info.get("detail", ""),
        })
    return {
        "checked_count": len(items),
        "needs_repair_count": len(needs_repair_ids),
        "needs_repair_agents": needs_repair_ids,
        "items": items,
    }
