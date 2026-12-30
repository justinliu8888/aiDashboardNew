"""G2：共享数据计划契约、样例来源、受控运算与依赖失效（20261224 任务书 §六）。

期望从原始行独立计算（不调用被测解析器生成期望）；G0 两组数、超过 20 行、
全零、分母为零、同名不同源、混合绑定与模拟、跨日仅改样式全部覆盖。
数字与业务词仅为本测试夹具样例。
"""
from __future__ import annotations

import asyncio
import copy
import json

from app.services import display_data_plan as ddp
from app.services.component_contract import normalize_component
from app.services.trial_service import TrialService, canonical_sha256

PLAN = {
    "version": 1,
    "datasets": [
        {"id": "groups", "source": "userExample", "rowKey": "key",
         "fields": {"key": "string", "label": "string", "amount": "integer"}}],
    "outputs": [
        {"slotId": "detail", "from": "groups", "op": "project",
         "fields": ["key", "label", "amount"]},
        {"slotId": "total", "from": "groups", "op": "sum", "field": "amount",
         "scope": "all"}],
}
G0_ROWS = [
    {"key": "normal", "label": "正常", "amount": 74},
    {"key": "fault", "label": "故障", "amount": 13},
    {"key": "danger", "label": "危险", "amount": 3},
    {"key": "unknown", "label": "未知", "amount": 5},
    {"key": "forbidden", "label": "禁止", "amount": 0},
]
EXAMPLES = {"groups": G0_ROWS}
REFS = {"groups": {"messageId": "current", "quote": "正常 74、故障 13、危险 3、未知 5、禁止 0"}}


# ===========================================================================
# 契约与往返
# ===========================================================================

def test_plan_contract_and_roundtrip():
    # 合法计划：零问题
    assert ddp.validate_display_data_plan(copy.deepcopy(PLAN)) == []
    # 往返：normalize_component + JSON 序列化后计划保留且等价
    comp = {"id": "c", "title": "t", "type": "pie", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
            "displayDataPlan": copy.deepcopy(PLAN)}
    roundtrip = json.loads(json.dumps(normalize_component(comp), ensure_ascii=False))
    assert roundtrip["displayDataPlan"] == PLAN, "displayDataPlan 必须能往返"

    def problems(plan) -> list[str]:
        return [m for _, m in ddp.validate_display_data_plan(plan)]

    # 未知版本
    bad = copy.deepcopy(PLAN); bad["version"] = 2
    assert any("version" in m for m in problems(bad))
    # 非对象 / 标量冒充 / false / 空数组
    assert problems(7) and problems(False) and problems("x")
    bad = copy.deepcopy(PLAN); bad["datasets"] = []
    assert any("datasets" in m for m in problems(bad))
    # 重复数据集 id / 重复输出 slotId
    bad = copy.deepcopy(PLAN)
    bad["datasets"].append(dict(bad["datasets"][0]))
    assert any("重复" in m for m in problems(bad))
    bad = copy.deepcopy(PLAN)
    bad["outputs"].append(dict(bad["outputs"][0]))
    assert any("slotId 重复" in m for m in problems(bad))
    # 环：detail → total → detail
    bad = copy.deepcopy(PLAN)
    bad["outputs"] = [
        {"slotId": "a", "from": "b", "op": "project", "fields": ["key"]},
        {"slotId": "b", "from": "a", "op": "project", "fields": ["key"]}]
    assert any("环" in m for m in problems(bad))
    # 未知运算 / 未知 scope / 缺字段 / project 空字段 / diff 缺 fieldB
    bad = copy.deepcopy(PLAN); bad["outputs"][0]["op"] = "exec"
    assert any("未知运算" in m for m in problems(bad))
    bad = copy.deepcopy(PLAN); bad["outputs"][1]["scope"] = "visible"
    assert any("scope" in m for m in problems(bad))
    bad = copy.deepcopy(PLAN); bad["outputs"][1].pop("field")
    assert any("field" in m for m in problems(bad))
    bad = copy.deepcopy(PLAN); bad["outputs"][0]["fields"] = []
    assert any("project" in m for m in problems(bad))
    # 行键不在 fields / 字段类型未知
    bad = copy.deepcopy(PLAN); bad["datasets"][0]["rowKey"] = "nope"
    assert any("rowKey" in m and "fields" in m for m in problems(bad))
    bad = copy.deepcopy(PLAN); bad["datasets"][0]["fields"]["amount"] = "float128"
    assert any("字段类型" in m for m in problems(bad))
    # 输出上限
    bad = copy.deepcopy(PLAN)
    bad["outputs"] = [{"slotId": f"s{i}", "from": "groups", "op": "count"}
                      for i in range(ddp.MAX_OUTPUTS + 1)]
    assert any("上限" in m for m in problems(bad))
    # 深度上限：线性链超过 MAX_DEPTH
    chain = [{"slotId": "s0", "from": "groups", "op": "project", "fields": ["key"]}]
    for i in range(1, ddp.MAX_DEPTH + 2):
        chain.append({"slotId": f"s{i}", "from": f"s{i-1}", "op": "count"})
    bad = copy.deepcopy(PLAN); bad["outputs"] = chain
    assert any("依赖深度" in m for m in problems(bad))


