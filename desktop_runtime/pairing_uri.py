"""Validation for V2 LAN pairing fields (single + multi-endpoint `alt`), shared with LAN auth."""
from __future__ import annotations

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
_ALT_KINDS = frozenset({"lan", "ts"})
_MAX_ALT_ITEMS = 6
_OFFER_TTL = 300
_BRACKET_IPV6_RE = re.compile(r"^\[([^\]]+)\](?::([1-9][0-9]{0,4}))?\Z")


def base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def uuid4_string(value: object) -> bool:
    if isinstance(value, str):
        try:
            parsed = UUID(value)
            return parsed.version == 4 and str(parsed) == value
        except ValueError:
            pass
    return False


def valid_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 40
        and bool(value.strip())
        and all(unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in value)
    )


def valid_32_byte_token(value: object) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        return False
    try:
        return base64url(base64.urlsafe_b64decode(value + "=")) == value
    except (ValueError, binascii.Error):
        return False


def valid_offer_secret(value: object) -> bool:
    return valid_32_byte_token(value) and not str(value).lower().startswith(("amc_", "amc1-"))


def valid_fingerprint(value: object) -> bool:
    return isinstance(value, str) and value.startswith("sha256:") and valid_32_byte_token(value[7:])


def _lan_host(value: object) -> bool:
    if not isinstance(value, str) or "%" in value or not _validate_host(value):
        return False
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return not re.fullmatch(r"[0-9.]+", value)
    return not (address.is_unspecified or address.is_multicast)


def _alt_host(value: object) -> bool:
    """Validate an alternate candidate host; additionally reject loopback addresses."""
    if not _lan_host(value):
        return False
    try:
        address = ipaddress.ip_address(str(value))
    except ValueError:
        return str(value).strip().lower() != "localhost"
    return not (address.is_unspecified or address.is_multicast or address.is_loopback)


def _valid_port_str(raw_port: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,4}", raw_port):
        raise ValueError("Invalid LAN pairing port")
    port = int(raw_port)
    if port > 65535:
        raise ValueError("Invalid LAN pairing port")
    return port


def parse_alt_endpoints(
    raw_alt: object,
    *,
    default_port: int,
    primary_host: str | None = None,
) -> list[dict[str, object]]:
    """Strictly parse `alt` comma-separated candidates (`<kind>:<host>[:<port>]` / `<kind>:[<ipv6>][:<port>]`)."""
    if not isinstance(raw_alt, str) or not raw_alt or any(
        c.isspace() or unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in raw_alt
    ):
        raise ValueError("Invalid LAN pairing alt parameter")
    parts = raw_alt.split(",")
    if len(parts) > _MAX_ALT_ITEMS or any(not p for p in parts):
        raise ValueError("Invalid LAN pairing alt list")

    seen: set[tuple[str, int]] = set()
    if isinstance(primary_host, str) and primary_host:
        seen.add((primary_host.lower(), default_port))

    out: list[dict[str, object]] = []
    for item in parts:
        if ":" not in item:
            raise ValueError("Invalid LAN pairing alt item")
        kind, rest = item.split(":", 1)
        if kind not in _ALT_KINDS or not rest:
            raise ValueError("Invalid LAN pairing alt kind")
        if rest.startswith("["):
            matched = _BRACKET_IPV6_RE.fullmatch(rest)
            if not matched:
                raise ValueError("Invalid IPv6 LAN pairing alt item")
            host_part, port_raw = matched.group(1), matched.group(2)
            try:
                addr = ipaddress.ip_address(host_part)
            except ValueError as exc:
                raise ValueError("Invalid IPv6 LAN pairing alt address") from exc
            if not isinstance(addr, ipaddress.IPv6Address) or not _alt_host(host_part):
                raise ValueError("Invalid IPv6 LAN pairing alt address")
            port_val = _valid_port_str(port_raw) if port_raw is not None else default_port
        else:
            if "[" in rest or "]" in rest or rest.count(":") > 1:
                raise ValueError("Invalid LAN pairing alt host/port")
            if ":" in rest:
                host_part, port_raw = rest.split(":", 1)
                port_val = _valid_port_str(port_raw)
            else:
                host_part, port_val = rest, default_port
            if not _alt_host(host_part):
                raise ValueError("Invalid LAN pairing alt host")
        dedup_key = (host_part.lower(), port_val)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        out.append({"kind": kind, "host": host_part, "port": port_val})
    return out


def format_alt_item(kind: str, host: str, port: int, *, default_port: int) -> str:
    host_fmt = f"[{host}]" if ":" in host else host
    return f"{kind}:{host_fmt}" if port == default_port else f"{kind}:{host_fmt}:{port}"


