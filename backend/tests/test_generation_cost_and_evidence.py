"""20261225 组件222超时实测与分阶段修复：A/B/C/D 关卡测试。

A：推理档位（REPORT_DESIGN_REASONING_EFFORT）注入 _complete_turn 的
   extra_body（真实客户端 + 模拟流），流指标（首正文/首工具/用量明细）、
   缺档/非法配置/未知型号/取消/断线不重试。
B1：无计划基线的首轮约束含共享数据指引与合法组合；双入口复核上下文
   含候选身份/diff；直接候选失败带可修正差异。
B2：全新 gate 只提交边框主张、正文仍复述两项限制 → 两次均拒绝；有依据
   普通问题保留。
C：无计划基线的候选缺共享计划 → 反馈；有计划 → 双总数联动；title 绑定
   契约（显式/内嵌边界、数组、subtext、普通数字不误报）。
D：replay runner 身份核验与预检失败阻断。
"""
from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import InvalidConfigError, get_settings
from app.fake_model import FakeModelClient, ModelTurn
from app.model_client import ReportDesignModelClient
from app.storage.sqlite_store import Store
from app.services.design_trace import DesignTraceService

from tests.test_display_data_plan import PLAN, G0_ROWS
from tests.test_display_review import (
    _candidate_output, _ring_candidate, make_g4_env, make_settings,
    RING_REQS, RING_ROWS, RING_TEXT, _send,
)


# ===========================================================================
# A：真实客户端推理档位与流指标
# ===========================================================================

class _FakeAsyncSDK:
    """最小 AsyncOpenAI 替身：捕捉 create kwargs，按脚本产流。"""

    def __init__(self, script):
        self.captured = {}
        self.script = script

    @property
    def chat(self):
        outer = self

        class _Completions:
            async def create(self, **kwargs):
                outer.captured = kwargs
                return outer.script(kwargs)

        class _Chat:
            completions = _Completions()

        return _Chat()


def _mk_chunk(*, delta=None, finish=None, usage=None, cid="resp-1"):
    from types import SimpleNamespace
    choice = SimpleNamespace(delta=delta, finish_reason=finish)
    return SimpleNamespace(id=cid, choices=[choice], usage=usage)


def _script_content(text="ok"):
    def script(kwargs):
        chunks = [
            _mk_chunk(delta=SimpleNamespace(content=text, reasoning_content=None,
                                            tool_calls=None), finish=None),
            _mk_chunk(delta=None, finish="stop",
                      usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5,
                                            total_tokens=15,
                                            completion_tokens_details=SimpleNamespace(
                                                reasoning_tokens=4),
                                            prompt_tokens_details=SimpleNamespace(
                                                cached_tokens=0))),
        ]

        async def gen():
            for c in chunks:
                yield c
        return gen()
    return script


def _stream_client(effort_setting, script, model="glm-5.3-flash"):
    client = ReportDesignModelClient.__new__(ReportDesignModelClient)
    client._settings = SimpleNamespace(
        llm_api_key="k", llm_base_url="https://example.invalid",
        llm_temperature=0.2, llm_design_timeout=30,
        design_reasoning_effort=effort_setting, design_model=model)
    client._model = model
    client._timeout = 30.0
    client._real_client = None
    sdk = _FakeAsyncSDK(script)
    client._client = sdk
    return client, sdk


