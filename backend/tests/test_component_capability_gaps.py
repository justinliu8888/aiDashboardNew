"""展示智能体能力补齐验收（A1–A6，202612110944 任务书 §6.2）。

G1 绑定保护（binding/dependencies）、G2 供数角色（supply/windows/summary）、
G3 保样式与多槽文本（materialization/slot_tokens）、G4 渲染与应用
（renderer/apply/version_link/restart）、G5 目录与观察（manifest/observation）。
用例名必须含对应 -k 关键词。真实入口 + 隔离库 + 固定时钟；候选可脚本化，
绑定对账、供数、草案与事务走真实实现。
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from app.config import get_settings
from app.fake_model import FakeModelClient
from app.services import clock, simulated_data
from app.services.component_contract import (
    binding_impacts,
    normalize_component,
    validate_component_changes,
)
from app.services.trial_service import TrialService
from app.storage.sqlite_store import Store
from tests.conftest import make_template

FIXED_NOW = datetime(2026, 12, 11, 9, 0, 0, tzinfo=timezone(timedelta(hours=8)))


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

def temp_slot(slot_id="temperatureTrend", shape="line", unit="℃"):
    return {"id": slot_id, "label": "温度趋势", "description": "",
            "shape": shape, "valueType": "rows" if shape in {"line", "pie", "table", "scatter", "heatmap", "sankey", "radar"} else
            ("number" if shape == "metric" else "string"),
            "required": True, "format": "text", "precision": 1, "unit": unit, "persisted": True}


def bound_line_component(**overrides):
    """带既有 dataBindings 的折线组件（R1 场景）。"""
    base = {
        "id": "comp-a", "title": "趋势A", "type": "line",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
        "dataSlots": [temp_slot()],
        "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                            "targetType": "line"}],
        # 夹具绑定结构 = 页面实际可保存/可查询的合法绑定（前端
        # validateBindingInput/Definition 要求：targets 指向 data:<slotId>、
        # query 含 objects/point/period/limit 等全套参数，复验第四轮）。
        "dataBindings": {
            "version": 2,
            "inputs": [{"id": "inp-temp", "name": "运行温度输入", "catalogId": "numeric-aggr",
                        "query": {"objects": ["demo-chiller-a"], "point": "temperature",
                                  "period": "yesterday", "start": "2026-12-01T00:00",
                                  "end": "2026-12-02T00:00", "interval": "1h",
                                  "aggregation": "avg", "status": "all", "groupBy": "none",
                                  "limit": 20, "reportType": "daily",
                                  "reportVersion": "latest", "scenario": "normal"}}],
            "targets": [{"path": [], "slot": "data:temperatureTrend", "slotId": "temperatureTrend",
                         "targetType": "line", "inputId": "inp-temp",
                         "mapping": {"category": "time", "value": "value", "x": "time", "y": "value", "size": "", "source": "time", "target": "", "series": "objectName", "unit": "", "reducer": "first", "columns": ["objectId", "objectName", "status", "time", "name", "code", "value", "unit", "v", "xMax", "n", "f", "l", "d", "t"], "template": "{{value}}"}}],
        },
        "options": {"xAxis": {"type": "category", "data": ["一", "二", "三"]},
                    "yAxis": {"type": "value"},
                    "series": [{"type": "line", "data": [1, 2, 3],
                                "lineStyle": {"color": "#4272ff", "width": 2}}]},
    }
    base.update(overrides)
    return base


def make_env(tmp_path, monkeypatch, **kw):
    """隔离环境；kw 传 renderer=None 可构造未配置渲染器的场景。"""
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


def make_trial(baseline_template, target_id="comp-a", renderer=None, store=None, **kw):
    class _Store:
        def supply_by_identity(self, *a, **k):
            return None

    return TrialService(store or _Store(), report_id="rpt-gap", session_id="s-gap",
                        request_id="req-gap", target_id=target_id, base_version=1,
                        user="tester", baseline_template=baseline_template,
                        renderer=renderer, **kw)


# ===========================================================================
# G1 绑定保护（-k 'binding or dependencies'）
# ===========================================================================

def template_with(component):
    return {"title": "能力补齐验收", "accent": "#4272ff",
            "grid": {"preset": "4x3", "columns": 4, "rows": 3},
            "sections": [component]}


def test_binding_root_color_change_preserves_bindings(tmp_path, monkeypatch):
    """R1/A1：带绑定折线只改色——候选省略 dataBindings 时服务端继承基线。"""
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)
    trial = make_trial(template_with(component), renderer=None, store=env["store"])
    candidate = json.loads(json.dumps(component))
    candidate.pop("dataBindings")  # 模型未带保护字段
    candidate["options"]["series"][0]["lineStyle"]["color"] = "#ff5c5c"
    outcome = asyncio.run(trial.execute(candidate))
    assert outcome.ok, f"带绑定改色应通过：{[(i.stage, i.message) for i in outcome.issues]}"
    current = trial.trial.get_current_component()
    assert current.get("dataBindings") == component["dataBindings"], "省略时继承基线绑定"
    impacts = outcome.observation.get("dependencyImpacts") or []
    assert any(i["kind"] == "PRESERVED" for i in impacts), impacts


def test_binding_root_tamper_rejected(tmp_path, monkeypatch):
    """A1：候选显式篡改根组件绑定（换 inputId）按路径拒绝。"""
    component = bound_line_component()
    trial = make_trial(template_with(component), renderer=None)
    candidate = json.loads(json.dumps(component))
    candidate["dataBindings"]["targets"][0]["inputId"] = "inp-hacked"
    outcome = asyncio.run(trial.execute(candidate))
    assert not outcome.ok, "篡改绑定必须拒绝"
    assert outcome.code == "CANDIDATE_INVALID"
    text = "；".join(i.message for i in outcome.issues)
    assert "dataBindings" in text and ("BINDING_WRITE_FORBIDDEN" in text or "只读" in text or "禁止" in text), text


def test_binding_nested_child_tamper_rejected(tmp_path, monkeypatch):
    """R2/A1：多元子项携带旧绑定，只改子项 inputs[0].id —— 契约层必须拦截。"""
    child = {"id": "c-1", "title": "子趋势", "type": "line", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
             "dataSlots": [temp_slot()],
             "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                                 "targetType": "line"}],
             "dataBindings": bound_line_component()["dataBindings"],
             "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                         "series": [{"type": "line", "data": [1]}]}}
    nested = {"id": "comp-c", "title": "组合", "type": "custom", "layout": {"x": 0, "y": 1, "w": 2, "h": 1},
              "custom": {"grid": {"columns": 2, "rows": 1}, "items": [child]}}
    trial = make_trial(template_with(nested), target_id="comp-c", renderer=None)
    candidate = json.loads(json.dumps(nested))
    candidate["custom"]["items"][0]["dataBindings"]["inputs"][0]["id"] = "inp-swapped"
    outcome = asyncio.run(trial.execute(candidate))
    assert not outcome.ok, f"嵌套子项绑定篡改必须拒绝，实际 ok={outcome.ok}"
    assert any("c-1" in i.message or "items" in i.message for i in outcome.issues), \
        [i.message for i in outcome.issues]


def test_binding_shared_reference_delete_keeps_others(tmp_path, monkeypatch):
    """A1：共享槽位删其中一处引用——其他使用者与底层查询原样可用。

    多元组件两处使用同一槽位：c-1 折线 chart 引用 + c-2 文本内嵌标记引用。
    （展示引用按前端同口径只对 custom 类型递归子项，故根用 custom。）"""
    component = bound_line_component()
    component["type"] = "custom"
    component["title"] = "组合"
    component.pop("options")
    component["custom"] = {"grid": {"columns": 2, "rows": 1}, "items": [
        {"id": "c-1", "title": "趋势", "type": "line", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
         "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                     "series": [{"type": "line", "data": [1, 2],
                                 "lineStyle": {"color": "#4272ff", "width": 2}}]}},
        {"id": "c-2", "title": "复用", "type": "line", "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
         "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                     "series": [{"type": "line", "data": [9, 8]}]}}]}
    component["slotReferences"] = [
        {"path": ["c-1"], "slot": "chart", "slotId": "temperatureTrend", "targetType": "line"},
        {"path": ["c-2"], "slot": "chart", "slotId": "temperatureTrend", "targetType": "line"}]
    trial = make_trial(template_with(component), target_id="comp-a", renderer=None)
    candidate = json.loads(json.dumps(component))
    # 删除其中一处引用（c-2 子图），另一处 c-1 保留使用同一槽位与底层查询
    candidate["slotReferences"] = [
        r for r in candidate["slotReferences"] if r.get("path") != ["c-2"]]
    candidate["custom"]["items"][1]["options"] = {"series": [{"type": "line", "data": [0]}],
                                                  "xAxis": {"type": "category", "data": ["一"]},
                                                  "yAxis": {"type": "value"}}
    outcome = asyncio.run(trial.execute(candidate))
    assert outcome.ok, [i.message for i in outcome.issues]
    current = trial.trial.get_current_component()
    refs = current.get("slotReferences") or []
    assert any(r.get("path") == ["c-1"] for r in refs), "另一处引用保留"
    assert not any(r.get("path") == ["c-2"] for r in refs), "被删引用已移除"
    assert current.get("dataSlots"), "槽位保留"
    assert current.get("dataBindings") == component["dataBindings"], "共享槽位底层绑定保留"
    impacts = outcome.observation.get("dependencyImpacts") or []
    assert any(i["kind"] == "PRESERVED" and i.get("slotId") == "temperatureTrend" for i in impacts), impacts


def test_binding_last_reference_delete_retained(tmp_path, monkeypatch):
    """A1：删除最后一处引用——槽位与查询保留，给出 UNUSED_RETAINED。"""
    component = bound_line_component()
    trial = make_trial(template_with(component), renderer=None)
    candidate = json.loads(json.dumps(component))
    candidate["slotReferences"] = []  # 删除唯一引用
    outcome = asyncio.run(trial.execute(candidate))
    assert outcome.ok, f"删除最后一处引用应允许发布：{[i.message for i in outcome.issues]}"
    current = trial.trial.get_current_component()
    assert current.get("dataSlots"), "槽位保留"
    assert current.get("dataBindings") == component["dataBindings"], "底层查询/绑定保留"
    impacts = outcome.observation.get("dependencyImpacts") or []
    assert any(i["kind"] == "UNUSED_RETAINED" and i.get("slotId") == "temperatureTrend" for i in impacts), impacts


def test_binding_dangling_slot_rejected(tmp_path, monkeypatch):
    """A1：候选删除仍被绑定引用的槽位 → DANGLING_REFERENCE 阻止发布。"""
    component = bound_line_component()
    trial = make_trial(template_with(component), renderer=None)
    candidate = json.loads(json.dumps(component))
    candidate["dataSlots"] = []  # 删掉 targets 引用的槽位
    outcome = asyncio.run(trial.execute(candidate))
    assert not outcome.ok, "删除被绑定引用的槽位必须拒绝"
    assert outcome.code == "CANDIDATE_INVALID"
    text = "；".join(i.message for i in outcome.issues)
    assert "temperatureTrend" in text, text


def test_binding_dependency_impacts_shape(tmp_path, monkeypatch):
    """A1：dependencyImpacts 结构含 slotId/kind/affectedTargetPaths/severity/reason/action，按稳定 ID 排序。"""
    component = bound_line_component()
    component["type"] = "custom"
    component["title"] = "组合"
    component.pop("options")
    component["custom"] = {"grid": {"columns": 2, "rows": 1}, "items": [
        {"id": "c-1", "title": "趋势", "type": "line", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
         "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                     "series": [{"type": "line", "data": [1, 2]}]}},
        {"id": "c-2", "title": "复用", "type": "line", "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
         "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                     "series": [{"type": "line", "data": [9, 8]}]}}]}
    component["slotReferences"] = [
        {"path": ["c-1"], "slot": "chart", "slotId": "temperatureTrend", "targetType": "line"},
        {"path": ["c-2"], "slot": "chart", "slotId": "temperatureTrend", "targetType": "line"}]
    before = normalize_component(component)
    after = json.loads(json.dumps(before))
    # 删除其中一处引用（c-2 子图），c-1 图引用仍在 → 共享保留
    after["slotReferences"] = [r for r in after["slotReferences"] if r.get("path") != ["c-2"]]
    errors, _paths = validate_component_changes(before, after)
    assert not errors, errors
    impacts = binding_impacts(before, after)
    assert impacts, "应产出依赖影响"
    for impact in impacts:
        assert {"slotId", "kind", "affectedTargetPaths", "severity", "reason", "action"} <= set(impact), impact
    ids = [i["slotId"] for i in impacts]
    assert ids == sorted(ids), "按稳定槽位 ID 排序"
    assert any(i["kind"] == "PRESERVED" for i in impacts), impacts


def test_binding_semantic_difference_not_silently_reused(tmp_path, monkeypatch):
    """A1.5：同单位不同语义（semanticKey）的两个槽位——服务端不得把 B 的绑定静默改挂到 A。"""
    # 多元组件：c-1 均温折线 + c-2 最高温折线，共享单位 ℃ 但语义不同
    def line_child(cid, slot_id, series_data):
        return {"id": cid, "title": "最高温" if slot_id == "tempMax" else "均温", "type": "line",
                "layout": {"x": 0 if cid == "c-1" else 1, "y": 0, "w": 1, "h": 1},
                "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                            "series": [{"type": "line", "data": series_data}]}}
    component = {
        "id": "comp-c", "title": "温度组合", "type": "custom",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
        "dataSlots": [temp_slot("tempAvg"), temp_slot("tempMax")],
        "slotReferences": [
            {"path": ["c-1"], "slot": "chart", "slotId": "tempAvg", "targetType": "line"},
            {"path": ["c-2"], "slot": "chart", "slotId": "tempMax", "targetType": "line"}],
        "dataBindings": {
            "version": 2,
            "inputs": [{"id": "inp-avg", "catalogId": "numeric-aggr", "query": {"scenario": "normal"}},
                       {"id": "inp-max", "catalogId": "numeric-aggr", "query": {"scenario": "normal"}}],
            "targets": [
                {"path": ["c-1"], "slot": "chart", "slotId": "tempAvg", "targetType": "line",
                 "inputId": "inp-avg", "mapping": {"category": "time", "value": "value", "x": "time", "y": "value", "size": "", "source": "time", "target": "", "series": "objectName", "unit": "", "reducer": "first", "columns": ["objectId", "objectName", "status", "time", "name", "code", "value", "unit", "v", "xMax", "n", "f", "l", "d", "t"], "template": "{{value}}"}},
                {"path": ["c-2"], "slot": "chart", "slotId": "tempMax", "targetType": "line",
                 "inputId": "inp-max", "mapping": {"category": "time", "value": "value", "x": "time", "y": "value", "size": "", "source": "time", "target": "", "series": "objectName", "unit": "", "reducer": "first", "columns": ["objectId", "objectName", "status", "time", "name", "code", "value", "unit", "v", "xMax", "n", "f", "l", "d", "t"], "template": "{{value}}"}}]},
        "custom": {"grid": {"columns": 2, "rows": 1}, "items": [
            line_child("c-1", "tempAvg", [1, 2]), line_child("c-2", "tempMax", [3, 4])]},
    }
    trial = make_trial(template_with(component), target_id="comp-c", renderer=None)
    candidate = json.loads(json.dumps(component))
    # 候选把子项 c-2 的展示改指 tempAvg（展示引用可改），但绑定不得被服务端改写
    candidate["slotReferences"] = [
        {"path": ["c-1"], "slot": "chart", "slotId": "tempAvg", "targetType": "line"},
        {"path": ["c-2"], "slot": "chart", "slotId": "tempAvg", "targetType": "line"}]
    outcome = asyncio.run(trial.execute(candidate))
    assert outcome.ok, [i.message for i in outcome.issues]
    current = trial.trial.get_current_component()
    target_slots = {t.get("slotId") for t in current["dataBindings"]["targets"]}
    assert target_slots == {"tempAvg", "tempMax"}, f"绑定不得被静默改挂：{target_slots}"
    impacts = outcome.observation.get("dependencyImpacts") or []
    assert any(i["kind"] == "UNUSED_RETAINED" and i.get("slotId") == "tempMax" for i in impacts), impacts


def test_binding_full_chain_apply_consistency(tmp_path, monkeypatch):
    """A1：全链——试做 Observation 影响 == Preview 影响；Apply 前后受保护字段深度相等。"""
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-gap-chain", "全链", "tester", template_with(component),
                               clock.iso(clock.now()))
    fake = env["fake"]
    # 脚本：读取 → 带绑定同值改色候选
    cand = json.loads(json.dumps(component))
    cand["options"]["series"][0]["lineStyle"]["color"] = "#ff0000"
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "candidate", "reply": "已改色。", "summary": "改色",
        "componentAfter": cand})})
    result = asyncio.run(env["agent"].handle_message("rpt-gap-chain", "tester", {
        "message": "把折线改成红色", "clientMessageId": "m-gap-chain", "targetId": "comp-a"}))
    assert result["status"] == "COMPLETED", result.get("failure")
    proposal = result["proposal"]
    # Preview 读回同一份影响
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    preview = asyncio.run(ws_svc.preview_revision(
        "rpt-gap-chain", "tester", proposal["proposalId"], proposal["proposalRevision"]))
    obs_impacts = (preview.get("trialReceipt") or {}).get("dependencyImpacts")
    assert obs_impacts is not None, "修订凭据应携带 dependencyImpacts"
    assert preview.get("dependencyImpacts") == obs_impacts, "Preview 影响与修订一致"
    # Apply 后正式定义受保护字段深度相等
    receipt = ws_svc.apply_revision(
        report_id="rpt-gap-chain", user="tester", proposal_id=proposal["proposalId"],
        revision=proposal["proposalRevision"], base_version=int(proposal["baseVersion"]),
        idempotency_key="idem-gap-chain")
    assert receipt["changed"] is True
    definition = env["store"].get_definition("rpt-gap-chain")
    comp_now = next(c for c in definition["sections"] if c["id"] == "comp-a")
    assert comp_now.get("dataBindings") == component["dataBindings"], "Apply 前后绑定深度相等"


# ===========================================================================
# G2 供数角色与时间窗（-k 'supply or windows or summary'）
# ===========================================================================

def build_results(component, period="yesterday", params=None, window=None):
    if window is not None:
        built = simulated_data.build_supply(component, period=period,
                                            params_by_slot=params or {}, window=window)
    else:
        built = simulated_data.build_supply(component, period=period, params_by_slot=params or {})
    return built


def test_supply_scatter_role_xy(tmp_path, monkeypatch):
    """R3/A2：散点槽位生成数值 X/Y；物化预览实际系列为 scatter（不是 bar）。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-s", "title": "散点", "type": "scatter",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [temp_slot("xyData", shape="scatter")],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "xyData",
                                "targetType": "scatter"}]}
    built = build_results(comp)
    rows = built["results"]["xyData"]["rows"]
    assert rows, "散点应有数据点"
    assert all(isinstance(r.get("x"), (int, float)) and isinstance(r.get("y"), (int, float))
               for r in rows), f"散点必须数值 X/Y：{rows[:3]}"
    filled = simulated_data.apply_supply_to_component(comp, built["results"])
    series = (filled.get("options") or {}).get("series") or []
    assert series and series[0].get("type") == "scatter", f"实际系列类型 {series and series[0].get('type')}"
    points = series[0].get("data") or []
    assert points and isinstance(points[0], dict), points[:2]
    xy = points[0].get("value")
    assert isinstance(xy, list) and len(xy) == 2 and all(
        isinstance(v, (int, float)) for v in xy), f"散点实际数据必须数值对：{points[:2]}"


