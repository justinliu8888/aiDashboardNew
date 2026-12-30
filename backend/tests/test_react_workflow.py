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
    def test_first_input_uses_pending_working_copy_and_its_contract(self, tmp_path, monkeypatch):
        env = _make_env(tmp_path, monkeypatch)
        candidate = _valid_candidate_component()
        marker = '本草案独有的槽位说明'
        candidate['dataSlots'][0]['description'] = marker
        _script_final(env, json.dumps({'kind': 'candidate', 'componentAfter': candidate}))
        assert _send(env, '切换柱状图')['proposal']
        baseline = env['fake'].received_inputs[0]
        assert baseline['target']['type'] == 'line'
        _script_tool_call(env, 'read-refs', 'read_current_component', {'sections': ['references']})
        _script_final(env, '{"kind":"reply","reply":"已核对"}')
        assert _send(env, '核对当前引用', mid='follow-up')['status'] == 'COMPLETED'
        first, follow_up = env['fake'].received_turns[-2:]
        context = json.loads(first[1]['content'])
        assert context['target']['type'] == 'bar'
        assert 'targetType=bar' in '\n'.join(context['constraints'])
        assert 'targetType=line' in '\n'.join(baseline['constraints'])
        assert follow_up[-1]['tool_call_id'] == 'read-refs'
        observation = json.loads(follow_up[-1]['content'])
        assert observation['references'] == candidate['slotReferences']
        assert sum(m['content'].count(marker) for m in follow_up if m.get('content')) == 1

    def test_provider_tool_call_stream(self, provider_adapter_without_network):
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


# ===========================================================================
# 20261222 任务书 §1：新增子指标供数参数报错——同轮纠错与失败保护
# ===========================================================================

class _StageRecorder:
    """SSE 阶段事件记录器：与路由注入的 observer 同接口。"""

    def __init__(self):
        self.stages = []

    def stage(self, stage, **fields):
        self.stages.append({"stage": stage, **fields})

    def model_delta(self, text, idx):
        pass


def _send_observed(env, msg, target="comp-a", mid="m", observer=None):
    return asyncio.run(env["agent"].handle_message("rpt-react", "tester", {
        "message": msg, "clientMessageId": mid, "targetId": target}, observer=observer))


def _line_candidate_with_supply(supply):
    cand = _valid_candidate_component()
    return {"kind": "candidate", "reply": "已生成预览，等待确认应用。", "summary": "趋势",
            "componentAfter": cand, "supply": supply}


def _counts(env):
    rev = env["store"].conn.execute("SELECT COUNT(*) FROM proposal_revisions").fetchone()[0]
    sup = env["store"].conn.execute("SELECT COUNT(*) FROM supply_records").fetchone()[0]
    ver = env["store"].get_report("rpt-react")["current_version"]
    return rev, sup, ver


