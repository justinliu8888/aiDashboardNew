"""G1–G4 验收测试：单组件展示设计的生成、供数、确认与多轮保护。

节点名与《代码Agent实施Prompt.md》分阶段验收一一对应；所有断言核对
服务端持久状态，不依赖测试文件内的复制逻辑。
"""
from __future__ import annotations

import asyncio
import json
import threading

import pytest

from app.services import clock, simulated_data
from app.services.component_contract import (
    component_diff_paths,
    normalize_component,
)
from app.services.component_workspace import ApplyRejected, ReportForbidden
from app.services.execution_guard import ExecutionSuperseded
from app.services.report_agent import TEST_HOOKS
from tests.conftest import make_template


def _apply(env, proposal, revision, key):
    return env.workspace.apply_revision(
        report_id=env.report_id, user="tester", proposal_id=proposal["proposal_id"],
        revision=revision, base_version=int(proposal["base_version"]),
        idempotency_key=key,
    )


# ==========================================================================
# G1：单组件生成与隔离
# ==========================================================================


class TestG1:
    def test_target_isolation(self, env):
        """生成 A 的文字改色候选：正式定义/版本不变，差异只在 A 的目标子项；
        切换选区 B 不改变在途请求归属。"""
        # 在途请求期间切选区：用屏障暂停发布，随后尝试发给 B。
        parked = threading.Event()
        release = threading.Event()
        state = {"calls": 0}

        def barrier(payload):
            state["calls"] += 1
            if state["calls"] == 1:
                parked.set()
                release.wait(timeout=5)

        TEST_HOOKS["before_publish"] = barrier
        errors: list[Exception] = []

        def run_first():
            try:
                send(env, "把第一段文字改成蓝色", "comp-a", "m1")
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=run_first)
        thread.start()
        assert parked.wait(timeout=5), "候选未到达发布屏障"
        in_flight = env.store.active_request_for_session(
            env.store.get_or_create_session(env.report_id, "component", clock.iso(clock.now()), user="tester")
        )
        assert in_flight is not None and in_flight["target_id"] == "comp-a"

        # 用户切到 B 并发送：在途任务未结束时新消息被拒绝，不改变原归属。
        with pytest.raises(Exception) as busy:
            send(env, "显示昨日温度趋势，使用模拟数据", "comp-b", "m2")
        assert "处理中" in str(busy.value)

        release.set()
        thread.join(timeout=10)
        assert not thread.is_alive()
        assert errors == [], errors

        # 正式定义与版本在生成和预览阶段都不变。
        assert current_version(env) == 1
        template_before = make_template()
        assert current_definition(env) == template_before

        proposal = waiting_proposal(env)
        assert proposal is not None and proposal["target_id"] == "comp-a"
        assert proposal["status"] == "WAITING_CONFIRMATION"
        assert int(proposal["base_version"]) == 1

        revision = env.store.get_revision(proposal["proposal_id"], 1)
        after = revision["component_after"]
        before_comp = normalize_component(template_before["sections"][0])
        after_norm = normalize_component(after)
        changed_paths = component_diff_paths(before_comp, after_norm)
        assert changed_paths == {"text.blocks[id=blk-1].style.color"}, changed_paths
        assert after["text"]["blocks"][0]["style"]["color"] == "#4272ff"

        # B、主题、外层逐字段相等（预览也不改正式定义）。
        preview = asyncio.run(env.workspace.preview_revision(
            env.report_id, "tester", proposal["proposal_id"], 1
        ))
        assert current_version(env) == 1
        template_after_preview = current_definition(env)
        assert template_after_preview == template_before
        sections_after = template_after_preview["sections"]
        b_after = next(c for c in sections_after if c["id"] == "comp-b")
        b_before = next(c for c in template_before["sections"] if c["id"] == "comp-b")
        assert b_after == b_before
        assert template_after_preview["accent"] == template_before["accent"]
        assert template_after_preview["grid"] == template_before["grid"]
        assert len(sections_after) == len(template_before["sections"])
        assert preview["componentAfter"]["text"]["blocks"][1] == after["text"]["blocks"][1]

    def test_missing_target_rejected(self, env):
        """未选组件或目标已删除：不生成整表、不提交变更，返回可理解提示。"""
        result = send(env, "把报表改成蓝色主题", None, "m-no-target")
        assert result["status"] == "NEED_TARGET"
        assert "选中" in result["reply"]
        assert current_version(env) == 1
        assert current_definition(env) == make_template()
        assert waiting_proposal(env) is None

        # 目标已删除：人工保存移除 comp-a 后再发请求。
        template = make_template()
        template["sections"] = [c for c in template["sections"] if c["id"] != "comp-a"]
        env.workspace.commit_manual(env.report_id, template, 1, "删除组件A")
        assert current_version(env) == 2
        result = send(env, "把第一段文字改成蓝色", "comp-a", "m-gone")
        assert result["status"] == "NEED_TARGET"
        assert "不存在" in result["reply"]
        assert waiting_proposal(env) is None

    def test_forbidden_changes_rejected(self, env):
        """参数化注入恶意候选：经真实试做服务拒绝，数据库定义与版本不变。

        断言调整（工单 §5.2）：试做统一入口后，越权候选的失败码为
        CANDIDATE_INVALID（试做结构校验拒绝，§3.5 issues 契约），预算内
        未能修正时按精确收尾语义保留最后一次拒绝码（替代旧 CANDIDATE_REJECTED）。
        """
        env.settings.round_model_budget = 1
        base_template = make_template()
        comp_a = base_template["sections"][0]

        def candidate_for(component: dict) -> str:
            return json.dumps({
                "kind": "candidate", "reply": "恶意候选", "summary": "越权修改",
                "componentAfter": component,
            }, ensure_ascii=False)

        def mutated(component: dict, **overrides) -> dict:
            import copy

            result = copy.deepcopy(component)
            for key, value in overrides.items():
                result[key] = value
            return result

        cases = [
            ("改其他组件内容", candidate_for(mutated(
                normalize_component(comp_a),
                title="篡改B", layout={"x": 2, "y": 0, "w": 2, "h": 1}, id="comp-b"))),
            ("整表主题", candidate_for(mutated(
                normalize_component(comp_a), accent="#178666"))),
            ("外层布局", candidate_for(mutated(
                normalize_component(comp_a), layout={"x": 0, "y": 2, "w": 4, "h": 2}))),
        ]
        for index, (name, scripted) in enumerate(cases):
            env.fake.scripted_outputs = [scripted]
            result = send(env, "把第一段文字改成蓝色", "comp-a", f"m-bad-{index}")
            assert result["status"] == "FAILED", (name, result)
            assert result["failure"]["code"] == "CANDIDATE_INVALID", (name, result)
            assert current_version(env) == 1
            assert current_definition(env) == base_template, name
            assert waiting_proposal(env) is None, name

        # 伪造基线/修订：走真实应用入口拒绝。
        env.fake.scripted_outputs = []
        send(env, "把第一段文字改成蓝色", "comp-a", "m-good")
        proposal = waiting_proposal(env)
        assert proposal is not None
        with pytest.raises(ApplyRejected) as exc:
            self._apply_wrong_base(env, proposal)
        assert exc.value.code == "BASELINE_CONFLICT"
        with pytest.raises(ApplyRejected) as exc:
            self._apply_wrong_revision(env, proposal)
        assert exc.value.code == "REVISION_NOT_FOUND"
        assert current_version(env) == 1
        assert current_definition(env) == base_template

        # 无权报表：其他人拥有的报表不可读写。
        other_id = "rpt-other"
        env.store.create_report(other_id, "他人报表", "someone-else", make_template(),
                                clock.iso(clock.now()))
        with pytest.raises(ReportForbidden):
            asyncio.run(env.agent.handle_message(other_id, "tester", {
                "message": "改颜色", "clientMessageId": "m-forbidden",
                "targetId": "comp-a", "clarification": None,
            }))

    def _apply_wrong_base(self, env, proposal):
        return env.workspace.apply_revision(
            report_id=env.report_id, user="tester", proposal_id=proposal["proposal_id"],
            revision=1, base_version=99, idempotency_key="idem-forged",
        )

    def _apply_wrong_revision(self, env, proposal):
        return env.workspace.apply_revision(
            report_id=env.report_id, user="tester", proposal_id=proposal["proposal_id"],
            revision=42, base_version=1, idempotency_key="idem-forged-2",
        )


