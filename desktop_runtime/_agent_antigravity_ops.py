"""Antigravity native plugin directory (`plugins/agent-monitor`), opt-out sentinels, and daemon RPC probe."""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import socket
import stat

from platform_adapters.atomic_fs import atomic_write
from platform_adapters.locks import RoutingLock
from platform_adapters.process import is_pid_alive

from ._agent_hooks import HookConflict, digest, expected_groups, json_bytes, plain_file, read_document, read_raw_file
from ._agent_hooks_extended import has_active_legacy_antigravity_group, is_agent_monitor_command
from ._agent_opt_out import (
    AGY_PLUGIN_DESCRIPTION,
    AGY_PLUGIN_ID,
    _inspect_live_symlink_conflict,
    cleanup_antigravity_plugin_on_disable,
    doc_has_instance_antigravity_hooks,
    is_agent_opted_out,
    opt_out_sentinel_path,
    set_agent_opt_out,
)
from ._agent_ownership import is_instance_handler
from ._route_config import mirror_private_backup
from .diagnostics import VERSION

_MAX_HUB_BYTES = 16384
_HUB_PORT_RE = re.compile(r"^hub_(\d{2,5})\.json$")
_GO_ZERO_TIME_RE = re.compile(r"^0001-01-01(?:[T ]00:00:00)?")
_PLUGIN_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?$")


def antigravity_config_base(home: Path, env: dict[str, str] | None = None) -> Path:
    cfg_root = ((env or {}).get("GEMINI_CONFIG_DIR") or "").strip()
    return Path(cfg_root).expanduser() if cfg_root else (home / ".gemini" / "config")


def antigravity_plugin_dir(home: Path, env: dict[str, str] | None = None) -> Path:
    return antigravity_config_base(home, env) / "plugins" / AGY_PLUGIN_ID


def use_antigravity_native_plugin(home: Path, env: dict[str, str], platform: str, record: object) -> bool:
    """Use native plugin dir on real OSes (`darwin`/`win32`/`linux`) or explicit flag; keep legacy in `platform='test'`."""
    flag = (env.get("AGENT_MONITOR_AGY_NATIVE_PLUGIN") or "").strip()
    if flag == "1":
        return True
    if flag == "0":
        return False
    if isinstance(record, dict) and record.get("mode") == "native_plugin":
        return True
    if platform == "test":
        return False
    legacy_paths = {
        str(antigravity_config_base(home, env).resolve() / "hooks.json"),
        str((home / ".gemini/config").resolve() / "hooks.json"),
    }
    if isinstance(record, dict) and record.get("path") in legacy_paths:
        # Existing v1.1 installation migrates to native plugin on enable/repair; check keeps reading current mode.
        return False
    return True


def _resolve_preserving_dotfiles_symlink(path: Path) -> Path:
    """If user's `~/.gemini/config/hooks.json` is a dotfiles symlink, write through to realpath without breaking link."""
    try:
        if path.is_symlink():
            resolved = path.resolve(strict=True)
            st = resolved.lstat()
            if stat.S_ISREG(st.st_mode):
                return resolved
    except OSError:
        pass
    return path


def clean_legacy_antigravity_global_hooks(
    global_hooks_path: Path,
    state_file: Path,
    data_dir: Path,
    expected_command: str = "",
) -> bool:
    """Safely remove AgentMonitor's legacy `agent_monitor_desktop` group from `~/.gemini/config/hooks.json`."""
    target = _resolve_preserving_dotfiles_symlink(global_hooks_path)
    try:
        if not target.exists() or not plain_file(target):
            return False
        raw, doc = read_document(target)
    except Exception:
        return False
    if raw is None or not isinstance(doc, dict):
        return False
    grp = doc.get("agent_monitor_desktop")
    if not isinstance(grp, dict):
        return False
    updated_group = dict(grp)
    changed = False
    for event, items in grp.items():
        if event == "enabled" or not isinstance(items, list):
            continue
        retained = []
        for item in items:
            if isinstance(item, dict) and "hooks" not in item and is_instance_handler(
                "antigravity", item, state_file, expected_command,
            ):
                changed = True
                continue
            handlers = item.get("hooks") if isinstance(item, dict) else None
            if isinstance(handlers, list):
                kept = [handler for handler in handlers if not (
                    isinstance(handler, dict) and is_instance_handler("antigravity", handler, state_file, expected_command))]
                if kept != handlers:
                    changed = True
                    if not kept and item.keys() <= {"matcher", "hooks"}:
                        continue
                    item = {**item, "hooks": kept}
            retained.append(item)
        if retained != items:
            if retained:
                updated_group[event] = retained
            else:
                updated_group.pop(event)
    if not changed:
        return False
    mirror_private_backup(data_dir, "antigravity", target, raw)
    updated = dict(doc)
    if updated_group.keys() - {"enabled"}:
        updated["agent_monitor_desktop"] = updated_group
    else:
        updated.pop("agent_monitor_desktop")
    atomic_write(target, json_bytes(updated))
    return True


