"""The packaged API bridge runs in a disposable profile, with all HTTP(S) fulfilled locally."""

import json
import os
import re
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import pytest
from test_ads import device as device
from test_ads import request
from test_ads_delivery import publish
from test_ads_signup_live import chromium as chromium
from test_ads_signup_live import prepared_tab
from test_delivery import system as system

from client import ads, ads_api, ads_browser, storage
from client.ads_browser import Bridge
from client.tasks import journal

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, Route

pytestmark = pytest.mark.skipif(os.environ.get("AM_TEST_AUTOMA") != "1", reason="needs isolated Chromium")
FIXTURES = Path(__file__).parent / "fixtures"
POLICY = "/aw/policy/account"
USERS = "/aw/accountaccess/users"
CREATE = "/projectcreate"
LIBRARY = "/apis/library/googleads.googleapis.com"
METRICS = "/apis/api/googleads.googleapis.com/metrics"
OVERVIEW = "/google/ads-apis/overview"
PROJECT = "demo-local"


class OfflineBridge:
    def __init__(self, context: "BrowserContext", bridge: Bridge, worker: ThreadPoolExecutor) -> None:
        self.context = context
        self.bridge = bridge
        self.worker = worker
        self.now = 1000.0
        self.project = PROJECT
        self.visited: list[str] = []
        self.unexpected: list[str] = []
        self.api_tabs: list[int | None] = []
        # Overrides the signup fixture. It also disables DNS resolution.
        context.route(re.compile(r"^https?://"), self.serve)
        self.pump = context.new_page()

    def serve(self, route: "Route") -> None:
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        if route.request.resource_type != "document" or route.request.method != "GET":
            route.abort()
            return
        if (url.scheme == "https" and url.netloc == "ads.google.com" and url.path in {POLICY, USERS}
                and query.get("authuser") == ["member@example.test"]):
            html = "ads-api-users.html" if url.path == USERS else "ads-manual-policy.html"
        elif (url.scheme == "https" and url.netloc == "console.cloud.google.com"
              and url.path == CREATE and self.project != PROJECT and "project" not in query):
            html = "ads-api-create.html"
        elif (url.scheme == "https" and url.netloc == "console.cloud.google.com"
              and url.path in {LIBRARY, METRICS, OVERVIEW} and query.get("project") == [self.project]
              and query.get("authuser") == ["member@example.test"]):
            html = "ads-api-cloud.html"
        else:
            self.unexpected.append(url.path)
            route.abort()
            return
        self.visited.append(url.path)
        content = (FIXTURES / html).read_text("utf8").replace(PROJECT, self.project)
        route.fulfill(content_type="text/html", body=content)

    def tick(self, seconds: float) -> None:
        self.now += seconds
        assert self.now < 1400, (self.visited, self.unexpected)
        # Keep Chromium's first navigation schedulable under concurrent CI
        # builds. A 1 s application poll becomes 300 ms of real browser time.
        self.pump.wait_for_timeout(max(1, 300 * seconds))

    def send(self, op: str, **payload: Any) -> dict[str, Any]:
        if op == "api":
            self.api_tabs.append(payload.get("tab"))
        if op == "page":
            assert payload["request"]["action"] == "read"
        # Pump Playwright while the real browser bridge awaits the loopback socket.
        result = self.worker.submit(self.bridge.send, op, **payload)
        while not result.done():
            self.pump.wait_for_timeout(5)
        return result.result()

    def assert_application(self, *prior: str) -> None:
        assert not self.unexpected
        extra = [] if self.project == PROJECT else [CREATE]
        assert list(dict.fromkeys(self.visited)) == [*prior, USERS, *extra, LIBRARY, METRICS, OVERVIEW]
        cloud = next(page for page in self.context.pages if urlsplit(page.url).path == OVERVIEW)
        assert cloud.evaluate("JSON.parse(localStorage.getItem('fixture-clicks'))") == ["enable", "apply"]
        if extra:
            assert cloud.evaluate("JSON.parse(localStorage.getItem('fixture-projects'))") == [self.project]


