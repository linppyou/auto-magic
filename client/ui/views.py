"""Desktop navigation, settings and environment controls."""

import platform
from enum import IntEnum
from html import escape

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QMenu,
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
from .controls import Choice, ServiceStatus, button, card, form_row, icon, input_box, label, line
from .environments import EnvironmentTable, FilterButton, matches
from .theme import STYLE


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
        self.rail = rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(196)
        shell.addWidget(rail)
        self.pages = QStackedWidget()
        self._page_widgets = {}
        shell.addWidget(self.pages, 1)
        sidebar = QVBoxLayout(rail)
        sidebar.setContentsMargins(15, 23, 15, 20)
        sidebar.setSpacing(6)
        logo = label()
        logo.setPixmap(self.windowIcon().pixmap(QSize(34, 34), self.devicePixelRatioF()))
        logo.setContentsMargins(5, 0, 0, 0)
        line(sidebar, logo, label("Auto Magic", "brand"), None)
        sidebar.addSpacing(22)
        sidebar.addWidget(label("工作区", "section"))
        sidebar.addSpacing(2)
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
                sidebar.addSpacing(16)
                sidebar.addWidget(label("系统", "section"))
                sidebar.addSpacing(2)
            tab = button("  " + name)
            tab.setAccessibleName(name)
            symbol = icon(glyph)
            symbol.addPixmap(icon(glyph, "#ffffff").pixmap(96, 96), QIcon.Mode.Normal, QIcon.State.On)
            tab.setIcon(symbol)
            tab.setIconSize(QSize(19, 19))
            tab.setCheckable(True)
            self.navigation.addButton(tab, section)
            sidebar.addWidget(tab)
        sidebar.addStretch()
        self.hub_status = ServiceStatus("连接中")
        self.report_status = ServiceStatus()
        self.source_status = ServiceStatus()
        services = QVBoxLayout()
        services.setContentsMargins(7, 0, 7, 0)
        services.setSpacing(11)
        for text, item in [
            ("HubStudio", self.hub_status),
            ("上报服务", self.report_status),
            ("更新源", self.source_status),
        ]:
            line(services, label(text), None, item)
        sidebar.addLayout(services)
        sidebar.addSpacing(13)
        sidebar.addWidget(self._divider())
        sidebar.addSpacing(11)
        device = QHBoxLayout()
        device.setSpacing(10)
        device.setContentsMargins(4, 0, 0, 0)
        glyph = label("", "deviceIcon")
        glyph.setPixmap(icon("desktop", "#315af2").pixmap(QSize(20, 20), self.devicePixelRatioF()))
        glyph.setFixedSize(38, 38)
        glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        device.addWidget(glyph)
        info = QVBoxLayout()
        info.setSpacing(3)
        self.alias_label = label("", "device")
        info.addWidget(self.alias_label)
        info.addWidget(label(f"客户端  v{APP_VERSION}"))
        device.addLayout(info, 1)
        sidebar.addLayout(device)

        self._environments()
        self._settings(profile)
        self._updates()
        self._ads()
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

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < 970
        self.rail.setFixedWidth(186 if compact else 196)
        for control in (self.group_filter, self.status_filter):
            control.set_compact(compact)
        margin = 16 if compact else 28
        for section, page in self._page_widgets.items():
            body = page.widget() if isinstance(page, QScrollArea) else page
            body.layout().setContentsMargins(
                margin,
                17 if compact else 24,
                margin,
                0 if section == Page.ADS else (14 if compact else 22),
            )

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

    def _ads(self):
        outer = self._page(Page.ADS)
        outer.setContentsMargins(28, 24, 28, 0)
        self.ads_header = QVBoxLayout()
        self.ads_header.setSpacing(10)
        outer.addLayout(self.ads_header)
        area = QScrollArea()
        area.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("content")
        area.setWidget(content)
        outer.addWidget(area, 1)
        self.ads_body = QVBoxLayout(content)
        self.ads_body.setContentsMargins(0, 0, 0, 22)
        self.ads_body.setSpacing(16)

    def _environments(self):
        body = self._page(Page.ENVIRONMENTS)
        self.summary = label("", "count")
        self.summary.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.hub_note = label("", "feedback", True)
        self.hub_lock_note = label("", "muted", True)
        self.hub_lock_note.hide()
        self.last_refresh = label("正在获取环境列表…", "hint", True)
        self.last_refresh.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.refresh_button = button("  刷新列表", True)
        self.refresh_button.setIcon(icon("refresh", "#ffffff"))
        self.refresh_button.setFixedHeight(38)
        self.stop_refresh_button = button("停止刷新")
        self.stop_refresh_button.hide()
        self.environment_id_button = button("按 ID 操作")
        id_menu = QMenu(self.environment_id_button)
        self.open_environment_id = id_menu.addAction("打开环境…")
        self.close_environment_id = id_menu.addAction("关闭环境…")
        self.environment_id_button.setMenu(id_menu)
        heading = QVBoxLayout()
        heading.setSpacing(5)
        body.addLayout(heading)
        line(
            heading,
            label("浏览器环境", "heading"),
            self.summary,
            None,
            self.environment_id_button,
            self.stop_refresh_button,
            self.refresh_button,
        )
        heading.addWidget(self.hub_note)
        heading.addWidget(self.hub_lock_note)
        panel = QFrame()
        panel.setObjectName("listPanel")
        body.addWidget(panel, 1)
        content = QVBoxLayout(panel)
        content.setContentsMargins(1, 1, 1, 1)
        content.setSpacing(0)
        self.group_filter = FilterButton("全部分组", "folder")
        self.status_filter = FilterButton("本页状态", "filter")
        self.status_filter.set_options(
            ["已关闭", "已打开", "使用中", "启动中", "关闭中", "需检查", "待核对", "未知"]
        )
        self.environment_query_field = Choice()
        self.environment_query_field.setAccessibleName("搜索字段")
        self.environment_query_field.setFixedSize(94, 38)
        for field, caption in (
            ("name", "名称"),
            ("id", "环境 ID"),
            ("serial", "序号"),
            ("remark", "备注"),
            ("ip", "IP 地址"),
        ):
            self.environment_query_field.addItem(caption, field)
        self.search = input_box()
        self.search.setAccessibleName("搜索浏览器环境")
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(364)
        self.search.setMinimumWidth(112)
        self.search.setFixedHeight(38)
        self.environment_query_field.currentIndexChanged.connect(self._environment_search_prompt)
        self._environment_search_prompt()
        find = QShortcut(QKeySequence.StandardKey.Find, panel)
        find.activated.connect(self.search.setFocus)
        find.activated.connect(self.search.selectAll)
        self.clear_filters = button("重置")
        self.clear_filters.setObjectName("link")
        self.clear_filters.setAccessibleName("清空搜索和筛选")
        self.clear_filters.clicked.connect(self._clear_filters)
        self.clear_filters.hide()
        controls = QHBoxLayout()
        controls.setContentsMargins(16, 15, 16, 15)
        controls.setSpacing(10)
        controls.addWidget(self.environment_query_field)
        controls.addWidget(self.search, 1)
        controls.addStretch()
        controls.addWidget(self.clear_filters)
        controls.addWidget(self.group_filter)
        controls.addWidget(self.status_filter)
        content.addLayout(controls)
        self.table = EnvironmentTable()
        content.addWidget(self.table, 1)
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
        content.addWidget(self.empty, 1)
        footer = QFrame()
        footer.setObjectName("listFooter")
        footer_box = QVBoxLayout(footer)
        footer_box.setContentsMargins(17, 11, 17, 11)
        footer_box.setSpacing(9)
        self.environment_pager = QWidget()
        pager = QHBoxLayout(self.environment_pager)
        pager.setContentsMargins(0, 0, 0, 0)
        pager.setSpacing(8)
        self.environment_prev = button("上一页")
        self.environment_next = button("下一页")
        self.environment_page_label = label("", "muted")
        pager.addStretch()
        pager.addWidget(self.environment_prev)
        pager.addWidget(self.environment_page_label)
        pager.addWidget(self.environment_next)
        footer_box.addWidget(self.environment_pager)
        self.environment_pager.hide()
        footer_row = QHBoxLayout()
        footer_row.setSpacing(7)
        self.copy_info = QWidget()
        copy_row = QHBoxLayout(self.copy_info)
        copy_row.setContentsMargins(0, 0, 0, 0)
        copy_row.setSpacing(7)
        self.copy_hint = label("拖选文字，松开鼠标即可复制", "hint")
        self.copy_feedback = label("已复制所选文字", "copied")
        self.copy_feedback.hide()
        copy_row.addWidget(self.copy_hint)
        copy_row.addWidget(self.copy_feedback)
        footer_row.addWidget(self.copy_info)
        footer_row.addWidget(self.last_refresh, 1)
        footer_box.addLayout(footer_row)
        content.addWidget(footer)
        self.copy_timer = QTimer(self)
        self.copy_timer.setSingleShot(True)
        self.copy_timer.timeout.connect(self.copy_feedback.hide)
        self.copy_timer.timeout.connect(self.copy_hint.show)
        self.table.copied.connect(self._copy_notice)

    def _copy_notice(self):
        self.copy_hint.hide()
        self.copy_feedback.show()
        self.copy_timer.start(1800)

    def _environment_search_prompt(self):
        field = self.environment_query_field.currentText()
        self.search.setPlaceholderText(f"搜索{field}")

    def _clear_filters(self):
        self.group_filter.reset()
        self.status_filter.reset()
        with QSignalBlocker(self.search), QSignalBlocker(self.environment_query_field):
            self.environment_query_field.setCurrentIndex(0)
            self.search.clear()
        self._environment_search_prompt()
        self.search.textChanged.emit("")

    def display_rows(
        self, rows, title, detail, busy, *, total=None, current=1, pager_enabled=True, page_size=20
    ):
        text = self.search.text().strip().casefold()
        group, state = self.group_filter.value, self.status_filter.value
        if total is None:
            self.group_filter.set_options(sorted({r.details.group for r in rows}))
            group = self.group_filter.value
            visible = [
                row
                for row in rows
                if (group is None or row.details.group == group)
                and (state is None or row.state == state)
                and (not text or matches(row, text))
            ]
            if rows:
                title, detail = "没有匹配的环境", "请更换关键词或筛选条件。"
            local_filter = text or group is not None or state is not None
            count = f"{len(visible)} / {len(rows)}" if local_filter else str(len(rows))
        else:
            visible = [row for row in rows if state is None or row.state == state]
            if rows and not visible:
                title, detail = "本页没有匹配状态", "可切换页面或调整本页状态筛选。"
            count = str(total)
            pages = max(1, (total + page_size - 1) // page_size)
            self.environment_page_label.setText(f"第 {current} / {pages} 页")
            self.environment_prev.setEnabled(pager_enabled and current > 1)
            self.environment_next.setEnabled(pager_enabled and current < pages)
        self.environment_pager.setVisible(total is not None and total > page_size)
        self.table.setVisible(bool(visible))
        self.empty.setVisible(not visible)
        self.empty_title.setText(title)
        self.empty_note.setText(detail)
        filtered = (
            text
            or group is not None
            or state is not None
            or self.environment_query_field.currentIndex() != 0
        )
        self.clear_filters.setVisible(bool(filtered))
        self.copy_info.setVisible(bool(visible))
        self.summary.setText(count)
        self.summary.setVisible(total is not None or bool(rows))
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
            self.alias_label.fontMetrics().elidedText(alias, Qt.TextElideMode.ElideRight, 108)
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
