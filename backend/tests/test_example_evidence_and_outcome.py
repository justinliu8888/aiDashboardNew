"""20261226 任务书（样例归属、澄清与验收器联合修复）三关测试。

A：共享来源解析（分章证据/互换矩阵/双入口修复）；
B：按状态与证据决定提问或完成（终答统一检查/真实歧义/回归保护）；
C：验收器拒绝错误证据（完整往返/单故障矩阵/锁与源）。
受控模型只替换供应商回复；来源判断、Agent 状态机、Store、POST 预览、
复核、Chrome 证据与最终判定全部走生产代码。
"""
from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path

import pytest

from tests.test_display_review import (  # noqa: F401
    RING_REQS, RING_ROWS, RING_TEXT,
    _candidate_output, _ring_candidate, make_g4_env, make_settings,
)
from tests.test_display_data_plan import G0_ROWS, PLAN, REFS  # noqa: F401
from tests.test_layout_clarification_replay import _split_rows_component  # noqa: F401
from app.services.example_provenance import (
    PROVENANCE_FIELD_AMBIGUOUS, PROVENANCE_FIELD_NO_EVIDENCE,
    PROVENANCE_QUOTE_NOT_IN_TEXT, PROVENANCE_SUBJECT_NOT_FOUND,
    PROVENANCE_VALUE_SUBJECT_MISMATCH, resolve_example_provenance,
)
from app.storage.sqlite_store import Store

#: 上一轮真实落盘隔离库（任务书 §0 只读来源）
ARCHIVE_DB = (Path(__file__).resolve().parents[2] / "验收证据" /
              "20261226-组件222布局误报修复b" / "real-run" / "isolated.db")
ARCHIVE_TRACE = "trace-85b82669fc494163"


def _send(env, msg, target="comp-a", mid="m"):
    import asyncio
    return asyncio.run(env["agent"].handle_message("rpt-display", "tester", {
        "message": msg, "clientMessageId": mid, "targetId": target}))


def _archive_text() -> str:
    assert ARCHIVE_DB.exists(), f"归档库缺失：{ARCHIVE_DB}"
    conn = sqlite3.connect(f"file:{ARCHIVE_DB}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=1")
    try:
        text, = conn.execute(
            "SELECT original_text FROM design_requests WHERE request_id ="
            " (SELECT request_id FROM trace_runs WHERE trace_id=?)",
            (ARCHIVE_TRACE,)).fetchone()
    finally:
        conn.close()
    assert len(text) == 1927
    return text


#: 归档原文的五行真实数据（数量在「圆环外部数据标注」章、颜色在「各状态颜色」章）
ARCHIVE_ROWS = [
    {"key": "normal", "label": "正常", "amount": 74, "color": "#CCFF75"},
    {"key": "fault", "label": "故障", "amount": 13, "color": "#FF595E"},
    {"key": "danger", "label": "危险", "amount": 3, "color": "#FFD58A"},
    {"key": "unknown", "label": "未知", "amount": 5, "color": "#D5E5F2"},
    {"key": "forbidden", "label": "禁止", "amount": 0, "color": "#000000"}]
ARCHIVE_PLAN = {
    "version": 1,
    "datasets": [{"id": "dsStatus", "source": "userExample", "rowKey": "key",
                  "fields": {"key": "string", "label": "string",
                             "amount": "integer", "color": "string"}}],
    "outputs": [{"slotId": "detail", "from": "dsStatus", "op": "project",
                 "fields": ["key", "label", "amount", "color"]}]}


# ===========================================================================
# A1：分章证据还原同一对象的数据；短引用与旧合法引用均成功
# ===========================================================================