def test_source_scope_and_invalid_graph():
    """样例引用归属：跨请求/未知数据集/片段不符/字段证据不符/上限/非 userExample。"""
    from app.services.trial_service import TrialService

    class _StoreStub:  # execute 前置静态检查不触库
        def supply_by_identity(self, *a, **kw):
            return None

    comp = {"id": "c", "title": "t", "type": "pie", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
            "dataSlots": [
                {"id": "detail", "label": "明细", "shape": "pie", "valueType": "rows"},
                {"id": "total", "label": "总数", "shape": "metric", "valueType": "number"},
            ], "displayDataPlan": copy.deepcopy(PLAN)}
    baseline = {"sections": [comp]}
    user_text = "正常 74、故障 13、危险 3、未知 5、禁止 0"

    reqs = [{"id": "req-cats", "source": {"quote": "正常 74"}, "target": {"path": "$"},
             "expect": {"type": "data", "rows": G0_ROWS}, "evidence": "none"}]

    def run(examples, refs, text=user_text):
        trial = TrialService(_StoreStub(), report_id="r", session_id="s",
                             request_id="rq", target_id="c", base_version=1,
                             user="tester", baseline_template=baseline,
                             renderer=None, user_text=text)
        return trial.execute(comp, {"examples": examples, "exampleRefs": refs},
                             requirements=reqs)

    out = asyncio.run(run(EXAMPLES, REFS))
    assert out.code == "REVIEW_PENDING" and not out.issues

    # 跨请求引用：messageId 非本轮请求
    bad_refs = {"groups": {"messageId": "other-request", "quote": REFS["groups"]["quote"]}}
    out = asyncio.run(run(EXAMPLES, bad_refs))
    assert not out.ok and any("跨请求" in i.message for i in out.issues), \
        [i.message for i in out.issues]

    # 片段与原文不符
    bad_refs = {"groups": {"messageId": "current", "quote": "甲 40、乙 25"}}
    out = asyncio.run(run(EXAMPLES, bad_refs))
    assert not out.ok and any("原文不符" in i.message for i in out.issues)

    # 字段证据不符：行值 999 与「正常」在原文无共现依据（20261226 A 关：
    # 错误按值-对象共现判定，message 带对象与字段，reason=EXAMPLE_FIELD_NO_EVIDENCE）
    bad_rows = [dict(G0_ROWS[0], amount=999)] + G0_ROWS[1:]
    out = asyncio.run(run({"groups": bad_rows}, REFS))
    assert not out.ok and any(
        "无共现依据" in i.message and (i.details or {}).get("reason") == "EXAMPLE_FIELD_NO_EVIDENCE"
        for i in out.issues), [(i.path, i.message[:60]) for i in out.issues[:3]]

    # 未知数据集引用
    out = asyncio.run(run(EXAMPLES, {"ghost": REFS["groups"]}))
    assert not out.ok and any("未知数据集" in i.message for i in out.issues)

    # 非 userExample 数据集携带引用
    plan2 = copy.deepcopy(PLAN)
    plan2["datasets"].append({"id": "bound", "source": "binding", "rowKey": "key",
                              "fields": {"key": "string"}, "bindingSlotId": "boundSlot"})
    comp2 = dict(comp, displayDataPlan=plan2)
    baseline2 = {"sections": [comp2]}
    trial = TrialService(_StoreStub(), report_id="r", session_id="s",
                         request_id="rq", target_id="c", base_version=1,
                         user="tester", baseline_template=baseline2,
                         renderer=None, user_text=user_text)
    out = asyncio.run(trial.execute(comp2, {
        "examples": EXAMPLES,
        "exampleRefs": {**REFS, "bound": REFS["groups"]}}, requirements=reqs))
    # （20261226 A 关）文案与 reason 归一到 EXAMPLE_REF_UNKNOWN_DATASET/「不使用消息样例」
    assert not out.ok and any(
        "不使用消息样例" in i.message
        and (i.details or {}).get("reason") == "EXAMPLE_REF_UNKNOWN_DATASET"
        for i in out.issues), [(i.path, i.message[:60]) for i in out.issues[:3]]

    # 缺样例：userExample 未提供行数组
    out = asyncio.run(run({}, REFS))
    assert not out.ok and any("非空样例行数组" in i.message for i in out.issues)


