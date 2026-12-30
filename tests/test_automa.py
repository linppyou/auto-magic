"""Offline packaging, scope and read-only fixture contracts. No browser or network download."""

import hashlib
import io
import json
import zipfile

import httpx
import pytest

from deploy.automa import package
from deploy.automa.fixture import form_html, serve


def test_preview_permissions_and_graph():
    config = package.manifest(
        {
            "name": "Automa",
            "version": "1.29.12",
            "manifest_version": 3,
            "minimum_chrome_version": "116",
            "icons": {},
            "action": {},
            "background": {},
            "sandbox": {},
            "host_permissions": ["<all_urls>"],
            "permissions": ["debugger", "proxy"],
            "optional_permissions": ["cookies"],
            "externally_connectable": {"matches": ["<all_urls>"]},
        }
    )
    assert set(config["permissions"]) == {"storage", "webNavigation", "alarms", "offscreen"}
    assert not {"host_permissions", "optional_permissions", "externally_connectable"} & config.keys()
    assert "connect-src 'self'" in config["content_security_policy"]["extension_pages"]
    (
        script,
        gmail_script,
        login_script,
        ads_menu_script,
        ads_language_script,
        ads_campaign_script,
        signup_script,
        payment_script,
        api_setup,
        api_access,
    ) = config["content_scripts"]
    assert api_setup["js"] == ["ads-context.js", "ads-api-setup.js"]
    assert api_access["js"] == ["ads-context.js", "ads-cloud.js"]
    assert not api_setup["all_frames"] and not api_access["all_frames"]
    assert len(api_access["matches"]) == 3 and len(api_setup["matches"]) == 2
    assert all(
        url.startswith(("https://ads.google.com/aw/", "https://console.cloud.google.com/"))
        and url.count("*") == 1
        and url.endswith("*")
        and not url.endswith("/*")
        for entry in (api_access, api_setup)
        for url in entry["matches"]
    )
    assert script["include_globs"] == [package.URL, package.WEB_URL]
    assert not script["all_frames"] and "<all_urls>" not in str(script)
    assert gmail_script["matches"] == ["https://mail.google.com/mail/*"]
    assert not gmail_script["all_frames"]
    assert login_script["matches"] == [
        "https://accounts.google.com/v2/signin/*",
        "https://accounts.google.com/v3/signin/*",
        "https://accounts.google.com/signin/*",
    ]
    assert not login_script["all_frames"] and login_script["js"] == ["google-login.js"]
    assert ads_menu_script["matches"] == [
        "https://ogs.google.com/u/*/widget/app*",
        "https://ogs.google.com/widget/app*",
    ]
    assert ads_menu_script["all_frames"]
    assert ads_language_script["matches"] == ["https://ads.google.com/aw/preferences*"]
    assert not ads_language_script["all_frames"]
    assert ads_campaign_script["matches"] == [
        "https://ads.google.com/aw/campaigns*",
        "https://ads.google.com/aw/overview*",
        "https://ads.google.com/aw/accountoverview*",
    ]
    assert not ads_campaign_script["all_frames"]
    assert ads_campaign_script["js"] == ["adsCampaign.bundle.js", "adsOnboarding.bundle.js"]
    assert signup_script["js"] == ["adsSignup.bundle.js"]
    assert not signup_script["all_frames"]
    assert "https://ads.google.com/aw/signup/*" in signup_script["matches"]
    assert "https://ads.google.com/aw/policy/account*" in signup_script["matches"]
    assert payment_script["matches"] == ["https://pay.google.com/*", "https://payments.google.com/*"]
    assert payment_script["all_frames"] and payment_script["js"] == ["adsSignup.bundle.js"]
    workflow = json.loads(package.WORKFLOW.read_bytes())
    nodes = workflow["drawflow"]["nodes"]
    assert [x["label"] for x in nodes] == ["trigger", "new-tab", "forms", "forms"]
    assert nodes[0]["data"]["type"] == "manual"
    assert nodes[1]["data"]["url"] == package.URL and not nodes[1]["data"]["updatePrevTab"]
    assert [x["data"]["selector"] for x in nodes[2:]] == [
        "#am-preview #business_key",
        "#am-preview #display_name",
    ]
    settings = workflow["settings"]
    assert not settings["saveLog"] and not settings["reuseLastState"]
    assert settings["onError"] == "stop-workflow" and not settings["restartTimes"]
    assert not settings.get("events")
    for a, b, edge in zip(nodes[:-1], nodes[1:], workflow["drawflow"]["edges"], strict=True):
        assert edge["sourceHandle"] == a["id"] + "-output-1" and edge["target"] == b["id"]


def test_package_is_deterministic_and_tampering_fails_before_extract(tmp_path):
    archive = tmp_path / "test.zip"
    files = {
        "manifest.json": json.dumps(
            {"name": package.NAME, "version_name": f"{package.VERSION} / Auto Magic {package.REVISION}"}
        ).encode(),
        package.WORKFLOW.name: package.WORKFLOW.read_bytes(),
        "dir/example.js": b"example",
    }
    package.write_zip(archive, files)
    raw = archive.read_bytes()
    package.write_zip(archive, dict(reversed(list(files.items()))))
    assert archive.read_bytes() == raw
    digest = archive.with_suffix(".zip.sha256").read_text().split()[0]
    root = tmp_path / "extension"
    with pytest.raises(ValueError, match="校验失败"):
        package.extract(raw + b"tamper", root, digest)
    assert not root.exists()
    with pytest.raises(ValueError, match="官方"):
        package.download(archive, "https://invalid.test/", package.SOURCE_HASH)
    with pytest.raises(ValueError, match="官方"):
        package.extract(raw, root, digest, native=True)
    package.extract(raw, root, digest)
    assert (root / "dir/example.js").read_bytes() == b"example"
    package.extract(raw, root, digest)
    (root / "dir/example.js").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="内容不匹配"):
        package.extract(raw, root, digest)
    (root / "stray.js").write_bytes(b"unexpected")
    with pytest.raises(ValueError, match="清单不一致"):
        package.extract(raw, root, digest)


@pytest.mark.parametrize(
    "name", ["../outside", "C:/outside", r"..\outside", "//share/name", "nested/../../outside"]
)
def test_no_archive_traversal(tmp_path, name):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "name": package.NAME,
                    "version_name": f"{package.VERSION} / Auto Magic {package.REVISION}",
                }
            ),
        )
        archive.writestr(package.WORKFLOW.name, package.WORKFLOW.read_bytes())
        archive.writestr(name, "no")
    data = buf.getvalue()
    with pytest.raises(ValueError, match="文件名"):
        package.extract(data, tmp_path / "ext", hashlib.sha256(data).hexdigest())
    assert not (tmp_path / "ext").exists()


def test_read_only_fixture_rejects_wrong_host_extra_paths_and_submits():
    with serve(0) as site, httpx.Client(trust_env=False) as client:
        origin = f"http://127.0.0.1:{site.server_port}"
        url = origin + package.PREVIEW
        response = client.get(url)
        assert response.content == form_html()
        assert b"<form" not in response.content and b"contentScript.bundle.js" not in response.content
        assert "form-action 'none'" in response.headers["Content-Security-Policy"]
        assert client.get(url, headers={"Host": "outside.test"}).status_code == 403
        assert client.get(origin + "/other").status_code == 404
        assert site.writes == 0
        assert client.post(url).status_code == 405 and site.writes == 1
