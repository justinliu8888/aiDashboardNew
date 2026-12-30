"""20261227 组件222样例保真与复核六项修复（G1–G6）。

X = tests/test_component222_sample_integrity.py：
- 红灯反例：候选省略 plan/supply、复核自称 95 → 不得接受（G2/G3）
- G1：复核消息逐槽来源双入口一致
- G2：裁决层实际供数 vs 声明值的程序核对（35≠95 拒）
受控模型只替换供应商回复；试做、来源解析、裁决、持久化全部走生产代码。
"""
from __future__ import annotations

import copy
import json

import pytest

from tests.test_display_review import (  # noqa: F401
    RING_REQS, RING_ROWS, RING_TEXT,
    _candidate_output, _entry_observation, _entry_turn, _review_requests,
    _ring_candidate, make_g4_env, make_settings,
)
from tests.test_layout_clarification_replay import _split_rows_component  # noqa: F401
from app.storage.sqlite_store import Store


def _send(env, msg, target="comp-a", mid="m"):
    import asyncio
    return asyncio.run(env["agent"].handle_message("rpt-display", "tester", {
        "message": msg, "clientMessageId": mid, "targetId": target}))


def _review_pass(review_id: str = "PLACEHOLDER", evidence: str = "95") -> str:
    return json.dumps({
        "kind": "review", "reviewId": review_id,
        "findings": [{"requirementId": "req-total", "met": True, "evidence": evidence}],
        "omissions": []}, ensure_ascii=False)


def _bare_planless_candidate() -> dict:
    """红灯候选：保留环形结构但删除 displayDataPlan 与 supply（模拟值填充路径）。"""
    comp = json.loads(json.dumps(_ring_candidate(), ensure_ascii=False))
    comp.pop("displayDataPlan", None)
    for it in comp["custom"]["items"]:
        if it["id"] == "item-table":
            for col in it["table"]["columns"]:
                if not str(col.get("title") or "").strip():
                    col["title"] = col.get("key", "列")
    return comp


def _planless_payload() -> dict:
    payload = json.loads(_candidate_output(_ring_candidate()))
    payload["componentAfter"] = _bare_planless_candidate()
    payload.pop("supply", None)
    payload["requirements"] = copy.deepcopy(RING_REQS)
    return payload


def _revision_count(settings) -> int:
    store = Store(settings.session_db_path)
    try:
        n, = store.conn.execute("SELECT count(*) FROM proposal_revisions").fetchone()
        return n
    finally:
        store.close()


# ===========================================================================
# 红灯复现（G2/G3 目标缺陷）：候选省略 plan/supply、复核自称 95 → 不得接受
# ===========================================================================

@pytest.mark.parametrize("entry", ["tool", "direct"])
def test_missing_plan_cannot_pass_with_claimed_total(tmp_path, monkeypatch, entry):
    env = make_g4_env(tmp_path / f"red-{entry}", monkeypatch,
                      make_settings(tmp_path / f"red-{entry}", 18999))
    env["settings"].round_model_budget = 2
    fake = env["fake"]
    fake.scripted_turns.extend([_entry_turn(_planless_payload(), entry), {"content": _review_pass()}])
    result = _send(env, RING_TEXT, mid=f"red-{entry}")
    assert len(fake.received_turns) == 2
    messages = fake.received_turns[1]
    obs = _entry_observation(messages, entry, rejection="SAMPLE_SOURCE_REQUIRED")
    assert obs["code"] == "SAMPLE_SOURCE_REQUIRED"
    assert len(obs["issues"]) == 1
    issue = obs["issues"][0]
    assert (issue["stage"], issue["path"], issue["details"]["code"]) == (
        "plan", "$", "SAMPLE_SOURCE_REQUIRED")
    assert issue["details"]["signalRows"] == 3
    assert _review_requests(messages) == []
    assert result["status"] == "FAILED"
    assert result["failure"]["code"] == "SAMPLE_SOURCE_REQUIRED"
    assert result.get("proposal") is None
    assert _revision_count(env["settings"]) == 0


# ===========================================================================
# 裁决层单元反例：实际供数合计 35，模型声称 95 → 必须拒绝
# ===========================================================================

def _trial_with_rows(tmp_path, monkeypatch, user_text=RING_TEXT):
    from tests.test_display_review import make_env
    from app.services.trial_service import TrialService
    env = make_env(tmp_path, monkeypatch, None, make_settings(tmp_path, 18999))
    state = env["ws"].read_current("rpt-display", "tester")
    trial = TrialService(env["store"], report_id="rpt-display", session_id="s",
                         request_id="rq-35", target_id="comp-a", base_version=1,
                         user="tester", baseline_template=state["template"],
                         renderer=None, user_text=user_text)
    return trial, env


