"""HubStudio setup uses only synthetic records and never opens a browser."""

import json
from types import SimpleNamespace

import httpx
import pytest

from client.hubstudio import api as hub
from client.hubstudio.api import EnvironmentDetails, HubError, LocalAPI

MARKER = "a" * 32
EMAIL = "operator@example.test"
OTP_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
PROXY = {
    "type": "Socks5",
    "host": "proxy.example.test",
    "port": 1080,
    "username": "synthetic-user",
    "password": "synthetic-proxy-value",
}


class TestHub:
    __test__ = False

    def __init__(self):
        self.env = None
        self.account = None
        self.writes = []
        self.groups = [{"tagCode": 4, "tagName": "Demo"}]
        self.team = "17"
        self.account_team = ""
        self.log = []
        self.break_on = ""
        self.accept = True
        self.after_create = {}

    def __call__(self, req):
        body = json.loads(req.content)
        endpoint = req.url.path.removeprefix("/api/v1/")
        assert req.url.host == "127.0.0.1"
        assert "authorization" not in req.headers
        self.log.append(endpoint)
        if endpoint == "env/list":
            data = {
                "list": [self.env] if self.env else [],
                "total": int(bool(self.env)),
                "groupCode": self.team,
            }
        elif endpoint == "group/list":
            data = self.groups
        elif endpoint == "account/list":
            assert body["accountName"] == EMAIL
            data = {"list": [self.account] if self.account else [], "total": int(bool(self.account))}
            if self.account_team:
                data["groupCode"] = self.account_team
        elif endpoint == "env/create":
            self.writes.append(body)
            if self.accept:
                self.env = {**body, "containerCode": 42, "accounts": []}
                self.env["proxyHost"] = self.env.pop("proxyServer")
                self.env.update(self.after_create)
            data = {"containerCode": 42}
        elif endpoint == "container/add-account":
            self.writes.append(body)
            if self.accept:
                self.env["accounts"] = [{"platformName": "Gmail", "accountName": EMAIL}]
                if self.account is None:
                    self.account = {"otpSecret": "", **body}
            data = True
        else:
            pytest.fail("Unexpected endpoint " + endpoint)
        if endpoint == self.break_on:
            raise httpx.ReadTimeout("SENSITIVE")
        return httpx.Response(200, json={"code": 0, "data": data})


@pytest.fixture
def setup(monkeypatch):
    fake = TestHub()
    api = LocalAPI(transport=httpx.MockTransport(fake))
    monkeypatch.setattr(hub, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: None))
    progress = []

    def prepare(**kwargs):
        return api.provision_environment(
            email=EMAIL,
            marker=MARKER,
            proxy=kwargs.pop("proxy", PROXY),
            checkpoint=lambda phase, code: progress.append((phase, code)),
            **kwargs,
        )

    return fake, api, progress, prepare


def test_create_verify_bind_and_resume(setup):
    fake, api, progress, prepare = setup
    password = "synthetic-mail-value"
    assert api.list_groups() == ["Demo"]
    assert prepare(password=password, group="Demo") == "42"
    assert progress == [("creating", ""), ("created", "42"), ("binding", "42"), ("ready", "42")]
    assert api.groups["42"] == "17"
    create, bind = fake.writes
    assert create == {
        "proxyTypeName": "Socks5",
        "proxyServer": PROXY["host"],
        "proxyPort": 1080,
        "tagName": "Demo",
        "proxyAccount": PROXY["username"],
        "proxyPassword": PROXY["password"],
        "containerName": EMAIL,
        "remark": "Auto Magic · " + MARKER,
        "labels": [],
        "asDynamicType": 0,
    }
    assert bind == {
        "accountName": EMAIL,
        "name": EMAIL,
        "siteName": "Gmail",
        "accountPassword": password,
        "containerCode": 42,
    }
    assert prepare(password=password, group="Demo", code="42", pending="binding") == "42"
    assert len(fake.writes) == 2
    assert EnvironmentDetails.from_api(fake.env).remark == ""
    assert all(value not in repr(progress) for value in [password, PROXY["password"], EMAIL, MARKER])