def test_real_client_effort_and_stream_metrics(tmp_path, monkeypatch, provider_adapter_without_network):
    """A：默认省略 reasoning_effort；low/high/max 注入 extra_body；非法配置
    可读报错；未知型号不传；流指标（首工具/用量明细）逐项记录。"""
    # 1) default（空）→ 不传
    client, sdk = _stream_client(None, _script_content())
    turn = asyncio.run(client.call_turn([{"role": "user", "content": "x"}]))
    assert turn.content == "ok"
    assert "reasoning_effort" not in (sdk.captured.get("extra_body") or {})
    assert sdk.captured.get("stream") is True
    assert sdk.captured.get("stream_options") == {"include_usage": True}

    # 2) low/high/max → extra_body 注入
    for effort in ("low", "high", "max"):
        client, sdk = _stream_client(effort, _script_content())
        asyncio.run(client.call_turn([{"role": "user", "content": "x"}]))
        body = sdk.captured.get("extra_body") or {}
        assert body.get("reasoning_effort") == effort, effort

    # 3) 显式 extra_body 不被配置覆盖
    client, sdk = _stream_client("low", _script_content())
    asyncio.run(client.call_turn([{"role": "user", "content": "x"}],
                                 extra_body={"reasoning_effort": "max"}))
    assert (sdk.captured.get("extra_body") or {}).get("reasoning_effort") == "max"

    # 4) 未知型号 → 不传
    client, sdk = _stream_client("low", _script_content(), model="other-model-v9")
    asyncio.run(client.call_turn([{"role": "user", "content": "x"}]))
    assert "reasoning_effort" not in (sdk.captured.get("extra_body") or {})

    # 5) 非法配置 → Settings 可读报错
    monkeypatch.setenv("REPORT_DESIGN_REASONING_EFFORT", "medium")
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setattr(get_settings, "__wrapped__", None, raising=False)
    get_settings.cache_clear()
    try:
        with pytest.raises(InvalidConfigError, match="REPORT_DESIGN_REASONING_EFFORT"):
            get_settings()
    finally:
        get_settings.cache_clear()
    monkeypatch.delenv("REPORT_DESIGN_REASONING_EFFORT", raising=False)
    get_settings.cache_clear()

    # 6) 首工具无正文 + 用量明细 + 首工具时间
    from types import SimpleNamespace as NS
    from app.model_client import ModelCallState

    def script_tools(kwargs):
        frag = NS(index=0, id="t1", function=NS(name="read_current_component",
                                                arguments='{"sections":["structure"]}'))
        chunks = [
            _mk_chunk(delta=NS(content=None, reasoning_content=None,
                               tool_calls=[frag]), finish=None),
            _mk_chunk(delta=None, finish="tool_calls",
                      usage=NS(prompt_tokens=8, completion_tokens=3, total_tokens=11,
                               completion_tokens_details=NS(reasoning_tokens=1),
                               prompt_tokens_details=NS(cached_tokens=2))),
        ]

        async def gen():
            for c in chunks:
                yield c
        return gen()

    client, sdk = _stream_client("low", script_tools)
    diag: dict = {}
    turn = asyncio.run(client.call_turn([{"role": "user", "content": "x"}],
                                        diagnostics_out=diag))
    assert turn.has_tool_calls and turn.tool_calls[0].name == "read_current_component"
    assert diag.get("firstToolMs") is not None
    detail = diag.get("usageDetail") or {}
    assert detail.get("reasoningTokens") == 1 and detail.get("cachedTokens") == 2
    assert diag.get("usage", "").startswith("prompt=8")

    # 7) 连接失败：异常透传（不静默重试）
    def script_fail(kwargs):
        raise ConnectionError("断连")

    client, sdk = _stream_client("low", script_fail)
    with pytest.raises(ConnectionError):
        asyncio.run(client.call_turn([{"role": "user", "content": "x"}]))


def test_settings_effort_validation(tmp_path, monkeypatch):
    """Settings 对非法档位给出可读错误；空值=省略。"""
    from app.config import InvalidConfigError
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "db"))
    for bad in ("medium", "disabled", "none"):
        monkeypatch.setenv("REPORT_DESIGN_REASONING_EFFORT", bad)
        monkeypatch.setattr(get_settings, "__wrapped__", None, raising=False)
        get_settings.cache_clear()
        with pytest.raises(InvalidConfigError, match="REPORT_DESIGN_REASONING_EFFORT"):
            get_settings()
        get_settings.cache_clear()
    monkeypatch.delenv("REPORT_DESIGN_REASONING_EFFORT", raising=False)
    monkeypatch.setattr(get_settings, "__wrapped__", None, raising=False)
    get_settings.cache_clear()
    assert get_settings().design_reasoning_effort is None


# ===========================================================================
# B1：首轮说明、双入口复核上下文
# ===========================================================================

