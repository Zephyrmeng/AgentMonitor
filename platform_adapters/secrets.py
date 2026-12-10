"""Current-user secret storage, with verified private handles on disk."""
from contextlib import contextmanager
import errno
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import sys

from .atomic_fs import atomic_write, staged_file
from .locks import RoutingLock

_MAX_BYTES = 64 * 1024


def _verify_posix(fd, *, directory):
    info = os.fstat(fd)
    kind, mode = (stat.S_ISDIR, 0o700) if directory else (stat.S_ISREG, 0o600)
    if (not kind(info.st_mode) or stat.S_IMODE(info.st_mode) != mode
            or info.st_uid != os.getuid() or (not directory and info.st_nlink != 1)):
        raise PermissionError("Unsafe secret storage permissions")

    if sys.platform == "darwin":
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        get_acl = libc.acl_get_fd_np
        get_acl.argtypes = [ctypes.c_int, ctypes.c_int]
        get_acl.restype = ctypes.c_void_p
        acl = get_acl(fd, 0x100)  # ACL_TYPE_EXTENDED
        if acl:
            libc.acl_free.argtypes = [ctypes.c_void_p]
            libc.acl_free(acl)
            raise PermissionError("Extended ACL on private storage")
        if ctypes.get_errno() != errno.ENOENT:
            raise PermissionError("Cannot verify private storage ACL")


@contextmanager
def _private_directory(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        from ._windows import create_private_directory, private_handle
        create_private_directory(path)
        with private_handle(path, directory=True):
            yield None
        return
    path.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _verify_posix(fd, directory=True)
        yield fd
    finally:
        os.close(fd)


class SecretStore:
    def __init__(self, data_dir, *, use_keychain=True):
        self.directory = Path(data_dir).absolute() / "secrets"
        self._keychain = use_keychain and sys.platform == "darwin"
        self._service = "com.agentmonitor.desktop." + hashlib.sha256(
            os.fsencode(os.path.realpath(self.directory))
        ).hexdigest()

    @staticmethod
    def _name(name):
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", name):
            raise ValueError("Invalid secret name")
        # Preserve distinct names on filesystems with case-insensitive lookups.
        return hashlib.sha256(name.encode("ascii")).hexdigest() + ".secret"

    def _keychain_call(self, method, name, *args):
        if self._keychain:
            from ._keychain import keychain_call
            return keychain_call(method, self._service, name, *args)
        return False, None

    def _can_persist_in_keychain(self):
        if not self._keychain:
            return False
        from ._keychain import can_persist_in_keychain
        return can_persist_in_keychain()

    def storage_kind(self) -> str:
        return "keychain" if self._can_persist_in_keychain() else self._file_storage_kind()

    @staticmethod
    def _file_storage_kind():
        return "dpapi_file" if os.name == "nt" else "protected_file"

    def _read(self, fd, filename, *, decode=True):
        if os.name == "nt":
            from ._windows import dpapi, read_private_file
            raw = read_private_file(self.directory / filename, _MAX_BYTES)
            if len(raw) <= _MAX_BYTES and decode:
                raw = dpapi(raw, protect=False)
        else:
            handle = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(handle, "rb") as stream:
                _verify_posix(stream.fileno(), directory=False)
                raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("Secret exceeds size limit")
        return raw

    def _remove(self, fd, filename):
        try:
            self._read(fd, filename, decode=False)
        except FileNotFoundError:
            return
        if fd is None:
            (self.directory / filename).unlink()
        else:
            os.unlink(filename, dir_fd=fd)
            os.fsync(fd)

    def load_with_storage_kind(self, name):
        filename = self._name(name)
        with _private_directory(self.directory) as fd, RoutingLock(self.directory / "credentials.lock"):
            try:
                return self._read(fd, filename).decode("utf-8"), self._file_storage_kind()
            except FileNotFoundError:
                if self._keychain:
                    try:
                        self._read(fd, "deleted-" + filename, decode=False)
                    except FileNotFoundError:
                        available, value = self._keychain_call("get_password", name)
                        if not available:
                            return None, "unavailable"
                        if value is not None:
                            return value, "keychain"
                return None, "none"

    def load(self, name):
        return self.load_with_storage_kind(name)[0]

    def secret_storage_kind(self, name) -> str:
        """Identify the effective entry under the same lock and precedence as load()."""
        return self.load_with_storage_kind(name)[1]

    def store(self, name, value):
        filename = self._name(name)
        raw = value.encode("utf-8")
        if len(raw) > _MAX_BYTES - 2048:
            raise ValueError("Secret exceeds size limit")
        with _private_directory(self.directory) as fd, RoutingLock(self.directory / "credentials.lock"):
            try:
                self._read(fd, filename, decode=False)
            except FileNotFoundError:
                pass
            if self._can_persist_in_keychain() and self._keychain_call("set_password", name, value)[0]:
                self._remove(fd, filename)
                self._remove(fd, "deleted-" + filename)
            else:
                self._install(fd, filename, raw)

    def _install(self, fd, filename, raw):
        if fd is None:
            from ._windows import dpapi
            atomic_write(self.directory / filename, dpapi(raw, protect=True))
            return
        temporary = ".tmp-" + secrets.token_hex(16)
        handle = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
        try:
            with os.fdopen(handle, "wb") as stream:
                _verify_posix(stream.fileno(), directory=False)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, filename, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            try:
                os.unlink(temporary, dir_fd=fd)
            except FileNotFoundError:
                pass

    def delete(self, name):
        filename = self._name(name)
        with _private_directory(self.directory) as fd, RoutingLock(self.directory / "credentials.lock"):
            if self._keychain:
                available, existing = self._keychain_call("get_password", name)
                removed = available and (existing is None or self._keychain_call("delete_password", name)[0])
                if removed:
                    self._remove(fd, "deleted-" + filename)
                else:
                    # An inaccessible Keychain entry must not resurface after deletion.
                    self._install(fd, "deleted-" + filename, b"")
            self._remove(fd, filename)

    @contextmanager
    def temporary_private_file(self, data):
        """Materialize a short-lived, verified file for APIs which require a pathname."""
        with _private_directory(self.directory) as fd:
            path = self.directory / ".transient"
            if fd is None:
                from ._windows import private_handle
                with staged_file(path, data) as temporary, private_handle(temporary):
                    yield temporary
                return
            name = path.name + "-" + secrets.token_hex(16)
            handle = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
            try:
                with os.fdopen(handle, "wb") as stream:
                    _verify_posix(stream.fileno(), directory=False)
                    stream.write(data)
                yield self.directory / name
            finally:
                os.unlink(name, dir_fd=fd)
