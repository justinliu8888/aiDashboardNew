"""首批 ReAct 模型工具（07 工具设计 §5.2）。

两个模型工具：
- ``read_current_component``：补读授权目标的必要结构/槽位/引用/约束。
- ``trial_component_change``：在副本上试做候选变更，返回差异与校验结果。

作用域：每次调用的目标和基线由本轮服务端上下文绑定（不可由模型参数覆盖）。
试做阶段仅计算差异，不写任何持久化表。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from app.services.display_requirements import EVIDENCE_TYPES, EXPECT_TYPES
from app.services.component_contract import (
    EXAMPLE_REFERENCE_GUIDANCE, REQUIREMENTS_GUIDANCE, SLOT_INPUT_GUIDANCE, display_metric_guidance)
from app.services.component_template_registry import COMPONENT_TEMPLATES, TemplateInputError
from app.services.trial_service import REQUIREMENTS_OMITTED, TrialIssue, TrialOutcome

logger = logging.getLogger(__name__)

READ_SECTIONS_WHITELIST = {"structure", "slots", "references", "constraints"}


def project_component_context(component: dict, sections: set[str], *, include_example: bool = False) -> dict:
    """Project an authorized working component without reading or changing workspace state."""
    from app.services.component_contract import (
        SUPPORTED_COMPONENT_TYPES, contract_constraints_text, normalize_component,
    )

    comp = normalize_component(component)
    result = {}
    if "structure" in sections:
        result["component"] = comp
    if "slots" in sections:
        result["slots"] = comp.get("dataSlots") or []
    if "references" in sections:
        result["references"] = comp.get("slotReferences") or []
    if "constraints" in sections:
        brief = contract_constraints_text(comp, include_example=include_example)
        result["constraints"] = [
            "type 取 " + "|".join(sorted(SUPPORTED_COMPONENT_TYPES)) + "。",
            *brief["constraints"],
        ]
        if include_example:
            result["contractExample"] = brief["example"]
            result["contractExampleIssues"] = brief["exampleIssues"]
    return result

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

TEMPLATE_FIELDS = {"templateId", "templateArgs"}
REPAIR_FIELDS = {"attemptId", "repairs"}
TEMPLATE_EXCLUSIVE_FIELDS = REPAIR_FIELDS | {"componentAfter", "supply"}
TEMPLATE_INPUT_GUIDANCE = (
    "模板入口只接受 templateId、templateArgs 和可选 requirements；"
    "不可同时提交 componentAfter、supply、attemptId 或 repairs。"
    "首次使用模板可省略 requirements，服务端从可唯一定位的用户原文生成支持的几何、标签、表格实测项。"
    "模板实测通过后，未覆盖的原文由服务端安排至多一次限定范围的语义复核；无需重写组件或重复提交已覆盖要求。"
    "不要重复或覆盖服务端生成的要求。"
)
TEMPLATE_ARGS_SCHEMA = {
    "type": "object",
    "properties": {
        "rows": {"type": "array", "minItems": 1, "items": {
            "type": "object", "properties": {
                "status": {"type": "string"}, "units": {"type": "integer", "minimum": 0},
                "tint": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"},
            }, "required": ["status", "units", "tint"], "additionalProperties": False,
        }},
        "exampleRef": {"type": "object", "properties": {
            "messageId": {"type": "string", "description": "current 或服务端原始用户消息 ID"},
            "quote": {"type": "string", "description": "逐字摘自原始用户消息"},
        }, "required": ["messageId", "quote"], "additionalProperties": False},
    },
    "required": ["rows", "exampleRef"], "additionalProperties": False,
}

TRIAL_COMPONENT_CHANGE_SPEC = {
    "type": "function",
    "function": {
        "name": "trial_component_change",
        "description": (
            "在副本上试做目标组件的变更候选。完整定义、授权局部修正、注册模板三选一。"
            + TEMPLATE_INPUT_GUIDANCE +
            "依据固定基线核对组件 ID、字段白名单、槽位与引用，"
            "返回差异摘要、校验警告与错误。不写任何持久化数据。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "componentAfter": {
                    "type": "object",
                    "description": (
                        "目标组件的完整新定义（JSON 对象）。不与局部修正或注册模板混用。"
                        "槽位与数据计划的省略字段协议：" + SLOT_INPUT_GUIDANCE
                    ),
                },
                "templateId": {
                    "type": "string", "enum": sorted(COMPONENT_TEMPLATES),
                    "description": "仅当模板覆盖用户要求时主动选择。设备状态双环和右侧明细使用原文样例；"
                                   "不适用则继续使用完整定义。" + TEMPLATE_INPUT_GUIDANCE,
                },
                "templateArgs": {**TEMPLATE_ARGS_SCHEMA,
                                 "description": "提交原文状态、非负数量、六位色值及引用，包含零值明细；"
                                                "服务端构造候选，无需重发候选。"},
                "attemptId": {
                    "type": "string",
                    "description": (
                        "可选。服务端上次试做失败反馈里的 repairable.attemptId；"
                        "与 repairs 一起提交表示对上次失败输入做局部修正"
                        "（仅在本次执行内有效，过期则要求完整候选）"
                    ),
                },
                "repairs": {
                    "type": "array",
                    "description": (
                        "可选，与 attemptId 搭配。每项 {path, value} 必须显式提供 value；"
                        "path 只接受本次反馈 repairable.paths 列出的路径；值按 fields 中的规则填写。"
                        "不得同时提交 supply 或 requirements；服务端继承冻结的输入和要求。"
                        "有 repairable.example 时可参考，无可修路径则提交完整候选。"
                        "数组下标绑定该次快照；重复、父子冲突、越界或越权路径整批拒绝"
                        "（全有或全无）。修正后服务端完整重跑校验、供数与渲染"
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "value": {},
                        },
                        "required": ["path", "value"],
                        "additionalProperties": False,
                    },
                },
                "supply": {
                    "type": "object",
                    "description": (
                        "可选，可整体省略（省略=沿用默认模拟参数）。提供时必须是对象："
                        "{period, paramsBySlot, examples, exampleRefs}；"
                        "period 取 yesterday|last7days|last30days；"
                        "paramsBySlot 是「槽位ID→参数对象」的映射，每个槽位参数必须是对象，"
                        '示例 {"paramsBySlot":{"power":{"base":120}}}；'
                        "base 是生成基准（不是最终读数），基准 0 的写法是 {\"base\":0}；"
                        "paramsBySlot 的值不能直接写数字/字符串/数组/null。"
                        "examples 是「数据集ID→样例行数组」（用户明确给出的数值原样保留）；"
                        "exampleRefs 是「数据集ID→{messageId,quote}」，quote 可为短片段"
                        "（含对象名即可）但必须逐字摘自"
                        "本轮用户消息（服务端核对归属与字段证据）。"
                        + EXAMPLE_REFERENCE_GUIDANCE
                    ),
                },
                "requirements": {
                    "type": "array",
                    "description": (
                        f"{REQUIREMENTS_GUIDANCE} 模板入口省略时生成受支持的原文实测要求；"
                        "模板显式补充项与服务端生成项一并校验，不得覆盖生成项。"
                        "其他入口修正候选时可省略字段以沿用已保留要求。"
                        "如果填写，不得删除或降级已保留的自填要求。每条："
                        "{id, source:{quote:用户原话片段}, target:{path}, "
                        "expect:{type,...}, evidence, mandatory}。"
                        f"expect.type 取 {'|'.join(sorted(EXPECT_TYPES))}；"
                        f"evidence 取 {'|'.join(sorted(EVIDENCE_TYPES))}。不得携带 actual/passed "
                        "等已验事实字段（实际值由服务端取证）。\n"
                        + display_metric_guidance()
                    ),
                    "items": {"type": "object"},
                },
            },
            "additionalProperties": False,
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
    trial_outcome: TrialOutcome | None = None


def _template_failure(trial, code, path, message, *, problems=(), template_id=None):
    trial.invalidate_candidate()
    issues = [TrialIssue("contract", p.get("path", path), p.get("message", message),
                         details={**p, "code": p.get("code", code), "retryable": True})
              if isinstance(p, dict) else
              TrialIssue("contract", path, p, details={"code": code, "retryable": True})
              for p in (problems or (message,))]
    outcome = TrialOutcome(ok=False, code=code, issues=issues, template_id=template_id)
    return ToolResult(False, {"ok": False, "code": code, "issues": outcome.issues_as_dicts(),
                              "instruction": TEMPLATE_INPUT_GUIDANCE + " 请修正输入或改用完整定义。"},
                      code, message, outcome)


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
        if TEMPLATE_FIELDS & args.keys():
            return ""  # 模板输入由 handler 校验，以统一返回可恢复的试做问题。
        has_repair = bool(REPAIR_FIELDS & args.keys())
        if has_repair and {"componentAfter", "supply", "requirements"} & args.keys():
            return "attemptId+repairs 不可与 componentAfter、supply 或 requirements 同时提交"
        if has_repair:
            attempt_id = args.get("attemptId")
            if not isinstance(attempt_id, str) or not attempt_id.strip():
                return "attemptId 必须是服务端反馈中 repairable.attemptId 的字符串"
            repairs = args.get("repairs")
            if not isinstance(repairs, list) or not repairs:
                return "repairs 必须是非空数组（每项 {path, value}）"
            if any(not isinstance(r, dict) or not isinstance(r.get("path"), str)
                   or not r.get("path").strip() for r in repairs):
                return "repairs 每项必须是含非空 path 字符串的对象"
        elif not isinstance(args.get("componentAfter"), dict):
            return ("componentAfter 必须是组件定义对象；"
                    "对上次失败做局部修正时改用 attemptId+repairs")
        requirements = args.get("requirements")
        if "requirements" in args and not isinstance(requirements, list):
            return "requirements 必须是数组（每条为对象）"
        if isinstance(requirements, list) and \
                any(not isinstance(r, dict) for r in requirements):
            return "requirements 每条必须是对象"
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
            if comp is None:
                return ToolResult(ok=False, data={}, error_code="TARGET_GONE",
                                  error_message=f"目标组件 {target_id} 不存在")
            result: dict[str, Any] = {
                "ok": True,
                "targetId": target_id,
                "baseVersion": base_version,
                "baselineVersion": base_version,
                "lastValidRevision": trial.trial.last_valid.revision if trial.trial.last_valid else None,
                **project_component_context(comp, wanted, include_example=True),
            }
            return ToolResult(ok=True, data=result)

        state = workspace.read_current(report_id, user)
        template = state["template"] or {}
        sections_list = template.get("sections") or []
        component = next((c for c in sections_list if c.get("id") == target_id), None)
        if component is None:
            return ToolResult(ok=False, data={}, error_code="TARGET_GONE",
                              error_message=f"目标组件 {target_id} 不存在")
        result = {
            "ok": True,
            "targetId": target_id,
            "baseVersion": base_version,
            **project_component_context(component, wanted, include_example=True),
        }
        return ToolResult(ok=True, data=result)

    async def _trial_component_change(args: dict) -> ToolResult:
        if trial is None:
            return ToolResult(ok=False, data={}, error_code="TRIAL_UNAVAILABLE",
                              error_message="试做服务未绑定，无法执行试做")
        template_id = None
        hint = ""
        if TEMPLATE_FIELDS & args.keys():
            selected = args.get("templateId")
            if TEMPLATE_EXCLUSIVE_FIELDS & args.keys() or args.keys() - (TEMPLATE_FIELDS | {"requirements"}):
                return _template_failure(trial, "TEMPLATE_INVALID", "$", TEMPLATE_INPUT_GUIDANCE)
            if not isinstance(selected, str) or selected not in COMPONENT_TEMPLATES:
                return _template_failure(trial, "TEMPLATE_UNKNOWN", "templateId",
                                         "请选择已注册的模板：" + "、".join(sorted(COMPONENT_TEMPLATES)))
            template_id = selected
            inputs = args.get("templateArgs")
            if not isinstance(inputs, dict) or inputs.keys() != TEMPLATE_ARGS_SCHEMA["properties"].keys():
                return _template_failure(trial, "TEMPLATE_INVALID", "templateArgs",
                                         "templateArgs 必须且仅包含 rows 和 exampleRef", template_id=template_id)
            rows, ref = inputs["rows"], inputs["exampleRef"]
            row_keys = TEMPLATE_ARGS_SCHEMA["properties"]["rows"]["items"]["properties"].keys()
            ref_keys = TEMPLATE_ARGS_SCHEMA["properties"]["exampleRef"]["properties"].keys()
            if not isinstance(rows, list) or not rows or any(
                not isinstance(row, dict) or row.keys() != row_keys for row in rows
            ):
                return _template_failure(trial, "TEMPLATE_INVALID", "templateArgs.rows",
                                         "rows 必须是非空数组，每行仅含 status、units 和 tint", template_id=template_id)
            if not isinstance(ref, dict) or ref.keys() != ref_keys:
                return _template_failure(trial, "TEMPLATE_INVALID", "templateArgs.exampleRef",
                                         "exampleRef 必须且仅包含 messageId 和 quote", template_id=template_id)
            try:
                built = COMPONENT_TEMPLATES[template_id](
                    trial.trial.get_current_component(), user_text=trial.source_text,
                    rows=rows, example_ref=ref, client_message_id=trial.original_message_id,
                )
            except TemplateInputError as exc:
                provenance = any(isinstance(p, dict) and str(p.get("path", "")).startswith("supply.")
                                 for p in exc.problems)
                problems = [dict(p, path=p["path"].replace("supply.examples.facts", "templateArgs.rows", 1)
                                                      .replace("supply.exampleRefs.facts", "templateArgs.exampleRef", 1))
                            if isinstance(p, dict) else p for p in exc.problems]
                return _template_failure(trial, "TEMPLATE_PROVENANCE_INVALID" if provenance else "TEMPLATE_INVALID",
                                         "templateArgs", str(exc), problems=problems, template_id=template_id)
            requirements = args.get("requirements", REQUIREMENTS_OMITTED)
            generated = {req["id"]: req for req in built["requirements"]}
            if requirements is REQUIREMENTS_OMITTED and generated:
                retained = {req["id"]: req for req in trial.retained_requirements()}
                requirements = list((retained | generated).values())
            elif requirements == []:
                return _template_failure(trial, "PLAN_REQUIRED", "requirements",
                                         "模板要求不可显式提交空数组；请省略字段或补充有原文出处的要求。",
                                         template_id=template_id)
            elif generated and isinstance(requirements, list):
                if any(isinstance(req, dict) and isinstance(req.get("id"), str)
                       and req["id"].strip() in generated for req in requirements):
                    return _template_failure(trial, "REQUIREMENTS_INVALID", "requirements",
                                             "不得重复或覆盖服务端生成的模板要求。", template_id=template_id)
                requirements = [*generated.values(), *requirements]
            if not built["positiveRows"]:
                return _template_failure(trial, "TEMPLATE_EMPTY_RING", "templateArgs.rows",
                                         "双环至少需要一个非零状态。", template_id=template_id)
            outcome = await trial.execute(
                built["componentAfter"], built["supply"], requirements=requirements,
                template_id=template_id, template_scope=built["uncoveredText"],
                template_positive_rows=built["positiveRows"],
            )
            outcome.template_id = template_id
        elif REPAIR_FIELDS & args.keys():
            if {"componentAfter", "supply", "requirements"} & args.keys():
                return ToolResult(False, {"repairable": trial.pending_repair_info()},
                                  "REPAIR_INVALID", "局部修正只接受 attemptId 和 repairs")
            comp, supply, requirements, repair_issues, hint = trial.build_repaired_candidate(
                args.get("attemptId"), args.get("repairs"))
            if repair_issues:
                repairable = trial.pending_repair_info() or {}
                return ToolResult(
                    ok=False,
                    data={"ok": False, "code": "REPAIR_INVALID", "issues": [i.as_dict() for i in repair_issues],
                          **({"repairable": repairable} if repairable else {})},
                    error_code="REPAIR_INVALID",
                    error_message="；".join(i.message for i in repair_issues),
                    trial_outcome=TrialOutcome(
                        ok=False, code="REPAIR_INVALID", issues=repair_issues))
            outcome = await trial.execute(comp, supply, requirements=requirements)
        else:
            # G1（20261224）：工具入口与直接终答同一服务器判定——要求清单随工具提交。
            try:
                outcome = await trial.execute(args["componentAfter"], args.get("supply"),
                                              requirements=args.get("requirements", REQUIREMENTS_OMITTED))
            except KeyError as exc:
                return ToolResult(ok=False, data={"issues": [
                    {"stage": "contract", "path": "$",
                     "message": f"缺少必要参数 {exc}；请提交完整候选 componentAfter"
                     "（或对上次失败用 attemptId+repairs 局部修正）",
                     "details": {"code": "CANDIDATE_INVALID", "retryable": True}}]},
                    error_code="CANDIDATE_INVALID",
                    error_message=f"缺少必要参数 {exc}",
                    trial_outcome=TrialOutcome(ok=False, code="CANDIDATE_INVALID", issues=[
                        TrialIssue("contract", "$", f"缺少必要参数 {exc}",
                                   details={"code": "CANDIDATE_INVALID", "retryable": True})]))
            except TypeError as exc:
                # P0-4（20261227）：模型产出畸形数据类型（如 dict id）导致内部
                # TypeError → 结构化拒绝而非崩溃，模型可在同预算内修正。
                return ToolResult(ok=False, data={"issues": [
                    {"stage": "contract", "path": "$",
                     "message": f"候选数据类型不合法：{exc}",
                     "details": {"code": "CANDIDATE_TYPE_ERROR", "retryable": True}}]},
                    error_code="CANDIDATE_INVALID",
                    error_message=f"候选数据类型不合法：{exc}",
                    trial_outcome=TrialOutcome(ok=False, code="CANDIDATE_INVALID", issues=[
                        TrialIssue("contract", "$",
                                   f"候选数据类型不合法：{exc}",
                                   details={"code": "CANDIDATE_TYPE_ERROR", "retryable": True})]))
        if not outcome.ok:
            repairable = trial.pending_repair_info()
            data = dict(outcome.observation or {})
            if repairable:
                # C：失败反馈携带待修 attemptId 与最短修正示例（三处一致）。
                data["repairable"] = repairable
            if hint:
                data["repairHint"] = hint
            return ToolResult(ok=False, data=data,
                              error_code=outcome.code,
                              error_message="；".join(i.message for i in outcome.issues),
                              trial_outcome=outcome)
        if outcome.code == "REVIEW_PENDING" or template_id is not None:
            # Keep the full observation for adjudication and tracing, not the tool message.
            observation = outcome.observation
            receipt = {key: observation[key] for key in (
                "ok", "code", "trialId", "trialRevision", "targetId", "baseVersion",
            )}
            if outcome.code == "REVIEW_PENDING":
                receipt["review"] = {key: observation["review"][key] for key in ("status", "reviewId")}
            if template_id is not None:
                receipt["templateId"] = template_id
            return ToolResult(ok=True, data=receipt, trial_outcome=outcome)
        return ToolResult(ok=True, data=outcome.observation, trial_outcome=outcome)

    return {
        "read_current_component": _read_current_component,
        "trial_component_change": _trial_component_change,
    }


def tool_declarations() -> list[dict]:
    """返回给供应商的工具声明（OpenAI function-calling 格式）。"""
    return [READ_CURRENT_COMPONENT_SPEC, TRIAL_COMPONENT_CHANGE_SPEC]
