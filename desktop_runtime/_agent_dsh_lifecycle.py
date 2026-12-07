"""Dual-file ownership transaction, corrupt-manifest recovery, and installer bridge for DeepSeek Harness."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

from platform_adapters.atomic_fs import atomic_write, timestamped_backup

from ._agent_hooks_dsh import (
    DSH_BRIDGE_MISSING_DETAIL,
    DSH_EVENTS,
    DSH_HOOKS_FILENAME,
    DSH_HOOKS_UNOWNED_DETAIL,
    DSH_MATCHERS,
    DSH_PATCH_DUPLICATED_DETAIL,
    DSH_PATCH_EDITED_DETAIL,
    DSH_PATCH_FILENAME,
    DSH_PATCH_UNOWNED_DETAIL,
    DshHookError,
    has_dsh_hook_bridge,
    inspect_dsh_cordis_patch,
    is_empty_cordis_seq,
    rewrite_dsh_cordis_patch,
)

DSH_PATCH_PLAN: dict = {
    "agent": "deepseek_harness",
    "source": "deepseek_harness",
    "format": "dsh_cordis_dual",
    "marker": "collector/hook_cli.py",
    "events": list(DSH_EVENTS),
    "matcher_events": sorted(DSH_MATCHERS),
    "flat_group": {"hooks": [{"type": "command", "command": "", "timeout": 2}]},
    "matcher_group": {"matcher": "*", "hooks": [{"type": "command", "command": "", "timeout": 2}]},
}


def _digest(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def validate_dsh_ownership_record(patch_path: Path, hooks_path: Path, record: object) -> str:
    if record is None:
        return "none"
    if not isinstance(record, dict):
        return "corrupt"
    rec_path = record.get("path")
    if not isinstance(rec_path, str) or not rec_path:
        return "corrupt"
    if rec_path != str(patch_path):
        raise DshHookError("Agent config directory changed. Restore the recorded path before editing hooks.")
    if record.get("hooks_path") != str(hooks_path):
        return "corrupt"
    cmd, rec_digest, slots = record.get("command"), record.get("digest"), record.get("slots")
    reg = record.get("registered_at")
    if (not isinstance(cmd, str) or not cmd or rec_digest != _digest(cmd.encode())
            or not isinstance(slots, dict) or not slots or not isinstance(reg, str)):
        return "corrupt"
    try:
        datetime.fromisoformat(reg.removesuffix("Z") + ("+00:00" if reg.endswith("Z") else ""))
    except ValueError:
        return "corrupt"
    for ev, entry in slots.items():
        if not isinstance(ev, str) or not isinstance(entry, dict) or entry.get("index") != 0:
            return "corrupt"
        grp = entry.get("group")
        sub = grp.get("hooks") if isinstance(grp, dict) else None
        if not isinstance(sub, list) or len(sub) != 1 or not isinstance(sub[0], dict):
            return "corrupt"
        if sub[0].get("type") != "command" or sub[0].get("command") != cmd:
            return "corrupt"
    return "valid"


def has_live_dsh_instance_hooks(patch_path: Path, state_file: Path, expected_cmd: str) -> bool:
    """Detect live instance-owned DSH hooks on disk when managed-hooks.json is corrupt."""
    from ._agent_hooks import hook_groups, plain_file, read_document
    from ._agent_ownership import has_instance_hooks_json

    hooks_path = patch_path.with_name(DSH_HOOKS_FILENAME)
    try:
        if plain_file(hooks_path):
            _, doc = read_document(hooks_path)
            groups = hook_groups(doc, "deepseek_harness")
            if has_instance_hooks_json("deepseek_harness", groups, state_file, expected_cmd):
                return True
    except Exception:
        pass
    return False


def _inspect_hooks_file(
    hooks_path: Path, desired: dict, *, owned: bool, state_file: Path, command: str,
) -> tuple[bytes | None, list[str], bool]:
    from ._agent_hooks import hook_groups, read_document
    from ._agent_ownership import is_instance_handler

    raw, doc = read_document(hooks_path)
    if raw is None:
        return None, list(desired.keys()), True
    if set(doc.keys()) - {"hooks"}:
        if owned:
            raise DshHookError("A managed hook was edited, moved, or duplicated. Restore it before retrying.")
        raise DshHookError(DSH_HOOKS_UNOWNED_DETAIL)
    groups = hook_groups(doc, "deepseek_harness")
    only_ours = True
    for items in groups.values():
        if not isinstance(items, list):
            only_ours = False
            continue
        for grp in items:
            sub = grp.get("hooks") if isinstance(grp, dict) else None
            if not (isinstance(sub, list) and len(sub) == 1 and is_instance_handler("deepseek_harness", sub[0], state_file, command)):
                only_ours = False
    if not owned:
        if groups:
            raise DshHookError(DSH_HOOKS_UNOWNED_DETAIL)
        return raw, list(desired.keys()), True
    if set(groups.keys()) - set(desired.keys()):
        raise DshHookError("A managed hook was edited, moved, or duplicated. Restore it before retrying.")
    missing: list[str] = []
    for ev, exp_grp in desired.items():
        if ev not in groups or not groups[ev]:
            missing.append(ev)
        elif groups[ev] != [exp_grp]:
            raise DshHookError("A managed hook was edited, moved, or duplicated. Restore it before retrying.")
    return raw, missing, only_ours


def _write_dsh_files(
    mgr, journal: dict, patch_path: Path, hooks_path: Path, patch_raw: bytes | None,
    new_patch_bytes: bytes | None, hooks_raw: bytes | None, new_hooks_bytes: bytes | None,
    record: dict | None, *, force_manifest: bool = False,
) -> None:
    from ._agent_hooks import json_bytes, plain_file, read_raw_file

    patch_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if read_raw_file(patch_path) != patch_raw or read_raw_file(hooks_path) != hooks_raw:
        raise DshHookError("Hook configuration changed during the update. Retry after the agent finishes editing.")

    patch_changed = (new_patch_bytes is None and patch_raw is not None) or (
        new_patch_bytes is not None and _digest(patch_raw) != _digest(new_patch_bytes)
    )
    hooks_changed = (new_hooks_bytes is None and hooks_raw is not None) or (
        new_hooks_bytes is not None and _digest(hooks_raw) != _digest(new_hooks_bytes)
    )
    if not patch_changed and not hooks_changed:
        if force_manifest or journal["agents"].get("deepseek_harness") != record:
            mgr._write_manifest_only(journal, "deepseek_harness", record)
        return

    if new_hooks_bytes is not None and hooks_changed:
        if hooks_raw is not None:
            timestamped_backup(hooks_path)
        atomic_write(hooks_path, new_hooks_bytes)
        os.chmod(hooks_path, 0o600)

    if plain_file(mgr.manifest):
        timestamped_backup(mgr.manifest)
    clean_journal = {"agents": journal["agents"]}
    pending = {
        "agent": "deepseek_harness", "path": str(patch_path),
        "before": _digest(patch_raw), "after": _digest(new_patch_bytes), "record": record,
    }
    atomic_write(mgr.manifest, json_bytes({**clean_journal, "pending": pending}))

    if patch_changed:
        if new_patch_bytes is None:
            patch_path.unlink(missing_ok=True)
        else:
            if patch_raw is not None:
                timestamped_backup(patch_path)
            prev_mode = stat.S_IMODE(patch_path.stat().st_mode) if patch_raw is not None and patch_path.exists() else 0o600
            atomic_write(patch_path, new_patch_bytes)
            os.chmod(patch_path, prev_mode)

    if new_hooks_bytes is None and hooks_raw is not None:
        hooks_path.unlink(missing_ok=True)

    mgr._record(clean_journal["agents"], "deepseek_harness", record)
    atomic_write(mgr.manifest, json_bytes(clean_journal))


def apply_dsh_agent(mgr, action: str, journal: dict, manifest_corrupt: bool, record: object, installed: bool) -> dict:
    """Execute enable/check/repair/disable lifecycle for DeepSeek Harness inside AgentManager lock."""
    from ._agent_hooks import HookConflict, json_bytes, read_raw_file
    from ._agent_ownership import CORRUPT_MANIFEST_DETAIL, CORRUPT_RECORD_DETAIL, schema_drifted

    agent = "deepseek_harness"
    patch_path = mgr.paths[agent]
    hooks_path = patch_path.with_name(DSH_HOOKS_FILENAME)
    command, desired = mgr._command_and_desired(agent)
    desired_hooks_bytes = json_bytes({"hooks": {ev: [grp] for ev, grp in desired.items()}})

    try:
        rec_state = validate_dsh_ownership_record(patch_path, hooks_path, record)
        patch_raw = read_raw_file(patch_path)

        if rec_state == "corrupt":
            has_live = has_live_dsh_instance_hooks(patch_path, mgr.state_file, command)
            patch_state, _ = inspect_dsh_cordis_patch(patch_raw, hooks_path)
            from_manifest = manifest_corrupt or (isinstance(record, dict) and record.get("corrupt_manifest") is True)
            detail = CORRUPT_MANIFEST_DETAIL if from_manifest else CORRUPT_RECORD_DETAIL
            if action in ("check", "enable"):
                return mgr._status(
                    agent, installed, "error", detail,
                    "Choose Repair to rebuild ownership metadata, or Disable to remove managed hooks.",
                    owned=bool(has_live or patch_state == "exact" or record is not None), repair=True,
                )
            hooks_raw = read_raw_file(hooks_path)
            if action == "disable":
                new_patch, p_changed = rewrite_dsh_cordis_patch(
                    patch_raw, hooks_path, install=False, allow_replace_tampered=(patch_state == "duplicated"),
                )
                existed_before = record.get("patch_existed_before", True) if isinstance(record, dict) else True
                patch_target = None if (p_changed and not new_patch.strip() and not existed_before) else (
                    new_patch if p_changed else patch_raw
                )
                _write_dsh_files(
                    mgr, journal, patch_path, hooks_path, patch_raw, patch_target,
                    hooks_raw, None if (hooks_raw is not None and has_live) else hooks_raw, None, force_manifest=True,
                )
                return mgr._inactive(agent, mgr._installed(agent))
            if not mgr._helper_ready():
                raise HookConflict("Hook helper is unavailable. Restore the packaged helper and retry.")
            if not installed and not has_live:
                mgr._write_manifest_only(journal, agent, None)
                return mgr._inactive(agent, False)
            if not has_dsh_hook_bridge(patch_path.parent, mgr.home, mgr.env, platform=mgr.platform):
                raise HookConflict(DSH_BRIDGE_MISSING_DETAIL)
            new_patch, _ = rewrite_dsh_cordis_patch(patch_raw, hooks_path, install=True, allow_replace_tampered=True)
            slots = {ev: {"index": 0, "group": grp} for ev, grp in desired.items()}
            prev_existed = (
                record.get("patch_existed_before")
                if isinstance(record, dict) and isinstance(record.get("patch_existed_before"), bool)
                else (patch_raw is not None and patch_state == "missing")
            )
            new_rec = {
                "path": str(patch_path), "hooks_path": str(hooks_path), "command": command,
                "digest": _digest(command.encode()), "patch_digest": _digest(new_patch),
                "hooks_digest": _digest(desired_hooks_bytes), "patch_existed_before": bool(prev_existed),
                "slots": slots, "registered_at": datetime.now(timezone.utc).isoformat(),
            }
            _write_dsh_files(
                mgr, journal, patch_path, hooks_path, patch_raw, new_patch,
                hooks_raw, desired_hooks_bytes, new_rec, force_manifest=True,
            )
            return mgr._finish_connected_status(agent, patch_path, {}, new_rec, True)

        owned = rec_state == "valid"
        if action == "disable" and not owned:
            return mgr._inactive(agent, installed)
        if not installed and not owned:
            return mgr._inactive(agent, installed)

        patch_state, _ = inspect_dsh_cordis_patch(patch_raw, hooks_path)
        if patch_state == "duplicated":
            raise HookConflict(DSH_PATCH_DUPLICATED_DETAIL)
        if patch_state == "tampered":
            raise HookConflict(DSH_PATCH_EDITED_DETAIL if owned else DSH_PATCH_UNOWNED_DETAIL)
        if not owned and patch_state == "exact":
            raise HookConflict(DSH_PATCH_UNOWNED_DETAIL)

        hooks_raw, missing_hooks, _ = _inspect_hooks_file(
            hooks_path, desired, owned=owned, state_file=mgr.state_file, command=command,
        )
        missing = list(missing_hooks)
        if owned and patch_state == "missing":
            missing.append(DSH_PATCH_FILENAME)
        drifted = owned and schema_drifted(record, command, desired)

        if action == "disable":
            new_patch, p_changed = rewrite_dsh_cordis_patch(
                patch_raw, hooks_path, install=False, restore_empty_seq=bool(record.get("patch_empty_seq")),
            )
            existed_before = bool(record.get("patch_existed_before", True))
            patch_target = None if (not new_patch.strip() and not existed_before) else (
                new_patch if p_changed else patch_raw
            )
            _write_dsh_files(mgr, journal, patch_path, hooks_path, patch_raw, patch_target, hooks_raw, None, None)
            return mgr._inactive(agent, mgr._installed(agent))

        if action in ("enable", "repair"):
            if not mgr._helper_ready():
                raise HookConflict("Hook helper is unavailable. Restore the packaged helper and retry.")
            if owned and action == "enable" and (missing or drifted):
                return mgr._needs_repair(agent, installed, missing, upgrade=drifted and record["command"] == command)
            if not has_dsh_hook_bridge(patch_path.parent, mgr.home, mgr.env, platform=mgr.platform):
                raise HookConflict(DSH_BRIDGE_MISSING_DETAIL)
            if not owned or missing or drifted:
                was_empty_seq = bool(record.get("patch_empty_seq")) if owned else is_empty_cordis_seq(patch_raw)
                new_patch, _ = rewrite_dsh_cordis_patch(patch_raw, hooks_path, install=True)
                existed_before = bool(record.get("patch_existed_before")) if owned else (patch_raw is not None)
                slots = {ev: {"index": 0, "group": grp} for ev, grp in desired.items()}
                record = {
                    "path": str(patch_path), "hooks_path": str(hooks_path), "command": command,
                    "digest": _digest(command.encode()), "patch_digest": _digest(new_patch),
                    "hooks_digest": _digest(desired_hooks_bytes), "patch_existed_before": existed_before,
                    "patch_empty_seq": was_empty_seq,
                    "slots": slots, "registered_at": datetime.now(timezone.utc).isoformat(),
                }
                _write_dsh_files(
                    mgr, journal, patch_path, hooks_path, patch_raw, new_patch,
                    hooks_raw, desired_hooks_bytes, record,
                )
                owned = True
                missing, drifted = [], False

        if not owned:
            return mgr._inactive(agent, installed)
        if missing and action == "check":
            return mgr._needs_repair(agent, installed, missing)
        if drifted or not mgr._helper_ready():
            return mgr._needs_repair(
                agent, installed, [], upgrade=drifted and record["command"] == command and mgr._helper_ready(),
            )
        if not has_dsh_hook_bridge(patch_path.parent, mgr.home, mgr.env, platform=mgr.platform):
            raise HookConflict(DSH_BRIDGE_MISSING_DETAIL)
        return mgr._finish_connected_status(agent, patch_path, {}, record, installed)
    except DshHookError as exc:
        raise HookConflict(str(exc)) from exc


def run_dsh_installer_action(
    action: str, target: Path, command: str | dict | None, *, apply: bool,
    reject_fn, read_fn, backup_fn, write_fn, result_cls, plan_install_fn, plan_uninstall_fn,
):
    """Bridge collector.hook_installer install/uninstall for DeepSeek Harness dual-file setup."""
    hooks_target = target.with_name(DSH_HOOKS_FILENAME)
    p_st = reject_fn(target, allow_missing=True)
    h_st = reject_fn(hooks_target, allow_missing=True)
    if action == "uninstall" and p_st is None and h_st is None:
        return result_cls("uninstall", target, False, False, None, (), None)
    p_orig = read_fn(target)[0] if p_st is not None else None
    h_orig = read_fn(hooks_target)[0] if h_st is not None else None
    h_doc = json.loads(h_orig.decode("utf-8-sig")) if h_orig is not None else {}
    if not isinstance(h_doc, dict):
        raise ValueError(f"Target hooks file must contain a JSON object: {hooks_target}")
    try:
        if action == "install":
            if not has_dsh_hook_bridge(target.parent, Path.home(), os.environ, platform=sys.platform):
                raise DshHookError(DSH_BRIDGE_MISSING_DETAIL)
            planned_hooks, ev_touched = plan_install_fn(
                h_doc, str(command), plan=DSH_PATCH_PLAN, default_source="deepseek_harness",
            )
            new_patch, p_changed = rewrite_dsh_cordis_patch(p_orig, hooks_target, install=True)
            touched = ev_touched or ((DSH_PATCH_FILENAME,) if p_changed else ())
            if not touched or not apply:
                return result_cls("install", target, False, bool(touched), None, touched, new_patch.decode("utf-8"))
            h_bytes = (json.dumps(planned_hooks, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            if h_orig != h_bytes:
                if h_orig is not None:
                    backup_fn(hooks_target, h_orig)
                write_fn(hooks_target, h_bytes, mode=0o600)
            p_bak = backup_fn(target, p_orig) if (p_orig is not None and p_changed) else None
            if p_changed or p_orig is None:
                write_fn(target, new_patch, mode=stat.S_IMODE(p_st.st_mode) if p_st else 0o600)
            return result_cls("install", target, True, True, p_bak, touched, new_patch.decode("utf-8"))

        planned_hooks, ev_touched = plan_uninstall_fn(
            h_doc, command=command if isinstance(command, str) else None,
            plan=DSH_PATCH_PLAN, default_source="deepseek_harness",
        )
        new_patch, p_changed = rewrite_dsh_cordis_patch(p_orig, hooks_target, install=False)
        touched = ev_touched or ((DSH_PATCH_FILENAME,) if p_changed else ())
        if not touched or not apply:
            return result_cls("uninstall", target, False, bool(touched), None, touched, new_patch.decode("utf-8"))
        p_bak = backup_fn(target, p_orig) if (p_orig is not None and p_changed) else None
        if p_changed:
            write_fn(target, new_patch, mode=stat.S_IMODE(p_st.st_mode) if p_st else 0o600)
        if h_orig is not None:
            backup_fn(hooks_target, h_orig)
            if not planned_hooks.get("hooks"):
                hooks_target.unlink(missing_ok=True)
            else:
                write_fn(hooks_target, (json.dumps(planned_hooks, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), mode=0o600)
        return result_cls("uninstall", target, True, True, p_bak, touched, new_patch.decode("utf-8"))
    except DshHookError as exc:
        raise ValueError(str(exc)) from exc
