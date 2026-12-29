"""Qt widgets for the local desktop views."""

import platform
from html import escape

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import reporting
from ..branding import application_icon
from ..version import APP_VERSION, UPDATER_VERSION

STYLE = """
QMainWindow, QWidget#canvas { background: #f5f7fa; }
QWidget { color: #172d41; font-size: 14px; }
QWidget#rail { background: #12283b; }
#rail QLabel { color: #b7cada; font-size: 13px; }
#rail QLabel#brand { color: white; font-weight: 700; font-size: 19px; }
#rail QLabel#device { color: white; font-weight: 600; font-size: 15px; }
#rail QPushButton { text-align: left; padding: 13px 16px; background: transparent;
    border: none; color: #c0d3e0; font-size: 15px; }
#rail QPushButton:hover { background: #1c374b; }
#rail QPushButton:checked { background: #255062; color: #e6fffb; }
#rail QFrame#divider { background: #30475b; max-height: 1px; }
QLabel#heading { font-size: 26px; font-weight: 700; letter-spacing: 0.5px; }
QLabel#title { font-size: 17px; font-weight: 600; }
QLabel#version { font-size: 34px; font-weight: 700; color: #11695f; }
QLabel#muted { color: #5c7184; font-size: 13px; }
QLabel#feedback { color: #106953; font-size: 13px; }
QFrame#card { border-radius: 12px; border: 1px solid #e0e7ee; background: white; }
QComboBox { background: white; padding: 8px 24px 8px 8px; border: 1px solid #cfdae3; border-radius: 6px; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox:focus { border-color: #11887a; }
QComboBox:disabled, QLineEdit:disabled { color: #8495a4; background: #f1f4f6; }
QLineEdit { background: #ffffff; border: 1px solid #cfdae3; padding: 8px;
    border-radius: 6px; selection-background-color: #087d73; }
QLineEdit:focus { border: 1px solid #11887a; }
QLineEdit:read-only { color: #5b7185; background: #f3f7fa; }
QPushButton { border-radius: 7px; padding: 9px 16px; background: #fff;
    border: 1px solid #cddce6; color: #254458; font-weight: 600; }
QPushButton:hover { background: #f0faf8; border-color: #4caaa0; }
QPushButton#primary { background: #087a70; border-color: #087a70; color: white; }
QPushButton#primary:hover { background: #09645c; }
QPushButton#row { color: #0a7066; background: #e8f7f3; border: none; padding: 5px 14px; }
QPushButton#row:hover { background: #cff0e8; }
QPushButton:disabled,QPushButton#primary:disabled,QPushButton#row:disabled {
    color: #8596a7; border-color: #e2e8ed; background: #f1f4f6; }
QHeaderView::section { background: #f2f6f8; color: #51697e; padding: 10px 6px;
    border: none; font-size: 13px; font-weight: 600; }
QTableWidget { border: none; background: white; }
QTableWidget::item { padding: 0 6px; border-bottom: 1px solid #edf1f4; }
QScrollArea,QWidget#content { background: transparent; border: 0; }
QProgressBar { background: #e1eeed; border: none; border-radius: 4px; max-height: 8px; }
QProgressBar::chunk { background: #119988; border-radius: 4px; }
"""

# Local vector icons remain sharp on high-DPI displays.
ICONS = {
    "ads": "M3 10v4h4l11 5V5L7 10H3z M7 14l2 6h3l-1-4 M21 10v4",
    "workflow": "M4 3h6v6H4z M14 15h6v6h-6z M7 9v6q0 3 3 3h4 M14 4l6 3-6 3z",
    "tasks": "M4 4h16v16H4z M4 9h16 M4 14h16 M10 9v11",
    "env": "M3 4h18v16H3z M3 9h18 M6 6.5h.1 M9 6.5h.1",
    "settings": "M3 6h4m4 0h10 M3 12h10m4 0h4 M3 18h5m4 0h9 M7 4h4v4H7z M13 10h4v4h-4z M8 16h4v4H8z",
    "updates": "M12 3v12m-5-5 5 5 5-5 M4 15v5h16v-5",
    "refresh": "M20 9a8.5 8.5 0 1 0 .2 5 M20 3v6h-6",
}


