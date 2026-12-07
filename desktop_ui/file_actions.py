"""Strictly read-only file manager reveal and config-file inspection helpers (mockable in tests)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def reveal_action_label(platform: str | None = None) -> str:
    plat = sys.platform if platform is None else platform
    if plat == "darwin":
        return "在访达中显示"
    if plat == "win32":
        return "在资源管理器中显示"
    return "打开所在文件夹"


def reveal_in_file_manager(
    raw_path: str | Path,
    *,
    platform: str | None = None,
    runner=None,
) -> bool:
    text = str(raw_path or "").strip()
    if not text:
        return False
    target = Path(text).expanduser()
    plat = sys.platform if platform is None else platform
    popen = subprocess.Popen if runner is None else runner
    try:
        if plat == "darwin":
            if target.exists():
                popen(["open", "-R", str(target)])
            elif target.parent.exists():
                popen(["open", str(target.parent)])
            else:
                return False
            return True
        if plat == "win32":
            norm = os.path.normpath(str(target))
            if target.exists():
                popen(["explorer", f"/select,{norm}"])
            elif target.parent.exists():
                popen(["explorer", os.path.normpath(str(target.parent))])
            else:
                return False
            return True
        folder = target if target.is_dir() else target.parent
        if not folder.exists():
            return False
        popen(["xdg-open", str(folder)])
        return True
    except OSError:
        return False


def open_config_file_readonly(
    raw_path: str | Path,
    *,
    platform: str | None = None,
    runner=None,
) -> bool:
    """Open an agent config file in a text editor for read-only manual inspection (never modifies files)."""
    text = str(raw_path or "").strip()
    if not text:
        return False
    target = Path(text).expanduser()
    plat = sys.platform if platform is None else platform
    popen = subprocess.Popen if runner is None else runner
    if not target.is_file():
        return reveal_in_file_manager(target, platform=plat, runner=popen)
    try:
        if plat == "darwin":
            popen(["open", "-t", str(target)])
        elif plat == "win32":
            popen(["notepad.exe", os.path.normpath(str(target))])
        else:
            popen(["xdg-open", str(target)])
        return True
    except OSError:
        return False
