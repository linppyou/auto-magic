"""Local contract, state and exactly-once checks for Google Ads tasks."""

import json
from contextlib import closing, contextmanager, nullcontext
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from openpyxl import load_workbook

from client import ads, ads_catalog, ads_inputs, storage
from client.ads_flow import Flow, Pause
from client.ads_state import Checkpoint, find
from client.storage import ClientError, vault
from client.tasks import journal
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

    monkeypatch.setattr(vault, "write", write)
    monkeypatch.setattr(vault, "read", lambda origin, key: keys[origin, key])
    monkeypatch.setattr(vault, "forget", lambda origin, key: keys.pop((origin, key)))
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
    # Historical semantics: the payment was already dispatched in an older
    # version and its receipt was lost. The current executor must never
    # dispatch a new payment; only a readback receipt may clear the guard.
    record = ads._new(device.root, device.profile, request(actions=["pay"]))
    record.state.update(tab=3, pending="pay", used=["pay"])
    record.save("historical payment pending", "unknown")
    restored = ads._load(device.root, device.profile, record.task.task_id)
    pay = {"stage": "pay", "required": "pay", "actionId": "pay", "amount": "2.50", "currency": "USD"}
    browser = Browser([pay] * 100)
    with pytest.raises(Unconfirmed):
        flow(device, restored, browser).run()
    assert not browser.actions
    assert restored.state["pending"] == "pay" and "pay" in restored.state["used"]
    browser = Browser([{"stage": "receipt"}, {"stage": "verified", "verification": "verified"}])
    assert flow(device, restored, browser).run()[0] == "verified"
    assert not any(action.get("permit") == "pay" for action in browser.actions)
    assert restored.state.get("pending") is None and "pay" in restored.state["used"]


def test_legacy_pay_grant_never_dispatches_new_payment(device):
    record = ads._new(device.root, device.profile, request(actions=["pay"]))
    pay = {"stage": "pay", "required": "pay", "actionId": "pay", "amount": "2.50", "currency": "USD"}
    browser = Browser([pay, {"stage": "manual"}] * 200)
    with pytest.raises(Pause, match="付款必须由本人"):
        flow(device, record, browser).run()
    assert not browser.actions
    assert record.state.get("manual_payment") is True and not record.state.get("pending")
    record.save("payment requires owner", "paused")
    restored = ads._load(device.root, device.profile, record.task.task_id)
    browser = Browser([pay] * 10)
    with pytest.raises(Pause, match="付款必须由本人"):
        flow(device, restored, browser).run()
    assert not browser.actions and restored.state.get("manual_payment") is True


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
    def session(hub, code, resume_marker=None, **options):
        yield browser, SimpleNamespace(marker="launch")

    monkeypatch.setattr(ads.ads_browser, "session", session)
    result = ads.execute(device.root, request("check"), hub=hub)
    assert result["status"] == "completed" and result["verification"] == "required"
    assert closed == ["10001"] and not browser.actions
    assert ads.history(device.root)[0]["task_id"] == "local-01"
    with closing(storage._read(device.root)) as db:
        raw = "".join(r["body"] for r in db.execute("SELECT body FROM task_events"))
        assert "ads_target" in raw and "ads_verification" in raw
        assert all(x not in raw for x in ['"10001"', "local-01", TARGET["email"], TARGET["cid"]])


