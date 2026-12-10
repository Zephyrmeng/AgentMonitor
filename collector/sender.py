"""Single outbound POST worker. Only status codes enter the retry state machine."""
import argparse
import http.client
import json
import os
from pathlib import Path
import ssl
import stat
import time
from urllib.parse import urlsplit

from shared.protocol import (
    DISPLAY_FIELDS,
    TELEMETRY_FIELDS,
    TELEMETRY_ONLY_SOURCES,
    has_usage_extensions_event,
    strip_display_fields_event,
    strip_telemetry_fields_event,
    strip_usage_extensions_event,
)
from ._relay_sources import RelaySources
from .outbox import Outbox
from .telemetry_loop import TelemetryLoop
from .usage_probe import resolve_codex_dir

_MAX_ENDPOINT_OVERRIDE_BYTES = 1024
_MAX_SECRET_FILE_BYTES = 4096


def _is_posix_uid_capable() -> bool:
    return os.name == "posix" and hasattr(os, "getuid")


def read_private_secret_file(path: Path | str) -> str:
    """Read a 0600 regular non-symlink credential file on a single fd."""
    posix_uid = _is_posix_uid_capable()
    if not posix_uid:
        try:
            lst = os.lstat(path)
        except OSError as exc:
            raise ValueError("Cannot safely open write credential file") from exc
        if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
            raise ValueError("Unsafe write credential file permissions, ownership, or size (require 0600 regular file)")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError("Cannot safely open write credential file") from exc
    fh = None
    try:
        st = os.fstat(fd)
        bad_posix = posix_uid and (st.st_uid != os.getuid() or bool(st.st_mode & 0o077))
        if not stat.S_ISREG(st.st_mode) or bad_posix or st.st_size > _MAX_SECRET_FILE_BYTES:
            raise ValueError("Unsafe write credential file permissions, ownership, or size (require 0600 regular file)")
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(_MAX_SECRET_FILE_BYTES + 1)
    finally:
        if fh is None:
            os.close(fd)
    if len(raw) > _MAX_SECRET_FILE_BYTES:
        raise ValueError("Oversized write credential file")
    token = raw.decode("utf-8").strip()
    if not token:
        raise ValueError("Empty write credential file")
    return token


def _has_control_or_unsafe_char(value):
    return any(
        c.isspace() or c in ("\\", "?", "#")
        or ord(c) < 0x20 or ord(c) == 0x7F or 0x80 <= ord(c) <= 0x9F
        for c in value
    )


def validate_endpoint(endpoint):
    if not isinstance(endpoint, str) or not endpoint or _has_control_or_unsafe_char(endpoint):
        raise ValueError("Expected HTTPS or local test HTTP endpoint")
    url = urlsplit(endpoint)
    try:
        port = url.port
    except ValueError as exc:
        raise ValueError("Invalid endpoint port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Invalid endpoint port")
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.password is not None or "@" in url.netloc or url.query or url.fragment
            or (url.scheme == "http" and url.hostname not in ("localhost", "127.0.0.1", "::1"))):
        raise ValueError("Expected HTTPS or local test HTTP endpoint")
    return url


