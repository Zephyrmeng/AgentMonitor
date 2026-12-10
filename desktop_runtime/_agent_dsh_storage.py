"""Disk mutation helpers and CLI installer bridge for DeepSeek Harness Cordis patches."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

from platform_adapters.atomic_fs import atomic_write, timestamped_backup

from ._agent_dsh_discovery import (
    inspect_dsh_observer_cordis_patch,
    rewrite_dsh_observer_cordis_patch,
    stage_dsh_observer_plugin,
)
from ._agent_dsh_profiles import clean_legacy_root_cordis_patch
from ._route_config import mirror_private_backup, route_config_path
from ._agent_hooks_dsh import (
    DSH_BRIDGE_MISSING_DETAIL,
    DSH_EVENTS,
    DSH_HOOKS_FILENAME,
    DSH_MATCHERS,
    DSH_PATCH_FILENAME,
    DSH_PATCH_DUPLICATED_DETAIL, DSH_PATCH_EDITED_DETAIL, DSH_PATCH_UNOWNED_DETAIL,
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


def digest_bytes(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def managed_profiles(record: object) -> dict[Path, dict]:
    patches = record.get("managed_patches") if isinstance(record, dict) else None
    return {
        Path(item["patch_path"]).resolve(): item for item in patches
        if isinstance(item, dict) and isinstance(item.get("patch_path"), str)
    } if isinstance(patches, list) else {}


def remove_owned_dsh_hooks(hooks_path: Path, expected_groups: dict) -> None:
    """Remove a shared file only when its entire document matches owned groups."""
    from ._agent_hooks import read_raw_file

    if not expected_groups:
        return
    raw = read_raw_file(hooks_path)
    if raw is None:
        return
    try:
        doc = json.loads(raw)
    except ValueError:
        return
    if doc == {"hooks": {event: [group] for event, group in expected_groups.items()}}:
        timestamped_backup(hooks_path)
        hooks_path.unlink(missing_ok=True)


def preflight_profile_patch(patch_path: Path, hooks_path: Path, *, owned: bool) -> None:
    from ._agent_hooks import read_raw_file

    state, _ = inspect_dsh_cordis_patch(read_raw_file(patch_path), hooks_path)
    if state == "duplicated":
        raise DshHookError(DSH_PATCH_DUPLICATED_DETAIL)
    if state == "tampered":
        raise DshHookError(DSH_PATCH_EDITED_DETAIL if owned else DSH_PATCH_UNOWNED_DETAIL)
    if state == "exact" and not owned:
        raise DshHookError(DSH_PATCH_UNOWNED_DETAIL)


def preflight_observer_patch(patch_path, plugin_dir, route_path, *, managed=False, adopt_exact=False):
    from ._agent_hooks import read_raw_file

    state, _ = inspect_dsh_observer_cordis_patch(read_raw_file(patch_path), plugin_dir, route_path)
    if state == "duplicated":
        raise DshHookError(DSH_PATCH_DUPLICATED_DETAIL)
    if state == "tampered":
        raise DshHookError(DSH_PATCH_EDITED_DETAIL if managed else DSH_PATCH_UNOWNED_DETAIL)
    if state == "exact" and not (managed or adopt_exact):
        raise DshHookError(DSH_PATCH_UNOWNED_DETAIL)


def legacy_profile_patches(dsh_home):
    from ._agent_hooks import plain_file

    profiles_dir = dsh_home / "profiles"
    if profiles_dir.is_dir() and not profiles_dir.is_symlink():
        for profile in profiles_dir.iterdir():
            patch = profile / DSH_PATCH_FILENAME
            if profile.is_dir() and not profile.is_symlink() and plain_file(patch):
                yield patch


def remove_profile_patch_entry(
    prof_patch: Path, hooks_path: Path, *, existed_before: bool = True,
    empty_seq: bool = False, allow_tampered: bool = False,
) -> None:
    from ._agent_hooks import read_raw_file

    raw = read_raw_file(prof_patch)
    if raw is None:
        return
    st, _ = inspect_dsh_cordis_patch(raw, hooks_path)
    if st == "missing":
        return
    new_bytes, changed = rewrite_dsh_cordis_patch(
        raw, hooks_path, install=False,
        allow_replace_tampered=(allow_tampered or st == "duplicated"),
        restore_empty_seq=empty_seq,
    )
    if not changed:
        return
    if not new_bytes.strip() and not existed_before:
        prof_patch.unlink(missing_ok=True)
        return
    timestamped_backup(prof_patch)
    prev_mode = stat.S_IMODE(prof_patch.stat().st_mode) if prof_patch.exists() else 0o600
    atomic_write(prof_patch, new_bytes)
    os.chmod(prof_patch, prev_mode)


def remove_observer_patch_entry(
    prof_patch: Path, plugin_dir: Path, route_path: Path, *, existed_before: bool = True,
    empty_seq: bool = False, allow_tampered: bool = False, data_dir: Path | None = None,
) -> None:
    from ._agent_hooks import read_raw_file

    raw = read_raw_file(prof_patch)
    if raw is None:
        return
    st, _ = inspect_dsh_observer_cordis_patch(raw, plugin_dir, route_path)
    if st == "missing":
        return
    new_bytes, changed = rewrite_dsh_observer_cordis_patch(
        raw, plugin_dir, route_path, install=False,
        allow_replace_tampered=(allow_tampered or st == "duplicated"),
        restore_empty_seq=empty_seq,
    )
    if not changed:
        return
    if data_dir is not None:
        mirror_private_backup(data_dir, "deepseek_harness", prof_patch, raw)
    if not new_bytes.strip() and not existed_before:
        prof_patch.unlink(missing_ok=True)
        return
    timestamped_backup(prof_patch)
    prev_mode = stat.S_IMODE(prof_patch.stat().st_mode) if prof_patch.exists() else 0o600
    atomic_write(prof_patch, new_bytes)
    if os.name == "posix":
        os.chmod(prof_patch, prev_mode)


def cleanup_all_dsh_hook_artifacts(
    dsh_home: Path, root_patch: Path, hooks_path: Path, record: dict | None, *,
    allow_tampered: bool = False, data_dir: Path | None = None,
) -> None:
    mode = record.get("mode") if record is not None else None
    observer = mode == "dsh_observer"
    if mode == "passive_projcache":
        return
    if not observer:
        clean_legacy_root_cordis_patch(root_patch, hooks_path, legacy_record=record, allow_tampered=allow_tampered)
    metadata = managed_profiles(record)
    targets = {key: Path(item["patch_path"]) for key, item in metadata.items()}
    if allow_tampered:
        targets.update((patch.resolve(), patch) for patch in legacy_profile_patches(dsh_home))
    for key, prof_patch in sorted(targets.items(), key=lambda entry: str(entry[0])):
        if prof_patch.parent.is_symlink() or prof_patch.parent.parent.is_symlink():
            continue
        item = metadata.get(key, {})
        existed, empty_seq = item.get("patch_existed_before", True), item.get("patch_empty_seq", False)
        if observer:
            remove_observer_patch_entry(
                prof_patch, Path(record["plugin_dir"]), Path(record["route_path"]), existed_before=existed,
                empty_seq=empty_seq, allow_tampered=allow_tampered, data_dir=data_dir,
            )
        else:
            remove_profile_patch_entry(
                prof_patch, hooks_path, existed_before=existed, empty_seq=empty_seq, allow_tampered=allow_tampered,
            )
    if record is not None and mode in (None, "profile_hooks"):
        remove_owned_dsh_hooks(hooks_path, {ev: slot["group"] for ev, slot in record["slots"].items()})


def commit_observer_profiles(
    mgr, journal: dict, root_patch: Path, hooks_path: Path,
    target_profiles: tuple[tuple[str, Path], ...], prev_record: dict | None, *,
    allow_tampered: bool = False, force_manifest: bool = False,
) -> dict:
    """Stage bundled `@agent-monitor/dsh-observer` and patch validated Cordis profiles."""
    from ._agent_hooks import plain_file, read_raw_file

    plugin_dir = stage_dsh_observer_plugin(mgr.data_dir)
    r_path = route_config_path(mgr.data_dir)
    prev_map = managed_profiles(prev_record)
    if prev_record is not None and prev_record.get("mode") == "profile_hooks":
        cleanup_all_dsh_hook_artifacts(
            root_patch.parent, root_patch, hooks_path, prev_record,
            allow_tampered=allow_tampered, data_dir=mgr.data_dir,
        )
        prev_map.clear()

    active_paths = {p.resolve() for _, p in target_profiles}
    for old_item in prev_map.values():
        p_str = old_item.get("patch_path")
        if isinstance(p_str, str) and Path(p_str).resolve() not in active_paths:
            remove_observer_patch_entry(
                Path(p_str), plugin_dir, r_path,
                existed_before=bool(old_item.get("patch_existed_before", True)),
                empty_seq=bool(old_item.get("patch_empty_seq", False)),
                allow_tampered=allow_tampered, data_dir=mgr.data_dir,
            )

    managed_patches: list[dict] = []
    for prof_name, prof_patch in target_profiles:
        prof_patch.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        raw = read_raw_file(prof_patch)
        old_meta = prev_map.get(prof_patch.resolve())
        was_empty = bool(old_meta.get("patch_empty_seq")) if old_meta else is_empty_cordis_seq(raw)
        existed = bool(old_meta.get("patch_existed_before")) if old_meta else (raw is not None)
        new_patch, p_changed = rewrite_dsh_observer_cordis_patch(
            raw, plugin_dir, r_path, install=True, allow_replace_tampered=allow_tampered,
        )
        if p_changed or raw is None:
            if raw is not None and plain_file(prof_patch):
                mirror_private_backup(mgr.data_dir, "deepseek_harness", prof_patch, raw)
                timestamped_backup(prof_patch)
            prev_mode = stat.S_IMODE(prof_patch.stat().st_mode) if raw is not None and prof_patch.exists() else 0o600
            atomic_write(prof_patch, new_patch)
            if os.name == "posix":
                os.chmod(prof_patch, prev_mode)
        managed_patches.append({
            "profile": prof_name,
            "patch_path": str(prof_patch),
            "patch_digest": digest_bytes(new_patch),
            "patch_existed_before": existed,
            "patch_empty_seq": was_empty,
        })

    new_rec = {
        "mode": "dsh_observer",
        "path": str(root_patch),
        "plugin_dir": str(plugin_dir),
        "route_path": str(r_path),
        "managed_patches": managed_patches,
        "registered_at": datetime.now(timezone.utc).isoformat(),
    }
    if force_manifest or journal["agents"].get("deepseek_harness") != new_rec:
        mgr._write_manifest_only(journal, "deepseek_harness", new_rec)
    return new_rec


def commit_profile_hooks(
    mgr, journal: dict, root_patch: Path, hooks_path: Path, command: str, desired: dict,
    desired_hooks_bytes: bytes, target_profiles: tuple[tuple[str, Path], ...],
    prev_record: dict | None, *, allow_tampered: bool = False, force_manifest: bool = False,
) -> dict:
    from ._agent_hooks import plain_file, read_raw_file

    prev_map = managed_profiles(prev_record)
    if prev_record is not None and prev_record.get("mode") == "dsh_observer":
        cleanup_all_dsh_hook_artifacts(
            root_patch.parent, root_patch, hooks_path, prev_record,
            allow_tampered=allow_tampered, data_dir=mgr.data_dir,
        )
        prev_map.clear()
    active_paths = {path.resolve() for _, path in target_profiles}
    for old_path, old_item in prev_map.items():
        if old_path not in active_paths:
            remove_profile_patch_entry(
                Path(old_item["patch_path"]), hooks_path,
                existed_before=bool(old_item.get("patch_existed_before", True)),
                empty_seq=bool(old_item.get("patch_empty_seq", False)),
                allow_tampered=allow_tampered,
            )

    hooks_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    hooks_raw = read_raw_file(hooks_path)
    if digest_bytes(hooks_raw) != digest_bytes(desired_hooks_bytes):
        if hooks_raw is not None:
            timestamped_backup(hooks_path)
        atomic_write(hooks_path, desired_hooks_bytes)
        os.chmod(hooks_path, 0o600)

    managed_patches: list[dict] = []
    for prof_name, prof_patch in target_profiles:
        prof_patch.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        raw = read_raw_file(prof_patch)
        old_meta = prev_map.get(prof_patch.resolve())
        was_empty = bool(old_meta.get("patch_empty_seq")) if old_meta else is_empty_cordis_seq(raw)
        existed = bool(old_meta.get("patch_existed_before")) if old_meta else (raw is not None)
        new_patch, p_changed = rewrite_dsh_cordis_patch(
            raw, hooks_path, install=True, allow_replace_tampered=allow_tampered,
        )
        if p_changed or raw is None:
            if raw is not None and plain_file(prof_patch):
                timestamped_backup(prof_patch)
            prev_mode = stat.S_IMODE(prof_patch.stat().st_mode) if raw is not None and prof_patch.exists() else 0o600
            atomic_write(prof_patch, new_patch)
            os.chmod(prof_patch, prev_mode)
        managed_patches.append({
            "profile": prof_name,
            "patch_path": str(prof_patch),
            "patch_digest": digest_bytes(new_patch),
            "patch_existed_before": existed,
            "patch_empty_seq": was_empty,
        })

    slots = {ev: {"index": 0, "group": grp} for ev, grp in desired.items()}
    new_rec = {
        "mode": "profile_hooks",
        "path": str(root_patch),
        "hooks_path": str(hooks_path),
        "command": command,
        "digest": digest_bytes(command.encode()),
        "hooks_digest": digest_bytes(desired_hooks_bytes),
        "managed_patches": managed_patches,
        "slots": slots,
        "registered_at": datetime.now(timezone.utc).isoformat(),
    }
    if force_manifest or journal["agents"].get("deepseek_harness") != new_rec:
        mgr._write_manifest_only(journal, "deepseek_harness", new_rec)
    return new_rec


def run_dsh_installer_action(
    action: str, target: Path, command: str | dict | None, *, apply: bool,
    reject_fn, read_fn, backup_fn, write_fn, result_cls, plan_install_fn, plan_uninstall_fn,
):
    """Bridge collector.hook_installer install/uninstall for explicit single-target CLI operations."""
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
            probe_root = target.parent.parent.parent if target.parent.parent.name == "profiles" else target.parent
            if not has_dsh_hook_bridge(probe_root, Path.home(), os.environ, platform=sys.platform):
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
                write_fn(
                    hooks_target,
                    (json.dumps(planned_hooks, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
                    mode=0o600,
                )
        return result_cls("uninstall", target, True, True, p_bak, touched, new_patch.decode("utf-8"))
    except DshHookError as exc:
        raise ValueError(str(exc)) from exc
