"""ReAct + 精确 Apply 验收测试（G3，任务书 §4）。

使用脚本模型替身和真实 Agent/工具/数据库。
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.config import get_settings
from app.fake_model import FakeModelClient
from app.services import clock
from app.services.report_agent import build_agent
from app.storage.sqlite_store import Store
from tests.conftest import make_template

FIXED_NOW = datetime(2026, 12, 10, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))


def line_cand(**overrides):
    base = {
        "id": "comp-a", "title": "趋势A", "type": "line",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
        "dataSlots": [{"id": "temperatureTrend", "label": "温度趋势", "description": "",
                        "shape": "line", "valueType": "rows", "required": True,
                        "format": "text", "precision": 1, "unit": "℃", "persisted": True}],
        "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend", "targetType": "line"}],
    }
    base.update(overrides)
    return base


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "db"))
    monkeypatch.setenv("REPORT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    get_settings.cache_clear()
    settings = get_settings()
    monkeypatch.setattr(settings, "round_model_budget", 12, raising=False)
    clock.set_fixed(FIXED_NOW)
    store = Store(settings.session_db_path)
    # 用 line 类型模板以便 line→bar 兼容切换
    tpl = make_template()
    tpl["sections"][0]["type"] = "line"
    store.create_report("rpt-trial", "试做", "tester", tpl, clock.iso(clock.now()))
    from tests.test_component_capability_gaps import AlwaysOkRenderer
    ws, guard, agent = build_agent(store, settings=settings, renderer=AlwaysOkRenderer())
    fake = FakeModelClient()
    agent.swap_model_client(fake)
    yield {"store": store, "ws": ws, "guard": guard, "agent": agent, "fake": fake, "settings": settings}
    get_settings.cache_clear()
    clock.set_fixed(None)


def _send(env, msg, target="comp-a", mid="m"):
    return asyncio.run(env["agent"].handle_message("rpt-trial", "tester", {
        "message": msg, "clientMessageId": mid, "targetId": target}))


def _version(env):
    return int(env["store"].get_report("rpt-trial")["current_version"])


# ===========================================================================
# A6：Observation 驱动真实修正
# ===========================================================================

def test_observation_drives_real_correction(env):
    """read→无效 trial→错误 Observation→修正 trial→成功终答；记录完整轮次。"""
    fake = env["fake"]

    # 第一条：试做传不存在的槽位引用（产生错误 Observation）
    bad = line_cand()
    bad["slotReferences"] = [{"path": [], "slot": "chart", "slotId": "nonexistent", "targetType": "line"}]
    fake.scripted_turns.append({"tool_calls": [
        {"id": "call-1", "name": "trial_component_change",
         "arguments": {"componentAfter": bad}}]})

    # 第二条：修正后生成合法候选
    good = line_cand()
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "candidate", "reply": "修正后候选", "summary": "修正",
        "componentAfter": good})})

    result = _send(env, "显示昨日温度趋势，使用模拟数据", "comp-a", "m-a6")
    assert result["status"] == "COMPLETED", f"实际：{result.get('failure', {}).get('reason', result.get('reply'))}"
    assert result["proposal"] is not None
    # ReAct 至少 2 次模型调用（1 失败试做 + 1 修正候选）
    assert len(fake.received_inputs) >= 2, f"模型调用数 {len(fake.received_inputs)}"


# ===========================================================================
# A4/A7：最终候选经同一服务验证
# ===========================================================================

def test_final_candidate_uses_shared_trial(env):
    """模型跳过工具直接提交候选时，程序也走同一校验与供数。"""
    result = _send(env, "显示昨日温度趋势，使用模拟数据", "comp-a", "m-a7")
    assert result["status"] == "COMPLETED"
    assert result["proposal"] is not None
    assert _version(env) == 1, "候选阶段版本不变"
    # 供数已生成
    proposal = result["proposal"]
    if proposal and proposal.get("proposalId"):
        rev = env["store"].get_revision(proposal["proposalId"], proposal["proposalRevision"])
        assert rev is not None and rev.get("supply_id")


# ===========================================================================
# A5/A7/A8：预览、Apply 与重启一致性
# ===========================================================================

def test_preview_apply_and_restart_are_exact(env):
    """供数/预览不重新造数，Apply 无模型调用，增版、重复回执与重启一致。"""
    fake = env["fake"]
    # 生成候选
    result = _send(env, "显示昨日温度趋势，使用模拟数据", "comp-a", "m-a7-1")
    assert result["status"] == "COMPLETED"
    proposal = result["proposal"]
    proposal_id = proposal["proposalId"]
    revision = proposal["proposalRevision"]

    # 供数记录数基线（预览不得新造供数）
    before_supply_rows = env["store"].conn.execute(
        "SELECT COUNT(*) FROM supply_records").fetchone()[0]
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    preview = asyncio.run(ws_svc.preview_revision("rpt-trial", "tester", proposal_id, revision))
    assert preview["trialReceipt"]["proof"], "预览返回试做凭据"
    assert preview["previewPayload"], "预览消费固化物化载荷"
    after_supply_rows = env["store"].conn.execute(
        "SELECT COUNT(*) FROM supply_records").fetchone()[0]
    assert after_supply_rows == before_supply_rows, "预览不重新造数"
    assert len(fake.received_inputs) == 1, "预览不调用模型"

    # Apply 前模型调用数
    calls_before = len(fake.received_inputs)

    receipt = ws_svc.apply_revision(
        report_id="rpt-trial", user="tester", proposal_id=proposal_id,
        revision=revision, base_version=int(proposal["baseVersion"]),
        idempotency_key="idem-react-a7")
    assert receipt["changed"] is True
    assert receipt["appliedVersion"] == 2
    # Apply 后模型调用 0 次
    assert len(fake.received_inputs) == calls_before, "Apply 不调用模型"

    # 重复确认返回原回执
    receipt2 = ws_svc.apply_revision(
        report_id="rpt-trial", user="tester", proposal_id=proposal_id,
        revision=revision, base_version=int(proposal["baseVersion"]),
        idempotency_key="idem-react-a7")
    assert receipt2 == receipt
    assert _version(env) == 2

    # §3.6：(reportId, version, targetId) 渲染凭据关联已写入且可读回
    association = env["store"].get_version_preview("rpt-trial", 2, "comp-a")
    assert association is not None, "版本目标关联已写入"
    assert association["component_hash"], "关联含 componentHash"
    assert association["proof"].get("supplyHash"), "关联含完整 proof"
    assert association["preview_payload"], "关联含物化载荷"

    # 重启后读回一致
    env["store"].close()
    from app.storage.sqlite_store import Store
    fresh = Store(env["settings"].session_db_path)
    assert int(fresh.get_report("rpt-trial")["current_version"]) == 2
    definition = fresh.get_definition("rpt-trial")
    comp_a = next(c for c in definition["sections"] if c["id"] == "comp-a")
    assert comp_a.get("dataSlots"), "dataSlots 保留"
    fresh_association = fresh.get_version_preview("rpt-trial", 2, "comp-a")
    assert fresh_association is not None and fresh_association["proof"], "重启后关联可恢复"
    fresh.close()


# ===========================================================================
# A8：旧库旧草案读取/试做补凭据
# ===========================================================================

def test_existing_revision_and_database_upgrade(env):
    """A8：旧库旧草案（无 trial receipt）走 Preview 补凭据后才能 Apply。

    断言调整（工单 §3.6）：存量无凭据草案直接 Apply 返回 PREVIEW_REQUIRED；
    Preview 用同一试做服务补凭据并持久化；既有成功回执重传返回原结果。"""
    from app.services.component_workspace import WorkspaceService, ApplyRejected
    ws_svc = WorkspaceService(env["store"])

    # 第一份：新链路草案（带凭据），确认新库升级列存在
    result = _send(env, "显示昨日温度趋势，使用模拟数据", "comp-a", "m-a8")
    assert result["status"] == "COMPLETED"
    proposal = result["proposal"]
    revision_row = env["store"].get_revision(proposal["proposalId"], proposal["proposalRevision"])
    assert revision_row.get("trial_receipt"), "新修订带试做凭据"
    assert revision_row.get("preview_payload"), "新修订带物化载荷"

    # 模拟存量：清空凭据（等价旧库迁移后的旧修订）
    import sqlite3 as _sq
    with env["store"].transaction() as conn:
        conn.execute(
            "UPDATE proposal_revisions SET trial_receipt_json = NULL, preview_payload_json = NULL"
            " WHERE proposal_id = ? AND revision = ?",
            (proposal["proposalId"], proposal["proposalRevision"]))
        assert isinstance(conn, _sq.Connection)

    # 存量草案直接 Apply → PREVIEW_REQUIRED
    with pytest.raises(ApplyRejected) as exc:
        ws_svc.apply_revision(
            report_id="rpt-trial", user="tester", proposal_id=proposal["proposalId"],
            revision=proposal["proposalRevision"], base_version=int(proposal["baseVersion"]),
            idempotency_key="idem-a8-direct")
    assert exc.value.code == "PREVIEW_REQUIRED"

    # Preview 补凭据（试做验证通过后持久化）
    # 与路由同口径：Preview 补凭据使用应用装配的渲染器（此处为夹具替身）
    preview = asyncio.run(ws_svc.preview_revision(
        "rpt-trial", "tester", proposal["proposalId"], proposal["proposalRevision"],
        renderer=env["agent"].renderer))
    assert preview["trialReceipt"]["proof"], "补齐试做凭据"
    assert preview["trialReceipt"].get("backfilled") is True
    row_after = env["store"].get_revision(proposal["proposalId"], proposal["proposalRevision"])
    assert row_after.get("trial_receipt"), "凭据已持久化到修订"
    assert row_after.get("preview_payload"), "物化载荷已持久化"

    # 补凭据后 Apply 正常
    receipt = ws_svc.apply_revision(
        report_id="rpt-trial", user="tester", proposal_id=proposal["proposalId"],
        revision=proposal["proposalRevision"], base_version=int(proposal["baseVersion"]),
        idempotency_key="idem-a8")
    assert receipt["changed"] is True
    assert _version(env) == 2

    # 已有成功回执重传返回原结果（不重复增版）
    receipt2 = ws_svc.apply_revision(
        report_id="rpt-trial", user="tester", proposal_id=proposal["proposalId"],
        revision=proposal["proposalRevision"], base_version=int(proposal["baseVersion"]),
        idempotency_key="idem-a8")
    assert receipt2 == receipt
    assert _version(env) == 2
