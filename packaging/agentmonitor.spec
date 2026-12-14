# -*- mode: python ; coding: utf-8 -*-
"""Build two windowed entry points with one shared dependency directory."""
import os
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

root = Path(SPECPATH).resolve().parent
if not (root / "desktop_runtime/core.py").is_file():
    raise SystemExit("The desktop runtime core is required to build a runnable package.")
datas = [
    (str(root / "shared/protocol/schema.json"), "shared/protocol"),
    (str(root / "LICENSE"), "."),
    (str(root / "THIRD_PARTY_NOTICES.md"), "."),
]
if (root / "collector/dsh_plugin/index.mjs").is_file():
    datas.append((str(root / "collector/dsh_plugin/index.mjs"), "collector/dsh_plugin"))
for pattern in ("*.json", "*.template", "*.md"):
    datas.extend((str(path), "collector/install_plan") for path in (root / "collector/install_plan").glob(pattern))
datas.extend((str(path), "licenses") for path in (root / "packaging/licenses").glob("*.txt"))
binaries = []
hiddenimports = ["desktop_runtime.core", "desktop_runtime.hook_entry", "PySide6.QtSvg"]
for name in ("certifi", "cryptography", "zeroconf"):
    package_data, package_binaries, imports = collect_all(name)
    datas += package_data
    binaries += package_binaries
    hiddenimports += imports
for name in ("fastapi", "uvicorn", "websockets"):
    hiddenimports += collect_submodules(name, filter=lambda name: ".tests" not in name)
for name in ("PySide6-Essentials", "shiboken6", "cryptography", "zeroconf", "keyring"):
    datas += copy_metadata(name)

analysis = Analysis(
    [str(root / "desktop_ui/entry.py")],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    # Keep replaceable LGPL code outside the embedded Python archive.
    module_collection_mode={"PySide6": "py", "shiboken6": "py", "zeroconf": "py"},
)
# The analysis hooks still collect platform and style plugins. The built-in
# runtime hook imports QtCore, so install plugin paths in the GUI branch only.
analysis.scripts = [row for row in analysis.scripts if row[0] != "pyi_rth_pyside6"]
pyz = PYZ(analysis.pure)
mac = sys.platform == "darwin"
win = sys.platform == "win32"
mac_icon = root / "packaging/assets/AgentMonitor.icns"
win_icon = root / "packaging/assets/AgentMonitor.ico"
identity = os.environ.get("AGENT_MONITOR_CODESIGN_IDENTITY") if mac else None
options = dict(exclude_binaries=True, console=False, upx=False,
               target_arch="arm64" if mac else None, codesign_identity=identity)
app = EXE(pyz, analysis.scripts, [], name="AgentMonitor",
          icon=str(win_icon) if win else None, **options)
helper = EXE(pyz, analysis.scripts, [], name="agent-monitor-hook", **options)
bundle = COLLECT(app, helper, analysis.binaries, analysis.datas, name="AgentMonitor", upx=False)
if mac:
    BUNDLE(bundle, name="AgentMonitor.app", icon=str(mac_icon),
           bundle_identifier="dev.agentmonitor.desktop")