@pytest.mark.parametrize("expected", [95, 35], ids=["mismatch", "matched"])
def test_actual_35_review_says_95(tmp_path, monkeypatch, expected):
    """来源完全合法，只有要求值和实际派生值不符时裁决拒绝。"""
    quote = f"明细合计应为 {expected}"
    rows_quote = "正常 20 #CCFF75、故障 8 #FF595E、危险 4 #FFD58A、未知 2 #D5E5F2、禁止 1 #000000"
    trial, env = _trial_with_rows(tmp_path, monkeypatch, f"双环与明细：{rows_quote}。{quote}。")
    payload = json.loads(_candidate_output(_split_rows_component()))
    payload["supply"]["examples"]["groups"] = [
        {**row, "amount": amount} for row, amount in zip(RING_ROWS, (20, 8, 4, 2, 1), strict=True)]
    payload["supply"]["exampleRefs"]["groups"]["quote"] = rows_quote
    requirements = [{"id": "req-total", "source": {"quote": quote},
                     "target": {"path": "$"}, "expect": {"type": "derived", "value": expected},
                     "evidence": "none"}]
    outcome = asyncio_run(trial.execute(payload["componentAfter"], payload["supply"],
                                        requirements=requirements))
    assert (outcome.ok, outcome.code) == (True, "REVIEW_PENDING"), outcome.issues_as_dicts()
    review = trial.review_request_message()
    assert review["facts"]["declaredOutputs"]["total"] == 35
    assert review["supply"]["slotSources"]["total"]["simulated"] is False
    assert trial.trial.last_valid is None
    verdict = trial.adjudicate_review({
        "reviewId": review["reviewId"], "omissions": [],
        "findings": [{"requirementId": "req-total", "met": True, "evidence": str(expected)}],
    })
    if expected == 95:
        assert (verdict["ok"], verdict["code"]) == (False, "REQUIREMENTS_UNMET")
        assert verdict["unmet"] == [{"requirementId": "req-total",
                                    "path": "supply.results.total.value", "actual": 35, "expected": 95}]
        assert trial.trial.last_valid is None
    else:
        assert (verdict["ok"], verdict["code"]) == (True, "REVIEW_ACCEPTED")
        assert verdict["outcome"].observation["reviewProof"]["reviewId"] == review["reviewId"]
        assert trial.trial.last_valid.revision == outcome.trial_revision
    assert _revision_count(env["settings"]) == 0  # 裁决只推进试做副本，不归档草案。


def asyncio_run(coro):
    import asyncio
    return asyncio.run(coro)


# ===========================================================================
# G2b：部分模拟与过期凭据
# ===========================================================================

def test_partial_simulation_and_stale_proof(tmp_path, monkeypatch):
    """五行中部分行被模拟替换（同分类不同值/额外分类）→ 拒绝且原因含分类定位。"""
    trial, env = _trial_with_rows(tmp_path, monkeypatch)
    comp = _split_rows_component()
    # 混入一行模拟分类（设备温度），其余为原文行
    mixed_rows = [dict(r) for r in RING_ROWS]
    mixed_rows.append({"key": "temperature", "label": "温度", "amount": 7,
                       "color": "#88AA88"})
    supply_plan = {"examples": {"groups": mixed_rows},
                   "exampleRefs": {"groups": {"messageId": "current",
                                              "quote": "正常 74 #CCFF75"}}}
    requirements = [{"id": "req-rows",
                     "source": {"quote": "正常 74 #CCFF75、故障 13 #FF595E、"
                                          "危险 3 #FFD58A、未知 5 #D5E5F2、"
                                          "禁止 0 #000000"},
                     "target": {"path": "$"},
                     "expect": {"type": "data",
                                "rows": [{"label": r["label"], "amount": r["amount"]}
                                         for r in RING_ROWS]},
                     "evidence": "none"}]
    out = asyncio_run(trial.execute(comp, supply_plan, requirements=requirements))
    assert (out.ok, out.code) == (False, "SUPPLY_INVALID"), out.issues_as_dicts()
    first = out.issues_as_dicts()[0]
    assert (first["path"], first["details"]["code"]) == (
        "supply.examples.groups[5].key", "EXAMPLE_SUBJECT_NOT_IN_TEXT")
    assert trial.review_request_message() is None
    assert trial.trial.last_valid is None
    assert _revision_count(env["settings"]) == 0


# ===========================================================================
# G3b：重复无进展不产生新草案，旧草案与正式版本不动
# ===========================================================================

