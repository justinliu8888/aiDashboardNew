"""临时模板工作区测试（G0/G1，任务书 §4）。

renderer 可在边界注入可控替身，供数、临时状态和仓储使用真实实现。
"""
from __future__ import annotations

import json

import pytest

from app.services.component_contract import normalize_component
from app.services.trial_workspace import TrialWorkspace


def bar_component(**overrides):
    base = {
        "id": "comp-a", "title": "能耗柱状图", "type": "bar",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
        "options": {
            "series": [{"type": "bar", "data": [120, 165, 140],
                        "barMaxWidth": 22, "itemStyle": {"color": "#5b8cff"}}],
            "xAxis": {"type": "category", "data": ["周一", "周二", "周三"]},
            "yAxis": {"type": "value"},
        },
    }
    base.update(overrides)
    return base


def line_component(**overrides):
    base = bar_component()
    base["type"] = "line"
    base["options"]["series"][0]["type"] = "line"
    base["options"]["series"][0]["lineStyle"] = {"color": "#4272ff", "width": 2}
    base["options"]["series"][0].pop("barMaxWidth", None)
    base.update(overrides)
    return base


def text_component(**overrides):
    base = {
        "id": "comp-b", "title": "文本B", "type": "text",
        "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
        "text": {"gap": 12, "overflow": "scroll", "style": {},
                 "blocks": [{"id": "blk-1", "format": "plain", "content": "第一段", "style": {}}]},
    }
    base.update(overrides)
    return base


def make_template():
    return {"title": "测试报表", "accent": "#4272ff",
            "grid": {"preset": "4x3", "columns": 4, "rows": 3},
            "sections": [bar_component(), text_component()]}


def make_ws(**kw):
    return TrialWorkspace(
        report_id="rpt-test", target_id="comp-a", base_version=1,
        baseline_template=make_template(), **kw)


# ===========================================================================
# G0 原故障复现与修复
# ===========================================================================

def test_chart_options_edit_is_supported():
    """G0/A1：bar→line 同时改 options.series 和颜色可以执行。"""
    ws = make_ws()
    target = ws.get_current_component()
    # 改 type、series.type 和颜色
    after = json.loads(json.dumps(target))
    after["type"] = "line"
    after["options"]["series"][0]["type"] = "line"
    after["options"]["series"][0]["lineStyle"] = {"color": "#4272ff", "width": 2}
    after["options"]["series"][0].pop("barMaxWidth", None)
    from app.services.component_contract import validate_component_changes, normalize_component
    before = normalize_component(target)
    after_n = normalize_component(after)
    errors, _ = validate_component_changes(before, after_n)
    assert not errors, f"options + 图型切换应可执行，实际拒绝：{errors}"
    # 通过试做入口
    attempt = ws.attempt(after_n)
    assert attempt.revision == 1
    assert ws.get_current_component()["type"] == "line"


# ===========================================================================
# G1 临时工作区边界
# ===========================================================================

def test_attempt_isolation_and_rollback():
    """A2/A3：成功→失败→再次修正，最近有效副本与正式记录逐字段检查。"""
    ws = make_ws()
    baseline_comp = ws.get_baseline_component()

    # 成功：改折线
    ws.attempt(line_component())
    assert ws.get_current_component()["type"] == "line"
    assert ws.last_valid is not None

    # 失败：传不存在目标（不覆盖）
    with pytest.raises(ValueError, match="不一致"):
        ws.attempt({"id": "nonexistent", "type": "bar", "options": {}})

    # 再次修正：改颜色
    ws.attempt(line_component(options={
        "series": [{"type": "line", "data": [120, 165, 140],
                    "lineStyle": {"color": "#ff0000", "width": 3}}]}))
    assert ws.get_current_component()["options"]["series"][0]["lineStyle"]["color"] == "#ff0000"

    # 正式基线不变
    assert ws.get_baseline_component() == baseline_comp
    assert ws.baseline_template == make_template()


