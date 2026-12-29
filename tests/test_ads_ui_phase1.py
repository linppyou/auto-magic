"""Exercise the Ads history and explicit resume controls without launching the client."""

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from client.ui.ads import AdsView

CATALOG = {"role": "member", "items": [{"version": "1.0.0"}]}


@pytest.fixture
def view(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[AdsView]:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(["test"])
    window = QWidget()
    window.data_dir = tmp_path
    window.profile = SimpleNamespace(token_ref="local-test")
    window._active = set()
    window._changing_account = False
    window.set_account_enabled = lambda enabled: None
    window._refresh = window._send_events = lambda: None
    panel = AdsView(window, QVBoxLayout(window))
    monkeypatch.setattr(panel, "reload", lambda: None)
    yield panel
    window.close()
    app.processEvents()


def row(task: str, stage: str, status: str, **extra: str) -> dict[str, Any]:
    return {
        "task_id": task, "environment": "1", "mode": "check", "version": "1.0.0",
        "stage": stage, "status": status, "message": "保留现场，等待核对",
        "updated": "2026-01-01T00:00:00+00:00", **extra,
    }


def test_api_mode_excludes_signup_grants_and_clears_project(view: AdsView) -> None:
    view.env.addItem("Mock", "10001")
    view.env.setCurrentIndex(0)
    view.grants["terms"].setChecked(True)
    view.mode.setCurrentIndex(view.mode.findData("api"))
    view.email.setText("member@example.test")
    view.cid.setText("1234567890")
    view.project.setText("demo-local")
    view.grants["apply_explorer"].setChecked(True)
    task, = view._request()
    assert task.authorization["actions"] == ["apply_explorer"]
    assert task.params["api_project"] == "demo-local"
    assert not view.tabs.isTabVisible(0) and view.tabs.isTabVisible(3)
    view._clear()
    assert not view.project.text() and not any(x.isChecked() for x in view.grants.values())


def test_paused_batch_requires_explicit_original_row(view: AdsView, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    view.window.hub = object()
    monkeypatch.setattr("client.ui.ads.ads.resume", lambda root, task, *a, **kw: calls.append(task))
    monkeypatch.setattr(view, "_launch", lambda name, run: run())
    rows = [row("A", "prepare", "paused"), row("B", "ads_target", "queued"), row("C", "queue", "paused")]
    view.completed("ads-run", rows, "")
    view.completed("ads-data", (CATALOG, rows), "")
    assert "未启动 2 项" in view.notice.text() and "已暂停 1 项" in view.notice.text()
    assert [view.table.item(i, 4).text() for i in range(3)] == ["已暂停", "未启动", "未启动"]
    assert view.table.item(1, 3).text() == "等待调度"
    assert not view.proceed.isEnabled()
    view.table.selectRow(1)
    assert view.proceed.text() == "启动所选任务" and rows[1]["message"] in view.detail.text()
    view.completed("ads-data", (CATALOG, [rows[1], rows[2]]), "")
    assert not calls
    view.proceed.click()
    assert calls == ["B"]
    view.completed("ads-data", (CATALOG, [rows[2]]), "")
    assert not view.proceed.isEnabled()
    view.proceed.click()
    assert calls == ["B"]


def test_supplement_continues_selected_original_task(
    view: AdsView, monkeypatch: pytest.MonkeyPatch
) -> None:
    view.window.hub = object()
    calls = []
    monkeypatch.setattr(
        "client.ui.ads.ads.resume",
        lambda root, task, *a, **kw: calls.append((task, kw["supplement"])),
    )
    monkeypatch.setattr(view, "_launch", lambda name, run: run())
    rows = [
        row("A", "ads_verification", "supplement", mode="create"),
        row("B", "ads_review", "reviewing"),
    ]
    view.completed("ads-data", (CATALOG, rows), "")
    view.table.selectRow(0)
    assert not view.supplement.isHidden()
    path = view.root / "sample.json"
    view._continue(supplement=path)
    assert calls == [("A", path)]
    assert view.usage == (1, 0, None)
    view.completed("ads-run", rows[:1], "")
    assert view.usage == (0, 0, None)
    view.table.selectRow(1)
    assert view.supplement.isHidden() and view.proceed.text() == "继续查询"


def test_check_completion_does_not_imply_verified(view: AdsView) -> None:
    rows = [
        row("A", "ads_verification", "completed", verification="required"),
        row("B", "ads_business", "completed", account="signup"),
        row("C", "ads_review", "verified"),
    ]
    view.completed("ads-data", (CATALOG, rows), "")
    assert [view.table.item(i, 4).text() for i in range(3)] == ["验证有待办", "开户未完成", "已通过验证"]
    view.completed("ads-run", rows[:1], "")
    assert "验证有待办" in view.notice.text()
    view.completed("ads-run", rows, "")
    assert "已通过验证 1 项" in view.notice.text()


def test_manual_wait_updates_only_local_history_and_preserves_final_status(
    view: AdsView, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(view, "reload", lambda: calls.append("history"))
    view.window._refresh = lambda: pytest.fail("unexpected environment scan")
    view.window._active.add("ads-run")
    view._progress("请本人完成验证")
    view._progress("正在等待侧栏")
    assert view._history_timer.isActive() and not calls
    view._show_progress_rows()
    assert calls == ["history"]
    pending = dict(row("A", "ads_verification", "running"), waiting_for_user=True)
    view.completed("ads-data", (CATALOG, [pending]), "")
    assert view.table.item(0, 4).text() == "等待本人验证"
    view.window._active.clear()
    view.completed("ads-run", [row("A", "ads_review", "verified")], "")
    view._progress("迟到的进度事件")
    assert not view._history_timer.isActive()
    assert "已通过验证" in view.notice.text()
