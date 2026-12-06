"""Soft Glass interactive controls (Button, CopyButton, Switch, ComboBox) with Animate UI feedback."""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QCheckBox, QComboBox, QPushButton, QStyle, QStyleOptionButton

from desktop_ui.motion import (
    COPY_FEEDBACK_MS, DURATION_PRESS_MS, SCALE_PRESS, ease_out_curve, prefers_reduced_motion,
)
from desktop_ui.theme import current_palette


class SoftGlassButton(QPushButton):
    """QPushButton with Animate UI press-scale feedback (0.97 on press, no hover scale)."""

    def __init__(self, text: str = "", parent=None, *, primary: bool = False, danger: bool = False):
        super().__init__(text, parent)
        self.setProperty("primary", primary)
        self.setProperty("danger", danger)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scale = 1.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(DURATION_PRESS_MS)
        self._anim.setEasingCurve(ease_out_curve())
        self._anim.valueChanged.connect(self._on_scale_changed)
        self.pressed.connect(lambda: self._animate_scale(SCALE_PRESS))
        self.released.connect(lambda: self._animate_scale(1.0))

    def _on_scale_changed(self, value):
        self._scale = float(value)
        self.update()

    def _animate_scale(self, target: float):
        if prefers_reduced_motion() or not self.isEnabled():
            self._anim.stop()
            self._scale = 1.0
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._scale)
        self._anim.setEndValue(target)
        self._anim.start()

    def _is_press_key(self, key) -> bool:
        if key == Qt.Key.Key_Space:
            return True
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            return self.isDefault() or self.autoDefault()
        return False

    def keyPressEvent(self, event):
        if self._is_press_key(event.key()) and not event.isAutoRepeat():
            self._animate_scale(SCALE_PRESS)
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if self._is_press_key(event.key()) and not event.isAutoRepeat():
            self._animate_scale(1.0)
        super().keyReleaseEvent(event)

    def paintEvent(self, event):
        if abs(self._scale - 1.0) < 0.001:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        painter.translate(cx, cy)
        painter.scale(self._scale, self._scale)
        painter.translate(-cx, -cy)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self)
        painter.end()


class AnimatedCopyButton(SoftGlassButton):
    """Copy button with Animate UI swap state ('复制' -> '✓ 已复制', auto-resets after 1.6s)."""

    def __init__(self, idle_text: str, copied_text: str, on_copy, parent=None):
        super().__init__(idle_text, parent, primary=False)
        self._idle_text = idle_text
        self._copied_text = copied_text
        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.setInterval(COPY_FEEDBACK_MS)
        self._reset_timer.timeout.connect(self._reset)
        self.clicked.connect(lambda: self._handle_copy(on_copy))

    def _handle_copy(self, on_copy):
        on_copy()
        self.setText(self._copied_text)
        self._set_copied(True)
        self._reset_timer.start()

    def _reset(self):
        self.setText(self._idle_text)
        self._set_copied(False)

    def _set_copied(self, copied: bool):
        if self.property("copied") != copied:
            self.setProperty("copied", copied)
            self.style().unpolish(self)
            self.style().polish(self)


class SoftGlassSwitch(QCheckBox):
    """Animated capsule toggle switch (QCheckBox subclass) matching HyperOS Soft Glass & Animate UI."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pos = 1.0 if self.isChecked() else 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(200)
        self._anim.setEasingCurve(ease_out_curve())
        self._anim.valueChanged.connect(self._on_pos)
        self.toggled.connect(self._animate_thumb)

    def setChecked(self, checked: bool):
        super().setChecked(checked)
        if self.signalsBlocked() or prefers_reduced_motion():
            self._anim.stop()
            self._pos = 1.0 if checked else 0.0
            self.update()

    def _on_pos(self, val):
        self._pos = float(val)
        self.update()

    def _animate_thumb(self, checked: bool):
        target = 1.0 if checked else 0.0
        if prefers_reduced_motion():
            self._anim.stop()
            self._pos = target
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(target)
        self._anim.start()

    def sizeHint(self):
        base = super().sizeHint()
        return QSize(max(base.width() + 26, 120), max(base.height(), 28))

    def paintEvent(self, event):
        p = current_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        tw, th = 40.0, 22.0
        y = (self.height() - th) / 2.0
        track = QRectF(1.0, y, tw, th)
        off_color = QColor(157, 179, 208, 70) if p.dark else QColor(70, 86, 110, 62)
        on_color = QColor(p.running)
        t = self._pos
        bg = QColor(
            int(off_color.red() + (on_color.red() - off_color.red()) * t),
            int(off_color.green() + (on_color.green() - off_color.green()) * t),
            int(off_color.blue() + (on_color.blue() - off_color.blue()) * t),
            int(off_color.alpha() + (255 - off_color.alpha()) * t),
        )
        painter.setPen(QPen(QColor(p.running), 1.6) if self.hasFocus() else Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(track, th / 2.0, th / 2.0)

        knob_d = th - 4.0
        kx = track.left() + 2.0 + t * (tw - knob_d - 4.0)
        knob = QRectF(kx, track.top() + 2.0, knob_d, knob_d)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(knob)

        text_rect = QRectF(tw + 12.0, 0.0, max(self.width() - tw - 14.0, 1.0), float(self.height()))
        painter.setPen(QColor(p.text_primary if self.isEnabled() else p.text_tertiary))
        painter.setFont(self.font())
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        painter.end()


class SoftGlassComboBox(QComboBox):
    """QComboBox with a clean drawn Soft Glass chevron matching Android MonitorChevron."""

    def paintEvent(self, event):
        super().paintEvent(event)
        p = current_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx = self.width() - 16.0
        cy = self.height() / 2.0
        path = QPainterPath(QPointF(cx - 4.0, cy - 2.0))
        path.lineTo(QPointF(cx, cy + 2.5))
        path.lineTo(QPointF(cx + 4.0, cy - 2.0))
        pen = QPen(QColor(p.text_secondary if self.isEnabled() else p.text_tertiary), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawPath(path)
        painter.end()
