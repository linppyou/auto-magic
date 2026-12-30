"""Client-to-console delivery and opt-in read-only Mac HubStudio acceptance."""

import json
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from conftest import mock_environment_pages
from test_ads_signup_live import browser_session as browser_session
from test_ads_signup_live import chromium as chromium
from test_ads_signup_live import prepared_tab
from test_delivery import system as system
from test_hub_provision import EMAIL, TestHub

from client import ads, ads_browser, ads_catalog, reporting, storage
from client.ads_inputs import parse_request
from client.hubstudio import Environments
from client.tasks import journal
from client.workflows import bundle
from contracts.ads_catalog import graph_digest, normalize_graph

CATALOG = "admin/workflows/ads-onboarding"


@pytest.mark.skipif(
    os.environ.get("AM_TEST_AUTOMA") != "1", reason="requires built extension and Chromium"
)
@pytest.mark.parametrize("create_environment", [False, True])
def test_desktop_form_to_packaged_extension_and_console(
    system, chromium, monkeypatch, create_environment
):
    """One click across the real Qt form, local executor, MV3 bundle and task API."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from client.hubstudio.api import LocalAPI, Row
    from client.tasks.resources import Sample
    from client.ui import Window
    from client.ui.ads import EnvironmentSource

    publish(system, 0, "1.0.0")
    context, bridge = chromium
    page, tab = prepared_tab(context)
    page.evaluate("render('verification');render('verified')")
    page.locator(".email").evaluate("(el, email) => el.textContent = email", EMAIL)
    expected = "42" if create_environment else "10001"

    class FixtureBrowser:
        def send(self, op, **payload):
            assert "test-mail-password" not in str(payload)
            assert "test-proxy-password" not in str(payload)
            if op == "start":
                payload["tab"] = tab
            return bridge.send(op, **payload)

    @contextmanager
    def session(hub, code, *, resume_marker=None, expected_team=None, **options):
        assert code == expected
        yield FixtureBrowser(), SimpleNamespace(group_code=expected_team or "", marker="temporary")

    monkeypatch.setattr(ads_browser, "session", session)
    app = QApplication.instance() or QApplication([])
    window = Window(system.data)
    fake = TestHub()
    window.hub.api = LocalAPI(transport=httpx.MockTransport(fake))
    mock_environment_pages(
        window, monkeypatch, lambda **kw: [Row("10001", "测试", "已关闭", "", "打开")]
    )
    monkeypatch.setattr(window.hub, "close", lambda *args, **kwargs: "closed")
    monkeypatch.setattr(window.monitor, "read", lambda **kwargs: Sample(5, 4096, 8192))

    def settle():
        deadline = time.monotonic() + 15
        while window._active:
            app.processEvents()
            page.wait_for_timeout(10)
            assert time.monotonic() < deadline
        app.processEvents()

    try:
        window.show()
        window.show_page(5)
        settle()
        view = window.ads
        view.choose_environment("10001")
        assert view.version == "1.0.0" and view.editor.isVisible()
        view.mode.setCurrentIndex(view.mode.findData("check"))
        view.email.setText(EMAIL)
        if create_environment:
            view.env_source.setCurrentIndex(EnvironmentSource.NEW)
            assert not view.editor.isVisible() and view.env.isVisible() and not view.env.isEnabled()
            assert view.run.text() == "新建并执行"
            view.email_password.setText("test-mail-password")
            view.proxy_host.setText("proxy.example.test:1080:test-login:test-proxy-password")
            view.proxy_host.editingFinished.emit()
            assert view.proxy_port.text() == "1080"
            assert view.proxy_password.text() == "test-proxy-password"
            assert view._request()[0].environment == ""
        view.task_id.setText("desk-check")
        assert view.run.isEnabled()
        view.run.click()
        view.run.click()
        settle()
        assert len(view.records) == 1 and view.records[0]["status"] == "verified", view.notice.text()
        assert view.table.item(0, 4).text() == "已通过验证"
        assert view.table.item(0, 1).text() == expected
        assert not view.email_password.text() and not view.proxy_password.text()
        assert len(fake.writes) == (2 if create_environment else 0)
        assert not view.email.text() and page.evaluate("steps.length") == 0
        uploaded = system.api.get("dashboard/tasks").raise_for_status()
        assert uploaded.json()["total"] == 1 and uploaded.json()["items"][0]["status"] == "verified"
        assert "desk-check" not in uploaded.text and "1234567890" not in uploaded.text
        assert EMAIL not in uploaded.text and "proxy.example.test" not in uploaded.text
    finally:
        window.shutdown()
        window.close()


@pytest.mark.skipif(os.environ.get("AM_TEST_AUTOMA") != "1", reason="needs isolated local Chromium")
def test_published_graph_roundtrips_through_packaged_editor(system, chromium, monkeypatch, tmp_path):
    """Local console → client → isolated MV3 editor → export, with no browser task submitted."""
    from playwright.sync_api import expect
    from test_workflow_catalog import edited_export, export

    context, bridge = chromium
    path = bundle.prepare(tmp_path) / "ads-onboarding.automa.json"
    packaged = json.loads(path.read_bytes())
    assert packaged == json.loads(
        Path("deploy/automa/extension/ads-onboarding.automa.json").read_bytes()
    )
    assert packaged == json.loads(Path("dist/automa/ads-onboarding.automa.json").read_bytes())
    assert ads._editor_source(system.data, system.profile) is None
    initial = publish(system, 0, "1.0.0")
    assert initial["digest"] == graph_digest(normalize_graph(packaged))

    @contextmanager
    def session(hub, environment, **options):
        assert environment == "10001"
        yield bridge, SimpleNamespace(marker="isolated", group_code="")

    monkeypatch.setattr(ads_browser, "session", session)
    captured = []

    def inspect(message):
        if not message.startswith("Automa 已打开"):
            return
        launcher = context.pages[0]
        for _ in range(80):
            launcher.wait_for_timeout(100)
            editor = next((page for page in context.pages if "/newtab.html#" in page.url), None)
            if editor:
                break
        assert editor
        version, digest, expected = ads_catalog.definition(system.data, system.profile, "")
        expect(editor.locator(".vue-flow__node")).to_have_count(len(expected["nodes"]))
        expect(editor.locator(".vue-flow__edge")).to_have_count(len(expected["edges"]))
        for node in editor.locator(".vue-flow__node").all():
            expect(node).to_be_in_viewport(ratio=1)
        assert bridge.send("admin", environment="10001").get("error") == "editor-open"
        editor.locator('button[aria-label="执行"],button[aria-label="Execute"]').click()
        dialog = editor.locator("#am-ads-editor")
        expect(dialog).to_be_visible()
        with editor.expect_download() as event:
            dialog.get_by_role("button", name="导出发布文件").click()
        graph = normalize_graph(json.loads(event.value.path().read_bytes()))
        assert version in message and digest == graph_digest(graph) and graph == expected
        assert "private draft" not in editor.evaluate(
            "async () => JSON.stringify(await chrome.storage.local.get(null))"
        )
        captured.append((editor.url, graph["nodes"][-1]["data"].get("intervalSeconds")))
        editor.close()

    ads.open_editor(system.data, "10001", ready=inspect)
    system.api.post(
        CATALOG + "/publish",
        json={"graph": export(23), "version": "1.0.1", "expected_revision": 1},
    ).raise_for_status()
    source = ads._editor_source(system.data, system.profile)
    assert bridge.send("admin", environment="10001", source={**source, "intervalSeconds": 24}) == {
        "error": "catalog-mismatch"
    }
    ads.open_editor(system.data, "10001", ready=inspect)
    system.api.post(CATALOG + "/1.0.0/activate", json={"expected_revision": 2}).raise_for_status()
    ads.open_editor(system.data, "10001", ready=inspect)
    assert [interval for _, interval in captured] == [15, 23, 15]
    assert captured[0] == captured[2] and captured[0][0] != captured[1][0]
    system.api.post(
        CATALOG + "/publish",
        json={"graph": edited_export(), "version": "2.0.0", "expected_revision": 3},
    ).raise_for_status()
    ads.open_editor(system.data, "10001", ready=inspect)
    assert captured[-1][1] is None and captured[-1][0] != captured[0][0]


def publish(system, revision, version, interval=15):
    path = Path("deploy/automa/extension/ads-onboarding.automa.json")
    graph = json.loads(path.read_text())["drawflow"]
    graph["nodes"][-1]["data"]["intervalSeconds"] = interval
    return (
        system.api.post(
            CATALOG + "/publish",
            json={"graph": graph, "version": version, "expected_revision": revision},
        )
        .raise_for_status()
        .json()
    )


def test_published_flow_heartbeat_late_member_and_rollback(system, tmp_path, monkeypatch):
    member = tmp_path / "member"
    storage.initialize(member)
    credentials = dict(username="ads-member", password=secrets.token_urlsafe(24))
    system.api.post("admin/users", json=credentials).raise_for_status()
    publish(system, 0, "1.0.0")
    profile = reporting.login(member, system.url, "测试客户端", **credentials)
    reporting.heartbeat(profile, 0, data_dir=member)
    assert ads_catalog.cached(member)["role"] == "member"
    assert ads_catalog.definition(member, profile, "")[0] == "1.0.0"
    with pytest.raises(storage.ClientError, match="管理员"):
        ads.open_editor(member, "123")
    release = publish(system, 1, "1.0.1", 20)
    reporting.heartbeat(profile, 0, data_dir=member)
    assert ads_catalog.definition(member, profile, "")[0] == "1.0.1"
    task = parse_request(
        {"task_id": "task-one", "environment": "123", "mode": "check", "params": {"cid": "1234567890"}}
    )
    record = ads._new(member, profile, task)
    system.api.post(CATALOG + "/1.0.0/activate", json={"expected_revision": 2}).raise_for_status()
    reporting.heartbeat(profile, 0, data_dir=member)
    assert ads_catalog.definition(member, profile, "")[0] == "1.0.0"
    assert ads_catalog.definition(member, profile, record.version, release["digest"])[0] == "1.0.1"

    class Browser:
        def send(self, op, **kw):
            if op == "start":
                return {"ok": True, "tab": 44}
            assert op == "page" and kw["request"]["action"] == "read"
            return {
                "stage": "verified",
                "verification": "verified",
                "identity": {"cid": "1234567890"},
                "documentId": "doc",
                "account": "existing",
            }

    @contextmanager
    def session(hub, code, *, resume_marker=None, expected_team=None, **options):
        yield Browser(), SimpleNamespace(group_code=expected_team or "", marker="marker")

    monkeypatch.setattr(ads_browser, "session", session)
    result = ads.resume(member, task.task_id, hub=SimpleNamespace(close=lambda *a, **kw: None))
    assert result["status"] == "verified"
    assert result["version"] == "1.0.1"
    assert journal.flush(member, profile) > 0
    task_run = system.api.get("dashboard/tasks").raise_for_status().json()["items"][0]
    assert task_run["workflow_id"] == "ads-onboarding" and task_run["status"] == "verified"
    assert task_run["version"] == "1.0.1" and task_run["member"] == profile.member
    detail = system.api.get("dashboard/tasks/" + task_run["run_id"]).raise_for_status()
    assert "1234567890" not in detail.text and task.task_id not in detail.text
    reporting.logout(member)
    assert ads_catalog.cached(member)["items"] == []
    assert not ads.history(member)


@pytest.mark.skipif(
    not os.environ.get("AM_TEST_ADS_HUB_ENV"), reason="requires an authorized local Ads test environment"
)
def test_read_only_real_ads_held_environment_and_recheck(system):
    """Only check a unique existing account, no task data or CID in the report."""
    code = os.environ["AM_TEST_ADS_HUB_ENV"]
    assert code.isdecimal()
    publish(system, 0, "1.0.0")
    root = system.data
    reporting.heartbeat(system.profile, 0, data_dir=root)
    hub = Environments(root)
    assert code in hub.api.list_environments()
    assert hub.api.statuses([code])[code].code == "3"
    try:
        with ads_browser.session(hub, code) as (bridge, hold):
            opened = bridge.send("start", mode="check", email="")
            assert opened.get("tab")
            deadline = time.monotonic() + 45
            while True:
                state = bridge.send("page", request={"action": "read", "mode": "check", "params": {}})
                assert state.get("error") not in {"identity-ambiguous", "sign-in"}
                cid = state.get("identity", {}).get("cid")
                if cid:
                    break
                if time.monotonic() >= deadline:
                    pytest.fail("Unable to verify a unique customer in the designated Ads workspace")
                time.sleep(0.45)
            task = parse_request(
                {"task_id": "read-only", "environment": code, "mode": "check", "params": {"cid": cid}}
            )
            record = ads._new(root, system.profile, task)
            record.state.update(marker=hold.marker, tab=opened["tab"])
            record.save("等待原环境查询", "paused")

        result = ads.resume(root, task.task_id, hub=hub)
        print("Read-only result", result["status"], result.get("verification"), result["message"])
        assert result["status"] in {"reviewing", "verified", "completed", "rejected", "supplement"}
        if result["status"] == "reviewing":
            assert hub.api.statuses([code])[code].code == "0"
            repeated = ads.resume(root, task.task_id, hub=Environments(root))
            print("Rechecked after reconnect", repeated["status"])
            assert repeated["status"] in {"reviewing", "verified", "completed", "rejected", "supplement"}
        assert journal.flush(root, system.profile) > 0
        remote = system.api.get("dashboard/tasks").raise_for_status()
        assert code not in remote.text and cid not in remote.text
        assert remote.json()["items"][0]["workflow_id"] == "ads-onboarding"
    finally:
        # This opt-in test owns a temporary extension directory and test profile.
        # Release only the test launch after verifying the retained window.
        held = storage.holds(root).get(code)
        if held and held.state == "OWNED":
            hub.close(code, expected=held)
