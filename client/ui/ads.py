"""Member execution and administrator entry to the local Automa editor."""

import re
import time
from collections import Counter
from datetime import datetime
from enum import IntEnum
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QObject, QSignalBlocker, QStringListModel, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QColor, QKeySequence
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
    QVBoxLayout,
    QWidget,
)

from contracts.tasks import TaskEvent

from .. import ads, ads_catalog
from .. import ads_inputs as inputs
from ..ads_license import recognize_license
from ..ads_state import RESUMABLE, created_project
from ..storage import ClientError
from ..tasks import journal
from ..workflows import bundle, plugin_update
from .controls import (
    Choice,
    FormTabBar,
    ImagePicker,
    button,
    card,
    form_row,
    icon,
    input_box,
    label,
    line,
)
from .environment_picker import EnvironmentPicker
from .tasks import AdsLogWindow, TaskResources, put, show_timeline, table

ADDRESS_FIELDS = ("street", "city", "state", "zip")
LICENSE_FIELDS = ("full_name", *ADDRESS_FIELDS, "dob")
DEFAULT_PAYMENT_AMOUNT = "50"
FORM_IDENTITY_ANSWERS = {"manages_others": False, "payer_self": True, "eu_political": False}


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


class _ProxyHostEdit(QLineEdit):
    def __init__(self, expand_proxy):
        super().__init__()
        self.expand_proxy = expand_proxy

    def paste(self):
        if self.isReadOnly() or not self.expand_proxy(QApplication.clipboard().text()):
            super().paste()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Paste):
            self.paste()
            event.accept()
            return
        super().keyPressEvent(event)

    def createStandardContextMenu(self):
        menu = super().createStandardContextMenu()
        action = menu.findChild(QAction, "edit-paste")
        if action is not None:
            # Route the native menu's Paste through the same expansion as the keyboard shortcut.
            action.triggered.disconnect()
            action.triggered.connect(self.paste)
        return menu

    def contextMenuEvent(self, event):
        menu = self.createStandardContextMenu()
        try:
            menu.exec(event.globalPos())
        finally:
            menu.deleteLater()


def _material_field(key, title):
    if key == "document_type":
        field = _choices({None: "未指定", **inputs.DOCUMENTS})
    elif key in ("front", "back"):
        field = ImagePicker(title)
    else:
        field = input_box()
    field.setAccessibleName(title)
    return field


def _read_field(widget):
    if isinstance(widget, QLineEdit):
        return widget.text().strip()
    if isinstance(widget, QComboBox):
        return widget.currentData()
    filename = widget.property("selected")
    return Path(filename) if filename else None


