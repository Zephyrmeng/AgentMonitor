"""Animate UI motion tokens, Soft Glass ambient canvas, capsule nav, and collapsible container."""
import os

from PySide6.QtCore import (
    QEasingCurve, QPointF, QPropertyAnimation, QRectF, Qt, QVariantAnimation, Signal,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QApplication, QGraphicsOpacityEffect, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from desktop_ui.theme import current_palette

# Animate UI tokens matching references/tokens.md & Android SoftGlassMotion.kt
SCALE_PRESS = 0.97
SCALE_CHOICE = 0.985
DURATION_PRESS_MS = 120
DURATION_SWAP_MS = 150
DURATION_SELECTION_MS = 260
DURATION_DISCLOSURE_MS = 320
DURATION_PANEL_IN_MS = 220
COPY_FEEDBACK_MS = 1600


def prefers_reduced_motion() -> bool:
    flag = os.environ.get("AGENT_MONITOR_REDUCE_MOTION", "").strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        return True
    if flag in {"0", "false", "no", "off"}:
        return False
    if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
        return True
    app = QApplication.instance()
    if app is not None:
        try:
            hints = app.styleHints()
            if hints.accessibility().motionPreference() == Qt.MotionPreference.ReducedMotion:
                return True
        except (AttributeError, RuntimeError):
            pass
    return False


def ease_out_curve() -> QEasingCurve:
    """Animate UI ease.out: cubic-bezier(0.23, 1, 0.32, 1)."""
    curve = QEasingCurve(QEasingCurve.Type.BezierSpline)
    curve.addCubicBezierSegment(QPointF(0.23, 1.0), QPointF(0.32, 1.0), QPointF(1.0, 1.0))
    return curve


def ease_soft_curve() -> QEasingCurve:
    """Animate UI ease.soft: cubic-bezier(0.215, 0.61, 0.355, 1)."""
    curve = QEasingCurve(QEasingCurve.Type.BezierSpline)
    curve.addCubicBezierSegment(QPointF(0.215, 0.61), QPointF(0.355, 1.0), QPointF(1.0, 1.0))
    return curve


class AmbientCanvasWidget(QWidget):
    """Soft Glass ambient canvas matching Android SoftGlassAmbientCanvas."""

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        p = current_palette()
        rect = self.rect()
        painter.fillRect(rect, QColor(p.canvas_base))

        max_dim = max(rect.width(), rect.height(), 1)
        cool_center = QPointF(rect.width() * 0.08, rect.height() * 0.18)
        cool_grad = QRadialGradient(cool_center, max_dim * 0.72)
        r, g, b, a = p.glow_primary
        cool_grad.setColorAt(0.0, QColor(r, g, b, a))
        cool_grad.setColorAt(1.0, QColor(r, g, b, 0))
        painter.fillRect(rect, cool_grad)

        warm_center = QPointF(rect.width() * 1.0, rect.height() * 0.66)
        warm_grad = QRadialGradient(warm_center, max_dim * 0.57)
        wr, wg, wb, wa = p.glow_warm
        warm_grad.setColorAt(0.0, QColor(wr, wg, wb, wa))
        warm_grad.setColorAt(1.0, QColor(wr, wg, wb, 0))
        painter.fillRect(rect, warm_grad)
        painter.end()


class SlidingCapsuleNav(QWidget):
    """Floating capsule segmented navigation bar matching Android SharedCapsuleTrack."""

    currentChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._labels: list[str] = []
        self._current = 0
        self._hovered = -1
        self._pressed = -1
        self._keyboard_focus = False
        self._indicator = QRectF()
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(DURATION_SELECTION_MS)
        self._anim.setEasingCurve(ease_soft_curve())
        self._anim.valueChanged.connect(self._on_indicator_moved)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setMouseTracking(True)
        self.setMinimumHeight(42)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def add_item(self, title: str):
        self._labels.append(title)
        if len(self._labels) == 1:
            self._current = 0
        self._sync_indicator(animate=False)
        self.update()

    def item_text(self, index: int) -> str:
        return self._labels[index]

    def count(self) -> int:
        return len(self._labels)

    def current_index(self) -> int:
        return self._current

    def set_current_index(self, index: int):
        if not (0 <= index < len(self._labels)) or index == self._current:
            return
        self._current = index
        self._sync_indicator(animate=not prefers_reduced_motion())
        self.update()
        self.currentChanged.emit(index)

    def _slot_rect(self, index: int) -> QRectF:
        count = max(len(self._labels), 1)
        inset = 4.0
        gap = 3.0
        avail = max(self.width() - 2 * inset - gap * (count - 1), 1.0)
        slot_w = avail / count
        x = inset + index * (slot_w + gap)
        return QRectF(x, inset, slot_w, max(self.height() - 2 * inset, 1.0))

    def _sync_indicator(self, animate: bool):
        if not self._labels or self.width() <= 0 or self.height() <= 0:
            return
        target = self._slot_rect(self._current)
        if not animate or self._indicator.isEmpty():
            self._anim.stop()
            self._indicator = target
            self.update()
            return
        start = QRectF(self._indicator)
        self._anim.stop()
        self._anim.setStartValue(start)
        self._anim.setEndValue(target)
        self._anim.start()

    def _on_indicator_moved(self, value):
        self._indicator = QRectF(value)
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_indicator(animate=False)

    def _index_at(self, pos: QPointF) -> int:
        for i in range(len(self._labels)):
            if self._slot_rect(i).contains(pos):
                return i
        return -1

    def mouseMoveEvent(self, event):
        idx = self._index_at(event.position())
        if idx != self._hovered:
            self._hovered = idx
            self.setCursor(Qt.CursorShape.PointingHandCursor if idx >= 0 else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, event):
        if self._hovered != -1 or self._pressed != -1:
            self._hovered = -1
            self._pressed = -1
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at(event.position())
            if idx >= 0:
                self._pressed = idx
                self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at(event.position())
            self._pressed = -1
            if idx >= 0:
                self.set_current_index(idx)
            self.update()

    def focusInEvent(self, event):
        self._keyboard_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        )
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):
        self._keyboard_focus = False
        super().focusOutEvent(event)
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Left and self._labels:
            self.set_current_index((self._current - 1) % len(self._labels))
            return
        if event.key() == Qt.Key.Key_Right and self._labels:
            self.set_current_index((self._current + 1) % len(self._labels))
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        if not self._labels:
            return
        p = current_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        outer = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        radius = outer.height() / 2.0
        track_color = QColor(241, 245, 252, 20) if p.dark else QColor(18, 28, 45, 17)
        border_color = QColor(157, 179, 208, 60) if p.dark else QColor(167, 185, 208, 86)
        show_focus = self.hasFocus() and self._keyboard_focus
        painter.setBrush(track_color)
        painter.setPen(QPen(QColor(p.running) if show_focus else border_color, 1.8 if show_focus else 1.0))
        painter.drawRoundedRect(outer, radius, radius)

        if self._indicator.isEmpty():
            self._indicator = self._slot_rect(self._current)

        if 0 <= self._hovered < len(self._labels) and self._hovered != self._current:
            hrect = self._slot_rect(self._hovered)
            painter.setBrush(QColor(241, 245, 252, 16) if p.dark else QColor(18, 28, 45, 12))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(hrect, hrect.height() / 2.0, hrect.height() / 2.0)

        pill = QRectF(self._indicator)
        if self._pressed == self._current and not prefers_reduced_motion():
            dx = pill.width() * (1.0 - SCALE_PRESS) / 2.0
            dy = pill.height() * (1.0 - SCALE_PRESS) / 2.0
            pill.adjust(dx, dy, -dx, -dy)
        painter.setBrush(QColor(p.capsule_fill))
        rim = QColor(255, 255, 255, 68) if p.dark else QColor(255, 255, 255, 235)
        painter.setPen(QPen(rim, 1.0))
        painter.drawRoundedRect(pill, pill.height() / 2.0, pill.height() / 2.0)

        base_font = self.font()
        for i, title in enumerate(self._labels):
            rect = self._slot_rect(i)
            selected = i == self._current
            font = QFont(base_font)
            font.setPointSize(13)
            font.setWeight(QFont.Weight.DemiBold if selected else QFont.Weight.Medium)
            painter.setFont(font)
            painter.setPen(QColor(p.text_primary if selected else p.text_secondary))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, title)
        painter.end()


