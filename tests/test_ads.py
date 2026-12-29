"""Local contract, state and exactly-once checks for Google Ads tasks."""

import json
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from conftest import mock_environment_pages
from openpyxl import load_workbook

from client import ads, ads_catalog, ads_inputs, storage
from client.ads_flow import Flow, Pause
from client.ads_state import Checkpoint, find
from client.hubstudio import Environments
from client.storage import ClientError, vault
from client.workflows.transport import Unconfirmed
from contracts.ads_catalog import WORKFLOW_ID, graph_digest, normalize_graph

DEFINITION = Path("deploy/automa/extension/ads-onboarding.automa.json")
TARGET = {"cid": "1234567890", "email": "member@example.test"}


def request(mode="resume", actions=(), **extra):
    task = {
        "task_id": "local-01",
        "mode": mode,
        "environment": "10001",
        "params": dict(TARGET, **extra),
        "authorization": {"actions": list(actions)},
    }
    if "pay" in actions:
        task["authorization"].update(amount="2.50", currency="USD")
    return ads_inputs.parse_request(task)


@pytest.fixture
def device(tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    profile = replace(
        storage.profile(tmp_path),
        member="tester",
        token_ref="device-ref",
        server_url="https://example.test",
    )
    storage.save_profile(tmp_path, profile)
    keys = {}

    def write(origin, data):
        key = str(uuid4())
        keys[origin, key] = data
        return key

    def forget(origin, key):
        # Two batch workers can both observe the same pending cleanup.
        keys.pop((origin, key), None)
        return True

    monkeypatch.setattr(vault, "write", write)
    monkeypatch.setattr(vault, "read", lambda origin, key: keys[origin, key])
    monkeypatch.setattr(vault, "forget", forget)
    graph = normalize_graph(json.loads(DEFINITION.read_text()))
    value = {"workflow_id": WORKFLOW_ID, "version": "1.2.3", "digest": graph_digest(graph)}
    catalog = {"revision": 1, "username": "tester", "role": "member", "items": [value]}

    def get(user, path):
        assert user == profile
        return catalog if path == "catalog" else dict(value, graph=graph)

    monkeypatch.setattr(ads_catalog, "_get", get)
    ads_catalog.sync(tmp_path)
    return SimpleNamespace(root=tmp_path, profile=profile, keys=keys, graph=graph, catalog=catalog)


def test_import_consistency_and_no_template_authorization(tmp_path):
    path = tmp_path / "ads.xlsx"
    ads_inputs.write_template(path)
    book = load_workbook(path)
    book.active.append(["local-01", "10001", "首次开户", TARGET["email"], "123-456-7890", "test.com"])
    book.save(path)
    [from_sheet] = ads_inputs.load_tasks(path)
    task = request("create", website_url="https://test.com/")
    assert task == from_sheet
    assert "test.com" not in repr(task) and task.authorization["actions"] == []
    book.active.append(["local-01", "10001", "首次开户", TARGET["email"], "123-456-7890", "test.com"])
    book.save(path)
    with pytest.raises(ClientError, match="重复"):
        ads_inputs.load_tasks(path)
    with pytest.raises(ClientError, match="重复"):
        ads_inputs.parse_json_tasks('{"environment":"1","environment":"2"}')
    with pytest.raises(ClientError, match="仅检查"):
        request("check", actions=["pay"])
    with pytest.raises(ClientError, match="本机选择"):
        request(identity={"front": "/a/file.jpg", "document_type": "passport"})


def test_version_is_pinned_and_members_cannot_launch_drafts(device):
    assert ads_catalog.cached(device.root)["items"][0]["version"] == "1.2.3"
    with pytest.raises(ClientError, match="管理员"):
        ads._new(device.root, device.profile, request(), device.graph)
    record = ads._new(device.root, device.profile, request(), None)
    device.catalog["revision"] = 2
    device.catalog["items"][0]["version"] = "1.3.0"
    ads_catalog.sync(device.root)
    assert ads_catalog.cached(device.root)["items"][0]["version"] == "1.3.0"
    assert ads._load(device.root, device.profile, record.task.task_id).version == "1.2.3"
    with pytest.raises(ClientError, match="已存在"):
        ads._new(device.root, device.profile, request())
    with storage.writing(device.root) as db:
        db.execute("UPDATE ads_versions SET graph='{}' WHERE version='1.2.3'")
    with pytest.raises(ClientError, match="校验"):
        ads._load(device.root, device.profile, record.task.task_id)


def test_temporary_data_sealed_before_pause_and_removed_after_success(device):
    data = request("create", website_url="example.test", billing={"name": "test-private-name"})
    record = ads._new(device.root, device.profile, data)
    record.state["used"] = ["settings"]
    record.save("已暂停", "paused")
    assert len(device.keys) == 1
    with closing(storage._read(device.root)) as db:
        snapshot = "".join(db.iterdump())
        assert all(
            raw not in snapshot for raw in ["test-private-name", "member@example.test", "1234567890"]
        )
    stored = find(device.root, record.owner, data.task_id)
    restored = Checkpoint.restore(device.root, stored)
    assert restored.task == data
    assert restored.state["used"] == ["settings"]
    corrupted = dict(stored, sealed=stored["sealed"][:-1] + bytes([stored["sealed"][-1] ^ 1]))
    with pytest.raises(ClientError, match="校验"):
        Checkpoint.restore(device.root, corrupted)
    restored.save("验证完成", "verified")
    assert not device.keys
    assert find(device.root, record.owner, data.task_id)["sealed"] is None
    with pytest.raises(ClientError):
        ads._load(device.root, device.profile, data.task_id)


class Browser:
    def __init__(self, pages, *, interrupted=False):
        self.pages = iter(pages)
        self.actions = []
        self.reads = []
        self.opens = []
        self.interrupted = interrupted
        self.refreshes = 0

    def send(self, op, **payload):
        if op == "start":
            self.opens.append(payload)
            return {"ok": True, "tab": 3}
        if op == "refresh":
            self.refreshes += 1
            return {"ok": True}
        if op == "policy":
            return {"ok": True}
        assert op == "page"
        params = payload["request"]
        if params["action"] == "read":
            self.reads.append(payload)
            return {"identity": TARGET, "documentId": "doc", "onPolicy": True, **next(self.pages)}
        assert params["mode"] != "check"
        self.actions.append(params)
        if self.interrupted:
            raise Unconfirmed("response lost")
        return {"changed": True}


def flow(device, record, browser):
    now = [1000.0]
    return Flow(
        record,
        browser,
        lambda stage, msg: None,
        lambda: False,
        clock=lambda: now[0],
        sleep=lambda sec: now.__setitem__(0, now[0] + sec),
    )


def editable_record(device, task, *steps):
    nodes = [{"id": "trigger", "label": "trigger", "data": {"type": "manual"}}]
    nodes.extend(
        {"id": f"node-{i}", "label": label, "data": data} for i, (label, data) in enumerate(steps)
    )
    ids = [node["id"] for node in nodes]
    edges = [
        {"source": a, "target": b, "sourceHandle": f"{a}-output-1", "targetHandle": f"{b}-input-1"}
        for a, b in zip(ids, ids[1:])
    ]
    graph = normalize_graph({"schemaVersion": 2, "nodes": nodes[::-1], "edges": edges[::-1]})
    record = Checkpoint(device.root, device.profile.device_id, task, "1.2.4", graph, True)
    record.begin()
    return record


def test_editable_actions_follow_links_and_stop_at_last_step(device):
    first = {"control": "business.website", "label": "Website URL"}
    second = {"control": "business.next", "label": "Continue"}
    record = editable_record(
        device, request(website_url="example.test"), ("ads-action", first), ("ads-action", second)
    )
    business = {"stage": "business"}
    browser = Browser([business, {**business, "needs": "website_url"}, business, business, business])
    assert flow(device, record, browser).run()[0] == "completed"
    assert [action["operation"] for action in browser.actions] == [first, second]
    assert "selectors" not in browser.actions[0]
    assert browser.actions[1]["selectors"] == {"business.website": "Website URL"}
    assert [read["request"].get("probeOnly", False) for read in browser.reads] == [
        True,
        False,
        False,
        True,
        False,
    ]
    assert browser.reads[1]["documentId"] == "doc"
    assert browser.reads[1]["request"]["params"] == TARGET
    assert browser.reads[2]["request"]["params"]["website_url"] == "https://example.test/"
    assert record.state["graph_cursor"] == 2
    assert "graph_pending" not in record.state


def test_editable_builtin_overrides_reach_only_the_matched_scope(device):
    controls = {"business.website": "Website URL"}
    record = editable_record(
        device,
        request(website_url="example.test"),
        ("ads-target", {}),
        ("ads-business", {"actions": controls}),
    )
    business = {"stage": "business"}
    browser = Browser([business, business, {"stage": "settings"}])
    assert flow(device, record, browser).run()[0] == "completed"
    assert [action["selectors"] for action in browser.actions] == [controls]
    assert browser.reads[1]["request"]["selectors"] == controls
    assert browser.reads[2]["request"]["params"] == TARGET


def test_editable_last_billing_step_can_end_at_confirmed_creation_receipt(device):
    record = editable_record(device, request(), ("ads-billing", {}))
    receipt = {"stage": "created", "account": "created"}
    browser = Browser([receipt, receipt])
    assert flow(device, record, browser).run()[0] == "completed"
    assert record.snapshot["account"] == "created"
    assert record.state["created"] and record.state["graph_cursor"] == 1
    assert not browser.actions


def test_editable_reordered_steps_pause_before_any_detail_or_advance(device):
    record = editable_record(device, request(), ("ads-settings", {}), ("ads-business", {}))
    browser = Browser([{"stage": "business"}])
    with pytest.raises(Pause, match="执行顺序"):
        flow(device, record, browser).run()
    assert not browser.actions
    assert [read["request"] for read in browser.reads] == [
        {"action": "read", "mode": "resume", "params": TARGET, "probeOnly": True}
    ]


@pytest.mark.parametrize("stage", ["billing", "payment", "identity"])
def test_editable_omitted_sensitive_scope_never_sends_its_materials(device, stage):
    record = editable_record(
        device,
        request(billing={"name": "private"}, identity={"full_name": "private"}),
        ("ads-target", {}),
        ("ads-review", {}),
    )
    browser = Browser([{"stage": stage}])
    with pytest.raises(Pause, match="执行顺序"):
        flow(device, record, browser).run()
    assert not browser.actions
    assert [read["request"]["params"] for read in browser.reads] == [TARGET]


def test_editable_explicit_fill_recovers_from_readback_without_replay(device):
    operation = {"control": "business.website", "label": "Website URL"}
    business = {"stage": "business"}
    record = editable_record(device, request(website_url="example.test"), ("ads-action", operation))
    browser = Browser([business, business], interrupted=True)
    with pytest.raises(Unconfirmed):
        flow(device, record, browser).run()
    assert len(browser.actions) == 1
    restored = Checkpoint.restore(device.root, find(device.root, record.owner, record.task.task_id))
    assert restored.state["graph_pending"] == "node-0"
    browser = Browser([business, business])
    with pytest.raises(Unconfirmed, match="阻止重复执行"):
        flow(device, restored, browser).run()
    assert not browser.actions
    browser = Browser([business, {**business, "operationDone": True}])
    assert flow(device, restored, browser).run()[0] == "completed"
    assert not browser.actions and "graph_pending" not in restored.state


def test_editable_check_uses_only_read_only_classification(device):
    record = editable_record(
        device,
        request("check"),
        ("ads-action", {"control": "business.website", "label": "Website URL"}),
    )
    browser = Browser([{"stage": "verification", "verification": "required"}])
    assert flow(device, record, browser).run()[0] == "completed"
    assert [read["request"] for read in browser.reads] == [
        {"action": "read", "mode": "check", "params": TARGET, "probeOnly": True}
    ]
    assert not browser.actions


def test_editable_payment_frame_material_is_bound_to_observed_document(device):
    record = editable_record(
        device,
        request(billing={"card_number": "4111111111111111", "expiry": "12/99", "cvv": "123"}),
        ("ads-billing", {}),
    )
    payment = {"stage": "payment", "paymentDocument": "frame"}
    browser = Browser(
        [
            payment,
            {**payment, "needs": "billing"},
            {"stage": "loading", "error": "page-changed"},
            {"stage": "manual"},
        ]
    )
    with pytest.raises(Pause):
        flow(device, record, browser).run()
    assert not browser.actions
    detail = browser.reads[2]
    assert (detail["documentId"], detail["paymentDocument"]) == ("doc", "frame")
    assert detail["request"]["params"]["billing"]["card_number"] == "4111111111111111"
    assert all(
        "billing" not in read["request"]["params"] for read in [*browser.reads[:2], browser.reads[3]]
    )


def test_editable_builtin_payment_still_requires_exact_grant_and_persists_intent(device):
    record = editable_record(
        device, request(actions=["pay"]), ("ads-verification", {}), ("ads-review", {})
    )
    payment = {"stage": "pay", "required": "pay", "actionId": "pay", "amount": "2.51", "currency": "USD"}
    browser = Browser([{"stage": "pay"}, payment])
    with pytest.raises(Pause, match="金额或币种"):
        flow(device, record, browser).run()
    assert not browser.actions
    granted = {**payment, "amount": "2.50"}
    browser = Browser([{"stage": "pay"}, granted], interrupted=True)
    with pytest.raises(Unconfirmed):
        flow(device, record, browser).run()
    assert [action["permit"] for action in browser.actions] == ["pay"]
    restored = Checkpoint.restore(device.root, find(device.root, record.owner, record.task.task_id))
    assert restored.state["pending"] == "pay"
    assert restored.state["used"] == ["pay"]
    receipt = {"stage": "receipt"}
    browser = Browser([receipt, receipt, {"stage": "verified"}])
    assert flow(device, restored, browser).run()[0] == "verified"
    assert all("permit" not in action for action in browser.actions)


@pytest.mark.parametrize(
    "page,actions",
    [
        (
            {"stage": "pay", "required": "pay", "actionId": "pay", "amount": "2.51", "currency": "USD"},
            ["pay"],
        ),
        (
            {"stage": "pay", "required": "pay", "actionId": "pay", "amount": "2.50", "currency": "EUR"},
            ["pay"],
        ),
        ({"stage": "terms", "required": "terms", "actionId": "terms"}, []),
        (
            {"stage": "identity", "required": "submit_identity", "actionId": "unknown"},
            ["submit_identity"],
        ),
        ({"stage": "settings", "identity": dict(TARGET, cid="1111111111")}, ["settings"]),
        (
            {
                "stage": "billing",
                "required": "submit_billing",
                "actionId": "billing.submit",
                "acceptsTerms": True,
            },
            ["submit_billing"],
        ),
    ],
)
def test_no_action_without_exact_authorization(device, page, actions):
    record = ads._new(device.root, device.profile, request(actions=actions))
    browser = Browser([page])
    with pytest.raises(Pause):
        flow(device, record, browser).run()
    assert not browser.actions


def test_payment_intent_survives_disconnect_and_cannot_be_replayed(device):
    record = ads._new(device.root, device.profile, request(actions=["pay"]))
    pay = {"stage": "pay", "required": "pay", "actionId": "pay", "amount": "2.50", "currency": "USD"}
    browser = Browser([pay], interrupted=True)
    with pytest.raises(Unconfirmed):
        flow(device, record, browser).run()
    assert len(browser.actions) == 1
    restored = ads._load(device.root, device.profile, record.task.task_id)
    assert restored.state["pending"] == "pay"
    browser = Browser([pay] * 100)
    with pytest.raises(Unconfirmed):
        flow(device, restored, browser).run()
    assert not browser.actions
    browser = Browser([{"stage": "receipt"}, {"stage": "verified", "verification": "verified"}])
    assert flow(device, restored, browser).run()[0] == "verified"
    assert not any(action.get("permit") for action in browser.actions)


def test_five_minute_deadline_reduces_data_and_allows_only_later_status_read(device):
    record = ads._new(
        device.root, device.profile, request(actions=["terms"], identity={"city": "test city"})
    )
    pending = {"stage": "reviewing", "verification": "reviewing"}
    browser = Browser([pending] * 40)
    status, message = flow(device, record, browser).run()
    assert status == "reviewing"
    assert record.state["review_until"] == 1300
    assert 18 <= browser.refreshes <= 20
    assert not browser.actions
    record.state["query_later"] = True
    record.save(message, status)
    restored = ads._load(device.root, device.profile, record.task.task_id)
    assert restored.task.params == TARGET
    assert restored.task.authorization == {"actions": []}
    browser = Browser([pending, {"stage": "verified"}])
    assert flow(device, restored, browser).run()[0] == "verified"
    assert browser.refreshes == 1
    assert not browser.actions


def test_client_public_entry_uses_read_only_and_sanitized_history(device, monkeypatch):
    browser = Browser(
        [
            {"stage": "workspace", "account": "existing"},
            {"stage": "verification", "verification": "required"},
        ]
    )
    closed = []
    hub = SimpleNamespace(close=lambda code, expected: closed.append(code))

    @contextmanager
    def session(hub, code, *, resume_marker=None, expected_team=None):
        yield browser, SimpleNamespace(group_code=expected_team or "", marker="launch")

    monkeypatch.setattr(ads.ads_browser, "session", session)
    result = ads.execute(device.root, request("check"), hub=hub)
    assert result["status"] == "completed" and result["verification"] == "required"
    assert closed == ["10001"] and not browser.actions
    assert ads.history(device.root)[0]["task_id"] == "local-01"
    with closing(storage._read(device.root)) as db:
        raw = "".join(r["body"] for r in db.execute("SELECT body FROM task_events"))
        assert "ads_target" in raw and "ads_verification" in raw
        assert all(x not in raw for x in ['"10001"', "local-01", TARGET["email"], TARGET["cid"]])


def test_batch_keeps_queued_input_when_reviews_hold_slots(device, monkeypatch):
    from client.storage import Hold

    def run(record, profile, progress, stop, hub):
        storage.set_hold(device.root, Hold("group", record.task.environment, "marker"))
        return record.save("审核中", "reviewing")

    monkeypatch.setattr(ads, "_launch", run)
    first = request("check")
    second = replace(first, task_id="local-02")
    results = ads.run_batch(device.root, [first, second], lambda _: None, lambda: False, limit=1)
    assert [r["status"] for r in results] == ["reviewing", "queued"]
    assert ads._load(device.root, device.profile, second.task_id).task == second
    with pytest.raises(ClientError, match="重复"):
        ads.run_batch(device.root, [first, second], lambda _: None, lambda: False)


def test_form_keeps_selected_team_on_launch_and_resume(device, monkeypatch):
    from test_client_ui import settle

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from client.hubstudio.api import Row
    from client.tasks import journal
    from client.tasks.resources import Sample
    from client.ui import Page, Window

    app = QApplication.instance() or QApplication(["ads-team"])
    window = Window(device.root)
    mock_environment_pages(window, monkeypatch, lambda **_: [])
    monkeypatch.setattr(ads.ads_browser.bundle, "prepare", lambda _: device.root)
    monkeypatch.setattr(window.monitor, "read", lambda **kw: Sample(5, 4096, 8192))
    monkeypatch.setattr(journal, "flush", lambda *_: 0)
    calls = []

    def switched(path, body, **kwargs):
        calls.append(path)
        assert path == "env/list" and body["containerCodes"] == ["10001"]
        return {"list": [{"containerCode": "10001", "groupCode": "other-team"}], "total": 1}

    monkeypatch.setattr(window.hub.api, "_request", switched)
    window.hub.api.groups["10001"] = "other-team"
    try:
        window.show_page(Page.ADS)
        settle(app, window)
        view = window.ads
        row = Row("10001", "搜索结果", "已关闭", "", "打开", team="selected-team")
        assert view.env.select_row(row)
        view.task_id.setText("local-01")
        view.mode.setCurrentIndex(view.mode.findData("check"))
        view.cid.setText(TARGET["cid"])
        assert view.run.isEnabled()
        view.run.click()
        settle(app, window)
        [result] = ads.history(device.root)
        assert result["status"] == "paused" and "团队已切换" in result["message"]
        assert "selected-team" not in str(result)
        assert window.hub.api.groups == {"10001": "other-team"}
        restarted = Environments(device.root)
        monkeypatch.setattr(restarted.api, "_request", switched)
        resumed = ads.resume(device.root, "local-01", hub=restarted)
        assert resumed["status"] == "paused" and "团队已切换" in resumed["message"]
        assert calls == ["env/list", "env/list"] and not storage.holds(device.root)
    finally:
        window.shutdown()
        window.close()


def test_desktop_members_and_admin_see_their_own_controls(device, monkeypatch):
    from test_client_ui import settle

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from client.hubstudio.api import Row
    from client.ui import Window

    app = QApplication.instance() or QApplication(["ads-ui"])
    window = Window(device.root)
    try:
        mock_environment_pages(
            window, monkeypatch, lambda **_: [Row("10001", "测试", "已关闭", "", "打开")]
        )
        window.show()
        window.show_page(5)
        settle(app, window)
        view = window.ads
        assert view.version == "1.2.3"
        assert view.editor.isHidden()
        assert view.mode.currentData() == "create"
        view.env.setCurrentIndex(view.env.findData("10001"))
        view.task_id.setText("local-01")
        view.email.setText(TARGET["email"])
        view.cid.setText(TARGET["cid"])
        view.mode.setCurrentIndex(view.mode.findData("check"))
        assert view._request() == [request("check")]
        device.catalog["role"] = "admin"
        view.sync_button.click()
        settle(app, window)
        assert view.editor.isVisible()
        view.mode.setCurrentIndex(view.mode.findData("create"))
        view.website.setText("test.com")
        view.groups["billing"]["name"].setText("holder")
        assert view.amount.text() == "50" and view.amount.isEnabled()
        [initial] = view._request()
        assert initial.authorization == {
            "actions": list(ads_inputs.ACTIONS),
            "amount": "50.00",
            "currency": "USD",
        }
        assert initial.params["identity"] == {"full_name": "holder"}
        view.toggle_grants.click()
        assert view._request()[0].authorization == {"actions": []}
        assert not view.amount.isEnabled()
        view.toggle_grants.click()
        assert view._request()[0] == initial
        view.toggle_grants.click()
        view.grants["pay"].setChecked(True)
        view.amount.setText("2.50")
        [task] = view._request()
        assert task.params["billing"] == {"name": "holder"}
        assert task.authorization == {"actions": ["pay"], "amount": "2.50", "currency": "USD"}
        view.clear_button.click()
        assert view.amount.text() == "50" and all(item.isChecked() for item in view.grants.values())
        assert not view.groups["billing"]["name"].text()
    finally:
        window.shutdown()
        window.close()


def test_admin_can_debug_by_environment_id_when_list_is_unavailable(device, monkeypatch):
    from test_client_ui import settle

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QInputDialog

    from client.ui import Page, Window

    device.catalog["role"] = "admin"
    ads_catalog.sync(device.root)
    app = QApplication.instance() or QApplication(["ads-editor"])
    window = Window(device.root)
    calls = []
    answers = iter([("10001", False), ("invalid", True), (" 10001 ", True)])

    def unavailable(**_):
        raise ClientError("Hubstudio 请求超时")

    def open_editor(root, environment, *, expected_team, ready, stop):
        calls.append((root, environment, expected_team))

    mock_environment_pages(window, monkeypatch, unavailable)
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: next(answers))
    monkeypatch.setattr(ads, "open_editor", open_editor)
    try:
        window.show()
        window.show_page(Page.ADS)
        settle(app, window)
        view = window.ads
        assert view.editor.isEnabled() and not view.env.currentData()
        assert not view.run.isEnabled()
        view.editor.click()
        assert not calls
        view.editor.click()
        assert not calls and "有效" in view.editor_notice.text()
        view.editor.click()
        settle(app, window)
        assert calls == [(device.root, "10001", "")]
        assert not view.run.isEnabled()
    finally:
        window.shutdown()
        window.close()


