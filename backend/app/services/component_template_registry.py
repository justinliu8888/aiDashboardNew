"""Explicitly selected component templates; no routing or persistence."""
from copy import deepcopy
import re
from types import MappingProxyType

from app.services.component_contract import DISPLAY_METRICS, inherit_bindings, validate_component_changes
from app.services.example_provenance import resolve_example_provenance


class TemplateInputError(ValueError):
    def __init__(self, message, *, problems=()):
        super().__init__(message)
        self.problems = problems


def _item(ident, kind, x, y, **config):
    return {"id": ident, "type": kind, "title": ident, "showTitle": False,
            "showFrame": False, "itemPadding": 0,
            "layout": {"x": x, "y": y, "w": 1, "h": 1}, **config}


def _slot_ids(baseline):
    occupied = {slot["id"] for slot in baseline.get("dataSlots") or []}
    occupied.update(target["slotId"] for target in
                    (baseline.get("dataBindings") or {}).get("targets") or []
                    if target.get("slotId"))
    for name in ("detail", "ring", "total"):
        slot_id, suffix = name, 1
        while slot_id in occupied:
            slot_id = f"{name}_{suffix}"
            suffix += 1
        yield slot_id


_RINGS = "custom.items.rings"
_TABLE = "custom.items.side.custom.items.detail-table"
_PX = r"([0-9]{1,4}(?:\.[0-9]{1,3})?)px"


def device_status_uncovered_text(text, requirements, rows):
    # Mixed clauses (e.g. label completeness plus line crossings) still need review.
    complete_metrics = {"concentric", "centerXPct", "centerYPct", "outerRadius",
                        "innerRadius", "rowCount", "tableWidth"}
    for req in requirements:
        if req["expect"]["metric"] in complete_metrics:
            text = text.replace(req["source"]["quote"], "", 1)
    for row in rows:
        tokens = [re.escape(str(row[key])) for key in ("status", "units", "tint")]
        text = re.sub(r"^[ \t]*(?:- +)?" + r"[ \t]+".join(tokens) + r"[ \t]*$", "", text,
                      flags=re.MULTILINE | re.IGNORECASE)
    return "\n".join(line for line in text.splitlines()
                     if not re.fullmatch(r"\s*(?:\d+\.|-)?\s*", line)).strip()


