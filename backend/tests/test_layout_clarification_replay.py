"""20261226 任务书三关：A 布局结构化反馈、B 误报澄清拦截、C 验收器。

受控模型只替换供应商回复；gate、契约校验器、试做、持久化、预览路由与
验收判据全部走生产代码。T=tests/test_layout_clarification_replay.py。
"""
from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path

import pytest

from tests.test_display_review import (  # noqa: F401  复用既有夹具
    RING_REQS, RING_ROWS, RING_TEXT,
    _candidate_output, _review_requests, _ring_candidate, make_g4_env, make_settings,
)
from app.storage.sqlite_store import Store


def _send(env, msg, target="comp-a", mid="m"):
    import asyncio
    return asyncio.run(env["agent"].handle_message("rpt-display", "tester", {
        "message": msg, "clientMessageId": mid, "targetId": target}))


# ---------------------------------------------------------------------------
# 夹具：custom 容器候选（与 16 轮真实故障同构的 2×2 内网格）
# ---------------------------------------------------------------------------

def _fix_table_titles(comp: dict) -> dict:
    """G4 历史夹具的表格列标题为空串——真渲染契约拒绝（SKIPPED 桩从不暴露）。
    真渲染分支（C1）需要合法标题；悬停验收需要 pie 的 tooltip 组件（原文
    要求悬停显示名称/数量，未配置 tooltip 组件时 ECharts 不出提示）。"""
    for it in comp["custom"]["items"]:
        if it["id"] == "item-table":
            for col in it["table"]["columns"]:
                if not str(col.get("title") or "").strip():
                    col["title"] = col.get("key", "列")
        if it["id"] == "item-rings" and isinstance(it.get("options"), dict):
            it["options"].setdefault("tooltip", {"show": True, "trigger": "item",
                                                 "formatter": "{b}: {c}（{d}%）"})
    return comp


def _overlap_component() -> dict:
    """负例：item-table 移到 y=0 与 item-total 相交（复验报告同构）。"""
    comp = json.loads(json.dumps(_ring_candidate(), ensure_ascii=False))
    items = comp["custom"]["items"]
    for it in items:
        if it["id"] == "item-table":
            it["layout"] = {"x": 1, "y": 0, "w": 1, "h": 1}
    return _fix_table_titles(comp)


def _split_rows_component() -> dict:
    """正例：同列分行（y=1），贴边合法。"""
    comp = json.loads(json.dumps(_ring_candidate(), ensure_ascii=False))
    items = comp["custom"]["items"]
    for it in items:
        if it["id"] == "item-table":
            it["layout"] = {"x": 1, "y": 1, "w": 1, "h": 1}
    return _fix_table_titles(comp)


def _review_pass(review_id: str = "PLACEHOLDER") -> str:
    return json.dumps({
        "kind": "review", "reviewId": review_id,
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        "omissions": []}, ensure_ascii=False)


# ===========================================================================
# A1：布局诊断——相交/贴边/越界/嵌套不同父/跨行/不同网格/满格，双入口一致
# ===========================================================================

def _grid_comp(grid: dict, rects: list[tuple[str, dict]], extra: dict | None = None) -> dict:
    items = []
    for i, (ident, rect) in enumerate(rects):
        item = {"id": ident, "title": f"子项{i}", "type": "text", "layout": rect,
                "text": {"blocks": [{"id": f"b{i}", "content": "x", "format": "plain"}]}}
        items.append(item)
    comp = {"id": "c", "type": "custom", "title": "容器",
            "custom": {"grid": grid, "items": items}}
    if extra:
        comp["custom"].update(extra)
    return comp


