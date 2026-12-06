"""Soft Glass dual-theme palette (matching Android SoftGlassTheme.kt) and pulse icon."""
from dataclasses import dataclass
import sys

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class SoftGlassPalette:
    dark: bool
    canvas_base: str
    glow_primary: tuple[int, int, int, int]
    glow_warm: tuple[int, int, int, int]
    card_fill: str
    card_elevated: str
    card_border: str
    divider_subtle: str
    field_fill: str
    control_fill: str
    control_hover: str
    track_fill: str
    capsule_fill: str
    capsule_border: str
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
    divider_subtle="rgba(22, 36, 58, 28)",
    field_fill="rgba(18, 28, 45, 14)",
    control_fill="rgba(18, 28, 45, 14)",
    control_hover="rgba(20, 85, 200, 26)",
    track_fill="rgba(18, 28, 45, 17)",
    capsule_fill="#F9FBFF",
    capsule_border="rgba(255, 255, 255, 235)",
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
    divider_subtle="rgba(232, 240, 255, 28)",
    field_fill="rgba(241, 245, 252, 18)",
    control_fill="rgba(241, 245, 252, 18)",
    control_hover="rgba(110, 168, 255, 36)",
    track_fill="rgba(241, 245, 252, 18)",
    capsule_fill="#283850",
    capsule_border="rgba(255, 255, 255, 68)",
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


def resolve_palette(app: QApplication, theme: str) -> SoftGlassPalette:
    dark = (
        theme == "dark"
        or (theme == "system" and app.styleHints().colorScheme() == Qt.ColorScheme.Dark)
    )
    return DARK_PALETTE if dark else LIGHT_PALETTE


def _font_family() -> str:
    if sys.platform == "darwin":
        return '"PingFang SC", "SF Pro Text", "Helvetica Neue", sans-serif'
    if sys.platform == "win32":
        return '"Microsoft YaHei UI", "Segoe UI", sans-serif'
    return '"Noto Sans CJK SC", "Inter", sans-serif'


def _mono_family() -> str:
    if sys.platform == "darwin":
        return '"SF Mono", "Menlo", monospace'
    if sys.platform == "win32":
        return '"Cascadia Mono", "Consolas", monospace'
    return '"JetBrains Mono", "DejaVu Sans Mono", monospace'


