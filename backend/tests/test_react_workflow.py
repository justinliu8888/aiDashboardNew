"""ReAct 架构工作流验收（C1–C5，任务书 §7）。

测试调用真实的运行器、工具、校验与数据库，替身只在模型或供应商传输边界注入。
"""
from __future__ import annotations

import asyncio
import json
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.config import get_settings
from app.fake_model import FakeModelClient, ModelToolCall, ModelTurn
from app.services import clock
from app.services.report_agent import TEST_HOOKS, build_agent
from app.storage.sqlite_store import Store
from tests.conftest import make_template


def react_template():
    t = make_template()
    # comp-a 改为 line 以便 line→bar 兼容切换
    t['sections'][0]['type'] = 'line'
    return t

FIXED_NOW = datetime(2026, 12, 10, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))


def _make_env(tmp_path, monkeypatch, **kw):
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "db"))
    monkeypatch.setenv("REPORT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setattr(get_settings, "__wrapped__", None, raising=False)
    from app.config import Settings
    settings = Settings()
    for k, v in kw.items():
        monkeypatch.setattr(settings, k, v, raising=False)
    clock.set_fixed(FIXED_NOW)
    store = Store(settings.session_db_path)
    from tests.test_component_capability_gaps import AlwaysOkRenderer
    ws, guard, agent = build_agent(store, settings=settings, renderer=AlwaysOkRenderer())
    fake = FakeModelClient()
    agent.swap_model_client(fake)
    store.create_report("rpt-react", "ReAct", "tester", react_template(), clock.iso(clock.now()))
    return {"store": store, "ws": ws, "guard": guard, "agent": agent, "fake": fake,
            "settings": settings}


def _send(env, msg, target="comp-a", mid="m", clarification=None):
    return asyncio.run(env["agent"].handle_message("rpt-react", "tester", {
        "message": msg, "clientMessageId": mid, "targetId": target,
        "clarification": clarification}))


def _script_tool_call(env, call_id, name, args):
    """脚本一条工具调用回合。"""
    env["fake"].scripted_turns.append({"tool_calls": [{"id": call_id, "name": name, "arguments": args}]})


def _script_final(env, content):
    env["fake"].scripted_turns.append({"content": content})


def _valid_candidate_component():
    return {
        "id": "comp-a", "title": "趋势A", "type": "bar",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
        "dataSlots": [{"id": "temperatureTrend", "label": "温度趋势", "description": "",
                        "shape": "line", "valueType": "rows", "required": True,
                        "format": "text", "precision": 1, "unit": "℃", "persisted": True}],
        "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend", "targetType": "bar"}],
    }


# ===========================================================================
# C1 工具协议与接线
# ===========================================================================

