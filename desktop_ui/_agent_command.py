"""Selectable, width-aware command text for agent cards."""
from __future__ import annotations

from math import ceil

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextDocument, QTextOption
from PySide6.QtWidgets import QFrame, QSizePolicy, QTextEdit


class AgentCommandText(QTextEdit):
    """Let Qt wrap and select the original plain text, including long tokens."""

    def __init__(self):
        super().__init__()
        self.setProperty("agentCommand", True)
        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

        # Measure without changing the viewport, selection, or scroll position.
        self._measurement = QTextDocument(self)
        self._measurement.setDocumentMargin(0)
        self._measurement.setDefaultTextOption(self.document().defaultTextOption())

    def setText(self, text: str) -> None:
        if self._measurement.toPlainText() != text:
            self.setPlainText(text)
            self._measurement.setPlainText(text)
            self.setToolTip(text)
            self.updateGeometry()

    def text(self) -> str:
        return self.toPlainText()

    def heightForWidth(self, width: int) -> int:
        self._measurement.setDefaultFont(self.font())
        self._measurement.setTextWidth(max(1, width))
        return ceil(self._measurement.size().height())
