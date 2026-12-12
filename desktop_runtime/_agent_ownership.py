"""Ownership journal validation, cross-version schema upgrade, and corrupt-record recovery."""
from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import re, shlex

from ._agent_hooks import (
    _AG_GROUP, HookConflict, NAMES, codex_key, codex_state, digest, hook_groups, plain_file,
    read_document, read_raw_file, with_control_wait_arg,
)
from ._agent_dsh_lifecycle import has_live_dsh_instance_hooks
from ._agent_hooks_extended import is_agent_monitor_command, zcode_command_token
from ._agent_hooks_toml import TomlHookError, parse_kimi_toml, rewrite_kimi_toml

UPGRADE_DETAIL = "Managed hooks need an update for this version."
CORRUPT_RECORD_DETAIL = "Hook ownership metadata is corrupt. Restore the ownership backup."
CORRUPT_MANIFEST_DETAIL = "Ownership records are corrupt. Restore managed-hooks.json from a backup."


def _valid_iso_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
        return True
    except ValueError:
        return False


def _valid_ag_group(grp: object, cmd: str) -> bool:
    if not isinstance(grp, dict) or grp.get("enabled") is not True:
        return False
    event_keys = [k for k in grp if k != "enabled"]
    if not event_keys:
        return False
    for key in event_keys:
        items = grp[key]
        if not isinstance(items, list) or not items:
            return False
        for item in items:
            if not isinstance(item, dict):
                return False
            if "hooks" in item:
                sub = item.get("hooks")
                if not isinstance(sub, list) or len(sub) != 1 or not isinstance(sub[0], dict) or sub[0].get("command") != cmd:
                    return False
            elif item.get("command") != cmd:
                return False
    return True


def validate_ownership_record(agent: str, path: Path, record: object) -> str:
    """Return 'none', 'valid', or 'corrupt'; raise HookConflict if recorded path moved."""
    if record is None:
        return "none"
    if not isinstance(record, dict):
        return "corrupt"
    rec_path = record.get("path")
    if not isinstance(rec_path, str) or not rec_path:
        return "corrupt"
    if rec_path != str(path):
        raise HookConflict("Agent config directory changed. Restore the recorded path before editing hooks.")
    cmd, rec_digest, slots = record.get("command"), record.get("digest"), record.get("slots")
    if (not isinstance(cmd, str) or not cmd or rec_digest != digest(cmd.encode())
            or not isinstance(slots, dict) or not slots
            or not _valid_iso_timestamp(record.get("registered_at"))):
        return "corrupt"
    if agent == "antigravity":
        entry = slots.get(_AG_GROUP)
        if set(slots.keys()) != {_AG_GROUP} or not isinstance(entry, dict) or entry.get("index") is not None:
            return "corrupt"
        return "valid" if _valid_ag_group(entry.get("group"), cmd) else "corrupt"
    for key, entry in slots.items():
        if not isinstance(key, str) or not key or not isinstance(entry, dict):
            return "corrupt"
        idx, grp = entry.get("index"), entry.get("group")
        if type(idx) is not int or idx < 0 or not isinstance(grp, dict):
            return "corrupt"
        if agent == "kimi_code":
            if grp.get("event") != key or grp.get("command") != cmd:
                return "corrupt"
            continue
        sub = grp.get("hooks")
        if not isinstance(sub, list) or len(sub) != 1 or not isinstance(sub[0], dict):
            return "corrupt"
        h = sub[0]
        if agent == "zcode":
            if (h.get("type") != "process" or not isinstance(h.get("command"), str)
                    or not isinstance(h.get("args"), list) or zcode_command_token(h) != cmd):
                return "corrupt"
        elif h.get("type") != "command" or h.get("command") not in (
            (cmd, with_control_wait_arg(cmd)) if key == "PermissionRequest" and agent in ("claude", "codebuddy", "codex") else (cmd,)
        ):
            return "corrupt"
    return "valid"


def schema_drifted(record: dict, command: str, desired: dict) -> bool:
    slots = record["slots"]
    return (record["command"] != command or slots.keys() != desired.keys()
            or any(slots[key]["group"] != desired[key] for key in desired))


