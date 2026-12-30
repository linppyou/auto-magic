"""Offline Ads recovery with synthetic authorizations, processes and browser sockets."""

import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from client import ads_browser, hubstudio, storage
from client.workflows.transport import Unconfirmed

CODE = "800001"
HOLD = storage.Hold("team", CODE, "--auto-magic-instance=fixture", "OWNED", 101, 10.0)
OTHER = storage.Hold("other", "800002", "unrelated", "CHECK")
PORT = 4321


class Local:
    def __init__(self, extension):
        self.grant = {"containerCode": CODE, "containerName": "target", "groupCode": HOLD.group_code}
        self.page = {"list": [self.grant], "total": 1}
        self.status = {"containerCode": CODE, "status": 0, "pid": HOLD.pid}
        self.allow_startup_discovery = False
        self.rows = [self.status]
        self.calls = []
        self.connected = []
        self.argv = [HOLD.marker, f"--load-extension={extension}"]
        self.created = HOLD.created
        self.listener = HOLD.pid
        self.error = None
        self.http_status = 200

    def __call__(self, request):
        endpoint = request.url.path.split("/")[-1]
        self.calls.append(endpoint)
        body = json.loads(request.content)
        if endpoint == "list":
            if self.allow_startup_discovery and body == {"current": 1, "size": 200}:
                self.allow_startup_discovery = False
            else:
                assert body == {"current": 1, "size": 5, "containerCodes": [CODE]}
                if self.calls == ["list"] and self.status["status"] != 3:
                    assert request.extensions["timeout"]["read"] <= 8
            if self.error:
                raise self.error
            data = self.page
        elif endpoint == "all-browser-status":
            assert body == {"containerCodes": [CODE]}
            data = {"containers": self.rows}
        elif endpoint == "start":
            assert body["containerCode"] == CODE
            self.argv = body["args"]
            self.status.update(status=0, pid=HOLD.pid)
            data = {"containerCode": CODE, "debuggingPort": PORT}
        else:
            assert endpoint == "stop" and body == {"containerCode": CODE}
            self.status.update(status=3, pid=None)
            data = {"containerCode": CODE}
        return httpx.Response(self.http_status, json={"code": 0, "data": data})


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    storage.set_hold(tmp_path, HOLD)
    storage.set_hold(tmp_path, OTHER)
    hub = hubstudio.Environments(tmp_path)
    hub.names = {str(i): str(i) for i in range(600)}
    hub.names[OTHER.container_code] = "cached"
    hub.api.groups[OTHER.container_code] = OTHER.group_code
    local = Local(tmp_path.resolve())
    hub.api._transport = httpx.MockTransport(local)
    monkeypatch.setattr(
        hubstudio.api, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: None)
    )
    monkeypatch.setattr(hub, "_load_names", lambda: pytest.fail("full discovery"))
    monkeypatch.setattr(hub, "refresh", lambda **kw: pytest.fail("full refresh"))
    socket = SimpleNamespace(status="listen", laddr=SimpleNamespace(ip="127.0.0.1", port=PORT))

    def process(pid):
        assert pid == HOLD.pid
        return SimpleNamespace(
            cmdline=lambda: local.argv,
            is_running=lambda: True,
            create_time=lambda: local.created,
            net_connections=lambda kind: [socket],
        )

    fake = SimpleNamespace(Process=process, CONN_LISTEN="listen", Error=RuntimeError)
    monkeypatch.setattr(hubstudio, "psutil", fake)
    monkeypatch.setattr(ads_browser, "psutil", fake)
    monkeypatch.setattr(
        hubstudio, "local_listener", lambda port, _: local.listener if port == PORT else None
    )
    monkeypatch.setattr(ads_browser.bundle, "prepare", lambda _: tmp_path)
    monkeypatch.setattr(ads_browser, "_browser_endpoint", lambda port: "fake")
    monkeypatch.setattr(
        ads_browser.Bridge, "_connect", lambda bridge: local.connected.append(bridge.port)
    )
    return hub, local


@pytest.mark.parametrize("changed", [None, "creation", "marker", "pid"])
def test_startup_refresh_without_pid_preserves_only_the_original_process(desktop, changed):
    previous, local = desktop
    hub = hubstudio.Environments(previous.data_dir)
    hub.api._transport = httpx.MockTransport(local)
    local.allow_startup_discovery = True
    local.status["pid"] = None
    if changed == "creation":
        local.created = 20.0
    elif changed == "marker":
        local.argv[0] = "changed"
    elif changed == "pid":
        local.status["pid"] = 222

    [row] = hub.refresh(reload=True)
    assert not row.action and not hub._ports and not local.connected
    assert local.calls == ["list", "all-browser-status"]
    if changed:
        assert storage.holds(hub.data_dir)[CODE].state == "CHECK"
        return

    assert storage.holds(hub.data_dir)[CODE] == HOLD
    assert not hub._ours(HOLD, hubstudio.Status("0"))
    with ads_browser.session(hub, CODE, resume_marker=HOLD.marker, require_existing=True) as (
        bridge,
        hold,
    ):
        assert hold == HOLD
        bridge.guard()
    assert local.connected == [PORT] and local.calls.count("list") == 2
    assert "start" not in local.calls and "stop" not in local.calls


