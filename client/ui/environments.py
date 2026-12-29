"""Local HubStudio environment data, filters, clipboard and read-only details."""

from html import escape

from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QKeySequence, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..hubstudio.api import Row
from .controls import button, icon, label, line


class FilterButton(QPushButton):
    changed = Signal()

    def __init__(self, caption, glyph=None):
        super().__init__(caption)
        self.setObjectName("filter")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(caption)
        if glyph:
            self.setIcon(icon(glyph))
        self._symbol = self.icon()
        self.caption = caption
        self.value = None
        self.options = None
        self.setMenu(QMenu(self))
        self.menu().triggered.connect(self._choose)
        self.setFixedSize(124, 38)

    def set_compact(self, compact):
        width = 102 if compact else 124
        if self.width() != width:
            self.setFixedWidth(width)
            self.setIcon(QIcon() if compact else self._symbol)

    def set_options(self, options):
        if self.options == options:
            return
        self.options = options
        if self.value not in options:
            self._set_value(None)
        self.setEnabled(bool(options))
        menu = self.menu()
        menu.clear()
        for value in [None, *options]:
            name = self.caption if value is None else value or "未分组"
            action = menu.addAction(name.replace("&", "&&"))
            action.setData(value)
            action.setCheckable(True)
            action.setChecked(value == self.value)

    def _set_value(self, value):
        self.value = value
        name = self.caption if value is None else value or "未分组"
        self.setText(
            self.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 65).replace("&", "&&")
        )
        self.setToolTip(escape(name) if value is not None else "")
        self.setProperty("active", value is not None)
        self.style().unpolish(self)
        self.style().polish(self)

    def _choose(self, action):
        self._set_value(action.data())
        for other in self.menu().actions():
            other.setChecked(other == action)
        self.changed.emit()

    def reset(self):
        self._set_value(None)
        for action in self.menu().actions():
            action.setChecked(action.data() is None)


def matches(row: Row, text: str) -> bool:
    info = row.details
    return any(
        text in value.casefold()
        for value in (
            row.name,
            row.code,
            info.serial,
            info.group,
            *info.labels,
            info.ip,
            info.location,
            info.remark,
            info.core,
            info.system,
            info.proxy_type,
        )
    )


# The two lines in a cell can represent different fields. Keep values independent
# of the rendered text (elision, status dots, version prefixes and line wrapping).
FIELDS = {
    0: ("环境名称", "环境 ID"),
    1: ("分组", "标签"),
    2: ("状态",),
    3: ("最近 IP", "所在地区"),
    5: ("内核版本", "代理类型"),
    6: ("最近打开",),
    7: ("备注",),
    8: ("序号",),
}


def row_values(row: Row) -> dict[str, str]:
    info = row.details
    return {
        "环境名称": row.name,
        "环境 ID": row.code,
        "序号": info.serial,
        "分组": info.group or "未分组",
        "标签": "、".join(info.labels),
        "状态": row.state,
        "最近 IP": info.ip,
        "所在地区": info.location,
        "内核版本": info.core,
        "代理类型": info.proxy_type,
        "最近打开": info.opened,
        "备注": info.remark,
        "操作系统": info.system,
        "创建时间": info.created,
    }


class _DetailValue(QLabel):
    copied = Signal()

    def __init__(self, text):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setText(text or "—")
        self.setWordWrap(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        if text:
            self.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
                | Qt.TextInteractionFlag.TextSelectableByKeyboard
            )

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and self.hasSelectedText():
            QApplication.clipboard().setText(self.selectedText().replace("\u2029", "\n"))
            self.copied.emit()


def show_details(parent, row: Row):
    dialog = QDialog(parent)
    dialog.setWindowTitle("环境详情")
    dialog.resize(548, min(730, max(420, parent.height() - 48)))
    body = QVBoxLayout(dialog)
    body.setContentsMargins(24, 22, 24, 22)
    body.setSpacing(14)
    body.addWidget(label("环境详情", "title"))
    area = QScrollArea()
    area.setWidgetResizable(True)
    content = QWidget()
    content.setObjectName("content")
    details = QGridLayout(content)
    details.setContentsMargins(0, 0, 12, 6)
    details.setVerticalSpacing(14)
    details.setHorizontalSpacing(20)
    details.setColumnStretch(1, 1)
    notice = label("已复制所选文字", "copied")
    notice.hide()
    timer = QTimer(dialog)
    timer.setSingleShot(True)
    timer.setInterval(1800)
    timer.timeout.connect(notice.hide)
    for index, (key, text) in enumerate(row_values(row).items()):
        details.addWidget(label(key, "muted"), index, 0, Qt.AlignmentFlag.AlignTop)
        value = _DetailValue(text)
        value.copied.connect(notice.show)
        value.copied.connect(timer.start)
        details.addWidget(value, index, 1)
    if row.reason:
        details.addWidget(label(row.reason, "feedback", True), details.rowCount(), 0, 1, 2)
    details.setRowStretch(details.rowCount(), 1)
    area.setWidget(content)
    body.addWidget(area)
    close = button("关闭")
    close.clicked.connect(dialog.accept)
    line(body, notice, None, close)
    dialog.exec()
    dialog.deleteLater()


