# -*- coding: utf-8 -*-
"""L1 真实渲染原子效果（任务书 §5.3 + 复审 F06/F07 修订）：真实 Chrome + 生产渲染页。

用隔离 uvicorn 服务 + Node Playwright 探针打开 trial-render.html，直接读取 ECharts
实例全量 option（绕开 64 点摘要）与 DOM computed style，验证显示效果而非 JSON 回读。
- F07：128 点用共享比较器（lib.model.value_equal）做**全序列**比对，并在第 65 点、
  中段、末点分别注入差异，证明比较器都会拒绝。
- F06：图片正例经生产 reportImageResources（真实 IndexedDB + createImageBitmap）完成
  PNG/JPEG/WebP/GIF 上传→解码→刷新后同源读取；worker 跨 context 缺口另列不受阻项。
- 探针 JSON 落到每次调用唯一的临时目录（不再复用共享 /tmp 固定文件名）。
"""
from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from app.config import Settings, get_settings
from app.storage.sqlite_store import Store

sys_path_backend = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def render_service(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("l1-render")
    # 夹具自足（20261220 C4）：模块级夹具单独运行不再依赖其他文件经 os.environ
    # 泄漏的全局 REPORT_TEST_SUPPORT；收尾恢复原值并关停本轮服务，防跨例污染。
    import os as _os
    _saved = {k: _os.environ.get(k) for k in ("AGENT_IMPL", "REPORT_TEST_SUPPORT")}
    _os.environ["AGENT_IMPL"] = "fake"
    _os.environ["REPORT_TEST_SUPPORT"] = "1"
    get_settings.cache_clear()
    port = free_port()
    service_settings = Settings()
    service_settings.session_db_path = tmp_path / "render-service.db"
    service_settings.log_dir = tmp_path / "logs"
    service_settings.env_file_used = None
    service_settings.render_artifact_dir = tmp_path / "render-service"
    service_settings.render_base_url = f"http://127.0.0.1:{port}/"
    store = Store(service_settings.session_db_path)
    from app.main import create_app
    import uvicorn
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
        server.should_exit = True
        store.close()
        for _k, _v in _saved.items():
            if _v is None:
                _os.environ.pop(_k, None)
            else:
                _os.environ[_k] = _v
        get_settings.cache_clear()
        pytest.fail("隔离渲染服务未能启动")
    try:
        yield {"base_url": f"http://127.0.0.1:{port}/"}
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        store.close()
        for _k, _v in _saved.items():
            if _v is None:
                _os.environ.pop(_k, None)
            else:
                _os.environ[_k] = _v
        get_settings.cache_clear()


FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
NODE_PATH = str(FRONTEND_DIR / "node_modules")
PROBE = FRONTEND_DIR / "验证" / "l1-render-probe.cjs"

# 共享比较器（F07）：与 JS strictValueEqual 同口径的正式入口
sys.path.insert(0, str(sys_path_backend.parent / "验收测试"))
from lib.model import value_equal  # noqa: E402


@pytest.fixture(scope="module")
def chrome(render_service):
    """探针通道：Node+Playwright（frontend/node_modules），经 l1-render-probe.cjs。

    每次调用落在唯一临时目录（F07：不再复用共享 /tmp 固定文件名），返回值带证据路径。
    """
    import subprocess
    counter = {"n": 0}

    def render_and_collect(template: dict | None, target_id: str,
                           want_cells: bool = False, image_probe: bool = False) -> dict:
        counter["n"] += 1
        out_dir = Path(tempfile.mkdtemp(prefix=f"l1-probe-{counter['n']:03d}-"))
        tmp = out_dir / "probe-evidence.json"
        cmd = ["node", str(PROBE), "--base-url", render_service["base_url"],
               "--out", str(tmp), "--target-id", target_id]
        if template is not None:
            tpl_file = out_dir / "template.json"
            tpl_file.write_text(json.dumps(template, ensure_ascii=False), encoding="utf-8")
            cmd += ["--template-file", str(tpl_file)]
        if want_cells:
            cmd += ["--cells", "1"]
        if image_probe:
            cmd += ["--image-probe", "1"]
        env = dict(__import__("os").environ)
        env["NODE_PATH"] = NODE_PATH
        proc = subprocess.run(cmd, cwd=str(FRONTEND_DIR), env=env, capture_output=True,
                              text=True, timeout=90)
        if proc.returncode != 0:
            raise AssertionError(f"渲染探针失败：{proc.stderr[-400:]}")
        evidence = json.loads(tmp.read_text(encoding="utf-8"))
        evidence["evidenceDir"] = str(out_dir)
        return evidence

    return {"render_and_collect": render_and_collect}


def render_template(chrome, template: dict, target_id: str = "comp-a",
                    want_cells: bool = False) -> dict:
    return chrome["render_and_collect"](template, target_id, want_cells=want_cells)


GRID = {"preset": "4x3", "columns": 4, "rows": 3}


def line128_template() -> tuple[dict, list, list]:
    """128 点模板与**独立给出**的期望序列（期望不来自渲染回读）。"""
    data1 = [10.0] * 64 + [99.5] + [20.0 + (i % 7) for i in range(65, 128)]
    data2 = [10.0] * 64 + [11.0] + [20.0 + (i % 5) for i in range(65, 128)]
    template = {"title": "128点尾差", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "长序列", "type": "line",
                              "layout": {"x": 0, "y": 0, "w": 4, "h": 1},
                              "options": {"xAxis": {"type": "category", "data": [str(i) for i in range(128)]},
                                          "yAxis": {"type": "value"},
                                          "series": [
                                              {"type": "line", "name": "序列一", "data": data1,
                                               "lineStyle": {"color": "#7c3aed", "width": 2}},
                                              {"type": "line", "name": "序列二", "data": data2,
                                               "lineStyle": {"color": "#4272ff", "width": 2}}]}}]}
    return template, data1, data2


