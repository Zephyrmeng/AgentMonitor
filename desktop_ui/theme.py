"""Soft Glass dual-theme stylesheet generator (re-exports palette and pulse_icon)."""
import gc
import sys

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QLayout, QWidget

from desktop_ui.brand_icons import pulse_icon
from desktop_ui.theme_palette import (
    DARK_PALETTE,
    LIGHT_PALETTE,
    RADIUS_BUTTON,
    RADIUS_CARD,
    RADIUS_CHIP,
    RADIUS_ELEVATED,
    RADIUS_FIELD,
    RADIUS_PILL,
    RADIUS_TILE,
    SoftGlassPalette,
    current_palette,
    resolve_palette,
    set_current_palette,
)

__all__ = [
    "DARK_PALETTE",
    "LIGHT_PALETTE",
    "SoftGlassPalette",
    "apply_theme",
    "current_palette",
    "pulse_icon",
    "resolve_palette",
]


def _font_family() -> str:
    if sys.platform == "darwin":
        return '"PingFang SC", "Helvetica Neue"'
    if sys.platform == "win32":
        return '"Microsoft YaHei UI", "Segoe UI"'
    return '"Noto Sans CJK SC", "DejaVu Sans"'


def _mono_family() -> str:
    if sys.platform == "darwin":
        return '"Menlo", "Monaco"'
    if sys.platform == "win32":
        return '"Cascadia Mono", "Consolas"'
    return '"JetBrains Mono", "DejaVu Sans Mono"'


