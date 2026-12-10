"""Unit tests for read-only local Codex token and quota window probe."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from collector import usage_probe
from collector.usage_probe import probe_codex_usage
from shared.protocol import validate_event

UTC_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z$")
EXPECTED_SOURCE_KEYS = {
    "source",
    "window_5h_used_pct",
    "window_5h_reset_at",
    "window_7d_used_pct",
    "window_7d_reset_at",
    "today_total_tokens",
    "today_input_tokens",
    "today_output_tokens",
    "today_cached_input_tokens",
    "quota_kind",
    "quota_state",
    "source_updated_at",
}


def _token_event(ts: str, *, total=None, last=None, rate_limits=None) -> str:
    payload: dict = {"type": "token_count"}
    if total is not None or last is not None:
        info = {}
        if total is not None:
            info["total_token_usage"] = total
        if last is not None:
            info["last_token_usage"] = last
        payload["info"] = info
    if rate_limits is not None:
        payload["rate_limits"] = rate_limits
    return json.dumps({"timestamp": ts, "type": "event_msg", "payload": payload})


def _usage(inp: int, cached: int, out: int, total: int | None = None) -> dict:
    return {
        "input_tokens": inp,
        "cached_input_tokens": cached,
        "output_tokens": out,
        "total_tokens": (inp + out) if total is None else total,
    }


def test_probe_codex_usage_returns_none_when_missing_or_empty(tmp_path):
    assert probe_codex_usage(codex_dir=tmp_path / "does-not-exist") is None
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "empty.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "sessions" / "other.jsonl").write_text(
        json.dumps({"timestamp": "2026-12-05T10:00:00Z", "type": "session_meta", "payload": {"id": "s1"}}) + "\n",
        encoding="utf-8",
    )
    assert probe_codex_usage(codex_dir=tmp_path, now="2026-12-05T15:00:00Z") is None
    assert probe_codex_usage(codex_dir=tmp_path, tail_bytes=0) is None
    assert probe_codex_usage(codex_dir=tmp_path, time_budget=0) is None
    assert probe_codex_usage(codex_dir=tmp_path, time_budget=float("nan")) is None


def test_probe_codex_usage_deduplicates_increments_across_midnight_and_sessions(tmp_path):
    sdir = tmp_path / "sessions" / "2026" / "12" / "05"
    adir = tmp_path / "archived_sessions"
    sdir.mkdir(parents=True)
    adir.mkdir(parents=True)

    reset_5h = int(datetime(2026, 12, 5, 19, 30, 0, tzinfo=timezone.utc).timestamp())
    reset_7d = int(datetime(2026, 12, 11, 8, 0, 0, tzinfo=timezone.utc).timestamp())

    # Session 1 crosses midnight and emits duplicate consecutive total_token_usage lines.
    f1 = sdir / "rollout-2026-12-04T23-50-00-11111111-1111-1111-1111-111111111111.jsonl"
    f1.write_text(
        "\n".join([
            _token_event("2026-12-04T23:50:00Z", total=_usage(1000, 500, 100, 1100)),
            _token_event("2026-12-05T00:05:00Z", total=_usage(1300, 700, 150, 1450)),
            _token_event("2026-12-05T00:06:00Z", total=_usage(1300, 700, 150, 1450)),  # exact duplicate
            _token_event(
                "2026-12-05T00:15:00Z",
                total=_usage(1500, 800, 200, 1700),
                rate_limits={
                    "limit_id": "codex",
                    "primary": {"used_percent": 32.5, "window_minutes": 300, "resets_at": reset_5h},
                    "secondary": {"used_percent": 56.0, "window_minutes": 10080, "resets_at": reset_7d},
                },
            ),
            "not-valid-json-line",
        ]) + "\n",
        encoding="utf-8",
    )

    # Duplicate copy of Session 1 in archived_sessions (older mtime) must not double count.
    f1_dup = adir / "rollout-2026-12-04T23-50-00-11111111-1111-1111-1111-111111111111.jsonl"
    f1_dup.write_text(f1.read_text(encoding="utf-8"), encoding="utf-8")
    os.utime(f1_dup, (1700000000, 1700000000))

    # Session 2 in archived_sessions today adds 400 input, 100 cached, 50 output, 450 total.
    # Also contains a non-primary limit_id with a newer timestamp that should not override limit_id="codex".
    f2 = adir / "rollout-2026-12-05T11-00-00-22222222-2222-2222-2222-222222222222.jsonl"
    f2.write_text(
        "\n".join([
            _token_event(
                "2026-12-05T11:10:00Z",
                total=_usage(400, 100, 50, 450),
                rate_limits={
                    "limit_id": "codex_other_model",
                    "primary": {"used_percent": 99.0, "window_minutes": 300, "resets_at": reset_5h + 3600},
                },
            ),
        ]) + "\n",
        encoding="utf-8",
    )

    now = datetime(2026, 12, 5, 15, 0, 0, tzinfo=timezone.utc)
    result = probe_codex_usage(codex_dir=tmp_path, now=now)
    assert result is not None
    assert set(result.keys()) == {"captured_at", "sources"}
    assert UTC_RE.fullmatch(result["captured_at"])
    assert result["captured_at"] == "2026-12-05T15:00:00Z"
    assert len(result["sources"]) == 1

    src = result["sources"][0]
    assert set(src.keys()) == EXPECTED_SOURCE_KEYS
    assert src["source"] == "codex_cli"
    assert src["window_5h_used_pct"] == 32.5
    assert src["window_5h_reset_at"] == "2026-12-05T19:30:00Z"
    assert src["window_7d_used_pct"] == 56
    assert src["window_7d_reset_at"] == "2026-12-11T08:00:00Z"
    # Session 1 today delta: input=500, cached=300, output=100, total=600
    # Session 2 today delta: input=400, cached=100, output=50, total=450
    assert src["today_input_tokens"] == 900
    assert src["today_cached_input_tokens"] == 400
    assert src["today_output_tokens"] == 150
    assert src["today_total_tokens"] == 1050


def test_probe_codex_usage_maps_weekly_primary_and_default_slots(tmp_path):
    sdir = tmp_path / "sessions"
    sdir.mkdir()
    reset_7d = int(datetime(2026, 12, 10, 6, 18, 18, tzinfo=timezone.utc).timestamp())

    # Real Codex prolite shape: primary has window_minutes=10080 (7d) and secondary=None.
    f1 = sdir / "rollout-prolite.jsonl"
    f1.write_text(
        _token_event(
            "2026-12-05T14:30:00Z",
            rate_limits={
                "limit_id": "codex",
                "primary": {"used_percent": 56.0, "window_minutes": 10080, "resets_at": reset_7d},
                "secondary": None,
            },
        ) + "\n",
        encoding="utf-8",
    )
    res = probe_codex_usage(codex_dir=tmp_path, now="2026-12-05T15:00:00Z")
    assert res is not None
    src = res["sources"][0]
    assert src["window_5h_used_pct"] is None
    assert src["window_5h_reset_at"] is None
    assert src["window_7d_used_pct"] == 56
    assert src["window_7d_reset_at"] == "2026-12-10T06:18:18Z"
    assert src["today_total_tokens"] is None
    assert src["today_input_tokens"] is None
    assert src["today_output_tokens"] is None
    assert src["today_cached_input_tokens"] is None

    # Without window_minutes, primary defaults to 5h and secondary defaults to 7d.
    f1.write_text(
        _token_event(
            "2026-12-05T14:35:00Z",
            rate_limits={
                "primary": {"used_percent": 18, "resets_at": "2026-12-05T18:00:00Z"},
                "secondary": {"used_percent": 41.25, "resets_at": "2026-12-12T00:00:00Z"},
            },
        ) + "\n",
        encoding="utf-8",
    )
    res2 = probe_codex_usage(codex_dir=tmp_path, now="2026-12-05T15:00:00Z")
    assert res2 is not None
    src2 = res2["sources"][0]
    assert src2["window_5h_used_pct"] == 18
    assert src2["window_5h_reset_at"] == "2026-12-05T18:00:00Z"
    assert src2["window_7d_used_pct"] == 41.25
    assert src2["window_7d_reset_at"] == "2026-12-12T00:00:00Z"


def test_probe_codex_usage_rejects_symlinks(tmp_path):
    outside = tmp_path / "outside.jsonl"
    outside.write_text(
        _token_event("2026-12-05T12:00:00Z", total=_usage(500, 0, 100, 600)) + "\n",
        encoding="utf-8",
    )
    codex_dir = tmp_path / "codex"
    sessions = codex_dir / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "linked.jsonl").symlink_to(outside)

    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "real.jsonl").write_text(outside.read_text(encoding="utf-8"), encoding="utf-8")
    (sessions / "linked_dir").symlink_to(outside_dir)

    assert probe_codex_usage(codex_dir=codex_dir, now="2026-12-05T15:00:00Z") is None

    # Symlink root codex_dir is also refused.
    real_codex = tmp_path / "real_codex"
    (real_codex / "sessions").mkdir(parents=True)
    (real_codex / "sessions" / "a.jsonl").write_text(outside.read_text(encoding="utf-8"), encoding="utf-8")
    link_root = tmp_path / "link_codex"
    link_root.symlink_to(real_codex)
    assert probe_codex_usage(codex_dir=link_root, now="2026-12-05T15:00:00Z") is None


def test_probe_codex_usage_honors_tail_bytes_limit(tmp_path):
    sdir = tmp_path / "sessions"
    sdir.mkdir()
    big = sdir / "rollout-big.jsonl"
    head_event = _token_event("2026-12-05T09:00:00Z", total=_usage(90000, 0, 10000, 100000))
    padding = json.dumps({"type": "filler", "blob": "x" * 1000})
    tail_e1 = _token_event(
        "2026-12-05T14:00:00Z",
        total=_usage(90500, 100, 10100, 100600),
        last=_usage(500, 100, 100, 600),
    )
    tail_e2 = _token_event(
        "2026-12-05T14:10:00Z",
        total=_usage(90800, 200, 10150, 100950),
        last=_usage(300, 100, 50, 350),
    )
    big.write_text("\n".join([head_event, *[padding] * 20, tail_e1, tail_e2]) + "\n", encoding="utf-8")

    # tail_bytes=1024 only sees tail_e1 and tail_e2 (head_event is outside the tail window).
    res = probe_codex_usage(codex_dir=tmp_path, now="2026-12-05T15:00:00Z", tail_bytes=1024)
    assert res is None  # No bounded evidence of a complete daily total.


def test_probe_codex_usage_respects_time_budget(tmp_path, monkeypatch):
    sdir = tmp_path / "sessions"
    sdir.mkdir()
    for i in range(5):
        f = sdir / f"rollout-00000000-0000-0000-0000-00000000000{i}.jsonl"
        f.write_text(_token_event("2026-12-05T14:00:00Z", total=_usage(100, 0, 10, 110)) + "\n", encoding="utf-8")
        os.utime(f, (1700000000 + i, 1700000000 + i))

    clock = [0.0]
    monkeypatch.setattr(usage_probe.time, "monotonic", lambda: clock[0])

    reads = 0
    real_read = usage_probe._read_tail_lines

    def slow_read(path, base_resolved, tail_bytes):
        nonlocal reads
        reads += 1
        clock[0] += 0.10
        return real_read(path, base_resolved, tail_bytes)

    monkeypatch.setattr(usage_probe, "_read_tail_lines", slow_read)
    res = probe_codex_usage(codex_dir=tmp_path, now="2026-12-05T15:00:00Z", time_budget=0.15)
    assert reads == 2
    assert res is None  # Two of five files cannot establish a daily total.


def test_probe_codex_usage_last_only_and_invalid_percentages(tmp_path):
    sdir = tmp_path / "sessions"
    sdir.mkdir()
    f = sdir / "rollout-last-only.jsonl"
    f.write_text(
        "\n".join([
            _token_event("2026-12-05T10:00:00Z", last=_usage(120, 40, 30, 150)),
            _token_event("2026-12-05T10:00:00Z", last=_usage(120, 40, 30, 150)),  # duplicate
            _token_event(
                "2026-12-05T10:05:00Z",
                last=_usage(80, 10, 20, 100),
                rate_limits={
                    "primary": {"used_percent": -5, "resets_at": "bad-ts"},
                    "secondary": {"used_percent": 105.4, "resets_at": "2026-12-12T00:00:00Z"},
                },
            ),
        ]) + "\n",
        encoding="utf-8",
    )
    res = probe_codex_usage(codex_dir=tmp_path, now="2026-12-05T15:00:00Z")
    assert res is not None
    src = res["sources"][0]
    assert src["window_5h_used_pct"] is None
    assert src["window_5h_reset_at"] is None
    assert src["window_7d_used_pct"] == 100
    assert src["window_7d_reset_at"] == "2026-12-12T00:00:00Z"
    assert src["today_input_tokens"] == 200
    assert src["today_cached_input_tokens"] == 50
    assert src["today_output_tokens"] == 50
    assert src["today_total_tokens"] == 250


@pytest.mark.parametrize("frac", ["5", "12", "123", "1234", "12345", "123456", "123456789"])
def test_parse_datetime_supports_arbitrary_fractional_digits_for_py310(frac):
    dt = usage_probe._parse_datetime(f"2026-12-05T10:20:30.{frac}Z")
    assert dt is not None
    assert dt.microsecond == int(frac[:6].ljust(6, "0"))
    assert dt.utcoffset().total_seconds() == 0


def test_resolve_codex_home_and_sqlite_home_env_and_config(tmp_path, monkeypatch):
    codex_home = tmp_path / "custom-codex"
    sqlite_home = tmp_path / "custom-sqlite"
    cfg_sqlite = tmp_path / "cfg-sqlite"
    (codex_home / "sessions").mkdir(parents=True)
    (codex_home / "sessions" / "s1.jsonl").write_text(
        _token_event("2026-12-05T14:00:00Z", total=_usage(100, 20, 30, 130)) + "\n",
        encoding="utf-8",
    )
    (codex_home / "config.toml").write_text(f'sqlite_home = "{cfg_sqlite}"\n', encoding="utf-8")

    monkeypatch.delenv("AGENT_MONITOR_CODEX_DIR", raising=False)
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    assert usage_probe.resolve_codex_dir() == codex_home
    assert usage_probe.resolve_codex_sqlite_dir() == cfg_sqlite
    res = probe_codex_usage(now="2026-12-05T15:00:00Z")
    assert res is not None and res["sources"][0]["today_total_tokens"] == 130

    monkeypatch.setenv("CODEX_SQLITE_HOME", str(sqlite_home))
    assert usage_probe.resolve_codex_sqlite_dir() == sqlite_home

    monkeypatch.setenv("AGENT_MONITOR_CODEX_DIR", "")
    assert usage_probe.resolve_codex_dir() is None


def test_probe_codex_usage_retains_expired_windows_and_extracts_credits_and_plan(tmp_path):
    sdir = tmp_path / "sessions"
    sdir.mkdir()
    f = sdir / "rollout-expired-5h.jsonl"
    # Last night's snapshot: 5h reset at 04:00Z (already passed at 09:00Z), 7d resets next week.
    f.write_text(
        _token_event(
            "2026-12-06T23:10:00Z",
            total=_usage(2000, 500, 300, 2300),
            rate_limits={
                "limit_id": "codex",
                "primary": {"used_percent": 92.0, "window_minutes": 300, "resets_at": "2026-12-07T04:00:00Z"},
                "secondary": {"used_percent": 38.5, "window_minutes": 10080, "resets_at": "2026-12-12T00:00:00Z"},
                "credits": {"has_credits": True, "unlimited": False, "balance": "120.5"},
                "plan_type": "pro",
            },
        ) + "\n",
        encoding="utf-8",
    )

    res = probe_codex_usage(codex_dir=tmp_path, now="2026-12-07T09:00:00Z")
    assert res is not None
    src = res["sources"][0]
    assert src["source"] == "codex_cli"
    assert src["window_5h_used_pct"] == 92
    assert src["window_5h_reset_at"] == "2026-12-07T04:00:00Z"
    assert src["window_7d_used_pct"] == 38.5
    assert src["window_7d_reset_at"] == "2026-12-12T00:00:00Z"
    assert src["quota_kind"] == "rolling_windows"
    assert src["quota_state"] == "window_reset"
    assert src["source_updated_at"] == "2026-12-06T23:10:00Z"
    assert src["plan_label"] == "Pro"
    assert src["credits_remaining"] == 120.5
    assert src["credits_unit"] == "Credits"
    assert src["today_total_tokens"] is None

    # Exact boundary (reset_dt == now_dt) and both windows expired retain their original observations.
    res_both = probe_codex_usage(codex_dir=tmp_path, now="2026-12-12T00:00:00Z")
    assert res_both is not None
    src_both = res_both["sources"][0]
    assert src_both["window_5h_used_pct"] == 92 and src_both["window_5h_reset_at"] == "2026-12-07T04:00:00Z"
    assert src_both["window_7d_used_pct"] == 38.5 and src_both["window_7d_reset_at"] == "2026-12-12T00:00:00Z"
    assert src_both["quota_state"] == "window_reset"
    validate_event(dict(protocol_version=1, producer_id="mac", producer_epoch="epoch", event_id="expired", seq=1,
                        event_type="collector.heartbeat", observed_at=res_both["captured_at"],
                        payload={"status": "alive", "usage_summary": res_both}))


def test_probe_codex_usage_cuts_today_tokens_at_local_natural_midnight(tmp_path, monkeypatch):
    sdir = tmp_path / "sessions"
    sdir.mkdir()
    tz_utc8 = timezone(timedelta(hours=8))
    # Local day in UTC+8 for 2026-12-07 starts at 2026-12-06T16:00:00Z.
    f = sdir / "rollout-tz.jsonl"
    f.write_text(
        "\n".join([
            # 2026-12-06 23:30+08:00 (yesterday in UTC+8)
            _token_event("2026-12-06T15:30:00Z", total=_usage(1000, 200, 100, 1100)),
            # 2026-12-07 00:30+08:00 (today in UTC+8, though still Dec 06 in UTC!)
            _token_event("2026-12-06T16:30:00Z", total=_usage(1600, 500, 250, 1850)),
        ]) + "\n",
        encoding="utf-8",
    )
    os.utime(f, None)

    local_now = datetime(2026, 12, 7, 7, 15, 0, tzinfo=tz_utc8)
    monkeypatch.setattr(usage_probe, "_current_local_now", lambda: local_now)
    res = probe_codex_usage(codex_dir=tmp_path)
    assert res is not None
    assert res["captured_at"] == "2026-12-06T23:15:00Z"
    src = res["sources"][0]
    assert src["today_input_tokens"] == 600
    assert src["today_cached_input_tokens"] == 300
    assert src["today_output_tokens"] == 150
    assert src["today_total_tokens"] == 750


def test_truncated_codex_tail_with_midnight_baseline_reports_only_day_delta(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    prior = _token_event("2026-12-04T23:58:00Z", total=_usage(10000, 0, 0, 10000))
    today = _token_event("2026-12-05T01:00:00Z", total=_usage(10030, 0, 0, 10030))
    valid_tail = f"{prior}\n{today}\n"
    path = sessions / "rollout.jsonl"
    path.write_text("x" * 1000 + "\n" + valid_tail)
    summary = probe_codex_usage(codex_dir=tmp_path, now="2026-12-05T02:00:00Z", tail_bytes=len(valid_tail))
    assert summary["sources"][0]["today_total_tokens"] == 30

    # A cutoff through the prior record leaves only today's lifetime counter.
    assert probe_codex_usage(codex_dir=tmp_path, now="2026-12-05T02:00:00Z", tail_bytes=len(valid_tail)-1) is None
