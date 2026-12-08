"""Declarative, atomic, backup-and-rollback hook installer for all 9 supported local agents."""
from __future__ import annotations

import argparse, json, os, shlex, stat, sys
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from desktop_runtime._agent_dsh_lifecycle import DSH_PATCH_PLAN, run_dsh_installer_action
from desktop_runtime._agent_hooks_extended import (
    AGENT_ALIASES, normalize_installer_agent as normalize_agent, resolve_default_agent_target as resolve_default_target,
)
from desktop_runtime._agent_hooks_toml import TomlHookError, plan_kimi_install_toml, plan_kimi_uninstall_toml

PLAN_DIR = Path(__file__).resolve().parent / "install_plan"
CLAUDE_PLAN_PATH = PLAN_DIR / "claude_hooks_patch_plan.json"
DEFAULT_STATE_DIR = Path("Library/Application Support/AgentMonitor-P0")
BACKUP_PREFIX = ".agentmonitor-backup-"

AGENT_PLAN_FILES = {
    k: PLAN_DIR / f"{('claude' if k == 'claude_code' else k)}_hooks_patch_plan.json"
    for k in ("claude_code", "codex", "antigravity", "workbuddy", "codebuddy", "kimi_code", "zcode", "qwen_code", "qoder")
}


@dataclass(frozen=True)
class InstallResult:
    action: str; target_path: Path; applied: bool; changed: bool
    backup_path: Path | None; events_touched: tuple[str, ...]; planned_document: dict | str | None = None