def test_supply_heatmap_role(tmp_path, monkeypatch):
    """A2：热力按双维度编码，X/Y 维度与数值三元组，轴维度匹配。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-h", "title": "热力", "type": "heatmap",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [temp_slot("heatData", shape="heatmap")],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "heatData",
                                "targetType": "heatmap"}]}
    built = build_results(comp, params={"heatData": {"xCount": 5, "yCount": 3}})
    rows = built["results"]["heatData"]["rows"]
    assert rows and all({"x", "y", "value"} <= set(r) for r in rows), rows[:3]
    assert len({(r["x"], r["y"]) for r in rows}) == len(rows), "网格不重复"
    xs = {r["x"] for r in rows}
    ys = {r["y"] for r in rows}
    assert len(xs) == 5 and len(ys) == 3, f"双维度 {len(xs)}x{len(ys)}"


def test_supply_sankey_role(tmp_path, monkeypatch):
    """A2：桑基生成节点与连线（source/target/value），保留配色布局。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-k", "title": "流向", "type": "sankey",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [temp_slot("flowData", shape="sankey")],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "flowData",
                                "targetType": "sankey"}]}
    built = build_results(comp)
    payload = built["results"]["flowData"]
    links = payload["rows"]
    nodes = payload.get("nodes") or []
    assert links and all({"source", "target", "value"} <= set(l) for l in links), links[:3]
    node_names = {n.get("name") for n in nodes}
    for link in links:
        assert link["source"] in node_names and link["target"] in node_names, "无缺失节点"


def test_supply_radar_role(tmp_path, monkeypatch):
    """A2：雷达值向量与维度匹配 indicator 顺序与数量。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-r", "title": "雷达", "type": "radar",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "options": {"radar": {"indicator": [{"name": "能效", "max": 100},
                                                {"name": "稳定", "max": 100},
                                                {"name": "负载", "max": 100},
                                                {"name": "可靠", "max": 100}]},
                        "series": [{"type": "radar", "data": [{"name": "运行评分", "value": [1, 1, 1, 1]}]}]},
            "dataSlots": [temp_slot("radarData", shape="radar")],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "radarData",
                                "targetType": "radar"}]}
    built = build_results(comp)
    rows = built["results"]["radarData"]["rows"]
    names = [r.get("name") for r in rows]
    assert names == ["能效", "稳定", "负载", "可靠"], f"维度顺序 {names}"
    assert all(isinstance(r.get("value"), (int, float)) for r in rows), rows
    filled = simulated_data.apply_supply_to_component(comp, built["results"])
    data0 = ((filled["options"]["series"][0]).get("data") or [{}])[0]
    assert data0.get("value") == [r["value"] for r in rows], "值向量按 indicator 顺序填入"


def test_supply_table_matches_line_series(tmp_path, monkeypatch):
    """A2：同一集合同时供折线与表格——时间和数值逐项相同。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-t", "title": "对照", "type": "table",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [temp_slot("trendData", shape="line"),
                          temp_slot("tableData", shape="table")],
            "slotReferences": [{"path": [], "slot": "table", "slotId": "tableData",
                                "targetType": "table"}]}
    built = build_results(comp, params={"trendData": {"base": 20, "amplitude": 6},
                                        "tableData": {"base": 20, "amplitude": 6}})
    line_rows = built["results"]["trendData"]["rows"]
    table_rows = built["results"]["tableData"]["rows"]
    assert table_rows and {"time", "value"} <= set(table_rows[0]), table_rows[:2]
    assert [(r["time"], r["value"]) for r in table_rows] == \
           [(r["time"], r["value"]) for r in line_rows], "同集合折线与表格逐项相同"


def test_supply_last7days_full_window(tmp_path, monkeypatch):
    """R4/A2：固定 12-11 09:00 的 last7days 覆盖整个声明窗口（12-04 00:00 → 12-11 00:00）。"""
    monkeypatch.chdir(tmp_path)
    clock.set_fixed(FIXED_NOW)
    comp = {"id": "comp-w", "title": "周窗", "type": "line",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [temp_slot("weekData", shape="line")],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "weekData",
                                "targetType": "line"}]}
    built = build_results(comp, period="last7days")
    payload = built["results"]["weekData"]
    window = payload["window"]
    rows = payload["rows"]
    assert window["start"] == "2026-12-04T00:00:00+08:00", window
    assert window["end"] == "2026-12-11T00:00:00+08:00", window
    assert len(rows) >= 40, f"七天点数过少 {len(rows)}"
    # 显示时间戳 "%m-%d %H:00" 同年内字典序即时间序；窗为 12-04 → 12-11
    stamps = [r["time"] for r in rows]
    assert stamps == sorted(stamps), "时间升序"
    assert stamps[0] >= "12-04 00:00" and stamps[-1] < "12-11 00:00", "首末点在窗内（左闭右开）"
    coverage = payload.get("windowCoverage") or {}
    assert coverage.get("granularity") and coverage.get("truncated") is False, coverage
    clock.set_fixed(None)


def test_supply_cross_midnight_resume_reuses_window(tmp_path, monkeypatch):
    """A2：跨午夜续修（纯样式改色）沿用已固定窗口，不重新解释「昨日」。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-m", "title": "续修", "type": "line",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [temp_slot("dayData", shape="line")],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "dayData",
                                "targetType": "line"}]}
    built = build_results(comp, period="yesterday",
                          params={"dayData": {"base": 20, "amplitude": 6}})
    first_rows = built["results"]["dayData"]["rows"]
    # 时钟推进到次日凌晨 01:00（跨午夜）
    clock.set_fixed(datetime(2026, 12, 12, 1, 0, 0, tzinfo=timezone(timedelta(hours=8))))
    try:
        trial = make_trial({"title": "t", "sections": [comp]}, target_id="comp-m",
                           proposal_supply={**built, "signatures": built["signatures"],
                                            "results": built["results"],
                                            "window": built["window"],
                                            "supply_id": "sup-x", "data_identity": "id-x",
                                            "generator_version": built["generatorVersion"]},
                           proposal_period="yesterday")
        color_candidate = json.loads(json.dumps(comp))
        color_candidate["options"] = {"series": [{"type": "line", "data": [1, 2, 3],
                                                  "lineStyle": {"color": "#ff0000"}}],
                                      "xAxis": {"type": "category", "data": ["一"]},
                                      "yAxis": {"type": "value"}}
        outcome = asyncio.run(trial.execute(color_candidate, {"paramsBySlot": {
            "dayData": {"base": 20, "amplitude": 6}}}))
        assert outcome.ok, [i.message for i in outcome.issues]
        assert outcome.supply_reused, "跨午夜纯样式续修必须复用已固定供数"
        assert outcome.supply["results"]["dayData"]["rows"] == first_rows, "逐项值一致"
    finally:
        clock.set_fixed(FIXED_NOW)


def test_supply_unknown_period_rejected(tmp_path, monkeypatch):
    """A2：未知 period 返回可纠正错误。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-p", "title": "窗口", "type": "line",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [temp_slot("pData", shape="line")],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "pData",
                                "targetType": "line"}]}
    trial = make_trial({"title": "t", "sections": [comp]}, target_id="comp-p")
    outcome = asyncio.run(trial.execute(comp, {"period": "lastweek"}))
    assert not outcome.ok, "未知 period 必须拒绝"
    assert any("lastweek" in i.message or "period" in i.message for i in outcome.issues), \
        [i.message for i in outcome.issues]


def test_supply_invalid_params_path_error(tmp_path, monkeypatch):
    """A2：形状专属参数契约——非法枚举/数值给出带槽位路径的错误。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-v", "title": "参数", "type": "line",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [temp_slot("vData", shape="line")],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "vData",
                                "targetType": "line"}]}
    trial = make_trial({"title": "t", "sections": [comp]}, target_id="comp-v")
    outcome = asyncio.run(trial.execute(comp, {"paramsBySlot": {
        "vData": {"granularity": "week", "base": "not-a-number"}}}))
    assert not outcome.ok, "非法参数必须拒绝"
    assert any("vData" in i.message and ("granularity" in i.message or "base" in i.message)
               for i in outcome.issues), [i.message for i in outcome.issues]


def test_supply_single_slot_change_isolation(tmp_path, monkeypatch):
    """A2：两槽中仅 B 参数变化——A 的签名与逐项值保持一致。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-i", "title": "隔离", "type": "line",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [temp_slot("slotA", shape="line"), temp_slot("slotB", shape="line")],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "slotA",
                                "targetType": "line"}]}
    built1 = build_results(comp, params={"slotA": {"base": 20, "amplitude": 6},
                                         "slotB": {"base": 10, "amplitude": 2}})
    built2 = build_results(comp, params={"slotA": {"base": 20, "amplitude": 6},
                                         "slotB": {"base": 99, "amplitude": 9}})
    assert built1["results"]["slotA"]["rows"] == built2["results"]["slotA"]["rows"], "A 逐项值不变"
    assert built1["signatures"][0] == built2["signatures"][0], "A 签名不变"
    assert built1["results"]["slotB"]["rows"] != built2["results"]["slotB"]["rows"], "B 按参数变化"


def test_supply_summary_traceable_to_same_data(tmp_path, monkeypatch):
    """R10/A2：模拟总结从同一份序列的确定性汇总得出，标明模拟并保留槽位/方法/窗口。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-su", "title": "总结", "type": "text",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "text": {"gap": 8, "overflow": "scroll", "style": {},
                     "blocks": [{"id": "blk-1", "format": "plain",
                                 "content": "{{slots.daySummary}}", "style": {}}]},
            "dataSlots": [
                temp_slot("dayData", shape="line"),
                {"id": "daySummary", "label": "日均温", "description": "",
                 "shape": "text", "valueType": "string", "required": True,
                 "format": "text", "precision": 1, "unit": "", "persisted": False,
                 "summaryOf": "dayData", "summaryMethod": "avg"}],
            }
    built = build_results(comp, period="yesterday")
    summary = built["results"]["daySummary"]
    rows = built["results"]["dayData"]["rows"]
    expect_avg = round(sum(r["value"] for r in rows) / len(rows), 1)
    text_value = summary["value"]
    assert f"{expect_avg}" in text_value, f"总结值 {text_value} 应来自同一数据均值 {expect_avg}"
    assert summary.get("simulated") is True
    assert summary.get("sourceSlotId") == "dayData", summary
    assert summary.get("window") == built["results"]["dayData"]["window"], "总结使用同一固定窗口"


def test_supply_explicit_absolute_window(tmp_path, monkeypatch):
    """A2：显式绝对窗口（含时区）按左闭右开解析，未知才用默认值。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-aw", "title": "绝对窗", "type": "line",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [temp_slot("absData", shape="line")],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "absData",
                                "targetType": "line"}]}
    built = build_results(comp, period="yesterday", window={
        "start": "2026-12-01T00:00:00+08:00", "end": "2026-12-03T00:00:00+08:00"})
    payload = built["results"]["absData"]
    assert payload["window"]["start"] == "2026-12-01T00:00:00+08:00"
    assert payload["window"]["end"] == "2026-12-03T00:00:00+08:00"
    coverage = payload.get("windowCoverage") or {}
    assert coverage.get("windowStart") == "2026-12-01T00:00:00+08:00"
    assert coverage.get("windowEnd") == "2026-12-03T00:00:00+08:00"
    assert coverage.get("truncated") is False and coverage.get("points") == len(payload["rows"])


# ===========================================================================
# G3 保样式与多槽文本（-k 'materialization or slot_tokens'）
# ===========================================================================

def text_comp(blocks, slots):
    return {"id": "comp-tx", "title": "文本", "type": "text",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "text": {"gap": 8, "overflow": "scroll", "style": {},
                     "blocks": blocks},
            "dataSlots": slots}


def num_slot(slot_id, value=None):
    return {"id": slot_id, "label": slot_id, "description": "",
            "shape": "metric", "valueType": "number", "required": True,
            "format": "text", "precision": 1, "unit": "", "persisted": False}


def test_materialization_two_slots_in_one_block(tmp_path, monkeypatch):
    """R5/A3：同一文本块两个槽位分别 10 和 20 —— 显示 10 / 20。"""
    monkeypatch.chdir(tmp_path)
    comp = text_comp(
        [{"id": "b1", "format": "plain", "content": "{{slots.a}} / {{slots.b}}", "style": {}}],
        [num_slot("a"), num_slot("b")])
    results = {"a": {"slotId": "a", "value": 10, "simulated": True},
               "b": {"slotId": "b", "value": 20, "simulated": True}}
    filled = simulated_data.apply_supply_to_component(comp, results)
    content = filled["text"]["blocks"][0]["content"]
    assert content == "10 / 20", f"实际插值结果：{content}"
    assert comp["text"]["blocks"][0]["content"] == "{{slots.a}} / {{slots.b}}", "原始标记不被覆盖"


