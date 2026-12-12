"""Blocking `PermissionRequest` bridge for CodeBuddy CLI and Claude Code hooks; always fails closed."""
from __future__ import annotations
import http.client, json, os
from contextlib import suppress
from pathlib import Path
import re, secrets, signal, threading, time
from collector.redactor import _contains_credential, alias, sanitize_display_text
from platform_adapters.process import is_pid_alive
from shared.protocol.control import _ID_RE, utc_now_iso, validate_pending_action
from ._agent_opt_out import is_source_opted_out
from ._route_config import read_route_config
from .profiles import _read_json
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_WHITESPACE = re.compile(r"\s+")
_SAFE_BASENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_PATH_LIKE = re.compile(r"(?:^[/~]|[A-Za-z]:[\\/]|\\\\)")
_DEFAULT_DENY_REASON = "已在移动端拒绝此操作"
_MAX_TITLE, _MAX_SUMMARY = 256, 200
_ADMIT_KW = {"connect_timeout": 0.3, "total_timeout": 1.5}
_RESOLVE_KW = {"connect_timeout": 0.2, "total_timeout": 0.5}
_SOURCE_ALIASES = {
    "codebuddy": "codebuddy", "cbc": "codebuddy", "claude": "claude_code",
    "claude_code": "claude_code",
}

class _HookInterrupted(BaseException):
    """Raised from the signal handler so a blocked wait unwinds immediately."""

def normalize_control_source(source: str, record: dict | None = None, *, redactor=None) -> str | None:
    """Map host-specific source names to the closed control-v2 vocabulary."""
    raw = source.strip().lower() if isinstance(source, str) else ""
    return _SOURCE_ALIASES.get(raw)

def is_control_hook_candidate(source: str, record: object) -> bool:
    """Return True only for a PermissionRequest from a controllable host."""
    return (isinstance(record, dict) and record.get("hook_event_name") == "PermissionRequest"
            and normalize_control_source(source, record) is not None)

def build_permission_hook_output(decision: dict | None) -> dict:
    """Build the strict two-key hook output understood by CodeBuddy and Claude."""
    if not isinstance(decision, dict):
        return {}
    kind = decision.get("kind")
    if kind == "approve":
        body = {"behavior": "allow"}
    elif kind == "deny":
        reason = decision.get("reason")
        message = _WHITESPACE.sub(" ", _CONTROL_CHARS.sub("", _WHITESPACE.sub(" ", reason))).strip() if isinstance(reason, str) else ""
        body = {"behavior": "deny", "message": message[:256] if message else _DEFAULT_DENY_REASON}
    else:
        return {}
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": body}}

def _clean_tool_name(value: object) -> str:
    if not isinstance(value, str):
        return "Tool"
    text = _WHITESPACE.sub(" ", _CONTROL_CHARS.sub("", _WHITESPACE.sub(" ", value))).strip()
    if not text or _contains_credential(text) or _PATH_LIKE.search(text):
        return "Tool"
    return text[:128]

def _safe_basename(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = _CONTROL_CHARS.sub("", value).strip().strip("\"'")
    name = text.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] if text else ""
    if not name or name in (".", "..") or not _SAFE_BASENAME.fullmatch(name) or _contains_credential(name):
        return None
    return name

def _safe_summary(tool_input: object) -> str | None:
    """Extract a display-safe summary without raw secrets or absolute paths."""
    if not isinstance(tool_input, dict):
        return None
    for keys, label in ((("command", "cmd", "shell_command", "script"), "Command"),
                        (("file_path", "path", "notebook_path", "target_file", "file"), "File")):
        for key in keys:
            raw = tool_input.get(key)
            if isinstance(raw, str) and raw.strip():
                base = _safe_basename(raw.split()[0] if label == "Command" else raw)
                if base:
                    return f"{label}: {base}"[:_MAX_SUMMARY]
    for key in ("query", "pattern", "description", "url"):
        raw = tool_input.get(key)
        if isinstance(raw, str) and raw.strip():
            safe = sanitize_display_text(raw, max_len=_MAX_SUMMARY)
            if safe:
                return safe
    return None

