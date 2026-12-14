"""Privacy-preserving Diagnostics v2 bundle, readable text summary, and GitHub release check."""
from __future__ import annotations

from datetime import datetime, timezone
import http.client
import io
import json
import os
from pathlib import Path
import platform as py_platform
import re
import sys
import tempfile
import zipfile

from collector.redactor import sanitize_display_text
from platform_adapters._shell_path import resolve_agent_binary
from platform_adapters.atomic_fs import atomic_write
from platform_adapters.tls_ca import create_https_client_context

_REAL_HTTPS_CONNECTION = http.client.HTTPSConnection

VERSION = "1.3.7"
SCHEMA_VERSION = 2
_RELEASES = "https://github.com/Zephyrmeng/AgentMonitor/releases"
_LATEST = "/repos/Zephyrmeng/AgentMonitor/releases/latest"
_VERSION_PATTERN = re.compile(
    r"v?(0|[1-9]\d{0,9})\.(0|[1-9]\d{0,9})\.(0|[1-9]\d{0,9})"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?", re.ASCII,
)
_BOOL_FIELDS = ("monitoring", "lan_running", "mdns_active")
_COUNT_FIELDS = ("paired_phone_count", "restart_count")
_AGENT_IDS = {
    "claude", "codex", "antigravity", "workbuddy", "codebuddy", "kimi_code",
    "zcode", "qwen_code", "qoder", "deepseek_harness",
}
_AGENT_STATUS_ENUM = {
    "connected_active", "connected_idle", "awaiting_trust",
    "not_enabled", "not_installed", "error",
}
_AGENT_MODE_ENUM = {
    "dsh_observer", "passive_projcache", "profile_hooks", "native_plugin", "hook",
}
_TS_STATUS_ENUM = {"not_installed", "not_running", "no_magicdns", "ready"}
_TIER_ENUM = {"env_override", "login_shell_path", "process_path", "well_known", "system_default"}
_OUTCOME_ENUM = {"succeeded", "skipped", "failed"}


def _safe_enum(value, choices):
    cleaned = sanitize_display_text(value, max_len=40) if isinstance(value, str) else None
    return cleaned if cleaned in choices else None


def _extra_redaction_paths(data_dir: Path, core=None) -> tuple[Path, ...]:
    paths: list[Path] = [Path(data_dir).resolve(), Path(data_dir).resolve().parent]
    if core is not None and getattr(core, "home", None) is not None:
        h = Path(core.home).resolve()
        paths.extend([h, h.parent])
    try:
        paths.append(Path.home().resolve())
    except Exception:
        pass
    try:
        paths.append(Path(tempfile.gettempdir()).resolve())
    except Exception:
        pass
    return tuple(paths)


def _apply_redactor(obj, *, extra_paths: tuple[Path, ...] = ()):
    try:
        from ._diag_redactor import redact_diagnostic_structure
        return redact_diagnostic_structure(obj, extra_paths=extra_paths)
    except Exception:
        raise RuntimeError("Diagnostic redaction failed. Export cancelled.") from None