def test_slot_tokens_repeat_and_static(tmp_path, monkeypatch):
    """A3：同槽位重复插值与静态文字混合——重复标记取同一槽位值。"""
    monkeypatch.chdir(tmp_path)
    comp = text_comp(
        [{"id": "b1", "format": "plain",
          "content": "温度 {{slots.a}}℃，再次 {{slots.a}}，湿度 {{slots.b}}%", "style": {}}],
        [num_slot("a"), num_slot("b")])
    results = {"a": {"slotId": "a", "value": 10, "simulated": True},
               "b": {"slotId": "b", "value": 20, "simulated": True}}
    filled = simulated_data.apply_supply_to_component(comp, results)
    content = filled["text"]["blocks"][0]["content"]
    assert content == "温度 10℃，再次 10，湿度 20%", f"实际：{content}"


def test_materialization_zero_vs_missing(tmp_path, monkeypatch):
    """A3：值 0 与缺失区分——0 显示 0，缺失显示 --。"""
    monkeypatch.chdir(tmp_path)
    comp = text_comp(
        [{"id": "b1", "format": "plain", "content": "{{slots.z}} / {{slots.m}}", "style": {}}],
        [num_slot("z"), num_slot("m")])
    results = {"z": {"slotId": "z", "value": 0, "simulated": True}}
    filled = simulated_data.apply_supply_to_component(comp, results)
    content = filled["text"]["blocks"][0]["content"]
    assert content == "0 / --", f"实际：{content}"


def test_materialization_keeps_axis_titles_legend_multicolor(tmp_path, monkeypatch):
    """R6/A3：轴标题、图例、多系列颜色在填数后逐项保留；类目与数据更新。"""
    monkeypatch.chdir(tmp_path)
    comp = {
        "id": "comp-line", "title": "趋势", "type": "line",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
        "dataSlots": [temp_slot("trendData", shape="line")],
        "slotReferences": [{"path": [], "slot": "chart", "slotId": "trendData",
                            "targetType": "line"}],
        "options": {
            "xAxis": {"type": "category", "data": ["一", "二", "三"],
                      "name": "时间轴", "nameTextStyle": {"color": "#ffffff"}},
            "yAxis": {"type": "value", "name": "摄氏度"},
            "legend": {"show": True, "top": 4},
            "tooltip": {"trigger": "axis"},
            "series": [
                {"type": "line", "name": "实测", "data": [1, 2, 3],
                 "lineStyle": {"color": "#ff0000", "width": 2}},
                {"type": "line", "name": "预测", "data": [2, 3, 4],
                 "lineStyle": {"color": "#44d59a", "width": 1}},
            ],
        },
    }
    built = build_results(comp, period="yesterday")
    filled = simulated_data.apply_supply_to_component(comp, built["results"])
    opts = filled["options"]
    assert opts["xAxis"]["name"] == "时间轴", opts["xAxis"]
    assert opts["xAxis"]["nameTextStyle"] == {"color": "#ffffff"}
    assert opts["yAxis"]["name"] == "摄氏度"
    assert opts["legend"] == {"show": True, "top": 4}
    assert opts["tooltip"] == {"trigger": "axis"}
    s0, s1 = opts["series"][0], opts["series"][1]
    assert s0["lineStyle"]["color"] == "#ff0000" and s0["lineStyle"]["width"] == 2
    assert s1["lineStyle"]["color"] == "#44d59a" and s1["lineStyle"]["width"] == 1
    assert s0["name"] == "实测" and s1["name"] == "预测", "系列名保留"
    # 数据更新为供数值；类目来自供数窗口
    expect = built["results"]["trendData"]["rows"]
    assert s0["data"] == [r["value"] for r in expect], "系列数据来自供数"
    assert opts["xAxis"]["data"] == [r["time"] for r in expect], "类目来自供数窗口"
    # 原始定义未被覆盖
    assert comp["options"]["series"][0]["data"] == [1, 2, 3]
    assert comp["options"]["xAxis"]["name"] == "时间轴"


def test_materialization_table_columns_and_format(tmp_path, monkeypatch):
    """A3：表格保留列 ID/标题/顺序/格式，仅按键填行。"""
    monkeypatch.chdir(tmp_path)
    comp = {
        "id": "comp-tb", "title": "表", "type": "table",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
        "dataSlots": [temp_slot("rowsData", shape="table")],
        "slotReferences": [{"path": [], "slot": "table", "slotId": "rowsData",
                            "targetType": "table"}],
        "table": {"columns": [
            {"id": "time", "key": "time", "title": "采集时间", "format": "text"},
            {"id": "val", "key": "value", "title": "温度数值", "format": "number"},
        ], "rows": []},
    }
    built = build_results(comp, period="yesterday")
    filled = simulated_data.apply_supply_to_component(comp, built["results"])
    cols = filled["table"]["columns"]
    assert [c["title"] for c in cols] == ["采集时间", "温度数值"], cols
    assert [c["format"] for c in cols] == ["text", "number"]
    assert [c["id"] for c in cols] == ["time", "val"], "列 ID/顺序不变"
    rows = filled["table"]["rows"]
    assert rows and rows[0]["time"] == built["results"]["rowsData"]["rows"][0]["time"]
    assert comp["table"]["columns"][0]["title"] == "采集时间", "原始列定义不变"


def test_materialization_scatter_real_config(tmp_path, monkeypatch):
    """R3/A3：散点预览读取到真实散点配置与数值 X/Y 数据。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-sc", "title": "散点", "type": "scatter",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [temp_slot("xyData", shape="scatter")],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "xyData",
                                "targetType": "scatter"}],
            "options": {"xAxis": {"type": "value", "name": "进风口温度"},
                        "yAxis": {"type": "value", "name": "能耗"},
                        "series": [{"type": "scatter", "itemStyle": {"color": "#5b8cff"}}]}}
    built = build_results(comp, period="yesterday")
    filled = simulated_data.apply_supply_to_component(comp, built["results"])
    series = filled["options"]["series"]
    assert series[0]["type"] == "scatter", f"实际系列 {series[0]['type']}"
    assert filled["options"]["xAxis"]["type"] == "value"
    assert filled["options"]["xAxis"]["name"] == "进风口温度", "轴标题保留"
    assert filled["options"]["series"][0]["itemStyle"]["color"] == "#5b8cff"
    pts = series[0]["data"]
    assert pts and isinstance(pts[0]["value"][0], (int, float)), pts[:2]


def test_materialization_nested_child_slot(tmp_path, monkeypatch):
    """A3：嵌套子项通过稳定路径定位填充。"""
    monkeypatch.chdir(tmp_path)
    comp = {"id": "comp-n", "title": "组合", "type": "custom",
            "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
            "dataSlots": [num_slot("nA")],
            "slotReferences": [{"path": ["c-1"], "slot": "text:nb-1", "slotId": "nA",
                                "targetType": "text"}],
            "custom": {"grid": {"columns": 1, "rows": 1}, "items": [
                {"id": "c-1", "title": "子文本", "type": "text",
                 "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                 "text": {"gap": 8, "overflow": "scroll", "style": {},
                          "blocks": [{"id": "nb-1", "format": "plain",
                                      "content": "数值 {{slots.nA}}", "style": {}}]}}]}}
    results = {"nA": {"slotId": "nA", "value": 42, "simulated": True}}
    filled = simulated_data.apply_supply_to_component(comp, results)
    child = filled["custom"]["items"][0]
    assert child["text"]["blocks"][0]["content"] == "数值 42", child["text"]["blocks"][0]
    assert comp["custom"]["items"][0]["text"]["blocks"][0]["content"] == "数值 {{slots.nA}}"


# ===========================================================================
# G4 渲染验证、版本关联与恢复（-k 'renderer or apply or version_link or restart'）
# ===========================================================================

def _complete_candidate(env, report_id, message, mid, component):
    fake = env["fake"]
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "candidate", "reply": "候选。", "summary": "候选",
        "componentAfter": component})})
    return asyncio.run(env["agent"].handle_message(report_id, "tester", {
        "message": message, "clientMessageId": mid, "targetId": "comp-a"}))


def test_renderer_skipped_is_not_marked_verified(tmp_path, monkeypatch):
    """R8/A4.1：未配置渲染器 → SKIPPED，明确「未验证」状态，不得标成已验证预览。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch, renderer=None)  # 未配置渲染器 → SKIPPED
    env["store"].create_report("rpt-gap-v", "渲染验证", "tester",
                               template_with(component), clock.iso(clock.now()))
    result = _complete_candidate(env, "rpt-gap-v", "改色", "m-v1", {**component, "options": {
        **component["options"], "series": [{**component["options"]["series"][0],
                                            "lineStyle": {"color": "#ff0000"}}]}})
    assert result["status"] == "COMPLETED"
    proposal = result["proposal"]
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    preview = asyncio.run(ws_svc.preview_revision(
        "rpt-gap-v", "tester", proposal["proposalId"], proposal["proposalRevision"]))
    verification = preview.get("verification") or {}
    assert verification.get("status") == "skipped", verification
    assert verification.get("verified") is False, "SKIPPED 不得标成已验证"
    assert preview["trialReceipt"]["render"]["status"] == "SKIPPED"


def test_renderer_rendered_marks_verified(tmp_path, monkeypatch):
    """A4.1：注入真实渲染证据（renderer 替身返回渲染成功）→ verified。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)

    class StubRenderer:
        async def render(self, render_input, expected_input_hash=""):
            return {"status": "ok", "stage": "ok", "renderInputHash": expected_input_hash,
                    "viewport": {"width": 480, "height": 270},
                    "target": {"found": True, "width": 200, "height": 100},
                    "chartCount": 1, "componentCount": 1, "charts": [],
                    "targetErrors": [], "otherComponentErrors": [], "infraErrors": [],
                    "resourceFailures": [], "components": {}, "screenshotRef": "target.png"}

    from app.services.report_agent import build_agent
    ws, guard, agent = build_agent(env["store"], settings=env["settings"],
                                   renderer=StubRenderer())
    agent.swap_model_client(env["fake"])
    env["agent"] = agent
    env["store"].create_report("rpt-gap-v2", "渲染验证2", "tester",
                               template_with(component), clock.iso(clock.now()))
    result = _complete_candidate(env, "rpt-gap-v2", "改色", "m-v2", {**component, "options": {
        **component["options"], "series": [{**component["options"]["series"][0],
                                            "lineStyle": {"color": "#ff0000"}}]}})
    assert result["status"] == "COMPLETED", result.get("failure")
    proposal = result["proposal"]
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    preview = asyncio.run(ws_svc.preview_revision(
        "rpt-gap-v2", "tester", proposal["proposalId"], proposal["proposalRevision"]))
    verification = preview.get("verification") or {}
    assert verification.get("status") == "rendered", verification
    assert verification.get("verified") is True


def test_apply_conflict_idempotent_and_guarded(tmp_path, monkeypatch):
    """A4.2/A7：版本冲突拒绝、重复确认返回原回执、不变量（绑定）不被改。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-gap-apply", "应用守卫", "tester",
                               template_with(component), clock.iso(clock.now()))
    cand = json.loads(json.dumps(component))
    cand["options"]["series"][0]["lineStyle"]["color"] = "#ff0000"
    result = _complete_candidate(env, "rpt-gap-apply", "改色", "m-apply", cand)
    proposal = result["proposal"]
    from app.services.component_workspace import WorkspaceService, ApplyRejected
    ws_svc = WorkspaceService(env["store"])
    # 基线冲突：错误 base_version
    with pytest.raises(ApplyRejected) as exc:
        ws_svc.apply_revision(report_id="rpt-gap-apply", user="tester",
                              proposal_id=proposal["proposalId"],
                              revision=proposal["proposalRevision"],
                              base_version=99, idempotency_key="idem-conflict")
    assert exc.value.code == "BASELINE_CONFLICT"
    receipt = ws_svc.apply_revision(report_id="rpt-gap-apply", user="tester",
                                    proposal_id=proposal["proposalId"],
                                    revision=proposal["proposalRevision"],
                                    base_version=int(proposal["baseVersion"]),
                                    idempotency_key="idem-ok")
    assert receipt["changed"] is True
    receipt2 = ws_svc.apply_revision(report_id="rpt-gap-apply", user="tester",
                                     proposal_id=proposal["proposalId"],
                                     revision=proposal["proposalRevision"],
                                     base_version=int(proposal["baseVersion"]),
                                     idempotency_key="idem-ok")
    assert receipt2 == receipt, "重复确认返回原回执"
    definition = env["store"].get_definition("rpt-gap-apply")
    comp_now = next(c for c in definition["sections"] if c["id"] == "comp-a")
    assert comp_now["dataBindings"] == component["dataBindings"], "不变量（绑定）未被改"


def test_version_link_supply_survives_b_change(tmp_path, monkeypatch):
    """R9/A4.3：A 应用后只改 B 产生 v2 —— 刷新后 A 的确定性数据仍可恢复。"""
    monkeypatch.chdir(tmp_path)
    comp_a = bound_line_component()
    comp_b = {"id": "comp-b", "title": "文本B", "type": "text",
              "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
              "text": {"gap": 8, "overflow": "scroll", "style": {},
                       "blocks": [{"id": "blk-1", "format": "plain",
                                   "content": "{{slots.bData}}", "style": {}}],
                       },
              "dataSlots": [{"id": "bData", "label": "B文本", "description": "",
                             "shape": "text", "valueType": "string", "required": True,
                             "format": "text", "precision": 1, "unit": "", "persisted": False}],
              }
    template = {"title": "AB", "accent": "#4272ff",
                "grid": {"preset": "4x3", "columns": 4, "rows": 3},
                "sections": [comp_a, comp_b]}
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-gap-link", "版本关联", "tester",
                               template, clock.iso(clock.now()))
    # v1→v2：应用 A（带供数）
    cand_a = json.loads(json.dumps(comp_a))
    cand_a["options"]["series"][0]["lineStyle"]["color"] = "#ff0000"
    result_a = _complete_candidate(env, "rpt-gap-link", "改A", "m-link-a", cand_a)
    assert result_a["status"] == "COMPLETED", result_a.get("failure")
    supply_a = json.dumps(result_a["proposal"], ensure_ascii=False)
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    receipt_a = ws_svc.apply_revision(
        report_id="rpt-gap-link", user="tester", proposal_id=result_a["proposal"]["proposalId"],
        revision=result_a["proposal"]["proposalRevision"],
        base_version=int(result_a["proposal"]["baseVersion"]), idempotency_key="idem-link-a")
    assert receipt_a["appliedVersion"] == 2
    # v2→v3：只改 B（确定性脚本候选，改 B 的文本颜色）
    cand_b = json.loads(json.dumps(comp_b))
    cand_b["text"]["blocks"][0]["style"] = {"color": "#4272ff"}
    env["fake"].scripted_turns = [{"content": json.dumps({
        "kind": "candidate", "reply": "B 已改。", "summary": "B 文本颜色",
        "componentAfter": cand_b})}]
    result_b = asyncio.run(env["agent"].handle_message("rpt-gap-link", "tester", {
        "message": "把文本改成蓝色", "clientMessageId": "m-link-b", "targetId": "comp-b"}))
    assert result_b["status"] == "COMPLETED", result_b.get("failure")
    ws_svc.apply_revision(
        report_id="rpt-gap-link", user="tester", proposal_id=result_b["proposal"]["proposalId"],
        revision=result_b["proposal"]["proposalRevision"],
        base_version=int(result_b["proposal"]["baseVersion"]), idempotency_key="idem-link-b")
    # v3 上读回 A 的供数：凭据关联应继承（R9：不能因可变 result_version 丢失）
    supply_now = ws_svc.applied_supply("rpt-gap-link", "comp-a")
    assert supply_now is not None, "v3 上 A 的供数仍可恢复"
    assert supply_now.get("results"), "供数结果在"
    data_identity = supply_now.get("dataIdentity") or supply_now.get("data_identity")
    assert data_identity, "数据身份在"
    # appliedPreviews 同样按继承可读
    previews = ws_svc.applied_previews("rpt-gap-link", "tester")
    assert "comp-a" in previews, "appliedPreviews 继承 A 的凭据"


