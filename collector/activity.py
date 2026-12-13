"""Fine-grained tool activity classifier with strict display-text redaction."""
from __future__ import annotations

import json
from pathlib import PureWindowsPath
import posixpath
import re
import shlex

from collector.redactor import sanitize_display_text

ACTIVITY_KINDS = (
    "thinking", "reading", "searching", "editing",
    "executing", "testing", "browsing", "delegating",
)

_MAX_DETAIL_LEN = 80
_ABS_OR_HOME_PATH_RE = re.compile(r"(?:^|\s)(?:/|~[/\\]|[A-Za-z]:[/\\]|\\\\)")
_PATCH_FILE_RE = re.compile(r"^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s*(.+?)\s*$", re.MULTILINE)
_UNIFIED_DIFF_FILE_RE = re.compile(r"^\+\+\+\s+(?:[ab]/)?(.+?)\s*$", re.MULTILINE)
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_SAFE_CMD_NAME_RE = re.compile(r"^[a-z][a-z0-9._+-]{0,23}$")
_SENSITIVE_NAME_RE = re.compile(r"(?:secret|token|passwd|password|apikey|api_key|credential|private_key)", re.I)

_EDIT_TOOLS = frozenset({
    "apply_patch", "applypatch", "edit_file", "write_file", "write", "edit", "multiedit", "multi_edit",
    "replace_file_content", "multi_replace_file_content", "replace_in_file", "replace",
    "write_to_file", "notebookedit", "notebook_edit", "create_file", "delete_file",
    "patch_file", "str_replace_editor",
})
_EXEC_TOOLS = frozenset({
    "exec_command", "run_command", "bash", "shell", "shell_command", "terminal",
    "execute_command", "run_shell_command", "command_status", "write_stdin",
    "powershell", "monitor", "repl", "exec",
})
_READ_TOOLS = frozenset({
    "read_file", "read", "view_file", "view_file_outline", "view_code_item",
    "cat_file", "open_file", "inspect_file", "view_image", "read_resource",
    "read_mcp_resource", "readmcpresourcetool", "readmediafile", "read_media_file",
    "zoom_image", "display_image",
})
_SEARCH_TOOLS = frozenset({
    "grep", "grep_search", "ripgrep", "rg", "find", "find_by_name", "glob",
    "list_dir", "ls", "list_directory", "list_files", "search_files", "search_file",
    "search_code", "search_content", "search_file_content", "codebase_search",
    "file_search", "lsp", "tool_search", "toolsearch", "search_marketplace",
    "list_resources", "list_mcp_resources", "list_mcp_resource_templates",
    "listmcpresourcestool",
})
_BROWSE_TOOLS = frozenset({
    "search_web", "web_search", "websearch", "webfetch", "web_fetch", "fetch_url", "fetchurl",
    "read_url_content", "browser", "open_browser_url", "browser_subagent", "playwright", "chrome",
})
_DELEGATE_TOOLS = frozenset({
    "invoke_subagent", "define_subagent", "manage_subagents", "agent", "task", "swarm",
    "agentswarm", "dispatch_agent", "spawn_agent", "send_message", "sendmessage",
    "delegate", "oil_delegate", "run_workflow", "workflow", "post_message", "read_board",
    "swarm_wait", "wait_agent", "send_input", "followup_task", "resume_agent",
    "close_agent", "stop_agent", "interrupt_agent", "list_agents", "listagents",
    "subagenthandback", "subagent", "team_create", "team_delete", "create_sub_session",
})
_THINK_TOOLS = frozenset({
    "think", "thinking", "sequential_thinking", "sequentialthinking", "plan",
    "update_plan", "todo_write", "todowrite", "todolist", "enter_plan_mode",
    "exit_plan_mode", "enterplanmode", "exitplanmode", "reasoning",
    "taskcreate", "taskget", "tasklist", "taskupdate", "taskstop",
    "update_focus", "update_steps",
})
_SPECIAL_EXEC_DETAILS = {
    "manage_task": "管理后台任务",
    "schedule": "安排定时任务",
    "generate_image": "生成图片",
}

