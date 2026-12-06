"""Platform adapters use real local files and subprocesses."""
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

from platform_adapters.atomic_fs import atomic_write, timestamped_backup
from platform_adapters.locks import ProcessLock, RoutingLock
from platform_adapters.network import LanInterface, list_lan_interfaces, select_preferred_interface
from platform_adapters.paths import user_data_dir
from platform_adapters.process import is_pid_alive
from platform_adapters.secrets import SecretStore


@pytest.mark.parametrize("lock_class", [ProcessLock, RoutingLock])
def test_cross_process_lock_and_reopen(tmp_path, lock_class):
    lock_path = tmp_path / "中文 空格" / "owner.lock"
    lock_path.parent.mkdir()

    def contender():
        return subprocess.run(
            [sys.executable, "-c",
             f"import sys; from platform_adapters.locks import {lock_class.__name__} as Lock\n"
             "with Lock(sys.argv[1], timeout=0.1): print('acquired')", str(lock_path)],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=5,
        )

    with lock_class(lock_path):
        blocked = contender()
        assert blocked.returncode != 0 and "already locked" in blocked.stderr
    assert contender().stdout.strip() == "acquired"


@pytest.mark.skipif(os.name != "posix", reason="POSIX flock and symlink behavior")
def test_lock_primitives_and_unsafe_sidecar_fail_closed(tmp_path, monkeypatch):
    path = tmp_path / "owner.lock"
    target = tmp_path / "unrelated"
    target.write_text("unchanged")
    path.symlink_to(target)
    with pytest.raises(RuntimeError, match="locking unavailable"):
        ProcessLock(path).acquire()
    assert target.read_text() == "unchanged"

    import fcntl
    monkeypatch.delattr(fcntl, "flock")
    with pytest.raises(RuntimeError, match="locking unavailable"):
        ProcessLock(tmp_path / "no-api").acquire()


def test_secret_store_roundtrip_and_delete(tmp_path):
    store = SecretStore(tmp_path / "我的 目录", use_keychain=False)
    assert store.load("lan-key") is None
    store.store("lan-key", "local-cred-一")
    assert store.load("lan-key") == "local-cred-一"
    store.store("lan-key", "renewed")
    assert store.load("lan-key") == "renewed"
    store.delete("lan-key")
    assert store.load("lan-key") is None
    with pytest.raises(ValueError):
        store.store("../escape", "value")


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission mode assertions")
def test_secret_store_unsafe_dir_file_and_symlink(tmp_path):
    store = SecretStore(tmp_path, use_keychain=False)
    store.store("native", "local-value")
    secret, = store.directory.glob("*.secret")
    assert stat.S_IMODE(secret.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.directory.stat().st_mode) == 0o700
    secret.chmod(0o644)
    for operation in (lambda: store.load("native"), lambda: store.store("native", "other"),
                      lambda: store.delete("native")):
        with pytest.raises(PermissionError):
            operation()
    secret.unlink()
    target = tmp_path / "target"
    target.touch(mode=0o600)
    secret.symlink_to(target)
    with pytest.raises(OSError):
        store.load("native")
    store.directory.chmod(0o755)
    with pytest.raises(PermissionError):
        store.store("another", "value")


def test_same_directory_atomic_replace_and_private_backup(tmp_path, monkeypatch):
    folder = tmp_path / "資料 Agent Monitor"
    folder.mkdir()
    monkeypatch.setenv("AGENT_MONITOR_DATA_DIR", str(folder))
    assert user_data_dir() == folder
    path = user_data_dir() / "状态.json"
    atomic_write(path, "第一")
    backup = timestamped_backup(path)
    atomic_write(path, "第二".encode())
    assert path.read_text(encoding="utf-8") == "第二"
    assert backup.read_text(encoding="utf-8") == "第一"
    assert set(folder.iterdir()) == {path, backup}
    if os.name == "posix":
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600


