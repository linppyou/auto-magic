"""Cross-version Ads inputs, explicit grants, review decisions and reporting."""

from contextlib import contextmanager
from dataclasses import asdict, replace
from functools import partial
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from openpyxl import Workbook
from test_ads import TARGET, Browser, flow, request
from test_ads import device as device
from test_ads_api import PROJECT, new
from test_ads_api import Browser as Cloud
from test_ads_api import run as run_cloud

from client import ads, ads_api, ads_inputs, ads_log, ads_state, reporting, storage
from client.ads_flow import Pause
from client.tasks import journal
from client.workflows.transport import Unconfirmed

APPROVED = {"stage": "verified", "verification": "verified"}
REVIEW = {"stage": "reviewing", "verification": "reviewing"}
PAY = {"stage": "pay", "required": "pay", "actionId": "pay", "amount": "2.50", "currency": "USD"}
RECEIPT = {"stage": "receipt", "amount": "2.50", "currency": "USD"}
TERMS = {"stage": "terms", "required": "terms", "actionId": "terms"}


@pytest.mark.parametrize(
    "layout", ads_inputs._LAYOUTS, ids=["2fa", "integrated", "1.0.17", "pr1", "legacy"]
)
def test_excel_layouts_are_named_and_strict(layout, tmp_path):
    file = tmp_path / "tasks.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.append(list(layout.values()))
    values = {
        "task_id": "job",
        "environment": "0042",
        "mode": "接续开户",
        "params.email": "owner@example.test",
        "allow.terms": "是",
        "params.api_project": PROJECT,
        "allow.enable_api": "是",
        "allow.apply_explorer": "否",
    }
    sheet.append([values.get(key) for key in layout])
    book.save(file)
    (task,) = ads_inputs.load_tasks(file)
    has_api = "params.api_project" in layout
    assert task.environment == "0042"
    assert task.params.get("api_project") == (PROJECT if has_api else None)
    assert task.authorization["actions"] == (["terms", "enable_api"] if has_api else ["terms"])
    sheet.cell(2, len(layout) + 1, "是")
    book.save(file)
    with pytest.raises(storage.ClientError):
        ads_inputs.load_tasks(file)


def test_new_environment_and_api_project_use_distinct_inputs():
    raw = asdict(request("api", ["create_project"], api_project="new"))
    raw.update(environment="", new_environment={"proxy": "192.0.2.1:8080"})
    task = ads_inputs.parse_request(raw)
    assert task.params["api_project"] == "new" and task.new_environment["proxy_port"] == 8080
    assert ads_inputs.parse_request(asdict(task)) == task


def test_manual_payment_rejects_wrong_receipt_even_after_restart(device):
    record = ads._new(device.root, device.profile, request())
    browser = Browser([PAY])
    with pytest.raises(Pause, match="未授权"):
        flow(device, record, browser).run()
    assert not browser.actions
    record = ads._load(device.root, device.profile, record.task.task_id)
    for wrong in [{"stage": "receipt"}, {**RECEIPT, "amount": "1.00"}, {**RECEIPT, "currency": "EUR"}]:
        browser = Browser([wrong])
        with pytest.raises(Unconfirmed, match="回执"):
            flow(device, record, browser).run()
        assert record.state["manual_payment"] and not browser.actions
    assert flow(device, record, Browser([RECEIPT, APPROVED])).run()[0] == "verified"
    assert record.state["used"] == ["pay"]


def test_reference_must_match_original_payment(device):
    record = ads._new(device.root, device.profile, request(actions=["pay"]))
    browser = Browser(
        [{**PAY, "paymentReference": "pay-123"}, {**RECEIPT, "paymentReference": "pay-124"}]
    )
    with pytest.raises(Unconfirmed, match="交易"):
        flow(device, record, browser).run()
    assert record.state["pending"] == "pay" and len(browser.actions) == 1
    retry = Browser([{**RECEIPT, "paymentReference": "pay-123"}, APPROVED])
    assert flow(device, record, retry).run()[0] == "verified"
    assert [item["expectedStage"] for item in retry.actions] == ["receipt"]


