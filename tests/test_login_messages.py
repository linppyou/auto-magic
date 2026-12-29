"""Report login failures without echoing credentials."""

import httpx
import pytest

from client import reporting
from client.storage import ClientError


@pytest.mark.parametrize(
    ("status", "hint"),
    [
        (401, "账号或密码错误"),
        (404, "登录接口"),
        (409, "设备标识冲突"),
        (422, "信息格式"),
        (429, "频繁"),
        (503, "503"),
        (None, "超时"),
    ],
)
def test_login_diagnostics_do_not_expose_payload(monkeypatch, status, hint):
    def respond(request):
        if status is None:
            raise httpx.ReadTimeout("sensitive-payload")
        return httpx.Response(status, json={"detail": "sensitive-payload"})

    original = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(respond), **kw)
    )
    with pytest.raises(ClientError, match=hint) as err:
        reporting._send("https://service.example", "login", {"password": "test-code"})
    assert "sensitive-payload" not in str(err.value) and "test-code" not in str(err.value)
