#!/usr/bin/env python3
"""Generate deterministic xxxhdpi 02-Tinted-Halo bare official agent icons (lossless VP8L WebP)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPen
from PySide6.QtSvg import QSvgRenderer

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop_ui._brand_svg_paths import (  # noqa: E402
    AG_PATH, CLAUDE_PATH, CODEBUDDY_SVG_BODY, CODEX_PATH, DEEPSEEK_PATH,
    QODER_BACK_PATH, QODER_FRONT_PATH, QODER_TAIL_PATH, QWEN_PATHS,
    WORKBUDDY_EYES_PATH, WORKBUDDY_HEAD_PATH,
)

RES = ROOT / "android/app/src/main/res"

# Logical layout: 64dp canvas with 40dp bare icon box (ratio 0.625, 12dp safe halo pad per side).
# Output is xxxhdpi (4px/dp -> 256x256 px), rendered with 4x supersampling (1024x1024) foreground.
CANVAS_DP = 64.0
GLYPH_DP = 40.0
DENSITY_SCALE = 4
SUPERSAMPLE = 4
CANVAS_PX = int(CANVAS_DP * DENSITY_SCALE)
MAX_ICON_BYTES = 48 * 1024

MUTED_MONITOR_FILL = (
    "M 3.183 5.224 A 3.2 3.2 0 0 0 2.5 7.2 L 2.5 13.4 A 3.2 3.2 0 0 0 5.7 16.6 L 14.559 16.6 Z "
    "M 8.041 4.0 L 18.3 4.0 A 3.2 3.2 0 0 1 21.5 7.2 L 21.5 13.4 A 3.2 3.2 0 0 1 20.092 16.051 Z"
)
MUTED_MONITOR_RING = (
    "M 2.454 4.495 A 4.225 4.225 0 0 0 1.475 7.2 L 1.475 13.4 A 4.225 4.225 0 0 0 5.7 17.625 L 15.584 17.625 Z "
    "M 7.016 2.975 L 18.3 2.975 A 4.225 4.225 0 0 1 22.525 7.2 L 22.525 13.4 A 4.225 4.225 0 0 1 20.827 16.786 Z "
    "M 3.916 5.956 A 2.175 2.175 0 0 0 3.525 7.2 L 3.525 13.4 A 2.175 2.175 0 0 0 5.7 15.575 L 13.534 15.575 Z "
    "M 9.066 5.025 L 18.3 5.025 A 2.175 2.175 0 0 1 20.475 7.2 L 20.475 13.4 A 2.175 2.175 0 0 1 19.347 15.306 Z"
)


@dataclass(frozen=True)
class HaloIconSpec:
    key: str
    optical_scale: float
    light_rgb: tuple[int, int, int]
    light_alpha: float
    dark_rgb: tuple[int, int, int]
    dark_alpha: float


CORE_HALO_SPECS: tuple[HaloIconSpec, ...] = (
    HaloIconSpec("antigravity", 1.02, (66, 133, 244), 0.24, (99, 161, 255), 0.30),
    HaloIconSpec("codex", 0.96, (15, 23, 42), 0.18, (226, 232, 240), 0.14),
    HaloIconSpec("claude", 0.98, (217, 119, 87), 0.26, (234, 146, 116), 0.30),
    HaloIconSpec("workbuddy", 1.04, (14, 199, 168), 0.25, (36, 230, 192), 0.28),
    HaloIconSpec("codebuddy", 0.98, (124, 58, 237), 0.25, (167, 139, 250), 0.30),
    HaloIconSpec("kimi", 1.02, (35, 137, 255), 0.25, (68, 155, 255), 0.30),
    HaloIconSpec("zcode", 0.90, (15, 23, 42), 0.18, (226, 232, 240), 0.14),
    HaloIconSpec("qwen", 0.98, (8, 45, 255), 0.22, (91, 123, 255), 0.29),
    HaloIconSpec("qoder", 0.98, (42, 219, 92), 0.24, (66, 234, 116), 0.27),
    HaloIconSpec("deepseek", 0.98, (77, 107, 254), 0.25, (115, 140, 255), 0.30),
    HaloIconSpec("system_idle", 1.00, (37, 130, 244), 0.23, (80, 176, 255), 0.28),
)
FALLBACK_HALO_SPECS: tuple[HaloIconSpec, ...] = (
    HaloIconSpec("unknown", 0.96, (15, 23, 42), 0.16, (192, 210, 232), 0.14),
    HaloIconSpec("system_muted", 1.00, (90, 106, 130), 0.14, (148, 168, 196), 0.16),
)
ALL_HALO_SPECS: tuple[HaloIconSpec, ...] = CORE_HALO_SPECS + FALLBACK_HALO_SPECS


def build_official_svg(key: str, dark: bool) -> str:
    s = "d" if dark else "l"
    if key == "antigravity":
        b0, b1 = ("#63A1FF" if dark else "#4E8EF7"), "#4285F4"
        g, y, r = ("#42BE65" if dark else "#34A853"), ("#FCC934" if dark else "#FBBC05"), ("#F25A4E" if dark else "#EA4335")
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><defs>'
            f'<linearGradient id="ag-{s}-b" gradientUnits="userSpaceOnUse" x1="1" y1="21.5" x2="23" y2="2.5">'
            f'<stop offset="0%" stop-color="{b0}"/><stop offset="100%" stop-color="{b1}"/></linearGradient>'
            f'<radialGradient id="ag-{s}-g" gradientUnits="userSpaceOnUse" cx="7.4" cy="10.4" r="7.5">'
            f'<stop offset="0%" stop-color="{g}" stop-opacity="0.98"/><stop offset="58%" stop-color="{g}" stop-opacity="0.60"/>'
            f'<stop offset="100%" stop-color="{b1}" stop-opacity="0"/></radialGradient>'
            f'<radialGradient id="ag-{s}-y" gradientUnits="userSpaceOnUse" cx="10.6" cy="4.2" r="6.3">'
            f'<stop offset="0%" stop-color="{y}" stop-opacity="1"/><stop offset="56%" stop-color="{y}" stop-opacity="0.74"/>'
            f'<stop offset="100%" stop-color="{y}" stop-opacity="0"/></radialGradient>'
            f'<radialGradient id="ag-{s}-r" gradientUnits="userSpaceOnUse" cx="15.9" cy="6.9" r="7.3">'
            f'<stop offset="0%" stop-color="{r}" stop-opacity="0.98"/><stop offset="58%" stop-color="{r}" stop-opacity="0.62"/>'
            f'<stop offset="100%" stop-color="{b1}" stop-opacity="0"/></radialGradient></defs>'
            f'<path d="{AG_PATH}" fill="url(#ag-{s}-b)"/><path d="{AG_PATH}" fill="url(#ag-{s}-g)"/>'
            f'<path d="{AG_PATH}" fill="url(#ag-{s}-y)"/><path d="{AG_PATH}" fill="url(#ag-{s}-r)"/></svg>'
        )
    if key == "codex":
        c = "#F8FAFC" if dark else "#111318"
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><g transform="translate(12 12) scale(0.90) translate(-12 -12)"><path d="{CODEX_PATH}" fill="{c}"/></g></svg>'
    if key == "claude":
        c = "#EA9274" if dark else "#D97757"
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><g transform="translate(12 12) scale(0.90) translate(-12 -12)"><path d="{CLAUDE_PATH}" fill="{c}"/></g></svg>'
    if key == "workbuddy":
        c0, c1 = ("#24E6C0", "#0CE09A") if dark else ("#0EC7A8", "#00C885")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><defs>'
            f'<linearGradient id="wb-{s}" gradientUnits="userSpaceOnUse" x1="3.5" y1="4" x2="20.5" y2="20.5">'
            f'<stop offset="0%" stop-color="{c0}"/><stop offset="100%" stop-color="{c1}"/></linearGradient></defs>'
            f'<g transform="rotate(-14 12 12)"><path d="{WORKBUDDY_HEAD_PATH}" fill="url(#wb-{s})" fill-rule="evenodd"/>'
            f'<path d="{WORKBUDDY_EYES_PATH}" fill="url(#wb-{s})"/></g></svg>'
        )
    if key == "codebuddy":
        c0, c1 = ("#A78BFA", "#7C3AED") if dark else ("#8B5CF6", "#6D28D9")
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
            + CODEBUDDY_SVG_BODY.format(c0=c0, c1=c1)
            + "</svg>"
        )
    if key == "kimi":
        h0, h1, h2 = ("#2991FF", "#5AAAFF", "#85C3FF") if dark else ("#117DFB", "#449BFF", "#77B6FF")
        dot, bar, cur = ("#5AA7FF", "#0D3D6E", "#57AEFF") if dark else ("#1783FF", "#002E58", "#007CFF")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><defs>'
            f'<radialGradient id="km-{s}" gradientUnits="userSpaceOnUse" cx="9.4" cy="9.6" r="9.4">'
            f'<stop offset="0%" stop-color="{h0}"/><stop offset="76%" stop-color="{h1}"/><stop offset="100%" stop-color="{h2}"/>'
            f'</radialGradient></defs><circle cx="10.4" cy="11.0" r="7.5" fill="url(#km-{s})"/>'
            f'<path d="M 19.6 2.5 C 20.95 2.5 22.0 3.55 22.0 4.9 C 22.0 6.25 20.95 7.3 19.6 7.3 L 18.1 7.3 '
            f'C 17.65 7.3 17.3 6.95 17.3 6.5 L 17.3 4.9 C 17.3 3.55 18.35 2.5 19.6 2.5 Z" fill="{dot}"/>'
            '<g transform="rotate(-8 10.6 9.8)"><rect x="7.4" y="7.5" width="2.0" height="4.2" rx="1.0" fill="#FFFFFF"/>'
            '<rect x="11.7" y="7.5" width="2.0" height="4.2" rx="1.0" fill="#FFFFFF"/></g>'
            f'<rect x="2.2" y="14.4" width="19.4" height="7.1" rx="2.9" fill="{bar}"/>'
            '<path d="M 6.0 16.3 L 8.6 17.95 L 6.0 19.6" stroke="#FFFFFF" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<line x1="10.8" y1="19.5" x2="14.7" y2="19.5" stroke="{cur}" stroke-width="1.75" stroke-linecap="round"/></svg>'
        )
    if key == "zcode":
        c = "#F8FAFC" if dark else "#111318"
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
            f'<path d="M 3.4 3.6 L 13.4 3.6 L 10.35 7.8 L 3.4 7.8 Z" fill="{c}"/>'
            f'<path d="M 15.6 3.6 L 20.6 3.6 L 8.4 20.4 L 3.4 20.4 Z" fill="{c}"/>'
            f'<path d="M 13.65 16.2 L 20.6 16.2 L 20.6 20.4 L 10.6 20.4 Z" fill="{c}"/></svg>'
        )
    if key == "qwen":
        c = "#5B7BFF" if dark else "#082DFF"
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">' + "".join(f'<path d="{p}" fill="{c}"/>' for p in QWEN_PATHS) + "</svg>"
    if key == "qoder":
        top, bot, back = ("#58F386", "#2ADB5C", "#42EA74") if dark else ("#32E364", "#1CC74F", "#2ADB5C")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><defs>'
            f'<linearGradient id="qd-{s}" gradientUnits="userSpaceOnUse" x1="3" y1="3" x2="21" y2="21">'
            f'<stop offset="0%" stop-color="{top}"/><stop offset="100%" stop-color="{bot}"/></linearGradient></defs>'
            f'<path d="{QODER_BACK_PATH}" fill="{back}" fill-opacity="0.46" fill-rule="evenodd"/>'
            f'<path d="{QODER_FRONT_PATH}" fill="url(#qd-{s})" fill-rule="evenodd"/>'
            f'<path d="{QODER_TAIL_PATH}" fill="url(#qd-{s})"/></svg>'
        )
    if key == "deepseek":
        c = "#738CFF" if dark else "#4D6BFE"
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
            f'<g transform="translate(12 12) scale(0.90) translate(-12 -12)"><path d="{DEEPSEEK_PATH}" fill="{c}" fill-rule="evenodd"/></g></svg>'
        )
    if key == "system_idle":
        g0, g1, fc, fa = ("#78B8FF", "#2CE2C8", "#48A0FF", "0.18") if dark else ("#2575F5", "#0EB4A6", "#2575F5", "0.11")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"><defs>'
            f'<linearGradient id="si-{s}" gradientUnits="userSpaceOnUse" x1="2" y1="4" x2="22" y2="20">'
            f'<stop offset="0%" stop-color="{g0}"/><stop offset="100%" stop-color="{g1}"/></linearGradient></defs>'
            f'<rect x="2.5" y="4.0" width="19" height="12.6" rx="3.2" ry="3.2" fill="{fc}" fill-opacity="{fa}" stroke="url(#si-{s})" stroke-width="2.1"/>'
            f'<path d="M 9.2 10.4 L 11.2 12.4 L 15.0 8.5" stroke="url(#si-{s})" stroke-width="2.15" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<line x1="8.2" y1="20.0" x2="15.8" y2="20.0" stroke="url(#si-{s})" stroke-width="2.15" stroke-linecap="round"/></svg>'
        )
    if key == "system_muted":
        c, fa = ("#9CB0CA", "0.10") if dark else ("#687A94", "0.08")
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
            f'<path d="{MUTED_MONITOR_FILL}" fill="{c}" fill-opacity="{fa}"/>'
            f'<path d="{MUTED_MONITOR_RING}" fill="{c}" fill-rule="evenodd"/>'
            f'<line x1="8.2" y1="20.0" x2="15.8" y2="20.0" stroke="{c}" stroke-width="2.05" stroke-linecap="round" stroke-opacity="0.75"/>'
            f'<path d="M 4.8 3.8 L 19.2 18.2" stroke="{c}" stroke-width="2.1" stroke-linecap="round"/></svg>'
        )
    if key == "unknown":
        c = "#C0D2E8" if dark else "#44556E"
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
            f'<path d="M7,4.5 H17 A4,4 0 0,1 21,8.5 V15.5 A4,4 0 0,1 17,19.5 H7 A4,4 0 0,1 3,15.5 V8.5 A4,4 0 0,1 7,4.5 Z" stroke="{c}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M8,10 L10.8,12.2 L8,14.4" stroke="{c}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>'
            f'<path d="M13,14.4 H16" stroke="{c}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>'
        )
    raise ValueError(f"Unsupported icon key: {key}")


def _boxes_for_gauss(sigma: float, passes: int = 4) -> list[int]:
    if sigma <= 0.15:
        return []
    wl = max(1, int(math.floor(math.sqrt((12.0 * sigma * sigma / passes) + 1.0))))
    if wl % 2 == 0:
        wl -= 1
    wl = max(1, wl)
    m = int(round((12.0 * sigma * sigma - passes * wl * wl - 4.0 * passes * wl - 3.0 * passes) / (-4.0 * wl - 4.0)))
    return [wl if i < m else wl + 2 for i in range(passes)]


def _box_blur_axis(src: list[float], w: int, h: int, radius: int, horizontal: bool) -> list[float]:
    if radius <= 0:
        return src[:]
    inv = 1.0 / (2 * radius + 1)
    dst = [0.0] * (w * h)
    outer, inner = (h, w) if horizontal else (w, h)
    for o in range(outer):
        acc = 0.0
        for i in range(min(inner, radius + 1)):
            acc += src[o * w + i if horizontal else i * w + o]
        for i in range(inner):
            dst[o * w + i if horizontal else i * w + o] = acc * inv
            add_i, sub_i = i + radius + 1, i - radius
            if add_i < inner:
                acc += src[o * w + add_i if horizontal else add_i * w + o]
            if sub_i >= 0:
                acc -= src[o * w + sub_i if horizontal else sub_i * w + o]
    return dst


def _gaussian_blur_alpha(alpha: list[float], w: int, h: int, sigma: float) -> list[float]:
    buf = alpha[:]
    for width in _boxes_for_gauss(sigma, passes=4):
        r = (width - 1) // 2
        if r > 0:
            buf = _box_blur_axis(_box_blur_axis(buf, w, h, r, True), w, h, r, False)
    return buf


def _shift_y_linear(alpha: list[float], w: int, h: int, dy: float) -> list[float]:
    out = [0.0] * (w * h)
    for y in range(h):
        sy = y - dy
        y0 = int(math.floor(sy))
        frac = sy - y0
        row_out = y * w
        if 0 <= y0 < h:
            w0, row0 = 1.0 - frac, y0 * w
            for x in range(w):
                out[row_out + x] += alpha[row0 + x] * w0
        if 0 <= y0 + 1 < h and frac > 0.0:
            row1 = (y0 + 1) * w
            for x in range(w):
                out[row_out + x] += alpha[row1 + x] * frac
    return out


def _render_foreground(spec: HaloIconSpec, dark: bool) -> QImage:
    ss_canvas = CANVAS_PX * SUPERSAMPLE
    glyph_ss = GLYPH_DP * spec.optical_scale * DENSITY_SCALE * SUPERSAMPLE
    origin = (ss_canvas - glyph_ss) * 0.5
    hi = QImage(ss_canvas, ss_canvas, QImage.Format.Format_ARGB32_Premultiplied)
    hi.fill(0)
    renderer = QSvgRenderer(QByteArray(build_official_svg(spec.key, dark).encode("utf-8")))
    if not renderer.isValid():
        raise RuntimeError(f"Invalid SVG for {spec.key} (dark={dark})")
    painter = QPainter(hi)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(origin, origin, glyph_ss, glyph_ss))
    painter.end()
    return hi.scaled(
        CANVAS_PX, CANVAS_PX, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation,
    ).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


def _shadow_image(alpha: list[float], w: int, h: int, rgb: tuple[int, int, int], strength: float) -> QImage:
    r, g, b = rgb
    buf = bytearray(w * h * 4)
    for idx, a_val in enumerate(alpha):
        a = min(255, max(0, int(round(a_val * strength * 255.0))))
        if a == 0:
            continue
        off = idx * 4
        buf[off], buf[off + 1], buf[off + 2], buf[off + 3] = (b * a + 127) // 255, (g * a + 127) // 255, (r * a + 127) // 255, a
    return QImage(bytes(buf), w, h, w * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()


def render_halo_icon(spec: HaloIconSpec, dark: bool) -> QImage:
    fg = _render_foreground(spec, dark)
    raw = bytes(fg.constBits())
    alpha = [raw[i * 4 + 3] / 255.0 for i in range(CANVAS_PX * CANVAS_PX)]
    if dark:
        c_dy, c_sig, c_rgb, c_a = 0.9 * DENSITY_SCALE, 0.6 * DENSITY_SCALE, (2, 6, 14), 0.42
        h_dy, h_sig, h_rgb, h_a = 2.4 * DENSITY_SCALE, 3.6 * DENSITY_SCALE, spec.dark_rgb, spec.dark_alpha
    else:
        c_dy, c_sig, c_rgb, c_a = 0.9 * DENSITY_SCALE, 0.55 * DENSITY_SCALE, (15, 23, 42), 0.10
        h_dy, h_sig, h_rgb, h_a = 3.0 * DENSITY_SCALE, 3.3 * DENSITY_SCALE, spec.light_rgb, spec.light_alpha
    halo_field = _gaussian_blur_alpha(_shift_y_linear(alpha, CANVAS_PX, CANVAS_PX, h_dy), CANVAS_PX, CANVAS_PX, h_sig)
    contact_field = _gaussian_blur_alpha(_shift_y_linear(alpha, CANVAS_PX, CANVAS_PX, c_dy), CANVAS_PX, CANVAS_PX, c_sig)

    out = QImage(CANVAS_PX, CANVAS_PX, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(0)
    painter = QPainter(out)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    painter.drawImage(0, 0, _shadow_image(halo_field, CANVAS_PX, CANVAS_PX, h_rgb, h_a))
    painter.drawImage(0, 0, _shadow_image(contact_field, CANVAS_PX, CANVAS_PX, c_rgb, c_a))
    painter.drawImage(0, 0, fg)
    painter.end()
    final = out.convertToFormat(QImage.Format.Format_ARGB32)
    max_edge = max(
        max(((final.pixel(x, 0) >> 24) & 0xFF, (final.pixel(x, CANVAS_PX - 1) >> 24) & 0xFF) for x in range(CANVAS_PX))
        + max(((final.pixel(0, y) >> 24) & 0xFF, (final.pixel(CANVAS_PX - 1, y) >> 24) & 0xFF) for y in range(CANVAS_PX))
    )
    if max_edge > 1:
        raise AssertionError(f"Halo clipped on outer border for {spec.key} (dark={dark}): max_edge={max_edge}")
    return final


def _write_verification_sheet(sheet_path: Path, rendered: dict[tuple[str, bool], QImage]) -> None:
    cols, cell_w, cell_h, pad = len(ALL_HALO_SPECS), 128, 152, 20
    sheet = QImage(cols * cell_w + pad * 2, cell_h * 2 + pad * 3 + 34, QImage.Format.Format_ARGB32)
    sheet.fill(QColor("#E2E8F0"))
    p = QPainter(sheet)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    for row_idx, (dark, bg_hex, fg_hex, title) in enumerate((
        (False, "#FFFFFF", "#0F172A", "Light Ceramic Porcelain (drawable-xxxhdpi · 02 Tinted Halo)"),
        (True, "#151B27", "#F1F5F9", "Dark Carbon Ink (drawable-night-xxxhdpi · 02 Ambient Glow)"),
    )):
        y0 = pad + row_idx * (cell_h + pad + 16)
        p.fillRect(pad, y0, cols * cell_w, cell_h + 16, QColor(bg_hex))
        p.setPen(QPen(QColor("#94A3B8" if not dark else "#334155"), 1))
        p.drawRect(pad, y0, cols * cell_w, cell_h + 16)
        p.setPen(QColor(fg_hex))
        p.setFont(QFont("PingFang SC", 11, QFont.Weight.Bold))
        p.drawText(pad + 12, y0 + 20, title)
        for col_idx, spec in enumerate(ALL_HALO_SPECS):
            cx, cy = pad + col_idx * cell_w, y0 + 28
            p.drawImage(QRectF(cx + 12, cy + 4, 104, 104), rendered[(spec.key, dark)])
            p.setPen(QColor(fg_hex))
            p.setFont(QFont("Menlo", 9))
            p.drawText(QRectF(cx, cy + 110, cell_w, 24), Qt.AlignmentFlag.AlignCenter, spec.key)
    p.end()
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    if not sheet.save(str(sheet_path), "PNG"):
        raise RuntimeError(f"Failed to save verification sheet {sheet_path}")


def generate_all(preview_sheet: Path | None = None) -> dict[str, str]:
    digests: dict[str, str] = {}
    rendered: dict[tuple[str, bool], QImage] = {}
    for dark, folder in ((False, "drawable-xxxhdpi"), (True, "drawable-night-xxxhdpi")):
        out_dir = RES / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        for spec in ALL_HALO_SPECS:
            img = render_halo_icon(spec, dark)
            rendered[(spec.key, dark)] = img
            out_path = out_dir / f"ic_halo_agent_{spec.key}.webp"
            if not img.save(str(out_path), "WEBP", 100):
                raise RuntimeError(f"Failed to save {out_path}")
            raw = out_path.read_bytes()
            if raw[:4] != b"RIFF" or raw[8:12] != b"WEBP" or raw[12:16] != b"VP8L":
                raise AssertionError(f"{out_path} is not lossless VP8L WebP")
            if len(raw) > MAX_ICON_BYTES:
                raise AssertionError(f"{out_path} exceeds {MAX_ICON_BYTES} bytes ({len(raw)})")
            digests[f"{folder}/{out_path.name}"] = hashlib.sha256(raw).hexdigest()
    if preview_sheet is not None:
        _write_verification_sheet(preview_sheet, rendered)
    return digests


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-determinism", action="store_true", help="Run twice and assert identical SHA-256")
    parser.add_argument("--preview-sheet", type=Path, default=None, help="Optional PNG verification collage output")
    args = parser.parse_args(argv)
    _app = QGuiApplication.instance() or QGuiApplication([])
    first = generate_all(preview_sheet=args.preview_sheet)
    if args.verify_determinism:
        second = generate_all(preview_sheet=None)
        if first != second:
            raise AssertionError("Non-deterministic WebP output detected across consecutive runs")
    total_bytes = sum((RES / rel).stat().st_size for rel in first)
    print(f"Generated {len(first)} lossless VP8L halo icons ({total_bytes / 1024:.1f} KB total, deterministic=OK).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
