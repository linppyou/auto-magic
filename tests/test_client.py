"""Offline contract tests. Neither Hubstudio nor the user's credential vault is touched."""

import json
import subprocess
import sys
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from filelock import FileLock

from client import hubstudio, reporting, storage
from client.hubstudio import Environments
from client.hubstudio.api import HubError, RateLimited
from client.storage import ClientError, HubSettings, vault


@pytest.fixture
def data(tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    values = {}
    keychain = SimpleNamespace(
        get_password=lambda origin, ref: values.get((origin, ref)),
        set_password=lambda origin, ref, token: values.update({(origin, ref): token}),
        delete_password=lambda origin, ref: values.pop((origin, ref)),
    )
    monkeypatch.setattr(vault, "_backend", lambda: keychain)
    return tmp_path


class FakeHub:
    def __init__(self):
        self.state = 3
        self.pid = None
        self.calls = []
        self.hook = None
        self.marker = None
        self.pages = [
            [
                {
                    "containerCode": 23,
                    "containerName": "可用环境",
                    "accounts": ["ignored"],
                    "proxyPassword": "excluded",
                }
            ],
        ]

    def __call__(self, request: httpx.Request):
        payload = json.loads(request.content)
        assert request.url.host == "127.0.0.1"
        assert request.method == "POST"
        assert request.url.port == 6873
        assert "groupCode" not in payload
        assert "Authorization" not in request.headers
        endpoint = request.url.path.split("/")[-1]
        self.calls.append(endpoint)
        if self.hook and (value := self.hook(request, endpoint, payload)):
            return value
        if endpoint == "list":
            assert request.url.path == "/api/v1/env/list"
            assert request.extensions["timeout"]["read"] == 30
            assert set(payload) == {"current", "size"} and payload["size"] == 200
            data = {"list": self.pages[payload["current"] - 1], "total": sum(map(len, self.pages))}
        elif endpoint == "all-browser-status":
            assert all(isinstance(code, str) for code in payload["containerCodes"])
            data = {
                "containers": [
                    {"containerCode": code, "status": self.state, "pid": self.pid}
                    for code in payload["containerCodes"]
                ]
            }
        elif endpoint == "start":
            assert payload["containerCode"] == "23"
            self.marker = payload["args"][0]
            self.state, self.pid = 0, 111
            data = {"containerCode": 23, "statusCode": "0", "debuggingPort": 1234}
        else:
            assert endpoint == "stop" and payload["containerCode"] == "23"
            self.state, self.pid = 3, None
            data = {"statusCode": "0"}
        return httpx.Response(200, json={"code": 0, "data": data})


@pytest.fixture
def hub(data, monkeypatch):
    fake = FakeHub()
    controller = Environments(data)
    controller.api._transport = httpx.MockTransport(fake)
    # Don't actually sleep for every simulated call.
    monkeypatch.setattr(
        hubstudio.api, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: None)
    )
    monkeypatch.setattr(
        hubstudio,
        "process_identity",
        lambda pid, marker: 101.0 if pid == 111 and marker == fake.marker else None,
    )
    return controller, fake


def test_authorization_open_close_and_persistence(hub, data):
    controller, api = hub
    rows = controller.refresh()
    assert [(r.name, r.code, r.action) for r in rows] == [("可用环境", "23", "打开")]
    assert api.calls == ["list", "all-browser-status"]
    for code in ("8", "45"):
        with pytest.raises(ClientError):
            controller.open(code)
    controller.open("23")
    assert not storage.is_idle(data)
    with pytest.raises(ClientError):
        controller.open("23")
    assert api.calls.count("start") == 1
    assert controller.refresh()[0].action == "关闭"
    restarted = Environments(data)
    restarted.api = controller.api
    assert restarted.refresh()[0].action == "关闭"
    restarted.close("23")
    assert api.calls[-3:] == ["all-browser-status", "stop", "all-browser-status"]
    assert storage.is_idle(data)
    with pytest.raises(ClientError):
        restarted.close("23")
    assert api.calls.count("stop") == 1
    raw = (data / "client.db").read_bytes()
    assert b"excluded" not in raw and b"ignored" not in raw and b"debuggingPort" not in raw


