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
    available = False
    store.store("name", "file-fallback")
    assert store.load("name") == "file-fallback"
    store.delete("name")
    available = True
    assert store.load("name") is None
    store.store("name", "new-value")
    assert store.load("name") == "new-value"
    store.delete("name")
    assert "name" not in keychain and store.load("name") is None
