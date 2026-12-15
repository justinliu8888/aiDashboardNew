"""G2 真实渲染验收（§5.2）：真实 Node worker + Chrome + 项目页面 + ECharts。

必跑节点不使用 renderer 替身；fixture 在本测试进程内启动隔离服务
（动态空闲端口），并为渲染器注入 REPORT_RENDER_BASE_URL。
"""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.services import simulated_data
from app.services.preview_renderer import PreviewRenderer, RenderInfraError
from app.services.trial_service import RENDERER_VERSION, _canonical_numbers, canonical_sha256


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def make_settings(tmp_path: Path, port: int, **overrides) -> Settings:
    settings = Settings()
    settings.render_base_url = f"http://127.0.0.1:{port}/"
    settings.node_binary = "node"
    settings.render_artifact_dir = tmp_path / "render"
    settings.render_timeout_seconds = 25
    settings.render_max_concurrency = 2
    for key, value in overrides.items():
        setattr(settings, key, value)
    return settings


@pytest.fixture()
def render_service(tmp_path):
    """进程内启动隔离 FastAPI 服务：同时提供静态前端与 API。

    使用独立 Settings/Store（tmp 目录），不触碰开发数据库。"""
    import uvicorn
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


def line_template_with_supply(period: str = "yesterday") -> tuple[dict, dict]:
    """带槽位的折线组件完整模板 + 固定供数（真实 simulated_data 生成）。"""
    target = {
        "id": "comp-line", "title": "温度趋势", "type": "line",
        "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
        "dataSlots": [{"id": "temperatureTrend", "label": "温度趋势", "description": "",
                       "shape": "line", "valueType": "rows", "required": True,
                       "format": "text", "precision": 1, "unit": "℃", "persisted": True}],
        "slotReferences": [{"path": [], "slot": "chart", "slotId": "temperatureTrend",
                            "targetType": "line"}],
    }
    template = {"title": "试做渲染", "accent": "#4272ff",
                "grid": {"preset": "4x3", "columns": 4, "rows": 3},
                "sections": [target]}
    built = simulated_data.build_supply(target, period=period)
    supply = {
        "supply_id": "sup-render-test", "report_id": "rpt-render",
        "target_id": "comp-line", "window": built["window"],
        "signatures": built["signatures"], "results": built["results"],
        "data_identity": built["dataIdentity"], "generator_version": built["generatorVersion"],
        "created_at": "2026-12-10T10:00:00+08:00",
    }
    return template, supply


def materialized_payload(template: dict, target_id: str, supply: dict) -> dict:
    filled_section = simulated_data.apply_supply_to_component(
        next(s for s in template["sections"] if s["id"] == target_id),
        supply.get("results") or {})
    payload = json.loads(json.dumps(template, ensure_ascii=False))
    for i, sec in enumerate(payload["sections"]):
        if sec["id"] == target_id:
            payload["sections"][i] = filled_section
    return payload


def render_input_for(payload: dict, target_id: str, supply: dict,
                     viewport: dict | None = None) -> dict:
    return {
        "payload": payload, "targetId": target_id,
        "rendererVersion": RENDERER_VERSION,
        "viewport": viewport or {"width": 480, "height": 270},
        "supplyDigest": {
            "dataIdentity": supply.get("data_identity"),
            "generatorVersion": supply.get("generator_version"),
            "window": supply.get("window"),
        },
    }


# ===========================================================================
# A4：正确折线图实际初始化；错误配置/缺 ECharts/零尺寸/目标缺失真实报错
# ===========================================================================

