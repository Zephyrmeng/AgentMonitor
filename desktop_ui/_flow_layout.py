"""Height-for-width layout for rows of controls that can wrap."""
from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QStyle


class FlowLayout(QLayout):
    """Keep controls in insertion order, wrapping at their preferred widths."""

    def __init__(self, spacing: int, parent=None):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)
        self.invalidate()

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            item = self._items.pop(index)
            self.invalidate()
            return item
        return None

    def minimumSize(self):
        size = QSize(0, 0)
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(
            margins.left() + margins.right(), margins.top() + margins.bottom(),
        )

    def sizeHint(self):
        hints = [item.sizeHint() for item in self._items if not item.isEmpty()]
        margins = self.contentsMargins()
        width = sum(hint.width() for hint in hints) + self.spacing() * max(0, len(hints) - 1)
        height = max((hint.height() for hint in hints), default=0)
        return QSize(width + margins.left() + margins.right(), height + margins.top() + margins.bottom())

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def _rows(self, width):
        row, used = [], 0
        for item in self._items:
            if item.isEmpty():
                continue
            preferred = max(item.minimumSize().width(), min(item.sizeHint().width(), width))
            if row and used + self.spacing() + preferred > width:
                yield row, used
                row, used = [], 0
            used += preferred + (self.spacing() if row else 0)
            row.append((item, preferred))
        if row:
            yield row, used

    def _arrange(self, rect, *, apply):
        area = rect.marginsRemoved(self.contentsMargins())
        y = area.y()
        for row, used in self._rows(area.width()):
            if y != area.y():
                y += self.spacing()
            cells = []
            spare = max(0, area.width() - used)
            for item, width in row:
                if item.alignment() & Qt.AlignmentFlag.AlignRight:
                    width += spare
                    spare = 0
                elif item.expandingDirections() & Qt.Orientation.Horizontal:
                    increase = min(spare, max(0, item.maximumSize().width() - width))
                    width += increase
                    spare -= increase
                height = item.heightForWidth(width) if item.hasHeightForWidth() else item.sizeHint().height()
                cells.append((item, width, height))
            row_height = max(height for _, _, height in cells)
            if apply:
                x = area.x()
                for item, width, height in cells:
                    cell = QRect(x, y + (row_height - height) // 2, width, height)
                    item.setGeometry(QStyle.visualRect(self.parentWidget().layoutDirection(), area, cell))
                    x += width + self.spacing()
            y += row_height
        return y - area.y() + self.contentsMargins().top() + self.contentsMargins().bottom()
