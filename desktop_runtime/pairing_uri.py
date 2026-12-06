"""Validation for V2 LAN pairing fields, shared with the LAN authentication store."""
import base64
import binascii
import ipaddress
import re
import time
import unicodedata
from urllib.parse import quote
from uuid import UUID

from collector.pairing import MAX_QR_BYTES, _validate_host

_PARAMETERS = ("v", "mode", "device_id", "name", "host", "port", "fp", "secret", "exp")
_OFFER_TTL = 300


def base64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def uuid4_string(value):
    if isinstance(value, str):
        try:
            parsed = UUID(value)
            return parsed.version == 4 and str(parsed) == value
        except ValueError:
            pass
    return False


def valid_name(value):
    return (isinstance(value, str) and 1 <= len(value) <= 40 and bool(value.strip())
            and all(unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in value))


def valid_32_byte_token(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        return False
    try:
        return base64url(base64.urlsafe_b64decode(value + "=")) == value
    except (ValueError, binascii.Error):
        return False


def valid_offer_secret(value):
    return valid_32_byte_token(value) and not value.lower().startswith(("amc_", "amc1-"))


def valid_fingerprint(value):
    return isinstance(value, str) and value.startswith("sha256:") and valid_32_byte_token(value[7:])


def _lan_host(value):
    if "%" in value or not _validate_host(value):
        return False
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return not re.fullmatch(r"[0-9.]+", value)
    return not (address.is_unspecified or address.is_multicast)


def parse_lan_parameters(params, *, now=None):
    if set(params) != set(_PARAMETERS) or params["v"] != "2" or params["mode"] != "lan":
        raise ValueError("Invalid LAN pairing parameters")
    if not uuid4_string(params["device_id"]) or not valid_name(params["name"]) or not _lan_host(params["host"]):
        raise ValueError("Invalid LAN pairing identity or host")
    if not re.fullmatch(r"[1-9][0-9]{0,4}", params["port"]) or int(params["port"]) > 65535:
        raise ValueError("Invalid LAN pairing port")
    if not valid_fingerprint(params["fp"]) or not valid_offer_secret(params["secret"]):
        raise ValueError("Invalid LAN pairing fingerprint or secret")
    now = int(time.time() if now is None else now)
    if not re.fullmatch(r"[1-9][0-9]{0,18}", params["exp"]) or not now < int(params["exp"]) <= now + _OFFER_TTL:
        raise ValueError("Invalid or expired LAN pairing offer")
    return {"version": 2, **{key: params[key] for key in _PARAMETERS[1:]},
            "port": int(params["port"]), "exp": int(params["exp"])}


def build_uri(device_id, name, host, port, fp, secret, exp, *, now=None):
    if type(port) is not int or type(exp) is not int or not all(
        isinstance(value, str) for value in (device_id, name, host, fp, secret)
    ):
        raise ValueError("Invalid LAN pairing field types")
    params = dict(zip(_PARAMETERS, ("2", "lan", device_id, name, host, str(port), fp, secret, str(exp))))
    parse_lan_parameters(params, now=now)
    encoded = {key: quote(value, safe="") for key, value in params.items()}
    prefix = "agentmonitor://pair?"
    uri = prefix + "&".join(f"{key}={value}" for key, value in encoded.items())
    if len(uri) <= MAX_QR_BYTES:
        return uri
    # The scanner decodes UTF-8 IRI text. Query delimiters and whitespace remain escaped.
    encoded["name"] = "".join(char if not char.isascii() and not char.isspace() else quote(char, safe="")
                              for char in name)
    return prefix + "&".join(f"{key}={value}" for key, value in encoded.items())
