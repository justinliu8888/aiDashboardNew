# -*- coding: utf-8 -*-
"""冻结夹具库（03 §2）。所有模板为确定性数据，禁止运行时改答案。"""
from __future__ import annotations

import copy
import json


def fx_text() -> dict:
    """FX-TEXT：A/B同名不同ID，A两段稳定ID（16px蓝/20px绿独特文案）；B文本完全不同。"""
    return {
        "title": "夹具-文本对照", "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [
            {"id": "comp-a", "title": "文本A", "type": "text",
             "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
             "text": {"gap": 12, "overflow": "scroll", "style": {},
                      "blocks": [
                          {"id": "blk-a1", "format": "plain",
                           "content": "第一段：机房温度稳定在二十四度。", "style": {"fontSize": 16, "color": "#4272ff"}},
                          {"id": "blk-a2", "format": "plain",
                           "content": "第二段：午间负载峰值需要关注水泵效率。", "style": {"fontSize": 20, "color": "#178666"}},
                      ]}},
            {"id": "comp-b", "title": "文本A", "type": "text",
             "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
             "text": {"gap": 10, "overflow": "clip", "style": {},
                      "blocks": [
                          {"id": "blk-b1", "format": "plain",
                           "content": "乙卡独有文案：冷机COP处于健康区间。", "style": {"fontSize": 14}},
                      ]}},
        ],
    }


def fx_chart() -> dict:
    """FX-CHART：A分类甲乙丙、两series 3/0/7与90/91/92，不同色、有图例/轴标题。"""
    return {
        "title": "夹具-图表对照", "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [
            {"id": "comp-a", "title": "趋势A", "type": "line",
             "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
             "options": {
                 "legend": {"show": True},
                 "xAxis": {"type": "category", "data": ["甲", "乙", "丙"], "name": "时间"},
                 "yAxis": {"type": "value", "name": "温度℃"},
                 "series": [
                     # T05：首系列起点必须非红（历史#ff5c5c会污染改红判定）
                     {"type": "line", "name": "温度", "data": [3, 0, 7],
                      "itemStyle": {"color": "#7c3aed"}, "lineStyle": {"color": "#7c3aed"}},
                     {"type": "line", "name": "湿度", "data": [90, 91, 92],
                      "itemStyle": {"color": "#4272ff"}, "lineStyle": {"color": "#4272ff"}},
                 ],
             }},
            {"id": "comp-b", "title": "对照B", "type": "bar",
             "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
             "options": {
                 "xAxis": {"type": "category", "data": ["甲", "乙", "丙"]},
                 "yAxis": {"type": "value"},
                 "series": [{"type": "bar", "name": "耗电", "data": [5, 6, 7]}],
             }},
        ],
    }


def _tail_series(prefix_first64: bool) -> list:
    """128点序列：前64点完全相同，尾部可辨差异。第65点与末点为哨兵。"""
    data = []
    for i in range(128):
        if i < 64:
            data.append(10.0)  # 前64点两组完全相同
        elif i == 64:
            data.append(99.5 if not prefix_first64 else 11.0)  # 第65点哨兵
        elif i == 127:
            data.append(88.8 if not prefix_first64 else 12.0)  # 末点哨兵
        else:
            data.append(20.0 + (i % 7) if not prefix_first64 else 20.0 + (i % 5))
    return data


def fx_tail128() -> dict:
    """FX-TAIL128：两条静态series各128点，第65/末点哨兵；前64点相同尾部不同。"""
    return {
        "title": "夹具-128点尾差", "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [
            {"id": "comp-a", "title": "长序列A", "type": "line",
             "layout": {"x": 0, "y": 0, "w": 4, "h": 1},
             "options": {
                 "xAxis": {"type": "category", "data": [str(i) for i in range(128)]},
                 "yAxis": {"type": "value"},
                 "legend": {"show": True},
                 "series": [
                     {"type": "line", "name": "序列一", "data": _tail_series(False),
                      "lineStyle": {"color": "#4272ff"}},
                     {"type": "line", "name": "序列二", "data": _tail_series(True),
                      "lineStyle": {"color": "#ff9f43"}},
                 ],
             }},
        ],
    }


