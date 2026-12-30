"""Creating a HubStudio environment is a resumable part of the existing Ads task."""

from contextlib import closing, contextmanager
from types import SimpleNamespace

import pytest
from conftest import mock_environment_pages
from test_ads import TARGET, Browser, request
from test_ads import device as device
from test_hub_provision import EMAIL, PROXY
from test_hub_provision import setup as setup

from client import ads, ads_browser, ads_inputs, ads_log, storage
from client.ads_state import Checkpoint, find
from client.hubstudio import Environments
from client.hubstudio.api import HubError


def new_task(task_id="new-account", email=EMAIL):
    return ads_inputs.parse_request(
        {
            "task_id": task_id,
            "mode": "check",
            "params": {"email": email},
            "new_environment": {
                "proxy_host": PROXY["host"],
                "proxy_port": PROXY["port"],
                "proxy_username": PROXY["username"],
                "proxy_password": PROXY["password"],
                "email_password": "fixture-mail-secret",
            },
        }
    )


@pytest.fixture
def provision(device, setup, monkeypatch):
    fake, api, _, _ = setup
    hub = Environments(device.root)
    hub.api = api
    entered = []
    closed = []

    @contextmanager
    def session(hub, code, *, resume_marker=None, expected_team=None, **options):
        assert expected_team == (fake.team if code == "42" else None)
        entered.append(code)
        browser = Browser(
            [
                {
                    "stage": "verified",
                    "verification": "verified",
                    "identity": {"email": EMAIL, "cid": TARGET["cid"]},
                }
            ]
        )
        yield browser, SimpleNamespace(group_code=expected_team or "", marker="launch")
        assert not browser.actions

    monkeypatch.setattr(ads_browser, "session", session)
    monkeypatch.setattr(hub, "close", lambda code, expected: closed.append(code))
    return fake, hub, entered, closed


def test_resume_after_creation_retains_assigned_id_and_only_binds_once(device, provision, monkeypatch):
    fake, hub, entered, closed = provision
    original = hub.api._request
    task = new_task()

    def unavailable(endpoint, payload, **options):
        if endpoint == "env/list" and payload.get("containerCodes"):
            raise HubError("暂时无法回读")
        return original(endpoint, payload, **options)

    with monkeypatch.context() as patch:
        patch.setattr(hub.api, "_request", unavailable)
        first = ads.execute(device.root, task, hub=hub)
    assert first["environment"] == "42" and first["status"] == "paused"
    rows = ads_log.entries(device.root, first["run_id"], device.profile.device_id)
    assert any(row["operation"] == "hub.create" and row["outcome"] == "ok" for row in rows)
    assert any(row["operation"] == "hub.verify" and row["outcome"] == "failed" for row in rows)
    assert not entered and not closed
    saved = find(device.root, device.profile.device_id, task.task_id)
    pending = Checkpoint.restore(device.root, saved)
    assert pending.task.environment == "42" and not pending.task.new_environment
    assert pending.state["provision"]["phase"] == "created"
    with closing(storage._read(device.root)) as db:
        raw = "".join(db.iterdump())
    assert all(
        item not in raw for item in (EMAIL, PROXY["password"], "fixture-mail-secret", PROXY["host"])
    )
    fake.team = "other"
    mismatch = ads.resume(device.root, task.task_id, hub=hub)
    assert mismatch["status"] == "paused" and not entered and len(fake.writes) == 1
    fake.team = "17"
    resumed = ads.resume(device.root, task.task_id, hub=hub)
    assert resumed["status"] == "verified"
    assert entered == closed == ["42"]
    assert fake.log.count("env/create") == fake.log.count("container/add-account") == 1
    assert not device.keys


def test_creation_timeout_recovered_without_issuing_a_second_create(device, provision):
    fake, hub, entered, _ = provision
    task = new_task()
    fake.break_on = "env/create"
    fake.accept = False
    first = ads.execute(device.root, task, hub=hub)
    assert first["status"] == "unknown" and first["environment"] == ""
    assert not entered
    assert ads.resume(device.root, task.task_id, hub=hub)["status"] == "unknown"
    assert len(fake.writes) == 1
    fake.break_on = ""
    fake.accept = True
    fake.env = dict(fake.writes[0], containerCode=42, accounts=[])
    final = ads.resume(device.root, task.task_id, hub=hub)
    assert final["status"] == "verified" and final["environment"] == "42"
    assert entered == ["42"] and fake.log.count("env/create") == 1


def test_preparation_credentials_discarded_before_browser_and_stopped_task_resumes(device, provision):
    fake, hub, entered, closed = provision
    task = new_task()
    result = ads.execute(device.root, task, hub=hub, stop=lambda: bool(fake.env))
    assert result["status"] == "paused" and result["environment"] == "42"
    assert not entered and fake.log.count("container/add-account") == 0
    second = ads.resume(device.root, task.task_id, hub=hub, stop=lambda: bool(fake.env.get("accounts")))
    assert second["status"] == "paused" and not entered
    ready = ads._load(device.root, device.profile, task.task_id)
    assert not ready.task.new_environment and "provision" not in ready.state
    assert ads.resume(device.root, task.task_id, hub=hub)["status"] == "verified"
    assert fake.log.count("env/create") == fake.log.count("container/add-account") == 1
    assert entered == closed == ["42"]


