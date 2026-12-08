"""5-tier CLI binary resolution chain, LoginShellPathCapturer, and Windows shim unwrapping."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading

_LOGIN_LOCK = threading.Lock()
_LOGIN_CACHE: dict[str, tuple[str | None, str | None]] = {}
_WIN_TARGET_RE = re.compile(
    r'["\']?([^\r\n"\']*?(?:node_modules[/\\][^"\'\s\r\n]+\.(?:m?js|cjs|exe)|[A-Za-z0-9_.-]+\.exe))["\']?',
    re.I,
)

AGENT_BINARY_SPECS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "claude": (("AGENT_MONITOR_CLAUDE_BIN", "CLAUDE_BIN"), ("claude",)),
    "codex": (("AGENT_MONITOR_CODEX_BIN", "CODEX_BIN"), ("codex",)),
    "antigravity": (("AGENT_MONITOR_AGY_BIN", "AGY_BIN"), ("agy", "antigravity")),
    "workbuddy": (("AGENT_MONITOR_WORKBUDDY_BIN",), ("workbuddy",)),
    "codebuddy": (("AGENT_MONITOR_CODEBUDDY_BIN", "CODEBUDDY_BIN"), ("codebuddy", "cbc")),
    "kimi_code": (("AGENT_MONITOR_KIMI_BIN", "KIMI_BIN"), ("kimi", "kimi-code")),
    "zcode": (("AGENT_MONITOR_ZCODE_BIN",), ("zcode", "zcode-cli")),
    "qwen_code": (("AGENT_MONITOR_QWEN_BIN",), ("qwen", "qwen-code")),
    "qoder": (("AGENT_MONITOR_QODER_BIN",), ("qodercli", "qoderclicn", "qoder")),
    "deepseek_harness": (("AGENT_MONITOR_DSH_BIN",), ("dsh", "deepseek-harness")),
    "opencode": (("AGENT_MONITOR_OPENCODE_BIN",), ("opencode",)),
}


@dataclass(frozen=True)
class ProbeAttempt:
    tier: str
    binary: str
    outcome: str  # "succeeded" | "skipped" | "failed"
    reason: str = ""

    def to_public_dict(self) -> dict[str, str]:
        return {
            "tier": self.tier,
            "binary": self.binary,
            "outcome": self.outcome,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class BinaryResolution:
    agent: str
    path: str | None
    tier: str | None
    attempts: tuple[ProbeAttempt, ...]


def reset_login_shell_path_cache() -> None:
    with _LOGIN_LOCK:
        _LOGIN_CACHE.clear()


def capture_login_shell_path(
    *,
    shell: str | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 3.0,
    use_cache: bool = True,
) -> tuple[str | None, str | None]:
    """Capture user's login shell $PATH using unique sentinel + isolated process group (3s cap)."""
    if os.name == "nt":
        return None, "unsupported_os"
    eff_env = os.environ if env is None else env
    chosen_shell = (shell or eff_env.get("SHELL") or "/bin/zsh").strip()
    if not Path(chosen_shell).is_file():
        for fallback in ("/bin/zsh", "/bin/bash", "/bin/sh"):
            if Path(fallback).is_file():
                chosen_shell = fallback
                break
        else:
            return None, "shell_missing"

    if use_cache:
        with _LOGIN_LOCK:
            if chosen_shell in _LOGIN_CACHE:
                return _LOGIN_CACHE[chosen_shell]

    token = f"__AM_PATH_{secrets.token_hex(8)}__"
    cmd = f'printf "%s%s%s" "{token}" "$PATH" "{token}"'
    proc = None
    result: tuple[str | None, str | None]
    try:
        proc = subprocess.Popen(
            [chosen_shell, "-l", "-c", cmd],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**os.environ, **(env or {})},
            start_new_session=True,
        )
        out_bytes, _ = proc.communicate(timeout=timeout)
        out_text = (out_bytes or b"").decode("utf-8", errors="replace")
        start = out_text.find(token)
        end = out_text.find(token, start + len(token)) if start != -1 else -1
        if start == -1 or end == -1:
            result = (None, "sentinel_missing")
        else:
            extracted = out_text[start + len(token):end].strip()
            clean_parts = [
                seg for seg in extracted.split(os.pathsep)
                if seg and "\x00" not in seg and "\n" not in seg and "\r" not in seg
            ]
            result = (os.pathsep.join(clean_parts), None) if clean_parts else (None, "empty_path")
    except subprocess.TimeoutExpired:
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            try:
                proc.communicate(timeout=0.3)
            except Exception:
                pass
        result = (None, "timeout")
    except OSError:
        result = (None, "spawn_error")

    if use_cache:
        with _LOGIN_LOCK:
            _LOGIN_CACHE[chosen_shell] = result
    return result


