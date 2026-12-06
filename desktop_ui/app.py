"""Desktop application startup and system quit handling."""
from argparse import ArgumentParser
from pathlib import Path
import sys

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from desktop_ui.ipc_client import CoreProcessSupervisor
from desktop_ui.main_window import MainWindow
from platform_adapters.paths import user_data_dir


class DesktopApplication(QApplication):
    window = None

    def event(self, event):
        if event.type() == QEvent.Type.Quit and self.window and not self.window.exit_ready:
            self.window.quit_application()
            return True
        if (event.type() == QEvent.Type.ApplicationActivate
                and self.window and not self.window.isVisible()
                and not self.window._quitting and not self.window.exit_ready):
            self.window.reveal()
        return super().event(event)


def main(argv=None):
    parser = ArgumentParser(description="AgentMonitor desktop application")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--autostart", action="store_true")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    data_dir = args.data_dir if args.data_dir is not None else user_data_dir()
    app = DesktopApplication([sys.argv[0]])
    app.setApplicationName("AgentMonitor")
    app.setQuitOnLastWindowClosed(False)
    command = ([sys.executable, "--core"] if getattr(sys, "frozen", False)
               else [sys.executable, "-m", "desktop_runtime.core"])
    supervisor = CoreProcessSupervisor(data_dir, command)
    window = MainWindow(supervisor)
    app.window = window
    if not args.autostart or not window.tray.isVisible():
        window.show()
    supervisor.start()
    return app.exec()
