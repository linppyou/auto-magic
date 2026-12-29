"""Member execution and administrator entry to the local Automa editor."""

from collections import Counter
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHeaderView,
    QLineEdit,
    QPlainTextEdit,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import ads, ads_catalog
from .. import ads_inputs as inputs
from ..ads_state import RESUMABLE
from ..storage import ClientError
from ..tasks import journal
from .views import button, card, form_row, input_box, label, line
from .workflow import Choice


def _unstarted(record: dict[str, Any]) -> bool:
    return record["status"] == "queued" or (
        record["status"] == "paused" and record.get("stage") == "queue"
    )


def _outcome(record: dict[str, Any]) -> str:
    status = record["status"]
    if record.get("waiting_for_user") and status in {"running", "paused"}:
        return "等待本人验证" if status == "running" else "验证回读已暂停"
    if _unstarted(record):
        return "未启动"
    if status == "completed":
        if record.get("verification") == "required":
            return "验证有待办"
        if record.get("account") == "signup":
            return "开户未完成"
        if record.get("mode") == "check":
            return "查询完成"
    return journal.OUTCOMES[status]


def _run_summary(results: list[dict[str, Any]]) -> str:
    if not results:
        return "本轮没有任务结果，请核对执行记录。"
    counts = Counter(_outcome(row) for row in results)
    if len(results) == 1:
        summary = f"{_outcome(results[0])} · {results[0]['message']}"
    else:
        details = "，".join(f"{status} {count} 项" for status, count in counts.items())
        summary = f"本轮共 {len(results)} 项，{details}。"
    if counts["未启动"]:
        summary += " 请在执行记录中选中未启动的原任务，核对原因后点击「启动所选任务」。"
    return summary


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


