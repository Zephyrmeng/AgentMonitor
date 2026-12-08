"""Soft Glass interactive controls aligned with Animate UI recipes (springs, swap, stretch, chevron)."""
import math

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QAccessible, QAccessibleValueChangeEvent, QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QCheckBox, QComboBox, QPushButton, QSizePolicy, QStyle, QStyleOptionButton

from desktop_ui.motion import COPY_FEEDBACK_MS, prefers_reduced_motion
from desktop_ui.motion_engine import (
    SCALE_CHOICE, SCALE_ICON, SCALE_PRESS, SPRING_CHECK_POP, SPRING_PRESS, SPRING_THUMB,
    TRANSITION_COLOR, TRANSITION_MENU, TRANSITION_SPIN, TRANSITION_SWAP,
    LoopChannel, SpringChannel, TweenChannel, clamp01, lerp_color,
)
from desktop_ui.theme import current_palette
from desktop_ui.theme_palette import parse_color


def _is_keyboard_focus(reason) -> bool:
    return reason in (
        Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason,
    )


def _round_pen(color: QColor, width: float) -> QPen:
    return QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


class SoftGlassButton(QPushButton):
    """QPushButton with spring.press (0.97), keyboard-only inset focus ring, zero hover scale."""

    def __init__(self, text: str = "", parent=None, *, primary: bool = False, danger: bool = False):
        super().__init__(text, parent)
        self.setProperty("primary", primary)
        self.setProperty("danger", danger)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scale = 1.0
        self._keyboard_focus = False
        self._scale_spring = SpringChannel(SPRING_PRESS, 1.0, on_change=self._on_scale, owner=self)
        self.pressed.connect(lambda: self._animate_scale(SCALE_PRESS))
        self.released.connect(lambda: self._animate_scale(1.0))

    def _on_scale(self, val: float) -> None:
        self._scale = float(val)
        self.update()

    def _animate_scale(self, target: float) -> None:
        if prefers_reduced_motion() or not self.isEnabled():
            self._scale_spring.set_value(1.0)
            return
        self._scale_spring.set_target(target)

    def _is_press_key(self, key) -> bool:
        if key == Qt.Key.Key_Space:
            return True
        return key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (self.isDefault() or self.autoDefault())

    def keyPressEvent(self, event):
        if self._is_press_key(event.key()) and not event.isAutoRepeat():
            self._animate_scale(SCALE_PRESS)
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if self._is_press_key(event.key()) and not event.isAutoRepeat():
            self._animate_scale(1.0)
        super().keyReleaseEvent(event)

    def focusInEvent(self, event):
        self._keyboard_focus = _is_keyboard_focus(event.reason())
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):
        self._keyboard_focus = False
        if self._scale < 0.999 or self._scale_spring.target < 0.999:
            self._animate_scale(1.0)
        super().focusOutEvent(event)
        self.update()

    def changeEvent(self, event):
        if event.type() == QEvent.Type.EnabledChange and not self.isEnabled():
            self._scale_spring.set_value(1.0)
        super().changeEvent(event)

    def _paint_focus_ring(self, painter: QPainter) -> None:
        if self.hasFocus() and self._keyboard_focus:
            r = QRectF(1.25, 1.25, self.width() - 2.5, self.height() - 2.5)
            rad = min(15.0, r.height() / 2.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(current_palette().running), 1.6))
            painter.drawRoundedRect(r, rad, rad)

    def paintEvent(self, event):
        s = min(self._scale, 1.0)
        if abs(s - 1.0) < 0.001 and not (self.hasFocus() and self._keyboard_focus):
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if abs(s - 1.0) >= 0.001:
            cx, cy = self.width() / 2.0, self.height() / 2.0
            painter.translate(cx, cy)
            painter.scale(s, s)
            painter.translate(-cx, -cy)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self)
        self._paint_focus_ring(painter)
        painter.end()


