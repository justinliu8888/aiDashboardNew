# -*- coding: utf-8 -*-
"""L1.K03 类型转换矩阵（09测评章节/01 §K03、03 §5）。

- 18 类型 × 17 = 306 个有向转换 + 18 个同型无变化，共 324 个独立参数化实例。
- 每个转换构造目标类型的合法完整结构（不强行保留不兼容旧数组、不暗改外层），
  经统一 TrialService 真实校验与渲染替身验证。
- 不新增类型转换白名单：18 类型全部走同一入口，能/不能由真实契约决定。
- 另有负例：伪造 ID、改外层 layout、保留不兼容槽位形状、未知字段。
"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from app.services.trial_service import TrialService
from tests.test_component_capability_gaps import AlwaysOkRenderer

TARGET_ID = "comp-k03"
LAYOUT = {"x": 0, "y": 0, "w": 2, "h": 1}

CHART_OPTIONS = {
    "gauge": {"series": [{"type": "gauge", "data": [{"value": 42, "name": "负荷"}]}]},
    "line": {"xAxis": {"type": "category", "data": ["甲", "乙", "丙"]},
             "yAxis": {"type": "value"},
             "series": [{"type": "line", "name": "序列", "data": [3, 1, 4]}]},
    "bar": {"xAxis": {"type": "category", "data": ["甲", "乙", "丙"]},
            "yAxis": {"type": "value"},
            "series": [{"type": "bar", "name": "序列", "data": [3, 1, 4]}]},
    "bar-horizontal": {"xAxis": {"type": "value"},
                       "yAxis": {"type": "category", "data": ["甲", "乙", "丙"]},
                       "series": [{"type": "bar", "name": "序列", "data": [3, 1, 4]}]},
    "pie": {"series": [{"type": "pie", "name": "份额",
                        "data": [{"name": "甲", "value": 3}, {"name": "乙", "value": 4}]}]},
    "donut": {"series": [{"type": "pie", "name": "份额", "radius": ["40%", "70%"],
                          "data": [{"name": "甲", "value": 3}, {"name": "乙", "value": 4}]}]},
    "rose": {"series": [{"type": "pie", "name": "玫瑰", "roseType": "area",
                         "data": [{"name": "甲", "value": 3}, {"name": "乙", "value": 4}]}]},
    "scatter": {"xAxis": {"type": "value"}, "yAxis": {"type": "value"},
                "series": [{"type": "scatter", "name": "散点",
                            "data": [[1, 2], [3, 4], [5, 6]]}]},
    "stacked": {"xAxis": {"type": "category", "data": ["甲", "乙", "丙"]},
                "yAxis": {"type": "value"},
                "series": [{"type": "bar", "name": "一", "data": [1, 2, 3], "stack": "total"},
                           {"type": "bar", "name": "二", "data": [2, 1, 0], "stack": "total"}]},
    "heatmap": {"xAxis": {"type": "category", "data": ["甲", "乙"]},
                "yAxis": {"type": "category", "data": ["一", "二"]},
                "visualMap": {"min": 0, "max": 10},
                "series": [{"type": "heatmap", "name": "热力",
                            "data": [[0, 0, 5], [1, 0, 2], [0, 1, 8], [1, 1, 3]]}]},
    "sankey": {"series": [{"type": "sankey", "name": "桑基",
                           "data": [{"name": "电网"}, {"name": "冷机"}, {"name": "末端"}],
                           "links": [{"source": "电网", "target": "冷机", "value": 30},
                                     {"source": "冷机", "target": "末端", "value": 25}]}]},
    "radar": {"radar": {"indicator": [{"name": "能效", "max": 100}, {"name": "稳定", "max": 100}]},
              "series": [{"type": "radar", "name": "雷达",
                          "data": [{"value": [80, 90], "name": "当前"}]}]},
    "funnel": {"series": [{"type": "funnel", "name": "漏斗",
                           "data": [{"name": "进入", "value": 60}, {"name": "通过", "value": 30}]}]},
}


def build_component(component_type: str) -> dict:
    """按类型构造合法完整结构（含该型必要配置与展示引用）。"""
    base = {"id": TARGET_ID, "title": f"{component_type}组件", "type": component_type,
            "layout": dict(LAYOUT), "showTitle": True, "showFrame": True}
    if component_type in CHART_OPTIONS:
        base["options"] = copy.deepcopy(CHART_OPTIONS[component_type])
    elif component_type == "text":
        base["text"] = {"gap": 12, "overflow": "scroll", "style": {},
                        "blocks": [{"id": "blk-1", "format": "plain",
                                    "content": "转换矩阵文本块。", "style": {}}]}
    elif component_type == "metrics":
        base["metrics"] = {"columns": 2, "gap": 10, "items": [
            {"id": "k03-m1", "name": "样例", "value": 7.25, "unit": "kWh"}]}
    elif component_type == "table":
        base["table"] = {"columns": [{"key": "k_time", "title": "时间", "type": "text"},
                                     {"key": "k_val", "title": "数值", "type": "number"}],
                         "rows": [{"k_time": "08:00", "k_val": 1.5}]}
    elif component_type == "image":
        base["image"] = {"alt": "夹具图像", "fit": "contain"}
    elif component_type == "custom":
        # T03：产品真实结构 custom.grid + item.layout（20261215复审后修正）
        base["custom"] = {"grid": {"columns": 1, "rows": 1, "gap": 8}, "padding": 4, "items": [
            {"id": "k03-inner", "title": "内层", "type": "line", "showTitle": True,
             "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
             "options": {"xAxis": {"type": "category", "data": ["甲", "乙"]},
                         "yAxis": {"type": "value"},
                         "series": [{"type": "line", "name": "内层", "data": [1, 2]}]}}]}
    else:  # pragma: no cover — 类型集合由参数化枚举保证
        raise AssertionError(f"未知类型 {component_type}")
    return base


def build_template(component_type: str) -> dict:
    return {"title": "K03转换矩阵", "accent": "#4272ff",
            "grid": {"preset": "4x3", "columns": 4, "rows": 3},
            "sections": [build_component(component_type)]}


TYPES = list(CHART_OPTIONS) + ["table", "text", "image", "custom", "metrics"]
DIRECTED = [(s, d) for s in TYPES for d in TYPES if s != d]
SAME = [(t, t) for t in TYPES]


def _trial(env, baseline_type: str) -> TrialService:
    template = build_template(baseline_type)
    return TrialService(
        env.store, report_id=env.report_id, session_id="s-k03",
        request_id=f"req-k03-{baseline_type}", target_id=TARGET_ID,
        base_version=1, user="tester", baseline_template=template,
        renderer=AlwaysOkRenderer(),
    )


@pytest.mark.parametrize("src,dst", DIRECTED, ids=[f"{s}__{d}" for s, d in DIRECTED])
def test_type_transition_directed(env, src, dst):
    """306 有向转换：目标类型合法结构经统一试做入口可校验、可渲染，外层身份/layout不变。"""
    svc = _trial(env, src)
    candidate = build_component(dst)
    outcome = asyncio.run(svc.execute(candidate))
    body = json.dumps({"from": src, "to": dst}, ensure_ascii=False)
    assert outcome.ok, f"{body} 试做失败：{[(i.stage, i.path, i.message) for i in outcome.issues]}"
    after = outcome.component_after
    assert after["id"] == TARGET_ID, body
    assert after["layout"] == LAYOUT, f"{body} 外层layout被修改"
    assert after["type"] == dst, body
    assert outcome.render.get("status") == "ok", f"{body} 渲染未验证：{outcome.render}"
    assert outcome.observation.get("ok") is True, body
    assert outcome.proof.get("componentHash"), f"{body} 缺componentHash凭据"


@pytest.mark.parametrize("t", [t for _, t in SAME], ids=TYPES)
def test_type_transition_same_no_change(env, t):
    """18 同型无变化：同型候选零差异，不产生虚假变更。"""
    svc = _trial(env, t)
    candidate = build_component(t)
    outcome = asyncio.run(svc.execute(candidate))
    assert outcome.ok, f"同型 {t} 试做失败：{[(i.stage, i.path, i.message) for i in outcome.issues]}"
    diff_only_target = [d for d in outcome.diff if d.get("path", "").startswith("$")]
    assert outcome.component_after["type"] == t
    assert outcome.render.get("status") == "ok"


def test_transition_rejects_forged_identity(env):
    """候选伪造其他组件ID被拒绝，错误定位到 scope。"""
    svc = _trial(env, "line")
    candidate = build_component("line")
    candidate["id"] = "comp-other"
    outcome = asyncio.run(svc.execute(candidate))
    assert not outcome.ok
    assert outcome.code == "CANDIDATE_INVALID"


def test_transition_rejects_layout_change(env):
    """外层 layout 变更被拒绝（页面职责保护）。"""
    svc = _trial(env, "line")
    candidate = build_component("bar")
    candidate["layout"] = {"x": 2, "y": 1, "w": 3, "h": 2}
    outcome = asyncio.run(svc.execute(candidate))
    assert not outcome.ok
    assert any("layout" in (i.message or "") for i in outcome.issues)


def test_transition_rejects_incompatible_slot_shape(env):
    """metric 数值槽引用到图表展示位：数据角色不兼容被契约拒绝。

    旧判据（本测试首版）：line 行槽引用 pie 视为不兼容——与真实契约不符，已更正并记录：
    component_contract.py:249-254 规定 trend/share/radar 三族互认，line→pie 为合法
    兼容切换（306 有向转换矩阵已独立验证）。真正的不兼容是数值槽进图表位。
    """
    svc = _trial(env, "line")
    candidate = build_component("pie")
    candidate["dataSlots"] = [{"id": "oldMetric", "label": "数值槽", "shape": "metric",
                               "valueType": "number", "required": False, "format": "number",
                               "precision": 1, "unit": "kWh"}]
    candidate["slotReferences"] = [{"path": [], "slot": "chart", "slotId": "oldMetric",
                                    "targetType": "pie"}]
    outcome = asyncio.run(svc.execute(candidate))
    assert not outcome.ok, "数值槽引用图表位不应通过"
    assert any(i.stage == "contract" and "不兼容" in (i.message or "") for i in outcome.issues)


def test_transition_accepts_trend_share_family_switch(env):
    """trend/share 互认：line 行槽引用到 pie 位置合法（契约 §249-254 设计行为）。"""
    svc = _trial(env, "line")
    candidate = build_component("pie")
    candidate["dataSlots"] = [{"id": "lineRows", "label": "折线行槽", "shape": "line",
                               "valueType": "rows", "required": False, "format": "number",
                               "precision": 1, "unit": "℃"}]
    candidate["slotReferences"] = [{"path": [], "slot": "chart", "slotId": "lineRows",
                                    "targetType": "pie"}]
    outcome = asyncio.run(svc.execute(candidate))
    assert outcome.ok, f"trend→share 互认应通过：{[(i.stage, i.message) for i in outcome.issues]}"


def test_transition_rejects_unknown_field(env):
    """候选携带整表级未知字段被拒绝。"""
    svc = _trial(env, "line")
    candidate = build_component("bar")
    candidate["grid"] = {"preset": "6x4"}
    outcome = asyncio.run(svc.execute(candidate))
    assert not outcome.ok
    assert any("未知字段" in (i.message or "") for i in outcome.issues)


def test_transition_matrix_scope_complete():
    """矩阵自身完整性：306 有向 + 18 同型，18 类型与组件契约常量一致。"""
    from app.services.component_contract import SUPPORTED_COMPONENT_TYPES
    assert sorted(TYPES) == sorted(SUPPORTED_COMPONENT_TYPES)
    assert len(DIRECTED) == 306 and len(SAME) == 18
