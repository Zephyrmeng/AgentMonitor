"""Read-only pairing deep-link generator, validator, and terminal QR renderer."""
from __future__ import annotations

import argparse
import ipaddress
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import quote, unquote, urlsplit

from collector.redactor import sanitize_display_text

PAIRING_SCHEME = "agentmonitor"
PAIRING_HOST = "pair"
PAIRING_VERSION = "1"
COLLECTOR_TOKEN_PREFIX = "amc_"
VIEWER_TOKEN_PREFIX = "amv_"
MIN_TOKEN_LEN = 8
MAX_TOKEN_LEN = 256
MAX_LABEL_LEN = 40
MAX_QR_VERSION = 10
MAX_QR_BYTES = 271
_MAX_SECRET_FILE_BYTES = 1024
_DEFAULT_STATE_DIR = Path("Library/Application Support/AgentMonitor-P0")
_PERCENT_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_HOST_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")

# ISO/IEC 18004 Table 9 (ECC-L, Versions 1..10):
# version: (total_cw, ec_len, g1_n, g1_data, g2_n, g2_data, align_centers)
_QR_SPECS: dict[int, tuple[int, int, int, int, int, int, tuple[int, ...]]] = {
    1: (26, 7, 1, 19, 0, 0, ()),
    2: (44, 10, 1, 34, 0, 0, (6, 18)),
    3: (70, 15, 1, 55, 0, 0, (6, 22)),
    4: (100, 20, 1, 80, 0, 0, (6, 26)),
    5: (134, 26, 1, 108, 0, 0, (6, 30)),
    6: (172, 18, 2, 68, 0, 0, (6, 34)),
    7: (196, 20, 2, 78, 0, 0, (6, 22, 38)),
    8: (242, 24, 2, 97, 0, 0, (6, 24, 42)),
    9: (292, 30, 2, 116, 0, 0, (6, 26, 46)),
    10: (346, 18, 2, 68, 2, 69, (6, 28, 50)),
}

_MASK_PREDICATES = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
)
_FINDER_PENALTY_A = [True, False, True, True, True, False, True, False, False, False, False]
_FINDER_PENALTY_B = list(reversed(_FINDER_PENALTY_A))


def _has_unsafe_uri_char(value: str) -> bool:
    return any(
        ch.isspace() or ch == "\\" or ord(ch) < 0x20 or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F
        for ch in value
    )


def _validate_host(host: str) -> bool:
    if not host or len(host) > 253 or host.startswith(".") or host.endswith("."):
        return False
    if ":" in host:
        try:
            ipaddress.IPv6Address(host)
            return True
        except ValueError:
            return False
    return all(_HOST_LABEL.fullmatch(part) for part in host.split("."))


def _validate_relay_url(relay_url: str, *, allow_events_path: bool = False) -> str:
    if not isinstance(relay_url, str) or not relay_url or _has_unsafe_uri_char(relay_url) or "?" in relay_url or "#" in relay_url:
        raise ValueError("Invalid relay URL: control characters, whitespace, query, and fragment are forbidden")
    parsed = urlsplit(relay_url)
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise ValueError("Invalid relay URL: only https:// or http://127.0.0.1[:port] is allowed")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("Invalid relay URL: userinfo is forbidden")
    if parsed.netloc.endswith(":"):
        raise ValueError("Invalid relay URL port")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid relay URL port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Invalid relay URL port")
    host = parsed.hostname
    if not host or not _validate_host(host):
        raise ValueError("Invalid relay URL host")
    if scheme == "http" and host != "127.0.0.1":
        raise ValueError("Invalid relay URL: plain HTTP is restricted to http://127.0.0.1[:port]")
    if parsed.path not in (("", "/", "/api/v1/events") if allow_events_path else ("", "/")):
        raise ValueError("Invalid relay URL: path must be empty or root '/'")
    host_display = f"[{host}]" if ":" in host else host
    port_suffix = "" if port is None or port == (443 if scheme == "https" else 80) else f":{port}"
    return f"{scheme}://{host_display}{port_suffix}"


