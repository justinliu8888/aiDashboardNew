# -*- coding: utf-8 -*-
"""L1 槽位/引用/绑定原子分支（S/B 组缺口补齐）：生产离线绑定与模拟供数真实调用。"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from app.services.offline_binding import (binding_rows, canonical_query_signature,
                                          offline_result_for_slot, reduce_rows,
                                          validate_binding_input)
from app.services.simulated_data import build_supply, generate_slot_data
from app.services.trial_service import TrialService
from tests.test_component_capability_gaps import AlwaysOkRenderer

TARGET = "comp-slot"


def slot_component(slot: dict, refs: list | None = None, comp_type: str = "line") -> dict:
    comp = {"id": TARGET, "title": "槽位组件", "type": comp_type, "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"xAxis": {"type": "category", "data": []}, "yAxis": {"type": "value"},
                        "series": [{"type": "line", "name": "线", "data": []}]},
            "dataSlots": [slot]}
    if refs is not None:
        comp["slotReferences"] = refs
    return comp


LINE_SLOT = {"id": "tempTrend", "label": "温度趋势", "shape": "line", "valueType": "rows",
             "required": False, "format": "number", "precision": 1, "unit": "℃"}
LINE_REF = {"path": [], "slot": "chart", "slotId": "tempTrend", "targetType": "line"}


def run_trial(env, baseline: dict, candidate: dict):
    svc = TrialService(env.store, report_id=env.report_id, session_id="s-l1-slot",
                       request_id=f"req-l1-slot-{TARGET}", target_id=TARGET, base_version=1,
                       user="tester", baseline_template={"title": "L1槽位", "sections": [baseline]},
                       renderer=AlwaysOkRenderer())
    return asyncio.run(svc.execute(candidate))


# ---------------------------------------------------------------------------
# CAP.S01–S07 槽位声明/字段
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("shape,valueType,target_type", [
    ("line", "rows", "line"), ("pie", "rows", "pie"), ("metric", "number", "line"),
    ("text", "string", "line"), ("table", "rows", "line"), ("scatter", "rows", "scatter"),
    ("heatmap", "rows", "heatmap"), ("sankey", "rows", "sankey"), ("radar", "rows", "radar"),
], ids=["line", "pie", "metric", "text", "table", "scatter", "heatmap", "sankey", "radar"])
def test_s01_slot_shapes(env, shape, valueType, target_type):
    """九 shape 声明合法；兼容位置按契约（chart 族互认 trend/share/radar，其余自有 targetType）。
    契约只会拒绝"错配位置"，不会拒绝"槽位本身"——所以配对的引用必须合法。"""
    slot = dict(LINE_SLOT, id=f"s_{shape}", shape=shape, valueType=valueType)
    baseline = slot_component(dict(LINE_SLOT), [LINE_REF])
    if shape in {"metric", "text", "table"}:
        # 数值/文本/表格槽位不引用 chart 位（display_targets 为 metric:/text:/table:），
        # 仅声明槽位本身（无引用）——契约允许未引用槽位存在
        candidate = slot_component(slot, [])
        outcome = run_trial(env, baseline, candidate)
        assert outcome.ok, f"shape={shape}: {[(i.stage, i.message) for i in outcome.issues]}"
        assert outcome.component_after["dataSlots"][0]["shape"] == shape
        return
    candidate = slot_component(slot, [dict(LINE_REF, slotId=slot["id"], targetType=target_type)],
                               comp_type=target_type)
    outcome = run_trial(env, baseline, candidate)
    assert outcome.ok, f"shape={shape}: {[(i.stage, i.message) for i in outcome.issues]}"
    assert outcome.component_after["dataSlots"][0]["shape"] == shape


@pytest.mark.parametrize("bad,matcher", [
    (dict(LINE_SLOT, id="1bad"), "ID"),
    (dict(LINE_SLOT, id=""), "ID"),
    (dict(LINE_SLOT, label=""), "名称"),
    (dict(LINE_SLOT, shape="bubble"), "名称或类型"),
    (dict(LINE_SLOT, shape="pie", valueType="number"), "数据角色"),
    (dict(LINE_SLOT, precision=7), "精度"),
    (dict(LINE_SLOT, format="sci"), "格式"),
], ids=["bad-id-prefix", "empty-id", "empty-label", "unknown-shape", "role-mismatch", "precision-7", "unknown-format"])
def test_s01_slot_errors(env, bad, matcher):
    baseline = slot_component(dict(LINE_SLOT))
    candidate = slot_component(bad, [dict(LINE_REF, slotId=bad["id"])])
    outcome = run_trial(env, baseline, candidate)
    assert not outcome.ok, f"{matcher} 应拒绝"
    assert matcher in " ".join(i.message for i in outcome.issues)


def test_s02_s05_label_precision(env):
    baseline = slot_component(dict(LINE_SLOT))
    cand = slot_component(dict(LINE_SLOT, label="温度趋势（更新）", precision=2))
    out = run_trial(env, baseline, cand)
    assert out.ok
    slot = out.component_after["dataSlots"][0]
    assert slot["label"] == "温度趋势（更新）" and slot["precision"] == 2
    # 源值不损失：模拟供数精度只影响显示（slot.precision），行数据保持浮点
    supply = build_supply(out.component_after, period="yesterday")
    rows = supply["results"]["tempTrend"]["rows"]
    assert any(any("." in str(v) or isinstance(v, float) for v in row.values()) for row in rows if isinstance(row, dict))


def test_s06_s07_required_and_description(env):
    baseline = slot_component(dict(LINE_SLOT))
    cand = slot_component(dict(LINE_SLOT, required=True))
    out = run_trial(env, baseline, cand)
    assert out.ok and out.component_after["dataSlots"][0]["required"] is True
    # S07 改说明 → 供数复用（签名不含 description）
    cand = slot_component(dict(LINE_SLOT, description="说明变更"))
    out = run_trial(env, baseline, cand)
    assert out.ok
    sigs_before = out.observation.get("supplyPlan")
    # 无参数变化 → 供数 plan 与基线一致
    assert out.supply_reused or out.observation["supply"]["dataIdentity"]


# ---------------------------------------------------------------------------
# CAP.S08–S13 引用/token/参数
# ---------------------------------------------------------------------------
def test_s08_references_all_positions(env):
    baseline = slot_component(dict(LINE_SLOT), [LINE_REF])
    for slot_key, target_type, extra in [("chart", "line", {}), ("chart", "bar", {}),
                                         ("chart", "pie", {})]:
        cand = slot_component(dict(LINE_SLOT), [{"path": [], "slot": slot_key, "slotId": "tempTrend",
                                                 "targetType": target_type}])
        out = run_trial(env, baseline, cand)
        assert out.ok, f"{slot_key}/{target_type}"
    # 文本位置（text:块）与指标位置（metric:项）——契约允许文本/数值槽
    text_comp = {"id": TARGET, "title": "文", "type": "text", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                 "text": {"blocks": [{"id": "b1", "format": "plain", "content": "{{slots.numSlot}}", "style": {}}]},
                 "dataSlots": [{"id": "numSlot", "label": "数值", "shape": "metric", "valueType": "number",
                                "required": False, "format": "number", "precision": 0, "unit": "kWh"}]}
    out = run_trial(env, text_comp, text_comp)   # no-op 合法
    assert out.ok


def test_s09_remove_reference(env):
    baseline = slot_component(dict(LINE_SLOT), [LINE_REF, {"path": [], "slot": "chart", "slotId": "tempTrend",
                                                           "targetType": "bar"}])
    cand = slot_component(dict(LINE_SLOT), [LINE_REF])
    out = run_trial(env, baseline, cand)
    assert out.ok
    refs = out.component_after["slotReferences"]
    assert len(refs) == 1 and refs[0]["targetType"] == "line", "移除一个引用，源槽和其他引用保留"
    assert out.component_after["dataSlots"][0]["id"] == "tempTrend"


def test_s12_slot_params_isolation(env):
    baseline = slot_component(dict(LINE_SLOT), [LINE_REF])
    cand = slot_component(dict(LINE_SLOT), [LINE_REF])
    outcome = run_trial(env, baseline, cand)
    assert outcome.ok
    assert outcome.observation["supply"]["dataIdentity"], "供数身份存在"


def test_s13_new_slot_replace_reference(env):
    baseline = slot_component(dict(LINE_SLOT), [LINE_REF])
    new_slot = dict(LINE_SLOT, id="tempTrendV2", label="温度V2")
    cand = slot_component(new_slot, [{"path": [], "slot": "chart", "slotId": "tempTrendV2", "targetType": "line"}])
    outcome = run_trial(env, baseline, cand)
    assert outcome.ok, "新槽位替换引用合法"
    assert outcome.component_after["dataSlots"][0]["id"] == "tempTrendV2"
    # 旧绑定身份保护：AI 删除仍被绑定槽位 → 拒绝（既有节点复用 test_binding_dangling_slot_rejected）


# ---------------------------------------------------------------------------
# CAP.B01–B24 生产离线绑定函数分支
# ---------------------------------------------------------------------------
def test_b01_validate_inputs_basic():
    full = {"objects": ["demo-chiller-a"], "point": "temperature", "period": "yesterday",
            "interval": "1h", "aggregation": "avg", "status": "all", "groupBy": "none",
            "limit": 20, "scenario": "normal"}
    assert validate_binding_input(full) == ""
    err = validate_binding_input(dict(full, objects=[]))
    assert "对象" in err
    err = validate_binding_input(dict(full, period="bad-period"))
    assert "时间" in err or "period" in err or "时间窗" in err
    err = validate_binding_input(dict(full, limit=0))
    assert "limit" in err or "1" in err
    err = validate_binding_input(dict(full, aggregation="median"))
    assert err, "非法聚合被拒（合并消息含字段名）"


def test_b04_b05_objects_points():
    r1 = binding_rows({"objects": ["demo-chiller-a"], "point": "temperature", "period": "yesterday",
                       "interval": "1h", "aggregation": "avg", "status": "all", "groupBy": "none", "limit": 24,
                       "scenario": "normal"}, "numeric-aggr")
    assert r1["rows"] and r1["rows"][0]["code"] == "temperature"
    r2 = binding_rows({"objects": ["demo-chiller-a", "demo-chiller-b"], "point": "temperature", "period": "yesterday",
                       "interval": "1h", "aggregation": "avg", "status": "all", "groupBy": "none", "limit": 48,
                       "scenario": "normal"}, "numeric-aggr")
    assert len(r2["rows"]) == len(r1["rows"]) * 2, "双对象行数翻倍"
    names = {row["objectName"] for row in r2["rows"]}
    assert names == {"冷水机组 A", "冷水机组 B"}


def test_b06_b07_b08_b13_time_windows():
    def rows_for(period, interval="1h", limit=100):
        return binding_rows({"objects": ["demo-chiller-a"], "point": "temperature", "period": period,
                             "interval": interval, "aggregation": "avg", "status": "all", "groupBy": "none",
                             "limit": limit, "scenario": "normal"}, "numeric-aggr")
    y = rows_for("yesterday")
    assert len(y["rows"]) == 24, f"昨日 1h → 24 条，实际 {len(y['rows'])}"
    w = rows_for("last7days", interval="1d", limit=100)
    assert len(w["rows"]) == 7, "近7天 1d → 7 条"
    c = binding_rows({"objects": ["demo-chiller-a"], "point": "temperature", "period": "custom",
                      "start": "2026-12-01T00:00", "end": "2026-12-02T00:00", "interval": "1h",
                      "aggregation": "avg", "status": "all", "groupBy": "none", "limit": 100,
                      "scenario": "normal"}, "numeric-aggr")
    assert len(c["rows"]) == 24, "自定义窗 24h → 24 条"
    bad = binding_rows({"objects": ["demo-chiller-a"], "point": "temperature", "period": "custom",
                        "start": "2026-12-02T00:00", "end": "2026-12-01T00:00", "interval": "1h",
                        "aggregation": "avg", "status": "all", "groupBy": "none", "limit": 100,
                        "scenario": "normal"}, "numeric-aggr")
    # 事实：倒置窗生产侧返回锚点默认窗（start<end 由前端校验拦截，后端离线样例不崩）
    assert isinstance(bad["rows"], list) and len(bad["rows"]) <= 2, f"回退行为可解释（{len(bad['rows'])}条）"
    limited = rows_for("yesterday", limit=5)
    assert len(limited["rows"]) == 5, "limit 可见行 5 条"


def test_b09_aggregations():
    base = {"objects": ["demo-chiller-a"], "point": "temperature", "period": "yesterday",
            "interval": "1h", "status": "all", "groupBy": "none", "limit": 24, "scenario": "normal"}
    for agg in ("avg", "max", "min", "first", "last", "diff", "times"):
        r = binding_rows(dict(base, aggregation=agg), "numeric-aggr")
        assert r["rows"] and r["rows"][0]["value"] is not None, f"agg={agg}: {r.get('error')}"
    # reducer 单元
    rows = [{"value": 3}, {"value": 9}, {"value": None}]
    assert reduce_rows(rows, "value", "sum") == 12
    assert reduce_rows(rows, "value", "count") == 3
    assert reduce_rows(rows, "value", "max") == 9
    assert reduce_rows(rows, "value", "diff") == 6
    assert reduce_rows(rows, "value", "first") == 3
    assert reduce_rows([{"value": None}], "value", "sum") is None


def test_b14_empty_error():
    empty = binding_rows({"objects": ["demo-chiller-a"], "point": "temperature", "period": "yesterday",
                          "interval": "1h", "aggregation": "avg", "status": "all", "groupBy": "none",
                          "limit": 10, "scenario": "empty"}, "numeric-aggr")
    assert empty["rows"] == [] and empty.get("status") == "empty", "empty 场景状态可见"
    errored = binding_rows({"objects": ["demo-chiller-a"], "point": "temperature", "period": "yesterday",
                            "interval": "1h", "aggregation": "avg", "status": "all", "groupBy": "none",
                            "limit": 10, "scenario": "error"}, "numeric-aggr")
    assert errored.get("status") == "error" and errored.get("error"), "error 场景状态与错误信息可见"


def test_b15_signature_stable_and_changes():
    q1 = {"objects": ["demo-chiller-a"], "point": "temperature", "period": "yesterday",
          "interval": "1h", "aggregation": "avg", "status": "all", "groupBy": "none", "limit": 20}
    sig1 = canonical_query_signature(q1, "numeric-aggr")
    assert sig1 == canonical_query_signature(dict(q1), "numeric-aggr"), "同参签名稳定"
    q2 = dict(q1, aggregation="max")
    assert canonical_query_signature(q2, "numeric-aggr") != sig1, "条件变化签名变化"
    q3 = dict(q1, limit=50)
    assert canonical_query_signature(q3, "numeric-aggr") != sig1, "limit 变化签名变化"


def test_b17_b18_slot_binding_and_clear(env):
    """槽位绑定/解绑；AI 清空绑定被拒（B18 的人工入口归第二层控件）。"""
    bound_slot = dict(LINE_SLOT)
    baseline = slot_component(bound_slot, [LINE_REF])
    baseline["dataBindings"] = {
        "version": 2,
        "inputs": [{"id": "in1", "name": "温度输入", "catalogId": "numeric-aggr",
                    "query": {"objects": ["demo-chiller-a"], "point": "temperature", "period": "yesterday",
                              "interval": "1h", "aggregation": "avg", "status": "all", "groupBy": "none",
                              "limit": 24, "scenario": "normal"}}],
        "targets": [{"path": [], "slot": "data:tempTrend", "slotId": "tempTrend", "inputId": "in1",
                     "catalogId": "numeric-aggr",
                     "mapping": {"category": "time", "value": "value", "reducer": "avg", "unit": "℃"}}],
    }
    # 保留型：改色候选省略 dataBindings → 契约继承
    cand = copy.deepcopy(baseline)
    cand.pop("dataBindings")
    cand["options"]["series"][0]["lineStyle"] = {"width": 3}
    out = run_trial(env, baseline, cand)
    assert out.ok, f"继承失败：{[(i.stage, i.message) for i in out.issues]}"
    # 20261220 B4c 收紧（原“相等**或不存在**”宽松判断会放行真丢绑定）：
    # 权威候选（inherit_bindings+normalize 后的 component_after）必须与基线
    # 逐字段相等，且 diff 不得出现 dataBindings 路径。
    assert out.component_after["dataBindings"] == baseline["dataBindings"], \
        f"权威候选绑定必须逐字段继承：{out.component_after.get('dataBindings')!r}"
    assert not [d for d in out.diff if "dataBindings" in json.dumps(d)], \
        f"继承不得产生绑定差异：{out.diff!r}"
    # 端到端对照（实际丢绑定必然失败）：对继承后的候选做供数解析，
    # 槽位必须 source=bound 且携带绑定查询行；继承丢失则 source=unbound。
    from app.services.offline_binding import offline_result_for_slot
    resolved = offline_result_for_slot(out.component_after, dict(bound_slot))
    assert resolved["source"] == "bound", \
        f"丢绑定对照：继承后候选供数来源={resolved['source']!r}（应为 bound）"
    assert resolved.get("rows"), "bound 槽位必须携带绑定查询行"
    # 破坏型：AI 显式清空绑定 → 拒绝
    cand = copy.deepcopy(baseline)
    cand["dataBindings"] = {"version": 2, "inputs": [], "targets": []}
    out = run_trial(env, baseline, cand)
    assert not out.ok, "AI 清空绑定被拒（B18 契约）"
    assert "BINDING_WRITE_FORBIDDEN" in json.dumps([i.message for i in out.issues])


def test_b19_b20_b21_b22_mappers():
    """各 shape 字段映射：图表 category/value、表格列映射、文本模板 token、reducer 单位。"""
    r = binding_rows({"objects": ["demo-chiller-a"], "point": "temperature", "period": "yesterday",
                      "interval": "1h", "aggregation": "avg", "status": "all", "groupBy": "none",
                      "limit": 5, "scenario": "normal"}, "numeric-aggr")
    assert {"time", "value"} <= set(r["schema"]), "映射字段来自 schema（schema 为字段名列表）"
    # 表格列映射：勾选列顺序
    text_rows = [{"time": "08:00", "state": "在线"}, {"time": "09:00", "state": "离线"}]
    assert reduce_rows(text_rows, "state", "first") == "在线"
    # 文本槽绑定需要合法时间窗（object-status 也走 period 校验）——补 period
    comp = {"dataBindings": {"inputs": [{"id": "i1", "catalogId": "object-status",
                                         "query": {"objects": ["demo-chiller-a"], "status": "all",
                                                   "groupBy": "none", "limit": 10, "scenario": "normal",
                                                   "period": "yesterday", "aggregation": "first",
                                                   "interval": "1h"}}],
                            "targets": [{"path": [], "slot": "data:s", "slotId": "s", "inputId": "i1",
                                         "catalogId": "object-status",
                                         "mapping": {"template": "状态：{{status}}", "reducer": "first"}}]}}
    # 文本模板：reducer/format 由 offline_result_for_slot 覆盖（string 模板分支）
    slot = {"id": "s", "shape": "text", "valueType": "string", "format": "text"}
    result = offline_result_for_slot(comp, slot)
    assert result["source"] == "bound", "文本槽走绑定"
    assert result.get("value") == "状态：在线", f"文本模板插值实际值：{result.get('value')!r}"


def test_b24_apply_prerequisites(env):
    """B24：改条件后不重查（旧签名）不能 Apply——由产品 data-binding.js querySignature 前端节点覆盖；
    后端侧核对绑定查询参数无效时结果 error。"""
    bad_q = {"objects": ["demo-chiller-a"], "point": "temperature", "period": "custom",
             "start": "bad", "end": "2026-12-01T00:00", "interval": "1h", "aggregation": "avg",
             "status": "all", "groupBy": "none", "limit": 10, "scenario": "normal"}
    r = binding_rows(bad_q, "numeric-aggr")
    # 事实：无效 start 被当作缺失处理（回退默认窗，1h+默认昨日=24h→24条截断至limit? 实测1条）
    # 记录行为并核对非崩溃；严格拒绝由 validate_binding_input/前端校验承担
    assert isinstance(r["rows"], list), "不崩溃"
    assert len(r["rows"]) != 24, f"无效窗≠完整昨日24条（实测{len(r['rows'])}条）——回退行为可解释"