@pytest.mark.parametrize("state", [0, 1, 2, None, 7, False, "unrecognized"])
def test_external_or_unknown_state_never_acts(hub, data, state):
    controller, api = hub
    api.state = state
    assert controller.refresh()[0].action == ""
    with pytest.raises(ClientError):
        controller.open("23")
    with pytest.raises(ClientError):
        controller.close("23")
    assert storage.is_idle(data)
    assert {"start", "stop"}.isdisjoint(api.calls)


@pytest.mark.parametrize("replacement", ["pid", "pid_reuse", "arg", "hidden_pid", "no_access"])
def test_external_reopen_never_stopped(hub, data, monkeypatch, replacement):
    controller, api = hub
    controller.open("23")
    if replacement == "pid":
        api.pid = 112
    elif replacement == "pid_reuse":
        monkeypatch.setattr(hubstudio, "process_identity", lambda *args: 999.0)
    elif replacement == "arg":
        api.marker = ""
    elif replacement == "hidden_pid":
        api.pid = None
    elif replacement == "no_access":
        api.pages[-1][0]["containerCode"] = 24
    with pytest.raises(ClientError):
        controller.close("23")
    assert "stop" not in api.calls
    assert not storage.is_idle(data)
    api.state, api.pid = 3, None
    if replacement == "no_access":
        # Without current authorization, never query or clear a previously held ID.
        assert [row.code for row in controller.refresh(reload=True, manual=True)] == ["24"]
        assert not storage.is_idle(data)
        api.pages[-1][0]["containerCode"] = 23
    controller.refresh(reload=True, manual=True)
    assert storage.is_idle(data)


def test_start_timeout_never_retried(hub, data):
    controller, api = hub

    def timeout(request, endpoint, payload):
        if endpoint == "start":
            raise httpx.ReadTimeout("secret", request=request)

    api.hook = timeout
    with pytest.raises(HubError, match="超时"):
        controller.open("23")
    assert api.calls[-1] == "all-browser-status"
    with pytest.raises(ClientError):
        controller.open("23")
    assert api.calls.count("start") == 1
    assert controller.refresh()[0].state == "需检查"
    assert not storage.is_idle(data)
    assert controller.refresh(manual=True)[0].action == "打开"


def test_missing_pid_and_failed_stop_leave_hold(hub, data):
    controller, api = hub

    def no_pid(request, endpoint, payload):
        if endpoint == "start":
            api.state = 0
            return httpx.Response(200, json={"code": 0, "data": {"containerCode": "23"}})

    api.hook = no_pid
    controller.open("23")
    assert controller.refresh()[0].action == ""
    with pytest.raises(ClientError):
        controller.close("23")
    assert "stop" not in api.calls
    api.state, api.hook = 3, None
    controller.refresh(manual=True)
    controller.open("23")

    def decline(request, endpoint, payload):
        if endpoint == "stop":
            return httpx.Response(200, json={"code": 0, "data": {"statusCode": "3"}})

    api.hook = decline
    with pytest.raises(HubError):
        controller.close("23")
    assert controller.refresh()[0].state == "需检查"
    assert not storage.is_idle(data)


def test_switch_lock_and_marker(hub, data):
    controller, api = hub
    with FileLock(data / "operation.lock"), pytest.raises(ClientError):
        controller.open("23")
    (data / "updates").mkdir()
    (data / "updates" / "switch.json").write_text("{}")
    with pytest.raises(ClientError):
        controller.open("23")
    assert not api.calls


def test_local_rate_limit(hub):
    controller, api = hub
    controller.refresh()
    api.hook = lambda *args: httpx.Response(429)
    with pytest.raises(RateLimited):
        controller.refresh()
    before = list(api.calls)
    with pytest.raises(RateLimited):
        controller.refresh()
    assert before == api.calls


