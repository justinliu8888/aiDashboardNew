"""A/B（20261225 补修）：每回合决策证据与复核协议减耗。

A：每个继续/成功/拒绝/终止路径记录一条可关联的决策（白名单持久化，
新连接可读回）；受控时钟重建同一时间线——第三轮分别正常通过、缺项、
格式错误、过期身份、未满足；通过时无第四次调用；预算归零不调模型；
第四轮只余短窗时的取消与终态。明确标注模拟重建，不按事故硬编码秒数。

B：普通设计与复核输出分离；observation.review 与追加的 review-request
不重复下发完整清单；双入口共享同一份精简复核内容；复核必须逐条
findings+evidence，缺证据按格式缺陷要求补正。
"""
from __future__ import annotations

import asyncio
import copy
import functools
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import get_settings
from app.fake_model import FakeModelClient
from app.services import clock
from app.services.report_agent import build_agent
from app.storage.sqlite_store import Store
from tests.test_display_review import (
    FakeModelClient as _FMC,  # re-export safety
    _candidate_output, _ring_candidate, make_g4_env, make_settings,
    report_template, RING_REQS, RING_ROWS,
)


def _env(tmp_path, monkeypatch, *, budget=None, now=None):
    settings = make_settings(tmp_path, 18999)
    if budget is not None:
        settings.round_model_budget = budget
    env = make_g4_env(tmp_path, monkeypatch, settings)
    if now is not None:
        clock.set_fixed(now)
    return env


def _new_store(settings) -> Store:
    """独立新连接（决策持久化的读回核验不得复用写端连接）。"""
    return Store(settings.session_db_path)


from app.services.design_trace import DesignTraceService  # noqa: E402


class DesignTraceServiceView:
    """从新连接读回指定 trace 的全部事件（含 meta）。"""
    def __new__(cls, store, trace_id):
        events = store.list_trace_events(trace_id)
        return events


class _TraceObserver:
    """生产同形 observer：业务阶段写入持久 Trace（含白名单 meta）。"""

    def __init__(self, trace) -> None:
        self.trace = trace

    def stage(self, stage: str, status: str = "ok", summary: str | None = None, **fields):
        self.trace.bind(request_id=fields.get("requestId"), target_id=fields.get("targetId"))
        self.trace.observe(stage, status=status, summary=summary, **fields)

    async def model_delta(self, text: str, call_index: int) -> None:
        return None


def _env_with_trace(tmp_path, monkeypatch, *, budget=None):
    env = _env(tmp_path, monkeypatch, budget=budget)
    service = DesignTraceService(env["store"])
    trace = service.begin(user="tester", operation="component_design",
                          report_id="rpt-display", client_message_id="m")
    observer = _TraceObserver(trace)
    return env, observer




# ---------------------------------------------------------------------------
# 基本链：候选拒绝→修正→复核通过→收尾，决策持久化且新连接可读回
# ---------------------------------------------------------------------------

RING_TEXT = ("左侧两层圆环右侧明细，正常 74 #CCFF75、故障 13 #FF595E、"
             "危险 3 #FFD58A、未知 5 #D5E5F2、禁止 0 #000000，两环同向，"
             "隐藏数量为零的扇区和标签，圆心和右侧显示明细合计。")


def test_review_decision_trace_and_deadline(tmp_path, monkeypatch):
    now = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    env, observer = _env_with_trace(tmp_path, monkeypatch, budget=8)
    clock.set_fixed(now)
    trace_holder = [observer.trace.trace_id]
    bad = _ring_candidate()
    bad["slotReferences"][2]["slot"] = "metric:tb-total"  # 首候选确定性契约错误
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "candidate", "reply": "x", "summary": "初版", "componentAfter": bad,
        "supply": {"examples": {"groups": RING_ROWS},
                   "exampleRefs": {"groups": {"messageId": "current",
                                              "quote": "正常 74 #CCFF75"}}},
        "requirements": RING_REQS}, ensure_ascii=False)})
    env["fake"].scripted_turns.append({"content": _candidate_output(_ring_candidate())})
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "total=95"}],
        "omissions": []})})
    result = asyncio.run(env["agent"].handle_message(
        "rpt-display", "tester",
        {"message": RING_TEXT, "clientMessageId": "a-trace", "targetId": "comp-a"},
        observer=observer))
    assert result["status"] == "COMPLETED", json.dumps(result.get("failure"), ensure_ascii=False)[:300]
    assert result.get("proposal") is not None

    # ---- 从新连接读回（不复用写端连接）----
    fresh = _new_store(env["settings"])
    try:
        events = fresh.list_trace_events(trace_holder[0])
        decisions = [e for e in events if e.get("stage") == "decision"]
        kinds = [((e.get("meta") or {}).get("decisionKind")) for e in decisions]
        # 覆盖：候选拒绝（含路径）、复核待定、复核通过
        assert "candidate-rejected" in kinds, f"缺候选拒绝决策：{kinds}"
        assert "review-pending-direct" in kinds, f"缺复核待定决策：{kinds}"
        assert "review-accepted" in kinds, f"缺复核通过决策：{kinds}"
        rejected = next(e for e in decisions
                        if (e.get("meta") or {}).get("decisionKind") == "candidate-rejected")
        meta = rejected.get("meta") or {}
        assert meta.get("issuePath"), "拒绝决策必须携带字段路径"
        assert meta.get("trialCode") == "CANDIDATE_INVALID"
        assert meta.get("nextStep", "").startswith("resend:")
        accepted = next(e for e in decisions
                        if (e.get("meta") or {}).get("decisionKind") == "review-accepted")
        assert (accepted.get("meta") or {}).get("reviewId"), "复核通过决策关联 reviewId"
        assert (accepted.get("meta") or {}).get("trialRevision") is not None
        # 决策事件与模型调用序号关联（回包期决策带 callPhase）
        assert all((e.get("meta") or {}).get("callPhase") for e in decisions)
        # model_finished 记录耗时与剩余预算（可定位超时）
        finished = [e for e in events if e.get("stage") == "model_finished"]
        assert finished and all(
            (e.get("meta") or {}).get("remainingMs") is not None for e in finished)
    finally:
        fresh.close()