@pytest.mark.parametrize("pid", [HOLD.pid, None])
def test_resume_only_checks_target_and_close_does_not_scan(desktop, pid):
    hub, local = desktop
    local.status["pid"] = pid
    messages = []
    with ads_browser.session(
        hub, CODE, resume_marker=HOLD.marker, require_existing=True, progress=messages.append
    ) as (bridge, owned):
        assert owned == HOLD
        bridge.guard()
    assert local.connected == [PORT]
    assert local.calls.count("list") == 1
    assert all(term in "".join(messages) for term in ("等待", "团队", "进程", "扩展"))
    assert not hub._loaded
    assert hub.names[CODE] == "target" and hub.names[OTHER.container_code] == "cached"
    assert hub.api.groups == {CODE: HOLD.group_code, OTHER.container_code: OTHER.group_code}
    assert storage.holds(hub.data_dir) == {CODE: HOLD, OTHER.container_code: OTHER}
    hub.close(CODE, expected=owned)
    assert local.calls.count("list") == 2
    assert "start" not in local.calls and local.calls.count("stop") == 1
    assert storage.holds(hub.data_dir) == {OTHER.container_code: OTHER}


@pytest.mark.parametrize(
    "case, reason",
    [
        ("empty", "授权"),
        ("other", "唯一"),
        ("duplicate", "唯一"),
        ("ignored-filter", "唯一"),
        ("team", "团队"),
        ("missing-team", "团队"),
        ("status-team", "团队"),
        ("timeout", "超时"),
        ("expired", "登录"),
        ("limited", "限流"),
        ("starting", "等待"),
        ("closing", "等待"),
        ("closed", "已关闭"),
        ("missing", "运行状态"),
        ("ambiguous", "运行状态"),
        ("pid", "进程"),
        ("timestamp", "实例"),
        ("marker", "实例"),
        ("extension", "扩展"),
        ("listener", "连接"),
    ],
)
def test_unconfirmed_never_reopens_releases_or_connects(desktop, case, reason):
    hub, local = desktop
    if case == "empty":
        local.page["list"] = []
    elif case == "other":
        local.grant["containerCode"] = OTHER.container_code
    elif case == "duplicate":
        local.page["list"].append(local.grant)
    elif case == "ignored-filter":
        local.page["total"] = 601
    elif case == "team":
        local.grant["groupCode"] = OTHER.group_code
    elif case == "missing-team":
        del local.grant["groupCode"]
    elif case == "status-team":
        local.status["groupCode"] = OTHER.group_code
    elif case == "timeout":
        local.error = httpx.ReadTimeout("private detail")
    elif case in ("expired", "limited"):
        local.http_status = 403 if case == "expired" else 429
    elif case in ("starting", "closing", "closed"):
        local.status.update(status={"starting": 1, "closing": 2, "closed": 3}[case], pid=None)
    elif case == "missing":
        local.rows.clear()
    elif case == "ambiguous":
        local.rows.append(local.status)
    elif case == "pid":
        local.status["pid"] = 222
    elif case == "timestamp":
        local.created = 20.0
    elif case == "marker":
        local.argv[0] = "other-marker"
    elif case == "extension":
        local.argv.pop()
    elif case == "listener":
        local.listener = 333
    with pytest.raises(Unconfirmed, match=reason) as exc:
        with ads_browser.session(hub, CODE, resume_marker=HOLD.marker, require_existing=True):
            pytest.fail("must not run")
    assert "private detail" not in str(exc.value)
    assert not local.connected and "start" not in local.calls and "stop" not in local.calls
    assert local.calls.count("list") == 1 and not hub._ports
    assert storage.holds(hub.data_dir) == {CODE: HOLD, OTHER.container_code: OTHER}


def test_closed_instance_is_not_automatically_reopened_even_without_pending(desktop):
    hub, local = desktop
    local.status.update(status=3, pid=None)
    with pytest.raises(storage.ClientError, match="已关闭"):
        with ads_browser.session(hub, CODE, resume_marker=HOLD.marker):
            pytest.fail("must not run")
    assert local.calls == ["list", "all-browser-status"]
    assert storage.holds(hub.data_dir)[CODE] == HOLD


def test_ownership_change_during_endpoint_check_is_preserved(desktop, monkeypatch):
    hub, local = desktop
    other = replace(HOLD, marker="different")

    def replace_hold(port):
        with storage.operation(hub.data_dir):
            storage.set_hold(hub.data_dir, other)

    monkeypatch.setattr(ads_browser, "_browser_endpoint", replace_hold)
    with pytest.raises(storage.ClientError, match="变化"):
        with ads_browser.session(hub, CODE, resume_marker=HOLD.marker):
            pytest.fail("must not run")
    assert not local.connected and not hub._ports
    assert storage.holds(hub.data_dir)[CODE] == other


def test_wrong_task_does_not_even_probe_the_browser(desktop):
    hub, local = desktop
    with pytest.raises(storage.ClientError, match="占用"):
        with ads_browser.session(hub, CODE, resume_marker="foreign"):
            pytest.fail("must not run")
    assert not local.calls and not local.connected


def test_missing_hold_requires_no_pending_intent_before_targeted_open(desktop):
    hub, local = desktop
    storage.release(hub.data_dir, HOLD)
    local.status.update(status=3, pid=None)
    with pytest.raises(Unconfirmed, match="丢失"):
        with ads_browser.session(hub, CODE, resume_marker=HOLD.marker, require_existing=True):
            pytest.fail("must not run")
    assert not local.calls
    bound = []
    with ads_browser.session(hub, CODE, resume_marker=HOLD.marker, on_bind=bound.append) as (_, opened):
        assert bound == [opened.marker] and opened.marker != HOLD.marker
    assert local.calls.count("start") == local.calls.count("list") == 1
    assert local.connected == [PORT]
