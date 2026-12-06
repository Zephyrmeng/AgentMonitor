"""Pure Python QR byte-mode encoder, independent of desktop extras."""

MAX_QR_VERSION = 15
MAX_QR_BYTES = 520

# ISO/IEC 18004 Table 9 (ECC-L, Versions 1..15):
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
    11: (404, 20, 4, 81, 0, 0, (6, 30, 54)),
    12: (466, 24, 2, 92, 2, 93, (6, 32, 58)),
    13: (532, 26, 4, 107, 0, 0, (6, 34, 62)),
    14: (581, 30, 3, 115, 1, 116, (6, 26, 46, 66)),
    15: (655, 22, 5, 87, 1, 88, (6, 26, 48, 70)),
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


def _select_qr_version(byte_len: int, *, utf8_eci=False) -> int:
    for version in range(1, MAX_QR_VERSION + 1):
        _, _, g1_n, g1_d, g2_n, g2_d, _ = _QR_SPECS[version]
        count_bits = 8 if version <= 9 else 16
        if (12 if utf8_eci else 0) + 4 + count_bits + byte_len * 8 <= (g1_n * g1_d + g2_n * g2_d) * 8:
            return version
    raise ValueError(
        f"QR payload length ({byte_len} bytes) exceeds Version 1-{MAX_QR_VERSION} ECC-L capacity "
        f"({MAX_QR_BYTES} bytes); copy the pairing URI directly instead."
    )


def _encode_codewords(payload: bytes, version: int, *, utf8_eci=False) -> list[int]:
    _, ec_len, g1_n, g1_d, g2_n, g2_d, _ = _QR_SPECS[version]
    data_cw = g1_n * g1_d + g2_n * g2_d
    count_bits = 8 if version <= 9 else 16
    # ECI 26 declares UTF-8 when the payload contains raw non-ASCII text.
    bits = [0, 1, 1, 1, 0, 0, 0, 1, 1, 0, 1, 0] if utf8_eci else []
    bits.extend([0, 1, 0, 0])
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
    """Encode UTF-8 text as an ISO/IEC 18004 QR matrix (Version 1-15, Byte mode, ECC-L)."""
    if not isinstance(data, str) or not data:
        raise ValueError("QR data must be a non-empty string")
    payload = data.encode("utf-8")
    utf8_eci = not data.isascii()
    version = _select_qr_version(len(payload), utf8_eci=utf8_eci)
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

    stream = [(cw >> s) & 1 for cw in _encode_codewords(payload, version, utf8_eci=utf8_eci) for s in range(7, -1, -1)]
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
