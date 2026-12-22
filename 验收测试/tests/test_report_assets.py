# -*- coding: utf-8 -*-
"""test_report_assets.py（T09）：真实坏文件挑战 check_assets/decode_png/PNG生成格式。"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from lib import report  # noqa: E402
from lib.selfcheck import _png_bytes  # noqa: E402


def test_png_generator_is_valid_rgb(tmp_path: Path):
    """T09：PNG生成格式必须合法（RGB每行3*w+filter）且被完整解码器接受。"""
    data = _png_bytes(8, 4)
    ok, why, (w, h) = report.decode_png(data)
    assert ok, f"自产PNG必须可解码：{why}"
    assert (w, h) == (8, 4)


def test_corrupt_zlib_detected(tmp_path: Path):
    ok, why, _ = report.decode_png(_png_bytes(8, 4, corrupt="zlib"))
    assert not ok and "压缩数据损坏" in why


def test_short_pixel_data_detected(tmp_path: Path):
    ok, why, _ = report.decode_png(_png_bytes(8, 4, corrupt="short"))
    assert not ok and "像素数据不足" in why


def test_non_png_detected():
    ok, why, _ = report.decode_png(b"not a png at all" * 4)
    assert not ok


def _mk_batch(tmp_path: Path, shots: dict, extra_html: str = "") -> Path:
    """构造一个最小真实批次目录：attempt目录+results.jsonl+详情页。"""
    batch = tmp_path / "level02_test"
    att = batch / "cases" / "X" / "attempt-01"
    (att / "screenshots").mkdir(parents=True)
    (att / "命令.log").write_text("$ x\n exit=0 duration=1ms\n", encoding="utf-8")
    import json as _json
    (att / "检查结果.json").write_text(_json.dumps([{"checkId": "a", "status": "PASS"}]), encoding="utf-8")
    for name, blob in shots.items():
        (att / "screenshots" / name).write_bytes(blob)
    row = {"caseId": "X", "attempt": "attempt-01", "status": "PASS", "workDir": "", "command": "",
           "checks": [{"checkId": "a", "status": "PASS"}],
           "screenshots": [{"file": f"screenshots/{n}"} for n in shots]}
    (batch / "results.jsonl").write_text(_json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    (batch / "批次.json").write_text(_json.dumps({"batch": "level02_test"}), encoding="utf-8")
    detail = batch / "cases" / "X" / "查看详情.html"
    detail.write_text(extra_html or "<html></html>", encoding="utf-8")
    return batch


def test_check_assets_passes_on_valid_batch(tmp_path: Path):
    batch = _mk_batch(tmp_path, {"good.png": _png_bytes(16, 8)})
    assert report.check_assets(batch) == []


def test_check_assets_flags_corrupt_png(tmp_path: Path):
    batch = _mk_batch(tmp_path, {"bad.png": _png_bytes(16, 8, corrupt="zlib")})
    problems = report.check_assets(batch)
    assert any("bad.png" in p and "解码" in p for p in problems), problems


def test_check_assets_flags_missing_screenshot(tmp_path: Path):
    batch = _mk_batch(tmp_path, {})
    row = {"caseId": "X", "attempt": "attempt-01", "status": "PASS", "workDir": "", "command": "",
           "checks": [], "screenshots": [{"file": "screenshots/gone.png"}]}
    (batch / "results.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    problems = report.check_assets(batch)
    assert any("gone.png" in p for p in problems), problems


def test_check_assets_flags_broken_html_link(tmp_path: Path):
    html = "<html><body><img class='shot' src='attempt-01/screenshots/good.png'>" \
           "<img src='attempt-01/screenshots/nope.png'></body></html>"
    batch = _mk_batch(tmp_path, {"good.png": _png_bytes(16, 8)}, extra_html=html)
    problems = report.check_assets(batch)
    assert any("nope.png" in p for p in problems), problems
    assert not any("good.png" in p for p in problems), problems


def test_check_assets_zero_case_batch_rejected(tmp_path: Path):
    batch = tmp_path / "empty"
    batch.mkdir()
    problems = report.check_assets(batch)
    assert any("零用例" in p for p in problems)


def test_nested_rerun_updates_main_batch_navigation(tmp_path, monkeypatch):
    from run import refresh_batch_navigation

    root = tmp_path / "验收结果"
    monkeypatch.setattr("run.default_output_root", lambda: root)
    first = root / "level01_20261221_170000"
    rerun = root / "本轮验收" / "official" / "level01_20261221_173403"
    for index, batch in enumerate((first, rerun), start=1):
        batch.mkdir(parents=True)
        meta = {
            "batch": batch.name, "layer": 1, "mode": "fake",
            "startedAt": f"2026-12-21T09:0{index}:00+00:00",
            "summary": {"selected": 5, "executed": 5, "passed": 5, "failed": 0, "unverified": 0},
            "capability": {"branchPass": 529, "branchTotal": 529, "blocked": 3},
        }
        (batch / "批次.json").write_text(json.dumps(meta), encoding="utf-8")
        (batch / "results.jsonl").write_text('{"status":"PASS"}\n' * 4, encoding="utf-8")
        for name in ("查看报告.html", "能力账本.html"):
            (batch / name).touch()
        page = refresh_batch_navigation(batch)
        assert page == root / "查看报告.html"
        assert (batch.parent / "查看报告.html").is_file()
        assert batch.name in page.read_text(encoding="utf-8")

    shutil.copytree(rerun, root / "可移植性抽检" / "副本" / "完整目录" / rerun.name)
    page = refresh_batch_navigation(rerun)
    rows = page.read_text(encoding="utf-8").splitlines()
    rerun_rows = [row for row in rows if row.startswith(f"<tr><td>{rerun.name}")]
    assert len(rerun_rows) == 1
    assert "受阻能力 3" in rerun_rows[0]
    assert "<td>5/5</td><td class='ok'>5</td>" in rerun_rows[0]
    assert rows.index(rerun_rows[0]) < next(i for i, row in enumerate(rows) if row.startswith(f"<tr><td>{first.name}"))
    _, links = report._html_asset_links(page)
    assert (rerun.relative_to(root) / "查看报告.html").as_posix() in [unquote(link) for link in links]
    assert all((root / unquote(link)).is_file() for link in links)

    standalone = tmp_path / "外部结果" / "level01_20261221_180000"
    shutil.copytree(rerun, standalone)
    original = page.read_bytes()
    assert refresh_batch_navigation(standalone) == standalone.parent / "查看报告.html"
    assert page.read_bytes() == original


def test_l1_report_links_individual_test_results(tmp_path: Path):
    batch = tmp_path / "level01_test"
    audit = batch / "audit"
    audit.mkdir(parents=True)
    (batch / "批次.json").write_text(json.dumps({"layer": 1, "batch": batch.name}), encoding="utf-8")
    checks = [{"checkId": "L1.K30覆盖映射", "status": "PASS"},
              {"checkId": "L1.pytest全量", "status": "PASS"}]
    (batch / "检查结果.json").write_text(json.dumps(checks), encoding="utf-8")
    (batch / "节点映射.json").write_text("{}", encoding="utf-8")
    (batch / "results.jsonl").write_text(json.dumps({
        "caseId": "L1.pytest.full", "attempt": "attempt-01", "status": "PASS",
        "checks": [checks[1]],
    }) + "\n", encoding="utf-8")
    (audit / "backend.xml").write_text("""<testsuite>
        <testcase classname="tests.test_api" name="test_pass"/>
        <testcase classname="tests.test_api" name="test_fail"><failure message="错位"/></testcase>
        <testcase classname="tests.test_api" name="test_skip"><skipped/></testcase>
        </testsuite>""", encoding="utf-8")
    (audit / "critical.xml").write_text(
        '<testsuite><testcase classname="tests.test_api" name="test_pass"/></testsuite>', encoding="utf-8")
    (audit / "node-results.json").write_text(json.dumps({"results": [
        {"file": "frontend/ui.test.cjs", "name": "shows row", "matchedName": "shows row", "status": "passed"},
        {"file": "frontend/ui.test.cjs", "name": "missing evidence", "status": "passed"},
    ]}), encoding="utf-8")

    report.render_all(batch)
    overview = (batch / "查看报告.html").read_text(encoding="utf-8")
    assert "href='逐测试结果.html'" in overview and "L1.K30覆盖映射" in overview
    assert "执行组日志" in overview
    overview_rows = overview.splitlines()
    pytest_row = next(row for row in overview_rows if row.startswith("<tr><td>L1.pytest全量</td>"))
    assert "<a href='cases/L1.pytest.full/查看详情.html'>L1.pytest.full</a>" in pytest_row
    k30_row = next(row for row in overview_rows if row.startswith("<tr><td>L1.K30覆盖映射</td>"))
    assert "无独立执行组 · <a href='节点映射.json'>查看节点映射</a>" in k30_row
    page = batch / "逐测试结果.html"
    html = page.read_text(encoding="utf-8")
    assert html.count("tests/test_api.py::test_pass") == 2
    assert html.count("data-result='PASS'") == 3
    assert html.count("data-result='FAIL'") == 1 and "错位" in html
    assert html.count("data-result='SKIP'") == 1
    assert html.count("data-result='EVIDENCE_MISSING'") == 1
    _, links = report._html_asset_links(page)
    assert all((batch / unquote(link)).is_file() for link in links if not link.startswith("#"))