def apply_theme(app: QApplication, theme: str) -> SoftGlassPalette:
    global _CURRENT_PALETTE
    p = resolve_palette(app, theme)
    _CURRENT_PALETTE = p

    palette = QPalette()
    surface_solid = "#182130" if p.dark else "#FFFFFF"
    for role, color in {
        QPalette.ColorRole.Window: p.canvas_base,
        QPalette.ColorRole.WindowText: p.text_primary,
        QPalette.ColorRole.Base: surface_solid,
        QPalette.ColorRole.AlternateBase: p.canvas_base,
        QPalette.ColorRole.Button: surface_solid,
        QPalette.ColorRole.ButtonText: p.text_primary,
        QPalette.ColorRole.Text: p.text_primary,
        QPalette.ColorRole.Highlight: p.running_soft,
        QPalette.ColorRole.HighlightedText: p.running,
        QPalette.ColorRole.PlaceholderText: p.text_tertiary,
        QPalette.ColorRole.ToolTipBase: surface_solid,
        QPalette.ColorRole.ToolTipText: p.text_primary,
    }.items():
        palette.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(p.text_tertiary))
    app.setPalette(palette)

    font = _font_family()
    mono = _mono_family()
    scroll_handle = "rgba(157, 179, 208, 84)" if p.dark else "rgba(70, 86, 110, 68)"
    scroll_hover = "rgba(157, 179, 208, 138)" if p.dark else "rgba(70, 86, 110, 120)"

    app.setStyleSheet(f"""
        * {{
            font-family: {font};
        }}
        QMainWindow, QDialog {{
            background: {p.canvas_base};
            color: {p.text_primary};
        }}
        QMenuBar {{
            background: {p.canvas_base};
            color: {p.text_secondary};
            border: none;
            padding: 2px 6px;
        }}
        QMenuBar::item {{
            background: transparent;
            padding: 4px 8px;
            border-radius: 6px;
        }}
        QMenuBar::item:selected {{
            background: {p.control_fill};
            color: {p.text_primary};
        }}
        QScrollArea, QScrollArea > QWidget > QWidget {{
            background: transparent;
            border: none;
        }}
        QLabel {{
            color: {p.text_primary};
            background: transparent;
        }}
        QLabel[brand="true"] {{
            font-size: 16px;
            font-weight: 700;
            color: {p.text_primary};
        }}
        QLabel[heading="true"] {{
            font-size: 23px;
            font-weight: 700;
            color: {p.text_primary};
        }}
        QLabel[section="true"] {{
            font-size: 14px;
            font-weight: 650;
            color: {p.text_primary};
        }}
        QLabel[caption="true"] {{
            font-size: 12px;
            font-weight: 600;
            color: {p.text_tertiary};
        }}
        QLabel[metric="true"] {{
            font-size: 15px;
            font-weight: 650;
            color: {p.text_primary};
        }}
        QLabel[muted="true"] {{
            color: {p.text_secondary};
            font-size: 13px;
        }}
        QLabel[mono="true"] {{
            font-family: {mono};
            font-size: 12px;
        }}
        QLabel[chip="true"] {{
            background: {p.control_fill};
            color: {p.text_secondary};
            border-radius: 7px;
            padding: 3px 8px;
            font-size: 11px;
            font-weight: 600;
        }}
        QLabel[pill="true"] {{
            background: {p.stale_soft};
            color: {p.stale};
            border-radius: 9px;
            padding: 4px 10px;
            font-size: 12px;
            font-weight: 650;
        }}
        QLabel[pill="true"][tone="good"] {{
            background: {p.ended_soft};
            color: {p.ended};
        }}
        QLabel[pill="true"][tone="running"] {{
            background: {p.running_soft};
            color: {p.running};
        }}
        QLabel[pill="true"][tone="warn"] {{
            background: {p.attention_soft};
            color: {p.attention};
        }}
        QLabel[pill="true"][tone="bad"] {{
            background: {p.failed_soft};
            color: {p.failed};
        }}
        QLabel[pill="true"][tone="neutral"] {{
            background: {p.stale_soft};
            color: {p.stale};
        }}
        QLabel[errorBanner="true"] {{
            background: {p.failed_soft};
            color: {p.failed};
            border: 1px solid {p.failed};
            border-radius: 12px;
            padding: 8px 12px;
            font-size: 13px;
            font-weight: 600;
        }}
        QFrame[card="true"] {{
            background: {p.card_fill};
            border: 1px solid {p.card_border};
            border-radius: 18px;
        }}
        QFrame[elevated="true"] {{
            background: {p.card_elevated};
            border: 1px solid {p.card_border};
            border-radius: 20px;
        }}
        QFrame[tile="true"] {{
            background: {p.field_fill};
            border: 1px solid {p.divider_subtle};
            border-radius: 14px;
        }}
        QFrame[tile="true"][clickable="true"]:hover {{
            background: {p.control_hover};
            border: 1px solid {p.running};
        }}
        QFrame[tile="true"][clickable="true"]:focus {{
            border: 2px solid {p.running};
        }}
        QFrame[qrFrame="true"] {{
            background: #FFFFFF;
            border: 1px solid {p.card_border};
            border-radius: 20px;
        }}
        QPushButton {{
            min-height: 32px;
            padding: 5px 15px;
            border-radius: 16px;
            border: 1px solid {p.divider_subtle};
            background: {p.control_fill};
            color: {p.running};
            font-size: 13px;
            font-weight: 600;
        }}
        QPushButton:hover {{
            background: {p.control_hover};
        }}
        QPushButton:focus {{
            border: 2px solid {p.running};
        }}
        QPushButton[primary="true"] {{
            background: {p.running};
            color: {p.on_primary};
            border: 1px solid transparent;
            font-weight: 650;
        }}
        QPushButton[primary="true"]:hover {{
            background: {p.running_hover};
        }}
        QPushButton[danger="true"] {{
            background: {p.failed_soft};
            color: {p.failed};
            border: 1px solid transparent;
        }}
        QPushButton[danger="true"]:hover {{
            background: {p.failed_hover};
        }}
        QPushButton[copied="true"] {{
            background: {p.ended_soft};
            color: {p.ended};
            border: 1px solid transparent;
        }}
        QPushButton[drawer="true"] {{
            background: transparent;
            color: {p.text_secondary};
            border: 1px solid {p.divider_subtle};
            border-radius: 14px;
            text-align: left;
            padding: 5px 14px;
        }}
        QPushButton[drawer="true"]:hover {{
            background: {p.control_fill};
            color: {p.text_primary};
        }}
        QPushButton:disabled {{
            background: {p.stale_soft};
            color: {p.text_tertiary};
            border: 1px solid transparent;
        }}
        QLineEdit, QComboBox {{
            min-height: 32px;
            padding: 4px 12px;
            border-radius: 12px;
            border: 1px solid {p.card_border};
            background: {p.field_fill};
            color: {p.text_primary};
            font-size: 13px;
        }}
        QLineEdit:focus, QComboBox:focus {{
            border: 2px solid {p.running};
        }}
        QLineEdit:disabled, QComboBox:disabled {{
            color: {p.text_tertiary};
            background: {p.stale_soft};
        }}
        QComboBox::drop-down {{
            border: none;
            width: 24px;
        }}
        QComboBox QAbstractItemView {{
            background: {surface_solid};
            color: {p.text_primary};
            border: 1px solid {p.card_border};
            border-radius: 10px;
            selection-background-color: {p.running_soft};
            selection-color: {p.running};
            padding: 4px;
        }}
        QCheckBox {{
            spacing: 8px;
            color: {p.text_primary};
            font-size: 13px;
        }}
        QCheckBox::indicator {{
            width: 18px;
            height: 18px;
            border-radius: 6px;
            border: 1.5px solid {p.text_tertiary};
            background: {p.field_fill};
        }}
        QCheckBox::indicator:checked {{
            background: {p.running};
            border: 1.5px solid {p.running};
        }}
        QCheckBox:focus {{
            color: {p.running};
        }}
        QPlainTextEdit {{
            background: {p.card_fill};
            color: {p.text_secondary};
            border: 1px solid {p.card_border};
            border-radius: 14px;
            padding: 10px 12px;
            font-family: {mono};
            font-size: 11.5px;
        }}
        QPlainTextEdit:focus {{
            border: 2px solid {p.running};
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 8px;
            margin: 4px 1px 4px 1px;
        }}
        QScrollBar::handle:vertical {{
            background: {scroll_handle};
            min-height: 28px;
            border-radius: 4px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {scroll_hover};
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            background: transparent;
            height: 0px;
        }}
    """)
    for top in app.topLevelWidgets():
        top.update()
    return p