def _collect_agents_v2(core, connected_ids: list[str]) -> list[dict[str, object]]:
    if core is None or getattr(core, "agents", None) is None:
        return [
            {
                "id": aid,
                "installed": True,
                "status": "connected_idle",
                "mode": "hook",
                "has_recent_signal": False,
                "probe_attempts": [],
            }
            for aid in connected_ids
        ]
    mgr = core.agents
    items: list[dict[str, object]] = []
    for raw_item in mgr.detect_all():
        aid = _safe_enum(raw_item.get("id"), _AGENT_IDS)
        if not aid:
            continue
        st = _safe_enum(raw_item.get("status"), _AGENT_STATUS_ENUM) or "error"
        raw_mode = raw_item.get("dsh_mode") or raw_item.get("install_mode") or "hook"
        mode = _safe_enum(raw_mode, _AGENT_MODE_ENUM) or "hook"
        res = resolve_agent_binary(aid, home=mgr.home, env=mgr.env, platform=mgr.platform)
        attempts = [
            {
                "tier": _safe_enum(att.tier, _TIER_ENUM) or "process_path",
                "binary": sanitize_display_text(att.binary, max_len=32) or aid,
                "outcome": _safe_enum(att.outcome, _OUTCOME_ENUM) or "failed",
                "reason": sanitize_display_text(att.reason, max_len=40) or "",
            }
            for att in res.attempts[:8]
        ]
        items.append({
            "id": aid,
            "installed": bool(raw_item.get("installed")),
            "status": st,
            "mode": mode,
            "can_repair": bool(raw_item.get("can_repair")),
            "has_recent_signal": st == "connected_active" or bool(raw_item.get("last_signal_at")),
            "resolved_tier": _safe_enum(res.tier, _TIER_ENUM),
            "probe_attempts": attempts,
        })
    return items


def _collect_hook_errors_v2(data_dir: Path) -> list[dict[str, object]]:
    try:
        from ._diag_redactor import read_recent_hook_errors
        rows = read_recent_hook_errors(data_dir, within_seconds=86400.0)
    except Exception:
        return []
    safe_rows: list[dict[str, object]] = []
    for row in rows[-50:]:
        if not isinstance(row, dict):
            continue
        safe_rows.append({
            "ts": sanitize_display_text(str(row.get("ts") or ""), max_len=40) or "",
            "source": sanitize_display_text(str(row.get("source") or "unknown"), max_len=32) or "unknown",
            "stage": sanitize_display_text(str(row.get("stage") or ""), max_len=32) or "",
            "category": sanitize_display_text(str(row.get("category") or ""), max_len=40) or "",
        })
    return safe_rows


def _collect_doctor_v2(data_dir: Path, core=None, *, extra_paths: tuple[Path, ...] = ()) -> dict[str, object] | None:
    try:
        from .doctor import run_doctor
        home_dir = getattr(core, "home", None) if core is not None else None
        env = getattr(core, "env", None) if core is not None else None
        rep = run_doctor(data_dir, core=core, home_dir=home_dir, env=env, verbose=False)
    except Exception:
        return None
    return _apply_redactor(rep, extra_paths=extra_paths) if isinstance(rep, dict) else None


def build_diagnostics_v2_report(
    data_dir: Path | str,
    status_snapshot: dict,
    *,
    core=None,
    doctor_report: dict | None = None,
) -> dict[str, object]:
    """Construct a schema_version=2 strongly whitelisted & scrubbed diagnostics report."""
    root = Path(data_dir).resolve()
    extra_paths = _extra_redaction_paths(root, core=core)
    snap = status_snapshot if isinstance(status_snapshot, dict) else {}

    status: dict[str, object] = {
        key: snap[key] for key in _BOOL_FIELDS if type(snap.get(key)) is bool
    }
    status.update({
        key: snap[key] for key in _COUNT_FIELDS
        if type(snap.get(key)) is int and 0 <= snap[key] < 2**31
    })
    status["mode"] = _safe_enum(snap.get("mode"), {"lan", "remote"})
    connected = snap.get("agents_connected")
    if isinstance(connected, list):
        status["agents_connected"] = sorted({_safe_enum(agent, _AGENT_IDS) for agent in connected} - {None})
    events = snap.get("recent_events")
    if isinstance(events, list):
        status["recent_event_count"] = len(events)
    status["has_error"] = bool(snap.get("last_error"))

    board = snap.get("board_summary") if isinstance(snap.get("board_summary"), dict) else {}
    raw_ts = board.get("tailscale_status") if isinstance(board.get("tailscale_status"), dict) else {}
    ts_state = _safe_enum(raw_ts.get("status"), _TS_STATUS_ENUM) or "not_installed"

    doc_rep = (
        _apply_redactor(doctor_report, extra_paths=extra_paths)
        if isinstance(doctor_report, dict)
        else (_collect_doctor_v2(root, core=core, extra_paths=extra_paths) if core is not None else None)
    )
    connected_list = list(status.get("agents_connected") or [])
    report: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "version": VERSION,
        "app_version": VERSION,
        "os": {"platform": sys.platform, "name": os.name},
        "python_version": py_platform.python_version(),
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "redacted": True,
        "status": status,
        "network": {
            "mode": status["mode"],
            "lan_running": bool(snap.get("lan_running")),
            "mdns_active": bool(snap.get("mdns_active")),
            "paired_phone_count": status.get("paired_phone_count", 0),
            "tailscale_status": ts_state,
            "tailscale_magicdns_ready": ts_state == "ready",
        },
        "agents": _collect_agents_v2(core, connected_list),
        "recent_hook_errors_24h": _collect_hook_errors_v2(root),
    }
    if doc_rep is not None:
        report["doctor_report"] = doc_rep
    return _apply_redactor(report, extra_paths=extra_paths)


