# -*- coding: utf-8 -*-
"""L1 图表原子操作（任务书 §5.2 C 组）：固定候选 + TrialService 真实校验。

每条分支：只改目标字段 → 契约接受 + 目标字段生效 + 兄弟系列/数据/轴/外层隔离。
真实渲染效果分支在 tests/test_l1_real_render_operations.py（真实 Chrome）。
"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from app.services.trial_service import TrialService
from app.services.trial_service import REQUIREMENTS_OMITTED
from tests.test_component_capability_gaps import AlwaysOkRenderer

TARGET = "comp-chart"


def line_base() -> dict:
    """两系列折线基线：甲乙丙 3/0/7 与 90/91/92，不同色，图例+轴标题，线宽2。"""
    return {"id": TARGET, "title": "趋势A", "type": "line", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {
                "legend": {"show": True},
                "xAxis": {"type": "category", "data": ["甲", "乙", "丙"], "name": "时间",
                          "axisLine": {"show": True}, "axisTick": {"show": False},
                          "axisLabel": {"fontSize": 10, "rotate": 0}},
                "yAxis": {"type": "value", "name": "温度℃",
                          "splitLine": {"lineStyle": {"color": "#333333"}}},
                "series": [
                    {"type": "line", "name": "温度", "data": [3, 0, 7],
                     "lineStyle": {"color": "#7c3aed", "width": 2}, "itemStyle": {"color": "#7c3aed"}},
                    {"type": "line", "name": "湿度", "data": [90, 91, 92],
                     "lineStyle": {"color": "#4272ff", "width": 2}, "itemStyle": {"color": "#4272ff"}},
                ],
            }}


def bar_base() -> dict:
    return {"id": TARGET, "title": "柱A", "type": "bar", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"xAxis": {"type": "category", "data": ["甲", "乙", "丙"]},
                        "yAxis": {"type": "value"},
                        "series": [
                            {"type": "bar", "name": "温度", "data": [3, 0, 7]},
                            {"type": "bar", "name": "湿度", "data": [90, 91, 92]},
                        ]}}


def pie_base() -> dict:
    return {"id": TARGET, "title": "饼A", "type": "pie", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"series": [{"type": "pie", "name": "份额", "radius": "50%",
                                    "center": ["50%", "50%"], "label": {"show": False},
                                    "data": [{"name": "甲", "value": 3}, {"name": "乙", "value": 4},
                                             {"name": "零", "value": 0}]}]}}


def donut_base() -> dict:
    base = pie_base()
    base["type"] = "donut"
    base["options"]["series"][0]["radius"] = ["40%", "70%"]
    return base


def gauge_base() -> dict:
    return {"id": TARGET, "title": "仪", "type": "gauge", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"series": [{"type": "gauge", "min": 0, "max": 100, "progress": {"show": True, "width": 8},
                                    "pointer": {"show": True}, "axisLabel": {"show": False},
                                    "data": [{"value": 42, "name": "负荷"}]}]}}


def radar_base() -> dict:
    return {"id": TARGET, "title": "雷达", "type": "radar", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"radar": {"indicator": [{"name": "能效", "max": 100}, {"name": "稳定", "max": 100}]},
                        "series": [{"type": "radar", "data": [{"value": [80, 90], "name": "当前"}]}]}}


def heatmap_base() -> dict:
    return {"id": TARGET, "title": "热力", "type": "heatmap", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"xAxis": {"type": "category", "data": ["甲", "乙"]},
                        "yAxis": {"type": "category", "data": ["一", "二"]},
                        "visualMap": {"min": 0, "max": 10, "inRange": {"color": ["#蓝色占位", "#红色占位"]}},
                        "series": [{"type": "heatmap", "data": [[0, 0, 5], [1, 1, 3]]}]}}


def sankey_base() -> dict:
    return {"id": TARGET, "title": "桑基", "type": "sankey", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"series": [{"type": "sankey", "nodeGap": 8,
                                    "label": {"position": "right"},
                                    "data": [{"name": "电网"}, {"name": "冷机"}],
                                    "links": [{"source": "电网", "target": "冷机", "value": 30}]}]}}


def funnel_base() -> dict:
    return {"id": TARGET, "title": "漏斗", "type": "funnel", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"series": [{"type": "funnel", "sort": "descending", "orient": "vertical", "gap": 2,
                                    "data": [{"name": "进入", "value": 60}, {"name": "通过", "value": 30}]}]}}


def scatter_base() -> dict:
    return {"id": TARGET, "title": "散点", "type": "scatter", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"xAxis": {"type": "value"}, "yAxis": {"type": "value"},
                        "series": [{"type": "scatter", "data": [[1, 2], [3, 4]]}]}}


BASELINES = {
    "line": line_base, "bar": bar_base, "pie": pie_base, "donut": donut_base,
    "gauge": gauge_base, "radar": radar_base, "heatmap": heatmap_base,
    "sankey": sankey_base, "funnel": funnel_base, "scatter": scatter_base,
}


def run_trial(env, baseline: dict, candidate: dict, requirements=None) -> "TrialService.TrialOutcome":
    svc = TrialService(env.store, report_id=env.report_id, session_id="s-l1-chart",
                       request_id=f"req-l1-chart-{TARGET}", target_id=TARGET,
                       base_version=1, user="tester", baseline_template={"title": "L1图表", "sections": [baseline]},
                       renderer=AlwaysOkRenderer())
    return asyncio.run(svc.execute(candidate, requirements=requirements if requirements is not None
                                   else REQUIREMENTS_OMITTED))


def deep_set(obj: dict, path: list, value):
    node = obj
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value


# 每条：CAP、分支ID、基线类型、目标options路径、新值、额外隔离断言键（默认全数据不变）
CHART_MUTATIONS = [
    ("CAP.C14", "series-color", "line", ["options", "series", 0, "lineStyle", "color"], "#e02020",
     {"colorIsSemanticRed": True}),
    ("CAP.C14", "series-color-second-unchanged", "line", ["options", "series", 0, "lineStyle", "color"], "#178666",
     {"secondUnchanged": True}),
    ("CAP.C15", "legend-show", "line", ["options", "legend", "show"], False, {}),
    ("CAP.C16", "tooltip", "line", ["options", "tooltip"], {"trigger": "axis"}, {}),
    ("CAP.C17", "inner-title", "line", ["options", "title"], {"text": "温度趋势"}, {}),
    ("CAP.C18", "axis-names", "line", ["options", "yAxis", "name"], "温度℃（更新）", {}),
    ("CAP.C19", "axis-label-size", "line", ["options", "xAxis", "axisLabel", "fontSize"], 12, {}),
    ("CAP.C20", "axis-line-hide", "line", ["options", "xAxis", "axisLine", "show"], False, {}),
    ("CAP.C21", "axis-tick", "line", ["options", "xAxis", "axisTick", "show"], True, {}),
    ("CAP.C22", "split-line-color", "line", ["options", "yAxis", "splitLine", "lineStyle", "color"], "#aaaaaa", {}),
    ("CAP.C23", "axis-rotate", "line", ["options", "xAxis", "axisLabel", "rotate"], 45, {}),
    ("CAP.C24", "smooth", "line", ["options", "series", 0, "smooth"], True, {}),
    ("CAP.C25", "line-width-2to3", "line", ["options", "series", 0, "lineStyle", "width"], 3, {}),
    ("CAP.C26", "symbol-size", "line", ["options", "series", 0, "symbolSize"], 8, {}),
    ("CAP.C27", "area-style", "line", ["options", "series", 0, "areaStyle"], {"opacity": 0.25}, {}),
    ("CAP.C28", "bar-width", "bar", ["options", "series", 0, "barWidth"], 20, {}),
    ("CAP.C29", "bar-radius", "bar", ["options", "series", 0, "itemStyle"], {"borderRadius": [6, 6, 0, 0]}, {}),
    ("CAP.C30", "stack", "bar", ["options", "series", 0, "stack"], "总量", {"stackBoth": True}),
    ("CAP.C33", "series-order", "line", ["options", "series"], None, {"reorder": True}),
    ("CAP.C34", "donut-radius", "donut", ["options", "series", 0, "radius"], ["45%", "75%"], {}),
    ("CAP.C35", "pie-center", "pie", ["options", "series", 0, "center"], ["55%", "50%"], {}),
    ("CAP.C36", "pie-label", "pie", ["options", "series", 0, "label"], {"show": True, "formatter": "{b}: {d}%"}, {}),
    ("CAP.C37", "rose-type", "pie", ["options", "series", 0, "roseType"], "area", {}),
    ("CAP.C38", "scatter-symbol-size", "scatter", ["options", "series", 0, "symbolSize"], 10, {}),
    ("CAP.C39", "gauge-range", "gauge", ["options", "series", 0, "max"], 150, {}),
    ("CAP.C40", "gauge-pointer", "gauge", ["options", "series", 0, "pointer"], {"show": False}, {}),
    ("CAP.C41", "gauge-progress", "gauge", ["options", "series", 0, "progress", "width"], 12, {}),
    ("CAP.C42", "gauge-axis-label", "gauge", ["options", "series", 0, "axisLabel"], {"show": True}, {}),
    ("CAP.C43", "radar-indicator-max", "radar", ["options", "radar", "indicator", 0, "max"], 120, {}),
    ("CAP.C44", "visual-map-colors", "heatmap", ["options", "visualMap", "inRange", "color"], ["#2563eb", "#ef4444"], {}),
    ("CAP.C45", "sankey-add-link", "sankey", ["options", "series", 0],
     {"links": [{"source": "电网", "target": "冷机", "value": 30}, {"source": "电网", "target": "光伏", "value": 12}],
      "data": [{"name": "电网"}, {"name": "冷机"}, {"name": "光伏"}]}, {"addNode": True}),
    ("CAP.C46", "sankey-node-gap", "sankey", ["options", "series", 0, "nodeGap"], 12, {}),
    ("CAP.C47", "sankey-label", "sankey", ["options", "series", 0, "label"], {"position": "inside"}, {}),
    ("CAP.C48", "funnel-sort", "funnel", ["options", "series", 0, "sort"], "ascending", {}),
    ("CAP.C49", "funnel-orient", "funnel", ["options", "series", 0, "orient"], "horizontal", {}),
    ("CAP.C50", "funnel-gap", "funnel", ["options", "series", 0, "gap"], 5, {}),
    ("CAP.C51", "grid-left", "line", ["options", "grid"], {"left": 60}, {}),
]

CHART_IDS = sorted({m[0] for m in CHART_MUTATIONS})


@pytest.mark.parametrize("cap,branch,base_kind,path,value,extra", CHART_MUTATIONS,
                         ids=[f"{m[0]}/{m[1]}" for m in CHART_MUTATIONS])
def test_chart_atomic(env, cap, branch, base_kind, path, value, extra):
    baseline = BASELINES[base_kind]()
    candidate = copy.deepcopy(baseline)
    if extra.get("reorder"):
        candidate["options"]["series"] = [candidate["options"]["series"][1], candidate["options"]["series"][0]]
    elif extra.get("addNode"):
        deep_set(candidate, path, value)
    elif extra.get("stackBoth"):
        # 堆叠是成组语义：同组系列都要声明同一 stack
        deep_set(candidate, path, value)
        deep_set(candidate, ["options", "series", 1, "stack"], value)
    else:
        deep_set(candidate, path, value)

    # G1.2（12-24 起）：交互配置（tooltip）新增/变更属复杂候选，需随候选
    # 提交 requirements 清单；纯样式/几何原子项仍走短路径。
    requirements = None
    if cap == "CAP.C16":
        requirements = [{"id": "req-tooltip",
                         "source": {"quote": "悬停显示数据"},
                         "target": {"path": "$"},
                         "expect": {"type": "interaction",
                                    "value": {"tooltip": value}},
                         "evidence": "none"}]
    outcome = run_trial(env, baseline, candidate, requirements=requirements)
    assert outcome.ok, f"{cap}/{branch} 试做失败：{[(i.stage, i.path, i.message) for i in outcome.issues]}"
    assert outcome.render.get("status") == "ok"
    after = outcome.component_after

    # 目标效果
    if extra.get("reorder"):
        names = [s["name"] for s in after["options"]["series"]]
        assert names == ["湿度", "温度"], names
        assert [s["data"] for s in after["options"]["series"]] == [[90, 91, 92], [3, 0, 7]], "排序后数据随系列"
        colors = [s["lineStyle"]["color"] for s in after["options"]["series"]]
        assert colors == ["#4272ff", "#7c3aed"], "颜色/名称/数据仍对应"
    elif extra.get("addNode"):
        ser = after["options"]["series"][0]
        assert any(l["target"] == "光伏" for l in ser["links"]), "新增流"
        assert any(l["source"] == "电网" and l["target"] == "冷机" and l["value"] == 30 for l in ser["links"]), "旧流完整"
        assert any(n["name"] == "光伏" for n in ser["data"]), "新节点已声明"
    elif extra.get("stackBoth"):
        assert after["options"]["series"][0]["stack"] == "总量", "第一系列入堆叠组"
        assert after["options"]["series"][1]["stack"] == "总量", "第二系列同组（堆叠生效的前提）"
        assert after["options"]["series"][0]["data"] == [3, 0, 7], "单项值保留"
    else:
        node = after
        for key in path[:-1]:
            node = node[key]
        assert node[path[-1]] == value, f"{cap}/{branch} 目标字段未生效：{path}"

    # 公共隔离：数据/兄弟系列/外层
    if base_kind in {"line", "bar"}:
        series = after["options"]["series"]
        if extra.get("reorder"):
            assert [s["data"] for s in series] == [[90, 91, 92], [3, 0, 7]], "排序后数据随系列"
            assert [s["name"] for s in series] == ["湿度", "温度"], "系列名随系列"
        else:
            assert [s["data"] for s in series] == [[3, 0, 7], [90, 91, 92]], "全数据不变"
            assert [s["name"] for s in series] == ["温度", "湿度"], "系列名不变"
    if base_kind == "line" and path[-1] not in {"data"}:
        s1 = after["options"]["series"][1]
        if extra.get("secondUnchanged"):
            assert s1["lineStyle"]["color"] == "#4272ff", "第二系列保持"
    if base_kind == "pie" and cap == "CAP.C35":
        assert after["options"]["series"][0]["data"][2] == {"name": "零", "value": 0}, "0值份额保留"
    assert after["id"] == TARGET and after["layout"] == baseline["layout"], "外层身份/layout不变"
    # 正式状态：试做不落库
    assert int(env.store.get_report(env.report_id)["current_version"]) == 1


def bar_horizontal_base() -> dict:
    """横向条形：纵轴分类、横轴数值（标签与数据按位配对）。"""
    return {"id": TARGET, "title": "机房对比", "type": "bar-horizontal",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"xAxis": {"type": "value", "name": "kWh"},
                        "yAxis": {"type": "category", "data": ["机房A", "机房B", "机房C"]},
                        "series": [{"type": "bar", "name": "耗电", "data": [120, 95, 60]}]}}


def test_chart_c04_horizontal_bar_axis_pairing(env):
    """CAP.C04：横向条形的轴与数据配对——改类目标签后按位配对保持、数值不动。"""
    baseline = bar_horizontal_base()
    candidate = copy.deepcopy(baseline)
    candidate["options"]["yAxis"]["data"] = ["机房A改", "机房B", "机房C改"]
    outcome = run_trial(env, baseline, candidate)
    assert outcome.ok, f"C04 试做失败：{[(i.stage, i.path, i.message) for i in outcome.issues]}"
    assert outcome.render.get("status") == "ok"
    after = outcome.component_after
    # 轴配对：纵轴类目与系列值按位对应（标签变、位次与数值不乱）
    assert after["type"] == "bar-horizontal"
    assert after["options"]["yAxis"]["type"] == "category", "分类轴在纵轴"
    assert after["options"]["xAxis"]["type"] == "value", "数值轴在横轴"
    assert after["options"]["yAxis"]["data"] == ["机房A改", "机房B", "机房C改"], "类目标签更新"
    assert after["options"]["series"][0]["data"] == [120, 95, 60], "数值按位配对不变"
    assert after["options"]["series"][0]["name"] == "耗电", "系列名不动"
    # 负例：类目与数值长度不一致的候选被渲染/校验链拒绝或原样保留（不静默错位）
    bad = copy.deepcopy(baseline)
    bad["options"]["yAxis"]["data"] = ["机房A", "机房B", "机房C", "机房D"]
    outcome_bad = run_trial(env, baseline, bad)
    if outcome_bad.ok:
        after_bad = outcome_bad.component_after
        assert len(after_bad["options"]["series"][0]["data"]) == 3, "数值不被拉长错位"
    assert int(env.store.get_report(env.report_id)["current_version"]) == 1


def test_chart_c01_gauge_atomic(env):
    """CAP.C01：仪表盘范围/数值/指针/进度原子分支（结构链，显示效果见真实渲染）。"""
    baseline = gauge_base()
    candidate = copy.deepcopy(baseline)
    candidate["options"]["series"][0]["min"] = 0
    candidate["options"]["series"][0]["max"] = 150
    candidate["options"]["series"][0]["data"] = [{"value": 96, "name": "负荷"}]
    candidate["options"]["series"][0]["progress"]["width"] = 12
    outcome = run_trial(env, baseline, candidate)
    assert outcome.ok, f"C01 试做失败：{[(i.stage, i.path, i.message) for i in outcome.issues]}"
    assert outcome.render.get("status") == "ok"
    ser = outcome.component_after["options"]["series"][0]
    assert ser["min"] == 0 and ser["max"] == 150, "量程生效"
    assert ser["data"] == [{"value": 96, "name": "负荷"}], "当前值生效"
    assert ser["pointer"]["show"] is True and ser["progress"]["width"] == 12, "指针/进度保持"


def test_chart_invalid_params_rejected(env):
    """边界/错误参数以实际契约为准：负线宽由渲染器/前端校验处理，契约透传 ECharts 参数；
    未知字段/伪造ID必须拒绝。"""
    baseline = line_base()
    svc = TrialService(env.store, report_id=env.report_id, session_id="s-l1-chart",
                       request_id="req-l1-chart-invalid", target_id=TARGET, base_version=1,
                       user="tester", baseline_template={"title": "L1图表", "sections": [baseline]},
                       renderer=AlwaysOkRenderer())
    candidate = copy.deepcopy(baseline)
    candidate["grid"] = {"preset": "4x3"}   # 整表属性不可携带
    outcome = asyncio.run(svc.execute(candidate))
    assert not outcome.ok and outcome.code == "CANDIDATE_INVALID"

    forged = copy.deepcopy(baseline)
    forged["id"] = "comp-other"
    outcome2 = asyncio.run(svc.execute(forged))
    assert not outcome2.ok
    assert "不一致" in " ".join(i.message for i in outcome2.issues) and "comp-other" in " ".join(i.message for i in outcome2.issues)


def test_chart_c31_add_series_with_data(env):
    """CAP.C31：加第二条湿度系列（options 层，数据独立）。"""
    baseline = line_base()
    candidate = copy.deepcopy(baseline)
    candidate["options"]["series"].append({"type": "line", "name": "湿度", "data": [40, 41, 42]})
    outcome = run_trial(env, baseline, candidate)
    assert outcome.ok
    series = outcome.component_after["options"]["series"]
    assert len(series) == 3
    assert series[0]["data"] == [3, 0, 7], "原温度不变"
    assert series[2]["data"] == [40, 41, 42], "新系列数据"


def test_chart_c32_remove_series_keeps_slot(env):
    """CAP.C32：去掉第二条展示系列，槽位/绑定不丢。"""
    baseline = line_base()
    baseline["dataSlots"] = [{"id": "humSlot", "label": "湿度槽", "shape": "line", "valueType": "rows",
                              "required": False, "format": "number", "precision": 1, "unit": "%"}]
    baseline["slotReferences"] = [{"path": [], "slot": "chart", "slotId": "humSlot", "targetType": "line"}]
    candidate = copy.deepcopy(baseline)
    candidate["options"]["series"] = [candidate["options"]["series"][0]]
    outcome = run_trial(env, baseline, candidate)
    assert outcome.ok
    after = outcome.component_after
    assert len(after["options"]["series"]) == 1, "只删目标展示系列"
    assert [s["id"] for s in after.get("dataSlots") or []] == ["humSlot"], "依赖槽不丢"


def test_chart_c02_area_toggle(env):
    """CAP.C02 面积开关（与C27独立断言：关闭态→开启）。"""
    baseline = line_base()
    baseline["options"]["series"][0]["areaStyle"] = {"opacity": 0}
    candidate = copy.deepcopy(baseline)
    candidate["options"]["series"][0]["areaStyle"] = {"opacity": 0.3}
    outcome = run_trial(env, baseline, candidate)
    assert outcome.ok
    assert outcome.component_after["options"]["series"][0]["areaStyle"]["opacity"] == 0.3