def test_editor_uses_current_catalog_and_only_executes_explicit_read_only_job(device, monkeypatch):
    device.catalog["role"] = "admin"
    replies = []

    class Draft(Browser):
        sent = False

        def send(self, op, **payload):
            if op == "admin":
                source = payload["source"]
                assert source["version"] == "1.2.3"
                assert set(source) == {"version", "digest", "nodeIds", "intervalSeconds"}
                assert source["digest"] == graph_digest(device.graph)
                return {"editor": 17, "digest": source["digest"]}
            if op == "take":
                if self.sent:
                    return {"closed": True}
                self.sent = True
                task = asdict(request("check"))
                job = {"graph": device.graph, "source": "form", "task": task}
                return {"job": job, "connectionId": "connection"}
            if op == "notify":
                assert payload["connectionId"] == "connection"
                if payload.get("value"):
                    replies.append(payload["value"])
                return {"connected": True}
            return super().send(op, **payload)

    browser = Draft([{"stage": "verified", "verification": "verified"}])

    @contextmanager
    def session(hub, environment):
        with hub.workflow(environment):
            yield browser, SimpleNamespace(marker="local")

    monkeypatch.setattr(ads.ads_browser, "session", session)
    ads.open_editor(device.root, "10001")
    assert replies[-1].get("done") and not browser.actions
    result, = ads.history(device.root)
    assert result["status"] == "verified" and result["version"] == ads.DRAFT_VERSION
    assert len(browser.opens) == 1 and browser.opens[0]["mode"] == "check"


def test_batch_keeps_queued_input_when_reviews_hold_slots(device, monkeypatch):
    from client.storage import Hold

    def run(attempt, profile, progress, stop, hub):
        record = attempt.record
        storage.set_hold(device.root, Hold("group", record.task.environment, "marker"))
        return attempt.finish("reviewing", "审核中")

    monkeypatch.setattr(ads, "_launch", run)
    first = request("check")
    second = replace(first, task_id="local-02")
    results = ads.run_batch(device.root, [first, second], lambda _: None, lambda: False, limit=1)
    assert [r["status"] for r in results] == ["reviewing", "paused"]
    assert results[1]["stage"] == "queue"
    assert ads._load(device.root, device.profile, second.task_id).task == second
    with pytest.raises(ClientError, match="重复"):
        ads.run_batch(device.root, [first, second], lambda _: None, lambda: False)


def test_desktop_members_and_admin_see_their_own_controls(device, monkeypatch):
    from test_client_ui import settle

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from client.hubstudio.api import Row
    from client.ui import Window

    app = QApplication.instance() or QApplication(["ads-ui"])
    window = Window(device.root)
    try:
        monkeypatch.setattr(
            window.hub, "refresh", lambda **_: [Row("10001", "测试", "已关闭", "", "打开")]
        )
        window.show()
        window.show_page(5)
        settle(app, window)
        view = window.ads
        assert view.version == "1.2.3"
        assert view.editor.isHidden()
        view.env.setCurrentIndex(view.env.findData("10001"))
        view.task_id.setText("local-01")
        view.email.setText(TARGET["email"])
        view.cid.setText(TARGET["cid"])
        assert view._request() == [request("check")]
        device.catalog["role"] = "admin"
        view.sync_button.click()
        settle(app, window)
        assert view.editor.isVisible()
        view.mode.setCurrentIndex(view.mode.findData("create"))
        view.website.setText("test.com")
        view.groups["billing"]["name"].setText("holder")
        view.grants["pay"].setChecked(True)
        view.amount.setText("2.50")
        [task] = view._request()
        assert task.params["billing"] == {"name": "holder"}
        assert task.authorization == {"actions": ["pay"], "amount": "2.50", "currency": "USD"}
        view.clear_button.click()
        assert not view.amount.text() and not view.grants["pay"].isChecked()
        assert not view.groups["billing"]["name"].text()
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


def batch_requests() -> list[ads_inputs.AdsRequest]:
    return [replace(request("check"), task_id=f"row-{i}", environment=str(10000 + i)) for i in range(1, 4)]


