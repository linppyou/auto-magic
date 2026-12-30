"""Local API for a shared desktop or command-line environment controller."""

import re
import time
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from ipaddress import ip_address
from pathlib import Path
from threading import Lock

import httpx

from ..google_otp import normalize_otp_secret
from ..reporting import origin
from ..storage import ClientError, HubSettings

_PROVISION_MARKER = re.compile(r"^Auto Magic · [0-9a-f]{32}$", re.MULTILINE)
_ENVIRONMENT_PAGE_SIZE = 200
_DISPLAY_PAGE_SIZE = 100
_MINIMUM_PAGE_SIZE = 50
ENVIRONMENT_PAGE_SIZE = 20
_ENVIRONMENT_FILTERS = {
    "name": "containerName",
    "id": "containerCodes",
    "serial": "serialNumbers",
    "remark": "remark",
    "ip": "ipAddress",
}
_REQUEST_TIMEOUT = "Hubstudio 请求超时，请在本机核实后刷新。"


@dataclass(frozen=True)
class Status:
    code: str = ""
    pid: int | None = None


@dataclass(frozen=True)
class EnvironmentDetails:
    """Display-only fields from env/list, kept in memory for the current team."""

    serial: str = ""
    group: str = ""
    labels: tuple[str, ...] = ()
    remark: str = ""
    core: str = ""
    system: str = ""
    proxy_type: str = ""
    ip: str = ""
    location: str = ""
    opened: str = ""
    created: str = ""

    @classmethod
    def from_api(cls, item: dict):
        def text(key, limit=100):
            value = item.get(key)
            return value.strip()[:limit] if isinstance(value, str) else ""

        labels = item.get("labels")
        if not isinstance(labels, list):
            labels = []
        try:
            ip = str(ip_address(text("lastUsedIp")))
        except ValueError:
            ip = ""
        places = [text("lastCountry"), text("lastRegion"), text("lastCity")]
        agent = text("ua", 512)
        # Android also includes Linux, and mobile Apple agents can include Mac OS X.
        platforms = ("Android", "iPhone", "iPad", "Windows", "Mac OS X", "Linux")
        system = next((name for name in platforms if name in agent), "")
        return cls(
            serial=_id(item.get("serialNumber"))[:32],
            group=text("tagName"),
            labels=tuple(
                label.strip()[:80] for label in labels if isinstance(label, str) and label.strip()
            ),
            remark=_PROVISION_MARKER.sub("", text("remark", 2048)).strip(),
            core=_id(item.get("coreVersion"))[:32],
            system="macOS" if system == "Mac OS X" else system,
            proxy_type=text("proxyTypeName"),
            ip=ip,
            location=" · ".join(dict.fromkeys(filter(None, places))),
            opened=text("openTime", 32),
            created=text("createTime", 32),
        )


@dataclass(frozen=True)
class Row:
    code: str
    name: str
    state: str
    reason: str
    action: str = ""
    details: EnvironmentDetails = field(default_factory=EnvironmentDetails, repr=False)
    team: str = field(default="", repr=False)


@dataclass(frozen=True)
class EnvironmentPage:
    rows: list[Row]
    total: int
    page: int
    team: str = ""
    size: int = ENVIRONMENT_PAGE_SIZE


@dataclass(frozen=True, repr=False)
class GmailCredentials:
    password: str
    otp_secret: str


class HubError(ClientError):
    pass


class HubTeamChanged(HubError):
    pass


class HubReadTimeout(HubError):
    pass


class RateLimited(HubError):
    pass


class RefreshCancelled(ClientError):
    pass


def check_refresh_cancelled(cancel: Callable[[], bool] | None):
    if cancel is not None and cancel():
        raise RefreshCancelled("已取消刷新 Hubstudio 环境。")


def _id(value) -> str:
    return str(value) if type(value) in (int, str) else ""


def _positive(value) -> int | None:
    try:
        number = int(_id(value))
        return number if number > 0 else None
    except ValueError:
        return None