def test_current_team_pagination_and_bulk_status(hub):
    controller, api = hub
    api.pages = [
        [{"containerCode": i, "containerName": f"环境 {i}"} for i in range(1, 201)],
        [{"containerCode": 201, "containerName": ""}],
    ]
    api.pid = ""
    rows = controller.refresh(reload=True)
    assert len(rows) == 201 and [row.code for row in rows] == list(map(str, range(1, 202)))
    assert rows[-1].name == "201" and all(row.action == "打开" for row in rows)
    assert api.calls == ["list", "list", "all-browser-status", "all-browser-status"]
    api.pages[-1][0]["containerCode"] = 1
    with pytest.raises(HubError, match="分页"):
        controller.refresh(reload=True)


def test_hub_metadata_follows_the_visible_page_without_storing_private_fields(hub, data):
    controller, api = hub
    item = api.pages[0][0]
    item.update(
        serialNumber=42,
        tagName="运营",
        labels=["开户", None, "复核"],
        remark="北区",
        lastUsedIp="192.0.2.8",
        lastCountry="美国",
        lastRegion="纽约",
        lastCity="纽约",
        proxyTypeName="Socks5",
        proxyAccount="private-proxy",
        coreVersion=148,
        ua="Mozilla/5.0 (Linux; Android 12)",
        openTime="2026-12-29 10:15:00",
    )
    [row] = controller.refresh()
    info = row.details
    assert (info.serial, info.group, info.labels, info.remark) == (
        "42",
        "运营",
        ("开户", "复核"),
        "北区",
    )
    assert (info.system, info.core, info.proxy_type) == ("Android", "148", "Socks5")
    assert (info.ip, info.location, info.opened) == ("192.0.2.8", "美国 · 纽约", "2026-12-29 10:15:00")
    assert all(s not in repr(info) for s in ("private-proxy", "excluded", "ignored", "Mozilla"))
    assert b"192.0.2.8" not in (data / "client.db").read_bytes()
    api.pages = [[dict(item, tagName="替换")], [item]]
    with pytest.raises(HubError, match="分页"):
        controller.refresh(reload=True)
    assert controller.api.details == {"23": info}
    api.pages = [[{"containerCode": 46, "labels": None, "lastUsedIp": "unknown"}]]
    [other] = controller.refresh(reload=True)
    assert other.details == hubstudio.api.EnvironmentDetails()
    assert set(controller.api.details) == {"46"}


def test_current_login_supersedes_stale_manual_settings(hub, data):
    _, api = hub
    storage.save_settings(
        data,
        HubSettings(address="http://127.0.0.1:9999", group_code="12", allowed=("99",), key_ref="legacy"),
    )
    controller = Environments(data)
    controller.api._transport = httpx.MockTransport(api)
    api.pages.append([{"containerCode": "24", "containerName": "第二页"}])
    rows = controller.refresh()
    assert [(r.code, r.name) for r in rows] == [("23", "可用环境"), ("24", "第二页")]
    assert api.calls == ["list", "list", "all-browser-status"]
    # A status poll should not wait for another full environment list.
    assert controller.refresh() == rows
    assert api.calls.count("list") == 2
    api.pages = [[]]
    with pytest.raises(ClientError, match="未获授权"):
        controller.open("23")
    assert "start" not in api.calls and storage.is_idle(data)
    assert controller.refresh(reload=True) == []
    count = len(api.calls)
    assert controller.refresh() == [] and len(api.calls) == count


def test_discovery_timeout_can_retry_and_does_not_lock_login(hub, data):
    controller, api = hub

    def intercept(request, endpoint, body):
        if endpoint == "list":
            with storage.operation(data):
                if len(api.calls) == 1:
                    raise httpx.ReadTimeout("redacted", request=request)
        elif endpoint == "all-browser-status" and not storage.holds(data):
            with storage.operation(data):
                pass

    api.hook = intercept
    with pytest.raises(HubError, match="超时"):
        controller.refresh()
    assert controller.refresh()[0].code == "23"
    controller.open("23")
    controller.close("23")
    assert storage.is_idle(data)


