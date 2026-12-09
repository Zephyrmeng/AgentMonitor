"""Opt-in low-frequency (>=300s) non-blocking read-only online quota probes and offline merge."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import http.client, json, math, os, ssl, subprocess, threading, time, urllib.parse
from pathlib import Path

from collector.claude_statusline_bridge import format_utc, parse_timestamp
from collector.usage_dsh_probe import probe_deepseek_online_quota
from collector.usage_online_cache import (
    load_online_quota_cache, refresh_cached_overlay_expiry as _refresh_cached_overlay_expiry,
    resolve_online_quota_cache_path, sanitize_cached_overlay, save_online_quota_cache,
)
from collector.usage_online_codex import default_codex_rpc_runner, probe_codex_online_quota
from collector.usage_online_parsers import (
    discover_kimi_credentials, discover_qoder_credentials, discover_zcode_credentials,
    is_auth_error_text, parse_antigravity_cli_usage_output, parse_kimi_coding_usages,
    parse_moonshot_balance, parse_qoder_usage_info, parse_zcode_quota_limit,
)
from collector.usage_probe_common import base_source_summary, build_augmented_cli_path, find_cli_binary

ONLINE_QUOTA_SOURCES = ("codex_cli", "antigravity", "kimi_code", "qoder", "zcode", "deepseek_harness")
ONLINE_QUOTA_SUPPORTED_SOURCES = ONLINE_QUOTA_SOURCES
ONLINE_QUOTA_ALLOWED_SET = frozenset(ONLINE_QUOTA_SOURCES)
MIN_ONLINE_QUOTA_INTERVAL_S = 300.0
MAX_HTTP_TIMEOUT_S = 4.0
MAX_CLI_TIMEOUT_S = 8.0
_MAX_HTTP_RESPONSE_BYTES = 131072
_UNSET = object()

# Strict public official endpoint allowlist: never internal private RPCs, never localhost ports.
ALLOWED_ONLINE_QUOTA_HOSTS = frozenset({
    "api.kimi.com", "api.kimi.ai", "api.moonshot.cn", "api.moonshot.ai",
    "api.qoder.com", "api.qoder.com.cn", "api.z.ai", "open.bigmodel.cn", "api.deepseek.com",
})


def clamp_online_quota_interval(value: object) -> float:
    """Clamp online quota polling interval to >= 300.0 seconds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return MIN_ONLINE_QUOTA_INTERVAL_S
    return max(MIN_ONLINE_QUOTA_INTERVAL_S, float(value))


def normalize_online_quota_sources(sources: object) -> tuple[str, ...]:
    """Filter and preserve stable ordering of allowlisted online quota source names."""
    if not isinstance(sources, (list, tuple, set, frozenset)):
        return ()
    seen: list[str] = []
    for item in sources:
        if isinstance(item, str):
            norm = item.strip().lower()
            if norm in ONLINE_QUOTA_ALLOWED_SET and norm not in seen:
                seen.append(norm)
    return tuple(seen)


