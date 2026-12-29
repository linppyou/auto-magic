"""Public downloads use only a staged installer and require no session or device credentials."""

import hashlib
import json
import os

import pytest
from fastapi.testclient import TestClient

from server.db import Settings
from server.main import create_app

INFO = "/api/v1/downloads/client"
FILE = INFO + "/file"
PAYLOAD = b"MZ" + bytes(range(256)) * 512


@pytest.fixture()
def http(tmp_path):
    app = create_app(Settings("sqlite:///:memory:", tmp_path, tmp_path / "root.json"))
    with TestClient(app) as client:
        yield client


def stage(tmp_path, payload=PAYLOAD, version="1.0.0"):
    folder = tmp_path / "installers"
    folder.mkdir(exist_ok=True)
    digest = hashlib.sha256(payload).hexdigest()
    package = folder / (digest + ".exe")
    package.write_bytes(payload)
    pointer = folder / "current.json"
    pointer.write_text(json.dumps({"version": version, "sha256": digest}), encoding="utf-8")
    return package, pointer


def unavailable(http):
    assert http.get(INFO).status_code == 404
    assert http.head(FILE).status_code == 404
    assert http.get(FILE, headers={"Range": "bytes=0-4"}).status_code == 404


def test_public_installer_download(http, tmp_path):
    unavailable(http)
    package, _ = stage(tmp_path)
    assert http.get(INFO).json() == {
        "filename": "AutoMagic_Setup.exe",
        "size": len(PAYLOAD),
        "version": "1.0.0",
        "sha256": package.stem,
        "url": FILE,
    }
    head = http.head(FILE)
    assert head.status_code == 200 and head.content == b""
    assert head.headers["content-disposition"] == 'attachment; filename="AutoMagic_Setup.exe"'
    assert head.headers["accept-ranges"] == "bytes"
    assert int(head.headers["content-length"]) == len(PAYLOAD)
    assert head.headers["etag"] == f'"{package.stem}"'
    assert http.get(FILE).content == PAYLOAD
    partial = http.get(FILE, headers={"Range": "bytes=2-9"})
    assert partial.status_code == 206 and partial.content == PAYLOAD[2:10]
    assert partial.headers["content-range"] == f"bytes 2-9/{len(PAYLOAD)}"
    assert http.get(FILE, headers={"Range": "bytes=-16"}).content == PAYLOAD[-16:]
    assert http.get(FILE, headers={"Range": f"bytes={len(PAYLOAD)}-"}).status_code == 416
    assert http.post(FILE).status_code == 405
    assert http.get(f"/api/v1/updates/packages/{package.name}").status_code == 401
    for url in (f"/installers/{package.name}", "/installers/current.json", INFO + "/" + package.name):
        assert http.get(url).status_code == 404


def test_verification_rechecks_modified_files_and_pointer(http, tmp_path):
    package, pointer = stage(tmp_path)
    assert http.get(INFO).status_code == 200
    replacement = package.with_suffix(".tmp")
    replacement.write_bytes(PAYLOAD[:-1] + b"x")
    os.replace(replacement, package)
    unavailable(http)
    package.unlink()
    unavailable(http)
    package.mkdir()
    unavailable(http)
    stage(tmp_path, b"not an installer", "1.1.0")
    unavailable(http)
    package, pointer = stage(tmp_path, b"MZnew", "1.2.0")
    assert http.get(INFO).json()["version"] == "1.2.0"
    assert http.get(FILE).content == b"MZnew"
    for invalid in (
        "garbage",
        "[]",
        '{"version": "1.2.0"}',
        '{"version": "1.2.0", "sha256": "../outside"}',
        '{"version":"1.1.0","version":"1.2.0","sha256":"' + package.stem + '"}',
        json.dumps({"version": 10, "sha256": package.stem}),
        json.dumps({"version": "1.0", "sha256": package.stem}),
        json.dumps({"version": "1.2.0", "sha256": [], "file": "other.exe"}),
        json.dumps({"version": "1.2.0", "sha256": package.stem, "filename": "other.exe"}),
    ):
        pointer.write_text(invalid, encoding="utf-8")
        unavailable(http)


@pytest.mark.parametrize("entry", ["pointer", "installer", "directory"])
def test_symbolic_links_are_not_downloadable(http, tmp_path, entry):
    package, pointer = stage(tmp_path)
    path = {"pointer": pointer, "installer": package, "directory": package.parent}[entry]
    outside = tmp_path / "outside"
    path.rename(outside)
    try:
        path.symlink_to(outside, target_is_directory=entry == "directory")
    except OSError:
        pytest.skip("Platform does not permit symbolic links")
    unavailable(http)