_FILE_KEYS = (
    "file_path", "path", "target_file", "TargetFile", "AbsolutePath", "Path",
    "notebook_path", "filename", "file", "image_path", "media_path",
)
_PATCH_KEYS = ("patch", "patchText", "patch_text", "diff", "command", "input", "raw")
_CMD_KEYS = ("command", "CommandLine", "command_line", "cmd", "script", "argv", "args")
_WRAPPERS = frozenset({"env", "time", "nice", "nohup", "command", "exec", "sudo", "caffeinate"})
_JS_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_SAFE_SUBCOMMANDS = {
    "git": frozenset({"status", "diff", "log", "commit", "checkout", "switch", "branch", "merge",
                      "rebase", "fetch", "pull", "push", "stash", "add", "show", "worktree", "tag"}),
    "npm": frozenset({"install", "ci", "build", "lint", "typecheck", "dev", "start", "check"}),
    "pnpm": frozenset({"install", "build", "lint", "typecheck", "dev", "start", "check"}),
    "yarn": frozenset({"install", "build", "lint", "typecheck", "dev", "start", "check"}),
    "bun": frozenset({"install", "build", "lint", "typecheck", "dev", "start", "check", "run"}),
    "cargo": frozenset({"build", "check", "clippy", "fmt", "run", "doc"}),
    "go": frozenset({"build", "vet", "fmt", "run", "mod"}),
    "swift": frozenset({"build", "run", "package"}),
}
_KNOWN_EXECUTABLES = frozenset({
    "git", "python", "pip", "uv", "poetry", "node", "npm", "pnpm", "yarn", "bun", "npx", "cargo",
    "rustc", "go", "swift", "xcodebuild", "make", "cmake", "ninja", "docker", "kubectl", "curl",
    "wget", "jq", "sqlite3", "rg", "grep", "find", "ls", "cat", "head", "tail", "sed", "awk",
    "diff", "patch", "adb", "lsof", "ruff", "mypy", "flake8", "eslint", "tsc", "prettier", "black",
    "gh", "sh", "bash", "zsh", "tar", "zip", "unzip", "mkdir", "cp", "mv", "rm", "chmod", "touch",
    "wc", "sort", "uniq", "xargs", "ps", "kill", "pkill",
})


def sanitize_activity_detail(detail: str | None) -> str | None:
    """Apply collector redaction and reject absolute paths, credentials, or JWTs."""
    if not isinstance(detail, str) or not detail.strip():
        return None
    cleaned = sanitize_display_text(detail, max_len=_MAX_DETAIL_LEN)
    if cleaned is None or _ABS_OR_HOME_PATH_RE.search(cleaned):
        return None
    return cleaned


def _parse_tool_input(tool_input: dict | str | None) -> tuple[dict | None, str | None]:
    if isinstance(tool_input, dict):
        return tool_input, None
    if isinstance(tool_input, str):
        stripped = tool_input.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    return parsed, tool_input
            except ValueError:
                pass
        return None, tool_input
    return None, None


def _extract_safe_basename(raw_path: object) -> str | None:
    if not isinstance(raw_path, str):
        return None
    text = raw_path.strip().strip('"').strip("'")
    if not text or "\x00" in text or "://" in text or "`" in text or text.endswith(("/", "\\")):
        return None
    name = PureWindowsPath(text).name if ("\\" in text or re.match(r"^[A-Za-z]:", text)) else posixpath.basename(text)
    if not name or name in (".", "..") or name.startswith("~") or "/" in name or "\\" in name or ":" in name:
        return None
    return name if sanitize_activity_detail(f"编辑 {name}") is not None else None


def _extract_patch_basenames(patch_text: str) -> list[str]:
    matches = _PATCH_FILE_RE.findall(patch_text)
    if not matches:
        matches = [m for m in _UNIFIED_DIFF_FILE_RE.findall(patch_text) if m != "/dev/null"]
    names: list[str] = []
    for raw in matches:
        safe = _extract_safe_basename(raw)
        if safe and safe not in names:
            names.append(safe)
    return names


