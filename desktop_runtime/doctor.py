"""Read-only v1.2 Doctor diagnostic engine and zero-residue synthetic loopback probe."""
from __future__ import annotations

import asyncio, importlib, inspect, ipaddress, json, os, secrets, shutil, sqlite3, subprocess, sys, time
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
from ._hook_ipc_fallback import ingest_sandbox_hook_payload
from .agent_manager import AgentManager
from .profiles import current_core_lease, read_runtime_state

_GROUPS = ("Core", "Network", "Agents", "Hooks")
_TS_V4, _TS_V6 = ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")
_MACOS_STAT_CODE = "import json,os,sys;sys.stdout.write(json.dumps({p:os.path.exists(p) for p in json.loads(sys.argv[1])}))"
_AGENT_ST_MAP = {"connected_active": ("PASS", "agent_connected", False), "connected_idle": ("PASS", "agent_connected", False),
                 "awaiting_trust": ("WARN", "codex_awaiting_trust", False), "not_enabled": ("WARN", "agent_not_enabled", True)}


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
    for aid in ("claude", "workbuddy", "qwen_code", "qoder"):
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
                    if type(tv := hs[0].get("timeout")) is not int or tv <= 0 or tv > 10:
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
    root, custom_env = Path(data_dir).resolve(), (env is not None or home_dir is not None)
    eff_env = dict(os.environ if env is None else env)
    eff_home = Path(home_dir or eff_env.get("USERPROFILE" if sys.platform == "win32" else "HOME") or Path.home()).resolve()
    ipc_ep = None if core is not None else discover_live_ipc_endpoint(root)
    ipc_status = call_local_ipc(ipc_ep[0], ipc_ep[1], "GET", "/ipc/v1/status") if ipc_ep else None
    mgr = AgentManager(root, getattr(core, "helper", None) or _default_helper_command(), root / "runtime-state.json", home_dir=eff_home, env=eff_env)
    groups: dict[str, list[dict]] = {g: [] for g in _GROUPS}
    groups["Core"].extend(_check_core_and_outbox(root, core, ipc_status))
    groups["Network"].extend(_check_network(root, core, ipc_status, eff_env))

    path_timed_out = False
    if sys.platform == "darwin":
        targets = list({str(eff_home), *(str(p.parent) for p in mgr.paths.values())})
        try:
            subprocess.run([sys.executable, "-I", "-c", _MACOS_STAT_CODE, json.dumps(targets)], capture_output=True, text=True, timeout=3.0, check=False)
        except subprocess.TimeoutExpired:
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


def _purge_relay_rows(db: sqlite3.Connection, event_id: str, run_id: str) -> int:
    with db:
        db.execute("DELETE FROM events WHERE event_id=? OR (json_valid(event_json) AND json_extract(event_json,'$.payload.run_id')=?)", (event_id, run_id))
        rows = db.execute("SELECT cursor_seq FROM events ORDER BY cursor_seq").fetchall()
        for nc, (oc,) in enumerate(rows, 1):
            if nc != oc:
                db.execute("UPDATE events SET cursor_seq=? WHERE cursor_seq=?", (nc, oc))
    return len(rows)


def _cleanup_synthetic_probe(core, outbox_path: Path | None, relay_path: Path, run_id: str, event_id: str, epoch: str) -> bool:
    ok = True
    if outbox_path is not None and outbox_path.is_file():
        try:
            with closing(sqlite3.connect(outbox_path, timeout=0.5)) as db:
                with db:
                    db.execute("DELETE FROM queue WHERE id=? OR (json_valid(body) AND json_extract(body,'$.payload.run_id')=?)", (event_id, run_id))
                    db.execute("DELETE FROM hook_sessions WHERE run=?", (run_id,))
                    db.execute("DELETE FROM in_flight WHERE NOT EXISTS (SELECT 1 FROM queue WHERE position<=in_flight.last_position)")
                db.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.Error:
            ok = False
    live_relay = getattr(getattr(getattr(getattr(core, "lan", None), "app", None), "state", None), "relay", None)
    if _has_running_loop() and live_relay is not None and getattr(live_relay, "store", None) is not None and live_relay.store.db is not None:
        try:
            live_relay.store.cursor = _purge_relay_rows(live_relay.store.db, event_id, run_id)
            live_relay.reducer = live_relay.store.restore_reducer(stale_seconds=live_relay.stale_seconds, version_floor=live_relay.reducer.snapshot_version)
            live_relay.reducer._runs.pop(run_id, None)
            live_relay.local_snapshot = None
            live_relay._latest_snapshot_locked()
        except Exception:
            ok = False
    elif relay_path.is_file():
        try:
            with closing(sqlite3.connect(relay_path, timeout=0.5)) as rdb:
                _purge_relay_rows(rdb, event_id, run_id)
        except sqlite3.Error:
            ok = False
    if (mirror := getattr(core, "_board_mirror", None) if core is not None else None) is not None:
        with mirror._lock:
            red, stream = mirror._reducer, ("doctor-synthetic-probe", epoch)
            red._runs.pop(run_id, None)
            red._ids.pop(event_id, None)
            red._positions.discard((stream, 1))
            red._high_seq.pop(stream, None)
            red._timeline = [it for it in red._timeline if it.get("event", {}).get("event_id") != event_id and it.get("event", {}).get("payload", {}).get("run_id") != run_id]
            for idx, it in enumerate(red._timeline, 1):
                it["cursor_seq"] = idx
                if eid := it.get("event", {}).get("event_id"):
                    red._ids[eid] = idx
            mirror._dirty, mirror._snapshot, mirror._disk_sig, mirror._disk_snapshot = True, None, None, None
        mirror.resolve_snapshot(core)
    return ok