def load_patch_plan(agent: str = "claude_code", plan_path: Path | None = None) -> dict:
    canonical = normalize_agent(agent)
    if canonical == "deepseek_harness" and plan_path is None:
        return deepcopy(DSH_PATCH_PLAN)
    path = Path(plan_path) if plan_path is not None else AGENT_PLAN_FILES[canonical]
    data = json.loads(path.read_bytes().decode("utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        raise ValueError(f"Invalid {canonical} hook patch plan")
    return data

def load_claude_patch_plan(plan_path: Path = CLAUDE_PLAN_PATH) -> dict:
    return load_patch_plan("claude_code", plan_path=plan_path)


def build_hook_command(source: str, repo_root: Path | None, db_path: Path, mapping_path: Path, *, python_executable: str | Path | None = None) -> str:
    py = str(python_executable or sys.executable)
    entry = [str(Path(repo_root) / "collector/hook_cli.py")] if repo_root is not None else ["-m", "collector.hook_cli"]
    return shlex.join([py, "-IB", *entry, source, str(db_path), str(mapping_path)]) + " 2>/dev/null || printf '%s\\n' '{}'"


def build_claude_hook_command(repo_root: Path | None, db_path: Path, mapping_path: Path, *, python_executable: str | Path | None = None) -> str:
    return build_hook_command("claude_code", repo_root, db_path, mapping_path, python_executable=python_executable)

def build_zcode_process_handler(repo_root: Path | None, db_path: Path, mapping_path: Path, *, python_executable: str | Path | None = None) -> dict:
    py = str(python_executable or sys.executable)
    entry = [str(Path(repo_root) / "collector/hook_cli.py")] if repo_root is not None else ["-m", "collector.hook_cli"]
    return {"type": "process", "command": py, "args": ["-IB", *entry, "zcode", str(db_path), str(mapping_path)],
            "enabled": True, "timeoutMs": 2000, "onError": "allow"}


def _argv_matches_managed(argv: list[str], marker: str, source: str) -> bool:
    accepted = (
        ("codex", "codex_cli", "codex_desktop") if source == "codex"
        else (("codebuddy", "cbc") if source == "codebuddy"
              else ("qoder", "qoder_cli", "qoder-cn", "qoder_cn", "qodercn", "qoderclicn") if source == "qoder"
              else (("deepseek_harness", "dsh", "deepseek", "deepseek-harness") if source == "deepseek_harness" else (source,)))
    )
    for idx in range(len(argv) - 1):
        norm = argv[idx].replace("\\", "/")
        if ((norm == marker or norm.endswith("/" + marker))
                or (idx >= 1 and argv[idx - 1] == "-m" and argv[idx] == "collector.hook_cli")):
            if argv[idx + 1] in accepted:
                return True
    return False


def is_managed_handler(
    handler: object, *, marker: str = "collector/hook_cli.py", source: str = "claude_code", command: str | dict | None = None,
) -> bool:
    if not isinstance(handler, dict):
        return False
    htype = handler.get("type")
    if htype == "process":
        if isinstance(command, dict) and handler == command:
            return True
        args = handler.get("args")
        return isinstance(args, list) and all(isinstance(x, str) for x in args) and _argv_matches_managed(args, marker, source)
    if htype != "command":
        return False
    raw = handler.get("command")
    if not isinstance(raw, str) or not raw:
        return False
    if isinstance(command, str) and raw == command:
        return True
    try:
        argv = [t for t in shlex.split(raw.split("||", 1)[0]) if not t.startswith(("2>", "1>", ">"))]
    except ValueError:
        return False
    return _argv_matches_managed(argv, marker, source)


def _expected_group(plan: dict, event_name: str, command: str | dict) -> dict:
    if plan.get("operation") == "append_group_once":
        template = deepcopy(plan["group"])
        template["hooks"][0]["command"] = command
        return template
    template = deepcopy(plan["matcher_group"] if event_name in set(plan.get("matcher_events", ())) else plan["flat_group"])
    if isinstance(command, dict):
        template["hooks"] = [deepcopy(command)]
    else:
        template["hooks"][0]["command"] = command
    return template


def _hooks_container(doc: dict, plan: dict, *, create: bool) -> dict | None:
    if not create and "hooks" not in doc:
        return None
    hooks = doc.setdefault("hooks", {}) if create else doc["hooks"]
    if not isinstance(hooks, dict):
        raise ValueError("Existing 'hooks' field must be a JSON object")
    if plan.get("format") != "zcode_hooks_events":
        return hooks
    if create and plan.get("enable_hooks"):
        hooks["enabled"] = True
    if not create and "events" not in hooks:
        return None
    events = hooks.setdefault("events", {}) if create else hooks["events"]
    if not isinstance(events, dict):
        raise ValueError("Existing 'hooks.events' field must be a JSON object")
    return events


def _plan_antigravity(doc: dict, command: str | None, plan: dict, *, install: bool) -> tuple[dict, tuple[str, ...]]:
    group_name, updated = str(plan.get("name", "agent_monitor")), deepcopy(doc)
    if not install:
        if group_name not in updated:
            return updated, ()
        removed = updated.pop(group_name)
        return updated, tuple(k for k in plan["events"] if isinstance(removed, dict) and k in removed) or (group_name,)
    flat = {**deepcopy(plan["flat_handler"]), "command": command}
    tool = deepcopy(plan["tool_handler"])
    tool["hooks"][0]["command"] = command
    desired = {"enabled": True, **{
        ev: [deepcopy(tool)] if ev in ("PreToolUse", "PostToolUse") else [deepcopy(flat)] for ev in plan["events"]
    }}
    if updated.get(group_name) == desired:
        return doc, ()
    updated[group_name] = desired
    return updated, tuple(plan["events"])


def plan_install_document(
    doc: dict, command: str | dict, *, plan: dict | None = None, default_source: str = "claude_code",
) -> tuple[dict, tuple[str, ...]]:
    if not isinstance(doc, dict):
        raise ValueError("Target settings document must be a JSON object")
    if not isinstance(command, (str, dict)) or (isinstance(command, str) and not command.strip()):
        raise ValueError("Hook command must be a non-empty string or process handler dict")
    active_plan = plan or load_claude_patch_plan()
    if active_plan.get("operation") == "add_named_group_if_absent":
        return _plan_antigravity(doc, str(command), active_plan, install=True)

    marker = str(active_plan.get("marker", "collector/hook_cli.py"))
    source = str(active_plan.get("source") or default_source)
    is_codex = active_plan.get("operation") == "append_group_once"
    updated = deepcopy(doc)
    was_zcode_enabled = updated.get("hooks", {}).get("enabled") if isinstance(updated.get("hooks"), dict) else None
    hooks = _hooks_container(updated, active_plan, create=True)
    touched: list[str] = []

    for event_name in active_plan["events"]:
        groups = hooks.setdefault(event_name, [])
        if not isinstance(groups, list):
            raise ValueError(f"Existing hooks.{event_name} field must be a JSON array")
        expected_grp = _expected_group(active_plan, event_name, command)
        expected_handler = expected_grp["hooks"][0]
        managed = [
            (g_i, h_i) for g_i, grp in enumerate(groups)
            if isinstance(grp, dict) and isinstance(grp.get("hooks"), list)
            for h_i, h in enumerate(grp["hooks"])
            if is_managed_handler(h, marker=marker, source=source, command=command)
        ]
        if not managed:
            groups.append(expected_grp)
            touched.append(event_name)
            continue
        if len(managed) == 1:
            g_i, h_i = managed[0]
            if groups[g_i]["hooks"][h_i] == expected_handler:
                if len(groups[g_i]["hooks"]) > 1 or groups[g_i] == expected_grp:
                    continue
                groups[g_i] = expected_grp
                touched.append(event_name)
                continue
        first_g, first_h = managed[0]
        groups[first_g]["hooks"][first_h] = deepcopy(expected_handler)
        if len(groups[first_g]["hooks"]) == 1:
            groups[first_g] = expected_grp
        for g_i, h_i in reversed(managed[1:]):
            del groups[g_i]["hooks"][h_i]
            if not groups[g_i]["hooks"]:
                if is_codex and g_i + 1 < len(groups):
                    groups[g_i] = {"hooks": []}
                else:
                    del groups[g_i]
        touched.append(event_name)

    if active_plan.get("format") == "zcode_hooks_events" and was_zcode_enabled is not True and not touched:
        return updated, ("hooks.enabled",)
    return (doc if not touched else updated), tuple(touched)


def plan_uninstall_document(
    doc: dict, *, command: str | dict | None = None, plan: dict | None = None, default_source: str = "claude_code",
) -> tuple[dict, tuple[str, ...]]:
    if not isinstance(doc, dict):
        raise ValueError("Target settings document must be a JSON object")
    active_plan = plan or load_claude_patch_plan()
    if active_plan.get("operation") == "add_named_group_if_absent":
        return _plan_antigravity(doc, None, active_plan, install=False)
    updated = deepcopy(doc)
    hooks = _hooks_container(updated, active_plan, create=False)
    if hooks is None:
        return deepcopy(doc), ()
    marker = str(active_plan.get("marker", "collector/hook_cli.py"))
    source = str(active_plan.get("source") or default_source)
    is_codex = active_plan.get("operation") == "append_group_once"
    touched: list[str] = []
    for event_name in list(hooks.keys()):
        groups = hooks[event_name]
        if not isinstance(groups, list):
            continue
        changed, kept_groups, placeholders = False, [], []
        for group in groups:
            if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                kept = [h for h in group["hooks"] if not is_managed_handler(h, marker=marker, source=source, command=command)]
                if len(kept) != len(group["hooks"]):
                    changed = True
                    if kept:
                        kept_groups.append({**deepcopy(group), "hooks": kept})
                        placeholders.append(False)
                    elif is_codex:
                        kept_groups.append({"hooks": []})
                        placeholders.append(True)
                    continue
            kept_groups.append(group)
            placeholders.append(False)
        while placeholders and placeholders[-1]:
            kept_groups.pop()
            placeholders.pop()
        if changed:
            touched.append(event_name)
            if kept_groups:
                hooks[event_name] = kept_groups
            else:
                del hooks[event_name]
    return (doc if not touched else updated), tuple(touched)


def _reject_symlink_and_non_regular(path: Path, *, allow_missing: bool) -> os.stat_result | None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        if allow_missing:
            return None
        raise
    if stat.S_ISLNK(st.st_mode):
        raise ValueError(f"Refusing symlink path: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Refusing non-regular file path: {path}")
    return st


def _read_regular_bytes(path: Path) -> tuple[bytes, os.stat_result]:
    _reject_symlink_and_non_regular(path, allow_missing=False)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Refusing non-regular file path: {path}")
        fh = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with fh:
        return fh.read(), st


def _fchmod_if_supported(fd: int, mode: int) -> None:
    if hasattr(os, "fchmod"):
        os.fchmod(fd, mode)

def _sync_directory(directory: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)

def _create_timestamped_backup(target_path: Path, raw_bytes: bytes) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    for attempt in range(100):
        candidate = target_path.parent / f"{BACKUP_PREFIX}{ts if attempt == 0 else f'{ts}-{attempt}'}"
        try:
            fd = os.open(candidate, flags, 0o600)
        except FileExistsError:
            continue
        fh = None
        try:
            _fchmod_if_supported(fd, 0o600)
            fh = os.fdopen(fd, "wb")
            with fh:
                fh.write(raw_bytes); fh.flush(); os.fsync(fh.fileno())
            _sync_directory(target_path.parent)
            return candidate
        except BaseException:
            if fh is None:
                os.close(fd)
            candidate.unlink(missing_ok=True)
            raise
    raise RuntimeError("Could not allocate a unique backup filename")

def _atomic_write_bytes(target_path: Path, data: bytes, *, mode: int = 0o600) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_and_non_regular(target_path, allow_missing=True)
    tmp_path: Path | None = None
    try:
        with NamedTemporaryFile(mode="wb", dir=target_path.parent, prefix=".agentmonitor-tmp-", delete=False) as f:
            tmp_path = Path(f.name)
            _fchmod_if_supported(f.fileno(), mode)
            f.write(data); f.flush(); os.fsync(f.fileno())
        _reject_symlink_and_non_regular(target_path, allow_missing=True)
        os.replace(tmp_path, target_path)
        tmp_path = None
        _sync_directory(target_path.parent)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _load_target_json(target_path: Path) -> tuple[dict, bytes | None, os.stat_result | None]:
    if _reject_symlink_and_non_regular(target_path, allow_missing=True) is None:
        return {}, None, None
    raw, st = _read_regular_bytes(target_path)
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid JSON in target settings file: {target_path}") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"Target settings file must contain a JSON object: {target_path}")
    return doc, raw, st


def _finish_write(action: str, target: Path, original: bytes | None, new_bytes: bytes,
                  st: os.stat_result | None, touched: tuple[str, ...], planned, *, apply: bool) -> InstallResult:
    if not touched or not apply:
        return InstallResult(action, target, False, bool(touched), None, touched, planned)
    backup = _create_timestamped_backup(target, original) if original is not None else None
    _atomic_write_bytes(target, new_bytes, mode=stat.S_IMODE(st.st_mode) if st else 0o600)
    return InstallResult(action, target, True, True, backup, touched, planned)


def _run_toml_action(action: str, target: Path, active_plan: dict, command: str | dict | None, *, apply: bool) -> InstallResult:
    st = _reject_symlink_and_non_regular(target, allow_missing=True)
    if action == "uninstall" and st is None:
        return InstallResult("uninstall", target, False, False, None, (), None)
    original = _read_regular_bytes(target)[0] if st is not None else None
    marker, source = str(active_plan.get("marker", "collector/hook_cli.py")), str(active_plan.get("source", "kimi_code"))
    try:
        if action == "install":
            new_bytes, touched = plan_kimi_install_toml(
                original, str(command), events=tuple(active_plan["events"]), marker=marker, source=source,
            )
        else:
            new_bytes, touched = plan_kimi_uninstall_toml(
                original, command=command if isinstance(command, str) else None, marker=marker, source=source,
            )
    except TomlHookError as exc:
        raise ValueError(str(exc)) from exc
    return _finish_write(action, target, original, new_bytes, st, touched, new_bytes.decode("utf-8"), apply=apply)


def _run_dsh_action(action: str, target: Path, command: str | dict | None, *, apply: bool) -> InstallResult:
    return run_dsh_installer_action(
        action, target, command, apply=apply, reject_fn=_reject_symlink_and_non_regular, read_fn=_read_regular_bytes,
        backup_fn=_create_timestamped_backup, write_fn=_atomic_write_bytes, result_cls=InstallResult,
        plan_install_fn=plan_install_document, plan_uninstall_fn=plan_uninstall_document,
    )


def install_agent_hooks(agent: str, target_path: Path | str, command: str | dict, *, apply: bool = False, plan: dict | None = None) -> InstallResult:
    canonical = normalize_agent(agent)
    active_plan, target = plan or load_patch_plan(canonical), Path(target_path)
    if active_plan.get("format") == "dsh_cordis_dual":
        return _run_dsh_action("install", target, command, apply=apply)
    if active_plan.get("format") == "toml_array_of_tables":
        return _run_toml_action("install", target, active_plan, command, apply=apply)
    doc, original, st = _load_target_json(target)
    planned, touched = plan_install_document(doc, command, plan=active_plan, default_source=canonical)
    return _finish_write("install", target, original, (json.dumps(planned, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), st, touched, planned, apply=apply)

def uninstall_agent_hooks(agent: str, target_path: Path | str, *, command: str | dict | None = None, apply: bool = False, plan: dict | None = None) -> InstallResult:
    canonical = normalize_agent(agent)
    active_plan, target = plan or load_patch_plan(canonical), Path(target_path)
    if active_plan.get("format") == "dsh_cordis_dual":
        return _run_dsh_action("uninstall", target, command, apply=apply)
    if active_plan.get("format") == "toml_array_of_tables":
        return _run_toml_action("uninstall", target, active_plan, command, apply=apply)
    doc, original, st = _load_target_json(target)
    if original is None:
        return InstallResult("uninstall", target, False, False, None, (), None)
    planned, touched = plan_uninstall_document(doc, command=command, plan=active_plan, default_source=canonical)
    return _finish_write("uninstall", target, original, (json.dumps(planned, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), st, touched, planned, apply=apply)

def install_claude_hooks(target_path: Path | str, command: str, *, apply: bool = False, plan: dict | None = None) -> InstallResult:
    return install_agent_hooks("claude_code", target_path, command, apply=apply, plan=plan)
def uninstall_claude_hooks(target_path: Path | str, *, command: str | None = None, apply: bool = False, plan: dict | None = None) -> InstallResult:
    return uninstall_agent_hooks("claude_code", target_path, command=command, apply=apply, plan=plan)
def rollback(target_path: Path | str, backup_path: Path | str, *, apply: bool = True) -> InstallResult:
    target, backup = Path(target_path), Path(backup_path)
    target_st = _reject_symlink_and_non_regular(target, allow_missing=True)
    backup_bytes, _ = _read_regular_bytes(backup)
    changed = (_read_regular_bytes(target)[0] if target_st is not None else None) != backup_bytes
    if not apply:
        return InstallResult("rollback", target, False, changed, backup, ())
    _atomic_write_bytes(target, backup_bytes, mode=stat.S_IMODE(target_st.st_mode) if target_st else 0o600)
    return InstallResult("rollback", target, True, changed, backup, ())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m collector.hook_installer",
                                     description="Safe read-only multi-agent hook installer (defaults to --dry-run).")
    sub = parser.add_subparsers(dest="action", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--agent", default="claude_code")
        p.add_argument("--target", type=Path, default=None)
        mode = p.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true")
        mode.add_argument("--apply", action="store_true")

    p_in = sub.add_parser("install")
    add_common(p_in)
    for flag, kw in (("--command", {"default": None}), ("--repo-root", {"type": Path, "default": None}),
                     ("--installed", {"action": "store_true"}), ("--db", {"type": Path, "default": None}),
                     ("--mapping", {"type": Path, "default": None})):
        p_in.add_argument(flag, **kw)
    p_un = sub.add_parser("uninstall")
    add_common(p_un)
    p_un.add_argument("--command", default=None)
    p_rb = sub.add_parser("rollback")
    add_common(p_rb)
    p_rb.add_argument("--backup", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        canonical = normalize_agent(args.agent)
        target = args.target or resolve_default_target(canonical)
        if args.action == "install":
            command: str | dict | None = args.command
            if command is None:
                state_dir, root = Path.home() / DEFAULT_STATE_DIR, Path(__file__).resolve().parents[1]
                resolved_root = None if args.installed else (
                    args.repo_root if args.repo_root is not None else (root if (root / "collector/hook_cli.py").is_file() else None)
                )
                db, mapping = args.db or (state_dir / "outbox.sqlite"), args.mapping or (state_dir / "mapping.json")
                command = (build_zcode_process_handler(resolved_root, db, mapping) if canonical == "zcode"
                           else build_hook_command(canonical, resolved_root, db, mapping))
            result = install_agent_hooks(canonical, target, command, apply=bool(args.apply))
        elif args.action == "uninstall":
            result = uninstall_agent_hooks(canonical, target, command=args.command, apply=bool(args.apply))
        else:
            result = rollback(target, args.backup, apply=bool(args.apply))
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(f"[{'APPLIED' if result.applied else 'DRY-RUN'}] action={result.action} target={result.target_path} changed={result.changed}")
    if result.events_touched:
        print(f"  events: {', '.join(result.events_touched)}")
    if result.backup_path is not None:
        print(f"  backup: {result.backup_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