@pytest.mark.parametrize(
    "step,grant,after", [(TERMS, "terms", {"stage": "created"}), (PAY, "pay", RECEIPT)]
)
def test_fresh_authorization_resumes_original_unspent_action(device, step, grant, after):
    record = ads._new(device.root, device.profile, request())
    skipped = Browser([step])
    with pytest.raises(Pause, match="未授权"):
        flow(device, record, skipped).run()
    assert not skipped.actions and not record.state.get("used")
    record.save("no permission", "paused")
    ads._supplement(record, request(actions=[grant]))
    restored = ads._load(device.root, device.profile, record.task.task_id)
    run = Browser([step, after, APPROVED])
    assert flow(device, restored, run).run()[0] == "verified"
    assert run.opens[0]["requireExisting"] and restored.state["used"] == [grant]
    assert [item["permit"] for item in run.actions if "permit" in item] == [grant]


@pytest.mark.parametrize("disabled", ["library", "metrics"])
def test_api_pending_rechecks_current_service_and_never_reenables(device, disabled):
    cloud = Cloud(library="enabled", overview="pending")
    record = new(device, PROJECT, "apply_explorer", "enable_api")
    assert run_cloud(record, cloud) == "api_pending"
    record.save("waiting", "api_pending")
    cloud.pages.update({disabled: "disabled", "overview": "approved"})
    restored = ads._load(device.root, device.profile, record.task.task_id)
    assert run_cloud(restored, cloud) == "api_disabled" and not cloud.actions


def test_project_id_is_retrievable_only_by_its_local_owner_after_cleanup(device):
    record = new(device, "new", "create_project", "enable_api", "apply_explorer")
    cloud = Cloud()
    result = run_cloud(record, cloud)
    assert result == "api_approved"
    record.save("done", result)
    assert ads_state.created_project(device.root, record.task.task_id) == cloud.project
    assert cloud.project not in str(ads.history(device.root))
    with storage.writing(device.root) as db:
        assert cloud.project not in "".join(db.iterdump())
    storage.save_profile(
        device.root,
        replace(device.profile, device_id=str(uuid4()), member="other"),
        previous=device.profile,
    )
    with pytest.raises(storage.ClientError):
        ads_state.created_project(device.root, record.task.task_id)


class ReviewBridge:
    def __init__(self, pages):
        self.ads = Browser(pages)
        self.cloud = Cloud()

    def send(self, op, **data):
        if op == "api":
            return self.cloud.send(op, **data)
        if op == "start":
            return {"ok": True, "tab": 12}
        return self.ads.send(op, **data)


def test_query_later_cannot_spend_a_saved_api_grant_without_opt_in(device, monkeypatch):
    task = request("resume", ["create_project", "enable_api", "apply_explorer"], api_project="new")
    clock = [1000.0]

    def tick(seconds):
        clock[0] += seconds

    for module, name in [(ads, "Flow"), (ads_api, "ApiFlow")]:
        monkeypatch.setattr(
            module, name, partial(getattr(module, name), clock=lambda: clock[0], sleep=tick)
        )
    bridge = ReviewBridge([REVIEW] * 50)

    @contextmanager
    def session(hub, code, **kw):
        yield bridge, SimpleNamespace(marker="original", group_code="")

    monkeypatch.setattr(ads.ads_browser, "session", session)
    hub = SimpleNamespace(close=lambda *args, **kw: None)
    first = ads.execute(device.root, task, hub=hub)
    assert first["status"] == "reviewing" and first["mode"] == "check"
    assert first["api_planned"] == task.authorization["actions"]
    bridge.ads = Browser([APPROVED] * 4)
    queried = ads.resume(device.root, task.task_id, hub=hub)
    assert queried["status"] == "paused" and queried["verification"] == "verified"
    assert not bridge.cloud.created_tabs and not bridge.cloud.actions
    final = ads.resume(device.root, task.task_id, hub=hub, continue_api=True)
    assert final["status"] == "api_approved"
    assert bridge.cloud.actions == ["prepare", "create", "enable", "apply"]
    assert "api_planned" not in final
    rows = ads_log.entries(device.root, final["run_id"], device.profile.device_id)
    assert [row["operation"] for row in rows if row["outcome"] == "clicked"] == [
        "api.create",
        "api.enable",
        "api.apply",
    ]
    assert bridge.cloud.project not in str([dict(row) for row in rows])


