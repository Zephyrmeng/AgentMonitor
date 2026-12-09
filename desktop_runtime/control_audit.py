"""Append-only control audit log: redacted, fsync-per-record, O_NOFOLLOW, 0600 rotation."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import stat
import threading

from collector.redactor import sanitize_display_text
from ._diag_redactor import redact_diagnostic_structure, redact_diagnostic_text

_AUDIT_FILENAME = "control-audit.jsonl"
_ARCHIVE_PREFIX = "control-audit."
_MAX_TEXT = 4096
_MAX_READ_BYTES = 16 * 1024 * 1024
_POSIX = os.name == "posix"


class AuditUnavailableError(RuntimeError):
    """Raised when the audit log cannot be trusted for a durable write."""


def _text(value: object) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def sanitize_audit_text(text: str) -> str:
    """Redact credentials, tokens and local paths from one audit string."""
    return redact_diagnostic_text(_text(text))[:_MAX_TEXT]


def sanitize_audit_payload(obj: object) -> object:
    """Recursively redact an audit record while preserving its JSON shape."""
    return redact_diagnostic_structure(obj)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class ControlAuditLog:
    """Durable control audit writer with strict path, ownership and permission checks."""

    def __init__(self, data_dir: Path | str, *, max_entries: int = 2000, max_archives: int = 5) -> None:
        self.root = Path(data_dir)
        self.path = self.root / _AUDIT_FILENAME
        self.max_entries = max(1, int(max_entries))
        self.max_archives = max(0, int(max_archives))
        self._lock = threading.RLock()
        self._count = 0
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise AuditUnavailableError("Audit directory is unavailable") from exc
        with self._lock:
            self._verify_root()
            self._count = self._count_entries()

    @staticmethod
    def _check_stat(st: os.stat_result, *, directory: bool) -> None:
        mode = st.st_mode
        if stat.S_ISLNK(mode) or (not stat.S_ISDIR(mode) if directory else not stat.S_ISREG(mode)):
            raise AuditUnavailableError("Audit path has an unexpected type")
        if _POSIX:
            if st.st_uid != os.getuid():
                raise AuditUnavailableError("Audit path is not owned by the current user")
            forbidden_bits = 0o022 if directory else 0o077
            if (mode & forbidden_bits) != 0:
                raise AuditUnavailableError("Audit path permissions are too broad")

    def _verify_root(self) -> None:
        try:
            self._check_stat(self.root.lstat(), directory=True)
        except OSError as exc:
            raise AuditUnavailableError("Audit directory is unavailable") from exc

    def _open_root_fd(self) -> int:
        self._verify_root()
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self.root, flags)
        except OSError as exc:
            raise AuditUnavailableError("Audit directory is unavailable") from exc
        try:
            self._check_stat(os.fstat(fd), directory=True)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _open_child_fd(self, flags: int, mode: int) -> int:
        if not _POSIX:
            self._verify_root()
            try:
                fd = os.open(self.path, flags, mode)
                self._check_stat(os.fstat(fd), directory=False)
                return fd
            except OSError as exc:
                raise AuditUnavailableError("Audit file is unavailable") from exc
        dir_fd = self._open_root_fd()
        try:
            fd = os.open(_AUDIT_FILENAME, flags, mode, dir_fd=dir_fd)
        except OSError as exc:
            raise AuditUnavailableError("Audit file is unavailable") from exc
        finally:
            os.close(dir_fd)
        try:
            self._check_stat(os.fstat(fd), directory=False)
            if flags & os.O_WRONLY and hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _read_bytes(self) -> bytes:
        try:
            self.path.lstat()
        except FileNotFoundError:
            return b""
        except OSError as exc:
            raise AuditUnavailableError("Audit file is unavailable") from exc
        fd = self._open_child_fd(os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), 0)
        chunks: list[bytes] = []
        try:
            size = os.fstat(fd).st_size
            if size > _MAX_READ_BYTES:
                os.lseek(fd, size - _MAX_READ_BYTES, os.SEEK_SET)
            while True:
                chunk = os.read(fd, 1024 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
        except OSError as exc:
            raise AuditUnavailableError("Audit file is unavailable") from exc
        finally:
            os.close(fd)
        return b"".join(chunks)

    def _count_entries(self) -> int:
        return sum(1 for line in self._read_bytes().splitlines() if line.strip())

    def _rotate(self) -> None:
        try:
            st = self.path.lstat()
        except FileNotFoundError:
            self._count = 0
            return
        except OSError as exc:
            raise AuditUnavailableError("Audit file is unavailable") from exc
        self._check_stat(st, directory=False)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        archive: Path | None = None
        for seq in range(1000):
            candidate = self.root / f"{_ARCHIVE_PREFIX}{stamp}.{seq}.jsonl"
            try:
                candidate.lstat()
            except FileNotFoundError:
                archive = candidate
                break
            except OSError as exc:
                raise AuditUnavailableError("Audit archive path is unavailable") from exc
        if archive is None:
            raise AuditUnavailableError("Audit archive name space is exhausted")
        try:
            os.replace(self.path, archive)
            if _POSIX:
                os.chmod(archive, 0o600)
        except OSError as exc:
            raise AuditUnavailableError("Audit rotation failed") from exc
        self._count = 0
        self._prune_archives()

    def _prune_archives(self) -> None:
        try:
            names = [
                name for name in os.listdir(self.root)
                if name.startswith(_ARCHIVE_PREFIX) and name.endswith(".jsonl") and name != _AUDIT_FILENAME
            ]
        except OSError as exc:
            raise AuditUnavailableError("Audit directory is unavailable") from exc
        names.sort()
        for name in names[: max(0, len(names) - self.max_archives)]:
            try:
                target = self.root / name
                if stat.S_ISREG(target.lstat().st_mode):
                    target.unlink()
            except OSError:
                continue

    def _append_record(self, record: dict) -> dict:
        cleaned = sanitize_audit_payload(record)
        if not isinstance(cleaned, dict):
            raise AuditUnavailableError("Audit record is invalid")
        payload = (json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with self._lock:
            if self._count >= self.max_entries:
                self._rotate()
            fd = self._open_child_fd(
                os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600
            )
            try:
                view = memoryview(payload)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("short write")
                    view = view[written:]
                os.fsync(fd)
            except OSError as exc:
                raise AuditUnavailableError("Audit write failed") from exc
            finally:
                os.close(fd)
            self._count += 1
        return cleaned

    def append_pending(self, *, command_id: str, action_id: str, phone_id: str, kind: str, scope: str,
                       run_id: str = "", source: str = "", title: str = "", summary: str = "",
                       detail: str = "") -> str:
        """Durably record a pending control action before any side effect occurs."""
        audit_id = f"aud_{secrets.token_hex(12)}"
        # Inspect the complete title before truncation to avoid keeping credential fragments.
        safe_title = sanitize_display_text(title, max_len=120) if redact_diagnostic_text(title) == title else None
        self._append_record({
            "audit_id": audit_id, "phase": "pending", "recorded_at": _now_iso(),
            "command_id": _text(command_id), "action_id": _text(action_id),
            "phone_id": _text(phone_id), "kind": _text(kind), "scope": _text(scope),
            "run_id": _text(run_id), "source": _text(source), "title": safe_title or ("[REDACTED]" if title else ""),
        })
        return audit_id

    def append_outcome(self, audit_id: str, *, status: str, delivered: str, command_id: str = "",
                       action_id: str = "", phone_id: str = "", kind: str = "", reason: str = "") -> dict:
        """Durably record the terminal outcome of a previously audited command."""
        return self._append_record({
            "audit_id": _text(audit_id), "phase": "outcome", "recorded_at": _now_iso(),
            "status": _text(status), "delivered": _text(delivered),
            "command_id": _text(command_id), "action_id": _text(action_id),
            "phone_id": _text(phone_id), "kind": _text(kind), "reason": _text(reason),
        })

    def append_event(self, event_type: str, **fields: object) -> str:
        """Durably record a control-plane lifecycle event."""
        audit_id = f"aud_{secrets.token_hex(12)}"
        record = {
            "audit_id": audit_id, "phase": "event", "recorded_at": _now_iso(),
            "event_type": _text(event_type),
        }
        record.update({str(key): value for key, value in fields.items()})
        self._append_record(record)
        return audit_id

    def read_recent(self, limit: int = 100) -> list[dict]:
        """Return up to `limit` newest records, newest first, skipping corrupt lines."""
        count = max(1, min(500, int(limit)))
        with self._lock:
            raw = self._read_bytes()
        records: list[dict] = []
        for line in raw.decode("utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                doc = json.loads(line)
            except ValueError:
                continue
            if isinstance(doc, dict):
                records.append(doc)
        return list(reversed(records[-count:]))