def test_real_renderer_valid_and_invalid(tmp_path, render_service):
    settings = make_settings(tmp_path, render_service["port"])
    renderer = PreviewRenderer(settings)
    template, supply = line_template_with_supply()
    payload = materialized_payload(template, "comp-line", supply)
    render_input = render_input_for(payload, "comp-line", supply)
    expected_hash = canonical_sha256(render_input)

    result = asyncio.run(renderer.render(render_input, expected_input_hash=expected_hash))
    assert result["status"] == "ok", f"有效折线应渲染成功：{json.dumps(result, ensure_ascii=False)[:600]}"
    assert result["renderInputHash"] == expected_hash, "渲染器实际输入哈希应与服务端一致"
    assert result["hashMatches"] is True
    assert result["target"]["found"] is True
    assert result["target"]["width"] > 8 and result["target"]["height"] > 8, "目标尺寸非零"
    assert result["chartCount"] >= 1, "存在真实图表实例"
    chart = result["charts"][0]
    assert chart["hasInstance"] is True and chart["seriesCount"] >= 1
    assert chart["seriesTypes"] == ["line"], f"实际系列类型 {chart['seriesTypes']}"
    assert result["targetErrors"] == [] and result["infraErrors"] == []
    screenshot = Path(settings.render_artifact_dir) / result["jobId"] / "target.png"
    assert screenshot.exists() and screenshot.stat().st_size > 500, "目标截图已产出"

    # ---- 错误 series：未知图型 → 真实渲染证据缺失（无有效系列）----
    bad = json.loads(json.dumps(payload))
    bad["sections"][0]["options"]["series"][0]["type"] = "nosuchtype"
    bad["sections"][0]["type"] = "nosuchtype"
    result_bad = asyncio.run(renderer.render(
        render_input_for(bad, "comp-line", supply),
        expected_input_hash=canonical_sha256(render_input_for(bad, "comp-line", supply))))
    # 断言变更记录：旧判据 `== "failed"`（worker 小写原样透传）正是两层验收实测发现的
    # 边界契约缺陷——trial_service 只认大写 FAILED（trial_service.py:342-360），
    # 小写 failed 曾落入「渲染返回未知状态」分支使失败分类从未生效。
    # 新判据：preview_renderer 边界归一化后统一大写；仍保留「未知图型渲染失败 +
    # stage=config（候选配置问题非基础设施）」覆盖。
    assert result_bad["status"] == "FAILED", "未知图型必须渲染失败（边界归一化大写）"
    assert result_bad["stage"] == "config", f"候选配置问题，非基础设施：{result_bad['reason']}"

    # ---- 缺 ECharts：拦截脚本请求 → 公共初始化失败按基础设施报告 ----
    missing = asyncio.run(renderer.render(
        render_input_for(payload, "comp-line", supply),
        expected_input_hash=expected_hash, suppress_echarts=True))
    assert missing["status"] == "FAILED" and missing["stage"] == "infra", missing  # 边界归一化（见163行记录）

    # ---- 零尺寸：极窄视口下图表容器宽度为 0 → 无实例 → 必须失败 ----
    tiny = asyncio.run(renderer.render(
        render_input_for(payload, "comp-line", supply, viewport={"width": 32, "height": 100}),
        expected_input_hash=canonical_sha256(
            render_input_for(payload, "comp-line", supply, viewport={"width": 32, "height": 100}))))
    assert tiny["status"] == "FAILED", f"零尺寸目标必须失败：{json.dumps(tiny, ensure_ascii=False)[:400]}"  # 边界归一化
    assert tiny["stage"] == "config"

    # ---- 目标缺失：目标不在模板中 → 明确 TARGET_NOT_FOUND ----
    gone = asyncio.run(renderer.render(
        render_input_for(payload, "comp-not-here", supply),
        expected_input_hash=canonical_sha256(render_input_for(payload, "comp-not-here", supply))))
    assert gone["status"] == "FAILED" and gone["stage"] == "config"  # 边界归一化
    assert gone["target"] is None or gone["target"]["found"] is False


# ===========================================================================
# A5：同输入在试做页取得相同关键展示字段；指标/表格真实出现；样式未被供数覆盖
# ===========================================================================

