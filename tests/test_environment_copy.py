"""Copy exactly one HubStudio field, even across repaint and filtering."""

import os
from dataclasses import replace

import pytest
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QFont, QFontMetricsF, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

from client import storage
from client.hubstudio.api import EnvironmentDetails, Row
from client.ui.environments import EnvironmentTable
from client.ui.views import Page
from deploy.client_demo import DemoWindow

SAMPLE = Row(
    "000012345678901234567890",
    "设计 & 运营 <A> " * 5,
    "已关闭",
    "可在本机打开",
    "打开",
    EnvironmentDetails(
        serial="0042",
        group="北美",
        labels=("官网", "宣传"),
        remark="首行\n第二行\t保留格式",
        core="138",
        system="Windows",
        proxy_type="SOCKS5",
        ip="2001:db8::1234",
        location="加拿大 · 温哥华",
        opened="2026-12-10 16:20:30",
        created="2026-11-10 12:13:14",
    ),
)


@pytest.fixture(scope="module")
def qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(["test"])
    app.setStyle("Fusion")
    return app


@pytest.fixture
def table(qt):
    widget = EnvironmentTable()
    widget.resize(1250, 340)
    widget.display([SAMPLE, Row("45", "空白", "待核对", "")], False)
    widget.show()
    qt.processEvents()
    yield widget
    widget.close()
    qt.processEvents()


def bounds(table, column, part=0, row=0):
    index = table.model().index(row, column)
    subtitle = index.data(Qt.ItemDataRole.UserRole)
    area = table.cells.text_rect(table.visualRect(index), column, bool(subtitle), part)
    assert area.isValid()
    return area


def drag(table, column, part=0, *, start=None, end=None):
    area = bounds(table, column, part)
    first = QPoint(area.left() - 1, area.center().y())
    last = QPoint(area.right() + 4, area.center().y())
    if start is not None:
        index = table.model().index(0, column)
        text = index.data(Qt.ItemDataRole.UserRole) if part else index.data()
        size, weight, _ = table.cells.appearance(column, part, text)
        font = QFont(table.font())
        font.setPixelSize(size)
        font.setWeight(QFont.Weight(weight))
        metrics = QFontMetricsF(font)
        first.setX(area.x() + round(metrics.horizontalAdvance(text[:start])))
        last.setX(area.x() + round(metrics.horizontalAdvance(text[:end])))
    view = table.viewport()
    QTest.mouseMove(view, first)
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=first)
    QTest.mouseMove(view, last)
    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=last)
    return QApplication.clipboard().text()


def test_drag_copies_only_the_highlighted_text_in_either_direction(table, qt):
    assert drag(table, 0, start=0, end=2) == "设计"
    assert drag(table, 0, start=7, end=5) == "运营"
    assert drag(table, 0, 1, start=1, end=7) == "000123"
    assert drag(table, 3, 1, start=6, end=9) == "温哥华"
    qt.clipboard().setText("其他内容")
    QTest.keySequence(table, QKeySequence(QKeySequence.StandardKey.Copy))
    assert qt.clipboard().text() == "温哥华"


def test_all_columns_support_drag_including_clipped_and_multiline_values(table, qt):
    actions = []
    table.action_requested.connect(actions.append)
    table.task_requested.connect(actions.append)
    for column, part, value in [
        (0, 0, SAMPLE.name),
        (0, 1, SAMPLE.code),
        (1, 0, "北美"),
        (1, 1, "官网、宣传"),
        (2, 0, "已关闭"),
        (3, 0, "2001:db8::1234"),
        (3, 1, "加拿大 · 温哥华"),
        (5, 0, "v138"),
        (5, 1, "SOCKS5"),
        (6, 0, "2026-12-10"),
        (6, 1, "16:20:30"),
        (7, 0, SAMPLE.details.remark),
        (8, 0, "0042"),
    ]:
        qt.clipboard().setText("原值")
        assert drag(table, column, part) == value
    assert not actions


