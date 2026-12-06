"""Paint a QR matrix directly on the widget's high-DPI backing surface."""
import math

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from desktop_runtime.qr import encode_qr_matrix
from desktop_ui.widgets import button, label


class _MatrixView(QWidget):
    def __init__(self, matrix: list[list[bool]], parent=None):
        super().__init__(parent)
        self.matrix = matrix
        self.setAccessibleName("手机配对二维码")
        self.setMinimumSize(220, 220)

    def sizeHint(self):
        return QSize(304, 304)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.GlobalColor.white)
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
        try:
            self.matrix = encode_qr_matrix(uri)
        except ValueError:
            layout.addWidget(label("配对串过长，无法生成二维码。请复制完整配对串，在手机上粘贴。"))
        if self.matrix is not None:
            layout.addWidget(_MatrixView(self.matrix), stretch=1)
        self.copy_button = button("复制完整配对串", self.copy_uri)
        layout.addWidget(self.copy_button)

    def copy_uri(self):
        QApplication.clipboard().setText(self.uri)
        self.copy_button.setText("已复制完整配对串")
