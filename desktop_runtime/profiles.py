"""Profile persistence and serialized sender ownership."""
import asyncio
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
import re
import sqlite3
from time import monotonic
from uuid import uuid4

from collector.outbox import Outbox, profile_outbox_path
from collector.sender import Sender, http_transport, validate_endpoint
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.locks import ProcessLock, RoutingLock
from platform_adapters.secrets import SecretStore
from .pairing_uri import uuid4_string

_SCHEMA_VERSION = 1
_DRAIN_SECONDS = 2.0


def routing_lock(state_path, *, timeout=2.0):
    return RoutingLock(Path(state_path).with_name("routing.lock"), timeout=timeout)


def delivery_lock(data_dir):
    return ProcessLock(Path(data_dir) / "delivery.lock")


def core_lease_path(state_path, state):
    return Path(state_path).with_name(f"core-{state.core_pid}-{state.launch_id}.lock")


def current_core_lease(state_path, state):
    path = core_lease_path(state_path, state)
    if os.name == "nt":
        from platform_adapters._windows import path_present
        exists = path_present(path)
    else:
        exists = path.is_file()
    if not exists:
        return False
    try:
        with ProcessLock(path):
            return False
    except RuntimeError as error:
        return str(error) == "already locked"


def _local_path(value):
    return isinstance(value, str) and "\0" not in value and Path(value).is_absolute()


def _json_object(items):
    record = dict(items)
    if len(record) != len(items):
        raise ValueError("Duplicate JSON field")
    return record


def _read_json(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Oversized runtime configuration")
    return json.loads(raw, object_pairs_hook=_json_object)


@dataclass(frozen=True)
class Profile:
    profile_id: str
    mode: str
    device_id: str | None = None
    endpoint: str | None = None
    trust_ref: str | None = None
    cred_ref: str | None = None
    authority_id: str | None = None
    cursor_seq: int = 0

    def __post_init__(self):
        if not uuid4_string(self.profile_id) or self.mode not in ("lan", "remote"):
            raise ValueError("Invalid desktop profile identity")
        if self.device_id is not None and not uuid4_string(self.device_id):
            raise ValueError("Invalid device identity")
        if self.endpoint is not None:
            url = validate_endpoint(self.endpoint)
            if self.mode == "lan" and (url.scheme != "https" or url.path not in ("", "/")):
                raise ValueError("Invalid desktop profile endpoint")
        if self.mode == "remote" and self.endpoint is None:
            raise ValueError("Remote profile requires an endpoint")
        for value in (self.trust_ref, self.cred_ref):
            if value is not None and (
                not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value)
                or value.lower().startswith(("amc_", "amc1-", "amv_"))
            ):
                raise ValueError("Invalid desktop profile reference")
        if self.authority_id is not None and (
            not isinstance(self.authority_id, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}", self.authority_id)
        ):
            raise ValueError("Invalid relay authority ID")
        if type(self.cursor_seq) is not int or not 0 <= self.cursor_seq <= 2**63 - 1:
            raise ValueError("Invalid profile cursor")


@dataclass(frozen=True)
class RuntimeState:
    schema_version: int
    collection_enabled: bool
    active_profile_id: str | None
    generation: int
    launch_id: str
    core_pid: int
    mapping_path: str
    profiles_root: str

    def __post_init__(self):
        if type(self.schema_version) is not int or self.schema_version != _SCHEMA_VERSION:
            raise ValueError("Invalid desktop state schema")
        if type(self.collection_enabled) is not bool:
            raise ValueError("Invalid desktop collection state")
        if ((self.active_profile_id is not None or self.collection_enabled)
                and not uuid4_string(self.active_profile_id)):
            raise ValueError("Invalid active profile")
        if not uuid4_string(self.launch_id) or type(self.generation) is not int or self.generation < 0:
            raise ValueError("Invalid desktop launch state")
        if type(self.core_pid) is not int or not 0 < self.core_pid <= 0x7FFFFFFF:
            raise ValueError("Invalid desktop process")
        if not _local_path(self.mapping_path) or not _local_path(self.profiles_root):
            raise ValueError("Invalid desktop routing paths")


def read_runtime_state(path):
    raw = _read_json(path)
    if not isinstance(raw, dict):
        raise ValueError("Invalid runtime state")
    return RuntimeState(**raw)