def test_render_c25_line_width(chrome):
    template = {"title": "线宽", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "趋势", "type": "line",
                              "layout": {"x": 0, "y": 0, "w": 4, "h": 1},
                              "options": {"xAxis": {"type": "category", "data": ["甲", "乙"]},
                                          "yAxis": {"type": "value"},
                                          "series": [{"type": "line", "name": "线", "data": [1, 2],
                                                      "lineStyle": {"color": "#7c3aed", "width": 3}}]}}]}
    evidence = render_template(chrome, template)
    option = evidence["charts"][0]["option"]
    series = option["series"][0]
    assert series["lineStyle"]["width"] == 3, "真实实例线宽=3"
    assert series["data"] == [1, 2]


def test_render_c01_gauge(chrome):
    """CAP.C01 真实实例：量程/当前值/指针/进度（修复 F01 的串线映射）。"""
    template = {"title": "仪表", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "负荷", "type": "gauge",
                              "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                              "options": {"series": [{"type": "gauge", "min": 0, "max": 150,
                                                      "progress": {"show": True, "width": 12},
                                                      "pointer": {"show": True},
                                                      "axisLabel": {"show": False},
                                                      "data": [{"value": 96, "name": "负荷"}]}]}}]}
    evidence = render_template(chrome, template)
    series = evidence["charts"][0]["option"]["series"][0]
    assert series["min"] == 0 and series["max"] == 150, "真实实例量程"
    assert series["data"] == [{"value": 96, "name": "负荷"}], "真实实例当前值"
    assert series["pointer"]["show"] is True, "指针显示"
    assert series["progress"]["width"] == 12, "进度环宽"


def test_render_c04_horizontal_bar(chrome):
    """CAP.C04 真实实例：纵轴类目与横轴数值按位配对。"""
    template = {"title": "机房对比", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "机房对比", "type": "bar-horizontal",
                              "layout": {"x": 0, "y": 0, "w": 4, "h": 1},
                              "options": {"xAxis": {"type": "value", "name": "kWh"},
                                          "yAxis": {"type": "category", "data": ["机房A", "机房B"]},
                                          "series": [{"type": "bar", "name": "耗电", "data": [120, 95]}]}}]}
    evidence = render_template(chrome, template)
    option = evidence["charts"][0]["option"]
    assert option["yAxis"][0]["type"] == "category" and option["yAxis"][0]["data"] == ["机房A", "机房B"]
    assert option["xAxis"][0]["type"] == "value"
    assert option["series"][0]["data"] == [120, 95], "数值按位配对"