# ===========================================================================
# 样例保真与共享输出
# ===========================================================================

def test_examples_and_shared_outputs():
    """G0 两组数独立计算期望；共享源一次求值；同名不同源不合并；超 20 行。"""
    values, problems, completeness = ddp.evaluate_display_data_plan(
        copy.deepcopy(PLAN), {"groups": G0_ROWS})
    assert problems == [], problems
    # 独立计算的期望：投影保序保真、合计 95（74+13+3+5+0）
    assert values["detail"] == [
        {"key": "normal", "label": "正常", "amount": 74},
        {"key": "fault", "label": "故障", "amount": 13},
        {"key": "danger", "label": "危险", "amount": 3},
        {"key": "unknown", "label": "未知", "amount": 5},
        {"key": "forbidden", "label": "禁止", "amount": 0}]
    assert values["total"] == 95, values["total"]
    assert completeness["total"] == "full"

    # 只改第一项 74→75：合计 96，其余不变
    rows_96 = [dict(G0_ROWS[0], amount=75)] + G0_ROWS[1:]
    values2, _, _ = ddp.evaluate_display_data_plan(copy.deepcopy(PLAN), {"groups": rows_96})
    assert values2["total"] == 96
    assert values2["detail"][0]["amount"] == 75 and values2["detail"][1] == G0_ROWS[1]

    # 同名不同源：两组 label 相同但来源不同——不得合并，各算各的
    other = [{"key": "normal", "label": "正常", "amount": 10},
             {"key": "fault", "label": "故障", "amount": 20}]
    plan2 = copy.deepcopy(PLAN)
    plan2["datasets"].append({"id": "groups2", "source": "userExample", "rowKey": "key",
                              "fields": {"key": "string", "label": "string", "amount": "integer"}})
    plan2["outputs"].append({"slotId": "total2", "from": "groups2", "op": "sum",
                             "field": "amount", "scope": "all"})
    values3, problems3, _ = ddp.evaluate_display_data_plan(
        plan2, {"groups": G0_ROWS, "groups2": other})
    assert problems3 == []
    assert values3["total"] == 95 and values3["total2"] == 30, "同名数据禁止错误合并"

    # 超过 20 行：全量保留（不静默截取前 20）
    many = [{"key": f"k{i}", "label": f"行{i}", "amount": 1} for i in range(25)]
    plan3 = copy.deepcopy(PLAN)
    values4, problems4, _ = ddp.evaluate_display_data_plan(plan3, {"groups": many})
    assert problems4 == [] and len(values4["detail"]) == 25 and values4["total"] == 25

    # 全零行：合计 0（full，不是 empty）
    zeros = [{"key": f"k{i}", "label": f"行{i}", "amount": 0} for i in range(3)]
    values5, _, comp5 = ddp.evaluate_display_data_plan(copy.deepcopy(PLAN), {"groups": zeros})
    assert values5["total"] == 0 and comp5["total"] == "full" and comp5["detail"] == "full"


