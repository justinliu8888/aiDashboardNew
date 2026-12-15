# -*- coding: utf-8 -*-
"""test_report_assets.py（T09）：真实坏文件挑战 check_assets/decode_png/PNG生成格式。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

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
