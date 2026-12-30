"""Desktop import preview, live queue and local execution timelines."""

import sqlite3
from collections import Counter
from datetime import datetime

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QPlainTextEdit,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
)

from contracts.ads_catalog import WORKFLOW_ID
from contracts.tasks import MAX_CONCURRENCY, TaskEvent

from .. import ads_log, workflows
from ..ads_inputs import MODES
from ..tasks import journal
from ..tasks.resources import REASONS
from .controls import Choice, FormSpinBox, button, card, label, line

WORKFLOW_NAMES = {**workflows.FLOWS, WORKFLOW_ID: "Google Ads 开户与验证"}
ERRORS = {
    "BUNDLE": "插件校验失败",
    "AUTHORIZATION": "授权或环境检查未通过",
    "OPEN": "环境启动失败",
    "CONNECT": "插件连接失败",
    "EXECUTION": "插件执行失败",
    "UNCONFIRMED": "插件回传未确认",
    "MISMATCH": "回传不匹配",
    "CLEANUP": "环境释放待核实",
    "INTERNAL": "执行中断",
    "INTERRUPTED": "客户端中断，未自动重试",
    "CANCELLED": "启动前取消",
    "RESOURCE_TIMEOUT": "资源等待超时",
}


def table(headers):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.verticalHeader().hide()
    widget.verticalHeader().setDefaultSectionSize(38)
    widget.setShowGrid(False)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.horizontalHeader().setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    widget.horizontalHeader().setMinimumSectionSize(98)
    return widget


def put(widget, row, values):
    for col, value in enumerate(values):
        item = QTableWidgetItem(str(value))
        item.setToolTip(str(value))
        widget.setItem(row, col, item)


def _log_text(events, entries):
    lines = []
    finish = events[-1][0] if events and events[-1][0].step == "finish" else None
    for event, _ in events:
        if event.step == "finish" and any(row["operation"] == "finish" for row in entries):
            continue
        text = f"{journal.STEPS[event.step]}  ·  {journal.OUTCOMES[event.status]}"
        if event.error_code:
            text += f"  ·  {ERRORS[event.error_code]}"
        lines.append((event.occurred_at, text))
    previous_reason = ""
    previous_outcome = ""
    for row in entries:
        operation, detail, reason = row["operation"], row["detail"], row["reason"]
        if operation == "login.pause" and previous_outcome == "manual" and reason == previous_reason:
            continue
        parts = [ads_log.OPERATIONS.get(operation, "执行步骤")]
        if operation == "start" and detail in MODES:
            parts.append(MODES[detail])
        elif detail:
            parts.append(ads_log.LOGIN_STEPS.get(detail, journal.STEPS.get(detail, detail)))
        parts.append(ads_log.OUTCOMES.get(row["outcome"], "待核实"))
        if row["duration_ms"] is not None:
            parts.append(f"{row['duration_ms']} ms")
        if operation == "finish" and not reason and finish and finish.error_code:
            parts.append(f"{ERRORS[finish.error_code]} [{finish.error_code}]")
        text = "  ·  ".join(parts)
        if reason and (
            reason != previous_reason or previous_outcome == "waiting" and row["outcome"] == "paused"
        ):
            text += f"\n    {ads_log.reason_text(operation, reason)} [{reason}]"
        previous_reason = reason
        previous_outcome = row["outcome"]
        lines.append((datetime.fromisoformat(row["started"]), text))
    return "\n".join(
        f"{stamp.astimezone().strftime('%H:%M:%S.%f')[:-3]}  {text}"
        for stamp, text in sorted(lines, key=lambda item: item[0])
    )


def _run_title(event):
    return (
        f"{WORKFLOW_NAMES[event.workflow_id]}  ·  {event.version}\n"
        f"执行  {event.run_id}\n批次  {event.batch_id}"
    )


