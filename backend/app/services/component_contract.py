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
from typing import Any

SLOT_SHAPES = {"metric", "text", "line", "pie", "table", "scatter", "heatmap", "sankey", "radar"}

#: 兼容图型切换（结构编辑子能力）：同数据角色的图形互切，槽位与供数可复用。
# A1：删除仅支持 line↔bar、pie↔donut 的硬编码能力禁令（§3.2）。
# 图形变化依据目标类型的有效结构与数据角色判断，不做类型准入树。
CHART_TYPES = {"line", "bar", "bar-horizontal", "stacked", "pie", "donut", "rose",
               "scatter", "heatmap", "sankey", "radar", "funnel", "gauge"}
CHART_TYPES_ALL = CHART_TYPES  # A1：全部图型可互切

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


def _validate_custom_structure(custom: Any, path: str = "custom", depth: int = 1) -> str:
    """P01：custom 容器结构校验（与前端 validateCustomConfig 同口径的必要子集）。

    历史上此结构仅前端校验，后端契约放行了旧 rows/columns/area 结构与越界/重叠
    布局，错误只能到渲染层才暴露（两层验收 M8 实测）。现统一入口拒绝：
    grid{columns,rows(1-24整数),gap(0-48)}、items≤50、子项 id 唯一/title/type 合法、
    layout 整数且在网格内不重叠、深度≤3。样式与文本细节由 _validate_text_config 处理。
    """
    if not isinstance(custom, dict) or isinstance(custom, list):
        return f"{path} 必须是自定义容器对象"
    if depth > 3:
        return f"{path} 超过最多 3 层自定义容器"
    grid = custom.get("grid")
    if not isinstance(grid, dict) or not all(
        isinstance(grid.get(k), int) and not isinstance(grid.get(k), bool) and 1 <= grid.get(k) <= 24
        for k in ("columns", "rows")
    ):
        return f"{path}.grid.columns/rows 必须为 1–24 的整数"
    for key, value in (("grid.gap", grid.get("gap")), ("padding", custom.get("padding"))):
        if value is not None and (not isinstance(value, (int, float))
                                  or isinstance(value, bool) or not 0 <= value <= 48):
            return f"{path}.{key} 必须在 0–48 之间"
    if custom.get("overflow") is not None and custom["overflow"] not in {"scroll", "clip"}:
        return f"{path}.overflow 必须为 scroll 或 clip"
    items = custom.get("items")
    if not isinstance(items, list) or len(items) > 50:
        return f"{path}.items 必须是最多 50 项的子组件数组"
    seen_ids: set[str] = set()
    placed: list[dict] = []
    for i, item in enumerate(items):
        item_path = f"{path}.items[{i}]"
        if not isinstance(item, dict):
            return f"{item_path} 必须是子组件对象"
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id.strip() or len(item_id) > 80:
            return f"{item_path}.id 必须是唯一非空字符串（≤80字符）"
        if item_id in seen_ids:
            return f"{item_path}.id 重复：{item_id}"
        seen_ids.add(item_id)
        title = item.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > 60:
            return f"{item_path}.title 必须是 1–60 字符的标题"
        if item.get("type") not in SUPPORTED_COMPONENT_TYPES:
            return f"{item_path}.type 不是支持的展示类型：{item.get('type')!r}"
        for flag in ("showTitle", "showFrame"):
            if flag in item and not isinstance(item[flag], bool):
                return f"{item_path}.{flag} 必须是布尔值"
        layout = item.get("layout")
        if not isinstance(layout, dict) or not all(
            isinstance(layout.get(k), int) and not isinstance(layout.get(k), bool)
            for k in ("x", "y", "w", "h")
        ):
            return f"{item_path}.layout.x/y/w/h 必须为整数"
        if (layout["x"] < 0 or layout["y"] < 0 or layout["w"] < 1 or layout["h"] < 1
                or layout["x"] + layout["w"] > grid["columns"]
                or layout["y"] + layout["h"] > grid["rows"]):
            return f"{item_path}.layout 超出当前容器网格或尺寸无效"
        for other in placed:
            if (layout["x"] < other["x"] + other["w"] and other["x"] < layout["x"] + layout["w"]
                    and layout["y"] < other["y"] + other["h"] and other["y"] < layout["y"] + layout["h"]):
                return f"{item_path}.layout 与同一容器中的其他子组件重叠"
        placed.append(layout)
        if item.get("type") == "text":
            error = _validate_text_config(item.get("text"), f"{item_path}.text")
            if error:
                return error
        elif item.get("type") == "custom":
            error = _validate_custom_structure(item.get("custom"), f"{item_path}.custom", depth + 1)
            if error:
                return error
    return ""


def slot_references(component: dict) -> list[dict]:
    """显式引用 + 文本内嵌 ``{{slots.xxx}}`` 标记（与原型 slotReferences 同口径）。"""
    import json

    refs = copy.deepcopy(component.get("slotReferences") or [])
    known = {json.dumps([r.get("path"), r.get("slot")], ensure_ascii=False) for r in refs}
    for item in text_blocks(component):
        content = item["block"].get("content") or ""
        for match in TEXT_TOKEN_RE.finditer(content):
            key = json.dumps([item["path"], f"text:{item['block']['id']}"], ensure_ascii=False)
            if key not in known and not any(
                r.get("slotId") == match.group(1) and key == json.dumps([r.get("path"), r.get("slot")], ensure_ascii=False)
                for r in refs
            ):
                refs.append({"path": list(item["path"]), "slot": f"text:{item['block']['id']}",
                             "slotId": match.group(1), "textToken": True})
    return refs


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
            bounds = {"fontSize": (8, 72), "lineHeight": (1, 3), "padding": (0, 48)}
            low, high = bounds[key]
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


