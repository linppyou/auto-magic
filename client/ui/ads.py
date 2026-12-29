"""Member execution and administrator entry to the local Automa editor."""

from datetime import datetime
from enum import IntEnum
from pathlib import Path
from threading import Event
from uuid import uuid4

from PySide6.QtCore import QObject, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from contracts.tasks import TaskEvent

from .. import ads, ads_catalog
from .. import ads_inputs as inputs
from ..ads_state import RESUMABLE
from ..storage import ClientError
from ..tasks import journal
from .controls import Choice, button, form_row, input_box, label, line
from .tasks import TaskResources, put, show_timeline, table


def _choices(options):
    field = Choice()
    for key, name in options.items():
        field.addItem(name, key)
    return field


def _material_field(key, title):
    if key in inputs.BOOLEAN_FIELDS:
        return _choices({None: "未指定", True: "是", False: "否"})
    if key == "document_type":
        return _choices({None: "未指定", **inputs.DOCUMENTS})
    if key in ("front", "back"):
        choose = button("选择图片…")

        def pick():
            file, _ = QFileDialog.getOpenFileName(choose, title, "", "图片 (*.jpg *.jpeg *.png)")
            if file:
                choose.setProperty("selected", file)
                choose.setText("已选择 · 点击更换")

        choose.clicked.connect(pick)
        return choose
    return input_box(password=key in {"card_number", "ssn", "cvv"})


def _read_field(widget):
    if isinstance(widget, QLineEdit):
        return widget.text().strip()
    if isinstance(widget, QComboBox):
        return widget.currentData()
    filename = widget.property("selected")
    return Path(filename) if filename else None


class Source(IntEnum):
    FORM = 0
    FILE = 1
    JSON = 2
    HISTORY = 3


def _section():
    panel = QWidget()
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(14)
    return panel, layout


