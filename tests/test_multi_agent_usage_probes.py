"""Unit tests for Phase 1 multi-agent local usage probes, schema extensions, and two-stage 422 fallback."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys

from jsonschema import Draft202012Validator
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.claude_statusline_bridge import (
    plan_claude_statusline_unwrap, plan_claude_statusline_wrap,
    read_claude_rate_limits_cache, run_chained_statusline, write_claude_rate_limits_cache,
)
from collector.outbox import Outbox
from collector.redactor import Redactor
from collector.sender import Sender
from collector.telemetry_loop import TelemetryLoop
from collector.usage_local_probes import (
    normalize_antigravity_buckets, probe_antigravity_local_usage, probe_claude_local_usage,
    probe_kimi_local_usage, probe_qoder_local_usage, probe_qwen_local_usage,
    probe_workbuddy_local_usage, probe_zcode_local_usage, select_antigravity_primary_bucket,
)
from collector.usage_probe import probe_all_local_usage
from shared.protocol import (
    Reducer, USAGE_SOURCE_EXT_FIELDS, USAGE_SOURCE_V1_FIELDS, merge_remote_snapshot,
    strip_usage_extensions_event, strip_usage_extensions_snapshot, validate_event,
)

SCHEMA = json.loads((ROOT / "shared/protocol/schema.json").read_text(encoding="utf-8"))
EVENT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorEvent"})
SNAPSHOT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorSnapshot"})

# Legacy Android WireProtocol.kt allKnownKeys snapshot prior to Phase 1 quota extension.
LEGACY_ANDROID_ALL_KNOWN_KEYS = {
    "protocol_version", "snapshot_version", "cursor_seq", "page_last_cursor", "seq",
    "pending_attention_count", "running_count", "failed_count", "recent_ended_count",
    "total_runs", "supported", "unsupported", "unknown", "quarantined_count",
    "today_total_tokens", "today_input_tokens", "today_output_tokens", "today_cached_input_tokens",
    "window_5h_used_pct", "window_7d_used_pct", "read_only", "task_id_confirmed", "is_replay",
    "should_alert", "has_more", "cursor_valid", "reset_required", "mac_last_seen_at", "data_as_of",
    "worktree_id", "task_id", "parent_run_id", "request_id", "last_tool_error", "project_name",
    "task_title", "run_title", "authority_id", "server_broadcast_at", "wait_state", "error_code",
    "failure_reason", "activity", "activity_detail", "usage_summary", "window_5h_reset_at",
    "window_7d_reset_at", "generated_at", "link_health", "summary", "pending_items", "projects",
    "runs", "capabilities_summary", "type", "reason", "status", "server_received_at", "snapshot",
    "alert_event", "events", "received_at", "event", "approval_wait", "parent_relation",
    "project_id", "tasks", "independent_sessions", "session_id", "run_ids", "source", "run_id",
    "turn_id", "work_state", "capabilities", "state_observed_at", "waiting_since", "event_id",
    "producer_id", "producer_epoch", "observed_at", "event_type", "payload", "captured_at", "sources",
}


def _hb_event(seq: int, usage_summary: dict | None, observed_at: str = "2026-12-07T08:00:00Z") -> dict:
    payload: dict = {"status": "alive", **({"usage_summary": usage_summary} if usage_summary is not None else {})}
    return {
        "protocol_version": 1, "event_id": f"hb-ext-{seq}", "producer_id": "mac-collector",
        "producer_epoch": "epoch-1", "seq": seq, "observed_at": observed_at,
        "event_type": "collector.heartbeat", "payload": payload,
    }


def _v10_schema_without_usage_extensions() -> Draft202012Validator:
    defs = json.loads(json.dumps(SCHEMA["$defs"]))
    defs.pop("UsageBucket", None)
    props = defs["UsageSourceSummary"]["properties"]
    for key in list(props):
        if key not in USAGE_SOURCE_V1_FIELDS:
            props.pop(key)
    return Draft202012Validator({"$defs": defs, "$ref": "#/$defs/MonitorEvent"})


def test_schema_extension_keys_zero_collision_with_legacy_android_and_strict_validation():
    bucket_keys = set(SCHEMA["$defs"]["UsageBucket"]["properties"].keys())
    ext_keys = set(USAGE_SOURCE_EXT_FIELDS)
    assert ext_keys == {
        "quota_kind", "quota_state", "source_updated_at", "plan_label",
        "cycle_used_pct", "cycle_reset_at", "cycle_window_kind",
        "credits_remaining", "credits_total", "credits_unit",
        "today_used_credits", "buckets",
    }
    assert ext_keys.isdisjoint(LEGACY_ANDROID_ALL_KNOWN_KEYS)
    assert bucket_keys.isdisjoint(LEGACY_ANDROID_ALL_KNOWN_KEYS)

    rich_usage = {
        "captured_at": "2026-12-07T08:00:00Z",
        "sources": [
            {
                "source": "antigravity",
                "window_5h_used_pct": None, "window_5h_reset_at": None,
                "window_7d_used_pct": None, "window_7d_reset_at": None,
                "today_total_tokens": 250000, "today_input_tokens": 220000,
                "today_output_tokens": 30000, "today_cached_input_tokens": 180000,
                "quota_kind": "multi_bucket", "quota_state": "fresh",
                "source_updated_at": "2026-12-07T07:59:00Z", "plan_label": "Pro",
                "cycle_used_pct": 25.5, "cycle_reset_at": "2027-01-01T00:00:00Z", "cycle_window_kind": "monthly",
                "credits_remaining": 450.5, "credits_total": 1000, "credits_unit": "Credits", "today_used_credits": 12.25,
                "buckets": [
                    {
                        "bucket_id": "gemini", "bucket_label": "Gemini", "window_kind": "5h",
                        "is_primary_bucket": True, "used_pct": 15.0, "reset_at": "2026-12-07T12:00:00Z",
                    },
                    {
                        "bucket_id": "claude_gpt", "bucket_label": "Claude / GPT", "window_kind": "7d",
                        "is_primary_bucket": False, "used_pct": 70.0, "reset_at": "2026-12-12T00:00:00Z",
                    },
                ],
            },
        ],
    }
    ev = _hb_event(1, rich_usage)
    validate_event(ev)
    EVENT_VALIDATOR.validate(ev)

    reducer = Reducer(authority_id="auth-ext")
    assert reducer.apply_event(ev).applied is True
    snap = reducer.build_snapshot("2026-12-07T08:00:05Z")
    SNAPSHOT_VALIDATOR.validate(snap)
    merged = merge_remote_snapshot(None, snap, "2026-12-07T08:00:06Z")
    assert merged["usage_summary"] == rich_usage

    stripped_ev = strip_usage_extensions_event(ev)
    stripped_snap = strip_usage_extensions_snapshot(snap)
    _v10_schema_without_usage_extensions().validate(stripped_ev)
    assert set(stripped_ev["payload"]["usage_summary"]["sources"][0].keys()) == set(USAGE_SOURCE_V1_FIELDS)
    assert set(stripped_snap["usage_summary"]["sources"][0].keys()) == set(USAGE_SOURCE_V1_FIELDS)

    invalid_cases = [
        {"source": "codex_cli", "quota_kind": "invalid_kind"},
        {"source": "codex_cli", "quota_state": "broken"},
        {"source": "codex_cli", "cycle_window_kind": "yearly"},
        {"source": "codex_cli", "credits_remaining": -1},
        {"source": "codex_cli", "credits_total": True},
        {"source": "codex_cli", "today_used_credits": -0.01},
        {"source": "codex_cli", "buckets": [{"bucket_id": "b1", "bucket_label": "B1", "window_kind": "bad"}]},
        {"source": "codex_cli", "buckets": [
            {"bucket_id": f"b{i}", "bucket_label": f"B{i}", "window_kind": "5h"} for i in range(7)
        ]},
        {"source": "codex_cli", "buckets": [
            {"bucket_id": "gemini", "bucket_label": "Gemini", "window_kind": "5h", "is_primary_bucket": None}
        ]},
    ]
    for bad_src in invalid_cases:
        bad_ev = _hb_event(2, {"captured_at": "2026-12-07T08:00:00Z", "sources": [bad_src]})
        assert not EVENT_VALIDATOR.is_valid(bad_ev)
        with pytest.raises(ValueError):
            validate_event(bad_ev)


def test_antigravity_gemini_primary_bucket_ordering_and_expiry():
    raw_buckets = [
        {
            "bucket_id": "claude-sonnet", "bucket_label": "Claude / GPT Pool", "window_kind": "7d",
            "is_primary_bucket": True, "used_pct": 82.0, "reset_at": "2026-12-10T00:00:00Z",
        },
        {
            "bucket_id": "gemini-pro-pool", "bucket_label": "Gemini 2.5 Pro", "window_kind": "5h",
            "used_pct": 15.0, "reset_at": "2026-12-07T12:00:00Z",
        },
        {
            "bucket_id": "expired-pool", "bucket_label": "Legacy Pool", "window_kind": "daily",
            "used_pct": 95.0, "reset_at": "2026-12-07T05:00:00Z",
        },
    ]
    normalized = normalize_antigravity_buckets(raw_buckets, now="2026-12-07T08:00:00Z")
    assert len(normalized) == 3
    assert normalized[0] == {
        "bucket_id": "gemini", "bucket_label": "Gemini", "window_kind": "5h",
        "is_primary_bucket": True, "used_pct": 15, "reset_at": "2026-12-07T12:00:00Z",
    }
    assert normalized[1]["bucket_id"] == "claude-sonnet"
    assert normalized[1]["is_primary_bucket"] is False
    assert normalized[1]["used_pct"] == 82
    assert normalized[2]["bucket_id"] == "expired-pool"
    assert normalized[2]["used_pct"] == 95
    assert normalized[2]["reset_at"] == "2026-12-07T05:00:00Z"

    primary = select_antigravity_primary_bucket(raw_buckets, now="2026-12-07T08:00:00Z")
    assert primary is not None and primary["bucket_id"] == "gemini" and primary["used_pct"] == 15


def test_claude_statusline_bridge_cache_privacy_expiry_and_chaining(tmp_path):
    state_dir = tmp_path / "am-state"
    secret_cwd = "/private/secret/project/should_not_persist"
    stdin_payload = {
        "session_id": "secret-session-id",
        "cwd": secret_cwd,
        "transcript_path": "/private/secret/tx.jsonl",
        "rate_limits": {
            "five_hour": {"used_percentage": 64.5, "resets_at": "2026-12-07T07:00:00Z"},
            "seven_day": {"used_percentage": 28.0, "resets_at": "2026-12-12T00:00:00Z"},
            "plan_type": "Max",
        },
    }
    delegate = f"{sys.executable} -c \"import sys, json; d=json.load(sys.stdin); print('STATUS:' + d['rate_limits']['plan_type'])\""
    rc, stdout = run_chained_statusline(
        json.dumps(stdin_payload).encode("utf-8"),
        state_dir=state_dir,
        delegate_command=delegate,
    )
    assert rc == 0 and stdout.strip() == b"STATUS:Max"

    cache_file = state_dir / "claude_rate_limits.json"
    assert cache_file.is_file()
    raw_saved = cache_file.read_text(encoding="utf-8")
    assert secret_cwd not in raw_saved and "secret-session-id" not in raw_saved

    # At 08:00Z, five_hour (resets_at 07:00Z) has elapsed with 64.5% last observed; seven_day remains 28.
    cached = read_claude_rate_limits_cache(state_dir=state_dir, now="2026-12-07T08:00:00Z")
    assert cached is not None
    assert cached["window_5h_used_pct"] == 64.5 and cached["window_5h_reset_at"] == "2026-12-07T07:00:00Z"
    assert cached["window_7d_used_pct"] == 28 and cached["window_7d_reset_at"] == "2026-12-12T00:00:00Z"
    assert cached["quota_state"] == "window_reset"
    assert cached["plan_label"] == "Max"
    EVENT_VALIDATOR.validate(_hb_event(1, {"captured_at": "2026-12-07T08:00:00Z",
                                          "sources": [{"source": "claude_code", **cached}]}))

    # Pure in-memory wrap & unwrap preserves user's original statusLine command idempotently.
    orig_settings = {"theme": "dark", "statusLine": {"type": "command", "command": "npx ccstatusline", "padding": 2}}
    wrapped = plan_claude_statusline_wrap(
        orig_settings, python_executable=sys.executable, repo_root=ROOT, state_dir=state_dir,
    )
    wrapped_twice = plan_claude_statusline_wrap(
        wrapped, python_executable=sys.executable, repo_root=ROOT, state_dir=state_dir,
    )
    assert wrapped == wrapped_twice
    assert "--delegate-cmd 'npx ccstatusline'" in wrapped["statusLine"]["command"]
    assert plan_claude_statusline_unwrap(wrapped) == orig_settings

    # Symlink cache file is strictly rejected.
    sym_dir = tmp_path / "sym-state"
    sym_dir.mkdir()
    (sym_dir / "claude_rate_limits.json").symlink_to(cache_file)
    assert read_claude_rate_limits_cache(state_dir=sym_dir, now="2026-12-07T08:00:00Z") is None
    assert write_claude_rate_limits_cache(sym_dir, stdin_payload) is None


def test_claude_local_probe_reads_env_statusline_cache_even_with_explicit_claude_dir(tmp_path, monkeypatch):
    claude_dir = tmp_path / "explicit-claude"
    (claude_dir / "projects").mkdir(parents=True)
    state_dir = tmp_path / "env-state"
    write_claude_rate_limits_cache(state_dir, {
        "rate_limits": {"five_hour": {"used_percentage": 19.5, "resets_at": "2026-12-07T11:00:00Z"}},
    }, now="2026-12-07T08:00:00Z")
    monkeypatch.setenv("AGENT_MONITOR_STATE_DIR", str(state_dir))
    res = probe_claude_local_usage(claude_dir=claude_dir, now="2026-12-07T08:00:00Z")
    assert res is not None and res["quota_kind"] == "rolling_windows" and res["window_5h_used_pct"] == 19.5

    monkeypatch.delenv("AGENT_MONITOR_STATE_DIR", raising=False)
    monkeypatch.setenv("AGENT_MONITOR_CLAUDE_RATE_LIMITS_PATH", str(state_dir / "claude_rate_limits.json"))
    res2 = probe_claude_local_usage(claude_dir=claude_dir, now="2026-12-07T08:00:00Z")
    assert res2 is not None and res2["window_5h_used_pct"] == 19.5


def test_all_eight_local_probes_and_telemetry_loop_heartbeat_integration(tmp_path):
    tz_utc8 = timezone(timedelta(hours=8))
    now_local = datetime(2026, 12, 7, 16, 0, 0, tzinfo=tz_utc8)  # 2026-12-07T08:00:00Z
    today_iso = "2026-12-07T06:30:00Z"
    yesterday_iso = "2026-12-06T10:00:00Z"  # 18:00+08:00 yesterday
    today_ms = int(datetime(2026, 12, 7, 6, 30, 0, tzinfo=timezone.utc).timestamp() * 1000)
    yesterday_ms = int(datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)

    # 1) Codex (codex_cli)
    codex_dir = tmp_path / "codex"
    (codex_dir / "sessions").mkdir(parents=True)
    (codex_dir / "sessions/rollout-1.jsonl").write_text(json.dumps({
        "timestamp": today_iso,
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"total_token_usage": {
                "input_tokens": 50000, "cached_input_tokens": 30000, "output_tokens": 10000, "total_tokens": 60000,
            }},
            "rate_limits": {
                "limit_id": "codex",
                "primary": {"used_percent": 25.0, "window_minutes": 300, "resets_at": "2026-12-07T11:00:00Z"},
                "secondary": {"used_percent": 40.0, "window_minutes": 10080, "resets_at": "2026-12-13T00:00:00Z"},
                "credits": {"has_credits": True, "unlimited": False, "balance": "88"},
                "plan_type": "pro",
            },
        },
    }) + "\n", encoding="utf-8")

    # 2) Antigravity
    ag_dir = tmp_path / "antigravity"
    ag_logs = ag_dir / "brain/conv-1/.system_generated/logs"
    ag_logs.mkdir(parents=True)
    (ag_logs / "transcript.jsonl").write_text("\n".join([
        json.dumps({"type": "PLANNER_RESPONSE", "created_at": yesterday_iso, "input_tokens": 9999, "cache_read_tokens": 0, "output_tokens": 111}),
        json.dumps({"type": "PLANNER_RESPONSE", "created_at": today_iso, "input_tokens": 2000, "cache_read_tokens": 18000, "output_tokens": 500}),
    ]) + "\n", encoding="utf-8")

    # 3) Claude Code (dedupes streaming chunks by message.id + merges statusLine cache)
    claude_dir = tmp_path / "claude"
    state_dir = tmp_path / "state"
    (claude_dir / "projects/proj-a").mkdir(parents=True)
    (claude_dir / "projects/proj-a/s1.jsonl").write_text("\n".join([
        json.dumps({
            "type": "assistant", "timestamp": today_iso,
            "message": {"id": "msg_stream_1", "role": "assistant", "usage": {
                "input_tokens": 300, "cache_creation_input_tokens": 200, "cache_read_input_tokens": 4500, "output_tokens": 50,
            }},
        }),
        json.dumps({
            "type": "assistant", "timestamp": today_iso,
            "message": {"id": "msg_stream_1", "role": "assistant", "usage": {
                "input_tokens": 300, "cache_creation_input_tokens": 200, "cache_read_input_tokens": 4500, "output_tokens": 400,
            }},
        }),
    ]) + "\n", encoding="utf-8")
    write_claude_rate_limits_cache(state_dir, {
        "rate_limits": {
            "five_hour": {"used_percentage": 33.0, "resets_at": "2026-12-07T10:00:00Z"},
            "seven_day": {"used_percentage": 52.0, "resets_at": "2026-12-11T00:00:00Z"},
        },
    }, now=today_iso)

    # 4) Kimi Code
    kimi_dir = tmp_path / "kimi"
    kimi_wire = kimi_dir / "sessions/ws1/sess1/agents/main/wire.jsonl"
    kimi_wire.parent.mkdir(parents=True)
    kimi_wire.write_text("\n".join([
        json.dumps({"type": "usage.record", "time": yesterday_ms, "usage": {"inputOther": 999, "inputCacheCreation": 0, "inputCacheRead": 0, "output": 99}}),
        json.dumps({"type": "usage.record", "time": today_ms, "usage": {"inputOther": 1200, "inputCacheCreation": 800, "inputCacheRead": 6000, "output": 900}}),
    ]) + "\n", encoding="utf-8")

    # 5) WorkBuddy (SQLite session_usage.credit_json)
    wb_dir = tmp_path / "workbuddy"
    wb_dir.mkdir()
    with sqlite3.connect(wb_dir / "workbuddy.db") as con:
        con.execute("CREATE TABLE session_usage (session_id TEXT, used INTEGER, size INTEGER, updated_at INTEGER, credit_json TEXT)")
        con.executemany("INSERT INTO session_usage VALUES (?,?,?,?,?)", [
            ("wb-old", 100, 1000, yesterday_ms, json.dumps({"r0": 99.0})),
            ("wb-1", 500, 2000, today_ms, json.dumps({"r1": 4.25, "r2": 8.5})),
        ])

    # 6) ZCode (SQLite db/db.sqlite model_usage)
    zcode_dir = tmp_path / "zcode"
    (zcode_dir / "db").mkdir(parents=True)
    with sqlite3.connect(zcode_dir / "db/db.sqlite") as con:
        con.execute(
            "CREATE TABLE model_usage (id TEXT PRIMARY KEY, time_created INTEGER, "
            "input_tokens INTEGER, cache_read_input_tokens INTEGER, output_tokens INTEGER)"
        )
        con.executemany("INSERT INTO model_usage VALUES (?,?,?,?,?)", [
            ("z-old", yesterday_ms, 5000, 0, 500),
            ("z-1", today_ms, 1500, 3500, 700),
        ])

    # 7) Qwen Code (projects/*/chats/*.jsonl usageMetadata)
    qwen_dir = tmp_path / "qwen"
    qwen_chats = qwen_dir / "projects/p1/chats"
    qwen_chats.mkdir(parents=True)
    (qwen_chats / "chat1.jsonl").write_text("\n".join([
        json.dumps({"uuid": "qw-m1", "timestamp": today_iso, "usageMetadata": {
            "promptTokenCount": 4000, "cachedContentTokenCount": 2500, "candidatesTokenCount": 600, "totalTokenCount": 4600,
        }}),
        json.dumps({"uuid": "qw-m1", "timestamp": today_iso, "usageMetadata": {
            "promptTokenCount": 4000, "cachedContentTokenCount": 2500, "candidatesTokenCount": 600, "totalTokenCount": 4600,
        }}),
    ]) + "\n", encoding="utf-8")

    # 8) Qoder (.qoder + .qoder-cn merged single source="qoder")
    qoder_intl = tmp_path / "qoder"
    qoder_cn = tmp_path / "qoder-cn"
    (qoder_intl / "projects/p1").mkdir(parents=True)
    (qoder_cn / "projects/p2").mkdir(parents=True)
    (qoder_intl / "projects/p1/s1.jsonl").write_text(json.dumps({
        "type": "assistant", "timestamp": today_iso,
        "message": {"id": "qd_1", "usage": {"input_tokens": 1000, "cache_read_input_tokens": 2000, "output_tokens": 300}},
    }) + "\n", encoding="utf-8")
    (qoder_cn / "projects/p2/s2.jsonl").write_text(json.dumps({
        "type": "assistant", "timestamp": today_iso,
        "message": {"id": "qd_2", "usage": {"input_tokens": 500, "cache_read_input_tokens": 1000, "output_tokens": 200}},
    }) + "\n", encoding="utf-8")

    summary = probe_all_local_usage(
        now=now_local, codex_dir=codex_dir, antigravity_dir=ag_dir, claude_dir=claude_dir,
        kimi_dir=kimi_dir, workbuddy_dir=wb_dir, zcode_dir=zcode_dir, qwen_dir=qwen_dir,
        qoder_dir=(qoder_intl, qoder_cn), state_dir=state_dir,
    )
    assert summary is not None
    assert summary["captured_at"] == "2026-12-07T08:00:00Z"
    by_src = {item["source"]: item for item in summary["sources"]}
    assert list(by_src.keys()) == [
        "codex_cli", "antigravity", "claude_code", "kimi_code",
        "workbuddy", "zcode", "qwen_code", "qoder",
    ]

    assert by_src["codex_cli"]["quota_kind"] == "rolling_windows"
    assert by_src["codex_cli"]["credits_remaining"] == 88 and by_src["codex_cli"]["plan_label"] == "Pro"
    assert by_src["antigravity"]["today_total_tokens"] == 20500 and by_src["antigravity"]["today_cached_input_tokens"] == 18000
    assert by_src["claude_code"]["quota_kind"] == "rolling_windows"
    assert by_src["claude_code"]["window_5h_used_pct"] == 33 and by_src["claude_code"]["today_total_tokens"] == 5400
    assert by_src["kimi_code"]["today_total_tokens"] == 8900 and by_src["kimi_code"]["today_input_tokens"] == 8000
    assert by_src["workbuddy"]["today_used_credits"] == 12.75 and by_src["workbuddy"]["credits_unit"] == "Credits"
    assert by_src["workbuddy"]["today_total_tokens"] is None
    assert by_src["zcode"]["today_total_tokens"] == 5700 and by_src["zcode"]["today_input_tokens"] == 5000
    assert by_src["qwen_code"]["today_total_tokens"] == 4600 and by_src["qwen_code"]["today_cached_input_tokens"] == 2500
    assert by_src["qoder"]["today_total_tokens"] == 5000 and by_src["qoder"]["today_cached_input_tokens"] == 3000

    # Validate full wire event & snapshot through schema and Reducer
    hb = _hb_event(10, summary)
    validate_event(hb)
    EVENT_VALIDATOR.validate(hb)
    r = Reducer(authority_id="auth-8agents")
    r.apply_event(hb)
    snap = r.build_snapshot("2026-12-07T08:00:10Z")
    SNAPSHOT_VALIDATOR.validate(snap)

    # Inactive directories return None (no empty shells reported)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert probe_antigravity_local_usage(antigravity_dir=empty, now=now_local) is None
    assert probe_claude_local_usage(claude_dir=empty, state_dir=empty, now=now_local) is None
    assert probe_kimi_local_usage(kimi_dir=empty, now=now_local) is None
    assert probe_workbuddy_local_usage(workbuddy_dir=empty, now=now_local) is None
    assert probe_zcode_local_usage(zcode_dir=empty, now=now_local) is None
    assert probe_qwen_local_usage(qwen_dir=empty, now=now_local) is None
    assert probe_qoder_local_usage(qoder_dir=empty, now=now_local) is None
    assert probe_all_local_usage(
        now=now_local, codex_dir=empty, antigravity_dir=empty, claude_dir=empty,
        kimi_dir=empty, workbuddy_dir=empty, codebuddy_dir=empty, zcode_dir=empty, qwen_dir=empty,
        qoder_dir=empty, state_dir=empty,
    ) is None

    # TelemetryLoop default probe wiring reports active multi-agent usage on heartbeat
    os.utime(ag_logs / "transcript.jsonl", None)
    loop = TelemetryLoop(
        enable_default_probes=True,
        codex_dir=empty, antigravity_dir=empty, claude_dir=claude_dir,
        kimi_dir=empty, workbuddy_dir=empty, codebuddy_dir=empty, zcode_dir=empty,
        qwen_dir=empty, qoder_dir=empty, state_dir=state_dir,
    )
    hb_payload = loop.heartbeat_payload(100.0)
    assert hb_payload["status"] == "alive"
    assert [s["source"] for s in hb_payload["usage_summary"]["sources"]] == ["claude_code"]


def test_sender_two_stage_422_usage_downgrade_preserves_v1_nine_fields_before_full_strip():
    v10_validator = _v10_schema_without_usage_extensions()
    usage_with_ext = {
        "captured_at": "2026-12-07T08:00:00Z",
        "sources": [{
            "source": "codex_cli",
            "window_5h_used_pct": 20.0, "window_5h_reset_at": "2026-12-07T12:00:00Z",
            "window_7d_used_pct": 45.0, "window_7d_reset_at": "2026-12-13T00:00:00Z",
            "today_total_tokens": 50000, "today_input_tokens": 40000,
            "today_output_tokens": 10000, "today_cached_input_tokens": 25000,
            "quota_kind": "rolling_windows", "quota_state": "fresh",
            "source_updated_at": "2026-12-07T07:58:00Z",
            "plan_label": "Pro", "credits_remaining": 100, "credits_unit": "Credits",
        }],
    }

    # Case 1: Older V1.0 Relay rejects new UsageSourceSummary keys (422), accepts stripped 9-field usage_summary (200)
    posted_stage1: list[list[dict]] = []

    def relay_v10(body: dict) -> int:
        events = body["events"]
        posted_stage1.append(events)
        return 200 if all(v10_validator.is_valid(ev) for ev in events) else 422

    with Outbox(":memory:") as q1:
        ident = Redactor().independent("claude_code", "cl-s1", None)
        q1.observe_hook({**ident, "activity": "thinking"}, "turn.started")
        sender1 = Sender(q1, relay_v10, usage_probe=lambda: usage_with_ext)
        assert sender1.tick() is True
        assert len(posted_stage1) == 2
        hb_first = next(e for e in posted_stage1[0] if e["event_type"] == "collector.heartbeat")
        hb_second = next(e for e in posted_stage1[1] if e["event_type"] == "collector.heartbeat")
        run_second = next(e for e in posted_stage1[1] if e["event_type"] == "turn.started")
        assert "quota_kind" in hb_first["payload"]["usage_summary"]["sources"][0]
        assert set(hb_second["payload"]["usage_summary"]["sources"][0].keys()) == set(USAGE_SOURCE_V1_FIELDS)
        assert hb_second["payload"]["usage_summary"]["sources"][0]["window_5h_used_pct"] == 20.0
        # Live telemetry on RunPayload is preserved when only usage extensions needed stripping!
        assert run_second["payload"]["source"] == "claude_code" and run_second["payload"]["activity"] == "thinking"

    # Case 2: Even older pre-usage Relay rejects both Stage 0 and Stage 1 (422, 422), succeeds on Stage 2 (200)
    posted_stage2: list[list[dict]] = []
    statuses = iter([422, 422, 200])

    def relay_v096(body: dict) -> int:
        posted_stage2.append(body["events"])
        return next(statuses)

    with Outbox(":memory:") as q2:
        sender2 = Sender(q2, relay_v096, usage_probe=lambda: usage_with_ext)
        assert sender2.tick() is True
        assert len(posted_stage2) == 3
        assert "quota_kind" in posted_stage2[0][0]["payload"]["usage_summary"]["sources"][0]
        assert "usage_summary" in posted_stage2[1][0]["payload"]
        assert "quota_kind" not in posted_stage2[1][0]["payload"]["usage_summary"]["sources"][0]
        assert "usage_summary" not in posted_stage2[2][0]["payload"]
