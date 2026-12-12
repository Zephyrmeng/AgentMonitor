"""Small Win32 bindings for locks, process inspection and private storage."""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import errno
import ntpath
import os
import re

_P = c.c_void_p
_D = w.DWORD
_H = w.HANDLE
_k32 = c.WinDLL("kernel32", use_last_error=True)
_adv = c.WinDLL("advapi32", use_last_error=True)
_crypt = c.WinDLL("crypt32", use_last_error=True)
_INVALID_HANDLE = _P(-1).value
_REPARSE = 0x400
_DIRECTORY = 0x10


def _api(dll, name, result, *args):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = args
    return function


_close = _api(_k32, "CloseHandle", w.BOOL, _H)
_free = _api(_k32, "LocalFree", _H, _H)
_create_file = _api(_k32, "CreateFileW", _H, w.LPCWSTR, _D, _D, _P, _D, _D, _H)
_current = _api(_k32, "GetCurrentProcess", _H)


class _FileInfo(c.Structure):
    _fields_ = [("attributes", _D), ("created", w.FILETIME), ("accessed", w.FILETIME),
                ("written", w.FILETIME), ("volume", _D), ("size_high", _D), ("size_low", _D),
                ("links", _D), ("index_high", _D), ("index_low", _D)]


def _file_info(handle):
    info = _FileInfo()
    if not _api(_k32, "GetFileInformationByHandle", w.BOOL, _H, _P)(handle, c.byref(info)):
        raise c.WinError(c.get_last_error())
    return info


def _open(path, access, sharing, disposition, flags, attributes=None):
    handle = _create_file(os.fspath(path), access, sharing, attributes, disposition, flags, None)
    if handle == _INVALID_HANDLE:
        raise c.WinError(c.get_last_error())
    return handle


def path_present(path):
    flags = _api(_k32, "GetFileAttributesW", _D, w.LPCWSTR)(os.fspath(path))
    if flags != 0xFFFFFFFF:
        return True
    error = c.get_last_error()
    if error not in (2, 3):
        raise c.WinError(error)
    return False


def open_lock(path):
    import msvcrt

    # GENERIC_READ | GENERIC_WRITE, no sharing, OPEN_ALWAYS, OPEN_REPARSE_POINT.
    handle = _open(path, 0xC0000000, 0, 4, 0x00200000)
    fd = None
    try:
        info = _file_info(handle)
        if info.attributes & (_DIRECTORY | _REPARSE) or info.links != 1:
            raise OSError("Unsafe lock file")
        fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY | os.O_NOINHERIT)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise c.WinError(33) from None
            raise
        return fd
    except BaseException:
        if fd is None:
            _close(handle)
        else:
            os.close(fd)
        raise


def probe_pid_liveness(pid):
    # A process handle is signalled on exit. SYNCHRONIZE is the only right needed.
    handle = _api(_k32, "OpenProcess", _H, _D, w.BOOL, _D)(0x00100000, False, pid)
    if not handle:
        return False if c.get_last_error() == 87 else None  # ERROR_INVALID_PARAMETER: no such PID
    try:
        status = _api(_k32, "WaitForSingleObject", _D, _H, _D)(handle, 0)
        if status == 0:  # WAIT_OBJECT_0
            return False
        return True if status == 258 else None  # WAIT_TIMEOUT or an inconclusive wait
    finally:
        _close(handle)


CODEX_HOST_EXE_RE = re.compile(r"^codex(?:-[a-z0-9_]+)*\.exe$", re.IGNORECASE)
_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x00001000
_SYNCHRONIZE = 0x00100000
_STILL_ACTIVE = 259
_DIGITS_KEY_RE = re.compile(r"^[0-9]{1,32}$")


class _ProcessEntry32W(c.Structure):
    _fields_ = [
        ("dwSize", _D), ("cntUsage", _D), ("th32ProcessID", _D),
        ("th32DefaultHeapID", c.c_size_t), ("th32ModuleID", _D), ("cntThreads", _D),
        ("th32ParentProcessID", _D), ("pcPriClassBase", w.LONG), ("dwFlags", _D),
        ("szExeFile", c.c_wchar * 260),
    ]


def is_codex_host_exe(exe_name) -> bool:
    if not isinstance(exe_name, str) or not exe_name:
        return False
    return bool(CODEX_HOST_EXE_RE.fullmatch(ntpath.basename(exe_name.strip())))


def resolve_codex_ancestor_pid(process_table, start_pid: int, *, max_depth: int = 12) -> int | None:
    """Walk ppid bottom-up and return the first ancestor matching CODEX_HOST_EXE_RE (never shell/node/IDE)."""
    if not isinstance(process_table, dict) or type(start_pid) is not int or start_pid <= 0:
        return None
    cur = start_pid
    visited = {cur}
    for _ in range(max_depth):
        row = process_table.get(cur)
        if not row:
            return None
        ppid = row[0]
        if type(ppid) is not int or ppid <= 0 or ppid in visited:
            return None
        visited.add(ppid)
        parent_row = process_table.get(ppid)
        if not parent_row:
            return None
        if is_codex_host_exe(parent_row[1]):
            return ppid
        cur = ppid
    return None