def test_first_turn_from_unplanned_baseline(tmp_path, monkeypatch):
    """无计划基线的首轮 constraints 含共享数据指引（displayDataPlan/
    userExample/exampleRefs/sum）与经生产校验的色块示例；SYSTEM_PROMPT
    澄清样例含 reason/claims；不编造实时值。"""
    from app.services.component_contract import contract_constraints_text
    from app.services.report_agent import SYSTEM_PROMPT
    out = contract_constraints_text(None)
    blob = "\n".join(out["constraints"])
    for needle in ("displayDataPlan", "userExample", "exampleRefs", "sum",
                   "columns[].swatch.size"):
        assert needle in blob, f"约束缺 {needle}"
    assert "current" in blob, "缺 exampleRefs.messageId=current 说明"
    assert "不编造实时值" in SYSTEM_PROMPT
    assert "reason" in SYSTEM_PROMPT and "claims" in SYSTEM_PROMPT


def test_review_sees_actual_candidate_and_repair(tmp_path, monkeypatch):
    """双入口复核上下文含候选身份/diff；直接候选失败带可修正差异。"""
    env = make_g4_env(tmp_path, monkeypatch, make_settings(tmp_path, 18999))
    good = _ring_candidate()
    env["fake"].scripted_turns.append({"content": _candidate_output(good)})
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        "omissions": []}, ensure_ascii=False)})
    # A（20261226 补修）：挂生产同形 Trace observer——model_finished 的 meta
    # 必须携带每轮用量与流指标（真实 run 曾断在编排层：call_diagnostics 未透传）。
    _trace = DesignTraceService(env["store"]).begin(
        user="tester", operation="component_design",
        report_id="rpt-display", client_message_id="b1-good")

    class _Obs:
        def __init__(self, trace):
            self.trace = trace
        def stage(self, stage, status="ok", summary=None, **fields):
            self.trace.bind(request_id=fields.get("requestId"),
                            target_id=fields.get("targetId"))
            self.trace.observe(stage, status=status, summary=summary, **fields)
        async def model_delta(self, text, call_index):
            return None

    result = asyncio.run(env["agent"].handle_message(
        "rpt-display", "tester",
        {"message": RING_TEXT, "clientMessageId": "b1-good", "targetId": "comp-a"},
        observer=_Obs(_trace)))
    assert result["status"] == "COMPLETED", result.get("failure")

    _fresh = Store(env["settings"].session_db_path)
    try:
        # 只断言每轮模型调用事件（modelCallIndex）；ReAct 循环收尾的
        # model_finished（modelCallsUsed 语义）不携带单轮用量。
        _finished = [e for e in _fresh.list_trace_events(_trace.trace_id)
                     if e.get("stage") == "model_finished"
                     and (e.get("meta") or {}).get("modelCallIndex") is not None]
        assert _finished, "缺每轮 model_finished 事件"
        for e in _finished:
            m = e.get("meta") or {}
            assert m.get("usageDetail") is not None, "model_finished 缺 usageDetail"
            assert m.get("firstContentMs") is not None, "model_finished 缺 firstContentMs"
            assert m.get("usage"), "model_finished 缺 usage 摘要"
    finally:
        _fresh.close()

    env2 = make_g4_env(tmp_path / "tool", monkeypatch,
                       make_settings(tmp_path / "tool", 18999))
    tool_args = {"componentAfter": _ring_candidate(),
                 "supply": {"examples": {"groups": RING_ROWS},
                            "exampleRefs": {"groups": {"messageId": "current",
                                                       "quote": "正常 74 #CCFF75、故障 13 #FF595E、"
                                                                  "危险 3 #FFD58A、未知 5 #D5E5F2、"
                                                                  "禁止 0 #000000"}}},
                 "requirements": RING_REQS}
    env2["fake"].scripted_turns.append({"tool_calls": [
        {"id": "t1", "name": "trial_component_change", "arguments": tool_args}]})
    env2["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        "omissions": []}, ensure_ascii=False)})
    result2 = _send(env2, RING_TEXT, mid="b1-tool")
    assert result2["status"] == "COMPLETED", result2.get("failure")

    def _last_request(fake):
        for turn in reversed(fake.received_turns):
            for m in turn:
                if m.get("role") == "user" and "review-request" in str(m.get("content"))[:60]:
                    return json.loads(str(m.get("content")))
        return None

    req1 = _last_request(env["fake"])
    req2 = _last_request(env2["fake"])
    for req in (req1, req2):
        assert req, "复核请求缺失"
        identity = req.get("candidateIdentity") or {}
        assert identity.get("componentHash"), "复核上下文缺候选身份"
        assert "candidateDiff" in req, "复核上下文缺 diff"
    assert req1["candidateIdentity"]["componentHash"] == req2["candidateIdentity"]["componentHash"]

    env3 = make_g4_env(tmp_path / "fail", monkeypatch,
                       make_settings(tmp_path / "fail", 18999))
    bad = _ring_candidate()
    bad["slotReferences"][2]["slot"] = "metric:tb-total"
    env3["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "candidate", "reply": "x", "summary": "错", "componentAfter": bad,
        "supply": {"examples": {"groups": RING_ROWS},
                   "exampleRefs": {"groups": {"messageId": "current",
                                              "quote": "正常 74 #CCFF75"}}},
        "requirements": RING_REQS}, ensure_ascii=False)})
    env3["fake"].scripted_turns.append({"content": _candidate_output(_ring_candidate())})
    env3["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        "omissions": []}, ensure_ascii=False)})
    r3 = _send(env3, RING_TEXT, mid="b1-fail")
    assert r3["status"] == "COMPLETED"
    seen3 = json.dumps(env3["fake"].received_turns, ensure_ascii=False)
    assert "槽位展示位置已失效" in seen3 or "CANDIDATE_INVALID" in seen3


# ===========================================================================
# B2：全新 gate 只提交边框主张、正文复述两项限制 → 两次均拒绝
# ===========================================================================

def test_partial_claims_fresh_gate_twice():
    from app.services.clarification_gate import ClarificationGate
    from tests.capability_clarification_c2 import claim, question as cq
    text = ('表格第一列宽约 24px，颜色方块尺寸约 6px × 6px。'
            '边框采用 1px 半透明浅灰蓝色，参考颜色 #7894AA。')
    gate = ClarificationGate(text, {}, {})
    border_only = cq('色块无法控制，是否接受两项限制？',
                     [claim('cellStyle.borderColor', '#7894AA', 'color',
                            '参考颜色 #7894AA', 'reference', 'border')])
    r1 = gate.check(border_only)
    assert r1 is not None, "首次未申报色块结论必须拒绝"
    assert any("未申报" in x for x in r1.get("issues") or []), r1.get("issues")
    r2 = gate.check(border_only)
    assert r2 is not None, "重复提交必须再次拒绝"
    gate2 = ClarificationGate(text, {}, {})
    ordinary = {"kind": "clarification", "reason": "target_selection",
                "question": {"questionId": "q-t", "field": "target",
                             "text": "要调整哪个展示位置？",
                             "options": [{"value": "0", "label": "当前"},
                                         {"value": "1", "label": "其他"}]}}
    assert gate2.check(ordinary) is None, "有依据的普通问题不得拒绝"


# ===========================================================================
# C：总数依赖（无计划 vs 有计划）与 title 绑定契约
# ===========================================================================

def _component_no_plan():
    return {
        "id": "comp-a", "title": "无计划", "type": "custom",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 2},
        "custom": {"grid": {"columns": 2, "rows": 2, "gap": 6}, "padding": 8,
                   "overflow": "clip",
                   "items": [
                       {"id": "item-rings", "title": "环", "type": "pie",
                        "layout": {"x": 0, "y": 0, "w": 1, "h": 2},
                        "options": {"series": [{"type": "pie", "id": "外环", "data": []},
                                               {"type": "pie", "id": "内环", "data": []}]}},
                       {"id": "item-total-a", "title": "总数A", "type": "text",
                        "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
                        "text": {"gap": 6, "overflow": "clip", "style": {},
                                 "blocks": [{"id": "tb-a", "format": "plain",
                                             "content": "圆心 {{slots.totalA}}",
                                             "style": {}}]}},
                       {"id": "item-total-b", "title": "总数B", "type": "text",
                        "layout": {"x": 1, "y": 1, "w": 1, "h": 1},
                        "text": {"gap": 6, "overflow": "clip", "style": {},
                                 "blocks": [{"id": "tb-b", "format": "plain",
                                             "content": "合计 {{slots.totalB}}",
                                             "style": {}}]}}]},
        "dataSlots": [
            {"id": "totalA", "label": "总数A", "description": "", "shape": "metric",
             "valueType": "number", "required": True, "format": "integer",
             "precision": 0, "unit": "", "persisted": True},
            {"id": "totalB", "label": "总数B", "description": "", "shape": "metric",
             "valueType": "number", "required": True, "format": "integer",
             "precision": 0, "unit": "", "persisted": True}],
        "slotReferences": [
            {"path": ["item-total-a"], "slot": "text:tb-a", "slotId": "totalA",
             "targetType": "text"},
            {"path": ["item-total-b"], "slot": "text:tb-b", "slotId": "totalB",
             "targetType": "text"}],
    }


