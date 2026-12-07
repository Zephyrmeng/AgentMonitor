"""Find candidate LAN interfaces and report actionable local diagnostics."""
from dataclasses import dataclass
import ipaddress
import re
import socket
import sys

_VIRTUAL = re.compile(
    r"^(?:lo\d*$|utun|wg|tun|tap|tailscale|docker|veth|bridge|br-|virbr|vmnet|vbox|"
    r"awdl|llw|nan|gif|stf|ipsec|ppp|hamachi|zerotier|vnic|vEthernet|vpn|loopback)|"
    r"\b(?:virtual|vpn|tunnel|loopback|wi-fi direct|wireguard|hyper-v|teredo)\b", re.I,
)
_PHYSICAL = re.compile(r"^(?:en|eth|wlan|wlp|wi-fi|wifi|ethernet)", re.I)
_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")


def is_virtual_address(address) -> bool:
    parsed = ipaddress.ip_address(address) if isinstance(address, str) else address
    return isinstance(parsed, ipaddress.IPv4Address) and parsed in _FAKE_IP_NET


@dataclass(frozen=True)
class LanInterface:
    name: str
    address: str
    index: int = 0
    description: str = ""

    @property
    def family(self):
        return socket.AF_INET6 if ":" in self.address else socket.AF_INET

    @property
    def bind_host(self):
        address = ipaddress.ip_address(self.address)
        if self.family == socket.AF_INET6 and address.is_link_local and self.index:
            return f"{self.address}%{self.index}"
        return self.address


def list_lan_interfaces(*, include_virtual=False, adapters=None):
    active = None
    if adapters is None:
        from ._interfaces import active_interfaces
        active = active_interfaces()
        import ifaddr  # Provided by the desktop zeroconf dependency.
        adapters = ifaddr.get_adapters()
    result = []
    for adapter in adapters:
        name, description = adapter.name, adapter.nice_name or ""
        if active is not None and name not in active:
            continue
        kind, ipv6_index = active.get(name, (None, None)) if active is not None else (None, None)
        if not include_virtual and (
            kind in (23, 24, 131) or any(_VIRTUAL.search(label) for label in (name, description))
        ):
            continue
        for item in adapter.ips:
            raw = item.ip[0] if isinstance(item.ip, tuple) else item.ip
            address = ipaddress.ip_address(raw.split("%")[0])
            if address.is_loopback or address.is_unspecified or address.is_multicast:
                continue
            if not include_virtual and is_virtual_address(address):
                continue
            scope = item.ip[2] if isinstance(item.ip, tuple) else 0
            index = (ipv6_index or adapter.index) if address.version == 6 else adapter.index
            result.append(LanInterface(name, str(address), scope or index or 0, description))
    return result


def _default_addresses():
    addresses = set()
    # UDP connect resolves a route without sending packets.
    for family, target in ((socket.AF_INET, ("192.0.2.1", 9)),
                           (socket.AF_INET6, ("2001:db8::1", 9))):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as probe:
                probe.connect(target)
                addresses.add(probe.getsockname()[0].split("%")[0])
        except OSError:
            pass
    return addresses


def select_preferred_interface(interfaces=None):
    candidates = list_lan_interfaces() if interfaces is None else interfaces
    defaults = _default_addresses()
    return min(candidates, default=None, key=lambda item: (
        is_virtual_address(item.address),
        any(_VIRTUAL.search(label) for label in (item.name, item.description)),
        item.address not in defaults,
        not any(_PHYSICAL.search(label) for label in (item.name, item.description)),
        ipaddress.ip_address(item.address).is_link_local,
        item.family != socket.AF_INET,
    ))


def port_available(host, port):
    try:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            if sys.platform == "win32":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind((host, port))
            return True
    except OSError:
        return False


def firewall_hints():
    settings = {"win32": "Windows Defender Firewall (Private networks)",
                "darwin": "System Settings → Network → Firewall"}.get(sys.platform, "the local firewall")
    return (f"Allow AgentMonitor on this private network in {settings}.",
            "Connect both devices to the same network and check guest Wi-Fi client isolation.",
            "If discovery fails, check that local multicast DNS (UDP 5353) is allowed.")
