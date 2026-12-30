"""验收夹具：临时 SQLite、固定时钟、可控模型替身。

替身只替换外部模型调用；候选校验、版本事务、供数与仓储均为真实实现。
测试前后核对真实持久结果。进程导入后即隔离数据库路径（不 import 旧工程）。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.fake_model import FakeModelClient
from app.services import clock
from app.services.report_agent import TEST_HOOKS, build_agent
from app.storage.sqlite_store import Store


@pytest.fixture
def provider_adapter_without_network(monkeypatch, tmp_path):
    from app import model_client
    from app.config import Settings

    def reject_sdk(*args, **kwargs):
        pytest.fail("Provider adapter tests must not construct the SDK")

    monkeypatch.setattr("openai.AsyncOpenAI", reject_sdk)
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.delenv("REPORT_LLM_API_KEY", raising=False)
    settings = Settings()
    assert not settings.llm_api_key
    monkeypatch.setattr(model_client, "get_settings", lambda: settings)
    # Exercise the adapter parser with injected streams, not the production transport.
    monkeypatch.setattr(model_client, "real_model_forbidden", lambda: False)

#: 固定测试时钟：2026-12-09 10:00（东八区）。
FIXED_NOW = datetime(2026, 12, 9, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))


class AlwaysOkRenderer:
    """测试注入的渲染替身：返回成功且回传服务端期望的输入哈希。"""

    async def render(self, render_input, expected_input_hash=""):
        return {"status": "ok", "stage": "ok", "renderInputHash": expected_input_hash,
                "viewport": render_input.get("viewport") or {"width": 480, "height": 270},
                "target": {"found": True, "width": 200, "height": 60},
                "chartCount": 1, "componentCount": 1, "charts": [],
                "targetErrors": [], "otherComponentErrors": [], "infraErrors": [],
                "resourceFailures": [], "components": {}, "screenshotRef": "target.png"}


def make_template() -> dict:
    """两个组件 A/B 的受控报表：A 文本（两个文本块），B 折线图。"""
    return {
        "title": "验收示例报表",
        "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [
            {
                "id": "comp-a", "title": "文本A", "type": "text",
                "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                "text": {
                    "gap": 12, "overflow": "scroll", "style": {},
                    "blocks": [
                        {"id": "blk-1", "format": "plain", "content": "第一段：设备运行平稳。", "style": {}},
                        {"id": "blk-2", "format": "plain", "content": "第二段：建议关注午后负载。", "style": {}},
                    ],
                },
            },
            {
                "id": "comp-b", "title": "趋势B", "type": "line",
                "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
            },
        ],
    }


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """每个用例独立的新版存储 + 固定时钟 + 可控替身。"""
    # 夹具自足设置隔离环境（20261220 B4c）：单文件/单节点运行不再依赖
    # 其他测试文件经 os.environ 泄漏的全局 REPORT_TEST_SUPPORT=1。
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    get_settings.cache_clear()
    settings = get_settings()
    monkeypatch.setattr(settings, "session_db_path", tmp_path / "sessions.db")
    monkeypatch.setattr(settings, "agent_impl", "fake")
    monkeypatch.setattr(settings, "lease_seconds", 120)
    clock.set_fixed(FIXED_NOW)
    store = Store(settings.session_db_path)
    from tests.test_component_capability_gaps import AlwaysOkRenderer
    workspace, guard, agent = build_agent(store, renderer=AlwaysOkRenderer())
    fake = FakeModelClient()
    agent.swap_model_client(fake)
    bundle = SimpleNamespace(
        store=store, workspace=workspace, guard=guard, agent=agent,
        fake=fake, settings=settings, report_id="rpt-test-ab",
    )
    store.create_report(
        bundle.report_id, "验收示例报表", "tester", make_template(), clock.iso(clock.now())
    )
    yield bundle
    TEST_HOOKS["before_publish"] = None
    TEST_HOOKS["before_commit"] = None
    clock.set_fixed(None)
    store.close()


def send(env, message, target_id=None, client_msg_id="m", clarification=None):
    return asyncio.run(env.agent.handle_message(env.report_id, "tester", {
        "message": message,
        "clientMessageId": client_msg_id,
        "targetId": target_id,
        "clarification": clarification,
    }))


def current_version(env):
    return int(env.store.get_report(env.report_id)["current_version"])


def current_definition(env):
    return env.store.get_definition(env.report_id)


def waiting_proposal(env):
    session_id = env.store.get_or_create_session(env.report_id, "component", clock.iso(clock.now()), user="tester")
    return env.store.current_proposal(session_id, "component")
