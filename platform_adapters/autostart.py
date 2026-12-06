"""Register the packaged entrypoint for the current user's next login."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys

from .atomic_fs import atomic_write

_LABEL = "com.agentmonitor.desktop"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


class Autostart:
    def __init__(self):
        self.plist_path = Path.home() / "Library" / "LaunchAgents" / f"{_LABEL}.plist"

    def is_enabled(self):
        if sys.platform == "darwin":
            try:
                with self.plist_path.open("rb") as stream:
                    plist = plistlib.load(stream)
                return isinstance(plist, dict) and plist.get("Label") == _LABEL and bool(plist.get("ProgramArguments"))
            except (FileNotFoundError, ValueError):
                return False
        if sys.platform == "win32":
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
                    value, kind = winreg.QueryValueEx(key, _LABEL)
                    return kind == winreg.REG_SZ and bool(value)
            except FileNotFoundError:
                return False
        return False

    def enable(self, executable, args=()):
        path = Path(executable)
        if not path.is_absolute() or not path.is_file():
            raise ValueError("Autostart requires an absolute packaged executable")
        command = [os.fspath(path), *map(str, args)]
        if sys.platform == "darwin":
            self.plist_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.plist_path, plistlib.dumps({
                "Label": _LABEL, "ProgramArguments": command, "RunAtLoad": True,
            }))
        elif sys.platform == "win32":
            import winreg
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
                # list2cmdline quotes arguments containing spaces. Always quote the image path.
                value = f'"{command[0]}"'
                if command[1:]:
                    value += " " + subprocess.list2cmdline(command[1:])
                winreg.SetValueEx(key, _LABEL, 0, winreg.REG_SZ, value)
        else:
            raise RuntimeError("Login registration unavailable")

    def disable(self):
        if sys.platform == "darwin":
            self.plist_path.unlink(missing_ok=True)
        elif sys.platform == "win32":
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, _LABEL)
            except FileNotFoundError:
                pass
