"""Crash-safe same-directory file updates and private backups."""
from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import secrets
import tempfile
import time


def replace_file(source, destination):
    deadline = time.monotonic() + 0.5
    while True:
        try:
            os.replace(source, destination)
            return
        except OSError as exc:
            if (os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32, 33)
                    or time.monotonic() >= deadline):
                raise
            time.sleep(0.025)


@contextmanager
def staged_file(path, data):
    """Yield a flushed 0600 temporary sibling. The caller may move it into place."""
    path = Path(path)
    if os.name == "nt":
        from ._windows import create_private_file
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(16)}")
        fd = create_private_file(temporary)
    else:
        fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def atomic_write(path, data):
    path = Path(path)
    if isinstance(data, str):
        data = data.encode("utf-8")
    with staged_file(path, data) as temporary:
        replace_file(temporary, path)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def timestamped_backup(path) -> Path:
    path = Path(path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup = path.with_name(f"{path.name}.{stamp}.bak")
    with staged_file(backup, path.read_bytes()) as temporary:
        os.link(temporary, backup)
    return backup