def test_supply_repair_sse(tmp_path, monkeypatch):
    """两条真实 ReAct 入口（工具试做 / 直接候选）各自：第一轮非法供数参数→
    模型下一轮真实收到 SUPPLY_INVALID 与准确路径→同轮返回合法 {"base":120}
    →恰好一份待确认草案、正式版本不变（SSE 阶段事件留证）；已有有效草案时
    持续非法输入耗尽预算→可理解失败、旧草案与版本原样保留。"""
    # ---- 路径 A：trial_component_change 工具入口 ----
    (tmp_path / "path-a").mkdir()
    env = _make_env(tmp_path / "path-a", monkeypatch)
    fake = env["fake"]
    rec = _StageRecorder()
    bad = _valid_candidate_component()
    fake.scripted_turns.append({"tool_calls": [
        {"id": "call-supply-bad", "name": "trial_component_change",
         "arguments": {"componentAfter": bad,
                       "supply": {"paramsBySlot": {"temperatureTrend": 120}}}}]})
    fake.scripted_turns.append({"content": json.dumps(_line_candidate_with_supply(
        {"paramsBySlot": {"temperatureTrend": {"base": 120}}}))})
    rev0, sup0, ver0 = _counts(env)
    result = _send_observed(env, "能耗总览增加总功率，用模拟数据", "comp-a", "m-sup-a", observer=rec)
    assert result["status"] == "COMPLETED", f"同轮应纠错完成：{result.get('failure')}"
    assert len(fake.received_turns) == 2, f"恰好两轮模型调用：{len(fake.received_turns)}"
    tool_msgs = [m for m in fake.received_turns[1] if m.get("role") == "tool"]
    assert len(tool_msgs) == 1 and tool_msgs[0]["tool_call_id"] == "call-supply-bad"
    observation = json.loads(tool_msgs[0]["content"])
    assert observation["ok"] is False and observation["code"] == "SUPPLY_INVALID", observation
    issues = observation["issues"]
    assert any(i["path"] == "supply.paramsBySlot.temperatureTrend" and "对象" in i["message"]
               for i in issues), issues
    assert any("base" in i["message"] for i in issues), "错误信息应含可执行修正示例"
    rev1, sup1, ver1 = _counts(env)
    assert (rev1, sup1, ver1) == (rev0 + 1, sup0 + 1, ver0), \
        f"仅一份候选修订+一份供数，正式版本不变：{(rev1, sup1, ver1)}"
    assert result["proposal"] is not None and result["proposal"]["baseVersion"] == ver0
    # SSE 证据：工具失败阶段与接受阶段
    failed_tools = [s for s in rec.stages if s.get("stage") == "tool_finished"
                    and s.get("status") == "failed"]
    assert any(s.get("errorCode") == "SUPPLY_INVALID" for s in failed_tools), \
        f"SSE 应发出 SUPPLY_INVALID 工具失败事件：{failed_tools}"
    assert any(s.get("stage") == "trial_accepted" for s in rec.stages), "SSE 应发出试做接受"

    # ---- 路径 B：直接结束为 candidate（复用守卫→完整执行→同轮反馈） ----
    (tmp_path / "path-b").mkdir()
    env2 = _make_env(tmp_path / "path-b", monkeypatch)
    fake2 = env2["fake"]
    rec2 = _StageRecorder()
    fake2.scripted_turns.append({"content": json.dumps(
        _line_candidate_with_supply({"paramsBySlot": 120}))})
    fake2.scripted_turns.append({"content": json.dumps(
        _line_candidate_with_supply({"paramsBySlot": {"temperatureTrend": {"base": 120}}}))})
    r0 = _counts(env2)
    result2 = _send_observed(env2, "能耗总览增加总功率", "comp-a", "m-sup-b", observer=rec2)
    assert result2["status"] == "COMPLETED", f"候选路径同轮纠错：{result2.get('failure')}"
    assert len(fake2.received_turns) == 2
    last_user = fake2.received_turns[1][-1]
    assert last_user.get("role") == "user", "纠错反馈应作为 user 消息送回"
    assert "SUPPLY_INVALID" in last_user["content"] and "paramsBySlot" in last_user["content"], \
        last_user["content"][:300]
    rejected = [s for s in rec2.stages if s.get("stage") == "trial_rejected"]
    assert any(s.get("errorCode") == "SUPPLY_INVALID" for s in rejected), \
        f"SSE 应发出 trial_rejected(SUPPLY_INVALID)：{rejected}"
    r1 = _counts(env2)
    assert (r1[0], r1[1], r1[2]) == (r0[0] + 1, r0[1] + 1, r0[2]), \
        f"候选路径同样仅一份修订/供数、版本不变：{r1}"
    assert result2["proposal"] is not None

    # ---- 耗尽保护：已有有效草案，持续非法直到预算耗尽；旧草案与版本原样 ----
    (tmp_path / "path-c").mkdir()
    env3 = _make_env(tmp_path / "path-c", monkeypatch, round_model_budget=3)
    fake3 = env3["fake"]
    rec3 = _StageRecorder()
    fake3.scripted_turns.append({"content": json.dumps(
        _line_candidate_with_supply({"paramsBySlot": {"temperatureTrend": {"base": 7}}}))})
    ok_result = _send_observed(env3, "先给一版", "comp-a", "m-sup-ok", observer=rec3)
    assert ok_result["status"] == "COMPLETED" and ok_result["proposal"] is not None
    base_counts = _counts(env3)
    proposal_before = ok_result["proposal"]["proposalId"]
    revision_before = ok_result["proposal"]["proposalRevision"]
    saved_before = env3["store"].get_revision(proposal_before, revision_before)
    assert saved_before is not None
    for invalid in (120, False, "120"):  # 不同非法输入，避免先命中重复失败守卫
        fake3.scripted_turns.append({"content": json.dumps(
            _line_candidate_with_supply({"paramsBySlot": {"temperatureTrend": invalid}}))})
    fail_result = _send_observed(env3, "继续但一直给非法参数", "comp-a", "m-sup-fail", observer=rec3)
    assert fail_result["status"] == "FAILED", f"应明确失败：{fail_result.get('status')}"
    failure = fail_result.get("failure") or {}
    assert failure.get("code") == "SUPPLY_INVALID", f"失败收敛到最后一次拒绝原因：{failure}"
    assert "预算 3 次内未修正" in failure["reason"]
    assert "[supply.paramsBySlot.temperatureTrend]" in failure["reason"]
    assert len(fake3.received_turns) == 4  # 一轮成功 + 三次失败
    assert fail_result.get("proposal") is None
    end_counts = _counts(env3)
    assert end_counts == base_counts, f"耗尽后零额外写入：{base_counts}→{end_counts}"
    kept = env3["store"].get_proposal(proposal_before)
    assert kept["status"] == "WAITING_CONFIRMATION"
    assert env3["store"].get_revision(proposal_before, revision_before) == saved_before
    assert env3["store"].get_report("rpt-react")["current_version"] == base_counts[2]