@pytest.mark.parametrize("cancel_during", ["permission", "preflight", "launch", "timeout"])
def test_admin_editor_cancel_checks_start_boundary_and_retains_launch_state(
    device, monkeypatch, cancel_during
):
    device.catalog["role"] = "admin"
    cancelled = Event()
    requests = []
    hub = Environments(device.root)
    monkeypatch.setattr(ads, "controller", lambda _: hub)
    monkeypatch.setattr(ads.ads_browser.bundle, "prepare", lambda _: device.root)
    monkeypatch.setattr(
        "client.hubstudio.process_identity", lambda pid, marker: 100.0 if pid == 42 else None
    )

    def sync(_):
        if cancel_during == "permission":
            cancelled.set()
        return device.catalog

    def handle(request):
        end = request.url.path.rsplit("/", 1)[-1]
        requests.append(end)
        if end == "list":
            data = {"list": [{"containerCode": "10001"}], "total": 1}
        elif end == "all-browser-status":
            if cancel_during == "preflight":
                cancelled.set()
            opened = cancel_during == "launch" and "start" in requests
            data = {
                "containers": [
                    {
                        "containerCode": "10001",
                        "status": 0 if opened else 3,
                        "pid": 42 if opened else None,
                    }
                ]
            }
        else:
            assert end == "start"
            cancelled.set()
            if cancel_during == "timeout":
                raise httpx.ReadTimeout("synthetic lost launch response")
            data = {"containerCode": "10001", "debuggingPort": 12345}
        return httpx.Response(200, json={"code": 0, "data": data})

    monkeypatch.setattr(ads_catalog, "sync", sync)
    hub.api._transport = httpx.MockTransport(handle)
    error = "请求超时" if cancel_during == "timeout" else "已取消打开"
    with pytest.raises(ClientError, match=error):
        ads.open_editor(device.root, "10001", stop=cancelled.is_set)
    holds = storage.holds(device.root)
    if cancel_during == "permission":
        assert not requests and not holds
    elif cancel_during == "preflight":
        assert requests == ["list", "all-browser-status"] and not holds
    else:
        assert requests == ["list", "all-browser-status", "start", "all-browser-status"]
        assert holds["10001"].state == ("OWNED" if cancel_during == "launch" else "CHECK")


