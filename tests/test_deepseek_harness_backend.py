"""Offline unit tests for DeepSeek Harness (9th agent: 1A/2A/3A) protocol, hook, reconciler, and quota probes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import stat
import sys

from jsonschema import Draft202012Validator
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector import hook_cli
from collector.activity import classify_tool_activity
from collector.adapters import deepseek_harness_hook
from collector.local_titles_dsh import lookup_dsh_title, read_dsh_projcache_session, resolve_dsh_dir
from collector.outbox import Outbox
from collector.reconciler import CLI_PROCESS_SOURCES, find_reconcilable_sessions, parse_ps_live_cli_sources
from collector.redactor import Redactor
from collector.sender import Sender
from collector.telemetry_loop import TelemetryLoop
from collector.usage_dsh_probe import (
    DEEPSEEK_BALANCE_URL, DSH_BASELINE_FILENAME, discover_deepseek_credentials,
    parse_deepseek_balance, probe_deepseek_harness_local_usage, probe_deepseek_online_quota,
)
from collector.usage_online_probes import (
    ALLOWED_ONLINE_QUOTA_HOSTS, ONLINE_QUOTA_SOURCES, ONLINE_QUOTA_SUPPORTED_SOURCES,
    OnlineQuotaCoordinator, default_https_get_json,
)
from collector.usage_probe import probe_all_local_usage
from shared.protocol import (
    SOURCES, TELEMETRY_ONLY_SOURCES, Reducer,
    strip_telemetry_fields_event, strip_telemetry_fields_snapshot, validate_event,
)

SCHEMA = json.loads((ROOT / "shared/protocol/schema.json").read_text(encoding="utf-8"))
EVENT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorEvent"})
SNAPSHOT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorSnapshot"})
TZ_CN = timezone(timedelta(hours=8))


def _write_projcache(
    dsh_dir: Path, sid: str, *, title: str = "Fix auth retry", cwd: str = "/tmp/workspace/demo-app",
    created_ms: int = 1765070000000, last_prompt_ms: int = 1765073600000,
    totals: tuple[int, int, int, int] = (1000, 300, 200, 400), mtime: float | None = None,
) -> Path:
    sessions_dir = dsh_dir / "storages" / "session_projcache" / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    target = sessions_dir / f"{sid}.json"
    u_in, c_read, c_write, out = totals
    doc = {
        "identity": {"formatVersion": 3, "createdAt": created_ms, "cwd": cwd, "isSeeded": False},
        "rows": {
            "title": {"val": title},
            "sessionListMetadata": {"val": {"lastPromptAt": last_prompt_ms}},
            "tokenUsage": {"val": {"totals": {
                "uncachedInputTokens": u_in, "cacheReadTokens": c_read,
                "cacheWriteTokens": c_write, "outputTokens": out,
            }}},
        },
    }
    target.write_text(json.dumps(doc), encoding="utf-8")
    if mtime is not None:
        os.utime(target, (mtime, mtime))
    return target


def test_protocol_schema_and_legacy_422_fallback():
    assert "deepseek_harness" in SOURCES
    assert "deepseek_harness" in TELEMETRY_ONLY_SOURCES
    assert "deepseek_harness" in ONLINE_QUOTA_SOURCES
    assert ONLINE_QUOTA_SUPPORTED_SOURCES == ONLINE_QUOTA_SOURCES
    assert "api.deepseek.com" in ALLOWED_ONLINE_QUOTA_HOSTS

    posted: list[list[dict]] = []

    def legacy_relay(body: dict) -> int:
        posted.append(body["events"])
        return 422 if body["events"][0]["payload"]["source"] == "deepseek_harness" else 200

    with Outbox(":memory:") as q:
        redactor = Redactor()
        ident, proj = redactor.independent_with_project_name("deepseek_harness", "dsh-sess-1", "/tmp/proj")
        ident["project_name"] = proj
        ident["capabilities"] = {"approval_wait": "unsupported", "parent_relation": "supported"}
        ev = q.observe_hook(ident, "run.started")
        validate_event(ev)
        EVENT_VALIDATOR.validate(ev)

        r = Reducer()
        r.apply_event(ev)
        snap = r.build_snapshot("2026-12-07T08:00:00Z")
        SNAPSHOT_VALIDATOR.validate(snap)
        assert snap["runs"][0]["source"] == "deepseek_harness"
        assert strip_telemetry_fields_event(ev)["payload"]["source"] == "codex_cli"
        assert strip_telemetry_fields_snapshot(snap)["runs"][0]["source"] == "codex_cli"

        sender = Sender(q, legacy_relay)
        sender.next_heartbeat = float("inf")
        assert sender.tick() is True and len(posted) == 3
        assert posted[0][0]["payload"]["source"] == "deepseek_harness"
        assert posted[1][0]["payload"]["source"] == "deepseek_harness" and "project_name" not in posted[1][0]["payload"]
        assert posted[2][0]["payload"]["source"] == "codex_cli"


def test_dsh_projcache_reader_redaction_and_symlink_guard(tmp_path: Path):
    assert resolve_dsh_dir(tmp_path / "custom") == tmp_path / "custom"
    assert resolve_dsh_dir("", env={"DSH_HOME": str(tmp_path)}) is None
    assert resolve_dsh_dir(None, env={"AGENT_MONITOR_DSH_DIR": ""}) is None
    assert resolve_dsh_dir(None, env={"DSH_HOME": str(tmp_path / "env_dsh")}) == tmp_path / "env_dsh"

    dsh_dir = tmp_path / "dsh_home"
    _write_projcache(
        dsh_dir, "sess_secret", title="Debug key sk-abcdefghijklmnopqrstuvwxyz123456 in client",
        totals=(1000, 300, 200, 400),
    )
    proj_secret = read_dsh_projcache_session("sess_secret", dsh_dir=dsh_dir)
    assert proj_secret is not None and proj_secret.title is None  # fail-closed secret redaction
    assert proj_secret.cwd == "/tmp/workspace/demo-app" and proj_secret.token_totals == (1500, 300, 400, 1900)

    _write_projcache(dsh_dir, "sess_01", title="Refactor session sync " + ("x" * 90))
    proj = read_dsh_projcache_session("sess_01", dsh_dir=dsh_dir)
    assert proj is not None and proj.title is not None and len(proj.title) <= 80
    assert lookup_dsh_title("sess_01", dsh_dir=dsh_dir) == proj.title

    for bad_id in ("", "../sess_01", "a/b", "sess..01", ".hidden"):
        assert read_dsh_projcache_session(bad_id, dsh_dir=dsh_dir) is None

    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"rows": {"title": {"val": "secret"}}}), encoding="utf-8")
    sym = dsh_dir / "storages" / "session_projcache" / "sessions" / "sym_sess.json"
    sym.symlink_to(outside)
    assert read_dsh_projcache_session("sym_sess", dsh_dir=dsh_dir) is None


def test_deepseek_harness_hook_lifecycle_subagent_and_cli_neutrality(tmp_path: Path, monkeypatch):
    dsh_dir = tmp_path / "dsh_home"
    _write_projcache(dsh_dir, "s-main", title="Projcache fallback title", cwd="/tmp/ws/my-dsh-repo")
    redactor = Redactor()

    with Outbox(":memory:") as q:
        meta_fn = lambda sid: read_dsh_projcache_session(sid, dsh_dir=dsh_dir)
        title_fn = lambda sid: lookup_dsh_title(sid, dsh_dir=dsh_dir)

        # 1. SessionStart without cwd falls back to session_projcache cwd + title
        ev_start = deepseek_harness_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "s-main"},
            redactor, q, activity_classifier=classify_tool_activity,
            metadata_lookup=meta_fn, title_lookup=title_fn,
        )
        assert ev_start["event_type"] == "run.started"
        assert ev_start["payload"]["source"] == "deepseek_harness"
        assert ev_start["payload"]["project_name"] == "my-dsh-repo"
        assert ev_start["payload"]["run_title"] == "Projcache fallback title"
        assert ev_start["payload"]["capabilities"] == {"approval_wait": "unsupported", "parent_relation": "supported"}
        parent_run_id = ev_start["payload"]["run_id"]

        # 2. UserPromptSubmit opens new turn with thinking activity
        ev_turn = deepseek_harness_hook.observe(
            {"hook_event_name": "UserPromptSubmit", "session_id": "s-main", "prompt": "Run pytest suite"},
            redactor, q, activity_classifier=classify_tool_activity, metadata_lookup=meta_fn,
        )
        assert ev_turn["event_type"] == "turn.started" and ev_turn["payload"]["activity"] == "thinking"

        # 3. PreToolUse / PostToolUse lowercase tools + inline error flip
        ev_bash = deepseek_harness_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "s-main", "tool_name": "bash", "tool_input": {"command": "git status"}},
            redactor, q, activity_classifier=classify_tool_activity,
        )
        assert ev_bash["event_type"] == "tool.started" and ev_bash["payload"]["activity"] == "executing"

        ev_fail = deepseek_harness_hook.observe(
            {"hook_event_name": "PostToolUse", "session_id": "s-main", "tool_name": "bash", "tool_response": {"exit_code": 2}},
            redactor, q, activity_classifier=classify_tool_activity,
        )
        assert ev_fail["event_type"] == "tool.failed" and ev_fail["payload"]["error_code"] == "nonzero_exit"

        # 4. Ask user question -> reply.requested / reply.received
        ev_ask = deepseek_harness_hook.observe(
            {"hook_event_name": "PreToolUse", "session_id": "s-main", "tool_name": "ask_user", "tool_use_id": "tu-1"},
            redactor, q, activity_classifier=classify_tool_activity,
        )
        assert ev_ask["event_type"] == "reply.requested" and ev_ask["payload"]["request_id"] is not None

        ev_ans = deepseek_harness_hook.observe(
            {"hook_event_name": "PostToolUse", "session_id": "s-main", "tool_name": "ask_user", "tool_use_id": "tu-1"},
            redactor, q, activity_classifier=classify_tool_activity,
        )
        assert ev_ans["event_type"] == "reply.received" and ev_ans["payload"]["request_id"] == ev_ask["payload"]["request_id"]

        # 5. SubagentStart / SubagentStop + missing agent_id safety guard
        assert deepseek_harness_hook.observe({"hook_event_name": "SubagentStop", "session_id": "s-main"}, redactor, q) is None

        ev_sub_start = deepseek_harness_hook.observe(
            {"hook_event_name": "SubagentStart", "session_id": "s-main", "agent_id": "sub-1", "agent_type": "explorer"},
            redactor, q,
        )
        assert ev_sub_start["payload"]["parent_run_id"] == parent_run_id
        assert ev_sub_start["payload"]["run_id"] != parent_run_id and ev_sub_start["payload"]["run_title"] == "explorer"

        ev_sub_stop = deepseek_harness_hook.observe(
            {"hook_event_name": "SubagentStop", "session_id": "s-main", "agent_id": "sub-1"}, redactor, q,
        )
        assert ev_sub_stop["event_type"] == "turn.ended" and ev_sub_stop["payload"]["run_id"] == ev_sub_start["payload"]["run_id"]

        # 6. Stop with HTTP 402 / Insufficient Balance -> stop_failure(quota_exceeded)
        ev_402 = deepseek_harness_hook.observe(
            {"hook_event_name": "Stop", "session_id": "s-main", "status_code": 402, "error": "Insufficient Balance"},
            redactor, q,
        )
        assert ev_402["event_type"] == "stop_failure" and ev_402["payload"]["failure_reason"] == "quota_exceeded"
        for item in (ev_start, ev_turn, ev_bash, ev_fail, ev_ask, ev_ans, ev_sub_start, ev_sub_stop, ev_402):
            validate_event(item)
            EVENT_VALIDATOR.validate(item)

    # 7. hook_cli aliases & neutral `{}` + exit 0 contract
    monkeypatch.setenv("AGENT_MONITOR_DSH_DIR", str(dsh_dir))
    db_path = tmp_path / "outbox.sqlite"
    map_path = tmp_path / "mapping.json"
    for idx, alias_name in enumerate(("dsh", "deepseek", "deepseek_harness", "deepseek-harness")):
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": f"cli-{idx}", "cwd": "/tmp/p"}).encode()
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8"))
        out_buf = io.StringIO()
        monkeypatch.setattr(sys, "stdout", out_buf)
        assert hook_cli.main(["--source", alias_name, "--db", str(db_path), "--mapping", str(map_path)]) == 0
        assert out_buf.getvalue() == "{}\n"

    # Malformed stdin still outputs `{}` and exits 0
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{not-json"), encoding="utf-8"))
    out_buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out_buf)
    assert hook_cli.main(["--source", "dsh", "--db", str(db_path), "--mapping", str(map_path)]) == 0
    assert out_buf.getvalue() == "{}\n"


def test_dsh_ps_detection_and_two_tier_reconciliation(tmp_path: Path):
    assert "deepseek_harness" in CLI_PROCESS_SOURCES
    ps_hit = "\n".join([
        "dsh --headless",
        "node /opt/homebrew/lib/node_modules/@deepseek-ai/dsh/dist/cli.js --web",
        "npx @deepseek-ai/dsh",
        "/Applications/DeepSeek Harness.app/Contents/MacOS/dsh-desktop",
    ])
    for line in ps_hit.splitlines():
        assert parse_ps_live_cli_sources(line) == {"deepseek_harness"}

    ps_false_positives = "\n".join([
        "vim dsh.md",
        "cat /tmp/deepseek-harness-plan.md",
        "rg dsh collector/",
        "node -e \"console.log('dsh')\"",
    ])
    assert parse_ps_live_cli_sources(ps_false_positives) == set()

    dsh_dir = tmp_path / "dsh_home"
    t0 = 1765080000.0
    proj_file = _write_projcache(dsh_dir, "web-sess", mtime=t0)

    open_map = {
        "run-dsh-1": {
            "source": "deepseek_harness",
            "raw_session_id": "web-sess",
            "work_state": "running",
            "updated_at": t0,
        }
    }
    # Tier 1: process exited after 45s grace -> run.cancelled
    assert find_reconcilable_sessions(
        open_map, now=t0 + 50.0, grace_seconds=45.0, dsh_dir=dsh_dir, live_cli_sources=set(),
    ) == [("run-dsh-1", "run.cancelled")]

    # Process failed to probe (None) at 50s (<180s) -> fail-safe no action
    assert find_reconcilable_sessions(
        open_map, now=t0 + 50.0, grace_seconds=45.0, dsh_dir=dsh_dir, live_cli_sources=None,
    ) == []

    # Tier 2: Web/Desktop host still alive, projcache recently updated at t0+150 -> still running at t0+200
    os.utime(proj_file, (t0 + 150.0, t0 + 150.0))
    assert find_reconcilable_sessions(
        open_map, now=t0 + 200.0, grace_seconds=45.0, dsh_dir=dsh_dir, live_cli_sources={"deepseek_harness"},
    ) == []

    # Tier 2: Web/Desktop host still alive, but projcache quiet for >= 180s -> run.idle
    assert find_reconcilable_sessions(
        open_map, now=t0 + 340.0, grace_seconds=45.0, dsh_dir=dsh_dir, live_cli_sources={"deepseek_harness"},
    ) == [("run-dsh-1", "run.idle")]

    # Awaiting user reply while host process is alive -> never downgraded to idle
    awaiting_map = {"run-dsh-1": {**open_map["run-dsh-1"], "work_state": "awaiting_reply"}}
    assert find_reconcilable_sessions(
        awaiting_map, now=t0 + 400.0, grace_seconds=45.0, dsh_dir=dsh_dir, live_cli_sources={"deepseek_harness"},
    ) == []


def test_dsh_local_token_probe_cross_day_baseline_and_zero_dsh_mutation(tmp_path: Path):
    dsh_dir = tmp_path / "dsh_home"
    state_dir = tmp_path / "am_state"

    day1_noon = datetime(2026, 12, 6, 12, 0, 0, tzinfo=TZ_CN)
    day2_morning = datetime(2026, 12, 7, 10, 0, 0, tzinfo=TZ_CN)
    day2_afternoon = datetime(2026, 12, 7, 15, 0, 0, tzinfo=TZ_CN)

    # Session A created on Day 1 with 5000 input + 1000 output = 6000 total
    _write_projcache(
        dsh_dir, "cross-day-sess",
        created_ms=int(day1_noon.timestamp() * 1000),
        last_prompt_ms=int(day1_noon.timestamp() * 1000),
        totals=(4000, 600, 400, 1000),
        mtime=day1_noon.timestamp(),
    )

    def snapshot_tree(root: Path) -> dict[str, bytes]:
        return {
            str(p.relative_to(root)): p.read_bytes()
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }

    before_dsh = snapshot_tree(dsh_dir)
    res_day1 = probe_deepseek_harness_local_usage(
        dsh_dir=dsh_dir, state_dir=state_dir, now=day1_noon, local_tz=TZ_CN,
    )
    assert res_day1 is not None
    assert (res_day1["today_input_tokens"], res_day1["today_cached_input_tokens"]) == (5000, 600)
    assert (res_day1["today_output_tokens"], res_day1["today_total_tokens"]) == (1000, 6000)
    assert snapshot_tree(dsh_dir) == before_dsh

    baseline_file = state_dir / DSH_BASELINE_FILENAME
    assert baseline_file.is_file()
    assert (stat.S_IMODE(baseline_file.stat().st_mode) & 0o077) == 0
    assert "cross-day-sess" not in baseline_file.read_text(encoding="utf-8")

    # On Day 2, cross-day-sess adds +500 uncached, +100 cacheRead, +200 output (+800 total),
    # and a brand-new today session B adds +300 total.
    _write_projcache(
        dsh_dir, "cross-day-sess",
        created_ms=int(day1_noon.timestamp() * 1000),
        last_prompt_ms=int(day2_morning.timestamp() * 1000),
        totals=(4500, 700, 400, 1200),
        mtime=day2_morning.timestamp(),
    )
    _write_projcache(
        dsh_dir, "new-today-sess",
        created_ms=int(day2_morning.timestamp() * 1000),
        last_prompt_ms=int(day2_morning.timestamp() * 1000),
        totals=(200, 0, 0, 100),
        mtime=day2_morning.timestamp(),
    )
    # Also simulate an untracked legacy session first observed on Day 2 (should lock baseline at 0 delta first)
    _write_projcache(
        dsh_dir, "legacy-untracked",
        created_ms=int((day1_noon - timedelta(days=5)).timestamp() * 1000),
        last_prompt_ms=int(day2_morning.timestamp() * 1000),
        totals=(90000, 0, 0, 10000),
        mtime=day2_morning.timestamp(),
    )

    before_dsh_day2 = snapshot_tree(dsh_dir)
    all_day2 = probe_all_local_usage(
        now=day2_morning, local_tz=TZ_CN, dsh_dir=dsh_dir, state_dir=state_dir,
        codex_dir="", antigravity_dir="", claude_dir="", kimi_dir="",
        workbuddy_dir="", zcode_dir="", qwen_dir="", qoder_dir="",
    )
    assert snapshot_tree(dsh_dir) == before_dsh_day2
    assert all_day2 is not None and len(all_day2["sources"]) == 1
    dsh_summary = all_day2["sources"][0]
    assert dsh_summary["source"] == "deepseek_harness"
    assert dsh_summary["quota_kind"] == "local_usage_only"
    assert dsh_summary["today_input_tokens"] == 600 + 200
    assert dsh_summary["today_cached_input_tokens"] == 100
    assert dsh_summary["today_output_tokens"] == 200 + 100
    assert dsh_summary["today_total_tokens"] == 800 + 300

    # Later on Day 2 afternoon, legacy-untracked runs a new turn (+400 input, +100 output = +500 total)
    _write_projcache(
        dsh_dir, "legacy-untracked",
        created_ms=int((day1_noon - timedelta(days=5)).timestamp() * 1000),
        last_prompt_ms=int(day2_afternoon.timestamp() * 1000),
        totals=(90400, 0, 0, 10100),
        mtime=day2_afternoon.timestamp(),
    )
    res_afternoon = probe_deepseek_harness_local_usage(
        dsh_dir=dsh_dir, state_dir=state_dir, now=day2_afternoon, local_tz=TZ_CN,
    )
    assert res_afternoon is not None
    assert res_afternoon["today_total_tokens"] == 800 + 300 + 500


def test_dsh_online_balance_probe_security_and_clock_error_safety(tmp_path: Path):
    dsh_dir = tmp_path / "dsh_home"
    dsh_dir.mkdir(parents=True)
    now_dt = datetime(2026, 12, 7, 10, 0, 0, tzinfo=TZ_CN)
    _write_projcache(
        dsh_dir, "today-s1",
        created_ms=int(now_dt.timestamp() * 1000),
        last_prompt_ms=int(now_dt.timestamp() * 1000),
        totals=(500, 100, 0, 200),
        mtime=now_dt.timestamp(),
    )

    # 1. Insecure 0644 .credentials.yaml MUST be rejected (zero network calls)
    cred_file = dsh_dir / ".credentials.yaml"
    cred_file.write_text("deepseek:\n  apiKey: sk-secret-deepseek-key-123456\n", encoding="utf-8")
    os.chmod(cred_file, 0o644)
    calls: list[str] = []
    assert discover_deepseek_credentials(dsh_dir=dsh_dir, env={}) is None
    assert probe_deepseek_online_quota(
        dsh_dir=dsh_dir, env={}, now=now_dt, http_get=lambda u, h, timeout=4.0: (calls.append(u) or (200, {})),
    ) is None
    assert calls == []

    # 2. Secure 0600 .credentials.yaml succeeds; custom non-official baseUrl blocks leak
    os.chmod(cred_file, 0o600)
    settings_file = dsh_dir / "settings.yaml"
    settings_file.write_text("baseUrl: https://proxy.thirdparty.example/v1\n", encoding="utf-8")
    assert discover_deepseek_credentials(dsh_dir=dsh_dir, env={}) == {"custom_base_url": True}
    assert probe_deepseek_online_quota(
        dsh_dir=dsh_dir, env={}, now=now_dt, http_get=lambda u, h, timeout=4.0: (calls.append(u) or (200, {})),
    ) is None
    assert calls == []
    settings_file.unlink()

    # 3. CNY & USD parsing + TelemetryLoop local token & balance merge + 401 auth_expired preservation
    assert parse_deepseek_balance(
        {"is_available": True, "balance_infos": [{"currency": "USD", "total_balance": "25.50"}]}, now=now_dt,
    ) == {
        "quota_kind": "balance_only",
        "quota_state": "fresh",
        "source_updated_at": "2026-12-07T02:00:00Z",
        "credits_remaining": 25.5,
        "credits_unit": "$",
    }

    http_Script = iter([
        (200, {"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": "110.00"}]}),
        (401, None),
    ])
    coord = OnlineQuotaCoordinator(
        enabled=True, sources=["deepseek_harness"], interval_s=300, background=False, dsh_dir=dsh_dir,
        http_get=lambda url, headers, timeout=4.0: (
            calls.append(f"{url}|{headers.get('Authorization')}") or next(http_Script)
        ),
        clock=lambda: now_dt.timestamp(),
    )
    loop = TelemetryLoop(
        usage_probe=lambda: probe_all_local_usage(
            now=now_dt, local_tz=TZ_CN, dsh_dir=dsh_dir, state_dir=tmp_path / "state",
            codex_dir="", antigravity_dir="", claude_dir="", kimi_dir="",
            workbuddy_dir="", zcode_dir="", qwen_dir="", qoder_dir="",
        ),
        online_quota_enabled=True, online_quota_sources=["deepseek_harness"],
        online_quota_coordinator=coord, clock=lambda: now_dt.timestamp(),
    )
    hb1 = loop.heartbeat_payload(100.0)
    assert calls == [f"{DEEPSEEK_BALANCE_URL}|Bearer sk-secret-deepseek-key-123456"]
    src1 = hb1["usage_summary"]["sources"][0]
    assert src1["source"] == "deepseek_harness" and src1["quota_kind"] == "balance_only"
    assert src1["credits_remaining"] == 110 and src1["credits_unit"] == "¥"
    assert src1["today_total_tokens"] == 800 and src1["quota_state"] == "fresh"

    hb2 = loop.heartbeat_payload(450.0)
    src2 = hb2["usage_summary"]["sources"][0]
    assert src2["quota_state"] == "auth_expired"
    assert src2["credits_remaining"] == 110 and src2["today_total_tokens"] == 800

    # 4. Zero 3xx redirect following on default_https_get_json for api.deepseek.com
    class _FakeResp:
        status = 302
        def read(self, _n=-1): return b""

    class _FakeConn:
        def request(self, *_a, **_kw): pass
        def getresponse(self): return _FakeResp()
        def close(self): pass

    assert default_https_get_json(
        DEEPSEEK_BALANCE_URL, {"Authorization": "Bearer sk-test123456"}, conn_factory=lambda *_: _FakeConn(),
    ) == (302, None)

    # 5. Regression for #64 Low note: clock() raising inside _execute_and_commit never leaks UnboundLocalError
    bad_coord = OnlineQuotaCoordinator(
        enabled=True, sources=["deepseek_harness"], background=False, dsh_dir=dsh_dir,
        clock=lambda: (_ for _ in ()).throw(RuntimeError("clock failure")),
    )
    overlays = bad_coord.poll_overlays(10.0)
    assert overlays["deepseek_harness"]["quota_state"] == "probe_error"
    assert bad_coord.wait_for_refresh(0.1) is True


def test_dsh_resumes_after_counter_rollback_and_discards_multiday_gap(tmp_path):
    home, state = tmp_path / "dsh", tmp_path / "state"
    start = datetime(2026, 12, 1, 18, tzinfo=TZ_CN)
    def sample(day, total):
        instant = start + timedelta(days=day)
        _write_projcache(home, "session-1", created_ms=int(start.timestamp()*1000),
                         last_prompt_ms=int(instant.timestamp()*1000), totals=(total, 0, 0, 0),
                         mtime=instant.timestamp())
        item = probe_deepseek_harness_local_usage(dsh_dir=home, state_dir=state, now=instant)
        return item["today_total_tokens"] if item is not None else None
    assert sample(0, 900) == 900
    assert sample(1, 920) == 20
    assert sample(1, 3) == 20
    assert sample(1, 8) == sample(1, 8) == 25
    assert sample(3, 2000) is None
    assert sample(3, 2004) == 4


def test_dsh_archived_session_keeps_confirmed_tokens_for_current_day(tmp_path):
    instant = datetime(2026, 11, 28, 11, tzinfo=TZ_CN)
    stamp = int(instant.timestamp() * 1000)
    home = tmp_path / "dsh"
    path = _write_projcache(home, "archived", created_ms=stamp, last_prompt_ms=stamp, totals=(70, 0, 0, 9))
    args = dict(dsh_dir=home, state_dir=tmp_path / "state", now=instant)
    initial = probe_deepseek_harness_local_usage(**args)
    assert initial["today_total_tokens"] == 79
    path.unlink()
    assert probe_deepseek_harness_local_usage(**args) == initial
    assert probe_deepseek_harness_local_usage(**{**args, "now": instant + timedelta(days=1)}) is None


def test_dsh_v1_day_baseline_survives_upgrade_and_repeated_reads(tmp_path):
    import hashlib

    now = datetime(2026, 12, 6, 12, tzinfo=TZ_CN)
    sid = "legacy-session"
    key = hashlib.sha256(f"dsh:{sid}".encode()).hexdigest()[:24]
    state_dir, home = tmp_path / "state", tmp_path / "dsh"
    state_dir.mkdir()
    baseline = {"version": 1, "current_day": "2026-12-05T16:00:00Z", "baselines": {key: [900, 0, 0, 900]},
                "latest_totals": {key: [920, 0, 0, 920]}}
    (state_dir / DSH_BASELINE_FILENAME).write_text(json.dumps(baseline))
    _write_projcache(home, sid, created_ms=int((now-timedelta(days=1)).timestamp()*1000),
                     last_prompt_ms=int(now.timestamp()*1000), totals=(935, 0, 0, 0))
    for _ in range(2):
        item = probe_deepseek_harness_local_usage(dsh_dir=home, state_dir=state_dir, now=now)
        assert item["today_total_tokens"] == 35