def _plugin_manifest_bytes() -> bytes:
    return json_bytes({
        "name": AGY_PLUGIN_ID,
        "version": VERSION,
        "description": AGY_PLUGIN_DESCRIPTION,
    })


def _plugin_manifest_compatible(raw: bytes | None, desired_bytes: bytes, record: object) -> bool:
    """Accept prior-version owned plugin.json manifests across app upgrades without false FAIL."""
    if raw is None:
        return False
    if digest(raw) == digest(desired_bytes):
        return True
    if isinstance(record, dict) and record.get("plugin_digest") is not None and digest(raw) != record["plugin_digest"]:
        return False
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeError):
        return False
    return (
        isinstance(doc, dict)
        and doc.keys() == {"name", "version", "description"}
        and doc["name"] == AGY_PLUGIN_ID
        and doc["description"] == AGY_PLUGIN_DESCRIPTION
        and isinstance(doc["version"], str)
        and bool(_PLUGIN_VERSION_RE.fullmatch(doc["version"].strip()))
    )


def _group_has_agent_monitor_hook(group: object) -> bool:
    if not isinstance(group, dict):
        return False
    return any(
        isinstance(v, list) and any(
            isinstance(it, dict) and (
                is_agent_monitor_command(it.get("command"))
                or any(isinstance(h, dict) and is_agent_monitor_command(h.get("command")) for h in (it.get("hooks") or ()))
            )
            for it in v
        )
        for k, v in group.items() if k != "enabled"
    )


def _owns_plugin_file(path: Path, raw: bytes | None, record: dict) -> bool:
    if raw is None:
        return False
    if path.name == "hooks.json":
        return digest(raw) == record.get("hooks_digest")
    if record.get("plugin_path") != str(path):
        return False
    if record.get("plugin_digest") is not None:
        return digest(raw) == record["plugin_digest"]
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeError):
        return False
    return (isinstance(doc, dict) and doc.keys() == {"name", "version", "description"}
            and doc["name"] == AGY_PLUGIN_ID
            and doc["description"] == AGY_PLUGIN_DESCRIPTION)


def _antigravity_mutation_lock_path() -> Path:
    if os.name == "posix":
        return Path("/tmp") / f"agent-monitor-u{os.getuid()}-agy-native-plugin.lock"
    local = (os.environ.get("LOCALAPPDATA") or "").strip()
    parent = Path(local) if local else (Path.home() / "AppData" / "Local")
    parent.mkdir(parents=True, exist_ok=True)
    return parent / "agent-monitor-agy-native-plugin.lock"


def apply_antigravity_native_plugin(
    mgr,
    action: str,
    journal: dict,
    manifest_corrupt: bool,
    record: object,
    installed: bool,
) -> dict:
    """Manage `~/.gemini/config/plugins/agent-monitor/{plugin.json, hooks.json}` without touching global hooks.json."""
    plug_dir = antigravity_plugin_dir(mgr.home, mgr.env)
    lock = RoutingLock(_antigravity_mutation_lock_path()) if action in ("enable", "repair", "disable") else nullcontext()
    with lock:
        return _apply_native_plugin(mgr, action, journal, record, installed, plug_dir)


