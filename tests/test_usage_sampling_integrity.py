"""V1 regressions for quota expiry, bounded local sampling and source isolation."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import time
from zoneinfo import ZoneInfo

import pytest
from jsonschema import Draft202012Validator

from collector import usage_dsh_probe, usage_local_probes, usage_probe
from collector.telemetry_loop import TelemetryLoop
from collector.usage_online_cache import ONLINE_QUOTA_CACHE_FILENAME, load_online_quota_cache
from collector.usage_online_probes import OnlineQuotaCoordinator, merge_local_and_online_usage, parse_qoder_usage_info
from collector.usage_probe_common import base_source_summary
from desktop_runtime._status_board_quota import project_quota_items
from shared.protocol import Reducer, validate_event

UTC = timezone.utc
NOW = "2026-05-10T12:00:00Z"
NOW_DT = datetime(2026, 5, 10, 12, tzinfo=UTC)
DEFS = json.loads((Path(__file__).resolve().parents[1] / "shared/protocol/schema.json").read_text())["$defs"]
WIRE = Draft202012Validator({"$defs": DEFS, "$ref": "#/$defs/MonitorEvent"})


def heartbeat(seq, summary):
    event = dict(protocol_version=1, event_type="collector.heartbeat", event_id=f"test-{seq}",
                 producer_id="test", producer_epoch="epoch", seq=seq, observed_at=summary["captured_at"],
                 payload={"status": "alive", "usage_summary": summary})
    validate_event(event)
    WIRE.validate(event)
    return event


def test_recent_online_quota_keeps_its_own_clock_when_merged_with_local_tokens():
    local = {"captured_at": NOW, "sources": [base_source_summary("codex_cli", source_updated_at=NOW, today_total=17)]}
    later = NOW_DT + timedelta(minutes=10)
    overlay = {"quota_kind": "rolling_windows", "source_updated_at": "2026-05-10T12:10:00Z", "window_5h_used_pct": 20}
    summary = merge_local_and_online_usage(local, {"codex_cli": overlay}, now=later)
    heartbeat(1, summary)
    item = project_quota_items(summary, now=later)[0]
    assert (item["quota_state"], item["today_total_tokens"], item["min_remaining_pct"]) == ("fresh", 17, 80)


def test_future_online_only_observation_is_stale_at_projection():
    later = NOW_DT + timedelta(minutes=15)
    overlay = {"quota_kind": "rolling_windows", "source_updated_at": "2026-05-10T13:00:00Z", "window_5h_used_pct": 20}
    summary = merge_local_and_online_usage(None, {"codex_cli": overlay}, now=later)
    heartbeat(1, summary)
    assert project_quota_items(summary, now=later)[0]["quota_state"] == "stale"


def test_cached_qoder_does_not_backdate_new_codex_heartbeat():
    reducer = Reducer()
    later = "2026-05-10T12:05:00Z"
    codex = {"quota_kind": "rolling_windows", "source_updated_at": NOW, "window_5h_used_pct": 20}
    first = merge_local_and_online_usage(None, {"codex_cli": codex}, now=NOW)
    assert reducer.apply_event(heartbeat(1, first), received_at=NOW).applied
    initial, = reducer.build_snapshot(NOW)["usage_summary"]["sources"]
    assert (initial["source"], initial["window_5h_used_pct"]) == ("codex_cli", 20)

    overlays = {"codex_cli": {**codex, "source_updated_at": later, "window_5h_used_pct": 95},
                "qoder": {"quota_kind": "credits_pool", "cycle_used_pct": 40, "source_updated_at": "2026-05-10T09:00:00Z"}}
    summary = merge_local_and_online_usage(None, overlays, now=later)
    event = heartbeat(2, summary)
    event["observed_at"] = later
    assert reducer.apply_event(event, received_at=later).applied
    saved = reducer.build_snapshot(later)["usage_summary"]
    assert saved["captured_at"] == later
    sources = {entry["source"]: entry for entry in saved["sources"]}
    assert (sources["codex_cli"]["window_5h_used_pct"], sources["qoder"]["cycle_used_pct"]) == (95, 40)
    items = {item["source"]: item for item in project_quota_items(saved, now=NOW_DT + timedelta(minutes=5))}
    assert (items["codex_cli"]["quota_state"], items["qoder"]["quota_state"]) == ("fresh", "stale")


def test_cached_future_quota_ages_from_receipt_across_heartbeats(tmp_path, monkeypatch):
    now = NOW_DT
    coordinator = OnlineQuotaCoordinator(enabled=True, sources=["codex_cli"], state_dir=tmp_path,
                                         background=False, interval_s=3600, clock=lambda: now.timestamp())
    calls = []

    def future_quota(source, at):
        calls.append(at)
        return {"quota_kind": "rolling_windows", "source_updated_at": "2026-05-10T12:15:00Z", "window_5h_used_pct": 20}

    monkeypatch.setattr(coordinator, "_probe_one", future_quota)
    for elapsed, expected in [(0, "fresh"), (900, "stale")]:
        now = NOW_DT + timedelta(seconds=elapsed)
        summary = coordinator.enrich_usage_summary(None, elapsed)
        heartbeat(elapsed + 1, summary)
        assert summary["captured_at"] == now.isoformat().replace("+00:00", "Z")
        item = project_quota_items(summary, now=now)[0]
        assert (item["quota_state"], item["source_updated_at"]) == (expected, NOW)
    assert calls == [NOW_DT]
    persisted = load_online_quota_cache(tmp_path / ONLINE_QUOTA_CACHE_FILENAME, now=now)
    assert persisted["codex_cli"]["source_updated_at"] == NOW


@pytest.mark.parametrize("state", ["fresh", "auth_expired", "probe_error", "stale"])
def test_qoder_elapsed_cycle_keeps_observed_balance_and_error(tmp_path, state):
    online = parse_qoder_usage_info({"userQuota": {"total": 100, "remaining": 21, "resetAt": NOW}}, now=NOW)
    assert (online["quota_state"], online["credits_remaining"], online["cycle_used_pct"]) == ("window_reset", 21, 79)
    path = tmp_path / ONLINE_QUOTA_CACHE_FILENAME
    path.write_text(json.dumps({"sources": {"qoder": {**online, "quota_state": state}}}))
    cached = load_online_quota_cache(path, now=NOW_DT)
    summary = merge_local_and_online_usage(None, cached, now=NOW)
    heartbeat(1, summary)
    item, = summary["sources"]
    assert item["cycle_reset_at"] == NOW and item["cycle_used_pct"] == 79 and item["credits_remaining"] == 21
    assert item["quota_state"] == ("window_reset" if state == "fresh" else state)


@pytest.mark.parametrize("bad", [
    [], {"quota_kind": []}, {"quota_state": {}}, {"cycle_window_kind": []}, {"credits_total": True},
    {"plan_label": {}}, {"source_updated_at": []}, {"credits_remaining": 10**400},
    {"window_5h_used_pct": 101}, {"buckets": [{"bucket_id": "a", "bucket_label": "A", "window_kind": []}]},
])
def test_malformed_source_isolated_on_coordinator_start(tmp_path, bad):
    good = {"quota_kind": "balance_only", "credits_remaining": 21}
    broken = {**good, **bad} if isinstance(bad, dict) else bad
    (tmp_path / ONLINE_QUOTA_CACHE_FILENAME).write_text(json.dumps({"sources": {"qoder": broken, "unknown_agent": good, "kimi_code": good}}))
    assert set(load_online_quota_cache(tmp_path / ONLINE_QUOTA_CACHE_FILENAME)) == {"kimi_code"}
    coordinator = OnlineQuotaCoordinator(state_dir=tmp_path, sources=["qoder", "kimi_code"], enabled=True)
    assert list(coordinator._persisted_quotas) == ["kimi_code"]
    assert coordinator._persisted_quotas["kimi_code"]["credits_remaining"] == 21


def test_round_robin_one_slot_keeps_skipped_then_removes_confirmed_empty(tmp_path, monkeypatch):
    starts = []
    clock = [0.0]
    monkeypatch.setattr(usage_probe.time, "monotonic", lambda: clock[0])

    def probe(source):
        def run(**kwargs):
            starts.append(source)
            if len(starts) == 11:
                return None
            clock[0] += 0.46
            item = {"source": source, "today_total_tokens": 10}
            return (NOW, item) if source == "codex_cli" else item
        return run

    monkeypatch.setattr(usage_probe, "_probe_codex_source", probe("codex_cli"))
    for name, source in (("antigravity", "antigravity"), ("claude", "claude_code"), ("kimi", "kimi_code"),
                         ("workbuddy", "workbuddy"), ("codebuddy", "codebuddy"), ("zcode", "zcode"),
                         ("qwen", "qwen_code"), ("qoder", "qoder")):
        monkeypatch.setattr(usage_local_probes, f"probe_{name}_local_usage", probe(source))
    monkeypatch.setattr(usage_dsh_probe, "probe_deepseek_harness_local_usage", probe("deepseek_harness"))
    loop = TelemetryLoop(enable_default_probes=True, state_dir=tmp_path, usage_interval=1, clock=NOW_DT.timestamp)
    for i in range(10):
        summary = loop.heartbeat_payload(i)["usage_summary"]
        heartbeat(i + 1, summary)
        assert len(summary["sources"]) == i + 1
    assert len(set(starts)) == 10
    assert {item["source"] for item in loop.heartbeat_payload(10)["usage_summary"]["sources"]} == set(starts) - {"codex_cli"}


@pytest.mark.parametrize("online_time, expected", [
    ("2026-05-10T08:00:00Z", 21), (None, 21), ("2026-05-10T10:00:00Z", 81),
])
def test_merge_compares_quota_clock_independently_of_token_activity(tmp_path, online_time, expected):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    rows = [{"type": "rate_limits", "timestamp": "2026-05-10T09:00:00Z",
             "rate_limits": {"primary": {"used_percent": 21, "resets_at": "2026-05-11T00:00:00Z"}}},
            {"type": "token_count", "timestamp": NOW, "info": {"total_token_usage": {"total_tokens": 900}}}]
    (sessions / "s.jsonl").write_text("\n".join(map(json.dumps, rows)))
    local = usage_probe.probe_codex_usage(codex_dir=tmp_path, now=NOW)
    overlay = {"quota_kind": "rolling_windows", "quota_state": "probe_error", "source_updated_at": online_time,
               "window_5h_used_pct": 81, "window_5h_reset_at": "2026-05-12T00:00:00Z",
               "credits_remaining": 35, "today_total_tokens": 1}
    merged = merge_local_and_online_usage(local, {"codex_cli": overlay}, now=NOW)
    heartbeat(1, merged)
    item, = merged["sources"]
    assert (item["window_5h_used_pct"], item["credits_remaining"], item["today_total_tokens"]) == (expected, 35, 900)
    assert item["window_5h_reset_at"] == ("2026-05-11T00:00:00Z" if expected == 21 else "2026-05-12T00:00:00Z")
    assert item["quota_state"] == "probe_error"


@pytest.mark.parametrize("with_quota", [True, False])
def test_midnight_heartbeat_clears_yesterday_before_next_probe(tmp_path, with_quota):
    before = datetime(2026, 5, 10, 23, 59, 59).astimezone()
    wall = [before.timestamp()]
    item = {"source": "codebuddy", "today_input_tokens": 9, "today_total_tokens": 9, "today_used_credits": 2}
    if with_quota:
        item.update(window_5h_used_pct=8, window_5h_reset_at=(before + timedelta(hours=1)).astimezone(UTC).isoformat().replace("+00:00", "Z"))
    samples = iter([{"captured_at": before.astimezone(UTC).isoformat().replace("+00:00", "Z"), "sources": [item]}, None])
    loop = TelemetryLoop(usage_probe=lambda: next(samples), state_dir=tmp_path, clock=lambda: wall[0])
    reducer = Reducer()
    reducer.apply_event(heartbeat(1, loop.heartbeat_payload(0)["usage_summary"]))
    wall[0] += 2
    result = loop.heartbeat_payload(2)["usage_summary"]
    reducer.apply_event(heartbeat(2, result))
    assert result["captured_at"] != before.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if with_quota:
        kept, = result["sources"]
        assert kept["window_5h_used_pct"] == 8
        assert all(v is None for k, v in kept.items() if k.startswith("today_"))
    else:
        assert result["sources"] == []
    assert reducer.build_snapshot(result["captured_at"])["usage_summary"] == result
    assert loop.heartbeat_payload(62)["usage_summary"]["sources"] == []


@pytest.mark.parametrize("month, day, hours", [(3, 8, 23), (11, 1, 25)])
def test_dst_midnights_explicit_zone_and_os_local(monkeypatch, month, day, hours):
    zone = ZoneInfo("America/New_York")
    noon = datetime(2026, month, day, 12, tzinfo=zone)
    def check(now, zone_arg):
        _, _, start, end = usage_probe.resolve_local_day_bounds(now, local_tz=zone_arg)
        assert datetime.fromtimestamp(start, zone).hour == datetime.fromtimestamp(end, zone).hour == 0
        assert end - start == hours * 3600
    check(noon, zone)
    if hasattr(time, "tzset"):
        try:
            with monkeypatch.context() as scoped:
                scoped.setenv("TZ", "America/New_York")
                time.tzset()
                check(noon.timestamp(), None)
        finally:
            time.tzset()


def test_sqlite_counts_beyond_old_scan_limit(tmp_path):
    db = tmp_path / "workbuddy.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE session_usage(updated_at, credit_json)")
        conn.executemany("INSERT INTO session_usage VALUES (?, ?)", [(NOW, '{"a":1}')] * 5001)
    item = usage_local_probes.probe_workbuddy_local_usage(workbuddy_dir=tmp_path, now=NOW, time_budget=3)
    assert item["today_used_credits"] == 5001


def test_cold_start_empty_sweep_replaces_yesterdays_relay_summary(tmp_path):
    empty_dirs = dict.fromkeys(("codex_dir", "antigravity_dir", "claude_dir", "kimi_dir", "workbuddy_dir",
                                "codebuddy_dir", "zcode_dir", "qwen_dir", "qoder_dir", "dsh_dir"), tmp_path)
    loop = TelemetryLoop(enable_default_probes=True, state_dir=tmp_path, clock=NOW_DT.timestamp, **empty_dirs)
    reducer = Reducer()
    reducer.apply_event(heartbeat(1, {"captured_at": "2026-05-09T12:00:00Z",
                                     "sources": [{"source": "qoder", "today_used_credits": 9}]}))
    empty = loop.heartbeat_payload(0)["usage_summary"]
    assert empty == {"sources": [], "captured_at": NOW}
    reducer.apply_event(heartbeat(2, empty))
    assert reducer.build_snapshot(NOW)["usage_summary"] == empty


def test_legacy_reset_estimates_unknown_but_observed_zero_survives_new_cache(tmp_path):
    from collector.usage_online_cache import save_online_quota_cache

    path = tmp_path / ONLINE_QUOTA_CACHE_FILENAME
    entries = {"codex_cli": dict(quota_kind="rolling_windows", quota_state="window_reset",
                                 window_5h_used_pct=0, window_5h_reset_at=None, window_7d_used_pct=42),
               "qoder": dict(quota_kind="credits_pool", quota_state="window_reset", cycle_used_pct=0,
                             cycle_reset_at=None, credits_total=98, credits_remaining=98)}
    path.write_text(json.dumps({"version": 1, "sources": entries}))
    old = load_online_quota_cache(path, now=NOW_DT)
    assert old["codex_cli"]["window_5h_used_pct"] is None and old["codex_cli"]["window_7d_used_pct"] == 42
    assert old["qoder"]["cycle_used_pct"] is None and "credits_remaining" not in old["qoder"]
    save_online_quota_cache(path, entries)
    assert load_online_quota_cache(path, now=NOW_DT) == entries


def test_undated_quota_keeps_unknown_observation_clock_and_schema_safe_bucket_label(tmp_path):
    path = tmp_path / ONLINE_QUOTA_CACHE_FILENAME
    record = {"quota_kind": "multi_bucket", "buckets": [
        {"bucket_id": "a"*80, "bucket_label": "/tmp/private", "window_kind": "daily", "used_pct": 64, "reset_at": NOW}
    ]}
    path.write_text(json.dumps({"sources": {"antigravity": record}}))
    online = load_online_quota_cache(path, now=NOW_DT)
    local = {"captured_at": NOW, "sources": [{"source": "antigravity", "source_updated_at": NOW, "today_total_tokens": 7}]}
    for summary in (None, local):
        result = merge_local_and_online_usage(summary, online, now=NOW)
        heartbeat(1, result)
        item, = result["sources"]
        assert item["source_updated_at"] is None and item["quota_state"] == "window_reset"
        assert item["buckets"][0]["used_pct"] == 64 and item["buckets"][0]["reset_at"] == NOW


def test_mixed_sqlite_timestamp_units_offsets_and_indexed_history(tmp_path):
    with sqlite3.connect(tmp_path / "db.sqlite") as conn:
        conn.execute("CREATE TABLE model_usage(time_created INTEGER, total_tokens INTEGER)")
        conn.execute("CREATE INDEX ix_time ON model_usage(time_created)")
        conn.executemany("INSERT INTO model_usage VALUES (?, 10)", [(1000000000,)] * 25000)
        # One local day expressed in four Unix units and two ISO offsets.
        epoch = int(NOW_DT.timestamp())
        samples = [epoch, epoch * 1000, epoch * 10**6, epoch * 10**9,
                   "2026-05-11T01:00:00+03:00", "2026-05-09T23:00:00-02:00"]
        conn.executemany("INSERT INTO model_usage VALUES (?, 1)", [(s,) for s in samples])
    item = usage_local_probes.probe_zcode_local_usage(zcode_dir=tmp_path, now=NOW_DT, time_budget=1)
    assert item["today_total_tokens"] == 6


def test_online_balance_does_not_advance_unobserved_local_windows_clock():
    local = {"captured_at": NOW, "sources": [{"source": "codex_cli", "quota_kind": "rolling_windows",
             "source_updated_at": "2026-05-10T08:00:00Z", "window_5h_used_pct": 25}]}
    online = {"codex_cli": {"quota_kind": "balance_only", "source_updated_at": NOW, "credits_remaining": 5}}
    result = merge_local_and_online_usage(local, online, now=NOW)
    item, = result["sources"]
    assert (item["credits_remaining"], item["window_5h_used_pct"]) == (5, 25)
    assert item["quota_kind"] == "rolling_windows" and item["source_updated_at"] == "2026-05-10T08:00:00Z"
    heartbeat(1, result)


@pytest.mark.parametrize("same_receipt_clock", [False, True])
def test_future_quota_clock_allows_corrected_and_empty_heartbeats(same_receipt_clock):
    from datetime import timedelta

    reducer = Reducer()
    future = "2099-12-31T23:59:59Z"
    first = heartbeat(1, {"captured_at": NOW if same_receipt_clock else future,
                          "sources": [{"source": "codex_cli", "today_total_tokens": 100}]})
    first["observed_at"] = future
    reducer.apply_event(first, received_at=NOW)
    assert reducer.timeline[0]["event"] == first
    # Equal captured_at isolates the second ordering component (observed_at).
    later = (NOW_DT + timedelta(seconds=10)).isoformat().replace("+00:00", "Z")
    correction = heartbeat(2, {"captured_at": NOW, "sources": [{"source": "codex_cli", "today_total_tokens": 10}]})
    correction["observed_at"] = later
    assert reducer.apply_event(correction, received_at=later).applied
    assert reducer.build_snapshot(later)["usage_summary"] == correction["payload"]["usage_summary"]
    cleared = heartbeat(3, {"captured_at": "2026-05-11T00:00:00Z", "sources": []})
    reducer.apply_event(cleared, received_at=cleared["observed_at"])
    assert reducer.build_snapshot(cleared["observed_at"])["usage_summary"]["sources"] == []


@pytest.mark.parametrize("old_local", [True, False])
def test_partial_quota_refresh_exposes_oldest_retained_window_on_board(old_local):
    from desktop_runtime._status_board_quota import project_quota_items

    old = "2026-05-10T08:00:00Z"
    daily = {"source_updated_at": old if old_local else NOW, "quota_kind": "rolling_windows",
             "quota_state": "fresh", "window_7d_used_pct": 98}
    rpc = {"source_updated_at": NOW if old_local else old, "window_5h_used_pct": 20,
           "quota_kind": "rolling_windows", "quota_state": "fresh"}
    summary = merge_local_and_online_usage({"captured_at": NOW, "sources": [{"source": "codex_cli", **daily}]},
                                           {"codex_cli": rpc}, now=NOW)
    heartbeat(1, summary)
    entry, = summary["sources"]
    assert (entry["source_updated_at"], entry["window_5h_used_pct"], entry["window_7d_used_pct"]) == (old, 20, 98)
    tile = project_quota_items(summary, now=NOW_DT)[0]
    assert (tile["source"], tile["quota_state"], tile["min_remaining_pct"]) == ("codex_cli", "stale", 2)


def test_cold_start_timed_out_source_clears_yesterday_and_is_retried(tmp_path, monkeypatch):
    ticks, calls = [0.0], []
    monkeypatch.setattr(usage_probe.time, "monotonic", lambda: ticks[0])
    def timed_out(**kwargs):
        calls.append(True)
        ticks[0] += 0.16
        return None
    monkeypatch.setattr(usage_probe, "_probe_codex_source", timed_out)
    dirs = dict.fromkeys(("codex_dir", "antigravity_dir", "claude_dir", "kimi_dir", "workbuddy_dir",
                          "codebuddy_dir", "zcode_dir", "qwen_dir", "qoder_dir", "dsh_dir"), tmp_path)
    loop = TelemetryLoop(enable_default_probes=True, usage_interval=1, clock=NOW_DT.timestamp, state_dir=tmp_path, **dirs)
    reducer = Reducer()
    reducer.apply_event(heartbeat(1, {"captured_at": "2026-05-09T12:00:00Z",
                                     "sources": [{"source": "codex_cli", "today_total_tokens": 123}]}))
    payload = loop.heartbeat_payload(0)
    reducer.apply_event(heartbeat(2, payload["usage_summary"]))
    assert reducer.build_snapshot(NOW)["usage_summary"] == {"captured_at": NOW, "sources": []}
    assert len(loop._usage_rotation.attempted) == 10 and len(loop._usage_rotation.checked) == 9
    assert "codex_cli" not in loop._usage_rotation.checked
    loop.heartbeat_payload(2)
    assert len(calls) == 2


@pytest.mark.parametrize("already_sampled", [True, False])
def test_production_mtime_prune_recovers_yesterday_final_counter(tmp_path, monkeypatch, already_sampled):
    from test_deepseek_harness_backend import _write_projcache

    start = NOW_DT.replace(hour=23, minute=40)
    final = start.replace(minute=55)
    resumed = start.replace(hour=0, minute=1) + timedelta(days=1)
    wall = [start]
    monkeypatch.setattr(usage_probe, "_current_local_now", lambda: wall[0])
    def write(at, total, sid="resumed"):
        _write_projcache(tmp_path / "dsh", sid, created_ms=int(start.timestamp() * 1000),
                         last_prompt_ms=int(at.timestamp() * 1000), totals=(total, 0, 0, 0), mtime=at.timestamp())
    def sample():
        return usage_dsh_probe.probe_deepseek_harness_local_usage(
            dsh_dir=tmp_path / "dsh", state_dir=tmp_path / "state", local_tz=UTC)
    write(start, 100, "resumed" if already_sampled else "another-session")
    assert sample()["today_total_tokens"] == 100
    write(final, 150)
    wall[0] = resumed
    assert sample() is None
    write(resumed, 160)
    assert sample()["today_total_tokens"] == 10
    assert sample()["today_total_tokens"] == 10


@pytest.mark.parametrize("stamp", [None, "2026-05-10T00:00:00Z"])
def test_local_balance_does_not_refresh_older_online_window(stamp):
    from desktop_runtime._status_board_quota import project_quota_items

    local = {"captured_at": NOW, "sources": [{"source": "codex_cli", "quota_kind": "balance_only",
             "credits_remaining": 7, "source_updated_at": NOW}]}
    rpc = {"quota_kind": "rolling_windows", "quota_state": "fresh", "source_updated_at": stamp, "window_5h_used_pct": 20}
    summary = merge_local_and_online_usage(local, {"codex_cli": rpc}, now=NOW)
    entry, = summary["sources"]
    assert (entry["window_5h_used_pct"], entry["credits_remaining"], entry["source_updated_at"]) == (20, 7, stamp)
    assert project_quota_items(summary, now=NOW_DT)[0]["quota_state"] == "stale"
