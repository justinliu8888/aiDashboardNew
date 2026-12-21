# -*- coding: utf-8 -*-
"""R21–R27 发布与模拟运行原子节点（20261220 第二轮任务书 §5）。

每例自建数据（TestClient + 隔离库 + 动态端口不需要——进程内 TestClient），
真实路由 + 真实 simulation_runner；运行器故障经 monkeypatch.context 限定
注入（保留真实归档/读回路径）。test_rXX 前缀按小写实现，不依赖执行顺序。
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.services import clock
from app.storage.sqlite_store import Store
from tests.conftest import make_template

FIXED_NOW = "2026-12-20T09:00:00+08:00"


def _settings(tmp_path) -> Settings:
    settings = Settings()
    settings.session_db_path = tmp_path / "pub.db"
    settings.log_dir = tmp_path / "logs"
    settings.env_file_used = None
    settings.render_artifact_dir = tmp_path / "render"
    return settings


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "session.db"))
    get_settings.cache_clear()
    settings = _settings(tmp_path)
    store = Store(settings.session_db_path)
    from app.main import create_app
    client = TestClient(create_app(settings=settings, store=store),
                        raise_server_exceptions=False)
    return client, store, settings


def _pub(client, rid, design_version, comment="发布", activate=True, enable=True,
         sample_mode=False):
    return client.post(f"/api/reports/{rid}/publications", params={"user": "tester"},
                       json={"designVersion": design_version, "comment": comment,
                             "activate": activate, "enable": enable,
                             "sampleMode": sample_mode})


def _codes(resp) -> str:
    body = resp.json()
    detail = body.get("detail")
    if isinstance(detail, dict):
        return detail.get("code") or ""
    return body.get("code") or ""


def _run(client, rid, publication_id=None):
    body = {"publicationId": publication_id} if publication_id else {}
    return client.post(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"},
                       json=body)


# ---------------------------------------------------------------------------
# R21：发布预检（后端侧）
# ---------------------------------------------------------------------------

def test_r21_publication_invalid_and_license(tmp_path, monkeypatch):
    """未绑定必填槽无许可 422 PUBLICATION_INVALID 且零写入；有许可可发；
    绑定空数据即使有许可也拒绝；版本不存在 404。"""
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R21", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    state = client.get(f"/api/reports/{rid}", params={"user": "tester"}).json()
    # 加一个必填未绑定槽位的组件（草稿态合法；组合响应字段名=template）
    definition = json.loads(json.dumps(state["template"], ensure_ascii=False))
    definition["sections"].append({
        "id": "comp-b", "title": "必填未绑定", "type": "line",
        "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
        "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                    "series": [{"type": "line", "data": [1]}]},
        "dataSlots": [{"id": "needBind", "label": "必填", "description": "", "shape": "line",
                       "valueType": "rows", "required": True, "format": "text",
                       "precision": 1, "unit": "℃", "persisted": True}],
        "slotReferences": [{"path": [], "slot": "chart", "slotId": "needBind",
                            "targetType": "line"}]})
    saved = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                        json={"template": definition, "baseVersion": 1, "summary": "R21v2"})
    assert saved.status_code == 200, saved.text[:200]
    v2 = int(store.get_report(rid)["current_version"])
    before = len(store.list_publications(rid))
    # 无许可：422 PUBLICATION_INVALID 且零写入
    bad = _pub(client, rid, v2, sample_mode=False)
    assert bad.status_code == 422, bad.text[:200]
    assert _codes(bad) == "PUBLICATION_INVALID"
    assert "必填槽位未绑定" in bad.text, "拒绝原因定位到未绑定必填槽"
    assert len(store.list_publications(rid)) == before, "预检失败零写入"
    # 有许可（sampleMode）：可发布
    ok = _pub(client, rid, v2, sample_mode=True)
    assert ok.status_code == 200, ok.text[:240]
    assert len(store.list_publications(rid)) == before + 1
    # 三次复审 §4.3：绑定查询**空数据**与**查询失败**分别构造，拒绝原因可区分。
    # 空数据：objects 指向不存在对象 → 查询无数据（empty）
    v3_def = json.loads(json.dumps(state["template"], ensure_ascii=False))
    comp_a = v3_def["sections"][0]
    comp_a["dataBindings"]["inputs"][0]["query"]["objects"] = ["demo-nothing-zzz"]
    saved3 = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                         json={"template": v3_def, "baseVersion": v2, "summary": "空数据绑定"})
    assert saved3.status_code == 200, saved3.text[:240]
    v3 = int(store.get_report(rid)["current_version"])
    empty = _pub(client, rid, v3, sample_mode=True)
    assert empty.status_code == 422, empty.text[:300]
    assert _codes(empty) == "PUBLICATION_INVALID"
    assert "绑定查询" in empty.text, f"拒绝原因定位到绑定数据（实际 {empty.text[:200]}）"
    assert len(store.list_publications(rid)) == before + 1, "空数据拒绝零写入"
    # 查询失败：scenario=error → error 状态，同样拒绝且原因不同（失败 vs 无数据）
    v4_def = json.loads(json.dumps(state["template"], ensure_ascii=False))
    comp_a4 = v4_def["sections"][0]
    comp_a4["dataBindings"]["inputs"][0]["query"]["objects"] = ["demo-chiller-a"]
    comp_a4["dataBindings"]["inputs"][0]["query"]["scenario"] = "error"
    saved4 = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                         json={"template": v4_def, "baseVersion": v3, "summary": "查询失败绑定"})
    assert saved4.status_code == 200, saved4.text[:240]
    v4 = int(store.get_report(rid)["current_version"])
    failed = _pub(client, rid, v4, sample_mode=True)
    assert failed.status_code == 422, failed.text[:300]
    assert _codes(failed) == "PUBLICATION_INVALID"
    assert len(store.list_publications(rid)) == before + 1, "查询失败拒绝零写入"
    # 两种拒绝都触发且指向同一槽位（temperatureTrend）
    assert "comp-a" in failed.text and "temperatureTrend" in failed.text, \
        f"失败原因定位到组件/槽位（实际 {failed.text[:240]}）"
    # 版本不存在：404
    missing = _pub(client, rid, 99)
    assert missing.status_code == 404
    assert _codes(missing) == "DESIGN_VERSION_NOT_FOUND"
    store.close()


# ---------------------------------------------------------------------------
# R22：指定版本冻结快照
# ---------------------------------------------------------------------------

def test_r22_publish_v1_snapshot_frozen(tmp_path, monkeypatch):
    """当前设计已到 v2，明确发布 v1：snapshot.definition/bindings 与预存 v1
    完全相等；后续合法修改草稿写入后，新旧快照互不污染（含共用引用）。"""
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R22", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    v1_definition = store.get_definition(rid, 1)
    v1_bindings = json.loads(json.dumps(
        {c["id"]: c.get("dataBindings") for c in v1_definition["sections"] if c.get("id")}))
    # 推进当前设计到 v2（改标题）
    saved = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                        json={"template": json.loads(json.dumps(v1_definition)) | {"title": "R22v2"},
                              "baseVersion": 1, "summary": "v2"})
    assert saved.status_code == 200
    assert int(store.get_report(rid)["current_version"]) == 2
    # 明确发布 v1
    pub = _pub(client, rid, 1, comment="冻结v1")
    assert pub.status_code == 200, pub.text[:240]
    pub_id = pub.json()["publicationId"]
    detail = client.get(f"/api/reports/{rid}/publications/{pub_id}",
                        params={"user": "tester"}).json()
    assert detail["snapshot"]["definition"] == v1_definition, "快照定义=v1 原件"
    assert detail["snapshot"]["bindings"] == v1_bindings, "快照绑定=v1 原件"
    # 后续合法改变：标题 + 绑定 + 查询窗口（保存 v3）→ 发布 v3
    v3_def = json.loads(json.dumps(v1_definition)) | {"title": "R22v3"}
    comp_a = v3_def["sections"][0]
    comp_a["title"] = "R22v3-comp"
    comp_a["dataBindings"]["inputs"][0]["query"]["period"] = "custom"
    comp_a["dataBindings"]["inputs"][0]["query"]["start"] = "2026-12-01T00:00"
    comp_a["dataBindings"]["inputs"][0]["query"]["end"] = "2026-12-02T00:00"
    saved3 = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                         json={"template": v3_def, "baseVersion": 2, "summary": "v3"})
    assert saved3.status_code == 200, saved3.text[:240]
    v3 = int(store.get_report(rid)["current_version"])
    pub3 = _pub(client, rid, v3, comment="冻结v3")
    assert pub3.status_code == 200, pub3.text[:240]
    pub3_id = pub3.json()["publicationId"]
    # 改变确实写入 v3 快照，且 v1 快照逐字段不变（无共用引用污染）
    d1 = client.get(f"/api/reports/{rid}/publications/{pub_id}",
                    params={"user": "tester"}).json()
    d3 = client.get(f"/api/reports/{rid}/publications/{pub3_id}",
                    params={"user": "tester"}).json()
    assert d1["snapshot"]["definition"] == v1_definition, "v1 快照未被 v3 污染"
    assert d1["snapshot"]["bindings"] == v1_bindings, "v1 绑定快照不变"
    assert d3["snapshot"]["definition"]["title"] == "R22v3", "v3 快照含新标题"
    v3_comp_a = next(c for c in d3["snapshot"]["definition"]["sections"] if c["id"] == "comp-a")
    assert v3_comp_a["dataBindings"]["inputs"][0]["query"]["period"] == "custom", \
        "v3 查询窗口改变已写入快照"
    assert d1["snapshot"]["definition"] != d3["snapshot"]["definition"]
    store.close()


# ---------------------------------------------------------------------------
# R23：激活/切换与唯一活动项
# ---------------------------------------------------------------------------

def test_r23_activate_switch_unique_active(tmp_path, monkeypatch):
    """发布激活 A → 发布 B（不激活）→ 显式激活 B → 切回 A：每次 GET 校验唯一
    活动项、启用状态、当前设计修订与内容不回退；错 ID/跨报表拒绝。"""
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R23", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    # v2（可区分内容）供 B 使用
    v1_definition = store.get_definition(rid, 1)
    saved = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                        json={"template": json.loads(json.dumps(v1_definition)) | {"title": "R23v2"},
                              "baseVersion": 1, "summary": "v2"})
    assert saved.status_code == 200
    pub_a = _pub(client, rid, 1, comment="A")
    pub_b = _pub(client, rid, 2, comment="B", activate=False, enable=False)
    assert pub_a.status_code == 200 and pub_b.status_code == 200
    a_id, b_id = pub_a.json()["publicationId"], pub_b.json()["publicationId"]
    act = lambda: [p for p in client.get(f"/api/reports/{rid}/publications",
                                         params={"user": "tester"}).json()["publications"]]
    # A 唯一活动、启用；B 未启用
    pubs = act()
    assert [p["publicationId"] for p in pubs if p["active"]] == [a_id]
    assert next(p for p in pubs if p["publicationId"] == b_id)["enabled"] is False
    # 显式激活 B
    sw_b = client.post(f"/api/reports/{rid}/publications/{b_id}/activate",
                       params={"user": "tester"}, json={"enable": True})
    assert sw_b.status_code == 200, sw_b.text[:200]
    pubs = act()
    assert [p["publicationId"] for p in pubs if p["active"]] == [b_id], "唯一活动项=B"
    assert next(p for p in pubs if p["publicationId"] == b_id)["enabled"] is True
    # 当前设计不回退：内容修订仍 v2、标题仍是 R23v2
    cur = client.get(f"/api/reports/{rid}", params={"user": "tester"}).json()
    assert cur["version"] == 2 and cur["template"]["title"] == "R23v2"
    # 切回 A（rollback）
    sw_a = client.post(f"/api/reports/{rid}/publications/{a_id}/activate",
                       params={"user": "tester"}, json={"enable": True})
    assert sw_a.status_code == 200
    pubs = act()
    assert [p["publicationId"] for p in pubs if p["active"]] == [a_id], "切回后唯一活动项=A"
    cur = client.get(f"/api/reports/{rid}", params={"user": "tester"}).json()
    assert cur["version"] == 2, "切换发布不回退设计"
    # 错 ID：404；跨报表：404（不触碰另一报表记录）
    wrong = client.post(f"/api/reports/{rid}/publications/pub-nope/activate",
                        params={"user": "tester"}, json={"enable": True})
    assert wrong.status_code == 404
    other = client.post("/api/reports", params={"user": "tester"},
                        json={"name": "R23其他", "template": template_with(bound_line_component())}
                        ).json()["reportId"]
    cross = client.post(f"/api/reports/{other}/publications/{a_id}/activate",
                        params={"user": "tester"}, json={"enable": True})
    assert cross.status_code == 404, "跨报表激活拒绝"
    assert [p["publicationId"] for p in act() if p["active"]] == [a_id]
    store.close()


# ---------------------------------------------------------------------------
# R24：启停与运行计数
# ---------------------------------------------------------------------------

def test_r24_disable_blocks_new_runs_keeps_archive(tmp_path, monkeypatch):
    """启用发布先成功运行；activate enable=false 后显式/缺省发起运行均 409
    PUBLICATION_DISABLED、运行数不增、旧归档完整；重新启用后新增一条运行。
    active 与 enabled 区分。"""
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R24", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    pub = _pub(client, rid, 1)
    pub_id = pub.json()["publicationId"]
    run1 = _run(client, rid, pub_id)
    assert run1.status_code == 200 and run1.json()["status"] == "completed", run1.text[:240]
    # 停用执行（active 保持 true）
    off = client.post(f"/api/reports/{rid}/publications/{pub_id}/activate",
                      params={"user": "tester"}, json={"enable": False})
    assert off.status_code == 200
    pubs = client.get(f"/api/reports/{rid}/publications", params={"user": "tester"}).json()["publications"]
    row = next(p for p in pubs if p["publicationId"] == pub_id)
    assert row["active"] is True and row["enabled"] is False, "停用只改 enabled，active 不变"
    detail = client.get(f"/api/reports/{rid}/publications/{pub_id}",
                        params={"user": "tester"}).json()
    assert detail["active"] is True and detail["enabled"] is False
    # 显式 publicationId 运行：409
    run_explicit = _run(client, rid, pub_id)
    assert run_explicit.status_code == 409 and _codes(run_explicit) == "PUBLICATION_DISABLED"
    # 缺省（活动发布）运行：409
    run_default = _run(client, rid)
    assert run_default.status_code == 409 and _codes(run_default) == "PUBLICATION_DISABLED"
    # 运行数不增、旧归档完整可读
    runs = client.get(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"}).json()["runs"]
    assert len(runs) == 1, f"停用期运行数不增（实际 {len(runs)}）"
    old = client.get(f"/api/reports/{rid}/simulation-runs/{run1.json()['runId']}",
                     params={"user": "tester"}).json()
    assert old["status"] == "completed" and old["run_id"] == run1.json()["runId"]
    # 重新启用后正常新增一条运行
    on = client.post(f"/api/reports/{rid}/publications/{pub_id}/activate",
                     params={"user": "tester"}, json={"enable": True})
    assert on.status_code == 200
    run2 = _run(client, rid)
    assert run2.status_code == 200 and run2.json()["status"] == "completed"
    runs = client.get(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"}).json()["runs"]
    assert len(runs) == 2, "重新启用后新增一条运行"
    store.close()


# ---------------------------------------------------------------------------
# R25：正常运行的精确归档（逐组件逐槽位）
# ---------------------------------------------------------------------------

def test_r25_normal_run_exact_archive(tmp_path, monkeypatch):
    """合法快照（已绑定 + 允许演示的未绑定槽）：POST、详情、重开 Store 后均
    completed；failures 明确等于空数组。T05（20261221 任务书 §2）：冻结时钟
    （2026-12-20 09:00+08:00，monkeypatch 自动还原）；绑定槽=离线生成器固定
    参照窗独立预期，模拟槽=冻结锚点显式算出的绝对窗（绝对窗解析分支，不经
    运行器的 period 锚点供数入口）独立预期；生产运行器与物化走真实实现；
    同一比较函数核对来源/演示标记/状态/完整时间和全部数值，并从物化配置读
    完整轴与每条 series；改值/缺槽/轴错位/漏物化四个负例经同一比较函数必败。"""
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    # T05：冻结时钟（窗口与 created_at 全部确定性；monkeypatch 自动还原）
    frozen = datetime(2026, 12, 20, 9, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(clock, "_factory", lambda: frozen)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R25", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    # 加允许演示的未绑定槽位组件（组合响应字段名=template）
    state = client.get(f"/api/reports/{rid}", params={"user": "tester"}).json()
    definition = json.loads(json.dumps(state["template"], ensure_ascii=False))
    comp_demo_def = {
        "id": "comp-demo", "title": "演示槽", "type": "line",
        "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
        "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                    "series": [{"type": "line", "data": [1]}]},
        "dataSlots": [{"id": "demoSlot", "label": "演示", "description": "", "shape": "line",
                       "valueType": "rows", "required": False, "format": "text",
                       "precision": 1, "unit": "", "persisted": True}],
        "slotReferences": [{"path": [], "slot": "chart", "slotId": "demoSlot",
                            "targetType": "line"}]}
    definition["sections"].append(comp_demo_def)
    saved = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                        json={"template": definition, "baseVersion": 1, "summary": "v2"})
    assert saved.status_code == 200
    v2 = int(store.get_report(rid)["current_version"])
    pub = _pub(client, rid, v2, sample_mode=True)
    assert pub.status_code == 200, pub.text[:240]
    pub_id = pub.json()["publicationId"]
    # 预先核定：组件×槽位×来源集合
    expected_set = {("comp-a", "temperatureTrend", "bound"),
                    ("comp-demo", "demoSlot", "simulated")}
    run = _run(client, rid, pub_id)
    assert run.status_code == 200
    body = run.json()
    assert body["status"] == "completed", body
    assert body["failures"] == [], "响应 failures 明确空数组"
    # 发起响应不含 result 载荷——按任务书读详情归档逐槽核对
    detail = client.get(f"/api/reports/{rid}/simulation-runs/{body['runId']}",
                        params={"user": "tester"}).json()
    result = detail["result"]
    got_set = {(comp, slot, src) for comp, res in result["components"].items()
               for slot, r in res["slotResults"].items()
               for src in [r.get("source") or ("simulated")]}
    assert got_set == expected_set, f"槽位集合精确匹配（实际 {got_set}）"
    # ---- 独立预期（规范级，不经被测供数入口 resolve_component_supply）----
    # 绑定槽：离线生成器固定参照窗（与前端同夹具，确定性）。
    from app.services.offline_binding import binding_rows as _rows
    expected_query = {"objects": ["demo-chiller-a"], "point": "temperature",
                      "period": "yesterday", "interval": "1h", "limit": 20,
                      "scenario": "normal", "aggregation": "avg"}
    expected_rows = _rows(expected_query, "numeric-aggr")["rows"]
    assert len(expected_rows) == 20 and expected_rows, "独立预期可重建"
    # 模拟槽：冻结锚点显式算出昨日绝对窗（2026-12-19 00:00 → 12-20 00:00），
    # 经绝对窗解析分支直接行生成——与运行器的 period 锚点供数入口不同路径。
    from app.services import simulated_data
    win_end = frozen.replace(hour=0, minute=0, second=0, microsecond=0)
    win_start = win_end - timedelta(days=1)
    sim_spec = simulated_data.build_supply(
        json.loads(json.dumps(comp_demo_def)), period="yesterday",
        window={"start": clock.iso(win_start), "end": clock.iso(win_end)})
    sim_expected_rows = (sim_spec["results"].get("demoSlot") or {}).get("rows") or []
    assert len(sim_expected_rows) == 24, \
        f"冻结昨日窗=24 小时桶独立预期（实际 {len(sim_expected_rows)}）"
    assert all(r.get("value") is not None for r in sim_expected_rows), "独立预期值非空"

    # ---- T05 同一比较函数：来源/演示标记/状态/完整时间+全部数值 ----
    def _assert_slot(slot, exp_rows, *, source, demo, label):
        assert slot.get("source") == source, f"{label} 来源={source}"
        assert bool(slot.get("demo")) is demo, f"{label} 演示标记={demo}"
        assert slot.get("status") not in ("error", "empty"), f"{label} 状态非 error/empty"
        assert [(r["time"], r["value"]) for r in slot.get("rows") or []] == \
            [(r["time"], r["value"]) for r in exp_rows], \
            f"{label} 完整时间轴+全部数值逐一相等（非长度断言）"

    def _assert_materialized(mat, exp_rows, label):
        assert mat["options"]["xAxis"]["data"] == [r["time"] for r in exp_rows], \
            f"{label} 物化轴=完整时间轴"
        assert mat["options"]["series"][0]["data"] == [r["value"] for r in exp_rows], \
            f"{label} 物化系列=预期值序列（全量）"

    comp_a_slot = result["components"]["comp-a"]["slotResults"]["temperatureTrend"]
    comp_demo_slot = result["components"]["comp-demo"]["slotResults"]["demoSlot"]
    _assert_slot(comp_a_slot, expected_rows, source="bound", demo=False, label="绑定槽")
    _assert_slot(comp_demo_slot, sim_expected_rows, source="simulated", demo=True, label="模拟槽")
    # materialized：从物化配置读完整轴和每条 series（两组件）
    _assert_materialized(result["components"]["comp-a"]["materialized"], expected_rows, "comp-a")
    _assert_materialized(result["components"]["comp-demo"]["materialized"], sim_expected_rows, "comp-demo")
    # ---- 负对照：改中间值 / 缺一槽 / 轴错位 / 漏物化，同一比较函数必败 ----
    def _expect_fail(fn, why):
        try:
            fn()
        except AssertionError:
            return
        raise AssertionError(f"负例未被同一判据发现：{why}")

    tampered = [dict(r) for r in expected_rows]
    tampered[len(tampered) // 2]["value"] = 999999.0
    _expect_fail(lambda: _assert_slot(comp_a_slot, tampered,
                                      source="bound", demo=False, label="篡改"), "改中间一点")
    _expect_fail(lambda: _assert_slot({"rows": None}, expected_rows,
                                      source="bound", demo=False, label="缺槽"), "缺一个槽")
    mis_mat = json.loads(json.dumps(result["components"]["comp-a"]["materialized"]))
    mis_mat["options"]["xAxis"]["data"] = list(reversed(mis_mat["options"]["xAxis"]["data"]))
    _expect_fail(lambda: _assert_materialized(mis_mat, expected_rows, "轴错位"), "轴错位")
    unfilled = json.loads(json.dumps(result["components"]["comp-a"]["materialized"]))
    unfilled["options"]["series"][0]["data"] = []
    _expect_fail(lambda: _assert_materialized(unfilled, expected_rows, "漏物化"), "漏物化")
    assert expected_set - {("comp-demo", "demoSlot", "simulated")} != got_set, \
        "遗漏一槽会被集合判据发现"
    # 重开 Store 归档分别核对（第三处一致，仍用同一比较函数）
    assert detail["status"] == "completed" and detail["result"]["failures"] == []
    store.close()
    from app.storage.sqlite_store import Store as _S
    fresh = _S(settings.session_db_path)
    row = fresh.get_simulation_run(body["runId"])
    assert row["status"] == "completed"
    assert row["result"] and row["result"]["failures"] == []
    assert row["result"]["components"] == detail["result"]["components"], "Store 归档与详情逐字段一致"
    _assert_slot(row["result"]["components"]["comp-a"]["slotResults"]["temperatureTrend"],
                 expected_rows, source="bound", demo=False, label="Store重开绑定槽")
    _assert_slot(row["result"]["components"]["comp-demo"]["slotResults"]["demoSlot"],
                 sim_expected_rows, source="simulated", demo=True, label="Store重开模拟槽")
    fresh.close()


# ---------------------------------------------------------------------------
# R26：异常运行归档（empty/error/混合/运行器崩溃）
# ---------------------------------------------------------------------------

def test_r26_failure_archive_and_runner_crash(tmp_path, monkeypatch):
    """发布完成后在运行供数边界注入 empty、error、混合成功与失败；保留真实
    归档代码；单独让运行器抛可识别异常核对 failed/error/结束时间/唯一运行
    记录/重读一致/发布快照未损坏。"""
    import app.services.trial_service as trial_service
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R26", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    # 三次复审 §4.3：快照必须含两个可区分槽——加 comp-demo（允许演示的未绑定槽）
    state = client.get(f"/api/reports/{rid}", params={"user": "tester"}).json()
    definition = json.loads(json.dumps(state["template"], ensure_ascii=False))
    definition["sections"].append({
        "id": "comp-demo", "title": "演示槽", "type": "line",
        "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
        "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                    "series": [{"type": "line", "data": [1]}]},
        "dataSlots": [{"id": "demoSlot", "label": "演示", "description": "", "shape": "line",
                       "valueType": "rows", "required": False, "format": "text",
                       "precision": 1, "unit": "", "persisted": True}],
        "slotReferences": [{"path": [], "slot": "chart", "slotId": "demoSlot",
                            "targetType": "line"}]})
    saved_v2 = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                           json={"template": definition, "baseVersion": 1, "summary": "v2双组件"})
    assert saved_v2.status_code == 200
    v2 = int(store.get_report(rid)["current_version"])
    pub = _pub(client, rid, v2, sample_mode=True)
    assert pub.status_code == 200, pub.text[:200]
    pub_id = pub.json()["publicationId"]
    snap_before = json.loads(json.dumps(store.get_publication(pub_id)["snapshot"]))

    original_resolve = trial_service.resolve_component_supply
    runs_seen = []

    def _inject(kind):
        """按 kind 注入供数边界故障；隔离其他组件（调用真实实现）。"""
        def _hooked(comp_for_supply, *, period="yesterday", report_id=""):
            real = original_resolve(comp_for_supply, period=period, report_id=report_id)
            comp_id = comp_for_supply.get("id")
            if kind == "mixed" and comp_id == "comp-demo":
                # 三次复审 §4.3：另一组件/槽位注入失败（隔离注入）
                results = dict(real.get("results") or {})
                if "demoSlot" in results:
                    # 失败结果不残留成功数据：rows/value 清空（与 offline_binding
                    # 真实 error 发射同形：rows=[]、rows 清空）
                    results["demoSlot"] = {**results["demoSlot"], "status": "error",
                                           "error": "R26混合注入：demoSlot 查询失败",
                                           "rows": [], "value": None}
                    return {**real, "results": results}
                return real
            if comp_id != "comp-a":
                return real
            runs_seen.append(comp_id)
            results = dict(real.get("results") or {})
            slot = results.get("temperatureTrend")
            if not slot:
                return real
            if kind == "empty":
                slot["status"] = "empty"
            elif kind == "error":
                slot["status"] = "error"
                slot["error"] = "注入绑定查询失败"
            elif kind == "mixed":
                slot.pop("status", None)   # comp-a 成功保留
            return {**real, "results": results}
        return _hooked

    # ① empty
    with monkeypatch.context() as m:
        m.setattr(trial_service, "resolve_component_supply", _inject("empty"))
        r1 = _run(client, rid, pub_id)
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["status"] == "completed_with_failures", b1["status"]
    assert len(b1["failures"]) == 1
    f = b1["failures"][0]
    assert f["componentId"] == "comp-a" and f["slotId"] == "temperatureTrend"
    assert f["kind"] == "empty", f"kind=empty（实际 {f['kind']}）"
    assert "无数据" in f["message"]

    # ② error（保留成功槽不被覆盖）
    with monkeypatch.context() as m:
        m.setattr(trial_service, "resolve_component_supply", _inject("error"))
        r2 = _run(client, rid, pub_id)
    b2 = r2.json()
    assert b2["status"] == "completed_with_failures"
    f2 = b2["failures"][0]
    assert f2["kind"] == "bound_error" and "注入绑定查询失败" in f2["message"]
    detail2 = client.get(f"/api/reports/{rid}/simulation-runs/{b2['runId']}",
                         params={"user": "tester"}).json()
    comp_res = detail2["result"]["components"]["comp-a"]["slotResults"]["temperatureTrend"]
    # error 槽不伪装成功值；comp-demo 槽保持成功（隔离未指定组件）
    assert comp_res.get("status") == "error"

    # ③ 混合：comp-a 真实成功 + comp-demo 注入失败 → completed_with_failures
    # 恰一个失败（ID/kind/消息正确），成功槽完整数据与物化保持
    with monkeypatch.context() as m:
        m.setattr(trial_service, "resolve_component_supply", _inject("mixed"))
        r3 = _run(client, rid, pub_id)
    b3 = r3.json()
    assert b3["status"] == "completed_with_failures", b3["status"]
    assert len(b3["failures"]) == 1, f"失败清单恰好一个（实际 {len(b3['failures'])}）"
    f3 = b3["failures"][0]
    assert f3["componentId"] == "comp-demo" and f3["slotId"] == "demoSlot", \
        f"失败落注入的组件/槽位（实际 {f3}）"
    assert f3["kind"] == "bound_error" and "demoSlot 查询失败" in f3["message"]
    # 失败结果不残留成功数据（error 槽 rows 清空）
    d3 = client.get(f"/api/reports/{rid}/simulation-runs/{b3['runId']}",
                    params={"user": "tester"}).json()
    demo_slot = d3["result"]["components"]["comp-demo"]["slotResults"]["demoSlot"]
    assert demo_slot.get("status") == "error" and not (demo_slot.get("rows") or []), \
        "失败槽不残留成功数据"
    a_slot = d3["result"]["components"]["comp-a"]["slotResults"]["temperatureTrend"]
    assert a_slot.get("rows"), "成功槽完整数据保持"
    assert d3["result"]["components"]["comp-a"]["materialized"]["options"]["series"][0]["data"], \
        "成功组件物化保持"
    assert runs_seen.count("comp-a") == 3, "注入钩子三次均实际命中 comp-a"

    # ④ 运行器抛可识别异常（按 main.py 内运行时导入位置注入）
    def _boom(*a, **kw):
        raise RuntimeError("R26注入运行器崩溃")

    with monkeypatch.context() as m:
        m.setattr(trial_service, "resolve_component_supply", _boom)
        r4 = _run(client, rid, pub_id)
    b4 = r4.json()
    assert b4["status"] == "failed", b4["status"]
    assert b4["failures"] == []
    # error/结束时间在归档详情（POST 响应只回状态摘要）
    crash_detail = client.get(f"/api/reports/{rid}/simulation-runs/{b4['runId']}",
                              params={"user": "tester"}).json()
    assert "RuntimeError" in (crash_detail.get("error") or "") \
        and "R26注入运行器崩溃" in (crash_detail.get("error") or "")
    assert crash_detail.get("finished_at"), "failed 运行有结束时间"
    # 唯一运行记录（4 条）且重读一致；发布快照未损坏
    runs = client.get(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"}).json()["runs"]
    assert len(runs) == 4, f"恰 4 条运行记录（实际 {len(runs)}）"
    again = client.get(f"/api/reports/{rid}/simulation-runs/{b4['runId']}",
                       params={"user": "tester"}).json()
    assert again["status"] == "failed" and again.get("error") == crash_detail.get("error")
    snap_after = json.loads(json.dumps(store.get_publication(pub_id)["snapshot"]))
    assert snap_after == snap_before, "发布快照未被运行故障损坏"
    store.close()


# ---------------------------------------------------------------------------
# R27：两次运行的归档隔离（互不可换）
# ---------------------------------------------------------------------------

def test_r27_two_runs_archives_isolated(tmp_path, monkeypatch):
    """两个发布、两次运行（绑定/窗口/序列可辨）；保存原始归档后修改当前
    设计/绑定/窗口并重开 Store，按 runId 查回完整比较——两条结果有差异且
    不可互换。"""
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R27", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    # v1：昨日窗口（默认）发布 A
    pub_a = _pub(client, rid, 1, comment="A-昨日")
    a_id = pub_a.json()["publicationId"]
    # v2：绝对窗 + 序列可辨数据发布 B
    v1_definition = store.get_definition(rid, 1)
    v2_def = json.loads(json.dumps(v1_definition))
    comp_a = v2_def["sections"][0]
    comp_a["options"]["series"][0]["data"] = [31, 32, 33]
    q = comp_a["dataBindings"]["inputs"][0]["query"]
    q["period"] = "custom"
    q["start"] = "2026-12-01T00:00"
    q["end"] = "2026-12-02T00:00"
    saved = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                        json={"template": v2_def, "baseVersion": 1, "summary": "v2绝对窗"})
    assert saved.status_code == 200
    v2 = int(store.get_report(rid)["current_version"])
    pub_b = _pub(client, rid, v2, comment="B-绝对窗")
    b_id = pub_b.json()["publicationId"]
    # 激活 A → 运行；激活 B → 运行（各自快照）
    client.post(f"/api/reports/{rid}/publications/{a_id}/activate",
                params={"user": "tester"}, json={"enable": True})
    run_a = _run(client, rid, a_id)
    client.post(f"/api/reports/{rid}/publications/{b_id}/activate",
                params={"user": "tester"}, json={"enable": True})
    run_b = _run(client, rid, b_id)
    assert run_a.json()["status"] == "completed" and run_b.json()["status"] == "completed"
    assert run_a.json()["publicationId"] == a_id and run_b.json()["publicationId"] == b_id
    assert run_a.json()["designVersion"] == 1 and run_b.json()["designVersion"] == v2
    # 原始归档深拷贝留存
    archive_a = json.loads(json.dumps(client.get(
        f"/api/reports/{rid}/simulation-runs/{run_a.json()['runId']}",
        params={"user": "tester"}).json()))
    archive_b = json.loads(json.dumps(client.get(
        f"/api/reports/{rid}/simulation-runs/{run_b.json()['runId']}",
        params={"user": "tester"}).json()))
    rows_a = archive_a["result"]["components"]["comp-a"]["slotResults"]["temperatureTrend"]["rows"]
    rows_b = archive_b["result"]["components"]["comp-a"]["slotResults"]["temperatureTrend"]["rows"]
    assert rows_a != rows_b, "两条原始结果有差异（窗口可辨）"
    assert archive_a["snapshot_id"] != archive_b["snapshot_id"]
    assert archive_a["publication"]["designVersion"] == 1
    assert archive_b["publication"]["designVersion"] == v2
    # 修改当前设计/绑定/窗口（v3），再重开 Store
    v3_def = json.loads(json.dumps(store.get_definition(rid, v2)))
    v3_def["title"] = "R27v3"
    v3_def["sections"][0]["dataBindings"]["inputs"][0]["query"]["limit"] = 5
    saved3 = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                         json={"template": v3_def, "baseVersion": v2, "summary": "v3改窗"})
    assert saved3.status_code == 200
    store.close()
    from app.storage.sqlite_store import Store as _S
    fresh = _S(settings.session_db_path)
    # 按 runId 完整比较各自归档
    again_a = fresh.get_simulation_run(archive_a["run_id"])
    again_b = fresh.get_simulation_run(archive_b["run_id"])
    assert again_a["result"]["components"] == archive_a["result"]["components"], \
        "runA 归档与原始一致"
    assert again_b["result"]["components"] == archive_b["result"]["components"], \
        "runB 归档与原始一致"
    assert again_a["snapshot_id"] == a_id and again_b["snapshot_id"] == b_id
    # 互不可换：归档不能对调
    assert again_a["result"] != again_b["result"]
    pa = fresh.get_publication(again_a["snapshot_id"])
    pb = fresh.get_publication(again_b["snapshot_id"])
    assert pa["design_version"] == 1 and pb["design_version"] == v2
    assert pa["snapshot"]["definition"] != pb["snapshot"]["definition"], "两个发布快照可辨"
    # 三次复审 §4.3：各自**冻结绑定**快照也要比对（防止只比 components/版本号）
    pa_snap = json.loads(json.dumps(pa["snapshot"]))
    pb_snap = json.loads(json.dumps(pb["snapshot"]))
    assert pa_snap["bindings"] != pb_snap["bindings"], "两次发布的冻结绑定可区分"
    assert pa_snap["definition"]["sections"][0]["dataBindings"]["inputs"][0]["query"]["period"] == "yesterday", \
        "A 冻结查询窗口=yesterday"
    assert pb_snap["definition"]["sections"][0]["dataBindings"]["inputs"][0]["query"]["period"] == "custom", \
        "B 冻结查询窗口=custom"
    fresh.close()


# ===========================================================================
# 三次复审（20261220 任务书 §4.1）：发布原子性、expected 条件启停/运行、
# 运行列表历史身份
# ===========================================================================

def test_r23_publish_atomic(tmp_path, monkeypatch):
    """发布编号分配、插入快照与可选激活置于一次短写事务；激活失败回滚——
    新连接复读：B 不存在、A 仍唯一活动、草稿与旧归档原样。"""
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R23原子", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    pub_a = _pub(client, rid, 1, comment="A")
    assert pub_a.status_code == 200
    a_id = pub_a.json()["publicationId"]
    before_rows = json.loads(json.dumps(store.list_publications(rid)))
    before_version = int(store.get_report(rid)["current_version"])
    # 故障注入：真实插入后、激活提交前抛错（事务回滚）
    from app.storage.sqlite_store import Store as _Store
    saved_activate = _Store.activate_publication

    def _boom(self, report_id, publication_id, enabled, now, conn=None):
        raise RuntimeError("R23注入激活失败")   # 真实插入后、激活提交前抛错→事务回滚

    _Store.activate_publication = _boom
    try:
        failed = _pub(client, rid, 1, comment="B-应回滚")
    finally:
        _Store.activate_publication = saved_activate
    assert failed.status_code == 500, f"激活失败→500（实际 {failed.status_code}）"
    # 新连接复读（app 连接保持打开，后续用例继续走 HTTP）
    fresh = _Store(settings.session_db_path)
    rows = fresh.list_publications(rid)
    assert len(rows) == 1, f"B 已回滚（实际 {len(rows)} 条）"
    assert rows[0]["publication_id"] == a_id and rows[0]["active"] == 1, "A 仍唯一活动"
    assert json.loads(json.dumps(rows)) == before_rows, "旧归档逐字段原样"
    assert int(fresh.get_report(rid)["current_version"]) == before_version, "草稿不变"
    # activate=False：仅插入非活动记录，A 仍唯一活动
    pub_c = _pub(client, rid, 1, comment="C-不激活", activate=False, enable=False)
    assert pub_c.status_code == 200, pub_c.text[:200]
    assert pub_c.json()["active"] is False and pub_c.json()["enabled"] is False
    rows = fresh.list_publications(rid)
    assert [r["publication_id"] for r in rows if r["active"] == 1] == [a_id], "C 未抢活动"
    assert rows[0]["label"] == "R-001" and rows[-1]["label"] == "R-002", "编号事务内分配且可区分"
    fresh.close()
    store.close()


def test_r23_concurrent_publish(tmp_path, monkeypatch):
    """T06（20261221 任务书 §2）：真实双连接并发发布。

    两个客户端分别持有同库的**独立 Store（两条独立 SQLite 连接）**；生产写
    事务前放置可验证的同步屏障（发布处理器在开事务前取
    ``now = clock.iso(clock.now())``，两线程在该生产代码点汇合后才各自进入
    BEGIN IMMEDIATE 写事务）。两边均成功；fresh Store（第三条独立连接）读到
    两个不同编号、两个唯一快照且恰一个活动发布。发布中途激活失败整笔回滚由
    test_r23_publish_atomic 保留。"""
    import threading
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R23并发", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    # 第二条独立连接：同库另开 Store + 独立 app/client（与 test_r23_publish_atomic
    # 的独立连接注入同法；每线程只用自己那一份，不共享连接）。
    from app.main import create_app
    store2 = Store(settings.session_db_path)
    client2 = TestClient(create_app(settings=settings, store=store2),
                         raise_server_exceptions=False)
    # 生产写事务前的可验证屏障：publish 处理器唯一前置时钟点。
    from app.services import clock as clock_mod
    real_iso = clock_mod.iso
    barrier = threading.Barrier(2, timeout=10)

    def _sync_iso(now):
        barrier.wait()          # 双连接都到达"即将开写事务"的生产代码点再放行
        return real_iso(now)

    monkeypatch.setattr(clock_mod, "iso", _sync_iso)
    results: dict[int, dict] = {}
    errors: list[str] = []

    def _worker(tag, cl):
        try:
            resp = _pub(cl, rid, 1, comment=f"并发{tag}")
            results[tag] = resp.json()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{tag}:{exc}")

    t1 = threading.Thread(target=_worker, args=(1, client))
    t2 = threading.Thread(target=_worker, args=(2, client2))
    t1.start(); t2.start(); t1.join(30); t2.join(30)
    monkeypatch.undo()
    store2.close()
    assert not errors, errors
    labels = sorted(results[t]["label"] for t in results)
    assert labels == ["R-001", "R-002"], f"并发编号可区分（实际 {labels}）"
    ids = {results[t]["publicationId"] for t in results}
    assert len(ids) == 2, "两笔唯一发布 ID（唯一快照）"
    # fresh Store（第三条独立连接）权威核对
    store.close()
    from app.storage.sqlite_store import Store as _S
    fresh = _S(settings.session_db_path)
    rows = fresh.list_publications(rid)
    assert sorted(r["label"] for r in rows) == ["R-001", "R-002"], \
        "fresh Store 读到两个不同编号"
    assert len({r["publication_id"] for r in rows}) == 2, "两个唯一快照"
    assert len([r for r in rows if r["active"] == 1]) == 1, "仅一个活动发布"
    fresh.close()


def test_r24_expected_active(tmp_path, monkeypatch):
    """启停携带 expectedActivePublicationId/expectedEnabled：漂移 409 零落库；
    目标属于他报视为漂移；无 expected 字段保持旧语义（显式切换/兼容）。"""
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R24期望", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    pub_a = _pub(client, rid, 1, comment="A")
    a_id = pub_a.json()["publicationId"]
    # 条件停用：期望 A 活动 + 当前启用 → 成功
    off = client.post(f"/api/reports/{rid}/publications/{a_id}/activate",
                      params={"user": "tester"},
                      json={"enable": False, "expectedActivePublicationId": a_id,
                            "expectedEnabled": True})
    assert off.status_code == 200, off.text[:200]
    row = next(p for p in client.get(f"/api/reports/{rid}/publications",
                                     params={"user": "tester"}).json()["publications"]
               if p["publicationId"] == a_id)
    assert row["active"] is True and row["enabled"] is False
    # 期望漂移：期望活动=B（实际 A）→ 409 ACTIVE_PUBLICATION_CHANGED 零落库
    drifted = client.post(f"/api/reports/{rid}/publications/{a_id}/activate",
                          params={"user": "tester"},
                          json={"enable": True, "expectedActivePublicationId": "pub-不存在"})
    assert drifted.status_code == 409 and _codes(drifted) == "ACTIVE_PUBLICATION_CHANGED"
    row = next(p for p in client.get(f"/api/reports/{rid}/publications",
                                     params={"user": "tester"}).json()["publications"]
               if p["publicationId"] == a_id)
    assert row["enabled"] is False, "漂移拒绝零落库"
    # 期望启用状态漂移：expectedEnabled=False（实际 False→已达目标幂等）→ 成功且无反向写
    idem = client.post(f"/api/reports/{rid}/publications/{a_id}/activate",
                       params={"user": "tester"},
                       json={"enable": False, "expectedActivePublicationId": a_id,
                             "expectedEnabled": False})
    assert idem.status_code == 200, "已达目标状态幂等返回"
    # 无 expected 字段：显式切回启用（旧语义兼容）
    legacy = client.post(f"/api/reports/{rid}/publications/{a_id}/activate",
                         params={"user": "tester"}, json={"enable": True})
    assert legacy.status_code == 200
    # 跨报表 expected：B 报的 A' ID → 漂移 409，A 不变
    other = client.post("/api/reports", params={"user": "tester"},
                        json={"name": "R24他报", "template": template_with(bound_line_component())}
                        ).json()["reportId"]
    pub_o = _pub(client, other, 1)
    o_id = pub_o.json()["publicationId"]
    cross = client.post(f"/api/reports/{rid}/publications/{a_id}/activate",
                        params={"user": "tester"},
                        json={"enable": False, "expectedActivePublicationId": o_id})
    assert cross.status_code == 409, "expected 属他报按漂移拒绝"
    row = next(p for p in client.get(f"/api/reports/{rid}/publications",
                                     params={"user": "tester"}).json()["publications"]
               if p["publicationId"] == a_id)
    assert row["enabled"] is True, "跨报漂移零落库"
    store.close()


def test_r25_expected_active(tmp_path, monkeypatch):
    """运行携带 expectedActivePublicationId：用户确认运行 A、当前已切 B → 409
    零归档；无 expected 保持旧语义（含显式快照运行）。"""
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R25期望", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    pub_a = _pub(client, rid, 1, comment="A")
    a_id = pub_a.json()["publicationId"]
    # v2 + 发布 B 并激活（切换）
    v1 = store.get_definition(rid, 1)
    saved = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                        json={"template": json.loads(json.dumps(v1)) | {"title": "R25v2"},
                              "baseVersion": 1, "summary": "v2"})
    assert saved.status_code == 200
    pub_b = _pub(client, rid, 2, comment="B")
    b_id = pub_b.json()["publicationId"]
    # 用户确认运行 A（expected=A），当前活动已是 B → 409 零归档
    drifted = client.post(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"},
                          json={"publicationId": a_id, "expectedActivePublicationId": a_id})
    assert drifted.status_code == 409 and _codes(drifted) == "ACTIVE_PUBLICATION_CHANGED"
    mismatched = client.post(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"},
                             json={"publicationId": a_id, "expectedActivePublicationId": b_id})
    assert mismatched.status_code == 409 and _codes(mismatched) == "ACTIVE_PUBLICATION_CHANGED"
    runs = client.get(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"}).json()["runs"]
    assert len(runs) == 0, "漂移拒绝零归档"
    # 无 expected：显式快照运行 A（旧语义保留，A 已停用？A enabled=True activate 切到 B 后 A active=0 但 enabled 保留）
    legacy = client.post(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"},
                         json={"publicationId": a_id})
    # A 的 enabled 在发布时为 True，切活动不改他人 enabled → 仍可按快照运行
    assert legacy.status_code == 200, f"旧语义显式快照运行保留（实际 {legacy.status_code} {legacy.text[:160]})"
    assert legacy.json()["publicationId"] == a_id
    # 期望=当前活动 B → 正常运行 B
    ok = client.post(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"},
                     json={"publicationId": b_id, "expectedActivePublicationId": b_id})
    assert ok.status_code == 200 and ok.json()["publicationId"] == b_id
    runs = client.get(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"}).json()["runs"]
    assert len(runs) == 2, "恰两条归档（漂移那条不存在）"
    store.close()


def test_r23_switch_disabled_historical(tmp_path, monkeypatch):
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", json={
        "name": "切换历史发布", "template": template_with(bound_line_component()),
    }).json()["reportId"]
    a = _pub(client, rid, 1, comment="A", activate=False)
    assert a.status_code == 200 and a.json()["enabled"] is False
    definition = store.get_definition(rid, 1)
    saved = client.post(f"/api/reports/{rid}/definitions", json={
        "template": {**definition, "title": "v2"}, "baseVersion": 1, "summary": "v2",
    })
    assert saved.status_code == 200, saved.text
    b = _pub(client, rid, 2, comment="B")
    assert b.status_code == 200 and b.json()["enabled"] is True
    a_id, b_id = a.json()["publicationId"], b.json()["publicationId"]
    path = f"/api/reports/{rid}/publications/{a_id}/activate"
    body = {"enable": True, "expectedActivePublicationId": b_id, "expectedActiveEnabled": True}
    store.set_publication_enabled(b_id, False, FIXED_NOW)
    stale = client.post(path, json=body)
    assert stale.status_code == 409 and _codes(stale) == "ENABLE_STATE_CHANGED"
    assert store.active_publication(rid)["publication_id"] == b_id
    assert not store.get_publication(a_id)["enabled"]

    store.set_publication_enabled(b_id, True, FIXED_NOW)
    switched = client.post(path, json=body)
    assert switched.status_code == 200, switched.text
    assert switched.json()["publicationId"] == a_id and switched.json()["enabled"] is True
    assert switched.json()["designVersion"] == 1
    fresh = Store(settings.session_db_path)
    try:
        assert [r["publication_id"] for r in fresh.list_publications(rid) if r["active"]] == [a_id]
        assert fresh.get_definition(rid, 2)["title"] == "v2"
        assert fresh.get_definition(rid, 3) is None
    finally:
        fresh.close()
        store.close()


@pytest.mark.parametrize("action", ["toggle", "run-disabled", "run-switched"])
def test_publication_state_change_before_write_transaction(tmp_path, monkeypatch, action):
    """用独立连接在生产入口即将开启写事务时提交竞争变更。"""
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", json={
        "name": "发布并发", "template": template_with(bound_line_component()),
    }).json()["reportId"]
    a = _pub(client, rid, 1, comment="A")
    b = _pub(client, rid, 1, comment="B", activate=False)
    assert a.status_code == b.status_code == 200
    a_id, b_id = a.json()["publicationId"], b.json()["publicationId"]
    competitor = Store(settings.session_db_path)
    original_transaction = store.transaction
    swapped = False

    @contextmanager
    def commit_competitor_first():
        nonlocal swapped
        if not swapped:
            swapped = True
            if action == "run-switched":
                assert competitor.activate_publication(rid, b_id, True, FIXED_NOW)
            else:
                competitor.set_publication_enabled(a_id, False, FIXED_NOW)
        with original_transaction() as conn:
            yield conn

    try:
        with monkeypatch.context() as patch:
            patch.setattr(store, "transaction", commit_competitor_first)
            if action == "toggle":
                resp = client.post(f"/api/reports/{rid}/publications/{a_id}/activate", json={
                    "enable": True, "expectedActivePublicationId": a_id, "expectedEnabled": True,
                })
                expected_code = "ENABLE_STATE_CHANGED"
            else:
                resp = client.post(f"/api/reports/{rid}/simulation-runs", json={
                    "publicationId": a_id, "expectedActivePublicationId": a_id,
                })
                expected_code = ("ACTIVE_PUBLICATION_CHANGED" if action == "run-switched"
                                 else "PUBLICATION_DISABLED")
        assert swapped, "竞争连接必须已提交"
        assert resp.status_code == 409, resp.text
        assert _codes(resp) == expected_code
        assert competitor.list_simulation_runs(rid) == []
        if action == "run-switched":
            assert competitor.active_publication(rid)["publication_id"] == b_id
        else:
            assert competitor.active_publication(rid)["publication_id"] == a_id
            assert not competitor.get_publication(a_id)["enabled"]
    finally:
        competitor.close()
        store.close()


def test_r25_registered_run_survives_later_switch(tmp_path, monkeypatch):
    from app.services import simulation_runner
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", json={
        "name": "登记后切换发布", "template": template_with(bound_line_component()),
    }).json()["reportId"]
    a = _pub(client, rid, 1, comment="A")
    b = _pub(client, rid, 1, comment="B", activate=False)
    assert a.status_code == b.status_code == 200
    a_id, b_id = a.json()["publicationId"], b.json()["publicationId"]
    competitor = Store(settings.session_db_path)
    run_snapshot = simulation_runner.run_publication_snapshot

    def switch_after_registration(snapshot, *, report_id):
        rows = competitor.list_simulation_runs(rid)
        assert [(r["snapshot_id"], r["status"]) for r in rows] == [(a_id, "running")]
        assert snapshot["publicationId"] == a_id and report_id == rid
        assert competitor.activate_publication(rid, b_id, True, FIXED_NOW)
        return run_snapshot(snapshot, report_id=report_id)

    try:
        monkeypatch.setattr(simulation_runner, "run_publication_snapshot", switch_after_registration)
        resp = client.post(f"/api/reports/{rid}/simulation-runs", json={
            "publicationId": a_id, "expectedActivePublicationId": a_id,
        })
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "completed", resp.text
        assert competitor.active_publication(rid)["publication_id"] == b_id
        assert [(r["run_id"], r["snapshot_id"], r["status"]) for r in competitor.list_simulation_runs(rid)] == [
            (resp.json()["runId"], a_id, "completed"),
        ]
    finally:
        competitor.close()
        store.close()


def test_r27_run_list_identity(tmp_path, monkeypatch):
    """运行列表的 label/design_version 按 snapshot_id 关联的**历史发布**补齐；
    发布记录缺失时占位 None 且旧记录可查；不拿当前设计版填旧运行。"""
    from tests.test_component_capability_gaps import bound_line_component, template_with
    client, store, settings = _client(tmp_path, monkeypatch)
    rid = client.post("/api/reports", params={"user": "tester"},
                      json={"name": "R27列表", "template": template_with(bound_line_component())}
                      ).json()["reportId"]
    pub_a = _pub(client, rid, 1, comment="A")
    a_id = pub_a.json()["publicationId"]
    v1 = store.get_definition(rid, 1)
    saved = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                        json={"template": json.loads(json.dumps(v1)) | {"title": "R27v2"},
                              "baseVersion": 1, "summary": "v2"})
    assert saved.status_code == 200
    pub_b = _pub(client, rid, 2, comment="B")
    b_id = pub_b.json()["publicationId"]
    run_a = _run(client, rid, a_id).json()
    run_b = _run(client, rid, b_id).json()
    runs = client.get(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"}).json()["runs"]
    by_id = {r["run_id"]: r for r in runs}
    assert by_id[run_a["runId"]]["label"] == "R-001" and by_id[run_a["runId"]]["design_version"] == 1, \
        "runA 身份=历史发布 A"
    assert by_id[run_b["runId"]]["label"] == "R-002" and by_id[run_b["runId"]]["design_version"] == 2, \
        "runB 身份=历史发布 B（非当前设计版）"
    assert by_id[run_a["runId"]]["snapshot_id"] == a_id and by_id[run_b["runId"]]["snapshot_id"] == b_id
    # 旧记录缺发布：删除发布行 → 占位 None 且运行记录可查
    store._q("DELETE FROM publication_snapshots WHERE publication_id = ?", (a_id,), commit=True) \
        if False else store._q("DELETE FROM publication_snapshots WHERE publication_id = ?", (a_id,))
    store.conn.commit()
    runs = client.get(f"/api/reports/{rid}/simulation-runs", params={"user": "tester"}).json()["runs"]
    by_id = {r["run_id"]: r for r in runs}
    assert by_id[run_a["runId"]]["label"] is None and by_id[run_a["runId"]]["design_version"] is None, \
        "缺失发布占位 None"
    assert by_id[run_b["runId"]]["label"] == "R-002", "B 记录不受影响"
    detail = client.get(f"/api/reports/{rid}/simulation-runs/{run_a['runId']}",
                        params={"user": "tester"}).json()
    assert detail["run_id"] == run_a["runId"], "旧记录仍可按 runId 查"
    store.close()


# ---------------------------------------------------------------------------
# T03（20261221 任务书 §2）：R26/R27 归档首次打开——真实 Chrome 回归
# 生产 HTML/JS/CSS/ECharts；隔离 uvicorn + 隔离 Store；从列表真实点击
# 「查看快照」；禁止手动 draw/resize；断言 echarts.getInstanceByDom、真实
# canvas、完整 x 轴与每条 series 顺序及数值，收集 pageerror，保存首开截图+JSON。
# ---------------------------------------------------------------------------

_FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
_ARCHIVE_PROBE = _FRONTEND_DIR / "验证" / "l1-archive-probe.cjs"


@pytest.fixture()
def archive_service(tmp_path):
    """隔离 uvicorn + 隔离 Store（做法同 test_l1_w20_browser）。

    预置：v1 绑定折线 → v2 加演示槽组件 → 发布 v2（sampleMode 许可）→
    运行 completed（归档 materialized 为预期基准）→ v3 草稿改绑定指向空对象
    （当前供数=空，与归档 20 点可区分：若详情误用当前供数必然画空）。
    """
    import os
    import socket
    import threading
    import time
    import urllib.request

    import uvicorn

    saved = {k: os.environ.get(k) for k in ("AGENT_IMPL", "REPORT_TEST_SUPPORT")}
    os.environ["AGENT_IMPL"] = "fake"
    os.environ["REPORT_TEST_SUPPORT"] = "1"
    os.environ.pop("REPORT_LLM_API_KEY", None)
    get_settings.cache_clear()
    try:
        settings = Settings()
        settings.session_db_path = tmp_path / "r27-archive.db"
        settings.log_dir = tmp_path / "logs"
        settings.env_file_used = None
        settings.render_artifact_dir = tmp_path / "render"
        settings.render_auto = False
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        settings.render_base_url = f"http://127.0.0.1:{port}/"
        from app.main import create_app
        store = Store(settings.session_db_path)
        app = create_app(settings=settings, store=store)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                               log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{base}/api/system/info", timeout=2):
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        else:
            server.should_exit = True
            store.close()
            pytest.fail("归档探针隔离服务未能启动")

        def _req(path, payload=None):
            data = json.dumps(payload).encode("utf-8") if payload is not None else None
            req = urllib.request.Request(base + path, data=data,
                                         headers={"Content-Type": "application/json"},
                                         method="POST" if payload is not None else "GET")
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read())

        from tests.test_component_capability_gaps import bound_line_component, template_with
        rid = _req("/api/reports?user=tester",
                   {"name": "R27归档探针", "template": template_with(bound_line_component())})["reportId"]
        state = _req(f"/api/reports/{rid}?user=tester")
        definition = json.loads(json.dumps(state["template"], ensure_ascii=False))
        definition["sections"].append({
            "id": "comp-demo", "title": "演示槽", "type": "line",
            "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
            "options": {"xAxis": {"type": "category", "data": ["一"]}, "yAxis": {"type": "value"},
                        "series": [{"type": "line", "data": [1]}]},
            "dataSlots": [{"id": "demoSlot", "label": "演示", "description": "", "shape": "line",
                           "valueType": "rows", "required": False, "format": "text",
                           "precision": 1, "unit": "", "persisted": True}],
            "slotReferences": [{"path": [], "slot": "chart", "slotId": "demoSlot",
                                "targetType": "line"}]})
        saved2 = _req(f"/api/reports/{rid}/definitions?user=tester",
                      {"template": definition, "baseVersion": 1, "summary": "v2 双组件"})
        assert saved2["version"] == 2
        pub = _req(f"/api/reports/{rid}/publications?user=tester",
                   {"designVersion": 2, "comment": "R27归档探针发布", "activate": True,
                    "enable": True, "sampleMode": True})
        pub_id = pub["publicationId"]
        run = _req(f"/api/reports/{rid}/simulation-runs?user=tester", {"publicationId": pub_id})
        assert run["status"] == "completed", run
        run_id = run["runId"]
        rec = _req(f"/api/reports/{rid}/simulation-runs/{run_id}?user=tester")
        expected = {}
        for cid, cres in rec["result"]["components"].items():
            mat = cres["materialized"]
            expected[cid] = {"x": list(mat["options"]["xAxis"]["data"]),
                             "series": [{"type": s["type"], "data": list(s["data"])}
                                        for s in mat["options"]["series"]]}
        assert len(expected) == 2 and len(expected["comp-a"]["x"]) == 20, \
            f"归档预期基准就绪（双组件、绑定 20 点）：{ {k: len(v['x']) for k, v in expected.items()} }"
        assert all(len(s["data"]) == 20 for s in expected["comp-a"]["series"])
        assert all(len(s["data"]) > 0 for s in expected["comp-demo"]["series"]), "演示槽归档非空"
        # 草稿改绑定指向空对象（与归档可区分；仅保存不发布，合法）
        state = _req(f"/api/reports/{rid}?user=tester")
        definition3 = json.loads(json.dumps(state["template"], ensure_ascii=False))
        definition3["sections"][0]["dataBindings"]["inputs"][0]["query"]["objects"] = ["demo-nothing-zzz"]
        saved3 = _req(f"/api/reports/{rid}/definitions?user=tester",
                      {"template": definition3, "baseVersion": 2, "summary": "v3 草稿改空绑定"})
        assert saved3["version"] == 3
        current = _req(f"/api/reports/{rid}?user=tester")
        assert current["version"] == 3, "当前草稿与归档（v2）可区分"
        yield {"base_url": f"{base}/", "report_id": rid, "run_id": run_id,
               "expected": expected, "settings": settings, "store": store}
        server.should_exit = True
        thread.join(timeout=10)
        store.close()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        get_settings.cache_clear()


def test_r27_archive_chart_first_open(archive_service, tmp_path):
    """T03：真实 Chrome 首次打开归档详情——图表首开即绘，与预设归档逐项一致。

    旧缺陷复现口径：首开容器 810px、数据 [12,15,13]、canvas 0、页面异常
    `Cannot read properties of null (reading 'querySelectorAll')`。修后判据：
    无 pageerror；每个 .chart-example 有 echarts 实例与真实 canvas（宽>0）；
    完整 x 轴与每条 series 顺序及数值=归档 materialized（草稿已改空绑定，
    误用当前供数必然画空即失败）。探针从不调用 draw/resize。"""
    import os
    import shutil
    import subprocess
    from pathlib import Path

    env = archive_service
    out_dir = tmp_path / "probe-out"
    cmd = ["node", str(_ARCHIVE_PROBE), "--base-url", env["base_url"],
           "--report-id", env["report_id"], "--out-dir", str(out_dir)]
    proc = subprocess.run(cmd, cwd=str(_FRONTEND_DIR),
                          env={**os.environ, "NODE_PATH": str(_FRONTEND_DIR / "node_modules")},
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, f"探针失败：{proc.stdout[-600:]} {proc.stderr[-600:]}"
    result = json.loads((out_dir / "first-open.json").read_text(encoding="utf-8"))
    assert result["pageErrors"] == [], \
        f"首开无页面异常（旧缺陷 null.querySelectorAll）：{result['pageErrors']}"
    first = result["firstOpen"]
    assert first.get("previewNodeFound") and not first.get("evalError"), \
        f"详情弹窗与预览节点就绪：{json.dumps(first, ensure_ascii=False)[:300]}"
    by_comp = {c["componentPath"]: c for c in first["charts"]}
    expected = env["expected"]
    assert set(by_comp) == set(expected), f"图表组件对号：{sorted(by_comp)} vs {sorted(expected)}"
    for cid, exp in expected.items():
        got = by_comp[cid]
        assert got["hasInstance"], f"{cid} echarts.getInstanceByDom 命中实例"
        assert got["hasCanvas"] and got["canvasWidth"] > 0, \
            f"{cid} 真实 canvas 已绘制（旧缺陷 width=0）：{got['canvasWidth']}x{got['canvasHeight']}"
        assert got["clientWidth"] > 0, f"{cid} 图表容器有实际布局宽度"
        assert got["xAxis"][0] == exp["x"], \
            f"{cid} 完整时间轴与归档一致（{len(got['xAxis'][0])} 点）"
        assert len(got["series"]) == len(exp["series"]), f"{cid} series 条数与归档一致"
        for si, (gs, es) in enumerate(zip(got["series"], exp["series"])):
            assert gs["type"] == es["type"], f"{cid} series[{si}] 类型与归档一致"
            assert gs["data"] == es["data"], \
                f"{cid} series[{si}] 逐项数值与归档一致（非长度断言，{len(es['data'])} 点）"
    assert env["run_id"] in first["modalText"], "详情弹窗正文含被请求运行 ID"
    assert "#runs" in result["url"], "从运行记录页发起（正常列表路径）"
    shot = out_dir / "opened.png"
    assert shot.is_file() and shot.stat().st_size > 1000, "首开截图落盘"
    evidence_dir = Path(os.environ.get("REPORT_RENDER_ARTIFACT_DIR") or tmp_path)
    shutil.copytree(out_dir, evidence_dir / "r27-archive-first-open-evidence", dirs_exist_ok=True)