def fx_metric() -> dict:
    """FX-METRIC：0kWh、负值、7.25%三指标；全局/单项不同样式；null另份。"""
    return {
        "title": "夹具-指标", "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [
            {"id": "comp-a", "title": "指标A", "type": "metrics",
             "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
             "metrics": {
                 "columns": 2, "gap": 12,
                 "card": {"background": "#f5f7fa"},
                 "label": {"color": "#333333"},
                 "value": {"color": "#111111", "fontSize": 24},
                 "unit": {"color": "#888888"},
                 "items": [
                     {"id": "mi-zero", "name": "当前耗电", "value": 0, "unit": "kWh"},
                     {"id": "mi-neg", "name": "回差", "value": -3.5, "unit": "℃"},
                     {"id": "mi-pct", "name": "负荷率", "value": 7.25, "unit": "%",
                      "style": {"value": {"color": "#ff5c5c"}}},
                     {"id": "mi-null", "name": "缺值项", "value": None, "unit": ""},
                 ],
             }},
        ],
    }


def fx_table() -> dict:
    """FX-TABLE：四列稳定key，0/负值/null/长文、隐藏列、多页；列名与key不同。"""
    long_text = "该行备注较长用于验证截断与滚动行为" * 3
    return {
        "title": "夹具-表格", "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [
            {"id": "comp-a", "title": "表格A", "type": "table",
             "layout": {"x": 0, "y": 0, "w": 4, "h": 1},
             "table": {
                 "columns": [
                     {"key": "k_time", "title": "时间", "type": "text"},
                     {"key": "k_power", "title": "用电量", "type": "number"},
                     {"key": "k_temp", "title": "温度", "type": "number"},
                     {"key": "k_note", "title": "说明", "type": "text", "hidden": True},
                 ],
                 "rows": [
                     {"k_time": "08:00", "k_power": 0, "k_temp": 21.5, "k_note": long_text},
                     {"k_time": "09:00", "k_power": -12.5, "k_temp": None, "k_note": "负值与缺值行"},
                     {"k_time": "10:00", "k_power": 33, "k_temp": 24.1, "k_note": "定位行-唯一哨兵文字"},
                     {"k_time": "11:00", "k_power": 41, "k_temp": 25.0, "k_note": "第二页行"},
                     {"k_time": "12:00", "k_power": 38, "k_temp": 26.2, "k_note": "第二页行2"},
                 ],
             }},
        ],
    }


def fx_custom() -> dict:
    """FX-CUSTOM：左右同名子图（两个内层“温度”）、右说明文本两层嵌套、共享槽与独立槽。"""
    return {
        "title": "夹具-自定义组合", "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [
            {"id": "comp-a", "title": "组合A", "type": "custom",
             "layout": {"x": 0, "y": 0, "w": 4, "h": 2},
             "custom": {
                 # T03：产品真实结构为 custom.grid={columns,rows,gap} + 每子项 layout={x,y,w,h}
                 "grid": {"columns": 3, "rows": 1, "gap": 8},
                 "padding": 8, "overflow": "scroll",
                 "items": [
                     {"id": "cust-left", "title": "温度", "type": "line", "showTitle": True, "showFrame": True,
                      "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                      "options": {"xAxis": {"type": "category", "data": ["甲", "乙", "丙"]},
                                  "yAxis": {"type": "value", "name": "温度℃"},
                                  "series": [{"type": "line", "name": "左温度", "data": [18, 19, 20],
                                              "lineStyle": {"width": 2, "color": "#ff5c5c"}}]},
                      "dataSlots": [{"id": "leftTemp", "label": "左温度序列", "shape": "line",
                                     "valueType": "rows", "required": True, "format": "number",
                                     "precision": 1, "unit": "℃"}],
                      "slotReferences": [{"path": [], "slot": "chart", "slotId": "leftTemp", "targetType": "line"}]},
                     {"id": "cust-right", "title": "温度", "type": "line", "showTitle": True, "showFrame": True,
                      "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
                      "options": {"xAxis": {"type": "category", "data": ["甲", "乙", "丙"]},
                                  "yAxis": {"type": "value", "name": "湿度%"},
                                  "series": [{"type": "line", "name": "右温度", "data": [40, 41, 42],
                                              "lineStyle": {"width": 2, "color": "#4272ff"}}]}},
                     {"id": "cust-note", "title": "说明", "type": "text", "showTitle": True, "showFrame": True,
                      "layout": {"x": 2, "y": 0, "w": 1, "h": 1},
                      # 冻结作用域（T04）：整体背景=cust-note.text.style.backgroundColor；
                      # 单段背景=block.style.backgroundColor；禁止使用非法键 text.background
                      "text": {"gap": 8, "overflow": "scroll", "style": {"fontSize": 14},
                               "blocks": [
                                   {"id": "note-blk-1", "format": "plain", "content": "第一段：离线样例说明。",
                                    "style": {"fontSize": 16}},
                                   {"id": "note-blk-2", "format": "plain", "content": "第二段：嵌套文本可改。",
                                    "style": {"fontSize": 14}},
                               ]}},
                 ],
             }},
        ],
    }


