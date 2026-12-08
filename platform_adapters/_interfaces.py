"""Obtain interface operational state omitted by ifaddr's address model."""
import ctypes as c
import os


def _active_posix():
    class IfAddress(c.Structure):
        pass

    pointer = c.POINTER(IfAddress)
    IfAddress._fields_ = [("next", pointer), ("name", c.c_char_p), ("flags", c.c_uint)]
    libc = c.CDLL(None, use_errno=True)
    libc.getifaddrs.argtypes = [c.POINTER(pointer)]
    libc.freeifaddrs.argtypes = [pointer]
    libc.freeifaddrs.restype = None
    first = pointer()
    if libc.getifaddrs(c.byref(first)):
        error = c.get_errno()
        raise OSError(error, os.strerror(error))
    try:
        result, current = {}, first
        while current:
            node = current.contents
            # IFF_UP | IFF_RUNNING on Darwin and Linux.
            if node.flags & 0x41 == 0x41:
                result[os.fsdecode(node.name)] = (None, None, "")
            current = node.next
        return result
    finally:
        libc.freeifaddrs(first)


def _active_windows():
    from ctypes import wintypes as w

    class Adapter(c.Structure):
        pass

    pointer = c.POINTER(Adapter)
    Adapter._fields_ = [
        ("length", w.ULONG), ("if_index", w.DWORD), ("next", pointer), ("name", c.c_char_p),
        ("unicast", c.c_void_p), ("anycast", c.c_void_p), ("multicast", c.c_void_p),
        ("dns_server", c.c_void_p), ("dns_suffix", w.LPWSTR), ("description", w.LPWSTR),
        ("friendly_name", w.LPWSTR), ("physical_address", c.c_ubyte * 8),
        ("physical_length", w.DWORD), ("flags", w.DWORD), ("mtu", w.DWORD), ("kind", w.DWORD),
        ("status", w.DWORD), ("ipv6_index", w.DWORD),
    ]
    get = c.WinDLL("iphlpapi").GetAdaptersAddresses
    get.argtypes = [w.ULONG, w.ULONG, c.c_void_p, pointer, c.POINTER(w.ULONG)]
    get.restype = w.ULONG
    size = w.ULONG(15 * 1024)
    for _ in range(3):
        buffer = c.create_string_buffer(size.value)
        current = c.cast(buffer, pointer)
        status = get(0, 0, None, current, c.byref(size))
        if status == 0:
            break
        if status == 232:  # ERROR_NO_DATA
            return {}
        if status != 111:  # ERROR_BUFFER_OVERFLOW
            raise c.WinError(status)
    else:
        raise OSError("Cannot enumerate active interfaces")
    result = {}
    while current:
        node = current.contents
        if node.status == 1:  # IfOperStatusUp
            result[node.name.decode("ascii", errors="replace")] = (
                node.kind, node.ipv6_index, node.friendly_name or "",
            )
        current = node.next
    return result


def active_interfaces():
    return _active_windows() if os.name == "nt" else _active_posix()