def test_no_progress_keeps_previous_draft(tmp_path, monkeypatch):
    """同义 reply 反复结束 → GENERATION_UNFINISHED；旧有效草案与版本不变。"""
    env = make_g4_env(tmp_path / "g3b", monkeypatch, make_settings(tmp_path / "g3b", 18999))
    env["settings"].round_model_budget = 8
    fake = env["fake"]
    # 先造一条旧有效草案
    fake.scripted_turns.append({"content": _candidate_output(_split_rows_component())})
    fake.scripted_turns.append({"content": _review_pass()})
    r1 = _send(env, RING_TEXT, mid="g3b-seed")
    assert r1["status"] == "COMPLETED"
    proposal_id = r1["proposal"]["proposalId"]
    assert r1["proposal"]["proposalRevision"] == 1
    previous = env["store"].get_proposal(proposal_id)
    old_revision = env["store"].get_revision(proposal_id, 1)
    assert previous["status"] == "WAITING_CONFIRMATION"
    assert old_revision["trial_receipt"]["reviewProof"]["status"] == "ACCEPTED"
    store = Store(env["settings"].session_db_path)
    try:
        rev_before, = store.conn.execute(
            "SELECT count(*) FROM proposal_revisions").fetchone()
        ver_before = store.conn.execute(
            "SELECT current_version FROM reports").fetchone()
    finally:
        store.close()
    # 第二轮：试做失败 → 同义 reply × 2 → 终止
    fake = env["fake"]
    bad = json.loads(_candidate_output(_ring_candidate()))
    bad["supply"]["examples"]["groups"][0]["amount"] = 13
    fake.scripted_turns.append({"content": json.dumps(bad, ensure_ascii=False)})
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "reply", "reply": "设计已经完成，请提供数据集标识。"}, ensure_ascii=False)})
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "reply", "reply": "设计已经完成，请提供数据集 ID 与引用片段。"},
        ensure_ascii=False)})
    r2 = _send(env, "继续调整布局", mid="g3b-fail")
    assert r2["status"] == "FAILED", r2["status"]
    assert r2["failure"]["code"] == "GENERATION_UNFINISHED"
    assert r2.get("proposal") is None
    # 旧草案仍在（未被删除/替换），正式版本不变，未新增修订
    store = Store(env["settings"].session_db_path)
    try:
        rev_after, = store.conn.execute(
            "SELECT count(*) FROM proposal_revisions").fetchone()
        ver_after = store.conn.execute(
            "SELECT current_version FROM reports").fetchone()
    finally:
        store.close()
    assert rev_after == rev_before, f"失败轮次新增了修订：{rev_before}→{rev_after}"
    assert ver_after == ver_before
    assert env["store"].get_proposal(proposal_id) == previous
    assert env["store"].get_revision(proposal_id, 1) == old_revision


# ===========================================================================
# G1：复核消息双入口携带相同含义的逐槽来源（fake.received_turns 验证）
# ===========================================================================

def _run_review_source_entry(tmp_path, monkeypatch, entry):
    env = make_g4_env(tmp_path, monkeypatch, make_settings(tmp_path, 18999, round_model_budget=2))
    payload = json.loads(_candidate_output(_split_rows_component()))
    fake = env["fake"]
    fake.scripted_turns.extend([_entry_turn(payload, entry), {"content": _review_pass()}])
    result = _send(env, RING_TEXT, mid=f"g1-{entry}")
    assert result["status"] == "COMPLETED", result.get("failure")
    assert len(fake.received_turns) == 2
    messages = fake.received_turns[1]
    requests = _review_requests(messages)
    assert len(requests) == 1
    review = requests[0]
    obs = _entry_observation(messages, entry)
    if entry == "tool":
        assert obs["code"] == "REVIEW_PENDING"
        assert obs["review"]["reviewId"] == review["reviewId"]
    assert review["status"] == "pending"
    assert review["candidateIdentity"]["targetId"] == "comp-a"
    proposal = result["proposal"]
    assert proposal["proposalRevision"] == 1
    assert env["store"].get_proposal(proposal["proposalId"])["status"] == "WAITING_CONFIRMATION"
    revision = env["store"].get_revision(proposal["proposalId"], 1)
    proof = revision["trial_receipt"]["reviewProof"]
    assert (proof["status"], proof["reviewId"]) == ("ACCEPTED", review["reviewId"])
    assert _revision_count(env["settings"]) == 1
    assert env["ws"].read_current("rpt-display", "tester")["version"] == 1
    return review


