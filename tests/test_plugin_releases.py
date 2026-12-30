"""Exercise signed plugin publication without a real browser or release service."""

import json
import stat
from zipfile import ZipFile, ZipInfo

import pytest
import test_server
from securesystemslib.signer import CryptoSigner
from test_server import device_login, login, package_files
from tuf.api.metadata import Metadata, Root, Snapshot, Targets, Timestamp

from contracts.plugin_release import (
    MAX_PACKAGE_BYTES,
    PROTOCOL,
    artifact_name,
    validate_plugin_archive,
    verify_plugin_bundle,
)
from contracts.release import verify_bundle
from deploy.automa.package import VERSION as BROWSER_VERSION
from deploy.automa.package import manifest
from deploy.release import main, sign_plugin

ADMIN = "/api/v1/admin/plugins/automa/releases"
FEED = "/api/v1/plugins/automa"
system = test_server.system


def _archive(path, version, extra_entries=()):
    config = manifest(
        {
            "name": "Automa",
            "version": BROWSER_VERSION,
            "manifest_version": 3,
            "minimum_chrome_version": "109",
            "action": {},
            "background": {"service_worker": "background.bundle.js"},
            "sandbox": {},
            "icons": {},
        }
    )
    config["version_name"] = f"{BROWSER_VERSION} / Auto Magic {version}"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(config))
        for name in ("auto-magic.html", "ads-bridge.js", "background.bundle.js", *extra_entries):
            archive.writestr(name, b"plugin fixture")


def _files(keys, version="0.3.18", revision=1, min_client="1.0.31", max_client=None, protocol=PROTOCOL):
    package = keys.parent / artifact_name(version)
    _archive(package, version)
    metadata = sign_plugin(keys, package, version, revision, min_client, max_client, protocol=protocol)
    return {"package": (package.name, package.read_bytes()), "metadata": ("metadata.json", metadata)}


def _publish(http, files):
    return http.post(ADMIN, files=files, data={"changelog": " 商家资料页兼容性 "})


def _get(http, device, path="/check", *, client="1.0.31", protocol=PROTOCOL):
    return http.get(
        FEED + path, headers=device[1], params={"client_version": client, "protocol": protocol}
    )


def test_plugin_release_feed_chooses_latest_compatible_on_each_platform(system):
    http, _, _, keys = system
    windows = device_login(system)
    mac = device_login(system, "bob", platform="macos", arch="arm64")
    assert http.get(FEED + "/check").status_code == 401
    assert _get(http, windows).json() == {"metadata": None, "changelog": None}
    assert _get(http, windows, client="1.31").status_code == 422
    assert _get(http, windows, protocol=0).status_code == 422
    oldest = _files(keys, max_client="1.0.31")
    latest = _files(keys, "0.3.19", 2, "1.0.32")
    newer_protocol = _files(keys, "0.3.20", 3, "1.0.32", protocol=PROTOCOL + 1)
    login(http, "alice")
    assert _publish(http, oldest).status_code == 403
    login(http)
    for files in (oldest, latest, newer_protocol):
        reply = _publish(http, files)
        assert reply.status_code == 200, reply.text
    assert http.get(ADMIN).json()["total"] == 3
    for device, client, protocol, expected in (
        (windows, "1.0.31", PROTOCOL, oldest),
        (mac, "1.0.32", PROTOCOL, latest),
        (mac, "1.0.32", PROTOCOL + 1, newer_protocol),
    ):
        artifact, data = expected["package"]
        reply = _get(http, device, client=client, protocol=protocol)
        assert reply.json() == {
            "metadata": json.loads(expected["metadata"][1]),
            "changelog": "商家资料页兼容性",
        }
        archive = _get(http, device, f"/packages/{artifact}", client=client, protocol=protocol)
        assert archive.headers["content-type"] == "application/zip"
        assert archive.content == data
    assert _get(http, windows, f"/packages/{latest['package'][0]}").status_code == 404
    assert _get(http, windows, client="1.0.30").json()["metadata"] is None
    assert _get(http, mac, protocol=7).json()["metadata"] is None