def trim_codex_placeholders(items: list) -> None:
    while items and items[-1] == {"hooks": []}:
        items.pop()


def contains_unowned(agent: str, groups: dict, desired: dict) -> bool:
    return any((key in groups if agent == "antigravity" else group in groups.get(key, []))
               for key, group in desired.items())


def inspect_recorded_json(agent: str, groups: dict, record: dict | None) -> list[str]:
    if record is None:
        return []
    missing: list[str] = []
    for key, entry in record["slots"].items():
        index, owned = entry["index"], entry["group"]
        if agent == "antigravity":
            if key not in groups:
                missing.append(key)
            elif groups[key] != owned:
                raise HookConflict("The managed Antigravity group was edited. Restore it before retrying.")
            continue
        items = groups.get(key, [])
        matches = [i for i, item in enumerate(items) if item == owned]
        if matches == [index]:
            continue
        if not matches and (index >= len(items) or (agent == "codex" and items[index] == {"hooks": []})):
            missing.append(key)
            continue
        raise HookConflict("A managed hook was edited, moved, or duplicated. Restore it before retrying.")
    return missing


def inspect_recorded_kimi(hooks_list: list, record: dict | None) -> tuple[list[str], dict[str, int]]:
    if record is None:
        return [], {}
    slots = record["slots"]
    missing, live_indices, matched_set = [], {}, set()
    for key, entry in slots.items():
        owned = entry["group"]
        matches = [i for i, item in enumerate(hooks_list) if item == owned]
        if len(matches) > 1:
            raise HookConflict("A managed Kimi hook was duplicated. Restore it before retrying.")
        if len(matches) == 1:
            live_indices[key] = matches[0]
            matched_set.add(matches[0])
        else:
            missing.append(key)
    for key in missing:
        index = slots[key]["index"]
        if index < len(hooks_list) and index not in matched_set and hooks_list[index].get("event") == key:
            raise HookConflict("A managed Kimi hook was edited. Restore it before retrying.")
    return missing, live_indices


def install_recorded_kimi(raw: bytes | None, hooks_list: list, desired: dict, record: dict | None,
                          missing: list[str], live_indices: dict[str, int]) -> tuple[bytes, dict]:
    if not record and any(entry in hooks_list for entry in desired.values()):
        raise HookConflict("An unowned Kimi hook occupies the managed slot. Review ~/.kimi-code/config.toml.")
    deletes = {live_indices[k] for k in live_indices if k not in desired and k not in missing}
    replace_map, appends = {}, []
    for key, entry in desired.items():
        if key in live_indices and key not in missing:
            idx = live_indices[key]
            if any(item == entry for i, item in enumerate(hooks_list) if i != idx):
                raise HookConflict("A matching Kimi hook already exists outside the owned slot.")
            replace_map[idx] = entry
        else:
            matches = [i for i, item in enumerate(hooks_list) if item == entry]
            if record and len(matches) == 1:
                replace_map[matches[0]] = entry
            elif matches:
                raise HookConflict("A matching Kimi hook already exists outside the owned slot.")
            else:
                appends.append(entry)
    try:
        new_bytes, final_list = rewrite_kimi_toml(
            raw, replace_by_index=replace_map, delete_indices=deletes or None, append_entries=appends,
        )
    except TomlHookError as exc:
        raise HookConflict(str(exc)) from exc
    slots = {key: {"index": next(i for i, it in enumerate(final_list) if it == entry), "group": entry}
             for key, entry in desired.items()}
    return new_bytes, slots