def _device_status_requirements(text, message_id):
    """Recognize supported clauses with an unambiguous target and literal source."""
    requirements = []

    def match(pattern):
        hits = list(re.finditer(r"^[ \t]*(?:[0-9]+\.[ \t]*|- +)?(" + pattern + r")[ \t]*$",
                                text, re.MULTILINE))
        if len(hits) == 1 and text.count(hits[0][1]) == 1:
            return hits[0]
        return None

    def add(found, metric, value, path, suffix="", **selector):
        spec = DISPLAY_METRICS[metric]
        requirements.append({
            "id": f"template-{metric}" + (f"-{suffix}" if suffix else ""),
            "source": {"quote": found[1], "messageId": message_id},
            "target": {"path": path, **selector},
            "expect": {"type": spec.expect_types[0], "metric": metric, "value": value},
            "evidence": spec.evidence, "mandatory": True,
        })

    if found := match(r"使用两个同心环形饼图构成双层圆环。"):
        add(found, "concentric", True, _RINGS)
    if found := match(r"圆环中心位于整体组件宽度约([0-9]{1,3})%、高度约([0-9]{1,3})%的位置。"):
        for metric, value in zip(("centerXPct", "centerYPct"), map(int, found.groups()[1:]), strict=True):
            for ring in ("outer", "inner"):
                add(found, metric, value, _RINGS, ring, ring=ring)
    for heading, ring in (("外层", "outer"), ("内层", "inner")):
        if found := match(rf"{heading}圆环：\n[ \t]*- 外半径约{_PX}，内半径约{_PX}。"):
            add(found, "outerRadius", float(found[2]), _RINGS, ring, ring=ring)
            add(found, "innerRadius", float(found[3]), _RINGS, ring, ring=ring)
    if found := match(rf"内外圆环之间保留约{_PX}的深蓝色背景间隙，\n[ \t]*形成清晰的双层圆环结构。"):
        add(found, "ringGap", float(found[2]), _RINGS)
    if found := match(r"两层圆环均从正上方12点钟方向开始，\n[ \t]*按顺时针方向依次排列[^。\n]+。"):
        for ring in ("outer", "inner"):
            add(found, "startDeg", -90, _RINGS, ring, ring=ring)
            add(found, "clockwise", True, _RINGS, ring, ring=ring)
    if found := match(r"数量为0的状态不绘制圆环扇区，但保留在右侧统计表中。"):
        for ring in ("outer", "inner"):
            add(found, "paintedZeroCount", 0, _RINGS, ring, ring=ring)
    if found := match(r"开启标注自动避让，避免文字重叠、引导线交叉、\n[ \t]*文字超出组件边界或遮挡圆环。"):
        add(found, "labelsComplete", True, _RINGS, ring="outer")
    if found := match(r"表格由([0-9]{1,3})行([0-9]{1,3})列组成，不显示表头。"):
        add(found, "rowCount", int(found[2]), _TABLE)
        add(found, "columnCount", int(found[3]), _TABLE)
        add(found, "hasHeader", False, _TABLE)
    if found := match(rf"表格整体宽度约{_PX}，高度约{_PX}，\n[ \t]*每行高度约{_PX}。"):
        for metric, value in zip(("tableWidth", "tableHeight", "rowHeight"), found.groups()[1:], strict=True):
            add(found, metric, float(value), _TABLE)
    for index, column in enumerate(("第一列", "第二列")):
        if found := match(rf"{column}宽度约{_PX}，展示[^。\n]+。"):
            add(found, "columnWidth", float(found[2]), _TABLE, str(index), columnIndex=index)
    if found := match(rf"第一列颜色方块尺寸约{_PX} × {_PX}，\n[ \t]*在单元格内水平和垂直居中。"):
        add(found, "swatchWidth", float(found[2]), _TABLE, columnIndex=0)
        add(found, "swatchHeight", float(found[3]), _TABLE, columnIndex=0)
    if found := match(r"表格外边框、行分隔线、列分隔线均采用1px\n[ \t]*半透明浅灰蓝色细线，参考颜色#[0-9A-Fa-f]{6}。"):
        add(found, "bordered", True, _TABLE)
        add(found, "borderScope", "all", _TABLE)
    return requirements