def test_render_c14_color_and_second_series(chrome):
    template = {"title": "改色", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "趋势", "type": "line",
                              "layout": {"x": 0, "y": 0, "w": 4, "h": 1},
                              "options": {"xAxis": {"type": "category", "data": ["甲", "乙"]},
                                          "yAxis": {"type": "value"},
                                          "series": [
                                              {"type": "line", "name": "温度", "data": [3, 0],
                                               "lineStyle": {"color": "#e02020"}},
                                              {"type": "line", "name": "湿度", "data": [9, 8],
                                               "lineStyle": {"color": "#4272ff"}}]}}]}
    evidence = render_template(chrome, template)
    series = evidence["charts"][0]["option"]["series"]
    assert series[0]["lineStyle"]["color"] == "#e02020", "第一条红"
    assert series[1]["lineStyle"]["color"] == "#4272ff", "第二条保持"


def test_render_tail128_full_data(chrome):
    """F07：128 点全序列比对（轴+两条 series，用共享比较器），并证明比较器拒绝注入差异。"""
    template, expect1, expect2 = line128_template()
    evidence = render_template(chrome, template)
    option = evidence["charts"][0]["option"]
    series = option["series"]
    assert len(series) == 2
    actual1 = series[0]["data"]
    actual2 = series[1]["data"]
    # 全序列相等（共享比较器；128 点逐点，无截断）
    assert len(actual1) == 128 and len(actual2) == 128, "实例全量 128 点"
    assert value_equal(actual1, expect1), "序列一全序列相等"
    assert value_equal(actual2, expect2), "序列二全序列相等"
    axis_actual = option["xAxis"][0]["data"] if isinstance(option["xAxis"], list) else option["xAxis"]["data"]
    assert value_equal(axis_actual, [str(i) for i in range(128)]), "类目轴全量相等"
    # 比较器挑战：第 65 点、中段、末点任一差异都必须被拒绝
    for label, mutate in (
        ("第65点", lambda arr: arr.__setitem__(64, arr[64] + 0.5)),
        ("中段", lambda arr: arr.__setitem__(30, arr[30] + 0.5)),
        ("末点", lambda arr: arr.__setitem__(-1, arr[-1] + 0.5)),
    ):
        mutated = list(actual1)
        mutate(mutated)
        assert not value_equal(mutated, expect1), f"{label}差异必须被比较器拒绝"
        assert value_equal(actual1, expect1), "原序列不受影响"


def test_render_x06_font_size(chrome):
    template = {"title": "字号", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "文", "type": "text",
                              "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                              "text": {"gap": 8, "overflow": "scroll", "style": {},
                                       "blocks": [
                                           {"id": "b1", "format": "plain", "content": "第一段",
                                            "style": {"fontSize": 18}},
                                           {"id": "b2", "format": "plain", "content": "第二段",
                                            "style": {"fontSize": 20}}]}}]}
    evidence = render_template(chrome, template)
    styles = {t["text"]: t["fontSize"] for t in evidence["texts"]}
    assert styles.get("第一段") == "18px", f"computed 18px（实际 {styles}）"
    assert styles.get("第二段") == "20px", "第二段不动"


def test_render_x15_note_background(chrome):
    template = {"title": "背景", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "文", "type": "text",
                              "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                              "text": {"gap": 8, "overflow": "scroll",
                                       "style": {"backgroundColor": "#e5e7eb"},
                                       "blocks": [{"id": "b1", "format": "plain", "content": "内容",
                                                   "style": {}}]}}]}
    evidence = render_template(chrome, template)
    # X15 整体背景在 .report-text 容器上（text.style 应用位置）
    bg = evidence.get("wrapperBg") or (evidence["texts"][0].get("backgroundColor") if evidence["texts"] else None)
    assert bg == "rgb(229, 231, 235)", f"computed 背景（实际 {bg}）"


