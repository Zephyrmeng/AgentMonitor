"""Headless desktop runtime and the local GUI control plane."""
import asyncio
from contextlib import closing
from dataclasses import asdict
import os
from pathlib import Path
import secrets
import sys
from uuid import uuid4

import uvicorn

from collector.sender import http_transport
from platform_adapters import network
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.locks import ProcessLock
from platform_adapters.secrets import SecretStore

from ._agent_hooks import json_bytes
from ._core_autostart import DesktopAutostart
from ._core_ipc import IPCError, create_ipc_app
from ._core_remote import probe_remote, remote_configuration
from ._core_status import inspect_activity
from ._legacy_install import MigrationConflict, delivery_lock
from .agent_manager import AgentManager
from .diagnostics import VERSION
from .identity import load_or_create_identity
from .lan_server import LanServer, _EmbeddedServer, bind_listener, create_lan_app
from .migration import MigrationManager
from .pairing_store import PairingStore
from .pairing_uri import build_uri, valid_name
from .profiles import Profile, ProfileController, _read_json, profile_outbox_path


def _packaged_commands():
    executable = Path(sys.executable)
    if not getattr(sys, "frozen", False):
        return (str(executable), "-I", str(Path(__file__).with_name("_hook_script.py").resolve())), None
    helper = executable.with_name("agent-monitor-hook.exe" if sys.platform == "win32" else "agent-monitor-hook")
    return (str(helper),) if helper.is_file() else (str(executable), "--hook-helper"), executable


