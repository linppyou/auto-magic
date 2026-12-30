"""Exercise the Ads history and explicit resume controls without launching the client."""

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent, QImage, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from client.ads_inputs import ACTIONS, API_ACTIONS
from client.storage import ClientError
from client.ui.ads import AdsView, Source, _read_field
from client.ui.theme import STYLE

CATALOG = {"role": "member", "items": [{"version": "1.0.0"}]}


@pytest.fixture
def view(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[AdsView]:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(["test"])
    window = QWidget()
    window.data_dir = tmp_path
    window.profile = SimpleNamespace(token_ref="local-test")
    window._active = set()
    layout = QVBoxLayout(window)
    window.ads_header = QVBoxLayout()
    layout.addLayout(window.ads_header)
    window.limit = 2
    window.check_button = QPushButton(window)
    window._render = window._measure = lambda: None
    window._submit = lambda name, operation: None
    window._changing_account = False
    window.set_account_enabled = lambda enabled: None
    window._refresh = window._send_events = lambda **kwargs: None
    panel = AdsView(window, layout)
    monkeypatch.setattr(panel, "reload", lambda: None)
    yield panel
    panel.shutdown()
    window.close()
    app.processEvents()


def row(task: str, stage: str, status: str, **extra: str) -> dict[str, Any]:
    return {
        "task_id": task,
        "environment": "1",
        "mode": "check",
        "version": "1.0.0",
        "stage": stage,
        "status": status,
        "message": "保留现场，等待核对",
        "updated": "2026-01-01T00:00:00+00:00",
        **extra,
    }


def test_plugin_update_runs_in_worker_and_reports_next_browser_launch(
    view: AdsView, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = []

    def submit(name, operation):
        jobs.append((name, operation))
        view.window._active.add(name)

    monkeypatch.setattr(view.window, "_submit", submit)
    calls = []

    def sync(root):
        calls.append(root)
        return "0.3.18", True

    monkeypatch.setattr("client.ui.ads.plugin_update.sync", sync)
    view.completed("ads-plugin-version", "0.3.17", "")
    assert view.plugin_version_label.text() == "Automa 插件 v0.3.17"
    view.plugin_button.click()
    view.plugin_button.click()
    [(name, operation)] = jobs
    assert name == "ads-plugin-update"
    assert not view.plugin_button.isEnabled()
    assert not view.sync_button.isEnabled()
    assert not calls

    value = operation()
    assert calls == [view.root]
    view.window._active.remove(name)
    view.completed(name, value, "")
    assert view.plugin_version_label.text() == "Automa 插件 v0.3.18"
    assert "下次打开浏览器环境时生效" in view.notice.text()
    assert view.plugin_button.isEnabled()
    assert view.sync_button.isEnabled()


def test_plugin_update_preserves_current_version_on_failure(view: AdsView) -> None:
    view.completed("ads-plugin-version", "0.3.17", "")
    view.completed("ads-plugin-update", None, "Automa 插件签名校验失败。")
    assert view.plugin_version_label.text() == "Automa 插件 v0.3.17"
    assert view.notice.text() == "Automa 插件签名校验失败。"
    view.completed("ads-plugin-update", ("0.3.17", False), "")
    assert "没有可安装的更新" in view.notice.text()


@pytest.mark.parametrize("active", ["ads-run", "ads-editor", "ads-sync"])
def test_plugin_update_unavailable_during_active_ads_work(view: AdsView, active: str) -> None:
    view.window._active.add(active)
    view._buttons()
    assert not view.plugin_button.isEnabled()


@pytest.mark.parametrize("name", ["mode", "env_source", "source", "concurrency"])
@pytest.mark.parametrize("focused", [False, True])
def test_wheel_scrolls_ads_form_without_changing_parameters(
    view: AdsView, name: str, focused: bool
) -> None:
    if name == "concurrency":
        view.source.setCurrentIndex(Source.FILE)
        field = view.stats.limit
        value, changed, key = field.value, field.valueChanged, Qt.Key.Key_Up
    else:
        field = getattr(view, name)
        value = field.currentIndex
        if name == "mode":
            changed, key = field.currentIndexChanged, Qt.Key.Key_Down
        else:
            changed = field.currentChanged
            key = Qt.Key.Key_Left if name == "env_source" else Qt.Key.Key_Right
    initial = value()
    changes = []
    changed.connect(changes.append)
    # Keep the form scrollable in each of its layouts.
    view.window.layout().addSpacing(600)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setWidget(view.window)
    scroll.resize(1080, 400)
    scroll.show()
    scroll.activateWindow()
    try:
        QApplication.processEvents()
        scroll.ensureWidgetVisible(field)
        (field if focused else scroll).setFocus()
        QApplication.processEvents()
        assert field.hasFocus() == focused
        before = scroll.verticalScrollBar().value()
        point = field.mapTo(scroll, field.rect().center())
        QTest.wheelEvent(scroll.windowHandle(), point, QPoint(0, -120))
        QApplication.processEvents()
        assert value() == initial and changes == []
        assert scroll.verticalScrollBar().value() > before

        QTest.keyClick(field, key)
        assert changes == [initial - 1 if name == "env_source" else initial + 1]
    finally:
        scroll.takeWidget()
        scroll.close()


@pytest.mark.parametrize("padding", ["\r\n", "\x00", "\u2029"])
def test_signup_trims_website_padding(view: AdsView, padding: str) -> None:
    view.email.setText("member@example.test")
    view.proxy_host.setText("proxy.example.test")
    view.proxy_port.setText("1080")
    view.website.setText(f" https://example.test{padding} ")

    (task,) = view._request()

    assert task.params["website_url"] == "https://example.test/"


@pytest.mark.parametrize(
    ("website", "error"),
    [
        ("https://exa\nmple.test", "含有换行或其他不可打印字符"),
        ("https://example.test/" + "a" * 2048, "不能超过 2048 个字符"),
    ],
)
def test_signup_reports_specific_website_errors(view: AdsView, website: str, error: str) -> None:
    view.email.setText("member@example.test")
    view.proxy_host.setText("proxy.example.test")
    view.proxy_port.setText("1080")
    view.website.setText(website)

    with pytest.raises(ClientError, match=error):
        view._request()


def test_api_mode_defaults_to_new_project_and_all_api_grants(view: AdsView) -> None:
    view.env.addItem("Mock", "10001")
    view.choose_environment("10001")
    view.mode.setCurrentIndex(view.mode.findData("api"))
    view.email.setText("member@example.test")
    view.website.setText("https://example.test")
    assert all(grant.isChecked() and grant.isEnabled() for grant in view.api_grants.values())
    assert view.api_after_signup.isHidden()
    (task,) = view._request()
    assert task.authorization == {"actions": list(API_ACTIONS)}
    assert task.params == {"email": "member@example.test", "cid": "", "api_project": "new"}
    assert not view.materials.isHidden() and not view.materials.isEnabled()
    assert not view.api_panel.isHidden() and view.api_panel.isEnabled()

    view.api_grants["apply_explorer"].setChecked(False)
    view._clear()
    assert view.mode.currentData() == "create" and not view.api_after_signup.isChecked()
    view.mode.setCurrentIndex(view.mode.findData("api"))
    assert all(grant.isChecked() for grant in view.api_grants.values())


@pytest.mark.parametrize("mode", ["create", "resume"])
def test_signup_only_includes_api_grants_after_opt_in(view: AdsView, mode: str) -> None:
    view.env.addItem("Mock", "10001")
    view.choose_environment("10001")
    view.mode.setCurrentIndex(view.mode.findData(mode))
    view.email.setText("member@example.test")
    view.website.setText("https://example.test")

    assert not view.api_after_signup.isChecked()
    (task,) = view._request()
    assert "api_project" not in task.params
    assert task.authorization == {"actions": list(ACTIONS), "amount": "50.00", "currency": "USD"}

    view.api_after_signup.setChecked(True)
    (task,) = view._request()
    assert task.params["api_project"] == "new"
    assert task.authorization["actions"] == [*ACTIONS, *API_ACTIONS]

    view.mode.setCurrentIndex(view.mode.findData("check"))
    (task,) = view._request()
    assert not view.api_panel.isEnabled()
    assert task.params == {"email": "member@example.test", "cid": ""}
    assert task.authorization == {"actions": []}


def test_api_requires_creation_grant_and_respects_other_grants(view: AdsView) -> None:
    view.env.addItem("Mock", "10001")
    view.choose_environment("10001")
    view.mode.setCurrentIndex(view.mode.findData("api"))
    view.email.setText("member@example.test")
    view.version = "1.0.0"
    view._ready = True
    view._buttons()
    assert view.run.isEnabled()

    view.api_grants["create_project"].setChecked(False)
    assert not view.run.isEnabled()
    with pytest.raises(ClientError, match="创建独立 Cloud 项目"):
        view._request()

    view.api_grants["create_project"].setChecked(True)
    view.api_grants["apply_explorer"].setChecked(False)
    assert view.run.isEnabled()
    (task,) = view._request()
    assert task.params["api_project"] == "new"
    assert task.authorization == {"actions": ["create_project", "enable_api"]}


@pytest.mark.parametrize("side", ["front", "back"])
def test_document_picker_previews_dropped_and_clicked_images(
    view: AdsView, side: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = view.groups["identity"]
    document = identity["document_type"]
    document.setCurrentIndex(document.findData("drivers_license"))
    picker = identity[side]
    preview = picker.preview_button
    assert picker.acceptDrops() and preview.icon().isNull() and preview.isHidden()

    mime = QMimeData()
    filename = tmp_path / "test image.PNG"
    image = QImage(400, 200, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.red)
    assert image.save(str(filename))
    mime.setUrls([QUrl.fromLocalFile(str(filename))])
    actions = Qt.DropAction.CopyAction | Qt.DropAction.MoveAction
    button = Qt.MouseButton.LeftButton
    modifiers = Qt.KeyboardModifier.NoModifier
    position = QPointF(6, 6)
    enter = QDragEnterEvent(position, actions, mime, button, modifiers)
    QApplication.sendEvent(picker, enter)
    assert enter.isAccepted() and _read_field(picker) is None
    move = QDragMoveEvent(position, actions, mime, button, modifiers)
    QApplication.sendEvent(picker, move)
    assert move.isAccepted() and _read_field(picker) is None
    drop = QDropEvent(position, actions, mime, button, modifiers)
    QApplication.sendEvent(picker, drop)
    assert drop.isAccepted() and drop.dropAction() == Qt.DropAction.CopyAction
    assert _read_field(picker) == filename
    assert not preview.isHidden()
    thumbnail = preview.icon().pixmap(preview.iconSize()).toImage()
    assert not thumbnail.isNull()
    assert thumbnail.width() / thumbnail.height() == pytest.approx(2, abs=0.05)
    color = thumbnail.pixelColor(thumbnail.rect().center())
    assert color.red() > color.blue()

    mime.setUrls([QUrl("https://example.test/image.png")])
    rejected = QDragEnterEvent(position, actions, mime, button, modifiers)
    QApplication.sendEvent(picker, rejected)
    assert not rejected.isAccepted() and _read_field(picker) == filename

    replacement = tmp_path / "replacement.jpg"
    image = QImage(200, 400, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.blue)
    assert image.save(str(replacement))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(replacement), ""))
    picker.replace_button.click()
    assert _read_field(picker) == replacement
    thumbnail = preview.icon().pixmap(preview.iconSize()).toImage()
    assert not thumbnail.isNull()
    assert thumbnail.width() / thumbnail.height() == pytest.approx(0.5, abs=0.05)
    color = thumbnail.pixelColor(thumbnail.rect().center())
    assert color.blue() > color.red()


def test_document_thumbnail_opens_draggable_preview_separately_from_replacement(
    view: AdsView, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = view.groups["identity"]
    picker = identity["front"]
    photo = tmp_path / "photo.png"
    image = QImage(640, 320, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.green)
    assert image.save(str(photo))
    picker._select(str(photo))
    thumbnail = picker.preview_button.icon().pixmap(picker.preview_button.iconSize())
    changes = []
    picker.selection_changed.connect(changes.append)

    replacement = tmp_path / "replacement.png"
    assert image.save(str(replacement))
    file_requests = []

    def choose(*args):
        file_requests.append(args)
        return str(replacement), ""

    def visible_previews():
        return [dialog for dialog in picker.findChildren(QDialog) if dialog.isVisible()]

    monkeypatch.setattr(QFileDialog, "getOpenFileName", choose)
    view.window.setStyleSheet(STYLE)
    view.window.show()
    QApplication.processEvents()
    assert picker.preview_button.height() >= thumbnail.deviceIndependentSize().height()
    QTest.mouseClick(picker.preview_button, Qt.MouseButton.LeftButton)
    [dialog] = visible_previews()
    assert not dialog.isModal() and QApplication.activeModalWidget() is None
    [image_label] = [label for label in dialog.findChildren(QLabel) if not label.pixmap().isNull()]
    preview = image_label.pixmap()
    assert preview.deviceIndependentSize().width() > thumbnail.deviceIndependentSize().width()
    image = preview.toImage()
    assert image.width() / image.height() == pytest.approx(2, abs=0.05)
    color = image.pixelColor(image.rect().center())
    assert color.green() > color.red()
    assert _read_field(picker) == photo and not file_requests and not changes

    before = dialog.pos()
    start = image_label.mapToGlobal(image_label.rect().center())
    offset = QPoint(30, 18)
    left = Qt.MouseButton.LeftButton
    no_button = Qt.MouseButton.NoButton
    for kind, point, button, held in (
        (QEvent.Type.MouseButtonPress, start, left, left),
        (QEvent.Type.MouseMove, start + offset, no_button, left),
        (QEvent.Type.MouseButtonRelease, start + offset, left, no_button),
    ):
        event = QMouseEvent(
            kind,
            QPointF(image_label.mapFromGlobal(point)),
            QPointF(point),
            button,
            held,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(image_label, event)
    assert dialog.pos() == before + offset

    birth_date = identity["dob"]
    QTest.mouseClick(birth_date, left)
    QTest.keyClicks(birth_date, "1980-01-02")
    assert birth_date.text() == "1980-01-02" and dialog.isVisible()

    QTest.mouseClick(picker.preview_button, left)
    assert visible_previews() == [dialog]
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert not visible_previews()
    QTest.mouseClick(picker.preview_button, left)
    [dialog] = visible_previews()
    [close] = [button for button in dialog.findChildren(QPushButton) if button.text() == "关闭"]
    QTest.mouseClick(close, left)
    assert not visible_previews()

    assert picker.replace_button.text() == "更换图片"
    QTest.mouseClick(picker.preview_button, left)
    assert visible_previews()
    QTest.mouseClick(picker.replace_button, left)
    assert len(file_requests) == 1 and _read_field(picker) == replacement
    assert changes == [str(replacement)] and not visible_previews()


def test_document_picker_clears_preview_on_invalid_file_type_change_and_reset(
    view: AdsView, tmp_path: Path
) -> None:
    identity = view.groups["identity"]
    front, back = identity["front"], identity["back"]
    photo = tmp_path / "photo.png"
    image = QImage(400, 200, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.green)
    assert image.save(str(photo))

    for picker in (front, back):
        picker._select(str(photo))
        assert not picker.preview_button.icon().isNull()

    unreadable = tmp_path / "unreadable.jpg"
    unreadable.write_bytes(b"not an image")
    front._select(str(unreadable))
    assert front.preview_button.isHidden() and not back.preview_button.icon().isNull()

    front._select(str(photo))
    document = identity["document_type"]
    document.setCurrentIndex(document.findData("passport"))
    assert all(
        picker.preview_button.icon().isNull() and _read_field(picker) is None for picker in (front, back)
    )
    assert not back.isEnabled()

    front._select(str(photo))
    assert not front.preview_button.icon().isNull()
    view._clear()
    assert front.preview_button.icon().isNull() and _read_field(front) is None


def test_license_autofill_respects_sharing_and_manual_values(view, tmp_path, monkeypatch):
    scan = []
    monkeypatch.setattr(view.window, "_submit", lambda name, operation: scan.append((name, operation)))
    recognized = {
        "full_name": "Sample Person",
        "street": "12 Sample Rd",
        "city": "Example City",
        "state": "MA",
        "zip": "01234",
        "dob": "1990-02-05",
    }
    photo = tmp_path / "front.png"

    def recognize(path, side):
        assert (path, side) == (photo, "front")
        return recognized

    monkeypatch.setattr("client.ui.ads.recognize_license", recognize)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(photo), ""))
    billing, identity = view.groups["billing"], view.groups["identity"]
    view.version = "1.0.0"
    view._ready = True
    view._buttons()
    assert view.run.isEnabled()
    view.same_name.setChecked(False)
    billing["name"].setText("Payer Name")
    identity["front"].replace_button.click()
    assert not view.run.isEnabled()
    billing["city"].setText("Manually Entered City")

    [(name, operation)] = scan
    view.completed(name, operation(), "")
    assert view.run.isEnabled()
    assert identity["full_name"].text() == "Sample Person"
    assert billing["name"].text() == "Payer Name"
    assert billing["city"].text() == identity["city"].text() == "Manually Entered City"
    for key in ("street", "state", "zip"):
        assert billing[key].text() == identity[key].text() == recognized[key]
    materials = view._form_materials()
    assert identity["dob"].text() == materials["identity"]["dob"] == "1990-02-05"
    assert "dob" not in materials["billing"]
    assert not identity["ssn"].text()

    scan.clear()
    identity["front"].replace_button.click()
    identity["dob"].setText("1991-03-06")
    [(name, operation)] = scan
    view.completed(name, operation(), "")
    assert identity["dob"].text() == "1991-03-06"


def test_license_replacement_and_clear_ignore_stale_recognition(view, tmp_path, monkeypatch):
    scan = []
    monkeypatch.setattr(view.window, "_submit", lambda name, operation: scan.append((name, operation)))
    monkeypatch.setattr(
        "client.ui.ads.recognize_license",
        lambda path, side: {"full_name": path.stem, "dob": "1990-02-05"},
    )
    identity, billing = view.groups["identity"], view.groups["billing"]
    identity["front"]._select(str(tmp_path / "Old Name.png"))
    identity["front"]._select(str(tmp_path / "New Name.png"))
    [(name, operation)] = scan
    scan.clear()
    view.completed(name, operation(), "")
    assert not billing["name"].text() and not identity["dob"].text()
    [(name, operation)] = scan
    scan.clear()
    view.completed(name, operation(), "")
    assert billing["name"].text() == "New Name"
    assert identity["dob"].text() == "1990-02-05"

    identity["front"]._select(str(tmp_path / "Discarded Name.png"))
    assert not billing["name"].text() and not identity["dob"].text()
    [(name, operation)] = scan
    view._clear()
    view.completed(name, operation(), "")
    assert not billing["name"].text() and _read_field(identity["front"]) is None
    assert not identity["dob"].text()


def test_paused_batch_requires_explicit_original_row(
    view: AdsView, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    view.window.hub = object()
    monkeypatch.setattr("client.ui.ads.ads.resume", lambda root, task, *a, **kw: calls.append(task))
    monkeypatch.setattr(view, "_launch", lambda name, run: run())
    rows = [row("A", "prepare", "paused"), row("B", "ads_target", "queued"), row("C", "queue", "paused")]
    view.completed("ads-run", rows, "")
    view.completed("ads-data", (CATALOG, rows, [], "", []), "")
    assert "未启动 2 项" in view.notice.text() and "已暂停 1 项" in view.notice.text()
    assert [view.table.item(i, 4).text() for i in range(3)] == ["已暂停", "未启动", "未启动"]
    assert view.table.item(1, 3).text() == "等待调度"
    assert not view.proceed.isEnabled()
    view.table.selectRow(1)
    assert view.proceed.text() == "启动所选任务" and rows[1]["message"] in view.detail.text()
    view.completed("ads-data", (CATALOG, [rows[1], rows[2]], [], "", []), "")
    assert not calls
    view.proceed.click()
    assert calls == ["B"]
    view.completed("ads-data", (CATALOG, [rows[2]], [], "", []), "")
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
    view.completed("ads-data", (CATALOG, rows, [], "", []), "")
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
    view.completed("ads-data", (CATALOG, rows, [], "", []), "")
    assert [view.table.item(i, 4).text() for i in range(3)] == ["验证有待办", "开户未完成", "已通过验证"]
    view.completed("ads-run", rows[:1], "")
    assert "验证有待办" in view.notice.text()
    view.completed("ads-run", rows, "")
    assert "已通过验证 1 项" in view.notice.text()


def test_manual_wait_updates_only_local_history_and_preserves_final_status(
    view: AdsView,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(view, "reload", lambda: calls.append("history"))
    view.window._refresh = lambda **kw: pytest.fail("unexpected environment scan")
    view.window._active.add("ads-run")
    view._progress("请本人完成验证")
    view._progress("正在等待侧栏")
    assert view._history_timer.isActive() and not calls
    view._show_progress_rows()
    assert calls == ["history"]
    pending = dict(row("A", "ads_verification", "running"), waiting_for_user=True)
    view.completed("ads-data", (CATALOG, [pending], [], "", []), "")
    assert view.table.item(0, 4).text() == "等待本人验证"
    view.window._active.clear()
    view.window._refresh = lambda **kw: None
    view.completed("ads-run", [row("A", "ads_review", "verified")], "")
    view._progress("迟到的进度事件")
    assert not view._history_timer.isActive()
    assert "已通过验证" in view.notice.text()


def test_saved_api_plan_has_a_separate_explicit_control(view, monkeypatch):
    requests = []
    view.window.hub = object()
    monkeypatch.setattr(view, "_launch", lambda name, run: run())
    monkeypatch.setattr(
        "client.ui.ads.ads.resume",
        lambda root, task, *a, **kw: requests.append((task, kw["continue_api"])),
    )
    pending = dict(row("A", "ads_review", "reviewing"), api_planned=["enable_api", "apply_explorer"])
    view.completed("ads-data", (CATALOG, [pending, row("B", "ads_review", "reviewing")], [], "", []), "")
    view.table.selectRow(0)
    assert view.proceed.text() == "继续查询" and not view.api_continue.isHidden()
    assert "申请 Explorer 权限" in view.detail.text()
    view.proceed.click()
    view.api_continue.click()
    assert requests == [("A", False), ("A", True)]
    view.table.selectRow(1)
    assert view.api_continue.isHidden()
