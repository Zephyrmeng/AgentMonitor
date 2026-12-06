"""Small Qt Widgets shared by the desktop pages."""
from datetime import datetime
import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget


def label(text="", *, style=None):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    if style:
        widget.setProperty(style, True)
    return widget


def button(text, callback, *, primary=False):
    widget = QPushButton(text)
    widget.setProperty("primary", primary)
    widget.clicked.connect(callback)
    return widget


def set_pill(widget, text, tone):
    widget.setText(text)
    if widget.property("tone") != tone:
        widget.setProperty("tone", tone)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def page(title, description):
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(22, 22, 22, 22)
    layout.setSpacing(13)
    layout.addWidget(label(title, style="heading"))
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