# ==========================================================================
# G2：自动供数与预览稳定性
# ==========================================================================


class TestG2:
    def test_unbound_slots_have_simulated_payload(self, env):
        """新温度槽位没有人工绑定：预览仍有非空、类型正确的时间序列与
        可见模拟来源；"昨日"落实到固定时钟对应的时间窗。"""
        result = send(env, "显示昨日温度趋势，使用模拟数据", "comp-b", "m-trend")
        assert result["status"] == "COMPLETED"
        assert result["proposal"] is not None
        assert current_version(env) == 1  # 不转交真实数据模式，也不动正式版本

        proposal = waiting_proposal(env)
        preview = asyncio.run(env.workspace.preview_revision(
            env.report_id, "tester", proposal["proposal_id"], int(proposal["current_revision"]))
        )
        supply = preview["supply"]
        assert supply is not None and supply["simulated"] is True
        assert supply["generatorVersion"] == simulated_data.GENERATOR_VERSION
        window = supply["window"]
        assert window["period"] == "yesterday"
        # 固定时钟 2026-12-09 → 昨日窗口 [12-08, 12-09)。
        assert window["start"] == "2026-12-08T00:00:00+08:00"
        assert window["end"] == "2026-12-09T00:00:00+08:00"

        payload = supply["results"]["temperatureTrend"]
        assert payload["simulated"] is True
        rows = payload["rows"]
        assert len(rows) > 0
        for row in rows:
            assert isinstance(row["time"], str) and row["time"]
            assert isinstance(row["value"], (int, float))
            assert row["unit"] == "℃"

        component = preview["componentAfter"]
        slot = component["dataSlots"][0]
        assert slot["id"] == "temperatureTrend" and slot["shape"] == "line"
        assert any(ref["slotId"] == "temperatureTrend" for ref in component["slotReferences"])
        series = component["options"]["series"][0]
        assert len(series["data"]) == len(rows)
        assert series["data"] == [row["value"] for row in rows]

        # 重复预览得到同一份供数记录（同一 dataIdentity）。
        again = asyncio.run(env.workspace.preview_revision(
            env.report_id, "tester", proposal["proposal_id"], int(proposal["current_revision"])
        ))
        assert again["supply"]["dataIdentity"] == supply["dataIdentity"]
        assert again["supply"]["results"] == supply["results"]

    def test_preview_and_style_change_preserve_data(self, env):
        """兼容图型切换与仅改文字颜色：分类、逐项数值、时间窗、来源引用、
        全量记录一致，只变展示。"""
        # 1) 折线趋势 r1；重复预览得到同一份数据。
        send(env, "显示最近7天温度趋势，使用模拟数据", "comp-b", "m1")
        proposal = waiting_proposal(env)
        r1 = env.store.get_revision(proposal["proposal_id"], 1)
        supply1 = env.store.get_supply(r1["supply_id"])
        preview_a = asyncio.run(env.workspace.preview_revision(env.report_id, "tester", proposal["proposal_id"], 1))
        preview_b = asyncio.run(env.workspace.preview_revision(env.report_id, "tester", proposal["proposal_id"], 1))
        assert preview_a["supply"]["results"] == preview_b["supply"]["results"]
        assert preview_a["supply"]["dataIdentity"] == preview_b["supply"]["dataIdentity"]

        # 2) 同草案续修：兼容图型切换 line→bar（r1→r2），供数复用。
        result = send(env, "改成柱状图，其他不变", "comp-b", "m2")
        assert result["status"] == "COMPLETED"
        proposal2 = waiting_proposal(env)
        assert proposal2["proposal_id"] == proposal["proposal_id"], "同目标同基线续修同一草案"
        assert int(proposal2["current_revision"]) == 2
        r2 = env.store.get_revision(proposal2["proposal_id"], 2)
        assert r2["supply_id"] == r1["supply_id"], "纯图型切换必须复用同一供数记录"
        supply2 = env.store.get_supply(r2["supply_id"])
        assert supply2["results"] == supply1["results"]
        assert supply2["window"] == supply1["window"]
        assert supply2["data_identity"] == supply1["data_identity"]
        before_comp = normalize_component(make_template()["sections"][1])
        after_comp = normalize_component(r2["component_after"])
        changed_paths = component_diff_paths(before_comp, after_comp)
        assert changed_paths <= {"type", "options", "slotReferences", "dataSlots"}, changed_paths
        assert after_comp["type"] == "bar"
        # 应用 r2：版本只增一次，仅目标组件改变。
        receipt = _apply(env, proposal2, 2, "idem-g2-r2")
        assert receipt["changed"] is True and receipt["appliedVersion"] == 2
        assert current_version(env) == 2
        template_v2 = current_definition(env)
        a_v2 = next(c for c in template_v2["sections"] if c["id"] == "comp-a")
        assert normalize_component(a_v2) == normalize_component(make_template()["sections"][0])

        # 3) 仅改文字颜色（文本组件，含一个文本槽位标记）：数据完全不变。
        template_v2["sections"][0]["dataSlots"] = [{
            "id": "summaryNote", "label": "运行摘要", "description": "", "shape": "text",
            "valueType": "string", "required": True, "format": "text", "precision": 0,
            "unit": "", "persisted": True,
        }]
        template_v2["sections"][0]["slotReferences"] = [
            {"path": [], "slot": "text:blk-2", "slotId": "summaryNote", "textToken": True}]
        template_v2["sections"][0]["text"]["blocks"][1]["content"] = "第二段：{{slots.summaryNote}}"
        env.workspace.commit_manual(env.report_id, template_v2, 2, "文本槽位准备")
        assert current_version(env) == 3

        send(env, "把第一段文字改成蓝色", "comp-a", "m3")
        proposal3 = waiting_proposal(env)
        r_first_color = env.store.get_revision(proposal3["proposal_id"], 1)
        supply_color_first = env.store.get_supply(r_first_color["supply_id"])
        value_first = supply_color_first["results"]["summaryNote"]["value"]
        _apply(env, proposal3, 1, "idem-g2-color1")

        send(env, "把第一段文字改成红色", "comp-a", "m4")
        proposal4 = waiting_proposal(env)
        r_second_color = env.store.get_revision(proposal4["proposal_id"], 1)
        assert r_second_color["supply_id"] == r_first_color["supply_id"], \
            "仅改文字颜色必须复用同一供数记录"
        supply_color_second = env.store.get_supply(r_second_color["supply_id"])
        assert supply_color_second["results"] == supply_color_first["results"], \
            "仅改文字颜色不得重新造数"
        assert supply_color_second["data_identity"] == supply_color_first["data_identity"]
        assert supply_color_second["window"] == supply_color_first["window"]
        preview = asyncio.run(env.workspace.preview_revision(
            env.report_id, "tester", proposal4["proposal_id"], 1
        ))
        filled = preview["componentAfter"]
        assert "{{slots." not in filled["text"]["blocks"][1]["content"]
        assert filled["text"]["blocks"][1]["content"].endswith(str(value_first))


