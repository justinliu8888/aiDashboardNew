"""R1：本地报表导入映射（importKey 幂等/并发/冲突/记录丢失）。"""
from __future__ import annotations

import concurrent.futures

from fastapi.testclient import TestClient

from tests.api_helpers import browser_template, build_api, create_app_imported


def _import(env, key="src-uuid:POL-001", template=None, name="本地演示报表"):
    return env.client.post("/api/reports/import", json={
        "importKey": key, "name": name, "template": template or browser_template(),
    })


def test_import_preserves_definition(tmp_path, monkeypatch):
    """导入保留全部组件、内容、槽位与外层布局；生成服务端 v1。"""
    env = build_api(tmp_path, monkeypatch)
    template = browser_template()
    template["sections"][1]["dataSlots"] = [{
        "id": "noteSlot", "label": "备注", "description": "", "shape": "text",
        "valueType": "string", "required": True, "format": "text", "precision": 0,
        "unit": "", "persisted": True,
    }]
    template["sections"][1]["slotReferences"] = [{
        "path": [], "slot": "text:blk-1", "slotId": "noteSlot", "textToken": True,
    }]
    response = _import(env, template=template)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["imported"] is True and body["version"] == 1

    state = env.client.get(f"/api/reports/{body['reportId']}?user=tester").json()
    assert state["template"]["sections"] == template["sections"]
    assert state["template"]["accent"] == template["accent"]
    assert state["template"]["grid"] == template["grid"]
    assert state["version"] == 1


def test_import_is_idempotent(tmp_path, monkeypatch):
    """串行、并发与重启重试都只创建一份服务端报表。"""
    env = build_api(tmp_path, monkeypatch)
    first = _import(env).json()
    assert first["imported"] is True
    again = _import(env).json()
    assert again["reportId"] == first["reportId"]
    assert again["imported"] is False
    assert again["version"] == 1
    assert len(env.store.list_reports()) == 1

    # 并发导入：8 线程同 key 同定义。
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: _import(env).json(), range(8)))
    assert {r["reportId"] for r in results} == {first["reportId"]}
    assert len(env.store.list_reports()) == 1

    # 重启重试：关闭旧 Store，用同一数据库文件重建 Store 与应用。
    env.store.close()
    from app.storage.sqlite_store import Store

    fresh_store = Store(env.settings.session_db_path)
    fresh_app = create_app_imported()(settings=env.settings, store=fresh_store)
    fresh_client = TestClient(fresh_app)
    fresh_response = fresh_client.post("/api/reports/import", json={
        "importKey": "src-uuid:POL-001", "name": "本地演示报表",
        "template": browser_template(),
    })
    assert fresh_response.status_code == 200, fresh_response.text
    fresh = fresh_response.json()
    assert fresh["reportId"] == first["reportId"]
    assert fresh["imported"] is False
    reports_now = fresh_client.get("/api/reports?user=tester").json()["reports"]
    assert len(reports_now) == 1
    fresh_store.close()


def test_import_conflict_preserves_existing_report(tmp_path, monkeypatch):
    """同 key 异定义：IMPORT_CONFLICT，已有服务端报表原样保留。"""
    env = build_api(tmp_path, monkeypatch)
    first = _import(env).json()
    conflicting = browser_template()
    conflicting["title"] = "被篡改的本地副本"
    response = _import(env, template=conflicting)
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "IMPORT_CONFLICT"
    assert body["existingReportId"] == first["reportId"]
    assert body["traceId"], "R3：冲突响应也带 traceId"

    state = env.client.get(f"/api/reports/{first['reportId']}?user=tester").json()
    assert state["template"]["title"] == "验收示例报表", "已有报表不得被覆盖"


def test_server_report_missing_is_not_recreated(tmp_path, monkeypatch):
    """映射存在但服务端记录丢失：明确报不可用，不静默重建同名报表。"""
    env = build_api(tmp_path, monkeypatch)
    first = _import(env, key="src-uuid:GONE").json()

    # 场景一：映射保留、报表本体丢失（绕过 FK 直接移除，模拟异常状态）。
    second = _import(env, key="src-uuid:GONE2").json()
    env.store.conn.execute("PRAGMA foreign_keys=OFF")
    with env.store.transaction() as conn:
        conn.execute("DELETE FROM report_versions WHERE report_id = ?", (second["reportId"],))
        conn.execute("DELETE FROM reports WHERE report_id = ?", (second["reportId"],))
    env.store.conn.execute("PRAGMA foreign_keys=ON")
    response = _import(env, key="src-uuid:GONE2")
    assert response.status_code == 410, response.text
    assert response.json()["code"] == "REPORT_RECORD_MISSING"
    assert len(env.store.list_reports()) == 1, "丢失记录未被静默重建"

    # 场景二：映射与报表都被清理后，同 key 再导入视为全新导入（不复活旧 ID）。
    env.store.conn.execute("PRAGMA foreign_keys=OFF")
    with env.store.transaction() as conn:
        conn.execute("DELETE FROM report_imports WHERE import_key = ?", ("src-uuid:GONE",))
        conn.execute("DELETE FROM report_versions WHERE report_id = ?", (first["reportId"],))
        conn.execute("DELETE FROM reports WHERE report_id = ?", (first["reportId"],))
    env.store.conn.execute("PRAGMA foreign_keys=ON")
    response = _import(env, key="src-uuid:GONE")
    assert response.status_code == 200
    recreated = response.json()
    assert recreated["reportId"] != first["reportId"], "不得复活旧服务端 ID"
