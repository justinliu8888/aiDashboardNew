"""填数投影核对（G3.1，02B §5 / 02A §4.1）：带数载荷与声明的逐项对照。

填数前后的稳定路径、列、系列、类别、单位、样式逐项比较：
- 未解析动态标记（{{slots.*}}、[失效槽位:*]）残留 → 具体位置；
- 声明系列在填数后丢失/被换名 → SERIES_DATA_LOST / SERIES_NAME_CHANGED；
- 表格错误扩列、行集与声明不符 → TABLE_COLUMNS_CHANGED / TABLE_ROWS_CHANGED；
- 标量位置（图表标题/文本块/指标项）填了与声明不符的值 → SCALAR_MISMATCH；
- 分类映射按稳定键错位 → CATEGORY_MAPPING_CHANGED；
- 正确输入被填数器破坏 → 标 ``implementationFault``（不让模型反复改正确候选）。

比较只看数据与声明的展示映射，不比较纯视觉参数（02B §3.5）。
"""
from __future__ import annotations

import re
from typing import Any

from app.services.component_contract import (
    CHART_TYPES,
    CHART_TITLE_TOKEN_RE,
    TEXT_TOKEN_RE,
    chart_title_fields,
    slot_references,
    table_text_fields,
    text_blocks,
)

# 未解析动态标记：槽位插值与失效槽位兜底文本。
UNRESOLVED_TOKEN_RE = re.compile(r"\{\{slots\.[^}]+\}\}|\[失效槽位:[^\]]*\]")
CHART_TITLE_UNRESOLVED_RE = re.compile(r"(?<!\\)(?:" + UNRESOLVED_TOKEN_RE.pattern + ")")
# ECharts 原生格式符与用户字面量不在替换范围（保留 {b} {c} {d}、转义字面量）。
NATIVE_FORMAT_RE = re.compile(r"\{[abcd]\}")


class ProjectionIssue(dict):
    """一条投影核对问题；dict 形态便于直接并入 TrialIssue.details。"""

    @classmethod
    def make(cls, *, code: str, path: str, message: str, expected: Any = None,
             actual: Any = None, requirement_id: str | None = None,
             implementation_fault: bool = False) -> "ProjectionIssue":
        out = cls(code=code, path=path, message=message,
                  details={"code": code, "path": path, "message": message,
                           "retryable": not implementation_fault})
        if expected is not None:
            out["details"]["expected"] = expected
        if actual is not None:
            out["details"]["actual"] = actual
        if requirement_id:
            out["details"]["requirementId"] = requirement_id
        if implementation_fault:
            out["details"]["implementationFault"] = True
        return out


def _iter_chart_nodes(component: dict, path: list | None = None) -> list[dict]:
    """组件内全部图表节点（含 custom 嵌套），返回 [{path, node}]。"""
    path = path or []
    out: list[dict] = []
    stack = [(component, path)]
    while stack:
        cur, cur_path = stack.pop()
        if not isinstance(cur, dict):
            continue
        cur_type = cur.get("type")
        if cur_type in CHART_TYPES or cur_type == "graph":
            out.append({"path": cur_path, "node": cur})
        for child in (cur.get("custom") or {}).get("items") or []:
            if isinstance(child, dict):
                stack.append((child, [*cur_path, child.get("id") or ""]))
    return out


def _series_entries(options: Any) -> list[tuple[int, dict]]:
    if not isinstance(options, dict):
        return []
    series = options.get("series") or []
    out = []
    for i, s in enumerate(series):
        if isinstance(s, list):
            for j, sub in enumerate(s):
                if isinstance(sub, dict):
                    out.append((i, sub))
        elif isinstance(s, dict):
            out.append((i, s))
    return out


def _series_key(series: dict, index: int) -> str:
    """稳定系列键：显式 ID > 名称 > 下标（不按下标猜多系列，仅旧写法兜底）。"""
    series_id = series.get("id")
    if isinstance(series_id, str) and series_id.strip():
        return f"id:{series_id}"
    name = series.get("name")
    if isinstance(name, str) and name.strip():
        return f"name:{name}"
    return f"index:{index}"