def build_diagnostic_text_summary(
    data_dir: Path | str,
    status_snapshot: dict,
    *,
    doctor_report: dict | None = None,
    core=None,
) -> str:
    """Build a human-readable, zero-secret plain-text diagnostic summary for clipboard copy."""
    rep = build_diagnostics_v2_report(data_dir, status_snapshot, core=core, doctor_report=doctor_report)
    st = rep["status"]
    net = rep["network"]
    doc = rep.get("doctor_report") if isinstance(rep.get("doctor_report"), dict) else {}
    overall = doc.get("overall_status", "PASS" if not st.get("has_error") else "WARN")
    lines = [
        f"AgentMonitor Diagnostics (v{rep['app_version']}, schema v{rep['schema_version']}) [{overall}]",
        f"OS: {rep['os']['platform']} ({rep['os']['name']}) | Python {rep['python_version']}",
        f"Mode: {st.get('mode') or 'unconfigured'} | Monitoring: {bool(st.get('monitoring'))} | "
        f"LAN: {net['lan_running']} | Tailscale: {net['tailscale_status']} | Phones: {net['paired_phone_count']}",
    ]
    agents = rep.get("agents") or []
    if agents:
        summary_parts = [
            f"{a['id']}={a['status']}({a['mode']})"
            for a in agents
            if a.get("installed") or a.get("status") not in ("not_installed", "not_enabled")
        ]
        lines.append("Agents: " + (", ".join(summary_parts) if summary_parts else "none installed"))
    errs = rep.get("recent_hook_errors_24h") or []
    lines.append(f"Hook delivery errors (24h): {len(errs)}")
    for chk in (doc.get("checks") or []):
        if isinstance(chk, dict) and chk.get("status") in ("WARN", "FAIL"):
            lines.append(f"- [{chk['status']}] {chk.get('id')}: {chk.get('detail', '')} ({chk.get('fix_hint', '')})")
    extra_paths = _extra_redaction_paths(Path(data_dir).resolve(), core=core)
    text = "\n".join(lines)
    return str(_apply_redactor(text, extra_paths=extra_paths))


def export_sanitized_bundle(data_dir, output_path, status_snapshot, *, core=None):
    """Export operational metrics & v2 diagnostics only. Zero secrets or raw private paths."""
    path = Path(output_path)
    if not path.is_absolute():
        path = Path(data_dir) / path
    if path.suffix.lower() not in (".json", ".zip"):
        raise ValueError("Choose a .json or .zip diagnostics destination.")
    report = build_diagnostics_v2_report(data_dir, status_snapshot, core=core)
    body = (json.dumps(report, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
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
    conn_cls = http.client.HTTPSConnection
    if conn_cls is _REAL_HTTPS_CONNECTION:
        conn = conn_cls("api.github.com", timeout=5, context=create_https_client_context())
    else:
        conn = conn_cls("api.github.com", timeout=5)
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