def install_recorded_json(agent: str, path: Path, doc: dict, groups: dict, desired: dict,
                          record: dict | None, missing: list[str], *, platform: str, env: dict) -> dict:
    old = record["slots"] if record else {}
    states, _ = codex_state(path, platform=platform, env=env) if agent == "codex" else ({}, False)
    if not record and contains_unowned(agent, groups, desired):
        raise HookConflict("An unowned hook occupies the managed slot. Review the agent settings.")
    if agent == "zcode":
        doc["hooks"]["enabled"] = True
    if agent != "antigravity":
        for stale_key in [k for k in old if k not in desired and k not in missing]:
            items, index = groups[stale_key], old[stale_key]["index"]
            if agent == "codex" and index + 1 < len(items):
                items[index] = {"hooks": []}
            else:
                del items[index]
            if agent == "codex":
                trim_codex_placeholders(items)
            if not items:
                del groups[stale_key]
    slots = {}
    for key, group in desired.items():
        if agent == "antigravity":
            index = None
            groups[key] = group
        else:
            items = groups.setdefault(key, [])
            if key in old and key not in missing:
                index = old[key]["index"]
                if any(item == group for i, item in enumerate(items) if i != index):
                    raise HookConflict("A matching hook already exists outside the owned slot.")
                items[index] = group
            else:
                matches = [i for i, item in enumerate(items) if item == group]
                if record and len(matches) == 1:
                    index = matches[0]
                elif matches:
                    raise HookConflict("A matching hook already exists outside the owned slot.")
                else:
                    index = len(items)
                    if agent == "codex" and not (key in old and old[key] == {"index": index, "group": group}):
                        while codex_key(path, key, index) in states:
                            items.append({"hooks": []})
                            index += 1
                    items.append(group)
        slots[key] = {"index": index, "group": group}
    return slots


def _restore_zcode_hooks_flag(doc: dict, groups: dict, record: dict | None) -> None:
    if not isinstance(record, dict):
        return
    prior = record.get("prior_hooks_enabled")
    if prior is False:
        doc["hooks"]["enabled"] = False
    elif prior is None:
        if not groups and not record.get("had_hooks_key", True) and set(doc["hooks"].keys()) <= {"enabled", "events"}:
            del doc["hooks"]
        else:
            doc["hooks"].pop("enabled", None)


def remove_recorded_json(agent: str, doc: dict, groups: dict, record: dict, missing: list[str]) -> None:
    for key, entry in record["slots"].items():
        if key in missing:
            continue
        if agent == "antigravity":
            del groups[key]
            continue
        items, index = groups[key], entry["index"]
        if agent == "codex" and index + 1 < len(items):
            items[index] = {"hooks": []}
        else:
            del items[index]
        if agent == "codex":
            trim_codex_placeholders(items)
        if not items:
            del groups[key]
    if agent == "zcode":
        _restore_zcode_hooks_flag(doc, groups, record)


def load_salvage_entries(manifest: Path) -> dict[str, dict]:
    """Recover intact per-agent records from the newest readable backup when manifest is corrupt."""
    for backup in sorted(manifest.parent.glob(manifest.name + ".*.bak"), reverse=True):
        try:
            if not plain_file(backup):
                continue
            _, doc = read_document(backup)
            agents = doc.get("agents") if isinstance(doc, dict) else None
            if isinstance(agents, dict):
                return {k: v for k, v in agents.items() if isinstance(k, str) and isinstance(v, dict)}
        except Exception:
            continue
    return {}


def discover_live_corrupt_entries(paths: dict[str, Path], state_file: Path, command_fn, entries: dict[str, dict],
                                  *, home: Path | None = None, env: dict | None = None) -> dict[str, dict]:
    """Seed corrupt-recovery placeholders ONLY for agents with live instance-owned hooks on disk."""
    from ._agent_opt_out import discover_antigravity_native_corrupt_entry
    for agent in NAMES:
        if agent in entries:
            continue
        path = paths[agent]
        try:
            if agent == "deepseek_harness":
                expected_cmd, _ = command_fn(agent)
                if has_live_dsh_instance_hooks(path, state_file, expected_cmd):
                    entries[agent] = {"path": str(path), "corrupt_manifest": True}
                continue
            if agent == "antigravity":
                expected_cmd, _ = command_fn(agent)
                native_rec = discover_antigravity_native_corrupt_entry(home, env, path, state_file, expected_cmd)
                if native_rec is not None:
                    entries[agent] = native_rec
                    continue
            if not plain_file(path):
                continue
            expected_cmd, _ = command_fn(agent)
            if agent == "kimi_code":
                raw = read_raw_file(path)
                _, doc, _ = parse_kimi_toml(raw)
                has_live = any(is_instance_handler(agent, it, state_file, expected_cmd) for it in doc.get("hooks", []))
            else:
                _, doc = read_document(path)
                groups = hook_groups(doc, agent)
                has_live = has_instance_hooks_json(agent, groups, state_file, expected_cmd)
            if has_live:
                entries[agent] = {"path": str(path), "corrupt_manifest": True}
        except Exception:
            continue
    return entries


