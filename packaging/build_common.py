"""Shared native build paths and checksum generation."""
from hashlib import file_digest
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


def write_checksums(*artifacts: Path) -> None:
    lines = []
    for artifact in sorted(artifacts):
        with artifact.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        lines.append(f"{digest}  {artifact.name}\n")
    (DIST / "SHA256SUMS.txt").write_text("".join(lines), encoding="utf-8")
