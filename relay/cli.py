"""Run the local relay or feed the V1 JSON fixtures in recorded arrival order."""

import argparse
import json
import os
from pathlib import Path
import stat

import httpx
import uvicorn

from . import create_app

_MAX_SECRET_FILE_BYTES = 16384


def read_secret_file(path_str: str, *, label: str) -> str:
    """Read a bounded UTF-8 secret file via a single fd (supports Docker /run/secrets mounts)."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path_str, flags)
    except OSError as exc:
        raise ValueError(f"Cannot read {label} file") from exc
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_SECRET_FILE_BYTES:
            raise ValueError(f"{label} file must be a regular file <= {_MAX_SECRET_FILE_BYTES} bytes")
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(_MAX_SECRET_FILE_BYTES + 1)
    except OSError as exc:
        raise ValueError(f"Cannot read {label} file") from exc
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > _MAX_SECRET_FILE_BYTES:
        raise ValueError(f"{label} file exceeds {_MAX_SECRET_FILE_BYTES} bytes")
    try:
        return raw.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label} file must be valid UTF-8") from exc


def resolve_secret(env_name: str, file_env_name: str, *, environ=None) -> str | None:
    """Resolve a credential from either ENV or ENV_FILE, rejecting ambiguous dual config."""
    env = os.environ if environ is None else environ
    raw_val = env.get(env_name)
    raw_file = env.get(file_env_name)
    if raw_val and raw_file:
        raise ValueError(f"Set only one of {env_name} or {file_env_name}, not both")
    if raw_file:
        return read_secret_file(raw_file, label=file_env_name)
    return raw_val.strip() if raw_val else None


def parse_viewer_tokens(raw: str | None) -> list[str]:
    if not raw:
        return []
    tokens: list[str] = []
    for line in raw.splitlines():
        for part in line.split(","):
            token = part.strip()
            if token:
                tokens.append(token)
    return tokens


def credential_endpoint(value: str) -> httpx.URL:
    """Validate the URL with the same parser that will send the bearer."""
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        raise ValueError("Invalid relay endpoint") from None
    if (not url.host or url.scheme not in ("http", "https") or url.userinfo
            or any(c in value for c in ("?", "#", "\\"))
            or "@" in value.split("://", 1)[-1].split("/", 1)[0]
            or (url.scheme == "http" and url.host not in ("localhost", "127.0.0.1", "::1"))):
        raise ValueError("Expected HTTPS or local test HTTP endpoint without credentials, query or fragment")
    return url


def build_write_client(url: str, token: str) -> httpx.Client:
    return httpx.Client(base_url=credential_endpoint(url), headers={"Authorization": f"Bearer {token}"},
                        trust_env=False, follow_redirects=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    serve = subparsers.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--db", default="relay/agent-monitor.sqlite")
    serve.add_argument("--normal-coalesce-seconds", type=float, default=10.0)
    serve.add_argument("--stale-after-seconds", type=int, default=90)
    replay = subparsers.add_parser("replay")
    replay.add_argument("paths", nargs="*", type=Path)
    replay.add_argument("--url", default="http://127.0.0.1:8765")
    replay.add_argument("--live", action="store_true", help="Honor fixture alert eligibility")
    args = parser.parse_args()

    try:
        collector = resolve_secret("AGENT_MONITOR_COLLECTOR_TOKEN", "AGENT_MONITOR_COLLECTOR_TOKEN_FILE")
    except ValueError as exc:
        parser.error(str(exc))
    if not collector:
        parser.error("Set AGENT_MONITOR_COLLECTOR_TOKEN or AGENT_MONITOR_COLLECTOR_TOKEN_FILE")
    if args.action == "serve":
        try:
            viewers_raw = resolve_secret("AGENT_MONITOR_VIEWER_TOKENS", "AGENT_MONITOR_VIEWER_TOKENS_FILE")
        except ValueError as exc:
            parser.error(str(exc))
        viewers = parse_viewer_tokens(viewers_raw)
        app = create_app(
            args.db, collector_token=collector, viewer_tokens=viewers,
            normal_coalesce_seconds=args.normal_coalesce_seconds,
            stale_after_seconds=args.stale_after_seconds,
        )
        # Uvicorn also logs WebSocket handshakes on its info-level error logger.
        uvicorn.run(app, host=args.host, port=args.port, workers=1,
                    access_log=False, log_level="warning")
        return

    paths = args.paths or sorted(Path("fixtures/events").glob("*.json"))
    if not paths:
        parser.error("No fixtures found")
    try:
        client = build_write_client(args.url, collector)
    except ValueError as exc:
        parser.error(str(exc))
    with client:
        for path in paths:
            events = json.loads(path.read_text(encoding="utf-8"))
            if not args.live:
                events = [{**event, "is_replay": True} for event in events]
            response = client.post("/api/v1/events", json={"events": events})
            if not response.is_success:
                parser.exit(1, f"{path.name}: relay returned HTTP {response.status_code}\n")
            counts = response.json()["results"]
            print(f"{path.name}: {len(counts)} events, {sum(r['duplicate'] for r in counts)} duplicates")


if __name__ == "__main__":
    main()
