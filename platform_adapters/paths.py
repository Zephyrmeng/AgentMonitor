"""Resolve the per-user data directory without creating it."""
import os
from pathlib import Path
import stat
import sys


def user_data_dir() -> Path:
    override = os.environ.get("AGENT_MONITOR_DATA_DIR")
    if override:
        return Path(override).expanduser().absolute()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "AgentMonitor"
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return local / "AgentMonitor"
    return Path.home() / ".local" / "share" / "agent-monitor"


def checked_data_dir(path: Path | str) -> Path:
    root = Path(path)
    try:
        info = root.lstat()
    except FileNotFoundError:
        pass
    else:
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Desktop core data directory cannot be a symbolic link or junction.")
    return root.resolve()
