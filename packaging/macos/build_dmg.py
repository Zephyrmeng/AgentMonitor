"""Build, sign, and package the native arm64 macOS app."""
import os
from pathlib import Path
import platform
import plistlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_common import DIST, VERSION, build_bundle, write_checksums


def build_dmg() -> None:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise SystemExit("An Apple Silicon Python on macOS is required.")
    build_bundle()
    app = DIST / "AgentMonitor.app"
    executable = app / "Contents/MacOS/AgentMonitor"
    hook = executable.with_name("agent-monitor-hook")
    if not hook.is_file():
        raise SystemExit("PyInstaller bundle is missing Contents/MacOS/agent-monitor-hook")
    info = app / "Contents/Info.plist"
    metadata = plistlib.loads(info.read_bytes())
    metadata.update(plistlib.loads(Path(__file__).with_name("Info.plist.template").read_bytes()))
    with info.open("wb") as stream:
        plistlib.dump(metadata, stream)

    identity = os.environ.get("AGENT_MONITOR_CODESIGN_IDENTITY") or "-"
    mode = "ad-hoc" if identity == "-" else "configured signing identity"
    options = [] if identity == "-" else ["--options", "runtime", "--timestamp"]
    app_signature_text = f"AgentMonitor.app: {mode}\nNotarization: not performed by this build\n"
    resources = app / "Contents/Resources"
    resources.mkdir(parents=True, exist_ok=True)
    (resources / "macos-signature.txt").write_text(app_signature_text, encoding="utf-8")
    subprocess.run(["codesign", "--force", "--deep", "--sign", identity, *options, app], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    signature = DIST / "macos-signature.txt"
    signature.write_text(app_signature_text, encoding="utf-8")

    dmg = DIST / f"AgentMonitor-{VERSION}-macos-arm64.dmg"
    with tempfile.TemporaryDirectory(dir=DIST) as directory:
        stage = Path(directory)
        subprocess.run(["ditto", app, stage / app.name], check=True)
        (stage / "Applications").symlink_to("/Applications", target_is_directory=True)
        subprocess.run([
            "hdiutil", "create", "-ov", "-volname", "AgentMonitor",
            "-srcfolder", stage, "-format", "UDZO", dmg,
        ], check=True)
    dmg_options = [] if identity == "-" else ["--timestamp"]
    subprocess.run(["codesign", "--force", "--sign", identity, *dmg_options, dmg], check=True)
    subprocess.run(["codesign", "--verify", dmg], check=True)
    with signature.open("a", encoding="utf-8") as stream:
        stream.write(f"{dmg.name}: {mode}\n")
    write_checksums(dmg, signature)
    print(f"{dmg.name}: {mode}; notarization not performed.")


if __name__ == "__main__":
    build_dmg()
