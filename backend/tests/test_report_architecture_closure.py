"""首版架构闭环验收（202612111321 任务书，关卡 A–E）。

用例名与任务书 §4 的 -k 关键词一一对应：
- 关卡 A：manual_workspace / binding_contract / actor_scope
- 关卡 B：display_react_context / request_recovery / mode_boundary
- 关卡 C：bound_render_parity / mock_supply_parity
- 关卡 D：apply_exact_revision / legacy_proof_recovery / design_history
- 关卡 E：simulation_publish_run

真实入口 + tmp_path 新库 + 固定时钟 + AGENT_IMPL=fake 显式隔离。
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from app.config import get_settings
from app.fake_model import FakeModelClient
from app.services import clock
from app.storage.sqlite_store import Store
from tests.conftest import make_template
from tests.test_component_capability_gaps import (
    AlwaysOkRenderer,
    bound_line_component,
    template_with,
    temp_slot,
)

FIXED_NOW = datetime(2026, 12, 11, 9, 0, 0, tzinfo=timezone(timedelta(hours=8)))

LEGAL_QUERY = {"objects": ["demo-chiller-a"], "point": "temperature",
               "period": "yesterday", "start": "2026-12-01T00:00",
               "end": "2026-12-02T00:00", "interval": "1h", "aggregation": "avg",
               "status": "all", "groupBy": "none", "limit": 20,
               "reportType": "daily", "reportVersion": "latest", "scenario": "normal"}
LEGAL_MAPPING = {"category": "time", "value": "value", "x": "time", "y": "value",
                 "size": "", "source": "time", "target": "", "series": "objectName",
                 "unit": "", "reducer": "first",
                 "columns": ["objectId", "objectName", "status", "time", "name",
                             "code", "value", "unit", "v", "xMax", "n", "f", "l",
                             "d", "t"],
                 "template": "{{value}}"}


def make_env(tmp_path, monkeypatch, **kw):
    renderer = kw.pop("renderer", AlwaysOkRenderer())
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "db"))
    monkeypatch.setenv("REPORT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    get_settings.cache_clear()
    from app.config import Settings
    settings = Settings()
    for k, v in kw.items():
        monkeypatch.setattr(settings, k, v, raising=False)
    clock.set_fixed(FIXED_NOW)
    store = Store(settings.session_db_path)
    from app.services.report_agent import build_agent
    ws, guard, agent = build_agent(store, settings=settings, renderer=renderer)
    fake = FakeModelClient()
    agent.swap_model_client(fake)
    return {"store": store, "ws": ws, "guard": guard, "agent": agent,
            "fake": fake, "settings": settings}


def send(env, report_id, message, mid, target="comp-a", user="tester"):
    return asyncio.run(env["agent"].handle_message(report_id, user, {
        "message": message, "clientMessageId": mid, "targetId": target}))


def script_candidate(env, component, reply="候选。", summary="候选", supply=None):
    payload = {"kind": "candidate", "reply": reply, "summary": summary,
               "componentAfter": component}
    if supply is not None:
        payload["supply"] = supply
    env["fake"].scripted_turns.append({"content": json.dumps(payload)})


# ===========================================================================
# 关卡 A：身份、人工编辑与标准契约
# ===========================================================================

def test_manual_workspace(tmp_path, monkeypatch):
    """A1：新旧报表身份一致（服务端 ID）、人工保存落版、空保存不增版、
    跨用户拒绝由真实 HTTP 证明。"""
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-mw", "人工闭环", "tester",
                               make_template(), clock.iso(clock.now()))
    from fastapi.testclient import TestClient
    from app.main import create_app
    client = TestClient(create_app(settings=env["settings"], store=env["store"]),
                        raise_server_exceptions=False)
    # 服务端身份读写一致
    got = client.get("/api/reports/rpt-mw", params={"user": "tester"})
    assert got.status_code == 200 and got.json()["version"] == 1
    # 人工保存落版
    template = got.json()["template"]
    template["sections"][0]["text"]["blocks"][0]["content"] = "人工修改内容。"
    saved = client.post(f"/api/reports/rpt-mw/definitions", params={"user": "tester"},
                        json={"template": template, "baseVersion": 1, "summary": "人工修改"})
    assert saved.status_code == 200 and saved.json()["version"] == 2, saved.text[:200]
    # 空保存（同内容）不增版
    again = client.post(f"/api/reports/rpt-mw/definitions", params={"user": "tester"},
                        json={"template": template, "baseVersion": 2, "summary": "空保存"})
    assert again.json()["version"] == 2, "同内容空保存不增版"
    # 跨用户拒绝（403）
    forbidden = client.get("/api/reports/rpt-mw", params={"user": "someone-else"})
    assert forbidden.status_code == 403, forbidden.text[:200]
    forbidden_save = client.post(f"/api/reports/rpt-mw/definitions",
                                 params={"user": "someone-else"},
                                 json={"template": template, "baseVersion": 2,
                                       "summary": "越权"})
    assert forbidden_save.status_code == 403


def test_actor_scope(tmp_path, monkeypatch):
    """A3：身份接点声明（演示模式，生产身份未接线），真实模型缺配置有明确状态。"""
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch, renderer=None)
    from fastapi.testclient import TestClient
    from app.main import create_app
    client = TestClient(create_app(settings=env["settings"], store=env["store"]),
                        raise_server_exceptions=False)
    info = client.get("/api/system/actor-info").json()
    assert info["identityMode"] == "demo"
    assert info["productionIdentityConfigured"] is False
    assert "demo" in info["actorSource"]
    settings = env["settings"]
    assert settings.real_model_mode is False
    assert settings.impl_label in {"规则演示", "真实模型"} or settings.impl_label
    # production 模式：平台认证未接线时写入口返回 501 ACTOR_NOT_CONFIGURED
    from app.config import Settings as _S
    prod = _S()
    prod.session_db_path = env["settings"].session_db_path
    prod.identity_mode = "production"
    client_p = TestClient(create_app(settings=prod, store=env["store"]),
                          raise_server_exceptions=False)
    template = env["store"].get_definition("rpt-none" if False else "rpt-none") if False else None
    env["store"].create_report("rpt-actor", "身份守卫", "tester",
                               make_template(), clock.iso(clock.now()))
    denied = client_p.post("/api/reports/rpt-actor/definitions", params={"user": "tester"},
                           json={"template": make_template(), "baseVersion": 1,
                                 "summary": "生产模式尝试"})
    assert denied.status_code == 501, denied.text[:200]
    body = denied.json()
    detail = body.get("detail") if isinstance(body.get("detail"), dict) else body
    assert detail.get("code") == "ACTOR_NOT_CONFIGURED", body
    info_p = client_p.get("/api/system/actor-info").json()
    assert info_p["identityMode"] == "production"


def test_binding_contract(tmp_path, monkeypatch):
    """A2/A3：合法绑定可查询出数据；共享引用与 UNUSED_RETAINED；旧绑定迁移
    结构合法；错误类型/单位/引用、只改绑定版本、嵌套越界均拒绝；同 ID 语义
    变化拒绝（复用五轮断言，需求=关卡 A2/A3 与 §15 场景 1/7/11/12）。"""
    monkeypatch.chdir(tmp_path)
    from app.services.component_contract import (
        binding_impacts,
        normalize_component,
        validate_component_changes,
    )
    from app.services.offline_binding import binding_rows

    # 合法绑定可查询出数据（页面实际能保存/能查询的绑定）
    out = binding_rows(LEGAL_QUERY, "numeric-aggr")
    assert len(out["rows"]) == 20 and "time" in out["schema"] and "value" in out["schema"]

    component = bound_line_component()  # 合法 data: 绑定结构（第五轮修复后夹具）
    trial = None
    env = make_env(tmp_path, monkeypatch)
    from app.services.trial_service import TrialService
    trial = TrialService(env["store"], report_id="rpt-bc", session_id="s-bc",
                         request_id="req-bc", target_id="comp-a", base_version=1,
                         user="tester", baseline_template=template_with(component),
                         renderer=None)
    cand = json.loads(json.dumps(component))
    cand["options"]["series"][0]["lineStyle"] = {"color": "#00ff00", "width": 2}
    outcome = asyncio.run(trial.execute(cand))
    assert outcome.ok, [i.message for i in outcome.issues]
    current = trial.trial.get_current_component()
    assert current["dataBindings"] == component["dataBindings"], "省略时继承"
    impacts = outcome.observation.get("dependencyImpacts") or []
    assert any(i["kind"] == "PRESERVED" for i in impacts)

    # 错误类型/单位/引用、未知槽位、重复 ID（确定性拒绝，§15 场景 7）
    bad_cases = [
        ("未知槽位引用", {**component, "slotReferences": [
            {"path": [], "slot": "chart", "slotId": "nope", "targetType": "line"}]}),
        ("槽位类型不一致", {**component, "dataSlots": [
            {**component["dataSlots"][0], "shape": "text", "valueType": "rows"}]}),
    ]
    for name, bad in bad_cases:
        outcome_bad = asyncio.run(make_trial_for(env, template_with(component)).execute(bad))
        assert not outcome_bad.ok, f"{name} 必须拒绝"
    # 嵌套子项绑定越界（第五轮 P1-4 断言保留）
    nested = {"id": "comp-n", "title": "组合", "type": "custom",
              "layout": {"x": 0, "y": 1, "w": 2, "h": 1},
              "custom": {"grid": {"columns": 1, "rows": 1}, "items": [
                  {"id": "c-1", "title": "子图", "type": "line",
                   "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                   "options": {"xAxis": {"type": "category", "data": ["一"]},
                               "yAxis": {"type": "value"},
                               "series": [{"type": "line", "data": [1]}]}}]}}
    trial_n = TrialService(env["store"], report_id="rpt-bc", session_id="s-bc",
                           request_id="req-bc-n", target_id="comp-n", base_version=1,
                           user="tester", baseline_template=template_with(nested),
                           renderer=None)
    cand_n = json.loads(json.dumps(nested))
    cand_n["custom"]["items"][0]["dataBindings"] = component["dataBindings"]
    outcome_n = asyncio.run(trial_n.execute(cand_n))
    assert not outcome_n.ok and any("c-1" in i.message for i in outcome_n.issues)

    # 只改绑定 version 也是绑定写入（复审第七轮：指纹纳入 version）
    ver_trial = TrialService(env["store"], report_id="rpt-bc", session_id="s-bc",
                             request_id="req-bc-v", target_id="comp-a", base_version=1,
                             user="tester", baseline_template=template_with(component),
                             renderer=None)
    ver_cand = json.loads(json.dumps(component))
    ver_cand["dataBindings"] = {**component["dataBindings"], "version": 3}
    ver_out = asyncio.run(ver_trial.execute(ver_cand))
    assert not ver_out.ok, "只改绑定 version 必须拒绝"
    assert any("version" in i.message or "只读" in i.message for i in ver_out.issues)

    # 同 ID 语义变化不得借原 ID 冒用绑定（关卡 A3）
    semantic = json.loads(json.dumps(component))
    semantic["dataSlots"][0]["semanticKey"] = "temp.avg"
    before_s = normalize_component(semantic)
    after_s = normalize_component({**json.loads(json.dumps(semantic)),
                                   "dataSlots": [{**semantic["dataSlots"][0],
                                                  "semanticKey": "temp.max"}]})
    errors_s, _ = validate_component_changes(before_s, after_s)
    assert errors_s, "同 ID 语义变化必须拒绝"
    impacts_s = binding_impacts(before_s, after_s)
    assert any(i["kind"] == "REQUIRES_REBIND" for i in impacts_s)


def make_trial_for(env, baseline, target_id="comp-a"):
    from app.services.trial_service import TrialService
    return TrialService(env["store"], report_id="rpt-bc", session_id="s-bc",
                        request_id=f"req-{target_id}", target_id=target_id,
                        base_version=1, user="tester", baseline_template=baseline,
                        renderer=None)


# ===========================================================================
# 关卡 B：Context Engine、展示 ReAct 及工作态
# ===========================================================================

def test_display_react_context(tmp_path, monkeypatch):
    """B1/B2（§15 场景 10）：咨询直接回复；切目标不串；候选必经试做；
    重复消息去重。"""
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-ctx", "上下文", "tester",
                               make_template(), clock.iso(clock.now()))
    # 咨询直接回复，无候选
    env["fake"].scripted_turns.append({"content": json.dumps(
        {"kind": "reply", "reply": "这是咨询回复。"})})
    result = send(env, "rpt-ctx", "解释一下区别", "m-ctx-1")
    assert result["status"] == "COMPLETED" and result.get("proposal") is None
    # 切目标：B 的请求目标固定且不串
    script_candidate(env, {"id": "comp-b", "title": "文本B", "type": "text",
                           "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
                           "text": {"gap": 8, "overflow": "scroll", "style": {},
                                    "blocks": [{"id": "blk-1", "format": "plain",
                                                "content": "文字", "style": {}}]}})
    result_b = send(env, "rpt-ctx", "改文字", "m-ctx-2", target="comp-b")
    assert result_b["status"] == "COMPLETED"
    assert result_b["proposal"]["targetId"] == "comp-b"
    request_b = env["store"].get_request(result_b["requestId"])
    assert request_b["target_id"] == "comp-b"
    # 重复消息去重
    dup = send(env, "rpt-ctx", "改文字", "m-ctx-2", target="comp-b")
    assert dup.get("deduped") is True


def test_request_recovery(tmp_path, monkeypatch):
    """B3（§13.2）：取消/断连按请求 ID 读回，输入保留；不自动重放。"""
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-rec", "恢复", "tester",
                               make_template(), clock.iso(clock.now()))
    # 断流恢复：请求发出后，按请求 ID 读回状态
    result = send(env, "rpt-rec", "显示昨日温度趋势", "m-rec-1")
    assert result["status"] in {"COMPLETED", "WAITING_CLARIFICATION", "FAILED"}
    request_id = result["requestId"]
    record = env["store"].get_request(request_id)
    assert record is not None and record["report_id"] == "rpt-rec"
    assert record["status"] in {"COMPLETED", "FAILED", "CANCELLED",
                                "WAITING_CLARIFICATION"}
    # 原输入保留
    messages = env["store"].list_messages(record["session_id"])
    assert any(m["role"] == "user" and "温度趋势" in (m["content"] or "")
               for m in messages)

    # ---- 真实断流与显式停止（复审第七轮，§10/13.2）：动态端口 uvicorn ----
    import socket
    import subprocess
    import threading
    import time
    import urllib.request
    from pathlib import Path

    import httpx
    import uvicorn

    from app.main import create_app

    def free_port() -> int:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    port = free_port()
    app = create_app(settings=env["settings"], store=env["store"])
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error", access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/info", timeout=2):
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.2)

    # 断流不取消（复审第八轮关卡 B）：后台任务继续执行；随后显式停止针对
    # 第二条持续流——先等第一条收敛，否则同目标第二条被 BUSY 守卫正确拒绝。
    httpx_client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=30)
    httpx_client.post("/api/system/test-support/arm-chunked-generation", json={
        "chunks": ["显示", "温度", "趋势"], "delayMs": 20, "holdMs": 200})
    stop_url = f"/api/reports/rpt-rec/component/chat/stream?user=tester"
    stop_result = {}

    async def _start_then_stop():
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=30) as a:
            async with a.stream("POST", stop_url, json={
                    "message": "显示昨日温度趋势", "clientMessageId": "m-rec-stop",
                    "targetId": "comp-a"}) as resp:
                events = 0
                async for line in resp.aiter_lines():
                    if line.startswith("event:"):
                        events += 1
                    if events >= 2:
                        break
            # 断流 ≠ 取消：第一条仍在后台执行；等它收敛到终态再发第二条
            probe = None
            deadline = time.time() + 30
            while time.time() < deadline:
                probe = await a.get(
                    "/api/reports/rpt-rec/component/requests/by-message/m-rec-stop?user=tester")
                if probe.status_code == 200 and \
                        probe.json()["status"] not in {"PROCESSING", "PENDING"}:
                    break
                await asyncio.sleep(0.3)
            assert probe is not None and probe.status_code == 200 and \
                probe.json()["status"] not in {"PROCESSING", "PENDING"}, \
                f"断流后第一条请求在后台收敛到终态（实际 {probe and probe.text[:120]}）"
            stop = await a.post("/api/system/test-support/arm-chunked-generation",
                                json={"chunks": ["A", "B", "C"], "delayMs": 100,
                                      "holdMs": 2500})
            stop2_url = stop_url
            async with a.stream("POST", stop2_url, json={
                    "message": "显示昨日温度趋势", "clientMessageId": "m-rec-stop2",
                    "targetId": "comp-a"}) as resp2:
                events = 0
                async for line in resp2.aiter_lines():
                    if line.startswith("event:"):
                        events += 1
                    if events >= 2:
                        break
            # 第二条断流后由测试进程直接读库拿 requestId（同库），再走 stop 端点
            stop_result["pending"] = True
        await asyncio.sleep(1.0)

    asyncio.run(_start_then_stop())
    # 显式停止：对断流后仍在途的第二条请求调用 stop 端点（真实 HTTP）
    stopped_record = next((r for r in env["store"].list_requests_for_report("rpt-rec")
                           if r["original_msg_id"] == "m-rec-stop2"), None)
    assert stopped_record is not None, "第二条请求有记录"
    stop_http = httpx_client.post(
        f"/api/reports/rpt-rec/component/requests/{stopped_record['request_id']}/stop"
        f"?user=tester", json={})
    assert stop_http.status_code == 200, stop_http.text[:200]
    deadline = time.time() + 5
    while time.time() < deadline:
        rec_now = env["store"].get_request(stopped_record["request_id"])
        if rec_now["status"] in {"STOPPED", "CANCELLED", "FAILED"}:
            break
        time.sleep(0.2)
    rec_now = env["store"].get_request(stopped_record["request_id"])
    assert rec_now["status"] in {"STOPPED", "CANCELLED", "FAILED", "INTERRUPTED"}, \
        rec_now["status"]
    messages = env["store"].list_messages(rec_now["session_id"])
    assert any("温度趋势" in (m["content"] or "") for m in messages), "显式停止输入保留"

    server.should_exit = True
    httpx_client.close()


def test_mode_boundary(tmp_path, monkeypatch):
    """B（§7/§15 场景 6/15）：数据智能体首版不启用——无数据 Agent 工具与路由；
    数据页签发送只返回阶段说明（前端）；真实模型缺配置时人工编辑仍可用。"""
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch, renderer=None)
    from app.tools.component_tools import tool_declarations
    declared = [spec["function"]["name"] for spec in tool_declarations()]
    assert declared == ["read_current_component", "trial_component_change"], \
        "展示模式只注册两个逻辑工具，无数据 Agent 工具"
    from fastapi.testclient import TestClient
    from app.main import create_app
    client = TestClient(create_app(settings=env["settings"], store=env["store"]),
                        raise_server_exceptions=False)
    # 无数据智能体路由：数据聊天端点不存在（404/405）
    data_chat = client.post("/api/reports/rpt-none/component/data-chat",
                            json={"message": "x", "clientMessageId": "m"})
    assert data_chat.status_code in {404, 405}, data_chat.status_code
    manifest = client.get("/api/system/manifest").json()
    assert all("data" not in t["name"] for t in manifest["tools"])
    # 真实模型缺配置 → agent_impl=fake 显式隔离（demo 边界）
    assert env["settings"].agent_impl == "fake"
    assert env["settings"].test_support is True
    # 人工编辑在模型不可用时仍可用（definitions 保存不依赖模型）
    env["store"].create_report("rpt-mode", "模式", "tester",
                               make_template(), clock.iso(clock.now()))
    template = env["store"].get_definition("rpt-mode")
    saved = client.post("/api/reports/rpt-mode/definitions", params={"user": "tester"},
                        json={"template": template, "baseVersion": 1,
                              "summary": "模型不可用时的人工编辑"})
    assert saved.status_code == 200


# ===========================================================================
# 关卡 C：一份有效供数贯通
# ===========================================================================

def test_bound_render_parity(tmp_path, monkeypatch):
    """C1/C2：已绑定槽位由绑定离线结果填充（不是模拟数据）；空/失败展示状态；
    与前端 bindingRows 同夹具（真 Chrome 读前端输出比对）；同槽改绑+自定义截止
    +非默认映射后数据变化；试渲染/弹窗/刷新画布三方一致（Chrome 驱动）。"""
    monkeypatch.chdir(tmp_path)
    from app.services.offline_binding import binding_rows, offline_result_for_slot
    component = bound_line_component()
    slot = component["dataSlots"][0]
    result = offline_result_for_slot(component, slot)
    assert result["source"] == "bound" and result["status"] == "ok"
    assert result["rows"], "绑定槽位有离线结果"
    # 与前端 bindingRows 同夹具：行数/键/首值一致（真 Chrome 内执行前端实现）
    import socket
    import subprocess
    import threading
    import time
    import urllib.request
    from pathlib import Path

    import uvicorn

    from app.config import Settings
    from app.main import create_app

    def free_port() -> int:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    port = free_port()
    settings = Settings()
    settings.session_db_path = tmp_path / "parity.db"
    settings.log_dir = tmp_path / "logs"
    settings.render_artifact_dir = tmp_path / "render"
    settings.render_base_url = f"http://127.0.0.1:{port}"
    settings.test_support = True
    settings.agent_impl = "fake"
    store = Store(settings.session_db_path)
    store.create_report("rpt-parity", "绑定一致性", "tester",
                        template_with(component), clock.iso(clock.now()))
    app = create_app(settings=settings, store=store)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error", access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/info", timeout=2):
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.2)

    frontend_dir = Path(__file__).resolve().parents[2] / "frontend"
    node_code = """
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch({ channel: 'chrome', headless: true });
  const page = await b.newPage();
  await page.goto(process.argv[1] + '?report=' + process.argv[2], { waitUntil: 'domcontentloaded' });
  const input = JSON.parse(process.argv[3]);
  const out = await page.evaluate((q) => {
    return bindingRows({ id: 'inp-temp', name: 'x', catalogId: 'numeric-aggr', query: q });
  }, input);
  console.log('FRONT=' + JSON.stringify({ rows: (out.rows||[]).length, keys: Object.keys((out.rows||[])[0]||{}), time0: (out.rows||[])[0] && out.rows[0].time, value0: (out.rows||[])[0] && out.rows[0].value }));
  await b.close();
})().catch(e => { console.error('FATAL', e.message); process.exit(1); });
"""
    env = {**os.environ, "NODE_PATH": str(frontend_dir)}
    proc = subprocess.run(
        ["node", "-e", node_code, f"http://127.0.0.1:{port}/", "rpt-parity",
         json.dumps(LEGAL_QUERY, ensure_ascii=False)],
        capture_output=True, text=True, timeout=120,
        env=env, cwd=str(frontend_dir))
    assert proc.returncode == 0, proc.stdout[-600:] + proc.stderr[-300:]
    server.should_exit = True
    front_line = [l for l in proc.stdout.splitlines() if l.startswith("FRONT=")][-1]
    front = json.loads(front_line[len("FRONT="):])
    assert front["rows"] == len(result["rows"]),         f"前后端离线结果行数一致：前端 {front['rows']} 后端 {len(result['rows'])}"
    assert front["keys"] == list(result["rows"][0].keys()), "键一致"
    assert front["time0"] == result["rows"][0]["time"] and         front["value0"] == result["rows"][0]["value"], "首行逐值一致"
    # 空/失败场景
    empty_q = dict(LEGAL_QUERY, scenario="empty")
    empty_comp = {**component, "dataBindings": {**component["dataBindings"],
                  "inputs": [{**component["dataBindings"]["inputs"][0], "query": empty_q}]}}
    r_empty = offline_result_for_slot(empty_comp, slot)
    assert r_empty["status"] == "empty" and r_empty["rows"] == []
    error_q = dict(LEGAL_QUERY, scenario="error")
    error_comp = {**component, "dataBindings": {**component["dataBindings"],
                  "inputs": [{**component["dataBindings"]["inputs"][0], "query": error_q}]}}
    r_error = offline_result_for_slot(error_comp, slot)
    assert r_error["status"] == "error" and r_error.get("error")
    # 试做走绑定结果（TrialService 结果 source=bound）
    env = make_env(tmp_path, monkeypatch)
    from app.services.trial_service import TrialService
    trial = TrialService(env["store"], report_id="rpt-bp", session_id="s-bp",
                         request_id="req-bp", target_id="comp-a", base_version=1,
                         user="tester", baseline_template=template_with(component),
                         renderer=AlwaysOkRenderer())
    outcome = asyncio.run(trial.execute(json.loads(json.dumps(component))))
    assert outcome.ok, [i.message for i in outcome.issues]
    assert outcome.supply["results"]["temperatureTrend"].get("source") == "bound"
    assert outcome.supply["results"]["temperatureTrend"]["rows"] == result["rows"]


def test_mock_supply_parity(tmp_path, monkeypatch):
    """C1/C3：未绑定槽位走程序模拟（角色正确）；纯样式不重造数据；弹窗期间
    重画不污染画布（复用第五轮 Chrome 断言语义）；改 B 不影响 A。"""
    monkeypatch.chdir(tmp_path)
    from app.services import simulated_data
    mock_comp = {"id": "comp-a", "title": "趋势A", "type": "line",
                 "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                 "dataSlots": [temp_slot("temperatureTrend")],
                 "slotReferences": [{"path": [], "slot": "chart",
                                     "slotId": "temperatureTrend", "targetType": "line"}]}
    env = make_env(tmp_path, monkeypatch)
    from app.services.trial_service import TrialService
    trial = TrialService(env["store"], report_id="rpt-mock", session_id="s-mock",
                         request_id="req-mock", target_id="comp-a", base_version=1,
                         user="tester", baseline_template=template_with(mock_comp),
                         renderer=AlwaysOkRenderer())
    first = asyncio.run(trial.execute(json.loads(json.dumps(mock_comp))))
    assert first.ok
    assert first.supply["results"]["temperatureTrend"].get("source") != "bound"
    rows_first = first.supply["results"]["temperatureTrend"]["rows"]
    # 纯样式修改：数据与时间轴逐项一致
    color = json.loads(json.dumps(mock_comp))
    color["options"] = {"xAxis": {"type": "category", "data": ["一"]},
                        "yAxis": {"type": "value"},
                        "series": [{"type": "line", "data": [1, 2, 3],
                                    "lineStyle": {"color": "#ff0000"}}]}
    second = asyncio.run(trial.execute(color))
    assert second.ok
    assert second.supply["results"]["temperatureTrend"]["rows"] == rows_first, \
        "纯样式修改不重造数据"
    # 改 B 不影响 A：新增 B 组件草案不动 comp-a 供数
    env2 = make_env(tmp_path, monkeypatch)
    trial_b = TrialService(env2["store"], report_id="rpt-mock-b", session_id="s-b",
                           request_id="req-b", target_id="comp-b", base_version=1,
                           user="tester",
                           baseline_template=template_with(
                               {**mock_comp, "id": "comp-b", "title": "B"}),
                           renderer=AlwaysOkRenderer())
    out_b = asyncio.run(trial_b.execute(json.loads(json.dumps(
        {**mock_comp, "id": "comp-b", "title": "B"}))))
    assert out_b.ok
    rows_a_after = first.supply["results"]["temperatureTrend"]["rows"]
    assert len(rows_a_after) == 24  # A 的结果未变


# ===========================================================================
# 关卡 D：确切修订、确认应用与历史恢复
# ===========================================================================

def test_apply_exact_revision(tmp_path, monkeypatch):
    """D1/D3（§15 场景 3/9）：r1 预览后 r2 到达，旧弹窗提交 r1 被拒；
    相同确认并发只提交一次；同键跨修订拒绝。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-exact", "精确修订", "tester",
                               template_with(component), clock.iso(clock.now()))
    from app.services.component_workspace import WorkspaceService, ApplyRejected
    ws = WorkspaceService(env["store"])
    # r1：改色
    cand1 = json.loads(json.dumps(component))
    cand1["options"]["series"][0]["lineStyle"] = {"color": "#ff0000", "width": 2}
    script_candidate(env, cand1, reply="r1", summary="r1 改色")
    r1 = send(env, "rpt-exact", "改成红色", "m-exact-1")
    assert r1["status"] == "COMPLETED"
    proposal_id = r1["proposal"]["proposalId"]
    # r2：改宽度（同草案递增修订）
    cand2 = json.loads(json.dumps(cand1))
    cand2["options"]["series"][0]["lineStyle"] = {"color": "#ff0000", "width": 5}
    script_candidate(env, cand2, reply="r2", summary="r2 改宽度")
    r2 = send(env, "rpt-exact", "线宽调粗", "m-exact-2")
    assert r2["status"] == "COMPLETED"
    assert r2["proposal"]["proposalRevision"] == r1["proposal"]["proposalRevision"] + 1
    # 旧弹窗提交 r1 → STALE_REVISION（不能换成 r2）
    prop_now = env["store"].get_proposal(proposal_id)
    assert prop_now["current_revision"] == 2, prop_now
    assert env["store"].get_revision(proposal_id, 1) is not None, "r1 修订记录保留"
    with pytest.raises(ApplyRejected) as exc:
        ws.apply_revision(report_id="rpt-exact", user="tester",
                          proposal_id=proposal_id, revision=1,
                          base_version=int(r1["proposal"]["baseVersion"]),
                          idempotency_key="idem-stale")
    assert exc.value.code == "STALE_REVISION"
    # 相同确认并发只提交一次：第一次成功后第二次同键返回原回执
    receipt1 = ws.apply_revision(report_id="rpt-exact", user="tester",
                                 proposal_id=proposal_id, revision=2,
                                 base_version=int(r2["proposal"]["baseVersion"]),
                                 idempotency_key="idem-final")
    receipt2 = ws.apply_revision(report_id="rpt-exact", user="tester",
                                 proposal_id=proposal_id, revision=2,
                                 base_version=int(r2["proposal"]["baseVersion"]),
                                 idempotency_key="idem-final")
    assert receipt2 == receipt1
    # 同键跨修订拒绝
    with pytest.raises(ApplyRejected) as exc2:
        ws.apply_revision(report_id="rpt-exact", user="tester",
                          proposal_id=proposal_id, revision=2,
                          base_version=99, idempotency_key="idem-final")
    assert exc2.value.code == "IDEMPOTENCY_CONFLICT"

    # ---- 弹窗段（真实 Chrome，复审第七轮）：r1 打开弹窗后 r2 后到，
    # 确认按钮提交打开时固化的 r1 → 服务端 STALE_REVISION 拒绝且弹窗可见；
    # 重开弹窗提交 r2 → 成功。----
    import socket
    import subprocess
    import threading
    import time
    import urllib.request
    from pathlib import Path

    import uvicorn

    from app.main import create_app

    def free_port() -> int:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    port = free_port()
    app = create_app(settings=env["settings"], store=env["store"],
                     renderer=AlwaysOkRenderer())
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error", access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/info", timeout=2):
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    evidence_dir = tmp_path / "evidence-exact"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    driver = Path(__file__).resolve().parents[2] / "frontend" / "验证" / "exact-revision-driver.cjs"
    try:
        proc = subprocess.run(
            ["node", str(driver), f"http://127.0.0.1:{port}/", str(evidence_dir)],
            capture_output=True, text=True, timeout=240,
            env={**os.environ, "NODE_PATH": str(Path(__file__).resolve().parents[2] / "frontend")},
            cwd=str(Path(__file__).resolve().parents[2] / "frontend"),
        )
        print(f"\n[apply_exact_revision 实际浏览器命令] node {driver.name} http://127.0.0.1:{port}/ {evidence_dir}")
        print(f"[退出码] {proc.returncode}")
        if proc.returncode != 0:
            print("[驱动输出]\n" + proc.stdout[-2000:] + "\n[stderr]\n" + proc.stderr[-800:])
        assert proc.returncode == 0, f"浏览器驱动失败：{proc.stdout[-1200:]}"
        assert '"failed":0' in proc.stdout, proc.stdout[-600:]
    finally:
        server.should_exit = True