def _validate_viewer_token(viewer_token: str) -> str:
    if not isinstance(viewer_token, str):
        raise ValueError("Viewer token must be a string")
    if not (MIN_TOKEN_LEN <= len(viewer_token) <= MAX_TOKEN_LEN):
        raise ValueError(f"Viewer token length must be between {MIN_TOKEN_LEN} and {MAX_TOKEN_LEN}")
    if any(not (33 <= ord(ch) <= 126) for ch in viewer_token):
        raise ValueError("Viewer token must contain only visible ASCII characters (33..126)")
    if viewer_token.lower().startswith((COLLECTOR_TOKEN_PREFIX, "amc1-")):
        raise ValueError(
            "Collector write tokens (amc_*) cannot be used in read-only pairing URIs; "
            "provide a read-only viewer token (recommended prefix: amv_*)"
        )
    return viewer_token


def mask_token(token: str) -> str:
    """Return a non-sensitive diagnostic representation of a token."""
    return f"**** (len={len(token)})" if len(token) <= 8 else f"{token[:2]}****{token[-2:]} (len={len(token)})"


def build_pairing_uri(relay_url: str, viewer_token: str, *, label: str | None = None) -> str:
    """Build a canonical read-only agentmonitor://pair deep-link URI."""
    normalized_url = _validate_relay_url(relay_url)
    token = _validate_viewer_token(viewer_token)
    if label is not None and not isinstance(label, str):
        raise ValueError("Label must be a string or None")
    clean_label = sanitize_display_text(label, max_len=MAX_LABEL_LEN) if label is not None else None
    params = [f"v={PAIRING_VERSION}", f"url={quote(normalized_url, safe='')}", f"token={quote(token, safe='')}"]
    if clean_label:
        params.append(f"label={quote(clean_label, safe='')}")
    return f"{PAIRING_SCHEME}://{PAIRING_HOST}?" + "&".join(params)


def parse_pairing_uri(uri: str) -> dict[str, object]:
    """Strictly parse and validate an agentmonitor://pair deep-link URI."""
    if not isinstance(uri, str) or not uri or _has_unsafe_uri_char(uri):
        raise ValueError("Invalid pairing URI")
    parsed = urlsplit(uri)
    if parsed.scheme.lower() != PAIRING_SCHEME or parsed.netloc.lower() != PAIRING_HOST:
        raise ValueError("Pairing URI must start with agentmonitor://pair")
    if parsed.username is not None or parsed.password is not None or parsed.path not in ("", "/"):
        raise ValueError("Invalid pairing URI authority or path")
    if parsed.fragment or not parsed.query:
        raise ValueError("Pairing URI must include query parameters and no fragment")

    params: dict[str, str] = {}
    for item in parsed.query.split("&"):
        if "=" not in item:
            raise ValueError("Malformed query item in pairing URI")
        raw_key, raw_val = item.split("=", 1)
        if _PERCENT_ESCAPE.search(raw_key) or _PERCENT_ESCAPE.search(raw_val):
            raise ValueError("Invalid percent-encoding in pairing URI")
        try:
            key = unquote(raw_key, errors="strict")
            decoded_val = unquote(raw_val, errors="strict")
        except UnicodeDecodeError as exc:
            raise ValueError("Invalid UTF-8 percent-encoding in pairing URI") from exc
        if key not in ("v", "url", "token", "label"):
            raise ValueError(f"Unsupported pairing URI parameter: {key}")
        if key in params:
            raise ValueError(f"Duplicate pairing URI parameter: {key}")
        params[key] = decoded_val

    if params.get("v") != PAIRING_VERSION:
        raise ValueError("Unsupported pairing URI version; expected v=1")
    if "url" not in params or "token" not in params:
        raise ValueError("Pairing URI requires both url and token parameters")
    relay_url = _validate_relay_url(params["url"])
    viewer_token = _validate_viewer_token(params["token"])
    raw_label = params.get("label")
    if raw_label is not None and any(
        ord(ch) < 0x20 or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F
        or ch in ("\u2028", "\u2029") or 0xD800 <= ord(ch) <= 0xDFFF
        for ch in raw_label
    ):
        raise ValueError("Invalid control characters in pairing label")
    clean_label = sanitize_display_text(raw_label, max_len=MAX_LABEL_LEN) if raw_label else None
    return {"version": 1, "relay_url": relay_url, "viewer_token": viewer_token, "label": clean_label}


