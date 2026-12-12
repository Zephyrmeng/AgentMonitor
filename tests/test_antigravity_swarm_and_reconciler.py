"""Regression tests for Antigravity Swarm states, parent lineage, failure_reason, and multi-agent reconciler."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector import hook_cli, reconciler
from collector.adapters import antigravity_hook, claude_hook, codex_hook
from collector.outbox import Outbox
from collector.reconciler import (
    PS_COMMAND,
    find_reconcilable_sessions,
    parse_ps_live_cli_sources,
    probe_live_cli_sources,
)
from collector.redactor import Redactor, alias
from collector.sender import Sender
from desktop_runtime.profiles import Profile, ProfileController
from shared.protocol import FAILURE_REASONS, Reducer, classify_failure_reason, validate_event

PRIVATE = "/Users/example/private_project_do_not_leak"
SECRET = "Bearer sk-antigravity-secret-token-999999"


def _create_ag_summary_db(base: Path, rows: list[tuple]) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    db_path = base / "conversation_summaries.db"
    con = sqlite3.connect(db_path)
    con.execute("""
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT,
            agent_name TEXT,
            parent_conversation_id TEXT,
            nesting_depth INTEGER,
            status TEXT,
            not_fully_idle INTEGER,
            killed INTEGER
        )
    """)
    con.executemany(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    con.commit()
    con.close()
    return db_path


def test_antigravity_swarm_wait_custom_hook_and_parent_waiting_emit_idle_not_failed():
    redactor = Redactor({"workspaces": {PRIVATE: {"project_id": "project-ag", "project_name": "AgentMonitor"}}})
    with Outbox(":memory:") as q:
        # 1) Swarm worker calling swarm_wait triggers Stop with TERMINAL_CUSTOM_HOOK and empty/{} error -> run.idle
        ev_start = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "worker-1", "cwd": PRIVATE, "runTitle": "monitor"},
            redactor, q,
        )
        ev_tool_err = antigravity_hook.observe(
            {"hookEventName": "PostToolUse", "conversationId": "worker-1", "cwd": PRIVATE,
             "error": f"transient glitch {SECRET}"},
            redactor, q,
        )
        ev_tool_ok = antigravity_hook.observe(
            {"hookEventName": "PostToolUse", "conversationId": "worker-1", "cwd": PRIVATE,
             "toolCall": {"name": "swarm_wait", "args": {"since": 6}}},
            redactor, q,
        )
        ev_stop_wait = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "worker-1", "cwd": PRIVATE,
             "terminationReason": "EXECUTOR_TERMINATION_REASON_TERMINAL_CUSTOM_HOOK",
             "error": {}, "fullyIdle": True},
            redactor, q,
        )
        assert ev_stop_wait["event_type"] == "run.idle"
        assert "failure_reason" not in ev_stop_wait["payload"]

        # 2) Coordinator waiting on background tasks or subagents (fullyIdle=False) stays run.observed/executing
        antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "coord-1", "cwd": PRIVATE},
            redactor, q,
        )
        ev_coord_wait = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "coord-1", "cwd": PRIVATE,
             "terminationReason": "NO_TOOL_CALL", "fullyIdle": False, "continuationActive": False},
            redactor, q,
        )
        assert ev_coord_wait["event_type"] == "run.observed"
        assert ev_coord_wait["payload"]["activity"] == "executing"
        assert ev_coord_wait["payload"]["activity_detail"] == "等待后台任务完成"

        # 3) Active Stop-hook continuation (continuationActive=True) stays run.observed
        ev_coord_cont = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "coord-1", "cwd": PRIVATE,
             "terminationReason": "NO_TOOL_CALL", "fullyIdle": False, "continuationActive": True},
            redactor, q,
        )
        assert ev_coord_cont["event_type"] == "run.observed"

        batch, _ = q.peek_batch(16)
        r = Reducer()
        for ev in batch:
            validate_event(ev)
            assert PRIVATE not in json.dumps(ev) and SECRET not in json.dumps(ev)
            r.apply_event(ev)
        snap = r.build_snapshot("2026-12-07T05:00:00Z")
        worker_run = next(item for item in snap["runs"] if item["run_id"] == ev_start["payload"]["run_id"])
        assert worker_run["work_state"] == "idle"
        assert worker_run["last_tool_error"] is None
        assert snap["summary"]["failed_count"] == 0
        assert snap["summary"]["running_count"] == 1
        assert ev_tool_err["event_type"] == "tool.failed" and ev_tool_ok["event_type"] == "tool.finished"


@pytest.mark.parametrize(("stop_record", "expected_reason"), [
    ({"terminationReason": "EXECUTOR_TERMINATION_REASON_MAX_INVOCATIONS", "fullyIdle": True}, "max_turns"),
    ({"terminationReason": "MAX_FORCED_INVOCATIONS", "fullyIdle": True}, "max_turns"),
    ({"terminationReason": "MAX_TOKEN_BUDGET_EXCEEDED", "fullyIdle": True}, "quota_exceeded"),
    ({"terminationReason": "ERROR", "error": f"429 Too Many Requests {SECRET}", "fullyIdle": True}, "rate_limited"),
    ({"terminationReason": "ERROR", "error": {"message": "Prompt is too long for context window"}, "fullyIdle": True}, "context_overflow"),
    ({"terminationReason": "ERROR", "error": "503 Service Unavailable", "fullyIdle": True}, "api_error"),
    ({"terminationReason": "TERMINAL_CUSTOM_HOOK", "error": f"hook aborted {SECRET}", "fullyIdle": True}, "interrupted"),
    ({"error": f"unclassified crash {SECRET}", "fullyIdle": True}, "unknown"),
])
def test_antigravity_claude_and_codex_terminal_failure_reasons_redacted(stop_record, expected_reason):
    redactor = Redactor()
    with Outbox(":memory:") as q:
        ev = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "ag-fail", **stop_record},
            redactor, q,
        )
        validate_event(ev)
        assert ev["event_type"] == "turn.failed"
        assert ev["payload"]["failure_reason"] == expected_reason
        assert SECRET not in json.dumps(ev)

    with Outbox(":memory:") as q_cc:
        ev_cc = claude_hook.observe(
            {"hook_event_name": "StopFailure", "session_id": "cc-sf", "error": f"HTTP 429 rate_limit {SECRET}"},
            redactor, q_cc,
        )
        ev_cx = codex_hook.observe(
            {"hook_event_name": "StopFailure", "session_id": "cx-sf", "error": "context_length_exceeded"},
            "codex_cli", redactor, q_cc,
        )
        validate_event(ev_cc)
        validate_event(ev_cx)
        assert ev_cc["payload"]["failure_reason"] == "rate_limited"
        assert ev_cx["payload"]["failure_reason"] == "context_overflow"
        assert SECRET not in json.dumps([ev_cc, ev_cx])

    for reason in FAILURE_REASONS:
        assert classify_failure_reason(reason) == reason


def test_hook_cli_antigravity_populates_parent_lineage_and_neutral_stdout(tmp_path, monkeypatch):
    ag_dir = tmp_path / "ag_data"
    parent_cid = "bdd4812f-d66e-4cf1-9c71-026400fa5c68"
    child_cid = "c7f385cb-6c4c-4ce2-a27d-afa5ce0d72ed"
    _create_ag_summary_db(ag_dir, [
        (parent_cid, "主控对话", "", "", 0, "CASCADE_RUN_STATUS_IDLE", 1, 0),
        (child_cid, "", "monitor", parent_cid, 1, "CASCADE_RUN_STATUS_RUNNING", 0, 0),
    ])

    db_path = tmp_path / "outbox.sqlite"
    cfg_path = tmp_path / "mapping.json"
    cfg_path.write_text(json.dumps({"workspaces": {str(tmp_path): {"project_id": "project-ag"}}}), encoding="utf-8")
    env = {**os.environ, "AGENT_MONITOR_ANTIGRAVITY_DIR": str(ag_dir)}

    for cid, hook_name in ((parent_cid, "SessionStart"), (child_cid, "PreInvocation")):
        proc = subprocess.run(
            [sys.executable, "-IB", str(ROOT / "collector/hook_cli.py"), "antigravity", str(db_path), str(cfg_path)],
            input=json.dumps({"hookEventName": hook_name, "conversationId": cid, "cwd": str(tmp_path)}),
            capture_output=True, text=True, timeout=3, env=env, check=True,
        )
        assert proc.stdout == "{}\n" and proc.stderr == ""

    with Outbox(db_path) as q:
        batch, _ = q.peek_batch(10)
        assert len(batch) == 2
        parent_ev, child_ev = batch
        validate_event(parent_ev)
        validate_event(child_ev)
        assert parent_ev["payload"]["parent_run_id"] is None
        assert parent_ev["payload"]["run_title"] == "主控对话"
        assert child_ev["payload"]["parent_run_id"] == alias("run", "antigravity", parent_cid)
        assert child_ev["payload"]["parent_run_id"] == parent_ev["payload"]["run_id"]
        assert child_ev["payload"]["capabilities"]["parent_relation"] == "supported"
        assert child_ev["payload"]["run_title"] == "monitor"
        open_ag = q.open_hook_sessions(sources=("antigravity",))
        assert open_ag[child_ev["payload"]["run_id"]]["raw_session_id"] == child_cid


def test_reconciler_antigravity_killed_idle_kimi_lock_and_cli_process_failsafe(tmp_path):
    ag_dir = tmp_path / "ag"
    kimi_dir = tmp_path / "kimi"
    locks_dir = kimi_dir / "locks" / "sessions"
    locks_dir.mkdir(parents=True)

    _create_ag_summary_db(ag_dir, [
        ("ag-killed", "", "ops-phone-deploy", "ag-parent", 1, "CASCADE_RUN_STATUS_IDLE", 0, 1),
        ("ag-idle", "主控会话", "", "", 0, "CASCADE_RUN_STATUS_IDLE", 0, 0),
        ("ag-running", "", "desktop-fixer", "ag-parent", 1, "CASCADE_RUN_STATUS_RUNNING", 0, 0),
    ])
    # Live Kimi lock held by current test PID; dead Kimi session has no lock file.
    (locks_dir / "kimi-alive.lock").write_text(
        json.dumps({"pid": os.getpid(), "hostname": ""}), encoding="utf-8",
    )

    db_path = tmp_path / "outbox.sqlite"
    redactor = Redactor()
    base_ts = datetime(2026, 12, 7, 5, 0, 0, tzinfo=timezone.utc).timestamp()
    old_iso = "2026-12-07T04:58:00Z"
    fresh_iso = "2026-12-07T04:59:40Z"

    with Outbox(db_path) as q:
        ev_ag_killed = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "ag-killed"}, redactor, q,
        )
        ev_ag_idle = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "ag-idle"}, redactor, q,
        )
        ev_ag_run = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "ag-running"}, redactor, q,
        )
        ev_ag_fresh = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "ag-killed-fresh"}, redactor, q,
        )
        from collector.adapters import kimi_hook
        ev_kimi_alive = kimi_hook.observe(
            {"hook_event_name": "TurnStarted", "session_id": "kimi-alive", "turn_id": 1}, redactor, q,
        )
        ev_kimi_dead = kimi_hook.observe(
            {"hook_event_name": "TurnStarted", "session_id": "kimi-dead", "turn_id": 1}, redactor, q,
        )
        ev_claude_dead = claude_hook.observe(
            {"hook_event_name": "PermissionRequest", "session_id": "cc-orphan", "tool_name": "Bash"}, redactor, q,
        )
        q.db.execute("UPDATE hook_sessions SET last_active_at=?", (old_iso,))
        q.db.execute(
            "UPDATE hook_sessions SET last_active_at=? WHERE run=?",
            (fresh_iso, ev_ag_fresh["payload"]["run_id"]),
        )
        # Drain initial hook observations so we inspect only reconciler output.
        batch, _ = q.peek_batch(64)
        q.acknowledge_many(e["event_id"] for e in batch)

        # 1) When process_probe returns None (e.g. ps failed), CLI sessions MUST NOT be cancelled (zero false kills),
        #    while deterministic local DB/lock evidence for Antigravity & Kimi still reconciles safely.
        ps_mode = ["fail"]

        def fake_ps():
            if ps_mode[0] == "fail":
                return probe_live_cli_sources(runner=lambda cmd, *, timeout: (1, "", "ps error"))
            if ps_mode[0] == "claude_alive":
                return probe_live_cli_sources(
                    runner=lambda cmd, *, timeout: subprocess.CompletedProcess(
                        cmd, 0, stdout="/usr/local/bin/node /opt/homebrew/bin/claude --resume\n", stderr="",
                    )
                )
            return probe_live_cli_sources(
                runner=lambda cmd, *, timeout: subprocess.CompletedProcess(
                    cmd, 0, stdout="/sbin/launchd /sbin/launchd\n", stderr="",
                )
            )

        delivered: list[dict] = []
        sender = Sender(
            q, lambda body: (delivered.extend(body["events"]), 200)[1],
            heartbeat_interval=300, clock=lambda: base_ts, monotonic=lambda: 100.0,
        )
        sender.next_heartbeat = float("inf")
        sender.telemetry.antigravity_dir = ag_dir
        sender.telemetry.kimi_dir = kimi_dir
        sender.telemetry.enable_reconciler = True
        sender.telemetry.process_probe = fake_ps

        assert sender.tick() is True
        by_run = {e["payload"]["run_id"]: e["event_type"] for e in delivered}
        assert by_run == {
            ev_ag_killed["payload"]["run_id"]: "run.cancelled",
            ev_ag_idle["payload"]["run_id"]: "run.idle",
            ev_kimi_dead["payload"]["run_id"]: "run.cancelled",
        }
        assert ev_claude_dead["payload"]["run_id"] not in by_run
        assert ev_kimi_alive["payload"]["run_id"] not in by_run
        assert ev_ag_run["payload"]["run_id"] not in by_run

        # 2) Next liveness window: ag-idle is already 'idle' (not re-emitted); claude is alive -> still kept.
        delivered.clear()
        ps_mode[0] = "claude_alive"
        sender.monotonic = lambda: 140.0
        assert sender.tick() is False and delivered == []

        # 3) Next liveness window: claude process exited -> orphan claude wait session safely cancelled.
        ps_mode[0] = "none_alive"
        sender.monotonic = lambda: 180.0
        assert sender.tick() is True
        assert [e["event_type"] for e in delivered] == ["approval.resolved", "run.cancelled"]
        assert all(e["payload"]["run_id"] == ev_claude_dead["payload"]["run_id"] for e in delivered)
        assert delivered[0]["payload"]["request_id"] == ev_claude_dead["payload"]["request_id"]


def test_ps_parser_and_python310_compat_and_desktop_profile_enables_telemetry(tmp_path, monkeypatch):
    sample_ps = "\n".join([
        "/sbin/launchd /sbin/launchd",
        "claude claude --dangerously-skip-permissions",
        "/opt/homebrew/bin/node /Users/dev/.nvm/bin/qwen.js chat",
        "python3 /usr/local/bin/qoder-cn --headless",
        "vim /Users/dev/claude.md",
    ])
    # 'vim /Users/dev/claude.md' must NOT match because vim is not a script interpreter!
    assert parse_ps_live_cli_sources(sample_ps) == {"claude_code", "qwen_code", "qoder"}
    assert probe_live_cli_sources(timeout=0) is None
    assert probe_live_cli_sources(runner=lambda cmd, *, timeout: subprocess.CompletedProcess(PS_COMMAND, 0, "", "")) is None

    # Verify DesktopCore's ProfileController._preflight wires enable_telemetry=True on Sender.
    data_dir = tmp_path / "desktop"
    data_dir.mkdir()
    mapping = data_dir / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")

    async def noop_ingest(batch, *, drain_more=False):
        return 200

    ctrl = ProfileController(data_dir, mapping, local_ingest=noop_ingest)
    prof = Profile("11111111-2222-4333-8444-555555555555", "lan")
    ctrl.profiles.save(prof)
    prepared = ctrl._preflight(prof)
    try:
        assert prepared.sender.telemetry.usage_probe is not None
        assert prepared.sender.telemetry.liveness_probe is not None
        assert prepared.sender.telemetry.enable_reconciler is True
    finally:
        prepared.sender.outbox.db.close()
    assert find_reconcilable_sessions({}, now="2026-12-07T05:00:00.123456789Z") == []
    assert not hasattr(reconciler, "UTC")


def test_ps_parser_npm_native_installer_apps_and_workbuddy_db_alive_guard(tmp_path):
    live_cases = [
        ("node /usr/local/lib/node_modules/@anthropic-ai/claude-code/cli.js --resume", "claude_code"),
        ("~/.local/share/claude/versions/2.1.12 --dangerously-skip-permissions", "claude_code"),
        ("/Users/example/.l /Users/example/.local/share/claude/versions/2.1.12 --resume", "claude_code"),
        ("node /Users/example/Library/Application Support/Code/extensions/anthropic.claude-code-2.1.12/cli.js", "claude_code"),
        ("node /opt/lib/node_modules/@qwen-code/qwen-code/dist/index.js", "qwen_code"),
        ("/usr/bin/env FOO=1 -S node --no-warnings -r dotenv/config /opt/qoder/dist/index.js", "qoder"),
        ("/Applications/Qo /Applications/Qoder CN.app/Contents/MacOS/Qoder CN --no-sandbox", "qoder"),
        ("npx --yes @zcode/cli@latest", "zcode"),
        ("/Applications/WorkBuddy.app/Contents/MacOS/WorkBuddy", "workbuddy"),
    ]
    for line, expected in live_cases:
        assert parse_ps_live_cli_sources(line) == {expected}, line

    # Editor/tool invocations with matching file arguments or inline code MUST remain zero false matches:
    non_agent_ps = "\n".join([
        "vim /Users/example/claude.md",
        "vim /usr/local/lib/node_modules/@anthropic-ai/claude-code/cli.js",
        "cat /Users/example/.local/share/claude/versions/2.1.12",
        "python3 scripts/inspect_bundle.py /opt/lib/node_modules/@qwen-code/qwen-code/dist/index.js",
        "python3 -c \"print('/@anthropic-ai/claude-code/cli.js')\"",
    ])
    assert parse_ps_live_cli_sources(non_agent_ps) == set()

    # WorkBuddy DB proving an active session must NOT fall through to ps false-cancellation:
    wb_dir = tmp_path / "wb"
    wb_dir.mkdir()
    con = sqlite3.connect(wb_dir / "workbuddy.db")
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, deleted_at TEXT, status TEXT)")
    con.executemany(
        "INSERT INTO sessions VALUES (?, ?, ?)",
        [("wb-alive", None, "running"), ("wb-deleted", "1700000000", "running")],
    )
    con.commit()
    con.close()

    open_wb = {
        "run-wb-alive": {
            "source": "workbuddy", "raw_session_id": "wb-alive",
            "work_state": "running", "last_seen_at": 100.0,
        },
        "run-wb-deleted": {
            "source": "workbuddy", "raw_session_id": "wb-deleted",
            "work_state": "running", "last_seen_at": 100.0,
        },
        "run-wb-unknown": {
            "source": "workbuddy", "raw_session_id": "wb-missing",
            "work_state": "running", "last_seen_at": 100.0,
        },
        "run-cc-idle": {
            "source": "claude_code", "raw_session_id": "cc-idle",
            "work_state": "idle", "last_seen_at": 100.0,
        },
    }
    actions = dict(find_reconcilable_sessions(
        open_wb, now=200.0, grace_seconds=45.0, workbuddy_dir=wb_dir, live_cli_sources=set(),
    ))
    assert "run-wb-alive" not in actions
    assert "run-cc-idle" not in actions
    assert actions["run-wb-deleted"] == "run.cancelled"
    assert actions["run-wb-unknown"] == "run.cancelled"


def test_antigravity_transient_parent_lookup_preserves_failure_reason_activity_and_title():
    from collector.local_titles import AntigravityLocalMetadata

    redactor = Redactor()
    reducer = Reducer()

    # Case A: PreInvocation freezes parent_run_id; later ToolUse/Stop hit transient SQLite lock timeout (empty metadata).
    meta_state = [AntigravityLocalMetadata(title="子代理A", parent_conversation_id="parent-conv-1")]
    with Outbox(":memory:") as q:
        ev1 = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "child-a", "turnId": "t1"},
            redactor, q, metadata_lookup=lambda _cid: meta_state[0],
        )
        meta_state[0] = AntigravityLocalMetadata()  # Simulate 50ms busy timeout on subsequent hooks
        ev_tool = antigravity_hook.observe(
            {"hookEventName": "PreToolUse", "conversationId": "child-a", "turnId": "t1",
             "toolName": "read_file", "toolInput": {"Path": "README.md"}},
            redactor, q, metadata_lookup=lambda _cid: meta_state[0],
        )
        ev_stop = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "child-a", "turnId": "t1",
             "stopReason": "ERROR", "error": "429 RESOURCE_EXHAUSTED", "conversationTitle": "子代理A更新"},
            redactor, q, metadata_lookup=lambda _cid: meta_state[0],
        )
        for ev in (ev1, ev_tool, ev_stop):
            validate_event(ev)
            reducer.apply_event(ev)
        expected_parent = alias("run", "antigravity", "parent-conv-1")
        assert ev_tool["payload"]["parent_run_id"] == expected_parent
        assert ev_tool["payload"]["activity"] == "reading"
        assert ev_stop["payload"]["parent_run_id"] == expected_parent
        assert ev_stop["payload"]["failure_reason"] == "rate_limited"
        assert ev_stop["payload"]["run_title"] == "子代理A更新"
        assert q.open_hook_sessions(sources=("antigravity",)) == {}
        row = q.db.execute("SELECT raw_session_id FROM hook_sessions WHERE run=?", (ev1["payload"]["run_id"],)).fetchone()
        assert row[0] == "child-a"

    # Case B: SessionStart lands before DB row exists (freezes parent_run_id=None); later hooks discover parent in DB.
    meta_late = [AntigravityLocalMetadata()]
    with Outbox(":memory:") as q2:
        ev_start = antigravity_hook.observe(
            {"hookEventName": "SessionStart", "conversationId": "child-b"},
            redactor, q2, metadata_lookup=lambda _cid: meta_late[0],
        )
        meta_late[0] = AntigravityLocalMetadata(title="晚落盘子代理", parent_conversation_id="parent-conv-2")
        ev_turn = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "child-b", "turnId": "t2"},
            redactor, q2, metadata_lookup=lambda _cid: meta_late[0],
        )
        ev_fail = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "child-b", "turnId": "t2",
             "stopReason": "ERROR", "error": "HTTP 429 Too Many Requests"},
            redactor, q2, metadata_lookup=lambda _cid: meta_late[0],
        )
        for ev in (ev_start, ev_turn, ev_fail):
            validate_event(ev)
            reducer.apply_event(ev)
        assert ev_turn["payload"]["parent_run_id"] is None
        assert ev_turn["payload"]["run_title"] == "晚落盘子代理"
        assert ev_turn["payload"]["activity"] == "thinking"
        assert ev_fail["payload"]["failure_reason"] == "rate_limited"
        assert ev_fail["payload"]["run_title"] == "晚落盘子代理"

    # Case C: Direct Outbox.observe_hook with conflicting non-None parent_run_id still strips spoofed display & telemetry.
    with Outbox(":memory:") as q3:
        ident_p1 = redactor.independent("antigravity", "child-c", None)
        ident_p1["parent_run_id"] = "run-parent-1"
        ident_p1["capabilities"]["parent_relation"] = "supported"
        q3.observe_hook(ident_p1, "turn.started")
        ev_missing_parent = q3.observe_hook(
            {**redactor.independent("antigravity", "child-c", None), "run_title": "同会话标题"},
            "turn.failed", failure_reason="rate_limited",
        )
        assert ev_missing_parent["payload"]["parent_run_id"] == "run-parent-1"
        assert ev_missing_parent["payload"]["failure_reason"] == "rate_limited"
        assert ev_missing_parent["payload"]["run_title"] == "同会话标题"

        spoof = {**ident_p1, "parent_run_id": "run-parent-2", "run_title": "跨父伪造"}
        ev_conflict = q3.observe_hook(spoof, "turn.failed", failure_reason="rate_limited")
        assert ev_conflict["payload"]["parent_run_id"] == "run-parent-1"
        assert "run_title" not in ev_conflict["payload"]
        assert "failure_reason" not in ev_conflict["payload"]


def test_antigravity_subagent_background_wait_keeps_running_and_reconciler_not_fully_idle(tmp_path):
    from collector.local_titles import AntigravityLocalMetadata

    redactor = Redactor()
    reducer = Reducer()
    with Outbox(":memory:") as q:
        # 1) Subagent (via parentConversationId) with fullyIdle=False, continuationActive=False stays running/executing
        ev_start = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "sub-bg", "parentConversationId": "coord-1", "turnId": "t1"},
            redactor, q,
        )
        ev_wait = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "sub-bg", "turnId": "t1", "fullyIdle": False, "continuationActive": False},
            redactor, q,
        )
        # 2) Subagent (via local_meta().nesting_depth=1 only) with fullyIdle=False stays running/executing
        ev_depth = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "sub-depth", "turnId": "t1", "fullyIdle": False, "continuationActive": False},
            redactor, q, metadata_lookup=lambda _cid: AntigravityLocalMetadata(nesting_depth=1),
        )
        # 3) Subagent TERMINAL_CUSTOM_HOOK still transitions to run.idle
        ev_term = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "sub-bg", "turnId": "t1",
             "terminationReason": "TERMINAL_CUSTOM_HOOK", "fullyIdle": False, "continuationActive": False},
            redactor, q,
        )
        # 4) Coordinator (is_subagent=False) with fullyIdle=False also stays running/executing while waiting on bg tasks/subagents
        ev_coord = antigravity_hook.observe(
            {"hookEventName": "Stop", "conversationId": "coord-1", "turnId": "t1", "fullyIdle": False, "continuationActive": False},
            redactor, q, metadata_lookup=lambda _cid: AntigravityLocalMetadata(nesting_depth=0),
        )
        for ev in (ev_start, ev_wait, ev_depth, ev_term, ev_coord):
            validate_event(ev)
        reducer.apply_event(ev_start)
        reducer.apply_event(ev_wait)
        snap = reducer.build_snapshot("2026-12-08T12:00:00Z")
        sub_run = next(r for r in snap["runs"] if r["run_id"] == ev_start["payload"]["run_id"])
        assert ev_wait["event_type"] == "run.observed"
        assert ev_wait["payload"]["activity"] == "executing"
        assert ev_wait["payload"]["activity_detail"] == "等待后台任务完成"
        assert sub_run["work_state"] == "running"
        assert ev_depth["event_type"] == "run.observed" and ev_depth["payload"]["activity"] == "executing"
        assert ev_term["event_type"] == "run.idle"
        assert ev_coord["event_type"] == "run.observed" and ev_coord["payload"]["activity"] == "executing"

    # 5) Reconciler: IDLE + not_fully_idle=1 -> no run.idle (both subagent and coordinator); not_fully_idle=0 -> run.idle
    ag_dir = tmp_path / "ag"
    ag_dir.mkdir()
    con = sqlite3.connect(ag_dir / "conversation_summaries.db")
    con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, status TEXT, killed INTEGER, not_fully_idle INTEGER, nesting_depth INTEGER)")
    con.executemany(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
        [
            ("sub-bg-db", "CASCADE_RUN_STATUS_IDLE", 0, 1, 1),
            ("sub-sleep-db", "CASCADE_RUN_STATUS_IDLE", 0, 0, 1),
            ("sub-parent-db", "CASCADE_RUN_STATUS_IDLE", 0, 1, 0),
            ("coord-bg-db", "CASCADE_RUN_STATUS_IDLE", 0, 1, 0),
            ("coord-idle-db", "CASCADE_RUN_STATUS_IDLE", 0, 0, 0),
        ],
    )
    con.commit()
    con.close()
    open_sessions = {
        "r-sub-bg": {"source": "antigravity", "raw_session_id": "sub-bg-db", "work_state": "running", "last_seen_at": 100.0},
        "r-sub-sleep": {"source": "antigravity", "raw_session_id": "sub-sleep-db", "work_state": "running", "last_seen_at": 100.0},
        "r-sub-parent": {"source": "antigravity", "raw_session_id": "sub-parent-db", "parent_run_id": "run-coord", "work_state": "running", "last_seen_at": 100.0},
        "r-coord-bg": {"source": "antigravity", "raw_session_id": "coord-bg-db", "work_state": "running", "last_seen_at": 100.0},
        "r-coord-idle": {"source": "antigravity", "raw_session_id": "coord-idle-db", "work_state": "running", "last_seen_at": 100.0},
    }
    actions = dict(find_reconcilable_sessions(open_sessions, now=200.0, grace_seconds=45.0, antigravity_dir=ag_dir))
    assert "r-sub-bg" not in actions
    assert "r-sub-parent" not in actions
    assert "r-coord-bg" not in actions
    assert actions["r-sub-sleep"] == "run.idle"
    assert actions["r-coord-idle"] == "run.idle"