def test_scattered_source_provenance():
    text = _archive_text()
    refs_short = {"dsStatus": {"messageId": "current", "quote": "正常：74 个"}}
    # 旧合法引用：从原文真实截取的连续多行片段（颜色章节）
    i0 = text.index("正常：亮黄绿色")
    line_start = text.rfind("\n", 0, i0) + 1
    i1 = text.index("黑色，#000000")
    line_end = text.index("\n", i1)
    long_quote = text[line_start:line_end]
    assert "故障：亮红色" in long_quote and "#D5E5F2" in long_quote
    refs_long = {"dsStatus": {"messageId": "current", "quote": long_quote}}
    # 1) 数量与颜色分处两章，五行逐字段归属成立（短引用）
    r = resolve_example_provenance(
        text, ARCHIVE_PLAN, {"dsStatus": copy.deepcopy(ARCHIVE_ROWS)}, refs_short,
        request_id="rq", client_message_id="cm")
    assert r.ok, [(p["path"], p["reason"]) for p in r.problems[:5]]
    fields = {(e.row_key, e.field) for e in r.evidence}
    assert fields == {(rk, f) for rk in ("正常", "故障", "危险", "未知", "禁止")
                      for f in ("amount", "color")}, "五行 amount+color 逐字段证据缺失"
    # 数量与颜色的证据块不同章（span 相距远）
    by = {}
    for e in r.evidence:
        by.setdefault((e.row_key, e.field), e.span[0])
    for rk in ("正常", "故障", "危险", "未知"):
        assert abs(by[(rk, "amount")] - by[(rk, "color")]) > 200, \
            f"{rk} 的数量与颜色证据应来自不同章节"
    # 0 行（禁止）同样有证据
    assert any(e.row_key == "禁止" and e.field == "amount" for e in r.evidence)

    # 2) 旧合法引用（长 quote）同样成功
    r2 = resolve_example_provenance(
        text, ARCHIVE_PLAN, {"dsStatus": copy.deepcopy(ARCHIVE_ROWS)}, refs_long,
        request_id="rq", client_message_id="cm")
    assert r2.ok, [(p["path"], p["reason"]) for p in r2.problems[:5]]

    # 3) 行序变化不依赖原文顺序
    shuffled = [ARCHIVE_ROWS[i] for i in (4, 2, 0, 3, 1)]
    r3 = resolve_example_provenance(
        text, ARCHIVE_PLAN, {"dsStatus": copy.deepcopy(shuffled)}, refs_short,
        request_id="rq", client_message_id="cm")
    assert r3.ok, [(p["path"], p["reason"]) for p in r3.problems[:5]]

    # 4) 多源同名：两个数据集都有「正常」——各自独立核对，不互相占用证据
    plan2 = {**ARCHIVE_PLAN, "datasets": [
        ARCHIVE_PLAN["datasets"][0],
        {**ARCHIVE_PLAN["datasets"][0], "id": "dsOther"}]}
    rows_b = [{"key": "n2", "label": "正常", "amount": 74, "color": "#CCFF75"}]
    r4 = resolve_example_provenance(
        text, plan2, {"dsStatus": copy.deepcopy(ARCHIVE_ROWS[:1]),
                      "dsOther": rows_b},
        {"dsStatus": refs_short["dsStatus"], "dsOther": refs_short["dsStatus"]},
        request_id="rq", client_message_id="cm")
    assert r4.ok, [(p["path"], p["reason"]) for p in r4.problems[:5]]

    # 5) 不同业务/字段/重复数值材料（非设备领域、行列不同、数值重复）
    text3 = "甲班产量 5，乙班产量 5，丙班产量 8。"
    plan3 = {"outputs": [{"slotId": "d"}], "datasets": [
        {"id": "dsClass", "source": "userExample", "rowKey": "team",
         "fields": {"team": "string", "output": "integer"}}]}
    rows3 = [{"team": "甲班", "output": 5}, {"team": "乙班", "output": 5},
             {"team": "丙班", "output": 8}]
    r5 = resolve_example_provenance(
        text3, plan3, {"dsClass": rows3},
        {"dsClass": {"messageId": "current", "quote": "甲班产量"}},
        request_id="rq", client_message_id="cm")
    assert r5.ok, [(p["path"], p["reason"]) for p in r5.problems[:5]]


# ===========================================================================
# A2：互换/伪造/错配矩阵——逐例具体原因与路径
# ===========================================================================