def _send(env, msg, target="comp-a", mid="m"):
    return asyncio.run(env["agent"].handle_message(
        "rpt-display", "tester",
        {"message": msg, "clientMessageId": mid, "targetId": target},
        observer=env.get("observer")))


# ---------------------------------------------------------------------------
# 受控时钟重建同一时间线（模拟重建，标注清晰）：第三轮五种裁决分支
# ---------------------------------------------------------------------------

def _timeline_env(tmp_path, monkeypatch, *, budget=6, sub="main"):
    env, observer = _env_with_trace(Path(tmp_path) / sub, monkeypatch, budget=budget)
    env["observer"] = observer
    env["fake"].scripted_turns.append({"content": _candidate_output(_ring_candidate())})
    return env


def _review_turn(review_id="PLACEHOLDER", **body):
    return {"content": json.dumps({"kind": "review", "reviewId": review_id,
                                   "findings": body.get("findings", []),
                                   "omissions": body.get("omissions", [])},
                                  ensure_ascii=False)}


def _last_decisions(env, trace_holder=None):
    """从新连接读回最近 trace 的决策事件（trace_holder[0] 可锁定 trace_id）。"""
    fresh = _new_store(env["settings"])
    try:
        runs = fresh.list_trace_runs(limit=10)
        assert runs, "trace run 已持久化"
        trace_id = (trace_holder[0] if trace_holder else runs[0]["trace_id"])
        events = fresh.list_trace_events(trace_id)
        return [e for e in events if e.get("stage") == "decision"]
    finally:
        fresh.close()


def test_timeline_third_call_accepts_no_fourth_call(tmp_path, monkeypatch):
    """第三轮（复核）正常通过：没有第四次模型调用。"""
    env = _timeline_env(tmp_path, monkeypatch, budget=6)
    before = len(env["fake"].received_turns)
    env["fake"].scripted_turns.append(_review_turn(
        findings=[{"requirementId": "req-total", "met": True, "evidence": "95"}]))
    result = _send(env, RING_TEXT, mid="tl-accept")
    assert result["status"] == "COMPLETED"
    calls = len(env["fake"].received_turns) - before
    assert calls == 2, f"候选+复核共两次调用（实际 {calls}），通过时不得有第四次"
    kinds = [(e.get("meta") or {}).get("decisionKind") for e in _last_decisions(env)]
    assert "review-accepted" in kinds


def test_timeline_third_call_branches_explain_next_step(tmp_path, monkeypatch):
    """缺项、格式错误、过期身份、未满足：每个分支决策能说清下一步。"""
    # 缺项
    env = _timeline_env(tmp_path, monkeypatch, budget=8, sub="tl-omit")
    env["fake"].scripted_turns.append(_review_turn(
        findings=[{"requirementId": "req-total", "met": True, "evidence": "95"}],
        omissions=[{"quote": "隐藏数量为零的扇区和标签", "suggest": "图形只读非零项"}]))
    env["fake"].scripted_turns.append(_review_turn(
        findings=[{"requirementId": "req-total", "met": True, "evidence": "95"},
                  {"requirementId": "req-omit-1", "met": True, "evidence": "4项"}]))
    result = _send(env, RING_TEXT, mid="tl-omit")
    assert result["status"] == "COMPLETED"
    kinds = [(e.get("meta") or {}).get("decisionKind") for e in _last_decisions(env)]
    assert "review-omitted" in kinds, kinds
    omitted = next(e for e in _last_decisions(env)
                   if (e.get("meta") or {}).get("decisionKind") == "review-omitted")
    assert (omitted.get("meta") or {}).get("omissionCount") == 1
    assert (omitted.get("meta") or {}).get("nextStep") == "resend:new-review-request"

    # 格式错误（findings 为空 → REVIEW_FORMAT）
    env = _timeline_env(tmp_path, monkeypatch, budget=8, sub="tl-format")
    env["fake"].scripted_turns.append(_review_turn(findings=[], omissions=[]))
    env["fake"].scripted_turns.append(_review_turn(
        findings=[{"requirementId": "req-total", "met": True, "evidence": "95"}]))
    result = _send(env, RING_TEXT, mid="tl-format")
    assert result["status"] == "COMPLETED"
    kinds = [(e.get("meta") or {}).get("decisionKind") for e in _last_decisions(env)]
    assert "review-review-format" in kinds, kinds

    # 过期身份（旧 reviewId → REVIEW_STALE）
    env = _timeline_env(tmp_path, monkeypatch, budget=8, sub="tl-stale")
    env["fake"].scripted_turns.append(_review_turn(review_id="STALE-OLD",
                                                   findings=[], omissions=[]))
    env["fake"].scripted_turns.append(_review_turn(
        findings=[{"requirementId": "req-total", "met": True, "evidence": "95"}]))
    result = _send(env, RING_TEXT, mid="tl-stale")
    assert result["status"] == "COMPLETED"
    kinds = [(e.get("meta") or {}).get("decisionKind") for e in _last_decisions(env)]
    assert "review-review-stale" in kinds, kinds

    # 未满足（met=false → REQUIREMENTS_UNMET）
    env = _timeline_env(tmp_path, monkeypatch, budget=8, sub="tl-unmet")
    env["fake"].scripted_turns.append(_review_turn(
        findings=[{"requirementId": "req-total", "met": False, "evidence": "只有 86"}]))
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "reply", "reply": "本轮无法满足该要求。"}, ensure_ascii=False)})
    result = _send(env, RING_TEXT, mid="tl-unmet")
    assert result["status"] == "COMPLETED"  # 明确回复也是合法终答
    decisions = _last_decisions(env)
    unmet = [e for e in decisions
             if (e.get("meta") or {}).get("decisionKind") == "review-requirements-unmet"]
    assert unmet, "未满足分支必须有决策"
    assert (unmet[0].get("meta") or {}).get("requirementId") == "req-total"