@pytest.fixture
def local_cloud(chromium: tuple["BrowserContext", Bridge]) -> Iterator[OfflineBridge]:
    with ThreadPoolExecutor(max_workers=1) as worker:
        yield OfflineBridge(*chromium, worker)


def test_packaged_api_application_with_local_cloud(
    local_cloud: OfflineBridge, device: SimpleNamespace,
) -> None:
    task = request("api", ["enable_api", "apply_explorer"], api_project=PROJECT)
    record = ads._new(device.root, device.profile, task)
    stages: list[str] = []
    status, _ = ads_api.ApiFlow(
        record, local_cloud, lambda stage, msg: stages.append(stage), lambda: False,
        clock=lambda: local_cloud.now, sleep=local_cloud.tick,
    ).run()
    assert stages and status == "api_approved"
    local_cloud.assert_application()


def test_verified_ads_tab_resumes_through_client_into_api(
    local_cloud: OfflineBridge, device: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = local_cloud.context.new_page()
    page.goto(f"https://ads.google.com{POLICY}?hl=en&authuser=member%40example.test")
    page.evaluate("verified()")
    tab = local_cloud.context.service_workers[0].evaluate("""async href => {
      for (const tab of await chrome.tabs.query({})) {
        const frames = await chrome.webNavigation.getAllFrames({tabId: tab.id});
        if (frames?.some(f => f.frameId === 0 && f.url === href)) return tab.id;
      }
    }""", page.url)
    assert isinstance(tab, int) and tab > 0
    # This checkpoint predates the operator's completion. Recover the CID from
    # the actual synthetic Ads header, never by injecting it into the API job.
    task = request("resume", ["enable_api", "apply_explorer"], cid="", api_project=PROJECT)
    record = ads._new(device.root, device.profile, task)
    record.state.update(tab=tab, marker="local-original", awaiting_person=True)
    record.save("等待本人验证", "paused")
    closed: list[str] = []
    hold = SimpleNamespace(marker="local-original")
    hub = SimpleNamespace(close=lambda code, expected: closed.append(code))

    @contextmanager
    def session(controller: object, code: str, **options: Any) -> Iterator[tuple[OfflineBridge, SimpleNamespace]]:
        assert controller is hub and code == task.environment
        assert options["resume_marker"] == hold.marker and options["require_existing"]
        yield local_cloud, hold

    monkeypatch.setattr(ads.ads_browser, "session", session)
    monkeypatch.setattr(ads, "Flow", partial(ads.Flow, clock=lambda: local_cloud.now, sleep=local_cloud.tick))
    monkeypatch.setattr(
        ads_api, "ApiFlow", partial(ads_api.ApiFlow, clock=lambda: local_cloud.now, sleep=local_cloud.tick),
    )
    result = ads.resume(device.root, task.task_id, hub=hub)
    assert result["status"] == "api_approved", result["message"]
    assert result["verification"] == "verified" and result["mode"] == "api"
    steps = [event.step for event, _ in journal.timeline(device.root, result["last_run_id"])]
    assert steps.index("ads_verification") < steps.index("ads_review") < steps.index("ads_api")
    assert set(local_cloud.api_tabs) == {tab}
    assert urlsplit(page.url).path == USERS and closed == [task.environment]
    local_cloud.assert_application(POLICY)


def test_explicit_new_project_is_confirmed_before_enabling(
    local_cloud: OfflineBridge, device: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_cloud.project = "gmc-ads-abcdef012345"
    monkeypatch.setattr(ads_api, "secrets", SimpleNamespace(token_hex=lambda _: "abcdef012345"))
    task = request("api", ["create_project", "enable_api", "apply_explorer"], api_project="new")
    record = ads._new(device.root, device.profile, task)
    status, _ = ads_api.ApiFlow(
        record, local_cloud, lambda *_: None, lambda: False,
        clock=lambda: local_cloud.now, sleep=local_cloud.tick,
    ).run()
    assert status == "api_approved"
    local_cloud.assert_application()


def test_desktop_form_continuous_signup_manual_verification_and_explorer_approved(
    system: SimpleNamespace, chromium: tuple["BrowserContext", Bridge], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One task from the real Qt form through signup, human verification and Explorer approval.

    The browser is disposable and all HTTP(S) is fulfilled from tests/fixtures. The only
    identity action is the synthetic operator clicking the local sidebar to show the
    completed fixture; no SSN, ID document, real Google response or production route is used.
    """
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from client.hubstudio.api import Row
    from client.tasks.resources import Sample
    from client.ui import Window

    task_id = "desk-full-flow"
    target = "gmc-ads-abcdef012345"
    publish(system, 0, "1.0.0")
    context, bridge = chromium
    page, tab = prepared_tab(context)

    def cloud_route(route: "Route") -> None:
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        if url.path in {LIBRARY, METRICS, OVERVIEW} and query.get("project") == [target]:
            name = "ads-api-cloud-review.html" if url.path == OVERVIEW else "ads-api-cloud.html"
            body = (FIXTURES / name).read_text("utf8").replace(PROJECT, target)
        elif url.path == CREATE and "project" not in query:
            body = (FIXTURES / "ads-api-create.html").read_text("utf8").replace(PROJECT, target)
        else:
            route.abort()
            return
        route.fulfill(content_type="text/html", body=body)

    context.route("https://console.cloud.google.com/**", cloud_route)
    users_html = (FIXTURES / "ads-api-users.html").read_text("utf8")
    context.route(
        "https://ads.google.com/aw/accountaccess/users*",
        lambda route: route.fulfill(content_type="text/html", body=users_html),
    )
    monkeypatch.setattr(ads_api, "secrets", SimpleNamespace(token_hex=lambda _: "abcdef012345"))
    monkeypatch.setattr(ads_api, "REVIEW_INTERVAL", 0.2)

    class FixtureBrowser:
        def send(self, op: str, **payload: Any) -> dict[str, Any]:
            if op == "start":
                payload["tab"] = tab
            return bridge.send(op, **payload)

    @contextmanager
    def session(hub: object, code: str, resume_marker: object = None, **options: Any) -> Iterator[Any]:
        assert code == "10001"
        yield FixtureBrowser(), SimpleNamespace(marker="isolated")

    monkeypatch.setattr(ads_browser, "session", session)
    app = QApplication.instance() or QApplication([])
    window = Window(system.data)
    closed: list[str] = []
    monkeypatch.setattr(window.hub, "refresh", lambda **kw: [Row("10001", "测试", "已关闭", "", "打开")])
    monkeypatch.setattr(window.hub, "close", lambda code, *a, **kw: (closed.append(code), "closed")[1])
    monkeypatch.setattr(window.monitor, "read", lambda **kw: Sample(5, 4096, 8192))

    def settle() -> None:
        deadline = time.monotonic() + 15
        while window._active:
            app.processEvents()
            page.wait_for_timeout(10)
            assert time.monotonic() < deadline

    try:
        window.show()
        window.show_page(5)
        settle()
        view = window.ads
        assert view.version == "1.0.0" and view.editor.isVisible()
        view.mode.setCurrentIndex(view.mode.findData("create"))
        view.env.setCurrentIndex(view.env.findData("10001"))
        view.task_id.setText(task_id)
        view.email.setText("member@example.test")
        view.website.setText("test.com")
        for key, value in {
            "name": "Sample User", "zip": "90210", "card_number": "0000000000000000",
            "expiry": "12/35", "cvv": "000",
        }.items():
            view.groups["billing"][key].setText(value)
        political = view.groups["identity"]["eu_political"]
        political.setCurrentIndex(political.findData(False))
        view.project.setText("new")
        for key in ("settings", "save_payment", "submit_billing", "terms", "submit_identity",
                    "create_project", "enable_api", "apply_explorer"):
            view.grants[key].setChecked(True)
        assert view.run.isEnabled()

        notices: list[str] = []
        view.progress.connect(notices.append)
        view.run.click()
        simulated_person = False
        terms_confirmed = False
        released_review = False
        live_snapshot: dict[str, Any] = {}
        steps_at_handoff: list[Any] = []
        deadline = time.monotonic() + 120
        while True:
            app.processEvents()
            page.wait_for_timeout(20)
            assert time.monotonic() < deadline, (view.notice.text(), view.records)
            try:
                current = ads._load(system.data, system.profile, task_id)
            except Exception:
                current = None
            if current is not None:
                if current.state.get("awaiting_person") and not simulated_person:
                    steps_at_handoff = page.evaluate("steps.slice()")
                    assert all(key != "proof" for key, _ in steps_at_handoff)
                    assert all(ok for _, ok in steps_at_handoff)
                    page.evaluate("render('verified')")
                    simulated_person = True
                job = current.state.get("api_job") or {}
                if job.get("review") is True and not released_review:
                    overview = next(p for p in context.pages if urlsplit(p.url).path == OVERVIEW)
                    assert "under review" in overview.inner_text("body")
                    # Read-only evidence captured before the terminal record clears its sealed state.
                    live_snapshot = {
                        "cid": current.state.get("cid"),
                        "continuation": current.state.get("api_continuation"),
                        "job": {key: job.get(key) for key in ("project", "enabled", "review", "used")},
                    }
                    overview.evaluate("localStorage.setItem('fixture-approved', '1')")
                    released_review = True
            paused_row = next((row for row in view.records if row["task_id"] == task_id), None)
            if not window._active and paused_row is not None:
                if paused_row["status"] == "paused" and "条款" in paused_row["message"]:
                    # Ads terms are a human boundary: the executor must pause
                    # without ticking the box. Simulate the owner confirming it,
                    # then resume the same task with the desktop continue button.
                    assert not terms_confirmed
                    assert page.evaluate("document.querySelector('input[type=checkbox]').checked") is False
                    assert all(key != "billing" for key, _ in page.evaluate("steps"))
                    page.evaluate("document.querySelector('input[type=checkbox]').click()")
                    assert page.evaluate("document.querySelector('input[type=checkbox]').checked") is True
                    terms_confirmed = True
                    index = next(i for i, row in enumerate(view.records) if row["task_id"] == task_id)
                    view.table.selectRow(index)
                    app.processEvents()
                    assert view.proceed.isEnabled()
                    view.proceed.click()
                    continue
                break

        row = next(row for row in view.records if row["task_id"] == task_id)
        assert row["status"] == "api_approved" and row["mode"] == "api", row["message"]
        assert simulated_person and terms_confirmed and released_review
        assert any("Explorer 正在审核" in line for line in notices)
        assert live_snapshot["cid"] == "1234567890"
        assert live_snapshot["continuation"] is True
        job = live_snapshot["job"]
        assert job["project"] == target and job["enabled"] is True and job["review"] is True
        assert job["used"] == ["create", "enable", "apply"]
        assert steps_at_handoff and all(key != "proof" for key, _ in steps_at_handoff)
        assert all(ok for _, ok in steps_at_handoff)
        cloud = next(p for p in context.pages if urlsplit(p.url).path == OVERVIEW)
        assert cloud.evaluate("JSON.parse(localStorage.getItem('fixture-clicks'))") == ["enable", "apply"]
        assert cloud.evaluate("JSON.parse(localStorage.getItem('fixture-projects'))") == [target]
        steps = [event.step for event, _ in journal.timeline(system.data, row["last_run_id"])]
        assert "ads_target" in steps and "ads_verification" in steps and "ads_api" in steps
        assert steps.index("ads_verification") < steps.index("ads_api")
        uploaded = system.api.get("dashboard/tasks").raise_for_status().json()
        # One task, two execution attempts: the first paused for the owner's
        # terms confirmation, the resumed attempt finished with api_approved.
        assert uploaded["total"] == 2
        assert sorted(item["status"] for item in uploaded["items"]) == ["api_approved", "paused"]
        uploaded_json = json.dumps(uploaded, ensure_ascii=False)
        assert task_id not in uploaded_json and target not in uploaded_json
        assert closed == ["10001"] and not storage.holds(system.data)
    finally:
        window.shutdown()
        window.close()
