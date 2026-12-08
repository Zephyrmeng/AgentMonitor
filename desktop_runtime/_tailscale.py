"""Read-only Tailscale & multi-interface RFC1918 endpoint discovery for v1.2 pairing."""
from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time

from platform_adapters import network
from .pairing_uri import _alt_host

TAILSCALE_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_TS_IFACE_RE = re.compile(r"^(?:utun\d*|tun\d*|tailscale\d*)$|\btailscale\b", re.I)
_CREATE_NO_WINDOW = 0x08000000
_CACHE_TTL_S = 10.0
_CACHE_LOCK = threading.Lock()
_CACHED_STATUS: tuple[float, dict] | None = None

_GUIDANCE = {
    "ready": "已自动写入配对码，外出开启 Tailscale 可无缝续连。",
    "no_magicdns": "Tailscale IP 已自动写入配对码（建议在 Tailscale 开启 MagicDNS 获得固定域名）。",
    "not_running": "检测到已安装 Tailscale 但尚未连接，启动并登录后可自动加入配对码。",
    "not_installed": "未检测到 Tailscale（可选，仅在外出异地直连手机时需要）。",
}


def _decode_output(raw: bytes) -> str:
    if not raw:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        for enc in ("gbk", "gb18030", "latin-1"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
    return raw.decode("utf-8", errors="replace")


def find_tailscale_binary(
    *,
    env: dict[str, str] | None = None,
    home: Path | None = None,
    platform: str | None = None,
) -> str | None:
    eff_env = os.environ if env is None else env
    plat = sys.platform if platform is None else platform
    explicit = (eff_env.get("AGENT_MONITOR_TAILSCALE_BIN") or "").strip()
    if explicit:
        return explicit if Path(explicit).is_file() else None
    search_path = eff_env.get("PATH", os.defpath)
    found = shutil.which("tailscale.exe" if plat == "win32" else "tailscale", path=search_path) or shutil.which(
        "tailscale", path=search_path
    )
    if found:
        return found
    if plat == "test":
        return None
    base_home = Path(home) if home is not None else Path.home()
    candidates: list[Path] = []
    if plat == "darwin":
        candidates.extend([
            Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
            base_home / "Applications/Tailscale.app/Contents/MacOS/Tailscale",
            Path("/opt/homebrew/bin/tailscale"),
            Path("/usr/local/bin/tailscale"),
        ])
    elif plat == "win32":
        pf = Path(eff_env.get("ProgramFiles") or r"C:\Program Files")
        pf86 = Path(eff_env.get("ProgramFiles(x86)") or r"C:\Program Files (x86)")
        local = Path(eff_env.get("LOCALAPPDATA") or (base_home / "AppData/Local"))
        candidates.extend([
            pf / "Tailscale/tailscale.exe",
            pf86 / "Tailscale/tailscale.exe",
            local / "Tailscale/tailscale.exe",
        ])
    else:
        candidates.extend([Path("/usr/bin/tailscale"), Path("/usr/local/bin/tailscale")])
    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return None


def list_tailscale_interface_ips(*, adapters=None) -> list[str]:
    """Return IPv4 addresses in 100.64.0.0/10 bound ONLY on utun*/tun*/tailscale* adapters."""
    active = None
    if adapters is None:
        try:
            from platform_adapters._interfaces import active_interfaces
            import ifaddr
            active = active_interfaces()
            adapters = ifaddr.get_adapters()
        except Exception:
            return []
    ips: list[str] = []
    seen: set[str] = set()
    for adapter in adapters:
        raw_name = getattr(adapter, "name", "") or ""
        desc = getattr(adapter, "nice_name", "") or ""
        if active is not None and raw_name not in active:
            continue
        meta = active.get(raw_name) if active is not None else None
        friendly = meta[2] if isinstance(meta, tuple) and len(meta) >= 3 and meta[2] else ""
        labels = (raw_name, friendly, desc)
        if not any(lbl and _TS_IFACE_RE.search(lbl.strip()) for lbl in labels):
            continue
        for item in getattr(adapter, "ips", ()):
            raw_ip = item.ip[0] if isinstance(item.ip, tuple) else item.ip
            try:
                addr = ipaddress.ip_address(str(raw_ip).split("%")[0])
            except ValueError:
                continue
            if isinstance(addr, ipaddress.IPv4Address) and addr in TAILSCALE_CGNAT_NET:
                ip_str = str(addr)
                if ip_str not in seen:
                    seen.add(ip_str)
                    ips.append(ip_str)
    return ips


def _default_cli_runner(binary: str, env: dict[str, str] | None) -> tuple[int, str]:
    kw: dict = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "timeout": 3.0,
        "env": {**os.environ, **(env or {})},
    }
    if os.name == "nt":
        kw["creationflags"] = _CREATE_NO_WINDOW
    proc = subprocess.run([binary, "status", "--json"], **kw)
    return proc.returncode, _decode_output(proc.stdout or b"")