def test_deadline_before_call_no_model_invocation(tmp_path, monkeypatch):
    """轮次时间归零：不新调模型，旧有效草案与正式版本不变（受控模拟）。"""
    env = _timeline_env(tmp_path, monkeypatch, budget=8)
    agent = env["agent"]
    # 首次调用放行，之后一律 0 秒——模拟「进入下一轮前余量已耗尽」。
    monkeypatch.setattr(agent, "_round_seconds_left",
                        lambda started: 0.0 if len(env["fake"].received_turns) >= 1 else 600.0,
                        raising=False)
    result = _send(env, RING_TEXT, mid="tl-dead")
    assert result["status"] == "FAILED", "时间耗尽必须明确失败"
    assert result["failure"]["code"] == "DEADLINE_TIMEOUT"
    assert len(env["fake"].received_turns) == 1, "余量归零后不得再调模型"
    state = env["ws"].read_current("rpt-display", "tester")
    assert state["version"] == 1, "正式版本零写入"
    # 待复核暂存被丢弃：无待确认草案落库
    assert result.get("proposal") is None


def test_deadline_short_window_cancel(tmp_path, monkeypatch):
    """调用进入时只余极短窗口：等待被取消并进入明确终态（受控模拟，不靠竞速）。

    用第二次回合真实休眠的替身客户端模拟「模型迟迟未返回」：剩余窗口
    （0.05s）小于模型耗时（0.5s）→ wait_for 超时 → 取消并终态。"""
    env = _timeline_env(tmp_path, monkeypatch, budget=8)
    agent = env["agent"]
    calls = {"n": 0}
    fake = env["fake"]
    real_call_turn = fake.call_turn

    async def slow_second_call(messages, **kw):
        calls["n"] += 1
        if calls["n"] >= 2:
            await asyncio.sleep(0.5)  # 远超剩余窗口；wait_for 会取消
        return await real_call_turn(messages, **kw)

    fake.call_turn = slow_second_call

    def short_window(started):
        return 600.0 if calls["n"] == 0 else 0.05  # 第二次调用进入时只余 50ms

    monkeypatch.setattr(agent, "_round_seconds_left", short_window, raising=False)
    result = _send(env, RING_TEXT, mid="tl-short")
    assert result["status"] == "FAILED"
    assert result["failure"]["code"] in {"DEADLINE_TIMEOUT", "MODEL_CALL_FAILED"}
    assert calls["n"] >= 2, "第二次调用确实发起过（取消发生在等待中）"
    state = env["ws"].read_current("rpt-display", "tester")
    assert state["version"] == 1
    assert result.get("proposal") is None


# ---------------------------------------------------------------------------
# B：复核协议减耗（ observation.review 去重 + 双入口同一份精简内容）
# ---------------------------------------------------------------------------

