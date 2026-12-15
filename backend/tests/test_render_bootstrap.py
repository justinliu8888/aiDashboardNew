"""普通启动自动接通试渲染及旧草案恢复；不调用真实模型。"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.services import clock
from app.services.preview_renderer import local_render_origin
from app.storage.sqlite_store import Store


def test_render_origin_uses_socket_address():
    assert local_render_origin(("127.0.0.1", 18137)) == "http://127.0.0.1:18137"
    assert local_render_origin(("0.0.0.0", 18138)) == "http://127.0.0.1:18138"
    assert local_render_origin(("::", 18139)) == "http://[::1]:18139"
    assert local_render_origin(("untrusted.example", 80)) == ""
    assert local_render_origin(("127.0.0.1", 0)) == ""


def test_http_bootstrap_respects_explicit_configuration(tmp_path, monkeypatch):
    from app.main import create_app

    for name, auto, test_support, explicit, expected in [
        ("normal", True, False, "", "http://127.0.0.1:18137"),
        ("disabled", False, False, "", ""),
        ("test", True, True, "", ""),
        ("explicit", True, False, "http://127.0.0.1:18138", "http://127.0.0.1:18138"),
    ]:
        with monkeypatch.context() as mp:
            mp.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
            mp.setenv("REPORT_LOG_DIR", str(tmp_path / name / "logs"))
            mp.setenv("AGENT_IMPL", "real")
            mp.delenv("REPORT_LLM_API_KEY", raising=False)
            settings = Settings()
            settings.render_auto = auto
            settings.test_support = test_support
            settings.render_base_url = explicit
            store = Store(tmp_path / name / "test.db")
            app = create_app(settings=settings, store=store)

            async def socket_app(scope, receive, send):
                scope = {**scope, "server": ("127.0.0.1", 18137)}
                await app(scope, receive, send)

            try:
                with TestClient(socket_app) as client:
                    # 客户端 Host 不得成为渲染目标。
                    info = client.get("/api/system/info", headers={"Host": "untrusted.example"}).json()
                    assert info["renderConfigured"] is bool(expected), info
                    assert info["renderBaseUrl"] == expected, info
            finally:
                store.close()


def test_normal_start_revalidates_old_draft_in_browser(tmp_path, monkeypatch):
    import uvicorn
    from app.main import create_app
    from tests.test_component_capability_gaps import make_env, _complete_candidate, template_with

    env = make_env(tmp_path, monkeypatch, renderer=None)
    component = {
        "id": "comp-a", "title": "启动恢复", "type": "line",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
        "options": {"xAxis": {"type": "category", "data": ["甲", "乙", "丙"]},
                    "yAxis": {"type": "value"},
                    "series": [{"type": "line", "data": [3, 0, 7],
                                "lineStyle": {"color": "#4272ff"}}]},
    }
    env["store"].create_report("rpt-render-start", "启动恢复", "tester",
                               template_with(component), clock.iso(clock.now()))
    candidate = copy.deepcopy(component)
    candidate["options"]["series"][0]["lineStyle"]["color"] = "#ff0000"
    result = _complete_candidate(env, "rpt-render-start", "改红", "bootstrap-1", candidate)
    proposal = result["proposal"]
    original = env["store"].get_revision(proposal["proposalId"], proposal["proposalRevision"])
    assert original["trial_receipt"]["render"]["status"] == "SKIPPED"

    settings = env["settings"]
    settings.agent_impl = "real"
    settings.test_support = False
    settings.render_base_url = ""
    settings.render_auto = False  # 先证明旧环境确实禁用按钮，随后启用普通启动恢复。
    settings.render_timeout_seconds = 40
    settings.render_artifact_dir = tmp_path / "render"
    server = uvicorn.Server(uvicorn.Config(
        create_app(settings=settings, store=env["store"]), host="127.0.0.1", port=0,
        log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    frontend = Path(__file__).resolve().parents[2] / "frontend"
    try:
        deadline = time.monotonic() + 15
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "隔离服务启动失败"
            time.sleep(0.05)
        port = server.servers[0].sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        for phase in ("unverified", "verified"):
            if phase == "verified":
                settings.render_auto = True
            proc = subprocess.run(
                ["node", "验证/renderer-startup-driver.cjs", base,
                 "rpt-render-start", phase, str(tmp_path / phase)],
                cwd=frontend, env={**os.environ, "NODE_PATH": str(frontend / "node_modules")},
                text=True, capture_output=True, timeout=75)
            assert proc.returncode == 0, proc.stdout + proc.stderr
        with urllib.request.urlopen(base + "/api/system/info", timeout=5) as response:
            info = json.load(response)
        assert info["renderConfigured"] is True
        assert info["renderBaseUrl"] == base
        revision = env["store"].get_revision(proposal["proposalId"], proposal["proposalRevision"])
        assert revision["trial_receipt"]["render"]["status"] == "ok"
        assert env["store"].get_report("rpt-render-start")["current_version"] == 2
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        env["store"].close()
        clock.set_fixed(None)
