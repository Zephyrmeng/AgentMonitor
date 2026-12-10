"""Extended multi-agent hook helpers, policy checks, and ZCode/Antigravity/Claude safeguards."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 fallback
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

_MAX_POLICY_BYTES = 1024 * 1024
_AM_MARKERS = (
    "collector/hook_cli.py",
    "collector.hook_cli",
    "agent-monitor-hook",
    "--hook-helper",
    "_hook_script.py",
    "desktop_runtime.hook_entry",
)
_CODEX_MATCHER_EVENTS = frozenset({
    "PreToolUse", "PermissionRequest", "PostToolUse", "PreCompact", "PostCompact",
    "SessionStart", "SessionEnd", "SubagentStart", "SubagentStop",
})
_CODEX_SHORT_TIMEOUT_EVENTS = frozenset({"SessionEnd", "Interrupt"})

PERMISSION_CONTROL_TIMEOUT = 120
PERMISSION_CONTROL_WAIT_SEC = 115

_ENCODED_COMMAND = re.compile(r"(-EncodedCommand\s+)([A-Za-z0-9+/=]+)\s*$", re.IGNORECASE)


def _insert_before_anchor(command: str, inserted: str, anchor: str) -> str:
    index = command.find(anchor)
    if index < 0:
        return command + inserted
    return command[:index] + inserted + command[index:]


def with_control_wait_arg(command: str, wait_sec: int = PERMISSION_CONTROL_WAIT_SEC) -> str:
    """Add `--control-wait-sec` to an observer command while preserving its fail-open tail."""
    if not isinstance(command, str) or "--control-wait-sec" in command:
        return command
    wait = int(wait_sec)
    match = _ENCODED_COMMAND.search(command)
    if match:
        try:
            script = base64.b64decode(match[2]).decode("utf-16-le")
        except (ValueError, UnicodeDecodeError):
            return command
        if "--control-wait-sec" in script:
            return command
        script = _insert_before_anchor(script, f" '--control-wait-sec' '{wait}'", " 2>$null")
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        return command[:match.start(2)] + encoded + command[match.end(2):]
    return _insert_before_anchor(command, f" --control-wait-sec {wait}", " 2>/dev/null")


def upgrade_codex_permission_group(
    group: dict, *, timeout: int = PERMISSION_CONTROL_TIMEOUT, permission_command: str | None = None,
) -> dict:
    """Copy a Codex `PermissionRequest` group with an explicit longer observer timeout."""
    upgraded = dict(group)
    hooks = [dict(hook) if isinstance(hook, dict) else hook for hook in group.get("hooks") or []]
    hooks[0]["timeout"] = int(timeout)
    if permission_command is not None:
        hooks[0]["command"] = permission_command
    upgraded["hooks"] = hooks
    return upgraded


def _read_regular_small(path: Path, *, limit: int = _MAX_POLICY_BYTES) -> bytes | None:
    try:
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_size > limit:
            os.close(fd)
            return None
        fh = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with fh:
        return fh.read(limit + 1)


def is_agent_monitor_command(command: object) -> bool:
    if not isinstance(command, str) or not command.strip():
        return False
    if match := _ENCODED_COMMAND.search(command):
        try:
            command = base64.b64decode(match[2], validate=True).decode("utf-16-le")
        except (ValueError, UnicodeDecodeError):
            return False
    norm = command.replace("\\", "/")
    return any(marker in norm for marker in _AM_MARKERS)


def has_active_legacy_antigravity_group(doc: dict) -> bool:
    """Detect an active manual `agent_monitor` group whose commands belong to Agent Monitor."""
    legacy = doc.get("agent_monitor")
    if not isinstance(legacy, dict) or legacy.get("enabled") is False:
        return False
    for key, value in legacy.items():
        if key == "enabled" or not isinstance(value, list):
            continue
        for item in value:
            if not isinstance(item, dict):
                continue
            if is_agent_monitor_command(item.get("command")):
                return True
            sub_hooks = item.get("hooks")
            if isinstance(sub_hooks, list) and any(
                isinstance(h, dict) and is_agent_monitor_command(h.get("command")) for h in sub_hooks
            ):
                return True
    return False


def zcode_process_handler(helper: list[str], state_file: Path) -> dict:
    """Build ZCode's native type='process' observer handler (no shell wrapper needed)."""
    if not helper:
        raise ValueError("Hook helper executable is missing.")
    return {
        "type": "process",
        "command": str(helper[0]),
        "args": [*helper[1:], "--source", "zcode", "--state", str(state_file)],
        "enabled": True,
        "timeoutMs": 2000,
        "onError": "allow",
    }


