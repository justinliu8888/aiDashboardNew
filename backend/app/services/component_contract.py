"""组件契约：展示位置、槽位校验与编辑白名单（新版单组件边界）。

槽位/引用规则从原型 ``data-slots.js`` 的 ``checkSlotContract`` /
``displayBindingTargets`` 移植并按 Python 适配；编辑白名单按 01 的
组件所有权实现——只允许目标组件内部结构、文字、样式、槽位与引用，
外层卡片 ID、数量、位置、大小、顺序、主题及其他组件不可改。
"""
from __future__ import annotations

import copy
import json
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

from app.services.display_data_plan import FILTER_PREDICATES

SLOT_SHAPES = {"metric", "text", "line", "pie", "table", "scatter", "heatmap", "sankey", "radar"}
CUSTOM_OVERFLOW = ("scroll", "clip")
TABLE_BORDER_CONSTRAINT = ("table.bordered 是布尔开关（false 隐藏边框）。使用 table.borderStyle 设置边框："
                           "color（#RRGGBB）、opacity（0–1）、width（0–48px）、scope（all|outer|inner）。")
REQUIREMENTS_GUIDANCE = ("简单编辑可省略 requirements：直接 candidate 输出与工具试做均适用。"
                         "共享数据、跨位置计算、多子图联动、"
                         "保留排除、条件显示、精确几何或交互要求须先规划 requirements。"
                         "同一请求重试省略此字段即可继承已保留要求；显式数组按完整清单校验。")


@dataclass(frozen=True)
class DisplayMetricSpec:
    target: str
    value_type: str
    unit: str | None = None
    tolerance: float | None = None
    repairs: tuple[str, ...] = ()
    evidence: str = "geometry"
    allowed: tuple[str, ...] = ()

    @property
    def expect_types(self) -> tuple[str, ...]:
        # Older explicit measurements used geometry or style for all rendered facts.
        return tuple(dict.fromkeys((self.evidence, "geometry", "style"))) if self.evidence != "table" else (
            "geometry", "style", "data", "category")


def _metric(target, value_type="number", unit="px", tolerance=2, *repairs, evidence="geometry", allowed=()):
    return DisplayMetricSpec(target, value_type, unit, tolerance, repairs, evidence, allowed)


DISPLAY_METRICS = MappingProxyType({
    "width": _metric("bounds"), "height": _metric("bounds"),
    "centerX": _metric("series", "number", "px", 2, "center"),
    "centerY": _metric("series", "number", "px", 2, "center"),
    "centerXPct": _metric("series", "number", "%", 2, "center"),
    "centerYPct": _metric("series", "number", "%", 2, "center"),
    "innerRadius": _metric("series", "number", "px", 2, "radius"),
    "outerRadius": _metric("series", "number", "px", 2, "radius"),
    "ringGap": _metric("pie", "number", "px", 2, "radius"),
    "concentric": _metric("pie", "boolean", None, None, "center"),
    "startDeg": _metric("series", "number", "deg", .1, "startAngle"),
    "clockwise": _metric("series", "boolean", None, None, "clockwise"),
    "paintedCount": _metric("series", "integer", None, 0),
    "paintedZeroCount": _metric("series", "integer", None, 0),
    "labelsComplete": _metric("series", "boolean", None, None, "label", "labelLine", evidence="text"),
    "labelTexts": _metric("series", "strings", None, None, evidence="text"),
    "rowCount": _metric("table", "integer", None, 0, evidence="table"),
    "hasHeader": _metric("table", "boolean", None, None, "showHeader", evidence="table"),
    "bordered": _metric("table", "boolean", None, None, "bordered", evidence="table"),
    "borderScope": _metric("table", "string", None, None, "borderStyle.scope", evidence="table",
                           allowed=("all", "outer", "inner")),
    "tableWidth": _metric("table", evidence="table"), "tableHeight": _metric("table", evidence="table"),
    "rowHeight": _metric("table", evidence="table"),
    "columnCount": _metric("table", "integer", None, 0, evidence="table"),
    "columnWidth": _metric("column", "number", "px", 2, "columns[].width", evidence="table"),
    "swatchWidth": _metric("column", "number", "px", 1, "columns[].swatch.size", evidence="table"),
    "swatchHeight": _metric("column", "number", "px", 1, "columns[].swatch.size", evidence="table"),
    "text": _metric("text", "string", None, None, evidence="text"),
    "fontSize": _metric("text", "number", "px", .5, "fontSize", evidence="text"),
})


def display_metric_guidance() -> str:
    targets = {
        "bounds": "根目标 $ 或图表路径", "pie": "饼图路径（整图）",
        "series": "饼图路径；多系列用 seriesId 或双环 ring=inner|outer",
        "table": "表格路径", "column": "表格路径 + columnIndex（从 0 起的可见列）",
        "text": "文本路径（可加 blockId）或图表路径 + centerTextIndex（从 0 起）",
    }
    entries = []
    for name, spec in DISPLAY_METRICS.items():
        domain = '/'.join(spec.allowed) if spec.allowed else spec.value_type
        entries.append(f"{name}: target={targets[spec.target]}, type={'|'.join(spec.expect_types)}, "
                       f"value={domain}, unit={spec.unit or '无'}, tolerance={spec.tolerance}, "
                       f"evidence=render|{spec.evidence}, repairs={','.join(spec.repairs) or '无直接修正'}")
    return ("可实测要求填写 expect:{type,metric,value,unit?}；省略 unit 使用登记单位，"
            "公差由服务端固定，未测不能当满足。例：target:{path:'$'}, "
            "expect:{type:'geometry',metric:'rowCount',value:5}（根组件为表格）。\n"
            + "\n".join(entries))

#: B（20261227 §3）：模型输入的省略字段协议——校验器、工具说明与错误反馈
#: 三处一致（规范化入口 candidate_normalization.normalize_model_input）。
SLOT_INPUT_GUIDANCE = (
    "dataSlots 槽位可省略的契约字段：与存量槽同稳定 id（数据角色兼容）时，"
    "label/format/precision/unit/required 省略即继承原设置；新槽只需 {id,shape}"
    "（可加 label），valueType 由 shape 决定（metric→number，text→string，"
    "其余→rows），format 缺省 metric 为 number、其余为 text，format=integer "
    "时 precision 缺省 0、其余缺省 1，unit 缺省空串，required 缺省 true。"
    "显式值不会被改写（0、false、空单位均保留）；显式错类型/越界会返回"
    " dataSlots[i].字段 的准确路径与修正示例。"
    "displayDataPlan 可省略 version（服务端按当前协议版本补齐）；"
    "outputs[] 的 from 在数据集唯一时可省略；slotId 在恰有一个未被引用的"
    " rows 槽时可省略。多个可选来源时不做猜测，会列出候选。"
)

EXAMPLE_REFERENCE_GUIDANCE = (
    'supply.exampleRefs 按数据集 ID 索引。每个引用用 {messageId:"current",quote:"原文短片段"}。'
    '同一请求的正式补答可以用实际消息 ID 引用。对象分属不同来源时，可加 scopes 数组，'
    '其中每项为 {messageId,quote}，圈定该数据集可使用的原文。'
    '同一对象有多个相似字段时，可加 rowRefs，按样例行键索引，值为 '
    '{subjectField:"对象名称字段",fields:{字段键:{quote,label,unit}}}。'
    'label 取原文中紧邻字段值的标签，两者可用冒号或逗号分隔；unit 仅在原文有单位时提供。'
    'quote 须逐字覆盖标签、取值及所填单位，并能核对到对应对象。'
)

#: B1（20261225）：共享数据/用户样例的规则与最小合法组合（与事故字段无关）。
SHARED_DATA_GUIDANCE = (
    "多个展示位置共享同一份明细时，在组件内声明 displayDataPlan（version=1）："
    "datasets[].source=\"userExample\"、rowKey 唯一、fields 声明类型；"
    "outputs 用 project/filter/sum 等运算派生各槽位（scope 默认按全量聚合）。"
    f"filter 的 where={{field,op,value}}，op 可选 {'/'.join(FILTER_PREDICATES)}；notZero 不需 value，只保留非零数值。"
    "按展示位置分别绑定过滤或全量输出，不删源行。pie 的 options.series[] 逐系列设置 startAngle"
    "（度，0 在右方，90 在上方）和 clockwise（布尔，true 顺时针），按要求选择，不改源顺序。"
    "用户样例数值经请求级 supply.examples 引用（datasetId→行数组），"
    "exampleRefs 必须指向本轮用户消息（messageId=\"current\"，quote 为原文逐字"
    "片段，可短——只需包含对象名，如 \"正常：74 个\"；不必抄整段）。"
    "服务端按对象名+字段值在原文中核对共现归属：同一对象的数值与颜色可来自"
    "原文不同段落；互换两个对象的数值或颜色、提交原文没有的关联都会被拒绝并"
    "指出具体行和字段。"
    "两处总数来自同一 sum 输出即可联动；图形可过滤非零，表格保留全量。"
    '动态分类系列需引用行槽位：slotReferences 的 slot="chart"，nameField/valueField 对应行字段，'
    'series:[{"seriesId":"稳定系列ID"}] 列出每个要联动的系列；系列的 id 或 name 与之对应。'
    '只映射动态系列，未列出的静态系列保留原数据。标题标量引用不绑定系列。'
    "无共享关系时不要强行合并同名指标。"
    + EXAMPLE_REFERENCE_GUIDANCE
)


#: 兼容图型切换（结构编辑子能力）：同数据角色的图形互切，槽位与供数可复用。
# A1：删除仅支持 line↔bar、pie↔donut 的硬编码能力禁令（§3.2）。
# 图形变化依据目标类型的有效结构与数据角色判断，不做类型准入树。
CHART_TYPES = {"line", "bar", "bar-horizontal", "stacked", "pie", "donut", "rose",
               "scatter", "heatmap", "sankey", "radar", "funnel", "gauge"}
CHART_TYPES_ALL = CHART_TYPES  # A1：全部图型可互切

_TEXT_NUMBER_BOUNDS = {"fontSize": (8, 72), "lineHeight": (1, 3), "padding": (0, 48)}
TEXT_STYLE_KEYS = {
    "fontSize": "number", "lineHeight": "number", "padding": "number",
    "textAlign": "enum:left|center|right|justify",
    "fontStyle": "enum:normal|italic",
    "fontWeight": "enum:normal|bold|100|200|300|400|500|600|700|800|900",
    "color": "color", "backgroundColor": "color",
}

_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-f]{6}|[0-9a-fA-F]{8})$|^transparent$")
SLOT_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,79}$")
TEXT_TOKEN_RE = re.compile(r"\{\{slots\.([A-Za-z][A-Za-z0-9_]*)\}\}")


def slot_value_type(shape: str) -> str:
    if shape == "metric":
        return "number"
    if shape == "text":
        return "string"
    return "rows"


def chart_family(component_type: str) -> str:
    """数据角色归一：同 family 之间视为兼容图型。"""
    if component_type in {"line", "bar"}:
        return "trend"
    if component_type in {"pie", "donut"}:
        return "share"
    return component_type


_SERIES_TYPE_BY_COMPONENT = {
    "line": "line", "bar": "bar", "bar-horizontal": "bar", "stacked": "bar",
    "pie": "pie", "donut": "pie", "rose": "pie", "funnel": "funnel",
    "scatter": "scatter", "heatmap": "heatmap", "sankey": "sankey",
    "radar": "radar", "gauge": "gauge",
}


def normalize_component(component: dict) -> dict:
    """补齐组件默认内部配置（与前端 normalizeReportComponent 对齐的必要子集）。

    §3.4/A3：图型组件 options.series 项缺 ``type``（ECharts 渲染必需）时
    按组件类型做确定性默认补齐——试做、正式保存、预览与画布共用同一
    normalize 入口，保证同一份有效配置；缺轴等其余补齐由共享物化负责。
    """
    result = copy.deepcopy(component)
    result.setdefault("id", "")
    result.setdefault("title", "")
    result.setdefault("type", "text")
    result.setdefault("dataSlots", [])
    result.setdefault("slotReferences", [])
    if result["type"] == "text" and "text" not in result:
        result["text"] = {
            "gap": 12, "overflow": "scroll", "style": {"fontSize": 14, "color": "#c5d4fb",
                                                        "textAlign": "left", "lineHeight": 1.7, "padding": 0},
            "blocks": [],
        }
    if result["type"] == "metrics" and "metrics" not in result:
        result["metrics"] = {"items": []}
    if result["type"] == "table" and "table" not in result:
        result["table"] = {"columns": [], "rows": []}
    if chart_family(result["type"]) in {"trend", "share"} or result["type"] in CHART_TYPES:
        result.setdefault("options", None)
        default_series_type = _SERIES_TYPE_BY_COMPONENT.get(result["type"])
        options = result.get("options")
        if default_series_type and isinstance(options, dict) \
                and isinstance(options.get("series"), list):
            for series in options["series"]:
                if isinstance(series, dict) and not series.get("type"):
                    series["type"] = default_series_type
    return result


def component_at_path(component: dict, path: list[str]) -> dict | None:
    """按 custom 子项路径取组件。"""
    current = component
    for step in path:
        items = (current.get("custom") or {}).get("items") or []
        found = next((item for item in items if item.get("id") == step), None)
        if found is None:
            return None
        current = found
    return current


def display_targets(component: dict, path: list[str] | None = None) -> list[dict]:
    """组件内可引用的展示位置（与原型 displayBindingTargets 同口径）。"""
    path = path or []
    current = component_at_path(component, path) or component
    c_type = current.get("type")
    targets: list[dict] = []

    def add(slot: str, label: str, target_type: str) -> None:
        import json

        targets.append({
            "path": list(path), "slot": slot, "label": label, "type": target_type,
            "key": json.dumps([list(path), slot], ensure_ascii=False),
        })

    if c_type == "custom":
        for child in (current.get("custom") or {}).get("items") or []:
            targets.extend(display_targets(component, [*path, child.get("id", "")]))
        return targets
    title = current.get("title", "")
    if c_type == "metrics":
        for item in (current.get("metrics") or {}).get("items") or []:
            add(f"metric:{item.get('id')}", f"{title} / {item.get('label')}", "metric")
        return targets
    if c_type == "text":
        for block in (current.get("text") or {}).get("blocks") or []:
            add(f"text:{block.get('id')}", f"{title} / {block.get('id')}", "text")
        return targets
    if c_type == "image":
        return targets
    # C2（20261225 补修）：图表标题/副标题等标量位置可绑定（如圆心总数）。
    if c_type in {"line", "bar", "pie", "donut", "rose", "scatter", "gauge",
                  "funnel", "radar", "heatmap"}:
        add("title", f"{title} / 标题", "chart-title")
    add("table" if c_type == "table" else "chart", title, c_type)
    return targets


def text_blocks(component: dict, path: list[str] | None = None) -> list[dict]:
    """组件及 custom 子项里的文本块（含路径），用于文本槽位标记收集。"""
    path = path or []
    current = component_at_path(component, path) or component
    blocks: list[dict] = []
    if current.get("type") == "text":
        for block in (current.get("text") or {}).get("blocks") or []:
            blocks.append({"path": list(path), "block": block})
    for child in (current.get("custom") or {}).get("items") or []:
        blocks.extend(text_blocks(component, [*path, child.get("id", "")]))
    return blocks


# Chart titles are scalar display positions, not arbitrary ECharts formatters.
CHART_TITLE_TOKEN_RE = re.compile(r"(?<!\\)" + TEXT_TOKEN_RE.pattern)


def chart_title_fields(component: dict, path: str = "") -> Iterator[tuple[str, dict, str]]:
    options = component.get("options")
    if component.get("type") in CHART_TYPES and isinstance(options, dict):
        title = options.get("title")
        entries = title if isinstance(title, list) else [title]
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            position = f"{path}options.title" + (f"[{index}]" if isinstance(title, list) else "")
            for field in ("text", "subtext"):
                if isinstance(entry.get(field), str):
                    yield f"{position}.{field}", entry, field
    custom = component.get("custom")
    if component.get("type") == "custom" and isinstance(custom, dict):
        items = custom.get("items")
        for index, child in enumerate(items if isinstance(items, list) else []):
            if isinstance(child, dict):
                yield from chart_title_fields(child, f"{path}custom.items[{index}].")


