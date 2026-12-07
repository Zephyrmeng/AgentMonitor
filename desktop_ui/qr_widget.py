"""Paint a crisp high-DPI QR matrix inside a Soft Glass white card with animated pop & copy swap."""
import math

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QApplication, QFrame, QVBoxLayout, QWidget

from desktop_runtime.qr import encode_qr_matrix
from desktop_ui.controls import AnimatedCopyButton
from desktop_ui.motion import prefers_reduced_motion
from desktop_ui.motion_engine import SCALE_POPOVER, SPRING_POP, SpringChannel
from desktop_ui.widgets import label


class _MatrixView(QWidget):
    def __init__(self, matrix: list[list[bool]], parent=None):
        super().__init__(parent)
        self.matrix = matrix
        self.setAccessibleName("手机配对二维码")
        self.setMinimumSize(220, 220)
        self._scale = 1.0 if prefers_reduced_motion() else SCALE_POPOVER
        self._scale_sp = SpringChannel(SPRING_POP, self._scale, on_change=self._on_scale, owner=self)

    def showEvent(self, event):
        super().showEvent(event)
        self._scale_sp.set_target(1.0)

    def _on_scale(self, v: float):
        self._scale = v
        self.update()

    def sizeHint(self):
        return QSize(288, 288)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.GlobalColor.white)
        s = max(0.7, min(1.04, self._scale))
        if abs(s - 1.0) > 0.002:
            cx, cy = self.width() / 2.0, self.height() / 2.0
            painter.translate(cx, cy)
            painter.scale(s, s)
            painter.translate(-cx, -cy)
        dpr = self.devicePixelRatioF()
        width, height = math.floor(self.width() * dpr), math.floor(self.height() * dpr)
        modules = len(self.matrix) + 8
        module = min(width, height) // modules
        if module:
            # Four white modules on every side, with all edges aligned to device pixels.
            x = (width - modules * module) // 2 + 4 * module
            y = (height - modules * module) // 2 + 4 * module
            for row, cells in enumerate(self.matrix):
                for column, dark in enumerate(cells):
                    if dark:
                        painter.fillRect(QRectF(
                            (x + column * module) / dpr, (y + row * module) / dpr,
                            module / dpr, module / dpr,
                        ), Qt.GlobalColor.black)
        painter.end()


class QrCodeWidget(QWidget):
    def __init__(self, uri: str, parent=None):
        super().__init__(parent)
        self.uri = uri
        self.matrix = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        try:
            self.matrix = encode_qr_matrix(uri)
        except ValueError:
            layout.addWidget(label("配对串过长，无法生成二维码。请复制完整配对串，在手机扫码页底部手动输入。", style="muted"))
        if self.matrix is not None:
            frame = QFrame()
            frame.setProperty("qrFrame", True)
            frame_box = QVBoxLayout(frame)
            frame_box.setContentsMargins(14, 14, 14, 14)
            frame_box.addWidget(_MatrixView(self.matrix), stretch=1)
            layout.addWidget(frame, stretch=1)
        self.copy_button = AnimatedCopyButton("复制完整配对串", "✓ 已复制完整配对串", self.copy_uri)
        layout.addWidget(self.copy_button)

    def copy_uri(self):
        QApplication.clipboard().setText(self.uri)
