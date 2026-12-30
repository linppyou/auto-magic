"""Local-only fixtures for human verification and readback on the original tab."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from test_ads import TARGET, Browser, request
from test_ads import device as device

from client import ads, ads_flow
from client.ads_flow import Flow, Pause
from client.ads_state import find
from client.workflows.transport import Unconfirmed

PERSON = {"stage": "verification", "verification": "required", "manualVerification": True}
FRAME = {**PERSON, "manualFrame": True}
SUCCESS = {"stage": "verified", "verification": "verified"}


class MonitorBrowser(Browser):
    def __init__(self, pages):
        super().__init__(pages)
        self.modes = []

    def send(self, op, **payload):
        assert op in {"start", "page"}
        if op == "page":
            probe = payload["request"]
            assert probe["action"] == "read"
            assert set(probe["params"]) == {"cid", "email"}
            self.modes.append(probe["mode"])
        return super().send(op, **payload)


def watch(record, browser, notices, stop=lambda: False):
    now = [1000.0]
    return Flow(
        record,
        browser,
        lambda step, msg: notices.append((step, msg)),
        stop,
        clock=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
    ).run()


@pytest.mark.parametrize("outcome", ["verified", "rejected", "supplement"])
def test_only_stable_result_on_same_account_and_document_completes(device, outcome):
    task = request(identity={"city": "local test"})
    record = ads._new(device.root, device.profile, task)
    final = {"stage": outcome, "verification": outcome, "documentId": "after"}
    pages = [
        PERSON,
        FRAME,
        {"stage": "unknown"},
        SUCCESS,
        PERSON,
        {"stage": "verified"},
        SUCCESS,
        final,
        final,
    ]
    browser = MonitorBrowser(pages)
    notices = []
    assert watch(record, browser, notices)[0] == outcome
    assert browser.modes == ["resume"] + ["check"] * (len(pages) - 1)
    assert any("侧栏" in text and step == "ads_verification" for step, text in notices)
    assert "awaiting_person" not in record.state
    assert not browser.actions and not browser.refreshes


def test_manual_wait_then_review_stays_read_only(device, monkeypatch):
    record = ads._new(device.root, device.profile, request())
    reviewing = {"stage": "reviewing", "verification": "reviewing"}
    browser = MonitorBrowser([FRAME, reviewing, reviewing, SUCCESS])
    monkeypatch.setattr(Flow, "_refresh", lambda self, page: None)
    assert watch(record, browser, [])[0] == "verified"
    assert record.task.mode == "check"
    assert record.task.authorization["actions"] == []
    assert browser.modes == ["resume", "check", "check", "check"]


@pytest.mark.parametrize(
    "changed",
    [
        {"stage": "accounts"},
        {"stage": "workspace"},
        {"error": "sign-in"},
        {"error": "verification-ambiguous"},
        {**SUCCESS, "identity": {**TARGET, "cid": "1111111111"}},
    ],
)
def test_wrong_or_ambiguous_target_cannot_advance(device, changed):
    record = ads._new(device.root, device.profile, request())
    browser = MonitorBrowser([FRAME, SUCCESS, changed])
    with pytest.raises(Pause):
        watch(record, browser, [])
    assert "awaiting_person" in record.state
    assert record.snapshot.get("verification") != "verified"
    assert not browser.actions


def test_wait_survives_stop_restore_and_requires_same_tab(device):
    record = ads._new(device.root, device.profile, request())
    browser = MonitorBrowser([FRAME])
    notices = []
    with pytest.raises(Pause):
        watch(record, browser, notices, lambda: bool(record.state.get("awaiting_person")))
    restored = ads._load(device.root, device.profile, record.task.task_id)
    assert restored.state["awaiting_person"] and restored.state["tab"] == 3
    original = MonitorBrowser([SUCCESS, SUCCESS])
    assert watch(restored, original, [])[0] == "verified"
    assert original.opens[0]["requireExisting"] and original.opens[0]["tab"] == 3
    assert original.modes == ["check", "check"]


def test_close_only_times_out_without_erasing_intent(device, monkeypatch):
    monkeypatch.setattr(ads_flow, "MANUAL_WAIT_SECONDS", 8)
    record = ads._new(device.root, device.profile, request())
    record.state.update(tab=3, pending="identity.eu", used=["identity.eu"])
    browser = MonitorBrowser([FRAME, {"stage": "unknown"}, {"stage": "verification"}, SUCCESS])
    with pytest.raises(Pause, match="超时"):
        watch(record, browser, [])
    assert record.state["pending"] == "identity.eu"
    assert record.state["awaiting_person"] and not browser.actions


def test_ambiguous_response_does_not_consume_submission(device):
    record = ads._new(device.root, device.profile, request())
    record.state.update(tab=3, pending="billing.submit", used=["billing.submit"])
    browser = MonitorBrowser([FRAME, SUCCESS, SUCCESS] + [SUCCESS] * 85)
    with pytest.raises(Unconfirmed):
        watch(record, browser, [])
    assert record.state["pending"] == "billing.submit" and not browser.actions
    assert record.state["awaiting_person"] and browser.modes == ["resume", "check", "check"]


def test_read_only_resume_reports_sidebar_without_refreshing(device):
    record = ads._new(device.root, device.profile, request("check"))
    record.state["tab"] = 3
    browser = MonitorBrowser([FRAME])
    result, _ = watch(record, browser, [])
    assert result == "completed" and browser.modes == ["check"]
    assert record.snapshot["verification"] == "required"
    assert not record.state.get("awaiting_person") and not browser.actions


def test_pending_verification_does_not_open_replacement_browser(device, monkeypatch):
    task = request()
    record = ads._new(device.root, device.profile, task)
    record.state.update(marker="original", tab=3, awaiting_person=True)
    record.save("waiting", "paused")

    @contextmanager
    def session(hub, code, **options):
        assert options["require_existing"] and options["resume_marker"] == "original"
        yield MonitorBrowser([]), SimpleNamespace(marker="changed", group_code="")

    monkeypatch.setattr(ads.ads_browser, "session", session)
    result = ads.resume(device.root, task.task_id, hub=object())
    assert result["status"] == "unknown"
    assert find(device.root, record.owner, task.task_id)["sealed"]


def test_unrecognized_policy_page_reports_exact_stage_and_times_out(device):
    record = ads._new(device.root, device.profile, request())
    browser = MonitorBrowser([{"stage": "unknown"}] * 110)
    notices = []
    with pytest.raises(Pause, match="验证页"):
        watch(record, browser, notices)
    assert notices[-1][0] == "ads_verification" and "重试" in notices[-1][1]
    assert len(notices) < 10 and not browser.actions