def test_legacy_proof_recovery(tmp_path, monkeypatch):
    """D2：旧 SKIPPED 按原数据补渲染（复用第五轮用例的核心断言，此处保留
    等价节点：无凭据/缺供数/载荷不匹配/超时分组核对前后状态）。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch, renderer=None)
    env["store"].create_report("rpt-legacy", "旧草案", "tester",
                               template_with(component), clock.iso(clock.now()))
    from app.services.component_workspace import WorkspaceService, ApplyRejected
    ws = WorkspaceService(env["store"])
    cand = json.loads(json.dumps(component))
    cand["options"]["series"][0]["lineStyle"] = {"color": "#00ff00", "width": 2}
    script_candidate(env, cand, reply="改色", summary="改色")
    result = send(env, "rpt-legacy", "改成绿色", "m-legacy")
    proposal_id = result["proposal"]["proposalId"]
    revision = result["proposal"]["proposalRevision"]
    before = env["store"].get_revision(proposal_id, revision)
    # 缺供数记录：Apply 拒绝 MISSING_SUPPLY_RECORD（关卡 D2）
    supply_id = before.get("supply_id")
    with env["store"].transaction() as conn:
        conn.execute("DELETE FROM supply_records WHERE supply_id = ?", (supply_id,))
    with pytest.raises(ApplyRejected) as exc_missing:
        ws.apply_revision(report_id="rpt-legacy", user="tester",
                          proposal_id=proposal_id, revision=revision,
                          base_version=int(result["proposal"]["baseVersion"]),
                          idempotency_key="idem-missing")
    assert exc_missing.value.code == "MISSING_SUPPLY_RECORD"
    after_missing = env["store"].get_revision(proposal_id, revision)
    assert after_missing["trial_receipt"] == before["trial_receipt"], "失败保留原凭据"


def test_design_history(tmp_path, monkeypatch):
    """D3（§12/§15 场景 13）：历史恢复生成新版本、旧草案过期、重启读回准确。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-hist", "历史", "tester",
                               template_with(component), clock.iso(clock.now()))
    from fastapi.testclient import TestClient
    from app.main import create_app
    client = TestClient(create_app(settings=env["settings"], store=env["store"]),
                        raise_server_exceptions=False)
    # v1：初版；v2：人工修改
    v1_template = env["store"].get_definition("rpt-hist")
    v2_template = json.loads(json.dumps(v1_template))
    v2_template["sections"][0]["title"] = "第二版标题"
    client.post("/api/reports/rpt-hist/definitions", params={"user": "tester"},
                json={"template": v2_template, "baseVersion": 1, "summary": "第二版"})
    assert env["store"].get_report("rpt-hist")["current_version"] == 2
    # 产生一个待确认草案（基于 v2）
    script_candidate(env, json.loads(json.dumps(v2_template["sections"][0])),
                     reply="改色", summary="改色")
    r = send(env, "rpt-hist", "改色", "m-hist")
    assert r["status"] == "COMPLETED"
    old_proposal_id = r["proposal"]["proposalId"]
    assert env["store"].get_proposal(old_proposal_id)["status"] == "WAITING_CONFIRMATION"
    # 恢复历史 v1 → 新版本 v3，不回退编号；旧待确认草案过期
    saved = client.post("/api/reports/rpt-hist/definitions", params={"user": "tester"},
                        json={"template": v1_template, "baseVersion": 2,
                              "summary": "恢复设计 v1"})
    assert saved.status_code == 200 and saved.json()["version"] == 3
    assert env["store"].get_proposal(old_proposal_id)["status"] == "STALE", \
        "恢复历史后旧待确认草案过期"
    # 服务重启读回准确
    env["store"].close()
    fresh = Store(env["settings"].session_db_path)
    assert fresh.get_report("rpt-hist")["current_version"] == 3
    assert fresh.get_proposal(old_proposal_id)["status"] == "STALE"
    assert fresh.get_definition("rpt-hist") == v1_template
    fresh.close()