def test_admin_editor_stop_remains_visible_when_form_scrolls(device, monkeypatch):
    from test_client_ui import settle

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QScrollArea

    from client.hubstudio.api import Row
    from client.ui import Page, Window

    device.catalog["role"] = "admin"
    ads_catalog.sync(device.root)
    app = QApplication.instance() or QApplication(["ads-editor-stop"])
    window = Window(device.root)
    entered = Event()
    release = Event()

    def open_editor(root, environment, *, expected_team, ready, stop):
        ready("正在等待 HubStudio 启动浏览器…")
        entered.set()
        assert release.wait(2)
        assert stop()
        ready("这条已排队的进度不应覆盖停止状态")

    rows = [Row("10001", "测试", "已关闭", "", "打开")]
    mock_environment_pages(window, monkeypatch, lambda **_: rows)
    monkeypatch.setattr(ads, "open_editor", open_editor)
    try:
        window.resize(940, 520)
        window.show()
        window.show_page(Page.ADS)
        settle(app, window)
        view = window.ads
        view.choose_environment("10001")
        view.editor.click()
        assert entered.wait(1)
        app.processEvents()
        assert view.editor_stop.isVisible() and view.editor_stop.isEnabled()
        assert "启动浏览器" in view.editor_notice.text() and "已用时" in view.editor_notice.text()
        assert view.form.isEnabled() and not view.run.isEnabled() and not window.login_button.isEnabled()

        area = window._page_widgets[Page.ADS].findChild(QScrollArea)
        scrollbar = area.verticalScrollBar()
        position = view.editor_stop.mapToGlobal(view.editor_stop.rect().topLeft())
        assert scrollbar.maximum() > 0
        scrollbar.setValue(scrollbar.maximum())
        app.processEvents()
        assert view.editor_stop.mapToGlobal(view.editor_stop.rect().topLeft()) == position
        view.editor_stop.click()
        view.editor_progress.emit("已排队的进度")
        app.processEvents()
        assert not view.editor_stop.isEnabled() and "正在结束" in view.editor_notice.text()
        release.set()
        settle(app, window)
        assert view.editor_stop.isHidden() and "调试已结束" in view.editor_notice.text()
    finally:
        release.set()
        window.shutdown()
        window.close()