def unwrap_windows_shim(shim_path: Path) -> tuple[Path, bool]:
    """Inspect a Windows `.cmd`/`.bat` wrapper to locate underlying payload and flag broken shims."""
    suffix = shim_path.suffix.lower()
    if suffix not in (".cmd", ".bat"):
        return shim_path, shim_path.is_file()
    try:
        if not shim_path.is_file() or shim_path.is_symlink():
            return shim_path, False
        raw = shim_path.read_bytes()
        if not raw or len(raw) > 32 * 1024 or b"\x00" in raw:
            return shim_path, True
        text = raw.decode("utf-8-sig", errors="replace")
    except OSError:
        return shim_path, False

    dp0 = str(shim_path.parent)
    expanded = (
        text.replace("%~dp0\\", dp0 + os.sep)
        .replace("%~dp0/", dp0 + "/")
        .replace("%~dp0", dp0)
        .replace("%dp0%\\", dp0 + os.sep)
        .replace("%dp0%/", dp0 + "/")
        .replace("%dp0%", dp0)
        .replace("$basedir/", dp0 + "/")
        .replace("$basedir", dp0)
    )
    matches = list(_WIN_TARGET_RE.finditer(expanded))
    node_matches = [m.group(1).strip() for m in matches if "node_modules" in m.group(1).lower()]
    if not node_matches:
        return shim_path, True
    for raw_target in node_matches:
        norm_target = raw_target.replace("\\", "/") if os.name != "nt" else raw_target
        cand = Path(norm_target)
        if not cand.is_absolute():
            cand = shim_path.parent / cand
        if cand.is_file():
            return cand, True
    return Path(node_matches[0]), False