def test_review_protocol_both_entries(tmp_path, monkeypatch):
    """工具与直接候选两条入口：完整清单每复核仅下发一次；observation.review
    只含状态+身份；两入口的 review-request 内容逐字段一致。"""
    collected = {}
    for entry in ("direct", "tool"):
        env = make_g4_env(Path(tmp_path) / entry, monkeypatch,
                          make_settings(Path(tmp_path) / entry, 18999))
        if entry == "direct":
            env["fake"].scripted_turns.append({"content": _candidate_output(_ring_candidate())})
        # tool 入口：首回合即工具调用（试做 REVIEW_PENDING 后再复核），
        # 不得再脚本多余候选，否则会二次试做并重复下发清单。
        env["fake"].scripted_turns.append({"content": json.dumps({
            "kind": "review", "reviewId": "PLACEHOLDER",
            "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
            "omissions": []})})
        if entry == "tool":
            tool_args = {"componentAfter": _ring_candidate(),
                         "supply": {"examples": {"groups": RING_ROWS},
                                    "exampleRefs": {"groups": {"messageId": "current",
                                                               "quote": "正常 74 #CCFF75、故障 13 #FF595E、"
                                                                          "危险 3 #FFD58A、未知 5 #D5E5F2、"
                                                                          "禁止 0 #000000"}}},
                         "requirements": RING_REQS}
            env["fake"].scripted_turns = [{"tool_calls": [
                {"id": "t1", "name": "trial_component_change", "arguments": tool_args}]}] + env["fake"].scripted_turns
        result = _send(env, RING_TEXT, mid=f"b-{entry}")
        assert result["status"] == "COMPLETED", json.dumps(result.get("failure"), ensure_ascii=False)[:250]
        # 每次复核恰好一份完整清单（review-request 用户消息计数）
        requests = []
        for turn in env["fake"].received_turns:
            for m in turn:
                if m.get("role") == "user":
                    try:
                        body = json.loads(str(m.get("content")))
                    except (json.JSONDecodeError, TypeError):
                        continue
                    if isinstance(body, dict) and body.get("role") == "review-request":
                        requests.append(body)
        assert len(requests) == 1, f"[{entry}] 完整清单应恰好一次（实际 {len(requests)}）"
        assert requests[0].get("requirements"), f"[{entry}] 完整清单应含要求"
        # 工具消息的 observation.review 不含完整 requirements（紧凑投影）
        tool_review = None
        for turn in env["fake"].received_turns:
            for m in turn:
                if m.get("role") == "tool":
                    try:
                        body = json.loads(str(m.get("content")))
                    except (json.JSONDecodeError, TypeError):
                        continue
                    review = (body or {}).get("review")
                    if isinstance(review, dict):
                        tool_review = review
        if entry == "tool":
            assert tool_review is not None and "requirements" not in tool_review, \
                f"工具消息不得重复完整清单：{tool_review}"
        # 紧凑事实：复核请求中 facts 不含完整数据行（只含计数/摘要）
        facts = requests[0].get("facts") or {}
        blob = json.dumps(facts, ensure_ascii=False)
        assert '"rows":' not in blob and '"label"' not in blob, \
            "复核事实不得携带完整数据行"
        collected[entry] = {"reviewId": requests[0].get("reviewId"),
                            "requirements": requests[0].get("requirements"),
                            "instruction": requests[0].get("instruction")}
    # 两入口同一份精简复核内容（同结构同要求）
    assert collected["direct"]["requirements"] == collected["tool"]["requirements"]
    assert collected["direct"]["instruction"] == collected["tool"]["instruction"]
    assert collected["direct"]["reviewId"]


# ---------------------------------------------------------------------------
# C1：明细、双环、两个总数必须追溯到同一组数据（20261225 任务书 §2.C）
# ---------------------------------------------------------------------------

def _linked_component(*, total_text_a="合计 {{slots.totalA}} 台",
                      total_text_b="明细合计 {{slots.totalA}}"):
    """双文本总数 + 双环 + 表格，全部声明来自同一 groups 源。"""
    comp = {
        "id": "comp-a", "title": "状态概览", "type": "custom",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 2},
        "custom": {"grid": {"columns": 2, "rows": 2, "gap": 6}, "padding": 8,
                   "overflow": "clip",
                   "items": [
                       {"id": "item-rings", "title": "构成", "type": "pie",
                        "layout": {"x": 0, "y": 0, "w": 1, "h": 2},
                        "options": {"series": [
                            {"type": "pie", "id": "外环", "name": "外环",
                             "radius": ["55%", "80%"], "data": []},
                            {"type": "pie", "id": "内环", "name": "内环",
                             "radius": ["35%", "50%"], "data": []}]}},
                       {"id": "item-total-a", "title": "圆心总数", "type": "text",
                        "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
                        "text": {"gap": 6, "overflow": "clip", "style": {},
                                 "blocks": [{"id": "tb-a", "format": "plain",
                                             "content": total_text_a, "style": {}}]}},
                       {"id": "item-total-b", "title": "右侧总数", "type": "text",
                        "layout": {"x": 1, "y": 1, "w": 1, "h": 1},
                        "text": {"gap": 6, "overflow": "clip", "style": {},
                                 "blocks": [{"id": "tb-b", "format": "plain",
                                             "content": total_text_b, "style": {}}]}}]},
        "dataSlots": [
            {"id": "detail", "label": "明细", "description": "", "shape": "pie",
             "valueType": "rows", "required": True, "format": "text", "precision": 1,
             "unit": "", "persisted": True},
            {"id": "totalA", "label": "明细合计", "description": "", "shape": "metric",
             "valueType": "number", "required": True, "format": "integer", "precision": 0,
             "unit": "", "persisted": True}],
        "slotReferences": [
            {"path": ["item-rings"], "slot": "chart", "slotId": "detail",
             "targetType": "pie", "nameField": "label", "valueField": "amount",
             "series": [{"seriesId": "外环"}, {"seriesId": "内环"}]},
            {"path": ["item-total-a"], "slot": "text:tb-a", "slotId": "totalA",
             "targetType": "text"},
            {"path": ["item-total-b"], "slot": "text:tb-b", "slotId": "totalA",
             "targetType": "text"}],
        "displayDataPlan": {"version": 1,
                            "datasets": [{"id": "groups", "source": "userExample",
                                          "rowKey": "key",
                                          "fields": {"key": "string", "label": "string",
                                                     "amount": "integer"}}],
                            "outputs": [
                                {"slotId": "detail", "from": "groups", "op": "project",
                                 "fields": ["key", "label", "amount"]},
                                {"slotId": "totalA", "from": "groups", "op": "sum",
                                 "field": "amount", "scope": "all"}]},
    }
    return comp