def test_ads_form_shared_fields_overrides_and_read_only_mode(device, monkeypatch):
    from test_client_ui import settle

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from client.hubstudio.api import Row
    from client.ui import Page, Window
    from client.ui.ads import Source

    app = QApplication.instance() or QApplication(["ads-form"])
    window = Window(device.root)
    try:
        rows = [Row("10001", "测试", "已关闭", "", "打开")]
        mock_environment_pages(window, monkeypatch, lambda **_: rows)
        window.show()
        window.show_page(Page.ADS)
        settle(app, window)
        view = window.ads
        view.choose_environment("10001")
        view.email.setText(TARGET["email"])
        view.website.setText("example.test")
        billing = view.groups["billing"]
        identity = view.groups["identity"]
        address = {"street": "Example Street", "state": "CA", "city": "Example City", "zip": "90210"}
        billing["name"].setText("Example Person")
        for key, value in address.items():
            billing[key].setText(value)
        billing["advisor_contact"].setCurrentIndex(billing["advisor_contact"].findData(False))
        identity["manages_others"].setCurrentIndex(identity["manages_others"].findData(False))
        assert billing["name"].isVisible() and identity["dob"].isVisible()
        assert not identity["full_name"].isVisible() and not identity["street"].isVisible()
        assert not view.documents.isVisible()
        [shared] = view._request()
        assert shared.params["billing"] == dict(address, name="Example Person", advisor_contact=False)
        assert shared.params["identity"] == dict(
            address, full_name="Example Person", manages_others=False
        )

        view.same_address.click()
        assert identity["street"].isVisible() and not identity["full_name"].isVisible()
        identity["city"].setText("Home City")
        assert view._request()[0].params["identity"] == {
            "full_name": "Example Person",
            "city": "Home City",
            "manages_others": False,
        }
        view.same_name.click()
        identity["full_name"].setText("Different Person")
        view.same_address.click()
        assert view._request()[0].params["identity"] == dict(
            address, full_name="Different Person", manages_others=False
        )
        view.same_name.click()
        billing["name"].setText("Updated Person")
        billing["city"].setText("Updated City")
        [updated] = view._request()
        assert updated.params["identity"]["full_name"] == "Updated Person"
        assert updated.params["identity"]["city"] == "Updated City"
        assert not set(updated.params["billing"]).intersection({"ssn", "full_name", "manages_others"})

        view.grants["pay"].click()
        assert not view.amount.isEnabled()
        view.mode.setCurrentIndex(view.mode.findData("resume"))
        view.sync(rows, True, False)
        assert view._request()[0].authorization == {
            "actions": [key for key in ads_inputs.ACTIONS if key != "pay"]
        }
        view.mode.setCurrentIndex(view.mode.findData("check"))
        assert view.materials.isHidden()
        [readonly] = view._request()
        assert readonly.params == {"email": TARGET["email"], "cid": ""}
        assert readonly.authorization == {"actions": []}

        view.source.setCurrentIndex(Source.JSON)
        view.json.setPlainText(
            json.dumps(
                {
                    "task_id": "paste-1",
                    "environment": "10001",
                    "mode": "resume",
                    "params": {"cid": TARGET["cid"], "billing": {"name": "File Owner"}},
                }
            )
        )
        [imported] = view._request()
        assert imported.authorization == {"actions": []} and imported.params["identity"] == {}
        view.source.setCurrentIndex(Source.FORM)
        view.clear_button.click()
        assert view.mode.currentData() == "create" and view.same_name.isChecked()
        assert view.same_address.isChecked() and not identity["city"].text()
        assert not identity["full_name"].text() and view.amount.isEnabled()
        assert identity["manages_others"].currentData() is None
        view.mode.setCurrentIndex(view.mode.findData("resume"))
        view.cid.setText(TARGET["cid"])
        assert view._request()[0].authorization == {
            "actions": list(ads_inputs.ACTIONS),
            "amount": "50.00",
            "currency": "USD",
        }
        document = identity["document_type"]
        document.setCurrentIndex(document.findData("drivers_license"))
        assert identity["front"].isVisible() and identity["back"].isVisible()
        identity["back"].setProperty("selected", "prior-image")
        document.setCurrentIndex(document.findData("passport"))
        assert identity["front"].isVisible() and not identity["back"].isVisible()
        assert not identity["back"].property("selected")
    finally:
        window.shutdown()
        window.close()