def _is_forbidden_codebuddy_path(cand: Path) -> bool:
    """Reject CodeBuddy candidates that live inside a WorkBuddy.app bundle (separate products)."""
    try:
        return "WorkBuddy.app" in str(cand) or "WorkBuddy.app" in str(cand.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _is_healthy_candidate(cand: Path, platform: str, *, agent: str = "") -> bool:
    if agent == "codebuddy" and _is_forbidden_codebuddy_path(cand):
        return False
    try:
        if not cand.is_file():
            return False
        if cand.suffix.lower() in (".cmd", ".bat"):
            _, healthy = unwrap_windows_shim(cand)
            return healthy
        if platform != "win32" and os.name != "nt" and not os.access(cand, os.X_OK):
            return False
        return True
    except OSError:
        return False


def _search_in_path_str(
    binaries: tuple[str, ...], path_str: str, platform: str, *, agent: str = "",
) -> tuple[str | None, str | None, bool]:
    if not path_str:
        return None, None, False
    saw_broken_shim = False
    exts = ("", ".exe", ".cmd", ".bat") if platform == "win32" else ("", ".cmd", ".bat")
    for seg in path_str.split(os.pathsep):
        seg = seg.strip()
        if not seg:
            continue
        base = Path(seg)
        for name in binaries:
            for ext in exts:
                cand = base / (name if name.lower().endswith(ext) and ext else name + ext)
                if not cand.exists():
                    continue
                if _is_healthy_candidate(cand, platform, agent=agent):
                    return str(cand), name, saw_broken_shim
                if cand.suffix.lower() in (".cmd", ".bat"):
                    saw_broken_shim = True
    return None, None, saw_broken_shim


def _well_known_dirs(agent: str, home: Path, env: dict[str, str], platform: str) -> list[Path]:
    dirs: list[Path] = []
    if platform == "win32":
        local = Path(env.get("LOCALAPPDATA") or (home / "AppData/Local"))
        roaming = Path(env.get("APPDATA") or (home / "AppData/Roaming"))
        prog = Path(env.get("ProgramFiles") or r"C:\Program Files")
        dirs.extend([
            home / ".local/bin",
            roaming / "npm",
            local / "pnpm",
            home / ".bun/bin",
            home / ".cargo/bin",
            local / "Programs/Antigravity/resources/app/bin",
            local / "Programs/Antigravity",
            local / "Programs/Codex/resources/app/bin",
            local / "AnthropicClaude",
            local / "Programs/Qoder/bin",
            local / "Programs/Qoder CN/bin",
            local / "Programs/DeepSeek Harness/resources/app/bin",
            prog / "Antigravity/resources/app/bin",
        ])
        return dirs

    dirs.extend([
        home / ".local/bin",
        home / ".bun/bin",
        home / ".cargo/bin",
        home / ".npm-global/bin",
    ])
    nvm_versions = home / ".nvm/versions/node"
    try:
        if nvm_versions.is_dir():
            for ver_dir in sorted(nvm_versions.iterdir(), reverse=True)[:3]:
                if (ver_dir / "bin").is_dir():
                    dirs.append(ver_dir / "bin")
    except OSError:
        pass
    if platform == "darwin":
        for app_root in (Path("/Applications"), home / "Applications"):
            dirs.extend([
                app_root / "Antigravity.app/Contents/Resources/app/bin",
                app_root / "Codex.app/Contents/Resources/app/bin",
                app_root / "Codex.app/Contents/MacOS",
                app_root / "Claude.app/Contents/Resources",
                app_root / "Qoder.app/Contents/Resources/app/bin",
                app_root / "DeepSeek Harness.app/Contents/Resources/app/bin",
            ])
        dirs.extend([Path("/opt/homebrew/bin"), Path("/usr/local/bin")])
    else:
        dirs.extend([Path("/usr/local/bin"), Path("/snap/bin")])
    return dirs


def resolve_agent_binary(
    agent: str,
    *,
    home: Path | None = None,
    env: dict[str, str] | None = None,
    platform: str | None = None,
    allow_login_shell: bool | None = None,
) -> BinaryResolution:
    """5-level binary resolution: env_override -> login_shell -> process_path -> well_known -> system_default."""
    spec = AGENT_BINARY_SPECS.get(agent)
    if spec is None:
        return BinaryResolution(agent, None, None, ())
    env_keys, binaries = spec
    plat = sys.platform if platform is None else platform
    eff_env = os.environ if env is None else env
    base_home = Path(home) if home is not None else Path.home()
    hermetic_test = plat == "test"
    attempts: list[ProbeAttempt] = []

    # Tier 1: Explicit binary env vars + explicit env["PATH"]
    for key in env_keys:
        val = (eff_env.get(key) or "").strip()
        if not val:
            continue
        cand = Path(val).expanduser()
        if _is_healthy_candidate(cand, plat, agent=agent):
            attempts.append(ProbeAttempt("env_override", binaries[0], "succeeded", key))
            return BinaryResolution(agent, str(cand), "env_override", tuple(attempts))
        attempts.append(ProbeAttempt("env_override", binaries[0], "failed", f"{key}_invalid"))

    explicit_path = eff_env.get("PATH")
    if explicit_path is not None:
        found, bin_name, broken = _search_in_path_str(binaries, explicit_path, plat, agent=agent)
        if found and bin_name:
            attempts.append(ProbeAttempt("process_path", bin_name, "succeeded", "broken_shim_skipped" if broken else "ok"))
            return BinaryResolution(agent, found, "process_path", tuple(attempts))
        attempts.append(ProbeAttempt("process_path", binaries[0], "failed", "broken_shim" if broken else "not_in_path"))

    if hermetic_test:
        return BinaryResolution(agent, None, None, tuple(attempts))

    # Tier 2: LoginShellPathCapturer (macOS / Linux GUI launches)
    use_login = (plat != "win32" and os.name != "nt") if allow_login_shell is None else allow_login_shell
    if use_login:
        login_path, err = capture_login_shell_path(env=eff_env)
        if login_path:
            found, bin_name, broken = _search_in_path_str(binaries, login_path, plat, agent=agent)
            if found and bin_name:
                attempts.append(ProbeAttempt("login_shell_path", bin_name, "succeeded", "ok"))
                return BinaryResolution(agent, found, "login_shell_path", tuple(attempts))
            attempts.append(ProbeAttempt("login_shell_path", binaries[0], "failed", "broken_shim" if broken else "not_found"))
        else:
            attempts.append(ProbeAttempt("login_shell_path", binaries[0], "skipped", err or "unavailable"))

    # Tier 3: Process os.environ PATH (if caller passed custom env without PATH)
    if explicit_path is None:
        proc_path = os.environ.get("PATH", "")
        found, bin_name, broken = _search_in_path_str(binaries, proc_path, plat, agent=agent)
        if found and bin_name:
            attempts.append(ProbeAttempt("process_path", bin_name, "succeeded", "ok"))
            return BinaryResolution(agent, found, "process_path", tuple(attempts))
        attempts.append(ProbeAttempt("process_path", binaries[0], "failed", "broken_shim" if broken else "not_found"))

    # Tier 4: Well-known paths & App Bundles
    wk_path = os.pathsep.join(str(p) for p in _well_known_dirs(agent, base_home, eff_env, plat))
    found, bin_name, broken = _search_in_path_str(binaries, wk_path, plat, agent=agent)
    if found and bin_name:
        attempts.append(ProbeAttempt("well_known", bin_name, "succeeded", "ok"))
        return BinaryResolution(agent, found, "well_known", tuple(attempts))
    attempts.append(ProbeAttempt("well_known", binaries[0], "failed", "broken_shim" if broken else "not_found"))

    # Tier 5: System default path
    sys_def = os.defpath or ("/usr/bin:/bin" if plat != "win32" else r"C:\Windows\System32")
    found, bin_name, _ = _search_in_path_str(binaries, sys_def, plat, agent=agent)
    if found and bin_name:
        attempts.append(ProbeAttempt("system_default", bin_name, "succeeded", "ok"))
        return BinaryResolution(agent, found, "system_default", tuple(attempts))
    attempts.append(ProbeAttempt("system_default", binaries[0], "failed", "not_found"))
    return BinaryResolution(agent, None, None, tuple(attempts))