def _extract_file_targets(data: dict | None, raw_text: str | None, *, allow_patch: bool = True) -> list[str]:
    names: list[str] = []
    if data is not None:
        for key in _FILE_KEYS:
            safe = _extract_safe_basename(data.get(key))
            if safe and safe not in names:
                names.append(safe)
        if isinstance(data.get("files"), list):
            for item in data["files"]:
                safe = _extract_safe_basename(item.get("path") if isinstance(item, dict) else item)
                if safe and safe not in names:
                    names.append(safe)
        if allow_patch and not names:
            for key in _PATCH_KEYS:
                if isinstance(data.get(key), str):
                    for safe in _extract_patch_basenames(data[key]):
                        if safe not in names:
                            names.append(safe)
    if not names and isinstance(raw_text, str):
        if allow_patch:
            names.extend(_extract_patch_basenames(raw_text))
        if not names and "\n" not in raw_text and len(raw_text.strip()) <= 260:
            safe = _extract_safe_basename(raw_text)
            if safe:
                names.append(safe)
    return names


def _split_shell_segments(command: str) -> list[str]:
    segments, buf, quote = [], [], None
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if quote is not None:
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.extend((ch, command[i + 1]))
                i += 2
                continue
            if ch == quote:
                quote = None
            buf.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch in (";", "\n"):
            segments.append("".join(buf))
            buf.clear()
        elif ch in ("&", "|"):
            segments.append("".join(buf))
            buf.clear()
            i += 2 if i + 1 < n and command[i + 1] == ch else 1
            continue
        else:
            buf.append(ch)
        i += 1
    if buf:
        segments.append("".join(buf))
    return [seg.strip() for seg in segments if seg.strip()]


def _unwrap_command_tokens(tokens: list[str]) -> tuple[str, list[str]]:
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        if _ENV_ASSIGN_RE.match(tok):
            i += 1
            continue
        base = posixpath.basename(tok.replace("\\", "/")).lower()
        if base in _WRAPPERS:
            i += 1
            while i < n and tokens[i].startswith("-"):
                i += 1
            continue
        if base == "timeout":
            i += 1
            while i < n and tokens[i].startswith("-"):
                i += 1
            i += 1
            continue
        break
    if i >= n:
        return "", []
    exe = posixpath.basename(tokens[i].replace("\\", "/")).lower()
    rest = tokens[i + 1:]

    if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", exe):
        j = 0
        while j < len(rest) and rest[j].startswith("-") and rest[j] not in ("-m", "-c", "--"):
            j += 1
        if j + 1 < len(rest) and rest[j] == "-m":
            return rest[j + 1].lower(), rest[j + 2:]
        return "python", rest
    if exe in ("uv", "poetry") and len(rest) >= 2 and rest[0] == "run":
        return _unwrap_command_tokens(rest[1:])
    if exe in _JS_RUNNERS and len(rest) >= 2 and rest[0] == "exec":
        return _unwrap_command_tokens(rest[1:])
    if exe in ("npx", "pnpx", "bunx"):
        j = 0
        while j < len(rest) and rest[j].startswith("-"):
            j += 1
        if j < len(rest):
            pkg = posixpath.basename(rest[j].split("@")[0]).lower()
            if pkg:
                return pkg, rest[j + 1:]
    return exe, rest


def _first_positional(args: list[str]) -> str | None:
    for arg in args:
        if arg == "--":
            return None
        if not arg.startswith("-"):
            return arg
    return None


def _is_gradle_test_task(args: list[str]) -> bool:
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg in ("-p", "--project-dir", "-b", "--build-file", "-c", "--settings-file", "--tests"):
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        task = arg.rsplit(":", 1)[-1].lower()
        if task in ("test", "check", "connectedcheck") or "test" in task:
            return True
    return False


