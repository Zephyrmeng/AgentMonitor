"""Detect all 9 local agents and edit only the hook groups registered by this installation."""
from datetime import datetime, timezone
import json, os, shutil, sys
from pathlib import Path

from platform_adapters.atomic_fs import atomic_write, timestamped_backup
from platform_adapters.locks import RoutingLock
from ._agent_antigravity_ops import antigravity_plugin_dir, apply_antigravity_native_plugin, use_antigravity_native_plugin
from ._agent_codex_and_batch import (
    attach_agent_discovery_fields, enable_all_installed_agents, ensure_codex_hooks_feature_preserving_trust,
    inspect_all_hook_health, sync_agent_opt_out,
)
from ._agent_dsh_lifecycle import apply_dsh_agent
from ._agent_opt_out import AGENT_ALIASES as _ALIASES, set_agent_opt_out
from ._agent_hooks import (
    HookConflict, NAMES, SOURCES, config_dir, digest, expected_groups,
    helper_args, hook_command, hook_groups, json_bytes, known_apps, plain_file, read_document, read_raw_file, trusted,
)
from ._agent_hooks_dsh import DSH_PATCH_FILENAME, resolve_dsh_home
from ._agent_hooks_extended import (
    check_agent_policy_conflict, detect_cli_or_data_dir, resolve_multi_env_dir,
    resolve_qoder_config_dir, zcode_command_token, zcode_process_handler,
)
from ._agent_hooks_toml import TomlHookError, parse_kimi_toml, rewrite_kimi_toml
from ._agent_ownership import (
    CORRUPT_MANIFEST_DETAIL, CORRUPT_RECORD_DETAIL, UPGRADE_DETAIL, contains_unowned,
    discover_live_corrupt_entries, has_instance_hooks_json, inspect_recorded_json,
    inspect_recorded_kimi, install_recorded_json, install_recorded_kimi, is_instance_handler,
    load_salvage_entries, remove_recorded_json, salvage_install_json, salvage_kimi,
    salvage_remove_json, schema_drifted, validate_ownership_record,
)
from ._route_config import mirror_private_backup