class AdsView(QObject):
    progress = Signal(str)

    def __init__(self, window, parent):
        super().__init__(window)
        self.window = window
        self.root = window.data_dir
        self.cancel = Event()
        self.usage = (0, 0, None)
        self.imported = []
        self.records = []
        self.version = ""
        self.authorized = False
        self._ready = False
        self._locked = False

        top = card(parent)
        self.version_label = label("等待同步", "title")
        self.sync_button = button("同步工作流")
        self.editor = button("管理员调试")
        self.editor.hide()
        line(top, self.version_label, None, self.editor, self.sync_button)
        self.notice = label("", "feedback", True)
        self._history_timer = QTimer(self)
        self._history_timer.setSingleShot(True)
        self._history_timer.timeout.connect(self._show_progress_rows)
        self._reload_pending = False
        self.progress.connect(self._progress, Qt.ConnectionType.QueuedConnection)
        top.addWidget(self.notice)

        box = card(parent)
        self.source = _choices({"form": "表单", "sheet": "导入文件", "json": "粘贴 JSON"})
        self.env = Choice()
        self.env.setPlaceholderText("请选择已关闭的环境")
        self.env.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.env.setMinimumContentsLength(8)
        self.mode = _choices({"check": "仅检查状态", **inputs.MODES})
        form_row(box, [("任务来源", self.source), ("HubStudio 环境", self.env), ("任务模式", self.mode)])
        self.form = QWidget()
        form = QVBoxLayout(self.form)
        form.setContentsMargins(0, 0, 0, 0)
        self.task_id = input_box("留空自动生成")
        self.email = input_box("首次开户必填")
        self.cid = input_box("十位客户编号")
        form_row(form, [("任务编号", self.task_id), ("Google 邮箱", self.email), ("Ads CID", self.cid)])
        self.website = input_box("网站地址，例如 https://example.com/")
        form.addWidget(self.website)
        self.tabs = QTabWidget()
        self.tabs.setStyleSheet("""
            QTabWidget::pane { border: 1px solid #dce4ec; border-radius: 6px; top: -1px; }
            QTabBar::tab { color: #51697e; background: #f3f6fa; padding: 8px 14px;
                            border-bottom: 2px solid #dce4ec; }
            QTabBar::tab:selected { color: #076b61; background: #ecf8f6; border-bottom: 2px solid #087a70; }
        """)
        self.groups = {}
        for name, title, mapping in [
            ("billing", "付款资料", inputs.BILLING),
            ("identity", "验证资料", inputs.IDENTITY),
        ]:
            page = QWidget()
            grid = QGridLayout(page)
            self.groups[name] = {}
            for i, (key, text) in enumerate(mapping.items()):
                field = _material_field(key, text)
                field.setAccessibleName(text)
                self.groups[name][key] = field
                grid.addWidget(label(text, "muted"), (i // 3) * 2, i % 3)
                grid.addWidget(field, (i // 3) * 2 + 1, i % 3)
                grid.setColumnStretch(i % 3, 1)
            self.tabs.addTab(page, title)
        page = QWidget()
        controls = QGridLayout(page)
        self.grants = {}
        for i, (key, name) in enumerate((k, v) for k, v in inputs.ACTIONS.items() if k not in inputs.API_ACTIONS):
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
        self.tabs.addTab(page, "本次预授权")
        api_page = QWidget()
        api_box = QVBoxLayout(api_page)
        self.project = input_box("现有 Cloud 项目 ID，或填 new 并授权创建新项目")
        api_box.addWidget(self.project)
        for key, title in inputs.API_ACTIONS.items():
            self.grants[key] = QCheckBox(title)
            api_box.addWidget(self.grants[key])
        api_box.addWidget(label(
            "开户时留空即跳过。填写后在验证通过时接续。独立 API 任务需邮箱和 CID。"
            "现有项目不勾选授权时只查询。每项操作仅执行一次。", "muted", True
        ))
        self.tabs.addTab(api_page, "Ads API")
        self.tabs.currentChanged.connect(self._tab_changed)
        self._tab_changed(0)
        form.addWidget(self.tabs)
        box.addWidget(self.form)

        self.import_panel = QWidget()
        files = QVBoxLayout(self.import_panel)
        files.setContentsMargins(0, 0, 0, 0)
        self.select_file = button("选择任务文件…")
        self.template = button("保存 Excel 模板")
        self.summary = label("每行独立指定任务编号、环境、目标和预授权。", "muted", True)
        line(files, self.select_file, self.template, None)
        files.addWidget(self.summary)
        box.addWidget(self.import_panel)
        self.json = QPlainTextEdit()
        self.json.setMaximumHeight(152)
        self.json.setPlaceholderText(
            "填写任务对象或数组，使用 task_id、environment、mode、params 和 authorization。"
        )
        box.addWidget(self.json)
        self.run = button("执行任务", True)
        self.pause = button("暂停")
        self.pause.hide()
        self.clear_button = button("清空资料")
        line(box, self.clear_button, None, self.pause, self.run)

        recent = card(parent)
        self.proceed = button("继续所选任务")
        self.supplement = button("补充资料并继续")
        self.supplement.clicked.connect(self._supplement)
        line(recent, label("执行记录", "title"), None, self.supplement, self.proceed)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["任务编号", "环境 ID", "模式", "步骤", "结果"])
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(164)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        recent.addWidget(self.table)
        self.detail = label("", "muted", True)
        recent.addWidget(self.detail)
        parent.addStretch()
        self.source.currentIndexChanged.connect(self._fields)
        self.mode.currentIndexChanged.connect(self._fields)
        self.env.currentIndexChanged.connect(self._buttons)
        self.table.itemSelectionChanged.connect(self._selection)
        self.sync_button.clicked.connect(self._sync_catalog)
        self.run.clicked.connect(self._start)
        self.pause.clicked.connect(self._pause)
        self.editor.clicked.connect(self._editor)
        self.proceed.clicked.connect(self._continue)
        self.template.clicked.connect(self._template)
        self.select_file.clicked.connect(self._choose)
        self.clear_button.clicked.connect(self._clear)
        self._fields()

    def _fields(self):
        source = self.source.currentData()
        can_write = self.mode.currentData() != "check"
        self.form.setVisible(source == "form")
        api_only = self.mode.currentData() == "api"
        self.website.setVisible(can_write and not api_only)
        for index in range(3):
            self.tabs.setTabVisible(index, not api_only)
        if api_only:
            self.tabs.setCurrentIndex(3)
        self.tabs.setVisible(can_write)
        self.import_panel.setVisible(source == "sheet")
        self.json.setVisible(source == "json")
        self._buttons()

    def _tab_changed(self, index):
        for i in range(self.tabs.count()):
            page = self.tabs.widget(i)
            vertical = QSizePolicy.Policy.Preferred if index == i else QSizePolicy.Policy.Ignored
            page.setSizePolicy(QSizePolicy.Policy.Preferred, vertical)
            page.updateGeometry()
        active = self.tabs.widget(index)
        self.tabs.setFixedHeight(
            active.layout().sizeHint().height() + self.tabs.tabBar().sizeHint().height() + 12
        )
        self.tabs.updateGeometry()

    def _buttons(self):
        enabled = not self._locked and not self.window._active.intersection(
            {"ads-sync", "ads-load", "ads-run", "ads-editor"}
        )
        self.sync_button.setEnabled(bool(self.window.profile.token_ref and enabled))
        available = enabled and self._ready and bool(self.env.currentData())
        self.editor.setEnabled(available and self.authorized)
        form = self.source.currentData() == "form"
        self.env.setEnabled(enabled and form)
        self.mode.setEnabled(enabled and form)
        self.source.setEnabled(enabled)
        self.run.setEnabled(
            bool(enabled and self._ready and self.version and (not form or available))
            and (self.source.currentData() != "sheet" or bool(self.imported))
        )
        for widget in (self.form, self.import_panel, self.json, self.clear_button):
            widget.setEnabled(enabled)
        self._selection()

    def _selected(self) -> dict[str, Any] | None:
        rows = self.table.selectionModel().selectedRows()
        if len(rows) == 1 and 0 <= rows[0].row() < len(self.records):
            return self.records[rows[0].row()]
        return None

    def _selection(self):
        selected = self._selected()
        self.supplement.setVisible(
            bool(
                selected
                and selected["mode"] not in {"check", "api"}
                and not selected.get("waiting_for_user")
                and selected["status"] in ("paused", "supplement")
            )
        )
        self.supplement.setEnabled(not self._locked and not self.window._changing_account)
        self.proceed.setEnabled(
            bool(
                selected
                and selected["status"] in RESUMABLE
                and not self._locked
                and not self.window._changing_account
                and self.window.profile.token_ref
            )
        )
        action = "继续所选任务"
        if selected and selected["status"] in {"reviewing", "api_pending"}:
            action = "继续查询"
        elif selected and _unstarted(selected):
            action = "启动所选任务"
        self.proceed.setText(action)
        if selected:
            stamp = datetime.fromisoformat(selected["updated"]).astimezone().strftime("%m-%d %H:%M")
            self.detail.setText(f"{stamp} · v{selected['version']} · {selected['message']}")
        else:
            self.detail.clear()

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
        for item in [self.email, self.cid, self.amount, self.website, self.project]:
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
        self.json.setPlainText("")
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
        self.table.setRowCount(0)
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

    @Slot(str)
    def _progress(self, message: str) -> None:
        if not self.window._active.intersection({"ads-run", "ads-editor"}):
            return
        self.notice.setText(message)
        # Coalesce concurrent workers' updates. Only reload the local history,
        # never the HubStudio environment list while an operator is verifying.
        if "ads-run" in self.window._active and not self._history_timer.isActive():
            self._history_timer.start(1000)

    def _show_progress_rows(self) -> None:
        if "ads-run" in self.window._active:
            self.reload()

    def reload(self) -> None:
        def read():
            return ads_catalog.cached(self.root), ads.history(self.root)

        if not self.window._changing_account:
            if "ads-data" in self.window._active:
                self._reload_pending = True
                return
            self.window._submit("ads-data", read)

    def _render(self, catalog, records):
        self.authorized = catalog["role"] == "admin"
        self.editor.setVisible(self.authorized)
        self.version = catalog["items"][0]["version"] if catalog["items"] else ""
        caption = "开户与验证 · v" + self.version if self.version else "暂无已发布版本"
        self.version_label.setText(caption if self.window.profile.token_ref else "请先登录总控")
        selected = self._selected()
        old = selected["task_id"] if selected else None
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.records = records
        self.table.setRowCount(len(records))
        for i, record in enumerate(records):
            values = [
                record["task_id"],
                record["environment"],
                inputs.MODES[record["mode"]],
                journal.STEPS["queue" if _unstarted(record) else record["stage"]],
                _outcome(record),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(i, col, item)
            if record["task_id"] == old:
                self.table.selectRow(i)
        self.table.blockSignals(False)
        self._buttons()

    def _choose(self):
        file, _ = QFileDialog.getOpenFileName(
            self.window, "选择任务文件", "", "任务文件 (*.xlsx *.json)"
        )
        if file:
            self.imported = []
            self.window._submit("ads-load", lambda: inputs.load_tasks(Path(file)))
            self.summary.setText("正在校验任务…")
            self._buttons()

    def _template(self):
        file, _ = QFileDialog.getSaveFileName(
            self.window, "保存模板", "Google Ads 任务模板.xlsx", "Excel (*.xlsx)"
        )
        if file:
            self.window._submit("ads-template", lambda: inputs.write_template(Path(file)))

    def _request(self):
        if self.source.currentData() == "json":
            return inputs.parse_json_tasks(self.json.toPlainText())
        if self.source.currentData() == "sheet":
            return self.imported
        params = {"email": self.email.text(), "cid": self.cid.text()}
        auth = {}
        if self.mode.currentData() != "check":
            api_only = self.mode.currentData() == "api"
            params["api_project"] = self.project.text()
            if not api_only:
                params["website_url"] = self.website.text()
            for key, fields in (() if api_only else self.groups.items()):
                values = {name: _read_field(widget) for name, widget in fields.items()}
                params[key] = {k: v for k, v in values.items() if v not in ("", None)}
            auth["actions"] = [key for key, grant in self.grants.items()
                               if grant.isChecked() and (not api_only or key in inputs.API_ACTIONS)]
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
        self.window._submit(name, operation)
        self.window._sync_workflow()

    def _usage(self, running, queued, reason):
        self.usage = (running, queued, reason)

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
        record = self._selected()
        if self.proceed.isEnabled() and record:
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
            elif not error:
                self._render(*value)
        elif name == "ads-sync":
            self.notice.setText(error or ("同步完成" if value["items"] else "尚未发布工作流。"))
            self.reload()
        elif name == "ads-load":
            self.imported = value or []
            self.summary.setText(error or f"已校验 {len(self.imported)} 条任务，点击执行后按环境调度。")
        elif name == "ads-template":
            self.notice.setText(error or "已保存 Google Ads 任务模板。")
        elif name in ("ads-run", "ads-editor"):
            self._history_timer.stop()
            self.usage = (0, 0, None)
            self.window.set_account_enabled(True)
            self.pause.hide()
            if error:
                self.notice.setText(error)
            elif name == "ads-editor":
                self.notice.setText("编辑器调试已结束。")
            else:
                self.notice.setText(_run_summary(value))
            self.reload()
            self.window._send_events()
        self._buttons()
