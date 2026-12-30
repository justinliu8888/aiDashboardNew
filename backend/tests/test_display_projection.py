"""G3：填数投影核对与真实浏览器取证（20261224 任务书 §七）。

- 先验载荷：两层嵌套、共享与独立系列、静态系列、两个总数、表格、
  原生格式符与白名单外引用逐项比较；缺一个非零项、颜色错位、只更新
  一个总数等坏副本由同一比较器分别报错。
- 浏览器取证：带数目标标注填充状态与载荷版本；左 65% 双环 / 右 35% 总数
  与表格 / 6px 实测间隔 / 色块列 / 悬停显示与移开隐藏；容差按任务书执行。

数字与业务词仅为本测试夹具样例。
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path

import pytest

from app.config import get_settings
from app.services import simulated_data
from app.services.display_data_plan import evaluate_display_data_plan
from app.services.display_projection import chart_series_sources, verify_materialized
from app.services.trial_service import RENDERER_VERSION, canonical_sha256

from tests.test_display_data_plan import PLAN, G0_ROWS

# 夹具行含分类色（用户样例原文给出；仅测试数据）。
G0_ROWS = [dict(r, color=c) for r, c in zip(
    G0_ROWS, ["#CCFF75", "#FF595E", "#FFD58A", "#D5E5F2", "#000000"])]
from tests.test_display_review import (
    USER_TEXT, baseline_component, control_component, free_port, make_settings,
    report_template,
)

# ---- 夹具：G0 目标的良好候选（与 G2 相同的数据计划）----


def good_component() -> dict:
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
    # 文本标记与新槽位对齐（基线占位标记是 statusTotal）
    total_item = next(it for it in comp["custom"]["items"] if it["id"] == "item-total")
    total_item["text"]["blocks"][0]["content"] = "合计 {{slots.total}} 台"
    comp["slotReferences"] = [
        # 环读非零投影（隐藏零值扇区），表读全量（保留零值行）——02B §2 判定例
        {"path": ["item-rings"], "slot": "chart", "slotId": "detailVisible",
         "targetType": "pie", "nameField": "label", "valueField": "amount",
         "series": [{"seriesId": "外环"}, {"seriesId": "内环"}]},
        {"path": ["item-table"], "slot": "table", "slotId": "detail", "targetType": "table"},
        {"path": ["item-total"], "slot": "text:tb-total", "slotId": "total",
         "targetType": "text"}]
    plan = copy.deepcopy(PLAN)
    plan["outputs"].insert(1, {"slotId": "detailVisible", "from": "groups",
                               "op": "filter",
                               "where": {"field": "amount", "op": "notZero"}})
    comp["displayDataPlan"] = plan
    # G3.2 夹具：左 65% / 右 35% 列轨道；右侧行 auto（总数）+ 1fr（表格）；
    # 表格首列 24px 色块（swatch），第二列名称与数量；双环同起始角同向。
    comp["custom"]["grid"]["tracks"] = ["65%", "35%"]
    comp["custom"]["grid"]["rowTracks"] = ["auto", "1fr"]
    comp["custom"]["grid"]["gap"] = 6
    table = next(it for it in comp["custom"]["items"] if it["id"] == "item-table")
    table["table"]["showHeader"] = False
    table["table"]["columns"] = [
        {"id": "c-k", "key": "color", "title": "色标", "format": "swatch",
         "width": 24, "align": "center", "swatch": {"size": 6, "colorField": "color",
                                                    "labelField": "label"}},
        {"id": "c-l", "key": "label", "title": "名称与数量", "width": 120}]
    rings = next(it for it in comp["custom"]["items"] if it["id"] == "item-rings")
    rings["options"] = {"series": [
        {"type": "pie", "id": "外环", "name": "外环", "radius": ["55%", "80%"],
         "startAngle": 90, "clockwise": True, "data": []},
        {"type": "pie", "id": "内环", "name": "内环", "radius": ["35%", "50%"],
         "startAngle": 90, "clockwise": True, "data": []}]}
    return comp


def evaluate_plan(component: dict) -> dict:
    """独立求值计划（含全量与非零两个投影输出）。"""
    plan = component.get("displayDataPlan") or {}
    values, problems, _ = evaluate_display_data_plan(plan, {"groups": G0_ROWS})
    assert problems == [], problems
    return values


def _plan_results(values: dict) -> dict:
    """计划求值 → 槽位结果（环=非零投影，表=全量投影，标量=合计）。"""
    return {
        "detail": {"rows": values["detail"], "source": "displayPlan"},
        "detailVisible": {"rows": values["detailVisible"], "source": "displayPlan"},
        "total": {"value": values["total"], "source": "displayPlan"},
    }


def _evaluate(component: dict) -> dict:
    return evaluate_plan(component)


def _expected_series_data() -> list[dict]:
    """独立计算：两环各 4 非零项（零值仅在表格），顺序/原值/名称逐项。"""
    return [{"name": r["label"], "value": r["amount"]}
            for r in G0_ROWS if r["amount"] != 0]


# ===========================================================================
# G3.1：先验载荷
# ===========================================================================

def test_chart_review_distinguishes_static_mixed_and_implicit():
    comp = good_component()
    ref = comp['slotReferences'][0]
    values = evaluate_plan(comp)
    ref['series'].pop()
    rings = comp['custom']['items'][0]['options']['series']
    rings[1]['data'] = [{'name': 'reference', 'value': 74}]
    filled = simulated_data.apply_supply_to_component(comp, _plan_results(values))
    assert filled['custom']['items'][0]['options']['series'][1] == rings[1]
    assert verify_materialized(comp, filled, declared_outputs=values) == []
    assert [(f['scope'], f['slotId']) for f in chart_series_sources(comp)] == [
        ('series', ref['slotId']), ('static', None)]
    del ref['series']
    assert [f['scope'] for f in chart_series_sources(comp)] == ['chart', 'chart']
    comp['slotReferences'].remove(ref)
    assert [f['scope'] for f in chart_series_sources(comp)] == ['static', 'static']


def test_materialize_stable_targets():
    """带数载荷逐项对照：两层嵌套、共享系列、静态系列、两个总数、表格、原生格式符。"""
    comp = good_component()
    values = _evaluate(comp)
    filled = simulated_data.apply_supply_to_component(copy.deepcopy(comp), _plan_results(values))

    # 两个环（共享源逐系列映射）：名称/值/顺序逐项 == 独立期望（非零 4 项，零值仅在表）
    expected = _expected_series_data()
    rings = next(it for it in filled["custom"]["items"] if it["id"] == "item-rings")
    series = rings["options"]["series"]
    assert len(series) == 2, f"两层系列都应填充（实际 {len(series)}）"
    for s in series:
        got = [{"name": d.get("name"), "value": d.get("value")} for d in s.get("data") or []]
        assert got == expected, f"系列 {s.get('id')} 数据不符：{got}"
    # 半径（同心结构）保留
    assert series[0]["radius"] == ["55%", "80%"] and series[1]["radius"] == ["35%", "50%"]
    # 系列名/ID 不被填数器改写
    assert [s.get("id") for s in series] == ["外环", "内环"]

    # 右侧总数文本：标记解析为 95（独立期望 74+13+3+5+0）
    total_text = next(it for it in filled["custom"]["items"] if it["id"] == "item-total")
    content = total_text["text"]["blocks"][0]["content"]
    assert "{{slots." not in content and "95" in content, content
    # 原始定义不被填数污染（仍带标记）
    assert "{{slots." in comp["custom"]["items"][1]["text"]["blocks"][0]["content"]

    # 表格：行集=全量 5 行（含零值行），列不被扩列
    table = next(it for it in filled["custom"]["items"] if it["id"] == "item-table")
    rows = table["table"]["rows"]
    assert len(rows) == 5, f"表格保留全部分类（实际 {len(rows)} 行）"
    assert [r.get("label") for r in rows] == [r["label"] for r in G0_ROWS]
    keys = [c.get("key") for c in table["table"]["columns"]]
    # 列集与声明一致（color 色块列 + label 名称列），不扩列
    assert keys == ["color", "label"], f"列集不被扩列：{keys}"

    # 原生格式符与转义字面量不被误替换
    native = copy.deepcopy(comp)
    blk = native["custom"]["items"][1]["text"]["blocks"][0]
    blk["content"] = "格式 {b} {c} {d} 字面量 {{slots.total}} 保持"
    filled_native = simulated_data.apply_supply_to_component(
        copy.deepcopy(native), {"total": {"value": 95, "source": "displayPlan"}})
    content_native = filled_native["custom"]["items"][1]["text"]["blocks"][0]["content"]
    assert "{b} {c} {d}" in content_native, content_native

    # verify_materialized 对良好载荷零问题
    issues = verify_materialized(comp, filled, declared_outputs=values)
    assert issues == [], [i["message"] for i in issues]


def test_detect_corrupted_projection():
    """坏副本逐一被同一比较器报出：缺非零项/颜色错位/只更新一个总数/残留标记。"""
    comp = good_component()
    values = _evaluate(comp)
    filled = simulated_data.apply_supply_to_component(copy.deepcopy(comp), _plan_results(values))
    codes_of = lambda issues: {i["details"]["code"] for i in issues}  # noqa: E731

    # 反例1：内环缺一个非零项（填数后系列数据被裁）
    bad1 = copy.deepcopy(filled)
    rings = next(it for it in bad1["custom"]["items"] if it["id"] == "item-rings")
    rings["options"]["series"][1]["data"] = rings["options"]["series"][1]["data"][:3]
    issues = verify_materialized(comp, bad1, declared_outputs=values)
    assert codes_of(issues) & {"SERIES_DATA_LOST", "CATEGORY_MAPPING_CHANGED"}, \
        [i["message"] for i in issues]

    # 反例2：颜色错位（调色板与分类键不按声明对应）
    bad2 = copy.deepcopy(filled)
    rings2 = next(it for it in bad2["custom"]["items"] if it["id"] == "item-rings")
    rings2["options"]["series"][0]["data"] = list(
        reversed(rings2["options"]["series"][0]["data"]))
    issues2 = verify_materialized(comp, bad2, declared_outputs=values)
    assert "CATEGORY_MAPPING_CHANGED" in codes_of(issues2), \
        f"顺序错位必须报分类映射问题：{[i['message'] for i in issues2]}"

    # 反例3：只更新一个总数（右侧文本残留标记 → UNRESOLVED_MARKER）
    bad3 = copy.deepcopy(comp)  # 未填数：标记仍在
    issues3 = verify_materialized(comp, bad3, declared_outputs=values)
    assert "UNRESOLVED_MARKER" in codes_of(issues3), \
        [i["message"] for i in issues3]

    # 反例4：表格行被截断（前 N 项改变行集依据）
    bad4 = copy.deepcopy(filled)
    table = next(it for it in bad4["custom"]["items"] if it["id"] == "item-table")
    table["table"]["rows"] = table["table"]["rows"][:2]
    issues4 = verify_materialized(comp, bad4, declared_outputs=values)
    assert "TABLE_ROWS_CHANGED" in codes_of(issues4)

    # 反例5：列被扩列（时序列混入）
    bad5 = copy.deepcopy(filled)
    table5 = next(it for it in bad5["custom"]["items"] if it["id"] == "item-table")
    table5["table"]["columns"].append({"id": "c-t", "key": "time", "title": "时间"})
    issues5 = verify_materialized(comp, bad5, declared_outputs=values)
    assert "TABLE_COLUMNS_CHANGED" in codes_of(issues5)

    # 反例6：正确输入被填数器破坏 → implementationFault（不让模型改正确候选）
    bad6 = copy.deepcopy(filled)
    rings6 = next(it for it in bad6["custom"]["items"] if it["id"] == "item-rings")
    rings6["options"]["series"][0]["data"] = []
    issues6 = verify_materialized(comp, bad6, declared_outputs=values)
    fault_issues = [i for i in issues6 if i["details"].get("implementationFault")]
    assert fault_issues, f"空内环应标实现故障：{[i['message'] for i in issues6]}"


def test_projection_requirement_binding(tmp_path, monkeypatch):
    """问题挂 requirementId：要求 target 与投影路径对应。"""
    comp = good_component()
    values = _evaluate(comp)
    filled = simulated_data.apply_supply_to_component(copy.deepcopy(comp), _plan_results(values))
    rings = next(it for it in filled["custom"]["items"] if it["id"] == "item-rings")
    rings["options"]["series"][1]["data"] = []
    requirements = [{"id": "req-rings", "source": {"quote": "两层同心圆环"},
                     "target": {"path": "custom.items.item-rings"},
                     "expect": {"type": "relation"}, "evidence": "render"}]
    issues = verify_materialized(comp, filled, declared_outputs=values,
                                 requirements=requirements)
    assert issues and all(
        i["details"].get("requirementId") in (None, "req-rings") for i in issues)
    assert any(i["details"].get("requirementId") == "req-rings" for i in issues), \
        [i["details"] for i in issues]


# ===========================================================================
# G3.2：真实浏览器取证（pytest 外壳 → frontend/验证 驱动）
# ===========================================================================

@pytest.fixture()
def display_service(tmp_path, monkeypatch):
    """进程内隔离 FastAPI 服务（静态前端 + API + 临时库，fake 模式）。"""
    import threading
    import time
    import urllib.request
    import uvicorn
    # 环境先于 Settings 构造（fake 模型 + 测试支持）
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "svc-seed.db"))
    monkeypatch.setattr(get_settings, "__wrapped__", None, raising=False)
    from app.config import Settings
    from app.main import create_app
    from app.storage.sqlite_store import Store
    port = free_port()
    settings = Settings()
    settings.session_db_path = tmp_path / "svc.db"
    settings.log_dir = tmp_path / "logs"
    settings.env_file_used = None
    settings.render_artifact_dir = tmp_path / "render"
    settings.render_base_url = f"http://127.0.0.1:{port}/"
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
        pytest.fail("隔离服务未能启动")
    yield {"port": port, "base_url": f"http://127.0.0.1:{port}/"}
    server.should_exit = True


def _run_driver(tmp_path, service, driver: str, case_args: list[str]) -> dict:
    """启动浏览器驱动并核对退出码；证据落 DISPLAY_TEST_EVIDENCE/<driver>/。"""
    import os
    import subprocess
    evidence = Path(os.environ.get("DISPLAY_TEST_EVIDENCE") or tmp_path)
    case_dir = evidence / Path(driver).stem
    case_dir.mkdir(parents=True, exist_ok=False)
    driver_path = Path(__file__).resolve().parents[2] / "frontend" / "验证" / driver
    proc = subprocess.run(
        ["node", str(driver_path), service["base_url"], str(case_dir), *case_args],
        capture_output=True, text=True, timeout=240, cwd=str(driver_path.parents[1]))
    out = {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}
    (case_dir / "driver-run.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
    assert proc.returncode == 0, f"浏览器驱动失败：{proc.stdout[-1500:]}\n{proc.stderr[-500:]}"
    results_file = case_dir / "results.json"
    if results_file.exists():
        return json.loads(results_file.read_text("utf-8"))
    return out


def test_browser_visual_evidence(tmp_path, monkeypatch, display_service):
    """固定夹具的 Chrome 兼容回归，不是组件 222 冻结原文的正式取证。"""
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    evidence = Path(os.environ.get("DISPLAY_TEST_EVIDENCE") or tmp_path)
    monkeypatch.setenv("DISPLAY_TEST_EVIDENCE", str(evidence))
    results = _run_driver(tmp_path, display_service,
                          "display-visual-evidence.cjs", [])
    assert results.get("ok") is True, results
    assert results["evidenceKind"] == "compatibility-fixture"
    checks = {c["name"]: c["ok"] for c in results["checks"]}
    assert len(checks) == len(results["checks"]), results
    required = ("trial 渲染成功", "左右分区 65/35 容差", "双环同心且同向",
                     "表格色块列 24px/6px 与 6px 实测间隔",
                     "表格保留全部 5 行且色块颜色按行对应（无色号文字）",
                     "单元格外沿与分隔线 computed style", "零值项仅保留在表格（图形 4 项）",
                     "右侧总数为明细合计 95", "截图页面没有图表配置错误",
                     "悬停显示类别数量占比且移开隐藏",
                     "反例:交换内环数据被比较器拒绝")
    assert checks == dict.fromkeys(required, True), results
    case = evidence / "display-visual-evidence"
    for phase in ("positive", "negative"):
        assert (case / f"{phase}.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    positive = json.loads((case / "positive-dom.json").read_text())
    negative = json.loads((case / "negative-dom.json").read_text())
    expected = [(row["label"], row["amount"]) for row in G0_ROWS if row["amount"]]
    for doc, inner in ((positive, expected), (negative, expected[::-1])):
        series = doc["rings"]["series"]
        assert [s["id"] for s in series] == ["外环", "内环"]
        assert [[(d["name"], d["value"]) for d in s["items"]] for s in series] == [expected, inner]


def test_preview_apply_canvas_parity(tmp_path, monkeypatch, display_service):
    """经真实页面：打开时强制画布重画、关闭不应用、再打开确认并刷新；
    应用前画布保留基线，应用后数值/颜色/两环/表格与已验预览逐项一致。"""
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    results = _run_driver(tmp_path, display_service,
                          "display-preview-parity.cjs", [])
    assert results.get("ok") is True, results
    checks = {c["name"]: c for c in results.get("checks", [])}
    for required in ("打开预览时画布保持基线", "关闭不应用", "零写入",
                     "应用后画布外环与已验预览逐项一致",
                     "应用后画布内环同步",
                     "应用后刷新读回一致"):
        matched = {name: c for name, c in checks.items() if required in name}
        assert matched, f"缺少取证项：{required}（实际 {sorted(checks)}）"
        assert all(c["ok"] for c in matched.values()), matched


def test_browser_dynamic_center_total(tmp_path, display_service):
    """Re-render one definition with two shared datasets through the actual Chrome renderer."""
    from app.services.component_contract import slot_contract_issues

    component = good_component()
    comp_id = component["id"]
    rings, _, table = component["custom"]["items"]
    rings["options"]["animation"] = False
    rings["options"]["title"] = {"text": "{{slots.total}}", "left": "center", "top": "middle",
                                 "textStyle": {"color": "#ffffff", "fontSize": 24}}
    rings["options"]["color"] = [row["color"] for row in G0_ROWS]
    table["table"]["columns"].append({"id": "qty", "key": "amount", "title": "数量", "width": 48})
    plan = component["displayDataPlan"]
    plan["datasets"][0]["fields"]["color"] = "string"
    plan["outputs"][0]["fields"].append("color")
    before = copy.deepcopy(component)
    assert slot_contract_issues(component) == []
    cases = []
    for first in (74, 75):
        rows = copy.deepcopy(G0_ROWS)
        rows[0]["amount"] = first
        values, problems, _ = evaluate_display_data_plan(plan, {"groups": rows})
        assert problems == []
        filled = simulated_data.apply_supply_to_component(component, _plan_results(values))
        total = sum(row["amount"] for row in rows)
        assert filled["custom"]["items"][0]["options"]["title"]["text"] == str(total)
        assert filled["custom"]["items"][1]["text"]["blocks"][0]["content"] == f"合计 {total} 台"
        assert verify_materialized(component, filled, declared_outputs=values) == []
        filled["payloadFill"] = {"filled": True, "payloadVersion": str(total), "targetId": comp_id}
        cases.append({"payload": {"template": {"title": "G3", "grid": {"columns": 4, "rows": 3},
                                               "sections": [filled]}, "targetId": comp_id},
                      "rows": rows, "total": total})
    assert component == before
    fixture_path = tmp_path / "dynamic-total.json"
    fixture_path.write_text(json.dumps(cases), "utf-8")
    results = _run_driver(tmp_path, display_service, "display-dynamic-center.cjs", [str(fixture_path)])
    assert [result["total"] for result in results["cases"]] == [95, 96]