def test_restart_reopens_migrated_db_safely(tmp_path, monkeypatch):
    """A8：旧库缺增量列时重开可读，重复迁移安全。"""
    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "legacy.db"
    store = Store(str(db_path))
    store.close()
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    # 模拟旧库：删除增量列与凭据关联表
    conn.execute("ALTER TABLE proposal_revisions DROP COLUMN trial_receipt_json")
    conn.execute("ALTER TABLE proposal_revisions DROP COLUMN preview_payload_json")
    conn.execute("DROP TABLE version_component_previews")
    conn.commit()
    conn.close()
    # 第一次重开：迁移补齐
    store2 = Store(str(db_path))
    cols = {row["name"] for row in store2.conn.execute(
        "PRAGMA table_info(proposal_revisions)")}
    assert {"trial_receipt_json", "preview_payload_json"} <= cols, cols
    assert store2.conn.execute(
        "SELECT COUNT(*) FROM version_component_previews").fetchone()[0] == 0
    store2.close()
    # 第二次重开：重复迁移安全
    store3 = Store(str(db_path))
    cols3 = {row["name"] for row in store3.conn.execute(
        "PRAGMA table_info(proposal_revisions)")}
    assert {"trial_receipt_json", "preview_payload_json"} <= cols3
    store3.close()


# ===========================================================================
# G5 工具目录与观察结果（-k 'manifest or observation'）
# ===========================================================================

def test_manifest_matches_model_declarations(tmp_path, monkeypatch):
    """R7/A5：/api/system/manifest 与 ReAct 实际声明同源，且只列两个展示工具。"""
    monkeypatch.chdir(tmp_path)
    from app.tools.component_tools import tool_declarations
    from app.tools.registry import export_manifest
    manifest = export_manifest()
    declared = tool_declarations()
    manifest_names = [t["name"] for t in manifest["tools"]]
    declared_names = [spec["function"]["name"] for spec in declared]
    assert manifest_names == declared_names == ["read_current_component",
                                                "trial_component_change"], \
        f"目录={manifest_names} 声明={declared_names}"
    by_name = {t["name"]: t for t in manifest["tools"]}
    for spec in declared:
        fn = spec["function"]
        entry = by_name[fn["name"]]
        assert entry["description"] == fn["description"]
        assert entry["parameters"] == fn["parameters"], fn["name"]
    assert by_name["read_current_component"]["readOnly"] is True
    assert by_name["trial_component_change"]["readOnly"] is False
    assert by_name["trial_component_change"]["sideEffect"] == "trial_copy_only"
    # 真实应用入口返回同一份
    from tests.api_helpers import build_api
    api = build_api(tmp_path, monkeypatch)
    http = api.client.get("/api/system/manifest")
    assert http.status_code == 200, http.text[:200]
    served = http.json()
    assert [t["name"] for t in served["tools"]] == declared_names
    assert served["tools"][0]["parameters"] == declared[0]["function"]["parameters"]
    api.store.close()


def test_observation_failure_shape(tmp_path, monkeypatch):
    """A1/A5：失败试做的 Observation 有 code 与带路径的具体问题。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    trial = make_trial(template_with(component), renderer=None)
    candidate = json.loads(json.dumps(component))
    candidate["dataBindings"]["targets"][0]["inputId"] = "inp-hacked"
    outcome = asyncio.run(trial.execute(candidate))
    obs = outcome.observation
    assert obs["ok"] is False and obs["code"] == "CANDIDATE_INVALID"
    issues = obs["issues"]
    assert issues and {"stage", "path", "message"} <= set(issues[0]), issues
    assert "dataBindings" in issues[0]["message"]
    assert obs.get("lastValidRevision") is None


def test_observation_success_shape(tmp_path, monkeypatch):
    """A5：成功 Observation 有真实渲染状态、供数身份与依赖影响。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    trial = make_trial(template_with(component), renderer=None)
    candidate = json.loads(json.dumps(component))
    candidate["options"]["series"][0]["lineStyle"]["color"] = "#ff5c5c"
    outcome = asyncio.run(trial.execute(candidate))
    assert outcome.ok
    obs = outcome.observation
    assert obs["ok"] is True and obs["code"] == "TRIAL_OK"
    assert obs["render"]["status"] == "SKIPPED", "未配渲染器时明确 SKIPPED"
    assert obs["supply"]["dataIdentity"], obs["supply"]
    assert isinstance(obs["dependencyImpacts"], list)
    assert obs["proof"]["componentHash"]


def test_observation_candidate_without_tool_same_checks(tmp_path, monkeypatch):
    """A1/A5：模型跳过主动试做直接终答候选——同一校验与绑定对账仍执行。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-gap-obs", "观察", "tester",
                               template_with(component), clock.iso(clock.now()))
    # 直接终答：候选篡改绑定（未调用任何工具）
    bad = json.loads(json.dumps(component))
    bad["dataBindings"]["inputs"][0]["id"] = "inp-hijacked"
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "candidate", "reply": "直接候选。", "summary": "绑定篡改",
        "componentAfter": bad})})
    env["settings"].round_model_budget = 1  # 预算内未修正 → 精确收尾保留拒绝码
    result = asyncio.run(env["agent"].handle_message("rpt-gap-obs", "tester", {
        "message": "改一下", "clientMessageId": "m-obs", "targetId": "comp-a"}))
    assert result["status"] == "FAILED", result
    assert result["failure"]["code"] == "CANDIDATE_INVALID", result["failure"]


# ===========================================================================
# 定向复验（2026-12-11 四节点）
# ===========================================================================

class AlwaysOkRenderer:
    """测试注入的渲染替身：返回成功且回传服务端期望的输入哈希。"""

    async def render(self, render_input, expected_input_hash=""):
        return {"status": "ok", "stage": "ok", "renderInputHash": expected_input_hash,
                "viewport": render_input.get("viewport") or {"width": 480, "height": 270},
                "target": {"found": True, "width": 200, "height": 100},
                "chartCount": 1, "componentCount": 1, "charts": [],
                "targetErrors": [], "otherComponentErrors": [], "infraErrors": [],
                "resourceFailures": [], "components": {}, "screenshotRef": "target.png"}


def test_unverified_apply_blocked(tmp_path, monkeypatch):
    """复验 1：无 renderer（渲染状态 SKIPPED）时从真实 Apply HTTP 接口提交必须拒绝，版本不变。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch, renderer=None)  # 未配置渲染器 → SKIPPED
    env["store"].create_report("rpt-gap-block", "未验证拒绝", "tester",
                               template_with(component), clock.iso(clock.now()))
    cand = json.loads(json.dumps(component))
    cand["options"]["series"][0]["lineStyle"]["color"] = "#00ff00"
    result = _complete_candidate(env, "rpt-gap-block", "改色", "m-block", cand)
    assert result["status"] == "COMPLETED"
    proposal = result["proposal"]
    from fastapi.testclient import TestClient
    from app.main import create_app
    app = create_app(settings=env["settings"], store=env["store"])
    client = TestClient(app, raise_server_exceptions=False)
    try:
        http = client.post(
            f"/api/reports/rpt-gap-block/component/proposals/{proposal['proposalId']}/apply",
            json={"proposalRevision": proposal["proposalRevision"],
                  "baseVersion": int(proposal["baseVersion"]),
                  "idempotencyKey": "idem-block"},
            params={"user": "tester"})
        assert http.status_code == 409, f"应拒绝：{http.status_code} {http.text[:200]}"
        body = http.json()
        detail = body.get("detail") if isinstance(body.get("detail"), dict) else body
        assert detail.get("code") == "RENDER_NOT_VERIFIED", body
    finally:
        pass
    assert env["store"].get_report("rpt-gap-block")["current_version"] == 1, "版本不变"
    assert env["store"].get_proposal(proposal["proposalId"])["status"] == "WAITING_CONFIRMATION", \
        "草案仍待确认（未被应用）"


def test_binding_null_and_semantic_change(tmp_path, monkeypatch):
    """复验 2：省略=继承；显式置空、删除带绑定子项、同 ID 槽位语义漂移分别验证。"""
    monkeypatch.chdir(tmp_path)
    from app.services.component_contract import (
        IMPACT_PRESERVED, IMPACT_REQUIRES_REBIND,
        binding_impacts, inherit_bindings, validate_component_changes,
    )

    # (a) 省略 → 服务端继承，绑定完整
    component = bound_line_component()
    trial = make_trial(template_with(component), renderer=None)
    candidate = json.loads(json.dumps(component))
    candidate.pop("dataBindings")
    outcome = asyncio.run(trial.execute(candidate))
    assert outcome.ok, [i.message for i in outcome.issues]
    current = trial.trial.get_current_component()
    assert current.get("dataBindings") == component["dataBindings"], "省略字段被继承"

    # (b) 显式置空（null 与空 targets）→ 拒绝且不得静默继承成"合法"
    for null_value in (None, {"version": 2, "inputs": [], "targets": []}):
        trial_b = make_trial(template_with(component), renderer=None)
        cand_b = json.loads(json.dumps(component))
        cand_b["dataBindings"] = null_value
        outcome_b = asyncio.run(trial_b.execute(cand_b))
        assert not outcome_b.ok, f"显式置空 {null_value!r} 必须拒绝"
        assert outcome_b.code == "CANDIDATE_INVALID"

    # (c) 删除带绑定的子项 → 拒绝（不得默默丢掉其查询）
    child = {"id": "c-1", "title": "子趋势", "type": "line", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
             "dataSlots": [temp_slot()],
             "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                                 "targetType": "line"}],
             "dataBindings": component["dataBindings"],
             "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                         "series": [{"type": "line", "data": [1]}]}}
    nested = {"id": "comp-n", "title": "组合", "type": "custom", "layout": {"x": 0, "y": 1, "w": 2, "h": 1},
              "custom": {"grid": {"columns": 2, "rows": 1}, "items": [child]}}
    trial_c = make_trial(template_with(nested), target_id="comp-n", renderer=None)
    cand_c = json.loads(json.dumps(nested))
    cand_c["custom"]["items"] = []  # 删除带绑定子项
    outcome_c = asyncio.run(trial_c.execute(cand_c))
    assert not outcome_c.ok, "删除带绑定子项必须拒绝"
    assert any("c-1" in i.message or "绑定" in i.message for i in outcome_c.issues), \
        [i.message for i in outcome_c.issues]

    # (d) 同 ID 槽位 semanticKey 均温→最高温：拒绝发布，影响为 REQUIRES_REBIND，不得 PRESERVED
    semantic = bound_line_component()
    semantic["dataSlots"][0]["semanticKey"] = "temp.avg"
    trial_d = make_trial(template_with(semantic), renderer=None)
    cand_d = json.loads(json.dumps(semantic))
    cand_d["dataSlots"][0]["semanticKey"] = "temp.max"
    before_d = normalize_component(semantic)
    after_d = normalize_component(cand_d)
    impacts_d = binding_impacts(before_d, after_d)
    assert not any(i["kind"] == IMPACT_PRESERVED and i.get("slotId") == "temperatureTrend"
                   for i in impacts_d), impacts_d
    assert any(i["kind"] == IMPACT_REQUIRES_REBIND and i.get("slotId") == "temperatureTrend"
               for i in impacts_d), impacts_d
    errors_d, _ = validate_component_changes(before_d, after_d)
    assert errors_d, "同 ID 槽位语义变化必须拒绝发布"
    assert any("语义" in e or "semantic" in e for e in errors_d), errors_d
    outcome_d = asyncio.run(trial_d.execute(cand_d))
    assert not outcome_d.ok, "语义漂移候选必须拒绝"


def test_applied_cross_midnight_keeps_window(tmp_path, monkeypatch):
    """复验 4：应用后跨午夜只改颜色——沿用已固定绝对窗口与逐项值；不同 window 不复用。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-gap-mid", "跨午夜", "tester",
                               template_with(component), clock.iso(clock.now()))
    cand = json.loads(json.dumps(component))
    cand["title"] = "温度趋势图"  # 建立基线（有实质变化 → 增版并固化供数窗口）
    result = _complete_candidate(env, "rpt-gap-mid", "建立基线", "m-mid-0", cand)
    assert result["status"] == "COMPLETED", result.get("failure")
    proposal = result["proposal"]
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    receipt = ws_svc.apply_revision(
        report_id="rpt-gap-mid", user="tester", proposal_id=proposal["proposalId"],
        revision=proposal["proposalRevision"], base_version=int(proposal["baseVersion"]),
        idempotency_key="idem-mid")
    assert receipt["changed"] is True
    baseline_window = receipt and None
    revision_row = env["store"].get_revision(proposal["proposalId"], proposal["proposalRevision"])
    fixed_window = revision_row["trial_receipt"]["supplyIdentity"]["window"]
    # 断言调整（关卡 C.1）：该槽位已有绑定 → 供数来自绑定离线查询，窗口为
    # 绑定查询的固定参照窗（2026-12-06→12-07），与展示候选的模拟窗口解耦。
    assert fixed_window["start"] == "2026-12-06 00:00:00", fixed_window
    assert fixed_window.get("catalogId") == "numeric-aggr", fixed_window

    # 跨午夜：固定时钟推进到 12-12 01:00，通过真实聊天入口只改颜色
    clock.set_fixed(datetime(2026, 12, 12, 1, 0, 0, tzinfo=timezone(timedelta(hours=8))))
    try:
        cand2 = json.loads(json.dumps(component))
        cand2["options"]["series"][0]["lineStyle"]["color"] = "#ff0000"
        result2 = _complete_candidate(env, "rpt-gap-mid", "只改颜色", "m-mid-1", cand2)
        assert result2["status"] == "COMPLETED", result2.get("failure")
        rev2 = env["store"].get_revision(result2["proposal"]["proposalId"],
                                         result2["proposal"]["proposalRevision"])
        win2 = rev2["trial_receipt"]["supplyIdentity"]["window"]
        assert win2 == fixed_window, f"跨午夜续修应沿用已固定窗口：{win2} != {fixed_window}"
        supply2 = env["store"].get_supply(rev2["supply_id"])
        supply1 = env["store"].get_supply(revision_row["supply_id"])
        assert supply2["results"] == supply1["results"], "逐项值一致"
        assert supply2["results"]["temperatureTrend"].get("source") == "bound", \
            "绑定槽位结果来源为 bound"
        assert len(supply1["results"]["temperatureTrend"].get("rows") or []) == 20

        # 试做与最终候选 supply.window 不同时不得复用旧结果（关卡 C.1：模拟
        # 窗只影响未绑定槽位；绑定槽位窗口随绑定固定，显式模拟窗不改变其数据）
        assert rev2["trial_receipt"]["supplyIdentity"]["window"] == fixed_window, \
            "绑定槽位窗口随绑定固定"
        mock_comp = {"id": "comp-x", "title": "模拟对照", "type": "line",
                     "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                     "dataSlots": [temp_slot("mockData", shape="line")],
                     "slotReferences": [{"path": [], "slot": "chart",
                                         "slotId": "mockData", "targetType": "line"}]}
        trial_x = make_trial(template_with(mock_comp), target_id="comp-x", renderer=None)
        first = asyncio.run(trial_x.execute(mock_comp))
        assert first.ok
        shifted = {"start": "2026-12-01T00:00:00+08:00", "end": "2026-12-03T00:00:00+08:00"}
        assert trial_x.reuse_if_same(mock_comp, {"window": shifted}) is None, \
            "不同 window 的候选不得复用旧试做结果"
        second = asyncio.run(trial_x.execute(mock_comp, {"window": shifted}))
        assert second.ok
        assert second.supply["window"]["start"] == shifted["start"], "显式不同窗口必须重新供数"
        assert second.supply["results"] != first.supply["results"], "不同窗口不得复用旧结果"
    finally:
        clock.set_fixed(FIXED_NOW)


def test_preview_does_not_mutate_canvas_supply(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")  # 夹具自足（20261220 E2）：先于 app.main 导入（模块级 create_app 读环境）
    """复验 3（真实 Chrome）：预览打开后关闭不污染画布供数；应用后与已验证预览一致。

    pytest 外壳在本进程内启动隔离 uvicorn（动态端口、临时库、同源渲染地址），
    然后以 subprocess 运行 Node/Playwright 驱动
    ``frontend/验证/gap-preview-mutation-driver.cjs``（真实 Chrome 全页面流程）。
    """
    import socket
    import subprocess
    import threading
    import time
    import urllib.request
    from pathlib import Path

    import uvicorn

    from app.config import Settings
    from app.main import create_app
    from app.storage.sqlite_store import Store

    def free_port() -> int:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    port = free_port()
    settings = Settings()
    settings.session_db_path = tmp_path / "preview-mutate.db"
    settings.log_dir = tmp_path / "logs"
    settings.render_artifact_dir = tmp_path / "render"
    settings.render_base_url = f"http://127.0.0.1:{port}"
    settings.test_support = True
    settings.agent_impl = "fake"
    store = Store(settings.session_db_path)
    app = create_app(settings=settings, store=store)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error", access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/info", timeout=2):
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    else:
        pytest.fail("隔离预览服务未能启动")
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    driver = Path(__file__).resolve().parents[2] / "frontend" / "验证" / "gap-preview-mutation-driver.cjs"
    node_modules = Path(__file__).resolve().parents[2] / "frontend" / "node_modules"
    env_extra = f"{node_modules.parent}:{node_modules}" if node_modules.exists() else ""
    try:
        proc = subprocess.run(
            ["node", str(driver), f"http://127.0.0.1:{port}/", str(evidence_dir)],
            capture_output=True, text=True, timeout=180,
            env={**os.environ, "NODE_PATH": env_extra} if env_extra else os.environ,
            cwd=str(Path(__file__).resolve().parents[2] / "frontend"),
        )
        print(f"\n[复验3 实际浏览器命令] node {driver.name} http://127.0.0.1:{port}/ {evidence_dir}")
        print(f"[退出码] {proc.returncode}")
        if proc.stderr:
            print("[驱动 stderr 尾部]\n" + proc.stderr[-1200:])
        assert proc.returncode == 0, f"浏览器驱动失败：{proc.stdout[-800:]}"
        assert "预览不污染" in proc.stdout or '"ok":true' in proc.stdout
    finally:
        server.should_exit = True
        store.close()


# ===========================================================================
# 复审修复回归（P1-1~P1-4，2026-12-11 第二轮定向复验）
# ===========================================================================

def test_rejects_new_child_binding(tmp_path, monkeypatch):
    """P1-4：新增子项携带绑定、原无绑定子项候选带上绑定——试做入口均拒绝；
    省略既有绑定仍继承。"""
    monkeypatch.chdir(tmp_path)
    # 场景 a：候选新增一个带 dataBindings 的子项
    nested = {"id": "comp-n", "title": "组合", "type": "custom", "layout": {"x": 0, "y": 1, "w": 2, "h": 1},
              "custom": {"grid": {"columns": 2, "rows": 1}, "items": [
                  {"id": "c-1", "title": "子图", "type": "line", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                   "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                               "series": [{"type": "line", "data": [1]}]}}]}}
    trial_a = make_trial(template_with(nested), target_id="comp-n", renderer=None)
    cand_a = json.loads(json.dumps(nested))
    cand_a["custom"]["items"].append({
        "id": "c-new", "title": "新子项", "type": "line", "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
        "dataSlots": [temp_slot()],
        "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                            "targetType": "line"}],
        "dataBindings": {"version": 2,
                         "inputs": [{"id": "inp-new", "catalogId": "numeric-aggr",
                                     "query": {"scenario": "normal"}}],
                         "targets": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                                      "targetType": "line", "inputId": "inp-new",
                                      "mapping": {"category": "time", "value": "value", "x": "time", "y": "value", "size": "", "source": "time", "target": "", "series": "objectName", "unit": "", "reducer": "first", "columns": ["objectId", "objectName", "status", "time", "name", "code", "value", "unit", "v", "xMax", "n", "f", "l", "d", "t"], "template": "{{value}}"}}]},
        "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                    "series": [{"type": "line", "data": [2]}]}})
    outcome_a = asyncio.run(trial_a.execute(cand_a))
    assert not outcome_a.ok, "新增子项携带绑定必须拒绝"
    assert outcome_a.code == "CANDIDATE_INVALID"
    assert any("c-new" in i.message for i in outcome_a.issues), [i.message for i in outcome_a.issues]

    # 场景 b：原无 dataBindings 的既有子项在候选里带上绑定
    trial_b = make_trial(template_with(nested), target_id="comp-n", renderer=None)
    cand_b = json.loads(json.dumps(nested))
    cand_b["custom"]["items"][0]["dataBindings"] = {
        "version": 2,
        "inputs": [{"id": "inp-add", "catalogId": "numeric-aggr", "query": {"scenario": "normal"}}],
        "targets": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                     "targetType": "line", "inputId": "inp-add",
                     "mapping": {"category": "time", "value": "value", "x": "time", "y": "value", "size": "", "source": "time", "target": "", "series": "objectName", "unit": "", "reducer": "first", "columns": ["objectId", "objectName", "status", "time", "name", "code", "value", "unit", "v", "xMax", "n", "f", "l", "d", "t"], "template": "{{value}}"}}]}
    outcome_b = asyncio.run(trial_b.execute(cand_b))
    assert not outcome_b.ok, "原无绑定子项候选携带绑定必须拒绝"
    assert any("c-1" in i.message for i in outcome_b.issues), [i.message for i in outcome_b.issues]

    # 省略既有绑定的继承行为保持：根组件省略 → 继承完整
    component = bound_line_component()
    trial_c = make_trial(template_with(component), renderer=None)
    cand_c = json.loads(json.dumps(component))
    cand_c.pop("dataBindings")
    outcome_c = asyncio.run(trial_c.execute(cand_c))
    assert outcome_c.ok, [i.message for i in outcome_c.issues]
    assert trial_c.trial.get_current_component().get("dataBindings") == component["dataBindings"]


def _complete_candidate(env, report_id, message, mid, component):
    fake = env["fake"]
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "candidate", "reply": "候选。", "summary": "候选",
        "componentAfter": component})})
    return asyncio.run(env["agent"].handle_message(report_id, "tester", {
        "message": message, "clientMessageId": mid, "targetId": "comp-a"}))


def test_renderer_skipped_is_not_marked_verified(tmp_path, monkeypatch):
    """R8/A4.1：未配置渲染器 → SKIPPED，明确「未验证」状态，不得标成已验证预览。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch, renderer=None)  # 未配置渲染器 → SKIPPED
    env["store"].create_report("rpt-gap-v", "渲染验证", "tester",
                               template_with(component), clock.iso(clock.now()))
    result = _complete_candidate(env, "rpt-gap-v", "改色", "m-v1", {**component, "options": {
        **component["options"], "series": [{**component["options"]["series"][0],
                                            "lineStyle": {"color": "#ff0000"}}]}})
    assert result["status"] == "COMPLETED"
    proposal = result["proposal"]
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    preview = asyncio.run(ws_svc.preview_revision(
        "rpt-gap-v", "tester", proposal["proposalId"], proposal["proposalRevision"]))
    verification = preview.get("verification") or {}
    assert verification.get("status") == "skipped", verification
    assert verification.get("verified") is False, "SKIPPED 不得标成已验证"
    assert preview["trialReceipt"]["render"]["status"] == "SKIPPED"


