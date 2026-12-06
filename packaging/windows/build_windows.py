"""Build the native Windows x64 onedir distribution and user installer."""
import argparse
from pathlib import Path
import os
import platform
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_common import DIST, VERSION, build_bundle, write_checksums
from smoke_package import smoke_windows


def find_iscc() -> Path | None:
    command = shutil.which("ISCC.exe")
    if command:
        return Path(command)
    for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        directory = os.environ.get(key)
        if not directory:
            continue
        for version in ("Inno Setup 7", "Inno Setup 6"):
            for base in (Path(directory), Path(directory) / "Programs"):
                path = base / version / "ISCC.exe"
                if path.is_file():
                    return path
    return None


def build_windows(require_installer: bool) -> None:
    if sys.platform != "win32" or platform.machine().upper() not in {"AMD64", "X86_64"} or sys.maxsize < 2**32:
        raise SystemExit("A native Windows x64 Python is required.")
    iscc = find_iscc()
    if require_installer and iscc is None:
        raise SystemExit("Inno Setup is required for this build (ISCC.exe was not found).")
    build_bundle()
    bundle = DIST / "AgentMonitor"
    portable = Path(shutil.make_archive(
        str(DIST / f"AgentMonitor-{VERSION}-windows-x64-portable"), "zip", DIST, bundle.name,
    ))
    artifacts = [portable]
    if iscc:
        subprocess.run([
            iscc, f"/DBundleDir={bundle}", f"/DBuildOutput={DIST}",
            Path(__file__).with_name("agentmonitor.iss"),
        ], check=True)
        artifacts.append(DIST / f"AgentMonitor-{VERSION}-windows-x64-setup.exe")
    else:
        with tempfile.TemporaryDirectory(prefix="Agent Monitor 测试 ") as directory:
            shutil.unpack_archive(portable, directory)
            smoke_windows(Path(directory) / bundle.name, scratch_root=Path(directory))
        print("Inno Setup unavailable. Verified the extracted portable ZIP.")
    write_checksums(*artifacts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-installer", action="store_true")
    build_windows(parser.parse_args().require_installer)