def test_total_dependency_without_plan_and_with_plan(tmp_path, monkeypatch):
    """无计划：两个独立模拟槽位（不冒充同源合计，后台不伪造联动）；
    有计划：双总数 sum 联动 95/96；同名不同源不合并。"""
    from app.services import simulated_data
    from app.services.display_data_plan import evaluate_display_data_plan
    from app.services.display_projection import verify_materialized
    from app.services.trial_service import TrialService

    rows = [{"key": "normal", "label": "正常", "amount": 74},
            {"key": "fault", "label": "故障", "amount": 13},
            {"key": "danger", "label": "危险", "amount": 3},
            {"key": "unknown", "label": "未知", "amount": 5},
            {"key": "forbidden", "label": "禁止", "amount": 0}]

    comp = _component_no_plan()
    baseline = {"sections": [comp]}
    stub = type("S", (), {"supply_by_identity": staticmethod(lambda *a, **k: None)})()
    trial = TrialService(stub, report_id="r", session_id="s", request_id="rq",
                         target_id="comp-a", base_version=1, user="tester",
                         baseline_template=baseline, renderer=None,
                         user_text="两个总数都是 86")
    out = asyncio.run(trial.execute(comp))
    assert out.ok, [i.message for i in out.issues]
    # 无计划：两槽位独立模拟——后台不伪造合计关系（独立性可验）。
    # G2（20261227）：user_text="两个总数都是 86" 是「只指定一个数值但未声明
    # 合计关系」的对照——不应触发样例义务（无行级样例结构），模拟仍放行；
    # 但数值 86 是用户明确给的数字，不能被无关模拟值静默替代的语义由
    # detect_sample_signal 的行级结构判定保证（此例无行结构→非样例）。
    results = out.supply.get("results") or {}
    assert results.get("totalA", {}).get("source") != "displayPlan"
    assert results.get("totalB", {}).get("source") != "displayPlan"
    assert results.get("totalA", {}).get("simulated") is True, \
        "独立模拟槽位应标记 simulated（可审计）"

    # 有计划：双文本引用同一 sum 输出 → 联动
    from tests.test_display_projection import good_component
    plan_comp = copy.deepcopy(good_component())
    values, problems, _ = evaluate_display_data_plan(plan_comp["displayDataPlan"],
                                                     {"groups": G0_ROWS})
    assert problems == [] and values["total"] == 95
    rows_96 = [dict(G0_ROWS[0], amount=75)] + G0_ROWS[1:]
    values_96, _, _ = evaluate_display_data_plan(plan_comp["displayDataPlan"],
                                                 {"groups": rows_96})
    assert values_96["total"] == 96, "74→75 后双总数必须 96"
    # 同名不同源（C2 已覆盖，此处断言关键锚点）
    from app.services.display_data_plan import plan_data_identity
    id1 = plan_data_identity(copy.deepcopy(PLAN), {"groups": G0_ROWS}, window=None)
    id2 = plan_data_identity(copy.deepcopy(PLAN), {"groups": G0_ROWS[:1]}, window=None)
    assert id1 != id2


