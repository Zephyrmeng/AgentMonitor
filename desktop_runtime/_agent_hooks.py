"""Hook formats and trust verification for the supported local agents."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat

from .profiles import _json_object

_AG_GROUP = "agent_monitor_desktop"
_CLAUDE_MATCHERS = {"PreToolUse", "PostToolUse", "PermissionRequest"}
_EVENTS = {
    "claude": ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
               "PermissionRequest", "Stop", "SubagentStart", "SubagentStop"),
    "codex": ("SessionStart", "UserPromptSubmit", "PermissionRequest", "PreToolUse", "PostToolUse",
              "Stop", "SubagentStart", "SubagentStop"),
    "antigravity": ("SessionStart", "PreInvocation", "PostInvocation", "PostToolUse", "Stop"),
}
NAMES = {"claude": "Claude Code", "codex": "Codex CLI / Desktop", "antigravity": "Antigravity"}
SOURCES = {"claude": "claude_code", "codex": "codex", "antigravity": "antigravity"}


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


def known_apps(agent, home, env, platform):
    if platform == "darwin":
        name = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}[agent]
        return any((root / f"{name}.app").is_dir()
                   for root in (Path("/Applications"), home / "Applications"))
    if platform == "win32":
        root = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
        if agent == "codex":
            return ((root / "Programs/Codex/Codex.exe").is_file()
                    or any((root / "Packages").glob("OpenAI.Codex_*")))
        if agent == "claude":
            return (home / ".local/bin/claude.exe").is_file()
        return any((path / "Antigravity.exe").is_file() for path in (
            root / "Programs/Antigravity", Path(env.get("ProgramFiles", "C:/Program Files")) / "Antigravity"
        ))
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
        # Accept the conventional executable plus flag without shell parsing paths containing spaces.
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


def hook_command(args, state_file, source, platform, env=None):
    args = [*args, "--source", source, "--state", str(state_file)]
    if platform != "win32":
        return shlex.join(args) + " 2>/dev/null || printf '{}\\n'"
    # The outer shell only sees Base64. PowerShell forwards the UTF-8 hook JSON to the native helper.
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
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    ps = windows_powershell(env)
    return f'"{ps}" -NoProfile -NonInteractive -InputFormat Text -OutputFormat Text -EncodedCommand {encoded}'


def expected_groups(agent, command):
    handler = {"type": "command", "command": command, "timeout": 2}
    if agent == "antigravity":
        group = {"enabled": True}
        for event in _EVENTS[agent]:
            group[event] = ([{"matcher": "*", "hooks": [handler]}] if event == "PostToolUse"
                            else [handler])
        return {_AG_GROUP: group}
    return {event: {"hooks": [handler], **({"matcher": "*"} if
            agent == "claude" and event in _CLAUDE_MATCHERS else {})} for event in _EVENTS[agent]}


def hook_groups(doc, agent):
    if not isinstance(doc, dict):
        raise HookConflict("Hook configuration is not a JSON object.")
    if agent == "antigravity":
        return doc
    hooks = doc.setdefault("hooks", {})
    if not isinstance(hooks, dict) or any(
        event in hooks and (not isinstance(hooks[event], list) or
                            any(not isinstance(group, dict) for group in hooks[event]))
        for event in _EVENTS[agent]
    ):
        raise HookConflict("Hook configuration has an unexpected event structure.")
    return hooks


def codex_key(path, event, index):
    event_key = re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()
    return f"{path}:{event_key}:{index}:0"


def codex_trust_hash(event, group):
    # Codex hashes sorted JSON for the normalized, TOML-compatible handler.
    event_key = codex_key("", event, 0).split(":")[1]
    declaration = {"event_name": event_key, "hooks": [{**group["hooks"][0], "async": False}]}
    data = json.dumps(declaration, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + digest(data.encode())


def codex_state(path):
    config = path.with_name("config.toml")
    if not plain_file(config):
        return {}, False
    try:
        import tomllib
    except ImportError:
        # Python 3.10 can still install hooks and use signal-based onboarding.
        return {}, False
    with config.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise HookConflict("Codex configuration exceeds the supported size.")
    document = tomllib.loads(raw.decode("utf-8"))
    hooks = document.get("hooks", {})
    states = hooks.get("state", {})
    if not isinstance(states, dict) or any(not isinstance(state, dict) for state in states.values()):
        raise HookConflict("Codex hook trust settings have an unexpected structure.")
    features = document.get("features", {})
    disabled = features.get("codex_hooks", features.get("hooks")) is False or hooks.get("enabled") is False
    return states, disabled


def trusted(path, slots):
    states, disabled = codex_state(path)
    if disabled or any(states.get(codex_key(path, event, entry["index"]), {}).get("enabled") is False
                       for event, entry in slots.items()):
        raise HookConflict("Agent Monitor hooks are disabled in Codex. Enable them in Codex Hooks settings.")
    return all(states.get(codex_key(path, event, entry["index"]), {}).get("trusted_hash")
               == codex_trust_hash(event, entry["group"]) for event, entry in slots.items())


def read_document(path):
    if not plain_file(path):
        return None, {}
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    # Parse the bytes captured for the compare-before-write check.
    if len(raw) > 1024 * 1024:
        raise HookConflict("Hook configuration exceeds the supported size.")
    return raw, json.loads(raw, object_pairs_hook=_json_object)
