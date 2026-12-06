"""Shared Soft Glass Qt widget builders aligned with Android UiV3SharedComponents."""
from datetime import datetime
import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from desktop_ui.controls import SoftGlassButton


def label(text="", *, style=None, mono=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    if style:
        widget.setProperty(style, True)
    if mono:
        widget.setProperty("mono", True)
    return widget


def button(text, callback, *, primary=False, danger=False):
    widget = SoftGlassButton(text, primary=primary, danger=danger)
    widget.clicked.connect(callback)
    return widget


def set_pill(widget, text, tone):
    widget.setText(text)
    if widget.property("tone") != tone:
        widget.setProperty("tone", tone)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def card(*, elevated=False, spacing=10, margins=(18, 16, 18, 16)):
    frame = QFrame()
    frame.setProperty("elevated" if elevated else "card", True)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return frame, layout


def meta_tile(caption: str, value_widget: QLabel):
    frame = QFrame()
    frame.setProperty("tile", True)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 11, 14, 11)
    layout.setSpacing(4)
    layout.addWidget(label(caption, style="caption"))
    layout.addWidget(value_widget)
    return frame


def section_header(title: str, chip_text: str | None = None):
    row = QHBoxLayout()
    row.setContentsMargins(2, 4, 2, 0)
    row.setSpacing(8)
    row.addWidget(label(title, style="section"), stretch=1)
    if chip_text:
        row.addWidget(label(chip_text, style="chip"))
    return row


def page(title, description, *, chip_text: str | None = None):
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(18, 14, 18, 22)
    layout.setSpacing(14)
    header = QHBoxLayout()
    header.setSpacing(8)
    header.addWidget(label(title, style="heading"), stretch=1)
    if chip_text:
        header.addWidget(label(chip_text, style="chip"))
    layout.addLayout(header)
    if description:
        layout.addWidget(label(description, style="muted"))
    return widget, layout


def time_label(value):
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%m-%d %H:%M")
        except ValueError:
            pass
    if type(value) in {float, int}:
        try:
            return datetime.fromtimestamp(value).strftime("%m-%d %H:%M")
        except (ValueError, OverflowError, OSError):
            pass
    return "暂无记录"


def diagnostic_text(value):
    text = str(value)[:4000]
    text = re.sub(r"(?i)agentmonitor://\S+", "[配对串已隐藏]", text)
    return re.sub(r"(?i)(?:amc_|amc1-|amv_|bearer\s+)\S+", "[凭据已隐藏]", text)