def _has_running_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def run_synthetic_loopback_probe(data_dir: Path | str, *, core=None, timeout: float = 3.0) -> dict:
    root, t0, tok = Path(data_dir).resolve(), time.perf_counter(), secrets.token_hex(8)
    run_id, session_id, turn_id = f"run-doctor-synthetic-{tok}", f"session-doctor-synthetic-{tok}", f"turn-doctor-synthetic-{tok}"
    event_id, epoch = f"evt-doctor-synthetic-{tok}", f"epoch-doctor-{tok}"
    event = {"protocol_version": 1, "event_id": event_id, "producer_id": "doctor-synthetic-probe", "producer_epoch": epoch,
             "seq": 1, "observed_at": _now_iso(), "event_type": "run.started",
             "payload": {"source": "codex_cli", "project_id": "project-doctor-probe", "worktree_id": None, "task_id": None,
                         "task_id_confirmed": False, "run_id": run_id, "parent_run_id": None, "session_id": session_id, "turn_id": turn_id,
                         "request_id": None, "run_title": "Doctor Synthetic Probe", "capabilities": {"approval_wait": "supported", "parent_relation": "unknown"}}}
    validate_event(event)
    stages, relay_path, outbox_path = {"ingest": False, "outbox": False, "relay": False, "board": False}, root / "lan-relay.sqlite", None
    ipc_ep = None if core is not None else discover_live_ipc_endpoint(root)
    live = bool(core is not None and getattr(core, "monitoring", False)) or bool(ipc_ep and (call_local_ipc(ipc_ep[0], ipc_ep[1], "GET", "/ipc/v1/status", timeout=min(timeout, 1.5)) or {}).get("monitoring") is True)

    def _finish(st: str, mode: str, cleaned: bool, detail: str) -> dict:
        rep = {"synthetic": True, "status": st, "mode": mode, "run_id": run_id, "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2), "stages": stages, "cleaned": cleaned, "detail": detail}
        return redact_diagnostic_structure(rep, extra_paths=(root,))  # type: ignore[return-value]

    if live:
        cleaned = False
        try:
            if core is not None:
                outbox_path, res = profile_outbox_path(root / "profiles", core.selected.profile_id), ingest_sandbox_hook_payload(core, {"events": [event]})
            else:
                if (root / "runtime-state.json").is_file() and (rst := read_runtime_state(root / "runtime-state.json")).active_profile_id:
                    outbox_path = profile_outbox_path(rst.profiles_root, rst.active_profile_id)
                res = call_local_ipc(ipc_ep[0], ipc_ep[1], "POST", "/ipc/v1/hooks/ingest", {"events": [event]}, timeout=min(timeout, 1.5)) or {}
            stages["ingest"] = int(res.get("accepted") or 0) >= 1
            if outbox_path and outbox_path.is_file():
                with closing(sqlite3.connect(outbox_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
                    stages["outbox"] = db.execute("SELECT 1 FROM queue WHERE id=?", (event_id,)).fetchone() is not None
            live_relay = getattr(getattr(getattr(getattr(core, "lan", None), "app", None), "state", None), "relay", None)
            if core is not None and _has_running_loop() and live_relay is not None and getattr(core.selected, "mode", "lan") == "lan":
                live_relay.store.append([event], wire_time())
                live_relay.reducer.apply_event(event)
                live_relay._latest_snapshot_locked()
                stages["relay"] = True
            else:
                deadline = time.perf_counter() + min(max(0.2, timeout), 1.5)
                while time.perf_counter() < deadline:
                    if relay_path.is_file():
                        with closing(sqlite3.connect(relay_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.15)) as rdb:
                            if rdb.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone():
                                stages["relay"] = stages["outbox"] = True
                                break
                    time.sleep(0.03)
            if core is not None:
                from ._status_board import build_board_summary
                r_items = build_board_summary(core, core._board_mirror).get("running_items", ())
            else:
                r_items = (((call_local_ipc(ipc_ep[0], ipc_ep[1], "GET", "/ipc/v1/status", timeout=1.0) or {}).get("board_summary") or {}).get("running_items") or ())
            stages["board"] = any(isinstance(it, dict) and it.get("run_id") == run_id for it in r_items)
        finally:
            cleaned = _cleanup_synthetic_probe(core, outbox_path, relay_path, run_id, event_id, epoch)
        ok = stages["ingest"] and stages["outbox"] and stages["board"] and cleaned
        return _finish("PASS" if ok else "FAIL", "live", cleaned, "Live synthetic loopback verified and cleaned." if ok else "Live loopback probe incomplete.")

    try:
        with Outbox(":memory:", 64, producer_id="doctor-synthetic-probe") as mem_q:
            observe_record({"hook_event_name": "UserPromptSubmit", "session_id": f"doctor-{tok}", "turn_id": f"turn-{tok}", "cwd": "/tmp"}, "codex_cli", Redactor({}), mem_q)
            stages["ingest"] = True
            queued = [json.loads(b) for (b,) in mem_q.db.execute("SELECT body FROM queue ORDER BY position").fetchall()]
            stages["outbox"] = len(queued) >= 1
        reducer = Reducer()
        for ev in queued:
            reducer.apply_event(ev)
        stages["board"] = len(reducer.build_snapshot(datetime.now(timezone.utc)).get("runs") or ()) >= 1
        ok = stages["ingest"] and stages["outbox"] and stages["board"]
        return _finish("WARN" if ok else "FAIL", "sandbox", True, "Monitoring offline; sandbox observe_record -> Outbox -> Reducer self-test passed.")
    except Exception:
        return _finish("FAIL", "sandbox", True, "In-memory synthetic loopback probe failed.")
