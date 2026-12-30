"""B（20261227 任务书 §3）：模型输入副本的统一规范化。

工具 trial_component_change、直接 candidate、修正重试与 reuse_if_same
共用同一入口；进入严格校验、哈希和渲染的是同一份规范化结果。人工保存
不经过此入口（继续执行现有前端契约）。纯服务端确定性规则，不需要额外
模型调用来补默认值。

规则：
1. 槽位继承：同稳定 ID 且角色兼容（shape 相同，或双方 shape 缺省时
   valueType 相同）的存量槽先继承原设置——省略的 label/description/
   format/precision/unit/required 沿用原值，用户要求的精度不被静默改掉。
2. 新槽：shape 明确时由 slot_value_type 产生 valueType；对齐前端自动
   声明路径（data-slots.js generateSlotsFromTargets）的 format/precision/
   unit/required——metric → number、其余 → text；format 为 integer 时
   精度 0（整数显示零位小数）。仅补「省略且语义确定」的字段；0、false、
   空单位是显式值，保留不覆盖。
3. 显式错类型、非法枚举、精度越界、valueType 与 shape 冲突给出准确路径
   + 收到类型 + 允许值 + 最短修正示例；显式 null 依字段契约处理
   （description null → 空串，其余契约标量 null → 结构化问题）。
4. displayDataPlan：先校验显式值，缺省的版本、来源与槽位才可补齐；
   来源区分全量与派生行集，槽位按形状、展示字段与全局占用消歧。
"""
from __future__ import annotations

import copy
import json

from app.services.component_contract import (
    SLOT_ID_RE, SLOT_SHAPES, slot_references, slot_value_type, table_text_fields,
)
from app.services.display_data_plan import (
    MAX_DEPTH, PLAN_VERSION, SCALAR_OPS, nonblank, plan_dependency_issues,
    plan_issue, plan_shape_issues, source_fields_match,
)

#: 存量槽可继承的契约字段（省略时沿用原值）
SLOT_INHERIT_FIELDS = ("label", "format", "precision", "unit", "required")
SLOT_FORMATS = ("text", "number", "integer", "percent")


def _problem(code: str, path: str, message: str, **extra) -> dict:
    item = {"code": code, "path": path, "message": message}
    item.update(extra)
    return item


def _slot_field_problem(path: str, field: str, value: object,
                        expected: str, example: object) -> dict:
    received = "null" if value is None else type(value).__name__
    return _problem(
        "SLOT_FIELD_INVALID", f"{path}.{field}",
        f"{path}.{field} 收到 {received}；{expected}。"
        f'最短修正示例：{{"{path}.{field}": {json.dumps(example, ensure_ascii=False)}}}',
        expected=expected, actualType=received,
        example={f"{path}.{field}": example})