def test_interface_filtering_and_preferred_physical_route(monkeypatch):
    def adapter(name, value, index=1, description=""):
        return SimpleNamespace(name=name, nice_name=description, index=index, ips=[SimpleNamespace(ip=value)])

    adapters = [
        adapter("lo0", "127.0.0.1"), adapter("utun1", "10.1.0.1"), adapter("wg0", "10.2.0.1"),
        adapter("docker0", "172.16.0.1"), adapter("veth0", "172.17.0.1"), adapter("bridge0", "10.3.0.1"),
        adapter("tailscale0", "10.4.0.1"), adapter("guid", "10.5.0.1", description="Hyper-V Virtual Ethernet"),
        adapter("en0", "192.168.1.40"), adapter("en1", ("fe80::42", 0, 6), 6),
    ]
    interfaces = list_lan_interfaces(adapters=adapters)
    assert interfaces == [LanInterface("en0", "192.168.1.40", 1), LanInterface("en1", "fe80::42", 6)]
    assert interfaces[1].family == socket.AF_INET6 and interfaces[1].bind_host == "fe80::42%6"
    monkeypatch.setattr("platform_adapters.network._default_addresses", lambda: {"10.1.0.1", "192.168.1.40"})
    assert select_preferred_interface(interfaces) == interfaces[0]
    assert len(list_lan_interfaces(adapters=adapters, include_virtual=True)) == len(adapters) - 1


def test_process_liveness_for_current_and_reaped_child():
    assert is_pid_alive(os.getpid())
    assert not is_pid_alive(-1)
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=5)
    assert not is_pid_alive(child.pid)


@pytest.mark.skipif(os.name != "posix", reason="Exercises the POSIX process table")
def test_terminate_managed_process_before_parent_reaps_it():
    from platform_adapters.process import terminate_process_tree

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert terminate_process_tree(child.pid)
        assert child.wait(timeout=2) != 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=2)


@pytest.mark.skipif(os.name != "posix", reason="Exercises macOS Keychain/file selection with a fake Keychain")
def test_keychain_delete_with_inaccessible_backend_keeps_old_secret_hidden(tmp_path, monkeypatch):
    store = SecretStore(tmp_path, use_keychain=False)
    available = True
    keychain = {"name": "older-keychain-value"}

    def call(method, name, *args):
        if not available:
            return False, None
        if method == "get_password":
            return True, keychain.get(name)
        if method == "set_password":
            keychain[name] = args[0]
        elif method == "delete_password":
            keychain.pop(name, None)
        return True, None

    monkeypatch.setattr(store, "_keychain", True)
    monkeypatch.setattr(store, "_keychain_call", call)
    monkeypatch.setattr("platform_adapters._keychain.can_persist_in_keychain", lambda: True)
    available = False
    store.store("name", "file-fallback")
    assert store.load("name") == "file-fallback"
    store.delete("name")
    available = True
    assert store.load("name") is None
    store.store("name", "new-value")
    assert keychain["name"] == "new-value"
    assert store.load("name") == "new-value"
    store.delete("name")
    assert "name" not in keychain and store.load("name") is None


