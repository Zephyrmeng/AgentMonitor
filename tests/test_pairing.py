"""Tests for read-only pairing deep links, pure-Python QR encoding, and CLI."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.pairing import (
    MAX_QR_BYTES,
    _MASK_PREDICATES,
    _QR_SPECS,
    _bch,
    _gf_mul,
    build_pairing_uri,
    encode_qr_matrix,
    main,
    mask_token,
    parse_pairing_uri,
    render_qr_ascii,
)


def _decode_qr_matrix_ecc_l(grid: list[list[bool]]) -> bytes:
    """Independent ISO/IEC 18004 Byte-mode ECC-L verifier (extracts bits, verifies RS syndromes)."""
    size = len(grid)
    version = (size - 17) // 4
    assert size == 17 + 4 * version and version in _QR_SPECS

    # Verify all three 7x7 finder patterns.
    for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(7):
            for dc in range(7):
                expected = max(abs(dr - 3), abs(dc - 3)) in (0, 1, 3)
                assert grid[r0 + dr][c0 + dc] is expected

    # Verify timing patterns and dark module.
    for i in range(8, size - 8):
        assert grid[6][i] is (i % 2 == 0) and grid[i][6] is (i % 2 == 0)
    assert grid[size - 8][8] is True

    # Read and cross-check both copies of the 15-bit format info.
    c1 = ((8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
          (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8))
    c2 = [(size - 1 - i, 8) for i in range(7)] + [(8, size - 8 + i) for i in range(8)]
    fmt1 = sum(int(grid[r][c]) << (14 - i) for i, (r, c) in enumerate(c1))
    fmt2 = sum(int(grid[r][c]) << (14 - i) for i, (r, c) in enumerate(c2))
    assert fmt1 == fmt2
    unmasked_fmt = fmt1 ^ 0x5412
    ec_indicator = (unmasked_fmt >> 13) & 0b11
    mask_id = (unmasked_fmt >> 10) & 0b111
    assert ec_indicator == 0b01
    assert fmt1 == (_bch((0b01 << 3) | mask_id, 5, 15, 0x537) ^ 0x5412)

    # Mark function modules and verify version info for V7+.
    func = [[False] * size for _ in range(size)]
    for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                if 0 <= r0 + dr < size and 0 <= c0 + dc < size:
                    func[r0 + dr][c0 + dc] = True
    for i in range(8, size - 8):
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
                        assert grid[ar + dr][ac + dc] is (max(abs(dr), abs(dc)) in (0, 2))
                        func[ar + dr][ac + dc] = True
    for i in range(9):
        func[8][i] = func[i][8] = True
    for i in range(8):
        func[8][size - 1 - i] = func[size - 1 - i][8] = True
    if version >= 7:
        expected_vbits = _bch(version, 6, 18, 0x1F25)
        for i in range(18):
            bit = bool((expected_vbits >> i) & 1)
            r, c = i // 3, size - 11 + (i % 3)
            assert grid[r][c] is bit and grid[c][r] is bit
            func[r][c] = func[c][r] = True

    # Extract unmasked codeword bits in zig-zag order.
    pred = _MASK_PREDICATES[mask_id]
    bits: list[int] = []
    col, upward = size - 1, True
    while col > 0:
        if col == 6:
            col -= 1
        for row in (range(size - 1, -1, -1) if upward else range(size)):
            for c in (col, col - 1):
                if not func[row][c]:
                    bits.append(int(grid[row][c] ^ pred(row, c)))
        upward, col = not upward, col - 2

    total_cw, ec_len, g1_n, g1_d, g2_n, g2_d, _ = _QR_SPECS[version]
    codewords = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, total_cw * 8, 8)]

    # De-interleave data and EC blocks and verify all RS syndromes == 0.
    block_sizes = [g1_d] * g1_n + [g2_d] * g2_n
    data_blocks = [[] for _ in block_sizes]
    idx = 0
    for pos in range(max(block_sizes)):
        for b_idx, b_len in enumerate(block_sizes):
            if pos < b_len:
                data_blocks[b_idx].append(codewords[idx])
                idx += 1
    ec_blocks = [[] for _ in block_sizes]
    for _ in range(ec_len):
        for b_idx in range(len(block_sizes)):
            ec_blocks[b_idx].append(codewords[idx])
            idx += 1

    for d_blk, e_blk in zip(data_blocks, ec_blocks):
        full = d_blk + e_blk
        root = 1
        for _ in range(ec_len):
            syndrome = 0
            for coef in full:
                syndrome = _gf_mul(syndrome, root) ^ coef
            assert syndrome == 0
            root = _gf_mul(root, 2)

    data_bits = [(b >> s) & 1 for blk in data_blocks for b in blk for s in range(7, -1, -1)]
    if data_bits[:4] == [0, 1, 1, 1]:
        assert int("".join(map(str, data_bits[4:12])), 2) == 26
        data_bits = data_bits[12:]
    assert data_bits[:4] == [0, 1, 0, 0]
    count_bits = 8 if version <= 9 else 16
    length = int("".join(map(str, data_bits[4:4 + count_bits])), 2)
    start = 4 + count_bits
    return bytes(
        int("".join(map(str, data_bits[start + i * 8:start + (i + 1) * 8])), 2)
        for i in range(length)
    )


@pytest.mark.parametrize(("raw_url", "expected_url"), [
    ("https://monitor.example.com", "https://monitor.example.com"),
    ("https://monitor.example.com/", "https://monitor.example.com"),
    ("https://monitor.example.com:443/", "https://monitor.example.com"),
    ("https://monitor.example.com:8443", "https://monitor.example.com:8443"),
    ("http://127.0.0.1:8765", "http://127.0.0.1:8765"),
    ("http://127.0.0.1:80/", "http://127.0.0.1"),
    ("http://127.0.0.1", "http://127.0.0.1"),
])
def test_build_and_parse_pairing_uri_round_trip(raw_url, expected_url):
    token = "tok_0123456789+=/&%?~!"
    uri = build_pairing_uri(raw_url, token, label="MacBook Pro 办公机")
    assert uri.startswith("agentmonitor://pair?v=1&url=")
    parsed = parse_pairing_uri(uri)
    assert parsed == {
        "version": 1,
        "relay_url": expected_url,
        "viewer_token": token,
        "label": "MacBook Pro 办公机",
    }


def test_pairing_uri_token_length_boundaries_and_label_sanitization():
    min_tok = "a" * 8
    max_tok = "Z" * 256
    assert parse_pairing_uri(build_pairing_uri("https://a.example.com", min_tok))["viewer_token"] == min_tok
    assert parse_pairing_uri(build_pairing_uri("https://a.example.com", max_tok))["viewer_token"] == max_tok

    # Long label is truncated cleanly to <= 40 chars.
    long_label = "工作站-" + "A" * 60
    parsed = parse_pairing_uri(build_pairing_uri("https://a.example.com", min_tok, label=long_label))
    assert parsed["label"] is not None and len(parsed["label"]) == 40 and parsed["label"].endswith("…")

    # Unsafe labels containing secrets or private paths are dropped rather than embedded.
    for unsafe_label in ("/Users/alice/secret", "sk-secret1234567890abcdef", "Bearer supersecret"):
        uri = build_pairing_uri("https://a.example.com", min_tok, label=unsafe_label)
        assert "label=" not in uri
        assert parse_pairing_uri(uri)["label"] is None


@pytest.mark.parametrize("bad_url", [
    "",
    "http://monitor.example.com",
    "http://localhost:8765",
    "http://[::1]:8765",
    "http://192.168.1.10:8765",
    "ftp://monitor.example.com",
    "https://user:pass@monitor.example.com",
    "https://user@monitor.example.com",
    "https://monitor.example.com?foo=bar",
    "https://monitor.example.com#frag",
    "https://monitor.example.com/api/v1/events",
    "https://monitor.example.com:",
    "https://monitor.example.com:0",
    "https://monitor.example.com:65536",
    "https://monitor.example.com:abc",
    "https://monitor.example.com\n",
    "https://bad host.example.com",
])
def test_build_pairing_uri_rejects_unsafe_relay_urls(bad_url):
    with pytest.raises(ValueError):
        build_pairing_uri(bad_url, "valid_token_1234")


@pytest.mark.parametrize("bad_token", [
    "",
    "short7!",
    "x" * 257,
    "token with space",
    "token\nnewline",
    "token\x7fdel",
    "token中文字符123",
    "token\x00nul",
])
def test_build_pairing_uri_rejects_invalid_tokens(bad_token):
    with pytest.raises(ValueError):
        build_pairing_uri("https://monitor.example.com", bad_token)


@pytest.mark.parametrize("bad_uri", [
    "",
    "https://pair?v=1&url=https%3A%2F%2Fa.com&token=12345678",
    "agentmonitor://other?v=1&url=https%3A%2F%2Fa.com&token=12345678",
    "agentmonitor://pair/extra?v=1&url=https%3A%2F%2Fa.com&token=12345678",
    "agentmonitor://user@pair?v=1&url=https%3A%2F%2Fa.com&token=12345678",
    "agentmonitor://pair?v=2&url=https%3A%2F%2Fa.com&token=12345678",
    "agentmonitor://pair?url=https%3A%2F%2Fa.com&token=12345678",
    "agentmonitor://pair?v=1&url=https%3A%2F%2Fa.com",
    "agentmonitor://pair?v=1&token=12345678",
    "agentmonitor://pair?v=1&url=https%3A%2F%2Fa.com&token=12345678&extra=1",
    "agentmonitor://pair?v=1&url=https%3A%2F%2Fa.com&token=12345678&token=87654321",
    "agentmonitor://pair?v=1&url=https%3A%2F%2Fa.com&token=12345678#frag",
    "agentmonitor://pair?v=1&url=http%3A%2F%2Fexample.com&token=12345678",
    "agentmonitor://pair?v=1&url=https%3A%2F%2Fa.com&token=short",
    "agentmonitor://pair?v=1&url=https%3A%2F%2Fa.com&token=1234%ZZ78",
    "agentmonitor://pair?v=1&url=https%3A%2F%2Fa.com&token=12345678&label=%FF",
    "agentmonitor://pair?v=1&url=https%3A%2F%2Fa.com&token=12345678&label=%C3%28",
    "agentmonitor://pair?v=1&url=https%3A%2F%2F%40a.com&token=12345678",
    "agentmonitor://pair?v=1&malformed",
])
def test_parse_pairing_uri_rejects_malformed_or_unsafe_uris(bad_uri):
    with pytest.raises(ValueError):
        parse_pairing_uri(bad_uri)


@pytest.mark.parametrize(("expected_version", "payload"), [
    (1, "hello-v1"),
    (2, "A" * 32),
    (5, "B" * 106),
    (6, "C" * 134),
    (7, "D" * 154),
    (8, "E" * 192),
    (9, "F" * 230),
    (10, "G" * 271),
])
def test_qr_encoder_versions_1_to_10_decode_exactly(expected_version, payload):
    matrix = encode_qr_matrix(payload)
    assert len(matrix) == 17 + 4 * expected_version
    assert _decode_qr_matrix_ecc_l(matrix).decode("utf-8") == payload


def test_qr_encoder_handles_real_pairing_uri_and_rejects_overflow():
    uri = build_pairing_uri(
        "https://monitor.example.com:8443",
        "viewer_tok_0123456789abcdef_XYZ+=",
        label="MacBook Pro",
    )
    matrix = encode_qr_matrix(uri)
    decoded_uri = _decode_qr_matrix_ecc_l(matrix).decode("utf-8")
    assert decoded_uri == uri
    assert parse_pairing_uri(decoded_uri)["viewer_token"] == "viewer_tok_0123456789abcdef_XYZ+="

    rendered = render_qr_ascii(uri)
    lines = rendered.splitlines()
    assert set("".join(lines)).issubset({"▀", "▄", "█", " "})
    assert all(len(line) == len(matrix) + 8 for line in lines)
    assert lines[0] == "█" * (len(matrix) + 8)

    light = render_qr_ascii(uri, invert=False)
    assert light.splitlines()[0] == " " * (len(matrix) + 8)

    with pytest.raises(ValueError, match="copy the pairing URI"):
        render_qr_ascii("x" * (MAX_QR_BYTES + 1))


def test_cli_reads_0600_files_renders_qr_and_never_leaks_token(tmp_path, capsys):
    secret = "SecretViewerToken_9876543210!"
    token_file = tmp_path / "viewer-token"
    token_file.write_text(secret + "\n", encoding="utf-8")
    token_file.chmod(0o600)

    endpoint_file = tmp_path / "relay-endpoint"
    endpoint_file.write_text("https://monitor.example.com/api/v1/events\n", encoding="utf-8")
    endpoint_file.chmod(0o600)

    rc = main(["--endpoint-file", str(endpoint_file), "--token-file", str(token_file), "--label", "Dev Mac"])
    out, err = capsys.readouterr()
    assert rc == 0 and err == ""
    assert "https://monitor.example.com" in out
    assert mask_token(secret) in out
    assert "Dev Mac" in out
    assert secret not in out
    assert any(ch in out for ch in ("▀", "▄", "█"))

    rc2 = main(["--endpoint", "http://127.0.0.1:8765", "--token-file", str(token_file), "--no-qr"])
    out2, err2 = capsys.readouterr()
    assert rc2 == 0 and err2 == ""
    assert "http://127.0.0.1:8765" in out2
    assert mask_token(secret) in out2
    assert secret not in out2
    assert "▀" not in out2 and "▄" not in out2 and "█" not in out2


def test_cli_rejects_insecure_token_file_and_hides_secret_on_error(tmp_path, capsys):
    secret = "bad token with space secret_value"
    token_file = tmp_path / "viewer-token"
    token_file.write_text(secret + "\n", encoding="utf-8")
    token_file.chmod(0o644)

    # Reject overly permissive 0644 token file.
    rc = main(["--endpoint", "https://monitor.example.com", "--token-file", str(token_file)])
    _, err = capsys.readouterr()
    assert rc == 2 and "0600" in err and secret not in err

    # Reject symlink token file.
    real_tok = tmp_path / "real-token"
    real_tok.write_text("valid_secret_token_9999\n", encoding="utf-8")
    real_tok.chmod(0o600)
    sym_tok = tmp_path / "sym-token"
    sym_tok.symlink_to(real_tok)
    rc_sym = main(["--endpoint", "https://monitor.example.com", "--token-file", str(sym_tok)])
    _, err_sym = capsys.readouterr()
    assert rc_sym == 2 and "valid_secret_token_9999" not in err_sym

    # Invalid token content never echoes plaintext to stderr.
    token_file.chmod(0o600)
    assert stat.S_IMODE(os.stat(token_file).st_mode) == 0o600
    rc_bad = main(["--endpoint", "https://monitor.example.com", "--token-file", str(token_file)])
    _, err_bad = capsys.readouterr()
    assert rc_bad == 2 and secret not in err_bad


def test_pairing_rejects_collector_write_token_prefix_and_accepts_viewer_prefix(tmp_path, capsys):
    for bad in ("amc_write_secret_123456", "AMC_UPPER_WRITE_123456", "amc1-legacy-write-123456"):
        with pytest.raises(ValueError, match="amc_\\*"):
            build_pairing_uri("https://monitor.example.com", bad)
        with pytest.raises(ValueError, match="amc_\\*"):
            parse_pairing_uri(f"agentmonitor://pair?v=1&url=https%3A%2F%2Fmonitor.example.com&token={bad}")

    uri = build_pairing_uri("https://monitor.example.com", "amv_readonly_token_9999", label="Studio")
    parsed = parse_pairing_uri(uri)
    assert parsed["viewer_token"] == "amv_readonly_token_9999" and parsed["label"] == "Studio"

    bad_file = tmp_path / "collector.secret"
    bad_file.write_text("amc_never_leak_this_write_key\n", encoding="utf-8")
    bad_file.chmod(0o600)
    rc = main(["--endpoint", "https://monitor.example.com", "--token-file", str(bad_file)])
    _, err = capsys.readouterr()
    assert rc == 2 and "amc_*" in err and "amc_never_leak_this_write_key" not in err
