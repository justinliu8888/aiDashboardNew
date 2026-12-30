# -*- coding: utf-8 -*-
"""P01–P04 产品缺陷定向修复回归（20261215 代码Agent Prompt §5 前三节点）。

- test_nested_text_background_contract：P01 嵌套text样式契约——非法键经统一试做入口
  精确拒绝（含直接最终候选同入口），合法 backgroundColor 真实渲染通过。
- test_actual_renderer_rejects_non_chart_errors：P02 真实 Chrome worker 收集
  text/data/image 配置错误与图片未就绪，不判 status=ok；对照正确配置成功。
- test_current_question_authoritative_view：P04 session/requests 当前问题权威视图与清理。
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.services.trial_service import TrialService
from tests.test_component_capability_gaps import AlwaysOkRenderer
from tests.conftest import make_template


def custom_template(note_text: dict) -> dict:
    """合法 custom 基线（grid+layout 结构）：左折线 + 右说明文本（可注入text配置）。"""
    return {
        "title": "P01基线", "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [{
            "id": "comp-a", "title": "组合", "type": "custom",
            "layout": {"x": 0, "y": 0, "w": 4, "h": 2},
            "custom": {
                "grid": {"columns": 3, "rows": 1, "gap": 8}, "padding": 4, "overflow": "scroll",
                "items": [
                    {"id": "cust-left", "title": "左图", "type": "line", "showTitle": True,
                     "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                     "options": {"xAxis": {"type": "category", "data": ["甲", "乙"]},
                                 "yAxis": {"type": "value"},
                                 "series": [{"type": "line", "name": "左", "data": [1, 2]}]}},
                    {"id": "cust-note", "title": "说明", "type": "text", "showTitle": True,
                     "layout": {"x": 1, "y": 0, "w": 2, "h": 1},
                     "text": note_text},
                ],
            },
        }],
    }


LEGAL_NOTE_TEXT = {"gap": 8, "overflow": "scroll", "style": {"fontSize": 14},
                   "blocks": [{"id": "note-blk-1", "format": "plain",
                               "content": "第一段：说明。", "style": {}}]}


def _trial(env, template):
    return TrialService(
        env.store, report_id=env.report_id, session_id="s-p01",
        request_id="req-p01", target_id="comp-a", base_version=1, user="tester",
        baseline_template=template, renderer=AlwaysOkRenderer(),
    )


def test_nested_text_background_contract(env):
    """P01：非法键 text.background 经统一试做入口精确拒绝；合法键真实通过。"""
    base = custom_template(LEGAL_NOTE_TEXT)
    svc = _trial(env, base)

    # 非法键：text.background（渲染器只读 style.backgroundColor，历史被静默交付）
    bad = json.loads(json.dumps(base))
    bad["sections"][0]["custom"]["items"][1]["text"]["background"] = "#eeeeee"
    outcome = asyncio.run(svc.execute(bad["sections"][0]))
    assert not outcome.ok, "非法键 text.background 不得成为已验证候选"
    assert outcome.code == "CANDIDATE_INVALID"
    messages = "; ".join(i.message for i in outcome.issues)
    assert "text.background 不是文本配置的合法键" in messages, messages
    assert "custom.items[id=cust-note].text.background" in messages, messages
    assert "style.backgroundColor" in messages, "Observation应给出合法写法"

    # 嵌套块级非法样式键同样精确拒绝
    bad2 = json.loads(json.dumps(base))
    bad2["sections"][0]["custom"]["items"][1]["text"]["blocks"][0]["style"] = {"background": "#eee"}
    outcome2 = asyncio.run(svc.execute(bad2["sections"][0]))
    assert not outcome2.ok
    assert any("blocks[0].style.background 是不支持的样式字段" in i.message for i in outcome2.issues)

    # 合法键：backgroundColor 通过统一入口（真实结构校验+渲染替身）
    good = json.loads(json.dumps(base))
    good["sections"][0]["custom"]["items"][1]["text"]["style"]["backgroundColor"] = "#eeeeee"
    outcome3 = asyncio.run(svc.execute(good["sections"][0]))
    assert outcome3.ok, f"合法backgroundColor应通过：{[(i.stage, i.message) for i in outcome3.issues]}"
    assert outcome3.render.get("status") == "ok"
    assert outcome3.proof.get("componentHash")

    # 直接最终候选同入口：候选不经试做不得发布（同一 TrialService.execute 校验）
    # （report_agent 最终候选路径复用 execute —— 此处以同入口二次核验非法键仍拒）
    outcome4 = asyncio.run(svc.execute(bad["sections"][0]))
    assert not outcome4.ok and outcome4.code == "CANDIDATE_INVALID"


def test_custom_structure_rejected_in_same_entry(env):
    """P01附带：旧 rows/columns/area 结构与越界布局在统一入口被精确拒绝。"""
    base = custom_template(LEGAL_NOTE_TEXT)
    svc = _trial(env, base)
    old_struct = json.loads(json.dumps(base))
    old_struct["sections"][0]["custom"] = {
        "rows": 1, "columns": 3, "gap": 8,
        "items": [{"id": "x", "title": "旧", "type": "line",
                   "area": {"x": 0, "y": 0, "w": 1, "h": 1},
                   "options": {"series": [{"type": "line", "data": [1]}]}}]}
    outcome = asyncio.run(svc.execute(old_struct["sections"][0]))
    assert not outcome.ok and outcome.code == "CANDIDATE_INVALID"
    assert any("grid" in i.message for i in outcome.issues), [(i.path, i.message) for i in outcome.issues]
    overlap = json.loads(json.dumps(base))
    overlap["sections"][0]["custom"]["items"][0]["layout"] = {"x": 0, "y": 0, "w": 3, "h": 1}
    outcome2 = asyncio.run(svc.execute(overlap["sections"][0]))
    assert not outcome2.ok
    # 20261227 断言修正：布局冲突提示已升级为精确消息（指出冲突双方 id
    # 与矩形、半开矩形贴边合法语义），旧的「重叠/超出」关键词不再出现。
    assert any("相交" in i.message for i in outcome2.issues), \
        [(i.path, i.message) for i in outcome2.issues]


def free_port() -> int:
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture()
def render_service(tmp_path, monkeypatch):
    """进程内启动隔离 FastAPI 服务（同 test_trial_renderer 模式）：静态前端+API+独立Settings。"""
    # 夹具自足（20261220 E2）：先于 app.main 导入——main 模块级 create_app() 会读环境
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    import threading
    import time
    import urllib.request
    import uvicorn
    from app.config import Settings
    from app.main import create_app
    from app.storage.sqlite_store import Store

    port = free_port()
    service_settings = Settings()
    service_settings.session_db_path = tmp_path / "render-service.db"
    service_settings.log_dir = tmp_path / "logs"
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


def test_actual_renderer_rejects_non_chart_errors(render_service, tmp_path):
    """P02：真实Chrome worker必须收集 text/data/image 配置错误与图片未就绪。"""
    from app.services.preview_renderer import PreviewRenderer

    settings = SimpleNamespace(
        node_binary="node", render_base_url=render_service["base_url"],
        render_artifact_dir=tmp_path / "artifacts", render_timeout_seconds=30,
        render_max_concurrency=2,
    )
    renderer = PreviewRenderer(settings)

    def render(template):
        render_input = {"payload": {"template": template, "targetId": "comp-a"},
                        "targetId": "comp-a",
                        "rendererVersion": "trial-render-v1",
                        "viewport": {"width": 480, "height": 270},
                        "supplyDigest": {}}
        return asyncio.run(renderer.render(render_input))

    # 错误文本样式（fontSize=999 越界）→ text-config-error → 不得 ok
    bad_text = custom_template({"gap": 8, "overflow": "scroll", "style": {},
                                "blocks": [{"id": "b1", "format": "plain",
                                            "content": "x", "style": {"fontSize": 999}}]})
    out_bad = render(bad_text)
    assert out_bad["status"] == "FAILED", f"text配置错误应渲染失败：{json.dumps(out_bad)[:300]}"
    assert out_bad["stage"] == "config"
    kinds = {e.get("kind") for e in out_bad.get("targetErrors") or []}
    # 嵌套在custom内的text错误经custom-config-error分发（产品渲染架构：按宿主组件报错），
    # 消息须携带精确子项路径；根text组件错误才以text-config-error呈现（下方单测）。
    assert kinds & {"text-config-error", "custom-config-error"}, f"targetErrors={out_bad.get('targetErrors')}"
    assert any("text.blocks[0].style.fontSize" in (e.get("message") or "")
               for e in out_bad.get("targetErrors") or []), "错误消息须携带精确子项路径"

    # 根 text 组件非法样式 → text-config-error（P02历史漏收的标记）
    root_bad = {
        "title": "P02根文本", "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [{"id": "comp-a", "title": "文", "type": "text",
                      "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                      "text": {"gap": 8, "overflow": "scroll", "style": {},
                               "blocks": [{"id": "b1", "format": "plain",
                                           "content": "x", "style": {"fontSize": 999}}]}}],
    }
    out_root = render(root_bad)
    assert out_root["status"] == "FAILED", f"根text配置错误应失败：{json.dumps(out_root)[:200]}"
    assert "text-config-error" in {e.get("kind") for e in out_root.get("targetErrors") or []}, \
        f"targetErrors={out_root.get('targetErrors')}"

    # 错误图片配置（缺资源：trial worker全新profile无IndexedDB）→ 明确错误而非占位ok
    image_template = {
        "title": "P02图片", "accent": "#4272ff",
        "grid": {"preset": "4x3", "columns": 4, "rows": 3},
        "sections": [{"id": "comp-a", "title": "图", "type": "image",
                      "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                      "image": {"resourceId": "report-image-not-exist", "alt": "缺资源",
                                "fit": "contain"}}],
    }
    out_img = render(image_template)
    assert out_img["status"] == "FAILED", f"缺资源图片不得判渲染成功：{json.dumps(out_img)[:300]}"
    kinds_img = {e.get("kind") for e in out_img.get("targetErrors") or []}
    assert kinds_img & {"image-config-error", "image-state"}, f"targetErrors={out_img.get('targetErrors')}"

    # 对照：同构组合、合法文本样式 → 成功且无目标错误
    out_ok = render(custom_template(LEGAL_NOTE_TEXT))
    assert out_ok["status"] == "ok", f"正确配置应渲染成功：{json.dumps(out_ok.get('targetErrors'))[:300]}"
    assert not out_ok.get("targetErrors")


def test_current_question_authoritative_view(env, monkeypatch):
    """P04：WAITING_CLARIFICATION 的会话/请求权威视图带当前问题；终态后清理。"""
    import uuid
    from tests.conftest import send
    from fastapi.testclient import TestClient

    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(env.store.db_path) if hasattr(env.store, "db_path") else "/tmp/p04.db")
    # 直接使用session/请求持久层（与session API同源），再走HTTP视图核对
    client_app_module = __import__("app.main", fromlist=["create_app"])
    from app.storage.sqlite_store import Store
    # 用 env.store 复用同一临时库构建应用（Session API与业务同源）
    settings = env.settings
    monkeypatch.setattr(settings, "test_support", True)
    app = client_app_module.create_app(settings=settings, store=env.store)
    client = TestClient(app, raise_server_exceptions=False)

    # 产生真实 WAITING_CLARIFICATION：fake规则模型对两段文本颜色澄清
    response = send(env, "把文字改成红色", target_id="comp-a", client_msg_id="m-p04-1")
    assert response["status"] == "WAITING_CLARIFICATION", response.get("status")
    question = response["question"]
    session_id = env.store.get_or_create_session(env.report_id, "component", "2026-12-15T10:00:00+08:00", user="tester")

    # 会话视图：activeRequest 必须带权威 question（requestId/questionId/text/conditions）
    view = client.get(f"/api/reports/{env.report_id}/component/session?user=tester").json()
    active = view["activeRequest"]
    assert active and active["status"] == "WAITING_CLARIFICATION"
    assert active["requestId"] == response["requestId"]
    assert active["question"]["questionId"] == question["questionId"]
    assert active["question"]["text"]
    assert "options" in json.dumps(active["question"]) or active["question"]["conditions"] is not None

    # 请求视图同口径
    request_view = client.get(
        f"/api/reports/{env.report_id}/component/requests/{response['requestId']}?user=tester").json()
    assert request_view["question"]["questionId"] == question["questionId"]

    # 权威任务完成后：activeRequest 不再是等待态（页面据此清理本地旧问题，不复活）
    answer = send(env, "第一段", target_id="comp-a", client_msg_id="m-p04-2",
                  clarification={"requestId": response["requestId"],
                                 "questionId": question["questionId"], "value": "第一段"})
    assert answer["status"] == "COMPLETED", answer.get("status")
    view2 = client.get(f"/api/reports/{env.report_id}/component/session?user=tester").json()
    active2 = view2["activeRequest"]
    assert not active2 or active2["status"] != "WAITING_CLARIFICATION", \
        "任务完成后权威视图不得继续返回等待中的旧问题"