def test_can_persist_in_keychain_codesign_detection(monkeypatch):
    from platform_adapters import _keychain

    _keychain.can_persist_in_keychain.cache_clear()
    try:
        invocations = []

        def fake_run(cmd, **kwargs):
            invocations.append((cmd, kwargs))
            return fake_result[0]

        fake_result = [subprocess.CompletedProcess([], 0, "", "")]
        monkeypatch.setattr(_keychain.subprocess, "run", fake_run)

        monkeypatch.setattr(_keychain, "sys", SimpleNamespace(platform="linux", executable="/usr/bin/python3"))
        assert _keychain.can_persist_in_keychain() is False
        assert invocations == []

        monkeypatch.setattr(
            _keychain,
            "sys",
            SimpleNamespace(platform="darwin", executable="/Applications/AgentMonitor.app/Contents/MacOS/AgentMonitor"),
        )

        for stderr in (
            "CodeDirectory v=20400 size=18801 flags=0x2(adhoc) hashes=581+3 location=embedded\n"
            "Signature=adhoc\nTeamIdentifier=not set\n",
            "CodeDirectory v=20400 size=140104 flags=0x20002(adhoc,linker-signed) hashes=4375+0 location=embedded\n"
            "Signature=adhoc\nTeamIdentifier=not set\n",
            "CodeDirectory v=20400 size=323 flags=0x0(none) hashes=4+2 location=embedded\n"
            "Authority=macOS Software Signing\nTeamIdentifier=not set\n",
            "CodeDirectory v=20500 size=450 flags=0x10000(runtime) hashes=3+7 location=embedded\n"
            "Signature=adhoc\nTeamIdentifier=ABCDE12345\n",
            "CodeDirectory v=20500 size=450 flags=0x2(adhoc) hashes=3+7 location=embedded\n"
            "TeamIdentifier=ABCDE12345\n",
            "CodeDirectory v=20500 size=450 flags=0x10000(runtime) hashes=3+7 location=embedded\n",
        ):
            _keychain.can_persist_in_keychain.cache_clear()
            fake_result[0] = subprocess.CompletedProcess([], 0, "", stderr)
            assert _keychain.can_persist_in_keychain() is False

        _keychain.can_persist_in_keychain.cache_clear()
        fake_result[0] = subprocess.CompletedProcess([], 1, "", "code object is not signed at all\n")
        assert _keychain.can_persist_in_keychain() is False

        def raise_timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd=args[0], timeout=2)

        _keychain.can_persist_in_keychain.cache_clear()
        monkeypatch.setattr(_keychain.subprocess, "run", raise_timeout)
        assert _keychain.can_persist_in_keychain() is False

        monkeypatch.setattr(_keychain.subprocess, "run", fake_run)
        invocations.clear()
        _keychain.can_persist_in_keychain.cache_clear()
        fake_result[0] = subprocess.CompletedProcess(
            [],
            0,
            "",
            "Executable=/Volumes/adhoc-staging/AgentMonitor.app/Contents/MacOS/AgentMonitor\n"
            "CodeDirectory v=20500 size=450 flags=0x10000(runtime) hashes=3+7 location=embedded\n"
            "Authority=Developer ID Application: Example Org (ABCDE12345)\n"
            "TeamIdentifier=ABCDE12345\n",
        )
        assert _keychain.can_persist_in_keychain() is True
        assert _keychain.can_persist_in_keychain() is True
        assert len(invocations) == 1
        assert invocations[0][0][:4] == ["/usr/bin/codesign", "-dv", "--verbose=2", "--"]
        assert invocations[0][1]["env"]["LC_ALL"] == "C"
    finally:
        _keychain.can_persist_in_keychain.cache_clear()


@pytest.mark.skipif(os.name != "posix", reason="Exercises POSIX 0600 private storage and macOS Keychain routing")
def test_macos_adhoc_store_uses_private_file_and_survives_upgrade(tmp_path, monkeypatch):
    from platform_adapters import _keychain

    _keychain.can_persist_in_keychain.cache_clear()
    try:
        adhoc_output = (
            "Executable=/Applications/AgentMonitor.app/Contents/MacOS/AgentMonitor\n"
            "CodeDirectory v=20400 size=18801 flags=0x2(adhoc) hashes=581+3 location=embedded\n"
            "Signature=adhoc\n"
            "TeamIdentifier=not set\n"
        )
        monkeypatch.setattr(
            _keychain,
            "sys",
            SimpleNamespace(platform="darwin", executable="/Applications/AgentMonitor.app/Contents/MacOS/AgentMonitor"),
        )
        monkeypatch.setattr(
            _keychain.subprocess,
            "run",
            lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "", adhoc_output),
        )

        calls = []
        keychain = {"legacy-entry": "authorized-keychain-secret"}
        keychain_accessible = True

        def fake_keychain_call(method, service, name, *args):
            calls.append((method, name))
            if not keychain_accessible:
                return False, None
            if method == "get_password":
                return True, keychain.get(name)
            if method == "set_password":
                keychain[name] = args[0]
                return True, None
            if method == "delete_password":
                keychain.pop(name, None)
                return True, None
            return False, None

        monkeypatch.setattr(_keychain, "keychain_call", fake_keychain_call)

        store = SecretStore(tmp_path, use_keychain=True)
        if sys.platform != "darwin":
            monkeypatch.setattr(store, "_keychain", True)
        store.store("lan-key-upgrade", "private-key-v1")
        assert all(method != "set_password" for method, _ in calls)
        secret_files = list(store.directory.glob("*.secret"))
        assert len(secret_files) == 1
        assert stat.S_IMODE(secret_files[0].stat().st_mode) == 0o600
        assert stat.S_IMODE(store.directory.stat().st_mode) == 0o700

        # Simulate replacing the ad-hoc bundle with a new CDHash where Keychain silently denies access.
        calls.clear()
        keychain_accessible = False
        upgraded = SecretStore(tmp_path, use_keychain=True)
        if sys.platform != "darwin":
            monkeypatch.setattr(upgraded, "_keychain", True)
        assert upgraded.load("lan-key-upgrade") == "private-key-v1"
        assert calls == []

        # Existing Keychain entries remain readable as a fallback when accessible.
        keychain_accessible = True
        assert upgraded.load("legacy-entry") == "authorized-keychain-secret"
        assert calls == [("get_password", "legacy-entry")]
    finally:
        _keychain.can_persist_in_keychain.cache_clear()


