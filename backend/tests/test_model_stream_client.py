"""模型客户端流式回调与替身分片测试（禁止真实网络：全部用供应商 SDK 流替身）。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.fake_model import FakeModelClient
from app.model_client import DesignModelTimeoutError, ReportDesignModelClient


def _chunk(*, content=None, reasoning=None, finish_reason=None, chunk_id="resp-1", usage=None):
    delta = SimpleNamespace(content=content, reasoning_content=reasoning)
    choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
    return SimpleNamespace(id=chunk_id, choices=[choice], usage=usage)


class _StubCompletions:
    """供应商 SDK 流替身：按给定 chunk 序列产出。"""

    def __init__(self, chunks: list[Any], *, delay: float = 0.0, fail_create: Exception | None = None):
        self._chunks = chunks
        self._delay = delay
        self._fail_create = fail_create
        self.close_called = False
        self.create_kwargs: dict = {}

    async def create(self, **kwargs):
        self.create_kwargs = kwargs
        if self._fail_create is not None:
            raise self._fail_create
        if self._delay:
            await asyncio.sleep(self._delay)

        async def _stream():
            try:
                for chunk in self._chunks:
                    yield chunk
            finally:
                self.close_called = True

        return _stream()


class _StubClient:
    def __init__(self, completions: _StubCompletions):
        self.chat = SimpleNamespace(completions=completions)


def _client_with(chunks, **kwargs) -> tuple[ReportDesignModelClient, _StubCompletions]:
    completions = _StubCompletions(chunks, **kwargs)
    client = ReportDesignModelClient()
    client._client = _StubClient(completions)  # noqa: SLF001 — 测试注入供应商流替身
    return client, completions


def test_provider_chunks_emit_content(provider_adapter_without_network):
    """正文增量逐条经过 on_delta；用量帧跳过；正文拼接为返回值。"""
    chunks = [
        _chunk(reasoning="思考", chunk_id="resp-1"),
        _chunk(content="你好"),
        _chunk(content="，"),
        _chunk(chunk_id="resp-1", usage=SimpleNamespace(prompt_tokens=3, completion_tokens=5,
                                                        total_tokens=8)),  # 纯用量帧
        _chunk(content="世界"),
        _chunk(finish_reason="stop"),
    ]
    client, completions = _client_with(chunks)
    collected: list[str] = []

    async def on_delta(channel, text):
        collected.append(f"{channel}:{text}")

    async def run():
        return await client([{"role": "user", "content": "hi"}], on_delta=on_delta)

    text = asyncio.run(run())
    assert text == "你好，世界"
    # 思考通道与正文都进入回调（正文由 parse 链消费；思考不落公开持久流）
    assert "content:你好" in collected and "content:世界" in collected
    assert any(item.startswith("thinking:") for item in collected)
    # 每次调用独立回调：不放到共享实例属性
    assert not hasattr(client, "_output_listener")


def test_provider_non_stop_finish_reason_fails(provider_adapter_without_network):
    chunks = [_chunk(content="部分"), _chunk(finish_reason="length")]
    client, _ = _client_with(chunks)
    with pytest.raises(RuntimeError, match="截断"):
        asyncio.run(client([{"role": "user", "content": "hi"}]))


def test_provider_timeout_and_missing_content(provider_adapter_without_network):
    chunks = [_chunk(content="迟到"), _chunk(finish_reason="stop")]
    client, completions = _client_with(chunks, delay=0.5)
    client._timeout = 0.05  # noqa: SLF001
    with pytest.raises(DesignModelTimeoutError):
        asyncio.run(client([{"role": "user", "content": "hi"}]))

    empty = [_chunk(finish_reason="stop")]
    client2, completions2 = _client_with(empty)
    with pytest.raises(RuntimeError, match="没有返回内容"):
        asyncio.run(client2([{"role": "user", "content": "hi"}]))
    # 流资源在正常消费结束时关闭（超时路径未打开流，不产生 close）
    assert completions2.close_called
    assert completions.close_called is False


def test_provider_missing_key_is_explicit(provider_adapter_without_network):
    client = ReportDesignModelClient()
    assert not client.available
    with pytest.raises(RuntimeError, match="REPORT_LLM_API_KEY"):
        asyncio.run(client([{"role": "user", "content": "hi"}]))


def _run_fake(client: FakeModelClient, **call_kwargs) -> tuple[str, list[str]]:
    collected: list[str] = []

    async def on_delta(channel, text):
        collected.append(text)

    text = asyncio.run(client(
        [{"role": "system", "content": "s"},
         {"role": "user", "content": '{"kind":"component_design","userText":"把第一段文字改成蓝色"}'}],
        on_delta=on_delta, **call_kwargs,
    ))
    return text, collected


def test_fake_scripted_behavior_preserved():
    """既有 scripted_outputs / scripted_errors 行为保留（回归）。"""
    fake = FakeModelClient()
    fake.scripted_outputs = ['{"kind":"reply","reply":"脚本"}']
    text, collected = _run_fake(fake)
    assert text == '{"kind":"reply","reply":"脚本"}'
    assert collected == [], "无分片计划时不得产生增量"
    assert len(fake.received_inputs) == 1

    fake2 = FakeModelClient()
    fake2.scripted_errors = [RuntimeError("注入失败")]
    with pytest.raises(RuntimeError, match="注入失败"):
        _run_fake(fake2)


def test_fake_chunk_plan_emits_and_joins():
    """受控分片：增量按片推送，最终文本=分片拼接（R5 fake 时序测试依赖）。"""
    fake = FakeModelClient()
    fake.chunk_plan = {"chunks": ["第一段", "文字", "改成蓝色"], "delaySeconds": 0, "holdSeconds": 0}
    text, collected = _run_fake(fake)
    assert text == "第一段文字改成蓝色"
    assert collected == ["第一段", "文字", "改成蓝色"]


def test_fake_diagnostics_out():
    fake = FakeModelClient()
    diagnostics: dict = {}
    _run_fake(fake, diagnostics_out=diagnostics)
    assert diagnostics["mode"] == "fake"
    assert diagnostics["finishReason"] == "stop"