def _gf_mul(x: int, y: int) -> int:
    res = 0
    for _ in range(8):
        if y & 1:
            res ^= x
        x = ((x << 1) ^ (0x1D if x & 0x80 else 0)) & 0xFF
        y >>= 1
    return res


def _rs_remainder(data: list[int], ec_len: int) -> list[int]:
    poly, root = [1], 1
    for _ in range(ec_len):
        nxt = [0] * (len(poly) + 1)
        for i, coef in enumerate(poly):
            nxt[i] ^= coef
            nxt[i + 1] ^= _gf_mul(coef, root)
        poly, root = nxt, _gf_mul(root, 2)
    rem = [0] * ec_len
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        if factor:
            for i, coef in enumerate(poly[1:]):
                rem[i] ^= _gf_mul(coef, factor)
    return rem


def _select_qr_version(byte_len: int) -> int:
    for version in range(1, MAX_QR_VERSION + 1):
        _, _, g1_n, g1_d, g2_n, g2_d, _ = _QR_SPECS[version]
        count_bits = 8 if version <= 9 else 16
        if 4 + count_bits + byte_len * 8 <= (g1_n * g1_d + g2_n * g2_d) * 8:
            return version
    raise ValueError(
        f"QR payload length ({byte_len} bytes) exceeds Version 1-{MAX_QR_VERSION} ECC-L capacity "
        f"({MAX_QR_BYTES} bytes); copy the pairing URI directly instead."
    )


def _encode_codewords(payload: bytes, version: int) -> list[int]:
    _, ec_len, g1_n, g1_d, g2_n, g2_d, _ = _QR_SPECS[version]
    data_cw = g1_n * g1_d + g2_n * g2_d
    count_bits = 8 if version <= 9 else 16
    bits: list[int] = [0, 1, 0, 0]
    bits.extend((len(payload) >> s) & 1 for s in range(count_bits - 1, -1, -1))
    bits.extend((byte >> s) & 1 for byte in payload for s in range(7, -1, -1))
    bits.extend([0] * min(4, data_cw * 8 - len(bits)))
    bits.extend([0] * ((-len(bits)) % 8))
    data_bytes = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    base = len(data_bytes)
    while len(data_bytes) < data_cw:
        data_bytes.append((0xEC, 0x11)[(len(data_bytes) - base) % 2])

    blocks, ec_blocks, offset = [], [], 0
    for count, size in ((g1_n, g1_d), (g2_n, g2_d)):
        for _ in range(count):
            blk = data_bytes[offset:offset + size]
            offset += size
            blocks.append(blk)
            ec_blocks.append(_rs_remainder(blk, ec_len))
    out = [blk[i] for i in range(max(len(b) for b in blocks)) for blk in blocks if i < len(blk)]
    out.extend(ec[i] for i in range(ec_len) for ec in ec_blocks)
    return out


def _bch(data: int, data_bits: int, total_bits: int, poly: int) -> int:
    rem_bits = total_bits - data_bits
    val = data << rem_bits
    for shift in range(data_bits - 1, -1, -1):
        if val & (1 << (shift + rem_bits)):
            val ^= poly << shift
    return (data << rem_bits) | val