def build_hook_pending_action(record: dict, source: str, *, redactor=None,
                              now_ts: float | None = None, ttl_seconds: float = 60.0) -> dict | None:
    """Build a strict PendingAction matching the control-v2 whitelist exactly."""
    try:
        if not isinstance(record, dict):
            return None
        session_id = record.get("session_id")
        if not isinstance(session_id, str) or not session_id.strip():
            return None
        norm_source = normalize_control_source(source, record, redactor=redactor)
        if norm_source is None:
            return None
        agent_id = record.get("agent_id")
        run_id = (alias("child", norm_source, session_id, agent_id.strip())
                  if isinstance(agent_id, str) and agent_id.strip() else alias("run", norm_source, session_id))
        tool_name = _clean_tool_name(record.get("tool_name"))
        raw_request = next((value.strip() for value in (
            record.get("call_id"), record.get("tool_use_id"), record.get("request_id"))
            if isinstance(value, str) and value.strip()), None)
        if raw_request is not None:
            request_id = (raw_request if _ID_RE.fullmatch(raw_request) and not _contains_credential(raw_request)
                          else alias("req", norm_source, raw_request))
        else:
            request_id = "req-" + secrets.token_hex(16)
        title = sanitize_display_text(f"Permission: {tool_name}", max_len=_MAX_TITLE) or "Permission request"
        base_now = time.time() if now_ts is None else float(now_ts)
        action = {
            "action_id": alias("act", norm_source, session_id, request_id), "run_id": run_id,
            "source": norm_source, "action_kind": "approval", "title": title,
            "created_at": utc_now_iso(base_now), "expires_at": utc_now_iso(base_now + max(0.0, float(ttl_seconds))),
            "request_id": request_id, "tool_name": tool_name,
            "allowed_kinds": ["approve", "deny"], "can_fallback_local": True,
        }
        summary = _safe_summary(record.get("tool_input"))
        if summary:
            action["summary"] = summary
        cwd = record.get("cwd")
        if redactor is not None and isinstance(cwd, str) and cwd.strip():
            project_name = None
            with suppress(Exception):
                project_name = redactor.project_name(cwd)
            if isinstance(project_name, str) and project_name.strip():
                action["project_name"] = project_name.strip()[:128]
        validate_pending_action(action)
        return action
    except Exception:
        return None

