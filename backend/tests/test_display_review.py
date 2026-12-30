"""G0/G1/G4：展示需求验收与复核（20261224 任务书 §四/§五/§八）。

G0 红灯：render.status=ok 不能证明满足要求——旧接口喂入可解析但显示错误的
候选，断言它不能成为可应用草案，并记录第一次偏差（原始定义/填数目标/
浏览器值/候选状态）。
G1：要求清单与保护项、双入口同一服务器判定、结构化错误返回、静态错误零渲染。
A1：简单单属性编辑沿用短路径（不增加强制模型调用）。

数字与业务词（95/74/正常/设备…）仅为本测试夹具的样例；生产代码不含任何
业务特判（02A §1：不得把业务名写进生产判断）。
"""
from __future__ import annotations

import asyncio
import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.config import get_settings
from app.fake_model import FakeModelClient
from app.services import clock
from app.services.report_agent import build_agent
from app.storage.sqlite_store import Store

FIXED_NOW = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))


def free_port() -> int:
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def make_settings(tmp_path: Path, port: int, **overrides):
    from app.config import Settings
    import shutil as _shutil
    settings = Settings()
    settings.render_base_url = f"http://127.0.0.1:{port}/"
    # 绝对 node 路径：测试进程 PATH 不含 nvm node 时 worker 仍可启动
    settings.node_binary = _shutil.which("node") or "node"
    settings.render_artifact_dir = Path(tmp_path) / "render"
    settings.render_timeout_seconds = 25
    settings.render_max_concurrency = 2
    for key, value in overrides.items():
        setattr(settings, key, value)
    return settings


@pytest.fixture()
def display_render_service(tmp_path):
    """进程内隔离 FastAPI 服务（静态前端 + API），与 test_trial_renderer 同模式。"""
    import threading
    import time
    import uvicorn
    from app.config import Settings
    from app.main import create_app
    port = free_port()
    service_settings = Settings()
    service_settings.session_db_path = tmp_path / "render-service.db"
    service_settings.log_dir = tmp_path / "logs-rs"
    service_settings.env_file_used = None
    service_settings.render_artifact_dir = tmp_path / "render-service"
    service_settings.render_base_url = f"http://127.0.0.1:{port}/"
    store = Store(service_settings.session_db_path)
    app = create_app(settings=service_settings, store=store)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    import urllib.request
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/info", timeout=2):
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    else:
        pytest.fail("隔离渲染服务未能启动")
    yield {"port": port, "base_url": f"http://127.0.0.1:{port}/", "server": server}
    server.should_exit = True
    thread.join(timeout=10)
    store.close()

# G0 固定用户输入（任务书 §二）。业务词与数字只属于夹具。
USER_TEXT = (
    "在当前卡内，左侧 65% 放两层同心圆环，右侧 35% 上方写设备总数，"
    "下方紧接无表头的两列表格，间距 6px。正常 74 #CCFF75、故障 13 #FF595E、"
    "危险 3 #FFD58A、未知 5 #D5E5F2、禁止 0 #000000。按给出的顺序，两个环从"
    "同一角度同向绘制，隐藏数量为零的扇区和标签。圆心和右侧都显示明细合计。"
    "表格保留全部分类，首列宽 24px，居中放 6×6px 对应色块，第二列放名称和数量。"
    "悬停显示类别、数量、占比，移开隐藏。")

EXAMPLE_ROWS = [
    {"key": "normal", "label": "正常", "amount": 74, "color": "#CCFF75"},
    {"key": "fault", "label": "故障", "amount": 13, "color": "#FF595E"},
    {"key": "danger", "label": "危险", "amount": 3, "color": "#FFD58A"},
    {"key": "unknown", "label": "未知", "amount": 5, "color": "#D5E5F2"},
    {"key": "forbidden", "label": "禁止", "amount": 0, "color": "#000000"},
]


def baseline_component() -> dict:
    """目标 A：custom 容器（两个圆环子图 + 右侧文本 + 表格），尚无数据槽位。"""
    return {
        "id": "comp-a", "title": "状态概览", "type": "custom",
        "layout": {"x": 0, "y": 0, "w": 3, "h": 2},
        "custom": {"grid": {"columns": 2, "rows": 2, "gap": 8}, "padding": 8,
                   "overflow": "clip",
                   "items": [
                       {"id": "item-rings", "title": "状态构成", "type": "pie",
                        "layout": {"x": 0, "y": 0, "w": 1, "h": 2},
                        "options": {"series": [
                            {"type": "pie", "name": "外环", "radius": ["55%", "80%"], "data": []},
                            {"type": "pie", "name": "内环", "radius": ["35%", "50%"], "data": []}]}},
                       {"id": "item-total", "title": "总数说明", "type": "text",
                        "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
                        "text": {"gap": 6, "overflow": "clip", "style": {},
                                 "blocks": [{"id": "tb-total", "format": "plain",
                                             "content": "{{slots.statusTotal}}", "style": {}}]}},
                       {"id": "item-table", "title": "明细表", "type": "table",
                        "layout": {"x": 1, "y": 1, "w": 1, "h": 1},
                        "table": {"columns": [{"id": "c-k", "key": "key", "title": ""},
                                              {"id": "c-v", "key": "value", "title": ""}],
                                  "rows": []}}]},
    }