def test_renderer_rendered_marks_verified(tmp_path, monkeypatch):
    """A4.1：注入真实渲染证据（renderer 替身返回渲染成功）→ verified。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)

    class StubRenderer:
        async def render(self, render_input, expected_input_hash=""):
            return {"status": "ok", "stage": "ok", "renderInputHash": expected_input_hash,
                    "viewport": {"width": 480, "height": 270},
                    "target": {"found": True, "width": 200, "height": 100},
                    "chartCount": 1, "componentCount": 1, "charts": [],
                    "targetErrors": [], "otherComponentErrors": [], "infraErrors": [],
                    "resourceFailures": [], "components": {}, "screenshotRef": "target.png"}

    from app.services.report_agent import build_agent
    ws, guard, agent = build_agent(env["store"], settings=env["settings"],
                                   renderer=StubRenderer())
    agent.swap_model_client(env["fake"])
    env["agent"] = agent
    env["store"].create_report("rpt-gap-v2", "渲染验证2", "tester",
                               template_with(component), clock.iso(clock.now()))
    result = _complete_candidate(env, "rpt-gap-v2", "改色", "m-v2", {**component, "options": {
        **component["options"], "series": [{**component["options"]["series"][0],
                                            "lineStyle": {"color": "#ff0000"}}]}})
    assert result["status"] == "COMPLETED", result.get("failure")
    proposal = result["proposal"]
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    preview = asyncio.run(ws_svc.preview_revision(
        "rpt-gap-v2", "tester", proposal["proposalId"], proposal["proposalRevision"]))
    verification = preview.get("verification") or {}
    assert verification.get("status") == "rendered", verification
    assert verification.get("verified") is True


def test_apply_conflict_idempotent_and_guarded(tmp_path, monkeypatch):
    """A4.2/A7：版本冲突拒绝、重复确认返回原回执、不变量（绑定）不被改。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-gap-apply", "应用守卫", "tester",
                               template_with(component), clock.iso(clock.now()))
    cand = json.loads(json.dumps(component))
    cand["options"]["series"][0]["lineStyle"]["color"] = "#ff0000"
    result = _complete_candidate(env, "rpt-gap-apply", "改色", "m-apply", cand)
    proposal = result["proposal"]
    from app.services.component_workspace import WorkspaceService, ApplyRejected
    ws_svc = WorkspaceService(env["store"])
    # 基线冲突：错误 base_version
    with pytest.raises(ApplyRejected) as exc:
        ws_svc.apply_revision(report_id="rpt-gap-apply", user="tester",
                              proposal_id=proposal["proposalId"],
                              revision=proposal["proposalRevision"],
                              base_version=99, idempotency_key="idem-conflict")
    assert exc.value.code == "BASELINE_CONFLICT"
    receipt = ws_svc.apply_revision(report_id="rpt-gap-apply", user="tester",
                                    proposal_id=proposal["proposalId"],
                                    revision=proposal["proposalRevision"],
                                    base_version=int(proposal["baseVersion"]),
                                    idempotency_key="idem-ok")
    assert receipt["changed"] is True
    receipt2 = ws_svc.apply_revision(report_id="rpt-gap-apply", user="tester",
                                     proposal_id=proposal["proposalId"],
                                     revision=proposal["proposalRevision"],
                                     base_version=int(proposal["baseVersion"]),
                                     idempotency_key="idem-ok")
    assert receipt2 == receipt, "重复确认返回原回执"
    definition = env["store"].get_definition("rpt-gap-apply")
    comp_now = next(c for c in definition["sections"] if c["id"] == "comp-a")
    assert comp_now["dataBindings"] == component["dataBindings"], "不变量（绑定）未被改"


def test_version_link_supply_survives_b_change(tmp_path, monkeypatch):
    """R9/A4.3：A 应用后只改 B 产生 v2 —— 刷新后 A 的确定性数据仍可恢复。"""
    monkeypatch.chdir(tmp_path)
    comp_a = bound_line_component()
    comp_b = {"id": "comp-b", "title": "文本B", "type": "text",
              "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
              "text": {"gap": 8, "overflow": "scroll", "style": {},
                       "blocks": [{"id": "blk-1", "format": "plain",
                                   "content": "{{slots.bData}}", "style": {}}],
                       },
              "dataSlots": [{"id": "bData", "label": "B文本", "description": "",
                             "shape": "text", "valueType": "string", "required": True,
                             "format": "text", "precision": 1, "unit": "", "persisted": False}],
              }
    template = {"title": "AB", "accent": "#4272ff",
                "grid": {"preset": "4x3", "columns": 4, "rows": 3},
                "sections": [comp_a, comp_b]}
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-gap-link", "版本关联", "tester",
                               template, clock.iso(clock.now()))
    # v1→v2：应用 A（带供数）
    cand_a = json.loads(json.dumps(comp_a))
    cand_a["options"]["series"][0]["lineStyle"]["color"] = "#ff0000"
    result_a = _complete_candidate(env, "rpt-gap-link", "改A", "m-link-a", cand_a)
    assert result_a["status"] == "COMPLETED", result_a.get("failure")
    supply_a = json.dumps(result_a["proposal"], ensure_ascii=False)
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    receipt_a = ws_svc.apply_revision(
        report_id="rpt-gap-link", user="tester", proposal_id=result_a["proposal"]["proposalId"],
        revision=result_a["proposal"]["proposalRevision"],
        base_version=int(result_a["proposal"]["baseVersion"]), idempotency_key="idem-link-a")
    assert receipt_a["appliedVersion"] == 2
    # v2→v3：只改 B（确定性脚本候选，改 B 的文本颜色）
    cand_b = json.loads(json.dumps(comp_b))
    cand_b["text"]["blocks"][0]["style"] = {"color": "#4272ff"}
    env["fake"].scripted_turns = [{"content": json.dumps({
        "kind": "candidate", "reply": "B 已改。", "summary": "B 文本颜色",
        "componentAfter": cand_b})}]
    result_b = asyncio.run(env["agent"].handle_message("rpt-gap-link", "tester", {
        "message": "把文本改成蓝色", "clientMessageId": "m-link-b", "targetId": "comp-b"}))
    assert result_b["status"] == "COMPLETED", result_b.get("failure")
    ws_svc.apply_revision(
        report_id="rpt-gap-link", user="tester", proposal_id=result_b["proposal"]["proposalId"],
        revision=result_b["proposal"]["proposalRevision"],
        base_version=int(result_b["proposal"]["baseVersion"]), idempotency_key="idem-link-b")
    # v3 上读回 A 的供数：凭据关联应继承（R9：不能因可变 result_version 丢失）
    supply_now = ws_svc.applied_supply("rpt-gap-link", "comp-a")
    assert supply_now is not None, "v3 上 A 的供数仍可恢复"
    assert supply_now.get("results"), "供数结果在"
    data_identity = supply_now.get("dataIdentity") or supply_now.get("data_identity")
    assert data_identity, "数据身份在"
    # appliedPreviews 同样按继承可读
    previews = ws_svc.applied_previews("rpt-gap-link", "tester")
    assert "comp-a" in previews, "appliedPreviews 继承 A 的凭据"


def test_restart_reopens_migrated_db_safely(tmp_path, monkeypatch):
    """A8：旧库缺增量列时重开可读，重复迁移安全。"""
    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "legacy.db"
    store = Store(str(db_path))
    store.close()
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    # 模拟旧库：删除增量列与凭据关联表
    conn.execute("ALTER TABLE proposal_revisions DROP COLUMN trial_receipt_json")
    conn.execute("ALTER TABLE proposal_revisions DROP COLUMN preview_payload_json")
    conn.execute("DROP TABLE version_component_previews")
    conn.commit()
    conn.close()
    # 第一次重开：迁移补齐
    store2 = Store(str(db_path))
    cols = {row["name"] for row in store2.conn.execute(
        "PRAGMA table_info(proposal_revisions)")}
    assert {"trial_receipt_json", "preview_payload_json"} <= cols, cols
    assert store2.conn.execute(
        "SELECT COUNT(*) FROM version_component_previews").fetchone()[0] == 0
    store2.close()
    # 第二次重开：重复迁移安全
    store3 = Store(str(db_path))
    cols3 = {row["name"] for row in store3.conn.execute(
        "PRAGMA table_info(proposal_revisions)")}
    assert {"trial_receipt_json", "preview_payload_json"} <= cols3
    store3.close()


# ===========================================================================
# G5 工具目录与观察结果（-k 'manifest or observation'）
# ===========================================================================