def fx_bound(base_query: dict | None = None, mapping: dict | None = None) -> dict:
    """FX-BOUND：numeric-aggr绑定折线，默认窗2026-12-01T00:00至12-02T00:00、1h、limit100、avg。"""
    q = {"catalogId": "numeric-aggr", "objects": ["demo-chiller-a"], "point": "temperature",
         "period": "custom", "start": "2026-12-01T00:00", "end": "2026-12-02T00:00",
         "interval": "1h", "aggregation": "avg", "limit": 100, "scenario": "normal",
         "groupBy": "none", "status": "all"}
    if base_query:
        q.update(base_query)
    # numeric-aggr schema 无 point 字段；category 必须取唯一列（time）以满足
    # 「分类与系列不重复组合」校验；value=value 为数值列。
    mp = {"category": "time", "value": "value", "reducer": "avg", "unit": "℃"}
    if mapping:
        mp.update(mapping)
    return {
        "title": "夹具-离线绑定", "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [
            {"id": "comp-a", "title": "绑定A", "type": "line",
             "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
             "options": {"xAxis": {"type": "category", "data": []},
                         "yAxis": {"type": "value", "name": "温度℃"},
                         "series": [{"type": "line", "name": "温度", "data": []}]},
             "dataSlots": [{"id": "temperatureTrend", "label": "绑定温度", "shape": "line",
                            "valueType": "rows", "required": True, "format": "number",
                            "precision": 1, "unit": "℃"}],
             "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend", "targetType": "line"}],
             "dataBindings": {
                 "version": 2,
                 "inputs": [{"id": "in-temp", "name": "温度输入", "catalogId": "numeric-aggr", "query": q}],
                 "targets": [{"path": [], "slot": "data:temperatureTrend", "slotId": "temperatureTrend",
                              "inputId": "in-temp", "catalogId": "numeric-aggr",
                              "mapping": mp}],
             }},
        ],
    }


def fx_history() -> dict:
    """FX-HISTORY：A在v2供数X，v3只改B，v4 A改Y（供恢复继承验证的模板序列生成器）。"""
    return fx_chart()


def history_versions() -> dict:
    """FX-HISTORY 四个版本的定义序列：v1基线/v2 A供数X/v3只改B/v4 A改Y。"""
    t = fx_chart()
    v1 = copy.deepcopy(t)
    v2 = copy.deepcopy(t)
    v2["sections"][0]["dataSlots"] = [
        {"id": "histSlotA", "label": "A版供数X", "shape": "line", "valueType": "rows",
         "required": False, "format": "number", "precision": 1, "unit": "℃"}]
    v2["sections"][0]["slotReferences"] = [{"path": [], "slot": "chart", "slotId": "histSlotA", "targetType": "line"}]
    v3 = copy.deepcopy(v2)
    v3["sections"][1]["title"] = "对照B-第三版"
    v4 = copy.deepcopy(v3)
    v4["sections"][0]["dataSlots"] = [
        {"id": "histSlotA", "label": "A版供数Y", "shape": "line", "valueType": "rows",
         "required": False, "format": "number", "precision": 1, "unit": "℃"}]
    return {"v1": v1, "v2": v2, "v3": v3, "v4": v4}


FIXTURES = {
    "FX-TEXT": fx_text,
    "FX-CHART": fx_chart,
    "FX-TAIL128": fx_tail128,
    "FX-METRIC": fx_metric,
    "FX-TABLE": fx_table,
    "FX-CUSTOM": fx_custom,
    "FX-BOUND": fx_bound,
    "FX-HISTORY": fx_history,
}


def fixture_template(fid: str) -> dict:
    if fid not in FIXTURES:
        raise KeyError(f"未知夹具：{fid}")
    return FIXTURES[fid]()


def fixture_hash(fid: str) -> str:
    import hashlib
    blob = json.dumps(fixture_template(fid), ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]
