"""Limit login registration changes to this packaged desktop/data directory."""
from pathlib import Path
import plistlib
import subprocess
import sys

from platform_adapters.autostart import Autostart, _LABEL, _RUN_KEY


class DesktopAutostart(Autostart):
    def __init__(self, executable, data_dir, home=None):
        super().__init__()
        if home is not None:
            self.plist_path = Path(home) / "Library" / "LaunchAgents" / f"{_LABEL}.plist"
        self.executable = executable
        self.args = ("--autostart", "--data-dir", str(data_dir))

    def _ownership(self):
        if sys.platform == "darwin":
            try:
                if self.plist_path.is_symlink():
                    return False
                with self.plist_path.open("rb") as stream:
                    plist = plistlib.load(stream)
            except FileNotFoundError:
                return None
            except (ValueError, plistlib.InvalidFileException):
                return False
            return (self.executable is not None and isinstance(plist, dict)
                    and plist == {"Label": _LABEL, "ProgramArguments": [str(self.executable), *self.args],
                                  "RunAtLoad": True})
        if sys.platform == "win32":
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
                    value, kind = winreg.QueryValueEx(key, _LABEL)
            except FileNotFoundError:
                return None
            expected = f'"{self.executable}" ' + subprocess.list2cmdline(self.args)
            return self.executable is not None and kind == winreg.REG_SZ and value == expected
        return None

    def is_enabled(self):
        return self._ownership() is True

    def enable(self, executable, args=()):
        if self._ownership() is False:
            raise RuntimeError("Another installation owns the Agent Monitor login registration.")
        super().enable(executable, args)

    def disable(self):
        if self._ownership() is True:
            super().disable()