def _apply_native_plugin(mgr, action, journal, record, installed, plug_dir):
    agent = "antigravity"
    plug_json = plug_dir / "plugin.json"
    hooks_json = plug_dir / "hooks.json"
    global_hooks = antigravity_config_base(mgr.home, mgr.env).resolve() / "hooks.json"
    legacy_default_hooks = (mgr.home / ".gemini" / "config").resolve() / "hooks.json"

    owned = (
        isinstance(record, dict)
        and record.get("mode") == "native_plugin"
        and record.get("path") == str(hooks_json)
        and isinstance(record.get("registered_at"), str)
    )
    if action == "disable":
        command, _ = mgr._command_and_desired(agent)
        if plug_dir.is_symlink() or plug_dir.parent.is_symlink():
            if owned:
                raise HookConflict("Antigravity plugin directory cannot be a symbolic link.")
            _inspect_live_symlink_conflict(hooks_json, owned=False, state_file=mgr.state_file, expected_cmd=command)
        else:
            cleanup_antigravity_plugin_on_disable(
                hooks_json, plug_json, record,
                owned=owned, state_file=mgr.state_file, expected_cmd=command,
                data_dir=mgr.data_dir, owns_plugin_file_fn=_owns_plugin_file,
                backup_fn=mirror_private_backup,
            )
            try:
                plug_dir.rmdir()
            except OSError:
                pass
        clean_legacy_antigravity_global_hooks(global_hooks, mgr.state_file, mgr.data_dir, command)
        mgr._write_manifest_only(journal, agent, None)
        set_agent_opt_out(mgr.data_dir, agent, True)
        res = mgr._inactive(agent, mgr._installed(agent))
        res["config_path"] = str(hooks_json)
        return res

    if record is not None and not owned:
        # Either corrupt record or legacy global hooks.json record being upgraded on enable/repair
        is_legacy_global = isinstance(record, dict) and record.get("path") in {str(global_hooks), str(legacy_default_hooks)}
        if not is_legacy_global:
            if action in ("check", "enable"):
                res = mgr._status(
                    agent, installed, "error",
                    "Hook ownership metadata is corrupt.",
                    "Choose Repair to rebuild Antigravity plugin hooks, or Disable to remove them.",
                    owned=True, repair=True,
                )
                res["config_path"] = str(hooks_json)
                return res

    # Check global hooks.json only for duplicate manual `agent_monitor` group conflict (read-only)
    try:
        g_target = _resolve_preserving_dotfiles_symlink(global_hooks)
        if g_target.is_file() and plain_file(g_target):
            _, g_doc = read_document(g_target)
            if isinstance(g_doc, dict) and has_active_legacy_antigravity_group(g_doc):
                raise HookConflict(
                    "An active manual 'agent_monitor' hook group exists in hooks.json and would duplicate events "
                    "with 'agent_monitor_desktop'. Remove the manual group before enabling desktop hooks."
                )
    except HookConflict:
        raise
    except Exception:
        pass

    command, desired = mgr._command_and_desired(agent)
    desired_hooks_doc = {"agent_monitor_desktop": desired["agent_monitor_desktop"]}
    desired_hooks_bytes = json_bytes(desired_hooks_doc)
    desired_plug_bytes = _plugin_manifest_bytes()

    if not installed and not owned:
        res = mgr._inactive(agent, False)
        res["config_path"] = str(hooks_json)
        return res

    cur_hooks_raw = read_raw_file(hooks_json) if hooks_json.exists() else None
    cur_plug_raw = read_raw_file(plug_json) if plug_json.exists() else None
    hooks_match = digest(cur_hooks_raw) == digest(desired_hooks_bytes)
    plug_compatible = _plugin_manifest_compatible(cur_plug_raw, desired_plug_bytes, record)
    cmd_match = isinstance(record, dict) and record.get("digest") == digest(command.encode())
    files_match = hooks_match and plug_compatible and cmd_match

    def _drift_is_upgrade() -> bool:
        return (
            not files_match
            and cmd_match
            and isinstance(record, dict)
            and record.get("command") == command
            and mgr._helper_ready()
            and cur_hooks_raw is not None
        )

    if action in ("enable", "repair"):
        if not mgr._helper_ready():
            raise HookConflict("Hook helper is unavailable. Restore the packaged helper and retry.")
        if owned and action == "enable" and not files_match:
            res = mgr._needs_repair(agent, installed, [] if cur_hooks_raw else ["hooks.json"], upgrade=_drift_is_upgrade())
            res["config_path"] = str(hooks_json)
            return res
        if not owned and cur_hooks_raw is not None:
            # Verify existing unowned plugin dir doesn't belong to a foreign plugin
            try:
                _, existing_doc = read_document(hooks_json)
            except Exception as exc:
                raise HookConflict("Invalid JSON in Antigravity plugin hooks.json.") from exc
            if not (
                _group_has_agent_monitor_hook(existing_doc)
                or any(_group_has_agent_monitor_hook(v) for v in existing_doc.values() if isinstance(v, dict))
            ):
                raise HookConflict("An unowned Antigravity plugin already exists at plugins/agent-monitor.")
        if plug_dir.is_symlink() or plug_dir.parent.is_symlink():
            raise HookConflict("Antigravity plugin directory cannot be a symbolic link.")
        plug_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if cur_hooks_raw is not None and digest(cur_hooks_raw) != digest(desired_hooks_bytes):
            mirror_private_backup(mgr.data_dir, agent, hooks_json, cur_hooks_raw)
        if cur_plug_raw is not None and digest(cur_plug_raw) != digest(desired_plug_bytes):
            mirror_private_backup(mgr.data_dir, agent, plug_json, cur_plug_raw)
        atomic_write(plug_json, desired_plug_bytes)
        atomic_write(hooks_json, desired_hooks_bytes)
        clean_legacy_antigravity_global_hooks(global_hooks, mgr.state_file, mgr.data_dir, command)
        new_rec = {
            "mode": "native_plugin",
            "path": str(hooks_json),
            "plugin_path": str(plug_json),
            "command": command,
            "digest": digest(command.encode()),
            "hooks_digest": digest(desired_hooks_bytes),
            "plugin_digest": digest(desired_plug_bytes),
            "registered_at": datetime.now(timezone.utc).isoformat(),
        }
        mgr._write_manifest_only(journal, agent, new_rec)
        set_agent_opt_out(mgr.data_dir, agent, False)
        record = new_rec
        owned = True
        files_match = True

    if not owned:
        if cur_hooks_raw is not None:
            try:
                _, unowned_doc = read_document(hooks_json)
            except Exception:
                unowned_doc = None
            if doc_has_instance_antigravity_hooks(unowned_doc, mgr.state_file, command):
                res = mgr._status(
                    agent, installed, "error",
                    "Hook ownership metadata is missing.",
                    "Choose Repair to rebuild Antigravity plugin hooks, or Disable to remove them.",
                    owned=True, repair=True,
                )
                res["config_path"] = str(hooks_json)
                return res
        res = mgr._inactive(agent, installed)
        res["config_path"] = str(hooks_json)
        return res
    if not files_match or not mgr._helper_ready():
        res = mgr._needs_repair(agent, installed, [] if cur_hooks_raw else ["hooks.json"], upgrade=_drift_is_upgrade())
        res["config_path"] = str(hooks_json)
        return res

    status_dict = mgr._finish_connected_status(agent, hooks_json, {}, record, installed)
    status_dict["config_path"] = str(hooks_json)
    status_dict["install_mode"] = "native_plugin"
    return status_dict