def test_ads_import_and_steps_share_the_current_accounts_history(device, monkeypatch):
    from test_client_ui import settle

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFileDialog

    from client.hubstudio.api import Row
    from client.tasks import journal
    from client.tasks.resources import Sample
    from client.ui import Page, Window
    from client.ui.ads import Source

    @contextmanager
    def session(hub, code, *, resume_marker=None, expected_team=None):
        yield (
            Browser([{"stage": "verified", "verification": "verified"}]),
            SimpleNamespace(group_code=expected_team or "", marker="test"),
        )

    path = device.root / "ads.json"
    tasks = [
        dict(task_id=f"verify-{i}", environment="10001", mode="check", params=TARGET) for i in range(2)
    ]
    path.write_text(json.dumps(tasks))
    other = replace(device.profile, device_id=str(uuid4()))
    hidden = journal.enqueue_ads(device.root, other, "99999", "1.0.0")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), "JSON"))
    monkeypatch.setattr(ads.ads_browser, "session", session)
    monkeypatch.setattr(journal, "flush", lambda *_: 0)
    app = QApplication.instance() or QApplication(["ads-import"])
    window = Window(device.root)
    mock_environment_pages(window, monkeypatch, lambda **_: [Row("10001", "测试", "已关闭", "", "打开")])
    monkeypatch.setattr(window.hub, "close", lambda *args, **kwargs: None)
    monkeypatch.setattr(window.monitor, "read", lambda **kw: Sample(5, 4096, 8192))
    try:
        window.show()
        window.navigation.button(Page.ADS).click()
        settle(app, window)
        view = window.ads
        view.source.setCurrentIndex(Source.FILE)
        view.stats.limit.setValue(3)
        assert journal.get_limit(device.root) == window.limit == 3
        assert not view.run.isEnabled()
        view.select_file.click()
        settle(app, window)
        assert view.preview.rowCount() == 2 and view.run.isEnabled()
        assert view.preview.item(0, 0).text() == "verify-0"
        view.run.click()
        assert view.source.currentIndex() == Source.HISTORY
        assert not view.stats.limit.isEnabled() and not view.run.isVisible()
        settle(app, window)
        assert len(view.records) == 2 and all(row["status"] == "verified" for row in view.records)
        view.table.selectRow(0)
        run_id = view._selected_run()
        owner = device.profile.device_id
        assert view.steps.isEnabled() and journal.timeline(device.root, run_id, ads_owner=owner)
        assert not journal.timeline(device.root, hidden.run_id, ads_owner=owner)
        assert view.batch_selector.count() == 2
        view.batch_selector.setCurrentIndex(1)
        settle(app, window)
        assert view.table.rowCount() == 2
        assert {event.run_id for _, event in view.attempts} == {r["run_id"] for r in view.records}
        assert not view.proceed.isVisible()
        assert not journal.latest(device.root, hidden.batch_id, ads_owner=owner)
        view.source.setCurrentIndex(Source.JSON)
        view.json.setPlainText(path.read_text())
        assert [r.task_id for r in view._request()] == ["verify-0", "verify-1"]
        view.clear_button.click()
        assert not view.json.toPlainText() and not view.imported and not view.preview.rowCount()
    finally:
        window.shutdown()
        window.close()


