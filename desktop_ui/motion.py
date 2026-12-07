"""Animate UI containers: AmbientCanvas, SlidingCapsuleNav, SoftGlassTabView, Collapsible, Banner, Toast."""
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from desktop_ui.collapsible import AnimatedBanner, AnimatedCollapsible, _DisclosureVeil
from desktop_ui.motion_engine import (
    COPY_FEEDBACK_MS, DURATION_DISCLOSURE_MS, DURATION_PANEL_IN_MS, DURATION_PRESS_MS,
    DURATION_SELECTION_MS, DURATION_SWAP_MS, EASE_ENTER, EASE_LEAVE, EASE_OUT,
    SCALE_CHOICE, SCALE_PRESS, SCALE_TOAST, SHIFT_TABS,
    SPRING_HIGHLIGHT, SPRING_PRESS, SPRING_SELECTION, SPRING_TOAST,
    TRANSITION_COLOR, TRANSITION_DISMISS, TRANSITION_FADE,
    TRANSITION_PANEL_IN, TRANSITION_PANEL_OUT,
    SpringChannel, TweenChannel, TweenSpec, clamp01, ease_out_curve, ease_soft_curve, lerp_color, motion_config,
)
from desktop_ui.theme import current_palette
from desktop_ui.theme_palette import parse_color

__all__ = [
    "AmbientCanvasWidget", "AnimatedBanner", "AnimatedCollapsible", "COPY_FEEDBACK_MS",
    "DURATION_DISCLOSURE_MS", "DURATION_PANEL_IN_MS", "DURATION_PRESS_MS", "DURATION_SELECTION_MS",
    "DURATION_SWAP_MS", "SCALE_CHOICE", "SCALE_PRESS", "SHIFT_TABS", "SlidingCapsuleNav",
    "SoftGlassTabView", "ToastHost", "ease_out_curve", "ease_soft_curve", "prefers_reduced_motion",
]


def prefers_reduced_motion() -> bool:
    return motion_config().prefers_reduced_motion(app_getter=QApplication.instance)


class AmbientCanvasWidget(QWidget):
    def paintEvent(self, event):
        painter, p, rect = QPainter(self), current_palette(), self.rect()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(rect, QColor(p.canvas_base))
        md = max(rect.width(), rect.height(), 1)
        for pt, rad, rgba in (
            (QPointF(rect.width() * 0.08, rect.height() * 0.18), md * 0.72, p.glow_primary),
            (QPointF(rect.width() * 1.0, rect.height() * 0.66), md * 0.57, p.glow_warm),
        ):
            g = QRadialGradient(pt, rad)
            g.setColorAt(0.0, QColor(*rgba))
            g.setColorAt(1.0, QColor(rgba[0], rgba[1], rgba[2], 0))
            painter.fillRect(rect, g)
        painter.end()