def _snapshot_process_table() -> dict[int, tuple[int, str]] | None:
    snap = _api(_k32, "CreateToolhelp32Snapshot", _H, _D, _D)(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE:
        return None
    first = _api(_k32, "Process32FirstW", w.BOOL, _H, _P)
    nxt = _api(_k32, "Process32NextW", w.BOOL, _H, _P)
    entry = _ProcessEntry32W()
    entry.dwSize = c.sizeof(_ProcessEntry32W)
    try:
        if not first(snap, c.byref(entry)):
            return None
        table: dict[int, tuple[int, str]] = {}
        while True:
            table[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), entry.szExeFile)
            if not nxt(snap, c.byref(entry)):
                break
        return table
    finally:
        _close(snap)


def _process_creation_key(handle) -> str | None:
    created, exited, kernel_t, user_t = w.FILETIME(), w.FILETIME(), w.FILETIME(), w.FILETIME()
    if not _api(_k32, "GetProcessTimes", w.BOOL, _H, _P, _P, _P, _P)(
        handle, c.byref(created), c.byref(exited), c.byref(kernel_t), c.byref(user_t),
    ):
        return None
    ticks = (int(created.dwHighDateTime) << 32) | (int(created.dwLowDateTime) & 0xFFFFFFFF)
    return str(ticks) if ticks > 0 else None


def find_codex_ancestor_lease(*, start_pid: int | None = None, max_depth: int = 12) -> tuple[int, str] | None:
    pid = os.getpid() if start_pid is None else start_pid
    if type(pid) is not int or not (1 <= pid <= 0xFFFFFFFF):
        return None
    table = _snapshot_process_table()
    if not table:
        return None
    host_pid = resolve_codex_ancestor_pid(table, pid, max_depth=max_depth)
    if host_pid is None or not (1 <= host_pid <= 0xFFFFFFFF):
        return None
    handle = _api(_k32, "OpenProcess", _H, _D, w.BOOL, _D)(_PROCESS_QUERY_LIMITED_INFORMATION, False, host_pid)
    if not handle:
        return None
    try:
        start_key = _process_creation_key(handle)
    finally:
        _close(handle)
    return (host_pid, start_key) if start_key is not None else None


