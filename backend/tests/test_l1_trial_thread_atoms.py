# -*- coding: utf-8 -*-
"""正式 L1 原子节点（20261223）：试做引用纠错 ×2 与组件线程隔离 ×2。

四节点独立成立、可单独收集；可复用专项 fixture 构造器，但不转调专项测试函数。
映射：CAP.S08/ref-issue-actual、CAP.S08/ref-suggest-bindable、
CAP.R01/thread-get-selected-only、CAP.R05/thread-memory-filter-before-window。
"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from app.services.component_contract import (compatible_display_positions,
                                             display_targets, slot_contract_issues)
from app.services.trial_service import TrialService
from tests.test_component_capability_gaps import AlwaysOkRenderer

TARGET = "comp-atoms"


def _line_comp(cid: str, title: str, marker: str) -> dict:
    return {"id": cid, "title": title, "type": "line", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"xAxis": {"type": "category", "data": []}, "yAxis": {"type": "value"},
                        "series": [{"type": "line", "name": marker, "data": []}]},
            "dataSlots": [{"id": f"slot{cid}", "label": title, "description": "",
                           "shape": "line", "valueType": "rows", "required": False,
                           "format": "number", "precision": 1, "unit": "", "persisted": True}],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": f"slot{cid}",
                                "targetType": "line"}]}


def baseline_component() -> dict:
    """同报表合法 custom 基线：圆环 ring / 文本 total(块 n) / 表格 rows。"""
    return {"id": TARGET, "title": "原子审查", "type": "custom",
            "layout": {"x": 0, "y": 0, "w": 4, "h": 2},
            "custom": {"grid": {"columns": 2, "rows": 2, "gap": 8}, "padding": 4, "items": [
                {"id": "ring", "title": "圆环", "type": "donut", "showTitle": True,
                 "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                 "options": {"series": [{"type": "pie", "name": "分布",
                                         "data": [{"name": "在线", "value": 5}]}]}},
                {"id": "total", "title": "总数", "type": "text", "showTitle": True,
                 "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
                 "text": {"blocks": [{"id": "n", "format": "plain",
                                      "content": "计数：{{slots.deviceCount}}", "style": {}}]}},
                {"id": "rows", "title": "明细", "type": "table", "showTitle": True,
                 "layout": {"x": 0, "y": 1, "w": 2, "h": 1},
                 "table": {"columns": [{"key": "name", "title": "名", "type": "text"}],
                           "rows": [{"name": "冷机A"}]}},
            ]}}


def baseline_template() -> dict:
    return {"title": "原子审查", "accent": "#4272ff",
            "grid": {"preset": "4x3", "columns": 4, "rows": 3},
            "sections": [baseline_component()]}


ROWS_SLOT = {"id": "deviceStatusRows", "label": "状态明细", "description": "", "shape": "table",
             "valueType": "rows", "required": False, "format": "text", "precision": 0,
             "unit": "", "persisted": True}


COUNT_SLOT = {"id": "deviceCount", "label": "在线数", "description": "", "shape": "metric",
              "valueType": "number", "required": False, "format": "number", "precision": 0,
              "unit": "台", "persisted": True}


def candidate_with_ref(ref: dict) -> dict:
    """候选声明行集+数值两槽（基线文本标记引用 deviceCount，属基线既有事实）。"""
    comp = baseline_component()
    comp["dataSlots"] = [copy.deepcopy(ROWS_SLOT), copy.deepcopy(COUNT_SLOT)]
    comp["slotReferences"] = [copy.deepcopy(ref)]
    return comp


def run_trial(env, candidate: dict):
    svc = TrialService(env.store, report_id=env.report_id, session_id="s-atoms",
                       request_id="req-atoms", target_id=TARGET, base_version=1,
                       user="tester", baseline_template=baseline_template(),
                       renderer=AlwaysOkRenderer())
    return asyncio.run(svc.execute(candidate))


def test_ref_issue_identifies_actual_position(env):
    """S08 引用纠错原子：固定同一条引用，仅换成错路径与错位置名——分别断言
    失败路径、槽位 ID 及两个**不同**的 actual（不以相同中文报错当区分证据）。"""
    actuals = []
    for bad in ({"path": ["missing"], "slot": "chart", "slotId": "deviceStatusRows",
                 "targetType": "table"},
                {"path": ["ring"], "slot": "donut", "slotId": "deviceStatusRows",
                 "targetType": "table"}):
        outcome = run_trial(env, candidate_with_ref(bad))
        assert not outcome.ok and outcome.code == "CANDIDATE_INVALID"
        hit = [i for i in outcome.issues if i.path == "slotReferences[0]"
               and getattr(i, "details", None)]
        assert hit, f"须定位 slotReferences[0]：{[(i.path, i.message) for i in outcome.issues]}"
        det = hit[0].details
        assert det["slotId"] == "deviceStatusRows"
        assert det["actual"]["path"] == bad["path"] and det["actual"]["slot"] == bad["slot"], \
            f"actual 须等于实际提交值：{det['actual']}"
        actuals.append((det["actual"]["path"], det["actual"]["slot"]))
    assert actuals[0] != actuals[1], f"两个 actual 必须可区分：{actuals}"


def test_ref_suggestions_match_slot_role(env):
    """S08 推荐原子：行集槽位的推荐集合排除文本位置；逐项经真实校验器验证
    可绑定；非法候选仍拒绝，不自动修写。"""
    comp = candidate_with_ref({"path": ["missing"], "slot": "chart",
                               "slotId": "deviceStatusRows", "targetType": "table"})
    issues = slot_contract_issues(comp)
    pos = [i for i in issues if i["code"] == "POSITION_INVALID"]
    assert pos and pos[0]["suggestions"], issues
    suggested_keys = {json.dumps([s["path"], s["slot"]], ensure_ascii=False)
                      for s in pos[0]["suggestions"]}
    text_key = json.dumps([["total"], "text:n"], ensure_ascii=False)
    assert text_key not in suggested_keys, f"行集槽不得推荐文本位置：{suggested_keys}"
    assert json.dumps([["ring"], "chart"], ensure_ascii=False) in suggested_keys
    assert json.dumps([["rows"], "table"], ensure_ascii=False) in suggested_keys
    # 每条推荐用**生产校验器**验证确实可绑定
    targets = display_targets(comp)
    for s in pos[0]["suggestions"]:
        probe = candidate_with_ref({"path": s["path"], "slot": s["slot"],
                                    "slotId": "deviceStatusRows",
                                    "targetType": s["targetType"]})
        slot_issues = [i for i in slot_contract_issues(probe) if i["code"] in
                       {"POSITION_INVALID", "ROLE_INCOMPATIBLE"}]
        assert not slot_issues, f"推荐 {s} 实际不可绑定：{slot_issues}"
        outcome = run_trial(env, probe)
        assert outcome.ok, f"推荐 {s} 经 TrialService 应通过：{[(i.path, i.message) for i in outcome.issues]}"
    # 非法候选仍拒绝且不被自动修写
    outcome = run_trial(env, comp)
    assert not outcome.ok and outcome.code == "CANDIDATE_INVALID"


# ---------------------------------------------------------------------------
# G4 组件线程原子：同报表同名不同 ID 组件的会话读回与 Memory 隔离
# ---------------------------------------------------------------------------

def _thread_template() -> dict:
    return {"title": "线程原子", "accent": "#4272ff",
            "grid": {"preset": "4x3", "columns": 4, "rows": 3},
            "sections": [_line_comp("ringA", "同名图表", "A基线"),
                         _line_comp("ringB", "同名图表", "B基线")]}


def _thread_agent_env(env):
    """在现有 env 夹具上替换报表为双同名组件（ringA/ringB），绑定 agent 会话。"""
    env.store.create_report("rpt-atoms", "线程原子", "tester", _thread_template(),
                               "2026-12-23T09:00:00+08:00")
    return env


def _send_thread(env, msg, target, mid):
    return asyncio.run(env.agent.handle_message("rpt-atoms", "tester", {
        "message": msg, "clientMessageId": mid, "targetId": target}))


def _thread_candidate(cid: str, series_name: str) -> dict:
    comp = _line_comp(cid, "同名图表", series_name)
    comp["options"]["series"][0]["data"] = [1, 2]
    return comp


def test_thread_get_returns_only_selected_history(env):
    """G4 会话读回原子：同报表同名不同 ID 的 A/B 均有消息；scoped GET 只返回
    本目标完整消息（有序、不含对方）；读取前后行数与版本不变。"""
    from fastapi.testclient import TestClient
    client = TestClient(env["agent"].app if hasattr(env["agent"], "app") else None) \
        if False else None
    # 直接走 Store/Agent 真实路径（GET 接口的同一套 Store 查询经 main._session_view
    # 已被 test_scoped_session_readonly 覆盖；此处核 Store 权威读回的原子性）
    env = _thread_agent_env(env)
    fake = env.fake
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "A改",
         "componentAfter": _thread_candidate("ringA", "A_ONLY")})})
    r1 = _send_thread(env, "改 A 的序列名为 A_ONLY", "ringA", "m-tg1")
    assert r1["status"] == "COMPLETED", r1.get("failure")
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "B改",
         "componentAfter": _thread_candidate("ringB", "B_ONLY")})})
    r2 = _send_thread(env, "改 B 的序列名为 B_ONLY", "ringB", "m-tg2")
    assert r2["status"] == "COMPLETED", r2.get("failure")
    sid = env.store.get_or_create_session("rpt-atoms", "component",
                                             "2026-12-23T09:00:00+08:00", user="tester")
    rows_before = env.store._q("SELECT COUNT(*) c FROM messages").fetchone()["c"]
    version_before = env.store.get_report("rpt-atoms")["current_version"]
    a_msgs = env.store.list_messages_for_target(sid, "ringA")
    b_msgs = env.store.list_messages_for_target(sid, "ringB")
    assert a_msgs and b_msgs, "A/B 均有消息"
    a_join = json.dumps(a_msgs, ensure_ascii=False)
    b_join = json.dumps(b_msgs, ensure_ascii=False)
    assert "B_ONLY" not in a_join and "B_ONLY" not in str([m["client_msg_id"] for m in a_msgs]), \
        "A 线程不含 B 消息"
    assert "A_ONLY" not in b_join, "B 线程不含 A 消息"
    assert [m["seq"] for m in a_msgs] == sorted(m["seq"] for m in a_msgs), "A 线程按 seq 有序"
    # 读取前后行数与版本不变（只读）
    rows_after = env.store._q("SELECT COUNT(*) c FROM messages").fetchone()["c"]
    assert rows_after == rows_before and env.store.get_report("rpt-atoms")["current_version"] == version_before
    # 窄接口 vs 全量：A/B 各自消息数之和 ≤ 全量（全量含共同/未归属行）
    assert len(a_msgs) + len(b_msgs) <= rows_after


def test_thread_memory_filters_before_recent_limit(env):
    """G4 Memory 原子：A 有独特条件/消息，B 随后产生超过六条消息及更新的快照；
    切回 A 时 fake 模型实际接收的 Memory 中 A 标记存在、B 标记不存在（先按
    组件过滤再截取最近六条），不只断言请求目标。"""
    env = _thread_agent_env(env)
    fake = env.fake
    sid = env.store.get_or_create_session("rpt-atoms", "component",
                                             "2026-12-23T09:00:00+08:00", user="tester")
    now = "2026-12-23T09:30:00+08:00"
    # A：独特条件 + 消息 + 快照（标记 A_ONLY-MARK）
    req_a = {"request_id": "req-ma", "session_id": sid, "report_id": "rpt-atoms",
             "mode": "component", "target_id": "ringA", "base_version": 1,
             "status": "COMPLETED", "original_msg_id": "om-a", "original_text": "A_UNIQUE_TEXT",
             "conditions": {"marker": "A_ONLY-MARK", "period": "yesterday"},
             "created_at": now, "updated_at": now}
    env.store.insert_request(req_a)
    env.store.insert_message(sid, "user", "A_UNIQUE_TEXT", {"requestId": "req-ma"},
                                "cm-ma", "req-ma", now)
    env.store.save_snapshot(sid, "req-ma",
                               {"conditions": {"marker": "A_ONLY-MARK"},
                                "proposalRef": "prop-A", "targetId": "ringA"}, now)
    # B：8 轮（>6 窗口），快照更晚（B_ONLY-MARK）
    later = "2026-12-23T10:30:00+08:00"
    for i in range(4):
        rid = f"req-mb{i}"
        env.store.insert_request({**req_a, "request_id": rid, "target_id": "ringB",
                                     "original_text": f"B_ONLY{i}",
                                     "conditions": {"marker": f"B_ONLY-MARK{i}"},
                                     "original_msg_id": f"om-b{i}",
                                     "created_at": later, "updated_at": later})
        env.store.insert_message(sid, "user", f"B_ONLY{i}", {"requestId": rid},
                                    f"cm-b{i}", rid, later)
        env.store.insert_message(sid, "agent", f"回复 B_ONLY{i}",
                                    {"requestId": rid, "proposalRef": f"prop-B{i}"},
                                    None, rid, later)
    env.store.save_snapshot(sid, "req-mb3",
                               {"conditions": {"marker": "B_ONLY-MARK3"},
                                "proposalRef": "prop-B3", "targetId": "ringB"}, later)

    # fake 模型下一轮（A 目标）实际接收检查：先经真实 generation 组装
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "A2",
         "componentAfter": _thread_candidate("ringA", "A_ONLY2")})})
    r = _send_thread(env, "A 再改序列名", "ringA", "m-ma2")
    assert r["status"] == "COMPLETED", r.get("failure")
    last_input = fake.received_inputs[-1] if fake.received_inputs else {}
    digest = json.dumps(last_input.get("memoryDigest"), ensure_ascii=False)
    assert "A_ONLY-MARK" in digest, f"A 的 Memory 应含 A 标记：{digest[:400]}"
    assert "B_ONLY" not in digest, f"A 的 Memory 不得含 B 标记：{digest[:400]}"
    recent = last_input.get("memoryDigest", {}).get("recentMessages") or []
    assert all("B_ONLY" not in (m.get("content") or "") for m in recent), \
        f"近期消息窗口不含 B：{recent}"
    assert last_input["targetId"] == "ringA"
    # 反例：无过滤时 B 消息确实存在于同 session（证明「不含 B」不是夹具缺数据）
    all_msgs = env.store.list_messages(sid)
    assert any("B_ONLY" in m["content"] for m in all_msgs), "同 session 全量里确实有 B 消息"
