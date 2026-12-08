"""Shared Soft Glass components: Card, ClickableTile, AnimatedStatusPill, SlidingNumber, Dialogs."""
from datetime import datetime
import math
import re

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from desktop_ui.collapsible import WordWrapLabel
from desktop_ui.controls import SoftGlassButton, _is_keyboard_focus, _round_pen
from desktop_ui.motion import AmbientCanvasWidget, prefers_reduced_motion
from desktop_ui.motion_engine import (
    SCALE_CHOICE, SPRING_BOUNCE, SPRING_DIALOG, SPRING_HIGHLIGHT, SPRING_NUMBER, SPRING_PRESS,
    TRANSITION_COLOR, TRANSITION_DISMISS, TRANSITION_FADE,
    LoopChannel, SpringChannel, TweenChannel, clamp01, lerp_color,
)
from desktop_ui.theme_palette import (
    RADIUS_CARD, RADIUS_ELEVATED, RADIUS_PILL, RADIUS_TILE, current_palette, parse_color,
)


def _tone_colors(tone: str) -> tuple[QColor, QColor]:
    p = current_palette()
    table = {
        "good": (p.ended_soft, p.ended), "running": (p.running_soft, p.running),
        "warn": (p.attention_soft, p.attention), "bad": (p.failed_soft, p.failed),
        "neutral": (p.stale_soft, p.stale),
    }
    bg, fg = table.get(tone, (p.stale_soft, p.stale))
    return QColor(bg), QColor(fg)

_parse_rgba = parse_color

class SoftGlassCard(QFrame):
    """QPainter glass card with top specular rim and soft edge shadow (zero QGraphicsEffect)."""

    def __init__(self, *, elevated: bool = False, accent: str | None = None, parent=None):
        super().__init__(parent)
        self._elevated = elevated
        self._accent = accent
        self.setProperty("elevated" if elevated else "card", True)
        self.setProperty("softGlassPainted", True)

    def set_elevated(self, elevated: bool, *, accent: str | None = None) -> None:
        if self._elevated != elevated or self._accent != accent:
            self._elevated, self._accent = elevated, accent
            self.setProperty("elevated", elevated)
            self.setProperty("card", not elevated)
            self.update()

    def paintEvent(self, event):
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rad = float(RADIUS_ELEVATED if self._elevated else RADIUS_CARD)
        r = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        # Lightweight 1px ambient bottom edge shade
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(_parse_rgba(p.glass_bottom_shade), 1.4))
        painter.drawRoundedRect(r.translated(0.0, 0.8), rad, rad)
        # Semi-transparent glass body
        fill = _parse_rgba(p.card_elevated if self._elevated else p.card_fill)
        border = _parse_rgba(p.card_border)
        if self._accent:
            ac = QColor(self._accent)
            border = QColor(ac.red(), ac.green(), ac.blue(), 110 if p.dark else 96)
        painter.setBrush(fill)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(r, rad, rad)
        # Top 1px specular rim
        rim = _parse_rgba(p.glass_top_rim)
        grad = QLinearGradient(r.left() + rad, r.top(), r.right() - rad, r.top())
        grad.setColorAt(0.0, QColor(rim.red(), rim.green(), rim.blue(), 0))
        grad.setColorAt(0.5, rim)
        grad.setColorAt(1.0, QColor(rim.red(), rim.green(), rim.blue(), 0))
        painter.setPen(QPen(grad, 1.0))
        painter.drawLine(QPointF(r.left() + rad * 0.7, r.top() + 0.9), QPointF(r.right() - rad * 0.7, r.top() + 0.9))
        if self._accent:
            ac = QColor(self._accent)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(ac.red(), ac.green(), ac.blue(), 190))
            painter.drawRoundedRect(QRectF(4.0, 14.0, 3.0, max(self.height() - 28.0, 12.0)), 1.5, 1.5)
        painter.end()


