"""User-facing task file and desktop integration, no device or browser required."""

import os
import time
from threading import Event

import pytest
from conftest import mock_environment_pages
from openpyxl import load_workbook

from client import storage, workflows
from client.hubstudio.api import Row
from client.tasks import journal, sheets
from client.tasks.resources import Sample


def test_excel_template_roundtrip_and_invalid_rows(tmp_path):
    path = tmp_path / "任务.xlsx"
    sheets.template(path)
    with pytest.raises(storage.ClientError, match="没有任务"):
        sheets.load(path)
    book = load_workbook(path)
    sheet = book.active
    assert sheet.column_dimensions["A"].number_format == "@"
    assert len(sheet.data_validations.dataValidation) == 2
    sheet.append(["000201", "登记表预览", "AM-0012", "样例一"])
    sheet.append([])
    sheet.append([202, "分组登记预览", "AM-0013", "样例二", "对照组"])
    book.save(path)
    jobs = sheets.load(path)
    assert [(j.row_number, j.request.code) for j in jobs] == [(2, "000201"), (4, "202")]
    assert jobs[1].request.group == "对照组" and jobs[1].request.workflow_id == "grouped"
    for field, bad in (("E4", "未知组"), ("C4", "=1+1"), ("A4", 1234567890123456), ("F4", "额外")):
        previous = sheet[field].value
        sheet[field] = bad
        book.save(path)
        with pytest.raises(storage.ClientError, match="第 4 行"):
            sheets.load(path)
        sheet[field] = previous
    book.create_sheet()
    book.save(path)
    with pytest.raises(storage.ClientError, match="一张"):
        sheets.load(path)


def test_csv_duplicate_rows_are_independent_and_never_in_history(tmp_path):
    path = tmp_path / "任务.csv"
    sheets.template(path)
    line = "001,registration,AM-5123,演示甲,\n"
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line * 2)
    jobs = sheets.load(path)
    assert jobs[0].request.run_id != jobs[1].request.run_id
    storage.initialize(tmp_path)
    journal.enqueue(tmp_path, jobs, storage.profile(tmp_path))
    assert journal.batches(tmp_path)[0]["total"] == 2
    for job in jobs:
        assert journal.timeline(tmp_path, job.request.run_id)[0][1] == "仅本机"
    raw = (tmp_path / "client.db").read_bytes()
    assert b"AM-5123" not in raw and "演示甲".encode() not in raw
    path.write_text("错误表头\n" + line, encoding="utf-8")
    with pytest.raises(storage.ClientError, match="首行"):
        sheets.load(path)
    path.write_bytes(b"X" * (sheets.MAX_BYTES + 1))
    with pytest.raises(storage.ClientError, match="超过"):
        sheets.load(path)


def test_batch_controls_and_timeline(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QFileDialog, QTableWidget

    from client.ui import Window

    qt = QApplication.instance() or QApplication([])
    storage.initialize(tmp_path)
    path = tmp_path / "sheet.xlsx"
    window = Window(tmp_path, preview=True)
    mock_environment_pages(window, monkeypatch, lambda **kw: [Row("123", "测试", "已关闭", "", "打开")])
    monkeypatch.setattr(window.monitor, "read", lambda **kw: Sample(10, 5000, 8000))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), "Excel"))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), "Excel"))
    calls = []
    resume = Event()

    def simulate(hub, request, progress, *, on_step, before_open):
        calls.append(request.run_id)
        on_step("prepare")
        on_step("authorize")
        assert before_open()
        on_step("open")
        assert resume.wait(6)
        on_step("close")
        return workflows.Result(request.run_id, request.code, request.workflow_id, "previewed")

    def until(ready):
        deadline = time.monotonic() + 5
        while True:
            qt.processEvents()
            if ready():
                return
            assert time.monotonic() < deadline, window._active
            time.sleep(0.01)

    monkeypatch.setattr(workflows, "execute", simulate)
    try:
        window.show()
        window.start()
        window.show_page(4)
        view = window.batch
        until(lambda: not window._active)
        assert "10%" in view.resources.text() and not view.start.isEnabled()
        view.limit.setValue(3)
        assert journal.get_limit(tmp_path) == 3
        view.template.click()
        until(lambda: not window._active)
        book = load_workbook(path)
        book.active.append(["123", "登记表预览", "AM-0123", "测试一"])
        book.active.append(["123", "登记表预览", "AM-0124", "测试二"])
        book.save(path)
        view.load.click()
        until(lambda: not window._active)
        assert view.grid.rowCount() == 2 and view.start.isEnabled()
        view.start.click()
        view.start.click()
        until(lambda: view.grid.item(0, 4).text() == "启动 Hubstudio 环境")
        assert view.stop.isVisible() and not window.login_button.isEnabled()
        assert not view.limit.isEnabled() and not window.close()
        view.stop.click()
        resume.set()
        until(lambda: not window._active)
        assert len(calls) == 1 and view.grid.item(1, 4).text() == "已取消"
        assert view.grid.item(0, 4).text() == "预览已核对"
        assert "已结束 2 / 2" in view.summary.text()
        assert view.detail.isEnabled() and window.login_button.isEnabled()
        details = []

        def inspect():
            dialog = qt.activeModalWidget()
            grid = dialog.findChild(QTableWidget)
            details.extend(grid.item(i, 1).text() for i in range(grid.rowCount()))
            dialog.accept()

        QTimer.singleShot(100, inspect)
        view.detail.click()
        assert details == [
            "等待调度",
            "校验插件",
            "核对授权和环境",
            "启动 Hubstudio 环境",
            "释放环境",
            "结束",
        ]
        assert not view.start.isEnabled()
        raw = (tmp_path / "client.db").read_bytes()
        assert b"AM-0123" not in raw and b"AM-0124" not in raw
    finally:
        resume.set()
        window.shutdown()
        window.close()


def test_conflicting_run_does_not_block_later_receipts(tmp_path, monkeypatch):
    from dataclasses import replace

    from client import reporting

    storage.initialize(tmp_path)
    profile = replace(storage.profile(tmp_path), token_ref="mock")
    jobs = [
        sheets.Job(i, workflows.Request("201", "registration", "AM-0011", "测试")) for i in range(2, 5)
    ]
    first, conflict, last = journal.enqueue(tmp_path, jobs, profile)
    accepted = []

    def send(_, events):
        if any(e["run_id"] == conflict.run_id for e in events):
            raise reporting.TaskConflict()
        accepted.extend(e["run_id"] for e in events)

    monkeypatch.setattr(reporting, "task_events", send)
    assert journal.flush(tmp_path, profile) == 1
    with pytest.raises(reporting.TaskConflict):
        journal.flush(tmp_path, profile)
    assert journal.flush(tmp_path, profile) == 1
    assert journal.flush(tmp_path, profile) == 0
    assert journal.conflicts(tmp_path, profile) == journal.pending(tmp_path, profile) == 1
    assert journal.timeline(tmp_path, conflict.run_id)[0][1] == "上报冲突"
    assert accepted == [first.run_id, last.run_id]