def control_component() -> dict:
    """对照组件 B：无关折线（独立槽位）。"""
    return {
        "id": "comp-b", "title": "对照B", "type": "line",
        "layout": {"x": 3, "y": 0, "w": 1, "h": 1},
        "options": {"series": [{"type": "line", "data": [1, 2, 3]}]},
    }


def report_template() -> dict:
    return {"title": "展示验收", "accent": "#4272ff",
            "grid": {"preset": "4x3", "columns": 4, "rows": 3},
            "sections": [baseline_component(), control_component()]}


def bad_candidate() -> dict:
    """可正常解析且 render.status=ok、但显示错误的候选（历史故障形态）。

    - 标题占位符未替换；右侧文本是静态常数（91）；外环换成默认分类；
      内环为空；表格被填成时间序列（填数器扩列 + 前 20 行）。
    - 用户明确给出的五类样例（合计 95）全部没有出现。
    """
    comp = json.loads(json.dumps(baseline_component(), ensure_ascii=False))
    comp["dataSlots"] = [
        {"id": "statusGroups", "label": "状态分组", "description": "", "shape": "pie",
         "valueType": "rows", "required": True, "format": "text", "precision": 1,
         "unit": "", "persisted": True},
        {"id": "statusTotal", "label": "状态总数", "description": "", "shape": "metric",
         "valueType": "number", "required": True, "format": "integer", "precision": 0,
         "unit": "台", "persisted": True}]
    comp["slotReferences"] = [
        {"path": ["item-rings"], "slot": "chart", "slotId": "statusGroups",
         "targetType": "pie"},
        {"path": ["item-table"], "slot": "table", "slotId": "statusGroups",
         "targetType": "table"},
        {"path": ["item-total"], "slot": "text:tb-total", "slotId": "statusTotal",
         "targetType": "text"}]
    rings = next(it for it in comp["custom"]["items"] if it["id"] == "item-rings")
    rings["options"] = {"series": [
        {"type": "pie", "name": "外环", "radius": ["55%", "80%"],
         "data": [{"name": "甲", "value": 40}, {"name": "乙", "value": 25},
                  {"name": "丙", "value": 15}, {"name": "丁", "value": 11}]},
        {"type": "pie", "name": "内环", "radius": ["35%", "50%"], "data": []}]}
    table = next(it for it in comp["custom"]["items"] if it["id"] == "item-table")
    table["table"] = {"columns": [{"id": "c-t", "key": "time", "title": "时间"},
                                  {"id": "c-v", "key": "value", "title": "数值"}], "rows": []}
    return comp


def good_requirements() -> list[dict]:
    """模型从原话提取的要求清单（夹具：G1 后双入口提交此形状）。"""
    return [
        {"id": "req-total", "source": {"quote": "圆心和右侧都显示明细合计"},
         "target": {"path": "$"}, "expect": {"type": "derived", "value": 95},
         "evidence": "render", "mandatory": True},
        {"id": "req-cats", "source": {"quote": "正常 74 #CCFF75、故障 13 #FF595E"},
         "target": {"path": "custom.items.item-rings"},
         "expect": {"type": "category", "rows": EXAMPLE_ROWS},
         "evidence": "render", "mandatory": True},
    ]


