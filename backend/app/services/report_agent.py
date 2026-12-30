"""展示智能体编排：请求归属 → 模型调用 → 候选校验/供数 → 草案发布 → 保存现场。

实现 02–04 的工作流与 05 的每轮装配/收尾；本模块是路由与测试共用的
真实入口。模型调用（含替身）只替换外部模型，候选白名单校验、版本
事务、供数与仓储均为真实实现。
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

from app.config import get_settings
from app.model_client import DesignModelTimeoutError, ReportDesignModelClient
from app.fake_model import FakeModelClient, parse_model_output
from app.storage.sqlite_store import Store
from app.services import clock
from app.services.design_trace import requirement_changes, review_trace_rows, trace_label, trace_value
from app.services.clarification_gate import ClarificationGate, PROTOCOL, RECONSIDER
from app.tools.component_tools import make_tool_handlers, project_component_context, tool_declarations
from app.services.trial_service import REQUIREMENTS_OMITTED, TrialIssue, TrialOutcome, TrialService
from app.services.preview_renderer import RenderInfraError, RenderTimeoutError
from app.services.component_workspace import (
    ApplyRejected,
    ReportForbidden,
    ReportNotFound,
    TargetNotFound,
    WorkspaceService,
    g5_receipt_binding,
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
        round_started = clock.monotonic()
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
                # G4-T2（20261223）：澄清回答的去重用**该条回答自身的身份/正文/问题**，
                # 不与原请求的 original_text 错比——同一回答重放幂等返回原结果，
                # 同 ID 异内容仍拒绝。
                answer_mark = seen_payload.get("clarificationAnswer")
                if isinstance(answer_mark, dict):
                    # 回答的归属跟随原目标（与当前选区无关）：同 ID+同正文即同一回答
                    if str(answer_mark.get("text") or "") != message_text:
                        raise DesignAgentError(
                            "同一 clientMessageId 已绑定其他消息内容或目标，拒绝复用",
                            "MESSAGE_ID_CONFLICT",
                        )
                    # 失败回放返回失败结果；完成回放按旧契约提示不再生成。
                    if isinstance(seen_response, dict) and seen_response.get("status") == "FAILED":
                        return {"requestId": seen_request_id, "status": "FAILED",
                                "failure": seen_response.get("failure"),
                                "traceId": trace_id, "deduped": True,
                                "reply": seen_response.get("reply") or ""}
                    return {"requestId": seen_request_id, "status": "COMPLETED",
                            "traceId": trace_id, "deduped": True,
                            "reply": "这个问题已经不在等待回复状态，请查看当前待确认事项后重新提交。"}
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
        if (original is None or original["session_id"] != session_id
                or original["report_id"] != report_id):
            raise DesignAgentError("澄清回复找不到原请求，请重新发起设计请求", "REQUEST_NOT_FOUND")
        now_iso = clock.iso(clock.now())

        if original["status"] != "WAITING_CLARIFICATION":
            # 旧问题回复而任务已不在等待：如实说明，不静默吞掉。
            # G4-T2：同一 clientMessageId 的重复回答幂等返回原结果（不再次生成）。
            prior = self.store.find_message_by_client_id(session_id, client_msg_id)
            if prior is not None and isinstance(prior.get("payload"), dict) \
                    and (prior["payload"].get("response") or {}).get("requestId") == request_id:
                prior_response = prior["payload"].get("response") or {}
                return {"requestId": request_id, "status": prior_response.get("status", original["status"]),
                        "traceId": trace_id, "reply": prior_response.get("reply") or prior["content"],
                        "deduped": True}
            self._persist_round(session_id, client_msg_id, text, {
                "reply": "这个问题已经不在等待回复状态，请查看当前待确认事项后重新提交。",
                "requestId": request_id, "status": original["status"], "traceId": trace_id,
            }, request_id=request_id)
            return {"requestId": request_id, "status": original["status"], "traceId": trace_id,
                    "reply": "这个问题已经不在等待回复状态，请查看当前待确认事项后重新提交。"}

        # G4-T2：并发保护前置——B 正在生成时回答 A 仍守 BUSY，拒绝前**不消费 A 的问题**。
        processing = self.store.find_processing_request(session_id)
        if processing is not None and self._lease_valid(processing) \
                and processing["request_id"] != request_id:
            raise DesignAgentError("上一条请求仍在处理中，请等待完成后再发送", "BUSY")
        # 同 clientMessageId 幂等：重复同一回答不再消费问题或再调模型。
        prior_answer = self.store.find_message_by_client_id(session_id, client_msg_id)
        if prior_answer is not None:
            payload = prior_answer.get("payload") or {}
            same = payload.get("clarificationAnswer") == {"questionId": question_id, "text": text}
            return {"requestId": request_id, "status": "WAITING_CLARIFICATION",
                    "reply": "该澄清回复已提交过，原问题仍等待相同内容。" if not same
                    else "该澄清回复已收到并处理中。",
                    "traceId": trace_id,
                    "question": {"questionId": original.get("question_id"),
                                 "text": original.get("question_text")},
                    "deduped": True}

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

        # G4-T2：一次短事务保存回答（消息归属原目标）并置 PROCESSING——
        # 结果关联该回答的 clientMessageId；同 ID 异内容前面已拒绝。
        with self.store.transaction() as conn:
            self.store.insert_message(session_id, "user", text,
                                      {"clarificationAnswer": {"questionId": question_id, "text": text},
                                       "requestId": request_id},
                                      client_msg_id, request_id, now_iso, conn=conn,
                                      target_id=original["target_id"])
            conn.execute(
                "UPDATE design_requests SET conditions_json = ?, question_id = NULL,"
                " question_text = NULL, status = 'PROCESSING', updated_at = ?"
                " WHERE request_id = ?",
                (json.dumps(conditions, ensure_ascii=False), now_iso, request_id))
        execution = self.guard.claim(request_id)
        self._emit_stage(observer, "request_claimed", summary="澄清回复已认领，恢复原目标与基线",
                         requestId=request_id, executionNo=execution["executionNo"],
                         targetId=original["target_id"], baseVersion=int(original["base_version"]))
        # B（20261226）：可信材料=原请求原文+明确关联补答——样例归属核对
        # 范围随恢复链扩展，不得只拿补答文本当原文。
        provenance_text = (original.get("original_text") or "") + "\n" + text
        return await self._run_generation(
            report_id=report_id, session_id=session_id, request_id=request_id,
            user=user, text=text, client_msg_id=client_msg_id, target_id=original["target_id"],
            baseline_template=state["template"],
            base_version=int(original["base_version"]), conditions=conditions,
            execution=execution, observer=observer, trace_id=trace_id,
            round_started=round_started, provenance_text=provenance_text,
            retained_requirements=(original.get("result") or {}).get("requirementCheckpoint"),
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

        if not self._target_exists(state, target_id):
            response = {"reply": "目标组件不存在或已被删除，请重新选择。",
                        "status": "NEED_TARGET", "traceId": trace_id}
            self._persist_round(session_id, client_msg_id, text, response)
            return response

        # 应用后发起新修改：继承仍有效条件（05 §2 两种继承路径）。
        conditions, inherited = self._inherit_conditions(session_id, state, target_id)
        request_id = f"req-{uuid.uuid4().hex[:12]}"
        # G4-T2（20261223）：两个独立判断——
        # ① 父 session 下**任一**在途有效 PROCESSING → BUSY（不按「最新活动任务」猜，
        #    拒绝前不消费任何目标的问题）；② 仅替代**本目标**的等待任务（其他目标
        #    的等待不受影响）。忙检查、替代与新请求预留同事务串行（JSON/SSE 双入口
        #    不能同时通过）。
        with self.store.transaction() as conn:
            processing = conn.execute(
                "SELECT request_id, lease_expires_at FROM design_requests"
                " WHERE session_id = ? AND status = 'PROCESSING'"
                " ORDER BY created_at DESC LIMIT 1", (session_id,)).fetchone()
            if processing is not None:
                probe = dict(processing)
                probe["conditions"] = {}
                probe["result"] = None
                if self._lease_valid(probe):
                    raise DesignAgentError("上一条请求仍在处理中，请等待完成后再发送", "BUSY")
                conn.execute(
                    "UPDATE design_requests SET status = 'SUPERSEDED',"
                    " failure_reason = '租约已过期的处理任务结束', updated_at = ?"
                    " WHERE request_id = ?", (now_iso, probe["request_id"]))
            superseded = conn.execute(
                "UPDATE design_requests SET status = 'SUPERSEDED',"
                " failure_reason = '同目标新设计请求到达，原等待任务结束', updated_at = ?"
                " WHERE session_id = ? AND target_id = ? AND status = 'WAITING_CLARIFICATION'",
                (now_iso, session_id, target_id)).rowcount
        self._superseded_waiting = int(superseded or 0)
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
        self._emit_stage(observer, "context_loaded", summary="当前定义、条件与可用草案已装配",
                         conditions=conditions)
        result = await self._run_generation(
            report_id=report_id, session_id=session_id, request_id=request_id,
            user=user, text=text, client_msg_id=client_msg_id, target_id=target_id,
            baseline_template=state["template"],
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
        text: str, client_msg_id: str, target_id: str, base_version: int, baseline_template: dict,
        provenance_text: str | None = None,
        retained_requirements: list[dict] | None = None,
        conditions: dict, execution: dict,
        observer: Any | None = None, trace_id: str | None = None,
        round_started: float | None = None,
    ) -> dict:
        """ReAct 运行器（§2）：多步模型调用 + 工具执行 + Observation 回送。

        每次认领后的执行构造独立上下文，模型在预算内自由决定调用哪个工具、
        何时给出终答。候选校验失败时在预算内反馈修正；不可修正或预算耗尽
        时收尾失败。旧单次生成分支已下线（§4），本入口是唯一的生成路径。
        """
        # §3.1：请求级临时模板工作区。同目标同基线的有效草案作为工作副本起点。
        existing = self.store.proposal_waiting_for_target(session_id, "component", target_id)
        if existing is not None and existing.get("report_id") != report_id:
            existing = None
        proposal_component = None
        proposal_supply = None
        proposal_period = ""
        proposal_params: dict = {}
        if existing is not None and int(existing.get("base_version") or 0) == int(base_version):
            rev = self.store.get_revision(
                existing["proposal_id"], int(existing["current_revision"]))
            draft_component = (rev or {}).get("component_after")
            if isinstance(draft_component, dict) and draft_component.get("id") == target_id:
                proposal_component = draft_component
                if rev.get("supply_id"):
                    proposal_supply = self.store.get_supply(rev["supply_id"])
                    if proposal_supply:
                        proposal_period = str((proposal_supply.get("window") or {}).get("period") or "")
                        for sig in proposal_supply.get("signatures") or []:
                            slot_id = sig.get("slotId")
                            if slot_id and sig.get("params"):
                                proposal_params[slot_id] = sig["params"]
        # A4.3：没有待确认草案可继承时，从版本凭据关联取当前版本该目标的
        # 已应用供数——跨午夜续修/纯样式修改沿用已固定窗口，不重新解释「昨日」。
        if proposal_supply is None:
            link = self.store.latest_version_preview_at_or_before(
                report_id, target_id, int(base_version))
            if link is not None and link.get("supply_id"):
                applied_supply = self.store.get_supply(link["supply_id"])
                if applied_supply is not None:
                    proposal_supply = applied_supply
                    proposal_period = str((applied_supply.get("window") or {}).get("period") or "")
                    for sig in applied_supply.get("signatures") or []:
                        slot_id = sig.get("slotId")
                        if slot_id and sig.get("params"):
                            proposal_params.setdefault(slot_id, sig["params"])
        request_record = self.store.get_request(request_id) or {}
        original_text = request_record.get("original_text") or text
        original_id = request_record.get("original_msg_id") or client_msg_id
        answer_messages = {
            m["client_msg_id"]: m["content"]
            for m in self.store.list_messages_for_target(session_id, target_id)
            if m.get("request_id") == request_id and m.get("role") == "user"
            and m.get("client_msg_id") and (m.get("payload") or {}).get("clarificationAnswer")
        } if conditions.get("answered") else {}
        trial_service = TrialService(
            self.store, report_id=report_id, session_id=session_id, request_id=request_id,
            target_id=target_id, base_version=int(base_version), user=user,
            baseline_template=baseline_template, conditions=conditions,
            proposal_component=proposal_component, proposal_supply=proposal_supply,
            proposal_period=proposal_period, proposal_params=proposal_params,
            renderer=self.renderer,
            user_text=(provenance_text or text), source_text=original_text,
            original_message_id=original_id, related_messages=answer_messages,
            stage_callback=lambda stage, status, **fields: self._emit_stage(
                observer, stage, status=status, **fields),
            retained_requirements=retained_requirements,
        )
        try:
            current = trial_service.trial.get_current_component()
            if current is None:
                return self._fail_round(
                    report_id, session_id, request_id, client_msg_id, execution,
                    reason=f"目标组件 {target_id} 不存在", code="TARGET_GONE",
                    user_message="目标组件不存在，请重新选择。", trace_id=trace_id,
                )
            context = project_component_context(current, {"structure", "constraints"})
            original = (self.store.get_request(request_id) or {}).get('original_text') or text
            answers = [m['content'] for m in self.store.list_messages_for_target(session_id, target_id)
                       if m['request_id'] == request_id and m['role'] == 'user'
                       and (m.get('payload') or {}).get('clarificationAnswer')] if conditions.get('answered') else []
            # B（20261226）：实体 ID 集——组件自身 + 计划数据集 + 槽位，供
            # 普通问题的实体锚定判定（选项/正文引用真实目标才可问用户）。
            _entity_ids = [target_id]
            _cur = current if isinstance(current, dict) else {}
            _plan = _cur.get("displayDataPlan") if isinstance(_cur.get("displayDataPlan"), dict) else {}
            _entity_ids += [str(d.get("id")) for d in (_plan.get("datasets") or [])
                            if isinstance(d, dict) and d.get("id")]
            _entity_ids += [str(s.get("id")) for s in (_cur.get("dataSlots") or [])
                            if isinstance(s, dict) and s.get("id")]
            selection_ids = [s["id"] for s in (baseline_template.get("sections") or [])
                             if isinstance(s, dict) and s.get("id")]
            gate = ClarificationGate(original, conditions, current, answers,
                                     entity_ids=_entity_ids, selection_ids=selection_ids)
            env = {
                "kind": "component_design", "reportId": report_id, "targetId": target_id,
                "baseVersion": base_version, "target": context["component"],
                "targetSource": "pendingProposal" if proposal_component is not None else "baseline",
                "constraints": context["constraints"],
                "userText": text, "conditions": conditions,
                **({"exampleSourceMessages": [{"messageId": mid, "text": value}
                                               for mid, value in answer_messages.items()]}
                   if answer_messages else {}),
                "retainedRequirements": trial_service.requirements_identity(),
                **({'originalUserText': original, 'confirmedAnswers': answers} if answers else {}),
                "memoryDigest": self._memory_digest(session_id, target_id),
                "allowedScope": ("目标组件内部结构、文字、样式、图型与 options、指标项、表格列、"
                                 "文本块与多元子项均可按组件模型编辑；外层布局、其他组件与报表主题不可改"),
            }
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(env, ensure_ascii=False)},
            ]
        except Exception as exc:
            return self._fail_round(
                report_id, session_id, request_id, client_msg_id, execution,
                reason=f"组件上下文装配失败（{type(exc).__name__}）", code="CONTEXT_LOAD_FAILED",
                user_message="本轮未能读取组件上下文，报表未修改；可重试。", trace_id=trace_id,
            )
        tool_decls = tool_declarations()
        tool_declaration_chars = len(json.dumps(tool_decls, ensure_ascii=False))
        handlers = await make_tool_handlers(self.workspace, self.store, {
            "reportId": report_id, "targetId": target_id,
            "baseVersion": base_version, "user": user,
        }, trial=trial_service, renderer=self.renderer)

        budget = max(1, self.settings.round_model_budget)
        max_tool_calls = budget * 2
        model_calls_used = 0
        feedback_pending = False
        tool_calls_used = 0
        diagnostics: dict = {}
        turn = None  # 最近一次模型回合（决策证据的正文/工具参数长度来源）
        outcome: dict | None = None
        trial_outcome: TrialOutcome | None = None  # 已接受的试做结果（§3.6）
        trace = getattr(observer, 'trace', None)
        trial_number = 0
        trial_trace_fields: dict = {}
        call_duration: int | str = 'unknown'

        def _structured(stage: str, summary: str, fields: dict, detail: dict, *, replay=None) -> None:
            usage = call_diagnostics.get('usageDetail') or {}
            metrics = {key: usage[key] if type(usage.get(key)) is int else 'unknown'
                       for key in ('promptTokens', 'completionTokens', 'reasoningTokens', 'cachedTokens')}
            trace.requirement_event(stage, summary=summary, fields={
                'requestId': request_id, 'modelCallIndex': call_index, 'durationMs': call_duration,
                'usageDetail': metrics, **_budget_fields(), **fields,
            }, detail=detail, replay=replay)

        def _review_trace(stage: str, request: dict, *, submitted=None, verdict=None) -> None:
            if trace is None:
                return
            try:
                verdict = verdict or {}
                facts = request.get('facts') or {}
                identity = request.get('candidateIdentity') or {}
                checks = review_trace_rows(facts.get('programVerdicts') or [], phase='program-measurement')
                unmet = review_trace_rows(verdict.get('unmet') or [], phase='review-adjudication')
                missing = review_trace_rows(verdict.get('unmeasured') or [], phase='program-measurement')
                for row in unmet:
                    row.update(category='unmet', repair='correct-candidate-or-supply')
                for row in missing:
                    row.update(category='evidence-missing', repair='rerun-trial-with-measurement')
                findings = (submitted or {}).get('findings')
                omission_count = len(verdict.get('omissions') or [])
                ids = [trace_label(r.get('id')) for r in request.get('requirements') or []]
                review_detail = {'requirementIds': ids, 'programVerdicts': checks, 'unmet': unmet,
                                 'unmeasured': missing, 'submittedReviewId': trace_label((submitted or {}).get('reviewId')),
                                 'verdictMessage': trace_value(verdict['message']) if 'message' in verdict else None}
                if 'formatIssue' in verdict:
                    review_detail['formatIssue'] = verdict['formatIssue']
                _structured(stage, '复核链路诊断', {
                    **(trial_trace_fields if request else {}), 'phase': {
                        'review_request_assembled': 'message-assembly', 'review_adjudicated': 'review-adjudication',
                        'review_revoked': 'review-revocation'}[stage],
                    'entry': trial_trace_fields.get('entry') if request else 'review',
                    'reviewId': trace_label(request.get('reviewId')),
                    'trialRevision': identity.get('trialRevision'),
                    'requirementVersion': trace_label(request.get('requirementVersion')),
                    'componentHash': trace_label(identity.get('componentHash')),
                    'supplyHash': trace_label(identity.get('supplyHash')),
                    'measurementVersion': trace_label((facts.get('measurement') or {}).get('measurementVersion'))
                    or trial_trace_fields.get('measurementVersion', 'unknown'),
                    'requirementCount': len(ids), 'requirementsTruncated': len(ids) > trace.STRUCTURED_PREVIEW_LIMIT,
                    'verdictCode': trace_label(verdict.get('code')),
                    'unmetCount': len(unmet), 'unmetTruncated': len(unmet) > trace.STRUCTURED_PREVIEW_LIMIT,
                    'diagnosticCount': len(checks) + len(unmet) + len(missing),
                    'diagnosticTruncated': len(checks) + len(unmet) + len(missing) > trace.STRUCTURED_PREVIEW_LIMIT,
                    'omissionCount': omission_count,
                }, review_detail, replay={
                    'findings': [{**row, 'met': item.get('met') if type(item.get('met')) is bool else None}
                                 for item in (findings if isinstance(findings, list) else [])[:64]
                                 if isinstance(item, dict) for row in review_trace_rows([item], phase='model-review')],
                    'omissions': trace_value((submitted or {}).get('omissions')),
                } if submitted is not None else None)
            except Exception as exc:  # noqa: BLE001 — only observation
                logger.warning('review trace lost stage=%s err=%s', stage, type(exc).__name__)

        review_message = None
        trial_feedback = None
        tool_history = []
        observations = set()
        repeated_strategies = set()
        remeasured = set()

        def _compact_history() -> None:
            active = trial_service.review_request_message()
            stale = []
            if review_message is not None and (not active or active['reviewId'] != review_message[0]):
                stale.append(review_message[1])
            # Keep the latest tool batch intact, including all matching tool responses.
            for batch in tool_history[:-1]:
                stale.extend(batch)
            del tool_history[:-1]
            stale_ids = {id(message) for message in stale}
            messages[:] = [message for message in messages if id(message) not in stale_ids]

        def _input_metrics() -> dict:
            segments = dict.fromkeys(("system", "initialContext", "toolCalls",
                                      "toolResults", "reviewRequest", "feedback"), 0)
            for index, message in enumerate(messages):
                if index < 2:
                    segment = ("system", "initialContext")[index]
                elif message is (review_message[1] if review_message else None):
                    segment = "reviewRequest"
                elif message["role"] == "tool":
                    segment = "toolResults"
                elif message.get("tool_calls"):
                    segment = "toolCalls"
                else:
                    segment = "feedback"
                segments[segment] += len(json.dumps(message, ensure_ascii=False))
            # Preserve inputChars as the serialized messages array, including brackets and separators.
            return {"inputChars": sum(segments.values()) + 2 + 2 * max(0, len(messages) - 1),
                    "inputSegmentChars": segments, "toolDeclarationChars": tool_declaration_chars}

        def _send_trial_feedback(data: dict, *, prefix="") -> None:
            nonlocal trial_feedback
            messages[:] = [message for message in messages if message is not trial_feedback]
            trial_feedback = {"role": "user", "content": prefix + json.dumps(data, ensure_ascii=False, default=str)}
            messages.append(trial_feedback)

        def _send_review_request() -> bool:
            nonlocal review_message, trial_feedback
            _compact_history()
            request = trial_service.review_request_message()
            if request is None or (review_message and review_message[0] == request['reviewId']):
                return False
            messages[:] = [message for message in messages if message is not trial_feedback]
            trial_feedback = None
            message = {"role": "user", "content": json.dumps(
                {"role": "review-request", **request}, ensure_ascii=False)}
            review_message = request['reviewId'], message
            messages.append(message)
            _review_trace('review_request_assembled', request)
            return True

        def _observe_progress(key: str, strategy: str) -> bool:
            if key not in observations:
                observations.add(key)
                return True
            if (key, strategy) in repeated_strategies:
                return False
            repeated_strategies.add((key, strategy))
            offer = trial_service.pending_repair_info()
            messages.append({"role": "user", "content": json.dumps({
                "kind": "generation_progress", "code": "REPEATED_ATTEMPT",
                "instruction": (offer["instruction"] if offer else
                                "内容与现有证据没有进展；请针对失败事实改变修正方式，不要重交原稿或旧复核。"),
            }, ensure_ascii=False)})
            return True
        latest_trial: TrialOutcome | None = None
        last_trial_failure: TrialOutcome | None = None
        review_unmet = False
        replies_without_progress = 0

        def _trace_retained() -> list:
            if trace is not None:
                try:
                    return trial_service.retained_requirements()
                except Exception as exc:  # noqa: BLE001 — only observation
                    logger.warning('retained requirement snapshot lost err=%s', type(exc).__name__)
            return []

        def _record_trial(submission: dict, result: TrialOutcome, *, entry: str,
                          before: list, tool_id=None, pending_before=None, trace_submission=None) -> None:
            nonlocal latest_trial, last_trial_failure, review_unmet, replies_without_progress
            nonlocal trial_number, trial_trace_fields
            gate.observe_trial(submission, result.issues_as_dicts(), observation=result.observation)
            if result.ok or latest_trial is None or latest_trial.code != result.code:
                replies_without_progress = 0
            latest_trial = result
            last_trial_failure = None if result.ok else result
            review_unmet = False
            trial_trace_fields = {}
            if trace is None:
                return
            trial_number += 1
            try:
                if trace_submission is not None:
                    submission = trace_submission
                observation = result.observation or {}
                effective = observation.get('requirements') or {}
                retained = trial_service.requirements_identity()
                repair = (trial_service.pending_repair_info() or {}) if not result.ok else {}
                raw = submission.get('requirements')
                mode = 'explicit' if 'requirements' in submission else 'inherit'
                if entry == 'tool-repair':
                    mode = 'repair-snapshot'
                detail = requirement_changes(before, trial_service.retained_requirements(), raw if isinstance(raw, list) else None,
                                             result.issues, mode=mode, effective_ids=effective.get('ids') or [])
                render = result.render or {}
                proof = result.proof or {}
                review = observation.get('review') or {}
                facts = review.get('facts') or {}
                trial_trace_fields = {
                    'entry': entry, 'toolCallId': trace_label(tool_id),
                    'templateId': result.template_id,
                    'attemptId': trace_label(repair.get('attemptId')) or f'{trace.trace_id}-trial-{trial_number}',
                    'parentAttemptId': trace_label(submission.get('attemptId')) or pending_before,
                    'trialRevision': result.trial_revision, 'reviewId': trace_label(review.get('reviewId')),
                    'requirementVersion': trace_label(effective.get('version')),
                    'componentHash': trace_label(proof.get('componentHash')) or (
                        trace_value(submission['componentAfter'])['sha256'] if 'componentAfter' in submission else None),
                    'supplyHash': trace_label(proof.get('supplyHash')) or (
                        trace_value(submission['supply'])['sha256'] if 'supply' in submission else None),
                    'measurementVersion': trace_label(proof.get('measurementVersion')
                                                      or (facts.get('measurement') or {}).get('measurementVersion')
                                                      or (render.get('target') or {}).get('measurementVersion')) or 'unknown',
                    'evidenceRef': trace_label(proof.get('measurementHash') or proof.get('rendererConfirmedInputHash')),
                }
                count = len(raw) if isinstance(raw, list) else None
                ids = detail['retainedIds']
                limit = trace.STRUCTURED_PREVIEW_LIMIT
                detail['submittedType'] = type(raw).__name__ if mode == 'explicit' else None
                detail['programVerdicts'] = review_trace_rows((review.get('facts') or {}).get('programVerdicts') or [],
                                                             phase='program-measurement')
                detail['issuePaths'] = [{'path': trace_label(i.path), 'stage': trace_label(i.stage),
                                         'code': trace_label((i.details or {}).get('code'))} for i in result.issues]
                diagnostic_count = len(detail['changes']) + len(detail['programVerdicts'])
                _structured('trial_requirement_state', '本次试做所用的需求清单状态', {
                    **trial_trace_fields, 'phase': 'requirement-comparison', 'trialCode': result.code,
                    'requirementsMode': mode, 'submittedRequirementCount': count,
                    'retainedRequirementsVersion': trace_label(retained['version']),
                    'retainedRequirementIds': ids[:limit], 'retainedRequirementCount': len(ids),
                    'requirementsTruncated': max(count or 0, len(ids), len(detail['effectiveIds'])) > limit,
                    'diagnosticCount': diagnostic_count, 'diagnosticTruncated': diagnostic_count > limit,
                }, detail, replay={key: trace_value(submission[key]) for key in
                                   ('componentAfter', 'supply', 'requirements', 'repairs') if key in submission})
            except Exception as exc:  # noqa: BLE001 — only observation
                logger.warning('trial requirement trace lost err=%s', type(exc).__name__)

        def _record_rejected_trial(code: str, message: str, *, entry='candidate', tool_id=None) -> None:
            trial_service.invalidate_candidate()
            _record_trial({}, TrialOutcome(ok=False, code=code, issues=[
                TrialIssue("contract", "$", message),
            ]), entry=entry, tool_id=tool_id, before=_trace_retained())
        outcome_error = ""
        model_call_base = int(execution.get("executionNo") or 1)
        renew_task = self._start_lease_renewal(request_id, execution["token"])

        def _budget_fields():
            left = self._round_seconds_left(round_started)
            return {'modelCallsRemaining': budget - model_calls_used,
                    'remainingMs': None if left is None else round(left * 1000)}

        def _decide(action: str, *, kind: str = "", reason: str = "", next_step: str = "",
                    review_id: str | None = None, trial_revision: int | None = None,
                    requirement_id: str | None = None, issue_path: str | None = None,
                    trial_code: str | None = None, unmet_ids: list | None = None,
                    omission_count: int | None = None, call_phase: str = "after-response",
                    gate_assoc: str | None = None, gate_decision: str | None = None,
                    raw_reason: str | None = None) -> None:
            """A（20261225 补修）：每条继续/成功/拒绝/终止路径记录一条可关联的
            决策（白名单持久化，可从新连接读回）。分清发起与已收到回包。
            B（20261226）：澄清门增记原始 reason 枚举、问题关联与放行/退回原因。"""
            fields: dict = {"decisionAction": action, "callPhase": call_phase,
                            "decisionKind": kind or "",
                            "decisionReason": (reason or "")[:200],
                            "nextStep": (next_step or "")[:120]}
            if gate_assoc:
                fields["gateAssoc"] = str(gate_assoc)[:80]
            if gate_decision:
                fields["gateDecision"] = str(gate_decision)[:60]
            if raw_reason:
                fields["rawReason"] = str(raw_reason)[:40]
            if review_id:
                fields["reviewId"] = review_id
            if trial_revision is not None:
                fields["trialRevision"] = int(trial_revision)
            if requirement_id:
                fields["requirementId"] = requirement_id[:80]
            if issue_path:
                fields["issuePath"] = issue_path[:120]
            if trial_code:
                fields["trialCode"] = trial_code[:60]
            if unmet_ids:
                fields["unmetIds"] = ",".join(trace_label(x) or 'unknown' for x in unmet_ids[:6])
                fields["unmetCount"] = len(unmet_ids)
                fields["unmetTruncated"] = len(unmet_ids) > 6
            if omission_count is not None:
                fields["omissionCount"] = int(omission_count)
            # 最近一次模型调用的实际指标（发起阶段的决策无回包指标）
            if call_phase == "after-response" and call_diagnostics:
                fields["finishReason"] = str(call_diagnostics.get("finishReason") or "")[:40]
                usage = str(call_diagnostics.get("usage") or "")
                if "completion=" in usage:
                    try:
                        fields["completionTokens"] = int(usage.split("completion=")[1].split()[0])
                    except (IndexError, ValueError):
                        pass
                if turn is not None:
                    fields["contentLength"] = len(turn.content or "")
                    if turn.tool_calls:
                        fields["toolArgsLength"] = sum(len(t.arguments or "") for t in turn.tool_calls)
            self._emit_stage(observer, "decision", decision=action, **fields, **_budget_fields())

        async def _react_fail(code: str, reason: str, user_message: str) -> dict:
            result = self._fail_round(
                report_id, session_id, request_id, client_msg_id, execution,
                reason=reason, user_message=user_message, code=code, trace_id=trace_id,
            )
            self._emit_stage(observer, 'round_failed', status='failed', error_code=code, **_budget_fields())
            return result

        async def _fail_no_progress():
            _decide("terminal", kind="no-progress", reason="repeated content, failure and evidence",
                    next_step="fail-round:GENERATION_NO_PROGRESS")
            return await _react_fail("GENERATION_NO_PROGRESS", "相同内容与证据重复失败，未取得修正进展",
                                     "本轮未能修正候选，报表未修改；输入已保留，可重试。")

        try:
            while model_calls_used < budget:
                self.guard.assert_lease_valid(request_id, execution['token'])
                # 显式停止（关卡 B 复审第六轮）：用户主动停止与断流区分。
                if self.store.get_request_stop_requested(request_id):
                    renew_task.cancel()
                    _decide("terminal", kind="stopped-by-user", reason="stop requested",
                            next_step="fail-round:STOPPED_BY_USER", call_phase="pre-call")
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
                    _decide("terminal", kind="deadline", reason="round deadline before call",
                            next_step="fail-round:DEADLINE_TIMEOUT", call_phase="pre-call")
                    return await _react_fail(
                        "DEADLINE_TIMEOUT", f"全轮截止时间已到（已用 {model_calls_used} 次模型调用）",
                        "本轮处理时间已到，报表未修改；可重试。")

                # ---- 模型调用 ----
                _compact_history()
                scoped_review = trial_service.has_pending_template_review()
                call_messages = messages
                if scoped_review:
                    call_messages = [{"role": "system", "content": (
                        "你只负责一次有限范围的预设模板复核。严格按照 review-request 的 instruction "
                        "返回单个 JSON 对象，不输出解释、Markdown 或候选。"
                    )}, review_message[1]]
                model_calls_used += 1
                call_index = model_call_base + model_calls_used - 1
                call_diagnostics: dict = {}
                self._emit_stage(observer, "model_started",
                                 summary=f"ReAct 迭代 {model_calls_used}/{budget} 模型调用开始",
                                 mode=self.settings.agent_impl, modelCallIndex=call_index,
                                 **_input_metrics(), **_budget_fields())
                call_started = clock.monotonic()

                def _finish_call(status='ok', **extra):
                    nonlocal call_duration
                    call_duration = round((clock.monotonic() - call_started) * 1000)
                    self._emit_stage(observer, 'model_finished', status=status, modelCallIndex=call_index,
                                     duration_ms=call_duration,
                                     **_budget_fields(), **extra)

                try:
                    deadline_seconds = self._round_seconds_left(round_started)
                    if deadline_seconds == 0:
                        model_calls_used -= 1
                        _decide("terminal", kind="deadline", reason="budget exhausted before call",
                                next_step="fail-round:DEADLINE_TIMEOUT", call_phase="pre-call")
                        return await _react_fail('DEADLINE_TIMEOUT', '模型调用前整轮时间已到',
                                                 '本轮处理时间已到，报表未修改；可重试。')
                    _turn_coro = self.model_client.call_turn(
                        call_messages, tools=None if scoped_review else tool_decls,
                        on_delta=self._delta_forwarder(observer, call_index),
                        diagnostics_out=call_diagnostics,
                        timeout=deadline_seconds,
                    )
                    # 编排层 wait_for 兜底 deadline（fake 不感知 timeout 参数）
                    turn = await asyncio.wait_for(_turn_coro, timeout=deadline_seconds)
                except asyncio.CancelledError:
                    _finish_call('cancelled')
                    raise
                except ExecutionSuperseded:
                    _finish_call('failed', errorCode='EXECUTION_SUPERSEDED')
                    raise
                except Exception as exc:  # noqa: BLE001
                    code = 'MODEL_CALL_FAILED'
                    if isinstance(exc, TimeoutError) and self._round_seconds_left(round_started) == 0:
                        code = 'DEADLINE_TIMEOUT'
                    elif isinstance(exc, DesignModelTimeoutError):
                        code = 'MODEL_TIMEOUT'
                    _finish_call('failed', errorCode=code)
                    renew_task.cancel()
                    _decide("terminal", kind="model-call-failed", reason=code,
                            next_step="fail-round:" + code)
                    return await _react_fail(
                        code, f"模型调用失败（{type(exc).__name__}）",
                        "本轮生成失败，报表未修改；已保留你的输入，可点击重试。")
                _finish_call(summary=f"ReAct 迭代 {model_calls_used} 返回",
                             mode=call_diagnostics.get('mode', self.settings.agent_impl),
                             finishReason=call_diagnostics.get('finishReason'),
                             usage=call_diagnostics.get('usage'),
                             usageDetail=call_diagnostics.get('usageDetail'),
                             firstContentMs=call_diagnostics.get('firstContentMs'),
                             firstToolMs=call_diagnostics.get('firstToolMs'))
                if feedback_pending:
                    self._emit_stage(observer, 'clarification_feedback_sent', modelCallIndex=call_index,
                                     returnedToModel=True)
                    feedback_pending = False
                self.guard.assert_lease_valid(request_id, execution['token'])
                if self._round_seconds_left(round_started) == 0:
                    _decide("terminal", kind="deadline", reason="round deadline after response",
                            next_step="fail-round:DEADLINE_TIMEOUT")
                    return await _react_fail('DEADLINE_TIMEOUT', '模型返回时整轮时间已到',
                                             '本轮处理时间已到，报表未修改；可重试。')

                # ---- 工具调用 ----
                if scoped_review and turn.has_tool_calls:
                    return await _react_fail("TEMPLATE_SCOPE_REVIEW_FAILED", "模板语义复核不得调用工具",
                                             "模板复核未完成，报表未修改；可重试。")
                if turn.has_tool_calls:
                    batch_start = len(messages)
                    progress_checks = []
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
                    outcome = None
                    for tc in turn.tool_calls:
                        tool_calls_used += 1
                        self._emit_stage(observer, "tool_started",
                                         summary=f"工具 {tc.name} 开始",
                                         toolName=tc.name, toolCallId=tc.id)
                        if tool_calls_used > max_tool_calls:
                            if tc.name == "trial_component_change":
                                _record_rejected_trial("TOOL_BUDGET_EXHAUSTED", "工具次数已用完", entry='tool', tool_id=tc.id)
                            self._emit_stage(observer, 'tool_finished', status='failed', toolName=tc.name,
                                             toolCallId=tc.id, errorCode='TOOL_BUDGET_EXHAUSTED')
                            messages.append({"role": "tool", "tool_call_id": tc.id,
                                             "content": json.dumps({"error": "TOOL_BUDGET_EXHAUSTED"})})
                            continue
                        # 参数解析
                        try:
                            args = json.loads(tc.arguments)
                        except (json.JSONDecodeError, TypeError):
                            if tc.name == "trial_component_change":
                                _record_rejected_trial("INVALID_ARGUMENTS", "工具参数不是合法 JSON", entry='tool', tool_id=tc.id)
                            messages.append({"role": "tool", "tool_call_id": tc.id,
                                             "content": json.dumps({"error": "INVALID_ARGUMENTS"})})
                            self._emit_stage(observer, "tool_finished", status="failed",
                                             summary="工具参数解析失败", toolName=tc.name, toolCallId=tc.id,
                                             errorCode='INVALID_ARGUMENTS')
                            continue
                        # 作用域校验
                        from app.tools.component_tools import validate_tool_args
                        scope_err = validate_tool_args(tc.name, args)
                        if scope_err:
                            if tc.name == "trial_component_change":
                                _record_rejected_trial("SCOPE_ERROR", scope_err, entry='tool', tool_id=tc.id)
                            messages.append({"role": "tool", "tool_call_id": tc.id,
                                             "content": json.dumps({"error": "SCOPE_ERROR", "message": scope_err})})
                            self._emit_stage(observer, "tool_finished", status="failed",
                                             summary="工具作用域拒绝", toolName=tc.name, toolCallId=tc.id,
                                             errorCode='SCOPE_ERROR')
                            continue
                        # 执行
                        handler = handlers.get(tc.name)
                        if handler is None:
                            messages.append({"role": "tool", "tool_call_id": tc.id,
                                             "content": json.dumps({"error": "UNKNOWN_TOOL", "name": tc.name})})
                            self._emit_stage(observer, "tool_finished", status="failed",
                                             summary="未知工具", toolName='unknown', toolCallId=tc.id,
                                             errorCode='UNKNOWN_TOOL')
                            continue
                        trace_before = _trace_retained() if tc.name == 'trial_component_change' else []
                        result = await handler(args)
                        if result.trial_outcome is not None:
                            entry = ('tool-template' if 'templateId' in args or 'templateArgs' in args else
                                     'tool-repair' if 'attemptId' in args or 'repairs' in args else 'tool')
                            _record_trial(args, result.trial_outcome, before=trace_before,
                                          entry=entry, tool_id=tc.id)
                            if not result.ok:
                                progress_checks.append((trial_service.progress_key(
                                    result.trial_outcome.code, result.trial_outcome.issues),
                                    'repair' if 'attemptId' in args else 'full'))
                            else:
                                progress_checks.clear()
                        elif tc.name == "trial_component_change" and not result.ok:
                            _record_rejected_trial(result.error_code, result.error_message, entry='tool', tool_id=tc.id)
                        # A4.5 + G3（20261223）：失败原因留在 Trace——原有简短摘要
                        # 之上附加白名单、脱敏、限长的结构化诊断（与模型看到的
                        # observation 同源投影）；沿用 toolCallId 关联模型轮次。
                        fail_fields = {} if result.ok else {
                            "errorCode": result.error_code,
                            "errorMessage": (result.error_message or "")[:300],
                            "diagnostics": self._trace_diag(
                                observer, [i.get("details") for i in
                                           (result.data or {}).get("issues") or []]),
                        }
                        self._emit_stage(observer, "tool_finished",
                                         status="ok" if result.ok else "failed",
                                         summary=f"工具 {tc.name} {'成功' if result.ok else '失败'}",
                                         toolName=tc.name, toolCallId=tc.id, **fail_fields)
                        messages.append({"role": "tool", "tool_call_id": tc.id,
                                         "content": json.dumps(result.data, ensure_ascii=False, default=str)})
                    # 先补齐同批工具回执；多个试做只复核最后仍有效的待定尝试。
                    tool_history.append(messages[batch_start:])
                    if progress_checks and not _observe_progress(*progress_checks[-1]):
                        return await _fail_no_progress()
                    if _send_review_request():
                        self._emit_stage(observer, "review_pending",
                                         summary="工具试做通过程序硬检查，等待语义复核")
                    elif latest_trial and latest_trial.ok and latest_trial.template_id and latest_trial.code == 'TRIAL_OK':
                        trial_outcome = latest_trial
                        outcome = {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": text}
                        _decide("accept-draft", kind="template-trial-accepted", trial_code=latest_trial.code,
                                reason="template-program",
                                trial_revision=latest_trial.trial_revision, next_step="finish-round:candidate-draft")
                        break
                    continue  # 工具结果送回下一轮模型调用

                # ---- 终答：无工具调用 → 解析最终 JSON ----
                raw = turn.content
                try:
                    outcome = parse_model_output(raw)
                except ValueError as exc:
                    if scoped_review:
                        return await _react_fail("TEMPLATE_SCOPE_REVIEW_FAILED", "模板语义复核返回格式错误",
                                                 "模板复核未完成，报表未修改；可重试。")
                    # 可修正的结果格式错误：反馈安全摘要，留在预算内修正
                    _decide("returned-to-model", kind="invalid-json", reason=str(exc)[:160],
                            next_step="resend:parse-feedback")
                    messages.append({"role": "user",
                                     "content": f"输出解析失败：{exc}。请输出合法 JSON（kind=reply|clarification|candidate）。"})
                    continue

                kind = outcome.get("kind")
                if scoped_review and kind != "review":
                    return await _react_fail("TEMPLATE_SCOPE_REVIEW_FAILED", "模板语义复核必须返回 review",
                                             "模板复核未完成，报表未修改；可重试。")
                if kind == 'clarification':
                    try:
                        feedback = gate.check(outcome)
                    except Exception as exc:
                        return await _react_fail('CLARIFICATION_CHECK_FAILED',
                                                 f'字段事实核对失败（{type(exc).__name__}）',
                                                 '未能核对展示能力，本轮未修改报表，可重试。')
                    self._emit_stage(observer, 'clarification_checked', modelCallIndex=call_index,
                                     decision='correct' if feedback is not None else 'allow',
                                     ruleVersion=gate.RULE_VERSION, claimCount=len(gate.last_results),
                                     claimResults=gate.last_results[:32],
                                     **{k: v for k, v in (gate.last_detail or {}).items()
                                        if k in ('rawReason', 'questionField', 'claimCountRaw',
                                                 'verifiedCount', 'gateAssoc', 'gateDecision')})
                    _decide("allow-question" if feedback is None else "returned-to-model",
                            kind="clarification-" + ("allow" if feedback is None else "evidence-request"),
                            reason=f"claims={len(gate.last_results)}",
                            gate_assoc=(gate.last_detail or {}).get('gateAssoc'),
                            gate_decision=(gate.last_detail or {}).get('gateDecision'),
                            raw_reason=(gate.last_detail or {}).get('rawReason'),
                            next_step="break:ask-user" if feedback is None else "resend:evidence-request")
                    if feedback is not None:
                        feedback_pending = True
                        messages.append({'role': 'assistant', 'content': raw})
                        messages.append({'role': 'user', 'content': json.dumps(feedback, ensure_ascii=False)})
                        outcome = None
                        continue
                if kind == "reply" and gate.matches_rejected(str(outcome.get("reply") or "")):
                    # D-4：被拒问题改成 reply 绕过验证 → 同一请求内退回模型，
                    # 不作为成功回复送出（普通咨询不受影响）。
                    self._emit_stage(observer, "clarification_checked", modelCallIndex=call_index,
                                     decision="correct", ruleVersion=gate.RULE_VERSION,
                                     claimCount=0, claimResults=["rejected-reply-replay"])
                    messages.append({"role": "user", "content": json.dumps(
                        {"kind": "clarification_feedback", "facts": [],
                         "issues": ["该文本与先前被驳回的问题相同，不得以 reply 绕过；"
                                    "请重写问题或给出结构化 claims。"],
                         "instruction": RECONSIDER + PROTOCOL}, ensure_ascii=False)})
                    outcome = None
                    continue
                if kind == "reply" and review_unmet:
                    # 保留复核明确未满足时的回复契约，由后台按实况说明。
                    outcome["reply"] = "本轮复核发现仍有要求未满足，未生成待确认草案，报表未修改。"
                    break
                if kind == "reply" and latest_trial is not None:
                    replies_without_progress += 1
                    last_fail_code = (last_trial_failure.code
                                      if last_trial_failure is not None else latest_trial.code)
                    if replies_without_progress > 1:
                        renew_task.cancel()
                        _decide("terminal", kind="reply-unfinished-generation",
                                reason=f"repeated finish-claim after {last_fail_code}",
                                next_step="fail-round:GENERATION_UNFINISHED")
                        return await _react_fail(
                            'GENERATION_UNFINISHED',
                            f'生成未完成（最近一次试做：{last_fail_code}），'
                            '模型两次以回复替代修正',
                            '本轮生成未完成，报表未修改；已保留你的输入，可点击重试。')
                    _decide("returned-to-model", kind="reply-during-generation",
                            reason=f"reply after trial failure ({last_fail_code})",
                            next_step="resend:continue-generation")
                    self._emit_stage(observer, "reply_rejected",
                                     status="failed", modelCallIndex=call_index,
                                     summary="生成未完成时收到回复终答，退回继续修正")
                    trial_summary = []
                    if last_trial_failure is not None:
                        for i in last_trial_failure.issues[:3]:
                            trial_summary.append({"path": i.path,
                                                  "code": (i.details or {}).get("code")
                                                  if isinstance(i.details, dict) else None,
                                                  "message": (i.message or "")[:160]})
                    messages.append({'role': 'assistant', 'content': raw})
                    messages.append({'role': 'user', 'content': json.dumps({
                        "kind": "generation_feedback",
                        "state": {"generationAttempted": True,
                                  "lastTrialCode": last_fail_code,
                                  "lastTrialIssues": trial_summary},
                        "issues": ["生成任务尚未完成（最近试做未通过或尚未复核）。"
                                   "不得以回复宣称完成、不得要求用户提供数据集 ID、"
                                   "原文引用片段或坐标等内部格式；如确需用户决定"
                                   "业务信息，请输出 clarification 并给出结构化"
                                   " claims。请继续修正候选并重新试做。"],
                        "instruction": "继续本轮生成任务；保持既有要求不被放宽。"},
                        ensure_ascii=False)})
                    outcome = None
                    continue
                if kind in ("reply", "clarification"):
                    break  # 终答：跳出循环

                # B（20261225 补修）：没有待定复核却带完整候选 → 模型把 candidate
                # 误标为 review；按候选处理（落回下方候选路径），避免整轮白耗。
                if (kind == "review" and trial_service.review_request_message() is None
                        and isinstance(outcome.get("componentAfter"), dict)):
                    _decide("relabel-as-candidate", kind="review-mislabeled-candidate",
                            reason="no pending review but componentAfter present",
                            next_step="process-as-candidate")
                    kind = "candidate"
                if kind == "review":
                    # G4：复核回合（内部输出，不新增用户可见终答类别）。
                    # reviewId 必须在裁决前捕获（裁决通过会清除待定状态）
                    pending_request = trial_service.review_request_message() or {}
                    pending_rid = pending_request.get("reviewId")
                    if pending_rid is None:
                        _review_trace('review_adjudicated', {}, submitted=outcome, verdict={'code': 'REVIEW_STALE'})
                        _decide("returned-to-model", kind="review-no-pending",
                                reason="no pending review",
                                next_step="resend:submit-candidate-first")
                        messages.append({"role": "user", "content":
                                         "复核裁决（REVIEW_STALE）：没有待定复核对象"
                                         "（尚未有候选通过程序检查）。"
                                         "请先提交完整 candidate（kind=candidate 且含 componentAfter），"
                                         "候选通过程序检查后系统会主动下发复核请求。"})
                        outcome = None
                        continue
                    verdict = trial_service.adjudicate_review(outcome, require_omission_patch=True)
                    _review_trace('review_adjudicated', pending_request, submitted=outcome, verdict=verdict)
                    if verdict.get("ok"):
                        # 复核通过且程序硬检查已过 → 推进有效副本，按候选收尾。
                        trial_outcome = verdict["outcome"]
                        outcome = {"kind": "candidate",
                                   "reply": "已生成预览，等待确认应用。",
                                   "summary": str(outcome.get("summary") or text),
                                   "componentAfter": trial_outcome.component_after}
                        self._emit_stage(observer, "review_accepted",
                                         summary="语义复核通过，候选进入待确认",
                                         trialRevision=trial_outcome.trial_revision)
                        _decide("accept-draft", kind="review-accepted",
                                review_id=pending_rid, trial_revision=trial_outcome.trial_revision,
                                next_step="finish-round:candidate-draft")
                        break
                    if scoped_review:
                        reason = verdict.get("message") or "模板未能满足额外要求"
                        return await _react_fail("TEMPLATE_SCOPE_REVIEW_FAILED", reason,
                                                 f"{reason} 报表未修改；请调整要求后重试。")
                    if verdict.get("code") == "REVIEW_EVIDENCE_MISSING":
                        key = trial_service.progress_key(verdict["code"], review=pending_request, verdict=verdict)
                        if key in remeasured:
                            return await _react_fail("REVIEW_EVIDENCE_MISSING", "同一候选补测后仍缺少强制实测",
                                                     "本轮未能核实渲染，报表未修改；输入已保留，可重试。")
                        remeasured.add(key)
                        re_trial = await trial_service.retry_pending_review(trial_service.pending_requirements())
                        _record_trial({}, re_trial, entry='review-remeasure', before=_trace_retained())
                        if re_trial.code == "REVIEW_PENDING":
                            evidence = trial_service.review_request_message()
                            if trial_service.progress_key(verdict["code"], review=evidence, verdict=verdict) == key:
                                return await _react_fail("REVIEW_EVIDENCE_MISSING", "补测未产生新的强制实测证据",
                                                         "本轮未能核实渲染，报表未修改；输入已保留，可重试。")
                            _send_review_request()
                        else:
                            _send_trial_feedback(re_trial.observation)
                        outcome = None
                        continue
                    if verdict.get("code") == "REQUIREMENTS_OMITTED":
                        # G3（20261227）：内容缺陷（供数含模拟槽位）时，漏项不能
                        # 靠合入文字要求后对原候选原地重核——撤销放行资格，要求
                        # 模型重新提交修正后的候选/供数（有效内容身份变化才可
                        # 再次复核）。
                        _sim_slots = trial_service.pending_supply_simulated_slots()
                        if _sim_slots:
                            trial_service.revoke_pending_review("simulated-slots-with-omissions")
                            _review_trace('review_revoked', pending_request, verdict=verdict)
                            _decide("returned-to-model", kind="review-omitted-content-defect",
                                    review_id=pending_rid,
                                    reason=f"simulated slots {','.join(_sim_slots[:4])} with omissions",
                                    next_step="resend:submit-repaired-candidate")
                            messages.append({"role": "user", "content": json.dumps({
                                "kind": "generation_feedback",
                                "state": {"simulatedSlots": _sim_slots[:6],
                                          "omissions": verdict.get("omissions") or []},
                                "issues": ["复核发现遗漏要求，且候选展示数据来自模拟供数。"
                                           "文字要求无法修复数据本身：请重新提交修正后的候选"
                                           "与 supply（以用户样例替换模拟值，保留全部行、零值"
                                           "与颜色），通过程序检查后将签发新的复核。"],
                                "instruction": "修正候选与供数后重新提交；保持既有要求不被放宽。"},
                                ensure_ascii=False)})
                            outcome = None
                            continue
                        trace_before = _trace_retained()
                        parent_attempt = trial_trace_fields.get('attemptId')
                        re_trial = await trial_service.retry_pending_review(verdict["requirements"])
                        _record_trial({}, re_trial, entry='review-retry', before=trace_before,
                                      pending_before=parent_attempt, trace_submission={'requirements': verdict['requirements']})
                        if re_trial.ok and re_trial.code == "REVIEW_PENDING":
                            _decide("returned-to-model", kind="review-omitted",
                                    reason="omissions merged into requirements",
                                    omission_count=len(verdict.get("omissions") or []),
                                    review_id=(trial_service.review_request_message() or {}).get("reviewId"),
                                    next_step="resend:new-review-request")
                            _send_review_request()
                            outcome = None
                            continue
                        _decide("returned-to-model", kind="recheck-failed", reason=re_trial.code,
                                next_step="resend:recheck-feedback")
                        messages.append({"role": "user", "content":
                                         f"补充要求后重新核对未通过（{re_trial.code}）："
                                         + "；".join(f"[{i.path}] {i.message}" for i in re_trial.issues)
                                         + "\n" + json.dumps({"issues": re_trial.issues_as_dicts()},
                                                             ensure_ascii=False)})
                        outcome = None
                        continue
                    # 内容否决已消费凭据；只有格式错误或错 ID 可以重交 findings。
                    unmet = verdict.get("unmet") or []
                    if unmet:
                        review_unmet = True
                        offer = verdict.get("repairable")
                        _send_trial_feedback({"kind": "generation_feedback", "code": verdict["code"],
                            "unmet": unmet, "unmeasured": verdict.get("unmeasured") or [],
                            "omissions": verdict.get("omissions") or [],
                            "retainedRequirements": trial_service.requirements_identity(),
                            **({"repairable": offer} if offer else {}),
                            "instruction": (offer["instruction"] if offer else
                                "旧 reviewId 已失效。请实质修正候选或供数，省略 requirements 继承；不要重交复核结论。")})
                        if not _observe_progress(trial_service.progress_key(
                                verdict["code"], review=pending_request, verdict=verdict), 'review'):
                            return await _fail_no_progress()
                    else:
                        issue = verdict.get("formatIssue")
                        patch = verdict.get("omissionQuotePatch")
                        instruction = "请使用当前待复核 ID 逐条补正 findings（含 requirementId、met 与 evidence）。"
                        if patch:
                            instruction = (
                                '只回复 {"kind":"review","reviewId":"当前 ID","omissionQuotePatch":'
                                '[{"index":待补正索引,"quote":"原文逐字连续片段"}]}。'
                                "一次覆盖全部给定索引，不重交 findings、omissions，不移除遗漏项。"
                                "也可用 start/end 代替 quote：以原始用户消息为准，从 0 按 Unicode 字符计数，"
                                "包含 start、不含 end；不能拼接、转述或加省略号。")
                        _send_trial_feedback({"code": verdict["code"], "message": verdict["message"],
                            "instruction": instruction, **({"formatIssue": issue} if issue else {}),
                            **({"omissionQuotePatch": patch} if patch else {})},
                            prefix=f"复核裁决（{verdict['code']}）：{verdict['message']}\n")
                    _decide("returned-to-model", kind="review-" + verdict.get("code", "rejected").lower().replace("_", "-"),
                            reason=verdict.get("code", "unknown"),
                            review_id=pending_rid,
                            requirement_id=(unmet[0] or {}).get("requirementId") if unmet else None,
                            unmet_ids=[u.get("requirementId") for u in unmet],
                            next_step="resend:verdict-feedback")
                    # FORMAT/STALE：同一待定复核未变，原 review-request 消息
                    # 仍在上下文中，只追加裁决反馈，不重复下发完整清单。
                    outcome = None
                    continue

                if kind != "candidate":
                    _decide("returned-to-model", kind="unknown-output", reason=f"kind={kind}",
                            next_step="resend:kind-feedback")
                    messages.append({"role": "user",
                                     "content": f"未知输出类型 {kind}。请输出 kind=reply|clarification|candidate。"})
                    continue

                if latest_trial and latest_trial.template_id and trial_service.review_request_message():
                    _decide("returned-to-model", kind="template-review-pending", reason="use existing trial receipt",
                            next_step="resend:review-verdict")
                    _send_trial_feedback({"code": "REVIEW_PENDING", "instruction":
                        "模板候选已试做，请对当前 reviewId 提交复核，不要重发 componentAfter。"})
                    outcome = None
                    continue

                # kind == "candidate"：经同一试做服务实际执行（§3 目标架构）。
                # 内容与 lastValid 一致时复用既有结果；否则完整执行一次。
                component_after = outcome.get("componentAfter")
                if not isinstance(component_after, dict):
                    _record_rejected_trial("CANDIDATE_INVALID", "候选缺少 componentAfter")
                    messages.append({"role": "user",
                                     "content": "候选缺少 componentAfter，请补充完整定义。"})
                    outcome = None
                    continue
                # 20261222 定向补修：保留模型提交的**原始** supply 值——
                # `or {}` 会把显式 false/0/""/[] 洗成合法空对象（省略语义），
                # 使非法输入既绕过结构校验又可能命中复用。None/缺失才视为省略；
                # 其余一切值原样交给 reuse_if_same/execute 的同一份规则校验。
                trial_plan = outcome.get("supply")
                # G1（20261224）：直接终答与工具入口同规格——要求清单随候选提交，
                # 同一服务器判定推进；缺清单的复杂候选同样被拒。
                trial_requirements = outcome.get("requirements", REQUIREMENTS_OMITTED)
                trace_before = _trace_retained()
                accepted = trial_service.reuse_if_same(component_after, trial_plan,
                                                       requirements=trial_requirements)
                if accepted is None:
                    accepted = await trial_service.execute(component_after, trial_plan,
                                                           requirements=trial_requirements)
                _record_trial(outcome, accepted, entry='candidate', before=trace_before)
                if accepted.ok and accepted.code == "REVIEW_PENDING":
                    # G4：统一判定进入语义复核——暂存结果不推进有效副本；
                    # 复核请求（原话+要求+实测摘要）送回当前预算内的下一轮。
                    _send_review_request()
                    self._emit_stage(observer, "review_pending",
                                     summary=f"候选通过程序硬检查，等待语义复核（尝试 {accepted.trial_revision}）",
                                     trialRevision=accepted.trial_revision)
                    _decide("returned-to-model", kind="review-pending-direct",
                            reason="candidate passed hard checks",
                            review_id=(trial_service.review_request_message() or {}).get("reviewId"),
                            trial_revision=accepted.trial_revision,
                            next_step="resend:review-request")
                    outcome = None
                    continue
                if not accepted.ok:
                    # §3.5：可修正问题作为 Observation 交回当前 ReAct 预算内修正；
                    # 未通过的候选不得作为「已接受结果」留存（§2 outcome 残留问题）。
                    first_issue = accepted.issues[0] if accepted.issues else None
                    _decide("returned-to-model", kind="candidate-rejected", reason=accepted.code,
                            trial_code=accepted.code, issue_path=(first_issue.path if first_issue else None),
                            requirement_id=(first_issue.details.get("requirementId")
                                            if first_issue and isinstance(first_issue.details, dict) else None),
                            next_step="resend:trial-feedback")
                    data = dict(accepted.observation or {"code": accepted.code, "issues": accepted.issues_as_dicts()})
                    offer = data.get("repairable")
                    _send_trial_feedback({**data, "instruction": offer["instruction"] if offer else
                                           "请修正完整候选后重试，省略 requirements 继承。"},
                                         prefix=f"试做未通过（{accepted.code}）：\n")
                    if not _observe_progress(trial_service.progress_key(accepted.code, accepted.issues), 'full'):
                        return await _fail_no_progress()
                    self._emit_stage(observer, "trial_rejected",
                                     status="failed", summary=f"试做未通过：{accepted.code}",
                                     errorCode=accepted.code,
                                     diagnostics=self._trace_diag(
                                         observer, [i.details for i in accepted.issues]))
                    outcome = None
                    continue
                trial_outcome = accepted  # 短路径/非复核候选：直接进入有效副本
                self._emit_stage(observer, "trial_accepted",
                                 summary=f"试做成功（修订 {accepted.trial_revision}）",
                                 trialRevision=accepted.trial_revision,
                                 renderStatus=(accepted.render or {}).get("status"),
                                 proof=accepted.proof)
                _decide("accept-draft", kind="candidate-accepted", trial_code=accepted.code,
                        trial_revision=accepted.trial_revision,
                        next_step="finish-round:candidate-draft")
                break  # 已接受结果，跳出循环

            if model_calls_used >= budget and outcome is None:
                renew_task.cancel()
                _decide("terminal", kind="budget-exhausted",
                        reason=(f"last trial failure {last_trial_failure.code}"
                                if last_trial_failure is not None else "no accepted outcome"),
                        next_step=("fail-round:" + last_trial_failure.code) if last_trial_failure is not None
                        else "fail-round:BUDGET_EXHAUSTED")
                if last_trial_failure is not None:
                    # §3.5：最终明确结束失败时保留错误与原输入；精确报告最后一次拒绝原因。
                    issues_text = "；".join(f"[{i.path}] {i.message}" for i in last_trial_failure.issues)
                    issues_payload = json.dumps({"issues": last_trial_failure.issues_as_dicts()},
                                                ensure_ascii=False)
                    return await _react_fail(
                        last_trial_failure.code,
                        f"候选未通过试做（预算 {budget} 次内未修正）：{issues_text or last_trial_failure.code}\n{issues_payload}",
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
            self._emit_stage(observer, 'execution_superseded', status='failed', error_code='EXECUTION_SUPERSEDED')
            raise
        except Exception as exc:
            logger.exception("ReAct 执行异常 request=%s", request_id)
            return await _react_fail('INTERNAL_ERROR', f'内部错误（{type(exc).__name__}）',
                                     '本轮生成失败，报表未修改；可重试。')
        finally:
            trial_service.discard_repair()
            renew_task.cancel()

        self._emit_stage(observer, "model_finished",
                         summary="ReAct 循环结束",
                         modelCallsUsed=model_calls_used, toolCallsUsed=tool_calls_used,
                         **_budget_fields())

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
                requirement_checkpoint=trial_service.retained_requirements(),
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
        # G5（20261224）：凭据版本——要求清单版本与共享数据计划身份随凭据固化，
        # 预览/重验证/应用共用一致性核对（02A §4.2：凭据扩展字段）。
        accepted_requirements = (trial_outcome.observation or {}).get("requirements") or {}
        trial_receipt = {
            "trialId": trial_outcome.proof.get("trialId"),
            "trialRevision": trial_outcome.trial_revision,
            "requirementsVersion": accepted_requirements.get("version") or "",
            "requirementsDigest": accepted_requirements.get("digest") or "",
            "displayPlanIdentity": ((trial_outcome.supply or {}).get("plan") or {}).get("identity"),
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
        if trial_outcome.example_provenance:
            trial_receipt["exampleProvenance"] = trial_outcome.example_provenance
        if trial_outcome.template_id is not None:
            trial_receipt["templateId"] = trial_outcome.template_id
        if review_proof := (trial_outcome.observation or {}).get("reviewProof"):
            trial_receipt["reviewProof"] = review_proof
        hook_payload = {
            "reportId": report_id, "requestId": request_id, "targetId": target_id,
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
        requirement_checkpoint: list[dict] | None = None,
        observer: Any | None = None, trace_id: str | None = None,
    ) -> dict:
        now_iso = clock.iso(clock.now())
        guard = self.guard

        def _write(conn) -> dict:
            # 写入前核对执行资格：迟到执行不能写候选或状态。
            guard.assert_lease_valid(request_id, execution["token"])
            # 复审第九轮（A/B）：已接受的停止必须在候选写入事务前生效——
            # 最后一轮模型/渲染的迟到结果不得落库（无新候选，输入保留）。
            if self.store.get_request_stop_requested(request_id):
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
                "result": {"reply": reply, "proposal": proposal_payload,
                           **({"requirementCheckpoint": requirement_checkpoint}
                              if requirement_checkpoint else {})},
                "updated_at": now_iso,
            }, conn=conn)
            # 同一消息身份的去重回放：把本轮响应写回用户消息 payload。
            # G4-T2：澄清回答行保留 clarificationAnswer 标记（重放幂等判定用），
            # 不被响应 payload 覆盖。
            existing_user = self.store.find_message_by_client_id(session_id, client_msg_id)
            answer_mark = ((existing_user or {}).get("payload") or {}).get("clarificationAnswer") \
                if existing_user else None
            round_payload = {"requestId": request_id, "response": {
                "requestId": request_id, "status": status, "reply": reply,
                "question": question, "proposal": proposal_payload,
                "traceId": trace_id,
            }}
            if answer_mark is not None:
                round_payload["clarificationAnswer"] = answer_mark
            self.store.update_message_payload(session_id, client_msg_id, round_payload, conn=conn)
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
                **({"g5ReceiptBinding": g5_receipt_binding(candidate["trialReceipt"])}
                   if candidate and (candidate.get("trialReceipt") or {}).get("reviewProof") else {}),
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
            if status == 'WAITING_CLARIFICATION':
                self._emit_stage(observer, 'waiting_clarification', summary='问题已提交，等待用户回答')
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
                self.guard.assert_lease_valid(request_id, execution['token'])
                self.store.insert_message(
                    session_id, "agent", user_message,
                    {"response": {"failure": {"code": code, "reason": reason}},
                     "requestId": request_id, "retryable": True},
                    None, request_id, now_iso, conn=conn,
                )
                existing_user = self.store.find_message_by_client_id(session_id, client_msg_id)
                answer_mark = ((existing_user or {}).get("payload") or {}).get("clarificationAnswer") \
                    if existing_user else None
                failure_payload = {"requestId": request_id, "response": response}
                if answer_mark is not None:
                    failure_payload["clarificationAnswer"] = answer_mark
                self.store.update_message_payload(session_id, client_msg_id, failure_payload, conn=conn)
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

    def _memory_digest(self, session_id: str, target_id: str | None = None) -> dict:
        """最近快照与近期消息摘要（05：近期窗口 + 任务记忆独立恢复）。

        G4-T2：传入 target_id 时按目标取记忆与近期消息——**先按组件过滤，再截取
        最近六条**；历史事实与可继续执行的状态都只属于该组件。
        """
        if target_id is not None:
            snapshot = self.store.latest_snapshot_for_target(session_id, target_id) or {}
            messages = self.store.list_messages_for_target(session_id, target_id, limit=6)
        else:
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

    @staticmethod
    def _trace_diag(observer: Any | None, details: list[dict | None]) -> dict | None:
        """G3：结构化诊断投影（经 Trace 脱敏/限长）；无 Trace 上下文时返回 None。"""
        trace = getattr(observer, "trace", None) if observer is not None else None
        if trace is None or not details:
            return None
        try:
            return trace.trial_diagnostics([d for d in details if d])
        except Exception:  # noqa: BLE001 — 诊断失败不影响业务
            return None

    def _emit_stage(self, observer: Any | None, stage: str, *, status: str = "ok",
                    summary: str | None = None, **fields: Any) -> None:
        if observer is None:
            return
        try:
            observer.stage(stage, status=status, summary=summary, **fields)
        except Exception as exc:  # noqa: BLE001 — 观察失败不影响业务
            logger.error("observer stage failed stage=%s err=%s", stage, type(exc).__name__)

    def _delta_forwarder(self, observer: Any | None, model_call_index: int):
        """Before adjudication only signal progress; public content comes from final."""
        notified = False
        async def _forward(channel: str, piece: str) -> None:
            nonlocal notified
            if notified or observer is None or channel != "content" or not piece:
                return
            notified = True
            try:
                await observer.model_delta('正在核对模型输出…', model_call_index)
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
        return max(0.0, float(self.settings.round_deadline_seconds) - (clock.monotonic() - round_started))

    def _target_exists(self, state: dict, target_id: str) -> bool:
        sections = (state.get("template") or {}).get("sections") or []
        return any(c.get("id") == target_id for c in sections)

    def _lease_valid(self, record: dict) -> bool:
        expires = clock.parse_iso(record.get("lease_expires_at") or "")
        return expires is not None and clock.now() <= expires


SYSTEM_PROMPT = """你是报表展示设计智能体。每次请求只针对用户选中的一个已创建组件。
你只能修改目标组件内部的结构、文字、样式、图型与 options、指标项、表格列、文本块、
多元子项及其内部布局、数据槽位（dataSlots）与展示引用（slotReferences）。
外层卡片 ID 与 layout、数量、顺序、报表主题、其他组件不可修改。
动态内容通过 dataSlots 声明并引用到展示位置；未提供样例的数据由程序模拟，不编造实时值。用户明确给出的样例数值必须原样保留：在 supply.examples 引用用户原话（exampleRefs.messageId="current"，quote 为原文片段），并通过 displayDataPlan 声明来源与运算（datasets.source="userExample" + outputs 投影/过滤/sum），多个展示位置共享同一份明细。规则与最小组合示例见 constraints。
首条业务消息的 target 是本轮当前工作副本，constraints 是对应规则。targetSource 区分正式基线与同基线待确认草案。
试做前，对照当前目标、allowedScope 和 constraints，按 userText 与已确认的 conditions 区分用户明确要求的结果和你自行选择的实现方式。
若满足某项明确要求必须超出当前能力范围，先返回下述 clarification：用用户能理解的话说明哪一项做不到、当前能做到什么，并请用户选择可行的替代方案或放弃该项。明确其余哪些要求仍会保留；得到答复后只调整有冲突的部分，不擅自替换或先提交部分候选。
若用户要求本身可满足，只是你自行选的方案不合规或试做失败，则依据约束和反馈自行修正并继续试做，保留用户要求，不让用户为实现方式作取舍。区分组件外框与图表子项的坐标系，先做等价尺寸换算并试渲染，再判断是否存在实质冲突。
修正候选时可以省略 requirements，服务端会继承本轮已保留的硬要求及其 ID。若提交 requirements 数组，它必须是完整清单，不能用空数组、改名或降级清除保留项。候选所需的供数配置仍应随候选提交。
范围内且信息足够时可直接提交候选试做；只在需要补充细节或查看后续工作副本时，按 sections 读取。
显式选用注册模板时，按工具声明提交模板输入。成功回执对应服务端已有候选；如需复核，只回复对应的复核对象，不要重发组件或供数。
候选的 reply 写「已生成预览，等待确认应用。」；summary 描述预览中的变更，避免使用「已修改」「已应用」等表示报表已经改变的措辞。
普通设计回合只输出 candidate/reply/clarification 三种之一。收到 role=review-request 时提交该请求对应的复核对象。格式或复核身份不符时按反馈修正裁决。复核指出效果未满足时修正候选后再试做，沿用已保留要求。
只输出一个 JSON 对象，取值：
{"kind":"candidate","reply":"...","summary":"...","componentAfter":{...},"supply":{"period":"yesterday|last7days|last30days","paramsBySlot":{"槽位ID":{"base":120}}}}
{"kind":"clarification","reason":"capability_limit|missing_information|target_selection","claims":[{"claimId":"c-1","source":{"quote":"用户原话片段"},"target":{"componentType":"table","columnFormat":"swatch","field":"columns[].swatch.size"},"requestedValue":6,"unit":"px","matchMode":"approximate"}],"question":{"questionId":"q-xxx","text":"...","options":[{"value":"...","label":"..."}],"field":"..."}}
（普通缺信息/目标选择可不带 claims；能力限制必须逐条附 claims，来源保留限定语）
{"kind":"reply","reply":"..."}
componentAfter 必须是目标组件的完整新定义（必须携带目标 id）；候选须通过试做验证才能发布。可省略字段：与存量槽同稳定 id 时 label/format/precision/unit/required 继承原设置；新槽只需 {id,shape}，valueType/format/precision/unit/required 由服务端按数据角色自动补齐（integer 精度 0，其余 1）；displayDataPlan 可省略 version，outputs[].from 在数据集唯一时可省略。显式值不会被改写。
""" + PROTOCOL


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
