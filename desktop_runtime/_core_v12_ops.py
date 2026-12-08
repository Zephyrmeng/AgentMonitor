"""v1.2 DesktopCore operations: multi-endpoint pairing, Tailscale status, enable-all, Doctor & Diagnostics v2."""
from __future__ import annotations

from pathlib import Path
import socket
import sys
import unicodedata

from ._agent_codex_and_batch import enable_all_installed_agents, inspect_all_hook_health
from ._tailscale import collect_pairing_alt_endpoints, inspect_tailscale_status
from .pairing_uri import build_uri, valid_name
from .profiles import delivery_lock


def _packaged_commands():
    executable = Path(sys.executable)
    if not getattr(sys, "frozen", False):
        return (str(executable), "-I", str(Path(__file__).with_name("_hook_script.py").resolve())), None
    helper = executable.with_name("agent-monitor-hook.exe" if sys.platform == "win32" else "agent-monitor-hook")
    return (str(helper),) if helper.is_file() else (str(executable), "--hook-helper"), executable


def make_guarded_remote_transport(core, endpoint, bearer):
    post = core.remote_transport(endpoint, bearer)

    def serialized(batch):
        lock = delivery_lock(core.data_dir)
        try:
            lock.acquire()
        except RuntimeError:
            return 0
        try:
            status = post(batch)
            if status == 200:
                core._board_mirror.observe_batch(batch)
            return status
        finally:
            lock.release()
    return serialized


def _default_display_name(*, platform=None, hostname=None) -> str:
    plat = sys.platform if platform is None else platform
    fallback = "My Mac" if plat == "darwin" else "AgentMonitor Host"
    try:
        raw = socket.gethostname() if hostname is None else hostname
    except Exception:
        return fallback
    cleaned = "".join(
        ch for ch in (raw or "") if unicodedata.category(ch) not in {"Cc", "Cf", "Cs", "Zl", "Zp"}
    ).strip()
    for suffix in (".localdomain", ".local", ".lan"):
        if cleaned.lower().endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
            break
    cleaned = cleaned[:40].strip()
    return cleaned if cleaned and cleaned.lower() != "localhost" and valid_name(cleaned) else fallback


def get_core_tailscale_status(core, *, use_cache: bool = True) -> dict[str, object]:
    plat = getattr(core.agents, "platform", None) if getattr(core, "agents", None) is not None else None
    return inspect_tailscale_status(
        env=core.env,
        home=core.home,
        platform=plat,
        use_cache=use_cache,
    )


def build_core_offer_uri(core, parameters: dict[str, object], secret: str) -> str:
    host = str(parameters["host"])
    port = int(parameters["port"])
    extra_bound = tuple(getattr(core.lan, "extra_bound_hosts", ()) or ())
    bound_ips = {host.split("%")[0], *extra_bound}
    plat = getattr(core.agents, "platform", None) if getattr(core, "agents", None) is not None else None
    ts_info = inspect_tailscale_status(
        env=core.env, home=core.home, platform=plat, use_cache=False,
    )
    alts = collect_pairing_alt_endpoints(
        host,
        port,
        ts_status=ts_info,
        bound_ips=bound_ips,
        env=core.env,
        home=core.home,
        platform=plat,
    )
    return build_uri(**parameters, secret=secret, alt_endpoints=alts or None)


def enrich_core_status(core, status_dict: dict[str, object], detected_agents: list[dict]) -> dict[str, object]:
    installed_ids = [item["id"] for item in detected_agents if item.get("installed")]
    unenabled_installed = [
        item["id"] for item in detected_agents
        if item.get("installed") and item.get("status") == "not_enabled"
    ]
    needs_repair = [item["id"] for item in detected_agents if item.get("can_repair")]
    board = status_dict.get("board_summary")
    if isinstance(board, dict):
        board["tailscale_status"] = get_core_tailscale_status(core, use_cache=True)
        board["initial_onboarding_done"] = core.settings.get("initial_onboarding_done") is True
        board["installed_agents"] = installed_ids
        board["enableable_agents"] = unenabled_installed
        board["repairable_agents"] = needs_repair
    return status_dict


def enrich_core_interfaces(core, iface_dict: dict[str, object]) -> dict[str, object]:
    iface_dict["tailscale_status"] = get_core_tailscale_status(core, use_cache=False)
    return iface_dict


def core_enable_all_agents(core) -> dict[str, object]:
    core._activity()
    result = enable_all_installed_agents(core.agents, respect_opt_out=True)
    if not core.settings.get("initial_onboarding_done"):
        core._save_settings(initial_onboarding_done=True)
    result["initial_onboarding_done"] = True
    return result


def core_hook_health(core) -> dict[str, object]:
    core._activity()
    return inspect_all_hook_health(core.agents)


def core_run_doctor(core, *, verbose: bool = False) -> dict[str, object]:
    from .doctor import run_doctor
    core._activity()
    return run_doctor(
        core.data_dir,
        core=core,
        home_dir=core.home,
        env=core.env,
        verbose=verbose,
    )


def core_run_doctor_probe(core) -> dict[str, object]:
    from .doctor import run_doctor, run_synthetic_loopback_probe
    probe = run_synthetic_loopback_probe(core.data_dir, core=core)
    report = run_doctor(
        core.data_dir,
        core=core,
        home_dir=core.home,
        env=core.env,
        verbose=False,
    )
    return {"probe": probe, "doctor": report}


def core_diagnostics_summary(core) -> dict[str, object]:
    from .diagnostics import build_diagnostic_text_summary
    snap = core.status()
    doc_rep = core_run_doctor(core, verbose=False)
    text = build_diagnostic_text_summary(core.data_dir, snap, doctor_report=doc_rep, core=core)
    return {"summary": text, "redacted": True, "overall_status": doc_rep.get("overall_status", "PASS")}
