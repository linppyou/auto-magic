"""Environment choice is exclusive and consistent across the Ads entry points."""

import json
from dataclasses import asdict
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from client import ads_inputs as inputs
from client.storage import ClientError


def new_task(**settings):
    return {
        "task_id": "sample-01",
        "mode": "create",
        "params": {"email": "Operator@example.test", "website_url": "example.test"},
        "new_environment": {"proxy": "192.0.2.1:1080", **settings},
    }


def workbook_bytes(book):
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def test_existing_task_roundtrip_keeps_old_constructor_and_no_creation():
    request = inputs.AdsRequest(
        "sample", "0012", "check", "", {"email": "", "cid": "1234567890"}, {"actions": []}
    )
    old_payload = asdict(request)
    del old_payload["new_environment"]
    assert inputs.parse_request(old_payload) == request
    assert inputs.parse_request(asdict(request)) == request
    assert not request.new_environment
    with pytest.raises(ClientError, match="只能选择"):
        inputs.parse_request(dict(new_task(), environment="0012"))
    with pytest.raises(ClientError, match="目标环境"):
        inputs.parse_request(dict(old_payload, environment=""))


@pytest.mark.parametrize("mode", ["create", "resume", "check"])
def test_new_environment_normalization_and_private_roundtrip(mode):
    raw = new_task(
        proxy="pRoXy.example.test:1080:demo:proxy:pass:word",
        proxy_type="SOCKS5",
        group="  Group A  ",
        email_password=" mail-example ",
        otp_secret="jbsw y3dp ehpk 3pxp",
    )
    raw["mode"] = mode
    if mode == "check":
        del raw["params"]["website_url"]
    [request] = inputs.parse_json_tasks(json.dumps(raw))
    assert not request.environment
    assert request.new_environment == {
        "name": "operator@example.test",
        "group": "Group A",
        "proxy_type": "Socks5",
        "proxy_host": "proxy.example.test",
        "proxy_port": 1080,
        "proxy_username": "demo",
        "proxy_password": "proxy:pass:word",
        "email_password": " mail-example ",
        "otp_secret": "JBSWY3DPEHPK3PXP",
    }
    assert inputs.parse_request(asdict(request)) == request
    assert "proxy" not in repr(request)
    assert "mail-example" not in repr(request)
    assert "JBSWY3DPEHPK3PXP" not in repr(request)
    assert "example.test" not in repr(request)
    assert not set(request.new_environment).intersection(request.params)
    if mode == "check":
        with pytest.raises(ClientError, match="仅检查"):
            inputs.parse_request(dict(raw, authorization={"actions": ["settings"]}))


def test_new_environment_accepts_an_otp_secret_without_a_password():
    request = inputs.parse_request(new_task(otp_secret="JBSWY3DPEHPK3PXP"))
    assert request.new_environment["otp_secret"] == "JBSWY3DPEHPK3PXP"
    assert request.new_environment["email_password"] == ""


def test_proxy_shortcut_with_separate_credentials_and_ipv6():
    assert inputs.parse_proxy("host:123:user: pass \r\n")["proxy_password"] == " pass "
    with pytest.raises(ClientError, match="IPv6"):
        inputs.parse_proxy("2001:1234:1234:1234:1234:1234:1234:1234")
    raw = new_task(proxy="[2001:db8::2]:65535", proxy_username="demo", proxy_password=" leading ")
    info = inputs.parse_request(raw).new_environment
    assert info["proxy_type"] == "Socks5"
    assert info["proxy_host"] == "2001:db8::2"
    assert info["proxy_port"] == 65535
    assert info["proxy_password"] == " leading "
    assert inputs.parse_proxy("192.0.2.1:1") == {
        "proxy_host": "192.0.2.1",
        "proxy_port": 1,
        "proxy_username": "",
        "proxy_password": "",
    }
    raw["new_environment"] = {
        "proxy_host": " proxy.example.test ",
        "proxy_port": 8080,
        "proxy_type": "https",
    }
    parsed = inputs.parse_request(raw)
    assert parsed.new_environment["proxy_type"] == "HTTPS"
    assert parsed.new_environment["proxy_host"] == "proxy.example.test"


