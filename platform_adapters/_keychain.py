"""Use the macOS keyring backend with interactive prompts disabled."""
import ctypes
from functools import lru_cache
import os
import re
import subprocess
import sys
from threading import Lock

_lock = Lock()
_FLAGS_RE = re.compile(r"\bflags=0x([0-9a-fA-F]+)(?:\(([^)]*)\))?")
_TEAM_ID_RE = re.compile(r"^[A-Za-z0-9]{1,32}$")
_CS_UNSTABLE_FLAGS = 0x0002 | 0x20000  # CS_ADHOC | CS_LINKER_SIGNED


def _is_stable_codesign_output(output):
    team_ids = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("Signature="):
            if line.partition("=")[2].strip().lower() == "adhoc":
                return False
        elif line.startswith(("CodeDirectory ", "flags=")):
            match = _FLAGS_RE.search(line)
            if match is not None:
                if int(match.group(1), 16) & _CS_UNSTABLE_FLAGS:
                    return False
                names = {item.strip().lower() for item in (match.group(2) or "").split(",") if item.strip()}
                if "adhoc" in names or "linker-signed" in names:
                    return False
            elif "adhoc" in line.lower() or "linker-signed" in line.lower():
                return False
        elif line.startswith("TeamIdentifier="):
            team_ids.append(line.partition("=")[2].strip())
    if len(team_ids) != 1:
        return False
    team_id = team_ids[0]
    if not team_id or team_id.lower() in {"not set", "none", "unset"}:
        return False
    return bool(_TEAM_ID_RE.fullmatch(team_id))


@lru_cache(maxsize=4)
def _probe_stable_codesign(executable):
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    try:
        completed = subprocess.run(
            ["/usr/bin/codesign", "-dv", "--verbose=2", "--", executable],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    if completed.returncode != 0:
        return False
    output = f"{completed.stdout or ''}\n{completed.stderr or ''}"
    return _is_stable_codesign_output(output)


def can_persist_in_keychain():
    """Return True only on macOS when the executable has a stable non-ad-hoc TeamIdentifier signature."""
    if sys.platform != "darwin" or not sys.executable:
        return False
    return _probe_stable_codesign(sys.executable)


can_persist_in_keychain.cache_clear = _probe_stable_codesign.cache_clear


def keychain_call(method, service, name, *args):
    try:
        from keyring.backends.macOS import Keyring
        security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        get_allowed = security.SecKeychainGetUserInteractionAllowed
        get_allowed.argtypes = [ctypes.POINTER(ctypes.c_ubyte)]
        set_allowed = security.SecKeychainSetUserInteractionAllowed
        set_allowed.argtypes = [ctypes.c_ubyte]
    except (ImportError, AttributeError, OSError):
        return False, None
    with _lock:
        previous = ctypes.c_ubyte()
        if get_allowed(ctypes.byref(previous)) or set_allowed(0):
            return False, None
        try:
            return True, getattr(Keyring(), method)(service, name, *args)
        except Exception:
            return False, None
        finally:
            set_allowed(previous.value)
