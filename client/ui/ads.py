"""Member execution and administrator entry to the local Automa editor."""

import re
import time
from datetime import datetime
from enum import IntEnum
from pathlib import Path
from threading import Event
from uuid import uuid4

from PySide6.QtCore import QObject, QSignalBlocker, QStringListModel, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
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
from .controls import Choice, button, card, form_row, icon, input_box, label, line
from .environment_picker import EnvironmentPicker
from .tasks import TaskResources, put, show_timeline, table

ADDRESS_FIELDS = ("street", "city", "state", "zip")
DEFAULT_PAYMENT_AMOUNT = "50"


def _choices(options):
    field = Choice()
    for key, name in options.items():
        field.addItem(name, key)
    return field


def _material_field(key, title):
    if key in inputs.BOOLEAN_FIELDS:
        field = _choices({None: "未指定", True: "是", False: "否"})
    elif key == "document_type":
        field = _choices({None: "未指定", **inputs.DOCUMENTS})
    elif key in ("front", "back"):
        field = button("选择图片…")

        def pick():
            file, _ = QFileDialog.getOpenFileName(field, title, "", "图片 (*.jpg *.jpeg *.png)")
            if file:
                field.setProperty("selected", file)
                field.setText("已选择 · 点击更换")

        field.clicked.connect(pick)
    else:
        field = input_box(password=key in {"card_number", "ssn", "cvv"})
    field.setAccessibleName(title)
    return field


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


class EnvironmentSource(IntEnum):
    EXISTING = 0
    NEW = 1


def _section():
    panel = QWidget()
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(14)
    return panel, layout


class _TaskNotice(QLabel):
    def __init__(self):
        super().__init__()
        self.setObjectName("feedback")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setAccessibleName("任务状态")
        self.hide()

    @Slot(str)
    def setText(self, text):
        super().setText(text)
        self.setVisible(bool(text))