def test_layout_diagnostics(tmp_path, monkeypatch):
    import sys
    sys.path.insert(0, ".")
    from app.services.component_contract import (
        LAYOUT_INVALID_SIZE, LAYOUT_NON_INTEGER, LAYOUT_OUT_OF_BOUNDS, LAYOUT_OVERLAP,
        _custom_structure_issues, structure_field_issues, validate_component_changes_structured,
    )

    # 1) 相交：双方身份+坐标+网格精确（16 轮故障同构）
    comp = _grid_comp({"columns": 2, "rows": 2}, [
        ("a", {"x": 1, "y": 0, "w": 1, "h": 1}),
        ("b", {"x": 1, "y": 0, "w": 1, "h": 1})])
    issues = _custom_structure_issues(comp["custom"])
    ov = [i for i in issues if i["code"] == LAYOUT_OVERLAP]
    assert len(ov) == 1, issues
    i = ov[0]
    assert i["path"] == "custom.items[1].layout"
    assert i["containerPath"] == "custom"
    assert i["grid"] == {"columns": 2, "rows": 2}
    assert i["item"]["id"] == "b" and i["item"]["x"] == 1 and i["item"]["y"] == 0
    assert i["conflicts"] and i["conflicts"][0]["id"] == "a"
    assert i["item"]["path"] == "custom.items[1]" and i["conflicts"][0]["path"] == "custom.items[0]"
    assert i["hint"] and i["hint"]["direction"].startswith("SUGGEST_")
    # 建议坐标经同一检查验证：按 hint 移动后无问题
    hint_layout = i["hint"].get("layout")
    if hint_layout:
        comp["custom"]["items"][1]["layout"] = dict(hint_layout)
        assert not [x for x in _custom_structure_issues(comp["custom"])
                    if x["code"].startswith("LAYOUT_")], "hint 坐标自身必须合法"

    # 2) 贴边合法（半开矩形）：同列 y=0 与 y=1 相邻不算相交
    comp = _grid_comp({"columns": 2, "rows": 2}, [
        ("a", {"x": 1, "y": 0, "w": 1, "h": 1}),
        ("b", {"x": 1, "y": 1, "w": 1, "h": 1})])
    assert _custom_structure_issues(comp["custom"]) == []

    # 3) 越界 vs 尺寸非法 vs 非整数：子类型区分
    comp = _grid_comp({"columns": 2, "rows": 2}, [
        ("a", {"x": 1, "y": 1, "w": 2, "h": 1})])
    assert _custom_structure_issues(comp["custom"])[0]["code"] == LAYOUT_OUT_OF_BOUNDS
    comp = _grid_comp({"columns": 2, "rows": 2}, [
        ("a", {"x": 0, "y": 0, "w": 0, "h": 1})])
    assert _custom_structure_issues(comp["custom"])[0]["code"] == LAYOUT_INVALID_SIZE
    comp = _grid_comp({"columns": 2, "rows": 2}, [
        ("a", {"x": 0, "y": 0, "w": 1.5, "h": 1})])
    assert _custom_structure_issues(comp["custom"])[0]["code"] == LAYOUT_NON_INTEGER

    # 4) 嵌套只比同一容器内兄弟，路径带完整祖先，不同父不互比
    comp = {"id": "c", "type": "custom", "title": "根", "custom": {
        "grid": {"columns": 2, "rows": 1},
        "items": [
            {"id": "left", "title": "左", "type": "custom",
             "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
             "custom": {"grid": {"columns": 1, "rows": 2}, "items": [
                 {"id": "n1", "title": "n1", "type": "text",
                  "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                  "text": {"blocks": [{"id": "b1", "content": "x", "format": "plain"}]}},
                 {"id": "n2", "title": "n2", "type": "text",
                  "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                  "text": {"blocks": [{"id": "b2", "content": "x", "format": "plain"}]}}]}},
            {"id": "right", "title": "右", "type": "text",
             "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
             "text": {"blocks": [{"id": "b3", "content": "x", "format": "plain"}]}}]}}
    issues = _custom_structure_issues(comp["custom"])
    ov = [i for i in issues if i["code"] == LAYOUT_OVERLAP]
    assert len(ov) == 1 and ov[0]["containerPath"] == "custom.items[0].custom"
    assert ov[0]["path"] == "custom.items[0].custom.items[1].layout"

    # 5) 跨行合法：h=2 跨满两行、左列独占
    comp = _grid_comp({"columns": 2, "rows": 2}, [
        ("a", {"x": 0, "y": 0, "w": 1, "h": 2}),
        ("b", {"x": 1, "y": 0, "w": 1, "h": 1}),
        ("c2", {"x": 1, "y": 1, "w": 1, "h": 1})])
    assert _custom_structure_issues(comp["custom"]) == []

    # 6) 真无空位（3×1 已满：a 占 x0-2、c 占 x2-3，b 相交后无处可移）→
    #    建议 EXPAND 方向、不捏造可行坐标；12×1 有空位时给 SUGGEST_MOVE
    comp = _grid_comp({"columns": 3, "rows": 1}, [
        ("a", {"x": 0, "y": 0, "w": 2, "h": 1}),
        ("b", {"x": 0, "y": 0, "w": 1, "h": 1}),
        ("c2", {"x": 2, "y": 0, "w": 1, "h": 1})])
    issues = _custom_structure_issues(comp["custom"])
    ov = [i for i in issues if i["code"] == LAYOUT_OVERLAP]
    assert len(ov) == 1
    assert ov[0]["hint"]["direction"] == "SUGGEST_EXPAND_GRID_OR_CONFIRM_WITH_USER"
    assert ov[0]["hint"]["layout"] is None
    comp = _grid_comp({"columns": 12, "rows": 1}, [
        ("a", {"x": 0, "y": 0, "w": 6, "h": 1}),
        ("b", {"x": 3, "y": 0, "w": 6, "h": 1})])
    ov = [i for i in _custom_structure_issues(comp["custom"]) if i["code"] == LAYOUT_OVERLAP]
    assert len(ov) == 1 and ov[0]["hint"]["direction"] == "SUGGEST_MOVE"

    # 7) 真满格网格：2×2 四格已放满，第五项 e 与 a 相撞后无处可移 → EXPAND
    comp = _grid_comp({"columns": 2, "rows": 2}, [
        ("a", {"x": 0, "y": 0, "w": 1, "h": 1}),
        ("b", {"x": 1, "y": 0, "w": 1, "h": 1}),
        ("c2", {"x": 0, "y": 1, "w": 1, "h": 1}),
        ("d", {"x": 1, "y": 1, "w": 1, "h": 1}),
        ("e", {"x": 0, "y": 0, "w": 1, "h": 1})])
    issues = _custom_structure_issues(comp["custom"])
    ov = [i for i in issues if i["code"] == LAYOUT_OVERLAP]
    assert len(ov) == 1 and ov[0]["hint"]["direction"].startswith("SUGGEST_EXPAND")

    # 8) 变更校验与完整定义校验同口径（结构化 issue 一致）
    before = {"id": "x", "type": "custom", "title": "基线", "custom": {
        "grid": {"columns": 2, "rows": 2}, "items": [
            {"id": "a", "title": "a", "type": "text",
             "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
             "text": {"blocks": [{"id": "b0", "content": "x", "format": "plain"}]}}]}}
    after = copy.deepcopy(before)
    after["custom"]["items"].append(
        {"id": "b", "title": "b", "type": "text", "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
         "text": {"blocks": [{"id": "b1", "content": "y", "format": "plain"}]}})
    errors, diff, cissues = validate_component_changes_structured(before, after)
    lay = [i for i in cissues if i["code"] == LAYOUT_OVERLAP]
    assert len(lay) == 1
    direct = [i for i in structure_field_issues(after) if i["code"] == LAYOUT_OVERLAP]
    assert [(i["code"], i["path"]) for i in lay] == [(i["code"], i["path"]) for i in direct]
    assert not errors or all("相交" in e for e in errors)


# ===========================================================================
# A2：结构化反馈真实送达下一轮模型（工具与直接候选双入口）
# ===========================================================================

@pytest.mark.parametrize("entry", ["tool", "direct"])
def test_layout_feedback_reaches_model(tmp_path, monkeypatch, entry):
    env = make_g4_env(tmp_path / entry, monkeypatch, make_settings(tmp_path / entry, 18999))
    env["settings"].round_model_budget = 6
    fake = env["fake"]
    if entry == "tool":
        fake.scripted_turns.append({"tool_calls": [
            {"id": "t1", "name": "trial_component_change",
             "arguments": {"componentAfter": _overlap_component(),
                           "requirements": RING_REQS}}]})
    else:
        fake.scripted_turns.append({"content": _candidate_output(_overlap_component())})
    # 模型修正后重提交合法候选 → 复核通过
    fake.scripted_turns.append({"content": _candidate_output(_split_rows_component())})
    fake.scripted_turns.append({"content": _review_pass()})
    result = _send(env, RING_TEXT, mid=f"layout-{entry}")
    assert result["status"] == "COMPLETED", result.get("failure")

    # 下一轮模型真实入参必须包含结构化布局事实（双方坐标/网格/hint）
    feedback_blob = None
    for turn in fake.received_turns:
        for m in turn:
            if m.get("role") in ("user", "tool") and "LAYOUT_OVERLAP" in str(m.get("content")):
                feedback_blob = str(m["content"])
    assert feedback_blob, f"{entry} 入口的下一轮模型入参缺 LAYOUT_OVERLAP 结构化反馈"
    fb = json.loads(feedback_blob[feedback_blob.index("{"):]) \
        if feedback_blob.strip().startswith("试做") else json.loads(feedback_blob)
    issues = fb.get("issues") if isinstance(fb, dict) else None
    assert issues, f"{entry} 反馈无 issues 列表"
    lay = [i for i in issues if (i.get("details") or i).get("code") == "LAYOUT_OVERLAP"]
    assert lay, f"{entry} 反馈缺 LAYOUT_OVERLAP issue"
    d = (lay[0].get("details") or lay[0])
    assert d.get("item", {}).get("id") or d.get("item"), f"{entry} 反馈缺当前项身份"
    assert d.get("conflicts"), f"{entry} 反馈缺冲突对方"
    assert d.get("grid"), f"{entry} 反馈缺网格行列"
    assert d.get("hint"), f"{entry} 反馈缺合法调整方向"


# ===========================================================================
# B1：可修复布局冲突不得转成用户问题（真实聊天入口，两入口序列）
# ===========================================================================

@pytest.mark.parametrize("entry", ["tool", "direct"])
def test_repairable_layout_does_not_ask_user(tmp_path, monkeypatch, entry):
    env = make_g4_env(tmp_path / f"b1-{entry}", monkeypatch,
                      make_settings(tmp_path / f"b1-{entry}", 18999))
    env["settings"].round_model_budget = 8
    report_id = "rpt-display"
    before = env["ws"].read_current(report_id, "tester")
    history = env["store"].list_versions(report_id)
    baseline = env["store"].get_design_revision(report_id, 1)
    assert before["version"] == 1 and [row["version"] for row in history] == [1]
    assert baseline is not None
    fake = env["fake"]
    # 1) 相交候选（试做失败）
    if entry == "tool":
        fake.scripted_turns.append({"tool_calls": [
            {"id": "t1", "name": "trial_component_change",
             "arguments": {"componentAfter": _overlap_component(),
                           "requirements": RING_REQS}}]})
    else:
        fake.scripted_turns.append({"content": _candidate_output(_overlap_component())})
    # 2) 换措辞的无主张「实现限制」问题——必须被拦（不得成为用户可见澄清）
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "clarification", "reason": "missing_information",
        "question": {"text": "当前候选网格同列不能上下堆叠子项，请选择降级布局方案",
                     "options": [{"value": "0", "label": "只保留总数"},
                                 {"value": "1", "label": "只保留表格"}]}}, ensure_ascii=False)})
    # 3) 合法分行候选 → 复核通过
    fake.scripted_turns.append({"content": _candidate_output(_split_rows_component())})
    fake.scripted_turns.append({"content": _review_pass()})
    result = _send(env, RING_TEXT, mid=f"b1-{entry}")
    assert result["status"] == "COMPLETED", (
        f"{entry}: 终态 {result['status']} failure={result.get('failure')}")
    proposal = result["proposal"]
    assert (proposal["proposalRevision"], proposal["baseVersion"], proposal["targetId"]) == (1, 1, "comp-a")

    # 中途模型收到的 user 消息不得是「问题送出」——被拦问题必须以私有反馈回模型
    blob = json.dumps(fake.received_turns, ensure_ascii=False)
    assert "同列不能上下堆叠" not in str(result), f"{entry}: 降级问题漏到了用户可见输出"
    assert "repairable-candidate-internal" in blob or "自行修复" in blob, \
        f"{entry}: 模型未收到候选内部事实的私有反馈"

    # 未提前合并条件：正式基线定义未被改写（在隔离库内核对）
    store = Store(env["settings"].session_db_path)
    try:
        assert store.list_versions(report_id) == history, "LAYOUT-HISTORY: 正式版本历史被改写"
        assert store.get_report(report_id)["current_version"] == before["version"], "LAYOUT-POINTER"
        assert store.get_design_revision(report_id, 1) == baseline, "LAYOUT-BASELINE"
        pending = store.get_proposal(proposal["proposalId"])
        assert (pending["report_id"], pending["target_id"], pending["base_version"],
                pending["current_revision"], pending["status"]) == (
                    report_id, "comp-a", 1, 1, "WAITING_CONFIRMATION")
        draft = store.get_revision(proposal["proposalId"], 1)
        assert draft["status"] == "WAITING_CONFIRMATION"
        items = draft["component_after"]["custom"]["items"]
        assert [(item["id"], item["layout"]) for item in items] == [
            (item["id"], item["layout"]) for item in _split_rows_component()["custom"]["items"]
        ]
    finally:
        store.close()

    # 反例 1：改 reason 重复提交同一限制 → 仍拦
    gate = env["agent"]
    # （gate 为 request-local；上面的流程已验证正常序列。以下反例直接驱动 gate。）
    from app.services.clarification_gate import ClarificationGate
    g = ClarificationGate(RING_TEXT, {}, {"type": "custom"})
    g.observe_trial({"requirements": RING_REQS}, [
        {"code": "LAYOUT_OVERLAP", "path": "custom.items[2].layout", "containerPath": "custom",
         "grid": {"columns": 2, "rows": 2},
         "item": {"id": "item-table", "path": "custom.items[2]", "x": 1, "y": 0, "w": 1, "h": 1},
         "conflicts": [{"id": "item-total", "path": "custom.items[1]", "x": 1, "y": 0, "w": 1, "h": 1}],
         "hint": {"direction": "SUGGEST_MOVE_OR_SPLIT_ROWS",
                  "layout": {"x": 1, "y": 1, "w": 1, "h": 1}}}])
    # 缺 field 的旧协议 + 换 reason + 换措辞（集合路径/无 ID）→ 一律退回
    for reason in (None, "missing_information", "target_selection"):
        fb = g.check({"kind": "clarification", "reason": reason,
                      "question": {"text": "子项布局无法同时满足，是否接受其他排布？",
                                   "options": [{"value": "a", "label": "接受其他排布"},
                                               {"value": "b", "label": "放弃"}]},
                      "claims": []})
        assert fb is not None, f"reason={reason} 的实现限制问题被放行"
    # reply 绕过（同一断言换 reply 形态）→ 不作为成功回复送出
    g2 = ClarificationGate(RING_TEXT, {}, {"type": "custom"})
    g2.observe_trial({"requirements": RING_REQS}, [
        {"code": "LAYOUT_OVERLAP", "path": "custom.items[2].layout", "containerPath": "custom",
         "grid": {"columns": 2, "rows": 2},
         "item": {"id": "item-table", "path": "custom.items[2]", "x": 1, "y": 0, "w": 1, "h": 1},
         "conflicts": [{"id": "item-total", "path": "custom.items[1]", "x": 1, "y": 0, "w": 1, "h": 1}],
         "hint": {"direction": "SUGGEST_MOVE_OR_SPLIT_ROWS",
                  "layout": {"x": 1, "y": 1, "w": 1, "h": 1}}}])
    q = {"text": "同列不能上下堆叠，请选择降级方案", "options": [
        {"value": "0", "label": "甲"}, {"value": "1", "label": "乙"}]}
    g2.check({"kind": "clarification", "reason": "missing_information", "question": q, "claims": []})
    assert g2.matches_rejected("同列不能上下堆叠，请选择降级方案"), "被拒问题未登记指纹"


def test_budget_exhausted_no_draft(tmp_path, monkeypatch):
    """预算耗尽对照：重复失败受次数限制，预算不足时无草案、保留真实原因。"""
    env = make_g4_env(tmp_path, monkeypatch, make_settings(tmp_path, 18999))
    env["settings"].round_model_budget = 2
    fake = env["fake"]
    fake.scripted_turns.append({"content": _candidate_output(_overlap_component())})
    fake.scripted_turns.append({"content": _candidate_output(_overlap_component())})
    result = _send(env, RING_TEXT, mid="b1-budget")
    assert result["status"] != "COMPLETED", "预算耗尽却产生了草案"
    assert result.get("proposal") in (None, {}), "预算耗尽却有草案身份"


# ===========================================================================
# B2：真实歧义照常提问、可补答恢复、不误伤另一目标/新请求
# ===========================================================================

def test_real_ambiguity_and_scope(tmp_path, monkeypatch):
    env = make_g4_env(tmp_path, monkeypatch, make_settings(tmp_path, 18999))
    env["settings"].round_model_budget = 10
    fake = env["fake"]
    # 真实对象歧义（两个同名组件，用户信息确实缺失）→ 应放行为用户问题
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "clarification", "reason": "target_selection",
        "question": {"field": "choice",
                     "text": "页面里有两个「设备状态」组件，请确认要修改哪一个",
                     "options": [{"value": "comp-a", "label": "状态概览"},
                                 {"value": "comp-b", "label": "对照B"}]}}, ensure_ascii=False)})
    result = _send(env, RING_TEXT, mid="b2-ambiguity")
    assert result["status"] == "WAITING_CLARIFICATION", (
        f"真实歧义未落 WAITING_CLARIFICATION：{result['status']}")
    question = result.get("question") or {}
    assert "设备状态" in json.dumps(question, ensure_ascii=False), "问题内容缺失"

    # 补答恢复：按恢复协议携带 clarification（questionId/requestId 关联）
    fake.scripted_turns.append({"content": _candidate_output(_split_rows_component())})
    fake.scripted_turns.append({"content": _review_pass()})
    import asyncio as _aio
    result2 = _aio.run(env["agent"].handle_message("rpt-display", "tester", {
        "message": "就改「状态概览」那个", "clientMessageId": "b2-answer",
        "targetId": "comp-a",
        "clarification": {"requestId": result.get("requestId"),
                          "questionId": question.get("questionId"),
                          "field": "choice", "value": "comp-a"}}))
    assert result2["status"] == "COMPLETED", (
        f"补答后未恢复：{result2['status']} {result2.get('failure')}")

    # 新请求不受上一请求被拒事实影响（gate request-local）
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "clarification", "reason": "missing_information",
        "question": {"text": "双环希望左右并排还是上下排列？",
                     "options": [{"value": "lr", "label": "左右"},
                                 {"value": "ud", "label": "上下"}]}}, ensure_ascii=False)})
    result3 = _send(env, "再调整一下布局", mid="b2-new-request")
    assert result3["status"] == "WAITING_CLARIFICATION", (
        f"新请求真实业务取舍被误伤：{result3['status']}")