# ==========================================================================
# G3：确认、修订及持久化
# ==========================================================================


class TestG3:
    def test_apply_is_exact_and_idempotent(self, env):
        send(env, "显示昨日温度趋势，使用模拟数据", "comp-b", "m1")
        proposal = waiting_proposal(env)
        versions_before = len(env.store.list_versions(env.report_id))

        receipt = _apply(env, proposal, 1, "idem-g3")
        assert receipt["changed"] is True
        assert receipt["appliedVersion"] == 2
        assert len(env.store.list_versions(env.report_id)) == versions_before + 1
        assert current_version(env) == 2

        # 应用后仅目标组件改变：A、主题、外层逐字段不变。
        template_v1 = make_template()
        template_v2 = current_definition(env)
        a_v2 = next(c for c in template_v2["sections"] if c["id"] == "comp-a")
        a_v1 = next(c for c in template_v1["sections"] if c["id"] == "comp-a")
        assert normalize_component(a_v2) == normalize_component(a_v1)
        assert template_v2["accent"] == template_v1["accent"]
        assert template_v2["grid"] == template_v1["grid"]

        # 重复提交同一修订：返回原回执，版本不再增加。
        receipt_again = _apply(env, proposal, 1, "idem-g3")
        assert receipt_again == receipt
        assert current_version(env) == 2

        # 同幂等键换内容：拒绝。
        same_component = normalize_component(current_definition(env)["sections"][1])
        env.fake.scripted_outputs = [json.dumps({
            "kind": "candidate", "reply": "另一份候选", "summary": "换内容",
            "componentAfter": same_component,
        }, ensure_ascii=False)]
        send(env, "显示昨日温度趋势，使用模拟数据", "comp-b", "m2")
        proposal2 = waiting_proposal(env)
        assert proposal2["proposal_id"] != proposal["proposal_id"], "旧草案已应用，新草案用新身份"
        with pytest.raises(ApplyRejected) as exc:
            _apply(env, proposal2, int(proposal2["current_revision"]), "idem-g3")
        assert exc.value.code == "IDEMPOTENCY_CONFLICT"

        # 无变化提交：不增版，只记录回执。
        version_before = current_version(env)
        receipt_nochange = _apply(env, proposal2, int(proposal2["current_revision"]), "idem-g3-nochange")
        assert receipt_nochange["changed"] is False
        assert receipt_nochange["appliedVersion"] == version_before
        assert current_version(env) == version_before
        receipt_nochange_again = _apply(env, proposal2, int(proposal2["current_revision"]), "idem-g3-nochange")
        assert receipt_nochange_again == receipt_nochange

    def test_stale_revision_and_discard_race(self, env):
        # r1 预览后产生 r2：应用 r1 被拒。
        send(env, "显示昨日温度趋势，使用模拟数据", "comp-b", "m1")
        proposal = waiting_proposal(env)
        send(env, "改成柱状图", "comp-b", "m2")
        assert int(waiting_proposal(env)["current_revision"]) == 2
        with pytest.raises(ApplyRejected) as exc:
            _apply(env, proposal, 1, "idem-stale-r1")
        assert exc.value.code == "STALE_REVISION"

        # 续修执行用屏障暂停；放弃原草案后放行：迟到候选不得复活。
        parked, release = threading.Event(), threading.Event()
        calls = {"n": 0}
        errors: list[Exception] = []

        def barrier(payload):
            calls["n"] += 1
            if calls["n"] == 1:
                parked.set()
                release.wait(timeout=5)

        TEST_HOOKS["before_publish"] = barrier
        proposal_now = waiting_proposal(env)

        def run_revise():
            try:
                send(env, "改成折线图", "comp-b", "m3")
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=run_revise)
        thread.start()
        assert parked.wait(timeout=5)
        discarded = env.workspace.discard_proposal(
            env.report_id, "tester", proposal_now["proposal_id"], None
        )
        assert discarded["status"] == "DISCARDED"
        release.set()
        thread.join(timeout=10)
        assert not thread.is_alive()

        result = env.store.get_proposal(proposal_now["proposal_id"])
        assert result["status"] == "DISCARDED"
        assert env.store.get_revision(proposal_now["proposal_id"], 3) is None, \
            "迟到候选不得写入新修订"
        assert env.store.get_revision(proposal_now["proposal_id"], 4) is None
        assert waiting_proposal(env) is None
        assert current_version(env) == 1
        session_id = env.store.get_or_create_session(env.report_id, "component", clock.iso(clock.now()), user="tester")
        agent_messages = [m for m in env.store.list_messages(session_id)
                          if m["role"] == "agent" and m.get("request_id")]
        assert any("终态" in (m["content"] or "") for m in agent_messages), "迟到候选应有失败说明"

        # 人工修改先推进版本：旧草案不得覆盖（基线不一致拒绝，人工内容保留）。
        manual = make_template()
        manual["sections"][0]["text"]["blocks"][0]["content"] = "人工修改后的第一段。"
        env.workspace.commit_manual(env.report_id, manual, 1, "人工修改")
        assert current_version(env) == 2
        with pytest.raises(ApplyRejected) as exc:
            _apply(env, proposal_now, int(proposal_now["current_revision"]), "idem-stale-r2")
        assert exc.value.code == "BASELINE_CONFLICT"
        assert current_definition(env)["sections"][0]["text"]["blocks"][0]["content"] == "人工修改后的第一段。"

    def test_applied_data_restores_after_restart(self, env):
        send(env, "显示昨日温度趋势，使用模拟数据", "comp-b", "m1")
        proposal = waiting_proposal(env)
        preview_before = asyncio.run(env.workspace.preview_revision(
            env.report_id, "tester", proposal["proposal_id"], 1
        ))
        receipt = _apply(env, proposal, 1, "idem-restart")
        assert receipt["appliedVersion"] == 2

        # 重新创建仓储/服务实例（同一测试库），不复用旧 Python 对象。
        from app.storage.sqlite_store import Store
        from app.services.component_workspace import WorkspaceService

        fresh_store = Store(env.settings.session_db_path)
        fresh_workspace = WorkspaceService(fresh_store)
        state = fresh_workspace.read_current(env.report_id, "tester")
        assert state["version"] == 2
        applied_component = next(
            c for c in state["template"]["sections"] if c["id"] == "comp-b"
        )
        assert applied_component["dataSlots"][0]["id"] == "temperatureTrend"

        supply = fresh_workspace.applied_supply(env.report_id, "comp-b")
        assert supply is not None
        assert supply["dataIdentity"] == preview_before["supply"]["dataIdentity"]
        assert supply["results"] == preview_before["supply"]["results"]
        assert supply["window"] == preview_before["supply"]["window"]

        preview_after = asyncio.run(fresh_workspace.preview_revision(
            env.report_id, "tester", proposal["proposal_id"], 1
        ))
        assert preview_after["supply"]["results"] == preview_before["supply"]["results"]
        fresh_store.close()


