"""Fail-closed, cross-process sidecar locks."""
import errno
import math
import os
from pathlib import Path
import stat
import time


def _open_posix(path):
    import fcntl

    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                or info.st_mode & 0o022 or not os.path.samestat(info, path.lstat())):
            raise RuntimeError("locking unavailable")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


class ProcessLock:
    def __init__(self, lock_path, blocking=False, timeout=0.0):
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("Invalid lock timeout")
        self._requested_path = Path(lock_path).absolute()
        self._timeout = timeout if blocking else 0
        self._fd = None

    def acquire(self):
        if self._fd is not None:
            raise RuntimeError("already locked")
        try:
            requested = self._requested_path
            path = Path(os.path.realpath(requested.parent)) / requested.name
            if os.name == "nt":
                from ._windows import open_lock as open_sidecar
            elif os.name == "posix":
                open_sidecar = _open_posix
            else:
                raise RuntimeError("locking unavailable")
            deadline = time.monotonic() + self._timeout
            while True:
                try:
                    self._fd = open_sidecar(path)
                    return self
                except OSError as exc:
                    contention = (getattr(exc, "winerror", None) in (32, 33) if os.name == "nt"
                                  else exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK))
                    if not contention:
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError("already locked") from None
                    time.sleep(min(remaining, 0.02))
        except (OSError, ImportError, AttributeError, ValueError):
            raise RuntimeError("locking unavailable") from None

    def release(self):
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_):
        self.release()


class RoutingLock(ProcessLock):
    def __init__(self, lock_path, timeout=2.0):
        super().__init__(lock_path, blocking=True, timeout=timeout)
