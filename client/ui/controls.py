"""Shared, native Qt controls for the desktop client."""

from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QIcon,
    QImageReader,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

# Local vector icons remain sharp on high-DPI displays.
ICONS = {
    "search": "M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0ZM16 16l5 5",
    "ads": "M3 10v4h4l11 5V5L7 10H3z M7 14l2 6h3l-1-4 M21 10v4",
    "workflow": "M4 3h6v6H4z M14 15h6v6h-6z M7 9v6q0 3 3 3h4 M14 4l6 3-6 3z",
    "tasks": "M4 4h16v16H4z M4 9h16 M4 14h16 M10 9v11",
    "env": "M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2Z M3 9h18 M6 6.5h.1 M9 6.5h.1",
    "settings": "M3 6h4m4 0h10 M3 12h10m4 0h4 M3 18h5m4 0h9 M7 4h4v4H7z M13 10h4v4h-4z M8 16h4v4H8z",
    "updates": "M12 3v12m-5-5 5 5 5-5 M4 15v5h16v-5",
    "refresh": "M20 9a8.5 8.5 0 1 0 .2 5 M20 3v6h-6",
    "folder": "M3 7q0-2 2-2h5l2 2h7q2 0 2 2v8q0 2-2 2H5q-2 0-2-2Z",
    "filter": "M3 5h18M6 12h12M9 19h6",
    "desktop": "M5 4h14q2 0 2 2v9q0 2-2 2H5q-2 0-2-2V6q0-2 2-2Z M12 17v4 M8 21h8",
    "laptop": "M4 16V6q0-1 1-1h14q1 0 1 1v10 M2 17h20l-1 2H3Z",
    "mobile": "M8 2h8q2 0 2 2v16q0 2-2 2H8q-2 0-2-2V4q0-2 2-2Z M11 18h2",
    "globe": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM3 12h18M12 3q-8 9 0 18 8-9 0-18Z",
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


class _PreviewPicture(QLabel):
    def __init__(self, picture: QPixmap):
        super().__init__()
        self._drag_offset: QPoint | None = None
        self.setPixmap(picture)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("按住图片拖动预览窗口")

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = (
                event.globalPosition().toPoint() - self.window().frameGeometry().topLeft()
            )
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.window().move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class ImagePicker(QWidget):
    selection_changed = Signal(str)
    _thumbnail_size = QSize(128, 80)

    def __init__(self, title: str):
        super().__init__()
        self.setAccessibleName(title)
        self.setAcceptDrops(True)
        self._preview_dialog: QDialog | None = None

        self.preview_button = button("")
        self.preview_button.setAccessibleName(f"放大预览{title}")
        self.preview_button.setToolTip("放大预览")
        self.preview_button.setIconSize(self._thumbnail_size)
        self.preview_button.setStyleSheet(f"min-height: {self._thumbnail_size.height()}px;")
        self.preview_button.clicked.connect(self._show_preview)
        self.replace_button = button("")
        self.replace_button.setAccessibleName(title)
        self.replace_button.clicked.connect(self._pick)
        self._preview_error = label("无法预览", "muted")
        self.setFocusProxy(self.replace_button)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.preview_button, 1)
        layout.addWidget(self._preview_error, 1)
        layout.addWidget(self.replace_button)
        self.clear()

    def clear(self) -> None:
        self._close_preview()
        previous = self.property("selected")
        self.setProperty("selected", None)
        self.preview_button.setIcon(QIcon())
        self.preview_button.hide()
        self._preview_error.hide()
        self.replace_button.setText("选择或拖入图片…")
        if previous:
            self.selection_changed.emit("")

    def _pick(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self, self.accessibleName(), "", "图片 (*.jpg *.jpeg *.png)"
        )
        if filename:
            self._select(filename)

    def _select(self, filename: str) -> None:
        self._close_preview()
        thumbnail = self._scaled_preview(filename, self._thumbnail_size)
        self.setProperty("selected", filename)
        self.preview_button.setIcon(QIcon(thumbnail))
        self.preview_button.setVisible(not thumbnail.isNull())
        self._preview_error.setVisible(thumbnail.isNull())
        self.replace_button.setText("更换图片")
        self.selection_changed.emit(filename)

    def _show_preview(self) -> None:
        filename = self.property("selected")
        if not filename:
            return
        if self._preview_dialog is not None:
            self._preview_dialog.raise_()
            self._preview_dialog.activateWindow()
            return
        screen = self.screen().availableGeometry()
        bounds = QSize(min(1100, int(screen.width() * 0.75)), min(800, int(screen.height() * 0.78)))
        picture = self._scaled_preview(filename, bounds, enlarge=True)

        dialog = QDialog(self, Qt.WindowType.Tool)
        dialog.setWindowTitle(f"{self.accessibleName()}预览")
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(self._preview_finished)
        layout = QVBoxLayout(dialog)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        image = label("无法读取图片，请重新选择文件。") if picture.isNull() else _PreviewPicture(picture)
        layout.addWidget(image)
        close = button("关闭")
        close.clicked.connect(dialog.close)
        layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)

        self._preview_dialog = dialog
        dialog.show()

    def _preview_finished(self) -> None:
        self._preview_dialog = None

    def _close_preview(self) -> None:
        if self._preview_dialog is not None:
            self._preview_dialog.reject()

    def _scaled_preview(self, filename: str, size: QSize, *, enlarge: bool = False) -> QPixmap:
        ratio = self.devicePixelRatioF()
        bounds = size * ratio
        reader = QImageReader(filename)
        reader.setAutoTransform(True)
        source = reader.size()
        if source.isEmpty():
            return QPixmap()
        # Bound the decode before applying EXIF orientation, which can swap the axes.
        side = max(bounds.width(), bounds.height())
        if max(source.width(), source.height()) > side:
            reader.setScaledSize(source.scaled(QSize(side, side), Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        if image.isNull():
            return QPixmap()
        if enlarge or image.width() > bounds.width() or image.height() > bounds.height():
            image = image.scaled(
                bounds, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        pixmap = QPixmap.fromImage(image)
        pixmap.setDevicePixelRatio(ratio)
        return pixmap

    def _accept_drop(self, event: QDropEvent) -> str:
        urls = event.mimeData().urls()
        filename = ""
        if (
            self.isEnabled()
            and len(urls) == 1
            and urls[0].isLocalFile()
            and event.possibleActions() & Qt.DropAction.CopyAction
        ):
            candidate = urls[0].toLocalFile()
            if Path(candidate).suffix.lower() in {".jpg", ".jpeg", ".png"}:
                filename = candidate
        if filename:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()
        return filename

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        self._accept_drop(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        self._accept_drop(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if filename := self._accept_drop(event):
            self._select(filename)


class ServiceStatus(QLabel):
    """Keep the service text readable even when the state color is indistinguishable."""

    def __init__(self, text=""):
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setContentsMargins(13, 0, 0, 0)

    def paintEvent(self, event):
        super().paintEvent(event)
        color = {
            "已连接": "#12ad82",
            "未连接": "#e08035",
            "检查失败": "#de6458",
            "连接中": "#4775ef",
            "检查中": "#4775ef",
            "等待中": "#e6a038",
        }.get(self.text(), "#aab5c8")
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(1, (self.height() - 7) // 2, 7, 7)
        painter.end()


def card(container):
    panel = QFrame()
    panel.setObjectName("card")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(18, 18, 18, 18)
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
    def wheelEvent(self, event: QWheelEvent) -> None:
        # Let the enclosing form scroll without changing the current choice.
        event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#667084" if self.isEnabled() else "#99a9b6"), 1.6))
        x, y = self.width() - 14, self.height() // 2
        painter.drawLine(x - 4, y - 2, x, y + 2)
        painter.drawLine(x, y + 2, x + 4, y - 2)
        painter.end()


class FormSpinBox(QSpinBox):
    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()


class FormTabBar(QTabBar):
    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()