@pytest.mark.parametrize(
    "settings",
    [
        {"proxy": "192.0.2.1:0"},
        {"proxy": "192.0.2.1:65536"},
        {"proxy": "192.0.2.1:-1"},
        {"proxy_host": "192.0.2.1", "proxy_port": True},
        {"proxy": "  "},
        {"proxy": "999.0.0.1:123"},
        {"proxy": "https://proxy.example.test:443"},
        {"proxy": "user@example.test:80"},
        {"proxy": "bad..example.test:80"},
        {"proxy": "proxy:443:user"},
        {"proxy": "host:213::hidden-test-value"},
        {"proxy": "proxy:443", "proxy_host": "proxy"},
        {"proxy": "proxy:443", "proxy_port": 443},
        {"proxy": "proxy:443:name:hidden-test-value", "proxy_username": "other"},
        {"proxy": "proxy:443", "proxy_username": "test"},
        {"proxy": "proxy:443", "proxy_password": "hidden-test-value"},
        {"proxy": "proxy:443", "proxy_type": "direct"},
        {"proxy": "proxy:443", "name": "x" * 61},
        {"proxy": "proxy:443", "group": "x" * 49},
        {"proxy": "proxy:443", "group": "a/b"},
        {"proxy": "proxy:443", "email_password": 123},
        {"proxy": "proxy:443", "email_password": "hidden-test-value\nother"},
        {"proxy": "proxy:443", "otp_secret": "hidden-test-value"},
        {"proxy": "proxy:443", "otp_secret": "123456"},
        {"proxy": "proxy:443", "otp_secret": 123456},
        {"proxy": "proxy:443", "extra": "hidden-test-value"},
        [],
        None,
    ],
)
def test_invalid_new_environment_rejected_without_echoing_input(settings):
    with pytest.raises(ClientError) as exc:
        inputs.parse_request(dict(new_task(), new_environment=settings))
    assert "hidden-test-value" not in str(exc.value)


def test_new_environment_needs_email_even_when_checking_by_cid():
    with pytest.raises(ClientError, match="邮箱"):
        inputs.parse_request(dict(new_task(), params={"cid": "1234567890"}, mode="check"))


def test_batch_import_rejects_duplicate_provisioning():
    first = new_task(name="Office")
    second = dict(new_task(name="Other"), task_id="sample-02")
    with pytest.raises(ClientError, match="邮箱重复"):
        inputs.parse_json_tasks(json.dumps([first, second]))
    second["params"]["email"] = "second@example.test"
    second["new_environment"]["name"] = "office"
    with pytest.raises(ClientError, match="名称重复"):
        inputs.parse_json_tasks(json.dumps([first, second]))


def test_old_template_preserves_column_positions_and_rejects_extra_cells():
    book = Workbook()
    sheet = book.active
    sheet.append(list(inputs._LEGACY_COLUMNS.values()))
    row = ["legacy", "0017", "首次开户", "operator@example.test", "", "example.test", "test-name"]
    sheet.append(row)
    [parsed] = inputs.load_sheet_bytes(workbook_bytes(book))
    assert parsed.environment == "0017"
    assert parsed.params["billing"]["name"] == "test-name"
    assert not parsed.new_environment
    sheet.cell(2, len(inputs._LEGACY_COLUMNS) + 1, "192.0.2.25:8080")
    with pytest.raises(ClientError, match="多出"):
        inputs.load_sheet_bytes(workbook_bytes(book))


def test_new_template_supports_mixed_sources_and_reports_exact_line(tmp_path):
    path = tmp_path / "input.xlsx"
    inputs.write_template(path)
    book = load_workbook(path)
    sheet = book.active
    sheet.append(["old", "002", "仅检查状态", "", "123-456-7890"])
    values = {
        "任务编号": "demo",
        "任务模式": "首次开户",
        "Google 邮箱": "operator@example.test",
        "网站地址": "example.test",
        "代理主机": "192.0.2.25",
        "代理端口": 8080,
        "代理账号": "demo",
        "代理密码": " proxy-example ",
        "邮箱密码": " mail-example ",
        "Google 2FA 密钥": "jbsw y3dp ehpk 3pxp",
        "代理类型": "HTTP",
        "新环境分组": "Test",
        "新环境名称": "Demo",
    }
    sheet.append([values.get(cell.value) for cell in sheet[1]])
    old, new = inputs.load_sheet_bytes(workbook_bytes(book))
    assert old.environment == "002"
    assert not old.new_environment
    assert new.new_environment == {
        "name": "Demo",
        "group": "Test",
        "proxy_type": "HTTP",
        "proxy_host": "192.0.2.25",
        "proxy_port": 8080,
        "proxy_username": "demo",
        "proxy_password": " proxy-example ",
        "email_password": " mail-example ",
        "otp_secret": "JBSWY3DPEHPK3PXP",
    }
    sheet.append([])
    sheet.append(
        [
            "other",
            "",
            "首次开户",
            "Operator@example.test",
            "",
            "example.test",
            "",
            "",
            "",
            "",
            "192.0.2.25:8080",
        ]
    )
    with pytest.raises(ClientError, match="第 5 行.*邮箱重复"):
        inputs.load_sheet_bytes(workbook_bytes(book))