def test_real_renderer_materialization_parity(tmp_path, render_service):
    settings = make_settings(tmp_path, render_service["port"])
    renderer = PreviewRenderer(settings)
    template, supply = line_template_with_supply()
    # 组合夹具：折线 + 指标卡 + 表格 + 文本（含内嵌槽位标记与自定义样式）
    line_comp = template["sections"][0]
    metrics_comp = {
        "id": "comp-metrics", "title": "关键指标", "type": "metrics",
        "layout": {"x": 2, "y": 0, "w": 1, "h": 1},
        "metrics": {"items": [
            {"id": "i1", "label": "平均温度", "unit": "℃", "value": None, "dataSlot": "avgTemp"},
            {"id": "i2", "label": "湿度", "unit": "%", "value": 55},
        ]},
        "dataSlots": [{"id": "avgTemp", "label": "平均温度", "description": "",
                       "shape": "metric", "valueType": "number", "required": True,
                       "format": "number", "precision": 1, "unit": "℃", "persisted": True}],
        "slotReferences": [{"path": [], "slot": "metric:i1", "slotId": "avgTemp",
                            "targetType": "metrics"}],
    }
    table_comp = {
        "id": "comp-table", "title": "数据表", "type": "table",
        "layout": {"x": 3, "y": 0, "w": 1, "h": 1},
        "table": {"columns": [{"id": "time", "key": "time", "title": "时间"}], "rows": []},
        "dataSlots": [{"id": "tableRows", "label": "明细", "description": "",
                       "shape": "table", "valueType": "rows", "required": True,
                       "format": "number", "precision": 1, "unit": "", "persisted": True}],
        "slotReferences": [{"path": [], "slot": "table", "slotId": "tableRows",
                            "targetType": "table"}],
    }
    text_comp = {
        "id": "comp-text", "title": "摘要", "type": "text",
        "layout": {"x": 0, "y": 1, "w": 2, "h": 1},
        "text": {"gap": 12, "overflow": "scroll", "style": {"fontSize": 14, "color": "#4272ff"},
                 "blocks": [{"id": "blk-1", "format": "plain",
                             "content": "平均温度 {{slots.avgTemp}}℃，请关注。", "style": {}}],
                 },
        "dataSlots": [{"id": "avgTemp", "label": "平均温度", "description": "",
                       "shape": "metric", "valueType": "number", "required": True,
                       "format": "number", "precision": 1, "unit": "℃", "persisted": True}],
    }
    template["sections"] = [line_comp, metrics_comp, table_comp, text_comp]
    # 组合供数：每个组件分别生成
    payload = json.loads(json.dumps(template, ensure_ascii=False))
    for sec in payload["sections"]:
        slots = sec.get("dataSlots") or []
        if not slots:
            continue
        built = simulated_data.build_supply(sec, period="yesterday")
        filled = simulated_data.apply_supply_to_component(sec, built["results"])
        for i, s in enumerate(payload["sections"]):
            if s["id"] == sec["id"]:
                payload["sections"][i] = filled
    line_supply = simulated_data.build_supply(line_comp, period="yesterday")

    render_input = render_input_for(payload, "comp-line", {
        "data_identity": "digest-parity", "generator_version": "sim-v1", "window": line_supply["window"]})
    result = asyncio.run(renderer.render(
        render_input, expected_input_hash=canonical_sha256(render_input)))
    assert result["status"] == "ok", json.dumps(result, ensure_ascii=False)[:800]

    # 折线：试做页实际系列数据 == 物化载荷的数据（同输入同结果）
    expect_rows = (line_supply["results"]["temperatureTrend"]["rows"])
    chart = result["charts"][0]
    series_data = chart["option"]["series"][0]["data"]
    assert len(series_data) == len(expect_rows), "系列点数与供数一致"
    assert (list(series_data) == _canonical_numbers([r["value"] for r in expect_rows])), "逐项数值一致"
    assert chart["option"]["series"][0]["type"] == "line"

    # 指标/表格/文本组件真实出现且内容来自供数（worker 全组件证据，§3.4-5）
    components = result.get("components") or {}
    metrics_ev = components.get("comp-metrics") or {}
    table_ev = components.get("comp-table") or {}
    text_ev = components.get("comp-text") or {}
    assert metrics_ev.get("found") and metrics_ev.get("height", 0) > 8, "指标组件真实出现"
    assert metrics_ev.get("metricCount", 0) >= 2, "两个指标项渲染"
    assert table_ev.get("found") and table_ev.get("tableRows", 0) > 0, "表格行来自供数"
    text_blocks = " ".join(text_ev.get("textBlocks") or [])
    assert "{{slots." not in text_blocks, "文本内嵌槽位标记已被替换"
    assert "平均温度" in text_blocks and "请关注" in text_blocks