def make_env(tmp_path, monkeypatch, renderer, settings, *, template=None):
    settings.session_db_path = tmp_path / "db"  # 每测试独立库（不落共享环境库）
    # 环境先于 Settings 读取：agent_impl 在 build_agent 构造客户端时读取
    settings.agent_impl = "fake"
    settings.test_support = True
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "db"))
    monkeypatch.setenv("REPORT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.delenv("REPORT_LLM_API_KEY", raising=False)
    monkeypatch.setattr(get_settings, "__wrapped__", None, raising=False)
    settings.render_artifact_dir = tmp_path / "render"
    clock.set_fixed(FIXED_NOW)
    store = Store(settings.session_db_path)
    ws, guard, agent = build_agent(store, settings=settings, renderer=renderer)
    fake = FakeModelClient()
    agent.swap_model_client(fake)
    store.create_report("rpt-display", "展示验收", "tester", template or report_template(),
                        clock.iso(clock.now()))
    return {"store": store, "ws": ws, "agent": agent, "fake": fake, "settings": settings}


def _send(env, msg, target="comp-a", mid="m"):
    return asyncio.run(env["agent"].handle_message("rpt-display", "tester", {
        "message": msg, "clientMessageId": mid, "targetId": target}))


def _evidence_dir(node_name: str) -> Path:
    import os
    root = os.environ.get("DISPLAY_TEST_EVIDENCE") or "/tmp/display-evidence"
    out = Path(root) / node_name
    out.mkdir(parents=True, exist_ok=True)
    return out


# ===========================================================================
# G0 红灯：render ok ≠ 满足要求
# ===========================================================================

def test_render_ok_does_not_prove_requirements(tmp_path, monkeypatch, request):
    """旧接口（无要求清单）喂入显示错误但可渲染的候选。

    期望（G1 后）：候选被拒绝，不能成为可应用草案；第一次偏差（原始定义/
    填数目标/浏览器值/候选状态）留证据。
    """
    # 环境先于 Settings 构造：AGENT_IMPL=fake 必须在读环境前生效。
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "db"))
    monkeypatch.setenv("REPORT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.delenv("REPORT_LLM_API_KEY", raising=False)
    monkeypatch.setattr(get_settings, "__wrapped__", None, raising=False)
    render_service = request.getfixturevalue("display_render_service")
    settings = make_settings(tmp_path, render_service["port"], round_model_budget=2)
    settings.session_db_path = tmp_path / "db"
    from app.services.preview_renderer import PreviewRenderer
    env = make_env(tmp_path, monkeypatch, PreviewRenderer(settings), settings)
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "candidate", "reply": "已生成预览，等待确认应用。",
        "summary": "两层圆环与明细",
        "componentAfter": bad_candidate()}, ensure_ascii=False)})
    env["fake"].scripted_turns.append({"content": "{"})
    result = _send(env, USER_TEXT, mid="g0-1")
    assert len(env["fake"].received_turns) == 2
    obs = _entry_observation(env["fake"].received_turns[1], "direct", rejection="PLAN_REQUIRED")
    assert (obs["code"], obs["issues"][0]["path"]) == ("PLAN_REQUIRED", "$")

    # ---- 第一次偏差证据（无论新旧行为都必须落盘）----
    evidence_dir = _evidence_dir("g0-render-ok")
    store = env["store"]
    # handle_message 返回键含 proposal（无 sessionId）——草案状态直接取结果。
    proposal = result.get("proposal")
    state = env["ws"].read_current("rpt-display", "tester")
    baseline_a = next(s for s in state["template"]["sections"] if s["id"] == "comp-a")
    from app.services import simulated_data
    candidate = bad_candidate()
    built = simulated_data.build_supply(candidate, period="yesterday")
    filled = simulated_data.apply_supply_to_component(candidate, built["results"])
    payload = json.loads(json.dumps(report_template(), ensure_ascii=False))
    for i, sec in enumerate(payload["sections"]):
        if sec["id"] == "comp-a":
            payload["sections"][i] = filled
    from app.services.preview_renderer import PreviewRenderer as PR
    from app.services.trial_service import RENDERER_VERSION
    render_input = {"payload": payload, "targetId": "comp-a",
                    "rendererVersion": RENDERER_VERSION,
                    "viewport": {"width": 480, "height": 270}, "supplyDigest": {}}
    renderer = PR(make_settings(tmp_path / "g0-render", render_service["port"]))
    render = asyncio.run(renderer.render(
        render_input, expected_input_hash=__import__("app.services.trial_service",
                                                     fromlist=["canonical_sha256"]).canonical_sha256(render_input)))
    # 浏览器值：实际系列数据（默认分类/空内环）与文本
    browser_facts = []
    for chart in render.get("charts") or []:
        browser_facts.append({
            "series": [{"name": s.get("name"),
                        "data": s.get("data")}
                       for s in (chart.get("option") or {}).get("series") or []]})
    deviation = {
        "originalDefinition": baseline_a,
        "fillTargets": {"statusTotal": (built["results"].get("statusTotal") or {}).get("value"),
                        "tableRows": len(((filled["custom"]["items"][2].get("table") or {}).get("rows") or [])),
                        "tableColumns": [c.get("key") for c in (filled["custom"]["items"][2].get("table") or {}).get("columns") or []]},
        "browserValues": browser_facts,
        "candidateState": {"proposalExists": proposal is not None,
                           "proposalStatus": (proposal or {}).get("status"),
                           "roundStatus": result.get("status"),
                           "failureCode": ((result.get("failure") or {}) or {}).get("code")},
    }
    (evidence_dir / "first-deviation.json").write_text(
        json.dumps(deviation, ensure_ascii=False, indent=1, default=str), "utf-8")

    # ---- 期望（02A：只有本次经过核验的内容可以交付确认）----
    # 坏候选不能成为可应用草案；今天旧行为接受它 → 本断言失败（G0 红灯）。
    assert render["status"] == "ok", render
    chart, = browser_facts
    outer, inner = chart["series"]
    assert len(outer["data"]) == 4
    assert [row["name"] for row in outer["data"]] != [row["label"] for row in EXAMPLE_ROWS[:4]]
    assert inner["data"] == []
    assert (result["status"], result["failure"]["code"], proposal) == ("FAILED", "PLAN_REQUIRED", None)
    assert store.conn.execute("SELECT count(*) FROM proposal_revisions").fetchone()[0] == 0