class SoftGlassTabView(QWidget):
    """Drop-in Soft Glass tab shell with QTabWidget-compatible API and gliding capsule nav."""

    currentChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stack = QStackedWidget(self)
        self.nav = SlidingCapsuleNav(self)
        self.nav.currentChanged.connect(self._on_nav_changed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(self.nav)
        layout.addWidget(self._stack, stretch=1)
        self._fade_anim = None
        self._fade_target = None

    def addTab(self, widget: QWidget, title: str) -> int:
        index = self._stack.addWidget(widget)
        self.nav.add_item(title)
        return index

    def tabText(self, index: int) -> str:
        return self.nav.item_text(index)

    def currentIndex(self) -> int:
        return self._stack.currentIndex()

    def setCurrentIndex(self, index: int):
        if not (0 <= index < self._stack.count()):
            return
        if self.nav.current_index() != index:
            self.nav.set_current_index(index)
        else:
            self._apply_stack_index(index)

    def _on_nav_changed(self, index: int):
        self._apply_stack_index(index)
        self.currentChanged.emit(index)

    def _clear_fade_transition(self):
        old_anim = self._fade_anim
        old_target = self._fade_target
        self._fade_anim = None
        self._fade_target = None
        if old_anim is not None:
            try:
                old_anim.stop()
                old_anim.deleteLater()
            except RuntimeError:
                pass
        if old_target is not None:
            try:
                old_target.setGraphicsEffect(None)
            except RuntimeError:
                pass

    def _apply_stack_index(self, index: int):
        if self._stack.currentIndex() == index:
            return
        self._clear_fade_transition()
        self._stack.setCurrentIndex(index)
        if prefers_reduced_motion():
            return
        target = self._stack.currentWidget()
        if target is None:
            return
        effect = QGraphicsOpacityEffect(target)
        target.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", self)
        anim.setDuration(DURATION_PANEL_IN_MS)
        anim.setEasingCurve(ease_out_curve())
        anim.setStartValue(0.68)
        anim.setEndValue(1.0)
        self._fade_anim = anim
        self._fade_target = target

        def _on_finished(expected_anim=anim, expected_target=target):
            if self._fade_anim is not expected_anim:
                return
            self._fade_anim = None
            self._fade_target = None
            try:
                expected_target.setGraphicsEffect(None)
            except RuntimeError:
                pass

        anim.finished.connect(_on_finished)
        anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)


class AnimatedCollapsible(QWidget):
    """Smooth height disclosure container matching Android AnimateCollapsible."""

    def __init__(self, content: QWidget, *, max_expanded_height: int = 180, parent=None):
        super().__init__(parent)
        self._content = content
        self._max_expanded = max_expanded_height
        self._expanded = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(content)
        self.setMaximumHeight(0)
        self.hide()
        self._anim = QPropertyAnimation(self, b"maximumHeight", self)
        self._anim.setDuration(DURATION_DISCLOSURE_MS)
        self._anim.setEasingCurve(ease_soft_curve())
        self._anim.finished.connect(self._on_finished)

    def set_expanded(self, expanded: bool):
        if self._expanded == expanded:
            return
        self._expanded = expanded
        self._anim.stop()
        if prefers_reduced_motion():
            self.setMaximumHeight(self._max_expanded if expanded else 0)
            self.setVisible(expanded)
            return
        if expanded:
            self.show()
            self._anim.setStartValue(self.maximumHeight())
            self._anim.setEndValue(self._max_expanded)
        else:
            self._anim.setStartValue(self.height())
            self._anim.setEndValue(0)
        self._anim.start()

    def _on_finished(self):
        if not self._expanded:
            self.hide()
