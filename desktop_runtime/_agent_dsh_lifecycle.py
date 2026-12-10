"""Dual-track (passive projcache + profile-isolated Cordis hooks) lifecycle for DeepSeek Harness."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from ._agent_dsh_discovery import (
    bundled_dsh_observer_bytes, bundled_dsh_observer_manifest, inspect_dsh_observer_cordis_patch,
)
from ._agent_dsh_profiles import DshBridgeScan, clean_legacy_root_cordis_patch, format_dsh_connected_guidance, scan_dsh_profiles
from ._agent_dsh_storage import (
    DSH_PATCH_PLAN, cleanup_all_dsh_hook_artifacts, commit_observer_profiles,
    commit_profile_hooks, digest_bytes, legacy_profile_patches, managed_profiles, preflight_observer_patch,
    preflight_profile_patch, remove_owned_dsh_hooks, run_dsh_installer_action,
)
from ._agent_hooks_dsh import (
    DSH_BRIDGE_INCOMPATIBLE_DETAIL, DSH_BRIDGE_MISSING_DETAIL, DSH_HOOKS_FILENAME,
    DSH_HOOKS_UNOWNED_DETAIL, DSH_PATCH_DUPLICATED_DETAIL, DSH_PATCH_EDITED_DETAIL,
    DSH_PATCH_FILENAME, DSH_PATCH_UNOWNED_DETAIL, DshHookError, inspect_dsh_cordis_patch,
)
from ._route_config import route_config_path

__all__ = [
    "DSH_HOOKS_FILENAME", "DSH_PATCH_FILENAME", "DSH_PATCH_PLAN", "apply_dsh_agent",
    "has_live_dsh_instance_hooks", "run_dsh_installer_action", "validate_dsh_ownership_record",
]


def _valid_iso(reg: object) -> bool:
    if not isinstance(reg, str) or not reg:
        return False
    try:
        datetime.fromisoformat(reg.removesuffix("Z") + ("+00:00" if reg.endswith("Z") else ""))
        return True
    except ValueError:
        return False


def _valid_slots(slots: object, cmd: str) -> bool:
    if not isinstance(slots, dict) or not slots:
        return False
    for ev, entry in slots.items():
        if not isinstance(ev, str) or not isinstance(entry, dict) or entry.get("index") != 0:
            return False
        grp = entry.get("group")
        sub = grp.get("hooks") if isinstance(grp, dict) else None
        if not isinstance(sub, list) or len(sub) != 1 or not isinstance(sub[0], dict):
            return False
        if sub[0].get("type") != "command" or sub[0].get("command") != cmd:
            return False
    return True


def validate_dsh_ownership_record(patch_path: Path, hooks_path: Path, record: object) -> str:
    """Return 'none' | 'valid_passive' | 'valid_profile_hooks' | 'legacy_v101' | 'corrupt'."""
    if record is None:
        return "none"
    if not isinstance(record, dict):
        return "corrupt"
    rec_path = record.get("path")
    if not isinstance(rec_path, str) or not rec_path:
        return "corrupt"
    if rec_path != str(patch_path):
        raise DshHookError("Agent config directory changed. Restore the recorded path before editing hooks.")
    if not _valid_iso(record.get("registered_at")):
        return "corrupt"

    mode = record.get("mode")
    if mode == "passive_projcache":
        dsh_home = record.get("dsh_home")
        if dsh_home is not None and dsh_home != str(patch_path.parent):
            return "corrupt"
        return "valid_passive"
    if mode == "dsh_observer":
        patches, p_dir, r_path = record.get("managed_patches"), record.get("plugin_dir"), record.get("route_path")
        if not (isinstance(p_dir, str) and p_dir and isinstance(r_path, str) and r_path and isinstance(patches, list) and patches):
            return "corrupt"
        if any(not isinstance(it, dict) or not isinstance(it.get("profile"), str) or not isinstance(it.get("patch_path"), str)
               or Path(it["patch_path"]).name != DSH_PATCH_FILENAME for it in patches):
            return "corrupt"
        return "valid_dsh_observer"

    if record.get("hooks_path") != str(hooks_path):
        return "corrupt"
    cmd, rec_digest = record.get("command"), record.get("digest")
    if (
        not isinstance(cmd, str) or not cmd or rec_digest != digest_bytes(cmd.encode())
        or not _valid_slots(record.get("slots"), cmd)
    ):
        return "corrupt"

    if mode == "profile_hooks":
        patches = record.get("managed_patches")
        if not isinstance(patches, list) or not patches:
            return "corrupt"
        profiles_root = (patch_path.parent / "profiles").resolve()
        for item in patches:
            if not isinstance(item, dict):
                return "corrupt"
            prof, p_str = item.get("profile"), item.get("patch_path")
            if not isinstance(prof, str) or not prof or not isinstance(p_str, str):
                return "corrupt"
            if Path(p_str).resolve() != (profiles_root / prof / DSH_PATCH_FILENAME).resolve():
                return "corrupt"
        return "valid_profile_hooks"

    return "legacy_v101" if mode is None else "corrupt"


def _instance_hook_groups(patch_path: Path, state_file: Path, command: str) -> dict:
    from ._agent_hooks import hook_groups, read_document

    try:
        _, doc = read_document(patch_path.with_name(DSH_HOOKS_FILENAME))
        groups = hook_groups(doc, "deepseek_harness")
        if groups and doc == {"hooks": groups} and all(
                          len(items) == 1 and _is_clean_instance_dsh_group(ev, items[0], state_file, command)
                          for ev, items in groups.items()):
            return {event: items[0] for event, items in groups.items()}
    except Exception:
        pass
    return {}


def has_live_dsh_instance_hooks(patch_path: Path, state_file: Path, expected_cmd: str) -> bool:
    return bool(_instance_hook_groups(patch_path, state_file, expected_cmd))


def _is_clean_instance_dsh_group(ev: str, grp: object, state_file: Path, command: str) -> bool:
    from ._agent_hooks_dsh import DSH_MATCHERS
    from ._agent_ownership import is_instance_handler

    if not isinstance(grp, dict):
        return False
    allowed_keys = {"hooks", "matcher"} if ev in DSH_MATCHERS else {"hooks"}
    if set(grp.keys()) != allowed_keys:
        return False
    if ev in DSH_MATCHERS and grp.get("matcher") != "*":
        return False
    sub = grp.get("hooks")
    if not isinstance(sub, list) or len(sub) != 1 or not isinstance(sub[0], dict):
        return False
    handler = sub[0]
    if set(handler.keys()) != {"type", "command", "timeout"}:
        return False
    if handler.get("type") != "command" or handler.get("timeout") != 2:
        return False
    return is_instance_handler("deepseek_harness", handler, state_file, command)


def _inspect_hooks_file(
    hooks_path: Path, desired: dict, *, owned: bool, state_file: Path, command: str,
    recorded_slots: dict | None = None, allow_self_adopt: bool = False,
) -> tuple[bytes | None, list[str], bool]:
    """Return (raw_bytes, missing_events, upgradable_drift)."""
    from ._agent_hooks import hook_groups, read_document

    raw, doc = read_document(hooks_path)
    if raw is None:
        return None, list(desired.keys()), False
    if set(doc.keys()) - {"hooks"}:
        if owned:
            raise DshHookError("A managed hook was edited, moved, or duplicated. Restore it before retrying.")
        raise DshHookError(DSH_HOOKS_UNOWNED_DETAIL)
    groups = hook_groups(doc, "deepseek_harness")
    if not owned:
        if groups:
            all_self = allow_self_adopt and all(
                ev in desired and (items == [] or (len(items) == 1
                    and _is_clean_instance_dsh_group(ev, items[0], state_file, command)))
                for ev, items in groups.items()
            )
            if not all_self:
                raise DshHookError(DSH_HOOKS_UNOWNED_DETAIL)
            missing = [ev for ev in desired if ev not in groups or not groups[ev]]
            return raw, missing, True
        return raw, list(desired.keys()), False

    rec_slots = recorded_slots if isinstance(recorded_slots, dict) else {}
    upgradable = False
    for ev, items in groups.items():
        if not items:
            continue
        exp_grp = desired.get(ev)
        if exp_grp is not None and items == [exp_grp]:
            continue
        rec_entry = rec_slots.get(ev)
        rec_grp = rec_entry.get("group") if isinstance(rec_entry, dict) else None
        if (rec_grp is not None and items == [rec_grp]) or (
            len(items) == 1 and _is_clean_instance_dsh_group(ev, items[0], state_file, command)
        ):
            upgradable = True
            continue
        raise DshHookError("A managed hook was edited, moved, or duplicated. Restore it before retrying.")

    missing = [ev for ev in desired if ev not in groups or not groups[ev]]
    return raw, missing, upgradable


def _finish_dsh_status(
    mgr, record: dict, installed: bool, scan: DshBridgeScan, *, can_repair: bool = False,
) -> dict:
    agent = "deepseek_harness"
    mode = record.get("mode", "passive_projcache")
    status_dict = mgr._finish_connected_status(agent, mgr.paths[agent], {}, record, installed)
    recent = status_dict["status"] == "connected_active"
    guidance, optional_cmd = format_dsh_connected_guidance(mode, scan, recent=recent)
    status_dict["guidance"] = guidance
    status_dict["dsh_mode"] = mode
    if mode == "passive_projcache":
        status_dict["detail"] = (
            "Recent agent signal observed." if recent else "Plugin-free session_projcache monitoring enabled."
        )
        status_dict["config_path"] = str(mgr.paths[agent].parent)
    elif record.get("managed_patches"):
        status_dict["config_path"] = str(record["managed_patches"][0]["patch_path"])
    if can_repair:
        status_dict["can_repair"] = True
    if optional_cmd:
        status_dict["optional_command"] = optional_cmd
    return status_dict


def apply_dsh_agent(mgr, action: str, journal: dict, manifest_corrupt: bool, record: object, installed: bool) -> dict:
    """Execute enable/check/repair/disable lifecycle for DeepSeek Harness inside AgentManager lock."""
    from ._agent_hooks import HookConflict, json_bytes, read_raw_file
    from ._agent_ownership import CORRUPT_MANIFEST_DETAIL, CORRUPT_RECORD_DETAIL, schema_drifted

    agent = "deepseek_harness"
    root_patch = mgr.paths[agent]
    dsh_home = root_patch.parent
    hooks_path = root_patch.with_name(DSH_HOOKS_FILENAME)
    command, desired = mgr._command_and_desired(agent)
    desired_hooks_bytes = json_bytes({"hooks": {ev: [grp] for ev, grp in desired.items()}})
    scan = scan_dsh_profiles(dsh_home, mgr.home, mgr.env, platform=mgr.platform)

    try:
        rec_state = validate_dsh_ownership_record(root_patch, hooks_path, record)

        obs_plugin_dir = mgr.data_dir / "managed-plugins" / "dsh-observer"
        obs_route_file = route_config_path(mgr.data_dir)
        if rec_state == "corrupt" or (manifest_corrupt and record is None and action == "repair" and scan.observer_profiles):
            has_live = has_live_dsh_instance_hooks(root_patch, mgr.state_file, command)
            root_state, _ = inspect_dsh_cordis_patch(read_raw_file(root_patch), hooks_path)
            from_manifest = manifest_corrupt or (isinstance(record, dict) and record.get("corrupt_manifest") is True)
            detail = CORRUPT_MANIFEST_DETAIL if from_manifest else CORRUPT_RECORD_DETAIL
            if action in ("check", "enable"):
                return mgr._status(
                    agent, installed, "error", detail,
                    "Choose Repair to rebuild ownership metadata, or Disable to remove managed hooks.",
                    owned=bool(has_live or root_state == "exact" or record is not None), repair=True,
                )
            if action == "disable":
                if has_live:
                    cleanup_all_dsh_hook_artifacts(dsh_home, root_patch, hooks_path, None, allow_tampered=True)
                    remove_owned_dsh_hooks(hooks_path, _instance_hook_groups(root_patch, mgr.state_file, command))
                mgr._write_manifest_only(journal, agent, None)
                return mgr._inactive(agent, mgr._installed(agent))
            if not installed and not has_live:
                mgr._write_manifest_only(journal, agent, None)
                return mgr._inactive(agent, False)
            if scan.compatible_profiles and not scan.observer_profiles:
                _inspect_hooks_file(hooks_path, desired, owned=False, state_file=mgr.state_file,
                                    command=command, allow_self_adopt=True)
                if not mgr._helper_ready():
                    raise HookConflict("Hook helper is unavailable. Restore the packaged helper and retry.")
            preflight_profile_patch(root_patch, hooks_path, owned=has_live)
            for _, prof_patch in scan.observer_profiles:
                preflight_observer_patch(prof_patch, obs_plugin_dir, obs_route_file, adopt_exact=True)
            for _, prof_patch in scan.compatible_profiles:
                preflight_profile_patch(prof_patch, hooks_path, owned=has_live)
            if has_live and not (scan.compatible_profiles or scan.observer_profiles):
                for patch in legacy_profile_patches(dsh_home):
                    preflight_profile_patch(patch, hooks_path, owned=True)
            clean_legacy_root_cordis_patch(
                root_patch, hooks_path,
                legacy_record=record if isinstance(record, dict) else None,
            )
            if scan.observer_profiles:
                new_rec = commit_observer_profiles(
                    mgr, journal, root_patch, hooks_path, scan.observer_profiles,
                    None, force_manifest=True,
                )
            elif scan.compatible_profiles:
                new_rec = commit_profile_hooks(
                    mgr, journal, root_patch, hooks_path, command, desired, desired_hooks_bytes,
                    scan.compatible_profiles, None, force_manifest=True,
                )
            else:
                cleanup_all_dsh_hook_artifacts(
                    dsh_home, root_patch, hooks_path, None, allow_tampered=has_live,
                )
                new_rec = {
                    "mode": "passive_projcache", "path": str(root_patch), "dsh_home": str(dsh_home),
                    "registered_at": datetime.now(timezone.utc).isoformat(),
                }
                mgr._write_manifest_only(journal, agent, new_rec)
            return _finish_dsh_status(mgr, new_rec, True, scan)

        migrating_v101 = False
        legacy_v101_rec: dict | None = None
        if rec_state == "legacy_v101":
            assert isinstance(record, dict)
            if action == "check":
                return mgr._needs_repair(agent, installed, [], upgrade=True)
            if action == "disable":
                cleanup_all_dsh_hook_artifacts(dsh_home, root_patch, hooks_path, record)
                mgr._write_manifest_only(journal, agent, None)
                return mgr._inactive(agent, mgr._installed(agent))
            if not installed:
                cleanup_all_dsh_hook_artifacts(dsh_home, root_patch, hooks_path, record)
                mgr._write_manifest_only(journal, agent, None)
                return mgr._inactive(agent, False)
            # Defer mutating root cordis.patch.yml until all read-only preflight checks succeed!
            root_st, _ = inspect_dsh_cordis_patch(read_raw_file(root_patch), hooks_path)
            if root_st == "duplicated":
                raise HookConflict(DSH_PATCH_DUPLICATED_DETAIL)
            if root_st == "tampered":
                raise HookConflict(DSH_PATCH_EDITED_DETAIL)
            migrating_v101 = True
            legacy_v101_rec = record
            rec_state = "none"

        owned = rec_state in ("valid_passive", "valid_profile_hooks", "valid_dsh_observer")
        if action == "disable":
            if owned and isinstance(record, dict):
                cleanup_all_dsh_hook_artifacts(dsh_home, root_patch, hooks_path, record, data_dir=mgr.data_dir)
                mgr._write_manifest_only(journal, agent, None)
            elif groups := _instance_hook_groups(root_patch, mgr.state_file, command):
                clean_legacy_root_cordis_patch(root_patch, hooks_path)
                remove_owned_dsh_hooks(hooks_path, groups)
            return mgr._inactive(agent, mgr._installed(agent))
        if not installed and not owned and not migrating_v101:
            return mgr._inactive(agent, installed)

        managed_prof_map = managed_profiles(record) if owned else {}

        for _, prof_patch in scan.observer_profiles:
            is_managed_obs = rec_state == "valid_dsh_observer" and prof_patch.resolve() in managed_prof_map
            preflight_observer_patch(prof_patch, obs_plugin_dir, obs_route_file, managed=is_managed_obs)

        compat_paths = {path.resolve() for _, path in scan.compatible_profiles}
        incompat_paths = {(dsh_home / 'profiles' / name / DSH_PATCH_FILENAME).resolve()
                          for name, _ in scan.incompatible_profiles}

        for _, prof_patch in scan.compatible_profiles:
            is_managed_prof = rec_state == "valid_profile_hooks" and prof_patch.resolve() in managed_prof_map
            preflight_profile_patch(prof_patch, hooks_path, owned=is_managed_prof)

        missing: list[str] = []
        drifted = False
        stale_bridge_err: str | None = None
        if rec_state == "valid_dsh_observer" and isinstance(record, dict):
            installed_plugin = read_raw_file(obs_plugin_dir / "index.mjs")
            if installed_plugin is None:
                missing.append("dsh-observer/index.mjs")
            else:
                drifted = digest_bytes(installed_plugin) != digest_bytes(bundled_dsh_observer_bytes())
            installed_manifest = read_raw_file(obs_plugin_dir / "package.json")
            if installed_manifest is None:
                missing.append("dsh-observer/package.json")
            else:
                drifted |= digest_bytes(installed_manifest) != digest_bytes(bundled_dsh_observer_manifest())
            if record.get("plugin_dir") != str(obs_plugin_dir) or record.get("route_path") != str(obs_route_file):
                drifted = True
            for item in managed_prof_map.values():
                o_st, _ = inspect_dsh_observer_cordis_patch(read_raw_file(Path(item["patch_path"])), obs_plugin_dir, obs_route_file)
                if o_st == "duplicated":
                    raise HookConflict(DSH_PATCH_DUPLICATED_DETAIL)
                if o_st == "tampered":
                    raise HookConflict(DSH_PATCH_EDITED_DETAIL)
                if o_st == "missing":
                    missing.append(f"{item['profile']}/{DSH_PATCH_FILENAME}")
        elif rec_state == "valid_profile_hooks" and isinstance(record, dict):
            _, missing_hooks, upgradable_hooks = _inspect_hooks_file(
                hooks_path, desired, owned=True, state_file=mgr.state_file, command=command,
                recorded_slots=record.get("slots"),
            )
            missing.extend(missing_hooks)
            drifted = schema_drifted(record, command, desired) or upgradable_hooks
            for prof_patch, item in managed_prof_map.items():
                p_state, _ = inspect_dsh_cordis_patch(read_raw_file(Path(item["patch_path"])), hooks_path)
                if p_state == "duplicated":
                    raise HookConflict(DSH_PATCH_DUPLICATED_DETAIL)
                if p_state == "tampered":
                    raise HookConflict(DSH_PATCH_EDITED_DETAIL)
                if p_state == "missing":
                    missing.append(f"{item['profile']}/{DSH_PATCH_FILENAME}")
                if prof_patch in incompat_paths:
                    stale_bridge_err = DSH_BRIDGE_INCOMPATIBLE_DETAIL
                elif prof_patch not in compat_paths:
                    stale_bridge_err = stale_bridge_err or DSH_BRIDGE_MISSING_DETAIL
        elif scan.compatible_profiles and not scan.observer_profiles:
            _inspect_hooks_file(
                hooks_path, desired, owned=migrating_v101, state_file=mgr.state_file, command=command,
                recorded_slots=legacy_v101_rec.get("slots") if legacy_v101_rec else None,
                allow_self_adopt=(rec_state == "valid_passive" or action in ("enable", "repair")),
            )

        if action in ("enable", "repair"):
            if scan.compatible_profiles and not scan.observer_profiles and not mgr._helper_ready():
                raise HookConflict("Hook helper is unavailable. Restore the packaged helper and retry.")
            if legacy_v101_rec or has_live_dsh_instance_hooks(root_patch, mgr.state_file, command):
                clean_legacy_root_cordis_patch(root_patch, hooks_path, legacy_record=legacy_v101_rec)
            if rec_state == "valid_dsh_observer" and action == "enable" and (missing or drifted):
                return mgr._needs_repair(agent, installed, missing, upgrade=drifted)
            if rec_state == "valid_profile_hooks" and action == "enable" and (missing or drifted or stale_bridge_err):
                if stale_bridge_err:
                    return mgr._status(
                        agent, installed, "error", stale_bridge_err,
                        "Click Repair to clean up stale Cordis patches and continue monitoring.",
                        owned=True, repair=True,
                    )
                return mgr._needs_repair(agent, installed, missing, upgrade=drifted and record["command"] == command)

            if scan.observer_profiles:
                obs_paths = {path.resolve() for _, path in scan.observer_profiles}
                if rec_state != "valid_dsh_observer" or missing or drifted or set(managed_prof_map.keys()) != obs_paths:
                    record = commit_observer_profiles(
                        mgr, journal, root_patch, hooks_path, scan.observer_profiles,
                        record if isinstance(record, dict) else None,
                    )
                return _finish_dsh_status(mgr, record, installed, scan)

            if scan.compatible_profiles:
                if rec_state == "valid_dsh_observer":
                    _inspect_hooks_file(hooks_path, desired, owned=False, state_file=mgr.state_file, command=command)
                if not mgr._helper_ready():
                    raise HookConflict("Hook helper is unavailable. Restore the packaged helper and retry.")
                need_write = (
                    rec_state != "valid_profile_hooks"
                    or missing
                    or drifted
                    or set(managed_prof_map.keys()) != compat_paths
                )
                if need_write:
                    record = commit_profile_hooks(
                        mgr, journal, root_patch, hooks_path, command, desired, desired_hooks_bytes,
                        scan.compatible_profiles, record if isinstance(record, dict) else None,
                    )
                return _finish_dsh_status(mgr, record, installed, scan)

            if (rec_state in ("valid_profile_hooks", "valid_dsh_observer") or migrating_v101) and isinstance(record, dict):
                cleanup_all_dsh_hook_artifacts(dsh_home, root_patch, hooks_path, record, data_dir=mgr.data_dir)
            elif rec_state == "none":
                remove_owned_dsh_hooks(hooks_path, _instance_hook_groups(root_patch, mgr.state_file, command))
            if rec_state != "valid_passive" or not isinstance(record, dict):
                record = {
                    "mode": "passive_projcache",
                    "path": str(root_patch),
                    "dsh_home": str(dsh_home),
                    "registered_at": datetime.now(timezone.utc).isoformat(),
                }
                mgr._write_manifest_only(journal, agent, record)
            return _finish_dsh_status(mgr, record, installed, scan)

        if not owned:
            root_raw = read_raw_file(root_patch)
            if root_raw is not None:
                r_state, _ = inspect_dsh_cordis_patch(root_raw, hooks_path)
                if r_state == "duplicated":
                    raise HookConflict(DSH_PATCH_DUPLICATED_DETAIL)
                if r_state == "tampered":
                    raise HookConflict(DSH_PATCH_UNOWNED_DETAIL)
            return mgr._inactive(agent, installed)

        assert isinstance(record, dict)
        if rec_state == "valid_dsh_observer":
            if missing or drifted:
                return mgr._needs_repair(agent, installed, missing, upgrade=drifted)
            extra_obs = bool({path.resolve() for _, path in scan.observer_profiles} - set(managed_prof_map.keys()))
            return _finish_dsh_status(mgr, record, installed, scan, can_repair=extra_obs)
        if rec_state == "valid_profile_hooks":
            if stale_bridge_err:
                return mgr._status(
                    agent, installed, "error", stale_bridge_err,
                    "Click Repair to clean up stale Cordis patches and continue monitoring.",
                    owned=True, repair=True,
                )
            if missing:
                return mgr._needs_repair(agent, installed, missing)
            if drifted or not mgr._helper_ready():
                return mgr._needs_repair(
                    agent, installed, [], upgrade=drifted and record["command"] == command and mgr._helper_ready(),
                )
            extra_profiles = bool(compat_paths - set(managed_prof_map.keys()))
            return _finish_dsh_status(mgr, record, installed, scan, can_repair=extra_profiles)

        return _finish_dsh_status(mgr, record, installed, scan, can_repair=bool(scan.observer_profiles or scan.compatible_profiles))
    except DshHookError as exc:
        raise HookConflict(str(exc)) from exc
