"""Searchable HubStudio environment selection shared by the task forms."""

from html import escape

from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QPoint, QSignalBlocker, QSize, Qt
from PySide6.QtGui import QColor, QFont, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QLineEdit,
    QListView,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
)

from ..hubstudio.api import Row
from .controls import Choice, icon, input_box, label, line
from .environments import matches


def _caption(row: Row) -> str:
    return f"#{row.details.serial}  {row.name}" if row.details.serial else row.name


def _details(row: Row) -> str:
    info = row.details
    parts = [f"ID {row.code}", info.group or "未分组", info.ip, "、".join(info.labels), info.remark]
    return "  ·  ".join(part.replace("\n", " ") for part in parts if part)


def _rank(row: Row, query: str) -> int:
    if row.code == query:
        return 0
    if row.details.serial == query:
        return 1
    if row.name.casefold() == query:
        return 2
    if query in (row.details.group.casefold(), row.details.ip):
        return 3
    if row.code.startswith(query) or row.name.casefold().startswith(query):
        return 4
    return 5


class _Results(QAbstractListModel):
    """Only materialize the display data for visible rows."""

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def update(self, rows, query):
        query = query.strip().casefold()
        terms = query.split()
        if terms:
            rows = [
                row
                for row in rows
                if all(
                    row.details.serial.casefold().startswith(term[1:])
                    if term.startswith("#")
                    else matches(row, term)
                    for term in terms
                )
            ]
            rows.sort(key=lambda row: _rank(row, query.removeprefix("#")))
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return _caption(row)
        if role == Qt.ItemDataRole.UserRole:
            return row.code
        if role == Qt.ItemDataRole.ToolTipRole:
            return escape(f"{_caption(row)}\n{_details(row)}")
        if role == Qt.ItemDataRole.AccessibleTextRole:
            return f"{_caption(row)} {_details(row)}"
        return None


class _ResultDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(0, 56)

    def paint(self, painter, option, index):
        row = index.model().rows[index.row()]
        painter.save()
        rect = option.rect
        selected = option.state & QStyle.StateFlag.State_Selected
        if selected:
            painter.fillRect(rect, QColor("#eaf0ff"))
        elif option.state & QStyle.StateFlag.State_MouseOver:
            painter.fillRect(rect, QColor("#f5f7fb"))
        area = rect.adjusted(10, 0, -10, 0)
        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold)
        font.setPixelSize(14)
        painter.setFont(font)
        painter.setPen(QColor("#2449e6" if selected else "#192131"))
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        title = painter.fontMetrics().elidedText(
            _caption(row), Qt.TextElideMode.ElideMiddle, area.width()
        )
        painter.drawText(area.translated(0, -10), align, title)
        font.setWeight(QFont.Weight.Normal)
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(QColor("#59657b"))
        subtitle = painter.fontMetrics().elidedText(
            _details(row), Qt.TextElideMode.ElideRight, area.width()
        )
        painter.drawText(area.translated(0, 11), align, subtitle)
        painter.restore()


