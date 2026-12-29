"""End-to-end HTTP checks with isolated credentials, simulated Windows apps and browser work."""

import os
import secrets
import shutil
import socket
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import replace
from multiprocessing import get_context
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import uvicorn
from sqlalchemy.orm import Session

from client import reporting, storage, updater, workflows
from client.tasks import journal, sheets
from client.tasks.dispatcher import Dispatcher
from client.tasks.resources import Sample
from client.updater import state, switch
from contracts.release import artifact_name
from deploy.release import build, initialize
from server.auth import passwords
from server.db import Settings, migrate
from server.main import create_app
from server.models import Member


def memory_vault():
    samples = {}
    return SimpleNamespace(
        get_password=lambda name, key: samples.get((name, key)),
        set_password=lambda name, key, val: samples.update({(name, key): val}),
        delete_password=lambda name, key: samples.pop((name, key), None),
    )


@pytest.fixture
def windows_release(monkeypatch):
    monkeypatch.setattr(reporting, "machine_type", lambda: ("windows", "x64"))


@pytest.fixture
def system(tmp_path, database, monkeypatch):
    # Emulate the installed baseline independently of the source checkout's version.
    monkeypatch.setattr(reporting, "APP_VERSION", "1.0.0")
    monkeypatch.setattr(updater, "APP_VERSION", "1.0.0")
    keys, root, data = tmp_path / "keys", tmp_path / "installation", tmp_path / "profile"
    initialize(keys)
    old = switch.executable(root, "1.0.0")
    old.parent.mkdir(parents=True)
    old.write_bytes(b"initial app")
    state.atomic_json(root / "current.json", {"version": "1.0.0"})
    shutil.copyfile(keys / "root.json", root / "root.json")
    storage.initialize(data)
    vault = memory_vault()
    monkeypatch.setattr(storage.vault, "_backend", lambda: vault)
    monkeypatch.setattr(updater, "_install_root", lambda: root)
    monkeypatch.setattr(updater, "spawn", lambda args: None)
    app = create_app(Settings(database, tmp_path / "api", keys / "root.json"))
    migrate(app.state.engine)
    credentials = {"username": "owner", "password": secrets.token_urlsafe(32)}
    with Session(app.state.engine) as db:
        db.add(
            Member(username="owner", password_hash=passwords.hash(credentials["password"]), role="admin")
        )
        db.commit()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.02)
            assert server.started
            with httpx.Client(base_url=url + "/api/v1/", trust_env=False) as browser:
                user = browser.post("auth/login", json=credentials).raise_for_status().json()
                browser.headers["X-CSRF-Token"] = user["csrf_token"]
                profile = reporting.login(data, url, "测试电脑", **credentials)
                yield SimpleNamespace(
                    keys=keys, root=root, data=data, url=url, api=browser, profile=profile
                )
        finally:
            server.should_exit = True
            worker.join(5)


def publish(system):
    folder = system.keys.parent
    app_dir = folder / "app"
    app_dir.mkdir()
    (app_dir / "AutoMagicApp.exe").write_bytes(b"new app")
    build(system.keys, app_dir, folder, "1.1.0", 1, 90)
    path = folder / artifact_name("1.1.0")
    api = system.api
    draft = (
        api.post(
            "admin/releases",
            files={
                "package": (path.name, path.read_bytes()),
                "metadata": ("meta.json", path.with_suffix(".json").read_bytes()),
            },
            data={"changelog": "升级演练"},
        )
        .raise_for_status()
        .json()
    )
    endpoint = f"admin/releases/{draft['id']}"
    preview = api.post(endpoint + "/preview").raise_for_status().json()
    assert preview["total"] == 1 and preview["offline"] == 0
    api.post(
        endpoint + "/publish",
        json={"preview_revision": preview["preview_revision"]},
        headers={"Idempotency-Key": str(uuid4())},
    ).raise_for_status()


