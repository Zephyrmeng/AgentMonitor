#!/usr/bin/env python3
"""Generate deterministic xxxhdpi G2/G3 smooth-corner 9-patch surfaces and vector badges."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import sys
from xml.etree import ElementTree

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from widget_surface_specs import SURFACE_SPECS, SurfaceSpec

ROOT = SCRIPT_DIR.parent
RES = ROOT / "android/app/src/main/res"
DENSITY_SCALE = 4  # xxxhdpi: 4px == 1dp
SUPERSAMPLE = 4    # 4x supersampled anti-aliasing before box downscale
SMOOTHING = 0.60   # Apple / HyperOS / Figma cornerSmoothing = 0.60
BLACK = 0xFF000000
TRANSPARENT = 0x00000000


@dataclass(frozen=True)
class CornerParams:
    radius: float
    p: float
    x1: float
    x2: float
    x3: float
    y3: float
    center: float
    arc_radius: float
    alpha_deg: float


def parse_colors(xml_path: Path) -> dict[str, QColor]:
    palette: dict[str, QColor] = {}
    root = ElementTree.parse(xml_path).getroot()
    for node in root.findall("color"):
        name = node.attrib["name"]
        raw = (node.text or "").strip().lstrip("#")
        if len(raw) == 6:
            raw = "FF" + raw
        argb = int(raw, 16)
        palette[name] = QColor((argb >> 16) & 0xFF, (argb >> 8) & 0xFF, argb & 0xFF, (argb >> 24) & 0xFF)
    return palette


def _bezier_curvature(p0: tuple[float, float], p1: tuple[float, float],
                      p2: tuple[float, float], p3: tuple[float, float], t: float) -> float:
    u = 1.0 - t
    dx = 3 * u * u * (p1[0] - p0[0]) + 6 * u * t * (p2[0] - p1[0]) + 3 * t * t * (p3[0] - p2[0])
    dy = 3 * u * u * (p1[1] - p0[1]) + 6 * u * t * (p2[1] - p1[1]) + 3 * t * t * (p3[1] - p2[1])
    ddx = 6 * u * (p2[0] - 2 * p1[0] + p0[0]) + 6 * t * (p3[0] - 2 * p2[0] + p1[0])
    ddy = 6 * u * (p2[1] - 2 * p1[1] + p0[1]) + 6 * t * (p3[1] - 2 * p2[1] + p1[1])
    speed = math.hypot(dx, dy)
    return abs(dx * ddy - dy * ddx) / (speed ** 3)


def solve_g2_corner(radius: float, smoothing: float, max_extent: float) -> CornerParams | None:
    """Solve exact G2/G3 monotone smooth-corner parameters (k(0)=0, k(1)=1/r_arc, k'(1)=0)."""
    if radius <= 1e-6:
        return None
    r = min(radius, max_extent)
    s = min(smoothing, max(0.0, max_extent / r - 1.0))
    if s <= 1e-4:
        return CornerParams(r, r, r, r, r, 0.0, r, r, 0.0)
    p = (1.0 + s) * r
    alpha = math.radians(45.0 * s)
    apex = r * (1.0 - 1.0 / math.sqrt(2.0))
    sin_a, cos_a = math.sin(alpha), math.cos(alpha)

    def evaluate(r_arc: float) -> tuple[CornerParams, float]:
        center = apex + r_arc / math.sqrt(2.0)
        x3 = center - r_arc * sin_a
        y3 = center - r_arc * cos_a
        l2 = y3 / sin_a
        x2 = x3 + l2 * cos_a
        b = 3.0 * l2 * l2 / (2.0 * r_arc * sin_a)
        x1 = x2 + b
        pts = ((p, 0.0), (x1, 0.0), (x2, 0.0), (x3, y3))
        dk1 = _bezier_curvature(*pts, 1.0) - _bezier_curvature(*pts, 0.99)
        return CornerParams(r, p, x1, x2, x3, y3, center, r_arc, math.degrees(alpha)), dk1

    lo, hi = 0.55 * r, 0.995 * r
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if evaluate(mid)[1] > 0.0:
            lo = mid
        else:
            hi = mid
    params, _ = evaluate(0.5 * (lo + hi))
    if not (params.p > params.x1 > params.x2 > params.x3 > 0.0):
        raise ValueError(f"Invalid G2 corner solution for R={radius}, s={smoothing}: {params}")
    return params


def build_g2_qpath(x0: float, y0: float, w: float, h: float,
                   radii: tuple[float, float, float, float], smoothing: float) -> QPainterPath:
    max_ext = min(w, h) * 0.5
    tl, tr, br, bl = (solve_g2_corner(r, smoothing, max_ext) for r in radii)
    x1, y1 = x0 + w, y0 + h
    path = QPainterPath()
    path.moveTo(x0 + (tl.p if tl else 0.0), y0)

    path.lineTo(x1 - (tr.p if tr else 0.0), y0)
    if tr:
        if tr.alpha_deg > 0.0:
            path.cubicTo(QPointF(x1 - tr.x1, y0), QPointF(x1 - tr.x2, y0), QPointF(x1 - tr.x3, y0 + tr.y3))
        rect = QRectF(x1 - tr.center - tr.arc_radius, y0 + tr.center - tr.arc_radius,
                      2.0 * tr.arc_radius, 2.0 * tr.arc_radius)
        path.arcTo(rect, 90.0 - tr.alpha_deg, -(90.0 - 2.0 * tr.alpha_deg))
        if tr.alpha_deg > 0.0:
            path.cubicTo(QPointF(x1, y0 + tr.x2), QPointF(x1, y0 + tr.x1), QPointF(x1, y0 + tr.p))

    path.lineTo(x1, y1 - (br.p if br else 0.0))
    if br:
        if br.alpha_deg > 0.0:
            path.cubicTo(QPointF(x1, y1 - br.x1), QPointF(x1, y1 - br.x2), QPointF(x1 - br.y3, y1 - br.x3))
        rect = QRectF(x1 - br.center - br.arc_radius, y1 - br.center - br.arc_radius,
                      2.0 * br.arc_radius, 2.0 * br.arc_radius)
        path.arcTo(rect, -br.alpha_deg, -(90.0 - 2.0 * br.alpha_deg))
        if br.alpha_deg > 0.0:
            path.cubicTo(QPointF(x1 - br.x2, y1), QPointF(x1 - br.x1, y1), QPointF(x1 - br.p, y1))

    path.lineTo(x0 + (bl.p if bl else 0.0), y1)
    if bl:
        if bl.alpha_deg > 0.0:
            path.cubicTo(QPointF(x0 + bl.x1, y1), QPointF(x0 + bl.x2, y1), QPointF(x0 + bl.x3, y1 - bl.y3))
        rect = QRectF(x0 + bl.center - bl.arc_radius, y1 - bl.center - bl.arc_radius,
                      2.0 * bl.arc_radius, 2.0 * bl.arc_radius)
        path.arcTo(rect, 270.0 - bl.alpha_deg, -(90.0 - 2.0 * bl.alpha_deg))
        if bl.alpha_deg > 0.0:
            path.cubicTo(QPointF(x0, y1 - bl.x2), QPointF(x0, y1 - bl.x1), QPointF(x0, y1 - bl.p))

    path.lineTo(x0, y0 + (tl.p if tl else 0.0))
    if tl:
        if tl.alpha_deg > 0.0:
            path.cubicTo(QPointF(x0, y0 + tl.x1), QPointF(x0, y0 + tl.x2), QPointF(x0 + tl.y3, y0 + tl.x3))
        rect = QRectF(x0 + tl.center - tl.arc_radius, y0 + tl.center - tl.arc_radius,
                      2.0 * tl.arc_radius, 2.0 * tl.arc_radius)
        path.arcTo(rect, 180.0 - tl.alpha_deg, -(90.0 - 2.0 * tl.alpha_deg))
        if tl.alpha_deg > 0.0:
            path.cubicTo(QPointF(x0 + tl.x2, y0), QPointF(x0 + tl.x1, y0), QPointF(x0 + tl.p, y0))

    path.closeSubpath()
    return path


def _fmt(v: float) -> str:
    text = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def build_g2_svg_path(x0: float, y0: float, w: float, h: float, radius: float, smoothing: float) -> str:
    c = solve_g2_corner(radius, smoothing, min(w, h) * 0.5)
    assert c is not None
    x1, y1 = x0 + w, y0 + h
    ra = _fmt(c.arc_radius)
    cmds = [f"M {_fmt(x0 + c.p)} {_fmt(y0)}"]
    if x1 - c.p > x0 + c.p + 1e-4:
        cmds.append(f"L {_fmt(x1 - c.p)} {_fmt(y0)}")
    cmds.append(f"C {_fmt(x1 - c.x1)} {_fmt(y0)} {_fmt(x1 - c.x2)} {_fmt(y0)} {_fmt(x1 - c.x3)} {_fmt(y0 + c.y3)}")
    cmds.append(f"A {ra} {ra} 0 0 1 {_fmt(x1 - c.y3)} {_fmt(y0 + c.x3)}")
    cmds.append(f"C {_fmt(x1)} {_fmt(y0 + c.x2)} {_fmt(x1)} {_fmt(y0 + c.x1)} {_fmt(x1)} {_fmt(y0 + c.p)}")
    if y1 - c.p > y0 + c.p + 1e-4:
        cmds.append(f"L {_fmt(x1)} {_fmt(y1 - c.p)}")
    cmds.append(f"C {_fmt(x1)} {_fmt(y1 - c.x1)} {_fmt(x1)} {_fmt(y1 - c.x2)} {_fmt(x1 - c.y3)} {_fmt(y1 - c.x3)}")
    cmds.append(f"A {ra} {ra} 0 0 1 {_fmt(x1 - c.x3)} {_fmt(y1 - c.y3)}")
    cmds.append(f"C {_fmt(x1 - c.x2)} {_fmt(y1)} {_fmt(x1 - c.x1)} {_fmt(y1)} {_fmt(x1 - c.p)} {_fmt(y1)}")
    if x1 - c.p > x0 + c.p + 1e-4:
        cmds.append(f"L {_fmt(x0 + c.p)} {_fmt(y1)}")
    cmds.append(f"C {_fmt(x0 + c.x1)} {_fmt(y1)} {_fmt(x0 + c.x2)} {_fmt(y1)} {_fmt(x0 + c.x3)} {_fmt(y1 - c.y3)}")
    cmds.append(f"A {ra} {ra} 0 0 1 {_fmt(x0 + c.y3)} {_fmt(y1 - c.x3)}")
    cmds.append(f"C {_fmt(x0)} {_fmt(y1 - c.x2)} {_fmt(x0)} {_fmt(y1 - c.x1)} {_fmt(x0)} {_fmt(y1 - c.p)}")
    if y1 - c.p > y0 + c.p + 1e-4:
        cmds.append(f"L {_fmt(x0)} {_fmt(y0 + c.p)}")
    cmds.append(f"C {_fmt(x0)} {_fmt(y0 + c.x1)} {_fmt(x0)} {_fmt(y0 + c.x2)} {_fmt(x0 + c.y3)} {_fmt(y0 + c.x3)}")
    cmds.append(f"A {ra} {ra} 0 0 1 {_fmt(x0 + c.x3)} {_fmt(y0 + c.y3)}")
    cmds.append(f"C {_fmt(x0 + c.x2)} {_fmt(y0)} {_fmt(x0 + c.x1)} {_fmt(y0)} {_fmt(x0 + c.p)} {_fmt(y0)}")
    cmds.append("Z")
    return " ".join(cmds)


def _draw_inset_stroke(
    painter: QPainter, outer_path: QPainterPath, spec: SurfaceSpec,
    inset_dp: float, width_dp: float, brush: QBrush, px_per_dp: float,
) -> None:
    radii = tuple(max(0.0, r - inset_dp) * px_per_dp if r > 0 else 0.0 for r in spec.radii_dp)
    path = build_g2_qpath(
        inset_dp * px_per_dp, inset_dp * px_per_dp,
        (spec.width_dp - 2.0 * inset_dp) * px_per_dp, (spec.height_dp - 2.0 * inset_dp) * px_per_dp,
        radii, SMOOTHING,
    )
    painter.save()
    painter.setClipPath(outer_path)
    pen = QPen(brush, width_dp * px_per_dp, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.restore()


def render_nine_patch(spec: SurfaceSpec, palette: dict[str, QColor]) -> QImage:
    w_px = spec.width_dp * DENSITY_SCALE
    h_px = spec.height_dp * DENSITY_SCALE
    px_per_dp = float(DENSITY_SCALE * SUPERSAMPLE)
    w_ss = w_px * SUPERSAMPLE
    h_ss = h_px * SUPERSAMPLE

    hi = QImage(w_ss, h_ss, QImage.Format.Format_ARGB32_Premultiplied)
    hi.fill(TRANSPARENT)

    outer_radii = tuple(r * px_per_dp for r in spec.radii_dp)
    outer_path = build_g2_qpath(0.0, 0.0, float(w_ss), float(h_ss), outer_radii, SMOOTHING)

    painter = QPainter(hi)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)

    # Layer 1: base fill or 2/3-stop vertical gradient
    start_c = palette[spec.start_color]
    if spec.end_color is not None:
        grad = QLinearGradient(0.0, 0.0, 0.0, float(h_ss))
        grad.setColorAt(0.0, start_c)
        if spec.mid_color is not None:
            grad.setColorAt(spec.mid_stop, palette[spec.mid_color])
        grad.setColorAt(1.0, palette[spec.end_color])
        painter.fillPath(outer_path, QBrush(grad))
    else:
        painter.fillPath(outer_path, QBrush(start_c))

    # Layer 2: top Fresnel sheen + optional bottom soft bounce sheen
    if spec.highlight_start is not None and spec.highlight_end is not None:
        sheen = QLinearGradient(0.0, 0.0, 0.0, float(h_ss))
        sheen.setColorAt(0.0, palette[spec.highlight_start])
        sheen.setColorAt(spec.highlight_stop, palette[spec.highlight_end])
        if spec.bottom_sheen_color is not None:
            sheen.setColorAt(spec.bottom_sheen_start, palette[spec.highlight_end])
            sheen.setColorAt(1.0, palette[spec.bottom_sheen_color])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.fillPath(outer_path, QBrush(sheen))

    # Layer 3: refractive inner bevel stroke (solid or directional gradient)
    if spec.edge_color is not None:
        outer_offset = spec.outer_rim_width_dp if spec.outer_rim_color is not None else 0.0
        inset = outer_offset + spec.edge_width_dp * 0.5
        if spec.edge_end_color is not None:
            edge_grad = QLinearGradient(0.0, 0.0, 0.25 * float(w_ss), float(h_ss))
            edge_grad.setColorAt(0.0, palette[spec.edge_color])
            edge_grad.setColorAt(1.0, palette[spec.edge_end_color])
            edge_brush = QBrush(edge_grad)
        else:
            edge_brush = QBrush(palette[spec.edge_color])
        _draw_inset_stroke(painter, outer_path, spec, inset, spec.edge_width_dp, edge_brush, px_per_dp)

    # Layer 4: optional 0.5dp crisp outer stabilizing hairline
    if spec.outer_rim_color is not None:
        _draw_inset_stroke(
            painter, outer_path, spec, spec.outer_rim_width_dp * 0.5, spec.outer_rim_width_dp,
            QBrush(palette[spec.outer_rim_color]), px_per_dp,
        )

    painter.end()

    # Downsample in premultiplied space for clean, halo-free anti-aliasing
    content = hi.scaled(w_px, h_px, Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_ARGB32)

    out = QImage(w_px + 2, h_px + 2, QImage.Format.Format_ARGB32)
    out.fill(TRANSPARENT)
    p_out = QPainter(out)
    p_out.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    p_out.drawImage(1, 1, content)
    p_out.end()

    # Verify stretch ranges stay safely clear of G2 corner transitions
    max_left_p = max(spec.radii_dp[0], spec.radii_dp[3]) * (1.0 + SMOOTHING)
    max_right_p = max(spec.radii_dp[1], spec.radii_dp[2]) * (1.0 + SMOOTHING)
    max_top_p = max(spec.radii_dp[0], spec.radii_dp[1]) * (1.0 + SMOOTHING)
    max_bottom_p = max(spec.radii_dp[2], spec.radii_dp[3]) * (1.0 + SMOOTHING)
    sx0, sx1 = spec.stretch_x_dp
    sy0, sy1 = spec.stretch_y_dp
    if not (max_left_p <= sx0 < sx1 <= spec.width_dp - max_right_p):
        raise ValueError(f"{spec.name}: X stretch {spec.stretch_x_dp} overlaps corners ({max_left_p}, {max_right_p})")
    if not (max_top_p <= sy0 < sy1 <= spec.height_dp - max_bottom_p):
        raise ValueError(f"{spec.name}: Y stretch {spec.stretch_y_dp} overlaps corners ({max_top_p}, {max_bottom_p})")

    for x in range(sx0 * DENSITY_SCALE + 1, sx1 * DENSITY_SCALE + 1):
        out.setPixel(x, 0, BLACK)
    for y in range(sy0 * DENSITY_SCALE + 1, sy1 * DENSITY_SCALE + 1):
        out.setPixel(0, y, BLACK)
    for x in range(1, w_px + 1):
        out.setPixel(x, h_px + 1, BLACK)
    for y in range(1, h_px + 1):
        out.setPixel(w_px + 1, y, BLACK)
    return out


def verify_nine_patch_file(path: Path, spec: SurfaceSpec) -> None:
    img = QImage(str(path)).convertToFormat(QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    expected_w, expected_h = spec.width_dp * DENSITY_SCALE + 2, spec.height_dp * DENSITY_SCALE + 2
    assert (w, h) == (expected_w, expected_h), f"{path}: size {(w, h)} != {(expected_w, expected_h)}"
    for cx, cy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        assert (img.pixel(cx, cy) & 0xFFFFFFFF) == TRANSPARENT, f"{path}: non-transparent corner {(cx, cy)}"

    def check_edge(coords: list[tuple[int, int]], expected_range: tuple[int, int]) -> None:
        black_indices: list[int] = []
        for idx, (x, y) in enumerate(coords):
            px = img.pixel(x, y) & 0xFFFFFFFF
            assert px in (TRANSPARENT, BLACK), f"{path}: illegal 9-patch border pixel 0x{px:08X} at {(x, y)}"
            if px == BLACK:
                black_indices.append(idx)
        expected = list(range(expected_range[0], expected_range[1]))
        assert black_indices == expected, f"{path}: border marks mismatch {black_indices[:5]}.. vs {expected[:5]}.."

    sx0, sx1 = spec.stretch_x_dp[0] * DENSITY_SCALE, spec.stretch_x_dp[1] * DENSITY_SCALE
    sy0, sy1 = spec.stretch_y_dp[0] * DENSITY_SCALE, spec.stretch_y_dp[1] * DENSITY_SCALE
    check_edge([(x, 0) for x in range(1, w - 1)], (sx0, sx1))
    check_edge([(0, y) for y in range(1, h - 1)], (sy0, sy1))
    check_edge([(x, h - 1) for x in range(1, w - 1)], (0, w - 2))
    check_edge([(w - 1, y) for y in range(1, h - 1)], (0, h - 2))

    if spec.radii_dp[0] > 0:
        assert ((img.pixel(1, 1) >> 24) & 0xFF) == 0, f"{path}: top-left corner leaked"
    if spec.radii_dp[1] > 0:
        assert ((img.pixel(w - 2, 1) >> 24) & 0xFF) == 0, f"{path}: top-right corner leaked"
    if spec.radii_dp[2] > 0:
        assert ((img.pixel(w - 2, h - 2) >> 24) & 0xFF) == 0, f"{path}: bottom-right corner leaked"
    if spec.radii_dp[3] > 0:
        assert ((img.pixel(1, h - 2) >> 24) & 0xFF) == 0, f"{path}: bottom-left corner leaked"
    if "low_fx" in spec.name:
        center_a = (img.pixel(w // 2, h // 2) >> 24) & 0xFF
        assert center_a == 255, f"{path}: low_fx center alpha={center_a}, expected 255"


def main() -> int:
    variants = (
        ("values/colors.xml", RES / "drawable-xxxhdpi"),
        ("values-night/colors.xml", RES / "drawable-night-xxxhdpi"),
    )
    generated = 0
    for color_rel, out_dir in variants:
        palette = parse_colors(RES / color_rel)
        out_dir.mkdir(parents=True, exist_ok=True)
        for spec in SURFACE_SPECS:
            img = render_nine_patch(spec, palette)
            out_path = out_dir / f"{spec.name}.9.png"
            if not img.save(str(out_path), "PNG"):
                raise RuntimeError(f"Failed to save {out_path}")
            verify_nine_patch_file(out_path, spec)
            generated += 1

    print(f"Generated and verified {generated} xxxhdpi pure-white/low-fx .9.png surfaces.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
