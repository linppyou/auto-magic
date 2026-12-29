"""Update trust, file safety, interruption and retry behavior."""

import json
import shutil
from uuid import uuid4
from zipfile import ZipFile

import httpx
import pytest

from client import storage, updater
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