def _validate_text_config(text: Any, path: str) -> str:
    """P01：文本配置级校验（与前端 validateTextConfig 同口径），含未知键精确拒绝。

    - 合法键：gap/overflow/style/blocks——``text.background`` 等无效键会被渲染器
      静默忽略（renderTextComponent 只读 style.backgroundColor），必须在此拒绝并
      给出精确路径与合法写法，不能让“声称完成、实际无效”的候选成为已验证草案。
    - style 逐键走 _validate_text_style（合法键含 backgroundColor）。
    - blocks 校验 id/format/content/style。
    """
    if text is None:
        return ""
    if not isinstance(text, dict) or isinstance(text, list):
        return f"{path} 必须是文本配置对象"
    legal = {"gap", "overflow", "style", "blocks"}
    for key in text:
        if key not in legal:
            return (f"{path}.{key} 不是文本配置的合法键（合法键：gap/overflow/style/blocks；"
                    f"整体背景请写 {path}.style.backgroundColor）")
    if text.get("gap") is not None and (not isinstance(text["gap"], (int, float))
                                        or isinstance(text["gap"], bool) or not 0 <= text["gap"] <= 48):
        return f"{path}.gap 必须在 0–48 之间"
    if text.get("overflow") is not None and text["overflow"] not in {"scroll", "clip"}:
        return f"{path}.overflow 必须为 scroll 或 clip"
    style_error = _validate_text_style(text.get("style"), f"{path}.style")
    if style_error:
        return style_error
    blocks = text.get("blocks")
    if not isinstance(blocks, list):
        return f"{path}.blocks 必须是数组"
    if len(blocks) > 100:
        return f"{path}.blocks 必须是最多 100 项的数组"
    seen_ids: set[str] = set()
    for i, block in enumerate(blocks):
        if not isinstance(block, dict):
            return f"{path}.blocks[{i}] 必须是文本块对象"
        block_id = block.get("id")
        if not isinstance(block_id, str) or not block_id.strip() or len(block_id) > 80:
            return f"{path}.blocks[{i}].id 必须是唯一非空字符串（≤80字符）"
        if block_id in seen_ids:
            return f"{path}.blocks[{i}].id 重复：{block_id}"
        seen_ids.add(block_id)
        if block.get("format") not in {"plain", "markdown"}:
            return f"{path}.blocks[{i}].format 必须为 plain 或 markdown"
        if not isinstance(block.get("content"), str) or len(block["content"]) > 100000:
            return f"{path}.blocks[{i}].content 必须是最多100000字符的字符串"
        style_error = _validate_text_style(block.get("style"), f"{path}.blocks[{i}].style")
        if style_error:
            return style_error
    return ""


def _iter_nested_text(component: dict):
    """遍历 custom 任意合法深度的子项文本配置，产出 (text, 精确路径)。"""
    def walk(items: Any, prefix: str, depth: int) -> None:
        if depth > 3:
            return
        for item in items or []:
            if not isinstance(item, dict):
                continue
            item_path = f"{prefix}.items[id={item.get('id')}]"
            if item.get("type") == "text" and isinstance(item.get("text"), dict):
                yield item["text"], f"{item_path}.text"
            if item.get("type") == "custom" and isinstance(item.get("custom"), dict):
                yield from walk(item["custom"].get("items"), f"{item_path}.custom", depth + 1)
    custom = component.get("custom")
    if isinstance(custom, dict):
        yield from walk(custom.get("items"), "custom", 1)


#: 布局问题的稳定子类型（A 20261226）：可定位、可区分，不靠错误中文反解析。
LAYOUT_NON_INTEGER = "LAYOUT_NON_INTEGER"
LAYOUT_INVALID_SIZE = "LAYOUT_INVALID_SIZE"
LAYOUT_OUT_OF_BOUNDS = "LAYOUT_OUT_OF_BOUNDS"
LAYOUT_OVERLAP = "LAYOUT_OVERLAP"


def _layout_conflict_hint(grid: dict, current: dict, placed: list[dict],
                          skip_index: int | None = None) -> dict | None:
    """相交/越界时的合法调整方向：只用同一检查验证过的具体坐标。

    半开矩形、零基整数；候选移动须不越界且不与任何第三项相交。网格无空位时
    如实说明（可增加内部行数或由用户确认网格），不捏造可行坐标，不暗示
    「一次相交等于产品不支持」。
    """
    columns, rows = grid["columns"], grid["rows"]
    others = [p for j, p in enumerate(placed) if skip_index is None or j != skip_index]

    def fits(rect: dict) -> bool:
        if rect["x"] < 0 or rect["y"] < 0 or rect["w"] < 1 or rect["h"] < 1:
            return False
        if rect["x"] + rect["w"] > columns or rect["y"] + rect["h"] > rows:
            return False
        return not any(rect["x"] < o["x"] + o["w"] and o["x"] < rect["x"] + rect["w"]
                       and rect["y"] < o["y"] + o["h"] and o["y"] < rect["y"] + rect["h"]
                       for o in others)

    # 方向一：整块平移到同一网格内的空位（优先保持尺寸不变——分行/换列）。
    for y in range(rows - current["h"] + 1):
        for x in range(columns - current["w"] + 1):
            if x == current["x"] and y == current["y"]:
                continue
            candidate = {**current, "x": x, "y": y}
            if fits(candidate):
                moved_row = y != current["y"]
                return {"direction": "SUGGEST_MOVE_OR_SPLIT_ROWS" if moved_row else "SUGGEST_MOVE",
                        "layout": candidate,
                        "note": f"保持尺寸 w={current['w']} h={current['h']}，"
                                f"移动到 x={x} y={y} 后经同一检查验证不越界、不与其他子项相交"}
    # 方向二：缩小跨度（如高度减半）后仍能放进当前网格。
    for h in range(1, current["h"]):
        for y in range(rows - h + 1):
            candidate = {**current, "h": h, "y": y}
            if fits(candidate):
                return {"direction": "SUGGEST_ADJUST_SPAN",
                        "layout": candidate,
                        "note": f"调整跨度为 h={h}（x={candidate['x']} y={y}）后经同一检查验证可行"}
    # 方向三：网格确实放不下当前尺寸——如实说明，不捏造坐标。
    return {"direction": "SUGGEST_EXPAND_GRID_OR_CONFIRM_WITH_USER",
            "layout": None,
            "note": f"当前内部网格 {columns}×{rows} 已无容纳 w={current['w']} h={current['h']}"
                    " 的空位；可增加该容器自身的 grid.rows（内部网格可调整），或由用户确认网格划分"}


def _custom_structure_issues(custom: Any, path: str = "custom", depth: int = 1,
                             *, check_overflow: bool = True) -> list[dict]:
    """A（20261226）：custom 容器结构校验的结构化核心。

    返回结构化问题列表（code/path/containerPath/grid/items/details）；字符串
    投影见 :func:`_validate_custom_structure`（同一判断，两个投影）。嵌套容器
    只比同一容器内的兄弟矩形（半开、零基整数、贴边合法）。
    """
    issues: list[dict] = []

    def add(code: str, issue_path: str, message: str, **extra: Any) -> None:
        issue = {"code": code, "path": issue_path, "message": message,
                 "containerPath": path, "expected": message}
        issue.update(extra)
        issues.append(issue)

    if not isinstance(custom, dict) or isinstance(custom, list):
        add("STRUCTURE_INVALID", path, f"{path} 必须是自定义容器对象")
        return issues
    if depth > 3:
        add("STRUCTURE_INVALID", path, f"{path} 超过最多 3 层自定义容器")
        return issues
    grid = custom.get("grid")
    if not isinstance(grid, dict) or not all(
        isinstance(grid.get(k), int) and not isinstance(grid.get(k), bool) and 1 <= grid.get(k) <= 24
        for k in ("columns", "rows")
    ):
        add("STRUCTURE_INVALID", f"{path}.grid",
            f"{path}.grid.columns/rows 必须为 1–24 的整数")
        return issues
    for key, value in (("grid.gap", grid.get("gap")), ("padding", custom.get("padding"))):
        if value is not None and (not isinstance(value, (int, float))
                                  or isinstance(value, bool) or not 0 <= value <= 48):
            add("STRUCTURE_INVALID", f"{path}.{key}", f"{path}.{key} 必须在 0–48 之间")
    if check_overflow and (issue := _custom_overflow_issue(custom, path)):
        add("STRUCTURE_INVALID", issue.get("path", path), issue["message"])
    items = custom.get("items")
    if not isinstance(items, list) or len(items) > 50:
        add("STRUCTURE_INVALID", f"{path}.items", f"{path}.items 必须是最多 50 项的子组件数组")
        return issues
    grid_info = {"columns": grid["columns"], "rows": grid["rows"]}
    seen_ids: set[str] = set()
    placed: list[dict] = []
    # hint 验证需要「全部其他合法矩形」——遍历顺序上后面的项还没进 placed，
    # 建议坐标若只对已见项验证会撞未遍历项（20261226 A1 反例实测）。
    all_rects: list[dict] = []
    for j, raw in enumerate(items):
        if not isinstance(raw, dict):
            continue
        rid = raw.get("id")
        rlayout = raw.get("layout")
        if (isinstance(rid, str) and rid.strip() and isinstance(rlayout, dict)
                and all(isinstance(rlayout.get(k), int) and not isinstance(rlayout.get(k), bool)
                        for k in ("x", "y", "w", "h"))):
            all_rects.append({"id": rid, "path": f"{path}.items[{j}]",
                              **{k: rlayout[k] for k in ("x", "y", "w", "h")}})
    for i, item in enumerate(items):
        item_path = f"{path}.items[{i}]"
        if not isinstance(item, dict):
            add("STRUCTURE_INVALID", item_path, f"{item_path} 必须是子组件对象")
            continue
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id.strip() or len(item_id) > 80:
            add("STRUCTURE_INVALID", f"{item_path}.id", f"{item_path}.id 必须是唯一非空字符串（≤80字符）")
            continue
        if item_id in seen_ids:
            add("STRUCTURE_INVALID", f"{item_path}.id", f"{item_path}.id 重复：{item_id}")
            continue
        seen_ids.add(item_id)
        title = item.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > 60:
            add("STRUCTURE_INVALID", f"{item_path}.title", f"{item_path}.title 必须是 1–60 字符的标题")
            continue
        if item.get("type") not in SUPPORTED_COMPONENT_TYPES:
            add("STRUCTURE_INVALID", f"{item_path}.type",
                f"{item_path}.type 不是支持的展示类型：{item.get('type')!r}")
            continue
        for flag in ("showTitle", "showFrame"):
            if flag in item and not isinstance(item[flag], bool):
                add("STRUCTURE_INVALID", f"{item_path}.{flag}", f"{item_path}.{flag} 必须是布尔值")
        layout = item.get("layout")
        if not isinstance(layout, dict) or not all(
            k in layout for k in ("x", "y", "w", "h")
        ):
            add(LAYOUT_NON_INTEGER, f"{item_path}.layout",
                f"{item_path}.layout.x/y/w/h 必须为整数", grid=grid_info)
            continue
        if not all(isinstance(layout.get(k), int) and not isinstance(layout.get(k), bool)
                   for k in ("x", "y", "w", "h")):
            add(LAYOUT_NON_INTEGER, f"{item_path}.layout",
                f"{item_path}.layout.x/y/w/h 必须为整数", grid=grid_info)
            continue
        rect = {"id": item_id, "path": item_path, "x": layout["x"], "y": layout["y"],
                "w": layout["w"], "h": layout["h"]}
        if (rect["x"] < 0 or rect["y"] < 0 or rect["w"] < 1 or rect["h"] < 1):
            add(LAYOUT_INVALID_SIZE, f"{item_path}.layout",
                f"{item_path}.layout 尺寸无效（x/y 非负、w/h≥1 的零基整数）",
                grid=grid_info, item=rect)
            continue
        if rect["x"] + rect["w"] > grid["columns"] or rect["y"] + rect["h"] > grid["rows"]:
            hint = _layout_conflict_hint(grid, {"x": rect["x"], "y": rect["y"],
                                                "w": rect["w"], "h": rect["h"]},
                                         [{k: o[k] for k in ("x", "y", "w", "h")}
                                          for o in all_rects if o["id"] != item_id])
            add(LAYOUT_OUT_OF_BOUNDS, f"{item_path}.layout",
                f"{item_path}.layout 超出当前容器网格（{grid['columns']}×{grid['rows']}，"
                f"零基整数，x+w≤columns、y+h≤rows）",
                grid=grid_info, item=rect, hint=hint)
            continue
        # 相交定位保持单向（后提交项与已放项比较，闯入者即定位项）；
        # hint 用「全部其他项」验证，保证建议坐标不撞任何第三项。
        conflicts = [o for o in placed
                     if rect["x"] < o["x"] + o["w"] and o["x"] < rect["x"] + rect["w"]
                     and rect["y"] < o["y"] + o["h"] and o["y"] < rect["y"] + rect["h"]]
        if conflicts:
            others = [o for o in all_rects if o["id"] != item_id]
            hint = _layout_conflict_hint(
                grid, {"x": rect["x"], "y": rect["y"], "w": rect["w"], "h": rect["h"]},
                [{k: o[k] for k in ("x", "y", "w", "h")} for o in others])
            add(LAYOUT_OVERLAP, f"{item_path}.layout",
                f"{item_path}.layout 与同容器内其他子组件相交（半开矩形贴边合法，"
                f"相交非法）：当前 id={item_id} x={rect['x']} y={rect['y']} "
                f"w={rect['w']} h={rect['h']}；冲突对方 "
                + "、".join(f"id={o['id']}({o['path']}) x={o['x']} y={o['y']} "
                            f"w={o['w']} h={o['h']}" for o in conflicts),
                grid=grid_info, item=rect, conflicts=conflicts, hint=hint)
            continue
        placed.append({"id": item_id, "path": item_path,
                       "x": rect["x"], "y": rect["y"], "w": rect["w"], "h": rect["h"]})
        if item.get("type") == "text":
            error = _validate_text_config(item.get("text"), f"{item_path}.text")
            if error:
                add("STRUCTURE_INVALID", error.split(" ", 1)[0]
                    if re.match(r"^[\w.\[\]-]+$", error.split(" ", 1)[0]) else item_path,
                    error)
        elif item.get("type") == "custom":
            issues.extend(_custom_structure_issues(item.get("custom"), f"{item_path}.custom",
                                                   depth + 1, check_overflow=check_overflow))
    return issues


def _validate_custom_structure(custom: Any, path: str = "custom", depth: int = 1,
                               *, check_overflow: bool = True) -> str:
    """P01：custom 容器结构校验（字符串兼容投影；结构化核心见 _custom_structure_issues）。

    历史上此结构仅前端校验，后端契约放行了旧 rows/columns/area 结构与越界/重叠
    布局，错误只能到渲染层才暴露（两层验收 M8 实测）。现统一入口拒绝：
    grid{columns,rows(1-24整数),gap(0-48)}、items≤50、子项 id 唯一/title/type 合法、
    layout 整数且在网格内不重叠、深度≤3。样式与文本细节由 _validate_text_config 处理。
    """
    issues = _custom_structure_issues(custom, path, depth, check_overflow=check_overflow)
    return issues[0]["message"] if issues else ""


def _explicit_slot_references(component: dict, issues: list[dict] | None = None) -> Iterator[tuple[int, dict]]:
    """只产出形状正确的显式引用，保留提交下标；畸形项不参与匹配或对账。"""
    def reject(path: str, actual: Any, expected: str, *, field: str = "",
               code: str = "REF_SHAPE_INVALID", slot_id: Any = None) -> None:
        if issues is not None:
            subject = f"展示引用 {field} " if field else "展示引用"
            issue = {"code": code, "path": path, "message": f"{subject}必须是{expected}",
                     "expected": expected, "actualType": type(actual).__name__}
            if isinstance(slot_id, str):
                issue["slotId"] = slot_id
            issues.append(issue)

    refs = component.get("slotReferences", [])
    if not isinstance(refs, list):
        reject("slotReferences", refs, "数组")
        return
    for idx, ref in enumerate(refs):
        where = f"slotReferences[{idx}]"
        if not isinstance(ref, dict):
            reject(where, ref, "对象（含 path/slot/slotId）")
            continue
        valid = True
        path = ref.get("path", [])  # 保留省略 path 时表示根位置的既有行为
        if not isinstance(path, list) or any(not isinstance(p, str) or not p.strip() for p in path):
            reject(f"{where}.path", path, "子项 ID 数组（根位置为 []）",
                   field="path", code="REF_PATH_MALFORMED", slot_id=ref.get("slotId"))
            valid = False
        for field in ("slot", "slotId"):
            value = ref.get(field)
            if not isinstance(value, str) or not value.strip():
                reject(f"{where}.{field}", value, "非空字符串", field=field, slot_id=ref.get("slotId"))
                valid = False
        if valid:
            yield idx, ref


