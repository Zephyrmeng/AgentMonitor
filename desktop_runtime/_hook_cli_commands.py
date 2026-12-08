"""Deterministic management CLI commands (`doctor` and `setup`) with redacted output."""
from __future__ import annotations

import json, os, sys
from pathlib import Path
import urllib.error, urllib.request

from platform_adapters.paths import user_data_dir
from platform_adapters.process import is_pid_alive
from ._agent_hooks import NAMES
from ._agent_hooks_extended import _read_regular_small
from ._diag_redactor import redact_diagnostic_structure, redact_diagnostic_text
from .agent_manager import AgentManager, _ALIASES

_KNOWN_AGENTS = frozenset(NAMES) | frozenset(_ALIASES)


def _read_small_json(path: Path) -> dict | None:
    raw = _read_regular_small(path, limit=256 * 1024)
    if not raw:
        return None
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
        return doc if isinstance(doc, dict) else None
    except (UnicodeDecodeError, ValueError):
        return None


def discover_live_ipc_endpoint(data_dir: Path) -> tuple[int, str] | None:
    for name in ("ipc-runtime.json", "route.json"):
        doc = _read_small_json(Path(data_dir) / name) or {}
        port = doc.get("port") if "port" in doc else doc.get("ipc_port")
        bearer = doc.get("bearer") if "bearer" in doc else doc.get("ipc_bearer")
        pid = doc.get("pid")
        if type(port) is int and 1 <= port <= 65535 and isinstance(bearer, str) and bearer:
            if type(pid) is not int or is_pid_alive(pid):
                return port, bearer
    return None