def test_supplement_never_retargets_or_reissues_authorization(device):
    record = ads._new(device.root, device.profile, request(actions=["pay"]))
    record.state.update(cid=TARGET["cid"], used=["pay"])
    record.save("待补充", "paused")
    replacement = request(actions=["pay", "submit_identity"], identity={"city": "sample"})
    with pytest.raises(ClientError, match="CID"):
        ads._supplement(record, replace(replacement, params=dict(replacement.params, cid="1111111111")))
    ads._supplement(record, replacement)
    restored = ads._load(device.root, device.profile, replacement.task_id)
    assert restored.task.params["identity"]["city"] == "sample"
    assert restored.state["used"] == ["pay"]
    browser = Browser(
        [{"stage": "pay", "amount": "2.50", "currency": "USD", "required": "pay", "actionId": "pay"}]
    )
    with pytest.raises(Unconfirmed):
        flow(device, restored, browser).run()
    assert not browser.actions
    restored.state["pending"] = "identity.address"
    with pytest.raises(ClientError, match="待核对"):
        ads._supplement(restored, replacement)


def test_cleanup_retries_without_keeping_the_payload(device, monkeypatch):
    record = ads._new(device.root, device.profile, request())
    with monkeypatch.context() as context:
        context.setattr(vault, "forget", lambda origin, key: False)
        record.save("已完成", "completed")
        assert find(device.root, record.owner, record.task.task_id)["sealed"] is None
        assert len(device.keys) == 1
    assert ads.history(device.root)[0]["status"] == "completed"
    assert not device.keys


def test_review_ignores_stale_document_after_refresh(device):
    record = ads._new(device.root, device.profile, request())
    pending = {"stage": "reviewing", "verification": "reviewing"}

    class Refreshing(Browser):
        def send(self, op, **kwargs):
            result = super().send(op, **kwargs)
            if op == "refresh":
                result["reload"] = True
            return result

    browser = Refreshing([pending, {"stage": "rejected"}, {"stage": "verified", "documentId": "new"}])
    assert flow(device, record, browser).run()[0] == "verified"
    assert browser.refreshes == 1 and not browser.actions