def test_render_table_format(chrome):
    """T07/T08/T11：数字/精度/千分位在真实表格 DOM 的显示文本。"""
    template = {"title": "表格", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "表", "type": "table",
                              "layout": {"x": 0, "y": 0, "w": 4, "h": 1},
                              "table": {"columns": [
                                  {"id": "c1", "key": "name", "title": "名称", "type": "text"},
                                  {"id": "c2", "key": "v", "title": "数值", "type": "number",
                                   "format": "number", "precision": 2, "grouping": True},
                                  {"id": "c3", "key": "p", "title": "比率", "type": "number",
                                   "format": "percent", "precision": 1},
                              ], "rows": [
                                  {"name": "行A", "v": 1234567.891, "p": 0.4567},
                                  {"name": "行B", "v": 0, "p": -3.5},
                                  {"name": "行C", "v": None, "p": None},
                              ], "emptyText": "暂无数据"}}]}
    evidence = render_template(chrome, template, want_cells=True)
    cells = evidence.get("cells") or []
    assert "1,234,567.89" in cells, f"千分位+2位小数：{cells}"
    assert "45.7%" in cells, f"百分比精度1：{cells}"
    assert "0.00" in cells, "0 保留（非缺值）"
    assert "-350.0%" in cells or "-3.5" in cells or "-350%" in cells, f"负值百分比：{cells}"


def test_render_c30_stack_and_multi_series(chrome):
    template = {"title": "堆叠", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "柱", "type": "bar",
                              "layout": {"x": 0, "y": 0, "w": 4, "h": 1},
                              "options": {"xAxis": {"type": "category", "data": ["甲", "乙"]},
                                          "yAxis": {"type": "value"},
                                          "series": [
                                              {"type": "bar", "name": "一", "stack": "总量", "data": [1, 2]},
                                              {"type": "bar", "name": "二", "stack": "总量", "data": [3, 4]}]}}]}
    evidence = render_template(chrome, template)
    series = evidence["charts"][0]["option"]["series"]
    assert all(s.get("stack") == "总量" for s in series), "两系列同 stack"
    assert [s["data"] for s in series] == [[1, 2], [3, 4]], "单项值保留"


def _nested_k14_template() -> dict:
    """custom→custom→文本/仪表；两个内层容器同名（嵌套层）不同 ID，数据各归其主。"""
    def leaf_text(item_id: str, content: str) -> dict:
        return {"id": item_id, "title": "嵌套层", "type": "text",
                "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                "text": {"gap": 6, "overflow": "clip", "style": {},
                         "blocks": [{"id": f"tb-{item_id}", "format": "plain",
                                     "content": content, "style": {}}]}}

    def leaf_gauge(item_id: str, value: int) -> dict:
        return {"id": item_id, "title": "嵌套层", "type": "gauge",
                "layout": {"x": 0, "y": 1, "w": 1, "h": 1},
                "options": {"series": [{"type": "gauge", "min": 0, "max": 100,
                                        "data": [{"value": value, "name": item_id[-1].upper()}]}]}}

    def inner_custom(item_id: str, value: int) -> dict:
        return {"id": item_id, "title": "嵌套层", "type": "custom",
                "layout": {"x": (0 if item_id.endswith("a") else 1), "y": 0, "w": 1, "h": 1},
                "custom": {"grid": {"columns": 1, "rows": 2, "gap": 6},
                           "padding": 6, "overflow": "clip",
                           "items": [leaf_text(f"leaf-text-{item_id}", f"内层{item_id[-1].upper()}文本"),
                                     leaf_gauge(f"leaf-gauge-{item_id}", value)]}}

    outer_items = [inner_custom("inner-a", 31), inner_custom("inner-b", 77)]
    return {"title": "真嵌套", "accent": "#4272ff", "grid": GRID,
            "sections": [{"id": "comp-a", "title": "外层容器", "type": "custom",
                          "layout": {"x": 0, "y": 0, "w": 3, "h": 2},
                          "custom": {"grid": {"columns": 2, "rows": 1, "gap": 8},
                                     "padding": 8, "overflow": "clip", "items": outer_items}}]}