def test_changed_hold_during_discovery_prevents_second_start(hub, data):
    controller, api = hub

    def reserve(request, endpoint, body):
        if endpoint == "list":
            with storage.operation(data):
                storage.set_hold(data, storage.Hold("", "23", "other"))

    api.hook = reserve
    with pytest.raises(ClientError, match="占用已变化"):
        controller.open("23")
    assert "start" not in api.calls and storage.holds(data)["23"].marker == "other"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401),
        httpx.Response(403),
        httpx.Response(200, json={"code": "401", "msg": "secret"}),
        httpx.Response(200, json={"code": 1, "message": "API key required: secret"}),
        httpx.Response(200, json={"code": 0, "data": {"statusCode": 403}}),
    ],
)
def test_auth_required_stops_without_fallback(hub, response):
    controller, api = hub
    api.hook = lambda *args: response
    with pytest.raises(HubError, match="官方客户端") as error:
        controller.refresh()
    assert "secret" not in str(error.value)
    assert api.calls == ["list"]


def test_team_change_cannot_release_or_close_an_unrelated_environment(hub, data):
    controller, api = hub
    api.pages[0][0]["groupCode"] = 15
    controller.open("23")
    api.pages[0][0]["groupCode"] = 16
    with pytest.raises(ClientError, match="团队已切换"):
        controller.close("23")
    assert "stop" not in api.calls
    api.state, api.pid = 3, None
    row = controller.refresh(manual=True)[0]
    assert row.state == "需检查" and not row.action
    assert not storage.is_idle(data)


def test_real_process_identity_is_tied_to_marker():
    marker = "--auto-magic-instance=sample"
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)", marker])
    try:
        assert hubstudio.process_identity(process.pid, marker) is not None
        assert hubstudio.process_identity(process.pid, "--auto-magic-instance=other") is None
    finally:
        process.terminate()
        process.wait(timeout=5)
    assert hubstudio.process_identity(process.pid, marker) is None


@pytest.mark.parametrize(
    "system,processor,expected",
    [
        ("darwin", "arm64", ("macos", "arm64")),
        ("darwin", "x86_64", ("macos", "x64")),
        ("win32", "AMD64", ("windows", "x64")),
    ],
)
def test_login_and_heartbeat_contract(data, monkeypatch, system, processor, expected):
    monkeypatch.setattr(reporting, "sys", SimpleNamespace(platform=system))
    monkeypatch.setattr(reporting.platform, "machine", lambda: processor)
    identity = storage.profile(data).device_id
    sent = []

    def handle(request):
        body = json.loads(request.content)
        sent.append(body)
        if request.url.path.endswith("/ingest/login"):
            assert "Authorization" not in request.headers
            assert body["username"] == "小林" and body["password"] == "test-passphrase"
            return httpx.Response(
                200, json={"device_id": identity, "token": "unique-device-token", "member": "小林"}
            )
        assert request.headers["Authorization"] == "Bearer unique-device-token"
        assert request.url.path.endswith("/ingest/heartbeat")
        return httpx.Response(200, json={"received_at": "2026-07-09T18:42:00Z"})

    real_client = httpx.Client
    monkeypatch.setattr(
        reporting.httpx, "Client", lambda **kw: real_client(**kw, transport=httpx.MockTransport(handle))
    )
    profile = reporting.login(data, "https://test.example/", "A", "小林", "test-passphrase")
    storage.initialize(data)
    assert storage.profile(data) == profile
    with pytest.raises(ClientError):
        reporting.credentials(replace(profile, server_url="https://another.example"))
    reporting.heartbeat(profile, 12)
    assert sent[0]["installation_key"] == profile.installation_key
    assert profile.installation_key and profile.installation_key != identity
    assert sent[-1] == {
        "installation_key": profile.installation_key,
        "device_id": identity,
        "platform": expected[0],
        "arch": expected[1],
        "app_version": reporting.APP_VERSION,
        "updater_version": reporting.UPDATER_VERSION,
        "last_policy_revision": 12,
    }
    raw = (data / "client.db").read_bytes()
    assert b"unique-device-token" not in raw and b"test-passphrase" not in raw
    with pytest.raises(ClientError):
        reporting.login(data, "https://another.example", "A", "小林", "test-passphrase")
    assert len(sent) == 2