def chart_series_sources(component: dict) -> list[dict]:
    """Report declared scope, not inferred intent. Legacy chart refs have no series boundary."""
    chart_refs = {tuple(ref.get('path') or []): ref for ref in slot_references(component)
                  if ref.get('slot') == 'chart'}
    facts = []
    for chart in _iter_chart_nodes(component):
        series = _series_entries(chart['node'].get('options'))
        ref = chart_refs.get(tuple(chart['path'])) or {}
        mappings = ref.get('series') or []
        mapped = {id(_mapped_series(series, m)) for m in mappings if isinstance(m, dict)}
        for i, entry in series:
            scope = ('series' if id(entry) in mapped else
                     'chart' if ref and not mappings else 'static')
            facts.append({'path': chart['path'], 'index': i, 'id': entry.get('id'),
                          'name': entry.get('name'), 'scope': scope,
                          'slotId': ref.get('slotId') if scope != 'static' else None})
    return facts


def _row_binding_issues(component: dict, outputs: dict) -> list[ProjectionIssue]:
    issues = []
    # 图表和表格绑定都是显式引用；使用原数组下标以便反馈能直接定位编辑。
    for ref_index, ref in enumerate(component.get("slotReferences") or []):
        if not isinstance(ref, dict) or ref.get("slot") not in ("table", "chart"):
            continue
        slot_id = ref.get("slotId")
        rows = outputs.get(slot_id)
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            continue
        target = _node_at(component, ref.get("path") or []) or {}
        path = _path_str(ref.get("path") or [])
        fields = []
        if target.get("type") == "table" and ref.get("slot") in ("chart", "table"):
            for index, col in enumerate((target.get("table") or {}).get("columns") or []):
                # 色块有独立的透明占位契约，不按普通文字/数值列读取 key。
                if col.get("visible") is False or col.get("format") == "swatch":
                    continue
                fields.extend((f"{path}.table.columns[{index}].{tail}", field)
                              for tail, field in table_text_fields(col))
        elif target.get("type") in ("pie", "donut", "rose") and ref.get("slot") == "chart":
            for i, mapping in enumerate(ref.get("series") or [{}]):
                for role, default in (("nameField", "name"), ("valueField", "value")):
                    prefix = f"series[{i}]." if ref.get("series") else ""
                    fields.append((f"slotReferences[{ref_index}].{prefix}{role}",
                                   mapping.get(role) or ref.get(role) or default))
        if not fields:
            continue
        available = set().union(*(r.keys() for r in rows))
        for location, field in fields:
            if field not in available:
                issues.append(ProjectionIssue.make(code="ROW_FIELD_UNBOUND", path=location,
                    message=f"展示绑定字段 {field!r} 在槽位 {slot_id!r} 的所有行中都不存在；请更正绑定或计划输出字段",
                    expected={"slotId": slot_id, "availableFields": sorted(available)}, actual=field))
    return issues