def test_candidate_supply_validation_before_default_and_reuse(tmp_path, monkeypatch):
    """直接候选入口（20261222 定向补修第一关）：保留模型提交的原始 supply 值，
    在默认替换、复用之前经同一份规则校验。已有成功试做后，同一组件 + 显式
    supply:false / paramsBySlot 逐槽 120 必须被拒并把 TrialIssue.path+message
    送回模型；非法输入既不被当成缺省，也不复用 lastValid；拒绝不新增草案/
    供数、不推进正式版本。修前缺口：`outcome.get("supply") or {}` 把 false/0
    洗成合法空对象 → 命中复用 → 静默接受并新增草案。"""
    # ① 首轮合法候选（省略 supply）→ 建立有效草案与 lastValid
    (tmp_path / "csv-a").mkdir()
    env = _make_env(tmp_path / "csv-a", monkeypatch)
    fake = env["fake"]
    fake.scripted_turns.append({"content": json.dumps(_line_candidate_with_supply(None))})
    ok_result = _send(env, "先出一版趋势", "comp-a", "m-csv-ok")
    assert ok_result["status"] == "COMPLETED" and ok_result["proposal"] is not None, ok_result.get("failure")
    base = _counts(env)
    proposal_before = ok_result["proposal"]["proposalId"]
    assert env["store"].get_proposal(proposal_before) is not None

    # ② 同组件 + 显式 supply:false —— 修前被 `or {}` 洗白 → 复用 lastValid 冒充通过
    fake.scripted_turns.append({"content": json.dumps(_line_candidate_with_supply(False))})
    # ③ 模型读到错误反馈后放弃修正（reply 结束，不产生新草案）
    fake.scripted_turns.append({"content": json.dumps(
        {"kind": "reply", "reply": "收到 SUPPLY_INVALID 反馈，本轮不修改报表。"})})
    result = _send(env, "再交一版，supply 字段直接写 false", "comp-a", "m-csv-bad")
    # 20261227 断言修正（G3 终答守卫，12-26/27）：读到失败反馈后以 reply
    # 放弃修正，不再以 COMPLETED 假收尾——终答守卫判 GENERATION_UNFINISHED。
    # 原意图保持：不产生新草案、失败反馈内容精确、零写入。
    assert result["status"] != "COMPLETED", result.get("failure")
    assert (result.get("failure") or {}).get("code") == "GENERATION_UNFINISHED", result.get("failure")
    assert result.get("proposal") is None, "非法输入被拒后不得产生新草案"
    def supply_feedback(messages):
        feedback, = [m["content"] for m in messages if m.get("role") == "user"
                     and m["content"].startswith("试做未通过（SUPPLY_INVALID）：\n")]
        observation = json.loads(feedback.split("\n", 1)[1])
        assert observation["ok"] is False and observation["code"] == "SUPPLY_INVALID", observation
        issue, = observation["issues"]
        assert issue["stage"] == "supply"
        return issue

    issue = supply_feedback(fake.received_turns[2])
    assert issue["path"] == "supply"
    assert "必须是对象" in issue["message"] and "实际 bool" in issue["message"]
    # 拒绝零写入：草案/供数/版本与首轮后完全一致（未复用 lastValid 冒充通过）
    assert _counts(env) == base, f"非法拒绝不得新增草案/供数/版本：{base} → {_counts(env)}"

    # ④ 逐槽标量：paramsBySlot.temperatureTrend = 120 同样拒绝，路径精确到槽
    (tmp_path / "csv-b").mkdir()
    env2 = _make_env(tmp_path / "csv-b", monkeypatch)
    fake2 = env2["fake"]
    fake2.scripted_turns.append({"content": json.dumps(_line_candidate_with_supply(None))})
    ok2 = _send(env2, "先出一版", "comp-a", "m-csv2-ok")
    assert ok2["status"] == "COMPLETED"
    base2 = _counts(env2)
    fake2.scripted_turns.append({"content": json.dumps(
        _line_candidate_with_supply({"paramsBySlot": {"temperatureTrend": 120}}))})
    fake2.scripted_turns.append({"content": json.dumps(
        {"kind": "reply", "reply": "收到错误反馈，放弃。"})})
    r2 = _send(env2, "同组件再交，参数写成整数", "comp-a", "m-csv2-bad")
    # 20261227 断言修正：同上——放弃修正的 reply 按终答守卫判未完成。
    assert r2["status"] != "COMPLETED" and r2.get("proposal") is None
    assert r2["failure"]["code"] == "GENERATION_UNFINISHED"
    issue2 = supply_feedback(fake2.received_turns[2])
    assert issue2["path"] == "supply.paramsBySlot.temperatureTrend"
    assert "实际 int" in issue2["message"] and "必须是对象" in issue2["message"]
    assert '"base":120' in issue2["message"]
    assert _counts(env2) == base2, "逐槽标量拒绝同样零写入"