def probe_process_instance_alive(pid: int, start_key: str | int) -> bool | None:
    """Return True if (pid, start_key) is still running, False if exited/reused, None if inconclusive."""
    if type(pid) is not int or not (1 <= pid <= 0xFFFFFFFF):
        return None
    if type(start_key) is int and start_key >= 0:
        expected_key = str(start_key)
    elif isinstance(start_key, str) and _DIGITS_KEY_RE.fullmatch(start_key):
        expected_key = start_key
    else:
        return None
    open_proc = _api(_k32, "OpenProcess", _H, _D, w.BOOL, _D)
    handle = open_proc(_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid)
    can_sync = True
    if not handle:
        if c.get_last_error() == 87:  # ERROR_INVALID_PARAMETER
            return False
        handle = open_proc(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False if c.get_last_error() == 87 else None
        can_sync = False
    try:
        actual_key = _process_creation_key(handle)
        if actual_key is not None and actual_key != expected_key:
            return False
        if can_sync:
            status = _api(_k32, "WaitForSingleObject", _D, _H, _D)(handle, 0)
            if status == 0:
                return False
            if status == 258:
                return True if actual_key == expected_key else None
            return None
        code = _D()
        if not _api(_k32, "GetExitCodeProcess", w.BOOL, _H, _P)(handle, c.byref(code)):
            return None
        if code.value != _STILL_ACTIVE:
            return False
        return True if actual_key == expected_key else None
    finally:
        _close(handle)


def _sid_string(sid):
    string = w.LPWSTR()
    if not _api(_adv, "ConvertSidToStringSidW", w.BOOL, _P, _P)(sid, c.byref(string)):
        raise c.WinError(c.get_last_error())
    try:
        return string.value
    finally:
        _free(c.cast(string, _P))


def _user_sid():
    token = _H()
    if not _api(_adv, "OpenProcessToken", w.BOOL, _H, _D, _P)(_current(), 8, c.byref(token)):
        raise c.WinError(c.get_last_error())
    try:
        info = _api(_adv, "GetTokenInformation", w.BOOL, _H, _D, _P, _D, _P)
        size = _D()
        info(token, 1, None, 0, c.byref(size))
        data = c.create_string_buffer(size.value)
        if not info(token, 1, data, len(data), c.byref(size)):
            raise c.WinError(c.get_last_error())
        return _sid_string(_P.from_buffer(data))
    finally:
        _close(token)


class _SecurityAttributes(c.Structure):
    _fields_ = [("length", _D), ("descriptor", _P), ("inherit_handle", w.BOOL)]


@contextmanager
def _private_attributes(*, directory):
    sid = _user_sid()
    descriptor = _P()
    convert = _api(_adv, "ConvertStringSecurityDescriptorToSecurityDescriptorW",
                   w.BOOL, w.LPCWSTR, _D, _P, _P)
    inheritance = "OICI" if directory else ""
    sddl = f"O:{sid}D:P(A;{inheritance};FA;;;{sid})(A;{inheritance};FA;;;SY)"
    if not convert(sddl, 1, c.byref(descriptor), None):
        raise c.WinError(c.get_last_error())
    try:
        attrs = _SecurityAttributes(c.sizeof(_SecurityAttributes), descriptor, False)
        yield c.byref(attrs)
    finally:
        _free(descriptor)


def create_private_directory(path):
    with _private_attributes(directory=True) as attrs:
        if not _api(_k32, "CreateDirectoryW", w.BOOL, w.LPCWSTR, _P)(os.fspath(path), attrs):
            error = c.get_last_error()
            if error != 183:  # ERROR_ALREADY_EXISTS
                raise c.WinError(error)


def create_private_file(path):
    import msvcrt

    with _private_attributes(directory=False) as attrs:
        # GENERIC_WRITE | READ_CONTROL | FILE_READ_ATTRIBUTES for GetFileInformationByHandle.
        handle = _open(path, 0x40020080, 1, 1, 0x00200000, attrs)
    try:
        verify_private_handle(handle, directory=False)
        return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        _close(handle)
        os.unlink(path)
        raise


class _AclInfo(c.Structure):
    _fields_ = [("count", _D), ("bytes_in_use", _D), ("bytes_free", _D)]


def verify_private_handle(handle, *, directory):
    info = _file_info(handle)
    if (info.attributes & _REPARSE or bool(info.attributes & _DIRECTORY) != directory
            or (not directory and info.links != 1)):
        raise PermissionError("Unsafe private storage path")
    owner, dacl, descriptor = _P(), _P(), _P()
    get_security = _api(_adv, "GetSecurityInfo", _D, _H, _D, _D, _P, _P, _P, _P, _P)
    error = get_security(handle, 1, 5, c.byref(owner), None, c.byref(dacl), None, c.byref(descriptor))
    if error:
        raise c.WinError(error)
    try:
        sid = _user_sid()
        if not dacl or not owner or sid != _sid_string(owner):
            raise PermissionError("Unsafe private storage owner or DACL")
        acl = _AclInfo()
        get_info = _api(_adv, "GetAclInformation", w.BOOL, _P, _P, _D, _D)
        if not get_info(dacl, c.byref(acl), c.sizeof(acl), 2):
            raise c.WinError(c.get_last_error())
        get_ace = _api(_adv, "GetAce", w.BOOL, _P, _D, _P)
        for index in range(acl.count):
            ace = _P()
            if not get_ace(dacl, index, c.byref(ace)):
                raise c.WinError(c.get_last_error())
            if c.c_ubyte.from_address(ace.value).value != 0 or _sid_string(ace.value + 8) not in (
                sid, "S-1-5-18",
            ):
                raise PermissionError("Unsafe private storage DACL")
    finally:
        _free(descriptor)


@contextmanager
def private_handle(path, *, directory=False):
    # READ_CONTROL | GENERIC_READ, deny deletion, OPEN_EXISTING, no reparse traversal on the leaf.
    handle = _open(path, 0x80020000, 3, 3, 0x02200000)
    try:
        verify_private_handle(handle, directory=directory)
        yield handle
    finally:
        _close(handle)


def read_private_file(path, maximum):
    with private_handle(path) as handle:
        buffer = c.create_string_buffer(maximum + 1)
        size = _D()
        if not _api(_k32, "ReadFile", w.BOOL, _H, _P, _D, _P, _P)(
            handle, buffer, len(buffer), c.byref(size), None
        ):
            raise c.WinError(c.get_last_error())
        return buffer.raw[:size.value]


class _Blob(c.Structure):
    _fields_ = [("size", _D), ("data", _P)]


def dpapi(data, *, protect):
    source = c.create_string_buffer(data)
    incoming, outgoing = _Blob(len(data), c.addressof(source)), _Blob()
    name = "CryptProtectData" if protect else "CryptUnprotectData"
    call = _api(_crypt, name, w.BOOL, _P, _P, _P, _P, _P, _D, _P)
    # CRYPTPROTECT_UI_FORBIDDEN, current-user scope.
    if not call(c.byref(incoming), None, None, None, None, 1, c.byref(outgoing)):
        raise c.WinError(c.get_last_error())
    try:
        return c.string_at(outgoing.data, outgoing.size)
    finally:
        c.memset(outgoing.data, 0, outgoing.size)
        _free(outgoing.data)