@pytest.mark.parametrize(
    "address",
    [
        "http://public.example:8080",
        "https://a.example/app?token=1",
        "https://user:pass@a.example",
        "http://127.0.0.1@other.example",
        "https://a.example#frag",
        "https://a.example:99999",
        "data:text/plain,something",
        "http://127.0.0.1:3/anything",
        "http://127.0.0.1:0",
    ],
)
def test_reject_non_origin_addresses(address):
    with pytest.raises(ClientError):
        reporting.origin(address)
    with pytest.raises(ClientError):
        reporting.origin(address, local=True)
    with pytest.raises(ClientError):
        reporting.origin("https://external.example", local=True)


def test_login_does_not_send_password_if_vault_unavailable(data, monkeypatch):
    monkeypatch.setattr(vault, "_backend", lambda: None)
    monkeypatch.setattr(reporting, "_send", lambda *a: pytest.fail("password was sent"))
    with pytest.raises(ClientError, match="凭据库"):
        reporting.login(data, "https://test.example", "本机", "tester", "secret")


def test_transition_polling_reuses_one_start(hub, data):
    controller, api = hub
    statuses = iter([3, 1, 1, 0, 0, 2, 2, 3])

    def transition(request, endpoint, body):
        if endpoint == "all-browser-status":
            code = next(statuses)
            row = {"status": code, "containerCode": "23", "pid": "111" if code == 0 else None}
            return httpx.Response(200, json={"code": 0, "data": {"containers": [row]}})

    api.hook = transition
    controller.open("23")
    controller.close("23")
    assert storage.is_idle(data)
    assert api.calls.count("start") == 1
    assert api.calls.count("stop") == 1


@pytest.mark.parametrize("reopen", [True, False])
def test_omitted_pid_requires_same_unique_marked_listener(hub, data, monkeypatch, reopen):
    controller, api = hub

    def without_pid(request, endpoint, body):
        if endpoint == "all-browser-status":
            row = {"status": api.state, "containerCode": "23"}
            return httpx.Response(200, json={"code": 0, "data": {"containers": [row]}})

    api.hook = without_pid
    listener = SimpleNamespace(
        pid=111, status="LISTEN", laddr=SimpleNamespace(ip="127.0.0.1", port=1234)
    )
    monkeypatch.setattr(hubstudio.psutil, "net_connections", lambda kind: [listener])
    controller.open("23")
    assert controller.refresh()[0].action == "关闭"
    if reopen:
        listener.pid = 222
        with pytest.raises(ClientError):
            controller.close("23")
        assert "stop" not in api.calls
        assert not storage.is_idle(data)
    else:
        controller.close("23")
        assert api.calls.count("stop") == 1
        assert storage.is_idle(data)


def test_process_exits_during_pre_stop_checks(hub, data, monkeypatch):
    controller, api = hub
    controller.open("23")
    values = iter([101.0, None])
    monkeypatch.setattr(hubstudio, "process_identity", lambda *args: next(values))
    with pytest.raises(HubError, match="阻止关闭"):
        controller.close("23")
    assert "stop" not in api.calls
    assert not storage.is_idle(data)