def test_linked_outputs_must_reconcile(tmp_path, monkeypatch):
    """静态写死 86（≠明细合计 95）必须在投影阶段逐路径拒绝；派生链 74→75
    两处总数都变 96；同名不同源不得合并；打乱一环顺序与单点错值被报。"""
    from app.services import simulated_data
    from app.services.display_data_plan import evaluate_display_data_plan
    from app.services.display_projection import verify_materialized

    rows = [{"key": "normal", "label": "正常", "amount": 74},
            {"key": "fault", "label": "故障", "amount": 13},
            {"key": "danger", "label": "危险", "amount": 3},
            {"key": "unknown", "label": "未知", "amount": 5},
            {"key": "forbidden", "label": "禁止", "amount": 0}]
    plan = _linked_component()["displayDataPlan"]

    # ---- 期望独立计算：合计 95；74→96 ----
    values, problems, _ = evaluate_display_data_plan(plan, {"groups": rows})
    assert problems == [] and values["totalA"] == 95
    rows_75 = [dict(rows[0], amount=75)] + rows[1:]
    values_96, _, _ = evaluate_display_data_plan(plan, {"groups": rows_75})
    assert values_96["totalA"] == 96, "74 改 75 后两个总数（同一输出）必须都变 96"

    # ---- 反例 ①：两个总数静态写死 86（两处相等也不行——必须等于同源 sum）----
    comp86 = _linked_component(total_text_a="总计 86", total_text_b="明细合计 86")
    issues = verify_materialized(comp86, comp86,
                                 declared_outputs={"detail": rows, "totalA": 95})
    static = [i for i in issues if i["details"]["code"] == "SCALAR_STATIC"]
    assert len(static) == 2, f"两个静态写死总数都要被报：{[i['path'] for i in issues]}"
    assert {i["path"] for i in static} == {
        "custom.items.item-total-a.text.blocks.tb-a",
        "custom.items.item-total-b.text.blocks.tb-b"}
    for i in static:
        assert i["details"]["expected"]["derived"] == 95
        assert i["details"]["actual"] in ("总计 86", "明细合计 86")

    # ---- 正例：两处都引用 {{slots.totalA}} → 填数后同为 95，零问题 ----
    good = _linked_component()
    results = {"detail": {"rows": values["detail"], "source": "displayPlan"},
               "totalA": {"value": 95, "source": "displayPlan"}}
    filled = simulated_data.apply_supply_to_component(copy.deepcopy(good), results)
    a = next(it for it in filled["custom"]["items"] if it["id"] == "item-total-a")
    b = next(it for it in filled["custom"]["items"] if it["id"] == "item-total-b")
    assert "95" in a["text"]["blocks"][0]["content"]
    assert "95" in b["text"]["blocks"][0]["content"]
    assert verify_materialized(good, filled,
                               declared_outputs={"detail": values["detail"], "totalA": 95}) == []

    # ---- 反例 ②：反向打乱一环顺序 → CATEGORY_MAPPING_CHANGED ----
    bad_order = copy.deepcopy(filled)
    rings = next(it for it in bad_order["custom"]["items"] if it["id"] == "item-rings")
    rings["options"]["series"][1]["data"] = list(reversed(rings["options"]["series"][1]["data"]))
    issues_order = verify_materialized(good, bad_order,
                                       declared_outputs={"detail": values["detail"],
                                                         "totalA": 95})
    assert any(i["details"]["code"] == "CATEGORY_MAPPING_CHANGED" for i in issues_order), \
        [i["message"] for i in issues_order]

    # ---- 反例 ③：单点错值（74→84）→ 系列数据与声明不符 ----
    bad_value = copy.deepcopy(filled)
    rings2 = next(it for it in bad_value["custom"]["items"] if it["id"] == "item-rings")
    rings2["options"]["series"][0]["data"][0]["value"] = 84
    issues_value = verify_materialized(good, bad_value,
                                       declared_outputs={"detail": values["detail"],
                                                         "totalA": 95})
    assert any(i["details"]["code"] in {"CATEGORY_MAPPING_CHANGED", "SERIES_DATA_LOST"}
               for i in issues_value), [i["message"] for i in issues_value]

    # ---- 同名不同源已在 G2 节点覆盖（95 vs 30 不合并）----