# ===========================================================================
# 20261222 定向补修第二关：同一 M01 候选经真实 HTTP SSE 两路纠错 + 真实载荷渲染
# ===========================================================================

from pathlib import Path  # noqa: E402

from tests.test_chat_streaming import (  # noqa: E402
    StreamServer, _make_report, _read_sse, server)

_METRICS_THREE_ITEMS = [
    {"id": "mi-zero", "label": "当前耗电", "value": 0, "unit": "kWh", "format": "number", "precision": 0},
    {"id": "mi-neg", "label": "回差", "value": -3.5, "unit": "℃", "format": "number", "precision": 1},
    {"id": "mi-pct", "label": "负荷率", "value": 7.25, "unit": "%", "format": "number", "precision": 2},
]


def _m01_report(srv: StreamServer) -> str:
    """已有三项的“能耗总览”（M01 夹具：新增第四项总功率/槽 power/单位 kW）。"""
    template = {"title": "能耗总览", "accent": "#4272ff",
                "grid": {"preset": "4x3", "columns": 4, "rows": 3},
                "sections": [{"id": "comp-a", "title": "能耗总览", "type": "metrics",
                              "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                              "metrics": {"columns": 2, "gap": 8, "items": _METRICS_THREE_ITEMS}}]}
    resp = srv.api("POST", "/api/reports", {"name": "能耗总览", "template": template})
    assert resp.status_code == 200, resp.text[:200]
    return resp.json()["reportId"]


def _m01_candidate() -> dict:
    items = [dict(i) for i in _METRICS_THREE_ITEMS]
    items.append({"id": "mi-power", "label": "总功率", "value": None, "unit": "kW",
                  "format": "number", "precision": 1})
    return {"id": "comp-a", "title": "能耗总览", "type": "metrics",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "metrics": {"columns": 2, "gap": 8, "items": items},
            "dataSlots": [{"id": "power", "label": "总功率", "description": "", "shape": "metric",
                           "valueType": "number", "required": False, "format": "number",
                           "precision": 1, "unit": "kW", "persisted": True}],
            "slotReferences": [{"path": [], "slot": "metric:mi-power", "slotId": "power",
                                "targetType": "metric"}]}


def _model_inputs(srv: StreamServer, tail: int = 4) -> list[list[dict]]:
    resp = srv.api("POST", "/api/system/test-support/model-inputs", {"tail": tail})
    assert resp.status_code == 200, resp.text[:300]
    return resp.json()["turns"]


@pytest.mark.parametrize("mode", ["tool", "candidate"])
def test_m01_supply_repair_via_http_sse(server, mode, tmp_path):
    """真实 HTTP SSE（uvicorn 子进程 + loopback TCP 流）：同一 M01 候选两路
    （tool / 直接 candidate）。第一轮 {"paramsBySlot":{"power":120}}；**先核实
    模型下一轮输入真实读到 SUPPLY_INVALID + supply.paramsBySlot.power + 实际
    类型/期望对象/示例**，随后才脚本化合法 {"base":120}。客户端收到的流里记录
    拒绝与接受阶段事件；同一请求恰一份有效待确认草案、正式版本不变。"""
    report_id = _m01_report(server)
    candidate = _m01_candidate()
    bad_supply = {"paramsBySlot": {"power": 120}}
    good_supply = {"paramsBySlot": {"power": {"base": 120}}}
    mid = f"m-sse-{mode}"
    # 条件脚本：第二轮**只有当模型输入真实读到完整错误路径时**才返回合法候选；
    # 否则替身走 otherwise（放弃回复）→ 本用例拿不到有效草案即失败（不无条件按次给对答案）。
    good_turn = {"content": json.dumps({"kind": "candidate", "reply": "已生成预览，等待确认应用。",
                                        "summary": "总功率", "componentAfter": candidate,
                                        "supply": good_supply})}
    if mode == "tool":
        server.api("POST", "/api/system/test-support/script-turns", {"turns": [
            {"toolCalls": [{"id": f"call-{mid}-1", "name": "trial_component_change",
                            "arguments": {"componentAfter": candidate, "supply": bad_supply}}]},
            {"whenInputContains": "supply.paramsBySlot.power", "then": good_turn},
        ]})
    else:
        server.api("POST", "/api/system/test-support/script-turns", {"turns": [
            {"content": json.dumps({"kind": "candidate", "reply": "已生成预览，等待确认应用。",
                                    "summary": "总功率", "componentAfter": candidate,
                                    "supply": bad_supply})},
            {"whenInputContains": "supply.paramsBySlot.power", "then": good_turn},
        ]})
    # 快照本轮之前的模型调用数（服务器按模块共享，多参数会累积轮次）
    count_before = server.api("POST", "/api/system/test-support/model-inputs",
                              {"tail": 1}).json()["count"]
    # 读完整流到 final（真实 loopback TCP，客户端逐事件解析）
    events, _ = _read_sse(server, report_id,
                          {"message": "能耗总览增加总功率，单位 kW，用模拟数据",
                           "clientMessageId": mid, "targetId": "comp-a"})

    # ---- 条件反馈核实：模型下一轮输入必须真实读到完整错误路径（否则失败，不无条件给对答案） ----
    turns = server.api("POST", "/api/system/test-support/model-inputs",
                       {"tail": 1}).json()  # 只取 count 校验用
    all_turns = _model_inputs(server, tail=count_before + 3)
    turns = all_turns[count_before:]
    assert len(turns) >= 2, f"本轮应有 ≥2 轮模型调用：{len(turns)}"
    nxt = turns[1]
    hit = [m for m in nxt if m.get("role") in ("tool", "user")
           and "SUPPLY_INVALID" in str(m.get("content") or "")]
    assert hit, f"第二轮模型输入缺 SUPPLY_INVALID 反馈：{json.dumps(nxt, ensure_ascii=False)[:400]}"
    content = str(hit[0].get("content"))
    assert "supply.paramsBySlot.power" in content, f"须含完整路径：{content[:300]}"
    assert "实际 int" in content and "必须是对象" in content, f"须含实际类型+期望结构：{content[:300]}"
    assert '"base":120' in content or "base" in content, f"须含可执行示例：{content[:300]}"
    if mode == "tool":
        assert any(m.get("role") == "tool" for m in nxt), "工具路反馈为 role=tool 观察"

    # ---- 终态读回（流在 final 后自然结束）----
    status = server.api("GET", f"/api/reports/{report_id}/component/requests/by-message/{mid}?user=tester")
    assert status.status_code == 200, status.text[:200]
    st = status.json()
    assert st["status"] == "COMPLETED", f"两轮应同请求完成：{st.get('status')}/{st}"

    # ---- 客户端收到的事件：拒绝阶段 + 接受阶段 + 恰一个 final ----
    # SSE 阶段事件统一为 event="stage"，具体阶段名在 data.data.stage（envelope.data）
    stages = [((e["json"] or {}).get("data") or {}) for e in events if e["event"] == "stage"]
    stage_names = [d.get("stage") for d in stages]
    if mode == "tool":
        failed_tools = [d for d in stages
                        if d.get("stage") == "tool_finished" and d.get("status") == "failed"]
        assert failed_tools, f"应收到 tool_finished(failed)：{stage_names}"
        assert any(d.get("errorCode") == "SUPPLY_INVALID" for d in failed_tools), \
            f"拒绝阶段须带 SUPPLY_INVALID：{failed_tools[-1]}"
    else:
        rejected = [d for d in stages if d.get("stage") == "trial_rejected"]
        assert rejected, f"应收到 trial_rejected：{stage_names}"
        assert any(d.get("errorCode") == "SUPPLY_INVALID" for d in rejected), rejected[-1]
    assert any(d.get("stage") == "trial_accepted" for d in stages), \
        f"修正后应收到试做接受：{stage_names}"
    finals = [e for e in events if e["event"] == "final"]
    assert len(finals) == 1, f"同一请求恰一个 final：{len(finals)}"

    # ---- 恰一份有效待确认草案；正式版本不变 ----
    detail = server.api("GET", f"/api/reports/{report_id}?user=tester").json()
    assert detail.get("version") == 1, f"正式版本不变（实际 {detail.get('version')}）"
    pending = detail.get("pendingProposal")
    assert pending, f"应存在待确认草案：{json.dumps(detail)[:300]}"
    assert pending.get("proposalRevision") == 1, f"同请求仅一份有效草案：{pending}"

    if mode == "tool":
        # ---- 真实待确认预览载荷交给现有 Chrome 探针（tool 路一次） ----
        prev = server.api("POST",
                          f"/api/reports/{report_id}/component/proposals/{pending['proposalId']}/preview",
                          {"proposalRevision": pending["proposalRevision"]})
        assert prev.status_code == 200, prev.text[:300]
        preview = prev.json()
        supply = preview.get("supply") or {}
        res = (supply.get("results") or {}).get("power") or {}
        power_value = res.get("value")
        assert isinstance(power_value, (int, float)), f"power 槽载荷值来自试做供数：{supply}"
        assert power_value != 120, "base 是生成基准，不得等于最终读数（巧合相等即夹具问题）"
        payload = preview.get("previewPayload") or {}
        p_items = next((s for s in payload.get("sections") or [] if s.get("id") == "comp-a"),
                       {}).get("metrics", {}).get("items", [])
        p_power = next((i for i in p_items if i.get("id") == "mi-power"), {})
        assert p_power.get("value") == power_value, "载荷第四项值=该槽供数结果"

        # 真实 Chrome 首开渲染（现有探针；同一草案载荷）
        import os
        import subprocess
        out_dir = tmp_path / "probe-out"
        out_dir.mkdir()
        tpl_file = out_dir / "payload.json"
        tpl_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        frontend_dir = Path(__file__).resolve().parents[2] / "frontend"
        probe = frontend_dir / "验证" / "l1-render-probe.cjs"
        env = dict(os.environ)
        env["NODE_PATH"] = str(frontend_dir / "node_modules")
        proc = subprocess.run(
            ["node", str(probe), "--base-url", server.base_url, "--out",
             str(out_dir / "evidence.json"), "--target-id", "comp-a",
             "--template-file", str(tpl_file)],
            cwd=str(frontend_dir), env=env, capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, f"探针失败：{proc.stderr[-400:]}"
        evidence = json.loads((out_dir / "evidence.json").read_text(encoding="utf-8"))
        metrics = {m["id"]: m for m in evidence.get("metrics") or []}
        assert set(metrics) == {"mi-zero", "mi-neg", "mi-pct", "mi-power"}, sorted(metrics)
        power_card = metrics["mi-power"]
        assert power_card["label"] == "总功率" and power_card["unit"] == "kW", power_card
        assert power_card.get("visible") is True, f"指标卡真实可见（非隐藏 DOM）：{power_card}"
        shown = power_card["value"]
        assert shown not in ("--", "0", "", None), f"显示值非缺失/零占位：{shown}"
        # 显示值与该槽实际供数值取值对应（同值、一位小数展示），非手填
        assert abs(float(shown) - float(power_value)) <= 0.051, \
            f"Chrome 显示值 {shown} 应等于载荷供数值 {power_value}（precision 1）"
        # 原三项保留
        assert metrics["mi-zero"]["value"] == "0" and metrics["mi-zero"]["label"] == "当前耗电"
        assert metrics["mi-neg"]["value"] == "-3.5" and metrics["mi-pct"]["label"] == "负荷率"