def zcode_command_token(handler: dict) -> str:
    """Stable canonical string representing a ZCode process handler for ownership digests."""
    return json.dumps([handler["command"], *handler["args"]], ensure_ascii=False, separators=(",", ":"))


def codex_requirements_paths(platform: str, env: dict[str, str]) -> list[Path]:
    paths: list[Path] = []
    override = (env.get("AGENT_MONITOR_CODEX_REQUIREMENTS") or "").strip()
    if override:
        paths.append(Path(override).expanduser())
        return paths
    if platform == "test":
        return []
    if platform == "win32":
        program_data = env.get("ProgramData") or env.get("PROGRAMDATA") or r"C:\ProgramData"
        paths.append(Path(program_data) / "OpenAI" / "Codex" / "requirements.toml")
    else:
        paths.append(Path("/etc/codex/requirements.toml"))
    return paths


def codex_managed_hooks_only(platform: str, env: dict[str, str]) -> bool:
    if tomllib is None:
        return False
    for path in codex_requirements_paths(platform, env):
        raw = _read_regular_small(path)
        if not raw or len(raw) > _MAX_POLICY_BYTES:
            continue
        try:
            doc = tomllib.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError):
            continue
        if isinstance(doc, dict):
            if doc.get("allow_managed_hooks_only") is True:
                return True
            hooks_sec = doc.get("hooks")
            if isinstance(hooks_sec, dict) and hooks_sec.get("allow_managed_hooks_only") is True:
                return True
    return False


def claude_managed_settings_paths(platform: str, env: dict[str, str]) -> list[Path]:
    override = (env.get("AGENT_MONITOR_CLAUDE_MANAGED_SETTINGS") or "").strip()
    if override:
        return [Path(override).expanduser()]
    if platform == "test":
        return []
    if platform == "darwin":
        return [Path("/Library/Application Support/ClaudeCode/managed-settings.json")]
    if platform == "win32":
        program_data = env.get("ProgramData") or env.get("PROGRAMDATA") or r"C:\ProgramData"
        return [Path(program_data) / "ClaudeCode" / "managed-settings.json"]
    return [Path("/etc/claude-code/managed-settings.json")]


def claude_managed_policy_blocked(platform: str, env: dict[str, str]) -> bool:
    for path in claude_managed_settings_paths(platform, env):
        raw = _read_regular_small(path)
        if not raw or len(raw) > _MAX_POLICY_BYTES:
            continue
        try:
            doc = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(doc, dict) and (
            doc.get("disableAllHooks") is True or doc.get("allowManagedHooksOnly") is True
        ):
            return True
    return False


def normalize_codex_handler_for_hash(event: str, group: dict) -> dict:
    """Normalize a Codex hook group matching codex-rs NormalizedHookIdentity rules."""
    handler = dict(group["hooks"][0])
    handler.pop("commandWindows", None)
    handler.pop("command_windows", None)
    handler["async"] = bool(handler.get("async", False))
    timeout = handler.get("timeout")
    if event in _CODEX_SHORT_TIMEOUT_EVENTS:
        if type(timeout) is int:
            handler["timeout"] = max(1, min(3, timeout))
        else:
            handler["timeout"] = 1
    elif timeout is None:
        handler["timeout"] = 600
    if handler.get("additionalContextLimit") == 2500:
        handler.pop("additionalContextLimit", None)
    cleaned = {k: v for k, v in handler.items() if v is not None}
    event_key = "".join("_" + ch.lower() if ch.isupper() and i > 0 else ch.lower() for i, ch in enumerate(event))
    declaration: dict = {"event_name": event_key, "hooks": [cleaned]}
    matcher = group.get("matcher")
    if event in _CODEX_MATCHER_EVENTS and isinstance(matcher, str) and matcher:
        declaration["matcher"] = matcher
    return declaration