def check_slot_contract(component: dict) -> str:
    """校验 dataSlots 与 slotReferences（移植原型 checkSlotContract）。"""
    slots = component.get("dataSlots")
    if slots is not None and not isinstance(slots, list):
        return "数据槽位必须为数组"
    slots = slots or []
    if len(slots) > 100:
        return "数据槽位必须为最多 100 项的数组"
    ids: set[str] = set()
    for slot in slots:
        if not isinstance(slot, dict) or not isinstance(slot.get("id"), str) or not SLOT_ID_RE.match(slot["id"]):
            return "槽位 ID 必须唯一，使用字母开头的字母、数字或下划线"
        if slot["id"] in ids:
            return "槽位 ID 必须唯一，使用字母开头的字母、数字或下划线"
        ids.add(slot["id"])
        if not isinstance(slot.get("label"), str) or not slot["label"].strip() or slot.get("shape") not in SLOT_SHAPES:
            return "槽位名称或类型无效"
        if slot.get("valueType") != slot_value_type(slot["shape"]):
            return "槽位数据角色与类型不一致"
        if slot.get("format") not in {"text", "number", "integer", "percent"}:
            return "槽位格式无效"
        precision = slot.get("precision")
        if not isinstance(precision, int) or isinstance(precision, bool) or not 0 <= precision <= 6:
            return "槽位精度无效"
        if not isinstance(slot.get("unit"), str) or not isinstance(slot.get("required"), bool):
            return "槽位单位或必填标记无效"

    refs = slot_references(component)
    targets = display_targets(component)
    seen_positions: set[str] = set()
    for ref in refs:
        import json

        ref_key = json.dumps([ref.get("path") or [], ref.get("slot")], ensure_ascii=False)
        slot = next((s for s in slots if s["id"] == ref.get("slotId")), None)
        if slot is None:
            return "展示引用了不存在的槽位：" + str(ref.get("slotId"))
        target = next((t for t in targets if t["key"] == ref_key), None)
        if target is None:
            # A6：把可用展示位置键回给模型，减少真实模型反复试错。
            available = "；".join(t["key"] for t in targets[:8]) or "（本组件没有可用展示位置）"
            return ("槽位展示位置已失效：" + str(ref.get("slotId"))
                    + "——引用的 (path,slot) 组合必须是本组件的可用展示位置之一；当前可用："
                    + available)
        if target["type"] == "text":
            if slot["valueType"] == "rows":
                return "文本只能引用数值或文本槽位"
        else:
            family, slot_family = chart_family(target["type"]), chart_family(slot["shape"])
            compatible = family == slot_family or (
                family in {"trend", "share", "radar"} and slot_family in {"trend", "share", "radar"}
            )
            if target["type"] != "table" and slot["shape"] not in {"table"} and not compatible:
                return "槽位与展示位置的数据类型或角色不兼容：" + slot["label"]
            if target["type"] == "table" and slot["valueType"] != "rows":
                return "表格只能引用数据集槽位"
        if not ref.get("textToken"):
            if target["key"] in seen_positions:
                return "同一展示位置不能重复绑定多个槽位"
            seen_positions.add(target["key"])
            if target["type"] == "text" and any(
                r.get("textToken")
                and json.dumps([r.get("path") or [], r.get("slot")], ensure_ascii=False) == target["key"]
                for r in refs
            ):
                return "文本块不能同时使用整块绑定与内嵌槽位标记"
    return ""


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
    known_component_fields = {
        "id", "type", "layout", "title", "showTitle", "showFrame", "background",
        "backgroundImage", "dataBindings",
        "text", "options", "metrics", "table", "custom", "image",
        "dataSlots", "slotReferences",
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

    # 槽位与引用契约校验（组件内部）
    slot_error = check_slot_contract(after)
    if slot_error:
        errors.append(slot_error)

    # P01：文本配置校验统一入口——根 text（含整体 style）与 custom 任意深度嵌套 text。
    # 此前只校验根 text.blocks 的块级 style，text.background 等无效键被静默交付。
    if new_type == "text" or old_type == "text":
        text_error = _validate_text_config(after.get("text"), "text")
        if text_error:
            errors.append(text_error)
    for nested_text, nested_path in _iter_nested_text(after):
        text_error = _validate_text_config(nested_text, nested_path)
        if text_error:
            errors.append(text_error)
    # P01（R21 修订）：custom 结构校验统一入口——按候选实际类型校验其结构。
    # 此前 `old_type == "custom" or new_type == "custom"` 导致 custom→line 等合法
    # 转换被拒（after 已无 custom，却按旧类型强制校验 None）。R21：仅当新类型为
    # custom 时严格校验结构；新类型已非 custom 不要求遗留 custom 配置（绑定继承、
    # 删除有绑定子项、外层保护仍由上方原契约独立校验）。嵌套文本由
    # _iter_nested_text(after) 按候选实际结构遍历，无需按旧类型重复检查。
    if new_type == "custom":
        structure_error = _validate_custom_structure(after.get("custom"), "custom")
        if structure_error:
            errors.append(structure_error)

    if errors:
        return errors, deep_diff(before, after)
    return [], deep_diff(before, after)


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
