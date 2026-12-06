"""Read-only HTTPS/WSS verification tool for a deployed Agent Monitor V1 relay."""
import argparse
import asyncio
import json
import math
import os
from pathlib import Path
import ssl
import stat
import sys
from urllib.parse import urlsplit

import httpx
import websockets

_MAX_TOKEN_FILE_BYTES = 4096


class _NoRedirectConnect(websockets.connect):
    def process_redirect(self, exc: Exception):
        return exc


def _has_control_or_unsafe_char(value: str) -> bool:
    return any(
        c.isspace() or c in ("\\", "?", "#")
        or ord(c) < 0x20 or ord(c) == 0x7F or 0x80 <= ord(c) <= 0x9F
        for c in value
    )


def validate_relay_origin(raw_url: str) -> str:
    if not isinstance(raw_url, str):
        raise ValueError("Invalid relay URL")
    cleaned = raw_url.strip(" \t\r\n")
    if not cleaned or _has_control_or_unsafe_char(cleaned):
        raise ValueError("Invalid relay URL")
    url = urlsplit(cleaned)
    scheme = url.scheme.lower()
    host = url.hostname
    try:
        port = url.port
    except ValueError as exc:
        raise ValueError("Invalid relay port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Invalid relay port")
    loopback = scheme == "http" and host in ("127.0.0.1", "localhost", "::1")
    if (scheme != "https" and not loopback) or not host:
        raise ValueError("Expected https://<host> (or loopback http://127.0.0.1:<port> for local test)")
    if url.username is not None or url.password is not None or "@" in url.netloc:
        raise ValueError("Relay URL must not include credentials")
    if url.path not in ("", "/") or url.query or url.fragment:
        raise ValueError("Relay origin must be root path without subpath, query, or fragment")
    formatted_host = f"[{host}]" if ":" in host else host
    port_suffix = f":{port}" if port is not None else ""
    return f"{scheme}://{formatted_host}{port_suffix}"


