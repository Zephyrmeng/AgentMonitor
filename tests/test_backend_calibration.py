"""Calibration regression tests for Antigravity, Codex, Claude Code, and unkeyed wait resolution."""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.adapters import antigravity_hook, claude_hook, codex_hook
from collector.outbox import Outbox
from collector.redactor import Redactor, alias
from shared.protocol import Reducer, validate_event
from test_reducer import NOW, WIRE, events, state, step

PRIVATE = "/private/OTHER_PROJECT_DO_NOT_EXPORT"
PLAN = ROOT / "collector/install_plan"


def test_multiple_unkeyed_approvals_in_same_turn_reopen_while_blocking_stale_replay():
    base = events("bound_waits")[0]
    samples = [
        step(base, 1, "approval.requested", request_id=None),
        step(base, 2, "approval.resolved", request_id=None),
        step(base, 3, "approval.requested", request_id=None),
        step(base, 4, "approval.resolved", request_id=None),
        {**step(base, 1, "approval.requested", request_id=None), "event_id": "extra-stale-unkeyed"},
    ]
    live = Reducer()
    results, states = [], []
    for ev in samples:
        WIRE.validate(ev)
        results.append(live.apply_event(ev))
        states.append((state(live), len(live.build_snapshot(NOW)["pending_items"])))
    assert states == [
        ("approval_requested", 1),
        ("running", 0),
        ("approval_requested", 1),
        ("running", 0),
        ("running", 0),
    ]
    assert results[0].should_alert is True
    assert results[2].should_alert is True
    assert results[4].applied is False and results[4].should_alert is False
    before = live.build_snapshot(NOW)
    replayed = Reducer(snapshot_version=before["snapshot_version"])
    for ev in samples:
        replayed.apply_event(ev, is_replay=True)
    assert replayed.build_snapshot(NOW) == {**before, "snapshot_version": before["snapshot_version"] + 1}


def test_antigravity_stop_reasons_posttool_activity_error_and_workspace_fallback():
    redactor = Redactor({"workspaces": {PRIVATE: {"project_id": "project-ag", "project_name": "AG"}}})
    with Outbox(":memory:") as q:
        assert antigravity_hook.observe("bad-input", redactor, q) is None

        ev_post = antigravity_hook.observe(
            {
                "hookEventName": "PostToolUse",
                "conversationId": "ag-cal",
                "cwd": "",
                "workspacePaths": [PRIVATE],
                "toolCall": {"name": "edit_file", "args": {"Path": f"{PRIVATE}/main.py"}},
            },
            redactor, q,
        )
        assert ev_post["event_type"] == "tool.finished"
        assert ev_post["payload"]["project_id"] == "project-ag"
        assert (ev_post["payload"]["activity"], ev_post["payload"]["activity_detail"]) == ("editing", "编辑 main.py")

        for raw_err, expected_code in (
            ("Command timed out after 30s", "timeout"),
            ("Process failed with exit status 2", "nonzero_exit"),
            ("Permission denied on /etc/shadow", "denied"),
            ("MCP server connection refused", "unavailable"),
            ("unexpected internal glitch", "other"),
        ):
            ev_err = antigravity_hook.observe(
                {"hookEventName": "PostToolUse", "conversationId": "ag-cal", "error": raw_err},
                redactor, q,
            )
            assert ev_err["event_type"] == "tool.failed"
            assert ev_err["payload"]["error_code"] == expected_code
            assert raw_err not in json.dumps(ev_err)

        ev_bg = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "ag-cal", "terminationReason": "NO_TOOL_CALL", "fullyIdle": False},
            redactor, q,
        )
        assert ev_bg["event_type"] == "run.observed"
        assert ev_bg["payload"]["activity"] == "executing"
        assert ev_bg["payload"]["activity_detail"] == "等待后台任务完成"
        ev_cont = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "ag-cal", "continuationActive": True},
            redactor, q,
        )
        assert ev_cont["event_type"] == "run.observed"

        assert antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "ag-cancel", "terminationReason": "USER_CANCELED", "fullyIdle": True},
            redactor, q,
        )["event_type"] == "run.cancelled"
        assert antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "ag-err1", "terminationReason": "ERROR", "fullyIdle": True},
            redactor, q,
        )["event_type"] == "turn.failed"
        assert antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "ag-err2", "terminationReason": "MAX_INVOCATIONS", "fullyIdle": True},
            redactor, q,
        )["event_type"] == "turn.failed"
        assert antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "ag-err3", "error": "boom", "fullyIdle": True},
            redactor, q,
        )["event_type"] == "turn.failed"


