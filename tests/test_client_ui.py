"""Offscreen desktop integration tests using an isolated local profile."""

import os
import subprocess
import sys
import time
from dataclasses import replace
from datetime import datetime
from threading import Event, current_thread, main_thread

import pytest
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLineEdit, QMessageBox, QPushButton

from client import reporting, storage, updater
from client.hubstudio.api import EnvironmentDetails, Row
from client.ui import Window
from client.version import APP_VERSION


@pytest.fixture(scope="module")
def qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(["test"])
    app.setStyle("Fusion")
    return app


def settle(qt, window):
    deadline = time.monotonic() + 3
    while window._active:
        qt.processEvents()
        if time.monotonic() > deadline:
            pytest.fail(f"worker timed out: {window._active}")
        time.sleep(0.002)
    qt.processEvents()


def test_desktop_login_poll_and_manual_check(qt, tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    monkeypatch.setattr("client.ui.views.platform.node", lambda: "OFFICE-PC")
    monkeypatch.setattr(reporting, "initial_server", lambda: "https://example.test")
    window = Window(tmp_path)
    reports, updates = [], []
    results = iter(["WAIT", "ERROR", "OK"])
    allow_refresh = Event()

    def loading(**kwargs):
        assert current_thread() != main_thread()
        assert allow_refresh.wait(2)
        return []

    def login(*args):
        assert current_thread() != main_thread()
        assert args == (tmp_path, "https://example.test", "OFFICE-PC", "测试", " pw ")
        allow_refresh.set()
        return replace(
            window.profile,
            alias="前台设备",
            server_url="https://example.test",
            token_ref="ref",
            member="测试",
        )

    def heartbeat(*args):
        assert current_thread() != main_thread()
        reports.append(args)
        return datetime.now()

    def check(*args, manual=False):
        assert current_thread() != main_thread()
        updates.append(manual)
        args[-1]("正在下载 1.1.0 · 45%")
        args[-1]("等待空闲")
        return next(results)

    monkeypatch.setattr(reporting, "login", login)
    monkeypatch.setattr(reporting, "credentials", lambda _: "sample")
    monkeypatch.setattr(reporting, "heartbeat", heartbeat)
    monkeypatch.setattr(updater, "check", check)
    monkeypatch.setattr(updater, "flush", lambda *a: None)
    monkeypatch.setattr(window.hub, "refresh", loading)
    try:
        window.show()
        window.start()
        assert window.pages.currentIndex() == 0
        assert window.loading.isVisible() and "正在读取" in window.empty_title.text()
        window.show_page(1)
        assert window.alias.text() == "OFFICE-PC" and not window.alias.isReadOnly()
        assert window.server.text() == "https://example.test"
        assert window.password.echoMode() == QLineEdit.EchoMode.Password
        assert window.account_hint.isVisible() and "不保存密码" in window.account_hint.text()
        assert not window.logout_button.isVisible()
        window.username.setText("测试")
        window.password.setText(" pw ")
        assert window.pulse.interval() == 15_000
        assert window.polling.interval() == 5_000
        window.login_button.click()
        assert not window.password.text()
        settle(qt, window)
        assert window.username.isReadOnly() and window.server.isReadOnly()
        assert window.logout_button.isVisible() and window.login_button.text() == "重新登录"
        assert "测试" in window.member.text() and "请先退出登录" in window.account_hint.text()
        assert window.hub_status.text() == "已连接" and not window.loading.isVisible()
        assert len(reports) == 1 and len(updates) == 1
        assert window.update_note.text() == "等待空闲"
        assert window.report_status.text() == "已连接"
        assert window.check_timer.interval() == 15_000
        window.show_page(2)
        window.check_button.click()
        settle(qt, window)
        assert window.source_status.text() == "检查失败"
        window._offline = True
        window._report()
        settle(qt, window)
        assert len(reports) == 2 and updates == [False, True, False]
        assert 21_300_000 <= window.check_timer.interval() <= 21_900_000
        assert window.source_status.text() == "已连接"
    finally:
        window.shutdown()
        window.close()


def test_local_controls_with_no_account(qt, tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    window = Window(tmp_path)
    opened, closed, requests = [], [], []

    def rows(**kwargs):
        requests.append(kwargs)
        return [
            Row("23", "测试环境", "已打开", "由本客户端打开", "关闭")
            if opened and not closed
            else Row("23", "测试环境", "已关闭", "可在本机打开", "打开"),
            Row("45", "禁用环境", "未知", "请在 Hubstudio 核实"),
        ]

    monkeypatch.setattr(window.hub, "refresh", rows)
    monkeypatch.setattr(window.hub, "open", lambda code: opened.append(code) or "打开成功")
    monkeypatch.setattr(window.hub, "close", lambda code: closed.append(code) or "关闭成功")
    try:
        window.show()
        window.start()
        settle(qt, window)
        assert requests == [{"manual": False, "reload": True}]
        assert window.pages.currentIndex() == 0 and window.hub_status.text() == "已连接"
        assert [b.text().strip() for b in window.navigation.buttons()] == [
            "浏览器环境",
            "Google Ads",
            "连接设置",
            "软件更新",
        ]
        assert set(window.findChildren(QLineEdit)) == {
            window.search,
            window.server,
            window.alias,
            window.username,
            window.password,
        }
        assert not window.findChildren(QCheckBox) and not window.findChildren(QComboBox)
        assert window.table.rowCount() == 2
        assert not window.table.cellWidget(1, 4).findChild(QPushButton).isEnabled()
        assert not window.check_button.isEnabled()
        control = window.table.cellWidget(0, 4).findChild(QPushButton)
        control.click()
        control.click()
        settle(qt, window)
        assert opened == ["23"]
        window.table.cellWidget(0, 4).findChild(QPushButton).click()
        settle(qt, window)
        assert closed == ["23"]
        window.search.setText("禁用")
        assert window.table.rowCount() == 1
    finally:
        window.shutdown()
        window.close()


def test_environment_filters_match_details_and_bind_the_right_action(qt, tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    window = Window(tmp_path)
    rows = [
        Row("1001", "旧环境", "已关闭", "", "打开"),
        Row(
            "1002",
            "共享",
            "已关闭",
            "",
            "打开",
            EnvironmentDetails(
                group="投放",
                serial="567",
                remark="核对资料",
                labels=("Blue",),
                ip="192.0.2.1",
            ),
        ),
    ]
    opened = []
    monkeypatch.setattr(window.hub, "refresh", lambda **kwargs: rows)
    monkeypatch.setattr(window.hub, "open", lambda code: opened.append(code) or "已打开")
    try:
        window.show()
        window.start()
        settle(qt, window)
        for term in ["投放", "567", "核对", "blue", "192.0.2"]:
            window.search.setText(term)
            assert window.table.rows == rows[1:]
        window.search.clear()
        group = next(a for a in window.group_filter.menu().actions() if a.data() == "投放")
        group.trigger()
        assert window.table.rows == rows[1:]
        window.table.cellWidget(0, 4).findChild(QPushButton).click()
        settle(qt, window)
        assert opened == ["1002"]
        assert window.group_filter.value == "投放"
        window.search.setText("旧环境")
        assert window.empty.isVisible() and not window.table.isVisible()
        window.group_filter.menu().actions()[0].trigger()
        assert window.table.rows == rows[:1]
    finally:
        window.shutdown()
        window.close()


def test_reconnect_without_configuration_and_block_stale_controls(qt, tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    window = Window(tmp_path)
    calls = []
    rows = [Row("123", "办公电脑", "已关闭", "可在本机打开", "打开")]

    def refresh(**kwargs):
        calls.append(kwargs)
        if len(calls) in (1, 3):
            raise storage.ClientError("请打开并登录 Hubstudio。")
        return rows

    monkeypatch.setattr(window.hub, "refresh", refresh)
    try:
        window.show()
        window.start()
        settle(qt, window)
        assert window.hub_status.text() == "未连接"
        assert "登录 Hubstudio" in window.empty_note.text()
        assert window.refresh_button.text().strip() == "重新连接"
        assert "自动重试" in window.last_refresh.text()
        window._poll()
        settle(qt, window)
        assert calls[-1] == {"manual": False, "reload": True}
        assert window.hub_status.text() == "已连接"
        action = window.table.cellWidget(0, 4).findChild(QPushButton)
        assert action.isEnabled()
        window._poll()
        settle(qt, window)
        assert calls[-1] == {"manual": False, "reload": False}
        assert not action.isEnabled() and "暂停操作" in window.last_refresh.text()
        window.refresh_button.click()
        settle(qt, window)
        assert calls[-1] == {"manual": True, "reload": True}
        assert action.isEnabled() and window.hub_status.text() == "已连接"
        assert not window.hub_note.text()
    finally:
        window.shutdown()
        window.close()


def test_poll_preserves_controls_scroll_and_rechecks_inflight_click(qt, tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    window = Window(tmp_path)
    opened, requests = [], []
    rows = [Row(str(i), f"办公环境 {i}", "已关闭", "可在本机打开", "打开") for i in range(46)]

    def refresh(**kwargs):
        requests.append(kwargs)
        return list(rows)

    monkeypatch.setattr(window.hub, "refresh", refresh)
    monkeypatch.setattr(window.hub, "open", lambda code: opened.append(code) or "打开成功")
    try:
        window.resize(1110, 740)
        window.show()
        window.start()
        settle(qt, window)
        table = window.table
        assert table.rowCount() == 46
        scroll = table.verticalScrollBar()
        scroll.setValue(12)
        button = table.cellWidget(13, 4).findChild(QPushButton)
        window._poll()
        assert button.isEnabled()
        settle(qt, window)
        assert scroll.value() == 12 and table.cellWidget(13, 4).findChild(QPushButton) is button
        rows[13] = Row("13", "办公环境 13", "使用中", "由其他会话打开")
        window._next_list_load = 0
        window._poll()
        button.click()
        settle(qt, window)
        assert not opened and "状态已变化" in window.hub_note.text()
        assert requests[-1] == {"manual": False, "reload": True}
        window._poll()
        table.cellWidget(14, 4).findChild(QPushButton).click()
        settle(qt, window)
        assert opened == ["14"]
        window.resize(800, 520)
        qt.processEvents()
        assert table.viewport().width() >= table.horizontalHeader().length()
    finally:
        window.shutdown()
        window.close()


def test_self_test_read_only_under_updater_locks(tmp_path):
    storage.initialize(tmp_path)
    (tmp_path / "updates").mkdir()
    (tmp_path / "updates" / "switch.json").write_text("{}")
    raw = (tmp_path / "client.db").read_bytes()
    # A broken or unavailable interactive display must not block the updater.
    env = dict(os.environ, AM_CLIENT_DIR=str(tmp_path), QT_QPA_PLATFORM="nonexistent-display")
    from filelock import FileLock

    with FileLock(tmp_path / "app.lock"), FileLock(tmp_path / "operation.lock"):
        for expected, success in [(APP_VERSION, True), ("9.9.9", False)]:
            result = subprocess.run(
                [sys.executable, "-m", "client", "--self-test"],
                env=dict(env, AM_EXPECTED_VERSION=expected),
                timeout=15,
            )
            assert (result.returncode == 0) == success
    assert (tmp_path / "client.db").read_bytes() == raw
    assert not (tmp_path / "updates" / "state.db").exists()


def test_password_failure_and_same_account_relogin(qt, tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    attempts, reports = [], []

    def login(root, address, alias, username, password):
        attempts.append(username)
        if password != "correct":
            raise storage.ClientError("账号或密码错误")
        return storage.Profile(
            window.profile.device_id, alias, address, username, f"session{len(attempts)}"
        )

    def beat(profile, _revision, runtime, data_dir=None):
        reports.append(profile.token_ref)
        if profile.token_ref == "session2":
            raise storage.ClientError("登录已失效，请重新登录。")
        return datetime.now()

    monkeypatch.setattr(reporting, "login", login)
    monkeypatch.setattr(reporting, "credentials", lambda profile: profile.token_ref)
    monkeypatch.setattr(reporting, "heartbeat", beat)
    monkeypatch.setattr(updater, "check", lambda *args, **kwargs: "OK")
    monkeypatch.setattr(updater, "flush", lambda *args: None)
    window = Window(tmp_path)
    monkeypatch.setattr(window.hub, "refresh", lambda **kw: [])
    try:
        window.show()
        window.start()
        window.show_page(1)
        window.server.setText("https://example.test")
        window.username.setText("alice")
        window.password.setText("first")
        window.show_page(2)
        assert not window.password.text()
        window.show_page(1)
        window.password.setText("wrong")
        window.login_button.click()
        window.login_button.click()
        settle(qt, window)
        assert attempts == ["alice"] and not reports
        window.password.undo()  # a failed login must discard the edit history
        assert not window.password.text() and "错误" in window.auth_note.text()
        assert not window.profile.token_ref and not window.check_button.isEnabled()
        window.password.setText("correct")
        window.password.returnPressed.emit()
        settle(qt, window)
        assert window.profile.token_ref == "session2"
        assert "重新登录" in window.heartbeat_note.text()
        assert window.username.isReadOnly() and window.login_button.isEnabled()
        window.password.setText("correct")
        window.login_button.click()
        settle(qt, window)
        assert reports == ["session2", "session3"]
        assert window.profile.token_ref == "session3"
        assert window.report_status.text() == "已连接" and not window.password.text()
        assert b"correct" not in (tmp_path / "client.db").read_bytes()
    finally:
        window.shutdown()
        window.close()


def test_logout_serializes_reporting_and_preserves_local_environment(qt, tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    bound = replace(
        storage.profile(tmp_path),
        alias="A",
        server_url="https://example.test",
        member="alice",
        token_ref="old",
    )
    storage.save_profile(tmp_path, bound)
    calls = []
    resume = Event()
    checking = Event()
    allow_update = Event()

    def heartbeat(profile, revision, runtime, data_dir=None):
        calls.append("heartbeat")
        assert resume.wait(2)
        return datetime.now()

    def check(*args, **kwargs):
        checking.set()
        assert allow_update.wait(2)
        return "OK"

    def logout(directory):
        assert directory == tmp_path and current_thread() != main_thread()
        assert resume.is_set()
        calls.append("logout")
        return replace(bound, token_ref="")

    monkeypatch.setattr(reporting, "logout", logout)
    monkeypatch.setattr(reporting, "credentials", lambda profile: profile.token_ref)
    monkeypatch.setattr(reporting, "heartbeat", heartbeat)
    monkeypatch.setattr(updater, "check", check)
    monkeypatch.setattr(updater, "flush", lambda *args: None)
    window = Window(tmp_path)
    monkeypatch.setattr(window.hub, "refresh", lambda **kw: [Row("29", "A", "已关闭", "可用", "打开")])
    try:
        window.show()
        window.start()
        window.show_page(1)
        assert checking.wait(1)
        assert not window.login_button.isEnabled() and not window.logout_button.isEnabled()
        allow_update.set()
        for _ in range(100):
            qt.processEvents()
            if window.logout_button.isEnabled():
                break
            time.sleep(0.002)
        assert window.logout_button.isEnabled()
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
        window.logout_button.click()
        assert window.profile.token_ref == "old"
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
        window.logout_button.click()
        window._report()
        window._check()
        assert window._changing_account and not window.check_button.isEnabled()
        assert "logout" not in calls
        resume.set()
        settle(qt, window)
        assert calls == ["heartbeat", "logout"]
        assert not window.profile.token_ref and window.profile.device_id == bound.device_id
        assert not window.username.isReadOnly() and not window.username.text()
        assert window.server.isReadOnly() and not window.alias.isReadOnly()
        assert window.report_status.text() == "未登录" and window.source_status.text() == "未登录"
        assert not window.check_timer.isActive() and not window.check_button.isEnabled()
        window._report()
        window.show_page(0)
        settle(qt, window)
        assert calls == ["heartbeat", "logout"]
        assert window.table.rowCount() == 1
        assert window.table.cellWidget(0, 4).findChild(QPushButton).isEnabled()
    finally:
        resume.set()
        allow_update.set()
        window.shutdown()
        window.close()


def test_switch_user_after_logout_and_failed_login(qt, tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    server = "https://example.test"
    monkeypatch.setattr(reporting, "initial_server", lambda: server)
    monkeypatch.setattr("client.ui.views.platform.node", lambda: "OFFICE-PC")
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    attempts, logouts, reports, updates, flushes = [], [], [], [], []

    def login(directory, address, alias, username, password):
        assert address == server
        attempts.append(username)
        if password != "valid":
            raise storage.ClientError("账号或密码错误")
        return storage.Profile(f"device-{username}", alias, address, username, f"session-{username}")

    def logout(directory):
        logouts.append(window.profile.member)
        return replace(window.profile, member="", alias="", token_ref="")

    def heartbeat(profile, revision, runtime, data_dir=None):
        reports.append((profile.device_id, profile.token_ref))
        return datetime.now()

    def check(directory, report_url, update_url, device_id, token, progress, *, manual=False):
        updates.append((device_id, token))
        progress(f"{device_id} 更新进度 47%")
        return "WAIT"

    monkeypatch.setattr(reporting, "login", login)
    monkeypatch.setattr(reporting, "logout", logout)
    monkeypatch.setattr(reporting, "credentials", lambda p: p.token_ref)
    monkeypatch.setattr(reporting, "heartbeat", heartbeat)
    monkeypatch.setattr(updater, "check", check)
    monkeypatch.setattr(updater, "flush", lambda d, u, i, t: flushes.append((i, t)))
    window = Window(tmp_path)
    monkeypatch.setattr(window.hub, "refresh", lambda **kw: [Row("3", "测试环境", "已关闭", "", "打开")])
    try:
        window.show()
        window.start()
        window.show_page(1)
        for account in ("alice", "bob"):
            assert not window.username.text() and not window.password.text()
            assert not window.username.isReadOnly() and not window.alias.isReadOnly()
            assert window.alias.text() == "OFFICE-PC"
            window.username.setText(account)
            window.alias.setText(f"电脑-{account}")
            if account == "bob":
                window.password.setText("invalid")
                window.login_button.click()
                settle(qt, window)
                assert not window.profile.token_ref and not window.password.text()
                assert "错误" in window.auth_note.text() and not window.check_button.isEnabled()
                assert window.username.text() == account and not window.username.isReadOnly()
                assert len(reports) == len(updates) == 1
            window.password.setText("valid")
            window.login_button.click()
            settle(qt, window)
            assert window.username.isReadOnly() and window.alias.isReadOnly()
            assert window.member.toolTip() == account and window.device_id.text() == f"device-{account}"
            assert window.alias_label.text() == f"电脑-{account}"
            assert window.progress.value() == 47 and f"device-{account}" in window.update_note.text()
            assert (
                reports[-1] == updates[-1] == flushes[-1] == (f"device-{account}", f"session-{account}")
            )

            # Programmatic edits must not bypass the read-only username while signed in.
            window.username.setText("other")
            window.password.setText("valid")
            window.login_button.click()
            assert "先退出登录" in window.auth_note.text() and "other" not in attempts
            window.username.setText(account)
            window.password.setText("discard me")
            window.logout_button.click()
            settle(qt, window)
            window.username.undo()
            window.password.undo()
            assert not window.username.text() and not window.password.text()
            assert window.server.text() == server and window.server.isReadOnly()
            assert not window.member.toolTip() and account not in window.alias_label.toolTip()
            assert window.member.text() == "未登录" and window.device_id.text() == "登录后显示"
            assert window.heartbeat_note.text() == "尚未登录"
            assert not window.check_timer.isActive() and window.last_check.text() == "尚未检查"
            assert window.progress.isHidden() and window.progress.value() < 0
            assert account not in window.update_note.text()
            assert window.hub_status.text() == "已连接" and window.table.rowCount() == 1
        assert attempts == ["alice", "bob", "bob"]
        assert logouts == ["alice", "bob"] and len(reports) == len(updates) == 2
    finally:
        window.shutdown()
        window.close()


def test_legacy_signed_out_profile_allows_another_account(qt, tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    legacy = replace(
        storage.profile(tmp_path), alias="旧别名", member="alice", server_url="https://example.test"
    )
    storage.save_profile(tmp_path, legacy)
    monkeypatch.setattr("client.ui.views.platform.node", lambda: "OFFICE-PC")
    monkeypatch.setattr(
        reporting,
        "login",
        lambda root, url, alias, name, pw: storage.Profile("new-device", alias, url, name, "new-token"),
    )
    monkeypatch.setattr(reporting, "credentials", lambda p: p.token_ref)
    monkeypatch.setattr(reporting, "heartbeat", lambda *_: datetime.now())
    monkeypatch.setattr(updater, "check", lambda *a, **kw: "OK")
    monkeypatch.setattr(updater, "flush", lambda *args: None)
    window = Window(tmp_path)
    monkeypatch.setattr(window.hub, "refresh", lambda **kw: [])
    try:
        window.show()
        window.start()
        window.show_page(1)
        assert window.server.text() == legacy.server_url and window.server.isReadOnly()
        assert not window.username.text() and not window.username.isReadOnly()
        assert not window.member.toolTip() and window.alias.text() == "OFFICE-PC"
        assert not window.alias.isReadOnly() and not window.logout_button.isVisible()
        window.alias.setText("新的设备名")
        window.username.setText("bob")
        window.password.setText("valid")
        window.login_button.click()
        settle(qt, window)
        assert window.profile.member == "bob" and window.alias_label.text() == "新的设备名"
        assert window.device_id.text() == "new-device" and window.report_status.text() == "已连接"
    finally:
        window.shutdown()
        window.close()
