"""Offline navigation and readback guards ported from AdsExecutorNext 1.4.136."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_ads import Browser, flow, request
from test_ads import device as device

from client import ads, ads_flow
from client.ads_flow import Pause
from client.workflows.transport import Unconfirmed

PAGES = json.loads((Path(__file__).parent / "fixtures" / "ads-recovery-port.json").read_bytes())
VERIFIED = {"stage": "verified", "verification": "verified"}


def test_wait_for_ui_change_instead_of_repeating_navigation(device: SimpleNamespace) -> None:
    record = ads._new(device.root, device.profile, request())
    browser = Browser(PAGES["slow_link"])
    with pytest.raises(Pause, match="未授权"):
        flow(device, record, browser).run()
    assert [a["expectedStage"] for a in browser.actions] == ["link", "link", "goal", "leave"]
    assert [a["expectedNavigationKey"] for a in browser.actions[:2]] == ["products", "linked"]
    assert not record.state.get("pending") and not record.state.get("used")


def test_multi_page_tags_and_manually_verified_readback(device: SimpleNamespace) -> None:
    record = ads._new(device.root, device.profile, request())
    browser = Browser(PAGES["tag"])
    assert flow(device, record, browser).run()[0] == "verified"
    assert [a["expectedStage"] for a in browser.actions] == [
        "created",
        "tag",
        "tag",
        "tag",
        "verification",
    ]
    assert [a["expectedNavigationKey"] for a in browser.actions[1:4]] == ["later", "confirm", "warning"]
    assert record.state["created"] and not record.state.get("pending")
    assert not record.state.get("awaiting_person") and not record.state.get("used")


def test_navigation_backtrack_is_not_replayed(device: SimpleNamespace) -> None:
    record = ads._new(device.root, device.profile, request())
    browser = Browser(PAGES["backtrack"])
    with pytest.raises(Pause, match="退回"):
        flow(device, record, browser).run()
    assert len(browser.actions) == 2


def test_repeated_field_preparation_is_distinct_from_final_next(device: SimpleNamespace) -> None:
    record = ads._new(device.root, device.profile, request())
    browser = Browser([*PAGES["review"], VERIFIED])
    assert flow(device, record, browser).run()[0] == "verified"
    assert len(browser.actions) == 4
    assert [a.get("expectedNavigation") for a in browser.actions] == [None, None, True, None]


def test_readback_survives_disconnect_on_the_original_tab(
    device: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ads_flow, "PAGE_WAIT_SECONDS", 3)
    record = ads._new(device.root, device.profile, request())
    click = {"stage": "intro"}
    browser = Browser([click], interrupted=True)
    with pytest.raises(Unconfirmed):
        flow(device, record, browser).run()
    assert len(browser.actions) == 1
    restored = ads._load(device.root, device.profile, record.task.task_id)
    assert restored.state["pending"] == "nav:intro"
    stale = Browser([click] * 12)
    with pytest.raises(Unconfirmed, match="重复点击"):
        flow(device, restored, stale).run()
    assert stale.opens[0]["requireExisting"] and stale.opens[0]["tab"] == 3
    assert not stale.actions and restored.state.get("pending") == "nav:intro"
    resumed = Browser([{"stage": "loading"}, {"stage": "unknown"}, VERIFIED])
    assert flow(device, restored, resumed).run()[0] == "verified"
    assert not resumed.actions and not restored.state.get("pending")


def test_account_selection_waits_once_for_transition(device: SimpleNamespace) -> None:
    record = ads._new(device.root, device.profile, request())
    browser = Browser(PAGES["account"])
    assert flow(device, record, browser).run()[0] == "verified"
    assert [a["action"] for a in browser.actions] == ["select-account"]


def test_lost_reload_reply_does_not_publish_a_stale_success(device: SimpleNamespace) -> None:
    class LostRefresh(Browser):
        def send(self, op: str, **kwargs: Any) -> dict[str, Any]:
            if op == "refresh":
                raise Unconfirmed("refresh")
            return super().send(op, **kwargs)

    record = ads._new(device.root, device.profile, request("check"))
    record.state["tab"] = 3
    with pytest.raises(Unconfirmed):
        flow(device, record, LostRefresh([VERIFIED])).run()
    assert "verification" not in record.snapshot


@pytest.mark.parametrize("flag", ["required", "needs", "actionId", "manualFrame"])
def test_conflicting_success_and_unfinished_controls_cannot_complete(
    device: SimpleNamespace,
    flag: str,
) -> None:
    record = ads._new(device.root, device.profile, request("check"))
    browser = Browser([{**VERIFIED, flag: True}])
    with pytest.raises(Pause, match="不一致"):
        flow(device, record, browser).run()
    assert not browser.actions and not record.snapshot.get("verification")


@pytest.mark.parametrize(
    "code",
    [
        "signup-security",
        "signup-payment-declined",
        "signup-card-check",
        "signup-login-protection",
        "signup-blocker",
        "signup-form-error",
        "signup-link-ambiguous",
        "signup-review-incomplete",
        "signup-choice-ambiguous",
    ],
)
def test_explicit_errors_stop_before_ordinary_navigation(device: SimpleNamespace, code: str) -> None:
    record = ads._new(device.root, device.profile, request())
    browser = Browser([{"stage": "intro", "error": code}])
    with pytest.raises(Pause) as stopped:
        flow(device, record, browser).run()
    assert str(stopped.value) == ads_flow.ERRORS[code]
    assert not browser.actions and not record.state.get("pending")
