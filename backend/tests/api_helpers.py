"""API 级测试共享辅助：导入 app.main 前准备独立配置（临时库/日志目录）。

任务书要求：必须在导入 ``app.main`` 前设置临时数据库与日志目录，或使用
注入式构造入口——本工程采用 ``create_app(settings, store)`` 工厂注入。
"""
from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.config import Settings
from app.storage.sqlite_store import Store


def build_api(tmp_path, monkeypatch, **env_overrides):
    """构建带独立临时库/日志目录的 app + TestClient + Store。

    ``env_overrides`` 以 monkeypatch.setenv 落地后构造 Settings（环境变量优先，
    .env 不干扰——测试用 REPORT_ENV_FILE 指向不存在的路径以彻底隔离）。
    """
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "report.db"))
    monkeypatch.setenv("REPORT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no-such.env"))
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    for key, value in env_overrides.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, str(value))
    settings = Settings()
    store = Store(settings.session_db_path)
    from tests.test_component_capability_gaps import AlwaysOkRenderer
    app = create_app_imported()(settings=settings, store=store, renderer=AlwaysOkRenderer())
    client = TestClient(app, raise_server_exceptions=False)
    return SimpleNamespace(app=app, store=store, settings=settings, client=client)


def create_app_imported():
    from app.main import create_app

    return create_app


def browser_template() -> dict:
    """与浏览器验收一致的受控模板：A 折线图 + B 文本。"""
    return {
        "title": "验收示例报表",
        "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [
            {"id": "comp-a", "title": "趋势A", "type": "line",
             "layout": {"x": 0, "y": 0, "w": 2, "h": 1}},
            {"id": "comp-b", "title": "文本B", "type": "text",
             "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
             "text": {"gap": 12, "overflow": "scroll", "style": {}, "blocks": [
                 {"id": "blk-1", "format": "plain", "content": "第一段：运行平稳。", "style": {}},
                 {"id": "blk-2", "format": "plain", "content": "第二段：注意负载。", "style": {}},
             ]}},
        ],
    }


def chat(client, report_id, message, target_id="comp-a", msg_id="m"):
    return client.post(
        f"/api/reports/{report_id}/component/chat",
        json={"message": message, "clientMessageId": msg_id, "targetId": target_id},
    )


def stream_chat(client, report_id, message, target_id="comp-a", msg_id="m"):
    """流式入口的 TestClient 收流（用于业务语义断言，时序断言走真实 TCP）。"""
    import json as _json

    with client.stream(
        "POST",
        f"/api/reports/{report_id}/component/chat/stream",
        json={"message": message, "clientMessageId": msg_id, "targetId": target_id},
    ) as response:
        events = []
        for line in response.iter_lines():
            if line.startswith("data: "):
                events.append(_json.loads(line[6:]))
        return response.status_code, events