@pytest.mark.parametrize("failure", [None, "self-test", "power-loss"])
def test_delivery(windows_release, system, monkeypatch, failure):
    root, data, profile = system.root, system.data, system.profile

    def device():
        return system.api.get("dashboard/devices").raise_for_status().json()["items"][0]

    assert device()["status"] == "NEVER"
    reporting.heartbeat(profile, 0)
    assert device()["status"] == "ONLINE"
    publish(system)
    token = reporting.credentials(profile)
    args = (data, system.url, system.url, profile.device_id, token, lambda _: None)
    hold = storage.Hold("group", "env", "marker")
    storage.set_hold(data, hold)
    assert updater.check(*args) == "WAIT"
    assert not (data / "updates/switch.json").exists()
    updater.flush(data, system.url, profile.device_id, token)
    row = device()
    assert (row["app_version"], row["target_version"], row["stage"]) == (
        "1.0.0",
        "1.1.0",
        "WAITING_IDLE",
    )
    storage.release(data, hold)
    assert updater.check(*args) == "EXIT"
    with pytest.raises(storage.ClientError), storage.operation(data):
        pytest.fail("switch marker must prevent new holds")

    def trial(program, version):
        assert program.read_bytes() == b"new app" and version == "1.1.0"
        if failure:
            with storage.writing(data) as db:
                db.execute("UPDATE local_profile SET alias='failed migration'")
            if failure == "power-loss":
                raise SystemExit
            raise RuntimeError("startup failed")

    monkeypatch.setattr(switch, "self_test", trial)
    if failure == "power-loss":
        with pytest.raises(SystemExit):
            switch.apply_or_recover(root, data, apply=True)
        switch.apply_or_recover(root, data, apply=False)
    else:
        switch.apply_or_recover(root, data, apply=True)
    assert storage.profile(data) == profile
    version = state.read_json(root / "current.json")["version"]
    assert version == ("1.0.0" if failure else "1.1.0")
    monkeypatch.setattr(reporting, "APP_VERSION", version)
    monkeypatch.setattr(updater, "APP_VERSION", version)
    reporting.heartbeat(profile, updater.revision(data))
    updater.flush(data, system.url, profile.device_id, token)
    assert device()["stage"] == ("ROLLED_BACK" if failure else "SUCCEEDED")
    assert device()["app_version"] == version
    assert updater.check(*args) == "OK"  # quarantine on failure, otherwise up-to-date
    with state.journal(data) as db:
        assert not db.execute("SELECT id FROM events").fetchall()


def test_precommit_failure_only_retries_on_request(windows_release, system, monkeypatch):
    """An interrupted launch or extraction error cannot trigger a restart loop."""
    profile = system.profile
    reporting.heartbeat(profile, 0)
    publish(system)
    args = (
        system.data,
        system.url,
        system.url,
        profile.device_id,
        reporting.credentials(profile),
        lambda _: None,
    )
    assert updater.check(*args) == "EXIT"

    def denied(*_):
        raise PermissionError

    monkeypatch.setattr(switch, "extract", denied)
    switch.apply_or_recover(system.root, system.data, apply=True)
    assert state.read_json(system.root / "current.json")["version"] == "1.0.0"
    assert updater.check(*args) == "OK"
    assert not (system.data / "updates" / "switch.json").exists()
    assert updater.check(*args, manual=True) == "EXIT"


def test_member_relogin_with_same_installation(system):
    api = system.api
    account = {"username": "tester01", "password": secrets.token_urlsafe(24)}
    created = api.post("admin/users", json=account).raise_for_status().json()
    assert created == {"username": account["username"], "role": "member", "enabled": True}
    local = system.data.parent / "another-installation"
    storage.initialize(local)
    app = reporting.login(local, system.url, "Member workstation", **account)
    reporting.heartbeat(app, 0)
    first = reporting.credentials(app)
    # A failed re-authentication must not log the user out.
    with pytest.raises(storage.ClientError, match="密码"):
        reporting.login(local, system.url, app.alias, app.member, "wrong")
    assert reporting.credentials(storage.profile(local)) == first
    signed_out = reporting.logout(local)
    assert signed_out == replace(app, member="", token_ref="")
    with pytest.raises(storage.ClientError):
        reporting.credentials(app)
    with pytest.raises(storage.ClientError):
        reporting._send(
            system.url,
            "heartbeat",
            dict(reporting._identity(app.device_id), last_policy_revision=0),
            first,
        )
    with pytest.raises(storage.ClientError, match="密码"):
        reporting.login(local, system.url, app.alias, "other", "invalid")
    assert storage.profile(local) == signed_out
    again = reporting.login(local, system.url, app.alias, **account)
    assert again.device_id == app.device_id
    assert reporting.credentials(again) != first
    reporting.heartbeat(again, 0)
    rows = api.get("dashboard/devices", params={"q": app.member}).raise_for_status().json()
    assert rows["total"] == 1 and rows["items"][0]["status"] == "ONLINE"
    assert account["password"].encode() not in (local / "client.db").read_bytes()


