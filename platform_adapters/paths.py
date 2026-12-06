"""Resolve the per-user data directory without creating it."""
import os
from pathlib import Path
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
