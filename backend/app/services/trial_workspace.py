"""请求级临时模板工作区（§3.1）。

持有副本与最近有效结果，提供读取和试做接口。候选试做不写正式定义、
设计版本、已发布草案或应用回执。请求结束或取消时清理临时资源。
"""
from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class TrialAttempt:
    """一次试做的结果。"""
    revision: int
    component_after: dict
    supply_summary: dict
    warnings: list[str] = field(default_factory=list)
    render_ok: bool = False


class TrialWorkspace:
    """请求级临时模板工作区。

    - 初始化时深拷贝基线完整模板
    - 同目标同基线存在有效草案时以其 component_after 建立工作副本
    - 每次试做先建立独立 attempt 副本，成功后替换 current
    - 失败保留最近成功结果
    """

    def __init__(
        self,
        *,
        report_id: str,
        target_id: str,
        base_version: int,
        baseline_template: dict,
        proposal_component: dict | None = None,
        proposal_supply: dict | None = None,
        user: str = "tester",
    ) -> None:
        self.report_id = report_id
        self.target_id = target_id
        self.base_version = base_version
        self.user = user
        # 深拷贝基线完整模板
        self.baseline_template = copy.deepcopy(baseline_template)
        # 工作副本初始为基线模板
        self.working_template = copy.deepcopy(baseline_template)
        # 如果有有效草案，用其 component_after 作为工作副本起点
        if proposal_component:
            self._merge_proposal(proposal_component)
        self.proposal_supply = copy.deepcopy(proposal_supply) if proposal_supply else None
        # 试做状态
        self.last_valid: TrialAttempt | None = None
        self.revision_counter = 0
        self.attempts: list[dict] = []  # 执行历史（供调试）

    def _merge_proposal(self, proposal_component: dict) -> None:
        """将草案 component_after 合入工作副本模板。"""
        sections = self.working_template.get("sections") or []
        for i, sec in enumerate(sections):
            if sec.get("id") == self.target_id:
                sections[i] = copy.deepcopy(proposal_component)
                break

    def get_current_component(self) -> dict | None:
        """读取当前临时目标组件（最近有效结果或基线）。"""
        sections = self.working_template.get("sections") or []
        return next((c for c in sections if c.get("id") == self.target_id), None)

    def get_baseline_component(self) -> dict | None:
        """读取正式基线中的目标组件。"""
        sections = self.baseline_template.get("sections") or []
        return next((c for c in sections if c.get("id") == self.target_id), None)

    def read_component(self, sections: list[str] | None = None) -> dict:
        """工具读取接口：返回裁剪后的目标信息。"""
        comp = self.get_current_component()
        if comp is None:
            return {"error": "TARGET_GONE"}
        result: dict[str, Any] = {
            "ok": True,
            "targetId": self.target_id,
            "baseVersion": self.base_version,
        }
        wanted = set(sections) if sections else {"structure", "slots"}
        if "structure" in wanted:
            result["component"] = comp
        if "slots" in wanted:
            result["slots"] = comp.get("dataSlots") or []
        if "references" in wanted:
            result["references"] = comp.get("slotReferences") or []
        if "constraints" in wanted:
            result["constraints"] = [
                "只允许修改组件内部结构、文字、样式、槽位与引用",
                "外层卡片 ID 与 layout 由页面职责保护",
            ]
        result["lastValidRevision"] = self.last_valid.revision if self.last_valid else None
        return result

    def attempt(self, component_after: dict, supply_summary: dict | None = None) -> TrialAttempt:
        """在独立副本上执行试做；成功后替换当前有效结果，失败不影响。"""
        # 深拷贝当前工作副本作为 attempt 基础
        attempt_template = copy.deepcopy(self.working_template)
        sections = attempt_template.get("sections") or []
        found = False
        for i, sec in enumerate(sections):
            if sec.get("id") == self.target_id:
                sections[i] = copy.deepcopy(component_after)
                found = True
                break
        if not found:
            raise ValueError(f"目标组件 {self.target_id} 不在临时模板中")
        # S3/§3.2：伪造其他目标明确拒绝
        if component_after.get("id") != self.target_id:
            raise ValueError(f"候选 ID {component_after.get('id')} 与目标 {self.target_id} 不一致")
        self.revision_counter += 1
        attempt = TrialAttempt(
            revision=self.revision_counter,
            component_after=copy.deepcopy(component_after),
            supply_summary=copy.deepcopy(supply_summary or {}),
            warnings=[],
        )
        # 成功 → 替换当前有效结果
        self.working_template = attempt_template
        self.last_valid = attempt
        self.attempts.append({"revision": attempt.revision, "ok": True})
        return attempt

    def attempt_failed(self, component_after: dict, error: str) -> dict:
        """失败 attempt：不替换当前有效结果，记录历史。"""
        self.revision_counter += 1
        self.attempts.append({"revision": self.revision_counter, "ok": False, "error": error})
        return {"revision": self.revision_counter, "ok": False, "error": error}

    def attempt_pending(self, component_after: dict, supply_summary: dict | None = None) -> TrialAttempt:
        """G4：复核待定的暂存 attempt——占用独立尝试号，不推进有效副本。

        「可供复核的临时结果」与「可提交的有效结果」分离（02A §4.2）：
        复杂候选等待复核期间只保留请求内的临时结果，复核通过后由
        :meth:`promote` 推进有效副本。"""
        attempt_template = copy.deepcopy(self.working_template)
        sections = attempt_template.get("sections") or []
        found = False
        for i, sec in enumerate(sections):
            if sec.get("id") == self.target_id:
                sections[i] = copy.deepcopy(component_after)
                found = True
                break
        if not found:
            raise ValueError(f"目标组件 {self.target_id} 不在临时模板中")
        if component_after.get("id") != self.target_id:
            raise ValueError(f"候选 ID {component_after.get('id')} 与目标 {self.target_id} 不一致")
        self.revision_counter += 1
        attempt = TrialAttempt(
            revision=self.revision_counter,
            component_after=copy.deepcopy(component_after),
            supply_summary=copy.deepcopy(supply_summary or {}),
            warnings=[],
        )
        self.attempts.append({"revision": attempt.revision, "ok": True, "pending": True})
        return attempt

    def promote(self, attempt: TrialAttempt, supply: dict | None = None) -> TrialAttempt:
        """复核通过后推进暂存结果为有效副本（含暂存期间构造的供数）。"""
        attempt_template = copy.deepcopy(self.working_template)
        sections = attempt_template.get("sections") or []
        for i, sec in enumerate(sections):
            if sec.get("id") == self.target_id:
                sections[i] = copy.deepcopy(attempt.component_after)
                break
        self.working_template = attempt_template
        self.last_valid = attempt
        for record in reversed(self.attempts):
            if record.get("revision") == attempt.revision:
                record.pop("pending", None)
                break
        return attempt

    def export_template(self) -> dict:
        """导出当前临时完整模板（用于渲染/预览）。"""
        return copy.deepcopy(self.working_template)

    def get_proposal_component(self) -> dict | None:
        """返回最近有效试做的组件定义（用于固化草案）。"""
        if self.last_valid:
            return copy.deepcopy(self.last_valid.component_after)
        return None
