"""公网容器入口：沿用旧 Demo 的 Basic Auth 配置，本地开发入口保持独立。"""
from __future__ import annotations

import base64
import binascii
import os
import secrets


class DemoAccessGate:
    def __init__(self, app, token: str):
        self.app = app
        self.expected = ("demo:" + token).encode("utf-8")

    async def __call__(self, scope, receive, send):
        # 沿用旧部署的免认证探针，不暴露业务或模型配置。
        if (scope["type"] == "http" and scope.get("path") == "/health"
                and scope.get("method") in {"GET", "HEAD"}):
            body = b'{"status":"ok"}'
            await send({"type": "http.response.start", "status": 200, "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ]})
            await send({"type": "http.response.body", "body": b"" if scope["method"] == "HEAD" else body})
            return
        if scope["type"] in {"http", "websocket"}:
            headers = dict(scope.get("headers", []))
            scheme, _, value = headers.get(b"authorization", b"").partition(b" ")
            try:
                supplied = base64.b64decode(value, validate=True) if scheme.lower() == b"basic" else b""
            except (binascii.Error, ValueError):
                supplied = b""
            if not secrets.compare_digest(supplied, self.expected):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                body = b"Demo access password required"
                await send({"type": "http.response.start", "status": 401, "headers": [
                    (b"www-authenticate", b'Basic realm="aiDashboard Demo", charset="UTF-8"'),
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                    (b"cache-control", b"no-store"),
                ]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def create_app():
    token = os.environ.get("AI_ACCESS_TOKEN", "").strip()
    required = os.environ.get("AI_REQUIRE_ACCESS_TOKEN", "1").lower() in {"1", "true", "yes"}
    if required and not token:
        raise RuntimeError("公网容器必须设置非空 AI_ACCESS_TOKEN")
    from app.main import app

    return DemoAccessGate(app, token) if token else app