# ===========================================================================
# G1.2：两条入口同一服务器判定；合法短请求通过
# ===========================================================================

def _entry_turn(payload, entry):
    if entry == "direct":
        return {"content": json.dumps(payload, ensure_ascii=False)}
    assert entry == "tool"
    return {"tool_calls": [{"id": "trial-entry", "name": "trial_component_change",
                            "arguments": {k: payload[k] for k in
                                          ("componentAfter", "supply", "requirements")
                                          if k in payload}}]}


def _review_requests(messages):
    return [json.loads(m["content"]) for m in messages if m["role"] == "user"
            and m["content"].startswith('{"role": "review-request"')]


def _entry_observation(messages, entry, *, rejection=None):
    tool_results = [m for m in messages if m["role"] == "tool"]
    if entry == "tool":
        assert [m["tool_call_id"] for m in tool_results] == ["trial-entry"]
        return json.loads(tool_results[0]["content"])
    assert tool_results == [], "direct candidate must not take the tool entry"
    if rejection:
        prefix = f"试做未通过（{rejection}）："
        feedback = [m["content"] for m in messages if m["role"] == "user"
                    and m["content"].startswith(prefix)]
        assert len(feedback) == 1, feedback
        return json.loads(feedback[0].split("\n", 1)[1])


@pytest.mark.parametrize("entry", ["tool", "direct"])
@pytest.mark.parametrize("with_requirements", [False, True])
def test_both_entries_protect_requirements(tmp_path, monkeypatch, entry, with_requirements):
    """真实双入口；无清单和带清单分别命中准确的静态裁决，均不启动渲染。"""
    class CountingRenderer(_SkippedRenderer):
        calls = 0

        async def render(self, *args, **kwargs):
            self.calls += 1
            return await super().render(*args, **kwargs)

    renderer = CountingRenderer()
    settings = make_settings(tmp_path, 18999, round_model_budget=2)
    env = make_env(tmp_path, monkeypatch, renderer, settings)
    before = env["ws"].read_current("rpt-display", "tester")
    payload = {"kind": "candidate", "reply": "初版", "componentAfter": bad_candidate()}
    if with_requirements:
        payload["requirements"] = good_requirements()
    expected = "SAMPLE_SOURCE_REQUIRED" if with_requirements else "PLAN_REQUIRED"
    fake = env["fake"]
    fake.scripted_turns.extend([_entry_turn(payload, entry), {"content": "{"}])
    result = _send(env, USER_TEXT)
    assert len(fake.received_turns) == 2
    messages = fake.received_turns[1]
    observation = _entry_observation(messages, entry, rejection=expected)
    assert observation["code"] == expected
    assert observation["ok"] is False
    issues = observation["issues"]
    assert len(issues) == 1, issues
    assert (issues[0]["stage"], issues[0]["path"], issues[0]["details"]["code"]) == (
        "plan", "$", expected)
    assert _review_requests(messages) == []
    assert renderer.calls == 0
    assert result["status"] == "FAILED"
    assert result["failure"]["code"] == expected
    assert result.get("proposal") is None
    assert env["store"].conn.execute("SELECT count(*) FROM proposal_revisions").fetchone()[0] == 0
    assert env["ws"].read_current("rpt-display", "tester")["template"] == before["template"]
    assert env["ws"].read_current("rpt-display", "tester")["version"] == before["version"] == 1


class _ReviewSubstClient(FakeModelClient):
    """把脚本里的 PLACEHOLDER 占位 reviewId 替换为服务端实际签发的值。"""

    async def call_turn(self, messages, **kw):
        turn = await super().call_turn(messages, **kw)
        review_ids = []
        for m in messages:
            content = str(m.get("content") or "")
            if m.get("role") == "user" and content.startswith('{"role": "review-request"'):
                review_ids.append(json.loads(content)["reviewId"])
        if review_ids:
            self.first_review_id = getattr(self, "first_review_id", review_ids[0])
            if turn.content:
                turn.content = turn.content.replace("PLACEHOLDER", review_ids[-1])
        if turn.content and hasattr(self, "first_review_id"):
            turn.content = turn.content.replace("FIRST-REVIEW-ID", self.first_review_id)
        return turn


class _SkippedRenderer:
    """渲染桩：返回 SKIPPED（硬证据缺失按不可应用规则处理；G4 聚焦复核链）。"""

    async def render(self, render_input, *, expected_input_hash=""):
        return {"status": "SKIPPED", "reason": "RENDERER_NOT_CONFIGURED",
                "rendererVersion": "trial-render-v1",
                "viewport": render_input.get("viewport") or {}}