class SlidingCapsuleNav(QWidget):
    """Dual-layer gliding capsule nav: spring.highlight hover + spring.selection active + spring.press."""

    currentChanged = Signal(int)

    def __init__(self, parent=None, *, compact: bool = False):
        super().__init__(parent)
        self._compact, self._labels, self._badges = compact, [], {}
        self._current, self._hovered, self._pressed = 0, -1, -1
        self._keyboard_focus = self._initialized = False
        upd = lambda _: self.update()
        self._active_x = SpringChannel(SPRING_SELECTION, 0.0, on_change=upd, owner=self, pixel_space=True)
        self._active_w = SpringChannel(SPRING_SELECTION, 0.0, on_change=upd, owner=self, pixel_space=True)
        self._hover_x = SpringChannel(SPRING_HIGHLIGHT, 0.0, on_change=upd, owner=self, pixel_space=True)
        self._hover_w = SpringChannel(SPRING_HIGHLIGHT, 0.0, on_change=upd, owner=self, pixel_space=True)
        self._hover_alpha = TweenChannel(TRANSITION_COLOR, 0.0, on_change=upd, owner=self, keep_on_reduced=True)
        self._press_springs: list[SpringChannel] = []
        self._text_weights: list[TweenChannel] = []
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setMouseTracking(True)
        self.setMinimumHeight(34 if compact else 42)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def add_item(self, title: str):
        idx = len(self._labels)
        self._labels.append(title)
        upd = lambda _: self.update()
        self._press_springs.append(SpringChannel(SPRING_PRESS, 1.0, on_change=upd, owner=self))
        self._text_weights.append(TweenChannel(TRANSITION_COLOR, 1.0 if idx == 0 else 0.0, on_change=upd, owner=self, keep_on_reduced=True))
        self._sync_indicator(animate=False)
        self.update()

    def set_item_text(self, index: int, title: str) -> None:
        if 0 <= index < len(self._labels) and self._labels[index] != title:
            self._labels[index] = title
            self.update()

    def set_badge(self, index: int, count: int, tone: str = "warn") -> None:
        if count <= 0:
            if self._badges.pop(index, None) is not None:
                self.update()
        elif self._badges.get(index) != (count, tone):
            self._badges[index] = (count, tone)
            self.update()

    def item_text(self, index: int) -> str: return self._labels[index]
    def count(self) -> int: return len(self._labels)
    def current_index(self) -> int: return self._current

    def set_current_index(self, index: int):
        if not (0 <= index < len(self._labels)) or index == self._current:
            return
        self._current = index
        self._sync_indicator(animate=True)
        for i, ch in enumerate(self._text_weights):
            ch.animate_to(1.0 if i == index else 0.0)
        if self._hovered == index:
            self._hover_alpha.animate_to(0.0)
        self.update()
        self.currentChanged.emit(index)

    def _slot_rect(self, index: int) -> QRectF:
        count, (inset, gap) = max(len(self._labels), 1), ((3.0, 2.0) if self._compact else (4.0, 3.0))
        slot_w = max(self.width() - 2 * inset - gap * (count - 1), 1.0) / count
        return QRectF(inset + index * (slot_w + gap), inset, slot_w, max(self.height() - 2 * inset, 1.0))

    def _sync_indicator(self, animate: bool):
        if not self._labels or self.width() <= 0 or self.height() <= 0:
            return
        target = self._slot_rect(self._current)
        instant = not animate or not self._initialized or prefers_reduced_motion()
        self._initialized = True
        self._active_x.set_target(target.x(), instant=instant)
        self._active_w.set_target(target.width(), instant=instant)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_indicator(animate=False)
        if 0 <= self._hovered < len(self._labels):
            hr = self._slot_rect(self._hovered)
            self._hover_x.set_value(hr.x())
            self._hover_w.set_value(hr.width())

    def _index_at(self, pos: QPointF) -> int:
        return next((i for i in range(len(self._labels)) if self._slot_rect(i).contains(pos)), -1)

    def _release_press(self):
        if 0 <= self._pressed < len(self._press_springs):
            self._press_springs[self._pressed].set_target(1.0)
        self._pressed = -1

    def mouseMoveEvent(self, event):
        idx = self._index_at(event.position())
        if idx == self._hovered: return
        prev, self._hovered = self._hovered, idx
        self.setCursor(Qt.CursorShape.PointingHandCursor if idx >= 0 else Qt.CursorShape.ArrowCursor)
        if idx >= 0 and idx != self._current:
            hr, jump = self._slot_rect(idx), (prev < 0 or self._hover_alpha.value < 0.05)
            self._hover_x.set_target(hr.x(), instant=jump); self._hover_w.set_target(hr.width(), instant=jump)
            self._hover_alpha.animate_to(1.0)
        else:
            self._hover_alpha.animate_to(0.0)
        self.update()

    def leaveEvent(self, event):
        self._hovered = -1; self._hover_alpha.animate_to(0.0); self._release_press(); self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at(event.position())
            if idx >= 0:
                self._pressed = idx; self._press_springs[idx].set_target(SCALE_PRESS); self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at(event.position()); self._release_press()
            if idx >= 0: self.set_current_index(idx)
            self.update()

    def focusInEvent(self, event):
        self._keyboard_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason,
        )
        super().focusInEvent(event); self.update()

    def focusOutEvent(self, event):
        self._keyboard_focus = False; self._release_press(); super().focusOutEvent(event); self.update()

    def keyPressEvent(self, event):
        if self._labels:
            mapping = {Qt.Key.Key_Left: (self._current - 1) % len(self._labels),
                       Qt.Key.Key_Right: (self._current + 1) % len(self._labels),
                       Qt.Key.Key_Home: 0, Qt.Key.Key_End: len(self._labels) - 1}
            if event.key() in mapping:
                t = mapping[event.key()]
                self._press_springs[t].set_value(SCALE_PRESS); self._press_springs[t].set_target(1.0)
                self.set_current_index(t); return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        if not self._labels:
            return
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        show_focus = self.hasFocus() and self._keyboard_focus
        painter.setBrush(QColor(241, 245, 252, 20) if p.dark else QColor(18, 28, 45, 17))
        border_col = QColor(p.running) if show_focus else (QColor(157, 179, 208, 60) if p.dark else QColor(167, 185, 208, 86))
        painter.setPen(QPen(border_col, 1.8 if show_focus else 1.0))
        painter.drawRoundedRect(outer, outer.height() / 2.0, outer.height() / 2.0)
        if not self._initialized:
            self._sync_indicator(animate=False)
        inset, slot_h = (3.0 if self._compact else 4.0), max(self.height() - (6.0 if self._compact else 8.0), 1.0)
        if self._hover_alpha.value > 0.01 and self._hover_w.value > 1.0:
            ha = max(0, min(255, int(round((22 if p.dark else 16) * self._hover_alpha.value))))
            painter.setBrush(QColor(241, 245, 252, ha) if p.dark else QColor(18, 28, 45, ha))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(self._hover_x.value, inset, self._hover_w.value, slot_h), slot_h / 2.0, slot_h / 2.0)

        pill = QRectF(self._active_x.value, inset, self._active_w.value, slot_h)
        cur_s = min(1.0, self._press_springs[self._current].value)
        if abs(cur_s - 1.0) > 0.001:
            pill.adjust(pill.width() * (1 - cur_s) / 2, pill.height() * (1 - cur_s) / 2,
                        -pill.width() * (1 - cur_s) / 2, -pill.height() * (1 - cur_s) / 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 52) if p.dark else QColor(18, 28, 45, 20))
        painter.drawRoundedRect(pill.translated(0.0, 1.0), pill.height() / 2.0, pill.height() / 2.0)
        painter.setBrush(QColor(p.capsule_fill))
        painter.setPen(QPen(QColor(255, 255, 255, 76 if p.dark else 240), 1.0))
        painter.drawRoundedRect(pill, pill.height() / 2.0, pill.height() / 2.0)

        c_idle, c_active = QColor(p.text_secondary), QColor(p.text_primary)
        for i, title in enumerate(self._labels):
            rect, weight, s = self._slot_rect(i), self._text_weights[i].value, min(1.0, self._press_springs[i].value)
            painter.save()
            if abs(s - 1.0) > 0.001:
                cx, cy = rect.center().x(), rect.center().y()
                painter.translate(cx, cy); painter.scale(s, s); painter.translate(-cx, -cy)
            font = QFont(self.font())
            font.setPointSize(12 if self._compact else 13)
            font.setWeight(QFont.Weight.DemiBold if weight >= 0.5 else QFont.Weight.Medium)
            painter.setFont(font)
            painter.setPen(lerp_color(c_idle, c_active, weight))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, title)
            if i in self._badges:
                _, tone = self._badges[i]
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(p.failed if tone == "bad" else (p.attention if tone == "warn" else p.running)))
                dx = min(rect.right() - 8.0, rect.center().x() + painter.fontMetrics().horizontalAdvance(title) / 2.0 + 5.0)
                painter.drawEllipse(QPointF(dx, rect.center().y() - 5.0), 3.2, 3.2)
            painter.restore()
        painter.end()