def test_no_menu_click_or_blank_value_overwrites_clipboard(table, qt):
    qt.clipboard().setText("原值")
    view = table.viewport()
    for button in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
        QTest.mouseClick(view, button, pos=bounds(table, 0).center())
        assert qt.activePopupWidget() is None
        assert qt.clipboard().text() == "原值"
    blank = bounds(table, 7, row=1)
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=blank.topLeft())
    QTest.mouseMove(view, blank.center())
    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=blank.center())
    assert qt.clipboard().text() == "原值"


def test_polling_keeps_unchanged_text_and_cancels_drag_on_replaced_rows(qt, table):
    view = table.viewport()
    area = bounds(table, 0, 1)
    first = QPoint(area.left(), area.center().y())
    last = QPoint(area.right() + 4, area.center().y())
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=first)
    table.display([replace(SAMPLE, state="已打开", action="关闭")], True)
    QTest.mouseMove(view, last)
    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=last)
    assert qt.clipboard().text() == SAMPLE.code
    qt.clipboard().setText("原值")
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=first)
    QTest.mouseMove(view, last)
    table.display([Row("99", "另一个环境", "使用中", "")], False)
    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=last)
    assert qt.clipboard().text() == "原值"
    assert not table.active_text


def test_double_click_still_opens_details_with_selectable_text(qt, table):
    copied = []

    def check_dialog():
        dialog = qt.activeModalWidget()
        if isinstance(dialog, QDialog):
            try:
                value = next(w for w in dialog.findChildren(QLabel) if w.text() == SAMPLE.code)
                start = QPoint(0, value.height() // 2)
                end = QPoint(value.width() - 1, start.y())
                QTest.mousePress(value, Qt.MouseButton.LeftButton, pos=start)
                QTest.mouseMove(value, end)
                QTest.mouseRelease(value, Qt.MouseButton.LeftButton, pos=end)
                copied.append(qt.clipboard().text())
            finally:
                dialog.accept()

    pos = bounds(table, 0).center()
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    QTimer.singleShot(0, check_dialog)
    QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    assert copied == [SAMPLE.code]


def test_demo_uses_real_table_and_isolated_actions(qt, tmp_path, monkeypatch):
    from test_client_ui import settle

    storage.initialize(tmp_path)
    monkeypatch.setattr("client.reporting.login", lambda *args: pytest.fail("demo login"))
    monkeypatch.setattr(
        "client.hubstudio.Environments.environment_page", lambda *_a, **_k: pytest.fail("real hub")
    )
    window = DemoWindow(tmp_path)
    try:
        window.show()
        window.start()
        settle(qt, window)
        for width in (800, 960, 1120, 1280, 1440):
            window.resize(width, 670)
            qt.processEvents()
            assert window.table.horizontalScrollBar().maximum() == 0
            assert window.width() == width
            cell = window.table.cellWidget(1, window.table.ACTIONS)
            use = cell.findChild(QPushButton, "link")
            assert use.width() >= use.minimumSizeHint().width()
        row = window.table.rows[1]
        window.environment_query_field.setCurrentIndex(window.environment_query_field.findData("id"))
        window.search.setText(row.code)
        window.search.returnPressed.emit()
        settle(qt, window)
        assert window.table.rows == [row]
        assert drag(window.table, 0, 1) == row.code
        assert window.copy_feedback.isVisible() and "已复制" in window.copy_feedback.text()
        window.table.cellWidget(0, 4).findChild(QPushButton, "row").click()
        settle(qt, window)
        assert window.table.rows[0].state == "已打开"
        window.status_filter.menu().actions()[1].trigger()
        assert window.empty.isVisible()
        window.clear_filters.click()
        window.search.returnPressed.emit()
        settle(qt, window)
        assert len(window.table.rows) == len(window.hub.rows)
        window.show_page(Page.SETTINGS)
        assert not window.login_button.isEnabled() and not window.check_button.isEnabled()
        assert not storage.profile(tmp_path).token_ref
    finally:
        window.shutdown()
        window.close()