def test_supplement_after_minimized_review_requires_original_account_and_fresh_grants(
    device, monkeypatch
):
    task = request("resume", ["terms"], website_url="shop.example.test")
    record = ads._new(device.root, device.profile, task)
    (attempt,) = ads._register(device.root, device.profile, [record])
    clock = [1000.0]
    monkeypatch.setattr(
        ads,
        "Flow",
        partial(
            ads.Flow, clock=lambda: clock[0], sleep=lambda sec: clock.__setitem__(0, clock[0] + sec)
        ),
    )
    result = ads._run(
        attempt,
        device.profile,
        Browser([REVIEW, {"stage": "supplement", "verification": "supplement"}]),
        lambda msg: None,
        lambda: False,
    )
    assert result["status"] == "supplement" and result["can_supplement"]
    record = ads._load(device.root, device.profile, task.task_id)
    with pytest.raises(storage.ClientError, match="网站"):
        ads._supplement(record, request(website_url="another.example.test"))
    ads._supplement(
        record,
        request(
            actions=["submit_identity"], website_url="shop.example.test", identity={"payer_self": True}
        ),
    )
    assert record.task.mode == "resume" and record.task.authorization["actions"] == ["submit_identity"]
    assert not record.state.get("review_until") and "can_supplement" not in record.snapshot


def test_identity_never_sends_personal_fields_without_a_grant_and_scope(device):
    record = ads._new(
        device.root, device.profile, request(identity={"ssn": "0000", "full_name": "Fake"})
    )
    page = {"stage": "identity", "needs": "identity", "identityScope": "personal"}
    browser = Browser([page])
    with pytest.raises(Pause, match="未授权"):
        flow(device, record, browser).run()
    assert all(r["request"]["params"] == TARGET for r in browser.reads)
    assert not browser.actions
    ads._supplement(
        record, request(actions=["submit_identity"], identity={"ssn": "0000", "full_name": "Fake"})
    )
    props = flow(device, record, browser)
    assert "ssn" not in props._params("identity", {"identityScope": "questions"})["identity"]
    assert "ssn" not in props._params("identity", {"identityScope": "document"})["identity"]
    with pytest.raises(Pause):
        props._params("identity", {"identityScope": "unknown"})


def test_legacy_422_never_blocks_other_runs_or_discards_api_events(device, monkeypatch):
    root, profile = device.root, device.profile
    start = journal.enqueue_ads(root, profile, "10001", "1.2.3")
    last = start
    for _ in range(101):
        last = journal.advance(last, "ads_api", "running")
        journal.save(root, last)
    journal.save(root, journal.advance(last, "finish", "api_approved"))
    other = journal.enqueue_ads(root, profile, "10002", "1.2.3")
    journal.save(root, journal.advance(other, "finish", "verified"))
    accepted = []
    legacy = True

    def post(req):
        import json

        events = json.loads(req.content)["events"]
        if legacy and any(e["step"] == "ads_api" or e["status"].startswith("api_") for e in events):
            return httpx.Response(422)
        accepted.extend(events)
        return httpx.Response(200, json={"accepted": len(events)})

    factory = httpx.Client
    monkeypatch.setattr(reporting, "credentials", lambda _: "local-test")
    monkeypatch.setattr(
        reporting.httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(post), **kw)
    )
    assert journal.flush(root, profile) == 2
    assert {e["run_id"] for e in accepted} == {other.run_id}
    with pytest.raises(reporting.TaskSchemaError):
        journal.flush(root, profile)
    assert journal.pending(root, profile) == 103 and not journal.conflicts(root, profile)
    legacy = False
    assert journal.flush(root, profile) == 100 and journal.flush(root, profile) == 3
    assert not journal.pending(root, profile)
    assert accepted[-1]["status"] == "api_approved"


