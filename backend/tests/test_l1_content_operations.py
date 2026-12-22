# -*- coding: utf-8 -*-
"""L1 内容原子操作（M/T/X/K/G 组）：固定候选 + TrialService 真实校验与物化。"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from app.services.simulated_data import apply_supply_to_component
from app.services.trial_service import TrialService
from tests.test_component_capability_gaps import AlwaysOkRenderer

TARGET = "comp-content"


def text_base() -> dict:
    return {"id": TARGET, "title": "文本", "type": "text", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "text": {"gap": 12, "overflow": "scroll", "style": {},
                     "blocks": [
                         {"id": "blk-1", "format": "plain", "content": "第一段：机房温度稳定。", "style": {"fontSize": 16}},
                         {"id": "blk-2", "format": "plain", "content": "第二段：午间负载峰值。", "style": {"fontSize": 20}},
                     ]}}


def metrics_base() -> dict:
    return {"id": TARGET, "title": "指标", "type": "metrics", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "metrics": {"columns": 2, "gap": 8,
                        "items": [
                            {"id": "mi-zero", "label": "当前耗电", "value": 0, "unit": "kWh", "format": "number", "precision": 0},
                            {"id": "mi-neg", "label": "回差", "value": -3.5, "unit": "℃", "format": "number", "precision": 1},
                            {"id": "mi-pct", "label": "负荷率", "value": 7.25, "unit": "%", "format": "number", "precision": 2},
                        ]}}


def table_base() -> dict:
    return {"id": TARGET, "title": "表格", "type": "table", "layout": {"x": 0, "y": 0, "w": 4, "h": 1},
            "table": {"columns": [
                {"id": "c1", "key": "time", "title": "时间", "type": "text"},
                {"id": "c2", "key": "power", "title": "数值", "type": "number"},
                {"id": "c3", "key": "temp", "title": "温度", "type": "number"},
                {"id": "c4", "key": "note", "title": "说明", "type": "text"},
            ], "rows": [
                {"time": "08:00", "power": 0, "temp": 21.5, "note": "零值行"},
                {"time": "09:00", "power": -12.5, "temp": None, "note": "定位行"},
                {"time": "10:00", "power": 33, "temp": 24.1, "note": "第二页行"},
            ]}}


def custom_base() -> dict:
    return {"id": TARGET, "title": "组合", "type": "custom", "layout": {"x": 0, "y": 0, "w": 4, "h": 2},
            "custom": {"grid": {"columns": 3, "rows": 1, "gap": 8}, "padding": 4, "overflow": "scroll",
                       "items": [
                           {"id": "cust-left", "title": "温度", "type": "line", "showTitle": True, "showFrame": True,
                            "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                            "options": {"xAxis": {"type": "category", "data": ["甲", "乙"]},
                                        "yAxis": {"type": "value"},
                                        "series": [{"type": "line", "name": "左", "data": [1, 2]}]}},
                           {"id": "cust-note", "title": "说明", "type": "text", "showTitle": True, "showFrame": True,
                            "layout": {"x": 1, "y": 0, "w": 2, "h": 1},
                            "text": {"gap": 8, "overflow": "scroll", "style": {},
                                     "blocks": [{"id": "n1", "format": "plain", "content": "说明一", "style": {}}]}},
                       ]}}


def run_trial(env, baseline: dict, candidate: dict):
    svc = TrialService(env.store, report_id=env.report_id, session_id="s-l1-content",
                       request_id=f"req-l1-content-{TARGET}", target_id=TARGET, base_version=1,
                       user="tester", baseline_template={"title": "L1内容", "sections": [baseline]},
                       renderer=AlwaysOkRenderer())
    return asyncio.run(svc.execute(candidate))


def common_isolation(baseline: dict, after: dict):
    assert after["id"] == TARGET and after["layout"] == baseline["layout"], "外层身份/layout不变"


# ---------------- M 指标 ----------------
def test_metric_operations_matrix(env):
    base = metrics_base()

    # M01 加指标
    cand = copy.deepcopy(base)
    cand["metrics"]["items"].append({"id": "mi-total", "label": "总耗电量", "value": 12680, "unit": "kWh",
                                     "format": "number", "precision": 0})
    out = run_trial(env, base, cand)
    assert out.ok and len(out.component_after["metrics"]["items"]) == 4
    assert out.component_after["metrics"]["items"][0]["value"] == 0, "原指标保留"

    # M02 删第二项
    cand = copy.deepcopy(base)
    cand["metrics"]["items"].pop(1)
    out = run_trial(env, base, cand)
    assert out.ok and [i["id"] for i in out.component_after["metrics"]["items"]] == ["mi-zero", "mi-pct"]

    # M03 移序
    cand = copy.deepcopy(base)
    items = cand["metrics"]["items"]
    items[1], items[0] = items[0], items[1]
    out = run_trial(env, base, cand)
    assert out.ok
    items = out.component_after["metrics"]["items"]
    assert items[0]["id"] == "mi-neg" and items[0]["value"] == -3.5 and items[0]["unit"] == "℃", "身份/值/单位随项"

    # M04 改名
    cand = copy.deepcopy(base)
    cand["metrics"]["items"][0]["label"] = "总耗电量"
    out = run_trial(env, base, cand)
    assert out.ok
    item = out.component_after["metrics"]["items"][0]
    assert item["label"] == "总耗电量" and item["value"] == 0 and item["unit"] == "kWh", "值和单位不动"

    # M05 静态值 12.5
    cand = copy.deepcopy(base)
    cand["metrics"]["items"][0]["value"] = 12.5
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["metrics"]["items"][0]["value"] == 12.5

    # M06 单位
    cand = copy.deepcopy(base)
    cand["metrics"]["items"][0]["unit"] = "kWh（更新）"
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["metrics"]["items"][0]["unit"] == "kWh（更新）"

    # M07 格式枚举
    for fmt in ("number", "percent", "text"):
        cand = copy.deepcopy(base)
        cand["metrics"]["items"][0]["format"] = fmt
        out = run_trial(env, base, cand)
        assert out.ok, f"format={fmt}"

    # M08 精度
    cand = copy.deepcopy(base)
    cand["metrics"]["items"][2]["precision"] = 2
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["metrics"]["items"][2]["precision"] == 2

    # M09 千分位
    cand = copy.deepcopy(base)
    cand["metrics"]["items"][0]["grouping"] = True
    out = run_trial(env, base, cand)
    assert out.ok

    # M10 说明
    cand = copy.deepcopy(base)
    cand["metrics"]["items"][0]["description"] = "离线样例"
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["metrics"]["items"][0]["description"] == "离线样例"

    common_isolation(base, out.component_after)


def test_metric_styles_and_scopes(env):
    base = metrics_base()
    # M11-M17 各作用域
    for scope, patch in (("valueStyle", {"fontSize": 24}), ("labelStyle", {"color": "#94a3b8"}),
                         ("unitStyle", {"fontSize": 11}), ("style", {"backgroundColor": "#0f172a"})):
        cand = copy.deepcopy(base)
        cand["metrics"][scope] = patch
        out = run_trial(env, base, cand)
        assert out.ok, scope
        assert out.component_after["metrics"][scope] == patch, f"{scope} 全局生效"
    # M18 仅第二项覆盖
    cand = copy.deepcopy(base)
    cand["metrics"]["items"][1]["valueStyle"] = {"color": "#f59e0b"}
    out = run_trial(env, base, cand)
    assert out.ok
    items = out.component_after["metrics"]["items"]
    assert items[1]["valueStyle"] == {"color": "#f59e0b"}, "单项覆盖"
    assert items[0].get("valueStyle") in (None, {}), "其他项继承（无覆盖）"
    # M13/M14 列数与间距
    cand = copy.deepcopy(base)
    cand["metrics"]["columns"] = 3
    cand["metrics"]["gap"] = 12
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["metrics"]["columns"] == 3 and out.component_after["metrics"]["gap"] == 12
    # M19/M20 前后缀
    cand = copy.deepcopy(base)
    cand["metrics"]["items"][0]["prefix"] = "约"
    cand["metrics"]["items"][0]["suffix"] = "（样例）"
    out = run_trial(env, base, cand)
    assert out.ok
    item = out.component_after["metrics"]["items"][0]
    assert item["prefix"] == "约" and item["suffix"] == "（样例）"
    common_isolation(base, out.component_after)


def test_metric_zero_null_and_dynamic_protection(env):
    """M21/M05 保护面：0 不是缺值；物化用绑定/供数链而非静态示例。"""
    base = metrics_base()
    # 0 与 null 在物化层的区分（slots→文本由 X 组覆盖；指标卡由前端 formatReportValue 覆盖）
    cand = copy.deepcopy(base)
    cand["metrics"]["items"][0]["value"] = None   # null 值合法（前端 emptyText 分支）
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["metrics"]["items"][0]["value"] is None
    # 绑定存在时改静态值→绑定对账拒绝（BINDING_WRITE_FORBIDDEN 语义属于 S/B 组节点，此处核对动态保护）
    bound = copy.deepcopy(base)
    bound["dataBindings"] = {"version": 2, "inputs": [], "targets": []}
    cand2 = copy.deepcopy(bound)
    cand2["dataBindings"]["targets"] = [{"path": [], "slot": "data:boundX", "slotId": "boundX"}]
    out2 = run_trial(env, bound, cand2)
    assert not out2.ok, "伪造新增绑定目标（指向不存在槽）必须拒绝"


# ---------------- T 表格 ----------------
def test_table_operations_matrix(env):
    base = table_base()

    # T01 加列（唯一 id/key、行值对齐由行对象携带）
    cand = copy.deepcopy(base)
    cand["table"]["columns"].append({"id": "c5", "key": "humidity", "title": "湿度", "type": "number"})
    for row in cand["table"]["rows"]:
        row["humidity"] = 40
    out = run_trial(env, base, cand)
    assert out.ok and len(out.component_after["table"]["columns"]) == 5

    # T02 删列
    cand = copy.deepcopy(base)
    cand["table"]["columns"] = [c for c in cand["table"]["columns"] if c["key"] != "note"]
    out = run_trial(env, base, cand)
    assert out.ok and [c["key"] for c in out.component_after["table"]["columns"]] == ["time", "power", "temp"]
    assert out.component_after["table"]["rows"][0]["note"] == "零值行", "行值完整"

    # T03 移列
    cand = copy.deepcopy(base)
    cols = cand["table"]["columns"]
    idx = next(i for i, c in enumerate(cols) if c["key"] == "power")
    cols.insert(0, cols.pop(idx))
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["table"]["columns"][0]["key"] == "power"
    assert out.component_after["table"]["rows"][0]["power"] == 0, "行值配对"

    # T04 表头改名
    cand = copy.deepcopy(base)
    cand["table"]["columns"][1]["title"] = "用电量"
    out = run_trial(env, base, cand)
    assert out.ok
    col = out.component_after["table"]["columns"][1]
    assert col["title"] == "用电量" and col["key"] == "power"

    # T06 列宽
    cand = copy.deepcopy(base)
    cand["table"]["columns"][0]["width"] = 120
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["table"]["columns"][0]["width"] == 120

    # T07/T08/T11 格式/精度/千分位（枚举+边界）
    cand = copy.deepcopy(base)
    for col in cand["table"]["columns"]:
        if col["type"] == "number":
            col["format"] = "number"
            col["precision"] = 1
            col["grouping"] = True
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["table"]["columns"][1]["precision"] == 1

    # T09 对齐
    cand = copy.deepcopy(base)
    for align in ("left", "center", "right"):
        cand["table"]["columns"][1]["align"] = align
        out = run_trial(env, base, cand)
        assert out.ok
    assert out.component_after["table"]["columns"][1]["align"] == "right"

    # T10 隐藏列
    cand = copy.deepcopy(base)
    cand["table"]["columns"][3]["visible"] = False
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["table"]["columns"][3]["visible"] is False

    # T12/T13/T14 行操作
    cand = copy.deepcopy(base)
    cand["table"]["rows"].append({"time": "12:00", "power": 12, "temp": 24, "note": "新增行"})
    out = run_trial(env, base, cand)
    assert out.ok and len(out.component_after["table"]["rows"]) == 4

    cand = copy.deepcopy(base)
    cand["table"]["rows"] = [r for r in cand["table"]["rows"] if r["time"] != "09:00"]
    out = run_trial(env, base, cand)
    assert out.ok and len(out.component_after["table"]["rows"]) == 2, "删除指定可辨行"

    cand = copy.deepcopy(base)
    cand["table"]["rows"][1]["power"] = 0
    out = run_trial(env, base, cand)
    assert out.ok
    assert out.component_after["table"]["rows"][1]["power"] == 0
    assert out.component_after["table"]["rows"][0]["power"] == 0  # 原有0行不变
    assert out.component_after["table"]["rows"][1]["time"] == "09:00", "只改目标单元格"

    # T16–T20 开关
    cand = copy.deepcopy(base)
    cand["table"]["density"] = "compact"
    cand["table"]["showHeader"] = False
    cand["table"]["showRowNumber"] = True
    cand["table"]["striped"] = True
    cand["table"]["bordered"] = True
    out = run_trial(env, base, cand)
    assert out.ok
    t = out.component_after["table"]
    assert t["showHeader"] is False and t["showRowNumber"] is True and t["striped"] is True and t["bordered"] is True

    # T21–T23 样式作用域
    cand = copy.deepcopy(base)
    cand["table"]["headerStyle"] = {"fontWeight": "bold"}
    cand["table"]["cellStyle"] = {"fontSize": 14}
    cand["table"]["columns"][1]["headerStyle"] = {"color": "#f59e0b"}
    out = run_trial(env, base, cand)
    assert out.ok
    t = out.component_after["table"]
    assert t["headerStyle"] == {"fontWeight": "bold"} and t["cellStyle"] == {"fontSize": 14}
    assert t["columns"][1]["headerStyle"] == {"color": "#f59e0b"}
    assert t["columns"][0].get("headerStyle") in (None, {}), "其他列继承"

    # T24 前后缀
    cand = copy.deepcopy(base)
    cand["table"]["columns"][1]["prefix"] = "≈"
    cand["table"]["columns"][1]["suffix"] = "kWh"
    out = run_trial(env, base, cand)
    assert out.ok
    col = out.component_after["table"]["columns"][1]
    assert col["prefix"] == "≈" and col["suffix"] == "kWh"

    common_isolation(base, out.component_after)


def test_table_t25_empty_and_zero(env):
    base = table_base()
    cand = copy.deepcopy(base)
    cand["table"]["rows"] = []
    cand["table"]["emptyText"] = "暂无数据"
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["table"]["emptyText"] == "暂无数据"
    # 0 保留：物化后行内 0 不变（前端 formatReportValue(0)='0.0' 由前端节点核对）
    base2 = copy.deepcopy(base)
    materialized = apply_supply_to_component(base2, {})
    assert materialized["table"]["rows"][0]["power"] == 0, "0 不是缺值"


# ---------------- X 文本 ----------------
def test_text_operations_matrix(env):
    base = text_base()

    # X01 加块
    cand = copy.deepcopy(base)
    cand["text"]["blocks"].append({"id": "blk-3", "format": "plain", "content": "巡检完成", "style": {}})
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["text"]["blocks"][-1]["content"] == "巡检完成"
    assert out.component_after["text"]["blocks"][0] == base["text"]["blocks"][0], "旧段不动"

    # X02 删块
    cand = copy.deepcopy(base)
    cand["text"]["blocks"].pop(1)
    out = run_trial(env, base, cand)
    assert out.ok and [b["id"] for b in out.component_after["text"]["blocks"]] == ["blk-1"]

    # X03 移块
    cand = copy.deepcopy(base)
    cand["text"]["blocks"].reverse()
    out = run_trial(env, base, cand)
    assert out.ok
    blocks = out.component_after["text"]["blocks"]
    assert blocks[0]["id"] == "blk-2" and blocks[0]["style"] == {"fontSize": 20}, "内容/样式随块移动"

    # X04 改第一段
    cand = copy.deepcopy(base)
    cand["text"]["blocks"][0]["content"] = "当班巡检完成"
    out = run_trial(env, base, cand)
    assert out.ok
    assert out.component_after["text"]["blocks"][1] == base["text"]["blocks"][1], "第二段逐字段不变"

    # X05 markdown
    cand = copy.deepcopy(base)
    cand["text"]["blocks"][0]["format"] = "markdown"
    cand["text"]["blocks"][0]["content"] = "**加粗** 与 - 列表"
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["text"]["blocks"][0]["format"] == "markdown"

    # X06 字号 16→18
    cand = copy.deepcopy(base)
    cand["text"]["blocks"][0]["style"]["fontSize"] = 18
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["text"]["blocks"][0]["style"]["fontSize"] == 18
    assert out.component_after["text"]["blocks"][1]["style"]["fontSize"] == 20, "第二段不动"

    # X07 颜色
    cand = copy.deepcopy(base)
    cand["text"]["blocks"][0]["style"]["color"] = "#2563eb"
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["text"]["blocks"][0]["style"]["color"] == "#2563eb"

    # X08 对齐四枚举
    for align in ("left", "center", "right", "justify"):
        cand = copy.deepcopy(base)
        cand["text"]["blocks"][0]["style"]["textAlign"] = align
        out = run_trial(env, base, cand)
        assert out.ok, f"textAlign={align}"

    # X09 加粗/恢复
    cand = copy.deepcopy(base)
    cand["text"]["blocks"][0]["style"]["fontWeight"] = "bold"
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["text"]["blocks"][0]["style"]["fontWeight"] == "bold"
    cand = copy.deepcopy(out.component_after)
    cand["text"]["blocks"][0]["style"]["fontWeight"] = "normal"
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["text"]["blocks"][0]["style"]["fontWeight"] == "normal"

    # X10 gap
    cand = copy.deepcopy(base)
    cand["text"]["gap"] = 16
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["text"]["gap"] == 16

    # X12/X13/X14
    cand = copy.deepcopy(base)
    cand["text"]["blocks"][0]["style"]["lineHeight"] = 1.8
    cand["text"]["blocks"][0]["style"]["padding"] = 8
    cand["text"]["blocks"][0]["style"]["fontStyle"] = "italic"
    out = run_trial(env, base, cand)
    assert out.ok
    style = out.component_after["text"]["blocks"][0]["style"]
    assert style["lineHeight"] == 1.8 and style["padding"] == 8 and style["fontStyle"] == "italic"

    # X15 整体背景（合法键）
    cand = copy.deepcopy(base)
    cand["text"]["style"]["backgroundColor"] = "#e5e7eb"
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["text"]["style"]["backgroundColor"] == "#e5e7eb"
    # 非法键 text.background 拒绝（P01 节点复用）
    bad = copy.deepcopy(base)
    bad["text"]["background"] = "#e5e7eb"
    bad_out = run_trial(env, base, bad)
    assert not bad_out.ok, "text.background 无效键不得交付"

    # X16 全局继承+块覆盖
    cand = copy.deepcopy(base)
    cand["text"]["style"]["color"] = "#6b7280"
    cand["text"]["blocks"][0]["style"]["color"] = "#2563eb"
    out = run_trial(env, base, cand)
    assert out.ok
    t = out.component_after["text"]
    assert t["style"]["color"] == "#6b7280" and t["blocks"][0]["style"]["color"] == "#2563eb"
    assert t["blocks"][1].get("style", {}).get("color") in (None, {}), "第二段继承全局"

    # X11 溢出枚举
    for ov in ("scroll", "clip"):
        cand = copy.deepcopy(base)
        cand["text"]["overflow"] = ov
        out = run_trial(env, base, cand)
        assert out.ok, ov

    common_isolation(base, out.component_after)


# ---------------- K/G ----------------
def test_custom_and_general_operations(env):
    base = custom_base()

    # K02 加子项
    cand = copy.deepcopy(base)
    cand["custom"]["grid"] = {"columns": 3, "rows": 2, "gap": 8}
    cand["custom"]["items"].append({"id": "cust-new", "title": "新折线", "type": "line", "showTitle": True,
                                    "layout": {"x": 0, "y": 1, "w": 1, "h": 1},
                                    "options": {"series": [{"type": "line", "data": [5]}]}})
    out = run_trial(env, base, cand)
    assert out.ok and len(out.component_after["custom"]["items"]) == 3
    assert out.component_after["custom"]["items"][0] == base["custom"]["items"][0], "原项不动"

    # K03 删无绑定子项（共享槽保护由 S 组节点覆盖）
    cand = copy.deepcopy(base)
    cand["custom"]["items"] = [i for i in cand["custom"]["items"] if i["id"] != "cust-note"]
    out = run_trial(env, base, cand)
    assert out.ok and [i["id"] for i in out.component_after["custom"]["items"]] == ["cust-left"]

    # K05 子项改标题（同名兄弟不动）
    cand = copy.deepcopy(base)
    cand["custom"]["items"][0]["title"] = "左温度"
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["custom"]["items"][0]["title"] == "左温度"
    assert out.component_after["custom"]["items"][1]["title"] == "说明"

    # K06/K07 显隐
    cand = copy.deepcopy(base)
    cand["custom"]["items"][0]["showTitle"] = False
    cand["custom"]["items"][0]["showFrame"] = False
    out = run_trial(env, base, cand)
    assert out.ok
    item = out.component_after["custom"]["items"][0]
    assert item["showTitle"] is False and item["showFrame"] is False

    # K08 交换位置（内容随项）
    cand = copy.deepcopy(base)
    items = cand["custom"]["items"]
    items[0]["layout"], items[1]["layout"] = items[1]["layout"], items[0]["layout"]
    items[0], items[1] = items[1], items[0]
    out = run_trial(env, base, cand)
    assert out.ok
    after = out.component_after["custom"]["items"]
    assert after[0]["id"] == "cust-note" and after[0]["layout"] == {"x": 0, "y": 0, "w": 1, "h": 1}, \
        "交换后说明项占左位（左位是1x1）"
    assert after[1]["id"] == "cust-left" and after[1]["layout"] == {"x": 1, "y": 0, "w": 2, "h": 1}
    assert after[0]["text"]["blocks"][0]["content"] == "说明一", "内容随项"

    # K09/K10/K11/K12 内部网格/尺寸/间距/内边距
    cand = copy.deepcopy(base)
    cand["custom"]["grid"] = {"columns": 4, "rows": 1, "gap": 12}
    cand["custom"]["padding"] = 12
    cand["custom"]["items"][0]["layout"] = {"x": 0, "y": 0, "w": 2, "h": 1}
    cand["custom"]["items"][1]["layout"] = {"x": 2, "y": 0, "w": 2, "h": 1}
    out = run_trial(env, base, cand)
    assert out.ok, "左图宽度增列+兄弟右移（无重叠）"
    assert out.component_after["custom"]["grid"]["gap"] == 12

    # K13 溢出
    cand = copy.deepcopy(base)
    cand["custom"]["overflow"] = "clip"
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["custom"]["overflow"] == "clip"

    # K14 嵌套三层
    cand = copy.deepcopy(base)
    cand["custom"]["grid"] = {"columns": 3, "rows": 2, "gap": 8}
    cand["custom"]["items"].append({
        "id": "nest-outer", "title": "嵌套", "type": "custom", "showTitle": True,
        "layout": {"x": 0, "y": 1, "w": 3, "h": 1},
        "custom": {"grid": {"columns": 1, "rows": 1, "gap": 4}, "items": [
            {"id": "nest-inner", "title": "内层", "type": "text", "showTitle": True,
             "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
             "text": {"blocks": [{"id": "d3", "format": "plain", "content": "内层文本", "style": {}}]}}]}})
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["custom"]["items"][-1]["type"] == "custom"

    # G01 标题
    cand = copy.deepcopy(base)
    cand["title"] = "昨日温度"
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["title"] == "昨日温度"

    # G02/G03 显隐（组件级）
    cand = copy.deepcopy(base)
    cand["showTitle"] = False
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["showTitle"] is False
    cand = copy.deepcopy(base)
    cand["showFrame"] = False
    out = run_trial(env, base, cand)
    assert out.ok and out.component_after["showFrame"] is False

    for out_check in ():
        pass
    common_isolation(base, out.component_after)


def test_k14_nested_inner_text_edit(env):
    """K14（再验收 F10）：custom→custom 嵌套中仅改指定内层文本——同名不同 ID 对照。

    两个内层容器同名（嵌套层）不同 ID（inner-a/inner-b），各自含文本块；候选只改
    inner-b 的文本，inner-a 文本、双方仪表与外层结构全部不动。
    """
    def inner(item_id: str, text: str, value: int) -> dict:
        return {"id": item_id, "title": "嵌套层", "type": "custom",
                "layout": {"x": (0 if item_id.endswith("a") else 1), "y": 0, "w": 1, "h": 1},
                "custom": {"grid": {"columns": 1, "rows": 2, "gap": 6}, "padding": 6,
                           "overflow": "clip", "items": [
                               {"id": f"leaf-text-{item_id}", "title": "嵌套层", "type": "text",
                                "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                                "text": {"gap": 6, "overflow": "clip", "style": {},
                                         "blocks": [{"id": f"tb-{item_id}", "format": "plain",
                                                     "content": text, "style": {}}]}},
                               {"id": f"leaf-gauge-{item_id}", "title": "嵌套层", "type": "gauge",
                                "layout": {"x": 0, "y": 1, "w": 1, "h": 1},
                                "options": {"series": [{"type": "gauge", "min": 0, "max": 100,
                                                        "data": [{"value": value, "name": item_id}]}]}}]}}

    base = {"id": TARGET, "title": "外层容器", "type": "custom",
            "layout": {"x": 0, "y": 0, "w": 4, "h": 2},
            "custom": {"grid": {"columns": 2, "rows": 1, "gap": 8}, "padding": 8,
                       "overflow": "clip", "items": [inner("inner-a", "原文A", 31),
                                                     inner("inner-b", "原文B", 77)]}}
    cand = copy.deepcopy(base)
    cand["custom"]["items"][1]["custom"]["items"][0]["text"]["blocks"][0]["content"] = "改后B"
    out = run_trial(env, base, cand)
    assert out.ok, f"嵌套内层文本试做失败：{[(i.stage, i.path, i.message) for i in out.issues]}"
    assert out.render.get("status") == "ok"
    after = out.component_after
    inner_a = after["custom"]["items"][0]
    inner_b = after["custom"]["items"][1]
    assert inner_a["custom"]["items"][0]["text"]["blocks"][0]["content"] == "原文A", "同名内层A文本不动"
    assert inner_b["custom"]["items"][0]["text"]["blocks"][0]["content"] == "改后B", "指定内层B文本已改"
    assert inner_a["custom"]["items"][1]["options"]["series"][0]["data"] == [{"value": 31, "name": "inner-a"}], "A仪表不动"
    assert inner_b["custom"]["items"][1]["options"]["series"][0]["data"] == [{"value": 77, "name": "inner-b"}], "B仪表不动"
    assert after["custom"]["grid"] == base["custom"]["grid"], "外层结构不动"


# ---------------------------------------------------------------------------
# 20261222 任务书 §3.2 M01：动态新增"总功率"指标——定义、带数载荷与动态跟随
# ---------------------------------------------------------------------------

def run_trial_supply(env, baseline: dict, candidate: dict, supply=None):
    svc = TrialService(env.store, report_id=env.report_id, session_id="s-l1-content-supply",
                       request_id=f"req-l1-content-supply-{TARGET}", target_id=TARGET, base_version=1,
                       user="tester", baseline_template={"title": "L1内容", "sections": [baseline]},
                       renderer=AlwaysOkRenderer())
    return asyncio.run(svc.execute(candidate, supply))


def m01_power_candidate(base: dict, *, label="总功率", unit="kW", with_ref=True,
                        slot_id="power", value=None):
    cand = copy.deepcopy(base)
    cand["metrics"]["items"].append({"id": "mi-power", "label": label, "value": value,
                                     "unit": unit, "format": "number", "precision": 1})
    cand["dataSlots"] = [{"id": slot_id, "label": "总功率", "description": "", "shape": "metric",
                          "valueType": "number", "required": False, "format": "number",
                          "precision": 1, "unit": unit, "persisted": True}]
    if with_ref:
        cand["slotReferences"] = [{"path": [], "slot": "metric:mi-power", "slotId": slot_id,
                                   "targetType": "metric"}]
    return cand


def _assert_m01_dynamic(outcome, *, base_items):
    """M01 动态新增完整判据：仅多一个稳定 ID、原名/kW、合法槽与引用、带数载荷
    取自该槽模拟结果；原三项逐 ID/顺序/值/单位/格式保留。"""
    comp = outcome.component_after
    items = comp.get("metrics", {}).get("items") or []
    assert [i["id"] for i in items] == ["mi-zero", "mi-neg", "mi-pct", "mi-power"], \
        f"仅新增一个稳定 ID 且原顺序保留：{[i['id'] for i in items]}"
    assert items[:3] == base_items, "原三项逐字段保留（含 0/负数/百分比与样式）"
    power_item = items[3]
    assert power_item["label"] == "总功率" and power_item["unit"] == "kW", "新项名称与单位"
    slots = {s.get("id"): s for s in comp.get("dataSlots") or []}
    assert "power" in slots and slots["power"].get("unit") == "kW" \
        and slots["power"].get("shape") == "metric", "合法数值槽（metric/kW）"
    refs = comp.get("slotReferences") or []
    assert any(r.get("slot") == "metric:mi-power" and r.get("slotId") == "power"
               and r.get("targetType") == "metric" for r in refs), "引用接到本项与该槽"
    res = (outcome.supply or {}).get("results", {}).get("power") or {}
    assert res.get("simulated") is True and res.get("value") is not None, "供数为模拟且值非空"
    assert isinstance(res.get("window"), dict) and res["window"].get("start"), "供数窗口固定"
    payload = outcome.preview_payload or {}
    section = next((s for s in payload.get("sections") or [] if s.get("id") == TARGET), None)
    assert section is not None, "带数载荷含目标组件"
    p_items = (section.get("metrics") or {}).get("items") or []
    p_power = next((i for i in p_items if i.get("id") == "mi-power"), None)
    assert p_power is not None and p_power.get("value") == res.get("value"), \
        f"预览载荷值来自该槽模拟结果（{p_power and p_power.get('value')} vs {res.get('value')}）"
    assert p_power.get("unit") == "kW", "载荷单位 kW"
    assert outcome.before["metrics"]["items"] == base_items, "基线三项未被预览污染"


def test_m01_metric_with_supply(env):
    """M01（20261222 任务书 §3.2）：在 0/负数/百分比三项基线上新增动态"总功率"。
    分别省略可选供数与传合法参数；确认前零写入；固定值伪装动态被供数基准
    切换揭穿；七个反例经同一比较函数必败。"""
    base = metrics_base()
    base_items = copy.deepcopy(base["metrics"]["items"])
    rev_before = env.store.conn.execute("SELECT COUNT(*) FROM proposal_revisions").fetchone()[0]
    sup_before = env.store.conn.execute("SELECT COUNT(*) FROM supply_records").fetchone()[0]

    # ① 省略可选供数：默认模拟值可用
    out_omit = run_trial_supply(env, base, m01_power_candidate(base))
    assert out_omit.ok, [(i.path, i.message) for i in out_omit.issues]
    _assert_m01_dynamic(out_omit, base_items=base_items)
    # ② 合法参数 {"power":{"base":120}}：真实带数载荷；不同基准值跟随（非固定值伪装）
    out120 = run_trial_supply(env, base, m01_power_candidate(base),
                              {"paramsBySlot": {"power": {"base": 120}}})
    assert out120.ok, [(i.path, i.message) for i in out120.issues]
    _assert_m01_dynamic(out120, base_items=base_items)
    out42 = run_trial_supply(env, base, m01_power_candidate(base),
                             {"paramsBySlot": {"power": {"base": 42}}})
    assert out42.ok, [(i.path, i.message) for i in out42.issues]
    _assert_m01_dynamic(out42, base_items=base_items)
    v120 = (out120.supply or {}).get("results", {}).get("power", {}).get("value")
    v42 = (out42.supply or {}).get("results", {}).get("power", {}).get("value")
    assert v120 != v42, "切换供数基准后数值跟随（固定值伪装动态会被揭穿）"
    # ③ 确认前不改正式版本：试做不产生修订/供数写入
    rev_after = env.store.conn.execute("SELECT COUNT(*) FROM proposal_revisions").fetchone()[0]
    sup_after = env.store.conn.execute("SELECT COUNT(*) FROM supply_records").fetchone()[0]
    assert (rev_after, sup_after) == (rev_before, sup_before), "确认前零写入"

    # ---- 反例（同一比较函数必败）：对正确结果深拷贝后只破坏一个条件 ----
    import copy as _copy

    def _expect_fail(tamper, why):
        bad = _copy.deepcopy(out120)
        tamper(bad)
        try:
            _assert_m01_dynamic(bad, base_items=base_items)
        except AssertionError:
            return
        raise AssertionError(f"反例未被同一判据发现：{why}")

    def _find(items, iid):
        return next(i for i in items if i.get("id") == iid)

    _expect_fail(lambda o: _find(o.component_after["metrics"]["items"], "mi-power").update(
        {"label": "总耗电量"}), "加错名称")
    _expect_fail(lambda o: _find(o.component_after["metrics"]["items"], "mi-power").update(
        {"unit": "kWh"}), "单位 kWh")
    _expect_fail(lambda o: o.component_after.update({"slotReferences": []}), "漏引用（载荷无从取值）")
    _expect_fail(lambda o: [r.update({"slotId": "ghost"}) for r in o.component_after["slotReferences"]],
                 "接到别的槽")
    _expect_fail(lambda o: (o.supply["results"]["power"].update({"value": None}),
                            _find((next(s for s in o.preview_payload["sections"]
                                        if s.get("id") == TARGET)["metrics"]["items"]),
                                   "mi-power").update({"value": None})), "空值")
    _expect_fail(lambda o: _find(o.component_after["metrics"]["items"], "mi-neg").update(
        {"id": "mi-power", "label": "总功率", "unit": "kW"}), "覆盖第二项（原项丢失）")
    _expect_fail(lambda o: _find(o.component_after["metrics"]["items"], "mi-neg").update(
        {"id": "mi-power"}), "重复 ID")

    # ---- 产品侧拒绝：引用指向不存在的槽位 ----
    bad_ref = m01_power_candidate(base)
    bad_ref["slotReferences"][0]["slotId"] = "ghost"
    out_bad = run_trial_supply(env, base, bad_ref)
    assert not out_bad.ok, "引用接到不存在槽位应被产品拒绝"
    assert out_bad.code in {"CANDIDATE_INVALID", "SUPPLY_INVALID"}, out_bad.code


# ---------------------------------------------------------------------------
# 20261222 任务书 §3.2：X01/X03/M03/K02 身份与内容配对——全旧项深保留判据，
# 反例（追加变覆盖 / 移动只换 ID / 兄弟项丢失）经同一比较函数必败。
# ---------------------------------------------------------------------------

def _expect_fail(fn, why):
    try:
        fn()
    except AssertionError:
        return
    raise AssertionError(f"反例未被同一判据发现：{why}")


def _assert_old_items_deep(after_items, base_items, *, label):
    """全部旧项按 ID 深保留（身份↔内容配对），新项只允许追加在尾部。"""
    n = len(base_items)
    assert len(after_items) == n + 1, f"{label}: 仅追加一个新项"
    for old, got in zip(base_items, after_items[:n]):
        assert got == old, f"{label}: 旧项 {old.get('id')} 逐字段保留（实际 {got}）"
    assert after_items[n].get("id") not in [i.get("id") for i in base_items], \
        f"{label}: 新项为稳定新 ID"


def test_x01_x03_block_identity_counterexamples(env):
    """X01/X03：文本块追加与移动——两个旧块全部深保留、内容随块移动；
    追加变覆盖 / 移动只换 ID / 兄弟项丢失三个反例经同一判据必败。"""
    base = text_base()
    base_blocks = copy.deepcopy(base["text"]["blocks"])

    # X01 追加：旧两块深保留
    cand = copy.deepcopy(base)
    cand["text"]["blocks"].append({"id": "blk-3", "format": "plain", "content": "巡检完成", "style": {}})
    out = run_trial(env, base, cand)
    assert out.ok, [(i.path, i.message) for i in out.issues]
    _assert_old_items_deep(out.component_after["text"]["blocks"], base_blocks, label="X01追加")

    # X03 移动：身份与内容配对（两块都完整，仅顺序改变）
    cand = copy.deepcopy(base)
    cand["text"]["blocks"].reverse()
    out = run_trial(env, base, cand)
    assert out.ok, [(i.path, i.message) for i in out.issues]
    moved = out.component_after["text"]["blocks"]
    assert [b["id"] for b in moved] == ["blk-2", "blk-1"], "顺序对调"
    assert moved[0] == base_blocks[1] and moved[1] == base_blocks[0], "内容/样式随块移动（逐字段）"

    # 反例①：追加变覆盖（新内容写进旧块、总数不变）
    covered = copy.deepcopy(out.component_after)
    covered["text"]["blocks"] = [copy.deepcopy(base_blocks[0]),
                                 {"id": "blk-2", "format": "plain", "content": "巡检完成", "style": {}}]
    _expect_fail(lambda: _assert_old_items_deep(covered["text"]["blocks"], base_blocks, label="覆盖"),
                 "追加变覆盖")
    # 反例②：移动只换 ID（内容留在原位，身份标签互换）
    swapped_id = copy.deepcopy(out.component_after)
    swapped_id["text"]["blocks"][0]["id"] = "blk-1"
    swapped_id["text"]["blocks"][1]["id"] = "blk-2"
    def _pair(after_items):
        assert [b["id"] for b in after_items] == ["blk-2", "blk-1"], "顺序对调"
        assert after_items[0] == base_blocks[1] and after_items[1] == base_blocks[0], "内容随块"
    _expect_fail(lambda: _pair(swapped_id["text"]["blocks"]), "移动只换 ID")
    # 反例③：兄弟项丢失（旧块一被删、块数靠新增补齐）
    lost = copy.deepcopy(out.component_after)
    lost["text"]["blocks"] = [copy.deepcopy(base_blocks[1]),
                              {"id": "blk-3", "format": "plain", "content": "巡检完成", "style": {}}]
    _expect_fail(lambda: _assert_old_items_deep(lost["text"]["blocks"], base_blocks, label="丢失"),
                 "兄弟项丢失")


def test_m03_reorder_identity_counterexamples(env):
    """M03：指标项移序——对调双方都逐字段随项移动；只换 ID 的伪装必败。"""
    base = metrics_base()
    base_items = copy.deepcopy(base["metrics"]["items"])
    cand = copy.deepcopy(base)
    items = cand["metrics"]["items"]
    items[1], items[0] = items[0], items[1]
    out = run_trial(env, base, cand)
    assert out.ok, [(i.path, i.message) for i in out.issues]
    after = out.component_after["metrics"]["items"]
    assert [i["id"] for i in after] == ["mi-neg", "mi-zero", "mi-pct"], "移序顺序"
    assert after[0] == base_items[1] and after[1] == base_items[0] and after[2] == base_items[2], \
        "身份/值/单位随项移动（全部三项逐字段）"

    def _assert_order(after_items):
        assert [i["id"] for i in after_items] == ["mi-neg", "mi-zero", "mi-pct"]
        assert after_items[0] == base_items[1] and after_items[1] == base_items[0]

    only_id = copy.deepcopy(after)
    only_id[0] = dict(base_items[0], id="mi-neg")   # 内容没跟身份走
    _expect_fail(lambda: _assert_order(only_id), "移动只换 ID")


def test_k02_add_child_counterexamples(env):
    """K02：卡内加子项——两个原子项逐字段保留、外层 layout 不动；
    兄弟项内容被静默改写的伪装必败。"""
    base = custom_base()
    base_children = copy.deepcopy(base["custom"]["items"])
    cand = copy.deepcopy(base)
    cand["custom"]["grid"] = {"columns": 3, "rows": 2, "gap": 8}
    cand["custom"]["items"].append({"id": "cust-new", "title": "新折线", "type": "line", "showTitle": True,
                                    "layout": {"x": 0, "y": 1, "w": 1, "h": 1},
                                    "options": {"series": [{"type": "line", "data": [5]}]}})
    out = run_trial(env, base, cand)
    assert out.ok, [(i.path, i.message) for i in out.issues]
    _assert_old_items_deep(out.component_after["custom"]["items"], base_children, label="K02加子项")
    common_isolation(base, out.component_after)

    def _assert_children(children):
        _assert_old_items_deep(children, base_children, label="K02")

    silently_changed = copy.deepcopy(out.component_after)
    silently_changed["custom"]["items"][1] = dict(base_children[1], title="说明（被改）")
    _expect_fail(lambda: _assert_children(silently_changed["custom"]["items"]), "兄弟项内容被静默改写")
    dropped = copy.deepcopy(out.component_after)
    dropped["custom"]["items"] = [base_children[0], dropped["custom"]["items"][2]]
    _expect_fail(lambda: _assert_children(dropped["custom"]["items"]), "兄弟项丢失")
