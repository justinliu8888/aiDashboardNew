"""展示需求规划（G1，02A §2/§3）：要求清单、保护项与复杂度分流。

模型从用户原话提取 ``requirements``（id/source/target/expect/preserve/evidence/
强制或偏好），程序负责：规范化校验、要求版本分配、保护项追加（权限/目标/外层
几何/绑定/未授权字段/稳定 ID）以及按**候选结构差异**交叉检查复杂度分流。
分流依据依赖与约束（02A §2），不按字数、行业或固定词表。

业务词（设备、圆环、状态等）只出现在测试夹具；本模块不含任何业务特判。
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from app.services.component_contract import (
    DISPLAY_METRICS,
    _table_text_style_rules,
    query_field_capability,
    slot_references,
    text_blocks,
)
from app.services.trial_service import canonical_sha256

# 要求清单上限（超出给明确错误，不静默截断）。
MAX_REQUIREMENTS = 64
# 期望类型白名单：relation 数据关系 / category 分类与顺序 / derived 派生标量 /
# geometry 精确几何 / interaction 交互 / text 文本内容 / style 样式 / data 数据保真。
EXPECT_TYPES = {"relation", "category", "derived", "geometry",
                "interaction", "text", "style", "data"}
# 取证方式白名单。
EVIDENCE_TYPES = {"render", "table", "interaction", "geometry", "text", "none"}


@dataclass
class RequirementIssue:
    """要求清单的结构问题（供 PLAN_INVALID 反馈，先于供数/渲染）。"""
    path: str
    message: str
    details: dict | None = None

    def as_dict(self) -> dict:
        out = {"path": self.path, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out


_PATH = re.compile(r"[\w-]+(?:\.[\w-]+|\[(?:0|[1-9][0-9]{0,5})\])*")
_PATH_PART = re.compile(r"([\w-]+)|\[([0-9]+)\]")
_FACT_FIELDS = {"actual", "passed", "status", "verified", "facts"}
# Do not treat dropped polarity, scope, or clause delimiters as a display-only edit.
_QUALIFIER = re.compile(r"[，。；、！？：,.;!?：:0-9]|不|非|未|仅|只|除|如果|当|至少|至多|"
                        r"\b(?:no|not|never|only|except|unless|if|when|at least|at most)\b", re.I)


def _fact_paths(value: Any, path: str):
    if isinstance(value, dict):
        for key, child in value.items():
            sub = f"{path}.{key}"
            if key in _FACT_FIELDS:
                yield sub
            # Data rows and expected values can have business fields named status etc.
            elif key not in {"rows", "value", "values"}:
                yield from _fact_paths(child, sub)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _fact_paths(child, f"{path}[{index}]")


def _stable_path(path: str, component: dict | None) -> str | None:
    if path == "$":
        return path
    path = path.removeprefix("$.")
    if not _PATH.fullmatch(path):
        return None
    if component is None:
        return path
    node: Any = component
    parts = []
    tokens = _PATH_PART.findall(path)
    for index, (key, position) in enumerate(tokens):
        if isinstance(node, list):
            if position:
                i = int(position)
                key = node[i].get("id") if i < len(node) and isinstance(node[i], dict) else None
            matches = [item for item in node if isinstance(item, dict) and item.get("id") == key]
            if not isinstance(key, str) or not re.fullmatch(r"[\w-]+", key) or len(matches) != 1:
                return None
            node = matches[0]
        elif isinstance(node, dict) and not position:
            if key not in node:
                # A known optional table property may not yet exist on a failed draft.
                remaining = [part for part, pos in tokens[index:] if not pos]
                if len(remaining) == len(tokens) - index and "table" in parts:
                    field = parts[parts.index("table") + 1:] + remaining
                    if (len(field) == 2 and field[0] in {"cellStyle", "headerStyle"}
                            and field[1] in _table_text_style_rules()):
                        return ".".join(parts + remaining)
                    if query_field_capability({"componentType": "table", "field": ".".join(field)},
                                              None, None)["example"] is not None:
                        return ".".join(parts + remaining)
                return None
            node = node.get(key)
        else:
            return None
        parts.append(key)
    return ".".join(parts)


def _source_location(text: str, quote: str) -> tuple[int, int] | None:
    start = text.find(quote)
    if start < 0 or text.find(quote, start + 1) >= 0:
        return None
    return start, start + len(quote)


def _metric_target(target: dict, component: dict | None) -> tuple[dict | None, list[str]]:
    parts = target.get("path", "$").split(".")
    while parts[:2] == ["custom", "items"] and len(parts) >= 3:
        if component is not None:
            children = (component.get("custom") or {}).get("items") or []
            component = next((child for child in children
                              if isinstance(child, dict) and child.get("id") == parts[2]), None)
        parts = parts[3:]
    return component, parts


_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_TABLE_COUNTS = re.compile(
    r"(?:表格(?:必须|应当|应)?(?:有|由|包含|显示)|(?:the\s+)?table\s+(?:(?:must|should)\s+have|has))"
    r"\s*((?:[0-9]+\s*(?:行|列|rows?\b|columns?\b)(?:\s*(?:and\s+|和|、))?\s*){1,2})(?:组成)?",
    re.I,
)
_COUNT = re.compile(r"([0-9]+)\s*(行|列|rows?\b|columns?\b)", re.I)
_NATURAL_MEASUREMENTS = (
    ("tableWidth", r"(?:表格宽度|(?:the )?table width)"),
    ("tableHeight", r"(?:表格高度|(?:the )?table height)"),
    ("rowHeight", r"(?:每行高度|表格行高|(?:table )?row height)"),
    ("innerRadius", r"(?:内半径|inner radius)"),
    ("outerRadius", r"(?:外半径|outer radius)"),
    ("ringGap", r"(?:双环间距|环间距|(?:the )?ring gap)"),
    ("fontSize", r"(?:字号|font size)"),
)
_NATURAL_FLAGS = (
    ("hasHeader", False, r"(?:表格(?:无|不显示)表头|(?:the )?table (?:has no|must not show a) header|no table header)"),
    ("hasHeader", True, r"(?:表格(?:有|显示)表头|(?:the )?table (?:has|must show) a header)"),
    ("clockwise", False, r"(?:逆时针(?:绘制|排列)?|counter[ -]?clockwise)"),
    ("clockwise", True, r"(?:顺时针(?:绘制|排列)?|clockwise)"),
    ("concentric", True, r"(?:双环同心|(?:the )?rings (?:are|must be) concentric)"),
)
_LABELS_COMPLETE = re.compile(
    r"(?:所有|全部|每个)?(?:饼图|圆环)?标签(?:都|均)?(?:必须|应当|应|须)?(?:完整显示|完整展示|不得截断|不能截断|不可截断)"
    r"|(?:完整显示|完整展示)(?:所有|全部)?(?:饼图|圆环)?标签"
    r"|(?:all\s+)?(?:pie\s+)?labels?\s+(?:(?:(?:must|should)\s+)?be\s+)?(?:fully\s+(?:visible|displayed)|untruncated)"
    r"|(?:all\s+)?(?:pie\s+)?labels?\s+(?:must|should)\s+not\s+be\s+truncated"
    r"|(?:display|show) (?:all )?(?:pie )?labels? in full|full (?:pie )?labels",
    re.I,
)


def _discovery_targets(component: dict) -> dict[str, dict]:
    paths: dict[str, list[tuple[str | None, dict]]] = {"table": [], "pie": []}
    stack: list[tuple[str | None, dict]] = [("$", component)]
    while stack:
        path, node = stack.pop()
        if node.get("type") == "table":
            paths["table"].append((path, node))
        if any(isinstance(s, dict) and s.get("type") == "pie"
               for s in (node.get("options") or {}).get("series", [])):
            paths["pie"].append((path, node))
        for child in (node.get("custom") or {}).get("items") or []:
            if not isinstance(child, dict):
                continue
            resolved = None
            if path is not None and isinstance(child_id := child.get("id"), str):
                prefix = "custom.items" if path == "$" else f"{path}.custom.items"
                child_path = f"{prefix}.{child_id}"
                if _stable_path(child_path, component) == child_path:
                    resolved = child_path
            # Unaddressable children still count against uniqueness.
            stack.append((resolved, child))
    targets = {}
    for family, matches in paths.items():
        if len(matches) == 1 and matches[0][0] is not None:
            path, node = matches[0]
            targets[family] = {"path": path}
            if family == "pie" and sum(isinstance(s, dict) and s.get("type") == "pie"
                                       for s in node["options"]["series"]) == 1:
                targets["series"] = {"path": path}
    if component.get("type") == "text" and len((component.get("text") or {}).get("blocks") or []) == 1:
        targets["text"] = {"path": "$"}
    return targets


def discover_display_requirements(text: str, component: dict | None) -> list[dict]:
    """Discover exact, independently checkable clauses for unambiguous targets.

    Unmatched prose, ranges, conditions and ambiguous subtargets stay in semantic review.
    Returned spans identify the actual metric phrase, not merely the surrounding clause.
    """
    if not component:
        return []
    targets = _discovery_targets(component)
    found = []

    def add(metric, value, start, end):
        spec = DISPLAY_METRICS[metric]
        found.append({"metric": metric, "value": value, "unit": spec.unit, "target": dict(targets[spec.target]),
                      "start": start, "end": end})

    for clause in re.finditer(r"(?:[0-9]\.[0-9]|[^。；;!?！？\n.])+", text):
        fragment = clause[0].strip()
        offset = clause.start() + len(clause[0]) - len(clause[0].lstrip())
        if not fragment or re.search(r"如果|尽量|建议|优先|至少|至多|最多|最少|\b(?:if|prefer|ideally|at least|at most)\b",
                                     fragment, re.I):
            continue
        counts = _TABLE_COUNTS.fullmatch(fragment) if "table" in targets else None
        if counts:
            for m in _COUNT.finditer(counts[1]):
                metric = "rowCount" if m[2].lower().startswith(("行", "row")) else "columnCount"
                start = offset + counts.start(1)
                if len(m[1]) <= 9:
                    add(metric, int(m[1]), start + m.start(), start + m.end())
        for metric, name in _NATURAL_MEASUREMENTS:
            spec = DISPLAY_METRICS[metric]
            if spec.target not in targets:
                continue
            m = re.fullmatch(rf"{name}\s*(?:应为|约为|为|约|[:：=]|(?:must be|is|about)\s+)?\s*"
                             rf"({_NUMBER})\s*(?:px|像素|pixels?)", fragment, re.I)
            if m and len(m[1]) <= 16:
                add(metric, float(m[1]), offset, offset + len(fragment))
        for metric, value, pattern in _NATURAL_FLAGS:
            if DISPLAY_METRICS[metric].target in targets and re.fullmatch(pattern, fragment, re.I):
                add(metric, value, offset, offset + len(fragment))
        if "series" in targets and _LABELS_COMPLETE.fullmatch(fragment):
            add("labelsComplete", True, offset, offset + len(fragment))
    return found


def _covers_metric(req: dict, item: dict, message_id: str) -> bool:
    target = {"path": "$", **req["target"]}
    return (req["expect"].get("metric") == item["metric"]
            and req["expect"].get("value") == item["value"]
            and target == item["target"] and req["mandatory"]
            and req["source"]["messageId"] == message_id
            and req["source"]["start"] <= item["start"] < item["end"] <= req["source"]["end"])


def missing_display_metric_coverage(requirements: list[dict], *, user_text: str,
                                    message_id: str, component: dict | None) -> list[RequirementIssue]:
    """Compare typed metric, exact meaning, target and source span independently."""
    missing = []
    for item in discover_display_requirements(user_text, component):
        metric = item["metric"]
        if any(_covers_metric(req, item, message_id) for req in requirements):
            continue
        missing.append(RequirementIssue("requirements", f"清单未覆盖原文中的 {metric}；请提交对应实测要求",
                                        {"code": "REQUIREMENT_METRIC_UNCOVERED", "messageId": message_id, **item}))
    return missing


def _add_natural_measurement_requirements(out: list[dict], issues: list[RequirementIssue],
                                    messages: dict[str, str], component: dict | None,
                                    verified_mandatory: list[dict] | None) -> None:
    ids = {req["id"] for req in out}
    for mid, text in messages.items():
        for item in discover_display_requirements(text, component):
            metric = item["metric"]
            if metric not in {"labelsComplete", "rowHeight"} or any(_covers_metric(req, item, mid) for req in out):
                continue
            spec = DISPLAY_METRICS[metric]
            start, end = item["start"], item["end"]
            quote = text[start:end]
            source = {"quote": quote, "messageQuote": quote, "messageId": mid, "start": start, "end": end}
            identity = {"source": source, "target": item["target"]}
            rid = ("auto-labels-" if metric == "labelsComplete" else "auto-row-height-") + canonical_sha256(identity)[:20]
            if len(out) >= MAX_REQUIREMENTS or rid in ids:
                code = "REQUIREMENTS_LIMIT" if len(out) >= MAX_REQUIREMENTS else "REQUIREMENT_ID_DUP"
                issues.append(RequirementIssue("requirements", f"无法追加 {metric} 实测：清单已满或 ID 冲突",
                                               {"code": code, "requirementId": rid}))
                return
            req = {"id": rid, "source": source, "target": item["target"],
                   "expect": {"type": spec.expect_types[0], "metric": item["metric"], "value": item["value"]},
                   "evidence": spec.evidence, "mandatory": True}
            out.append(req)
            ids.add(rid)
            if verified_mandatory is not None:
                verified_mandatory.append(req)


def _validate_metric(expect, target, component, evidence, invalid):
    metric = expect["metric"]
    spec = DISPLAY_METRICS.get(metric) if isinstance(metric, str) else None
    if spec is None:
        invalid("expect.metric", f"未知实测指标；可用：{'、'.join(DISPLAY_METRICS)}", "REQUIREMENT_METRIC_UNKNOWN")
        return
    code = "REQUIREMENT_METRIC_INVALID"
    if expect["type"] not in spec.expect_types:
        invalid("expect.type", f"{metric} 的 type 须为 {'|'.join(spec.expect_types)}", code)
    if "unit" in expect and (spec.unit is None or expect["unit"] != spec.unit):
        invalid("expect.unit", f"{metric} 的单位须为 {spec.unit or '无（省略 unit）'}", code)
    if "tolerance" in expect:
        invalid("expect.tolerance", "公差由实测指标规格固定，请省略 tolerance", code)
    if evidence not in {"render", spec.evidence}:
        invalid("evidence", f"{metric} 需要 render 或 {spec.evidence} 实测证据", code)
    value = expect.get("value")
    valid_value = {
        "number": lambda: type(value) in (int, float) and -1e9 <= value <= 1e9 and math.isfinite(value),
        "integer": lambda: type(value) is int and 0 <= value <= 1e9,
        "boolean": lambda: type(value) is bool,
        "string": lambda: isinstance(value, str) and (not spec.allowed or value in spec.allowed),
        "strings": lambda: isinstance(value, list) and bool(value) and all(isinstance(v, str) for v in value),
    }[spec.value_type]()
    if not valid_value:
        invalid("expect.value", f"{metric} 的 value 须为 {'|'.join(spec.allowed) or spec.value_type}", code)
    if not isinstance(target, dict):
        return
    allowed = {"series": {"seriesId", "ring"}, "column": {"columnIndex"},
               "text": {"blockId", "centerTextIndex"}}.get(spec.target, set())
    for field in sorted(target.keys() - {"path"} - allowed):
        invalid(f"target.{field}", f"{metric} 不接受此目标选择器", code)
    for field in ("columnIndex", "centerTextIndex"):
        if field in allowed and (field in target or field == "columnIndex"):
            index = target.get(field)
            if type(index) is not int or index < 0:
                invalid(f"target.{field}", "必须是从 0 起的整数", code)
    for field in allowed & {"seriesId", "blockId"}:
        if field in target and (not isinstance(target[field], str) or not target[field].strip()):
            invalid(f"target.{field}", "必须是非空字符串", code)
    if spec.target == "series" and "ring" in target and (
            target["ring"] not in ("inner", "outer") or "seriesId" in target):
        invalid("target.ring", "ring 须为 inner 或 outer，且不可与 seriesId 并用", code)
    if spec.target == "text" and "centerTextIndex" in target and "blockId" in target:
        invalid("target.centerTextIndex", "centerTextIndex 不可与 blockId 并用", code)

    node, tail = _metric_target(target, component)
    if node is None:
        return
    kind = node.get("type")
    options = node.get("options") or {}
    pies = [s for s in options.get("series", []) if isinstance(s, dict) and s.get("type") == "pie"]
    child_root = not tail or tail == ["$"]
    if not child_root and not (spec.target == "text" and tail[:2] == ["text", "blocks"]
                               and len(tail) >= 3 and "centerTextIndex" not in target):
        invalid("target.path", f"{metric} 须指向组件或文本块，不能指向其他配置字段", code)
        return
    if spec.target in {"table", "column"} and kind != "table":
        invalid("target.path", f"{metric} 须指向表格", code)
    elif spec.target in {"pie", "series"} and not pies:
        invalid("target.path", f"{metric} 须指向饼图", code)
    elif spec.target == "series":
        if "ring" in target and len(pies) != 2:
            invalid("target.ring", "ring 只适用于双环", code)
        elif isinstance(target.get("seriesId"), str):
            series_id = target["seriesId"]
            # Worker uses the configured ID first and the series name as its fallback.
            if sum(s.get("id", s.get("name")) == series_id for s in pies) != 1:
                invalid("target.seriesId", "须唯一匹配一个饼图系列", code)
        elif "ring" not in target and len(pies) != 1:
            invalid("target.seriesId", "多系列须用 seriesId 或 ring 定位", code)
    elif spec.target == "text" and (("centerTextIndex" not in target and kind != "text")
                                    or ("centerTextIndex" in target and not options)):
        invalid("target.path", f"{metric} 须指向文本块或有中心文字的图表", code)
    elif spec.target == "bounds" and tail != ["$"] and not options:
        invalid("target.path", "子项的 width/height 须指向图表；表格用 tableWidth/tableHeight", code)


def normalize_requirements(raw: Any, *, user_text: str = "",
                           original_message_id: str = "", related_messages: dict[str, str] | None = None,
                           component: dict | None = None,
                           verified_mandatory: list[dict] | None = None) -> tuple[list[dict], list[RequirementIssue]]:
    """规范化模型提交的要求清单；返回 (requirements, issues)。

    - raw 必须是数组；元素必须是对象。每条含稳定 id、source（原文出处）、
      target（组件内路径或逻辑名）、expect、可选 preserve/evidence/mandatory。
    - 模型不得提供已验事实：requirement 里出现 actual/passed/status 字段直接拒绝。
    - 缺 source 原文片段、缺 expect、未知 evidence/expect.type、重复 id 均逐条定位。
    - 唯一系列的明确标签完整性要求缺失时，按原话自动追加实测项。
    - verified_mandatory（如提供）只收集无逐项错误、ID 唯一且有可信原话出处的硬要求。
    """
    issues: list[RequirementIssue] = []
    if not isinstance(raw, list):
        return [], [RequirementIssue("requirements", "requirements 必须是数组；省略该字段可继承",
                                     {"code": "REQUIREMENTS_SHAPE"})]
    if len(raw) > MAX_REQUIREMENTS:
        return [], [RequirementIssue(
            "requirements", f"要求条数超过上限 {MAX_REQUIREMENTS}，请合并同类要求",
            {"code": "REQUIREMENTS_LIMIT", "limit": MAX_REQUIREMENTS})]
    seen_ids: set[str] = set()
    out: list[dict] = []
    id_counts = Counter(item["id"].strip() for item in raw
                        if isinstance(item, dict) and isinstance(item.get("id"), str))
    origin = original_message_id or "current"
    messages = {**(related_messages or {}), origin: user_text}
    for i, item in enumerate(raw):
        path = f"requirements[{i}]"
        issue_start = len(issues)
        if not isinstance(item, dict):
            issues.append(RequirementIssue(path, "要求必须是对象",
                                           {"code": "REQUIREMENT_SHAPE"}))
            continue
        for fact_path in _fact_paths(item, path):
            issues.append(RequirementIssue(fact_path, "要求不得携带已验事实字段（实际值由程序取证）",
                                           {"code": "REQUIREMENT_CARRIES_FACTS"}))
        rid = item.get("id")
        if not isinstance(rid, str) or not rid.strip():
            issues.append(RequirementIssue(f"{path}.id", "要求缺少稳定 id",
                                           {"code": "REQUIREMENT_ID_MISSING"}))
            continue
        rid = rid.strip()
        if rid in seen_ids:
            issues.append(RequirementIssue(f"{path}.id", f"要求 id 重复：{rid}",
                                           {"code": "REQUIREMENT_ID_DUP"}))
            continue
        seen_ids.add(rid)
        source = item.get("source")
        if not isinstance(source, dict) or not {"quote", "messageQuote"}.intersection(source):
            issues.append(RequirementIssue(
                f"{path}.source", "要求必须携带用户原话片段 source.quote（可核对的出处）",
                {"code": "REQUIREMENT_SOURCE_MISSING"}))
            continue
        expect = item.get("expect")
        if not isinstance(expect, dict) or not str(expect.get("type") or "").strip():
            issues.append(RequirementIssue(
                f"{path}.expect", "要求必须携带结构化 expect（至少含 type）",
                {"code": "REQUIREMENT_EXPECT_MISSING"}))
            continue
        if not isinstance(expect["type"], str) or expect["type"] not in EXPECT_TYPES:
            issues.append(RequirementIssue(
                f"{path}.expect.type",
                f"未知期望类型（合法：{'/'.join(sorted(EXPECT_TYPES))}）",
                {"code": "REQUIREMENT_EXPECT_TYPE", "actual": expect["type"],
                 "expected": "允许的期望类型", "allowed": sorted(EXPECT_TYPES)}))
            continue
        evidence = item.get("evidence", expect.get("evidence", "render"))
        if (not isinstance(evidence, str) or evidence not in EVIDENCE_TYPES
                or ("evidence" in expect and expect["evidence"] != evidence)):
            issues.append(RequirementIssue(
                f"{path}.evidence",
                f"未知取证方式 {evidence}（合法：{'/'.join(sorted(EVIDENCE_TYPES))}）",
                {"code": "REQUIREMENT_EVIDENCE_TYPE"}))
            continue
        def invalid(field: str, message: str, code: str) -> None:
            issues.append(RequirementIssue(f"{path}.{field}", message,
                                           {"code": code, "requirementId": rid}))

        quote = source.get("quote", source.get("messageQuote"))
        mid = source.get("messageId", origin)
        if not isinstance(mid, str) or (mid != "current" and mid not in messages):
            invalid("source.messageId", "引用的消息不属于本请求", "REQUIREMENT_SOURCE_MESSAGE")
        mid = origin if mid == "current" else mid
        if not isinstance(quote, str) or not quote.strip() or (
                "messageQuote" in source and source["messageQuote"] != quote):
            invalid("source.quote", "原话片段必须是非空字符串且引用字段一致", "REQUIREMENT_SOURCE_QUOTE")
        elif isinstance(mid, str) and mid in messages and _source_location(messages[mid], quote.strip()) is None:
            invalid("source.quote", "原话片段必须在所引用的用户消息中唯一定位，请补足上下文",
                    "REQUIREMENT_SOURCE_QUOTE")
        mandatory = item.get("mandatory", True)
        if not isinstance(mandatory, bool):
            invalid("mandatory", "mandatory 必须是布尔值", "REQUIREMENT_MANDATORY_TYPE")
        preserve = item.get("preserve")
        if preserve is not None and not isinstance(preserve, (dict, list)):
            invalid("preserve", "preserve 必须是对象、数组或 null", "REQUIREMENT_PRESERVE_TYPE")
        target = item.get("target", {})
        if not isinstance(target, dict):
            invalid("target", "target 必须是对象；根目标可用 {} 或 {path: '$'}", "REQUIREMENT_TARGET_TYPE")
        elif target and "field" in target and "path" not in target and "logicalName" not in target:
            fields = ("componentType", "field", "columnFormat")
            if (any(not isinstance(target[key], str) or not target[key].strip()
                    for key in fields if key in target)
                    or query_field_capability(target, expect.get("value"), expect.get("unit"))["example"] is None):
                invalid("target.field", "目标必须引用已登记的能力字段", "REQUIREMENT_TARGET_PATH")
            target = copy.deepcopy(target)
        elif target and "metric" in expect and not ({"path", "logicalName", "field"} & target.keys()):
            target = {"path": "$", **target}
        elif target:
            target = copy.deepcopy(target)
            key = "path" if "path" in target else "logicalName"
            value = target.get(key)
            if key == "logicalName" and "logicalName" in target and isinstance(value, str):
                # A logical name is resolved by the same stable-ID path grammar.
                value = f"custom.items.{value}"
            stable = _stable_path(value, component) if isinstance(value, str) else None
            if stable is None:
                invalid(f"target.{key}", "目标须是组件内可解析的稳定 ID 路径", "REQUIREMENT_TARGET_PATH")
            else:
                target.pop("logicalName", None)
                target["path"] = stable
        if "metric" in expect and len(issues) == issue_start:
            _validate_metric(expect, target, component, evidence, invalid)
        if len(issues) != issue_start or id_counts[rid] != 1:
            continue
        quote = quote.strip()
        normalized_source = {"quote": quote, "messageQuote": quote, "messageId": mid}
        location = _source_location(messages[mid], quote)
        if location:
            normalized_source.update(start=location[0], end=location[1])
        out.append({
            "id": rid,
            "source": normalized_source,
            "target": target,
            "expect": copy.deepcopy(expect),
            **({"preserve": copy.deepcopy(preserve)} if "preserve" in item else {}),
            "evidence": evidence,
            "mandatory": mandatory,
        })
        if verified_mandatory is not None and mandatory:
            verified_mandatory.append(out[-1])
    if not issues:
        _add_natural_measurement_requirements(out, issues, messages, component, verified_mandatory)
    if not issues:
        for mid, text in messages.items():
            issues.extend(missing_display_metric_coverage(out, user_text=text, message_id=mid, component=component))
    return out, issues


_RETAINED_FIELDS = ("target", "expect", "mandatory", "preserve", "evidence")


def requirement_conflicts(prior: dict, current: dict, *, origin: str = "current") -> list[str]:
    """Compare typed JSON fields; only a verified quote within the frozen citation may vary."""
    conflicts = [key for key in _RETAINED_FIELDS if canonical_sha256({key: prior[key]} if key in prior else {})
                 != canonical_sha256({key: current[key]} if key in current else {})]
    old, new = prior["source"], current["source"]
    if old.get("messageId", origin) != new.get("messageId", origin):
        conflicts.append("source.messageId")
    elif old["quote"] != new["quote"]:
        # Keep the original qualification, and never shorten across line boundaries
        # or accept ambiguous occurrences anywhere in the cited message.
        if not (prior.get("target", {}).get("path") not in {None, "$"}
                and old["quote"].endswith(new["quote"])
                and len(old["quote"].splitlines()) == len(new["quote"].splitlines()) == 1
                and not _QUALIFIER.search(old["quote"][:-len(new["quote"])])
                and "start" in old and "start" in new and old.get("end") == new.get("end")
                and new["start"] > old["start"]):
            conflicts.append("source.quote")
    return conflicts


def reconcile_requirements(effective: list[dict], retained: dict[str, dict], *, origin: str) -> tuple:
    """Freeze equivalent submissions and return per-ID conflicts and independent additions."""
    by_id = {req["id"]: req for req in effective}
    conflicts: dict[str, dict] = {}
    additions = {}
    for rid, prior in retained.items():
        current = by_id.get(rid)
        fields = requirement_conflicts(prior, current, origin=origin) if current is not None else []
        if current is None or fields:
            conflicts[rid] = {"fields": fields, "reason": "missing" if current is None else "fieldConflict"}
        else:
            by_id[rid] = copy.deepcopy(prior)
    for rid, req in list(by_id.items()):
        if not req["mandatory"] or rid in retained:
            continue
        alias = next((prior_id for prior_id, prior in (retained | additions).items()
                      if not requirement_conflicts(prior, req, origin=origin)
                      or not requirement_conflicts(req, prior, origin=origin)), None)
        if alias is not None:
            conflicts[alias] = {"fields": ["id"], "reason": "alias", "submittedId": rid}
        else:
            additions[rid] = req
    return list(by_id.values()), conflicts, additions


def unresolved_retained_targets(retained: list[dict], component: dict) -> dict[str, dict]:
    return {req["id"]: {"fields": ["target.path"], "reason": "targetUnavailable",
                        "retainedTarget": copy.deepcopy(req["target"])}
            for req in retained if isinstance(path := req.get("target", {}).get("path"), str)
            and _stable_path(path, component) is None}


def requirement_version(requirements: list[dict], *, base_version: int) -> str:
    """程序分配的要求版本：绑定基线版本与规范化清单内容（修正/复核不改变清单
    内容时版本稳定；任何增删改都产生新版本）。"""
    return "reqv-" + hashlib.sha256(canonical_sha256({
        "baseVersion": int(base_version),
        "requirements": requirements,
    }).encode("utf-8")).hexdigest()[:16]


def protected_items(baseline: dict, after: dict) -> list[dict]:
    """程序始终追加的保护项（G1.1）：目标、外层几何、绑定、稳定 ID。

    每项 {code, path, expect}；由试做服务在要求核对阶段逐项程序核查，
    模型无权增删或放行。
    """
    items: list[dict] = [
        {"code": "TARGET_ID", "path": "id", "expect": str(baseline.get("id") or "")},
    ]
    if isinstance(baseline.get("layout"), dict):
        items.append({"code": "OUTER_LAYOUT", "path": "layout",
                      "expect": copy.deepcopy(baseline["layout"])})
    base_bindings = baseline.get("dataBindings")
    if base_bindings:
        items.append({"code": "BINDINGS_PRESERVED", "path": "dataBindings",
                      "expect": copy.deepcopy(base_bindings)})
    # 稳定 ID：仍被引用的既有槽位不得更名（引用随 ID 解析）。
    base_refs = {r.get("slotId") for r in slot_references(baseline)}
    after_slots = {s.get("id") for s in after.get("dataSlots") or []}
    for slot_id in sorted(base_refs):
        if slot_id and slot_id in after_slots:
            continue
        items.append({"code": "SLOT_ID_STABLE", "path": f"dataSlots.{slot_id}",
                      "expect": f"既有槽位 {slot_id} 仍被引用时不得更名或删除"})
    return items


def _inline_marker_slots(component: dict) -> set[str]:
    """文本内嵌 {{slots.x}} 标记引用的槽位 ID。"""
    pattern = re.compile(r"\{\{slots\.([A-Za-z][A-Za-z0-9_]*)\}\}")
    out: set[str] = set()
    stack = [component]
    while stack:
        cur = stack.pop()
        if not isinstance(cur, dict):
            continue
        for block in (cur.get("text") or {}).get("blocks") or []:
            if isinstance(block, dict):
                out.update(pattern.findall(str(block.get("content") or "")))
        for child in (cur.get("custom") or {}).get("items") or []:
            stack.append(child)
    return out


def _data_target_keys(component: dict) -> set[tuple]:
    """组件内消费数据的展示位置集合：(pathKey, slotKind)。"""
    keys: set[tuple] = set()
    for ref in slot_references(component):
        keys.add((json.dumps(ref.get("path") or [], ensure_ascii=False),
                  str(ref.get("slot") or "").split(":")[0]))
    for entry in text_blocks(component):
        content = str((entry["block"] or {}).get("content") or "")
        if "{{slots." in content:
            keys.add((json.dumps(entry["path"], ensure_ascii=False), "text"))
    return keys


def _plan_derived(plan: Any) -> bool:
    """displayDataPlan 是否声明派生/共享关系（跨位置计算或共享源）。"""
    return isinstance(plan, dict) and bool((plan.get("outputs") or []))


def _interaction_added(before: dict, after: dict) -> bool:
    """交互配置是否为本轮新增/变更（tooltip 触发或格式器）。"""
    def tip(comp: dict) -> list:
        out = []
        stack = [comp]
        while stack:
            cur = stack.pop()
            if not isinstance(cur, dict):
                continue
            options = cur.get("options")
            if isinstance(options, dict) and isinstance(options.get("tooltip"), dict):
                out.append(copy.deepcopy(options["tooltip"]))
            for child in (cur.get("custom") or {}).get("items") or []:
                stack.append(child)
        return out

    return canonical_sha256(tip(before)) != canonical_sha256(tip(after)) and bool(tip(after))


def plan_required(after: dict, baseline: dict, requirements: list[dict] | None = None) -> bool:
    """结构交叉检查：本次候选是否需要显式规划（02A §2）。

    按**差异与依赖**判定（A1：单属性编辑即使落在复杂组件上也走短路径）：
    - 声明了 displayDataPlan 输出（共享源/派生，02B 契约要求显式声明）；
    - 同一槽位被 ≥2 个不同位置引用（共享源跨位置），或标量文本标记与
      集合目标（图表/表格/指标）并存且本轮有新增/改指向（跨位置计算）；
    - 交互配置新增或变更；
    - 模型要求本身含 geometry/interaction/relation 强制项（精确几何、交互、
      数据关系由清单声明，程序无法从样式差推断）。
    """
    requirements = requirements or []
    if _plan_derived(after.get("displayDataPlan")):
        return True
    if _interaction_added(baseline, after):
        return True
    for req in requirements:
        etype = str((req.get("expect") or {}).get("type") or "")
        if etype in {"geometry", "interaction", "relation"} and req.get("mandatory", True):
            return True
    before_slots = {s.get("id") for s in baseline.get("dataSlots") or []}
    after_slots = {s.get("id") for s in after.get("dataSlots") or []}
    before_refs = {(json.dumps(r.get("path") or [], ensure_ascii=False), r.get("slot"),
                    r.get("slotId")) for r in slot_references(baseline)}
    after_refs = {(json.dumps(r.get("path") or [], ensure_ascii=False), r.get("slot"),
                   r.get("slotId")) for r in slot_references(after)}
    slots_changed = before_slots != after_slots
    refs_changed = before_refs != after_refs
    if not (slots_changed or refs_changed):
        return False
    # 跨位置计算：同一槽位既驱动标量文本又驱动集合目标（一份明细两处
    # 展示/合计）且本轮有变化。不同槽位各自独立填充是既有单槽能力。
    scalar_slots = {r.get("slotId") for r in slot_references(after)
                    if str(r.get("slot") or "").startswith("text:")}
    collection_slots = {r.get("slotId") for r in slot_references(after)
                        if str(r.get("slot") or "").split(":")[0]
                        in {"chart", "table", "metric"}}
    marker_slots = {m for m in _inline_marker_slots(after)}
    scalar_slots |= marker_slots
    chart_slots = {slot_id for _, slot, slot_id in after_refs if slot == "chart"}
    table_slots = {slot_id for _, slot, slot_id in after_refs if slot == "table"}
    return bool((scalar_slots & collection_slots) or
                (scalar_slots and chart_slots & table_slots))


def requirements_digest(requirements: list[dict]) -> str:
    """要求清单内容身份（复核绑定与复用判据用）。"""
    return canonical_sha256(requirements or [])
