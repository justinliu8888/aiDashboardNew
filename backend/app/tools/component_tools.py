"""首批 ReAct 模型工具（07 工具设计 §5.2）。

两个模型工具：
- ``read_current_component``：补读授权目标的必要结构/槽位/引用/约束。
- ``trial_component_change``：在副本上试做候选变更，返回差异与校验结果。

作用域：每次调用的目标和基线由本轮服务端上下文绑定（不可由模型参数覆盖）。
试做阶段仅计算差异，不写任何持久化表。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable

logger = logging.getLogger(__name__)

READ_SECTIONS_WHITELIST = {"structure", "slots", "references", "constraints"}

READ_CURRENT_COMPONENT_SPEC = {
    "type": "function",
    "function": {
        "name": "read_current_component",
        "description": (
            "读取当前授权目标组件的必要结构、数据槽位、展示引用和设计约束。"
            "缺省返回必要结构和槽位；可通过 sections 参数裁剪所需部分。"
            "只能读取本轮绑定的目标组件，不能读取其他组件或整表。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sections": {
                    "type": "array",
                    "items": {"type": "string",
                              "enum": sorted(READ_SECTIONS_WHITELIST)},
                    "description": "需要返回的部分列表，缺省返回 structure+slots",
                },
            },
            "required": [],
        },
    },
}

TRIAL_COMPONENT_CHANGE_SPEC = {
    "type": "function",
    "function": {
        "name": "trial_component_change",
        "description": (
            "在副本上试做目标组件的变更候选。传入组件完整新定义，"
            "依据固定基线核对组件 ID、字段白名单、槽位与引用，"
            "返回差异摘要、校验警告与错误。不写任何持久化数据。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "componentAfter": {
                    "type": "object",
                    "description": "目标组件的完整新定义（JSON 对象）",
                },
                "supply": {
                    "type": "object",
                    "description": (
                        "可选，可整体省略（省略=沿用默认模拟参数）。提供时必须是对象："
                        "{period, paramsBySlot}；period 取 yesterday|last7days|last30days；"
                        "paramsBySlot 是「槽位ID→参数对象」的映射，每个槽位参数必须是对象，"
                        '示例 {"paramsBySlot":{"power":{"base":120}}}；'
                        "base 是生成基准（不是最终读数），基准 0 的写法是 {\"base\":0}；"
                        "paramsBySlot 的值不能直接写数字/字符串/数组/null"
                    ),
                },
            },
            "required": ["componentAfter"],
        },
    },
}

FORBIDDEN_ARG_KEYS = {"reportId", "user", "targetId", "baseVersion", "sessionId",
                      "executionNo", "requestId", "clientMessageId"}


@dataclass
class ToolResult:
    ok: bool
    data: dict
    error_code: str = ""
    error_message: str = ""


def validate_tool_args(tool_name: str, args: dict) -> str:
    """核对模型提交的工具参数：JSON 对象 + 禁止作用域覆盖字段。"""
    if not isinstance(args, dict):
        return "工具参数必须是 JSON 对象"
    for key in FORBIDDEN_ARG_KEYS:
        if key in args:
            return f"参数 {key} 属于服务端绑定字段，不可由模型指定"
    if tool_name == "read_current_component":
        sections = args.get("sections")
        if sections is not None:
            if not isinstance(sections, list) or any(s not in READ_SECTIONS_WHITELIST for s in sections):
                return f"sections 只接受 {sorted(READ_SECTIONS_WHITELIST)}"
    elif tool_name == "trial_component_change":
        if not isinstance(args.get("componentAfter"), dict):
            return "componentAfter 必须是组件定义对象"
    return ""


async def make_tool_handlers(
    workspace, store, round_ctx: dict,
    trial: Any | None = None, renderer: Any | None = None,
) -> dict[str, Callable[[dict], Any]]:
    """构造本轮绑定的工具 handler；作用域来自服务端 round_ctx，不由模型参数决定。

    ``trial``：请求级 :class:`~app.services.trial_service.TrialService`。
    传入时两个工具都经由它执行（§3.1 临时模板工作区是唯一工作副本）；
    未传入时保持旧的直读正式定义路径（仅个别遗留调用方使用）。
    handler 均为 async：渲染等慢操作不堵事件循环（§3.4-4）。
    """
    report_id = round_ctx["reportId"]
    target_id = round_ctx["targetId"]
    base_version = round_ctx["baseVersion"]
    user = round_ctx.get("user", "tester")

    async def _read_current_component(args: dict) -> ToolResult:
        wanted = set(args.get("sections") or ["structure", "slots"])
        if trial is not None:
            # §3.1：读取工具返回当前临时目标，并注明基线与最近成功试做修订。
            comp = trial.trial.get_current_component()
            baseline_comp = trial.trial.get_baseline_component()
            if comp is None:
                return ToolResult(ok=False, data={}, error_code="TARGET_GONE",
                                  error_message=f"目标组件 {target_id} 不存在")
            from app.services.component_contract import normalize_component
            result: dict[str, Any] = {
                "ok": True,
                "targetId": target_id,
                "baseVersion": base_version,
                "baselineVersion": base_version,
                "lastValidRevision": trial.trial.last_valid.revision if trial.trial.last_valid else None,
            }
            if "structure" in wanted:
                result["component"] = normalize_component(comp)
            if "slots" in wanted:
                result["slots"] = comp.get("dataSlots") or []
            if "references" in wanted:
                result["references"] = comp.get("slotReferences") or []
            if "constraints" in wanted:
                result["constraints"] = list(_constraints_text())
            return ToolResult(ok=True, data=result)

        state = workspace.read_current(report_id, user)
        template = state["template"] or {}
        sections_list = template.get("sections") or []
        component = next((c for c in sections_list if c.get("id") == target_id), None)
        if component is None:
            return ToolResult(ok=False, data={}, error_code="TARGET_GONE",
                              error_message=f"目标组件 {target_id} 不存在")
        from app.services.component_contract import normalize_component
        comp = normalize_component(component)
        result = {
            "ok": True,
            "targetId": target_id,
            "baseVersion": base_version,
        }
        if "structure" in wanted:
            result["component"] = comp
        if "slots" in wanted:
            result["slots"] = comp.get("dataSlots") or []
        if "references" in wanted:
            result["references"] = comp.get("slotReferences") or []
        if "constraints" in wanted:
            result["constraints"] = list(_constraints_text())
        return ToolResult(ok=True, data=result)

    async def _trial_component_change(args: dict) -> ToolResult:
        if trial is None:
            return ToolResult(ok=False, data={}, error_code="TRIAL_UNAVAILABLE",
                              error_message="试做服务未绑定，无法执行试做")
        outcome = await trial.execute(args["componentAfter"], args.get("supply"))
        if not outcome.ok:
            return ToolResult(ok=False, data=outcome.observation,
                              error_code=outcome.code,
                              error_message="；".join(i.message for i in outcome.issues))
        return ToolResult(ok=True, data=outcome.observation)

    return {
        "read_current_component": _read_current_component,
        "trial_component_change": _trial_component_change,
    }


def _constraints_text() -> tuple[str, ...]:
    """§3.2：结构格式约束描述「配置怎样才能执行」，不再罗列业务禁令。"""
    return (
        "只允许修改目标组件内部结构、文字、样式、槽位与引用；组件内部能力按组件模型与渲染器开放",
        "外层卡片 ID 与 layout、其他组件、报表网格与主题由页面职责保护",
        "图型与 options、指标项、表格列、文本块、多元子项内部布局均可编辑；数据角色变化时补齐槽位与引用",
    )


def tool_declarations() -> list[dict]:
    """返回给供应商的工具声明（OpenAI function-calling 格式）。"""
    return [READ_CURRENT_COMPONENT_SPEC, TRIAL_COMPONENT_CHANGE_SPEC]
