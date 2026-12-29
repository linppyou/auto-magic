"""Local API for a shared desktop or command-line environment controller."""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from ipaddress import ip_address
from pathlib import Path
from threading import Lock

import httpx

from ..reporting import origin
from ..storage import ClientError, HubSettings

_PROVISION_MARKER = re.compile(r"^Auto Magic · [0-9a-f]{32}$", re.MULTILINE)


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


class HubError(ClientError):
    pass


class RateLimited(HubError):
    pass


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
        raise HubError("Hubstudio 团队已切换，请刷新后重试。")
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
        self._status_lock = Lock()

    def _request(
        self, path: str, body: dict, *, timeout=8, guard: Callable[[], bool] | None = None
    ) -> dict:
        delay = self._next.get(path, 0) - time.monotonic()
        if delay > 0.65:
            raise RateLimited("Hubstudio 接口限流，稍后会自动重试。")
        if delay > 0:
            time.sleep(delay)
        headers = {"Accept-Language": "zh-CN"}
        self._next[path] = time.monotonic() + 0.62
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
            self._backoff.pop(path, None)
            return data
        except RateLimited:
            self._backoff[path] = min(60, self._backoff.get(path, 5) * 2)
            self._next[path] = time.monotonic() + self._backoff[path]
            raise
        except httpx.TimeoutException:
            raise HubError("Hubstudio 请求超时，请在本机核实后刷新。") from None
        except httpx.HTTPError:
            raise HubError(
                "无法连接 Hubstudio，请在官方客户端登录并开启本地 API（端口 6873）。"
            ) from None
        except ValueError:
            raise HubError("Hubstudio 响应格式不正确，请检查接口版本。") from None

    def list_environments(self) -> dict[str, str]:
        """Replace name and display caches only after all pages have succeeded."""
        visible: dict[str, str] = {}
        groups: dict[str, str] = {}
        details: dict[str, EnvironmentDetails] = {}
        page = 1
        while True:
            data = self._request("env/list", {"current": page, "size": 200}, timeout=self.list_timeout)
            rows = data.get("list")
            if not isinstance(rows, list):
                raise HubError("Hubstudio 未返回有效的环境列表。")
            for item in rows:
                if not isinstance(item, dict) or not (code := _id(item.get("containerCode"))):
                    raise HubError("环境列表缺少有效的环境 ID。")
                if code in visible:
                    raise HubError("环境列表分页内容重复，请刷新并确认接口版本。")
                groups[code] = _group(item, _group(data))
                details[code] = EnvironmentDetails.from_api(item)
                name = item.get("containerName")
                visible[code] = name[:150] if isinstance(name, str) and name else code
            total = _positive(data.get("total"))
            if not rows or (total and len(visible) >= total) or (not total and len(rows) < 200):
                break
            page += 1
        self.groups = groups
        self.details = details
        return visible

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
        name: str = "",
        group: str = "",
        code: str = "",
        pending: str = "",
        team: str = "",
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
            name=name or email,
            group=group,
            team=team,
        ).run(code, pending)

    def statuses(self, codes) -> dict[str, Status]:
        # Worker ownership checks can overlap a slow browser/start call.
        # Keep status requests on one shared rate limit across all workers.
        with self._status_lock:
            return self._statuses(codes)

    def _statuses(self, codes) -> dict[str, Status]:
        codes = list(dict.fromkeys(codes))
        status = {}
        for start in range(0, len(codes), 200):
            batch = codes[start : start + 200]
            data = self._request("browser/all-browser-status", {self.config.status_field: batch})
            items = data.get("containers")
            if not isinstance(items, list):
                raise HubError("无法识别环境状态，请核对 Hubstudio 状态接口。")
            for item in items:
                if not isinstance(item, dict):
                    continue
                code = _id(item.get("containerCode"))
                if code in batch:
                    _group(item, _group(data, self.groups.get(code, "")))
                    # Duplicate rows are ambiguous even if one appears actionable.
                    status[code] = (
                        Status()
                        if code in status
                        else Status(_id(item.get("status")), _positive(item.get("pid")))
                    )
        return {code: status.get(code, Status()) for code in codes}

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
