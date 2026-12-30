"""请求级试做编排（§3.1/3.3/3.5/3.6）。

``TrialService`` 持有一个请求级 :class:`TrialWorkspace`，并统一执行
「目标核对 → 结构校验 → 固定供数 → 渲染 → attempt → 凭据（proof）」。
模型工具 ``trial_component_change`` 与最终候选路径共用 ``execute()``：
模型跳过工具直接提交候选时，也经过同一试做服务实际执行（§3 目标架构）。

试做不写正式定义、设计版本、已发布草案或应用回执；只有调用方
（``_finish_round``）依据成功结果固化草案修订。
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from app.services import clock, simulated_data
from app.services import component_contract
from app.services.component_contract import (
    DISPLAY_METRICS,
    binding_impacts,
    diff_summary,
    inherit_bindings,
    normalize_component,
    table_text_fields,
    validate_component_changes,
)
from app.services.trial_workspace import TrialWorkspace
from app.services.preview_renderer import PreviewRenderer, RenderInfraError, RenderTimeoutError, render_failure

logger = logging.getLogger(__name__)

RENDERER_VERSION = "trial-render-v1"
BROWSER_MEASUREMENT_VERSION = 1  # Independent of the worker's render-input hash protocol.

_TABLE_METRICS = {metric for metric, spec in DISPLAY_METRICS.items() if spec.target in {"table", "column"}}
_TEXT_METRICS = {metric for metric, spec in DISPLAY_METRICS.items() if spec.target == "text"}


def _table_observation(table: dict, selector: dict, metric: str) -> tuple[Any, str]:
    if metric in {"rowCount", "hasHeader", "bordered", "borderScope"}:
        return table.get(metric), f".{metric}"
    if metric in {"tableWidth", "tableHeight"}:
        field = "width" if metric == "tableWidth" else "height"
        return (table.get("bounds") or {}).get(field), f".bounds.{field}"
    rows = table.get("rows") or []
    if not rows or table.get("rowCount") != len(rows):
        return None, ".rows"
    if metric in {"rowHeight", "columnCount"}:
        return [(row.get("bounds") or {}).get("height") if metric == "rowHeight" else row.get(metric)
                for row in rows], ".rows"
    index = selector.get("columnIndex")
    if type(index) is not int or index < 0 or any(index >= len(row["cells"]) for row in rows):
        return None, ".rows"
    cells = [row["cells"][index] for row in rows]
    if metric == "columnWidth":
        return [(cell.get("bounds") or {}).get("width") for cell in cells], ".rows"
    field = "width" if metric == "swatchWidth" else "height"
    return [cell["swatches"][0]["bounds"].get(field)
            if len(cell.get("swatches") or []) == 1 and cell["swatches"][0].get("visible") else False
            for cell in cells], ".rows"


def _browser_observation(render: dict, req: dict, metric: str) -> tuple[Any, str | None]:
    target = render.get("target") or {}
    if render.get("status") != "ok" or target.get("measurementVersion") != BROWSER_MEASUREMENT_VERSION:
        return None, None
    selector = req["target"]
    path = selector.get("path", "$")
    # Resolve nested custom items by stable IDs, never by display names or first match.
    tokens = path.split(".")
    item_path = []
    while tokens[:2] == ["custom", "items"] and len(tokens) >= 3:
        item_path.append(tokens[2])
        tokens = tokens[3:]
    if metric in {"width", "height"} and path == "$":
        return (target.get("bounds") or {}).get(metric), f"target.bounds.{metric}"
    if metric in _TABLE_METRICS:
        tables = target.get("tables") or []
        matches = [(i, t) for i, t in enumerate(tables) if t.get("path") == item_path]
        if len(matches) == 1 and target.get("tableCount") == len(tables):
            i, table = matches[0]
            if table.get("visible") is False:
                return None, None
            actual, suffix = _table_observation(table, selector, metric)
            return actual, f"target.tables[{i}]{suffix}"
        return None, None
    if metric in _TEXT_METRICS and selector.get("centerTextIndex") is None:
        blocks = target.get("textBlocks") or []
        block_id = selector.get("blockId")
        if block_id is None and tokens[:2] == ["text", "blocks"] and len(tokens) >= 3:
            block_id = tokens[2]
        matches = [(i, b) for i, b in enumerate(blocks) if b.get("path") == item_path
                   and (block_id is None or b.get("blockId") == block_id)]
        if len(matches) == 1 and target.get("textBlockCount") == len(blocks):
            i, block = matches[0]
            return _visible_text_value(block, metric, "text"), f"target.textBlocks[{i}]"
        return None, None
    charts = [(i, c) for i, c in enumerate(render.get("charts") or []) if c.get("path") == item_path]
    if len(charts) != 1:
        return None, None
    i, chart = charts[0]
    ref = f"charts[{i}]"
    if metric in {"width", "height"}:
        return (chart.get("bounds") or {}).get(metric), f"{ref}.bounds.{metric}"
    if metric in _TEXT_METRICS:
        index = selector.get("centerTextIndex")
        titles = chart.get("centerText")
        if isinstance(titles, list) and type(index) is int and 0 <= index < len(titles):
            return _visible_text_value(titles[index], metric, "drawnText"), f"{ref}.centerText[{index}]"
        return None, None
    series = chart.get("pieLayouts") or []
    if not series or not all(s.get("measurementsComplete") for s in series):
        return None, None
    items = [[item for item in s["items"] if item.get("painted")] for s in series]
    radii = [(min(inner), max(outer)) if (inner := [d['sector']['innerRadius'] for d in ds])
             and None not in inner and None not in (outer := [d['sector']['outerRadius'] for d in ds]) else None
             for ds in items]
    ordered = (sorted(range(2), key=lambda j: radii[j][1]) if len(series) == 2 and all(radii)
               and radii[0][1] != radii[1][1] else [])
    if metric in {"concentric", "ringGap"}:
        centers = [d["sector"] for ds in items for d in ds]
        if len(centers) < 2 or not all(items):
            return None, None
        concentric = all(max(vals) - min(vals) <= .5 for vals in
                         ([d[key] for d in centers] for key in ("centerX", "centerY")))
        if metric == "concentric":
            return concentric, f"{ref}.pieLayouts"
        if ordered:
            return round(radii[ordered[1]][0] - radii[ordered[0]][1], 3), f"{ref}.pieLayouts"
        return None, None
    if "seriesId" in selector:
        indices = [j for j, s in enumerate(series) if s.get("seriesId") == selector["seriesId"]]
    elif selector.get("ring") in ("inner", "outer"):
        indices = [ordered[selector["ring"] == "outer"]] if ordered else []
    else:
        indices = list(range(len(series)))
    if len(indices) != 1:
        return None, None
    j, = indices
    painted = items[j]
    ref = f"{ref}.pieLayouts[{j}].items"
    if metric == "paintedCount":
        return len(painted), ref
    if metric == "paintedZeroCount":
        return sum(item.get("value") == 0 for item in painted), ref
    if not painted:
        return None, ref
    if metric in {"labelsComplete", "labelTexts"}:
        labels = [d.get("label") or {} for d in painted]
        if metric == "labelTexts":
            return [_visible_text_value(label, "text", "drawnText") for label in labels], ref
        if any(label.get("visible") and label.get("fullText") is None for label in labels):
            return None, ref
        return all(label.get("visible") and label.get("unclipped") and label.get("drawnText")
                   and label["drawnText"] == label["fullText"] for label in labels), ref
    vals = [d["sector"].get(metric) for d in painted]
    if metric == "startDeg":
        return vals[0], ref
    return (vals[0] if all(v == vals[0] for v in vals) else vals), ref


def _visible_text_value(measurement: dict, metric: str, text_key: str) -> Any:
    if not measurement.get("visible") or not measurement.get("unclipped"):
        return False  # Measured, but cannot satisfy a text or font requirement.
    return measurement.get(text_key if metric == "text" else metric)


def _browser_verdicts(requirements: list[dict], render: dict) -> list[dict]:
    verdicts = []
    for req in requirements:
        expect = req["expect"]
        metric = expect.get("metric")
        if not isinstance(metric, str) or metric not in DISPLAY_METRICS:
            continue
        spec = DISPLAY_METRICS[metric]
        unit, tolerance = spec.unit, spec.tolerance
        expected = expect.get("value")
        actual, ref = _browser_observation(render, req, metric)
        verdict = "unmeasured"
        if actual is not None and expected is not None and expect.get("unit", unit) == unit:
            def matches(value):
                if tolerance is not None:
                    if type(value) not in (int, float) or type(expected) not in (int, float):
                        return False
                    distance = (abs((value - expected + 180) % 360 - 180) if metric == "startDeg"
                                else abs(value - expected))
                    return math.isfinite(distance) and distance <= tolerance
                return type(value) is type(expected) and value == expected
            if not (isinstance(actual, list) and metric != "labelTexts" and any(v is None for v in actual)):
                values = actual if isinstance(actual, list) and metric != "labelTexts" else [actual]
                verdict = "met" if all(map(matches, values)) else "unmet"
        verdicts.append({"requirementId": req["id"], "metric": metric, "expected": expected,
                         "actual": actual, "tolerance": tolerance, "unit": unit, "evidenceRef": ref,
                         "verdict": verdict, "repairablePaths": []})
    return verdicts


def _canonical_numbers(value: Any) -> Any:
    """跨端规范化：整值浮点归一为整数（JS Number 无 int/float 区分）。"""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        return int(value)
    if isinstance(value, dict):
        return {k: _canonical_numbers(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical_numbers(v) for v in value]
    return value


def canonical_sha256(value: Any) -> str:
    """服务端规范 JSON 序列化后的 SHA-256（§3.5 哈希口径）。

    与渲染 worker 的 canonicalStringify 同口径：键排序、紧凑分隔符、
    UTF-8、整值浮点归一。跨端核对哈希依赖这几点完全一致。
    """
    material = json.dumps(_canonical_numbers(value), ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), default=str)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


@dataclass
class TrialIssue:
    """一条具体问题：stage + 目标/子项路径 + 原因（§3.5 issues 契约）。

    ``details``：G1 结构化诊断（code/actual/expected/suggestions 及截断元数据），
    随 observation 透传给模型；可为 None（既有调用不受影响）。
    """
    stage: str
    path: str
    message: str
    details: dict | None = None

    def as_dict(self) -> dict:
        out = {"stage": self.stage, "path": self.path, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out


@dataclass
class TrialOutcome:
    """一次试做的完整结果（成功或失败）。"""
    ok: bool
    code: str = ""
    issues: list[TrialIssue] = field(default_factory=list)
    # 成功字段
    trial_revision: int | None = None
    component_after: dict | None = None
    before: dict | None = None
    diff: list = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    supply: dict | None = None
    supply_reused: bool = False
    period: str = ""
    render: dict = field(default_factory=dict)
    proof: dict = field(default_factory=dict)
    preview_payload: dict | None = None   # 物化后的完整临时模板载荷
    dependency_impacts: list = field(default_factory=list)  # A1 结构化绑定影响
    # 供模型观察的摘要（不含完整数据行）
    observation: dict = field(default_factory=dict)
    example_input_digest: str = ""
    example_provenance: list[dict] = field(default_factory=list)
    template_id: str | None = None

    def issues_as_dicts(self) -> list[dict]:
        return [i.as_dict() for i in self.issues]


REQUIREMENTS_OMITTED = object()

#: C（20261227 §4）：可局部修正的静态错误码——协议/结构/供数结构问题在
#: 供数求值或渲染之前被拒，修正施加到深副本后重跑同一 execute 入口。
#: 依赖变化类失败（要求未满足/样例来源/渲染失败）不在此列。
REPAIRABLE_CODES = {"CANDIDATE_INVALID", "PLAN_INVALID", "SUPPLY_INVALID"}

#: C：修正路径白名单根（其余外层布局/绑定/硬要求/身份字段一律拒绝）。
REPAIR_ALLOWED_ROOTS = {"dataSlots", "displayDataPlan", "supply"}
#: C：稳定身份字段——局部修正不得改写（换 ID 属于删除+新增，须完整候选）。
_REPAIR_KEY = r"[A-Za-z_][A-Za-z_0-9-]*"
_REPAIR_PATH = re.compile(rf"{_REPAIR_KEY}(?:(?:\.{_REPAIR_KEY})|(?:\[[0-9]+\]))*")
_REPAIR_TOKEN = re.compile(rf"{_REPAIR_KEY}|\[([0-9]+)\]")


def _repair_tokens(path: str) -> tuple | None:
    if len(path) > 512 or not _REPAIR_PATH.fullmatch(path):
        return None
    return tuple(int(m[1]) if m[1] else m[0] for m in _REPAIR_TOKEN.finditer(path))


def _repair_path(tokens: tuple) -> str:
    return "".join(f"[{key}]" if isinstance(key, int) else ("." if i else "") + key
                   for i, key in enumerate(tokens))


def _center_repair_example(render: dict, chart: dict, series: dict, metric: str, expected: Any):
    """Convert a component-relative target only for a chart-local coordinate system."""
    absent = REQUIREMENTS_OMITTED
    if (metric == "concentric" or type(expected) not in (int, float) or not math.isfinite(expected)
            or any(k in series for k in ("coordinateSystem", "left", "right", "top", "bottom", "width", "height"))):
        return absent
    axis, size = ("top", "height") if "Y" in metric else ("left", "width")
    component_box = (render.get("target") or {}).get("bounds") or {}
    chart_box, canvas = chart.get("bounds") or {}, chart.get("canvasSize") or {}
    if any(type(x) not in (int, float) or not math.isfinite(x) for x in (
            component_box.get(axis), component_box.get(size), chart_box.get(axis), chart_box.get(size), canvas.get(size))):
        return absent
    if chart_box[size] <= 0 or canvas[size] <= 0:
        return absent
    offset = expected * component_box[size] / 100 if metric.endswith("Pct") else expected
    local = (component_box[axis] + offset - chart_box[axis]) * canvas[size] / chart_box[size]
    return round(local, 3) if 0 <= local <= canvas[size] else absent


def _render_repair_fields(component: dict, render: dict, selector: dict, verdict: dict):
    """Map worker evidence to typed leaves in the frozen definition, not projected data."""
    if not DISPLAY_METRICS[verdict["metric"]].repairs:
        return
    parts = selector.get("path", "$").split(".")
    prefix = ()
    item_ids = []
    node = component
    while parts[:2] == ["custom", "items"] and len(parts) >= 3:
        siblings = (node.get("custom") or {}).get("items") or []
        indices = [i for i, child in enumerate(siblings) if child.get("id") == parts[2]]
        if len(indices) != 1:
            return
        i, = indices
        item_ids.append(parts[2])
        prefix += ("custom", "items", i)
        node = siblings[i]
        parts = parts[3:]

    metric, expected = verdict["metric"], verdict["expected"]
    absent = REQUIREMENTS_OMITTED
    if node.get("type") == "table" and metric in _TABLE_METRICS:
        if metric in {"hasHeader", "bordered"}:
            yield prefix + ("table", "showHeader" if metric == "hasHeader" else "bordered"), {"type": "boolean"}, expected
        if metric == "borderScope":
            fact = component_contract.query_field_capability(
                {"componentType": "table", "field": "borderStyle.scope"}, expected, "")
            if fact["status"] == "supported":
                yield prefix + ("table", "borderStyle", "scope"), {"type": "string", "enum": fact["allowed"]}, expected
        table = node.get("table") or {}
        visible = [(i, col) for i, col in enumerate(table.get("columns") or []) if col.get("visible") is not False]
        index = selector.get("columnIndex")
        if metric in {"columnWidth", "swatchWidth", "swatchHeight"} and type(index) is int:
            index -= int(table.get("showRowNumber") is True)
            if 0 <= index < len(visible):
                i, col = visible[index]
                fmt = col.get("format", "text")
                field, leaf = ("columns[].width", ("width",)) if metric == "columnWidth" else (
                    "columns[].swatch.size", ("swatch", "size"))
                fact = component_contract.query_field_capability(
                    {"componentType": "table", "field": field, "columnFormat": fmt}, expected, "px")
                if fact["min"] is not None and fact["max"] is not None:
                    yield prefix + ("table", "columns", i) + leaf, {
                        "type": "number", "minimum": fact["min"], "maximum": fact["max"], "unit": "px"}, expected
    if metric == "fontSize" and node.get("type") == "text":
        block_id = selector.get("blockId") or (parts[2] if parts[:2] == ["text", "blocks"] and len(parts) > 2 else None)
        blocks = (node.get("text") or {}).get("blocks") or []
        indices = [i for i, b in enumerate(blocks) if block_id is None or b.get("id") == block_id]
        if len(indices) == 1:
            yield prefix + ("text", "blocks", indices[0], "style", "fontSize"), {
                "type": "number", "minimum": 8, "maximum": 72, "unit": "px"}, expected

    options = node.get("options")
    charts = render.get("charts") or []
    ref = re.fullmatch(r"charts\[(\d+)\](?:\.pieLayouts(?:\[(\d+)\]\.items)?|\.centerText\[(\d+)\])", verdict.get("evidenceRef") or "")
    if not isinstance(options, dict) or not ref:
        return
    ci = int(ref[1])
    if ci >= len(charts) or charts[ci].get("path") != item_ids:
        return
    if ref[3] is not None and metric == "fontSize":
        i = int(ref[3])
        title = options.get("title")
        if isinstance(title, list) or i == 0 and isinstance(title, dict):
            suffix = ("title", i) if isinstance(title, list) else ("title",)
            yield prefix + ("options",) + suffix + ("textStyle", "fontSize"), {
                "type": "number", "minimum": 1, "maximum": 256, "unit": "px"}, expected
    series = options.get("series") or []
    layouts = charts[ci].get("pieLayouts") or []
    selected = [layouts[int(ref[2])]] if ref[2] is not None and int(ref[2]) < len(layouts) else (
        layouts if ref[2] is None and metric in {"ringGap", "concentric"} else [])
    for measured in selected:
        index = measured.get("seriesIndex")
        if type(index) is not int or not 0 <= index < len(series):
            continue
        spec = series[index]
        if spec.get("type") != "pie" or ("id" in spec and str(spec["id"]) != str(measured.get("seriesId"))):
            continue
        base = prefix + ("options", "series", index)
        length = {"type": "length", "minimum": 0, "unit": "px|%"}
        if metric in {"innerRadius", "outerRadius", "ringGap"}:
            radius = spec.get("radius")
            if isinstance(radius, list) and len(radius) == 2:
                indices = (0, 1) if metric == "ringGap" else (int(metric == "outerRadius"),)
                for j in indices:
                    yield base + ("radius", j), length, expected if metric != "ringGap" else absent
            elif metric == "outerRadius" and not isinstance(radius, (dict, list)):
                yield base + ("radius",), length, expected
        if metric in {"centerX", "centerY", "centerXPct", "centerYPct", "concentric"}:
            center = spec.get("center")
            example = _center_repair_example(render, charts[ci], spec, metric, expected)
            if isinstance(center, list) and len(center) == 2:
                for j in ((0, 1) if metric == "concentric" else (int("Y" in metric),)):
                    yield base + ("center", j), length, example
        if metric == "clockwise":
            yield base + ("clockwise",), {"type": "boolean"}, expected
        if metric == "startDeg":
            yield base + ("startAngle",), {"type": "number", "unit": "deg"}, (90 - expected) % 360
        if metric == "labelsComplete" and expected is True:
            yield base + ("label", "show"), {"type": "boolean"}, True
            yield base + ("label", "width"), {"type": "number", "minimum": 1, "unit": "px"}, absent
            yield base + ("label", "position"), {"type": "string", "enum": ["inside", "outside"]}, absent
            for key in ("length", "length2"):
                yield base + ("labelLine", key), {"type": "number", "minimum": 0, "unit": "px"}, absent


def _repair_value_valid(value: Any, rule: dict) -> bool:
    kind = rule["type"]
    if kind == "boolean":
        return type(value) is bool
    if kind == "string":
        return isinstance(value, str) and value in rule["enum"]
    if kind == "length" and isinstance(value, str):
        return bool(re.fullmatch(r"(?:100(?:\.0+)?|\d{1,2}(?:\.\d+)?)%", value))
    return (type(value) in (int, float) and -1e6 <= value <= 1e6
            and rule.get("minimum", -1e6) <= value <= rule.get("maximum", 1e6))


class TrialService:
    """每次设计请求创建一个；工具与最终候选共用。"""

    def __init__(
        self, store, *, report_id: str, session_id: str, request_id: str,
        target_id: str, base_version: int, user: str,
        baseline_template: dict, conditions: dict | None = None,
        proposal_component: dict | None = None, proposal_supply: dict | None = None,
        proposal_period: str = "", proposal_params: dict | None = None,
        renderer: Any | None = None, viewport: dict | None = None,
        user_text: str = "",
        source_text: str | None = None,
        original_message_id: str = "",
        related_messages: dict[str, str] | None = None,
        stage_callback: Any | None = None,
        retained_requirements: list[dict] | None = None,
    ) -> None:
        self.store = store
        self.report_id = report_id
        self.session_id = session_id
        self.request_id = request_id
        self.target_id = str(target_id)
        self.base_version = int(base_version)
        self.user = user
        self.user_text = str(user_text or "")
        self.source_text = self.user_text if source_text is None else source_text
        self.original_message_id = original_message_id
        self.related_messages = dict(related_messages or {})
        self.stage_callback = stage_callback
        self.conditions = dict(conditions or {})
        self.renderer = renderer
        self.viewport = viewport or {"width": 480, "height": 270}
        self.trial_id = f"trial-{uuid.uuid4().hex[:10]}"
        self.trial = TrialWorkspace(
            report_id=report_id, target_id=self.target_id, base_version=self.base_version,
            baseline_template=baseline_template,
            proposal_component=proposal_component, proposal_supply=proposal_supply,
            user=user,
        )
        # 跨请求继承：有效草案的供数窗口与逐槽参数（§3.3 跨日续修）
        self.inherited_period = proposal_period
        self.inherited_params = dict(proposal_params or {})
        self._last_outcome: TrialOutcome | None = None
        self._request_supply: dict | None = None  # 本请求已固定的供数
        self._pending_review: dict | None = None
        self._sample_obligation_satisfied = False  # P0-2  # G4：复核待定状态（请求内）
        self._rejected_reviews: list[dict] = []  # Failed input/evidence, never a valid draft.
        self._retained_mandatory: dict[str, dict] = {
            r["id"]: copy.deepcopy(r) for r in (retained_requirements or [])
        }
        # C（20261227 §4）：最近一份可局部修正的失败输入快照（仅本次执行内存）。
        # 与 last_valid 分离；成功试做即失效；不落盘、不成为正式定义。
        self._pending_repair: dict | None = None
        self._cur_execute_input: dict | None = None
        self._repair_history: list[dict] = []

    # ------------------------------------------------------------------

    @property
    def baseline_component(self) -> dict | None:
        return self.trial.get_baseline_component()

    def _supply_context(self, supply_plan: dict | None, component: dict) -> tuple[str, dict, bool, dict | None]:
        """解析本轮供数窗口与逐槽参数；返回 (period, paramsBySlot, inherited, inheritedWindow)。

        候选未显式给出时沿用服务端条件（§3.3：纯样式/同数据角色修正
        复用逐项值——条件里的 paramsBySlot 是上一轮固化的供数参数）。
        跨午夜续修：候选与条件都没有显式时间输入时，直接沿用有效草案的
        已固定窗口（不按当前时钟重新解释「昨日」）。
        """
        supply_plan = supply_plan or {}
        explicit_window = supply_plan.get("window") if isinstance(supply_plan.get("window"), dict) else None
        explicit_period = str(supply_plan.get("period") or "")
        # 20261222：paramsBySlot 仅接受映射；execute 已在入口做严格结构校验，
        # 这里对服务端继承（conditions/历史签名）保持宽松缺省语义（旧记录兼容）。
        request_pb = supply_plan.get("paramsBySlot")
        conditions_pb = self.conditions.get("paramsBySlot")
        params_by_slot = dict(request_pb if isinstance(request_pb, dict) else
                              (conditions_pb if isinstance(conditions_pb, dict) else {}))
        inherited = False
        inherited_window = None
        # A2/A4.3：候选没有显式时间输入（含 conditions 继承的相对语义）时，
        # 一律优先沿用已保存窗口——跨午夜续修不再按当前时钟重新解释「昨日」。
        if not explicit_period and not explicit_window and self.trial.proposal_supply:
            prior = self.trial.proposal_supply or {}
            prior_window = prior.get("window") or {}
            iso_like = isinstance(prior_window.get("start"), str) \
                and "T" in str(prior_window.get("start"))
            if prior_window.get("start") and prior_window.get("end") and iso_like:
                # 模拟 ISO 窗：直接沿用（左闭右开）。
                inherited_window = {"start": prior_window["start"], "end": prior_window["end"]}
                period = str(prior_window.get("period") or self.inherited_period or "")
                inherited = True
            elif prior_window.get("period") or prior_window.get("catalogId"):
                # 绑定离线窗（展示格式）：绑定槽位数据由绑定查询决定，窗口随
                # 绑定固定；模拟槽位按其 period 正常解析，不沿用展示格式窗口。
                period = str(prior_window.get("period") or self.inherited_period or "")
                inherited = True
            for sig in prior.get("signatures") or []:
                slot_id = sig.get("slotId")
                if slot_id and sig.get("params"):
                    params_by_slot.setdefault(slot_id, sig["params"])
        period = explicit_period or self.conditions.get("period") or ""
        if not period and self.inherited_period:
            period = self.inherited_period
            inherited = True
            for sig in (self.trial.proposal_supply or {}).get("signatures") or []:
                slot_id = sig.get("slotId")
                if slot_id and sig.get("params"):
                    params_by_slot.setdefault(slot_id, sig["params"])
        if not params_by_slot and self.inherited_params:
            params_by_slot = dict(self.inherited_params)
            inherited = True
        if not period and not inherited_window:
            period = "yesterday"
        return period, params_by_slot, inherited, (explicit_window or inherited_window)

    def _resolve_supply(self, component: dict, period: str, params_by_slot: dict,
                        window: dict | None = None,
                        examples: dict | None = None) -> tuple[dict, bool]:
        """固定供数（关卡 C 统一入口）：bound+simulated 全量签名后复用。"""
        supply = resolve_component_supply(
            component, period=period, params_by_slot=params_by_slot, window=window,
            report_id=self.report_id, examples=examples)
        if (supply.get('plan') or {}).get('problems'):
            return supply, False
        if component.get('displayDataPlan'):
            # Reuse only a result equal to fresh evaluation, never old signatures alone.
            prior = self._request_supply or self.trial.proposal_supply or {}
            if prior.get('signatures') == supply['signatures'] and prior.get('results') == supply['results']:
                return prior, True
            return supply, False
        signature_ids = {s.get("slotId") for s in supply.get("signatures") or []}

        if component.get("dataSlots") and supply.get("signatures"):
            if self._request_supply is not None:
                prev = {s.get("slotId"): s for s in self._request_supply.get("signatures") or []}
                if set(prev) == signature_ids and \
                        all(prev.get(s.get("slotId")) == s for s in supply.get("signatures") or []):
                    return self._request_supply, True
            prior = self.trial.proposal_supply or {}
            prior_sigs = {s.get("slotId"): s for s in prior.get("signatures") or []}
            if prior.get("results") and set(prior_sigs) == signature_ids and \
                    all(prior_sigs.get(s.get("slotId")) == s for s in supply.get("signatures") or []):
                return prior, True
            reused = self.store.supply_by_identity(
                self.target_id, supply.get("signatures") or [], report_id=self.report_id)
            if reused is not None and set(
                    s.get("slotId") for s in reused.get("signatures") or []) == signature_ids:
                return reused, True
        return supply, False

    def _record_phase(self, phase: str, status: str, **fields: Any) -> None:
        if self.stage_callback is not None:
            self.stage_callback(phase, status=status, **fields)

    @staticmethod
    def _displayed_source_fields(after: dict, plan: dict) -> dict[str, set[str]]:
        outputs = {item.get("slotId"): item.get("from") for item in plan.get("outputs") or []}
        visible: dict[str, set[str]] = {}
        for ref in after.get("slotReferences") or []:
            ds_id = ref.get("slotId")
            if not isinstance(ds_id, (str, int, float, bool, type(None))):
                continue  # P0-1：非 hashable slotId 跳过而非替换
            visited = set()
            while ds_id in outputs and ds_id not in visited:
                visited.add(ds_id)
                ds_id = outputs[ds_id]
            if not ds_id:
                continue
            keys = visible.setdefault(ds_id, set())
            keys.update(v for k in ("nameField", "valueField") if isinstance(v := ref.get(k), str))
            if ref.get("slot") != "table":
                continue
            target = after
            for item_id in ref.get("path") or []:
                target = next((i for i in (target.get("custom") or {}).get("items") or []
                               if i.get("id") == item_id), {})
            for column in (target.get("table") or {}).get("columns") or []:
                keys.update(field for _, field in table_text_fields(column) if isinstance(field, str))
                swatch = column.get("swatch") or {}
                keys.update(v for k in ("colorField", "labelField")
                            if isinstance(v := swatch.get(k), str))
        return visible


    def _has_bound_row_supply(self, after: dict) -> bool:
        """候选行槽位存在有效离线绑定（合法绑定保持只读，不要求样例）。"""
        try:
            for slot in after.get("dataSlots") or []:
                if not isinstance(slot, dict) or slot.get("valueType") != "rows":
                    continue
                bindings = slot.get("dataBindings")
                if isinstance(bindings, list) and bindings:
                    return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _resolve_examples(self, supply_plan: dict | None, after: dict):
        """Resolve the sources before supply is computed or reused."""
        from app.services.example_provenance import resolve_example_provenance
        plan = after.get("displayDataPlan") or {}
        supply_plan = supply_plan or {}
        outcome = resolve_example_provenance(
            self.source_text, plan, supply_plan.get("examples"), supply_plan.get("exampleRefs"),
            request_id=self.request_id, client_message_id=self.original_message_id,
            related_messages=self.related_messages,
            displayed_keys=self._displayed_source_fields(after, plan))
        # G2.1：请求内核验过的样例 → 本轮后续重试的样例义务已满足。
        if getattr(outcome, "ok", False) and any(
                rows for rows in (getattr(outcome, "rows", None) or {}).values()):
            self._sample_obligation_satisfied = True
        # G2.1（20261227）：请求内核验过的样例 → 本轮后续重试的样例义务已满足
        # （可省略 plan/supply 而继承请求级事实）。
        if getattr(outcome, "ok", False) and any(
                rows for rows in (getattr(outcome, "rows", None) or {}).values()):
            self._sample_obligation_satisfied = True
        return outcome

    def _declared_outputs(self, after: dict, supply: dict) -> dict:
        """计划求值的最终槽位值（投影核对以声明为准；不含中间输出）。

        直接读供数结果集中 source=displayPlan 的槽位载荷：行集合与标量
        均为求值后的确切内容。"""
        plan = after.get("displayDataPlan")
        if not (isinstance(plan, dict) and isinstance(plan.get("outputs"), list)):
            return {}
        slot_ids = {s.get("id") for s in after.get("dataSlots") or []}
        out: dict[str, Any] = {}
        for entry in plan.get("outputs") or []:
            if not isinstance(entry, dict):
                continue
            slot_id = entry.get("slotId")
            if slot_id not in slot_ids:
                continue
            payload = (supply.get("results") or {}).get(slot_id)
            if not isinstance(payload, dict) or payload.get("source") != "displayPlan":
                continue
            if isinstance(payload.get("rows"), list):
                out[slot_id] = payload["rows"]
            elif "value" in payload:
                out[slot_id] = payload["value"]
        return out

    def _render_context_hash(self, baseline_template: dict, after: dict) -> str:
        grid = baseline_template.get("grid")
        accent = baseline_template.get("accent")
        return canonical_sha256({
            "grid": grid, "accent": accent, "targetLayout": after.get("layout"),
            "viewport": self.viewport, "rendererVersion": RENDERER_VERSION,
            "measurementVersion": BROWSER_MEASUREMENT_VERSION,
        })

    async def _run_render(self, payload_template: dict, supply: dict) -> dict:
        """调用注入的渲染器；未配置时记录 SKIPPED（A4 证据由真实链路提供）。"""
        if self.renderer is None:
            return {"status": "SKIPPED", "reason": "RENDERER_NOT_CONFIGURED",
                    "rendererVersion": RENDERER_VERSION, "viewport": self.viewport}
        render_input = {
            "payload": payload_template, "targetId": self.target_id,
            "rendererVersion": RENDERER_VERSION, "viewport": self.viewport,
            "supplyDigest": {
                "dataIdentity": supply.get("data_identity") or supply.get("dataIdentity"),
                "generatorVersion": supply.get("generator_version") or supply.get("generatorVersion"),
                "window": supply.get("window"),
            },
        }
        expected_input_hash = canonical_sha256(render_input)
        started = time.monotonic()
        try:
            result = await self.renderer.render(render_input, expected_input_hash=expected_input_hash)
        except Exception as exc:
            if isinstance(exc, (RenderTimeoutError, RenderInfraError)) and hasattr(exc, 'diagnostic'):
                raise
            raise render_failure(exc, started) from exc
        if not isinstance(result, dict):
            return {"status": "FAILED", "stage": "infra",
                    "reason": "RENDERER_BAD_RESPONSE", "rendererVersion": RENDERER_VERSION}
        got = result.get("renderInputHash")
        if got is not None and got != expected_input_hash:
            return {"status": "FAILED", "stage": "infra", "reason": "RENDER_INPUT_HASH_MISMATCH",
                    "expected": expected_input_hash, "actual": got,
                    "rendererVersion": RENDERER_VERSION}
        result.setdefault("rendererVersion", RENDERER_VERSION)
        result.setdefault("viewport", self.viewport)
        return result

    # ------------------------------------------------------------------

    def reuse_if_same(self, component_after_raw: dict, supply_plan: dict | None = None,
                      *, requirements: Any = REQUIREMENTS_OMITTED) -> TrialOutcome | None:
        """最终候选与 lastValid 的 component 哈希相同且供数计划一致时复用结果（§3.6）。

        G4（20261224）：复用命中也必须检查本次要求身份——要求清单变化时
        不得沿用旧结论（旧观察是在旧要求下取得的）。"""
        last = self._last_outcome
        if (self._rejected_reviews or self._pending_review is not None or last is None
                or not last.ok or last.component_after is None):
            return None
        if (not isinstance(component_after_raw, dict) or component_after_raw.get("id") is None
                or str(component_after_raw["id"]) != str(self.target_id)):
            return None
        last_req_digest = (last.observation or {}).get("requirements", {}).get("digest") or ""
        try:
            # B（20261227 §3）：复用入口与 execute 共用同一规范化规则——
            # 省略缺省字段的候选先规范化再比较哈希，语义相同则命中复用。
            # 链路与 execute 步骤 2 完全一致（normalize → inherit_bindings）。
            from app.services.candidate_normalization import normalize_model_input
            baseline = self.trial.get_baseline_component()
            normalized_raw, norm_problems = normalize_model_input(baseline, component_after_raw)
            if norm_problems:
                return None  # 交给 execute 报准确的结构化错误
            before = normalize_component(copy.deepcopy(baseline))
            after = normalize_component(copy.deepcopy(normalized_raw))
            after["id"] = before["id"]
            after = normalize_component(inherit_bindings(copy.deepcopy(baseline), after))
            from app.services.display_requirements import requirements_digest
            effective, req_issues, conflicts, _ = self._resolve_requirements(requirements, after)
            if req_issues or conflicts or requirements_digest(effective) != last_req_digest:
                return None
        except Exception:  # noqa: BLE001 — 结构异常交给 execute 报具体错误
            return None
        if canonical_sha256(after) != canonical_sha256(last.component_after):
            return None
        if last.proof.get("contextHash") != self._render_context_hash(self.trial.baseline_template, after):
            return None
        if any("metric" in r["expect"] for r in effective) and (
            (last.render.get("target") or {}).get("measurementVersion") != BROWSER_MEASUREMENT_VERSION
        ):
            return None
        # 20261222 定向补修：复用入口与工具/直接候选共用**同一份**规则——
        # 在任何宽松比较之前先跑 validate_supply_plan（原始值，不做 or {} 洗白）。
        # 显式 false/0/""/[]/父层标量/逐槽标量等非法输入一律返回 None，
        # 让调用方完整执行一次并由 execute 返回 SUPPLY_INVALID+路径；
        # 严禁非法输入被当成缺省或复用 lastValid 冒充通过。此前此处只有
        # 父层/pb 两层临时类型检查，逐槽值等规则与 execute 不一致。
        supply_errors = simulated_data.validate_supply_plan(supply_plan, last.component_after)
        if supply_errors:
            return None
        plan = supply_plan if isinstance(supply_plan, dict) else {}
        if last.example_input_digest and self._example_input_digest(plan) != last.example_input_digest:
            return None
        plan_pb = plan.get("paramsBySlot")
        if plan_pb is not None and not isinstance(plan_pb, dict):
            return None
        last_plan = (last.observation or {}).get("supplyPlan") or {}
        if str(plan.get("period") or "") != str(last_plan.get("period") or ""):
            return None
        # 逐槽参数映射比较（防御历史遗留的非映射值：按缺省处理，不抛异常）
        last_pb = (last_plan or {}).get("paramsBySlot")
        plan_pb_norm = dict(plan_pb) if isinstance(plan_pb, dict) else {}
        last_pb_norm = dict(last_pb) if isinstance(last_pb, dict) else {}
        if plan_pb_norm != last_pb_norm:
            return None
        # A2：显式 supply.window 与已接受试做的实际窗口不同 → 不得复用旧结果。
        plan_window = plan.get("window") if isinstance(plan.get("window"), dict) else None
        last_window = (last.supply or {}).get("window") or {}
        if plan_window or last_window:
            if (plan_window or {}).get("start") != last_window.get("start") or \
                    (plan_window or {}).get("end") != last_window.get("end"):
                return None
        return last

    # ------------------------------------------------------------------
    # C（20261227 §4）：局部修正——attemptId + repairs
    # ------------------------------------------------------------------

    def _repair_binding(self) -> tuple:
        return (self.user, self.report_id, self.target_id, self.base_version,
                self.session_id, self.request_id, self.trial_id)

    def discard_repair(self) -> None:
        self._pending_repair = None
        self._cur_execute_input = None
        self._repair_history.clear()

    def progress_key(self, code: str, issues=(), *, review=None, verdict=None) -> str:
        """Compare effective input and stable evidence, not newly issued IDs or screenshots."""
        raw = self._cur_execute_input or {}
        facts = (review or {}).get("facts") or {}
        identity = (review or {}).get("candidateIdentity") or {}
        rows = [{k: v.get(k) for k in ("requirementId", "metric", "verdict", "expected", "actual", "evidenceRef")}
                for v in facts.get("programVerdicts", [])]
        errors = [(i.stage, i.path, (i.details or {}).get("code"),
                   (i.details or {}).get("expected"), (i.details or {}).get("actual")) for i in issues]
        result = verdict or {}
        return canonical_sha256([
            code, identity.get("componentHash") or raw.get("component_after"),
            identity.get("supplyHash") or raw.get("supply_plan"),
            (review or {}).get("requirementVersion"), self.requirements_identity()["version"],
            errors, rows, sorted(v["requirementId"] for v in result.get("unmet", [])),
            sorted(o["quote"] for o in result.get("omissions", [])),
        ])

    def pending_repair_info(self) -> dict | None:
        """仅报告当前尝试可修的具体叶子与可用示例。"""
        snap = self._pending_repair
        if not snap or snap["binding"] != self._repair_binding():
            return None
        info = {"attemptId": snap["attemptId"], "failCode": snap["failCode"],
                "paths": [_repair_path(path) for path in snap["paths"]],
                "instruction": "优先调用试做工具，只交 attemptId 和 repairs；仅使用给定 paths。"
                               "省略 requirements 继承，不要回传复核结论；无法局部表达时再交完整候选。"}
        if "fields" in snap:
            info.update(fields=list(copy.deepcopy(snap["fields"]).values()),
                        requirementVersion=snap["requirementVersion"],
                        candidateIdentity=copy.deepcopy(snap["candidateIdentity"]))
        if snap.get("slotInsertions"):
            info["allowedValues"] = {_repair_path(path): list(values)
                                     for path, values in snap["slotInsertions"].items()}
        if snap["example"] is not None:
            info["example"] = {"attemptId": snap["attemptId"],
                               "repairs": [copy.deepcopy(snap["example"])]}
        return info

    @staticmethod
    def _resolve_repair_target(comp: dict, supply: Any, tokens: tuple, *, measured=False,
                               slot_insertion=False):
        """以原始候选的字典键和数组位置解析，不允许替换容器或身份。"""
        root, *tail = tokens
        if any(key in {"__proto__", "constructor", "prototype"} for key in tokens):
            return None, "REPAIR_FIELD_FORBIDDEN"
        output_slot_id = (len(tokens) == 4 and tokens[:2] == ("displayDataPlan", "outputs")
                          and isinstance(tokens[2], int) and tokens[-1] == "slotId")
        if output_slot_id != slot_insertion:
            return None, "REPAIR_FIELD_FORBIDDEN"
        if not measured and (root not in REPAIR_ALLOWED_ROOTS or len(tokens) < 2
                or not isinstance(tokens[-1], str)
                or (tokens[-1] in {"id", "slotId", "rowKey", "source", "from"} and not output_slot_id)
                or (root == "supply" and tokens[1] in {"examples", "exampleRefs"})):
            return None, "REPAIR_FIELD_FORBIDDEN"
        doc, keys = (supply, tail) if root == "supply" else (comp, tokens)
        for key in keys[:-1]:
            if isinstance(key, int):
                if not isinstance(doc, list) or key >= len(doc):
                    return None, "REPAIR_PATH_OUT_OF_BOUNDS"
            elif not isinstance(doc, dict) or key not in doc:
                return None, "REPAIR_PATH_MISSING"
            doc = doc[key]
        leaf = keys[-1]
        if isinstance(leaf, int):
            if not isinstance(doc, list) or leaf >= len(doc):
                return None, "REPAIR_PATH_OUT_OF_BOUNDS"
        elif not isinstance(doc, dict):
            return None, "REPAIR_PATH_INVALID"
        if output_slot_id and leaf in doc:
            return None, "REPAIR_FIELD_FORBIDDEN"
        return (doc, leaf), None

    @staticmethod
    def _repair_offer(issue, tokens, parent, key):
        """缺字段仅接受有契约示例的诊断；不把任意对象形状变成可写字段。"""
        details = issue.details or {}
        examples = details.get("example")
        example = examples.get(issue.path, REQUIREMENTS_OMITTED) if isinstance(examples, dict) else REQUIREMENTS_OMITTED
        if key not in parent and example is REQUIREMENTS_OMITTED:
            return False, example
        if key == "op" and tokens[:2] == ("displayDataPlan", "outputs"):
            # 计划的通用示例可能是 count；已有投影字段时示例应保留其行集语义。
            if isinstance(parent.get("fields"), list) and parent["fields"]:
                example = "project"
            else:
                example = REQUIREMENTS_OMITTED
        # 允许修正明确类型的 data plan 字段数组，但不允许用它携带对象。
        if tokens[:2] == ("displayDataPlan", "outputs") and key == "fields" and len(tokens) == 4:
            return True, example
        if isinstance(parent.get(key), (dict, list)) and example is REQUIREMENTS_OMITTED:
            return False, example
        return not isinstance(example, (dict, list)), example

    def build_repaired_candidate(self, attempt_id: Any, repairs: Any):
        """核对并施加局部修正（全有或全无）。

        返回 (component_after, supply_plan, requirements, issues, hint)。
        issues 非空时前三项为 None；hint 为空串或重复错误的换路引导。修正只落在深副本上，经完整 execute 重跑；待修输入
        本身不成为正式定义、有效修订或用户可见草案。
        """
        issues: list[TrialIssue] = []
        snap = self._pending_repair
        if not snap:
            issues.append(TrialIssue(
                "repair", "$",
                "当前没有可局部修正的待修输入（首次试做、普通咨询或上次失败"
                "已失效）。请提交完整候选 componentAfter。",
                details={"code": "REPAIR_NO_TARGET"}))
            return None, None, REQUIREMENTS_OMITTED, issues, ""
        if snap["binding"] != self._repair_binding() or attempt_id != snap["attemptId"]:
            issues.append(TrialIssue(
                "repair", "attemptId",
                f"待修尝试 {str(attempt_id or '')!r} 不存在或已过期"
                f"（当前可修：{snap['attemptId']}，失败代码 {snap['failCode']}）。"
                "请提交完整候选 componentAfter，或改用当前 attemptId。",
                details={"code": "REPAIR_STALE_ATTEMPT",
                         "current": snap["attemptId"]}))
            return None, None, REQUIREMENTS_OMITTED, issues, ""
        if not isinstance(repairs, list) or not repairs:
            issues.append(TrialIssue(
                "repair", "repairs", "repairs 必须是非空数组（每项 {path, value}）",
                details={"code": "REPAIR_INVALID_ITEM"}))
            return None, None, REQUIREMENTS_OMITTED, issues, ""
        comp = copy.deepcopy(snap["component_after"])
        supply = copy.deepcopy(snap["supply_plan"])
        plans: list = []
        seen_paths: set[tuple] = set()
        inserted_slot_ids: set[str] = set()
        for i, rep in enumerate(repairs):
            where = f"repairs[{i}]"
            if not isinstance(rep, dict) or not isinstance(rep.get("path"), str) \
                    or not rep.get("path").strip():
                issues.append(TrialIssue(
                    "repair", f"{where}.path",
                    "修正项必须是 {path, value} 对象且 path 为非空字符串",
                    details={"code": "REPAIR_INVALID_ITEM"}))
                continue
            if "value" not in rep:
                issues.append(TrialIssue("repair", f"{where}.value", "必须提供 value；null 与字段省略不同",
                                         details={"code": "REPAIR_INVALID_ITEM"}))
                continue
            path = rep["path"]
            tokens = _repair_tokens(path)
            if tokens is None:
                issues.append(TrialIssue(
                    "repair", f"{where}.path", "路径需完整匹配，例如 dataSlots[1].precision",
                    details={"code": "REPAIR_PATH_INVALID"}))
                continue
            if any(tokens[:len(old)] == old or old[:len(tokens)] == tokens for old in seen_paths):
                issues.append(TrialIssue(
                    "repair", f"{where}.path", f"路径 {path} 重复或与祖先/后代冲突；同批全有或全无",
                    details={"code": "REPAIR_PATH_CONFLICT"}))
                continue
            seen_paths.add(tokens)
            rule = (snap.get("fields") or {}).get(tokens)
            slot_values = snap.get("slotInsertions", {}).get(tokens)
            target, code = self._resolve_repair_target(comp, supply, tokens, measured=rule is not None,
                                                       slot_insertion=slot_values is not None)
            if code is None and tokens not in snap["paths"]:
                code = "REPAIR_PATH_NOT_OFFERED"
            value = rep["value"]
            if code is None and slot_values is not None:
                if not isinstance(value, str) or value not in slot_values or value in inserted_slot_ids:
                    issues.append(TrialIssue("repair", f"{where}.value", "请选择给定的兼容槽位，同批不得重复分配",
                                             details={"code": "REPAIR_VALUE_INVALID", "path": _repair_path(tokens),
                                                      "allowedValues": list(slot_values)}))
                    continue
                inserted_slot_ids.add(value)
            if code is None and rule and not _repair_value_valid(value, rule):
                issues.append(TrialIssue("repair", f"{where}.value", "修正值不符合已签发的类型、范围或单位",
                                         details={"code": "REPAIR_VALUE_INVALID", "path": _repair_path(tokens)}))
                continue
            if code is None and isinstance(value, (dict, list)) and not (
                tokens[:2] == ("displayDataPlan", "outputs") and tokens[-1] == "fields"
                and len(tokens) == 4 and isinstance(value, list) and all(isinstance(v, str) for v in value)
            ):
                code = "REPAIR_FIELD_FORBIDDEN"
            if code:
                issues.append(TrialIssue("repair", f"{where}.path",
                                         f"不能修正 {_repair_path(tokens)}；请使用本次列出的可修叶子或提交完整候选",
                                         details={"code": code, "path": _repair_path(tokens)}))
            else:
                plans.append((target, copy.deepcopy(value)))
        if issues:
            return None, None, REQUIREMENTS_OMITTED, issues, ""
        for (container, key), value in plans:
            container[key] = value
        # 实测修正用候选与裁决判断进度，不把连续修改同一路径误认为停滞。
        if "fields" in snap:
            return comp, supply, copy.deepcopy(snap["requirements"]), issues, ""
        # Legacy static repair hint.
        sig = (snap["issueSignature"], tuple(sorted(map(_repair_path, seen_paths))))
        repeated = bool(self._repair_history and self._repair_history[-1]["sig"] == sig
                        and self._repair_history[-1]["attemptId"] != attempt_id)
        self._repair_history[:] = [{"sig": sig, "attemptId": attempt_id}]
        hint = ("连续相同修正未改变失败代码；请改用不同的合法修正方式"
                "（核对可修字段与失败路径后再提交），或提交完整候选。") if repeated else ""
        reqs = snap["requirements"]
        return comp, supply, (reqs if reqs is REQUIREMENTS_OMITTED else copy.deepcopy(reqs)), issues, hint

    # ------------------------------------------------------------------

    def retained_requirements(self) -> list[dict]:
        """只导出当前请求已核实的硬要求。"""
        return copy.deepcopy(list(self._retained_mandatory.values()))

    def requirements_identity(self) -> dict:
        from app.services.display_requirements import requirement_version

        requirements = self.retained_requirements()
        return {"version": requirement_version(requirements, base_version=self.base_version),
                "ids": [req["id"] for req in requirements]}

    @staticmethod
    def _example_input_digest(plan: dict) -> str:
        return canonical_sha256({key: plan.get(key) for key in ("examples", "exampleRefs")})

    def _resolve_requirements(self, submitted: Any, component: dict) -> tuple:
        """合并省略语义。显式数组仍必须是完整清单。此步骤不写状态。"""
        from app.services import display_requirements as dr

        retained = self.retained_requirements()
        unavailable = dr.unresolved_retained_targets(retained, component)
        if submitted is REQUIREMENTS_OMITTED:
            return retained, [], unavailable, {}
        effective, issues = dr.normalize_requirements(
            submitted, user_text=self.source_text, original_message_id=self.original_message_id,
            related_messages=self.related_messages, component=component)
        effective, conflicts, additions = dr.reconcile_requirements(
            effective, self._retained_mandatory, origin=self.original_message_id or "current")
        return effective, issues, conflicts | unavailable, additions

    def invalidate_candidate(self) -> None:
        """较新的尝试使待复核凭据失效，保留既有有效工作副本。"""
        self._pending_review = None
        self._last_outcome = None
        self._pending_repair = None

    async def execute(
        self, component_after_raw: Any, supply_plan: dict | None = None,
        *, requirements: Any = REQUIREMENTS_OMITTED, template_id: str | None = None,
        template_scope: str = "", template_positive_rows: int = 0,
    ) -> TrialOutcome:
        """统一试做入口：核对 → 校验 → 需求/计划静态检查 → 供数 → 填数核对
        → 渲染 → attempt → 凭据。G1：静态拒绝发生在供数或 Chrome 前。"""
        # 新尝试即使在静态阶段失败，也不能回头用旧复核推进旧候选。
        self.invalidate_candidate()
        # C（20261227 §4）：记录本次原始输入，静态失败时登记为待修快照。
        # 入口先失效旧快照：本轮若在更深处（依赖/渲染）失败，旧修正目标不再安全。
        self._cur_execute_input = {
            "component_after": copy.deepcopy(component_after_raw),
            "supply_plan": copy.deepcopy(supply_plan),
            "requirements": (REQUIREMENTS_OMITTED if requirements is REQUIREMENTS_OMITTED
                             else copy.deepcopy(requirements)),
        }
        issues: list[TrialIssue] = []
        baseline = self.trial.get_baseline_component()
        if baseline is None:
            return TrialOutcome(ok=False, code="TARGET_GONE", issues=[
                TrialIssue("scope", "$", f"目标组件 {self.target_id} 不存在")])

        # 1) 原始目标核对：先看原始 id 再规范化（§2：不覆盖候选 id）
        if not isinstance(component_after_raw, dict):
            return TrialOutcome(ok=False, code="CANDIDATE_INVALID", issues=[
                TrialIssue("contract", "$", "componentAfter 必须是组件定义对象")])
        raw_id = component_after_raw.get("id")
        if raw_id is None:
            issues.append(TrialIssue("contract", "id", "componentAfter 缺少 id，请携带目标组件 id"))
            return self._fail("CANDIDATE_INVALID", issues)
        if str(raw_id) != str(self.target_id):
            issues.append(TrialIssue(
                "scope", "id", f"候选目标 {raw_id} 与授权目标 {self.target_id} 不一致，禁止伪造其他目标"))
            return self._fail("CANDIDATE_INVALID", issues)

        # 1.5) 模型输入副本统一规范化（B，20261227 §3）：工具、直接 candidate、
        # 修正重试与 reuse_if_same 共用同一规则。槽位省略字段按稳定 ID 继承
        # 存量设置，新槽对齐前端自动声明确省默认；displayDataPlan 只补可唯一
        # 证明的缺省版本/来源/slotId。显式错类型/非法枚举/越界/冲突在此给出
        # 准确路径+收到类型+允许值+最短修正示例，不进入供数或渲染。
        from app.services.candidate_normalization import normalize_model_input
        component_after_raw, norm_problems = normalize_model_input(baseline, component_after_raw)
        if norm_problems:
            self.trial.attempt_failed(component_after_raw, "CANDIDATE_INVALID")
            return self._fail("CANDIDATE_INVALID", [
                TrialIssue("contract", p["path"], p["message"], details=p)
                for p in norm_problems])

        # 2) 结构校验：相对正式基线的范围与有效性（外层 id/layout 保护）
        before = normalize_component(copy.deepcopy(baseline))
        try:
            after = normalize_component(copy.deepcopy(component_after_raw))
            after["id"] = before["id"]
            # 候选省略存量绑定时，按身份继承根组件与嵌套子项的绑定。
            after = normalize_component(inherit_bindings(copy.deepcopy(baseline), after))
            errors, diff_paths, contract_issues = component_contract.validate_component_changes_structured(before, after)
        except Exception as exc:  # noqa: BLE001
            return TrialOutcome(ok=False, code="CANDIDATE_INVALID", issues=[
                TrialIssue("contract", "$", f"组件定义无法规范化：{exc}")])

        # 组件路径相对 componentAfter；要求路径以 requirements 为前缀。
        # 两者独立，只有静态预检都通过才执行依赖检查和供数/渲染。
        from app.services import display_requirements, display_data_plan, display_projection
        requirements, req_issues, conflicts, additions = self._resolve_requirements(requirements, after)
        if len(self._retained_mandatory) + len(additions) <= display_requirements.MAX_REQUIREMENTS:
            self._retained_mandatory.update(copy.deepcopy(additions))
        else:
            req_issues.append(display_requirements.RequirementIssue(
                "requirements", "保留要求与本轮新增要求合计超出清单上限；请核对重复条目",
                {"code": "REQUIREMENTS_LIMIT", "limit": display_requirements.MAX_REQUIREMENTS}))
        issues.extend(TrialIssue("contract", i["path"], i["message"], details=i)
                      for i in contract_issues)
        issues.extend(TrialIssue("plan", i.path, i.message,
                                 details={**(i.details or {}), "path": i.path})
                      for i in req_issues)
        if issues:
            code = "CANDIDATE_INVALID" if errors or contract_issues else "REQUIREMENTS_INVALID"
            self.trial.attempt_failed(after, code)
            return self._fail(code, list({(i.stage, i.path, i.message): i for i in issues}.values()))
        # 复核否决只影响复用，硬要求始终以同一份权威清单做对照。
        for rid, conflict in conflicts.items():
            if conflict.get("reason") == "targetUnavailable":
                target = conflict["retainedTarget"]
                issues.append(TrialIssue(
                    "review", "requirements.target.path",
                    f"要求 {rid} 的冻结目标 {target['path']} 在候选中不存在。"
                    "恢复原子组件及其稳定 ID 层级，再省略 requirements 继承；仅修改清单不能修复此错误。",
                    details={"code": "REQUIREMENTS_UNMET", "requirementId": rid,
                             "path": "requirements.target.path", **conflict}))
                continue
            issues.append(TrialIssue(
                "review", "requirements", f"要求 {rid} 必须保留，不能删除或降级。"
                "请修正候选并省略 requirements 以继承已有要求，或提交含原要求的完整清单。",
                details={"code": "REQUIREMENTS_UNMET", "requirementId": rid, "path": "requirements", **conflict}))
        if issues:
            self.trial.attempt_failed(after, "REQUIREMENTS_UNMET")
            return self._fail("REQUIREMENTS_UNMET", issues)
        dependency_impacts = binding_impacts(before, after)
        req_version = display_requirements.requirement_version(
            requirements, base_version=self.base_version)
        if display_requirements.plan_required(after, before, requirements) and \
                not any(r.get("mandatory", True) for r in requirements):
            # 复杂请求缺清单：反馈补齐，不进入供数/渲染（G1.2）。
            self.trial.attempt_failed(after, "PLAN_REQUIRED")
            return self._fail("PLAN_REQUIRED", [TrialIssue(
                "plan", "$",
                "本次候选涉及共享数据/多位置联动/交互或精确几何，需要提交 requirements"
                "清单（每条含 id、source 原文片段、target、expect、evidence）；"
                "不得省略清单跳过核对",
                details={"code": "PLAN_REQUIRED", "retryable": True})])
        # G2.1（20261227）：候选携带行数据槽位却无数据计划/用户样例，且本轮
        # 原文存在行级样例信号（分类-数值行结构）→ 拒绝模拟填充。
        _plan = after.get("displayDataPlan") if isinstance(after.get("displayDataPlan"), dict) else None
        _plan_has_user_example = bool(_plan) and any(
            isinstance(d, dict) and d.get("source") == "userExample"
            for d in (_plan.get("datasets") or []))
        _needs_rows = any(
            isinstance(s, dict) and s.get("valueType") == "rows"
            for s in after.get("dataSlots") or [])
        if _needs_rows and not _plan_has_user_example and \
                not self._has_bound_row_supply(after) and \
                not getattr(self, "_sample_obligation_satisfied", False):
            from app.services.example_provenance import detect_sample_signal
            _signal = detect_sample_signal(self.source_text or self.user_text or "")
            if _signal:
                self.trial.attempt_failed(after, "SAMPLE_SOURCE_REQUIRED")
                return self._fail("SAMPLE_SOURCE_REQUIRED", [TrialIssue(
                    "plan", "$",
                    "用户原文包含明确的数据样例"
                    f"（{_signal['rowSpanCount']} 行，数值 {','.join(_signal['distinctValues'][:6])}），"
                    "但候选未声明数据计划（displayDataPlan.datasets[].source="
                    'userExample）且未在 supply 中携带样例行。用户已给数据不得'
                    "以模拟值替代：请提交数据计划并在 supply.examples/exampleRefs"
                    " 中逐行引用原文样例（保留全部行、零值与颜色）。",
                    details={"code": "SAMPLE_SOURCE_REQUIRED", "retryable": True,
                             "signalRows": _signal["rowSpanCount"],
                             "sampleRows": _signal["sampleRows"]})])

        plan_contract_problems = display_data_plan.validate_display_data_plan(
            after.get("displayDataPlan"))
        if plan_contract_problems:
            self.trial.attempt_failed(after, "PLAN_INVALID")
            return self._fail("PLAN_INVALID", [
                TrialIssue("plan", path, message,
                           details={"code": "PLAN_INVALID", "retryable": True})
                for path, message in plan_contract_problems])

        # 2.5) 供数计划结构校验（20261222 任务书 §2）：模型输入的 supply 必须是
        # 对象、paramsBySlot 必须是「槽位ID→参数对象」映射。此前父层/逐槽值
        # 类型错误会在 _supply_context（try 外）与模拟供数内部抛未捕获
        # TypeError/AttributeError（页面 500 INTERNAL_ERROR），或因
        # `0 or {}`/`None or {}` 静默使用默认数值。结构合法后才进入窗口解析
        # 与默认值替换；错误返回 SUPPLY_INVALID + 准确路径 + 可执行修正示例，
        # 不写缓存、不推进修订，模型可在同一预算内收到反馈并纠正。
        supply_plan_errors = simulated_data.validate_supply_plan(supply_plan, after)
        if supply_plan_errors:
            self.trial.attempt_failed(after, "SUPPLY_INVALID")
            return self._fail("SUPPLY_INVALID", [
                TrialIssue("supply", path, message) for path, message in supply_plan_errors])
        # G2：样例与来源引用（归属/片段/字段证据）——静态，先于供数。
        provenance = self._resolve_examples(supply_plan, after)
        if provenance.problems:
            self._record_phase("example_source_checked", "failed",
                               errorCode="EXAMPLE_SOURCE_INVALID")
            self.trial.attempt_failed(after, "SUPPLY_INVALID")
            return self._fail("SUPPLY_INVALID", [
                TrialIssue("supply", problem["path"], problem["message"],
                           details={"retryable": True, **problem})
                for problem in provenance.problems])
        example_evidence = [asdict(evidence) for evidence in provenance.evidence]
        self._record_phase("example_source_checked", "ok" if provenance.rows else "skipped",
                           sourceCount=len(provenance.rows), evidenceCount=len(example_evidence))

        # 3) 固定供数（参数契约/窗口错误作为可纠正 Observation 返回）
        period, params_by_slot, inherited, inherited_window = self._supply_context(supply_plan, after)
        try:
            supply, supply_reused = self._resolve_supply(
                after, period, params_by_slot, window=inherited_window,
                examples=provenance.rows)
        except simulated_data.SlotParamError as exc:
            self._record_phase("trial_supply_checked", "failed", errorCode="SUPPLY_INVALID")
            self.trial.attempt_failed(after, "SUPPLY_INVALID")
            return self._fail("SUPPLY_INVALID", [
                TrialIssue("supply", f"dataSlots.{exc.slot_id}", str(exc))])
        for p_path, p_msg in ((supply.get("plan") or {}).get("problems") or []):
            # 绑定冲突/计划求值问题：说明问题，不用模拟值遮盖（02B §3.1）。
            self._record_phase("trial_supply_checked", "failed", errorCode="DISPLAY_PLAN_CONFLICT")
            self.trial.attempt_failed(after, "SUPPLY_INVALID")
            return self._fail("SUPPLY_INVALID", [
                TrialIssue("supply", str(p_path), str(p_msg),
                           details={"code": "DISPLAY_PLAN_CONFLICT", "retryable": True})])
        for rejected in self._rejected_reviews:
            checks = rejected["checks"]
            unchanged = [self._review_content_key(after, supply, kind, path) == fingerprint
                         for _, kind, path, fingerprint in checks]
            if all(unchanged) or any(same and check[1] == "source" for check, same in zip(checks, unchanged)):
                self.trial.attempt_failed(after, "REQUIREMENTS_UNMET")
                return self._fail("REQUIREMENTS_UNMET", [TrialIssue(
                    "review", "$", "候选未修正上次复核指出的内容问题；不能重新签发复核。",
                    details={"reviewId": rejected["pending"]["reviewId"],
                             "unmet": rejected["unmet"], "omissions": rejected["omissions"],
                             "reason": rejected["reason"]})])
        self._request_supply = supply
        self._record_phase("trial_supply_checked", "ok", supplyId=supply.get("supply_id"))

        # ---- G1：保护项程序核查（目标/外层几何/绑定/稳定 ID）----
        for item in display_requirements.protected_items(before, after):
            actual: Any = after
            for part in str(item["path"]).split("."):
                if isinstance(actual, dict):
                    actual = actual.get(part)
                else:
                    actual = None
                    break
            if item["code"] in {"OUTER_LAYOUT", "BINDINGS_PRESERVED"}:
                if canonical_sha256(actual) != canonical_sha256(item["expect"]):
                    issues.append(TrialIssue(
                        "protect", str(item["path"]),
                        f"保护项被更改：{item['code']}（外层几何/既有绑定不属于本轮可改范围）",
                        details={"code": item["code"], "expected": item["expect"],
                                 "actual": actual, "retryable": True}))
            # SLOT_ID_STABLE：缺失在结构校验已报；此处记录引用了已更名槽位。
        if any(i.stage == "protect" for i in issues):
            self.trial.attempt_failed(after, "PROTECTED_CHANGED")
            return self._fail("PROTECTED_CHANGED", issues)

        # 4) 物化预览载荷（定义与带数载荷分开：正式定义仍存原始 component_after）
        filled = simulated_data.apply_supply_to_component(after, supply.get("results") or {})
        # G3（20261224）：填充标记——仅存在于带数载荷（正式定义不带），
        # 前端渲染上下文据此跳过二次物化/重复归约，不写全局供数缓存。
        filled["payloadFill"] = {"filled": True,
                                 "payloadVersion": supply.get("data_identity") or "",
                                 "targetId": self.target_id}
        # ---- G3.1：填数前后逐项核对（先于 Chrome 的静态对照）----
        declared_outputs = self._declared_outputs(after, supply)
        projection_issues = display_projection.verify_materialized(
            after, filled, declared_outputs=declared_outputs, requirements=requirements)
        if projection_issues:
            self.trial.attempt_failed(after, "PROJECTION_FAULT")
            return self._fail("PROJECTION_FAULT", [
                TrialIssue("materialize", i["path"], i["message"], details=i["details"])
                for i in projection_issues])
        payload_template = copy.deepcopy(self.trial.export_template())
        sections = payload_template.get("sections") or []
        for i, sec in enumerate(sections):
            if sec.get("id") == self.target_id:
                sections[i] = filled
                break

        # 5) 渲染（基础设施错误与候选配置错误分开）
        render = await self._run_render(payload_template, supply)
        render_status = str(render.get("status") or "")
        runtime_issues = (display_projection.verify_rendered_pies(after, filled, render)
                          if render_status == 'ok' and isinstance(self.renderer, PreviewRenderer) else [])
        # Keep only browser counts, never row values or chart/series names.
        pie_counts = [dict(chartIndex=i, seriesIndex=s['seriesIndex'],
                           dataCount=s['dataCount'], zeroCount=s['zeroCount'])
                      for i, chart in enumerate((render.get('charts') or [])[:16])
                      for s in (chart.get('pieLayouts') or [])[:16]
                      if all(type(s.get(k)) is int for k in ('seriesIndex', 'dataCount', 'zeroCount'))]
        self._record_phase("trial_render_checked", "failed" if runtime_issues else
                           {"ok": "ok", "SKIPPED": "skipped"}.get(render_status, "failed"),
                           renderStatus=render_status, pieCounts=pie_counts or None,
                           **({'errorCode': 'PIE_RUNTIME_MISMATCH'} if runtime_issues else {}))
        if runtime_issues:
            code = 'RENDER_PROJECTION_FAULT'
            self.trial.attempt_failed(after, code)
            return self._fail(code, [TrialIssue('render', i['path'], i['message'], details=i['details'])
                                     for i in runtime_issues], supply=supply, period=period, render=render)
        if render_status == "FAILED":
            stage = str(render.get("stage") or "infra")
            code = "RENDER_INFRA" if stage == "infra" else "RENDER_FAILED"
            # §3.4-3：目标子树的具体问题计入候选问题，其他组件问题单独记录。
            detail_parts: list[str] = []
            for err in (render.get("targetErrors") or [])[:5]:
                detail_parts.append(str(err.get("message") or err))
            if not detail_parts:
                detail_parts.append(str(render.get("reason") or "未知原因"))
            issues.append(TrialIssue(stage, "$", "渲染失败：" + "；".join(detail_parts)))
            self.trial.attempt_failed(after, code)
            return self._fail(code, issues, supply=supply, period=period,
                              supply_reused=supply_reused, render=render)
        if render_status not in {"ok", "SKIPPED"}:
            issues.append(TrialIssue("render", "$", f"渲染返回未知状态 {render_status}"))
            self.trial.attempt_failed(after, "RENDER_FAILED")
            return self._fail("RENDER_FAILED", issues, supply=supply, period=period,
                              supply_reused=supply_reused, render=render)

        # 6) attempt：复杂候选复核待定 → 暂存不推进；简单候选直接推进有效副本
        supply_summary = {
            "period": period, "dataIdentity": supply.get("data_identity"),
            "generatorVersion": supply.get("generator_version"), "reused": supply_reused,
        }
        # proof 哈希（§3.5：内容口径）——复核路径与直推路径共用同一凭据口径
        component_hash = canonical_sha256(after)
        supply_hash = canonical_sha256({
            "window": supply.get("window"), "signatures": supply.get("signatures"),
            "results": supply.get("results"), "dataIdentity": supply.get("data_identity"),
            "generatorVersion": supply.get("generator_version"),
        })
        context_hash = self._render_context_hash(self.trial.baseline_template, after)
        preview_payload_hash = canonical_sha256(payload_template)
        render_input_hash = canonical_sha256({
            "payload": payload_template, "targetId": self.target_id,
            "rendererVersion": RENDERER_VERSION, "viewport": self.viewport,
            "supplyDigest": {
                "dataIdentity": supply.get("data_identity"),
                "generatorVersion": supply.get("generator_version"),
                "window": supply.get("window"),
            },
        })
        browser_verdicts = _browser_verdicts(requirements, render)
        scoped_template = template_id == "device_status_double_ring"
        if scoped_template:
            ring_path = {"path": "custom.items.rings"}
            checks = [("paintedCount", {**ring_path, "seriesId": ring}, template_positive_rows)
                      for ring in ("outer", "inner")]
            checks.append(("labelsComplete", {**ring_path, "seriesId": "outer"}, True))
            for metric, selector, expected in checks:
                actual, ref = _browser_observation(render, {"target": selector}, metric)
                if not ref or type(actual) is not type(expected) or actual != expected:
                    issues.append(TrialIssue("render", selector["path"], f"模板实测不通过：{metric}",
                                             details={"expected": expected, "actual": actual,
                                                      "evidenceRef": ref, "target": selector}))
            for verdict in browser_verdicts:
                if verdict["verdict"] != "met" and any(
                    r["id"] == verdict["requirementId"] and r["mandatory"] for r in requirements
                ):
                    issues.append(TrialIssue("render", "$", "模板强制实测缺失或不匹配", details=verdict))
            if issues or not example_evidence:
                code = "TEMPLATE_CHECK_FAILED"
                self.trial.attempt_failed(after, code)
                return self._fail(code, issues or [TrialIssue("supply", "$", "模板缺少样例来源证据")],
                                  supply=supply, render=render, period=period)
        render_fields = {}
        requirements_by_id = {r["id"]: r for r in requirements}
        for verdict in browser_verdicts:
            req = requirements_by_id[verdict["requirementId"]]
            if verdict["verdict"] != "unmet" or not req["mandatory"]:
                continue
            for tokens, rule, example in _render_repair_fields(after, render, req["target"], verdict):
                target, problem = self._resolve_repair_target(after, supply_plan, tokens, measured=True)
                if problem:
                    continue
                container, key = target
                current = container[key] if isinstance(key, int) else container.get(key, REQUIREMENTS_OMITTED)
                if isinstance(current, (dict, list)):
                    continue
                path = _repair_path(tokens)
                verdict["repairablePaths"].append(path)
                field = render_fields.setdefault(tokens, {**rule, "path": path, "missing": current is REQUIREMENTS_OMITTED,
                    "evidence": [], **({"current": current} if current is not REQUIREMENTS_OMITTED else {})})
                field["evidence"].append({k: verdict[k] for k in (
                    "requirementId", "metric", "expected", "actual", "tolerance", "unit", "evidenceRef")})
                if example is not REQUIREMENTS_OMITTED and example != current and _repair_value_valid(example, rule):
                    field.setdefault("exampleValue", example)
                    if field["exampleValue"] != example:
                        field.pop("exampleValue", None)
        measured_target = render.get("target") or {}
        measurement_proof = {}
        if measured_target.get("measurementVersion") == BROWSER_MEASUREMENT_VERSION:
            measurement_proof = {
                "measurementVersion": BROWSER_MEASUREMENT_VERSION,
                "measurementHash": canonical_sha256({"target": measured_target, "charts": render.get("charts"),
                                                      "verdicts": browser_verdicts}),
            }
        review_needed = bool(self._rejected_reviews) or display_requirements.plan_required(after, before, requirements) or \
            any(r.get("mandatory", True) for r in requirements)
        # C（20261227 §4）：试做已通过程序硬检查，待修快照与修正历史失效——
        # 依赖已变化，旧失败输入不再可修。
        self._pending_repair = None
        self._repair_history.clear()
        if review_needed or scoped_template:
            # G4：统一判定最后一步——语义复核。暂存独立尝试号，不推进有效
            # 副本；服务端签发请求内唯一 reviewId，绑定全部内容身份。
            attempt = self.trial.attempt_pending(after, supply_summary)
            trial_revision = attempt.revision
            review_id = f"rvw-{uuid.uuid4().hex[:10]}"
            self._pending_review = {
                "reviewId": review_id,
                "attempt": attempt,
                "outcome": None,
                "requirements": requirements,
                "requirementVersion": req_version,
                "targetId": self.target_id,
                "baseVersion": self.base_version,
                "candidate": after,
                "renderFields": render_fields,
                "supplyPlan": copy.deepcopy(supply_plan),
                "supply": supply,
                "payload": payload_template,
                "componentHash": canonical_sha256(after),
                "supplyHash": canonical_sha256({
                    "window": supply.get("window"), "signatures": supply.get("signatures"),
                    "results": supply.get("results")}),
                "payloadHash": canonical_sha256(payload_template),
                "diffSummary": diff_summary(before, after),
                **({"templateScope": template_scope} if scoped_template else {}),
            }
            proof = {
                "trialId": self.trial_id,
                "trialRevision": trial_revision,
                "componentHash": component_hash,
                **({"exampleProvenanceHash": canonical_sha256(example_evidence)}
                   if example_evidence else {}),
                "supplyHash": supply_hash,
                "contextHash": context_hash,
                "previewPayloadHash": preview_payload_hash,
                "renderInputHash": render_input_hash,
                "rendererConfirmedInputHash": render.get("renderInputHash"),
                **measurement_proof,
            }
            outcome = TrialOutcome(
                ok=True, code="REVIEW_PENDING", trial_revision=trial_revision,
                component_after=after, before=before,
                diff=diff_summary(before, after), warnings=[],
                supply=supply, supply_reused=supply_reused, period=period,
                render=render, proof=proof, preview_payload=payload_template,
                dependency_impacts=dependency_impacts,
                example_input_digest=self._example_input_digest(supply_plan or {}),
                example_provenance=example_evidence,
                template_id=template_id,
            )
            self._pending_review["outcome"] = outcome

            outcome.observation = self._observation(outcome, supply_plan or {},
                                                    requirements=requirements,
                                                    requirement_version=req_version)
            # B（20261225 补修）：observation.review 只放状态+身份（工具消息里
            # 不重复完整清单）；完整清单仅经 review-request 用户消息下发一次。
            outcome.observation["review"] = {
                "status": "pending", "reviewId": review_id,
                "requirementCount": len(requirements),
                "instruction": (
                    "逐条核对要求，并从用户原话反查清单漏项。回复 JSON："
                    '{"kind":"review","reviewId":"...","findings":[{"requirementId":"...",'
                    '"met":true,"evidence":"实测摘要中的依据"}],"omissions":'
                    '[{"quote":"原话中被遗漏的要求片段","suggest":"补充要求建议"}]}。'
                    "不得宣称已看图；未测项如实说明。"),
                "facts": {
                    "renderStatus": render_status,
                    "programVerdicts": browser_verdicts,
                    "measurement": {key: measured_target.get(key) for key in
                                    ("measurementVersion", "viewport", "dpr", "bounds", "tables", "textBlocks")}
                                   if measurement_proof else None,
                    "chartCount": render.get("chartCount"),
                    "chartSeriesSources": display_projection.chart_series_sources(after),
                    "pieLayouts": [{"chartIndex": i, "path": c.get("path"), "bounds": c.get("bounds"),
                                    "canvasDpr": c.get("canvasDpr"), "centerText": c.get("centerText"),
                                    "series": c["pieLayouts"]}
                                   for i, c in enumerate(render.get("charts") or []) if c.get("pieLayouts")],
                    "componentCount": render.get("componentCount"),
                    # 20261228 真实复测修正：求值结果可为 None（标量输出
                    # 无值）——投影只读展示，len(None) 曾使整次试做崩溃。
                    "declaredOutputs": {k: ({"rowsCount": len(v)} if isinstance(v, list) else v)
                                        for k, v in declared_outputs.items()},
                    "projectionIssues": [],
                    # G1（20261227）：逐槽来源与完整性（复核可见模拟冒充）——
                    # 与 observation.supply.slotSources 同源投影。
                    "supplySources": {
                        slot_id: {"simulated": bool(p.get("simulated")),
                                  "shape": p.get("shape"),
                                  "rowsCount": len(p.get("rows") or [])
                                  if isinstance(p.get("rows"), list) else None}
                        for slot_id, p in ((outcome.supply or {}).get("results") or {}).items()
                        if isinstance(p, dict)},
                },
            }
            self._last_outcome = outcome
            if scoped_template and not template_scope:
                program = {v["requirementId"]: v for v in browser_verdicts}
                if not self._required_review_findings(requirements, program) and not self._rejected_reviews:
                    findings = [{"requirementId": rid, "met": True, "evidence": v["evidenceRef"]}
                                for rid, v in program.items() if v["verdict"] == "met"]
                    self._promote_review(self._pending_review, findings, program, source="template-program")
            return outcome

        attempt = self.trial.attempt(after, supply_summary)
        trial_revision = attempt.revision

        proof = {
            "trialId": self.trial_id,
            "trialRevision": trial_revision,
            "componentHash": component_hash,
            **({"exampleProvenanceHash": canonical_sha256(example_evidence)}
               if example_evidence else {}),
            "supplyHash": supply_hash,
            "contextHash": context_hash,
            "previewPayloadHash": preview_payload_hash,
            "renderInputHash": render_input_hash,
            "rendererConfirmedInputHash": render.get("renderInputHash"),
            **measurement_proof,
        }

        warnings: list[str] = []
        if inherited:
            warnings.append("供数窗口与逐槽参数沿用有效草案（跨请求续修）")
        if supply_reused:
            warnings.append("模拟供数按数据身份复用既有记录")
        if render_status == "SKIPPED":
            warnings.append(str(render.get("reason") or "RENDERER_NOT_CONFIGURED"))
        warnings.extend(f"偏好 {v['requirementId']}：{v['verdict']}" for v in browser_verdicts if v["verdict"] != "met")

        outcome = TrialOutcome(
            ok=True, code="TRIAL_OK", trial_revision=trial_revision,
            component_after=after, before=before,
            diff=diff_summary(before, after), warnings=warnings,
            supply=supply, supply_reused=supply_reused, period=period,
            render=render, proof=proof, preview_payload=payload_template,
            dependency_impacts=dependency_impacts,
            example_input_digest=self._example_input_digest(supply_plan or {}),
            example_provenance=example_evidence,
        )
        outcome.observation = self._observation(outcome, supply_plan or {},
                                                requirements=requirements,
                                                requirement_version=req_version)
        self._last_outcome = outcome
        return outcome

    # ------------------------------------------------------------------

    @staticmethod
    def _review_field(component: dict, path: str) -> Any:
        node: Any = component
        for part in path.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list):
                matches = [v for v in node if isinstance(v, dict) and v.get("id") == part]
                if len(matches) != 1:
                    return REQUIREMENTS_OMITTED
                node = matches[0]
            else:
                return REQUIREMENTS_OMITTED
        return node

    @classmethod
    def _review_content_key(cls, component: dict, supply: dict, kind: str, path: str) -> str:
        if kind == "render":
            return canonical_sha256([path, [cls._repair_field_value(component, p) for p in path.split(";")]])
        if kind == "source":
            result = (supply.get("results") or {}).get(path) or {}
            return canonical_sha256(bool(result) and not result.get("simulated"))
        if kind == "slot":
            return canonical_sha256((supply.get("results") or {}).get(path))

        def substantive(value: Any) -> Any:
            if isinstance(value, dict):
                return {k: substantive(v) for k, v in value.items()
                        if k not in {"title", "color", "summary", "description"}}
            if isinstance(value, list):
                return [substantive(v) for v in value]
            if isinstance(value, str):
                return " ".join(value.split())
            return value

        if kind == "field":
            node = cls._review_field(component, path)
            if isinstance(node, str):
                node = " ".join(node.split())
            return canonical_sha256([] if node is REQUIREMENTS_OMITTED else [node])
        return canonical_sha256([substantive(component), supply.get("results"), supply.get("window")])

    @classmethod
    def _repair_field_value(cls, component, path):
        target, problem = cls._resolve_repair_target(component, None, _repair_tokens(path), measured=True)
        if problem:
            return []
        parent, key = target
        return [parent[key]] if isinstance(key, int) or key in parent else []

    def _reject_pending_review(self, reason: str, *, unmet: list[dict], omissions: list[dict],
                               targets: dict[str, tuple[str, str]]) -> bool:
        pending = self._pending_review
        if pending is None:
            return False
        self._rejected_reviews.append({
            "pending": copy.deepcopy(pending), "reason": reason,
            "unmet": copy.deepcopy(unmet), "omissions": copy.deepcopy(omissions),
            "checks": [(rid, kind, path, self._review_content_key(pending["candidate"], pending["supply"],
                                                                 kind, path))
                       for rid, (kind, path) in (targets or {"": ("component", "$")}).items()],
        })
        self._pending_review = None
        return True

    @staticmethod
    def _requirements_with_omissions(requirements: list[dict], omissions: list[dict]) -> list[dict]:
        combined = copy.deepcopy(requirements)
        used_ids = {r["id"] for r in combined}
        i = 1
        for omission in omissions:
            while f"req-omit-{i}" in used_ids:
                i += 1
            combined.append({
                "id": f"req-omit-{i}", "source": {"quote": omission["quote"].strip()[:200]},
                "target": {"path": "$"},
                "expect": {"type": "data", "detail": str(omission.get("suggest") or "")[:200]},
                "evidence": "none", "mandatory": True,
            })
            i += 1
        return combined

    @staticmethod
    def _required_review_findings(requirements: list[dict], program: dict[str, dict]) -> list[str]:
        return [r["id"] for r in requirements if r.get("mandatory", True) and r["id"] not in program]

    def adjudicate_review(self, outcome: Any, *, require_omission_patch: bool = False) -> dict:
        """G4 服务端裁决：复核结果只供内部流程消费，无提交权限。

        - reviewId/要求版本/目标/候选内容身份必须与待定复核一致——缺项、错 ID、
          错目标、旧审查或格式错误均不能放行；
        - ``omissions`` 识别出漏项 → 返回 ``omissions`` 由调用方并入要求重新核对；
        - findings 引用不存在的 requirementId → 拒绝；
        - 通过且程序硬检查已过（execute 已在复核前通过）→ 推进暂存结果为有效副本。
        """
        from app.services.display_requirements import MAX_REQUIREMENTS

        pending = self._pending_review
        if pending is None:
            return {"ok": False, "code": "REVIEW_STALE", "message": "没有待定复核"}
        if not isinstance(outcome, dict):
            return {"ok": False, "code": "REVIEW_FORMAT",
                    "message": "复核输出必须是 JSON 对象"}
        rid = outcome.get("reviewId")
        repair = pending.get("omissionQuoteRepair")

        def patch_offer(snapshot: dict) -> dict:
            return {"reviewId": pending["reviewId"], "indices": list(snapshot["indices"]),
                    "previousReview": copy.deepcopy(snapshot["review"]),
                    "offsetBasis": "original-user-message", "offsetUnit": "unicode-code-point",
                    "endExclusive": True}

        if rid != pending["reviewId"]:
            return {"ok": False, "code": "REVIEW_STALE",
                    "message": f"复核 reviewId 不匹配（期望 {pending['reviewId']}，实际 {rid!r}）；旧审查不能放行",
                    **({"omissionQuotePatch": patch_offer(repair)} if repair is not None else {})}

        def quote_span(quote: Any) -> tuple[int, int] | None:
            if not isinstance(quote, str) or not (quote := quote.strip()) or len(quote) > 200:
                return None
            start = self.source_text.find(quote)
            if start < 0 or self.source_text.find(quote, start + 1) >= 0:
                return None
            return start, start + len(quote)

        if "omissionQuotePatch" in outcome or (repair is not None and require_omission_patch):
            if repair is None:
                return {"ok": False, "code": "REVIEW_FORMAT", "message": "当前复核未签发遗漏引文补丁"}
            offer = patch_offer(repair)

            def invalid_patch(message: str) -> dict:
                return {"ok": False, "code": "REVIEW_FORMAT", "message": message,
                        "omissionQuotePatch": offer}

            edits = outcome.get("omissionQuotePatch")
            if set(outcome) != {"kind", "reviewId", "omissionQuotePatch"} or not isinstance(edits, list):
                return invalid_patch("只接受 kind、reviewId 和 omissionQuotePatch；不得重交 findings 或 omissions")
            corrections = {}
            for edit in edits:
                index = edit.get("index") if isinstance(edit, dict) else None
                if type(index) is not int or index not in offer["indices"] or index in corrections:
                    return invalid_patch("补丁索引必须与签发索引一致且不重复")
                if set(edit) == {"index", "start", "end"}:
                    start, end = edit["start"], edit["end"]
                    if (type(start) is not int or type(end) is not int
                            or not 0 <= start < end <= len(self.source_text)):
                        return invalid_patch("start/end 必须是原始用户消息内的有效半开区间")
                    quote = self.source_text[start:end]
                    if quote_span(quote) != (start, end):
                        return invalid_patch("补丁区间须唯一定位非空逐字引文，不得包含首尾空白")
                elif set(edit) == {"index", "quote"} and quote_span(edit["quote"]) is not None:
                    quote = edit["quote"].strip()
                else:
                    return invalid_patch("每项只能提供 index 与唯一定位的逐字 quote，或 index、start、end")
                corrections[index] = quote
            if corrections.keys() != set(offer["indices"]):
                return invalid_patch("一次提交必须覆盖全部待补正索引")
            outcome = copy.deepcopy(repair["review"])
            for index, quote in corrections.items():
                outcome["omissions"][index]["quote"] = quote

        findings = outcome.get("findings")
        omissions = outcome.get("omissions")
        if findings is None or omissions is None:
            return {"ok": False, "code": "REVIEW_FORMAT",
                    "message": "复核必须携带 findings 与 omissions"}
        if not isinstance(findings, list) or not isinstance(omissions, list):
            return {"ok": False, "code": "REVIEW_FORMAT",
                    "message": "findings/omissions 必须是数组"}
        scoped = "templateScope" in pending
        scope_finding = outcome.get("templateScope")
        if scoped and (omissions or "omissionQuotePatch" in outcome):
            return {"ok": False, "code": "TEMPLATE_SCOPE_REVIEW_FAILED",
                    "message": "模板复核不得追加 omissions；请用 templateScope 报告未覆盖要求。"}
        if scoped and pending["templateScope"] and (
            not isinstance(scope_finding, dict) or scope_finding.get("met") is not True
            or not isinstance(scope_finding.get("evidence"), str) or not scope_finding["evidence"].strip()
        ):
            reason = scope_finding.get("evidence") if isinstance(scope_finding, dict) else None
            return {"ok": False, "code": "TEMPLATE_SCOPE_REVIEW_FAILED",
                    "message": (reason[:300] if isinstance(reason, str) and reason.strip()
                                else "模板未覆盖要求尚未得到确认。")}
        known_ids = {r.get("id") for r in pending["requirements"]}
        mandatory_ids = {r["id"] for r in pending["requirements"] if r.get("mandatory", True)}
        facts = pending["outcome"].observation["review"]["facts"]
        program = {v["requirementId"]: v for v in facts.get("programVerdicts", [])}
        if scoped:
            known_ids -= program.keys()
        seen_ids: set[str] = set()
        for i, finding in enumerate(findings):
            requirement_id = finding.get("requirementId") if isinstance(finding, dict) else None
            if not isinstance(requirement_id, str) or requirement_id not in known_ids:
                return {"ok": False, "code": "REVIEW_FORMAT",
                        "message": f"findings[{i}].requirementId 不在当前要求清单中"}
            if requirement_id in seen_ids:
                return {"ok": False, "code": "REVIEW_FORMAT",
                        "message": f"findings[{i}].requirementId 重复：{requirement_id}"}
            seen_ids.add(requirement_id)
            if not isinstance(finding.get("met"), bool):
                return {"ok": False, "code": "REVIEW_FORMAT",
                        "message": f"findings[{i}].met 必须是布尔"}
            evidence = finding.get("evidence")
            if finding["met"] and (not isinstance(evidence, str) or not evidence.strip()):
                return {"ok": False, "code": "REVIEW_FORMAT",
                        "message": f"findings[{i}].evidence 必须说明实测依据"}
        if missing := set(self._required_review_findings(pending["requirements"], program)) - seen_ids:
            return {"ok": False, "code": "REVIEW_FORMAT",
                    "message": f"复核缺少强制要求的 findings：{', '.join(sorted(missing))}"}
        for i, omission in enumerate(omissions):
            if not isinstance(omission, dict):
                return {"ok": False, "code": "REVIEW_FORMAT", "message": f"omissions[{i}] 必须是对象"}
        invalid_quotes = [i for i, omission in enumerate(omissions) if quote_span(omission.get("quote")) is None]
        if invalid_quotes:
            repair = {"indices": invalid_quotes, "review": copy.deepcopy({
                "kind": "review", "reviewId": rid, "findings": findings, "omissions": omissions,
            })}
            pending["omissionQuoteRepair"] = repair
            path = f"omissions[{invalid_quotes[0]}].quote"
            return {"ok": False, "code": "REVIEW_FORMAT",
                    "formatIssue": {"code": "OMISSION_QUOTE_NOT_VERBATIM", "path": path},
                    "message": f"{path} 必须是原始用户消息中唯一定位、不超过 200 字的逐字引文",
                    "omissionQuotePatch": patch_offer(repair)}
        program_findings = {
            rid: {"requirementId": rid, "met": v["verdict"] == "met",
                  "evidence": v["evidenceRef"] or "浏览器实测缺失"}
            for rid, v in program.items()
        }
        findings = [program_findings.get(f["requirementId"], f) for f in findings]
        findings.extend(f for rid, f in program_findings.items() if rid in mandatory_ids - seen_ids)
        unmeasured = [v for rid, v in program.items() if rid in mandatory_ids and v["verdict"] == "unmeasured"]
        unmet = {f["requirementId"]: {"requirementId": f["requirementId"], "evidence": f.get("evidence")}
                 for f in findings if not f["met"] and f["requirementId"] in mandatory_ids
                 and f["requirementId"] not in program}
        unmet.update({rid: v for rid, v in program.items() if rid in mandatory_ids and v["verdict"] == "unmet"})
        targets = {}
        # 数字要求以暂存供数为准，不能由 findings 的文字覆盖。
        results = (pending["supply"] or {}).get("results", {})
        declared = facts["declaredOutputs"]
        scalar_outputs = [sid for sid, value in declared.items() if type(value) in (int, float)]
        for req in pending["requirements"]:
            expect = req["expect"]
            expected = expect.get("value")
            requirement_id = req["id"]
            target = req["target"]
            path = target.get("path", "$")
            slot_id = target.get("slotId")
            if (requirement_id not in program and req["mandatory"] and expect["type"] == "style"
                    and type(expected) is bool and path != "$"):
                configured = self._review_field(pending["candidate"], path)
                if type(configured) is bool and configured is not expected:
                    unmet.setdefault(requirement_id, {"requirementId": requirement_id}).update(
                        path=path, actual=configured, expected=expected)
            if (requirement_id not in program and req["mandatory"] and expect["type"] == "derived"
                    and type(expected) in (int, float)):
                if slot_id is None and path == "$" and len(scalar_outputs) == 1:
                    slot_id = scalar_outputs[0]
                if isinstance(slot_id, str):
                    actual = (results.get(slot_id) or {}).get("value")
                    if type(actual) not in (int, float) or actual != expected:
                        unmet.setdefault(requirement_id, {"requirementId": requirement_id}).update(
                            path=f"supply.results.{slot_id}.value", actual=actual, expected=expected)
            if requirement_id in unmet:
                repair_paths = unmet[requirement_id].get("repairablePaths") or []
                targets[requirement_id] = (("render", ";".join(repair_paths)) if repair_paths else
                                           ("field", path) if path != "$" and expect["type"] == "style" else
                                           ("slot", slot_id) if isinstance(slot_id, str) else
                                           ("field", path) if path != "$" else ("component", "$"))

        for rejected in self._rejected_reviews:
            for rid, kind, path, fingerprint in rejected["checks"]:
                if rid not in mandatory_ids or rid in unmet or rid in program:
                    continue
                if self._review_content_key(pending["candidate"], pending["supply"], kind, path) == fingerprint:
                    unmet[rid] = {"requirementId": rid, "path": path, "evidence": "此前未通过的内容未修改"}
                    targets[rid] = (kind, path)

        if unmet:
            problems = list(unmet.values())
            if omissions:
                combined = self._requirements_with_omissions(pending["requirements"], omissions)
                _, _, _, additions = self._resolve_requirements(combined, pending["candidate"])
                if len(self._retained_mandatory.keys() | additions.keys()) <= MAX_REQUIREMENTS:
                    self._retained_mandatory.update(copy.deepcopy(additions))
            if fields := pending["renderFields"]:
                inherited = {r["id"]: r for r in pending["requirements"]}
                inherited.update(self._retained_mandatory)
                self._pending_repair = copy.deepcopy({
                    "component_after": pending["candidate"], "supply_plan": pending["supplyPlan"],
                    "requirements": list(inherited.values()), "requirementVersion": self.requirements_identity()["version"],
                    "candidateIdentity": self.review_request_message()["candidateIdentity"],
                    "attemptId": f"att-{uuid.uuid4().hex}", "binding": self._repair_binding(),
                    "failCode": "REQUIREMENTS_UNMET", "paths": list(fields), "fields": fields,
                    "example": next(({"path": f["path"], "value": f["exampleValue"]}
                                     for f in fields.values() if "exampleValue" in f), None),
                })
            self._reject_pending_review("content-defect", unmet=problems, omissions=omissions, targets=targets)
            return {"ok": False, "code": "REQUIREMENTS_UNMET",
                    "message": "复核认定存在未满足的强制要求",
                    "unmet": problems, "unmeasured": unmeasured, "omissions": omissions,
                    **({"repairable": self.pending_repair_info()} if fields else {})}
        if omissions:
            return {"ok": False, "code": "REQUIREMENTS_OMITTED",
                    "message": "复核从原话反查发现清单漏项，需补充后重新核对",
                    "omissions": omissions,
                    "requirements": self._requirements_with_omissions(pending["requirements"], omissions)}
        if unmeasured:
            return {"ok": False, "code": "REVIEW_EVIDENCE_MISSING",
                    "message": "强制要求缺少可用浏览器实测；保留候选，可重新试做补证",
                    "unmeasured": unmeasured}
        return self._promote_review(pending, findings, program,
                                    source="template-scoped" if scoped else None,
                                    scope_finding=scope_finding if scoped and pending["templateScope"] else None)

    def _promote_review(self, pending, findings, program, *, source=None, scope_finding=None):
        # 通过：推进暂存结果为有效副本，清除待定状态。
        self.trial.promote(pending["attempt"], supply=pending["supply"])
        promoted = pending.get("outcome")
        self._pending_review = None
        promoted.code = "TRIAL_OK"
        promoted.observation["code"] = "TRIAL_OK"
        promoted.observation["review"]["status"] = "accepted"
        promoted.observation["reviewProof"] = {
            "reviewId": promoted.observation["review"]["reviewId"],
            "status": "ACCEPTED",
            "requirements": copy.deepcopy(pending["requirements"]),
            "findings": [{key: f.get(key) for key in ("requirementId", "met", "evidence")}
                         for f in findings],
            "programVerdicts": copy.deepcopy(list(program.values())),
            **({"source": source} if source else {}),
            **({"scopeFinding": {"met": True, "evidence": scope_finding["evidence"]},
                "uncoveredText": pending["templateScope"]} if scope_finding else {}),
        }
        promoted.warnings.extend(f"偏好 {f['requirementId']} 未满足" for f in findings if not f["met"])
        return {"ok": True, "code": "REVIEW_ACCEPTED", "message": "复核通过",
                "outcome": promoted}

    def pending_requirements(self) -> list[dict]:
        """待定复核的要求清单（漏项补入后重核对用）。"""
        return copy.deepcopy((self._pending_review or {}).get("requirements") or [])

    def has_pending_template_review(self) -> bool:
        return "templateScope" in (self._pending_review or {})

    def pending_candidate(self) -> dict | None:
        """待定复核的候选定义（漏项重核对用同一候选）。"""
        return copy.deepcopy((self._pending_review or {}).get("candidate"))

    def revoke_pending_review(self, reason: str) -> bool:
        """G3（20261227）：撤销本次放行资格——内容缺陷（如模拟冒充）时不得
        对原候选原地重签复核；旧候选不得反复换取新 reviewId。撤销后需提交
        实际修正的候选/供数（有效内容身份变化才可再次进入复核）。"""
        targets = {sid: ("source", sid) for sid in self.pending_supply_simulated_slots()
                   if reason == "simulated-slots-with-omissions"}
        return self._reject_pending_review(str(reason)[:80], unmet=[], omissions=[], targets=targets)

    def pending_supply_simulated_slots(self) -> list[str]:
        """当前待定复核候选的模拟供数槽位清单（内容缺陷判定依据）。"""
        pending = self._pending_review or {}
        supply = ((pending.get("outcome") or {}).supply) or {}
        return [sid for sid, p in (supply.get("results") or {}).items()
                if isinstance(p, dict) and p.get("simulated")]

    def pending_trial_revision(self) -> int | None:
        """待定复核的暂存尝试号（决策证据关联用）。"""
        attempt = (self._pending_review or {}).get("attempt")
        return attempt.revision if attempt is not None else None

    async def retry_pending_review(self, requirements: list[dict]) -> TrialOutcome:
        """沿用待复核尝试的候选及原始供数计划，按新要求重新试做。"""
        pending = self._pending_review
        if pending is None:
            return self._fail("REVIEW_STALE", [TrialIssue("review", "$", "没有待定复核")])
        outcome = await self.execute(pending["candidate"], pending["supplyPlan"],
                                     requirements=requirements)
        outcome.template_id = pending["outcome"].template_id
        return outcome

    def review_request_message(self) -> dict | None:
        """给下一轮模型调用复核所需的完整请求（原话要求+紧凑实测摘要）。

        B（20261225 补修）：完整清单每次复核只经此下发一次；工具 observation
        的 review 段是紧凑投影，不复用本消息。"""
        pending = self._pending_review
        if pending is None:
            return None
        requirements = pending.get("requirements") or []
        outcome = pending.get("outcome")
        facts = ((outcome.observation or {}).get("review") or {}).get("facts") or {}
        program = {v["requirementId"]: v for v in facts.get("programVerdicts", [])}
        verdict_summaries = []
        for verdict in program.values():
            actual = verdict.get("actual")
            if verdict["verdict"] == "met" and isinstance(actual, list):
                # The authoritative observations stay in the trial and review proof.
                verdict = {k: v for k, v in verdict.items() if k != "actual"}
                verdict["actualCount"] = len(actual)
            verdict_summaries.append(verdict)
        request = {
            "status": "pending",
            "reviewId": pending["reviewId"],
            "requirementVersion": pending["requirementVersion"],
            "requirements": [
                {"id": r.get("id"), "quote": (r.get("source") or {}).get("quote"),
                 "expect": r.get("expect"), "mandatory": r.get("mandatory", True)}
                for r in requirements],
            "requirementDetails": {r["id"]: {key: r[key] for key in ("target", "preserve", "evidence") if key in r}
                                   for r in requirements},
            "requiredFindingIds": self._required_review_findings(requirements, program),
            "facts": copy.deepcopy({**facts, "programVerdicts": verdict_summaries}),
            "supply": {"slotSources": facts.get("supplySources") or {},
                       "simulatedSlotCount": sum(1 for v in (facts.get("supplySources") or {}).values()
                                                 if v.get("simulated"))},
            "exampleSources": (outcome.observation or {}).get("exampleSources"),
            "candidateIdentity": {
                "targetId": pending["targetId"], "baseVersion": pending["baseVersion"],
                "componentHash": pending["componentHash"],
                "supplyHash": pending["supplyHash"],
                "trialRevision": pending["attempt"].revision,
            },
            "candidateDiff": pending.get("diffSummary") or [],
            "instruction": (
                "核对尚需语义判断的要求，并从用户原话反查全部清单漏项。回复 JSON："
                '{"kind":"review","reviewId":"...","findings":[{"requirementId":"...",'
                '"met":true,"evidence":"实测摘要中的依据"}],"omissions":'
                '[{"quote":"原话中被遗漏的要求片段","suggest":"补充要求建议"}]}。'
                "findings 必须覆盖 requiredFindingIds；若没有其它要报告的项，可以返回空数组。"
                "不得宣称已看图或无依据补 met=true。facts.programVerdicts 由服务端裁决，"
                "无需在 findings 中重复，包括缺测项；actualCount 表示已通过项的实测值个数。"
                "实测项可用 expect.metric 与 expect.value 表示，"
                f"支持 {', '.join(DISPLAY_METRICS)}。双环可用 target.seriesId 或 target.ring="
                "inner/outer；图内标题可用 target.centerTextIndex，DOM 文本可用 target.blockId。"
                "按原话逐系列核对 chartSeriesSources：static 不随槽位变化；chart 为旧式整图引用，"
                "不证明每个系列均已映射。要求联动时不能用标题、表格或初始数值相等代替系列绑定证据；"
                "明确静态的系列不需要绑定。"
                "pieLayouts 来自浏览器布局；首个非零角宽扇区起点以右方为0度，屏幕顺时针为正，"
                "firstSweepDeg 的符号反映方向。zeroCount 是实例中数值为零的项数，不是零角宽扇区数。缺测不当作满足。"
                "若实测摘要显示候选展示数据全部来自模拟供数（supply.slotSources 全为"
                " simulated=true），而用户原话含明确的数值/分类样例，这属于用户已给数据"
                "被模拟值替代：必须以 omissions 提出样例缺失（引用原话片段），不得接受。"),
        }
        if "templateScope" in pending:
            ids = set(request["requiredFindingIds"])
            request["requirements"] = [r for r in request["requirements"] if r["id"] in ids]
            request["requirementDetails"] = {rid: detail for rid, detail in request["requirementDetails"].items()
                                             if rid in ids}
            request.update(reviewSource="template-scoped", uncoveredText=pending["templateScope"],
                           templateDefinition={key: pending["candidate"].get(key) for key in
                                               ("custom", "displayDataPlan", "slotReferences")},
                           instruction=(
                               "只核对 uncoveredText 和 requiredFindingIds，勿重审已通过的程序指标。"
                               "根据模板定义和浏览器事实判断额外硬要求；尽量/约等偏好按原意判断。"
                               "模板不支持或证据不足的额外硬要求必须明确说明，不得放行。"
                               "不要调用工具、重写候选或追加要求。回复 JSON："
                               '{"kind":"review","reviewId":"...","findings":[],"omissions":[],'
                               '"templateScope":{"met":true,"evidence":"核对依据；如不满足说明原文及差异"}}。'
                               "findings 只填 requiredFindingIds；uncoveredText 为空时无需 templateScope。"))
        return request

    def _fail(self, code: str, issues: list[TrialIssue], *, supply: dict | None = None,
              period: str = "", supply_reused: bool = False, render: dict | None = None) -> TrialOutcome:
        outcome = TrialOutcome(ok=False, code=code, issues=issues, supply=supply,
                               period=period, supply_reused=supply_reused,
                               render=render or {})
        outcome.observation = {
            "ok": False, "code": code,
            "issues": outcome.issues_as_dicts(),
            "lastValidRevision": self.trial.last_valid.revision if self.trial.last_valid else None,
            "retainedRequirements": self.requirements_identity(),
        }
        # C（20261227 §4）：静态可修正类失败登记待修输入快照（请求内内存）。
        # 依赖变化类失败（供数求值/渲染/要求未满足）不登记——旧修正不再安全。
        if code in REPAIRABLE_CODES and self._cur_execute_input:
            raw = self._cur_execute_input
            paths = set()
            slot_insertions = {}
            example = None
            for issue in issues:
                tokens = _repair_tokens(issue.path)
                if tokens is None:
                    continue
                details = issue.details or {}
                slot_values = (details.get("candidates") if tokens[-1] == "slotId"
                               and details.get("code") == "PLAN_SLOT_AMBIGUOUS"
                               and details.get("actualType") == "missing" else None)
                target, problem = self._resolve_repair_target(raw["component_after"], raw["supply_plan"], tokens,
                                                               slot_insertion=bool(slot_values))
                if problem:
                    continue
                if slot_values:
                    slot_insertions[tokens] = tuple(slot_values)
                    allowed, value = True, slot_values[0]
                else:
                    allowed, value = self._repair_offer(issue, tokens, *target)
                if allowed:
                    paths.add(tokens)
                    if example is None and value is not REQUIREMENTS_OMITTED:
                        example = {"path": _repair_path(tokens), "value": value}
            if paths:
                self._pending_repair = {
                    **raw, "attemptId": f"att-{uuid.uuid4().hex}",
                    "binding": self._repair_binding(), "failCode": code,
                    "paths": sorted(paths, key=_repair_path), "example": example,
                    "slotInsertions": slot_insertions,
                    "issueSignature": (code, tuple(sorted((i.stage, i.path,
                        (i.details or {}).get("code") or "") for i in issues))),
                }
                outcome.observation["repairable"] = self.pending_repair_info()
        return outcome

    def _observation(self, outcome: TrialOutcome, supply_plan: dict,
                     requirements: list[dict] | None = None,
                     requirement_version: str = "") -> dict:
        """给下一轮模型的真实观察（§3.5）：结构化事实，不含完整数据行。"""
        from app.services import display_requirements as _dr
        supply = outcome.supply or {}
        render = outcome.render or {}
        slot_sources = {}
        for slot_id, payload in (supply.get("results") or {}).items():
            if isinstance(payload, dict):
                slot_sources[slot_id] = {
                    "simulated": bool(payload.get("simulated")),
                    "shape": payload.get("shape"),
                }
        supply_view: dict[str, Any] = {
            "period": outcome.period,
            "dataIdentity": supply.get("data_identity") or supply.get("dataIdentity"),
            "generatorVersion": supply.get("generator_version") or supply.get("generatorVersion"),
            "reused": outcome.supply_reused,
            "slotCount": len(supply.get("signatures") or []),
            # 供数来源逐槽摘要：模拟值冒充用户已给数据必须复核可见。
            "slotSources": slot_sources,
            "simulatedSlotCount": sum(1 for v in slot_sources.values() if v["simulated"]),
        }
        render_view = {
            "status": render.get("status"),
            "rendererVersion": render.get("rendererVersion"),
            "viewport": render.get("viewport"),
            "componentCount": render.get("componentCount"),
            "chartCount": render.get("chartCount"),
            "seriesTypes": render.get("seriesTypes"),
            "errors": render.get("errors"),
            "screenshot": render.get("screenshotRef"),
        }
        return {
            "ok": True,
            "code": outcome.code,
            "trialId": self.trial_id,
            "trialRevision": outcome.trial_revision,
            "targetId": self.target_id,
            "baseVersion": self.base_version,
            "diff": outcome.diff,
            "warnings": outcome.warnings,
            "supply": supply_view,
            "render": render_view,
            "proof": outcome.proof,
            "exampleSourcesVerified": bool(outcome.example_provenance),
            "exampleSources": {
                "verifiedFieldCount": len(outcome.example_provenance),
                "digest": outcome.proof.get("exampleProvenanceHash"),
            },
            "dependencyImpacts": outcome.dependency_impacts,
            "supplyPlan": {
                "period": supply_plan.get("period"),
                "paramsBySlot": supply_plan.get("paramsBySlot") or {},
                "window": {"start": (supply.get("window") or {}).get("start"),
                           "end": (supply.get("window") or {}).get("end")},
            },
            "requirements": {
                "version": requirement_version,
                "count": len(requirements or []),
                "ids": [r.get("id") for r in requirements or []],
                "digest": _dr.requirements_digest(requirements or []),
            },
            "lastValidRevision": outcome.trial_revision,
        }

def resolve_component_supply(component: dict, *, period: str,
                             params_by_slot: dict | None = None,
                             window: dict | None = None,
                             report_id: str = "",
                             examples: dict | None = None,
                             example_refs: dict | None = None) -> dict:
    """统一供数入口（关卡 C/复审第六轮）：bound+simulated 全量签名与结果。

    供 TrialService 与 simulation_runner 共用，保证试做与模拟运行同源。
    G2（20261224）：组件声明 ``displayDataPlan`` 时，同一份明细先求值一次，
    再按计划填充各槽（共享源只读一次）；明确样例保真（不加噪声、不换分类、
    不把分类表变成时间序列）。绑定槽位仍按原授权只读解析；计划输出指向绑定
    槽位时记录 BINDING_CONFLICT 问题（由调用方拒绝，不用模拟值遮盖）。
    """
    from app.services import display_data_plan
    from app.services.offline_binding import offline_result_for_slot

    plan = component.get("displayDataPlan")
    plan_values: dict[str, Any] = {}
    plan_problems: list[tuple[str, str]] = []
    plan_identity: str | None = None
    completeness: dict[str, str] = {}
    bound_results: dict[str, dict] = {}
    simulated_slots: list[dict] = []
    for slot in component.get("dataSlots") or []:
        if not isinstance(slot, dict) or not slot.get("id"):
            continue
        source = offline_result_for_slot(component, slot)
        if source.get("source") == "bound":
            bound_results[slot["id"]] = source
        else:
            simulated_slots.append(slot)

    if plan is not None:
        plan_problems.extend(display_data_plan.validate_display_data_plan(plan))
        if plan_problems:
            # An invalid declaration cannot authorize simulated fallback.
            simulated_slots = []
    if isinstance(plan, dict) and not plan_problems:
        # 绑定冲突：计划输出不得覆盖有效绑定（02B §3.1——先说明问题，不遮盖）。
        bound_ids = set(bound_results)
        for i, out in enumerate(plan.get("outputs") or []):
            if isinstance(out, dict) and out.get("slotId") in bound_ids:
                plan_problems.append((
                    f"displayDataPlan.outputs[{i}].slotId",
                    f"槽位 {out.get('slotId')} 已有有效绑定，计划不能用样例覆盖；"
                    f"如需更换数据请先由用户调整绑定"))
        # 源解析：userExample 来自请求级样例（一次读取），binding 来自绑定行。
        sources: dict[str, list[dict]] = {}
        for ds in plan.get("datasets") or []:
            if not isinstance(ds, dict) or not ds.get("id"):
                continue
            ds_id = ds.get("id")
            if ds.get("source") == "userExample":
                if ds_id not in (examples or {}):
                    continue
                rows = examples[ds_id]
                if rows is None:
                    sources[ds_id] = rows
                    continue
                norm_rows, norm_problems = display_data_plan.normalize_example_rows(
                    rows, ds, path=f"supply.examples.{ds_id}")
                plan_problems.extend(norm_problems)
                sources[ds_id] = norm_rows
            elif ds.get("source") == "binding":
                binding_slot = ds.get("bindingSlotId")
                payload = bound_results.get(binding_slot) or {}
                rows = payload.get("rows")
                if 'rows' in payload:
                    sources[ds_id] = rows
        filtered = {}
        values, problems, completeness = display_data_plan.evaluate_display_data_plan(
            plan, sources, filtered_rows=filtered)
        plan_values = values
        plan_problems.extend(problems)
        if plan_problems:
            plan_values, completeness = {}, {}
        else:
            plan_identity = display_data_plan.plan_data_identity(
                plan, sources, window=window, binding_signature=sorted(bound_ids))
        # 计划驱动的槽位退出模拟生成（避免同一槽位既被计划又被通用默认值填充）。
        planned_slot_ids = {out.get("slotId") for out in plan.get("outputs") or []
                            if isinstance(out, dict)}
        simulated_slots = [s for s in simulated_slots if s.get("id") not in planned_slot_ids]

    simulated_component = {**component, "dataSlots": simulated_slots}
    sim_signatures, _resolved = simulated_data.signatures_for(
        simulated_component, period=period, params_by_slot=params_by_slot, window=window)
    bound_signatures = []
    for slot_id, source in bound_results.items():
        slot = next((s for s in component.get("dataSlots") or []
                     if s.get("id") == slot_id), {}) or {}
        bound_signatures.append({
            "slotId": slot_id, "shape": slot.get("shape"),
            "valueType": slot.get("valueType"), "unit": slot.get("unit"),
            "source": "bound", "inputId": source.get("inputId"),
            "querySignature": source.get("querySignature"),
            "windowStart": (source.get("window") or {}).get("start"),
            "windowEnd": (source.get("window") or {}).get("end"),
        })
    signatures = [*sim_signatures, *bound_signatures]
    built = simulated_data.build_supply(
        simulated_component, period=period, params_by_slot=params_by_slot, window=window)
    results = {**built["results"], **bound_results}
    plan_signatures: list[dict] = []
    if plan_values:
        slot_by_id = {s.get("id"): s for s in component.get("dataSlots") or []
                      if isinstance(s, dict)}
        for out in plan.get("outputs") or []:
            if not isinstance(out, dict):
                continue
            slot_id = out.get("slotId")
            if slot_id not in slot_by_id or slot_id in bound_results or slot_id not in plan_values:
                continue  # 中间结果或绑定冲突（冲突已记入 plan_problems）
            value = plan_values[slot_id]
            slot = slot_by_id[slot_id]
            if isinstance(value, list):
                results[slot_id] = {"rows": value, "source": "displayPlan",
                                    "completeness": completeness[slot_id]}
            else:
                results[slot_id] = {"value": value, "source": "displayPlan",
                                    "completeness": completeness[slot_id]}
            plan_signatures.append({
                "slotId": slot_id, "shape": slot.get("shape"),
                "valueType": slot.get("valueType"), "unit": slot.get("unit"),
                "source": "displayPlan", "dataIdentity": plan_identity,
                "op": out.get("op"), "from": out.get("from"),
            })
        signatures = [*plan_signatures, *sim_signatures, *bound_signatures]
    identity_material = json.dumps(
        {"signatures": signatures, "results": results},
        ensure_ascii=False, sort_keys=True)
    data_identity = hashlib.sha256(identity_material.encode("utf-8")).hexdigest()
    window_out = next(iter(bound_results.values())).get("window") \
        if bound_results else built["window"]
    return {
        "supply_id": f"sup-{uuid.uuid4().hex[:12]}",
        "report_id": report_id,
        "target_id": component.get("id") or "",
        "window": window_out,
        "signatures": signatures,
        "results": results,
        "data_identity": data_identity,
        "generator_version": built["generatorVersion"],
        "plan": {
            "identity": plan_identity,
            "problems": [list(p) for p in plan_problems],
            "values": {k: (v if isinstance(v, (int, float, str, bool)) or v is None
                           else {"rowsCount": len(v)})
                       for k, v in plan_values.items()},
        } if plan is not None else None,
        "created_at": clock.iso(clock.now()),
    }