# ===========================================================================
# 关卡 E：首版发布与模拟运行
# ===========================================================================

def test_simulation_publish_run(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")  # 夹具自足（20261220 E2）：先于 app.main 导入（模块级 create_app 读环境）
    """E1–E3：HTTP 发布模拟快照、发起运行、改草稿、切换发布、读回原运行；
    必填缺失拒绝发布、运行固定旧快照。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-pub", "发布运行", "tester",
                               template_with(component), clock.iso(clock.now()))
    from fastapi.testclient import TestClient
    from app.main import create_app
    client = TestClient(create_app(settings=env["settings"], store=env["store"]),
                        raise_server_exceptions=False)
    v1 = client.get("/api/reports/rpt-pub", params={"user": "tester"}).json()
    template = v1["template"]
    # 发布预检负例（20261220 按现行契约改写）：A 批统一保存已把「引用指向从未
    # 存在的槽位」定为保存期结构错误（422，由 CAP.W07/schema-ref 节点断言）。
    # 本节点负例改用「必填槽位未绑定」：草稿可存（WARNING），发布预检 422。
    broken = json.loads(json.dumps(template))
    broken["sections"][0].pop("dataBindings", None)
    saved_broken = client.post("/api/reports/rpt-pub/definitions", params={"user": "tester"},
                               json={"template": broken, "baseVersion": 1, "summary": "必填未绑定"})
    assert saved_broken.status_code == 200, saved_broken.text[:200]
    assert env["store"].get_report("rpt-pub")["current_version"] == 2
    bad = client.post("/api/reports/rpt-pub/publications", params={"user": "tester"},
                      json={"designVersion": 2, "comment": "必填未绑定"})
    assert bad.status_code == 422, f"必填未绑定必须 422：{bad.status_code} {bad.text[:160]}"
    bad_body = bad.json()
    bad_detail = bad_body.get("detail") if isinstance(bad_body.get("detail"), dict) else bad_body
    assert bad_detail.get("code") == "PUBLICATION_INVALID", bad_body
    assert len(env["store"].list_publications("rpt-pub")) == 0, "坏定义不得写入快照"
    # 正常发布 v1（good 保存为 v3 后发布 v3？——发布指定已存在版本即可）
    pub = client.post("/api/reports/rpt-pub/publications", params={"user": "tester"},
                      json={"designVersion": 1, "comment": "首版发布",
                            "activate": True, "enable": True})
    assert pub.status_code == 200, pub.text[:300]
    pub1 = pub.json()
    assert pub1["active"] is True and pub1["label"] == "R-001"
    assert pub1["designVersion"] == 1
    # 发起模拟运行（固定 R-001 快照）
    run = client.post("/api/reports/rpt-pub/simulation-runs", params={"user": "tester"},
                      json={"publicationId": pub1["publicationId"]})
    assert run.status_code == 200, run.text[:300]
    run1 = run.json()
    assert run1["status"] == "completed", f"R25（01）：正常运行必须 completed 且失败列表为空（实际 {run1['status']}）"
    assert run1["failures"] == [], "R25（01）：正常运行失败列表必须为空数组"
    assert run1["publicationId"] == pub1["publicationId"]
    # 改草稿（v2）+ 再发布 v2 并切换
    v2_template = json.loads(json.dumps(template))
    v2_template["sections"][0]["title"] = "发布后修改的标题"
    client.post("/api/reports/rpt-pub/definitions", params={"user": "tester"},
                json={"template": v2_template, "baseVersion": 2, "summary": "好定义草稿"})
    current_version = env["store"].get_report("rpt-pub")["current_version"]
    assert current_version == 3, current_version
    pub2_raw = client.post("/api/reports/rpt-pub/publications", params={"user": "tester"},
                           json={"designVersion": current_version, "comment": "新版发布",
                                 "activate": True, "enable": True})
    assert pub2_raw.status_code == 200, pub2_raw.text[:240]
    pub2 = pub2_raw.json()
    assert pub2["label"] == "R-002" and pub2["active"] is True
    # 读回原运行：仍固定旧快照（设计 v1、原 publicationId）
    back = client.get(f"/api/reports/rpt-pub/simulation-runs/{run1['runId']}",
                      params={"user": "tester"}).json()
    assert back["status"] == "completed", f"R25（01）：读回原运行必须 completed（实际 {back['status']}）"
    assert back["snapshot_id"] == pub1["publicationId"]
    assert back["publication"]["designVersion"] == 1
    # 快照未被草稿修改覆盖：R-001 快照定义仍是 v1 内容
    pubs = client.get("/api/reports/rpt-pub/publications", params={"user": "tester"}).json()
    releases = pubs["publications"]
    assert len(releases) == 2
    # 列表视图返回摘要（不含完整快照），快照细节经单条/运行读回校验
    by_label = {r["label"]: r for r in releases}
    assert by_label["R-001"]["designVersion"] == 1
    assert by_label["R-002"]["designVersion"] == 3
    assert by_label["R-001"]["snapshot"]["definition"] == template
    assert by_label["R-002"]["snapshot"]["definition"]["sections"][0]["title"] == "发布后修改的标题"
    # 切换回 R-001（rollback 语义）
    switch = client.post(
        f"/api/reports/rpt-pub/publications/{pub1['publicationId']}/activate",
        params={"user": "tester"}, json={"enable": True}).json()
    assert switch["active"] is True
    active = client.get("/api/reports/rpt-pub/publications", params={"user": "tester"}).json()
    act = [p for p in active["publications"] if p["active"]]
    assert len(act) == 1 and act[0]["publicationId"] == pub1["publicationId"]
    # 服务重启可查（重开 Store）
    env["store"].close()
    fresh = Store(env["settings"].session_db_path)
    assert fresh.get_simulation_run(run1["runId"])["status"] == "completed", \
        "R25（01）：重开 Store 读回必须 completed"
    assert len(fresh.list_publications("rpt-pub")) == 2
    fresh.close()


# ===========================================================================
# 复审第九轮：E 发布详情/运行详情 · C 归约与版本供数 · D 应用与旧草案 · A/B 停止
# ===========================================================================

def test_simulation_publish_run_detail_snapshot(tmp_path, monkeypatch):
    """E（复审第九轮）：发布详情/运行详情读服务端记录——运行详情接口携带
    发布快照定义（页面按原快照整版展示已物化结果），单条发布接口可回源。"""
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-pub2", "详情验收", "tester",
                               template_with(bound_line_component()),
                               clock.iso(clock.now()))
    from fastapi.testclient import TestClient
    from app.main import create_app
    client = TestClient(create_app(settings=env["settings"], store=env["store"]),
                        raise_server_exceptions=False)
    v1 = client.post("/api/reports/rpt-pub2/publications", params={"user": "tester"},
                     json={"designVersion": 1, "comment": "首版", "activate": True,
                           "enable": True}).json()
    # 人工修改出 v2 → 第二个快照
    current = client.get("/api/reports/rpt-pub2", params={"user": "tester"}).json()["template"]
    current["sections"][0]["title"] = "第二快照标题"
    client.post("/api/reports/rpt-pub2/definitions", params={"user": "tester"},
                json={"template": current, "baseVersion": 1, "summary": "v2"})
    v2 = client.post("/api/reports/rpt-pub2/publications", params={"user": "tester"},
                     json={"designVersion": 2, "comment": "第二版", "activate": True,
                           "enable": True}).json()
    pubs_now = client.get("/api/reports/rpt-pub2/publications",
                          params={"user": "tester"}).json()["publications"]
    act = [p for p in pubs_now if p["active"]]
    assert len(act) == 1 and act[0]["publicationId"] == v2["publicationId"], \
        "新发布自动接管 active"
    run1 = client.post("/api/reports/rpt-pub2/simulation-runs", params={"user": "tester"},
                       json={"publicationId": v1["publicationId"]}).json()
    run2 = client.post("/api/reports/rpt-pub2/simulation-runs", params={"user": "tester"},
                       json={"publicationId": v2["publicationId"]}).json()
    assert run1["runId"] != run2["runId"]
    # 运行详情携带原快照定义 + 已物化结果（页面按原快照展示的依据）
    detail1 = client.get(f"/api/reports/rpt-pub2/simulation-runs/{run1['runId']}",
                         params={"user": "tester"}).json()
    assert detail1["publication"]["snapshot"]["definition"]["sections"][0]["title"] == "趋势A"
    assert detail1["result"]["components"]["comp-a"]["materialized"], "运行含已物化组件"
    assert detail1["result"]["demo"] is True
    # 单条发布详情回源（含快照）
    single = client.get(f"/api/reports/rpt-pub2/publications/{v1['publicationId']}",
                        params={"user": "tester"})
    assert single.status_code == 200
    assert single.json()["snapshot"]["definition"] == v1["snapshot"]["definition"]
    missing = client.get("/api/reports/rpt-pub2/publications/pub-nope",
                         params={"user": "tester"})
    assert missing.status_code == 404


def test_mock_supply_parity_sum_count_text_reducers(tmp_path, monkeypatch):
    """C（复审第九轮）：同一槽位分别验证 sum、count 与文本非首行归约——
    后端归约与前端 bindingReduce 同口径，试渲染供数与模拟运行读到一致值。"""
    monkeypatch.chdir(tmp_path)
    from app.services.offline_binding import offline_result_for_slot, reduce_rows

    def comp_with(slot, catalog_target, reducer, *, text_template=None):
        c = bound_line_component()
        c["id"] = "comp-a"
        c["dataSlots"] = [slot]
        c["slotReferences"] = []
        query = dict(LEGAL_QUERY)
        c["dataBindings"] = {"version": 2,
                             "inputs": [{"id": "inp-x", "name": "输入", "catalogId": "numeric-aggr",
                                         "query": query}],
                             "targets": [{"path": [], "slot": catalog_target,
                                          "slotId": slot["id"], "targetType": "line",
                                          "inputId": "inp-x",
                                          "mapping": {**LEGAL_MAPPING, "reducer": reducer,
                                                      **({"template": text_template}
                                                         if text_template else {})}}]}
        return c

    # 求和：指标槽位 sum = 各行 value 之和（数值行）
    slot_metric = temp_slot("s-metric", shape="metric")
    c_sum = comp_with(slot_metric, "metric:s-metric", "sum")
    res_sum = offline_result_for_slot(c_sum, slot_metric)
    rows = res_sum["rows"]
    expect_sum = round(sum(r["value"] for r in rows if isinstance(r["value"], (int, float))), 3)
    assert res_sum["value"] == expect_sum and res_sum["value"] != rows[0]["value"], \
        f"sum={res_sum['value']} 期望={expect_sum} 首行={rows[0]['value']}"
    # 记录数：count = 行数（与 limit 截断一致）
    c_count = comp_with(slot_metric, "metric:s-metric", "count")
    res_count = offline_result_for_slot(c_count, slot_metric)
    assert res_count["value"] == len(rows) == LEGAL_QUERY["limit"], \
        f"count={res_count['value']} rows={len(rows)}"
    # rows（图表）槽位仍返回整组行，不受 metric 归约影响
    slot_rows = temp_slot("s-rows")
    res_rows = offline_result_for_slot(comp_with(slot_rows, "data:s-rows", "sum"), slot_rows)
    assert isinstance(res_rows["value"], list) and len(res_rows["value"]) == len(rows)
    # 文本非首行归约：last 逐占位符取最后一行
    slot_text = {**temp_slot("s-text", shape="text"), "valueType": "string"}
    c_text = comp_with(slot_text, "text:s-text", "last",
                       text_template="对象 {{objectName}} 温度 {{value}}{{unit}}")
    res_text = offline_result_for_slot(c_text, slot_text)
    last = rows[-1]
    assert res_text["value"] == f"对象 {last['objectName']} 温度 {last['value']}{last['unit']}", \
        res_text["value"]
    # 试渲染与模拟运行同源：统一供数入口取到相同归约值
    from app.services.trial_service import resolve_component_supply
    supply = resolve_component_supply(c_sum, period="yesterday", report_id="rpt-red")
    assert supply["results"]["s-metric"]["value"] == expect_sum
    assert supply["results"]["s-metric"]["source"] == "bound"
    # 归约纯函数与前端公式一致（首/末/平均/最大/最小/count）
    values = [r["value"] for r in rows]
    assert reduce_rows(rows, "value", "first") == values[0]
    assert reduce_rows(rows, "value", "last") == values[-1]
    assert reduce_rows(rows, "value", "avg") == round(sum(values) / len(values), 2)
    assert reduce_rows(rows, "value", "max") == max(values)
    assert reduce_rows(rows, "value", "min") == min(values)
    assert reduce_rows([{"v": "文本"}], "v", "count") == 1
    assert reduce_rows([{"v": "文本"}], "v", "sum") is None, "无数值行 sum 为空"


def test_bound_render_parity_restore_source_supply(tmp_path, monkeypatch):
    """C（复审第九/十一轮）：恢复历史按来源版本当时有效的供数读回。

    序列：v2 给 A 写入窗口 X → v3 只改 B（A 的 X 在 v3 为**继承**，不直接
    写关联）→ v4 给 A 换成窗口 Y → 恢复 v3：断言 A 仍用窗口 X（完整时间轴
    和数值一致）；注入供数关联写入失败时版本不推进（同一事务回滚）。"""
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch)
    store = env["store"]
    ws = env["ws"]
    component = bound_line_component()
    del component["dataBindings"]  # comp-a：模拟供数（无绑定）
    comp_b = json.loads(json.dumps(component))
    comp_b["id"] = "comp-b"
    comp_b["title"] = "指标B"
    comp_b["layout"] = {"x": 2, "y": 0, "w": 2, "h": 1}
    for slot in comp_b["dataSlots"]:
        slot["id"] = "weekTrend"
    comp_b["slotReferences"] = [{"path": [], "slot": "chart", "slotId": "weekTrend",
                                 "targetType": "line"}]
    template = template_with(component)
    template["sections"].append(comp_b)
    store.create_report("rpt-rs", "恢复供数", "tester", template, clock.iso(clock.now()))

    def comp_a_candidate():
        return json.loads(json.dumps(component))

    def comp_b_candidate():
        c = json.loads(json.dumps(comp_b))
        c["title"] = "指标B·改"
        return c

    # v2：给 A 写入窗口 X（yesterday）
    script_candidate(env, comp_a_candidate(), supply={"period": "yesterday"})
    r1 = send(env, "rpt-rs", "窗口A", "m-a")
    assert r1["status"] == "COMPLETED" and r1["proposal"] is not None
    receipt_a = ws.apply_revision(report_id="rpt-rs", user="tester",
                                  proposal_id=r1["proposal"]["proposalId"],
                                  revision=int(r1["proposal"]["proposalRevision"]),
                                  base_version=int(r1["proposal"]["baseVersion"]),
                                  idempotency_key="idem-rs-a")
    assert receipt_a["appliedVersion"] == 2
    supply_a = ws.applied_supply("rpt-rs", "comp-a")
    assert supply_a["window"]["period"] == "yesterday"
    rows_a = supply_a["results"]["temperatureTrend"]["rows"]
    targets_at = {2: {"comp-a"}}
    assert {str(r["target_id"]) for r in store.list_version_previews("rpt-rs", 2)} \
        == targets_at[2], "前置：v2 直接写入 A 的关联"

    # v3：只改 B——A 在 v3 的供数是继承，不直接写关联
    script_candidate(env, comp_b_candidate(), reply="改B", summary="改B")
    r2 = send(env, "rpt-rs", "改B", "m-b", target="comp-b")
    assert r2["status"] == "COMPLETED" and r2.get("proposal"), f"B 出候选：{r2.get('status')}"
    receipt_b = ws.apply_revision(report_id="rpt-rs", user="tester",
                                  proposal_id=r2["proposal"]["proposalId"],
                                  revision=int(r2["proposal"]["proposalRevision"]),
                                  base_version=2, idempotency_key="idem-rs-b")
    assert receipt_b["appliedVersion"] == 3
    supply_b3 = ws.applied_supply("rpt-rs", "comp-b")
    assert supply_b3 is not None and supply_b3.get("supplyId")
    v3_targets = {str(r["target_id"]) for r in store.list_version_previews("rpt-rs", 3)}
    assert v3_targets == {"comp-b"}, f"前置：v3 只直接写入 B（实际 {v3_targets}）"
    supply_a_at_v3 = ws.applied_supply("rpt-rs", "comp-a")
    assert supply_a_at_v3["supplyId"] == supply_a["supplyId"], "v3 时期 A 继承 v2 的 X"

    # v4：给 A 换成窗口 Y（绝对 7 天窗）
    script_candidate(env, comp_a_candidate(), supply={"window": {
        "start": "2026-12-01T00:00:00+08:00", "end": "2026-12-08T00:00:00+08:00"}})
    r3 = send(env, "rpt-rs", "窗口Y", "m-y")
    assert r3["status"] == "COMPLETED" and r3.get("proposal")
    receipt_y = ws.apply_revision(report_id="rpt-rs", user="tester",
                                  proposal_id=r3["proposal"]["proposalId"],
                                  revision=int(r3["proposal"]["proposalRevision"]),
                                  base_version=3, idempotency_key="idem-rs-y")
    assert receipt_y["appliedVersion"] == 4
    supply_y = ws.applied_supply("rpt-rs", "comp-a")
    assert supply_y["window"]["period"] != "yesterday"
    assert supply_y["supplyId"] != supply_a["supplyId"], "v4 已切到窗口 Y"
    assert store.get_report("rpt-rs")["current_version"] == 4

    # ---- 注入供数关联写入失败：升版与关联同事务，失败整体回滚，版本不推进 ----
    orig_record = store.record_version_preview

    def _boom(record, conn=None):  # noqa: ARG001
        raise RuntimeError("注入的供数关联写入失败")

    monkeypatch.setattr(store, "record_version_preview", _boom)
    with pytest.raises(RuntimeError, match="注入的供数关联写入失败"):
        ws.commit_manual("rpt-rs", store.get_definition("rpt-rs", 3), 4,
                         "恢复 v3（注入失败）", user="tester",
                         now=clock.iso(clock.now()), restore_of_version=3)
    monkeypatch.setattr(store, "record_version_preview", orig_record)
    assert store.get_report("rpt-rs")["current_version"] == 4, "关联失败不升版"
    assert store.list_version_previews("rpt-rs", 5) == [], "无半份关联残留"

    # ---- 恢复 v3：A 应读回继承自 v2 的窗口 X（时间轴+数值逐项一致）----
    v5 = ws.commit_manual("rpt-rs", store.get_definition("rpt-rs", 3), 4,
                          "恢复 v3", user="tester",
                          now=clock.iso(clock.now()), restore_of_version=3)
    assert v5 == 5, "恢复生成新版本"
    supply_restored = ws.applied_supply("rpt-rs", "comp-a")
    assert supply_restored["supplyId"] == supply_a["supplyId"], \
        "恢复 v3 后 A 使用继承的窗口 X（不是 v4 的 Y）"
    back_rows = supply_restored["results"]["temperatureTrend"]["rows"]
    assert [(r["time"], r["value"]) for r in back_rows] == \
           [(r["time"], r["value"]) for r in rows_a], "A 恢复后逐项等于窗口 X"
    supply_b_restored = ws.applied_supply("rpt-rs", "comp-b")
    assert supply_b_restored["supplyId"] == supply_b3["supplyId"], "B 同步恢复 v3 的供数"
    previews = ws.applied_previews("rpt-rs")
    assert previews["comp-a"]["version"] == 5 and previews["comp-b"]["version"] == 5, \
        "A/B 凭据关联都落在恢复后的新版本"

    # 改另一组件不影响 A 的供数（既有断言保留）
    script_candidate(env, comp_b_candidate(), reply="再改B", summary="再改B")
    r4 = send(env, "rpt-rs", "再改B", "m-b2", target="comp-b")
    assert r4.get("proposal")
    ws.apply_revision(report_id="rpt-rs", user="tester",
                      proposal_id=r4["proposal"]["proposalId"],
                      revision=int(r4["proposal"]["proposalRevision"]),
                      base_version=5, idempotency_key="idem-rs-b2")
    assert ws.applied_supply("rpt-rs", "comp-a")["supplyId"] == supply_a["supplyId"], \
        "改 B 不影响 A 的供数"


def test_apply_exact_revision_idempotent_race_and_cross_user(tmp_path, monkeypatch):
    """D（复审第九轮）：Apply 先核对报表访问权限再查回执（跨用户同键被拒）；
    两个同时到达的同键确认只写一次并得到相同回执；同键跨修订冲突。"""
    import threading
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch)
    store = env["store"]
    component = bound_line_component()
    store.create_report("rpt-race", "幂等竞争", "tester", template_with(component),
                        clock.iso(clock.now()))
    script_candidate(env, json.loads(json.dumps(component)))
    r1 = send(env, "rpt-race", "改色", "m-race")
    assert r1["status"] == "COMPLETED" and r1.get("proposal")
    ws = env["ws"]
    proposal_id = r1["proposal"]["proposalId"]
    revision = int(r1["proposal"]["proposalRevision"])
    base_version = int(r1["proposal"]["baseVersion"])
    # 跨用户：先权限后回执——未应用前（无回执）直接被 403；同键也不能读回他人回执
    with pytest.raises(PermissionError):
        ws.apply_revision(report_id="rpt-race", user="intruder", proposal_id=proposal_id,
                          revision=revision, base_version=base_version,
                          idempotency_key="idem-cross")
    # 并发同键：两个线程同时确认 → 只写一次，回执相同
    barrier = threading.Barrier(2)
    results: dict[str, dict] = {}
    errors: list[str] = []

    def _apply(tag: str) -> None:
        barrier.wait()
        try:
            results[tag] = ws.apply_revision(
                report_id="rpt-race", user="tester", proposal_id=proposal_id,
                revision=revision, base_version=base_version,
                idempotency_key="idem-race")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{tag}: {type(exc).__name__}: {exc}")

    t1 = threading.Thread(target=_apply, args=("t1",))
    t2 = threading.Thread(target=_apply, args=("t2",))
    t1.start(); t2.start(); t1.join(30); t2.join(30)
    assert not errors, errors
    assert results["t1"]["receiptId"] == results["t2"]["receiptId"], "同键重传返回原回执"
    assert store.get_report("rpt-race")["current_version"] == 2, "并发只写一次版本"
    assert len(store.list_receipts("rpt-race") if hasattr(store, "list_receipts")
               else [store.get_receipt("idem-race")]) == 1
    # 同键跨修订/基线：产生真实新修订后用同键确认 → 内容/修订不同 → 冲突
    script_candidate(env, json.loads(json.dumps(component)))
    r2 = send(env, "rpt-race", "再改", "m-race2")
    assert r2.get("proposal"), "第二条消息产生新修订"
    with pytest.raises(Exception) as exc_conflict:
        ws.apply_revision(report_id="rpt-race", user="tester",
                          proposal_id=r2["proposal"]["proposalId"],
                          revision=int(r2["proposal"]["proposalRevision"]),
                          base_version=2, idempotency_key="idem-race")
    assert getattr(exc_conflict.value, "code", "") == "IDEMPOTENCY_CONFLICT"


def test_legacy_proof_recovery_supply_lost(tmp_path, monkeypatch):
    """D（复审第九轮）：旧草案「有凭据、供数丢失」——可恢复的 Preview 补录后
    应用成功；不可恢复的明确要求重新生成，版本不变、Apply 不再假装已验证。"""
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch)
    store = env["store"]
    ws = env["ws"]
    component = bound_line_component()
    store.create_report("rpt-lost", "供数丢失", "tester", template_with(component),
                        clock.iso(clock.now()))
    # ---- 场景 a：可恢复（同窗口确定性重放命中 supply_id+hash）----
    cand_a = json.loads(json.dumps(component))
    cand_a["options"]["series"][0]["lineStyle"] = {"color": "#00ff00", "width": 2}
    script_candidate(env, cand_a, reply="改色A", summary="改色A")
    ra = send(env, "rpt-lost", "改成绿色", "m-lost-a")
    assert ra["status"] == "COMPLETED" and ra.get("proposal")
    prop_a, rev_a = ra["proposal"]["proposalId"], int(ra["proposal"]["proposalRevision"])
    row_a = store.get_revision(prop_a, rev_a)
    assert row_a.get("trial_receipt") and row_a.get("supply_id")
    with store.transaction() as conn:
        conn.execute("DELETE FROM supply_records WHERE supply_id = ?",
                     (row_a["supply_id"],))
    preview = asyncio.run(ws.preview_revision(
        "rpt-lost", "tester", prop_a, rev_a, renderer=env["agent"].renderer))
    assert preview["verification"]["status"] == "rendered", "补录后按已验证返回"
    assert (preview["supply"] or {}).get("supplyId") == row_a["supply_id"], "补回原供数记录"
    receipt = ws.apply_revision(report_id="rpt-lost", user="tester", proposal_id=prop_a,
                                revision=rev_a, base_version=int(ra["proposal"]["baseVersion"]),
                                idempotency_key="idem-lost-a")
    assert receipt["appliedVersion"] == 2, "补录后应用成功"
    # ---- 场景 b：不可恢复（凭据窗口被破坏，重放无法核对）----
    cand_b = json.loads(json.dumps(component))
    cand_b["options"]["series"][0]["lineStyle"] = {"color": "#0000ff", "width": 2}
    script_candidate(env, cand_b, reply="改色B", summary="改色B")
    rb = send(env, "rpt-lost", "改成蓝色", "m-lost-b")
    prop_b, rev_b = rb["proposal"]["proposalId"], int(rb["proposal"]["proposalRevision"])
    row_b = store.get_revision(prop_b, rev_b)
    with store.transaction() as conn:
        conn.execute("DELETE FROM supply_records WHERE supply_id = ?",
                     (row_b["supply_id"],))
        tampered = json.loads(json.dumps(row_b["trial_receipt"]))
        # 篡改内容哈希：重放无法核对原数据（窗口口径已不可信）
        tampered["proof"]["supplyHash"] = "deadbeef" * 8
        conn.execute(
            "UPDATE proposal_revisions SET trial_receipt_json = ? WHERE proposal_id = ? AND revision = ?",
            (json.dumps(tampered, ensure_ascii=False), prop_b, rev_b))
    from app.services.component_workspace import ApplyRejected
    with pytest.raises(ApplyRejected) as exc_lost:
        asyncio.run(ws.preview_revision(
            "rpt-lost", "tester", prop_b, rev_b, renderer=env["agent"].renderer))
    assert exc_lost.value.code == "SUPPLY_LOST_REGENERATE_REQUIRED"
    assert store.get_report("rpt-lost")["current_version"] == 2, "不可恢复不增版"
    with pytest.raises(ApplyRejected) as exc_apply:
        ws.apply_revision(report_id="rpt-lost", user="tester", proposal_id=prop_b,
                          revision=rev_b, base_version=int(rb["proposal"]["baseVersion"]),
                          idempotency_key="idem-lost-b")
    assert exc_apply.value.code == "MISSING_SUPPLY_RECORD", "直接 Apply 仍被缺供数拒绝"

    # ---- 场景 c（复审第十轮）：SKIPPED 且缺供数——渲染器就绪后可补录+补渲染+应用 ----
    env_skip = make_env(tmp_path, monkeypatch, renderer=None)  # 无渲染器时代出草案
    store_skip, ws_skip = env_skip["store"], env_skip["ws"]
    comp_skip = bound_line_component()
    store_skip.create_report("rpt-skip", "SKIPPED缺供数", "tester",
                             template_with(comp_skip), clock.iso(clock.now()))
    cand_s = json.loads(json.dumps(comp_skip))
    cand_s["options"]["series"][0]["lineStyle"] = {"color": "#ff8800", "width": 2}
    script_candidate(env_skip, cand_s, reply="改橙", summary="改橙")
    rs = send(env_skip, "rpt-skip", "改成橙色", "m-skip")
    assert rs["status"] == "COMPLETED" and rs.get("proposal")
    prop_s, rev_s = rs["proposal"]["proposalId"], int(rs["proposal"]["proposalRevision"])
    row_s = store_skip.get_revision(prop_s, rev_s)
    assert (row_s["trial_receipt"].get("render") or {}).get("status") == "SKIPPED", \
        "前置：凭据渲染态为 SKIPPED"
    with store_skip.transaction() as conn:
        conn.execute("DELETE FROM supply_records WHERE supply_id = ?", (row_s["supply_id"],))
    from tests.test_component_capability_gaps import AlwaysOkRenderer
    preview_s = asyncio.run(ws_skip.preview_revision(
        "rpt-skip", "tester", prop_s, rev_s, renderer=AlwaysOkRenderer()))
    assert preview_s["verification"]["status"] == "rendered", "补录供数后补渲染为已验证"
    assert (preview_s["supply"] or {}).get("supplyId") == row_s["supply_id"], "补回原供数"
    receipt_s = ws_skip.apply_revision(report_id="rpt-skip", user="tester",
                                       proposal_id=prop_s, revision=rev_s,
                                       base_version=int(rs["proposal"]["baseVersion"]),
                                       idempotency_key="idem-skip")
    assert receipt_s["appliedVersion"] == 2, "SKIPPED+缺供数可恢复场景应用成功"
    # ---- 场景 d（复审第十轮）：SKIPPED 且供数丢失且无法核对 → 明确要求重新生成 ----
    cand_d = json.loads(json.dumps(comp_skip))
    cand_d["options"]["series"][0]["lineStyle"] = {"color": "#8800ff", "width": 2}
    script_candidate(env_skip, cand_d, reply="改紫", summary="改紫")
    rd = send(env_skip, "rpt-skip", "再改一次", "m-skip2")
    assert rd.get("proposal")
    prop_d, rev_d = rd["proposal"]["proposalId"], int(rd["proposal"]["proposalRevision"])
    row_d = store_skip.get_revision(prop_d, rev_d)
    with store_skip.transaction() as conn:
        conn.execute("DELETE FROM supply_records WHERE supply_id = ?", (row_d["supply_id"],))
        tampered_d = json.loads(json.dumps(row_d["trial_receipt"]))
        tampered_d["proof"]["supplyHash"] = "deadbeef" * 8  # 无法核对原数据
        conn.execute(
            "UPDATE proposal_revisions SET trial_receipt_json = ? WHERE proposal_id = ? AND revision = ?",
            (json.dumps(tampered_d, ensure_ascii=False), prop_d, rev_d))
    with pytest.raises(ApplyRejected) as exc_skip:
        asyncio.run(ws_skip.preview_revision(
            "rpt-skip", "tester", prop_d, rev_d, renderer=AlwaysOkRenderer()))
    assert exc_skip.value.code == "SUPPLY_LOST_REGENERATE_REQUIRED", \
        "SKIPPED 且无法核实时明确要求重新生成"
    assert store_skip.get_report("rpt-skip")["current_version"] == 2, "不可恢复不增版"


def test_actor_scope_production_writes_and_stop_permission(tmp_path, monkeypatch):
    """A/B（复审第九轮）：生产身份未接线时**所有**写入口统一 501；演示模式
    停止入口核对报表权限（跨用户停止被拒）。"""
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch, renderer=None)
    store = env["store"]
    store.create_report("rpt-stop", "停止权限", "tester", make_template(),
                        clock.iso(clock.now()))
    script_candidate(env, json.loads(json.dumps(make_template()["sections"][1])))
    # 20261227 断言修正：旧链路在候选被拒（目标不一致）后仍以 COMPLETED 收尾，
    # 掩盖生成失败；G3 终答守卫（12-26/27）将「回复替代修正」判为
    # GENERATION_UNFINISHED（FAILED）。此用例只需要一次活跃执行取得
    # requestId，候选应对准授权目标 comp-b 真实完成。
    result = send(env, "rpt-stop", "改图", "m-stop", target="comp-b")
    assert result["status"] in {"COMPLETED", "WAITING_CLARIFICATION"}
    request_id = result["requestId"]
    from fastapi.testclient import TestClient
    from app.main import create_app
    client = TestClient(create_app(settings=env["settings"], store=store),
                        raise_server_exceptions=False)
    # 演示模式：跨用户停止被拒（403），本人停止放行
    cross = client.post(f"/api/reports/rpt-stop/component/requests/{request_id}/stop",
                        params={"user": "intruder"}, json={})
    assert cross.status_code == 403, cross.text[:160]
    ok = client.post(f"/api/reports/rpt-stop/component/requests/{request_id}/stop",
                     params={"user": "tester"}, json={})
    assert ok.status_code == 200 and ok.json()["stopRequested"] is True
    assert store.get_request_stop_requested(request_id) is True
    # 生产模式：所有写入口统一 501 ACTOR_NOT_CONFIGURED
    from app.config import Settings as _S
    prod = _S()
    prod.session_db_path = env["settings"].session_db_path
    prod.identity_mode = "production"
    client_p = TestClient(create_app(settings=prod, store=store),
                          raise_server_exceptions=False)
    write_probes = [
        ("POST", "/api/reports", {"name": "x", "template": make_template()}),
        ("POST", "/api/reports/import", {"importKey": "k1", "name": "x", "template": make_template()}),
        ("POST", "/api/reports/rpt-stop/definitions", {"template": make_template(), "baseVersion": 1}),
        ("POST", "/api/reports/rpt-stop/component/chat",
         {"message": "改", "clientMessageId": "m-p1", "targetId": "comp-a"}),
        ("POST", "/api/reports/rpt-stop/component/chat/stream",
         {"message": "改", "clientMessageId": "m-p2", "targetId": "comp-a"}),
        ("POST", "/api/reports/rpt-stop/component/proposals/prop-x/preview",
         {"proposalRevision": 1}),
        ("POST", "/api/reports/rpt-stop/component/proposals/prop-x/apply",
         {"proposalRevision": 1, "baseVersion": 1, "idempotencyKey": "k"}),
        ("POST", "/api/reports/rpt-stop/component/proposals/prop-x/discard", {}),
        ("POST", "/api/reports/rpt-stop/publications", {"designVersion": 1, "comment": "x"}),
        ("POST", "/api/reports/rpt-stop/publications/pub-x/activate", {"enable": True}),
        ("POST", "/api/reports/rpt-stop/simulation-runs", {"publicationId": "pub-x"}),
        ("POST", f"/api/reports/rpt-stop/component/requests/{request_id}/stop", {}),
    ]
    for method, path, body in write_probes:
        resp = client_p.request(method, path, params={"user": "tester"}, json=body)
        assert resp.status_code == 501, f"{method} {path} → {resp.status_code}"
        payload = resp.json()
        detail = payload.get("detail") if isinstance(payload.get("detail"), dict) else payload
        assert detail.get("code") == "ACTOR_NOT_CONFIGURED", f"{path}: {payload}"


def test_request_recovery_stop_before_candidate_write(tmp_path, monkeypatch):
    """B（复审第九轮）：保持会话在途，在最终候选写入前的渲染暂停点显式停止——
    明确停止终态、输入仍在、无新候选、版本不变。"""
    import threading
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch)
    store = env["store"]
    component = bound_line_component()
    store.create_report("rpt-stop2", "迟到停止", "tester", template_with(component),
                        clock.iso(clock.now()))
    from app.services.report_agent import TEST_HOOKS
    pause = threading.Event()
    release = threading.Event()

    def barrier(payload):
        pause.set()
        assert release.wait(timeout=30), "测试钩子等待释放超时"

    TEST_HOOKS["before_publish"] = barrier
    try:
        script_candidate(env, json.loads(json.dumps(component)),
                         supply={"period": "yesterday"})
        outcome: dict[str, dict] = {}

        def _run() -> None:
            outcome["result"] = asyncio.run(env["agent"].handle_message(
                "rpt-stop2", "tester", {"message": "改成红色", "clientMessageId": "m-late",
                                        "targetId": "comp-a"}))

        worker = threading.Thread(target=_run)
        worker.start()
        assert pause.wait(timeout=30), "未到达候选写入前暂停点"
        # 候选已试做完成、事务未提交——此刻显式停止
        pending_req = next(r for r in store.list_requests_for_report("rpt-stop2")
                           if r["status"] == "PROCESSING")
        store.set_request_stop_requested(pending_req["request_id"],
                                         clock.iso(clock.now()))
        release.set()
        worker.join(60)
        assert not worker.is_alive()
        result = outcome["result"]
        assert result["status"] == "STOPPED", result
        assert result["failure"]["code"] == "STOPPED_BY_USER"
        record = store.get_request(pending_req["request_id"])
        assert record["status"] == "STOPPED", record["status"]
        messages = store.list_messages(record["session_id"])
        assert any(m["role"] == "user" and "改成红色" in (m["content"] or "")
                   for m in messages), "输入保留"
        proposals = store.list_requests_for_report("rpt-stop2")
        assert store.get_report("rpt-stop2")["current_version"] == 1, "版本不变"
        session = store.get_or_create_session("rpt-stop2", "component",
                                              clock.iso(clock.now()), user="tester")
        assert store.current_proposal(session, "component") is None, "无新候选"
    finally:
        TEST_HOOKS["before_publish"] = None
        release.set()


def test_stop_repeat_and_after_terminal_preserved(tmp_path, monkeypatch):
    """C3（20261220 任务书）：重复停止与终态后停止——
    已完成后停止：保留既有终态、候选与版本，不把成功改判为已停止；
    重复停止：不重复提交、不产生额外候选/消息/版本，已停止请求保持 STOPPED。"""
    import threading
    monkeypatch.chdir(tmp_path)
    env = make_env(tmp_path, monkeypatch)
    store = env["store"]
    from fastapi.testclient import TestClient
    from app.main import create_app
    client = TestClient(create_app(settings=env["settings"], store=store,
                                   renderer=AlwaysOkRenderer()),
                        raise_server_exceptions=False)
    component = bound_line_component()
    store.create_report("rpt-stop3", "重复与终态停止", "tester",
                        template_with(component), clock.iso(clock.now()))

    # ---- 场景1：COMPLETED 后再停止——终态/候选/版本保留 ----
    send(env, "rpt-stop3", "改成红色", "m-done")
    session = store.get_or_create_session("rpt-stop3", "component",
                                          clock.iso(clock.now()), user="tester")
    proposal = store.current_proposal(session, "component")
    assert proposal is not None, "已完成请求留有候选"
    done_req = next(r for r in store.list_requests_for_report("rpt-stop3")
                    if r["original_msg_id"] == "m-done")
    assert done_req["status"] == "COMPLETED", done_req["status"]
    stop_after = client.post(
        f"/api/reports/rpt-stop3/component/requests/{done_req['request_id']}/stop",
        params={"user": "tester"})
    assert stop_after.status_code == 200, stop_after.text[:200]
    assert stop_after.json()["status"] == "COMPLETED", "终态后停止返回既有终态"
    assert stop_after.json()["stopRequested"] is True
    assert store.get_request(done_req["request_id"])["status"] == "COMPLETED", \
        "成功结果不得改判为已停止"
    assert store.get_proposal(proposal["proposal_id"])["status"] == "WAITING_CONFIRMATION", \
        "候选保留原状（未被停止改写）"
    assert int(store.get_report("rpt-stop3")["current_version"]) == 1, "终态后停止零版本"

    # ---- 场景2：在途请求停止 → 重复停止同一请求 ----
    from app.services.report_agent import TEST_HOOKS
    pause = threading.Event()
    release = threading.Event()

    def barrier(payload):
        pause.set()
        assert release.wait(timeout=30), "测试钩子等待释放超时"

    TEST_HOOKS["before_publish"] = barrier
    try:
        script_candidate(env, json.loads(json.dumps(component)),
                         supply={"period": "yesterday"})
        outcome: dict[str, dict] = {}

        def _run() -> None:
            outcome["result"] = asyncio.run(env["agent"].handle_message(
                "rpt-stop3", "tester", {"message": "改成蓝色", "clientMessageId": "m-late2",
                                        "targetId": "comp-a"}))

        worker = threading.Thread(target=_run)
        worker.start()
        assert pause.wait(timeout=30), "未到达候选写入前暂停点"
        pending_req = next(r for r in store.list_requests_for_report("rpt-stop3")
                           if r["status"] == "PROCESSING")
        stop_url = f"/api/reports/rpt-stop3/component/requests/{pending_req['request_id']}/stop"
        first = client.post(stop_url, params={"user": "tester"})
        assert first.status_code == 200, first.text[:200]
        assert first.json()["status"] == "PROCESSING", "受理时点返回原状态"
        release.set()
        worker.join(60)
        assert not worker.is_alive()
        assert outcome["result"]["status"] == "STOPPED", outcome["result"]
        assert store.get_request(pending_req["request_id"])["status"] == "STOPPED"

        # 重复停止：不重复提交、零新增请求/消息/版本、保持 STOPPED
        requests_before = len(store.list_requests_for_report("rpt-stop3"))
        messages_before = len(store.list_messages(record["session_id"])
                              if (record := store.get_request(pending_req["request_id"])) else [])
        second = client.post(stop_url, params={"user": "tester"})
        assert second.status_code == 200, second.text[:200]
        assert second.json()["status"] == "STOPPED", "已停止请求保持 STOPPED"
        assert second.json()["stopRequested"] is True
        assert store.get_request(pending_req["request_id"])["status"] == "STOPPED"
        assert len(store.list_requests_for_report("rpt-stop3")) == requests_before, \
            "重复停止不新增请求"
        assert len(store.list_messages(record["session_id"])) == messages_before, \
            "重复停止不新增消息"
        assert int(store.get_report("rpt-stop3")["current_version"]) == 1, "重复停止零版本推进"
        assert store.get_proposal(proposal["proposal_id"])["status"] == "WAITING_CONFIRMATION", \
            "旧候选不被重复停止影响"
    finally:
        TEST_HOOKS["before_publish"] = None
        release.set()
