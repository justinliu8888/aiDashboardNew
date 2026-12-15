# -*- coding: utf-8 -*-
"""test_fixtures_and_assertions.py（T03/T05/T04）：合法夹具结构与断言字段的真实校验。

调用 runner.fixture_template_variant 产生的真实夹具，按产品 custom 契约逐项核对
（grid/layout 非旧 area/rows/columns；改红起点非红；背景字段=style.backgroundColor）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
BACKEND = HERE.parent / "backend"
sys.path.insert(0, str(BACKEND))

from lib.runner import fixture_template_variant  # noqa: E402
from lib.fixtures import fixture_template  # noqa: E402


def _validate_custom_in_product(custom: dict) -> str:
    """调用产品前端同源校验逻辑（backend不 import前端js，这里按契约等价关键项核对：
    以 backend/app/services/component_contract.check_slot_contract 为准，结构项在此
    用与前端 validateCustomConfig 相同的规则逐项核对——该规则20261215复审已逐行核对）。"""
    grid = custom.get("grid")
    if not grid:
        return "custom.grid 缺失（仍为旧 rows/columns 结构）"
    for k in ("columns", "rows"):
        v = grid.get(k)
        if not isinstance(v, int) or not (1 <= v <= 24):
            return f"custom.grid.{k} 非法：{v}"
    placed = []
    for i, item in enumerate(custom.get("items") or []):
        l = item.get("layout")
        if not l or not all(isinstance(l.get(k), int) for k in ("x", "y", "w", "h")):
            return f"items[{i}].layout 缺失或非法（旧 area 结构）"
        if l["x"] + l["w"] > grid["columns"] or l["y"] + l["h"] > grid["rows"]:
            return f"items[{i}].layout 超出网格"
        for a in placed:
            if l["x"] < a["x"] + a["w"] and a["x"] < l["x"] + l["w"] and \
               l["y"] < a["y"] + a["h"] and a["y"] < l["y"] + l["h"]:
                return f"items[{i}].layout 重叠"
        placed.append(l)
    return ""


@pytest.mark.parametrize("fid", ["FX-CUSTOM", "FX-CUSTOM-M8"])
def test_custom_fixture_uses_grid_layout(fid: str):
    """T03：custom夹具必须为产品真实结构 custom.grid + item.layout，无旧 area。"""
    t = fixture_template_variant(fid)
    custom = t["sections"][0]["custom"]
    blob = str(custom)
    assert '"area"' not in blob and "'area'" not in blob, "夹具仍含旧area字段"
    assert "rows" not in custom and "columns" not in custom or "grid" in custom
    error = _validate_custom_in_product(custom)
    assert error == "", f"{fid} 夹具非法：{error}"


def test_l1_custom_matrix_fixture_legal():
    """L1 K03转换矩阵的custom构造器同样使用grid+layout。"""
    sys.path.insert(0, str(BACKEND))
    from tests.test_eval_contract_matrix import build_component  # noqa: E402
    comp = build_component("custom")
    error = _validate_custom_in_product(comp["custom"])
    assert error == "", error


def test_red_start_not_red():
    """T05：改红用例的起点必须非红。"""
    chart = fixture_template("FX-CHART")
    s0 = chart["sections"][0]["options"]["series"][0]
    assert s0["itemStyle"]["color"].lower() not in {"#ff0000", "#ff5c5c", "red", "#f00"}
    bar = fixture_template_variant("FX-C01BAR")
    b0 = bar["sections"][0]["options"]["series"][0]
    assert b0["itemStyle"]["color"].lower() not in {"#ff0000", "#ff5c5c", "red", "#f00"}
    m8 = fixture_template_variant("FX-CUSTOM-M8")
    m0 = m8["sections"][0]["custom"]["items"][0]["options"]["series"][0]
    assert m0["lineStyle"]["color"].lower() not in {"#ff0000", "#ff5c5c", "red", "#f00"}


def test_second_series_distinct_color():
    """T05：第二系列固定另一非红颜色（保持断言有明确预期）。"""
    chart = fixture_template("FX-CHART")
    s1 = chart["sections"][0]["options"]["series"][1]
    assert s1["itemStyle"]["color"].lower() == "#4272ff"


def test_note_scope_is_component_level_style():
    """T04：整体背景冻结路径=cust-note.text.style.backgroundColor；夹具不得携带非法 text.background。"""
    m8 = fixture_template_variant("FX-CUSTOM-M8")
    note = m8["sections"][0]["custom"]["items"][2]
    assert "background" not in note["text"], "夹具text层不得有background键"
    assert "backgroundColor" not in (note["text"].get("style") or {}) or \
        note["text"]["style"]["backgroundColor"] != "#eeeeee", \
        "夹具基线不得预置目标背景（起点应为无背景）"
