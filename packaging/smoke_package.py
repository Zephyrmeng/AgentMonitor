"""Verify staged native packages away from the checkout with no Python on PATH."""
from contextlib import closing
import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


def isolated_env(data_dir: Path, scratch: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("PYTHON", "PYINSTALLER", "_PYI_", "QT_", "VIRTUAL_ENV"))}
    if os.name == "nt":
        windows = Path(os.environ["SystemRoot"])
        env["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
        env["USERPROFILE"] = str(scratch)
        env["LOCALAPPDATA"] = str(scratch / "AppData/Local")
        env["APPDATA"] = str(scratch / "AppData/Roaming")
    else:
        env["PATH"] = "/usr/bin:/bin"
    env.update(AGENT_MONITOR_DATA_DIR=str(data_dir), PYINSTALLER_RESET_ENVIRONMENT="1")
    env["HOME"] = str(scratch)
    return env


def _run_hook(helper, cwd, env, state, payload, *, source="claude_code"):
    result = subprocess.run([helper, "--source", source, "--state", state],
                            cwd=cwd, env=env, input=json.dumps(payload).encode("utf-8"),
                            capture_output=True, timeout=12)
    assert result.returncode == 0 and result.stdout.replace(b"\r\n", b"\n") == b"{}\n", (
        "Hook helper did not return neutral output", source, result.returncode, result.stderr,
    )


def _queue_count(data_dir: Path) -> int:
    total = 0
    for db_path in (data_dir / "profiles").glob("*/outbox.sqlite"):
        with closing(sqlite3.connect(db_path)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "queue" in tables:
                total += int(db.execute("SELECT count(*) FROM queue").fetchone()[0])
    return total


def _relay_event_count(data_dir: Path) -> int:
    relay_db = data_dir / "lan-relay.sqlite"
    if not relay_db.is_file():
        return 0
    with closing(sqlite3.connect(relay_db)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "events" in tables:
            return int(db.execute("SELECT count(*) FROM events").fetchone()[0])
    return 0


def smoke_core_and_hook(exe: Path, helper: Path, cwd: Path, env: dict[str, str], data_dir: Path,
                        installer: Path | None = None, stage: Path | None = None):
    """Verify real core-generated runtime state: active enqueue, stopped zero-enqueue, lock, and backlog preservation."""
    proc = subprocess.Popen([exe, "--core"], cwd=cwd, env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    sentinel = None
    try:
        runtime_path = data_dir / "ipc-runtime.json"
        state_path = data_dir / "runtime-state.json"
        runtime = get_runtime(proc, runtime_path)
        assert ipc(runtime, "status")["core_pid"] == proc.pid
        contender = subprocess.run([exe, "--core"], cwd=cwd, env=env, capture_output=True, timeout=15)
        assert contender.returncode != 0, "Second core unexpectedly accepted the same data directory"
        assert get_runtime(proc, runtime_path) == runtime

        # Start monitoring -> core writes real runtime-state.json -> helper enqueues real event -> core delivers to LAN relay
        # On cloud VMs (e.g. Azure Hyper-V runners), physical NIC filtering may leave no default NIC until selected via IPC.
        try:
            started = ipc(runtime, "monitoring/start", "POST")
        except HTTPError:
            ifaces = ipc(runtime, "network/interfaces").get("interfaces", [])
            ipv4 = next((item["ip"] for item in ifaces if "." in item.get("ip", "")), None)
            chosen = ipv4 or (ifaces[0]["ip"] if ifaces else "")
            assert chosen, f"No network interface available for LAN smoke test: {ifaces}"
            ipc(runtime, "network/interface", "POST", {"ip": chosen})
            started = ipc(runtime, "monitoring/start", "POST")
        assert started["monitoring"] is True
        assert state_path.is_file()
        _run_hook(helper, cwd, env, state_path, {
            "hook_event_name": "SessionStart", "session_id": "smoke-active-1", "cwd": str(cwd / "demo"),
        })
        _run_hook(helper, cwd, env, state_path, {
            "hook_event_name": "SessionStart", "session_id": "smoke-dsh-1", "cwd": str(cwd / "demo"),
        }, source="deepseek_harness")
        _run_hook(helper, cwd, env, state_path, {
            "hook_event_name": "SessionStart", "session_id": "smoke-cb-1", "cwd": str(cwd / "demo"),
        }, source="codebuddy")
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and _relay_event_count(data_dir) == 0 and _queue_count(data_dir) == 0:
            time.sleep(0.1)
        assert _relay_event_count(data_dir) > 0 or _queue_count(data_dir) > 0, (
            "Active packaged helper failed to enqueue an event using core runtime-state.json"
        )

        # Stop monitoring -> core publishes collection_enabled=false -> subsequent hook emits {} and enqueues zero rows
        assert ipc(runtime, "monitoring/stop", "POST")["monitoring"] is False
        before_q = _queue_count(data_dir)
        _run_hook(helper, cwd, env, state_path, {
            "hook_event_name": "UserPromptSubmit", "session_id": "smoke-stopped-1", "cwd": str(cwd / "demo"),
        })
        assert _queue_count(data_dir) == before_q, "Stopped hook enqueued an event"

        if installer is not None and stage is not None:
            assert ipc(runtime, "agents/claude/enable", "POST")["status"] == "connected_idle"
            assert ipc(runtime, "settings", "POST", {"claude_statusline_bridge_enabled": True})[
                "claude_statusline_bridge_enabled"
            ] is True
            # Stage a real pending row in the active profile outbox to verify upgrade preserves backlog + data
            outboxes = list((data_dir / "profiles").glob("*/outbox.sqlite"))
            assert outboxes, "Expected profile outbox to exist before upgrade"
            with closing(sqlite3.connect(outboxes[0])) as db:
                db.execute(
                    "INSERT INTO queue (id, evictable, body, validated_v1) VALUES (?, 0, ?, 0)",
                    ("upgrade-backlog-1", json.dumps({"event_id": "upgrade-backlog-1", "event_type": "collector.heartbeat"})),
                )
                db.commit()
            sentinel = data_dir / "upgrade-check.txt"
            sentinel.write_text("preserve", encoding="utf-8")
            subprocess.run([installer, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/DIR={stage}"],
                           cwd=cwd, env=env, timeout=180, check=True)
            assert sentinel.read_text(encoding="utf-8") == "preserve"
            with closing(sqlite3.connect(outboxes[0])) as db:
                preserved = db.execute("SELECT count(*) FROM queue WHERE id='upgrade-backlog-1'").fetchone()[0]
            assert preserved == 1, "Upgrade lost staged pending outbox backlog row"
        else:
            ipc(runtime, "shutdown", "POST")
        assert proc.wait(timeout=15) == 0, "Core did not shut down cleanly"
        assert not runtime_path.exists(), "Core did not clear its IPC descriptor"
        return sentinel
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def smoke_hook_no_qt(helper, cwd, env, state):
    # Verify frozen helper exits cleanly with neutral {} even when PySide6 directory is temporarily absent.
    state.parent.mkdir(parents=True, exist_ok=True)
    for src in ("codex_cli", "codebuddy", "deepseek_harness"):
        result = subprocess.run([helper, "--source", src, "--state", state],
                                cwd=cwd, env=env, input=b"{}", capture_output=True, timeout=12)
        assert result.returncode == 0 and result.stdout.replace(b"\r\n", b"\n") == b"{}\n", (
            "Hook helper did not return neutral output without Qt", src, result.returncode, result.stderr,
        )


def get_runtime(process, path):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline and process.poll() is None:
        try:
            runtime = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        else:
            assert runtime["pid"] == process.pid, "Unexpected runtime owner"
            assert 0 < runtime["port"] <= 65535 and runtime["version"] == "1.3.8"
            return runtime
        time.sleep(0.1)
    raise AssertionError(f"Packaged core did not publish IPC (exit code: {process.poll()})")


def ipc(runtime, suffix, method="GET", body=None):
    url = f"http://127.0.0.1:{runtime['port']}/ipc/v1/{suffix}"
    headers = {"Authorization": f"Bearer {runtime['bearer']}"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, method=method, headers=headers)
    with build_opener(ProxyHandler({})).open(req, timeout=4) as response:
        return json.load(response)


def smoke_windows(bundle: Path, installer: Path | None = None, *, scratch_root: Path | None = None):
    bundle = bundle.resolve()
    installer = installer.resolve() if installer else None
    root = scratch_root or Path(r"C:\Temp\Agent Monitor 测试")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        cwd = Path(temp)
        stage = cwd / "Agent Monitor 程序"
        data_dir = cwd / "Agent Monitor 数据"
        env = isolated_env(data_dir, cwd)
        Path(env["LOCALAPPDATA"]).mkdir(parents=True, exist_ok=True)
        Path(env["APPDATA"]).mkdir(parents=True, exist_ok=True)
        if installer:
            # Keep cleanup inside the scratch profile even if the caller uses custom agent config paths.
            for key in (
                "AGENT_MONITOR_DSH_DIR", "CLAUDE_CONFIG_DIR", "CODEBUDDY_CONFIG_DIR", "CODEX_HOME", "DSH_HOME",
                "GEMINI_CONFIG_DIR", "KIMI_CODE_HOME", "QODER_CONFIG_DIR", "QODER_HOME", "QODERCN_CONFIG_DIR",
                "QWEN_HOME", "QWEN_RUNTIME_DIR", "WORKBUDDY_CONFIG_DIR", "ZCODE_CONFIG_DIR",
            ):
                env.pop(key, None)
            claude_config = cwd / ".claude/settings.json"
            claude_config.parent.mkdir()
            original_claude_config = {
                "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo smoke-hook"}]}]},
                "statusLine": {"type": "command", "command": "echo smoke-status", "padding": 2},
            }
            claude_config.write_text(json.dumps(original_claude_config), encoding="utf-8")
            subprocess.run([installer, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/DIR={stage}"],
                           cwd=cwd, env=env, timeout=180, check=True)
        else:
            shutil.copytree(bundle, stage)
        exe = stage / "AgentMonitor.exe"
        assert any((stage / rel).is_file() for rel in ("_internal/certifi/cacert.pem", "certifi/cacert.pem")), (
            "Missing bundled certifi/cacert.pem in Windows desktop bundle"
        )
        sentinel = None
        try:
            # The frozen helper must still work with the Qt bindings unavailable.
            qt = stage / "_internal/PySide6"
            qt_disabled = qt.with_name("PySide6-disabled")
            qt.rename(qt_disabled)
            try:
                smoke_hook_no_qt(stage / "agent-monitor-hook.exe", cwd, env, data_dir / "missing-state.json")
            finally:
                qt_disabled.rename(qt)
            sentinel = smoke_core_and_hook(
                exe, stage / "agent-monitor-hook.exe", cwd, env, data_dir,
                installer=installer, stage=stage,
            )
            if sentinel is not None:
                managed_config = json.loads(claude_config.read_text(encoding="utf-8"))
                assert managed_config["hooks"] != original_claude_config["hooks"], "Managed Claude hooks are missing"
                assert "--claude-statusline-bridge" in managed_config["statusLine"]["command"], (
                    "Managed Claude statusLine bridge is missing"
                )
        finally:
            if installer:
                uninstaller = stage / "unins000.exe"
                if sentinel is not None:
                    assert uninstaller.is_file(), "Windows installer did not leave an uninstaller after upgrade"
                if uninstaller.is_file():
                    subprocess.run([uninstaller, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                                   cwd=cwd, env=env, timeout=120, check=True)
                    if sentinel is not None:
                        assert sentinel.read_text(encoding="utf-8") == "preserve"
                        assert json.loads(claude_config.read_text(encoding="utf-8")) == original_claude_config, (
                            "Uninstall did not remove the managed Claude hooks and restore the original statusLine"
                        )
                        settings = json.loads((data_dir / "desktop-settings.json").read_text(encoding="utf-8"))
                        assert settings["claude_statusline_bridge_enabled"] is False
    print("PASS: Windows no-Python-PATH helper, exclusive core lock and graceful shutdown")
    if installer:
        print("PASS: Windows installer upgrade, uninstall hook cleanup and data preservation")


def smoke_macos(app: Path):
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == "dev.agentmonitor.desktop"
    assert info["CFBundleShortVersionString"] == "1.3.8"
    assert info["NSLocalNetworkUsageDescription"].strip()
    assert info["NSBonjourServices"] == ["_agentmonitor._tcp"]
    assert info["LSUIElement"] is False and info["NSHighResolutionCapable"] is True
    icon_name = info.get("CFBundleIconFile", "")
    assert icon_name, "CFBundleIconFile is missing from macOS Info.plist"
    icon_file = icon_name if icon_name.endswith(".icns") else f"{icon_name}.icns"
    assert (app / "Contents/Resources" / icon_file).is_file(), f"Missing app icon resource: {icon_file}"
    assert (app / "Contents/Resources/macos-signature.txt").is_file(), (
        "Missing bundled Contents/Resources/macos-signature.txt"
    )
    assert (app / "Contents/Resources/certifi/cacert.pem").is_file(), (
        "Missing bundled Contents/Resources/certifi/cacert.pem"
    )
    with tempfile.TemporaryDirectory(prefix="Agent Monitor 测试 ") as temp:
        cwd = Path(temp)
        stage = cwd / app.name
        subprocess.run(["ditto", app, stage], check=True)
        subprocess.run(["codesign", "--verify", "--deep", "--strict", stage], check=True)
        data_dir = cwd / "Agent Monitor 数据"
        env = isolated_env(data_dir, cwd)
        smoke_hook_no_qt(stage / "Contents/MacOS/agent-monitor-hook", cwd, env, data_dir / "missing-state.json")
        smoke_core_and_hook(stage / "Contents/MacOS/AgentMonitor",
                            stage / "Contents/MacOS/agent-monitor-hook", cwd, env, data_dir)
        core = subprocess.run([stage / "Contents/MacOS/AgentMonitor", "--core", "--help"],
                              cwd=cwd, env=env, capture_output=True, timeout=12)
        assert core.returncode == 0 and b"--data-dir" in core.stdout, (
            "Frozen core dispatcher did not load", core.returncode, core.stderr,
        )
    print("PASS: macOS Info.plist, code signature, isolated helper and core dispatcher")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=("windows", "macos"))
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--installer", type=Path)
    args = parser.parse_args()
    if args.platform == "windows":
        smoke_windows(args.bundle, args.installer)
    else:
        smoke_macos(args.bundle)
