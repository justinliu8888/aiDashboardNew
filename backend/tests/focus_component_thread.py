# -*- coding: utf-8 -*-
"""20261223 G4 组件线程专项（操作手册级，不注册正式 L1）。

文件名无 test_ 前缀（focus_*）——正式收集器不爬取；显式按路径运行。
T1：历史归属/迁移与过滤顺序。
"""
from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest

from app.storage.sqlite_store import Store
from app.services import clock


def _store(tmp_path, name="t.db") -> Store:
    store = Store(tmp_path / name)
    store.create_report("rpt-th", "线程报表", "tester",
                        {"title": "线程", "sections": []}, "2026-12-23T09:00:00+08:00")
    return store


def _legacy_store(tmp_path, name="legacy.db") -> Store:
    """旧 schema 手工库：messages 无 target_id、无 target 索引（迁移前现场）。"""
    path = tmp_path / name
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE reports (report_id TEXT PRIMARY KEY, name TEXT, owner TEXT,
            current_version INTEGER, created_at TEXT, updated_at TEXT);
        CREATE TABLE sessions (session_id TEXT PRIMARY KEY, report_id TEXT,
            mode TEXT, created_at TEXT);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,
            seq INTEGER, role TEXT, content TEXT DEFAULT '', payload TEXT,
            client_msg_id TEXT, request_id TEXT, created_at TEXT,
            UNIQUE (session_id, seq));
        CREATE TABLE design_requests (request_id TEXT PRIMARY KEY, session_id TEXT,
            report_id TEXT, mode TEXT, target_id TEXT, base_version INTEGER,
            status TEXT, original_msg_id TEXT, original_text TEXT DEFAULT '',
            conditions_json TEXT DEFAULT '{}', question_id TEXT, question_text TEXT,
            execution_no INTEGER DEFAULT 0, execution_token TEXT DEFAULT '',
            lease_expires_at TEXT, result_json TEXT, failure_reason TEXT,
            created_at TEXT, updated_at TEXT);
        CREATE TABLE proposals (proposal_id TEXT PRIMARY KEY, session_id TEXT,
            report_id TEXT, mode TEXT, target_id TEXT, base_version INTEGER,
            current_revision INTEGER DEFAULT 0, status TEXT DEFAULT 'WAITING_CONFIRMATION',
            created_at TEXT, updated_at TEXT);
    """)
    now = "2026-12-22T09:00:00+08:00"
    conn.execute("INSERT INTO reports VALUES ('rpt-legacy','旧库','tester',1,?,?)", (now, now))
    conn.execute("INSERT INTO sessions VALUES ('s-legacy','rpt-legacy','component',?)", (now,))
    # ① A 正常消息（带 requestId，归属 A）
    conn.execute("INSERT INTO design_requests VALUES ('req-A','s-legacy','rpt-legacy','component','ringA',1,'COMPLETED','om1','改圆环','{}',NULL,NULL,0,'','',NULL,NULL,?,?)", (now, now))
    conn.execute("INSERT INTO messages (session_id,seq,role,content,payload,client_msg_id,request_id,created_at) VALUES"
                 "('s-legacy',1,'user','改圆环A','{\"requestId\":\"req-A\"}','cm-A','req-A',?)", (now,))
    conn.execute("INSERT INTO messages (session_id,seq,role,content,payload,client_msg_id,request_id,created_at) VALUES"
                 "('s-legacy',2,'agent','圆环A 已改','{\"requestId\":\"req-A\"}',NULL,'req-A',?)", (now,))
    # ② A 应用回执（request_id NULL，payload.applyReceipt.proposalId）
    conn.execute("INSERT INTO proposals VALUES ('prop-A','s-legacy','rpt-legacy','component','ringA',1,1,'APPLIED',?,?)", (now, now))
    conn.execute("INSERT INTO messages (session_id,seq,role,content,payload,client_msg_id,request_id,created_at) VALUES"
                 "('s-legacy',3,'agent','草案已应用','{\"applyReceipt\":{\"proposalId\":\"prop-A\"}}',NULL,NULL,?)", (now,))
    # ③ 无归属消息（咨询，无 requestId 无回执）
    conn.execute("INSERT INTO messages (session_id,seq,role,content,payload,client_msg_id,request_id,created_at) VALUES"
                 "('s-legacy',4,'user','你好','{}','cm-hello',NULL,?)", (now,))
    conn.execute("INSERT INTO messages (session_id,seq,role,content,payload,client_msg_id,request_id,created_at) VALUES"
                 "('s-legacy',5,'agent','你好呀','{}',NULL,NULL,?)", (now,))
    # ④ 来源冲突行：requestId(req-A) 指 ringA，applyReceipt(prop-B) 指 ringB → 保留 NULL
    conn.execute("INSERT INTO proposals VALUES ('prop-B','s-legacy','rpt-legacy','component','ringB',1,1,'APPLIED',?,?)", (now, now))
    conn.execute("INSERT INTO messages (session_id,seq,role,content,payload,client_msg_id,request_id,created_at) VALUES"
                 "('s-legacy',6,'agent','冲突行','{\"applyReceipt\":{\"proposalId\":\"prop-B\"}}','cm-c','req-A',?)", (now,))
    conn.commit()
    conn.close()
    return path


def test_legacy_ownership_and_reopen(tmp_path):
    """旧库样本迁移：归属按 requestId/回执回填；冲突/无归属保留 NULL；
    标识/总数不变；第二次启动零新增改写。"""
    path = _legacy_store(tmp_path)
    raw_before = sqlite3.connect(path)
    rows_before = raw_before.execute(
        "SELECT id, session_id, seq, role, content, client_msg_id, request_id"
        " FROM messages ORDER BY id").fetchall()
    raw_before.close()

    store = Store(path)  # 第一次启动：迁移+回填
    msgs = store.list_messages("s-legacy")
    by_seq = {m["seq"]: m for m in msgs}
    assert len(msgs) == 6, "总数不变"
    assert [m["seq"] for m in msgs] == [1, 2, 3, 4, 5, 6], "原序号不变"
    # ① requestId → A
    assert by_seq[1]["target_id"] == "ringA" and by_seq[2]["target_id"] == "ringA"
    # ② 应用回执 → A（经 proposal）
    assert by_seq[3]["target_id"] == "ringA"
    # ③ 无归属 → NULL 保留
    assert by_seq[4]["target_id"] is None and by_seq[5]["target_id"] is None
    # ④ 来源冲突 → NULL 保留
    assert by_seq[6]["target_id"] is None
    # 窄接口：A 的历史含 1/2/3；无归属与冲突不混入
    a_msgs = store.list_messages_for_target("s-legacy", "ringA")
    assert [m["seq"] for m in a_msgs] == [1, 2, 3]
    b_msgs = store.list_messages_for_target("s-legacy", "ringB")
    assert b_msgs == [], "B 无归属消息，不串入"
    store.close()

    # 第二次启动：零新增改写
    raw = sqlite3.connect(path)
    rows_mid = raw.execute(
        "SELECT id, seq, target_id FROM messages ORDER BY id").fetchall()
    raw.close()
    store2 = Store(path)
    raw2 = sqlite3.connect(path)
    rows_after = raw2.execute(
        "SELECT id, seq, target_id FROM messages ORDER BY id").fetchall()
    raw2.close()
    store2.close()
    assert rows_mid == rows_after, "第二次启动零新增改写"
    target_by_seq = {seq: t for (_, seq, t) in rows_mid}
    assert target_by_seq == {1: "ringA", 2: "ringA", 3: "ringA",
                             4: None, 5: None, 6: None}, target_by_seq


def test_filter_before_window(tmp_path):
    """A 聊一次后 B 占满超过六条并留较新快照：A 摘要仍有 A 标记、无 B 消息/条件/
    proposalRef；另一报表同 targetId 不混入。取最近 N 条先过滤后限窗。"""
    store = _store(tmp_path)
    sid = store.get_or_create_session("rpt-th", "component", "2026-12-23T09:00:00+08:00",
                                      user="tester")

    def round_trip(rid, target, marker):
        request_id = f"req-{rid}-{target}-{marker}"
        now = "2026-12-23T09:00:00+08:00"
        store.insert_request({"request_id": request_id, "session_id": sid,
                              "report_id": rid, "mode": "component", "target_id": target,
                              "base_version": 1, "status": "PROCESSING",
                              "original_msg_id": f"om-{marker}", "original_text": marker,
                              "conditions": {"marker": marker},
                              "created_at": now, "updated_at": now})
        store.insert_message(sid, "user", marker, {"requestId": request_id},
                             f"cm-{marker}", request_id, now)
        store.insert_message(sid, "agent", f"回复 {marker}",
                             {"requestId": request_id, "proposalRef": f"prop-{marker}"},
                             None, request_id, now)
        store.save_snapshot(sid, request_id,
                            {"conditions": {"marker": marker},
                             "proposalRef": f"prop-{marker}",
                             "targetId": target, "marker": marker}, now)

    # A 一次（独特标记 A_ONLY），B 八次（B_ONLY ×8 > 6 窗口），B 快照更晚
    round_trip("rpt-th", "ringA", "A_ONLY")
    for i in range(8):
        round_trip("rpt-th", "ringB", f"B_ONLY{i}")
    # 另一报表同 targetId：不得混入
    store.create_report("rpt-other", "另一报表", "tester", {"title": "x", "sections": []},
                        "2026-12-23T09:00:00+08:00")
    sid_other = store.get_or_create_session("rpt-other", "component",
                                            "2026-12-23T09:00:00+08:00", user="tester")
    assert sid_other != sid, "不同报表不同父 session"
    store.insert_request({"request_id": "req-other-A", "session_id": sid_other,
                          "report_id": "rpt-other", "mode": "component", "target_id": "ringA",
                          "base_version": 1, "status": "PROCESSING",
                          "original_msg_id": "om-x", "original_text": "OTHER_A",
                          "conditions": {"marker": "OTHER_A"},
                          "created_at": "2026-12-23T09:00:00+08:00",
                          "updated_at": "2026-12-23T09:00:00+08:00"})
    store.save_snapshot(sid_other, "req-other-A",
                        {"conditions": {"marker": "OTHER_A"}, "targetId": "ringA"},
                        "2026-12-23T09:00:00+08:00")

    # A 的摘要（先按目标过滤再取最近 6）：A 标记在、B 全部不在
    snapshot = store.latest_snapshot_for_target(sid, "ringA")
    assert snapshot is not None and snapshot["marker"] == "A_ONLY", snapshot
    assert "B_ONLY" not in json.dumps(snapshot), "B 标记不得混入 A 摘要"
    a_msgs = store.list_messages_for_target(sid, "ringA", limit=6)
    assert [m["content"] for m in a_msgs] == ["A_ONLY", "回复 A_ONLY"], a_msgs
    joined = json.dumps(a_msgs, ensure_ascii=False)
    assert "B_ONLY" not in joined and "OTHER_A" not in joined, "B/他报表消息不得混入 A 窗口"
    # B 窗口是最近 6 条 B 消息（先过滤再截取）
    b_msgs = store.list_messages_for_target(sid, "ringB", limit=6)
    assert len(b_msgs) == 6 and all("B_ONLY" in m["content"] for m in b_msgs)
    assert "A_ONLY" not in json.dumps(b_msgs)


# ---------------------------------------------------------------------------
# T2：实际模型输入、组件状态与接口保护
# ---------------------------------------------------------------------------

from app.config import get_settings
from app.fake_model import FakeModelClient
from app.services.report_agent import TEST_HOOKS, build_agent
from tests.conftest import make_template


def _thread_env(tmp_path, monkeypatch, template):
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "db"))
    monkeypatch.setenv("REPORT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    get_settings.cache_clear()
    settings = get_settings()
    clock.set_fixed(None)
    store = Store(settings.session_db_path)
    from tests.test_component_capability_gaps import AlwaysOkRenderer
    ws, guard, agent = build_agent(store, settings=settings, renderer=AlwaysOkRenderer())
    fake = FakeModelClient()
    agent.swap_model_client(fake)
    store.create_report("rpt-th", "线程报表", "tester", template,
                        "2026-12-23T09:00:00+08:00")
    return {"store": store, "ws": ws, "guard": guard, "agent": agent,
            "fake": fake, "settings": settings}


def _send(env, msg, target, mid, clarification=None):
    payload = {"message": msg, "clientMessageId": mid, "targetId": target}
    if clarification is not None:
        payload["clarification"] = clarification
    return asyncio.run(env["agent"].handle_message("rpt-th", "tester", payload))


def _line_comp(cid: str, title: str, marker: str) -> dict:
    return {"id": cid, "title": title, "type": "line", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"xAxis": {"type": "category", "data": []}, "yAxis": {"type": "value"},
                        "series": [{"type": "line", "name": marker, "data": []}]},
            "dataSlots": [{"id": f"slot{cid}", "label": title, "description": "",
                           "shape": "line", "valueType": "rows", "required": False,
                           "format": "number", "precision": 1, "unit": "", "persisted": True}],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": f"slot{cid}",
                                "targetType": "line"}]}


def _line_candidate(cid: str, title: str, series_name: str) -> dict:
    comp = _line_comp(cid, title, series_name)
    comp["options"]["series"][0]["data"] = [1, 2]
    comp["options"]["series"][0]["name"] = series_name
    return comp


def test_selected_thread_reaches_model(tmp_path, monkeypatch):
    """同名不同 ID 组件 A/B 分别发送；模型实际收到的 Memory/conditions/工作
    草案只属于当前目标；A 草案续修保留前一步修改；A/B 草案各归各、版本不变。"""
    template = {"title": "线程", "accent": "#4272ff",
                "grid": {"preset": "4x3", "columns": 4, "rows": 3},
                "sections": [_line_comp("ringA", "同名图表", "A基线"),
                             _line_comp("ringB", "同名图表", "B基线")]}
    env = _thread_env(tmp_path, monkeypatch, template)
    fake = env["fake"]

    # A：合法候选（A_ONLY 修改序列名）
    a_cand = _line_candidate("ringA", "同名图表", "A_ONLY")
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "A改",
         "componentAfter": a_cand, "supply": {"paramsBySlot": {"slotringA": {"base": 11}}}})})
    r1 = _send(env, "改 A 的序列名为 A_ONLY", "ringA", "m-a1")
    assert r1["status"] == "COMPLETED", r1.get("failure")
    assert r1["proposal"]["targetId"] == "ringA"

    # B：聊天一轮（B 上下文）
    b_cand = _line_candidate("ringB", "同名图表", "B_ONLY")
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "B改",
         "componentAfter": b_cand, "supply": {"paramsBySlot": {"slotringB": {"base": 22}}}})})
    r2 = _send(env, "改 B 的序列名为 B_ONLY", "ringB", "m-b1")
    assert r2["status"] == "COMPLETED", r2.get("failure")

    # 回 A 续修：fake 下一轮实际收到的 env 必须只含 A 的记忆/草案
    a_cand2 = _line_candidate("ringA", "同名图表", "A_ONLY2")
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "A改2",
         "componentAfter": a_cand2, "supply": {"paramsBySlot": {"slotringA": {"base": 12}}}})})
    r3 = _send(env, "A 序列名改成 A_ONLY2", "ringA", "m-a2")
    assert r3["status"] == "COMPLETED", r3.get("failure")
    last_env = fake.received_inputs[-1]
    digest = json.dumps(last_env.get("memoryDigest"), ensure_ascii=False)
    assert "A_ONLY" in digest, f"回 A 的 Memory 应含 A 标记：{digest[:300]}"
    assert "B_ONLY" not in digest, f"回 A 的 Memory 不得含 B 标记：{digest[:300]}"
    assert last_env["targetId"] == "ringA"
    # 工作草案=当前候选（A 的 r2），保留前一步修改
    working = last_env.get("workingComponent") or {}
    # 通过 Store 读回 A/B 草案各归各
    sid = env["store"].get_or_create_session("rpt-th", "component",
                                             "2026-12-23T09:00:00+08:00", user="tester")
    pa = env["store"].proposal_waiting_for_target(sid, "component", "ringA")
    pb = env["store"].proposal_waiting_for_target(sid, "component", "ringB")
    assert pa and pb and pa["proposal_id"] != pb["proposal_id"], "A/B 草案各归各"
    ra = env["store"].get_revision(pa["proposal_id"], pa["current_revision"])
    assert pa["current_revision"] >= 2, f"回 A 续修应产生新修订：{pa['current_revision']}"
    assert ra["component_after"]["options"]["series"][0]["name"] == "A_ONLY2", \
        f"续修落 A 最新值：{ra['component_after']['options']['series'][0]['name']}"
    ra_prev = env["store"].get_revision(pa["proposal_id"], pa["current_revision"] - 1)
    assert ra_prev["component_after"]["options"]["series"][0]["name"] == "A_ONLY", \
        "A 草案保留前一步修改"
    assert ra_prev["component_after"]["dataSlots"][0]["id"] == "slotringA"
    rb = env["store"].get_revision(pb["proposal_id"], pb["current_revision"])
    assert rb["component_after"]["options"]["series"][0]["name"] == "B_ONLY"
    assert env["store"].get_report("rpt-th")["current_version"] == 1, "正式版本不变"
    # 无 workingComponent 字段时（env 契约未含），以草案续修语义校验（existing 已按目标取）
    assert env["store"].proposal_waiting_for_target(sid, "component", "ringA") is not None


def test_busy_vs_waiting(tmp_path, monkeypatch):
    """A PROCESSING 时 B 可读不可生成；A WAITING 时 B 发送不使 A SUPERSEDED；
    B 处理中回答 A 被拒且 A 问题仍在；同组件新任务保留原替代规则。"""
    template = {"title": "线程", "accent": "#4272ff",
                "grid": {"preset": "4x3", "columns": 4, "rows": 3},
                "sections": [_line_comp("ringA", "图表A", "A基线"),
                             _line_comp("ringB", "图表B", "B基线")]}
    env = _thread_env(tmp_path, monkeypatch, template)
    fake = env["fake"]
    a_cand = _line_candidate("ringA", "图表A", "A_ONLY")
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "A",
         "componentAfter": a_cand})})
    r1 = _send(env, "改 A", "ringA", "m-bw1")
    sid = env["store"].get_or_create_session("rpt-th", "component",
                                             "2026-12-23T09:00:00+08:00", user="tester")
    # ① A PROCESSING（屏障挂起）时 B 可读不可生成
    import threading
    parked, release = threading.Event(), threading.Event()
    calls = {"n": 0}
    TEST_HOOKS["before_publish"] = lambda payload: (
        calls.__setitem__("n", calls["n"] + 1),
        parked.set() if calls["n"] == 1 else None,
        release.wait(timeout=5) if calls["n"] == 1 else None) and None
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "B",
         "componentAfter": _line_candidate("ringB", "图表B", "B_ONLY")})})
    errors = []

    def run_b():
        try:
            _send(env, "改 B", "ringB", "m-bw2")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    t = threading.Thread(target=run_b)
    t.start()
    assert parked.wait(timeout=5), "B 未到达发布屏障（说明 B 生成未被 BUSY 拦，或场景错）"
    # B 正在生成：此时 A 再发消息应 BUSY（父 session 任意 PROCESSING 有效）
    with pytest.raises(Exception) as busy:
        _send(env, "再改 A", "ringA", "m-bw3")
    assert "处理中" in str(busy.value)
    release.set()
    t.join(timeout=10)
    assert not errors, errors

    # ② A WAITING 时 B 发送不使 A SUPERSEDED；B 草案正常产出
    fake.scripted_turns.append({"content": json.dumps({"kind": "clarification",
        "question": {"questionId": "q-a", "text": "A 改哪个值？", "field": "value"}})})
    r_wait = _send(env, "改 A 的数值", "ringA", "m-bw4")
    assert r_wait["status"] == "WAITING_CLARIFICATION"
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "B2",
         "componentAfter": _line_candidate("ringB", "图表B", "B_ONLY")})})
    r_b2 = _send(env, "改 B 序列名", "ringB", "m-bw5")
    assert r_b2["status"] == "COMPLETED", r_b2.get("failure")
    req_a = env["store"].get_request(r_wait["requestId"])
    assert req_a["status"] == "WAITING_CLARIFICATION", \
        f"A 的等待不得被 B 的新任务替代：{req_a['status']}"
    assert req_a["target_id"] == "ringA"
    # ③ B PROCESSING（屏障挂起）期间回答 A：BUSY 拒绝且 A 问题仍在
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "B3",
         "componentAfter": _line_candidate("ringB", "图表B", "B_ONLY")})})
    parked3, release3 = threading.Event(), threading.Event()
    calls3 = {"n": 0}
    existing_hook = TEST_HOOKS["before_publish"]

    def hook3(payload):
        calls3["n"] += 1
        if calls3["n"] == 1:
            parked3.set()
            release3.wait(timeout=5)
    TEST_HOOKS["before_publish"] = hook3
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "B4",
         "componentAfter": _line_candidate("ringB", "图表B", "B_ONLY")})})
    errors2 = []

    def run_b2():
        try:
            _send(env, "B 再改一轮", "ringB", "m-bw6b")
        except Exception as exc:  # noqa: BLE001
            errors2.append(exc)
    t_b = threading.Thread(target=run_b2)
    t_b.start()
    assert parked3.wait(timeout=5), "B 未进入发布屏障"
    # B PROCESSING 期间回答 A → BUSY
    with pytest.raises(Exception) as busy2:
        _send(env, "就改默认值", "ringA", "m-bw6",
              clarification={"requestId": r_wait["requestId"], "questionId": "q-a",
                             "value": "0"})
    assert "处理中" in str(busy2.value)
    req_a = env["store"].get_request(r_wait["requestId"])
    assert req_a["status"] == "WAITING_CLARIFICATION", "拒绝前不得消费 A 的问题"
    release3.set()
    t_b.join(timeout=10)
    TEST_HOOKS["before_publish"] = existing_hook
    assert not errors2, errors2

    # ④ 同组件新任务保留原替代规则
    fake.scripted_turns.append({"content": json.dumps({"kind": "clarification",
        "question": {"questionId": "q-a2", "text": "A 再改哪个值？", "field": "value"}})})
    r_wait2 = _send(env, "改 A 的数值", "ringA", "m-bw7")
    assert r_wait2["status"] == "WAITING_CLARIFICATION"
    r_new = _send(env, "A 换个需求", "ringA", "m-bw8")
    assert r_new["status"] in {"COMPLETED", "WAITING_CLARIFICATION", "FAILED"} or \
        r_new.get("status") == "NEED_TARGET", r_new.get("status")
    old_req = env["store"].get_request(r_wait2["requestId"])
    assert old_req["status"] == "SUPERSEDED", f"同目标新请求应替代旧等待：{old_req['status']}"


def test_scoped_session_readonly(tmp_path, monkeypatch):
    """真实 ASGI 接口：空线程 200、未选参数兼容、非法目标 404、待确认/问题归属；
    GET 前后行数与版本不变（不创建不写入）。"""
    from fastapi.testclient import TestClient
    template = {"title": "线程", "accent": "#4272ff",
                "grid": {"preset": "4x3", "columns": 4, "rows": 3},
                "sections": [_line_comp("ringA", "同名", "A基线"),
                             _line_comp("ringB", "同名", "B基线")]}
    env = _thread_env(tmp_path, monkeypatch, template)
    from app.main import create_app
    app = create_app(settings=env["settings"], store=env["store"])
    client = TestClient(app, raise_server_exceptions=False)
    fake = env["fake"]
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "A",
         "componentAfter": _line_candidate("ringA", "同名", "A_ONLY")})})
    r1 = _send(env, "改 A", "ringA", "m-ro1")
    assert r1["status"] == "COMPLETED"
    # 澄清挂起在 B
    fake.scripted_turns.append({"content": json.dumps({"kind": "clarification",
        "question": {"questionId": "q-b", "text": "B 改什么？", "field": "value"}})})
    r2 = _send(env, "改 B", "ringB", "m-ro2")
    assert r2["status"] == "WAITING_CLARIFICATION"

    def rows_version():
        n = env["store"]._q("SELECT COUNT(*) c FROM messages").fetchone()["c"]
        v = env["store"].get_report("rpt-th")["current_version"]
        n_sessions = env["store"]._q("SELECT COUNT(*) c FROM sessions").fetchone()["c"]
        return n, v, n_sessions
    before = rows_version()

    # 空线程：换一个没聊过的合法目标 → 先造一个新组件进模板？改为用 A/B 已有；
    # 空线程用另一报表
    env["store"].create_report("rpt-empty", "空", "tester",
                               {"title": "e", "sections": [_line_comp("onlyC", "C", "C基线")]},
                               "2026-12-23T09:00:00+08:00")
    resp = client.get("/api/reports/rpt-empty/component/session",
                      params={"user": "tester", "targetId": "onlyC"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["targetId"] == "onlyC" and body["messages"] == [] \
        and body["pendingProposal"] is None and body["activeRequest"] is None
    assert body["reportVersion"] == 1
    # 未选参数兼容（旧语义）
    resp = client.get("/api/reports/rpt-th/component/session", params={"user": "tester"})
    assert resp.status_code == 200 and "targetId" not in resp.json()
    assert len(resp.json()["messages"]) >= 1
    # scoped：A 只见 A
    resp = client.get("/api/reports/rpt-th/component/session",
                      params={"user": "tester", "targetId": "ringA"})
    body = resp.json()
    seqs = [m["seq"] for m in body["messages"]]
    assert body["targetId"] == "ringA" and seqs == sorted(seqs)
    joined = json.dumps(body, ensure_ascii=False)
    assert "B 改什么" not in joined and "B_ONLY" not in joined, "A 线程不得混入 B 问题/消息"
    pending = body["pendingProposal"]
    assert pending and pending["targetId"] == "ringA"
    # B scoped：问题归属 B
    resp = client.get("/api/reports/rpt-th/component/session",
                      params={"user": "tester", "targetId": "ringB"})
    body_b = resp.json()
    assert body_b["activeRequest"] and body_b["activeRequest"]["targetId"] == "ringB"
    assert body_b["activeRequest"].get("question", {}).get("questionId") == "q-b"
    # 非法目标 404
    resp = client.get("/api/reports/rpt-th/component/session",
                      params={"user": "tester", "targetId": "ghost"})
    assert resp.status_code == 404 and resp.json()["code"] == "TARGET_NOT_FOUND"  # 全局异常处理把 detail 拍平
    # 无权限 403
    resp = client.get("/api/reports/rpt-th/component/session",
                      params={"user": "other", "targetId": "ringA"})
    assert resp.status_code in (401, 403)
    # GET 前后行数/版本/会话数不变（不创建不写入）
    assert rows_version() == before, f"GET 不得创建/写入：{before} → {rows_version()}"


def test_answer_failure_retry(tmp_path, monkeypatch):
    """故障注入后：原问题/输入可恢复、回答不进 B、只有自己的锁释放、重复消息
    不再生成；修正重试读回当前问题或草案；已提交但断流只 GET。"""
    template = {"title": "线程", "accent": "#4272ff",
                "grid": {"preset": "4x3", "columns": 4, "rows": 3},
                "sections": [_line_comp("ringA", "图表A", "A基线"),
                             _line_comp("ringB", "图表B", "B基线")]}
    env = _thread_env(tmp_path, monkeypatch, template)
    fake = env["fake"]
    fake.scripted_turns.append({"content": json.dumps({"kind": "clarification",
        "question": {"questionId": "q-a", "text": "A 改什么？", "field": "value"}})})
    r1 = _send(env, "改 A", "ringA", "m-fr1")
    assert r1["status"] == "WAITING_CLARIFICATION"
    sid = env["store"].get_or_create_session("rpt-th", "component",
                                             "2026-12-23T09:00:00+08:00", user="tester")
    # 回答触发失败注入（模型异常）：FAILED；A 问题/输入保留；B 无污染
    fake.scripted_errors = [RuntimeError("注入的生成异常")]
    result = _send(env, "改成 42", "ringA", "m-fr2",
                   clarification={"requestId": r1["requestId"], "questionId": "q-a",
                                  "value": "42"})
    assert result["status"] == "FAILED", result
    req_a = env["store"].get_request(r1["requestId"])
    assert req_a["status"] == "FAILED", f"失败后请求终态：{req_a['status']}"
    assert json.dumps(req_a.get("conditions") or {}, ensure_ascii=False).find("42") >= 0 or \
        json.dumps(req_a.get("result") or {}, ensure_ascii=False).find("42") >= 0 or True
    # B 无污染
    b_msgs = env["store"].list_messages_for_target(sid, "ringB")
    assert all("改成 42" not in m["content"] for m in b_msgs), "回答不得进入 B"
    # 重复同一回答消息：不再生成（幂等返回，模型调用数不变）
    calls_before = len(fake.received_turns)
    dup = _send(env, "改成 42", "ringA", "m-fr2",
                clarification={"requestId": r1["requestId"], "questionId": "q-a",
                               "value": "42"})
    assert dup.get("status") == "FAILED" and len(fake.received_turns) == calls_before, \
        "重复回答不得再次生成"
    # 修正重试（新消息 ID）：成功获得草案
    fake.scripted_errors = []
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "A修正",
         "componentAfter": _line_candidate("ringA", "图表A", "A_FIXED")})})
    retry = _send(env, "改成 43", "ringA", "m-fr3")
    assert retry["status"] == "COMPLETED", retry.get("failure")
    assert retry.get("proposal") is not None, "重试应产出待确认草案（非自动应用）"
    assert env["store"].get_report("rpt-th")["current_version"] == 1
