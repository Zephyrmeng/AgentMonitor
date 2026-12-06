"""System-aware palette, accessible controls and a scalable pulse icon."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication


def apply_theme(app: QApplication, theme: str) -> None:
    dark = (theme == "dark" or
            theme == "system" and app.styleHints().colorScheme() == Qt.ColorScheme.Dark)
    bg, card, text, muted, line, accent, pressed = (
        ("#11192a", "#1b263a", "#f1f5ff", "#b4c1d6", "#62728e", "#a8baff", "#354b79")
        if dark else
        ("#eff3f9", "#ffffff", "#16243b", "#425570", "#8291a9", "#243fb0", "#dce6ff")
    )
    palette = QPalette()
    for role, color in {
        QPalette.ColorRole.Window: bg,
        QPalette.ColorRole.WindowText: text,
        QPalette.ColorRole.Base: card,
        QPalette.ColorRole.AlternateBase: bg,
        QPalette.ColorRole.Button: card,
        QPalette.ColorRole.ButtonText: text,
        QPalette.ColorRole.Text: text,
        QPalette.ColorRole.Highlight: pressed,
        QPalette.ColorRole.HighlightedText: text,
        QPalette.ColorRole.PlaceholderText: muted,
        QPalette.ColorRole.ToolTipBase: card,
        QPalette.ColorRole.ToolTipText: text,
    }.items():
        palette.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(muted))
    app.setPalette(palette)
    good, warn, bad = ("#9ee3b7", "#ffda80", "#ffb1ac") if dark else ("#17653c", "#805000", "#972526")
    app.setStyleSheet(f"""
        QLabel[heading="true"] {{ font-size: 24px; font-weight: 700; }}
        QLabel[section="true"] {{ font-size: 16px; font-weight: 650; }}
        QLabel[muted="true"] {{ color: {muted}; }}
        QFrame[card="true"], QGroupBox {{
            background: {card}; border: 1px solid {line}; border-radius: 10px;
        }}
        QGroupBox {{ margin-top: 14px; padding: 10px; font-weight: 600; }}
        QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; }}
        QPushButton, QComboBox, QLineEdit, QToolButton {{
            min-height: 22px; padding: 5px 10px; border: 2px solid {line};
            background: {card}; border-radius: 6px;
        }}
        QPushButton:hover, QToolButton:hover {{ background: {pressed}; }}
        QPushButton:focus, QToolButton:focus, QLineEdit:focus, QComboBox:focus,
        QListWidget:focus, QCheckBox:focus, QPlainTextEdit:focus, QTabBar::tab:focus {{
            border: 2px solid {accent};
        }}
        QPushButton[primary="true"] {{ background: {pressed}; color: {text}; font-weight: 650; }}
        QPushButton:disabled, QComboBox:disabled, QLineEdit:disabled {{ color: {muted}; }}
        QLabel[pill="true"] {{
            background: {card}; border: 1px solid {line}; border-radius: 9px;
            padding: 4px 8px; font-weight: 650;
        }}
        QLabel[tone="good"] {{ color: {good}; }}
        QLabel[tone="warn"] {{ color: {warn}; }}
        QLabel[tone="bad"] {{ color: {bad}; }}
        QLabel[tone="neutral"] {{ color: {muted}; }}
        QTabBar::tab {{ padding: 9px 14px; background: {bg}; border: 2px solid transparent; }}
        QTabBar::tab:selected {{ background: {card}; border-bottom-color: {accent}; font-weight: 650; }}
        QScrollArea {{ border: none; }}
    """)


def pulse_icon(template: bool = False) -> QIcon:
    icon = QIcon()
    for size in (20, 40, 64, 128):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 32, size / 32)
        painter.setPen(QPen(QColor("#111111" if template else "#344bb4"), 2.5))
        painter.drawEllipse(QRectF(3, 3, 26, 26))
        pen = painter.pen()
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        pulse = QPainterPath(QPointF(7, 17))
        for x, y in ((12, 17), (14, 12), (17, 21), (19, 15), (22, 17), (25, 17)):
            pulse.lineTo(x, y)
        painter.drawPath(pulse)
        painter.end()
        icon.addPixmap(pixmap)
    icon.setIsMask(template)
    return icon
