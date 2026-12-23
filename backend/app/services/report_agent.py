"""展示智能体编排：请求归属 → 模型调用 → 候选校验/供数 → 草案发布 → 保存现场。

实现 02–04 的工作流与 05 的每轮装配/收尾；本模块是路由与测试共用的
真实入口。模型调用（含替身）只替换外部模型，候选白名单校验、版本
事务、供数与仓储均为真实实现。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any

from app.config import get_settings
from app.model_client import ReportDesignModelClient
from app.fake_model import FakeModelClient, parse_model_output
from app.storage.sqlite_store import Store
from app.services import clock
from app.services.component_contract import normalize_component
from app.tools.component_tools import make_tool_handlers, tool_declarations
from app.services.trial_service import TrialService, TrialOutcome
from app.services.preview_renderer import RenderInfraError, RenderTimeoutError
from app.services.component_workspace import (
    ApplyRejected,
    ReportForbidden,
    ReportNotFound,
    TargetNotFound,
    WorkspaceService,
)
from app.services.execution_guard import ExecutionGuard, ExecutionSuperseded

logger = logging.getLogger(__name__)

#: 测试钩子（确定性屏障，禁止随机 sleep）：
#: - ``before_publish(payload)``：候选发布前调用；抛异常即中止本轮。
#: - ``before_commit(payload)``：最终事务提交前调用；抛异常即整体回滚。
TEST_HOOKS: dict[str, Any] = {"before_publish": None, "before_commit": None}

SNAPSHOT_FORMAT_VERSION = 1
PREVIEW_READY_REPLY = "已生成预览，等待确认应用。"


def _verification_of(receipt_render: dict | None) -> dict:
    """A4.1：渲染验证状态——真实渲染成功才 verified；SKIPPED 明确未验证。"""
    status = (receipt_render or {}).get("status")
    if status == "ok":
        return {"status": "rendered", "verified": True,
                "chartCount": receipt_render.get("chartCount")}
    if status == "SKIPPED":
        return {"status": "skipped", "verified": False,
                "reason": (receipt_render or {}).get("reason") or "RENDERER_NOT_CONFIGURED"}
    if status == "FAILED":
        return {"status": "failed", "verified": False,
                "reason": (receipt_render or {}).get("reason") or "RENDER_FAILED"}
    return {"status": "unknown", "verified": False}


class DesignAgentError(RuntimeError):
    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


class RoundStoppedByUser(Exception):
    """复审第九轮（A/B）：候选写入事务内发现已接受的停止——迟到结果不落库。"""


class ComponentDesignAgent:
    """每次消息请求的编排入口。"""

    def __init__(self, store: Store, workspace: WorkspaceService, guard: ExecutionGuard,
                 settings: Any | None = None, renderer: Any | None = None) -> None:
        self.store = store
        self.workspace = workspace
        self.guard = guard
        self.settings = settings or get_settings()
        self.renderer = renderer
        self._real_client: ReportDesignModelClient | None = None
        # 复审第七轮：_fake 必须是实例变量（不是类变量），否则多个 create_app
        # 实例共享同一 FakeModelClient，前面测试的 scripted 状态会污染后续测试。
        self._fake = FakeModelClient()

    # ------------------------------------------------------------------

    @property
    def model_client(self):
        if self.settings.real_model_mode:
            if self._real_client is None:
                self._real_client = ReportDesignModelClient()
            return self._real_client
        return self._fake

    def swap_model_client(self, client: Any) -> None:
        """测试注入替身（不替换校验、事务、供数与仓储）。"""
        self._fake = client

    # ------------------------------------------------------------------
    # 消息入口
    # ------------------------------------------------------------------

    async def handle_message(
        self, report_id: str, user: str, payload: dict,
        observer: Any | None = None, trace_id: str | None = None,
    ) -> dict:
        """处理一条展示设计消息或澄清回复，返回本轮权威结果。

        ``observer``：可选的观察回调（``stage(stage, **fields)`` / ``model_delta(text, idx)``），
        由 HTTP/SSE 路由注入；JSON 入口传 None，两条入口共用同一业务函数。
        ``trace_id``：随响应与消息 payload 透传，供前端刷新后恢复面板。
        """
        import time as _time

        round_started = _time.monotonic()
        self.workspace.get_report(report_id, user)  # 权限核对
        # M03：个人会话按 report+mode+user 隔离（20261216 任务书 A 批）。
        session_id = self.store.get_or_create_session(
            report_id, "component", clock.iso(clock.now()), user=user)
        self.guard.recover_expired()

        message_text = str(payload.get("message") or "").strip()
        client_msg_id = str(payload.get("clientMessageId") or "").strip()
        if not message_text or not client_msg_id:
            raise DesignAgentError("消息内容或 clientMessageId 缺失", "BAD_REQUEST")

        # 身份去重：同一消息重复提交返回首次结果；同 id 异内容/异目标拒绝复用。
        seen = self.store.find_message_by_client_id(session_id, client_msg_id)
        if seen is not None:
            seen_payload = seen.get("payload") if isinstance(seen.get("payload"), dict) else {}
            seen_response = seen_payload.get("response")
            seen_request_id = seen.get("request_id") or seen_payload.get("requestId")
            original = self.store.get_request(seen_request_id) if seen_request_id else None
            incoming_target = str(payload.get("targetId") or "").strip()
            if original is not None:
                same_text = (original.get("original_text") or "") == message_text
                same_target = (not incoming_target) or incoming_target == original.get("target_id")
                incoming_clarification = bool(payload.get("clarification"))
                if not (same_text and same_target) or (incoming_clarification and seen_response):
                    raise DesignAgentError(
                        "同一 clientMessageId 已绑定其他消息内容或目标，拒绝复用",
                        "MESSAGE_ID_CONFLICT",
                    )
            if isinstance(seen_response, dict):
                return {"deduped": True, "traceId": trace_id, **seen_response}
            if original is not None and original.get("status") in {"PROCESSING", "WAITING_CLARIFICATION"}:
                return {"requestId": seen_request_id, "status": original.get("status"),
                        "inFlight": True, "traceId": trace_id,
                        "reply": "该消息仍在处理中，请稍后核对结果，不要重复提交。"}

        clarification = payload.get("clarification")
        if clarification:
            result = await self._handle_clarification(
                report_id, user, session_id, message_text, client_msg_id, clarification,
                observer=observer, trace_id=trace_id, round_started=round_started,
            )
        else:
            result = await self._handle_new_request(
                report_id, user, session_id, message_text, client_msg_id,
                target_id=str(payload.get("targetId") or "").strip(),
                observer=observer, trace_id=trace_id, round_started=round_started,
            )
        if trace_id and isinstance(result, dict):
            result.setdefault("traceId", trace_id)
        return result

    # ------------------------------------------------------------------
    # 澄清回复：恢复原请求身份、目标与基线（不随当前选区变化）
    # ------------------------------------------------------------------

    async def _handle_clarification(
        self, report_id: str, user: str, session_id: str, text: str, client_msg_id: str,
        clarification: dict, observer: Any | None = None, trace_id: str | None = None,
        round_started: float | None = None,
    ) -> dict:
        request_id = str(clarification.get("requestId") or "")
        question_id = str(clarification.get("questionId") or "")
        original = self.store.get_request(request_id)
        if original is None or original["session_id"] != session_id:
            raise DesignAgentError("澄清回复找不到原请求，请重新发起设计请求", "REQUEST_NOT_FOUND")
        now_iso = clock.iso(clock.now())

        if original["status"] != "WAITING_CLARIFICATION":
            # 旧问题回复而任务已不在等待：如实说明，不静默吞掉。
            self._persist_round(session_id, client_msg_id, text, {
                "reply": "这个问题已经不在等待回复状态，请查看当前待确认事项后重新提交。",
                "requestId": request_id, "status": original["status"], "traceId": trace_id,
            }, request_id=request_id)
            return {"requestId": request_id, "status": original["status"], "traceId": trace_id,
                    "reply": "这个问题已经不在等待回复状态，请查看当前待确认事项后重新提交。"}

        if question_id != (original.get("question_id") or ""):
            # 旧问题回复不覆盖当前问题：保持等待，提示当前待答问题。
            reply = (f"这是对旧问题的回复，未采用。当前待答问题：{original.get('question_text') or '（缺失）'}")
            self._persist_round(session_id, client_msg_id, text, {
                "reply": reply, "requestId": request_id, "status": "WAITING_CLARIFICATION",
                "question": {"questionId": original.get("question_id"), "text": original.get("question_text")},
                "traceId": trace_id,
            }, request_id=request_id)
            return {"requestId": request_id, "status": "WAITING_CLARIFICATION", "reply": reply,
                    "traceId": trace_id,
                    "question": {"questionId": original.get("question_id"), "text": original.get("question_text")}}

        # 基线失效：结束旧请求，提示基于最新版本重新提交，不自动换基线。
        state = self.workspace.read_current(report_id, user)
        if int(original["base_version"]) != int(state["version"]) or not self._target_exists(state, original["target_id"]):
            self.store.update_request(request_id, {
                "status": "CLOSED_BASELINE_INVALID", "updated_at": now_iso,
                "failure_reason": "基线或目标已失效，请求结束",
            })
            reply = ("原任务基于的报表版本或目标已失效，本次请求已结束。"
                     "请基于最新版本重新选择组件并发起设计请求。")
            self._persist_round(session_id, client_msg_id, text,
                                {"reply": reply, "requestId": request_id, "status": "CLOSED_BASELINE_INVALID",
                                 "traceId": trace_id},
                                request_id=request_id)
            return {"requestId": request_id, "status": "CLOSED_BASELINE_INVALID", "reply": reply,
                    "traceId": trace_id}

        # 恢复原目标与条件，继续原任务。
        conditions = dict(original.get("conditions") or {})
        answer_field = str(clarification.get("field") or "answer")
        answer_value = clarification.get("value")
        if answer_value is None:
            answer_value = text
        conditions[answer_field] = answer_value
        conditions["answered"] = conditions.get("answered") or []
        conditions["answered"].append({"questionId": question_id, "value": answer_value})

        self.store.update_request(request_id, {
            "conditions": conditions, "question_id": None, "question_text": None,
            "status": "PROCESSING", "updated_at": now_iso,
        })
        execution = self.guard.claim(request_id)
        self._emit_stage(observer, "request_claimed", summary="澄清回复已认领，恢复原目标与基线",
                         requestId=request_id, executionNo=execution["executionNo"],
                         targetId=original["target_id"], baseVersion=int(original["base_version"]))
        target = self._normalized_target(state, original["target_id"])
        return await self._run_generation(
            report_id=report_id, session_id=session_id, request_id=request_id,
            user=user, text=text, client_msg_id=client_msg_id, target=target,
            base_version=int(original["base_version"]), conditions=conditions,
            execution=execution, observer=observer, trace_id=trace_id,
            round_started=round_started,
        )

    # ------------------------------------------------------------------
    # 新设计请求：以发送时选区固定目标与基线
    # ------------------------------------------------------------------

    async def _handle_new_request(
        self, report_id: str, user: str, session_id: str, text: str, client_msg_id: str,
        target_id: str, observer: Any | None = None, trace_id: str | None = None,
        round_started: float | None = None,
    ) -> dict:
        state = self.workspace.read_current(report_id, user)
        now_iso = clock.iso(clock.now())

        if not target_id:
            # 未选组件：提示选择，不创建整表请求。
            response = {"reply": "请先在画布上选中一个组件，再描述展示需求。",
                        "status": "NEED_TARGET", "traceId": trace_id}
            self._persist_round(session_id, client_msg_id, text, response)
            return response

        active = self.store.active_request_for_session(session_id)
        if active is not None:
            if active["status"] == "PROCESSING" and self._lease_valid(active):
                raise DesignAgentError("上一条请求仍在处理中，请等待完成后再发送", "BUSY")
            # 结束当前未完成任务（保留其历史与仍有效候选），再接受新消息。
            self.store.update_request(active["request_id"], {
                "status": "SUPERSEDED",
                "failure_reason": "新设计请求到达，原等待/处理任务结束",
                "updated_at": now_iso,
            })

        if not self._target_exists(state, target_id):
            response = {"reply": "目标组件不存在或已被删除，请重新选择。",
                        "status": "NEED_TARGET", "traceId": trace_id}
            self._persist_round(session_id, client_msg_id, text, response)
            return response

        # 应用后发起新修改：继承仍有效条件（05 §2 两种继承路径）。
        conditions, inherited = self._inherit_conditions(session_id, state, target_id)
        request_id = f"req-{uuid.uuid4().hex[:12]}"
        self.store.insert_request({
            "request_id": request_id, "session_id": session_id, "report_id": report_id,
            "mode": "component", "target_id": target_id, "base_version": int(state["version"]),
            "status": "PROCESSING", "original_msg_id": client_msg_id, "original_text": text,
            "conditions": conditions, "created_at": now_iso, "updated_at": now_iso,
        })
        self._persist_user_message(session_id, client_msg_id, text, request_id)
        execution = self.guard.claim(request_id)
        self._emit_stage(observer, "request_claimed", summary="消息已认领，目标与基线已固定",
                         requestId=request_id, executionNo=execution["executionNo"],
                         targetId=target_id, baseVersion=int(state["version"]))
        target = self._normalized_target(state, target_id)
        self._emit_stage(observer, "context_loaded", summary="当前定义、条件与可用草案已装配",
                         conditions=conditions)
        result = await self._run_generation(
            report_id=report_id, session_id=session_id, request_id=request_id,
            user=user, text=text, client_msg_id=client_msg_id, target=target,
            base_version=int(state["version"]), conditions=conditions, execution=execution,
            observer=observer, trace_id=trace_id, round_started=round_started,
        )
        if inherited:
            result["inherited"] = inherited
        return result

    # ------------------------------------------------------------------
    # 生成：模型调用 → 解析 → 校验 → 供数 → 原子发布 → 保存现场
    # ------------------------------------------------------------------

    async def _run_generation(
        self, *, report_id: str, session_id: str, request_id: str, user: str,
        text: str, client_msg_id: str, target: dict, base_version: int,
        conditions: dict, execution: dict,
        observer: Any | None = None, trace_id: str | None = None,
        round_started: float | None = None,
    ) -> dict:
        """ReAct 运行器（§2）：多步模型调用 + 工具执行 + Observation 回送。

        每次认领后的执行构造独立上下文，模型在预算内自由决定调用哪个工具、
        何时给出终答。候选校验失败时在预算内反馈修正；不可修正或预算耗尽
        时收尾失败。旧单次生成分支已下线（§4），本入口是唯一的生成路径。
        """
        env = {
            "kind": "component_design",
            "reportId": report_id,
            "targetId": target.get("id"),
            "baseVersion": base_version,
            "target": target,
            "userText": text,
            "conditions": conditions,
            "memoryDigest": self._memory_digest(session_id),
            "allowedScope": ("目标组件内部结构、文字、样式、图型与 options、指标项、表格列、"
                             "文本块与多元子项均可按组件模型编辑；外层布局、其他组件与报表主题不可改"),
        }
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(env, ensure_ascii=False)},
        ]
        # §3.5：工具声明来自唯一定义（component_tools.tool_declarations），不再手写。
        tool_decls = tool_declarations()

        # §3.1：请求级临时模板工作区。同目标同基线的有效草案作为工作副本起点。
        existing = self.store.proposal_waiting_for_target(session_id, "component", str(target.get("id")))
        proposal_component = None
        proposal_supply = None
        proposal_period = ""
        proposal_params: dict = {}
        if existing is not None and int(existing.get("base_version") or 0) == int(base_version):
            rev = self.store.get_revision(
                existing["proposal_id"], int(existing["current_revision"]))
            if rev is not None:
                proposal_component = rev.get("component_after")
                if rev.get("supply_id"):
                    proposal_supply = self.store.get_supply(rev["supply_id"])
                    if proposal_supply:
                        proposal_period = str((proposal_supply.get("window") or {}).get("period") or "")
                        for sig in proposal_supply.get("signatures") or []:
                            slot_id = sig.get("slotId")
                            if slot_id and sig.get("params"):
                                proposal_params[slot_id] = sig["params"]
        baseline_state = self.workspace.read_current(report_id, user)
        # A4.3：没有待确认草案可继承时，从版本凭据关联取当前版本该目标的
        # 已应用供数——跨午夜续修/纯样式修改沿用已固定窗口，不重新解释「昨日」。
        if proposal_supply is None:
            link = self.store.latest_version_preview_at_or_before(
                report_id, str(target.get("id")), int(base_version))
            if link is not None and link.get("supply_id"):
                applied_supply = self.store.get_supply(link["supply_id"])
                if applied_supply is not None:
                    proposal_supply = applied_supply
                    proposal_period = str((applied_supply.get("window") or {}).get("period") or "")
                    for sig in applied_supply.get("signatures") or []:
                        slot_id = sig.get("slotId")
                        if slot_id and sig.get("params"):
                            proposal_params.setdefault(slot_id, sig["params"])
        trial_service = TrialService(
            self.store, report_id=report_id, session_id=session_id, request_id=request_id,
            target_id=str(target.get("id")), base_version=int(base_version), user=user,
            baseline_template=baseline_state["template"], conditions=conditions,
            proposal_component=proposal_component, proposal_supply=proposal_supply,
            proposal_period=proposal_period, proposal_params=proposal_params,
            renderer=self.renderer,
        )
        handlers = await make_tool_handlers(self.workspace, self.store, {
            "reportId": report_id, "targetId": target.get("id"),
            "baseVersion": base_version, "user": user,
        }, trial=trial_service, renderer=self.renderer)

        budget = max(1, self.settings.round_model_budget)
        max_tool_calls = budget * 2
        model_calls_used = 0
        tool_calls_used = 0
        diagnostics: dict = {}
        outcome: dict | None = None
        trial_outcome: TrialOutcome | None = None  # 已接受的试做结果（§3.6）
        last_trial_failure: TrialOutcome | None = None  # 最后一次未通过的试做（§3.5 保留错误）
        outcome_error = ""
        model_call_base = int(execution.get("executionNo") or 1)
        renew_task = self._start_lease_renewal(request_id, execution["token"])

        async def _react_fail(code: str, reason: str, user_message: str) -> dict:
            return self._fail_round(
                report_id, session_id, request_id, client_msg_id, execution,
                reason=reason, user_message=user_message, code=code, trace_id=trace_id,
            )

        try:
            while model_calls_used < budget:
                # 显式停止（关卡 B 复审第六轮）：用户主动停止与断流区分。
                if self.store.get_request_stop_requested(request_id):
                    renew_task.cancel()
                    self.store.update_request(request_id, {
                        "status": "STOPPED",
                        "failure_reason": "用户主动停止，输入保留",
                        "updated_at": clock.iso(clock.now())})
                    self._emit_stage(observer, "stopped", status="stopped",
                                     summary="用户主动停止，输入保留")
                    return self._fail_round(
                        report_id, session_id, request_id, client_msg_id, execution,
                        reason="用户主动停止", user_message="已按你的要求停止本轮处理；输入已保留，可重试。",
                        code="STOPPED_BY_USER", status="STOPPED", trace_id=trace_id)
                # 截止时间
                deadline_seconds = self._round_seconds_left(round_started)
                if deadline_seconds is not None and deadline_seconds <= 0:
                    renew_task.cancel()
                    return await _react_fail(
                        "DEADLINE_TIMEOUT", f"全轮截止时间已到（已用 {model_calls_used} 次模型调用）",
                        "本轮处理时间已到，报表未修改；可重试。")

                # ---- 模型调用 ----
                model_calls_used += 1
                call_index = model_call_base + model_calls_used - 1
                call_diagnostics: dict = {}
                self._emit_stage(observer, "model_started",
                                 summary=f"ReAct 迭代 {model_calls_used}/{budget} 模型调用开始",
                                 mode=self.settings.agent_impl, modelCallIndex=call_index)
                try:
                    _turn_coro = self.model_client.call_turn(
                        messages, tools=tool_decls,
                        on_delta=self._delta_forwarder(observer, call_index),
                        diagnostics_out=call_diagnostics,
                        timeout=deadline_seconds,
                    )
                    # 编排层 wait_for 兜底 deadline（fake 不感知 timeout 参数）
                    turn = await asyncio.wait_for(_turn_coro, timeout=deadline_seconds)
                except asyncio.CancelledError:
                    self.store.interrupt_request(request_id, clock.iso(clock.now()))
                    self._emit_stage(observer, "cancelled", status="cancelled",
                                     summary="连接断开，本轮生成已取消，输入保留")
                    raise
                except ExecutionSuperseded:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._emit_stage(observer, "model_finished", status="failed",
                                     summary="模型调用失败", modelCallIndex=call_index,
                                     errorCode="MODEL_CALL_FAILED")
                    renew_task.cancel()
                    return await _react_fail(
                        "MODEL_CALL_FAILED",
                        f"模型调用失败（{type(exc).__name__}）：{exc}",
                        "本轮生成失败，报表未修改；已保留你的输入，可点击重试。")
                self._emit_stage(observer, "model_finished",
                                 summary=f"ReAct 迭代 {model_calls_used} 返回",
                                 mode=call_diagnostics.get("mode", self.settings.agent_impl),
                                 modelCallIndex=call_index,
                                 finishReason=call_diagnostics.get("finishReason"),
                                 durationMs=call_diagnostics.get("durationMs"))

                # ---- 工具调用 ----
                if turn.has_tool_calls:
                    # 追加 assistant.tool_calls 消息
                    tool_calls_msg: list[dict] = []
                    for tc in turn.tool_calls:
                        tool_calls_msg.append({
                            "id": tc.id, "type": "function",
                            "function": {"name": tc.name, "arguments": tc.arguments},
                        })
                    messages.append({"role": "assistant",
                                     "content": turn.content or None,
                                     "tool_calls": tool_calls_msg})
                    for tc in turn.tool_calls:
                        tool_calls_used += 1
                        self._emit_stage(observer, "tool_started",
                                         summary=f"工具 {tc.name} 开始",
                                         toolName=tc.name, toolCallId=tc.id)
                        if tool_calls_used > max_tool_calls:
                            messages.append({"role": "tool", "tool_call_id": tc.id,
                                             "content": json.dumps({"error": "TOOL_BUDGET_EXHAUSTED"})})
                            continue
                        # 参数解析
                        try:
                            args = json.loads(tc.arguments)
                        except (json.JSONDecodeError, TypeError):
                            messages.append({"role": "tool", "tool_call_id": tc.id,
                                             "content": json.dumps({"error": "INVALID_ARGUMENTS"})})
                            self._emit_stage(observer, "tool_finished", status="failed",
                                             summary=f"工具 {tc.name} 参数解析失败", toolName=tc.name)
                            continue
                        # 作用域校验
                        from app.tools.component_tools import validate_tool_args
                        scope_err = validate_tool_args(tc.name, args)
                        if scope_err:
                            messages.append({"role": "tool", "tool_call_id": tc.id,
                                             "content": json.dumps({"error": "SCOPE_ERROR", "message": scope_err})})
                            self._emit_stage(observer, "tool_finished", status="failed",
                                             summary=f"工具 {tc.name} 作用域拒绝", toolName=tc.name)
                            continue
                        # 执行
                        handler = handlers.get(tc.name)
                        if handler is None:
                            messages.append({"role": "tool", "tool_call_id": tc.id,
                                             "content": json.dumps({"error": "UNKNOWN_TOOL", "name": tc.name})})
                            self._emit_stage(observer, "tool_finished", status="failed",
                                             summary=f"未知工具 {tc.name}", toolName=tc.name)
                            continue
                        result = await handler(args)
                        # A4.5：失败的结构化原因留在 Trace（可定位真实模型试错点）。
                        fail_fields = {} if result.ok else {
                            "errorCode": result.error_code,
                            "errorMessage": (result.error_message or "")[:300],
                        }
                        self._emit_stage(observer, "tool_finished",
                                         status="ok" if result.ok else "failed",
                                         summary=f"工具 {tc.name} {'成功' if result.ok else '失败'}",
                                         toolName=tc.name, toolCallId=tc.id, **fail_fields)
                        messages.append({"role": "tool", "tool_call_id": tc.id,
                                         "content": json.dumps(result.data, ensure_ascii=False, default=str)})
                    continue  # 工具结果送回下一轮模型调用

                # ---- 终答：无工具调用 → 解析最终 JSON ----
                raw = turn.content
                try:
                    outcome = parse_model_output(raw)
                except ValueError as exc:
                    # 可修正的结果格式错误：反馈安全摘要，留在预算内修正
                    messages.append({"role": "user",
                                     "content": f"输出解析失败：{exc}。请输出合法 JSON（kind=reply|clarification|candidate）。"})
                    continue

                kind = outcome.get("kind")
                if kind in ("reply", "clarification"):
                    break  # 终答：跳出循环

                if kind != "candidate":
                    messages.append({"role": "user",
                                     "content": f"未知输出类型 {kind}。请输出 kind=reply|clarification|candidate。"})
                    continue

                # kind == "candidate"：经同一试做服务实际执行（§3 目标架构）。
                # 内容与 lastValid 一致时复用既有结果；否则完整执行一次。
                component_after = outcome.get("componentAfter")
                if not isinstance(component_after, dict):
                    messages.append({"role": "user",
                                     "content": "候选缺少 componentAfter，请补充完整定义。"})
                    outcome = None
                    continue
                # 20261222 定向补修：保留模型提交的**原始** supply 值——
                # `or {}` 会把显式 false/0/""/[] 洗成合法空对象（省略语义），
                # 使非法输入既绕过结构校验又可能命中复用。None/缺失才视为省略；
                # 其余一切值原样交给 reuse_if_same/execute 的同一份规则校验。
                trial_plan = outcome.get("supply")
                accepted = trial_service.reuse_if_same(component_after, trial_plan)
                if accepted is None:
                    accepted = await trial_service.execute(component_after, trial_plan)
                if not accepted.ok:
                    # §3.5：可修正问题作为 Observation 交回当前 ReAct 预算内修正；
                    # 未通过的候选不得作为「已接受结果」留存（§2 outcome 残留问题）。
                    last_trial_failure = accepted
                    # 失败反馈必须携带 TrialIssue.path + message（模型需完整路径定位字段）
                    issues_text = "；".join(f"[{i.path}] {i.message}" for i in accepted.issues) or accepted.code
                    messages.append({"role": "user",
                                     "content": f"试做未通过（{accepted.code}）：{issues_text}"
                                     + "。请修正 componentAfter 后重试，或调用 trial_component_change 工具。"})
                    self._emit_stage(observer, "trial_rejected",
                                     status="failed", summary=f"试做未通过：{accepted.code}",
                                     errorCode=accepted.code)
                    outcome = None
                    continue
                trial_outcome = accepted
                self._emit_stage(observer, "trial_accepted",
                                 summary=f"试做成功（修订 {accepted.trial_revision}）",
                                 trialRevision=accepted.trial_revision,
                                 renderStatus=(accepted.render or {}).get("status"),
                                 proof=accepted.proof)
                break  # 已接受结果，跳出循环

            if model_calls_used >= budget and outcome is None:
                renew_task.cancel()
                if last_trial_failure is not None:
                    # §3.5：最终明确结束失败时保留错误与原输入；精确报告最后一次拒绝原因。
                    issues_text = "；".join(f"[{i.path}] {i.message}" for i in last_trial_failure.issues)
                    return await _react_fail(
                        last_trial_failure.code,
                        f"候选未通过试做（预算 {budget} 次内未修正）：{issues_text or last_trial_failure.code}",
                        "候选未通过试做验证，本轮未修改报表；可重试。")
                return await _react_fail(
                    "BUDGET_EXHAUSTED", f"模型调用预算耗尽（{budget} 次）",
                    "本轮处理预算已用完，报表未修改；可重试。")

        except (RenderTimeoutError, RenderInfraError) as exc:
            self._emit_stage(observer, "render_failed", status="failed", summary=str(exc),
                             error_code=exc.code, **exc.diagnostic)
            return await _react_fail(exc.code, str(exc), f"{exc} 报表未修改，输入已保留。")
        except asyncio.CancelledError:
            self.store.interrupt_request(request_id, clock.iso(clock.now()))
            self._emit_stage(observer, "cancelled", status="cancelled",
                             summary="连接断开，本轮生成已取消，输入保留")
            raise
        except ExecutionSuperseded:
            raise
        finally:
            renew_task.cancel()

        self._emit_stage(observer, "model_finished",
                         summary="ReAct 循环结束",
                         modelCallsUsed=model_calls_used, toolCallsUsed=tool_calls_used)

        # ---- 终答分发（与旧逻辑一致的候选/澄清/回复收尾） ----
        kind = (outcome or {}).get("kind")
        if kind == "reply":
            return self._finish_round(
                report_id, session_id, request_id, client_msg_id, execution,
                reply=outcome.get("reply") or "", status="COMPLETED", conditions=conditions,
                observer=observer, trace_id=trace_id,
            )
        if kind == "clarification":
            question = outcome.get("question") or {}
            question_id = str(question.get("questionId") or f"q-{uuid.uuid4().hex[:8]}")
            patch = outcome.get("conditionsPatch") or {}
            patched_conditions = {**conditions, **patch} if isinstance(patch, dict) else conditions
            return self._finish_round(
                report_id, session_id, request_id, client_msg_id, execution,
                reply=str(question.get("text") or outcome.get("reply") or "需要补充信息。"),
                status="WAITING_CLARIFICATION", conditions=patched_conditions,
                observer=observer, trace_id=trace_id,
                question={"questionId": question_id, "text": question.get("text"),
                          "options": question.get("options"), "field": question.get("field")},
            )
        if kind != "candidate":
            return await _react_fail(
                "MODEL_OUTPUT_INVALID", f"未知模型输出类型：{kind}",
                "模型返回了无法处理的结果，本轮未修改报表，可重试。")

        # ---- 候选收尾：只承认已接受的试做结果（§3.6）----
        if trial_outcome is None or not trial_outcome.ok or trial_outcome.component_after is None:
            return await _react_fail(
                "CANDIDATE_NOT_TRIALED",
                "循环结束时没有已接受的试做结果（预算耗尽或最后一次候选未通过）",
                "候选未通过试做验证，本轮未修改报表；可重试。")

        summary = str(outcome.get("summary") or text) if outcome else text
        before = trial_outcome.before or {}
        after = trial_outcome.component_after
        supply = trial_outcome.supply or {}
        period = trial_outcome.period
        self._emit_stage(observer, "candidate_validated",
                         summary=f"候选经试做服务验证通过：{summary}",
                         trialRevision=trial_outcome.trial_revision,
                         proof=trial_outcome.proof)
        self._emit_stage(observer, "simulation_ready",
                         summary="模拟供数复用既有记录" if trial_outcome.supply_reused else "模拟供数已生成",
                         reused=trial_outcome.supply_reused, supplyId=supply.get("supply_id"),
                         dataIdentity=supply.get("data_identity") or supply.get("dataIdentity"))
        conditions = dict(conditions)
        conditions["period"] = period
        if after.get("type"):
            conditions["chartType"] = after["type"]
        # §3.3：把本轮固化的逐槽参数回填条件（纯样式续修复用同一数据身份）。
        sig_params = {s.get("slotId"): s.get("params")
                      for s in (supply.get("signatures") or []) if s.get("params")}
        if sig_params:
            conditions["paramsBySlot"] = sig_params
        trial_receipt = {
            "trialId": trial_outcome.proof.get("trialId"),
            "trialRevision": trial_outcome.trial_revision,
            "proof": trial_outcome.proof,
            "render": {k: v for k, v in (trial_outcome.render or {}).items()
                       if k in {"status", "rendererVersion", "viewport", "componentCount",
                                "chartCount", "seriesTypes", "errors", "screenshotRef",
                                "renderInputHash"}},
            "dependencyImpacts": trial_outcome.dependency_impacts,
            "supplyIdentity": {
                "supplyId": supply.get("supply_id"),
                "dataIdentity": supply.get("data_identity") or supply.get("dataIdentity"),
                "generatorVersion": supply.get("generator_version") or supply.get("generatorVersion"),
                "window": supply.get("window"),
            },
            "acceptedAt": clock.iso(clock.now()),
        }
        hook_payload = {
            "reportId": report_id, "requestId": request_id, "targetId": target.get("id"),
            "proposalId": (existing or {}).get("proposal_id"),
            "expectedRevision": (existing or {}).get("current_revision"),
            "proposalStatus": (existing or {}).get("status"),
        }
        barrier = TEST_HOOKS.get("before_publish")
        if barrier is not None:
            barrier(hook_payload)
        return self._finish_round(
            report_id, session_id, request_id, client_msg_id, execution,
            reply=PREVIEW_READY_REPLY, status="COMPLETED", conditions=conditions,
            observer=observer, trace_id=trace_id,
            candidate={
                "before": before, "after": after, "summary": summary,
                "diff": trial_outcome.diff, "warnings": trial_outcome.warnings,
                "supply": supply, "supplyReused": trial_outcome.supply_reused,
                "period": period, "baseVersion": base_version,
                "existingProposal": existing,
                "trialReceipt": trial_receipt,
                "previewPayload": trial_outcome.preview_payload,
            },
        )

    # ------------------------------------------------------------------
    # 收尾：一条事务写入草案修订、供数、消息、请求状态与快照
    # ------------------------------------------------------------------    # ------------------------------------------------------------------
    # 收尾：一条事务写入草案修订、供数、消息、请求状态与快照
    # ------------------------------------------------------------------

    def _finish_round(
        self, report_id: str, session_id: str, request_id: str, client_msg_id: str,
        execution: dict, *, reply: str, status: str, conditions: dict,
        question: dict | None = None, candidate: dict | None = None,
        observer: Any | None = None, trace_id: str | None = None,
    ) -> dict:
        now_iso = clock.iso(clock.now())
        guard = self.guard

        def _write(conn) -> dict:
            # 写入前核对执行资格：迟到执行不能写候选或状态。
            guard.assert_current(request_id, execution["token"])
            # 复审第九轮（A/B）：已接受的停止必须在候选写入事务前生效——
            # 最后一轮模型/渲染的迟到结果不得落库（无新候选，输入保留）。
            if candidate is not None and self.store.get_request_stop_requested(request_id):
                raise RoundStoppedByUser()
            proposal_payload: dict | None = None
            if candidate is not None:
                existing = candidate["existingProposal"]
                supply = candidate["supply"]
                # A4：复用计数只表示「本轮未重新造数」；落库以库内是否存在为准。
                # 真实模型先调 trial_component_change 再复用其结果（reuse）时，
                # 该供数只存在于请求内存——发布草案前必须幂等落库，否则修订
                # 的 supply_id 指向不存在的记录（coverage-live R9 缺口根因）。
                if self.store.get_supply(supply["supply_id"]) is None:
                    self.store.insert_supply({**supply, "created_at": now_iso}, conn=conn)
                if existing is None:
                    proposal_id = f"prop-{uuid.uuid4().hex[:12]}"
                    self.store.create_proposal({
                        "proposal_id": proposal_id, "session_id": session_id,
                        "report_id": report_id, "mode": "component",
                        "target_id": candidate["after"]["id"], "base_version": candidate.get("baseVersion"),
                        "current_revision": 0, "status": "DRAFT",
                        "created_at": now_iso, "updated_at": now_iso,
                    }, conn=conn)
                    expected_revision, expected_status = 0, "DRAFT"
                else:
                    proposal_id = existing["proposal_id"]
                    expected_revision = int(existing["current_revision"])
                    expected_status = existing["status"]
                    # 事务内重读权威状态：迟到执行看到的是最新草案状态，
                    # 已终态（放弃/应用/过期）的草案不得复活。
                    current_proposal = self.store.get_proposal(proposal_id) or {}
                    expected_status = current_proposal.get("status", expected_status)
                    expected_revision = int(current_proposal.get("current_revision", expected_revision))
                    if expected_status != "WAITING_CONFIRMATION" and expected_status != "DRAFT":
                        raise ApplyRejected(
                            f"原草案已终态（{expected_status}），迟到候选不得复活",
                            code="PROPOSAL_TERMINAL",
                        )
                new_revision = expected_revision + 1
                revision_payload = {
                    "proposal_id": proposal_id, "revision": new_revision,
                    "reply": reply,
                    "summary": candidate["summary"],
                    "component_after": candidate["after"],
                    "diff": candidate["diff"], "warnings": candidate["warnings"],
                    "supply_id": supply["supply_id"], "request_id": request_id,
                    "status": "WAITING_CONFIRMATION", "created_at": now_iso,
                    # §3.6：固化试做凭据与物化预览载荷（可持久恢复）。
                    "trial_receipt": candidate.get("trialReceipt"),
                    "preview_payload": candidate.get("previewPayload"),
                }
                self.store.insert_revision(revision_payload, conn=conn)
                ok = self.store.publish_revision(
                    proposal_id, expected_revision, expected_status, new_revision, now_iso, conn=conn
                )
                if not ok:
                    raise ApplyRejected("草案修订发布竞争失败，请重试", code="REVISION_RACE")
                self.store.update_proposal(proposal_id, {"base_version": candidate.get("baseVersion"),
                                                         "updated_at": now_iso}, conn=conn)
                proposal_payload = {
                    "proposalId": proposal_id, "proposalRevision": new_revision,
                    "targetId": candidate["after"]["id"],
                    "targetLabel": candidate["after"].get("title") or candidate["after"]["id"],
                    "baseVersion": candidate.get("baseVersion"),
                    "summary": candidate["summary"],
                    "simulated": True,
                    "verification": _verification_of((candidate.get("trialReceipt") or {}).get("render")),
                }

            self.store.insert_message(
                session_id, "agent", reply,
                {"response": None, "question": question,
                 "proposal": proposal_payload, "requestId": request_id},
                None, request_id, now_iso, conn=conn,
            )
            self.store.update_request(request_id, {
                "status": status, "conditions": conditions,
                "question_id": (question or {}).get("questionId"),
                "question_text": (question or {}).get("text"),
                "result": {"reply": reply, "proposal": proposal_payload},
                "updated_at": now_iso,
            }, conn=conn)
            # 同一消息身份的去重回放：把本轮响应写回用户消息 payload。
            self.store.update_message_payload(
                session_id, client_msg_id, {"requestId": request_id, "response": {
                    "requestId": request_id, "status": status, "reply": reply,
                    "question": question, "proposal": proposal_payload,
                    "traceId": trace_id,
                }}, conn=conn
            )
            self._save_snapshot(session_id, request_id, {
                "formatVersion": SNAPSHOT_FORMAT_VERSION,
                "requestId": request_id,
                "executionNo": execution["executionNo"],
                "targetId": (candidate["after"]["id"] if candidate else None),
                "baseVersion": candidate.get("baseVersion") if candidate else None,
                "originalText": None,
                "conditions": conditions,
                "question": question,
                "proposalRef": proposal_payload,
                "reply": reply,
                "status": status,
            }, now_iso, conn=conn)
            return {"requestId": request_id, "status": status, "reply": reply,
                    "question": question, "proposal": proposal_payload, "traceId": trace_id}

        commit_barrier = TEST_HOOKS.get("before_commit")
        try:
            if commit_barrier is not None:
                commit_barrier({"requestId": request_id})
            with self.store.transaction() as conn:
                result = _write(conn)
            self.guard.release(request_id, execution["token"])
            self._emit_stage(observer, "result_persisted",
                             summary="本轮业务事务已提交",
                             requestId=request_id,
                             proposalId=(result.get("proposal") or {}).get("proposalId"),
                             proposalRevision=(result.get("proposal") or {}).get("proposalRevision"))
            return result
        except ApplyRejected as exc:
            return self._fail_round(
                report_id, session_id, request_id, client_msg_id, execution,
                reason=f"草案事务失败：{exc}", user_message=str(exc), code=exc.code,
                trace_id=trace_id,
            )
        except RoundStoppedByUser:
            # 复审第九轮（A/B）：候选写入前的停止——明确停止终态，无新候选。
            self.store.update_request(request_id, {
                "status": "STOPPED",
                "failure_reason": "用户主动停止，迟到结果未落库，输入保留",
                "updated_at": clock.iso(clock.now())})
            self._emit_stage(observer, "stopped", status="stopped",
                             summary="用户主动停止：渲染/生成迟到结果未写入，输入保留")
            return self._fail_round(
                report_id, session_id, request_id, client_msg_id, execution,
                reason="用户主动停止（候选写入前生效）",
                user_message="已按你的要求停止本轮处理；输入已保留，可重试。",
                code="STOPPED_BY_USER", status="STOPPED", trace_id=trace_id,
            )
        except ExecutionSuperseded:
            raise
        except Exception as exc:  # noqa: BLE001
            # 事务提交前异常：整体回滚，无半份状态；失败收尾保留输入与有效候选。
            return self._fail_round(
                report_id, session_id, request_id, client_msg_id, execution,
                reason=f"提交前异常（{type(exc).__name__}）：{exc}",
                user_message="本轮结果未能保存，报表未修改；可重试。",
                code="COMMIT_FAILED", trace_id=trace_id,
            )

    def _fail_round(
        self, report_id: str, session_id: str, request_id: str, client_msg_id: str,
        execution: dict, *, reason: str, user_message: str, code: str,
        status: str = "FAILED", trace_id: str | None = None,
    ) -> dict:
        """失败收尾：保留输入与有效候选，释放本轮占用，报告可重试。

        ``status``：终态标记（复审第九轮 A/B——显式停止以 ``STOPPED`` 收尾，
        与失败区分）。"""
        now_iso = clock.iso(clock.now())
        response = {"requestId": request_id, "status": status, "reply": user_message,
                    "failure": {"code": code, "reason": reason}, "retryable": True,
                    "traceId": trace_id}
        try:
            with self.store.transaction() as conn:
                self.store.insert_message(
                    session_id, "agent", user_message,
                    {"response": {"failure": {"code": code, "reason": reason}},
                     "requestId": request_id, "retryable": True},
                    None, request_id, now_iso, conn=conn,
                )
                self.store.update_message_payload(
                    session_id, client_msg_id,
                    {"requestId": request_id, "response": response}, conn=conn
                )
                self.store.update_request(request_id, {
                    "status": status, "failure_reason": reason, "updated_at": now_iso,
                }, conn=conn)
                self._save_snapshot(session_id, request_id, {
                    "formatVersion": SNAPSHOT_FORMAT_VERSION, "requestId": request_id,
                    "executionNo": execution.get("executionNo"), "status": status,
                    "failure": {"code": code, "reason": reason},
                }, now_iso, conn=conn)
        finally:
            try:
                self.guard.release(request_id, execution["token"])
            except ExecutionSuperseded:
                pass
        return response
        return response

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------

    def _persist_round(self, session_id: str, client_msg_id: str, text: str, response: dict,
                       *, request_id: str | None = None) -> None:
        if isinstance(response, dict) and response.get("traceId") is None:
            response.pop("traceId", None)
        now_iso = clock.iso(clock.now())
        with self.store.transaction() as conn:
            self.store.insert_message(session_id, "user", text, {"response": response},
                                      client_msg_id, request_id, now_iso, conn=conn)
            self.store.insert_message(session_id, "agent", response.get("reply") or "",
                                      {"response": response, "requestId": request_id},
                                      None, request_id, now_iso, conn=conn)

    def _persist_user_message(self, session_id: str, client_msg_id: str, text: str,
                              request_id: str) -> None:
        now_iso = clock.iso(clock.now())
        with self.store.transaction() as conn:
            self.store.insert_message(session_id, "user", text, {"requestId": request_id},
                                      client_msg_id, request_id, now_iso, conn=conn)

    def _save_snapshot(self, session_id: str, request_id: str, snapshot: dict, now_iso: str,
                       conn: Any = None) -> None:
        previous = self.store.load_snapshot(session_id, request_id) or {}
        merged = {**previous, **snapshot}
        # 快照只存工作摘要与引用；不覆盖权威记录（业务事实以各自记录为准）。
        self.store.save_snapshot(session_id, request_id, merged, now_iso, conn=conn)

    def _memory_digest(self, session_id: str) -> dict:
        """最近快照与近期消息摘要（05：近期窗口 + 任务记忆独立恢复）。"""
        snapshot = self.store.latest_snapshot_for_session(session_id) or {}
        messages = self.store.list_messages(session_id)[-6:]
        return {
            "lastSnapshot": {
                "requestId": snapshot.get("requestId"),
                "status": snapshot.get("status"),
                "conditions": snapshot.get("conditions"),
                "proposalRef": snapshot.get("proposalRef"),
                "lastApplied": snapshot.get("lastApplied"),
            },
            "recentMessages": [
                {"role": m["role"], "content": (m["content"] or "")[:120]}
                for m in messages if m["role"] in {"user", "agent"} and (m["content"] or "").strip()
            ],
        }

    def _inherit_conditions(self, session_id: str, state: dict, target_id: str) -> tuple[dict, dict | None]:
        """应用后新请求：以持久业务回执为准继承仍有效条件（05 §2）。

        记忆快照只是派生缓存；最近一次应用回执的目标与结果版本与当前
        业务事实一致时才继承，不一致（如人工推进过版本）以业务记录为准。
        """
        receipt = self.store.latest_apply_receipt_for_target(session_id, target_id)
        if receipt is None:
            return {}, None
        result_version = int(receipt.get("result_version") or 0)
        if result_version != int(state["version"]):
            return {}, None
        producer_request_id = receipt.get("request_id")
        previous_conditions: dict = {}
        if producer_request_id:
            producer = self.store.get_request(producer_request_id)
            previous_conditions = (producer or {}).get("conditions") or {}
        conditions: dict = {}
        for key in ("chartType", "period"):
            if previous_conditions.get(key):
                conditions[key] = previous_conditions[key]
        if previous_conditions.get("paramsBySlot"):
            conditions["paramsBySlot"] = previous_conditions["paramsBySlot"]
        inherited = {
            "fromRequestId": producer_request_id,
            "conditions": dict(conditions),
            "appliedVersion": result_version,
        }
        return conditions, inherited

    # ------------------------------------------------------------------
    # R5：观察回调与执行资格辅助
    # ------------------------------------------------------------------

    def _emit_stage(self, observer: Any | None, stage: str, *, status: str = "ok",
                    summary: str | None = None, **fields: Any) -> None:
        if observer is None:
            return
        try:
            observer.stage(stage, status=status, summary=summary, **fields)
        except Exception as exc:  # noqa: BLE001 — 观察失败不影响业务
            logger.error("observer stage failed stage=%s err=%s", stage, type(exc).__name__)

    def _delta_forwarder(self, observer: Any | None, model_call_index: int):
        """把模型公开正文增量转给本次请求的观察者（不落 Trace 事件行）。"""
        async def _forward(channel: str, piece: str) -> None:
            if observer is None or channel != "content" or not piece:
                return
            try:
                await observer.model_delta(piece, model_call_index)
            except Exception as exc:  # noqa: BLE001
                logger.error("observer delta failed err=%s", type(exc).__name__)
        return _forward

    def _start_lease_renewal(self, request_id: str, token: str):
        """长模型调用期间周期续租（间隔 ≤ 租约的 1/3，R5.7）。"""
        import asyncio

        interval = max(1.0, float(self.settings.lease_seconds) / 3.0)

        async def _renew() -> None:
            while True:
                await asyncio.sleep(interval)
                try:
                    self.guard.renew(request_id, token)
                except ExecutionSuperseded:
                    return
                except Exception:  # noqa: BLE001
                    return

        return asyncio.create_task(_renew())

    def _round_seconds_left(self, round_started: float | None) -> float | None:
        """本轮剩余时间（秒）：模型等待上限取模型配置与本轮剩余的较小值。"""
        if round_started is None:
            return None
        remaining = float(self.settings.round_deadline_seconds) - (time.monotonic() - round_started)
        if remaining <= 0:
            return 0.001
        return remaining

    def _target_exists(self, state: dict, target_id: str) -> bool:
        sections = (state.get("template") or {}).get("sections") or []
        return any(c.get("id") == target_id for c in sections)

    def _normalized_target(self, state: dict, target_id: str) -> dict:
        sections = (state.get("template") or {}).get("sections") or []
        component = next((c for c in sections if c.get("id") == target_id), None)
        if component is None:
            raise TargetNotFound(state["reportId"], target_id)
        return normalize_component(component)

    def _lease_valid(self, record: dict) -> bool:
        expires = clock.parse_iso(record.get("lease_expires_at") or "")
        return expires is not None and clock.now() <= expires


SYSTEM_PROMPT = """你是报表展示设计智能体。每次请求只针对用户选中的一个已创建组件。
你只能修改目标组件内部的结构、文字、样式、图型与 options、指标项、表格列、文本块、
多元子项及其内部布局、数据槽位（dataSlots）与展示引用（slotReferences）。
外层卡片 ID 与 layout、数量、顺序、报表主题、其他组件不可修改。
动态内容通过 dataSlots 声明并引用到展示位置；数据由程序自动模拟供数，你不输出具体数值。
先按需要调用工具读取当前组件或在副本上试做修正，再输出最终结果。
候选的 reply 写「已生成预览，等待确认应用。」；summary 描述预览中的变更，避免使用「已修改」「已应用」等表示报表已经改变的措辞。
只输出一个 JSON 对象，取值：
{"kind":"candidate","reply":"...","summary":"...","componentAfter":{...},"supply":{"period":"yesterday|last7days|last30days","paramsBySlot":{"槽位ID":{"base":120}}}}
{"kind":"clarification","question":{"questionId":"q-xxx","text":"...","options":[{"value":"...","label":"..."}],"field":"..."}}
{"kind":"reply","reply":"..."}
componentAfter 必须是目标组件的完整新定义（必须携带目标 id）；候选须通过试做验证才能发布。
type 只能取自以下组件类型（不确定时先用 read_current_component 读取当前组件）：
metrics, gauge, line, bar, bar-horizontal, stacked, pie, donut, rose, scatter, heatmap,
sankey, radar, funnel, table, text, image, custom。不存在名为 chart 的类型；
散点图用 scatter，柱状图用 bar。
dataSlots 每项结构契约：id 为字母开头的字母/数字/下划线（≤80，组件内唯一）；
label 必填非空；shape 取 metric|text|line|pie|table|scatter|heatmap|sankey|radar；
valueType 必须匹配 shape（metric→number，text→string，其余→rows）；
format 取 text|number|integer|percent，precision 为 0–6 的整数；
slotReferences 的 path/slot/slotId/targetType 必须指向已存在的展示位置与槽位。
supply 可整体省略；提供时必须是对象且 paramsBySlot 是「槽位ID→参数对象」映射，
每个槽位参数必须是对象（不能直接写数字/字符串/数组/null），例如 {"power":{"base":120}}；
base 只是模拟生成基准，不代表最终读数；基准 0 写 {"base":0}。"""


def build_agent(store: Store, settings: Any | None = None,
                renderer: Any | None = None) -> tuple[WorkspaceService, ExecutionGuard, ComponentDesignAgent]:
    settings = settings or get_settings()
    workspace = WorkspaceService(store)
    guard = ExecutionGuard(store, lease_seconds=settings.lease_seconds)
    if renderer is None:
        from app.services.preview_renderer import build_renderer
        renderer = build_renderer(settings)
    agent = ComponentDesignAgent(store, workspace, guard, settings=settings, renderer=renderer)
    return workspace, guard, agent
