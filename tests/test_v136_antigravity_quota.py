"""Unit tests for Antigravity dual-pool quota JSON/TSV parsing, CLI fallback, and desktop board labels."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

from jsonschema import Draft202012Validator
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.telemetry_loop import TelemetryLoop
from collector.usage_online_parsers import parse_antigravity_cli_usage_output
from collector.usage_online_probes import default_agy_cli_runner, probe_antigravity_online_quota
from collector.usage_probe_common import normalize_antigravity_buckets
from desktop_runtime._status_board_quota import project_quota_items
from shared.protocol import Reducer, validate_event

SCHEMA = json.loads((ROOT / "shared/protocol/schema.json").read_text(encoding="utf-8"))
EVENT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorEvent"})
SNAPSHOT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorSnapshot"})
NOW_ISO = "2026-12-13T03:00:00Z"
NOW_DT = datetime(2026, 12, 13, 3, 0, 0, tzinfo=timezone.utc)


def test_parse_agy_usage_json_groups_skips_unavailable_and_disabled_and_validates_schema():
    payload = {
        "plan_name": "Google AI Ultra",
        "remaining_credits": 880,
        "groups": [
            {
                "name": "Claude",
                "buckets": [
                    {"id": "c5", "name": "Five Hour Limit Remaining", "window": "5h", "remaining_fraction": 1.0},
                    {"id": "c7", "name": "Weekly Limit Remaining", "window": "7d", "remaining_fraction": 0.85,
                     "reset_time": "2026-12-18T06:00:00Z"},
                    {"id": "c_unavail", "name": "Five Hour Limit Remaining", "window": "5h"},
                    {"id": "c_dis", "name": "Disabled Pool", "window": "7d", "remaining_fraction": 0.5, "disabled": True},
                ],
            },
            {
                "name": "Gemini",
                "buckets": [
                    {"id": "g5", "name": "Five Hour Limit Remaining", "window": "5h", "remaining_fraction": 0.93,
                     "reset_time": "2026-12-13T07:30:00Z"},
                    {"id": "g7", "name": "Weekly Limit Remaining", "window": "7d", "remaining_fraction": 0.97,
                     "reset_time": "2026-12-18T06:00:00Z"},
                ],
            },
        ],
    }
    parsed = parse_antigravity_cli_usage_output(json.dumps(payload), now=NOW_DT)
    assert parsed is not None
    assert parsed["quota_kind"] == "multi_bucket"
    assert parsed["quota_state"] == "fresh"
    assert parsed["plan_label"] == "Google AI Ultra"
    assert parsed["credits_remaining"] == 880

    buckets = parsed["buckets"]
    assert [(b["bucket_id"], b["bucket_label"], b["window_kind"], b["used_pct"], b["is_primary_bucket"])
            for b in buckets] == [
        ("gemini_7d", "Gemini · 7d", "7d", 3, True),
        ("gemini_5h", "Gemini · 5h", "5h", 7, False),
        ("claude_7d", "Claude · 7d", "7d", 15, False),
        ("claude_5h", "Claude · 5h", "5h", 0, False),
    ]
    assert buckets[0]["reset_at"] == "2026-12-18T06:00:00Z"
    assert buckets[1]["reset_at"] == "2026-12-13T07:30:00Z"
    assert buckets[2]["reset_at"] == "2026-12-18T06:00:00Z"
    assert buckets[3]["reset_at"] is None

    # End-to-end wire schema validation
    loop = TelemetryLoop(usage_probe=lambda: {"captured_at": NOW_ISO, "sources": [{"source": "antigravity", **parsed}]})
    hb = loop.heartbeat_payload(10.0)
    ev = {
        "protocol_version": 1, "event_id": "ag-json-1", "producer_id": "mac", "producer_epoch": "e1",
        "seq": 1, "observed_at": NOW_ISO, "event_type": "collector.heartbeat", "payload": hb,
    }
    validate_event(ev)
    EVENT_VALIDATOR.validate(ev)
    reducer = Reducer(authority_id="auth-ag")
    reducer.apply_event(ev)
    SNAPSHOT_VALIDATOR.validate(reducer.build_snapshot(NOW_ISO))


def test_parse_agy_four_col_tsv_and_multiline_fallback_preserves_pools_and_reset_times():
    tsv = "\n".join([
        "Claude\tWeekly Limit Remaining\t85%\t2026-12-18T06:00:00Z",
        "Claude\tFive Hour Limit Remaining\tquota info unavailable\t",
        "Gemini\tWeekly Limit Remaining\t97%\t2026-12-18T06:00:00Z",
        "Gemini\tFive Hour Limit Remaining\t93%\t2026-12-13T07:30:00Z",
    ])
    res = parse_antigravity_cli_usage_output(tsv, now=NOW_DT)
    assert res is not None
    assert [(b["bucket_id"], b["window_kind"], b["used_pct"], b["reset_at"]) for b in res["buckets"]] == [
        ("gemini_7d", "7d", 3, "2026-12-18T06:00:00Z"),
        ("gemini_5h", "5h", 7, "2026-12-13T07:30:00Z"),
        ("claude_7d", "7d", 15, "2026-12-18T06:00:00Z"),
    ]

    grouped_text = "\n".join([
        "Gemini",
        "Weekly Limit Remaining: 97% remaining 2026-12-18T06:00:00Z",
        "Five Hour Limit Remaining: 93% remaining 2026-12-13T07:30:00Z",
    ])
    res_txt = parse_antigravity_cli_usage_output(grouped_text, now=NOW_DT)
    assert res_txt is not None
    assert [(b["bucket_id"], b["window_kind"], b["used_pct"]) for b in res_txt["buckets"]] == [
        ("gemini_7d", "7d", 3),
        ("gemini_5h", "5h", 7),
    ]


def test_default_agy_cli_runner_prefers_usage_json_and_falls_back_unless_auth_error(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[1:] == ["usage", "--json"]:
            if calls[0] == cmd and mode == "json_ok":
                return subprocess.CompletedProcess(cmd, 0, '{"groups":[]}', "")
            if mode == "auth_fail":
                return subprocess.CompletedProcess(cmd, 1, "", "Error: login required")
            return subprocess.CompletedProcess(cmd, 2, "", "unknown command: usage")
        return subprocess.CompletedProcess(cmd, 0, "Gemini\tWeekly Limit Remaining\t97%\t2026-12-18T06:00:00Z", "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    mode = "json_ok"
    rc, out, _ = default_agy_cli_runner("/opt/homebrew/bin/agy", timeout=4.0)
    assert rc == 0 and out == '{"groups":[]}' and calls == [["/opt/homebrew/bin/agy", "usage", "--json"]]

    calls.clear()
    mode = "fallback"
    rc, out, _ = default_agy_cli_runner("/opt/homebrew/bin/agy", timeout=4.0)
    assert rc == 0 and "Gemini\tWeekly" in out
    assert calls == [["/opt/homebrew/bin/agy", "usage", "--json"], ["/opt/homebrew/bin/agy", "-p", "/usage"]]

    calls.clear()
    mode = "auth_fail"
    rc, _, err = default_agy_cli_runner("/opt/homebrew/bin/agy", timeout=4.0)
    assert rc == 1 and "login required" in err
    assert calls == [["/opt/homebrew/bin/agy", "usage", "--json"]]


def test_normalize_antigravity_buckets_and_desktop_quota_labels_and_thresholds():
    # Single Gemini bucket keeps legacy id="gemini", multi-window keeps distinct IDs
    single = normalize_antigravity_buckets([
        {"bucket_id": "gemini_5h", "bucket_label": "Gemini · 5h", "window_kind": "5h", "used_pct": 10},
    ])
    assert single[0]["bucket_id"] == "gemini" and single[0]["bucket_label"] == "Gemini"

    # Desktop short Chinese labels + 25%/10% threshold alignment
    summary = {
        "captured_at": NOW_ISO,
        "sources": {
            "antigravity": {
                "quota_kind": "multi_bucket",
                "quota_state": "fresh",
                "source_updated_at": NOW_ISO,
                "buckets": [
                    {"bucket_id": "gemini_7d", "bucket_label": "Gemini · 7d", "window_kind": "7d",
                     "used_pct": 3, "reset_at": "2026-12-18T06:00:00Z"},
                    {"bucket_id": "claude_7d", "bucket_label": "Claude · 7d", "window_kind": "7d",
                     "used_pct": 76, "reset_at": "2026-12-18T06:00:00Z"},  # 24% remaining -> <=25% low!
                ],
            },
            "codex_cli": {
                "quota_kind": "rolling_windows",
                "quota_state": "fresh",
                "source_updated_at": NOW_ISO,
                "window_5h_used_pct": 74.0,  # 26% remaining -> not low!
            },
        },
    }
    items = {item["brand_id"]: item for item in project_quota_items(summary, now=NOW_DT)}
    assert items["antigravity"]["display_value"] == "Claude 7天 剩 24%"
    assert items["antigravity"]["is_low"] is True and items["antigravity"]["is_alert"] is True
    assert items["codex"]["is_low"] is False and items["codex"]["is_alert"] is False

    # Legacy un-pooled Antigravity buckets disambiguate cleanly as 配额池 A / 配额池 B
    legacy = {
        "captured_at": NOW_ISO,
        "sources": {
            "antigravity": {
                "quota_kind": "multi_bucket",
                "quota_state": "fresh",
                "source_updated_at": NOW_ISO,
                "buckets": [
                    {"bucket_id": "weekly", "bucket_label": "Weekly Limit Remaining", "window_kind": "7d", "used_pct": 3},
                    {"bucket_id": "five", "bucket_label": "Five Hour Limit Remaining", "window_kind": "rolling", "used_pct": 7},
                    {"bucket_id": "weekly_2", "bucket_label": "Weekly Limit Remaining", "window_kind": "7d", "used_pct": 15},
                    {"bucket_id": "five_2", "bucket_label": "Five Hour Limit Remaining", "window_kind": "rolling", "used_pct": 0},
                ],
            },
        },
    }
    legacy_item = {i["brand_id"]: i for i in project_quota_items(legacy, now=NOW_DT)}["antigravity"]
    assert legacy_item["display_value"] == "配额池 B 7天 剩 85%"
