"""Diagnostic text/structure redactor and bounded fail-open hooks-errors.log storage."""
from __future__ import annotations

from datetime import datetime, timezone
import json, os, re, stat, tempfile, time
from pathlib import Path
from platform_adapters.locks import RoutingLock

HOOK_ERRORS_FILENAME = "hooks-errors.log"
MAX_HOOK_ERROR_LINES = 200
_MAX_LOG_READ_BYTES = 512 * 1024
_SAFE_IDENT_RE = re.compile(r"[^A-Za-z0-9_.:-]+")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")

_CRED_KEY_PAT = (
    r"[A-Za-z0-9_.-]*?(?:api[_-]?key|csrf[_-]?token|ipc[_-]?bearer|pairing[_-]?secret|"
    r"access[_-]?token|refresh[_-]?token|client[_-]?secret|auth[_-]?token|hub[_-]?token|"
    r"write[_-]?token|viewer[_-]?token|secret|token|bearer|passwd|password)\b"
)

_SECRET_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----|"
                r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[^\r\n]*"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)(?!\[REDACTED\]@)([^/\s@\"'<>]+)@"), r"\1[REDACTED]@"),
    (re.compile(r"([?&](?:[A-Za-z0-9_.-]*?(?:token|key|secret|password|passwd|sig|signature|auth|bearer)|access_token)=)(?!\[REDACTED)([^&#\s\"'`\)\]}>]+)", re.I), r"\1[REDACTED]"),
    (re.compile(r"\b(Authorization\s*:\s*(?:Bearer|Basic|Token)\s+)(?!\[REDACTED)[^\s\"',;}\])]+", re.I), r"\1[REDACTED]"),
    (re.compile(r"\b(Bearer\s+)(?!\[REDACTED)[A-Za-z0-9._~+/=-]{4,}", re.I), r"\1[REDACTED]"),
    (re.compile(r"\b(Basic\s+)(?!\[REDACTED)(?![a-z]+\b)[A-Za-z0-9._~+/=-]{4,}"), r"\1[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{2,}(?:\.[A-Za-z0-9_-]{2,})?"), "[REDACTED_JWT]"),
    (re.compile(r"(?<![A-Za-z0-9])(?:am[cv]_[A-Za-z0-9._~+/=-]{3,}|am[cv]1-[A-Za-z0-9._~+/=-]{3,}|sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_]{8,}|github_pat_[A-Za-z0-9_]{10,}|AIza[0-9A-Za-z_-]{16,}|AKIA[0-9A-Z]{12,}|glpat-[A-Za-z0-9_-]{8,}|xox[baprs]-[A-Za-z0-9-]{8,}|npm_[A-Za-z0-9]{8,}|hf_[A-Za-z0-9]{8,}|pypi-[A-Za-z0-9_-]{8,})"), "[REDACTED_TOKEN]"),
    (re.compile(r"""(["']?\b""" + _CRED_KEY_PAT + r"""["']?\s*[:=]\s*["'])"""
                r"""(?!\[REDACTED)([^"'\r\n]+)(["'])""", re.I), r"\1[REDACTED]\3"),
    (re.compile(r"""(["']?\b""" + _CRED_KEY_PAT + r"""["']?\s*[:=]\s*)"""
                r"""(?!\[REDACTED|["'\[{]|(?:true|false|null|none)\b|\d+(?=[\s"',;}\])]|$))([^\s"',;}\])]+)""", re.I),
     r"\1[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}\b"), "[REDACTED_EMAIL]"),
)

_PATH_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:/private)?/var/folders/[^/\s\"'`\)\]}>]+/[^/\s\"'`\)\]}>]+/[A-Za-z]"
                r"(?:/pytest-of-[^/\s\"'`\)\]}>]+(?:/pytest-\d+(?:/[^/\s\"'`\)\]}>]+)?)?)?|"
                r"(?:/private)?/var/folders(?:/[^/\s\"'`\)\]}>]+){1,3}"), "<TMP>"),
    (re.compile(r"(?:/private)?/tmp/pytest-of-[^/\s\"'`\)\]}>]+(?:/pytest-\d+(?:/[^/\s\"'`\)\]}>]+)?)?"), "<TMP>"),
    (re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"'`\)\]}>]+[\\/]+AppData[\\/]+Local"
                r"[\\/]+Temp(?:[\\/]+pytest-of-[^\\/\s\"'`\)\]}>]+"
                r"(?:[\\/]+pytest-\d+(?:[\\/]+[^\\/\s\"'`\)\]}>]+)?)?)?", re.I), "<TMP>"),
    (re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"'`\)\]}>]+", re.I), "~"),
    (re.compile(r"/(?:Users|home)/[^/\s\"'`\)\]}>]+"), "~"),
    (re.compile(r"pytest-of-[^/\\\s\"'`\)\]}>]+"), "<TMP>"),
)


def _path_variants(raw_path: str | Path) -> list[str]:
    out: list[str] = []
    try:
        p = Path(raw_path)
        candidates = [str(p)]
        try:
            candidates.append(str(p.resolve()))
        except OSError:
            pass
        for cleaned in (v.rstrip("/\\") for v in candidates):
            if len(cleaned) > 1:
                out.extend((cleaned, cleaned.replace("\\", "\\\\")) if "\\" in cleaned else (cleaned,))
    except Exception:
        pass
    return out


