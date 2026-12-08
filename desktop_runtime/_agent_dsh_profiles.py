"""Profile-isolated bridge scanning, version check, and v1.0.1 root-patch migration for DSH."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from platform_adapters.atomic_fs import atomic_write, timestamped_backup

from ._agent_dsh_discovery import (
    decode_win_subprocess_bytes,
    discover_dsh_homes,
    discover_valid_cordis_profiles,
    resolve_windows_system32_tool,
)
from ._agent_hooks import plain_file, read_raw_file
from ._agent_hooks_dsh import (
    DSH_BRIDGE_PKG,
    DSH_PATCH_FILENAME,
    inspect_dsh_cordis_patch,
    rewrite_dsh_cordis_patch,
)

_SEMVER_RE = re.compile(r"^v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)(?:\+[0-9A-Za-z.-]+)?$")
_INLINE_SEMVER_RE = re.compile(r"\bv?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\b")
_SHIM_SCRIPT_PATH_RE = re.compile(r'["\']?([^\r\n"\']*?node_modules[/\\]@deepseek-ai[/\\][^"\'\s\r\n]+)["\']?', re.I)
_CREATE_NO_WINDOW = 0x08000000
_CLI_VERSION_CACHE: dict[tuple[str, int], str | None] = {}
_INCOMPATIBLE_001_RE = re.compile(r"^v?0\.0\.1(?:$|[-.+])")
_DSH_CORE_PKG_NAMES = frozenset({
    "@deepseek-ai/dsh",
    "@deepseek-ai/dsh-cli",
    "@deepseek-ai/dsh-desktop",
    "deepseek-harness",
    "dsh",
})


@dataclass(frozen=True)
class DshBridgeScan:
    dsh_version: str | None
    compatible_profiles: tuple[tuple[str, Path], ...]
    incompatible_profiles: tuple[tuple[str, str], ...]
    observer_profiles: tuple[tuple[str, Path], ...] = ()


def normalize_semver(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lstrip("^~=")
    matched = _SEMVER_RE.match(cleaned)
    return matched.group(1) if matched else None


def is_incompatible_dsh_bridge_version(version: object) -> bool:
    if not isinstance(version, str) or not version.strip():
        return False
    return bool(_INCOMPATIBLE_001_RE.match(version.strip()))


def _read_pkg_json(path: Path) -> dict | None:
    try:
        if not plain_file(path):
            return None
        raw = path.read_bytes()
        if len(raw) > 256 * 1024:
            return None
        doc = json.loads(raw.decode("utf-8-sig"))
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def _extract_dsh_pkg_version(pkg_json_path: Path) -> str | None:
    doc = _read_pkg_json(pkg_json_path)
    if not doc:
        return None
    name = str(doc.get("name") or "").strip().lower()
    ver = normalize_semver(doc.get("version"))
    if ver and (name in _DSH_CORE_PKG_NAMES or name.startswith("@deepseek-ai/dsh")):
        return ver
    deps = doc.get("dependencies")
    if isinstance(deps, dict):
        for dep_name in ("@deepseek-ai/dsh", "@deepseek-ai/dsh-cli", "@deepseek-ai/dsh-core"):
            dep_ver = normalize_semver(deps.get(dep_name))
            if dep_ver:
                return dep_ver
    return None


def _probe_shim_script_targets(shim_path: Path) -> list[Path]:
    try:
        if not plain_file(shim_path):
            return []
        raw = shim_path.read_bytes()
        if not raw or len(raw) > 32 * 1024 or b"\x00" in raw:
            return []
        text = raw.decode("utf-8-sig", errors="replace")
    except Exception:
        return []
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
    targets: list[Path] = []
    for match in _SHIM_SCRIPT_PATH_RE.finditer(expanded):
        raw_target = match.group(1).strip()
        if not raw_target:
            continue
        cand = Path(raw_target)
        if not cand.is_absolute():
            cand = shim_path.parent / cand
        targets.append(cand)
    return targets


def _probe_cli_version_subprocess(bin_path: Path, env: dict[str, str]) -> str | None:
    try:
        st = bin_path.stat()
    except OSError:
        return None
    cache_key = (str(bin_path), st.st_mtime_ns)
    if cache_key in _CLI_VERSION_CACHE:
        return _CLI_VERSION_CACHE[cache_key]
    suffix = bin_path.suffix.lower()
    if os.name == "nt" and suffix in (".cmd", ".bat"):
        comspec = (env.get("COMSPEC") or os.environ.get("COMSPEC") or "").strip()
        if not comspec or not Path(comspec).is_absolute():
            comspec = resolve_windows_system32_tool("cmd.exe", env)
        argv = [comspec, "/d", "/c", str(bin_path), "--version"]
    elif suffix in (".cmd", ".bat"):
        # Allow cross-platform unit tests to verify .cmd shim version parsing on POSIX
        try:
            text = bin_path.read_bytes()[:2048].decode("utf-8-sig", errors="replace")
        except Exception:
            text = ""
        m = _INLINE_SEMVER_RE.search(text)
        ver = normalize_semver(m.group(1)) if m else None
        _CLI_VERSION_CACHE[cache_key] = ver
        return ver
    else:
        argv = [str(bin_path), "--version"]
    run_kw: dict = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "timeout": 1.2,
        "env": {**os.environ, **env},
    }
    if os.name == "nt":
        run_kw["creationflags"] = _CREATE_NO_WINDOW
    ver = None
    try:
        proc = subprocess.run(argv, **run_kw)
        out = decode_win_subprocess_bytes((proc.stdout or b"")[:512]).strip()
        if proc.returncode == 0 and out:
            m = _INLINE_SEMVER_RE.search(out.splitlines()[0])
            if m:
                ver = normalize_semver(m.group(1))
    except Exception:
        ver = None
    if len(_CLI_VERSION_CACHE) > 32:
        _CLI_VERSION_CACHE.clear()
    _CLI_VERSION_CACHE[cache_key] = ver
    return ver


def detect_dsh_cli_version(
    dsh_home: Path, home: Path, env: dict[str, str], *, platform: str = "", app_roots=None,
) -> str | None:
    """Read-only version discovery for local `dsh` CLI or DeepSeek Harness desktop bundle."""
    override = normalize_semver(env.get("AGENT_MONITOR_DSH_VERSION"))
    if override:
        return override

    search_path = env.get("PATH", os.defpath)
    rel_candidates = (
        Path("package.json"),
        Path("node_modules/@deepseek-ai/dsh/package.json"),
        Path("node_modules/@deepseek-ai/dsh-cli/package.json"),
        Path("lib/node_modules/@deepseek-ai/dsh/package.json"),
        Path("lib/node_modules/@deepseek-ai/dsh-cli/package.json"),
    )
    found_binaries: list[Path] = []
    for binary in ("dsh", "deepseek-harness", "dsh.cmd", "dsh.bat", "dsh.exe"):
        found = shutil.which(binary, path=search_path)
        if not found and search_path and binary.endswith((".cmd", ".bat")):
            for seg in search_path.split(os.pathsep):
                cand_bin = Path(seg) / binary
                if plain_file(cand_bin):
                    found = str(cand_bin)
                    break
        if not found:
            continue
        start = Path(found)
        if start not in found_binaries:
            found_binaries.append(start)
        try:
            resolved = start.resolve()
        except OSError:
            resolved = start
        anchors = [start.parent, resolved.parent]
        for shim_target in _probe_shim_script_targets(start):
            anchors.append(shim_target.parent)
        for anchor in anchors:
            anc = anchor
            for _ in range(5):
                for rel in rel_candidates:
                    ver = _extract_dsh_pkg_version(anc / rel)
                    if ver:
                        return ver
                if anc.parent == anc:
                    break
                anc = anc.parent

    if platform == "darwin":
        roots = app_roots if app_roots is not None else (Path("/Applications"), home / "Applications")
        for root in roots:
            for app_name in ("DeepSeek Harness.app", "DSH.app"):
                ver = _extract_dsh_pkg_version(root / app_name / "Contents/Resources/app/package.json")
                if ver:
                    return ver
    elif platform == "win32":
        local_app = Path(env.get("LOCALAPPDATA") or (home / "AppData/Local"))
        prog_files = Path(env.get("PROGRAMFILES") or r"C:\Program Files")
        for candidate in (
            local_app / "Programs/DeepSeek Harness/resources/app/package.json",
            prog_files / "DeepSeek Harness/resources/app/package.json",
            local_app / "Programs/dsh-desktop/resources/app/package.json",
        ):
            ver = _extract_dsh_pkg_version(candidate)
            if ver:
                return ver

    profiles_dir = dsh_home / "profiles"
    try:
        if profiles_dir.is_dir():
            for prof in sorted(profiles_dir.iterdir(), key=lambda p: p.name):
                if not prof.is_dir() or prof.name.startswith("."):
                    continue
                ver = _extract_dsh_pkg_version(prof / "package.json")
                if ver:
                    return ver
    except OSError:
        pass
    for bin_path in found_binaries:
        ver = _probe_cli_version_subprocess(bin_path, env)
        if ver:
            return ver
    return None


def scan_dsh_profiles(
    dsh_home: Path, home: Path, env: dict[str, str], *, platform: str = "", app_roots=None,
) -> DshBridgeScan:
    """Scan $DSH_HOME/profiles/* for @deepseek-ai/dsh-hooks-claude-code and classify compatibility."""
    dsh_ver = detect_dsh_cli_version(dsh_home, home, env, platform=platform, app_roots=app_roots)
    compatible: list[tuple[str, Path]] = []
    incompatible: list[tuple[str, str]] = []
    rel_dir = Path("node_modules") / DSH_BRIDGE_PKG
    profiles_dir = dsh_home / "profiles"
    try:
        entries = sorted(profiles_dir.iterdir(), key=lambda p: p.name) if profiles_dir.is_dir() else []
    except OSError:
        entries = []

    for prof in entries:
        try:
            if not prof.is_dir() or prof.is_symlink() or prof.name.startswith("."):
                continue
            pkg_dir = prof / rel_dir
            pkg_file = pkg_dir / "package.json"
            if plain_file(pkg_file):
                doc = _read_pkg_json(pkg_file)
                if doc is None:
                    continue
                raw_ver = doc.get("version")
                if is_incompatible_dsh_bridge_version(raw_ver):
                    incompatible.append((prof.name, str(raw_ver).strip()))
                else:
                    compatible.append((prof.name, prof / DSH_PATCH_FILENAME))
            elif pkg_dir.is_dir():
                compatible.append((prof.name, prof / DSH_PATCH_FILENAME))
        except OSError:
            continue

    all_homes = [dsh_home]
    for extra_home in discover_dsh_homes(home, env, platform=platform):
        if extra_home not in all_homes:
            all_homes.append(extra_home)
    observer_profs = discover_valid_cordis_profiles(all_homes)

    return DshBridgeScan(
        dsh_version=dsh_ver,
        compatible_profiles=tuple(compatible),
        incompatible_profiles=tuple(incompatible),
        observer_profiles=tuple(observer_profs),
    )


def build_dsh_plugin_command(dsh_version: str | None, *, profile: str = "web") -> str:
    ver_tag = dsh_version if dsh_version else "<你的dsh版本号>"
    return f"dsh plugin --profile {profile} add {DSH_BRIDGE_PKG}@{ver_tag}"


def format_dsh_connected_guidance(mode: str, scan: DshBridgeScan, *, recent: bool = False, profile_names: tuple[str, ...] = ()) -> tuple[str, str]:
    """Return (guidance_text, optional_copy_command) for connected DeepSeek Harness cards."""
    if mode == "dsh_observer":
        names = ", ".join(profile_names or tuple(n for n, _ in scan.observer_profiles)) or "default"
        lead = "已收到实时活动 · " if recent else ""
        return (
            f"{lead}已为 Profile ({names}) 自动部署内置只读 Cordis 观察插件（支持实时会话、审批等待与问题回复，其余模式同时享有免插件只读监控）。",
            "",
        )
    if mode == "passive_projcache":
        if scan.incompatible_profiles:
            prof_name, bad_ver = scan.incompatible_profiles[0]
            cmd = build_dsh_plugin_command(scan.dsh_version, profile=prof_name)
            return (
                f"已开启免插件只读监控（覆盖 Web / Desktop / CLI）。检测到 Profile '{prof_name}' "
                f"装有旧版不兼容插件 {bad_ver}（已跳过注入以防崩溃），如需实时 Hook 增强请升级对应版本。",
                cmd,
            )
        cmd = build_dsh_plugin_command(scan.dsh_version, profile="web")
        lead = (
            "已收到实时活动 · 免插件只读监控中（覆盖 Web / Desktop / CLI）。"
            if recent
            else "已开启免插件只读监控（覆盖 Web / Desktop / CLI 会话与回复状态）。"
        )
        if scan.compatible_profiles:
            names = ", ".join(name for name, _ in scan.compatible_profiles)
            return (
                f"{lead}检测到 Profile ({names}) 已安装兼容桥接插件，可点击「修复」启用实时工具级 Hook 增强。",
                "",
            )
        return (
            lead + "如需实时工具级活动增强，可按需为指定 Profile 安装同版本桥接插件（安装后点击「检查接入」→「修复」）：",
            cmd,
        )

    names = ", ".join(name for name, _ in scan.compatible_profiles) or "web"
    lead = "已收到实时活动 · " if recent else ""
    if scan.incompatible_profiles:
        bad_prof, bad_ver = scan.incompatible_profiles[0]
        cmd = build_dsh_plugin_command(scan.dsh_version, profile=bad_prof)
        return (
            f"{lead}已为 Profile ({names}) 启用实时 Hook 增强（其余模式由免插件只读监控覆盖）；"
            f"已跳过不兼容旧插件 Profile '{bad_prof}' ({bad_ver})。",
            cmd,
        )
    return (
        f"{lead}已为 Profile ({names}) 启用实时 Hook 增强，其余模式同时享有免插件只读监控。",
        "",
    )


def clean_legacy_root_cordis_patch(
    root_patch_path: Path, hooks_path: Path, *, legacy_record: dict | None = None,
    allow_tampered: bool = False,
) -> bool:
    """Losslessly remove v1.0.1 global $DSH_HOME/cordis.patch.yml block if owned by this instance."""
    raw = read_raw_file(root_patch_path)
    if raw is None:
        return False
    owned_legacy = isinstance(legacy_record, dict) and legacy_record.get("path") == str(root_patch_path)
    try:
        patch_state, _ = inspect_dsh_cordis_patch(raw, hooks_path)
    except Exception:
        if owned_legacy and not allow_tampered:
            raise
        return False
    if patch_state == "missing":
        return False
    if patch_state != "exact" and not owned_legacy:
        return False
    restore_empty = bool(legacy_record.get("patch_empty_seq")) if isinstance(legacy_record, dict) else False
    new_bytes, changed = rewrite_dsh_cordis_patch(
        raw,
        hooks_path,
        install=False,
        allow_replace_tampered=allow_tampered,
        restore_empty_seq=restore_empty,
    )
    if not changed:
        return False
    timestamped_backup(root_patch_path)
    if not new_bytes.strip():
        root_patch_path.unlink(missing_ok=True)
    else:
        atomic_write(root_patch_path, new_bytes)
    return True