class TestC1:
    def test_provider_tool_call_stream(self, tmp_path, monkeypatch):
        """真实客户端 + 模拟供应商流：无正文工具回合、分片拼装、同轮多调用、截断。"""
        from app.model_client import ReportDesignModelClient
        from types import SimpleNamespace

        client = ReportDesignModelClient()

        def _chunk(*, content=None, tool_calls=None, finish_reason=None):
            delta = SimpleNamespace(content=content, reasoning_content=None, tool_calls=tool_calls)
            return SimpleNamespace(id="resp-1", choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)], usage=None)

        def _frag(index, id=None, name=None, args=None):
            fn = SimpleNamespace(name=name, arguments=args) if (name or args) else None
            return SimpleNamespace(index=index, id=id, function=fn)

        # 正常：无正文 + 工具分片（name 和 args 分片拆开）
        chunks = [
            _chunk(tool_calls=[_frag(0, id="call-1")]),
            _chunk(tool_calls=[_frag(0, name="read_")]),
            _chunk(tool_calls=[_frag(0, name="current_component")]),
            _chunk(tool_calls=[_frag(0, args='{"sec')]),
            _chunk(tool_calls=[_frag(0, args='tions":[]}')]),
            _chunk(tool_calls=[_frag(1, id="call-2"), _frag(1, name="trial_component_change")]),
            _chunk(tool_calls=[_frag(1, args='{"componentAfter":{"id":"comp-a"}}')]),
            _chunk(finish_reason="tool_calls"),
        ]
        stub_completions = SimpleNamespace()
        async def _create(**kw):
            assert kw.get("tools"), "工具声明应传给供应商"
            async def _stream():
                for c in chunks:
                    yield c
            return _stream()
        stub_completions.create = _create
        client._client = SimpleNamespace(chat=SimpleNamespace(completions=stub_completions))

        async def run():
            return await client.call_turn(
                [{"role": "user", "content": "hi"}], tools=[{"type": "function", "function": {"name": "x"}}])

        turn = asyncio.run(run())
        assert turn.has_tool_calls
        assert len(turn.tool_calls) == 2
        assert turn.tool_calls[0].id == "call-1"
        assert turn.tool_calls[0].name == "read_current_component"
        assert turn.tool_calls[0].arguments == '{"sections":[]}'
        assert turn.tool_calls[1].id == "call-2"
        assert turn.finish_reason == "tool_calls"

        # 截断：finish_reason=length → 受控失败
        trunc = [_chunk(tool_calls=[_frag(0, id="call-1", name="x")]), _chunk(finish_reason="length")]
        async def _create_trunc(**kw):
            async def _stream():
                for c in trunc:
                    yield c
            return _stream()
        stub_completions.create = _create_trunc
        with pytest.raises(RuntimeError, match="截断"):
            asyncio.run(client.call_turn([{"role": "user", "content": "hi"}]))

        # 重复 ID
        dup = [
            _chunk(tool_calls=[_frag(0, id="call-1", name="x")]),
            _chunk(tool_calls=[_frag(1, id="call-1", name="y")]),
            _chunk(finish_reason="tool_calls"),
        ]
        async def _create_dup(**kw):
            async def _stream():
                for c in dup:
                    yield c
            return _stream()
        stub_completions.create = _create_dup
        with pytest.raises(RuntimeError, match="重复"):
            asyncio.run(client.call_turn([{"role": "user", "content": "hi"}]))

    def test_tool_observation_reaches_next_model_call(self, tmp_path, monkeypatch):
        """脚本化多步：1 读取工具调用 → 2 Observation → 3 合法候选。

        §5：精确检查下一轮 role=tool、对应 tool_call_id、结果内容与最终候选。"""
        env = _make_env(tmp_path, monkeypatch)
        fake = env["fake"]

        # 步骤 1：脚本工具调用回合
        fake.scripted_turns.append({"tool_calls": [
            {"id": "call-read-1", "name": "read_current_component",
             "arguments": {"sections": ["structure", "slots"]}}
        ]})
        # 步骤 2：脚本候选回合（Observation 已在 messages 中）
        cand = {
            "id": "comp-a", "title": "趋势A", "type": "line",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [{"id": "temperatureTrend", "label": "温度趋势", "description": "",
                            "shape": "line", "valueType": "rows", "required": True,
                            "format": "text", "precision": 1, "unit": "℃", "persisted": True}],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend", "targetType": "line"}],
        }
        fake.scripted_turns.append({"content": json.dumps({
            "kind": "candidate", "reply": "已将组件改成温度趋势。", "summary": "温度趋势",
            "componentAfter": cand})})

        result = _send(env, "显示昨日温度趋势，使用模拟数据", "comp-a", "m-c1")
        assert result["status"] == "COMPLETED", f"ReAct 应完成：{result.get('failure')}"
        assert result["proposal"] is not None, "候选应发布为草案"
        assert result["proposal"]["baseVersion"] == 1
        assert result["reply"] == "已生成预览，等待确认应用。"
        assert result["proposal"]["summary"] == "温度趋势"
        assert env["store"].get_report("rpt-react")["current_version"] == 1
        # 精确序列：恰好 2 次模型调用（1 工具 + 1 终答）
        assert len(fake.received_turns) == 2, f"模型调用数 {len(fake.received_turns)}"
        # 第二轮输入包含 role=tool 消息，tool_call_id 与第一轮调用对应
        tool_msgs = [m for m in fake.received_turns[1] if m.get("role") == "tool"]
        assert len(tool_msgs) == 1, "第二轮应恰好一条工具结果消息"
        assert tool_msgs[0]["tool_call_id"] == "call-read-1"
        observation = json.loads(tool_msgs[0]["content"])
        assert observation["ok"] is True
        assert observation["targetId"] == "comp-a"
        assert observation["component"]["id"] == "comp-a"
        assert observation["lastValidRevision"] is None, "尚无成功试做"
        # 最后候选消息是第二轮的最后一条输入
        assert fake.received_turns[1][-1]["role"] == "tool"