def _reference_key(ref: dict) -> str:
    return json.dumps([ref.get("path", []), ref["slot"]], ensure_ascii=False)


def _inline_slot_references(component: dict) -> Iterator[dict]:
    for item in text_blocks(component):
        content = item["block"].get("content")
        if not isinstance(content, str):
            continue  # 非字符串内容由 _validate_text_config 受控拒绝
        for match in TEXT_TOKEN_RE.finditer(content):
            yield {"path": list(item["path"]), "slot": f"text:{item['block']['id']}",
                   "slotId": match.group(1), "textToken": True}


def slot_references(component: dict) -> list[dict]:
    """合法形状的显式引用 + 未被显式引用覆盖的文本内嵌标记。"""
    refs = [ref for _, ref in _explicit_slot_references(component)]
    known = {_reference_key(ref) for ref in refs}
    return copy.deepcopy(refs) + [ref for ref in _inline_slot_references(component)
                                 if _reference_key(ref) not in known]


def _validate_text_style(style: Any, path: str) -> str:
    if style is None:
        return ""
    if not isinstance(style, dict):
        return f"{path} 必须是样式对象"
    for key, value in style.items():
        if key not in TEXT_STYLE_KEYS:
            return f"{path}.{key} 是不支持的样式字段或值"
        rule = TEXT_STYLE_KEYS[key]
        if rule == "number":
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                return f"{path}.{key} 必须是数字"
            low, high = _TEXT_NUMBER_BOUNDS[key]
            if not low <= value <= high:
                return f"{path}.{key} 必须在 {low}–{high} 之间"
        elif rule.startswith("enum:"):
            allowed = rule[5:].split("|")
            if str(value) not in allowed:
                return f"{path}.{key} 取值无效"
        elif rule == "color":
            if not isinstance(value, str) or not _COLOR_RE.match(value):
                return f"{path}.{key} 不是有效颜色"
    return ""


def _slot_field_issues(component: dict, issues: list[dict]) -> bool:
    """逐槽收集字段问题；返回 False 表示槽位集合本身不可用（数组级错误已记）。"""
    slots = component.get("dataSlots")
    if slots is not None and not isinstance(slots, list):
        issues.append({"code": "SLOT_FIELDS_INVALID", "path": "dataSlots",
                       "message": "数据槽位必须为数组"})
        return False
    slots = slots or []
    if len(slots) > 100:
        issues.append({"code": "SLOT_FIELDS_INVALID", "path": "dataSlots",
                       "message": "数据槽位必须为最多 100 项的数组"})
        return False
    ids: set[str] = set()
    for idx, slot in enumerate(slots):
        where = f"dataSlots[{idx}]"
        if not isinstance(slot, dict) or not isinstance(slot.get("id"), str) or not SLOT_ID_RE.match(slot["id"]):
            issues.append({"code": "SLOT_FIELDS_INVALID", "path": f"{where}.id",
                           "message": "槽位 ID 必须唯一，使用字母开头的字母、数字或下划线"})
            continue
        if slot["id"] in ids:
            issues.append({"code": "SLOT_FIELDS_INVALID", "path": f"{where}.id",
                           "message": "槽位 ID 必须唯一，使用字母开头的字母、数字或下划线"})
            continue
        ids.add(slot["id"])
        if not isinstance(slot.get("label"), str) or not slot["label"].strip() or slot.get("shape") not in SLOT_SHAPES:
            issues.append({"code": "SLOT_FIELDS_INVALID", "path": f"{where}.label",
                           "message": "槽位名称或类型无效"})
        if slot.get("valueType") != slot_value_type(slot["shape"]):
            issues.append({"code": "SLOT_FIELDS_INVALID", "path": f"{where}.valueType",
                           "message": "槽位数据角色与类型不一致"})
        if slot.get("format") not in {"text", "number", "integer", "percent"}:
            issues.append({"code": "SLOT_FIELDS_INVALID", "path": f"{where}.format",
                           "message": "槽位格式无效"})
        precision = slot.get("precision")
        if not isinstance(precision, int) or isinstance(precision, bool) or not 0 <= precision <= 6:
            issues.append({"code": "SLOT_FIELDS_INVALID", "path": f"{where}.precision",
                           "message": "槽位精度无效"})
        if not isinstance(slot.get("unit"), str):
            issues.append({"code": "SLOT_FIELDS_INVALID", "path": f"{where}.unit",
                           "message": "槽位单位或必填标记无效",
                           "expected": "unit 必须是字符串（可为空串）", "actualType": type(slot.get("unit")).__name__})
        if not isinstance(slot.get("required"), bool):
            issues.append({"code": "SLOT_FIELDS_INVALID", "path": f"{where}.required",
                           "message": "槽位单位或必填标记无效",
                           "expected": "required 必须是布尔值", "actualType": type(slot.get("required")).__name__})
    return True


def _incompatible_reference(slot: dict, target_type: str) -> str | None:
    if target_type == "chart-title":
        # C（20261225）：图表标题是标量位（数值/文本槽位均可），rows 不行——
        # 与内嵌 {{slots.x}} 标记（chart_title_fields）同一合法边界。
        return "图表标题只能引用数值或文本槽位" if slot.get("valueType") == "rows" else None
    if target_type == "text":
        return "文本只能引用数值或文本槽位" if slot.get("valueType") == "rows" else None
    if target_type == "table":
        return "表格只能引用数据集槽位" if slot.get("valueType") != "rows" else None
    if slot.get("shape") == "table":
        return None
    family, slot_family = chart_family(target_type), chart_family(slot.get("shape") or "")
    shared = {"trend", "share", "radar"}
    if family == slot_family or (family in shared and slot_family in shared):
        return None
    return "槽位与展示位置的数据类型或角色不兼容：" + str(slot.get("label") or "")


def compatible_display_positions(slot: dict, component: dict,
                                 occupied_keys: set[str] | None = None) -> tuple[list[dict], dict]:
    """G1 共用纯判断：某槽位在**当前候选**上可绑定的展示位置（校验与推荐同源）。

    语义与既有 check_slot_contract 接受规则完全一致（不重新定义可接受组合）：
    - 文本位置只接受非 rows 槽位；表格位置只接受 rows 槽位；
    - 图表位置：table 形槽位沿用现行可接受语义；其余按 chart family/
      trend|share|radar 互认判断。
    排除 ``occupied_keys``（其他引用已占用的位置键）。先过滤再稳定排序截断，
    返回 (前 8 个 {path,slot,targetType}, 元数据{total,truncated,filteredOut})。
    """
    occupied_keys = occupied_keys or set()
    compatible: list[dict] = []
    filtered_out = 0
    for t in display_targets(component):
        key = t["key"]
        ttype = t["type"]
        if key in occupied_keys or _incompatible_reference(slot, ttype):
            filtered_out += 1
            continue
        compatible.append({"path": list(t["path"]), "slot": t["slot"], "targetType": ttype})
    compatible.sort(key=lambda s: (len(s["path"]), s["slot"], s["targetType"],
                                   "/".join(s["path"])))
    total = len(compatible)
    truncated = total > 8
    return compatible[:8], {"total": total, "truncated": truncated,
                            "filteredOut": filtered_out}


def slot_contract_issues(component: dict) -> list[dict]:
    """G1：数据槽位与展示引用的结构化问题集（check_slot_contract 的机器可读形态）。

    每个 issue：{code, path, message[, slotId, actual, expected, actualType,
    suggestions, suggestionsTotal, suggestionsTruncated, suggestionsFilteredOut,
    suggestionsReason]}。显式引用定位到 ``slotReferences[i]`` 并回传实际提交的
    path/slot；文本内嵌引用定位到原始文本块字段；不伪造数组下标。推荐位置由
    compatible_display_positions 与校验同源给出（未知槽位不推荐）。
    """
    issues: list[dict] = []
    if not _slot_field_issues(component, issues):
        return issues
    explicit = list(_explicit_slot_references(component, issues))
    inline = list(_inline_slot_references(component))
    explicit_keys = {_reference_key(ref) for _, ref in explicit}
    refs = explicit + [(None, ref) for ref in inline if _reference_key(ref) not in explicit_keys]
    # 即使内嵌标记在合并结果里被覆盖，修复建议也不能把该文本块当空位。
    occupancy = Counter(_reference_key(ref) for _, ref in explicit)
    occupancy.update(_reference_key(ref) for ref in inline)
    slots = {s["id"]: s for s in component.get("dataSlots") or []
             if isinstance(s, dict) and isinstance(s.get("id"), str)}
    targets = {t["key"]: t for t in display_targets(component)}
    seen_positions: set[str] = set()
    seen_codes: set[tuple] = set()

    def add(issue: dict) -> None:
        mark = (issue.get("code"), issue.get("path"), issue.get("message"))
        if mark in seen_codes:
            return  # 同一问题以 ID/下标两种形式重复出现时不挤占其他独立问题
        seen_codes.add(mark)
        issues.append(issue)

    def recommend(slot: dict, ref_key: str) -> tuple[list[dict], dict]:
        occupied = {key for key, count in occupancy.items() if key != ref_key or count > 1}
        return compatible_display_positions(slot, component, occupied)

    for where, entry, field in chart_title_fields(component):
        for match in CHART_TITLE_TOKEN_RE.finditer(entry[field]):
            slot_id = match.group(1)
            slot = slots.get(slot_id)
            if slot is None:
                add({"code": "SLOT_NOT_FOUND", "path": where, "slotId": slot_id,
                     "message": f"图表标题引用了不存在的槽位：{slot_id}"})
            elif slot.get("valueType") not in {"number", "string"}:
                add({"code": "ROLE_INCOMPATIBLE", "path": where, "slotId": slot_id,
                     "message": "图表标题只能引用数值或文本槽位"})

    for idx, ref in refs:
        ref_key = _reference_key(ref)
        where = f"slotReferences[{idx}]" if idx is not None else _token_field_path(component, ref)
        slot = slots.get(ref["slotId"])
        if slot is None:
            add({"code": "SLOT_NOT_FOUND", "path": where, "slotId": ref.get("slotId"),
                 "message": "展示引用了不存在的槽位：" + str(ref.get("slotId")),
                 "suggestions": [], "suggestionsTotal": 0, "suggestionsTruncated": False,
                 "suggestionsReason": "槽位不存在，无法推荐位置"})
            continue
        target = targets.get(ref_key)
        if target is None:
            suggestions, meta = recommend(slot, ref_key)
            available = "；".join(_reference_key(s) for s in suggestions) or "（没有兼容且空闲的位置）"
            issue = {"code": "POSITION_INVALID", "path": where, "slotId": ref.get("slotId"),
                     "actual": {"path": list(ref.get("path") or []),
                                "slot": ref.get("slot"),
                                "pathMissing": not _id_path_exists(component, ref.get("path") or [])},
                     "expected": "(path,slot) 必须是本组件当前候选的可用展示位置",
                     "message": ("槽位展示位置已失效：" + str(ref.get("slotId"))
                                 + "——引用的 (path,slot) 组合必须是本组件的可用展示位置之一；当前可用："
                                 + available),
                     "suggestions": suggestions, "suggestionsTotal": meta["total"],
                     "suggestionsTruncated": meta["truncated"],
                     "suggestionsFilteredOut": meta["filteredOut"]}
            if not suggestions:
                issue["suggestionsReason"] = "其他引用已占用全部兼容位置，或当前候选无兼容展示位置"
            add(issue)
            continue
        incompatible = _incompatible_reference(slot, target["type"])
        if incompatible:
            suggestions, meta = recommend(slot, ref_key)
            issue = {"code": "ROLE_INCOMPATIBLE", "path": where, "slotId": ref.get("slotId"),
                     "actual": {"path": list(ref.get("path") or []), "slot": ref.get("slot"),
                                "positionType": target["type"]},
                     "expected": f"位置 {target['type']} 的数据角色契约",
                     "message": incompatible,
                     "suggestions": suggestions, "suggestionsTotal": meta["total"],
                     "suggestionsTruncated": meta["truncated"],
                     "suggestionsFilteredOut": meta["filteredOut"]}
            if not suggestions:
                issue["suggestionsReason"] = "其他引用已占用全部兼容位置，或当前候选无兼容展示位置"
            add(issue)
            continue
        if not ref.get("textToken"):
            if target["key"] in seen_positions:
                add({"code": "DUPLICATE_POSITION", "path": where, "slotId": ref.get("slotId"),
                     "message": "同一展示位置不能重复绑定多个槽位"})
                continue
            seen_positions.add(target["key"])
            if target["type"] == "text" and any(
                r.get("textToken") and _reference_key(r) == ref_key for _, r in refs
            ):
                add({"code": "TEXT_BLOCK_MIXED", "path": where, "slotId": ref.get("slotId"),
                     "message": "文本块不能同时使用整块绑定与内嵌槽位标记"})
    return issues


def _id_path_exists(component: dict, path: list) -> bool:
    """按 ID 路径核对子项是否存在（区分「位置不存在」与「类型写错」）。"""
    return component_at_path(component, list(path)) is not None


def _token_field_path(component: dict, ref: dict) -> str:
    """把文本内嵌标记定位到原始文本块字段（不伪造数组下标）。"""
    import json as _json
    for item in text_blocks(component):
        key = _json.dumps([item["path"], f"text:{item['block']['id']}"], ensure_ascii=False)
        if key == _json.dumps([ref.get("path") or [], ref.get("slot")], ensure_ascii=False) \
                and ref.get("slotId") in (item["block"].get("content") or ""):
            return _field_path_of_block(component, item)
    return "text.blocks"


def _field_path_of_block(component: dict, item: dict) -> str:
    """ID 路径 + 块 → 真实字段路径（根：text.blocks[j].content；
    嵌套：custom.items[i].text.blocks[j].content）。"""
    segs = []
    node = component
    for child_id in item["path"]:
        items = (node.get("custom") or {}).get("items") or []
        for i, ch in enumerate(items):
            if ch.get("id") == child_id:
                segs.append(f"custom.items[{i}]" if not segs else f"items[{i}]")
                node = ch
                break
    blocks = ((node.get("text") or {}).get("blocks") or [])
    block = item["block"]
    prefix = ".".join(segs)
    for j, b in enumerate(blocks):
        if b is block or b.get("id") == block.get("id"):
            tail = f"text.blocks[{j}].content"
            return f"{prefix}.{tail}" if prefix else tail
    tail = "text.blocks.content"
    return f"{prefix}.{tail}" if prefix else tail


def _custom_overflow_issue(custom: dict, path: str) -> dict | None:
    if "overflow" not in custom or custom["overflow"] in CUSTOM_OVERFLOW:
        return None
    path += ".overflow"
    return {"code": "STRUCTURE_INVALID", "path": path, "actual": custom["overflow"],
            "allowed": list(CUSTOM_OVERFLOW), "expected": " 或 ".join(CUSTOM_OVERFLOW),
            "message": f"{path} 必须为 {' 或 '.join(CUSTOM_OVERFLOW)}"}


@lru_cache(maxsize=1)
def _table_text_style_rules() -> dict:
    # The renderer consumes this same JSON literal in validateTextStyle.
    source = Path(__file__).resolve().parents[3] / "frontend" / "text-components.js"
    literal = source.read_text(encoding="utf-8").split("const TEXT_STYLE_CONTRACT = ", 1)[1]
    return json.JSONDecoder().raw_decode(literal)[0]


@lru_cache(maxsize=None)
def _table_rule(name: str):
    source = Path(__file__).resolve().parents[3] / "frontend" / "data-components.js"
    literal = source.read_text(encoding="utf-8").split(f"const {name} = ", 1)[1]
    return json.JSONDecoder().raw_decode(literal)[0]


def table_text_fields(col: dict):
    """Yield (relative path, row key) consumed by an ordinary or composed text cell."""
    if 'cellParts' not in col:
        yield 'key', col.get('key')
    elif isinstance(col['cellParts'], list):
        key = _table_rule('TABLE_CELL_PARTS')['field']
        for i, part in enumerate(col['cellParts']):
            if isinstance(part, dict) and isinstance(part.get(key), str):
                yield f'cellParts[{i}].{key}', part[key]