def _mismatch_case(rows_mutate, *, plan=None, text=None, refs=None):
    rows = copy.deepcopy(ARCHIVE_ROWS)
    rows_mutate(rows)
    if refs is None:
        refs = {"dsStatus": {"messageId": "current", "quote": "正常：74 个"}}
    return resolve_example_provenance(
        text or _archive_text(), plan or ARCHIVE_PLAN,
        {"dsStatus": rows}, refs,
        request_id="rq", client_message_id="cm")


def test_source_mismatch_matrix():
    def expect_fail(result, reason, path_tail=None):
        assert not result.ok, f"应拒绝却通过：{[(p['path'], p['reason']) for p in result.problems[:3]]}"
        hit = [p for p in result.problems
               if (reason is None or p["reason"] == reason)
               and (path_tail is None or path_tail in p["path"])]
        assert hit, f"缺 {reason}@{path_tail}：{[(p['path'], p['reason']) for p in result.problems[:5]]}"

    # 互换数量（正常↔故障）：分章材料下为「无共现依据」或「值-对象错配」，
    # 两者均精确指向 [0].amount 并拒绝
    expect_fail(_mismatch_case(lambda rows: rows.__setitem__(
        0, {**rows[0], "amount": 13})), None, "[0].amount")
    expect_fail(_mismatch_case(lambda rows: rows.__setitem__(
        1, {**rows[1], "amount": 74})), None, "[1].amount")
    # 只互换色号：正常行的 #FF595E 与「正常」无专属共现 → 拒绝（分章材料
    # 下报无共现依据，错误指向 [0].color）
    expect_fail(_mismatch_case(lambda rows: rows.__setitem__(
        0, {**rows[0], "color": "#FF595E"})), None, "[0].color")
    # 整对互换
    def swap_pair(rows):
        rows[0], rows[1] = {**rows[1], "key": rows[0]["key"], "label": rows[0]["label"]}, \
                           {**rows[0], "key": rows[1]["key"], "label": rows[1]["label"]}
    expect_fail(_mismatch_case(swap_pair), None, "[0]")
    # 同对象不同指标互换（同类型字段同段 → 歧义，不放行也不假装确定）
    r = resolve_example_provenance(
        "设备A高度 12 米，重量 30 吨。设备B高度 15 米，重量 28 吨。",
        {"outputs": [{"slotId": "d"}], "datasets": [
            {"id": "dsB", "source": "userExample", "rowKey": "name",
             "fields": {"name": "string", "height": "integer", "weight": "integer"}}]},
        {"dsB": [{"name": "设备A", "height": 30, "weight": 12},
                 {"name": "设备B", "height": 15, "weight": 28}]},
        {"dsB": {"messageId": "current", "quote": "设备A高度"}},
        request_id="rq", client_message_id="cm")
    expect_fail(r, PROVENANCE_FIELD_AMBIGUOUS)
    # 3 命中 13 / 0 命中色号或尺寸：词边界（危险行取 13 应无证据）
    expect_fail(_mismatch_case(lambda rows: rows.__setitem__(
        2, {**rows[2], "amount": 13})), None, "[2].amount")
    expect_fail(_mismatch_case(lambda rows: rows.__setitem__(
        4, {**rows[4], "amount": 10})), None, "[4].amount")
    # 伪造引用（quote 不在原文）
    r = _mismatch_case(lambda rows: None,
                       refs={"dsStatus": {"messageId": "current",
                                          "quote": "正常=74个,请确认"}})
    expect_fail(r, PROVENANCE_QUOTE_NOT_IN_TEXT, ".quote")
    # 错数据集（引用键未声明）
    r = resolve_example_provenance(
        _archive_text(), ARCHIVE_PLAN, {"dsStatus": copy.deepcopy(ARCHIVE_ROWS)},
        {"ghost": {"messageId": "current", "quote": "正常：74 个"}},
        request_id="rq", client_message_id="cm")
    assert not r.ok and any("未知数据集" in p["message"] for p in r.problems)
    # 跨请求/跨目标
    r = _mismatch_case(lambda rows: None,
                       refs={"dsStatus": {"messageId": "req-other", "quote": "正常：74 个"}})
    expect_fail(r, PROVENANCE_QUOTE_NOT_IN_TEXT, ".messageId")
    # 缺证据（值与对象在原文无共现：禁止行给 5）
    expect_fail(_mismatch_case(lambda rows: rows.__setitem__(
        4, {**rows[4], "amount": 5})), None, "[4].amount")
    # rowKey 绕过（label 指向原文不存在的对象）：行内其余字符串值（色号）
    # 可充当锚点，但业务字段全部无专属共现 → 仍整行拒绝（不产生有效归属）
    r = _mismatch_case(lambda rows: rows.__setitem__(0, {**rows[0], "label": "甲类"}))
    assert not r.ok, "rowKey 绕过（label=甲类）必须被拒"
    assert any("[0]" in p["path"] for p in r.problems), \
        [(p["path"], p["reason"]) for p in r.problems[:5]]
    # 锚点候选全部不在原文（含色号）→ 明确 SUBJECT_NOT_FOUND
    r2 = _mismatch_case(lambda rows: rows.__setitem__(
        0, {**rows[0], "label": "甲类", "color": "#FFFFFF"}))
    assert not r2.ok and any(p["reason"] == PROVENANCE_SUBJECT_NOT_FOUND
                             for p in r2.problems), \
        [(p["path"], p["reason"]) for p in r2.problems[:5]]
    # 缺引用
    r = _mismatch_case(lambda rows: None, refs={})
    assert not r.ok and any(p["reason"] == "EXAMPLE_FIELD_NO_EVIDENCE" or
                            "来源引用" in p["message"] for p in r.problems)


