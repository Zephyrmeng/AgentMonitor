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

from collector.claude_statusline_bridge import normalize_pct, parse_timestamp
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
    # Legacy unsplit single Gemini bucket collapses to id="gemini"; explicit split window keeps "gemini_7d" (V136-R1-07)
    legacy_single = normalize_antigravity_buckets([
        {"bucket_id": "gemini-pro", "bucket_label": "Gemini Pro", "window_kind": "5h", "used_pct": 10},
    ])
    assert legacy_single[0]["bucket_id"] == "gemini" and legacy_single[0]["bucket_label"] == "Gemini"
    assert legacy_single[0]["is_primary_bucket"] is True

    split_single = normalize_antigravity_buckets([
        {"bucket_id": "gemini_7d", "bucket_label": "Gemini · 7d", "window_kind": "7d", "used_pct": 0},
    ])
    assert split_single[0]["bucket_id"] == "gemini_7d" and split_single[0]["bucket_label"] == "Gemini · 7d"
    assert split_single[0]["is_primary_bucket"] is True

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


def test_astra_r1_quota_edge_cases_dedup_bounds_overflow_window_and_auth(monkeypatch):
    # V136-R1-07: Gemini 5h unavailable leaves explicit gemini_7d intact with used_pct=0
    partial_gem = {
        "groups": [{
            "name": "Gemini",
            "buckets": [
                {"id": "g7", "name": "Weekly Limit Remaining", "window": "7d", "remaining_fraction": 1.0},
                {"id": "g5", "name": "Five Hour Limit Remaining", "window": "5h"},
            ],
        }],
    }
    parsed_partial = parse_antigravity_cli_usage_output(json.dumps(partial_gem), now=NOW_DT)
    assert parsed_partial is not None
    assert parsed_partial["buckets"] == [{
        "bucket_id": "gemini_7d", "bucket_label": "Gemini · 7d", "window_kind": "7d",
        "is_primary_bucket": True, "used_pct": 0, "reset_at": None,
    }]

    # V136-R1-09: 96-char long duplicate bucket_ids never collide after [:96] truncation
    long_id = "pool_" + ("a" * 91)
    assert len(long_id) == 96
    deduped = normalize_antigravity_buckets([
        {"bucket_id": long_id, "bucket_label": "Custom A", "window_kind": "7d", "used_pct": 10},
        {"bucket_id": long_id, "bucket_label": "Custom B", "window_kind": "5h", "used_pct": 20},
        {"bucket_id": long_id, "bucket_label": "Custom C", "window_kind": "daily", "used_pct": 30},
    ])
    ids = [b["bucket_id"] for b in deduped]
    assert len(set(ids)) == 3 and all(len(i) <= 96 for i in ids)

    # V136-R1-10: Out-of-range remaining_fraction (1.00001 / -0.01 / 10**400) rejected before rounding
    bad_json = {
        "groups": [{
            "name": "Gemini",
            "buckets": [
                {"id": "over", "name": "Weekly", "window": "7d", "remaining_fraction": 1.00001},
                {"id": "neg", "name": "Five Hour", "window": "5h", "remaining_fraction": -0.00001},
                {"id": "huge", "name": "Daily", "window": "daily", "remaining_fraction": 10**400},
                {"id": "ok", "name": "Monthly", "window": "monthly", "remaining_fraction": 0.75},
            ],
        }],
    }
    res_bounds = parse_antigravity_cli_usage_output(json.dumps(bad_json), now=NOW_DT)
    assert res_bounds is not None
    assert [(b["bucket_id"], b["used_pct"]) for b in res_bounds["buckets"]] == [("gemini_monthly", 25)]

    # V136-R1-10 & R1-11: TSV anchored %, plain-text disabled/unavailable filter, huge reset days, and "Weekly ... resets in 5h"
    tricky_text = "\n".join([
        "Gemini\tWeekly Limit\t-100%\t2026-12-18T06:00:00Z",
        "Gemini\tFive Hour Limit\t1100%\t2026-12-13T07:30:00Z",
        "Disabled Model: 50% remaining (disabled)",
        "Unavailable Model: 40% remaining unavailable",
        "Weekly Limit Remaining: 80% remaining resets in 5h",
        "Daily Limit Remaining: 60% remaining resets in 999999999999d",
    ])
    res_tricky = parse_antigravity_cli_usage_output(tricky_text, now=NOW_DT)
    assert res_tricky is not None
    assert [(b["window_kind"], b["used_pct"], b["reset_at"]) for b in res_tricky["buckets"]] == [
        ("7d", 20, "2026-12-13T08:00:00Z"),
        ("daily", 40, None),
    ]

    # V136-R1-14: Short "auth error" / "auth failed" does not retry fallback command
    calls: list[list[str]] = []
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: (calls.append(cmd), subprocess.CompletedProcess(cmd, 1, "", "CLI auth error: token missing"))[1],
    )
    rc, _, err = default_agy_cli_runner("/opt/homebrew/bin/agy", timeout=4.0)
    assert rc == 1 and "auth error" in err and len(calls) == 1