class _TabTransitionOverlay(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._old_pix = self._new_pix = self._on_done = None
        self._direction, self._reduced, self._out_t, self._in_t = 1, False, 0.0, 0.0
        self._out_tw = TweenChannel(TRANSITION_PANEL_OUT, 0.0, on_change=lambda v: self._upd("_out_t", v), owner=self, keep_on_reduced=True)
        self._in_tw = TweenChannel(TRANSITION_PANEL_IN, 0.0, on_change=lambda v: self._upd("_in_t", v), on_finished=self._finish, owner=self, keep_on_reduced=True)
        self.hide()

    def _upd(self, attr: str, val: float):
        setattr(self, attr, val); self.update()

    def start(self, old_pix: QPixmap, new_pix: QPixmap, direction: int, reduced: bool, on_done):
        self._old_pix, self._new_pix, self._on_done = old_pix, new_pix, on_done
        self._direction, self._reduced, self._out_t, self._in_t = (1 if direction >= 0 else -1), reduced, 0.0, 0.0
        self.setGeometry(self.parentWidget().rect()); self.raise_(); self.show()
        self._out_tw.set_value(0.0); self._in_tw.set_value(0.0)
        # Staggered crossfade: outgoing clears fast before incoming fades/slides in (zero double-text ghosting)
        out_spec = TweenSpec(100.0, EASE_LEAVE) if reduced else TweenSpec(120.0, EASE_LEAVE)
        in_spec = TweenSpec(160.0, EASE_OUT, delay_ms=70.0) if reduced else TweenSpec(240.0, EASE_ENTER, delay_ms=85.0)
        self._out_tw.animate_to(1.0, spec=out_spec)
        self._in_tw.animate_to(1.0, spec=in_spec)

    def cancel(self):
        self._out_tw.stop(); self._in_tw.stop(); self._old_pix = self._new_pix = None; self.hide()

    def _finish(self):
        self._out_tw.stop(); self._old_pix = self._new_pix = None; self.hide()
        cb, self._on_done = self._on_done, None
        if cb: cb()

    def paintEvent(self, event):
        if self._old_pix is None and self._new_pix is None:
            return
        painter, shift = QPainter(self), (0.0 if self._reduced else float(SHIFT_TABS))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        # Cover live underlying stack so incoming page is never double-drawn (zero ghosting)
        painter.fillRect(self.rect(), QColor(current_palette().canvas_base))
        for pix, op, dx in (
            (self._old_pix, 1.0 - self._out_t, -self._direction * shift * self._out_t),
            (self._new_pix, self._in_t, self._direction * shift * (1.0 - self._in_t)),
        ):
            if pix is not None and op > 0.001:
                painter.save(); painter.setOpacity(clamp01(op)); painter.translate(dx, 0.0)
                painter.drawPixmap(0, 0, pix); painter.restore()
        painter.end()


class SoftGlassTabView(QWidget):
    currentChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stack, self.nav = QStackedWidget(self), SlidingCapsuleNav(self)
        self.nav.currentChanged.connect(self._on_nav_changed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(10)
        layout.addWidget(self.nav); layout.addWidget(self._stack, stretch=1)
        self._overlay, self._fade_anim = _TabTransitionOverlay(self._stack), None

    def addTab(self, widget: QWidget, title: str) -> int:
        idx = self._stack.addWidget(widget); self.nav.add_item(title); return idx

    def tabText(self, index: int) -> str: return self.nav.item_text(index)
    def currentIndex(self) -> int: return self._stack.currentIndex()

    def setCurrentIndex(self, index: int):
        if 0 <= index < self._stack.count():
            self.nav.set_current_index(index) if self.nav.current_index() != index else self._apply_stack_index(index)

    def _on_nav_changed(self, index: int):
        self._apply_stack_index(index); self.currentChanged.emit(index)

    def _apply_stack_index(self, index: int):
        old_index = self._stack.currentIndex()
        if old_index == index:
            return
        can_anim = self.isVisible() and self._stack.width() > 20 and self._stack.height() > 20
        old_pix = self._stack.grab() if can_anim else None
        self._overlay.cancel(); self._fade_anim = None; self._stack.setCurrentIndex(index)
        if not can_anim or old_pix is None:
            return
        self._fade_anim = self._overlay
        self._overlay.start(
            old_pix, self._stack.grab(), 1 if index > old_index else -1,
            prefers_reduced_motion(), lambda: setattr(self, "_fade_anim", None),
        )


class _ToastItem(QWidget):
    closed = Signal(object)

    def __init__(self, message: str, tone: str, duration_ms: int, parent=None, *, group_key: str | None = None):
        super().__init__(parent)
        self.message, self.tone, self.group_key, self._dismissing = message, tone, group_key, False
        self._y = 0.0 if prefers_reduced_motion() else 24.0
        self._scale = 1.0 if prefers_reduced_motion() else SCALE_TOAST
        self._opacity = 0.0
        box = QHBoxLayout(self); box.setContentsMargins(14, 10, 14, 10)
        self._label = QLabel(message); self._label.setTextFormat(Qt.TextFormat.PlainText)
        self._label.setWordWrap(True); box.addWidget(self._label, 1)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sync_geometry()
        self._y_sp = SpringChannel(SPRING_TOAST, self._y, on_change=lambda v: self._upd("_y", v), owner=self, pixel_space=True)
        self._s_sp = SpringChannel(SPRING_TOAST, self._scale, on_change=lambda v: self._upd("_scale", v), owner=self)
        self._op_tw = TweenChannel(TRANSITION_FADE, 0.0, on_change=lambda v: self._upd("_opacity", clamp01(v)), owner=self, keep_on_reduced=True)
        self._timer = QTimer(self); self._timer.setSingleShot(True); self._timer.setInterval(duration_ms); self._timer.timeout.connect(self.dismiss)

    def _sync_geometry(self) -> None:
        fm = self._label.fontMetrics()
        target_w = min(max(fm.horizontalAdvance(self.message) + 36, 224), 340)
        text_h = fm.boundingRect(0, 0, target_w - 28, 400, int(Qt.TextFlag.TextWordWrap), self.message).height()
        self.setFixedWidth(target_w)
        self.setMinimumHeight(max(38, text_h + 20))

    def update_content(self, message: str, tone: str, duration_ms: int) -> None:
        self.message, self.tone = message, tone
        self._label.setText(message)
        self._sync_geometry()
        self._timer.start(duration_ms)
        self.update()

    def _upd(self, attr: str, val: float): setattr(self, attr, val); self.update()
    def start_enter(self): self._y_sp.set_target(0.0); self._s_sp.set_target(1.0); self._op_tw.animate_to(1.0); self._timer.start()
    def mousePressEvent(self, event): self.dismiss()

    def dismiss(self):
        if self._dismissing: return
        self._dismissing = True; self._timer.stop()
        self._op_tw = TweenChannel(TRANSITION_DISMISS, self._opacity, on_change=lambda v: self._upd("_opacity", clamp01(v)),
                                   on_finished=lambda: self.closed.emit(self), owner=self, keep_on_reduced=True)
        self._op_tw.animate_to(0.0, spec=TRANSITION_DISMISS)
        if not prefers_reduced_motion(): self._s_sp.set_target(SCALE_TOAST)

    def paintEvent(self, event):
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing); painter.setOpacity(self._opacity)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        painter.translate(cx, cy + self._y); s = min(1.04, max(0.8, self._scale)); painter.scale(s, s); painter.translate(-cx, -cy)
        accent = {"good": p.ended, "warn": p.attention, "error": p.failed}.get(self.tone, p.running)
        painter.setBrush(parse_color(p.toast_fill)); painter.setPen(QPen(parse_color(p.toast_border), 1.0))
        painter.drawRoundedRect(QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0), 13.0, 13.0)
        painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(QColor(accent))
        painter.drawRoundedRect(QRectF(5.0, 8.0, 3.0, max(self.height() - 16.0, 8.0)), 1.5, 1.5); painter.end()