def make_g4_env(tmp_path, monkeypatch, settings):
    """G4 环境：带 reviewId 动态替换的假模型客户端。"""
    template = report_template()
    # G4 从已绑定的双环出发；G0 的无绑定基线继续单独覆盖静态系列保护。
    template["sections"][0] = {**_ring_candidate(), "title": "修改前状态概览"}
    env = make_env(tmp_path, monkeypatch, renderer=_SkippedRenderer(), settings=settings,
                   template=template)
    subst = _ReviewSubstClient()
    subst.scripted_turns = env["fake"].scripted_turns
    subst.received_turns = env["fake"].received_turns
    subst.received_inputs = env["fake"].received_inputs
    env["agent"].swap_model_client(subst)
    env["fake"] = subst
    return env


# ===========================================================================
# G4：同一轮 ReAct 内复核与修正（20261224 任务书 §八）
# ===========================================================================

def _ring_candidate() -> dict:
    """复杂候选：custom 容器 + 计划 + 样例（复核路径夹具）。"""
    comp = json.loads(json.dumps(baseline_component(), ensure_ascii=False))
    comp["dataSlots"] = [
        {"id": "detail", "label": "明细", "description": "", "shape": "pie",
         "valueType": "rows", "required": True, "format": "text", "precision": 1,
         "unit": "", "persisted": True},
        {"id": "detailVisible", "label": "非零明细", "description": "", "shape": "pie",
         "valueType": "rows", "required": True, "format": "text", "precision": 1,
         "unit": "", "persisted": True},
        {"id": "total", "label": "合计", "description": "", "shape": "metric",
         "valueType": "number", "required": True, "format": "integer", "precision": 0,
         "unit": "", "persisted": True}]
    total_item = next(it for it in comp["custom"]["items"] if it["id"] == "item-total")
    total_item["text"]["blocks"][0]["content"] = "合计 {{slots.total}} 台"
    table_item = next(it for it in comp["custom"]["items"] if it["id"] == "item-table")
    table_item["table"]["columns"][0].update(key="label", title="状态")
    table_item["table"]["columns"][1].update(key="amount", title="数量")
    comp["slotReferences"] = [
        {"path": ["item-rings"], "slot": "chart", "slotId": "detailVisible",
         "targetType": "pie", "nameField": "label", "valueField": "amount",
         "series": [{"seriesId": "外环"}, {"seriesId": "内环"}]},
        {"path": ["item-table"], "slot": "table", "slotId": "detail", "targetType": "table"},
        {"path": ["item-total"], "slot": "text:tb-total", "slotId": "total",
         "targetType": "text"}]
    plan = {"version": 1,
            "datasets": [{"id": "groups", "source": "userExample", "rowKey": "key",
                          "fields": {"key": "string", "label": "string",
                                     "amount": "integer", "color": "string"}}],
            "outputs": [
                {"slotId": "detail", "from": "groups", "op": "project",
                 "fields": ["key", "label", "amount", "color"]},
                {"slotId": "detailVisible", "from": "groups", "op": "filter",
                 "where": {"field": "amount", "op": "notZero"}},
                {"slotId": "total", "from": "groups", "op": "sum", "field": "amount",
                 "scope": "all"}]}
    comp["displayDataPlan"] = plan
    return comp


RING_ROWS = [
    {"key": "normal", "label": "正常", "amount": 74, "color": "#CCFF75"},
    {"key": "fault", "label": "故障", "amount": 13, "color": "#FF595E"},
    {"key": "danger", "label": "危险", "amount": 3, "color": "#FFD58A"},
    {"key": "unknown", "label": "未知", "amount": 5, "color": "#D5E5F2"},
    {"key": "forbidden", "label": "禁止", "amount": 0, "color": "#000000"}]
RING_TEXT = ("左侧两层圆环右侧明细，正常 74 #CCFF75、故障 13 #FF595E、"
             "危险 3 #FFD58A、未知 5 #D5E5F2、禁止 0 #000000，两环同向，"
             "圆心和右侧显示明细合计。隐藏数量为零的扇区和标签。")
RING_REQS = [
    {"id": "req-total", "source": {"quote": "圆心和右侧显示明细合计"},
     "target": {"path": "$"}, "expect": {"type": "derived", "value": 95},
     "evidence": "none"}]


def _candidate_output(comp: dict) -> str:
    return json.dumps({
        "kind": "candidate", "reply": "已生成预览，等待确认应用。",
        "summary": "双环与明细", "componentAfter": comp,
        "supply": {"examples": {"groups": RING_ROWS},
                   "exampleRefs": {"groups": {"messageId": "current",
                                              "quote": "正常 74 #CCFF75、故障 13 #FF595E、"
                                                       "危险 3 #FFD58A、未知 5 #D5E5F2、"
                                                       "禁止 0 #000000"}}},
        "requirements": RING_REQS}, ensure_ascii=False)