def resolve_endpoint(cli_endpoint, db_path):
    """Allow an optional private 0600 relay-endpoint file beside outbox.sqlite to override --endpoint."""
    validate_endpoint(cli_endpoint)
    if not db_path or str(db_path) == ":memory:":
        return cli_endpoint
    override = Path(db_path).parent / "relay-endpoint"
    try:
        ov_lstat = os.lstat(override)
    except FileNotFoundError:
        return cli_endpoint
    except (OSError, ValueError) as exc:
        raise ValueError("Cannot inspect relay-endpoint override") from exc

    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    if _is_posix_uid_capable():
        uid = os.getuid()
        dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            dir_fd = os.open(override.parent, dir_flags)
        except (OSError, ValueError) as exc:
            raise ValueError("Unsafe relay-endpoint parent directory") from exc
        try:
            parent_st = os.fstat(dir_fd)
            if not stat.S_ISDIR(parent_st.st_mode) or parent_st.st_uid != uid or parent_st.st_mode & 0o022:
                raise ValueError("Unsafe relay-endpoint parent directory permissions")
            try:
                fd = os.open(override.name, file_flags, dir_fd=dir_fd)
            except OSError as exc:
                raise ValueError("Unsafe relay-endpoint override") from exc
            fh = None
            try:
                st = os.fstat(fd)
                if (not stat.S_ISREG(st.st_mode) or st.st_uid != uid
                        or st.st_mode & 0o077 or st.st_size > _MAX_ENDPOINT_OVERRIDE_BYTES):
                    raise ValueError("Unsafe relay-endpoint override ownership, permissions, or size")
                fh = os.fdopen(fd, "rb")
                with fh:
                    raw = fh.read(_MAX_ENDPOINT_OVERRIDE_BYTES + 1)
            finally:
                if fh is None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
        finally:
            try:
                os.close(dir_fd)
            except OSError:
                pass
    else:
        try:
            parent_lst = os.lstat(override.parent)
        except (OSError, ValueError) as exc:
            raise ValueError("Unsafe relay-endpoint parent directory") from exc
        if stat.S_ISLNK(parent_lst.st_mode) or not stat.S_ISDIR(parent_lst.st_mode):
            raise ValueError("Unsafe relay-endpoint parent directory")
        if stat.S_ISLNK(ov_lstat.st_mode) or not stat.S_ISREG(ov_lstat.st_mode):
            raise ValueError("Unsafe relay-endpoint override")
        try:
            fd = os.open(override, file_flags)
        except OSError as exc:
            raise ValueError("Unsafe relay-endpoint override") from exc
        fh = None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_ENDPOINT_OVERRIDE_BYTES:
                raise ValueError("Unsafe relay-endpoint override ownership, permissions, or size")
            fh = os.fdopen(fd, "rb")
            with fh:
                raw = fh.read(_MAX_ENDPOINT_OVERRIDE_BYTES + 1)
        finally:
            if fh is None:
                try:
                    os.close(fd)
                except OSError:
                    pass

    if len(raw) > _MAX_ENDPOINT_OVERRIDE_BYTES:
        raise ValueError("Oversized relay-endpoint override")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Invalid UTF-8 in relay-endpoint override") from exc
    raw_lines = [line.rstrip("\r") for line in text.split("\n")]
    lines = [line.strip(" \t") for line in raw_lines if line.strip(" \t")]
    if len(lines) != 1:
        raise ValueError("Expected single endpoint URL in relay-endpoint override")
    validate_endpoint(lines[0])
    return lines[0]


_MAX_BATCH_BYTES = 1536 * 1024


def _wire_bytes(value):
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def _bounded_prefix(batch):
    # Include the wrapper, the larger boolean spelling and array separators.
    size = len(_wire_bytes({"events": [], "drain_more": False}))
    for index, event in enumerate(batch):
        size += len(_wire_bytes(event)) + int(index > 0)
        if size > _MAX_BATCH_BYTES:
            return max(1, index)
    return len(batch)


def http_transport(endpoint, bearer=None):
    url = validate_endpoint(endpoint)
    hostname = url.hostname
    port = url.port
    path = url.path or "/"
    is_https = url.scheme == "https"
    timeout = 10 if is_https else 5
    ssl_context = ssl.create_default_context() if is_https else None
    headers = {"Content-Type": "application/json"}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer

    def post(event):
        if is_https:
            conn = http.client.HTTPSConnection(hostname, port, timeout=timeout, context=ssl_context)
        else:
            conn = http.client.HTTPConnection(hostname, port, timeout=timeout)
        try:
            conn.request("POST", path, _wire_bytes(event), headers)
            return conn.getresponse().status
        finally:
            conn.close()
    return post


