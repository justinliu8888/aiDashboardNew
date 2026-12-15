"""公网部署入口的密码保护契约；不访问模型或业务数据库。"""
import asyncio
import base64

import pytest

from app.deployment import DemoAccessGate, create_app


def request(path="/", authorization=b"", method="GET"):
    events = []

    async def target(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(event):
        events.append(event)

    asyncio.run(DemoAccessGate(target, "test-password")({
        "type": "http", "path": path, "method": method,
        "client": ("127.0.0.1", 1234),
        "headers": [(b"authorization", authorization)],
    }, receive, send))
    return events[0]


@pytest.mark.parametrize("path,method", [("/", "GET"), ("/api/system/info", "GET"),
                                           ("/api/reports", "POST"), ("/trial-render.html", "GET")])
def test_missing_password_blocks_every_http_entry(path, method):
    response = request(path, method=method)
    assert response["status"] == 401
    assert b"www-authenticate" in dict(response["headers"])


@pytest.mark.parametrize("authorization", [b"Basic invalid!", b"Bearer test-password",
    b"Basic " + base64.b64encode(b"demo:wrong"),
    b"Basic " + base64.b64encode(b"other:test-password")])
def test_wrong_or_malformed_credentials_are_rejected(authorization):
    assert request(authorization=authorization)["status"] == 401


def test_valid_password_reaches_application():
    authorization = b"Basic " + base64.b64encode(b"demo:test-password")
    assert request(authorization=authorization)["status"] == 204


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_existing_health_probe_remains_public(method):
    assert request("/health", method=method)["status"] == 200


def test_health_exception_does_not_allow_writes():
    assert request("/health", method="POST")["status"] == 401


@pytest.mark.parametrize("token", ["", "   "])
def test_public_entrypoint_refuses_missing_password(monkeypatch, token):
    monkeypatch.setenv("AI_REQUIRE_ACCESS_TOKEN", "1")
    monkeypatch.setenv("AI_ACCESS_TOKEN", token)
    with pytest.raises(RuntimeError, match="AI_ACCESS_TOKEN"):
        create_app()