class ProfileStore:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.data_dir / "profiles.json"

    def list_profiles(self):
        try:
            raw = _read_json(self.path)
        except FileNotFoundError:
            return []
        if not isinstance(raw, list):
            raise ValueError("Invalid desktop profiles")
        profiles = [Profile(**record) for record in raw]
        if len(profiles) != len({item.profile_id for item in profiles}):
            raise ValueError("Duplicate desktop profile")
        return profiles

    def save(self, profile):
        with routing_lock(self.data_dir / "runtime-state.json"):
            profiles = {item.profile_id: item for item in self.list_profiles()}
            existing = profiles.get(profile.profile_id)
            if existing is not None:
                if (existing.mode != profile.mode or existing.endpoint != profile.endpoint
                        or existing.device_id != profile.device_id
                        or (existing.authority_id is not None and existing.authority_id != profile.authority_id)):
                    raise ValueError("Cannot alter destination or authority of an existing profile")
            profiles[profile.profile_id] = profile
            atomic_write(self.path, json.dumps([asdict(item) for item in profiles.values()]))

    def get(self, profile_id):
        for profile in self.list_profiles():
            if profile.profile_id == profile_id:
                return profile
        raise ValueError("Desktop profile not found")

    def delete(self, profile_id):
        with routing_lock(self.data_dir / "runtime-state.json"):
            profiles = {item.profile_id: item for item in self.list_profiles()}
            existing = profiles.pop(profile_id, None)
            if existing is None:
                return False
            if existing.mode == "lan":
                raise ValueError("Cannot delete a LAN desktop profile")
            atomic_write(self.path, json.dumps([asdict(item) for item in profiles.values()]))
            return True


class _ProfileSender:
    def __init__(self, sender, local_ingest):
        self.sender = sender
        self.local_ingest = local_ingest
        self.stopping = asyncio.Event()
        self.task = None
        self._drain_deadline = float("inf")

    def start(self):
        self.task = asyncio.create_task(self._run())

    def _may_ack(self):
        return monotonic() < self._drain_deadline

    async def _tick(self):
        pending = self.sender.prepare_batch()
        if not pending:
            return False
        batch, has_more, failures = pending
        if self.local_ingest is None:
            for candidate in self.sender.delivery_attempts(batch):
                status = await asyncio.to_thread(self.sender.post_once, candidate, has_more,
                                                 keep_sending=self._may_ack)
                if status != 422 or not self._may_ack():
                    break
        else:
            candidate = batch
            try:
                await self.local_ingest(batch, drain_more=has_more)
                status = 200
            except Exception:
                status = 0
        if not self._may_ack():
            return False
        return self.sender.complete_batch(batch, failures, status, candidate)

    async def _run(self):
        while not self.stopping.is_set():
            try:
                if await self._tick():
                    continue
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", None)
                if (code is None and str(exc) != "database is locked") or (
                    code is not None and code & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                ):
                    raise
            try:
                await asyncio.wait_for(self.stopping.wait(), 0.25)
            except asyncio.TimeoutError:
                pass

    async def stop(self):
        self._drain_deadline = monotonic() + _DRAIN_SECONDS
        self.stopping.set()
        fenced = True
        try:
            if self.task is not None:
                done, _ = await asyncio.wait([self.task], timeout=_DRAIN_SECONDS)
                if not done:
                    fenced = False
                    self.task.cancel()
                    self.task.add_done_callback(_retrieve_task_error)
                else:
                    _retrieve_task_error(self.task)
        finally:
            self.sender.outbox.db.close()
        return fenced


def _retrieve_task_error(task):
    if not task.cancelled():
        task.exception()


