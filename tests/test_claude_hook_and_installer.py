"""Tests for Claude Code read-only hook adapter and atomic backup/rollback installer."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.adapters import claude_hook
from collector.hook_installer import (
    BACKUP_PREFIX,
    CLAUDE_PLAN_PATH,
    build_claude_hook_command,
    install_claude_hooks,
    is_managed_handler,
    load_claude_patch_plan,
    main as installer_main,
    rollback,
    uninstall_claude_hooks,
)
from collector.redactor import Redactor

PRIVATE = "/private/OTHER_PROJECT_DO_NOT_EXPORT"
SECRET_PROMPT = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.sig /Users/alice/secret.txt"


class MockHookQueue:
    """Captures observe_hook calls as V1-shaped event envelopes before Wave 2 schema merge."""

    def __init__(self):
        self.calls: list[dict] = []
        self.raw_session_ids: list[str | None] = []

    def observe_hook(self, identity, kind, *, turn=None, request=None, error=None, new_turn=False, raw_session_id=None):
        payload = {**identity, "turn_id": turn or "turn-fallback", "request_id": request}
        if error is not None:
            payload["error_code"] = error
        event = {
            "protocol_version": 1,
            "event_type": kind,
            "payload": payload,
            "new_turn": new_turn,
        }
        self.calls.append(event)
        self.raw_session_ids.append(raw_session_id)
        return event


def _sample_record(hook_name: str, **extra) -> dict:
    base = {
        "session_id": PRIVATE,
        "cwd": PRIVATE,
        "turn_id": "raw-turn-id",
        "hook_event_name": hook_name,
        "prompt": PRIVATE,
        "tool_input": {"path": PRIVATE, "secret": SECRET_PROMPT},
    }
    base.update(extra)
    return base


@pytest.mark.parametrize(("hook_name", "extra", "expected_kind"), [
    ("SessionStart", {}, "run.started"),
    ("UserPromptSubmit", {}, "turn.started"),
    ("PreToolUse", {"tool_name": "Read"}, "tool.started"),
    ("PreToolUse", {"tool_name": "AskUserQuestion", "tool_use_id": "tu-ask-1"}, "reply.requested"),
    ("PreToolUse", {"tool_name": "ExitPlanMode", "tool_use_id": "tu-plan-1"}, "approval.requested"),
    ("PostToolUse", {"tool_name": "Read"}, "tool.finished"),
    ("PostToolUseFailure", {"tool_name": "Bash", "error": "Exit code 1"}, "tool.failed"),
    ("PermissionRequest", {"tool_name": "Bash"}, "approval.requested"),
    ("PermissionDenied", {"tool_name": "Bash", "reason": "blocked by auto classifier"}, "tool.failed"),
    ("Notification", {"notification_type": "idle_prompt"}, "run.idle"),
    ("Notification", {"notification_type": "permission_prompt"}, "approval.requested"),
    ("Elicitation", {"elicitation_id": "el-1", "mcp_server_name": "demo"}, "reply.requested"),
    ("ElicitationResult", {"elicitation_id": "el-1", "mcp_server_name": "demo"}, "reply.received"),
    ("Stop", {}, "turn.ended"),
    ("StopFailure", {"error": "rate_limit"}, "stop_failure"),
    ("SubagentStart", {"agent_id": "sub-1", "agent_type": "Explore"}, "run.started"),
    ("SubagentStop", {"agent_id": "sub-1"}, "turn.ended"),
    ("SessionEnd", {"reason": "clear"}, "run.completed"),
    ("SessionEnd", {"reason": "prompt_input_exit"}, "run.cancelled"),
])
def test_claude_hook_event_mapping_and_redaction(hook_name, extra, expected_kind):
    queue = MockHookQueue()
    redactor = Redactor({"workspaces": {PRIVATE: {"project_id": "project-demo", "project_name": "Demo App"}}})
    event = claude_hook.observe(_sample_record(hook_name, **extra), redactor, queue)
    assert event is not None and len(queue.calls) == 1
    assert event["event_type"] == expected_kind
    assert event["new_turn"] is (hook_name == "UserPromptSubmit")
    assert queue.raw_session_ids == [PRIVATE]

    payload = event["payload"]
    assert payload["source"] == claude_hook.CLAUDE_SOURCE == "claude_code"
    assert payload["project_id"] == "project-demo"
    assert payload["project_name"] == "Demo App"
    assert (payload["task_id"], payload["task_id_confirmed"]) == (None, False)
    assert payload["capabilities"]["approval_wait"] == "supported"
    assert PRIVATE not in json.dumps(event)
    assert SECRET_PROMPT not in json.dumps(event)
    assert "raw-turn-id" not in json.dumps(event)

    is_sub = hook_name.startswith("Subagent")
    assert (payload["parent_run_id"] is not None) is is_sub
    if is_sub:
        assert payload["run_id"].startswith("child-")
        assert payload["parent_run_id"].startswith("run-")
        assert payload["run_id"] != payload["parent_run_id"]
        assert payload["capabilities"]["parent_relation"] == "supported"
        assert "sub-1" not in json.dumps(payload)
    else:
        assert payload["run_id"].startswith("run-")

    if hook_name == "PermissionRequest" or (hook_name == "Notification" and expected_kind == "approval.requested"):
        assert payload["request_id"] is None
    elif expected_kind in ("reply.requested", "approval.requested", "reply.received"):
        assert payload["request_id"] and payload["request_id"].startswith("request-")
        assert "tu-" not in json.dumps(payload) and "el-1" not in json.dumps(payload)


def test_claude_hook_subagent_requires_child_id_and_ignores_unknown_events():
    queue = MockHookQueue()
    redactor = Redactor()
    assert claude_hook.observe(_sample_record("SubagentStart"), redactor, queue) is None
    assert claude_hook.observe(_sample_record("SubagentStop"), redactor, queue) is None
    assert claude_hook.observe(_sample_record("UnknownEvent"), redactor, queue) is None
    assert claude_hook.observe({"hook_event_name": "Stop"}, redactor, queue) is None
    assert claude_hook.observe("not-a-dict", redactor, queue) is None
    assert queue.calls == []

    # subagent_id fallback is supported and links back to the exact parent run_id.
    parent = claude_hook.observe(_sample_record("SessionStart"), redactor, queue)
    child = claude_hook.observe(_sample_record("SubagentStart", subagent_id="worker-9"), redactor, queue)
    assert child is not None and parent is not None
    assert child["payload"]["parent_run_id"] == parent["payload"]["run_id"]


@pytest.mark.parametrize(("response", "expected_code"), [
    ({"timed_out": True}, "timeout"),
    ({"error_code": "timeout"}, "timeout"),
    ({"exit_code": 1, "stderr": PRIVATE}, "nonzero_exit"),
    ({"exitCode": 2}, "nonzero_exit"),
    ({"error_code": "denied"}, "denied"),
    ({"error_code": "unavailable"}, "unavailable"),
    ({"isError": True, "content": PRIVATE}, "other"),
    ({"is_error": True}, "other"),
    ({"success": False}, "other"),
    ({"error": "failed"}, "other"),
])
def test_claude_hook_post_tool_use_error_classification(response, expected_code):
    queue = MockHookQueue()
    event = claude_hook.observe(_sample_record("PostToolUse", tool_response=response), Redactor(), queue)
    assert event is not None
    assert event["event_type"] == "tool.failed"
    assert event["payload"]["error_code"] == expected_code
    assert PRIVATE not in json.dumps(event)


def test_claude_hook_post_tool_use_zero_or_bool_exit_not_failure():
    queue = MockHookQueue()
    ev_zero = claude_hook.observe(_sample_record("PostToolUse", tool_response={"exit_code": 0}), Redactor(), queue)
    ev_bool = claude_hook.observe(_sample_record("PostToolUse", tool_response={"exit_code": True}), Redactor(), queue)
    assert ev_zero["event_type"] == "tool.finished" and "error_code" not in ev_zero["payload"]
    assert ev_bool["event_type"] == "tool.finished" and "error_code" not in ev_bool["payload"]


def test_claude_hook_activity_classifier_and_title_lookup():
    queue = MockHookQueue()
    redactor = Redactor()

    def classifier(tool_name, tool_input):
        if tool_name == "Edit":
            return ("editing", "编辑 pairing.py")
        if tool_name == "Leaky":
            return ("reading", "/Users/alice/private/secret.py")
        if tool_name == "Bogus":
            return ("unknown_activity", "ignored")
        return ("executing", "运行命令")

    # PreToolUse injects sanitized activity & detail.
    ev_edit = claude_hook.observe(
        _sample_record("PreToolUse", tool_name="Edit", tool_input={"file_path": "/Users/a/pairing.py"}),
        redactor, queue, activity_classifier=classifier,
    )
    assert ev_edit["payload"]["activity"] == "editing"
    assert ev_edit["payload"]["activity_detail"] == "编辑 pairing.py"

    # Leaky detail is scrubbed by sanitize_display_text; invalid activity kind is dropped.
    ev_leaky = claude_hook.observe(
        _sample_record("PreToolUse", tool_name="Leaky"), redactor, queue, activity_classifier=classifier,
    )
    assert ev_leaky["payload"]["activity"] == "reading"
    assert "activity_detail" not in ev_leaky["payload"]

    ev_bogus = claude_hook.observe(
        _sample_record("PreToolUse", tool_name="Bogus"), redactor, queue, activity_classifier=classifier,
    )
    assert "activity" not in ev_bogus["payload"] and "activity_detail" not in ev_bogus["payload"]

    # AskUserQuestion transitions to reply.requested without mislabeling as tool execution.
    ev_ask = claude_hook.observe(
        _sample_record("PreToolUse", tool_name="AskUserQuestion", tool_use_id="u1"),
        redactor, queue, activity_classifier=classifier,
    )
    assert ev_ask["event_type"] == "reply.requested" and "activity" not in ev_ask["payload"]

    # UserPromptSubmit and PostToolUse set activity == "thinking" when classifier is provided.
    ev_prompt = claude_hook.observe(
        _sample_record("UserPromptSubmit", prompt="标题: 配对码模块实现\n详细需求..."),
        redactor, queue, activity_classifier=classifier,
    )
    assert ev_prompt["payload"]["activity"] == "thinking"
    assert ev_prompt["payload"]["run_title"] == "配对码模块实现"

    ev_post = claude_hook.observe(
        _sample_record("PostToolUse", tool_name="Edit"),
        redactor, queue, activity_classifier=classifier,
        title_lookup=lambda sid: "本地索引标题",
    )
    assert ev_post["payload"]["activity"] == "thinking"
    assert ev_post["payload"]["run_title"] == "本地索引标题"


def test_claude_patch_plan_matches_adapter_events():
    plan = load_claude_patch_plan(CLAUDE_PLAN_PATH)
    assert plan["source"] == claude_hook.CLAUDE_SOURCE
    assert set(plan["events"]) == {
        "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure",
        "PermissionRequest", "PermissionDenied", "Notification", "Elicitation", "ElicitationResult",
        "Stop", "StopFailure", "SubagentStart", "SubagentStop", "SessionEnd",
    }
    assert set(plan["matcher_events"]) == {
        "PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest",
        "PermissionDenied", "Notification", "Elicitation", "ElicitationResult",
    }
    assert not ({"WorktreeCreate", "WorktreeRemove", "MessageDisplay"} & set(plan["events"]))
    for key in ("flat_group", "matcher_group"):
        handler = plan[key]["hooks"][0]
        assert handler["timeout"] == 2
        assert handler["onFailure"] == "continue"


def test_installer_preserves_existing_settings_idempotent_install_uninstall_and_rollback(tmp_path):
    settings = tmp_path / "settings.json"
    original_obj = {
        "model": "claude-sonnet",
        "permissions": {"allow": ["Read"]},
        "env": {"FOO": "bar"},
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "user-guard.sh", "timeout": 5}]}
            ],
            "Stop": [
                {"hooks": [{"type": "command", "command": "user-notify.sh"}]}
            ],
            "CustomUserHook": [
                {"hooks": [{"type": "command", "command": "keep-me.sh"}]}
            ],
        },
    }
    # Preserve non-standard formatting (4-space indent + CRLF) to test byte-exact rollback.
    original_bytes = (json.dumps(original_obj, indent=4) + "\r\n").encode("utf-8")
    settings.write_bytes(original_bytes)
    settings.chmod(0o640)

    cmd = build_claude_hook_command(tmp_path / "repo", tmp_path / "outbox.sqlite", tmp_path / "mapping.json")
    assert is_managed_handler({"type": "command", "command": cmd})
    assert not is_managed_handler({"type": "command", "command": "user-guard.sh"})

    # Dry-run never mutates target or creates backups.
    dry = install_claude_hooks(settings, cmd, apply=False)
    assert dry.changed is True and dry.applied is False and dry.backup_path is None
    assert settings.read_bytes() == original_bytes
    assert list(tmp_path.glob(f"{BACKUP_PREFIX}*")) == []

    # First apply writes atomically after creating a 0600 timestamped backup.
    applied = install_claude_hooks(settings, cmd, apply=True)
    assert applied.changed is True and applied.applied is True and applied.backup_path is not None
    assert applied.backup_path.parent == tmp_path
    assert applied.backup_path.name.startswith(BACKUP_PREFIX)
    assert stat.S_IMODE(applied.backup_path.stat().st_mode) == 0o600
    assert applied.backup_path.read_bytes() == original_bytes
    assert stat.S_IMODE(settings.stat().st_mode) == 0o640

    installed_doc = json.loads(settings.read_text(encoding="utf-8"))
    assert installed_doc["model"] == "claude-sonnet"
    assert installed_doc["permissions"] == {"allow": ["Read"]}
    assert installed_doc["env"] == {"FOO": "bar"}
    assert installed_doc["hooks"]["CustomUserHook"] == original_obj["hooks"]["CustomUserHook"]
    assert installed_doc["hooks"]["PreToolUse"][0] == original_obj["hooks"]["PreToolUse"][0]
    assert installed_doc["hooks"]["PreToolUse"][1]["matcher"] == "*"
    assert installed_doc["hooks"]["PreToolUse"][1]["hooks"][0]["command"] == cmd
    assert installed_doc["hooks"]["Stop"][0] == original_obj["hooks"]["Stop"][0]
    assert installed_doc["hooks"]["Stop"][1]["hooks"][0]["command"] == cmd

    # Second install is a clean no-op without creating extra backups.
    backups_before = list(tmp_path.glob(f"{BACKUP_PREFIX}*"))
    again = install_claude_hooks(settings, cmd, apply=True)
    assert again.changed is False and again.applied is False and again.backup_path is None
    assert list(tmp_path.glob(f"{BACKUP_PREFIX}*")) == backups_before

    # Upgrading to a new checkout path replaces in-place without duplicating entries.
    new_cmd = build_claude_hook_command(tmp_path / "repo-v2", tmp_path / "outbox.sqlite", tmp_path / "mapping.json")
    upgraded = install_claude_hooks(settings, new_cmd, apply=True)
    assert upgraded.changed is True and upgraded.applied is True
    upgraded_doc = json.loads(settings.read_text(encoding="utf-8"))
    assert len(upgraded_doc["hooks"]["PreToolUse"]) == 2
    assert upgraded_doc["hooks"]["PreToolUse"][1]["hooks"][0]["command"] == new_cmd

    # Uninstall removes only Agent Monitor hooks and leaves user hooks + mixed group intact.
    upgraded_doc["hooks"]["Stop"][0]["hooks"].append({"type": "command", "command": new_cmd, "timeout": 2})
    settings.write_text(json.dumps(upgraded_doc, indent=2) + "\n", encoding="utf-8")

    uninstalled = uninstall_claude_hooks(settings, apply=True)
    assert uninstalled.changed is True and uninstalled.applied is True and uninstalled.backup_path is not None
    after_un = json.loads(settings.read_text(encoding="utf-8"))
    assert after_un == original_obj

    # Second uninstall is an idempotent no-op.
    un_again = uninstall_claude_hooks(settings, apply=True)
    assert un_again.changed is False and un_again.applied is False and un_again.backup_path is None

    # Rollback restores the exact original bytes (including 4-space indent & CRLF).
    restored = rollback(settings, applied.backup_path)
    assert restored.applied is True
    assert settings.read_bytes() == original_bytes

    # Rollback can also recreate a deleted target file from backup.
    settings.unlink()
    recreated = rollback(settings, applied.backup_path)
    assert recreated.applied is True and recreated.changed is True
    assert settings.read_bytes() == original_bytes


def test_installer_rejects_symlinks_and_corrupt_json(tmp_path):
    real_file = tmp_path / "real.json"
    real_file.write_text("{}\n", encoding="utf-8")
    sym_target = tmp_path / "settings-link.json"
    sym_target.symlink_to(real_file)
    broken_sym = tmp_path / "broken-link.json"
    broken_sym.symlink_to(tmp_path / "missing.json")
    cmd = build_claude_hook_command(tmp_path, tmp_path / "db", tmp_path / "map")

    for bad_target in (sym_target, broken_sym):
        with pytest.raises(ValueError, match="symlink"):
            install_claude_hooks(bad_target, cmd, apply=True)
        with pytest.raises(ValueError, match="symlink"):
            uninstall_claude_hooks(bad_target, apply=True)
        with pytest.raises(ValueError, match="symlink"):
            rollback(bad_target, real_file)

    # Reject symlink backup file on rollback.
    normal_target = tmp_path / "normal.json"
    normal_target.write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="symlink"):
        rollback(normal_target, sym_target)

    # Reject invalid JSON and non-object JSON without touching file.
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid JSON"):
        install_claude_hooks(corrupt, cmd, apply=True)

    array_json = tmp_path / "array.json"
    array_json.write_text("[]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        install_claude_hooks(array_json, cmd, apply=True)


def test_installer_cli_defaults_to_dry_run_and_applies_only_with_flag(tmp_path, capsys):
    target = tmp_path / "claude-settings.json"
    target.write_text('{"theme": "dark"}\n', encoding="utf-8")
    cmd = build_claude_hook_command(tmp_path / "repo", tmp_path / "outbox.sqlite", tmp_path / "mapping.json")

    # Default CLI invocation is dry-run: zero writes, zero backups.
    rc_dry = installer_main(["install", "--target", str(target), "--command", cmd])
    out_dry, err_dry = capsys.readouterr()
    assert rc_dry == 0 and err_dry == "" and "[DRY-RUN]" in out_dry
    assert json.loads(target.read_text(encoding="utf-8")) == {"theme": "dark"}
    assert list(tmp_path.glob(f"{BACKUP_PREFIX}*")) == []

    # Explicit --apply writes hooks and creates 0600 backup.
    rc_apply = installer_main(["install", "--target", str(target), "--command", cmd, "--apply"])
    out_apply, err_apply = capsys.readouterr()
    assert rc_apply == 0 and err_apply == "" and "[APPLIED]" in out_apply
    backups = list(tmp_path.glob(f"{BACKUP_PREFIX}*"))
    assert len(backups) == 1 and stat.S_IMODE(os.stat(backups[0]).st_mode) == 0o600
    assert "hooks" in json.loads(target.read_text(encoding="utf-8"))

    # CLI rollback defaults to dry-run too.
    rc_rb_dry = installer_main(["rollback", "--target", str(target), "--backup", str(backups[0])])
    out_rb_dry, _ = capsys.readouterr()
    assert rc_rb_dry == 0 and "[DRY-RUN]" in out_rb_dry
    assert "hooks" in json.loads(target.read_text(encoding="utf-8"))

    rc_rb_apply = installer_main(["rollback", "--target", str(target), "--backup", str(backups[0]), "--apply"])
    out_rb_apply, _ = capsys.readouterr()
    assert rc_rb_apply == 0 and "[APPLIED]" in out_rb_apply
    assert target.read_text(encoding="utf-8") == '{"theme": "dark"}\n'


def test_installer_fresh_file_and_spaced_paths(tmp_path):
    target = tmp_path / "nested dir" / "settings.json"
    repo_with_spaces = tmp_path / "Agent Monitor Repo"
    cmd = build_claude_hook_command(repo_with_spaces, tmp_path / "state dir/outbox.sqlite", tmp_path / "map.json")
    assert is_managed_handler({"type": "command", "command": cmd})

    res = install_claude_hooks(target, cmd, apply=True)
    assert res.applied is True and res.changed is True and res.backup_path is None
    assert target.exists() and stat.S_IMODE(target.stat().st_mode) == 0o600

    res2 = install_claude_hooks(target, cmd, apply=True)
    assert res2.changed is False and res2.applied is False

    un = uninstall_claude_hooks(target, apply=True)
    assert un.applied is True and un.changed is True and un.backup_path is not None
    assert json.loads(target.read_text(encoding="utf-8")) == {"hooks": {}}


def test_python310_without_tomllib_imports_and_degrades_safely(tmp_path):
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[1]
    script = (
        "import builtins, pathlib, sys\n"
        "real_import = builtins.__import__\n"
        "def block_toml(name, *args, **kwargs):\n"
        "    if name in ('tomllib', 'tomli'):\n"
        "        raise ModuleNotFoundError(f'No module named {name!r}')\n"
        "    return real_import(name, *args, **kwargs)\n"
        "builtins.__import__ = block_toml\n"
        "sys.modules.pop('tomllib', None)\n"
        "sys.modules.pop('tomli', None)\n"
        "import collector.hook_installer as hi\n"
        "import desktop_runtime._agent_hooks_extended as ext\n"
        "import desktop_runtime._agent_hooks_toml as kt\n"
        "assert ext.tomllib is None and kt.tomllib is None\n"
        "req_file = pathlib.Path(sys.argv[1]) / 'requirements.toml'\n"
        "req_file.write_text('allow_managed_hooks_only = true\\n', encoding='utf-8')\n"
        "assert ext.codex_managed_hooks_only('darwin', {'AGENT_MONITOR_CODEX_REQUIREMENTS': str(req_file)}) is False\n"
        "assert kt.parse_kimi_toml(None) == ('', {}, [])\n"
        "try:\n"
        "    kt.parse_kimi_toml(b'[[hooks]]\\nevent = \"Stop\"\\n')\n"
        "except kt.TomlHookError as exc:\n"
        "    assert 'Python 3.11+' in str(exc)\n"
        "else:\n"
        "    raise AssertionError('Expected TomlHookError when tomllib is absent')\n"
        "assert 'events' in hi.load_claude_patch_plan()\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        env={**os.environ, "PYTHONPATH": str(repo_root)},
        capture_output=True, text=True, timeout=10,
    )
    assert res.returncode == 0, res.stderr
