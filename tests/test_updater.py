"""Update trust, file safety, interruption and retry behavior."""

import json
import os
import shutil
from dataclasses import replace
from uuid import uuid4
from zipfile import ZipFile

import httpx
import pytest
from filelock import FileLock

from client import hubstudio, storage, updater
from client.updater import state, switch
from contracts.release import verify_bundle, version_tuple
from deploy.release import initialize, sign


@pytest.fixture
def sample(tmp_path):
    keys = tmp_path / "signing"
    initialize(keys)
    package = tmp_path / "build.zip"
    with ZipFile(package, "w") as archive:
        archive.writestr("AutoMagicApp.exe", b"example")
    raw = sign(keys, package, "1.10.0", 3)
    return keys, package, raw


def test_signed_policy_and_replay_floor(sample, tmp_path):
    keys, package, raw = sample
    root = keys / "root.json"
    policy = verify_bundle(raw, package, root)
    assert version_tuple(policy["version"]) > version_tuple("1.9.0")
    assert state.accept(tmp_path, policy)
    assert state.revision(tmp_path) == 3
    with pytest.raises(ValueError):
        state.accept(tmp_path, verify_bundle(sign(keys, package, "1.9.0", 2), None, root))
    with pytest.raises(ValueError):
        verify_bundle(raw.replace(b"1.10.0", b"1.20.0"), None, root)
    another = tmp_path / "other"
    initialize(another)
    with pytest.raises(ValueError):
        verify_bundle(raw, package, another / "root.json")
    package.write_bytes(b"wrong package")
    with pytest.raises(ValueError):
        verify_bundle(raw, package, root)
    with pytest.raises(ValueError):
        state.accept(tmp_path, verify_bundle(sign(keys, package, "1.10.0", 3), None, root))
    assert state.revision(tmp_path) == 3


@pytest.mark.parametrize(
    "entry",
    [
        "../outside",
        "/absolute",
        "C:/file",
        "a:stream",
        "aux.txt",
        "x/../y",
        "test\\..\\escape",
        "AutoMagicApp.exe.",
        "automagicapp.EXE",
    ],
)
def test_reject_archive_aliases(tmp_path, entry):
    package = tmp_path / "evil.zip"
    with ZipFile(package, "w") as archive:
        archive.writestr("AutoMagicApp.exe", b"foo")
        archive.writestr(entry, b"no")
    with pytest.raises(ValueError):
        switch.extract(package, tmp_path / "install")
    assert not (tmp_path / "install").exists()
    assert not (tmp_path / "outside").exists()


@pytest.mark.parametrize(
    "fault", ["changed", "recheck_error", "too_large", "short", "disk", "interrupted"]
)
def test_preflight_failures(sample, tmp_path, monkeypatch, fault):
    keys, package, raw = sample
    data = tmp_path / "data"
    storage.initialize(data)
    requests = []
    release = str(uuid4())
    state.atomic_json(keys / "current.json", {"version": "1.0.0"})

    def handle(request):
        assert request.headers["Authorization"] == "Bearer ephemeral"
        requests.append(request.url.path)
        if request.url.path.endswith("/check"):
            if len(requests) > 1:
                if fault == "changed":
                    return httpx.Response(200, json={"release_id": None, "metadata": None})
                return httpx.Response(503)
            return httpx.Response(200, json={"release_id": release, "metadata": json.loads(raw)})
        if fault == "interrupted":
            raise httpx.ReadTimeout("disconnect", request=request)
        content = package.read_bytes()
        if fault == "too_large":
            content += b"extra"
        if fault == "short":
            content = content[:-5]
        return httpx.Response(200, content=content)

    if fault == "disk":
        usage = shutil.disk_usage(data)
        monkeypatch.setattr(shutil, "disk_usage", lambda _: usage._replace(free=0))
    monkeypatch.setattr(updater, "_install_root", lambda: keys)
    monkeypatch.setattr(
        updater,
        "_http",
        lambda url, token: httpx.Client(
            base_url=url + "/api/v1/",
            headers={"Authorization": "Bearer " + token},
            transport=httpx.MockTransport(handle),
        ),
    )
    url = "https://service.example.test"
    result = updater.check(data, url, url, str(uuid4()), "ephemeral", lambda _: None)
    waiting = fault in {"changed", "recheck_error"}
    assert result == ("WAIT" if waiting else "ERROR")
    assert state.read_json(keys / "current.json") == {"version": "1.0.0"}
    assert not (data / "updates" / "switch.json").exists()
    assert not (data / "updates" / "download.part").exists()
    with state.journal(data) as db:
        assert db.execute("SELECT stage FROM attempts").fetchone()[0] == (
            "WAITING_IDLE" if waiting else "FAILED"
        )


