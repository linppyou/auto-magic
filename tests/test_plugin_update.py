import json
import os
import shutil
from contextlib import closing, nullcontext
from dataclasses import replace
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
import pytest
from test_plugin_releases import _archive
from tuf.api.metadata import Timestamp

from client import ads_browser, storage
from client.version import APP_VERSION
from client.workflows import bundle, plugin_update
from contracts.plugin_release import PROTOCOL
from deploy.release import initialize, sign_plugin

VERSION_PREFIX, BUNDLED_PATCH = bundle.VERSION.rsplit(".", 1)
FIRST_UPDATE = f"{VERSION_PREFIX}.{int(BUNDLED_PATCH) + 1}"
SECOND_UPDATE = f"{VERSION_PREFIX}.{int(BUNDLED_PATCH) + 2}"


@pytest.fixture
def feed(tmp_path, monkeypatch):
    root = tmp_path / "client"
    storage.initialize(root)
    initial = storage.profile(root)
    profile = replace(
        initial, server_url="https://plugins.example.test", member="member", token_ref="ref"
    )
    storage.save_profile(root, profile, previous=initial)
    keys = tmp_path / "keys"
    initialize(keys)
    shutil.copyfile(keys / "root.json", root / "root.json")
    state = SimpleNamespace(
        root=root, payload=None, package=None, calls=[], before_download=lambda: None
    )

    def publish(version, revision, *, protocol=PROTOCOL, real=False):
        archive = tmp_path / f"automa-{version}.zip"
        if real:
            with (
                ZipFile(bundle.archive_path()) as bundled,
                ZipFile(archive, "w", compression=ZIP_DEFLATED) as release,
            ):
                for info in bundled.infolist():
                    data = bundled.read(info)
                    if info.filename == "manifest.json":
                        manifest = json.loads(data)
                        manifest["version_name"] = f"{manifest['version']} / Auto Magic {version}"
                        data = json.dumps(manifest).encode()
                    release.writestr(info, data)
        else:
            _archive(archive, version)
        state.payload = json.loads(
            sign_plugin(keys, archive, version, revision, APP_VERSION, protocol=protocol)
        )
        state.package = archive

    def request(req):
        assert req.headers["Authorization"] == "Bearer assumed-device-token"
        assert req.url.copy_with(query=None).path.startswith("/api/v1/plugins/automa/")
        assert req.url.params["client_version"] == APP_VERSION
        assert req.url.params["protocol"] == str(PROTOCOL)
        state.calls.append(req.url.path)
        if req.url.path.endswith("/check"):
            return httpx.Response(200, json={"metadata": state.payload, "changelog": "测试"})
        assert req.url.path.endswith(f"/packages/{state.package.name}")
        state.before_download()
        return httpx.Response(200, content=state.package.read_bytes())

    client = httpx.Client
    monkeypatch.setattr(plugin_update.reporting, "credentials", lambda _: "assumed-device-token")
    monkeypatch.setattr(
        plugin_update.httpx,
        "Client",
        lambda **kwargs: client(transport=httpx.MockTransport(request), **kwargs),
    )
    state.publish = publish
    state.sync = lambda: plugin_update.sync(root)
    return state


def test_update_keeps_the_plugin_of_an_owned_browser(feed, monkeypatch):
    assert feed.sync() == (bundle.VERSION, False)
    feed.publish(FIRST_UPDATE, 1)
    assert feed.sync() == (FIRST_UPDATE, True)
    original = bundle.active(feed.root)
    assert feed.sync() == (FIRST_UPDATE, False)
    assert sum("/packages/" in path for path in feed.calls) == 1
    marker = "--auto-magic-instance=test"
    hold = storage.Hold("team", "10", marker, "OWNED", 123, 1.0)
    storage.set_hold(feed.root, hold)

    feed.publish(SECOND_UPDATE, 2)
    assert feed.sync() == (SECOND_UPDATE, True)
    latest = bundle.active(feed.root)
    assert latest.path != original.path and bundle.active_version(feed.root) == SECOND_UPDATE
    assert storage.holds(feed.root) == {"10": hold}

    process = SimpleNamespace(
        cmdline=lambda: [marker, f"--load-extension={original.path}"],
        net_connections=lambda **_: [
            SimpleNamespace(status="listen", laddr=SimpleNamespace(ip="127.0.0.1", port=9876))
        ],
    )
    monkeypatch.setattr(
        ads_browser, "process_identity", lambda pid, arg: 1.0 if (pid, arg) == (123, marker) else None
    )
    monkeypatch.setattr(
        ads_browser, "psutil", SimpleNamespace(Process=lambda _: process, CONN_LISTEN="listen")
    )
    monkeypatch.setattr(ads_browser, "_browser_endpoint", lambda port: f"endpoint:{port}")
    monkeypatch.setattr(ads_browser.Bridge, "_connect", lambda _: None)
    opened = []

    def open_session(code, *, extension, on_open, **_):
        opened.append(extension)
        new = replace(hold, container_code=code)
        storage.set_hold(feed.root, new)
        on_open()
        return new, 9877

    hub = SimpleNamespace(
        data_dir=feed.root,
        workflow=lambda code: nullcontext(),
        resume_port=lambda hold, recover, team: recover(),
        check_preview=lambda *a, **kw: None,
        _open=open_session,
    )
    with ads_browser.session(hub, "10", resume_marker=marker, require_existing=True) as (bridge, saved):
        assert saved == hold and bridge.port == 9876
        assert bridge.version_name == original.version_name
    assert not opened
    with ads_browser.session(hub, "11") as (bridge, saved):
        assert saved.container_code == "11" and bridge.version_name == latest.version_name
    assert opened == [latest.path]


