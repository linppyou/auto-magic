"""Local Hubstudio environment data, filters and read-only details."""

from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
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
from .controls import button, label, line


class FilterButton(QPushButton):
    changed = Signal()

    def __init__(self, caption):
        super().__init__(caption)
        self.setObjectName("filter")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(caption)
        self.caption = caption
        self.value = None
        self.options = None
        self.setMenu(QMenu(self))
        self.menu().triggered.connect(self._choose)
        self.setFixedWidth(116)

    def set_options(self, options):
        if self.options == options:
            return
        self.options = options
        if self.value not in options:
            self.value = None
            self.setText(self.caption)
            self.setToolTip("")
        self.setEnabled(bool(options))
        menu = self.menu()
        menu.clear()
        for value in [None, *options]:
            name = self.caption if value is None else value or "未分组"
            action = menu.addAction(name.replace("&", "&&"))
            action.setData(value)
            action.setCheckable(True)
            action.setChecked(value == self.value)

    def _choose(self, action):
        self.value = action.data()
        name = self.caption if self.value is None else self.value or "未分组"
        self.setText(
            self.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 76).replace("&", "&&")
        )
        self.setToolTip(escape(name))
        for other in self.menu().actions():
            other.setChecked(other == action)
        self.changed.emit()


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


def show_details(parent, row: Row):
    info = row.details
    dialog = QDialog(parent)
    dialog.setWindowTitle("环境详情")
    dialog.resize(520, min(620, max(420, parent.height() - 48)))
    body = QVBoxLayout(dialog)
    body.setContentsMargins(24, 22, 24, 22)
    body.setSpacing(14)
    body.addWidget(label(row.name, "title", True))
    area = QScrollArea()
    area.setWidgetResizable(True)
    content = QWidget()
    content.setObjectName("content")
    details = QGridLayout(content)
    details.setContentsMargins(0, 0, 12, 6)
    details.setVerticalSpacing(12)
    details.setHorizontalSpacing(20)
    details.setColumnStretch(1, 1)
    for index, (key, text) in enumerate(
        [
            ("环境 ID", row.code),
            ("序号", info.serial),
            ("当前状态", f"{row.state}  ·  {row.reason}"),
            ("分组", info.group or "未分组"),
            ("标签", "、".join(info.labels)),
            ("操作系统", info.system),
            ("内核版本", info.core),
            ("代理类型", info.proxy_type),
            ("最近 IP", info.ip),
            ("所在地区", info.location),
            ("最近打开", info.opened),
            ("创建时间", info.created),
            ("备注", info.remark),
        ]
    ):
        details.addWidget(label(key, "muted"), index, 0, Qt.AlignmentFlag.AlignTop)
        value = label(text or "—", wrap=True)
        value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        details.addWidget(value, index, 1)
    details.setRowStretch(details.rowCount(), 1)
    area.setWidget(content)
    body.addWidget(area)
    close = button("关闭")
    close.clicked.connect(dialog.accept)
    line(body, None, close)
    dialog.exec()
    dialog.deleteLater()


class EnvironmentCell(QStyledItemDelegate):
    """Two lines per field without allocating a QWidget for every table cell."""

    def paint(self, painter, option, index):
        painter.save()
        rect = option.rect
        painter.setClipRect(rect)
        painter.setPen(QColor("#E8EBF1"))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        if index.column() != EnvironmentTable.ACTIONS:
            title = index.data() or "—"
            subtitle = index.data(Qt.ItemDataRole.UserRole)
            text_rect = rect.adjusted(10, 0, -8, 0)
            if subtitle:
                text_rect.translate(0, -10)
            font = QFont(option.font)
            font.setPixelSize(13)
            if index.column() == 0:
                font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            color = index.data(Qt.ItemDataRole.ForegroundRole)
            painter.setPen(color.color() if color else QColor("#20283A"))
            self._draw_text(painter, text_rect, title)
            if subtitle:
                font.setWeight(QFont.Weight.Normal)
                font.setPixelSize(12)
                painter.setFont(font)
                painter.setPen(QColor("#68748A"))
                self._draw_text(painter, text_rect.translated(0, 21), subtitle)
        painter.restore()

    @staticmethod
    def _draw_text(painter, rect, text):
        value = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, value)


class EnvironmentTable(QTableWidget):
    action_requested = Signal(object)
    task_requested = Signal(object)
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
        ]
        super().__init__(0, len(headers))
        self.setHorizontalHeaderLabels(headers)
        self.setItemDelegate(EnvironmentCell(self))
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(62)
        self.setShowGrid(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        header = self.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.moveSection(self.ACTIONS, len(headers) - 1)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        for column, width in [(1, 126), (2, 90), (3, 158), (4, 180), (5, 104), (6, 116)]:
            self.setColumnWidth(column, width)
        self.cellDoubleClicked.connect(self._details)
        self.rows = []
        self._controls = []
        self._busy = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self.viewport().width()
        # At smaller widths these fields remain accessible via 详情.
        for column, minimum in [(3, 702), (5, 806), (6, 922), (7, 1070)]:
            self.setColumnHidden(column, width < minimum)

    def _details(self, index, column):
        if column != self.ACTIONS:
            show_details(self, self.rows[index])

    def display(self, visible: list[Row], busy: bool):
        # Polling must not disturb focus, scroll position or an in-flight click.
        if visible == self.rows and busy == self._busy:
            return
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
        name = f"#{info.serial}  {row.name}" if info.serial else row.name
        opened = info.opened.split(maxsplit=1)
        columns = {
            0: (name, row.code),
            1: (info.group or "未分组", " · ".join(info.labels)),
            2: ("●  " + row.state, ""),
            3: (info.ip, info.location),
            5: (f"v{info.core}" if info.core else "", info.proxy_type),
            6: (opened[0] if opened else "", opened[1] if len(opened) > 1 else ""),
            7: (info.remark, ""),
        }
        for column, (title, subtitle) in columns.items():
            item = QTableWidgetItem(title.replace("\n", " ") or "—")
            item.setData(Qt.ItemDataRole.UserRole, subtitle)
            tooltip = row.reason if column == 2 else "\n".join(filter(None, (title, subtitle)))
            item.setToolTip(escape(tooltip))
            if column == 2:
                color = {"已打开": "#07815E", "已关闭": "#69758A", "使用中": "#3056DB"}
                item.setForeground(QColor(color.get(row.state, "#A35B0A")))
            self.setItem(index, column, item)

        cell = QWidget()
        layout = QHBoxLayout(cell)
        layout.setContentsMargins(2, 0, 5, 1)
        layout.setSpacing(2)
        action = button(row.action or "不可用")
        action.setObjectName("row")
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
        details = button("详情")
        details.setObjectName("link")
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