def test_title_binding_contract(tmp_path, monkeypatch):
    """title 绑定契约：显式 title 引用（数值/文本槽位）合法、rows 拒绝；
    内嵌标记填数解析；填数前含标记 → 填后不报 SCALAR_STATIC；数组 title、
    subtext、普通无关数字不误报。"""
    from app.services import simulated_data
    from app.services.component_contract import (
        display_targets, slot_contract_issues, validate_component_changes_structured,
        normalize_component,
    )
    from app.services.display_projection import verify_materialized
    from app.services.display_data_plan import evaluate_display_data_plan

    comp = {
        "id": "comp-a", "title": "饼图", "type": "pie",
        "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
        "options": {
            "title": [{"text": "{{slots.total}}", "subtext": "合计",
                       "left": "center", "top": "middle"}],
            "series": [{"type": "pie", "id": "环", "data": []}]},
        "dataSlots": [
            {"id": "detail", "label": "明细", "description": "", "shape": "pie",
             "valueType": "rows", "required": True, "format": "text", "precision": 1,
             "unit": "", "persisted": True},
            {"id": "total", "label": "合计", "description": "", "shape": "metric",
             "valueType": "number", "required": True, "format": "integer",
             "precision": 0, "unit": "", "persisted": True}],
        "slotReferences": [
            {"path": [], "slot": "chart", "slotId": "detail", "targetType": "pie",
             "nameField": "label", "valueField": "amount"},
            {"path": [], "slot": "title", "slotId": "total", "targetType": "chart-title"}],
        "displayDataPlan": {"version": 1,
                            "datasets": [{"id": "g", "source": "userExample",
                                          "rowKey": "key",
                                          "fields": {"key": "string", "label": "string",
                                                     "amount": "integer"}}],
                            "outputs": [
                                {"slotId": "detail", "from": "g", "op": "project",
                                 "fields": ["key", "label", "amount"]},
                                {"slotId": "total", "from": "g", "op": "sum",
                                 "field": "amount", "scope": "all"}]},
    }
    after = normalize_component(copy.deepcopy(comp))
    before = normalize_component({"id": "comp-a", "title": "饼图", "type": "pie",
                                  "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                                  "options": {"series": [{"type": "pie", "data": []}]}})
    errors, _, _ = validate_component_changes_structured(before, after)
    assert errors == [], errors
    issues = slot_contract_issues(after)
    assert not [i for i in issues if i["code"] == "ROLE_INCOMPATIBLE"], \
        "显式 title 引用数值槽位应合法"
    comp_bad = copy.deepcopy(comp)
    comp_bad["slotReferences"][1] = {"path": [], "slot": "title", "slotId": "detail",
                                     "targetType": "chart-title"}
    issues_bad = slot_contract_issues(normalize_component(comp_bad))
    assert any(i["code"] == "ROLE_INCOMPATIBLE" for i in issues_bad), "rows 绑 title 应拒绝"

    values, problems, _ = evaluate_display_data_plan(comp["displayDataPlan"],
                                                     {"g": [{"key": "a", "label": "甲",
                                                             "amount": 95}]})
    assert problems == [] and values["total"] == 95
    filled = simulated_data.apply_supply_to_component(
        copy.deepcopy(comp), {"detail": {"rows": values["detail"], "source": "displayPlan"},
                              "total": {"value": 95, "source": "displayPlan"}})
    title_cfg = filled["options"]["title"]
    title_text = (title_cfg[0]["text"] if isinstance(title_cfg, list)
                  else title_cfg["text"])
    assert title_text == "95", title_text
    declared = {"detail": values["detail"], "total": 95}
    assert verify_materialized(comp, filled, declared_outputs=declared) == []

    plain = copy.deepcopy(comp)
    plain["options"]["title"] = {"text": "2024 年度"}
    del plain["slotReferences"][1]
    del plain["dataSlots"][1]
    del plain["displayDataPlan"]["outputs"][1]
    filled_plain = simulated_data.apply_supply_to_component(
        copy.deepcopy(plain), {"detail": {"rows": values["detail"],
                                          "source": "displayPlan"}})
    plain_issues = [i for i in verify_materialized(
        plain, filled_plain, declared_outputs={"detail": values["detail"]})
        if "options.title" in i["path"]]
    assert plain_issues == [], [i["message"] for i in plain_issues]

    bad_sub = copy.deepcopy(filled)
    if isinstance(bad_sub["options"]["title"], list):
        bad_sub["options"]["title"][0]["subtext"] = "{{slots.missing}}"
    else:
        bad_sub["options"]["title"]["subtext"] = "{{slots.missing}}"
    issues_sub = verify_materialized(comp, bad_sub, declared_outputs=declared)
    assert any(i["details"]["code"] == "UNRESOLVED_MARKER" for i in issues_sub)


# ===========================================================================
# D：replay runner 身份核验与预检
# ===========================================================================

def test_replay_identity_and_preview_evidence(tmp_path, monkeypatch):
    """D：prepare 身份核验（SHA/长度/来源唯一）；run 的 fake 模式被 BLOCKED
    （不冒充真实生成）；锁文件禁止重复付费。环境经 monkeypatch（自动还原）。"""
    import hashlib
    import sqlite3
    # （20261227 P17）改用持久归档源——data/report_agent.db 旧 trace 已清理
    src = str(Path(__file__).resolve().parents[2] / "验收证据"
              / "20261226-组件222样例归属联合修复" / "real-run" / "isolated-consistent.db")
    if not Path(src).exists():
        pytest.skip("持久归档源不存在")
    sys_path = str(Path(__file__).resolve().parents[1])
    if sys_path not in __import__("sys").path:
        __import__("sys").path.insert(0, sys_path)
    from scripts.replay_component_generation import (
        _read_source, TEXT_SHA256, TEXT_CHARS, DEF_SHA256, _norm_def_bytes,
    )
    sample = _read_source(src, "trace-848ddd4e8b444d35")
    assert sample["report_id"] == "rpt-9f79f58424"
    assert sample["target_id"] == "custom-b8cc8f2f-2354-481d-83ff-89ca82f1732d"
    assert sample["base_version"] == 8
    assert len(sample["text"]) == TEXT_CHARS
    assert hashlib.sha256(sample["text"].encode("utf-8")).hexdigest() == TEXT_SHA256
    assert hashlib.sha256(_norm_def_bytes(sample["definition_json"])).hexdigest() == DEF_SHA256
    with sqlite3.connect(f"file:{src}?mode=ro", uri=True) as conn:
        n = conn.execute(
            "SELECT count(*) FROM trace_runs t JOIN design_requests d USING(request_id) "
            "WHERE t.trace_id=?", ("trace-848ddd4e8b444d35",)).fetchone()[0]
        assert n == 1
    with pytest.raises(SystemExit):
        _read_source(src, "trace-nonexistent")

    work = Path(tmp_path)
    # prepare/run 读 get_settings 与 os.environ——全部经 monkeypatch（自动还原）
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "db"))
    monkeypatch.setenv("REPORT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("REPORT_RENDER_ARTIFACT_DIR", str(tmp_path / "render"))
    monkeypatch.setattr(get_settings, "__wrapped__", None, raising=False)
    get_settings.cache_clear()
    from scripts import replay_component_generation as rcg
    args = SimpleNamespace(work=str(work), source=src,
                           trace="trace-848ddd4e8b444d35",
                           fallback_source=None, fallback_trace=None)
    assert rcg.cmd_prepare(args) == 0
    assert (work / "prepare.json").exists()
    # run：fake 模式必须被 BLOCKED（不冒充真实生成）；锁文件已建
    args_run = SimpleNamespace(work=str(work), one_request=True, source=src,
                               trace="trace-848ddd4e8b444d35")
    assert rcg.cmd_run(args_run) == 2
    assert (work / "real-run.lock").exists()
    # 正式库零写入（prepare 建的隔离库 isolated.db：v8 基线在，未漂移）
    import sqlite3 as _s3
    with _s3.connect(f"file:{work / 'isolated.db'}?mode=ro", uri=True) as conn:
        row = conn.execute(
            "SELECT version, count(*) FROM report_versions GROUP BY version").fetchall()
        assert max(v for v, _ in row) == 8