def _build_stylesheet(p: SoftGlassPalette, surface_solid: str) -> str:
    font = _font_family()
    mono = _mono_family()
    scroll_handle = "rgba(157, 179, 208, 84)" if p.dark else "rgba(70, 86, 110, 68)"
    scroll_hover = "rgba(157, 179, 208, 138)" if p.dark else "rgba(70, 86, 110, 120)"
    return f"""
        * {{
            font-family: {font};
            outline: none;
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
            font-size: 22px;
            font-weight: 700;
            color: {p.text_primary};
        }}
        QLabel[section="true"] {{
            font-size: 14px;
            font-weight: 600;
            color: {p.text_primary};
        }}
        QLabel[caption="true"], QTextEdit[agentCommand="true"] {{
            font-size: 12px;
            font-weight: 500;
            color: {p.text_tertiary};
        }}
        QLabel[metric="true"] {{
            font-size: 15px;
            font-weight: 600;
            color: {p.text_primary};
        }}
        QLabel[muted="true"] {{
            color: {p.text_secondary};
            font-size: 13px;
            font-weight: 400;
        }}
        QLabel[mono="true"], QTextEdit[agentCommand="true"] {{
            font-family: {mono};
            font-size: 12px;
        }}
        QTextEdit[agentCommand="true"] {{
            background: transparent;
            border: none;
            padding: 0;
        }}
        QLabel[chip="true"] {{
            background: {p.control_fill};
            color: {p.text_secondary};
            border-radius: {RADIUS_CHIP}px;
            padding: 3px 8px;
            font-size: 11px;
            font-weight: 500;
        }}
        QLabel[pill="true"] {{
            background: {p.stale_soft};
            color: {p.stale};
            border-radius: {RADIUS_PILL}px;
            padding: 4px 10px;
            font-size: 12px;
            font-weight: 600;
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
        QLabel[errorBanner="true"], QLabel[bannerTone="error"] {{
            background: {p.failed_soft};
            color: {p.failed};
            border: 1px solid {p.failed};
            border-radius: {RADIUS_TILE}px;
            padding: 8px 12px;
            font-size: 13px;
            font-weight: 600;
        }}
        QLabel[bannerTone="warn"] {{
            background: {p.attention_soft};
            color: {p.attention};
            border: 1px solid {p.attention};
            border-radius: {RADIUS_TILE}px;
            padding: 8px 12px;
            font-size: 13px;
            font-weight: 600;
        }}
        QLabel[bannerTone="info"] {{
            background: {p.running_soft};
            color: {p.running};
            border: 1px solid {p.card_hover_border};
            border-radius: {RADIUS_TILE}px;
            padding: 8px 12px;
            font-size: 13px;
            font-weight: 600;
        }}
        QLabel[bannerTone="good"] {{
            background: {p.ended_soft};
            color: {p.ended};
            border: 1px solid {p.ended};
            border-radius: {RADIUS_TILE}px;
            padding: 8px 12px;
            font-size: 13px;
            font-weight: 600;
        }}
        QFrame[card="true"] {{
            background: {p.card_fill};
            border: 1px solid {p.card_border};
            border-radius: {RADIUS_CARD}px;
        }}
        QFrame[elevated="true"] {{
            background: {p.card_elevated};
            border: 1px solid {p.card_border};
            border-radius: {RADIUS_ELEVATED}px;
        }}
        QFrame[softGlassPainted="true"] {{
            background: transparent;
            border: none;
        }}
        QFrame[tile="true"] {{
            background: {p.field_fill};
            border: 1px solid {p.divider_subtle};
            border-radius: {RADIUS_TILE}px;
        }}
        QFrame[tile="true"][clickable="true"] {{
            background: transparent;
            border: none;
        }}
        QFrame[qrFrame="true"] {{
            background: #FFFFFF;
            border: 1px solid {p.card_border};
            border-radius: {RADIUS_ELEVATED}px;
        }}
        QPushButton {{
            min-height: 32px;
            padding: 5px 15px;
            border-radius: {RADIUS_BUTTON}px;
            border: 1px solid {p.divider_subtle};
            background: {p.control_fill};
            color: {p.running};
            font-size: 13px;
            font-weight: 600;
        }}
        QPushButton:hover {{
            background: {p.control_hover};
        }}
        QPushButton[primary="true"] {{
            background: {p.running};
            color: {p.on_primary};
            border: 1px solid transparent;
            font-weight: 600;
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
        QPushButton[subtleStop="true"] {{
            background: {p.control_fill};
            color: {p.text_secondary};
            border: 1px solid {p.card_border};
            font-weight: 600;
        }}
        QPushButton[subtleStop="true"]:hover {{
            background: {p.failed_soft};
            color: {p.failed};
            border: 1px solid {p.failed};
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
            border-radius: {RADIUS_TILE}px;
            text-align: left;
            padding: 6px 14px;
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
            border-radius: {RADIUS_FIELD}px;
            border: 1px solid {p.card_border};
            background: {p.field_fill};
            color: {p.text_primary};
            font-size: 13px;
        }}
        QLineEdit:focus, QComboBox:focus {{
            border: 1px solid {p.running};
            background: {p.field_focus_fill};
        }}
        QLineEdit[invalid="true"] {{
            border: 1px solid {p.failed};
            background: {p.failed_soft};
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
        QPlainTextEdit {{
            background: {p.card_fill};
            color: {p.text_secondary};
            border: 1px solid {p.card_border};
            border-radius: {RADIUS_TILE}px;
            padding: 10px 12px;
            font-family: {mono};
            font-size: 11.5px;
        }}
        QPlainTextEdit:focus {{
            border: 1px solid {p.running};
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
        QScrollBar:vertical[scrollable="false"]::handle:vertical {{
            background: transparent;
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            background: transparent;
            height: 0px;
        }}
    """


def apply_theme(app: QApplication, theme: str) -> SoftGlassPalette:
    gc.collect()
    p = resolve_palette(app, theme)
    set_current_palette(p)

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
    qss = _build_stylesheet(p, surface_solid)
    was_gc = gc.isenabled()
    if was_gc:
        gc.disable()
    try:
        app.setStyleSheet(qss)
    finally:
        if was_gc:
            gc.enable()
    for top in app.topLevelWidgets():
        for child in top.findChildren(QWidget):
            child.updateGeometry()
            layout_fn = getattr(child, "layout", None)
            if callable(layout_fn):
                _invalidate_layout_tree(layout_fn())
            child.update()
        top.updateGeometry()
        layout_fn = getattr(top, "layout", None)
        if callable(layout_fn):
            _invalidate_layout_tree(layout_fn())
        top.update()
    return p


def _invalidate_layout_tree(layout: QLayout | None) -> None:
    if layout is None:
        return
    for idx in range(layout.count()):
        item = layout.itemAt(idx)
        if item is not None:
            sub = item.layout()
            if sub is not None:
                _invalidate_layout_tree(sub)
    layout.invalidate()