class ToastHost(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent); self._items: list[_ToastItem] = []
        self._box = QVBoxLayout(self); self._box.setContentsMargins(0, 0, 0, 0); self._box.setSpacing(8)
        self._box.setAlignment(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight); self.hide()

    def show_toast(
        self, message: str, *, tone: str = "good", duration_ms: int = 2600, key: str | None = None
    ) -> _ToastItem:
        existing = next(
            (
                it for it in reversed(self._items)
                if not it._dismissing and (it.message == message or (key is not None and it.group_key == key))
            ),
            None,
        )
        if existing is not None:
            existing.update_content(message, tone, duration_ms)
            self.reposition()
            return existing
        while len(self._items) >= 3: self._remove_item(self._items[0])
        item = _ToastItem(message, tone, duration_ms, self, group_key=key); item.closed.connect(self._remove_item)
        self._items.append(item); self._box.addWidget(item, alignment=Qt.AlignmentFlag.AlignRight)
        self.show(); self.reposition(); item.start_enter(); return item

    def _remove_item(self, item: _ToastItem):
        if item in self._items: self._items.remove(item)
        self._box.removeWidget(item); item.hide(); item.deleteLater()
        self.hide() if not self._items else self.reposition()

    def reposition(self):
        parent = self.parentWidget()
        if parent is None or not self._items: return
        for it in self._items: it._sync_geometry()
        w = min(max(max(it.width() for it in self._items), 224), 360)
        h = sum(max(it.minimumHeight(), it.sizeHint().height()) for it in self._items) + self._box.spacing() * max(0, len(self._items) - 1)
        self.setGeometry(parent.width() - w - 18, parent.height() - h - 18, w, max(h, 38)); self.raise_()