# ===========================================================================
# A3：双入口——来源错误定位到字段 → 修复 → 真实试做 → 复核 → 唯一草案
# ===========================================================================

def _swap_amount_candidate() -> dict:
    comp = json.loads(json.dumps(_ring_candidate(), ensure_ascii=False))
    for row in comp["custom"]["items"][2]["table"].get("columns", []):
        if not str(row.get("title") or "").strip():
            row["title"] = row.get("key", "列")
    return comp


@pytest.mark.parametrize("entry", ["tool", "direct"])
def test_source_repair_both_entries(tmp_path, monkeypatch, entry):
    env = make_g4_env(tmp_path / f"a3-{entry}", monkeypatch,
                      make_settings(tmp_path / f"a3-{entry}", 18999))
    env["settings"].round_model_budget = 8
    fake = env["fake"]
    # 坏候选：样例数值互换（正常 74 → 13）
    bad = _ring_candidate()
    bad_supply_rows = copy.deepcopy(RING_ROWS)
    bad_supply_rows[0]["amount"] = 13
    bad_payload = json.loads(_candidate_output(_ring_candidate()))
    bad_payload["supply"]["examples"]["groups"] = bad_supply_rows
    if entry == "tool":
        fake.scripted_turns.append({"tool_calls": [
            {"id": "t1", "name": "trial_component_change",
             "arguments": {"componentAfter": bad_payload["componentAfter"],
                           "supply": bad_payload["supply"],
                           "requirements": bad_payload["requirements"]}}]})
    else:
        fake.scripted_turns.append({"content": json.dumps(bad_payload, ensure_ascii=False)})
    # 修复候选 + 复核
    fake.scripted_turns.append({"content": _candidate_output(_ring_candidate())})
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        "omissions": []}, ensure_ascii=False)})
    result = _send(env, RING_TEXT, mid=f"a3-{entry}")
    assert result["status"] == "COMPLETED", (
        f"{entry}: {result['status']} {result.get('failure')}")
    assert (result.get("proposal") or {}).get("proposalId"), f"{entry}: 缺草案"

    # 下一轮观察能定位到具体字段（[0].amount 且带 reason）
    blob = json.dumps(fake.received_turns, ensure_ascii=False)
    assert "supply.examples.groups[0].amount" in blob, \
        f"{entry}: 下一轮观察未定位到具体字段路径"
    assert "EXAMPLE_FIELD_NO_EVIDENCE" in blob or "VALUE_SUBJECT_MISMATCH" in blob or \
        "无共现依据" in blob, f"{entry}: 反馈缺结构化原因"

    # 唯一草案修订（隔离库）
    store = Store(env["settings"].session_db_path)
    try:
        n, = store.conn.execute("SELECT count(*) FROM proposal_revisions").fetchone()
        assert n == 1, f"{entry}: 修订数 {n} ≠ 1"
    finally:
        store.close()