class StatusButton(SoftGlassButton):
    """Button with loading spinner (A4 paused off-screen / reduced pulse) and success check pop."""

    def __init__(self, text: str = "", parent=None, *, primary: bool = False, danger: bool = False):
        super().__init__(text, parent, primary=primary, danger=danger)
        self._idle_text = text
        self._status = "idle"
        self._spin_phase = 0.0
        self._check_scale = 1.0
        self._loop = LoopChannel(900.0, on_phase=self._on_phase, owner=self, allow_reduced=True)
        self._check_sp = SpringChannel(SPRING_CHECK_POP, 1.0, on_change=self._on_check, owner=self)
        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.setInterval(1500)
        self._reset_timer.timeout.connect(lambda: self.set_status("idle"))

    @property
    def status(self) -> str:
        return self._status

    def setText(self, text: str):
        if self._status == "idle":
            self._idle_text = text
        super().setText(text)

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        if self._status in ("loading", "success"):
            return QSize(max(base.width(), self.fontMetrics().horizontalAdvance(self.text()) + 46), base.height())
        return base

    def set_status(self, status: str, label_text: str | None = None) -> None:
        self._status = status
        self._reset_timer.stop()
        if status == "loading":
            if label_text is not None:
                super().setText(label_text)
            self.setStyleSheet("padding-left: 28px; padding-right: 14px;")
            self._loop.start()
        elif status == "success":
            self._loop.stop()
            if label_text is not None:
                super().setText(label_text)
            self.setStyleSheet("padding-left: 28px; padding-right: 14px;")
            self._check_sp.set_value(SCALE_ICON if not prefers_reduced_motion() else 1.0)
            self._check_sp.set_target(1.0)
            self._reset_timer.start()
        else:
            self._loop.stop()
            self.setStyleSheet("")
            super().setText(label_text if label_text is not None else self._idle_text)
        self.updateGeometry()
        self.update()

    def _on_phase(self, phase: float) -> None: self._spin_phase = phase; self.update()
    def _on_check(self, val: float) -> None: self._check_scale = val; self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._status not in ("loading", "success"): return
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fg = QColor(
            p.on_primary if (self.property("primary") and self.isEnabled())
            else (p.ended if self._status == "success" else (p.text_secondary if self.property("subtleStop") else p.running))
        )
        cx, cy = 16.0, self.height() / 2.0
        if self._status == "loading":
            if prefers_reduced_motion():
                a = 110 + int(130 * (0.5 + 0.5 * math.sin(self._spin_phase * math.tau)))
                painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(QColor(fg.red(), fg.green(), fg.blue(), a))
                painter.drawEllipse(QPointF(cx, cy), 4.0, 4.0)
            else:
                painter.setPen(_round_pen(fg, 1.9))
                painter.drawArc(QRectF(cx - 5.5, cy - 5.5, 11.0, 11.0), int(-self._spin_phase * 360 * 16), 240 * 16)
        else:
            painter.translate(cx, cy); sc = max(0.5, min(1.16, self._check_scale)); painter.scale(sc, sc)
            painter.setPen(_round_pen(fg, 2.0))
            chk = QPainterPath(QPointF(-4.2, 0.2)); chk.lineTo(QPointF(-1.1, 3.3)); chk.lineTo(QPointF(4.6, -3.2))
            painter.drawPath(chk)
        painter.end()


class RefreshSpinButton(SoftGlassButton):
    """Compact refresh button whose dual-arc vector icon rotates 360deg on click."""

    def __init__(self, text: str = "刷新", parent=None):
        super().__init__(text, parent)
        self._angle = 0.0
        self._spin_tw = TweenChannel(TRANSITION_SPIN, 0.0, on_change=self._on_angle, owner=self)
        self.setStyleSheet("padding-left: 28px; padding-right: 14px;")
        self.clicked.connect(self.spin_once)

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        return QSize(max(base.width(), self.fontMetrics().horizontalAdvance(self.text()) + 46), base.height())

    def spin_once(self) -> None:
        if prefers_reduced_motion():
            return
        self._spin_tw.set_value(0.0)
        self._spin_tw.animate_to(360.0, spec=TRANSITION_SPIN)

    def _on_angle(self, deg: float) -> None:
        self._angle = deg % 360.0
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fg = QColor(p.running if self.isEnabled() else p.text_tertiary)
        cx, cy = 15.0, self.height() / 2.0
        painter.translate(cx, cy)
        painter.rotate(self._angle)
        painter.setPen(_round_pen(fg, 1.6))
        painter.drawArc(QRectF(-5.0, -5.0, 10.0, 10.0), 35 * 16, 280 * 16)
        arrow = QPainterPath(QPointF(3.2, -4.6))
        arrow.lineTo(QPointF(5.2, -2.0))
        arrow.lineTo(QPointF(2.1, -1.8))
        painter.drawPath(arrow)
        painter.end()