class DesktopCore:
    def __init__(self, data_dir, *, helper_executable=None, secret_store=None, autostart=None,
                 login_executable=None, home_dir=None, env=None, lan_host=None, lan_port=8765,
                 advertise=True, remote_transport=http_transport):
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.runtime_path = self.data_dir / "ipc-runtime.json"
        self.settings_path = self.data_dir / "desktop-settings.json"
        self.mapping_path = self.data_dir / "mapping.json"
        self.relay_path = self.data_dir / "lan-relay.sqlite"
        self.lock = ProcessLock(self.data_dir / "core.lock")
        self.gate = asyncio.Lock()
        self.shutdown_requested = asyncio.Event()
        self.settings = {}
        self.offer = None
        self.migration_plan = None
        self.last_error = None
        self._signals = {}
        self._serve_task = self._server = None
        self._owns_lock = False
        self.lan = self.controller = None
        self.secret_store = secret_store if secret_store is not None else SecretStore(self.data_dir)
        helper, executable = _packaged_commands()
        self.helper = helper_executable if helper_executable is not None else helper
        self.login_executable = login_executable if login_executable is not None else executable
        self.autostart = (autostart if autostart is not None else
                          DesktopAutostart(self.login_executable, self.data_dir, home_dir))
        self.home, self.env = home_dir, env
        self.lan_host, self.lan_port, self.advertise = lan_host, lan_port, advertise
        self.remote_transport = remote_transport

    async def start(self):
        self.lock.acquire()
        self._owns_lock = True
        listener = None
        try:
            self.runtime_path.unlink(missing_ok=True)
            self._initialize()
            listener = bind_listener("127.0.0.1", 0)
            port = listener.getsockname()[1]
            bearer = secrets.token_urlsafe(32)
            app = create_ipc_app(self, port, bearer)
            self._server = _EmbeddedServer(uvicorn.Config(
                app, workers=1, proxy_headers=False, access_log=False, log_config=None,
                ws="none", timeout_graceful_shutdown=5,
            ))

            async def serve():
                try:
                    await self._server.serve(sockets=[listener])
                except SystemExit as exc:
                    raise RuntimeError("Could not start the loopback IPC listener.") from exc
                finally:
                    listener.close()

            self._serve_task = asyncio.create_task(serve())
            for _ in range(500):
                if self._server.started:
                    break
                if self._serve_task.done():
                    await self._serve_task
                    raise RuntimeError("Loopback IPC stopped during startup.")
                await asyncio.sleep(0.01)
            else:
                raise RuntimeError("Loopback IPC startup timed out.")
            atomic_write(self.runtime_path, json_bytes({
                "port": port, "bearer": bearer, "pid": os.getpid(),
                "launch_id": self.controller.state.launch_id, "version": VERSION,
            }))
        except BaseException:
            try:
                await self.close()
            finally:
                if listener:
                    listener.close()
            raise
        return self

    def _initialize(self):
        if not self.mapping_path.exists():
            atomic_write(self.mapping_path, "{}\n")
        self.identity = load_or_create_identity(self.data_dir, secret_store=self.secret_store)
        self.pairings = PairingStore(self.data_dir / "pairings.sqlite", device_id=self.identity.device_id)
        self.pairings.cancel_offer()
        try:
            self.settings = _read_json(self.settings_path)
        except FileNotFoundError:
            self.settings = {}
        if not isinstance(self.settings, dict):
            raise ValueError("Invalid desktop settings.")
        self.controller = ProfileController(
            self.data_dir, self.mapping_path, local_ingest=self._ingest_local,
            secret_store=self.secret_store, remote_transport=self._guard_remote,
        )
        self.store = self.controller.profiles
        profiles = self.store.list_profiles()
        lan_profile = next((item for item in profiles if item.mode == "lan"
                            and item.device_id == self.identity.device_id), None)
        if lan_profile is None:
            lan_profile = Profile(str(uuid4()), "lan", device_id=self.identity.device_id)
            self.store.save(lan_profile)
        candidates = {item.profile_id for item in profiles if item.mode == "remote"} | {lan_profile.profile_id}
        active = self.settings.get("active_profile_id")
        if active not in candidates:
            active = lan_profile.profile_id
        self._save_settings(active_profile_id=active, lan_profile_id=lan_profile.profile_id,
                            restart_count=self.settings.get("restart_count", -1) + 1)
        self.controller._publish(active_profile_id=active)
        app = create_lan_app(self.relay_path, self.pairings)
        self.lan = LanServer(app, self.identity, host=self.lan_host or self.settings.get("selected_ip"),
                             port=self.lan_port, alias=self.display_name, advertise=self.advertise)
        self.agents = AgentManager(self.data_dir, self.helper, self.controller.state_path,
                                   home_dir=self.home, env=self.env,
                                   last_signal=lambda agent: self._signals.get(agent, (None, False)))
        self.migration = MigrationManager(self.data_dir, secret_store=self.secret_store,
                                          home_dir=self.home, env=self.env, mapping_path=self.mapping_path)

    def _guard_remote(self, endpoint, bearer):
        post = self.remote_transport(endpoint, bearer)

        def serialized(batch):
            lock = delivery_lock(self.data_dir)
            try:
                lock.acquire()
            except RuntimeError:
                return 0
            try:
                return post(batch)
            finally:
                lock.release()
        return serialized

    async def _ingest_local(self, batch, *, drain_more=False):
        with delivery_lock(self.data_dir):
            return await self.lan.ingest_local_events(batch, drain_more=drain_more)

    @property
    def display_name(self):
        return self.settings.get("display_name", "Agent Monitor")

    @property
    def monitoring(self):
        return self.controller.state.collection_enabled

    @property
    def selected(self):
        selected = self.settings["active_profile_id"]
        profiles = self.store.list_profiles()
        return next((item for item in profiles if item.profile_id == selected), None) or next(
            item for item in profiles if item.profile_id == self.settings["lan_profile_id"]
        )

    @property
    def lan_running(self):
        return self.lan.port is not None and self.lan._task is not None and not self.lan._task.done()

    def _save_settings(self, **changes):
        updated = {**self.settings, **changes}
        atomic_write(self.settings_path, json_bytes(updated))
        self.settings = updated

    async def monitor_start(self):
        profile = self.selected
        try:
            await self._start_profile(profile)
        except Exception as exc:
            self.last_error = "Could not start monitoring."
            if isinstance(exc, IPCError):
                raise
            if isinstance(exc, MigrationConflict):
                raise
            raise IPCError(409, "start_failed", self.last_error,
                           "Check network availability, profile credentials, and local storage.", True) from None
        self.last_error = None
        return {"monitoring": True}

    async def _start_profile(self, profile):
        with ProcessLock(self.data_dir / "migration.lock"):
            if profile.mode == "remote":
                await asyncio.to_thread(self.migration.assert_profile_safe, profile.profile_id)
            await self._activate(profile)

    async def _activate(self, profile):
        started_lan = profile.mode == "lan" and not self.lan_running
        if started_lan:
            if self.lan._task is not None:
                await self.lan.stop()
            await self.lan.start()
        try:
            await self.controller.switch_profile(profile.profile_id)
        except BaseException:
            if started_lan:
                await self.lan.stop()
            raise

    async def monitor_stop(self):
        await self.controller.stop()
        try:
            self.cancel_offer()
        finally:
            await self.lan.stop()
        self.last_error = None
        return {"monitoring": False}

    async def shutdown(self):
        await self.monitor_stop()
        self.shutdown_requested.set()
        return {"monitoring": False, "shutdown": True}

    async def close(self):
        if not self._owns_lock:
            return
        self.shutdown_requested.set()
        try:
            async with self.gate:
                try:
                    if self.controller is not None:
                        await self.controller.stop()
                finally:
                    if self.lan is not None:
                        try:
                            self.cancel_offer()
                        finally:
                            await self.lan.stop()
        finally:
            try:
                if self._server is not None:
                    self._server.should_exit = True
                    await self._serve_task
            finally:
                self._server = self._serve_task = None
                try:
                    self.runtime_path.unlink(missing_ok=True)
                finally:
                    self.lock.release()
                    self._owns_lock = False

    async def run(self):
        await self.start()
        shutdown = asyncio.create_task(self.shutdown_requested.wait())
        try:
            done, _ = await asyncio.wait((shutdown, self._serve_task), return_when=asyncio.FIRST_COMPLETED)
            if self._serve_task in done and not self.shutdown_requested.is_set():
                await self._serve_task
                raise RuntimeError("Loopback IPC stopped unexpectedly.")
        finally:
            shutdown.cancel()
            await self.close()

    def _activity(self):
        profile = self.selected
        queue = profile_outbox_path(self.data_dir / "profiles", profile.profile_id)
        self._signals, recent = inspect_activity(queue, self.relay_path if profile.mode == "lan" else None,
                                                 self.monitoring)
        return recent

    def list_agents(self):
        self._activity()
        return self.agents.detect_all()

    def agent_action(self, agent_id, action):
        self._activity()
        return getattr(self.agents, action)(agent_id)

    def status(self):
        recent = self._activity()
        agents = [item["id"] for item in self.agents.detect_all() if item["status"].startswith("connected_")]
        error = self.last_error
        if self.monitoring and self.selected.mode == "lan" and not self.lan_running:
            error = "The LAN listener stopped. Restart monitoring."
        if self.lan.discovery_error and not error:
            error = self.lan.discovery_error
        return {"monitoring": self.monitoring, "mode": self.selected.mode,
                "active_profile_id": self.selected.profile_id, "device_id": self.identity.device_id,
                "display_name": self.display_name, "lan_running": self.lan_running,
                "lan_host": self.lan.bound_host, "lan_port": self.lan.port, "lan_fp": self.identity.fp,
                "mdns_active": bool(self.lan_running and self.lan._advertiser and not self.lan.discovery_error),
                "paired_phone_count": sum(item["revoked_at"] is None for item in self.pairings.list_phones()),
                "agents_connected": agents, "recent_events": recent, "last_error": error,
                "core_pid": os.getpid(), "restart_count": self.settings["restart_count"], "version": VERSION}

    def phones(self):
        if self.offer:
            with closing(self.pairings._connect()) as db:
                if (self.offer["exp"] <= self.pairings.clock() or
                        db.execute("SELECT exp FROM pairing_offers WHERE singleton=1").fetchone() is None):
                    self.offer = None
        return {"phones": self.pairings.list_phones(), "active_offer": self.offer}

    def create_offer(self):
        if not self.monitoring or not self.lan_running:
            raise IPCError(409, "lan_inactive", "LAN monitoring must be running before pairing.",
                           "Start monitoring with the LAN profile.", True)
        offer = self.pairings.create_offer()
        parameters = {"exp": offer.exp, "device_id": self.identity.device_id, "name": self.display_name,
                      "host": self.lan.bound_host, "port": self.lan.port, "fp": self.identity.fp}
        try:
            uri = build_uri(**parameters, secret=offer.secret)
        except ValueError:
            self.cancel_offer()
            raise IPCError(409, "pairing_address", "This LAN address cannot be used for pairing.",
                           "Select an IPv4 or unscoped IPv6 interface.", True) from None
        self.offer = {"uri": uri, **parameters}
        return self.offer

    def cancel_offer(self):
        self.pairings.cancel_offer()
        self.offer = None
        return {"cancelled": True}

    async def revoke_phone(self, phone_id):
        if not any(phone["phone_id"] == phone_id for phone in self.pairings.list_phones()):
            raise IPCError(404, "phone_not_found", "This phone was not found.", "Refresh paired phones.", False)
        if self.lan_running:
            disconnected = await self.lan.revoke_phone(phone_id)
        else:
            self.pairings.revoke_phone(phone_id)
            disconnected = 0
        return {"revoked": True, "disconnected_streams": disconnected}

    def interfaces(self):
        physical = set(network.list_lan_interfaces())
        defaults = network._default_addresses()
        interfaces = [{"name": item.name, "ip": item.bind_host, "is_default": item.address in defaults,
                       "is_virtual": item not in physical} for item in network.list_lan_interfaces(include_virtual=True)]
        return {"interfaces": interfaces, "selected_ip": self.settings.get("selected_ip") or "",
                "diagnostics": list(network.firewall_hints())}

    async def set_interface(self, ip):
        if ip and ip not in {item["ip"] for item in self.interfaces()["interfaces"]}:
            raise IPCError(400, "interface_unavailable", "The requested interface is unavailable.",
                           "Refresh the interface list and choose a local address.", True)
        if ip != (self.settings.get("selected_ip") or ""):
            await self._change_lan(host=ip or self.lan_host, alias=self.display_name, selected_ip=ip)
        return {"selected_ip": ip, "lan_port": self.lan.port or 0}

    async def _change_lan(self, *, host, alias, **settings):
        previous = (self.lan.host, self.lan.alias)
        restart = self.monitoring and self.selected.mode == "lan"
        if restart:
            await self.monitor_stop()
        self.lan.host, self.lan.alias = host, alias
        try:
            if restart:
                await self._start_profile(self.selected)
            self._save_settings(**settings)
        except Exception:
            if restart and self.monitoring:
                await self.monitor_stop()
            self.lan.host, self.lan.alias = previous
            if restart:
                await self.monitor_start()
            raise IPCError(409, "lan_change_failed", "Could not apply the LAN settings.",
                           "Choose a reachable interface or retry.", True) from None

    def profiles(self):
        labels = self.settings.get("profile_labels", {})
        return {"active_profile_id": self.selected.profile_id,
                "profiles": [{**asdict(item), "label": labels.get(item.profile_id)}
                             for item in self.store.list_profiles()]}

    async def switch_profile(self, profile_id):
        old = self.selected
        profile = self.store.get(profile_id)
        if old != profile or self.settings["active_profile_id"] != profile_id:
            if self.monitoring:
                try:
                    await self._start_profile(profile)
                except RuntimeError as exc:
                    if "switch deadline" in str(exc):
                        self.last_error = "Previous network request did not stop in time; monitoring paused safely."
                        raise IPCError(409, "switch_fenced", self.last_error,
                                       "Wait a moment and retry switching.", True) from None
                    raise
            else:
                self.controller._publish(active_profile_id=profile_id)
            try:
                self._save_settings(active_profile_id=profile_id)
            except OSError:
                if self.monitoring:
                    await self._start_profile(old)
                    if old.mode == "remote":
                        await self.lan.stop()
                else:
                    self.controller._publish(active_profile_id=old.profile_id)
                raise
            if profile.mode == "remote":
                self.cancel_offer()
                await self.lan.stop()
        return {"active_profile_id": profile_id, "mode": profile.mode}

    async def remote_profile(self, endpoint, write_token, viewer_token=None, label=None, test_only=False):
        url = remote_configuration(endpoint, write_token, viewer_token)
        if label is not None and not valid_name(label):
            raise ValueError("Use a profile label between 1 and 40 characters.")
        error = await probe_remote(url, write_token, viewer_token)
        if error:
            return {"ok": False, "profile_id": None, "detail": error}
        if test_only:
            return {"ok": True, "profile_id": None, "detail": "Remote relay credentials verified."}
        profile_id = str(uuid4())
        collector_ref, viewer_ref = f"collector-{profile_id}", f"viewer-{profile_id}"
        profile = Profile(profile_id, "remote", endpoint=url.geturl(), cred_ref=collector_ref)
        original_labels = self.settings.get("profile_labels", {})
        try:
            self.secret_store.store(collector_ref, write_token)
            if viewer_token is not None:
                self.secret_store.store(viewer_ref, viewer_token)
            if label:
                self._save_settings(profile_labels={**original_labels, profile_id: label})
            self.store.save(profile)
        except Exception:
            self.secret_store.delete(collector_ref)
            if viewer_token is not None:
                self.secret_store.delete(viewer_ref)
            if label and self.settings.get("profile_labels") != original_labels:
                self._save_settings(profile_labels=original_labels)
            raise
        return {"ok": True, "profile_id": profile_id, "detail": "Remote profile saved."}

    def public_settings(self):
        return {"autostart": self.autostart.is_enabled(), "theme": self.settings.get("theme", "system"),
                "display_name": self.display_name}

    async def update_settings(self, changes):
        changed = dict(changes)
        startup = changed.pop("autostart", None)
        previous_startup = self.autostart.is_enabled()
        if startup is not None and startup != previous_startup:
            self._set_autostart(startup)
        try:
            if "display_name" in changed and changed["display_name"] != self.display_name:
                await self._change_lan(host=self.lan.host, alias=changed["display_name"], **changed)
            elif changed:
                self._save_settings(**changed)
        except Exception:
            if startup is not None and startup != previous_startup:
                self._set_autostart(previous_startup)
            raise
        return self.public_settings()

    def _set_autostart(self, enabled):
        if enabled:
            if self.login_executable is None:
                raise IPCError(409, "autostart_unavailable", "Login startup needs the packaged application.",
                               "Open the packaged Agent Monitor application.", False)
            self.autostart.enable(self.login_executable, ("--autostart", "--data-dir", str(self.data_dir)))
        else:
            self.autostart.disable()


def main(argv=None):
    from ._core_cli import run_core
    return run_core(DesktopCore, argv)


if __name__ == "__main__":
    raise SystemExit(main())