@pytest.mark.skipif(os.name != "posix", reason="Exercises POSIX private file cleanup and macOS Keychain persistence")
def test_macos_developer_id_store_uses_keychain_and_removes_plaintext(tmp_path, monkeypatch):
    from platform_adapters import _keychain

    _keychain.can_persist_in_keychain.cache_clear()
    try:
        signed_output = (
            "Executable=/Applications/AgentMonitor.app/Contents/MacOS/AgentMonitor\n"
            "CodeDirectory v=20500 size=450 flags=0x10000(runtime) hashes=3+7 location=embedded\n"
            "Authority=Developer ID Application: Example Org (ABCDE12345)\n"
            "TeamIdentifier=ABCDE12345\n"
        )
        monkeypatch.setattr(
            _keychain,
            "sys",
            SimpleNamespace(platform="darwin", executable="/Applications/AgentMonitor.app/Contents/MacOS/AgentMonitor"),
        )
        monkeypatch.setattr(
            _keychain.subprocess,
            "run",
            lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "", signed_output),
        )

        # Pre-seed a local 0600 secret file (e.g. before upgrading from an ad-hoc build).
        local_store = SecretStore(tmp_path, use_keychain=False)
        local_store.store("lan-key-signed", "old-local-value")
        assert len(list(local_store.directory.glob("*.secret"))) == 1

        calls = []
        keychain = {}

        def fake_keychain_call(method, service, name, *args):
            calls.append((method, name))
            if method == "get_password":
                return True, keychain.get(name)
            if method == "set_password":
                keychain[name] = args[0]
                return True, None
            if method == "delete_password":
                keychain.pop(name, None)
                return True, None
            return False, None

        monkeypatch.setattr(_keychain, "keychain_call", fake_keychain_call)

        signed_store = SecretStore(tmp_path, use_keychain=True)
        if sys.platform != "darwin":
            monkeypatch.setattr(signed_store, "_keychain", True)
        assert signed_store.load("lan-key-signed") == "old-local-value"
        signed_store.store("lan-key-signed", "formal-keychain-value")
        assert ("set_password", "lan-key-signed") in calls
        assert keychain["lan-key-signed"] == "formal-keychain-value"
        assert list(signed_store.directory.glob("*.secret")) == []
        assert signed_store.load("lan-key-signed") == "formal-keychain-value"
    finally:
        _keychain.can_persist_in_keychain.cache_clear()


@pytest.mark.skipif(sys.platform != "darwin", reason="Runs real macOS codesign probe")
def test_real_macos_codesign_probe_handles_system_and_unsigned_binaries(tmp_path):
    from platform_adapters import _keychain

    _keychain.can_persist_in_keychain.cache_clear()
    try:
        assert isinstance(_keychain.can_persist_in_keychain(), bool)
        assert _keychain._probe_stable_codesign("/usr/bin/true") is False
        unsigned = tmp_path / "not-signed"
        unsigned.write_text("plain text", encoding="utf-8")
        assert _keychain._probe_stable_codesign(str(unsigned)) is False
    finally:
        _keychain.can_persist_in_keychain.cache_clear()
