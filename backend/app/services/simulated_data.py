"""首版程序自动模拟供数（02–04 §2.3；A2 按数据角色生成）。

链路：槽位结构描述 → 程序造数 → 按稳定槽位 ID 填充展示。种子不含
定义版本：数据身份 = 槽位签名 + 绝对时间窗 + 规范参数 + 生成器版本，
纯样式或兼容图型变化复用同一份数据，不随设计版本重新造数。

A2 契约要点：
- 每种数据角色有自己的行键与形状（scatter 数值 X/Y、heatmap 双维度、
  sankey 节点连线、radar 指标向量、table/line 时间序列）。可表达但未
  适配的角色返回 :class:`SlotParamError`（带槽位路径），不换图型判成功。
- 参数按形状专属契约校验（枚举/数值/有限/数组长度），非法给出带路径错误。
- 七天/三十天用分桶均匀覆盖整个声明窗口并记录有效粒度（不再只造开头片段）。
- 显式绝对窗口（含时区、左闭右开）优先于相对语义；跨午夜续修沿用已固定窗口。
- 文本模拟总结从同一份槽位结果的确定性汇总得出，标明来源槽位、统计方法
  与固定窗口；无依据时给出缺失说明。
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from typing import Any

from app.services import clock
from app.services.component_contract import (
    CHART_TITLE_TOKEN_RE,
    TEXT_TOKEN_RE,
    chart_title_fields,
    component_at_path,
    table_text_fields,
    slot_references,
)

GENERATOR_VERSION = "sim-v2"

PERIOD_DAYS = {"yesterday": 1, "last7days": 7, "last30days": 30}

#: 时间/分类序列的最大输出点数；超出时按桶均匀覆盖整个窗口。
MAX_POINTS = 48

#: 形状专属参数契约（A2.3）：键=参数名，值=类型说明。
_SLOT_PARAM_CONTRACTS: dict[str, dict[str, str]] = {
    "line": {"base": "number", "amplitude": "number",
             "granularity": "enum:hour|day|auto"},
    "table": {"base": "number", "amplitude": "number",
              "granularity": "enum:hour|day|auto"},
    "metric": {"base": "number"},
    "pie": {"categories": "string_array", "values": "number_array"},
    "scatter": {"pointCount": "int:3..200", "xMin": "number", "xMax": "number",
                "yMin": "number", "yMax": "number"},
    "heatmap": {"xCount": "int:1..50", "yCount": "int:1..50"},
    "sankey": {"nodeCount": "int:2..30"},
    "radar": {"indicators": "string_array", "maxValue": "number"},
    "text": {},
}


class SlotParamError(ValueError):
    """供数参数契约错误：带槽位与字段路径，可被 ReAct 当作可纠正 Observation。"""

    def __init__(self, slot_id: str, field: str, message: str) -> None:
        super().__init__(f"槽位 {slot_id}.{field} 参数无效：{message}")
        self.slot_id = slot_id
        self.field = field


def validate_supply_plan(supply: Any, component: dict) -> list[tuple[str, str]]:
    """模型输入的 supply 计划结构校验（20261222 任务书 §2）。

    省略（``None``/``{}``）合法；提供时必须为对象：
    - ``period``：缺省或字符串；``window``：缺省或对象（``{start,end}``）；
    - ``paramsBySlot``：缺省或「槽位 ID → 参数对象」映射。逐槽值必须是对象——
      显式 ``null``/整数/字符串/数组/``false`` 一律非法（旧实现会抛未捕获
      ``TypeError``/``AttributeError``，或因 ``0 or {}``/``None or {}`` 静默
      使用默认数值）；基准值 0 的合法写法是 ``{"base":0}``。
    - 逐槽参数对象再经既有形状契约（``_validate_slot_params``）校验。
    - 引用了组件不存在的槽位 ID 也拒绝：静默忽略会让模型误以为参数已生效。

    只用于**模型本轮输入**；服务端继承的 ``conditions``/历史签名读取保持既有
    宽松语义，不受影响。返回 ``[(字段路径, 消息)]``，空列表=合法。
    """
    if supply is None:
        return []
    if not isinstance(supply, dict):
        return [("supply",
                 f"supply 必须是对象（可整体省略），实际 {type(supply).__name__}；"
                 f'示例 {{"paramsBySlot":{{"槽位ID":{{"base":120}}}}}}')]
    errors: list[tuple[str, str]] = []
    period = supply.get("period")
    if period is not None and not isinstance(period, str):
        errors.append(("supply.period",
                       f"period 必须是字符串（如 yesterday），实际 {type(period).__name__}"))
    window = supply.get("window")
    if window is not None and not isinstance(window, dict):
        errors.append(("supply.window",
                       f"window 必须是对象（{{\"start\",\"end\"}} 含时区 ISO），实际 {type(window).__name__}"))
    params_by_slot = supply.get("paramsBySlot")
    if params_by_slot is not None and not isinstance(params_by_slot, dict):
        errors.append(("supply.paramsBySlot",
                       f"paramsBySlot 必须是「槽位ID→参数对象」映射，实际 {type(params_by_slot).__name__}；"
                       f'示例 {{"paramsBySlot":{{"power":{{"base":120}}}}}}'))
        return errors
    slots = {s.get("id"): s for s in component.get("dataSlots") or [] if s.get("id")}
    for slot_id, params in (params_by_slot or {}).items():
        path = f"supply.paramsBySlot.{slot_id}"
        if not isinstance(slot_id, str) or not slot_id.strip():
            errors.append(("supply.paramsBySlot",
                           f"槽位 ID 必须是非空字符串，实际 {slot_id!r}"))
            continue
        if not isinstance(params, dict):
            errors.append((path,
                           f"槽位参数必须是对象，实际 {type(params).__name__}；"
                           f'生成基准写法示例 {{"{slot_id}":{{"base":120}}}}（base 是生成基准，'
                           f'不是最终读数）；基准 0 的合法写法是 {{"{slot_id}":{{"base":0}}}}；'
                           f"省略整个槽位键即可用默认参数"))
            continue
        if slot_id not in slots:
            errors.append((path,
                           f"paramsBySlot 引用了组件不存在的槽位 {slot_id}"
                           f"（现有槽位：{sorted(slots)[:8] or '无'}）"))
            continue
        for key in params:
            if not isinstance(key, str) or not key.strip():
                errors.append((path, f"参数名必须是非空字符串，实际 {key!r}"))
        try:
            _validate_slot_params(slots[slot_id], params)
        except SlotParamError as exc:
            errors.append((path, str(exc)))
    return errors


# ---------------------------------------------------------------------------
# 时间窗
# ---------------------------------------------------------------------------

def resolve_window(period: str, anchor: Any, window: dict | None = None) -> dict:
    """把"昨日/最近7天"等语义落实到固定时钟对应的时间窗。

    ``window``：显式绝对窗口 {start,end}（含时区 ISO，左闭右开）优先。
    """
    if window:
        start = clock.parse_iso(str(window.get("start") or ""))
        end = clock.parse_iso(str(window.get("end") or ""))
        if start is None or end is None or not start.tzinfo or not end.tzinfo:
            raise SlotParamError("supply.window", "start/end",
                                 "必须是带时区的 ISO 时间（如 2026-12-01T00:00:00+08:00）")
        if end <= start:
            raise SlotParamError("supply.window", "end", "必须晚于 start")
        return {"period": "absolute", "start": clock.iso(start), "end": clock.iso(end)}
    anchor = anchor or clock.now()
    if period not in PERIOD_DAYS:
        known = "、".join(sorted(PERIOD_DAYS))
        raise SlotParamError("supply.period", period, f"不支持的时间窗（可用：{known}）")
    days = PERIOD_DAYS[period]
    from datetime import timedelta

    end = anchor.replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - timedelta(days=days)
    # 身份材料只有 period 与固定起止：同一天内重复解析"昨日"得到同一窗口。
    return {"period": period, "start": clock.iso(start), "end": clock.iso(end)}


# ---------------------------------------------------------------------------
# 参数契约
# ---------------------------------------------------------------------------

def _validate_slot_params(slot: dict, params: dict) -> None:
    """形状专属参数契约（枚举/数值/有限/数组长度），非法抛 SlotParamError。"""
    slot_id = slot.get("id") or "?"
    shape = slot.get("shape")
    contract = _SLOT_PARAM_CONTRACTS.get(shape)
    if contract is None:
        return
    for key, value in (params or {}).items():
        rule = contract.get(key)
        if rule is None:
            raise SlotParamError(slot_id, key, f"形状 {shape} 不接受参数 {key}")
        if rule == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value):
                raise SlotParamError(slot_id, key, "必须是有限数值")
        elif rule.startswith("enum:"):
            if str(value) not in rule[5:].split("|"):
                raise SlotParamError(slot_id, key, f"取值 {value} 不在 {rule[5:]}")
        elif rule.startswith("int:"):
            low_high = rule[4:].split("..")
            if isinstance(value, bool) or not isinstance(value, int) \
                    or not (int(low_high[0]) <= value <= int(low_high[1])):
                raise SlotParamError(slot_id, key, f"必须是整数且在 {rule[4:]} 内")
        elif rule == "string_array":
            if not isinstance(value, list) or not value \
                    or not all(isinstance(v, str) and v.strip() for v in value):
                raise SlotParamError(slot_id, key, "必须是非空字符串数组")


def _slot_signature(slot: dict, window: dict, params: dict) -> dict:
    """槽位签名：数据身份的组成材料（**不含**报表/定义版本）。

    角色与语义资料（shape/valueType/unit/semanticKey/summary 口径）参与
    身份：同槽位换角色即换数据；纯展示改动不改变签名。
    """
    return {
        "slotId": slot.get("id"),
        "shape": slot.get("shape"),
        "valueType": slot.get("valueType"),
        "unit": slot.get("unit"),
        "semanticKey": slot.get("semanticKey"),
        "summaryOf": slot.get("summaryOf"),
        "summaryMethod": slot.get("summaryMethod"),
        "windowStart": window["start"],
        "windowEnd": window["end"],
        "params": params,
        "generatorVersion": GENERATOR_VERSION,
    }


def _signature_digest(signature: dict) -> str:
    return hashlib.sha256(
        json.dumps(signature, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _noise(seed_hex: str, index: int) -> float:
    """确定性伪随机：对 (种子, 序号) 做多次哈希，映射到 [-1, 1]。"""
    digest = hashlib.sha256(f"{seed_hex}:{index}".encode("utf-8")).hexdigest()
    value = int(digest[:12], 16) / float(16 ** 12)
    return value * 2 - 1


# ---------------------------------------------------------------------------
# 生成：按数据角色
# ---------------------------------------------------------------------------

def _series_rows(signature: dict, slot: dict) -> tuple[list[dict], dict]:
    """时间/分类序列（line 与 table 同形状同键）：分桶均匀覆盖整个窗口。

    种子按「集合」计算（角色 + 窗口 + 规范参数 + 生成器版本），不含槽位
    ID：同一集合同时供折线与表格时逐项相同（A2 表格行）。
    """
    shape = signature.get("shape")
    digest = _signature_digest({
        # line 与 table 是同一时间序列集合的两种展示角色：集合身份归一
        "collection": "series" if shape in {"line", "table"} else shape,
        "generatorVersion": signature.get("generatorVersion"),
        "params": signature.get("params"), "unit": signature.get("unit"),
        "windowStart": signature.get("windowStart"), "windowEnd": signature.get("windowEnd"),
    })
    start = clock.parse_iso(signature["windowStart"])
    end = clock.parse_iso(signature["windowEnd"])
    params = signature.get("params") or {}
    unit = slot.get("unit") or ""
    total_hours = max(1, int((end - start).total_seconds() // 3600))
    granularity = str(params.get("granularity") or "auto")
    if granularity == "hour":
        bucket_hours = 1
    elif granularity == "day":
        bucket_hours = 24
    else:
        bucket_hours = max(1, math.ceil(total_hours / MAX_POINTS))
    points = math.ceil(total_hours / bucket_hours)
    base_value = float(params.get("base", 20))
    amplitude = float(params.get("amplitude", 6))
    rows = []
    from datetime import timedelta as _td

    for i in range(points):
        bucket_start = start + _td(hours=i * bucket_hours)
        # 桶中点相位：波形按窗口均匀展开
        phase = ((i + 0.5) * bucket_hours) / max(1.0, total_hours / 3.0)
        stamp = bucket_start.strftime("%m-%d %H:00")
        value = round(base_value + math.sin(phase) * amplitude * 0.6
                      + _noise(digest, i) * amplitude * 0.4, 1)
        rows.append({"time": stamp, "value": value, "unit": unit})
    coverage = {
        "granularity": "hour" if bucket_hours == 1 else f"{bucket_hours}h-bucket",
        "bucketHours": bucket_hours,
        "points": points,
        "windowStart": signature["windowStart"],
        "windowEnd": signature["windowEnd"],
        "truncated": False,
    }
    return rows, coverage


def generate_slot_data(signature: dict, slot: dict,
                       component: dict | None = None) -> dict:
    """按签名确定性生成一个槽位的模拟数据（按数据角色分派）。"""
    shape = slot.get("shape")
    params = signature.get("params") or {}
    _validate_slot_params(slot, params)
    unit = slot.get("unit") or ""
    window = {"start": signature["windowStart"], "end": signature["windowEnd"]}
    digest = _signature_digest(signature)

    if shape in {"line", "table"}:
        rows, coverage = _series_rows(signature, slot)
        return {"slotId": slot["id"], "shape": shape, "valueType": "rows",
                "rows": rows, "unit": unit, "window": window, "simulated": True,
                "windowCoverage": coverage}
    if shape == "metric":
        base = float(params.get("base", 42))
        value = round(base + _noise(digest, 1) * base * 0.2, slot.get("precision", 1))
        return {"slotId": slot["id"], "shape": shape, "valueType": "number",
                "value": value, "unit": unit, "window": window, "simulated": True}
    if shape == "text":
        # 无 summaryOf 的普通文本槽位：确定性短句。
        return {"slotId": slot["id"], "shape": shape, "valueType": "string",
                "value": f"（模拟）{slot.get('label', '指标')}参考值 {round(_noise(digest, 2) * 10, 1)}",
                "unit": "", "window": window, "simulated": True}
    if shape == "pie":
        names = params.get("categories") or ["冷机", "水泵", "风机", "照明"]
        weights = [abs(_noise(digest, i)) + 0.2 for i in range(len(names))]
        total = sum(weights)
        rows = [{"name": name, "value": round(w / total * 100, 1)} for name, w in zip(names, weights)]
        return {"slotId": slot["id"], "shape": shape, "valueType": "rows",
                "rows": rows, "unit": unit, "window": window, "simulated": True}
    if shape == "scatter":
        point_count = int(params.get("pointCount", 24))
        x_min = float(params.get("xMin", 0))
        x_max = float(params.get("xMax", 100))
        y_min = float(params.get("yMin", 0))
        y_max = float(params.get("yMax", 100))
        rows = []
        for i in range(point_count):
            x = round(x_min + (x_max - x_min) * (i + 0.5) / point_count
                      + _noise(digest, i) * (x_max - x_min) * 0.02, 2)
            y = round(y_min + (y_max - y_min) * abs(_noise(digest, i * 7 + 1))
                      + _noise(digest, i * 13 + 2) * (y_max - y_min) * 0.05, 2)
            rows.append({"x": x, "y": y})
        return {"slotId": slot["id"], "shape": shape, "valueType": "rows",
                "rows": rows, "unit": unit, "window": window, "simulated": True,
                "axes": {"x": "number", "y": "number"}}
    if shape == "heatmap":
        x_count = int(params.get("xCount", 7))
        y_count = int(params.get("yCount", 4))
        rows = []
        for yi in range(y_count):
            for xi in range(x_count):
                rows.append({"x": f"X{xi + 1}", "y": f"Y{yi + 1}",
                             "value": round(abs(_noise(digest, yi * x_count + xi)) * 100, 1)})
        return {"slotId": slot["id"], "shape": shape, "valueType": "rows",
                "rows": rows, "unit": unit, "window": window, "simulated": True,
                "axes": {"xCount": x_count, "yCount": y_count}}
    if shape == "sankey":
        node_count = int(params.get("nodeCount", 6))
        names = (params.get("nodes") or [f"节点{i + 1}" for i in range(node_count)])[:node_count]
        if len(names) < node_count:
            names = names + [f"节点{i + 1}" for i in range(len(names), node_count)]
        links = []
        for i in range(node_count - 1):
            links.append({"source": names[i], "target": names[i + 1],
                          "value": round(abs(_noise(digest, i)) * 90 + 10, 1)})
        if node_count >= 4:
            # 分支边：末端两级汇聚
            links.append({"source": names[0], "target": names[2],
                          "value": round(abs(_noise(digest, 101)) * 40 + 5, 1)})
            links.append({"source": names[-2], "target": names[-1],
                          "value": round(abs(_noise(digest, 202)) * 30 + 5, 1)})
        return {"slotId": slot["id"], "shape": shape, "valueType": "rows",
                "rows": links, "nodes": [{"name": n} for n in names],
                "unit": unit, "window": window, "simulated": True}
    if shape == "radar":
        component_indicators = []
        if component is not None:
            component_indicators = [i.get("name") for i in
                                    ((component.get("options") or {}).get("radar") or {}
                                     ).get("indicator") or [] if isinstance(i, dict) and i.get("name")]
        names = component_indicators or params.get("indicators") or ["维度一", "维度二", "维度三", "维度四"]
        max_value = float(params.get("maxValue", 100))
        rows = [{"name": name, "value": round(abs(_noise(digest, i)) * max_value * 0.7
                                              + max_value * 0.25, 1)}
                for i, name in enumerate(names)]
        return {"slotId": slot["id"], "shape": shape, "valueType": "rows",
                "rows": rows, "unit": unit, "window": window, "simulated": True}

    # 可表达但尚未适配供数形状的角色：明确报错，不换成时间序列冒充。
    raise SlotParamError(slot.get("id") or "?", "shape",
                         f"数据角色 {shape} 尚未支持模拟供数，请改用已支持角色或人工数据")


def _summary_payload(slot: dict, source: dict | None, window: dict) -> dict:
    """window 传完整 resolved；载荷窗口与来源槽位保持两键形状一致。"""

    """文本模拟总结：从同一份槽位结果的确定性汇总得出（A2 表格末行）。"""
    source_slot_id = slot.get("summaryOf")
    method = str(slot.get("summaryMethod") or "avg")
    label = slot.get("label") or source_slot_id or "指标"
    if not source_slot_id or source is None:
        value = "（模拟）暂无可用的来源槽位，无法生成总结"
        stats = None
    else:
        rows = source.get("rows") or []
        if rows and all(isinstance(r.get("value"), (int, float)) for r in rows):
            values = [r["value"] for r in rows]
            if method == "max":
                number = max(values)
                method_name = "最高"
            elif method == "min":
                number = min(values)
                method_name = "最低"
            else:
                number = round(sum(values) / len(values), slot.get("precision", 1))
                method_name = "平均"
            unit = source.get("unit") or slot.get("unit") or ""
            value = f"（模拟）{label}{method_name} {number}{unit}".rstrip()
            stats = {"method": method_name, "value": number,
                     "sampleCount": len(values), "sourceSlotId": source_slot_id}
        else:
            value = "（模拟）来源槽位不含可汇总的数值序列"
            stats = None
    return {"slotId": slot["id"], "shape": "text", "valueType": "string",
            "value": value, "unit": "",
            "window": {"start": window["start"], "end": window["end"]},
            "simulated": True,
            "sourceSlotId": source_slot_id, "summaryMethod": method,
            "stats": stats}


def build_supply(
    component: dict,
    *,
    period: str,
    params_by_slot: dict[str, dict] | None = None,
    anchor: Any = None,
    window: dict | None = None,
) -> dict:
    """为组件的全部槽位生成模拟供数上下文与结果。

    返回 ``{"window", "signatures", "results", "dataIdentity", "generatorVersion"}``。
    ``dataIdentity`` 是结果内容的哈希：样式变化不改变它。
    ``window``：显式绝对窗口（含时区）优先于 ``period`` 相对语义。
    """
    resolved = resolve_window(period, anchor, window)
    params_by_slot = params_by_slot or {}
    slots = component.get("dataSlots") or []
    signatures: list[dict] = []
    results: dict[str, dict] = {}
    summary_slots: list[dict] = []
    for slot in slots:
        slot_id = slot.get("id")
        if not slot_id:
            continue
        if slot.get("shape") == "text" and slot.get("summaryOf"):
            summary_slots.append(slot)
            continue
        signature = _slot_signature(slot, resolved, params_by_slot.get(slot_id, {}))
        signatures.append(signature)
        results[slot_id] = generate_slot_data(signature, slot, component)
    # 汇总槽位二阶段生成：从同一份已生成结果做确定性汇总（R10）。
    for slot in summary_slots:
        slot_id = slot.get("id")
        source = results.get(slot.get("summaryOf"))
        signature = _slot_signature(slot, resolved, params_by_slot.get(slot_id, {}))
        signatures.append(signature)
        results[slot_id] = _summary_payload(slot, source, resolved)
    identity_material = json.dumps(
        {"signatures": signatures, "results": results}, ensure_ascii=False, sort_keys=True
    )
    return {
        "window": resolved,
        "signatures": signatures,
        "results": results,
        "dataIdentity": hashlib.sha256(identity_material.encode("utf-8")).hexdigest(),
        "generatorVersion": GENERATOR_VERSION,
    }


def signatures_for(component: dict, *, period: str, params_by_slot: dict | None = None,
                   anchor: Any = None, window: dict | None = None) -> tuple[list[dict], dict]:
    """只算签名（不含结果）：用于判断能否复用既有供数。"""
    resolved = resolve_window(period, anchor, window)
    params_by_slot = params_by_slot or {}
    signatures = [
        _slot_signature(slot, resolved, params_by_slot.get(slot.get("id"), {}))
        for slot in component.get("dataSlots") or [] if slot.get("id")
    ]
    return signatures, resolved


# ---------------------------------------------------------------------------
# 物化：把模拟结果按稳定槽位 ID 填进组件副本（A3：只改数据位置）
# ---------------------------------------------------------------------------

def apply_supply_to_component(component: dict, results: dict[str, dict]) -> dict:
    """把模拟结果按稳定槽位 ID 填进组件副本（预览与画布共用）。

    同一槽位的多处引用使用同一份结果；同一文本块中多个槽位标记按各自
    槽位 ID 逐个替换（10 / 20 保持区分）。图表只更新数据位置：保留原
    ``options`` 的轴标题、图例、颜色、系列样式等，仅更新类目与系列数据。
    """
    filled = copy.deepcopy(component)
    slots = {s["id"]: s for s in filled.get("dataSlots") or []}

    def format_number(value: Any, slot: dict) -> str:
        if value is None:
            return "--"
        precision = slot.get("precision", 1)
        if slot.get("format") == "integer":
            return f"{round(value):,}"
        return f"{round(float(value), precision):,.{precision}f}" if precision else f"{round(float(value)):,}"

    def display_value(slot: dict, payload: dict) -> Any:
        if payload is None:
            return None
        if slot.get("valueType") == "number":
            return payload.get("value")
        if slot.get("valueType") == "string":
            return payload.get("value")
        return payload.get("rows") or []

    def _format_slot_value(slot: dict, payload: dict | None) -> str:
        if payload is None or payload.get("value") is None:
            return "--"
        value = payload.get("value")
        if slot.get("valueType") == "string":
            return str(value)
        # A3/R5：文本插值里整数值显示整数（10 而不是 10.0）；小数按槽位精度。
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return str(value)
        if numeric.is_integer():
            return f"{int(numeric):,}"
        return format_number(numeric, slot)

    for ref in slot_references(filled):
        slot = slots.get(ref.get("slotId"))
        if slot is None:
            continue
        payload = results.get(slot["id"])
        target = component_at_path(filled, ref.get("path") or [])
        if target is None:
            continue
        if ref.get("slot", "").startswith("text:"):
            # A3/R5：块内多个槽位标记逐个按各自槽位 ID 取值（10 / 20 保持区分）；
            # 同一槽位重复标记取同一份值；无结果的槽位显示缺失说明。
            block_id = ref["slot"][5:]
            block = next((b for b in (target.get("text") or {}).get("blocks") or [] if b.get("id") == block_id), None)
            if block is not None:
                block["content"] = TEXT_TOKEN_RE.sub(
                    lambda match: _format_slot_value(
                        slots.get(match.group(1)) or slot, results.get(match.group(1))),
                    block.get("content") or "")
                block["simulatedValue"] = True
        elif ref.get("slot") == "title":
            # C2（20261225 补修）：图表标题标量位——解析 {{slots.x}} 标记为
            # 同源派生值（如圆心总数），保留其余 title 配置（居中等）。
            options = target.setdefault("options", {})
            if isinstance(options, dict):
                title_cfg = options.setdefault("title", {})
                if isinstance(title_cfg, dict):
                    text = str(title_cfg.get("text") or "")
                    if "{{slots." in text:
                        title_cfg["text"] = TEXT_TOKEN_RE.sub(
                            lambda match: _format_slot_value(
                                slots.get(match.group(1)) or slot, results.get(match.group(1))),
                            text)
                        title_cfg["simulatedValue"] = True
        elif ref.get("slot", "").startswith("metric:"):
            # §3.3/A3：指标项填充——只写 value，保留标签/单位/样式。
            item_id = ref["slot"][7:]
            items = (target.get("metrics") or {}).get("items") or []
            item = next((it for it in items if it.get("id") == item_id), None)
            if item is not None:
                item["value"] = payload.get("value") if payload else None
        elif ref.get("slot") == "table" or (ref.get("slot") == "chart" and target.get("type") == "table"):
            # §3.3/A3：表格保留已有列定义与标题，仅补缺失 key 的新列，再填行。
            # G2/G3（20261224）：计划驱动的槽位按声明列集展示——不扩列、不截断
            # （02B：分页限量只影响可见行，不改变行集依据；错误扩列是历史故障形态）。
            if slot.get("valueType") == "rows" and payload:
                rows = payload.get("rows") or []
                table_cfg = target.setdefault("table", {})
                existing = table_cfg.get("columns") or []
                if payload.get("source") == "displayPlan":
                    table_cfg["rows"] = copy.deepcopy(rows)
                else:
                    keys = [k for k in (list(rows[0].keys()) if rows else []) if k != "unit"]
                    columns = list(existing)
                    known = {c.get("key") for c in columns}
                    known.update(field for c in columns if 'cellParts' in c
                                 for _, field in table_text_fields(c))
                    for key in keys:
                        if key in known:
                            continue
                        columns.append({"id": key, "key": key,
                                        "title": {"time": "时间", "value": "数值", "unit": "单位",
                                                  "name": "名称"}.get(key, key),
                                        "format": "number" if isinstance(rows[0].get(key), (int, float)) else "text"})
                    table_cfg["columns"] = columns
                    table_cfg["rows"] = copy.deepcopy(rows[:20])
        elif ref.get("slot") == "chart":
            if target.get("type") == "gauge":
                # A2：仪表盘填入原有 gauge 系列的值，保留量程与样式。
                series = (target.get("options") or {}).get("series") or []
                if series:
                    first = series[0] or {}
                    data = first.get("data") or [{}]
                    if isinstance(data, list) and data:
                        data[0] = {**(data[0] if isinstance(data[0], dict) else {}),
                                   "value": payload.get("value") if payload else None}
                        first["data"] = data
                elif payload is not None:
                    target.setdefault("options", {})["series"] = [
                        {"type": "gauge", "data": [{"name": target.get("title") or slot.get("label") or "",
                                                    "value": payload.get("value")}]}]
                continue
            if slot.get("valueType") != "rows" or not payload:
                continue
            rows = payload.get("rows") or []
            # G3（20261224）：引用级字段映射与稳定系列映射——
            # ``nameField/valueField`` 声明行集合到系列的取值字段；
            # ``series`` 数组按稳定系列 ID 逐个填充（同心/多系列共享同一源），
            # 未声明的系列保留原数据（静态系列不动）。这修复「多系列图被通用
            # 重建成单系列、额外系列被 None 对齐成空环/空线」一类填数缺陷。
            name_field = str(ref.get("nameField") or "name")
            value_field = str(ref.get("valueField") or "value")
            ref_series = ref.get("series")
            options_cfg = target.get("options")
            existing_series = options_cfg.get("series") \
                if isinstance(options_cfg, dict) else None
            if isinstance(ref_series, list) and ref_series and \
                    isinstance(existing_series, list) and existing_series:
                def _find_series(entry: dict) -> dict | None:
                    sid = str(entry.get("seriesId") or "")
                    for cand in existing_series:
                        if isinstance(cand, dict) and sid and \
                                (cand.get("id") == sid or cand.get("name") == sid):
                            return cand
                    idx = entry.get("index")
                    if isinstance(idx, int) and 0 <= idx < len(existing_series) and \
                            isinstance(existing_series[idx], dict):
                        return existing_series[idx]
                    return None

                mapped_any = False
                for entry in ref_series:
                    if not isinstance(entry, dict):
                        continue
                    dest = _find_series(entry)
                    if dest is None:
                        continue
                    nf = str(entry.get("nameField") or name_field)
                    vf = str(entry.get("valueField") or value_field)
                    dest["data"] = [{"name": row.get(nf), "value": row.get(vf)}
                                    for row in rows]
                    mapped_any = True
                if mapped_any:
                    # G3：受控悬停模板（ECharts 原生格式符——类别/数值/占比），
                    # 同心系列共享同一 tooltip 声明；不执行模型脚本。
                    options_out = target.setdefault("options", {})
                    if isinstance(options_out, dict):
                        options_out.setdefault("tooltip", {
                            "show": True, "trigger": "item",
                            "formatter": "{b}: {c} ({d}%)"})
                    continue  # 已按声明映射填充，不落回通用重建
            new_options = _chart_options_for(target.get("type"), rows,
                                             slot, target,
                                             name_field=name_field,
                                             value_field=value_field)
            existing_options = target.get("options")
            if target.get("type") == "sankey" and payload is not None:
                # 桑基：节点来自同一供数载荷，连线为 rows；保留配色布局。
                new_options = _chart_options_for("sankey", rows, slot, target)
                series0 = (new_options.get("series") or [{}])[0]
                series0["data"] = copy.deepcopy(payload.get("nodes") or _sankey_nodes(rows))
                series0["links"] = copy.deepcopy(rows)
                existing_options = target.get("options")
                if isinstance(existing_options, dict) and "title" in existing_options:
                    new_options["title"] = existing_options["title"]
                if (isinstance(existing_options, dict)
                        and isinstance(existing_options.get("series"), list)
                        and existing_options["series"]):
                    src = existing_options["series"][0] or {}
                    style_keys = {k: v for k, v in src.items()
                                  if k not in {"data", "links", "type"}}
                    series0.update(style_keys)
                target["options"] = new_options
                continue
            if (isinstance(existing_options, dict)
                    and isinstance(existing_options.get("series"), list)
                    and existing_options["series"]):
                merged = copy.deepcopy(new_options)
                existing_series = existing_options["series"]
                merged_series = merged.get("series") or []
                category_count = len((merged.get("xAxis") or {}).get("data")
                                     or (merged.get("yAxis") or {}).get("data") or [])
                for i, series in enumerate(merged_series):
                    src = existing_series[i] if i < len(existing_series) else existing_series[0]
                    # 系列名/样式按原系列保留（系列名是展示标识，A3）；
                    # 仅数据与图型来自供数候选。
                    style_keys = {k: v for k, v in src.items()
                                  if k not in {"data", "type"}}
                    merged_series[i] = {**series, **style_keys}
                # A3：多系列按稳定系列键/顺序对齐——供数只填它声明的系列。
                # 20261227 修正：其余原系列整条保留（含候选声明的静态数据）。
                # 此前把未绑定系列的数据对齐成 None——填数器破坏了候选的
                # 正确输入，投影核对按 implementation_fault 拒绝（CAP.C31：
                # 加第二条静态数据系列必须原样保留）。
                for src_extra in existing_series[len(merged_series):]:
                    merged_series.append(copy.deepcopy(src_extra))
                # A3：原 options 的字段级保留——轴标题/图例/提示/颜色/网格等
                # 以原配置为准，仅类目数据由供数更新。
                for key in ("xAxis", "yAxis"):
                    original = existing_options.get(key)
                    if isinstance(original, dict) and isinstance(merged.get(key), dict):
                        categories = merged[key].get("data")
                        merged[key] = {**copy.deepcopy(original), **merged[key]}
                        if categories is not None:
                            merged[key]["data"] = categories
                    elif isinstance(original, list) and isinstance(merged.get(key), dict):
                        first_original = original[0] if original else None
                        if isinstance(first_original, dict):
                            categories = merged[key].get("data")
                            merged[key] = {**copy.deepcopy(first_original), **merged[key]}
                            if categories is not None:
                                merged[key]["data"] = categories
                for key in ("legend", "tooltip", "title", "grid", "color",
                            "textStyle", "visualMap", "aria"):
                    if key in existing_options:
                        merged[key] = copy.deepcopy(existing_options[key])
                target["options"] = merged
            else:
                if isinstance(existing_options, dict) and "title" in existing_options:
                    new_options["title"] = existing_options["title"]
                target["options"] = new_options
    def _replace(match: Any) -> str:
        slot = slots.get(match.group(1))
        if slot is None:
            return f"[失效槽位:{match.group(1)}]"
        return _format_slot_value(slot, results.get(match.group(1)))

    for _, entry, field in chart_title_fields(filled):
        entry[field] = CHART_TITLE_TOKEN_RE.sub(_replace, entry[field])

    # 兜底：文本槽位标记（未显式登记引用的）也按各自槽位逐个替换。
    for item in text_blocks_of(filled):
        content = item["block"].get("content") or ""
        if "{{slots." not in content:
            continue

        item["block"]["content"] = TEXT_TOKEN_RE.sub(_replace, content)
    return filled


def text_blocks_of(component: dict, path: list[str] | None = None) -> list[dict]:
    from app.services.component_contract import text_blocks

    return text_blocks(component, path)


_AXIS_TITLE_KEYS = ("name", "nameTextStyle", "nameGap", "nameLocation")


def _chart_options_for(component_type: str, rows: list[dict], slot: dict,
                       target: dict | None = None,
                       *, name_field: str = "name",
                       value_field: str = "value") -> dict:
    """生成图表 options（渲染端直接可用的必要子集；A2 各数据角色分别构造）。

    G3（20261224）：饼/环类目名与取值按引用声明的 nameField/valueField；
    未声明时保持旧 name/value 约定。"""
    colors = ["#5b8cff", "#44d59a", "#ffc46b", "#f47e9b", "#8ac9fa"]
    base = {
        "animation": False, "backgroundColor": "transparent", "color": colors,
        "textStyle": {"color": "#b8c8ef", "fontSize": 10}, "tooltip": {"show": False},
        "aria": {"enabled": True},
    }
    axis = {"axisLine": {"lineStyle": {"color": "#354d8b"}}, "axisTick": {"show": False},
            "axisLabel": {"color": "#b8c8ef", "fontSize": 9, "hideOverlap": True},
            "splitLine": {"lineStyle": {"color": "#2a417a"}}}
    series_label = slot.get("label") or (target or {}).get("title") or ""

    if component_type in {"pie", "donut", "rose"}:
        radius = {"donut": ["43%", "78%"], "rose": ["16%", "80%"]}.get(component_type, ["0%", "78%"])
        categories = [str(row.get(name_field, "")) for row in rows]
        values = [row.get(value_field) for row in rows]
        return {**base, "series": [{"type": "pie", "radius": radius, "label": {"show": False},
                                    "data": [{"name": c, "value": v} for c, v in zip(categories, values)]}]}

    if component_type == "scatter":
        # R3/A2：数值 X/Y 散点——坐标轴为数值轴，实际系列 scatter。
        return {**base, "grid": {"left": 34, "right": 12, "top": 15, "bottom": 26},
                "xAxis": {**axis, "type": "value", "splitNumber": 3},
                "yAxis": {**axis, "type": "value", "splitNumber": 3},
                "series": [{"type": "scatter", "name": series_label,
                            "data": [{"value": [r.get("x"), r.get("y")]} for r in rows],
                            "itemStyle": {"opacity": 0.85}}]}

    if component_type == "heatmap":
        xs = sorted({str(r.get("x")) for r in rows})
        ys = sorted({str(r.get("y")) for r in rows})
        return {**base, "grid": {"left": 34, "right": 12, "top": 15, "bottom": 26},
                "xAxis": {**axis, "type": "category", "data": xs, "splitArea": {"show": False}},
                "yAxis": {**axis, "type": "category", "data": ys},
                "visualMap": {"show": False, "min": 0, "max": 100,
                              "inRange": {"color": ["#203574", "#3c70d9", "#44d59a", "#ffc46b"]}},
                "series": [{"type": "heatmap", "name": series_label,
                            "data": [[str(r.get("x")), str(r.get("y")), r.get("value")] for r in rows],
                            "label": {"show": False}}]}

    if component_type == "sankey":
        payload_nodes = None
        return {**base, "series": [{"type": "sankey", "left": 8, "right": 8, "top": 10,
                                    "bottom": 10, "nodeWidth": 10, "nodeGap": 12,
                                    "draggable": False, "emphasis": {"disabled": True},
                                    "label": {"color": "#b8c8ef", "fontSize": 9, "position": "inside"},
                                    "lineStyle": {"color": "source", "opacity": 0.35, "curveness": 0.5},
                                    "data": (payload_nodes or _sankey_nodes(rows)),
                                    "links": rows}]}

    if component_type == "radar":
        # A2：维度与值向量按 radar.indicator 顺序填入；量程样式保留原配置。
        indicators = ((target or {}).get("options") or {}).get("radar", {}).get("indicator") or []
        if not indicators:
            indicators = [{"name": r.get("name"), "max": 100} for r in rows]
        return {**base,
                "radar": {"center": ["50%", "53%"], "radius": "58%",
                          "axisName": {"color": "#b8c8ef", "fontSize": 9}, "nameGap": 5,
                          "indicator": indicators,
                          "splitNumber": 3, "splitLine": {"lineStyle": {"color": "#354d8b"}},
                          "splitArea": {"areaStyle": {"color": ["#182957", "#1b3064"]}},
                          "axisLine": {"lineStyle": {"color": "#354d8b"}}},
                "series": [{"type": "radar", "symbolSize": 4, "lineStyle": {"width": 2},
                            "areaStyle": {"opacity": 0.3},
                            "data": [{"name": series_label or "运行评分",
                                      "value": [r.get("value") for r in rows]}]}]}

    # 时间 / 分类序列（line/bar 家族与 table 行集同键）
    categories = [str(row.get("time", row.get("name", ""))) for row in rows]
    values = [row.get("value") for row in rows]
    grid = {"left": 30, "right": 12, "top": 15, "bottom": 26}
    if component_type == "bar-horizontal":
        return {**base, "grid": grid,
                "xAxis": {**axis, "type": "value", "splitNumber": 3},
                "yAxis": {**axis, "type": "category", "data": categories},
                "series": [{"type": "bar", "name": series_label, "data": values,
                            "barMaxWidth": 18}]}
    if component_type == "stacked":
        return {**base, "grid": grid,
                "xAxis": {**axis, "type": "category", "data": categories, "boundaryGap": True},
                "yAxis": {**axis, "type": "value", "splitNumber": 3},
                "series": [{"type": "bar", "name": series_label, "stack": "energy",
                            "data": values, "barMaxWidth": 22}]}
    return {**base, "grid": grid,
            "xAxis": {**axis, "type": "category", "data": categories,
                      "boundaryGap": component_type != "line"},
            "yAxis": {**axis, "type": "value", "splitNumber": 3},
            "series": [{"type": "line" if component_type == "line" else "bar",
                        "name": series_label, "data": values,
                        "smooth": component_type == "line", "symbolSize": 4,
                        "lineStyle": {"width": 2},
                        "areaStyle": {"opacity": 0.2} if component_type == "line" else None,
                        "barMaxWidth": 22}]}


def _sankey_nodes(links: list[dict]) -> list[dict]:
    names: list[str] = []
    for link in links:
        for key in ("source", "target"):
            name = str(link.get(key))
            if name and name not in names:
                names.append(name)
    return [{"name": name} for name in names]
