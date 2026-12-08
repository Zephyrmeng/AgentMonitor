"""Sub-batch 1A tests for the independent CodeBuddy source (protocol/adapter/probe/installer)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from jsonschema import Draft202012Validator, FormatChecker
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector import hook_installer
from collector._win_proc_probe import parse_windows_tasklist_live_sources
from collector.adapters import codebuddy_hook, workbuddy_hook
from collector.local_titles import lookup_codebuddy_metadata
from collector.local_titles_extra import lookup_codebuddy_metadata as extra_lookup
from collector.outbox import Outbox
from collector.reconciler import find_reconcilable_sessions, parse_ps_live_cli_sources
from collector.redactor import Redactor
from collector.usage_codebuddy_probe import probe_codebuddy_local_usage
from collector.usage_probe import probe_all_local_usage
from desktop_runtime._agent_hooks_extended import check_agent_policy_conflict, resolve_default_agent_target
from shared.protocol import (
    SOURCES,
    project_event_for_features,
    Reducer,
    strip_telemetry_fields_event,
    strip_telemetry_fields_snapshot,
    validate_event,
)
from shared.protocol.telemetry import _LEGACY_SOURCE_FALLBACK

NOW = "2026-12-07T02:00:00Z"
SECRET = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.sig sk-secret1234567890abcd"
CODEBUDDY_PLAN_EVENTS = {
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure",
    "PermissionRequest", "Stop", "StopFailure", "SubagentStart", "SubagentStop",
}
_SCHEMA = json.loads((ROOT / "shared/protocol/schema.json").read_text(encoding="utf-8"))
_WIRE = Draft202012Validator(_SCHEMA, format_checker=FormatChecker())


def _redactor(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    return Redactor({"workspaces": {str(workspace): {"project_id": "project-demo", "project_name": "Demo App"}}}), str(workspace)


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")


def test_protocol_accepts_codebuddy_and_legacy_projection(tmp_path):
    assert "codebuddy" in SOURCES
    assert _LEGACY_SOURCE_FALLBACK["codebuddy"] == "codex_cli"
    assert codebuddy_hook.CODEBUDDY_SOURCE == "codebuddy"
    assert codebuddy_hook.tool_error is workbuddy_hook.tool_error

    redactor, workspace = _redactor(tmp_path)
    with Outbox(":memory:") as queue:
        event = codebuddy_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "cb-proto", "cwd": workspace}, redactor, queue,
        )
    validate_event(event)
    assert event["payload"]["source"] == "codebuddy"

    reducer = Reducer()
    reducer.apply_event(event)
    snapshot = reducer.build_snapshot(NOW)
    _WIRE.validate(snapshot)
    assert snapshot["runs"][0]["source"] == "codebuddy"

    assert strip_telemetry_fields_event(event)["payload"]["source"] == "codex_cli"
    assert event["payload"]["source"] == "codebuddy"
    assert strip_telemetry_fields_snapshot(snapshot)["runs"][0]["source"] == "codex_cli"
    assert project_event_for_features(event, set())["payload"]["source"] == "codex_cli"


def test_codebuddy_hook_full_lifecycle_mapping_activity_and_redaction(tmp_path):
    redactor, workspace = _redactor(tmp_path)
    with Outbox(":memory:") as queue:
        start = codebuddy_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "cb-1", "cwd": workspace, "source": "startup"},
            redactor, queue,
        )
        assert start["event_type"] == "run.started" and start["payload"]["source"] == "codebuddy"

        turn = codebuddy_hook.observe(
            {"hook_event_name": "UserPromptSubmit", "session_id": "cb-1", "cwd": workspace,
             "turn_id": "t-1", "prompt": "标题: CodeBuddy 全链路"},
            redactor, queue,
        )
        assert turn["event_type"] == "turn.started" and turn["payload"]["run_title"] == "CodeBuddy 全链路"

        pre = codebuddy_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "cb-1", "cwd": workspace, "turn_id": "t-1",
             "tool_name": "Read", "tool_use_id": "tu-1", "tool_input": {"file_path": f"{workspace}/app.py"}},
            redactor, queue,
        )
        assert pre["event_type"] == "tool.started" and pre["payload"]["activity"] == "reading"

        post = codebuddy_hook.observe(
            {"hook_event_name": "PostToolUse", "session_id": "cb-1", "cwd": workspace, "turn_id": "t-1",
             "tool_name": "Read", "tool_use_id": "tu-1", "tool_response": {"ok": True, "data": SECRET}},
            redactor, queue,
        )
        assert post["event_type"] == "tool.finished"

        failed = codebuddy_hook.observe(
            {"hook_event_name": "PostToolUseFailure", "session_id": "cb-1", "cwd": workspace, "turn_id": "t-1",
             "tool_name": "Bash", "tool_use_id": "tu-2", "error": f"Command timed out at {workspace} {SECRET}"},
            redactor, queue,
        )
        assert failed["event_type"] == "tool.failed" and failed["payload"]["error_code"] == "timeout"

        approval = codebuddy_hook.observe(
            {"hook_event_name": "PermissionRequest", "session_id": "cb-1", "cwd": workspace, "turn_id": "t-1",
             "tool_name": "Bash", "tool_use_id": "tu-3", "tool_input": {"command": f"cat {SECRET}"}},
            redactor, queue,
        )
        assert approval["event_type"] == "approval.requested"

        stop = codebuddy_hook.observe(
            {"hook_event_name": "Stop", "session_id": "cb-1", "cwd": workspace, "turn_id": "t-1",
             "last_assistant_message": SECRET},
            redactor, queue,
        )
        assert stop["event_type"] == "turn.ended"

        assert codebuddy_hook.observe(
            {"hook_event_name": "SubagentStart", "session_id": "cb-1", "cwd": workspace}, redactor, queue,
        ) is None
        sub = codebuddy_hook.observe(
            {"hook_event_name": "SubagentStart", "session_id": "cb-1", "cwd": workspace,
             "agent_id": "sub-1", "agent_type": "Coder"},
            redactor, queue,
        )
        assert sub["event_type"] == "run.started" and sub["payload"]["parent_run_id"] == start["payload"]["run_id"]
        sub_stop = codebuddy_hook.observe(
            {"hook_event_name": "SubagentStop", "session_id": "cb-1", "cwd": workspace, "agent_id": "sub-1"},
            redactor, queue,
        )
        assert sub_stop["event_type"] == "turn.ended"

        ended = codebuddy_hook.observe(
            {"hook_event_name": "SessionEnd", "session_id": "cb-2", "cwd": workspace, "reason": "exit"},
            redactor, queue,
        )
        cancelled = codebuddy_hook.observe(
            {"hook_event_name": "SessionEnd", "session_id": "cb-3", "cwd": workspace, "reason": "prompt_input_exit"},
            redactor, queue,
        )
        assert ended["event_type"] == "run.completed" and cancelled["event_type"] == "run.cancelled"

        batch, _ = queue.peek_batch(64)
    raw_wire = json.dumps(batch)
    assert workspace not in raw_wire and SECRET not in raw_wire
    assert all(event["payload"]["source"] == "codebuddy" for event in batch)


def test_workbuddy_default_source_and_optional_source_override(tmp_path):
    redactor, workspace = _redactor(tmp_path)
    with Outbox(":memory:") as queue:
        default_event = workbuddy_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "wb-default", "cwd": workspace}, redactor, queue,
        )
        overridden = workbuddy_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "wb-override", "cwd": workspace}, redactor, queue,
            source="codebuddy",
        )
    assert default_event["payload"]["source"] == "workbuddy"
    assert overridden["payload"]["source"] == "codebuddy"


def test_lookup_codebuddy_metadata_shapes_cwd_reminders_and_symlinks(tmp_path):
    assert extra_lookup is lookup_codebuddy_metadata
    base = tmp_path / "cb"
    project = base / "projects" / "demo"
    _write_jsonl(project / "cb-ai.jsonl", [
        {"type": "user", "cwd": "C:\\work\\demo",
         "message": {"role": "user", "content": "<system-reminder>ignore</system-reminder>\n标题: 用户消息标题"}},
        {"type": "ai-title", "aiTitle": "AI 生成标题"},
    ])
    meta = lookup_codebuddy_metadata("cb-ai", codebuddy_dir=base)
    assert meta.title == "AI 生成标题" and meta.cwd == "C:\\work\\demo"

    _write_jsonl(project / "cb-list.jsonl", [
        {"type": "message", "role": "user", "cwd": "C:\\work\\demo2", "content": [
            {"type": "input_text", "text": "<system-reminder>noise</system-reminder>"},
            {"type": "text", "text": "标题: 数组消息标题"},
        ]},
    ])
    meta = lookup_codebuddy_metadata("cb-list", codebuddy_dir=base)
    assert meta.title == "数组消息标题" and meta.cwd == "C:\\work\\demo2"

    _write_jsonl(project / "cb-nested.jsonl", [
        {"type": "message", "cwd": "C:\\work\\demo3",
         "message": {"role": "user", "content": "标题: 嵌套真实标题\n<system-reminder>unclosed"}},
    ])
    assert lookup_codebuddy_metadata("cb-nested", codebuddy_dir=base).title == "嵌套真实标题"

    _write_jsonl(project / "cb-none.jsonl", [
        {"type": "assistant", "content": "标题: 不应导出"},
        {"type": "message", "role": "user", "content": "<system-reminder>only</system-reminder>"},
    ])
    meta = lookup_codebuddy_metadata("cb-none", codebuddy_dir=base)
    assert meta.title is None and meta.cwd is None
    assert lookup_codebuddy_metadata("../escape", codebuddy_dir=base).title is None

    _write_jsonl(project / "cb-tx.jsonl", [{"type": "ai-title", "aiTitle": "扫描标题"}])
    preferred = base / "projects" / "other"
    _write_jsonl(preferred / "cb-tx.jsonl", [{"type": "ai-title", "aiTitle": "转录标题"}])
    meta = lookup_codebuddy_metadata("cb-tx", transcript_path=preferred / "cb-tx.jsonl", codebuddy_dir=base)
    assert meta.title == "转录标题"

    outside = tmp_path / "outside-cb.jsonl"
    _write_jsonl(outside, [{"type": "ai-title", "aiTitle": "外部符号链接标题"}])
    link = project / "cb-link.jsonl"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")
    assert lookup_codebuddy_metadata("cb-link", codebuddy_dir=base).title is None


def test_codebuddy_hook_default_metadata_lookup_uses_transcript(tmp_path, monkeypatch):
    base = tmp_path / "cb"
    monkeypatch.setenv("AGENT_MONITOR_CODEBUDDY_DIR", str(base))
    transcript = base / "projects" / "demo" / "cb-meta.jsonl"
    _write_jsonl(transcript, [
        {"type": "user", "cwd": "C:\\work\\demo", "message": {"role": "user", "content": "标题: 元数据标题"}},
    ])
    redactor, _workspace = _redactor(tmp_path)
    with Outbox(":memory:") as queue:
        event = codebuddy_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "cb-meta", "transcript_path": str(transcript)},
            redactor, queue,
        )
    assert event["payload"]["run_title"] == "元数据标题"


def _usage_record(timestamp, message_id, raw, *, credit=None, role="assistant"):
    raw = dict(raw)
    if credit is not None:
        raw["credit"] = credit
    record = {"type": "message", "role": role, "timestamp": timestamp, "providerData": {"rawUsage": raw}}
    if message_id is not None:
        record["id"] = message_id
    return record


def test_probe_codebuddy_local_usage_dedupes_streams_filters_yesterday_and_credits(tmp_path):
    base = tmp_path / "cb"
    project = base / "projects" / "demo"
    project.mkdir(parents=True)
    rows = [
        _usage_record("2026-12-06T23:00:00Z", "old", {"prompt_tokens": 9999, "completion_tokens": 9999}, credit=9),
        _usage_record("2026-12-07T01:00:00Z", "m1", {
            "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120, "cache_read_input_tokens": 50,
        }, credit=1.5),
        _usage_record("2026-12-07T01:01:00Z", "m1", {
            "prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130, "cache_read_input_tokens": 50,
        }, credit=2.0),
        {"type": "message", "timestamp": "2026-12-07T02:00:00Z", "message": {
            "id": "m2", "role": "assistant",
            "providerData": {"rawUsage": {"input_tokens": 40, "output_tokens": 10, "cached_input_tokens": 5},
                             "credits": 0.5},
        }},
        {"type": "message", "role": "user", "timestamp": "2026-12-07T03:00:00Z",
         "providerData": {"rawUsage": {"prompt_tokens": 7777, "credit": 7}}},
        _usage_record("2026-12-07T04:00:00Z", None, {"prompt_tokens": 10, "completion_tokens": 5}, credit=0.25),
    ]
    _write_jsonl(project / "session.jsonl", rows)

    result = probe_codebuddy_local_usage(
        codebuddy_dir=base, now="2026-12-07T12:00:00Z", local_tz=timezone.utc,
    )
    assert result is not None
    assert result["source"] == "codebuddy"
    assert result["quota_kind"] == "local_usage_only"
    assert result["today_input_tokens"] == 150
    assert result["today_output_tokens"] == 45
    assert result["today_total_tokens"] == 195
    assert result["today_cached_input_tokens"] == 55
    assert result["today_used_credits"] == 2.75 and result["credits_unit"] == "Credits"
    assert result["source_updated_at"] == "2026-12-07T04:00:00Z"

    assert probe_codebuddy_local_usage(codebuddy_dir=tmp_path / "missing") is None
    empty = tmp_path / "empty"
    empty.mkdir()
    assert probe_codebuddy_local_usage(codebuddy_dir=empty, now="2026-12-07T12:00:00Z") is None
    for budget in (0, -1, float("nan")):
        assert probe_codebuddy_local_usage(
            codebuddy_dir=base, now="2026-12-07T12:00:00Z", time_budget=budget,
        ) is None

    stale = tmp_path / "cb-stale"
    stale_project = stale / "projects" / "demo"
    stale_project.mkdir(parents=True)
    live_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_file = stale_project / "stale.jsonl"
    _write_jsonl(stale_file, [_usage_record(live_ts, "fresh", {"prompt_tokens": 5, "completion_tokens": 5})])
    old_epoch = time.time() - 3 * 86400
    os.utime(stale_file, (old_epoch, old_epoch))
    assert probe_codebuddy_local_usage(codebuddy_dir=stale) is None


def test_probe_all_local_usage_integrates_codebuddy_without_touching_home(tmp_path):
    base = tmp_path / "cb"
    _write_jsonl(base / "projects" / "demo" / "s.jsonl", [
        _usage_record("2026-12-07T01:00:00Z", "m1", {"prompt_tokens": 12, "completion_tokens": 3}),
    ])
    empty = tmp_path / "empty"
    empty.mkdir()
    summary = probe_all_local_usage(
        now=datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc), local_tz=timezone.utc,
        codex_dir=empty, antigravity_dir=empty, claude_dir=empty, kimi_dir=empty, workbuddy_dir=empty,
        codebuddy_dir=base, zcode_dir=empty, qwen_dir=empty, qoder_dir=empty, dsh_dir=empty, state_dir=empty,
    )
    assert summary is not None
    assert [item["source"] for item in summary["sources"]] == ["codebuddy"]
    assert summary["sources"][0]["today_total_tokens"] == 15


def test_hook_cli_codebuddy_aliases_emit_only_neutral_json(tmp_path):
    base = tmp_path / "cb"
    transcript = base / "projects" / "demo" / "cb-cli.jsonl"
    _write_jsonl(transcript, [{"type": "ai-title", "aiTitle": "CLI 标题"}])
    database, mapping = tmp_path / "outbox.sqlite", tmp_path / "mapping.json"
    mapping.write_text(json.dumps({"workspaces": {}}), encoding="utf-8")
    env = {**os.environ, "AGENT_MONITOR_CODEBUDDY_DIR": str(base)}
    payload = {"hook_event_name": "SessionStart", "session_id": "cb-cli", "transcript_path": str(transcript)}
    for index, source in enumerate(("codebuddy", "cbc")):
        payload["session_id"] = f"cb-cli-{index}"
        proc = subprocess.run(
            [sys.executable, "-IB", str(ROOT / "collector/hook_cli.py"), source, str(database), str(mapping)],
            input=json.dumps(payload), capture_output=True, text=True, timeout=5, env=env, check=True,
        )
        assert proc.returncode == 0 and proc.stdout.strip() == "{}" and proc.stderr == ""
    with Outbox(database) as outbox:
        batch, _ = outbox.peek_batch(10)
    assert len(batch) == 2
    assert all(event["payload"]["source"] == "codebuddy" for event in batch)
    assert all(event["payload"]["run_title"] == "CLI 标题" for event in batch)


def test_hook_installer_codebuddy_full_cycle_and_workbuddy_isolation(tmp_path, monkeypatch):
    codebuddy_dir, workbuddy_dir = tmp_path / "codebuddy_cfg", tmp_path / "workbuddy_cfg"
    codebuddy_dir.mkdir()
    workbuddy_dir.mkdir()
    monkeypatch.setenv("CODEBUDDY_CONFIG_DIR", str(codebuddy_dir))
    monkeypatch.setenv("WORKBUDDY_CONFIG_DIR", str(workbuddy_dir))
    for key in ("AGENT_MONITOR_CODEBUDDY_DIR", "AGENT_MONITOR_WORKBUDDY_DIR"):
        monkeypatch.delenv(key, raising=False)

    assert resolve_default_agent_target("codebuddy") == codebuddy_dir / "settings.json"
    assert resolve_default_agent_target("cbc") == codebuddy_dir / "settings.json"
    assert resolve_default_agent_target("workbuddy") == workbuddy_dir / "settings.json"
    assert resolve_default_agent_target(
        "workbuddy", home=tmp_path / "home", env={"CODEBUDDY_CONFIG_DIR": str(codebuddy_dir)},
    ) == tmp_path / "home" / ".workbuddy" / "settings.json"

    target = codebuddy_dir / "settings.json"
    original = {
        "enabledPlugins": {"demo@market": True},
        "sandbox": {"mode": "read-only"},
        "hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo user"}]}]},
    }
    target.write_text(json.dumps(original, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    before = target.read_text(encoding="utf-8")
    command = hook_installer.build_hook_command(
        "codebuddy", ROOT, tmp_path / "outbox.sqlite", tmp_path / "mapping.json",
    )

    dry = hook_installer.install_agent_hooks("codebuddy", target, command, apply=False)
    assert dry.changed and not dry.applied and target.read_text(encoding="utf-8") == before
    new_target = codebuddy_dir / "new" / "settings.json"
    assert hook_installer.install_agent_hooks("codebuddy", new_target, command, apply=False).changed
    assert not new_target.exists()

    applied = hook_installer.install_agent_hooks("codebuddy", target, command, apply=True)
    assert applied.applied and applied.backup_path is not None and applied.backup_path.is_file()
    document = json.loads(target.read_text(encoding="utf-8"))
    assert document["enabledPlugins"] == original["enabledPlugins"]
    assert document["sandbox"] == original["sandbox"]
    assert document["hooks"]["PreToolUse"][0] == original["hooks"]["PreToolUse"][0]
    assert set(document["hooks"]) == CODEBUDDY_PLAN_EVENTS
    assert document["hooks"]["SessionStart"][0]["hooks"][0] == {"type": "command", "command": command, "timeout": 2}
    for name in ("PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest"):
        assert document["hooks"][name][-1]["matcher"] == "*"
    for name in ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "SubagentStart", "SubagentStop"):
        assert "matcher" not in document["hooks"][name][-1]

    again = hook_installer.install_agent_hooks("codebuddy", target, command, apply=True)
    assert not again.applied and not again.changed

    uninstall_dry = hook_installer.uninstall_agent_hooks("codebuddy", target, command=command, apply=False)
    assert uninstall_dry.changed and not uninstall_dry.applied
    uninstall = hook_installer.uninstall_agent_hooks("codebuddy", target, command=command, apply=True)
    assert uninstall.applied and uninstall.backup_path is not None
    restored = json.loads(target.read_text(encoding="utf-8"))
    assert restored["enabledPlugins"] == original["enabledPlugins"]
    assert restored["hooks"]["PreToolUse"] == original["hooks"]["PreToolUse"]
    assert set(restored["hooks"]) == {"PreToolUse"}

    rollback = hook_installer.rollback(target, uninstall.backup_path, apply=True)
    assert rollback.applied and rollback.changed
    assert set(json.loads(target.read_text(encoding="utf-8"))["hooks"]) == CODEBUDDY_PLAN_EVENTS
    assert not (workbuddy_dir / "settings.json").exists()

    handler = {"type": "command", "command": "python -IB /opt/agentmonitor/collector/hook_cli.py cbc /tmp/o /tmp/m"}
    assert hook_installer.is_managed_handler(handler, source="codebuddy")
    assert not hook_installer.is_managed_handler(handler, source="workbuddy")
    assert check_agent_policy_conflict("codebuddy", {"disableAllHooks": True}, platform="test", env={})
    assert check_agent_policy_conflict("codebuddy", {"allowManagedHooksOnly": True}, platform="test", env={})
    assert check_agent_policy_conflict("codebuddy", {}, platform="test", env={}) is None


def test_win_proc_and_reconciler_keep_codebuddy_separate_from_workbuddy():
    csv_sample = "\r\n".join([
        '"CodeBuddy.exe","11","Console","1","1 K"',
        '"WorkBuddy.exe","12","Console","1","1 K"',
        '"cbc.exe","13","Console","1","1 K"',
    ])
    assert parse_windows_tasklist_live_sources(csv_sample) == {"codebuddy", "workbuddy"}
    ps_sample = "\n".join([
        "node /usr/local/lib/node_modules/@tencent/codebuddy/bin/codebuddy.js",
        "node /usr/local/lib/node_modules/@tencent/workbuddy/bin/workbuddy.js",
        "/opt/homebrew/bin/cbc --help",
        "/Applications/CodeBuddy.app/Contents/MacOS/CodeBuddy",
    ])
    assert parse_ps_live_cli_sources(ps_sample) == {"codebuddy", "workbuddy"}

    open_sessions = {"run-cb": {"source": "codebuddy", "work_state": "running", "updated_at": 100.0}}
    assert find_reconcilable_sessions(
        open_sessions, now=200.0, grace_seconds=45.0, live_cli_sources={"workbuddy"},
    ) == [("run-cb", "run.cancelled")]
    assert find_reconcilable_sessions(
        open_sessions, now=200.0, grace_seconds=45.0, live_cli_sources={"codebuddy"},
    ) == []