def test_batch_retains_all_rows_until_explicit_resume(device, monkeypatch):
    rows = batch_requests()
    visits, closed = [], []
    hub = SimpleNamespace(close=lambda code, expected: closed.append(code))
    first = storage.Hold("group", rows[0].environment, "first")

    @contextmanager
    def session(hub, code, *, on_bind, **kwargs):
        visits.append(code)
        if len(visits) == 1:
            assert {r["task_id"] for r in ads.history(device.root)} == {r.task_id for r in rows}
            storage.set_hold(device.root, first)
            on_bind(first.marker)
            yield Browser([{"stage": "manual"}]), first
        else:
            yield Browser([{"stage": "verified"}]), SimpleNamespace(marker="next")

    monkeypatch.setattr(ads.ads_browser, "session", session)
    journal.set_limit(device.root, 1)
    results = ads.run_batch(device.root, rows, lambda _: None, lambda: False, hub=hub, limit=1)
    assert visits == ["10001"] and not closed
    assert [r["task_id"] for r in results] == ["row-1", "row-2", "row-3"]
    assert [r["stage"] for r in results] == ["ads_target", "queue", "queue"]
    assert all(r["status"] == "paused" for r in results)
    assert len(device.keys) == 3
    with closing(storage._read(device.root)) as db:
        tasks = db.execute("SELECT * FROM tasks ORDER BY row_number").fetchall()
        assert len({t["batch_id"] for t in tasks}) == 1
        assert [t["row_number"] for t in tasks] == [1, 2, 3] and all(t["finished"] for t in tasks)
        events = [json.loads(row[0]) for row in db.execute("SELECT body FROM task_events")]
        assert len([e for e in events if e["step"] == "finish" and e["failed_step"] == "queue"]) == 2
        assert not any(s in json.dumps(events) for s in ["row-1", TARGET["email"], TARGET["cid"]])
    with pytest.raises(ClientError, match="并发"):
        ads.resume(device.root, "row-2", hub=hub)
    storage.release(device.root, first)
    resumed = ads.resume(device.root, "row-2", hub=hub)
    assert resumed["status"] == "verified" and resumed["attempt"] == 2
    assert resumed["first_run_id"] == results[1]["last_run_id"] != resumed["last_run_id"]
    assert visits == ["10001", "10002"] and closed == ["10002"]
    assert len(device.keys) == 2
    with pytest.raises(ClientError):
        ads.resume(device.root, "row-2", hub=hub)
    assert find(device.root, device.profile.device_id, "row-3")["stage"] == "queue"


def test_resource_gate_keeps_every_task_without_starting_automa(device, monkeypatch):
    from client.tasks.resources import Sample

    monkeypatch.setattr(ads.ads_browser, "session", lambda *a, **kw: pytest.fail("opened browser"))
    monitor = SimpleNamespace(read=lambda: Sample(99, 4096, 8192))
    stats = []
    results = ads.run_batch(
        device.root, batch_requests(), lambda _: None, lambda: False, monitor=monitor,
        usage=lambda *args: stats.append(args),
    )
    assert stats == [(0, 3, "cpu")]
    assert len(results) == 3 and len(ads.history(device.root)) == 3
    assert all(row["stage"] == "queue" and "CPU" in row["message"] for row in results)


def test_batch_manual_stop_does_not_lose_or_run_rows(device, monkeypatch):
    monkeypatch.setattr(ads.ads_browser, "session", lambda *a, **kw: pytest.fail("browser opened"))
    rows = batch_requests()
    results = ads.run_batch(device.root, rows, lambda _: None, lambda: True, hub=object())
    assert len(results) == 3 and len(device.keys) == 3
    assert all(r["status"] == "paused" and r["stage"] == "queue" for r in results)
    assert all("批次已暂停" in r["message"] for r in results)
    with pytest.raises(ClientError, match="重复"):
        ads.run_batch(device.root, rows, lambda _: None, lambda: False, hub=object())