def test_render_k14_nested_custom(chrome):
    """CAP.K14 真实嵌套渲染（F11 复核补归属）：按父容器 itemPath 核对仪表值与文本。

    同名不同 ID 的两个内层容器（inner-a/inner-b）各自携带文本与仪表；探针保留每个
    图/文本的祖先 data-item-id 链，按 inner-a/inner-b 分别核对归属；再用交换数值的
    模板渲染一次，证明归属断言跟随数据（交换后按新容器归属，原归属必然失败）。
    """
    def nested(value_a: int, value_b: int) -> dict:
        def leaf_text(item_id: str, content: str) -> dict:
            return {"id": item_id, "title": "嵌套层", "type": "text",
                    "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                    "text": {"gap": 6, "overflow": "clip", "style": {},
                             "blocks": [{"id": f"tb-{item_id}", "format": "plain",
                                         "content": content, "style": {}}]}}

        def leaf_gauge(item_id: str, value: int) -> dict:
            return {"id": item_id, "title": "嵌套层", "type": "gauge",
                    "layout": {"x": 0, "y": 1, "w": 1, "h": 1},
                    "options": {"series": [{"type": "gauge", "min": 0, "max": 100,
                                            "data": [{"value": value, "name": item_id[-1].upper()}]}]}}

        def inner_custom(item_id: str, value: int) -> dict:
            return {"id": item_id, "title": "嵌套层", "type": "custom",
                    "layout": {"x": (0 if item_id.endswith("a") else 1), "y": 0, "w": 1, "h": 1},
                    "custom": {"grid": {"columns": 1, "rows": 2, "gap": 6},
                               "padding": 6, "overflow": "clip",
                               "items": [leaf_text(f"leaf-text-{item_id}", f"内层{item_id[-1].upper()}文本"),
                                         leaf_gauge(f"leaf-gauge-{item_id}", value)]}}

        outer_items = [inner_custom("inner-a", value_a), inner_custom("inner-b", value_b)]
        return {"title": "真嵌套", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "外层容器", "type": "custom",
                              "layout": {"x": 0, "y": 0, "w": 3, "h": 2},
                              "custom": {"grid": {"columns": 2, "rows": 1, "gap": 8},
                                         "padding": 8, "overflow": "clip", "items": outer_items}}]}

    def attributed(evidence: dict) -> dict:
        """按祖先 item-id 链归属：{inner-a: {gauges:[…], texts:[…]}, inner-b: …}。"""
        out = {"inner-a": {"gauges": [], "texts": []}, "inner-b": {"gauges": [], "texts": []}}
        for c in evidence["charts"]:
            if not c.get("option"):
                continue
            path = c.get("itemPath") or []
            for series in c["option"].get("series", []):
                s0 = series[0] if isinstance(series, list) else series
                if s0.get("type") == "gauge" and s0.get("data"):
                    value = s0["data"][0].get("value")
                    for container in ("inner-a", "inner-b"):
                        if container in path:
                            out[container]["gauges"].append(value)
        for t in evidence["texts"]:
            path = t.get("itemPath") or []
            for container in ("inner-a", "inner-b"):
                if container in path:
                    out[container]["texts"].append(t["text"])
        return out

    evidence = render_template(chrome, nested(31, 77))
    got = attributed(evidence)
    assert got["inner-a"]["gauges"] == [31], f"inner-a 仪表归属应为31：{got}"
    assert got["inner-b"]["gauges"] == [77], f"inner-b 仪表归属应为77：{got}"
    assert any("内层A文本" in t for t in got["inner-a"]["texts"]), f"inner-a 文本归属：{got}"
    assert any("内层B文本" in t for t in got["inner-b"]["texts"]), f"inner-b 文本归属：{got}"
    # 交换数值：归属必须跟随数据（31→inner-b、77→inner-a），证明不是凑巧集合相等
    evidence_swapped = render_template(chrome, nested(77, 31))
    got_swapped = attributed(evidence_swapped)
    assert got_swapped["inner-a"]["gauges"] == [77], f"交换后 inner-a 归应77：{got_swapped}"
    assert got_swapped["inner-b"]["gauges"] == [31], f"交换后 inner-b 归应31：{got_swapped}"


def test_render_i01_i02_image_resources(chrome):
    """F06：图片正例——生产 reportImageResources 真实上传/解码/刷新读取（同源页面）。"""
    evidence = chrome["render_and_collect"](None, "comp-a", image_probe=True)
    images = evidence["images"]
    uploaded = images["uploaded"]
    assert [m["type"] for m in uploaded] == ["image/png", "image/jpeg", "image/webp", "image/gif"], \
        f"四类合法格式全部上传成功：{uploaded}"
    assert all(m["width"] > 0 and m["height"] > 0 for m in uploaded), "真实解码出宽高"
    assert all(m["id"].startswith("report-image-") for m in uploaded), "resourceId 契约"
    by_type = {m["type"]: m for m in images["readBack"]}
    uploaded_by_type = {m["type"]: m for m in uploaded}
    for t in ("image/png", "image/jpeg", "image/webp", "image/gif"):
        row = by_type[t]
        assert row["persisted"], f"{t} 刷新后从 IndexedDB 读回 Blob（{row}）"
        assert row["width"] == uploaded_by_type[t]["width"], f"{t} 元数据宽高与上传时一致"
    assert images["resolved"]["urlIsBlob"], "resolveReportImage 产出 objectURL"
    assert images["resolved"]["width"] > 0, "解析带原始宽高"
    assert images["listCount"] >= 4, "资源列表含全部上传"
    assert not images["listHasBlob"], "列表只含元数据不含 blob（渲染/组件 JSON 只用 resourceId）"