def device_status_double_ring(baseline, *, user_text, rows, example_ref, client_message_id):
    """Build trial arguments from a trusted baseline and verified user examples.

    The caller supplies the original user message, not a model-generated summary.
    Returns a fresh component candidate and supply, never a materialized preview.
    """
    if baseline.get("displayDataPlan") is not None:
        raise TemplateInputError("Cannot replace an existing display data plan")
    detail, ring, total = _slot_ids(baseline)
    fields = {"status": "string", "units": "integer", "tint": "string"}
    plan = {"version": 1, "datasets": [
        {"id": "facts", "source": "userExample", "rowKey": "status", "fields": fields}],
        "outputs": [
            {"slotId": detail, "op": "project", "from": "facts", "fields": list(fields)},
            {"slotId": ring, "op": "filter", "from": detail,
             "where": {"op": "notZero", "field": "units"}},
            {"slotId": total, "op": "sum", "from": detail, "field": "units", "scope": "all"},
        ]}
    refs = {"facts": deepcopy(example_ref)}
    if not isinstance(client_message_id, str) or not client_message_id.strip():
        raise TemplateInputError("A trusted user message ID is required")
    provenance = resolve_example_provenance(
        user_text, plan, {"facts": rows}, refs, client_message_id=client_message_id)
    if not provenance.ok:
        raise TemplateInputError("Invalid user-example provenance", problems=provenance.problems)
    rows = provenance.rows["facts"]
    if any(row["units"] < 0 or not re.fullmatch(r"#[0-9a-fA-F]{6}", row["tint"]) for row in rows):
        raise TemplateInputError("Expected nonnegative counts and six-digit hex colors")

    token = "{{slots." + total + "}}"
    series_ids = ("outer", "inner")
    rings = _item("rings", "pie", 0, 0, options={
        "animation": False, "color": [row["tint"] for row in rows if row["units"] != 0],
        "tooltip": {"trigger": "item", "formatter": "{b}\uff1a{c}\uff08{d}%\uff09", "hideDelay": 0},
        "title": {"text": token, "subtext": "\u8bbe\u5907", "padding": 0, "itemGap": 0,
                  "left": "46%", "top": "middle", "textAlign": "center",
                  "textStyle": {"color": "#FFFFFF", "fontSize": 19, "fontWeight": "bold"},
                  "subtextStyle": {"color": "#FFFFFF", "fontSize": 10}},
        "series": [
            {"id": ident, "type": "pie", "center": ["46%", "52%"], "radius": radius,
             "startAngle": 90, "clockwise": True, "data": [],
             "label": {"show": outside, "position": "outside", "formatter": "{b}\uff1a{c} \u4e2a",
                       "fontSize": 10, "color": "inherit", "textBorderWidth": 0, "bleedMargin": 0},
             "labelLine": {"show": outside, "length": 3, "length2": 3, "lineStyle": {"width": 1}},
             "emphasis": {"disabled": True}}
            for ident, radius, outside in zip(series_ids, ([70, 80], [46, 66]), (True, False), strict=True)
        ]})
    heading = _item("heading", "text", 0, 1, text={"style": {"padding": 0}, "blocks": [
        {"id": "total-text", "format": "plain", "content": "\u8bbe\u5907\u603b\u6570\uff1a" + token,
         "style": {"fontSize": 11, "lineHeight": 1.36, "color": "#FFFFFF", "textAlign": "left"}}]})
    table = _item("detail-table", "table", 0, 3, table={
        "showHeader": False, "striped": False, "bordered": True, "density": "compact",
        "borderStyle": {"width": 1, "opacity": .55, "color": "#7894AA", "scope": "all"},
        "cellStyle": {"fontSize": 11, "lineHeight": 1.18, "color": "#FFFFFF"},
        "columns": [
            {"id": "swatch", "key": "tint", "title": "\u8272\u6807", "format": "swatch", "width": 24,
             "align": "center", "swatch": {"colorField": "tint", "labelField": "status", "size": 6}},
            {"id": "count", "key": "status", "title": "\u6570\u91cf", "width": 74,
             "cellParts": [{"field": "status"}, {"text": "\uff1a"}, {"field": "units"}]}], "rows": []})
    side = _item("side", "custom", 1, 0, custom={"padding": 0, "overflow": "clip", "grid": {
        "columns": 2, "rows": 4, "gap": 0, "tracks": ["99px", "1fr"],
        "rowTracks": ["138px", "15px", "6px", "161px"]}, "items": [heading, table]})

    after = {key: deepcopy(baseline[key]) for key in ("id", "title", "layout", "background", "backgroundImage")
             if key in baseline}
    after.update(type="custom", showTitle=False, showFrame=False, displayDataPlan=plan,
                 custom={"padding": 0, "overflow": "clip", "grid": {
                     "columns": 2, "rows": 1, "gap": 0, "tracks": ["65%", "35%"]},
                     "items": [rings, side]})
    after["dataSlots"] = deepcopy(baseline.get("dataSlots") or []) + [
        {"id": slot_id, "label": slot_id, "shape": shape, "valueType": kind, "description": "",
         "required": True, "persisted": True, "format": fmt, "precision": 0, "unit": ""}
        for slot_id, shape, kind, fmt in ((detail, "pie", "rows", "text"), (ring, "pie", "rows", "text"),
                                          (total, "metric", "number", "integer"))]
    after["slotReferences"] = [
        {"path": ["rings"], "slot": "chart", "targetType": "pie", "slotId": ring,
         "nameField": "status", "valueField": "units", "series": [{"seriesId": sid} for sid in series_ids]},
        {"path": ["rings"], "slot": "title", "targetType": "pie", "slotId": total},
        {"path": ["side", "heading"], "slot": "text:total-text", "targetType": "text", "slotId": total,
         "textToken": True},
        {"path": ["side", "detail-table"], "slot": "table", "targetType": "table", "slotId": detail},
    ]
    after = inherit_bindings(baseline, after)
    errors, _ = validate_component_changes(baseline, after)
    if errors:
        raise TemplateInputError("Template conflicts with the baseline", problems=errors)
    requirements = _device_status_requirements(user_text, client_message_id)
    return {"componentAfter": after, "supply": {"examples": {"facts": rows}, "exampleRefs": refs},
            "requirements": requirements,
            "uncoveredText": device_status_uncovered_text(user_text, requirements, rows),
            "positiveRows": sum(row["units"] > 0 for row in rows)}


COMPONENT_TEMPLATES = MappingProxyType({"device_status_double_ring": device_status_double_ring})