def is_instance_handler(agent: str, handler_or_cmd: object, state_file: Path, expected_cmd: str) -> bool:
    """Strictly match only handlers belonging to THIS desktop instance's state_file."""
    state_str = str(state_file)
    if agent == "zcode" and isinstance(handler_or_cmd, dict):
        if handler_or_cmd.get("type") != "process":
            return False
        args = handler_or_cmd.get("args")
        if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
            return False
        return (zcode_command_token(handler_or_cmd) == expected_cmd
                or any(args[i] == "--state" and args[i + 1] == state_str for i in range(len(args) - 1)))
    raw = handler_or_cmd.get("command") if isinstance(handler_or_cmd, dict) else handler_or_cmd
    if not isinstance(raw, str) or not raw:
        return False
    if raw == expected_cmd:
        return True
    if "-EncodedCommand " in raw or "$ProgressPreference=" in raw:
        try:
            script = (
                base64.b64decode(raw.rsplit("-EncodedCommand ", 1)[1].strip().split()[0]).decode("utf-16-le")
                if "-EncodedCommand " in raw else raw
            )
        except Exception:
            return False
        escaped = re.sub(r"['‘’‚‛]", lambda m: m[0] * 2, state_str)
        return f"'--state' '{escaped}'" in script and is_agent_monitor_command(script)
    try:
        argv = shlex.split(raw.split("||", 1)[0])
    except ValueError:
        return False
    return (any(argv[i] == "--state" and argv[i + 1] == state_str for i in range(len(argv) - 1))
            and is_agent_monitor_command(raw))


def _group_is_instance_owned(agent: str, grp: object, state_file: Path, expected_cmd: str) -> bool:
    sub = grp.get("hooks") if isinstance(grp, dict) else None
    return isinstance(sub, list) and len(sub) == 1 and is_instance_handler(agent, sub[0], state_file, expected_cmd)


def has_instance_hooks_json(agent: str, groups: dict, state_file: Path, expected_cmd: str) -> bool:
    if agent == "antigravity":
        grp = groups.get(_AG_GROUP)
        if not isinstance(grp, dict):
            return False
        for k, v in grp.items():
            if k == "enabled" or not isinstance(v, list):
                continue
            for item in v:
                if isinstance(item, dict) and (
                    is_instance_handler(agent, item, state_file, expected_cmd)
                    or any(is_instance_handler(agent, h, state_file, expected_cmd) for h in item.get("hooks", [])
                           if isinstance(item.get("hooks"), list))
                ):
                    return True
        return False
    return any(
        isinstance(items, list) and any(_group_is_instance_owned(agent, g, state_file, expected_cmd) for g in items)
        for items in groups.values()
    )


def salvage_remove_json(agent: str, doc: dict, groups: dict, record: object, state_file: Path, expected_cmd: str) -> bool:
    if agent == "antigravity":
        if has_instance_hooks_json(agent, groups, state_file, expected_cmd):
            groups.pop(_AG_GROUP, None)
            return True
        return False
    changed = False
    for key in list(groups.keys()):
        items = groups.get(key)
        if not isinstance(items, list):
            continue
        ev_changed, kept = False, []
        for grp in items:
            if _group_is_instance_owned(agent, grp, state_file, expected_cmd):
                ev_changed = changed = True
                if agent == "codex":
                    kept.append({"hooks": []})
                continue
            if isinstance(grp, dict) and isinstance(grp.get("hooks"), list):
                rem = [h for h in grp["hooks"] if not is_instance_handler(agent, h, state_file, expected_cmd)]
                if len(rem) != len(grp["hooks"]):
                    ev_changed = changed = True
                    if rem:
                        kept.append({**deepcopy(grp), "hooks": rem})
                    elif agent == "codex":
                        kept.append({"hooks": []})
                    continue
            kept.append(grp)
        if ev_changed:
            if agent == "codex":
                trim_codex_placeholders(kept)
            if kept:
                groups[key] = kept
            else:
                del groups[key]
    if changed and agent == "zcode":
        _restore_zcode_hooks_flag(doc, groups, record if isinstance(record, dict) else None)
    return changed


