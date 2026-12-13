"""Unit tests for fine-grained tool activity classification and strict redaction."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from collector.activity import ACTIVITY_KINDS, classify_tool_activity, sanitize_activity_detail
from collector.redactor import sanitize_display_text


def test_activity_kinds_constant_matches_contract():
    assert ACTIVITY_KINDS == (
        "thinking",
        "reading",
        "searching",
        "editing",
        "executing",
        "testing",
        "browsing",
        "delegating",
    )


@pytest.mark.parametrize(
    "tool_name,tool_input,expected_detail",
    [
        ("edit_file", {"file_path": "/Users/alice/repo/collector/outbox.py"}, "编辑 outbox.py"),
        ("Write", {"path": r"C:\Users\alice\repo\MainActivity.kt"}, "编辑 MainActivity.kt"),
        ("write_file", {"Path": "/private/tmp/demo/README.md"}, "编辑 README.md"),
        ("Edit", {"TargetFile": "shared/protocol/reducer.py"}, "编辑 reducer.py"),
        ("MultiEdit", {"files": [{"path": "/Users/a/foo.py"}, {"path": "/Users/a/bar.py"}]}, "编辑 foo.py 等 2 个文件"),
        ("default_api:edit_file", {"Path": "/Users/alice/app/sender.py"}, "编辑 sender.py"),
    ],
)
def test_editing_tools_extract_basename_only(tool_name, tool_input, expected_detail):
    kind, detail = classify_tool_activity(tool_name, tool_input)
    assert kind == "editing"
    assert detail == expected_detail
    assert "/" not in detail and "\\" not in detail
    assert sanitize_display_text(detail, max_len=80) == detail


def test_apply_patch_strips_headers_paths_and_diff_body():
    patch = (
        "*** Begin Patch\n"
        "*** Update File: /Users/alice/secret-repo/collector/outbox.py\n"
        "@@ -10,3 +10,3 @@\n"
        "-API_KEY = 'sk-secretvalue123456789012'\n"
        "+API_KEY = os.environ['KEY']\n"
        "*** End Patch\n"
    )
    kind, detail = classify_tool_activity("apply_patch", patch)
    assert kind == "editing"
    assert detail == "编辑 outbox.py"
    assert "Begin Patch" not in detail
    assert "secret-repo" not in detail
    assert "sk-secret" not in detail

    kind2, detail2 = classify_tool_activity("apply_patch", {"patch": patch})
    assert (kind2, detail2) == ("editing", "编辑 outbox.py")

    # Official Codex apply_patch payload nests the patch body under "command".
    kind3, detail3 = classify_tool_activity("apply_patch", {"command": patch})
    assert (kind3, detail3) == ("editing", "编辑 outbox.py")

    # ZCode PascalCase ApplyPatch normalizes to applypatch.
    assert classify_tool_activity("ApplyPatch", {"command": patch}) == ("editing", "编辑 outbox.py")

    unified = "--- a/collector/sender.py\n+++ b/collector/sender.py\n@@ -1 +1 @@\n-a\n+b\n"
    assert classify_tool_activity("apply_patch", unified) == ("editing", "编辑 sender.py")

    # Malformed / headerless patch must never leak raw diff content.
    assert classify_tool_activity("apply_patch", "-password=hunter2\n+new") == ("editing", None)


@pytest.mark.parametrize(
    "tool_name,command,expected_detail",
    [
        ("exec_command", {"command": ".venv/bin/pytest tests/test_collector.py -v"}, "运行 pytest"),
        ("run_command", {"CommandLine": "cd /Users/alice/repo && python3 -m unittest discover"}, "运行 unittest"),
        ("Bash", {"command": "./android/gradlew -p android :app:testDebugUnitTest --offline"}, "运行 Gradle 单测"),
        ("shell", "gradlew test --info", "运行 Gradle 单测"),
        ("exec_command", {"cmd": "swift test --filter ParserTests"}, "运行 swift test"),
        ("Bash", {"command": "npm test -- --watch=false"}, "运行 npm test"),
        ("Bash", {"command": "pnpm run test:unit"}, "运行 pnpm test"),
        ("Bash", {"command": "yarn test"}, "运行 yarn test"),
        ("Bash", {"command": "bun test src/"}, "运行 bun test"),
        ("exec_command", {"command": "cargo test --workspace"}, "运行 cargo test"),
        ("exec_command", {"command": "go test ./..."}, "运行 go test"),
        ("Bash", {"command": "npx vitest run"}, "运行 vitest"),
        ("Bash", {"command": "pnpm exec jest --ci"}, "运行 jest"),
        ("exec_command", {"command": "python3 -u -m pytest tests/ -q"}, "运行 pytest"),
        ("exec_command", {"command": "FOO=bar uv run pytest -q"}, "运行 pytest"),
    ],
)
def test_command_tools_detect_testing_with_safe_labels(tool_name, command, expected_detail):
    kind, detail = classify_tool_activity(tool_name, command)
    assert kind == "testing"
    assert detail == expected_detail
    assert sanitize_display_text(detail, max_len=80) == detail


@pytest.mark.parametrize(
    "command,expected_detail",
    [
        ("git status -sb", "执行 git status"),
        ("cd /Users/alice/private && git diff --stat /Users/alice/private/secret.txt", "执行 git diff"),
        ("curl -H 'Authorization: Bearer super-secret-token' https://internal.corp/api?key=123", "执行 curl"),
        ("./android/gradlew -p android :app:assembleDebug --offline", "执行 Gradle 构建"),
        ("python3 /Users/alice/scripts/run.py --token sk-1234567890abcdef", "执行 python"),
        ("npm install --registry=https://user:pass@npm.internal.org", "执行 npm install"),
    ],
)
def test_command_tools_redact_arguments_paths_and_credentials(command, expected_detail):
    kind, detail = classify_tool_activity("exec_command", {"command": command})
    assert kind == "executing"
    assert detail == expected_detail
    assert detail is not None
    assert "alice" not in detail
    assert "Bearer" not in detail
    assert "sk-" not in detail
    assert "internal" not in detail
    assert sanitize_display_text(detail, max_len=80) == detail


def test_command_with_sensitive_executable_name_returns_none_detail():
    kind, detail = classify_tool_activity(
        "Bash",
        {"command": "/Users/alice/bin/sk-1234567890abcdef --flag"},
    )
    assert kind == "executing"
    assert detail is None


def test_reading_searching_browsing_delegating_thinking_and_fallback():
    assert classify_tool_activity("read_file", {"Path": "/Users/alice/repo/collector/redactor.py"}) == (
        "reading",
        "阅读 redactor.py",
    )
    assert classify_tool_activity("Read", json.dumps({"file_path": "/tmp/app.kt"})) == ("reading", "阅读 app.kt")
    assert classify_tool_activity("view_file", {}) == ("reading", None)

    assert classify_tool_activity("Grep", {"pattern": "sk-secret123456789012", "path": "/Users/alice"}) == (
        "searching",
        "检索代码",
    )
    assert classify_tool_activity("Glob", {"pattern": "**/*.kt"}) == ("searching", "查找文件")
    assert classify_tool_activity("find", {"path": "/Users/alice"}) == ("searching", "查找文件")

    assert classify_tool_activity("search_web", {"query": "internal secret query"}) == ("browsing", "检索网页")
    assert classify_tool_activity("WebFetch", {"url": "https://user:pass@secret.internal/doc"}) == (
        "browsing",
        "获取网页",
    )
    assert classify_tool_activity("browser", {"url": "https://example.com"}) == ("browsing", "浏览网页")

    assert classify_tool_activity("invoke_subagent", {"prompt": "secret prompt /Users/alice"}) == (
        "delegating",
        "委派子任务",
    )
    assert classify_tool_activity("Agent", {"description": "run task"}) == ("delegating", "委派子任务")
    assert classify_tool_activity("Task", {}) == ("delegating", "委派子任务")
    assert classify_tool_activity("swarm", {"action": "add"}) == ("delegating", "Swarm 派发成员")
    assert classify_tool_activity("swarm", {"action": "kill"}) == ("delegating", "Swarm 回收成员")
    assert classify_tool_activity("swarm", {"action": "status"}) == ("delegating", "Swarm 编排管理")

    assert classify_tool_activity("update_plan", {}) == ("thinking", "更新计划")
    assert classify_tool_activity("unknown_custom_tool", {"secret": "sk-1234567890123456"}) == ("executing", None)
    assert classify_tool_activity(None, None) == ("executing", None)


@pytest.mark.parametrize(
    "unsafe",
    [
        "编辑 /Users/alice/outbox.py",
        "编辑 ~/secret.txt",
        r"编辑 C:\Users\alice\outbox.py",
        "编辑 sk-1234567890abcdef1234",
        "编辑 Bearer topsecret",
        "编辑 eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature",
        "编辑 password=hunter2",
        "编辑 https://user:pass@example.com/a",
    ],
)
def test_sanitize_activity_detail_rejects_paths_credentials_and_jwts(unsafe):
    assert sanitize_activity_detail(unsafe) is None


def test_editing_file_named_with_credential_or_jwt_returns_none_detail():
    assert classify_tool_activity("edit_file", {"file_path": "/tmp/sk-1234567890abcdef12.py"}) == (
        "editing",
        None,
    )
    assert classify_tool_activity(
        "read_file",
        {"file_path": "/tmp/eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig.txt"},
    ) == ("reading", None)


@pytest.mark.parametrize(
    "tool_name,tool_input,expected",
    [
        # MCP double-underscore splitting across Codex / Claude Code / others
        ("mcp__filesystem__read_file", {"path": "/Users/alice/app/main.py"}, ("reading", "阅读 main.py")),
        ("mcp__plugin_git_repo__edit_file", {"file_path": "/Users/alice/app/config.py"}, ("editing", "编辑 config.py")),
        ("mcp__github__search_code", {"query": "secret"}, ("searching", "检索代码")),
        ("mcp__custom__unknown_op", {"secret": "sk-1234567890abcdef1234"}, ("executing", "调用 MCP 工具")),
        # Antigravity official tools
        ("manage_subagents", {}, ("delegating", "委派子任务")),
        ("post_message", {"text": "hello"}, ("delegating", "Swarm 消息板派单")),
        ("read_board", {}, ("delegating", "读取 Swarm 消息板")),
        ("swarm_wait", {"since": 1}, ("delegating", "Swarm 等待成员响应")),
        ("manage_task", {"Action": "status"}, ("executing", "管理后台任务")),
        ("schedule", {"DurationSeconds": 60}, ("executing", "安排定时任务")),
        ("call_mcp_tool", {"ServerName": "fs", "ToolName": "read_file", "Arguments": {"path": "/tmp/a.py"}}, ("reading", "阅读 a.py")),
        ("call_mcp_tool", {"ServerName": "internal", "ToolName": "custom_rpc"}, ("executing", "调用 MCP 工具")),
        # Codex view_image & multi-agent tools
        ("view_image", {"path": "/Users/alice/screen.png"}, ("reading", "阅读 screen.png")),
        ("wait_agent", {}, ("delegating", "委派子任务")),
        ("send_input", {}, ("delegating", "委派子任务")),
        ("followup_task", {}, ("delegating", "委派子任务")),
        ("resume_agent", {}, ("delegating", "委派子任务")),
        ("close_agent", {}, ("delegating", "委派子任务")),
        ("stop_agent", {}, ("delegating", "委派子任务")),
        ("interrupt_agent", {}, ("delegating", "委派子任务")),
        ("list_agents", {}, ("delegating", "委派子任务")),
        # Claude Code PascalCase & built-in tools
        ("EnterPlanMode", {}, ("thinking", "更新计划")),
        ("ExitPlanMode", {}, ("thinking", "更新计划")),
        ("TaskCreate", {}, ("thinking", "更新计划")),
        ("TaskGet", {}, ("thinking", "更新计划")),
        ("TaskList", {}, ("thinking", "更新计划")),
        ("TaskUpdate", {}, ("thinking", "更新计划")),
        ("PowerShell", {"command": "pytest tests/ -q"}, ("testing", "运行 pytest")),
        ("Monitor", {"command": "git status"}, ("executing", "执行 git status")),
        ("REPL", {}, ("executing", None)),
        ("LSP", {}, ("searching", "检索代码")),
        ("SendMessage", {}, ("delegating", "委派子任务")),
        ("Workflow", {}, ("delegating", "委派子任务")),
        # Kimi Code / WorkBuddy / Qwen Code tools
        ("ReadMediaFile", {"path": "/Users/alice/demo.png"}, ("reading", "阅读 demo.png")),
        ("FetchURL", {"url": "https://example.com"}, ("browsing", "获取网页")),
        ("TodoList", {}, ("thinking", "更新计划")),
        ("AgentSwarm", {}, ("delegating", "委派子任务")),
        ("replace_in_file", {"file_path": "/tmp/app.ts"}, ("editing", "编辑 app.ts")),
        ("list_directory", {}, ("searching", "查看目录")),
        ("create_sub_session", {}, ("delegating", "委派子任务")),
    ],
)
def test_seven_agent_tools_and_mcp_classification(tool_name, tool_input, expected):
    assert classify_tool_activity(tool_name, tool_input) == expected
