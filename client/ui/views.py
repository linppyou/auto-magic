"""Desktop navigation, settings and environment controls."""

import platform
from enum import IntEnum
from html import escape

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import reporting
from ..branding import application_icon
from ..version import APP_VERSION, UPDATER_VERSION
from .controls import button, card, form_row, icon, input_box, label, line
from .environments import EnvironmentTable, FilterButton, matches

STYLE = """
QMainWindow, QDialog, QWidget#canvas { background: white; }
QWidget { color: #192131; font-size: 14px; }
QWidget#rail { background: #f7f8fb; border-right: 1px solid #e5e8ef; }
#rail QLabel { color: #657085; font-size: 12px; }
#rail QLabel#brand { color: #101933; font-weight: 700; font-size: 19px; letter-spacing: -0.6px; }
#rail QLabel#device { color: #242d41; font-weight: 600; font-size: 14px; }
#rail QPushButton { text-align: left; padding: 12px 13px; background: transparent;
    border: none; color: #49556c; font-size: 14px; font-weight: 500; }
#rail QPushButton:hover { background: #eff1f6; }
#rail QPushButton:checked { background: #e8eeff; color: #2449e6; font-weight: 600; }
#rail QFrame#divider { background: #e2e6ee; max-height: 1px; }
QLabel#heading { font-size: 24px; font-weight: 650; color: #121b30; }
QLabel#title { font-size: 16px; font-weight: 600; }
QLabel#count { color: #545f74; background: #eff2f7; border-radius: 5px; padding: 3px 8px;
    font-size: 13px; font-weight: 600; }
QLabel#version { font-size: 34px; font-weight: 700; color: #2d50ed; }
QLabel#muted { color: #657085; font-size: 13px; }
QLabel#feedback { color: #334b88; font-size: 13px; }
QFrame#card { border: 0; border-top: 1px solid #e5e8ef; background: white; }
QLineEdit, QComboBox, QPlainTextEdit, QSpinBox { background: white; padding: 7px 10px; min-height: 20px;
    border: 1px solid #d9dfe9; border-radius: 7px; selection-background-color: #2d50ed; }
QSpinBox { padding: 4px 7px; }
QComboBox { padding-right: 24px; }
QComboBox::drop-down { border: none; width: 24px; }
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QSpinBox:focus { border-color: #3157fa; }
QLineEdit:read-only { color: #5d6a82; background: #f7f8fb; }
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled { color: #7d8799; background: #f6f8fb; }
QPushButton { border-radius: 7px; padding: 8px 14px; min-height: 18px; background: white;
    border: 1px solid #d9dfe9; color: #303b51; font-weight: 500; }
QPushButton:hover, QPushButton:focus { background: #f6f8ff; border-color: #aabbff; color: #2449e6; }
QPushButton#primary { background: #2d50ed; border-color: #2d50ed; color: white; font-weight: 550; }
QPushButton#primary:hover { background: #2344d2; }
QPushButton#primary:focus { border-color: #142e9f; }
QPushButton#filter { font-size: 13px; padding: 8px 14px; }
QPushButton#filter::menu-indicator { subcontrol-position: center right; right: 7px; }
QPushButton#row, QPushButton#link { color: #2d50ed; font-size: 13px; border: none; padding: 5px 6px; }
QPushButton#row { background: #edf1ff; }
QPushButton#row:hover, QPushButton#link:hover { background: #e1e9ff; }
QPushButton:disabled, QPushButton#primary:disabled, QPushButton#row:disabled, QPushButton#link:disabled {
    color: #8894a6; border-color: #e5e8ef; background: #f4f6f9; }
QMenu, QComboBox QAbstractItemView { background: white; color: #192131; padding: 4px;
    selection-background-color: #eaf0ff; selection-color: #2344d2; border: 1px solid #dde2ec; }
QMenu::item { padding: 7px 24px; }
QMenu::item:selected { color: #2449e6; background: #eaf0ff; }
QHeaderView::section { background: #f5f7fb; color: #59657b; padding: 10px 8px;
    border: none; font-size: 13px; font-weight: 500; }
QTableWidget { border: none; background: white; selection-background-color: #eaf0ff; selection-color: #203ba8; }
QTableWidget::item { padding: 0 6px; border-bottom: 1px solid #e8ebf1; font-size: 13px; }
QTableWidget::item:selected { color: #203ba8; background: #eaf0ff; }
QScrollArea, QWidget#content { background: transparent; border: 0; }
QProgressBar { background: #e5eaff; border: none; border-radius: 3px; max-height: 6px; }
QProgressBar::chunk { background: #3157fa; border-radius: 3px; }
QTabBar::tab { color: #57647b; background: white; padding: 9px 14px;
    border-bottom: 2px solid #e5e8ef; font-size: 13px; }
QTabBar::tab:selected { color: #2d50ed; border-color: #2d50ed; font-weight: 600; }
QTabBar::tab:hover { color: #2449e6; }
QTabBar#sources::tab { background: #f3f5f9; font-size: 14px; padding: 8px 16px;
    border: 1px solid #f3f5f9; }
QTabBar#sources::tab:first { border-top-left-radius: 7px; border-bottom-left-radius: 7px; }
QTabBar#sources::tab:last { border-top-right-radius: 7px; border-bottom-right-radius: 7px; }
QTabBar#sources::tab:selected { background: #e8eeff; color: #2449e6; border-color: #e8eeff; }
"""