def test_actual_component_viewport(tmp_path, monkeypatch):
    """旧固定夹具兼容回归：双环同心、零值不出现、65/35、
    内容间距 6±2px；窄视口按声明滚动（无静默裁切/无放大外框）。"""
    import os
    import subprocess
    evidence = Path(os.environ.get("DISPLAY_TEST_EVIDENCE") or tmp_path)
    case_dir = evidence / "display-viewport-check"
    case_dir.mkdir(parents=True, exist_ok=False)
    # 独立静态服务（pytest 外壳启动，收尾只关自己的进程）
    import http.server
    import socketserver
    import threading
    import socket

    def free_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    port = free_port()
    frontend_root = Path(__file__).resolve().parents[2] / "frontend"
    handler = functools.partial(http.server.SimpleHTTPRequestHandler,
                                directory=str(frontend_root))
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        driver_path = frontend_root / "验证" / "display-viewport-check.cjs"
        proc = subprocess.run(
            ["node", str(driver_path), f"http://127.0.0.1:{port}/", str(case_dir)],
            capture_output=True, text=True, timeout=240,
            cwd=str(driver_path.parents[1]))
        (case_dir / "driver-run.json").write_text(json.dumps(
            {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr},
            ensure_ascii=False, indent=1), "utf-8")
        assert proc.returncode == 0, f"浏览器驱动失败：{proc.stdout[-1200:]}"
        results = json.loads((case_dir / "results.json").read_text("utf-8"))
        assert results.get("ok") is True, results
        assert results["evidenceKind"] == "compatibility-fixture"
        checks = {c["name"]: c["ok"] for c in results["checks"]}
        assert len(checks) == len(results["checks"]), results
        assert checks == dict.fromkeys((
            "标准视口渲染成功", "双环同心（内外半径嵌套）", "零值扇区不出现（图形 4 项）",
            "左 65% 分区（±2pp）", "文字内容底边到表格首行顶边 6±2px",
            "窄视口图表仍在（容器内自适应）", "窄视口按声明滚动（非静默裁切/非放大外框）",
        ), True), results
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


# ---------------------------------------------------------------------------
# D：澄清绕过与误拦截（20261225 任务书 §2.D， ClarificationGate 端到端）
# ---------------------------------------------------------------------------

def _gate_fixture():
    """受控夹具：色块 6px/24px 支持、边框色参考 #7894AA。"""
    from app.services.clarification_gate import ClarificationGate
    from tests.capability_clarification_c2 import claim, question
    text = ('表格第一列宽约 24px，颜色方块尺寸约 6px × 6px。'
            '边框采用 1px 半透明浅灰蓝色，参考颜色 #7894AA。')

    def make():
        return ClarificationGate(text, {}, {})

    def wrong_question():
        return question('边框不能指定颜色，色块不能设置尺寸，是否接受两项限制？',
                        [claim('cellStyle.borderColor', '#7894AA', 'color',
                               '参考颜色 #7894AA', 'reference', 'border')])
    return make, wrong_question