def _read_bounded_token_file(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError("Cannot open token file") from exc
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_TOKEN_FILE_BYTES:
            raise ValueError("Token file must be a small regular file")
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(_MAX_TOKEN_FILE_BYTES + 1)
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > _MAX_TOKEN_FILE_BYTES:
        raise ValueError("Token file too large")
    try:
        return raw.decode("utf-8").strip(" \t\r\n")
    except UnicodeDecodeError as exc:
        raise ValueError("Token file must be UTF-8") from exc


def load_viewer_token(token_file: str | None) -> str:
    if token_file:
        token = _read_bounded_token_file(Path(token_file))
    else:
        token = os.environ.get("AGENT_MONITOR_VIEWER_TOKEN", "").strip(" \t\r\n")
    # Align with Android RelayConfig.parse: visible ASCII 33..126 only.
    if not token or any(not (33 <= ord(c) <= 126) for c in token):
        raise ValueError("Provide a valid printable ASCII viewer token via --token-file or AGENT_MONITOR_VIEWER_TOKEN")
    return token


def _assert(condition: bool, message: str):
    if not condition:
        raise RuntimeError(message)


async def verify_wss(origin: str, viewer_token: str, timeout: float) -> dict:
    origin = validate_relay_origin(origin)
    ws_origin = ("wss://" + origin[len("https://"):]) if origin.startswith("https://") else (
        "ws://" + origin[len("http://"):]
    )
    ws_url = f"{ws_origin}/ws/v1/stream"
    headers = {
        "Authorization": f"Bearer {viewer_token}",
        "X-Agent-Monitor-Features": "display_titles",
    }
    ssl_ctx = ssl.create_default_context() if ws_origin.startswith("wss://") else None
    async with _NoRedirectConnect(
        ws_url,
        additional_headers=headers,
        ssl=ssl_ctx,
        proxy=None,
        open_timeout=timeout,
        close_timeout=timeout,
    ) as ws:
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        frame = json.loads(raw)
        _assert(frame.get("type") == "snapshot", f"Expected initial snapshot frame, got {frame.get('type')!r}")
        snapshot = frame.get("snapshot")
        _assert(isinstance(snapshot, dict) and "snapshot_version" in snapshot, "Invalid snapshot frame body")
        return snapshot


def verify_relay(origin: str, viewer_token: str, *, timeout: float = 10.0) -> dict:
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Timeout must be a finite positive number")
    if not isinstance(viewer_token, str) or not viewer_token or any(not (33 <= ord(c) <= 126) for c in viewer_token):
        raise ValueError("Invalid viewer token format")
    origin = validate_relay_origin(origin)
    viewer_headers = {
        "Authorization": f"Bearer {viewer_token}",
        "X-Agent-Monitor-Features": "display_titles",
    }
    with httpx.Client(base_url=origin, timeout=timeout, follow_redirects=False, trust_env=False) as client:
        # 1. Anonymous /healthz returns exact minimal liveness without leaking metadata
        health = client.get("/healthz")
        _assert(health.status_code == 200, f"GET /healthz expected 200, got {health.status_code}")
        _assert("no-store" in health.headers.get("cache-control", "").lower(),
                "GET /healthz missing Cache-Control: no-store")
        health_vary = {t.strip().lower() for t in health.headers.get("vary", "").split(",")}
        _assert("authorization" in health_vary, "GET /healthz missing Vary: Authorization")
        health_body = health.json()
        _assert(
            isinstance(health_body, dict) and set(health_body) == {"status", "read_only"}
            and health_body.get("status") == "ok" and health_body.get("read_only") is True,
            "Anonymous GET /healthz must return exact {'status':'ok','read_only':true}",
        )

        # 1b. Authenticated /healthz returns detailed authority diagnostics
        auth_health = client.get("/healthz", headers=viewer_headers)
        _assert(auth_health.status_code == 200, f"Authenticated GET /healthz expected 200, got {auth_health.status_code}")
        _assert("no-store" in auth_health.headers.get("cache-control", "").lower(),
                "Authenticated GET /healthz missing Cache-Control: no-store")
        auth_health_vary = {t.strip().lower() for t in auth_health.headers.get("vary", "").split(",")}
        _assert("authorization" in auth_health_vary, "Authenticated GET /healthz missing Vary: Authorization")
        auth_health_body = auth_health.json()
        auth_health_authority = auth_health_body.get("authority_id")
        _assert(
            auth_health_body.get("status") == "ok" and auth_health_body.get("read_only") is True
            and isinstance(auth_health_authority, str) and bool(auth_health_authority),
            "Authenticated GET /healthz invalid body",
        )

        # 2. Unauthenticated snapshot rejected with 401
        unauth = client.get("/api/v1/snapshot")
        _assert(unauth.status_code == 401, f"Unauthenticated /api/v1/snapshot expected 401, got {unauth.status_code}")

        # 3. Authenticated viewer snapshot succeeds without redirect
        snap_resp = client.get("/api/v1/snapshot", headers=viewer_headers)
        _assert(snap_resp.status_code == 200, f"GET /api/v1/snapshot expected 200, got {snap_resp.status_code}")
        snap = snap_resp.json()
        _assert(snap.get("read_only") is True and snap.get("protocol_version") == 1,
                "Snapshot missing read_only=true or protocol_version=1")
        snap_authority = snap.get("authority_id")
        _assert(isinstance(snap_authority, str) and bool(snap_authority),
                "Snapshot missing valid authority_id")
        _assert(auth_health_authority == snap_authority,
                "Authenticated /healthz authority_id does not match snapshot authority_id")
        vary_tokens = {token.strip().lower() for token in snap_resp.headers.get("vary", "").split(",")}
        _assert("x-agent-monitor-features" in vary_tokens,
                "Snapshot response missing Vary: X-Agent-Monitor-Features")

        # 4. Control endpoint strictly blocked (403 READ_ONLY_V1)
        cmd_resp = client.post("/api/v1/commands", headers=viewer_headers, json={"action": "noop"})
        _assert(cmd_resp.status_code == 403 and cmd_resp.json().get("error") == "READ_ONLY_V1",
                f"POST /api/v1/commands expected 403 READ_ONLY_V1, got {cmd_resp.status_code}")

        # 5. Viewer token cannot write to /api/v1/events
        write_resp = client.post("/api/v1/events", headers=viewer_headers, json={})
        _assert(write_resp.status_code == 403, f"Viewer POST /api/v1/events expected 403, got {write_resp.status_code}")

    # 6. WSS live stream handshake + initial snapshot frame (redirects and proxy disabled)
    ws_snap = asyncio.run(verify_wss(origin, viewer_token, timeout))
    _assert(ws_snap.get("authority_id") == snap_authority,
            "WSS authority_id does not match REST snapshot authority_id")

    tls_verified = origin.startswith("https://")
    return {
        "origin": origin,
        "authority_id": snap_authority,
        "snapshot_version": snap.get("snapshot_version"),
        "link_health": snap.get("link_health"),
        "total_runs": len(snap.get("runs", [])),
        "ws_verified": True,
        "tls_verified": tls_verified,
        "wss_verified": tls_verified,
        "read_only_verified": True,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify HTTPS/WSS connectivity and V1 read-only invariants.")
    parser.add_argument("origin", help="Relay origin, e.g. https://monitor.example.com")
    parser.add_argument("--token-file", help="Path to a local file containing the viewer bearer token")
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args(argv)
    token = None
    try:
        token = load_viewer_token(args.token_file)
        summary = verify_relay(args.origin, token, timeout=args.timeout)
    except Exception as exc:
        msg = str(exc)
        if token:
            msg = msg.replace(token, "[REDACTED]")
        print(f"FAIL: {msg}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