def login_in_fresh_process(local, account):
    """Only SQLite survives this signed-out restart. The mock vault starts empty."""
    vault = memory_vault()
    storage.vault._backend = lambda: vault
    storage.initialize(local)
    previous = storage.profile(local)
    profile = reporting.login(local, previous.server_url, "工作站 A", **account)
    reporting.heartbeat(profile, 0)
    return previous, profile


def test_logout_switch_member_and_restore_original_identity(system):
    local = system.data.parent / "shared-installation"
    storage.initialize(local)
    account_a = {"username": "member-a", "password": secrets.token_urlsafe(24)}
    account_b = {"username": "member-b", "password": secrets.token_urlsafe(24)}
    for account in (account_a, account_b):
        system.api.post("admin/users", json=account).raise_for_status()

    def visible_devices(account):
        # Separate web sessions verify permissions independently of the admin fixture.
        with httpx.Client(base_url=system.api.base_url, trust_env=False) as browser:
            browser.post("auth/login", json=account).raise_for_status()
            return browser.get("dashboard/devices").raise_for_status().json()["items"]

    def assert_revoked(profile, token):
        with pytest.raises(storage.ClientError):
            reporting.credentials(profile)
        stale = system.api.post(
            "ingest/heartbeat",
            headers={"Authorization": "Bearer " + token},
            json=dict(reporting._identity(profile.device_id), last_policy_revision=0),
        )
        assert stale.status_code == 401

    a = reporting.login(local, system.url, "工作站 A", **account_a)
    reporting.heartbeat(a, 0)
    token_a = reporting.credentials(a)
    with pytest.raises(storage.ClientError):
        reporting.login(local, system.url, "工作站 B", **account_b)
    assert storage.profile(local) == a and reporting.credentials(a) == token_a
    reporting.heartbeat(a, 0)
    original_rows = visible_devices(account_a)
    assert len(original_rows) == 1 and original_rows[0]["device_id"] == a.device_id
    assert visible_devices(account_b) == []

    out_a = reporting.logout(local)
    assert out_a == replace(a, member="", token_ref="")
    assert_revoked(a, token_a)
    with pytest.raises(storage.ClientError, match="密码"):
        reporting.login(local, system.url, "错误别名", account_b["username"], "wrong")
    assert storage.profile(local) == out_a
    offline = visible_devices(account_a)
    assert offline == [{**original_rows[0], "member": None, "status": "OFFLINE"}]
    assert visible_devices(account_b) == []

    # The service never transfers the old UUID, even with valid credentials for B.
    conflict = system.api.post(
        "ingest/login",
        json={**reporting._identity(a.device_id), "alias": "工作站 B", **account_b},
    )
    assert conflict.status_code == 409
    b = reporting.login(local, system.url, "工作站 B", **account_b)
    assert b.device_id != a.device_id and b.member == account_b["username"]
    token_b = reporting.credentials(b)
    assert token_b != token_a
    reporting.heartbeat(b, 0)
    assert visible_devices(account_a) == []
    b_rows = visible_devices(account_b)
    assert len(b_rows) == 1 and b_rows[0]["device_id"] == a.device_id == b.installation_id
    assert b_rows[0]["member"] == b.member and b_rows[0]["alias"] == b.alias
    assert (
        system.api.post(
            "ingest/heartbeat",
            headers={"Authorization": "Bearer " + token_b},
            json=dict(reporting._identity(a.device_id), last_policy_revision=0),
        ).status_code
        == 403
    )

    out_b = reporting.logout(local)
    assert out_b == replace(b, member="", token_ref="")
    assert_revoked(b, token_b)
    # A new Python interpreter cannot use a cached in-memory account-to-ID mapping.
    with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as worker:
        restored, again = worker.submit(login_in_fresh_process, local, account_a).result(timeout=30)
    assert restored == out_b
    assert again.device_id == a.device_id and again.member == a.member
    assert again.token_ref and again.token_ref not in {a.token_ref, b.token_ref}
    assert storage.profile(local) == again
    assert_revoked(a, token_a)
    assert_revoked(b, token_b)
    assert visible_devices(account_b) == []
    final_rows = visible_devices(account_a)
    assert len(final_rows) == 1 and final_rows[0]["device_id"] == a.device_id
    assert final_rows[0]["member"] == a.member and final_rows[0]["alias"] == a.alias
    raw = (local / "client.db").read_bytes()
    for secret in (token_a, token_b, account_a["password"], account_b["password"]):
        assert secret.encode() not in raw