def test_clarification_bypass_and_recovery(tmp_path, monkeypatch):
    """五项：①改标签重复提交不放行、不提前合并 conditionsPatch；②仅申报边框
    但问题复述色块主张重复两次必须拒绝、支持事项不得出现在放弃选项；③参考色
    标 exact（strengthQuote=参考/含参考整句）不得升级，明确精确可升级、已接受
    默认不得重新升级；④驳回后真实对象歧义仍可询问，被拒问题改 reply 不得送出；
    ⑤协议结构化关联（claimId/field/sourceContext/matchMode 显式回传）。"""
    from app.services.clarification_gate import ClarificationGate

    make, wrong_question = _gate_fixture()

    # ---- ① 同一错误问题改标签：no reason → missing_information → target_selection ----
    gate = make()
    q1 = wrong_question()
    q1.pop('claims', None) if 'claims' in q1 else None
    bare = {'kind': 'clarification', 'question': wrong_question()['question']}
    r_bare = gate.check(bare)
    assert r_bare is not None, "无 claims 的问题必须要求补证据"
    relabel = {'kind': 'clarification', 'reason': 'missing_information',
               'question': wrong_question()['question']}
    r_relabel = gate.check(relabel)
    assert r_relabel is not None, "改成 missing_information 不得直接放行"
    issues_relabel = r_relabel.get('issues') or []
    assert any('重复提交' in x or '被驳回' in x for x in issues_relabel), issues_relabel
    relabel2 = {'kind': 'clarification', 'reason': 'target_selection',
                'question': wrong_question()['question']}
    r_relabel2 = gate.check(relabel2)
    assert r_relabel2 is not None, "改成 target_selection 不得直接放行"
    patch_probe = {'kind': 'clarification', 'reason': 'target_selection',
                   'conditionsPatch': {'borderColor': 'default'},
                   'question': dict(wrong_question()['question'], text='全新问题文本。')}
    assert gate.check(patch_probe) is not None, "conditionsPatch 不得提前合并"

    # ---- ② 误报混合主张（含「不支持」的色块）：重复两次必须拒绝，且支持
    #        事项不得出现在放弃选项里 ----
    from tests.capability_clarification_c2 import claim, question as cq
    gate2 = make()
    size_misreport = [claim('cellStyle.borderColor', '#7894AA', 'color',
                            '参考颜色 #7894AA', 'reference', 'border'),
                      claim('columns[].swatch.size', 6, 'px',
                            '颜色方块尺寸约 6px × 6px', 'approximate', 'size')]
    mixed_wrong = cq('色块尺寸与边框色都无法设置，是否接受限制？', size_misreport)
    mixed_wrong['question']['options'] = [
        {'value': 'giveup', 'label': '接受固定 6px 色块限制'},
        {'value': 'continue', 'label': '预览后决定'}]
    r_first = gate2.check(mixed_wrong)
    assert r_first is not None, "误报混合主张首次必须拒绝"
    facts_first = {f['claimId']: f['status'] for f in r_first.get('facts') or []}
    assert facts_first == {'border': 'limited', 'size': 'supported'}, facts_first
    # 同一问题重复提交（指纹命中）→ 第二次同样拒绝
    r_second = gate2.check(mixed_wrong)
    assert r_second is not None, "重复两次必须再次拒绝"
    issues_second = json.dumps(r_second.get('issues') or [], ensure_ascii=False)
    assert '重复' in issues_second, f"重复提交应被标记：{issues_second}"
    # 支持事项（6px 色块限制）不得出现在放弃选项里
    smuggled = cq('仅讨论边框，是否放弃色块？',
                  [claim('cellStyle.borderColor', '#7894AA', 'color',
                         '参考颜色 #7894AA', 'reference', 'border')])
    smuggled['question']['options'] = [
        {'value': 'giveup', 'label': '接受固定 6px 色块限制'},
        {'value': 'continue', 'label': '预览后决定'}]
    r_smug = gate2.check(smuggled)
    assert r_smug is not None, "支持事项不得出现在放弃选项"
    assert any('剔除' in x or '带入' in x for x in r_smug.get('issues') or []), \
        r_smug.get('issues')

    # ---- ③ 参考色标 exact：strengthQuote=参考/含参考整句 → 拒绝；明确精确 → 允许 ----
    gate3 = make()
    text3 = ('表格第一列宽约 24px，颜色方块尺寸约 6px × 6px。'
             '边框采用 1px 半透明浅灰蓝色，参考颜色 #7894AA。')
    ref_color = '参考颜色 #7894AA'
    for strength_quote in ('参考', text3):
        esc = {'kind': 'clarification', 'reason': 'capability_limit',
               'claims': [claim('cellStyle.borderColor', '#7894AA', 'color',
                                ref_color, 'exact', 'border')],
               'question': dict(wrong_question()['question'], text='边框必须精确？')}
        esc['claims'][0]['source']['strengthQuote'] = strength_quote
        r_esc = gate3.check(esc)
        assert r_esc is not None, f"strengthQuote={strength_quote!r} 不得升级为硬要求"
        issues = json.dumps(r_esc.get('issues') or [], ensure_ascii=False)
        assert '参考' in issues, f"应指出参考性表述不得升级：{issues}"
    # 用户明确要求精确：原文含精确语义句，strengthQuote 引用它 → 允许询问取舍
    exact_text = ('表格第一列宽约 24px，颜色方块尺寸约 6px × 6px。'
                  '边框必须精确为 #7894AA。')
    gate4 = ClarificationGate(exact_text, {}, {})
    # （20261226 交接）borderStyle.color 成为合法可行路径后：
    # - 旧位置 cellStyle.borderColor 的 exact 主张仍被拒，但拒绝原因是
    #   「存在可行表示（引导到 borderStyle.color）」，不再是「能力不可行」；
    # - 可行位置（table.borderStyle.color）的 exact 主张核对通过并放行。
    legacy_exact = {'kind': 'clarification', 'reason': 'capability_limit',
                    'claims': [claim('cellStyle.borderColor', '#7894AA', 'color',
                                     '边框必须精确为 #7894AA', 'exact', 'border')],
                    'question': dict(wrong_question()['question'],
                                     text='边框不能单独指定精确颜色，是否先预览主题边框？',
                                 options=[{'value': 'preview', 'label': '先预览主题边框'},
                                          {'value': 'revise', 'label': '修改边框要求'}])}
    legacy_exact['claims'][0]['source']['strengthQuote'] = '边框必须精确为 #7894AA'
    r_legacy = gate4.check(legacy_exact)
    assert r_legacy is not None and (r_legacy.get('issues') or []), \
        "旧位置 exact 主张应被引导到新合法路径（存在可行表示）"
    exact_ok = {'kind': 'clarification', 'reason': 'capability_limit',
                'claims': [claim('borderStyle.color', '#7894AA', 'color',
                                 '边框必须精确为 #7894AA', 'exact', 'border')],
                'question': dict(wrong_question()['question'],
                                 text='边框按参考色 #7894AA 精确配置，是否先预览？',
                                 options=[{'value': 'preview', 'label': '先预览主题边框'},
                                          {'value': 'revise', 'label': '修改边框要求'}])}
    exact_ok['claims'][0]['source']['strengthQuote'] = '边框必须精确为 #7894AA'
    # 首次提交返回事实反馈（空 issues = 核对通过），第二次返回 None = 放行询问
    r_first_exact = gate4.check(exact_ok)
    assert r_first_exact is not None and not (r_first_exact.get('issues') or []), \
        f"明确精确的核对应无缺陷：{json.dumps(r_first_exact, ensure_ascii=False)[:300]}"
    assert gate4.check(exact_ok) is None, "核对通过后应放行询问取舍"

    # 已接受默认（条件含默认）不得重新升级——条件键须含字段尾段
    # （borderStyle.color → 条件键 borderStyleColor，tokens 匹配 'color'）
    gate5 = ClarificationGate(exact_text, {'borderStyleColor': '已接受默认边框颜色'}, {})
    r_default = gate5.check(dict(exact_ok))
    assert r_default is not None, "已接受默认不得重新升级为硬要求"
    assert any('已接受默认' in x for x in r_default.get('issues') or []), r_default

    # 条件冲突（同字段已有取值）
    gate5b = ClarificationGate(exact_text, {'swatchSize': '6'}, {})
    conflict = dict(exact_ok)
    conflict['question'] = dict(conflict['question'], field='swatchSize')
    assert gate5b.check(conflict) is not None, "已有取值字段不得当作待解限制"

    # 回答后续跑：用户已答（接受默认）后，模型就剩余工作正常澄清可继续
    gate5c = ClarificationGate(exact_text, {'tableBorderStyle': '已接受默认边框'},
                               {}, answers=('就按默认边框，不纠结颜色。',))
    follow = {'kind': 'clarification', 'reason': 'missing_information',
              'question': {'questionId': 'q-next', 'field': 'choice',
                           'text': '边框按默认处理，是否还需要其他调整？',
                           'options': [{'value': 'continue', 'label': '继续'},
                                       {'value': 'revise', 'label': '调整要求'}]}}
    assert gate5c.check(follow) is None, "已确认回答后的正常澄清应允许后续跑"

    # ---- ④ 驳回后真实对象歧义仍可询问；被拒问题改 reply 不得送出 ----
    gate6 = make()
    r_wrong = gate6.check(dict(bare))
    assert r_wrong is not None
    # 真实对象歧义（旧合法协议：choice 双选项）不被历史 seen 阻断
    ordinary = {'kind': 'clarification',
                'question': {'questionId': 'q-choice', 'field': 'choice',
                             'text': '调整哪一项？',
                             'options': [{'value': '0', 'label': '当前'},
                                         {'value': '1', 'label': '其他'}]}}
    assert gate6.check(ordinary) is None, "合法对象选择不得被历史 seen 阻断"
    # 被拒问题全文改成 reply → reply 绕过检测命中
    rejected_text = wrong_question()['question']['text']
    assert gate6.matches_rejected(rejected_text) is True
    assert gate6.matches_rejected('这是一条普通咨询，与被拒问题无关。') is False

    # ---- ⑤ 协议结构化关联：facts 每条带 claimId/field/status/sourceContext/matchMode ----
    gate7 = make()
    claims_all = [claim('columns[].swatch.size', 6, 'px', '颜色方块尺寸约 6px × 6px',
                        'approximate', 'size'),
                  claim('cellStyle.borderColor', '#7894AA', 'color',
                        '参考颜色 #7894AA', 'reference', 'border')]
    mixed_q = cq('色块尺寸与边框色都无法设置？', claims_all)
    r_all = gate7.check(mixed_q)
    assert r_all is not None
    for f in r_all.get('facts') or []:
        assert {'claimId', 'field', 'status', 'sourceContext', 'matchMode'} <= set(f), \
            f"协议关联字段缺失：{sorted(f)}"
    print('D 五项全部通过')


