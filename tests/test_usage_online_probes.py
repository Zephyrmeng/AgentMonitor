"""Offline mock unit tests for Phase 2 opt-in low-frequency read-only online quota probes."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

from jsonschema import Draft202012Validator
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.outbox import Outbox
from collector.sender import Sender
from collector.telemetry_loop import TelemetryLoop
from collector.usage_online_probes import (
    MIN_ONLINE_QUOTA_INTERVAL_S,
    ONLINE_QUOTA_SOURCES,
    OnlineQuotaCoordinator,
    clamp_online_quota_interval,
    default_https_get_json,
    normalize_online_quota_sources,
    probe_antigravity_online_quota,
    probe_kimi_online_quota,
    probe_qoder_online_quota,
    probe_zcode_online_quota,
)
from shared.protocol import Reducer, validate_event

SCHEMA = json.loads((ROOT / "shared/protocol/schema.json").read_text(encoding="utf-8"))
EVENT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorEvent"})
SNAPSHOT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorSnapshot"})
NOW_ISO = "2026-12-07T08:00:00Z"
NOW_TS = datetime(2026, 12, 7, 8, 0, 0, tzinfo=timezone.utc).timestamp()


def test_defaults_interval_clamping_source_filtering_and_allowlist_security():
    loop = TelemetryLoop()
    assert loop.online_quota_enabled is False
    assert loop.online_quota_sources == ()
    assert loop.online_quota_interval_s == 300.0

    with Outbox(":memory:") as q:
        sender = Sender(
            q, lambda body: 200,
            online_quota_enabled=True,
            online_quota_sources=["kimi_code", "codex_cli", "ANTIGRAVITY", "invalid", "kimi_code"],
            online_quota_interval_s=30,
        )
        assert sender.telemetry.online_quota_enabled is True
        assert sender.telemetry.online_quota_sources == ("kimi_code", "antigravity")
        assert sender.telemetry.online_quota_interval_s == 300.0

    for bad_interval in (0, -10, 59, 299.9, True, False, float("nan"), float("inf"), "60"):
        assert clamp_online_quota_interval(bad_interval) == MIN_ONLINE_QUOTA_INTERVAL_S
    assert clamp_online_quota_interval(600) == 600.0
    assert normalize_online_quota_sources(ONLINE_QUOTA_SOURCES) == ONLINE_QUOTA_SOURCES

    # Strict endpoint host/scheme allowlist blocks internal Google RPCs, plain HTTP, and localhost ports!
    for forbidden_url in (
        "https://daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary",
        "http://api.kimi.com/coding/v1/usages",
        "https://127.0.0.1:9222/json",
        "https://localhost:8080/usage",
        "https://evil.example.com/coding/v1/usages",
    ):
        with pytest.raises(ValueError, match="Disallowed online quota endpoint"):
            default_https_get_json(forbidden_url, {})


def test_antigravity_cli_online_probe_json_text_gemini_primary_and_failures():
    # Missing `agy` binary -> returns None quietly without error shell
    assert probe_antigravity_online_quota(now=NOW_ISO, which_resolver=lambda _: None) is None

    # TUI text output where Claude/GPT has lower remaining% listed first, Gemini listed second
    tui_text = "\n".join([
        "Plan: Google AI Pro",
        "• Claude / GPT (7d): 25% remaining (resets in 2d 4h)",
        "• Gemini (5h): 85% remaining (resets in 3h 30m)",
        "AI Credits: 420 / 1000",
    ])
    res_tui = probe_antigravity_online_quota(
        now=NOW_ISO,
        which_resolver=lambda _: "/usr/local/bin/agy",
        cli_runner=lambda path, *, timeout: (0, tui_text, ""),
    )
    assert res_tui is not None
    assert res_tui["quota_kind"] == "multi_bucket"
    assert res_tui["quota_state"] == "fresh"
    assert res_tui["plan_label"] == "Google AI Pro"
    assert res_tui["credits_remaining"] == 420 and res_tui["credits_total"] == 1000
    assert res_tui["buckets"][0] == {
        "bucket_id": "gemini", "bucket_label": "Gemini", "window_kind": "5h",
        "is_primary_bucket": True, "used_pct": 15, "reset_at": "2026-12-07T11:30:00Z",
    }
    assert res_tui["buckets"][1]["is_primary_bucket"] is False
    assert res_tui["buckets"][1]["used_pct"] == 75

    # JSON output format
    json_out = json.dumps({
        "plan": "ultra",
        "pools": [
            {"id": "claude_gpt", "label": "Claude & GPT", "window": "7d", "used_percent": 70, "resets_at": "2026-12-12T00:00:00Z"},
            {"id": "gemini_models", "label": "Gemini", "window": "5h", "remaining_percent": 90, "resets_at": "2026-12-07T12:00:00Z"},
        ],
        "credits": {"remaining": 950, "total": 2000},
    })
    res_json = probe_antigravity_online_quota(
        now=NOW_ISO,
        which_resolver=lambda _: "/usr/local/bin/agy",
        cli_runner=lambda path, *, timeout: (0, json_out, ""),
    )
    assert res_json is not None and res_json["plan_label"] == "Ultra"
    assert res_json["buckets"][0]["bucket_id"] == "gemini" and res_json["buckets"][0]["used_pct"] == 10

    # Auth expired vs timeout
    res_auth = probe_antigravity_online_quota(
        now=NOW_ISO, which_resolver=lambda _: "/usr/local/bin/agy",
        cli_runner=lambda path, *, timeout: (1, "", "Error: Not logged in. Please sign in."),
    )
    assert res_auth == {"quota_state": "auth_expired", "source_updated_at": NOW_ISO}

    def raise_timeout(path, *, timeout):
        raise subprocess.TimeoutExpired(cmd=[path], timeout=timeout)

    res_to = probe_antigravity_online_quota(
        now=NOW_ISO, which_resolver=lambda _: "/usr/local/bin/agy", cli_runner=raise_timeout,
    )
    assert res_to == {"quota_state": "probe_error", "source_updated_at": NOW_ISO}


def test_kimi_online_probe_coding_usages_oauth_readonly_and_moonshot_balance(tmp_path):
    kimi_dir = tmp_path / "kimi"
    cred_dir = kimi_dir / "credentials"
    cred_dir.mkdir(parents=True)
    (kimi_dir / "region").write_text("intl\n", encoding="utf-8")
    cred_file = cred_dir / "kimi-code.json"
    cred_file.write_text(json.dumps({
        "access_token": "sk-kimi-valid-oauth-token",
        "refresh_token": "refresh-must-never-be-touched",
        "expires_at": NOW_TS + 3600,
    }), encoding="utf-8")

    called_urls: list[str] = []

    def mock_kimi_http(url, headers, *, timeout):
        called_urls.append(url)
        assert headers["Authorization"] == "Bearer sk-kimi-valid-oauth-token"
        return 200, {
            "user": {"membership": {"level": "LEVEL_ADVANCED"}},
            "usage": {"limit": "100", "used": "24", "remaining": "76", "resetTime": "2026-12-12T00:00:00Z"},
            "limits": [{
                "window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
                "detail": {"limit": "100", "used": "15", "remaining": "85", "resetTime": "2026-12-07T11:00:00Z"},
            }],
        }

    res = probe_kimi_online_quota(kimi_dir=kimi_dir, now=NOW_ISO, http_get=mock_kimi_http)
    assert called_urls == ["https://api.kimi.ai/coding/v1/usages"]
    assert res is not None
    assert res["quota_kind"] == "rolling_windows" and res["quota_state"] == "fresh"
    assert res["window_5h_used_pct"] == 15 and res["window_7d_used_pct"] == 24
    assert res["plan_label"] == "Advanced"

    # Expired local OAuth token must NEVER refresh or mutate file on disk; reports auth_expired cleanly!
    expired_bytes = json.dumps({"access_token": "sk-kimi-old", "expires_at": NOW_TS - 10}).encode("utf-8")
    cred_file.write_bytes(expired_bytes)
    called_urls.clear()
    res_exp = probe_kimi_online_quota(kimi_dir=kimi_dir, now=NOW_ISO, http_get=mock_kimi_http)
    assert res_exp == {"quota_state": "auth_expired", "source_updated_at": NOW_ISO}
    assert called_urls == [] and cred_file.read_bytes() == expired_bytes

    # Moonshot Open Platform balance mode
    ms_dir = tmp_path / "kimi-moonshot"
    ms_dir.mkdir()
    (ms_dir / "config.toml").write_text(
        '[providers.moonshot]\nbase_url = "https://api.moonshot.cn/v1"\napi_key = "sk-open-platform-key"\n',
        encoding="utf-8",
    )
    res_bal = probe_kimi_online_quota(
        kimi_dir=ms_dir, now=NOW_ISO,
        http_get=lambda url, headers, *, timeout: (200, {"code": 0, "data": {"available_balance": 86.5, "cash_balance": 66.5}}),
    )
    assert res_bal == {
        "quota_kind": "balance_only", "quota_state": "fresh",
        "source_updated_at": NOW_ISO, "credits_remaining": 86.5, "credits_unit": "¥",
    }


def test_qoder_and_zcode_online_probes_and_byok_skip(tmp_path):
    # 1) Qoder CN directory routes to api.qoder.com.cn and combines userQuota + addOnQuota
    qoder_cn = tmp_path / ".qoder-cn"
    qoder_cn.mkdir()
    (qoder_cn / "auth.json").write_text(json.dumps({"personal_access_token": "qoder-cn-pat-12345"}), encoding="utf-8")
    qoder_urls: list[str] = []

    def mock_qoder_http(url, headers, *, timeout):
        qoder_urls.append(url)
        return 200, {
            "userType": "Pro+",
            "totalUsagePercentage": 55.0,
            "userQuota": {"total": 2000, "used": 1100, "remaining": 900, "resetAt": "2027-01-01T00:00:00Z"},
            "addOnQuota": {"total": 500, "remaining": 225},
        }

    q_res = probe_qoder_online_quota(qoder_dir=qoder_cn, now=NOW_ISO, http_get=mock_qoder_http)
    assert qoder_urls == ["https://api.qoder.com.cn/api/v1/cloud/usage"]
    assert q_res is not None
    assert q_res["quota_kind"] == "credits_pool" and q_res["cycle_window_kind"] == "monthly"
    assert q_res["cycle_used_pct"] == 55 and q_res["plan_label"] == "Pro+"
    assert q_res["credits_remaining"] == 1125 and q_res["credits_total"] == 2500

    # Symlink credential file rejected
    sym_qoder = tmp_path / "sym-qoder"
    sym_qoder.mkdir()
    (sym_qoder / "auth.json").symlink_to(qoder_cn / "auth.json")
    assert probe_qoder_online_quota(qoder_dir=sym_qoder, now=NOW_ISO, http_get=mock_qoder_http) is None

    # 2) ZCode GLM Coding Plan vs Third-Party BYOK (supports both ~/.zcode/cli and parent ~/.zcode)
    zcode_glm = tmp_path / "zcode-root"
    (zcode_glm / "cli").mkdir(parents=True)
    (zcode_glm / "cli/config.json").write_text(json.dumps({
        "base_url": "https://api.z.ai/api/paas/v4",
        "api_key": "zai-coding-plan-token",
        "organization": "org-123456",
    }), encoding="utf-8")
    reset_5h_ms = int(datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    reset_7d_ms = int(datetime(2026, 12, 13, 0, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)

    def mock_zcode_http(url, headers, *, timeout):
        assert url == "https://api.z.ai/api/monitor/usage/quota/limit"
        assert headers["bigmodel-organization"] == "org-123456"
        return 200, {
            "success": True,
            "data": {
                "level": "PROFESSIONAL",
                "limits": [
                    {"type": "TOKENS_LIMIT", "unit": 3, "number": 5, "percentage": 29.0, "nextResetTime": reset_5h_ms},
                    {"type": "TOKENS_LIMIT", "unit": 6, "number": 7, "percentage": 14.5, "nextResetTime": reset_7d_ms},
                ],
            },
        }

    z_res = probe_zcode_online_quota(zcode_dir=zcode_glm, now=NOW_ISO, http_get=mock_zcode_http)
    assert z_res is not None and z_res["quota_kind"] == "rolling_windows"
    assert z_res["plan_label"] == "Pro"
    assert z_res["window_5h_used_pct"] == 29 and z_res["window_7d_used_pct"] == 14.5

    # Third-party BYOK (e.g. DeepSeek/OpenRouter) skips remote probe without network calls
    zcode_byok = tmp_path / "zcode-byok"
    zcode_byok.mkdir()
    (zcode_byok / "config.json").write_text(json.dumps({
        "provider": "openrouter", "base_url": "https://openrouter.ai/api/v1", "api_key": "sk-or-v1-123456",
    }), encoding="utf-8")
    assert probe_zcode_online_quota(
        zcode_dir=zcode_byok, now=NOW_ISO,
        http_get=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("BYOK must not make HTTP calls")),
    ) is None


def test_cooldown_300s_caching_non_destructive_local_token_merge_and_wire_validation(tmp_path):
    kimi_dir = tmp_path / "kimi"
    (kimi_dir / "credentials").mkdir(parents=True)
    (kimi_dir / "credentials/kimi-code.json").write_text(
        json.dumps({"access_token": "sk-kimi-live-tok", "expires_at": NOW_TS + 7200}), encoding="utf-8",
    )

    http_calls = [0]
    next_status = [200]

    def scripted_http(url, headers, *, timeout):
        http_calls[0] += 1
        if next_status[0] != 200:
            return next_status[0], None
        return 200, {
            "usage": {"limit": "100", "used": "40", "resetTime": "2026-12-12T00:00:00Z"},
            "limits": [{"window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
                        "detail": {"limit": "100", "used": "22", "resetTime": "2026-12-07T11:00:00Z"}}],
        }

    wall = [NOW_TS]
    coord = OnlineQuotaCoordinator(
        enabled=True, sources=("kimi_code",), interval_s=120,  # Clamped to 300s!
        background=False,
        kimi_dir=kimi_dir, http_get=scripted_http, clock=lambda: wall[0],
    )
    assert coord.interval_s == 300.0

    local_usage = {
        "captured_at": NOW_ISO,
        "sources": [{
            "source": "kimi_code",
            "window_5h_used_pct": None, "window_5h_reset_at": None,
            "window_7d_used_pct": None, "window_7d_reset_at": None,
            "today_total_tokens": 420000, "today_input_tokens": 380000,
            "today_output_tokens": 40000, "today_cached_input_tokens": 300000,
            "quota_kind": "local_usage_only", "quota_state": "fresh", "source_updated_at": NOW_ISO,
        }],
    }
    loop = TelemetryLoop(
        usage_probe=lambda: local_usage,
        usage_interval=60.0,
        online_quota_coordinator=coord,
        clock=lambda: wall[0],
    )

    # t=100s: first online poll executes and overlays 5h/7d windows WITHOUT losing today_*_tokens
    hb1 = loop.heartbeat_payload(100.0)
    assert http_calls[0] == 1
    k1 = hb1["usage_summary"]["sources"][0]
    assert k1["quota_kind"] == "rolling_windows" and k1["window_5h_used_pct"] == 22 and k1["window_7d_used_pct"] == 40
    assert k1["today_total_tokens"] == 420000 and k1["today_cached_input_tokens"] == 300000

    # t=160s & t=399s (< 100 + 300): strictly served from cooldown cache, zero extra HTTP calls!
    loop.heartbeat_payload(160.0)
    loop.heartbeat_payload(399.0)
    assert http_calls[0] == 1

    # t=400s (>= 100 + 300): remote returns 429 -> quota_state="probe_error", local tokens & last good windows preserved!
    next_status[0] = 429
    hb_err = loop.heartbeat_payload(400.0)
    assert http_calls[0] == 2
    k_err = hb_err["usage_summary"]["sources"][0]
    assert k_err["quota_state"] == "probe_error"
    assert k_err["today_total_tokens"] == 420000
    assert k_err["window_5h_used_pct"] == 22

    # t=700s: remote returns 401 -> quota_state="auth_expired", local tokens still intact!
    next_status[0] = 401
    hb_auth = loop.heartbeat_payload(700.0)
    assert http_calls[0] == 3
    k_auth = hb_auth["usage_summary"]["sources"][0]
    assert k_auth["quota_state"] == "auth_expired" and k_auth["today_total_tokens"] == 420000

    # Validate full wire event & Reducer snapshot
    wire_ev = {
        "protocol_version": 1, "event_id": "hb-online-1", "producer_id": "mac",
        "producer_epoch": "e1", "seq": 1, "observed_at": NOW_ISO,
        "event_type": "collector.heartbeat", "payload": hb_auth,
    }
    validate_event(wire_ev)
    EVENT_VALIDATOR.validate(wire_ev)
    reducer = Reducer(authority_id="auth-phase2")
    reducer.apply_event(wire_ev)
    SNAPSHOT_VALIDATOR.validate(reducer.build_snapshot(NOW_ISO))


def test_nonblocking_background_refresh_never_stalls_heartbeat_loop(tmp_path):
    kimi_dir = tmp_path / "kimi-bg"
    (kimi_dir / "credentials").mkdir(parents=True)
    (kimi_dir / "credentials/kimi-code.json").write_text(
        json.dumps({"access_token": "sk-kimi-bg-token", "expires_at": NOW_TS + 7200}), encoding="utf-8",
    )
    release_gate = threading.Event()
    started_gate = threading.Event()
    bg_calls = [0]

    def slow_http(url, headers, *, timeout):
        bg_calls[0] += 1
        started_gate.set()
        release_gate.wait(timeout=2.0)
        return 200, {
            "usage": {"limit": "100", "used": "18", "resetTime": "2026-12-12T00:00:00Z"},
            "limits": [{"window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
                        "detail": {"limit": "100", "used": "9", "resetTime": "2026-12-07T11:00:00Z"}}],
        }

    local_usage = {
        "captured_at": NOW_ISO,
        "sources": [{
            "source": "kimi_code",
            "window_5h_used_pct": None, "window_5h_reset_at": None,
            "window_7d_used_pct": None, "window_7d_reset_at": None,
            "today_total_tokens": 95000, "today_input_tokens": 80000,
            "today_output_tokens": 15000, "today_cached_input_tokens": 50000,
            "quota_kind": "local_usage_only", "quota_state": "fresh", "source_updated_at": NOW_ISO,
        }],
    }
    coord = OnlineQuotaCoordinator(
        enabled=True, sources=("kimi_code",), interval_s=300,
        kimi_dir=kimi_dir, http_get=slow_http, clock=lambda: NOW_TS,
    )
    assert coord.background is True
    loop = TelemetryLoop(usage_probe=lambda: local_usage, online_quota_coordinator=coord, clock=lambda: NOW_TS)

    # First heartbeat must return immediately (< 80ms) with local tokens while background thread runs!
    t0 = time.monotonic()
    hb_initial = loop.heartbeat_payload(100.0)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.08
    assert hb_initial["usage_summary"]["sources"][0]["quota_kind"] == "local_usage_only"
    assert hb_initial["usage_summary"]["sources"][0]["today_total_tokens"] == 95000
    assert started_gate.wait(timeout=1.0) is True

    # Calling heartbeat again while in-flight must NOT spawn a second concurrent request
    loop.heartbeat_payload(105.0)
    assert bg_calls[0] == 1

    release_gate.set()
    assert coord.wait_for_refresh(timeout=2.0) is True

    hb_after = loop.heartbeat_payload(110.0)
    src_after = hb_after["usage_summary"]["sources"][0]
    assert src_after["quota_kind"] == "rolling_windows"
    assert src_after["window_5h_used_pct"] == 9 and src_after["window_7d_used_pct"] == 18
    assert src_after["today_total_tokens"] == 95000


def test_qoder_sdk_daemon_timeout_and_http_302_redirect_rejection_and_region_fixes(tmp_path, monkeypatch):
    # 1) Hung Qoder SDK call times out immediately via daemon thread without waiting for worker exit
    hang_gate = threading.Event()
    try:
        t0 = time.monotonic()
        res_hung = probe_qoder_online_quota(
            qoder_dir=tmp_path / "no-qoder",
            now=NOW_ISO,
            sdk_getter=lambda: (hang_gate.wait(1.5) and None),
            http_timeout=0.05,
        )
        elapsed = time.monotonic() - t0
        assert elapsed < 0.35
        assert res_hung == {"quota_state": "probe_error", "source_updated_at": NOW_ISO}
    finally:
        hang_gate.set()

    # 2) 302 redirect to localhost/external host is never followed by HTTPSConnection transport
    requests_sent: list[tuple[str, str, str]] = []

    class FakeRedirectConn:
        def __init__(self, host, port, timeout):
            self.host = host
            self.closed = False

        def request(self, method, path, headers=None):
            requests_sent.append((self.host, method, path))

        def getresponse(self):
            return type("FakeResp", (), {
                "status": 302,
                "headers": {"Location": "http://127.0.0.1:9222/json"},
                "read": lambda _self, _n=-1: b"",
            })()

        def close(self):
            self.closed = True

    status_302, body_302 = default_https_get_json(
        "https://api.kimi.com/coding/v1/usages",
        {"Authorization": "Bearer test-tok"},
        conn_factory=FakeRedirectConn,
    )
    assert (status_302, body_302) == (302, None)
    assert requests_sent == [("api.kimi.com", "GET", "/coding/v1/usages")]

    # 3) Kimi region "mainland" must route to api.kimi.com (NOT matched by "ai" substring!)
    kimi_cn = tmp_path / "kimi-mainland"
    (kimi_cn / "credentials").mkdir(parents=True)
    (kimi_cn / "region").write_text("mainland\n", encoding="utf-8")
    (kimi_cn / "credentials/kimi-code.json").write_text(
        json.dumps({"access_token": "sk-kimi-cn-token", "expires_at": NOW_TS + 3600}), encoding="utf-8",
    )
    seen_kimi_urls: list[str] = []
    probe_kimi_online_quota(
        kimi_dir=kimi_cn, now=NOW_ISO,
        http_get=lambda u, h, *, timeout: (seen_kimi_urls.append(u) or (200, {"usage": {"limit": "100", "used": "5"}})),
    )
    assert seen_kimi_urls == ["https://api.kimi.com/coding/v1/usages"]

    # 4) ZCode default zcode_dir=None discovers ~/.zcode/auth.json parent directory when ~/.zcode/cli has none
    fake_home = tmp_path / "fake-home"
    (fake_home / ".zcode").mkdir(parents=True)
    (fake_home / ".zcode/auth.json").write_text(
        json.dumps({"base_url": "https://open.bigmodel.cn/api/paas/v4", "api_key": "bm-parent-key-123"}),
        encoding="utf-8",
    )
    for env_k in ("AGENT_MONITOR_ZCODE_DIR", "ZCODE_STORAGE_DIR", "ZAI_API_KEY", "ZHIPU_API_KEY", "BIGMODEL_API_KEY"):
        monkeypatch.delenv(env_k, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    seen_zcode_urls: list[str] = []
    z_parent = probe_zcode_online_quota(
        now=NOW_ISO,
        http_get=lambda u, h, *, timeout: (
            seen_zcode_urls.append(u)
            or (200, {"success": True, "data": {"limits": [{"type": "TOKENS_LIMIT", "unit": 3, "number": 5, "percentage": 12.0}]}})
        ),
    )
    assert seen_zcode_urls == ["https://open.bigmodel.cn/api/monitor/usage/quota/limit"]
    assert z_parent is not None and z_parent["window_5h_used_pct"] == 12