def test_astra_r2_plain_text_inline_pool_sibling_window_reset_and_overflow_bounds():
    # V136-R2-06(a): Plain text "Gemini 7d: 18% remaining" keeps explicit split identity ("gemini_7d", "Gemini · 7d")
    res_inline = parse_antigravity_cli_usage_output("Gemini 7d: 18% remaining", now=NOW_DT)
    assert res_inline is not None
    assert res_inline["buckets"] == [{
        "bucket_id": "gemini_7d", "bucket_label": "Gemini · 7d", "window_kind": "7d",
        "is_primary_bucket": True, "used_pct": 82, "reset_at": None,
    }]

    # V136-R2-06(b): Sibling Claude 5h expiration sets quota_state="window_reset" without killing full 0% gemini_7d
    sibling_expired_json = {
        "groups": [
            {
                "name": "Gemini",
                "buckets": [{"id": "g7", "name": "Weekly", "window": "7d", "remaining_fraction": 1.0}],
            },
            {
                "name": "Claude",
                "buckets": [
                    {"id": "c5", "name": "Five Hour", "window": "5h", "remaining_fraction": 0.4,
                     "reset_time": "2026-12-13T02:00:00Z"},  # Already expired before NOW_DT (03:00Z)
                ],
            },
        ],
    }
    parsed_sib = parse_antigravity_cli_usage_output(json.dumps(sibling_expired_json), now=NOW_DT)
    assert parsed_sib is not None and parsed_sib["quota_state"] == "window_reset"
    board_items = {i["brand_id"]: i for i in project_quota_items({"captured_at": NOW_ISO, "sources": {"antigravity": parsed_sib}}, now=NOW_DT)}
    assert board_items["antigravity"]["display_value"] == "Claude 5小时 待刷新 · Gemini 7天 剩 100%"

    # V136-R2-07: Huge integers in direct JSON used_pct / reset_at, parse_timestamp, normalize_pct, and TSV 100.00001%
    assert parse_timestamp(10**400) is None
    assert normalize_pct(10**400) is None
    huge_direct = {
        "buckets": [
            {"id": "b1", "name": "Gemini 7d", "window": "7d", "used_pct": 10**400},
            {"id": "b2", "name": "Gemini 5h", "window": "5h", "used_pct": 100.00001},
            {"id": "b3", "name": "Claude 7d", "window": "7d", "used_pct": 12, "reset_at": 10**400},
        ],
    }
    parsed_huge = parse_antigravity_cli_usage_output(json.dumps(huge_direct), now=NOW_DT)
    assert parsed_huge is not None
    assert [(b["bucket_id"], b["used_pct"], b["reset_at"]) for b in parsed_huge["buckets"]] == [("b3", 12, None)]

    tsv_over = "Gemini\tWeekly Limit\t100.00001%\t2026-12-18T06:00:00Z\nGemini\tFive Hour\t95%\t2026-12-13T07:00:00Z"
    parsed_tsv_over = parse_antigravity_cli_usage_output(tsv_over, now=NOW_DT)
    assert parsed_tsv_over is not None
    assert [(b["bucket_id"], b["used_pct"]) for b in parsed_tsv_over["buckets"]] == [("gemini_5h", 5)]


def test_real_agy_usage_json_command_data_wrapper_and_response_tsv_fallback():
    """Real `agy usage --json` nests groups under `command.data.groups` and includes TSV in `response`."""
    real_wrapper = {
        "conversation_id": "",
        "status": "SUCCESS",
        "response": (
            "Gemini Models\tWeekly Limit Remaining\t82%\t2026-12-20T01:16:32Z\n"
            "Gemini Models\tFive Hour Limit Remaining\t97%\t2026-12-13T12:38:06Z\n"
            "Claude and GPT models\tWeekly Limit Remaining\t85%\t2026-12-19T19:08:46Z\n"
            "Claude and GPT models\tFive Hour Limit Remaining\t100%\t\n"
        ),
        "duration_seconds": 0,
        "num_turns": 0,
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "window": "weekly",
                             "remaining_fraction": 0.8208, "reset_time": "2026-12-20T01:16:32Z"},
                            {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "window": "5h",
                             "remaining_fraction": 0.9712, "reset_time": "2026-12-13T12:38:06Z"},
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {"id": "3p-weekly", "name": "Weekly Limit Remaining", "window": "weekly",
                             "remaining_fraction": 0.8537, "reset_time": "2026-12-19T19:08:46Z"},
                            {"id": "3p-5h", "name": "Five Hour Limit Remaining", "window": "5h",
                             "remaining_fraction": 1},
                        ],
                    },
                ],
            },
        },
    }
    parsed = parse_antigravity_cli_usage_output(json.dumps(real_wrapper), now=NOW_DT)
    assert parsed is not None
    assert parsed["quota_state"] == "fresh"
    assert [(b["bucket_id"], b["bucket_label"], b["window_kind"], b["used_pct"], b["reset_at"]) for b in parsed["buckets"]] == [
        ("gemini_models_7d", "Gemini Models · 7d", "7d", 17.92, "2026-12-20T01:16:32Z"),
        ("gemini_models_5h", "Gemini Models · 5h", "5h", 2.88, "2026-12-13T12:38:06Z"),
        ("claude_and_gpt_models_7d", "Claude and GPT models · 7d", "7d", 14.63, "2026-12-19T19:08:46Z"),
        ("claude_and_gpt_models_5h", "Claude and GPT models · 5h", "5h", 0, None),
    ]

    # When command.data omits groups, fall back cleanly to decoding the TSV string inside `response`.
    response_only = {"conversation_id": "", "status": "SUCCESS", "response": real_wrapper["response"], "command": {"name": "usage", "data": {}}}
    parsed_fb = parse_antigravity_cli_usage_output(json.dumps(response_only), now=NOW_DT)
    assert parsed_fb is not None
    assert parsed_fb["quota_state"] == "fresh"
    assert [(b["bucket_id"], b["window_kind"], b["used_pct"]) for b in parsed_fb["buckets"]] == [
        ("gemini_models_7d", "7d", 18),
        ("gemini_models_5h", "5h", 3),
        ("claude_and_gpt_models_7d", "7d", 15),
        ("claude_and_gpt_models_5h", "5h", 0),
    ]