class _LogText(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setAccessibleName("本机执行日志")
        self.setPlaceholderText("暂无执行记录")
        self.copy_button = button("复制日志")
        self.copy_button.setEnabled(False)
        self.copy_button.clicked.connect(self._copy_log)
        self._run_id = None
        self._title = ""

    def display(self, events, entries):
        event = events[-1][0] if events else None
        run_id = event.run_id if event else None
        changed = run_id != self._run_id
        if not changed and self.textCursor().hasSelection():
            return
        text = _log_text(events, entries) if event else ""
        if not changed and text == self.toPlainText():
            return
        self._run_id = run_id
        self._title = _run_title(event) if event else ""
        self.copy_button.setEnabled(bool(text))
        self.copy_button.setText("复制日志")
        scroll = self.verticalScrollBar()
        previous = scroll.value()
        follow = changed or previous == scroll.maximum()
        self.setPlainText(text)
        scroll.setValue(scroll.maximum() if follow else previous)

    def _copy_log(self):
        QApplication.clipboard().setText(self._title + "\n" + self.toPlainText())
        self.copy_button.setText("已复制")


class AdsLogWindow(QDialog):
    """A modeless view that can stay open while the operator starts or pauses tasks."""

    def __init__(self, parent, root, owner):
        super().__init__(parent)
        self.root = root
        self.owner = owner
        self.setWindowTitle("Google Ads 执行日志")
        self.setWindowFlag(Qt.WindowType.WindowMinMaxButtonsHint)
        self.resize(min(880, max(680, parent.width() - 56)), min(620, max(430, parent.height() - 56)))
        body = QVBoxLayout(self)
        body.setContentsMargins(20, 18, 20, 18)
        body.setSpacing(12)
        self.runs = Choice()
        self.runs.setAccessibleName("选择执行记录")
        self.runs.setMinimumContentsLength(20)
        self.runs.setSizeAdjustPolicy(Choice.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.log = _LogText()
        self.status = label("", "muted", True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(12)
        toolbar.addWidget(label("执行日志", "title"))
        toolbar.addWidget(self.runs, 1)
        toolbar.addWidget(self.log.copy_button)
        body.addLayout(toolbar)
        body.addWidget(self.status)
        body.addWidget(self.log, 1)
        self.timer = QTimer(self)
        self.timer.setInterval(1500)
        self.timer.timeout.connect(self.refresh)
        self.finished.connect(self.timer.stop)
        self.runs.currentIndexChanged.connect(self._selected)
        self._pinned = None
        self._choices = []

    def open_for(self, run_id=None):
        self._pinned = run_id
        self.refresh()
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.timer.start()

    def _selected(self):
        self._pinned = self.runs.currentData()
        self.refresh()

    def refresh(self):
        try:
            rows = ads_log.recent_runs(self.root, self.owner)
            run_id = self._pinned or (rows[0]["run_id"] if rows else None)
            events = journal.timeline(self.root, run_id, ads_owner=self.owner) if run_id else []
            entries = ads_log.entries(self.root, run_id, self.owner) if events else []
        except (OSError, sqlite3.Error):
            self.status.setText("无法读取本机日志，正在等待下次刷新。")
            return

        choices = [("跟随最新执行", None)]
        for row in rows:
            stamp = datetime.fromisoformat(row["started"]).astimezone().strftime("%m-%d %H:%M:%S")
            name = row["container_code"] or "等待创建"
            choices.append((f"{stamp}   ·   环境 {name}   ·   {row['run_id'][:8]}", row["run_id"]))
        if events and self._pinned and not any(key == self._pinned for _, key in choices):
            choices.append((f"历史执行  ·  {self._pinned[:8]}", self._pinned))
        with QSignalBlocker(self.runs):
            if choices != self._choices and not self.runs.view().isVisible():
                self._choices = choices
                self.runs.clear()
                for text, key in choices:
                    self.runs.addItem(text, key)
            self.runs.setCurrentIndex(max(0, self.runs.findData(self._pinned)))

        self.log.display(events, entries)
        if not events:
            self.status.setText("启动任务后，日志会自动显示在这里。")
            return
        last = events[-1][0]
        started = events[0][0].occurred_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        self.status.setText(
            f"{journal.OUTCOMES[last.status]}  ·  {started}  ·  第 {last.row_number} 行  ·  执行 {run_id[:8]}"
        )


def show_timeline(parent, root, run_id, *, ads_owner=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle("任务步骤")
    width = min(840, max(680, parent.width() - 56)) if ads_owner else 680
    dialog.resize(width, min(580, max(450, parent.height() - 56)))
    body = QVBoxLayout(dialog)
    body.setContentsMargins(22, 20, 22, 20)
    title = label("执行记录", "title")
    subtitle = label(run_id, "muted", True)
    subtitle.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    grid = table(["本机时间", "步骤", "用时", "记录状态"])
    grid.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
    note = label("", "muted", True)
    body.addWidget(title)
    body.addWidget(subtitle)
    if ads_owner:
        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        log = _LogText()
        tabs.addTab(grid, "步骤概览")
        tabs.addTab(log, "执行日志")
        log.copy_button.setObjectName("link")
        tabs.setCornerWidget(log.copy_button)
        body.addWidget(tabs, 1)
    else:
        body.addWidget(grid)
    body.addWidget(note)

    def refresh():
        showing_log = ads_owner and tabs.currentWidget() == log
        if ads_owner:
            log.copy_button.setVisible(bool(showing_log))
        try:
            events = journal.timeline(root, run_id, ads_owner=ads_owner)
            if showing_log:
                entries = ads_log.entries(root, run_id, ads_owner)
                log.display(events, entries)
        except (OSError, sqlite3.Error):
            note.setText("无法读取本机记录。")
            return
        if not events:
            note.setText("此记录没有步骤明细。")
            return
        last = events[-1][0]
        title.setText(f"第 {last.row_number} 行   ·   {journal.OUTCOMES[last.status]}")
        subtitle.setText(_run_title(last))
        grid.setRowCount(len(events))
        for index, (event, receipt) in enumerate(events):
            stamp = event.occurred_at.astimezone().strftime("%H:%M:%S")
            duration = "—" if event.step == "finish" else "进行中"
            if index + 1 < len(events):
                seconds = (events[index + 1][0].occurred_at - event.occurred_at).total_seconds()
                duration = f"{seconds:.1f} 秒" if seconds >= 0 else "—"
            put(grid, index, (stamp, journal.STEPS[event.step], duration, receipt))
            if event.step == last.failed_step:
                grid.item(index, 1).setForeground(QColor("#ae431b"))
        parts = [last.occurred_at.astimezone().strftime("%Y-%m-%d")]
        if showing_log:
            note.setText(parts[0] + "    " + ("本机时间" if entries else "此记录仅有步骤概览"))
            return
        if last.failed_step:
            parts.append("异常步骤 · " + journal.STEPS[last.failed_step])
        if last.error_code:
            parts.append(ERRORS[last.error_code])
        if last.needs_check:
            parts.append(
                "请核对 Ads 执行结果"
                if last.workflow_id == WORKFLOW_ID
                else "请在 Hubstudio 核实环境释放情况"
            )
        note.setText("    ".join(parts))

    refresh()
    if ads_owner:
        tabs.currentChanged.connect(refresh)
    timer = QTimer(dialog)
    timer.timeout.connect(refresh)
    timer.start(1500)
    dialog.exec()
    timer.stop()
    dialog.deleteLater()


class TaskResources:
    """Resource readout and per-install limit shared by Ads and the preview tool."""

    def __init__(self, limit):
        self.limit = FormSpinBox()
        self.limit.setButtonSymbols(FormSpinBox.ButtonSymbols.PlusMinus)
        self.limit.setAccessibleName("最高并发数")
        self.limit.setRange(1, MAX_CONCURRENCY)
        self.limit.setValue(limit)
        self.limit.setFixedSize(74, 34)
        self.limit.setToolTip("CPU 达到 85% 或可用内存不足时，暂停打开新环境。")
        self.resources = label("正在读取资源…", "muted", True)
        self.sync_note = label("", "muted", True)

    def show_resources(self, runtime, pending, logged, conflicts):
        cpu = f"{runtime.cpu_percent}%" if runtime.cpu_percent is not None else "未知"
        memory = f"{runtime.available_mb / 1024:.1f} GB" if runtime.available_mb is not None else "未知"
        values = [
            f"CPU  {cpu}",
            f"可用内存  {memory}",
            f"运行  {runtime.running}",
            f"排队  {runtime.queued}",
        ]
        if runtime.blocked_reason:
            values.append(REASONS[runtime.blocked_reason] + "，暂停启动")
        self.resources.setText("   ·   ".join(values))
        if conflicts:
            self.sync_note.setText(
                f"{pending} 条步骤记录未同步，其中 {conflicts} 项任务上报冲突，请核实。"
            )
        elif logged:
            self.sync_note.setText(
                f"{pending} 条步骤记录待上报" if pending else "当前账号的任务记录已同步"
            )
        else:
            self.sync_note.setText("尚未登录总控")


class BatchView(TaskResources):
    def __init__(self, body, root, limit):
        self.root = root
        self.jobs = []
        self.indices = {}
        self.totals = Counter()
        self.states = {}
        self.locked = False
        self.running = False
        self.refreshing = False
        setup = card(body)
        super().__init__(limit)
        line(setup, label("本机资源", "title"), None, label("最高并发数", "muted"), self.limit)
        setup.addWidget(self.resources)
        setup.addWidget(self.sync_note)
        panel = card(body)
        self.template = button("保存模板")
        self.load = button("导入表格")
        self.start = button("开始执行", True)
        self.stop = button("停止新任务")
        self.stop.hide()
        line(panel, label("任务列表", "title"), None, self.template, self.load, self.start, self.stop)
        self.note = label(
            "支持 Excel 和 UTF-8 CSV。下载模板后按表头填写，仅使用虚构测试数据。", "muted", True
        )
        panel.addWidget(self.note)
        self.history = Choice()
        self.history.setAccessibleName("本机批次历史")
        self.history.setMinimumContentsLength(18)
        self.history.setSizeAdjustPolicy(Choice.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.history.currentIndexChanged.connect(self._select)
        self.detail = button("查看步骤")
        self.detail.clicked.connect(self._detail)
        line(panel, self.history, None, self.detail)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.hide()
        panel.addWidget(self.bar)
        self.grid = table(["行号", "环境 ID", "工作流", "任务编号", "状态 / 步骤"])
        header = self.grid.horizontalHeader()
        header.setMinimumSectionSize(50)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(0, 56)
        self.grid.setMinimumHeight(230)
        self.grid.setMaximumHeight(400)
        self.grid.itemDoubleClicked.connect(self._detail)
        self.grid.itemSelectionChanged.connect(self.update)
        panel.addWidget(self.grid)
        self.summary = label("", "feedback", True)
        panel.addWidget(self.summary)
        body.addStretch()
        self.refresh_history()

    def sync(self, locked, running, refreshing):
        self.locked, self.running, self.refreshing = locked, running, refreshing
        self.update()

    def update(self):
        self.start.setVisible(not self.running)
        self.stop.setVisible(self.running)
        self.load.setEnabled(not self.locked)
        self.limit.setEnabled(not self.locked)
        self.template.setEnabled(not self.locked)
        self.history.setEnabled(not self.running and self.history.count() > 1)
        self.start.setEnabled(
            bool(self.jobs)
            and not self.locked
            and not self.refreshing
            and self.history.currentData() == ""
        )
        self.detail.setEnabled(bool(self.indices) and self.grid.currentRow() >= 0)

    def refresh_history(self):
        self.history.blockSignals(True)
        self.history.clear()
        if self.jobs:
            self.history.addItem(f"待启动    ·    {len(self.jobs)} 项任务", "")
        for row in journal.batches(self.root):
            event = TaskEvent.model_validate_json(row["body"])
            stamp = event.occurred_at.astimezone().strftime("%m-%d %H:%M")
            self.history.addItem(
                f"{stamp}    ·    {event.batch_id[:8]}    ·    {row['total']} 项", event.batch_id
            )
        self.history.setCurrentIndex(0 if self.history.count() else -1)
        self.history.blockSignals(False)
        self.history.setPlaceholderText("暂无批次记录")
        self._select()

    def preview(self, jobs):
        self.jobs = jobs
        self.refresh_history()

    def _select(self):
        self.indices.clear()
        self.totals.clear()
        self.states.clear()
        self.grid.clearContents()
        self.bar.hide()
        self.summary.clear()
        batch = self.history.currentData()
        if batch:
            rows = journal.latest(self.root, batch)
            self.note.setText("选中任务可查看每一步的耗时、上报状态和异常原因。")
            self.grid.setHorizontalHeaderLabels(["行号", "环境 ID", "工作流", "任务编号", "状态 / 步骤"])
            self.grid.setRowCount(len(rows))
            for index, (code, event) in enumerate(rows):
                self.indices[event.run_id] = index
                put(
                    self.grid,
                    index,
                    (event.row_number, code, WORKFLOW_NAMES[event.workflow_id], event.run_id[:8]),
                )
                self.grid.item(index, 3).setToolTip(event.run_id)
                self.event(event)
            if rows:
                self.grid.selectRow(0)
        elif self.jobs:
            self.note.setText(f"已校验 {len(self.jobs)} 行。核对参数后开始执行，分组将加在名称前。")
            self.grid.setHorizontalHeaderLabels(["行号", "环境 ID", "工作流", "测试编号", "名称 / 分组"])
            self.grid.setRowCount(len(self.jobs))
            for index, job in enumerate(self.jobs):
                req = job.request
                name = f"【{req.group}】{req.display_name}" if req.group else req.display_name
                put(
                    self.grid,
                    index,
                    (job.row_number, req.code, workflows.FLOWS[req.workflow_id], req.business_key, name),
                )
        else:
            self.grid.setRowCount(0)
            self.grid.hide()
        self.grid.setVisible(bool(self.grid.rowCount()))
        self.update()

    def started(self):
        self.jobs = []
        self.indices.clear()
        self.stop.setEnabled(True)
        self.note.setText("正在创建任务…")

    def event(self, event):
        if event.run_id not in self.indices:
            if event.batch_id != self.history.currentData():
                self.refresh_history()
            return
        old = self.states.get(event.run_id)
        if old and old.sequence >= event.sequence:
            return
        if old:
            self.totals[old.status] -= 1
        self.states[event.run_id] = event
        self.totals[event.status] += 1
        text = journal.STEPS[event.step] if event.step != "finish" else journal.OUTCOMES[event.status]
        if event.needs_check:
            text += " · 需检查"
        item = QTableWidgetItem(text)
        item.setToolTip(text)
        color = {"failed": "#ad401f", "unknown": "#ae631b", "previewed": "#087a70", "running": "#32619a"}
        item.setForeground(QColor(color.get(event.status, "#526e80")))
        self.grid.setItem(self.indices[event.run_id], 4, item)
        total = self.grid.rowCount()
        done = len(self.states) - self.totals["running"] - self.totals["queued"]
        self.bar.setRange(0, total)
        self.bar.setValue(done)
        self.bar.setVisible(done < total)
        values = [f"已结束 {done} / {total}"]
        for status, count in self.totals.items():
            if count:
                values.append(f"{journal.OUTCOMES[status]} {count}")
        self.summary.setText("    ·    ".join(values))

    def _detail(self):
        row = self.grid.currentRow()
        if self.indices and row >= 0:
            show_timeline(self.grid.window(), self.root, self.grid.item(row, 3).toolTip())
