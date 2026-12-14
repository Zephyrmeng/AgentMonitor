"""Frozen dispatcher. Headless entry points must run before any Qt import."""
import os
from pathlib import Path
import sys


def _restore_hook_stdio():
    # PyInstaller windowed startup sets these to None even with inherited pipes.
    if sys.platform != "win32" or (sys.stdin is not None and sys.stdout is not None):
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.DuplicateHandle.argtypes = [
        wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
    ]
    process = kernel.GetCurrentProcess()
    for attribute, identifier, mode, flags in (
        ("stdin", -10, "r", os.O_RDONLY),
        ("stdout", -11, "w", os.O_WRONLY),
    ):
        if getattr(sys, attribute) is not None:
            continue
        handle = kernel.GetStdHandle(identifier & 0xFFFFFFFF)
        duplicate = wintypes.HANDLE()
        if handle and kernel.DuplicateHandle(process, handle, process, ctypes.byref(duplicate), 0, False, 2):
            fd = msvcrt.open_osfhandle(duplicate.value, flags | os.O_BINARY)
            setattr(sys, attribute, os.fdopen(fd, mode, encoding="utf-8", errors="replace"))
        else:
            setattr(sys, attribute, open(os.devnull, mode, encoding="utf-8"))


def main(argv=None):
    if getattr(sys, "frozen", False):
        from platform_adapters.tls_ca import configure_frozen_ca_env

        configure_frozen_ca_env()
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["--claude-statusline-bridge"]:
        _restore_hook_stdio()
        from collector.claude_statusline_bridge import main as run_statusline_bridge

        return run_statusline_bridge(arguments[1:])
    if arguments[:1] == ["--hook-helper"] or (
        getattr(sys, "frozen", False) and Path(sys.executable).stem == "agent-monitor-hook"
    ):
        _restore_hook_stdio()
        from desktop_runtime.hook_entry import run_hook_helper

        return run_hook_helper(arguments[1:] if arguments[:1] == ["--hook-helper"] else arguments)
    if arguments[:1] == ["--core"]:
        from desktop_runtime.core import main as run_core

        return run_core(arguments[1:])
    if arguments == ["--installer-stop"]:
        from desktop_ui.installer_control import stop_running_core

        return stop_running_core()
    if arguments == ["--uninstall-cleanup"]:
        from desktop_ui.installer_control import uninstall_cleanup

        return uninstall_cleanup()
    if getattr(sys, "frozen", False):
        qt = Path(sys._MEIPASS) / "PySide6"
        plugins = (qt if sys.platform == "win32" else qt / "Qt") / "plugins"
        os.environ["QT_PLUGIN_PATH"] = str(plugins)
        os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(plugins / "platforms")
    from desktop_ui.app import main as run_app

    return run_app(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