AUTH_REQUIRED = "请在 Hubstudio 官方客户端登录，并启用当前账号可用的本地 API 后刷新。"
AUTH_MESSAGES = ("登录", "login", "token", "密钥", "auth", "鉴权", "认证", "api key", "apikey")


def _check_result(code: str, result: dict):
    if code == "0":
        return
    message = str(result.get("msg") or result.get("message") or result.get("statusMsg") or "").casefold()
    if code == "429" or any(s in message for s in ("频繁", "频率", "限流", "rate limit")):
        raise RateLimited("Hubstudio 接口限流，稍后会自动重试。")
    if code in ("401", "403") or any(s in message for s in AUTH_MESSAGES):
        raise HubError(AUTH_REQUIRED)
    raise HubError("Hubstudio 拒绝请求，请检查团队、权限和环境状态。")


def _group(data: dict, expected: str = "") -> str:
    # Not all Local API versions include a team ID. If one is supplied, don't
    # allow a change of team to silently reassign an existing browser hold.
    actual = _id(data.get("groupCode"))
    if actual and expected and actual != expected:
        raise HubTeamChanged("Hubstudio 团队已切换，请刷新后重试。")
    return actual or expected


class LocalAPI:
    """Keep per-method pacing even when a user refreshes repeatedly."""

    def __init__(self, config: HubSettings | None = None, *, transport=None, list_timeout=30):
        self.config = config or HubSettings()
        self.address = origin(self.config.address, local=True)
        self.groups: dict[str, str] = {}
        self.details: dict[str, EnvironmentDetails] = {}
        self._transport = transport
        self.list_timeout = list_timeout
        self._next: dict[str, float] = {}
        self._backoff: dict[str, int] = {}
        self._pacing = Lock()
        self._status_lock = Lock()

    def _request(
        self, path: str, body: dict, *, timeout=8, guard: Callable[[], bool] | None = None, cancel=None
    ) -> dict:
        with self._pacing:
            check_refresh_cancelled(cancel)
            delay = self._next.get(path, 0) - time.monotonic()
            if delay > 0.65:
                raise RateLimited("Hubstudio 接口限流，稍后会自动重试。")
            if delay > 0:
                time.sleep(delay)
            check_refresh_cancelled(cancel)
            self._next[path] = time.monotonic() + 0.62
        headers = {"Accept-Language": "zh-CN"}
        try:
            with httpx.Client(timeout=timeout, trust_env=False, transport=self._transport) as client:
                if guard is not None and not guard():
                    raise HubError("浏览器进程已变化，已阻止关闭。请在 Hubstudio 核实。")
                response = client.post(
                    f"{self.address}/api/v1/{path}",
                    json=body,
                    headers=headers,
                )
            if response.status_code in (401, 403):
                raise HubError(AUTH_REQUIRED)
            if response.status_code == 429:
                raise RateLimited("Hubstudio 接口限流，稍后会自动重试。")
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError
            data = result.get("data")
            _check_result(_id(result.get("code")), result)
            if path == "group/list" and isinstance(data, list):
                data = {"list": data}
            elif path == "container/add-account" and data is True:
                data = {}
            if not isinstance(data, dict):
                raise ValueError
            _check_result(_id(data.get("statusCode", 0)), data)
            with self._pacing:
                if self._next[path] <= time.monotonic() + 0.65:
                    self._backoff.pop(path, None)
            return data
        except RateLimited:
            with self._pacing:
                self._backoff[path] = min(60, self._backoff.get(path, 5) * 2)
                self._next[path] = time.monotonic() + self._backoff[path]
            raise
        except httpx.ReadTimeout:
            raise HubReadTimeout(_REQUEST_TIMEOUT) from None
        except httpx.TimeoutException:
            raise HubError(_REQUEST_TIMEOUT) from None
        except httpx.HTTPError:
            raise HubError(
                "无法连接 Hubstudio，请在官方客户端登录并开启本地 API（端口 6873）。"
            ) from None
        except ValueError:
            raise HubError("Hubstudio 响应格式不正确，请检查接口版本。") from None

    def list_environments(
        self,
        *,
        progress: Callable[[str], None] | None = None,
        cancel: Callable[[], bool] | None = None,
        preview: Callable[[list[Row]], None] | None = None,
        display_only: bool = False,
    ) -> dict[str, str]:
        """Replace name and display caches only after all pages have succeeded."""
        visible: dict[str, str] = {}
        details: dict[str, EnvironmentDetails] = {}
        total = None
        team = ""
        pending_rows: list[Row] = []
        page = 1
        size = _DISPLAY_PAGE_SIZE if display_only else _ENVIRONMENT_PAGE_SIZE
        aligned = True
        strict_paging = False
        retrying = False
        repeated_page = False
        while True:
            check_refresh_cancelled(cancel)
            if progress is not None:
                pages = (total + size - 1) // size if strict_paging and total is not None else None
                suffix = f"{page}/{pages} 页" if pages else f"第 {page} 页"
                activity = "上一请求超时，正在重试" if retrying else "正在读取"
                progress(
                    f"{activity} Hubstudio 环境列表（{suffix}，每页 {size} 条，已读取 {len(visible)} 个环境）…"
                )
            try:
                data = self._request(
                    "env/list", {"current": page, "size": size}, timeout=self.list_timeout, cancel=cancel
                )
            except HubReadTimeout:
                check_refresh_cancelled(cancel)
                smaller = size // 2
                if size > _MINIMUM_PAGE_SIZE and aligned and len(visible) % smaller == 0:
                    size = smaller
                    page = len(visible) // size + 1
                    strict_paging = True
                elif repeated_page:
                    raise HubReadTimeout(
                        f"Hubstudio 环境列表第 {page} 页请求超时，重试后仍未返回。请检查本机 Hubstudio 后刷新。"
                    ) from None
                else:
                    repeated_page = True
                retrying = True
                continue
            check_refresh_cancelled(cancel)
            team = _group(data, team)
            if "total" in data:
                count = _id(data["total"])
                if not count.isascii() or not count.isdecimal():
                    raise HubError("Hubstudio 环境列表总数无效。")
                reported = int(count)
                if total is not None and total != reported:
                    raise HubError("Hubstudio 环境列表分页总数变化，请刷新后重试。")
                total = reported
            rows = data.get("list")
            if not isinstance(rows, list) or len(rows) > size:
                raise HubError("Hubstudio 未返回有效的环境列表。")
            if total is not None:
                remaining = total - len(visible)
                if (
                    len(rows) > remaining
                    or (not rows and remaining)
                    or (strict_paging and len(rows) != min(size, remaining))
                ):
                    raise HubError("Hubstudio 环境列表分页不完整，请刷新后重试。")
            for item in rows:
                if not isinstance(item, dict) or not (code := _id(item.get("containerCode"))):
                    raise HubError("环境列表缺少有效的环境 ID。")
                if code in visible:
                    raise HubError("环境列表分页内容重复，请刷新并确认接口版本。")
                team = _group(item, team)
                details[code] = EnvironmentDetails.from_api(item)
                name = item.get("containerName")
                visible[code] = name[:150] if isinstance(name, str) and name else code
                if preview is not None:
                    pending_rows.append(
                        Row(code, visible[code], "待核对", "等待核对浏览器状态", details=details[code])
                    )
            if preview is not None and rows:
                preview(pending_rows.copy())
            if (total is not None and len(visible) == total) or (total is None and len(rows) < size):
                break
            aligned = aligned and len(rows) == size
            strict_paging = strict_paging or (aligned and total is not None)
            page += 1
            retrying = repeated_page = False
        check_refresh_cancelled(cancel)
        self.groups = dict.fromkeys(visible, team)
        self.details = details
        return visible

    def environment_page(
        self,
        page: int = 1,
        *,
        field: str = "name",
        query: str = "",
        group: str | None = None,
        cancel=None,
    ) -> EnvironmentPage:
        if type(page) is not int or page < 1:
            raise HubError("请选择有效的环境列表页码。")
        if not isinstance(field, str) or field not in _ENVIRONMENT_FILTERS or not isinstance(query, str):
            raise HubError("请选择有效的环境查询方式。")
        if group is not None and not isinstance(group, str):
            raise HubError("请选择有效的环境分组。")
        text = query.strip()
        group = group.strip() if group else None
        body = {"current": page, "size": ENVIRONMENT_PAGE_SIZE}
        if text:
            if field == "serial":
                try:
                    if not text.isascii() or not text.isdecimal():
                        raise ValueError
                    value = [int(text)]
                except ValueError:
                    raise HubError("请输入数字环境序号。") from None
            elif field == "id":
                value = [text]
            else:
                value = text
            body[_ENVIRONMENT_FILTERS[field]] = value
        if group:
            body["tagNames"] = [group]
        data = self._request("env/list", body, timeout=self.list_timeout, cancel=cancel)
        check_refresh_cancelled(cancel)

        rows = data.get("list")
        count = _id(data.get("total"))
        if not isinstance(rows, list) or not count.isascii() or not count.isdecimal():
            raise HubError("Hubstudio 未返回有效的环境分页结果。")
        try:
            total = int(count)
        except ValueError:
            raise HubError("Hubstudio 未返回有效的环境分页结果。") from None
        expected = max(0, min(ENVIRONMENT_PAGE_SIZE, total - (page - 1) * ENVIRONMENT_PAGE_SIZE))
        if len(rows) != expected or (field == "id" and text and total > 1):
            raise HubError("Hubstudio 环境分页结果不完整，请刷新后重试。")

        team = _group(data)
        seen = set()
        result = []
        for item in rows:
            if (
                not isinstance(item, dict)
                or not (code := _id(item.get("containerCode")))
                or code in seen
            ):
                raise HubError("环境分页包含无效或重复的环境 ID。")
            if text and (
                (field == "id" and code != text)
                or (field == "serial" and _id(item.get("serialNumber")) != str(value[0]))
            ):
                raise HubError("Hubstudio 环境与查询条件不一致。")
            if group and (not isinstance(item.get("tagName"), str) or item["tagName"].strip() != group):
                raise HubError("Hubstudio 环境与所选分组不一致。")
            seen.add(code)
            team = _group(item, team)
            name = item.get("containerName")
            name = name[:150] if isinstance(name, str) and name else code
            result.append(
                Row(
                    code, name, "待核对", "等待核对浏览器状态", details=EnvironmentDetails.from_api(item)
                )
            )
        return EnvironmentPage([replace(row, team=team) for row in result], total, page, team)

    def _environment_record(self, code: str, expected_team: str, *, resume=False) -> tuple[dict, str]:
        if not code:
            raise HubError("缺少目标环境编号。")
        data = self._request(
            "env/list",
            {"containerCodes": [code], "current": 1, "size": 5},
            timeout=min(self.list_timeout, 8) if resume else self.list_timeout,
        )
        rows = data.get("list")
        if rows == []:
            raise HubError("未找到目标环境授权，请检查权限和 Hubstudio 团队后刷新。")
        if (
            not isinstance(rows, list)
            or len(rows) != 1
            or not isinstance(rows[0], dict)
            or _id(rows[0].get("containerCode")) != code
            or ("total" in data and _id(data["total"]) != "1")
        ):
            raise HubError("无法唯一确认所选环境的权限，请核对完整的环境查询结果和团队。")
        team = _group(rows[0], _group(data))
        if expected_team and (team or resume) and team != expected_team:
            raise HubError("Hubstudio 团队已切换或无法确认原团队，请刷新后重试。")
        return rows[0], team or expected_team

    def environment(self, code: str, expected_team: str, *, resume: bool = False) -> tuple[str, str]:
        """A filtered lookup is never a replacement for the full environment list."""
        row, team = self._environment_record(code, expected_team, resume=resume)
        name = row.get("containerName")
        return name[:150] if isinstance(name, str) and name else code, team

    def authorize_environment(self, code: str, expected_team: str) -> str:
        return self.environment(code, expected_team)[1]

    def _pages(self, endpoint: str, team: str, **filters) -> Iterator[tuple[list[dict], str]]:
        count = 0
        for page in range(1, 101):
            data = self._request(
                endpoint, {**filters, "current": page, "size": 200}, timeout=self.list_timeout
            )
            team = _group(data, team)
            rows = data.get("list")
            total = _id(data.get("total"))
            if not isinstance(rows, list) or ("total" in data and not total.isdecimal()):
                raise HubError("Hubstudio 未返回完整的查询结果。")
            for row in rows:
                if not isinstance(row, dict):
                    raise HubError("Hubstudio 返回的记录格式不正确。")
                team = _group(row, team)
            yield rows, team
            count += len(rows)
            if total:
                if count == int(total):
                    return
                if count > int(total) or not rows:
                    break
            elif len(rows) < 200:
                return
        raise HubError("Hubstudio 查询结果不完整，请刷新后重试。")

    def _gmail_account(self, email: str, team: str) -> tuple[dict | None, str]:
        account = None
        for rows, team in self._pages("account/list", team, accountName=email):
            for row in rows:
                if (
                    str(row.get("siteName") or "").casefold() != "gmail"
                    or str(row.get("accountName") or "").casefold() != email.casefold()
                ):
                    continue
                if account is not None:
                    raise HubError("Hubstudio 有多条相同的 Gmail 记录，请先核对。")
                account = row
        return account, team

    def gmail_credentials(
        self, code: str, email: str, expected_team: str = ""
    ) -> GmailCredentials | None:
        """Read only the Gmail account associated with this authorized environment."""
        if not email:
            return None
        environment, team = self._environment_record(code, expected_team)
        accounts = environment.get("accounts")
        if not isinstance(accounts, list) or not all(isinstance(row, dict) for row in accounts):
            return None
        associated = [
            str(row.get("accountName") or "").casefold()
            for row in accounts
            if str(row.get("platformName") or row.get("siteName") or "").casefold() == "gmail"
        ]
        if associated != [email.casefold()]:
            return None
        account, _ = self._gmail_account(email, team)
        if account is None:
            return None
        password, saved = account.get("accountPassword"), account.get("otpSecret")
        if not isinstance(saved, str):
            return None
        secret = normalize_otp_secret(saved)
        if saved and not secret:
            return None
        password = password if isinstance(password, str) else ""
        if not password and not secret:
            return None
        return GmailCredentials(password, secret)

    def list_groups(self) -> list[str]:
        rows = self._request("group/list", {}).get("list")
        if not isinstance(rows, list):
            raise HubError("Hubstudio 未返回环境分组列表。")
        return [
            row["tagName"].strip()
            for row in rows
            if isinstance(row, dict) and isinstance(row.get("tagName"), str) and row["tagName"].strip()
        ]

    def provision_environment(
        self,
        *,
        email: str,
        proxy: dict,
        marker: str,
        checkpoint: Callable[[str, str], None],
        password: str = "",
        otp_secret: str = "",
        name: str = "",
        group: str = "",
        code: str = "",
        pending: str = "",
        team: str = "",
        trace: Callable = nullcontext,
    ) -> str:
        """Create once, then reconcile the exact task-owned environment on retry."""
        from .provision import Provision

        return Provision(
            self,
            email=email,
            proxy=proxy,
            marker=marker,
            checkpoint=checkpoint,
            password=password,
            otp_secret=otp_secret,
            name=name or email,
            group=group,
            team=team,
            trace=trace,
        ).run(code, pending)

    def statuses(self, codes, *, cancel=None, expected_team: str | None = None) -> dict[str, Status]:
        # Worker ownership checks can overlap a slow browser/start call.
        # Keep status requests on one shared rate limit across all workers.
        with self._status_lock:
            return self._statuses(codes, cancel=cancel, expected_team=expected_team)

    def _statuses(self, codes, *, cancel=None, expected_team: str | None = None) -> dict[str, Status]:
        codes = list(dict.fromkeys(codes))
        status = {}
        for start in range(0, len(codes), 200):
            batch = codes[start : start + 200]
            data = self._request(
                "browser/all-browser-status", {self.config.status_field: batch}, cancel=cancel
            )
            check_refresh_cancelled(cancel)
            items = data.get("containers")
            if not isinstance(items, list):
                raise HubError("无法识别环境状态，请核对 Hubstudio 状态接口。")
            if expected_team is not None:
                expected_team = _group(data, expected_team)
            for item in items:
                if not isinstance(item, dict):
                    continue
                code = _id(item.get("containerCode"))
                if code in batch:
                    if expected_team is None:
                        _group(item, _group(data, self.groups.get(code, "")))
                    else:
                        expected_team = _group(item, expected_team)
                    # Duplicate rows are ambiguous even if one appears actionable.
                    status[code] = (
                        Status()
                        if code in status
                        else Status(_id(item.get("status")), _positive(item.get("pid")))
                    )
        return {code: status.get(code, Status()) for code in codes}

    def display_statuses(self, codes, held, *, cancel=None) -> dict[str, Status]:
        codes = tuple(codes)
        if not codes:
            return {}
        with self._status_lock:
            opened = self._opened_statuses(set(codes), cancel)
            if opened is None:
                return self._statuses(codes, cancel=cancel)
            exact = self._statuses((code for code in codes if code in held), cancel=cancel)
        # Open-only snapshots accelerate presentation. A hold can only be
        # reconciled using an exact status, even when absent from the snapshot.
        closed = Status(self.config.closed)
        return {code: exact.get(code, opened.get(code, closed)) for code in codes}

    def _opened_statuses(self, scope: set[str], cancel) -> dict[str, Status] | None:
        try:
            data = self._request("browser/all-browser-status", {}, cancel=cancel)
        except RateLimited:
            raise
        except HubError as exc:
            if str(exc) == AUTH_REQUIRED:
                raise
            return None
        check_refresh_cancelled(cancel)
        rows = data.get("containers")
        if not isinstance(rows, list) or ("total" in data and _id(data["total"]) != str(len(rows))):
            return None
        team = _group(data, next((self.groups[code] for code in scope if self.groups.get(code)), ""))
        opened = {}
        for item in rows:
            if not isinstance(item, dict) or not (code := _id(item.get("containerCode"))):
                return None
            if code not in scope:
                continue
            status = _id(item.get("status"))
            if code in opened or status not in {self.config.opened, "1", "2"}:
                return None
            team = _group(item, team)
            opened[code] = Status(status, _positive(item.get("pid")))
        return opened

    def start(self, code: str, marker: str, *, extension: Path | None = None) -> int | None:
        args = [marker]
        body = {"containerCode": code, "args": args}
        if extension is not None:
            args.append(f"--load-extension={extension}")
            body["isWebDriverReadOnlyMode"] = True
        data = self._request("browser/start", body, timeout=150 if extension else 60)
        _group(data, self.groups.get(code, ""))
        if _id(data.get("containerCode")) != code:
            raise HubError("启动结果与目标环境不符，请在 Hubstudio 核实并刷新。")
        return _positive(data.get("debuggingPort"))

    def stop(self, code: str, *, guard: Callable[[], bool]) -> None:
        data = self._request("browser/stop", {"containerCode": code}, timeout=20, guard=guard)
        _group(data, self.groups.get(code, ""))
        if _id(data.get("containerCode", code)) != code:
            raise HubError("关闭结果与目标环境不符，请在 Hubstudio 核实并刷新。")
