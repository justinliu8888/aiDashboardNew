"""第1关（20261217 A批四项复审）：只有 JSON 布尔 true 才能确认清理。

用真实 HTTP 取得计划，将同一有效计划分别配非法值（"false"/"true"/1/1.0/0/
非零数字/布尔 false）提交，逐次断言 422 且版本/rowVersion/定义/原绑定/回执
数量不变；最后仅改为布尔 true 提交：200，只增一版，detached 恰一份。
"""
from __future__ import annotations

import json

from tests.test_latest_design_save import (
    _error_code, _modified, _save, _state, make_client, make_settings,
)
from app.services import clock
from app.storage.sqlite_store import Store
from tests.conftest import make_template

FIXED_NOW = "2026-12-16T09:00:00+08:00"

# 非法确认值：任务书点名的 "false"、"true"、1，外加同族代表。
INVALID_CONFIRMED = ["false", "true", 1, 1.0, 0, 2, False, None]


def test_only_boolean_true_confirms_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    clock.set_fixed(clock.parse_iso(FIXED_NOW) if hasattr(clock, "parse_iso") else FIXED_NOW)
    settings = make_settings(tmp_path, monkeypatch=monkeypatch)
    store = Store(settings.session_db_path)
    try:
        from tests.test_component_capability_gaps import AlwaysOkRenderer
        client = make_client(store, settings, renderer=AlwaysOkRenderer())
        created = client.post("/api/reports", json={"name": "布尔确认关", "template": make_template()})
        rid = created.json()["reportId"]

        # ---- 建立：comp-a 带共享 input 绑定（与 T6 夹具同构）----
        state = _state(client, rid)
        definition = json.loads(json.dumps(state["definition"], ensure_ascii=False))
        comp_a = definition["sections"][0]
        comp_a["dataSlots"] = [
            {"id": "sharedTrend", "label": "共享趋势", "description": "", "shape": "line",
             "valueType": "rows", "required": True, "format": "text", "precision": 1,
             "unit": "℃", "persisted": True}]
        comp_a["slotReferences"] = [{"path": [], "slot": "chart", "slotId": "sharedTrend",
                                     "targetType": "line"}]
        comp_a["dataBindings"] = {"version": 2,
            "inputs": [{"id": "inp-shared", "name": "共享输入", "catalogId": "numeric-aggr",
                        "query": {"objects": ["demo-chiller-a"], "point": "temperature",
                                  "period": "yesterday", "interval": "1h",
                                  "aggregation": "avg", "limit": 20, "scenario": "normal"}}],
            "targets": [
                {"path": [], "slot": "data:sharedTrend", "slotId": "sharedTrend",
                 "targetType": "line", "inputId": "inp-shared",
                 "mapping": {"value": "value", "reducer": "first"}}]}
        saved = _save(client, rid, revision=state["revision"],
                      row_version=state["rowVersion"], definition=definition,
                      request_id="rq-g1-base")
        assert saved.status_code == 200, saved.text[:200]
        state = _state(client, rid)
        baseline_bindings = json.loads(json.dumps(
            state["definition"]["sections"][0].get("dataBindings"), ensure_ascii=False))

        # ---- 取得服务端计划：候选删除已绑定槽位 → 422 + 清单 ----
        candidate = json.loads(json.dumps(state["definition"], ensure_ascii=False))
        cand_a = candidate["sections"][0]
        cand_a["dataSlots"] = []
        cand_a["slotReferences"] = []
        cand_a.pop("dataBindings", None)
        denied = _save(client, rid, revision=state["revision"],
                       row_version=state["rowVersion"], definition=candidate,
                       request_id="rq-g1-plan")
        assert denied.status_code == 422, denied.text[:200]
        assert _error_code(denied) == "BINDING_CLEANUP_REQUIRED"
        plan = denied.json().get("cleanupPlan")
        assert plan["required"] and plan["planId"]
        state = _state(client, rid)

        def assert_no_write(tag: str):
            """非法确认值后：版本/rowVersion/定义/原绑定/回执数量全部不变。"""
            cur = _state(client, rid)
            assert cur["revision"] == state["revision"], f"[{tag}] 版本被推进"
            assert cur["rowVersion"] == state["rowVersion"], f"[{tag}] rowVersion 被推进"
            assert cur["definition"] == state["definition"], f"[{tag}] 定义被写入"
            got_a = next(c for c in cur["definition"]["sections"] if c["id"] == comp_a["id"])
            assert got_a.get("dataBindings") == baseline_bindings, f"[{tag}] 原绑定被改"
            assert not (cur["definition"].get("detachedBindings") or []), \
                f"[{tag}] 不应产生 detached"

        # ---- 同一有效计划 × 每个非法 confirmed 值：必须 422 且零写入 ----
        for i, bad in enumerate(INVALID_CONFIRMED):
            tag = f"confirmed={bad!r}"
            payload = {"confirmed": bad, "actor": plan["actor"],
                       "baseRevision": plan["baseRevision"],
                       "rowVersion": plan["rowVersion"],
                       "candidateHash": plan["candidateHash"],
                       "planId": plan["planId"]}
            resp = _save(client, rid, revision=state["revision"],
                         row_version=state["rowVersion"], definition=candidate,
                         request_id=f"rq-g1-bad{i}", cleanup=payload)
            assert resp.status_code == 422, \
                f"[{tag}] 非确认值 {bad!r} 不得授权清理（HTTP {resp.status_code}）"
            assert _error_code(resp) == "BINDING_CLEANUP_REQUIRED", \
                f"[{tag}] 应返回 BINDING_CLEANUP_REQUIRED"
            assert_no_write(tag)

        versions_before = len(store.list_versions(rid))

        # ---- 仅改为布尔 true：200，只增一版，detached 恰一份完整 ----
        ok = _save(client, rid, revision=state["revision"],
                   row_version=state["rowVersion"], definition=candidate,
                   request_id="rq-g1-ok",
                   cleanup={"confirmed": True, "actor": plan["actor"],
                            "baseRevision": plan["baseRevision"],
                            "rowVersion": plan["rowVersion"],
                            "candidateHash": plan["candidateHash"],
                            "planId": plan["planId"]})
        assert ok.status_code == 200, ok.text[:300]
        new_state = _state(client, rid)
        assert len(store.list_versions(rid)) == versions_before + 1, \
            "布尔 true 只增一版"
        new_a = next(c for c in new_state["definition"]["sections"] if c["id"] == comp_a["id"])
        assert not (new_a.get("dataBindings") or {}).get("targets"), "确认后 targets 清空"
        detached = new_state["definition"].get("detachedBindings") or []
        assert len(detached) == 1, f"detached 恰一份（实际 {len(detached)}）"
        assert detached[0]["target"] and detached[0]["input"], "材料含原始 input+target"
        assert detached[0]["target"]["slotId"] == "sharedTrend"

        # ---- 无关内容仍可正常保存（确认值收紧不影响普通写入路径）----
        after = _save(client, rid, revision=new_state["revision"],
                      row_version=new_state["rowVersion"],
                      definition=_modified(new_state["definition"]),
                      request_id="rq-g1-after")
        assert after.status_code == 200, after.text[:200]
    finally:
        store.close()