def test_update_preserves_previous_selection_on_failure(feed):
    feed.publish(FIRST_UPDATE, 2)
    assert feed.sync() == (FIRST_UPDATE, True)
    old = bundle.active(feed.root)
    feed.publish(SECOND_UPDATE, 1)
    with pytest.raises(storage.ClientError, match="回退"):
        feed.sync()
    feed.publish(SECOND_UPDATE, 3, protocol=PROTOCOL + 1)
    with pytest.raises(storage.ClientError, match="不兼容"):
        feed.sync()

    feed.publish(SECOND_UPDATE, 3)
    good = feed.package.read_bytes()
    feed.package.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
    with pytest.raises(storage.ClientError, match="校验失败"):
        feed.sync()
    assert bundle.active(feed.root) == old
    assert not list(bundle.packages_dir(feed.root).glob(".download-*"))

    feed.package.write_bytes(good)
    profile = storage.profile(feed.root)
    feed.before_download = lambda: storage.save_profile(
        feed.root, replace(profile, member="", token_ref=""), previous=profile
    )
    with pytest.raises(storage.ClientError, match="登录已变化"):
        feed.sync()
    assert bundle.active(feed.root) == old


def test_cached_plugin_works_offline_and_rechecks_local_files(feed, monkeypatch):
    feed.publish(FIRST_UPDATE, 1)
    assert feed.sync() == (FIRST_UPDATE, True)
    cached = bundle.active(feed.root)
    monkeypatch.setattr(Timestamp, "is_expired", lambda *_: True)
    with pytest.raises(storage.ClientError, match="校验失败"):
        feed.sync()
    assert bundle.active(feed.root) == cached
    (cached.path / "ads-bridge.js").write_text("tampered", encoding="utf-8")
    with pytest.raises(storage.ClientError, match="校验失败"):
        bundle.for_running_browser(feed.root, str(cached.path))


def test_new_signed_release_can_recover_a_missing_old_archive(feed):
    feed.publish(FIRST_UPDATE, 2)
    assert feed.sync() == (FIRST_UPDATE, True)
    (bundle.active(feed.root).path.parent / "package.zip").unlink()
    with pytest.raises(storage.ClientError, match="校验失败"):
        bundle.active(feed.root)
    feed.publish(SECOND_UPDATE, 1)
    with pytest.raises(storage.ClientError, match="回退"):
        feed.sync()
    feed.publish(SECOND_UPDATE, 3)
    assert feed.sync() == (SECOND_UPDATE, True)
    assert bundle.active(feed.root).version == SECOND_UPDATE


@pytest.mark.skipif(
    os.environ.get("AM_TEST_AUTOMA") != "1", reason="requires local Chromium and built extension"
)
def test_new_signed_plugin_connects_to_a_real_chromium_bridge(feed, tmp_path):
    from playwright.sync_api import sync_playwright

    feed.publish(FIRST_UPDATE, 1, real=True)
    assert feed.sync() == (FIRST_UPDATE, True)
    plugin = bundle.active(feed.root)
    profile = tmp_path / "browser"
    with (
        sync_playwright() as pw,
        pw.chromium.launch_persistent_context(
            str(profile),
            channel="chromium",
            headless=True,
            args=[
                "--remote-debugging-port=0",
                f"--load-extension={plugin.path}",
                f"--disable-extensions-except={plugin.path}",
            ],
        ),
    ):
        port = int((profile / "DevToolsActivePort").read_text().splitlines()[0])
        with closing(ads_browser.Bridge(port, lambda: None, plugin.version_name)) as bridge:
            assert bridge.send("page", request={"action": "read"}) == {"error": "missing-tab"}