class AnimatedCopyButton(SoftGlassButton):
    """Fixed-width copy button with scale.icon (0.5) Copy<->Check swap & color transition (recipes/swap.md)."""

    def __init__(self, idle_text: str, copied_text: str, on_copy, parent=None):
        super().__init__(idle_text, parent, primary=False)
        self._idle_text = idle_text
        self._copied_text = copied_text
        self._copied = False
        self._swap_t = 0.0
        self._color_t = 0.0
        self._check_pop = 1.0
        self._swap_tw = TweenChannel(TRANSITION_SWAP, 0.0, on_change=self._on_swap, owner=self, keep_on_reduced=True)
        self._color_tw = TweenChannel(TRANSITION_COLOR, 0.0, on_change=self._on_color, owner=self, keep_on_reduced=True)
        self._pop_sp = SpringChannel(SPRING_CHECK_POP, 1.0, on_change=self._on_pop, owner=self)
        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.setInterval(COPY_FEEDBACK_MS)
        self._reset_timer.timeout.connect(self._reset)
        self.clicked.connect(lambda: self._handle_copy(on_copy))
        self._lock_width()

    def set_idle_text(self, text: str) -> None:
        if text != self._idle_text:
            self._idle_text = text
            self._lock_width()
            if not self._copied:
                self.setText(text)
            self.update()

    def _lock_width(self) -> None:
        fm = self.fontMetrics()
        clean_copied = self._copied_text.lstrip("✓ ").strip()
        w = max(fm.horizontalAdvance(self._idle_text), fm.horizontalAdvance(clean_copied)) + 56
        self.setMinimumWidth(w)

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        return QSize(max(base.width(), self.minimumWidth()), max(base.height(), 34))

    def _handle_copy(self, on_copy) -> None:
        on_copy()
        self._copied = True
        self.setText(self._copied_text)
        self.setProperty("copied", True)
        self._swap_tw.animate_to(1.0)
        self._color_tw.animate_to(1.0)
        if not prefers_reduced_motion():
            self._pop_sp.set_value(SCALE_ICON)
            self._pop_sp.set_target(1.0)
        if QAccessible.isActive():
            QAccessible.updateAccessibility(QAccessibleValueChangeEvent(self, self._copied_text))
        self._reset_timer.start()

    def _reset(self) -> None:
        self._copied = False
        self.setText(self._idle_text)
        self.setProperty("copied", False)
        self._swap_tw.animate_to(0.0)
        self._color_tw.animate_to(0.0)

    def _on_swap(self, val: float) -> None: self._swap_t = clamp01(val); self.update()
    def _on_color(self, val: float) -> None: self._color_t = clamp01(val); self.update()
    def _on_pop(self, val: float) -> None: self._check_pop = val; self.update()

    def paintEvent(self, event):
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = min(self._scale, 1.0)
        if abs(s - 1.0) >= 0.001:
            cx, cy = self.width() / 2.0, self.height() / 2.0
            painter.translate(cx, cy); painter.scale(s, s); painter.translate(-cx, -cy)

        idle_bg = QColor(241, 245, 252, 22) if p.dark else QColor(18, 28, 45, 16)
        if self.underMouse() and not self._copied:
            idle_bg = QColor(110, 168, 255, 36) if p.dark else QColor(20, 85, 200, 26)
        bg = lerp_color(idle_bg, QColor(p.ended_soft), self._color_t)
        fg = lerp_color(QColor(p.running), QColor(p.ended), self._color_t)
        border = lerp_color(parse_color(p.divider_subtle), QColor(0, 0, 0, 0), self._color_t)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(rect, rect.height() / 2.0, rect.height() / 2.0)

        clean_copied = self._copied_text.lstrip("✓ ").strip()
        fm = painter.fontMetrics()
        cur_w = fm.horizontalAdvance(clean_copied if self._copied else self._idle_text)
        total_w = 18.0 + cur_w
        ix = (self.width() - total_w) / 2.0 + 7.0
        iy = self.height() / 2.0
        reduced = prefers_reduced_motion()

        # Copy sheets icon (fading out 1->0, scale 1->0.5)
        if self._swap_t < 0.99:
            painter.save()
            painter.setOpacity(1.0 - self._swap_t)
            sc = 1.0 if reduced else (1.0 - (1.0 - SCALE_ICON) * self._swap_t)
            painter.translate(ix, iy); painter.scale(sc, sc)
            painter.setBrush(Qt.BrushStyle.NoBrush); painter.setPen(_round_pen(fg, 1.45))
            painter.drawRoundedRect(QRectF(-2.0, -4.8, 6.2, 7.6), 1.4, 1.4)
            painter.drawRoundedRect(QRectF(-4.6, -2.4, 6.2, 7.6), 1.4, 1.4)
            painter.restore()
        # Check icon (fading in 0->1, scale 0.5->1 with spring.checkPop)
        if self._swap_t > 0.01:
            painter.save()
            painter.setOpacity(self._swap_t)
            sc = 1.0 if reduced else max(SCALE_ICON, min(1.14, self._check_pop))
            painter.translate(ix, iy); painter.scale(sc, sc)
            painter.setPen(_round_pen(fg, 1.9))
            chk = QPainterPath(QPointF(-4.2, 0.2)); chk.lineTo(QPointF(-1.1, 3.2)); chk.lineTo(QPointF(4.4, -3.1))
            painter.drawPath(chk)
            painter.restore()

        # Labels crossfade in place (B9: text never scales)
        text_x = ix + 12.0
        text_rect = QRectF(text_x, 0.0, max(self.width() - text_x - 8.0, 1.0), float(self.height()))
        painter.setFont(self.font())
        if self._swap_t < 0.99:
            painter.save(); painter.setOpacity(1.0 - self._swap_t); painter.setPen(fg)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._idle_text)
            painter.restore()
        if self._swap_t > 0.01:
            painter.save(); painter.setOpacity(self._swap_t); painter.setPen(fg)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, clean_copied)
            painter.restore()
        self._paint_focus_ring(painter)
        painter.end()