def test_duplicate_batch_refused_before_write(device, provision):
    fake, hub, entered, _ = provision
    with pytest.raises(storage.ClientError, match="邮箱重复"):
        ads.run_batch(
            device.root, [new_task(), new_task("second")], lambda _: None, lambda: False, hub=hub
        )
    assert not device.keys and not fake.writes and not entered


def test_batch_mixes_new_and_existing_environments(device, provision):
    fake, hub, entered, closed = provision
    existing = request("check", email=EMAIL)
    results = ads.run_batch(
        device.root, [new_task(), existing], lambda _: None, lambda: False, hub=hub, limit=2
    )
    assert {r["environment"] for r in results} == {"42", existing.environment}
    assert all(r["status"] == "verified" for r in results)
    assert sorted(entered) == sorted(closed) == sorted(["42", existing.environment])
    assert fake.log.count("env/create") == 1


def test_environment_table_shortcut_picks_exact_id_without_launching(device, monkeypatch):
    from test_client_ui import settle

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QAction, QKeySequence
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton

    from client.hubstudio.api import Row
    from client.ui import Page, Window
    from client.ui.ads import EnvironmentSource

    app = QApplication.instance() or QApplication(["ads-pick"])
    window = Window(device.root)
    rows = [
        Row("101", "同名", "已关闭", "", "打开"),
        Row("102", "同名", "已关闭", "", "打开"),
        Row("103", "忙", "使用中", ""),
    ]
    mock_environment_pages(window, monkeypatch, lambda **_: rows)
    try:
        window.show()
        window._refresh()
        settle(app, window)

        def shortcuts(index):
            cell = window.table.cellWidget(index, window.table.ACTIONS)
            return [b for b in cell.findChildren(QPushButton) if b.text() == "填入任务"]

        window.show_page(Page.ADS)
        assert window.ads.creating
        window.show_page(Page.ENVIRONMENTS)
        settle(app, window)
        assert not shortcuts(2)
        shortcuts(1)[0].click()
        settle(app, window)
        view = window.ads
        assert window.current_page == Page.ADS and view.env.currentData() == "102"
        assert not ads.history(device.root)
        assert view.mode.currentData() == "create"
        view.website.setText("example.test")
        view.email.setText(EMAIL)
        view.env_source.setCurrentIndex(EnvironmentSource.NEW)
        view.proxy_host.setFocus()
        app.clipboard().setText("192.0.2.4:3100:demo:se]cret")
        QTest.keySequence(view.proxy_host, QKeySequence(QKeySequence.StandardKey.Paste))
        assert view.proxy_host.text() == "192.0.2.4" and view.proxy_port.text() == "3100"
        assert view.proxy_username.text() == "demo" and view.proxy_password.text() == "se]cret"

        app.clipboard().setText("[2001:db8::2]:8080:other:user:pass")
        menu = view.proxy_host.createStandardContextMenu()
        menu.findChild(QAction, "edit-paste").trigger()
        menu.deleteLater()
        assert view.proxy_host.text() == "2001:db8::2" and view.proxy_port.text() == "8080"
        assert view.proxy_username.text() == "other" and view.proxy_password.displayText() == "user:pass"

        app.clipboard().setText("2001:1234:1234:1234:1234:1234:1234:1234")
        view.proxy_host.selectAll()
        view.proxy_host.paste()
        view.proxy_host.editingFinished.emit()
        assert view.proxy_host.text() == "2001:1234:1234:1234:1234:1234:1234:1234"
        assert view.proxy_port.text() == "8080" and view.proxy_username.text() == "other"

        view.proxy_host.clear()
        QTest.keyClicks(view.proxy_host, "proxy.example.test:1080:demo:typed")
        assert view.proxy_host.displayText() == "proxy.example.test:1080:demo:typed"
        view.proxy_host.editingFinished.emit()
        assert view.proxy_host.text() == "proxy.example.test" and view.proxy_password.text() == "typed"

        view.email_password.setText("test-password")
        view.otp_secret.setText("jbsw y3dp ehpk 3pxp")
        assert not view.otp_secret.isHidden()
        assert view.otp_secret.echoMode() == QLineEdit.EchoMode.Normal
        configuration = view._request()[0].new_environment
        assert configuration["name"] == EMAIL
        assert configuration["otp_secret"] == "JBSWY3DPEHPK3PXP"
        view.env_source.setCurrentIndex(EnvironmentSource.EXISTING)
        assert not view.otp_secret.isHidden() and not view.otp_secret.isEnabled()
        selected = view._request()[0]
        assert selected.environment == "102" and not selected.new_environment
        rows.pop(1)
        window._refresh()
        settle(app, window)
        assert not view.env.currentData() and not view.run.isEnabled()
        view.env_source.setCurrentIndex(EnvironmentSource.NEW)
        assert view.run.isEnabled()
        view._clear()
        assert not view.otp_secret.text()
    finally:
        window.shutdown()
        window.close()
