"""End-to-end Wave 2 integration tests across adapters, Outbox, Sender, Relay, and Pairing."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector import hook_cli
from collector.adapters import antigravity_hook, codex_hook
from collector.hook_installer import build_claude_hook_command, load_claude_patch_plan
from collector.liveness import probe_live_codex_jsonl
from collector.outbox import Outbox
from collector.pairing import build_pairing_uri, parse_pairing_uri
from collector.redactor import Redactor
from collector.sender import Sender
from collector.usage_probe import probe_codex_usage
from relay.app import FEATURE_HEADER, create_app
from shared.protocol import Reducer, merge_remote_snapshot, validate_event

COLLECTOR_TOKEN = "v10-collector-secret-token"
VIEWER_TOKEN = "v10-viewer-secret-token"
PRIVATE_PATH = "/Users/alice/private_workspace/secret_project/outbox.py"
SECRET_BEARER = "Bearer sk-1234567890abcdefghijklmnop"


def _invoke_hook_cli_inproc(argv: list[str], record: dict, monkeypatch) -> tuple[int, str]:
    raw_in = json.dumps(record).encode("utf-8")
    monkeypatch.setattr(sys, "stdin", type("FakeStdin", (), {"buffer": io.BytesIO(raw_in)})())
    out_buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out_buf)
    return hook_cli.main(argv), out_buf.getvalue()


def _schema_validator(def_name: str) -> Draft202012Validator:
    schema = json.loads((ROOT / "shared/protocol/schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator({"$defs": schema["$defs"], "$ref": f"#/$defs/{def_name}"})


def test_claude_hook_cli_full_lifecycle_to_relay_and_feature_negotiation(tmp_path, monkeypatch):
    db_path, mapping_path = tmp_path / "outbox.sqlite", tmp_path / "mapping.json"
    repo_dir = str(tmp_path / "AgentMonitor")
    mapping_path.write_text(json.dumps({"workspaces": {
        repo_dir: {"project_id": "project-agent-monitor", "worktree_id": "wt-main", "project_name": "AgentMonitor"},
    }}), encoding="utf-8")

    plan = load_claude_patch_plan()
    assert plan["source"] == "claude_code"
    assert "collector/hook_cli.py claude_code" in build_claude_hook_command(ROOT, db_path, mapping_path)

    sid = "claude-sess-001"
    records_and_args = [
        (["claude_code", str(db_path), str(mapping_path)],
         {"hook_event_name": "SessionStart", "session_id": sid, "cwd": repo_dir}),
        (["--source", "claude", str(db_path), str(mapping_path)],
         {"hook_event_name": "UserPromptSubmit", "session_id": sid, "cwd": repo_dir, "turn_id": "turn-1",
          "prompt": "# 集成 Claude Code 只读监控\n详细正文不应外泄 " + SECRET_BEARER}),
        (["--source=claude_code", "--db", str(db_path), "--mapping", str(mapping_path)],
         {"hook_event_name": "PreToolUse", "session_id": sid, "cwd": repo_dir, "turn_id": "turn-1",
          "tool_name": "Edit", "tool_input": {"file_path": PRIVATE_PATH, "new_string": SECRET_BEARER}}),
        (["claude_code", str(db_path), str(mapping_path)],
         {"hook_event_name": "SubagentStart", "session_id": sid, "agent_id": "sub-verifier",
          "agent_type": "协议核验子代理", "cwd": repo_dir}),
        (["claude_code", str(db_path), str(mapping_path)],
         {"hook_event_name": "SubagentStop", "session_id": sid, "agent_id": "sub-verifier", "cwd": repo_dir}),
    ]
    for argv, rec in records_and_args:
        rc, stdout = _invoke_hook_cli_inproc(argv, rec, monkeypatch)
        assert (rc, stdout) == (0, "{}\n")

    app = create_app(tmp_path / "relay.sqlite", collector_token=COLLECTOR_TOKEN,
                     viewer_tokens=(VIEWER_TOKEN,), normal_coalesce_seconds=0.0)
    modern_headers = {"Authorization": f"Bearer {VIEWER_TOKEN}", FEATURE_HEADER: "display_titles,live_telemetry"}
    legacy_headers = {"Authorization": f"Bearer {VIEWER_TOKEN}", FEATURE_HEADER: "display_titles"}

    with TestClient(app) as client:
        def post_to_relay(body: dict) -> int:
            return client.post("/api/v1/events", json=body,
                               headers={"Authorization": f"Bearer {COLLECTOR_TOKEN}"}).status_code

        with Outbox(db_path) as queue:
            sender = Sender(queue, post_to_relay, heartbeat_interval=30)
            sender.next_heartbeat = float("inf")
            assert sender.tick() is True and queue.peek() is None

        # 1) Modern viewer declaring live_telemetry receives claude_code + editing activity.
        snap_modern = client.get("/api/v1/snapshot", headers=modern_headers).json()
        _schema_validator("MonitorSnapshot").validate(snap_modern)
        raw_modern = json.dumps(snap_modern)
        assert PRIVATE_PATH not in raw_modern and SECRET_BEARER not in raw_modern

        runs_by_parent = {bool(r["parent_run_id"]): r for r in snap_modern["runs"]}
        parent_run, child_run = runs_by_parent[False], runs_by_parent[True]
        assert (parent_run["source"], parent_run["work_state"]) == ("claude_code", "running")
        assert (parent_run["activity"], parent_run["activity_detail"]) == ("editing", "编辑 outbox.py")
        assert parent_run["project_name"] == "AgentMonitor"
        assert (child_run["source"], child_run["work_state"]) == ("claude_code", "turn_ended")
        assert child_run["parent_run_id"] == parent_run["run_id"]
        assert "activity" not in child_run and "activity_detail" not in child_run

        events_modern = client.get("/api/v1/events?after_cursor=0&limit=50", headers=modern_headers).json()
        assert any(
            item["event"]["payload"].get("source") == "claude_code"
            and item["event"]["payload"].get("activity") == "editing"
            for item in events_modern["events"]
        )

        # 2) Legacy viewer without live_telemetry gets downgraded source and stripped telemetry.
        snap_legacy = client.get("/api/v1/snapshot", headers=legacy_headers).json()
        _schema_validator("MonitorSnapshot").validate(snap_legacy)
        assert all(r["source"] == "codex_cli" for r in snap_legacy["runs"])
        assert all("activity" not in r and "activity_detail" not in r for r in snap_legacy["runs"])
        assert "usage_summary" not in snap_legacy

        events_legacy = client.get("/api/v1/events?after_cursor=0&limit=50", headers=legacy_headers).json()
        for item in events_legacy["events"]:
            ev_payload = item["event"]["payload"]
            assert ev_payload.get("source") != "claude_code"
            assert "activity" not in ev_payload and "activity_detail" not in ev_payload

        # 3) PostToolUse transitions back to thinking (clearing detail), Stop clears all telemetry.
        for rec in (
            {"hook_event_name": "PostToolUse", "session_id": sid, "cwd": repo_dir, "turn_id": "turn-1", "tool_name": "Edit"},
            {"hook_event_name": "Stop", "session_id": sid, "cwd": repo_dir, "turn_id": "turn-1"},
        ):
            assert _invoke_hook_cli_inproc(["claude_code", str(db_path), str(mapping_path)], rec, monkeypatch)[0] == 0
            with Outbox(db_path) as queue:
                s = Sender(queue, post_to_relay)
                s.next_heartbeat = float("inf")
                assert s.tick() is True

        final_snap = client.get("/api/v1/snapshot", headers=modern_headers).json()
        ended_parent = next(r for r in final_snap["runs"] if r["run_id"] == parent_run["run_id"])
        assert ended_parent["work_state"] == "turn_ended"
        assert "activity" not in ended_parent and "activity_detail" not in ended_parent


def test_codex_and_antigravity_activity_redaction_isolation_and_422_fallback(tmp_path):
    redactor = Redactor({"workspaces": {
        "/repo/monitor": {"project_id": "project-monitor", "worktree_id": "wt-main", "project_name": "Monitor"},
    }})
    with Outbox(tmp_path / "outbox.sqlite") as queue:
        ev_codex = codex_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "cx-1", "cwd": "/repo/monitor",
             "tool_name": "exec_command", "tool_input": {"cmd": f"pytest {PRIVATE_PATH} -q"}},
            "codex_cli", redactor, queue,
        )
        validate_event(ev_codex)
        assert (ev_codex["payload"]["activity"], ev_codex["payload"]["activity_detail"]) == ("testing", "运行 pytest")
        assert PRIVATE_PATH not in json.dumps(ev_codex)

        ev_fail = codex_hook.observe(
            {"hook_event_name": "PostToolUse", "session_id": "cx-1", "cwd": "/repo/monitor",
             "tool_response": {"exit_code": 2, "stderr": SECRET_BEARER}},
            "codex_cli", redactor, queue,
        )
        assert ev_fail["event_type"] == "tool.failed" and "activity" not in ev_fail["payload"]

        ev_ag_start = antigravity_hook.observe(
            {"hookEventName": "PreInvocation", "conversationId": "ag-1", "cwd": "/repo/monitor"},
            redactor, queue,
        )
        assert ev_ag_start["payload"]["activity"] == "thinking"

        ev_ag_tool = antigravity_hook.observe(
            {"hookEventName": "PreToolUse", "conversationId": "ag-1", "cwd": "/repo/monitor",
             "toolCall": {"name": "read_file", "args": {"Path": PRIVATE_PATH}}},
            redactor, queue,
        )
        assert (ev_ag_tool["payload"]["activity"], ev_ag_tool["payload"]["activity_detail"]) == ("reading", "阅读 outbox.py")
        assert PRIVATE_PATH not in json.dumps(ev_ag_tool)

        # Core identity conflict on frozen run_id clears both display and telemetry fields.
        forged = {
            **redactor.independent("antigravity", "ag-1", "/repo/monitor"),
            "session_id": "session-other-attacker", "project_name": "ForgedProject",
            "run_title": "ForgedTitle", "activity": "browsing", "activity_detail": "浏览网页",
        }
        ev_forged = queue.observe_hook(forged, "tool.started")
        for key in ("project_name", "run_title", "activity", "activity_detail"):
            assert key not in ev_forged["payload"]

    posted_batches: list[list[dict]] = []
    responses = iter([422, 422, 422, 200])

    def fake_old_relay(body: dict) -> int:
        posted_batches.append(body["events"])
        return next(responses)

    with Outbox(":memory:") as q2:
        ident = {
            **redactor.independent("claude_code", "cl-legacy", "/repo/monitor"),
            "project_name": "Monitor", "run_title": "兼容测试",
            "activity": "editing", "activity_detail": "编辑 sender.py",
        }
        q2.observe_hook(ident, "tool.started")
        sender = Sender(q2, fake_old_relay)
        sender.next_heartbeat = float("inf")
        assert sender.tick() is True and len(posted_batches) == 4
        assert posted_batches[0][0]["payload"]["source"] == "claude_code"
        assert posted_batches[0][0]["payload"]["activity"] == "editing"
        assert posted_batches[1][0]["payload"]["source"] == "claude_code"
        assert "activity" not in posted_batches[1][0]["payload"]
        assert posted_batches[1][0]["payload"]["run_title"] == "兼容测试"
        assert "run_title" not in posted_batches[2][0]["payload"]
        assert posted_batches[2][0]["payload"]["source"] == "claude_code"
        assert posted_batches[3][0]["payload"]["source"] == "codex_cli"


def test_sender_usage_probe_caching_and_zombie_codex_failsafe_cleanup(tmp_path):
    codex_dir = tmp_path / ".codex"
    sessions_dir = codex_dir / "sessions" / "2026" / "12" / "05"
    sessions_dir.mkdir(parents=True)

    alive_uuid = "019b1111-2222-7333-8444-555555555555"
    dead_uuid = "019b9999-8888-7777-8666-444444444444"
    ended_uuid = "019b7777-6666-7555-8444-333333333333"
    alive_jsonl = sessions_dir / f"rollout-2026-12-05T15-00-00-{alive_uuid}.jsonl"

    base_dt = datetime(2026, 12, 5, 15, 0, 0, tzinfo=timezone.utc)
    alive_jsonl.write_text("\n".join(json.dumps(obj) for obj in [
        {"type": "session_meta", "payload": {"id": alive_uuid}},
        {"timestamp": "2026-12-05T15:00:05Z", "type": "event_msg", "payload": {
            "type": "token_count",
            "info": {"total_token_usage": {
                "input_tokens": 92000, "cached_input_tokens": 64000,
                "output_tokens": 18000, "total_tokens": 110000,
            }},
            "rate_limits": {
                "limit_id": "codex",
                "primary": {"used_percent": 42.5, "window_minutes": 300, "resets_at": "2026-12-05T18:30:00Z"},
                "secondary": {"used_percent": 18, "window_minutes": 10080, "resets_at": "2026-12-10T00:00:00Z"},
            },
        }},
    ]) + "\n", encoding="utf-8")

    db_path = tmp_path / "outbox.sqlite"
    redactor = Redactor()
    with Outbox(db_path) as queue:
        ev_alive = codex_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": alive_uuid, "tool_name": "exec_command", "tool_input": {"cmd": "pytest"}},
            "codex_cli", redactor, queue,
        )
        ev_dead = codex_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": dead_uuid, "tool_name": "edit_file", "tool_input": {"path": "/tmp/foo.py"}},
            "codex_desktop", redactor, queue,
        )
        codex_hook.observe({"hook_event_name": "SessionStart", "session_id": ended_uuid}, "codex_cli", redactor, queue)
        ev_ended = codex_hook.observe({"hook_event_name": "Stop", "session_id": ended_uuid}, "codex_cli", redactor, queue)
        queue.db.execute("UPDATE hook_sessions SET last_active_at=?", ("2026-12-05T15:00:00Z",))

    alive_run_id, dead_run_id, ended_run_id = (
        ev_alive["payload"]["run_id"], ev_dead["payload"]["run_id"], ev_ended["payload"]["run_id"],
    )
    mono, wall = [100.0], [base_dt.timestamp() + 20.0]
    usage_calls, usage_should_fail, lsof_mode = [0], [False], ["ok"]

    def injected_usage():
        usage_calls[0] += 1
        if usage_should_fail[0]:
            raise RuntimeError("simulated disk error")
        return probe_codex_usage(codex_dir=codex_dir, now=base_dt + timedelta(seconds=10))

    lsof_stdout = f"p1234\nccodex\nf9\naw\nn{alive_jsonl}\n"

    def injected_liveness():
        if lsof_mode[0] == "none":
            return probe_live_codex_jsonl(runner=lambda cmd, timeout: (2, "", "lsof permission denied"))
        return probe_live_codex_jsonl(runner=lambda cmd, timeout: (0, lsof_stdout, ""))

    delivered: list[dict] = []
    reducer = Reducer(authority_id="auth-v10")

    def post(body: dict) -> int:
        for ev in body["events"]:
            validate_event(ev)
            delivered.append(ev)
            reducer.apply_event(ev)
        return 200

    with Outbox(db_path) as queue:
        sender = Sender(
            queue, post, heartbeat_interval=30, clock=lambda: wall[0], monotonic=lambda: mono[0],
            usage_probe=injected_usage, usage_interval=60.0,
            liveness_probe=injected_liveness, liveness_interval=30.0,
            stale_grace_seconds=45.0, codex_dir=codex_dir,
        )

        # Tick 1 (+20s < 45s grace): drains initial events + heartbeat with usage_summary; no cancellation.
        assert sender.tick() is True and usage_calls[0] == 1
        heartbeats = [e for e in delivered if e["event_type"] == "collector.heartbeat"]
        assert heartbeats[0]["payload"]["usage_summary"]["sources"][0]["window_5h_used_pct"] == 42.5
        assert heartbeats[0]["payload"]["usage_summary"]["sources"][0]["today_total_tokens"] == 110000
        assert not any(e["event_type"] == "run.cancelled" for e in delivered)

        # Tick 2 (+60s > 45s grace, lsof fails -> returns None): FAIL-SAFE must NOT cancel dead_run!
        mono[0], wall[0], lsof_mode[0] = 130.0, base_dt.timestamp() + 60.0, "none"
        assert sender.tick() is True and usage_calls[0] == 1
        assert not any(e["event_type"] == "run.cancelled" for e in delivered)

        # Tick 3 (+90s > 45s grace, lsof ok, usage_probe raises -> heartbeat still succeeds):
        mono[0], wall[0], lsof_mode[0], usage_should_fail[0] = 160.0, base_dt.timestamp() + 90.0, "ok", True
        assert sender.tick() is True and usage_calls[0] == 2
        cancelled = [e for e in delivered if e["event_type"] == "run.cancelled"]
        assert len(cancelled) == 1 and cancelled[0]["payload"]["run_id"] == dead_run_id
        assert cancelled[0]["payload"]["activity"] is None

        # Tick 4 (+125s): dead_run is already closed=1, must NOT emit duplicate run.cancelled.
        mono[0], wall[0] = 195.0, base_dt.timestamp() + 125.0
        sender.tick()
        assert len([e for e in delivered if e["event_type"] == "run.cancelled"]) == 1

    snap = reducer.build_snapshot("2026-12-05T15:02:10Z")
    by_id = {r["run_id"]: r for r in snap["runs"]}
    assert (by_id[alive_run_id]["work_state"], by_id[alive_run_id]["activity"]) == ("running", "testing")
    assert by_id[dead_run_id]["work_state"] == "cancelled"
    assert "activity" not in by_id[dead_run_id] and "activity_detail" not in by_id[dead_run_id]
    assert by_id[ended_run_id]["work_state"] == "turn_ended"
    assert snap["usage_summary"]["sources"][0]["today_total_tokens"] == 110000


def test_exported_relay_snapshot_contract_and_cross_platform_pairing_vectors(tmp_path, monkeypatch):
    db_path, mapping_path = tmp_path / "outbox.sqlite", tmp_path / "mapping.json"
    mapping_path.write_text(json.dumps({"workspaces": {
        "/workspace/monitor": {"project_id": "project-agent-monitor", "worktree_id": "wt-main", "project_name": "AgentMonitor"},
    }}), encoding="utf-8")

    _invoke_hook_cli_inproc(
        ["claude_code", str(db_path), str(mapping_path)],
        {"hook_event_name": "PreToolUse", "session_id": "claude-contract-s1", "cwd": "/workspace/monitor",
         "turn_id": "t-claude", "run_title": "Claude 跨端契约核验", "tool_name": "Edit",
         "tool_input": {"file_path": "/workspace/monitor/collector/outbox.py"}},
        monkeypatch,
    )
    usage_fixture = {
        "captured_at": "2026-12-05T15:20:00Z",
        "sources": [{
            "source": "codex_cli", "window_5h_used_pct": 42.5, "window_5h_reset_at": "2026-12-05T18:30:00Z",
            "window_7d_used_pct": 18, "window_7d_reset_at": "2026-12-10T00:00:00Z",
            "today_total_tokens": 1280000, "today_input_tokens": 920000,
            "today_output_tokens": 360000, "today_cached_input_tokens": 640000,
        }],
    }

    app = create_app(tmp_path / "relay.sqlite", collector_token=COLLECTOR_TOKEN,
                     viewer_tokens=(VIEWER_TOKEN,), normal_coalesce_seconds=0.0)
    with TestClient(app) as client:
        def post(body: dict) -> int:
            return client.post("/api/v1/events", json=body,
                               headers={"Authorization": f"Bearer {COLLECTOR_TOKEN}"}).status_code

        with Outbox(db_path) as queue:
            codex_hook.observe(
                {"hook_event_name": "PreToolUse", "session_id": "codex-contract-s1", "cwd": "/workspace/monitor",
                 "turn_id": "t-codex", "run_title": "Codex 回归测试", "tool_name": "exec_command",
                 "tool_input": {"cmd": "pytest tests/test_v10_integration.py -q"}},
                "codex_cli", Redactor.load(mapping_path), queue,
            )
            sender = Sender(queue, post, usage_probe=lambda: usage_fixture,
                            clock=lambda: datetime(2026, 12, 5, 15, 20, tzinfo=timezone.utc).timestamp())
            assert sender.tick() is True

        exported = client.get("/api/v1/snapshot", headers={
            "Authorization": f"Bearer {VIEWER_TOKEN}", FEATURE_HEADER: "display_titles,live_telemetry",
        }).json()

    _schema_validator("MonitorSnapshot").validate(exported)
    merged = merge_remote_snapshot(None, exported, "2026-12-05T15:25:00Z")
    assert merged["protocol_version"] == 1 and merged["read_only"] is True
    assert merged["usage_summary"] == usage_fixture
    by_source = {r["source"]: r for r in exported["runs"]}
    assert (by_source["claude_code"]["activity"], by_source["claude_code"]["activity_detail"]) == ("editing", "编辑 outbox.py")
    assert (by_source["codex_cli"]["activity"], by_source["codex_cli"]["activity_detail"]) == ("testing", "运行 pytest")

    uri_https = build_pairing_uri("https://relay.example.com/", "viewer_tok+123", label="Mac Studio (C++)")
    assert uri_https == (
        "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com"
        "&token=viewer_tok%2B123&label=Mac%20Studio%20%28C%2B%2B%29"
    )
    assert parse_pairing_uri(uri_https) == {
        "version": 1, "relay_url": "https://relay.example.com", "viewer_token": "viewer_tok+123", "label": "Mac Studio (C++)",
    }
    reordered = "agentmonitor://pair?token=viewer_tok%2B123&v=1&label=&url=http%3A%2F%2F127.0.0.1%3A8765%2F"
    assert parse_pairing_uri(reordered) == {
        "version": 1, "relay_url": "http://127.0.0.1:8765", "viewer_token": "viewer_tok+123", "label": None,
    }
    long_uri = build_pairing_uri("https://relay.example.com", "abcd1234", label="甲" * 45)
    assert parse_pairing_uri(long_uri)["label"] == ("甲" * 39 + "…")
    for bad_uri in (
        "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=abcd1234&label=bad%0Alabel",
        "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=abcd1234&label=%FF",
        "agentmonitor://pair?v=1&url=https%3A%2F%2F%40relay.example.com&token=abcd1234",
    ):
        with pytest.raises(ValueError):
            parse_pairing_uri(bad_uri)


def test_strict_python310_fromisoformat_simulation_across_collector_parsers(monkeypatch):
    from collector import liveness, outbox as outbox_mod, usage_probe as usage_mod

    real_fromisoformat = datetime.fromisoformat

    class Py310DateTime(datetime):
        @classmethod
        def fromisoformat(cls, text: str):
            assert not text.endswith("Z"), f"Python 3.10 rejects trailing Z: {text}"
            if "." in text:
                frac = text.split(".", 1)[1]
                for sep in ("+", "-"):
                    if sep in frac:
                        frac = frac.split(sep, 1)[0]
                        break
                assert len(frac) in (3, 6), f"Python 3.10 rejects {len(frac)} fractional digits: {text}"
            return real_fromisoformat(text)

    monkeypatch.setattr(liveness, "datetime", Py310DateTime)
    monkeypatch.setattr(outbox_mod, "datetime", Py310DateTime)
    monkeypatch.setattr(usage_mod, "datetime", Py310DateTime)

    for raw in (
        "2026-12-05T15:00:01.5Z",
        "2026-12-05T15:00:01.12Z",
        "2026-12-05T15:00:01.1234Z",
        "2026-12-05T15:00:01.12345+08:00",
        "2026-12-05T15:00:01.123456789Z",
    ):
        assert liveness._parse_timestamp(raw) is not None
        assert outbox_mod._parse_utc_epoch(raw) is not None
        assert usage_mod._parse_datetime(raw) is not None


def test_sender_resolves_codex_home_default_and_downgrades_new_sources_on_422(tmp_path, monkeypatch):
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    monkeypatch.delenv("AGENT_MONITOR_CODEX_DIR", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    redactor = Redactor()
    with Outbox(":memory:") as queue:
        sender = Sender(queue, lambda body: 200)
        assert sender.telemetry.codex_dir == codex_home

    for new_src in ("workbuddy", "kimi_code", "zcode", "qwen_code", "qoder"):
        posted: list[list[dict]] = []
        statuses = iter([422, 200])

        def post_old_relay(body: dict) -> int:
            posted.append(body["events"])
            return next(statuses)

        with Outbox(":memory:") as q:
            ident = redactor.independent(new_src, f"s-{new_src}", None)
            q.observe_hook(ident, "run.started")
            sender = Sender(q, post_old_relay)
            sender.next_heartbeat = float("inf")
            assert sender.tick() is True and len(posted) == 2
            assert posted[0][0]["payload"]["source"] == new_src
            assert posted[1][0]["payload"]["source"] == "codex_cli"
