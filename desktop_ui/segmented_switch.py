"""Soft Glass segmented capsule switch replacing centered dropdowns for 2-way mode selection."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from desktop_ui.motion_engine import (
    SCALE_PRESS,
    SPRING_PRESS,
    SPRING_SELECTION,
    TRANSITION_COLOR,
    SpringChannel,
    TweenChannel,
    lerp_color,
    motion_config,
)
from desktop_ui.theme_palette import current_palette


class SoftGlassSegmentedSwitch(QWidget):
    """Native-feel 2-way/N-way segmented capsule control with QComboBox-compatible data helpers."""

    activated = Signal(int)
    currentIndexChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._items: list[tuple[str, Any]] = []
        self._current = 0
        self._hovered = -1
        self._pressed = -1
        self._initialized = False
        self._keyboard_focus = False
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedHeight(36)
        self.setMinimumWidth(220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._active_x = SpringChannel(SPRING_SELECTION, 3.0, on_change=lambda _: self.update(), owner=self, pixel_space=True)
        self._active_w = SpringChannel(SPRING_SELECTION, 96.0, on_change=lambda _: self.update(), owner=self, pixel_space=True)
        self._text_weights: list[TweenChannel] = []
        self._press_springs: list[SpringChannel] = []

    def count(self) -> int:
        return len(self._items)

    def clear(self) -> None:
        self._items.clear()
        self._text_weights.clear()
        self._press_springs.clear()
        self._current = 0
        self._hovered = -1
        self._pressed = -1
        self._initialized = False
        self.update()

    def addItem(self, text: str, userData: Any = None) -> None:
        is_first = len(self._items) == 0
        self._items.append((str(text), userData))
        self._text_weights.append(
            TweenChannel(TRANSITION_COLOR, 1.0 if is_first else 0.0, on_change=lambda _: self.update(), owner=self)
        )
        self._press_springs.append(SpringChannel(SPRING_PRESS, 1.0, on_change=lambda _: self.update(), owner=self))
        if is_first:
            self._current = 0
        self._initialized = False
        self.update()

    def itemText(self, index: int) -> str:
        return self._items[index][0] if 0 <= index < len(self._items) else ""

    def itemData(self, index: int) -> Any:
        return self._items[index][1] if 0 <= index < len(self._items) else None

    def findData(self, data: Any) -> int:
        return next((i for i, (_, val) in enumerate(self._items) if val == data), -1)

    def findText(self, text: str) -> int:
        return next((i for i, (lbl, _) in enumerate(self._items) if lbl == text), -1)

    def currentIndex(self) -> int:
        return self._current if self._items else -1

    def currentText(self) -> str:
        return self.itemText(self._current)

    def currentData(self) -> Any:
        return self.itemData(self._current)

    def setCurrentIndex(self, index: int) -> None:
        if not (0 <= index < len(self._items)):
            return
        changed = index != self._current
        self._current = index
        self._sync_indicator(animate=changed and not self.signalsBlocked())
        for i, ch in enumerate(self._text_weights):
            target = 1.0 if i == index else 0.0
            if self.signalsBlocked() or motion_config().prefers_reduced_motion():
                ch.set_value(target)
            else:
                ch.animate_to(target)
        self.update()
        if changed and not self.signalsBlocked():
            self.currentIndexChanged.emit(index)

    def sizeHint(self) -> QSize:
        return QSize(max(240, 120 * max(len(self._items), 2)), 36)

    def _slot_rect(self, index: int) -> QRectF:
        cnt = max(len(self._items), 1)
        inset, gap = 3.0, 3.0
        slot_w = max(self.width() - 2 * inset - gap * (cnt - 1), 1.0) / cnt
        return QRectF(inset + index * (slot_w + gap), inset, slot_w, max(self.height() - 2 * inset, 1.0))

    def _sync_indicator(self, animate: bool) -> None:
        if not self._items or self.width() <= 0 or self.height() <= 0:
            return
        idx = min(max(self._current, 0), len(self._items) - 1)
        target = self._slot_rect(idx)
        instant = not animate or not self._initialized or motion_config().prefers_reduced_motion()
        self._initialized = True
        self._active_x.set_target(target.x(), instant=instant)
        self._active_w.set_target(target.width(), instant=instant)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_indicator(animate=False)

    def _index_at(self, pos: QPointF) -> int:
        return next((i for i in range(len(self._items)) if self._slot_rect(i).contains(pos)), -1)

    def _select_by_user(self, index: int) -> None:
        if not self.isEnabled() or not (0 <= index < len(self._items)):
            return
        self.setCurrentIndex(index)
        self.activated.emit(index)

    def mouseMoveEvent(self, event) -> None:
        if not self.isEnabled():
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        idx = self._index_at(event.position())
        if idx != self._hovered:
            self._hovered = idx
            self.setCursor(Qt.CursorShape.PointingHandCursor if idx >= 0 else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, event) -> None:
        self._hovered = -1
        if 0 <= self._pressed < len(self._press_springs):
            self._press_springs[self._pressed].set_target(1.0)
        self._pressed = -1
        self.update()

    def mousePressEvent(self, event) -> None:
        if self.isEnabled() and event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at(event.position())
            if idx >= 0:
                self._pressed = idx
                self._press_springs[idx].set_target(SCALE_PRESS)
                self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at(event.position())
            if 0 <= self._pressed < len(self._press_springs):
                self._press_springs[self._pressed].set_target(1.0)
            self._pressed = -1
            if idx >= 0 and self.isEnabled():
                self._select_by_user(idx)
            self.update()

    def focusInEvent(self, event) -> None:
        self._keyboard_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason,
        )
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        self._keyboard_focus = False
        super().focusOutEvent(event)
        self.update()

    def keyPressEvent(self, event) -> None:
        if self.isEnabled() and self._items:
            n = len(self._items)
            mapping = {
                Qt.Key.Key_Left: (self._current - 1) % n,
                Qt.Key.Key_Right: (self._current + 1) % n,
                Qt.Key.Key_Home: 0,
                Qt.Key.Key_End: n - 1,
            }
            if event.key() in mapping:
                self._select_by_user(mapping[event.key()])
                return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        if not self._items:
            return
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.58)
        outer = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        show_focus = self.hasFocus() and self._keyboard_focus
        painter.setBrush(QColor(241, 245, 252, 22) if p.dark else QColor(18, 28, 45, 16))
        border_col = QColor(p.running) if show_focus else (QColor(157, 179, 208, 64) if p.dark else QColor(167, 185, 208, 92))
        painter.setPen(QPen(border_col, 1.7 if show_focus else 1.0))
        painter.drawRoundedRect(outer, outer.height() / 2.0, outer.height() / 2.0)

        if not self._initialized:
            self._sync_indicator(animate=False)
        inset, slot_h = 3.0, max(self.height() - 6.0, 1.0)
        if 0 <= self._hovered < len(self._items) and self._hovered != self._current and self.isEnabled():
            hr = self._slot_rect(self._hovered)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(241, 245, 252, 20) if p.dark else QColor(18, 28, 45, 14))
            painter.drawRoundedRect(hr, slot_h / 2.0, slot_h / 2.0)

        pill = QRectF(self._active_x.value, inset, self._active_w.value, slot_h)
        cur_s = min(1.0, self._press_springs[self._current].value) if self._current < len(self._press_springs) else 1.0
        if abs(cur_s - 1.0) > 0.001:
            dx, dy = pill.width() * (1 - cur_s) / 2, pill.height() * (1 - cur_s) / 2
            pill.adjust(dx, dy, -dx, -dy)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 50) if p.dark else QColor(18, 28, 45, 18))
        painter.drawRoundedRect(pill.translated(0.0, 1.0), pill.height() / 2.0, pill.height() / 2.0)
        painter.setBrush(QColor(p.capsule_fill))
        painter.setPen(QPen(QColor(255, 255, 255, 76 if p.dark else 240), 1.0))
        painter.drawRoundedRect(pill, pill.height() / 2.0, pill.height() / 2.0)

        c_idle, c_active = QColor(p.text_secondary), QColor(p.text_primary)
        for i, (title, _) in enumerate(self._items):
            rect = self._slot_rect(i)
            weight = self._text_weights[i].value if i < len(self._text_weights) else 0.0
            font = QFont(self.font())
            font.setPointSize(12)
            font.setWeight(QFont.Weight.DemiBold if weight >= 0.5 else QFont.Weight.Medium)
            painter.setFont(font)
            painter.setPen(lerp_color(c_idle, c_active, weight))
            elided = painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, max(int(rect.width()) - 14, 24))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, elided)
        painter.end()