def test_task_delivery_running_lost_ack_and_account_switch(system, monkeypatch):
    api, data = system.api, system.data
    reporting.logout(data)
    alice = {"username": "alice", "password": secrets.token_urlsafe(24)}
    bob = {"username": "bob", "password": secrets.token_urlsafe(24)}
    for account in (alice, bob):
        api.post("admin/users", json=account).raise_for_status()
    owner = reporting.login(data, system.url, "任务电脑", **alice)
    source = data / "batch.csv"
    source.write_text(
        "环境ID,工作流,测试编号,演示名称,演示分组\n"
        "987654321012,登记表预览,AM-1234,本机甲,\n\n"
        "987654321013,分组登记预览,AM-1235,本机乙,对照组\n",
        encoding="utf-8-sig",
    )
    jobs = sheets.load(source)
    hub = SimpleNamespace(data_dir=data)
    monitor = SimpleNamespace(read=lambda **_: Sample(24, 4096, 8192))
    dispatcher = Dispatcher(hub, owner, 1, monitor)
    entered, resume = threading.Event(), threading.Event()
    executed = []

    def simulate(hub, request, progress, *, on_step, before_open):
        executed.append(request.run_id)
        on_step("prepare")
        on_step("authorize")
        assert before_open()
        on_step("open")
        entered.set()
        assert resume.wait(10)
        result = workflows.Result(request.run_id, request.code, request.workflow_id)
        if request.workflow_id == "grouped":
            result.failed_step, result.error_code = "open", "OPEN"
        else:
            for step in ("connect", "execute", "verify", "close"):
                on_step(step)
            result.outcome = "previewed"
            result.fields = {"display_name": request.display_name}
        return result

    monkeypatch.setattr(workflows, "execute", simulate)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(dispatcher.run, jobs)
        try:
            assert entered.wait(5)
            for _ in range(100):
                if dispatcher.runtime().running:
                    break
                time.sleep(0.01)
            reporting.heartbeat(owner, 0, dispatcher.runtime())
            device = api.get("dashboard/devices").raise_for_status().json()["items"][0]
            assert device["activity"] == "RUNNING"
            assert device["runtime"]["running"] == device["runtime"]["queued"] == 1

            # Deliver the real request, then simulate a lost acknowledgement.
            send = reporting._send

            def lose_ack(*args):
                assert send(*args) == {"accepted": 5}
                raise storage.ClientError("连接中断")

            with monkeypatch.context() as patch:
                patch.setattr(reporting, "_send", lose_ack)
                with pytest.raises(storage.ClientError, match="连接中断"):
                    journal.flush(data, owner)
            assert journal.pending(data, owner) == 5
            rows = api.get("dashboard/tasks").raise_for_status().json()["items"]
            assert [(r["row_number"], r["step"]) for r in rows] == [(2, "open"), (4, "queue")]
            assert rows[0]["batch_id"] == rows[1]["batch_id"]
        finally:
            resume.set()
        assert [r.outcome for r in future.result(timeout=5)] == ["previewed", "failed"]

    pending = journal.pending(data, owner)
    reporting.logout(data)
    other = reporting.login(data, system.url, "任务电脑", **bob)
    assert journal.flush(data, other) == 0
    single = sheets.load(source)[0]
    Dispatcher(hub, other, 1, monitor).run([single])
    assert journal.flush(data, other) > 0
    assert journal.pending(data, owner) == pending
    reporting.logout(data)
    restored = reporting.login(data, system.url, "任务电脑", **alice)
    assert journal.flush(data, restored) == pending
    assert journal.pending(data, restored) == 0
    assert executed == [j.request.run_id for j in [*jobs, single]]
    reporting.heartbeat(restored, 0, dispatcher.runtime())
    assert api.get("dashboard/devices").json()["items"][0]["activity"] == "IDLE"

    page = api.get("dashboard/tasks", params={"device_id": restored.installation_id}).json()
    assert page["total"] == 3
    assert sorted(row["member"] for row in page["items"]) == ["alice", "alice", "bob"]
    for job in jobs:
        detail = api.get("dashboard/tasks/" + job.request.run_id).raise_for_status()
        for private in (job.request.code, job.request.business_key, job.request.display_name):
            assert private not in detail.text
        remote = detail.json()
        timeline = journal.timeline(data, job.request.run_id)
        assert all(receipt == "已上报" for _, receipt in timeline)
        assert [e["step"] for e in remote["events"]] == [event.step for event, _ in timeline]
        if job.row_number == 4:
            assert remote["status"] == "failed" and remote["failed_step"] == "open"
        else:
            assert remote["status"] == "previewed"