# ===========================================================================
# C：验收器——POST 预览 + 真实 Chrome 悬停正例；判据反例全部拒绝
# ===========================================================================

@pytest.fixture()
def preview_service(tmp_path):
    """进程内隔离 FastAPI 服务（与生产同路由）：静态前端 + 预览 POST 路由 +
    指向自身的渲染器（SKIPPED 凭据经真实重渲染升级为 ok）。"""
    import threading
    import time
    import socket
    import urllib.request
    import uvicorn
    from app.config import Settings
    from app.main import create_app
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    def _start(db_path, base_url=None):
        settings = Settings()
        settings.session_db_path = db_path
        settings.log_dir = tmp_path / "logs"
        settings.env_file_used = None
        settings.render_artifact_dir = tmp_path / "render"
        settings.render_base_url = base_url or f"http://127.0.0.1:{port}/"
        store = Store(settings.session_db_path)
        app = create_app(settings=settings, store=store)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                               log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/info", timeout=2)
                break
            except Exception:
                time.sleep(0.2)
        return settings, store, server, thread

    settings, store, server, thread = _start(tmp_path / "svc.db")
    yield {"port": port, "store": store, "settings": settings, "server": server,
           "restart": _start}
    server.should_exit = True
    thread.join(timeout=5)
    store.close()


