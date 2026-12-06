"""Use the macOS keyring backend with interactive prompts disabled."""
import ctypes
from threading import Lock

_lock = Lock()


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