def _round_pen(color: str, width: float) -> QPen:
    return QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def _pulse_path(start: tuple[float, float], segs: tuple[tuple, ...], end: tuple[float, float]) -> QPainterPath:
    path = QPainterPath(QPointF(*start))
    for lx, ly, cx, cy, ex, ey in segs:
        path.lineTo(lx, ly)
        path.quadTo(cx, cy, ex, ey)
    path.lineTo(*end)
    return path


_MONO_PULSE = ((6.1, 13.1, 7.1, 13.1, 7.6, 12.0), (8.9, 9.1, 9.6, 7.6, 10.3, 9.1), (13.1, 16.1, 13.8, 17.6, 14.5, 16.1), (15.8, 14.2, 16.3, 13.1, 17.4, 13.1))
_COLOR_PULSE = ((41.2, 55.3, 43.6, 55.3, 44.8, 53.1), (47.8, 47.1, 49.5, 43.7, 51.1, 47.2), (56.9, 63.4, 58.5, 66.9, 60.2, 63.5), (63.2, 57.5, 64.4, 55.3, 66.8, 55.3))


def pulse_icon(template: bool = False) -> QIcon:
    icon = QIcon()
    sizes = (16, 18, 20, 32, 36, 40) if template else (16, 20, 24, 32, 48, 64, 128, 256)
    for size in sizes:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if template:
            painter.scale(size / 24.0, size / 24.0)
            painter.setPen(_round_pen("#111111", 2.0))
            for start, span in ((124, 28), (79, 22), (28, 28)):
                painter.drawArc(QRectF(3.4, 3.5, 17.2, 17.2), start * 16, span * 16)
            painter.setPen(_round_pen("#111111", 2.1))
            painter.drawPath(_pulse_path((2.8, 13.1), _MONO_PULSE, (21.2, 13.1)))
            painter.setPen(_round_pen("#111111", 2.0))
            painter.drawLine(QPointF(9.9, 19.7), QPointF(14.1, 19.7))
        else:
            painter.scale(size / 72.0, size / 72.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#323548"))
            painter.drawRoundedRect(QRectF(2.0, 2.0, 68.0, 68.0), 17.0, 17.0)
            painter.translate(36.0, 36.0); painter.scale(0.79, 0.79); painter.translate(-54.0, -54.0)
            for color, start, span in (("#579DF8", 126, 28), ("#F6A641", 79, 22), ("#4BCE8B", 26, 28)):
                painter.setPen(_round_pen(color, 5.3))
                painter.drawArc(QRectF(33.4, 33.3, 41.2, 41.2), start * 16, span * 16)
            painter.setPen(_round_pen("#FFFFFF", 5.2))
            painter.drawPath(_pulse_path((35.0, 55.3), _COLOR_PULSE, (73.0, 55.3)))
            painter.setPen(_round_pen("#7D86A3", 4.3))
            painter.drawLine(QPointF(49.55, 72.65), QPointF(58.45, 72.65))
        painter.end()
        icon.addPixmap(pixmap)
    icon.setIsMask(template)
    return icon
