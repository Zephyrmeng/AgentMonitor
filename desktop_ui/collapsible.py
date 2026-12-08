"""Zero-jitter clip-viewport disclosure container, animated banner, and width-stable scroll area."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QSizePolicy, QWidget

from desktop_ui.motion_engine import (
    TRANSITION_DISCLOSURE, TRANSITION_FADE, TweenChannel, clamp01, motion_config,
)
from desktop_ui.theme import current_palette


def _reduced_motion() -> bool:
    return motion_config().prefers_reduced_motion(app_getter=QApplication.instance)


class _DisclosureVeil(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._progress = 1.0
        self.hide()

    def set_progress(self, progress: float, active: bool):
        self._progress = clamp01(progress)
        if active:
            self.setGeometry(self.parentWidget().rect())
            self.raise_()
            self.show()
            self.update()
        else:
            self.hide()

    def paintEvent(self, event):
        painter, bg = QPainter(self), QColor(current_palette().canvas_base)
        alpha = max(0, min(255, int(round((1.0 - self._progress) * 215))))
        if alpha > 0:
            painter.fillRect(self.rect(), QColor(bg.red(), bg.green(), bg.blue(), alpha))
        if not _reduced_motion() and self.height() > 12:
            fh = min(16.0, float(self.height()))
            g = QLinearGradient(0.0, self.height() - fh, 0.0, float(self.height()))
            g.setColorAt(0.0, QColor(bg.red(), bg.green(), bg.blue(), 0))
            g.setColorAt(1.0, QColor(bg.red(), bg.green(), bg.blue(), 190))
            painter.fillRect(QRectF(0.0, self.height() - fh, float(self.width()), fh), g)
        painter.end()


class AnimatedCollapsible(QWidget):
    """Clip-viewport height + opacity disclosure (zero inner card squash, zero scroll layout lag)."""

    progressChanged = Signal(float)

    def __init__(self, content: QWidget, *, max_expanded_height: int | None = 180, parent=None):
        super().__init__(parent)
        self._content, self._max_expanded = content, max_expanded_height
        self._expanded, self._progress, self._saved_enabled = False, 0.0, True
        self._current_h = 0
        self._target_h = 0
        self._content.setParent(self)
        self._veil = _DisclosureVeil(self)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(0)
        self.setMaximumHeight(0)
        self._content.setEnabled(False)
        self.hide()
        self._tween = TweenChannel(
            TRANSITION_DISCLOSURE, 0.0, on_change=self._on_progress, on_finished=self._on_finished,
            owner=self, keep_on_reduced=True,
        )

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    @property
    def progress(self) -> float:
        return self._progress

    def _effective_width(self) -> int:
        if self.width() > 0:
            return self.width()
        pw = self.parentWidget()
        if pw is not None and pw.width() > 0:
            lay = pw.layout()
            if lay is not None:
                m = lay.contentsMargins()
                return max(pw.width() - m.left() - m.right(), 1)
            return pw.width()
        return max(self._content.sizeHint().width(), 320)

    def _target_height(self) -> int:
        if self._max_expanded is not None:
            return self._max_expanded
        eff_w = self._effective_width()
        lay = self._content.layout()
        if lay is not None:
            lay.activate()
            h = lay.totalHeightForWidth(eff_w) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
            if h > 0:
                return h
        if self._content.hasHeightForWidth():
            h = self._content.heightForWidth(eff_w)
            if h > 0:
                return h
        return max(self._content.sizeHint().height(), 36)

    def sizeHint(self) -> QSize:
        return QSize(max(self._content.sizeHint().width(), 0), self._current_h)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, self._current_h)

    def _layout_children(self) -> None:
        th = self._target_height()
        self._target_h = th
        w = self._effective_width()
        if w > 0:
            self._content.setGeometry(0, 0, self.width() if self.width() > 0 else w, th)
        if self._veil.isVisible():
            self._veil.setGeometry(self.rect())

    def _sync_scroll_ancestor(self) -> None:
        node = self.parentWidget()
        while node is not None:
            vp = node.parentWidget()
            scroll = vp.parentWidget() if isinstance(vp, QWidget) else None
            if isinstance(scroll, QScrollArea) and scroll.widget() is node and scroll.widgetResizable():
                lay = node.layout()
                if lay is not None:
                    vw, vh = scroll.viewport().width(), scroll.viewport().height()
                    lay.activate()
                    sh = lay.totalHeightForWidth(vw) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
                    desired_h = max(vh, sh)
                    if node.width() != vw or node.height() != desired_h:
                        node.resize(vw, desired_h)
                    lay.activate()
                break
            node = vp

    def _apply_height(self, height: int) -> None:
        h = max(0, int(height))
        if self._current_h == h and self.minimumHeight() == h and self.maximumHeight() == h:
            return
        self._current_h = h
        self.setMinimumHeight(h)
        self.setMaximumHeight(h)
        self.updateGeometry()
        self._sync_scroll_ancestor()

    def refresh_height(self) -> None:
        self._layout_children()
        if self._expanded and not self._tween.running:
            self._apply_height(self._target_h)

    def set_expanded(self, expanded: bool, *, instant: bool = False):
        if self._expanded == expanded:
            if expanded:
                self.refresh_height()
            return
        self._expanded, reduced = expanded, _reduced_motion()
        if expanded:
            self._content.setEnabled(self._saved_enabled)
            self._content.show()
            self._layout_children()
            init_h = self._target_h if (reduced or instant) else int(round(self._target_h * self._progress))
            self._apply_height(init_h)
            self._tween.animate_to(
                1.0, spec=TRANSITION_FADE if reduced else TRANSITION_DISCLOSURE, instant=instant,
            )
            self.show()
            self._layout_children()
        else:
            fw = QApplication.focusWidget()
            if fw is not None and self.isAncestorOf(fw):
                fw.clearFocus()
            self._saved_enabled = self._content.isEnabled()
            self._content.setEnabled(False)
            self._layout_children()
            self._tween.animate_to(
                0.0, spec=TRANSITION_FADE if reduced else TRANSITION_DISCLOSURE, instant=instant,
            )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_children()
        if self._expanded and (not self._tween.running or _reduced_motion()):
            self._apply_height(self._target_h)

    def _on_progress(self, value: float):
        self._progress = clamp01(value)
        self._layout_children()
        if _reduced_motion():
            self._apply_height(self._target_h if self._expanded else 0)
        else:
            self._apply_height(round(self._target_h * self._progress))
        self._veil.set_progress(self._progress, self._tween.running)
        self.progressChanged.emit(self._progress)

    def _on_finished(self):
        self._veil.set_progress(self._progress, False)
        if self._expanded:
            self._layout_children()
            self._apply_height(self._target_h)
        else:
            self._apply_height(0)
            self.hide()


class AnimatedBanner(AnimatedCollapsible):
    def __init__(self, content: QWidget | None = None, *, tone: str = "error", parent=None):
        self._own_label: QLabel | None = None
        if content is None:
            lbl = QLabel("")
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            lbl.setWordWrap(True)
            lbl.setProperty("bannerTone", tone)
            self._own_label = content = lbl
        super().__init__(content, max_expanded_height=None, parent=parent)

    def setText(self, text: str) -> None:
        if self._own_label is not None:
            self._own_label.setText(text)
            self.refresh_height()

    def text(self) -> str:
        return self._own_label.text() if self._own_label is not None else ""

    def set_tone(self, tone: str) -> None:
        if self._own_label is not None and self._own_label.property("bannerTone") != tone:
            self._own_label.setProperty("bannerTone", tone)
            self._own_label.style().unpolish(self._own_label)
            self._own_label.style().polish(self._own_label)

    def set_shown(self, visible: bool, *, instant: bool = False) -> None:
        self.set_expanded(visible, instant=instant)


def make_stable_scroll_area(content_widget: QWidget) -> QScrollArea:
    """Reserve constant vertical scrollbar gutter so viewport width never jumps on expand/collapse."""
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
    vbar = scroll.verticalScrollBar()

    def _sync_scrollable(_min_v: int, max_v: int) -> None:
        active = max_v > 0
        if vbar.property("scrollable") != active:
            vbar.setProperty("scrollable", active)
            vbar.style().unpolish(vbar)
            vbar.style().polish(vbar)
            vbar.update()

    _sync_scrollable(vbar.minimum(), vbar.maximum())
    vbar.rangeChanged.connect(_sync_scrollable)
    scroll.setWidget(content_widget)
    return scroll


class WordWrapLabel(QLabel):
    """Multi-line plain-text label whose minimum width is 0 so CJK paragraphs never force horizontal overflow."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)

    def minimumSizeHint(self) -> QSize:
        if not self.wordWrap():
            return super().minimumSizeHint()
        return QSize(0, max(self.fontMetrics().height(), 18))


class ElidedCaptionLabel(QLabel):
    """Single-line Ignored-width caption that elides with ellipsis and exposes full tooltip."""

    def __init__(self, text: str = "", parent=None, *, style: str = "caption"):
        super().__init__(text, parent)
        self._full_text = text
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(False)
        if style:
            self.setProperty(style, True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def setText(self, text: str) -> None:
        self._full_text = text or ""
        super().setText(self._full_text)
        self.updateGeometry()
        self.update()

    def text(self) -> str:
        return self._full_text

    def minimumSizeHint(self) -> QSize:
        return QSize(0, max(self.fontMetrics().height() + 4, 20))

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(min(fm.horizontalAdvance(self._full_text) + 4, 220), max(fm.height() + 4, 20))

    def paintEvent(self, event):
        if not self._full_text:
            return
        fm = self.fontMetrics()
        avail = max(self.width(), 0)
        drawn = fm.elidedText(self._full_text, Qt.TextElideMode.ElideRight, avail)
        tip = self._full_text if drawn != self._full_text else ""
        if self.toolTip() != tip:
            self.setToolTip(tip)
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, drawn)
        painter.end()