def _real_png(width: int = 24, height: int = 16, fill: int = 200) -> bytes:
    """构造真实可解码的非空白 PNG（IHDR+IDAT+IEND，zlib 压缩完整）。"""
    import struct
    import zlib
    raw = b"".join(b"\x00" + bytes([fill, 10, 20, 255]) * width for _ in range(height))
    def chunk(ctype: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + ctype + body
                + struct.pack(">I", zlib.crc32(ctype + body) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _seed_draft(store, *, request_id: str = "req-c1", revision: int = 1,
                render_status: str = "ok", component=None) -> tuple[str, int]:
    """真实落库：proposal + revision（含凭据与预览载荷），供 POST 预览读回。"""
    from app.services import clock
    now = clock.iso(clock.now())
    comp = component or _split_rows_component()
    template = {"title": "验收", "grid": {"preset": "4x3", "columns": 4, "rows": 3},
                "sections": [comp]}
    store.create_report("rpt-c1", "验收报表", "tester", template, now)
    payload = {"title": "验收", "grid": {"preset": "4x3", "columns": 4, "rows": 3},
               "sections": [comp]}
    receipt = {"render": {"status": render_status, "rendererVersion": "trial-render-v1"},
               "requirementsVersion": "rv-1",
               "reviewProof": {"status": "ACCEPTED", "reviewId": "rvw-c1",
                               "requirements": [dict(RING_REQS[0])],
                               "findings": [{"requirementId": "req-total",
                                             "met": True, "evidence": "95"}]}}
    store.create_proposal({"proposal_id": "prp-c1", "session_id": "s-c1",
                           "report_id": "rpt-c1", "mode": "component_design",
                           "target_id": comp["id"], "base_version": 1,
                           "status": "WAITING_CONFIRMATION",
                           "created_at": now, "updated_at": now})
    store.insert_revision({
        "proposal_id": "prp-c1", "revision": revision, "reply": "预览",
        "summary": "分行布局", "component_after": comp, "diff": [],
        "warnings": [], "supply_id": None, "request_id": request_id,
        "status": "WAITING_CONFIRMATION", "created_at": now,
        "trial_receipt": receipt, "preview_payload": payload})
    return "prp-c1", revision


def _replay_preview_and_hover_work(tmp_path, monkeypatch, archived):
    """C1：受控生成（归档场景在复核前实测）→ POST 预览 → Chrome 重开和悬停。"""
    import urllib.request
    import threading
    import time
    import socket
    import uvicorn
    from app.config import Settings
    from app.main import create_app

    # 1) 受控生成真实落库（生产 trial/review/persistence 全链）
    from scripts import replay_component_generation as replay
    from app.services import clock
    settings = make_settings(tmp_path / "gen", 18999)
    scenario = json.loads(_candidate_output(_split_rows_component()))
    report_id, target_id, base_version, user_text = "rpt-display", "comp-a", 1, RING_TEXT
    settings.round_model_budget = 8
    env = make_g4_env(tmp_path / "gen", monkeypatch, settings)
    if archived:
        source = (Path(__file__).resolve().parents[2] / "验收证据"
                  / "20261226-组件222样例归属联合修复" / "real-run" / "isolated-consistent.db")
        sample = replay._read_source(str(source), "trace-848ddd4e8b444d35")
        assert len(sample["text"]) == 1927
        original = json.loads(sample["definition_json"])
        user_text = sample["text"]
        # Historical candidate/render compatibility, not the frozen G2 source-plan contract.
        report_id, target_id, base_version = "rpt-legacy-preview-v8", sample["target_id"], sample["base_version"]
        before = next(item for item in original["sections"] if item["id"] == target_id)
        after = scenario["componentAfter"]
        after.update({k: before[k] for k in ("id", "layout", "backgroundImage")})
        # Replay a candidate that actually styles the rows, not a synthetic measurement.
        table = next(item["table"] for item in after["custom"]["items"] if item["id"] == "item-table")
        table["cellStyle"] = {"fontSize": 12, "lineHeight": 1.5, "padding": 4}
        now = clock.iso(clock.now())
        env["store"].create_report(report_id, "222", "tester", original, now)
        for previous in range(1, base_version):
            env["store"].commit_version(report_id, original, "baseline", "fixture", now, previous)
        scenario["requirements"][0]["source"]["quote"] = "中心总数随实际统计数据动态更新"
        scenario["supply"]["exampleRefs"]["groups"]["quote"] = "正常：亮黄绿色"
        broken = json.loads(json.dumps(scenario))
        broken["componentAfter"]["custom"]["overflow"] = "hidden"
        env["fake"].scripted_turns.append({"tool_calls": [{
            "id": "bad-shape", "name": "trial_component_change",
            "arguments": {k: broken[k] for k in ("componentAfter", "supply", "requirements")},
        }]})
        wrong_source = json.loads(json.dumps(scenario))
        wrong_source.pop("requirements")
        wrong_source["supply"]["examples"]["groups"][0]["amount"] = 13
        env["fake"].scripted_turns.append({"content": json.dumps(wrong_source, ensure_ascii=False)})
        scenario.pop("requirements")
    env["fake"].scripted_turns.append({"content": json.dumps(scenario, ensure_ascii=False)})
    env["fake"].scripted_turns.append({"content": _review_pass()})
    import io
    from fastapi.testclient import TestClient
    from app import main
    from app.services.preview_renderer import PreviewRenderer

    build = main.build_agent

    def build_with_fixture(*args, **kwargs):
        workspace, guard, agent = build(*args, **kwargs)
        agent.swap_model_client(env["fake"])
        return workspace, guard, agent

    # 2) 先启动隔离服务，为生成实测和重开预览提供同一套真实页面。
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    svc_settings = Settings()
    svc_settings.session_db_path = env["settings"].session_db_path
    svc_settings.log_dir = tmp_path / "svc-logs"
    svc_settings.env_file_used = None
    svc_settings.render_artifact_dir = tmp_path / "svc-render"
    svc_settings.render_base_url = f"http://127.0.0.1:{port}/"
    svc_store = Store(svc_settings.session_db_path)
    app = create_app(settings=svc_settings, store=svc_store)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{svc_settings.render_base_url}api/system/info", timeout=2):
                    break
            except OSError:
                time.sleep(0.2)
        else:
            pytest.fail("隔离预览服务未就绪")

        renderer = env["agent"].renderer
        if archived:
            settings.render_base_url = svc_settings.render_base_url
            renderer = PreviewRenderer(settings)
        with monkeypatch.context() as patch:
            patch.setattr(main, "build_agent", build_with_fixture)
            with TestClient(create_app(settings=settings, store=env["store"], renderer=renderer)) as client:
                response = client.post(f"/api/reports/{report_id}/component/chat/stream", json={
                    "message": user_text, "clientMessageId": "c1-gen", "targetId": target_id,
                })
        timeline = replay.read_sse(io.BytesIO(response.content), response.status_code,
                                   response.headers.get("content-type"), "c1-gen", report_id, target_id, base_version)
        if archived:
            review, = [review for messages in env["fake"].received_turns
                       for review in _review_requests(messages)]
            row_height, = [v for v in review["facts"]["programVerdicts"] if v["metric"] == "rowHeight"]
            assert review["facts"]["renderStatus"] == "ok"
            assert row_height["verdict"] == "met", row_height
            assert row_height["actualCount"] == 5
            assert row_height["evidenceRef"] == "target.tables[0].rows"
        assert timeline["problems"] == [], timeline["problems"]
        result, = [e["data"]["result"] for e in timeline["events"] if e["event"] == "final"]
        assert result["status"] == "COMPLETED", result.get("failure")
        proposal = result["proposal"] or {}
        assert proposal.get("proposalId") and proposal.get("proposalRevision") is not None

        # 3) 与 runner 相同的 POST 请求体（GET 必须 405/404）
        body = json.dumps({"proposalRevision": proposal["proposalRevision"]}).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/reports/{report_id}/component/proposals/"
            f"{proposal['proposalId']}/preview?user=tester",
            data=body, headers={"Content-Type": "application/json"}, method="POST")
        prev = json.loads(urllib.request.urlopen(req, timeout=60).read().decode())
        assert prev["proposalId"] == proposal["proposalId"]
        assert prev["proposalRevision"] == proposal["proposalRevision"]
        assert prev["targetId"] == target_id
        assert prev["baseVersion"] == base_version
        assert (prev["trialReceipt"]["render"] or {}).get("status") == "ok", \
            f"预览凭据应经重渲染升级为 ok：{prev.get('trialReceipt', {}).get('render')}"
        assert isinstance(prev["previewPayload"], dict)

        # 4) 真实 Chrome：与 runner 相同的成功分支——**原样重开**（不插干扰图）
        from scripts.replay_component_generation import chrome_reopen_evidence
        frontend_root = Path(__file__).resolve().parents[2] / "frontend"
        evidence = chrome_reopen_evidence(
            f"http://127.0.0.1:{port}/", prev["previewPayload"], target_id,
            tmp_path / "reopen.png", tmp_path / "hover.png", frontend_root)
        assert (evidence["render"] or {}).get("ok") is True, evidence
        geo = evidence["geo"]
        assert geo["targetFound"] and geo["hasChart"]
        hover = evidence["hover"]
        assert hover["tipVisible"] and hover["tipText"], "真实鼠标悬停必须出现可见提示"
        assert hover.get("nameMatch") is True, \
            f"提示内容须含目标序列状态名：{hover.get('tipText')}"
        assert hover.get("percentOk") is True, \
            f"提示百分比与独立计算不符：{hover.get('tipPercent')}% vs {hover.get('expectPercent')}%"
        assert hover["movedOut"], "移出后提示必须恢复"
        for shot in ("reopen.png", "hover.png", "reopen-target.png"):
            assert (tmp_path / shot).exists(), f"缺 {shot}"
        assert evidence.get("domEvidence", {}).get("sha256"), "缺 DOM/实例数据摘要"
        assert evidence.get("shotDigests"), "缺截图摘要绑定"
        # 表五行与示例总数（真实渲染物证，来自命名 DOM 证据）
        series = geo.get("series") or []
        assert series, "缺目标序列"
        pie = next(s for s in series if s["type"] == "pie")
        names = [d.get("name") for d in pie["data"]]
        assert set(names) >= {"正常", "故障", "危险", "未知"}, f"扇区序列不符：{names}"
        dom_data = json.loads((tmp_path / "reopen-dom.json").read_text())
        assert [[cell["text"] for cell in row] for row in dom_data["cells"]] == [
            ["正常", "74"], ["故障", "13"], ["危险", "3"], ["未知", "5"], ["禁止", "0"],
        ]

        # Use the same successful browser output and database for the offline check.
        import hashlib
        import sqlite3
        from scripts import replay_component_generation as replay
        with sqlite3.connect(tmp_path / "isolated.db") as snapshot:
            svc_store.conn.backup(snapshot)
            prepared = snapshot.execute(
                "SELECT definition_json FROM report_versions WHERE report_id=? AND version=?",
                (report_id, base_version)).fetchone()[0]
            if archived:
                phases = snapshot.execute(
                    "SELECT stage, status FROM trace_events WHERE trace_id=? ORDER BY seq",
                    (result["traceId"],)).fetchall()
                assert ("tool_finished", "failed") in phases
                assert phases.index(("example_source_checked", "failed")) < phases.index(
                    ("example_source_checked", "ok"))
                assert phases.index(("example_source_checked", "ok")) < phases.index(
                    ("review_accepted", "ok"))
                assert phases.index(("trial_render_checked", "ok")) < phases.index(
                    ("review_adjudicated", "ok")) < phases.index(("review_accepted", "ok"))
                saved = svc_store.get_revision(proposal["proposalId"], proposal["proposalRevision"])
                verdict, = [v for v in saved["trial_receipt"]["reviewProof"]["programVerdicts"]
                            if v["requirementId"] == row_height["requirementId"]]
                assert verdict["expected"] == 26
                assert len(verdict["actual"]) == 5
                assert all(height == pytest.approx(26, abs=1) for height in verdict["actual"])
        digest = hashlib.sha256(replay._norm_def_bytes(prepared)).hexdigest()
        summary = {"status": "COMPLETED", "proposal": proposal,
                   "httpStatus": timeline["httpStatus"], "events": len(timeline["events"]),
                   "chromeEvidence": {**evidence, "done": True}}
        for filename, content in (
            ("prepare.json", {"reportId": report_id, "targetId": target_id,
                                 "baseVersion": base_version,
                                 "versions": base_version,
                                 "definitionSha256": digest}),
            ("sse-timeline.json", timeline),
            ("run-result.json", summary),
            ("preview-result.json", prev),
        ):
            (tmp_path / filename).write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
        command = ["check", "--work", str(tmp_path), "--offline"]
        assert replay.main(command) == 0
        saved = (tmp_path / "reopen-target.png").read_bytes()
        (tmp_path / "reopen-target.png").write_bytes((tmp_path / "hover.png").read_bytes())
        assert replay.main(command) != 0, "同批其他有效 PNG 不能替代目标图"
        assert "摘要" in (tmp_path / "check.json").read_text()
        (tmp_path / "reopen-target.png").write_bytes(saved)

        mutations = (
            ("run-result.json", "RUN_SUMMARY_MISMATCH", lambda doc: doc["proposal"].update(proposalId="wrong")),
            ("run-result.json", "提示数量", lambda doc: doc["chromeEvidence"]["hover"].update(tipText="正常 (77.89%)")),
            ("run-result.json", "提示百分比", lambda doc: doc["chromeEvidence"]["hover"].update(tipText="正常: 74")),
            ("reopen-dom.json", "DOM 证据摘要", lambda doc: doc.update(tableRows=4)),
            ("preview-result.json", "POST 预览身份", lambda doc: doc.update(proposalRevision=999)),
        )
        for filename, expected_failure, mutate in mutations:
            artifact = tmp_path / filename
            original = artifact.read_text()
            changed = json.loads(original)
            mutate(changed)
            artifact.write_text(json.dumps(changed, ensure_ascii=False))
            assert replay.main(command) != 0
            assert expected_failure in (tmp_path / "check.json").read_text()
            artifact.write_text(original)
        assert replay.main(command) == 0

        if archived:
            import os
            import shutil
            exported = os.environ.get("DISPLAY_TEST_EVIDENCE")
            if exported:
                output = Path(exported) / "archive-v8"
                output.mkdir(parents=True, exist_ok=True)
                for name in ("isolated.db", "prepare.json", "sse-timeline.json", "run-result.json",
                             "check.json", "preview-result.json", "reopen-payload.json", "reopen-dom.json",
                             "reopen.png", "hover.png", "reopen-target.png"):
                    shutil.copyfile(tmp_path / name, output / name)
            return tmp_path

        # 5) 反例图在前（夹具注入）→ 仍能按身份定位目标；只有目标时同样通过
        decoy = tmp_path / "decoy"
        decoy.mkdir()
        evidence_decoy = chrome_reopen_evidence(
            f"http://127.0.0.1:{port}/", prev["previewPayload"], target_id,
            decoy / "reopen.png", decoy / "hover.png",
            frontend_root, inject_decoy=True)
        assert evidence_decoy["geo"]["decoyFirst"] is True, "夹具反例图必须在前"
        assert evidence_decoy["geo"]["targetFound"] and evidence_decoy["geo"]["hasChart"]
        assert (evidence_decoy["hover"] or {}).get("tipVisible") is True
        return tmp_path
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        svc_store.close()


@pytest.mark.parametrize("archived", [False, True], ids=["fixture", "archive-v8"])
def test_replay_preview_and_hover_positive(tmp_path, monkeypatch, archived):
    _replay_preview_and_hover_work(tmp_path, monkeypatch, archived)


def test_replay_rejects_false_positive(tmp_path, monkeypatch, preview_service):
    """Mutate a passing archive one artifact at a time and assert the rejection reason."""
    import shutil
    import urllib.request
    from contextlib import closing
    import scripts.replay_component_generation as replay

    work = tmp_path / "healthy"
    work.mkdir()
    _replay_preview_and_hover_work(work, monkeypatch, archived=False)
    assert replay.main(["check", "--work", str(work), "--offline"]) == 0
    documents = ("prepare.json", "sse-timeline.json", "run-result.json", "preview-result.json",
                 "reopen-payload.json", "reopen-dom.json", "reopen.png", "reopen-target.png", "hover.png",
                 "isolated.db")

    def reject(name, expected, *, filename="run-result.json", change=None, sql=None, content=None):
        case = tmp_path / name
        case.mkdir()
        for document in documents:
            shutil.copyfile(work / document, case / document)
        if sql:
            with closing(sqlite3.connect(case / "isolated.db")) as conn, conn:
                conn.execute(sql)
        elif change:
            artifact = case / filename
            obj = json.loads(artifact.read_text())
            change(obj)
            artifact.write_text(json.dumps(obj, ensure_ascii=False))
        elif content is not None:
            (case / filename).write_bytes(content)
        else:
            (case / filename).unlink()
        assert replay.main(["check", "--work", str(case), "--offline"]) == 1
        audit = json.loads((case / "check.json").read_text())
        assert audit["ok"] is False and any(expected in item for item in audit["problems"]), audit

    reject("skipped", "修订缺已验证的渲染凭据", sql="UPDATE proposal_revisions SET "
           "trial_receipt_json=json_set(trial_receipt_json, '$.render.status', 'SKIPPED')")
    reject("no-chrome", "Chrome 重开/悬停未完成", change=lambda doc: doc["chromeEvidence"].update(done=False))
    reject("render-false", "Chrome 重开渲染失败", change=lambda doc: doc["chromeEvidence"]["render"].update(ok=False))
    def wrong_dom_target(doc):
        import hashlib
        path = tmp_path / "wrong-target" / "reopen-dom.json"
        dom = json.loads(path.read_text())
        dom["targetId"] = "another-component"
        path.write_text(json.dumps(dom, ensure_ascii=False))
        doc["chromeEvidence"]["domEvidence"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()

    reject("wrong-target", "DOM 目标身份或可见状态不符", change=wrong_dom_target)
    reject("bad-percent", "提示百分比", change=lambda doc: doc["chromeEvidence"]["hover"].update(tipText="正常: 74 (7.4%)"))
    reject("broken-png", "截图 reopen.png 无法验收", filename="reopen.png", content=b"png")
    reject("empty-tip", "真实鼠标悬停未见目标提示", change=lambda doc: doc["chromeEvidence"]["hover"].update(tipVisible=False, tipText=None))
    reject("no-shot", "缺截图 hover.png", filename="hover.png")
    reject("missing-wire", "SSE_EVIDENCE_INVALID", filename="sse-timeline.json",
           content=b'{"clientMessageId":"c1-gen"}')
    reject("missing-trace-stage", "TRACE_STAGE_MISMATCH", sql="DELETE FROM trace_events WHERE stage='result_persisted'")
    reject("other-request", "REQUEST_REVISION_MISMATCH",
           sql="UPDATE proposal_revisions SET request_id='req-other'")
    reject("dup-rev", "REQUEST_REVISION_MISMATCH", sql="INSERT INTO proposal_revisions "
           "(proposal_id, revision, component_after, request_id, created_at) "
           "SELECT proposal_id, 2, component_after, request_id, created_at FROM proposal_revisions")
    reject("waiting", "REQUEST_TERMINAL", sql="UPDATE design_requests SET status='WAITING_CLARIFICATION'")
    reject("wrong-rev", "RUN_SUMMARY_MISMATCH", change=lambda doc: doc["proposal"].update(proposalRevision=99))
    reject("synthetic", "DOM 证据摘要", change=lambda doc: doc.update(chromeEvidence={
        "done": True, "render": {"ok": True}, "geo": {"targetFound": True},
        "hover": {"tipVisible": True, "tipText": "正常: 74", "movedOut": True}}))
    # 预览路由：错修订号 POST → 409
    store = preview_service["store"]
    proposal_id, revision = _seed_draft(store, request_id="req-c2")
    body = json.dumps({"proposalRevision": 99}).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{preview_service['port']}/api/reports/rpt-c1/component/proposals/"
        f"{proposal_id}/preview?user=tester",
        data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        urllib.request.urlopen(req, timeout=10)
        raise AssertionError("错修订号预览竟成功")
    except urllib.error.HTTPError as exc:
        assert exc.code == 409, f"错修订应 409，实际 {exc.code}"
    # 锁：已存在 real-run.lock 的目录再 run 必须 BLOCKED（不发出模型请求）
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "real-run.lock").write_text("{}")
    (locked / "prepare.json").write_text(json.dumps({"reportId": replay.REPORT_ID}))
    (locked / "isolated.db").write_bytes(b"")
    assert replay.main(["run", "--work", str(locked), "--one-request"]) == 2


# ===========================================================================
# C3：请求唯一性——--one-request 强制、O_EXCL 独占锁、源核对（替身发送点）
# ===========================================================================

def test_replay_request_lock_and_source(tmp_path, monkeypatch):
    """锁与源核对在网络调用前拒绝；并发 O_EXCL 只有一个入口能创建锁。"""
    import os
    import subprocess
    import scripts.replay_component_generation as replay

    work = tmp_path / "lock-src"
    work.mkdir()
    (work / "prepare.json").write_text(json.dumps({
        "reportId": replay.REPORT_ID,
        "source": str(tmp_path / "src.db"), "trace": "trace-x"}))
    (work / "isolated.db").write_bytes(b"\x00" * 64)
    src_db = tmp_path / "src.db"
    src_db.write_bytes(b"\x00" * 64)

    sent = []
    monkeypatch.setattr(replay, "_free_port",
                        lambda: sent.append("PORT") or 59999)

    # 1) 缺 --one-request → 网络前拒绝（零发送）
    rc = replay.main(["run", "--work", str(work)])
    assert rc == 2 and sent == [], f"缺 --one-request 未拒绝或已发送：{sent}"

    # 2) 源/Trace 与 prepare.json 不一致 → 拒
    rc = replay.main(["run", "--work", str(work), "--one-request",
                      "--source", str(tmp_path / "other.db"), "--trace", "trace-x"])
    assert rc == 2 and sent == []
    rc = replay.main(["run", "--work", str(work), "--one-request",
                      "--source", str(src_db), "--trace", "trace-other"])
    assert rc == 2 and sent == []

    # 3) 源库充当工作库 → 拒
    work2 = tmp_path / "lock-src2"
    work2.mkdir()
    (work2 / "prepare.json").write_text(json.dumps({
        "reportId": replay.REPORT_ID, "source": str(work2 / "isolated.db"), "trace": "trace-x"}))
    (work2 / "isolated.db").write_bytes(b"\x00" * 64)
    rc = replay.main(["run", "--work", str(work2), "--one-request",
                      "--source", str(work2 / "isolated.db"), "--trace", "trace-x"])
    assert rc == 2 and sent == [], "源库=工作库未拒绝"

    # 4) 已有锁 → 拒
    (work / "real-run.lock").write_text("{}")
    rc = replay.main(["run", "--work", str(work), "--one-request",
                      "--source", str(src_db), "--trace", "trace-x"])
    assert rc == 2 and sent == []

    # Both processes invoke the production CLI. The winner reaches preparation,
    # then exits on the deliberately wrong source pathname before any server starts.
    (work / "real-run.lock").unlink()
    import sys
    command = [sys.executable, "-B", "scripts/replay_component_generation.py", "run",
               "--work", str(work), "--one-request", "--source", str(tmp_path / "other.db"),
               "--trace", "trace-x"]
    backend = Path(__file__).resolve().parents[1]
    procs = [subprocess.Popen(command, cwd=backend, stdout=subprocess.PIPE, text=True)
             for _ in range(2)]
    outs = [process.communicate(timeout=10)[0] for process in procs]
    assert [process.returncode for process in procs] == [2, 2]
    assert sum("必须与 prepare 一致" in out for out in outs) == 1, outs
    assert sum("禁止重复" in out for out in outs) == 1, outs
    assert sent == []
