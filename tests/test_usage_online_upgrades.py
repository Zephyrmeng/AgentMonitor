"""Offline unit tests for quota upgrades 1-4: find_cli_binary, Kimi stale-while-idle & key callback, Codex app-server, and DSH fixes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import sys
import time

from jsonschema import Draft202012Validator
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.telemetry_loop import TelemetryLoop
from collector.usage_dsh_probe import discover_deepseek_credentials, probe_deepseek_harness_local_usage
from collector.usage_online_cache import ONLINE_QUOTA_CACHE_FILENAME
from collector.usage_online_codex import (
    default_codex_rpc_runner,
    parse_codex_app_server_rate_limits,
    probe_codex_online_quota,
)
from collector.usage_online_creds import discover_kimi_credentials
from collector.usage_online_probes import (
    ONLINE_QUOTA_SOURCES,
    ONLINE_QUOTA_SUPPORTED_SOURCES,
    OnlineQuotaCoordinator,
    probe_antigravity_online_quota,
    probe_kimi_online_quota,
)
from collector.usage_probe_common import build_augmented_cli_path, find_cli_binary
from shared.protocol import Reducer

SCHEMA = json.loads((ROOT / "shared/protocol/schema.json").read_text(encoding="utf-8"))
SNAPSHOT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorSnapshot"})
NOW_DT = datetime(2026, 12, 7, 8, 0, 0, tzinfo=timezone.utc)
NOW_TS = NOW_DT.timestamp()
NOW_ISO = "2026-12-07T08:00:00Z"


def test_six_source_allowlist_and_find_cli_binary_minimal_finder_path(tmp_path: Path):
    assert ONLINE_QUOTA_SOURCES == (
        "codex_cli", "antigravity", "kimi_code", "qoder", "zcode", "deepseek_harness",
    )
    assert ONLINE_QUOTA_SUPPORTED_SOURCES == ONLINE_QUOTA_SOURCES

    fake_home = tmp_path / "home"
    local_bin = fake_home / ".local" / "bin"
    local_bin.mkdir(parents=True)

    # Minimal Finder PATH without ~/.local/bin -> None when missing or non-executable
    assert find_cli_binary("agy", path_env="/usr/bin:/bin", home=fake_home) is None
    agy_file = local_bin / "agy"
    agy_file.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(agy_file, 0o644)
        assert find_cli_binary("agy", path_env="/usr/bin:/bin", home=fake_home) is None
    os.chmod(agy_file, 0o755)
    assert find_cli_binary("agy", path_env="/usr/bin:/bin", home=fake_home) == str(agy_file)

    # nvm version resolution picks highest semantic Node version first
    nvm_v18 = fake_home / ".nvm/versions/node/v18.19.0/bin"
    nvm_v22 = fake_home / ".nvm/versions/node/v22.11.0/bin"
    for d in (nvm_v18, nvm_v22):
        d.mkdir(parents=True)
        f = d / "codex"
        f.write_text("#!/bin/sh\n", encoding="utf-8")
        os.chmod(f, 0o755)
    assert find_cli_binary("codex", path_env="", home=fake_home) == str(nvm_v22 / "codex")

    aug_path = build_augmented_cli_path("/usr/bin:/bin", home=fake_home)
    assert str(local_bin) in aug_path.split(os.pathsep)
    assert str(nvm_v22) in aug_path.split(os.pathsep)

    # Reject path traversal names
    assert find_cli_binary("../agy", path_env="", home=fake_home) is None
    assert find_cli_binary("", path_env="", home=fake_home) is None

    # probe_antigravity_online_quota locates ~/.local/bin/agy under minimal Finder PATH
    res = probe_antigravity_online_quota(
        now=NOW_ISO,
        which_resolver=lambda name: find_cli_binary(name, path_env="/usr/bin:/bin", home=fake_home),
        cli_runner=lambda path, *, timeout: (
            0, "Plan: Pro\n• Claude/GPT: 40% remaining\n• Gemini: 80% remaining\n", "",
        ),
    )
    assert res is not None and res["quota_kind"] == "multi_bucket"
    assert res["buckets"][0]["bucket_id"] == "gemini" and res["buckets"][0]["used_pct"] == 20


def test_kimi_oauth_expiry_no_short_circuit_and_key_precedence(tmp_path: Path):
    kimi_dir = tmp_path / "kimi"
    cred_dir = kimi_dir / "credentials"
    cred_dir.mkdir(parents=True)
    # Expired 15-minute OAuth JWT on disk
    (cred_dir / "kimi-code.json").write_text(json.dumps({
        "access_token": "sk-kimi-expired-oauth-jwt",
        "expires_at": NOW_TS - 900,
    }), encoding="utf-8")

    # 1. Without any long-lived key -> returns idle_oauth_expired (NOT None, NOT mutating disk)
    assert discover_kimi_credentials(kimi_dir=kimi_dir, now=NOW_DT, env={}) == {"idle_oauth_expired": True}

    # 2. With config.toml long-lived key -> does NOT short-circuit on expired OAuth!
    (kimi_dir / "config.toml").write_text(
        '[providers."managed:kimi-code"]\napi_key = "sk-kimi-from-config-toml"\n',
        encoding="utf-8",
    )
    c_cfg = discover_kimi_credentials(kimi_dir=kimi_dir, now=NOW_DT, env={})
    assert c_cfg is not None and c_cfg["token"] == "sk-kimi-from-config-toml"

    # 3. With KIMI_CODE_API_KEY env -> takes precedence over config.toml
    c_env = discover_kimi_credentials(
        kimi_dir=kimi_dir, now=NOW_DT, env={"KIMI_CODE_API_KEY": "sk-kimi-from-env"},
    )
    assert c_env is not None and c_env["token"] == "sk-kimi-from-env"

    # 4. With explicit override_api_key (SecretStore callback) -> highest precedence
    c_ovr = discover_kimi_credentials(
        kimi_dir=kimi_dir,
        now=NOW_DT,
        override_api_key="sk-kimi-from-secret-store",
        env={"KIMI_CODE_API_KEY": "sk-kimi-from-env"},
    )
    assert c_ovr is not None and c_ovr["token"] == "sk-kimi-from-secret-store"

    # 5. Real HTTP 401 from server on long-lived key -> reports auth_expired (not stale)
    res_401 = probe_kimi_online_quota(
        kimi_dir=kimi_dir,
        override_api_key="sk-kimi-revoked-key",
        now=NOW_DT,
        http_get=lambda url, headers, *, timeout: (401, None),
    )
    assert res_401 == {"quota_state": "auth_expired", "source_updated_at": NOW_ISO}


def test_kimi_stale_while_idle_persistence_restart_window_reset_and_hot_key_reload(tmp_path: Path):
    kimi_dir = tmp_path / "kimi"
    cred_dir = kimi_dir / "credentials"
    cred_dir.mkdir(parents=True)
    state_dir = tmp_path / "am_state"
    cred_file = cred_dir / "kimi-code.json"

    # Cold start with expired OAuth and NO prior cache -> quota_state="stale" without fake windows
    cred_file.write_text(json.dumps({"access_token": "sk-kimi-exp0", "expires_at": NOW_TS - 60}), encoding="utf-8")
    cold_coord = OnlineQuotaCoordinator(
        enabled=True, sources=["kimi_code"], background=False,
        kimi_dir=kimi_dir, state_dir=state_dir, clock=lambda: NOW_TS,
    )
    cold_loop = TelemetryLoop(
        online_quota_enabled=True, online_quota_sources=["kimi_code"],
        online_quota_coordinator=cold_coord, clock=lambda: NOW_TS,
    )
    cold_hb = cold_loop.heartbeat_payload(10.0)
    cold_src = cold_hb["usage_summary"]["sources"][0]
    assert cold_src["source"] == "kimi_code" and cold_src["quota_state"] == "stale"
    assert cold_src["window_5h_used_pct"] is None

    # Phase 1: User sends a message in Kimi CLI -> OAuth token is fresh (15m TTL)
    secret_tok = "sk-kimi-live-oauth-15min-jwt"
    cred_file.write_text(json.dumps({"access_token": secret_tok, "expires_at": NOW_TS + 900}), encoding="utf-8")
    reset_5h = "2026-12-07T09:00:00Z"  # NOW + 1h
    reset_7d = "2026-12-12T00:00:00Z"  # NOW + 5d

    def ok_kimi_http(url, headers, *, timeout):
        return 200, {
            "user": {"membership": {"level": "LEVEL_PRO"}},
            "usage": {"limit": "100", "used": "20", "resetTime": reset_7d},
            "limits": [{
                "window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
                "detail": {"limit": "100", "used": "36", "resetTime": reset_5h},
            }],
        }

    coord1 = OnlineQuotaCoordinator(
        enabled=True, sources=["kimi_code"], background=False,
        kimi_dir=kimi_dir, state_dir=state_dir, http_get=ok_kimi_http, clock=lambda: NOW_TS,
    )
    loop1 = TelemetryLoop(
        online_quota_enabled=True, online_quota_sources=["kimi_code"],
        online_quota_coordinator=coord1, clock=lambda: NOW_TS,
    )
    hb_fresh = loop1.heartbeat_payload(20.0)
    src_fresh = hb_fresh["usage_summary"]["sources"][0]
    assert src_fresh["quota_state"] == "fresh" and src_fresh["window_5h_used_pct"] == 36

    cache_file = state_dir / ONLINE_QUOTA_CACHE_FILENAME
    assert cache_file.is_file()
    if os.name != "nt":
        assert (stat.S_IMODE(cache_file.stat().st_mode) & 0o077) == 0
    cache_raw = cache_file.read_text(encoding="utf-8")
    assert secret_tok not in cache_raw and str(kimi_dir) not in cache_raw

    # Phase 2: 20 minutes later (NOW + 20m, before 5h reset), OAuth expired AND app restarted!
    t_idle = NOW_TS + 1200.0
    http_calls: list[str] = []
    coord2 = OnlineQuotaCoordinator(
        enabled=True, sources=["kimi_code"], background=False,
        kimi_dir=kimi_dir, state_dir=state_dir,
        http_get=lambda u, h, *, timeout: (http_calls.append(u) or (500, None)),
        clock=lambda: t_idle,
    )
    loop2 = TelemetryLoop(
        online_quota_enabled=True, online_quota_sources=["kimi_code"],
        online_quota_coordinator=coord2, clock=lambda: t_idle,
    )
    hb_stale = loop2.heartbeat_payload(100.0)
    assert http_calls == []  # Zero network calls when local OAuth is expired
    src_stale = hb_stale["usage_summary"]["sources"][0]
    assert src_stale["quota_state"] == "stale"
    assert src_stale["window_5h_used_pct"] == 36 and src_stale["window_7d_used_pct"] == 20

    # Phase 3: 2 hours later (NOW + 2h, AFTER 5h reset_at!), still idle -> keep the original expired observation.
    t_after_reset = NOW_TS + 7200.0
    coord2.clock = lambda: t_after_reset
    loop2.clock = lambda: t_after_reset
    hb_reset = loop2.heartbeat_payload(500.0)
    src_reset = hb_reset["usage_summary"]["sources"][0]
    assert src_reset["quota_state"] == "stale"
    assert src_reset["window_5h_used_pct"] == 36 and src_reset["window_5h_reset_at"] == reset_5h
    assert src_reset["window_7d_used_pct"] == 20

    # Phase 4: User saves long-lived SecretStore key via configure_online_quota -> immediate refresh back to fresh!
    reset_5h = "2026-12-07T15:00:00Z"
    coord2.http_get = ok_kimi_http
    loop2.configure_online_quota(kimi_api_key_provider=lambda: "sk-kimi-permanent-secret")
    hb_recovered = loop2.heartbeat_payload(510.0)  # Even before 500 + 300s cooldown!
    src_rec = hb_recovered["usage_summary"]["sources"][0]
    assert src_rec["quota_state"] == "fresh" and src_rec["window_5h_used_pct"] == 36 and src_rec["window_7d_used_pct"] == 20

    # Validate full MonitorSnapshot schema parity
    r = Reducer()
    r.apply_event({
        "protocol_version": 1, "event_id": "hb-1", "producer_id": "mac", "producer_epoch": "e1",
        "seq": 1, "observed_at": "2026-12-07T10:00:00Z", "event_type": "collector.heartbeat",
        "payload": hb_reset,
    })
    SNAPSHOT_VALIDATOR.validate(r.build_snapshot("2026-12-07T10:00:01Z"))


def test_codex_app_server_online_probe_live_subprocess_timeout_and_silent_fallback(tmp_path: Path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_codex = bin_dir / "codex"
    script_body = (
        f"#!{sys.executable}\n"
        "import json, os, select, sys, time\n"
        "mode = os.environ.get('FAKE_CODEX_MODE', 'ok')\n"
        "if mode == 'hang':\n"
        "    time.sleep(30)\n"
        "    sys.exit(0)\n"
        "fd = sys.stdin.fileno()\n"
        "buf = b''\n"
        "while True:\n"
        "    while b'\\n' not in buf:\n"
        "        chunk = os.read(fd, 4096)\n"
        "        if not chunk:\n"
        "            sys.exit(0)\n"
        "        buf += chunk\n"
        "    raw_line, buf = buf.split(b'\\n', 1)\n"
        "    msg = json.loads(raw_line.decode('utf-8'))\n"
        "    if msg.get('method') == 'initialize':\n"
        "        sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'serverInfo': {'name': 'codex'}}}) + '\\n')\n"
        "        sys.stdout.flush()\n"
        "    elif msg.get('method') == 'account/rateLimits/read':\n"
        "        # Simulate Rust tokio::select! aborting in-flight request immediately if stdin hits EOF early!\n"
        "        if not buf:\n"
        "            rdy, _, _ = select.select([fd], [], [], 0.05)\n"
        "            if rdy:\n"
        "                nxt = os.read(fd, 4096)\n"
        "                if not nxt:\n"
        "                    sys.exit(0)\n"
        "                buf += nxt\n"
        "        if mode == 'rpc_err':\n"
        "            sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'error': {'code': -32000, 'message': 'auth'}}) + '\\n')\n"
        "        else:\n"
        "            res = {'rateLimits': {\n"
        "                'planType': 'plus',\n"
        "                'primary': {'usedPercent': 12.5, 'windowDurationMins': 300, 'resetsAt': '2026-12-07T12:00:00Z'},\n"
        "                'secondary': {'usedPercent': 40.0, 'windowDurationMins': 10080, 'resetsAt': '2026-12-13T00:00:00Z'},\n"
        "                'credits': {'hasCredits': True, 'unlimited': False, 'balance': '55.5'},\n"
        "            }}\n"
        "            sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': res}) + '\\n')\n"
        "        sys.stdout.flush()\n"
    )
    fake_codex.write_text(script_body, encoding="utf-8")
    os.chmod(fake_codex, 0o755)

    # 1. Real subprocess JSON-RPC handshake succeeds
    res_ok = probe_codex_online_quota(
        now=NOW_DT, which_resolver=lambda _: str(fake_codex), rpc_runner=default_codex_rpc_runner,
    )
    assert res_ok is not None
    assert res_ok["quota_kind"] == "rolling_windows" and res_ok["quota_state"] == "fresh"
    assert res_ok["window_5h_used_pct"] == 12.5 and res_ok["window_7d_used_pct"] == 40
    assert res_ok["plan_label"] == "Plus" and res_ok["credits_remaining"] == 55.5

    # Expired 5h window keeps its observed value
    parsed_exp = parse_codex_app_server_rate_limits({
        "rateLimits": {"primary": {"usedPercent": 88, "windowDurationMins": 300, "resetsAt": "2026-12-07T07:00:00Z"}}
    }, now=NOW_DT)
    assert parsed_exp is not None
    assert parsed_exp["window_5h_used_pct"] == 88 and parsed_exp["quota_state"] == "window_reset"
    assert parsed_exp["window_5h_reset_at"] == "2026-12-07T07:00:00Z"

    # 2. Hung subprocess is terminated within timeout and returns None (zero error shell!)
    old_mode = os.environ.get("FAKE_CODEX_MODE")
    try:
        os.environ["FAKE_CODEX_MODE"] = "hang"
        t0 = time.monotonic()
        res_hang = probe_codex_online_quota(
            now=NOW_DT, which_resolver=lambda _: str(fake_codex),
            rpc_runner=default_codex_rpc_runner, rpc_timeout=0.25,
        )
        elapsed = time.monotonic() - t0
        assert res_hang is None and elapsed < 2.0

        # 3. RPC error / missing binary silently preserves local rollout JSONL windows & tokens!
        os.environ["FAKE_CODEX_MODE"] = "rpc_err"
        local_codex = {
            "captured_at": NOW_ISO,
            "sources": [{
                "source": "codex_cli",
                "window_5h_used_pct": 42.0, "window_5h_reset_at": "2026-12-07T11:00:00Z",
                "window_7d_used_pct": 25.0, "window_7d_reset_at": "2026-12-12T00:00:00Z",
                "today_total_tokens": 50000, "today_input_tokens": 40000,
                "today_output_tokens": 10000, "today_cached_input_tokens": 15000,
                "quota_kind": "rolling_windows", "quota_state": "fresh", "source_updated_at": NOW_ISO,
            }],
        }
        coord = OnlineQuotaCoordinator(
            enabled=True, sources=["codex_cli"], background=False,
            which_resolver=lambda _: str(fake_codex), clock=lambda: NOW_TS,
        )
        merged_fallback = coord.enrich_usage_summary(local_codex, 10.0)
        assert merged_fallback is not None
        c_src = merged_fallback["sources"][0]
        assert c_src["window_5h_used_pct"] == 42.0 and c_src["quota_state"] == "fresh"
        assert c_src["today_total_tokens"] == 50000
    finally:
        if old_mode is None:
            os.environ.pop("FAKE_CODEX_MODE", None)
        else:
            os.environ["FAKE_CODEX_MODE"] = old_mode


def test_dsh_non_posix_uid_compat_and_custom_future_now(tmp_path: Path, monkeypatch):
    dsh_dir = tmp_path / "dsh_home"
    sessions_dir = dsh_dir / "storages/session_projcache/sessions"
    sessions_dir.mkdir(parents=True)

    # 1. Missing os.getuid (Windows compatibility guard) does not raise AttributeError
    cred_yaml = dsh_dir / ".credentials.yaml"
    cred_yaml.write_text("deepseek:\n  apiKey: sk-win-compat-token-123456\n", encoding="utf-8")
    os.chmod(cred_yaml, 0o644)
    monkeypatch.delattr(os, "getuid", raising=False)
    cred = discover_deepseek_credentials(dsh_dir=dsh_dir, env={})
    assert cred is not None and cred["token"] == "sk-win-compat-token-123456"
    monkeypatch.undo()

    # 2. Custom future `now` (30 days ahead of wall-clock mtime) disables wall-clock mtime pruning
    future_now = datetime.now(timezone.utc) + timedelta(days=30)
    future_ms = int(future_now.timestamp() * 1000)
    (sessions_dir / "fut_sess.json").write_text(json.dumps({
        "identity": {"formatVersion": 3, "createdAt": future_ms, "cwd": "/tmp/fut"},
        "rows": {
            "sessionListMetadata": {"val": {"lastPromptAt": future_ms}},
            "tokenUsage": {"val": {"totals": {"uncachedInputTokens": 300, "outputTokens": 120}}},
        },
    }), encoding="utf-8")
    res = probe_deepseek_harness_local_usage(
        dsh_dir=dsh_dir, state_dir=tmp_path / "st", now=future_now, local_tz=timezone.utc,
    )
    assert res is not None and res["today_total_tokens"] == 420