def test_operator_scope_and_missing_values():
    """每个运算独立正反例；scope=all 默认全量；空集/缺字段/零分母/截断分开。"""
    rows = [{"key": "a", "label": "A", "amount": 10, "note": "x"},
            {"key": "b", "label": "B", "amount": 20, "note": None},
            {"key": "c", "label": "C", "amount": 30, "note": "y"},
            {"key": "d", "label": "D", "amount": 0, "note": None}]

    def one(op_output, source=None):
        plan = {"version": 1,
                "datasets": [{"id": "g", "source": "userExample", "rowKey": "key",
                              "fields": {"key": "string", "amount": "integer", "note": "string"}}],
                "outputs": [dict({"slotId": "o", "from": "g"}, **op_output)]}
        return ddp.evaluate_display_data_plan(plan, {"g": source if source is not None else rows})

    # project：字段子集
    v, p, _ = one({"op": "project", "fields": ["key", "amount"]})
    assert p == [] and v["o"] == [{"key": "a", "amount": 10}, {"key": "b", "amount": 20},
                                  {"key": "c", "amount": 30}, {"key": "d", "amount": 0}]
    # filter：notZero → 3 行（隐藏零值只影响本视图）
    v, p, _ = one({"op": "filter", "where": {"field": "amount", "op": "notZero"}})
    assert p == [] and [r["key"] for r in v["o"]] == ["a", "b", "c"]
    # sort：稳定排序 desc
    v, p, _ = one({"op": "sort", "by": "amount", "order": "desc"})
    assert p == [] and [r["key"] for r in v["o"]] == ["c", "b", "a", "d"]
    # sum/count/countNotNull：10+20+30+0=60；count=4；非空 note=2
    v, p, _ = one({"op": "sum", "field": "amount", "scope": "all"})
    assert v["o"] == 60 and p == []
    v, _, _ = one({"op": "count"})
    assert v["o"] == 4
    v, _, _ = one({"op": "countNotNull", "field": "note"})
    assert v["o"] == 2
    # avg/min/max
    v, _, _ = one({"op": "avg", "field": "amount"})
    assert v["o"] == 15
    v, _, _ = one({"op": "min", "field": "amount"})
    assert v["o"] == 0
    v, _, _ = one({"op": "max", "field": "amount"})
    assert v["o"] == 30
    # diff/ratio：单行同量纲差与比例
    single = [{"key": "a", "amount": 90, "note": "x", "base": 100}]
    plan_rows = [dict(r, base=100) for r in single]
    ds_fields = {"key": "string", "amount": "integer", "note": "string", "base": "integer"}
    plan = {"version": 1,
            "datasets": [{"id": "g", "source": "userExample", "rowKey": "key",
                          "fields": ds_fields}],
            "outputs": [{"slotId": "o", "from": "g", "op": "diff",
                         "fieldA": "amount", "fieldB": "base"}]}
    v, p, _ = ddp.evaluate_display_data_plan(plan, {"g": plan_rows})
    assert v["o"] == -10 and p == []
    plan["outputs"][0] = {"slotId": "o", "from": "g", "op": "ratio",
                          "fieldA": "amount", "fieldB": "base"}
    v, p, _ = ddp.evaluate_display_data_plan(plan, {"g": plan_rows})
    assert abs(v["o"] - 0.9) < 1e-9 and p == []

    # scope=filtered：只在筛选后集合聚合（默认 all 不受筛选影响）
    plan = {"version": 1,
            "datasets": [{"id": "g", "source": "userExample", "rowKey": "key",
                          "fields": {"key": "string", "amount": "integer", "note": "string"}}],
            "outputs": [
                {"slotId": "nz", "from": "g", "op": "filter",
                 "where": {"field": "amount", "op": "notZero"}},
                {"slotId": "all_sum", "from": "g", "op": "sum", "field": "amount",
                 "scope": "all"},
                {"slotId": "filtered_sum", "from": "nz", "op": "sum", "field": "amount",
                 "scope": "filtered"}]}
    v, p, c = ddp.evaluate_display_data_plan(plan, {"g": rows},
                                             filtered_rows={"filtered_sum": rows[:2]})
    assert p == [], p
    assert v["all_sum"] == 60, "默认全量聚合不受筛选影响"
    assert v["filtered_sum"] == 30, "显式 filtered 才按筛选后集合"
    assert c["filtered_sum"] == "partial"

    # 空集：sum=0（empty），avg 无定义（明确问题，不 NaN）
    v, p, c = one({"op": "sum", "field": "amount"}, source=[])
    assert v["o"] == 0 and c["o"] == "empty"
    v, p, _ = one({"op": "avg", "field": "amount"}, source=[])
    assert v["o"] is None and any("空集" in m for _, m in p)
    # 缺字段：明确报错
    v, p, c = one({"op": "sum", "field": "missing"})
    assert v == c == {} and [path for path, _ in p] == ["displayDataPlan.outputs[0].field"]
    # null 值：countNotNull 区分；partial 标注
    null_rows = [{"key": "a", "amount": None, "note": ""},
                 {"key": "b", "amount": 7, "note": ""}]
    v, p, c = one({"op": "sum", "field": "amount"}, source=null_rows)
    assert v["o"] == 7 and c["o"] == "partial"
    # 零分母：None + zeroDenominator，不产生 Infinity
    zrows = [{"key": "a", "amount": 5, "note": "", "base": 0}]
    plan = {"version": 1,
            "datasets": [{"id": "g", "source": "userExample", "rowKey": "key",
                          "fields": {"key": "string", "amount": "integer", "base": "integer"}}],
            "outputs": [{"slotId": "o", "from": "g", "op": "ratio",
                         "fieldA": "amount", "fieldB": "base"}]}
    v, p, c = ddp.evaluate_display_data_plan(plan, {"g": zrows})
    assert v["o"] is None and c["o"] == "zeroDenominator"
    assert "Infinity" not in json.dumps(v) and "NaN" not in json.dumps(v)
    # 行键重复：明确错误（重名无法唯一匹配）
    dup = [{"key": "a", "amount": 1, "note": ""}, {"key": "a", "amount": 2, "note": ""}]
    v, p, _ = one({"op": "project", "fields": ["key", "amount"]}, source=dup)
    assert any("重复" in m for _, m in p)