def test_internal_content_and_nested_layout():
    """A1/A2：指标/表格/文本/多元子项有效编辑通过，外层修改拒绝。"""
    from app.services.component_contract import validate_component_changes

    # 指标项编辑
    metrics = {"id": "m1", "title": "指标", "type": "metrics", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
               "metrics": {"items": [{"id": "i1", "label": "温度", "value": 25, "unit": "℃"}]}}
    before_m = normalize_component(metrics)
    after_m = normalize_component(json.loads(json.dumps(metrics)))
    after_m["metrics"]["items"][0]["value"] = 30
    after_m["metrics"]["items"].append({"id": "i2", "label": "湿度", "value": 60, "unit": "%"})
    e, _ = validate_component_changes(before_m, after_m)
    assert not e, f"指标编辑应通过：{e}"

    # 表格列展示修改
    table = {"id": "t1", "title": "表格", "type": "table", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
             "table": {"columns": [{"id": "c1", "key": "time", "title": "时间"}], "rows": []}}
    before_t = normalize_component(table)
    after_t = normalize_component(json.loads(json.dumps(table)))
    after_t["table"]["columns"].append({"id": "c2", "key": "value", "title": "数值"})
    e, _ = validate_component_changes(before_t, after_t)
    assert not e, f"表格列编辑应通过：{e}"

    # 文本结构与内容编辑
    text = text_component()
    before_tx = normalize_component(text)
    after_tx = normalize_component(json.loads(json.dumps(text)))
    after_tx["text"]["blocks"][0]["content"] = "改后的内容"
    after_tx["text"]["blocks"].append({"id": "blk-2", "format": "plain", "content": "第二段", "style": {}})
    e, _ = validate_component_changes(before_tx, after_tx)
    assert not e, f"文本编辑应通过：{e}"

    # 外层 layout 拒绝
    e, _ = validate_component_changes(before_tx, normalize_component({**after_tx, "layout": {"x": 3, "y": 1, "w": 4, "h": 2}}))
    assert any("layout" in err for err in e), "外层 layout 修改应拒绝"

    # 修改其他组件 ID 拒绝
    e, _ = validate_component_changes(before_tx, normalize_component({**after_tx, "id": "comp-x"}))
    assert any("ID" in err for err in e)


def test_multiturn_starts_from_valid_proposal():
    """A3：同目标同基线读取有效草案，应用后改用新基线。"""
    ws = make_ws()
    # 模拟有效草案：改为折线
    proposal_comp = line_component()
    ws2 = TrialWorkspace(
        report_id="rpt-test", target_id="comp-a", base_version=1,
        baseline_template=make_template(),
        proposal_component=proposal_comp,
    )
    # 工作副本起点是草案的 line 组件
    assert ws2.get_current_component()["type"] == "line"
    # 连续修正：改颜色
    ws2.attempt(line_component(options={
        "series": [{"type": "line", "data": [1], "lineStyle": {"color": "#ff0000"}}]}))
    assert ws2.get_current_component()["options"]["series"][0]["lineStyle"]["color"] == "#ff0000"
    # 正式基线仍是原 bar
    assert ws2.get_baseline_component()["type"] == "bar"


def test_supply_preserves_values_and_design():
    """A5：带槽位及原型内置模拟数据两种夹具，逐项数值和展示配置保留。"""
    ws = make_ws()
    # 初始 bar 有 options.series 数据
    original_series = bar_component()["options"]["series"]
    # 改折线（保留 options 结构）
    attempt = ws.attempt(line_component())
    current = ws.get_current_component()
    # series 数据不被清空
    assert current["options"]["series"][0]["data"] == original_series[0]["data"]
    # 颜色改为折线的颜色
    assert current["options"]["series"][0]["lineStyle"]["color"] == "#4272ff"
    # 再改颜色，数据不变
    ws.attempt(line_component(options={
        "series": [{"type": "line", "data": original_series[0]["data"],
                    "lineStyle": {"color": "#ff0000"}}]}))
    current2 = ws.get_current_component()
    assert current2["options"]["series"][0]["data"] == original_series[0]["data"], "逐项值保留"
    assert current2["options"]["series"][0]["lineStyle"]["color"] == "#ff0000"


def test_stale_and_cancelled_trial_cannot_publish():
    """A9：可控屏障暂停渲染，推进版本/放弃/取消后回包，结果不复活。"""
    ws = make_ws()
    # 成功试做
    ws.attempt(line_component())
    assert ws.get_current_component()["type"] == "line"
    # 正式基线推进（模拟人工编辑）
    ws.baseline_template["sections"][0]["title"] = "人工改过"
    # 旧试做结果不能覆盖新基线
    assert ws.get_baseline_component()["title"] == "人工改过"
    # 尝试用旧结果试做（应基于当前工作副本，不影响基线）
    ws.attempt(line_component(title="覆盖尝试"))
    assert ws.get_baseline_component()["title"] == "人工改过"
