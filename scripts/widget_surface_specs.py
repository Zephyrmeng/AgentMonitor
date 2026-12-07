"""Declarative 9-patch pure-white and low-effect widget surface specifications."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SurfaceSpec:
    name: str
    width_dp: int
    height_dp: int
    radii_dp: tuple[float, float, float, float]  # (tl, tr, br, bl)
    stretch_x_dp: tuple[int, int]  # half-open [start, end) in content dp
    stretch_y_dp: tuple[int, int]  # half-open [start, end) in content dp
    start_color: str
    end_color: str | None
    edge_color: str | None
    mid_color: str | None = None
    mid_stop: float = 0.50
    edge_end_color: str | None = None
    edge_width_dp: float = 1.0
    outer_rim_color: str | None = None
    outer_rim_width_dp: float = 0.5
    highlight_start: str | None = None
    highlight_end: str | None = None
    highlight_stop: float = 1.0
    bottom_sheen_color: str | None = None
    bottom_sheen_start: float = 0.82


SURFACE_SPECS: tuple[SurfaceSpec, ...] = (
    # Single-row 63dp surfaces (R = 17.5dp, p = 28.0dp, vertical straight span [28, 35])
    SurfaceSpec(
        name="widget_single_pure_white_bg",
        width_dp=72, height_dp=63, radii_dp=(17.5, 17.5, 17.5, 17.5),
        stretch_x_dp=(32, 40), stretch_y_dp=(30, 33),
        start_color="widget_pure_white_start", end_color="widget_pure_white_end",
        edge_color="widget_pure_white_edge", edge_width_dp=1.0,
    ),
    SurfaceSpec(
        name="widget_single_low_fx_bg",
        width_dp=72, height_dp=63, radii_dp=(17.5, 17.5, 17.5, 17.5),
        stretch_x_dp=(32, 40), stretch_y_dp=(30, 33),
        start_color="widget_low_fx_fill", end_color=None,
        edge_color="widget_low_fx_edge", edge_width_dp=1.0,
    ),
    # Right zone inset 1dp inside 63dp card -> 61dp tall, concentric R = 16.5dp (p = 26.4dp)
    SurfaceSpec(
        name="widget_single_right_zone_pure_white_bg",
        width_dp=36, height_dp=61, radii_dp=(0.0, 16.5, 16.5, 0.0),
        stretch_x_dp=(2, 7), stretch_y_dp=(28, 33),
        start_color="widget_single_right_zone_pure_white", end_color=None,
        edge_color=None,
    ),
    # Multi-row 4x2 / 4x3 surfaces (R = 22dp, p = 35.2dp, straight span [35.2, 60.8])
    SurfaceSpec(
        name="widget_pure_white_bg",
        width_dp=96, height_dp=96, radii_dp=(22.0, 22.0, 22.0, 22.0),
        stretch_x_dp=(42, 54), stretch_y_dp=(42, 54),
        start_color="widget_pure_white_start", end_color="widget_pure_white_end",
        edge_color="widget_pure_white_edge", edge_width_dp=1.0,
    ),
    SurfaceSpec(
        name="widget_low_fx_bg",
        width_dp=96, height_dp=96, radii_dp=(22.0, 22.0, 22.0, 22.0),
        stretch_x_dp=(42, 54), stretch_y_dp=(42, 54),
        start_color="widget_low_fx_fill", end_color=None,
        edge_color="widget_low_fx_edge", edge_width_dp=1.0,
    ),
)