# ===========================================================================
# B1：失败生成不得以 reply 假完成/转嫁（第 14 轮受控回放）
# ===========================================================================

def _bad_supply_candidate() -> dict:
    payload = json.loads(_candidate_output(_ring_candidate()))
    payload["supply"]["examples"]["groups"][0]["amount"] = 13
    return payload


def test_failed_generation_cannot_finish_as_reply(tmp_path, monkeypatch):
    env = make_g4_env(tmp_path / "b1", monkeypatch, make_settings(tmp_path / "b1", 18999))
    env["settings"].round_model_budget = 8
    fake = env["fake"]
    # 1) 试做失败（样例互换）
    fake.scripted_turns.append({"content": json.dumps(_bad_supply_candidate(), ensure_ascii=False)})
    # 2) reply 假完成 + 转嫁（第 14 轮同构：要求用户提供内部 ID/quote/周期）
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "reply",
        "reply": "组件设计本身已就绪。请提供数据集标识、与原文完全一致的引用片段，"
                 "并确认统计周期（最近七天）后我再提交。"}, ensure_ascii=False)})
    # 3) 同义改写（无否定词、无 field、无 claims）再次 reply → 必须终止
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "reply",
        "reply": "设计已经完成，请您确认一下数据集 ID 与引用片段（语义相同，措辞不同）。"},
        ensure_ascii=False)})
    result = _send(env, RING_TEXT, mid="b1-fake")
    assert result["status"] == "FAILED", result["status"]
    assert (result.get("failure") or {}).get("code") == "GENERATION_UNFINISHED", \
        result.get("failure")
    failure = result.get("failure") or {}
    assert "未完成" in str(failure.get("reason") or failure.get("message") or ""), \
        "终态错误必须讲清未完成，不向用户索要内部格式"
    assert "数据集" not in str(failure.get("reason") or ""), \
        "终态错误不得向用户索要内部格式"
    # 零修订（失败无草案）
    store = Store(env["settings"].session_db_path)
    try:
        n, = store.conn.execute("SELECT count(*) FROM proposal_revisions").fetchone()
        assert n == 0, "失败轮次不得新增修订"
    finally:
        store.close()

    # 一次纠正后成功：退回（generation_feedback）→ 修复候选 → 复核 → 唯一草案
    env2 = make_g4_env(tmp_path / "b1-fix", monkeypatch,
                       make_settings(tmp_path / "b1-fix", 18999))
    env2["settings"].round_model_budget = 8
    fake2 = env2["fake"]
    fake2.scripted_turns.append({"content": json.dumps(_bad_supply_candidate(), ensure_ascii=False)})
    fake2.scripted_turns.append({"content": json.dumps({
        "kind": "reply", "reply": "设计已就绪，请提供数据集标识。"}, ensure_ascii=False)})
    fake2.scripted_turns.append({"content": _candidate_output(_split_rows_component())})
    fake2.scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        "omissions": []}, ensure_ascii=False)})
    result2 = _send(env2, RING_TEXT, mid="b1-fix")
    assert result2["status"] == "COMPLETED", result2.get("failure")
    assert (result2.get("proposal") or {}).get("proposalId")
    blob = json.dumps(fake2.received_turns, ensure_ascii=False)
    assert "generation_feedback" in blob and "lastTrialCode" in blob, \
        "退回反馈必须携带请求内状态（最近试做码/问题）"
    store2 = Store(env2["settings"].session_db_path)
    try:
        n2, = store2.conn.execute("SELECT count(*) FROM proposal_revisions").fetchone()
        assert n2 == 1
    finally:
        store2.close()