def _cell_parts_issues(col, path):
    r = _table_rule('TABLE_CELL_PARTS')
    parts = col['cellParts']
    if (col.get('format', 'text') != r['format'] or not isinstance(parts, list)
            or not 1 <= len(parts) <= r['maxParts']):
        yield _table_issue(path, parts, f"需要 format={r['format']} 且为 1–{r['maxParts']} 段的数组")
        return
    for i, p in enumerate(parts):
        if not isinstance(p, dict) or len(p) != 1 or not set(p) <= {r['field'], r['literal']}:
            yield _table_issue(f'{path}[{i}]', p, f"只能提供一个字符串 {r['field']} 或 {r['literal']}")
            return
        k, value = next(iter(p.items()))
        limit = r['maxField'] if k == r['field'] else r['maxLiteral']
        if not isinstance(value, str) or len(value) > limit or (k == r['field'] and not value.strip()):
            yield _table_issue(f'{path}[{i}].{k}', value, f'必须为最多 {limit} 字符的字符串，字段名不得为空白')
            return
    if not any(table_text_fields(col)):
        yield _table_issue(path, parts, f"至少需要一个 {r['field']}")


def _width_bounds(swatch: bool) -> tuple[int, int]:
    rules = _table_rule("TABLE_COLUMN_WIDTH")
    return rules["swatchMin" if swatch else "min"], rules["max"]


def _width_expected(lo: int, hi: int) -> str:
    return f"{lo}–{hi} 的整数（px）"


def _column_width_issue(column: dict, path: str) -> dict | None:
    if "width" not in column:
        return None
    width = column["width"]
    lo, hi = _width_bounds(column.get("format") == "swatch")
    if type(width) in (int, float) and lo <= width <= hi and width == int(width):
        return None
    expected = _width_expected(lo, hi)
    return {"code": "TABLE_COLUMN_WIDTH_INVALID", "path": path, "actual": width,
            "expected": expected, "message": f"{path} 列宽必须为 {expected}"}


def _table_style_issues(table: dict, path: str, fields=("headerStyle", "cellStyle")) -> Iterator[dict]:
    for field in fields:
        if field not in table:
            continue
        style = table[field]
        parent = f"{path}.{field}"
        if not isinstance(style, dict):
            yield {"code": "TABLE_STYLE_INVALID", "path": parent, "actual": style,
                   "expected": "样式对象", "message": f"{parent} 必须是样式对象"}
            continue
        rules = _table_text_style_rules()
        for key, value in sorted(style.items()):
            spec = rules.get(key)
            issue_path = f"{parent}.{key}"
            if spec is None:
                allowed = sorted(rules)
                yield {"code": "TABLE_STYLE_INVALID", "path": issue_path, "actual": value,
                       "allowed": allowed, "expected": "支持的样式字段",
                       "message": f"{issue_path} 不是支持的样式字段（{'/'.join(allowed)}）。"
                                  + TABLE_BORDER_CONSTRAINT}
                continue
            rule = rules[spec["sameAs"]] if "sameAs" in spec else spec
            if "range" in rule:
                lo, hi = rule["range"]
                valid = type(value) in (int, float) and lo <= value <= hi
                expected = f"{lo}–{hi} 的数值"
            elif "enum" in rule:
                valid = type(value) in (str, int, float) and value in rule["enum"]
                expected = " 或 ".join(map(str, rule["enum"]))
            else:
                valid = isinstance(value, str) and re.fullmatch(rule["pattern"], value) is not None
                expected = "十六进制颜色或 transparent"
            if not valid:
                yield {"code": "TABLE_STYLE_INVALID", "path": issue_path, "actual": value,
                       "expected": expected, "message": f"{issue_path} 必须为 {expected}",
                       **({"allowed": rule["enum"]} if "enum" in rule else {})}


def _table_example():
    rule = _table_rule('TABLE_SWATCH')
    return {'columns': [{'id': 'status', 'key': 'status', 'title': '状态', 'format': rule['format'],
                         'width': 24, 'swatch': {'size': rule['size']['default'], 'colorField': rule['colorField']}}],
            'rows': [{rule['colorField']: '#7894AA'}]}


def _border_value_is_valid(value, rule):
    if "range" in rule:
        lo, hi = rule["range"]
        return type(value) in (int, float) and lo <= value <= hi
    if "enum" in rule:
        return isinstance(value, str) and value in rule["enum"]
    return isinstance(value, str) and re.fullmatch(rule["pattern"], value) is not None


def query_field_capability(target, value, unit):
    """Query one representation, never infer feasibility of the user's overall goal."""
    target = target if isinstance(target, dict) else {}
    kind, field = target.get('componentType'), target.get('field')
    if isinstance(kind, str) and isinstance(field, str):
        field = re.sub(r'\[\d+\]', '[]', field.removeprefix(kind + '.'))
    fact = dict(status='unknown', field=field, min=None, max=None, unit=None, example=None,
                reason='未登记此组件字段，或字段上下文不足')
    if kind == 'custom' and field == 'overflow':
        return dict(fact, status='unknown' if unit not in ('', None) or value is None else
                    'supported' if value in CUSTOM_OVERFLOW else 'limited', allowed=list(CUSTOM_OVERFLOW),
                    example={'overflow': CUSTOM_OVERFLOW[0]}, reason='允许 ' + '|'.join(CUSTOM_OVERFLOW))
    if kind != 'table':
        return fact
    border_rules = _table_rule("TABLE_BORDER_STYLE")
    if field in ('borderColor', 'cellStyle.borderColor', 'headerStyle.borderColor'):
        alternative = ({"borderStyle": {"color": value}}
                       if _border_value_is_valid(value, border_rules["color"]) else None)
        return dict(fact, status='limited' if unit == 'color' and isinstance(value, str) and value.strip() else 'unknown',
                    unit='color', alternative=alternative, example={'borderStyle': {'color': '#354D8B'}},
                    reason='该字段位置不参与渲染。' + TABLE_BORDER_CONSTRAINT)
    if field == 'bordered':
        if unit == 'color' and _border_value_is_valid(value, border_rules["color"]):
            return dict(fact, status='limited', alternative={"borderStyle": {"color": value}},
                        example={'bordered': True}, reason=TABLE_BORDER_CONSTRAINT)
        return dict(fact, status='unknown' if value is None or unit not in ('', None, 'boolean') else
                    'supported' if type(value) is bool else 'limited',
                    example={'bordered': True}, reason=TABLE_BORDER_CONSTRAINT)
    if isinstance(field, str) and field.startswith('borderStyle.'):
        key = field.split('.', 1)[1]
        rule = border_rules.get(key)
        if rule is None:
            return fact
        wanted_unit = rule.get("unit")
        valid_unit = unit == wanted_unit or (wanted_unit is None and unit == "")
        valid = _border_value_is_valid(value, rule)
        bounds = rule.get("range", [None, None])
        return dict(fact, status='unknown' if value is None or not valid_unit else
                    'supported' if valid else 'limited', unit=wanted_unit,
                    min=bounds[0], max=bounds[1], allowed=rule.get("enum"),
                    example={"borderStyle": {key: value if valid else rule['default']}},
                    reason=TABLE_BORDER_CONSTRAINT)
    fmt = target.get('columnFormat')
    if field in ('columns[].swatch.colorField', 'columns[].swatch.labelField') and fmt == 'swatch':
        example = _table_example()
        key = field.rsplit('.', 1)[1]
        valid = isinstance(value, str) and bool(value.strip())
        name = value if valid else _table_rule('TABLE_SWATCH')[key]
        example['columns'][0]['swatch'][key] = name
        example['rows'][0][name] = '#7894AA' if key == 'colorField' else '示例'
        return dict(fact, status='unknown' if unit not in (None, '') or value is None else 'supported' if valid else 'limited',
                    reason='非空行字段名；颜色值须为 #RRGGBB', example=example)
    if field not in ('columns[].width', 'columns[].swatch.size') or fmt not in _table_rule('TABLE_FORMATS'):
        return fact
    example = _table_example()
    swatch = _table_rule('TABLE_SWATCH')
    size = swatch['size']
    width = field.endswith('.width')
    if width:
        lo, hi = _width_bounds(fmt == swatch['format'])
        expected = _width_expected(lo, hi)
    else:
        lo, hi = size['min'], size['max']
        expected = f"format={swatch['format']}，swatch.size 为 {lo}–{hi} 的数值（{size['unit']}）"
    fact.update(min=lo, max=hi, unit=size['unit'], example=example, reason=expected)
    if value is None or unit != fact['unit']:
        return dict(fact, reason='请提供明确的数值和单位；' + expected)
    if not width and fmt != swatch['format']:
        return dict(fact, status='limited', alternative=example, reason='该表示没有色块；' + expected)
    valid = type(value) in (int, float) and lo <= value <= hi and (not width or int(value) == value)
    if width and fmt != swatch['format']:
        # Give a valid ordinary column; the optional alternative is a different representation.
        col = example['columns'][0]
        col.update(format=fmt, width=value if valid else lo)
        del col['swatch']
        if type(value) in (int, float) and _width_bounds(True)[0] <= value < lo and int(value) == value:
            alternate = _table_example()
            alternate['columns'][0]['width'] = value
            fact.update(alternative=alternate, reason=expected + '；若目标是颜色标记，可选择 swatch 表示。')
    elif valid:
        if width:
            example['columns'][0]['width'] = value
        else:
            example['columns'][0]['swatch']['size'] = value
    return dict(fact, status='supported' if valid else 'limited')


def _table_issue(path, value, expected):
    return dict(code='TABLE_FIELD_INVALID', path=path, actual=value, expected=expected,
                message=f'{path}：{expected}')


def _by_identity(items, key='id'):
    return {x[key]: x for x in items if isinstance(x, dict) and isinstance(x.get(key), str)} if isinstance(items, list) else {}


def _ignored_field_issues(node, previous, path, fields):
    for field in fields:
        if field in node and (field not in previous or json.dumps(node[field], sort_keys=True) !=
                              json.dumps(previous[field], sort_keys=True)):
            yield _table_issue(f'{path}.{field}', node[field], '此字段不参与渲染。' + TABLE_BORDER_CONSTRAINT)


def _table_field_issues(table, previous, path):
    if not isinstance(table, dict):
        yield _table_issue(path, table, '表格配置必须是对象')
        return
    previous = previous if isinstance(previous, dict) else {}
    yield from _ignored_field_issues(table, previous, path, ('borderColor', 'renderHint'))
    yield from _table_style_issues(table, path)
    if 'bordered' in table and type(table['bordered']) is not bool:
        yield _table_issue(path + '.bordered', table['bordered'], TABLE_BORDER_CONSTRAINT)
    if 'borderStyle' in table:
        border = table["borderStyle"]
        if not isinstance(border, dict):
            yield _table_issue(path + '.borderStyle', border, TABLE_BORDER_CONSTRAINT)
        else:
            rules = _table_rule("TABLE_BORDER_STYLE")
            for key, value in border.items():
                if key not in rules or not _border_value_is_valid(value, rules[key]):
                    yield _table_issue(f'{path}.borderStyle.{key}', value, TABLE_BORDER_CONSTRAINT)
    rows = table.get('rows', [])
    if not isinstance(rows, list) or len(rows) > 1000:
        yield _table_issue(path + '.rows', rows, '最多 1000 行的数据数组')
    columns = table.get('columns')
    if not isinstance(columns, list) or len(columns) > 50:
        yield _table_issue(path + '.columns', columns, '最多 50 项的列数组')
        return
    old = _by_identity(previous.get('columns'))
    rule = _table_rule('TABLE_SWATCH')
    formats = _table_rule('TABLE_FORMATS')
    for i, col in enumerate(columns):
        p = f'{path}.columns[{i}]'
        if not isinstance(col, dict):
            yield _table_issue(p, col, '必须是列配置对象')
            continue
        yield from _ignored_field_issues(col, old.get(str(col.get('id')), {}), p, ('renderHint',))
        yield from _table_style_issues(col, p, ('style', 'headerStyle'))
        if issue := _column_width_issue(col, p + '.width'):
            yield issue
        fmt = col.get('format', 'text')
        if 'cellParts' in col:
            yield from _cell_parts_issues(col, p + '.cellParts')
        if fmt not in formats:
            yield _table_issue(p + '.format', fmt, '允许 ' + '|'.join(formats))
        if fmt != rule['format']:
            if 'swatch' in col:
                yield _table_issue(p + '.swatch', col['swatch'], '需要 format=swatch')
            continue
        sw = col.get('swatch')
        if not isinstance(sw, dict):
            yield _table_issue(p + '.swatch', sw, '色块列必须携带 swatch 配置对象')
            continue
        size = rule['size']
        for k, v in sw.items():
            if k == 'size':
                if type(v) not in (int, float) or not size['min'] <= v <= size['max']:
                    yield _table_issue(p + '.swatch.size', v, f"必须为 {size['min']}–{size['max']} 的数值（{size['unit']}）")
            elif k in ('colorField', 'labelField'):
                if not isinstance(v, str) or not v.strip():
                    yield _table_issue(f'{p}.swatch.{k}', v, '必须是非空行字段名')
            else:
                yield _table_issue(f'{p}.swatch.{k}', v, '只接受 size/colorField/labelField')


def _preflight_field_issues(component: dict, prefix: str = "", depth: int = 0, previous=None) -> Iterator[dict]:
    previous = previous if isinstance(previous, dict) and previous.get('type') == component.get('type') else {}
    if component.get('type') == 'table' and 'table' in component:
        yield from _table_field_issues(component['table'], previous.get('table'), prefix + 'table')
    custom = component.get("custom")
    if component.get("type") != "custom" or depth >= 3 or not isinstance(custom, dict):
        return
    path = prefix + "custom"
    if issue := _custom_overflow_issue(custom, path):
        yield issue
    items = custom.get("items")
    if isinstance(items, list) and len(items) <= 50:
        old = _by_identity((previous.get('custom') or {}).get('items'))
        for i, item in enumerate(items):
            if isinstance(item, dict):
                yield from _preflight_field_issues(item, f"{path}.items[{i}].", depth + 1, old.get(str(item.get('id'))))


def structure_field_issues(component: dict, *, validate_root_text: bool = False, previous=None) -> list[dict]:
    """G1：文本块/样式/子项标题等结构字段问题（复用既有校验器，单一定义）。

    A（20261226）：custom 容器改走结构化核心（LAYOUT_OVERLAP 等稳定子类型、
    冲突双方坐标与网格），文本类问题保持字符串投影。
    """
    issues: list[dict] = []
    messages: list[str] = []
    if component.get("type") == "text" or validate_root_text:
        messages.append(_validate_text_config(component.get("text"), "text"))
    for nested_text, nested_path in _iter_nested_text(component):
        messages.append(_validate_text_config(nested_text, nested_path))
    if component.get("type") == "custom":
        issues.extend(_custom_structure_issues(component.get("custom"), "custom",
                                               check_overflow=False))
    for message in messages:
        if not message:
            continue
        token = message.split(" ", 1)[0]
        path = token if re.match(r"^[\w.\[\]-]+$", token) else "$"
        issues.append({"code": "STRUCTURE_INVALID", "path": path, "message": message,
                       "expected": message})
    issues.extend(_preflight_field_issues(component, previous=previous))
    return list({(issue["path"], issue["message"]): issue for issue in issues}.values())


def component_contract_issues(component: dict) -> list[dict]:
    """G1 统一入口：槽位/引用问题 + 结构字段问题（同一判断，机器可读）。"""
    return slot_contract_issues(component) + structure_field_issues(component)


def check_slot_contract(component: dict) -> str:
    """校验 dataSlots 与 slotReferences（旧字符串接口：由结构化问题投影，单一定义）。"""
    issues = slot_contract_issues(component)
    return issues[0]["message"] if issues else ""


# --------------------------------------------------------------------------
# 绑定对账（A1）：存量 dataBindings 是服务端拥有的只读数据。
# --------------------------------------------------------------------------

#: 依赖影响状态（任务书 A1.3）
IMPACT_PRESERVED = "PRESERVED"
IMPACT_UNUSED_RETAINED = "UNUSED_RETAINED"
IMPACT_REQUIRES_REBIND = "REQUIRES_REBIND"
IMPACT_DANGLING = "DANGLING_REFERENCE"
IMPACT_WRITE_FORBIDDEN = "BINDING_WRITE_FORBIDDEN"

_SEMANTIC_KEYS = ("semanticKey", "metricCode", "dimension", "role", "timeSemantic", "contractRevision")


def _binding_owners(component: dict) -> list[tuple[list, Any]]:
    """收集根组件与嵌套子项（custom.items 多层）携带的 dataBindings。"""
    owners: list[tuple[list, Any]] = [([], component.get("dataBindings"))]
    items = (component.get("custom") or {}).get("items") or []

    def _walk(node: dict, path: list) -> None:
        for child in node.get("items") or []:
            if not isinstance(child, dict):
                continue
            child_path = [*path, child.get("id", "")]
            if "dataBindings" in child:
                owners.append((child_path, child.get("dataBindings")))
            _walk(child.get("custom") or {}, child_path)

    _walk({"items": items}, [])
    return owners


