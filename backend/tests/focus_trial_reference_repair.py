# -*- coding: utf-8 -*-
"""20261223 操作手册专项（G1–G3 试做纠错）：不注册正式 L1 清单的临时回归。

文件名无 test_ 前缀（focus_*），正式收集器（pytest tests）不爬取；显式按路径运行。

共同夹具：从已有合法 custom 组件构造圆环 ring / 文本 total(块 n) / 表格 rows 三个
子项，声明行集 deviceStatusRows(shape=table) 与数值 deviceCount，每个反例只改
描述的字段，使失败可归因。全部走真实 TrialService 与契约校验。
"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from app.services.component_contract import (component_diff_paths, display_targets,
                                             normalize_component, slot_references)
from tests.test_chat_streaming import server, _read_sse as _sse_read  # noqa: F401,E402
from app.services.trial_service import TrialService
from tests.test_component_capability_gaps import AlwaysOkRenderer

TARGET = "comp-focus"

DONUT_OPTIONS = {
    "series": [{"type": "pie", "name": "状态分布",
                "radius": ["55%", "80%"],
                "data": [{"name": "在线", "value": 12}, {"name": "离线", "value": 3}]}]}
TABLE = {"columns": [{"key": "name", "title": "设备", "type": "text"},
                     {"key": "status", "title": "状态", "type": "text"}],
         "rows": [{"name": "冷机A", "status": "在线"}, {"name": "冷机B", "status": "离线"}]}


def baseline_component() -> dict:
    """已有合法 custom 组件：ring(圆环)/total(文本,块 n)/rows(表格)。"""
    return {"id": TARGET, "title": "试做纠错基线", "type": "custom",
            "layout": {"x": 0, "y": 0, "w": 4, "h": 2},
            "custom": {"grid": {"columns": 2, "rows": 2, "gap": 8}, "padding": 4, "items": [
                {"id": "ring", "title": "设备状态", "type": "donut", "showTitle": True,
                 "layout": {"x": 0, "y": 0, "w": 1, "h": 1}, "options": copy.deepcopy(DONUT_OPTIONS)},
                {"id": "total", "title": "设备总数", "type": "text", "showTitle": True,
                 "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
                 "text": {"gap": 8, "overflow": "scroll", "style": {},
                          "blocks": [{"id": "n", "format": "plain",
                                      "content": "在线设备：{{slots.deviceCount}} 台", "style": {}}]}},
                {"id": "rows", "title": "状态明细", "type": "table", "showTitle": True,
                 "layout": {"x": 0, "y": 1, "w": 2, "h": 1}, "table": copy.deepcopy(TABLE)},
            ]}}


def baseline_template() -> dict:
    return {"title": "试做纠错", "accent": "#4272ff",
            "grid": {"preset": "4x3", "columns": 4, "rows": 3},
            "sections": [baseline_component()]}


SLOTS = [
    {"id": "deviceStatusRows", "label": "设备状态明细", "description": "", "shape": "table",
     "valueType": "rows", "required": False, "format": "text", "precision": 0,
     "unit": "", "persisted": True},
    {"id": "deviceCount", "label": "在线设备数", "description": "", "shape": "metric",
     "valueType": "number", "required": False, "format": "number", "precision": 0,
     "unit": "台", "persisted": True},
]


def candidate_with_refs(refs: list) -> dict:
    """合法新增双槽候选，仅 slotReferences 由用例给定（每个反例只改该字段）。"""
    comp = baseline_component()
    comp["dataSlots"] = copy.deepcopy(SLOTS)
    comp["slotReferences"] = copy.deepcopy(refs)
    return comp


GOOD_COUNT_REF = {"path": ["total"], "slot": "text:n", "slotId": "deviceCount",
                  "targetType": "text"}


def _focus_agent_env(env):
    """把 _make_env 环境的报表换成本专项基线（target=TARGET 的 custom 组件）。"""
    env["store"].create_report("rpt-focus", "试做纠错", "tester",
                               baseline_template(), "2026-12-23T09:00:00+08:00")
    return env


def _send_focus(env, msg, mid, target=TARGET):
    return asyncio.run(env["agent"].handle_message("rpt-focus", "tester", {
        "message": msg, "clientMessageId": mid, "targetId": target}))


def run_trial(env, candidate: dict, *, target: str = TARGET):
    svc = TrialService(env.store, report_id=env.report_id, session_id="s-focus",
                       request_id="req-focus", target_id=target, base_version=1,
                       user="tester", baseline_template=baseline_template(),
                       renderer=AlwaysOkRenderer())
    return asyncio.run(svc.execute(candidate))


def test_display_targets_fixture_sanity(env):
    """夹具自检：三个子项的可用位置键与数据角色符合手册描述。"""
    targets = display_targets(baseline_component())
    by_key = {t["key"]: t for t in targets}
    assert by_key[json.dumps([["ring"], "chart"], ensure_ascii=False)]["type"] == "donut"
    assert by_key[json.dumps([["total"], "text:n"], ensure_ascii=False)]["type"] == "text"
    assert by_key[json.dumps([["rows"], "table"], ensure_ascii=False)]["type"] == "table"
    refs = slot_references(candidate_with_refs([GOOD_COUNT_REF]))
    assert any(r.get("slotId") == "deviceCount" for r in refs), "文本块内嵌标记与显式引用合并"


def test_ref_different_actual_same_old_error(env):
    """G1-RED：同一槽 deviceStatusRows 分别传 ['missing']/chart 与 ['ring']/donut
    （错误都在 slotReferences[1]）。两条都必须拒绝，且**报告实际提交值不同**——
    旧代码两者都只回 (contract,'$','槽位展示位置已失效…当前可用…')，无法区分。"""
    actuals = []
    for bad in ({"path": ["missing"], "slot": "chart", "slotId": "deviceStatusRows",
                 "targetType": "table"},
                {"path": ["ring"], "slot": "donut", "slotId": "deviceStatusRows",
                 "targetType": "table"}):
        refs = [dict(GOOD_COUNT_REF), dict(bad)]
        outcome = run_trial(env, candidate_with_refs(refs))
        assert not outcome.ok, f"{bad} 必须拒绝"
        assert outcome.code == "CANDIDATE_INVALID"
        paths = [i.path for i in outcome.issues]
        assert any(p == "slotReferences[1]" for p in paths), \
            f"错误必须定位到 slotReferences[1]（实际 paths={paths}）"
        slot_ids = {getattr(i, "slotId", None) or (i.details or {}).get("slotId")
                    for i in outcome.issues if getattr(i, "details", None) is not None}
        assert "deviceStatusRows" in slot_ids, f"须携带槽位 ID：{slot_ids}"
        actuals.append([i.details.get("actual") for i in outcome.issues
                        if i.details and i.details.get("actual")])
    assert actuals[0] and actuals[1], "两条都必须回传 actual 提交值"
    assert actuals[0] != actuals[1], \
        f"两条 actual 必须可区分（旧代码同文案不可区分）：{actuals[0]} vs {actuals[1]}"
    # 可修正位置：含 ring/chart 与 rows/table，不含文本块位置；带总数与截断元数据
    sug = set()
    for i in outcome.issues:
        for s in (i.details or {}).get("suggestions") or []:
            sug.add((json.dumps(s["path"]), s["slot"], s["targetType"]))
    assert (json.dumps(["ring"]), "chart", "donut") in sug
    assert (json.dumps(["rows"]), "table", "table") in sug
    assert not any("text:n" in s[1] for s in sug), "行集槽不得推荐文本位置"
    details = [i.details for i in outcome.issues if i.details and i.details.get("suggestions") is not None]
    assert details and all("suggestionsTotal" in d for d in details), "须带建议总数"


# ---------------------------------------------------------------------------
# G1 其余三例：兼容与上限 / 畸形输入 / 结构字段定位
# ---------------------------------------------------------------------------

def test_ref_compatibility_and_limits(env):
    """行集→文本拒绝；已占用/无兼容给空列表+原因；过滤后再截断；合法圆环与
    表格引用均通过；数值→文本仍可用。"""
    from app.services.component_contract import compatible_display_positions, slot_contract_issues

    # ① 行集→文本：不兼容
    outcome = run_trial(env, candidate_with_refs(
        [GOOD_COUNT_REF, {"path": ["total"], "slot": "text:n", "slotId": "deviceStatusRows",
                          "targetType": "text"}]))
    assert not outcome.ok
    assert any(i.message == "文本只能引用数值或文本槽位" for i in outcome.issues), \
        [i.message for i in outcome.issues]

    # ② 兼容位置已被占用 → 空列表+占用原因（deviceCount 兼容位置只有 text:n，已被 ref0 占用）
    issues = slot_contract_issues(candidate_with_refs(
        [GOOD_COUNT_REF, {"path": ["rows"], "slot": "table", "slotId": "deviceCount",
                          "targetType": "table"}]))
    role = [i for i in issues if i["code"] == "ROLE_INCOMPATIBLE"]
    assert role, [i["code"] for i in issues]
    assert role[0]["suggestions"] == [] and role[0].get("suggestionsReason"), role[0]

    # ③ 无兼容目标（候选没有文本子项，数值槽无位置可去）→ POSITION_INVALID 建议空+原因
    comp_no_text = baseline_component()
    items = [i for i in comp_no_text["custom"]["items"] if i["id"] != "total"]
    comp_no_text["custom"]["items"] = items
    comp_no_text["dataSlots"] = copy.deepcopy(SLOTS)
    comp_no_text["slotReferences"] = [{"path": [], "slot": "text:n", "slotId": "deviceCount",
                                       "targetType": "text"}]
    issues = slot_contract_issues(comp_no_text)
    pos = [i for i in issues if i["code"] == "POSITION_INVALID"]
    assert pos and pos[0]["suggestions"] == [] and pos[0].get("suggestionsReason"), pos

    # ④ 过滤后再截断：9 个表格子项（兼容）+1 个文本（不兼容）→ 行集建议 total=9>8 截断
    many = baseline_component()
    children = [{"id": f"tbl-{i}", "title": f"明细{i}", "type": "table", "showTitle": True,
                 "layout": {"x": 0, "y": 0, "w": 1, "h": 1}, "table": copy.deepcopy(TABLE)}
                for i in range(9)]
    children.append({"id": "total2", "title": "文本", "type": "text", "showTitle": True,
                     "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                     "text": {"blocks": [{"id": "n2", "format": "plain", "content": "x", "style": {}}]}})
    many["custom"]["items"] = children
    many["dataSlots"] = copy.deepcopy(SLOTS)
    many["slotReferences"] = []
    issues = slot_contract_issues(many)
    pos = [i for i in issues if i["code"] == "POSITION_INVALID" and i.get("slotId") == "deviceStatusRows"]
    # deviceStatusRows 尚无引用 → 不产生 POSITION_INVALID；直接用推荐函数核对过滤/截断
    slot = next(s for s in SLOTS if s["id"] == "deviceStatusRows")
    suggestions, meta = compatible_display_positions(slot, many, set())
    assert meta["total"] == 9 and meta["truncated"] is True and len(suggestions) == 8, meta
    # 9 不兼容 + 1 兼容：数值槽在「9 表格 + 1 文本」候选上 → 建议仅文本、过滤 9
    count_slot = next(s for s in SLOTS if s["id"] == "deviceCount")
    suggestions, meta = compatible_display_positions(count_slot, many, set())
    assert meta["total"] == 1 and meta["filteredOut"] == 9 and meta["truncated"] is False, meta
    assert suggestions[0]["slot"].startswith("text:"), suggestions

    # ⑤ 合法圆环与表格引用均通过；数值→文本仍可用
    ok1 = run_trial(env, candidate_with_refs(
        [GOOD_COUNT_REF, {"path": ["ring"], "slot": "chart", "slotId": "deviceStatusRows",
                          "targetType": "donut"}]))
    assert ok1.ok, [(i.path, i.message) for i in ok1.issues]
    ok2 = run_trial(env, candidate_with_refs(
        [GOOD_COUNT_REF, {"path": ["rows"], "slot": "table", "slotId": "deviceStatusRows",
                          "targetType": "table"}]))
    assert ok2.ok, [(i.path, i.message) for i in ok2.issues]


def test_ref_invalid_shapes(env):
    """非对象引用、错误类型 path、未声明 slotId、嵌套同名叶子不同父路径——
    全部受控拒绝并定位原条目，不出现未捕获异常。"""
    # ① 非对象引用
    outcome = run_trial(env, candidate_with_refs(
        [GOOD_COUNT_REF, "chart"]))
    assert not outcome.ok and outcome.code == "CANDIDATE_INVALID"
    assert any(i.path == "slotReferences[1]" and "对象" in i.message for i in outcome.issues), \
        [(i.path, i.message) for i in outcome.issues]
    # ② 错误类型的 path（字符串而非数组）
    outcome = run_trial(env, candidate_with_refs(
        [GOOD_COUNT_REF, {"path": "ring", "slot": "chart", "slotId": "deviceStatusRows",
                          "targetType": "donut"}]))
    assert not outcome.ok and outcome.code == "CANDIDATE_INVALID"
    assert any("slotReferences[1].path" in i.path for i in outcome.issues), \
        [(i.path, i.message) for i in outcome.issues]
    # ③ 未声明的 slotId：定位原条目
    outcome = run_trial(env, candidate_with_refs(
        [GOOD_COUNT_REF, {"path": ["ring"], "slot": "chart", "slotId": "ghostRows",
                          "targetType": "donut"}]))
    assert not outcome.ok
    assert any(i.path == "slotReferences[1]" and "ghostRows" in i.message for i in outcome.issues), \
        [(i.path, i.message) for i in outcome.issues]
    # ④ 嵌套同名叶子不同父路径：两个文本子项的块都叫 n，标记定位必须到各自块
    comp = candidate_with_refs([])
    comp["custom"]["items"][1]["id"] = "total"
    extra = copy.deepcopy(comp["custom"]["items"][1])
    extra["id"] = "total2"
    extra["title"] = "另一个总数"
    extra["text"]["blocks"][0]["content"] = "错误标记：{{slots.ghostCount}}"
    comp["custom"]["items"].insert(2, extra)
    outcome = run_trial(env, comp)
    assert not outcome.ok  # ghostCount 未声明
    paths = [i.path for i in outcome.issues]
    assert any(p.startswith("custom.items[2].text.blocks[0].content") for p in paths), \
        f"内嵌标记必须定位到第二个子项的原始文本块（paths={paths}）"
    assert not any(p.startswith("custom.items[1]") and "ghost" in p for p in paths), \
        f"不得把同名叶子定位到第一个子项（paths={paths}）"


@pytest.mark.parametrize(("field", "value", "path", "code"), [
    (None, 42, "slotReferences", "REF_SHAPE_INVALID"),
    (None, {}, "slotReferences", "REF_SHAPE_INVALID"),
    ("path", 42, "slotReferences[1].path", "REF_PATH_MALFORMED"),
    ("path", "ring", "slotReferences[1].path", "REF_PATH_MALFORMED"),
    ("path", [{}], "slotReferences[1].path", "REF_PATH_MALFORMED"),
    ("slot", [], "slotReferences[1].slot", "REF_SHAPE_INVALID"),
    ("slotId", [], "slotReferences[1].slotId", "REF_SHAPE_INVALID"),
    ("slotId", {}, "slotReferences[1].slotId", "REF_SHAPE_INVALID"),
])
def test_malformed_references_stop_before_matching(env, field, value, path, code):
    valid = {"path": ["ring"], "slot": "chart", "slotId": "deviceStatusRows",
             "targetType": "donut"}
    comp = candidate_with_refs([GOOD_COUNT_REF, valid])
    if field is None:
        comp["slotReferences"] = value
    else:
        comp["slotReferences"][1][field] = value
        comp["slotReferences"].append(dict(valid, path=["missing"]))

    outcome = run_trial(env, comp)
    assert not outcome.ok and outcome.code == "CANDIDATE_INVALID"
    observed = [(i.path, i.details["code"]) for i in outcome.issues]
    expected = [(path, code)]
    if field is not None:
        expected.append(("slotReferences[2]", "POSITION_INVALID"))
    assert observed == expected  # 畸形项不再派生匹配问题，其他项保持原下标
    assert run_trial(env, candidate_with_refs([GOOD_COUNT_REF, valid])).ok


@pytest.mark.parametrize("slot_id", ["deviceStatusRows", "deviceCount"])
@pytest.mark.parametrize("wrong_target", [False, True])
def test_ref_suggestions_exclude_all_other_occupancy(slot_id, wrong_target):
    from app.services.component_contract import slot_contract_issues

    is_rows = slot_id == "deviceStatusRows"
    occupied = {"path": ["ring"], "slot": "chart", "slotId": "deviceStatusRows"}
    if wrong_target:
        bad_path, bad_slot = (["total"], "text:free") if is_rows else (["rows"], "table")
    else:
        bad_path, bad_slot = ["missing"], "chart"
    bad = {"path": bad_path, "slot": bad_slot, "slotId": slot_id}
    for refs in ([bad, occupied], [occupied, bad]):
        comp = candidate_with_refs(refs)
        # text:n 由内嵌标记占用；同组件的 text:free 未被占用。
        comp["custom"]["items"][1]["text"]["blocks"].append(
            {"id": "free", "format": "plain", "content": "待绑定", "style": {}})
        issue, = slot_contract_issues(comp)
        assert issue["path"] == f"slotReferences[{refs.index(bad)}]"
        assert issue["code"] == ("ROLE_INCOMPATIBLE" if wrong_target else "POSITION_INVALID")
        assert issue["suggestions"] == ([{"path": ["rows"], "slot": "table", "targetType": "table"}]
                                        if is_rows else
                                        [{"path": ["total"], "slot": "text:free", "targetType": "text"}])
        assert issue["suggestionsTotal"] == 1 and issue["suggestionsTruncated"] is False
        assert issue["suggestionsFilteredOut"] == 3
        fixed = copy.deepcopy(comp)
        fixed["slotReferences"][refs.index(bad)] = dict(issue["suggestions"][0], slotId=slot_id)
        assert slot_contract_issues(fixed) == []  # 推荐应可直接替换当前错误引用


def test_structure_field_issues(env):
    """unit/required/text.content/paddingLeft/lineHeight/空标题分别定位并给
    类型、合法键或范围；修正后（合法 blocks、lineHeight 1.5、非空标题、
    showTitle:false）通过。"""
    from app.services.component_contract import component_contract_issues

    def issues_of(mutate):
        comp = candidate_with_refs([GOOD_COUNT_REF])
        mutate(comp)
        return component_contract_issues(comp), comp

    # unit 类型错
    iss, _ = issues_of(lambda c: c["dataSlots"][0].__setitem__("unit", 123))
    hit = [i for i in iss if i["path"] == "dataSlots[0].unit"]
    assert hit and "字符串" in hit[0]["expected"], iss
    # required 类型错
    iss, _ = issues_of(lambda c: c["dataSlots"][0].__setitem__("required", "yes"))
    hit = [i for i in iss if i["path"] == "dataSlots[0].required"]
    assert hit and "布尔" in hit[0]["expected"], iss
    # text.content 类型错
    iss, _ = issues_of(lambda c: c["custom"]["items"][1]["text"]["blocks"][0].__setitem__("content", 123))
    assert any("content 必须是" in i["message"] and "blocks[0].content" in i["path"] for i in iss), iss
    # paddingLeft 非法键
    iss, _ = issues_of(lambda c: c["custom"]["items"][1]["text"]["blocks"][0]["style"].__setitem__("paddingLeft", 10))
    assert any("paddingLeft" in i["path"] and "不支持" in i["message"] for i in iss), iss
    # lineHeight 超范围
    iss, _ = issues_of(lambda c: c["custom"]["items"][1]["text"]["blocks"][0]["style"].__setitem__("lineHeight", 6))
    assert any("lineHeight" in i["path"] and "1–3" in i["message"] for i in iss), iss
    # 空标题（custom 子项）
    iss, _ = issues_of(lambda c: c["custom"]["items"][0].__setitem__("title", ""))
    assert any("title 必须是 1–60 字符" in i["message"] and "items[0].title" in i["path"] for i in iss), iss

    # 修正后通过：合法 blocks、lineHeight 1.5、非空标题、showTitle:false
    fixed = candidate_with_refs([GOOD_COUNT_REF])
    fixed["custom"]["items"][0]["title"] = "设备状态圆环"
    fixed["custom"]["items"][0]["showTitle"] = False
    fixed["custom"]["items"][1]["text"]["blocks"][0]["style"] = {"lineHeight": 1.5}
    outcome = run_trial(env, fixed)
    assert outcome.ok, [(i.path, i.message) for i in outcome.issues]


# ---------------------------------------------------------------------------
# G2：约束可读、反馈能改、失败可恢复
# ---------------------------------------------------------------------------

async def _read_constraints(env):
    """从真实 trial handler 读取 constraints 与契约示例（非测试重造）。"""
    from app.tools.component_tools import make_tool_handlers
    from app.storage.sqlite_store import Store as _S
    trial = TrialService(env.store, report_id=env.report_id, session_id="s-focus",
                         request_id="req-focus-cons", target_id=TARGET, base_version=1,
                         user="tester", baseline_template=baseline_template(),
                         renderer=AlwaysOkRenderer())
    round_ctx = {"reportId": env.report_id, "targetId": TARGET,
                 "baseVersion": 1, "user": "tester"}
    handlers = await make_tool_handlers(env.store, env.store, round_ctx,
                                        trial=trial, renderer=AlwaysOkRenderer())
    result = await handlers["read_current_component"]({"sections": ["constraints"]})
    assert result.ok, result.error_message
    return result.data


def test_constraints_example_validates(env):
    """约束与示例均从真实 handler 生成；示例经生产校验器验证为合法；
    源规则与模型可读说明一致（槽位字段/位置键/文本样式/supply 形状）。"""
    data = asyncio.run(_read_constraints(env))
    constraints = "\n".join(data["constraints"])
    for token in ("unit 必须是字符串", "required 必须是布尔值", "precision 为 0–6",
                  "text:<blockId>", "base 是生成基准", "1–60 字符"):
        assert token in constraints, f"模型可读说明缺「{token}」"
    example = data.get("contractExample")
    assert isinstance(example, dict), "handler 应回传经校验的契约示例"
    assert data.get("contractExampleIssues") == [], data["contractExampleIssues"]
    # 示例填入固定目标后走生产校验（独立再验一次，非仅信生成时标记）
    outcome = run_trial(env, example)
    assert outcome.ok, [(i.path, i.message) for i in outcome.issues]
    assert outcome.component_after["id"] == TARGET


def test_repair_from_actual_feedback(env, tmp_path, monkeypatch):
    """参数化两入口：先交错引用；假模型下一轮从实际 messages 读结构化问题，
    只依据 suggestions 修正并读回正确 path/slot/slotId；缺反馈时必须拒绝。"""
    from tests.test_react_workflow import _make_env, _send
    bad_ref = {"path": ["missing"], "slot": "chart", "slotId": "deviceStatusRows",
               "targetType": "table"}
    good_ref = GOOD_COUNT_REF  # deviceCount→text:n（交错：错在前、对在后）
    base = candidate_with_refs([bad_ref, good_ref])

    for mode in ("tool", "candidate"):
        (tmp_path / f"rf-{mode}").mkdir()
        env2 = _focus_agent_env(_make_env(tmp_path / f"rf-{mode}", monkeypatch))
        fake = env2["fake"]
        supply = {"paramsBySlot": {"deviceCount": {"base": 9}}}
        if mode == "tool":
            fake.scripted_turns.append({"tool_calls": [
                {"id": f"call-rf-{mode}", "name": "trial_component_change",
                 "arguments": {"componentAfter": base, "supply": supply}}]})
            fake.scripted_turns.append({"repairFromFeedback": {
                "requireText": "POSITION_INVALID", "slotId": "deviceStatusRows",
                "componentAfter": base, "supply": supply}})
        else:
            fake.scripted_turns.append({"content": json.dumps(
                {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "修正引用",
                 "componentAfter": base, "supply": supply})})
            fake.scripted_turns.append({"repairFromFeedback": {
                "requireText": "POSITION_INVALID", "slotId": "deviceStatusRows",
                "componentAfter": base, "supply": supply}})
        result = _send_focus(env2, "圆环用状态明细，文本用设备数", f"m-rf-{mode}")
        assert result["status"] == "COMPLETED", f"[{mode}] {result.get('failure')}"
        assert result.get("proposal") is not None, f"[{mode}] 修正后应产出待确认草案"
        proposal = env2["store"].get_proposal(result["proposal"]["proposalId"])
        revision = env2["store"].get_revision(proposal["proposal_id"],
                                              result["proposal"]["proposalRevision"])
        after = revision["component_after"]
        ref1 = after["slotReferences"][0]
        assert ref1["path"] == ["ring"] and ref1["slot"] == "chart" \
            and ref1["slotId"] == "deviceStatusRows", \
            f"[{mode}] 修正后的引用应从反馈建议读回：{ref1}"
        assert ref1["targetType"] == "donut"
        assert env2["store"].get_report("rpt-react")["current_version"] == 1, \
            f"[{mode}] 正式版本不变"
        # 反例：反馈缺 suggestions（SLOT_NOT_FOUND 不带建议）时，修复型假模型必须放弃
        (tmp_path / f"rf-{mode}-neg").mkdir()
        env3 = _focus_agent_env(_make_env(tmp_path / f"rf-{mode}-neg", monkeypatch))
        fake3 = env3["fake"]
        ghost_candidate = candidate_with_refs(
            [GOOD_COUNT_REF, {"path": ["ring"], "slot": "chart", "slotId": "ghostRows",
                              "targetType": "donut"}])
        if mode == "tool":
            fake3.scripted_turns.append({"tool_calls": [
                {"id": f"call-neg-{mode}", "name": "trial_component_change",
                 "arguments": {"componentAfter": ghost_candidate}}]})
        else:
            fake3.scripted_turns.append({"content": json.dumps(
                {"kind": "candidate", "reply": "x", "summary": "s",
                 "componentAfter": ghost_candidate})})
        fake3.scripted_turns.append({"repairFromFeedback": {
            "requireText": "POSITION_INVALID", "slotId": "ghostRows",
            "componentAfter": ghost_candidate}})
        result3 = _send_focus(env3, "引用一个不存在的槽位试试", f"m-rf-neg-{mode}")
        assert result3.get("proposal") is None, \
            f"[{mode}] 缺建议时不得产出成功候选（假模型应放弃）"


def test_failed_trial_keeps_prior_state(env, tmp_path, monkeypatch):
    """先有有效待确认草案；随后同目标提交错引用并让本轮失败；旧草案 ID/修订/
    内容/供数与正式版本逐项不变；非法候选未进入渲染器；失败后锁释放可再获草案。"""
    from tests.test_react_workflow import _make_env, _send

    class RecordingRenderer:
        """记录每次渲染的载荷模板（含目标组件定义），供「未进入渲染器」断言。"""

        def __init__(self):
            self.payloads = []
            self.inner = AlwaysOkRenderer()

        async def render(self, render_input, expected_input_hash=""):
            self.payloads.append(render_input.get("payload"))
            return await self.inner.render(render_input, expected_input_hash)

    (tmp_path / "ftp-a").mkdir()
    env2 = _make_env(tmp_path / "ftp-a", monkeypatch)
    # 换装记录渲染器（保持 fake 客户端不变；agent 每轮读取自身 renderer）
    recorder = RecordingRenderer()
    env2["agent"].renderer = recorder
    fake = env2["fake"]
    env2 = _focus_agent_env(env2)
    good_candidate = candidate_with_refs(
        [GOOD_COUNT_REF, {"path": ["ring"], "slot": "chart", "slotId": "deviceStatusRows",
                          "targetType": "donut"}])
    bad_candidate = candidate_with_refs(
        [GOOD_COUNT_REF, {"path": ["missing"], "slot": "chart", "slotId": "deviceStatusRows",
                          "targetType": "table"}])
    marker = json.dumps(bad_candidate["slotReferences"][1]["path"])  # 坏引用自身的路径
    def send_focus(msg, mid):
        return asyncio.run(env2["agent"].handle_message("rpt-focus", "tester", {
            "message": msg, "clientMessageId": mid, "targetId": TARGET}))

    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "v1",
         "componentAfter": good_candidate, "supply": {"paramsBySlot": {"deviceCount": {"base": 5}}}})})
    ok1 = send_focus("先出一版合法候选", "m-ftp-ok")
    assert ok1["status"] == "COMPLETED" and ok1.get("proposal") is not None, ok1.get("failure")
    draft_before = env2["store"].get_proposal(ok1["proposal"]["proposalId"])
    revision_before = env2["store"].get_revision(draft_before["proposal_id"],
                                                 draft_before["current_revision"])
    supply_before = env2["store"].get_supply(revision_before["supply_id"])
    version_before = env2["store"].get_report("rpt-focus")["current_version"]

    # 同目标同基线提交错引用：budget=1 → 本轮 FAILED（试做拒绝，未修正）
    env2["settings"].round_model_budget = 1
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "x", "summary": "坏引用",
         "componentAfter": bad_candidate})})
    bad_result = send_focus("再交一版坏引用", "m-ftp-bad")
    assert bad_result["status"] == "FAILED", bad_result
    assert "CANDIDATE_INVALID" in json.dumps(bad_result.get("failure"), ensure_ascii=False)

    draft_after = env2["store"].get_proposal(draft_before["proposal_id"])
    assert draft_after is not None and draft_after["status"] == "WAITING_CONFIRMATION"
    assert draft_after["current_revision"] == draft_before["current_revision"]
    revision_after = env2["store"].get_revision(draft_after["proposal_id"],
                                                draft_after["current_revision"])
    assert json.dumps(revision_after["component_after"], sort_keys=True) == \
        json.dumps(revision_before["component_after"], sort_keys=True), "旧草案内容逐字段不变"
    assert revision_after["supply_id"] == revision_before["supply_id"], "供数记录不变"
    assert env2["store"].get_supply(revision_after["supply_id"])["results"] == supply_before["results"]
    assert env2["store"].get_report("rpt-focus")["current_version"] == version_before, "正式版本不变"
    # 非法候选未进入渲染器
    dumped = [json.dumps(p, ensure_ascii=False) for p in recorder.payloads]
    assert all(marker not in d for d in dumped), \
        f"非法候选不得进入渲染器（payloads={len(dumped)}，含标记={[d[:200] for d in dumped if marker in d][:1]}）"
    # 失败后锁释放：新消息 ID 修正并再次获得待确认结果（不是自动应用）
    env2["settings"].round_model_budget = 4
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "修正",
         "componentAfter": good_candidate, "supply": {"paramsBySlot": {"deviceCount": {"base": 6}}}})})
    retry = send_focus("修正引用再来一版", "m-ftp-retry")
    assert retry["status"] == "COMPLETED" and retry.get("proposal") is not None, retry.get("failure")
    assert env2["store"].get_report("rpt-focus")["current_version"] == version_before, \
        "重试只产出待确认草案，不自动应用"


# ---------------------------------------------------------------------------
# G3：真实 loopback HTTP/SSE——失败试做的结构化诊断与历史 Trace 一致、原文不泄露
# ---------------------------------------------------------------------------

def test_trace_wire_and_readback(server, tmp_path):
    """真实本地 loopback HTTP/SSE + 临时 DB：试做前放入唯一占位标记（不能泄露
    的原文）与超长/畸形值；客户端收到失败试做事件且整轮仅一个 final；按
    traceId 从详情 API 读回同轮次的结构化问题，校对字段/计数/截断；事件与
    Trace 不含标记或整份候选。真实客户端流，不用 observer 回调代替。"""
    from tests.test_react_workflow import _m01_report  # noqa: F401（仅备用；造表用下方直接 POST）

    MARKER = "G3-PRIVATE-MARKER-9f3c1"
    template = {"title": f"试做纠错 {MARKER}", "accent": "#4272ff",
                "grid": {"preset": "4x3", "columns": 4, "rows": 3},
                "sections": [{"id": "comp-a", "title": "文本", "type": "text",
                              "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                              "text": {"blocks": [{"id": "n", "format": "plain",
                                                   "content": f"原文 {MARKER}", "style": {}}]}}]}
    resp = server.api("POST", "/api/reports", {"name": "G3Trace", "template": template})
    assert resp.status_code == 200, resp.text[:200]
    report_id = resp.json()["reportId"]
    long_key = "chart" + "x" * 300
    candidate = {"id": "comp-a", "title": "文本", "type": "line",
                 "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                 "options": {"xAxis": {"type": "category", "data": []},
                             "yAxis": {"type": "value"},
                             "series": [{"type": "line", "name": MARKER, "data": []}]},
                 "dataSlots": [{"id": "trendSlot", "label": "趋势", "description": "",
                                "shape": "line", "valueType": "rows", "required": False,
                                "format": "number", "precision": 1, "unit": "", "persisted": True}],
                 "slotReferences": [{"path": [], "slot": long_key, "slotId": "trendSlot",
                                     "targetType": "line"}]}
    server.api("POST", "/api/system/test-support/script-turns", {"turns": [
        {"toolCalls": [{"id": "call-g3", "name": "trial_component_change",
                        "arguments": {"componentAfter": candidate}}]},
        {"content": json.dumps({"kind": "reply", "reply": "收到反馈，本轮放弃。"})},
    ]})
    events, _ = _sse_read(server, report_id,
                          {"message": "改成趋势图", "clientMessageId": "m-g3",
                           "targetId": "comp-a"})
    stage_names = [((e.get("json") or {}).get("data") or {}).get("stage") for e in events]
    assert "tool_finished" in stage_names, stage_names
    assert sum(1 for e in events if e["event"] == "final") == 1, f"整轮仅一个 final：{stage_names}"
    failed = next(e for e in events if ((e.get("json") or {}).get("data") or {}).get("stage") == "tool_finished"
                  and (e["json"]["data"] or {}).get("status") == "failed")
    diag = (failed["json"]["data"] or {}).get("diagnostics")
    assert diag and diag["issues"], f"SSE 应携带结构化诊断：{json.dumps(failed['json']['data'], ensure_ascii=False)[:300]}"
    issue0 = diag["issues"][0]
    assert issue0["path"] == "slotReferences[0]" and issue0["slotId"] == "trendSlot"
    # 脱敏：超长畸形位置键只保留类型标记
    assert issue0["actual"]["slot"] == {"type": "str"}, issue0["actual"]
    trace_id = failed["json"]["traceId"]

    # 历史详情读回：同一轮次、同一字段路径与诊断
    detail = server.api("GET", f"/api/traces/{trace_id}?user=tester")
    assert detail.status_code == 200, detail.text[:200]
    run = detail.json()["run"]
    assert run["status"] == "completed", run
    d_events = detail.json()["events"]
    d_failed = [e for e in d_events if e["stage"] == "tool_finished" and (e.get("meta") or {}).get("diagnostics")]
    assert d_failed, "历史 Trace 应保留结构化诊断（白名单 meta）"
    meta_diag = d_failed[0]["meta"]["diagnostics"]
    assert meta_diag["issues"][0]["path"] == diag["issues"][0]["path"], "实时与历史字段路径一致"
    assert meta_diag["issues"][0]["actual"] == diag["issues"][0]["actual"], "实时与历史脱敏口径一致"
    # 泄露断言：事件流与 Trace 详情不含占位标记原文、不含整份候选
    stream_text = json.dumps(events, ensure_ascii=False)
    assert MARKER not in stream_text, "SSE 事件不得泄露占位标记原文"
    trace_text = json.dumps(detail.json(), ensure_ascii=False)
    assert MARKER not in trace_text, "Trace 详情不得泄露占位标记原文"
    assert '"slotReferences"' not in trace_text or len(trace_text) < 200000
    full_candidate_leak = json.dumps(candidate, ensure_ascii=False) in trace_text
    assert not full_candidate_leak, "整份候选不得入 Trace"