def default_https_get_json(
    url: str, headers: dict[str, str], *, timeout: float = MAX_HTTP_TIMEOUT_S, conn_factory=None,
) -> tuple[int, dict | None]:
    """Perform a strictly read-only HTTPS GET to an allowlisted official quota endpoint (never follows 3xx)."""
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname not in ALLOWED_ONLINE_QUOTA_HOSTS
            or parsed.username is not None or parsed.password is not None):
        raise ValueError("Disallowed online quota endpoint host or scheme")
    bounded_timeout = min(MAX_HTTP_TIMEOUT_S, max(0.05, float(timeout)))
    target_path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
    req_headers = {"Accept": "application/json", "User-Agent": "AgentMonitor-ReadOnly/1.0", **headers}
    conn = (
        conn_factory(parsed.hostname, parsed.port, bounded_timeout)
        if conn_factory is not None
        else http.client.HTTPSConnection(
            parsed.hostname, parsed.port, timeout=bounded_timeout, context=ssl.create_default_context(),
        )
    )
    try:
        conn.request("GET", target_path, headers=req_headers)
        resp = conn.getresponse()
        status = int(resp.status)
        if not (200 <= status < 300):
            return status, None
        raw = resp.read(_MAX_HTTP_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_HTTP_RESPONSE_BYTES:
            return status, None
        obj = json.loads(raw.decode("utf-8", errors="ignore"))
        return status, (obj if isinstance(obj, dict) else None)
    except Exception:
        return 0, None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def default_agy_cli_runner(agy_bin: str, *, timeout: float = MAX_CLI_TIMEOUT_S) -> tuple[int, str, str]:
    """Execute official `agy -p "/usage"` non-interactively without shell=True and <=8s timeout."""
    bounded_timeout = min(MAX_CLI_TIMEOUT_S, max(0.1, float(timeout)))
    env = {**os.environ, "PATH": build_augmented_cli_path(extra_dirs=[Path(agy_bin).parent])}
    proc = subprocess.run(
        [agy_bin, "-p", "/usage"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=bounded_timeout, check=False, env=env,
    )
    return proc.returncode, (proc.stdout or "")[:_MAX_HTTP_RESPONSE_BYTES], (proc.stderr or "")[:16384]


def _call_with_daemon_timeout(fn, timeout: float) -> tuple[bool, object]:
    """Run callable in a daemon thread so a hung SDK call never blocks past timeout on exit."""
    bounded = min(MAX_HTTP_TIMEOUT_S, max(0.02, float(timeout)))
    box: list[object] = []

    def _target():
        try:
            box.append(fn())
        except Exception:
            box.append(None)

    worker = threading.Thread(target=_target, name="am-qoder-sdk-probe", daemon=True)
    worker.start()
    worker.join(timeout=bounded)
    if worker.is_alive():
        return True, None
    return False, (box[0] if box else None)


def _raw_qoder_sdk_call() -> dict | None:
    try:
        import qoder_agent  # type: ignore[import-not-found]
    except Exception:
        return None
    client_obj = getattr(qoder_agent, "client", None)
    fn = getattr(client_obj, "get_usage_info", None) or getattr(qoder_agent, "get_usage_info", None)
    if not callable(fn):
        return None
    res = fn()
    return res if isinstance(res, dict) else None


def _status_to_error_overlay(status: int, now_iso: str, data: dict | None = None) -> dict:
    if status in (401, 403):
        state = "auth_expired"
    elif isinstance(data, dict) and (
        data.get("code") in (401, 403, "401", "403")
        or is_auth_error_text(str(data.get("msg") or data.get("message") or data.get("error") or ""))
    ):
        state = "auth_expired"
    else:
        state = "probe_error"
    return {"quota_state": state, "source_updated_at": now_iso}


def probe_antigravity_online_quota(
    *, now=None, which_resolver=find_cli_binary, cli_runner=default_agy_cli_runner, cli_timeout: float = MAX_CLI_TIMEOUT_S,
) -> dict | None:
    """Opt-in read-only Antigravity quota query via official `agy -p "/usage"` CLI."""
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    now_iso = format_utc(now_dt) or "1970-01-01T00:00:00Z"
    agy_bin = which_resolver("agy") if callable(which_resolver) else None
    if not isinstance(agy_bin, str) or not agy_bin.strip():
        return None
    try:
        rc, stdout, stderr = cli_runner(agy_bin.strip(), timeout=min(MAX_CLI_TIMEOUT_S, float(cli_timeout)))
    except subprocess.TimeoutExpired:
        return {"quota_state": "probe_error", "source_updated_at": now_iso}
    except Exception:
        return {"quota_state": "probe_error", "source_updated_at": now_iso}

    combined = f"{stdout}\n{stderr}".strip()
    if is_auth_error_text(combined):
        return {"quota_state": "auth_expired", "source_updated_at": now_iso}
    if rc != 0:
        return {"quota_state": "probe_error", "source_updated_at": now_iso}
    parsed = parse_antigravity_cli_usage_output(stdout, now=now_dt)
    return parsed if parsed is not None else {"quota_state": "probe_error", "source_updated_at": now_iso}


def probe_kimi_online_quota(
    *, kimi_dir=None, override_api_key: str | None = None, now=None,
    http_get=default_https_get_json, http_timeout: float = MAX_HTTP_TIMEOUT_S,
) -> dict | None:
    """Opt-in read-only Kimi Coding `/coding/v1/usages` or Moonshot `/v1/users/me/balance` query."""
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    now_iso = format_utc(now_dt) or "1970-01-01T00:00:00Z"
    cred = discover_kimi_credentials(kimi_dir=kimi_dir, now=now_dt, override_api_key=override_api_key)
    if cred is None:
        return None
    if cred.get("idle_oauth_expired") is True or cred.get("expired") is True:
        return {"quota_state": "stale", "source_updated_at": now_iso}

    headers = {"Authorization": f"Bearer {cred['token']}"}
    status, data = http_get(cred["url"], headers, timeout=min(MAX_HTTP_TIMEOUT_S, float(http_timeout)))
    if not (200 <= status < 300) or not isinstance(data, dict):
        return _status_to_error_overlay(status, now_iso)
    parsed = (
        parse_moonshot_balance(data, currency_unit=cred.get("unit", "¥"), now=now_dt)
        if cred["mode"] == "moonshot_balance"
        else parse_kimi_coding_usages(data, now=now_dt)
    )
    return parsed if parsed is not None else _status_to_error_overlay(status, now_iso, data)


def probe_qoder_online_quota(
    *, qoder_dir=None, now=None, http_get=default_https_get_json, sdk_getter=None, http_timeout: float = MAX_HTTP_TIMEOUT_S,
) -> dict | None:
    """Opt-in read-only Qoder monthly credits query via official SDK (daemon-timed) or regional REST."""
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    now_iso = format_utc(now_dt) or "1970-01-01T00:00:00Z"
    bounded_timeout = min(MAX_HTTP_TIMEOUT_S, max(0.02, float(http_timeout)))

    eff_sdk = _raw_qoder_sdk_call if (sdk_getter is None and qoder_dir is None) else sdk_getter
    sdk_timed_out = False
    if callable(eff_sdk):
        sdk_timed_out, sdk_data = _call_with_daemon_timeout(eff_sdk, bounded_timeout)
        if isinstance(sdk_data, dict):
            parsed_sdk = parse_qoder_usage_info(sdk_data, now=now_dt)
            if parsed_sdk is not None:
                return parsed_sdk

    cred = discover_qoder_credentials(qoder_dir=qoder_dir)
    if cred is None:
        return {"quota_state": "probe_error", "source_updated_at": now_iso} if sdk_timed_out else None
    headers = {"Authorization": f"Bearer {cred['token']}"}
    status, data = http_get(cred["url"], headers, timeout=bounded_timeout)
    if not (200 <= status < 300) or not isinstance(data, dict):
        return _status_to_error_overlay(status, now_iso)
    parsed = parse_qoder_usage_info(data, now=now_dt)
    return parsed if parsed is not None else _status_to_error_overlay(status, now_iso, data)


def probe_zcode_online_quota(
    *, zcode_dir=None, now=None, http_get=default_https_get_json, http_timeout: float = MAX_HTTP_TIMEOUT_S,
) -> dict | None:
    """Opt-in read-only ZCode GLM Coding Plan quota query; skips third-party BYOK gracefully."""
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    now_iso = format_utc(now_dt) or "1970-01-01T00:00:00Z"
    cred = discover_zcode_credentials(zcode_dir=zcode_dir)
    if cred is None or cred.get("is_byok") is True:
        return None
    headers = {"Authorization": f"Bearer {cred['token']}", **(cred.get("headers") or {})}
    status, data = http_get(cred["url"], headers, timeout=min(MAX_HTTP_TIMEOUT_S, float(http_timeout)))
    if not (200 <= status < 300) or not isinstance(data, dict):
        return _status_to_error_overlay(status, now_iso)
    parsed = parse_zcode_quota_limit(data, now=now_dt)
    return parsed if parsed is not None else _status_to_error_overlay(status, now_iso, data)


def merge_local_and_online_usage(
    local_summary: dict | None, online_overlays: dict[str, dict], *, now=None,
) -> dict | None:
    """Non-destructively overlay opt-in online quota onto local offline token/credit summaries."""
    if not online_overlays:
        return deepcopy(local_summary) if local_summary is not None else None
    now_dt = parse_timestamp(now) if now is not None else datetime.now(timezone.utc)
    captured_at = (
        local_summary["captured_at"]
        if isinstance(local_summary, dict) and isinstance(local_summary.get("captured_at"), str)
        else (format_utc(now_dt) or "1970-01-01T00:00:00Z")
    )
    existing_list = deepcopy(local_summary.get("sources", [])) if isinstance(local_summary, dict) else []
    by_source = {item["source"]: item for item in existing_list if isinstance(item, dict) and "source" in item}
    ordered_sources = [item["source"] for item in existing_list if isinstance(item, dict) and "source" in item]

    for src_name, raw_overlay in online_overlays.items():
        if not isinstance(raw_overlay, dict):
            continue
        overlay = _refresh_cached_overlay_expiry(raw_overlay, now_dt) if now_dt is not None else deepcopy(raw_overlay)
        has_quota_payload = "quota_kind" in overlay
        if src_name in by_source:
            merged = by_source[src_name]
            if has_quota_payload:
                for key, val in overlay.items():
                    if key not in (
                        "today_total_tokens", "today_input_tokens",
                        "today_output_tokens", "today_cached_input_tokens", "today_used_credits",
                    ):
                        merged[key] = val
            elif "quota_state" in overlay:
                merged["quota_state"] = overlay["quota_state"]
        else:
            entry = base_source_summary(
                src_name, quota_kind=overlay.get("quota_kind", "local_usage_only"),
                quota_state=overlay.get("quota_state", "fresh"), source_updated_at=overlay.get("source_updated_at") or captured_at,
            )
            for key, val in overlay.items():
                if val is not None or key in entry:
                    entry[key] = val
            by_source[src_name] = entry
            ordered_sources.append(src_name)

    final_sources = [by_source[s] for s in ordered_sources if s in by_source]
    return {"captured_at": captured_at, "sources": final_sources} if final_sources else None


class OnlineQuotaCoordinator:
    """Thread-safe >=300s cooldown coordinator; refreshes online quotas on background daemon threads by default."""

    def __init__(
        self, *, enabled: bool = False, sources: object = (), interval_s: object = MIN_ONLINE_QUOTA_INTERVAL_S,
        background: bool = True, codex_dir=None, kimi_dir=None, qoder_dir=None, zcode_dir=None, dsh_dir=None,
        state_dir=None, kimi_api_key_provider=None, http_get=default_https_get_json,
        cli_runner=default_agy_cli_runner, codex_rpc_runner=default_codex_rpc_runner,
        which_resolver=find_cli_binary, qoder_sdk_getter=None, clock=time.time,
    ):
        self.enabled = bool(enabled)
        self.sources = normalize_online_quota_sources(sources)
        self.interval_s = clamp_online_quota_interval(interval_s)
        self.background = bool(background)
        self.codex_dir = codex_dir
        self.kimi_dir = kimi_dir
        self.qoder_dir = qoder_dir
        self.zcode_dir = zcode_dir
        self.dsh_dir = dsh_dir
        self.dsh_env = None
        self.state_dir = state_dir
        self.kimi_api_key_provider = kimi_api_key_provider
        self.http_get = http_get
        self.cli_runner = cli_runner
        self.codex_rpc_runner = codex_rpc_runner
        self.which_resolver = which_resolver
        self.qoder_sdk_getter = qoder_sdk_getter
        self.clock = clock
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._generation = 0
        self._in_flight: set[str] = set()
        self._next_poll_at: dict[str, float] = {}
        allow_home = all(d is None for d in (codex_dir, kimi_dir, qoder_dir, zcode_dir, dsh_dir))
        self._cache_path, self._may_create_cache = resolve_online_quota_cache_path(state_dir, allow_default_home=allow_home)
        self._persisted_quotas: dict[str, dict] = load_online_quota_cache(
            self._cache_path, allowed_sources=ONLINE_QUOTA_ALLOWED_SET,
        )
        self._cached_overlays: dict[str, dict | None] = {
            s: {**deepcopy(self._persisted_quotas[s]), "quota_state": "stale"}
            for s in self.sources if self.enabled and s in self._persisted_quotas
        }

    def configure(
        self, *, enabled: bool | None = None, sources=None, interval_s=None, kimi_api_key_provider=_UNSET,
    ) -> None:
        with self._cond:
            self._generation += 1
            if enabled is not None:
                self.enabled = bool(enabled)
            if sources is not None:
                self.sources = normalize_online_quota_sources(sources)
            if interval_s is not None:
                self.interval_s = clamp_online_quota_interval(interval_s)
            if kimi_api_key_provider is not _UNSET:
                self.kimi_api_key_provider = kimi_api_key_provider
                self._next_poll_at.pop("kimi_code", None)
            if not self.enabled:
                self._next_poll_at.clear()
                self._cached_overlays.clear()
                self._in_flight.clear()
                self._cond.notify_all()
                return
            active = set(self.sources)
            for key in list(set(self._cached_overlays) | set(self._next_poll_at) | set(self._in_flight)):
                if key not in active:
                    self._cached_overlays.pop(key, None)
                    self._next_poll_at.pop(key, None)
                    self._in_flight.discard(key)
            for s in self.sources:
                if s not in self._cached_overlays and s in self._persisted_quotas:
                    self._cached_overlays[s] = {**deepcopy(self._persisted_quotas[s]), "quota_state": "stale"}
            self._cond.notify_all()

    def invalidate(self) -> None:
        with self._cond:
            self._generation += 1
            self._next_poll_at.clear()
            self._cached_overlays.clear()
            self._in_flight.clear()
            self._cond.notify_all()

    def wait_for_refresh(self, timeout: float = 5.0) -> bool:
        """Wait for any currently running background refresh threads to finish (helper for tests)."""
        with self._cond:
            return self._cond.wait_for(lambda: not self._in_flight, timeout=max(0.01, float(timeout)))

    def _resolve_kimi_override_key(self) -> str | None:
        if not callable(self.kimi_api_key_provider):
            return None
        try:
            val = self.kimi_api_key_provider()
            return val.strip() if isinstance(val, str) and val.strip() else None
        except Exception:
            return None

    def _probe_one(self, source: str, now_dt: datetime) -> dict | None:
        if source == "codex_cli":
            return probe_codex_online_quota(
                codex_dir=self.codex_dir, now=now_dt,
                which_resolver=self.which_resolver, rpc_runner=self.codex_rpc_runner,
            )
        if source == "antigravity":
            return probe_antigravity_online_quota(
                now=now_dt, which_resolver=self.which_resolver, cli_runner=self.cli_runner,
            )
        if source == "kimi_code":
            return probe_kimi_online_quota(
                kimi_dir=self.kimi_dir, override_api_key=self._resolve_kimi_override_key(),
                now=now_dt, http_get=self.http_get,
            )
        if source == "qoder":
            return probe_qoder_online_quota(
                qoder_dir=self.qoder_dir, now=now_dt, http_get=self.http_get, sdk_getter=self.qoder_sdk_getter,
            )
        if source == "zcode":
            return probe_zcode_online_quota(zcode_dir=self.zcode_dir, now=now_dt, http_get=self.http_get)
        if source == "deepseek_harness":
            return probe_deepseek_online_quota(dsh_dir=self.dsh_dir, env=self.dsh_env, now=now_dt, http_get=self.http_get)
        return None

    def _execute_and_commit(self, src: str, gen: int) -> None:
        fresh: dict | None = None
        try:
            now_dt = datetime.fromtimestamp(float(self.clock()), tz=timezone.utc)
            now_iso = format_utc(now_dt) or "1970-01-01T00:00:00Z"
            try:
                fresh = self._probe_one(src, now_dt)
            except Exception:
                fresh = None if src == "codex_cli" else {"quota_state": "probe_error", "source_updated_at": now_iso}
        except Exception:
            fresh = None if src == "codex_cli" else {"quota_state": "probe_error", "source_updated_at": "1970-01-01T00:00:00Z"}
        persist_snapshot: dict[str, dict] | None = None
        with self._cond:
            self._in_flight.discard(src)
            if self._generation == gen and self.enabled and src in self.sources:
                prev = self._cached_overlays.get(src) or self._persisted_quotas.get(src)
                if isinstance(fresh, dict) and "quota_kind" in fresh:
                    self._cached_overlays[src] = deepcopy(fresh)
                    clean = sanitize_cached_overlay(fresh)
                    if clean is not None:
                        self._persisted_quotas[src] = clean
                        persist_snapshot = deepcopy(self._persisted_quotas)
                elif isinstance(fresh, dict) and isinstance(prev, dict) and "quota_kind" in prev:
                    preserved = deepcopy(prev)
                    preserved["quota_state"] = fresh.get("quota_state", "probe_error")
                    self._cached_overlays[src] = preserved
                else:
                    self._cached_overlays[src] = deepcopy(fresh) if isinstance(fresh, dict) else None
            self._cond.notify_all()
        if persist_snapshot is not None:
            save_online_quota_cache(self._cache_path, persist_snapshot, may_create_dir=self._may_create_cache)

    def poll_overlays(self, now_monotonic: float) -> dict[str, dict]:
        to_refresh: list[tuple[str, int]] = []
        with self._cond:
            if not self.enabled or not self.sources:
                return {}
            gen = self._generation
            for src in self.sources:
                due = self._next_poll_at.get(src)
                if (due is None or now_monotonic >= due) and src not in self._in_flight:
                    self._next_poll_at[src] = now_monotonic + self.interval_s
                    self._in_flight.add(src)
                    to_refresh.append((src, gen))
            if self.background:
                snapshot = {
                    s: deepcopy(v) for s in self.sources if isinstance((v := self._cached_overlays.get(s)), dict)
                }
            else:
                snapshot = {}

        if to_refresh:
            if self.background:
                def _bg_worker(items: list[tuple[str, int]]) -> None:
                    for src_name, item_gen in items:
                        self._execute_and_commit(src_name, item_gen)

                threading.Thread(
                    target=_bg_worker, args=(to_refresh,), name="am-online-quota-refresh", daemon=True,
                ).start()
                return snapshot
            for src_name, item_gen in to_refresh:
                self._execute_and_commit(src_name, item_gen)

        with self._cond:
            return {
                s: deepcopy(v) for s in self.sources if isinstance((v := self._cached_overlays.get(s)), dict)
            }

    def enrich_usage_summary(self, local_summary: dict | None, now_monotonic: float) -> dict | None:
        with self._lock:
            is_active = self.enabled and bool(self.sources)
        if not is_active:
            return deepcopy(local_summary) if local_summary is not None else None
        overlays = self.poll_overlays(now_monotonic)
        now_dt = datetime.fromtimestamp(float(self.clock()), tz=timezone.utc)
        return merge_local_and_online_usage(local_summary, overlays, now=now_dt)