def _share_field(checkbox, source, target):
    def preview(text):
        if checkbox.isChecked():
            target.setText(text)

    def share(checked):
        if checked:
            target.setProperty("independent_text", target.text())
            preview(source.text())
        else:
            target.setText(target.property("independent_text") or "")
        target.setEnabled(not checked)

    source.textChanged.connect(preview)
    checkbox.toggled.connect(share)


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
        self._license_images: dict[str, tuple[str, Path]] = {}
        self._license_results: dict[str, dict[str, str]] = {}
        self._license_active: tuple[str, Path] | None = None
        self._license_autofill: dict[QLineEdit, str] = {}

        self.version_label = label("等待同步", "muted")
        self.plugin_version_label = label("正在读取 Automa 插件版本…", "muted", True)
        self.plugin_version_label.setToolTip("显示下次打开浏览器环境时使用的 Automa 插件版本。")
        self.sync_button = button("同步工作流")
        self.plugin_button = button("更新插件")
        self.plugin_button.setToolTip("从总控检查并安装兼容的 Automa 插件。")
        self.view_log = button("查看日志")
        self._log_window: AdsLogWindow | None = None
        self.editor = button("管理员调试")
        self.editor.hide()
        line(
            window.ads_header,
            label("Google Ads", "heading"),
            self.version_label,
            None,
            self.editor,
        )
        line(window.ads_header, self.plugin_version_label, None, self.sync_button, self.plugin_button)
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
        self._history_timer = QTimer(self)
        self._history_timer.setSingleShot(True)
        self._history_timer.timeout.connect(self._show_progress_rows)
        self.progress.connect(self._progress, Qt.ConnectionType.QueuedConnection)
        task_status = QHBoxLayout()
        task_status.setSpacing(10)
        task_status.addWidget(self.notice, 1)
        task_status.addWidget(self.pause)
        window.ads_header.addLayout(task_status)
        self.source = FormTabBar()
        self.source.setObjectName("sources")
        self.source.setAccessibleName("Google Ads 任务")
        self.source.setExpanding(False)
        self.source.setDrawBase(False)
        for name in ["单条任务", "批量导入", "粘贴 JSON", "执行记录"]:
            self.source.addTab(name)
        line(parent, self.source, None, self.view_log)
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
        self.recover = button("恢复原任务")
        self.recover.setToolTip("核对原环境中的 Ads 账号和商家资料页后，接续这条任务记录。")
        self.supplement = button("补充资料并继续")
        line(recent, self.batch_selector, None, self.steps, self.supplement, self.proceed, self.recover)
        self.table = table(["任务编号", "环境 ID", "模式", "步骤", "结果", "更新时间"])
        self.table.horizontalHeader().setMinimumSectionSize(82)
        self.table.setMinimumHeight(230)
        recent.addWidget(self.table)
        self.detail = label("", "muted", True)
        recent.addWidget(self.detail)
        self.api_continue = button("查询并接续 API")
        self.api_continue.clicked.connect(lambda: self._continue(continue_api=True))
        self.reveal_project = button("查看新项目 ID")
        self.reveal_project.clicked.connect(self._show_project)
        self.project_value = label("", "muted", True)
        self.project_value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.project_value.hide()
        self._project_timer = QTimer(self)
        self._project_timer.setSingleShot(True)
        self._project_timer.timeout.connect(self._hide_project)
        line(recent, self.api_continue, self.reveal_project, self.project_value, None)
        recent.addWidget(self.stats.sync_note)
        parent.addWidget(self.history_panel)
        parent.addStretch()

        self.source.currentChanged.connect(self._fields)
        self.env_source.currentChanged.connect(self._fields)
        self.refresh_env.clicked.connect(lambda: self.window._refresh(manual=True))
        self.mode.currentIndexChanged.connect(self._fields)
        self.api_after_signup.toggled.connect(self._fields)
        self.api_grants["create_project"].toggled.connect(self._fields)
        self.groups["identity"]["document_type"].currentIndexChanged.connect(self._buttons)
        self.env.currentIndexChanged.connect(self._buttons)
        self.json.textChanged.connect(self._buttons)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.itemDoubleClicked.connect(self._show_steps)
        self.steps.clicked.connect(self._show_steps)
        self.view_log.clicked.connect(self._show_log)
        self.batch_selector.currentIndexChanged.connect(self._batch_changed)
        self.sync_button.clicked.connect(self._sync_catalog)
        self.plugin_button.clicked.connect(self._update_plugin)
        self.run.clicked.connect(self._start)
        self.pause.clicked.connect(self._pause)
        self.editor.clicked.connect(self._editor)
        self.proceed.clicked.connect(self._continue)
        self.recover.clicked.connect(self._recover_intro)
        self.supplement.clicked.connect(self._supplement)
        self.template.clicked.connect(self._template)
        self.select_file.clicked.connect(self._choose)
        self.clear_button.clicked.connect(self._clear)
        self.window._submit("ads-plugin-version", lambda: bundle.active_version(self.root))
        self._fields()

    def _form_fields(self, form):
        self.env_source = FormTabBar()
        self.env_source.setObjectName("sources")
        self.env_source.setAccessibleName("环境来源")
        self.env_source.setDrawBase(False)
        self.env_source.setExpanding(False)
        self.env_source.addTab("已有环境")
        self.env_source.addTab("新建环境")
        self.env_source.setCurrentIndex(EnvironmentSource.NEW)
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
        self.email = input_box("目标邮箱")
        self.website = input_box("https://example.com")
        self.website_label = label("网站地址", "muted")
        self.email_password = input_box("Google 账号密码")
        self.email_password.setAccessibleName("邮箱密码")
        self.otp_secret = input_box("验证器 Base32 设置密钥")
        self.otp_secret.setAccessibleName("Google 2FA 密钥")
        form_row(
            form,
            [("任务模式", self.mode), ("任务编号", self.task_id), (self.website_label, self.website)],
        )
        form_row(
            form,
            [
                ("Google 邮箱（必填）", self.email),
                ("HubStudio 关联邮箱密码（选填）", self.email_password),
                ("Google 2FA 密钥（选填）", self.otp_secret),
            ],
        )
        self.new_panel, setup = _section()
        self._environment_fields(setup)
        form.addWidget(self.new_panel)
        self.materials, details = _section()
        form.addWidget(self.materials)
        self._material_fields(card(details))
        self._authorization_fields(card(details))
        self.api_panel, api = _section()
        form.addWidget(self.api_panel)
        panel = card(api)
        self.api_caption = label("Ads API 接入（可选）", "title")
        self.api_after_signup = QCheckBox("验证通过后接入 Ads API")
        line(panel, self.api_caption, None, self.api_after_signup)
        self.api_grants = {key: QCheckBox(name) for key, name in inputs.API_ACTIONS.items()}
        line(panel, *self.api_grants.values(), None)
        self.api_hint = label("", "muted", True)
        panel.addWidget(self.api_hint)
        self._form_defaults()

    def _material_fields(self, layout):
        self.groups = {
            section: {
                key: _material_field(key, title)
                for key, title in mapping.items()
                if key not in inputs.BOOLEAN_FIELDS
            }
            for section, mapping in (("billing", inputs.BILLING), ("identity", inputs.IDENTITY))
        }
        billing, identity = self.groups["billing"], self.groups["identity"]
        self.same_name = QCheckBox("付款人与验证人相同")
        self.same_address = QCheckBox("账单与居住地址相同")
        line(layout, label("付款与验证资料（按需）", "title"), None, self.same_name, self.same_address)
        form_row(
            layout,
            [
                (inputs.BILLING["name"], billing["name"]),
                (inputs.IDENTITY["full_name"], identity["full_name"]),
                (inputs.BILLING["street"], billing["street"]),
            ],
        )
        form_row(layout, [(inputs.BILLING[k], billing[k]) for k in ("city", "state", "zip")])
        form_row(layout, [(inputs.IDENTITY[k], identity[k]) for k in ADDRESS_FIELDS])
        _share_field(self.same_name, billing["name"], identity["full_name"])
        for key in ADDRESS_FIELDS:
            _share_field(self.same_address, billing[key], identity[key])

        form_row(layout, [(inputs.BILLING[k], billing[k]) for k in ("card_number", "expiry", "cvv")])
        form_row(layout, [(inputs.IDENTITY[k], identity[k]) for k in ("dob", "ssn", "document_type")])
        self.documents, attachments = _section()
        layout.addWidget(self.documents)
        self.front_label = label(inputs.IDENTITY["front"], "muted")
        self.back_label = label(inputs.IDENTITY["back"], "muted")
        form_row(
            attachments, [(self.front_label, identity["front"]), (self.back_label, identity["back"])]
        )
        self.license_status = label("", "muted", True)
        self.license_status.setAccessibleName("驾照识别状态")
        attachments.addWidget(self.license_status)
        identity["front"].selection_changed.connect(lambda path: self._license_selected("front", path))
        identity["back"].selection_changed.connect(lambda path: self._license_selected("back", path))
        self.same_name.toggled.connect(self._apply_license)
        self.same_address.toggled.connect(self._apply_license)
        identity["document_type"].currentIndexChanged.connect(self._document_type)
        self._document_type()

    def _document_type(self):
        fields = self.groups["identity"]
        kind = fields["document_type"].currentData()
        self.documents.setEnabled(bool(kind))
        self.front_label.setText("护照图片" if kind == "passport" else "证件正面")
        for widget in (self.back_label, fields["back"]):
            widget.setEnabled(kind == "drivers_license")
        self.license_status.setVisible(kind == "drivers_license")
        self._reset_license()
        for side in ("front", "back"):
            fields[side].clear()

    def _reset_license(self):
        self._license_images.clear()
        self._license_results.clear()
        self._apply_license()

    def _license_selected(self, side: str, filename: str):
        if self.groups["identity"]["document_type"].currentData() != "drivers_license":
            return
        if filename:
            self._license_images[side] = (side, Path(filename))
        else:
            self._license_images.pop(side, None)
        self._license_results.pop(side, None)
        self._apply_license()
        self._scan_license()
        self._buttons()

    def _scan_license(self):
        if self._license_active is None:
            for side, selection in self._license_images.items():
                if side not in self._license_results:
                    self._license_active = selection
                    self.window._submit("ads-license", lambda: recognize_license(selection[1], side))
                    break

    @property
    def _license_pending(self):
        return bool(self._license_images.keys() - self._license_results.keys())

    def _fill_license_field(self, widget: QLineEdit, value: str, *, saved: bool = False):
        # A shared identity field displays the billing value and stores its own value separately.
        current = (widget.property("independent_text") or "") if saved else widget.text()
        previous = self._license_autofill.pop(widget, None)
        if current.strip() and current != previous:
            return
        if value:
            self._license_autofill[widget] = value
        if value != current and (value or previous):
            if saved:
                widget.setProperty("independent_text", value)
            else:
                widget.setText(value)

    def _apply_license(self):
        front = self._license_results.get("front", {})
        back = self._license_results.get("back", {})
        conflict = any(
            front[key].casefold() != back[key].casefold() for key in front.keys() & back.keys()
        )
        values = {**({} if conflict else front), **back}
        billing, identity = self.groups["billing"], self.groups["identity"]
        self._fill_license_field(identity["dob"], values.get("dob", ""))
        for key in ("full_name", *ADDRESS_FIELDS):
            shared = (self.same_name if key == "full_name" else self.same_address).isChecked()
            pay = billing["name" if key == "full_name" else key]
            verify = identity[key]
            value = values.get(key, "")
            self._fill_license_field(pay, value if shared else "")
            self._fill_license_field(verify, "" if shared else value, saved=shared)

        if self._license_pending:
            message = "正在本机识别驾照…"
        elif conflict:
            message = "正反面识别结果有差异，请核对表单。"
        elif len(values) == len(LICENSE_FIELDS):
            message = "已识别姓名、地址和出生日期，请核对表单。"
        elif values:
            message = f"已识别 {len(values)}/{len(LICENSE_FIELDS)} 项，请核对表单并补全缺项。"
        elif self._license_images:
            message = "未能识别，请换用清晰的美国驾照图片或手动填写。"
        else:
            message = "选择美国驾照正面或背面后，将在本机识别姓名、地址和出生日期。"
        self.license_status.setText(message)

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
            label(
                "勾选即授权自动执行，包括同意条款、提交本人验证资料及实际付款。付款前后均核对金额和币种。",
                "muted",
                True,
            )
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
        document = self.groups["identity"]["document_type"]
        document.setCurrentIndex(document.findData("drivers_license"))
        self.same_name.setChecked(True)
        self.same_address.setChecked(True)
        for grant in self.grants.values():
            grant.setChecked(True)
        self.amount.setText(DEFAULT_PAYMENT_AMOUNT)
        self.api_after_signup.setChecked(False)
        for grant in self.api_grants.values():
            grant.setChecked(True)

    def _environment_fields(self, setup):
        self.proxy_type = _choices({key: key for key in inputs.PROXY_TYPES})
        self.proxy_host = _ProxyHostEdit(self._expand_proxy)
        self.proxy_host.setPlaceholderText("IP、主机名或完整代理")
        self.proxy_port = input_box("1–65535")
        self.proxy_username = input_box("选填")
        self.proxy_password = input_box("选填")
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
        self.proxy_host.editingFinished.connect(self._expand_proxy)

    def _expand_proxy(self, value=None) -> bool:
        if value is None:
            value = self.proxy_host.text()
        if ":" not in value or inputs.is_ipv6_host(value):
            return False
        try:
            parts = inputs.parse_proxy(value)
        except ClientError:
            return False
        self._set_proxy(parts)
        return True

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
            "otp_secret": self.otp_secret.text(),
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

    @property
    def _api_enabled(self):
        mode = self.mode.currentData()
        return mode == "api" or (mode in {"create", "resume"} and self.api_after_signup.isChecked())

    def _fields(self):
        source = self.source.currentIndex()
        form = source == Source.FORM
        mode = self.mode.currentData()
        can_write = mode in {"create", "resume"}
        api_only = mode == "api"
        self.api_panel.setEnabled(mode != "check")
        self.api_caption.setText("Ads API 接入" if api_only else "Ads API 接入（可选）")
        self.api_after_signup.setVisible(not api_only)
        enabled = self._api_enabled
        create_project = self.api_grants["create_project"].isChecked()
        for key, grant in self.api_grants.items():
            grant.setEnabled(enabled and (key == "create_project" or create_project))
        hint = ""
        if enabled:
            hint = (
                "将为目标 Google 账号创建新的 Cloud 项目。"
                if create_project
                else "请勾选「创建独立 Cloud 项目」后执行。"
            )
        self.api_hint.setText(hint)
        self.api_hint.setVisible(bool(hint))
        self.form.setVisible(form)
        self.env.setEnabled(not self.creating)
        self.env_name.setEnabled(self.creating)
        self.new_panel.setEnabled(self.creating)
        self.email_password.setEnabled(self.creating)
        self.otp_secret.setEnabled(self.creating)
        self.website_label.setText("网站地址（必填）" if mode == "create" else "网站地址（按需）")
        self.website.setEnabled(can_write)
        self.website_label.setEnabled(can_write)
        self.materials.setEnabled(can_write)
        self.import_panel.setVisible(source == Source.FILE)
        self.json.setVisible(source == Source.JSON)
        self.history_panel.setVisible(source == Source.HISTORY)
        if source == Source.HISTORY:
            self.reload()
        else:
            self._hide_project()
        self._buttons()

    def _buttons(self):
        enabled = not self._locked and not self.window._active.intersection(
            {"ads-sync", "ads-load", "ads-run", "ads-editor", "ads-template", "ads-plugin-update"}
        )
        logged = bool(self.window.profile.token_ref)
        source = self.source.currentIndex()
        single = source == Source.FORM
        history = source == Source.HISTORY
        running = bool(self.window._active & {"ads-run", "ads-editor"})
        self.sync_button.setEnabled(logged and enabled)
        self.plugin_button.setEnabled(
            logged
            and enabled
            and not self.window._changing_account
            and "ads-plugin-version" not in self.window._active
        )
        self.view_log.setEnabled(logged and not self.window._changing_account)
        has_environment = bool(self.env.currentData()) and not self.creating
        available = enabled and self._ready and has_environment
        self.refresh_env.setEnabled(
            enabled and not self.creating and "refresh" not in self.window._active
        )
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
        reading_license = (
            single and self.mode.currentData() in {"create", "resume"} and self._license_pending
        )
        missing_project_grant = (
            single and self._api_enabled and not self.api_grants["create_project"].isChecked()
        )
        self.run.setEnabled(
            bool(enabled and logged and self._ready and self.version)
            and (not single or self.creating or available)
            and not reading_license
            and not missing_project_grant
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

    def _show_log(self):
        profile = self.window.profile
        if not profile.token_ref or self.window._changing_account:
            return
        if self._log_window is None:
            self._log_window = AdsLogWindow(self.window, self.root, profile.device_id)
        run_id = self._selected_run() if self.source.currentIndex() == Source.HISTORY else None
        self._log_window.open_for(run_id)

    def _close_log(self):
        if self._log_window is not None:
            self._log_window.close()
            self._log_window.deleteLater()
            self._log_window = None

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
        recovery = bool(selected and selected.get("can_recover_intro") is True)
        can_continue = bool(
            selected
            and selected["status"] in RESUMABLE
            and not self._locked
            and not self.window._changing_account
            and self.window.profile.token_ref
            and not self.window._active.intersection(
                {"ads-sync", "ads-load", "ads-run", "ads-editor", "ads-plugin-update"}
            )
        )
        self.api_continue.setVisible(
            bool(selected and selected.get("api_planned") is not None and selected["mode"] == "check")
        )
        self.api_continue.setEnabled(can_continue)
        self.reveal_project.setVisible(bool(selected and selected.get("created_project")))
        self.reveal_project.setEnabled(
            not self.window._changing_account and bool(self.window.profile.token_ref)
        )
        if not selected or selected["task_id"] != getattr(self, "_revealed_task", None):
            self._hide_project()
        self.supplement.setVisible(
            bool(
                selected
                and not recovery
                and (selected["mode"] not in {"check", "api"} or selected.get("can_supplement"))
                and selected["status"] in ("paused", "supplement")
            )
        )
        self.supplement.setEnabled(can_continue and not recovery)
        self.proceed.setVisible(not self.batch_selector.currentData() and not recovery)
        self.proceed.setEnabled(can_continue and not recovery)
        self.recover.setVisible(recovery)
        self.recover.setEnabled(can_continue and recovery)
        action = "继续所选任务"
        if selected and (
            selected["status"] in {"reviewing", "api_pending"} or selected.get("api_planned") is not None
        ):
            action = "继续查询"
        if selected and _unstarted(selected):
            action = "启动所选任务"
        self.proceed.setText(action)
        if selected:
            text = f"v{selected['version']}  ·  {selected['message']}"
            if recovery:
                text += "  点击「恢复原任务」可核对原环境中的商家资料页。"
            if "api_planned" in selected:
                actions = "、".join(inputs.API_ACTIONS[key] for key in selected["api_planned"])
                text += "  选择接续 API 后将执行“" + (actions or "只读核对") + "”。"
            self.detail.setText(text)
        elif self.batch_selector.currentData():
            self.detail.setText("双击记录查看执行步骤。")
        elif self.records:
            self.detail.setText("选择任务查看结果，或按批次查询历次执行步骤。")
        else:
            self.detail.setText("暂无执行记录")

    def _hide_project(self):
        self._revealed_task = None
        self.project_value.clear()
        self.project_value.hide()
        self._project_timer.stop()

    def _show_project(self):
        record = self._selected_record()
        if not record or not record.get("created_project"):
            return
        try:
            project = created_project(self.root, record["task_id"])
        except ClientError as exc:
            self.notice.setText(str(exc))
            return
        self._revealed_task = record["task_id"]
        self.project_value.setText(project)
        self.project_value.show()
        self._project_timer.start(30000)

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
        self._reset_license()
        self.task_id.clear()
        for item in [
            self.email,
            self.website,
            self.env_name,
            self.env_group,
            self.email_password,
            self.otp_secret,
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
                    widget.clear()
                    widget.setProperty("independent_text", None)
                elif isinstance(widget, ImagePicker):
                    widget.clear()
        self._form_defaults()
        self.imported = []
        self.preview.setRowCount(0)
        self.preview.hide()
        self.json.clear()
        self.summary.setText("选择本机 Excel 工作簿或 JSON 文件。")
        self._buttons()

    def shutdown(self):
        self.cancel.set()
        self._close_log()
        self._editor_timer.stop()
        self._history_timer.stop()
        self._hide_project()
        self._clear()

    def change_profile(self):
        self._close_log()
        self._hide_project()
        self._clear()
        self.env.setCurrentIndex(-1)
        self.env_source.setCurrentIndex(EnvironmentSource.NEW)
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

    def _update_plugin(self):
        if not self.plugin_button.isEnabled():
            return
        self.notice.setText("正在检查 Automa 插件更新…")
        self.window._submit("ads-plugin-update", lambda: plugin_update.sync(self.root))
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
                        journal.STEPS["queue" if _unstarted(record) else record["stage"]],
                        _outcome(record),
                        datetime.fromisoformat(record["updated"]).astimezone().strftime("%m-%d %H:%M"),
                    ]
                    put(self.table, i, values)
                    self._color_result(i, record["status"])
                    if selected and record["task_id"] == selected["task_id"]:
                        self.table.selectRow(i)
        self._buttons()

    def _color_result(self, index, status):
        if status in ("verified", "completed", "api_approved"):
            self.table.item(index, 4).setForeground(QColor("#07815E"))
        elif status in ("failed", "rejected", "api_denied"):
            self.table.item(index, 4).setForeground(QColor("#B22D38"))
        elif status in ("paused", "supplement", "unknown", "api_pending", "api_test", "api_disabled"):
            self.table.item(index, 4).setForeground(QColor("#A35B0A"))

    def _import_preview(self, tasks, error):
        self.imported = tasks or []
        self.preview.setRowCount(len(self.imported))
        for i, task in enumerate(self.imported):
            grants = "、".join(inputs.ALL_ACTIONS[key] for key in task.authorization["actions"])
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
        # Resolve sharing at submission independently of the displayed field previews.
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
        params["identity"].update(FORM_IDENTITY_ANSWERS)
        return params

    def _request(self):
        if self.source.currentIndex() == Source.JSON:
            return inputs.parse_json_tasks(self.json.toPlainText())
        if self.source.currentIndex() == Source.FILE:
            return self.imported
        email = self.email.text().strip()
        if not email:
            raise ClientError("请填写目标 Google 邮箱。")
        params = {"email": email}
        auth = {}
        mode = self.mode.currentData()
        if mode in {"create", "resume"}:
            params["website_url"] = self.website.text()
            params.update(self._form_materials())
            auth["actions"] = [key for key, grant in self.grants.items() if grant.isChecked()]
            if "pay" in auth["actions"]:
                auth.update(amount=self.amount.text(), currency="USD")
        if self._api_enabled:
            if not self.api_grants["create_project"].isChecked():
                raise ClientError("请勾选「创建独立 Cloud 项目」后执行 Ads API 接入。")
            params["api_project"] = "new"
            auth.setdefault("actions", []).extend(
                key for key, grant in self.api_grants.items() if grant.isChecked()
            )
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

    def _continue(self, *, supplement=None, continue_api=False):
        record = self._selected_record()
        if record and self.proceed.isEnabled():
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
                        continue_api=continue_api,
                    )
                ],
            )

    def _recover_intro(self):
        record = self._selected_record()
        if not (record and record.get("can_recover_intro") is True and self.recover.isEnabled()):
            return
        self.usage = (1, 0, None)
        self._launch(
            "ads-run",
            lambda: [
                ads.recover_intro(
                    self.root,
                    record["task_id"],
                    self.progress.emit,
                    self.cancel.is_set,
                    hub=self.window.hub,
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
        elif name == "ads-plugin-version":
            self.plugin_version_label.setText(
                "Automa 插件版本不可用" if error else f"Automa 插件 v{value}"
            )
        elif name == "ads-plugin-update":
            if error:
                self.notice.setText(error)
            else:
                version, changed = value
                self.plugin_version_label.setText(f"Automa 插件 v{version}")
                self.notice.setText(
                    f"Automa 插件已更新至 v{version}，下次打开浏览器环境时生效。"
                    if changed
                    else f"当前 Automa 插件为 v{version}，没有可安装的更新。"
                )
        elif name == "ads-load":
            self._import_preview(value, error)
        elif name == "ads-template":
            self.notice.setText(error or "已保存 Google Ads 任务模板。")
        elif name == "ads-license":
            selection, self._license_active = self._license_active, None
            # A new selection supersedes this read, including selecting the same filename again.
            if selection and self._license_images.get(selection[0]) is selection:
                self._license_results[selection[0]] = value or {}
                self._apply_license()
            self._scan_license()
        elif name in ("ads-run", "ads-editor"):
            self._history_timer.stop()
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
            else:
                self.notice.setText(_run_summary(value))
            self.reload()
            if name == "ads-run":
                self.window._hub_ready = False
                self.window._next_list_load = 0.0
            self.window._render()
            self.window._refresh(status_only=name == "ads-editor")
            self.window._send_events()
            self.window._measure()
        self._buttons()