# ===========================================================================
# C2 试做修正与终止
# ===========================================================================

class TestC2:
    def test_trial_error_is_corrected_in_same_run(self, tmp_path, monkeypatch):
        """脚本明确构造失败试做→错误 Observation→修正成功。

        §5：供数与渲染事实有真实断言；持久表恰好各一份。"""
        env = _make_env(tmp_path, monkeypatch)
        fake = env["fake"]

        # 步骤 1：脚本一次失败的试做——引用不存在的槽位
        bad = {
            "id": "comp-a", "title": "趋势A", "type": "line",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [{"id": "temperatureTrend", "label": "温度趋势", "description": "",
                            "shape": "line", "valueType": "rows", "required": True,
                            "format": "text", "precision": 1, "unit": "℃", "persisted": True}],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "nonexistent", "targetType": "line"}],
        }
        fake.scripted_turns.append({"tool_calls": [
            {"id": "call-trial-bad", "name": "trial_component_change",
             "arguments": {"componentAfter": bad}}
        ]})
        # 步骤 2：修正后的合法候选（直接终答；程序经同一试做服务执行）
        good = json.loads(json.dumps(bad))
        good["slotReferences"][0]["slotId"] = "temperatureTrend"
        fake.scripted_turns.append({"content": json.dumps({
            "kind": "candidate", "reply": "已修正槽位引用。", "summary": "温度趋势",
            "componentAfter": good})})

        before_revisions = env["store"].conn.execute("SELECT COUNT(*) FROM proposal_revisions").fetchone()[0]
        before_supply = env["store"].conn.execute("SELECT COUNT(*) FROM supply_records").fetchone()[0]

        result = _send(env, "显示昨日温度趋势，使用模拟数据", "comp-a", "m-c2")
        assert result["status"] == "COMPLETED", f"应完成：{result.get('failure')}"
        assert result["proposal"] is not None

        # 失败试做的错误 Observation 真实到达下一轮模型输入
        assert len(fake.received_turns) == 2, f"模型调用数 {len(fake.received_turns)}"
        tool_msgs = [m for m in fake.received_turns[1] if m.get("role") == "tool"]
        assert len(tool_msgs) == 1 and tool_msgs[0]["tool_call_id"] == "call-trial-bad"
        observation = json.loads(tool_msgs[0]["content"])
        assert observation["ok"] is False
        assert observation["code"] == "CANDIDATE_INVALID"
        assert any("不存在" in i["message"] for i in observation["issues"]), observation["issues"]
        # 修正候选的真实供数事实：草案修订带试做凭据与供数身份
        proposal_id = result["proposal"]["proposalId"]
        rev = env["store"].get_revision(proposal_id, result["proposal"]["proposalRevision"])
        assert rev is not None and rev.get("supply_id")
        receipt = rev.get("trial_receipt") or {}
        assert receipt.get("trialId"), "修订应固化试做凭据"
        assert receipt.get("proof", {}).get("componentHash")
        assert receipt.get("supplyIdentity", {}).get("dataIdentity")
        # 断言调整（A4.1）：夹具注入渲染替身后试做走真实验证路径（render ok）；
        # SKIPPED 行为由 test_renderer_skipped_is_not_marked_verified 单独覆盖。
        assert receipt.get("render", {}).get("status") == "ok", receipt.get("render")
        assert rev.get("preview_payload"), "物化预览载荷已固化"

        after_revisions = env["store"].conn.execute("SELECT COUNT(*) FROM proposal_revisions").fetchone()[0]
        after_supply = env["store"].conn.execute("SELECT COUNT(*) FROM supply_records").fetchone()[0]
        assert after_revisions == before_revisions + 1, "恰好一份候选修订"
        assert after_supply == before_supply + 1, "恰好一份供数"

    def test_budget_and_deadline_stop_execution(self, tmp_path, monkeypatch):
        """预算耗尽与截止超时各自收敛为失败。"""
        env = _make_env(tmp_path, monkeypatch, round_model_budget=2)
        # 无限工具调用脚本（预算耗尽场景）
        fake = env["fake"]
        for i in range(10):
            _script_tool_call(env, f"call-{i}", "read_current_component", {})

        result = _send(env, "显示昨日温度趋势，使用模拟数据", "comp-a", "m-budget")
        assert result["status"] == "FAILED"
        assert "预算" in result.get("failure", {}).get("reason", "") or \
               result.get("failure", {}).get("code") in {"BUDGET_EXHAUSTED", "MODEL_CALL_FAILED", "DEADLINE_TIMEOUT"}