def test_budget_reply_exhaustion_keeps_failure(tmp_path, monkeypatch):
    """退回受预算约束：预算内反复 reply → 预算耗尽失败，无未复核草案。"""
    env = make_g4_env(tmp_path / "b1-budget", monkeypatch,
                      make_settings(tmp_path / "b1-budget", 18999))
    env["settings"].round_model_budget = 3
    fake = env["fake"]
    fake.scripted_turns.append({"content": json.dumps(_bad_supply_candidate(), ensure_ascii=False)})
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "reply", "reply": "已就绪，请提供数据集标识。"}, ensure_ascii=False)})
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "reply", "reply": "确认数据引用方式后即可完成。"}, ensure_ascii=False)})
    result = _send(env, RING_TEXT, mid="b1-budget")
    assert result["status"] in ("FAILED", "WAITING_CLARIFICATION"), result["status"]
    store = Store(env["settings"].session_db_path)
    try:
        n, = store.conn.execute("SELECT count(*) FROM proposal_revisions").fetchone()
        assert n == 0, "预算耗尽不得创建未复核草案"
    finally:
        store.close()


# ===========================================================================
# B2：澄清范围——实现降级内部纠正；真实歧义锚定放行并恢复
# ===========================================================================

def _fresh_gate(user_text: str, entity_ids=(), target=None):
    from app.services.clarification_gate import ClarificationGate
    return ClarificationGate(user_text, {}, target or {"type": "custom"},
                             entity_ids=entity_ids)


def _layout_overlap_issue():
    return {"code": "LAYOUT_OVERLAP", "path": "custom.items[2].layout",
            "containerPath": "custom", "grid": {"columns": 2, "rows": 2},
            "item": {"id": "item-table", "path": "custom.items[2]", "x": 1, "y": 0,
                     "w": 1, "h": 1},
            "conflicts": [{"id": "item-total", "path": "custom.items[1]", "x": 1,
                           "y": 0, "w": 1, "h": 1}],
            "hint": {"direction": "SUGGEST_MOVE_OR_SPLIT_ROWS",
                     "layout": {"x": 1, "y": 1, "w": 1, "h": 1}}}