@pytest.mark.parametrize("already_signed_out", [True, False])
def test_upgrade_preserves_legacy_identity_and_supports_switch(data, monkeypatch, already_signed_out):
    original = storage.profile(data).device_id
    address = "https://example.test"
    legacy_ref = "" if already_signed_out else vault.write(address, "legacy")
    with storage.writing(data) as db:
        db.execute("DROP TABLE account_devices")
        db.execute(
            "UPDATE local_profile SET member='first',server_url=?,token_ref=?", (address, legacy_ref)
        )
    storage.self_test(data)  # invoked before migration by the installed updater
    storage.initialize(data)
    storage.initialize(data)
    assert storage.profile(data).member == ("" if already_signed_out else "first")

    def send(server, endpoint, payload, token=""):
        if endpoint == "logout":
            return {}
        return {"member": payload["username"], "device_id": payload["device_id"], "token": "new-session"}

    monkeypatch.setattr(reporting, "_send", send)
    if not already_signed_out:
        assert reporting.credentials(storage.profile(data)) == "legacy"
        with pytest.raises(ClientError, match="退出"):
            reporting.login(data, address, "Test", "second", "pw")
        reporting.logout(data)
    second = reporting.login(data, address, "Test", "second", "pw")
    assert second.device_id != original
    reporting.logout(data)
    storage.initialize(data)
    assert reporting.login(data, address, "Test", "first", "pw").device_id == original
    reporting.logout(data)
    assert reporting.login(data, address, "Test", "second", "pw").device_id == second.device_id


def test_extension_is_opt_in_owned_and_released_after_failure(hub, data, tmp_path, monkeypatch):
    controller, api = hub
    extension = tmp_path / "扩展 1"
    extension.mkdir()
    (extension / "manifest.json").write_text("{}")
    extra_args = []

    def capture(request, endpoint, body):
        if endpoint == "start":
            assert body.get("isWebDriverReadOnlyMode", False) is bool(body["args"][1:])
            extra_args.append(body["args"][1:])

    api.hook = capture
    monkeypatch.setattr(hubstudio, "local_listener", lambda port, hold: 111 if port == 1234 else None)
    controller.open("23")
    controller.close("23")
    with pytest.raises(RuntimeError, match="fixture"):
        with controller.preview_session("23", extension) as port:
            assert port == 1234 and not storage.is_idle(data)
            raise RuntimeError("fixture")
    assert storage.is_idle(data) and api.calls.count("stop") == 2
    assert extra_args == [[], [f"--load-extension={extension.resolve()}"]]
    assert b"debuggingPort" not in (data / "client.db").read_bytes()


@pytest.mark.parametrize("name", ["missing", "one,two", 'bad"path', "bad\npath"])
def test_extension_path_must_identify_one_directory(hub, tmp_path, name):
    controller, api = hub
    extension = tmp_path / name
    if name == "one,two":
        extension.mkdir()
        (extension / "manifest.json").write_text("{}")
    with pytest.raises(ClientError, match="扩展目录"):
        with controller.preview_session("23", extension):
            pytest.fail("invalid path")
    assert not api.calls


def test_extension_refuses_other_session_or_wrong_listener(hub, data, monkeypatch):
    controller, api = hub
    (data / "manifest.json").write_text("{}")
    api.state = 0
    with pytest.raises(ClientError, match="正在使用"):
        with controller.preview_session("23", data):
            pytest.fail("external session")
    assert "start" not in api.calls and "stop" not in api.calls
    api.state = 3
    monkeypatch.setattr(hubstudio, "local_listener", lambda port, hold: 112)
    with pytest.raises(ClientError, match="本机连接"):
        with controller.preview_session("23", data):
            pytest.fail("wrong listener")
    assert api.calls.count("stop") == 1 and storage.is_idle(data)


def test_preview_does_not_close_replacement(hub, data, monkeypatch):
    controller, api = hub
    (data / "manifest.json").write_text("{}")
    monkeypatch.setattr(hubstudio, "local_listener", lambda port, hold: 111)
    with pytest.raises(ClientError, match="归属发生变化"):
        with controller.preview_session("23", data):
            api.pid = 112
    assert "stop" not in api.calls and storage.holds(data)["23"].state == "CHECK"


