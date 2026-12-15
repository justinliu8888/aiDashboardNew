# -*- coding: utf-8 -*-
"""test_result_integrity.py（20261215测试Prompt A/E）：以真实坏输入挑战真实判分/解析函数。

不复制实现：直接调用 验收测试/lib/model.py、lib/runner.py 的真实函数复现 T01 错误形态。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent          # 验收测试/
sys.path.insert(0, str(HERE))

from lib import model  # noqa: E402
from lib.runner import derive_record_from_attempt  # noqa: E402


def test_not_reached_only_never_pass():
    """T01核心：仅NOT_REACHED的非空清单历史上误判PASS，必须为NOT_REACHED。"""
    checks = [model.not_reached("后续Apply", "PV01", "前置失败未点Apply")]
    assert model.derive_case_status(checks) == model.CASE_NOT_REACHED


def test_empty_checks_not_run():
    assert model.derive_case_status([]) == model.CASE_NOT_RUN


def test_unknown_status_not_pass():
    """未知状态（SKIPPED_OK等）不得当PASS，须落缺证并记录解析问题。"""
    normalized, problems = model.normalize_checks([{"checkId": "x", "status": "SKIPPED_OK"}])
    assert normalized[0]["status"] == model.CHECK_EVIDENCE_MISSING
    assert problems, "未知状态必须产生解析问题记录"
    assert model.derive_case_status(normalized) == model.CASE_EVIDENCE_MISSING


def test_business_fail_priority_over_missing_evidence():
    checks = [model.check("业务", False, "一致", "漂移", "K13"),
              model.missing_evidence("截图", "05§3", "采图失败")]
    assert model.derive_case_status(checks) == model.CASE_BUSINESS_FAIL


def test_new_and_old_check_formats_normalized():
    new = [{"checkId": "新", "status": "PASS", "expected": "a", "actual": "b", "requirementId": "R1"}]
    old = [{"name": "旧", "ok": True, "detail": "细节"}]
    n1, p1 = model.normalize_checks(new)
    n2, p2 = model.normalize_checks(old)
    assert not p1 and not p2
    assert n1[0]["checkId"] == "新" and n1[0]["status"] == "PASS"
    assert n1[0]["requirementId"] == "R1"
    assert n2[0]["checkId"] == "旧" and n2[0]["status"] == "PASS" and n2[0]["actual"] == "细节"
    assert n2[0]["sourceFormat"] == "old"


def test_strict_value_semantics():
    """T10：null≠0；'1'≠1——由Python侧 tail_diff_fail_index 反映。"""
    assert model.tail_diff_fail_index([None, 1], [0, 1]) == 0
    assert model.tail_diff_fail_index(["1", 1], [1, 1]) == 0
    assert model.tail_diff_fail_index([1.0] * 65 + [2], [1.0] * 65 + [3]) == 65
    assert model.tail_diff_fail_index([1, 2], [1, 2]) is None


def test_rederive_exit0_without_evidence_not_pass(tmp_path: Path):
    """退出0但无逐检查/截图证据：derive 不得 PASS（旧驱动兼容降级禁令）。"""
    case = {"caseId": "X", "fixtureId": None, "driverScript": "cases/x.cjs", "driverArgs": []}
    att = tmp_path / "attempt-01"
    att.mkdir(parents=True)
    (att / "命令.log").write_text("$ node x.cjs\n exit=0 duration=5ms\n", encoding="utf-8")
    rec = derive_record_from_attempt(case, att, "attempt-01")
    assert rec["status"] != model.CASE_PASS, f"exit0无证据被记为{rec['status']}"


def test_rederive_keeps_new_format_checks(tmp_path: Path):
    """新驱动checkId格式不得在rederive中掉成一条exit=0（T01）。"""
    case = {"caseId": "X", "fixtureId": None, "driverScript": "cases/x.cjs", "driverArgs": []}
    att = tmp_path / "attempt-01"
    att.mkdir(parents=True)
    (att / "命令.log").write_text("$ node x.cjs\n exit=0 duration=5ms\n", encoding="utf-8")
    import json
    (att / "检查结果.json").write_text(json.dumps([
        {"checkId": "要求1", "status": "PASS", "expected": "a", "actual": "a"},
        {"checkId": "要求8", "status": "FAIL", "expected": "width=3", "actual": "width=2"},
    ], ensure_ascii=False), encoding="utf-8")
    rec = derive_record_from_attempt(case, att, "attempt-01")
    ids = [c["checkId"] for c in rec["checks"]]
    assert "要求1" in ids and "要求8" in ids, f"逐检查丢失：{ids}"
    assert rec["status"] == model.CASE_BUSINESS_FAIL


def test_rederive_driver_crash_not_business_fail(tmp_path: Path):
    """驱动崩溃（exit非0、无证据）不得硬塞成 BUSINESS_FAIL。"""
    case = {"caseId": "X", "fixtureId": None, "driverScript": "cases/x.cjs", "driverArgs": []}
    att = tmp_path / "attempt-01"
    att.mkdir(parents=True)
    (att / "命令.log").write_text("$ node x.cjs\n exit=1 duration=5ms\n", encoding="utf-8")
    rec = derive_record_from_attempt(case, att, "attempt-01")
    assert rec["status"] == model.CASE_EVIDENCE_MISSING, rec["status"]


def test_status_recomputed_after_screenshot_append(tmp_path: Path):
    """采图校验后必须重算最终状态：先PASS后追加缺证不得保留PASS。"""
    from lib.runner import BatchRunner
    case_dir = tmp_path / "cases" / "X"
    att = case_dir / "attempt-01"
    (att / "screenshots").mkdir(parents=True)
    (att / "命令.log").write_text("$ x\n exit=0 duration=1ms\n", encoding="utf-8")
    import json
    (att / "screenshots" / "broken.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 10)
    rec = {"caseId": "X", "attempt": "attempt-01", "status": model.CASE_PASS,
           "checks": [model.check("项", True, "a", "a", "R")], "exitCode": 0, "command": "", "workDir": ""}
    r = BatchRunner.__new__(BatchRunner)
    r.batch_dir = tmp_path
    r.validate_screenshots(att, rec)
    final = model.derive_case_status(rec["checks"])
    assert final != model.CASE_PASS, f"坏截图追加缺证后仍PASS"