def test_manifest_matches_model_declarations(tmp_path, monkeypatch):
    """R7/A5：/api/system/manifest 与 ReAct 实际声明同源，且只列两个展示工具。"""
    monkeypatch.chdir(tmp_path)
    from app.tools.component_tools import tool_declarations
    from app.tools.registry import export_manifest
    manifest = export_manifest()
    declared = tool_declarations()
    manifest_names = [t["name"] for t in manifest["tools"]]
    declared_names = [spec["function"]["name"] for spec in declared]
    assert manifest_names == declared_names == ["read_current_component",
                                                "trial_component_change"], \
        f"目录={manifest_names} 声明={declared_names}"
    by_name = {t["name"]: t for t in manifest["tools"]}
    for spec in declared:
        fn = spec["function"]
        entry = by_name[fn["name"]]
        assert entry["description"] == fn["description"]
        assert entry["parameters"] == fn["parameters"], fn["name"]
    assert by_name["read_current_component"]["readOnly"] is True
    assert by_name["trial_component_change"]["readOnly"] is False
    assert by_name["trial_component_change"]["sideEffect"] == "trial_copy_only"
    # 真实应用入口返回同一份
    from tests.api_helpers import build_api
    api = build_api(tmp_path, monkeypatch)
    http = api.client.get("/api/system/manifest")
    assert http.status_code == 200, http.text[:200]
    served = http.json()
    assert [t["name"] for t in served["tools"]] == declared_names
    assert served["tools"][0]["parameters"] == declared[0]["function"]["parameters"]
    api.store.close()


def test_observation_failure_shape(tmp_path, monkeypatch):
    """A1/A5：失败试做的 Observation 有 code 与带路径的具体问题。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    trial = make_trial(template_with(component), renderer=None)
    candidate = json.loads(json.dumps(component))
    candidate["dataBindings"]["targets"][0]["inputId"] = "inp-hacked"
    outcome = asyncio.run(trial.execute(candidate))
    obs = outcome.observation
    assert obs["ok"] is False and obs["code"] == "CANDIDATE_INVALID"
    issues = obs["issues"]
    assert issues and {"stage", "path", "message"} <= set(issues[0]), issues
    assert "dataBindings" in issues[0]["message"]
    assert obs.get("lastValidRevision") is None


def test_observation_success_shape(tmp_path, monkeypatch):
    """A5：成功 Observation 有真实渲染状态、供数身份与依赖影响。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    trial = make_trial(template_with(component), renderer=None)
    candidate = json.loads(json.dumps(component))
    candidate["options"]["series"][0]["lineStyle"]["color"] = "#ff5c5c"
    outcome = asyncio.run(trial.execute(candidate))
    assert outcome.ok
    obs = outcome.observation
    assert obs["ok"] is True and obs["code"] == "TRIAL_OK"
    assert obs["render"]["status"] == "SKIPPED", "未配渲染器时明确 SKIPPED"
    assert obs["supply"]["dataIdentity"], obs["supply"]
    assert isinstance(obs["dependencyImpacts"], list)
    assert obs["proof"]["componentHash"]


def test_observation_candidate_without_tool_same_checks(tmp_path, monkeypatch):
    """A1/A5：模型跳过主动试做直接终答候选——同一校验与绑定对账仍执行。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-gap-obs", "观察", "tester",
                               template_with(component), clock.iso(clock.now()))
    # 直接终答：候选篡改绑定（未调用任何工具）
    bad = json.loads(json.dumps(component))
    bad["dataBindings"]["inputs"][0]["id"] = "inp-hijacked"
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "candidate", "reply": "直接候选。", "summary": "绑定篡改",
        "componentAfter": bad})})
    env["settings"].round_model_budget = 1  # 预算内未修正 → 精确收尾保留拒绝码
    result = asyncio.run(env["agent"].handle_message("rpt-gap-obs", "tester", {
        "message": "改一下", "clientMessageId": "m-obs", "targetId": "comp-a"}))
    assert result["status"] == "FAILED", result
    assert result["failure"]["code"] == "CANDIDATE_INVALID", result["failure"]


# ===========================================================================
# 定向复验（2026-12-11 四节点）
# ===========================================================================

class AlwaysOkRenderer:
    """测试注入的渲染替身：返回成功且回传服务端期望的输入哈希。"""

    async def render(self, render_input, expected_input_hash=""):
        return {"status": "ok", "stage": "ok", "renderInputHash": expected_input_hash,
                "viewport": render_input.get("viewport") or {"width": 480, "height": 270},
                "target": {"found": True, "width": 200, "height": 100},
                "chartCount": 1, "componentCount": 1, "charts": [],
                "targetErrors": [], "otherComponentErrors": [], "infraErrors": [],
                "resourceFailures": [], "components": {}, "screenshotRef": "target.png"}


def test_unverified_apply_blocked(tmp_path, monkeypatch):
    """复验 1：无 renderer（渲染状态 SKIPPED）时从真实 Apply HTTP 接口提交必须拒绝，版本不变。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch, renderer=None)  # 未配置渲染器 → SKIPPED
    env["store"].create_report("rpt-gap-block", "未验证拒绝", "tester",
                               template_with(component), clock.iso(clock.now()))
    cand = json.loads(json.dumps(component))
    cand["options"]["series"][0]["lineStyle"]["color"] = "#00ff00"
    result = _complete_candidate(env, "rpt-gap-block", "改色", "m-block", cand)
    assert result["status"] == "COMPLETED"
    proposal = result["proposal"]
    from fastapi.testclient import TestClient
    from app.main import create_app
    app = create_app(settings=env["settings"], store=env["store"])
    client = TestClient(app, raise_server_exceptions=False)
    try:
        http = client.post(
            f"/api/reports/rpt-gap-block/component/proposals/{proposal['proposalId']}/apply",
            json={"proposalRevision": proposal["proposalRevision"],
                  "baseVersion": int(proposal["baseVersion"]),
                  "idempotencyKey": "idem-block"},
            params={"user": "tester"})
        assert http.status_code == 409, f"应拒绝：{http.status_code} {http.text[:200]}"
        body = http.json()
        detail = body.get("detail") if isinstance(body.get("detail"), dict) else body
        assert detail.get("code") == "RENDER_NOT_VERIFIED", body
    finally:
        pass
    assert env["store"].get_report("rpt-gap-block")["current_version"] == 1, "版本不变"
    assert env["store"].get_proposal(proposal["proposalId"])["status"] == "WAITING_CONFIRMATION", \
        "草案仍待确认（未被应用）"