def verify_materialized(before: dict, filled: dict, *,
                        declared_outputs: dict | None = None,
                        requirements: list[dict] | None = None) -> list[ProjectionIssue]:
    """对照填数前后 + 声明输出，逐项核对带数载荷。

    ``declared_outputs``：displayDataPlan 求值结果 {slotId: value|rows}
    （02B：先算原值再格式化；核对以声明为准）。``requirements``：用于把
    问题挂到 requirementId。
    """
    declared_outputs = declared_outputs or {}
    issues = _row_binding_issues(before, declared_outputs)
    plan_driven = bool(declared_outputs)
    req_index = _req_index(requirements)
    req_of = lambda key: req_index.get(key or "")  # noqa: E731

    # ---- 1) 未解析动态标记（fill 之后文本与标题不应残留槽位插值）----
    for entry in text_blocks(filled):
        content = str((entry["block"] or {}).get("content") or "")
        for match in UNRESOLVED_TOKEN_RE.finditer(content):
            path = f"{_path_str(entry['path'])}.text.blocks.{entry['block'].get('id')}"
            issues.append(ProjectionIssue.make(
                code="UNRESOLVED_MARKER", path=path,
                message="动态标记未解析：填数后仍残留槽位占位",
                expected="已解析为具体值", actual=match.group(0),
                requirement_id=req_of(path)))
    title = filled.get("title")
    if isinstance(title, str) and UNRESOLVED_TOKEN_RE.search(title):
        issues.append(ProjectionIssue.make(
            code="UNRESOLVED_MARKER", path="title",
            message="组件标题残留未解析标记", expected="已解析", actual=title,
            requirement_id=req_of("title")))
    # 图表标题标量位（圆心总数等）：残留标记或静态写死都报具体路径。
    # C（20261225 补修）：判断静态前先看填数前的标题——填数前已含
    # {{slots.x}} 标记、填数后解析为具体值 → 合法派生，不报；兼容 title
    # 数组与 text/subtext 字段；普通无关数字（未绑定声明标量）不报。
    for c in _iter_chart_nodes(filled):
        title_cfg = (c["node"].get("options") or {}).get("title")
        entries = title_cfg if isinstance(title_cfg, list) else [title_cfg]
        for ti, title_entry in enumerate(entries):
            if not isinstance(title_entry, dict):
                continue
            suffix = f"[{ti}]" if isinstance(title_cfg, list) else ""
            for field_name in ("text", "subtext"):
                text = title_entry.get(field_name)
                if not isinstance(text, str) or not text:
                    continue
                path = f"{_path_str(c['path'])}.options.title{suffix}.{field_name}"
                if CHART_TITLE_UNRESOLVED_RE.search(text):
                    # 未解析标记由下方 chart_title_fields 专项核对统一上报
                    # （规范路径 custom.items[i].options.title…，转义字面量
                    # \{{slots.x}} 豁免）；此处只负责跳过静态写死核对，
                    # 不重复上报，避免同一缺陷两条不同路径格式的问题。
                    continue
                bound = [r for r in slot_references(filled)
                         if r.get("slot") == "title"
                         and _path_str(r.get("path") or []) == _path_str(c["path"])]
                if not bound or bound[0].get("slotId") not in declared_outputs:
                    continue  # 未绑定声明标量的普通标题数字不报
                before_node = _node_at(before, c["path"]) or {}
                before_titles = (before_node.get("options") or {}).get("title")
                before_entries = before_titles if isinstance(before_titles, list) else [before_titles]
                before_entry = before_entries[ti] if ti < len(before_entries) else {}
                before_text = str(before_entry.get(field_name) or "") if isinstance(before_entry, dict) else ""
                if "{{slots." in before_text:
                    continue  # 填数前已引用同源槽位、填数后解析 → 合法
                if _has_digit(text):
                    issues.append(ProjectionIssue.make(
                        code="SCALAR_STATIC", path=path,
                        message="图表标题静态写死，未引用同源标量槽位",
                        expected={"derived": declared_outputs[bound[0]["slotId"]],
                                  "fix": '标题写 {{slots.<槽位ID>}} 引用计划输出'},
                        actual=text,
                        requirement_id=req_of(path)))
    filled_titles = {path: entry[field] for path, entry, field in chart_title_fields(filled)}
    unresolved_titles = set()
    for path, content in filled_titles.items():
        if match := CHART_TITLE_UNRESOLVED_RE.search(content):
            unresolved_titles.add(path)
            issues.append(ProjectionIssue.make(
                code="UNRESOLVED_MARKER", path=path,
                message="图表标题残留未解析标记", expected="已解析为具体值",
                actual=match.group(0), requirement_id=req_of(path), implementation_fault=True))

    # ---- 2) 图表系列逐项核对 ----
    before_charts = {( _path_str(c["path"])): c["node"] for c in _iter_chart_nodes(before)}
    after_charts = {( _path_str(c["path"])): c["node"] for c in _iter_chart_nodes(filled)}
    chart_refs: dict[str, list[dict]] = {}
    for ref in slot_references(before):
        if ref.get("slot") == "chart":
            chart_refs.setdefault(_path_str(ref.get("path") or []), []).append(ref)
    for path, before_node in before_charts.items():
        after_node = after_charts.get(path, {})
        refs = chart_refs.get(path, [])
        before_series = _series_entries(before_node.get("options"))
        after_series = _series_entries(after_node.get("options"))
        after_multi: dict[str, list[tuple[int, dict]]] = {}
        for i, s in after_series:
            after_multi.setdefault(_series_key(s, i), []).append((i, s))
        after_by_index = {i: s for i, s in after_series}
        mapped = {id(dest) for ref in refs for mapping in ref.get("series") or []
                  if isinstance(mapping, dict)
                  if (dest := _mapped_series(before_series, mapping)) is not None}
        # 旧版隐式图表绑定没有声明系列边界，不能把未识别系列当成静态系列。
        explicit_only = all(ref.get("series") for ref in refs)
        for idx, b_series in before_series:
            key = _series_key(b_series, idx)
            key_hits = after_multi.get(key) or []
            if len(key_hits) == 1:
                a_series = key_hits[0][1]
            elif key_hits:
                # 同名系列多条（候选新增同名系列）：按下标消歧，避免
                # dict 后写覆盖把 before 系列错配到新增系列上。
                a_series = next((s for i, s in key_hits if i == idx), key_hits[0][1])
            elif key == f"index:{idx}":
                # 填数前无显式 id/name 的旧写法系列按位置对齐：填数器会为旧
                # 系列补 name（槽位标签），稳定键随之从 index:i 变为 name:标签；
                # 不做位置回退会把填数器自己的产物误报成「系列丢失」。
                a_series = after_by_index.get(idx)
            else:
                a_series = None
            series_path = f"{path}.options.series[{idx}]"
            requirement_id = req_of(f"{path}.series.{key}") or req_of(path)
            is_static = explicit_only and id(b_series) not in mapped
            if a_series is None:
                issues.append(ProjectionIssue.make(
                    code="SERIES_DATA_LOST", path=series_path,
                    message="填数后声明的系列丢失",
                    expected={"seriesKey": key}, requirement_id=requirement_id,
                    implementation_fault=is_static))
                continue
            if is_static and all(len(items) == len({id(item) for item in items}) and None not in items
                                 for ref in refs
                                 for items in [[_mapped_series(before_series, m) for m in ref.get('series') or []]]):
                for field in ("data", "links"):
                    expected = {field: b_series[field]} if field in b_series else {}
                    actual = {field: a_series[field]} if field in a_series else {}
                    if actual != expected:
                        issues.append(ProjectionIssue.make(
                            code="SERIES_DATA_LOST", path=f"{series_path}.{field}",
                            message="静态系列的数据被填数器改写",
                            expected=expected, actual=actual, requirement_id=requirement_id,
                            implementation_fault=True))
            b_name, a_name = b_series.get("name"), a_series.get("name")
            if b_name and a_name != b_name:
                issues.append(ProjectionIssue.make(
                    code="SERIES_NAME_CHANGED", path=f"{series_path}.name",
                    message="系列名被填数器改写（名称是展示标识）",
                    expected=b_name, actual=a_name, requirement_id=requirement_id,
                    implementation_fault=is_static))
        issues.extend(_verify_chart_rows(before, path, before_series, after_series, refs,
                                         declared_outputs, after_node, req_of))

    # ---- 3) 表格：列不扩列、行集与声明一致 ----
    for ref in slot_references(filled):
        target = _node_at(filled, ref.get("path") or [])
        if not isinstance(target, dict) or target.get("type") != "table":
            continue
        before_target = _node_at(before, ref.get("path") or []) or {}
        before_cols = ((before_target.get("table") or {}).get("columns")) or []
        after_cols = ((target.get("table") or {}).get("columns")) or []
        before_keys = [c.get("key") for c in before_cols]
        after_keys = [c.get("key") for c in after_cols]
        for i, (old, new) in enumerate(zip(before_cols, after_cols)):
            if old.get('cellParts') != new.get('cellParts'):
                issues.append(ProjectionIssue.make(code='TABLE_COLUMNS_CHANGED',
                    path=f"{_path_str(ref.get('path') or [])}.table.columns[{i}].cellParts",
                    message='填数改变了单元格组合文字定义', expected=old.get('cellParts'),
                    actual=new.get('cellParts'), implementation_fault=True))
        # 计划驱动槽位：列集由声明决定（任何差异都是故障，含末尾追加）；
        # 旧供数保留「仅补缺失 key 新列」的兼容行为（前缀必须保持）。
        plan_slot = ref.get("slotId") in declared_outputs
        columns_changed = (after_keys != before_keys) if (plan_slot and before_keys) \
            else (before_keys and after_keys[:len(before_keys)] != before_keys)
        if columns_changed:
            issues.append(ProjectionIssue.make(
                code="TABLE_COLUMNS_CHANGED",
                path=f"{_path_str(ref.get('path') or [])}.table.columns",
                message="表格列被填数器改写（声明列顺序/集合被破坏）",
                expected=before_keys, actual=after_keys,
                requirement_id=req_of(f"{_path_str(ref.get('path') or [])}.table.columns")
                or req_of(_path_str(ref.get("path") or [])),
                implementation_fault=True))
        slot_id = ref.get("slotId")
        declared = declared_outputs.get(slot_id)
        rows = (target.get("table") or {}).get("rows") or []
        if isinstance(declared, list):
            rows_path = f"{_path_str(ref.get('path') or [])}.table.rows"
            if len(rows) != len(declared):
                issues.append(ProjectionIssue.make(
                    code="TABLE_ROWS_CHANGED",
                    path=rows_path,
                    message="表格行集与声明源行数不符（分页/截断不得改变行集依据）",
                    expected={"count": len(declared)}, actual={"count": len(rows)},
                    requirement_id=req_of(rows_path), implementation_fault=True))
            else:
                mismatch = _first_row_mismatch(declared, rows, rows_path)
                if mismatch is not None:
                    field_path, expected, actual = mismatch
                    issues.append(ProjectionIssue.make(
                        code="TABLE_ROWS_CHANGED", path=field_path,
                        message="表格行字段缺失或与声明源行不一致",
                        expected=expected, actual=actual,
                        requirement_id=req_of(field_path) or req_of(rows_path),
                        implementation_fault=True))

    # ---- 4) 标量位置（文本块/指标项/图表标题）与声明输出一致 ----
    # C（20261225 补修）：静态写死的总数必须反馈——计划驱动的标量槽位
    # 绑定的文本块若不含槽位标记（{{slots.x}}），数值就不是同源派生；
    # 无论数字是否碰巧相等都报 SCALAR_STATIC，附期望（派生值）与实际。
    before_text = {( _path_str(t["path"]), t["block"].get("id")): t["block"].get("content")
                   for t in text_blocks(before)}
    static_slot_ids = {slot_id for slot_id, value in declared_outputs.items()
                       if isinstance(value, (int, float)) and not isinstance(value, bool)}
    for ref in slot_references(filled):
        slot_id = ref.get("slotId")
        if slot_id not in static_slot_ids or not str(ref.get("slot") or "").startswith("text:"):
            continue
        block_id = str(ref["slot"])[5:]
        target = _node_at(filled, ref.get("path") or [])
        if not isinstance(target, dict):
            continue
        block = next((b for b in (target.get("text") or {}).get("blocks") or []
                      if b.get("id") == block_id), None)
        if block is None:
            continue
        content = str(block.get("content") or "")
        # 填数前已带槽位标记、填数后解析为具体值 → 正常派生，不报
        before_content = before_text.get((_path_str(ref.get("path") or []), block_id))
        if isinstance(before_content, str) and "{{slots." in before_content:
            continue
        if "{{slots." not in content:
            issues.append(ProjectionIssue.make(
                code="SCALAR_STATIC",
                path=f"{_path_str(ref.get('path') or [])}.text.blocks.{block_id}",
                message="总数静态写死，未引用同源标量槽位（改数据不会联动）",
                expected={"derived": declared_outputs[slot_id],
                          "fix": f'文本写 {{{{slots.{slot_id}}}}} 引用计划输出'},
                actual=content,
                requirement_id=req_of(f"{_path_str(ref.get('path') or [])}.text.{block_id}")))

    slots = {slot.get("id"): slot for slot in before.get("dataSlots") or []}
    for entry in text_blocks(filled):
        key = (_path_str(entry["path"]), entry["block"].get("id"))
        b_content, a_content = before_text.get(key), entry["block"].get("content")
        if not plan_driven or not isinstance(b_content, str) or (
                isinstance(a_content, str) and UNRESOLVED_TOKEN_RE.search(a_content)):
            continue  # 残留标记已单独报告
        expected_by_slot = _mismatched_slots(b_content, a_content, TEXT_TOKEN_RE, declared_outputs, slots)
        if expected_by_slot:
            path = f"{key[0]}.text.blocks.{key[1]}"
            issues.append(ProjectionIssue.make(
                code="SCALAR_MISMATCH", path=path,
                message="文本标量与对应槽位的声明值不符",
                expected=expected_by_slot, actual=a_content,
                requirement_id=req_of(path) or req_of(f"{key[0]}.text.{key[1]}"),
                implementation_fault=True))
    if plan_driven:
        for path, entry, field in chart_title_fields(before):
            if path in unresolved_titles:
                continue
            actual = filled_titles.get(path)
            expected = _mismatched_slots(entry[field], actual, CHART_TITLE_TOKEN_RE,
                                         declared_outputs, slots, include_strings=True)
            if expected:
                issues.append(ProjectionIssue.make(
                    code="SCALAR_MISMATCH", path=path,
                    message="图表标题与对应槽位的声明值不符", expected=expected,
                    actual=actual, requirement_id=req_of(path), implementation_fault=True))
    return issues


