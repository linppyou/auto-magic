"""Recovery can replace only a verified pre-submission navigation binding."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from test_ads import TARGET, request
from test_ads import device as device

from client import ads, ads_log, storage
from client.ads_flow import Flow
from client.storage import ClientError
from client.workflows.transport import Unconfirmed

OLD = "--auto-magic-instance=" + "0" * 32
NEW = "--auto-magic-instance=" + "1" * 32
DOCUMENT = "business-document"
PAGE = {"stage": "business", "account": "signup", "documentId": DOCUMENT, "identity": TARGET}
MESSAGE = "原环境已丢失。 导航结果待核对，禁止重复点击。"


def checkpoint(device, **state):
    task = request("create", cid="", website_url="test.com")
    record = ads._new(device.root, device.profile, task, expected_team="original-team")
    record.state.update(marker=OLD, tab=3, cid=TARGET["cid"], pending="nav:intro")
    record.state.update(state)
    record.save(MESSAGE, "unknown")
    return record


@pytest.mark.parametrize(
    "state",
    [
        {"pending": "billing.submit"},
        {"pending": "nav:review"},
        {"used": ["pay"]},
        {"manual_payment": True},
        {"graph_pending": "node"},
        {"cid": ""},
        {"created": True},
    ],
)
def test_recovery_refuses_other_intents_before_connecting(device, state):
    record = checkpoint(device, **state)
    with pytest.raises(ClientError, match="不符合原任务恢复条件"):
        ads.recover_intro(device.root, record.task.task_id, hub=object())
    assert not ads.history(device.root)[0]["can_recover_intro"]


def test_legacy_task_exposes_recovery_without_rewriting_its_record(device):
    record = checkpoint(device)
    with storage.writing(device.root) as db:
        db.execute("UPDATE ads_runs SET snapshot=json_remove(snapshot,'$.can_recover_intro')")
    [row] = ads.history(device.root)
    assert row["can_recover_intro"] and row["updated"] == record.revision
    assert "can_recover_intro" not in ads.public_result(device.root, record.owner, record.task.task_id)


def test_recovery_login_time_is_separate_and_still_requires_matching_identity(device):
    record = checkpoint(device, intro_recovery_marker=NEW)
    calls = []
    now = [0.0]

    def send(op, **data):
        calls.append(op)
        if len(calls) == 1:
            now[0] += 35
            return {"recoveryLoginComplete": True}
        if op == "recover-intro":
            return {"ok": True, "tab": 9, "documentId": DOCUMENT}
        assert data["request"]["mode"] == "check" and data["allow_login"] is False
        return dict(PAGE, identity=dict(TARGET, cid="9876543210"))

    runner = Flow(
        record, SimpleNamespace(send=send), lambda *_: None, lambda: False, clock=lambda: now[0]
    )
    with pytest.raises(Unconfirmed, match="与任务目标不符"):
        runner.recover_intro(NEW)
    assert calls == ["recover-intro", "recover-intro", "page"]
    assert record.state["pending"] == "nav:intro" and record.state["tab"] == 3


def test_recovery_only_requests_saved_route_once_and_preserves_the_pending_intent(device):
    route = {"path": "/aw/signup/aboutyourbusiness", "ocid": "123"}
    record = checkpoint(device, intro_recovery_marker=NEW, intro_route=route)
    restores = []
    now = [0.0]

    def send(op, **data):
        assert op == "recover-intro"
        if "restore" in data:
            restores.append(data["restore"])
        return {"error": "recovery-page-missing"}

    runner = Flow(
        record,
        SimpleNamespace(send=send),
        lambda *_: None,
        lambda: False,
        clock=lambda: now[0],
        sleep=lambda t: now.__setitem__(0, now[0] + t),
    )
    with pytest.raises(Unconfirmed, match="历史记录"):
        runner.recover_intro(NEW)
    assert restores == [route] and record.state["pending"] == "nav:intro"


@pytest.mark.parametrize("problem", ["identity-mismatch", "changed-document", "none"])
def test_recovery_rebinds_only_after_passive_proof_and_never_reclicks_intro(
    device, monkeypatch, problem
):
    record = checkpoint(device)
    calls = []
    stop = False

    def send(op, **data):
        nonlocal stop
        calls.append((op, data))
        if op == "recover-intro":
            assert data == {"target": TARGET}
            if problem == "identity-mismatch":
                return {"error": problem}
            return {"ok": True, "tab": 9, "documentId": DOCUMENT}
        if op == "start":
            assert data == {
                "mode": "create",
                "email": TARGET["email"],
                "tab": 9,
                "requireExisting": True,
            }
            return {"ok": True, "tab": 9}
        assert op == "page"
        assert data["documentId"] == DOCUMENT
        action = data["request"]
        if action["action"] == "read":
            if action["mode"] == "check":
                assert action["probeOnly"] and action["params"] == TARGET
                saved = ads._load(device.root, device.profile, record.task.task_id)
                assert saved.state["marker"] == OLD and saved.state["pending"] == "nav:intro"
                if problem == "changed-document":
                    return dict(PAGE, documentId="replacement")
            return PAGE
        assert action["action"] == "advance" and action["expectedStage"] == "business"
        assert action["params"]["website_url"] == "https://test.com/"
        stop = True  # Pause after the first authorized business write.
        return {"changed": True}

    @contextmanager
    def session(_, code, **options):
        assert code == record.task.environment and options["expected_team"] == "original-team"
        assert options["resume_marker"] is None and not options["require_existing"]
        options["on_bind"](NEW)
        yield SimpleNamespace(send=send), SimpleNamespace(marker=NEW, group_code="original-team")

    monkeypatch.setattr(ads.ads_browser, "session", session)
    result = ads.recover_intro(device.root, record.task.task_id, stop=lambda: stop, hub=object())
    saved = ads._load(device.root, device.profile, record.task.task_id)
    assert saved.task == record.task and saved.graph == record.graph and saved.version == record.version
    assert result["task_id"] == record.task.task_id
    log = ads_log.entries(device.root, result["run_id"], record.owner)
    assert any(row["operation"] == "recover-intro" for row in log)
    if problem == "none":
        assert saved.state["marker"] == NEW and saved.state["tab"] == 9
        assert saved.state["completed_navigation"] == ["nav:intro"]
        assert not saved.state.get("pending") and "intro_recovery_marker" not in saved.state
        assert [op for op, _ in calls] == ["recover-intro", "page", "start", "page", "page"]
    else:
        assert result["status"] == "unknown" and result["can_recover_intro"]
        assert saved.state["pending"] == "nav:intro" and saved.state["marker"] == OLD
        assert saved.state["tab"] == 3 and saved.state["intro_recovery_marker"] == NEW
        assert not any(
            op == "start" or data.get("request", {}).get("action") == "advance" for op, data in calls
        )