def test_resource_wait_releases_locks_and_rechecks_authorization(hub, data, monkeypatch):
    controller, api = hub
    (data / "manifest.json").write_text("{}")
    monkeypatch.setattr(hubstudio, "local_listener", lambda port, hold: 111)
    events = []

    def pause(seconds):
        with storage.operation(data):
            assert storage.is_idle(data)
        assert "start" not in api.calls
        events.append("paused")

    def enough():
        events.append("checked")
        return events.count("checked") >= 3

    monkeypatch.setattr(hubstudio, "time", SimpleNamespace(sleep=pause))
    with controller.preview_session(
        "23",
        data,
        before_open=enough,
        on_open=lambda: events.append("open"),
        on_close=lambda: events.append("close"),
    ) as port:
        assert port == 1234
        assert events == ["checked", "paused", "checked", "paused", "checked", "checked", "open"]
    assert api.calls.count("list") == 3  # the initial check, second grant and final close
    assert api.calls.count("start") == 1 and events[-1] == "close" and storage.is_idle(data)


def test_abort_before_open_and_broken_close_observer_do_not_leak_environment(hub, data, monkeypatch):
    controller, api = hub
    (data / "manifest.json").write_text("{}")
    monkeypatch.setattr(hubstudio, "local_listener", lambda port, hold: 111)

    def abort():
        raise ClientError("取消")

    with pytest.raises(ClientError, match="取消"):
        with controller.preview_session("23", data, before_open=abort):
            pytest.fail("should never have started")
    assert "start" not in api.calls and storage.is_idle(data)
    with pytest.raises(ClientError, match="取消"):
        with controller.preview_session("23", data, on_close=abort):
            pass
    assert api.calls.count("stop") == 1 and storage.is_idle(data)


@pytest.mark.parametrize("status_pid", [111, None])
def test_macos_uses_only_marked_process_listener_when_system_scan_denied(monkeypatch, status_pid):
    marker = "--auto-magic-instance=listener-test"
    hold = storage.Hold("", "23", marker, "OWNED", status_pid, 123.0)
    conn = SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(ip="127.0.0.1", port=1234))
    process = SimpleNamespace(
        pid=111,
        cmdline=lambda: [marker],
        is_running=lambda: True,
        create_time=lambda: 123.0,
        net_connections=lambda kind: [conn],
    )

    def denied(kind):
        raise hubstudio.psutil.AccessDenied()

    monkeypatch.setattr(hubstudio, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(hubstudio.psutil, "net_connections", denied)
    monkeypatch.setattr(hubstudio.psutil, "Process", lambda pid: process)
    monkeypatch.setattr(hubstudio.psutil, "pids", lambda: [process.pid])
    assert hubstudio.local_listener(1234, hold) == 111
    assert hubstudio.local_listener(1235, hold) is None
    assert hubstudio.local_listener(1234, replace(hold, created=456.0)) is None
    assert hubstudio.local_listener(1234, replace(hold, marker="wrong")) is None
    conn.laddr.ip = "0.0.0.0"
    assert hubstudio.local_listener(1234, hold) is None
    conn.laddr.ip = "127.0.0.1"
    process.net_connections = denied
    assert hubstudio.local_listener(1234, hold) is None


@pytest.mark.parametrize("belongs", [True, False])
def test_late_preview_start_no_attach_or_retry(hub, data, belongs):
    controller, api = hub
    (data / "manifest.json").write_text("{}")

    def timeout(request, endpoint, payload):
        if endpoint == "start":
            assert request.extensions["timeout"]["read"] == 150
            api.marker = payload["args"][0] if belongs else "external"
            api.pid, api.state = 111, 0
            raise httpx.ReadTimeout("redacted", request=request)

    api.hook = timeout
    with pytest.raises(ClientError):
        with controller.preview_session("23", data):
            pytest.fail("missing endpoint")
    assert api.calls.count("start") == 1
    assert api.calls.count("stop") == int(belongs)
    assert storage.is_idle(data) == belongs
