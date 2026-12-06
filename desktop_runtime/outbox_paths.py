"""Canonical desktop profile queue paths. No directories are created by resolution."""
from pathlib import Path
import stat
from uuid import UUID


def profile_outbox_path(profiles_root, profile_id):
    if not isinstance(profile_id, str):
        raise ValueError("Invalid profile UUIDv4")
    parsed = UUID(profile_id)
    if parsed.version != 4 or str(parsed) != profile_id:
        raise ValueError("Invalid profile UUIDv4")
    root = Path(profiles_root).resolve()
    path = root / profile_id / "outbox.sqlite"
    if path.resolve() != path or path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Unsafe profile outbox path")
    for name in (path.name, path.name + "-wal", path.name + "-shm", path.name + "-journal"):
        try:
            info = path.with_name(name).lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & 0x400):
            raise ValueError("Unsafe profile outbox file")
    return path