class _ClickableTile(QFrame):
    """Clickable Soft Glass tile with 0.985 press spring, hover border tint, chevron nudge, inset focus."""

    def __init__(self, on_click):
        super().__init__()
        self._on_click = on_click
        self._scale = 1.0
        self._hover_t = 0.0
        self._chevron_dx = 0.0
        self._keyboard_focus = False
        self.setProperty("clickable", True)
        self.setProperty("tile", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._scale_sp = SpringChannel(SPRING_PRESS, 1.0, on_change=self._on_scale, owner=self)
        self._hover_tw = TweenChannel(TRANSITION_COLOR, 0.0, on_change=self._on_hover, owner=self, keep_on_reduced=True)
        self._chev_sp = SpringChannel(SPRING_HIGHLIGHT, 0.0, on_change=self._on_chev, owner=self, pixel_space=True)

    def _on_scale(self, v: float): self._scale = v; self.update()
    def _on_hover(self, v: float): self._hover_t = clamp01(v); self.update()
    def _on_chev(self, v: float): self._chevron_dx = v; self.update()

    def enterEvent(self, event):
        self._hover_tw.animate_to(1.0); self._chev_sp.set_target(2.5); super().enterEvent(event)
    def leaveEvent(self, event):
        self._hover_tw.animate_to(0.0); self._chev_sp.set_target(0.0); self._scale_sp.set_target(1.0); super().leaveEvent(event)
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton: self._scale_sp.set_target(SCALE_CHOICE)
        super().mousePressEvent(event)
    def mouseReleaseEvent(self, event):
        self._scale_sp.set_target(1.0)
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._on_click(); event.accept(); return
        super().mouseReleaseEvent(event)
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.isAutoRepeat():
            self._scale_sp.set_target(SCALE_CHOICE); self._on_click(); event.accept(); return
        super().keyPressEvent(event)
    def keyReleaseEvent(self, event):
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.isAutoRepeat():
            self._scale_sp.set_target(1.0)
        super().keyReleaseEvent(event)
    def focusInEvent(self, event):
        self._keyboard_focus = _is_keyboard_focus(event.reason()); super().focusInEvent(event); self.update()
    def focusOutEvent(self, event):
        self._keyboard_focus = False; self._scale_sp.set_target(1.0); super().focusOutEvent(event); self.update()

    def paintEvent(self, event):
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = min(self._scale, 1.0)
        if abs(s - 1.0) >= 0.001:
            cx, cy = self.width() / 2.0, self.height() / 2.0
            painter.translate(cx, cy); painter.scale(s, s); painter.translate(-cx, -cy)
        bg = lerp_color(_parse_rgba(p.field_fill), _parse_rgba(p.control_hover), self._hover_t)
        border = lerp_color(_parse_rgba(p.divider_subtle), QColor(p.running), self._hover_t)
        r = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(r, float(RADIUS_TILE), float(RADIUS_TILE))
        # Drawn chevron in top-right corner moving +2.5px on hover
        cx = self.width() - 16.0 + self._chevron_dx
        cy = 18.0
        chev = QPainterPath(QPointF(cx - 2.2, cy - 3.6)); chev.lineTo(QPointF(cx + 1.8, cy)); chev.lineTo(QPointF(cx - 2.2, cy + 3.6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(_round_pen(lerp_color(QColor(p.text_tertiary), QColor(p.running), self._hover_t), 1.5))
        painter.drawPath(chev)
        if self.hasFocus() and self._keyboard_focus:
            painter.setPen(QPen(QColor(p.running), 1.6))
            painter.drawRoundedRect(r.adjusted(1.0, 1.0, -1.0, -1.0), float(RADIUS_TILE - 1), float(RADIUS_TILE - 1))
        painter.end()


_GLYPH_PREFIXES = ("● ", "○ ", "◌ ", "◐ ", "✓ ", "⚠ ", "↔ ")


class AnimatedStatusPill(QLabel):
    """QLabel-compatible pill with vector status dot, running breathing halo (A4), and smooth color lerp."""

    def __init__(self, text: str = "", tone: str = "neutral", parent=None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(False)
        self.setProperty("pill", True)
        self.setProperty("tone", tone)
        self._tone = tone
        self._from_bg, self._from_fg = _tone_colors(tone)
        self._to_bg, self._to_fg = self._from_bg, self._from_fg
        self._color_t = 1.0
        self._pulse_phase = 0.0
        self._color_tw = TweenChannel(TRANSITION_COLOR, 1.0, on_change=self._on_color, owner=self, keep_on_reduced=True)
        self._pulse_loop = LoopChannel(2200.0, on_phase=self._on_pulse, owner=self)
        self._sync_pulse()

    def _on_color(self, val: float): self._color_t = clamp01(val); self.update()
    def _on_pulse(self, ph: float): self._pulse_phase = ph; self.update()

    def _sync_pulse(self) -> None:
        if self._tone == "running" and not prefers_reduced_motion():
            self._pulse_loop.start()
        else:
            self._pulse_loop.stop()

    def set_status(self, text: str, tone: str) -> None:
        super().setText(text)
        if tone != self._tone:
            self._from_bg = lerp_color(self._from_bg, self._to_bg, self._color_t)
            self._from_fg = lerp_color(self._from_fg, self._to_fg, self._color_t)
            self._tone = tone
            self.setProperty("tone", tone)
            self._to_bg, self._to_fg = _tone_colors(tone)
            self._color_tw.set_value(0.0)
            self._color_tw.animate_to(1.0)
            self._sync_pulse()
        self.updateGeometry()
        self.update()

    def _split_display(self) -> tuple[str | None, str]:
        raw = self.text()
        for prefix in _GLYPH_PREFIXES:
            if raw.startswith(prefix):
                return prefix.strip(), raw[len(prefix):]
        return None, raw

    def _pill_font(self) -> QFont:
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.DemiBold)
        return f

    def sizeHint(self) -> QSize:
        glyph, clean = self._split_display()
        fm = QFontMetrics(self._pill_font())
        w = fm.horizontalAdvance(clean) + (38 if glyph else 24)
        return QSize(max(w, 52), max(fm.height() + 10, 26))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Re-resolve target colors on theme changes when idle
        if not self._color_tw.running:
            self._to_bg, self._to_fg = _tone_colors(self._tone)
            self._from_bg, self._from_fg = self._to_bg, self._to_fg
        bg = lerp_color(self._from_bg, self._to_bg, self._color_t)
        fg = lerp_color(self._from_fg, self._to_fg, self._color_t)
        rect = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, min(float(RADIUS_PILL), rect.height() / 2.0), min(float(RADIUS_PILL), rect.height() / 2.0))

        glyph, clean = self._split_display()
        left = 10.0
        if glyph:
            cx, cy = 13.5, self.height() / 2.0
            if self._tone == "running" and self._pulse_loop.running:
                halo_r = 3.5 + 3.2 * self._pulse_phase
                halo_a = max(0, min(255, int(round(115 * (1.0 - self._pulse_phase)))))
                painter.setBrush(QColor(fg.red(), fg.green(), fg.blue(), halo_a))
                painter.drawEllipse(QPointF(cx, cy), halo_r, halo_r)
            if glyph == "✓":
                painter.setPen(_round_pen(fg, 1.7))
                p = QPainterPath(QPointF(cx - 3.2, cy + 0.2)); p.lineTo(QPointF(cx - 0.8, cy + 2.6)); p.lineTo(QPointF(cx + 3.4, cy - 2.4))
                painter.drawPath(p)
            elif glyph == "⚠":
                painter.setPen(_round_pen(fg, 1.65))
                painter.drawLine(QPointF(cx, cy - 3.2), QPointF(cx, cy + 0.5))
                painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(fg)
                painter.drawEllipse(QPointF(cx, cy + 2.7), 1.0, 1.0)
            elif glyph in ("○", "◌"):
                painter.setBrush(Qt.BrushStyle.NoBrush); painter.setPen(QPen(fg, 1.5))
                painter.drawEllipse(QPointF(cx, cy), 3.1, 3.1)
            elif glyph == "◐":
                painter.setBrush(Qt.BrushStyle.NoBrush); painter.setPen(QPen(fg, 1.5))
                painter.drawEllipse(QPointF(cx, cy), 3.1, 3.1)
                painter.setBrush(fg); painter.setPen(Qt.PenStyle.NoPen)
                painter.drawPie(QRectF(cx - 3.1, cy - 3.1, 6.2, 6.2), 90 * 16, 180 * 16)
            else:
                painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(fg)
                painter.drawEllipse(QPointF(cx, cy), 3.3, 3.3)
            left = 22.0

        painter.setFont(self._pill_font()); painter.setPen(fg)
        painter.drawText(QRectF(left, 0.0, max(self.width() - left - 8.0, 1.0), float(self.height())),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, clean)
        painter.end()


class SlidingNumber(QWidget):
    """Tabular rolling integer counter (spring.number, instant on reduced motion A1)."""

    def __init__(self, initial: int | str = 0, *, suffix: str = "", point_size: int = 15, color_role: str = "primary", compact: bool = False, parent=None):
        super().__init__(parent)
        self._suffix, self._point_size, self._color_role, self._compact = suffix, point_size, color_role, compact
        self._raw_text = str(initial) + suffix
        self._numeric: int | None = initial if type(initial) is int else None
        self._display_val = float(initial) if type(initial) is int else 0.0
        self._spring = SpringChannel(SPRING_NUMBER, self._display_val, on_change=self._on_val, owner=self)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

    def _on_val(self, val: float): self._display_val = val; self.update()
    def text(self) -> str: return self._raw_text
    def setText(self, text: str) -> None:
        self._raw_text = text
        stripped = text.removesuffix(self._suffix).strip() if self._suffix else text.strip()
        if stripped.isdigit(): self.set_value(int(stripped))
        else: self._numeric = None; self._spring.stop(); self.updateGeometry(); self.update()
    def set_value(self, value: int, *, instant: bool = False) -> None:
        self._raw_text = f"{value}{self._suffix}"
        first, self._numeric = (self._numeric is None), value
        self._spring.set_target(float(value), instant=instant or first)
        self.updateGeometry(); self.update()
    def _font(self) -> QFont:
        f = QFont(self.font()); f.setPointSize(self._point_size); f.setWeight(QFont.Weight.DemiBold); return f
    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._font())
        pad = 4 if self._compact else 10
        min_w = fm.horizontalAdvance("0") + pad if self._compact else fm.horizontalAdvance("00") + pad
        return QSize(max(fm.horizontalAdvance(self._raw_text) + pad, min_w), max(fm.height() + 4, 22))

    def paintEvent(self, event):
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = {"running": p.running, "good": p.ended, "warn": p.attention, "bad": p.failed}.get(self._color_role, p.text_primary)
        painter.setFont(self._font()); painter.setPen(QColor(color))
        if self._numeric is None or prefers_reduced_motion() or not self._spring.running:
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._raw_text)
            painter.end(); return
        # Smooth vertical digit roll clipped to widget bounds
        lo = math.floor(self._display_val)
        frac = self._display_val - lo
        h = float(self.height())
        painter.setClipRect(self.rect())
        for val, y_off, alpha in ((lo, -frac * h, 1.0 - frac), (lo + 1, (1.0 - frac) * h, frac)):
            painter.save(); painter.setOpacity(clamp01(alpha))
            painter.drawText(QRectF(0.0, y_off, float(self.width()), h),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, f"{val}{self._suffix}")
            painter.restore()
        painter.end()


