"""W20 浏览器定向集成探针（20261220 第二轮任务书 §3.6）。

真实临时 uvicorn + 隔离 Store + 本机 Chrome（Playwright channel=chrome）。
只覆盖 W20：真实打开已登记服务端报表 → 可见按钮确认锁定（POST
/smartReport/design/confirm）→ 刷新重开核对禁编辑 → 另开草稿（POST reopen）
→ 刷新重开核对可编辑。业务 HTTP 只被动记录不拦截；页面状态只读轮询。
前后服务端持久状态由本测试经 HTTP/Store 权威核对（状态必须来自后台）。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import pytest

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
NODE_PATH = str(FRONTEND_DIR / "node_modules")
PROBE = FRONTEND_DIR / "验证" / "l1-w20-probe.cjs"

FIXED_NOW = "2026-12-20T09:00:00+08:00"

TEMPLATE = {"title": "W20浏览器探针", "accent": "#4272ff",
            "grid": {"preset": "4x3", "columns": 4, "rows": 3},
            "sections": [
                {"id": "comp-a", "title": "文本A", "type": "text",
                 "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                 "text": {"gap": 12, "overflow": "scroll", "style": {},
                          "blocks": [{"id": "b1", "format": "plain",
                                      "content": "第一段", "style": {}}]}},
                {"id": "comp-b", "title": "趋势B", "type": "line",
                 "layout": {"x": 2, "y": 0, "w": 2, "h": 1}}]}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def w20_service(tmp_path_factory):
    """夹具自足（20261220）：隔离 uvicorn + 隔离 Store；收尾恢复环境、关停服务。"""
    import uvicorn
    tmp_path = tmp_path_factory.mktemp("l1-w20-browser")
    saved = {k: os.environ.get(k) for k in ("AGENT_IMPL", "REPORT_TEST_SUPPORT")}
    os.environ["AGENT_IMPL"] = "fake"
    os.environ["REPORT_TEST_SUPPORT"] = "1"
    os.environ.pop("REPORT_LLM_API_KEY", None)
    from app.config import Settings, get_settings
    get_settings.cache_clear()
    try:
        settings = Settings()
        settings.session_db_path = tmp_path / "w20.db"
        settings.log_dir = tmp_path / "logs"
        settings.env_file_used = None
        settings.render_artifact_dir = tmp_path / "render"
        settings.render_auto = False
        port = free_port()
        settings.render_base_url = f"http://127.0.0.1:{port}/"
        from app.main import create_app
        from app.storage.sqlite_store import Store
        store = Store(settings.session_db_path)
        app = create_app(settings=settings, store=store)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                               log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/info", timeout=2):
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        else:
            server.should_exit = True
            store.close()
            pytest.fail("W20 隔离服务未能启动")
        # 预置报表：v1 创建 → 保存 v2（内容可辨）→ confirm/reopen 各两次推进行版本
        # → 最终 EDITABLE、version=2、rowVersion=6（内容版与行版本特意不同）。
        base = f"http://127.0.0.1:{port}"

        def _post(path, payload):
            req = urllib.request.Request(
                base + path, data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read())

        created = _post("/api/reports?user=tester", {"name": "W20浏览器探针", "template": TEMPLATE})
        rid = created["reportId"]
        saved2 = _post(f"/api/reports/{rid}/definitions?user=tester",
                       {"template": json.loads(json.dumps(TEMPLATE)) | {"title": "W20浏览器探针v2"},
                        "baseVersion": 1, "summary": "v2"})
        assert saved2["version"] == 2
        for i in range(2):
            _post(f"/smartReport/design/confirm?user=tester",
                  {"requestId": f"rq-seed-c{i}", "reportId": rid, "expectedRowVersion": 2 + i * 2})
            _post(f"/smartReport/design/reopen?user=tester",
                  {"requestId": f"rq-seed-r{i}", "reportId": rid, "expectedRowVersion": 3 + i * 2})
        with urllib.request.urlopen(f"{base}/api/reports/{rid}?user=tester", timeout=10) as resp:
            initial = json.loads(resp.read())
        assert initial["version"] == 2 and initial["confirmed"] is False
        assert initial["rowVersion"] == 6, f"预置行版本应=6（实际 {initial['rowVersion']}）"
        yield {"base_url": f"{base}/", "report_id": rid, "settings": settings,
               "store": store, "initial": initial, "tmp_path": tmp_path}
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


def test_server_lock_reopen_persists(w20_service, tmp_path):
    """W3：浏览器真实按钮走 confirm/reopen；两次重开状态来自后台；
    行版本只被这两个动作推进；截图落盘。"""
    env = w20_service
    out_dir = tmp_path / "probe-out"
    rv_before = env["initial"]["rowVersion"]
    cmd = ["node", str(PROBE), "--base-url", env["base_url"],
           "--report-id", env["report_id"], "--out-dir", str(out_dir)]
    proc = subprocess.run(cmd, cwd=str(FRONTEND_DIR), env={**os.environ, "NODE_PATH": NODE_PATH},
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, f"探针失败：{proc.stdout[-600:]} {proc.stderr[-600:]}"
    result = json.loads((out_dir / "w20-results.json").read_text(encoding="utf-8"))

    # ---- 网络：真实 POST（被动记录，未拦截）----
    confirms = [r for r in result["designRequests"] if r["kind"] == "confirm"]
    reopens = [r for r in result["designRequests"] if r["kind"] == "reopen"]
    assert result["confirmPostCount"] == 1 and confirms, f"确认恰好一次 POST：{result['designRequests']}"
    assert result["reopenPostCount"] == 1 and reopens, f"解锁恰好一次 POST：{result['designRequests']}"
    assert "/smartReport/design/confirm" in confirms[0]["url"] and "user=tester" in confirms[0]["url"]
    assert "/smartReport/design/reopen" in reopens[0]["url"] and "user=tester" in reopens[0]["url"]

    # ---- 页面态：锁定后/解锁后的重开均来自后台权威读回 ----
    assert result["before"]["confirmed"] is False and result["before"]["version"] == 2
    assert result["afterLock"]["confirmed"] is True
    assert result["lockReopen"]["confirmed"] is True, "锁定后重开：页面锁态来自后台"
    assert result["lockReopen"]["gridDisabled"] is True, "锁定后重开：编辑入口禁用"
    assert result["unlockReopen"]["confirmed"] is False, "解锁后重开：页面可编辑态来自后台"
    assert result["unlockReopen"]["gridDisabled"] is False, "解锁后重开：编辑入口恢复"
    assert result["lockReopen"]["version"] == 2 and result["unlockReopen"]["version"] == 2, \
        "确认/解锁不推进内容修订"

    # ---- 三次复审 §3：网络记录身份（禁止从空页面字段推断）----
    cn = result["confirmNetwork"][0]
    rn = result["reopenNetwork"][0]
    assert cn["status"] == 200 and rn["status"] == 200, "两次状态 POST 均 200"
    assert cn["requestBody"]["reportId"] == env["report_id"]
    assert int(cn["requestBody"]["expectedRowVersion"]) == 6, \
        f"确认令牌=预置行版本 6（实际 {cn['requestBody']['expectedRowVersion']}）"
    assert cn["responseBody"]["data"]["state"] == "CONFIRMED"
    rv_after_confirm = int(cn["responseBody"]["data"]["rowVersion"])
    assert rv_after_confirm == 7, f"确认后行版本=7（实际 {rv_after_confirm}）"
    assert int(rn["requestBody"]["expectedRowVersion"]) == 7, "解锁令牌=确认后的行版本 7"
    assert rn["responseBody"]["data"]["state"] == "EDITABLE"
    rv_after_reopen = int(rn["responseBody"]["data"]["rowVersion"])
    assert rv_after_reopen == 8, f"解锁后行版本=8（实际 {rv_after_reopen}）"
    # GET 快照：真实 version/rowVersion/confirmed/reportId
    snaps = result["designGetSnapshots"]
    assert snaps and all(s["reportId"] == env["report_id"] for s in snaps)
    assert any(s["rowVersion"] == rv_after_confirm and s["confirmed"] is True for s in snaps), \
        "GET 快照含确认后的真实行版本与锁态"
    assert any(s["rowVersion"] == rv_after_reopen and s["confirmed"] is False for s in snaps), \
        "GET 快照含解锁后的真实行版本与锁态"
    assert result["afterLock"]["rowVersion"] is not None, "afterLock.rowVersion 不得为空（来自网络快照）"

    # ---- 服务端持久状态（权威 Store 直读）：两次状态来自后台 ----
    env["store"].close()
    from app.storage.sqlite_store import Store
    fresh = Store(env["settings"].session_db_path)
    report = fresh.get_report(env["report_id"])
    assert report["confirmed"] == 0, "重开 Store：服务端最终为 EDITABLE"
    assert int(report["current_version"]) == 2, "内容修订不变"
    assert int(report["row_version"]) == rv_before + 2, \
        f"行版本恰被 confirm/reopen 各推进一次（{rv_before}→{report['row_version']}）"
    versions = fresh.list_versions(env["report_id"])
    assert [v["version"] for v in versions] == [1, 2], "历史条数不变"
    assert fresh.get_definition(env["report_id"], 2)["title"] == "W20浏览器探针v2", "定义未被状态动作改动"
    fresh.close()

    # ---- 截图证据 ----
    for name in ("w20-after-lock-click.png", "w20-lock-reopen.png",
                 "w20-after-reopen-click.png", "w20-unlock-reopen.png"):
        f = out_dir / name
        assert f.is_file() and f.stat().st_size > 1000, f"截图缺失或过小：{name}"
    evidence_dir = Path(os.environ.get("REPORT_RENDER_ARTIFACT_DIR") or tmp_path)
    import shutil
    shutil.copytree(out_dir, evidence_dir / "w20-browser-evidence", dirs_exist_ok=True)
