"""Soft Glass dual-theme palette tokens and concentric radius scale."""
from dataclasses import dataclass
import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

# Concentric corner radii ladder (HyperOS 4 Soft Glass hierarchy)
RADIUS_ELEVATED = 20
RADIUS_CARD = 18
RADIUS_TILE = 12
RADIUS_FIELD = 11
RADIUS_BUTTON = 16
RADIUS_PILL = 10
RADIUS_CHIP = 7


@dataclass(frozen=True)
class SoftGlassPalette:
    dark: bool
    canvas_base: str
    glow_primary: tuple[int, int, int, int]
    glow_warm: tuple[int, int, int, int]
    card_fill: str
    card_elevated: str
    card_border: str
    card_hover_border: str
    glass_top_rim: str
    glass_bottom_shade: str
    divider_subtle: str
    field_fill: str
    field_focus_fill: str
    control_fill: str
    control_hover: str
    track_fill: str
    capsule_fill: str
    capsule_border: str
    toast_fill: str
    toast_border: str
    text_primary: str
    text_secondary: str
    text_tertiary: str
    running: str
    running_soft: str
    running_hover: str
    on_primary: str
    attention: str
    attention_soft: str
    failed: str
    failed_soft: str
    failed_hover: str
    ended: str
    ended_soft: str
    stale: str
    stale_soft: str


LIGHT_PALETTE = SoftGlassPalette(
    dark=False,
    canvas_base="#EEF3FA",
    glow_primary=(203, 223, 252, 178),
    glow_warm=(245, 220, 198, 143),
    card_fill="rgba(255, 255, 255, 214)",
    card_elevated="rgba(255, 255, 255, 236)",
    card_border="rgba(167, 185, 208, 96)",
    card_hover_border="rgba(20, 85, 200, 128)",
    glass_top_rim="rgba(255, 255, 255, 246)",
    glass_bottom_shade="rgba(18, 28, 45, 16)",
    divider_subtle="rgba(22, 36, 58, 28)",
    field_fill="rgba(18, 28, 45, 14)",
    field_focus_fill="rgba(255, 255, 255, 210)",
    control_fill="rgba(18, 28, 45, 14)",
    control_hover="rgba(20, 85, 200, 26)",
    track_fill="rgba(18, 28, 45, 17)",
    capsule_fill="#F9FBFF",
    capsule_border="rgba(255, 255, 255, 235)",
    toast_fill="rgba(255, 255, 255, 245)",
    toast_border="rgba(167, 185, 208, 128)",
    text_primary="#121C2D",
    text_secondary="#46566E",
    text_tertiary="#516178",
    running="#1455C8",
    running_soft="#E4EEFF",
    running_hover="#1046A8",
    on_primary="#FFFFFF",
    attention="#934900",
    attention_soft="#FFF0DC",
    failed="#B52828",
    failed_soft="#FFE6E6",
    failed_hover="#F8D2D2",
    ended="#166844",
    ended_soft="#E2F6EC",
    stale="#5B687A",
    stale_soft="#EAEFF5",
)

DARK_PALETTE = SoftGlassPalette(
    dark=True,
    canvas_base="#0B1018",
    glow_primary=(29, 53, 89, 174),
    glow_warm=(61, 40, 26, 122),
    card_fill="rgba(24, 33, 48, 204)",
    card_elevated="rgba(29, 39, 56, 228)",
    card_border="rgba(157, 179, 208, 62)",
    card_hover_border="rgba(110, 168, 255, 122)",
    glass_top_rim="rgba(220, 235, 255, 36)",
    glass_bottom_shade="rgba(0, 0, 0, 82)",
    divider_subtle="rgba(232, 240, 255, 28)",
    field_fill="rgba(241, 245, 252, 18)",
    field_focus_fill="rgba(24, 34, 50, 220)",
    control_fill="rgba(241, 245, 252, 18)",
    control_hover="rgba(110, 168, 255, 36)",
    track_fill="rgba(241, 245, 252, 18)",
    capsule_fill="#283850",
    capsule_border="rgba(255, 255, 255, 68)",
    toast_fill="rgba(28, 39, 56, 242)",
    toast_border="rgba(157, 179, 208, 92)",
    text_primary="#F1F5FC",
    text_secondary="#C0CDE0",
    text_tertiary="#9EADC3",
    running="#6EA8FF",
    running_soft="#1B3154",
    running_hover="#8AB9FF",
    on_primary="#0B1018",
    attention="#FFB35C",
    attention_soft="#422A12",
    failed="#FF7D7D",
    failed_soft="#471C20",
    failed_hover="#5C2328",
    ended="#5ED39F",
    ended_soft="#15392A",
    stale="#A5B2C4",
    stale_soft="#242D3B",
)

_CURRENT_PALETTE = LIGHT_PALETTE


def current_palette() -> SoftGlassPalette:
    return _CURRENT_PALETTE


def set_current_palette(palette: SoftGlassPalette) -> None:
    global _CURRENT_PALETTE
    _CURRENT_PALETTE = palette


_RGBA_RE = re.compile(r"rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)")


def parse_color(css: str) -> QColor:
    """Parse hex or CSS rgba(r,g,b,a) (0-255 alpha) safely into a valid QColor."""
    m = _RGBA_RE.match(css.strip())
    if m:
        return QColor(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
    return QColor(css)


def resolve_palette(app: QApplication, theme: str) -> SoftGlassPalette:
    dark = (
        theme == "dark"
        or (theme == "system" and app.styleHints().colorScheme() == Qt.ColorScheme.Dark)
    )
    return DARK_PALETTE if dark else LIGHT_PALETTE
