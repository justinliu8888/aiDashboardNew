"""可控模型替身（fake 模式）：确定性地把用户原话映射到模型输出契约。

替身只替换**外部模型调用**；候选校验、白名单、版本事务、供数与仓储
都走真实实现。输出与真实模型同一条 JSON 契约，由编排层统一解析。

替身同时支持两种用法：
- 规则模式：按用户文本生成候选 / 澄清 / 只读回复（G5 页面主流程）；
- 脚本模式：测试预先排队任意"模型输出"（G1 恶意候选注入——
  等价于不可信模型回包，必须被服务端管线拒绝）。
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from app.model_client import ModelToolCall, ModelTurn

COLOR_WORDS = {
    "蓝": "#4272ff", "红": "#ff5c5c", "绿": "#178666", "橙": "#ff9f43",
    "紫": "#8b5cf6", "黄": "#ffc46b", "黑": "#111111", "白": "#ffffff",
}
CHART_TYPE_WORDS = [("柱状", "bar"), ("折线", "line"), ("饼图", "pie"), ("环图", "donut")]
CHART_TYPE_WORDS_SET = {"line", "bar", "pie", "donut"}
ORDINALS = [("第一", 0), ("1", 0), ("第二", 1), ("2", 1), ("第三", 2), ("3", 2),
            ("第四", 3), ("4", 3), ("第五", 4), ("5", 4)]


def parse_ordinal(text: str) -> int | None:
    for word, index in ORDINALS:
        if word in text:
            return index
    return None


class FakeModelClient:
    """确定性替身：实现与真实客户端相同的 ``model_call`` 形状。

    R5：支持受控分片（仅测试注入）——``chunk_plan`` 非空时按片经 ``on_delta``
    推送公开正文增量，可在首片之后暂停（``holdSeconds``）供时序测试使用；
    最终返回文本仍为完整输出，后续 parse/校验链不感知分片。
    """

    name = "fake"

    def __init__(self) -> None:
        #: 测试脚本队列：非空时按序弹出预先写好的"模型输出"。
        self.scripted_outputs: list[str] = []
        #: 测试脚本异常队列：非空时按序抛出（等价模型超时/网络失败）。
        self.scripted_errors: list[Exception] = []
        #: 记录收到的输入，供测试断言装配内容。
        self.received_inputs: list[dict] = []
        #: 记录每次调用的完整 messages（深拷贝），供 C1/C2 精确断言
        #: 「下一轮 role=tool、tool_call_id 对应、结果内容」。
        self.received_turns: list[list[dict]] = []
        #: 脚本化回合队列（ReAct 多步测试）：{"tool_calls":[...]} 或 {"content":"..."}
        self.scripted_turns: list[dict] = []
        #: 受控分片计划：{"chunks": [...], "delaySeconds": float, "holdSeconds": float}；
        #: 分片文本拼接即最终输出；holdSeconds 在**首片之后**暂停。
        self.chunk_plan: dict | None = None
        #: 最近一次调用的诊断（模式标记）。
        self.last_diagnostics: dict = {}

    @property
    def available(self) -> bool:
        return True

    async def call_turn(
        self, messages: list[dict[str, Any]], tools: list[dict] | None = None,
        on_delta: Any | None = None, diagnostics_out: dict | None = None,
        timeout: float | None = None,
    ) -> ModelTurn:
        """与真实客户端同种回合接口：fake 的规则/脚本/分片适配到 ModelTurn。

        ReAct 行为：脚本化回合优先；脚本耗尽后检查消息中是否有 tool 结果，
        有则产出合法候选（Observation 已到达），否则产出读取组件的工具调用。
        """
        import asyncio as _aio

        self.last_diagnostics = {"mode": "fake"}
        self.received_turns.append(json.loads(json.dumps(messages, ensure_ascii=False, default=str)))
        for m in messages:
            if m.get("role") == "user":
                try:
                    self.received_inputs.append(json.loads(m["content"]))
                except (json.JSONDecodeError, TypeError):
                    pass
                break
        if diagnostics_out is not None:
            # 与真实客户端同形状的用量诊断（A 20261226）：编排层据此写入
            # model_finished 的 Trace meta；fake 数值恒零但键位一致。
            diagnostics_out.update({
                "mode": "fake", "finishReason": "stop",
                "usage": "prompt 0 / completion 0",
                "usageDetail": {"promptTokens": 0, "completionTokens": 0,
                                "reasoningTokens": 0, "cachedTokens": 0},
                "firstContentMs": 0, "firstToolMs": None,
            })
        if self.scripted_errors:
            raise self.scripted_errors.pop(0)
        # 脚本化回合（优先级最高）
        if self.scripted_turns:
            entry = self.scripted_turns.pop(0)
            if "repairFromFeedback" in entry:
                # 20261223 G2：模拟「按真实反馈修复」——先在本轮已收输入中读到
                # 指定反馈标记，再从结构化 issues 的 suggestions 选择修正目标；
                # 读不到反馈/建议时给出放弃回复（不无条件按次序答对）。
                entry = self._repair_from_feedback(entry["repairFromFeedback"])
            # 20261222 定向补修：条件脚本——{"whenInputContains": 文本, "then": 回合, "otherwise": 回合}。
            # 先检查**本轮已收到的输入**是否包含指定文本（如 SUPPLY_INVALID 反馈路径），
            # 不满足时走 otherwise（缺省为明确放弃回复）——保证模型"读到反馈才给正确答案"，
            # 缺反馈时测试会因拿不到有效草案而失败，而不是无条件按次序返回正确答案。
            if "whenInputContains" in entry:
                needle = str(entry["whenInputContains"])
                inputs_text = json.dumps(self.received_turns[-1], ensure_ascii=False)
                nxt = entry.get("then") if needle in inputs_text else entry.get(
                    "otherwise",
                    {"content": json.dumps({"kind": "reply",
                                            "reply": "条件未满足：模型输入未读到预期反馈，本轮不修改报表。"})})
                entry = nxt if isinstance(nxt, dict) else {}
            if "tool_calls" in entry:
                return ModelTurn(content=entry.get("content", ""), tool_calls=[
                    ModelToolCall(id=t.get("id", f"call-{i}"), name=t["name"],
                                  arguments=json.dumps(t.get("arguments", {})))
                    for i, t in enumerate(entry["tool_calls"])
                ], finish_reason="tool_calls")
            content = entry.get("content", "")
            if self.chunk_plan:
                return ModelTurn(content=await self._emit_chunks(content, on_delta), finish_reason="stop")
            return ModelTurn(content=content, finish_reason="stop")
        if self.scripted_outputs:
            return ModelTurn(content=self.scripted_outputs.pop(0), finish_reason="stop")
        # G4 复核协议应答（20261224）：服务端发出 review-request 时，替身按协议
        # 回 kind=review——逐条回 findings（requirements 全部 met，引用实测摘要），
        # omissions 为空。真实模型的复核行为由真实模型决定；此处只验证链路与
        # 服务端裁决（漏项/STALE/预算路径由 pytest 替身脚本覆盖）。
        # 只应答本次显式请求，不从历史消息重放已经失效的 reviewId。
        latest = messages[-1] if messages else {}
        if latest.get("role") == "user":
            try:
                request = json.loads(latest.get("content") or "")
            except (json.JSONDecodeError, TypeError):
                request = None
            if isinstance(request, dict) and request.get("role") == "review-request" and request.get("reviewId"):
                findings = [{"requirementId": r.get("id"), "met": True,
                             "evidence": "实测摘要核对一致"}
                            for r in request.get("requirements") or []]
                return ModelTurn(content=json.dumps({
                    "kind": "review", "reviewId": request["reviewId"],
                    "findings": findings, "omissions": [],
                    **({"templateScope": {"met": True, "evidence": "测试替身核对剩余要求"}}
                       if request.get("reviewSource") == "template-scoped" else {}),
                    "summary": "复核完成"}, ensure_ascii=False), finish_reason="stop")
        # ---- 走规则模式（从首条 user 消息取 env）----
        # fake 不主动发起工具调用（除非通过 scripted_turns 脚本）。
        # 真实模型会根据工具声明自行决定是否调用工具。
        for m in reversed(messages):
            if m["role"] == "user":
                try:
                    env_data = json.loads(m["content"])
                    text = self.rule_based(env_data)
                    break
                except (json.JSONDecodeError, ValueError):
                    text = json.dumps({"kind": "reply", "reply": "请描述对选中组件的展示调整。"})
                    break
        else:
            text = json.dumps({"kind": "reply", "reply": "请描述对选中组件的展示调整。"})
        if self.chunk_plan:
            return ModelTurn(content=await self._emit_chunks(text, on_delta), finish_reason="stop")
        await _aio.sleep(0)
        return ModelTurn(content=text, finish_reason="stop")

    def _repair_from_feedback(self, spec: dict) -> dict:
        """按最后一轮实际输入中的结构化问题选择修正目标（模拟可修复模型）。"""
        import re as _re
        last = self.received_turns[-1] if self.received_turns else []
        inputs_text = json.dumps(last, ensure_ascii=False)
        require = str(spec.get("requireText") or "")
        abandon = {"content": json.dumps({"kind": "reply", "reply":
                    "条件未满足：模型输入未读到预期的结构化反馈（" + require + "），本轮不修改报表。"},
                    ensure_ascii=False)}
        if require and require not in inputs_text:
            return abandon
        picked = None
        for msg in last:
            content = msg.get("content")
            if not isinstance(content, str) or "issues" not in content:
                continue
            payload = None
            try:
                payload = json.loads(content)
            except (json.JSONDecodeError, TypeError):
                # 直接候选入口的反馈是「人读文本 + 结构化 JSON」混合体：截取 JSON 段
                idx = content.find('{"issues"')
                if idx >= 0:
                    try:
                        payload = json.loads(content[idx:])
                    except (json.JSONDecodeError, TypeError):
                        payload = None
            items = payload.get("issues") if isinstance(payload, dict) else None
            for it in items or []:
                det = it.get("details") or it
                if str(det.get("slotId")) == str(spec.get("slotId")) and det.get("suggestions"):
                    picked = det
                    break
            if picked:
                break
        if not picked or not (picked.get("suggestions") or []):
            return abandon
        choice = picked["suggestions"][0]
        ref_path = str(picked.get("path") or "")
        m = _re.search(r"\[(\d+)\]", ref_path)
        if not m:
            return abandon
        ref_index = int(m.group(1))
        comp = json.loads(json.dumps(spec.get("componentAfter"), ensure_ascii=False))
        if not isinstance(comp, dict) or not isinstance(comp.get("slotReferences"), list) \
                or ref_index >= len(comp["slotReferences"]):
            return abandon
        comp["slotReferences"][ref_index] = {
            "path": choice["path"], "slot": choice["slot"],
            "slotId": spec.get("slotId"), "targetType": choice["targetType"]}
        out = {"kind": "candidate", "reply": spec.get("reply") or "已生成预览，等待确认应用。",
               "summary": spec.get("summary") or "按反馈修正引用",
               "componentAfter": comp}
        if spec.get("supply") is not None:
            out["supply"] = spec.get("supply")
        return {"content": json.dumps(out, ensure_ascii=False)}

    async def _emit_chunks(self, full_text: str, on_delta: Any | None) -> str:
        import asyncio
        import inspect

        plan = self.chunk_plan or {}
        chunks = list(plan.get("chunks") or [])
        if not chunks:
            chunks = [full_text[i:i + 24] for i in range(0, len(full_text), 24)] or [full_text]
        delay = float(plan.get("delaySeconds", 0.0))
        hold = float(plan.get("holdSeconds", 0.0))
        explicit = bool(plan.get("chunks"))
        for index, piece in enumerate(chunks):
            if index == 1 and hold > 0:
                # 首片已送达后的受控暂停：时序测试在此断言"首段先于 final"。
                await asyncio.sleep(hold)
            if on_delta is not None and piece:
                result = on_delta("content", piece)
                if inspect.isawaitable(result):
                    await result
            if delay > 0 and index < len(chunks) - 1:
                await asyncio.sleep(delay)
        return "".join(chunks) if explicit else full_text

    async def __call__(
        self, messages: list[dict[str, Any]], on_delta: Any | None = None,
        diagnostics_out: dict | None = None, timeout: float | None = None,
    ) -> str:
        import asyncio

        self.received_inputs.append(json.loads(messages[-1]["content"]))
        self.last_diagnostics = {"mode": "fake", "chunked": self.chunk_plan is not None}
        if diagnostics_out is not None:
            diagnostics_out.update({**self.last_diagnostics, "finishReason": "stop"})
        if self.scripted_errors:
            raise self.scripted_errors.pop(0)
        if self.chunk_plan is not None:
            text = self.scripted_outputs.pop(0) if self.scripted_outputs \
                else self.rule_based(json.loads(messages[-1]["content"]))
            return await self._emit_chunks(text, on_delta)
        if self.scripted_outputs:
            return self.scripted_outputs.pop(0)
        # 无分片计划时也至少让出一次事件循环，保证调用方可取消。
        await asyncio.sleep(0)
        return self.rule_based(json.loads(messages[-1]["content"]))

    # ------------------------------------------------------------------
    # 规则模式
    # ------------------------------------------------------------------

    def rule_based(self, env: dict) -> str:
        """按输入环境生成候选 / 澄清 / 回复（与真实模型同一条输出契约）。"""
        text = env.get("userText") or ""
        target = env.get("target") or {}
        conditions = env.get("conditions") or {}
        small = text.strip()

        if not target:
            return json.dumps({
                "kind": "reply",
                "reply": "请先在画布上选中一个组件，再描述展示需求。我不会修改整份报表。",
            }, ensure_ascii=False)

        if any(word in small for word in ("你好", "解释", "区别", "为什么", "天气")):
            return json.dumps({
                "kind": "reply",
                "reply": "我可以为选中的组件调整内部文字、样式、图型与数据槽位（模拟数据）。"
                         "画布布局、其他组件与报表主题请使用页面编辑。",
            }, ensure_ascii=False)

        color = self._color_word(small) or conditions.get("pendingColor")
        wants_color = color is not None and ("颜色" in small or "改成" in small or "改为" in small
                                             or conditions.get("pendingColor"))
        chart_type = next((t for word, t in CHART_TYPE_WORDS if word in small), None)
        wants_trend = ("温度" in small and ("趋势" in small or "曲线" in small)) or "模拟数据" in small and "温度" in small
        wants_bigger = ("大一点" in small or "更大" in small)
        has_trend_context = bool(conditions.get("chartType") or conditions.get("period")) or any(
            s.get("id") == "temperatureTrend" for s in target.get("dataSlots") or []
        )

        if target.get("type") == "text" and wants_color:
            blocks = (target.get("text") or {}).get("blocks") or []
            if not blocks:
                return self._reply("该文本组件没有文本块，无法修改文字样式。")
            index = parse_ordinal(small)
            if index is None and conditions.get("blockIndex") is not None:
                try:
                    index = int(conditions["blockIndex"])
                except (TypeError, ValueError):
                    index = None
            if index is None and len(blocks) > 1:
                return json.dumps({
                    "kind": "clarification",
                    "question": {
                        "questionId": f"q-{uuid.uuid4().hex[:8]}",
                        "text": "要把哪一段文字改成这个颜色？",
                        "options": [
                            {"value": str(i), "label": f"第 {i + 1} 段：{b.get('content', '')[:20]}"}
                            for i, b in enumerate(blocks)
                        ],
                        "field": "blockIndex",
                    },
                    "conditionsPatch": {"pendingColor": color},
                }, ensure_ascii=False)
            index = 0 if index is None else min(index, len(blocks) - 1)
            component = json.loads(json.dumps(target, ensure_ascii=False))
            component["text"]["blocks"][index]["style"] = {
                **(component["text"]["blocks"][index].get("style") or {}), "color": color,
            }
            return json.dumps({
                "kind": "candidate",
                "reply": f"已把第 {index + 1} 段文字颜色改为 {color}。请预览确认。",
                "summary": f"文字颜色改为 {color}",
                "componentAfter": component,
            }, ensure_ascii=False)

        # 含明确色词的「改成<颜色>」先按纯样式处理（A6：只把折线改红时
        # 不应触发图型切换分支，重造 options/数据会丢用户既有样式）。
        if wants_color and target.get("type") in CHART_TYPE_WORDS_SET:
            component = json.loads(json.dumps(target, ensure_ascii=False))
            options = component.get("options") or {}
            series = options.get("series") or [{"type": component.get("type"), "data": []}]
            first = series[0] or {}
            first["itemStyle"] = {**(first.get("itemStyle") or {}), "color": color}
            first["lineStyle"] = {**(first.get("lineStyle") or {}), "color": color}
            options["series"] = series
            component["options"] = options
            return json.dumps({
                "kind": "candidate",
                "reply": f"已把图表系列颜色改为 {color}。请预览确认。",
                "summary": f"系列颜色改为 {color}",
                "componentAfter": component,
            }, ensure_ascii=False)

        if wants_trend or (chart_type and target.get("type") in {"line", "bar", "pie", "donut"} and "改成" in small):
            return self._trend_candidate(env, chart_type, small)

        if wants_bigger and has_trend_context:
            # "再大一点"：承接已确认的图型与时间条件，放大波动幅度重新出候选。
            return self._trend_candidate(env, chart_type, small, bigger=True)

        return self._reply(
            "请描述对选中组件的展示调整，例如：把第一段文字改成蓝色、"
            "显示昨日温度趋势（模拟数据）、改成柱状图。"
        )

    def _trend_candidate(self, env: dict, chart_type: str | None, small: str,
                         bigger: bool = False) -> str:
        """生成温度趋势候选：声明槽位 + 引用，数据由程序模拟供数。

        只有用户文本带显式时间语义时才输出 period；否则留给服务端沿用
        当前修订的供数窗口（纯图型/样式续修不换数据）。
        """
        target = env["target"]
        conditions = env.get("conditions") or {}
        component = json.loads(json.dumps(target, ensure_ascii=False))
        explicit_period = ("7天" in small or "一周" in small) or ("30天" in small) \
            or ("昨日" in small or "昨天" in small or "前一天" in small)
        period = None
        if explicit_period:
            period = "last7days" if ("7天" in small or "一周" in small) else (
                "last30days" if "30天" in small else "yesterday"
            )
        effective_type = chart_type or conditions.get("chartType") or component.get("type")
        prior_params = (conditions.get("paramsBySlot") or {}).get("temperatureTrend") or {}
        params = {"base": prior_params.get("base", 20),
                  "amplitude": prior_params.get("amplitude", 6) + (2 if bigger else 0)}

        slots = component.setdefault("dataSlots", [])
        slot = next((s for s in slots if s["id"] == "temperatureTrend"), None)
        if slot is None:
            slot = {
                "id": "temperatureTrend", "label": "温度趋势数据集", "description": "展示智能体声明的模拟温度时间序列",
                "shape": "line", "valueType": "rows", "required": True,
                "format": "text", "precision": 1, "unit": "℃", "persisted": True,
            }
            slots.append(slot)
        else:
            slot["persisted"] = True

        refs = component.get("slotReferences") or []
        if effective_type in {"pie", "donut"}:
            slot["shape"] = "pie"
            slot["valueType"] = "rows"
            slot["unit"] = ""
            ref_slot = "chart"
        else:
            ref_slot = "chart"
        refs = [r for r in refs if r.get("slot") != ref_slot]
        refs.append({"path": [], "slot": ref_slot, "slotId": slot["id"], "targetType": effective_type})
        component["slotReferences"] = refs

        if effective_type != component.get("type") and component.get("type") in {"line", "bar", "pie", "donut"}:
            component["type"] = effective_type
            component["options"] = None
        period_label = {"yesterday": "昨日", "last7days": "最近7天", "last30days": "最近30天"}.get(period, "近期")
        summary_bits = [f"{period_label}温度趋势"]
        if chart_type and chart_type != target.get("type"):
            summary_bits.append(f"图型切换为 {chart_type}")
        supply_plan = {"paramsBySlot": {"temperatureTrend": params}}
        if period is not None:
            supply_plan["period"] = period
        return json.dumps({
            "kind": "candidate",
            "reply": "已为组件生成温度趋势展示与模拟数据槽位，数据为模拟来源。请预览确认。",
            "summary": "、".join(summary_bits),
            "componentAfter": component,
            "supply": supply_plan,
        }, ensure_ascii=False)

    def _color_word(self, text: str) -> str | None:
        for word, color in COLOR_WORDS.items():
            if word in text:
                return color
        return None

    def _reply(self, reply: str) -> str:
        return json.dumps({"kind": "reply", "reply": reply}, ensure_ascii=False)


def parse_model_output(raw: str) -> dict:
    """解析模型输出 JSON（容忍 ```json 围栏）。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        first_newline = text.find("\n")
        if first_newline != -1:
            text = text[first_newline + 1:]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    try:
        parsed = json.loads(text.strip())
    except json.JSONDecodeError as exc:
        raise ValueError(f"模型输出不是有效 JSON：{exc}") from exc
    if not isinstance(parsed, dict) or "kind" not in parsed:
        raise ValueError("模型输出缺少 kind 字段")
    return parsed