def call_local_ipc(port: int, bearer: str, method: str, path: str,
                   body: dict | None = None, *, timeout: float = 1.5) -> dict | None:
    """Proxy-bypassed local loopback Bearer IPC request."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers = {"Host": f"127.0.0.1:{port}", "Authorization": f"Bearer {bearer}"}
    payload = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
    if payload is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=payload, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            parsed = json.loads(resp.read(512 * 1024).decode("utf-8")) if 200 <= resp.status < 300 else None
            return parsed if isinstance(parsed, dict) else None
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return None


def is_management_cli_invocation(argv: list[str] | tuple[str, ...]) -> bool:
    return isinstance(argv, (list, tuple)) and bool(argv) and argv[0] in ("doctor", "setup")


def _canonical_agent(raw: str) -> str | None:
    key = raw.strip().lower()
    return _ALIASES.get(key, key) if key in _KNOWN_AGENTS else None


def _parse_cli_tokens(argv: list[str] | tuple[str, ...]) -> tuple[list[str], dict[str, object]]:
    positional: list[str] = []
    opts: dict[str, object] = {"json": False, "verbose": False, "probe": False, "data_dir": None}
    idx = 0
    while idx < len(argv):
        tok = str(argv[idx])
        if tok == "--json":
            opts["json"] = True
        elif tok in ("--verbose", "-v"):
            opts["verbose"] = True
        elif tok == "--probe":
            opts["probe"] = True
        elif tok == "--data-dir":
            if idx + 1 >= len(argv):
                raise ValueError("Missing value for --data-dir.")
            opts["data_dir"] = Path(argv[idx + 1])
            idx += 1
        elif tok.startswith("--data-dir="):
            val = tok.split("=", 1)[1].strip()
            if not val:
                raise ValueError("Missing value for --data-dir.")
            opts["data_dir"] = Path(val)
        elif tok.startswith("-"):
            raise ValueError(f"Unsupported option: {tok}")
        else:
            positional.append(tok)
        idx += 1
    return positional, opts


def _resolve_data_dir(explicit: Path | None, default_data_dir: Path | None, env: dict[str, str] | None) -> Path:
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    if env is not None and env.get("AGENT_MONITOR_DATA_DIR"):
        return Path(env["AGENT_MONITOR_DATA_DIR"]).expanduser().resolve()
    if default_data_dir is not None:
        return Path(default_data_dir).expanduser().resolve()
    return user_data_dir().resolve()


def _emit(text: str, *, extra_paths: tuple[str | Path, ...], stream=None) -> None:
    print(redact_diagnostic_text(text, extra_paths=extra_paths), file=sys.stdout if stream is None else stream)


def _emit_json(obj: object, *, extra_paths: tuple[str | Path, ...]) -> None:
    clean = redact_diagnostic_structure(obj, extra_paths=extra_paths)
    _emit(json.dumps(clean, ensure_ascii=False, indent=2), extra_paths=extra_paths)


def _cli_error(as_json: bool, code: str, msg: str, extra_paths: tuple[str | Path, ...]) -> int:
    if as_json:
        _emit_json({"error": code, "detail": msg}, extra_paths=extra_paths)
    else:
        _emit(f"Error: {msg}", extra_paths=extra_paths, stream=sys.stderr)
    return 2


def _format_doctor_text(report: dict) -> str:
    counts = report.get("counts") or {}
    lines = [
        f"Agent Monitor Doctor: {report.get('overall_status', 'UNKNOWN')} "
        f"(pass={counts.get('pass', 0)}, warn={counts.get('warn', 0)}, fail={counts.get('fail', 0)})"
    ]
    groups = report.get("groups") or {}
    for grp in ("Core", "Network", "Agents", "Hooks"):
        items = groups.get(grp) or []
        if not items:
            continue
        lines.append(f"[{grp}]")
        for chk in items:
            lines.append(f"  [{chk.get('status')}] {chk.get('id')} ({chk.get('category')}): {chk.get('detail')}")
            if chk.get("status") != "PASS" and chk.get("fix_hint"):
                lines.append(f"    hint: {chk.get('fix_hint')}")
    if (collapsed := int(report.get("collapsed_uninstalled_count") or 0)) > 0:
        lines.append(f"  ({collapsed} uninstalled agent(s) collapsed; pass --verbose to expand)")
    if isinstance(probe := report.get("probe"), dict):
        lines.append("[Probe]")
        lines.append(
            f"  [{probe.get('status')}] synthetic_loopback_probe "
            f"(mode={probe.get('mode')}, latency_ms={probe.get('latency_ms')}, cleaned={probe.get('cleaned')}): "
            f"{probe.get('detail')}"
        )
    return "\n".join(lines)


def _default_helper_command() -> tuple[str, ...]:
    exe = Path(sys.executable)
    if not getattr(sys, "frozen", False):
        return (str(exe), "-I", str(Path(__file__).with_name("_hook_script.py").resolve()))
    helper = exe.with_name("agent-monitor-hook.exe" if sys.platform == "win32" else "agent-monitor-hook")
    return (str(helper),) if helper.is_file() else (str(exe), "--hook-helper")


def _offline_manager(data_dir: Path, home_dir: Path | None, env: dict[str, str] | None) -> AgentManager:
    return AgentManager(data_dir, _default_helper_command(), data_dir / "runtime-state.json", home_dir=home_dir, env=env)


def run_management_cli(
    argv: list[str], *, default_data_dir: Path | None = None,
    home_dir: Path | None = None, env: dict[str, str] | None = None,
) -> int:
    as_json = "--json" in (argv or ())
    eff_home = Path(home_dir or (env or os.environ).get("HOME") or Path.home())
    base_extra: tuple[str | Path, ...] = tuple(p for p in (default_data_dir, eff_home) if p is not None)
    try:
        pos, opts = _parse_cli_tokens(argv)
    except ValueError as exc:
        return _cli_error(as_json, "invalid_arguments", str(exc), base_extra)

    as_json = bool(opts["json"])
    data_dir = _resolve_data_dir(opts["data_dir"], default_data_dir, env)  # type: ignore[arg-type]
    extra_paths: tuple[str | Path, ...] = (data_dir, eff_home)
    if not pos or pos[0] not in ("doctor", "setup"):
        return _cli_error(as_json, "invalid_command", "Expected 'doctor' or 'setup' subcommand.", extra_paths)

    if pos[0] == "doctor":
        if len(pos) > 1:
            return _cli_error(as_json, "invalid_arguments", f"Unexpected argument for doctor: {pos[1]}", extra_paths)
        from .doctor import run_doctor, run_synthetic_loopback_probe
        ipc_ep = discover_live_ipc_endpoint(data_dir)
        report = None
        if opts["probe"] and ipc_ep is not None:
            ipc_res = call_local_ipc(ipc_ep[0], ipc_ep[1], "POST", "/ipc/v1/doctor/probe", {}, timeout=5.0)
            if isinstance(ipc_res, dict) and isinstance(ipc_res.get("probe"), dict):
                if not opts["verbose"] and isinstance(ipc_res.get("doctor"), dict):
                    report = dict(ipc_res["doctor"])
                else:
                    report = run_doctor(data_dir, home_dir=home_dir, env=env, verbose=bool(opts["verbose"]))
                report["probe"] = ipc_res["probe"]
                if report["probe"].get("status") == "FAIL":
                    report["overall_status"] = "FAIL"
        if report is None:
            report = run_doctor(data_dir, home_dir=home_dir, env=env, verbose=bool(opts["verbose"]))
            if opts["probe"]:
                probe = run_synthetic_loopback_probe(data_dir)
                report["probe"] = probe
                if probe.get("status") == "FAIL":
                    report["overall_status"] = "FAIL"
        if as_json:
            _emit_json(report, extra_paths=extra_paths)
        else:
            _emit(_format_doctor_text(report), extra_paths=extra_paths)
        return 0 if report.get("overall_status") != "FAIL" else 1

    if opts["verbose"] or opts["probe"] or len(pos) < 2 or pos[1] not in ("inspect", "repair", "verify"):
        return _cli_error(
            as_json, "invalid_setup_command",
            "Usage: setup inspect [--json] | setup repair <agent> [--json] | setup verify <agent> [--json]",
            extra_paths,
        )

    sub, ipc_ep = pos[1], discover_live_ipc_endpoint(data_dir)
    if sub == "inspect":
        if len(pos) != 2:
            return _cli_error(as_json, "invalid_arguments", "setup inspect takes no positional agent arguments.", extra_paths)
        via, agents = "local", None
        if ipc_ep is not None:
            resp = call_local_ipc(ipc_ep[0], ipc_ep[1], "GET", "/ipc/v1/agents")
            if isinstance(resp, dict) and isinstance(resp.get("agents"), list):
                via, agents = "ipc", resp["agents"]
        if agents is None:
            agents = _offline_manager(data_dir, home_dir, env).detect_all()
        if as_json:
            _emit_json({"command": "setup.inspect", "via": via, "agents": agents}, extra_paths=extra_paths)
        else:
            _emit("\n".join(f"[{a.get('status')}] {a.get('id')} ({a.get('name')}): {a.get('detail')}" for a in agents),
                  extra_paths=extra_paths)
        return 0

    if len(pos) != 3:
        return _cli_error(as_json, "missing_agent", f"setup {sub} requires exactly one <agent> argument.", extra_paths)
    agent_id = _canonical_agent(pos[2])
    if agent_id is None:
        return _cli_error(as_json, "unknown_agent", f"Unknown agent: {pos[2]}", extra_paths)

    ipc_action = "repair" if sub == "repair" else "check"
    via, result = "local", None
    if ipc_ep is not None:
        resp = call_local_ipc(ipc_ep[0], ipc_ep[1], "POST", f"/ipc/v1/agents/{agent_id}/{ipc_action}", {})
        if isinstance(resp, dict) and resp.get("id") == agent_id:
            via, result = "ipc", resp
    if result is None:
        mgr = _offline_manager(data_dir, home_dir, env)
        result = mgr.repair(agent_id) if sub == "repair" else mgr.check(agent_id)
    if as_json:
        _emit_json({"command": f"setup.{sub}", "via": via, "agent": result}, extra_paths=extra_paths)
    else:
        _emit(f"[{result.get('status')}] {result.get('id')}: {result.get('detail')}", extra_paths=extra_paths)
    return (0 if result.get("status") != "error" else 1) if sub == "repair" else (
        0 if str(result.get("status") or "").startswith("connected_") else 1
    )
