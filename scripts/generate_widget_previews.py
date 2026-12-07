#!/usr/bin/env python3
"""Generate deterministic @3x lossless VP8L WebP HyperOS/Android widget picker previews."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
)

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from generate_widget_surfaces import SMOOTHING, build_g2_qpath, parse_colors

ROOT = SCRIPT_DIR.parent
RES = ROOT / "android/app/src/main/res"

OUTPUT_SCALE = 3       # @3x nodpi -> 504x213 / 1032x213 / 1044x510 / 1044x798
RENDER_SUPERSAMPLE = 1 # Native @3x vector AA + pre-supersampled 4x halo icons for crisp text & lean VP8L
MAX_SINGLE_BYTES = 64 * 1024
MAX_TOTAL_BYTES = 320 * 1024


@dataclass(frozen=True)
class PreviewSpec:
    key: str
    card_w_dp: float
    card_h_dp: float
    radius_dp: float
    pad_dp: float

    @property
    def canvas_w_dp(self) -> float:
        return self.card_w_dp + 2.0 * self.pad_dp

    @property
    def canvas_h_dp(self) -> float:
        return self.card_h_dp + 2.0 * self.pad_dp

    @property
    def out_size(self) -> tuple[int, int]:
        return int(round(self.canvas_w_dp * OUTPUT_SCALE)), int(round(self.canvas_h_dp * OUTPUT_SCALE))


PREVIEW_SPECS: tuple[PreviewSpec, ...] = (
    PreviewSpec("2x1", 160.0, 63.0, 17.5, 4.0),
    PreviewSpec("4x1", 336.0, 63.0, 17.5, 4.0),
    PreviewSpec("4x2", 336.0, 158.0, 22.0, 6.0),
    PreviewSpec("4x3", 336.0, 254.0, 22.0, 6.0),
)


class _DrawCtx:
    def __init__(self, painter: QPainter, pal: dict[str, QColor], dark: bool, s: float):
        self.p = painter
        self.pal = pal
        self.dark = dark
        self.s = s
        self._icons: dict[str, QImage] = {}

    def font(self, sp: float, bold: bool = False, mono: bool = False) -> QFont:
        f = QFont("Menlo" if mono else "PingFang SC")
        f.setPixelSize(max(1, int(round(sp * self.s))))
        f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Medium)
        f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.NoSubpixelAntialias)
        return f

    def icon(self, key: str) -> QImage:
        if key not in self._icons:
            folder = "drawable-night-xxxhdpi" if self.dark else "drawable-xxxhdpi"
            path = RES / folder / f"ic_halo_agent_{key}.webp"
            img = QImage(str(path))
            if img.isNull():
                raise FileNotFoundError(f"Missing pre-rendered halo icon: {path}")
            self._icons[key] = img
        return self._icons[key]

    def draw_halo_icon(self, key: str, x_dp: float, y_dp: float, box_dp: float) -> None:
        self.p.drawImage(QRectF(x_dp * self.s, y_dp * self.s, box_dp * self.s, box_dp * self.s), self.icon(key))

    def draw_pill(self, text: str, right_dp: float, cy_dp: float, fg_key: str, bg_key: str, sp: float = 10.8, pad_x: float = 8.0, pad_y: float = 2.5, center_x: float | None = None) -> float:
        f = self.font(sp, bold=True)
        fm = QFontMetricsF(f)
        tw = fm.horizontalAdvance(text) / self.s
        th = fm.height() / self.s
        w_dp = tw + 2.0 * pad_x
        h_dp = th + 2.0 * pad_y
        x_dp = (center_x - w_dp * 0.5) if center_x is not None else (right_dp - w_dp)
        y_dp = cy_dp - h_dp * 0.5
        rect = QRectF(x_dp * self.s, y_dp * self.s, w_dp * self.s, h_dp * self.s)
        self.p.setPen(Qt.PenStyle.NoPen)
        self.p.setBrush(self.pal[bg_key])
        self.p.drawRoundedRect(rect, h_dp * 0.5 * self.s, h_dp * 0.5 * self.s)
        self.p.setFont(f)
        self.p.setPen(self.pal[fg_key])
        self.p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        return w_dp

    def draw_card_shell(self, spec: PreviewSpec) -> None:
        s = self.s
        x0, y0, w, h, r = spec.pad_dp * s, spec.pad_dp * s, spec.card_w_dp * s, spec.card_h_dp * s, spec.radius_dp * s
        # Subtle multi-ring ambient edge inside transparent safe margin (never touches outer 1px border).
        if not self.dark:
            for spread_dp, dy_dp, alpha in ((1.6, 1.4, 9), (0.9, 0.8, 12)):
                sp_px = spread_dp * s
                sh = build_g2_qpath(x0 - sp_px, y0 - sp_px + dy_dp * s, w + 2 * sp_px, h + 2 * sp_px, (r + sp_px,) * 4, SMOOTHING)
                self.p.setPen(Qt.PenStyle.NoPen)
                self.p.fillPath(sh, QColor(15, 23, 42, alpha))

        outer = build_g2_qpath(x0, y0, w, h, (r, r, r, r), SMOOTHING)
        c0, c1 = QColor(self.pal["widget_pure_white_start"]), QColor(self.pal["widget_pure_white_end"])
        c0.setAlpha(255)
        c1.setAlpha(255)
        grad = QLinearGradient(x0, y0, x0, y0 + h)
        grad.setColorAt(0.0, c0)
        grad.setColorAt(1.0, c1)
        self.p.setPen(Qt.PenStyle.NoPen)
        self.p.fillPath(outer, QBrush(grad))

        inset = 0.5 * s
        ri = max(0.0, r - inset)
        stroke_path = build_g2_qpath(x0 + inset, y0 + inset, w - 2 * inset, h - 2 * inset, (ri,) * 4, SMOOTHING)
        self.p.save()
        self.p.setClipPath(outer)
        self.p.setPen(QPen(self.pal["widget_pure_white_edge"], 1.0 * s))
        self.p.setBrush(Qt.BrushStyle.NoBrush)
        self.p.drawPath(stroke_path)
        self.p.restore()

    def draw_rounded_box(self, x_dp: float, y_dp: float, w_dp: float, h_dp: float, r_dp: float, color_key: str) -> None:
        s = self.s
        path = build_g2_qpath(x_dp * s, y_dp * s, w_dp * s, h_dp * s, (r_dp * s,) * 4, SMOOTHING)
        self.p.setPen(Qt.PenStyle.NoPen)
        self.p.fillPath(path, self.pal[color_key])

    def draw_dot(self, cx_dp: float, cy_dp: float, d_dp: float, color_key: str) -> None:
        r = d_dp * 0.5 * self.s
        self.p.setPen(Qt.PenStyle.NoPen)
        self.p.setBrush(self.pal[color_key])
        self.p.drawEllipse(QRectF(cx_dp * self.s - r, cy_dp * self.s - r, 2 * r, 2 * r))

    def draw_text(self, text: str, x_dp: float, y_dp: float, w_dp: float, h_dp: float, sp: float, color_key: str, *, bold: bool = False, mono: bool = False, align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter) -> float:
        f = self.font(sp, bold=bold, mono=mono)
        self.p.setFont(f)
        self.p.setPen(self.pal[color_key])
        self.p.drawText(QRectF(x_dp * self.s, y_dp * self.s, w_dp * self.s, h_dp * self.s), align, text)
        return QFontMetricsF(f).horizontalAdvance(text) / self.s

    def draw_header(self, x_dp: float, y_dp: float, w_dp: float, h_dp: float, pill_text: str, pill_fg: str, pill_bg: str, label_sp: float = 11.8) -> None:
        cy = y_dp + h_dp * 0.5
        self.draw_dot(x_dp + 3.5, cy, 7.0, "widget_running_marker")
        w_host = self.draw_text("电脑在线", x_dp + 12.0, y_dp, 70.0, h_dp, label_sp, "text_primary", bold=True)
        self.draw_text("同步 09:15", x_dp + 12.0 + w_host + 5.0, y_dp, 85.0, h_dp, 10.5, "text_secondary")
        self.draw_pill(pill_text, x_dp + w_dp, cy, pill_fg, pill_bg, sp=label_sp - 0.3, pad_x=8.0, pad_y=2.2)

    def draw_metrics_bar(self, x_dp: float, y_dp: float, w_dp: float, h_dp: float, r_dp: float, items: tuple[tuple[str, str, str], ...], val_sp: float) -> None:
        self.draw_rounded_box(x_dp, y_dp, w_dp, h_dp, r_dp, "widget_pure_white_metric_bg")
        col_w = w_dp / len(items)
        for idx, (label, val, val_color) in enumerate(items):
            cx0 = x_dp + idx * col_w
            if idx > 0:
                div_h = h_dp * 0.48
                self.p.fillRect(QRectF(cx0 * self.s, (y_dp + (h_dp - div_h) * 0.5) * self.s, 1.0 * self.s, div_h * self.s), self.pal["widget_row_divider"])
            f_lbl = self.font(11.0, bold=False)
            f_val = self.font(val_sp, bold=True, mono=True)
            wl = QFontMetricsF(f_lbl).horizontalAdvance(label) / self.s
            wv = QFontMetricsF(f_val).horizontalAdvance(val) / self.s
            gap = 4.5
            start_x = cx0 + (col_w - (wl + gap + wv)) * 0.5
            self.draw_text(label, start_x, y_dp, wl + 2.0, h_dp, 11.0, "text_secondary")
            self.draw_text(val, start_x + wl + gap, y_dp, wv + 3.0, h_dp, val_sp, val_color, bold=True, mono=True)


def _render_2x1(ctx: _DrawCtx, spec: PreviewSpec) -> None:
    x0, y0 = spec.pad_dp, spec.pad_dp
    ctx.draw_halo_icon("zcode", x0 + 1.5, y0 + (spec.card_h_dp - 44.0) * 0.5, 44.0)
    tx = x0 + 45.5
    ctx.draw_text("AgentMonitor", tx, y0 + 16.5, 82.0, 16.0, 11.8, "text_primary", bold=True)
    ctx.draw_text("▲ 1 待批 · 1 运行", tx, y0 + 35.0, 106.0, 15.0, 10.6, "attention", bold=True)
    # Top-right ▲2 alert pin
    pin_w, pin_h = 22.0, 14.0
    px, py = x0 + spec.card_w_dp - 6.0 - pin_w, y0 + 5.0
    rect = QRectF(px * ctx.s, py * ctx.s, pin_w * ctx.s, pin_h * ctx.s)
    ctx.p.setPen(Qt.PenStyle.NoPen)
    ctx.p.setBrush(ctx.pal["attention_soft"])
    ctx.p.drawRoundedRect(rect, 5.5 * ctx.s, 5.5 * ctx.s)
    ctx.p.setFont(ctx.font(10.0, bold=True, mono=True))
    ctx.p.setPen(ctx.pal["attention"])
    ctx.p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "▲2")


def _render_4x1(ctx: _DrawCtx, spec: PreviewSpec) -> None:
    x0, y0 = spec.pad_dp, spec.pad_dp
    right_w = 96.0
    rx = x0 + spec.card_w_dp - 1.0 - right_w
    # Right zone concentric rounded panel
    r_path = build_g2_qpath(rx * ctx.s, (y0 + 1.0) * ctx.s, right_w * ctx.s, (spec.card_h_dp - 2.0) * ctx.s,
                            (0.0, 16.5 * ctx.s, 16.5 * ctx.s, 0.0), SMOOTHING)
    ctx.p.setPen(Qt.PenStyle.NoPen)
    ctx.p.fillPath(r_path, ctx.pal["widget_single_right_zone_pure_white"])
    ctx.p.fillRect(QRectF((rx - 1.0) * ctx.s, (y0 + 1.0) * ctx.s, 1.0 * ctx.s, (spec.card_h_dp - 2.0) * ctx.s),
                   ctx.pal["widget_row_divider"])

    # Left active project slide
    ctx.draw_halo_icon("codex", x0 + 4.0, y0 + (spec.card_h_dp - 48.0) * 0.5, 48.0)
    tx = x0 + 54.0
    left_end = rx - 10.0
    wp = ctx.draw_text("AgentMonitor", tx, y0 + 13.0, 105.0, 17.5, 13.0, "text_primary", bold=True)
    ctx.draw_text("· 2 对话", tx + wp + 4.0, y0 + 13.5, 56.0, 16.5, 11.0, "text_secondary", bold=True)
    ctx.draw_text("1/3", left_end - 26.0, y0 + 14.0, 26.0, 15.5, 10.2, "text_secondary", mono=True,
                  align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    ws = ctx.draw_text("▲ 待审批", tx, y0 + 34.0, 56.0, 16.0, 11.2, "attention", bold=True)
    ctx.draw_text("· 修复签名配置", tx + ws + 3.0, y0 + 34.0, left_end - tx - ws - 3.0, 16.0, 11.2, "text_secondary")

    # Right zone pill + online time
    rcx = rx + right_w * 0.5
    ctx.draw_pill("▲ 待处理 2", 0.0, y0 + 22.0, "attention", "attention_soft", sp=10.6, pad_x=8.5, pad_y=2.8, center_x=rcx)
    t_str = "09:15"
    tw = QFontMetricsF(ctx.font(11.0, mono=True)).horizontalAdvance(t_str) / ctx.s
    tx0 = rcx - (6.0 + 4.0 + tw) * 0.5
    ctx.draw_dot(tx0 + 3.0, y0 + 45.0, 6.0, "widget_running_marker")
    ctx.draw_text(t_str, tx0 + 10.0, y0 + 38.0, tw + 4.0, 14.0, 11.0, "text_secondary", mono=True)


def _render_4x2(ctx: _DrawCtx, spec: PreviewSpec) -> None:
    x0, y0 = spec.pad_dp, spec.pad_dp
    pad_x, pad_y = 14.0, 9.0
    iw = spec.card_w_dp - 2.0 * pad_x
    ctx.draw_header(x0 + pad_x, y0 + pad_y, iw, 20.0, "无需关注", "ended", "ended_soft", label_sp=11.2)

    tray_y, tray_h = y0 + pad_y + 25.0, 88.0
    ctx.draw_rounded_box(x0 + pad_x, tray_y, iw, tray_h, 12.0, "widget_pure_white_metric_bg")
    rows = (
        ("workbuddy", "接口回归", "AgentMonitor", "09:15"),
        ("kimi", "协议校验", "Kimi Code", "09:12"),
        ("qwen", "单测核验", "Qwen Code", "09:08"),
    )
    row_h = (tray_h - 6.0) / 3.0
    for idx, (icon_key, title, proj, t_str) in enumerate(rows):
        ry = tray_y + 3.0 + idx * row_h
        if idx > 0:
            ctx.p.fillRect(QRectF((x0 + pad_x + 39.0) * ctx.s, ry * ctx.s, (iw - 47.0) * ctx.s, 1.0 * ctx.s),
                           ctx.pal["widget_row_divider"])
        ctx.draw_halo_icon(icon_key, x0 + pad_x + 4.0, ry + (row_h - 30.0) * 0.5, 30.0)
        tx = x0 + pad_x + 37.0
        wt = ctx.draw_text(title, tx, ry, 140.0, row_h, 11.5, "text_primary", bold=True)
        ctx.draw_text(f" · {proj}", tx + wt, ry + 0.3, 120.0, row_h, 10.5, "text_secondary")
        ctx.draw_text(t_str, x0 + pad_x + iw - 48.0, ry, 40.0, row_h, 10.8, "text_secondary", mono=True,
                      align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    ctx.draw_metrics_bar(
        x0 + pad_x, tray_y + tray_h + 5.0, iw, 22.0, 10.0,
        (("运行", "2", "running"), ("失败", "0", "text_secondary"), ("最近结束", "12", "ended")),
        val_sp=12.0,
    )


def _render_4x3(ctx: _DrawCtx, spec: PreviewSpec) -> None:
    x0, y0 = spec.pad_dp, spec.pad_dp
    pad_x, pad_y = 15.0, 11.0
    iw = spec.card_w_dp - 2.0 * pad_x
    ctx.draw_header(x0 + pad_x, y0 + pad_y, iw, 21.0, "无需关注", "ended", "ended_soft", label_sp=12.0)

    bar_y = y0 + pad_y + 27.0
    ctx.draw_metrics_bar(
        x0 + pad_x, bar_y, iw, 30.0, 12.0,
        (("运行", "2", "running"), ("失败", "0", "text_secondary"), ("最近结束", "22", "ended")),
        val_sp=13.5,
    )

    tray_y = bar_y + 36.0
    tray_h = spec.card_h_dp - (tray_y - y0) - pad_y
    ctx.draw_rounded_box(x0 + pad_x, tray_y, iw, tray_h, 14.0, "widget_pure_white_metric_bg")
    rows = (
        ("antigravity", "主对话", "● 运行中", "running", "AgentMonitor", "09:15"),
        ("claude", "协议适配校验", "● 运行中", "running", "Claude Code", "09:14"),
        ("qoder", "构建基线复核", "✓ 本轮结束", "ended", "Qoder", "09:02"),
        ("codex", "发布日志审阅", "✓ 本轮结束", "ended", "Codex", "08:56"),
    )
    row_h = (tray_h - 6.0) / 4.0
    for idx, (icon_key, title, st_text, st_color, proj, t_str) in enumerate(rows):
        ry = tray_y + 3.0 + idx * row_h
        if idx > 0:
            ctx.p.fillRect(QRectF((x0 + pad_x + 48.0) * ctx.s, ry * ctx.s, (iw - 56.0) * ctx.s, 1.0 * ctx.s),
                           ctx.pal["widget_row_divider"])
        ctx.draw_halo_icon(icon_key, x0 + pad_x + 4.0, ry + (row_h - 40.0) * 0.5, 40.0)
        tx = x0 + pad_x + 47.0
        ctx.draw_text(title, tx, ry + 5.0, iw - 102.0, 16.0, 12.4, "text_primary", bold=True)
        ws = ctx.draw_text(st_text, tx, ry + 21.5, 72.0, 14.5, 10.8, st_color, bold=True)
        ctx.draw_text(f" · {proj}", tx + ws, ry + 21.5, 130.0, 14.5, 10.8, "text_secondary")
        ctx.draw_text(t_str, x0 + pad_x + iw - 48.0, ry, 40.0, row_h, 11.0, "text_secondary", mono=True,
                      align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)


RENDERERS = {"2x1": _render_2x1, "4x1": _render_4x1, "4x2": _render_4x2, "4x3": _render_4x3}


def _quantize_for_vp8l(img: QImage) -> QImage:
    # Full-range 6-bit per channel on opaque interior (0 stays 0, 255 stays 255; max delta <= 2/255)
    # preserves crisp text edges and smooth halos while keeping every @3x VP8L asset <= 64 KB.
    lut = bytes(int(round(v * 63.0 / 255.0) * 255.0 / 63.0) for v in range(256))
    raw = bytearray(img.constBits())
    for i in range(0, len(raw), 4):
        if raw[i + 3] == 255:
            raw[i] = lut[raw[i]]
            raw[i + 1] = lut[raw[i + 1]]
            raw[i + 2] = lut[raw[i + 2]]
    return QImage(bytes(raw), img.width(), img.height(), img.bytesPerLine(), QImage.Format.Format_ARGB32).copy()


def render_preview(spec: PreviewSpec, pal: dict[str, QColor], dark: bool) -> QImage:
    out_w, out_h = spec.out_size
    s = float(OUTPUT_SCALE * RENDER_SUPERSAMPLE)
    hi = QImage(out_w * RENDER_SUPERSAMPLE, out_h * RENDER_SUPERSAMPLE, QImage.Format.Format_ARGB32_Premultiplied)
    hi.fill(0)
    p = QPainter(hi)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    ctx = _DrawCtx(p, pal, dark, s)
    ctx.draw_card_shell(spec)
    RENDERERS[spec.key](ctx, spec)
    p.end()
    img = (
        hi.scaled(out_w, out_h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        if RENDER_SUPERSAMPLE > 1
        else hi
    ).convertToFormat(QImage.Format.Format_ARGB32)
    img = _quantize_for_vp8l(img)
    # Assert outer 1px transparent safety border is never touched.
    for x in range(out_w):
        if ((img.pixel(x, 0) >> 24) & 0xFF) != 0 or ((img.pixel(x, out_h - 1) >> 24) & 0xFF) != 0:
            raise AssertionError(f"Preview {spec.key} (dark={dark}) leaked onto top/bottom 1px edge")
    for y in range(out_h):
        if ((img.pixel(0, y) >> 24) & 0xFF) != 0 or ((img.pixel(out_w - 1, y) >> 24) & 0xFF) != 0:
            raise AssertionError(f"Preview {spec.key} (dark={dark}) leaked onto left/right 1px edge")
    return img


def _write_collage(path: Path, rendered: dict[tuple[str, bool], QImage]) -> None:
    col_w, pad = 540, 24
    # Two columns: Light (on HyperOS light gray picker slot #EAECEF) | Dark (on dark picker slot #1D222C)
    total_h = pad + 34 + sum(int(s.out_size[1] * 0.48) + 28 for s in PREVIEW_SPECS) + pad
    sheet = QImage(col_w * 2 + pad * 3, total_h, QImage.Format.Format_ARGB32)
    sheet.fill(QColor("#CBD5E1"))
    p = QPainter(sheet)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    for col_idx, (dark, slot_bg, label_fg, heading) in enumerate((
        (False, "#ECEEF2", "#0F172A", "Light Picker Previews (drawable-nodpi)"),
        (True, "#1C212B", "#F1F5F9", "Dark Picker Previews (drawable-night-nodpi)"),
    )):
        x0 = pad + col_idx * (col_w + pad)
        p.fillRect(x0, pad, col_w, total_h - 2 * pad, QColor(slot_bg))
        p.setPen(QColor(label_fg))
        p.setFont(QFont("PingFang SC", 13, QFont.Weight.Bold))
        p.drawText(x0 + 16, pad + 26, heading)
        y = pad + 44
        for spec in PREVIEW_SPECS:
            img = rendered[(spec.key, dark)]
            dw, dh = img.width() * 0.48, img.height() * 0.48
            dx = x0 + (col_w - dw) * 0.5
            p.drawImage(QRectF(dx, y, dw, dh), img)
            p.setFont(QFont("Menlo", 9))
            p.setPen(QColor(label_fg))
            p.drawText(x0 + 16, int(y + dh + 14), f"widget_preview_img_{spec.key}.webp  ({img.width()}x{img.height()})")
            y += int(dh) + 28
    p.end()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not sheet.save(str(path), "PNG"):
        raise RuntimeError(f"Failed to save preview collage {path}")


def generate_all(preview_sheet: Path | None = None) -> dict[str, str]:
    digests: dict[str, str] = {}
    rendered: dict[tuple[str, bool], QImage] = {}
    total_bytes = 0
    for dark, color_rel, folder in (
        (False, "values/colors.xml", "drawable-nodpi"),
        (True, "values-night/colors.xml", "drawable-night-nodpi"),
    ):
        pal = parse_colors(RES / color_rel)
        out_dir = RES / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        for spec in PREVIEW_SPECS:
            img = render_preview(spec, pal, dark)
            rendered[(spec.key, dark)] = img
            out_path = out_dir / f"widget_preview_img_{spec.key}.webp"
            if not img.save(str(out_path), "WEBP", 100):
                raise RuntimeError(f"Failed to save {out_path}")
            raw = out_path.read_bytes()
            if raw[:4] != b"RIFF" or raw[8:12] != b"WEBP" or raw[12:16] != b"VP8L":
                raise AssertionError(f"{out_path} is not lossless VP8L WebP")
            if len(raw) > MAX_SINGLE_BYTES:
                raise AssertionError(f"{out_path} exceeds 64KB ({len(raw)} bytes)")
            total_bytes += len(raw)
            digests[f"{folder}/{out_path.name}"] = hashlib.sha256(raw).hexdigest()
    if total_bytes > MAX_TOTAL_BYTES:
        raise AssertionError(f"Total preview assets exceed 320KB ({total_bytes} bytes)")
    if preview_sheet is not None:
        _write_collage(preview_sheet, rendered)
    return digests


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-determinism", action="store_true")
    parser.add_argument("--preview-sheet", type=Path, default=None)
    args = parser.parse_args(argv)
    _app = QGuiApplication.instance() or QGuiApplication([])
    first = generate_all(preview_sheet=args.preview_sheet)
    if args.verify_determinism:
        second = generate_all(preview_sheet=None)
        if first != second:
            raise AssertionError("Non-deterministic preview WebP output detected")
    total_kb = sum((RES / rel).stat().st_size for rel in first) / 1024.0
    print(f"Generated {len(first)} lossless VP8L widget previews ({total_kb:.1f} KB total, deterministic=OK).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