@pytest.mark.parametrize(
    "case",
    [
        "legacy_closed",
        "reused_pid",
        "checked_closed",
        "active_process",
        "inaccessible_process",
        "open",
        "closed_with_pid",
        "missing",
        "duplicate",
        "team_changed",
        "status_team_changed",
        "offline",
        "changed_hold",
        "opening",
        "unknown_pid",
        "running_workflow",
    ],
)
def test_update_reconciles_only_confirmed_closed_holds(sample, tmp_path, monkeypatch, case):
    root, package, raw = sample
    data = tmp_path / "data"
    storage.initialize(data)
    process = hubstudio.psutil.Process(os.getpid())
    hold = storage.Hold("team", "23", "recorded", "OWNED", process.pid, process.create_time())
    if case != "active_process":
        hold = replace(hold, pid=2**31 - 1)
    if case == "reused_pid":
        hold = replace(hold, pid=process.pid, created=process.create_time() - 300)
    if case == "inaccessible_process":

        def denied(pid):
            raise hubstudio.psutil.AccessDenied(pid)

        monkeypatch.setattr(hubstudio.psutil, "Process", denied)
    if case == "legacy_closed":
        hold = replace(hold, group_code="")
    if case in {"checked_closed", "unknown_pid"}:
        hold = replace(hold, state="CHECK", pid=None if case == "unknown_pid" else hold.pid)
    if case == "opening":
        hold = replace(hold, state="OPENING", pid=None)
    storage.set_hold(data, hold)
    replacement = replace(hold, marker="replacement")
    hub_requests = []

    def hub_response(request):
        assert request.method == "POST" and "Authorization" not in request.headers
        payload = json.loads(request.content)
        with storage.operation(data):
            # Local API requests must never be made under the operation lock.
            if case == "changed_hold" and request.url.path.endswith("all-browser-status"):
                storage.set_hold(data, replacement)
        hub_requests.append(request.url.path)
        if request.url.path == "/api/v1/env/list":
            assert payload == {"current": 1, "size": 5, "containerCodes": ["23"]}
            if case == "offline":
                raise httpx.ConnectError("HubStudio offline")
            row = {"containerCode": "23"}
            if case != "legacy_closed":
                row["groupCode"] = "different" if case == "team_changed" else "team"
            reply = {"list": [row], "total": 1}
        else:
            assert request.url.path == "/api/v1/browser/all-browser-status"
            assert payload == {"containerCodes": ["23"]}
            row = {"containerCode": "23", "status": 0 if case == "open" else 3}
            if case in {"open", "closed_with_pid"}:
                row["pid"] = process.pid
            if case == "status_team_changed":
                row["groupCode"] = "different"
            count = {"missing": 0, "duplicate": 2}.get(case, 1)
            reply = {"containers": [row] * count}
        return httpx.Response(200, json={"code": 0, "data": reply})

    hub = hubstudio.Environments(data)
    hub.api._transport = httpx.MockTransport(hub_response)
    monkeypatch.setattr(hubstudio, "Environments", lambda _: hub)
    release = str(uuid4())

    def release_response(request):
        if request.url.path.endswith("/check"):
            return httpx.Response(200, json={"release_id": release, "metadata": json.loads(raw)})
        return httpx.Response(200, content=package.read_bytes())

    monkeypatch.setattr(
        updater,
        "_http",
        lambda url, _: httpx.Client(base_url=url, transport=httpx.MockTransport(release_response)),
    )
    monkeypatch.setattr(updater, "_install_root", lambda: root)
    launches = []
    monkeypatch.setattr(updater, "spawn", launches.append)
    url = "https://service.example.test"
    args = (data, url, url, str(uuid4()), "ephemeral", lambda _: None)
    if case == "running_workflow":
        with FileLock(data / "workflow.lock", timeout=0):
            result = updater.check(*args)
    else:
        result = updater.check(*args)
    switch_marker = data / "updates/switch.json"
    if case in {"legacy_closed", "reused_pid", "checked_closed"}:
        assert result == "EXIT" and not storage.holds(data)
        assert launches == [[str(root / "Updater.exe"), "--apply"]]
        assert state.read_json(switch_marker)["phase"] == "READY"
    else:
        assert result == "WAIT" and not launches and not switch_marker.exists()
        assert storage.holds(data) == {"23": replacement if case == "changed_hold" else hold}
    if case in {"running_workflow", "active_process", "inaccessible_process", "opening", "unknown_pid"}:
        assert not hub_requests
    else:
        assert hub_requests[0] == "/api/v1/env/list"
    assert (data / "updates/staged.zip").read_bytes() == package.read_bytes()


