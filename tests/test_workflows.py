"""Isolated workflow, result correlation and desktop lifecycle tests."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from threading import Barrier, Event
from types import SimpleNamespace

import httpx
import pytest
from conftest import mock_environment_pages
from filelock import FileLock

from client import hubstudio, storage, workflows
from client.hubstudio import Environments
from client.hubstudio.api import Row
from client.storage import ClientError
from client.workflows import Request, bundle, transport


def request(flow="registration"):
    return Request("812345", flow, "AM-0044", "预览样例", "对照组" if flow == "grouped" else "")


def answer(payload):
    inputs = payload["inputs"]
    return {
        **{key: payload[key] for key in ("run_id", "workflow_id", "version")},
        "status": "previewed",
        "fields": {
            "business_key": inputs["business_key"],
            "display_name": (f"【{inputs['group']}】" if inputs.get("group") else "")
            + inputs["display_name"],
        },
    }


def bundled_plugin(root):
    return SimpleNamespace(path=root, digest=bundle.DIGEST, version_name=bundle.RUNTIME_VERSION)


@pytest.mark.parametrize(
    "key,name,flow,group",
    [
        ("AM-1", "示例", "registration", ""),
        ("AM-0001", "{{payload}}", "registration", ""),
        ("AM-0001", "  ", "registration", ""),
        ("AM-0001", "x" * 37, "registration", ""),
        ("AM-0001", "示例", "grouped", "外部"),
        ("AM-0001", "示例", "registration", "体验组"),
        ("AM-0001", "示例", "unknown", ""),
    ],
)
def test_invalid_parameters_never_reach_hub(tmp_path, key, name, flow, group):
    with pytest.raises(ClientError):
        workflows.execute(Environments(tmp_path), Request("812345", flow, key, name, group))
    assert not (tmp_path / "client.db").exists()


@pytest.mark.parametrize(
    "override",
    [
        {"run_id": "old"},
        {"version": "0.9.0"},
        {"workflow_id": "grouped"},
        {"status": "success"},
        {"fields": {}},
        {"fields": {"business_key": "AM-0044", "display_name": "串单"}},
    ],
)
def test_preview_requires_matching_run_version_and_fields(override):
    job = request()
    with pytest.raises(transport.Unconfirmed):
        workflows.verify(job, {**answer(job.payload()), **override})


@pytest.fixture
def hub(tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    hub = Environments(tmp_path)

    @contextmanager
    def preview(code, extension, *, on_open, on_close, before_open, expected_team=None):
        assert code == "812345" and extension == tmp_path
        assert before_open()
        on_open()
        try:
            yield 41321
        finally:
            on_close()

    def dispatch(port, payload, guard, *, on_send, version_name):
        on_send()
        return answer(payload)

    monkeypatch.setattr(hub, "preview_session", preview)
    monkeypatch.setattr(bundle, "active", bundled_plugin)
    monkeypatch.setattr(transport, "dispatch", dispatch)
    return hub


def test_history_no_values_or_raw_url_and_no_replay(hub, monkeypatch):
    for kind in ("registration", "grouped"):
        job = request(kind)
        result = workflows.execute(hub, job)
        assert result.outcome == "previewed" and result.fields == answer(job.payload())["fields"]
        assert job.display_name not in repr(result) and job.business_key not in repr(job)

    def disconnected(*args, on_send, version_name):
        on_send()
        raise OSError("private browser connection")

    monkeypatch.setattr(transport, "dispatch", disconnected)
    failed = workflows.execute(hub, request())
    assert failed.outcome == "unknown" and "private" not in failed.detail
    assert (failed.failed_step, failed.error_code) == ("execute", "UNCONFIRMED")
    storage.initialize(hub.data_dir)
    rows = workflows.history(hub.data_dir)
    assert [r["outcome"] for r in rows] == ["unknown", "previewed", "previewed"]
    assert len({r["run_id"] for r in rows}) == 3
    raw = (hub.data_dir / "client.db").read_bytes()
    for value in [job.display_name, job.business_key, job.group, "private", "ws://"]:
        assert value.encode() not in raw


def test_cleanup_failure_preserves_verified_preview(hub, monkeypatch):
    @contextmanager
    def cleanup_fails(*args, **callbacks):
        callbacks["on_open"]()
        yield 41321
        callbacks["on_close"]()
        raise ClientError("环境归属待确认")

    monkeypatch.setattr(hub, "preview_session", cleanup_fails)
    result = workflows.execute(hub, request())
    assert result.outcome == "previewed" and result.cleanup == "环境归属待确认"
    assert (result.failed_step, result.error_code) == ("close", "CLEANUP")
    assert workflows.history(hub.data_dir)[0]["needs_check"] == 1

    def mismatch(port, payload, guard, *, on_send, version_name):
        on_send()
        return {**answer(payload), "run_id": "other"}

    monkeypatch.setattr(transport, "dispatch", mismatch)
    steps = []
    failed = workflows.execute(hub, request(), on_step=steps.append)
    assert (failed.outcome, failed.failed_step, failed.error_code) == ("unknown", "verify", "MISMATCH")
    assert failed.cleanup and steps[-2:] == ["verify", "close"]


def test_single_execution_refuses_replay_and_emits_ordered_steps(hub):
    job = request()
    steps = []
    result = workflows.execute(hub, job, on_step=steps.append)
    assert result.outcome == "previewed" and not result.failed_step and not result.error_code
    assert steps == ["prepare", "authorize", "open", "connect", "execute", "verify", "close"]
    with pytest.raises(ClientError, match="重复执行"):
        workflows.execute(hub, job)
    assert len(workflows.history(hub.data_dir)) == 1


def test_preview_uses_one_plugin_snapshot_for_launch_transport_and_history(hub, monkeypatch):
    root = hub.data_dir
    original = SimpleNamespace(
        path=root / "original", digest="a" * 64, version_name="1.29.12 / Auto Magic 0.3.18"
    )
    updated = SimpleNamespace(
        path=root / "updated", digest="b" * 64, version_name="1.30.0 / Auto Magic 0.3.19"
    )
    current = original
    job = request()

    @contextmanager
    def preview(code, extension, *, before_open, on_open, on_close, expected_team=None):
        nonlocal current
        assert extension == original.path
        with closing(storage._read(root)) as db:
            row = db.execute(
                "SELECT package_digest FROM workflow_runs WHERE run_id=?", (job.run_id,)
            ).fetchone()
        assert row["package_digest"] == original.digest
        current = updated
        assert before_open()
        on_open()
        yield 41321
        on_close()

    def dispatch(port, payload, guard, *, on_send, version_name):
        assert current is updated and version_name == original.version_name
        on_send()
        return answer(payload)

    monkeypatch.setattr(bundle, "active", lambda _: current)
    monkeypatch.setattr(hub, "preview_session", preview)
    monkeypatch.setattr(transport, "dispatch", dispatch)
    assert workflows.execute(hub, job).outcome == "previewed"


@pytest.mark.parametrize("cancelled", [True, False])
def test_resource_stop_records_correct_outcome_without_open(hub, cancelled):
    def stop():
        raise workflows.LaunchStopped(cancelled)

    steps = []
    result = workflows.execute(hub, request(), before_open=stop, on_step=steps.append)
    assert steps == ["prepare", "authorize"]
    assert result.outcome == ("cancelled" if cancelled else "failed")
    assert result.failed_step == ("authorize" if cancelled else "resources")
    assert result.error_code == ("CANCELLED" if cancelled else "RESOURCE_TIMEOUT")
    assert workflows.history(hub.data_dir)[0]["outcome"] == result.outcome


@pytest.mark.parametrize(
    "status, outcome, step, error",
    [
        (None, "failed", "connect", "CONNECT"),
        ("rejected", "failed", "execute", "EXECUTION"),
        ("unknown", "unknown", "execute", "UNCONFIRMED"),
    ],
)
def test_dispatch_errors_keep_failed_step_after_release(hub, monkeypatch, status, outcome, step, error):
    def dispatch(port, payload, guard, *, on_send, version_name):
        if status is None:
            raise ClientError("未找到插件")
        on_send()
        return {**answer(payload), "status": status}

    monkeypatch.setattr(transport, "dispatch", dispatch)
    steps = []
    result = workflows.execute(hub, request(), on_step=steps.append)
    assert result.outcome == outcome and steps[-1] == "close"
    assert (result.failed_step, result.error_code) == (step, error)


def test_workers_run_distinct_environments_together_with_shared_ownership_checks(tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    hub = Environments(tmp_path)
    (tmp_path / "manifest.json").write_text("{}")
    jobs = [request(), Request("812346", "registration", "AM-1002", "第二项")]
    markers = {}
    started = []
    stopped = []
    rendezvous = Barrier(2, timeout=5)

    def handle(req):
        body = json.loads(req.content)
        endpoint = req.url.path.split("/")[-1]
        if endpoint == "list":
            (target,) = body["containerCodes"]
            data = {"list": [{"containerCode": job.code} for job in jobs if job.code == target]}
        elif endpoint == "all-browser-status":
            (code,) = body["containerCodes"]
            active = code in markers
            data = {
                "containers": [
                    {
                        "containerCode": code,
                        "status": 0 if active else 3,
                        "pid": int(code) if active else None,
                    }
                ]
            }
        elif endpoint == "start":
            code = body["containerCode"]
            started.append(code)
            markers[code] = body["args"][0]
            data = {"containerCode": code, "debuggingPort": int(code) - 800000}
        else:
            assert endpoint == "stop"
            code = body["containerCode"]
            stopped.append(code)
            del markers[code]
            data = {"containerCode": code}
        return httpx.Response(200, json={"code": 0, "data": data})

    def dispatch(port, payload, guard, *, on_send, version_name):
        guard()
        on_send()
        rendezvous.wait()
        assert set(storage.holds(tmp_path)) == {job.code for job in jobs}
        with pytest.raises(ClientError, match="正在运行"):
            workflows.execute(hub, request())
        with pytest.raises(ClientError, match="其他客户端"):
            workflows.execute(Environments(tmp_path), request())
        rendezvous.wait()
        return answer(payload)

    hub.api._transport = httpx.MockTransport(handle)
    monkeypatch.setattr(
        hubstudio.api, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: None)
    )
    monkeypatch.setattr(
        hubstudio,
        "process_identity",
        lambda pid, marker: 123.0 if markers.get(str(pid)) == marker else None,
    )
    monkeypatch.setattr(hubstudio, "local_listener", lambda port, hold: port + 800000)
    monkeypatch.setattr(bundle, "active", bundled_plugin)
    monkeypatch.setattr(transport, "dispatch", dispatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda job: workflows.execute(hub, job), jobs))
    assert [r.outcome for r in results] == ["previewed", "previewed"]
    assert all(not r.cleanup for r in results)
    assert sorted(started) == sorted(stopped) == [job.code for job in jobs]
    assert storage.is_idle(tmp_path) and len(workflows.history(tmp_path)) == 2
    with FileLock(tmp_path / "workflow.lock", timeout=0):
        pass


def test_busy_or_update_switch_blocks_launch(hub):
    with FileLock(hub.data_dir / "workflow.lock"), pytest.raises(ClientError):
        workflows.execute(hub, request())
    (hub.data_dir / "updates").mkdir()
    (hub.data_dir / "updates/switch.json").write_text("{}")
    with pytest.raises(ClientError):
        workflows.execute(hub, request())
    assert not workflows.history(hub.data_dir)


def test_bad_bundle_blocks_before_open(tmp_path, monkeypatch):
    artifact = tmp_path / "bad.zip"
    artifact.write_bytes(b"not the trusted package")
    monkeypatch.setattr(bundle, "archive_path", lambda: artifact)
    storage.initialize(tmp_path)
    result = workflows.execute(Environments(tmp_path), request())
    assert result.outcome == "failed" and "校验" in result.detail
    assert (result.failed_step, result.error_code) == ("prepare", "BUNDLE")
    assert storage.is_idle(tmp_path)


def test_worker_must_match_and_cannot_redirect():
    target = {
        "type": "service_worker",
        "id": "A" * 32,
        "url": transport.WORKER,
        "webSocketDebuggerUrl": "ws://example.test/wrong",
    }
    assert transport._target(40500, [dict(target, type="page"), dict(target, url="another")]) is None
    assert transport._target(40500, [target]) == "ws://127.0.0.1:40500/devtools/page/" + "A" * 32
    with pytest.raises(ClientError):
        transport._target(40500, [target, target])
    with pytest.raises(ClientError):
        transport._target(40500, [dict(target, id="bad/path")])


def test_cold_worker_checks_readiness_without_dispatch_or_version_fallback(monkeypatch):
    replies = iter([{"value": False}, {"objectId": "ready"}, {"value": "mismatch"}])
    probes = []
    version_name = "1.30.0 / Auto Magic 0.3.19"

    def probe(ws, seq, method, params, timeout):
        assert method == "Runtime.evaluate" and timeout <= 5
        assert json.dumps(version_name) in params["expression"]
        probes.append(seq)
        return next(replies)

    monkeypatch.setattr(transport, "_request", probe)
    assert transport._ready(None, version_name) == (3, "ready")
    with pytest.raises(ClientError, match="版本"):
        transport._ready(None, version_name)
    assert probes == [1, 2, 1]


def test_disconnect_after_dispatch_not_retried(monkeypatch):
    calls = []

    class FakeSocket:
        def send(self, raw):
            calls.append(json.loads(raw))

        def settimeout(self, t):
            pass

        def recv(self):
            if len(calls) == 1:
                return json.dumps({"id": 1, "result": {"result": {"objectId": "worker"}}})
            raise TimeoutError("ws://private")

        def close(self, timeout):
            pass

    monkeypatch.setattr(transport, "_locate", lambda p: "ws://127.0.0.1:40900")
    monkeypatch.setattr(transport.websocket, "create_connection", lambda *args, **kw: FakeSocket())
    dispatches = []
    with pytest.raises(transport.Unconfirmed) as info:
        transport.dispatch(
            40900, request().payload(), lambda: None, on_send=lambda: dispatches.append(len(calls))
        )
    assert dispatches == [1]
    assert "private" not in str(info.value)
    assert [m["method"] for m in calls] == ["Runtime.evaluate", "Runtime.callFunctionOn"]
    assert request().business_key not in calls[-1]["params"]["functionDeclaration"]


def test_controls_recheck_selection_and_serialize(hub, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from client.ui import Window

    qt = QApplication.instance() or QApplication([])
    window = Window(hub.data_dir, preview=True)
    window.hub = hub
    rows = [Row("812345", "示例环境", "已关闭", "可用", "打开"), Row("52", "其他", "使用中", "占用")]
    mock_environment_pages(window, monkeypatch, lambda **kw: list(rows))
    release = Event()
    received = []

    def block(port, payload, guard, *, on_send, version_name):
        on_send()
        received.append(payload)
        assert release.wait(3)
        return answer(payload)

    monkeypatch.setattr(transport, "dispatch", block)

    def settle():
        deadline = time.monotonic() + 4
        while window._active:
            qt.processEvents()
            assert time.monotonic() < deadline
            time.sleep(0.003)
        qt.processEvents()

    try:
        window.show()
        window.start()
        window.navigation.button(3).click()
        settle()
        view = window.workflow
        assert not view.run.isEnabled() and view.environment.count() == 1
        view.environment.setCurrentIndex(0)
        view.run.click()
        assert "编号" in view.details.text() and not received
        view.key.setText("AM-0044")
        view.name.setText("预览样例")
        view.flow.setCurrentIndex(1)
        view.group.setCurrentText("对照组")
        view.run.click()
        view.run.click()
        window._poll()
        assert not view.key.isEnabled() and not view.run.isEnabled()
        assert not window.close() and window.isVisible()
        release.set()
        settle()
        assert len(received) == 1 and received[0]["workflow_id"] == "grouped"
        assert "【对照组】预览样例" in view.details.text()
        assert view.recent.rowCount() == 1 and view.run.isEnabled()
        view.flow.setCurrentIndex(0)
        assert not view.group.isEnabled() and "group" not in view.request().payload()["inputs"]
        rows.pop(0)
        window._poll()
        settle()
        assert view.environment.currentData() is None and not view.run.isEnabled()
    finally:
        release.set()
        window.shutdown()
        window.close()