def test_clarification_scope_and_recovery(tmp_path, monkeypatch):
    # 每个反例使用新 gate（无指纹污染）
    # 1) 未修复冲突后的降级问题（无实体锚定）→ 内部纠正
    g = _fresh_gate(RING_TEXT)
    g.observe_trial({"requirements": RING_REQS}, [_layout_overlap_issue()])
    fb = g.check({"kind": "clarification", "reason": "missing_information",
                  "question": {"text": "同列只允许放一个子项，要改为左右排列吗？",
                               "options": [{"value": "lr", "label": "改为左右排列"},
                                           {"value": "drop", "label": "放弃表格"}]},
                  "claims": []})
    assert fb is not None, "无实体锚定的降级问题被放行"
    assert any("repairable" in json.dumps(f, ensure_ascii=False) or
               "自行修复" in json.dumps(fb.get("issues") or [], ensure_ascii=False)
               for f in fb.get("facts") or [])

    # 2) 真同名对象歧义（确有两个真实目标 ID）→ 放行
    g2 = _fresh_gate(RING_TEXT, entity_ids={"comp-a", "comp-b"})
    g2.observe_trial({"requirements": RING_REQS}, [_layout_overlap_issue()])
    fb2 = g2.check({"kind": "clarification", "reason": "target_selection",
                    "question": {"field": "choice",
                                 "text": "有两个同名设备组件，无法确定您要改哪一个",
                                 "options": [{"value": "comp-a", "label": "状态概览"},
                                             {"value": "comp-b", "label": "对照B"}]},
                    "claims": []})
    assert fb2 is None, f"实体锚定的真实歧义被拦：{str(fb2)[:200]}"

    # 3) 原文出现过选项字样不等于用户需要二选一。
    g3 = _fresh_gate(RING_TEXT)
    g3.observe_trial({"requirements": RING_REQS}, [_layout_overlap_issue()])
    fb3 = g3.check({"kind": "clarification", "reason": "missing_information",
                    "question": {"text": "右侧顶部标题用哪个：设备总数 还是 明细合计？",
                                 "options": [{"value": "明细合计", "label": "明细合计"},
                                             {"value": "两环同向", "label": "两环同向"}]},
                    "claims": []})
    assert fb3 is not None, "无明确未决输入却因选项出现在原文中获准"
    other = _fresh_gate(RING_TEXT)
    other.observe_trial({"requirements": RING_REQS}, [_layout_overlap_issue()])
    assert other.check({
        "kind": "clarification", "reason": "missing_information",
        "question": {"text": "缺少数据来源", "field": "数据来源", "basis": {
            "kind": "missing_input", "field": "数据来源", "sourceQuote": "两环同向"}},
        "claims": [],
    }) is None

    # 4) 静态样例完整时凭空问周期 → 拒；样例不完整时不拦
    g4 = _fresh_gate(RING_TEXT)
    submission = {"componentAfter": {"displayDataPlan": PLAN},
                  "supply": {"examples": {"groups": G0_ROWS}}}
    g4.observe_trial(submission, [])
    assert not g4.static_examples_complete
    g4.observe_trial(submission, [], observation={"exampleSourcesVerified": True})
    assert g4.static_examples_complete is True
    fb4 = g4.check({"kind": "clarification", "reason": "missing_information",
                    "question": {"field": "period",
                                 "text": "数据统计周期是最近七天吗？",
                                 "options": [{"value": "7d", "label": "最近七天"},
                                             {"value": "30d", "label": "最近三十天"}]},
                    "claims": []})
    assert fb4 is not None, "静态样例齐全时的周期追问被放行"

    g5 = _fresh_gate(RING_TEXT)
    g5.observe_trial({"componentAfter": {"displayDataPlan": {"datasets": [
        {"id": "x", "source": "query"}]}}, "examples": {}}, [])
    fb5 = g5.check({"kind": "clarification", "reason": "missing_information",
                    "question": {"field": "timeWindow",
                                 "text": "需要查询哪个时间范围的数据？",
                                 "options": [{"value": "7d", "label": "最近七天"},
                                             {"value": "30d", "label": "最近三十天"}]},
                    "claims": []})
    assert fb5 is None, "真实时序查询（无样例）的周期提问被误拦"

    # 5) 普通咨询无草案可完成（B1 已覆盖回复路径；此处验证 gate 不影响）
    # 6) 真实歧义补答恢复走 request 级链路（复用 handle_message）
    env = make_g4_env(tmp_path / "b2-recover", monkeypatch,
                      make_settings(tmp_path / "b2-recover", 18999))
    env["settings"].round_model_budget = 10
    fake = env["fake"]
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "clarification", "reason": "target_selection",
        "question": {"field": "choice",
                     "text": "有两个同名设备组件，无法确定您要改哪一个",
                     "options": [{"value": "comp-a", "label": "状态概览"},
                                 {"value": "comp-b", "label": "对照B"}]}},
        ensure_ascii=False)})
    result = _send(env, RING_TEXT, mid="b2-q")
    assert result["status"] == "WAITING_CLARIFICATION"
    question = result.get("question") or {}
    assert question.get("questionId"), "缺 questionId（恢复链依赖）"
    fake.scripted_turns.append({"content": _candidate_output(_split_rows_component())})
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        "omissions": []}, ensure_ascii=False)})
    # 补答按恢复协议携带 clarification（questionId 关联原请求）
    import asyncio as _aio
    result2 = _aio.run(env["agent"].handle_message("rpt-display", "tester", {
        "message": "改「状态概览」那个", "clientMessageId": "b2-a", "targetId": "comp-a",
        "clarification": {"requestId": result.get("requestId"),
                          "questionId": question["questionId"],
                          "field": "choice",
                          "value": "comp-a"}}))
    assert result2["status"] == "COMPLETED", result2.get("failure")
    assert (result2.get("proposal") or {}).get("proposalId"), "补答后未恢复生成"
    assert result2.get("requestId") == result.get("requestId"), \
        "补答必须恢复同一 request（不可另开新请求）"