def _normalize_slots(baseline: dict | None, after: dict, problems: list[dict]) -> None:
    slots = after.get("dataSlots")
    if slots is None or not isinstance(slots, list):
        return  # 集合级结构错误交给契约校验
    base_by_id: dict[str, dict] = {}
    base_slots = (baseline or {}).get("dataSlots")
    for s in base_slots if isinstance(base_slots, list) else []:
        if isinstance(s, dict) and isinstance(s.get("id"), str) and s["id"] not in base_by_id:
            base_by_id[s["id"]] = s
    for idx, slot in enumerate(slots):
        path = f"dataSlots[{idx}]"
        if not isinstance(slot, dict):
            problems.append(_problem("SLOT_FIELD_INVALID", path,
                                     f"{path} 必须是槽位对象（收到 "
                                     f"{type(slot).__name__}）"))
            continue
        item = dict(slot)
        sid = item.get("id")
        prior = base_by_id.get(sid) if isinstance(sid, str) else None
        # 角色兼容：shape 相同，或本槽省略 shape 而与存量槽 valueType 一致
        compatible = prior is not None and (
            (item.get("shape") or prior.get("shape")) == prior.get("shape")
            or (item.get("shape") is None
                and slot_value_type(str(prior.get("shape") or "")) is not None
                and item.get("valueType") == slot_value_type(str(prior.get("shape") or ""))))
        shape = item.get("shape")
        if shape is None and compatible:
            shape = prior.get("shape")
            item["shape"] = shape
        if shape is not None and (not isinstance(shape, str) or shape not in SLOT_SHAPES):
            problems.append(_slot_field_problem(
                path, "shape", shape,
                f"shape 必须是 {'/'.join(sorted(SLOT_SHAPES))}", "metric"))
        resolved_vt = slot_value_type(str(shape)) if isinstance(shape, str) else None
        vt = item.get("valueType")
        if vt is None and resolved_vt:
            item["valueType"] = resolved_vt
        elif vt is not None and resolved_vt and vt != resolved_vt:
            problems.append(_problem(
                "SLOT_FIELD_INVALID", f"{path}.valueType",
                f"{path}.valueType 收到 {vt!r}，与 shape={shape!r} 推导的 "
                f"{resolved_vt!r} 冲突；valueType 由 shape 决定，省略即可。"
                f'最短修正示例：{{"{path}.valueType": "{resolved_vt}"}}',
                expected=f"与 shape {shape!r} 一致的 {resolved_vt!r}", actualType=type(vt).__name__))
        # 省略字段继承存量设置（用户要求的精度/单位等不被静默改掉）
        for f in SLOT_INHERIT_FIELDS:
            if f not in item and compatible and prior.get(f) is not None:
                item[f] = prior[f]
        # 显式 null / 错类型 / 越界 / 非法枚举：结构化问题（不静默修正）
        if item.get("description") is None:
            item["description"] = ""  # 前端契约容忍 description 空
        elif not isinstance(item.get("description"), str):
            problems.append(_slot_field_problem(path, "description",
                                                item["description"],
                                                "description 必须是字符串", ""))
        # label：省略 → 已按继承补齐或下方取 id；显式 null/非字符串 → 契约问题
        if "label" in slot and slot["label"] is not None and (
                not isinstance(slot["label"], str) or not slot["label"].strip()):
            problems.append(_slot_field_problem(path, "label", slot["label"],
                                                "label 必须是非空字符串", "数量"))
        if not item.get("label") and "label" not in slot:
            item["label"] = str(sid) if isinstance(sid, str) else ""
        if "format" not in item:
            # 前端 generateSlotsFromTargets 对齐：metric → number，其余 → text
            item["format"] = "number" if item.get("shape") == "metric" else "text"
        elif item["format"] not in SLOT_FORMATS:
            problems.append(_slot_field_problem(
                path, "format", item["format"],
                f"format 必须是 {'/'.join(SLOT_FORMATS)}",
                "integer" if item.get("shape") == "metric" else "text"))
        if "precision" not in item:
            # 省略精度：integer 显示零位小数，其余 1 位（与前端一致）
            item["precision"] = 0 if item.get("format") == "integer" else 1
        prec = item.get("precision")
        if isinstance(prec, bool) or not isinstance(prec, int) or not 0 <= prec <= 6:
            problems.append(_slot_field_problem(
                path, "precision", prec, "precision 必须是 0–6 的整数", 1))
        if "unit" in slot:
            if not isinstance(item.get("unit"), str):
                problems.append(_slot_field_problem(path, "unit", item["unit"],
                                                    "unit 必须是字符串（可为空串）", "台"))
        else:
            item.setdefault("unit", "")
        if "required" in slot:
            if not isinstance(item.get("required"), bool):
                problems.append(_slot_field_problem(path, "required", item["required"],
                                                    "required 必须是布尔值", True))
        else:
            item.setdefault("required", True)
        if isinstance(sid, str) and not SLOT_ID_RE.match(sid):
            problems.append(_problem(
                "SLOT_FIELD_INVALID", f"{path}.id",
                f"{path}.id 收到 {sid!r}；槽位 ID 必须字母开头，仅含字母/数字/下划线，"
                f'最长 80。最短修正示例：{{"{path}.id": "amount"}}'))
        slots[idx] = item


