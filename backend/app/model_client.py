"""真实模型调用客户端（glm-5.3-flash）。

从旧 ``report_design_model_client.py`` 复制 ``__call__`` / ``_complete``
的核心实现后适配：
- 凭证与配置只从本工程环境读取（``REPORT_LLM_*``），不复制旧密钥；
- 增量回调改为**按请求传入**（不照搬实例级共享监听器）；
- 旧的诊断服务依赖替换为本地轻量记录（结束原因 / 用量 / 耗时），
  不引入旧 ``report_diagnostics_service``。
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any

from app.config import get_settings, real_model_forbidden

logger = logging.getLogger(__name__)

DEFAULT_DESIGN_TIMEOUT_SECONDS = 600
_OK_FINISH_REASONS = frozenset({"stop"})


class DesignModelTimeoutError(TimeoutError):
    """模型总预算耗尽。"""


@dataclass
class ModelToolCall:
    """一次完整的工具调用回合（分片拼装后）。"""
    id: str
    name: str
    arguments: str  # JSON 字符串（原样，由执行方解析）


@dataclass
class ModelTurn:
    """一次模型调用的结构化回合。

    - ``tool_calls`` 非空：finish_reason 应为 ``tool_calls``，``content`` 可为空；
      调用方执行工具后以 tool 消息送回，继续下一轮模型调用。
    - ``tool_calls`` 为空：finish_reason 应为 ``stop``，``content`` 是最终正文。
    """
    content: str
    tool_calls: list[ModelToolCall] = field(default_factory=list)
    finish_reason: str = "stop"

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)


@dataclass
class ModelCallState:
    model_id: str = ""
    duration_ms: int | None = None
    first_output_ms: int | None = None
    first_content_ms: int | None = None
    first_tool_ms: int | None = None
    stream_end_ms: int | None = None
    finish_reason: str = "未知"
    token_usage: str = "未知"
    usage_detail: dict = field(default_factory=dict)
    response_id: str = "未知"
    output_length: int | None = None
    error_type: str | None = None
    extra: dict = field(default_factory=dict)


def text_or_unknown(value: Any) -> str:
    text = str(value).strip() if value is not None else ""
    return text or "未知"


def token_usage_or_unknown(usage: Any) -> str:
    if usage is None:
        return "未知"
    prompt = getattr(usage, "prompt_tokens", None)
    completion = getattr(usage, "completion_tokens", None)
    total = getattr(usage, "total_tokens", None)
    if prompt is None and completion is None and total is None:
        return "未知"
    return f"prompt={prompt} completion={completion} total={total}"


def usage_detail_of(usage: Any) -> dict:
    """A（20261225）：prompt/completion/reasoning/cached 用量明细（缺失记 None）。"""
    if usage is None:
        return {"promptTokens": None, "completionTokens": None,
                "reasoningTokens": None, "cachedTokens": None}
    details = getattr(usage, "completion_tokens_details", None) or {}
    prompt_details = getattr(usage, "prompt_tokens_details", None) or {}
    return {
        "promptTokens": getattr(usage, "prompt_tokens", None),
        "completionTokens": getattr(usage, "completion_tokens", None),
        "reasoningTokens": getattr(details, "reasoning_tokens", None),
        "cachedTokens": getattr(prompt_details, "cached_tokens", None),
    }


def _require_real_model_allowed() -> None:
    if real_model_forbidden():
        raise RuntimeError("REPORT_FORBID_REAL_MODEL=1: real model client is disabled")


class ReportDesignModelClient:
    """把外部模型包装成 ``async model_call(messages, on_delta=None) -> str``。"""

    def __init__(self) -> None:
        _require_real_model_allowed()
        self._settings = get_settings()
        self._model = self._settings.design_model
        self._timeout = self._settings.llm_design_timeout
        self._client = None
        if self._settings.llm_api_key:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(
                api_key=self._settings.llm_api_key,
                base_url=self._settings.llm_base_url,
                timeout=self._timeout,
                max_retries=1,
            )
        else:
            logger.warning("[component_design] 未配置 REPORT_LLM_API_KEY，真实模型不可用")

    @property
    def available(self) -> bool:
        return self._client is not None

    @property
    def model(self) -> str:
        return self._model

    async def __call__(
        self,
        messages: list[dict[str, Any]],
        on_delta: Any | None = None,
        extra_body: dict[str, Any] | None = None,
        diagnostics_out: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> str:
        """跑一次模型，返回完整正文。超时在这层兜住，收敛成可辨识失败。

        ``diagnostics_out``：调用方可传入可变 dict，结束后（含失败）回填
        模式、结束原因、用量与耗时——供本轮 Trace 的 model_finished 记录；
        ``timeout``：调用方可给出更小的等待上限（取模型配置与本轮
        剩余时间的较小值，R5.7），None 时用模型配置本身。
        """
        if self._client is None:
            raise RuntimeError("真实模型不可用：未配置 REPORT_LLM_API_KEY（缺 REPORT_LLM_API_KEY）")

        state = ModelCallState(model_id=self._model)
        started = perf_counter()
        effective_timeout = self._timeout if timeout is None else min(self._timeout, float(timeout))
        try:
            text = await asyncio.wait_for(
                self._complete(messages, state, started, on_delta, extra_body),
                timeout=effective_timeout,
            )
        except asyncio.TimeoutError as exc:
            state.duration_ms = round((perf_counter() - started) * 1000)
            state.error_type = DesignModelTimeoutError.__name__
            self._log(state)
            if diagnostics_out is not None:
                diagnostics_out.update({
                    "mode": "real", "model": self._model,
                    "finishReason": "timeout", "durationMs": state.duration_ms,
                    "errorType": state.error_type,
                })
            raise DesignModelTimeoutError("模型生成超时") from exc
        except asyncio.CancelledError:
            state.duration_ms = round((perf_counter() - started) * 1000)
            state.error_type = "CancelledError"
            self._log(state)
            raise
        except Exception as exc:  # noqa: BLE001
            state.duration_ms = round((perf_counter() - started) * 1000)
            # 只记异常类型：上游报错原文可能带凭据，不进日志。
            state.error_type = type(exc).__name__
            self._log(state)
            if diagnostics_out is not None:
                diagnostics_out.update({
                    "mode": "real", "model": self._model,
                    "finishReason": state.finish_reason, "usage": state.token_usage,
                    "durationMs": state.duration_ms, "errorType": state.error_type,
                })
            raise
        state.duration_ms = round((perf_counter() - started) * 1000)
        self._log(state)
        if diagnostics_out is not None:
            diagnostics_out.update({
                "mode": "real", "model": self._model,
                "finishReason": state.finish_reason, "usage": state.token_usage,
                "durationMs": state.duration_ms, "responseId": state.response_id,
            })
        return text

    async def call_turn(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        on_delta: Any | None = None,
        diagnostics_out: dict[str, Any] | None = None,
        timeout: float | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> ModelTurn:
        """跑一次模型，返回结构化回合（正文 + 零或多个完整工具调用）。

        ReAct 运行器的唯一模型入口：
        - ``tools``：OpenAI function-calling 声明（name/description/parameters）；
        - 工具回合：流中按 index 拼装 id/name/arguments 分片，只在回合完整
          结束后返回；截断（finish_reason 非 stop/tool_calls）、缺调用 ID、
          重复 ID、arguments 非字符串属于受控失败；
        - ``on_delta`` 沿用正文/思考分片转发，供 SSE 公开正文展示。
        """
        if self._client is None:
            raise RuntimeError("真实模型不可用：未配置 REPORT_LLM_API_KEY（缺 REPORT_LLM_API_KEY）")

        state = ModelCallState(model_id=self._model)
        started = perf_counter()
        effective_timeout = self._timeout if timeout is None else min(self._timeout, float(timeout))
        try:
            turn = await asyncio.wait_for(
                self._complete_turn(messages, state, started, on_delta, tools, extra_body),
                timeout=effective_timeout,
            )
        except asyncio.TimeoutError as exc:
            state.duration_ms = round((perf_counter() - started) * 1000)
            state.error_type = DesignModelTimeoutError.__name__
            self._log(state)
            if diagnostics_out is not None:
                diagnostics_out.update({
                    "mode": "real", "model": self._model,
                    "finishReason": "timeout", "durationMs": state.duration_ms,
                    "errorType": state.error_type,
                })
            raise DesignModelTimeoutError("模型生成超时") from exc
        except asyncio.CancelledError:
            state.duration_ms = round((perf_counter() - started) * 1000)
            state.error_type = "CancelledError"
            self._log(state)
            raise
        except Exception as exc:  # noqa: BLE001
            state.duration_ms = round((perf_counter() - started) * 1000)
            state.error_type = type(exc).__name__
            self._log(state)
            if diagnostics_out is not None:
                diagnostics_out.update({
                    "mode": "real", "model": self._model,
                    "finishReason": state.finish_reason, "usage": state.token_usage,
                    "durationMs": state.duration_ms, "errorType": state.error_type,
                })
            raise
        state.duration_ms = round((perf_counter() - started) * 1000)
        self._log(state)
        if diagnostics_out is not None:
            diagnostics_out.update({
                "mode": "real", "model": self._model,
                "finishReason": state.finish_reason, "usage": state.token_usage,
                "usageDetail": state.usage_detail,
                "firstContentMs": state.first_content_ms,
                "firstToolMs": state.first_tool_ms,
                "durationMs": state.duration_ms, "responseId": state.response_id,
            })
        return turn

    def _log(self, state: ModelCallState) -> None:
        logger.info(
            "[component_design] model=%s duration=%sms finish=%s usage=%s output=%s error=%s",
            state.model_id, state.duration_ms, state.finish_reason, state.token_usage,
            state.output_length, state.error_type or "-",
        )

    async def _complete(
        self,
        messages: list[dict[str, Any]],
        state: ModelCallState,
        started: float,
        on_delta: Any | None,
        extra_body: dict[str, Any] | None,
    ) -> str:
        turn = await self._complete_turn(messages, state, started, on_delta, None, extra_body)
        return turn.content

    async def _complete_turn(
        self,
        messages: list[dict[str, Any]],
        state: ModelCallState,
        started: float,
        on_delta: Any | None,
        tools: list[dict[str, Any]] | None,
        extra_body: dict[str, Any] | None,
    ) -> ModelTurn:
        """流式读取：正文/思考增量转发回调；工具调用按 index 拼装完整回合。"""
        _require_real_model_allowed()
        assert self._client is not None
        body = dict(extra_body or {})
        # A（20261225）：推理档位——仅对已登记支持的型号注入 reasoning_effort；
        # 未配置或未知型号完全省略参数（供应商缺省）。合并顺序：调用方
        # extra_body 优先（不覆盖显式传入）。
        effort = getattr(self._settings, "design_reasoning_effort", None)
        if effort and self._model.casefold().startswith("glm-5.3"):
            body.setdefault("reasoning_effort", effort)
        create_kwargs: dict[str, Any] = dict(
            model=self._model,
            temperature=self._settings.llm_temperature,
            messages=messages,
            stream=True,
            stream_options={"include_usage": True},
        )
        if tools:
            create_kwargs["tools"] = tools
        if body:
            create_kwargs["extra_body"] = body
        stream = await self._client.chat.completions.create(**create_kwargs)
        content_parts: list[str] = []
        first_output_ms: int | None = None
        finish_reason: str | None = None
        usage: Any = None
        response_id: str | None = None
        tool_acc: dict[int, dict[str, str]] = {}
        tool_order: list[int] = []
        try:
            async for chunk in stream:
                if getattr(chunk, "id", None) and response_id is None:
                    response_id = str(chunk.id)
                chunk_usage = getattr(chunk, "usage", None)
                if chunk_usage is not None:
                    usage = chunk_usage
                    state.usage_detail = usage_detail_of(chunk_usage)
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                choice = choices[0]
                chunk_reason = getattr(choice, "finish_reason", None)
                if chunk_reason:
                    finish_reason = str(chunk_reason)
                delta = getattr(choice, "delta", None)
                if delta is None:
                    continue
                thinking = getattr(delta, "reasoning_content", None)
                if isinstance(thinking, str) and thinking and on_delta is not None:
                    if first_output_ms is None:
                        first_output_ms = round((perf_counter() - started) * 1000)
                    await _emit(on_delta, "thinking", thinking)
                piece = getattr(delta, "content", None)
                if isinstance(piece, str) and piece:
                    if first_output_ms is None:
                        first_output_ms = round((perf_counter() - started) * 1000)
                    if state.first_content_ms is None:
                        state.first_content_ms = round((perf_counter() - started) * 1000)
                    if on_delta is not None:
                        await _emit(on_delta, "content", piece)
                    content_parts.append(piece)
                # 工具调用分片：按 index 拼装 id/name/arguments
                tc_delta = getattr(delta, "tool_calls", None)
                for frag in tc_delta or []:
                    if state.first_tool_ms is None:
                        state.first_tool_ms = round((perf_counter() - started) * 1000)
                    idx = getattr(frag, "index", 0)
                    if idx not in tool_acc:
                        tool_acc[idx] = {"id": "", "name": "", "arguments": ""}
                        tool_order.append(idx)
                    frag_id = getattr(frag, "id", None)
                    if frag_id:
                        tool_acc[idx]["id"] = tool_acc[idx]["id"] + str(frag_id) if tool_acc[idx]["id"] else str(frag_id)
                    fn = getattr(frag, "function", None)
                    if fn is not None:
                        if getattr(fn, "name", None):
                            tool_acc[idx]["name"] += str(fn.name)
                        if getattr(fn, "arguments", None):
                            tool_acc[idx]["arguments"] += str(fn.arguments)
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                result = close()
                if inspect.isawaitable(result):
                    await result
            state.first_output_ms = first_output_ms
            state.stream_end_ms = round((perf_counter() - started) * 1000)

        # ---- 回合校验与组装：截断 / 缺 ID / 重复 ID 属受控失败 ----
        if not finish_reason:
            raise RuntimeError("模型流没有给出结束原因")
        reason_l = finish_reason.lower()
        if reason_l not in {"stop", "tool_calls"}:
            raise RuntimeError(f"模型回合被截断或结束原因不受支持（finish_reason={finish_reason}）")
        tool_calls: list[ModelToolCall] = []
        if reason_l == "tool_calls":
            if not tool_acc:
                raise RuntimeError("工具回合没有可组装的工具调用")
            seen_ids: set[str] = set()
            for idx in sorted(tool_order):
                frag = tool_acc[idx]
                if not frag["id"]:
                    raise RuntimeError(f"工具调用缺少 ID（index={idx}）")
                if frag["id"] in seen_ids:
                    raise RuntimeError(f"工具调用 ID 重复：{frag['id']}")
                seen_ids.add(frag["id"])
                if not frag["name"]:
                    raise RuntimeError(f"工具调用缺少名称（id={frag['id']}）")
                tool_calls.append(ModelToolCall(id=frag["id"], name=frag["name"], arguments=frag["arguments"]))
        content = "".join(content_parts)
        state.finish_reason = text_or_unknown(finish_reason)
        state.token_usage = token_usage_or_unknown(usage)
        state.response_id = text_or_unknown(response_id)
        state.output_length = len(content)
        if reason_l == "stop" and not content.strip():
            raise RuntimeError("模型没有返回内容")
        return ModelTurn(content=content, tool_calls=tool_calls, finish_reason=finish_reason)


async def _emit(callback: Any, channel: str, text: str) -> None:
    result = callback(channel, text)
    if inspect.isawaitable(result):
        await result
