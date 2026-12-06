"""Back up a manual install and stage a separate remote profile for cutover."""
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
from uuid import uuid4

from collector.sender import validate_endpoint
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.locks import ProcessLock
from platform_adapters.secrets import SecretStore, _private_directory

from ._agent_hooks import digest, json_bytes
from ._legacy_install import (
    FILES, OUTBOX, SERVICE, LegacyLaunchAgent, MigrationConflict, assert_no_manual_sender, delivery_lock,
    pending_queue_count, private_file, read_file, regular_file, restore_legacy_hooks, retire_legacy_hooks,
    sqlite_snapshot, validate_legacy_hook_restore,
)
from .profiles import (
    Profile, ProfileStore, _json_object, _read_json, current_core_lease,
    profile_outbox_path, read_runtime_state, routing_lock,
)


@dataclass(frozen=True)
class _LegacySetup:
    files: dict = field(repr=False)
    writer: str = field(repr=False)
    viewer: str | None = field(repr=False)
    endpoint: str
    plist: bytes | None
    was_loaded: bool
    installer_manifest: bytes | None = field(repr=False)


class MigrationManager:
    def __init__(self, data_dir, *, secret_store=None, home_dir=None, env=None, platform=None,
                 command_runner=subprocess.run, mapping_path=None):
        self.data_dir = Path(data_dir).resolve()
        self.store = ProfileStore(self.data_dir)
        self.secrets = secret_store if secret_store is not None else SecretStore(self.data_dir)
        self.platform = platform or sys.platform
        self.env = dict(os.environ if env is None else env)
        home_key = "USERPROFILE" if self.platform == "win32" else "HOME"
        self.home = Path(home_dir or self.env.get(home_key) or Path.home()).resolve()
        local = Path(self.env.get("LOCALAPPDATA") or self.home / "AppData/Local").resolve()
        self.legacy = (local if self.platform == "win32" else self.home / "Library/Application Support") / "AgentMonitor-P0"
        self.launch_agent = (
            LegacyLaunchAgent(self.home / "Library/LaunchAgents" / f"{SERVICE}.plist", self.legacy, command_runner)
            if self.platform == "darwin" else None
        )
        self.run = command_runner
        self.mapping = Path(mapping_path) if mapping_path is not None else self.data_dir / "mapping.json"
        self.journal = self.data_dir / "migration-state.json"
        self.state_path = self.data_dir / "runtime-state.json"
        self._plan_key = secrets.token_bytes(32)

    def _record(self):
        return _read_json(self.journal) if regular_file(self.journal) else None

    def detect(self):
        path = self.launch_agent.path if self.launch_agent else None
        legacy = self.legacy
        files = [name for name in (*FILES, OUTBOX) if (legacy / name).exists()]
        return {"detected": legacy.is_dir() or (path is not None and path.exists()),
                "legacy_dir": str(legacy), "launch_agent": str(path) if path else None,
                "files": files, "migration": self._record()}

    def plan(self, *, confirm_manual_stopped=False):
        detection = self.detect()
        status = detection["migration"]
        steps = [
            "Create a private backup of legacy configuration, credentials and the unacknowledged SQLite queue.",
            "Verify and detach the managed LaunchAgent, or verify the manually stopped legacy sender (note: manual foreground relaunches cannot be blocked externally).",
            "Back up and retire legacy collector.hook_cli entries targeting the legacy outbox so dual capture does not continue.",
            "Copy the workspace mapping and stage credentials in the current user's secure store.",
            "Import a consistent queue into a new REMOTE profile. Select that profile separately to send.",
            "Preserve legacy data for rollback. Enable the desktop hooks for new activity.",
        ]
        plan = {**detection, "steps": steps, "can_apply": False, "requires_confirmation": False,
                "ownership_conflict": None, "plan_id": None}
        if status and status["phase"] != "rolled_back":
            plan["ownership_conflict"] = "A migration already exists. Roll it back before importing again."
        elif not detection["detected"]:
            plan["ownership_conflict"] = "No legacy manual installation was found."
        else:
            try:
                setup = self._prepare(confirm_manual_stopped)
                before = read_file(self.mapping)
            except (MigrationConflict, OSError, ValueError, subprocess.SubprocessError) as exc:
                plan["ownership_conflict"] = (str(exc) if isinstance(exc, MigrationConflict)
                                              else "Cannot verify legacy files or sender ownership.")
                plan["requires_confirmation"] = (
                    isinstance(exc, MigrationConflict) and str(exc).startswith("Stop the manual")
                )
            else:
                plan.update(can_apply=True, launch_agent_loaded=setup.was_loaded,
                            plan_id=self._plan_id(setup, before))
        return plan

    def _prepare(self, confirmed):
        if (self.legacy.resolve() != self.legacy or self.legacy == self.data_dir
                or self.data_dir.is_relative_to(self.legacy)):
            raise MigrationConflict("Choose a desktop data directory separate from the legacy installation.")
        launch, fallback, was_loaded, manifest = (
            self.launch_agent.verify() if self.launch_agent else (None, None, False, None)
        )
        if launch is None:
            assert_no_manual_sender(self.legacy, self.platform, self.run, self.env)
            if not confirmed:
                raise MigrationConflict("Stop the manual legacy sender, disable any login registration, and confirm.")
        files = {"mapping.json": read_file(self.legacy / "mapping.json"),
                 "relay-endpoint": private_file(self.legacy / "relay-endpoint", 1024),
                 "relay-write.secret": private_file(self.legacy / "relay-write.secret", 4096),
                 "relay-viewer-remote.secret": private_file(self.legacy / "relay-viewer-remote.secret", 4096)}
        mapping = files["mapping.json"]
        if mapping is not None and not isinstance(json.loads(mapping, object_pairs_hook=_json_object), dict):
            raise MigrationConflict("The legacy workspace mapping must be a JSON object.")
        raw_endpoint = files["relay-endpoint"]
        if raw_endpoint is None and fallback is None:
            raise MigrationConflict("The legacy relay endpoint file is missing.")
        endpoint = validate_endpoint(raw_endpoint.decode("utf-8").strip() if raw_endpoint is not None
                                     else fallback).geturl()
        writer = self._token(files["relay-write.secret"], "collector")
        if writer is None or writer.lower().startswith(("amv_", "amv1-")):
            raise MigrationConflict("A valid legacy collector credential is required.")
        viewer = self._token(files["relay-viewer-remote.secret"], "viewer")
        if viewer and (viewer == writer or viewer.lower().startswith(("amc_", "amc1-"))):
            raise MigrationConflict("Replace the legacy viewer credential with a read-only viewer token.")
        return _LegacySetup(files, writer, viewer, endpoint, launch, was_loaded, manifest)

    @staticmethod
    def _token(raw, role):
        if raw is None:
            return None
        token = raw.decode("utf-8").strip()
        if not token or not all(33 <= ord(char) <= 126 for char in token):
            raise MigrationConflict(f"The legacy {role} credential is invalid.")
        return token

    def _plan_id(self, setup, before):
        signature = [str(self.legacy), setup.endpoint, setup.was_loaded, digest(setup.plist),
                     digest(setup.installer_manifest), digest(before),
                     *[digest(setup.files[name]) for name in FILES]]
        return hmac.new(self._plan_key, json_bytes(signature), "sha256").hexdigest()

    @contextmanager
    def _idle_delivery(self):
        lock = delivery_lock(self.data_dir)
        try:
            lock.acquire()
        except RuntimeError:
            raise MigrationConflict("A desktop delivery is still finishing. Stop monitoring and retry.") from None
        try:
            yield
        finally:
            lock.release()

    def _require_stopped(self):
        if self.state_path.is_file():
            state = read_runtime_state(self.state_path)
            if state.collection_enabled and current_core_lease(self.state_path, state):
                raise MigrationConflict("Stop desktop monitoring before migrating or rolling back.")

    def apply(self, *, confirm_manual_stopped=False, plan_id=None):
        with ProcessLock(self.data_dir / "migration.lock"), self._idle_delivery():
            with routing_lock(self.state_path):
                self._require_stopped()
            existing = self._record()
            if existing and existing["phase"] == "applied":
                return {"applied": True, **existing}
            if existing and existing["phase"] != "rolled_back":
                raise MigrationConflict("An interrupted migration needs rollback before retrying.")
            setup = self._prepare(confirm_manual_stopped)
            before = read_file(self.mapping)
            if plan_id is not None and self._plan_id(setup, before) != plan_id:
                raise MigrationConflict("Legacy or desktop configuration changed. Review a fresh migration plan.")
            profile_id = str(uuid4())
            profile = Profile(profile_id, "remote", endpoint=setup.endpoint, cred_ref=f"collector-{profile_id}")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            bundle = self.data_dir / "migration-backups" / stamp
            with _private_directory(bundle):
                pass
            copied = setup.files["mapping.json"]
            record = {"phase": "applying", "profile_id": profile_id, "backup": stamp,
                      "launch_agent_loaded": setup.was_loaded, "launch_agent_saved": setup.plist is not None,
                      "launch_agent_digest": digest(setup.plist), "mapping_before": digest(before),
                      "mapping_after": digest(copied), "legacy_dir": str(self.legacy),
                      "viewer_saved": setup.viewer is not None, "retired_legacy_hooks": []}
            self._backup(bundle, setup, before, record)
            atomic_write(self.journal, json_bytes(record))
            try:
                if setup.plist is not None:
                    self.launch_agent.detach(setup.plist, setup.was_loaded, setup.installer_manifest)
                assert_no_manual_sender(self.legacy, self.platform, self.run, self.env)
                retired = retire_legacy_hooks(self.home, self.env, self.legacy, bundle)
                if retired:
                    record["retired_legacy_hooks"] = retired
                    atomic_write(self.journal, json_bytes(record))
                if regular_file(self.legacy / OUTBOX):
                    # Copy only after legacy ACKs have stopped, and keep the pre-cutover snapshot too.
                    cutover = bundle / "cutover-outbox.sqlite"
                    sqlite_snapshot(self.legacy / OUTBOX, cutover)
                    path = self._queue(profile_id)
                    path.parent.mkdir(mode=0o700, parents=True)
                    sqlite_snapshot(cutover, path)
                    self._reset_delivery(path)
                if copied is not None:
                    if digest(read_file(self.mapping)) != record["mapping_before"]:
                        raise MigrationConflict("Desktop mapping changed during migration. Review it before retrying.")
                    atomic_write(self.mapping, copied)
                self.secrets.store(profile.cred_ref, setup.writer)
                if setup.viewer is not None:
                    self.secrets.store(f"viewer-{profile_id}", setup.viewer)
                self.store.save(profile)
                record["phase"] = "applied"
                atomic_write(self.journal, json_bytes(record))
            except Exception:
                self._rollback(record)
                raise
            return {"applied": True, **record}

    def _backup(self, bundle, setup, before, record):
        for name, raw in setup.files.items():
            if raw is not None:
                atomic_write(bundle / name, raw)
        if before is not None:
            atomic_write(bundle / "desktop-mapping.before", before)
        if setup.plist is not None:
            atomic_write(bundle / f"{SERVICE}.plist", setup.plist)
            atomic_write(bundle / "legacy-installer-manifest.json", setup.installer_manifest)
        if regular_file(self.legacy / OUTBOX):
            sqlite_snapshot(self.legacy / OUTBOX, bundle / OUTBOX)
        atomic_write(bundle / "manifest.json", json_bytes(record))

    def _queue(self, profile_id):
        return profile_outbox_path(self.data_dir / "profiles", profile_id)

    @staticmethod
    def _reset_delivery(path):
        with closing(sqlite3.connect(path)) as db, db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "queue" not in tables:
                raise MigrationConflict("The legacy outbox has no Agent Monitor queue.")
            if "in_flight" in tables:
                db.execute("DELETE FROM in_flight")
            if "retry" in tables:
                db.execute("UPDATE retry SET failures=0, next_at=0")

    def assert_profile_safe(self, profile_id):
        record = self._record()
        if record and record["profile_id"] == profile_id:
            if record["phase"] != "applied":
                raise MigrationConflict("This migrated profile is unavailable. Finish migration or rollback.")
            if record["launch_agent_saved"]:
                self.launch_agent.assert_detached()
            assert_no_manual_sender(self.legacy, self.platform, self.run, self.env)

    def rollback(self):
        with ProcessLock(self.data_dir / "migration.lock"), self._idle_delivery():
            record = self._record()
            if not record:
                return {"rolled_back": False, "detail": "No migration has been applied."}
            if record["phase"] != "rolled_back":
                self._rollback(record)
            return {"rolled_back": True, **record}

    def _rollback(self, record):
        if (record["legacy_dir"] != str(self.legacy)
                or (record["launch_agent_saved"] and self.launch_agent is None)):
            raise MigrationConflict("The legacy installation location changed. Restore it before rollback.")
        stamp = record["backup"]
        if not stamp or any(char not in "0123456789TZ." for char in stamp) or stamp in (".", ".."):
            raise MigrationConflict("Invalid migration backup reference.")
        bundle = self.data_dir / "migration-backups" / stamp
        profile_id = record["profile_id"]
        queue = self._queue(profile_id)
        original = read_file(bundle / f"{SERVICE}.plist") if record["launch_agent_saved"] else None
        if record["launch_agent_saved"]:
            if original is None or digest(original) != record["launch_agent_digest"]:
                raise MigrationConflict("The backed-up LaunchAgent plist is missing or damaged.")
            self.launch_agent.validate_restore(original)
        retired_hooks = record.get("retired_legacy_hooks") or []
        validate_legacy_hook_restore(bundle, retired_hooks)
        if record["phase"] == "applied" and pending_queue_count(queue) > 0:
            raise MigrationConflict(
                "Migrated profile still has unacknowledged events. Drain or clear them before rolling back."
            )
        with routing_lock(self.state_path):
            self._require_stopped()
            current = digest(read_file(self.mapping))
            before = read_file(bundle / "desktop-mapping.before")
            restores_mapping = record["mapping_after"] is not None and current == record["mapping_after"]
            if restores_mapping and digest(before) != record["mapping_before"]:
                raise MigrationConflict("Desktop mapping backup is missing or damaged.")
            if record["phase"] != "applying" and record["mapping_after"] is not None and (
                    not restores_mapping and current != record["mapping_before"]):
                raise MigrationConflict("Desktop mapping was edited after migration. Reconcile it before rollback.")
            profiles = self.store.list_profiles()
            record["phase"] = "rolling_back"
            atomic_write(self.journal, json_bytes(record))
            if restores_mapping:
                if before is None:
                    self.mapping.unlink(missing_ok=True)
                else:
                    atomic_write(self.mapping, before)
            if any(profile.profile_id == profile_id for profile in profiles):
                atomic_write(self.store.path, json_bytes([
                    asdict(profile) for profile in profiles if profile.profile_id != profile_id
                ]))
        self.secrets.delete(f"collector-{profile_id}")
        if record["viewer_saved"]:
            self.secrets.delete(f"viewer-{profile_id}")
        if original is not None:
            self.launch_agent.restore(original, record["launch_agent_loaded"])
        restore_legacy_hooks(bundle, retired_hooks)
        record["phase"] = "rolled_back"
        record["preserved_outbox"] = queue.is_file()
        atomic_write(self.journal, json_bytes(record))