def icon(name: str, tint="#9cdbcf") -> QIcon:
    source = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">
        <path d="{ICONS[name]}" fill="none" stroke="{tint}" stroke-width="1.9"
         stroke-linecap="round" stroke-linejoin="round"/></svg>"""
    pixmap = QPixmap(96, 96)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(source.encode()).render(painter)
    painter.end()
    return QIcon(pixmap)


def label(text="", style="", wrap=False):
    item = QLabel()
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setText(text)
    item.setWordWrap(wrap)
    item.setObjectName(style)
    return item


def input_box(hint="", value="", password=False):
    box = QLineEdit(value)
    box.setPlaceholderText(hint)
    if password:
        box.setEchoMode(QLineEdit.EchoMode.Password)
    return box


def button(text, primary=False):
    action = QPushButton(text)
    action.setCursor(Qt.CursorShape.PointingHandCursor)
    if primary:
        action.setObjectName("primary")
    return action


def card(container):
    panel = QFrame()
    panel.setObjectName("card")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(22, 20, 22, 20)
    layout.setSpacing(14)
    container.addWidget(panel)
    return layout


def form_row(parent, fields):
    layout = QGridLayout()
    layout.setHorizontalSpacing(16)
    layout.setVerticalSpacing(6)
    for idx, (name, field) in enumerate(fields):
        layout.addWidget(label(name, "muted"), 0, idx)
        layout.addWidget(field, 1, idx)
        layout.setColumnStretch(idx, 1)
    parent.addLayout(layout)


def line(parent, *items):
    row = QHBoxLayout()
    row.setSpacing(10)
    for item in items:
        if item is None:
            row.addStretch()
        else:
            row.addWidget(item)
    parent.addLayout(row)


class Desktop(QMainWindow):
    def __init__(self, profile):
        super().__init__()
        self.setWindowTitle("Auto Magic")
        self.setWindowIcon(application_icon())
        self.setStyleSheet(STYLE)
        desktop = self.screen().availableGeometry()
        self.setMinimumSize(800, 520)
        self.resize(min(1110, desktop.width() - 30), min(740, desktop.height() - 58))
        canvas = QWidget()
        canvas.setObjectName("canvas")
        self.setCentralWidget(canvas)
        shell = QHBoxLayout(canvas)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(196)
        shell.addWidget(rail)
        self.pages = QStackedWidget()
        shell.addWidget(self.pages, 1)
        sidebar = QVBoxLayout(rail)
        sidebar.setContentsMargins(17, 30, 17, 23)
        sidebar.setSpacing(7)
        logo = label()
        logo.setPixmap(self.windowIcon().pixmap(31, 31))
        line(sidebar, logo, label("Auto Magic", "brand"), None)
        sidebar.addSpacing(34)
        self.navigation = QButtonGroup(self)
        for idx, name, glyph in [
            (0, "浏览器环境", "env"),
            (5, "Google Ads", "ads"),
            (3, "运行工作流", "workflow"),
            (4, "批量任务", "tasks"),
            (1, "连接设置", "settings"),
            (2, "软件更新", "updates"),
        ]:
            tab = button("   " + name)
            tab.setIcon(icon(glyph))
            tab.setIconSize(QSize(19, 19))
            tab.setCheckable(True)
            self.navigation.addButton(tab, idx)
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
        sidebar.addSpacing(14)
        separator = QFrame()
        separator.setObjectName("divider")
        separator.setFixedHeight(1)
        sidebar.addWidget(separator)
        sidebar.addSpacing(10)
        self.alias_label = label("", "device")
        sidebar.addWidget(self.alias_label)
        sidebar.addWidget(label(f"客户端    v{APP_VERSION}"))
        self._environments()
        self._settings(profile)
        self._updates()
        self.workflow_body = self._page(
            "运行工作流",
            "在所选环境中启动只读 Automa 预览。只填写内置表单，不提交数据。",
            scroll=True,
        )
        self.batch_body = self._page(
            "批量任务",
            "每行一项预览任务，同一环境按行执行。登录总控后同步进度，不上传表格和环境 ID。",
            scroll=True,
        )
        self.ads_body = self._page(
            "Google Ads",
            "选择已发布的开户工作流。每项任务独立授权，审核查询最长等待 5 分钟。",
            scroll=True,
        )
        self.navigation.idClicked.connect(self.show_page)
        self.show_page(0)

    def show_page(self, index: int):
        self.navigation.button(index).setChecked(True)
        self.pages.setCurrentIndex(index)

    def _page(self, title, note, *, scroll=False):
        body = QWidget()
        body.setObjectName("content")
        if scroll:
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setWidget(body)
            self.pages.addWidget(area)
        else:
            self.pages.addWidget(body)
        box = QVBoxLayout(body)
        box.setContentsMargins(30, 26, 30, 24)
        box.setSpacing(14)
        box.addWidget(label(title, "heading"))
        box.addWidget(label(note, "muted", True))
        box.addSpacing(2)
        return box

    def _environments(self):
        body = self._page("浏览器环境", "自动读取本机 Hubstudio 中可用的环境，每 5 秒更新状态。")
        self.hub_note = label("", "feedback", True)
        self.refresh_button = button("  刷新列表", True)
        self.refresh_button.setIcon(icon("refresh", "white"))
        self.search = input_box("搜索名称或环境 ID")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(270)
        self.summary = label("正在读取列表", "title")
        grid = card(body)
        line(grid, self.summary, None, self.search, self.refresh_button)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["环境名称", "环境 ID", "状态", "说明", "操作"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(57)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for idx, width in [(1, 116), (2, 100), (4, 93)]:
            header.setSectionResizeMode(idx, QHeaderView.ResizeMode.Fixed)
            header.resizeSection(idx, width)
        for idx in (0, 3):
            header.setSectionResizeMode(idx, QHeaderView.ResizeMode.Stretch)
        grid.addWidget(self.table, 1)
        self.empty = QWidget()
        stack = QVBoxLayout(self.empty)
        stack.addStretch()
        symbol = label()
        symbol.setPixmap(icon("env", "#68a69f").pixmap(38, 38))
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
        grid.addWidget(self.empty, 1)
        grid.addWidget(self.hub_note)
        self.last_refresh = label("正在获取环境列表…", "muted")
        body.addWidget(self.last_refresh)
        self._visible_rows = []
        self._controls = []
        self._rows_busy = False

    def display_rows(self, rows, title, detail, on_action, busy=False):
        text = self.search.text().strip().casefold()
        visible = [r for r in rows if text in r.name.casefold() or text in r.code.casefold()]
        self.table.setVisible(bool(visible))
        self.empty.setVisible(not visible)
        self.empty_title.setText("没有匹配的环境" if rows else title)
        self.empty_note.setText("请换个名称或环境 ID 搜索。" if rows else detail)
        count = f"匹配环境   {len(visible)} / {len(rows)}" if text else f"全部环境   {len(rows)}"
        self.summary.setText("环境列表" if busy and not rows else count)

        # A normal poll should preserve scroll position, keyboard focus and row controls.
        # Replace only rows whose content or action changed.
        if visible != self._visible_rows:
            self.table.setRowCount(len(visible))
            self._controls = self._controls[: len(visible)]
            for idx, row in enumerate(visible):
                if idx < len(self._visible_rows) and row == self._visible_rows[idx]:
                    continue
                for col, value in enumerate((row.name, row.code, "●  " + row.state, row.reason)):
                    item = QTableWidgetItem(value)
                    item.setToolTip("<p>" + escape(value) + "</p>")
                    if col == 2:
                        color = {"已打开": "#087a70", "已关闭": "#627589", "使用中": "#3462a2"}
                        item.setForeground(QColor(color.get(row.state, "#ae631b")))
                    elif col in (1, 3):
                        item.setForeground(QColor("#51697e"))
                    self.table.setItem(idx, col, item)
                cell = QWidget()
                layout = QHBoxLayout(cell)
                layout.setContentsMargins(8, 10, 8, 10)
                action = button(row.action or "不可用")
                action.setObjectName("row")
                action.setToolTip(row.reason)
                action.setAccessibleName((row.action or "不可用") + " " + row.name)
                action.clicked.connect(lambda checked=False, item=row: on_action(item))
                layout.addWidget(action)
                self.table.setCellWidget(idx, 4, cell)
                if idx < len(self._controls):
                    self._controls[idx] = action
                else:
                    self._controls.append(action)
        if visible != self._visible_rows or busy != self._rows_busy:
            for row, control in zip(visible, self._controls):
                control.setEnabled(bool(row.action) and not busy)
        self._visible_rows = visible
        self._rows_busy = busy

    def _settings(self, profile):
        body = self._page(
            "连接设置", "登录总控后可以上报设备状态、接收软件更新。Hubstudio 可独立使用。", scroll=True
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
        line(identity, label("本机信息", "title"), None, self.heartbeat_note)
        self.device_id = label("", "muted")
        self.device_id.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        line(identity, label("设备 ID", "muted"), self.device_id, None)
        identity.addWidget(
            label(
                "登录后，每 15 秒上报心跳、资源和任务数量。任务步骤单独同步，表单值只在本机使用。",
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
            self.alias_label.fontMetrics().elidedText(alias, Qt.TextElideMode.ElideRight, 155)
        )
        self.alias_label.setToolTip(escape(alias))

    def _updates(self):
        body = self._page(
            "软件更新", "客户端启动和恢复联网时检查更新，运行期间约每 6 小时检查一次。", scroll=True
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