def _required_display_fields(component: dict) -> dict[str, set[str]]:
    def target_at(path):
        node = component
        for step in path:
            custom = node.get("custom")
            items = custom.get("items") if isinstance(custom, dict) else None
            if not isinstance(items, list):
                return {}
            matches = [child for child in items if isinstance(child, dict) and child.get("id") == step]
            if len(matches) != 1:
                return {}
            node = matches[0]
        return node

    by_slot: dict[str, set[str]] = {}
    for ref in slot_references({"slotReferences": component.get("slotReferences", [])}):
        if ref["slot"] not in ("chart", "table"):
            continue
        required = by_slot.setdefault(ref["slotId"], set())
        target = target_at(ref.get("path", []))
        if target.get("type") == "table" or ref["slot"] == "table":
            table = target.get("table")
            columns = table.get("columns") if isinstance(table, dict) else None
            if isinstance(columns, list):
                for col in columns:
                    if isinstance(col, dict) and col.get("visible") is not False and col.get("format") != "swatch":
                        required.update(field for _, field in table_text_fields(col) if nonblank(field))
            continue
        series = ref.get("series")
        for mapping in (series if isinstance(series, list) and series else [{}]):
            if isinstance(mapping, dict):
                for role in ("nameField", "valueField"):
                    field = mapping.get(role) or ref.get(role)
                    if field is None and target.get("type") in ("pie", "donut", "rose"):
                        field = "name" if role == "nameField" else "value"
                    if nonblank(field):
                        required.add(field)
    return by_slot


def _result_fields(out: dict, fields: dict):
    return out["fields"] if out["op"] == "project" else fields


def _source_schemas(plan: dict, target: dict) -> dict[str, set[tuple]]:
    """Possible schemas reachable from datasets without traversing the target."""
    schemas = {ds["id"]: {tuple(sorted(ds["fields"].items()))} for ds in plan["datasets"]}
    rows = {out["slotId"]: out for out in plan["outputs"] if out is not target
            and "slotId" in out and out["op"] not in SCALAR_OPS}
    # Use snapshots so possible source schemas do not depend on the submitted output order.
    for _ in range(MAX_DEPTH - 1):
        next_schemas = {sid: set(fields) for sid, fields in schemas.items()}
        for sid, out in rows.items():
            sources = [out["from"]] if "from" in out else schemas.keys()
            for source in sources:
                if source == sid or source == target.get("slotId"):
                    continue
                for schema in schemas.get(source, ()):
                    fields = dict(schema)
                    if source_fields_match(out, fields):
                        projected = _result_fields(out, fields)
                        next_schemas.setdefault(sid, set()).add(tuple(sorted((f, fields[f]) for f in projected)))
        if next_schemas == schemas:
            break
        schemas = next_schemas
    return schemas


def _slot_assignment(domains: dict[int, list[str]], blocked: tuple[int, str] | None = None) -> dict[int, str]:
    """Find a maximum matching; excluding a matched edge tests if it is forced."""
    owners: dict[str, int] = {}
    def place(index: int, seen: set[str]) -> bool:
        for sid in domains[index]:
            if sid in seen or blocked == (index, sid):
                continue
            seen.add(sid)
            if sid not in owners or place(owners[sid], seen):
                owners[sid] = index
                return True
        return False

    for index in domains:
        place(index, set())
    return {index: sid for sid, index in owners.items()}


def _infer_slots(plan: dict, slots: dict, required: dict) -> list[dict]:
    used = {out["slotId"] for out in plan["outputs"] if "slotId" in out}
    domains = {}
    for i, out in enumerate(plan["outputs"]):
        if "slotId" in out:
            continue
        kind = "number" if out["op"] in SCALAR_OPS else "rows"
        schemas = _source_schemas(plan, out)
        sources = [out["from"]] if "from" in out else schemas.keys()
        available = [set(_result_fields(out, fields)) for source in sources
                     for schema in schemas.get(source, ()) if source_fields_match(out, fields := dict(schema))]
        domains[i] = sorted(sid for sid, slot in slots.items() if sid not in used
                            and sid != out.get("from")
                            and slot.get("valueType") == kind
                            and any(required.get(sid, set()) <= fields for fields in available))
    assignment = _slot_assignment(domains)
    issues = []
    for i, candidates in domains.items():
        sid = assignment.get(i)
        if (sid is not None and len(assignment) == len(domains)
                and len(_slot_assignment(domains, (i, sid))) < len(domains)):
            plan["outputs"][i]["slotId"] = sid
        else:
            path = f"displayDataPlan.outputs[{i}].slotId"
            issue = plan_issue(path, None, "没有唯一可分配的兼容槽位，请显式指定", (candidates or ["detail"])[0], missing=True)
            if candidates:
                issue.update(code="PLAN_SLOT_AMBIGUOUS", candidates=candidates)
                issue["message"] += "；候选槽位：" + "、".join(candidates)
            issues.append(issue)
    return issues