def test_codex_calibration_session_start_subagents_review_only_and_wait_resolution():
    plan = json.loads((PLAN / "codex_hooks_patch_plan.json").read_text(encoding="utf-8"))
    assert plan["source"] == "codex"
    assert plan["marker"] == "collector/hook_cli.py"
    assert "StopFailure" not in plan["events"]
    assert {"SessionEnd", "Interrupt"} <= set(plan["events"])

    redactor = Redactor()
    with Outbox(":memory:") as q:
        for start_src in ("startup", "resume", "clear", "compact", "fork"):
            assert codex_hook.observe(
                {"hook_event_name": "SessionStart", "session_id": f"s-{start_src}", "source": start_src},
                "codex", redactor, q,
            ) is None
        ev_start = codex_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "s-cli", "source": "startup", "originator": "codex_cli_rs"},
            "codex", redactor, q,
        )
        assert ev_start is not None and ev_start["payload"]["source"] == "codex_cli"

        assert codex_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "s-cli", "turn_id": "t1",
             "tool_name": "Bash", "review_only": True},
            "codex_cli", redactor, q,
        ) is None

        ev_sub_tool = codex_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "s-cli", "turn_id": "t1",
             "agent_id": "worker-7", "agent_type": "verifier", "tool_name": "read_file",
             "tool_input": {"path": "/tmp/a.py"}},
            "codex_cli", redactor, q,
        )
        assert ev_sub_tool["payload"]["run_id"].startswith("child-")
        assert ev_sub_tool["payload"]["parent_run_id"] == ev_start["payload"]["run_id"]
        assert ev_sub_tool["payload"]["run_title"] == "verifier"

    with Outbox(":memory:") as q:
        reducer = Reducer()
        codex_hook.observe(
            {"hook_event_name": "UserPromptSubmit", "session_id": "s-wait", "turn_id": "t1"},
            "codex_cli", redactor, q,
        )
        ev_perm1 = codex_hook.observe(
            {"hook_event_name": "PermissionRequest", "session_id": "s-wait", "turn_id": "t1",
             "tool_name": "Bash", "tool_use_id": "call-bash"},
            "codex_cli", redactor, q,
        )
        assert ev_perm1["payload"]["request_id"] == alias("request", "call-bash")
        codex_hook.observe(
            {"hook_event_name": "PostToolUse", "session_id": "s-wait", "turn_id": "t1", "tool_name": "Bash", "tool_use_id": "call-bash"},
            "codex_cli", redactor, q,
        )
        codex_hook.observe(
            {"hook_event_name": "PermissionRequest", "session_id": "s-wait", "turn_id": "t1", "tool_name": "apply_patch"},
            "codex_cli", redactor, q,
        )
        codex_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "s-wait", "turn_id": "t1", "tool_name": "apply_patch"},
            "codex_cli", redactor, q,
        )
        batch, _ = q.peek_batch(32)
        assert [e["event_type"] for e in batch] == [
            "turn.started", "approval.requested", "approval.resolved", "tool.finished",
            "approval.requested", "approval.resolved", "tool.started",
        ]
        for ev in batch:
            reducer.apply_event(ev)
        snap = reducer.build_snapshot(NOW)
        assert snap["pending_items"] == []
        assert snap["runs"][0]["work_state"] == "running"

    with Outbox(":memory:") as q:
        reducer = Reducer()
        codex_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "s-inp", "turn_id": "t1",
             "tool_name": "request_user_input", "tool_use_id": "tu-sync"},
            "codex_cli", redactor, q,
        )
        ev_sync_done = codex_hook.observe(
            {"hook_event_name": "PostToolUse", "session_id": "s-inp", "turn_id": "t1",
             "tool_name": "request_user_input", "tool_use_id": "tu-sync"},
            "codex_cli", redactor, q,
        )
        assert ev_sync_done["event_type"] == "reply.received"

        codex_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "s-inp", "turn_id": "t1",
             "tool_name": "request_user_input_async", "tool_use_id": "tu-async"},
            "codex_cli", redactor, q,
        )
        ev_async_done = codex_hook.observe(
            {"hook_event_name": "PostToolUse", "session_id": "s-inp", "turn_id": "t1",
             "tool_name": "request_user_input_async", "tool_use_id": "tu-async"},
            "codex_cli", redactor, q,
        )
        assert ev_async_done["event_type"] == "tool.finished"

        batch, _ = q.peek_batch(16)
        for ev in batch:
            reducer.apply_event(ev)
        snap = reducer.build_snapshot(NOW)
        assert len(snap["pending_items"]) == 1
        assert snap["runs"][0]["work_state"] == "awaiting_reply"