class AdsView(QObject):
    progress = Signal(str)
    editor_progress = Signal(str)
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
        self._editor_started: float | None = None
        self._editor_message = ""

        self.version_label = label("等待同步", "muted")
        self.sync_button = button("同步工作流")
        self.editor = button("管理员调试")
        self.editor.hide()
        line(
            window.ads_header,
            label("Google Ads", "heading"),
            self.version_label,
            None,
            self.editor,
            self.sync_button,
        )
        self.editor_banner = QWidget()
        editor_status = QHBoxLayout(self.editor_banner)
        editor_status.setContentsMargins(0, 0, 0, 0)
        self.editor_notice = label("", "feedback", True)
        self.editor_notice.setAccessibleName("管理员调试状态")
        self.editor_stop = button("结束调试")
        self.editor_stop.hide()
        self.editor_stop.clicked.connect(self._stop_editor)
        editor_status.addWidget(self.editor_notice, 1)
        editor_status.addWidget(self.editor_stop)
        window.ads_header.addWidget(self.editor_banner)
        self.editor_banner.hide()
        self._editor_timer = QTimer(self)
        self._editor_timer.timeout.connect(self._show_editor_feedback)
        self.editor_progress.connect(self._update_editor_progress, Qt.ConnectionType.QueuedConnection)
        self.pause = button("暂停")
        self.pause.hide()
        self.notice = _TaskNotice()
        self.progress.connect(self.notice.setText, Qt.ConnectionType.QueuedConnection)
        task_status = QHBoxLayout()
        task_status.setSpacing(10)
        task_status.addWidget(self.notice, 1)
        task_status.addWidget(self.pause)
        window.ads_header.addLayout(task_status)
        self.source = QTabBar()
        self.source.setObjectName("sources")
        self.source.setAccessibleName("Google Ads 任务")
        self.source.setExpanding(False)
        self.source.setDrawBase(False)
        for name in ["单条任务", "批量导入", "粘贴 JSON", "执行记录"]:
            self.source.addTab(name)
        parent.addWidget(self.source)
        self.hub_problem = label("", "feedback", True)
        self.hub_problem.hide()
        parent.addWidget(self.hub_problem)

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
        self.preview = table(["任务编号", "HubStudio 环境", "任务模式", "本次预授权"])
        self.preview.setMinimumHeight(200)
        self.preview.hide()
        files.addWidget(self.preview)
        parent.addWidget(self.import_panel)
        self.json = QPlainTextEdit()
        self.json.setAccessibleName("任务 JSON")
        self.json.setMinimumHeight(210)
        self.json.setPlaceholderText(
            "粘贴单条任务或任务数组。已有环境用 environment，新建环境用 new_environment。"
        )
        parent.addWidget(self.json)

        self.run = button("执行任务", True)
        self.clear_button = button("清空资料")
        line(parent, None, self.clear_button, self.run)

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
        self.env_source.currentChanged.connect(self._fields)
        self.refresh_env.clicked.connect(lambda: self.window._refresh(manual=True))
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
        self.env_source = QTabBar()
        self.env_source.setObjectName("sources")
        self.env_source.setAccessibleName("环境来源")
        self.env_source.setDrawBase(False)
        self.env_source.setExpanding(False)
        self.env_source.addTab("已有环境")
        self.env_source.addTab("新建环境")
        self.env = EnvironmentPicker()
        self.refresh_env = button("刷新")
        self.refresh_env.setIcon(icon("refresh"))
        self.refresh_env.setAccessibleName("刷新环境列表")
        self.env_name = input_box("环境名称，留空使用 Google 邮箱")
        self.env_name.setAccessibleName("新环境名称")
        environment_row = QHBoxLayout()
        environment_row.setSpacing(10)
        environment_row.addWidget(self.env_source)
        environment_row.addWidget(self.env, 1)
        environment_row.addWidget(self.refresh_env)
        environment_row.addWidget(self.env_name, 1)
        form.addLayout(environment_row)
        self.mode = _choices(inputs.MODES)
        self.mode.setAccessibleName("任务模式")
        self.task_id = input_box("留空自动生成")
        self.email_label = label("Google 邮箱", "muted")
        self.email = input_box()
        self.cid = input_box("十位客户编号")
        self.website = input_box("https://example.com")
        self.website_label = label("网站地址", "muted")
        self.email_password_label = label("HubStudio 关联邮箱密码（选填）", "muted")
        self.email_password = input_box("留空时在浏览器登录", password=True)
        self.email_password.setAccessibleName("邮箱密码")
        self.task_fields = form_row(
            form,
            [("任务模式", self.mode), ("任务编号", self.task_id), (self.website_label, self.website)],
        )
        self.account_fields = form_row(
            form,
            [
                (self.email_label, self.email),
                ("Ads CID", self.cid),
                (self.email_password_label, self.email_password),
            ],
        )
        self.new_panel, setup = _section()
        self._environment_fields(setup)
        form.addWidget(self.new_panel)
        self.materials, details = _section()
        form.addWidget(self.materials)
        self._material_fields(card(details))
        self._authorization_fields(card(details))
        self._form_defaults()

    def _material_fields(self, layout):
        self.groups = {
            section: {key: _material_field(key, title) for key, title in mapping.items()}
            for section, mapping in (("billing", inputs.BILLING), ("identity", inputs.IDENTITY))
        }
        billing, identity = self.groups["billing"], self.groups["identity"]
        self.same_name = QCheckBox("付款人与验证人相同")
        self.same_address = QCheckBox("账单与居住地址相同")
        line(layout, label("付款与验证资料（按需）", "title"), None, self.same_name, self.same_address)
        self.identity_name_label = label(inputs.IDENTITY["full_name"], "muted")
        self.name_fields = form_row(
            layout,
            [
                (inputs.BILLING["name"], billing["name"]),
                (self.identity_name_label, identity["full_name"]),
                (inputs.BILLING["street"], billing["street"]),
            ],
        )
        form_row(layout, [(inputs.BILLING[k], billing[k]) for k in ("city", "state", "zip")])
        self.residence, residence = _section()
        layout.addWidget(self.residence)
        form_row(residence, [(inputs.IDENTITY[k], identity[k]) for k in ADDRESS_FIELDS])
        self.same_name.toggled.connect(self._shared_name)
        self.same_address.toggled.connect(self.residence.setHidden)

        form_row(layout, [(inputs.BILLING[k], billing[k]) for k in ("card_number", "expiry", "cvv")])
        form_row(
            layout, [(inputs.BILLING[k], billing[k]) for k in ("advisor_contact", "email_promotions")]
        )
        form_row(
            layout,
            [
                (inputs.IDENTITY[k], identity[k])
                for k in ("manages_others", "payer_self", "eu_political")
            ],
        )
        form_row(layout, [(inputs.IDENTITY[k], identity[k]) for k in ("dob", "ssn", "document_type")])
        self.documents, attachments = _section()
        layout.addWidget(self.documents)
        self.front_label = label(inputs.IDENTITY["front"], "muted")
        self.back_label = label(inputs.IDENTITY["back"], "muted")
        self.document_fields = form_row(
            attachments, [(self.front_label, identity["front"]), (self.back_label, identity["back"])]
        )
        identity["document_type"].currentIndexChanged.connect(self._document_type)
        self._document_type()

    def _shared_name(self, same):
        self.identity_name_label.setHidden(same)
        self.groups["identity"]["full_name"].setHidden(same)
        self.name_fields.setColumnStretch(1, int(not same))
        self.name_fields.setColumnStretch(2, 2 if same else 1)

    def _document_type(self):
        fields = self.groups["identity"]
        kind = fields["document_type"].currentData()
        self.documents.setVisible(bool(kind))
        self.front_label.setText("护照图片" if kind == "passport" else "证件正面")
        for widget in (self.back_label, fields["back"]):
            widget.setVisible(kind == "drivers_license")
        self.document_fields.setColumnStretch(1, int(kind == "drivers_license"))
        for side in ("front", "back"):
            fields[side].setProperty("selected", None)
            fields[side].setText("选择图片…")

    def _authorization_fields(self, layout):
        self.amount = input_box("精确金额")
        self.amount.setAccessibleName("一次性付款金额（USD）")
        self.amount.setMaximumWidth(112)
        self.grant_status = label("", "count")
        self.toggle_grants = button("取消全选")
        self.toggle_grants.setObjectName("link")
        self.toggle_grants.clicked.connect(self._toggle_grants)
        line(
            layout,
            label("本次预授权", "title"),
            self.grant_status,
            self.toggle_grants,
            None,
            label("一次性付款金额（USD）", "muted"),
            self.amount,
        )
        controls = QGridLayout()
        controls.setVerticalSpacing(12)
        layout.addLayout(controls)
        self.grants = {}
        for i, (key, name) in enumerate(inputs.ACTIONS.items()):
            grant = QCheckBox(name)
            self.grants[key] = grant
            controls.addWidget(grant, i // 3, i % 3)
            controls.setColumnStretch(i % 3, 1)
            grant.toggled.connect(self._grant_status)
        self.grants["pay"].toggled.connect(self.amount.setEnabled)
        layout.addWidget(
            label("勾选的操作将自动执行。一次性付款须与页面金额和币种完全一致。", "muted", True)
        )

    def _grant_status(self):
        count = sum(widget.isChecked() for widget in self.grants.values())
        self.grant_status.setText(f"已选 {count} / {len(self.grants)} 项")
        self.toggle_grants.setText("取消全选" if count == len(self.grants) else "全选")

    def _toggle_grants(self):
        select = not all(grant.isChecked() for grant in self.grants.values())
        for grant in self.grants.values():
            grant.setChecked(select)

    def _form_defaults(self):
        self.mode.setCurrentIndex(self.mode.findData("create"))
        self.same_name.setChecked(True)
        self.same_address.setChecked(True)
        for grant in self.grants.values():
            grant.setChecked(True)
        self.amount.setText(DEFAULT_PAYMENT_AMOUNT)

    def _environment_fields(self, setup):
        self.proxy_type = _choices({key: key for key in inputs.PROXY_TYPES})
        self.proxy_host = input_box("IP 或主机名")
        self.proxy_port = input_box("1–65535")
        self.proxy_username = input_box("选填")
        self.proxy_password = input_box("选填", password=True)
        self.env_group = input_box("留空使用默认分组")
        self.group_names = QStringListModel(self)
        groups = QCompleter(self.group_names, self.env_group)
        groups.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        groups.setFilterMode(Qt.MatchFlag.MatchContains)
        self.env_group.setCompleter(groups)
        self.paste_proxy = button("粘贴代理")
        self.paste_proxy.setObjectName("link")
        self.paste_proxy.clicked.connect(self._paste_proxy)
        line(
            setup,
            label("代理设置", "title"),
            label("IP:端口 或 IP:端口:账号:密码", "muted"),
            None,
            self.paste_proxy,
        )
        form_row(
            setup,
            [
                ("代理类型", self.proxy_type),
                ("代理 IP / 域名（必填）", self.proxy_host),
                ("端口（必填）", self.proxy_port),
            ],
        )
        form_row(
            setup,
            [
                ("代理账号", self.proxy_username),
                ("代理密码", self.proxy_password),
                ("环境分组", self.env_group),
            ],
        )
        self.proxy_host.textChanged.connect(self._protect_proxy_input)
        self.proxy_host.editingFinished.connect(self._expand_proxy)

    def _protect_proxy_input(self, text):
        # Mask a possible inline password while typing. Splitting on the first
        # password character would append all remaining characters to the host.
        mode = QLineEdit.EchoMode
        suffix = text.partition("]")[2] if text.startswith("[") else text
        sensitive = suffix.count(":") >= 3 and not inputs.is_ipv6_host(text)
        self.proxy_host.setEchoMode(mode.Password if sensitive else mode.Normal)

    def _expand_proxy(self):
        value = self.proxy_host.text()
        if ":" not in value or inputs.is_ipv6_host(value):
            return
        try:
            parts = inputs.parse_proxy(value)
        except ClientError:
            return
        self._set_proxy(parts)

    def _paste_proxy(self):
        try:
            self._set_proxy(inputs.parse_proxy(QApplication.clipboard().text()))
        except ClientError as exc:
            self.notice.setText(str(exc))
            return
        self.notice.setText("已填入代理，请核对类型和端口。")

    def _set_proxy(self, parts):
        self.proxy_host.setText(parts["proxy_host"])
        self.proxy_port.setText(str(parts["proxy_port"]))
        self.proxy_username.setText(parts["proxy_username"])
        self.proxy_password.setText(parts["proxy_password"])

    def _new_options(self):
        self._expand_proxy()
        return {
            "name": self.env_name.text(),
            "group": self.env_group.text(),
            "email_password": self.email_password.text(),
            "proxy_type": self.proxy_type.currentData(),
            "proxy_host": self.proxy_host.text(),
            "proxy_port": self.proxy_port.text(),
            "proxy_username": self.proxy_username.text(),
            "proxy_password": self.proxy_password.text(),
        }

    def choose_environment(self, code: str):
        self.source.setCurrentIndex(Source.FORM)
        self.env_source.setCurrentIndex(EnvironmentSource.EXISTING)
        self.env.setCurrentIndex(self.env.findData(code))
        self.env.setFocus()

    @property
    def creating(self):
        return self.env_source.currentIndex() == EnvironmentSource.NEW

    def _fields(self):
        source = self.source.currentIndex()
        form = source == Source.FORM
        mode = self.mode.currentData()
        can_write = mode != "check"
        self.form.setVisible(form)
        self.env.setVisible(not self.creating)
        self.refresh_env.setVisible(not self.creating)
        self.env_name.setVisible(self.creating)
        self.new_panel.setVisible(self.creating)
        self.email_password_label.setVisible(self.creating)
        self.email_password.setVisible(self.creating)
        self.task_fields.setColumnStretch(2, int(can_write))
        self.account_fields.setColumnStretch(2, int(self.creating))
        require_email = self.creating or mode == "create"
        self.email_label.setText("Google 邮箱（必填）" if require_email else "Google 邮箱")
        self.email.setPlaceholderText("目标邮箱" if require_email else "邮箱或 CID 至少填一项")
        self.cid.setPlaceholderText("选填，10 位数字" if mode == "create" else "多账号填 10 位")
        self.website_label.setText("网站地址（必填）" if mode == "create" else "网站地址（按需）")
        self.website.setVisible(can_write)
        self.website_label.setVisible(can_write)
        self.materials.setVisible(can_write)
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
        has_environment = bool(self.env.currentData()) and not self.creating
        available = enabled and self._ready and has_environment
        self.refresh_env.setEnabled(enabled and "refresh" not in self.window._active)
        self.editor.setVisible(self.authorized and single and not self.creating)
        self.editor.setEnabled(enabled and single and not self.creating and self.authorized and logged)
        self.resource_panel.setVisible(not single or running)
        self.stats.limit.setEnabled(enabled)
        self.run.setVisible(not history and not running)
        self.clear_button.setVisible(not history and not running)
        action = "新建并执行" if self.creating else "执行任务"
        if source == Source.FILE and any(task.new_environment for task in self.imported):
            action = "新建环境并执行"
        elif not single:
            action = "开始执行"
        self.run.setText(action)
        self.run.setEnabled(
            bool(enabled and logged and self._ready and self.version)
            and (not single or self.creating or available)
            and (source != Source.FILE or bool(self.imported))
            and (source != Source.JSON or not self.json.document().isEmpty())
            and not history
        )
        form_editable = enabled or "ads-editor" in self.window._active
        self.form.setEnabled(form_editable)
        self.json.setEnabled(form_editable)
        for widget in (self.import_panel, self.clear_button):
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
        self.hub_problem.setText(self.window._last_hub_error)
        self.hub_problem.setVisible(bool(self.window._last_hub_error))
        self.env.set_rows(rows)
        groups = self.window.group_filter.options or sorted(
            {row.details.group for row in rows if row.details.group}
        )
        if groups != self.group_names.stringList():
            self.group_names.setStringList(groups)
        self._buttons()

    def _clear(self):
        self.task_id.clear()
        for item in [
            self.email,
            self.cid,
            self.website,
            self.env_name,
            self.env_group,
            self.email_password,
            self.proxy_host,
            self.proxy_port,
            self.proxy_username,
            self.proxy_password,
        ]:
            item.setText("")
        self.proxy_type.setCurrentIndex(0)
        for group in self.groups.values():
            for widget in group.values():
                if isinstance(widget, QLineEdit):
                    widget.setText("")
                elif isinstance(widget, QComboBox):
                    widget.setCurrentIndex(0)
        self._form_defaults()
        self.imported = []
        self.preview.setRowCount(0)
        self.preview.hide()
        self.json.clear()
        self.summary.setText("选择本机 Excel 工作簿或 JSON 文件。")
        self._buttons()

    def shutdown(self):
        self.cancel.set()
        self._editor_timer.stop()
        self._clear()

    def change_profile(self):
        self._clear()
        self.env.setCurrentIndex(-1)
        self.env_source.setCurrentIndex(EnvironmentSource.EXISTING)
        self.authorized = False
        self.editor.hide()
        self._editor_feedback("")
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
                        record["environment"] or "等待创建",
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
                [
                    task.task_id,
                    task.environment or "新建 · " + task.new_environment["name"],
                    inputs.MODES[task.mode],
                    grants or "无",
                ],
            )
        self.preview.setVisible(bool(self.imported))
        new_count = sum(bool(task.new_environment) for task in self.imported)
        message = f"已校验 {len(self.imported)} 条任务，同一环境按顺序执行。"
        if new_count:
            message += f" 本批将新建 {new_count} 个环境。"
        self.summary.setText(error or message)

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

    def _form_materials(self):
        # Resolve sharing at submission so edits and hidden overrides cannot get out of sync.
        billing = self.groups["billing"]
        identity = self.groups["identity"].copy()
        if self.same_name.isChecked():
            identity["full_name"] = billing["name"]
        if self.same_address.isChecked():
            identity.update({key: billing[key] for key in ADDRESS_FIELDS})
        params = {}
        for group, fields in (("billing", billing), ("identity", identity)):
            values = {name: _read_field(widget) for name, widget in fields.items()}
            params[group] = {k: v for k, v in values.items() if v not in ("", None)}
        return params

    def _request(self):
        if self.source.currentIndex() == Source.JSON:
            return inputs.parse_json_tasks(self.json.toPlainText())
        if self.source.currentIndex() == Source.FILE:
            return self.imported
        params = {"email": self.email.text(), "cid": self.cid.text()}
        auth = {}
        if self.mode.currentData() != "check":
            params["website_url"] = self.website.text()
            params.update(self._form_materials())
            auth["actions"] = [key for key, grant in self.grants.items() if grant.isChecked()]
            if "pay" in auth["actions"]:
                auth.update(amount=self.amount.text(), currency="USD")
        return [
            inputs.parse_request(
                {
                    "environment": "" if self.creating else self.env.currentData() or "",
                    "new_environment": self._new_options() if self.creating else {},
                    "task_id": self.task_id.text() or uuid4().hex,
                    "mode": self.mode.currentData(),
                    "params": params,
                    "authorization": auth,
                }
            )
        ]

    def _launch(self, name, operation):
        self.cancel.clear()
        if name == "ads-editor":
            self._editor_started = time.monotonic()
            self.editor_stop.setEnabled(True)
            self.editor_stop.show()
            self._editor_timer.start(1000)
            self._editor_feedback("正在准备打开 Automa 编辑器…")
        else:
            self.pause.show()
            self.pause.setEnabled(True)
            self._editor_feedback("")
            self.notice.setText("正在启动任务…")
        self.window.set_account_enabled(False)
        self.window.check_button.setEnabled(False)
        if name == "ads-run":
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
        existing = self.source.currentIndex() == Source.FORM and not self.creating
        row = self.env.current_row() if existing else None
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
                expected_team=row.team if row else None,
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

    def _stop_editor(self):
        self.cancel.set()
        self.editor_stop.setEnabled(False)
        self._editor_feedback("正在结束调试，等待当前步骤确认…")

    @Slot(str)
    def _update_editor_progress(self, message):
        if self._editor_started is not None and not self.cancel.is_set():
            self._editor_feedback(message)

    def _editor_feedback(self, message):
        self._editor_message = message
        self._show_editor_feedback()

    def _show_editor_feedback(self):
        message = self._editor_message
        if self._editor_started is not None:
            seconds = int(time.monotonic() - self._editor_started)
            message = f"{message}  已用时 {seconds} 秒"
        self.editor_notice.setText(message)
        self.editor_banner.setVisible(bool(message))

    def _editor(self):
        if not self.editor.isEnabled():
            return
        env = self.env.currentData()
        if not env:
            value, accepted = QInputDialog.getText(self.window, "管理员调试", "HubStudio 环境 ID")
            if not accepted or not self.editor.isEnabled():
                return
            env = value.strip()
            if not re.fullmatch(r"[1-9][0-9]{0,31}", env):
                self._editor_feedback("请输入有效的 HubStudio 环境 ID。")
                return
        row = self.env.current_row()
        team = row.team if row and row.code == env else self.window.hub.api.groups.get(env, "")
        self._launch(
            "ads-editor",
            lambda: ads.open_editor(
                self.root,
                env,
                expected_team=team,
                ready=self.editor_progress.emit,
                stop=self.cancel.is_set,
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
            if name == "ads-editor":
                self._editor_started = None
                self._editor_timer.stop()
                self.editor_stop.hide()
                self._editor_feedback(error or "编辑器调试已结束。")
            elif error:
                self.notice.setText(error)
            elif len(value) == 1:
                self.notice.setText(value[0]["message"])
            else:
                waiting = sum(item["status"] == "queued" for item in value)
                self.notice.setText(
                    f"本轮已处理 {len(value) - waiting} 项，待执行 {waiting} 项。请在执行记录中核对结果。"
                )
            self.reload()
            if name == "ads-run":
                self.window._hub_ready = False
                self.window._next_list_load = 0.0
            self.window._render()
            self.window._refresh(status_only=name == "ads-editor")
            self.window._send_events()
            self.window._measure()
        self._buttons()
