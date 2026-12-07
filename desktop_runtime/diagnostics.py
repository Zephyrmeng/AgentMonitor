"""Privacy-preserving diagnostics and a read-only GitHub release check."""
from datetime import datetime, timezone
import http.client
import io
import json
from pathlib import Path
import re
import zipfile

from collector.redactor import sanitize_display_text
from platform_adapters.atomic_fs import atomic_write

VERSION = "0.11.0"
_RELEASES = "https://github.com/Zephyrmeng/AgentMonitor/releases"
_LATEST = "/repos/Zephyrmeng/AgentMonitor/releases/latest"
_VERSION_PATTERN = re.compile(
    r"v?(0|[1-9]\d{0,9})\.(0|[1-9]\d{0,9})\.(0|[1-9]\d{0,9})"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?", re.ASCII,
)
_BOOL_FIELDS = ("monitoring", "lan_running", "mdns_active")
_COUNT_FIELDS = ("paired_phone_count", "restart_count")
_AGENT_IDS = {
    "claude", "codex", "antigravity", "workbuddy", "kimi_code",
    "zcode", "qwen_code", "qoder", "deepseek_harness",
}


def _safe_enum(value, choices):
    value = sanitize_display_text(value, max_len=40)
    return value if value in choices else None


def export_sanitized_bundle(data_dir, output_path, status_snapshot):
    """Export operational metrics only. Free text and on-disk records can contain secrets."""
    path = Path(output_path)
    if not path.is_absolute():
        path = Path(data_dir) / path
    if path.suffix.lower() not in (".json", ".zip"):
        raise ValueError("Choose a .json or .zip diagnostics destination.")
    status = {key: status_snapshot[key] for key in _BOOL_FIELDS
              if type(status_snapshot.get(key)) is bool}
    status.update({key: status_snapshot[key] for key in _COUNT_FIELDS
                   if type(status_snapshot.get(key)) is int and 0 <= status_snapshot[key] < 2**31})
    status["mode"] = _safe_enum(status_snapshot.get("mode"), {"lan", "remote"})
    connected = status_snapshot.get("agents_connected")
    if isinstance(connected, list):
        status["agents_connected"] = sorted({_safe_enum(agent, _AGENT_IDS) for agent in connected} - {None})
    events = status_snapshot.get("recent_events")
    if isinstance(events, list):
        status["recent_event_count"] = len(events)
    status["has_error"] = bool(status_snapshot.get("last_error"))
    report = {"version": VERSION, "exported_at": datetime.now(timezone.utc).isoformat(),
              "redacted": True, "status": status}
    body = (json.dumps(report, indent=2) + "\n").encode()
    if path.suffix.lower() == ".zip":
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("diagnostics.json", body)
        body = stream.getvalue()
    atomic_write(path, body)
    return path


def _version(value):
    if not isinstance(value, str) or len(value) > 128:
        return None
    match = _VERSION_PATTERN.fullmatch(value)
    if not match:
        return None
    major, minor, patch, pre = match.groups()
    identifiers = tuple((0, int(part)) if part.isdecimal() else (1, part)
                        for part in pre.split(".")) if pre else ()
    return int(major), int(minor), int(patch), pre is None, identifiers


def check_github_updates(current_version=VERSION):
    response = {"current_version": current_version, "latest_version": None,
                "release_url": _RELEASES, "update_available": False}
    conn = http.client.HTTPSConnection("api.github.com", timeout=5)
    try:
        conn.request("GET", _LATEST, headers={"Accept": "application/vnd.github+json",
                                              "User-Agent": f"AgentMonitor/{VERSION}"})
        release = conn.getresponse()
        if release.status != 200:
            return response
        raw = release.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            return response
        payload = json.loads(raw)
        tag = payload.get("tag_name")
        newest, current = _version(tag), _version(current_version)
        if newest is None:
            return response
        url = payload.get("html_url")
        response.update(latest_version=tag.removeprefix("v"),
                        release_url=url if url == f"{_RELEASES}/tag/{tag}" else _RELEASES,
                        update_available=current is not None and newest > current)
    except (OSError, http.client.HTTPException, ValueError, AttributeError, RecursionError):
        pass
    finally:
        conn.close()
    return response