@pytest.mark.parametrize("entry", ["tool", "direct"])
def test_review_source_payload_both_entries(tmp_path, monkeypatch, entry):
    review = _run_review_source_entry(tmp_path, monkeypatch, entry)
    expected = {"detail": {"simulated": False, "shape": None, "rowsCount": 5},
                "detailVisible": {"simulated": False, "shape": None, "rowsCount": 4},
                "total": {"simulated": False, "shape": None, "rowsCount": None}}
    assert review["facts"]["supplySources"] == expected
    assert review["supply"] == {"slotSources": expected, "simulatedSlotCount": 0}
    assert review["facts"]["declaredOutputs"] == {
        "detail": {"rowsCount": 5}, "detailVisible": {"rowsCount": 4}, "total": 95}


def test_review_source_payload_entries_consistent(tmp_path, monkeypatch):
    reviews = [_run_review_source_entry(tmp_path / entry, monkeypatch, entry)
               for entry in ("tool", "direct")]
    tool, direct = reviews
    assert tool["reviewId"] != direct["reviewId"]
    for key in ("facts", "supply", "requirements", "candidateIdentity"):
        assert tool[key] == direct[key], key


# ===========================================================================
# G2c：样例作用域与模拟控制——多源同名分组、误拦负例
# ===========================================================================

def test_source_scope_and_simulation_controls(tmp_path, monkeypatch):
    """多源同名不按名字合并；纯样式修改和「只生成 N 行模拟」不触发样例义务。"""
    from app.services.example_provenance import detect_sample_signal

    # 1) 多源同名（两个数据集各有一个同名行但不同来源）→ 不合并，各自核对
    text = "正常：74 个。其他来源的正常：74 个。"
    plan = {"outputs": [{"slotId": "d1"}], "datasets": [
        {"id": "dsA", "source": "userExample", "rowKey": "label",
         "fields": {"label": "string", "amount": "integer"}},
        {"id": "dsB", "source": "userExample", "rowKey": "label",
         "fields": {"label": "string", "amount": "integer"}}]}
    rows_a = [{"label": "正常", "amount": 74}]
    rows_b = [{"label": "正常", "amount": 99}]  # 不同值——不能被名字合并
    refs = {"dsA": {"messageId": "current", "quote": "正常：74 个"},
            "dsB": {"messageId": "current", "quote": "正常：74 个"}}
    from app.services.example_provenance import resolve_example_provenance
    r = resolve_example_provenance(text, plan, {"dsA": rows_a, "dsB": rows_b}, refs,
                                   request_id="rq", client_message_id="cm")
    # 两个来源各自核对（第二个的值 99 在原文无对应 → 拒绝）
    assert not r.ok and any("[0].amount" in p["path"] and p["path"].startswith(
        "supply.examples.dsB") for p in r.problems), \
        [(p["path"], p["reason"]) for p in r.problems[:4]]

    # 2) 纯样式修改不触发样例信号
    assert not detect_sample_signal("标题改成蓝色。字体加粗。背景改深蓝。")
    # 3) 只要求生成 N 行模拟数不触发
    assert not detect_sample_signal("生成 5 行模拟数据即可。")
    # 4) 时间/百分比描述不触发
    assert not detect_sample_signal("统计时间 2024 年 1 月。占比约 65%。")


# ===========================================================================
# G3a：omissions 分路——内容错重提候选获新 reviewId，只缺证据则补证
# ===========================================================================

