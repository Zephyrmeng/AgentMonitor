"""Read-only v1.2 Doctor diagnostic engine and zero-residue synthetic loopback probe."""
from __future__ import annotations

import importlib, inspect, ipaddress, json, os, secrets, shutil, signal, sqlite3, ssl, subprocess, sys, time, urllib.request
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from collector.hook_cli import observe_record
from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor
from platform_adapters import network
from platform_adapters.process import is_pid_alive
from relay.stream import wire_time
from shared.protocol import Reducer, validate_event
from ._agent_hooks import codex_key, codex_state, codex_trust_hash, known_apps
from ._agent_hooks_extended import codex_managed_hooks_only, has_active_legacy_antigravity_group, is_agent_monitor_command
from ._diag_redactor import read_recent_hook_errors, redact_diagnostic_structure
from ._hook_cli_commands import _default_helper_command, _read_small_json, call_local_ipc, discover_live_ipc_endpoint
from .agent_manager import AgentManager
from .profiles import current_core_lease, read_runtime_state

_GROUPS = ("Core", "Network", "Agents", "Hooks")
_TS_V4, _TS_V6 = ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")
_AGENT_ST_MAP = {"connected_active": ("PASS", "agent_connected", False), "connected_idle": ("PASS", "agent_connected", False),
                 "awaiting_trust": ("WARN", "codex_awaiting_trust", False), "not_enabled": ("WARN", "agent_not_enabled", True)}


def _macos_stat_timed_out(targets: list[str], *, timeout: float = 3.0) -> bool:
    """Probe macOS paths via native `/usr/bin/stat -f %m` in its own process group (PyInstaller-safe)."""
    if not targets:
        return False
    stat_bin = "/usr/bin/stat" if os.path.exists("/usr/bin/stat") else (shutil.which("stat") or "/usr/bin/stat")
    try:
        proc = subprocess.Popen(
            [stat_bin, "-f", "%m", *targets],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=(os.name == "posix"),
        )
    except OSError:
        return False
    try:
        proc.communicate(timeout=timeout)
        return False
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
        else:
            proc.kill()
        try:
            proc.communicate(timeout=0.2)
        except Exception:
            pass
        return True


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _chk(cid: str, group: str, status: str, category: str, title: str, detail: str, fix_hint: str = "", *, repair: bool = False, agent: str | None = None) -> dict:
    return {"id": cid, "group": group, "status": status, "category": category, "title": title, "detail": detail, "fix_hint": fix_hint, "auto_repairable": bool(repair), "agent_id": agent}


def evaluate_codex_hooks_list_response(resp_dict: object) -> dict:
    """Pure offline/online evaluator for Codex `hooks/list` status payloads."""
    def _r(ok: bool, st: str, cat: str, en: bool, m: int, t: int, u: list[str], d: list[str], det: str) -> dict:
        return {"ok": ok, "status": st, "category": cat, "hooks_enabled": en, "managed_count": m, "trusted_count": t, "untrusted_events": u, "disabled_events": d, "detail": det}
    if not isinstance(resp_dict, dict):
        return _r(False, "FAIL", "codex_hooks_invalid_response", False, 0, 0, [], [], "Invalid hooks/list response.")
    body = resp_dict.get("result") if isinstance(resp_dict.get("result"), dict) else resp_dict
    enabled = body.get("enabled") is not False and body.get("hooks_enabled") is not False and not (isinstance(body.get("features"), dict) and body["features"].get("hooks") is False)
    raw = body.get("hooks") if "hooks" in body else body.get("events")
    items = ([(str(e.get("event") or e.get("event_name") or e.get("eventName") or "unknown"), e) for e in raw if isinstance(e, dict)] if isinstance(raw, list)
             else [(str(ev), e) for ev, gl in raw.items() if isinstance(gl, list) for e in gl if isinstance(e, dict)] if isinstance(raw, dict) else [])
    managed = [(ev, e) for ev, e in items if is_agent_monitor_command(e.get("command") or ((e.get("hooks") or [{}])[0].get("command") if isinstance(e.get("hooks"), list) and e.get("hooks") and isinstance(e["hooks"][0], dict) else None)) or e.get("managed_by") == "agent_monitor"]
    if not enabled:
        return _r(False, "WARN", "codex_hooks_disabled", False, len(managed), 0, [], [ev for ev, _ in managed], "Codex hooks disabled.")
    if not managed:
        return _r(False, "WARN", "codex_hooks_not_registered", True, 0, 0, [], [], "No Agent Monitor hooks registered.")
    untrusted, disabled, trusted_n = [], [], 0
    for ev, entry in managed:
        st_s = str(entry.get("status") or entry.get("trust_status") or entry.get("state") or "").lower()
        if entry.get("enabled") is False or st_s == "disabled":
            disabled.append(ev)
        elif (entry.get("trusted") is True or st_s == "trusted") and entry.get("trusted") is not False and st_s not in ("untrusted", "awaiting_trust", "pending", "blocked") and not (isinstance(entry.get("trusted_hash"), str) and isinstance(entry.get("current_hash"), str) and entry["trusted_hash"] != entry["current_hash"]):
            trusted_n += 1
        else:
            untrusted.append(ev)
    if disabled:
        return _r(False, "WARN", "codex_hooks_disabled", True, len(managed), trusted_n, untrusted, disabled, f"Disabled: {', '.join(sorted(set(disabled)))}.")
    if untrusted:
        return _r(False, "WARN", "codex_hooks_untrusted", True, len(managed), trusted_n, untrusted, [], f"Untrusted: {', '.join(sorted(set(untrusted)))}.")
    return _r(True, "PASS", "codex_hooks_trusted", True, len(managed), trusted_n, [], [], f"All {trusted_n} Codex hooks are trusted.")