def test_same_clock_tick_cannot_overwrite_the_latest_payment_checkpoint(device, monkeypatch):
    frozen = "2026-12-30T02:00:00+00:00"
    monkeypatch.setattr(ads_state, "_stamp", lambda: frozen)
    task = request(actions=["pay"])
    record = ads._new(device.root, device.profile, task)
    stale = ads._load(device.root, device.profile, task.task_id)
    browser = Browser([PAY], interrupted=True)
    with pytest.raises(Unconfirmed):
        flow(device, record, browser).run()
    with pytest.raises(storage.ClientError, match="覆盖最新断点"):
        stale.save("outdated", "verified")
    restored = ads._load(device.root, device.profile, task.task_id)
    assert restored.state["pending"] == "pay" and restored.state["used"] == ["pay"]


def test_identity_supplement_keeps_original_tab_requirement(device):
    task = request()
    record = ads._new(device.root, device.profile, task)
    record.state.update(tab=3, marker="fixture", awaiting_person=True)
    record.snapshot["waiting_for_user"] = True
    record.save("waiting", "paused")
    ads._supplement(record, request(actions=["submit_identity"], identity={"full_name": "Sample Name"}))
    loaded = ads._load(device.root, device.profile, task.task_id)
    assert loaded.requires_tab and not loaded.state.get("awaiting_person")

    class WrongTab(Browser):
        def send(self, op, **payload):
            assert op == "start" and payload["requireExisting"]
            return {"ok": True, "tab": 4}

    with pytest.raises(Unconfirmed):
        flow(device, loaded, WrongTab([])).run()
    assert loaded.requires_tab and loaded.state["tab"] == 3


def test_api_read_only_example_is_valid_and_contains_no_materials():
    from pathlib import Path

    (task,) = ads_inputs.load_tasks(Path("client/ads-api-example.json"))
    assert task.mode == "api"
    assert set(task.params) == {"cid", "email", "api_project"} and task.authorization == {"actions": []}


def test_mismatched_payment_is_kept_unknown_until_the_exact_receipt(device, monkeypatch):
    task = request(actions=["pay"])
    observed = Browser([PAY, {**RECEIPT, "amount": "12.00"}])
    closed = []
    hub = SimpleNamespace(close=lambda code, expected: closed.append(code))

    @contextmanager
    def session(hub, code, **kw):
        if kw.get("resume_marker"):
            assert kw.get("require_existing")
        yield observed, SimpleNamespace(marker="original", group_code="")

    monkeypatch.setattr(ads.ads_browser, "session", session)
    first = ads.execute(device.root, task, hub=hub)
    assert first["status"] == "unknown" and "回执" in first["message"] and not closed
    assert len(observed.actions) == 1 and observed.actions[0]["actionId"] == "pay"
    rows = ads_log.entries(device.root, first["run_id"], device.profile.device_id)
    assert not any(row["operation"] == "page.confirm" for row in rows)
    assert rows[-1]["reason"] == "receipt-unconfirmed"
    observed = Browser([RECEIPT, APPROVED])
    second = ads.resume(device.root, task.task_id, hub=hub)
    assert second["status"] == "verified" and closed == [task.environment]
    assert [action["expectedStage"] for action in observed.actions] == ["receipt"]
    rows = ads_log.entries(device.root, second["run_id"], device.profile.device_id)
    assert [row["detail"] for row in rows if row["operation"] == "page.confirm"] == ["pay", "receipt"]
    assert "2.50" not in str([(row["detail"], row["reason"]) for row in rows])
    assert all(
        '"2.50"' not in e.model_dump_json() for e, _ in journal.timeline(device.root, second["run_id"])
    )
