"""Shared native build paths, LGPL corresponding-source manifest, and checksum generation."""
from hashlib import file_digest
import importlib.metadata
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
VERSION = "0.11.0"


def build_bundle() -> None:
    subprocess.run([sys.executable, "-B", "-c", "from desktop_runtime.core import main"],
                   cwd=ROOT, check=True)
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--distpath", str(DIST), "--workpath", str(ROOT / "build"),
        str(ROOT / "packaging/agentmonitor.spec"),
    ], cwd=ROOT, check=True)


def write_lgpl_source_manifest() -> Path:
    """Record exact bundled LGPL component versions and matching upstream corresponding-source URLs."""
    def pkg_ver(name: str) -> str:
        try:
            return importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            return "unknown"

    pyside_ver = pkg_ver("PySide6-Essentials")
    shiboken_ver = pkg_ver("shiboken6")
    zeroconf_ver = pkg_ver("zeroconf")
    major_minor = ".".join(pyside_ver.split(".")[:2]) if "." in pyside_ver else pyside_ver
    lines = [
        f"Agent Monitor {VERSION} - LGPL Corresponding Source Manifest\n",
        "\n",
        "This desktop distribution ships unmodified LGPL components in a PyInstaller onedir\n",
        "layout so users may replace compatible dynamic libraries and Python modules.\n",
        "\n",
        f"- PySide6-Essentials {pyside_ver} / shiboken6 {shiboken_ver} (LGPL-3.0):\n",
        f"  Qt for Python source: https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-{pyside_ver}-src/\n",
        f"  Qt 6 base source:     https://download.qt.io/official_releases/qt/{major_minor}/{pyside_ver}/single/\n",
        f"  Git repository:       https://code.qt.io/cgit/pyside/pyside-setup.git/ (tag v{pyside_ver})\n",
        f"- zeroconf {zeroconf_ver} (LGPL-2.1-or-later):\n",
        f"  GitHub release tag:   https://github.com/python-zeroconf/python-zeroconf/archive/refs/tags/{zeroconf_ver}.tar.gz\n",
        f"  PyPI source dist:     https://pypi.org/project/zeroconf/{zeroconf_ver}/#files\n",
        "\n",
        "Written offer: if any upstream archive above becomes unavailable, request the exact\n",
        "corresponding source archive for the shipped version via the repository issue tracker\n",
        "(https://github.com/Zephyrmeng/AgentMonitor/issues) for at least three years after release.\n",
    ]
    manifest = DIST / "LGPL_CORRESPONDING_SOURCES.txt"
    manifest.write_text("".join(lines), encoding="utf-8")
    return manifest


def write_checksums(*artifacts: Path) -> None:
    manifest = write_lgpl_source_manifest()
    lines = []
    for artifact in sorted({*artifacts, manifest}):
        with artifact.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        lines.append(f"{digest}  {artifact.name}\n")
    (DIST / "SHA256SUMS.txt").write_text("".join(lines), encoding="utf-8")
