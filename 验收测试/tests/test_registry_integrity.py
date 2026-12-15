# -*- coding: utf-8 -*-
"""test_registry_integrity.py（T06/A）：mode/layer/suite/case冲突拒绝；计划与可执行区分。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from lib import registry  # noqa: E402
from lib.validate import ready_to_run  # noqa: E402


def test_mode_conflict_rejected():
    """fake服务不得跑real名义case（反之亦然）——select_cases必须拒绝。"""
    with pytest.raises(KeyError, match="mode冲突"):
        registry.select_cases(2, "fake", None, "L2.REAL.M8.V.O3")
    with pytest.raises(KeyError, match="mode冲突"):
        registry.select_cases(2, "real", None, "L2.UI.PV03.base")


def test_unknown_case_rejected():
    with pytest.raises(KeyError):
        registry.select_cases(2, "fake", None, "L2.UI.不存在的用例")


def test_suite_mode_consistency():
    """focus套件全是fake名义；含real用例的suite在fake请求下拒绝。"""
    focus = registry.select_cases(2, "fake", "focus", None)
    assert focus and all(c["caseId"].startswith("L2.UI.") for c in focus)
    with pytest.raises(KeyError, match="冲突"):
        registry.select_cases(2, "fake", "model-smoke", None)


def test_ready_to_run_reports_gap():
    """T06：计划格与可执行格分开统计；当前注册为定向子集，缺口如实报告。"""
    ready = ready_to_run(registry.all_registered())
    assert ready["planCells"] >= ready["cellsRegisteredByCaseId"]
    assert ready["cellsNotRegistered"] > 0, "当前计划格远多于注册集，缺口必须如实存在"
    assert ready["cellsRegisteredByCaseId"] == len(ready["registeredCaseCellIds"])
    assert ready["cellsRegisteredByCaseId"] <= ready["registeredSubset"]
    # R28：seed文本不是冻结输入——字段命名不得宣称逐格冻结
    assert "implementedCells" not in ready and "cellsHaveFrozenInput" not in ready


def test_new_review_cases_registered():
    """本轮新例已注册且模式正确。"""
    pool = {c["caseId"]: c for c in registry.all_registered()}
    for cid, mode in [("L2.UI.CT08.clarification_recovery", "fake"),
                      ("L2.UI.M8.display_contract", "fake"),
                      ("L2.UI.IO08.late_response_owner", "fake"),
                      ("L2.REAL.X07.explicit_first.base", "real"),
                      ("L2.REAL.X07.all_text.base", "real"),
                      ("L2.REAL.CT08.clarification_recovery", "real")]:
        assert cid in pool, f"缺注册：{cid}"
        assert pool[cid]["mode"] == mode, cid