class AgentManager:
    def __init__(self, data_dir, helper_executable, state_file, *, home_dir=None, env=None,
                 platform=None, last_signal=None, control_enabled_provider=None, on_agent_disabled=None):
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
        self._control_enabled_provider = control_enabled_provider
        self._on_agent_disabled = on_agent_disabled
        self.paths = {
            "claude": config_dir(self.home, self.env.get("CLAUDE_CONFIG_DIR"), ".claude", self.env) / "settings.json",
            "codex": config_dir(self.home, self.env.get("CODEX_HOME"), ".codex", self.env) / "hooks.json",
            "antigravity": (self.home / ".gemini" / "config").resolve() / "hooks.json",
            "workbuddy": resolve_multi_env_dir(
                self.home, self.env, ("WORKBUDDY_CONFIG_DIR",), ".workbuddy", config_dir,
            ) / "settings.json",
            "codebuddy": resolve_multi_env_dir(
                self.home, self.env, ("CODEBUDDY_CONFIG_DIR",), ".codebuddy", config_dir,
            ) / "settings.json",
            "kimi_code": config_dir(self.home, self.env.get("KIMI_CODE_HOME"), ".kimi-code", self.env) / "config.toml",
            "zcode": config_dir(self.home, self.env.get("ZCODE_CONFIG_DIR"), ".zcode/cli", self.env) / "config.json",
            "qwen_code": resolve_multi_env_dir(
                self.home, self.env, ("QWEN_RUNTIME_DIR", "QWEN_HOME"), ".qwen", config_dir,
            ) / "settings.json",
            "qoder": resolve_qoder_config_dir(self.home, self.env, config_dir) / "settings.json",
            "deepseek_harness": resolve_dsh_home(self.home, self.env, config_dir) / DSH_PATCH_FILENAME,
        }

    def _agent_id(self, agent_id):
        agent = _ALIASES.get(agent_id, agent_id)
        if agent not in NAMES:
            raise ValueError("Unknown agent.")
        return agent

    def _installed(self, agent):
        path = self.paths[agent]
        if agent == "antigravity" and antigravity_plugin_dir(self.home, self.env).is_dir():
            return True
        return (path.exists()
                or detect_cli_or_data_dir(agent, path, self.home, self.env, platform=self.platform)
                or known_apps(agent, self.home, self.env, self.platform))

    def _command_and_desired(self, agent):
        if agent == "zcode":
            handler = zcode_process_handler(self.helper, self.state_file)
            token = zcode_command_token(handler)
            return token, expected_groups("zcode", handler)
        command = hook_command(self.helper, self.state_file, SOURCES[agent], self.platform, self.env)
        control_enabled = bool(self._control_enabled_provider()) if self._control_enabled_provider is not None else False
        return command, expected_groups(agent, command, control_enabled=control_enabled)

    def _salvage_corrupt_manifest(self, base_entries=None):
        entries = dict(base_entries) if isinstance(base_entries, dict) else load_salvage_entries(self.manifest)
        discover_live_corrupt_entries(
            self.paths, self.state_file, self._command_and_desired, entries, home=self.home, env=self.env,
        )
        return {"agents": entries}, True

    def _load_journal(self):
        try:
            raw, journal = read_document(self.manifest)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            if not plain_file(self.manifest):
                raise
            return self._salvage_corrupt_manifest()
        if raw is None:
            return {"agents": {}}, False
        entries = journal.get("agents") if isinstance(journal, dict) else None
        if not isinstance(entries, dict):
            return self._salvage_corrupt_manifest()
        pending = journal.get("pending")
        if pending is not None:
            if not isinstance(pending, dict) or pending.get("agent") not in self.paths:
                seed = {k: v for k, v in entries.items() if isinstance(k, str) and isinstance(v, dict)}
                return self._salvage_corrupt_manifest(seed)
            path = self.paths[pending["agent"]]
            if str(path) != pending.get("path"):
                raise HookConflict("Hook path changed during an update. Restore the original config directory.")
            target_raw = read_raw_file(path)
            if digest(target_raw) == pending.get("after"):
                self._record(entries, pending["agent"], pending.get("record"))
            elif digest(target_raw) != pending.get("before"):
                raise HookConflict("Hook update interrupted by an external edit. Check the timestamped backup.")
            atomic_write(self.manifest, json_bytes({"agents": entries}))
        return {"agents": entries}, False

    @staticmethod
    def _record(entries, agent, record):
        if record is None:
            entries.pop(agent, None)
        else:
            entries[agent] = record

    def _write_manifest_only(self, journal, agent, record):
        if plain_file(self.manifest):
            timestamped_backup(self.manifest)
        self._record(journal["agents"], agent, record)
        atomic_write(self.manifest, json_bytes({"agents": journal["agents"]}))

    def _commit(self, journal, agent, path, raw, new_bytes, record, *, force_manifest=False):
        if digest(raw) == digest(new_bytes):
            if force_manifest or journal["agents"].get(agent) != record:
                self._write_manifest_only(journal, agent, record)
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if read_raw_file(path) != raw:
            raise HookConflict("Hook configuration changed during the update. Retry after the agent finishes editing.")
        if raw is not None:
            timestamped_backup(path)
            mirror_private_backup(self.data_dir, agent, path, raw)
        if plain_file(self.manifest):
            timestamped_backup(self.manifest)
        clean_journal = {"agents": journal["agents"]}
        pending = {"agent": agent, "path": str(path), "before": digest(raw),
                   "after": digest(new_bytes), "record": record}
        atomic_write(self.manifest, json_bytes({**clean_journal, "pending": pending}))
        if read_raw_file(path) != raw:
            atomic_write(self.manifest, json_bytes(clean_journal))
            raise HookConflict("Hook configuration changed during the update. Retry after the agent finishes editing.")
        atomic_write(path, new_bytes)
        self._record(clean_journal["agents"], agent, record)
        atomic_write(self.manifest, json_bytes(clean_journal))

    def _status(self, agent, installed, status, detail, guidance="", *, owned=False, signal=None, repair=False):
        base = {"id": agent, "name": NAMES[agent], "installed": installed, "status": status,
                "detail": detail, "config_path": str(self.paths[agent]),
                "can_enable": status == "not_enabled", "can_repair": repair,
                "can_disable": owned, "last_signal_at": signal, "guidance": guidance}
        return attach_agent_discovery_fields(self, agent, base)

    def _finish_connected_status(self, agent, path, doc, record, installed):
        if agent not in ("kimi_code", "deepseek_harness"):
            policy_err = check_agent_policy_conflict(agent, doc, platform=self.platform, env=self.env)
            if policy_err:
                raise HookConflict(policy_err)
        signal, recent = self.last_signal(agent)
        if signal and self._timestamp(signal) < self._timestamp(record["registered_at"]):
            signal, recent = None, False
        if agent == "codex" and not trusted(path, record["slots"], platform=self.platform, env=self.env):
            detail = ("Recent Codex signal observed, but not all managed hooks are trusted."
                      if recent else "Codex hooks are registered.")
            return self._status(agent, installed, "awaiting_trust", detail,
                                "Review and trust Agent Monitor in Codex CLI /hooks or Codex Desktop Settings → Hooks.",
                                owned=True, signal=signal)
        return self._status(agent, installed, "connected_active" if recent else "connected_idle",
                            "Recent agent signal observed." if recent else "Hook configuration verified.",
                            owned=True, signal=signal)

    def _handle_corrupt_kimi(self, action, journal, manifest_corrupt, record, raw, hooks_list, installed):
        agent, path = "kimi_code", self.paths["kimi_code"]
        command, desired = self._command_and_desired(agent)
        has_live = any(is_instance_handler(agent, it, self.state_file, command) for it in hooks_list)
        from_corrupt_manifest = manifest_corrupt or (isinstance(record, dict) and record.get("corrupt_manifest") is True)
        detail = CORRUPT_MANIFEST_DETAIL if from_corrupt_manifest else CORRUPT_RECORD_DETAIL
        if action in ("check", "enable"):
            return self._status(
                agent, installed, "error", detail,
                "Choose Repair to rebuild ownership metadata, or Disable to remove managed hooks.",
                owned=bool(has_live or record is not None), repair=True,
            )
        if action == "disable":
            new_bytes, _ = salvage_kimi("disable", raw, hooks_list, desired, self.state_file, command)
            if new_bytes != raw and new_bytes is not None:
                self._commit(journal, agent, path, raw, new_bytes, None, force_manifest=True)
            else:
                if read_raw_file(path) != raw:
                    raise HookConflict("Hook configuration changed during the update. Retry.")
                self._write_manifest_only(journal, agent, None)
            return self._inactive(agent, self._installed(agent))
        if not self._helper_ready():
            raise HookConflict("Hook helper is unavailable. Restore the packaged helper and retry.")
        if not installed and not has_live:
            self._write_manifest_only(journal, agent, None)
            return self._inactive(agent, False)
        new_bytes, slots = salvage_kimi("repair", raw, hooks_list, desired, self.state_file, command)
        new_rec = {"path": str(path), "command": command, "digest": digest(command.encode()),
                   "slots": slots, "registered_at": datetime.now(timezone.utc).isoformat()}
        self._commit(journal, agent, path, raw, new_bytes, new_rec, force_manifest=True)
        return self._finish_connected_status(agent, path, {}, new_rec, True)

    def _apply_kimi(self, action, journal, manifest_corrupt, record, installed):
        agent, path = "kimi_code", self.paths["kimi_code"]
        raw = read_raw_file(path)
        try:
            _, doc, _ = parse_kimi_toml(raw)
        except TomlHookError as exc:
            raise HookConflict(str(exc)) from exc
        hooks_list = doc.get("hooks", [])
        rec_state = validate_ownership_record(agent, path, record)
        if rec_state == "corrupt":
            return self._handle_corrupt_kimi(action, journal, manifest_corrupt, record, raw, hooks_list, installed)
        owned = rec_state == "valid"
        if not installed and not owned:
            return self._inactive(agent, installed)
        command, desired = self._command_and_desired(agent)
        missing, live_indices = inspect_recorded_kimi(hooks_list, record if owned else None)
        drifted = owned and schema_drifted(record, command, desired)

        if action == "disable":
            if len(missing) != len(record["slots"]):
                deletes = {live_indices[key] for key in record["slots"] if key not in missing}
                try:
                    new_bytes, _ = rewrite_kimi_toml(raw, delete_indices=deletes)
                except TomlHookError as exc:
                    raise HookConflict(str(exc)) from exc
                self._commit(journal, agent, path, raw, new_bytes, None)
            else:
                if read_raw_file(path) != raw:
                    raise HookConflict("Hook configuration changed during the update. Retry.")
                self._write_manifest_only(journal, agent, None)
            return self._inactive(agent, self._installed(agent))

        if action in ("enable", "repair"):
            if not self._helper_ready():
                raise HookConflict("Hook helper is unavailable. Restore the packaged helper and retry.")
            if owned and action == "enable" and (missing or drifted):
                return self._needs_repair(agent, installed, missing, upgrade=drifted and record["command"] == command)
            if not owned or missing or drifted:
                new_bytes, slots = install_recorded_kimi(raw, hooks_list, desired, record, missing, live_indices)
                record = {"path": str(path), "command": command, "digest": digest(command.encode()),
                          "slots": slots, "registered_at": datetime.now(timezone.utc).isoformat()}
                self._commit(journal, agent, path, raw, new_bytes, record)
                owned = True
                missing, drifted = [], False

        if not owned:
            if any(entry in hooks_list for entry in desired.values()):
                raise HookConflict("An identical hook has no ownership record. Review it in ~/.kimi-code/config.toml.")
            return self._inactive(agent, installed)
        if missing and action == "check":
            return self._needs_repair(agent, installed, missing)
        if drifted or not self._helper_ready():
            return self._needs_repair(agent, installed, [], upgrade=drifted and record["command"] == command and self._helper_ready())
        return self._finish_connected_status(agent, path, {}, record, installed)

    def _handle_corrupt_json(self, agent, action, journal, manifest_corrupt, record, path, raw, doc, groups,
                             installed, had_hooks_key, prior_zcode_enabled):
        command, desired = self._command_and_desired(agent)
        has_live = has_instance_hooks_json(agent, groups, self.state_file, command)
        from_corrupt_manifest = manifest_corrupt or (isinstance(record, dict) and record.get("corrupt_manifest") is True)
        detail = CORRUPT_MANIFEST_DETAIL if from_corrupt_manifest else CORRUPT_RECORD_DETAIL
        if action in ("check", "enable"):
            return self._status(
                agent, installed, "error", detail,
                "Choose Repair to rebuild ownership metadata, or Disable to remove managed hooks.",
                owned=bool(has_live or record is not None), repair=True,
            )
        if action == "disable":
            changed = salvage_remove_json(agent, doc, groups, record, self.state_file, command)
            if changed:
                self._commit(journal, agent, path, raw, json_bytes(doc), None, force_manifest=True)
            else:
                if read_raw_file(path) != raw:
                    raise HookConflict("Hook configuration changed during the update. Retry.")
                self._write_manifest_only(journal, agent, None)
            return self._inactive(agent, self._installed(agent))
        if not self._helper_ready():
            raise HookConflict("Hook helper is unavailable. Restore the packaged helper and retry.")
        if not installed and not has_live:
            self._write_manifest_only(journal, agent, None)
            return self._inactive(agent, False)
        if agent == "antigravity":
            policy_err = check_agent_policy_conflict(agent, doc, platform=self.platform, env=self.env)
            if policy_err:
                raise HookConflict(policy_err)
        slots = salvage_install_json(
            agent, path, doc, groups, desired, self.state_file, command, platform=self.platform, env=self.env,
        )
        new_rec = {
            "path": str(path), "command": command, "digest": digest(command.encode()),
            "slots": slots, "registered_at": datetime.now(timezone.utc).isoformat(),
        }
        if agent == "zcode":
            prev_dict = record if isinstance(record, dict) else {}
            new_rec["prior_hooks_enabled"] = prev_dict.get("prior_hooks_enabled", prior_zcode_enabled)
            new_rec["had_hooks_key"] = prev_dict.get("had_hooks_key", had_hooks_key)
        self._commit(journal, agent, path, raw, json_bytes(doc), new_rec, force_manifest=True)
        return self._finish_connected_status(agent, path, doc, new_rec, True)

    def _apply(self, agent, action):
        installed = False
        owned = False
        try:
            with RoutingLock(self.data_dir / "managed-hooks.lock"):
                journal, manifest_corrupt = self._load_journal()
                record = journal["agents"].get(agent)
                installed = self._installed(agent)
                if agent == "deepseek_harness":
                    owned = isinstance(record, dict)
                    res = apply_dsh_agent(self, action, journal, manifest_corrupt, record, installed)
                    return sync_agent_opt_out(self.data_dir, agent, action, res)
                if agent == "antigravity" and (
                    use_antigravity_native_plugin(self.home, self.env, self.platform, record)
                    or (action in ("enable", "repair") and self.platform != "test"
                        and (self.env.get("AGENT_MONITOR_AGY_NATIVE_PLUGIN") or "").strip() != "0")
                ):
                    owned = isinstance(record, dict)
                    res = apply_antigravity_native_plugin(self, action, journal, manifest_corrupt, record, installed)
                    return sync_agent_opt_out(self.data_dir, agent, action, res)
                if agent == "kimi_code":
                    if action == "disable" and record is None:
                        return sync_agent_opt_out(self.data_dir, agent, action, self._inactive(agent, installed))
                    res = self._apply_kimi(action, journal, manifest_corrupt, record, installed)
                    return sync_agent_opt_out(self.data_dir, agent, action, res)

                path = self.paths[agent]
                rec_state = validate_ownership_record(agent, path, record)
                owned = rec_state == "valid"
                if action == "disable" and rec_state == "none":
                    return sync_agent_opt_out(self.data_dir, agent, action, self._inactive(agent, installed))
                raw, doc = read_document(path)
                had_hooks_key = "hooks" in doc
                prior_zcode_enabled = (doc.get("hooks", {}).get("enabled")
                                       if agent == "zcode" and isinstance(doc.get("hooks"), dict) else None)
                groups = hook_groups(doc, agent)
                if rec_state == "corrupt":
                    res = self._handle_corrupt_json(
                        agent, action, journal, manifest_corrupt, record, path, raw, doc, groups,
                        installed, had_hooks_key, prior_zcode_enabled,
                    )
                    return sync_agent_opt_out(self.data_dir, agent, action, res)
                if not installed and not owned:
                    return sync_agent_opt_out(self.data_dir, agent, action, self._inactive(agent, installed))
                command, desired = self._command_and_desired(agent)
                missing = inspect_recorded_json(agent, groups, record if owned else None)
                drifted = owned and schema_drifted(record, command, desired)
                if action == "disable":
                    if len(missing) != len(record["slots"]):
                        remove_recorded_json(agent, doc, groups, record, missing)
                        self._commit(journal, agent, path, raw, json_bytes(doc), None)
                    else:
                        if read_raw_file(path) != raw:
                            raise HookConflict("Hook configuration changed during the update. Retry.")
                        self._write_manifest_only(journal, agent, None)
                    return sync_agent_opt_out(self.data_dir, agent, action, self._inactive(agent, self._installed(agent)))

                if action in ("enable", "repair"):
                    if not self._helper_ready():
                        raise HookConflict("Hook helper is unavailable. Restore the packaged helper and retry.")
                    if agent == "antigravity":
                        policy_err = check_agent_policy_conflict(agent, doc, platform=self.platform, env=self.env)
                        if policy_err:
                            raise HookConflict(policy_err)
                    if owned and action == "enable" and (missing or drifted):
                        return self._needs_repair(agent, installed, missing, upgrade=drifted and record["command"] == command)
                    if not owned or missing or drifted or (
                        agent == "zcode" and doc.get("hooks", {}).get("enabled") is not True
                    ):
                        prev_record = record
                        slots = install_recorded_json(
                            agent, path, doc, groups, desired, prev_record, missing,
                            platform=self.platform, env=self.env,
                        )
                        record = {
                            "path": str(path), "command": command, "digest": digest(command.encode()),
                            "slots": slots, "registered_at": datetime.now(timezone.utc).isoformat(),
                        }
                        if agent == "zcode":
                            record["prior_hooks_enabled"] = (
                                prev_record.get("prior_hooks_enabled", prior_zcode_enabled)
                                if prev_record else prior_zcode_enabled
                            )
                            record["had_hooks_key"] = (
                                prev_record.get("had_hooks_key", had_hooks_key)
                                if prev_record else had_hooks_key
                            )
                        self._commit(journal, agent, path, raw, json_bytes(doc), record)
                        if agent == "codex":
                            ensure_codex_hooks_feature_preserving_trust(
                                path, data_dir=self.data_dir, home=self.home,
                                env=self.env, platform=self.platform,
                            )
                        set_agent_opt_out(self.data_dir, agent, False)
                        owned = True
                        missing, drifted = [], False
                if not owned:
                    if contains_unowned(agent, groups, desired):
                        raise HookConflict("An identical hook has no ownership record. Review it in the agent settings.")
                    if agent == "antigravity":
                        policy_err = check_agent_policy_conflict(agent, doc, platform=self.platform, env=self.env)
                        if policy_err:
                            raise HookConflict(policy_err)
                    return self._inactive(agent, installed)
                if missing and action == "check":
                    return sync_agent_opt_out(self.data_dir, agent, action, self._needs_repair(agent, installed, missing))
                if drifted or not self._helper_ready():
                    res = self._needs_repair(
                        agent, installed, [], upgrade=drifted and record["command"] == command and self._helper_ready(),
                    )
                    return sync_agent_opt_out(self.data_dir, agent, action, res)
                res = self._finish_connected_status(agent, path, doc, record, installed)
                return sync_agent_opt_out(self.data_dir, agent, action, res)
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

    def _needs_repair(self, agent, installed, missing, *, upgrade=False):
        detail = ("Managed hooks are missing." if missing
                  else (UPGRADE_DETAIL if upgrade else "The packaged helper command has changed or is unavailable."))
        return self._status(agent, installed, "error", detail,
                            "Restore the packaged helper if needed, then choose Repair.", owned=True, repair=True)

    def detect_all(self): return [self.check(agent) for agent in NAMES]
    def enable_all(self): return enable_all_installed_agents(self)
    def hook_health(self): return inspect_all_hook_health(self)
    def enable(self, agent_id): return self._apply(self._agent_id(agent_id), "enable")
    def check(self, agent_id): return self._apply(self._agent_id(agent_id), "check")
    def repair(self, agent_id): return self._apply(self._agent_id(agent_id), "repair")
    def disable(self, agent_id):
        agent = self._agent_id(agent_id)
        res = self._apply(agent, "disable")
        if self._on_agent_disabled is not None and (res.get("opted_out") is True or res.get("status") in ("not_enabled", "not_installed")):
            self._on_agent_disabled(agent)
        return res
    def cleanup_all(self): return {agent: self.disable(agent) for agent in NAMES}