def test_render_k04_child_types(chrome):
    """CAP.K04 嵌套子图换类型真实渲染：容器内饼图与折线子块各自成实例。"""
    template = {"title": "子图类型", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "容器", "type": "custom",
                              "layout": {"x": 0, "y": 0, "w": 3, "h": 2},
                              "custom": {"grid": {"columns": 2, "rows": 1, "gap": 8}, "padding": 8,
                                         "overflow": "clip", "items": [
                                             {"id": "inner-pie", "title": "内层饼", "type": "pie",
                                              "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                                              "options": {"series": [{"type": "pie", "data": [
                                                  {"name": "甲", "value": 3}, {"name": "乙", "value": 4}]}]}},
                                             {"id": "inner-line", "title": "内层线", "type": "line",
                                              "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
                                              "options": {"xAxis": {"type": "category", "data": ["甲", "乙"]},
                                                          "yAxis": {"type": "value"},
                                                          "series": [{"type": "line", "name": "温度",
                                                                      "data": [3, 7]}]}}]}}]}
    evidence = render_template(chrome, template)
    options = [c["option"] for c in evidence["charts"] if c["option"]]
    types = []
    for option in options:
        for series in option.get("series", []):
            types.append(series[0]["type"] if isinstance(series, list) else series.get("type"))
    assert "pie" in types, f"饼图子块真实渲染：{types}"
    assert "line" in types, f"折线子块真实渲染：{types}"


def test_m01_power_visible(chrome):
    """M01（20261222 任务书 §3.2）：真实 Chrome 首次渲染——带数载荷的
    "总功率"名称、数值、kW 单位可见；0 渲染为 0 而非缺失占位。期望值来自
    载荷本身（独立给出，不来自渲染回读）。"""
    template = {"title": "能耗总览", "accent": "#4272ff", "grid": GRID,
                "sections": [{"id": "comp-a", "title": "能耗总览", "type": "metrics",
                              "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                              "metrics": {"columns": 2, "gap": 8, "items": [
                                  {"id": "mi-zero", "label": "当前耗电", "value": 0, "unit": "kWh",
                                   "format": "number", "precision": 0},
                                  {"id": "mi-neg", "label": "回差", "value": -3.5, "unit": "℃",
                                   "format": "number", "precision": 1},
                                  {"id": "mi-pct", "label": "负荷率", "value": 7.25, "unit": "%",
                                   "format": "number", "precision": 2},
                                  {"id": "mi-power", "label": "总功率", "value": 127.3, "unit": "kW",
                                   "format": "number", "precision": 1},
                              ]}}]}
    evidence = render_template(chrome, template)
    metrics = {m["id"]: m for m in evidence.get("metrics") or []}
    assert set(metrics) == {"mi-zero", "mi-neg", "mi-pct", "mi-power"}, \
        f"四张指标卡齐全：{sorted(metrics)}"
    power = metrics["mi-power"]
    assert power["label"] == "总功率", f"名称可见（实际 {power}）"
    assert power["value"] == "127.3", f"模拟数值按精度显示（实际 {power['value']}）"
    assert power["unit"] == "kW", f"单位 kW 可见（实际 {power}）"
    # 零值是真实 0，不是缺失占位
    assert metrics["mi-zero"]["value"] == "0", f"0 显示为 0（实际 {metrics['mi-zero']})"
    assert metrics["mi-zero"]["label"] == "当前耗电" and metrics["mi-zero"]["unit"] == "kWh"
    assert metrics["mi-neg"]["value"] == "-3.5", "负数保号显示"
