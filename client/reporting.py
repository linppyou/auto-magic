"""Account login and per-device sessions. Never persist a user's password."""

import platform
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from contracts.tasks import Runtime

from . import storage
from .storage import ClientError, Profile, vault
from .version import APP_VERSION, UPDATER_VERSION

LOOPBACK = ("127.0.0.1", "::1", "localhost")


class TaskConflict(ClientError):
    """Only permanent event identity conflicts are isolated from retries."""


class TaskSchemaError(ClientError):
    """The server rejected the entire event batch before writing any rows."""


def origin(value: str, *, local=False) -> str:
    message = "请填写本机回环地址和端口。" if local else "请填写总控 HTTPS 根地址，勿附路径或参数。"
    try:
        url = urlsplit(value.strip())
        port = url.port
    except ValueError:
        raise ClientError(message) from None
    if (
        url.scheme not in ("https", "http")
        or not url.hostname
        or url.username is not None
        or url.fragment
        or url.path not in ("", "/")
        or url.query
        or port == 0
        or any(c.isspace() or c in "\\#?@" for c in url.netloc)
        or ((local or url.scheme == "http") and url.hostname not in LOOPBACK)
    ):
        raise ClientError(message)
    return f"{url.scheme}://{url.netloc}"


def initial_server() -> str:
    if getattr(sys, "frozen", False):
        try:
            path = Path(sys.executable).resolve().parents[2] / "server.txt"
            return origin(path.read_text("utf-8-sig"))
        except (OSError, UnicodeError, ClientError, IndexError):
            pass
    return ""


def machine_type() -> tuple[str, str]:
    if sys.platform == "darwin":
        return "macos", "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    return "windows", "x64"


def _identity(device_id: str) -> dict:
    system, arch = machine_type()
    return dict(
        device_id=device_id,
        app_version=APP_VERSION,
        updater_version=UPDATER_VERSION,
        platform=system,
        arch=arch,
    )


def _send(address: str, endpoint: str, payload: dict, token: str = "") -> dict:
    try:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        with httpx.Client(timeout=20 if endpoint == "login" else 10, trust_env=False) as client:
            response = client.post(
                f"{origin(address)}/api/v1/ingest/{endpoint}", json=payload, headers=headers
            )
        if response.status_code == 429:
            raise ClientError("请求过于频繁，请稍后重试。")
        if endpoint == "login":
            if response.status_code == 401:
                raise ClientError("账号或密码错误，或账号已停用。")
            if response.status_code == 403:
                raise ClientError("当前设备已被停用，请联系管理员。")
            if response.status_code == 409:
                raise ClientError("本机设备标识冲突，请联系管理员核实设备记录。")
            if response.status_code in (400, 422):
                raise ClientError("登录信息格式不正确，请检查账号和设备别名。")
            if response.status_code == 404:
                raise ClientError("未找到客户端登录接口，请检查总控地址。")
        if endpoint == "logout" and response.status_code in (204, 401, 403):
            return {}
        if endpoint == "task-events" and response.status_code == 409:
            raise TaskConflict("任务记录与总控冲突，需核实。")
        if endpoint == "task-events" and response.status_code == 422:
            raise TaskSchemaError("总控不支持这批任务事件，请检查总控版本。记录保留在本机等待补报。")
        if endpoint == "heartbeat" and response.status_code == 422 and "runtime" in payload:
            # A legacy service rejects unknown fields. Keep reporting presence during rollout.
            return _send(address, endpoint, {k: v for k, v in payload.items() if k != "runtime"}, token)
        if response.status_code in (401, 403):
            raise ClientError("登录已失效，请重新登录或联系管理员。")
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError
        return result
    except httpx.TimeoutException:
        raise ClientError("总控请求超时，请检查网络连接并稍后重试。") from None
    except httpx.HTTPStatusError as exc:
        raise ClientError(f"总控请求失败（HTTP {exc.response.status_code}），请稍后重试。") from None
    except httpx.HTTPError:
        raise ClientError("无法连接上报服务，请检查服务地址、证书或网络连接。") from None
    except ValueError:
        raise ClientError("上报服务响应格式不正确。") from None


def login(data_dir: Path, address: str, alias: str, username: str, password: str) -> Profile:
    address = origin(address)
    username, alias = username.strip(), alias.strip()
    if not alias or not username or not password:
        raise ClientError("请填写设备别名、账号和密码。")
    with storage.operation(data_dir):
        old = storage.profile(data_dir)
        if old.server_url and address != old.server_url:
            raise ClientError("此安装已登记，请使用原总控地址登录。")
        if old.token_ref and username != old.member:
            raise ClientError("切换账号前请先退出登录。")
        device_id = storage.login_identity(data_dir, address, username, old)
        vault.probe(address)
        # Only this request receives the password. The API rotates the per-device
        # session on every successful login, including recovery after credential loss.
        result = _send(
            address,
            "login",
            dict(
                _identity(device_id),
                installation_key=old.installation_key,
                alias=alias,
                username=username,
                password=password,
            ),
        )
        token = result.get("token")
        if (
            result.get("device_id") != device_id
            or result.get("member") != username
            or not isinstance(token, str)
            or not token
            or not token.isascii()
            or not token.isprintable()
        ):
            raise ClientError("登录结果与本机身份不匹配，请联系管理员。")
        try:
            public_id = str(UUID(str(result.get("installation_id", device_id))))
        except ValueError:
            raise ClientError("总控返回的设备标识无效。") from None
        ref = vault.write(address, token)
        new = Profile(device_id, alias, address, username, ref, old.installation_key, public_id)
        try:
            storage.save_profile(data_dir, new, previous=old)
        except Exception:
            vault.forget(address, ref)
            raise
        vault.forget(address, old.token_ref)
        return new


def logout(data_dir: Path) -> Profile:
    """Revoke only this device's session. Preserve identity, holds and update receipts."""
    with storage.operation(data_dir):
        old = storage.profile(data_dir)
        if not old.token_ref:
            return old
        _send(old.server_url, "logout", {"installation_key": old.installation_key}, credentials(old))
        new = replace(old, member="", token_ref="")
        storage.save_profile(data_dir, new, previous=old)
        vault.forget(old.server_url, old.token_ref)
        return new


def credentials(value: Profile) -> str:
    return vault.read(origin(value.server_url), value.token_ref)


def heartbeat(
    value: Profile, revision: int, runtime: Runtime | None = None, data_dir: Path | None = None
) -> datetime:
    payload = dict(_identity(value.device_id), last_policy_revision=revision)
    if runtime is not None:
        payload["runtime"] = runtime.model_dump(mode="json")
    if value.installation_key:
        payload["installation_key"] = value.installation_key
    result = _send(value.server_url, "heartbeat", payload, credentials(value))
    if data_dir and type(result.get("workflow_revision")) is int:
        from . import ads_catalog

        if storage.profile(data_dir) == value:
            try:
                ads_catalog.sync(data_dir, revision=result["workflow_revision"])
            except ClientError:
                # Retry an interrupted catalog update on the next heartbeat.
                pass
    try:
        return datetime.fromisoformat(result["received_at"]).astimezone()
    except (KeyError, TypeError, ValueError):
        raise ClientError("服务端没有返回有效的心跳时间。") from None


def task_events(value: Profile, events: list[dict]):
    payload = {"device_id": value.device_id, "events": events}
    result = _send(value.server_url, "task-events", payload, credentials(value))
    if type(result.get("accepted")) is not int or result["accepted"] != len(events):
        raise ClientError("任务上报未收到完整确认，将保留记录等待补报。")