def salvage_install_json(agent: str, path: Path, doc: dict, groups: dict, desired: dict,
                         state_file: Path, expected_cmd: str, *, platform: str, env: dict) -> dict:
    if agent == "antigravity":
        groups[_AG_GROUP] = deepcopy(desired[_AG_GROUP])
        return {_AG_GROUP: {"index": None, "group": desired[_AG_GROUP]}}
    if agent == "zcode":
        doc["hooks"]["enabled"] = True
    states, _ = codex_state(path, platform=platform, env=env) if agent == "codex" else ({}, False)
    for stale_ev in [k for k in list(groups.keys()) if k not in desired and isinstance(groups.get(k), list)]:
        sub = {stale_ev: groups[stale_ev]}
        if salvage_remove_json(agent, doc, sub, None, state_file, expected_cmd):
            if stale_ev in sub:
                groups[stale_ev] = sub[stale_ev]
            else:
                del groups[stale_ev]
    slots = {}
    for key, group in desired.items():
        items = groups.setdefault(key, [])
        owned_idxs = [i for i, it in enumerate(items)
                      if it == group or _group_is_instance_owned(agent, it, state_file, expected_cmd)]
        if owned_idxs:
            idx = owned_idxs[0]
            items[idx] = deepcopy(group)
            for dup_i in reversed(owned_idxs[1:]):
                if agent == "codex" and dup_i + 1 < len(items):
                    items[dup_i] = {"hooks": []}
                else:
                    del items[dup_i]
            if agent == "codex":
                while len(items) > idx + 1 and items[-1] == {"hooks": []}:
                    items.pop()
        else:
            idx = len(items)
            if agent == "codex":
                while codex_key(path, key, idx) in states:
                    items.append({"hooks": []})
                    idx += 1
            items.append(deepcopy(group))
        slots[key] = {"index": idx, "group": group}
    return slots


def salvage_kimi(action: str, raw: bytes | None, hooks_list: list, desired: dict,
                 state_file: Path, expected_cmd: str) -> tuple[bytes | None, dict | None]:
    owned_idxs = [i for i, it in enumerate(hooks_list) if is_instance_handler("kimi_code", it, state_file, expected_cmd)]
    if action == "disable":
        if not owned_idxs:
            return raw, None
        try:
            new_bytes, _ = rewrite_kimi_toml(raw, delete_indices=set(owned_idxs))
        except TomlHookError as exc:
            raise HookConflict(str(exc)) from exc
        return new_bytes, None
    by_event: dict[str, list[int]] = {}
    for idx in owned_idxs:
        ev = hooks_list[idx].get("event")
        if isinstance(ev, str):
            by_event.setdefault(ev, []).append(idx)
    deletes = {i for ev, idxs in by_event.items() for i in (idxs if ev not in desired else idxs[1:])}
    replace_map = {by_event[k][0]: v for k, v in desired.items() if k in by_event}
    appends = [v for k, v in desired.items() if k not in by_event]
    try:
        new_bytes, final_list = rewrite_kimi_toml(
            raw, replace_by_index=replace_map, delete_indices=deletes or None, append_entries=appends,
        )
    except TomlHookError as exc:
        raise HookConflict(str(exc)) from exc
    slots = {key: {"index": next(i for i, it in enumerate(final_list) if it == entry), "group": entry}
             for key, entry in desired.items()}
    return new_bytes, slots
