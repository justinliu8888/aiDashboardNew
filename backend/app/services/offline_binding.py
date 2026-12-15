"""离线绑定结果生成器（关卡 C：已绑定槽位的"离线结果"后端等价实现）。

与前端 ``frontend/data-binding-samples.js`` 的 ``bindingRows`` 使用同一套
固定输入输出夹具：相同的目录 ID、对象、固定时间参照（2026-12-07 00:00+08:00）
与聚合口径，产出确定性行。后端试做/渲染/发布运行消费本模块的结果，
保证「已有绑定的槽位由绑定取得的离线结果」而非模拟数据。

演示边界：这是离线演示样例数据源（02–04 §2.3 / 概要 P0–P1 阶段），
不是真实取数；真实目录/查询适配属于 B1 后续阶段。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

#: 与前端 bindingPeriodRange 相同的固定参照：2026-12-07 00:00:00+08:00
_BINDING_REF_END_MS = int(datetime(2026, 12, 7, 0, 0, 0,
                                   tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)

BINDING_OBJECTS = [
    {"id": "demo-chiller-a", "name": "冷水机组 A"},
    {"id": "demo-chiller-b", "name": "冷水机组 B"},
    {"id": "demo-pump-a", "name": "循环水泵 A"},
]
BINDING_POINTS = [
    {"code": "temperature", "name": "运行温度", "unit": "℃"},
    {"code": "pressure", "name": "供液压力", "unit": "MPa"},
    {"code": "power", "name": "运行功率", "unit": "kW"},
    {"code": "state", "name": "运行状态", "unit": ""},
]
PERIOD_DAYS = {"yesterday": 1, "last7days": 7, "last30days": 30}


def _binding_time(ms: int) -> str:
    shifted = ms + 8 * 3600000
    return datetime.fromtimestamp(shifted / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def binding_period_range(query: dict) -> tuple[int, int]:
    """与前端 bindingPeriodRange 同口径：固定参照窗（毫秒，左闭右开）。"""
    end = _BINDING_REF_END_MS
    if query.get("period") == "custom":
        # 复审第六轮：custom 窗口尊重用户填写的 start 与 end（东八区）。
        parse = lambda v: (  # noqa: E731
            int(datetime.strptime(v, "%Y-%m-%dT%H:%M")
                .replace(tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)
            if isinstance(v, str) and len(v) in (16, 19) else None)
        start = parse(query.get("start"))
        end = parse(query.get("end")) or end
        return (start or end), end
    days = PERIOD_DAYS.get(query.get("period"), 1)
    return end - days * 86400000, end


def validate_binding_input(query: dict) -> str:
    """后端侧输入契约（与前端 validateBindingInput 同规则的关键子集）。"""
    if not isinstance(query, dict):
        return "查询参数必须是对象"
    objects = query.get("objects")
    if not isinstance(objects, list) or not objects or any(
            o not in {o["id"] for o in BINDING_OBJECTS} for o in objects):
        return "至少选择一个示例对象"
    limit = query.get("limit")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        return "预览行数必须为 1–100 的整数"
    if query.get("period") not in {"yesterday", "last7days", "last30days", "custom"}:
        return "时间范围无效"
    if query.get("scenario") not in {"normal", "empty", "error"}:
        return "查询参数无效"
    if query.get("aggregation") not in {"avg", "max", "min", "first", "last", "diff", "times"}:
        return "查询参数无效"
    start, end = binding_period_range(query)
    if start >= end:
        return "开始时间必须早于结束时间"
    return ""


def binding_rows(query: dict, catalog_id: str = "numeric-aggr") -> dict:
    """确定性离线结果：与前端 bindingRows 同夹具（行数/键/数值口径一致）。"""
    q = query or {}
    objects = BINDING_OBJECTS if q.get("objects") == ["*"] else [
        o for o in BINDING_OBJECTS if o["id"] in (q.get("objects") or [])]
    objects = objects or BINDING_OBJECTS[:1]
    point = next((p for p in BINDING_POINTS if p["code"] == q.get("point")), BINDING_POINTS[0])
    start, end = binding_period_range(q)
    stamp = _binding_time(start)
    base = [{"objectId": o["id"], "objectName": o["name"],
             "status": "在线" if i % 2 == 0 else "离线"} for i, o in enumerate(objects)]

    def _emit(rows: list[dict], total: int | None = None) -> dict:
        limited = rows[: int(q.get("limit") or 20)]
        out = {"schema": list(limited[0].keys()) if limited else [],
               "rows": limited, "total": total if total is not None else len(rows)}
        if q.get("scenario") == "empty":
            out["rows"] = []
            out["status"] = "empty"
        if q.get("scenario") == "error":
            out["rows"] = []
            out["status"] = "error"
            out["error"] = "注入的离线查询失败（演示）"
        return out

    if catalog_id == "project":
        return _emit([{"id": "demo-project-1", "name": "华南示例项目"},
                      {"id": "demo-project-2", "name": "华东示例项目"}])
    if catalog_id == "object":
        return _emit([{**r, "id": r["objectId"], "name": r["objectName"],
                       "code": f"DEV-{i + 1}", "group": 1, "projId": "demo-project-1"}
                      for i, r in enumerate(base)])
    if catalog_id == "point":
        return _emit([{**r, "code": p["code"], "name": p["name"], "unit": p["unit"],
                       "dataType": "E" if p["code"] == "state" else "D"}
                      for r in base for p in BINDING_POINTS])
    if catalog_id in {"realtime", "history", "numeric-aggr", "state-window"}:
        step = {"1d": 86400000, "10m": 600000}.get(q.get("interval"), 3600000)
        buckets = 1 if catalog_id == "realtime" else min(
            48, max(1, -(-(end - start) // step)))
        rows = []
        for i, r in enumerate(base):
            for j in range(buckets):
                samples = [round((1.2 if point["code"] == "pressure" else
                                  40 if point["code"] == "power" else 20)
                                 + i * 2 + j * .6 + k * .3, 2) for k in range(4)]
                avg = round(sum(samples) / len(samples), 3)
                values = {"avg": avg, "max": max(samples), "min": min(samples),
                          "first": samples[0], "last": samples[3],
                          "diff": round(max(samples) - min(samples), 2),
                          "times": len(samples)}
                state_value = j % 2
                value = (state_value if catalog_id == "state-window" or point["code"] == "state"
                         else round((values.get(q.get("aggregation")) if catalog_id == "numeric-aggr"
                                     else avg) if q.get("aggregation") != "times" else values["times"], 2))
                row = {**r, "time": _binding_time(start + j * step), "name": point["name"],
                       "code": point["code"], "value": value,
                       "unit": "次" if q.get("aggregation") == "times" else point["unit"]}
                if catalog_id == "numeric-aggr":
                    row.update({"v": avg, "xMax": values["max"], "n": values["min"],
                                "f": values["first"], "l": values["last"], "d": values["diff"],
                                "t": 4})
                if catalog_id == "state-window":
                    row.update({"v": state_value,
                                "dr": min(step, end - start - j * step), "t": 1})
                rows.append(row)
        return _emit(rows)
    if catalog_id == "object-status":
        return _emit(base)
    if catalog_id in {"active-alarm", "alarm-history"}:
        return _emit([{**r, "title": "水泵通信异常" if i else "机组温度偏高",
                       "rank": "一般" if i else "重要",
                       "status": q.get("status") or "发生", "occTime": stamp,
                       "deTime": _binding_time(start + 3600000) if catalog_id == "alarm-history" else None,
                       "durTime": 3600000 if catalog_id == "alarm-history" else 0}
                      for i, r in enumerate(base)])
    if catalog_id == "control-log":
        return _emit([{**r, "time": stamp, "result": i == 0, "during": 120 + i * 80,
                       "response": "执行成功" if i == 0 else "设备未响应"}
                      for i, r in enumerate(base)])
    return _emit([], 0)


def binding_inputs_of(component: dict) -> dict:
    """抽取组件的绑定输入（dataBindings.inputs）与目标（targets）。"""
    bindings = component.get("dataBindings") or {}
    if not isinstance(bindings, dict):
        return {"inputs": {}, "targets": []}
    inputs = {i.get("id"): i for i in bindings.get("inputs") or []
              if isinstance(i, dict) and i.get("id")}
    targets = [t for t in bindings.get("targets") or [] if isinstance(t, dict)]
    return {"inputs": inputs, "targets": targets}


def slot_binding_source(component: dict, slot_id: str) -> dict | None:
    """槽位的绑定输入（query+catalogId）；无绑定时返回 None。"""
    info = binding_inputs_of(component)
    target = next((t for t in info["targets"] if t.get("slotId") == slot_id), None)
    if target is None:
        return None
    input_row = info["inputs"].get(target.get("inputId"))
    if not isinstance(input_row, dict) or not isinstance(input_row.get("query"), dict):
        return None
    return {"input": input_row, "catalogId": input_row.get("catalogId", "numeric-aggr"),
            "target": target, "inputId": target.get("inputId")}


def reduce_rows(rows: list[dict], field: str, reducer: str) -> Any:
    """绑定归约（复审第九轮）：与前端 ``bindingReduce`` 同口径。

    - ``count``：行数（不要求字段为数值）；
    - ``first``/``last``：取该字段原值（文本/数值均可，支持"文本非首行归约"）；
    - ``sum``/``avg``/``max``/``min``：仅数值行参与，无数值行返回 None；
    - ``diff``/``times``：查询聚合兼容口径（max-min / 数值样本数）。
    """
    if not rows:
        return None
    if reducer == "count":
        return len(rows)
    if reducer in {"first", "last"}:
        row = rows[-1] if reducer == "last" else rows[0]
        return row.get(field)
    numeric = [r.get(field) for r in rows if isinstance(r.get(field), (int, float))]
    if reducer == "times":
        return len(numeric)
    if not numeric:
        return None
    if reducer == "sum":
        return round(sum(numeric), 3)
    if reducer == "avg":
        return round(sum(numeric) / len(numeric), 2)
    if reducer == "max":
        return max(numeric)
    if reducer == "min":
        return min(numeric)
    if reducer == "diff":
        return round(max(numeric) - min(numeric), 2)
    return None


def offline_result_for_slot(component: dict, slot: dict) -> dict:
    """已绑定槽位的离线结果（关卡 C：来源=bound；空/失败带状态标记）。

    返回与 ``simulated_data.generate_slot_data`` 同形状的结果载荷，供
    物化/渲染/发布运行统一消费。
    """
    slot_id = slot.get("id") or "?"
    source = slot_binding_source(component, slot_id)
    if source is None:
        return {"slotId": slot_id, "source": "unbound"}
    query = dict(source["input"].get("query") or {})
    invalid = validate_binding_input(query)
    if invalid:
        return {"slotId": slot_id, "source": "bound", "status": "error",
                "error": f"绑定查询参数无效：{invalid}",
                "rows": [], "value": None,
                "window": {"period": query.get("period") or "unknown"}, "simulated": False}
    catalog_id = source["catalogId"]
    out = binding_rows(query, catalog_id)
    rows = out.get("rows") or []
    status = out.get("status") or ("ok" if rows else "empty")
    window = {"period": query.get("period"), "catalogId": catalog_id,
              "objects": query.get("objects"),
              "start": rows[0].get("time") if rows else None,
              "end": rows[-1].get("time") if rows else None,
              "aggregation": query.get("aggregation")}
    value: Any
    target = source.get("target") or {}
    mapping = target.get("mapping") or {}
    if slot.get("valueType") == "rows":
        value = rows
    elif slot.get("valueType") == "string":
        # 文本（复审第九轮）：按 mapping.template 逐占位符以 mapping.reducer 归约
        # （与前端 applyBindingView 的 text 分支同口径，支持 last/sum/count 等，
        # 不再固定取首行）；归约结果为 None 时显示 "--"。
        template = mapping.get("template") or "{{value}}"
        reducer = mapping.get("reducer") or query.get("aggregation") or "first"
        if not rows:
            value = "--"
        else:
            import re as _re
            value = _re.sub(
                r"\{\{\s*([^{}]+?)\s*\}\}",
                lambda m: str(rv if (rv := reduce_rows(rows, m.group(1), reducer))
                              is not None else "--"),
                template)
    else:
        # 复审第八轮：指标/文本归约**遵循 mapping.reducer 和 mapping.value**（与前端
        # bindingReduce 同口径），而非直接用查询的 aggregation——保证试渲染、弹窗、
        # 画布三方一致。复审第九轮补齐 sum/count。
        field = mapping.get("value") or "value"
        reducer = mapping.get("reducer") or query.get("aggregation") or "avg"
        value = reduce_rows(rows, field, reducer)
    result = {"slotId": slot_id, "shape": slot.get("shape"),
              "valueType": slot.get("valueType"), "rows": rows, "value": value,
              "unit": slot.get("unit") or "", "window": window,
              "source": "bound", "status": status,
              "inputId": source.get("inputId"),
              "catalogId": catalog_id,
              "querySignature": canonical_query_signature(query, catalog_id),
              "simulated": False}
    if status == "error":
        result["error"] = out.get("error") or "离线查询失败"
    return result


def canonical_query_signature(query: dict, catalog_id: str) -> str:
    """查询签名（A2/B1 口径的最小子集）：目录+规范化查询的哈希材料。"""
    import hashlib
    import json

    material = json.dumps({"catalogId": catalog_id, "query": query},
                          ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]
