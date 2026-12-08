"""Hook formats and trust verification for all 9 supported local agents."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat

from ._agent_hooks_dsh import DSH_EVENTS, DSH_MATCHERS
from ._agent_hooks_extended import (
    PERMISSION_CONTROL_TIMEOUT,
    PERMISSION_CONTROL_WAIT_SEC,
    codex_managed_hooks_only,
    normalize_codex_handler_for_hash,
    with_control_wait_arg,
    zcode_process_handler,
)
from ._agent_hooks_toml import KIMI_EVENTS, format_kimi_hook_entry
from .profiles import _json_object

_AG_GROUP = "agent_monitor_desktop"
_CLAUDE_MATCHERS = frozenset({
    "PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest",
    "PermissionDenied", "Notification", "Elicitation", "ElicitationResult",
})
_WORKBUDDY_MATCHERS = frozenset({"PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest"})
_ZCODE_MATCHERS = frozenset({"PreToolUse", "PermissionRequest", "PostToolUse", "PostToolUseFailure"})
_QWEN_MATCHERS = frozenset({"PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest", "PermissionDenied"})
_QODER_MATCHERS = frozenset({
    "PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest", "PermissionDenied", "Notification",
})

_EVENTS = {
    "claude": (
        "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure",
        "PermissionRequest", "PermissionDenied", "Notification", "Elicitation", "ElicitationResult",
        "Stop", "StopFailure", "SubagentStart", "SubagentStop", "SessionEnd",
    ),
    "codex": (
        "SessionStart", "SessionEnd", "UserPromptSubmit", "PermissionRequest", "PreToolUse",
        "PostToolUse", "Stop", "Interrupt", "SubagentStart", "SubagentStop",
    ),
    "antigravity": ("SessionStart", "PreInvocation", "PostInvocation", "PostToolUse", "Stop"),
    "workbuddy": (
        "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure",
        "PermissionRequest", "Stop", "StopFailure", "SubagentStart", "SubagentStop",
    ),
    "codebuddy": (
        "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure",
        "PermissionRequest", "Stop", "StopFailure", "SubagentStart", "SubagentStop",
    ),
    "kimi_code": KIMI_EVENTS,
    "zcode": (
        "SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest",
        "PostToolUse", "PostToolUseFailure", "Stop",
    ),
    "qwen_code": (
        "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure",
        "PermissionRequest", "PermissionDenied", "Stop", "StopFailure",
        "SubagentStart", "SubagentStop", "SessionEnd",
    ),
    "qoder": (
        "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure",
        "PermissionRequest", "PermissionDenied", "Notification", "Stop", "StopFailure",
        "SubagentStart", "SubagentStop", "SessionEnd",
    ),
    "deepseek_harness": DSH_EVENTS,
}
NAMES = {
    "claude": "Claude Code",
    "codex": "Codex CLI / Desktop",
    "antigravity": "Antigravity",
    "workbuddy": "WorkBuddy",
    "codebuddy": "CodeBuddy CLI",
    "kimi_code": "Kimi Code",
    "zcode": "ZCode",
    "qwen_code": "Qwen Code",
    "qoder": "Qoder",
    "deepseek_harness": "DeepSeek Harness",
}
SOURCES = {
    "claude": "claude_code",
    "codex": "codex",
    "antigravity": "antigravity",
    "workbuddy": "workbuddy",
    "codebuddy": "codebuddy",
    "kimi_code": "kimi_code",
    "zcode": "zcode",
    "qwen_code": "qwen_code",
    "qoder": "qoder",
    "deepseek_harness": "deepseek_harness",
}


class HookConflict(ValueError):
    pass


def json_bytes(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def digest(value):
    return hashlib.sha256(value).hexdigest() if value is not None else None


def plain_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & 0x400):
        raise HookConflict("Expected a regular config file. Check links and file permissions.")
    return True


def config_dir(home, value, default, env):
    if not value:
        return home / default
    value = re.sub(r"%([^%]+)%", lambda m: env.get(m[1], m[0]), value)
    value = re.sub(r"\$(?:\{([^}]+)\}|([A-Za-z_]\w*))", lambda m: env.get(m[1] or m[2], m[0]), value)
    if value == "~" or value.startswith(("~/", "~\\")):
        return (home / value[2:]).resolve()
    return (home / value).resolve()


def known_apps(agent, home, env, platform, *, app_roots=None):
    if platform == "darwin":
        app_names = {
            "claude": ("Claude",),
            "codex": ("Codex",),
            "antigravity": ("Antigravity",),
            "workbuddy": ("WorkBuddy",),
            "kimi_code": ("Kimi Code",),
            "zcode": ("ZCode", "ZCode Preview"),
            "qwen_code": ("Qwen Code Desktop", "Qwen Code"),
            "qoder": ("Qoder", "Qoder CN"),
            "deepseek_harness": ("DeepSeek Harness", "DSH"),
        }.get(agent, ())
        roots = app_roots if app_roots is not None else (Path("/Applications"), home / "Applications")
        return any(
            (root / f"{name}.app").is_dir()
            for root in roots
            for name in app_names
        )
    if platform == "win32":
        root = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
        prog = Path(env.get("ProgramFiles", "C:/Program Files"))
        if agent == "codex":
            return (root / "Programs/Codex/Codex.exe").is_file() or any((root / "Packages").glob("OpenAI.Codex_*"))
        if agent == "claude":
            return (home / ".local/bin/claude.exe").is_file() or (root / "AnthropicClaude/claude.exe").is_file()
        if agent == "antigravity":
            return any((p / "Antigravity.exe").is_file() for p in (root / "Programs/Antigravity", prog / "Antigravity"))
        if agent == "workbuddy":
            return (root / "Programs/WorkBuddy/WorkBuddy.exe").is_file()
        if agent == "codebuddy":
            return (home / ".local/bin/codebuddy.exe").is_file()
        if agent == "kimi_code":
            return (root / "Programs/Kimi Code/Kimi Code.exe").is_file() or (home / ".local/bin/kimi.exe").is_file()
        if agent == "zcode":
            return (root / "Programs/ZCode/ZCode.exe").is_file() or (home / ".local/bin/zcode.exe").is_file()
        if agent == "qwen_code":
            return (root / "Programs/Qwen Code Desktop/Qwen Code Desktop.exe").is_file()
        if agent == "qoder":
            return (
                (root / "Programs/Qoder/Qoder.exe").is_file()
                or (prog / "Qoder/Qoder.exe").is_file()
                or (root / "Programs/Qoder CN/Qoder CN.exe").is_file()
            )
        if agent == "deepseek_harness":
            return (
                (root / "Programs/DeepSeek Harness/DeepSeek Harness.exe").is_file()
                or (prog / "DeepSeek Harness/DeepSeek Harness.exe").is_file()
                or (root / "Programs/dsh-desktop/dsh-desktop.exe").is_file()
            )
    return False


def helper_args(executable, env):
    if isinstance(executable, (str, os.PathLike)):
        command = [os.fspath(executable)]
    else:
        command = [os.fspath(value) for value in executable]
    if not command or any(not value or any(c in value for c in "\0\r\n") for value in command):
        raise ValueError("Provide the packaged hook helper executable.")
    exe = command[0]
    if not Path(exe).is_absolute():
        if len(command) == 1 and exe.endswith(" --hook-helper") and not Path(exe).is_file():
            exe = exe.removesuffix(" --hook-helper")
            command.append("--hook-helper")
        command[0] = shutil.which(exe, path=env.get("PATH", os.defpath)) or exe
    elif len(command) == 1 and exe.endswith(" --hook-helper") and not Path(exe).is_file():
        command[:] = [exe.removesuffix(" --hook-helper"), "--hook-helper"]
    return command


def windows_powershell(env=None):
    source = env if env is not None else os.environ
    root = (source.get("SystemRoot") or source.get("SYSTEMROOT")
            or os.environ.get("SystemRoot") or r"C:\Windows")
    root = str(root).rstrip("\\/")
    if not re.match(r"^[A-Za-z]:\\", root):
        root = r"C:\Windows"
    return root + r"\System32\WindowsPowerShell\v1.0\powershell.exe"


_DSH_WIN_NATIVE_SOURCES = frozenset({"dsh", "deepseek", "deepseek_harness", "deepseek-harness"})


def hook_command(args, state_file, source, platform, env=None, *, control_wait_sec=None):
    args = [*args, "--source", source, "--state", str(state_file)]
    if (
        isinstance(control_wait_sec, (int, float)) and not isinstance(control_wait_sec, bool)
        and control_wait_sec > 0
    ):
        args = [*args, "--control-wait-sec", str(int(control_wait_sec))]
    if platform != "win32":
        return shlex.join(args) + " 2>/dev/null || printf '{}\\n'"

    def quote(value):
        escaped = re.sub(r"['‘’‚‛]", lambda match: match[0] * 2, value)
        return "'" + escaped + "'"

    command = (
        "$ProgressPreference='SilentlyContinue'; $ErrorActionPreference='Stop'; try { "
        "[Console]::InputEncoding=[Text.UTF8Encoding]::new($false); "
        "$OutputEncoding=[Text.UTF8Encoding]::new($false); "
        "$buffer=New-Object 'char[]' 1048577; "
        "$length=[Console]::In.ReadBlock($buffer,0,$buffer.Length); "
        "if ($length -eq $buffer.Length) { Write-Output '{}'; exit 0 }; "
        "$payload=[string]::new($buffer,0,$length); $payload | & "
        + " ".join(map(quote, args))
        + " 2>$null; if ($LASTEXITCODE -ne 0) { Write-Output '{}' } "
        "} catch { Write-Output '{}' }"
    )
    if isinstance(source, str) and source.strip().lower() in _DSH_WIN_NATIVE_SOURCES:
        return command
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    ps = windows_powershell(env)
    return f'"{ps}" -NoProfile -NonInteractive -InputFormat Text -OutputFormat Text -EncodedCommand {encoded}'


def expected_groups(agent, command, *, helper=None, state_file=None, control_enabled=False,
                    permission_command=None, codex_permission_timeout=None):
    if agent == "kimi_code":
        return {event: format_kimi_hook_entry(event, command, timeout=2) for event in _EVENTS[agent]}
    if agent == "zcode":
        if isinstance(command, dict):
            handler = dict(command)
        elif helper is not None and state_file is not None:
            handler = zcode_process_handler(helper, state_file)
        else:
            argv = json.loads(command)
            handler = {
                "type": "process", "command": argv[0], "args": argv[1:],
                "enabled": True, "timeoutMs": 2000, "onError": "allow",
            }
        return {
            event: {"hooks": [dict(handler)], **({"matcher": "*"} if event in _ZCODE_MATCHERS else {})}
            for event in _EVENTS[agent]
        }
    handler = {"type": "command", "command": command, "timeout": 2}
    if agent == "claude":
        handler["onFailure"] = "continue"
    permission_handler = None
    if agent in ("codebuddy", "claude") and control_enabled is True:
        permission_handler = dict(handler)
        permission_handler["timeout"] = PERMISSION_CONTROL_TIMEOUT
        permission_handler["command"] = permission_command or with_control_wait_arg(
            command, wait_sec=PERMISSION_CONTROL_WAIT_SEC)
    elif (
        agent == "codex" and isinstance(codex_permission_timeout, (int, float))
        and not isinstance(codex_permission_timeout, bool) and codex_permission_timeout > 0
    ):
        permission_handler = dict(handler)
        permission_handler["timeout"] = int(codex_permission_timeout)
        if permission_command is not None:
            permission_handler["command"] = permission_command
    if agent == "antigravity":
        group = {"enabled": True}
        for event in _EVENTS[agent]:
            group[event] = (
                [{"matcher": "*", "hooks": [dict(handler)]}]
                if event in ("PreToolUse", "PostToolUse") else [dict(handler)]
            )
        return {_AG_GROUP: group}
    matcher_set = {
        "claude": _CLAUDE_MATCHERS,
        "workbuddy": _WORKBUDDY_MATCHERS,
        "codebuddy": _WORKBUDDY_MATCHERS,
        "qwen_code": _QWEN_MATCHERS,
        "qoder": _QODER_MATCHERS,
        "deepseek_harness": DSH_MATCHERS,
    }.get(agent, frozenset())
    return {
        event: {
            "hooks": [dict(permission_handler) if event == "PermissionRequest" and permission_handler else dict(handler)],
            **({"matcher": "*"} if event in matcher_set else {}),
        }
        for event in _EVENTS[agent]
    }


def hook_groups(doc, agent):
    if not isinstance(doc, dict):
        raise HookConflict("Hook configuration is not a JSON object.")
    if agent == "antigravity":
        return doc
    if agent == "zcode":
        hooks = doc.setdefault("hooks", {})
        if not isinstance(hooks, dict):
            raise HookConflict("ZCode hooks configuration has an unexpected structure.")
        events = hooks.setdefault("events", {})
        if not isinstance(events, dict) or any(
            event in events and (not isinstance(events[event], list)
                                 or any(not isinstance(group, dict) for group in events[event]))
            for event in _EVENTS[agent]
        ):
            raise HookConflict("ZCode hooks.events configuration has an unexpected structure.")
        return events
    hooks = doc.setdefault("hooks", {})
    if not isinstance(hooks, dict) or any(
        event in hooks and (not isinstance(hooks[event], list)
                            or any(not isinstance(group, dict) for group in hooks[event]))
        for event in _EVENTS[agent]
    ):
        raise HookConflict("Hook configuration has an unexpected event structure.")
    return hooks


def codex_key(path, event, index):
    event_key = re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()
    return f"{path}:{event_key}:{index}:0"


def codex_trust_hash(event, group):
    """Hash sorted JSON matching codex-rs NormalizedHookIdentity (timeout/matcher/async normalized)."""
    declaration = normalize_codex_handler_for_hash(event, group)
    data = json.dumps(declaration, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + digest(data.encode())


def codex_state(path, *, platform=None, env=None):
    config = path.with_name("config.toml")
    managed_only = codex_managed_hooks_only(platform or "test", env or {})
    if not plain_file(config):
        return {}, managed_only
    try:
        import tomllib
    except ModuleNotFoundError:
        try:
            import tomli as tomllib  # type: ignore[no-redef]
        except ModuleNotFoundError:
            return {}, managed_only
    with config.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise HookConflict("Codex configuration exceeds the supported size.")
    document = tomllib.loads(raw.decode("utf-8-sig"))
    hooks = document.get("hooks", {})
    states = hooks.get("state", {}) if isinstance(hooks, dict) else {}
    if not isinstance(states, dict) or any(not isinstance(state, dict) for state in states.values()):
        raise HookConflict("Codex hook trust settings have an unexpected structure.")
    features = document.get("features", {})
    if not isinstance(features, dict):
        features = {}
    # Primary key is [features].hooks; fall back to legacy codex_hooks alias only when hooks is unset.
    hooks_flag = features["hooks"] if "hooks" in features else features.get("codex_hooks")
    disabled = (hooks_flag is False) or managed_only
    return states, disabled


def trusted(path, slots, *, platform=None, env=None):
    states, disabled = codex_state(path, platform=platform, env=env)
    if disabled or any(states.get(codex_key(path, event, entry["index"]), {}).get("enabled") is False
                       for event, entry in slots.items()):
        raise HookConflict("Agent Monitor hooks are disabled in Codex. Enable them in Codex Hooks settings.")
    return all(states.get(codex_key(path, event, entry["index"]), {}).get("trusted_hash")
               == codex_trust_hash(event, entry["group"]) for event, entry in slots.items())


def read_raw_file(path):
    if not plain_file(path):
        return None
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise HookConflict("Hook configuration exceeds the supported size.")
    return raw


def read_document(path):
    raw = read_raw_file(path)
    if raw is None:
        return None, {}
    # Decode with utf-8-sig to tolerate Windows UTF-8 BOM while preserving raw bytes for compare-before-write.
    return raw, json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_json_object)