def test_claude_calibration_failures_subagents_ghost_filter_prompt_id_and_wait_resolution():
    redactor = Redactor()
    now = "2026-12-06T12:00:00Z"

    with Outbox(":memory:") as q:
        ev_start = claude_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "cc-1", "session_title": "重构告警链路", "cwd": "/tmp/app"},
            redactor, q,
        )
        assert ev_start["payload"]["run_title"] == "重构告警链路"
        row = q.db.execute("SELECT raw_session_id FROM hook_sessions WHERE run=?", (ev_start["payload"]["run_id"],)).fetchone()
        assert row == ("cc-1",)

        ev_prompt = claude_hook.observe(
            {"hook_event_name": "UserPromptSubmit", "session_id": "cc-1", "prompt_id": "p-99", "prompt": "普通正文"},
            redactor, q,
        )
        assert ev_prompt["payload"]["turn_id"].startswith("turn-") and "p-99" not in ev_prompt["payload"]["turn_id"]

        assert claude_hook.observe(
            {"hook_event_name": "SubagentStop", "session_id": "cc-1", "agent_id": "ghost-1", "agent_type": ""},
            redactor, q,
        ) is None

        ev_child_pre = claude_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "cc-1", "prompt_id": "p-99",
             "agent_id": "sub-explore", "agent_type": "Explore", "tool_name": "Read", "tool_use_id": "tu-c1"},
            redactor, q,
        )
        assert ev_child_pre["payload"]["run_id"].startswith("child-")
        assert ev_child_pre["payload"]["parent_run_id"] == ev_start["payload"]["run_id"]
        assert ev_child_pre["payload"]["run_title"] == "Explore"

        ev_child_stop = claude_hook.observe(
            {"hook_event_name": "SubagentStop", "session_id": "cc-1", "agent_id": "sub-explore", "agent_type": ""},
            redactor, q,
        )
        assert ev_child_stop is not None and ev_child_stop["event_type"] == "turn.ended"

    with Outbox(":memory:") as q:
        reducer = Reducer()
        claude_hook.observe(
            {"hook_event_name": "UserPromptSubmit", "session_id": "cc-w", "prompt_id": "p-1"},
            redactor, q,
        )
        ev_perm = claude_hook.observe(
            {"hook_event_name": "PermissionRequest", "session_id": "cc-w", "prompt_id": "p-1",
             "tool_name": "Bash", "tool_use_id": "tu-b1"},
            redactor, q,
        )
        assert ev_perm["payload"]["request_id"] == alias("request", "tu-b1")
        assert claude_hook.observe(
            {"hook_event_name": "Notification", "session_id": "cc-w", "prompt_id": "p-1",
             "notification_type": "permission_prompt"},
            redactor, q,
        ) is None
        ev_fail = claude_hook.observe(
            {"hook_event_name": "PostToolUseFailure", "session_id": "cc-w", "prompt_id": "p-1",
             "tool_name": "Bash", "tool_use_id": "tu-b1", "error": "Command timed out after 30s", "is_interrupt": False},
            redactor, q,
        )
        assert ev_fail["event_type"] == "tool.failed" and ev_fail["payload"]["error_code"] == "timeout"

        claude_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "cc-w", "prompt_id": "p-1",
             "tool_name": "ExitPlanMode", "tool_use_id": "tu-plan"},
            redactor, q,
        )
        ev_plan_done = claude_hook.observe(
            {"hook_event_name": "PostToolUse", "session_id": "cc-w", "prompt_id": "p-1",
             "tool_name": "ExitPlanMode", "tool_use_id": "tu-plan"},
            redactor, q,
        )
        assert ev_plan_done["event_type"] == "approval.resolved"

        claude_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "cc-w", "prompt_id": "p-1",
             "tool_name": "AskUserQuestion", "tool_use_id": "tu-ask"},
            redactor, q,
        )
        ev_ask_fail = claude_hook.observe(
            {"hook_event_name": "PostToolUseFailure", "session_id": "cc-w", "prompt_id": "p-1",
             "tool_name": "AskUserQuestion", "tool_use_id": "tu-ask", "error": "User interrupted", "is_interrupt": True},
            redactor, q,
        )
        assert ev_ask_fail["event_type"] == "tool.failed" and ev_ask_fail["payload"]["error_code"] == "other"

        batch, _ = q.peek_batch(32)
        for ev in batch:
            validate_event(ev)
            reducer.apply_event(ev)
        snap = reducer.build_snapshot(now)
        assert snap["pending_items"] == []
        assert snap["runs"][0]["work_state"] == "running"
        assert snap["runs"][0]["last_tool_error"]["error_code"] == "other"