class ProfileController:
    def __init__(self, data_dir, mapping_path, *, local_ingest=None, secret_store=None,
                 remote_transport=http_transport, quota_settings=None,
                 home_dir=None, env=None, board_observer=None):
        from ._quota_settings import QuotaSettings

        self.profiles = ProfileStore(data_dir)
        root = self.profiles.data_dir
        self.state_path = root / "runtime-state.json"
        self._core_lock = ProcessLock(root / "runtime-core.lock")
        self._owns_core = False
        self._lease = None
        self._gate = asyncio.Lock()
        self._secrets = secret_store if secret_store is not None else SecretStore(root)
        self._state = RuntimeState(_SCHEMA_VERSION, False, None, 0, str(uuid4()), os.getpid(),
                                   str(Path(mapping_path).absolute()), str(root / "profiles"))
        self._sender = None
        self._local_ingest = local_ingest
        self._remote_transport = remote_transport
        self._quota_settings = quota_settings if quota_settings is not None else QuotaSettings()
        self._home_dir = Path(home_dir).resolve() if home_dir is not None else None
        self._env = env
        self._board_observer = board_observer

    @property
    def quota_settings(self):
        return self._quota_settings

    def apply_quota_settings(self, quota_settings, *, invalidate_cache: bool = False) -> None:
        from ._quota_settings import configure_sender_telemetry

        self._quota_settings = quota_settings
        if self._sender is not None:
            configure_sender_telemetry(
                self._sender.sender, self.profiles.data_dir, quota_settings,
                home_dir=self._home_dir, env=self._env, secret_store=self._secrets,
                board_observer=self._board_observer if self._sender.local_ingest else None,
                invalidate_cache=invalidate_cache,
            )
            self._sender.sender.next_heartbeat = monotonic()

    @property
    def state(self):
        return self._state

    def _publish(self, **changes):
        with routing_lock(self.state_path):
            state = replace(self._state, **changes)
            if not state.collection_enabled and state.active_profile_id != self._state.active_profile_id:
                # Offline selection has no sender drain to advance the generation.
                state = replace(state, generation=self._state.generation + 1)
            atomic_write(self.state_path, json.dumps(asdict(state)))
            self._state = state

    def _preflight(self, profile):
        if not isinstance(_read_json(self._state.mapping_path), dict):
            raise ValueError("Invalid collector mapping")
        if profile.mode == "lan":
            if self._local_ingest is None:
                raise ValueError("LAN profile requires a local relay")
            post = None
        else:
            endpoint = validate_endpoint(profile.endpoint)
            if endpoint.path in ("", "/"):
                endpoint = endpoint._replace(path="/api/v1/events")
            credential = self._secrets.load(profile.cred_ref) if profile.cred_ref else None
            if not credential or not all(33 <= ord(char) <= 126 for char in credential):
                raise ValueError("Remote collector credential unavailable")
            post = self._remote_transport(endpoint.geturl(), credential)
        path = profile_outbox_path(self._state.profiles_root, profile.profile_id)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        queue = Outbox(path, producer_id="desktop-collector", timeout=0.15)
        try:
            from ._quota_settings import configure_sender_telemetry

            sender = Sender(queue, post, enable_telemetry=True)
            configure_sender_telemetry(
                sender, self.profiles.data_dir, self._quota_settings,
                home_dir=self._home_dir, env=self._env, secret_store=self._secrets,
                board_observer=self._board_observer if profile.mode == "lan" else None,
            )
            return _ProfileSender(sender, self._local_ingest if profile.mode == "lan" else None)
        except BaseException:
            queue.db.close()
            raise

    def _acquire_core(self):
        self._core_lock.acquire()
        try:
            with routing_lock(self.state_path):
                self._lease = ProcessLock(core_lease_path(self.state_path, self._state)).acquire()
                atomic_write(self.state_path, json.dumps(asdict(self._state)))
            self._owns_core = True
        except BaseException:
            self._release_core()
            raise

    def _release_core(self):
        if self._lease is not None:
            self._lease.release()
            self._lease = None
            try:
                core_lease_path(self.state_path, self._state).unlink(missing_ok=True)
            except OSError:
                pass  # An unlocked sidecar cannot authorize a hook.
        self._core_lock.release()
        self._owns_core = False

    async def switch_profile(self, profile_id):
        # Shield the state transition so cancelling an IPC/UI caller cannot leave two senders.
        task = asyncio.create_task(self._switch_profile(profile_id))
        task.add_done_callback(_retrieve_task_error)
        return await asyncio.shield(task)

    async def _switch_profile(self, profile_id):
        async with self._gate:
            acquired = not self._owns_core
            if acquired:
                self._acquire_core()
            prepared = None
            try:
                if self._sender is not None and self._state.active_profile_id == profile_id:
                    return self._state
                profile = self.profiles.get(profile_id)
                prepared = self._preflight(profile)
                self._publish(collection_enabled=False, generation=self._state.generation + 1)
                old, self._sender = self._sender, None
                if old is not None:
                    fenced = await old.stop()
                    if not fenced:
                        self._publish(collection_enabled=False, generation=self._state.generation + 1)
                        raise RuntimeError("Previous sender did not finish within switch deadline")
                prepared.start()
                self._publish(collection_enabled=True, active_profile_id=profile_id)
                self._sender = prepared
                self._sender.task.add_done_callback(self._sender_ended)
                return self._state
            except BaseException:
                if prepared is not None:
                    await prepared.stop()
                if acquired:
                    self._release_core()
                raise

    def _sender_ended(self, task):
        _retrieve_task_error(task)
        if self._sender is not None and self._sender.task is task:
            asyncio.create_task(self._disable_failed_sender(task)).add_done_callback(_retrieve_task_error)

    async def _disable_failed_sender(self, task):
        async with self._gate:
            if self._sender is not None and self._sender.task is task:
                await self._stop_owned_core()

    async def _stop_owned_core(self):
        if self._owns_core:
            old, self._sender = self._sender, None
            try:
                try:
                    self._publish(collection_enabled=False, generation=self._state.generation + 1)
                finally:
                    if old is not None:
                        await old.stop()
            finally:
                self._release_core()

    async def stop(self):
        async def stop_serialized():
            async with self._gate:
                await self._stop_owned_core()
        task = asyncio.create_task(stop_serialized())
        task.add_done_callback(_retrieve_task_error)
        await asyncio.shield(task)
