"""请求级试做编排（§3.1/3.3/3.5/3.6）。

``TrialService`` 持有一个请求级 :class:`TrialWorkspace`，并统一执行
「目标核对 → 结构校验 → 固定供数 → 渲染 → attempt → 凭据（proof）」。
模型工具 ``trial_component_change`` 与最终候选路径共用 ``execute()``：
模型跳过工具直接提交候选时，也经过同一试做服务实际执行（§3 目标架构）。

试做不写正式定义、设计版本、已发布草案或应用回执；只有调用方
（``_finish_round``）依据成功结果固化草案修订。
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.services import clock, simulated_data
from app.services.component_contract import (
    binding_impacts,
    diff_summary,
    inherit_bindings,
    normalize_component,
    validate_component_changes,
)
from app.services.trial_workspace import TrialWorkspace
from app.services.preview_renderer import RenderInfraError, RenderTimeoutError, render_failure

logger = logging.getLogger(__name__)

RENDERER_VERSION = "trial-render-v1"


def _canonical_numbers(value: Any) -> Any:
    """跨端规范化：整值浮点归一为整数（JS Number 无 int/float 区分）。"""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        return int(value)
    if isinstance(value, dict):
        return {k: _canonical_numbers(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical_numbers(v) for v in value]
    return value


def canonical_sha256(value: Any) -> str:
    """服务端规范 JSON 序列化后的 SHA-256（§3.5 哈希口径）。

    与渲染 worker 的 canonicalStringify 同口径：键排序、紧凑分隔符、
    UTF-8、整值浮点归一。跨端核对哈希依赖这几点完全一致。
    """
    material = json.dumps(_canonical_numbers(value), ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), default=str)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


@dataclass
class TrialIssue:
    """一条具体问题：stage + 目标/子项路径 + 原因（§3.5 issues 契约）。"""
    stage: str
    path: str
    message: str

    def as_dict(self) -> dict:
        return {"stage": self.stage, "path": self.path, "message": self.message}


@dataclass
class TrialOutcome:
    """一次试做的完整结果（成功或失败）。"""
    ok: bool
    code: str = ""
    issues: list[TrialIssue] = field(default_factory=list)
    # 成功字段
    trial_revision: int | None = None
    component_after: dict | None = None
    before: dict | None = None
    diff: list = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    supply: dict | None = None
    supply_reused: bool = False
    period: str = ""
    render: dict = field(default_factory=dict)
    proof: dict = field(default_factory=dict)
    preview_payload: dict | None = None   # 物化后的完整临时模板载荷
    dependency_impacts: list = field(default_factory=list)  # A1 结构化绑定影响
    # 供模型观察的摘要（不含完整数据行）
    observation: dict = field(default_factory=dict)

    def issues_as_dicts(self) -> list[dict]:
        return [i.as_dict() for i in self.issues]


class TrialService:
    """每次设计请求创建一个；工具与最终候选共用。"""

    def __init__(
        self, store, *, report_id: str, session_id: str, request_id: str,
        target_id: str, base_version: int, user: str,
        baseline_template: dict, conditions: dict | None = None,
        proposal_component: dict | None = None, proposal_supply: dict | None = None,
        proposal_period: str = "", proposal_params: dict | None = None,
        renderer: Any | None = None, viewport: dict | None = None,
    ) -> None:
        self.store = store
        self.report_id = report_id
        self.session_id = session_id
        self.request_id = request_id
        self.target_id = str(target_id)
        self.base_version = int(base_version)
        self.user = user
        self.conditions = dict(conditions or {})
        self.renderer = renderer
        self.viewport = viewport or {"width": 480, "height": 270}
        self.trial_id = f"trial-{uuid.uuid4().hex[:10]}"
        self.trial = TrialWorkspace(
            report_id=report_id, target_id=self.target_id, base_version=self.base_version,
            baseline_template=baseline_template,
            proposal_component=proposal_component, proposal_supply=proposal_supply,
            user=user,
        )
        # 跨请求继承：有效草案的供数窗口与逐槽参数（§3.3 跨日续修）
        self.inherited_period = proposal_period
        self.inherited_params = dict(proposal_params or {})
        self._last_outcome: TrialOutcome | None = None
        self._request_supply: dict | None = None  # 本请求已固定的供数

    # ------------------------------------------------------------------

    @property
    def baseline_component(self) -> dict | None:
        return self.trial.get_baseline_component()

    def _supply_context(self, supply_plan: dict | None, component: dict) -> tuple[str, dict, bool, dict | None]:
        """解析本轮供数窗口与逐槽参数；返回 (period, paramsBySlot, inherited, inheritedWindow)。

        候选未显式给出时沿用服务端条件（§3.3：纯样式/同数据角色修正
        复用逐项值——条件里的 paramsBySlot 是上一轮固化的供数参数）。
        跨午夜续修：候选与条件都没有显式时间输入时，直接沿用有效草案的
        已固定窗口（不按当前时钟重新解释「昨日」）。
        """
        supply_plan = supply_plan or {}
        explicit_window = supply_plan.get("window") if isinstance(supply_plan.get("window"), dict) else None
        explicit_period = str(supply_plan.get("period") or "")
        # 20261222：paramsBySlot 仅接受映射；execute 已在入口做严格结构校验，
        # 这里对服务端继承（conditions/历史签名）保持宽松缺省语义（旧记录兼容）。
        request_pb = supply_plan.get("paramsBySlot")
        conditions_pb = self.conditions.get("paramsBySlot")
        params_by_slot = dict(request_pb if isinstance(request_pb, dict) else
                              (conditions_pb if isinstance(conditions_pb, dict) else {}))
        inherited = False
        inherited_window = None
        # A2/A4.3：候选没有显式时间输入（含 conditions 继承的相对语义）时，
        # 一律优先沿用已保存窗口——跨午夜续修不再按当前时钟重新解释「昨日」。
        if not explicit_period and not explicit_window and self.trial.proposal_supply:
            prior = self.trial.proposal_supply or {}
            prior_window = prior.get("window") or {}
            iso_like = isinstance(prior_window.get("start"), str) \
                and "T" in str(prior_window.get("start"))
            if prior_window.get("start") and prior_window.get("end") and iso_like:
                # 模拟 ISO 窗：直接沿用（左闭右开）。
                inherited_window = {"start": prior_window["start"], "end": prior_window["end"]}
                period = str(prior_window.get("period") or self.inherited_period or "")
                inherited = True
            elif prior_window.get("period") or prior_window.get("catalogId"):
                # 绑定离线窗（展示格式）：绑定槽位数据由绑定查询决定，窗口随
                # 绑定固定；模拟槽位按其 period 正常解析，不沿用展示格式窗口。
                period = str(prior_window.get("period") or self.inherited_period or "")
                inherited = True
            for sig in prior.get("signatures") or []:
                slot_id = sig.get("slotId")
                if slot_id and sig.get("params"):
                    params_by_slot.setdefault(slot_id, sig["params"])
        period = explicit_period or self.conditions.get("period") or ""
        if not period and self.inherited_period:
            period = self.inherited_period
            inherited = True
            for sig in (self.trial.proposal_supply or {}).get("signatures") or []:
                slot_id = sig.get("slotId")
                if slot_id and sig.get("params"):
                    params_by_slot.setdefault(slot_id, sig["params"])
        if not params_by_slot and self.inherited_params:
            params_by_slot = dict(self.inherited_params)
            inherited = True
        if not period and not inherited_window:
            period = "yesterday"
        return period, params_by_slot, inherited, (explicit_window or inherited_window)

    def _resolve_supply(self, component: dict, period: str, params_by_slot: dict,
                        window: dict | None = None) -> tuple[dict, bool]:
        """固定供数（关卡 C 统一入口）：bound+simulated 全量签名后复用。"""
        supply = resolve_component_supply(
            component, period=period, params_by_slot=params_by_slot, window=window,
            report_id=self.report_id)
        signature_ids = {s.get("slotId") for s in supply.get("signatures") or []}

        if component.get("dataSlots") and supply.get("signatures"):
            if self._request_supply is not None:
                prev = {s.get("slotId"): s for s in self._request_supply.get("signatures") or []}
                if set(prev) == signature_ids and \
                        all(prev.get(s.get("slotId")) == s for s in supply.get("signatures") or []):
                    return self._request_supply, True
            prior = self.trial.proposal_supply or {}
            prior_sigs = {s.get("slotId"): s for s in prior.get("signatures") or []}
            if prior.get("results") and set(prior_sigs) == signature_ids and \
                    all(prior_sigs.get(s.get("slotId")) == s for s in supply.get("signatures") or []):
                return prior, True
            reused = self.store.supply_by_identity(
                self.target_id, supply.get("signatures") or [], report_id=self.report_id)
            if reused is not None and set(
                    s.get("slotId") for s in reused.get("signatures") or []) == signature_ids:
                return reused, True
        return supply, False

    def _render_context_hash(self, baseline_template: dict, after: dict) -> str:
        grid = baseline_template.get("grid")
        accent = baseline_template.get("accent")
        return canonical_sha256({
            "grid": grid, "accent": accent, "targetLayout": after.get("layout"),
            "viewport": self.viewport, "rendererVersion": RENDERER_VERSION,
        })

    async def _run_render(self, payload_template: dict, supply: dict) -> dict:
        """调用注入的渲染器；未配置时记录 SKIPPED（A4 证据由真实链路提供）。"""
        if self.renderer is None:
            return {"status": "SKIPPED", "reason": "RENDERER_NOT_CONFIGURED",
                    "rendererVersion": RENDERER_VERSION, "viewport": self.viewport}
        render_input = {
            "payload": payload_template, "targetId": self.target_id,
            "rendererVersion": RENDERER_VERSION, "viewport": self.viewport,
            "supplyDigest": {
                "dataIdentity": supply.get("data_identity") or supply.get("dataIdentity"),
                "generatorVersion": supply.get("generator_version") or supply.get("generatorVersion"),
                "window": supply.get("window"),
            },
        }
        expected_input_hash = canonical_sha256(render_input)
        started = time.monotonic()
        try:
            result = await self.renderer.render(render_input, expected_input_hash=expected_input_hash)
        except Exception as exc:
            if isinstance(exc, (RenderTimeoutError, RenderInfraError)) and hasattr(exc, 'diagnostic'):
                raise
            raise render_failure(exc, started) from exc
        if not isinstance(result, dict):
            return {"status": "FAILED", "stage": "infra",
                    "reason": "RENDERER_BAD_RESPONSE", "rendererVersion": RENDERER_VERSION}
        got = result.get("renderInputHash")
        if got is not None and got != expected_input_hash:
            return {"status": "FAILED", "stage": "infra", "reason": "RENDER_INPUT_HASH_MISMATCH",
                    "expected": expected_input_hash, "actual": got,
                    "rendererVersion": RENDERER_VERSION}
        result.setdefault("rendererVersion", RENDERER_VERSION)
        result.setdefault("viewport", self.viewport)
        return result

    # ------------------------------------------------------------------

    def reuse_if_same(self, component_after_raw: dict, supply_plan: dict | None = None) -> TrialOutcome | None:
        """最终候选与 lastValid 的 component 哈希相同且供数计划一致时复用结果（§3.6）。"""
        last = self._last_outcome
        if last is None or not last.ok or last.component_after is None:
            return None
        try:
            after = normalize_component(copy.deepcopy(component_after_raw))
            after["id"] = self.target_id
        except Exception:  # noqa: BLE001 — 结构异常交给 execute 报具体错误
            return None
        if canonical_sha256(after) != canonical_sha256(last.component_after):
            return None
        # 20261222 定向补修：复用入口与工具/直接候选共用**同一份**规则——
        # 在任何宽松比较之前先跑 validate_supply_plan（原始值，不做 or {} 洗白）。
        # 显式 false/0/""/[]/父层标量/逐槽标量等非法输入一律返回 None，
        # 让调用方完整执行一次并由 execute 返回 SUPPLY_INVALID+路径；
        # 严禁非法输入被当成缺省或复用 lastValid 冒充通过。此前此处只有
        # 父层/pb 两层临时类型检查，逐槽值等规则与 execute 不一致。
        supply_errors = simulated_data.validate_supply_plan(supply_plan, last.component_after)
        if supply_errors:
            return None
        plan = supply_plan if isinstance(supply_plan, dict) else {}
        plan_pb = plan.get("paramsBySlot")
        if plan_pb is not None and not isinstance(plan_pb, dict):
            return None
        last_plan = (last.observation or {}).get("supplyPlan") or {}
        if str(plan.get("period") or "") != str(last_plan.get("period") or ""):
            return None
        # 逐槽参数映射比较（防御历史遗留的非映射值：按缺省处理，不抛异常）
        last_pb = (last_plan or {}).get("paramsBySlot")
        plan_pb_norm = dict(plan_pb) if isinstance(plan_pb, dict) else {}
        last_pb_norm = dict(last_pb) if isinstance(last_pb, dict) else {}
        if plan_pb_norm != last_pb_norm:
            return None
        # A2：显式 supply.window 与已接受试做的实际窗口不同 → 不得复用旧结果。
        plan_window = plan.get("window") if isinstance(plan.get("window"), dict) else None
        last_window = (last.supply or {}).get("window") or {}
        if plan_window or last_window:
            if (plan_window or {}).get("start") != last_window.get("start") or \
                    (plan_window or {}).get("end") != last_window.get("end"):
                return None
        return last

    # ------------------------------------------------------------------

    async def execute(
        self, component_after_raw: Any, supply_plan: dict | None = None,
    ) -> TrialOutcome:
        """统一试做入口：核对 → 校验 → 供数 → 渲染 → attempt → 凭据。"""
        issues: list[TrialIssue] = []
        baseline = self.trial.get_baseline_component()
        if baseline is None:
            return TrialOutcome(ok=False, code="TARGET_GONE", issues=[
                TrialIssue("scope", "$", f"目标组件 {self.target_id} 不存在")])

        # 1) 原始目标核对：先看原始 id 再规范化（§2：不覆盖候选 id）
        if not isinstance(component_after_raw, dict):
            return TrialOutcome(ok=False, code="CANDIDATE_INVALID", issues=[
                TrialIssue("contract", "$", "componentAfter 必须是组件定义对象")])
        raw_id = component_after_raw.get("id")
        if raw_id is None:
            issues.append(TrialIssue("contract", "id", "componentAfter 缺少 id，请携带目标组件 id"))
            return self._fail("CANDIDATE_INVALID", issues)
        if str(raw_id) != str(self.target_id):
            issues.append(TrialIssue(
                "scope", "id", f"候选目标 {raw_id} 与授权目标 {self.target_id} 不一致，禁止伪造其他目标"))
            return self._fail("CANDIDATE_INVALID", issues)

        # 2) 结构校验：相对正式基线的范围与有效性（外层 id/layout 保护）
        before = normalize_component(copy.deepcopy(baseline))
        try:
            after = normalize_component(copy.deepcopy(component_after_raw))
        except Exception as exc:  # noqa: BLE001
            return TrialOutcome(ok=False, code="CANDIDATE_INVALID", issues=[
                TrialIssue("contract", "$", f"组件定义无法规范化：{exc}")])
        after["id"] = before["id"]
        # A1.2：候选省略存量 dataBindings 时由服务端按身份继承（根组件与嵌套子项）。
        after = normalize_component(inherit_bindings(copy.deepcopy(baseline), after))
        errors, diff_paths = validate_component_changes(before, after)
        dependency_impacts = binding_impacts(before, after)
        if errors:
            for err in errors:
                issues.append(TrialIssue("contract", "$", err))
            return self._fail("CANDIDATE_INVALID", issues)

        # 2.5) 供数计划结构校验（20261222 任务书 §2）：模型输入的 supply 必须是
        # 对象、paramsBySlot 必须是「槽位ID→参数对象」映射。此前父层/逐槽值
        # 类型错误会在 _supply_context（try 外）与模拟供数内部抛未捕获
        # TypeError/AttributeError（页面 500 INTERNAL_ERROR），或因
        # `0 or {}`/`None or {}` 静默使用默认数值。结构合法后才进入窗口解析
        # 与默认值替换；错误返回 SUPPLY_INVALID + 准确路径 + 可执行修正示例，
        # 不写缓存、不推进修订，模型可在同一预算内收到反馈并纠正。
        supply_plan_errors = simulated_data.validate_supply_plan(supply_plan, after)
        if supply_plan_errors:
            self.trial.attempt_failed(after, "SUPPLY_INVALID")
            return self._fail("SUPPLY_INVALID", [
                TrialIssue("supply", path, message) for path, message in supply_plan_errors])

        # 3) 固定供数（参数契约/窗口错误作为可纠正 Observation 返回）
        period, params_by_slot, inherited, inherited_window = self._supply_context(supply_plan, after)
        try:
            supply, supply_reused = self._resolve_supply(after, period, params_by_slot,
                                                         window=inherited_window)
        except simulated_data.SlotParamError as exc:
            self.trial.attempt_failed(after, "SUPPLY_INVALID")
            return self._fail("SUPPLY_INVALID", [
                TrialIssue("supply", f"dataSlots.{exc.slot_id}", str(exc))])
        self._request_supply = supply

        # 4) 物化预览载荷（定义与带数载荷分开：正式定义仍存原始 component_after）
        filled = simulated_data.apply_supply_to_component(after, supply.get("results") or {})
        payload_template = copy.deepcopy(self.trial.export_template())
        sections = payload_template.get("sections") or []
        for i, sec in enumerate(sections):
            if sec.get("id") == self.target_id:
                sections[i] = filled
                break

        # 5) 渲染（基础设施错误与候选配置错误分开）
        render = await self._run_render(payload_template, supply)
        render_status = str(render.get("status") or "")
        if render_status == "FAILED":
            stage = str(render.get("stage") or "infra")
            code = "RENDER_INFRA" if stage == "infra" else "RENDER_FAILED"
            # §3.4-3：目标子树的具体问题计入候选问题，其他组件问题单独记录。
            detail_parts: list[str] = []
            for err in (render.get("targetErrors") or [])[:5]:
                detail_parts.append(str(err.get("message") or err))
            if not detail_parts:
                detail_parts.append(str(render.get("reason") or "未知原因"))
            issues.append(TrialIssue(stage, "$", "渲染失败：" + "；".join(detail_parts)))
            self.trial.attempt_failed(after, code)
            return self._fail(code, issues, supply=supply, period=period,
                              supply_reused=supply_reused, render=render)
        if render_status not in {"ok", "SKIPPED"}:
            issues.append(TrialIssue("render", "$", f"渲染返回未知状态 {render_status}"))
            self.trial.attempt_failed(after, "RENDER_FAILED")
            return self._fail("RENDER_FAILED", issues, supply=supply, period=period,
                              supply_reused=supply_reused, render=render)

        # 6) attempt：成功才替换当前有效临时结果
        supply_summary = {
            "period": period, "dataIdentity": supply.get("data_identity"),
            "generatorVersion": supply.get("generator_version"), "reused": supply_reused,
        }
        attempt = self.trial.attempt(after, supply_summary)
        trial_revision = attempt.revision

        # 7) proof 哈希（§3.5：内容口径，不含路径与时间戳）
        component_hash = canonical_sha256(after)
        supply_hash = canonical_sha256({
            "window": supply.get("window"), "signatures": supply.get("signatures"),
            "results": supply.get("results"), "dataIdentity": supply.get("data_identity"),
            "generatorVersion": supply.get("generator_version"),
        })
        context_hash = self._render_context_hash(self.trial.baseline_template, after)
        preview_payload_hash = canonical_sha256(payload_template)
        render_input_hash = canonical_sha256({
            "payload": payload_template, "targetId": self.target_id,
            "rendererVersion": RENDERER_VERSION, "viewport": self.viewport,
            "supplyDigest": {
                "dataIdentity": supply.get("data_identity"),
                "generatorVersion": supply.get("generator_version"),
                "window": supply.get("window"),
            },
        })
        proof = {
            "trialId": self.trial_id,
            "trialRevision": trial_revision,
            "componentHash": component_hash,
            "supplyHash": supply_hash,
            "contextHash": context_hash,
            "previewPayloadHash": preview_payload_hash,
            "renderInputHash": render_input_hash,
            "rendererConfirmedInputHash": render.get("renderInputHash"),
        }

        warnings: list[str] = []
        if inherited:
            warnings.append("供数窗口与逐槽参数沿用有效草案（跨请求续修）")
        if supply_reused:
            warnings.append("模拟供数按数据身份复用既有记录")
        if render_status == "SKIPPED":
            warnings.append(str(render.get("reason") or "RENDERER_NOT_CONFIGURED"))

        outcome = TrialOutcome(
            ok=True, code="TRIAL_OK", trial_revision=trial_revision,
            component_after=after, before=before,
            diff=diff_summary(before, after), warnings=warnings,
            supply=supply, supply_reused=supply_reused, period=period,
            render=render, proof=proof, preview_payload=payload_template,
            dependency_impacts=dependency_impacts,
        )
        outcome.observation = self._observation(outcome, supply_plan or {})
        self._last_outcome = outcome
        return outcome

    # ------------------------------------------------------------------

    def _fail(self, code: str, issues: list[TrialIssue], *, supply: dict | None = None,
              period: str = "", supply_reused: bool = False, render: dict | None = None) -> TrialOutcome:
        outcome = TrialOutcome(ok=False, code=code, issues=issues, supply=supply,
                               period=period, supply_reused=supply_reused,
                               render=render or {})
        outcome.observation = {
            "ok": False, "code": code,
            "issues": outcome.issues_as_dicts(),
            "lastValidRevision": self.trial.last_valid.revision if self.trial.last_valid else None,
        }
        return outcome

    def _observation(self, outcome: TrialOutcome, supply_plan: dict) -> dict:
        """给下一轮模型的真实观察（§3.5）：结构化事实，不含完整数据行。"""
        supply = outcome.supply or {}
        render = outcome.render or {}
        supply_view: dict[str, Any] = {
            "period": outcome.period,
            "dataIdentity": supply.get("data_identity") or supply.get("dataIdentity"),
            "generatorVersion": supply.get("generator_version") or supply.get("generatorVersion"),
            "reused": outcome.supply_reused,
            "slotCount": len(supply.get("signatures") or []),
        }
        render_view = {
            "status": render.get("status"),
            "rendererVersion": render.get("rendererVersion"),
            "viewport": render.get("viewport"),
            "componentCount": render.get("componentCount"),
            "chartCount": render.get("chartCount"),
            "seriesTypes": render.get("seriesTypes"),
            "errors": render.get("errors"),
            "screenshot": render.get("screenshotRef"),
        }
        return {
            "ok": True,
            "code": outcome.code,
            "trialId": self.trial_id,
            "trialRevision": outcome.trial_revision,
            "targetId": self.target_id,
            "baseVersion": self.base_version,
            "diff": outcome.diff,
            "warnings": outcome.warnings,
            "supply": supply_view,
            "render": render_view,
            "proof": outcome.proof,
            "dependencyImpacts": outcome.dependency_impacts,
            "supplyPlan": {
                "period": supply_plan.get("period"),
                "paramsBySlot": supply_plan.get("paramsBySlot") or {},
                "window": {"start": (supply.get("window") or {}).get("start"),
                           "end": (supply.get("window") or {}).get("end")},
            },
            "lastValidRevision": outcome.trial_revision,
        }

def resolve_component_supply(component: dict, *, period: str,
                             params_by_slot: dict | None = None,
                             window: dict | None = None,
                             report_id: str = "") -> dict:
    """统一供数入口（关卡 C/复审第六轮）：bound+simulated 全量签名与结果。

    供 TrialService 与 simulation_runner 共用，保证试做与模拟运行同源。
    """
    from app.services.offline_binding import offline_result_for_slot

    bound_results: dict[str, dict] = {}
    simulated_slots: list[dict] = []
    for slot in component.get("dataSlots") or []:
        if not isinstance(slot, dict) or not slot.get("id"):
            continue
        source = offline_result_for_slot(component, slot)
        if source.get("source") == "bound":
            bound_results[slot["id"]] = source
        else:
            simulated_slots.append(slot)
    simulated_component = {**component, "dataSlots": simulated_slots}
    sim_signatures, _resolved = simulated_data.signatures_for(
        simulated_component, period=period, params_by_slot=params_by_slot, window=window)
    bound_signatures = []
    for slot_id, source in bound_results.items():
        slot = next((s for s in component.get("dataSlots") or []
                     if s.get("id") == slot_id), {}) or {}
        bound_signatures.append({
            "slotId": slot_id, "shape": slot.get("shape"),
            "valueType": slot.get("valueType"), "unit": slot.get("unit"),
            "source": "bound", "inputId": source.get("inputId"),
            "querySignature": source.get("querySignature"),
            "windowStart": (source.get("window") or {}).get("start"),
            "windowEnd": (source.get("window") or {}).get("end"),
        })
    signatures = [*sim_signatures, *bound_signatures]
    built = simulated_data.build_supply(
        simulated_component, period=period, params_by_slot=params_by_slot, window=window)
    results = {**built["results"], **bound_results}
    identity_material = json.dumps(
        {"signatures": signatures, "results": results},
        ensure_ascii=False, sort_keys=True)
    data_identity = hashlib.sha256(identity_material.encode("utf-8")).hexdigest()
    window_out = next(iter(bound_results.values())).get("window") \
        if bound_results else built["window"]
    return {
        "supply_id": f"sup-{uuid.uuid4().hex[:12]}",
        "report_id": report_id,
        "target_id": component.get("id") or "",
        "window": window_out,
        "signatures": signatures,
        "results": results,
        "data_identity": data_identity,
        "generator_version": built["generatorVersion"],
        "created_at": clock.iso(clock.now()),
    }
