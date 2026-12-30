"""共享数据计划（G2，02B §2/§3）：displayDataPlan 契约校验与受控运算。

- ``validate_display_data_plan``：纯结构契约（数据集行键、字段类型、输出 DAG、
  运算白名单、上限），畸形对象/标量冒充集合/false/空数组一律逐条定位，
  不做 ``or {}`` 洗白。
- ``evaluate_display_data_plan``：从源行受控计算各输出。先算原值再格式化；
  默认按完整源聚合，只有显式 ``scope="filtered"`` 才按筛选后集合计算。
  分页/隐藏零值/前 N 不影响其他视图。空集、缺字段、零分母分开返回明确状态，
  禁止 NaN/Infinity。
- ``plan_data_identity``：数据身份 = 规范化来源内容 + 字段角色 + 运算 + 生效
  窗口，排除纯视觉参数（02B §3.5）。改样式复用；换一行源值即失效依赖结果。

不得依据任何业务词（设备/状态/圆环…）做特判；示例值只存在于测试夹具。
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from typing import Any

PLAN_VERSION = 1
FIELD_TYPES = {"string", "integer", "number", "boolean"}
DATASET_SOURCES = {"userExample", "componentExample", "binding"}
# 运算白名单（G2.3）：投影/筛选/稳定排序 + 标量聚合。
OUTPUT_OPS = {"project", "filter", "sort", "sum", "count", "countNotNull",
              "avg", "min", "max", "diff", "ratio"}
SCALAR_OPS = {"sum", "count", "countNotNull", "avg", "min", "max", "diff", "ratio"}
# 上限（02B §2：行数/节点/依赖深度/消息引用，超限明确错误不静默截取）。
MAX_ROWS = 200
MAX_OUTPUTS = 32
MAX_DATASETS = 16
MAX_DEPTH = 8
MAX_EXAMPLE_REFS = 16


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value)))


FILTER_PREDICATES = {
    'eq': lambda v, t: v == t, 'ne': lambda v, t: v != t,
    'gt': lambda v, t: _is_num(v) and _is_num(t) and v > t,
    'lt': lambda v, t: _is_num(v) and _is_num(t) and v < t,
    'in': lambda v, t: isinstance(t, list) and v in t,
    'notZero': lambda v, _: _is_num(v) and v != 0,
}


def _filter_problem(where, path):
    if not isinstance(where, dict):
        return path, 'filter 需要结构化 where 条件对象'
    if not isinstance(where.get('field'), str) or not where['field'].strip():
        return path + '.field', '需要非空字段名'
    op = where.get('op', 'eq')
    if not isinstance(op, str) or op not in FILTER_PREDICATES:
        return path + '.op', '合法谓词：' + '/'.join(FILTER_PREDICATES)
    value = where.get('value')
    if op in {'gt', 'lt'} and not _is_num(value):
        return path + '.value', '数值比较需要有穷数值'
    if op == 'in' and not isinstance(value, list):
        return path + '.value', 'in 需要数组'
    if op in {'eq', 'ne'} and ('value' not in where or isinstance(value, (dict, list))):
        return path + '.value', '需要标量或显式 null'
    return None


def plan_issue(path: str, value: Any, expected: str, example: Any, *, missing=False) -> dict:
    actual = 'missing' if missing else 'null' if value is None else type(value).__name__
    return {"code": "PLAN_INVALID", "path": path, "actualType": actual,
            "expected": expected, "example": {path: example},
            "message": f"{path} 收到 {actual}；{expected}。示例：{json.dumps(example, ensure_ascii=False)}"}


def nonblank(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def plan_shape_issues(plan: Any, *, allow_shorthand=False) -> list[dict]:
    """Validate explicit values before either inference or graph traversal."""
    problems: list[dict] = []
    root = "displayDataPlan"
    def check(obj, key, path, valid, expected, example, *, optional=False):
        value = obj.get(key)
        if (key in obj or not optional) and not valid(value):
            problems.append(plan_issue(f"{path}.{key}", value, expected, example, missing=key not in obj))
        return value

    if not isinstance(plan, dict):
        return [plan_issue(root, plan, "必须是计划对象", {"version": PLAN_VERSION,
            "datasets": [{"id": "source", "rowKey": "key", "fields": {"key": "string"}}],
            "outputs": [{"slotId": "total", "op": "count", "from": "source"}]})]
    check(plan, "version", root, lambda v: _is_int(v) and v == PLAN_VERSION,
          f"仅支持 version={PLAN_VERSION}", PLAN_VERSION, optional=allow_shorthand)
    dataset_example = {"id": "source", "rowKey": "key", "fields": {"key": "string"}}
    output_example = {"slotId": "total", "op": "count", "from": "source"}
    def nodes(key, limit, example):
        value = check(plan, key, root, lambda v: isinstance(v, list) and 0 < len(v) <= limit,
                      f"必须是非空数组，数量上限 {limit}", [example])
        if isinstance(value, list) and len(value) <= limit:
            for i, node in enumerate(value):
                path = f"{root}.{key}[{i}]"
                if isinstance(node, dict):
                    yield path, node
                else:
                    problems.append(plan_issue(path, node, "必须是对象", example))

    def enum(choices):
        return lambda v: isinstance(v, str) and v in choices

    for path, ds in nodes("datasets", MAX_DATASETS, dataset_example):
        check(ds, "id", path, nonblank, "需要非空数据集 id", "source")
        check(ds, "source", path, enum(DATASET_SOURCES), "合法来源：" + '/'.join(sorted(DATASET_SOURCES)),
              "userExample", optional=True)
        row_key = check(ds, "rowKey", path, nonblank, "需要非空 rowKey", "key")
        fields = check(ds, "fields", path, lambda v: isinstance(v, dict) and bool(v) and all(map(nonblank, v)),
                       "需要非空字段映射", {"key": "string"})
        if isinstance(fields, dict) and fields:
            for fname in fields:
                if nonblank(fname):
                    check(fields, fname, f"{path}.fields", enum(FIELD_TYPES),
                          "合法字段类型：" + '/'.join(sorted(FIELD_TYPES)), "string")
            if nonblank(row_key) and row_key not in fields:
                problems.append(plan_issue(f"{path}.rowKey", row_key, "rowKey 必须在 fields 中", next(iter(fields))))

    for path, out in nodes("outputs", MAX_OUTPUTS, output_example):
        check(out, "slotId", path, nonblank, "需要非空 slotId", "detail", optional=allow_shorthand)
        check(out, "from", path, nonblank, "需要数据集 id 或行集输出 slotId", "source", optional=allow_shorthand)
        op = check(out, "op", path, enum(OUTPUT_OPS), "缺少或未知运算，合法运算：" + '/'.join(sorted(OUTPUT_OPS)), "count")
        check(out, "scope", path, enum({"all", "filtered"}), "scope 仅支持 all/filtered", "all", optional=True)
        if op == "project" or "fields" in out:
            check(out, "fields", path, lambda v: isinstance(v, list) and bool(v) and all(map(nonblank, v)),
                  "project 需要非空字段名数组", ["key"])
        if op == "filter" or "where" in out:
            where = out.get("where")
            problem = _filter_problem(where, f"{path}.where")
            if problem:
                p, expected = problem
                key = p.rsplit('.', 1)[-1]
                if key == "where":
                    problems.append(plan_issue(p, where, expected, {"field": "amount", "op": "notZero"},
                                               missing="where" not in out))
                else:
                    example = {"field": "amount", "op": "eq", "value": [0] if where.get("op") == "in" else 0}
                    problems.append(plan_issue(p, where.get(key), expected, example[key],
                                               missing=key not in where))
        if op == "sort" or "by" in out:
            check(out, "by", path, nonblank, "sort 需要字段名 by", "key")
        if "order" in out:
            check(out, "order", path, enum({"asc", "desc"}), "order 仅支持 asc/desc", "asc")
        if "field" in out or (isinstance(op, str) and op in SCALAR_OPS - {"count", "diff", "ratio"}):
            check(out, "field", path, nonblank, f"{op} 需要字段名 field", "amount")
        for name in ("fieldA", "fieldB"):
            if op == "diff" or op == "ratio" or name in out:
                check(out, name, path, nonblank, f"{op} 需要数值字段名 {name}", "amount")
    return problems


def source_fields_match(out: dict, fields: dict) -> bool:
    op = out["op"]
    if op == "project":
        return all(f in fields for f in out["fields"])
    if op == "filter":
        where = out["where"]
        field = where["field"]
        return field in fields and (where.get("op") not in {"gt", "lt", "notZero"}
                                    or fields[field] in {"integer", "number"})
    if op == "sort":
        return fields.get(out["by"]) in {"string", "integer", "number"}
    if op == "countNotNull":
        return out["field"] in fields
    if op == "count":
        return True
    names = ("fieldA", "fieldB") if op in {"diff", "ratio"} else ("field",)
    return all(fields.get(out[name]) in {"integer", "number"} for name in names)


def validate_display_data_plan(plan: Any) -> list[tuple[str, str]]:
    """契约校验：返回 (path, message) 问题列表；空列表=合法。"""
    if plan is None:  # existing callers use None for an absent plan
        return []
    return [(p["path"], p["message"]) for p in display_plan_issues(plan)]


def display_plan_issues(plan: Any) -> list[dict]:
    problems = plan_shape_issues(plan)
    return problems or plan_dependency_issues(plan) or _plan_field_issues(plan)


def plan_dependency_issues(plan: dict, *, allow_shorthand=False) -> list[dict]:
    """Validate the explicit part of the graph after its shapes have been checked."""
    problems: list[dict] = []
    datasets, outputs = plan["datasets"], plan["outputs"]
    ds_ids: set[str] = set()
    for i, ds in enumerate(datasets):
        ds_id = ds["id"]
        if ds_id in ds_ids:
            problems.append(plan_issue(f"displayDataPlan.datasets[{i}].id", ds_id,
                                       f"数据集 id 重复：{ds_id}", "other_source"))
        ds_ids.add(ds_id)
    by_id: dict[str, dict] = {}
    for i, out in enumerate(outputs):
        slot_id = out.get("slotId")
        if slot_id is None:
            continue
        if slot_id in by_id:
            problems.append(plan_issue(f"displayDataPlan.outputs[{i}].slotId", slot_id,
                                       f"输出 slotId 重复：{slot_id}", "other_detail"))
        by_id[slot_id] = out
    deps: dict[str, str] = {}
    for i, out in enumerate(outputs):
        path = f"displayDataPlan.outputs[{i}].from"
        slot_id = out.get("slotId")
        src = out.get("from")
        if src is None:
            continue
        if src == slot_id or (src not in ds_ids and src not in by_id
                              and (not allow_shorthand or all("slotId" in o for o in outputs))):
            problems.append(plan_issue(path, src, f"来源 {src!r} 不存在或指向自身", datasets[0]["id"]))
        elif src in by_id and by_id[src]["op"] in SCALAR_OPS:
            problems.append(plan_issue(path, src, f"来源 {src!r} 是标量，须使用行集", datasets[0]["id"]))
        if slot_id is not None:
            deps[slot_id] = src
    depth_exceeded = False
    for node in deps:
        seen = set()
        cursor = node
        while cursor in deps:
            if cursor in seen:
                return problems + [plan_issue("displayDataPlan.outputs", outputs,
                    f"输出依赖存在环：{node}", [{**outputs[0], "from": datasets[0]["id"]}])]
            seen.add(cursor)
            cursor = deps[cursor]
        depth_exceeded |= len(seen) + 1 > MAX_DEPTH
    if depth_exceeded:
        problems.append(plan_issue("displayDataPlan.outputs", outputs, f"输出依赖深度超过上限 {MAX_DEPTH}",
                                   [{**outputs[0], "from": datasets[0]["id"]}]))
    return problems


def _plan_field_issues(plan):
    schemas = {ds['id']: ds['fields'] for ds in plan['datasets']}
    for i, out in _dependency_order(plan['outputs']):
        fields = schemas[out['from']]
        op = out['op']
        if not source_fields_match(out, fields):
            key = {'project': 'fields', 'filter': 'where', 'sort': 'by'}.get(op, 'field')
            if op in {'diff', 'ratio'}:
                key = next(k for k in ('fieldA', 'fieldB') if fields.get(out[k]) not in {'integer', 'number'})
            path = f'displayDataPlan.outputs[{i}].{key}'
            value = out[key]
            example = next(iter(fields))
            if key == 'where':
                path += '.field'
                value = value['field']
            elif key == 'fields':
                example = [example]
            return [plan_issue(path, value, '引用字段缺失或类型不匹配', example)]
        if op not in SCALAR_OPS:
            schemas[out['slotId']] = {key: fields[key] for key in out['fields']} if op == 'project' else fields
    return []


def _field_type(ds: dict, field_name: str) -> str:
    return str((ds.get("fields") or {}).get(field_name) or "string")


def _is_rowset(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(r, dict) for r in value)


def _dependency_order(outputs):
    deps = {out['slotId']: out['from'] for out in outputs}

    def depth(slot_id):
        return 1 + depth(deps[slot_id]) if slot_id in deps else 0

    return sorted(enumerate(outputs), key=lambda item: depth(item[1]['slotId']))


def _require_field(rows: list[dict], field_name: str, path: str,
                   problems: list[tuple[str, str]]) -> None:
    if rows and any(field_name not in row for row in rows):
        problems.append((path, f"字段 {field_name} 在源行中缺失"))


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _check_row_keys(rows: list[dict], ds: dict, ds_id: str,
                    problems: list[tuple[str, str]]) -> None:
    """行键唯一性：显示名与数组下标不能代替行键。"""
    row_key = ds.get("rowKey")
    if not isinstance(row_key, str):
        return
    seen: set[Any] = set()
    for i, row in enumerate(rows):
        key = row.get(row_key)
        if key is None or (isinstance(key, str) and not key.strip()):
            problems.append((f"sources.{ds_id}[{i}]",
                             f"行键 {row_key} 缺失或为空，无法唯一标识该行"))
            continue
        marker = json.dumps(key, ensure_ascii=False, sort_keys=True)
        if marker in seen:
            problems.append((f"sources.{ds_id}[{i}]",
                             f"行键 {row_key}={key!r} 重复，无法唯一匹配（重名先澄清）"))
        seen.add(marker)
    if len(rows) > MAX_ROWS:
        problems.append((f"sources.{ds_id}",
                         f"源行数 {len(rows)} 超过上限 {MAX_ROWS}"))


def evaluate_display_data_plan(plan: dict, sources: dict[str, list[dict]],
                               *, filtered_rows: dict[str, list[dict]] | None = None
                               ) -> tuple[dict[str, Any], list[tuple[str, str]], dict[str, str]]:
    """按依赖顺序计算 outputs。返回 (values, problems, completeness)。

    - ``values``：slotId → 行集合（project/filter/sort）或标量（聚合运算）。
    - ``problems``：(path, message)。
    - ``completeness``：slotId → full|empty|partial（空集与截断明确标注，
      不完整数据不得冒称全量合计）。
    """
    problems: list[tuple[str, str]] = []
    values: dict[str, Any] = {}
    completeness: dict[str, str] = {}
    contract_errors = validate_display_data_plan(plan) if plan is not None else [('displayDataPlan', '缺少计划对象')]
    if contract_errors:
        return values, contract_errors, completeness
    if not isinstance(sources, dict):
        return values, [('sources', '源数据必须是数据集到行对象数组的映射')], completeness
    filtered_rows = filtered_rows or {}
    ds_by_id = {ds['id']: ds for ds in plan['datasets']}
    output_ids = {out['slotId'] for out in plan['outputs']}
    for index, out in _dependency_order(plan['outputs']):
        slot_id, op, src = out['slotId'], out['op'], out['from']
        path = f"outputs.{slot_id}"
        upstream = src in output_ids
        rows = (values if upstream else sources).get(src)
        if not _is_rowset(rows):
            if upstream:
                problems.append((f'displayDataPlan.outputs[{index}].from', f'上游 {src!r} 未产出有效行集'))
            else:
                kind = 'missing' if src not in sources else 'null' if rows is None else type(rows).__name__
                problems.append((f'sources.{src}', f'源数据必须是行对象数组，实际 {kind}'))
            continue
        problem_count = len(problems)
        if not upstream and ds_by_id[src].get('source') == 'userExample':
            _check_row_keys(rows, ds_by_id[src], src, problems)
            if len(problems) != problem_count:
                continue
        state = 'full'
        if out.get('scope') == 'filtered':
            work = filtered_rows.get(slot_id)
            if not _is_rowset(work):
                problems.append((path, 'scope=filtered 需要提供筛选后行集'))
                continue
            if len(work) != len(rows):
                state = 'partial'
        else:
            work = list(rows)
        # 源空集与缺字段分开处理。
        if not work:
            completeness[slot_id] = "empty"
            if op in SCALAR_OPS:
                if op == "sum":
                    values[slot_id] = 0
                elif op == "count":
                    values[slot_id] = 0
                elif op == "countNotNull":
                    values[slot_id] = 0
                else:
                    problems.append((path, "源为空集，聚合无定义（按空态处理，不得报全量）"))
                    values[slot_id] = None
            else:
                values[slot_id] = []
            continue
        if op == "project":
            fields = [f for f in (out.get("fields") or []) if isinstance(f, str)]
            for f in fields:
                _require_field(work, f, path, problems)
            values[slot_id] = [
                {k: row.get(k) for k in fields if k in row} for row in work]
        elif op == "filter":
            where = out.get('where')
            problem = _filter_problem(where, f'{path}.where')
            if problem:
                problems.append(problem)
                continue
            field_name = where.get("field")
            _require_field(work, str(field_name), path, problems)
            predicate = FILTER_PREDICATES[where.get('op', 'eq')]
            values[slot_id] = [r for r in work if predicate(r.get(field_name), where.get('value'))]
        elif op == "sort":
            by = out.get("by")
            _require_field(work, str(by), path, problems)
            desc = out.get("order") == "desc"
            def sort_key(row: dict) -> tuple:
                v = row.get(by)
                if isinstance(v, bool) or not isinstance(v, (int, float, str)):
                    return (1, 0, "")
                if isinstance(v, str):
                    return (0, 0, v)
                return (0, float(v), "")
            values[slot_id] = sorted(work, key=sort_key, reverse=desc)
        elif op == "count":
            values[slot_id] = len(work)
        elif op == "countNotNull":
            fname = out.get("field")
            _require_field(work, str(fname), path, problems)
            values[slot_id] = sum(1 for r in work if r.get(fname) is not None)
        elif op in {"sum", "avg", "min", "max"}:
            fname = out.get("field")
            _require_field(work, str(fname), path, problems)
            nums = [_num(r.get(fname)) for r in work]
            nums = [n for n in nums if n is not None]
            if len(nums) < len(work):
                state = "partial"
            if not nums:
                problems.append((path, f"字段 {fname} 无有效数值"))
                values[slot_id] = None
                continue
            if op == "sum":
                values[slot_id] = round(sum(nums), 10)
            elif op == "avg":
                values[slot_id] = round(sum(nums) / len(nums), 10)
            elif op == "min":
                values[slot_id] = min(nums)
            else:
                values[slot_id] = max(nums)
        elif op in {"diff", "ratio"}:
            fa, fb = out.get("fieldA"), out.get("fieldB")
            _require_field(work, str(fa), path, problems)
            _require_field(work, str(fb), path, problems)
            if len(work) != 1:
                problems.append((path, f"{op} 需要恰好一行源（实际 {len(work)} 行）"))
                values[slot_id] = None
                continue
            a, b = _num(work[0].get(fa)), _num(work[0].get(fb))
            if a is None or b is None:
                problems.append((path, f"{op} 的字段值必须是有穷数值"))
                values[slot_id] = None
                continue
            if op == "diff":
                values[slot_id] = round(a - b, 10)
            else:
                if b == 0:
                    problems.append((path, "比例分母为零（按空态处理，不产生 Infinity）"))
                    values[slot_id] = None
                    completeness[slot_id] = "zeroDenominator"
                    continue  # Diagnostic-only; unified supply rejects plans with problems.
                else:
                    values[slot_id] = round(a / b, 10)
        value = values.get(slot_id)
        if len(problems) != problem_count:
            values.pop(slot_id, None)
        elif not (_is_num(value) if op in SCALAR_OPS else _is_rowset(value)):
            values.pop(slot_id, None)
            problems.append((path, f'运算 {op} 未产出有效输出'))
        else:
            completeness[slot_id] = 'empty' if value == [] else state
    return values, problems, completeness


def plan_data_identity(plan: dict | None, sources: dict[str, list[dict]], *,
                       window: Any = None, binding_signature: Any = None) -> str:
    """数据身份：规范化来源内容 + 字段角色 + 运算 + 生效窗口。

    排除纯视觉参数（计划本身不含样式；窗口/绑定签名进入身份——
    02B §3.5：改样式复用，换源样例或窗口即失效）。
    """
    from app.services.trial_service import canonical_sha256  # 局部导入避免环
    # 只纳入计划声明的数据集（无关数据集内容变化不得改变本计划身份——
    # 02B §3.5：仅使依赖它的结果失效）。
    declared_ids = {ds.get("id") for ds in (plan or {}).get("datasets") or []
                    if isinstance(ds, dict)}
    material = {
        "planVersion": (plan or {}).get("version"),
        "datasets": [(ds.get("id"), ds.get("source"), ds.get("rowKey"),
                      ds.get("fields")) for ds in (plan or {}).get("datasets") or []
                     if isinstance(ds, dict)],
        "outputs": canonical_sha256((plan or {}).get("outputs") or []),
        "sources": canonical_sha256({k: v for k, v in (sources or {}).items()
                                     if k in declared_ids}),
        "window": window,
        "bindingSignature": binding_signature,
    }
    return "dpid-" + hashlib.sha256(json.dumps(
        material, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:24]


def normalize_example_rows(rows: Any, ds: dict, *, path: str
                           ) -> tuple[list[dict], list[tuple[str, str]]]:
    """按字段契约规范化样例行：类型纠正 + 保真（用户给的精度/顺序/零值保留）。"""
    problems: list[tuple[str, str]] = []
    if rows is None:
        return [], problems
    if not isinstance(rows, list):
        problems.append((path, "样例行必须是数组"))
        return [], problems
    fields = ds.get("fields") or {}
    out: list[dict] = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            problems.append((f"{path}[{i}]", "样例行必须是对象"))
            continue
        fixed: dict[str, Any] = {}
        for key, value in row.items():
            ftype = fields.get(key)
            if ftype == "integer":
                if _is_num(value) and float(value).is_integer():
                    fixed[key] = int(value)
                else:
                    problems.append((f"{path}[{i}].{key}",
                                     f"字段 {key} 声明为 integer，实际值 {value!r} 无法无损转换"))
                    fixed[key] = value
            elif ftype == "number":
                if _is_num(value):
                    fixed[key] = value
                else:
                    problems.append((f"{path}[{i}].{key}",
                                     f"字段 {key} 声明为 number，实际值 {value!r} 非有穷数值"))
                    fixed[key] = value
            elif ftype == "boolean":
                fixed[key] = bool(value) if isinstance(value, bool) else value
            else:
                fixed[key] = value
        out.append(fixed)
    return out, problems
