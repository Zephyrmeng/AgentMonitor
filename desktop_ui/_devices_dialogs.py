"""Modal QR pairing dialogs and Soft Glass skeleton loader for DevicesPage."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from desktop_ui.motion import prefers_reduced_motion
from desktop_ui.motion_engine import LoopChannel
from desktop_ui.qr_widget import QrCodeWidget
from desktop_ui.theme_palette import current_palette
from desktop_ui.widgets import (
    AnimatedStatusPill,
    SoftGlassModalDialog,
    button,
    label,
    set_pill,
)


class _QrSkeleton(QWidget):
    """Soft Glass skeleton placeholder while a pairing QR offer is created (A4 reduced/hidden safe)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._phase = 0.0
        self.setMinimumSize(220, 220)
        self._loop = LoopChannel(1500.0, on_phase=self._on_phase, owner=self)

    def _on_phase(self, ph: float) -> None:
        self._phase = ph
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._loop.start()

    def hideEvent(self, event):
        self._loop.stop()
        super().hideEvent(event)

    def sizeHint(self) -> QSize:
        return QSize(260, 260)

    def paintEvent(self, event):
        p, painter = current_palette(), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(4.0, 4.0, self.width() - 8.0, self.height() - 8.0)
        base = QColor(241, 245, 252, 24) if p.dark else QColor(18, 28, 45, 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(base)
        painter.drawRoundedRect(r, 18.0, 18.0)
        if not prefers_reduced_motion() and self._loop.running:
            x = r.left() + (self._phase * 1.6 - 0.3) * r.width()
            grad = QLinearGradient(x - 60.0, r.top(), x + 60.0, r.bottom())
            hi = QColor(255, 255, 255, 24 if p.dark else 110)
            grad.setColorAt(0.0, QColor(255, 255, 255, 0))
            grad.setColorAt(0.5, hi)
            grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setBrush(grad)
            painter.drawRoundedRect(r, 18.0, 18.0)
        painter.end()


class PairingDialog(SoftGlassModalDialog):
    def __init__(self, parent, *, starting_monitoring: bool = False):
        super().__init__(parent, title="连接手机（添加设备）")
        self.resize(450, 640)
        self._content_layout = QVBoxLayout(self.canvas)
        self._content_layout.setContentsMargins(20, 18, 20, 18)
        self._content_layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(label("扫码连接手机", style="section"), stretch=1)
        header.addWidget(label("一次性有效", style="chip"))
        self._content_layout.addLayout(header)

        guide = QFrame()
        guide.setProperty("tile", True)
        guide_box = QVBoxLayout(guide)
        guide_box.setContentsMargins(12, 10, 12, 10)
        guide_box.setSpacing(5)
        guide_box.addWidget(label(
            "1. 在手机打开 AgentMonitor 点「连接电脑」（Android 17 先从系统列表选中这台电脑）", style="muted"))
        guide_box.addWidget(label("2. 点「打开相机扫码」，对准下方二维码扫描", style="muted"))
        guide_box.addWidget(label(
            "3. 在手机确认卡片上点「确认连接」；配对完成后此窗口会自动关闭，请勿提前关闭", style="muted"))
        self._content_layout.addWidget(guide)

        status_row = QHBoxLayout()
        initial_status = "◌ 正在开启监控并创建配对二维码…" if starting_monitoring else "◌ 正在创建配对二维码…"
        self.countdown = AnimatedStatusPill(initial_status, "neutral")
        self.countdown.setProperty("mono", True)
        status_row.addWidget(self.countdown)
        status_row.addStretch()
        self._content_layout.addLayout(status_row)

        self.qr_slot = QVBoxLayout()
        self.qr_slot.setContentsMargins(0, 0, 0, 0)
        self.qr_slot.addWidget(_QrSkeleton(self), stretch=1)
        self._content_layout.addLayout(self.qr_slot, stretch=1)

        self.close_btn = button("取消本次配对", self.reject)
        self.close_btn.setAutoDefault(False)
        self.close_btn.setDefault(False)
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._content_layout.addWidget(self.close_btn)
        self.canvas.setFocus()
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._tick)
        self.finished.connect(self.timer.stop)
        self.uri, self.expires = "", 0

    def showEvent(self, event):
        super().showEvent(event)
        if self.close_btn.hasFocus():
            self.close_btn.clearFocus()
        if self.expires > 0 and not self.timer.isActive():
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def show_offer(self, offer):
        self.uri, self.expires = offer["uri"], offer["exp"]
        while self.qr_slot.count():
            old = self.qr_slot.takeAt(0).widget()
            if old is not None:
                old.hide()
                old.setParent(None)
                old.deleteLater()
        self.qr_slot.addWidget(QrCodeWidget(self.uri), stretch=1)
        self._tick()
        if self.isVisible():
            self.timer.start()

    def _tick(self):
        seconds = max(0, math.ceil(self.expires - time.time()))
        tone = "warn" if seconds <= 30 else "running"
        set_pill(self.countdown, f"剩余时间 {seconds // 60}:{seconds % 60:02d}", tone)
        if seconds == 0:
            self.reject()


class RemotePairingDialog(SoftGlassModalDialog):
    def __init__(self, parent, uri: str, *, origin: str | None = None):
        super().__init__(parent, title="扫码连接远程中继")
        self.uri = uri
        self.resize(450, 580)

        layout = QVBoxLayout(self.canvas)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(label("扫码连接远程中继", style="section"), stretch=1)
        header.addWidget(label("长期只读凭据", style="chip"))
        layout.addLayout(header)

        self.warn_banner = QLabel(
            "⚠ 此二维码包含长期只读凭据，请勿截图外传；在手机点「连接电脑 → 打开相机扫码」即可直连"
        )
        self.warn_banner.setTextFormat(Qt.TextFormat.PlainText)
        self.warn_banner.setWordWrap(True)
        self.warn_banner.setProperty("bannerTone", "warn")
        layout.addWidget(self.warn_banner)
        if origin:
            layout.addWidget(label(f"远程中继 · {origin}", style="caption", mono=True))

        layout.addWidget(QrCodeWidget(uri), stretch=1)

        self.close_btn = button("关闭", self.reject)
        self.close_btn.setAutoDefault(False)
        self.close_btn.setDefault(False)
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        layout.addWidget(self.close_btn)
        self.canvas.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        if self.close_btn.hasFocus():
            self.close_btn.clearFocus()