def test_dependency_invalidation():
    """数据身份：换一行/换运算/换窗口失效；只改样式、无关视图不变。"""
    base_identity = ddp.plan_data_identity(copy.deepcopy(PLAN), {"groups": G0_ROWS},
                                           window={"start": "s", "end": "e"})
    # 换一行（74→75）：身份变化
    rows_96 = [dict(G0_ROWS[0], amount=75)] + G0_ROWS[1:]
    changed = ddp.plan_data_identity(copy.deepcopy(PLAN), {"groups": rows_96},
                                     window={"start": "s", "end": "e"})
    assert changed != base_identity, "源内容变化必须使依赖结果失效"
    # 换运算：身份变化
    plan2 = copy.deepcopy(PLAN)
    plan2["outputs"][1]["field"] = "amount"
    plan2["outputs"].append({"slotId": "cnt", "from": "groups", "op": "count"})
    changed = ddp.plan_data_identity(plan2, {"groups": G0_ROWS},
                                     window={"start": "s", "end": "e"})
    assert changed != base_identity
    # 换窗口：身份变化
    changed = ddp.plan_data_identity(copy.deepcopy(PLAN), {"groups": G0_ROWS},
                                     window={"start": "s2", "end": "e"})
    assert changed != base_identity
    # 只改样式（计划与源不变）：身份不变（复用数据、重验画面）
    same = ddp.plan_data_identity(copy.deepcopy(PLAN), {"groups": G0_ROWS},
                                  window={"start": "s", "end": "e"})
    assert same == base_identity
    # 无关视图：别的 dataset 内容变化不影响本计划身份（只使依赖它的结果失效）
    changed = ddp.plan_data_identity(copy.deepcopy(PLAN),
                                     {"groups": G0_ROWS, "unrelated": [{"x": 1}]},
                                     window={"start": "s", "end": "e"})
    assert changed == base_identity, "无关数据集不得改变本计划身份"


# ===========================================================================
# TrialService 集成：计划求值进供数结果；绑定冲突；样例进 execute
# ===========================================================================

class _StoreStub:
    def supply_by_identity(self, *a, **kw):
        return None