@pytest.mark.parametrize("tag", [None, "", "未分组", "Ungrouped"])
def test_email_only_does_not_write_credentials(setup, tag):
    fake, _, progress, prepare = setup
    fake.after_create = {"tagName": tag}
    assert prepare(name="New profile", proxy={"type": "HTTP", "host": "192.0.2.1", "port": 8080}) == "42"
    assert progress[-1] == ("manual", "42")
    assert "container/add-account" not in fake.log and len(fake.writes) == 1
    assert fake.env["containerName"] == "New profile"
    assert EnvironmentDetails.from_api(fake.env).remark == EMAIL
    assert "proxyPassword" not in fake.env


def test_equivalent_ipv6_format_on_verification(setup):
    fake, _, progress, prepare = setup
    fake.after_create = {"proxyHost": "[2001:0db8::1]"}
    assert prepare(proxy={"type": "HTTPS", "host": "2001:db8::1", "port": 443}) == "42"
    assert progress[-1] == ("manual", "42")


@pytest.mark.parametrize("endpoint", ["env/create", "container/add-account"])
def test_lost_reply_recovered_by_readback(setup, endpoint):
    fake, _, progress, prepare = setup
    fake.break_on = endpoint
    assert prepare(password="test") == "42"
    assert progress[-1] == ("ready", "42")
    assert fake.log.count(endpoint) == 1


def test_unacknowledged_create_never_repeats(setup):
    fake, _, progress, prepare = setup
    fake.break_on = "env/create"
    fake.accept = False
    with pytest.raises(HubError, match="待核对") as failure:
        prepare(password="test")
    assert "SENSITIVE" not in str(failure.value)
    assert progress == [("creating", "")]
    fake.break_on = ""
    with pytest.raises(HubError, match="待核对"):
        prepare(pending="creating")
    assert len(fake.writes) == 1


def test_unacknowledged_binding_never_repeats(setup):
    fake, _, progress, prepare = setup
    prepare()
    fake.break_on = "container/add-account"
    fake.accept = False
    with pytest.raises(HubError, match="Gmail 关联"):
        prepare(password="test", code="42", pending="created")
    assert progress[-1] == ("binding", "42")
    with pytest.raises(HubError, match="Gmail 关联"):
        prepare(password="test", code="42", pending="binding")
    assert fake.log.count("env/create") == fake.log.count("container/add-account") == 1


def test_namesake_or_team_change_never_adopted(setup):
    fake, _, _, prepare = setup
    assert prepare() == "42"
    assert prepare(pending="creating") == "42"
    fake.team = "other"
    with pytest.raises(HubError, match="团队"):
        prepare(code="42", pending="created", team="17")
    fake.env["remark"] = "unrelated"
    with pytest.raises(HubError, match="同名"):
        prepare()
    assert len(fake.writes) == 1


@pytest.mark.parametrize(
    "changed",
    [
        {"tagName": "Other"},
        {"proxyHost": "192.0.2.2"},
        {"proxyPort": 9050},
        {"proxyTypeName": "HTTPS"},
        {"proxyAccount": "different"},
        {"proxyPassword": "different"},
        {"containerCode": 84},
        {"accounts": [{"platformName": "Gmail", "accountName": "different@example.test"}]},
    ],
)
def test_mismatch_stops_before_gmail_binding(setup, changed):
    fake, _, progress, prepare = setup
    fake.after_create = changed
    with pytest.raises(HubError):
        prepare(password="test")
    assert progress[-1] == ("created", "42")
    assert len(fake.writes) == 1


def test_inaccessible_group_fails_before_creation(setup):
    fake, _, _, prepare = setup
    with pytest.raises(HubError, match="分组"):
        prepare(group="Nonexistent")
    assert not fake.writes


@pytest.mark.parametrize(
    "extra",
    [{"otpSecret": "<hidden>"}, {"otpSecret": None}, {}, {"otpSecret": "", "accountPassword": None}],
)
def test_never_overwrites_unknown_or_unreadable_accounts(setup, extra):
    fake, _, progress, prepare = setup
    fake.account = {
        "siteName": "Gmail",
        "accountName": EMAIL,
        "name": "friendly",
        "accountPassword": "test",
        **extra,
    }
    assert prepare(password="test") == "42"
    assert progress[-1] == ("manual", "42")
    assert len(fake.writes) == 1 and "otpSecret" not in fake.writes[0]