class EnvironmentPicker(Choice):
    """Keep the selected environment independent of the live search and highlighted result."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[Row] = []
        self.setAccessibleName("HubStudio 环境")
        self.setPlaceholderText("搜索环境名称或 ID")
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(8)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.popup = QFrame(self, Qt.WindowType.Popup)
        self.popup.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        self.popup.setObjectName("environmentPickerPopup")
        self.popup.setStyleSheet("""
            QFrame#environmentPickerPopup { background:white; border:1px solid #d9dfe9; border-radius:8px; }
            QListView { background:white; border:none; padding:0; }
        """)
        layout = QVBoxLayout(self.popup)
        layout.setContentsMargins(9, 9, 9, 8)
        layout.setSpacing(6)
        self.search = input_box("搜索名称、ID、序号、分组、IP 或备注")
        self.search.setAccessibleName("搜索可用环境")
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.installEventFilter(self)
        self.summary = label("", "muted")
        line(layout, self.search, self.summary)
        self.results = QListView()
        self.results.setAccessibleName("可用环境")
        self.results.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.results.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.setUniformItemSizes(True)
        self.results.setMouseTracking(True)
        self.results.setCursor(Qt.CursorShape.PointingHandCursor)
        self._results = _Results(self.results)
        self.results.setModel(self._results)
        self.results.setItemDelegate(_ResultDelegate(self.results))
        layout.addWidget(self.results)
        self.empty = label("", "muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty, 1)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(lambda: self._pick(self.results.currentIndex()))
        self.results.clicked.connect(self._pick)
        self.currentIndexChanged.connect(self._tooltip)

    def initStyleOption(self, option):
        super().initStyleOption(option)
        index = self.currentIndex()
        if not 0 <= index < len(self._rows):
            return
        row = self._rows[index]
        metrics = option.fontMetrics
        suffix = f" · {row.code}"
        edit = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, self
        )
        room = edit.width() - metrics.horizontalAdvance(suffix) - 2
        if row.name == row.code or room < metrics.horizontalAdvance(row.name[:1] + "…"):
            option.currentText = row.code
            return
        name = metrics.elidedText(row.name, Qt.TextElideMode.ElideMiddle, room)
        option.currentText = name + suffix if name != "…" else row.code

    def set_rows(self, rows):
        available = [row for row in rows if row.action == "打开" and row.state == "已关闭"]
        if available == self._rows:
            return
        code = self.currentData()
        old = self.currentIndex()
        self._rows = available
        with QSignalBlocker(self):
            self.clear()
            for row in available:
                self.addItem(f"{row.name} · {row.code}", row.code)
            self.setCurrentIndex(self.findData(code) if code else -1)
        if old != self.currentIndex():
            self.currentIndexChanged.emit(self.currentIndex())
        self._tooltip()
        if self.popup.isVisible():
            self._filter(self.search.text(), self.results.currentIndex().data(Qt.ItemDataRole.UserRole))

    def _tooltip(self):
        index = self.currentIndex()
        if not 0 <= index < len(self._rows):
            self.setToolTip("")
            return
        row = self._rows[index]
        self.setToolTip(escape(f"{_caption(row)}\n{_details(row)}"))

    def _filter(self, query, highlighted=None):
        self._results.update(self._rows, query)
        count = len(self._results.rows)
        self.summary.setText(f"{count} / {len(self._rows)}")
        self.results.setVisible(bool(count))
        self.empty.setVisible(not count)
        self.empty.setText("没有匹配的可用环境" if self._rows else "暂无已关闭的可用环境")
        index = next((i for i, row in enumerate(self._results.rows) if row.code == highlighted), -1)
        if highlighted is None and query.strip() and count:
            index = 0
        self.results.setCurrentIndex(self._results.index(index))
        if index < 0:
            self.results.scrollToTop()

    def _pick(self, index):
        if not index.isValid() or not self.isEnabled():
            return
        source = self.findData(index.data(Qt.ItemDataRole.UserRole))
        if source >= 0:
            self.setCurrentIndex(source)
            self.hidePopup()

    def showPopup(self):
        if not self.isEnabled():
            return
        with QSignalBlocker(self.search):
            self.search.clear()
        self._filter("", self.currentData())
        screen = self.screen().availableGeometry()
        origin = self.mapToGlobal(QPoint())
        bottom = origin.y() + self.height() + 4
        above, below = origin.y() - screen.top() - 4, screen.bottom() - bottom
        width = min(max(self.width(), 472), screen.width())
        height = min(62 + min(6, max(len(self._rows), 1)) * 56, max(above, below))
        left = max(screen.left(), min(origin.x(), screen.right() - width + 1))
        top = bottom if below >= height else origin.y() - height - 4
        self.popup.setGeometry(left, top, width, height)
        self.popup.show()
        if self.results.currentIndex().isValid():
            self.results.scrollTo(
                self.results.currentIndex(), QAbstractItemView.ScrollHint.PositionAtCenter
            )
        self.search.setFocus(Qt.FocusReason.PopupFocusReason)

    def hidePopup(self):
        self.popup.hide()
        super().hidePopup()

    def wheelEvent(self, event):
        # Scrolling a long task form must not change the selected account.
        event.ignore()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Paste):
            self.showPopup()
            self.search.paste()
        elif event.key() in (
            Qt.Key.Key_Down,
            Qt.Key.Key_Up,
            Qt.Key.Key_Space,
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
        ):
            self.showPopup()
        elif event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.setCurrentIndex(-1)
        elif event.text() and event.text().isprintable():
            self.showPopup()
            self.search.setText(event.text())
        else:
            super().keyPressEvent(event)

    def eventFilter(self, obj, event):
        if obj is self.search and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.hidePopup()
                return True
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
                self.results.keyPressEvent(event)
                return True
        return super().eventFilter(obj, event)
