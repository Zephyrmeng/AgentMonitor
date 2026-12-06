"""Declarative, atomic, backup-and-rollback installer for Claude Code read-only hooks."""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import stat
import sys
from tempfile import NamedTemporaryFile

CLAUDE_PLAN_PATH = Path(__file__).resolve().parent / "install_plan/claude_hooks_patch_plan.json"
DEFAULT_STATE_DIR = Path("Library/Application Support/AgentMonitor-P0")
BACKUP_PREFIX = ".agentmonitor-backup-"


@dataclass(frozen=True)
class InstallResult:
    action: str
    target_path: Path
    applied: bool
    changed: bool
    backup_path: Path | None
    events_touched: tuple[str, ...]
    planned_document: dict | None = None


def load_claude_patch_plan(plan_path: Path = CLAUDE_PLAN_PATH) -> dict:
    """Load the declarative Claude Code hook patch plan."""
    data = json.loads(Path(plan_path).read_bytes().decode("utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        raise ValueError("Invalid Claude hook patch plan")
    return data


def build_claude_hook_command(
    repo_root: Path | None, db_path: Path, mapping_path: Path, *, python_executable: str | Path | None = None,
) -> str:
    """Build a fail-open read-only command matching the collector hook CLI convention."""
    py = str(python_executable or sys.executable)
    if repo_root is not None:
        script = str(Path(repo_root) / "collector/hook_cli.py")
        argv = [py, "-IB", script, "claude_code", str(db_path), str(mapping_path)]
    else:
        argv = [py, "-IB", "-m", "collector.hook_cli", "claude_code", str(db_path), str(mapping_path)]
    cmd = shlex.join(argv)
    return cmd + " 2>/dev/null || printf '%s\\n' '{}'"


def _command_argv_prefix(command: str) -> list[str]:
    try:
        tokens = shlex.split(command.split("||", 1)[0])
    except ValueError:
        return []
    return [tok for tok in tokens if not tok.startswith(("2>", "1>", ">"))]


def is_managed_handler(
    handler: object, *, marker: str = "collector/hook_cli.py", source: str = "claude_code",
    command: str | None = None,
) -> bool:
    """Identify whether a Claude Code hook handler belongs to Agent Monitor."""
    if not isinstance(handler, dict) or handler.get("type") != "command":
        return False
    raw = handler.get("command")
    if not isinstance(raw, str) or not raw:
        return False
    if command is not None and raw == command:
        return True
    argv = _command_argv_prefix(raw)
    for idx in range(len(argv) - 1):
        normalized = argv[idx].replace("\\", "/")
        if (normalized == marker or normalized.endswith("/" + marker)) and argv[idx + 1] == source:
            return True
        if idx >= 1 and argv[idx - 1] == "-m" and argv[idx] == "collector.hook_cli" and argv[idx + 1] == source:
            return True
    return False


def _expected_group(plan: dict, event_name: str, command: str) -> dict:
    template = deepcopy(plan["matcher_group"] if event_name in set(plan.get("matcher_events", ()))
                        else plan["flat_group"])
    template["hooks"][0]["command"] = command
    return template


def plan_install_document(doc: dict, command: str, *, plan: dict | None = None) -> tuple[dict, tuple[str, ...]]:
    """Return an idempotently patched copy of Claude settings.json and touched event names."""
    if not isinstance(doc, dict):
        raise ValueError("Claude settings document must be a JSON object")
    if not isinstance(command, str) or not command.strip():
        raise ValueError("Hook command must be a non-empty string")
    active_plan = plan or load_claude_patch_plan()
    marker = str(active_plan.get("marker", "collector/hook_cli.py"))
    source = str(active_plan.get("source", "claude_code"))

    updated = deepcopy(doc)
    hooks = updated.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("Existing 'hooks' field must be a JSON object")

    touched: list[str] = []
    for event_name in active_plan["events"]:
        groups = hooks.setdefault(event_name, [])
        if not isinstance(groups, list):
            raise ValueError(f"Existing hooks.{event_name} field must be a JSON array")
        expected_grp = _expected_group(active_plan, event_name, command)
        expected_handler = expected_grp["hooks"][0]

        managed_positions = [
            (g_idx, h_idx)
            for g_idx, group in enumerate(groups)
            if isinstance(group, dict) and isinstance(group.get("hooks"), list)
            for h_idx, handler in enumerate(group["hooks"])
            if is_managed_handler(handler, marker=marker, source=source, command=command)
        ]
        if not managed_positions:
            groups.append(expected_grp)
            touched.append(event_name)
            continue
        if len(managed_positions) == 1:
            g_idx, h_idx = managed_positions[0]
            group = groups[g_idx]
            if group["hooks"][h_idx] == expected_handler:
                if len(group["hooks"]) > 1 or group == expected_grp:
                    continue
                groups[g_idx] = expected_grp
                touched.append(event_name)
                continue

        first_g, first_h = managed_positions[0]
        groups[first_g]["hooks"][first_h] = deepcopy(expected_handler)
        if len(groups[first_g]["hooks"]) == 1:
            groups[first_g] = expected_grp
        for g_idx, h_idx in reversed(managed_positions[1:]):
            del groups[g_idx]["hooks"][h_idx]
            if not groups[g_idx]["hooks"]:
                del groups[g_idx]
        touched.append(event_name)

    return (doc if not touched else updated), tuple(touched)


def plan_uninstall_document(
    doc: dict, *, command: str | None = None, plan: dict | None = None,
) -> tuple[dict, tuple[str, ...]]:
    """Return a copy of Claude settings.json with Agent Monitor hooks removed idempotently."""
    if not isinstance(doc, dict):
        raise ValueError("Claude settings document must be a JSON object")
    if "hooks" not in doc:
        return deepcopy(doc), ()
    if not isinstance(doc["hooks"], dict):
        raise ValueError("Existing 'hooks' field must be a JSON object")
    active_plan = plan or load_claude_patch_plan()
    marker = str(active_plan.get("marker", "collector/hook_cli.py"))
    source = str(active_plan.get("source", "claude_code"))

    updated = deepcopy(doc)
    hooks = updated["hooks"]
    touched: list[str] = []
    for event_name in list(hooks.keys()):
        groups = hooks[event_name]
        if not isinstance(groups, list):
            continue
        event_changed, kept_groups = False, []
        for group in groups:
            if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                kept = [h for h in group["hooks"]
                        if not is_managed_handler(h, marker=marker, source=source, command=command)]
                if len(kept) != len(group["hooks"]):
                    event_changed = True
                    if kept:
                        new_group = deepcopy(group)
                        new_group["hooks"] = kept
                        kept_groups.append(new_group)
                    continue
            kept_groups.append(group)
        if event_changed:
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
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Refusing non-regular file path: {path}")
        fh = os.fdopen(fd, "rb")
        with fh:
            return fh.read(), st
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass


def _sync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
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
            os.fchmod(fd, 0o600)
            fh = os.fdopen(fd, "wb")
            with fh:
                fh.write(raw_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            _sync_directory(target_path.parent)
            return candidate
        except BaseException:
            if fh is None:
                try:
                    os.close(fd)
                except OSError:
                    pass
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
            os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        _reject_symlink_and_non_regular(target_path, allow_missing=True)
        os.replace(tmp_path, target_path)
        tmp_path = None
        _sync_directory(target_path.parent)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _serialize_json(doc: dict) -> bytes:
    return (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _load_target_json(target_path: Path) -> tuple[dict, bytes | None, os.stat_result | None]:
    if _reject_symlink_and_non_regular(target_path, allow_missing=True) is None:
        return {}, None, None
    raw, st = _read_regular_bytes(target_path)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid JSON in target settings file: {target_path}") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"Target settings file must contain a JSON object: {target_path}")
    return doc, raw, st


def install_claude_hooks(
    target_path: Path | str, command: str, *, apply: bool = False, plan: dict | None = None,
) -> InstallResult:
    """Install Agent Monitor read-only hooks into Claude Code settings.json."""
    target = Path(target_path)
    doc, original_bytes, st = _load_target_json(target)
    planned, touched = plan_install_document(doc, command, plan=plan)
    if not touched or not apply:
        return InstallResult("install", target, False, bool(touched), None, touched, planned)
    backup_path = _create_timestamped_backup(target, original_bytes) if original_bytes is not None else None
    _atomic_write_bytes(target, _serialize_json(planned), mode=stat.S_IMODE(st.st_mode) if st else 0o600)
    return InstallResult("install", target, True, True, backup_path, touched, planned)


def uninstall_claude_hooks(
    target_path: Path | str, *, command: str | None = None, apply: bool = False, plan: dict | None = None,
) -> InstallResult:
    """Remove only Agent Monitor hooks from Claude Code settings.json."""
    target = Path(target_path)
    doc, original_bytes, st = _load_target_json(target)
    if original_bytes is None:
        return InstallResult("uninstall", target, False, False, None, (), None)
    planned, touched = plan_uninstall_document(doc, command=command, plan=plan)
    if not touched or not apply:
        return InstallResult("uninstall", target, False, bool(touched), None, touched, planned)
    backup_path = _create_timestamped_backup(target, original_bytes)
    _atomic_write_bytes(target, _serialize_json(planned), mode=stat.S_IMODE(st.st_mode) if st else 0o600)
    return InstallResult("uninstall", target, True, True, backup_path, touched, planned)


def rollback(target_path: Path | str, backup_path: Path | str, *, apply: bool = True) -> InstallResult:
    """Restore target_path byte-for-byte from a previously created backup file."""
    target, backup = Path(target_path), Path(backup_path)
    target_st = _reject_symlink_and_non_regular(target, allow_missing=True)
    backup_bytes, _ = _read_regular_bytes(backup)
    current_bytes = _read_regular_bytes(target)[0] if target_st is not None else None
    changed = current_bytes != backup_bytes
    if not apply:
        return InstallResult("rollback", target, False, changed, backup, ())
    _atomic_write_bytes(target, backup_bytes, mode=stat.S_IMODE(target_st.st_mode) if target_st else 0o600)
    return InstallResult("rollback", target, True, changed, backup, ())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m collector.hook_installer",
        description="Safe read-only Claude Code hook installer (defaults to --dry-run).",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--target", type=Path, required=True, help="Target Claude Code settings.json path")
        mode_group = p.add_mutually_exclusive_group()
        mode_group.add_argument("--dry-run", action="store_true", help="Preview changes without writing (default)")
        mode_group.add_argument("--apply", action="store_true", help="Actually write target after 0600 backup")

    p_install = sub.add_parser("install", help="Install read-only Claude Code hooks")
    add_common(p_install)
    p_install.add_argument("--command", default=None, help="Explicit hook command override")
    p_install.add_argument("--repo-root", type=Path, default=None, help="Source checkout root (omit to auto-detect or use installed module)")
    p_install.add_argument("--installed", action="store_true", help="Invoke installed module via `python -IB -m collector.hook_cli`")
    p_install.add_argument("--db", type=Path, default=None)
    p_install.add_argument("--mapping", type=Path, default=None)

    p_uninstall = sub.add_parser("uninstall", help="Uninstall Agent Monitor hooks while preserving user hooks")
    add_common(p_uninstall)
    p_uninstall.add_argument("--command", default=None, help="Explicit hook command to match")

    p_rollback = sub.add_parser("rollback", help="Restore settings.json from a backup file")
    add_common(p_rollback)
    p_rollback.add_argument("--backup", type=Path, required=True, help="Backup file path to restore")

    args = parser.parse_args(argv)
    apply_changes = bool(args.apply)
    try:
        if args.action == "install":
            command = args.command
            if command is None:
                state_dir = Path.home() / DEFAULT_STATE_DIR
                candidate_root = Path(__file__).resolve().parents[1]
                resolved_root = None if args.installed else (
                    args.repo_root if args.repo_root is not None
                    else (candidate_root if (candidate_root / "collector/hook_cli.py").is_file() else None)
                )
                command = build_claude_hook_command(
                    resolved_root, args.db or (state_dir / "outbox.sqlite"),
                    args.mapping or (state_dir / "mapping.json"),
                )
            result = install_claude_hooks(args.target, command, apply=apply_changes)
        elif args.action == "uninstall":
            result = uninstall_claude_hooks(args.target, command=args.command, apply=apply_changes)
        else:
            result = rollback(args.target, args.backup, apply=apply_changes)
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print(f"[{'APPLIED' if result.applied else 'DRY-RUN'}] action={result.action} "
          f"target={result.target_path} changed={result.changed}")
    if result.events_touched:
        print(f"  events: {', '.join(result.events_touched)}")
    if result.backup_path is not None:
        print(f"  backup: {result.backup_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