# ===========================================================================
# A9：真实超时/取消清理自身，并发任务互不影响
# ===========================================================================

def test_real_renderer_timeout_and_isolation(tmp_path, render_service):
    settings = make_settings(tmp_path, render_service["port"], render_timeout_seconds=0.3)
    slow_renderer = PreviewRenderer(settings)
    template, supply = line_template_with_supply()
    payload = materialized_payload(template, "comp-line", supply)
    render_input = render_input_for(payload, "comp-line", supply)

    with pytest.raises((asyncio.TimeoutError, RenderInfraError)):
        asyncio.run(slow_renderer.render(render_input,
                                         expected_input_hash=canonical_sha256(render_input)))
    # 超时后同一渲染器恢复正常：semaphore 未被卡死，无残留占用
    normal_settings = make_settings(tmp_path, render_service["port"], render_timeout_seconds=25)
    normal = PreviewRenderer(normal_settings)
    ok = asyncio.run(normal.render(render_input,
                                   expected_input_hash=canonical_sha256(render_input)))
    assert ok["status"] == "ok"

    # 并发两个不同目标：互不串模板与截图目录
    two_template = json.loads(json.dumps(template))
    second = json.loads(json.dumps(template["sections"][0]))
    second["id"] = "comp-second"
    second["layout"] = {"x": 2, "y": 0, "w": 2, "h": 1}
    two_template["sections"].append(second)
    supply2 = simulated_data.build_supply(second, period="yesterday")
    payload2 = materialized_payload(two_template, "comp-second", supply2)

    async def both():
        return await asyncio.gather(
            normal.render(render_input, expected_input_hash=canonical_sha256(render_input)),
            normal.render(render_input_for(payload2, "comp-second", {
                "data_identity": "d2", "generator_version": "sim-v1", "window": supply2["window"]}),
                expected_input_hash=canonical_sha256(render_input_for(payload2, "comp-second", {
                    "data_identity": "d2", "generator_version": "sim-v1", "window": supply2["window"]}))),
        )

    first, second_result = asyncio.run(both())
    assert first["status"] == "ok" and second_result["status"] == "ok"
    assert first["jobId"] != second_result["jobId"]
    assert Path(normal_settings.render_artifact_dir) / first["jobId"] != \
        Path(normal_settings.render_artifact_dir) / second_result["jobId"]
    assert Path(first["artifactDir"]).exists() and Path(second_result["artifactDir"]).exists()

def test_renderer_normalizes_worker_status_case():
    import json as _json
    import pathlib as _pathlib
    """preview_renderer 边界契约：worker 小写 failed/skipped 归一为大写（回归：两层验收实测）。"""
    import asyncio
    from unittest.mock import patch, AsyncMock
    from app.services.preview_renderer import PreviewRenderer

    class FakeSettings:
        node_binary = "node"
        render_timeout_seconds = 5
        render_max_concurrency = 1

    renderer = PreviewRenderer.__new__(PreviewRenderer)
    renderer.base_url = "http://127.0.0.1:1"
    renderer.artifact_dir = _pathlib.Path("/tmp")
    renderer.timeout_seconds = 5
    renderer._semaphore = asyncio.Semaphore(1)
    renderer.node_binary = "node"

    payload = {"jobId": "", "status": "failed", "stage": "config",
               "targetErrors": [{"message": "目标缺系列"}]}
    import json as _j2

    async def fake_communicate(data):
        return (_json.dumps(dict(payload, jobId=_json.loads(data)["jobId"])).encode(), b"")

    class FakeProc:
        returncode = 0
        async def communicate(self, data):
            return await fake_communicate(data)

    async def run():
        with patch("asyncio.create_subprocess_exec", return_value=FakeProc()):
            out = await renderer.render({"payload": {}, "targetId": "x"})
        return out

    out = asyncio.run(run())
    assert out["status"] == "FAILED", out["status"]
    assert out["stage"] == "config"