def test_plugin_release_immutable_and_scoped_to_its_signature(system):
    http, _, _, keys = system
    files = _files(keys)
    unauthorized = http.post(ADMIN, headers={"Content-Type": "multipart/form-data"}, content=b"invalid")
    assert unauthorized.status_code == 401
    login(http)
    assert http.post(ADMIN, headers={"Content-Length": str(2 * MAX_PACKAGE_BYTES)}).status_code == 413
    assert _publish(http, package_files(keys)).status_code == 422
    name, data = files["package"]
    assert _publish(http, {**files, "package": (name, data + b"invalid")}).status_code == 422
    assert _publish(http, files).status_code == 200
    assert _publish(http, files).status_code == 200
    assert _publish(http, _files(keys, "0.3.18", 2)).status_code == 409
    assert _publish(http, _files(keys, "0.3.17", 2)).status_code == 409
    assert _publish(http, _files(keys, "0.3.19", 1)).status_code == 409
    with pytest.raises(ValueError, match="签名"):
        verify_bundle(files["metadata"][1], None, keys / "root.json")
    assert http.get(ADMIN).json()["total"] == 1


def test_installed_plugin_may_outlive_metadata_but_requires_pinned_root(system, monkeypatch):
    http, _, _, keys = system
    device = device_login(system)
    files = _files(keys)
    name, _ = files["package"]
    signed = files["metadata"][1]
    archive, root = keys.parent / name, keys / "root.json"
    login(http)
    assert _publish(http, files).is_success
    for role in (Timestamp, Snapshot, Targets):
        monkeypatch.setattr(role, "is_expired", lambda *_: True)
    assert _get(http, device).status_code == 503
    assert _get(http, device, f"/packages/{name}").status_code == 503
    with pytest.raises(ValueError, match="有效期"):
        verify_plugin_bundle(signed, archive, root)
    assert verify_plugin_bundle(signed, archive, root, allow_expired=True)["version"] == "0.3.18"
    tampered = json.loads(signed)
    targets = Metadata.from_bytes(tampered["targets"].encode())
    targets.sign(CryptoSigner.generate_ed25519())
    tampered["targets"] = targets.to_bytes().decode()
    with pytest.raises(ValueError, match="签名"):
        verify_plugin_bundle(json.dumps(tampered).encode(), archive, root, allow_expired=True)
    monkeypatch.setattr(Root, "is_expired", lambda *_: True)
    with pytest.raises(ValueError, match="有效期"):
        verify_plugin_bundle(signed, archive, root, allow_expired=True)


@pytest.mark.parametrize(
    "members",
    [
        ("../outside",),
        ("folder\\file",),
        ("CON",),
        ("file ",),
        ("a", "A"),
        ("a/one", "A/two"),
        ("a", "a/b"),
        ("é", "e\u0301"),
    ],
)
def test_portable_plugin_archive_rejects_collisions_and_unsafe_paths(tmp_path, members):
    package = tmp_path / "plugin.zip"
    _archive(package, "0.3.18", members)
    with ZipFile(package) as archive, pytest.raises(ValueError, match="路径"):
        validate_plugin_archive(archive)


def test_portable_plugin_archive_rejects_zip_links(tmp_path):
    package = tmp_path / "plugin.zip"
    member = ZipInfo("link")
    member.create_system = 3
    member.external_attr = (stat.S_IFLNK | 0o777) << 16
    _archive(package, "0.3.18", [member])
    with ZipFile(package) as archive, pytest.raises(ValueError, match="路径"):
        validate_plugin_archive(archive)


def test_plugin_build_cli_outputs_signed_pair_without_overwriting(system, monkeypatch):
    _, _, _, keys = system
    source, output = keys.parent / "source.zip", keys.parent / "dist"
    _archive(source, "0.3.18")
    monkeypatch.setattr(
        "sys.argv",
        [
            "release",
            "--keys",
            str(keys),
            "build-plugin",
            "--package",
            str(source),
            "--output",
            str(output),
            "--version",
            "0.3.18",
            "--revision",
            "1",
            "--min-client",
            "1.0.31",
            "--max-client",
            "1.0.32",
        ],
    )
    main()
    package = output / artifact_name("0.3.18")
    metadata = package.with_suffix(".json").read_bytes()
    fields = verify_plugin_bundle(metadata, package, keys / "root.json")
    assert fields["max_client"] == "1.0.32"
    assert fields["min_client"] == "1.0.31"
    with pytest.raises(FileExistsError):
        main()
    assert package.read_bytes() == source.read_bytes()
    assert package.with_suffix(".json").read_bytes() == metadata
