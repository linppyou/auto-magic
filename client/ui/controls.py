"""Shared, native Qt controls for the desktop client."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

# Local vector icons remain sharp on high-DPI displays.
ICONS = {
    "search": "M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0ZM16 16l5 5",
    "ads": "M3 10v4h4l11 5V5L7 10H3z M7 14l2 6h3l-1-4 M21 10v4",
    "workflow": "M4 3h6v6H4z M14 15h6v6h-6z M7 9v6q0 3 3 3h4 M14 4l6 3-6 3z",
    "tasks": "M4 4h16v16H4z M4 9h16 M4 14h16 M10 9v11",
    "env": "M3 4h18v16H3z M3 9h18 M6 6.5h.1 M9 6.5h.1",
    "settings": "M3 6h4m4 0h10 M3 12h10m4 0h4 M3 18h5m4 0h9 M7 4h4v4H7z M13 10h4v4h-4z M8 16h4v4H8z",
    "updates": "M12 3v12m-5-5 5 5 5-5 M4 15v5h16v-5",
    "refresh": "M20 9a8.5 8.5 0 1 0 .2 5 M20 3v6h-6",
}


def icon(name: str, tint="#647084") -> QIcon:
    source = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">
        <path d="{ICONS[name]}" fill="none" stroke="{tint}" stroke-width="1.7"
         stroke-linecap="round" stroke-linejoin="round"/></svg>"""
    pixmap = QPixmap(96, 96)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(source.encode()).render(painter)
    painter.end()
    return QIcon(pixmap)


def label(text="", style="", wrap=False):
    item = QLabel()
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setText(text)
    item.setWordWrap(wrap)
    item.setObjectName(style)
    return item


def input_box(hint="", value="", password=False):
    box = QLineEdit(value)
    box.setPlaceholderText(hint)
    if password:
        box.setEchoMode(QLineEdit.EchoMode.Password)
    return box


def button(text, primary=False):
    action = QPushButton(text)
    action.setCursor(Qt.CursorShape.PointingHandCursor)
    if primary:
        action.setObjectName("primary")
    return action


def card(container):
    panel = QFrame()
    panel.setObjectName("card")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(0, 18, 0, 6)
    layout.setSpacing(13)
    container.addWidget(panel)
    return layout


def form_row(parent, fields):
    layout = QGridLayout()
    layout.setHorizontalSpacing(16)
    layout.setVerticalSpacing(6)
    for idx, (name, field) in enumerate(fields):
        caption = label(name, "muted") if isinstance(name, str) else name
        caption.setBuddy(field)
        layout.addWidget(caption, 0, idx)
        layout.addWidget(field, 1, idx)
        layout.setColumnStretch(idx, 1)
    parent.addLayout(layout)
    return layout


def line(parent, *items):
    row = QHBoxLayout()
    row.setSpacing(10)
    for item in items:
        if item is None:
            row.addStretch()
        else:
            row.addWidget(item)
    parent.addLayout(row)


class Choice(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#667084" if self.isEnabled() else "#99a9b6"), 1.6))
        x, y = self.width() - 14, self.height() // 2
        painter.drawLine(x - 4, y - 2, x, y + 2)
        painter.drawLine(x, y + 2, x + 4, y - 2)
        painter.end()