class AdsView(QObject):
    progress = Signal(str)
    remaining = Signal(int)

    def __init__(self, window, parent):
        super().__init__(window)
        self.window = window
        self.root = window.data_dir
        self.cancel = Event()
        self.usage = (0, 0, None)
        self.imported = []
        self.records = []
        self.attempts = []
        self.batches = []
        self.version = ""
        self.authorized = False
        self._ready = False
        self._locked = False
        self._reload_pending = False

        self.version_label = label("等待同步", "muted")
        self.sync_button = button("同步工作流")
        self.editor = button("管理员调试")
        self.editor.hide()
        line(
            parent,
            label("Google Ads", "heading"),
            self.version_label,
            None,
            self.editor,
            self.sync_button,
        )
        self.source = QTabBar()
        self.source.setObjectName("sources")
        self.source.setAccessibleName("Google Ads 任务")
        self.source.setExpanding(False)
        self.source.setDrawBase(False)
        for name in ["单条任务", "批量导入", "粘贴 JSON", "执行记录"]:
            self.source.addTab(name)
        parent.addWidget(self.source)

        self.stats = TaskResources(window.limit)
        self.resource_panel, resources = _section()
        resource_row = QHBoxLayout()
        resource_row.setSpacing(10)
        resource_row.addWidget(self.stats.resources, 1)
        resource_row.addWidget(label("最高并发数", "muted"))
        resource_row.addWidget(self.stats.limit)
        resources.addLayout(resource_row)
        self.batch_bar = QProgressBar()
        self.batch_bar.setTextVisible(False)
        self.batch_bar.setAccessibleName("批量任务进度")
        self.batch_bar.hide()
        self.remaining.connect(self._batch_progress, Qt.ConnectionType.QueuedConnection)
        resources.addWidget(self.batch_bar)
        parent.addWidget(self.resource_panel)

        self.form, form = _section()
        self._form_fields(form)
        parent.addWidget(self.form)
        self.import_panel, files = _section()
        self.select_file = button("选择任务文件")
        self.template = button("保存 Excel 模板")
        self.summary = label("", "muted", True)
        line(files, self.select_file, self.template, None)
        files.addWidget(self.summary)
        self.preview = table(["任务编号", "环境 ID", "任务模式", "本次预授权"])
        self.preview.setMinimumHeight(200)
        self.preview.hide()
        files.addWidget(self.preview)
        parent.addWidget(self.import_panel)
        self.json = QPlainTextEdit()
        self.json.setAccessibleName("任务 JSON")
        self.json.setMinimumHeight(210)
        self.json.setPlaceholderText(
            "粘贴单条任务或任务数组，包含 task_id、environment、mode、params 和 authorization。"
        )
        parent.addWidget(self.json)

        self.run = button("执行任务", True)
        self.pause = button("暂停")
        self.pause.hide()
        self.clear_button = button("清空资料")
        self.notice = label("", "feedback", True)
        self.progress.connect(self.notice.setText, Qt.ConnectionType.QueuedConnection)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addWidget(self.notice, 1)
        for widget in (self.clear_button, self.pause, self.run):
            actions.addWidget(widget)
        parent.addLayout(actions)

        self.history_panel, recent = _section()
        self.batch_selector = Choice()
        self.batch_selector.setAccessibleName("执行批次")
        self.batch_selector.addItem("全部任务", "")
        self.batch_selector.setMinimumContentsLength(12)
        self.batch_selector.setSizeAdjustPolicy(
            Choice.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.batch_selector.setMinimumWidth(152)
        self.batch_selector.setMaximumWidth(310)
        self.steps = button("查看步骤")
        self.proceed = button("继续所选任务")
        self.supplement = button("补充资料并继续")
        line(recent, self.batch_selector, None, self.steps, self.supplement, self.proceed)
        self.table = table(["任务编号", "环境 ID", "模式", "步骤", "结果", "更新时间"])
        self.table.horizontalHeader().setMinimumSectionSize(82)
        self.table.setMinimumHeight(230)
        recent.addWidget(self.table)
        self.detail = label("", "muted", True)
        recent.addWidget(self.detail)
        recent.addWidget(self.stats.sync_note)
        parent.addWidget(self.history_panel)
        parent.addStretch()

        self.source.currentChanged.connect(self._fields)
        self.mode.currentIndexChanged.connect(self._fields)
        self.env.currentIndexChanged.connect(self._buttons)
        self.json.textChanged.connect(self._buttons)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.itemDoubleClicked.connect(self._show_steps)
        self.steps.clicked.connect(self._show_steps)
        self.batch_selector.currentIndexChanged.connect(self._batch_changed)
        self.sync_button.clicked.connect(self._sync_catalog)
        self.run.clicked.connect(self._start)
        self.pause.clicked.connect(self._pause)
        self.editor.clicked.connect(self._editor)
        self.proceed.clicked.connect(self._continue)
        self.supplement.clicked.connect(self._supplement)
        self.template.clicked.connect(self._template)
        self.select_file.clicked.connect(self._choose)
        self.clear_button.clicked.connect(self._clear)
        self._fields()

    def _form_fields(self, form):
        self.env = Choice()
        self.env.setAccessibleName("Hubstudio 环境")
        self.env.setPlaceholderText("选择已关闭的环境")
        self.env.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.env.setMinimumContentsLength(8)
        self.mode = _choices(inputs.MODES)
        self.mode.setCurrentIndex(self.mode.findData("check"))
        self.mode.setAccessibleName("任务模式")
        self.task_id = input_box("留空自动生成")
        self.email = input_box("首次开户必填")
        self.cid = input_box("十位客户编号")
        self.website = input_box("https://example.com")
        form_row(
            form, [("Hubstudio 环境", self.env), ("任务模式", self.mode), ("任务编号", self.task_id)]
        )
        self.website_label = label("网站地址", "muted")
        form_row(
            form,
            [("Google 邮箱", self.email), ("Ads CID", self.cid), (self.website_label, self.website)],
        )
        self.tabs = QTabBar()
        self.tabs.setAccessibleName("开户资料")
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        form.addWidget(self.tabs)
        self.materials = []
        self.groups = {}
        for name, title, mapping in [
            ("billing", "付款资料", inputs.BILLING),
            ("identity", "验证资料", inputs.IDENTITY),
        ]:
            page = QWidget()
            grid = QGridLayout(page)
            grid.setContentsMargins(0, 0, 0, 6)
            grid.setHorizontalSpacing(16)
            grid.setVerticalSpacing(6)
            self.groups[name] = {}
            for i, (key, text) in enumerate(mapping.items()):
                field = _material_field(key, text)
                field.setAccessibleName(text)
                self.groups[name][key] = field
                grid.addWidget(label(text, "muted"), (i // 3) * 2, i % 3)
                grid.addWidget(field, (i // 3) * 2 + 1, i % 3)
                grid.setColumnStretch(i % 3, 1)
            self.tabs.addTab(title)
            self.materials.append(page)
            form.addWidget(page)
        page = QWidget()
        controls = QGridLayout(page)
        controls.setContentsMargins(0, 0, 0, 6)
        controls.setColumnStretch(0, 1)
        controls.setColumnStretch(1, 1)
        controls.setVerticalSpacing(14)
        self.grants = {}
        for i, (key, name) in enumerate(inputs.ACTIONS.items()):
            grant = QCheckBox(name)
            self.grants[key] = grant
            controls.addWidget(grant, i // 2, i % 2)
        self.amount = input_box("精确金额，如 10.00")
        self.amount.setEnabled(False)
        self.grants["pay"].toggled.connect(self.amount.setEnabled)
        controls.addWidget(label("一次性付款金额（USD）"), 3, 0)
        controls.addWidget(self.amount, 3, 1)
        controls.addWidget(
            label("仅勾选本次允许自动执行的动作，未授权时暂停。", "muted", True), 4, 0, 1, 2
        )
        self.tabs.addTab("本次预授权")
        self.materials.append(page)
        form.addWidget(page)
        self.tabs.currentChanged.connect(self._fields)

    def _fields(self):
        source = self.source.currentIndex()
        form = source == Source.FORM
        can_write = self.mode.currentData() != "check"
        self.form.setVisible(form)
        self.website.setVisible(can_write)
        self.website_label.setVisible(can_write)
        self.tabs.setVisible(can_write)
        for index, panel in enumerate(self.materials):
            panel.setVisible(can_write and index == self.tabs.currentIndex())
        self.import_panel.setVisible(source == Source.FILE)
        self.json.setVisible(source == Source.JSON)
        self.history_panel.setVisible(source == Source.HISTORY)
        if source == Source.HISTORY:
            self.reload()
        self._buttons()

    def _buttons(self):
        enabled = not self._locked and not self.window._active.intersection(
            {"ads-sync", "ads-load", "ads-run", "ads-editor", "ads-template"}
        )
        logged = bool(self.window.profile.token_ref)
        source = self.source.currentIndex()
        single = source == Source.FORM
        history = source == Source.HISTORY
        running = bool(self.window._active & {"ads-run", "ads-editor"})
        self.sync_button.setEnabled(logged and enabled)
        available = enabled and self._ready and bool(self.env.currentData())
        self.editor.setVisible(self.authorized and single)
        self.editor.setEnabled(available and self.authorized and logged)
        self.resource_panel.setVisible(not single or running)
        self.stats.limit.setEnabled(enabled)
        self.run.setVisible(not history and not running)
        self.clear_button.setVisible(not history and not running)
        self.run.setText("执行任务" if single else "开始执行")
        self.run.setEnabled(
            bool(enabled and logged and self._ready and self.version)
            and (not single or available)
            and (source != Source.FILE or bool(self.imported))
            and (source != Source.JSON or not self.json.document().isEmpty())
            and not history
        )
        for widget in (self.form, self.import_panel, self.json, self.clear_button):
            widget.setEnabled(enabled)
        self._selection()

    def _selected_record(self):
        row = self.table.currentRow()
        if not self.batch_selector.currentData() and 0 <= row < len(self.records):
            return self.records[row]
        return None

    def _selected_run(self):
        row = self.table.currentRow()
        if self.batch_selector.currentData() and 0 <= row < len(self.attempts):
            return self.attempts[row][1].run_id
        selected = self._selected_record()
        return selected.get("run_id") if selected else None

    def _show_steps(self):
        run_id = self._selected_run()
        if run_id and self.window.profile.token_ref:
            show_timeline(self.window, self.root, run_id, ads_owner=self.window.profile.device_id)

    def _selection(self):
        selected = self._selected_record()
        self.batch_selector.setMinimumWidth(290 if self.batch_selector.currentData() else 152)
        self.steps.setEnabled(
            bool(
                self._selected_run()
                and self.window.profile.token_ref
                and not self.window._changing_account
            )
        )
        can_continue = bool(
            selected
            and selected["status"] in RESUMABLE
            and not self._locked
            and not self.window._changing_account
            and self.window.profile.token_ref
            and not self.window._active.intersection({"ads-sync", "ads-load", "ads-run", "ads-editor"})
        )
        self.supplement.setVisible(
            bool(
                selected
                and selected["mode"] != "check"
                and selected["status"] in ("paused", "supplement")
            )
        )
        self.supplement.setEnabled(can_continue)
        self.proceed.setVisible(not self.batch_selector.currentData())
        self.proceed.setEnabled(can_continue)
        self.proceed.setText(
            "继续查询" if selected and selected["status"] == "reviewing" else "继续所选任务"
        )
        if selected:
            self.detail.setText(f"v{selected['version']}  ·  {selected['message']}")
        elif self.batch_selector.currentData():
            self.detail.setText("双击记录查看执行步骤。")
        elif self.records:
            self.detail.setText("选择任务查看结果，或按批次查询历次执行步骤。")
        else:
            self.detail.setText("暂无执行记录")

    def _batch_changed(self):
        self.attempts = []
        self.table.setRowCount(0)
        self._selection()
        self.reload()

    def sync(self, rows, ready, locked):
        self._ready = ready
        self._locked = locked
        options = [(row.code, row.name) for row in rows if row.action == "打开"]
        if options != getattr(self, "_options", None):
            self._options = options
            previous = self.env.currentData()
            self.env.clear()
            for code, name in options:
                self.env.addItem(f"{name} · {code}", code)
            self.env.setCurrentIndex(self.env.findData(previous))
        self._buttons()

    def _clear(self):
        self.task_id.clear()
        for item in [self.email, self.cid, self.amount, self.website]:
            item.setText("")
        for group in self.groups.values():
            for widget in group.values():
                if isinstance(widget, QLineEdit):
                    widget.setText("")
                elif isinstance(widget, QComboBox):
                    widget.setCurrentIndex(0)
                else:
                    widget.setProperty("selected", None)
                    widget.setText("选择图片…")
        for grant in self.grants.values():
            grant.setChecked(False)
        self.imported = []
        self.preview.setRowCount(0)
        self.preview.hide()
        self.json.clear()
        self.summary.setText("选择本机 Excel 工作簿或 JSON 文件。")
        self._buttons()

    def shutdown(self):
        self.cancel.set()
        self._clear()

    def change_profile(self):
        self._clear()
        self.authorized = False
        self.editor.hide()
        self.version = ""
        self.records = []
        self.attempts = []
        self.batches = []
        self.table.setRowCount(0)
        with QSignalBlocker(self.batch_selector):
            self.batch_selector.clear()
            self.batch_selector.addItem("全部任务", "")
        self.stats.sync_note.clear()
        self.detail.clear()
        if self.window.profile.token_ref:
            self._sync_catalog()
        else:
            self.version_label.setText("请先登录总控")
            self.notice.setText("登录后自动同步管理员发布的工作流。")
        self.reload()

    def _sync_catalog(self):
        if self.window.profile.token_ref:
            self.notice.setText("正在同步工作流…")
            self.window._submit("ads-sync", lambda: ads_catalog.sync(self.root))
            self._buttons()

    def reload(self):
        if self.window._changing_account:
            return
        if "ads-data" in self.window._active:
            self._reload_pending = True
            return
        owner = self.window.profile.device_id if self.window.profile.token_ref else None
        history = self.source.currentIndex() == Source.HISTORY
        batch = self.batch_selector.currentData() or ""

        def read():
            batches = []
            attempts = []
            if history and owner:
                for row in journal.batches(self.root, ads_owner=owner):
                    event = TaskEvent.model_validate_json(row["body"])
                    stamp = event.occurred_at.astimezone().strftime("%m-%d %H:%M")
                    batches.append(
                        (f"{stamp}  ·  {event.batch_id[:8]}  ·  {row['total']} 项", event.batch_id)
                    )
                if batch:
                    attempts = journal.latest(self.root, batch, ads_owner=owner)
            return ads_catalog.cached(self.root), ads.history(self.root), batches, batch, attempts

        self.window._submit("ads-data", read)

    def _render(self, catalog, records, batches, batch, attempts):
        self.authorized = catalog["role"] == "admin"
        self.version = catalog["items"][0]["version"] if catalog["items"] else ""
        caption = "开户与验证  ·  v" + self.version if self.version else "暂无已发布版本"
        self.version_label.setText(caption if self.window.profile.token_ref else "请先登录总控")
        selected = self._selected_record()
        selected_run = self._selected_run()
        self.records = records
        if self.source.currentIndex() == Source.HISTORY and self.batches != batches:
            self.batches = batches
            with QSignalBlocker(self.batch_selector):
                self.batch_selector.clear()
                self.batch_selector.addItem("全部任务", "")
                for text, key in batches:
                    self.batch_selector.addItem(text, key)
                self.batch_selector.setCurrentIndex(max(0, self.batch_selector.findData(batch)))
            self.batch_selector.setEnabled(bool(batches))
        self.attempts = attempts
        with QSignalBlocker(self.table):
            self.table.setCurrentCell(-1, -1)
            if self.batch_selector.currentData():
                self.table.setHorizontalHeaderLabels(
                    ["执行编号", "环境 ID", "行号", "步骤", "结果", "更新时间"]
                )
                self.table.setRowCount(len(attempts))
                for i, (code, event) in enumerate(attempts):
                    values = [
                        event.run_id[:8],
                        code,
                        event.row_number,
                        journal.STEPS[event.failed_step or event.step],
                        journal.OUTCOMES[event.status],
                        event.occurred_at.astimezone().strftime("%m-%d %H:%M"),
                    ]
                    put(self.table, i, values)
                    self._color_result(i, event.status)
                    if event.run_id == selected_run:
                        self.table.selectRow(i)
            else:
                self.table.setHorizontalHeaderLabels(
                    ["任务编号", "环境 ID", "模式", "步骤", "结果", "更新时间"]
                )
                self.table.setRowCount(len(records))
                for i, record in enumerate(records):
                    values = [
                        record["task_id"],
                        record["environment"],
                        inputs.MODES[record["mode"]],
                        journal.STEPS[record["stage"]],
                        journal.OUTCOMES[record["status"]],
                        datetime.fromisoformat(record["updated"]).astimezone().strftime("%m-%d %H:%M"),
                    ]
                    put(self.table, i, values)
                    self._color_result(i, record["status"])
                    if selected and record["task_id"] == selected["task_id"]:
                        self.table.selectRow(i)
        self._buttons()

    def _color_result(self, index, status):
        if status in ("verified", "completed"):
            self.table.item(index, 4).setForeground(QColor("#07815E"))
        elif status in ("failed", "rejected"):
            self.table.item(index, 4).setForeground(QColor("#B22D38"))
        elif status in ("paused", "supplement", "unknown"):
            self.table.item(index, 4).setForeground(QColor("#A35B0A"))

    def _import_preview(self, tasks, error):
        self.imported = tasks or []
        self.preview.setRowCount(len(self.imported))
        for i, task in enumerate(self.imported):
            grants = "、".join(inputs.ACTIONS[key] for key in task.authorization["actions"])
            put(
                self.preview,
                i,
                [task.task_id, task.environment, inputs.MODES[task.mode], grants or "无"],
            )
        self.preview.setVisible(bool(self.imported))
        self.summary.setText(error or f"已校验 {len(self.imported)} 条任务，同一环境按顺序执行。")

    def _choose(self):
        file, _ = QFileDialog.getOpenFileName(
            self.window, "选择任务文件", "", "任务文件 (*.xlsx *.json)"
        )
        if file:
            self._import_preview([], "正在校验任务…")
            self.window._submit("ads-load", lambda: inputs.load_tasks(Path(file)))
            self._buttons()

    def _template(self):
        file, _ = QFileDialog.getSaveFileName(
            self.window, "保存模板", "Google Ads 任务模板.xlsx", "Excel (*.xlsx)"
        )
        if file:
            self.window._submit("ads-template", lambda: inputs.write_template(Path(file)))
            self._buttons()

    def _request(self):
        if self.source.currentIndex() == Source.JSON:
            return inputs.parse_json_tasks(self.json.toPlainText())
        if self.source.currentIndex() == Source.FILE:
            return self.imported
        params = {"email": self.email.text(), "cid": self.cid.text()}
        auth = {}
        if self.mode.currentData() != "check":
            params["website_url"] = self.website.text()
            for key, fields in self.groups.items():
                values = {name: _read_field(widget) for name, widget in fields.items()}
                params[key] = {k: v for k, v in values.items() if v not in ("", None)}
            auth["actions"] = [key for key, grant in self.grants.items() if grant.isChecked()]
            if "pay" in auth["actions"]:
                auth.update(amount=self.amount.text(), currency="USD")
        return [
            inputs.parse_request(
                {
                    "environment": self.env.currentData(),
                    "task_id": self.task_id.text() or uuid4().hex,
                    "mode": self.mode.currentData(),
                    "params": params,
                    "authorization": auth,
                }
            )
        ]

    def _launch(self, name, operation):
        self.cancel.clear()
        self.pause.show()
        self.pause.setEnabled(True)
        self.notice.setText("正在启动任务…")
        self.window.set_account_enabled(False)
        self.window.check_button.setEnabled(False)
        self.window.refresh_button.setEnabled(False)
        self.window._submit(name, operation)
        if name == "ads-run":
            self.source.setCurrentIndex(Source.HISTORY)
            self.batch_selector.setCurrentIndex(0)
        self.window._render()
        self.window._measure()

    def _usage(self, running, queued, reason):
        self.usage = (running, queued, reason)
        self.remaining.emit(running + queued)

    def _batch_progress(self, remaining):
        done = max(0, self.batch_bar.maximum() - remaining)
        self.batch_bar.setValue(done)
        self.batch_bar.setToolTip(f"已处理 {done} / {self.batch_bar.maximum()}")

    def _start(self):
        try:
            requests = self._request()
        except ClientError as exc:
            self.notice.setText(str(exc))
            return
        if not requests:
            self.notice.setText("请先导入任务。")
            return
        if any(task.version and task.version != self.version for task in requests):
            self.notice.setText("任务中的版本与当前工作流版本不符，请核对后再试。")
            return
        self._clear()
        self.batch_bar.setRange(0, len(requests))
        self._batch_progress(len(requests))
        self.batch_bar.setVisible(len(requests) > 1)
        self.usage = (0, len(requests), None)
        self._launch(
            "ads-run",
            lambda: ads.run_batch(
                self.root,
                requests,
                self.progress.emit,
                self.cancel.is_set,
                hub=self.window.hub,
                limit=self.window.limit,
                usage=self._usage,
                monitor=self.window.monitor,
            ),
        )

    def _supplement(self):
        filename, _ = QFileDialog.getOpenFileName(
            self.window, "选择包含本次任务全部参数和授权的文件", "", "单条任务 (*.json *.xlsx)"
        )
        if filename:
            self._continue(supplement=Path(filename))

    def _continue(self, *, supplement=None):
        if self.proceed.isEnabled():
            record = self.records[self.table.currentRow()]
            self.usage = (1, 0, None)
            self._launch(
                "ads-run",
                lambda: [
                    ads.resume(
                        self.root,
                        record["task_id"],
                        self.progress.emit,
                        self.cancel.is_set,
                        hub=self.window.hub,
                        supplement=supplement,
                    )
                ],
            )

    def _pause(self):
        self.cancel.set()
        self.pause.setEnabled(False)
        self.notice.setText("正在等待当前步骤结束…")

    def _editor(self):
        env = self.env.currentData()
        if self.authorized and env:
            self._launch(
                "ads-editor",
                lambda: ads.open_editor(
                    self.root, env, ready=self.progress.emit, stop=self.cancel.is_set
                ),
            )

    def completed(self, name, value, error):
        if name == "ads-data":
            if self._reload_pending:
                self._reload_pending = False
                self.reload()
            elif error:
                self.notice.setText(error)
            else:
                self._render(*value)
        elif name == "ads-sync":
            self.notice.setText(error or ("" if value["items"] else "尚未发布工作流。"))
            self.reload()
        elif name == "ads-load":
            self._import_preview(value, error)
        elif name == "ads-template":
            self.notice.setText(error or "已保存 Google Ads 任务模板。")
        elif name in ("ads-run", "ads-editor"):
            self.usage = (0, 0, None)
            self.batch_bar.hide()
            self.window.set_account_enabled(True)
            self.window.check_button.setEnabled(bool(self.window.profile.token_ref))
            self.pause.hide()
            if error:
                self.notice.setText(error)
            elif name == "ads-editor":
                self.notice.setText("编辑器调试已结束。")
            elif len(value) == 1:
                self.notice.setText(value[0]["message"])
            else:
                waiting = sum(item["status"] == "queued" for item in value)
                self.notice.setText(
                    f"本轮已处理 {len(value) - waiting} 项，待执行 {waiting} 项。请在执行记录中核对结果。"
                )
            self.reload()
            self.window._hub_ready = False
            self.window._render()
            self.window._refresh()
            self.window._send_events()
            self.window._measure()
        self._buttons()
