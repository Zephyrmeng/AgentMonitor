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


class _ClickableTile(QFrame):
    def __init__(self, on_click):
        super().__init__()
        self._on_click = on_click
        self.setProperty("clickable", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._on_click()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.isAutoRepeat():
            self._on_click()
            event.accept()
            return
        super().keyPressEvent(event)


def meta_tile(caption: str, value_widget: QLabel, *, on_click=None):
    frame = _ClickableTile(on_click) if on_click is not None else QFrame()
    frame.setProperty("tile", True)
    if on_click is not None:
        frame.setAccessibleName(caption)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 11, 14, 11)
    layout.setSpacing(4)
    head = QHBoxLayout()
    head.setSpacing(4)
    head.addWidget(label(caption, style="caption"), stretch=1)
    if on_click is not None:
        arrow = label("›", style="caption")
        arrow.setWordWrap(False)
        head.addWidget(arrow)
    layout.addLayout(head)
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