def test_react_repairs_both_entries(tmp_path, monkeypatch):
    """双入口：首候选错 → 收到路径和实测差异 → 修好 → 复核 → 一份待确认草案。"""
    for entry in ("direct", "tool"):
        budget_settings = make_settings(tmp_path / entry, 18999)
        budget_settings.round_model_budget = 6
        env = make_g4_env(tmp_path / entry, monkeypatch, budget_settings)
        if entry == "direct":
            bad = _ring_candidate()
            # 首候选：引用指向不存在的展示位置（确定性契约错误，带 path）
            bad["slotReferences"][2]["slot"] = "metric:tb-total"
            env["fake"].scripted_turns.append({"content": json.dumps({
                "kind": "candidate", "reply": "x", "summary": "初版",
                "componentAfter": bad,
                "supply": {"examples": {"groups": RING_ROWS},
                           "exampleRefs": {"groups": {"messageId": "current",
                                                      "quote": "正常 74 #CCFF75"}}},
                "requirements": RING_REQS}, ensure_ascii=False)})
            env["fake"].scripted_turns.append({"content": _candidate_output(_ring_candidate())})
            env["fake"].scripted_turns.append({"content": json.dumps({
                "kind": "review", "reviewId": "PLACEHOLDER",
                "findings": [{"requirementId": "req-total", "met": True,
                              "evidence": "实测摘要 total=95"}],
                "omissions": []})})
        else:
            tool_args = {"componentAfter": _ring_candidate(),
                         "supply": {"examples": {"groups": RING_ROWS},
                                    "exampleRefs": {"groups": {
                                        "messageId": "current",
                                        "quote": "正常 74 #CCFF75、故障 13 #FF595E、"
                                                 "危险 3 #FFD58A、未知 5 #D5E5F2、"
                                                 "禁止 0 #000000"}}},
                         "requirements": RING_REQS}
            env["fake"].scripted_turns.append({"tool_calls": [
                {"id": "t1", "name": "trial_component_change", "arguments": tool_args},
                {"id": "t2", "name": "read_current_component", "arguments": {}}]})
            env["fake"].scripted_turns.append({"content": json.dumps({
                "kind": "review", "reviewId": "PLACEHOLDER",
                "findings": [{"requirementId": "req-total", "met": True,
                              "evidence": "total=95"}], "omissions": []})})
        result = _send(env, RING_TEXT, mid=f"g4-{entry}")
        assert result["status"] == "COMPLETED", \
            f"[{entry}] {json.dumps(result.get('failure'), ensure_ascii=False)[:300]}"
        proposal = result.get("proposal")
        assert proposal is not None, f"[{entry}] 无待确认草案"
        seen = json.dumps(env["fake"].received_turns, ensure_ascii=False)
        assert "review-request" in seen, f"[{entry}] 模型未收到复核请求"
        if entry == "direct":
            assert "槽位展示位置已失效" in seen or "CANDIDATE_INVALID" in seen, \
                f"[{entry}] 首候选的结构化差异未送达模型"
        else:
            messages = env["fake"].received_turns[1]
            start = next(i for i, m in enumerate(messages) if m.get("tool_calls"))
            results = messages[start + 1:start + 3]
            assert [(m["role"], m.get("tool_call_id")) for m in results] == [
                ("tool", "t1"), ("tool", "t2")]
            assert json.loads(results[0]["content"])["review"]["status"] == "pending"


# G5（20261227）：与 714 行同名节点区分——本节点验证「无修正会耗尽预算失败」；
# 714 行保留原名，验证「格式反馈后补正即可生成」。
@pytest.mark.parametrize("findings", [[], [{"requirementId": "req-total", "met": True}]])
def test_review_invalid_findings_exhaust_budget(tmp_path, monkeypatch, findings):
    settings = make_settings(tmp_path, 18999, round_model_budget=3)
    env = make_g4_env(tmp_path, monkeypatch, settings)
    review = {"kind": "review", "reviewId": "PLACEHOLDER", "findings": findings, "omissions": []}
    env["fake"].scripted_turns.extend([
        {"content": _candidate_output(_ring_candidate())},
        {"content": json.dumps(review)}, {"content": json.dumps(review)},
    ])
    result = _send(env, RING_TEXT, mid="g4-empty")
    assert result["status"] == "FAILED" and result.get("proposal") is None
    assert "REVIEW_FORMAT" in json.dumps(env["fake"].received_turns[2], ensure_ascii=False)
    assert env["ws"].read_current("rpt-display", "tester")["version"] == 1


def test_review_becomes_stale_after_rejected_replacement(tmp_path, monkeypatch):
    env = make_g4_env(tmp_path, monkeypatch, make_settings(tmp_path, 18999, round_model_budget=4))
    bad = _ring_candidate()
    bad["slotReferences"][2]["slot"] = "metric:tb-total"
    review = {"kind": "review", "reviewId": "PLACEHOLDER", "findings": [
        {"requirementId": "req-total", "met": True, "evidence": "total=95"}], "omissions": []}
    env["fake"].scripted_turns.extend([
        {"content": _candidate_output(_ring_candidate())},
        {"content": _candidate_output(bad)},
        {"content": json.dumps(review)}, {"content": json.dumps(review)},
    ])
    result = _send(env, RING_TEXT, mid="g4-stale-replacement")
    assert result["status"] == "FAILED" and result.get("proposal") is None
    assert "REVIEW_STALE" in json.dumps(env["fake"].received_turns[3], ensure_ascii=False)