def _is_go_zero_time(val: object) -> bool:
    return isinstance(val, str) and bool(_GO_ZERO_TIME_RE.match(val.strip()))


def _tcp_alive(port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_antigravity_desktop_daemons(
    home: Path,
    *,
    tcp_probe=_tcp_alive,
    pid_probe=is_pid_alive,
) -> dict[str, object]:
    """Read-only O_NOFOLLOW + uid/0600 + 300ms TCP probe of Antigravity Desktop `daemon/hub_<port>.json`."""
    posix_uid = os.name == "posix" and hasattr(os, "getuid")
    live_ports: list[int] = []
    seen_files = 0
    for rel in (".gemini/antigravity/daemon", ".gemini/antigravity-ide/daemon"):
        daemon_dir = home / rel
        try:
            if not daemon_dir.is_dir() or daemon_dir.is_symlink():
                continue
            entries = sorted(daemon_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for item in entries[:16]:
            matched = _HUB_PORT_RE.match(item.name)
            if not matched:
                continue
            try:
                lst = os.lstat(item)
                if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
                    continue
                fd = os.open(item, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            except OSError:
                continue
            fh = None
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or not (0 < st.st_size <= _MAX_HUB_BYTES):
                    continue
                if posix_uid and (st.st_uid != os.getuid() or (st.st_mode & 0o077) != 0):
                    continue
                fh = os.fdopen(fd, "rb")
                with fh:
                    raw = fh.read(_MAX_HUB_BYTES + 1)
            except OSError:
                continue
            finally:
                if fh is None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            if len(raw) > _MAX_HUB_BYTES:
                continue
            try:
                doc = json.loads(raw.decode("utf-8-sig"))
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(doc, dict):
                continue
            seen_files += 1
            for ts_key in ("startedAt", "started_at", "createdAt", "updatedAt"):
                if _is_go_zero_time(doc.get(ts_key)):
                    doc[ts_key] = None
            raw_port = doc.get("port") or doc.get("httpsPort") or doc.get("httpPort") or int(matched.group(1))
            try:
                port = int(raw_port)
            except (TypeError, ValueError):
                continue
            if not (1 <= port <= 65535):
                continue
            pid = doc.get("pid")
            if type(pid) is int and pid > 0 and not pid_probe(pid):
                continue
            if tcp_probe(port):
                live_ports.append(port)
    return {
        "daemon_files_found": seen_files,
        "running": bool(live_ports),
        "live_ports": live_ports,
    }