def test_binding_null_and_semantic_change(tmp_path, monkeypatch):
    """复验 2：省略=继承；显式置空、删除带绑定子项、同 ID 槽位语义漂移分别验证。"""
    monkeypatch.chdir(tmp_path)
    from app.services.component_contract import (
        IMPACT_PRESERVED, IMPACT_REQUIRES_REBIND,
        binding_impacts, inherit_bindings, validate_component_changes,
    )

    # (a) 省略 → 服务端继承，绑定完整
    component = bound_line_component()
    trial = make_trial(template_with(component), renderer=None)
    candidate = json.loads(json.dumps(component))
    candidate.pop("dataBindings")
    outcome = asyncio.run(trial.execute(candidate))
    assert outcome.ok, [i.message for i in outcome.issues]
    current = trial.trial.get_current_component()
    assert current.get("dataBindings") == component["dataBindings"], "省略字段被继承"

    # (b) 显式置空（null 与空 targets）→ 拒绝且不得静默继承成"合法"
    for null_value in (None, {"version": 2, "inputs": [], "targets": []}):
        trial_b = make_trial(template_with(component), renderer=None)
        cand_b = json.loads(json.dumps(component))
        cand_b["dataBindings"] = null_value
        outcome_b = asyncio.run(trial_b.execute(cand_b))
        assert not outcome_b.ok, f"显式置空 {null_value!r} 必须拒绝"
        assert outcome_b.code == "CANDIDATE_INVALID"

    # (c) 删除带绑定的子项 → 拒绝（不得默默丢掉其查询）
    child = {"id": "c-1", "title": "子趋势", "type": "line", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
             "dataSlots": [temp_slot()],
             "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                                 "targetType": "line"}],
             "dataBindings": component["dataBindings"],
             "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                         "series": [{"type": "line", "data": [1]}]}}
    nested = {"id": "comp-n", "title": "组合", "type": "custom", "layout": {"x": 0, "y": 1, "w": 2, "h": 1},
              "custom": {"grid": {"columns": 2, "rows": 1}, "items": [child]}}
    trial_c = make_trial(template_with(nested), target_id="comp-n", renderer=None)
    cand_c = json.loads(json.dumps(nested))
    cand_c["custom"]["items"] = []  # 删除带绑定子项
    outcome_c = asyncio.run(trial_c.execute(cand_c))
    assert not outcome_c.ok, "删除带绑定子项必须拒绝"
    assert any("c-1" in i.message or "绑定" in i.message for i in outcome_c.issues), \
        [i.message for i in outcome_c.issues]

    # (d) 同 ID 槽位 semanticKey 均温→最高温：拒绝发布，影响为 REQUIRES_REBIND，不得 PRESERVED
    semantic = bound_line_component()
    semantic["dataSlots"][0]["semanticKey"] = "temp.avg"
    trial_d = make_trial(template_with(semantic), renderer=None)
    cand_d = json.loads(json.dumps(semantic))
    cand_d["dataSlots"][0]["semanticKey"] = "temp.max"
    before_d = normalize_component(semantic)
    after_d = normalize_component(cand_d)
    impacts_d = binding_impacts(before_d, after_d)
    assert not any(i["kind"] == IMPACT_PRESERVED and i.get("slotId") == "temperatureTrend"
                   for i in impacts_d), impacts_d
    assert any(i["kind"] == IMPACT_REQUIRES_REBIND and i.get("slotId") == "temperatureTrend"
               for i in impacts_d), impacts_d
    errors_d, _ = validate_component_changes(before_d, after_d)
    assert errors_d, "同 ID 槽位语义变化必须拒绝发布"
    assert any("语义" in e or "semantic" in e for e in errors_d), errors_d
    outcome_d = asyncio.run(trial_d.execute(cand_d))
    assert not outcome_d.ok, "语义漂移候选必须拒绝"


def test_applied_cross_midnight_keeps_window(tmp_path, monkeypatch):
    """复验 4：应用后跨午夜只改颜色——沿用已固定绝对窗口与逐项值；不同 window 不复用。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-gap-mid", "跨午夜", "tester",
                               template_with(component), clock.iso(clock.now()))
    cand = json.loads(json.dumps(component))
    cand["title"] = "温度趋势图"  # 建立基线（有实质变化 → 增版并固化供数窗口）
    result = _complete_candidate(env, "rpt-gap-mid", "建立基线", "m-mid-0", cand)
    assert result["status"] == "COMPLETED", result.get("failure")
    proposal = result["proposal"]
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    receipt = ws_svc.apply_revision(
        report_id="rpt-gap-mid", user="tester", proposal_id=proposal["proposalId"],
        revision=proposal["proposalRevision"], base_version=int(proposal["baseVersion"]),
        idempotency_key="idem-mid")
    assert receipt["changed"] is True
    baseline_window = receipt and None
    revision_row = env["store"].get_revision(proposal["proposalId"], proposal["proposalRevision"])
    fixed_window = revision_row["trial_receipt"]["supplyIdentity"]["window"]
    # 断言调整（关卡 C.1）：该槽位已有绑定 → 供数来自绑定离线查询，窗口为
    # 绑定查询的固定参照窗（2026-12-06→12-07），与展示候选的模拟窗口解耦。
    assert fixed_window["start"] == "2026-12-06 00:00:00", fixed_window
    assert fixed_window.get("catalogId") == "numeric-aggr", fixed_window

    # 跨午夜：固定时钟推进到 12-12 01:00，通过真实聊天入口只改颜色
    clock.set_fixed(datetime(2026, 12, 12, 1, 0, 0, tzinfo=timezone(timedelta(hours=8))))
    try:
        cand2 = json.loads(json.dumps(component))
        cand2["options"]["series"][0]["lineStyle"]["color"] = "#ff0000"
        result2 = _complete_candidate(env, "rpt-gap-mid", "只改颜色", "m-mid-1", cand2)
        assert result2["status"] == "COMPLETED", result2.get("failure")
        rev2 = env["store"].get_revision(result2["proposal"]["proposalId"],
                                         result2["proposal"]["proposalRevision"])
        win2 = rev2["trial_receipt"]["supplyIdentity"]["window"]
        assert win2 == fixed_window, f"跨午夜续修应沿用已固定窗口：{win2} != {fixed_window}"
        supply2 = env["store"].get_supply(rev2["supply_id"])
        supply1 = env["store"].get_supply(revision_row["supply_id"])
        assert supply2["results"] == supply1["results"], "逐项值一致"
        assert supply2["results"]["temperatureTrend"].get("source") == "bound", \
            "绑定槽位结果来源为 bound"
        assert len(supply1["results"]["temperatureTrend"].get("rows") or []) == 20

        # 试做与最终候选 supply.window 不同时不得复用旧结果（关卡 C.1：模拟
        # 窗只影响未绑定槽位；绑定槽位窗口随绑定固定，显式模拟窗不改变其数据）
        assert rev2["trial_receipt"]["supplyIdentity"]["window"] == fixed_window, \
            "绑定槽位窗口随绑定固定"
        mock_comp = {"id": "comp-x", "title": "模拟对照", "type": "line",
                     "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                     "dataSlots": [temp_slot("mockData", shape="line")],
                     "slotReferences": [{"path": [], "slot": "chart",
                                         "slotId": "mockData", "targetType": "line"}]}
        trial_x = make_trial(template_with(mock_comp), target_id="comp-x", renderer=None)
        first = asyncio.run(trial_x.execute(mock_comp))
        assert first.ok
        shifted = {"start": "2026-12-01T00:00:00+08:00", "end": "2026-12-03T00:00:00+08:00"}
        assert trial_x.reuse_if_same(mock_comp, {"window": shifted}) is None, \
            "不同 window 的候选不得复用旧试做结果"
        second = asyncio.run(trial_x.execute(mock_comp, {"window": shifted}))
        assert second.ok
        assert second.supply["window"]["start"] == shifted["start"], "显式不同窗口必须重新供数"
        assert second.supply["results"] != first.supply["results"], "不同窗口不得复用旧结果"
    finally:
        clock.set_fixed(FIXED_NOW)


def test_preview_does_not_mutate_canvas_supply(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")  # 夹具自足（20261220 E2）：先于 app.main 导入（模块级 create_app 读环境）
    """复验 3（真实 Chrome）：预览打开后关闭不污染画布供数；应用后与已验证预览一致。

    pytest 外壳在本进程内启动隔离 uvicorn（动态端口、临时库、同源渲染地址），
    然后以 subprocess 运行 Node/Playwright 驱动
    ``frontend/验证/gap-preview-mutation-driver.cjs``（真实 Chrome 全页面流程）。
    """
    import socket
    import subprocess
    import threading
    import time
    import urllib.request
    from pathlib import Path

    import uvicorn

    from app.config import Settings
    from app.main import create_app
    from app.storage.sqlite_store import Store

    def free_port() -> int:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    port = free_port()
    settings = Settings()
    settings.session_db_path = tmp_path / "preview-mutate.db"
    settings.log_dir = tmp_path / "logs"
    settings.render_artifact_dir = tmp_path / "render"
    settings.render_base_url = f"http://127.0.0.1:{port}"
    settings.test_support = True
    settings.agent_impl = "fake"
    store = Store(settings.session_db_path)
    app = create_app(settings=settings, store=store)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error", access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/info", timeout=2):
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    else:
        pytest.fail("隔离预览服务未能启动")
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    driver = Path(__file__).resolve().parents[2] / "frontend" / "验证" / "gap-preview-mutation-driver.cjs"
    node_modules = Path(__file__).resolve().parents[2] / "frontend" / "node_modules"
    env_extra = f"{node_modules.parent}:{node_modules}" if node_modules.exists() else ""
    try:
        proc = subprocess.run(
            ["node", str(driver), f"http://127.0.0.1:{port}/", str(evidence_dir)],
            capture_output=True, text=True, timeout=180,
            env={**os.environ, "NODE_PATH": env_extra} if env_extra else os.environ,
            cwd=str(Path(__file__).resolve().parents[2] / "frontend"),
        )
        print(f"\n[复验3 实际浏览器命令] node {driver.name} http://127.0.0.1:{port}/ {evidence_dir}")
        print(f"[退出码] {proc.returncode}")
        if proc.stderr:
            print("[驱动 stderr 尾部]\n" + proc.stderr[-1200:])
        assert proc.returncode == 0, f"浏览器驱动失败：{proc.stdout[-800:]}"
        assert "预览不污染" in proc.stdout or '"ok":true' in proc.stdout
    finally:
        server.should_exit = True
        store.close()


# ===========================================================================
# 复审修复回归（P1-1~P1-4，2026-12-11 第二轮定向复验）
# ===========================================================================

def test_rejects_new_child_binding(tmp_path, monkeypatch):
    """P1-4：新增子项携带绑定、原无绑定子项候选带上绑定——试做入口均拒绝；
    省略既有绑定仍继承。"""
    monkeypatch.chdir(tmp_path)
    # 场景 a：候选新增一个带 dataBindings 的子项
    nested = {"id": "comp-n", "title": "组合", "type": "custom", "layout": {"x": 0, "y": 1, "w": 2, "h": 1},
              "custom": {"grid": {"columns": 2, "rows": 1}, "items": [
                  {"id": "c-1", "title": "子图", "type": "line", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                   "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                               "series": [{"type": "line", "data": [1]}]}}]}}
    trial_a = make_trial(template_with(nested), target_id="comp-n", renderer=None)
    cand_a = json.loads(json.dumps(nested))
    cand_a["custom"]["items"].append({
        "id": "c-new", "title": "新子项", "type": "line", "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
        "dataSlots": [temp_slot()],
        "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                            "targetType": "line"}],
        "dataBindings": {"version": 2,
                         "inputs": [{"id": "inp-new", "catalogId": "numeric-aggr",
                                     "query": {"scenario": "normal"}}],
                         "targets": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                                      "targetType": "line", "inputId": "inp-new",
                                      "mapping": {"category": "time", "value": "value", "x": "time", "y": "value", "size": "", "source": "time", "target": "", "series": "objectName", "unit": "", "reducer": "first", "columns": ["objectId", "objectName", "status", "time", "name", "code", "value", "unit", "v", "xMax", "n", "f", "l", "d", "t"], "template": "{{value}}"}}]},
        "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                    "series": [{"type": "line", "data": [2]}]}})
    outcome_a = asyncio.run(trial_a.execute(cand_a))
    assert not outcome_a.ok, "新增子项携带绑定必须拒绝"
    assert outcome_a.code == "CANDIDATE_INVALID"
    assert any("c-new" in i.message for i in outcome_a.issues), [i.message for i in outcome_a.issues]

    # 场景 b：原无 dataBindings 的既有子项在候选里带上绑定
    trial_b = make_trial(template_with(nested), target_id="comp-n", renderer=None)
    cand_b = json.loads(json.dumps(nested))
    cand_b["custom"]["items"][0]["dataBindings"] = {
        "version": 2,
        "inputs": [{"id": "inp-add", "catalogId": "numeric-aggr", "query": {"scenario": "normal"}}],
        "targets": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                     "targetType": "line", "inputId": "inp-add",
                     "mapping": {"category": "time", "value": "value", "x": "time", "y": "value", "size": "", "source": "time", "target": "", "series": "objectName", "unit": "", "reducer": "first", "columns": ["objectId", "objectName", "status", "time", "name", "code", "value", "unit", "v", "xMax", "n", "f", "l", "d", "t"], "template": "{{value}}"}}]}
    outcome_b = asyncio.run(trial_b.execute(cand_b))
    assert not outcome_b.ok, "原无绑定子项候选携带绑定必须拒绝"
    assert any("c-1" in i.message for i in outcome_b.issues), [i.message for i in outcome_b.issues]

    # 省略既有绑定的继承行为保持：根组件省略 → 继承完整
    component = bound_line_component()
    trial_c = make_trial(template_with(component), renderer=None)
    cand_c = json.loads(json.dumps(component))
    cand_c.pop("dataBindings")
    outcome_c = asyncio.run(trial_c.execute(cand_c))
    assert outcome_c.ok, [i.message for i in outcome_c.issues]
    assert trial_c.trial.get_current_component().get("dataBindings") == component["dataBindings"]


def test_supply_only_apply(tmp_path, monkeypatch):
    """P1-2 + 关卡 C：仅供数变化必须增版并关联新凭据。

    断言调整（关卡 C.1/C.3 需求依据）：绑定槽位的数据由绑定查询决定，
    展示候选的模拟窗口不影响绑定槽位（原「换模拟窗换身份」断言仅对
    **未绑定槽位**成立）；绑定槽位的数据变化经人工改绑（合法绑定）触发。
    """
    monkeypatch.chdir(tmp_path)
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService.__new__(WorkspaceService)  # noqa——占位，实际用各 env 的

    # —— 场景 1（模拟槽位组件）：只改时间窗 → 新身份 → 增版 ——
    mock_comp = {"id": "comp-a", "title": "趋势A", "type": "line",
                 "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                 "dataSlots": [temp_slot("temperatureTrend")],
                 "slotReferences": [{"path": [], "slot": "chart",
                                     "slotId": "temperatureTrend", "targetType": "line"}]}
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-gap-sup-mock", "模拟槽位", "tester",
                               template_with(mock_comp), clock.iso(clock.now()))
    cand1 = json.loads(json.dumps(mock_comp))
    result1 = _complete_candidate(env, "rpt-gap-sup-mock", "昨日窗", "m-sup-1", cand1,
                                  supply={"period": "yesterday"})
    assert result1["status"] == "COMPLETED", result1.get("failure")
    proposal1 = result1["proposal"]
    ws1 = WorkspaceService(env["store"])
    receipt1 = ws1.apply_revision(
        report_id="rpt-gap-sup-mock", user="tester", proposal_id=proposal1["proposalId"],
        revision=proposal1["proposalRevision"], base_version=int(proposal1["baseVersion"]),
        idempotency_key="idem-sup-1")
    assert receipt1["appliedVersion"] == 2
    identity1 = ws1.applied_supply("rpt-gap-sup-mock", "comp-a").get("dataIdentity")
    cand2 = json.loads(json.dumps(mock_comp))
    result2 = _complete_candidate(env, "rpt-gap-sup-mock", "换窗口", "m-sup-2", cand2,
                                  supply={"window": {"start": "2026-12-01T00:00:00+08:00",
                                                     "end": "2026-12-03T00:00:00+08:00"}})
    assert result2["status"] == "COMPLETED", result2.get("failure")
    proposal2 = result2["proposal"]
    assert env["store"].get_supply(
        env["store"].get_revision(proposal2["proposalId"], proposal2["proposalRevision"])["supply_id"]
    )["data_identity"] != identity1, "新草案供数身份应不同"
    receipt2 = ws1.apply_revision(
        report_id="rpt-gap-sup-mock", user="tester", proposal_id=proposal2["proposalId"],
        revision=proposal2["proposalRevision"], base_version=int(proposal2["baseVersion"]),
        idempotency_key="idem-sup-2")
    assert receipt2["changed"] is True, "仅供数变化必须视为实质变化"
    assert receipt2["appliedVersion"] == 3
    supply_now = ws1.applied_supply("rpt-gap-sup-mock", "comp-a")
    assert supply_now.get("dataIdentity") != identity1, "刷新读到的是新供数"
    new_rows = (supply_now.get("results") or {}).get("temperatureTrend", {}).get("rows") or []
    assert len(new_rows) == 48, f"两日窗应 48 点完整数据：{len(new_rows)}"
    assert new_rows[0]["time"].startswith("12-01"), new_rows[0]

    # —— 场景 2（绑定槽位组件）：人工改绑（温→压，合法绑定）→ 新候选数据变化 ——
    component = bound_line_component()
    env2 = make_env(tmp_path, monkeypatch)
    env2["store"].create_report("rpt-gap-sup-b", "绑定改绑", "tester",
                                template_with(component), clock.iso(clock.now()))
    result0 = _complete_candidate(env2, "rpt-gap-sup-b", "建立基线", "m-sup-0",
                                  json.loads(json.dumps(component)))
    assert result0["status"] == "COMPLETED"
    proposal0 = result0["proposal"]
    ws2 = WorkspaceService(env2["store"])
    ws2.apply_revision(
        report_id="rpt-gap-sup-b", user="tester", proposal_id=proposal0["proposalId"],
        revision=proposal0["proposalRevision"], base_version=int(proposal0["baseVersion"]),
        idempotency_key="idem-sup-0")
    identity_base = ws2.applied_supply("rpt-gap-sup-b", "comp-a").get("dataIdentity")
    rebinding = json.loads(json.dumps(env2["store"].get_definition("rpt-gap-sup-b")))
    comp_a = next(s for s in rebinding["sections"] if s["id"] == "comp-a")
    comp_a["dataSlots"] = [temp_slot("pressureTrend", unit="MPa")]
    comp_a["slotReferences"] = [{"path": [], "slot": "chart",
                                 "slotId": "pressureTrend", "targetType": "line"}]
    comp_a["dataBindings"] = {"version": 2,
        "inputs": [{"id": "inp-press", "name": "供液压力输入", "catalogId": "numeric-aggr",
                    "query": {"objects": ["demo-pump-a"], "point": "pressure",
                              "period": "yesterday", "start": "2026-12-01T00:00",
                              "end": "2026-12-02T00:00", "interval": "1h",
                              "aggregation": "avg", "status": "all", "groupBy": "none",
                              "limit": 20, "reportType": "daily",
                              "reportVersion": "latest", "scenario": "normal"}}],
        "targets": [{"path": [], "slot": "data:pressureTrend", "slotId": "pressureTrend",
                     "targetType": "line", "inputId": "inp-press",
                     "mapping": {"category": "time", "value": "value", "reducer": "first",
                                 "columns": ["objectId", "objectName", "status", "time",
                                             "name", "code", "value", "unit", "v", "xMax",
                                             "n", "f", "l", "d", "t"],
                                 "template": "{{value}}"}}]}
    saved = ws2.commit_manual("rpt-gap-sup-b", rebinding,
                              base_version=int(proposal0["baseVersion"]) + 1,
                              summary="人工改绑温→压", user="tester")
    assert saved == int(proposal0["baseVersion"]) + 2
    # 改绑后的展示候选（绑定省略 → 继承新绑定）
    result3 = _complete_candidate(env2, "rpt-gap-sup-b", "改色", "m-sup-3",
                                  json.loads(json.dumps(comp_a)))
    assert result3["status"] == "COMPLETED", result3.get("failure")
    proposal3 = result3["proposal"]
    identity3 = env2["store"].get_supply(
        env2["store"].get_revision(proposal3["proposalId"], proposal3["proposalRevision"])["supply_id"]
    )["data_identity"]
    assert identity3 != identity_base, "改绑后供数身份应变化（压力 vs 温度）"
    receipt3 = ws2.apply_revision(
        report_id="rpt-gap-sup-b", user="tester", proposal_id=proposal3["proposalId"],
        revision=proposal3["proposalRevision"],
        base_version=int(proposal3["baseVersion"]), idempotency_key="idem-sup-3")
    assert receipt3["changed"] is True
    rows_now = (ws2.applied_supply("rpt-gap-sup-b", "comp-a").get("results")
                or {}).get("pressureTrend", {}).get("rows") or []
    assert rows_now and rows_now[0].get("name") == "供液压力", rows_now[:1]
def _complete_candidate(env, report_id, message, mid, component, supply=None):
    fake = env["fake"]
    payload = {"kind": "candidate", "reply": "候选。", "summary": "候选",
               "componentAfter": component}
    if supply is not None:
        payload["supply"] = supply
    fake.scripted_turns.append({"content": json.dumps(payload)})
    return asyncio.run(env["agent"].handle_message(report_id, "tester", {
        "message": message, "clientMessageId": mid, "targetId": "comp-a"}))


def test_skipped_preview_revalidate(tmp_path, monkeypatch):
    """P1-3：SKIPPED 草案 Apply 409 → 配置渲染器后重新预览即重验证 → 可应用。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch, renderer=None)  # 未配置渲染器
    env["store"].create_report("rpt-gap-rev", "重验证", "tester",
                               template_with(component), clock.iso(clock.now()))
    cand = json.loads(json.dumps(component))
    cand["options"]["series"][0]["lineStyle"]["color"] = "#00ff00"
    result = _complete_candidate(env, "rpt-gap-rev", "改色", "m-rev", cand)
    proposal = result["proposal"]
    from app.services.component_workspace import WorkspaceService, ApplyRejected
    ws_svc = WorkspaceService(env["store"])
    # 第一步：SKIPPED 草案 Apply → 409 RENDER_NOT_VERIFIED
    with pytest.raises(ApplyRejected) as exc:
        ws_svc.apply_revision(
            report_id="rpt-gap-rev", user="tester", proposal_id=proposal["proposalId"],
            revision=proposal["proposalRevision"], base_version=int(proposal["baseVersion"]),
            idempotency_key="idem-rev-1")
    assert exc.value.code == "RENDER_NOT_VERIFIED"
    # 第二步前置：把修订改造成 sim-v1 旧草案（固定窗口+固定行数据+原 supply_id），
    # 验证重验证**不换数**——直接用原载荷/原供数补渲染（A2.4 旧草案回放）。
    import sqlite3 as _sq
    legacy_rows = [{"time": "12-10 08:00", "value": 18.5, "unit": "℃"},
                   {"time": "12-10 12:00", "value": 21.0, "unit": "℃"},
                   {"time": "12-10 18:00", "value": 19.5, "unit": "℃"}]
    legacy_window = {"period": "yesterday", "start": "2026-12-10T00:00:00+08:00",
                     "end": "2026-12-11T00:00:00+08:00"}
    legacy_supply_id = "sup-legacy-simv1"
    legacy_supply = {
        "supply_id": legacy_supply_id, "report_id": "rpt-gap-rev", "target_id": "comp-a",
        "window": legacy_window,
        "signatures": [{"slotId": "temperatureTrend", "shape": "line", "valueType": "rows",
                        "unit": "℃", "windowStart": legacy_window["start"],
                        "windowEnd": legacy_window["end"], "params": {},
                        "generatorVersion": "sim-v1"}],
        "results": {"temperatureTrend": {"slotId": "temperatureTrend", "shape": "line",
                                         "valueType": "rows", "rows": legacy_rows,
                                         "unit": "℃", "window": legacy_window,
                                         "simulated": True}},
        "data_identity": "legacy-simv1-identity", "generator_version": "sim-v1",
        "created_at": clock.iso(clock.now()),
    }
    with env["store"].transaction() as conn:
        assert isinstance(conn, _sq.Connection)
    from app.services.trial_service import canonical_sha256 as _sha
    from app.services.simulated_data import apply_supply_to_component as _apply
    legacy_component = _apply(env["store"].get_revision(
        proposal["proposalId"], proposal["proposalRevision"])["component_after"],
        legacy_supply["results"])
    legacy_payload = json.loads(json.dumps(template_with(legacy_component)))
    from app.services.component_contract import normalize_component as _norm
    legacy_proof = {
        "componentHash": _sha(_norm(env["store"].get_revision(
            proposal["proposalId"], proposal["proposalRevision"])["component_after"])),
        "supplyHash": _sha({
            "window": legacy_supply["window"], "signatures": legacy_supply["signatures"],
            "results": legacy_supply["results"],
            "dataIdentity": legacy_supply["data_identity"],
            "generatorVersion": "sim-v1"}),
        "previewPayloadHash": _sha(legacy_payload),
        "renderInputHash": "",  # 由重验证写入
    }
    legacy_receipt = {
        "trialId": "trial-legacy", "trialRevision": 1, "proof": legacy_proof,
        "render": {"status": "SKIPPED", "reason": "RENDERER_NOT_CONFIGURED"},
        "supplyIdentity": {"supplyId": legacy_supply_id,
                           "dataIdentity": legacy_supply["data_identity"],
                           "generatorVersion": "sim-v1", "window": legacy_window},
        "acceptedAt": clock.iso(clock.now()),
    }
    env["store"].insert_supply(legacy_supply)
    env["store"].update_revision_meta(
        proposal["proposalId"], proposal["proposalRevision"],
        trial_receipt=legacy_receipt, preview_payload=legacy_payload)
    env["store"].update_proposal(proposal["proposalId"],
                                 {"supply_id": legacy_supply_id}) if hasattr(env["store"], "update_proposal") else None
    import sqlite3 as _sql
    with env["store"].transaction() as conn:
        conn.execute("UPDATE proposal_revisions SET supply_id=? WHERE proposal_id=? AND revision=?",
                     (legacy_supply_id, proposal["proposalId"], proposal["proposalRevision"]))

    # 第二步：配置渲染器后重新预览——**不换数**，凭据重验证为 rendered
    preview = asyncio.run(ws_svc.preview_revision(
        "rpt-gap-rev", "tester", proposal["proposalId"], proposal["proposalRevision"],
        renderer=AlwaysOkRenderer()))
    verification = preview.get("verification") or {}
    assert verification.get("status") == "rendered" and verification.get("verified") is True, \
        verification
    assert preview["trialReceipt"].get("revalidated") is True, "凭据经重新试渲染更新"
    assert preview["trialReceipt"]["render"]["status"] == "ok"
    # 逐项核对：原窗口、原行数据、原 supply_id、原 supplyHash 全部保留
    assert preview["supply"]["window"] == legacy_window, "重验证不得换窗口"
    assert preview["supply"]["results"]["temperatureTrend"]["rows"] == legacy_rows, "重验证不得换数据"
    assert preview["supply"]["supplyId"] == legacy_supply_id, "supply_id 必须保持原记录"
    assert preview["trialReceipt"]["supplyIdentity"]["dataIdentity"] == legacy_supply["data_identity"]
    assert preview["trialReceipt"]["proof"]["supplyHash"] == legacy_proof["supplyHash"], "supplyHash 原样保留"
    assert preview["componentAfter"]["dataSlots"], "原候选定义保留"
    # 第三步：重新预览后 Apply 成功，读回原数据
    receipt = ws_svc.apply_revision(
        report_id="rpt-gap-rev", user="tester", proposal_id=proposal["proposalId"],
        revision=proposal["proposalRevision"], base_version=int(proposal["baseVersion"]),
        idempotency_key="idem-rev-2")
    assert receipt["changed"] is True
    assert env["store"].get_report("rpt-gap-rev")["current_version"] == 2
    applied_rows = (ws_svc.applied_supply("rpt-gap-rev", "comp-a").get("results")
                    or {}).get("temperatureTrend", {}).get("rows") or []
    assert applied_rows == legacy_rows, "应用后读回原 sim-v1 行数据"