@pytest.mark.parametrize("entry", ["direct", "tool"])
def test_review_finds_omission_and_rejects_stale_proof(tmp_path, monkeypatch, entry):
    """程序检查都过但原文漏一条 → 复核补回 → 修正；旧 reviewId 拒绝。"""
    omit_settings = make_settings(tmp_path, 18999)
    omit_settings.round_model_budget = 8
    env = make_g4_env(tmp_path, monkeypatch, omit_settings)
    good = _ring_candidate()
    candidate = _candidate_output(good)
    if entry == "tool":
        args = json.loads(candidate)
        env["fake"].scripted_turns.append({"tool_calls": [{
            "name": "trial_component_change", "arguments": {
                k: args[k] for k in ("componentAfter", "supply", "requirements")}}]})
    else:
        env["fake"].scripted_turns.append({"content": candidate})
    # 复核#1：从原话反查出漏项（隐藏零值扇区未入清单）
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "total=95"}],
        "omissions": [{"quote": "隐藏数量为零的扇区和标签",
                       "suggest": "图形只读非零项，零值仅保留在表格"}]})})
    # 复核#2：重放第一次由服务端签发的 ID，必须被拒。
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "FIRST-REVIEW-ID",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "total=95"},
                     {"requirementId": "req-omit-1", "met": True, "evidence": "图形4项"}],
        "omissions": []})})
    # 复核#3：正确接受
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"},
                     {"requirementId": "req-omit-1", "met": True, "evidence": "图形4项"}],
        "omissions": []})})
    result = _send(env, RING_TEXT, mid="g4-omit")
    assert result["status"] == "COMPLETED", \
        json.dumps(result.get("failure"), ensure_ascii=False)[:300]
    turns = env["fake"].received_turns
    assert len(turns) == 4
    first, = _review_requests(turns[1])
    latest, = _review_requests(turns[2])
    assert _review_requests(turns[3]) == [latest]
    stale = turns[3][-1]
    assert stale["role"] == "user"
    assert stale["content"].startswith("复核裁决（REVIEW_STALE）：复核 reviewId 不匹配")
    assert first["reviewId"] in stale["content"] and latest["reviewId"] in stale["content"]
    assert first["reviewId"] != latest["reviewId"]
    for key in ("componentHash", "supplyHash", "targetId", "baseVersion"):
        assert latest["candidateIdentity"][key] == first["candidateIdentity"][key]
    assert latest["candidateIdentity"]["trialRevision"] > first["candidateIdentity"]["trialRevision"]
    assert first["supply"] == latest["supply"]
    assert first["supply"]["simulatedSlotCount"] == 0
    assert [r["id"] for r in first["requirements"]] == ["req-total"]
    assert [r["id"] for r in latest["requirements"]] == ["req-total", "req-omit-1"]
    assert latest["requirements"][0] == first["requirements"][0]
    assert latest["requirements"][0]["mandatory"] is True
    assert latest["requirements"][1] == {
        "id": "req-omit-1", "quote": "隐藏数量为零的扇区和标签", "mandatory": True,
        "expect": {"type": "data", "detail": "图形只读非零项，零值仅保留在表格"}}
    assert latest["facts"]["declaredOutputs"] == first["facts"]["declaredOutputs"] == {
        "detail": {"rowsCount": 5}, "detailVisible": {"rowsCount": 4}, "total": 95}
    proposal = result["proposal"]
    assert proposal["proposalRevision"] == 1
    store = env["store"]
    assert store.get_proposal(proposal["proposalId"])["status"] == "WAITING_CONFIRMATION"
    proof = store.get_revision(proposal["proposalId"], 1)["trial_receipt"]["reviewProof"]
    assert (proof["status"], proof["reviewId"]) == ("ACCEPTED", latest["reviewId"])
    assert [f["requirementId"] for f in proof["findings"]] == ["req-total", "req-omit-1"]
    assert store.conn.execute("SELECT count(*) FROM proposal_revisions").fetchone()[0] == 1
    assert env["ws"].read_current("rpt-display", "tester")["version"] == 1