def _binding_fingerprint(bindings: Any) -> str | None:
    if not isinstance(bindings, dict):
        return None
    parts: list[str] = []
    # A5/复审第五轮：绑定版本号参与指纹——只改 version 也是绑定写入。
    parts.append(f"version={bindings.get('version')}")
    for i, inp in enumerate(bindings.get("inputs") or []):
        if not isinstance(inp, dict):
            continue
        parts.append(f"inputs[{i}].id={inp.get('id')}")
        parts.append(f"inputs[{i}].catalogId={inp.get('catalogId')}")
        parts.append(f"inputs[{i}].query={json.dumps(inp.get('query'), ensure_ascii=False, sort_keys=True)}")
    for j, tgt in enumerate(bindings.get("targets") or []):
        if not isinstance(tgt, dict):
            continue
        parts.append("targets[%d].%s" % (
            j, json.dumps({k: tgt.get(k) for k in
                           ("path", "slot", "slotId", "targetType", "inputId", "mapping",
                            "semanticKey", "metricCode")},
                          ensure_ascii=False, sort_keys=True)))
    return json.dumps(sorted(parts), ensure_ascii=False)


def _binding_key_paths(component: dict) -> set:
    """显式声明了 dataBindings **键** 的 owner 路径（含值为 null 的显式置空）。"""
    keys = set()
    if "dataBindings" in component:
        keys.add(json.dumps([]))
    items = (component.get("custom") or {}).get("items") or []

    def _walk(node: dict, path: list) -> None:
        for child in node.get("items") or []:
            if not isinstance(child, dict):
                continue
            child_path = [*path, child.get("id", "")]
            if "dataBindings" in child:
                keys.add(json.dumps(child_path))
            _walk(child.get("custom") or {}, child_path)

    _walk({"items": items}, [])
    return keys


def _child_still_present(component: dict, path: list) -> bool:
    """检查给定子项路径（如 ["c-1"]）在候选中是否仍然存在。"""
    current = component
    for step in path:
        items = (current.get("custom") or {}).get("items") or []
        found = next((item for item in items
                      if isinstance(item, dict) and item.get("id") == step), None)
        if found is None:
            return False
        current = found
    return True


def _owner_label(path: list) -> str:
    return "$" if not path else "custom.items[" + "][".join(
        [str(p) for p in path[:-1]] + [f"id={path[-1]}"]) + "]"


def _refs_by_slot(component: dict) -> dict[str, list[str]]:
    """按槽位聚合展示引用位置键（显式引用 + 文本内嵌标记）。"""
    grouped: dict[str, list[str]] = {}
    for ref in slot_references(component):
        slot_id = ref.get("slotId")
        if slot_id:
            grouped.setdefault(slot_id, []).append(json.dumps(
                [ref.get("path") or [], ref.get("slot")], ensure_ascii=False))
    return grouped


def binding_impacts(before: dict, after: dict) -> list[dict]:
    """程序对账：机器可读 dependencyImpacts（A1.3）。

    - 根组件与嵌套子项的存量绑定：候选同值/省略 → PRESERVED；候选缺失该
      字段时由服务端按身份继承（继承也是 PRESERVED 语义）。
    - 展示引用变化：共享引用删除保留其他使用者；删除最后一处引用保留
      槽位与底层查询（UNUSED_RETAINED）；角色不再匹配的旧绑定保持原身份
      （REQUIRES_REBIND 交由数据配置处理）。
    - 悬空引用与绑定写操作由 validate_component_changes 阻止发布。
    排序按稳定槽位 ID；路径为子项 ID 数组 + 展示位置键。
    """
    impacts: list[dict] = []
    before_refs = _refs_by_slot(before)
    after_refs = _refs_by_slot(after)
    targets = (before.get("dataBindings") or {}).get("targets") or []
    target_by_slot: dict[str, list[dict]] = {}
    for tgt in targets:
        if isinstance(tgt, dict) and tgt.get("slotId"):
            target_by_slot.setdefault(tgt["slotId"], []).append(tgt)

    before_slots = {s.get("id"): s for s in before.get("dataSlots") or [] if isinstance(s, dict)}
    after_slots = {s.get("id"): s for s in after.get("dataSlots") or [] if isinstance(s, dict)}

    def _semantic_change(slot_id: str) -> str | None:
        b, a = before_slots.get(slot_id), after_slots.get(slot_id)
        if not isinstance(b, dict) or not isinstance(a, dict):
            return None
        for key in _SEMANTIC_KEYS:
            old_value, new_value = b.get(key), a.get(key)
            if old_value != new_value and (old_value is not None or new_value is not None):
                return f"{key}: {old_value!r} → {new_value!r}"
        return None

    for slot_id in sorted(set(before_refs) | set(after_refs)):
        drift = _semantic_change(slot_id)
        if drift:
            # A1.5：同 ID 槽位语义变化不得报 PRESERVED——旧绑定身份不再指向同一语义。
            impacts.append({
                "slotId": slot_id, "kind": IMPACT_REQUIRES_REBIND,
                "affectedTargetPaths": [json.dumps([[], "chart"], ensure_ascii=False)],
                "inputId": (target_by_slot.get(slot_id) or [{}])[0].get("inputId"),
                "severity": "error",
                "reason": f"同 ID 槽位语义发生变化（{drift}）——旧绑定指向的语义已漂移",
                "action": "拒绝发布；请新建槽位承载新语义并保留旧槽位与绑定身份",
            })
            continue
        before_keys, after_keys = before_refs.get(slot_id, []), after_refs.get(slot_id, [])
        bound = slot_id in target_by_slot
        semantic = sorted({str(t.get(k)) for t in target_by_slot.get(slot_id, [])
                           for k in _SEMANTIC_KEYS if t.get(k)})
        semantic_note = ("语义元数据：" + ",".join(semantic)) if semantic else \
            "存量未登记语义元数据（semanticKey/metricCode），按已知事实兼容保留"
        if after_keys == before_keys:
            if before_keys and bound:
                impacts.append({
                    "slotId": slot_id, "kind": IMPACT_PRESERVED,
                    "affectedTargetPaths": [json.dumps([json.loads(k)[0], json.loads(k)[1]],
                                                       ensure_ascii=False) for k in before_keys],
                    "inputId": (target_by_slot.get(slot_id) or [{}])[0].get("inputId"),
                    "severity": "info", "reason": f"展示引用与绑定均未变化；{semantic_note}",
                    "action": "保留槽位身份、底层查询与映射"})
            continue
        if len(after_keys) < len(before_keys):
            removed = [k for k in before_keys if k not in after_keys]
            if after_keys and bound:
                impacts.append({
                    "slotId": slot_id, "kind": IMPACT_PRESERVED,
                    "affectedTargetPaths": removed,
                    "inputId": (target_by_slot.get(slot_id) or [{}])[0].get("inputId"),
                    "severity": "info",
                    "reason": f"共享槽位删除其中 {len(removed)} 处引用，其他使用者与底层查询原样可用；{semantic_note}",
                    "action": "保留其余引用与绑定"})
            elif bound:
                impacts.append({
                    "slotId": slot_id, "kind": IMPACT_UNUSED_RETAINED,
                    "affectedTargetPaths": removed,
                    "inputId": (target_by_slot.get(slot_id) or [{}])[0].get("inputId"),
                    "severity": "info",
                    "reason": f"最后一处展示引用被删除；槽位与底层查询按服务端规则保留；{semantic_note}",
                    "action": "保留槽位与查询，等待重新绑定或人工处理"})
    # 嵌套子项绑定与根绑定对账（路径以 JSON 键索引，稳定且可哈希）
    def _owners_map(component: dict) -> dict:
        return {json.dumps(path): bindings for path, bindings in _binding_owners(component)}

    before_owners = _owners_map(before)
    after_owners = _owners_map(after)
    for path_key, before_bindings in before_owners.items():
        if not isinstance(before_bindings, dict):
            continue
        path = json.loads(path_key)
        label = _owner_label(path)
        after_bindings = after_owners.get(path_key)
        if after_bindings is None:
            impacts.append({
                "slotId": "dataBindings", "kind": IMPACT_PRESERVED,
                "affectedTargetPaths": [label + ".dataBindings"],
                "inputId": ((before_bindings.get("inputs") or [{}])[0].get("id")
                            if isinstance(before_bindings, dict) else None),
                "severity": "info",
                "reason": f"{label} 的存量绑定是服务端拥有的只读数据，候选未携带时按身份继承",
                "action": "服务端继承基线绑定"})
            continue
        if _binding_fingerprint(after_bindings) == _binding_fingerprint(before_bindings):
            continue
        impacts.append({
            "slotId": "dataBindings", "kind": IMPACT_WRITE_FORBIDDEN,
            "affectedTargetPaths": [label + ".dataBindings"],
            "inputId": ((before_bindings.get("inputs") or [{}])[0].get("id")
                        if isinstance(before_bindings, dict) else None),
            "severity": "error",
            "reason": f"{label} 的存量绑定被候选修改（inputs/targets 差异）",
            "action": "拒绝发布；绑定由数据配置会话处理"})
    slot_ids = [i["slotId"] for i in impacts]
    ordered = [i for _, i in sorted(zip(slot_ids, impacts), key=lambda pair: pair[0])]
    return ordered


def inherit_bindings(before: dict, after: dict) -> dict:
    """A1.2：候选省略 dataBindings 时从权威基线按身份继承（返回新副本）。

    覆盖根组件与嵌套子项；候选携带同值字段时保留原样。
    """
    result = copy.deepcopy(after)
    if "dataBindings" in before and "dataBindings" not in result:
        result["dataBindings"] = copy.deepcopy(before["dataBindings"])
    before_items = (before.get("custom") or {}).get("items") or []

    def _inherit_items(node_after: dict, items_before: list) -> None:
        for child in node_after.get("items") or []:
            if not isinstance(child, dict):
                continue
            match = next((b for b in items_before
                          if isinstance(b, dict) and b.get("id") == child.get("id")), None)
            if match is None:
                continue
            if "dataBindings" in match and "dataBindings" not in child:
                child["dataBindings"] = copy.deepcopy(match["dataBindings"])
            _inherit_items(child.get("custom") or {}, (match.get("custom") or {}).get("items") or [])

    if "custom" in result:
        _inherit_items(result.get("custom") or {}, before_items)
    return result


def _type_name(value: Any) -> str:
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return type(value).__name__


def deep_diff(before: dict, after: dict, prefix: str = "") -> list[dict]:
    """返回变更路径清单：``[{path, before, after, op}]``。"""
    changes: list[dict] = []
    keys = set(before) | set(after)
    for key in sorted(keys):
        path = f"{prefix}.{key}" if prefix else key
        old, new = before.get(key), after.get(key)
        if key not in before:
            changes.append({"path": path, "op": "add", "before": None, "after": new})
            continue
        if key not in after:
            changes.append({"path": path, "op": "remove", "before": old, "after": None})
            continue
        if isinstance(old, dict) and isinstance(new, dict):
            changes.extend(deep_diff(old, new, path))
        elif old != new:
            changes.append({"path": path, "op": "replace", "before": old, "after": new})
    return changes


def _diff_block_paths(before: dict, after: dict, base: str) -> list[str]:
    """按块 id 对齐的 text.blocks 差异路径。"""
    old_blocks = {b.get("id"): b for b in (before.get("text") or {}).get("blocks") or []}
    new_blocks = {b.get("id"): b for b in (after.get("text") or {}).get("blocks") or []}
    paths: list[str] = []
    for block_id, old in old_blocks.items():
        new = new_blocks.get(block_id)
        if new is None:
            paths.append(f"{base}.blocks[id={block_id}]")
            continue
        for key in set(old) | set(new):
            if old.get(key) != new.get(key):
                if key == "style" and isinstance(old.get(key), dict) and isinstance(new.get(key), dict):
                    for style_key in set(old[key]) | set(new[key]):
                        if old[key].get(style_key) != new[key].get(style_key):
                            paths.append(f"{base}.blocks[id={block_id}].style.{style_key}")
                else:
                    paths.append(f"{base}.blocks[id={block_id}].{key}")
    for block_id in set(new_blocks) - set(old_blocks):
        paths.append(f"{base}.blocks[id={block_id}]")
    return paths


def validate_component_changes(before: dict, after: dict) -> tuple[list[str], list[dict]]:
    """组件编辑校验：返回 (错误列表, 差异路径列表)。

    ``before``/``after`` 均为**目标组件**的完整定义。只保护：
    - 组件 ID（外层卡片身份）
    - layout（外层位置与大小，页面职责）
    其他字段（title、options、text、metrics、table、custom、dataSlots、
    slotReferences、showTitle、showFrame、background 等）均为组件内部
    可编辑内容（01 任务边界 / 07 工具设计 / 本工单 §3.2）。
    """
    errors: list[str] = []
    if not isinstance(after, dict):
        return ["候选必须是目标组件的对象"], []
    # 仅保护外层身份与位置
    if after.get("id") != before.get("id"):
        errors.append("组件 ID（外层卡片身份）不可修改")
    if before.get("layout") != after.get("layout"):
        errors.append("外层 layout（位置与大小）不可由展示设计修改，请使用页面拖拽")

    old_type, new_type = before.get("type"), after.get("type")
    if old_type != new_type:
        # A1：不限制图型互换——只要新旧 type 都在支持的组件类型集合内即可。
        # 数据角色变化时 ReAct 补齐槽位与引用，具体结构问题由试做发现。
        if new_type not in SUPPORTED_COMPONENT_TYPES:
            errors.append(f"目标类型 {new_type} 不在支持的组件类型集合内")
            return errors, deep_diff(before, after)

    # 已知组件模型字段：外层保护（id/layout）之外的未知字段仍拒绝。
    # backgroundImage 是组件背景图的既有模型字段；dataBindings 是服务端
    # 拥有的只读绑定数据（A1），其写操作由绑定对账规则单独拦截。
    # displayDataPlan 是 G2（20261224）新增的版本化共享数据声明
    # （02B §2：数据集/槽位来源随组件定义往返，源行与结论不回写）。
    known_component_fields = {
        "id", "type", "layout", "title", "showTitle", "showFrame", "background",
        "backgroundImage", "dataBindings",
        "text", "options", "metrics", "table", "custom", "image",
        "dataSlots", "slotReferences", "displayDataPlan",
    }
    unknown_keys = (set(after) | set(before)) - known_component_fields
    if unknown_keys:
        errors.append(f"组件包含未知字段：{sorted(unknown_keys)}（整表属性不可由组件候选携带）")

    # ---- A1 绑定对账：存量绑定只读；候选省略时由调用方继承（inherit_bindings）。
    after_owner_map = {json.dumps(path): bindings for path, bindings in _binding_owners(after)}
    after_key_paths = _binding_key_paths(after)
    for path, before_bindings in _binding_owners(before):
        if not isinstance(before_bindings, dict):
            continue
        label = _owner_label(path)
        path_key = json.dumps(path)
        after_bindings = after_owner_map.get(path_key)
        if after_bindings is None:
            if path_key in after_key_paths:
                # 键存在但显式置空（null）是写操作，不是省略——按 A1.2 拒绝。
                errors.append(
                    f"{label} 的 dataBindings 被显式置空（{IMPACT_WRITE_FORBIDDEN}）："
                    "存量绑定是服务端拥有的只读数据；省略该字段才会被继承")
                continue
            # 键不存在：候选省略该字段，由调用方继承。
            continue
        if _binding_fingerprint(after_bindings) != _binding_fingerprint(before_bindings):
            errors.append(
                f"{label} 的 dataBindings 是服务端拥有的只读数据"
                f"（{IMPACT_WRITE_FORBIDDEN}）：存量 inputs/targets 不得由展示候选修改、"
                "置空或删除；如需改变取数请保留原绑定并改用新槽位（REQUIRES_REBIND）")

    # ---- A1 绑定写入：按稳定路径对比基线与候选**两侧**（P1-4 复审）——
    # 新增子项携带绑定、原无绑定子项候选带上绑定，与改写/置空一样拒绝。
    before_owner_map_w = {json.dumps(path): b for path, b in _binding_owners(before)}
    after_owner_map_w = {json.dumps(path): b for path, b in _binding_owners(after)}
    for path_key in sorted(set(before_owner_map_w) | set(after_owner_map_w)):
        path = json.loads(path_key)
        label = _owner_label(path)
        before_bindings = before_owner_map_w.get(path_key)
        before_has = isinstance(before_bindings, dict) and bool(before_bindings)
        after_bindings = after_owner_map_w.get(path_key)
        after_has = isinstance(after_bindings, dict) and bool(after_bindings)
        if not before_has and after_has:
            errors.append(
                f"{label} 的 dataBindings 是服务端拥有的只读数据"
                f"（{IMPACT_WRITE_FORBIDDEN}）：展示候选不得新增、清空或改写绑定"
                "（含新增子项或为原先无绑定的子项携带绑定）；"
                "取数由数据配置会话负责")

    # ---- A1 子项删除：带绑定的子项被候选删除 → 拒绝（先出影响，不默默丢查询）。
    before_child_paths = {json.dumps(path) for path, b in _binding_owners(before)
                          if len(path) > 0 and isinstance(b, dict) and b}
    for path_key in sorted(before_child_paths):
        path = json.loads(path_key)
        if _child_still_present(after, path):
            continue
        errors.append(
            f"子项 {_owner_label(path)} 携带存量绑定，不能删除"
            f"（{IMPACT_WRITE_FORBIDDEN}）：删除会丢失其底层查询；"
            "如需替换请保留子项身份并修改内容，绑定变更由数据配置会话处理")

    # ---- A1 语义漂移：同 ID 槽位的 semanticKey/metricCode 变化 → 拒绝发布。
    semantic_before = {s.get("id"): s for s in before.get("dataSlots") or [] if isinstance(s, dict)}
    for slot in after.get("dataSlots") or []:
        if not isinstance(slot, dict):
            continue
        before_slot = semantic_before.get(slot.get("id"))
        if before_slot is None:
            continue
        for key in _SEMANTIC_KEYS:
            old_value, new_value = before_slot.get(key), slot.get(key)
            if old_value != new_value and (old_value is not None or new_value is not None):
                errors.append(
                    f"槽位 {slot.get('id')} 的语义字段 {key} 从 {old_value!r} 变为 {new_value!r}"
                    f"（{IMPACT_REQUIRES_REBIND}）：同 ID 槽位不得改变业务语义——"
                    "请新建槽位承载新语义并保留旧槽位与绑定身份")
                break

    # ---- A1 悬空引用：绑定 targets 引用的槽位不得从候选中删除。
    bound_slot_ids = {t.get("slotId")
                      for t in (before.get("dataBindings") or {}).get("targets") or []
                      if isinstance(t, dict) and t.get("slotId")}
    after_slot_ids = {s.get("id") for s in after.get("dataSlots") or [] if isinstance(s, dict)}
    for slot_id in sorted(bound_slot_ids - after_slot_ids):
        errors.append(
            f"槽位 {slot_id} 仍被存量绑定（dataBindings.targets）引用，"
            f"不能删除（{IMPACT_DANGLING}）；请保留槽位与查询，仅移除展示引用")

    # 槽位与引用契约校验（组件内部）——由结构化问题投影（G1：同一判断）。
    # 逐条投影（此前仅收第一条）；首条消息与旧 fail-fast 完全一致。
    for issue in slot_contract_issues(after):
        errors.append(issue["message"])

    # P01：文本配置校验统一入口——根 text（含整体 style）与 custom 任意深度嵌套 text。
    # 此前只校验根 text.blocks 的块级 style，text.background 等无效键被静默交付。
    errors.extend(i["message"] for i in structure_field_issues(
        after, validate_root_text=old_type == "text", previous=before))

    if errors:
        return errors, deep_diff(before, after)
    return [], deep_diff(before, after)