class CountBadge(QWidget):
    """Count pill bouncing 1.15->1.0 ONLY when count increases (interactions/count-badge.md)."""

    def __init__(self, value: int = 0, *, tone: str = "neutral", parent=None):
        super().__init__(parent)
        self._value, self._tone, self._scale = value, tone, 1.0
        self._bounce = SpringChannel(SPRING_BOUNCE, 1.0, on_change=self._on_scale, owner=self)
        self.setMinimumSize(30, 24)

    def _on_scale(self, v: float): self._scale = v; self.update()
    def value(self) -> int: return self._value
    def set_value(self, value: int, *, tone: str | None = None) -> None:
        increased, self._value = value > self._value, value
        if tone is not None: self._tone = tone
        if increased and not prefers_reduced_motion():
            self._bounce.set_value(1.15); self._bounce.set_target(1.0)
        self.update()

    def paintEvent(self, event):
        bg, fg = _tone_colors(self._tone)
        painter = QPainter(self); painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        sc = max(0.85, min(1.16, self._scale))
        painter.translate(cx, cy); painter.scale(sc, sc); painter.translate(-cx, -cy)
        r = QRectF(3.0, 3.0, self.width() - 6.0, self.height() - 6.0)
        painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(bg)
        painter.drawRoundedRect(r, r.height() / 2.0, r.height() / 2.0)
        f = QFont(self.font()); f.setPointSize(11); f.setWeight(QFont.Weight.DemiBold)
        painter.setFont(f); painter.setPen(fg)
        painter.drawText(r, Qt.AlignmentFlag.AlignCenter, str(self._value))
        painter.end()