def test_preview_same_component(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")  # 夹具自足（20261220 E2）：先于 app.main 导入（模块级 create_app 读环境）
    """P1-1（真实 Chrome）：同一组件预览三时点——打开前/打开时/关闭后画布
    完整数据不变；应用刷新后实际图表序列与已验证预览逐项一致。"""
    import socket
    import subprocess
    import threading
    import time
    import urllib.request
    from pathlib import Path

    import uvicorn

    from app.config import Settings
    from app.main import create_app
    from app.storage.sqlite_store import Store

    def free_port() -> int:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    port = free_port()
    settings = Settings()
    settings.session_db_path = tmp_path / "preview-same.db"
    settings.log_dir = tmp_path / "logs"
    settings.render_artifact_dir = tmp_path / "render"
    settings.render_base_url = f"http://127.0.0.1:{port}"
    settings.test_support = True
    settings.agent_impl = "fake"
    store = Store(settings.session_db_path)
    app = create_app(settings=settings, store=store)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error", access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/info", timeout=2):
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    else:
        pytest.fail("隔离预览服务未能启动")
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    driver = Path(__file__).resolve().parents[2] / "frontend" / "验证" / "gap-preview-mutation-driver.cjs"
    try:
        proc = subprocess.run(
            ["node", str(driver), f"http://127.0.0.1:{port}/", str(evidence_dir)],
            capture_output=True, text=True, timeout=240,
            env={**os.environ, "NODE_PATH": str(Path(__file__).resolve().parents[2] / "frontend")},
            cwd=str(Path(__file__).resolve().parents[2] / "frontend"),
        )
        print(f"\n[复验·同一组件 实际浏览器命令] node {driver.name} http://127.0.0.1:{port}/ {evidence_dir}")
        print(f"[退出码] {proc.returncode}")
        if proc.returncode != 0:
            print("[驱动输出]\n" + proc.stdout[-2000:] + "\n[stderr]\n" + proc.stderr[-800:])
        assert proc.returncode == 0, f"浏览器驱动失败：{proc.stdout[-1200:]}"
        assert '"failed":0' in proc.stdout, proc.stdout[-600:]
    finally:
        server.should_exit = True
        store.close()


def test_static_noop_apply(tmp_path, monkeypatch):
    """P2（第三轮复审）：无槽位静态组件内容完全相同的首次确认——changed=false、版本不变。"""
    monkeypatch.chdir(tmp_path)
    static_comp = {"id": "comp-a", "title": "文本A", "type": "text",
                   "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                   "text": {"gap": 8, "overflow": "scroll", "style": {},
                            "blocks": [{"id": "blk-1", "format": "plain",
                                        "content": "静态说明文字。", "style": {}}]}}
    env = make_env(tmp_path, monkeypatch)
    env["store"].create_report("rpt-gap-static", "静态noop", "tester",
                               template_with(static_comp), clock.iso(clock.now()))
    v_before = env["store"].get_report("rpt-gap-static")["current_version"]
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    # 首次确认：候选与当前定义完全相同（无槽位 → 无有效供数）
    result = _complete_candidate(env, "rpt-gap-static", "原样候选", "m-static", json.loads(json.dumps(static_comp)))
    assert result["status"] == "COMPLETED", result.get("failure")
    proposal = result["proposal"]
    receipt = ws_svc.apply_revision(
        report_id="rpt-gap-static", user="tester", proposal_id=proposal["proposalId"],
        revision=proposal["proposalRevision"], base_version=int(proposal["baseVersion"]),
        idempotency_key="idem-static")
    assert receipt["changed"] is False, f"无槽位相同候选首认应 changed=false：{receipt}"
    assert env["store"].get_report("rpt-gap-static")["current_version"] == v_before, "版本不变"
    # 幂等重传
    receipt2 = ws_svc.apply_revision(
        report_id="rpt-gap-static", user="tester", proposal_id=proposal["proposalId"],
        revision=proposal["proposalRevision"], base_version=int(proposal["baseVersion"]),
        idempotency_key="idem-static")
    assert receipt2 == receipt
    assert env["store"].get_report("rpt-gap-static")["current_version"] == v_before
    # 对照：有槽位组件改动仍正常增版（修复不误伤 supply_only 语义）
    lined = bound_line_component()
    env["store"].create_report("rpt-gap-static2", "对照", "tester",
                               template_with(lined), clock.iso(clock.now()))
    cand = json.loads(json.dumps(lined))
    cand["options"]["series"][0]["lineStyle"]["color"] = "#00ff00"
    r2 = _complete_candidate(env, "rpt-gap-static2", "改色", "m-static2", cand)
    p2 = r2["proposal"]
    rc2 = ws_svc.apply_revision(
        report_id="rpt-gap-static2", user="tester", proposal_id=p2["proposalId"],
        revision=p2["proposalRevision"], base_version=int(p2["baseVersion"]),
        idempotency_key="idem-static2")
    assert rc2["changed"] is True and rc2["appliedVersion"] == 2


def test_bound_preview_parity(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")  # 夹具自足（20261220 E2）：先于 app.main 导入（模块级 create_app 读环境）
    """复验补充 1（真实 Chrome）：已有合法绑定的折线图只改颜色——后台试渲染、
    弹窗、确认刷新后三者从 ECharts 实例取完整时间轴+序列逐项一致，绑定保持。"""
    import socket
    import subprocess
    import threading
    import time
    import urllib.request
    from pathlib import Path

    import uvicorn

    from app.config import Settings
    from app.main import create_app
    from app.storage.sqlite_store import Store

    def free_port() -> int:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    port = free_port()
    settings = Settings()
    settings.session_db_path = tmp_path / "bound-parity.db"
    settings.log_dir = tmp_path / "logs"
    settings.render_artifact_dir = tmp_path / "render"
    settings.render_base_url = f"http://127.0.0.1:{port}"
    settings.test_support = True
    settings.agent_impl = "fake"
    store = Store(settings.session_db_path)
    # 夹具：带合法绑定 + options 双系列折线（gap 模板复用，改回蓝色底避免 changed=false）
    bound = bound_line_component()
    store.create_report("rpt-bound-parity", "绑定一致性", "tester",
                        template_with(bound), clock.iso(clock.now()))
    app = create_app(settings=settings, store=store)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error", access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/info", timeout=2):
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    else:
        pytest.fail("隔离绑定一致性服务未能启动")
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    driver = Path(__file__).resolve().parents[2] / "frontend" / "验证" / "bound-preview-parity-driver.cjs"
    try:
        proc = subprocess.run(
            ["node", str(driver), f"http://127.0.0.1:{port}/", "rpt-bound-parity", str(evidence_dir)],
            capture_output=True, text=True, timeout=240,
            env={**os.environ, "NODE_PATH": str(Path(__file__).resolve().parents[2] / "frontend")},
            cwd=str(Path(__file__).resolve().parents[2] / "frontend"),
        )
        print(f"\n[bound_preview_parity 实际浏览器命令] node {driver.name} http://127.0.0.1:{port}/ rpt-bound-parity {evidence_dir}")
        print(f"[退出码] {proc.returncode}")
        if proc.returncode != 0:
            print("[驱动输出]\n" + proc.stdout[-2000:] + "\n[stderr]\n" + proc.stderr[-800:])
        assert proc.returncode == 0, f"浏览器驱动失败：{proc.stdout[-1200:]}"
        assert '"failed":0' in proc.stdout, proc.stdout[-600:]
    finally:
        server.should_exit = True
        store.close()


def test_revalidate_failure_keeps_receipt(tmp_path, monkeypatch):
    """复验补充 2：重验证失败两道检查——载荷哈希不匹配与渲染超时均返回
    明确错误，原凭据、草案状态与报表版本保持原值（HTTP Preview 入口）。"""
    monkeypatch.chdir(tmp_path)
    component = bound_line_component()
    env = make_env(tmp_path, monkeypatch, renderer=None)
    env["store"].create_report("rpt-gap-rf", "失败保留", "tester",
                               template_with(component), clock.iso(clock.now()))
    cand = json.loads(json.dumps(component))
    cand["options"]["series"][0]["lineStyle"]["color"] = "#00ff00"
    result = _complete_candidate(env, "rpt-gap-rf", "改色", "m-rf", cand)
    proposal = result["proposal"]
    revision = proposal["proposalRevision"]
    from fastapi.testclient import TestClient
    from app.main import create_app as _create
    app = _create(settings=env["settings"], store=env["store"])
    client = TestClient(app, raise_server_exceptions=False)
    preview_url = f"/api/reports/rpt-gap-rf/component/proposals/{proposal['proposalId']}/preview"

    def snapshot():
        rev = env["store"].get_revision(proposal["proposalId"], revision)
        return {"receipt": rev.get("trial_receipt"),
                "payload": rev.get("preview_payload"),
                "status": env["store"].get_proposal(proposal["proposalId"])["status"],
                "version": env["store"].get_report("rpt-gap-rf")["current_version"]}

    before = snapshot()
    assert before["receipt"]["render"]["status"] == "SKIPPED"

    # 场景 a：载荷哈希不匹配 → HTTP Preview 409 PREVIEW_PROOF_MISMATCH。
    # 注入**可计数渲染器**（复审要求）：配置渲染器后仍拒绝，且渲染调用为零。
    import sqlite3 as _sq

    class CountingRenderer:
        def __init__(self):
            self.calls = 0

        async def render(self, render_input, expected_input_hash=""):
            self.calls += 1
            return {"status": "ok", "stage": "ok", "renderInputHash": expected_input_hash,
                    "viewport": render_input.get("viewport") or {"width": 480, "height": 270},
                    "target": {"found": True, "width": 200, "height": 60},
                    "chartCount": 1, "componentCount": 1, "charts": [],
                    "targetErrors": [], "otherComponentErrors": [], "infraErrors": [],
                    "resourceFailures": [], "components": {}, "screenshotRef": "target.png"}

    counting = CountingRenderer()
    app_counted = _create(settings=env["settings"], store=env["store"], renderer=counting)
    client_counted = TestClient(app_counted, raise_server_exceptions=False)
    with env["store"].transaction() as conn:
        row = conn.execute(
            "SELECT preview_payload_json FROM proposal_revisions WHERE proposal_id=? AND revision=?",
            (proposal["proposalId"], revision)).fetchone()
        tampered = json.loads(json.dumps(json.loads(row["preview_payload_json"])))
        tampered["sections"][0]["title"] = "被篡改的载荷标题"
        conn.execute(
            "UPDATE proposal_revisions SET preview_payload_json=? WHERE proposal_id=? AND revision=?",
            (json.dumps(tampered, ensure_ascii=False), proposal["proposalId"], revision))
    http = client_counted.post(preview_url, json={"proposalRevision": revision},
                               params={"user": "tester"})
    assert http.status_code == 409, f"载荷篡改应 409：{http.status_code} {http.text[:200]}"
    body = http.json()
    detail = body.get("detail") if isinstance(body.get("detail"), dict) else body
    assert detail.get("code") == "PREVIEW_PROOF_MISMATCH", body
    assert counting.calls == 0, f"哈希不匹配时不得调用渲染器：{counting.calls}"
    after_a = snapshot()
    assert after_a["receipt"] == before["receipt"], "原凭据保留"
    assert after_a["status"] == "WAITING_CONFIRMATION" and after_a["version"] == 1

    # 还原载荷 → 场景 b：渲染超时（注入渲染器直接抛 TimeoutError）→ 结构化错误
    class TimeoutRenderer:
        async def render(self, render_input, expected_input_hash=""):
            raise asyncio.TimeoutError("注入的渲染超时")

    with env["store"].transaction() as conn:
        conn.execute(
            "UPDATE proposal_revisions SET preview_payload_json=? WHERE proposal_id=? AND revision=?",
            (json.dumps(before["payload"], ensure_ascii=False),
             proposal["proposalId"], revision))
    from app.services.component_workspace import ApplyRejected as _AR
    with pytest.raises(_AR) as exc_t:
        asyncio.run(ws_preview_with_renderer(
            env, proposal["proposalId"], revision, TimeoutRenderer()))
    assert exc_t.value.code == "PREVIEW_TRIAL_TIMEOUT", exc_t.value.code
    after_b = snapshot()
    assert after_b["receipt"] == before["receipt"], "超时后原凭据保留"
    assert after_b["status"] == "WAITING_CONFIRMATION" and after_b["version"] == 1
    # HTTP 层注入渲染器的等价验证：create_app(renderer=TimeoutRenderer())
    app_t = _create(settings=env["settings"], store=env["store"], renderer=TimeoutRenderer())
    client_t = TestClient(app_t, raise_server_exceptions=False)
    http_t = client_t.post(preview_url, json={"proposalRevision": revision}, params={"user": "tester"})
    assert http_t.status_code == 409, f"超时应 409：{http_t.status_code} {http_t.text[:200]}"
    body_t = http_t.json()
    detail_t = body_t.get("detail") if isinstance(body_t.get("detail"), dict) else body_t
    assert detail_t.get("code") == "PREVIEW_TRIAL_TIMEOUT", body_t
    after_c = snapshot()
    assert after_c["receipt"] == before["receipt"], "HTTP 超时后原凭据保留"
    assert after_c["status"] == "WAITING_CONFIRMATION" and after_c["version"] == 1


async def ws_preview_with_renderer(env, proposal_id, revision, renderer):
    from app.services.component_workspace import WorkspaceService
    ws_svc = WorkspaceService(env["store"])
    return await ws_svc.preview_revision("rpt-gap-rf", "tester", proposal_id, revision,
                                         renderer=renderer)