def validate_component_changes_structured(before: dict, after: dict) -> tuple[list[str], list[dict], list[dict]]:
    """G1：validate_component_changes 的结构化形态。

    ``errors`` 与 :func:`validate_component_changes` 完全一致（外层/绑定类为
    字符串；组件内部槽位/结构问题逐条投影）；``issues`` 为组件内部问题的
    结构化定位（path 相对 componentAfter，引用问题带 actual/建议/截断元数据）。
    同一判断，两个投影，不并行维护第二套规则。
    """
    errors, diff = validate_component_changes(before, after)
    if not isinstance(after, dict):
        return errors, diff, [{"code": "STRUCTURE_INVALID", "path": "$", "message": errors[0]}]
    issues = slot_contract_issues(after) + structure_field_issues(
        after, validate_root_text=before.get("type") == "text", previous=before)
    # errors 里与结构化问题重复的投影消息不再作为独立 issues 重复出现；
    # 外层/绑定类错误（无更好路径）保留为 path="$" 的结构化视图。
    projected = {i["message"] for i in issues}
    outer = [{"code": "OUTER_INVALID", "path": "$", "message": e}
             for e in errors if e not in projected]
    return errors, diff, outer + issues


# ---------------------------------------------------------------------------
# G2（20261223）：由真实契约生成模型可读约束与经过验证的合法示例
# ---------------------------------------------------------------------------

def _text_style_range(key: str, rule: str) -> str:
    if rule == "number":
        low, high = _TEXT_NUMBER_BOUNDS[key]
        return f"数字 {low}–{high}"
    if rule == "color":
        return "#RGB/#RGBA/#RRGGBB/#RRGGBBAA 或 transparent"
    return rule.removeprefix("enum:")


def contract_constraints_text(component: dict | None = None, *, include_example: bool = True) -> dict:
    """由当前候选的真实契约生成小而准确的模型说明 + 经校验器验证的合法示例。

    ``component`` 缺省时给出不含动态位置的全局约束；传入候选时追加该候选的
    动态展示位置清单（含数据角色）与经过生产校验器验证的合法示例。
    返回 {"constraints": [str, ...], "example": dict|None, "exampleIssues": []}。
    """
    lines = [
        "dataSlots 每项：id 字母开头的字母/数字/下划线（≤80，组件内唯一）；label 必填非空；",
        "shape 取 metric|text|line|pie|table|scatter|heatmap|sankey|radar；valueType 必须匹配 shape"
        "（metric→number，text→string，其余→rows）；format 取 text|number|integer|percent；",
        "precision 为 0–6 整数；unit 必须是字符串（可为空串）；required 必须是布尔值。",
        "slotReferences[i]：path 是子项 ID 数组（根位置为 []）、slot 是位置键"
        "（图表位置为 chart，文本位置为 text:<blockId>，表格位置为 table）——slotId 是数据槽位 ID，不是位置名；",
        "图表 options.title（对象或数组）的 text/subtext 用 {{slots.<slotId>}} 引用已声明的数值或文本槽位，无需另写 slotReferences；圆心可用居中的 ECharts 标题。",
        "targetType 必须与位置类型一致。同一位置只能绑定一个槽位；文本块不能同时整块绑定与内嵌 {{slots.x}} 标记。",
        "文本 text 配置合法键：gap(0–48)/overflow(scroll|clip)/style/blocks；",
        "blocks[].id 非空唯一(≤80)、format plain|markdown、content 字符串(≤100000)。",
        "文本样式合法字段与范围：" + "；".join(f"{k}={_text_style_range(k, v)}" for k, v in TEXT_STYLE_KEYS.items()) + "。",
        "custom 子项：title 必填（1–60 字符，showTitle:false 时不展示但仍必填）、id 唯一、layout 不越界不重叠。",
        "custom.grid 是该容器内部的子项网格（columns/rows 各 1–24，内部网格可自行调整）；"
        "items[].layout 用零基整数半开矩形：x≥0、y≥0、w≥1、h≥1，x+w≤columns、y+h≤rows，"
        "贴边相邻合法（如 y=0 和 y=1 上下两行不算相交），只有矩形重叠区面积>0 才拒绝；"
        "同一容器内兄弟不得相交，嵌套 custom 有自己的独立 grid；"
        "组件外层的报表 section 布局是另一层网格，与容器内部 items 互不约束；"
        "同列上下堆叠是合法布局（分行即可），布局冲突请调整自己候选的 layout，不是需要用户决定的问题。",
        '紧凑堆叠（如总数文字在上、已有表格在下）：同一 custom 内用一列两行，'
        'custom.grid 示例 {"columns":1,"rows":2,"rowTracks":["auto","1fr"],"gap":6}；'
        '上、下子项 layout 分别为 x=0,y=0/1,w=1,h=1。首行按内容取高，次行占剩余空间；'
        '省略 rowTracks 会等分高度，仅调小 gap 不会消除文字行内部的空白。'
        'rowTracks 可选，长度等于 rows，每项为 auto、1fr、非负 px 或 % 字符串。'
        'grid.gap 为子项之间的间距（0–48px，默认12），custom.padding 为外围留白（0–48px，默认8）。'
        '要让文字行框底边到表格顶边的距离等于 gap，两项均设 itemPadding:0（0–48px，默认8）、'
        'showFrame:false、showTitle:false；文字和末块 padding 设0，不加空行。text.gap 只影响文本块之间。'
        '仅调整布局时保留原子项 ID、数据绑定及 table 配置。',
        f"custom.overflow 可省略，提供时须为 {' 或 '.join(CUSTOM_OVERFLOW)}。",
        "table.cellStyle/headerStyle 允许字段：" + "/".join(sorted(_table_text_style_rules())) + "。"
        + TABLE_BORDER_CONSTRAINT,
        f"table.columns[].width 可省略；普通列为 {_width_expected(*_width_bounds(False))}；"
        f"仅 format=swatch 的色块列为 {_width_expected(*_width_bounds(True))}。",
        'supply 可整体省略；提供时为对象且 paramsBySlot 是「槽位ID→参数对象」映射'
        '（例如 {"power":{"base":120}}；base 是生成基准，不是最终读数；基准 0 写 {"base":0}）。',
    ]
    lines.append(REQUIREMENTS_GUIDANCE)
    lines.append(SHARED_DATA_GUIDANCE)
    sw = _table_rule('TABLE_SWATCH')
    size = sw['size']
    lines.append(f"format={sw['format']} 时必须提供 swatch 对象；columns[].swatch.size 为 "
                 f"{size['min']}–{size['max']} 的数值（{size['unit']}，默认 {size['default']}），"
                 f"同时设置宽高，独立于列宽。"
                 f"colorField 指向行内 #RRGGBB 颜色（默认 {sw['colorField']}），labelField 可指定行内名称字段。")
    lines.append(display_metric_guidance())
    if not component or component.get('type') in ('table', 'custom'):
        r = _table_rule('TABLE_CELL_PARTS')
        parts = [{r['field']: 'name'}, {r['literal']: ' / '}, {r['field']: 'value'}]
        lines.append(f"table.columns[].cellParts 可选，仅 format={r['format']}（可省略）可用；"
                     f"1–{r['maxParts']} 段，按顺序连接，每段恰有一个键：{r['field']} 为非空当前行字段名"
                     f"（≤{r['maxField']} 字符，至少一段），或 {r['literal']} 为固定文字（≤{r['maxLiteral']} 字符）。"
                     "列 key 仍必填且唯一，但不作为取值字段；缺值按列 emptyText（默认 --），prefix/suffix 包住整格。"
                     "cellParts 示例：" + json.dumps(parts, ensure_ascii=False))
        example = _table_example()
        if issues := list(_table_field_issues(example, {}, 'table')):
            raise ValueError(f'Invalid table contract example: {issues}')
        lines.append('table 最小色块示例：' + json.dumps(example, ensure_ascii=False, separators=(',', ':')))
    out = {"constraints": lines, "example": None, "exampleIssues": []}
    if component:
        targets = display_targets(component)
        if targets:
            briefs = ["- " + json.dumps([t["path"], t["slot"]], ensure_ascii=False)
                      + f"（targetType={t['type']}，数据角色={chart_family(t['type'])}）"
                      for t in targets[:8]]
            extra_total = len(targets)
            lines.append("当前候选可用展示位置：")
            lines.extend(briefs)
            if extra_total > 8:
                lines.append(f"（共 {extra_total} 个，仅列前 8 个）")
    if component and include_example:
        example = _contract_example(component)
        issues = slot_contract_issues(example) + structure_field_issues(example)
        out["example"] = example
        out["exampleIssues"] = issues
        if issues:
            # 生成物必须经真实校验器验证——失败则退化为当前候选原样（同样经校验）
            example = normalize_component(copy.deepcopy(component))
            out["example"] = example
            out["exampleIssues"] = slot_contract_issues(example) + structure_field_issues(example)
    return out


def _contract_example(component: dict) -> dict:
    """从当前候选派生一个**新增槽位+引用**的最小合法示例，并经真实校验器验证。"""
    example = normalize_component(copy.deepcopy(component))
    if example.get("dataSlots"):
        return example  # 已声明槽位的候选：原样即合法示例（含其引用契约）
    targets = display_targets(example)
    if not targets:
        return example
    target = targets[0]
    # 示例槽位形状与目标位置**同数据角色**（与校验同一兼容语义），否则示例自身被拒。
    demo_shape = target["type"] if target["type"] in SLOT_SHAPES else (
        "pie" if target["type"] in {"donut", "rose"} else
        "bar" if target["type"] in {"bar-horizontal", "stacked"} else "line")
    slot = {"id": "exampleValue", "label": "示例数值", "description": "", "shape": demo_shape,
            "valueType": slot_value_type(demo_shape), "required": False, "format": "text",
            "precision": 0, "unit": "", "persisted": True}
    example["dataSlots"] = [slot]
    ref = {"path": list(target["path"]), "slot": target["slot"],
           "slotId": slot["id"], "targetType": target["type"]}
    if target["type"] == "text":
        ref["textToken"] = True
    example["slotReferences"] = [ref]
    # 示例不得携带悬空标记：未声明槽位的 {{slots.x}} 按所在位置的数据角色改写——
    # 文本块内改写到文本型示例槽（其余改写到行集示例槽），保证示例自身合法。
    declared = {s.get("id") for s in example.get("dataSlots") or []}
    text_note = {"id": "exampleNote", "label": "示例文本", "description": "", "shape": "text",
                 "valueType": "string", "required": False, "format": "text",
                 "precision": 0, "unit": "", "persisted": False}
    for block_item in text_blocks(example):
        content = block_item["block"].get("content")
        if not isinstance(content, str) or "{{slots." not in content:
            continue
        example["dataSlots"].append(dict(text_note))
        example["slotReferences"].append({"path": list(block_item["path"]),
                                          "slot": f"text:{block_item['block']['id']}",
                                          "slotId": text_note["id"],
                                          "targetType": "text", "textToken": True})
        declared.add(text_note["id"])
        block_item["block"]["content"] = TEXT_TOKEN_RE.sub(
            lambda m: m.group(0) if m.group(1) in declared else f"{{{{slots.{text_note['id']}}}}}",
            content)
        break  # 每个含未声明标记的文本块各补一个示例文本槽
    return example


#: 当前渲染器支持的组件类型集合（01/07，与前端 REPORT_COMPONENT_TYPES 对齐）
SUPPORTED_COMPONENT_TYPES = CHART_TYPES | {"metrics", "table", "text", "custom", "image"}


def diff_summary(before: dict, after: dict) -> list[dict]:
    """给人看的变更摘要：路径 + 前后值（值截断）。"""
    changes = deep_diff(before, after)

    def trim(value: Any) -> Any:
        text = value if isinstance(value, str) else None
        if text is not None and len(text) > 60:
            return text[:57] + "…"
        if isinstance(value, (dict, list)):
            import json

            text = json.dumps(value, ensure_ascii=False)
            return text if len(text) <= 80 else text[:77] + "…"
        return value

    return [
        {"path": c["path"], "op": c["op"], "before": trim(c["before"]), "after": trim(c["after"])}
        for c in changes
    ]


def component_diff_paths(before: dict, after: dict) -> set[str]:
    """精确差异路径：文本块按 id 对齐展开，其余按 deep_diff 路径。"""
    paths: set[str] = set()
    for change in deep_diff(before, after):
        path = change["path"]
        if path == "text.blocks":
            paths.update(_diff_block_paths(before, after, "text"))
        else:
            paths.add(path)
    return paths


# ===========================================================================
# M09 / M08（20261216 任务书 A 批）：完整报表 Schema 与绑定清理计划
# ===========================================================================

#: 设计 JSON 主体上限（详设 §11.1 起始建议；部署可配置，不由前端写死）。
DESIGN_MAX_BYTES = 2 * 1024 * 1024
#: 外层组件数量上限（详设 §11.1 起始建议）。
MAX_OUTER_COMPONENTS = 100
#: 标题组件固定 ID（详设 §4.2）。
HEADING_ID = "report-document-heading"
#: 网格预设与行列的对应关系（详设 §4.3）。
GRID_PRESETS = {"4x3": (4, 3), "6x4": (6, 4), "3x3": (3, 3), "custom": None}
#: G3 受控轨道（custom 网格 tracks/rowTracks）：auto/1fr/px/%。
_TRACK_RE = __import__("re").compile(r"\d+(\.\d+)?(px|%)")
#: 危险键（原型污染）与危险 URL 前缀（详设 §10.3）。
_DANGEROUS_KEYS = {"__proto__", "constructor", "prototype"}
_DANGEROUS_URL_PREFIXES = ("javascript:", "data:text/html", "vbscript:")