def test_deferred_reports_survive_disconnect(tmp_path, monkeypatch):
    task = {
        "release_id": str(uuid4()),
        "revision": 11,
        "old": "1.0.0",
        "version": "1.1.0",
        "device_id": str(uuid4()),
    }
    for stage in (
        "DOWNLOADING",
        "FAILED",
        "DOWNLOADING",
        "WAITING_IDLE",
        "WAITING_IDLE",
        "INSTALLING",
        "SUCCEEDED",
    ):
        state.record(tmp_path, task, stage)
    url = "https://service.example.test"
    received = []

    def handle(request):
        received.append(json.loads(request.content))
        if len(received) == 1:
            return httpx.Response(503)
        return httpx.Response(200)

    monkeypatch.setattr(
        updater,
        "_http",
        lambda url, token: httpx.Client(
            base_url=url + "/api/v1/", transport=httpx.MockTransport(handle)
        ),
    )
    updater.flush(tmp_path, url, task["device_id"], "test")
    updater.flush(tmp_path, url, task["device_id"], "test")
    assert received[0] == received[1]
    assert [r["sequence"] for r in received[1:]] == list(range(1, 7))
    assert received[2]["update_id"] != received[3]["update_id"]
    assert received[3]["update_id"] == received[-1]["update_id"]


def test_refuse_configuration_in_build(tmp_path):
    from deploy.release import build

    source = tmp_path / "app"
    source.mkdir()
    (source / "AutoMagicApp.exe").write_bytes(b"test")
    (source / ".env").write_text("SAMPLE=test")
    output = tmp_path / "dist"
    with pytest.raises(ValueError, match="凭据"):
        build(tmp_path / "keys", source, output, "1.0.0", 1, 90)
    assert not list(output.iterdir())


def test_expired_signed_metadata_is_rejected(sample):
    from datetime import UTC, datetime, timedelta

    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    from securesystemslib.signer import CryptoSigner
    from tuf.api.metadata import Metadata

    keys, package, raw = sample
    envelope = json.loads(raw)
    timestamp = Metadata.from_bytes(envelope["timestamp"].encode())
    timestamp.signed.expires = datetime.now(UTC) - timedelta(days=1)
    timestamp.sign(
        CryptoSigner(load_pem_private_key((keys / "timestamp.key").read_bytes(), password=None))
    )
    envelope["timestamp"] = timestamp.to_bytes().decode()
    with pytest.raises(ValueError):
        verify_bundle(json.dumps(envelope).encode(), package, keys / "root.json")


def test_account_reports_are_independent_even_with_backlog(tmp_path, monkeypatch):
    first = {
        "release_id": str(uuid4()),
        "revision": 12,
        "old": "1.0.5",
        "version": "1.0.6",
        "device_id": str(uuid4()),
    }
    second = {**first, "device_id": str(uuid4())}
    for _ in range(51):
        state.record(tmp_path, first, "DOWNLOADING")
    state.record(tmp_path, first, "WAITING_IDLE")
    state.record(tmp_path, second, "WAITING_IDLE")
    state.record(tmp_path, second, "INSTALLING")

    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200)

    monkeypatch.setattr(
        updater,
        "_http",
        lambda url, token: httpx.Client(
            base_url=url + "/api/v1/", transport=httpx.MockTransport(handle)
        ),
    )
    url = "https://service.example.test"
    updater.flush(tmp_path, url, second["device_id"], "second")
    assert [item["stage"] for item in sent] == ["WAITING_IDLE", "INSTALLING"]
    assert all(item["device_id"] == second["device_id"] for item in sent)
    assert sent[0]["update_id"] == sent[1]["update_id"]
    updater.flush(tmp_path, url, first["device_id"], "first")
    updater.flush(tmp_path, url, first["device_id"], "first")
    assert len(sent) == 54
    assert all(item["device_id"] == first["device_id"] for item in sent[2:])
    assert sent[-1]["update_id"] != sent[0]["update_id"]