class SoftGlassDisclosureHeader(SoftGlassButton):
    """Disclosure header button with smooth 180deg rotating vector chevron."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setProperty("drawer", True)
        self.setCheckable(True)
        self._angle = 0.0

    def chevron_angle(self) -> float:
        return self._angle

    def set_progress(self, progress: float) -> None:
        self._angle = 180.0 * clamp01(progress)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() - 18.0, self.height() / 2.0
        painter.translate(cx, cy); painter.rotate(self._angle)
        path = QPainterPath(QPointF(-4.0, -2.0)); path.lineTo(QPointF(0.0, 2.5)); path.lineTo(QPointF(4.0, -2.0))
        painter.setPen(_round_pen(QColor(p.text_secondary if self.isEnabled() else p.text_tertiary), 1.6))
        painter.drawPath(path)
        painter.end()


class SoftGlassModalDialog(QDialog):
    """Centered Soft Glass modal dialog with spring.dialog entrance and transition.dismiss exit."""

    def __init__(self, parent=None, *, title: str = "", animated_dismiss: bool = False):
        super().__init__(parent)
        if title: self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0)
        self.canvas = AmbientCanvasWidget(self); self.canvas.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        outer.addWidget(self.canvas)
        self._animated_dismiss, self._closing = animated_dismiss, False
        self._enter_op = TweenChannel(TRANSITION_FADE, 1.0, on_change=self._on_op, owner=self, keep_on_reduced=True)
        self._enter_sp = SpringChannel(SPRING_DIALOG, 1.0, on_change=lambda _: None, owner=self)

    def _on_op(self, v: float):
        self._opacity = clamp01(v)
        if QGuiApplication.platformName().lower() != "offscreen":
            try: self.setWindowOpacity(max(0.05, self._opacity))
            except RuntimeError: pass

    def showEvent(self, event):
        super().showEvent(event)
        self._enter_op.set_value(0.2); self._enter_op.animate_to(1.0, spec=TRANSITION_FADE)
        if not prefers_reduced_motion(): self._enter_sp.set_value(0.92); self._enter_sp.set_target(1.0)

    def done(self, result: int):
        if self._animated_dismiss and not self._closing and not prefers_reduced_motion() and self.isVisible():
            self._closing = True
            self._enter_op = TweenChannel(TRANSITION_DISMISS, 1.0, on_change=self._on_op,
                                          on_finished=lambda: super(SoftGlassModalDialog, self).done(result), owner=self)
            self._enter_op.animate_to(0.0, spec=TRANSITION_DISMISS)
            return
        super().done(result)


class SoftGlassConfirmDialog(SoftGlassModalDialog):
    """Soft Glass confirmation dialog replacing native QMessageBox."""

    def __init__(self, parent, title: str, message: str, *, confirm_text: str = "确认", danger: bool = True):
        super().__init__(parent, title=title, animated_dismiss=True)
        self.setMinimumWidth(380)
        box = QVBoxLayout(self.canvas); box.setContentsMargins(20, 18, 20, 18); box.setSpacing(12)
        box.addWidget(label(title, style="section")); box.addWidget(label(message, style="muted"))
        row = QHBoxLayout(); row.setSpacing(8); row.addStretch()
        self.cancel_button = SoftGlassButton("取消"); self.cancel_button.setDefault(True); self.cancel_button.clicked.connect(self.reject)
        self.confirm_button = SoftGlassButton(confirm_text, danger=danger, primary=not danger); self.confirm_button.clicked.connect(self.accept)
        row.addWidget(self.cancel_button); row.addWidget(self.confirm_button); box.addLayout(row)
        self.cancel_button.setFocus()


def label(text="", *, style=None, mono=False):
    if style == "pill": return AnimatedStatusPill(text, "neutral")
    wrap = style not in ("chip", "brand")
    widget = WordWrapLabel(text) if wrap else QLabel(text)
    if not wrap: widget.setTextFormat(Qt.TextFormat.PlainText); widget.setWordWrap(False)
    if style: widget.setProperty(style, True)
    if mono: widget.setProperty("mono", True)
    return widget

def button(text, callback, *, primary=False, danger=False):
    widget = SoftGlassButton(text, primary=primary, danger=danger); widget.clicked.connect(callback); return widget

def set_pill(widget, text, tone):
    if isinstance(widget, AnimatedStatusPill): widget.set_status(text, tone); return
    widget.setText(text)
    if widget.property("tone") != tone:
        widget.setProperty("tone", tone); widget.style().unpolish(widget); widget.style().polish(widget)

def card(*, elevated=False, spacing=10, margins=(18, 16, 18, 16), accent: str | None = None):
    frame = SoftGlassCard(elevated=elevated, accent=accent)
    layout = QVBoxLayout(frame); layout.setContentsMargins(*margins); layout.setSpacing(spacing)
    return frame, layout

def meta_tile(caption: str, value_widget: QWidget, *, on_click=None):
    frame = _ClickableTile(on_click) if on_click is not None else QFrame()
    frame.setProperty("tile", True)
    if on_click is not None: frame.setAccessibleName(caption)
    layout = QVBoxLayout(frame); layout.setContentsMargins(14, 11, 14, 11); layout.setSpacing(4)
    head = QHBoxLayout(); head.setSpacing(4); head.addWidget(label(caption, style="caption"), stretch=1)
    if on_click is not None: head.addSpacing(14)
    layout.addLayout(head); layout.addWidget(value_widget); return frame

def section_header(title: str, chip_text: str | None = None):
    row = QHBoxLayout(); row.setContentsMargins(2, 4, 2, 0); row.setSpacing(8)
    row.addWidget(label(title, style="section"), stretch=1)
    if chip_text: row.addWidget(label(chip_text, style="chip"))
    return row

def page(title, description, *, chip_text: str | None = None):
    widget = QWidget(); layout = QVBoxLayout(widget); layout.setContentsMargins(18, 14, 18, 22); layout.setSpacing(14)
    header = QHBoxLayout(); header.setSpacing(8); header.addWidget(label(title, style="heading"), stretch=1)
    if chip_text: header.addWidget(label(chip_text, style="chip"))
    layout.addLayout(header)
    if description: layout.addWidget(label(description, style="muted"))
    return widget, layout

def time_label(value):
    if isinstance(value, str):
        try: return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%m-%d %H:%M")
        except ValueError: pass
    if type(value) in {float, int}:
        try: return datetime.fromtimestamp(value).strftime("%m-%d %H:%M")
        except (ValueError, OverflowError, OSError): pass
    return "暂无记录"

def diagnostic_text(value):
    text = re.sub(r"(?i)agentmonitor://\S+", "[配对串已隐藏]", str(value)[:4000])
    return re.sub(r"(?i)(?:amc_|amc1-|amv_|bearer\s+)\S+", "[凭据已隐藏]", text)