def _mismatched_slots(template: str, actual: Any, token_re: re.Pattern,
                      outputs: dict, slots: dict, *, include_strings: bool = False) -> dict:
    expected = {}
    pattern = []
    end = 0
    # Compare the whole template, so a matching number elsewhere cannot mask a wrong slot.
    for match in token_re.finditer(template):
        slot_id = match.group(1)
        value = outputs.get(slot_id)
        pattern.append(re.escape(template[end:match.start()]))
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            expected[slot_id] = _render_text_number(value, slots.get(slot_id) or {})
        elif include_strings and isinstance(value, str):
            expected[slot_id] = value
        pattern.append(re.escape(expected[slot_id]) if slot_id in expected else r".*?")
        end = match.end()
    pattern.append(re.escape(template[end:]))
    if expected and (not isinstance(actual, str) or not re.fullmatch("".join(pattern), actual, re.DOTALL)):
        return expected
    return {}


def _req_index(requirements: list[dict] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for req in requirements or []:
        target = req.get("target") or {}
        key = str(target.get("path") or "")
        if key:
            out.setdefault(key, str(req.get("id") or ""))
    return out


def _declared_categories(ref: dict, declared_outputs: dict) -> list | None:
    """按引用声明的 nameField 从计划行集合取期望类目序列（稳定键顺序）。"""
    slot_id = ref.get("slotId")
    rows = declared_outputs.get(slot_id)
    name_field = str(ref.get("nameField") or "")
    if not (isinstance(rows, list) and rows and isinstance(rows[0], dict)):
        return None
    if not name_field:
        return None
    return [row.get(name_field) for row in rows if isinstance(row, dict)]


def _verify_chart_rows(component, path, before_series, after_series, refs, outputs, after_node, req_of):
    planned = {o.get('slotId') for o in (component.get('displayDataPlan') or {}).get('outputs', [])}
    issues = []
    claimed = set()
    for ref in refs:
        slot = ref.get('slotId')
        if slot not in planned and slot not in outputs:
            continue
        rows = outputs.get(slot)

        def issue(code, suffix, message, *, expected=None, actual=None, fault=False):
            problem = ProjectionIssue.make(code=code, path=f'{path}.options{suffix}', message=message,
                expected=expected, actual=actual, requirement_id=req_of(path), implementation_fault=fault)
            problem['details']['slotId'] = slot
            issues.append(problem)

        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            issue('SERIES_ROWSET_REQUIRED', '', '声明的图表槽位必须产出行集', expected='rows',
                  actual='missing' if slot not in outputs else type(rows).__name__, fault=True)
            continue
        mappings = ref.get('series') or []
        if not mappings:
            if after_node.get('type') in {'pie', 'donut', 'rose'} and len(before_series) <= 1:
                mappings = [{'index': 0}]
            else:
                cats = _declared_categories(ref, outputs)
                actual = _categories(after_node)
                if cats and _norm_cats(cats) != _norm_cats(actual or []):
                    issue('CATEGORY_MAPPING_CHANGED', '', '分类映射与声明不符', expected=cats, actual=actual)
                continue
        for i, mapping in enumerate(mappings):
            sid = mapping.get('seriesId')
            hits = _series_hits(before_series, mapping)
            if not hits and not ref.get('series') and not before_series:
                hits = _series_hits(after_series, mapping)
            suffix = f'.series[{i}]'
            if not hits:
                issue('SERIES_MAPPING_MISSING', suffix, '未命中声明的系列；请更正 seriesId 或 index', actual=sid)
                continue
            if len(hits) != 1 or hits[0][0] in claimed:
                issue('SERIES_MAPPING_AMBIGUOUS', suffix, '系列重复命中；每个动态系列只允许一个明确映射', actual=sid)
                continue
            index, original = hits[0]
            claimed.add(index)
            stable = original.get('id')
            dest_hits = ([(j, s) for j, s in after_series if s.get('id') == stable] if stable
                         else [(j, s) for j, s in after_series if j == index])
            if len(dest_hits) != 1:
                issue('SERIES_DATA_LOST', suffix, '物化后找不到唯一系列', fault=True)
                continue
            _, dest = dest_hits[0]
            nf = mapping.get('nameField') or ref.get('nameField') or 'name'
            vf = mapping.get('valueField') or ref.get('valueField') or 'value'
            if any(nf not in row or vf not in row for row in rows):
                # Missing-on-all is already diagnosed at the reference boundary.
                if rows and all(any(k in row for row in rows) for k in (nf, vf)):
                    issue('ROW_FIELD_UNBOUND', suffix, '部分源行缺少系列显示字段', expected=[nf, vf])
                continue
            expected = [{'name': row[nf], 'value': row[vf]} for row in rows]
            data = dest.get('data')
            actual = ([{k: d[k] for k in ('name', 'value') if k in d} if isinstance(d, dict) else d
                       for d in data] if isinstance(data, list) else data)
            if actual != expected:
                issue('CATEGORY_MAPPING_CHANGED' if actual and expected else 'SERIES_DATA_LOST',
                      f'.{sid}' if sid else f'.series[{index}]', '系列数据与声明不符（名称、数值、顺序）',
                      expected=expected, actual=actual, fault=True)
    return issues


def verify_rendered_pies(component: dict, filled: dict, render: dict) -> list[ProjectionIssue]:
    """Check the actual ECharts series for planned row bindings, not static rings."""
    planned = {o['slotId'] for o in (component.get('displayDataPlan') or {}).get('outputs', [])}
    issues = []
    for ref in slot_references(component):
        slot_id = ref.get('slotId')
        if ref.get('slot') != 'chart' or slot_id not in planned:
            continue
        path = ref.get('path') or []
        original = _node_at(component, path) or {}
        target = _node_at(filled, path) or {}
        options = target.get('options') or {}
        before = _series_entries(original.get('options'))
        after = _series_entries(options)
        mappings = ref.get('series') or ([{'index': 0}] if len(after) == 1 else [])
        charts = [c for c in render.get('charts') or [] if c.get('path') == path]
        for mapping in mappings:
            hits = _series_hits(before or after, mapping)
            if len(hits) != 1:
                continue  # invalid mappings are rejected by materialization validation
            idx, series = hits[0]
            dest = _mapped_series(after, {'seriesId': series['id']} if series.get('id') else {'index': idx})
            if not dest or (dest.get('type') != 'pie' and target.get('type') not in {'pie', 'donut', 'rose'}):
                continue
            data = dest.get('data') or []
            sid = dest.get('id')
            observed = [s for s in charts[0].get('pieLayouts') or []
                        if (s.get('seriesId') == sid if sid else s.get('seriesIndex') == idx)] if len(charts) == 1 else []
            actual = observed[0].get('items') if len(observed) == 1 else None
            palette = dest.get('color') or options.get('color') or []
            def agrees(point, sample, index):
                value = point.get('value')
                color = (point.get('itemStyle') or {}).get('color') or (dest.get('itemStyle') or {}).get('color')
                if not color and isinstance(palette, list) and palette:
                    color = palette[index % len(palette)]
                return (sample.get('name') == str(point.get('name')) and sample.get('value') == value
                        and (not isinstance(value, (int, float)) or value <= 0 or sample.get('visibleSector') is True)
                        and (not isinstance(color, str) or str(sample.get('color')).lower() == color.lower()))
            if (isinstance(actual, list) and observed[0].get('dataCount') == len(data) == len(actual)
                    and all(agrees(point, sample, i) for i, (point, sample) in enumerate(zip(data, actual)))):
                continue
            issue = ProjectionIssue.make(code='PIE_RUNTIME_MISMATCH', path=f'{_path_str(path)}.options.series[{idx}]',
                message='浏览器圆环与物化系列不一致；请检查实例的数据、颜色和可见扇区',
                expected={'dataCount': len(data), 'positiveCount': sum(isinstance(d.get('value'), (int, float))
                          and d['value'] > 0 for d in data)},
                actual={'matches': len(observed), 'dataCount': len(actual) if isinstance(actual, list) else None,
                        'visibleCount': sum(s.get('visibleSector') is True for s in actual or [])},
                implementation_fault=True)
            issue['details'].update(slotId=slot_id, seriesIndex=idx, seriesId=sid)
            issues.append(issue)
    return issues


def _series_hits(series, mapping):
    sid = mapping.get('seriesId')
    if sid:
        return ([(i, s) for i, s in series if s.get('id') == sid]
                or [(i, s) for i, s in series if s.get('name') == sid])
    index = mapping.get('index')
    return [(i, s) for i, s in series if i == index] if type(index) is int else []


def _mapped_series(series: list[tuple[int, dict]], mapping: dict) -> dict | None:
    hits = _series_hits(series, mapping)
    return hits[0][1] if len(hits) == 1 else None


def _categories(node: dict) -> list | None:
    options = node.get("options") or {}
    for axis in ("xAxis", "yAxis"):
        axis_cfg = options.get(axis)
        if isinstance(axis_cfg, dict) and isinstance(axis_cfg.get("data"), list):
            return axis_cfg["data"]
        if isinstance(axis_cfg, list) and axis_cfg and \
                isinstance(axis_cfg[0], dict) and isinstance(axis_cfg[0].get("data"), list):
            return axis_cfg[0]["data"]
    series = options.get("series") or []
    if series and isinstance(series[0], dict) and \
            isinstance(series[0].get("data"), list) and node.get("type") == "pie":
        return [d.get("name") for d in series[0]["data"] if isinstance(d, dict)]
    return None


def _norm_cats(cats: list) -> list:
    return [json_norm(c) for c in cats]


def json_norm(value: Any) -> Any:
    return value


def _first_row_mismatch(declared: list, rows: list, path: str) -> tuple | None:
    for index, (expected, actual) in enumerate(zip(declared, rows)):
        row_path = f"{path}[{index}]"
        if not isinstance(expected, dict) or not isinstance(actual, dict):
            if expected != actual:
                return row_path, expected, actual
            continue
        for key, value in expected.items():
            field_path = f"{row_path}.{key}"
            if key not in actual:
                return field_path, {key: value}, {}
            cell = actual[key]
            if cell != value and not (
                    isinstance(value, (int, float)) and not isinstance(value, bool) and
                    isinstance(cell, str) and cell in (_render_number(value), str(value))):
                return field_path, {key: value}, {key: cell}
    return None


def _render_number(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return f"{int(value):,}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def _render_text_number(value: int | float, slot: dict) -> str:
    if slot.get("valueType") == "string":
        return str(value)
    if isinstance(value, int) or value.is_integer():
        return _render_number(value)
    precision = slot.get("precision", 1)
    if slot.get("format") == "integer" or not precision:
        return f"{round(value):,}"
    return f"{value:,.{precision}f}"


def _path_str(path: list) -> str:
    if not path:
        return "$"
    return "custom.items." + ".".join(str(p) for p in path)


def _node_at(component: dict, path: list) -> Any:
    cur: Any = component
    for step in path:
        if not isinstance(cur, dict):
            return None
        items = (cur.get("custom") or {}).get("items") or []
        cur = next((c for c in items if c.get("id") == step), None)
    return cur


def _has_digit(text: str) -> bool:
    return any(ch.isdigit() for ch in str(text))