def test_omission_routes_repair_or_evidence(tmp_path, monkeypatch):
    """真实待复核含模拟槽：撤销资格，旧 ID 不可放行，修复供数后才归档。"""
    env = make_g4_env(tmp_path, monkeypatch, make_settings(tmp_path, 18999, round_model_budget=5))
    before = env["ws"].read_current("rpt-display", "tester")
    good = json.loads(_candidate_output(_split_rows_component()))
    comp = good["componentAfter"]
    comp["dataSlots"].append({**comp["dataSlots"][2], "id": "center", "label": "圆心合计"})
    total = comp["custom"]["items"][1]
    total["text"]["blocks"].append({**total["text"]["blocks"][0], "id": "tb-center",
                                     "content": "圆心合计 {{slots.center}} 台"})
    comp["slotReferences"].append({**comp["slotReferences"][2], "slot": "text:tb-center", "slotId": "center"})
    good["requirements"][0]["target"]["slotId"] = "total"
    bad = copy.deepcopy(good)
    comp["displayDataPlan"]["outputs"].append({**comp["displayDataPlan"]["outputs"][2], "slotId": "center"})
    omission = {"quote": "圆心和右侧显示明细合计", "suggest": "圆心改用同一份明细合计"}
    review = json.loads(_review_pass())
    review["omissions"] = [omission]
    fake = env["fake"]
    fake.scripted_turns.extend([_entry_turn(bad, "direct"), {"content": json.dumps(review)},
                                {"content": _review_pass("FIRST-REVIEW-ID")},
                                _entry_turn(good, "direct"), {"content": _review_pass()}])
    result = _send(env, RING_TEXT, mid="g3a-omission")
    turns = fake.received_turns
    assert len(turns) == 5, result
    first, = _review_requests(turns[1])
    assert first["supply"]["simulatedSlotCount"] == 1
    assert first["supply"]["slotSources"]["center"]["simulated"] is True
    assert _review_requests(turns[2]) == _review_requests(turns[3]) == []
    assert fake.first_review_id == first["reviewId"]  # stale submission uses the actual revoked ID
    feedback = json.loads(turns[2][-1]["content"])
    assert turns[2][-1]["role"] == "user"
    assert feedback["kind"] == "generation_feedback"
    assert feedback["state"] == {"simulatedSlots": ["center"], "omissions": [omission]}
    assert turns[3][-1]["content"].startswith("复核裁决（REVIEW_STALE）：没有待定复核对象")
    fresh, = _review_requests(turns[4])
    assert fresh["reviewId"] != first["reviewId"]
    assert fresh["candidateIdentity"]["componentHash"] != first["candidateIdentity"]["componentHash"]
    assert fresh["candidateIdentity"]["supplyHash"] != first["candidateIdentity"]["supplyHash"]
    assert fresh["supply"]["simulatedSlotCount"] == 0
    assert fresh["facts"]["declaredOutputs"]["center"] == 95
    assert result["status"] == "COMPLETED", result.get("failure")
    proposal = result["proposal"]
    assert proposal["proposalRevision"] == 1
    assert env["store"].get_proposal(proposal["proposalId"])["status"] == "WAITING_CONFIRMATION"
    record = env["store"].get_revision(proposal["proposalId"], 1)
    proof = record["trial_receipt"]["reviewProof"]
    assert (proof["status"], proof["reviewId"]) == ("ACCEPTED", fresh["reviewId"])
    assert _revision_count(env["settings"]) == 1
    current = env["ws"].read_current("rpt-display", "tester")
    assert (current["version"], current["template"]) == (before["version"], before["template"])


# ===========================================================================
# G5b：编辑请求不得以普通咨询终态结束（有生成需求时）
# ===========================================================================

def test_edit_cannot_end_as_consultation(tmp_path, monkeypatch):
    """编辑请求（含明确样式变更）+ 模型只回咨询文字 → 不落 COMPLETED 零修订。"""
    env = make_g4_env(tmp_path / "g5b", monkeypatch, make_settings(tmp_path / "g5b", 18999))
    env["settings"].round_model_budget = 4
    fake = env["fake"]
    # 轮 1：模型对编辑请求只给咨询答复（无 candidate/工具/供数尝试）
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "reply", "reply": "关于边框样式的说明如下：支持 borderStyle.color 配置。"
                                  "如需进一步调整请告知。"}, ensure_ascii=False)})
    result = _send(env, "把第三张表的边框改成红色", mid="g5b-consult")
    # 首轮只有 reply、尚无试做：保留现有咨询分流，不据此证明编辑完成。
    assert result["status"] == "COMPLETED"
    assert result.get("proposal") is None
    assert _revision_count(env["settings"]) == 0, "纯咨询不得产生修订"
    # 轮 2：独立环境同一编辑请求 → 模型给出 candidate → 走完整复核链
    env2 = make_g4_env(tmp_path / "g5b-2", monkeypatch, make_settings(tmp_path / "g5b-2", 18999))
    env2["settings"].round_model_budget = 4
    env2["fake"].scripted_turns.append({"content": _candidate_output(_split_rows_component())})
    env2["fake"].scripted_turns.append({"content": _review_pass()})
    # 轮 2 用含样例原文的编辑请求（样例归属核对通过）——编辑请求非纯咨询
    r2 = _send(env2, RING_TEXT, mid="g5b-candidate")
    assert r2["status"] == "COMPLETED", r2.get("failure")
    proposal = r2["proposal"]
    assert proposal["proposalRevision"] == 1
    review, = _review_requests(env2["fake"].received_turns[1])
    assert env2["store"].get_proposal(proposal["proposalId"])["status"] == "WAITING_CONFIRMATION"
    proof = env2["store"].get_revision(proposal["proposalId"], 1)["trial_receipt"]["reviewProof"]
    assert (proof["status"], proof["reviewId"]) == ("ACCEPTED", review["reviewId"])
    assert _revision_count(env2["settings"]) == 1