_WARNING = ("#fff3df", "#9c590a", "#e99319")
_STATUS = {
    "已打开": ("#e2f7ef", "#08795c", "#14aa80"),
    "已关闭": ("#eff2f7", "#59677e", "#8b99ae"),
    "使用中": ("#ecebff", "#6250c6", "#8067ed"),
    "启动中": ("#e6efff", "#2f58ba", "#4978ef"),
    "关闭中": ("#e6efff", "#2f58ba", "#4978ef"),
}
_PLATFORMS = {
    "Windows": ("desktop", "#eaf0ff", "#3965e8"),
    "macOS": ("laptop", "#f0ecff", "#7456d3"),
    "Android": ("mobile", "#e1f7f1", "#078a76"),
    "iPhone": ("mobile", "#f0ecff", "#7456d3"),
    "iPad": ("mobile", "#f0ecff", "#7456d3"),
    "": ("globe", "#eaf3fa", "#3576a5"),
}


class EnvironmentCell(QStyledItemDelegate):
    """Paint the list and position the native text selection on the same baseline."""

    def __init__(self, table):
        super().__init__(table)
        self.table = table
        self.platforms = {
            os: (icon(glyph, tint), QColor(bg)) for os, (glyph, bg, tint) in _PLATFORMS.items()
        }

    @staticmethod
    def text_rect(rect, column, two_lines, part):
        left = 12
        if column == 0 and rect.width() >= 195:
            left = 57
        elif column == 2:
            left = 31
        center = rect.center().y()
        if two_lines:
            center += 11 if part else -11
        return QRect(rect.x() + left, center - 10, rect.width() - left - 6, 22)

    @staticmethod
    def appearance(column, part, text):
        if column == 2:
            return 12, 500, _STATUS.get(text, _WARNING)[1]
        if part:
            return 12, 400, "#697993"
        if column == 0:
            return 14, 600, "#1d2c45"
        if column == 8:
            return 12, 400, "#667790"
        return 13, 400, "#1d2c45" if text else "#667790"

    def paint(self, painter, option, index):
        painter.save()
        rect = option.rect
        painter.setClipRect(rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        column = index.column()
        painter.fillRect(rect, QColor("#f7faff" if index.row() == self.table.hovered else "#ffffff"))
        painter.fillRect(rect.left(), rect.bottom(), rect.width(), 1, QColor("#e9edf4"))
        if column != EnvironmentTable.ACTIONS:
            title = index.data()
            subtitle = index.data(Qt.ItemDataRole.UserRole)
            if column == 0 and rect.width() >= 195:
                system = index.data(Qt.ItemDataRole.UserRole + 1)
                glyph, color = self.platforms.get(system, self.platforms[""])
                tile = QRect(rect.x() + 12, rect.center().y() - 17, 34, 34)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawRoundedRect(tile, 9, 9)
                glyph.paint(painter, tile.adjusted(7, 7, -7, -7))
            for part, text in enumerate((title, subtitle) if subtitle else (title,)):
                size, weight, ink = self.appearance(column, part, text)
                font = QFont(option.font)
                font.setPixelSize(size)
                font.setWeight(QFont.Weight(weight))
                painter.setFont(font)
                if column == 2:
                    self._status(painter, rect, title)
                if self.table.active_text == (index.row(), column, part):
                    continue
                area = self.text_rect(rect, column, bool(subtitle), part)
                display = text.replace("\n", " ").replace("\r", " ").replace("\t", " ") or "—"
                display = painter.fontMetrics().elidedText(
                    display, Qt.TextElideMode.ElideRight, area.width()
                )
                painter.setPen(QColor(ink))
                painter.drawText(
                    area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, display
                )
        painter.restore()

    @staticmethod
    def _status(painter, rect, text):
        bg, _, dot = _STATUS.get(text, _WARNING)
        width = painter.fontMetrics().horizontalAdvance(text) + 30
        pill = QRect(rect.x() + 10, rect.center().y() - 12, width, 25)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(pill, 12, 12)
        painter.setBrush(QColor(dot))
        painter.drawEllipse(pill.x() + 9, pill.y() + 9, 7, 7)


class EnvironmentTable(QTableWidget):
    action_requested = Signal(object)
    task_requested = Signal(object)
    copied = Signal()
    ACTIONS = 4

    def __init__(self):
        headers = [
            "环境名称 / ID",
            "分组 / 标签",
            "状态",
            "最近 IP / 地区",
            "操作",
            "内核 / 代理",
            "最近打开",
            "备注",
            "序号",
        ]
        super().__init__(0, len(headers))
        self.setAccessibleName("浏览器环境列表")
        self.setHorizontalHeaderLabels(headers)
        self.active_text = None
        self._selector = None
        self._anchor = None
        self.hovered = -1
        self.cells = EnvironmentCell(self)
        self.setItemDelegate(self.cells)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(64)
        self.setShowGrid(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.setMouseTracking(True)
        self.setAccessibleDescription("拖选文字后松开鼠标即可复制")
        header = self.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setHighlightSections(False)
        header.setFixedHeight(40)
        header.moveSection(header.visualIndex(8), 0)
        header.moveSection(header.visualIndex(self.ACTIONS), len(headers) - 1)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in [(1, 116), (2, 100), (3, 142), (4, 184), (5, 94), (6, 109), (8, 60)]:
            self.setColumnWidth(column, width)
        self.cellDoubleClicked.connect(self._details)
        self.rows = []
        self._controls = []
        self._busy = False

    def resizeEvent(self, event):
        self._clear_selection()
        super().resizeEvent(event)
        width = self.width()
        # Hidden fields remain available in the details dialog.
        for column, minimum in [(3, 770), (5, 865), (6, 1005), (8, 636), (7, 1140)]:
            self.setColumnHidden(column, width < minimum)
        if width >= 1140:
            self.setColumnWidth(7, max(125, (width - 900) // 2))

    def _details(self, index, column):
        if column != self.ACTIONS:
            show_details(self, self.rows[index])

    def _hit(self, point):
        index = self.indexAt(point)
        if not index.isValid() or index.column() not in FIELDS:
            return None
        rect = self.visualRect(index)
        subtitle = index.data(Qt.ItemDataRole.UserRole)
        part = int(bool(subtitle) and point.y() > rect.center().y())
        area = self.cells.text_rect(rect, index.column(), bool(subtitle), part)
        text = subtitle if part else index.data()
        if not text or point.x() < area.left() - 8:
            return None
        return (index.row(), index.column(), part), area, text

    def _clear_selection(self):
        if self.active_text is not None:
            self.active_text = None
            self._anchor = None
            self._selector.hide()
            self._selector.clear()
            self.viewport().update()

    def _begin_selection(self, hit, point):
        # A single read-only editor gives all visible values native Unicode cursor
        # positioning and horizontal scrolling without a widget per table cell.
        if self._selector is None:
            self._selector = QLineEdit(self.viewport())
            self._selector.setReadOnly(True)
            self._selector.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._selector.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self._selector.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.active_text, area, text = hit
        _, column, part = self.active_text
        size, weight, ink = self.cells.appearance(column, part, text)
        editor = self._selector
        editor.setStyleSheet(f"""
            QLineEdit:read-only {{ background: transparent; border: none; padding: 0;
                border-radius: 0; min-height: 0; font-size: {size}px; font-weight: {weight};
                color: {ink}; selection-background-color: #315af2; selection-color: white; }}
        """)
        editor.setGeometry(area.adjusted(-2, 0, 2, 0))
        editor.setText(text)
        editor.setCursorPosition(0)
        editor.show()
        editor.raise_()
        # QLineEdit recalculates its horizontal scroll offset during painting.
        # Reset it before mapping a click after selecting a long, clipped value.
        editor.repaint()
        self._press_x = point.x()
        self._anchor = editor.cursorPositionAt(point - editor.pos())
        editor.setCursorPosition(self._anchor)
        self.viewport().update()

    def _select_to(self, point):
        editor = self._selector
        local = point - editor.pos()
        if local.x() >= editor.width():
            editor.end(False)
            end = editor.cursorPosition()
        elif local.x() <= 0:
            end = 0
        else:
            end = editor.cursorPositionAt(local)
        editor.setSelection(self._anchor, end - self._anchor)

    def _copy_selection(self):
        if self.active_text and self._selector.hasSelectedText():
            self._selector.copy()
            self.copied.emit()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._clear_selection()
            point = event.position().toPoint()
            hit = self._hit(point)
            if hit:
                self._begin_selection(hit, point)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        point = event.position().toPoint()
        if self._anchor is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._select_to(point)
            return
        hit = self._hit(point)
        row = self.rowAt(point.y())
        if row != self.hovered:
            self.hovered = row
            self.viewport().update()
        self.viewport().setCursor(Qt.CursorShape.IBeamCursor if hit else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._anchor is not None and event.button() == Qt.MouseButton.LeftButton:
            point = event.position().toPoint()
            if point.x() != self._press_x:
                self._select_to(point)
            else:
                self._selector.deselect()
            self._anchor = None
            if self._selector.hasSelectedText():
                self._copy_selection()
            else:
                self._clear_selection()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        self._clear_selection()
        super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event):
        self.hovered = -1
        self.viewport().update()
        super().leaveEvent(event)

    def scrollContentsBy(self, dx, dy):
        self.hovered = -1
        self._clear_selection()
        super().scrollContentsBy(dx, dy)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            self._copy_selection()
            return
        if event.key() in (
            Qt.Key.Key_Escape,
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
            Qt.Key.Key_Up,
            Qt.Key.Key_Down,
        ):
            self._clear_selection()
        super().keyPressEvent(event)

    def display(self, visible: list[Row], busy: bool):
        # Polling must not disturb focus, scroll position or an in-flight click.
        if visible == self.rows and busy == self._busy:
            return
        if self.active_text:
            index, column, part = self.active_text
            fields = FIELDS[column]
            field = fields[min(part, len(fields) - 1)]
            if (
                index >= len(visible)
                or visible[index].code != self.rows[index].code
                or row_values(visible[index])[field] != row_values(self.rows[index])[field]
            ):
                self._clear_selection()
        self.hovered = -1
        for index in range(len(visible), len(self.rows)):
            self.cellWidget(index, self.ACTIONS).hide()
        self.setRowCount(len(visible))
        self._controls = self._controls[: len(visible)]
        for index, row in enumerate(visible):
            if index >= len(self.rows) or row != self.rows[index]:
                self._set_row(index, row)
            for control in self._controls[index]:
                control.setEnabled(bool(row.action) and not busy)
        self.rows = visible
        self._busy = busy

    def _set_row(self, index, row):
        info = row.details
        opened = info.opened.split(maxsplit=1)
        values = row_values(row)
        for column, fields in FIELDS.items():
            title = values[fields[0]]
            subtitle = values[fields[1]] if len(fields) == 2 else ""
            if column == 6 and opened:
                title = opened[0]
                subtitle = opened[1] if len(opened) > 1 else ""
            if column == 5 and title:
                title = "v" + title
            item = QTableWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, subtitle)
            if column == 0:
                item.setData(Qt.ItemDataRole.UserRole + 1, info.system)
            tooltip = row.reason if column == 2 else "\n".join(filter(None, (title, subtitle)))
            if column == 0:
                tooltip = "\n".join(filter(None, (tooltip, info.serial, info.system)))
            item.setToolTip(escape(tooltip))
            self.setItem(index, column, item)

        cell = QWidget()
        layout = QHBoxLayout(cell)
        # QTableWidget::item already adds horizontal padding to the cell widget.
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        action = button(row.action or "不可用")
        action.setObjectName("row")
        action.setProperty("closing", row.action == "关闭")
        action.setFixedSize(54, 30)
        action.setToolTip(row.reason)
        action.setAccessibleName((row.action or "不可用") + " " + row.name)
        action.clicked.connect(lambda: self.action_requested.emit(row))
        layout.addWidget(action)
        controls = [action]
        if row.action == "打开" and row.state == "已关闭":
            use = button("填入任务")
            use.setObjectName("link")
            use.setAccessibleName("填入 Google Ads 任务 " + row.name)
            use.setToolTip("在 Google Ads 单条任务中选用此环境")
            use.clicked.connect(lambda: self.task_requested.emit(row))
            layout.addWidget(use)
            controls.append(use)
        else:
            layout.addStretch()
        details = button("详情")
        details.setObjectName("detail")
        details.setAccessibleName("详情 " + row.name)
        details.clicked.connect(lambda: show_details(self, row))
        layout.addWidget(details)
        previous = self.cellWidget(index, self.ACTIONS)
        if previous:
            previous.hide()
        self.setCellWidget(index, self.ACTIONS, cell)
        if index == len(self._controls):
            self._controls.append(controls)
        else:
            self._controls[index] = controls
