"""Publish the LAN listener with only the frozen public DNS-SD fields."""
import ipaddress

from zeroconf import IPVersion, ServiceInfo, Zeroconf

from .pairing_uri import uuid4_string, valid_fingerprint, valid_name

SERVICE_TYPE = "_agentmonitor._tcp.local."


class LanAdvertiser:
    def __init__(self, device_id, alias, fp=None, *, zeroconf_factory=Zeroconf):
        if not uuid4_string(device_id) or not valid_name(alias) or (fp is not None and not valid_fingerprint(fp)):
            raise ValueError("Invalid LAN advertisement identity")
        self.device_id = device_id
        self.properties = {"v": "1", "did": device_id, "name": alias, "fp": fp[7:19] if fp else "none"}
        self._create_zeroconf = zeroconf_factory
        self._zeroconf = self._service = None

    def publish(self, address, port, *, tls_bound):
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if (tls_bound is not True or type(port) is not int or not 1 <= port <= 65535
                or ip.is_unspecified or ip.is_loopback or ip.is_multicast):
            raise ValueError("A bound LAN TLS listener is required for advertisement")
        self.stop()
        server = f"agentmonitor-{self.device_id}.local."
        info = ServiceInfo(SERVICE_TYPE, f"{self.device_id}.{SERVICE_TYPE}", addresses=[ip.packed],
                           port=port, properties=self.properties, server=server)
        ip_version = IPVersion.V4Only if ip.version == 4 else IPVersion.V6Only
        interface = str(ip)
        if ip.version == 6:
            import socket
            _, separator, scope = address.partition("%")
            if separator:
                interface = int(scope) if scope.isdecimal() else socket.if_nametoindex(scope)
            else:
                # Zeroconf accepts interface indices for IPv6 multicast.
                from platform_adapters.network import list_lan_interfaces
                match = next((item for item in list_lan_interfaces() if item.address == str(ip)), None)
                if match is None or not match.index:
                    raise ValueError("IPv6 interface index unavailable for mDNS")
                interface = match.index
        zeroconf = self._create_zeroconf(interfaces=[interface], ip_version=ip_version)
        try:
            zeroconf.register_service(info)
        except BaseException:
            zeroconf.close()
            raise
        self._zeroconf, self._service = zeroconf, info

    def stop(self):
        zeroconf, self._zeroconf = self._zeroconf, None
        info, self._service = self._service, None
        if zeroconf is not None:
            try:
                zeroconf.unregister_service(info)
            finally:
                zeroconf.close()