def _normalize_alt_candidates(
    alt_endpoints: object,
    *,
    primary_host: str,
    primary_port: int,
) -> list[tuple[str, str, int]]:
    if not alt_endpoints:
        return []
    if not isinstance(alt_endpoints, (list, tuple)):
        raise ValueError("Invalid alt_endpoints collection")
    seen: set[tuple[str, int]] = {(primary_host.lower(), primary_port)}
    ts_items: list[tuple[str, str, int]] = []
    lan_items: list[tuple[str, str, int]] = []

    for entry in alt_endpoints:
        if isinstance(entry, dict):
            kind = entry.get("kind")
            host = entry.get("host")
            port = primary_port if entry.get("port") is None else entry.get("port")
        elif isinstance(entry, (list, tuple)) and len(entry) in (2, 3):
            kind, host = entry[0], entry[1]
            port = primary_port if len(entry) == 2 or entry[2] is None else entry[2]
        else:
            kind = getattr(entry, "kind", None)
            host = getattr(entry, "host", None)
            port = getattr(entry, "port", primary_port)
        if (
            kind not in _ALT_KINDS
            or not isinstance(host, str)
            or type(port) is not int
            or not (1 <= port <= 65535)
            or not _alt_host(host)
        ):
            continue
        norm_host = host.strip()
        key = (norm_host.lower(), port)
        if key in seen:
            continue
        seen.add(key)
        if kind == "ts":
            ts_items.append((kind, norm_host, port))
        else:
            lan_items.append((kind, norm_host, port))

    # Interleave highest-priority 1 ts + 1 physical lan at head so tail trimming preserves both channels.
    ordered: list[tuple[str, str, int]] = []
    if ts_items:
        ordered.append(ts_items[0])
    if lan_items:
        ordered.append(lan_items[0])
    ordered.extend(ts_items[1:])
    ordered.extend(lan_items[1:])
    return ordered[:_MAX_ALT_ITEMS]


def parse_lan_parameters(params: dict[str, str], *, now=None) -> dict[str, object]:
    keys = set(params)
    has_alt = "alt" in keys
    expected = {*_PARAMETERS, "alt"} if has_alt else set(_PARAMETERS)
    if keys != expected or params.get("v") != "2" or params.get("mode") != "lan":
        raise ValueError("Invalid LAN pairing parameters")
    if not uuid4_string(params["device_id"]) or not valid_name(params["name"]) or not _lan_host(params["host"]):
        raise ValueError("Invalid LAN pairing identity or host")
    port = _valid_port_str(params["port"])
    if not valid_fingerprint(params["fp"]) or not valid_offer_secret(params["secret"]):
        raise ValueError("Invalid LAN pairing fingerprint or secret")
    now_int = int(time.time() if now is None else now)
    if not re.fullmatch(r"[1-9][0-9]{0,18}", params["exp"]) or not now_int < int(params["exp"]) <= now_int + _OFFER_TTL:
        raise ValueError("Invalid or expired LAN pairing offer")
    result: dict[str, object] = {
        "version": 2,
        **{key: params[key] for key in _PARAMETERS[1:]},
        "port": port,
        "exp": int(params["exp"]),
    }
    if has_alt:
        alt_list = parse_alt_endpoints(params["alt"], default_port=port, primary_host=params["host"])
        result["alt"] = params["alt"]
        result["alt_endpoints"] = alt_list
    return result


def _render_uri(base_params: dict[str, str], name: str, alt_value: str | None, *, compact_name: bool) -> str:
    items = dict(base_params)
    if alt_value:
        items["alt"] = alt_value
    encoded = {key: quote(value, safe="") for key, value in items.items()}
    if compact_name:
        encoded["name"] = "".join(
            char if not char.isascii() and not char.isspace() else quote(char, safe="")
            for char in name
        )
    return "agentmonitor://pair?" + "&".join(f"{key}={value}" for key, value in encoded.items())


def build_uri(device_id, name, host, port, fp, secret, exp, *, now=None, alt_endpoints=None) -> str:
    if type(port) is not int or type(exp) is not int or not all(
        isinstance(value, str) for value in (device_id, name, host, fp, secret)
    ):
        raise ValueError("Invalid LAN pairing field types")
    base_params = dict(zip(_PARAMETERS, ("2", "lan", device_id, name, host, str(port), fp, secret, str(exp))))
    parse_lan_parameters(base_params, now=now)

    candidates = _normalize_alt_candidates(alt_endpoints, primary_host=host, primary_port=port)
    if not candidates:
        uri = _render_uri(base_params, name, None, compact_name=False)
        if len(uri.encode("utf-8")) <= MAX_QR_BYTES:
            return uri
        return _render_uri(base_params, name, None, compact_name=True)

    for count in range(len(candidates), 0, -1):
        subset = candidates[:count]
        alt_str = ",".join(format_alt_item(k, h, p, default_port=port) for k, h, p in subset)
        parse_lan_parameters({**base_params, "alt": alt_str}, now=now)
        for compact in (False, True):
            uri = _render_uri(base_params, name, alt_str, compact_name=compact)
            if len(uri.encode("utf-8")) <= MAX_QR_BYTES:
                return uri

    uri = _render_uri(base_params, name, None, compact_name=False)
    if len(uri.encode("utf-8")) <= MAX_QR_BYTES:
        return uri
    return _render_uri(base_params, name, None, compact_name=True)
