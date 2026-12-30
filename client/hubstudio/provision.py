"""Create a local Hubstudio profile once and verify it before allowing browser launch."""

import re
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from ipaddress import ip_address

from ..google_otp import normalize_otp_secret
from .api import HubError, HubTeamChanged, LocalAPI, _group, _id

_ID = re.compile(r"[1-9][0-9]{0,31}")
_UNKNOWN = "创建结果待核对，请在 Hubstudio 查看新环境并从原任务继续。"
_LINK_PENDING = "Gmail 关联结果待核对，请在 Hubstudio 检查新环境后从原任务继续。"


def _tag(value) -> str:
    name = str(value or "").strip()
    return "" if name.casefold() in ("未分组", "ungrouped") else name


def _host(value) -> str:
    host = str(value or "").strip()
    try:
        return str(ip_address(host.removeprefix("[").removesuffix("]")))
    except ValueError:
        return host.removesuffix(".").casefold()


@dataclass(repr=False)
class Provision:
    api: LocalAPI
    email: str
    proxy: dict
    marker: str
    checkpoint: Callable[[str, str], None]
    password: str
    otp_secret: str
    name: str
    group: str
    team: str
    trace: Callable = nullcontext

    def _rows(self, endpoint: str, **filters) -> Iterator[dict]:
        # Hub's name filter may also return partial matches. Consume all pages
        # and only use exact matches, without retaining unrelated account data.
        for rows, self.team in self.api._pages(endpoint, self.team, **filters):
            yield from rows

    @property
    def signature(self):
        return f"Auto Magic · {self.marker}"

    def _matches_marker(self, row: dict) -> bool:
        return self.signature in str(row.get("remark") or "").splitlines()

    def _find_by_name(self) -> str:
        matches = [
            row
            for row in self._rows("env/list", containerName=self.name)
            if str(row.get("containerName", "")).strip().casefold() == self.name.casefold()
        ]
        if not matches:
            return ""
        if len(matches) != 1 or not self._matches_marker(matches[0]):
            raise HubError("已有同名环境，请选择现有环境或更换新环境名称。")
        code = _id(matches[0].get("containerCode"))
        if not _ID.fullmatch(code):
            raise HubError(_UNKNOWN)
        return code

    def _create(self) -> str:
        body = {
            "containerName": self.name,
            "remark": self.signature if self.name == self.email else f"{self.email}\n{self.signature}",
            "labels": [],
            "asDynamicType": 0,
            "proxyTypeName": self.proxy["type"],
            "proxyServer": self.proxy["host"],
            "proxyPort": self.proxy["port"],
        }
        if self.group:
            body["tagName"] = self.group
        if self.proxy.get("username"):
            body.update(proxyAccount=self.proxy["username"], proxyPassword=self.proxy["password"])
        self.checkpoint("creating", "")
        try:
            data = self.api._request("env/create", body, timeout=30)
        except HubError:
            data = {}
        self.team = _group(data, self.team)
        code = _id(data.get("containerCode"))
        if _ID.fullmatch(code):
            return code
        # A write can have committed even if its response was lost.
        code = self._find_by_name()
        if not code:
            raise HubError(_UNKNOWN)
        return code

    def _verify_environment(self, code: str) -> bool:
        rows = [
            row
            for row in self._rows("env/list", containerCodes=[code])
            if _id(row.get("containerCode")) == code
        ]
        if len(rows) != 1 or not self._matches_marker(rows[0]):
            raise HubError("无法核对原任务创建的环境，请检查 Hubstudio 团队与环境备注。")
        row = rows[0]
        if row.get("containerName") != self.name or _tag(row.get("tagName")) != self.group:
            raise HubError("环境名称或分组与创建任务不一致，请先核对。")
        proxy = self.proxy
        if (
            str(row.get("proxyTypeName", "")).casefold() != proxy["type"].casefold()
            or _host(row.get("proxyHost") or row.get("proxyServer")) != _host(proxy["host"])
            or _id(row.get("proxyPort")) != str(proxy["port"])
            or (row.get("proxyAccount") or "") != proxy.get("username", "")
            or (
                row.get("proxyPassword") is not None
                and row["proxyPassword"] != proxy.get("password", "")
            )
        ):
            raise HubError("新环境代理配置与任务不一致，请在 Hubstudio 核对。")
        accounts = row.get("accounts") or []
        if not isinstance(accounts, list) or not all(isinstance(item, dict) for item in accounts):
            raise HubError("无法核对环境关联账号。")
        gmail = [
            str(item.get("accountName") or "").casefold()
            for item in accounts
            if str(item.get("platformName") or item.get("siteName") or "").casefold() == "gmail"
        ]
        if gmail and gmail != [self.email.casefold()]:
            raise HubError("新环境中存在其他或重复的 Gmail 账号，请先核对。")
        self.api.groups[code] = self.team
        return bool(gmail)

    def _gmail_payload(self) -> dict | None:
        try:
            account, self.team = self.api._gmail_account(self.email, self.team)
        except HubError as exc:
            if self.password or self.otp_secret or isinstance(exc, HubTeamChanged):
                raise
            return None
        if account is None:
            if not self.password:
                return None
            payload = dict(
                siteName="Gmail", name=self.email, accountName=self.email, accountPassword=self.password
            )
            if self.otp_secret:
                payload["otpSecret"] = self.otp_secret
            return payload

        password, saved = account.get("accountPassword"), account.get("otpSecret")
        if not isinstance(password, str) or not password or not isinstance(saved, str):
            return None
        normalized = normalize_otp_secret(saved)
        if (saved and not normalized) or not isinstance(account.get("name"), str):
            return None
        if self.password and password != self.password:
            raise HubError("已有 Gmail 的资料与任务不一致，请先核对。")
        if self.otp_secret and normalized and normalized != self.otp_secret:
            raise HubError("已有 Gmail 的两步验证设置与任务不一致，请在 HubStudio 核对。")
        if not (self.password or self.otp_secret or normalized):
            return None

        # For an existing Gmail, send only the values already stored in HubStudio.
        payload = dict(
            siteName="Gmail",
            name=account["name"],
            accountName=account["accountName"],
            accountPassword=password,
        )
        if normalized:
            payload["otpSecret"] = saved
        return payload

    def run(self, code: str, pending: str) -> str:
        self.group = _tag(self.group)
        if not re.fullmatch("[0-9a-f]{32}", self.marker) or not self.email or not self.name:
            raise HubError("缺少有效的环境创建标识或邮箱。")
        if pending not in {"", "creating", "created", "binding", "ready", "manual"}:
            raise HubError("未知环境创建阶段，请核对原任务。")
        if self.otp_secret:
            self.otp_secret = normalize_otp_secret(self.otp_secret)
            if not self.otp_secret:
                raise HubError("请填写有效的 Google 两步验证密钥。")
        bind = pending != "manual"
        if code:
            if not _ID.fullmatch(code):
                raise HubError("待核对的环境 ID 无效。")
            self.team = _group({"groupCode": self.api.groups.get(code)}, self.team)
        else:
            if pending and pending != "creating":
                raise HubError(_UNKNOWN)
            if self.group and self.api.list_groups().count(self.group) != 1:
                raise HubError("所选分组不可用，请重新核对环境分组。")
            with self.trace("hub.lookup"):
                code = self._find_by_name()
            if not code and pending == "creating":
                raise HubError(_UNKNOWN)
            if not code:
                if bind:
                    with self.trace("hub.account"):
                        bind = self._gmail_payload() is not None
                with self.trace("hub.create"):
                    code = self._create()
            self.team = _group({"groupCode": self.api.groups.get(code)}, self.team)
            self.api.groups[code] = self.team
            self.checkpoint("created", code)

        with self.trace("hub.verify"):
            linked = self._verify_environment(code)
        if not linked and pending in {"binding", "ready"}:
            raise HubError(_LINK_PENDING)
        if not linked and bind:
            with self.trace("hub.account"):
                payload = self._gmail_payload()
            if payload is None:
                self.checkpoint("manual", code)
                return code
            self.checkpoint("binding", code)
            with self.trace("hub.bind"):
                try:
                    self.api._request(
                        "container/add-account", dict(payload, containerCode=int(code)), timeout=20
                    )
                except HubError:
                    pass
                linked = self._verify_environment(code)
                if not linked:
                    raise HubError(_LINK_PENDING)
        self.checkpoint("ready" if linked else "manual", code)
        return code