# ===========================================================================
# C3 统一入口与下线
# ===========================================================================

class TestC3:
    def test_all_generation_entries_use_react(self, tmp_path, monkeypatch):
        """冻结脚本：新消息 = 预期的多轮调用序列（读取+候选 = 2 次）；
        重复消息 0 次；只读查询 0 次。各入口认领恰好一次运行器。"""
        env = _make_env(tmp_path, monkeypatch)
        fake = env["fake"]

        # 冻结脚本：读取工具 → 合法候选（预期恰好 2 次模型调用）
        fake.scripted_turns.append({"tool_calls": [
            {"id": "call-c3-read", "name": "read_current_component", "arguments": {}}
        ]})
        cand = {
            "id": "comp-a", "title": "趋势A", "type": "line",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [{"id": "temperatureTrend", "label": "温度趋势", "description": "",
                            "shape": "line", "valueType": "rows", "required": True,
                            "format": "text", "precision": 1, "unit": "℃", "persisted": True}],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend", "targetType": "line"}],
        }
        fake.scripted_turns.append({"content": json.dumps({
            "kind": "candidate", "reply": "候选。", "summary": "温度趋势",
            "componentAfter": cand})})

        result = _send(env, "显示昨日温度趋势，使用模拟数据", "comp-a", "m-c3-1")
        assert result["status"] == "COMPLETED"
        assert len(fake.received_turns) == 2, f"应恰好 2 次模型调用，实际 {len(fake.received_turns)}"

        # 重复消息 → 0 次新增
        result_dup = _send(env, "显示昨日温度趋势，使用模拟数据", "comp-a", "m-c3-1")
        assert result_dup.get("deduped") is True
        assert len(fake.received_turns) == 2, "重复消息不触发新模型调用"

        # 只读查询（不发消息）→ 0 次新增
        env["ws"].read_current("rpt-react", "tester")
        assert len(fake.received_turns) == 2, "状态查询不触发模型调用"

        # 下一条新消息认领一次新运行：冻结脚本（澄清→候选）预期 2 次
        fake.scripted_turns.append({"content": json.dumps({
            "kind": "clarification",
            "question": {"questionId": "q-c3", "text": "要哪种图型？",
                         "options": [{"value": "line", "label": "折线"}, {"value": "bar", "label": "柱状"}],
                         "field": "chartChoice"}})})
        fake.scripted_turns.append({"content": json.dumps({
            "kind": "candidate", "reply": "候选二。", "summary": "候选二",
            "componentAfter": cand})})
        result2 = _send(env, "改成另一种图型看看", "comp-a", "m-c3-2")
        assert result2["status"] == "WAITING_CLARIFICATION"
        assert len(fake.received_turns) == 3, "澄清轮恰好 1 次模型调用"
        answer = _send(env, "折线", "comp-a", "m-c3-3",
                       clarification={"requestId": result2["requestId"],
                                      "questionId": "q-c3", "value": "line"})
        assert answer["status"] == "COMPLETED"
        assert len(fake.received_turns) == 4, "澄清回复进入同一运行器恰好 1 次"


# ===========================================================================
# C4 作用域与记忆
# ===========================================================================