def test_new_batch_registration_rolls_back_on_partial_insert(device, monkeypatch):
    insert = Checkpoint.insert

    def fail_second(record, db):
        if record.task.task_id == "row-2":
            raise ClientError("mock insert failure")
        insert(record, db)

    monkeypatch.setattr(Checkpoint, "insert", fail_second)
    monkeypatch.setattr(ads.ads_browser, "session", lambda *a, **kw: pytest.fail("browser opened"))
    with pytest.raises(ClientError, match="mock insert failure"):
        ads.run_batch(device.root, batch_requests(), lambda _: None, lambda: False, hub=object())
    assert not device.keys and not ads.history(device.root)
    with closing(storage._read(device.root)) as db:
        for table in ("tasks", "task_events"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_preexisting_hold_and_connection_failure_are_visible(device, monkeypatch):
    rows = batch_requests()
    visits = []
    storage.set_hold(device.root, storage.Hold("g", rows[0].environment, "not-owned"))

    @contextmanager
    def session(hub, code, **kwargs):
        visits.append(code)
        if code == "10002":
            raise ClientError("mock connection unavailable")
        yield Browser([{"stage": "verified"}]), SimpleNamespace(marker="test")

    monkeypatch.setattr(ads.ads_browser, "session", session)
    hub = SimpleNamespace(close=lambda *a, **kw: None)
    results = ads.run_batch(device.root, rows, lambda _: None, lambda: False, hub=hub, limit=2)
    assert visits == ["10002", "10003"]
    assert [r["stage"] for r in results] == ["queue", "prepare", "ads_review"]
    assert [r["status"] for r in results] == ["paused", "paused", "verified"]
    with closing(storage._read(device.root)) as db:
        latest = db.execute("SELECT body FROM task_events WHERE run_id=? ORDER BY sequence DESC",
                            (results[1]["last_run_id"],)).fetchone()
        assert json.loads(latest[0])["error_code"] == "CONNECT"


def test_batch_slots_are_reused_without_overlap_or_result_reordering(device, monkeypatch):
    from threading import Barrier, Lock

    rows = batch_requests()
    rows[2] = replace(rows[2], environment=rows[0].environment)
    rendezvous, guard = Barrier(2), Lock()
    visits, active = [], set()

    @contextmanager
    def session(hub, code, **kwargs):
        with guard:
            assert code not in active
            active.add(code)
            visits.append(code)
            first_round = len(visits) <= 2
        if first_round:
            rendezvous.wait(timeout=10)
        yield Browser([{"stage": "verified"}]), SimpleNamespace(marker="test")
        with guard:
            active.remove(code)

    monkeypatch.setattr(ads.ads_browser, "session", session)
    hub = SimpleNamespace(close=lambda *a, **kw: None)
    results = ads.run_batch(device.root, rows, lambda _: None, lambda: False, hub=hub, limit=2)
    assert sorted(visits) == ["10001", "10001", "10002"] and not active
    assert [r["task_id"] for r in results] == [r.task_id for r in rows]
    assert all(r["status"] == "verified" for r in results)


def test_restart_separates_not_started_from_unconfirmed_without_replaying(device):
    rows = batch_requests()[:2]
    records = [
        Checkpoint(device.root, device.profile.device_id, task, "1.2.3", device.graph, False, stage="queue")
        for task in rows
    ]
    attempts = ads._register(device.root, device.profile, records, new_batch=True)
    attempts[0].report("prepare")
    records[0].state.update(marker="original", tab=3, pending="billing.submit", used=["billing.submit"])
    records[0].save("interrupted")
    journal.recover(device.root)
    journal.recover(device.root)
    first, second = [find(device.root, device.profile.device_id, task.task_id) for task in rows]
    assert first["status"] == "unknown" and second["status"] == "paused"
    assert second["stage"] == "queue"
    assert Checkpoint.restore(device.root, first).state["pending"] == "billing.submit"
    assert Checkpoint.restore(device.root, second).task == rows[1]
    with closing(storage._read(device.root)) as db:
        assert db.execute("SELECT COUNT(*) FROM tasks WHERE finished=1").fetchone()[0] == 2


def test_resume_pending_requires_original_browser_and_tab(device, monkeypatch):
    task = request(actions=["submit_billing"])
    record = ads._new(device.root, device.profile, task)
    record.state.update(marker="original", tab=3, pending="billing.submit", used=["billing.submit"])
    record.save("interrupted", "unknown")
    closed = []
    hub = SimpleNamespace(close=lambda code, expected: closed.append(code))
    browser = Browser([{"stage": "workspace"}, {"stage": "verified"}])
    marker = "other"

    @contextmanager
    def session(hub, code, *, resume_marker, require_existing, **kwargs):
        assert resume_marker == "original" and require_existing
        yield browser, SimpleNamespace(marker=marker)

    monkeypatch.setattr(ads.ads_browser, "session", session)
    assert ads.resume(device.root, task.task_id, hub=hub)["status"] == "unknown"
    assert not browser.opens
    marker = "original"
    sends = []

    def changed_tab(op, **kwargs):
        sends.append(op)
        assert op == "start" and kwargs["tab"] == 3 and kwargs["requireExisting"]
        return {"tab": 99}

    browser.send = changed_tab
    assert ads.resume(device.root, task.task_id, hub=hub)["status"] == "unknown"
    assert sends == ["start"] and not closed
    original = ads._load(device.root, device.profile, task.task_id)
    assert original.state["pending"] == "billing.submit" and original.state["tab"] == 3
    assert original.state["marker"] == "original"
    browser = Browser([{"stage": "workspace"}] * 100)
    with pytest.raises(Unconfirmed):
        flow(device, original, browser).run()
    assert not browser.actions and original.state["pending"] == "billing.submit"
    selection = Browser([{"stage": "accounts"}])
    with pytest.raises(Unconfirmed):
        flow(device, original, selection).run()
    assert not selection.actions and original.state["pending"] == "billing.submit"


@pytest.mark.parametrize("observation", [
    {"error": "field-required"}, {"needs": "billing"}, {"documentId": "new-document"},
])
def test_partial_page_cannot_clear_pending_intent(device, observation):
    record = ads._new(device.root, device.profile, request(actions=["settings"]))
    record.state.update(tab=3, pending="settings", used=["settings"])
    record.save("waiting", "unknown")
    browser = Browser([{"stage": "billing", "needs": "billing"}, {"stage": "billing", **observation}])
    with pytest.raises(Pause):
        flow(device, record, browser).run()
    assert not browser.actions
    assert ads._load(device.root, device.profile, record.task.task_id).state["pending"] == "settings"


def test_session_does_not_open_another_instance_for_unknown_submission(device, monkeypatch):
    hub = SimpleNamespace(data_dir=device.root, workflow=lambda _: nullcontext())
    monkeypatch.setattr(ads.ads_browser.bundle, "prepare", lambda _: device.root)
    with pytest.raises(Unconfirmed):
        with ads.ads_browser.session(hub, "10001", resume_marker="original", require_existing=True):
            pytest.fail("must not open")


def test_marker_is_saved_even_if_bridge_initialization_fails(device, monkeypatch):
    task = request("check")
    hold = storage.Hold("g", task.environment, "original")
    hub = SimpleNamespace(data_dir=device.root, workflow=lambda _: nullcontext())

    def opening(code, *, on_open, **kwargs):
        storage.set_hold(device.root, hold)
        on_open()
        assert ads._load(device.root, device.profile, task.task_id).state["marker"] == "original"
        return hold, 1234

    def broken_bridge(*args):
        raise ClientError("mock unavailable")

    hub._open = opening
    monkeypatch.setattr(ads.ads_browser.bundle, "prepare", lambda _: device.root)
    monkeypatch.setattr(ads.ads_browser, "Bridge", broken_bridge)
    result = ads.execute(device.root, task, hub=hub)
    assert result["status"] == "paused"
    assert ads._load(device.root, device.profile, task.task_id).state["marker"] == hold.marker


def test_review_checkpoint_updates_public_mode_and_conflicts_never_pass(device):
    record = ads._new(device.root, device.profile, request())
    browser = Browser([{"stage": "verified", "verification": "required"}])
    with pytest.raises(Pause):
        flow(device, record, browser).run()
    assert not browser.actions
    assert flow(device, record, Browser([{"stage": "reviewing"}] * 40)).run()[0] == "reviewing"
    record.save("review", "reviewing")
    assert ads.history(device.root)[0]["mode"] == "check"
    assert ads._load(device.root, device.profile, record.task.task_id).task.mode == "check"


def test_stop_while_reading_prevents_next_action(device):
    record = ads._new(device.root, device.profile, request(actions=["settings"]))
    paused = False

    class StoppingBrowser(Browser):
        def send(self, op, **payload):
            nonlocal paused
            if op == "page":
                paused = True
            return super().send(op, **payload)

    browser = StoppingBrowser([{"stage": "settings", "required": "settings", "actionId": "settings"}])
    engine = Flow(record, browser, lambda *args: None, lambda: paused)
    with pytest.raises(Pause):
        engine.run()
    assert not browser.actions and "pending" not in record.state


def test_unresolved_row_is_not_hidden_by_newer_history(device):
    record = ads._new(device.root, device.profile, request("check"))
    record.save("等待复核", "unknown")
    with storage.writing(device.root) as db:
        db.executemany(
            """INSERT INTO ads_runs(owner,task_id,environment,mode,version,digest,status,message,updated)
               VALUES (?,?,'1','check','1.2.3','test','completed','done','2099-01-01T00:00:00+00:00')""",
            [(record.owner, f"done-{i}") for i in range(1000)],
        )
    history = ads.history(device.root)
    assert len(history) == 1001 and history[-1]["task_id"] == record.task.task_id


def test_transaction_rollback_preserves_unconfirmed_checkpoint(device, monkeypatch):
    record = ads._new(device.root, device.profile, request("check"))
    attempt, = ads._register(device.root, device.profile, [record])
    record.save("待核对", "unknown")

    def no_outbox(*args, **kwargs):
        raise ClientError("fixture outbox conflict")

    monkeypatch.setattr(journal, "save", no_outbox)
    with pytest.raises(ClientError, match="outbox conflict"):
        attempt.finish("verified", "verified")
    row = find(device.root, record.owner, record.task.task_id)
    assert row["status"] == "unknown"
    assert Checkpoint.restore(device.root, row).task == record.task
    assert len(device.keys) == 1


def test_broken_browser_isolated_without_replaying_or_leaking_page_data(device, monkeypatch, caplog):
    rows = batch_requests()
    seen = []

    @contextmanager
    def session(hub, code, **kwargs):
        seen.append(code)
        if code == rows[0].environment:
            raise RuntimeError("sensitive page contents")
        yield Browser([{"stage": "verified"}]), SimpleNamespace(marker="test")

    monkeypatch.setattr(ads.ads_browser, "session", session)
    hub = SimpleNamespace(close=lambda *a, **kw: None)
    results = ads.run_batch(device.root, rows, lambda _: None, lambda: False, hub=hub, limit=1)
    assert seen == [task.environment for task in rows]
    assert [row["status"] for row in results] == ["unknown", "verified", "verified"]
    assert "sensitive page contents" not in caplog.text + json.dumps(results)
    assert len(device.keys) == 1


def test_ads_terms_always_require_person_and_continue_after_confirmation(device):
    record = ads._new(device.root, device.profile, request(actions=["terms"]))
    browser = Browser([{"stage": "terms", "required": "terms", "actionId": "terms"}])
    with pytest.raises(Pause, match="条款"):
        flow(device, record, browser).run()
    assert not browser.actions
    # The owner confirms the terms in the browser. The same task resumes and
    # continues without ever dispatching a terms checkbox click.
    browser = Browser([{"stage": "created"}, {"stage": "verified", "verification": "verified"}])
    status, _ = flow(device, record, browser).run()
    assert status == "verified"
    assert not any(action.get("actionId") == "terms" for action in browser.actions)


def test_nonprogressing_accepted_click_is_bounded_by_observed_page(device):
    record = ads._new(device.root, device.profile, request())
    browser = Browser([{"stage": "business", "documentId": "doc"}] * 250)
    with pytest.raises((Pause, Unconfirmed)):
        flow(device, record, browser).run()
    assert len(browser.actions) <= 50


def test_pending_receipt_deadline_ignores_document_refresh(device):
    record = ads._new(device.root, device.profile, request())
    record.state.update(tab=3, pending="payment.card", used=["payment.card"])
    record.save("Mock lost reply", "unknown")
    browser = Browser([{"stage": "payment", "documentId": str(i)} for i in range(180)])
    with pytest.raises((Pause, Unconfirmed)):
        flow(device, record, browser).run()
    assert not browser.actions
    assert record.state["pending"] == "payment.card"


def test_terms_resume_requires_original_tab(device):
    original = Browser([{"stage": "terms", "manualTerms": True}])
    record = ads._new(device.root, device.profile, request(actions=["terms"]))
    with pytest.raises(Pause, match="条款"):
        flow(device, record, original).run()
    assert record.state["tab"] == 3 and record.state.get("manual_terms") is True
    assert not original.actions
    record.save("Simulated manual handoff", "paused")
    restored = ads._load(device.root, device.profile, record.task.task_id)

    class ReplacedTab(Browser):
        def send(self, op, **data):
            if op == "start":
                self.opens.append(data)
                return {"ok": True, "tab": 4}
            return super().send(op, **data)

    other = ReplacedTab([{"stage": "verified", "verification": "verified"}])
    with pytest.raises((Pause, Unconfirmed)):
        flow(device, restored, other).run()
    assert restored.state["tab"] == 3 and not other.actions


@pytest.mark.parametrize("back_to", ["business", "accounts"])
def test_terms_back_navigation_keeps_human_gate(device, back_to):
    record = ads._new(device.root, device.profile, request(actions=["terms"]))
    original = Browser([{"stage": "terms", "manualTerms": True, "onPolicy": False}])
    with pytest.raises(Pause, match="条款"):
        flow(device, record, original).run()
    record.save("waiting for confirmation", "paused")
    restored = ads._load(device.root, device.profile, record.task.task_id)
    second = Browser([{"stage": back_to, "onPolicy": False}] * 100)
    with pytest.raises((Pause, Unconfirmed)):
        flow(device, restored, second).run()
    assert not second.actions and restored.state.get("manual_terms")


def test_workspace_notifications_do_not_extend_wait(device):
    record = ads._new(device.root, device.profile, request())
    pages = [
        {"stage": "workspace", "onPolicy": False, "progressKey": "11aabbcc"},
        {"stage": "workspace", "onPolicy": False, "progressKey": "22aabbcc"},
    ] * 130
    browser = Browser(pages)
    run = flow(device, record, browser)
    start = run.clock()
    with pytest.raises((Pause, Unconfirmed)):
        run.run()
    assert not browser.actions
    assert run.clock() - start <= 47


def test_two_state_progress_cycle_is_bounded(device):
    record = ads._new(device.root, device.profile, request(website_url="example.test"))
    pages = [
        {"stage": "business", "onPolicy": False, "progressKey": ("11aabbcc" if i % 2 else "22aabbcc")}
        for i in range(260)
    ]
    browser = Browser(pages)
    with pytest.raises((Pause, Unconfirmed)):
        flow(device, record, browser).run()
    assert len(browser.actions) <= 50


def test_pending_receipt_deadline_covers_loading(device):
    from client.ads_flow import RECEIPT_WAIT_SECONDS
    record = ads._new(device.root, device.profile, request())
    record.state.update(tab=3, pending="payment.card", used=["payment.card"])
    record.save("Mock lost reply", "unknown")
    pages = [{"stage": "payment"}] * 60 + [{"stage": "billing"}] + [{"stage": "loading"}] * 200
    browser = Browser(pages)
    run = flow(device, record, browser)
    start = run.clock()
    with pytest.raises((Pause, Unconfirmed)):
        run.run()
    assert not browser.actions and record.state.get("pending") == "payment.card"
    assert run.clock() - start <= RECEIPT_WAIT_SECONDS + 1