class Page(IntEnum):
    ENVIRONMENTS = 0
    SETTINGS = 1
    UPDATES = 2
    PREVIEW = 3
    PREVIEW_BATCH = 4
    ADS = 5


class Desktop(QMainWindow):
    def __init__(self, profile, *, preview=False):
        super().__init__()
        self.setWindowTitle("Auto Magic")
        self.setWindowIcon(application_icon())
        self.setStyleSheet(STYLE)
        desktop = self.screen().availableGeometry()
        self.setMinimumSize(800, 520)
        self.resize(min(1280, desktop.width() - 30), min(820, desktop.height() - 58))
        canvas = QWidget()
        canvas.setObjectName("canvas")
        self.setCentralWidget(canvas)
        shell = QHBoxLayout(canvas)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(188)
        shell.addWidget(rail)
        self.pages = QStackedWidget()
        self._page_widgets = {}
        shell.addWidget(self.pages, 1)
        sidebar = QVBoxLayout(rail)
        sidebar.setContentsMargins(14, 22, 14, 20)
        sidebar.setSpacing(6)
        logo = label()
        logo.setPixmap(self.windowIcon().pixmap(32, 32))
        line(sidebar, logo, label("Auto Magic", "brand"), None)
        sidebar.addSpacing(24)
        self.navigation = QButtonGroup(self)
        links = [
            (Page.ENVIRONMENTS, "浏览器环境", "env"),
            (Page.ADS, "Google Ads", "ads"),
        ]
        if preview:
            links.extend(
                [
                    (Page.PREVIEW, "运行工作流", "workflow"),
                    (Page.PREVIEW_BATCH, "批量任务", "tasks"),
                ]
            )
        links.extend(
            [
                (Page.SETTINGS, "连接设置", "settings"),
                (Page.UPDATES, "软件更新", "updates"),
            ]
        )
        for section, name, glyph in links:
            if section == Page.SETTINGS:
                sidebar.addSpacing(9)
                sidebar.addWidget(self._divider())
                sidebar.addSpacing(9)
            tab = button("  " + name)
            tab.setAccessibleName(name)
            symbol = icon(glyph)
            symbol.addPixmap(icon(glyph, "#2d50ed").pixmap(96, 96), QIcon.Mode.Normal, QIcon.State.On)
            tab.setIcon(symbol)
            tab.setIconSize(QSize(18, 18))
            tab.setCheckable(True)
            self.navigation.addButton(tab, section)
            sidebar.addWidget(tab)
        sidebar.addStretch()
        self.hub_status = label("连接中")
        self.report_status = label()
        self.source_status = label()
        for text, item in [
            ("Hubstudio", self.hub_status),
            ("上报服务", self.report_status),
            ("更新源", self.source_status),
        ]:
            line(sidebar, label(text), None, item)
        sidebar.addSpacing(12)
        sidebar.addWidget(self._divider())
        sidebar.addSpacing(10)
        self.alias_label = label("", "device")
        sidebar.addWidget(self.alias_label)
        sidebar.addWidget(label(f"客户端    v{APP_VERSION}"))

        self._environments()
        self._settings(profile)
        self._updates()
        self.ads_body = self._page(Page.ADS, scroll=True)
        if preview:
            self.workflow_body = self._page(
                Page.PREVIEW,
                "运行工作流",
                "只读 Automa 演示，预览内置表单。",
                scroll=True,
            )
            self.batch_body = self._page(
                Page.PREVIEW_BATCH,
                "批量任务",
                "每行一项预览任务，同一环境按行执行。",
                scroll=True,
            )
        self.navigation.idClicked.connect(self.show_page)
        self.show_page(Page.ENVIRONMENTS)

    @staticmethod
    def _divider():
        separator = QFrame()
        separator.setObjectName("divider")
        separator.setFixedHeight(1)
        return separator

    @property
    def current_page(self):
        return self.navigation.checkedId()

    def show_page(self, section: Page):
        self.navigation.button(section).setChecked(True)
        self.pages.setCurrentWidget(self._page_widgets[section])

    def _page(self, section, title="", note="", *, scroll=False):
        body = QWidget()
        body.setObjectName("content")
        if scroll:
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setWidget(body)
            self._page_widgets[section] = area
        else:
            self._page_widgets[section] = body
        self.pages.addWidget(self._page_widgets[section])
        box = QVBoxLayout(body)
        box.setContentsMargins(28, 24, 28, 22)
        box.setSpacing(16)
        if title:
            box.addWidget(label(title, "heading"))
        if note:
            box.addWidget(label(note, "muted", True))
        return box

    def _environments(self):
        body = self._page(Page.ENVIRONMENTS)
        self.summary = label("", "count")
        self.summary.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.hub_note = label("", "feedback", True)
        self.last_refresh = label("正在获取环境列表…", "muted")
        self.refresh_button = button("  刷新列表")
        self.refresh_button.setIcon(icon("refresh"))
        line(body, label("浏览器环境", "heading"), self.summary, None, self.refresh_button)
        self.group_filter = FilterButton("全部分组")
        self.status_filter = FilterButton("全部状态")
        self.status_filter.set_options(
            ["已关闭", "已打开", "使用中", "启动中", "关闭中", "需检查", "未知"]
        )
        self.search = input_box("搜索名称、ID、标签、IP 或备注")
        self.search.setAccessibleName("搜索浏览器环境")
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(298)
        self.search.setMinimumWidth(176)
        controls = QHBoxLayout()
        controls.setSpacing(10)
        controls.addWidget(self.group_filter)
        controls.addWidget(self.status_filter)
        controls.addStretch()
        controls.addWidget(self.search, 1)
        body.addLayout(controls)
        self.table = EnvironmentTable()
        body.addWidget(self.table, 1)
        self.empty = QWidget()
        stack = QVBoxLayout(self.empty)
        stack.addStretch()
        symbol = label()
        symbol.setPixmap(icon("env", "#617ae7").pixmap(38, 38))
        stack.addWidget(symbol, alignment=Qt.AlignmentFlag.AlignCenter)
        stack.addSpacing(8)
        self.empty_title = label("", "title", True)
        self.empty_note = label("", "muted", True)
        for item in (self.empty_title, self.empty_note):
            item.setAlignment(Qt.AlignmentFlag.AlignCenter)
            stack.addWidget(item)
        self.loading = QProgressBar()
        self.loading.setRange(0, 0)
        self.loading.setTextVisible(False)
        self.loading.setFixedSize(180, 5)
        stack.addSpacing(8)
        stack.addWidget(self.loading, alignment=Qt.AlignmentFlag.AlignCenter)
        stack.addStretch()
        body.addWidget(self.empty, 1)
        line(body, self.hub_note, None, self.last_refresh)

    def display_rows(self, rows, title, detail, busy):
        text = self.search.text().strip().casefold()
        self.group_filter.set_options(sorted({r.details.group for r in rows}))
        group, state = self.group_filter.value, self.status_filter.value
        visible = [
            row
            for row in rows
            if (group is None or row.details.group == group)
            and (state is None or row.state == state)
            and (not text or matches(row, text))
        ]
        self.table.setVisible(bool(visible))
        self.empty.setVisible(not visible)
        self.empty_title.setText("没有匹配的环境" if rows else title)
        self.empty_note.setText("请更换关键词或筛选条件。" if rows else detail)
        filtered = text or group is not None or state is not None
        self.summary.setText(f"{len(visible)} / {len(rows)}" if filtered else str(len(rows)))
        self.summary.setVisible(bool(rows))
        self.table.display(visible, busy)

    def _settings(self, profile):
        body = self._page(
            Page.SETTINGS, "连接设置", "登录后同步本机状态和任务进度，接收软件更新。", scroll=True
        )
        account = card(body)
        self.member = label("", "muted")
        line(account, label("总控账号", "title"), None, self.member)
        self.server = input_box("https://example.com", profile.server_url or reporting.initial_server())
        self.alias = input_box("例如，前台电脑 A")
        self.alias.setMaxLength(100)
        self.username = input_box("管理员创建的账号")
        self.username.setMaxLength(64)
        self.username.setAccessibleName("账号")
        self.password = input_box("请输入账号密码", password=True)
        self.password.setMaxLength(2**31 - 1)  # Do not truncate credentials to the Qt default.
        self.password.setAccessibleName("密码")
        self.password.setInputMethodHints(
            Qt.InputMethodHint.ImhHiddenText
            | Qt.InputMethodHint.ImhSensitiveData
            | Qt.InputMethodHint.ImhNoPredictiveText
        )
        form_row(account, [("总控地址", self.server), ("设备别名", self.alias)])
        form_row(account, [("账号", self.username), ("密码", self.password)])
        self.account_hint = label("", "muted", True)
        self.login_button = button("登录", True)
        self.logout_button = button("退出登录")
        self.auth_note = label("", "feedback", True)
        account.addWidget(self.account_hint)
        line(account, self.auth_note, None, self.logout_button, self.login_button)

        identity = card(body)
        self.heartbeat_note = label("", "muted", True)
        self.heartbeat_note.setMinimumWidth(145)
        self.heartbeat_note.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        line(identity, label("本机信息", "title"), None, self.heartbeat_note)
        self.device_id = label("", "muted")
        self.device_id.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        line(identity, label("设备 ID", "muted"), self.device_id, None)
        identity.addWidget(
            label(
                "每 15 秒上报心跳、资源和任务数量。表单内容仅保存在本机。",
                "muted",
                True,
            )
        )
        body.addStretch()
        self.show_account(profile)

    def set_account_enabled(self, enabled):
        for widget in (
            self.login_button,
            self.logout_button,
            self.username,
            self.password,
            self.alias,
            self.server,
        ):
            widget.setEnabled(enabled)

    def show_account(self, profile):
        # Version 1.0.5 retained member and alias after sign-out. Never expose
        # that previous identity or use it to lock an unauthenticated session.
        signed_in = bool(profile.token_ref)
        username = profile.member if signed_in else ""
        if profile.server_url:
            self.server.setText(profile.server_url)
        self.alias.setText(profile.alias if signed_in else platform.node())
        self.username.setText(username)
        self.device_id.setText(
            (profile.installation_id or profile.device_id) if signed_in else "登录后显示"
        )
        self.password.setText("")
        self.password.setPlaceholderText("重新登录时输入密码" if signed_in else "请输入账号密码")
        self.username.setReadOnly(signed_in)
        self.alias.setReadOnly(signed_in)
        self.server.setReadOnly(bool(profile.server_url))
        self.logout_button.setVisible(signed_in)
        self.login_button.setText("重新登录" if signed_in else "登录")
        name = self.member.fontMetrics().elidedText(username, Qt.TextElideMode.ElideRight, 230)
        self.member.setText(f"已登录  ·  {name}" if signed_in else "未登录")
        self.member.setToolTip(escape(username))
        self.account_hint.setText(
            "如需切换账号，请先退出登录。客户端不保存密码。"
            if signed_in
            else "请使用管理员创建的总控账号。客户端不保存密码。"
        )
        self.heartbeat_note.setText("正在连接上报服务…" if signed_in else "尚未登录")
        self.report_status.setText("连接中" if signed_in else "未登录")
        self.source_status.setText("检查中" if signed_in else "未登录")
        alias = profile.alias if signed_in else "本机设备"
        self.alias_label.setText(
            self.alias_label.fontMetrics().elidedText(alias, Qt.TextElideMode.ElideRight, 154)
        )
        self.alias_label.setToolTip(escape(alias))

    def _updates(self):
        body = self._page(
            Page.UPDATES,
            "软件更新",
            "启动和恢复联网时自动检查，运行期间每 6 小时检查一次。",
            scroll=True,
        )
        panel = card(body)
        self.check_button = button("检查更新", True)
        target = (
            "macOS 源码调试"
            if reporting.machine_type()[0] == "macos"
            else "稳定渠道    /    Windows x64"
        )
        line(panel, label("当前版本", "title"), None, label(target, "muted"))
        line(panel, label(f"v{APP_VERSION}", "version"), None, self.check_button)
        panel.addWidget(label(f"更新器版本    {UPDATER_VERSION}", "muted"))
        panel.addSpacing(16)
        self.update_note = label("请先在连接设置中登录总控账号。", "title", True)
        panel.addWidget(self.update_note)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.hide()
        panel.addWidget(self.progress)
        self.last_check = label("尚未检查", "muted", True)
        panel.addWidget(self.last_check)
        hint = card(body)
        hint.addWidget(label("自动安装", "title"))
        hint.addWidget(
            label(
                "新版本将在后台下载。请先关闭由本客户端打开的环境，并确认没有待检查项。"
                "安装时客户端会自动重启，已有配置会保留。",
                "muted",
                True,
            )
        )
        body.addStretch()