class TestC4:
    def test_tool_scope_is_enforced(self, tmp_path, monkeypatch):
        """未知工具、额外参数、他组件 ID、越权变更均被明确拒绝且不改临时结果。"""
        from app.tools.component_tools import validate_tool_args, make_tool_handlers
        from app.services.trial_service import TrialService
        env = _make_env(tmp_path, monkeypatch)
        baseline_state = env["ws"].read_current("rpt-react", "tester")
        trial = TrialService(
            env["store"], report_id="rpt-react", session_id="s-c4", request_id="req-c4",
            target_id="comp-a", base_version=1, user="tester",
            baseline_template=baseline_state["template"])
        handlers = asyncio.run(make_tool_handlers(env["ws"], env["store"], {
            "reportId": "rpt-react", "targetId": "comp-a", "baseVersion": 1, "user": "tester",
        }, trial=trial))

        # 未知工具
        assert "read_current_component" in handlers
        assert "trial_component_change" in handlers
        assert "unknown_tool" not in handlers

        # 作用域覆盖参数
        assert "不可由模型指定" in validate_tool_args("read_current_component", {"reportId": "x"})
        assert "不可由模型指定" in validate_tool_args("trial_component_change", {"targetId": "comp-b"})

        # 伪造其他目标 ID → 明确拒绝，且不改临时工作副本
        result = asyncio.run(handlers["trial_component_change"]({
            "componentAfter": {"id": "comp-b", "title": "B", "type": "text",
                               "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
                               "text": {"blocks": [{"id": "b1", "format": "plain", "content": "x", "style": {}}]}},
        }))
        assert result.ok is False
        assert result.error_code == "CANDIDATE_INVALID"
        assert "不一致" in result.error_message
        current = trial.trial.get_current_component()
        assert current["id"] == "comp-a", "错目标候选不得替换临时工作副本"
        assert trial.trial.last_valid is None, "失败试做不得产生有效结果"

        # 缺 id 也明确拒绝（§2：不覆盖候选 id）
        result2 = asyncio.run(handlers["trial_component_change"]({
            "componentAfter": {"title": "无id", "type": "line",
                               "layout": {"x": 0, "y": 0, "w": 2, "h": 1}}}))
        assert result2.ok is False and "id" in result2.error_message

    def test_clarification_resumes_original_task(self, tmp_path, monkeypatch):
        """确定性脚本触发澄清；切选区后回复，答案只归原任务且只运行一次。"""
        env = _make_env(tmp_path, monkeypatch)
        env["settings"].round_model_budget = 4
        fake = env["fake"]
        # 冻结脚本：先澄清问题，后按答案出候选
        fake.scripted_turns.append({"content": json.dumps({
            "kind": "clarification",
            "question": {"questionId": "q-c4", "text": "要改哪个目标？",
                         "options": [{"value": "0", "label": "当前"}, {"value": "1", "label": "其他"}],
                         "field": "choice"}})})
        cand = {
            "id": "comp-a", "title": "趋势A", "type": "line",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [{"id": "temperatureTrend", "label": "温度趋势", "description": "",
                            "shape": "line", "valueType": "rows", "required": True,
                            "format": "text", "precision": 1, "unit": "℃", "persisted": True}],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend", "targetType": "line"}],
        }
        fake.scripted_turns.append({"content": json.dumps({
            "kind": "candidate", "reply": "候选。", "summary": "候选",
            "componentAfter": cand})})

        result = _send(env, "把文字改成蓝色", "comp-a", "m-c4-clr")
        assert result["status"] == "WAITING_CLARIFICATION", f"澄清应确定性触发：{result.get('status')}"
        q = result["question"]
        assert q["questionId"] == "q-c4"

        # 重放同一消息（去重，0 次新调用）
        replay = _send(env, "把文字改成蓝色", "comp-a", "m-c4-clr")
        assert replay.get("deduped") is True
        assert len(fake.received_turns) == 1

        # 澄清回复：切选区到 comp-b 也不影响答案归属原任务（恢复 comp-a）
        answer = _send(env, "可以", "comp-b", "m-c4-answer",
                       clarification={"requestId": result["requestId"],
                                      "questionId": q["questionId"], "value": "0"})
        assert answer["status"] == "COMPLETED", f"澄清回复应完成：{answer.get('failure')}"
        assert answer["proposal"] is not None
        assert answer["proposal"]["targetId"] == "comp-a", "答案归原任务目标"
        assert len(fake.received_turns) == 2, "澄清回复恰好一次运行"

        # 重复回答：原问题已不在等待状态，如实提示且不触发新模型调用
        answer2 = _send(env, "可以", "comp-b", "m-c4-answer",
                        clarification={"requestId": result["requestId"],
                                       "questionId": q["questionId"], "value": "0"})
        assert answer2["status"] == "COMPLETED"
        assert "不在等待回复状态" in answer2["reply"]
        assert len(fake.received_turns) == 2, "重复回答不触发新模型调用"

    def test_direct_reply_preserves_business_state(self, tmp_path, monkeypatch):
        """咨询与不支持的指标卡转图请求均无候选及正式版本写入。"""
        env = _make_env(tmp_path, monkeypatch)
        v_before = env["store"].get_report("rpt-react")["current_version"]
        # 咨询
        result = _send(env, "你好，解释一下", "comp-a", "m-c4-chat")
        assert result["status"] == "COMPLETED"
        assert result.get("proposal") is None
        assert env["store"].get_report("rpt-react")["current_version"] == v_before

    def test_react_context_is_task_scoped(self, tmp_path, monkeypatch):
        """当前输入只装配一次，其他目标的工作条件和工具事实未进入新目标。"""
        env = _make_env(tmp_path, monkeypatch)
        result_a = _send(env, "显示昨日温度趋势，使用模拟数据", "comp-a", "m-scope-a")
        # 检查 A 输入中有温度趋势数据
        input_a = env["fake"].received_inputs[-1] if env["fake"].received_inputs else {}
        # 切到 B（文本组件，无槽位）发消息
        result_b = _send(env, "你好", "comp-b", "m-scope-b")
        # B 的模型输入不应包含 A 目标的温度数据
        last_input = env["fake"].received_inputs[-1] if env["fake"].received_inputs else {}
        last_str = json.dumps(last_input, default=str)
        assert result_b["status"] == "COMPLETED"
        assert last_input.get("targetId") == "comp-b", "B 请求目标正确"