def test_review_without_pending_redirects_or_salvages_candidate(tmp_path, monkeypatch):
    """无待定复核时输出 review：带 componentAfter → 按候选处理（试做推进）；
    不带 componentAfter → 明确退回并要求先提交候选。两种情况旧草案/版本不变
    直到候选真正通过。"""
    # ① 误标候选：review + componentAfter → 按候选试做 → REVIEW_PENDING → 复核
    env = make_g4_env(tmp_path / "salvage", monkeypatch,
                      make_settings(tmp_path / "salvage", 18999))  # 无预置候选
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "NOT-EXPECTED",
        "componentAfter": _ring_candidate(),
        "supply": {"examples": {"groups": RING_ROWS},
                   "exampleRefs": {"groups": {"messageId": "current",
                                              "quote": "正常 74 #CCFF75、故障 13 #FF595E、"
                                                         "危险 3 #FFD58A、未知 5 #D5E5F2、"
                                                         "禁止 0 #000000"}}},
        "requirements": RING_REQS}, ensure_ascii=False)})
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        "omissions": []}, ensure_ascii=False)})
    result = _send(env, RING_TEXT, mid="a-salvage")
    assert result["status"] == "COMPLETED", json.dumps(result.get("failure"), ensure_ascii=False)[:300]
    assert result.get("proposal") is not None, "误标候选应被回收为候选并产出草案"

    # ② 空 review（无候选、无待定复核）：明确退回，要求先提交候选；版本零写入
    env2 = make_g4_env(tmp_path / "empty-review", monkeypatch,
                       make_settings(tmp_path / "empty-review", 18999))
    env2["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "NOT-EXPECTED", "findings": [], "omissions": []},
        ensure_ascii=False)})
    result2 = _send(env2, RING_TEXT, mid="a-empty-review")
    # 核心断言：redirect 反馈必达；正式版本零写入（终态取决于预算内模型后续
    # 是否提交了合法候选——提交且通过不算违规，未提交则明确失败）。
    state2 = env2["ws"].read_current("rpt-display", "tester")
    assert state2["version"] == 1, "正式版本零写入"
    redirect = False
    for turn in env2["fake"].received_turns:
        for m in turn:
            if m.get("role") == "user" and "没有待定复核对象" in str(m.get("content")):
                redirect = True
    assert redirect, "无待定复核的 review 必须收到明确的重定向反馈"
    if result2["status"] != "COMPLETED":
        assert result2["failure"]["code"] in {"BUDGET_EXHAUSTED", "CANDIDATE_NOT_TRIALED"}
