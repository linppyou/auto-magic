"""The local workflow view. Only the current result contains form values."""

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHeaderView,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
)

from .. import workflows
from .views import button, card, form_row, input_box, label, line


class Choice(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#526e80" if self.isEnabled() else "#99a9b6"), 1.6))
        x, y = self.width() - 14, self.height() // 2
        painter.drawLine(x - 4, y - 2, x, y + 2)
        painter.drawLine(x, y + 2, x + 4, y - 2)
        painter.end()


class WorkflowView:
    def __init__(self, body):
        setup = card(body)
        self.refresh = button("刷新环境")
        line(setup, label("运行配置", "title"), None, self.refresh)
        self.environment = Choice()
        self.environment.setAccessibleName("浏览器环境")
        self.environment.setPlaceholderText("请选择已关闭的环境")
        self.environment.setMinimumContentsLength(12)
        self.environment.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.flow = Choice()
        self.flow.setAccessibleName("工作流")
        for key, name in workflows.FLOWS.items():
            self.flow.addItem(f"{name}  ·  v{workflows.FLOW_VERSION}", key)
        form_row(setup, [("浏览器环境", self.environment), ("工作流", self.flow)])
        self.key = input_box("例如 AM-1001")
        self.name = input_box("仅使用虚构名称")
        self.key.setAccessibleName("测试编号")
        self.name.setAccessibleName("演示名称")
        self.group = Choice()
        self.group.setAccessibleName("演示分组")
        self.group.setPlaceholderText("无需分组")
        self.group.addItems(workflows.GROUPS)
        self.group.setMinimumWidth(106)
        form_row(setup, [("测试编号", self.key), ("演示名称", self.name), ("演示分组", self.group)])
        self.hint = label("", "muted", True)
        self.run = button("运行工作流", True)
        self.run.setFixedWidth(138)
        self.cancel = button("取消等待")
        self.cancel.hide()
        line(setup, self.hint, self.run, self.cancel)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.hide()
        setup.addWidget(self.busy)
        self.status = label("等待运行", "title")
        self.details = label("运行结束后会在这里显示插件返回的实际字段。", "muted", True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.duration = label("", "muted")
        result = card(body)
        line(result, self.status, None, self.duration)
        result.addWidget(self.details)
        self.recent = QTableWidget(0, 5)
        self.recent.setHorizontalHeaderLabels(["开始时间", "环境 ID", "工作流", "运行编号", "结果"])
        self.recent.verticalHeader().hide()
        self.recent.verticalHeader().setDefaultSectionSize(38)
        self.recent.setShowGrid(False)
        self.recent.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.recent.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.recent.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.recent.horizontalHeader().setMinimumSectionSize(104)
        self.recent.setMinimumHeight(128)
        self.recent.setMaximumHeight(252)
        history = card(body)
        line(history, label("最近运行", "title"), None, label("双击记录查看步骤", "muted"))
        self.empty = label("还没有运行记录", "muted")
        history.addWidget(self.empty)
        history.addWidget(self.recent)
        body.addStretch()
        self.rows = []
        self.available = False
        self.locked = False
        self.refreshing = False
        self.problem = ""
        self.environment.currentIndexChanged.connect(self.update)
        self.flow.currentIndexChanged.connect(self.update)
        self.update()

    def sync(self, rows, ready, locked, refreshing, problem):
        if self.rows != rows:
            self.rows = list(rows)
            selected = self.environment.currentData()
            self.environment.blockSignals(True)
            self.environment.clear()
            for row in rows:
                if row.action == "打开":
                    self.environment.addItem(f"{row.name}  ·  {row.code}", row.code)
            self.environment.setCurrentIndex(self.environment.findData(selected) if selected else -1)
            self.environment.blockSignals(False)
        self.available, self.locked = ready, locked
        self.refreshing, self.problem = refreshing, problem
        self.update()

    def update(self):
        grouped = self.flow.currentData() == "grouped"
        for field in (self.environment, self.flow, self.key, self.name):
            field.setEnabled(not self.locked)
        self.refresh.setEnabled(not self.locked and not self.refreshing)
        self.group.setEnabled(grouped and not self.locked)
        if not grouped:
            self.group.setCurrentIndex(-1)
        elif self.group.currentIndex() < 0:
            self.group.setCurrentIndex(0)
        self.run.setEnabled(
            not self.locked
            and not self.refreshing
            and self.available
            and bool(self.environment.currentData())
        )
        if self.problem:
            hint = self.problem
        elif not self.available:
            hint = "正在等待 Hubstudio 环境列表，请确认本机已登录。"
        elif not self.environment.count():
            hint = "没有空闲环境，请先关闭目标环境并刷新。"
        elif grouped:
            hint = "分组将加在名称前，例如【体验组】小林。"
        else:
            hint = "原样填写编号和名称，完成后自动关闭本次环境。"
        self.hint.setText(hint)

    def request(self):
        return workflows.Request(
            self.environment.currentData() or "",
            self.flow.currentData() or "",
            self.key.text().strip(),
            self.name.text().strip(),
            self.group.currentText() if self.flow.currentData() == "grouped" else "",
        )

    def started(self, request):
        self.busy.show()
        self.cancel.setEnabled(True)
        self.cancel.show()
        self.status.setText("准备运行")
        self.duration.clear()
        self.details.setText(
            f"{workflows.FLOWS[request.workflow_id]}  ·  环境 {request.code}  ·  {request.run_id[:8]}"
        )

    def error(self, text):
        self.busy.hide()
        self.cancel.hide()
        self.status.setText("未完成运行")
        self.duration.clear()
        self.details.setText(text)

    def finished(self, result):
        self.busy.hide()
        self.cancel.hide()
        self.duration.setText(f"{result.elapsed:.1f} 秒")
        title = workflows.OUTCOMES[result.outcome]
        if result.cleanup:
            title += "  ·  环境需检查"
        self.status.setText(title)
        message = [
            f"{workflows.FLOWS[result.workflow_id]}  ·  环境 {result.code}  ·  {result.run_id[:8]}"
        ]
        if result.fields:
            message.append(
                f"编号  {result.fields['business_key']}     名称  {result.fields['display_name']}"
            )
        message.append(result.detail)
        if result.cleanup:
            message.append(result.cleanup)
        self.details.setText("\n".join(message))

    def show_history(self, rows):
        self.empty.setVisible(not rows)
        self.recent.setVisible(bool(rows))
        self.recent.setRowCount(len(rows))
        for i, row in enumerate(rows):
            title = workflows.OUTCOMES.get(row["outcome"], "待核实")
            if row["needs_check"]:
                title += " · 需检查"
            cells = (
                datetime.fromtimestamp(row["started"]).strftime("%m-%d %H:%M"),
                row["container_code"],
                workflows.FLOWS.get(row["workflow_id"], "旧版流程"),
                row["run_id"][:8],
                title,
            )
            for j, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(row["run_id"] if j == 3 else text)
                self.recent.setItem(i, j, item)