def _infer_sources(plan: dict, required: dict) -> list[dict]:
    datasets = {ds["id"]: ds for ds in plan["datasets"]}
    outputs = {out["slotId"]: out for out in plan["outputs"]}
    unresolved = [(i, out) for i, out in enumerate(plan["outputs"]) if "from" not in out]
    while unresolved:
        inferred = []
        profiles = {}
        for i, out in unresolved:
            needed = required.get(out["slotId"], set())
            choices = []
            for sid, schemas in sorted(_source_schemas(plan, out).items()):
                valid = [fields for schema in schemas if source_fields_match(out, fields := dict(schema))
                         and needed <= set(_result_fields(out, fields))]
                if valid:
                    source = datasets.get(sid) or outputs[sid]
                    choices.append({"id": sid, "source": source.get("source"), "rowKey": source.get("rowKey"),
                                    "op": source.get("op"), "from": source.get("from"),
                                    "fields": sorted(set().union(*valid))})
            profiles[i] = choices
            if len(choices) == 1:
                inferred.append((out, choices[0]["id"]))
        if not inferred:
            issues = []
            for i, _ in unresolved:
                choices = profiles[i]
                difference = "；".join(f"{p['id']}({p['op'] or p['source'] or 'dataset'}, "
                                       f"from={p['from']}, fields={','.join(p['fields'])})" for p in choices)
                expected = "统计口径无法唯一确定，请显式指定 from" if choices else "没有满足字段和依赖要求的行集来源"
                issue = plan_issue(f"displayDataPlan.outputs[{i}].from", None, expected,
                                   choices[0]["id"] if choices else next(iter(datasets)), missing=True)
                if choices:
                    issue.update(code="PLAN_SOURCE_AMBIGUOUS", candidates=choices)
                    issue["message"] += "；候选差异：" + difference
                issues.append(issue)
            return issues
        for out, sid in inferred:
            out["from"] = sid
        unresolved = [(i, out) for i, out in unresolved if "from" not in out]
    return []


def _normalize_plan(after: dict, problems: list[dict]) -> None:
    if "displayDataPlan" not in after:
        return
    plan = copy.deepcopy(after["displayDataPlan"])
    issues = plan_shape_issues(plan, allow_shorthand=True)
    if not issues:
        issues = plan_dependency_issues(plan, allow_shorthand=True)
    if issues:
        problems.extend(issues)
        return
    plan.setdefault("version", PLAN_VERSION)
    raw_slots = after.get("dataSlots")
    slots = {s["id"]: s for s in (raw_slots if isinstance(raw_slots, list) else [])
             if isinstance(s, dict) and nonblank(s.get("id"))}
    required = _required_display_fields(after)
    issues = (_infer_slots(plan, slots, required) or plan_dependency_issues(plan)
              or _infer_sources(plan, required) or plan_dependency_issues(plan))
    if not issues:
        consumed = {out["from"] for out in plan["outputs"]}
        for i, out in enumerate(plan["outputs"]):
            sid, source = out["slotId"], out["from"]
            path = f"displayDataPlan.outputs[{i}]"
            kind = "number" if out["op"] in SCALAR_OPS else "rows"
            if (sid in slots and slots[sid].get("valueType") != kind) or (sid not in slots and sid not in consumed):
                issues.append(plan_issue(f"{path}.slotId", sid,
                    f"输出需要当前组件的 {kind} 槽，或由其他输出使用的中间行集 id",
                    next((s for s in slots if slots[s].get("valueType") == kind), "detail")))
            schemas = _source_schemas(plan, out).get(source, ())
            if not any(source_fields_match(out, fields := dict(schema))
                       and required.get(sid, set()) <= set(_result_fields(out, fields)) for schema in schemas):
                issues.append(plan_issue(f"{path}.from", source,
                    "来源字段与运算或展示引用不兼容，请核对字段与类型", plan["datasets"][0]["id"]))
    if issues:
        problems.extend(issues)
    else:
        after["displayDataPlan"] = plan


def normalize_model_input(baseline: dict | None,
                          component_after_raw: dict) -> tuple[dict, list[dict]]:
    """规范化模型输入副本；返回 (规范化结果, 结构化问题列表)。

    problems 非空时调用方应拒绝（问题已含准确路径/收到类型/允许值/示例）。
    """
    after = copy.deepcopy(component_after_raw)
    problems: list[dict] = []
    _normalize_slots(baseline, after, problems)
    _normalize_plan(after, problems)
    return after, problems