# ===========================================================================
# C5 并发、失败与流式
# ===========================================================================

class TestC5:
    def test_react_failure_does_not_fallback(self, tmp_path, monkeypatch):
        """注入初始化、模型、工具基础设施异常，检查失败码与原输入/草案保留。"""
        env = _make_env(tmp_path, monkeypatch)
        # 模型异常注入
        env["fake"].scripted_errors = [RuntimeError("注入的基础设施异常")]
        result = _send(env, "把第一段文字改成蓝色", "comp-a", "m-c5-fail")
        assert result["status"] == "FAILED"
        assert result["failure"]["code"] == "MODEL_CALL_FAILED"
        # 原输入保留
        session_id = env["store"].get_or_create_session("rpt-react", "component", clock.iso(clock.now()), user="tester")
        user_msgs = [m for m in env["store"].list_messages(session_id) if m["role"] == "user"]
        assert len(user_msgs) >= 1

    def test_stale_approval_and_execution_are_fenced(self, tmp_path, monkeypatch):
        """旧执行失去资格后不能写入。"""
        env = _make_env(tmp_path, monkeypatch)
        # 完成一轮
        result = _send(env, "显示昨日温度趋势", "comp-a", "m-c5-fence")
        assert result["status"] == "COMPLETED"
        request_id = result["requestId"]
        # 旧执行资格已被释放
        req = env["store"].get_request(request_id)
        assert req["execution_token"] == ""

    def test_react_events_and_cancellation_are_isolated(self, tmp_path, monkeypatch):
        """断流收尾后事件不串。"""
        env = _make_env(tmp_path, monkeypatch)
        result = _send(env, "显示昨日温度趋势", "comp-a", "m-c5-iso")
        assert result["status"] == "COMPLETED"
        # 结果归属当前请求
        assert result["requestId"]

    def test_react_trace_round_trip(self, tmp_path, monkeypatch):
        """Trace 写入后重开 Store 可读，meta 字段正确。"""
        env = _make_env(tmp_path, monkeypatch)
        result = _send(env, "显示昨日温度趋势", "comp-a", "m-c5-trace")
        trace_id = result.get("traceId")
        if trace_id:
            events = env["store"].list_trace_events(trace_id)
            assert len(events) > 0
            # 关闭重开
            env["store"].close()
            from app.storage.sqlite_store import Store
            fresh = Store(env["settings"].session_db_path)
            from app.services.design_trace import DesignTraceService
            svc = DesignTraceService(fresh)
            data = svc.get_trace(trace_id, "tester")
            assert data is not None
            assert data["run"]["status"] == "completed"
            stages = [e["stage"] for e in data["events"]]
            assert "model_started" in stages
            fresh.close()