def _loopback_json_post(port: int, path: str, bearer: str, payload: dict, *,
                        connect_timeout: float = 0.3, total_timeout: float = 1.5,
                        conn_holder: list | None = None) -> tuple[int, dict | None]:
    """POST JSON to 127.0.0.1 with a dedicated connect timeout, bypassing all proxies."""
    conn = None
    started = time.monotonic()
    try:
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=connect_timeout)
        if conn_holder is not None:
            conn_holder.append(conn)
        conn.connect()
        remaining = float(total_timeout) - (time.monotonic() - started)
        if remaining <= 0:
            return 0, None
        if conn.sock is not None:
            conn.sock.settimeout(remaining)
        conn.request("POST", path, body=body, headers={
            "Host": f"127.0.0.1:{port}", "Authorization": f"Bearer {bearer}",
            "Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read(64 * 1024)
        status, doc = int(response.status), None
        if raw:
            parsed = None
            with suppress(UnicodeDecodeError, ValueError):
                parsed = json.loads(raw.decode("utf-8"))
            doc = parsed if isinstance(parsed, dict) else None
        return status, doc
    except _HookInterrupted:
        raise
    except Exception:
        return 0, None
    finally:
        if conn is not None:
            with suppress(Exception):
                conn.close()
            if conn_holder is not None:
                with suppress(ValueError):
                    while conn in conn_holder:
                        conn_holder.remove(conn)

def run_permission_hook_bridge(record: dict, source: str, *, state_path: Path | None = None,
                               route_path: Path | None = None, max_wait_seconds: float = 115.0,
                               segment_seconds: float = 20.0, renew_interval_seconds: float = 25.0,
                               redactor=None, http_post=None, getppid=None, monotonic=None,
                               install_signals: bool = True, delivery_receipts=None) -> dict:
    """Admit a pending approval, wait in bounded segments, and fail closed on any doubt."""
    handlers_installed, previous_handlers = [], {}
    try:
        if not is_control_hook_candidate(source, record):
            return {}
        target = route_path if route_path is not None else (
            state_path.with_name("route.json") if state_path is not None else None)
        if target is None:
            return {}
        doc = read_route_config(target)
        if not isinstance(doc, dict) or doc.get("control_enabled") is not True:
            return {}
        pid, launch_id = doc.get("pid"), doc.get("launch_id")
        if not is_pid_alive(pid) or not isinstance(launch_id, str) or not launch_id.strip():
            return {}
        runtime_path = state_path or Path(doc.get("state_path") or target.with_name("runtime-state.json"))
        if runtime_path.is_symlink() or not runtime_path.is_file():
            return {}
        if is_source_opted_out(runtime_path.parent, source):
            return {}
        state = _read_json(runtime_path)
        if state.get("core_pid") != pid or state.get("launch_id") != launch_id:
            return {}
        port, bearer = doc.get("ipc_port"), doc.get("ipc_bearer")
        if type(port) is not int or not (1 <= port <= 65535) or not isinstance(bearer, str) or not bearer:
            return {}
        ppid = getppid if getppid is not None else os.getppid
        mono = monotonic if monotonic is not None else time.monotonic
        real_http = http_post is None
        post = http_post if http_post is not None else _loopback_json_post
        orig_ppid = ppid()
        action = build_hook_pending_action(record, source, redactor=redactor)
        if action is None:
            return {}
        conn_holder = []
        def call(path: str, payload: dict, **timings):
            if real_http:
                timings["conn_holder"] = conn_holder
            return post(port, path, bearer, payload, **timings)
        def notify_resolve(reason: str) -> None:
            try:
                call("/ipc/v2/hook-gate/resolve", {**binding, "reason": reason}, **_RESOLVE_KW)
            except (_HookInterrupted, Exception):
                return
        status, admitted = call("/ipc/v2/hook-gate/admit", {"action": action, "bind": True}, **_ADMIT_KW)
        if (status != 200 or not isinstance(admitted, dict) or admitted.get("launch_id") != launch_id
                or admitted.get("admitted") is not True or admitted.get("action_id") != action["action_id"]):
            return {}
        epoch, admission_id = admitted.get("control_epoch"), admitted.get("admission_id")
        if type(epoch) is not int or epoch < 1 or not isinstance(admission_id, str) or not admission_id:
            return {}
        binding = {"action_id": action["action_id"], "control_epoch": epoch, "admission_id": admission_id}
        def on_signal(signum, frame):
            with suppress(Exception):
                for connection in list(conn_holder):
                    connection.close()
            raise _HookInterrupted()
        try:
            if install_signals and threading.current_thread() is threading.main_thread():
                for signum in (signal.SIGTERM, signal.SIGINT):
                    with suppress(ValueError, OSError):
                        previous_handlers[signum] = signal.signal(signum, on_signal)
                        handlers_installed.append(signum)
            max_wait = max(0.05, min(float(max_wait_seconds), 118.0))
            segment_cap = max(0.05, min(float(segment_seconds), 20.0))
            renew_interval = max(0.05, float(renew_interval_seconds))
            deadline, last_renew = mono() + max_wait, mono()
            while True:
                if is_source_opted_out(runtime_path.parent, source):
                    notify_resolve("agent_opted_out")
                    return {}
                if ppid() != orig_ppid:
                    notify_resolve("parent_exited")
                    return {}
                now = mono()
                remaining = deadline - now
                if remaining <= 0.02:
                    notify_resolve("hook_timeout")
                    return {}
                if now - last_renew >= renew_interval:
                    ttl = min(60.0, max(15.0, remaining + 15.0))
                    status, renewed = call("/ipc/v2/hook-gate/renew",
                                           {**binding, "ttl_seconds": ttl}, **_ADMIT_KW)
                    if (status != 200 or not isinstance(renewed, dict) or renewed.get("launch_id") != launch_id
                            or renewed.get("renewed") is not True):
                        return {}
                    last_renew = mono()
                    remaining = deadline - last_renew
                    if remaining <= 0.02:
                        notify_resolve("hook_timeout")
                        return {}
                segment = min(segment_cap, remaining)
                until_renew = renew_interval - (mono() - last_renew)
                if until_renew > 0:
                    segment = min(segment, max(0.05, until_renew))
                segment = max(0.05, segment)
                status, outcome = call("/ipc/v2/hook-gate/wait",
                                       {**binding, "timeout_seconds": segment},
                                       connect_timeout=0.3, total_timeout=segment + 2.0)
                if status != 200 or not isinstance(outcome, dict) or outcome.get("launch_id") != launch_id:
                    return {}
                result = outcome.get("outcome")
                if result == "decided":
                    output = build_permission_hook_output(outcome)
                    command_id = outcome.get("command_id")
                    if output and delivery_receipts is not None and isinstance(command_id, str):
                        delivery_receipts.append(lambda: call(
                            "/ipc/v2/hook-gate/confirm", {**binding, "command_id": command_id}, **_RESOLVE_KW))
                    return output
                if result == "handback" and outcome.get("reason") == "timeout":
                    continue
                return {}
        except _HookInterrupted:
            notify_resolve("hook_signal")
            return {}
        finally:
            for signum in handlers_installed:
                with suppress(KeyError, OSError, ValueError):
                    signal.signal(signum, previous_handlers[signum])
            handlers_installed.clear()
    except _HookInterrupted:
        return {}
    except BaseException:
        return {}
