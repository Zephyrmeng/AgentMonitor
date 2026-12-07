"""Official-payload fixture tests for WorkBuddy, Kimi Code, ZCode, Qwen Code adapters and hook_cli."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.adapters import kimi_hook, qoder_hook, qwen_hook, workbuddy_hook, zcode_hook
from collector.local_titles import WorkBuddyLocalMetadata
from collector.outbox import Outbox
from collector.redactor import Redactor
from shared.protocol import Reducer, validate_event

PRIVATE = "/private/CONFIDENTIAL_WORKSPACE_DO_NOT_LEAK"
SECRET = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.sig sk-secret1234567890abcd"
NOW = "2026-12-07T02:00:00Z"


def _redactor() -> Redactor:
    return Redactor({"workspaces": {PRIVATE: {"project_id": "project-demo", "project_name": "Demo App"}}})


def _reduce_outbox(queue: Outbox) -> tuple[list[dict], dict]:
    batch, _ = queue.peek_batch(64)
    reducer = Reducer()
    for ev in batch:
        validate_event(ev)
        reducer.apply_event(ev)
    return batch, reducer.build_snapshot(NOW)


def test_workbuddy_full_lifecycle_cwd_fallbacks_ask_tools_and_subagents(monkeypatch):
    redactor = _redactor()
    with Outbox(":memory:") as q:
        # 1) SessionStart without cwd falls back to CODEBUDDY_PROJECT_DIR, then CLAUDE_PROJECT_DIR, then workbuddy.db.
        monkeypatch.setenv("CODEBUDDY_PROJECT_DIR", PRIVATE)
        ev_env = workbuddy_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "wb-env", "source": "startup"},
            redactor, q,
        )
        assert ev_env["event_type"] == "run.started"
        assert ev_env["payload"]["source"] == "workbuddy"
        assert ev_env["payload"]["project_id"] == "project-demo"

        monkeypatch.delenv("CODEBUDDY_PROJECT_DIR", raising=False)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", PRIVATE)
        ev_claude_env = workbuddy_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "wb-cenv", "source": "startup"},
            redactor, q,
        )
        assert ev_claude_env["payload"]["project_id"] == "project-demo"

        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
        ev_db = workbuddy_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "wb-db", "source": "resume"},
            redactor, q,
            metadata_lookup=lambda sid: WorkBuddyLocalMetadata(title="数据库标题", cwd=PRIVATE),
        )
        assert ev_db["payload"]["project_id"] == "project-demo"
        assert ev_db["payload"]["run_title"] == "数据库标题"

        # 2) Internal continuation prompt must NOT overwrite title; real user prompt can extract title.
        ev_cont = workbuddy_hook.observe(
            {"hook_event_name": "UserPromptSubmit", "session_id": "wb-db", "cwd": PRIVATE,
             "prompt": "标题: 内部续跑不应覆写", "is_internal_continuation": True},
            redactor, q,
        )
        assert "run_title" not in ev_cont["payload"]

        # 3) All 4 WorkBuddy ask-user tool aliases map to reply.requested and close on PostToolUse / PostToolUseFailure.
        for idx, tool in enumerate(("AskUserQuestion", "ask_user_question", "ask_followup_question", "pick_location")):
            cid = f"call-{idx}"
            ev_ask = workbuddy_hook.observe(
                {"hook_event_name": "PreToolUse", "session_id": "wb-db", "cwd": PRIVATE,
                 "tool_name": tool, "tool_use_id": cid, "tool_input": {"q": SECRET}},
                redactor, q,
            )
            assert ev_ask["event_type"] == "reply.requested"
            assert ev_ask["payload"]["request_id"].startswith("request-")
            if idx < 3:
                ev_done = workbuddy_hook.observe(
                    {"hook_event_name": "PostToolUse", "session_id": "wb-db", "cwd": PRIVATE,
                     "tool_name": tool, "tool_use_id": cid, "tool_response": {"answer": SECRET}},
                    redactor, q,
                )
                assert ev_done["event_type"] == "reply.received"
            else:
                ev_fail = workbuddy_hook.observe(
                    {"hook_event_name": "PostToolUseFailure", "session_id": "wb-db", "cwd": PRIVATE,
                     "tool_name": tool, "tool_use_id": cid, "error": f"User cancelled {SECRET}", "is_interrupt": True},
                    redactor, q,
                )
                assert ev_fail["event_type"] == "tool.failed" and ev_fail["payload"]["error_code"] == "other"

        # 4) PermissionRequest -> PostToolUseFailure resolves approval wait and classifies error safely.
        ev_perm = workbuddy_hook.observe(
            {"hook_event_name": "PermissionRequest", "session_id": "wb-db", "cwd": PRIVATE,
             "tool_name": "execute_command", "call_id": "cmd-1", "tool_input": {"command": "pytest"}},
            redactor, q,
        )
        assert ev_perm["event_type"] == "approval.requested"
        ev_cmd_fail = workbuddy_hook.observe(
            {"hook_event_name": "PostToolUseFailure", "session_id": "wb-db", "cwd": PRIVATE,
             "tool_name": "execute_command", "call_id": "cmd-1",
             "error": f"Command timed out at {PRIVATE}", "tool_error_code": "ETIMEDOUT"},
            redactor, q,
        )
        assert ev_cmd_fail["event_type"] == "tool.failed" and ev_cmd_fail["payload"]["error_code"] == "timeout"

        # 5) SubagentStart / SubagentStop require agent_id and link to parent_run_id.
        assert workbuddy_hook.observe(
            {"hook_event_name": "SubagentStart", "session_id": "wb-db", "cwd": PRIVATE}, redactor, q,
        ) is None
        ev_sub = workbuddy_hook.observe(
            {"hook_event_name": "SubagentStart", "session_id": "wb-db", "cwd": PRIVATE,
             "agent_id": "sub-1", "agent_type": "Coder"},
            redactor, q,
        )
        assert ev_sub["payload"]["parent_run_id"] == ev_db["payload"]["run_id"]
        assert ev_sub["payload"]["capabilities"]["parent_relation"] == "supported"
        assert ev_sub["payload"]["run_title"] == "Coder"

        ev_sub_stop = workbuddy_hook.observe(
            {"hook_event_name": "SubagentStop", "session_id": "wb-db", "cwd": PRIVATE,
             "agent_id": "sub-1", "last_assistant_message": SECRET},
            redactor, q,
        )
        assert ev_sub_stop["event_type"] == "turn.ended"

        ev_stop_fail = workbuddy_hook.observe(
            {"hook_event_name": "StopFailure", "session_id": "wb-db", "cwd": PRIVATE,
             "error": f"rate_limit {SECRET}", "error_details": PRIVATE},
            redactor, q,
        )
        assert ev_stop_fail["event_type"] == "stop_failure"

        batch, snap = _reduce_outbox(q)
        raw_wire = json.dumps(batch)
        assert PRIVATE not in raw_wire and SECRET not in raw_wire
        assert snap["pending_items"] == []
        wb_db_run = next(r for r in snap["runs"] if r["run_id"] == ev_db["payload"]["run_id"])
        assert wb_db_run["work_state"] == "failed"


def test_kimi_code_full_lifecycle_stop_guard_int_turn_and_waits():
    redactor = _redactor()
    with Outbox(":memory:") as q:
        ev_start = kimi_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "session_k1", "cwd": PRIVATE,
             "client_type": "kimi_code_cli", "session_title": "修复登录超时", "source": "startup"},
            redactor, q,
        )
        assert ev_start["event_type"] == "run.started"
        assert ev_start["payload"]["source"] == "kimi_code"
        assert ev_start["payload"]["run_title"] == "修复登录超时"
        assert ev_start["payload"]["capabilities"] == {"approval_wait": "supported", "parent_relation": "unsupported"}

        # TurnStarted has integer turn_id and string prompt.
        ev_turn = kimi_hook.observe(
            {"hook_event_name": "TurnStarted", "session_id": "session_k1", "cwd": PRIVATE,
             "client_type": "kimi_code_desktop", "turn_id": 1, "origin_kind": "user", "prompt": "标题: 首轮任务"},
            redactor, q,
        )
        assert ev_turn["event_type"] == "turn.started"
        assert ev_turn["payload"]["turn_id"].startswith("turn-")
        assert ev_turn["payload"]["activity"] == "thinking"

        # PermissionRequest -> PermissionResult paired on approval id + integer turn_id.
        ev_req = kimi_hook.observe(
            {"hook_event_name": "PermissionRequest", "session_id": "session_k1", "cwd": PRIVATE,
             "id": "approval_42", "agent_id": "main", "turn_id": 1, "tool_call_id": "tc-1", "tool_name": "Bash"},
            redactor, q,
        )
        ev_res = kimi_hook.observe(
            {"hook_event_name": "PermissionResult", "session_id": "session_k1", "cwd": PRIVATE,
             "id": "approval_42", "agent_id": "main", "turn_id": 1, "tool_call_id": "tc-1",
             "tool_name": "Bash", "decision": "approved"},
            redactor, q,
        )
        assert ev_req["event_type"] == "approval.requested"
        assert ev_res["event_type"] == "approval.resolved"
        assert ev_req["payload"]["request_id"] == ev_res["payload"]["request_id"]
        assert ev_req["payload"]["turn_id"] == ev_res["payload"]["turn_id"]

        # Foreground AskUserQuestion opens awaiting_reply and closes on PostToolUse; background does NOT block.
        ev_bg = kimi_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "session_k1", "cwd": PRIVATE,
             "tool_name": "AskUserQuestion", "tool_call_id": "tc-bg", "tool_input": {"background": True}},
            redactor, q,
        )
        assert ev_bg["event_type"] == "tool.started"

        ev_ask = kimi_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "session_k1", "cwd": PRIVATE,
             "tool_name": "AskUserQuestion", "tool_call_id": "tc-ask", "tool_input": {"questions": []}},
            redactor, q,
        )
        assert ev_ask["event_type"] == "reply.requested"
        ev_ask_done = kimi_hook.observe(
            {"hook_event_name": "PostToolUse", "session_id": "session_k1", "cwd": PRIVATE,
             "tool_name": "AskUserQuestion", "tool_call_id": "tc-ask", "tool_output": "ok"},
            redactor, q,
        )
        assert ev_ask_done["event_type"] == "reply.received"
        assert ev_ask_done["payload"]["request_id"] == ev_ask["payload"]["request_id"]

        # PostToolUseFailure parses KimiErrorPayload dict without leaking details.
        ev_fail = kimi_hook.observe(
            {"hook_event_name": "PostToolUseFailure", "session_id": "session_k1", "cwd": PRIVATE,
             "tool_name": "Bash", "tool_call_id": "tc-err",
             "error": {"code": "PERMISSION_DENIED", "message": f"blocked {SECRET}", "retryable": False}},
            redactor, q,
        )
        assert ev_fail["event_type"] == "tool.failed" and ev_fail["payload"]["error_code"] == "denied"

        # Subagent Stop MUST be rejected (non-main wire.jsonl); main Stop MUST succeed.
        assert kimi_hook.observe(
            {"hook_event_name": "Stop", "session_id": "session_k1", "cwd": PRIVATE, "turn_id": 1,
             "transcript_path": f"{PRIVATE}/.kimi-code/sessions/ws/session_k1/agents/agent-0/wire.jsonl"},
            redactor, q,
        ) is None
        ev_stop = kimi_hook.observe(
            {"hook_event_name": "Stop", "session_id": "session_k1", "cwd": PRIVATE, "turn_id": 1,
             "transcript_path": f"{PRIVATE}/.kimi-code/sessions/ws/session_k1/agents/main/wire.jsonl",
             "response_text": SECRET},
            redactor, q,
        )
        assert ev_stop["event_type"] == "turn.ended"

        # Interrupt & SessionEnd & ContentPart[] prompt compatibility.
        ev_int = kimi_hook.observe(
            {"hook_event_name": "Interrupt", "session_id": "session_k2", "cwd": PRIVATE, "turn_id": 2, "reason": "cancelled"},
            redactor, q,
        )
        assert ev_int["event_type"] == "run.cancelled"
        ev_end = kimi_hook.observe(
            {"hook_event_name": "SessionEnd", "session_id": "session_k3", "cwd": PRIVATE, "reason": "exit"},
            redactor, q,
        )
        assert ev_end["event_type"] == "run.completed"
        ev_parts = kimi_hook.observe(
            {"hook_event_name": "UserPromptSubmit", "session_id": "session_k4", "cwd": PRIVATE,
             "prompt": [{"type": "text", "text": "标题: 内容数组标题"}]},
            redactor, q,
        )
        assert ev_parts["payload"]["run_title"] == "内容数组标题"

        batch, snap = _reduce_outbox(q)
        raw_wire = json.dumps(batch)
        assert PRIVATE not in raw_wire and SECRET not in raw_wire
        assert snap["pending_items"] == []
        k1_run = next(r for r in snap["runs"] if r["run_id"] == ev_start["payload"]["run_id"])
        assert k1_run["work_state"] == "turn_ended"


def test_zcode_camel_case_ask_question_and_tool_call_id_alignment():
    redactor = _redactor()
    with Outbox(":memory:") as q:
        ev_start = zcode_hook.observe(
            {"hookEventName": "SessionStart", "sessionId": "sess_z1", "cwd": PRIVATE, "source": "startup"},
            redactor, q,
        )
        assert ev_start["event_type"] == "run.started" and ev_start["payload"]["source"] == "zcode"
        ev_compact = zcode_hook.observe(
            {"hookEventName": "SessionStart", "sessionId": "sess_z1", "cwd": PRIVATE, "source": "compact"},
            redactor, q,
        )
        assert ev_compact["event_type"] == "run.observed"

        ev_prompt = zcode_hook.observe(
            {"hookEventName": "UserPromptSubmit", "sessionId": "sess_z1", "cwd": PRIVATE,
             "turnId": "turn-z-1", "prompt": "标题: 排查协议对齐"},
            redactor, q,
        )
        assert ev_prompt["event_type"] == "turn.started" and ev_prompt["payload"]["run_title"] == "排查协议对齐"

        # AskUserQuestion: PreToolUse -> tool.started, PermissionRequest -> reply.requested, PostToolUse closes wait.
        ev_pre_ask = zcode_hook.observe(
            {"hookEventName": "PreToolUse", "sessionId": "sess_z1", "cwd": PRIVATE, "turnId": "turn-z-1",
             "toolName": "AskUserQuestion", "toolCallId": "tc-ask-1", "toolInput": {}},
            redactor, q,
        )
        assert ev_pre_ask["event_type"] == "tool.started"
        ev_perm_ask = zcode_hook.observe(
            {"hookEventName": "PermissionRequest", "sessionId": "sess_z1", "cwd": PRIVATE, "turnId": "turn-z-1",
             "toolName": "AskUserQuestion", "toolCallId": "tc-ask-1", "requestId": "req-ask-1"},
            redactor, q,
        )
        assert ev_perm_ask["event_type"] == "reply.requested"
        ev_post_ask = zcode_hook.observe(
            {"hookEventName": "PostToolUse", "sessionId": "sess_z1", "cwd": PRIVATE, "turnId": "turn-z-1",
             "toolName": "AskUserQuestion", "toolCallId": "tc-ask-1", "toolResponse": {"ok": True}},
            redactor, q,
        )
        assert ev_post_ask["event_type"] == "tool.finished"

        # Normal tool approval aligned on toolCallId clears on PostToolUseFailure without leaking error text.
        ev_perm_cmd = zcode_hook.observe(
            {"hookEventName": "PermissionRequest", "sessionId": "sess_z1", "cwd": PRIVATE, "turnId": "turn-z-1",
             "toolName": "Bash", "toolCallId": "tc-bash-1", "requestId": "req-bash-1"},
            redactor, q,
        )
        assert ev_perm_cmd["event_type"] == "approval.requested"
        ev_fail_cmd = zcode_hook.observe(
            {"hookEventName": "PostToolUseFailure", "sessionId": "sess_z1", "cwd": PRIVATE, "turnId": "turn-z-1",
             "toolName": "Bash", "toolCallId": "tc-bash-1",
             "error": f"Exit code 127 in {PRIVATE} {SECRET}", "error_details": {"type": "ShellError", "message": SECRET}},
            redactor, q,
        )
        assert ev_fail_cmd["event_type"] == "tool.failed" and ev_fail_cmd["payload"]["error_code"] == "nonzero_exit"

        batch, snap = _reduce_outbox(q)
        raw_wire = json.dumps(batch)
        assert PRIVATE not in raw_wire and SECRET not in raw_wire and "turn-z-1" not in raw_wire
        assert snap["pending_items"] == []
        assert snap["runs"][0]["work_state"] == "running"
        assert snap["runs"][0]["last_tool_error"]["error_code"] == "nonzero_exit"


def test_qwen_code_prompt_id_subagent_routing_waits_and_failures():
    redactor = _redactor()
    with Outbox(":memory:") as q:
        ev_start = qwen_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "qw-1", "cwd": PRIVATE, "source": "startup"},
            redactor, q,
        )
        assert ev_start["event_type"] == "run.started" and ev_start["payload"]["source"] == "qwen_code"

        ev_prompt = qwen_hook.observe(
            {"hook_event_name": "UserPromptSubmit", "session_id": "qw-1", "cwd": PRIVATE,
             "prompt_id": "pid-100", "prompt": "标题: Qwen 代码审查"},
            redactor, q,
        )
        assert ev_prompt["payload"]["turn_id"].startswith("turn-") and "pid-100" not in ev_prompt["payload"]["turn_id"]

        # Subagent routing applies to ANY event carrying agent_id (PreToolUse / PermissionDenied / PostToolUseFailure).
        ev_sub_pre = qwen_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "qw-1", "cwd": PRIVATE, "prompt_id": "pid-100",
             "agent_id": "explorer-7", "agent_type": "Explorer",
             "tool_name": "read_file", "tool_input": {"file_path": f"{PRIVATE}/main.py"}},
            redactor, q,
        )
        assert ev_sub_pre["payload"]["run_id"].startswith("child-")
        assert ev_sub_pre["payload"]["parent_run_id"] == ev_start["payload"]["run_id"]
        assert ev_sub_pre["payload"]["capabilities"]["parent_relation"] == "supported"
        assert ev_sub_pre["payload"]["activity"] == "reading"

        ev_sub_denied = qwen_hook.observe(
            {"hook_event_name": "PermissionDenied", "session_id": "qw-1", "cwd": PRIVATE, "prompt_id": "pid-100",
             "agent_id": "explorer-7", "tool_name": "run_shell_command", "reason": "classifier_blocked"},
            redactor, q,
        )
        assert ev_sub_denied["payload"]["run_id"] == ev_sub_pre["payload"]["run_id"]
        assert ev_sub_denied["event_type"] == "tool.failed" and ev_sub_denied["payload"]["error_code"] == "denied"

        # ask_user_question wait -> PostToolUse closes reply.received.
        ev_ask = qwen_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "qw-1", "cwd": PRIVATE, "prompt_id": "pid-100",
             "tool_name": "ask_user_question", "tool_use_id": "tu-q1"},
            redactor, q,
        )
        assert ev_ask["event_type"] == "reply.requested"
        ev_ask_done = qwen_hook.observe(
            {"hook_event_name": "PostToolUse", "session_id": "qw-1", "cwd": PRIVATE, "prompt_id": "pid-100",
             "tool_name": "ask_user_question", "tool_use_id": "tu-q1", "tool_response": {"ok": True}},
            redactor, q,
        )
        assert ev_ask_done["event_type"] == "reply.received"

        # Unkeyed PermissionRequest clears on PostToolUseFailure.
        ev_perm = qwen_hook.observe(
            {"hook_event_name": "PermissionRequest", "session_id": "qw-1", "cwd": PRIVATE, "prompt_id": "pid-100",
             "tool_name": "run_shell_command"},
            redactor, q,
        )
        assert ev_perm["event_type"] == "approval.requested" and ev_perm["payload"]["request_id"] is None
        ev_fail = qwen_hook.observe(
            {"hook_event_name": "PostToolUseFailure", "session_id": "qw-1", "cwd": PRIVATE, "prompt_id": "pid-100",
             "tool_name": "run_shell_command", "error": f"Command timed out {SECRET}"},
            redactor, q,
        )
        assert ev_fail["event_type"] == "tool.failed" and ev_fail["payload"]["error_code"] == "timeout"

        ev_sf = qwen_hook.observe(
            {"hook_event_name": "StopFailure", "session_id": "qw-2", "cwd": PRIVATE, "error": "loop_detected"},
            redactor, q,
        )
        assert ev_sf["event_type"] == "stop_failure"
        ev_se = qwen_hook.observe(
            {"hook_event_name": "SessionEnd", "session_id": "qw-3", "cwd": PRIVATE, "reason": "clear"},
            redactor, q,
        )
        assert ev_se["event_type"] == "run.completed"
        ev_cancel = qwen_hook.observe(
            {"hook_event_name": "SessionEnd", "session_id": "qw-4", "cwd": PRIVATE, "reason": "prompt_input_exit"},
            redactor, q,
        )
        assert ev_cancel["event_type"] == "run.cancelled"

        batch, snap = _reduce_outbox(q)
        raw_wire = json.dumps(batch)
        assert PRIVATE not in raw_wire and SECRET not in raw_wire
        assert snap["pending_items"] == []


def test_qoder_full_lifecycle_notification_subagent_waits_and_failures(monkeypatch):
    redactor = _redactor()
    with Outbox(":memory:") as q:
        monkeypatch.setenv("QODER_PROJECT_DIR", PRIVATE)
        ev_start = qoder_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "qd-1", "source": "startup"},
            redactor, q,
        )
        assert ev_start["event_type"] == "run.started"
        assert ev_start["payload"]["source"] == "qoder"
        assert ev_start["payload"]["project_id"] == "project-demo"
        assert ev_start["payload"]["capabilities"]["approval_wait"] == "supported"

        ev_prompt = qoder_hook.observe(
            {"hook_event_name": "UserPromptSubmit", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "prompt": "标题: Qoder 全链路审查"},
            redactor, q,
        )
        assert ev_prompt["event_type"] == "turn.started"
        assert ev_prompt["payload"]["run_title"] == "Qoder 全链路审查"
        assert ev_prompt["payload"]["turn_id"].startswith("turn-") and "qpid-1" not in ev_prompt["payload"]["turn_id"]

        # SubagentStart/SubagentStop require agent_id; any event carrying agent_id routes to child run.
        assert qoder_hook.observe({"hook_event_name": "SubagentStart", "session_id": "qd-1", "cwd": PRIVATE}, redactor, q) is None
        ev_sub_start = qoder_hook.observe(
            {"hook_event_name": "SubagentStart", "session_id": "qd-1", "cwd": PRIVATE,
             "agent_id": "sub-q1", "agent_type": "Reviewer"},
            redactor, q,
        )
        assert ev_sub_start["payload"]["run_id"].startswith("child-")
        assert ev_sub_start["payload"]["parent_run_id"] == ev_start["payload"]["run_id"]
        assert ev_sub_start["payload"]["capabilities"]["parent_relation"] == "supported"
        assert ev_sub_start["payload"]["run_title"] == "Reviewer"

        ev_sub_pre = qoder_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "qd-1", "cwd": PRIVATE, "prompt_id": "qpid-1",
             "agent_id": "sub-q1", "tool_name": "Read", "tool_input": {"file_path": f"{PRIVATE}/app.py"}},
            redactor, q,
        )
        assert ev_sub_pre["payload"]["run_id"] == ev_sub_start["payload"]["run_id"]
        assert ev_sub_pre["payload"]["activity"] == "reading"

        ev_sub_denied = qoder_hook.observe(
            {"hook_event_name": "PermissionDenied", "session_id": "qd-1", "cwd": PRIVATE, "prompt_id": "qpid-1",
             "agent_id": "sub-q1", "tool_name": "Bash", "reason": "classifier_blocked"},
            redactor, q,
        )
        assert ev_sub_denied["event_type"] == "tool.failed" and ev_sub_denied["payload"]["error_code"] == "denied"

        ev_sub_stop = qoder_hook.observe(
            {"hook_event_name": "SubagentStop", "session_id": "qd-1", "cwd": PRIVATE,
             "agent_id": "sub-q1", "last_assistant_message": SECRET},
            redactor, q,
        )
        assert ev_sub_stop["event_type"] == "turn.ended"

        # PermissionRequest -> duplicate permission_prompt Notification ignored -> PostToolUseFailure closes wait & classifies error_type.
        ev_perm = qoder_hook.observe(
            {"hook_event_name": "PermissionRequest", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "tool_name": "Bash"},
            redactor, q,
        )
        assert ev_perm["event_type"] == "approval.requested"
        assert qoder_hook.observe(
            {"hook_event_name": "Notification", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "notification_type": "permission_prompt", "title": "不应覆写标题"},
            redactor, q,
        ) is None
        ev_fail = qoder_hook.observe(
            {"hook_event_name": "PostToolUseFailure", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "tool_name": "Bash", "error_type": "timeout", "error": f"cmd timed out {SECRET}"},
            redactor, q,
        )
        assert ev_fail["event_type"] == "tool.failed" and ev_fail["payload"]["error_code"] == "timeout"

        # Notification(elicitation_dialog) -> duplicate ignored -> tool progress closes awaiting_reply; auth_success ignored; idle_prompt -> run.idle.
        ev_elicit = qoder_hook.observe(
            {"hook_event_name": "Notification", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "notification_type": "elicitation_dialog", "title": "Need Input"},
            redactor, q,
        )
        assert ev_elicit["event_type"] == "reply.requested"
        assert "run_title" not in ev_elicit["payload"]
        assert qoder_hook.observe(
            {"hook_event_name": "Notification", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "notification_type": "elicitation_dialog"},
            redactor, q,
        ) is None
        assert qoder_hook.observe(
            {"hook_event_name": "Notification", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "notification_type": "auth_success"},
            redactor, q,
        ) is None
        ev_resume = qoder_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "tool_name": "Edit", "tool_input": {"file_path": f"{PRIVATE}/x.py"}},
            redactor, q,
        )
        assert ev_resume["event_type"] == "tool.started" and ev_resume["payload"]["activity"] == "editing"

        # AskUserQuestion wait -> PostToolUse closes reply.received.
        ev_ask = qoder_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "tool_name": "AskUserQuestion", "tool_use_id": "tu-qd-1"},
            redactor, q,
        )
        assert ev_ask["event_type"] == "reply.requested"
        ev_ask_done = qoder_hook.observe(
            {"hook_event_name": "PostToolUse", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "tool_name": "AskUserQuestion", "tool_use_id": "tu-qd-1", "tool_response": {"ok": True}},
            redactor, q,
        )
        assert ev_ask_done["event_type"] == "reply.received"

        ev_idle = qoder_hook.observe(
            {"hook_event_name": "Notification", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "notification_type": "idle_prompt"},
            redactor, q,
        )
        assert ev_idle["event_type"] == "run.idle"
        ev_stop = qoder_hook.observe(
            {"hook_event_name": "Stop", "session_id": "qd-1", "cwd": PRIVATE,
             "prompt_id": "qpid-1", "last_assistant_message": SECRET},
            redactor, q,
        )
        assert ev_stop["event_type"] == "turn.ended"

        ev_sf = qoder_hook.observe(
            {"hook_event_name": "StopFailure", "session_id": "qd-2", "cwd": PRIVATE,
             "error_type": "rate_limit", "error": SECRET, "error_details": PRIVATE},
            redactor, q,
        )
        assert ev_sf["event_type"] == "stop_failure"
        ev_se = qoder_hook.observe(
            {"hook_event_name": "SessionEnd", "session_id": "qd-3", "cwd": PRIVATE, "reason": "logout"},
            redactor, q,
        )
        assert ev_se["event_type"] == "run.completed"
        ev_cancel = qoder_hook.observe(
            {"hook_event_name": "SessionEnd", "session_id": "qd-4", "cwd": PRIVATE, "reason": "prompt_input_exit"},
            redactor, q,
        )
        assert ev_cancel["event_type"] == "run.cancelled"

        batch, snap = _reduce_outbox(q)
        raw_wire = json.dumps(batch)
        assert PRIVATE not in raw_wire and SECRET not in raw_wire
        assert snap["pending_items"] == []


def test_hook_cli_routes_all_seven_agents_and_aliases_with_neutral_stdout(tmp_path):
    db, cfg = tmp_path / "outbox.sqlite", tmp_path / "mapping.json"
    cfg.write_text(json.dumps({"workspaces": {str(tmp_path): {"project_id": "project-demo"}}}), encoding="utf-8")

    # Prepare isolated title stores for all 4 new agents + Claude.
    wb_dir = tmp_path / "wb"
    wb_dir.mkdir()
    con = sqlite3.connect(wb_dir / "workbuddy.db")
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, cwd TEXT, custom_title TEXT, title TEXT, deleted_at INTEGER)")
    con.execute("INSERT INTO sessions VALUES ('wb-s1', ?, 'WorkBuddy 标题', '', NULL)", (str(tmp_path),))
    con.commit()
    con.close()

    zc_dir = tmp_path / "zc"
    (zc_dir / "db").mkdir(parents=True)
    con = sqlite3.connect(zc_dir / "db/db.sqlite")
    con.execute("CREATE TABLE session (id TEXT PRIMARY KEY, title TEXT, title_source TEXT, time_deleted INTEGER)")
    con.execute("INSERT INTO session VALUES ('zc-s1', 'ZCode 标题', 'custom', NULL)")
    con.commit()
    con.close()

    qw_dir = tmp_path / "qw"
    qw_chats = qw_dir / "projects/demo/chats"
    qw_chats.mkdir(parents=True)
    (qw_chats / "qw-s1.jsonl").write_text("{}\n", encoding="utf-8")
    (qw_chats / "qw-s1.title.json").write_text(
        json.dumps({"version": 1, "displayName": "Qwen Sidecar 标题", "source": "auto"}), encoding="utf-8",
    )

    cc_dir = tmp_path / "cc"
    cc_proj = cc_dir / "projects/demo"
    cc_proj.mkdir(parents=True)
    cc_tx = cc_proj / "cc-s1.jsonl"
    cc_tx.write_text(json.dumps({"type": "custom-title", "customTitle": "Claude 自定义标题"}) + "\n", encoding="utf-8")

    qd_dir = tmp_path / "qoder"
    qd_proj = qd_dir / "projects/demo"
    qd_proj.mkdir(parents=True)
    qd_tx = qd_proj / "qd-s1.jsonl"
    qd_tx.write_text(json.dumps({"type": "custom-title", "customTitle": "Qoder 本地标题"}) + "\n", encoding="utf-8")

    env = {
        **os.environ,
        "AGENT_MONITOR_WORKBUDDY_DIR": str(wb_dir),
        "AGENT_MONITOR_ZCODE_DIR": str(zc_dir),
        "AGENT_MONITOR_QWEN_DIR": str(qw_dir),
        "AGENT_MONITOR_CLAUDE_DIR": str(cc_dir),
        "AGENT_MONITOR_KIMI_DIR": str(tmp_path / "kimi"),
        "AGENT_MONITOR_QODER_DIR": str(qd_dir),
    }
    hook = str(ROOT / "collector/hook_cli.py")
    cases = [
        (["claude", str(db), str(cfg)], {"hook_event_name": "SessionStart", "session_id": "cc-s1", "cwd": str(tmp_path), "transcript_path": str(cc_tx)}, "claude_code", "Claude 自定义标题"),
        (["workbuddy", str(db), str(cfg)], {"hook_event_name": "SessionStart", "session_id": "wb-s1"}, "workbuddy", "WorkBuddy 标题"),
        (["kimi", str(db), str(cfg)], {"hook_event_name": "SessionStart", "session_id": "km-s1", "cwd": str(tmp_path), "session_title": "Kimi 标题"}, "kimi_code", "Kimi 标题"),
        (["zcode", str(db), str(cfg)], {"hookEventName": "SessionStart", "sessionId": "zc-s1", "cwd": str(tmp_path)}, "zcode", "ZCode 标题"),
        (["qcode", str(db), str(cfg)], {"hook_event_name": "SessionStart", "session_id": "qw-s1", "cwd": str(tmp_path), "transcript_path": str(qw_chats / "qw-s1.jsonl")}, "qwen_code", "Qwen Sidecar 标题"),
        (["qwen", str(db), str(cfg)], {"hook_event_name": "SessionEnd", "session_id": "qw-s2", "cwd": str(tmp_path), "reason": "clear"}, "qwen_code", None),
        (["--source", "qoder", "--db", str(db), "--mapping", str(cfg)], {"hook_event_name": "SessionStart", "session_id": "qd-s1", "cwd": str(tmp_path), "transcript_path": str(qd_tx)}, "qoder", "Qoder 本地标题"),
        (["qoder_cli", str(db), str(cfg)], {"hook_event_name": "PreToolUse", "session_id": "qd-s2", "cwd": str(tmp_path), "tool_name": "Bash", "tool_input": {"command": "pytest"}}, "qoder", None),
        (["qoder-cn", str(db), str(cfg)], {"hook_event_name": "SessionEnd", "session_id": "qd-s3", "cwd": str(tmp_path), "reason": "logout"}, "qoder", None),
    ]
    for cli_args, payload, _, _ in cases:
        proc = subprocess.run(
            [sys.executable, "-IB", hook, *cli_args],
            input=json.dumps(payload), capture_output=True, text=True, timeout=3, env=env, check=True,
        )
        assert proc.stdout.strip() == "{}" and proc.stderr == ""

    with Outbox(db) as outbox:
        batch, _ = outbox.peek_batch(20)
        assert len(batch) == len(cases)
        for ev, (_, _, expected_src, expected_title) in zip(batch, cases):
            validate_event(ev)
            assert ev["payload"]["source"] == expected_src
            if expected_title is not None:
                assert ev["payload"]["run_title"] == expected_title