def _write_format(grid: list[list[bool]], mask_id: int) -> None:
    size = len(grid)
    fmt = _bch((0b01 << 3) | mask_id, 5, 15, 0x537) ^ 0x5412
    c1 = ((8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
          (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8))
    c2 = [(size - 1 - i, 8) for i in range(7)] + [(8, size - 8 + i) for i in range(8)]
    for i in range(15):
        bit = bool((fmt >> (14 - i)) & 1)
        grid[c1[i][0]][c1[i][1]] = grid[c2[i][0]][c2[i][1]] = bit


def _penalty_score(grid: list[list[bool]]) -> int:
    size, score = len(grid), 0
    for line in (*grid, *([grid[r][c] for r in range(size)] for c in range(size))):
        run_len = 1
        for i in range(1, size):
            if line[i] == line[i - 1]:
                run_len += 1
            else:
                if run_len >= 5:
                    score += run_len - 2
                run_len = 1
        if run_len >= 5:
            score += run_len - 2
        for i in range(size - 10):
            win = line[i:i + 11]
            if win == _FINDER_PENALTY_A or win == _FINDER_PENALTY_B:
                score += 40
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    dark = sum(cell for row in grid for cell in row)
    return score + (abs(dark * 20 - size * size * 10) // (size * size)) * 10


def encode_qr_matrix(data: str) -> list[list[bool]]:
    """Encode UTF-8 text as an ISO/IEC 18004 QR matrix (Version 1-10, Byte mode, ECC-L)."""
    if not isinstance(data, str) or not data:
        raise ValueError("QR data must be a non-empty string")
    payload = data.encode("utf-8")
    version = _select_qr_version(len(payload))
    size = 17 + 4 * version
    grid = [[False] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    grid[r][c] = max(abs(dr - 3), abs(dc - 3)) in (0, 1, 3)
                    func[r][c] = True
    for i in range(8, size - 8):
        grid[6][i] = grid[i][6] = (i % 2 == 0)
        func[6][i] = func[i][6] = True
    centers = _QR_SPECS[version][6]
    if centers:
        lo, hi = centers[0], centers[-1]
        for ar in centers:
            for ac in centers:
                if (ar, ac) in ((lo, lo), (lo, hi), (hi, lo)):
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        grid[ar + dr][ac + dc] = max(abs(dr), abs(dc)) in (0, 2)
                        func[ar + dr][ac + dc] = True
    for i in range(9):
        func[8][i] = func[i][8] = True
    for i in range(8):
        func[8][size - 1 - i] = func[size - 1 - i][8] = True
    grid[size - 8][8] = func[size - 8][8] = True
    if version >= 7:
        vbits = _bch(version, 6, 18, 0x1F25)
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            r, c = i // 3, size - 11 + (i % 3)
            grid[r][c] = grid[c][r] = bit
            func[r][c] = func[c][r] = True

    stream = [(cw >> s) & 1 for cw in _encode_codewords(payload, version) for s in range(7, -1, -1)]
    bit_idx, col, upward = 0, size - 1, True
    while col > 0:
        if col == 6:
            col -= 1
        for row in (range(size - 1, -1, -1) if upward else range(size)):
            for c in (col, col - 1):
                if not func[row][c]:
                    grid[row][c] = bool(stream[bit_idx]) if bit_idx < len(stream) else False
                    bit_idx += 1
        upward, col = not upward, col - 2

    best_grid, best_penalty = None, 1 << 30
    for mask_id, pred in enumerate(_MASK_PREDICATES):
        cand = [[grid[r][c] ^ (not func[r][c] and pred(r, c)) for c in range(size)] for r in range(size)]
        _write_format(cand, mask_id)
        score = _penalty_score(cand)
        if score < best_penalty:
            best_penalty, best_grid = score, cand
    assert best_grid is not None
    return best_grid


def render_qr_ascii(data: str, *, border: int = 4, invert: bool = True) -> str:
    """Render a compact UTF-8 half-block QR code suitable for macOS terminals."""
    if type(border) is not int or border < 1:
        raise ValueError("QR border must be an integer >= 1")
    matrix = encode_qr_matrix(data)
    width = len(matrix) + border * 2
    blank = [False] * width
    padded = [blank] * border + [[False] * border + row + [False] * border for row in matrix] + [blank] * border
    glyphs = (" ", "▄", "▀", "█")
    lines: list[str] = []
    for y in range(0, len(padded), 2):
        top_row = padded[y]
        bot_row = padded[y + 1] if y + 1 < len(padded) else blank
        lines.append("".join(
            glyphs[(((not top_row[x]) if invert else top_row[x]) << 1) | ((not bot_row[x]) if invert else bot_row[x])]
            for x in range(width)
        ))
    return "\n".join(lines)


def _read_private_file(path: Path, *, label: str) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError(f"Cannot safely open {label}") from exc
    fh = None
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_mode & 0o077 or st.st_size > _MAX_SECRET_FILE_BYTES):
            raise ValueError(f"Unsafe {label} permissions, ownership, or size (require 0600 regular file)")
        fh = os.fdopen(fd, "rb")
        with fh:
            raw = fh.read(_MAX_SECRET_FILE_BYTES + 1)
    finally:
        if fh is None:
            os.close(fd)
    if len(raw) > _MAX_SECRET_FILE_BYTES:
        raise ValueError(f"Oversized {label}")
    try:
        lines = [line.strip() for line in raw.decode("utf-8").splitlines() if line.strip()]
    except UnicodeDecodeError as exc:
        raise ValueError(f"Invalid UTF-8 in {label}") from exc
    if len(lines) != 1:
        raise ValueError(f"Expected a single non-empty line in {label}")
    return lines[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m collector.pairing",
        description="Generate a read-only Agent Monitor pairing QR code without exposing tokens in argv.",
    )
    parser.add_argument("--endpoint", help="Relay origin URL (https://... or http://127.0.0.1[:port])")
    parser.add_argument("--endpoint-file", type=Path, default=None, help="Private 0600 relay-endpoint file")
    parser.add_argument("--token-file", type=Path, required=True, help="Private 0600 read-only viewer token file")
    parser.add_argument("--label", default=None, help="Optional display label (max 40 sanitized chars)")
    parser.add_argument("--no-qr", action="store_true", help="Print masked diagnostics only without QR code")
    parser.add_argument("--light-bg", action="store_true", help="Render non-inverted QR blocks for light terminals")
    args = parser.parse_args(argv)
    try:
        if args.endpoint is not None:
            relay_url = _validate_relay_url(args.endpoint)
        else:
            endpoint_file = args.endpoint_file or (Path.home() / _DEFAULT_STATE_DIR / "relay-endpoint")
            relay_url = _validate_relay_url(
                _read_private_file(endpoint_file, label="relay-endpoint file"), allow_events_path=True,
            )
        viewer_token = _validate_viewer_token(_read_private_file(args.token_file, label="viewer token file"))
        uri = build_pairing_uri(relay_url, viewer_token, label=args.label)
        parsed = parse_pairing_uri(uri)
        print("Agent Monitor 只读配对诊断 (--no-qr)" if args.no_qr else "Agent Monitor 只读配对二维码")
        print(f"  Relay: {parsed['relay_url']}\n  Token: {mask_token(viewer_token)}")
        if parsed["label"]:
            print(f"  Label: {parsed['label']}")
        if args.no_qr:
            print(f"  URI 长度: {len(uri.encode('utf-8'))} 字节 (QR 上限 {MAX_QR_BYTES} 字节)")
            return 0
        print(f"\n{render_qr_ascii(uri, invert=not args.light_bg)}\n")
        print("使用说明：用手机系统相机 / 扫一扫扫描上方二维码，在 Agent Monitor 设置页核对域名后点「保存并开启监控」。")
        return 0
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