# ==========================================================================
# G4：多轮记忆与失败保护
# ==========================================================================


class TestG4:
    def test_clarification_follows_original_target(self, env):
        # A 任务提问（两个文本块，未指明哪一段）。
        result = send(env, "把文字改成蓝色", "comp-a", "m1")
        assert result["status"] == "WAITING_CLARIFICATION"
        question = result["question"]
        assert question["questionId"]
        request_id = result["requestId"]
        request = env.store.get_request(request_id)
        assert request["target_id"] == "comp-a"
        assert request["conditions"].get("pendingColor") == "#4272ff"

        # 用户切到 B 后回复原问题：仍归 A，继续生成，不直接应用。
        answered = send(env, "可以", target_id="comp-b", client_msg_id="m2",
                        clarification={"requestId": request_id, "questionId": question["questionId"],
                                       "field": "blockIndex", "value": "0"})
        assert answered["status"] == "COMPLETED"
        assert answered["proposal"] is not None
        assert answered["proposal"]["targetId"] == "comp-a"
        assert current_version(env) == 1, "澄清继续生成，不得自动应用"

        revision = env.store.get_revision(answered["proposal"]["proposalId"], 1)
        diff_paths = component_diff_paths(
            normalize_component(make_template()["sections"][0]),
            normalize_component(revision["component_after"]))
        assert diff_paths == {"text.blocks[id=blk-1].style.color"}

        # 旧问题回复不覆盖新条件：新请求提出新问题后，用旧问题身份回复。
        result2 = send(env, "把文字改成绿色", "comp-a", "m3")
        assert result2["status"] == "WAITING_CLARIFICATION"
        new_request_id, new_question = result2["requestId"], result2["question"]
        stale = send(env, "改成第一段吧", target_id="comp-a", client_msg_id="m4",
                     clarification={"requestId": new_request_id, "questionId": question["questionId"],
                                    "field": "blockIndex", "value": "0"})
        assert stale["status"] == "WAITING_CLARIFICATION"
        assert "未采用" in stale["reply"]
        request_now = env.store.get_request(new_request_id)
        assert request_now["question_id"] == new_question["questionId"]
        assert request_now["conditions"].get("blockIndex") is None, "旧问题回复不得写入条件"

        # 原基线失效不能自动换基线续修：人工推进版本后回复原问题 → 结束旧请求。
        # 断言调整（关卡 A1「空保存不增版」）：人工推进需提交实际变更内容。
        manual = make_template()
        manual["sections"][0]["text"]["blocks"][0]["content"] = "人工推进的内容。"
        env.workspace.commit_manual(env.report_id, manual, 1, "人工推进版本")
        assert current_version(env) == 2
        rebased = send(env, "就第一段", target_id="comp-a", client_msg_id="m5",
                       clarification={"requestId": new_request_id, "questionId": new_question["questionId"],
                                      "field": "blockIndex", "value": "0"})
        assert rebased["status"] == "CLOSED_BASELINE_INVALID"
        assert current_version(env) == 2
        assert env.store.get_request(new_request_id)["status"] == "CLOSED_BASELINE_INVALID"
        assert waiting_proposal(env) is None

    def test_new_request_after_apply_inherits_valid_conditions(self, env):
        send(env, "显示昨日温度趋势，使用模拟数据", "comp-b", "m1")
        proposal = waiting_proposal(env)
        _apply(env, proposal, 1, "idem-g4")
        assert current_version(env) == 2
        old_proposal_id = proposal["proposal_id"]

        # 应用后再说"温度图再大一点"：以 v2 为基线创建新请求，继承条件。
        result = send(env, "温度图再大一点", "comp-b", "m2")
        assert result["status"] == "COMPLETED", result
        assert result["proposal"]["baseVersion"] == 2
        assert result["proposal"]["proposalId"] != old_proposal_id, "不复用旧草案身份"
        new_proposal = waiting_proposal(env)
        assert int(new_proposal["base_version"]) == 2
        inherited = result.get("inherited")
        assert inherited is not None, "应继承仍有效的图型与时间条件"
        assert inherited["conditions"]["period"] == "yesterday"
        assert inherited["conditions"]["chartType"] == "line"
        revision = env.store.get_revision(new_proposal["proposal_id"], 1)
        supply = env.store.get_supply(revision["supply_id"])
        # 断言调整（A2/A4.3）：应用后续修沿用已固定窗口（绝对起止一致），
        # 窗口 period 记为 absolute 不再按当前时钟重新解释「昨日」。
        assert supply["window"]["start"] == "2026-12-08T00:00:00+08:00", supply["window"]
        assert supply["window"]["end"] == "2026-12-09T00:00:00+08:00", supply["window"]

        # 旧草案提交资格不复用：对旧（已应用）草案再次应用被拒。
        with pytest.raises(ApplyRejected):
            env.workspace.apply_revision(
                report_id=env.report_id, user="tester", proposal_id=old_proposal_id,
                revision=1, base_version=2, idempotency_key="idem-g4-old",
            )

        # 记忆与业务事实不一致：人工推进版本后，业务记录优先，不继承。
        manual = current_definition(env)
        a_manual = next(c for c in manual["sections"] if c["id"] == "comp-a")
        a_manual["text"]["blocks"][0]["content"] = "人工修改后的第一段。"
        env.workspace.commit_manual(env.report_id, manual, 2, "人工推进")
        assert current_version(env) == 3
        result3 = send(env, "温度图再大一点", "comp-b", "m3")
        assert result3.get("inherited") is None, "版本已推进，不得按旧记忆继承"
        assert result3["proposal"]["baseVersion"] == 3

    def test_failure_preserves_state_and_retry(self, env):
        # ReAct 修正循环依据 §5.1(3)：budget=1 使不可修正错误即预算耗尽→FAILED。
        env.settings.round_model_budget = 1
        # 先建立已成功修改（v2）与一个仍有效的候选。
        send(env, "显示昨日温度趋势，使用模拟数据", "comp-b", "m0")
        first = waiting_proposal(env)
        _apply(env, first, 1, "idem-g4-f0")
        send(env, "改成柱状图", "comp-b", "m0b")
        valid_proposal = waiting_proposal(env)
        assert valid_proposal["status"] == "WAITING_CONFIRMATION"
        valid_revision = int(valid_proposal["current_revision"])

        malicious = json.dumps({
            "kind": "candidate", "reply": "越权", "summary": "越权",
            "componentAfter": {**normalize_component(make_template()["sections"][1]), "accent": "#ff0000"},
        }, ensure_ascii=False)
        same_component = normalize_component(current_definition(env)["sections"][1])
        nochange_candidate = json.dumps({
            "kind": "candidate", "reply": "无变化", "summary": "无变化",
            "componentAfter": same_component,
        }, ensure_ascii=False)
        cases = [
            ("模型超时", {"errors": [TimeoutError("注入超时")]}),
            ("不可解析结果", {"outputs": ["这不是JSON输出"]}),
            ("候选校验失败", {"outputs": [malicious]}),
            ("事务提交前异常", {"precommit": True, "outputs": [nochange_candidate]}),
        ]
        for index, (name, injection) in enumerate(cases):
            key = f"m-fail-{index}"
            env.fake.scripted_errors = list(injection.get("errors", []))
            env.fake.scripted_outputs = list(injection.get("outputs", []))
            if injection.get("precommit"):
                TEST_HOOKS["before_commit"] = _raise_runtime_error

            result = send(env, "改成折线图", "comp-b", key)
            assert result["status"] == "FAILED", (name, result)
            assert result["retryable"] is True

            # 原输入保留；正式版本、已成功修改与有效候选保留。
            session_id = env.store.get_or_create_session(env.report_id, "component", clock.iso(clock.now()), user="tester")
            user_messages = [m for m in env.store.list_messages(session_id)
                             if m["role"] == "user" and m.get("client_msg_id") == key]
            assert len(user_messages) == 1, name
            assert current_version(env) == 2, name
            still = env.store.get_proposal(valid_proposal["proposal_id"])
            assert still["status"] == "WAITING_CONFIRMATION", name
            assert int(still["current_revision"]) >= valid_revision, name
            request = env.store.get_request(result["requestId"])
            assert request["execution_token"] == "", "本轮占用应已释放"

            # 随后一次重试成功。
            env.fake.scripted_errors = []
            env.fake.scripted_outputs = []
            TEST_HOOKS["before_commit"] = None
            retry = send(env, "改成折线图，其他不变", "comp-b", f"{key}-retry")
            assert retry["status"] == "COMPLETED", (name, retry)
            assert retry["proposal"] is not None

    def test_expired_execution_cannot_write(self, env):
        # 用固定时钟推进租约：发布前租约失效并被恢复程序撤销资格。
        parked, release = threading.Event(), threading.Event()
        calls = {"n": 0}
        errors: list[Exception] = []

        def barrier(payload):
            calls["n"] += 1
            if calls["n"] == 1:
                parked.set()
                release.wait(timeout=10)

        TEST_HOOKS["before_publish"] = barrier

        def run_first():
            try:
                send(env, "显示昨日温度趋势，使用模拟数据", "comp-b", "m1")
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=run_first)
        thread.start()
        assert parked.wait(timeout=5)
        clock.advance(600)  # 租约 120s 已失效

        recovered = env.guard.recover_expired()
        assert recovered and recovered[0]["outcome"] == "interrupted"
        interrupted = env.store.get_request(recovered[0]["requestId"])
        assert interrupted["status"] == "INTERRUPTED"
        assert interrupted["execution_token"] == ""

        # 显式重试：新执行令牌成功完成（屏障第二次调用直接放行）。
        retry = send(env, "显示昨日温度趋势，使用模拟数据", "comp-b", "m2")
        assert retry["status"] == "COMPLETED", retry

        # 迟到的旧执行返回：不能写候选、改版本或释放新执行占用。
        version_before = current_version(env)
        release.set()
        thread.join(timeout=10)
        assert not thread.is_alive()
        assert errors, "旧执行写入必须被拒绝"
        assert isinstance(errors[0], ExecutionSuperseded), errors[0]
        assert current_version(env) == version_before, "迟到执行不得改版本"
        proposal = waiting_proposal(env)
        assert proposal is not None
        revision = env.store.get_revision(proposal["proposal_id"], int(proposal["current_revision"]))
        request_retry = env.store.get_request(retry["requestId"])
        assert request_retry["status"] == "COMPLETED"
        assert revision["request_id"] == retry["requestId"], "候选必须归属新执行"

        # 旧执行不能再释放新执行的占用。
        with pytest.raises(ExecutionSuperseded):
            env.guard.release(retry["requestId"], "tok-stale")

        # 服务恢复：租约失效的在途请求，有已提交结果就返回该结果，否则标中断。
        stuck_with_result = "req-stuck-result"
        now_iso = clock.iso(clock.now())
        env.store.insert_request({
            "request_id": stuck_with_result, "session_id": env.store.get_or_create_session(
                env.report_id, "component", now_iso, user="tester"),
            "report_id": env.report_id, "mode": "component", "target_id": "comp-a",
            "base_version": 1, "status": "PROCESSING", "original_msg_id": "m-stuck",
            "original_text": "历史在途", "conditions": {},
            "execution_no": 1, "execution_token": "tok-old",
            "lease_expires_at": "2026-12-09T09:00:00+08:00",
            "result": {"reply": "已经保存的结果"}, "created_at": now_iso, "updated_at": now_iso,
        })
        clock.advance(6000)
        recovered_again = env.guard.recover_expired()
        completed = {r["requestId"]: r for r in recovered_again if r["outcome"] == "completed"}
        assert completed.get(stuck_with_result, {}).get("result") == {"reply": "已经保存的结果"}
        assert env.store.get_request(stuck_with_result)["status"] == "COMPLETED"


def _raise_runtime_error(payload):
    raise RuntimeError("注入提交前异常")


# --------------------------------------------------------------------------
# 共享小工具
# --------------------------------------------------------------------------


def send(env, message, target_id=None, client_msg_id="m", clarification=None):
    return asyncio.run(env.agent.handle_message(env.report_id, "tester", {
        "message": message,
        "clientMessageId": client_msg_id,
        "targetId": target_id,
        "clarification": clarification,
    }))


def current_version(env):
    return int(env.store.get_report(env.report_id)["current_version"])


def current_definition(env):
    return env.store.get_definition(env.report_id)


def waiting_proposal(env):
    session_id = env.store.get_or_create_session(env.report_id, "component", clock.iso(clock.now()), user="tester")
    return env.store.current_proposal(session_id, "component")