def _match_test_command(exe: str, args: list[str]) -> str | None:
    if exe in ("pytest", "py.test"):
        return "运行 pytest"
    if exe == "unittest":
        return "运行 unittest"
    if exe in ("gradlew", "gradle") and _is_gradle_test_task(args):
        return "运行 Gradle 单测"
    if exe in ("vitest", "jest", "ctest", "rspec", "mocha", "ava", "phpunit"):
        return f"运行 {exe}"
    sub = _first_positional(args)
    sub_lower = sub.lower() if sub else ""
    if exe == "swift" and sub_lower == "test":
        return "运行 swift test"
    if exe == "cargo" and sub_lower in ("test", "nextest"):
        return "运行 cargo test"
    if exe == "go" and sub_lower == "test":
        return "运行 go test"
    if exe in _JS_RUNNERS:
        if sub_lower == "test":
            return f"运行 {exe} test"
        if sub_lower == "run":
            target = _first_positional(args[args.index(sub) + 1:])
            if target and (target.lower() == "test" or target.lower().startswith("test:") or target.lower() in ("vitest", "jest")):
                return f"运行 {exe} test"
    return None


def _safe_exec_label(exe: str, args: list[str]) -> str | None:
    if not exe:
        return None
    if exe in ("gradlew", "gradle"):
        has_build = any(not a.startswith("-") and any(w in a.rsplit(":", 1)[-1].lower() for w in ("assemble", "build", "bundle", "compile")) for a in args)
        return "执行 Gradle 构建" if has_build else "执行 Gradle"
    if exe in _SAFE_SUBCOMMANDS:
        sub = (_first_positional(args) or "").lower()
        return f"执行 {exe} {sub}" if sub in _SAFE_SUBCOMMANDS[exe] else f"执行 {exe}"
    if exe in _KNOWN_EXECUTABLES:
        return f"执行 {exe}"
    if _SAFE_CMD_NAME_RE.fullmatch(exe) and not _SENSITIVE_NAME_RE.search(exe):
        return sanitize_activity_detail(f"执行 {exe}")
    return None


def _classify_command(data: dict | None, raw_text: str | None) -> tuple[str, str | None]:
    command = None
    if data is not None:
        for key in _CMD_KEYS:
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                command = val
                break
            if isinstance(val, list) and val and all(isinstance(x, str) for x in val):
                command = " ".join(shlex.quote(x) for x in val)
                break
    if command is None and isinstance(raw_text, str) and raw_text.strip():
        command = raw_text
    if not command:
        return "executing", None

    first_exec_label: str | None = None
    for segment in _split_shell_segments(command):
        try:
            tokens = shlex.split(segment)
        except ValueError:
            tokens = segment.split()
        if not tokens:
            continue
        exe, args = _unwrap_command_tokens(tokens)
        if not exe:
            continue
        test_label = _match_test_command(exe, args)
        if test_label is not None:
            return "testing", sanitize_activity_detail(test_label)
        if exe in ("cd", "export", "unset", "source", ".", "true", "false"):
            continue
        if first_exec_label is None:
            first_exec_label = _safe_exec_label(exe, args)
    return "executing", sanitize_activity_detail(first_exec_label)


def _extract_tool_leaf(raw_name: str) -> tuple[str, bool]:
    part = re.split(r"[:./]", raw_name)[-1]
    is_mcp = part.startswith("mcp__") or part.startswith("mcp_")
    if "__" in part:
        segments = [seg for seg in part.split("__") if seg]
        if segments:
            return segments[-1], is_mcp
    return part, is_mcp