class SoftGlassSwitch(QCheckBox):
    """Toggle switch with spring.thumb, x19/16 press stretch (recipes/press.md), clamped RGBA."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(28)
        init = 1.0 if self.isChecked() else 0.0
        self._pos, self._stretch, self._color_t = init, 0.0, init
        self._keyboard_focus = False
        self._pos_spring = SpringChannel(SPRING_THUMB, init, on_change=self._on_pos, owner=self)
        self._stretch_spring = SpringChannel(SPRING_PRESS, 0.0, on_change=self._on_stretch, owner=self)
        self._color_tween = TweenChannel(TRANSITION_COLOR, init, on_change=self._on_color, owner=self, keep_on_reduced=True)
        self.toggled.connect(self._animate_thumb)
        self.pressed.connect(lambda: self._stretch_spring.set_target(1.0))
        self.released.connect(lambda: self._stretch_spring.set_target(0.0))

    def setChecked(self, checked: bool):
        super().setChecked(checked)
        if self.signalsBlocked() or prefers_reduced_motion():
            target = 1.0 if checked else 0.0
            self._pos_spring.set_value(target)
            self._color_tween.set_value(target)

    def _on_pos(self, val: float) -> None: self._pos = float(val); self.update()
    def _on_stretch(self, val: float) -> None: self._stretch = clamp01(val); self.update()
    def _on_color(self, val: float) -> None: self._color_t = clamp01(val); self.update()
    def _animate_thumb(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        self._pos_spring.set_target(target); self._color_tween.animate_to(target)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat(): self._stretch_spring.set_target(1.0)
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat(): self._stretch_spring.set_target(0.0)
        super().keyReleaseEvent(event)

    def focusInEvent(self, event):
        self._keyboard_focus = _is_keyboard_focus(event.reason()); super().focusInEvent(event); self.update()

    def focusOutEvent(self, event):
        self._keyboard_focus = False; self._stretch_spring.set_target(0.0); super().focusOutEvent(event); self.update()

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(max(fm.horizontalAdvance(self.text()) + 58, 112), max(fm.height() + 8, 28))

    def minimumSizeHint(self) -> QSize:
        return QSize(112, max(self.fontMetrics().height() + 8, 28))

    def hitButton(self, pos: QPoint) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, event):
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        tw, th = 42.0, 24.0
        y = (self.height() - th) / 2.0
        track = QRectF(2.0, y, tw, th)
        off_col = QColor(157, 179, 208, 72) if p.dark else QColor(70, 86, 110, 62)
        bg = lerp_color(off_col, QColor(p.running), self._color_t)
        if not self.isEnabled():
            bg.setAlpha(max(40, int(bg.alpha() * 0.72)))
        if self.hasFocus() and self._keyboard_focus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(p.running), 1.6))
            painter.drawRoundedRect(track.adjusted(-2.0, -2.0, 2.0, 2.0), (th + 4.0) / 2.0, (th + 4.0) / 2.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(track, th / 2.0, th / 2.0)

        knob_d = th - 4.0
        knob_w = knob_d * (1.0 + (3.0 / 16.0) * self._stretch)
        travel = tw - knob_d - 4.0
        # Allow subtle ~1px spring cushion inside track while keeping thumb visually anchored
        pos_clamped = max(-0.04, min(1.04, self._pos))
        base_x = track.left() + 2.0 + pos_clamped * travel
        extra = knob_w - knob_d
        kx = base_x - extra * clamp01(self._pos)
        kx = max(track.left() + 1.5, min(track.right() - knob_w - 1.5, kx))
        knob = QRectF(kx, track.top() + 2.0, knob_w, knob_d)
        painter.setBrush(QColor(0, 0, 0, 32))
        painter.drawRoundedRect(knob.translated(0.0, 0.8), knob_d / 2.0, knob_d / 2.0)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawRoundedRect(knob, knob_d / 2.0, knob_d / 2.0)

        text_rect = QRectF(tw + 11.0, 0.0, max(self.width() - tw - 13.0, 1.0), float(self.height()))
        painter.setPen(QColor(p.text_primary if self.isEnabled() else p.text_tertiary))
        painter.setFont(self.font())
        drawn = painter.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, int(text_rect.width()))
        tip = self.text() if drawn != self.text() else ""
        if self.toolTip() != tip:
            self.setToolTip(tip)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, drawn)
        painter.end()


class SoftGlassComboBox(QComboBox):
    """QComboBox with 180deg animated chevron (transition.menu) and subtle 0.985 press feedback."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._chevron_angle = 0.0
        self._scale = 1.0
        self._chev_tw = TweenChannel(TRANSITION_MENU, 0.0, on_change=self._on_chev, owner=self)
        self._scale_sp = SpringChannel(SPRING_PRESS, 1.0, on_change=self._on_scale, owner=self)

    @property
    def chevron_angle(self) -> float: return self._chevron_angle
    def _on_chev(self, deg: float) -> None: self._chevron_angle = deg; self.update()
    def _on_scale(self, val: float) -> None: self._scale = val; self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled(): self._scale_sp.set_target(SCALE_CHOICE)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event): self._scale_sp.set_target(1.0); super().mouseReleaseEvent(event)
    def focusOutEvent(self, event): self._scale_sp.set_target(1.0); super().focusOutEvent(event)
    def showPopup(self): self._scale_sp.set_target(1.0); self._chev_tw.animate_to(180.0); super().showPopup()
    def hidePopup(self): self._chev_tw.animate_to(0.0); super().hidePopup()

    def paintEvent(self, event):
        super().paintEvent(event)
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() - 16.0, self.height() / 2.0
        painter.translate(cx, cy)
        painter.rotate(self._chevron_angle)
        path = QPainterPath(QPointF(-4.0, -2.0))
        path.lineTo(QPointF(0.0, 2.5))
        path.lineTo(QPointF(4.0, -2.0))
        painter.setPen(_round_pen(QColor(p.text_secondary if self.isEnabled() else p.text_tertiary), 1.6))
        painter.drawPath(path)
        painter.end()