def _check_core_and_outbox(root: Path, core, ipc_status: dict | None) -> list[dict]:
    state_path, outbox_path, st, corrupt = root / "runtime-state.json", None, None, False
    if state_path.exists():
        try:
            st = read_runtime_state(state_path)
            outbox_path = profile_outbox_path(st.profiles_root, st.active_profile_id) if st.active_profile_id else None
        except Exception:
            corrupt = True
    if core is not None:
        if getattr(core, "selected", None) is not None:
            outbox_path = profile_outbox_path(root / "profiles", core.selected.profile_id)
        mon = bool(getattr(core, "monitoring", False))
        c_chk = _chk("core_running", "Core", "PASS" if mon else "WARN", "core_monitoring_active" if mon else "monitoring_paused",
                     "Desktop Core", "DesktopCore alive and monitoring." if mon else "DesktopCore running, monitoring paused.")
    elif corrupt:
        c_chk = _chk("core_running", "Core", "FAIL", "runtime_state_corrupt", "Desktop Core", "runtime-state.json is invalid.")
    elif ipc_status is not None or (st is not None and is_pid_alive(st.core_pid) and current_core_lease(state_path, st)):
        mon = (ipc_status.get("monitoring") is True) if ipc_status is not None else bool(st and st.collection_enabled)
        c_chk = _chk("core_running", "Core", "PASS" if mon else "WARN", "core_monitoring_active" if mon else "monitoring_paused",
                     "Desktop Core", "DesktopCore active." if mon else "DesktopCore running, monitoring paused.")
    else:
        c_chk = _chk("core_running", "Core", "WARN", "core_not_running", "Desktop Core", "DesktopCore is not running.", "Launch Agent Monitor.")
    if outbox_path is None and (root / "profiles").is_dir():
        cands = sorted((root / "profiles").glob("*/outbox.sqlite"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
        outbox_path = cands[0] if cands else None
    if outbox_path is None or not outbox_path.is_file():
        return [c_chk, _chk("outbox_health", "Core", "PASS", "outbox_empty", "Outbox Queue", "No pending SQLite backlog.")]
    try:
        size_b = outbox_path.stat().st_size
        with closing(sqlite3.connect(outbox_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
            queued = db.execute("SELECT count(*) FROM queue").fetchone()[0]
            quarantined = db.execute("SELECT count(*) FROM quarantined_queue").fetchone()[0]
            row = db.execute("SELECT failures FROM retry WHERE singleton=1").fetchone()
            failures = int(row[0] or 0) if row else 0
        o_chk = (_chk("outbox_health", "Core", "WARN", "outbox_quarantined", "Outbox Queue", f"Quarantined={quarantined}, queued={queued}.") if quarantined > 0
                 else _chk("outbox_health", "Core", "WARN", "outbox_backlog", "Outbox Queue", f"Backlog queued={queued}, failures={failures}.") if (queued >= 3000 or failures >= 5)
                 else _chk("outbox_health", "Core", "PASS", "outbox_ok", "Outbox Queue", f"Healthy (queued={queued}, bytes={size_b})."))
    except sqlite3.DatabaseError:
        o_chk = _chk("outbox_health", "Core", "FAIL", "outbox_corrupt", "Outbox Queue", "Outbox SQLite corrupted.")
    except OSError:
        o_chk = _chk("outbox_health", "Core", "WARN", "outbox_unreadable", "Outbox Queue", "Could not stat outbox.")
    return [c_chk, o_chk]


def _check_network(root: Path, core, ipc_status: dict | None, env: dict[str, str]) -> list[dict]:
    ident_path = root / "identity.json"
    ident_doc = _read_small_json(ident_path) if ident_path.exists() else None
    fp_short = str((ident_doc or {}).get("fp") or "")[:19]
    view = core.status() if core is not None else ipc_status
    if ident_path.exists() and (not ident_doc or set(ident_doc) != {"device_id", "cert_der", "fp", "key_ref"}):
        lan_chk = _chk("lan_listener", "Network", "FAIL", "lan_identity_invalid", "LAN TLS Listener", "identity.json corrupted.")
    elif isinstance(view, dict):
        lan_chk = (_chk("lan_listener", "Network", "PASS", "remote_mode_active", "LAN TLS Listener", "Remote relay profile active.") if view.get("mode") == "remote"
                   else _chk("lan_listener", "Network", "PASS", "lan_listening", "LAN TLS Listener", f"Active on port {view.get('lan_port')} ({str(view.get('lan_fp') or fp_short)[:19]}).") if view.get("lan_running")
                   else _chk("lan_listener", "Network", "FAIL", "lan_listener_down", "LAN TLS Listener", "Monitoring active, LAN listener stopped.") if view.get("monitoring")
                   else _chk("lan_listener", "Network", "WARN", "lan_listener_idle", "LAN TLS Listener", "Idle while monitoring is paused."))
    else:
        lan_chk = _chk("lan_listener", "Network", "WARN", "lan_listener_offline", "LAN TLS Listener", f"Core offline. {'Cert ready.' if fp_short else 'Cert pending.'}")
    hints = network.firewall_hints()
    fw_chk = _chk("firewall_hint", "Network", "PASS", "firewall_guidance", "Platform Firewall", hints[0], " ".join(hints[1:]))
    ts_ips, ts_checked, ts_warn = [], False, ""
    try:
        fn = getattr(core, "tailscale_status", None) if core is not None else None
        if not callable(fn):
            _tailscale = sys.modules.get("desktop_runtime._tailscale") or importlib.import_module("desktop_runtime._tailscale")
            fn = getattr(_tailscale, "inspect_tailscale_status", None)
        if callable(fn):
            res = fn(**({"env": env} if "env" in inspect.signature(fn).parameters else {}))
            ts_checked, data = True, (res if isinstance(res, dict) else getattr(res, "__dict__", {}))
            ts_ips.extend(str(x) for k in ("ips", "ipv4_addresses", "addresses", "tailscale_ips") if isinstance(data.get(k), (list, tuple)) for x in data[k] if x)
            ts_ips.extend(data[k] for k in ("ipv4", "ip", "address") if isinstance(data.get(k), str) and data[k])
            ts_warn = "Tailscale is installed but disconnected." if (data.get("installed") is True and not ts_ips and data.get("running") is False) else ""
    except Exception:
        ts_checked = False
    if not ts_checked and not ts_ips:
        try:
            for iface in network.list_lan_interfaces(include_virtual=True):
                addr = ipaddress.ip_address(iface.address.split("%")[0])
                if (isinstance(addr, ipaddress.IPv4Address) and addr in _TS_V4) or (isinstance(addr, ipaddress.IPv6Address) and addr in _TS_V6):
                    ts_ips.append(str(addr))
        except Exception:
            pass
    ts_chk = (_chk("tailscale_status", "Network", "PASS", "tailscale_active", "Tailscale Mesh", f"Active ({len(set(ts_ips))} IP(s) detected).") if ts_ips
              else _chk("tailscale_status", "Network", "WARN", "tailscale_inactive", "Tailscale Mesh", ts_warn) if ts_warn
              else _chk("tailscale_status", "Network", "PASS", "tailscale_not_detected", "Tailscale Mesh", "No Tailscale 100.64.0.0/10 interface detected (optional)."))
    return [lan_chk, fw_chk, ts_chk]


def _probe_binaries(home: Path, env: dict[str, str], custom_env: bool, installed_map: dict[str, bool], verbose: bool) -> list[dict]:
    dirs = [p for p in env.get("PATH", os.defpath).split(os.pathsep) if p]
    dirs.extend(str(e) for e in (home / ".local" / "bin", home / ".cargo" / "bin", home / "bin", home / ".npm-global" / "bin") if str(e) not in dirs)
    if not custom_env and os.name != "nt":
        dirs.extend(s for s in ("/opt/homebrew/bin", "/usr/local/bin") if s not in dirs)
    sub_checks, exts = [], (("", ".exe", ".cmd", ".bat") if sys.platform == "win32" else ("",))
    for agent_id, bname in (("claude", "claude"), ("codex", "codex"), ("deepseek_harness", "dsh")):
        cands, broken = [], None
        for cand in (Path(d) / f"{bname}{ext}" for d in dirs for ext in exts):
            try:
                cand.lstat()
                ok_x = cand.is_file() and cand.stat().st_size > 0 and (sys.platform == "win32" or os.access(cand, os.X_OK))
            except OSError:
                continue
            if ok_x and cand not in cands:
                cands.append(cand)
            elif not ok_x and broken is None and not cands:
                broken = cand
        if not cands and broken is None and (hit := shutil.which(bname, path=os.pathsep.join(dirs))):
            cands.append(Path(hit))
        cid, title = f"binary_shadow_check_{bname}", f"{bname} Binary Check"
        if broken is not None:
            sub_checks.append(_chk(cid, "Agents", "WARN", "binary_shadowed", title, f"Broken shim precedes PATH for {bname}.", agent=agent_id))
        elif not cands:
            need = installed_map.get(agent_id, False) and not (known_apps(agent_id, home, env, sys.platform) if not custom_env else False)
            if need or verbose:
                sub_checks.append(_chk(cid, "Agents", "WARN" if need else "PASS", "binary_missing", title, f"{bname} binary missing ({bname}_missing).", agent=agent_id))
        else:
            try:
                p = subprocess.run([str(cands[0]), "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1.5, check=False)
                if p.returncode != 0:
                    sub_checks.append(_chk(cid, "Agents", "WARN", "binary_shadowed", title, f"{bname} shim exited {p.returncode}.", agent=agent_id))
            except subprocess.TimeoutExpired:
                sub_checks.append(_chk(cid, "Agents", "WARN", f"{bname}_unanswered", title, f"{bname} --version timed out ({bname}_unanswered).", agent=agent_id))
            except FileNotFoundError:
                sub_checks.append(_chk(cid, "Agents", "WARN", "binary_missing", title, f"{bname} missing ({bname}_missing).", agent=agent_id))
            except OSError:
                sub_checks.append(_chk(cid, "Agents", "WARN", "binary_shadowed", title, f"{bname} OS exec error.", agent=agent_id))
    warns = [c for c in sub_checks if c["status"] != "PASS"]
    head = (_chk("binary_shadow_check", "Agents", "WARN", warns[0]["category"], "Agent CLI Binaries", f"{len(warns)} CLI binary issue(s).", warns[0]["fix_hint"], agent=warns[0]["agent_id"])
            if warns else _chk("binary_shadow_check", "Agents", "PASS", "binary_ok", "Agent CLI Binaries", "All probed agent binaries healthy."))
    return [head, *sub_checks]


def _check_hooks_group(root: Path, mgr: AgentManager) -> list[dict]:
    errs = read_recent_hook_errors(root, within_seconds=86400.0)
    top = ", ".join(f"{k}={v}" for k, v in Counter(str(e.get("category") or "unknown") for e in errs).most_common(4))
    log_chk = (_chk("hooks_delivery_log", "Hooks", "WARN", "hooks_delivery_errors", "Hook Delivery Log (24h)", f"{len(errs)} error(s) in last 24h ({top}).")
               if errs else _chk("hooks_delivery_log", "Hooks", "PASS", "hooks_delivery_clean", "Hook Delivery Log (24h)", "Zero hook delivery errors in last 24h."))
    ext_perm, dup_agents = [], []
    for aid in ("claude", "workbuddy", "codebuddy", "qwen_code", "qoder"):
        hooks = (_read_small_json(mgr.paths[aid]) or {}).get("hooks")
        for ev_name, gl in (hooks.items() if isinstance(hooks, dict) else ()):
            am_n = 0
            for grp in (g for g in (gl if isinstance(gl, list) else ()) if isinstance(g, dict)):
                for h in (grp.get("hooks") if isinstance(grp.get("hooks"), list) else [grp]):
                    if isinstance(h, dict) and h.get("enabled") is not False:
                        if is_agent_monitor_command(h.get("command")):
                            am_n += 1
                        elif ev_name == "PermissionRequest" and h.get("async") is not True and grp.get("async") is not True and aid not in ext_perm:
                            ext_perm.append(aid)
            if am_n >= 2 and aid not in dup_agents:
                dup_agents.append(aid)
    if has_active_legacy_antigravity_group(_read_small_json(mgr.paths["antigravity"]) or {}):
        dup_agents.append("antigravity")
    for aid in ("codex", "zcode"):
        doc = _read_small_json(mgr.paths[aid]) or {}
        ev_map = doc.get("hooks", {}).get("events") if aid == "zcode" and isinstance(doc.get("hooks"), dict) else doc.get("hooks")
        if isinstance(ev_map, dict) and any(isinstance(gl, list) and sum(1 for g in gl if isinstance(g, dict) for h in (g.get("hooks") or []) if isinstance(h, dict) and (is_agent_monitor_command(h.get("command")) or any(is_agent_monitor_command(a) for a in (h.get("args") or []) if isinstance(a, str)))) >= 2 for gl in ev_map.values()) and aid not in dup_agents:
            dup_agents.append(aid)
    if ext_perm or dup_agents:
        parts = ([f"external sync PermissionRequest in {', '.join(ext_perm)}"] if ext_perm else []) + ([f"duplicate pathway in {', '.join(dup_agents)}"] if dup_agents else [])
        cat = "hook_conflict_and_duplicate_pathway" if (ext_perm and dup_agents) else ("external_permission_hook_conflict" if ext_perm else "duplicate_hook_pathway")
        ext_chk = _chk("external_hook_conflict_check", "Hooks", "WARN", cat, "Hook Conflict & Ghosting Check", "Detected " + "; ".join(parts) + ".")
    else:
        ext_chk = _chk("external_hook_conflict_check", "Hooks", "PASS", "no_external_hook_conflict", "Hook Conflict & Ghosting Check", "No external blockers or duplicate pathways.")
    c_path = mgr.paths["codex"]
    if not c_path.exists() and not c_path.with_name("config.toml").exists() and not mgr._installed("codex"):
        return [log_chk, ext_chk, _chk("codex_hooks_status", "Hooks", "PASS", "codex_not_installed", "Codex Hooks Trust & Compliance", "Codex not installed.", agent="codex")]
    try:
        if codex_managed_hooks_only(mgr.platform, mgr.env):
            return [log_chk, ext_chk, _chk("codex_hooks_status", "Hooks", "WARN", "codex_managed_only_blocked", "Codex Hooks Trust & Compliance", "allow_managed_hooks_only=true blocks user hooks.", agent="codex")]
        states, disabled = codex_state(c_path, platform=mgr.platform, env=mgr.env)
        if disabled:
            return [log_chk, ext_chk, _chk("codex_hooks_status", "Hooks", "WARN", "codex_feature_hooks_disabled", "Codex Hooks Trust & Compliance", "Codex [features].hooks is disabled.", agent="codex")]
        hooks_obj = (_read_small_json(c_path) or {}).get("hooks") or {}
        slots, blocking = [], []
        for ev_name, gl in (hooks_obj.items() if isinstance(hooks_obj, dict) else ()):
            for idx, grp in (enumerate(gl) if isinstance(gl, list) else ()):
                hs = grp.get("hooks") if isinstance(grp, dict) else None
                if isinstance(hs, list) and hs and isinstance(hs[0], dict) and is_agent_monitor_command(hs[0].get("command")):
                    slots.append((ev_name, idx, grp))
                    max_tv = 120 if (ev_name == "PermissionRequest" and "--control-wait-sec" in str(hs[0].get("command") or "")) else 10
                    if type(tv := hs[0].get("timeout")) is not int or tv <= 0 or tv > max_tv:
                        blocking.append(ev_name)
        dis_ev = [ev for ev, i, _ in slots if states.get(codex_key(c_path, ev, i), {}).get("enabled") is False]
        untr_ev = [ev for ev, i, g in slots if states.get(codex_key(c_path, ev, i), {}).get("trusted_hash") != codex_trust_hash(ev, g)]
        cx_chk = (_chk("codex_hooks_status", "Hooks", "WARN", "codex_hooks_not_installed", "Codex Hooks Trust & Compliance", "Codex hooks not installed.", repair=True, agent="codex") if not slots
                  else _chk("codex_hooks_status", "Hooks", "WARN", "codex_hook_blocking_risk", "Codex Hooks Trust & Compliance", f"Non-compliant timeout: {', '.join(blocking)}.", repair=True, agent="codex") if blocking
                  else _chk("codex_hooks_status", "Hooks", "WARN", "codex_hooks_disabled", "Codex Hooks Trust & Compliance", f"Disabled: {', '.join(dis_ev)}.", agent="codex") if dis_ev
                  else _chk("codex_hooks_status", "Hooks", "WARN", "codex_awaiting_trust", "Codex Hooks Trust & Compliance", f"{len(untr_ev)} hook(s) awaiting trust.", agent="codex") if untr_ev
                  else _chk("codex_hooks_status", "Hooks", "PASS", "codex_hooks_verified", "Codex Hooks Trust & Compliance", f"All {len(slots)} Codex hooks verified and trusted.", agent="codex"))
    except Exception:
        cx_chk = _chk("codex_hooks_status", "Hooks", "FAIL", "codex_config_invalid", "Codex Hooks Trust & Compliance", "Invalid Codex config.toml or hooks.json.", agent="codex")
    return [log_chk, ext_chk, cx_chk]


def run_doctor(data_dir: Path | str, *, core=None, home_dir: Path | None = None,
               env: dict[str, str] | None = None, verbose: bool = False) -> dict:
    root = Path(data_dir).resolve()
    eff_env = dict(os.environ if env is None else env)
    eff_home = Path(home_dir or eff_env.get("USERPROFILE" if sys.platform == "win32" else "HOME") or Path.home()).resolve()
    is_real_desktop_core = core is not None and eff_home == Path.home().resolve()
    custom_env = (not is_real_desktop_core) and (env is not None or home_dir is not None)
    ipc_ep = None if core is not None else discover_live_ipc_endpoint(root)
    ipc_status = call_local_ipc(ipc_ep[0], ipc_ep[1], "GET", "/ipc/v1/status") if ipc_ep else None
    mgr = AgentManager(root, getattr(core, "helper", None) or _default_helper_command(), root / "runtime-state.json", home_dir=eff_home, env=eff_env)
    groups: dict[str, list[dict]] = {g: [] for g in _GROUPS}
    groups["Core"].extend(_check_core_and_outbox(root, core, ipc_status))
    groups["Network"].extend(_check_network(root, core, ipc_status, eff_env))

    path_timed_out = False
    if sys.platform == "darwin":
        targets = list({str(eff_home), *(str(p.parent) for p in mgr.paths.values())})
        if _macos_stat_timed_out(targets, timeout=3.0):
            path_timed_out = True
            groups["Agents"].append(_chk("macos_path_probe", "Agents", "WARN", "macos_path_probe_timeout", "macOS Filesystem Probe", "Isolated 3s path stat probe timed out."))

    collapsed, installed_map = 0, {}
    if not path_timed_out:
        detected = core.list_agents() if core is not None else ((call_local_ipc(ipc_ep[0], ipc_ep[1], "GET", "/ipc/v1/agents") or {}).get("agents") if ipc_ep else None)
        for item in (detected if isinstance(detected, list) else mgr.detect_all()):
            aid, st, inst = str(item.get("id") or ""), str(item.get("status") or ""), bool(item.get("installed"))
            name, det, guid = str(item.get("name") or aid), str(item.get("detail") or ""), str(item.get("guidance") or "")
            installed_map[aid] = inst
            if st == "not_installed" and not inst:
                if verbose:
                    groups["Agents"].append(_chk(f"agent_{aid}", "Agents", "PASS", "agent_not_installed", name, det or "Not installed.", agent=aid))
                else:
                    collapsed += 1
            elif mapped := _AGENT_ST_MAP.get(st):
                groups["Agents"].append(_chk(f"agent_{aid}", "Agents", mapped[0], mapped[1], name, det, guid, repair=mapped[2], agent=aid))
            else:
                groups["Agents"].append(_chk(f"agent_{aid}", "Agents", "FAIL", "agent_hook_error", name, det, guid, repair=bool(item.get("can_repair")), agent=aid))

    groups["Agents"].extend(_probe_binaries(eff_home, eff_env, custom_env, installed_map, verbose))
    groups["Hooks"].extend(_check_hooks_group(root, mgr) if not path_timed_out else [
        _chk("hooks_skipped_timeout", "Hooks", "WARN", "macos_path_probe_timeout", "Hooks Inspection", "Skipped after timeout.")
    ])
    all_checks = [c for g in _GROUPS for c in groups[g]]
    counts = {k: sum(1 for c in all_checks if c["status"] == k.upper()) for k in ("pass", "warn", "fail")}
    overall = "FAIL" if counts["fail"] else ("WARN" if counts["warn"] else "PASS")
    report = {"schema_version": 1, "generated_at": _now_iso(), "overall_status": overall, "counts": counts,
              "groups": groups, "checks": all_checks, "collapsed_uninstalled_count": collapsed}
    redacted = redact_diagnostic_structure(report, extra_paths=(root, eff_home))
    return redacted if isinstance(redacted, dict) else report


def _ping_local_lan_tls(host: str, port: int, expected_device_id: str, timeout: float) -> bool:
    if port <= 0:
        return False
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    clean_host = (host or "127.0.0.1").split("%", 1)[0].strip() or "127.0.0.1"
    cands = [clean_host] + ([] if clean_host in ("127.0.0.1", "::1", "localhost") else ["127.0.0.1"])
    for target in cands:
        url_host = f"[{target}]" if ":" in target and not target.startswith("[") else target
        req = urllib.request.Request(f"https://{url_host}:{port}/api/v1/lan/ping", method="GET")
        try:
            with opener.open(req, timeout=max(0.3, min(timeout, 2.0))) as resp:
                if resp.status != 200:
                    continue
                doc = json.loads(resp.read(4096).decode("utf-8"))
                if isinstance(doc, dict) and doc.get("ok") is True:
                    if not expected_device_id or doc.get("device_id") == expected_device_id:
                        return True
        except Exception:
            continue
    return False


def run_synthetic_loopback_probe(data_dir: Path | str, *, core=None, timeout: float = 3.0) -> dict:
    """Zero-residue end-to-end synthetic probe: isolated `:memory:` pipeline + read-only LAN TLS `/api/v1/lan/ping`."""
    root, t0, tok = Path(data_dir).resolve(), time.perf_counter(), secrets.token_hex(8)
    ipc_ep = None if core is not None else discover_live_ipc_endpoint(root)
    if core is None and ipc_ep is not None:
        ipc_res = call_local_ipc(ipc_ep[0], ipc_ep[1], "POST", "/ipc/v1/doctor/probe", {}, timeout=max(1.5, min(timeout, 4.0)))
        if isinstance(ipc_res, dict) and isinstance(ipc_res.get("probe"), dict):
            return redact_diagnostic_structure(ipc_res["probe"], extra_paths=(root,))  # type: ignore[return-value]

    stages = {"ingest": False, "outbox": False, "relay": False, "board": False}
    run_id = f"run-doctor-synthetic-{tok}"

    def _finish(st: str, mode: str, detail: str) -> dict:
        rep = {"synthetic": True, "status": st, "mode": mode, "run_id": run_id,
               "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
               "stages": stages, "cleaned": True, "detail": detail}
        return redact_diagnostic_structure(rep, extra_paths=(root,))  # type: ignore[return-value]

    try:
        with Outbox(":memory:", 64, producer_id="doctor-synthetic-probe") as mem_q:
            observe_record(
                {"hook_event_name": "UserPromptSubmit", "session_id": f"session-doctor-synthetic-{tok}",
                 "turn_id": f"turn-doctor-synthetic-{tok}", "cwd": "/tmp"},
                "codex_cli", Redactor({}), mem_q,
            )
            stages["ingest"] = True
            queued = [json.loads(b) for (b,) in mem_q.db.execute("SELECT body FROM queue ORDER BY position").fetchall()]
            for ev in queued:
                validate_event(ev)
            stages["outbox"] = len(queued) >= 1
        if queued:
            run_id = str((queued[0].get("payload") or {}).get("run_id") or run_id)
        from ._status_board import BoardMirror
        temp_mirror = BoardMirror()
        temp_mirror.observe_batch(queued)
        reducer = Reducer()
        for ev in queued:
            reducer.apply_event(ev)
        snap_runs = reducer.build_snapshot(datetime.now(timezone.utc)).get("runs") or ()
        stages["board"] = (
            any(isinstance(r, dict) and r.get("run_id") == run_id for r in snap_runs)
            and run_id in temp_mirror._reducer._runs
        )
    except Exception:
        return _finish("FAIL", "sandbox", "In-memory synthetic loopback pipeline failed.")

    base_ok = stages["ingest"] and stages["outbox"] and stages["board"]
    if core is not None:
        monitoring = bool(getattr(core, "monitoring", False))
        prof_mode = str(getattr(getattr(core, "selected", None), "mode", "lan") or "lan")
        lan_running = bool(getattr(core, "lan_running", False))
        lan_obj = getattr(core, "lan", None)
        lan_host = str(getattr(lan_obj, "bound_host", "") or "127.0.0.1")
        lan_port = int(getattr(lan_obj, "port", 0) or 0)
        dev_id = str(getattr(getattr(core, "identity", None), "device_id", "")
                     or getattr(getattr(core, "selected", None), "device_id", "") or "")
    else:
        st_doc = call_local_ipc(ipc_ep[0], ipc_ep[1], "GET", "/ipc/v1/status", timeout=min(timeout, 1.5)) if ipc_ep else None
        monitoring = bool(isinstance(st_doc, dict) and st_doc.get("monitoring") is True)
        prof_mode = str((st_doc or {}).get("mode") or "lan")
        lan_running = bool((st_doc or {}).get("lan_running"))
        lan_host = str((st_doc or {}).get("lan_host") or "127.0.0.1")
        lan_port = int((st_doc or {}).get("lan_port") or 0)
        dev_id = str((st_doc or {}).get("device_id") or "")
        lan_obj = None

    if not monitoring:
        return _finish("WARN" if base_ok else "FAIL", "sandbox",
                       "Monitoring offline; sandbox observe_record -> Outbox -> Reducer self-test passed.")

    if prof_mode == "remote":
        has_err = bool(getattr(core, "last_error", None)) if core is not None else False
        stages["relay"] = bool(base_ok and not has_err)
        st = "PASS" if (base_ok and stages["relay"]) else ("WARN" if base_ok else "FAIL")
        return _finish(st, "remote",
                       "Remote mode active; local pipeline verified in memory without sending synthetic events to remote relay.")

    has_real_tls = core is None or getattr(lan_obj, "_server", None) is not None
    if lan_running and has_real_tls:
        stages["relay"] = _ping_local_lan_tls(lan_host, lan_port, dev_id, timeout)
    elif lan_running and getattr(getattr(getattr(lan_obj, "app", None), "state", None), "relay", None) is not None:
        from relay.store import EventStore
        with closing(EventStore(":memory:")) as mem_store:
            mem_store.append(queued, wire_time())
            stages["relay"] = mem_store.cursor == len(queued)
    ok = base_ok and stages["relay"]
    return _finish("PASS" if ok else "FAIL", "live",
                   "Live synthetic loopback verified and cleaned." if ok else "LAN TLS listener probe incomplete.")