def _has_usage_extensions(batch):
    return any(has_usage_extensions_event(event) for event in batch)


def _has_telemetry_extensions(batch):
    return any(
        any(k in event["payload"] for k in (*TELEMETRY_FIELDS, "usage_summary"))
        or event["payload"].get("source") in TELEMETRY_ONLY_SOURCES
        for event in batch
    )


class Sender:
    def __init__(self, outbox, post, heartbeat_interval=30, *, batch_size=64,
                 clock=time.time, monotonic=time.monotonic,
                 enable_telemetry=False, usage_probe=None, usage_interval=60.0,
                 liveness_probe=None, liveness_interval=30.0,
                 stale_grace_seconds=45.0, codex_dir=None, state_dir=None,
                 online_quota_enabled=False, online_quota_sources=(),
                 online_quota_interval_s=300.0, kimi_api_key_provider=None, destination=""):
        if heartbeat_interval <= 0:
            raise ValueError("Invalid heartbeat interval")
        if type(batch_size) is not int or not 1 <= batch_size <= 256:
            raise ValueError("Invalid batch size (expected 1..256)")
        self.batch_size = batch_size
        self.outbox, self.post = outbox, post
        self.relay_sources = RelaySources(outbox, destination)
        self.clock, self.monotonic = clock, monotonic
        self.interval, self.next_heartbeat = heartbeat_interval, monotonic()
        resolved_codex_dir = codex_dir if codex_dir is not None else resolve_codex_dir()
        self.telemetry = TelemetryLoop(
            enable_default_probes=enable_telemetry,
            usage_probe=usage_probe,
            usage_interval=usage_interval,
            liveness_probe=liveness_probe,
            liveness_interval=liveness_interval,
            stale_grace_seconds=stale_grace_seconds,
            codex_dir=resolved_codex_dir,
            state_dir=state_dir,
            online_quota_enabled=online_quota_enabled,
            online_quota_sources=online_quota_sources,
            online_quota_interval_s=online_quota_interval_s,
            kimi_api_key_provider=kimi_api_key_provider,
            clock=clock,
        )

    def tick(self):
        """Send one FIFO batch, retrying without telemetry/display metadata on older V1 relays."""
        pending = self.prepare_batch()
        if pending is None:
            return False
        batch, has_more, failures = pending
        for candidate in self.delivery_attempts(batch):
            status = self.post_once(candidate, has_more)
            if status != 422:
                break
        return self.complete_batch(batch, failures, status, candidate)

    def prepare_batch(self):
        tick = self.monotonic()
        self.telemetry.sweep_stale_codex(self.outbox, tick)
        if tick >= self.next_heartbeat:
            hb_payload = self.telemetry.heartbeat_payload(tick)
            try:
                self.outbox.emit("collector.heartbeat", hb_payload)
            except ValueError:
                self.telemetry.invalidate_usage_cache()
                self.outbox.emit("collector.heartbeat", {"status": "alive"})
            self.next_heartbeat = tick + self.interval
        failures, deadline = self.outbox.retry_state()
        if self.clock() < deadline:
            return None
        batch, has_more = self.outbox.peek_batch(self.batch_size)
        if not batch:
            return None
        size = _bounded_prefix(batch)
        return batch[:size], has_more or size < len(batch), failures

    def delivery_attempts(self, batch):
        """Advance on the SQLite owner thread only after the previous form got a 422."""
        candidate = self.relay_sources.project(batch)
        self.relay_sources.reserve(candidate)
        yield candidate
        if _has_usage_extensions(candidate):
            candidate = [strip_usage_extensions_event(event) for event in candidate]
            yield candidate
        if _has_telemetry_extensions(candidate):
            unknown_sources = {ev["payload"]["source"] for ev in candidate
                               if "source" in ev["payload"] and ev["payload"].get("run_id") not in self.relay_sources.bound}
            if len(unknown_sources) > 1:
                return  # Isolate a FIFO prefix before negotiating unrelated sources.
            if self.relay_sources.missing_native_acks and unknown_sources & TELEMETRY_ONLY_SOURCES:
                # Older outboxes only remembered downgraded ACKs. A metadata
                # rejection alone cannot establish that this source is unsupported.
                bare = [strip_display_fields_event(strip_telemetry_fields_event(ev, compat_source=False))
                        for ev in candidate]
                if bare != candidate:
                    yield bare
            self.relay_sources.reject()
            projected = self.relay_sources.downgrade(candidate)
            self.relay_sources.reserve(projected)
            # A new unsupported source need not strip a published run's
            # failure reason or another event's quota from the same batch.
            if self.relay_sources.bound:
                selective = [old if old["payload"].get("source") == new["payload"].get("source") else new
                             for old, new in zip(candidate, projected)]
                if selective != candidate and selective != projected:
                    yield selective
            if projected != candidate:
                candidate = projected
                yield candidate
        if any(k in e["payload"] for e in candidate for k in DISPLAY_FIELDS):
            candidate = [strip_display_fields_event(event) for event in candidate]
            yield candidate
        if len(candidate) == 1:
            retry = self.relay_sources.retry_single_native(candidate[0])
            if retry is not None:
                yield [retry]

    def post_once(self, batch, has_more, *, keep_sending=lambda: True):
        """Network-only phase. Safe to run away from the SQLite owner thread."""
        if not keep_sending():
            return 0
        try:
            return self.post({"events": batch, "drain_more": has_more})
        except (OSError, http.client.HTTPException):
            return 0

    def complete_batch(self, batch, failures, status, delivered):
        if 200 <= status < 300:
            with self.outbox.transaction():
                self.relay_sources.confirm(delivered, self.clock())
                self.outbox.remove_acknowledged(event["event_id"] for event in batch)
            return True
        if 400 <= status < 500 and status != 408:
            self.relay_sources.reject()
        if status == 413 or (status == 422 and len(batch) > 1):
            with self.outbox.transaction():
                if len(batch) == 1:
                    self.outbox.quarantine_oversize(batch[0]["event_id"])
                else:
                    self.outbox.limit_flight(len(batch) // 2)
            return True  # Immediate FIFO retry, including after a sender restart.
        delay = min(300, 2 ** min(failures, 9))
        self.outbox.defer(self.clock() + delay, failures + 1)
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--install-id", help="Installation identifier reported in launchd arguments")
    parser.add_argument("--db", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--heartbeat-interval", type=float, default=30)
    parser.add_argument("--max-queue-size", type=int, default=4096)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--usage-interval", type=float, default=60.0)
    parser.add_argument("--liveness-interval", type=float, default=30.0)
    parser.add_argument("--stale-grace-seconds", type=float, default=45.0)
    parser.add_argument("--codex-dir", default=None)
    parser.add_argument("--disable-telemetry", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    credential = os.environ.get("AGENT_MONITOR_WRITE_BEARER_FILE")
    bearer = read_private_secret_file(credential) if credential else os.environ.get("AGENT_MONITOR_WRITE_BEARER")
    endpoint = resolve_endpoint(args.endpoint, args.db)
    post = http_transport(endpoint, bearer)
    with Outbox(args.db, args.max_queue_size, timeout=2) as queue:
        sender = Sender(
            queue,
            post,
            args.heartbeat_interval,
            destination=endpoint,
            batch_size=args.batch_size,
            enable_telemetry=not args.disable_telemetry,
            usage_interval=args.usage_interval,
            liveness_interval=args.liveness_interval,
            stale_grace_seconds=args.stale_grace_seconds,
            codex_dir=args.codex_dir if args.codex_dir is not None else resolve_codex_dir(),
        )
        while True:
            if not sender.tick():
                time.sleep(min(0.25, args.heartbeat_interval))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Collector sender stopped; check the local database and endpoint configuration.") from None
