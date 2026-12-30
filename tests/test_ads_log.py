"""Local diagnostics are correlated by run, never transported with task events."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from threading import Barrier
from types import SimpleNamespace

import pytest
from test_ads import TARGET, Browser, request
from test_ads import device as device

from client import ads, ads_log, storage
from client.google_login import GoogleLoginBridge
from client.hubstudio.api import GmailCredentials
from client.tasks import journal
from client.workflows.transport import Unconfirmed
from contracts.tasks import MAX_CONCURRENCY


def test_password_pause_has_a_local_reason_and_resume_has_its_own_log(device, monkeypatch):
    def login(op, **data):
        if op == "start":
            return {
                "error": "sign-in",
                "loginTab": 7,
                "mailSteps": [{"name": "gmail.entry", "offset": 0}],
            }
        assert op == "login" and data["action"] == "read"
        return {"state": "manual", "step": "password", "reason": "account-mismatch"}

    sessions = iter([SimpleNamespace(send=login), Browser([{"stage": "verified"}])])

    @contextmanager
    def session(hub, code, **opts):
        with opts["trace"]("extension.connect"):
            browser = next(sessions)
        yield browser, SimpleNamespace(marker="fixture", group_code="")

    monkeypatch.setattr(ads.ads_browser, "session", session)
    hub = SimpleNamespace(close=lambda *a, **kw: None)
    task = request("create", website_url="https://example.test/")
    result = ads.execute(device.root, task, hub=hub)
    assert result["status"] == "paused" and "页面邮箱、账号标签或任务邮箱不一致" in result["message"]
    first = result["run_id"]
    owner = device.profile.device_id
    rows = ads_log.entries(device.root, first, owner)
    assert not ads_log.entries(device.root, first, "different-owner")
    assert [r["operation"] for r in rows] == [
        "extension.connect",
        "start",
        "gmail.entry",
        "login.read",
        "login.pause",
        "finish",
    ]
    assert rows[3]["detail"] == "password" and rows[3]["reason"] == "account-mismatch"
    assert rows[3]["outcome"] == "manual" and rows[3]["duration_ms"] >= 0
    assert rows[-1]["outcome"] == "paused"
    for event, _ in journal.timeline(device.root, first):
        assert "account-mismatch" not in event.model_dump_json()
    resumed = ads.resume(device.root, task.task_id, hub=hub)
    assert resumed["status"] == "verified" and resumed["run_id"] != first
    later = ads_log.entries(device.root, resumed["run_id"], owner)
    assert later[-1]["operation"] == "browser.close" and later[-1]["outcome"] == "ok"
    assert not any(row["operation"].startswith("login.") for row in later)
    assert rows == ads_log.entries(device.root, first, owner)


def test_login_and_browser_diagnostics_never_store_inputs_or_raw_replies(device):
    initial = journal.enqueue_ads(device.root, device.profile, "10001", "1.2.3")
    log = ads_log.RunLog(device.root, initial.run_id)
    secret = "private-fixture-text"
    calls = []
    states = iter(["identifier", "password", "totp", "done"])

    def send(op, **data):
        calls.append(op)
        if op == "start" and len(calls) == 1:
            return {"error": "sign-in", "loginTab": 7}
        if op == "login":
            state = next(states) if data["action"] == "read" else "submitted"
            return {"state": state, "documentId": secret, "message": secret}
        if op == "api":
            return {"state": "clicked", "project": secret}
        if op == "page":
            return {"reason": secret, "stage": secret, "identity": TARGET, "error": secret}
        return {"tab": 7}

    bridge = ads_log.LoggedBridge(SimpleNamespace(send=send), log)
    login = GoogleLoginBridge(
        bridge,
        TARGET["email"],
        lambda: GmailCredentials(secret, "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"),
        lambda: True,
        lambda _: None,
        wall_clock=lambda: 61,
        on_pause=log.login_paused,
    )
    assert login.send("start", email=TARGET["email"]) == {"tab": 7}
    bridge.send("api", action="enable", screen="library", target={"project": secret})
    bridge.send("page", request={"action": "read", "params": {"website_url": secret}})
    rows = ads_log.entries(device.root, initial.run_id, device.profile.device_id)
    assert [r["detail"] for r in rows if r["operation"] == "login.submit"] == [
        "identifier",
        "password",
        "totp",
    ]
    assert rows[-2]["operation"] == "api.enable" and rows[-2]["outcome"] == "clicked"
    assert rows[-1]["reason"] == "unexpected"
    serialized = repr(
        [tuple(row[key] for key in ("operation", "detail", "outcome", "reason")) for row in rows]
    )
    for value in (secret, TARGET["email"], TARGET["cid"], "GEZDGNBV", "287082"):
        assert value not in serialized


def test_first_signup_logging_distinguishes_waiting_from_existing_account_failure(device):
    initial = journal.enqueue_ads(device.root, device.profile, "10001", "1.2.3")
    log = ads_log.RunLog(device.root, initial.run_id)
    page = {"stage": "accounts", "error": "identity-ambiguous"}
    bridge = ads_log.LoggedBridge(SimpleNamespace(send=lambda *a, **kw: page), log)
    bridge.send("page", request={"action": "read", "mode": "create"})
    bridge.send("page", request={"action": "read", "mode": "resume"})
    rows = ads_log.entries(device.root, initial.run_id, device.profile.device_id)
    assert [(r["detail"], r["outcome"], r["reason"]) for r in rows] == [
        ("accounts", "waiting", ""),
        ("accounts", "failed", "identity-ambiguous"),
    ]


def test_recovery_marks_interrupted_step_and_lost_reply_is_not_success(device, caplog):
    event = journal.enqueue_ads(device.root, device.profile, "10001", "1.2.3")
    log = ads_log.RunLog(device.root, event.run_id)
    with pytest.raises(Unconfirmed):
        with log.step("page.advance", "pay"):
            raise Unconfirmed("private page detail")
    log.note("page.read", "identity", "running")
    storage.initialize(device.root)
    journal.recover(device.root)
    entries = ads_log.entries(device.root, event.run_id, device.profile.device_id)
    assert [(r["outcome"], r["reason"]) for r in entries] == [
        ("unknown", "connection"),
        ("interrupted", ""),
    ]
    assert "private page detail" not in repr([dict(r) for r in entries]) + caplog.text


def test_diagnostics_failure_does_not_repeat_or_block_an_operation(device, caplog):
    event = journal.enqueue_ads(device.root, device.profile, "10001", "1.2.3")
    with storage.writing(device.root) as db:
        db.execute("DROP TABLE ads_step_log")
    sent = []

    def send(op, **data):
        sent.append(op)
        return {"changed": True}

    bridge = ads_log.LoggedBridge(SimpleNamespace(send=send), ads_log.RunLog(device.root, event.run_id))
    assert bridge.send("page", request={"action": "advance", "actionId": "pay"}) == {"changed": True}
    assert sent == ["page"] and "ads_step_log_unavailable" in caplog.text
    storage.initialize(device.root)
    assert not ads_log.entries(device.root, event.run_id, device.profile.device_id)
    assert journal.timeline(device.root, event.run_id)[0][0] == event


def test_parallel_runs_keep_independent_complete_logs(device):
    events = [
        journal.enqueue_ads(device.root, device.profile, str(i + 1), "1.2.3")
        for i in range(MAX_CONCURRENCY)
    ]
    concurrent = Barrier(MAX_CONCURRENCY, timeout=10)

    def record(event):
        log = ads_log.RunLog(device.root, event.run_id)
        for _ in range(3):
            with log.step("page.read", "business"):
                concurrent.wait()

    with ThreadPoolExecutor(max_workers=MAX_CONCURRENCY) as pool:
        list(pool.map(record, events))
    for event in events:
        rows = ads_log.entries(device.root, event.run_id, device.profile.device_id)
        assert len(rows) == 3 and all(r["outcome"] == "ok" for r in rows)


def test_steps_dialog_shows_copyable_local_log_for_ads_only(device, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit, QTabWidget

    from client.ui.tasks import show_timeline

    app = QApplication.instance() or QApplication(["test"])
    event = journal.enqueue_ads(device.root, device.profile, "10001", "1.2.3")
    owner = device.profile.device_id
    log = ads_log.RunLog(device.root, event.run_id)
    log.login_paused("password", "account-mismatch")
    parent = QDialog()
    displayed = []
    copied = []
    monkeypatch.setattr(QApplication, "clipboard", lambda: SimpleNamespace(setText=copied.append))

    def inspect(dialog):
        tabs = dialog.findChild(QTabWidget)
        assert tabs.tabText(1) == "执行日志"
        tabs.setCurrentIndex(1)
        box = dialog.findChild(QPlainTextEdit)
        assert box.isReadOnly()
        displayed.append(box.toPlainText())
        tabs.cornerWidget().click()

    monkeypatch.setattr(QDialog, "exec", inspect)
    show_timeline(parent, device.root, event.run_id, ads_owner=owner)
    show_timeline(parent, device.root, event.run_id, ads_owner="other")
    assert "等待调度" in displayed[0] and "密码" in displayed[0] and "account-mismatch" in displayed[0]
    assert displayed[1] == ""
    assert len(copied) == 1 and event.run_id in copied[0] and copied[0].endswith(displayed[0])
    parent.close()
    app.processEvents()


def test_modeless_viewer_follows_new_attempts_and_can_pin_a_run(device, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QWidget

    from client.ui.tasks import AdsLogWindow

    app = QApplication.instance() or QApplication(["test"])
    parent = QWidget()
    owner = device.profile.device_id
    viewer = AdsLogWindow(parent, device.root, owner)
    copied = []
    monkeypatch.setattr(QApplication, "clipboard", lambda: SimpleNamespace(setText=copied.append))
    try:
        viewer.open_for()
        assert viewer.isVisible() and not viewer.isModal() and viewer.timer.isActive()
        assert not viewer.log.copy_button.isEnabled()
        first = journal.enqueue_ads(device.root, device.profile, "123", "1.2.3")
        log = ads_log.RunLog(device.root, first.run_id)
        with log.step("login.read", "password") as step:
            viewer.timer.timeout.emit()
            assert "密码" in viewer.log.toPlainText() and "执行中" in viewer.log.toPlainText()
            step.observe(
                "login.read", {"state": "manual", "step": "password", "reason": "account-missing"}
            )
        viewer.refresh()
        assert "等待页面就绪" in viewer.log.toPlainText()
        assert "需人工处理" not in viewer.log.toPlainText()
        log.login_paused("password", "account-missing")
        viewer.refresh()
        assert "暂停 Google 登录" in viewer.log.toPlainText()
        second = journal.enqueue_ads(device.root, device.profile, "456", "1.2.3")
        hidden = journal.enqueue_ads(
            device.root, replace(device.profile, device_id="other"), "789", "1.2.3"
        )
        viewer.refresh()
        assert viewer.runs.findData(hidden.run_id) == -1
        assert second.run_id[:8] in viewer.status.text()
        assert "密码" not in viewer.log.toPlainText()
        journal.save(device.root, journal.advance(first, "prepare", "running"))
        viewer.refresh()
        assert first.run_id[:8] in viewer.status.text()
        viewer.runs.setCurrentIndex(viewer.runs.findData(first.run_id))
        journal.enqueue_ads(device.root, device.profile, "321", "1.2.3")
        viewer.refresh()
        viewer.log.copy_button.click()
        assert first.run_id in copied[-1] and "account-missing" in copied[-1]
        assert second.run_id not in copied[-1] and hidden.run_id not in copied[-1]
        viewer.close()
        assert not viewer.timer.isActive()
        viewer.open_for(second.run_id)
        assert viewer.runs.currentData() == second.run_id and "密码" not in viewer.log.toPlainText()
    finally:
        viewer.close()
        parent.close()
        app.processEvents()
