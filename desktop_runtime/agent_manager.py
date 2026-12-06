"""Detect agents and edit only the hook groups registered by this installation."""
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import sys

from platform_adapters.atomic_fs import atomic_write, timestamped_backup
from platform_adapters.locks import RoutingLock

from ._agent_hooks import (
    HookConflict, NAMES, SOURCES, codex_key, codex_state, config_dir, digest, expected_groups,
    helper_args, hook_command, hook_groups, json_bytes, known_apps, plain_file, read_document, trusted,
)

_ALIASES = {"claude_code": "claude", "codex_cli": "codex", "codex_desktop": "codex"}


class AgentManager:
    def __init__(self, data_dir, helper_executable, state_file, *, home_dir=None, env=None,
                 platform=None, last_signal=None):
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.manifest = self.data_dir / "managed-hooks.json"
        self.env = dict(os.environ if env is None else env)
        self.platform = platform or sys.platform
        if self.platform == "win32":
            self.env.update({key.upper(): value for key, value in self.env.items()})
        home_key = "USERPROFILE" if self.platform == "win32" else "HOME"
        self.home = Path(home_dir or self.env.get(home_key) or Path.home()).resolve()
        self.env[home_key] = str(self.home)
        self.helper = helper_args(helper_executable, self.env)
        self.state_file = Path(state_file).resolve()
        self.last_signal = last_signal if last_signal is not None else self._last_signal
        self.paths = {
            "claude": config_dir(self.home, self.env.get("CLAUDE_CONFIG_DIR"), ".claude", self.env)
            / "settings.json",
            "codex": config_dir(self.home, self.env.get("CODEX_HOME"), ".codex", self.env) / "hooks.json",
            "antigravity": (self.home / ".gemini" / "config").resolve() / "hooks.json",
        }

    def _agent_id(self, agent_id):
        agent = _ALIASES.get(agent_id, agent_id)
        if agent not in NAMES:
            raise ValueError("Unknown agent.")
        return agent

    def _installed(self, agent):
        path = self.paths[agent]
        return (path.exists() or (agent == "codex" and path.with_name("config.toml").exists())
                or shutil.which(agent, path=self.env.get("PATH", os.defpath)) is not None
                or known_apps(agent, self.home, self.env, self.platform))

    def _entries(self):
        raw, journal = read_document(self.manifest)
        if raw is None:
            return {"agents": {}}
        entries = journal.get("agents") if isinstance(journal, dict) else None
        if not isinstance(entries, dict):
            raise HookConflict("Ownership records are corrupt. Restore managed-hooks.json from a backup.")
        pending = journal.get("pending")
        if pending is not None:
            path = self.paths[pending["agent"]]
            if str(path) != pending["path"]:
                raise HookConflict("Hook path changed during an update. Restore the original config directory.")
            raw, _ = read_document(path)
            if digest(raw) == pending["after"]:
                self._record(entries, pending["agent"], pending["record"])
            elif digest(raw) != pending["before"]:
                raise HookConflict("Hook update interrupted by an external edit. Check the timestamped backup.")
            atomic_write(self.manifest, json_bytes({"agents": entries}))
        return {"agents": entries}

    @staticmethod
    def _record(entries, agent, record):
        if record is None:
            entries.pop(agent, None)
        else:
            entries[agent] = record

    def _commit(self, journal, agent, path, raw, doc, record):
        new = json_bytes(doc)
        if digest(raw) == digest(new):
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if read_document(path)[0] != raw:
            raise HookConflict("Hook configuration changed during the update. Retry after the agent finishes editing.")
        if raw is not None:
            timestamped_backup(path)
        if plain_file(self.manifest):
            timestamped_backup(self.manifest)
        pending = {"agent": agent, "path": str(path), "before": digest(raw),
                   "after": digest(new), "record": record}
        atomic_write(self.manifest, json_bytes({**journal, "pending": pending}))
        if read_document(path)[0] != raw:
            atomic_write(self.manifest, json_bytes(journal))
            raise HookConflict("Hook configuration changed during the update. Retry after the agent finishes editing.")
        atomic_write(path, new)
        self._record(journal["agents"], agent, record)
        atomic_write(self.manifest, json_bytes(journal))

    def _status(self, agent, installed, status, detail, guidance="", *, owned=False, signal=None, repair=False):
        return {"id": agent, "name": NAMES[agent], "installed": installed, "status": status,
                "detail": detail, "config_path": str(self.paths[agent]),
                "can_enable": status == "not_enabled", "can_repair": repair,
                "can_disable": owned, "last_signal_at": signal, "guidance": guidance}

    def _apply(self, agent, action):
        installed = False
        owned = False
        try:
            with RoutingLock(self.data_dir / "managed-hooks.lock"):
                journal = self._entries()
                record = journal["agents"].get(agent)
                owned = record is not None
                installed = self._installed(agent)
                if action == "disable" and not owned:
                    return self._inactive(agent, installed)
                path = self.paths[agent]
                raw, doc = read_document(path)
                groups = hook_groups(doc, agent)
                if not installed and not owned:
                    return self._inactive(agent, installed)
                command = hook_command(self.helper, self.state_file, SOURCES[agent], self.platform, self.env)
                desired = expected_groups(agent, command)
                missing = self._inspect(agent, path, groups, record)
                if action == "disable":
                    if len(missing) != len(record["slots"]):
                        self._remove(agent, groups, record["slots"], missing)
                        self._commit(journal, agent, path, raw, doc, None)
                    else:
                        if read_document(path)[0] != raw:
                            raise HookConflict("Hook configuration changed during the update. Retry.")
                        timestamped_backup(self.manifest)
                        self._record(journal["agents"], agent, None)
                        atomic_write(self.manifest, json_bytes(journal))
                    return self._inactive(agent, self._installed(agent))

                if action in ("enable", "repair"):
                    if not self._helper_ready():
                        raise HookConflict("Hook helper is unavailable. Restore the packaged helper and retry.")
                    if owned and action == "enable" and (missing or record["command"] != command):
                        return self._needs_repair(agent, installed, missing)
                    if not owned or missing or record["command"] != command:
                        slots = self._install(agent, path, groups, desired, record, missing)
                        record = {"path": str(path), "command": command,
                                  "digest": digest(command.encode()), "slots": slots,
                                  "registered_at": datetime.now(timezone.utc).isoformat()}
                        self._commit(journal, agent, path, raw, doc, record)
                        owned = True
                if not owned:
                    if self._contains_unowned(agent, groups, desired):
                        raise HookConflict("An identical hook has no ownership record. Review it in the agent settings.")
                    return self._inactive(agent, installed)
                if missing and action == "check":
                    return self._needs_repair(agent, installed, missing)
                if record["command"] != command or not self._helper_ready():
                    return self._needs_repair(agent, installed, [])
                if agent == "claude" and (doc.get("disableAllHooks") is True or
                                          doc.get("allowManagedHooksOnly") is True):
                    raise HookConflict("Claude Code settings disable user hooks. Check the agent's hook policy.")
                signal, recent = self.last_signal(agent)
                # Only current managed hooks can prove a new registration is functioning.
                if signal and self._timestamp(signal) < self._timestamp(record["registered_at"]):
                    signal, recent = None, False
                if agent == "codex" and not trusted(path, record["slots"]):
                    detail = ("Recent Codex signal observed, but not all managed hooks are trusted."
                              if recent else "Codex hooks are registered.")
                    return self._status(agent, installed, "awaiting_trust", detail,
                                        "Review and trust Agent Monitor in Codex CLI /hooks or Codex Desktop Settings → Hooks.",
                                        owned=True, signal=signal)
                return self._status(agent, installed, "connected_active" if recent else "connected_idle",
                                    "Recent agent signal observed." if recent else "Hook configuration verified.",
                                    owned=True, signal=signal)
        except HookConflict as exc:
            return self._status(agent, installed, "error", str(exc),
                                "Review the hook configuration and timestamped backups before retrying.", owned=owned)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError, RecursionError):
            return self._status(agent, installed, "error", "Could not read or update the hook configuration.",
                                "Verify valid configuration, directory access, and available disk space.", owned=owned)

    @staticmethod
    def _timestamp(value):
        return datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))

    def _helper_ready(self):
        executable = self.helper[0]
        if Path(executable).is_absolute():
            return Path(executable).is_file() and (self.platform == "win32" or os.access(executable, os.X_OK))
        return shutil.which(executable, path=self.env.get("PATH", os.defpath)) is not None

    def _last_signal(self, agent):
        from ._core_status import inspect_activity
        from .profiles import current_core_lease, profile_outbox_path, read_runtime_state
        if not self.state_file.is_file():
            return None, False
        state = read_runtime_state(self.state_file)
        if state.active_profile_id is None:
            return None, False
        queue = profile_outbox_path(state.profiles_root, state.active_profile_id)
        monitoring = state.collection_enabled and current_core_lease(self.state_file, state)
        signals, _ = inspect_activity(queue, self.data_dir / "lan-relay.sqlite", monitoring)
        return signals.get(agent, (None, False))

    def _inactive(self, agent, installed):
        return self._status(agent, installed, "not_enabled" if installed else "not_installed",
                            "Agent Monitor hooks are disabled." if installed else "Agent installation not found.",
                            "Enable Agent Monitor hooks." if installed else "Install the agent, then check again.")

    def _needs_repair(self, agent, installed, missing):
        return self._status(agent, installed, "error", "Managed hooks are missing." if missing else
                            "The packaged helper command has changed or is unavailable.",
                            "Restore the packaged helper if needed, then choose Repair.", owned=True, repair=True)

    @staticmethod
    def _contains_unowned(agent, groups, desired):
        return any((key in groups if agent == "antigravity" else group in groups.get(key, []))
                   for key, group in desired.items())

    @staticmethod
    def _inspect(agent, path, groups, record):
        if record is None:
            return []
        if record["path"] != str(path):
            raise HookConflict("Agent config directory changed. Restore the recorded path before editing hooks.")
        command = record["command"]
        expected = expected_groups(agent, command)
        slots = record["slots"]
        if (record["digest"] != digest(command.encode()) or slots.keys() != expected.keys()
                or any(entry["group"] != expected[key] for key, entry in slots.items())):
            raise HookConflict("Hook ownership metadata is corrupt. Restore the ownership backup.")
        missing = []
        for key, entry in slots.items():
            index, owned = entry["index"], entry["group"]
            if agent == "antigravity":
                if key not in groups:
                    missing.append(key)
                elif groups[key] != owned:
                    raise HookConflict("The managed Antigravity group was edited. Restore it before retrying.")
                continue
            items = groups.get(key, [])
            if type(index) is not int or index < 0:
                raise HookConflict("Invalid owned hook slot metadata.")
            matches = [i for i, item in enumerate(items) if item == owned]
            if matches == [index]:
                continue
            if not matches and index >= len(items):
                missing.append(key)
                continue
            raise HookConflict("A managed hook was edited, moved, or duplicated. Restore it before retrying.")
        return missing

    @staticmethod
    def _install(agent, path, groups, desired, record, missing):
        old = record["slots"] if record else {}
        states, _ = codex_state(path) if agent == "codex" else ({}, False)
        if not record and AgentManager._contains_unowned(agent, groups, desired):
            raise HookConflict("An unowned hook occupies the managed slot. Review the agent settings.")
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
                    if group in items:
                        raise HookConflict("A matching hook already exists outside the owned slot.")
                    index = len(items)
                    # An empty group prevents unrelated Codex trust indexes from shifting.
                    # Do not reuse an old trust slot for a new registration.
                    if agent == "codex" and not (key in old and old[key] == {"index": index, "group": group}):
                        while codex_key(path, key, index) in states:
                            items.append({"hooks": []})
                            index += 1
                    items.append(group)
            slots[key] = {"index": index, "group": group}
        return slots

    @staticmethod
    def _remove(agent, groups, slots, missing):
        for key, entry in slots.items():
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
                if not items:
                    del groups[key]

    def detect_all(self):
        return [self.check(agent) for agent in NAMES]

    def enable(self, agent_id):
        return self._apply(self._agent_id(agent_id), "enable")

    def check(self, agent_id):
        return self._apply(self._agent_id(agent_id), "check")

    def repair(self, agent_id):
        return self._apply(self._agent_id(agent_id), "repair")

    def disable(self, agent_id):
        return self._apply(self._agent_id(agent_id), "disable")

    def cleanup_all(self):
        return {agent: self.disable(agent) for agent in NAMES}