def _apply_path_redactions(value: str, extra_paths: tuple[str | Path, ...]) -> str:
    repl_map: dict[str, str] = {}
    home_variants: set[str] = set()
    for getter, token in ((Path.home, "~"), (tempfile.gettempdir, "<TMP>")):
        try:
            for variant in _path_variants(getter()):
                if token == "~":
                    home_variants.add(variant)
                    repl_map[variant] = "~"
                else:
                    repl_map.setdefault(variant, "<TMP>")
        except Exception:
            pass
    for ep in extra_paths:
        if ep is not None and ep != "":
            for variant in _path_variants(ep):
                repl_map[variant] = "~" if variant in home_variants else "<TMP>"
    for src in sorted(repl_map, key=len, reverse=True):
        if src in value:
            value = value.replace(src, repl_map[src])
    for pattern, repl in _PATH_RULES:
        value = pattern.sub(repl, value)
    return value


def redact_diagnostic_text(text: object, *, extra_paths: tuple[str | Path, ...] = ()) -> str:
    if text is None:
        return ""
    value = _CTRL_RE.sub("", text if isinstance(text, str) else str(text))
    if not value:
        return ""
    for pattern, repl in _SECRET_RULES:
        value = pattern.sub(repl, value)
    return _apply_path_redactions(value, extra_paths)


def redact_diagnostic_structure(obj: object, *, extra_paths: tuple[str | Path, ...] = ()) -> object:
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, (str, Path)):
        return redact_diagnostic_text(str(obj), extra_paths=extra_paths)
    if isinstance(obj, dict):
        return {(redact_diagnostic_text(k, extra_paths=extra_paths) if isinstance(k, str) else k):
                redact_diagnostic_structure(v, extra_paths=extra_paths) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        items = [redact_diagnostic_structure(item, extra_paths=extra_paths) for item in obj]
        return tuple(items) if isinstance(obj, tuple) else items
    return redact_diagnostic_text(str(obj), extra_paths=extra_paths)


def _safe_token(raw: object, fallback: str = "unknown") -> str:
    return _SAFE_IDENT_RE.sub("_", str(raw or "").strip()).strip("_")[:64] or fallback


def _read_regular_nofollow(path: Path, max_bytes: int = _MAX_LOG_READ_BYTES) -> bytes | None:
    try:
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    fh = None
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return None
        fh = os.fdopen(fd, "rb")
        with fh:
            if fst.st_size > max_bytes:
                fh.seek(fst.st_size - max_bytes)
            return fh.read(max_bytes)
    except OSError:
        return None
    finally:
        if fh is None:
            try:
                os.close(fd)
            except OSError:
                pass


def append_hook_error(data_dir: Path | str, *, source: str, stage: str, category: str, summary: str = "") -> None:
    """Fail-open append of a single redacted JSON error record with 200-line rotation (0600)."""
    try:
        root = Path(data_dir)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        log_path = root / HOOK_ERRORS_FILENAME
        try:
            st = log_path.lstat()
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                return
        except FileNotFoundError:
            pass
        entry = json.dumps({
            "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "source": _safe_token(source), "stage": _safe_token(stage), "category": _safe_token(category),
            "summary": " ".join(redact_diagnostic_text(summary, extra_paths=(root,)).split())[:160],
        }, ensure_ascii=False, separators=(",", ":"))
        with RoutingLock(root / "hooks-errors.lock", timeout=0.15):
            raw = _read_regular_nofollow(log_path)
            lines = [ln for ln in (raw.decode("utf-8", errors="replace").splitlines() if raw else ()) if ln.strip()]
            if raw and len(raw) >= _MAX_LOG_READ_BYTES and lines:
                lines = lines[1:]
            payload = ("\n".join([*lines, entry][-MAX_HOOK_ERROR_LINES:]) + "\n").encode("utf-8")
            fd, tmp_name = tempfile.mkstemp(prefix=".hooks-errors.", dir=root)
            tmp_path = Path(tmp_name)
            try:
                if hasattr(os, "fchmod"):
                    os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
                os.replace(tmp_path, log_path)
                if os.name == "posix":
                    os.chmod(log_path, 0o600)
            finally:
                tmp_path.unlink(missing_ok=True)
    except BaseException:
        return


def read_recent_hook_errors(data_dir: Path | str, *, within_seconds: float = 86400.0, now: float | None = None) -> list[dict]:
    """Read and filter recent hook errors safely using O_NOFOLLOW."""
    try:
        root = Path(data_dir)
        raw = _read_regular_nofollow(root / HOOK_ERRORS_FILENAME)
        if not raw:
            return []
        cutoff = (time.time() if now is None else float(now)) - max(0.0, float(within_seconds))
        results: list[dict] = []
        for line in raw.decode("utf-8", errors="replace").splitlines()[-MAX_HOOK_ERROR_LINES:]:
            if not line.strip().startswith("{"):
                continue
            try:
                doc = json.loads(line)
                ts_raw = doc.get("ts") if isinstance(doc, dict) else None
                if not isinstance(ts_raw, str):
                    continue
                dt = datetime.fromisoformat(ts_raw[:-1] + "+00:00" if ts_raw.endswith("Z") else ts_raw)
                if (dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)).timestamp() >= cutoff:
                    redacted = redact_diagnostic_structure(doc, extra_paths=(root,))
                    if isinstance(redacted, dict):
                        results.append(redacted)
            except (ValueError, OverflowError, OSError):
                continue
        return results
    except Exception:
        return []