def _classify_tool_activity(tool_name: str | None, tool_input: dict | str | None, *, depth: int) -> tuple[str, str | None]:
    if not isinstance(tool_name, str) or not tool_name.strip():
        return "executing", None
    raw_name = tool_name.strip().lower()
    leaf, is_mcp = _extract_tool_leaf(raw_name)
    data, raw_text = _parse_tool_input(tool_input)

    if leaf == "call_mcp_tool":
        if depth == 0 and data is not None:
            inner_name = data.get("ToolName") or data.get("tool_name") or data.get("tool")
            inner_args = data.get("Arguments") if "Arguments" in data else data.get("arguments")
            if isinstance(inner_name, str) and inner_name.strip().lower() != "call_mcp_tool":
                nested = _classify_tool_activity(inner_name, inner_args, depth=1)
                if nested != ("executing", None):
                    return nested
        return "executing", sanitize_activity_detail("调用 MCP 工具")

    if leaf in _EDIT_TOOLS:
        targets = _extract_file_targets(data, raw_text, allow_patch=True)
        if not targets:
            return "editing", None
        detail = f"编辑 {targets[0]}" if len(targets) == 1 else f"编辑 {targets[0]} 等 {len(targets)} 个文件"
        return "editing", sanitize_activity_detail(detail)
    if leaf in _EXEC_TOOLS:
        return _classify_command(data, raw_text)
    if leaf in _READ_TOOLS:
        targets = _extract_file_targets(data, raw_text, allow_patch=False)
        return "reading", sanitize_activity_detail(f"阅读 {targets[0]}" if targets else None)
    if leaf in _SEARCH_TOOLS:
        if leaf in ("glob", "find", "find_by_name", "file_search", "search_file", "list_files"):
            return "searching", sanitize_activity_detail("查找文件")
        if leaf in ("list_dir", "ls", "list_directory"):
            return "searching", sanitize_activity_detail("查看目录")
        if leaf in ("list_resources", "list_mcp_resources", "list_mcp_resource_templates", "listmcpresourcestool"):
            return "searching", sanitize_activity_detail("查看资源")
        if leaf in ("tool_search", "toolsearch", "search_marketplace"):
            return "searching", sanitize_activity_detail("检索工具")
        return "searching", sanitize_activity_detail("检索代码")
    if leaf in _BROWSE_TOOLS or any(t in raw_name for t in ("browser", "webfetch", "web_fetch", "web_search", "search_web", "fetchurl")):
        if "search" in raw_name:
            return "browsing", sanitize_activity_detail("检索网页")
        return "browsing", sanitize_activity_detail("获取网页" if ("fetch" in raw_name or "url" in raw_name) else "浏览网页")
    if leaf in _DELEGATE_TOOLS:
        if leaf == "swarm":
            act = data.get("action") if isinstance(data, dict) else None
            act_norm = act.strip().lower() if isinstance(act, str) else ""
            if act_norm == "add":
                return "delegating", sanitize_activity_detail("Swarm 派发成员")
            if act_norm == "kill":
                return "delegating", sanitize_activity_detail("Swarm 回收成员")
            return "delegating", sanitize_activity_detail("Swarm 编排管理")
        if leaf == "post_message":
            return "delegating", sanitize_activity_detail("Swarm 消息板派单")
        if leaf == "read_board":
            return "delegating", sanitize_activity_detail("读取 Swarm 消息板")
        if leaf == "swarm_wait":
            return "delegating", sanitize_activity_detail("Swarm 等待成员响应")
        return "delegating", sanitize_activity_detail("委派子任务")
    if leaf in _THINK_TOOLS:
        detail = "更新计划" if any(k in leaf for k in ("plan", "todo", "task", "steps")) else None
        return "thinking", sanitize_activity_detail(detail)
    if leaf in _SPECIAL_EXEC_DETAILS:
        return "executing", sanitize_activity_detail(_SPECIAL_EXEC_DETAILS[leaf])
    if is_mcp:
        return "executing", sanitize_activity_detail("调用 MCP 工具")
    return "executing", None


def classify_tool_activity(tool_name: str | None, tool_input: dict | str | None = None) -> tuple[str, str | None]:
    """Map tool call metadata into `(ActivityKind, sanitized_activity_detail)`."""
    return _classify_tool_activity(tool_name, tool_input, depth=0)