@pytest.mark.skipif(
    not os.environ.get("AM_TEST_HUB_ENV"), reason="requires an approved idle Hubstudio test environment"
)
def test_desktop_batch_real_hubstudio(system, monkeypatch):
    """Opt in with one test code. Only the two built-in read-only forms may run."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from openpyxl import load_workbook
    from PySide6.QtWidgets import QApplication, QFileDialog

    from client.ui import Window

    code = os.environ["AM_TEST_HUB_ENV"]
    assert code.isascii() and code.isdecimal()
    table = system.data / "test.xlsx"
    sheets.template(table)
    book = load_workbook(table)
    book.active.append([code, "登记表预览", "AM-7301", "预览样例甲"])
    book.active.append([code, "分组登记预览", "AM-7302", "预览样例乙", "体验组"])
    book.save(table)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(table), "Excel"))
    monkeypatch.setattr(updater, "check", lambda *a, **kw: "OK")
    app = QApplication.instance() or QApplication([])
    window = Window(system.data, preview=True)
    steps = []
    window.task_event.connect(lambda e: steps.append((e.row_number, e.step)))

    def until(ready):
        deadline = time.monotonic() + 480
        while True:
            app.processEvents()
            if ready():
                return
            assert time.monotonic() < deadline, steps
            time.sleep(0.02)

    try:
        window.show()
        window.start()
        window.show_page(4)
        window.polling.stop()
        until(lambda: not window._active)
        assert any(row.code == code and row.action == "打开" for row in window._rows)
        batch = window.batch
        batch.load.click()
        until(lambda: not window._active)
        assert len(batch.jobs) == 2 and batch.start.isEnabled()
        ids = [job.request.run_id for job in batch.jobs]
        batch.start.click()
        batch.start.click()
        until(lambda: not window._active and not window.task_timer.isActive())
        assert storage.is_idle(system.data)
        status = window.hub.api.statuses([code])[code]
        assert status.code == "3" and status.pid is None
        assert steps.index((2, "finish")) < steps.index((3, "open"))
        page = system.api.get("dashboard/tasks").raise_for_status().json()
        assert page["total"] == 2
        assert len({item["batch_id"] for item in page["items"]}) == 1
        for run_id in ids:
            detail = system.api.get("dashboard/tasks/" + run_id).raise_for_status()
            assert code not in detail.text and "AM-73" not in detail.text
            task = detail.json()
            assert task["status"] == "previewed" and not task["needs_check"], task["error_code"]
            local = journal.timeline(system.data, run_id)
            assert len(local) >= 9 and all(receipt == "已上报" for _, receipt in local)
            assert [e.step for e, _ in local] == [e["step"] for e in task["events"]]
        assert system.api.get("dashboard/devices").json()["items"][0]["activity"] == "IDLE"
    finally:
        window.shutdown()
        window.close()