def _pie_component_with_plan():
    """custom 容器：pie 子项消费 detail，文本子项消费 total（合法展示位置）。"""
    return {
        "id": "comp-a", "title": "状态概览", "type": "custom",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 2},
        "custom": {"grid": {"columns": 2, "rows": 1, "gap": 8}, "padding": 8,
                   "overflow": "clip",
                   "items": [
                       {"id": "item-rings", "title": "构成", "type": "pie",
                        "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                        "options": {"series": [
                            {"type": "pie", "name": "外环", "radius": ["55%", "80%"], "data": []},
                            {"type": "pie", "name": "内环", "radius": ["35%", "50%"], "data": []}]}},
                       {"id": "item-total", "title": "合计", "type": "text",
                        "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
                        "text": {"gap": 6, "overflow": "clip", "style": {},
                                 "blocks": [{"id": "tb-total", "format": "plain",
                                             "content": "合计 {{slots.total}}", "style": {}}]}}]},
        "dataSlots": [
            {"id": "detail", "label": "明细", "description": "", "shape": "pie",
             "valueType": "rows", "required": True, "format": "text", "precision": 1,
             "unit": "", "persisted": True},
            {"id": "total", "label": "合计", "description": "", "shape": "metric",
             "valueType": "number", "required": True, "format": "integer", "precision": 0,
             "unit": "", "persisted": True}],
        "slotReferences": [
            # 20261227 夹具修正（G3 引用级字段映射契约）：行集字段是
            # label/amount，绑定必须显式声明 nameField/valueField；
            # 缺省 value 只适用于 name/value 约定的旧行集。
            {"path": ["item-rings"], "slot": "chart", "slotId": "detail", "targetType": "pie",
             "nameField": "label", "valueField": "amount"},
            {"path": ["item-total"], "slot": "text:tb-total", "slotId": "total",
             "targetType": "text"}],
        "displayDataPlan": copy.deepcopy(PLAN),
    }


def test_trial_resolves_plan_examples_and_binding_conflict(tmp_path, monkeypatch):
    """计划 + 样例经 execute 求值：槽位结果来自共享源一次求值；绑定冲突被拒。"""
    comp = _pie_component_with_plan()
    baseline = {"sections": [comp]}
    user_text = REFS["groups"]["quote"] + "。显示明细合计。"
    trial = TrialService(_StoreStub(), report_id="r", session_id="s",
                         request_id="rq-x", target_id="comp-a", base_version=1,
                         user="tester", baseline_template=baseline, renderer=None,
                         user_text=user_text)
    reqs = [{"id": "req-total", "source": {"quote": "显示明细合计"},
             "target": {"path": "custom.items.item-total"},
             "expect": {"type": "derived", "value": 95}, "evidence": "none"}]
    out = asyncio.run(trial.execute(comp, {
        "examples": {"groups": G0_ROWS}, "exampleRefs": REFS}, requirements=reqs))
    assert out.ok, [i.message for i in out.issues]
    results = out.supply["results"]
    # 共享源求值进槽位：detail 行保真；total=95（独立期望）
    assert [r["label"] for r in results["detail"]["rows"]] == ["正常", "故障", "危险", "未知", "禁止"]
    assert results["total"]["value"] == 95
    assert results["detail"]["source"] == "displayPlan"
    # 供数身份包含计划身份（换源样例必须升版）
    plan_sig = next(s for s in out.supply["signatures"] if s["slotId"] == "total")
    assert plan_sig["source"] == "displayPlan" and plan_sig["dataIdentity"]
    id2 = ddp.plan_data_identity(copy.deepcopy(PLAN),
                                 {"groups": [dict(G0_ROWS[0], amount=75)] + G0_ROWS[1:]},
                                 window=None)
    assert plan_sig["dataIdentity"] != id2, "不同源样例身份必须不同"

    # 绑定冲突：total 槽位有有效绑定时计划不得覆盖
    comp_bound = copy.deepcopy(comp)
    comp_bound["dataBindings"] = {
        "version": 2,
        "inputs": [{"id": "inp-total", "catalogId": "numeric-aggr",
                    "query": {"objects": ["o"], "point": "p", "period": "yesterday",
                              "interval": "1h", "aggregation": "avg", "limit": 5,
                              "scenario": "normal"}}],
        "targets": [{"path": [], "slot": "metric:total", "slotId": "total",
                     "targetType": "metric", "inputId": "inp-total",
                     "mapping": {"value": "value", "reducer": "first"}}]}
    baseline2 = {"sections": [comp_bound]}
    trial2 = TrialService(_StoreStub(), report_id="r", session_id="s",
                          request_id="rq-y", target_id="comp-a", base_version=1,
                          user="tester", baseline_template=baseline2, renderer=None,
                          user_text=user_text)
    out2 = asyncio.run(trial2.execute(comp_bound, {
        "examples": {"groups": G0_ROWS}, "exampleRefs": REFS}, requirements=copy.deepcopy(reqs)))
    assert not out2.ok, "计划输出不得覆盖有效绑定"
    assert any("绑定" in i.message for i in out2.issues), [i.message for i in out2.issues]
