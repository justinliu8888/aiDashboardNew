"""首版模拟运行执行器（关卡 E）。

固定发布快照（不可变），对快照定义的每个组件槽位生成**离线演示结果**：
- 已绑定槽位 → 离线绑定结果（offline_binding，来源=bound）；
- 未绑定槽位 → 程序模拟（simulated_data，明确演示标识）；
- 绑定空/失败 → 记入状态，不伪装成功值。

本轮不注册生产定时任务；运行记录持久化，服务重启可查。
"""
from __future__ import annotations

import uuid
from typing import Any

from app.services import clock, simulated_data
from app.services.offline_binding import offline_result_for_slot
from app.services.simulated_data import apply_supply_to_component


def run_publication_snapshot(snapshot: dict, *, trigger_mode: str = "manual",
                             report_id: str = "") -> dict:
    """按发布快照执行一次模拟运行，返回运行结果载荷。

    结果与快照分离：快照是设计/绑定/口径的冻结；本函数产出的
    ``results``（逐组件逐槽位结果与来源）属于**运行记录**。
    """
    definition = (snapshot or {}).get("definition") or {}
    bindings = (snapshot or {}).get("bindings") or {}
    components = definition.get("sections") or []
    component_results: dict[str, dict] = {}
    failures: list[dict] = []
    for component in components:
        comp_id = component.get("id")
        if not comp_id:
            continue
        slots = component.get("dataSlots") or []
        # 复审第六轮：统一供数入口（与试做同源）——组件级解析 bound+simulated，
        # 未绑定槽位也产出有效模拟值（此前把单个槽位当组件传给 build_supply → 空）。
        comp_for_supply = {**component,
                           "dataBindings": (bindings or {}).get(comp_id) or component.get("dataBindings")}
        from app.services.trial_service import resolve_component_supply
        supply = resolve_component_supply(comp_for_supply, period="yesterday",
                                          report_id=report_id)
        slot_results = dict(supply.get("results") or {})
        for slot_id, r in slot_results.items():
            if not r.get("source"):
                # 未绑定槽位的模拟结果：明确演示标识（关卡 E2）
                r["source"] = "simulated"
                r["demo"] = True
            if r.get("status") == "error":
                failures.append({"componentId": comp_id, "slotId": slot_id,
                                 "kind": "bound_error",
                                 "message": r.get("error") or "绑定查询失败"})
            elif r.get("status") == "empty":
                failures.append({"componentId": comp_id, "slotId": slot_id,
                                 "kind": "empty", "message": "绑定查询无数据"})
        filled = simulated_data.apply_supply_to_component(component, slot_results) \
            if slot_results else component
        component_results[comp_id] = {
            "slotResults": slot_results,
            "materialized": filled,
            "sources": sorted({r.get("source") for r in slot_results.values()}),
        }
    return {
        "runKind": "simulation",
        "demo": True,
        "publicationId": (snapshot or {}).get("publicationId"),
        "designVersion": (snapshot or {}).get("designVersion"),
        "components": component_results,
        "failures": failures,
    }


def new_run_id() -> str:
    return f"run-{uuid.uuid4().hex[:12]}"
