"""Exercise the environment selector offline, including polling while searching."""

import os
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionComboBox

from client.hubstudio.api import EnvironmentDetails, Row
from client.ui.environment_picker import EnvironmentPicker
from client.ui.views import STYLE


def environment(code, name, **fields):
    return Row(code, name, "已关闭", "", "打开", EnvironmentDetails(**fields))


@pytest.fixture
def picker():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(["test"])
    widget = EnvironmentPicker()
    widget.setStyleSheet(STYLE)
    widget.resize(200, 36)
    widget.show()
    app.processEvents()
    yield widget
    widget.hidePopup()
    widget.close()
    app.processEvents()


def matches(picker, query):
    picker.search.setText(query)
    model = picker.results.model()
    return [model.index(i).data(Qt.ItemDataRole.UserRole) for i in range(model.rowCount())]


def test_picker_search_is_ranked_and_requires_an_explicit_choice(picker):
    picker.set_rows(
        [
            environment("400012", "Market", serial="52"),
            environment("600003", "Marketing", serial="12"),
            environment(
                "12", "Market", group="美国", labels=("春季",), ip="192.0.2.8", remark="广告一组"
            ),
            Row("88", "正在使用", "已打开", "", "关闭"),
        ]
    )
    assert picker.count() == 3 and picker.currentData() is None
    QTest.mouseClick(picker, Qt.MouseButton.LeftButton)
    assert picker.popup.isVisible()
    assert matches(picker, "12") == ["12", "600003", "400012"]
    assert matches(picker, "#12") == ["600003"]
    assert matches(picker, "market") == ["400012", "12", "600003"]
    assert matches(picker, "美国 spring") == []
    QTest.keyClick(picker.search, Qt.Key.Key_Return)
    assert picker.currentData() is None and picker.popup.isVisible()
    assert matches(picker, "春季 广告一组 192.0.2") == ["12"]
    assert matches(picker, "#52") == ["400012"]
    assert matches(picker, "MARKET 美国") == ["12"]
    QTest.keyClick(picker.search, Qt.Key.Key_Return)
    assert picker.currentData() == "12" and not picker.popup.isVisible()
    QTest.keyClicks(picker, "6")
    assert picker.popup.isVisible() and picker.search.text() == "6"
    QTest.keyClick(picker.search, Qt.Key.Key_Escape)
    assert picker.currentData() == "12" and not picker.popup.isVisible()


def test_picker_poll_preserves_search_and_selection_then_removes_busy_row(picker):
    first = environment("111", "同名")
    second = environment("222", "同名")
    picker.set_rows([first, second])
    picker.setCurrentIndex(picker.findData("111"))
    signals = []
    picker.currentIndexChanged.connect(lambda _: signals.append(picker.currentData()))
    picker.showPopup()
    picker.search.setText("同名")
    QTest.keyClick(picker.search, Qt.Key.Key_Down)
    assert picker.currentData() == "111"
    picker.set_rows([second, first])
    assert picker.currentData() == "111" and picker.search.text() == "同名"
    assert picker.results.currentIndex().data(Qt.ItemDataRole.UserRole) == "222"
    QTest.keyClick(picker.search, Qt.Key.Key_Return)
    assert picker.currentData() == "222"
    picker.set_rows([replace(second, state="启动中", action=""), first])
    assert picker.currentData() is None and picker.currentIndex() == -1
    assert signals == ["111", "222", None]


def test_large_list_select_by_click_with_full_identifier_in_narrow_control(picker):
    options = [environment(str(i + 1000000000), "很长的环境名称" * 20) for i in range(2500)]
    picker.set_rows(options)
    picker.showPopup()
    target = options[-1]
    assert matches(picker, target.code) == [target.code]
    picker.results.doItemsLayout()
    point = picker.results.visualRect(picker.results.currentIndex()).center()
    QTest.mouseClick(picker.results.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert picker.currentData() == target.code
    assert target.name in picker.toolTip() and target.code in picker.toolTip()
    for width in [170, 200, 306]:
        picker.resize(width, 36)
        option = QStyleOptionComboBox()
        picker.initStyleOption(option)
        field = picker.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, picker
        )
        assert option.currentText.endswith(target.code)
        assert option.fontMetrics.horizontalAdvance(option.currentText) <= field.width()