def test_simple_edit_short_path(tmp_path, monkeypatch):
    """单色修改不增加强制复核调用（A1 短路径）。"""
    env = make_g4_env(tmp_path, monkeypatch, make_settings(tmp_path, 18999))
    state = env["ws"].read_current("rpt-display", "tester")
    comp_b = json.loads(json.dumps(
        next(s2 for s2 in state["template"]["sections"] if s2["id"] == "comp-b"),
        ensure_ascii=False))
    comp_b["options"]["series"][0]["lineStyle"] = {"color": "#ff0000"}
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "candidate", "reply": "已改色。", "summary": "改色",
        "componentAfter": comp_b}, ensure_ascii=False)})
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "SHOULD-NOT-BE-USED", "findings": [],
        "omissions": []})})
    result = _send(env, "把对照折线改成红色", target="comp-b", mid="g4-short")
    assert result["status"] == "COMPLETED", json.dumps(result.get("failure"), ensure_ascii=False)[:200]
    assert result.get("proposal") is not None
    assert len(env["fake"].scripted_turns) == 1, \
        f"短路径不应有第二次模型调用（剩余 {len(env['fake'].scripted_turns)}）"
    # SYSTEM_PROMPT 现含 review-request 协议说明（B 关），故按解析后的消息
    # 角色判断：不得出现 role=review-request 的用户消息（真实复核请求）。
    review_requests = []
    for turn in env["fake"].received_turns:
        for m in turn:
            if m.get("role") == "user":
                try:
                    body = json.loads(str(m.get("content")))
                except (json.JSONDecodeError, TypeError):
                    continue
                if isinstance(body, dict) and body.get("role") == "review-request":
                    review_requests.append(body)
    assert not review_requests, f"单属性编辑不得触发复核请求：{len(review_requests)} 次"


def test_budget_exhausted_keeps_last_valid_draft(tmp_path, monkeypatch):
    """预算只剩最后一次时复核无法完成 → 旧草案保留、本轮失败、零写入。"""
    settings = make_settings(tmp_path, 18999)
    settings.round_model_budget = 2
    env = make_g4_env(tmp_path, monkeypatch, settings)
    env["fake"].scripted_turns.append({"content": _candidate_output(_ring_candidate())})
    old = _send(env, RING_TEXT, mid="g4-seed")["proposal"]
    proposal_id, revision = old["proposalId"], old["proposalRevision"]
    old_record = env["store"].get_revision(proposal_id, revision)

    changed = {**_ring_candidate(), "title": "调整后的标题"}
    env["fake"].scripted_turns.append({"content": _candidate_output(changed)})
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "STALE-OLD",
        "findings": [], "omissions": []})})
    result = _send(env, RING_TEXT, mid="g4-budget")
    assert result["status"] == "FAILED", "预算内未完成复核不得交付草案"
    assert result["failure"]["code"] == "BUDGET_EXHAUSTED"
    assert result.get("proposal") is None, "复核未完成不得有新待确认草案"
    assert env["store"].get_proposal(proposal_id)["current_revision"] == revision
    assert env["store"].get_revision(proposal_id, revision) == old_record
    state = env["ws"].read_current("rpt-display", "tester")
    assert state["version"] == 1, "本轮零写入"

    env["fake"].scripted_turns.append({"content": _candidate_output(changed)})
    retried = _send(env, RING_TEXT, mid="g4-budget-retry")
    assert retried["status"] == "COMPLETED"
    assert retried["proposal"]["proposalId"] == proposal_id
    assert retried["proposal"]["proposalRevision"] == revision + 1


def test_review_requires_findings_and_evidence(tmp_path, monkeypatch):
    """复核必须逐条 findings+evidence：缺证据、met 非布尔、缺强制条目、
    程序不代填 met=true——均按 REVIEW_FORMAT 退回并说明缺陷。"""
    good = _ring_candidate()
    cases = [
        # findings 缺 evidence（met=true 无依据）
        {"findings": [{"requirementId": "req-total", "met": True}], "omissions": []},
        # met 非布尔
        {"findings": [{"requirementId": "req-total", "met": "yes", "evidence": "95"}],
         "omissions": []},
        # 缺强制条目（findings 空数组）
        {"findings": [], "omissions": []},
    ]
    for i, review_body in enumerate(cases):
        env = make_g4_env(Path(tmp_path) / f"c{i}", monkeypatch,
                          make_settings(Path(tmp_path) / f"c{i}", 18999))
        env["fake"].scripted_turns.append({"content": _candidate_output(good)})
        env["fake"].scripted_turns.append({"content": json.dumps(
            {"kind": "review", "reviewId": "PLACEHOLDER", **review_body},
            ensure_ascii=False)})
        # 程序不得代填：格式缺陷退回后给出正确复核才可放行
        env["fake"].scripted_turns.append({"content": json.dumps({
            "kind": "review", "reviewId": "PLACEHOLDER",
            "findings": [{"requirementId": "req-total", "met": True, "evidence": "实测 95"}],
            "omissions": []}, ensure_ascii=False)})
        result = _send(env, RING_TEXT, mid=f"rev-req-{i}")
        seen = json.dumps(env["fake"].received_turns, ensure_ascii=False)
        assert result["status"] == "COMPLETED", \
            f"[case{i}] {json.dumps(result.get('failure'), ensure_ascii=False)[:250]}"
        assert "REVIEW_FORMAT" in seen, f"[case{i}] 格式缺陷必须按 REVIEW_FORMAT 退回"
        assert result.get("proposal") is not None, f"[case{i}] 补正后应产出草案"