def detect_cli_or_data_dir(
    agent: str, path: Path, home: Path, env: dict[str, str], *, platform: str = "test",
) -> bool:
    from platform_adapters._shell_path import resolve_agent_binary

    search_path = env.get("PATH", os.defpath)
    resolved = resolve_agent_binary(agent, home=home, env=env, platform=platform)
    if resolved.path:
        return True
    if agent == "antigravity":
        if shutil.which("agy", path=search_path) or shutil.which("antigravity", path=search_path):
            return True
        if any((home / rel).is_dir() for rel in (".gemini/antigravity", ".gemini/antigravity-cli", ".gemini/antigravity-ide")):
            return True
        if platform != "test":
            from ._agent_antigravity_ops import probe_antigravity_desktop_daemons
            if probe_antigravity_desktop_daemons(home).get("daemon_files_found", 0):
                return True
        return False
    if agent == "claude":
        return bool(shutil.which("claude", path=search_path) or (home / ".local/bin/claude").is_file())
    if agent == "codex":
        return bool(path.with_name("config.toml").exists() or shutil.which("codex", path=search_path))
    if agent == "workbuddy":
        return path.parent.is_dir()
    if agent == "codebuddy":
        if path.parent.is_dir():
            return True
        candidates = [
            *(Path(p) for p in (shutil.which("codebuddy", path=search_path), shutil.which("cbc", path=search_path)) if p),
            home / ".local/bin/codebuddy",
        ]
        for cand in candidates:
            try:
                if (
                    cand.is_file()
                    and "WorkBuddy.app" not in str(cand)
                    and "WorkBuddy.app" not in str(cand.resolve())
                ):
                    return True
            except (OSError, RuntimeError, ValueError):
                continue
        return False
    if agent == "kimi_code":
        return bool(path.parent.is_dir() or shutil.which("kimi", path=search_path))
    if agent == "zcode":
        return bool((home / ".zcode").is_dir() or path.parent.is_dir() or shutil.which("zcode", path=search_path))
    if agent == "qwen_code":
        return bool(path.parent.is_dir() or shutil.which("qwen", path=search_path))
    if agent == "qoder":
        return bool(
            path.parent.is_dir()
            or (home / ".qoder").is_dir()
            or (home / ".qoder-cn").is_dir()
            or shutil.which("qodercli", path=search_path)
            or shutil.which("qoderclicn", path=search_path)
            or shutil.which("qoder", path=search_path)
        )
    if agent == "deepseek_harness":
        if (
            path.parent.is_dir()
            or (home / ".dsh").is_dir()
            or (home / ".dsh-beta").is_dir()
            or shutil.which("dsh", path=search_path)
            or shutil.which("deepseek-harness", path=search_path)
        ):
            return True
        if platform != "test":
            try:
                from ._agent_dsh_discovery import discover_dsh_homes
                return any(p.is_dir() for p in discover_dsh_homes(home, env, platform=platform))
            except Exception:
                return False
    return False


def check_agent_policy_conflict(agent: str, doc: dict, *, platform: str, env: dict[str, str]) -> str | None:
    """Return a user-facing conflict message if agent policy blocks managed hooks, else None."""
    if agent == "claude":
        if doc.get("disableAllHooks") is True or doc.get("allowManagedHooksOnly") is True:
            return "Claude Code settings disable user hooks. Check the agent's hook policy."
        if claude_managed_policy_blocked(platform, env):
            return "Claude Code managed policy disables user hooks. Check managed-settings.json."
    elif agent == "workbuddy":
        if doc.get("disableAllHooks") is True or doc.get("allowManagedHooksOnly") is True:
            return "WorkBuddy settings disable user hooks. Check ~/.workbuddy/settings.json."
    elif agent == "codebuddy":
        if doc.get("disableAllHooks") is True or doc.get("allowManagedHooksOnly") is True:
            return "CodeBuddy settings disable user hooks. Check ~/.codebuddy/settings.json."
    elif agent == "qwen_code":
        if doc.get("disableAllHooks") is True:
            return "Qwen Code settings disable user hooks (disableAllHooks=true)."
    elif agent == "qoder":
        if doc.get("disableAllHooks") is True or doc.get("allowManagedHooksOnly") is True:
            return "Qoder settings disable user hooks. Check ~/.qoder/settings.json."
    elif agent == "zcode":
        hooks = doc.get("hooks")
        if isinstance(hooks, dict) and hooks.get("enabled") is False:
            return "ZCode settings disable hooks (hooks.enabled=false). Enable hooks in ~/.zcode/cli/config.json."
    elif agent == "antigravity":
        if has_active_legacy_antigravity_group(doc):
            return (
                "An active manual 'agent_monitor' hook group exists in hooks.json and would duplicate events "
                "with 'agent_monitor_desktop'. Remove the manual group before enabling desktop hooks."
            )
    return None


def resolve_multi_env_dir(home: Path, env: dict[str, str], keys: tuple[str, ...], default: str, resolver) -> Path:
    for key in keys:
        val = env.get(key)
        if val:
            return resolver(home, val, default, env)
    return home / default


