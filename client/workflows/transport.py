"""Single request to our own MV3 worker. No page discovery by title or active tab."""

import json
import re
import time
from collections.abc import Callable

import httpx
import websocket

from contracts.plugin_manifest import WORKER_SCRIPT

from ..storage import ClientError
from . import bundle

WORKER = f"chrome-extension://{bundle.EXTENSION_ID}/{WORKER_SCRIPT}"


class Unconfirmed(ClientError):
    """Do not retry after dispatch. The operation might have completed."""


def _target(port: int, items: list) -> str | None:
    matches = [
        item for item in items if item.get("type") == "service_worker" and item.get("url") == WORKER
    ]
    if not matches:
        return None
    if len(matches) != 1 or not re.fullmatch("[a-fA-F0-9]{32}", matches[0].get("id", "")):
        raise ClientError("插件实例无法唯一识别，已停止执行。")
    # Always use the verified listener, never follow a URL supplied by another process.
    return f"ws://127.0.0.1:{port}/devtools/page/{matches[0]['id']}"


def _locate(port: int) -> str:
    deadline = time.monotonic() + 15
    with httpx.Client(trust_env=False, timeout=2) as http:
        while time.monotonic() < deadline:
            try:
                response = http.get(f"http://127.0.0.1:{port}/json/list")
                response.raise_for_status()
                worker = _target(port, response.json())
                if worker:
                    return worker
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
    raise ClientError("没有找到 Auto Magic 扩展，请检查 Hubstudio 内核和扩展目录权限。")


def _request(ws, seq, method, params, timeout):
    deadline = time.monotonic() + timeout
    ws.send(json.dumps({"id": seq, "method": method, "params": params}))
    while time.monotonic() < deadline:
        ws.settimeout(max(0.01, deadline - time.monotonic()))
        message = json.loads(ws.recv())
        if message.get("id") == seq:
            result = message["result"]
            if "exceptionDetails" in result:
                raise ValueError
            return result["result"]
    raise TimeoutError


def _ready(ws, version_name: str | None = None) -> tuple[int, str]:
    # Chromium exposes the worker target during cold startup, before its
    # entry point and offscreen message listener are installed. Reuse the
    # extension's own harmless startup ping. Never repeat autoMagicRun.
    version = json.dumps(version_name if version_name is not None else bundle.RUNTIME_VERSION)
    expression = f"""(async () => {{
      if (!globalThis.chrome?.runtime?.getManifest) return false;
      if (chrome.runtime.getManifest().version_name !== {version}) return 'mismatch';
      if (typeof globalThis.autoMagicRun !== 'function') return false;
      const contexts = await chrome.runtime.getContexts({{
        contextTypes: ['OFFSCREEN_DOCUMENT'],
        documentUrls: [chrome.runtime.getURL('/offscreen.html')]
      }});
      if (contexts.length !== 1) return false;
      try {{
        await chrome.runtime.sendMessage({{name: 'offscreen--halo', data: {{}}}});
        return globalThis;
      }} catch {{ return false; }}
    }})()"""
    deadline = time.monotonic() + 5
    seq = 1
    while (remaining := deadline - time.monotonic()) > 0:
        worker = _request(
            ws, seq, "Runtime.evaluate", {"expression": expression, "awaitPromise": True}, remaining
        )
        if worker.get("objectId"):
            return seq + 1, worker["objectId"]
        if worker.get("value") == "mismatch":
            break
        seq += 1
        time.sleep(0.1)
    raise ClientError("扩展版本或执行入口不匹配，请重新部署。")


def dispatch(
    port: int,
    request: dict,
    guard: Callable[[], None],
    *,
    on_send: Callable[[], None] = lambda: None,
    version_name: str | None = None,
) -> dict:
    sent = False
    ws = None
    try:
        endpoint = _locate(port)
        guard()
        ws = websocket.create_connection(
            endpoint, timeout=5, suppress_origin=True, redirect_limit=0, http_no_proxy=["127.0.0.1"]
        )
        sequence, worker_id = _ready(ws, version_name)
        guard()
        on_send()
        sent = True
        # Pass structured values separately from this fixed function. Never interpolate user data.
        result = _request(
            ws,
            sequence,
            "Runtime.callFunctionOn",
            {
                "objectId": worker_id,
                "functionDeclaration": "function (request) { return this.autoMagicRun(request); }",
                "arguments": [{"value": request}],
                "awaitPromise": True,
                "returnByValue": True,
            },
            32,
        )
        return result["value"]
    except ClientError:
        raise
    except (
        OSError,
        websocket.WebSocketException,
        httpx.HTTPError,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
    ):
        if sent:
            raise Unconfirmed("插件连接中断或等待超时，无法确认结果。") from None
        raise ClientError("未能连接本次启动的插件，请检查浏览器状态。") from None
    finally:
        if ws is not None:
            ws.close(timeout=1)