def test_existing_gmail_keeps_display_name_and_fails_on_conflict(setup):
    fake, _, progress, prepare = setup
    fake.account = {
        "siteName": "Gmail",
        "accountName": EMAIL,
        "name": "friendly",
        "accountPassword": "test",
        "otpSecret": "",
    }
    with pytest.raises(HubError, match="不一致"):
        prepare(password="different")
    assert not fake.writes and not progress
    assert prepare(password="test") == "42"
    assert fake.writes[-1]["name"] == "friendly" and "otpSecret" not in fake.writes[-1]


def test_new_gmail_association_saves_otp_secret_with_hubstudio(setup):
    fake, api, progress, prepare = setup
    assert prepare(password="test", otp_secret=OTP_SECRET) == "42"
    assert progress[-1] == ("ready", "42")
    assert "otpSecret" not in fake.writes[0]
    assert fake.writes[1]["otpSecret"] == OTP_SECRET
    credentials = api.gmail_credentials("42", EMAIL, "17")
    assert credentials.password == "test" and credentials.otp_secret == OTP_SECRET
    assert OTP_SECRET not in repr(credentials) and OTP_SECRET not in repr(progress)


def test_saved_otp_can_associate_without_reentering_credentials(setup):
    fake, api, progress, prepare = setup
    fake.account = {
        "siteName": "Gmail",
        "accountName": EMAIL,
        "name": "friendly",
        "accountPassword": "test",
        "otpSecret": OTP_SECRET,
    }
    assert prepare() == "42"
    assert progress[-1] == ("ready", "42")
    assert fake.writes[-1]["otpSecret"] == OTP_SECRET
    assert api.gmail_credentials("42", EMAIL, "17").otp_secret == OTP_SECRET


def test_supplied_otp_does_not_replace_a_saved_secret(setup):
    fake, _, _, prepare = setup
    fake.account = {
        "siteName": "Gmail",
        "accountName": EMAIL,
        "name": "friendly",
        "accountPassword": "test",
        "otpSecret": OTP_SECRET,
    }
    other_secret = "H" + OTP_SECRET[1:]
    with pytest.raises(HubError, match="两步验证设置与任务不一致") as failure:
        prepare(otp_secret=other_secret)
    assert not fake.writes
    assert OTP_SECRET not in str(failure.value) and other_secret not in str(failure.value)


def test_supplied_otp_does_not_change_existing_shared_record(setup):
    fake, api, _, prepare = setup
    fake.account = {
        "siteName": "Gmail",
        "accountName": EMAIL,
        "name": "friendly",
        "accountPassword": "test",
        "otpSecret": "",
    }
    assert prepare(otp_secret=OTP_SECRET) == "42"
    assert "otpSecret" not in fake.writes[-1]
    assert api.gmail_credentials("42", EMAIL, "17").otp_secret == ""


def test_optional_lookup_preserves_team_validation_before_creation(setup):
    fake, _, _, prepare = setup
    fake.account_team = "18"
    with pytest.raises(HubError, match="团队"):
        prepare()
    assert not fake.writes


def test_gmail_credentials_require_one_matching_environment_account(setup):
    fake, api, _, prepare = setup
    assert prepare(password="test", otp_secret=OTP_SECRET) == "42"
    account_reads = fake.log.count("account/list")
    fake.env["accounts"].append({"platformName": "Gmail", "accountName": "other@example.test"})
    assert api.gmail_credentials("42", EMAIL, "17") is None
    assert fake.log.count("account/list") == account_reads
    with pytest.raises(HubError, match="团队"):
        api.gmail_credentials("42", EMAIL, "18")
    assert fake.log.count("account/list") == account_reads


def test_bound_gmail_otp_can_be_read_without_password(setup):
    fake, api, _, prepare = setup
    assert prepare(password="test", otp_secret=OTP_SECRET) == "42"
    fake.account["accountPassword"] = None
    credentials = api.gmail_credentials("42", EMAIL, "17")
    assert not credentials.password and credentials.otp_secret == OTP_SECRET