def _iter_nodes(node: Any, path: str = "definition") -> Iterator[tuple[dict, str]]:
    """深度优先遍历所有 dict 节点（供安全扫描与预算统计复用）。"""
    if isinstance(node, dict):
        yield node, path
        for key, value in node.items():
            yield from _iter_nodes(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, item in enumerate(node):
            yield from _iter_nodes(item, f"{path}[{index}]")


def _issue(severity: str, path: str, code: str, message: str) -> dict:
    return {"severity": severity, "path": path, "code": code, "message": message}


def validate_full_definition(
    definition: Any, *, settings: dict | None = None,
    max_bytes: int = DESIGN_MAX_BYTES,
    previous_definition: dict | None = None,
    legacy_table_baseline: dict | None = None,
) -> list[dict]:
    """M09：完整报表定义 Schema 校验（详设 §4～5、§11.1）。

    返回 issues（ERROR/WARNING）。ERROR 为结构/安全错误，必须拒绝保存；
    WARNING 为完成度问题（空白设计、未绑定必填槽位），允许保存草稿。
    ``previous_definition``：当前权威定义——引用指向 previous 中存在、本次被
    删除的槽位属于 **M08 待清理中间态**（走 BINDING_CLEANUP_REQUIRED 确认
    流程），不算悬空错误；指向从未存在的 ghost 才是结构错误。
    """
    issues: list[dict] = []
    if not isinstance(definition, dict):
        return [_issue("ERROR", "definition", "REPORT_SCHEMA_INVALID",
                       "definition 必须是对象")]
    try:
        serialized = json.dumps(definition, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        return [_issue("ERROR", "definition", "REPORT_SCHEMA_INVALID",
                       f"definition 不可序列化：{exc}")]
    if len(serialized.encode("utf-8")) > max_bytes:
        issues.append(_issue(
            "ERROR", "definition", "REPORT_SCHEMA_INVALID",
            f"定义超过 {max_bytes} 字节上限（详设 §11.1 design.maxBytes）"))

    grid = definition.get("grid", {})
    if not isinstance(grid, dict):
        issues.append(_issue("ERROR", "definition.grid", "REPORT_LAYOUT_INVALID",
                             "网格必须是对象"))
        grid = {}
    columns = grid.get("columns")
    rows = grid.get("rows")
    preset = grid.get("preset")
    if not isinstance(columns, int) or not isinstance(rows, int) \
            or not (1 <= columns <= 24) or not (1 <= rows <= 24):
        issues.append(_issue("ERROR", "definition.grid", "REPORT_LAYOUT_INVALID",
                             "网格 columns/rows 必须是 1～24 的整数"))
        columns = columns if isinstance(columns, int) else 4
        rows = rows if isinstance(rows, int) else 3
    if preset is not None:
        # A4（20261217 补修）：custom 是合法预设（采用显式行列，详设 §4.3），
        # 不与未知预设混淆；预设行列匹配校验仅对固定预设生效。
        if str(preset) == "custom":
            pass
        else:
            expected = GRID_PRESETS.get(str(preset))
            if expected is None:
                issues.append(_issue("ERROR", "definition.grid.preset", "REPORT_SCHEMA_INVALID",
                                     f"未知网格预设：{preset}"))
            elif (columns, rows) != expected:
                issues.append(_issue("ERROR", "definition.grid", "REPORT_LAYOUT_INVALID",
                                     f"预设 {preset} 要求行列 {expected[0]}x{expected[1]}"))

    # ---- 安全扫描：原型污染键与危险 URL（详设 §10.3）----
    for node, path in _iter_nodes(definition):
        for key in node.keys():
            if str(key) in _DANGEROUS_KEYS:
                issues.append(_issue("ERROR", f"{path}.{key}", "REPORT_SCHEMA_INVALID",
                                     "存在原型污染危险键"))
        for key, value in node.items():
            if isinstance(value, str):
                lowered = value.strip().lower()
                if any(lowered.startswith(prefix) for prefix in _DANGEROUS_URL_PREFIXES):
                    issues.append(_issue("ERROR", f"{path}.{key}", "REPORT_SCHEMA_INVALID",
                                         "存在危险 URL（javascript/data-html/vbscript）"))
            if key in {"formatter", "axisPointer"} and isinstance(value, str) and (
                    "function" in value or "eval(" in value or "<script" in value.lower()):
                issues.append(_issue("ERROR", f"{path}.{key}", "REPORT_SCHEMA_INVALID",
                                     "formatter 不允许函数/求值/脚本片段"))

    # ---- heading：固定 ID、top/bottom、无 layout（详设 §4.2）----
    heading = definition.get("heading")
    if heading is not None:
        if not isinstance(heading, dict):
            issues.append(_issue("ERROR", "definition.heading", "REPORT_SCHEMA_INVALID",
                                 "heading 必须是对象"))
        else:
            if heading.get("id") != HEADING_ID:
                issues.append(_issue("ERROR", "definition.heading.id", "REPORT_SCHEMA_INVALID",
                                     f"标题组件 ID 固定为 {HEADING_ID}"))
            if heading.get("position") not in {"top", "bottom"}:
                issues.append(_issue("ERROR", "definition.heading.position",
                                     "REPORT_SCHEMA_INVALID", "heading.position 仅 top/bottom"))
            if "layout" in heading:
                issues.append(_issue("ERROR", "definition.heading.layout",
                                     "REPORT_LAYOUT_INVALID", "heading 不占正文网格，不允许 layout"))

    # ---- sections：数量、ID 唯一、类型白名单、layout 越界/重叠 ----
    sections = definition.get("sections")
    if not isinstance(sections, list):
        issues.append(_issue("ERROR", "definition.sections", "REPORT_SCHEMA_INVALID",
                             "sections 必须是数组"))
        sections = []
    if len(sections) > MAX_OUTER_COMPONENTS:
        issues.append(_issue("ERROR", "definition.sections", "REPORT_SCHEMA_INVALID",
                             f"外层组件超过 {MAX_OUTER_COMPONENTS} 上限"))
    seen_ids: set[str] = set()
    rectangles: list[tuple[str, int, int, int, int]] = []
    if not sections:
        issues.append(_issue("WARNING", "definition.sections", "DESIGN_INCOMPLETE",
                             "空白设计：尚无正文组件，可保存为草稿但不能发布"))
    old_sections = _by_identity((legacy_table_baseline or previous_definition or {}).get('sections'))
    for index, section in enumerate(sections):
        path = f"definition.sections[{index}]"
        if not isinstance(section, dict):
            issues.append(_issue("ERROR", path, "REPORT_SCHEMA_INVALID", "组件必须是对象"))
            continue
        comp_id = section.get("id")
        comp_type = section.get("type")
        if not isinstance(comp_id, str) or not comp_id.strip():
            issues.append(_issue("ERROR", f"{path}.id", "REPORT_SCHEMA_INVALID",
                                 "组件缺少稳定 ID"))
        elif comp_id in seen_ids:
            issues.append(_issue("ERROR", f"{path}.id", "REPORT_SCHEMA_INVALID",
                                 f"重复组件 ID：{comp_id}"))
        else:
            seen_ids.add(comp_id)
        if comp_type not in SUPPORTED_COMPONENT_TYPES:
            issues.append(_issue("ERROR", f"{path}.type", "REPORT_SCHEMA_INVALID",
                                 f"未知组件类型：{comp_type}（18 类白名单之外）"))
        layout = section.get("layout") or {}
        x, y = layout.get("x"), layout.get("y")
        w, h = layout.get("w"), layout.get("h")
        if not all(isinstance(v, int) for v in (x, y, w, h)) or w < 1 or h < 1 \
                or x < 0 or y < 0:
            issues.append(_issue("ERROR", f"{path}.layout", "REPORT_LAYOUT_INVALID",
                                 "layout 必须是 x/y≥0、w/h≥1 的整数"))
        else:
            if x + w > columns or y + h > rows:
                issues.append(_issue("ERROR", f"{path}.layout", "REPORT_LAYOUT_INVALID",
                                     f"组件越界：{comp_id} 超出 {columns}x{rows} 网格"))
            rectangles.append((str(comp_id or f"#{index}"), x, y, w, h))
        for issue in _preflight_field_issues(section, path + '.', previous=old_sections.get(str(comp_id))):
            issues.append({**issue, 'fieldCode': issue['code'], 'code': 'REPORT_SCHEMA_INVALID', 'severity': 'ERROR'})
        issues.extend(_validate_component_budgets(section, path))
        issues.extend(_validate_styles_budgets(section, path))

    # ---- 重叠检测（同级矩形两两相交）----
    for i in range(len(rectangles)):
        for j in range(i + 1, len(rectangles)):
            id1, x1, y1, w1, h1 = rectangles[i]
            id2, x2, y2, w2, h2 = rectangles[j]
            if x1 < x2 + w2 and x2 < x1 + w1 and y1 < y2 + h2 and y2 < y1 + h1:
                issues.append(_issue("ERROR", f"definition.sections", "REPORT_LAYOUT_INVALID",
                                     f"组件重叠：{id1} 与 {id2}"))

    # ---- 引用有效性（A4 20261217：slot/input/target 互引必须闭合）----
    prev_slots_by_owner: dict[str, set] = {}
    prev_bound_by_owner: dict[str, set] = {}
    for prev_section in (previous_definition or {}).get("sections") or []:
        if isinstance(prev_section, dict) and prev_section.get("id"):
            prev_slots_by_owner[str(prev_section["id"])] = {
                s.get("id") for s in prev_section.get("dataSlots") or []
                if isinstance(s, dict) and s.get("id")}
            # A5/二次补修：仅记录**有存量绑定 target** 的槽位——这些属于 M08
            # 待清理（确认后清理）；未绑定槽位的删除不走清理例外。
            prev_bound_by_owner[str(prev_section["id"])] = {
                t.get("slotId") for t in ((prev_section.get("dataBindings") or {}).get("targets") or [])
                if isinstance(t, dict) and t.get("slotId")}
    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            continue
        section_path = f"definition.sections[{index}]"
        slot_ids = {s.get("id") for s in section.get("dataSlots") or []
                    if isinstance(s, dict) and s.get("id")}
        input_ids = {i.get("id") for i in ((section.get("dataBindings") or {}).get("inputs") or [])
                     if isinstance(i, dict) and i.get("id")}
        owner_id = str(section.get("id") or "")
        previous_slot_ids = prev_slots_by_owner.get(owner_id) or set()
        previous_bound_ids = prev_bound_by_owner.get(owner_id) or set()

        def _is_pending_cleanup(ref_slot_id) -> bool:
            # 指向 previous 中存在**且有存量绑定**（本次被删）的槽位 = M08 待清理，
            # 不判悬空（确认后清理）；未绑定槽位的删除残留引用仍是结构错误。
            return ref_slot_id in previous_bound_ids

        def _check_ref(ref_slot_id) -> str:
            if ref_slot_id and ref_slot_id not in slot_ids \
                    and not _is_pending_cleanup(ref_slot_id):
                return f"展示引用指向从未存在的槽位：{ref_slot_id}"
            return ""
        for ref_index, ref in enumerate(section.get("slotReferences") or []):
            if not isinstance(ref, dict):
                continue
            ref_path = f"{section_path}.slotReferences[{ref_index}]"
            ghost = _check_ref(ref.get("slotId"))
            if ghost:
                issues.append(_issue("ERROR", ref_path, "REPORT_SLOT_INVALID", ghost))
            slot_value = str(ref.get("slot") or "")
            if slot_value.startswith("data:") and slot_value[5:] != ref.get("slotId"):
                issues.append(_issue("ERROR", ref_path, "REPORT_SLOT_INVALID",
                                     "data: 引用的槽位 ID 与 slotId 不一致"))
        for target_index, target in enumerate(((section.get("dataBindings") or {}).get("targets") or [])):
            if not isinstance(target, dict):
                continue
            target_path = f"{section_path}.dataBindings.targets[{target_index}]"
            ghost_target = _check_ref(target.get("slotId"))
            if ghost_target:
                issues.append(_issue("ERROR", target_path, "REPORT_SLOT_INVALID",
                                     ghost_target.replace("展示引用", "绑定")))
            if target.get("inputId") and target["inputId"] not in input_ids:
                issues.append(_issue("ERROR", target_path, "REPORT_BINDING_INVALID",
                                     f"绑定指向不存在的输入：{target['inputId']}"))
            target_slot = str(target.get("slot") or "")
            if target_slot and not target_slot.startswith("data:"):
                issues.append(_issue("ERROR", target_path, "REPORT_BINDING_INVALID",
                                     "绑定 V2 的 slot 必须为 data:slotId"))
            if target.get("path"):
                issues.append(_issue("ERROR", target_path, "REPORT_BINDING_INVALID",
                                     "绑定 V2 的 path 必须为空数组"))

    # ---- 图片与执行内容安全（详设 §4.6/§10.3）----
    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            continue
        section_path = f"definition.sections[{index}]"
        image = section.get("image")
        if isinstance(image, dict):
            source = image.get("source") or {}
            # 二次补修第3关：空 resourceId 是合法图片占位（可保存/读回，是否可
            # 发布由发布校验决定）；仅拒绝非 resource 类型或缺失 source 结构。
            if not isinstance(source, dict) or source.get("type") != "resource":
                issues.append(_issue("ERROR", f"{section_path}.image.source",
                                     "REPORT_SCHEMA_INVALID",
                                     "图片仅允许平台资源引用（source.type=resource）"))
            fit = image.get("fit")
            if fit is not None and fit not in {"contain", "cover", "fill"}:
                issues.append(_issue("ERROR", f"{section_path}.image.fit",
                                     "REPORT_SCHEMA_INVALID", "fit 仅 contain/cover/fill"))
            position = image.get("position") or {}
            if isinstance(position, dict):
                for axis in ("x", "y"):
                    value = position.get(axis)
                    if value is not None and (not isinstance(value, (int, float))
                                              or not 0 <= value <= 100):
                        issues.append(_issue("ERROR", f"{section_path}.image.position.{axis}",
                                             "REPORT_SCHEMA_INVALID", "position 必须 0～100"))
            style = image.get("style") or {}
            if isinstance(style, dict):
                opacity = style.get("opacity")
                if opacity is not None and (not isinstance(opacity, (int, float))
                                            or not 0 <= opacity <= 1):
                    issues.append(_issue("ERROR", f"{section_path}.image.style.opacity",
                                         "REPORT_SCHEMA_INVALID", "opacity 必须 0～1"))
                radius = style.get("borderRadius")
                if radius is not None and (not isinstance(radius, (int, float)) or radius < 0):
                    issues.append(_issue("ERROR", f"{section_path}.image.style.borderRadius",
                                         "REPORT_SCHEMA_INVALID", "borderRadius 非负"))

    # ---- 必填槽位未绑定：WARNING（完成度，不阻止草稿）----
    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            continue
        targets = ((section.get("dataBindings") or {}).get("targets")) or []
        bound_slots = {t.get("slotId") for t in targets if isinstance(t, dict)}
        for slot in section.get("dataSlots") or []:
            if isinstance(slot, dict) and slot.get("required") \
                    and slot.get("id") not in bound_slots:
                issues.append(_issue(
                    "WARNING", f"definition.sections[{index}].dataSlots",
                    "DESIGN_INCOMPLETE",
                    f"必填槽位“{slot.get('label') or slot.get('id')}”未绑定（可保存草稿）"))

    # ---- settings：触发与执行结构的显式边界（详设 §4.1）----
    if settings is not None:
        if not isinstance(settings, dict):
            issues.append(_issue("ERROR", "settings", "REPORT_SCHEMA_INVALID",
                                 "settings 必须是对象"))
        else:
            trigger = settings.get("trigger") or {}
            trigger_type = trigger.get("type")
            if trigger_type is not None and trigger_type not in {"MANUAL", "DAILY"}:
                issues.append(_issue("ERROR", "settings.trigger.type", "REPORT_SCHEMA_INVALID",
                                     f"触发类型 {trigger_type} 不在首期范围（MANUAL/DAILY，EVENT 不启用）"))
    return issues


def _validate_component_budgets(section: dict, path: str) -> list[dict]:
    """组件类型预算（详设 §4.4/§4.5）：数量、深度、尺寸与静态表上限。"""
    issues: list[dict] = []
    comp_type = section.get("type")

    def _walk_custom(node: dict, depth: int, prefix: str) -> tuple[int, list[dict]]:
        issues_local: list[dict] = []
        if depth > 3:
            issues_local.append(_issue("ERROR", prefix, "REPORT_SCHEMA_INVALID",
                                       "组合组件嵌套深度超过 3"))
        custom_body = node.get("custom") or {}
        items = custom_body.get("items") or []
        if len(items) > 50:
            issues_local.append(_issue("ERROR", f"{prefix}.custom.items",
                                       "REPORT_SCHEMA_INVALID", "单层子项超过 50"))
        # A4（20261217 补修）：解包顺序修正（_iter_nodes 产出 (node, path)）；
        # 内层网格/gap/padding 逐层校验，不再提前 break。
        grid = custom_body.get("grid")
        if isinstance(grid, dict):
            gc, gr = grid.get("columns"), grid.get("rows")
            if not isinstance(gc, int) or not isinstance(gr, int) \
                    or not (1 <= gc <= 24) or not (1 <= gr <= 24):
                issues_local.append(_issue("ERROR", f"{prefix}.custom.grid",
                                           "REPORT_LAYOUT_INVALID",
                                           "内层网格 columns/rows 必须是 1～24"))
            # G3（20261224）：受控轨道（auto/1fr/px/%），数量须与网格一致。
            for track_key, track_count in (("tracks", gc), ("rowTracks", gr)):
                track_list = grid.get(track_key)
                if track_list is None:
                    continue
                if not isinstance(track_list, list) or len(track_list) != track_count \
                        or any(not isinstance(t, str)
                               or not (t in {"auto", "1fr"}
                                       or _TRACK_RE.fullmatch(t))
                               for t in track_list):
                    issues_local.append(_issue(
                        "ERROR", f"{prefix}.custom.grid.{track_key}",
                        "REPORT_SCHEMA_INVALID",
                        f"{track_key} 必须是数量与网格一致的轨道数组（auto/1fr/px/%）"))
        for gap_key in ("gap", "padding"):
            gap_value = custom_body.get(gap_key)
            if gap_value is not None and (not isinstance(gap_value, int)
                                          or not 0 <= gap_value <= 48):
                issues_local.append(_issue("ERROR", f"{prefix}.custom.{gap_key}",
                                           "REPORT_SCHEMA_INVALID", f"{gap_key} 必须 0～48"))
        # G3：item 级受控内边距 itemPadding（0～48，缺省 8 保持旧观感）
        for item_index, item_body in enumerate(items):
            if isinstance(item_body, dict):
                item_padding = item_body.get("itemPadding")
                if item_padding is not None and (not isinstance(item_padding, (int, float))
                                                 or not 0 <= item_padding <= 48):
                    issues_local.append(_issue(
                        "ERROR", f"{prefix}.custom.items[{item_index}].itemPadding",
                        "REPORT_SCHEMA_INVALID", "itemPadding 必须 0～48"))
        total = 0
        for item in items:
            if isinstance(item, dict):
                sub_issues, sub_count = [], 0
                if item.get("type") == "custom":
                    sub_count, sub_issues = _walk_custom(item, depth + 1, f"{prefix}.custom")
                    issues_local.extend(sub_issues)
                total += 1 + sub_count
        return total, issues_local

    if comp_type == "custom":
        # A4（20261217 补修）：复用现有内层结构校验（grid/gap/padding/越界/
        # 重叠/重复 ID/深度），不再维护第二份重复实现。
        structure_error = _validate_custom_structure(section.get("custom"), f"{path}.custom", 1, check_overflow=False)
        if structure_error:
            issues.append(_issue("ERROR", f"{path}.custom", "REPORT_SCHEMA_INVALID",
                                 structure_error))
        total, custom_issues = _walk_custom(section, 1, path)
        issues.extend(custom_issues)
        if total > 100:
            issues.append(_issue("ERROR", f"{path}.custom", "REPORT_SCHEMA_INVALID",
                                 "每 owner 后代超过 100"))

    # 注：check_slot_contract 的「展示位置失效」属于 M08 删除/语义变化场景的
    # 清理确认语义（确认后清理），不在此处硬拒——与 BINDING_CLEANUP_REQUIRED
    # 流程冲突。悬空引用闭合检查已由上方引用有效性承担。

    metrics = section.get("metrics")
    if isinstance(metrics, dict):
        items = metrics.get("items") or []
        if len(items) > 100:
            issues.append(_issue("ERROR", f"{path}.metrics.items", "REPORT_SCHEMA_INVALID",
                                 "指标项超过 100"))
        gap = metrics.get("gap")
        if gap is not None and (not isinstance(gap, int) or not 0 <= gap <= 48):
            issues.append(_issue("ERROR", f"{path}.metrics.gap", "REPORT_SCHEMA_INVALID",
                                 "metrics.gap 必须 0～48"))
        columns_value = metrics.get("columns")
        if columns_value is not None and columns_value != "auto" and (
                not isinstance(columns_value, int) or not 1 <= columns_value <= 6):
            issues.append(_issue("ERROR", f"{path}.metrics.columns", "REPORT_SCHEMA_INVALID",
                                 "metrics.columns 为 auto 或 1～6"))

    text = section.get("text")
    if isinstance(text, dict):
        blocks = text.get("blocks") or []
        if len(blocks) > 100:
            issues.append(_issue("ERROR", f"{path}.text.blocks", "REPORT_SCHEMA_INVALID",
                                 "文本块超过 100"))
        for block_index, block in enumerate(blocks):
            if isinstance(block, dict) and isinstance(block.get("content"), str) \
                    and len(block["content"]) > 100000:
                issues.append(_issue("ERROR", f"{path}.text.blocks[{block_index}]",
                                     "REPORT_SCHEMA_INVALID", "单块文本超过 100000 字符"))

    data_slots = section.get("dataSlots") or []
    if len(data_slots) > 100:
        issues.append(_issue("ERROR", f"{path}.dataSlots", "REPORT_SLOT_INVALID",
                             "槽位超过 100"))
    data_bindings = section.get("dataBindings")
    if isinstance(data_bindings, dict):
        inputs = data_bindings.get("inputs") or []
        if len(inputs) > 20:
            issues.append(_issue("ERROR", f"{path}.dataBindings.inputs", "REPORT_SLOT_INVALID",
                                 "数据输入超过 20"))
    return issues


def _validate_styles_budgets(section: dict, path: str) -> list[dict]:
    """外观预算（详设 §4.4）：字号 8～72、precision 0～6。"""
    issues: list[dict] = []

    def _check_style(style: Any, style_path: str) -> None:
        if not isinstance(style, dict):
            return
        font_size = style.get("fontSize")
        if font_size is not None and (not isinstance(font_size, (int, float))
                                      or not 8 <= font_size <= 72):
            issues.append(_issue("ERROR", style_path, "REPORT_SCHEMA_INVALID",
                                 "字号必须 8～72"))

    def _walk_text(node: Any, base: str) -> None:
        if isinstance(node, dict):
            _check_style(node.get("style"), f"{base}.style")
            for block in node.get("blocks") or []:
                if isinstance(block, dict):
                    _check_style(block.get("style"), f"{base}.blocks")
            for item in (node.get("custom") or {}).get("items") or []:
                _walk_text(item, f"{base}.custom")

    _walk_text(section.get("text") and section or section, path)
    if isinstance(section.get("text"), dict):
        for block_index, block in enumerate(section["text"].get("blocks") or []):
            if isinstance(block, dict):
                _check_style(block.get("style"), f"{path}.text.blocks[{block_index}].style")
    metrics = section.get("metrics")
    if isinstance(metrics, dict):
        for item_index, item in enumerate(metrics.get("items") or []):
            if isinstance(item, dict):
                precision = item.get("precision")
                if precision is not None and (not isinstance(precision, int)
                                              or not 0 <= precision <= 6):
                    issues.append(_issue("ERROR", f"{path}.metrics.items[{item_index}].precision",
                                         "REPORT_SCHEMA_INVALID", "precision 必须 0～6"))
    return issues


# ---- M08：绑定清理计划（确认后执行，未决分支保持拒绝） ----

#: 需要确认清理的影响类型（保留 PRESERVED / UNUSED_RETAINED 不动）。
CLEANUP_REQUIRED_KINDS = {"REQUIRES_REBIND", "BINDING_WRITE_FORBIDDEN", "OWNER_REMOVED"}


def plan_binding_cleanup(
    before_definition: dict, after_definition: dict, *,
    base_revision: int, row_version: int, candidate_hash: str,
) -> dict:
    """M08（详设 §6.4 / 修改方案 M08）：后端生成绑定影响清理计划。

    计划绑定本轮 baseRevision/rowVersion/候选内容哈希；确认提交只执行该
    计划，基线变化须重新确认。删除外层 owner 才清整组依赖；内层引用删除
    保留共享槽位/输入。
    """
    items: list[dict] = []
    before_by_id = {c.get("id"): c for c in (before_definition.get("sections") or [])
                    if isinstance(c, dict)}
    after_by_id = {c.get("id"): c for c in (after_definition.get("sections") or [])
                   if isinstance(c, dict)}
    # M08 收窄口径（详设 D05/§5.3）：需要确认清理的是「槽位删除/语义变化导致
    # 引用失效」；人工改 query/mapping 是数据配置会话的合法编辑（指纹变化不
    # 触发清理确认，避免把合法改绑当破坏）。
    semantic_keys = set(_SEMANTIC_KEYS) | {"shape", "valueType", "unit", "required"}

    def _bound_material(owner: dict, slot_id: str) -> tuple[dict | None, dict | None]:
        """取该槽位的存量绑定材料（input+target）——修复材料以**原始快照**为准
        （A5：候选可能已先移除 target，材料不能从候选里找）。"""
        bindings = owner.get("dataBindings") or {}
        targets = [t for t in (bindings.get("targets") or []) if isinstance(t, dict)]
        target = next((t for t in targets if t.get("slotId") == slot_id), None)
        inputs = [i for i in (bindings.get("inputs") or []) if isinstance(i, dict)]
        input_row = next((i for i in inputs if i.get("id") == (target or {}).get("inputId")),
                         None)
        return input_row, target

    for owner_id, before_owner in before_by_id.items():
        after_owner = after_by_id.get(owner_id)
        owner_targets = ((before_owner.get("dataBindings") or {}).get("targets")) or []
        bound_slots = {t.get("slotId") for t in owner_targets if isinstance(t, dict)}
        if after_owner is None:
            if bound_slots:
                materials = [_bound_material(before_owner, sid) for sid in sorted(bound_slots)]
                items.append({"ownerId": owner_id, "slotId": None, "kind": "OWNER_REMOVED",
                              "action": "DROP_OWNER_BINDINGS",
                              "reason": "外层 owner 被删除，其整组绑定随 owner 退出",
                              "beforeMaterials": [{"input": i, "target": t} for i, t in materials]})
            continue
        before_slots = {s.get("id"): s for s in (before_owner.get("dataSlots") or [])
                        if isinstance(s, dict)}
        after_slots = {s.get("id"): s for s in (after_owner.get("dataSlots") or [])
                       if isinstance(s, dict)}
        for slot_id, before_slot in before_slots.items():
            after_slot = after_slots.get(slot_id)
            if after_slot is None:
                if slot_id in bound_slots:
                    before_input, before_target = _bound_material(before_owner, slot_id)
                    items.append({
                        "ownerId": owner_id, "slotId": slot_id, "kind": "SLOT_REMOVED",
                        "action": "DETACH_AND_KEEP_REPAIR_RECORD",
                        "reason": "槽位被删除且存在存量绑定（D05：确认后移除并保留修复记录）",
                        "beforeInput": before_input, "beforeTarget": before_target,
                    })
                continue
            if slot_id not in bound_slots:
                continue  # 未绑定的槽位变化无需清理确认
            for key in semantic_keys:
                old_value, new_value = before_slot.get(key), after_slot.get(key)
                if old_value != new_value and (old_value is not None or new_value is not None):
                    before_input, before_target = _bound_material(before_owner, slot_id)
                    items.append({
                        "ownerId": owner_id, "slotId": slot_id, "kind": "REQUIRES_REBIND",
                        "action": "DETACH_AND_KEEP_REPAIR_RECORD",
                        "reason": f"绑定槽位语义变化：{key}: {old_value!r} → {new_value!r}",
                        "beforeInput": before_input, "beforeTarget": before_target,
                    })
                    break
    return {
        "required": bool(items),
        "items": items,
        "baseRevision": int(base_revision),
        "rowVersion": int(row_version),
        "candidateHash": candidate_hash,
    }


def apply_binding_cleanup(after_definition: dict, plan: dict) -> tuple[dict, list[dict]]:
    """执行清理计划：移除不兼容绑定，保留 detached 修复材料（详设 M08）。

    共享 input 只在没有其他 target 引用时才移除；detached 记录挂到
    definition.detachedBindings（待修复记录，不是可执行绑定）。
    """
    cleaned = json.loads(json.dumps(after_definition, ensure_ascii=False))
    detached: list[dict] = []
    after_by_id = {c.get("id"): c for c in (cleaned.get("sections") or []) if isinstance(c, dict)}
    seen_relations: set[tuple] = set()
    for item in plan.get("items") or []:
        owner_id = item.get("ownerId")
        kind = item.get("kind")
        slot_id = item.get("slotId")
        owner = after_by_id.get(owner_id)
        if kind == "OWNER_REMOVED" or owner is None:
            # 二次补修第3关：整 owner 删除遍历 beforeMaterials，每项原绑定
            # 保留完整 input/target 配对材料（不是一条空材料）。
            for mat in item.get("beforeMaterials") or []:
                before_input = mat.get("input")
                before_target = mat.get("target")
                key = (owner_id, "OWNER_REMOVED", str(before_target.get("slotId") if before_target else ""))
                if key in seen_relations:
                    continue
                seen_relations.add(key)
                detached.append({"ownerId": owner_id, "kind": kind,
                                 "slotId": before_target.get("slotId") if before_target else None,
                                 "input": before_input, "target": before_target})
            continue
        bindings = owner.get("dataBindings") or {}
        targets = [t for t in (bindings.get("targets") or []) if isinstance(t, dict)]
        inputs = [i for i in (bindings.get("inputs") or []) if isinstance(i, dict)]
        if slot_id is None:
            continue
        removed_targets = [t for t in targets if t.get("slotId") == slot_id]
        before_target = item.get("beforeTarget")
        before_input = item.get("beforeInput")
        affected_input_ids = {t.get("inputId") for t in removed_targets}
        if before_target:
            affected_input_ids.add(before_target.get("inputId"))
        kept_targets = [t for t in targets if t.get("slotId") != slot_id]
        used_inputs = {t.get("inputId") for t in kept_targets}
        removed_inputs: list[dict] = []
        kept_inputs: list[dict] = []
        for inp in inputs:
            if inp.get("id") in used_inputs:
                kept_inputs.append(inp)
            elif inp.get("id") in affected_input_ids:
                removed_inputs.append(inp)
            else:
                kept_inputs.append(inp)
        owner["dataBindings"] = {"version": 2, "inputs": kept_inputs, "targets": kept_targets}
        if removed_targets:
            for removed_target in removed_targets:
                matched_input = next((i for i in inputs
                                      if i.get("id") == removed_target.get("inputId")), None)
                if before_target and removed_target.get("inputId") == before_target.get("inputId"):
                    matched_input = before_input
                key = (owner_id, str(slot_id), json.dumps(removed_target, sort_keys=True))
                if key in seen_relations:
                    continue
                seen_relations.add(key)
                detached.append({
                    "ownerId": owner_id, "kind": kind, "slotId": slot_id,
                    "input": matched_input, "target": before_target or removed_target,
                })
        else:
            # A5：候选已先移除 target——修复材料用**计划内嵌的原始快照**，
            # 保证每个受影响关系恰好保留一份可修复记录。
            before_target = item.get("beforeTarget")
            key = (owner_id, str(slot_id), json.dumps(before_target, sort_keys=True))
            if key in seen_relations:
                continue
            seen_relations.add(key)
            detached.append({"ownerId": owner_id, "kind": kind, "slotId": slot_id,
                             "input": item.get("beforeInput"), "target": before_target})
    # A5：detached 只在此**单点**追加（原 save_draft 的二次追加已移除）。
    if detached:
        existing = cleaned.get("detachedBindings") or []
        cleaned["detachedBindings"] = existing + detached
    return cleaned, detached