def resolve_qoder_config_dir(
    home: Path, env: dict[str, str], resolver=None, *, prefer_cn: bool = False,
) -> Path:
    """Resolve Qoder / Qoder CN config dir via env overrides or installed ~/.qoder / ~/.qoder-cn."""
    env_keys = (
        ("QODERCN_CONFIG_DIR", "QODER_CONFIG_DIR", "QODER_HOME")
        if prefer_cn else ("QODER_CONFIG_DIR", "QODERCN_CONFIG_DIR", "QODER_HOME")
    )
    default_rel = ".qoder-cn" if prefer_cn else ".qoder"
    for key in env_keys:
        val = (env.get(key) or "").strip()
        if val:
            return resolver(home, val, default_rel, env) if resolver is not None else Path(val).expanduser()
    intl, cn = home / ".qoder", home / ".qoder-cn"
    if prefer_cn:
        return cn
    if (intl / "settings.json").exists():
        return intl
    if (cn / "settings.json").exists():
        return cn
    if intl.is_dir():
        return intl
    if cn.is_dir():
        return cn
    search_path = env.get("PATH", os.defpath)
    if shutil.which("qoderclicn", path=search_path) and not (
        shutil.which("qodercli", path=search_path) or shutil.which("qoder", path=search_path)
    ):
        return cn
    return intl


AGENT_ALIASES = {
    "claude": "claude_code", "claude_code": "claude_code",
    "codex": "codex", "codex_cli": "codex", "codex_desktop": "codex",
    "antigravity": "antigravity", "workbuddy": "workbuddy",
    "codebuddy": "codebuddy", "cbc": "codebuddy",
    "kimi": "kimi_code", "kimi_code": "kimi_code", "zcode": "zcode",
    "qwen": "qwen_code", "qcode": "qwen_code", "qwen_code": "qwen_code",
    "qoder": "qoder", "qoder_cli": "qoder", "qoder-cn": "qoder",
    "qoder_cn": "qoder", "qodercn": "qoder", "qoderclicn": "qoder",
    "dsh": "deepseek_harness", "deepseek": "deepseek_harness",
    "deepseek-harness": "deepseek_harness", "deepseek_harness": "deepseek_harness",
}
_QODER_CN_ALIASES = frozenset({"qoder-cn", "qoder_cn", "qodercn", "qoderclicn"})
_DEFAULT_TARGETS = {
    "claude_code": (("CLAUDE_CONFIG_DIR",), ".claude", "settings.json"),
    "codex": (("CODEX_HOME",), ".codex", "hooks.json"),
    "antigravity": ((), ".gemini/config", "hooks.json"),
    "workbuddy": (("WORKBUDDY_CONFIG_DIR",), ".workbuddy", "settings.json"),
    "codebuddy": (("CODEBUDDY_CONFIG_DIR",), ".codebuddy", "settings.json"),
    "kimi_code": (("KIMI_CODE_HOME",), ".kimi-code", "config.toml"),
    "zcode": (("ZCODE_CONFIG_DIR",), ".zcode/cli", "config.json"),
    "qwen_code": (("QWEN_RUNTIME_DIR", "QWEN_HOME"), ".qwen", "settings.json"),
    "qoder": (("QODER_CONFIG_DIR", "QODERCN_CONFIG_DIR", "QODER_HOME"), ".qoder", "settings.json"),
    "deepseek_harness": (("AGENT_MONITOR_DSH_DIR", "DSH_HOME"), ".dsh", "cordis.patch.yml"),
}


def normalize_installer_agent(agent: str) -> str:
    key = AGENT_ALIASES.get(agent.strip().lower()) if isinstance(agent, str) else None
    if key is None:
        raise ValueError(f"Unsupported agent: {agent}")
    return key


def resolve_default_agent_target(agent: str, *, home: Path | None = None, env: dict[str, str] | None = None) -> Path:
    canonical = normalize_installer_agent(agent)
    base_home, source_env = Path(home) if home is not None else Path.home(), os.environ if env is None else env
    if canonical == "qoder":
        prefer_cn = isinstance(agent, str) and agent.strip().lower() in _QODER_CN_ALIASES
        return resolve_qoder_config_dir(base_home, source_env, prefer_cn=prefer_cn) / "settings.json"
    env_keys, rel_dir, filename = _DEFAULT_TARGETS[canonical]
    for key in env_keys:
        if val := source_env.get(key, "").strip():
            return Path(val).expanduser() / filename
    return base_home / rel_dir / filename