def inspect_tailscale_status(
    *,
    env: dict[str, str] | None = None,
    home: Path | None = None,
    platform: str | None = None,
    adapters=None,
    runner=None,
    use_cache: bool = False,
) -> dict[str, object]:
    """Classify Tailscale state into `not_installed / not_running / no_magicdns / ready` within 3s."""
    global _CACHED_STATUS
    now = time.monotonic()
    if use_cache:
        with _CACHE_LOCK:
            if _CACHED_STATUS is not None and (now - _CACHED_STATUS[0]) < _CACHE_TTL_S:
                return dict(_CACHED_STATUS[1])

    iface_ips = list_tailscale_interface_ips(adapters=adapters)
    binary = find_tailscale_binary(env=env, home=home, platform=platform)
    cli_doc: dict | None = None
    exec_fn = runner if runner is not None else _default_cli_runner

    if binary is not None:
        try:
            rc, out = exec_fn(binary, env)
            if rc == 0 and out.strip():
                parsed = json.loads(out)
                if isinstance(parsed, dict):
                    cli_doc = parsed
        except Exception:
            cli_doc = None

    backend_state = str(cli_doc.get("BackendState") or "") if isinstance(cli_doc, dict) else ""
    self_node = cli_doc.get("Self") if isinstance(cli_doc, dict) and isinstance(cli_doc.get("Self"), dict) else {}
    cli_ipv4: str | None = None
    for raw_ip in (self_node.get("TailscaleIPs") or []) if isinstance(self_node, dict) else []:
        try:
            ip_obj = ipaddress.ip_address(str(raw_ip).strip())
            if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in TAILSCALE_CGNAT_NET:
                cli_ipv4 = str(ip_obj)
                break
        except ValueError:
            continue

    raw_dns = str(self_node.get("DNSName") or "").strip().rstrip(".") if isinstance(self_node, dict) else ""
    tailnet = cli_doc.get("CurrentTailnet") if isinstance(cli_doc, dict) else None
    magic_enabled = (
        tailnet.get("MagicDNSEnabled") is not False if isinstance(tailnet, dict) else bool(raw_dns)
    )
    magic_dns = raw_dns if (raw_dns and magic_enabled and "." in raw_dns and _alt_host(raw_dns)) else None

    ipv4 = cli_ipv4 if (backend_state == "Running" and cli_ipv4) else (iface_ips[0] if iface_ips else None)
    running = bool(ipv4) and (backend_state in ("", "Running") or bool(iface_ips))
    installed = bool(binary is not None or iface_ips or cli_doc is not None)

    if not installed:
        status = "not_installed"
    elif not running:
        status = "not_running"
    elif not magic_dns:
        status = "no_magicdns"
    else:
        status = "ready"

    result: dict[str, object] = {
        "status": status,
        "installed": installed,
        "running": running,
        "ipv4": ipv4 if running else None,
        "magic_dns": magic_dns if running else None,
        "backend_state": backend_state or ("Running" if running else ("NotInstalled" if not installed else "Stopped")),
        "guidance": _GUIDANCE[status],
    }
    if use_cache:
        with _CACHE_LOCK:
            _CACHED_STATUS = (now, dict(result))
    return result


def list_physical_rfc1918_ips(*, adapters=None) -> list[str]:
    """Return active physical RFC1918 IPv4 addresses (excluding Fake-IP 198.18/15, link-local, Tailscale)."""
    out: list[str] = []
    seen: set[str] = set()
    try:
        phys = network.list_lan_interfaces(include_virtual=False, adapters=adapters)
    except Exception:
        return []
    for iface in phys:
        try:
            addr = ipaddress.ip_address(iface.address.split("%")[0])
        except ValueError:
            continue
        if (
            isinstance(addr, ipaddress.IPv4Address)
            and addr.is_private
            and addr not in TAILSCALE_CGNAT_NET
            and not network.is_virtual_address(addr)
            and not addr.is_loopback
        ):
            ip_str = str(addr)
            if ip_str not in seen:
                seen.add(ip_str)
                out.append(ip_str)
    return out


def collect_pairing_alt_endpoints(
    primary_host: str,
    primary_port: int,
    *,
    ts_status: dict[str, object] | None = None,
    adapters=None,
    bound_ips: set[str] | None = None,
    env: dict[str, str] | None = None,
    home: Path | None = None,
    platform: str | None = None,
) -> list[dict[str, object]]:
    """Build ordered `alt` endpoint dicts (`ts` IPv4, `ts` MagicDNS, secondary physical RFC1918 `lan`)."""
    clean_primary = primary_host.split("%")[0].strip()
    try:
        if ipaddress.ip_address(clean_primary).is_loopback:
            return []
    except ValueError:
        pass

    ts = ts_status if ts_status is not None else inspect_tailscale_status(
        env=env, home=home, platform=platform, adapters=adapters, use_cache=True,
    )
    candidates: list[dict[str, object]] = []
    ts_ip = ts.get("ipv4") if isinstance(ts, dict) and ts.get("running") else None
    ts_dns = ts.get("magic_dns") if isinstance(ts, dict) and ts.get("running") else None

    if isinstance(ts_ip, str) and ts_ip and ts_ip != clean_primary:
        if bound_ips is None or ts_ip in bound_ips:
            candidates.append({"kind": "ts", "host": ts_ip, "port": primary_port})
            if isinstance(ts_dns, str) and ts_dns and ts_dns.lower() != clean_primary.lower():
                candidates.append({"kind": "ts", "host": ts_dns, "port": primary_port})
    elif isinstance(ts_ip, str) and ts_ip == clean_primary and isinstance(ts_dns, str) and ts_dns:
        candidates.append({"kind": "ts", "host": ts_dns, "port": primary_port})

    for lan_ip in list_physical_rfc1918_ips(adapters=adapters):
        if lan_ip == clean_primary:
            continue
        if bound_ips is not None and lan_ip not in bound_ips:
            continue
        candidates.append({"kind": "lan", "host": lan_ip, "port": primary_port})
    return candidates
