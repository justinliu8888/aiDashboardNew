# -*- coding: utf-8 -*-
"""审查工具自测（20261222 任务书 §C）：l1_atomic_audit 的七类漏检必须各自
被准确发现；合规小样本必须通过。小样本注入（同 l1_delivery 测试法）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

from l1_atomic_audit import audit_rows  # noqa: E402

FROZEN = {
    "requirements": {
        "CAP.M01": {"branches": {
            "add-item": "tests/test_l1_content_operations.py::test_metric_operations_matrix",
            "dynamic-with-supply": "tests/test_l1_content_operations.py::test_m01_metric_with_supply",
        }},
        "CAP.G04": {"branches": {
            "directed-306": "tests/test_l1_content_operations.py::test_conversion_matrix",
        }},
    }
}

LEDGER = {
    "ledger": {
        "CAP.M01": {"branches": [{"branchId": "add-item", "result": "PASS"},
                                 {"branchId": "dynamic-with-supply", "result": "PASS"}]},
        "CAP.G04": {"branches": [{"branchId": "directed-306", "result": "FAIL"}]},
    }
}

BASE_ROW = {
    "能力ID": "CAP.M01", "检查ID": "add-item", "审查起点": "已初读，需补证",
    "断言位置": "tests/test_l1_content_operations.py:86: items[0]['value']==0",
    "实际检查内容": "新增项计数+原项值保留", "完整判定（回填）": "充分",
    "同节点映射数": "1", "反例失败证据（回填）": "", "修后通过证据（回填）": "",
    "漏检反例与补法": "",
}


ALL_INSTANCES = {"CAP.G04/directed-306": True, "CAP.G04/same-18": True, "CAP.W07/schema-18": True}


def _rows(*mods):
    """小样本：覆盖冻结集全部分支。mods 应用到指定 (能力ID,检查ID) 行；
    未带 ID 的 mod 应用到第一行（add-item）。"""
    rows = [
        dict(BASE_ROW, 能力ID="CAP.M01", 检查ID="add-item"),
        dict(BASE_ROW, 能力ID="CAP.M01", 检查ID="dynamic-with-supply"),
        dict(BASE_ROW, 能力ID="CAP.G04", 检查ID="directed-306"),
    ]
    for m in mods:
        m = dict(m)
        cap, bid = m.pop("能力ID", None), m.pop("检查ID", None)
        for row in rows:
            if cap is not None and row["能力ID"] == cap and row["检查ID"] == bid:
                row.update(m)
                break
        else:
            if cap is not None and bid is not None:
                rows.append(dict(BASE_ROW, 能力ID=cap, 检查ID=bid, **m))
            else:
                rows[0].update(m)
    return rows


def test_ok_minimal():
    problems = audit_rows(_rows(), frozen=FROZEN, instance_notes=ALL_INSTANCES)
    assert problems == [], problems


def test_shared_node_unlocated():
    """单个旧节点冒认多项：共用 2 映射却无断言定位/逐条内容。"""
    rows = _rows({"同节点映射数": "2", "断言位置": "", "实际检查内容": ""})
    problems = audit_rows(rows, frozen=FROZEN, instance_notes=ALL_INSTANCES)
    assert any("冒认多项" in p and "CAP.M01/add-item" in p for p in problems), problems


def test_missing_start_value():
    rows = _rows({"审查起点": ""})
    problems = audit_rows(rows, frozen=FROZEN, instance_notes=ALL_INSTANCES)
    assert any("缺初始值" in p for p in problems), problems


def test_failed_result_accepted():
    """账本 FAIL 的分支被审查记为充分。"""
    rows = _rows({"检查ID": "directed-306", "能力ID": "CAP.G04"})
    problems = audit_rows(rows, frozen=FROZEN, ledger=LEDGER,
                          instance_notes=ALL_INSTANCES)
    assert any("错误结果被接受" in p and "CAP.G04/directed-306" in p for p in problems), problems


def test_missing_audit_row():
    rows = [dict(BASE_ROW, 能力ID="CAP.M01", 检查ID="add-item")]  # 缺另两行
    problems = audit_rows(rows, frozen=FROZEN, instance_notes=ALL_INSTANCES)
    assert any("缺审查行" in p and "dynamic-with-supply" in p for p in problems), problems


def test_missing_counterexample():
    rows = _rows({"完整判定（回填）": "弱断言已补强", "反例失败证据（回填）": "",
                  "漏检反例与补法": ""})
    problems = audit_rows(rows, frozen=FROZEN, instance_notes=ALL_INSTANCES)
    assert any("缺反例失败证据" in p for p in problems), problems


def test_missing_param_instances():
    problems = audit_rows(_rows(), frozen=FROZEN, instance_notes={})
    assert any("漏参数实例" in p and "directed-306" in p for p in problems), problems


def test_history_batch_claimed():
    """新增检查的证据只引用历史批次号。"""
    rows = _rows({"完整判定（回填）": "漏测已补",
                  "反例失败证据（回填）": "level01_20261221_173403/audit/x.log",
                  "漏检反例与补法": "补强判据"})
    problems = audit_rows(rows, frozen=FROZEN, current_batch_id="level01_20261222_999999",
                          instance_notes=ALL_INSTANCES)
    assert any("历史批次冒认" in p for p in problems), problems


def test_illegal_verdict():
    rows = _rows({"完整判定（回填）": "感觉差不多"})
    problems = audit_rows(rows, frozen=FROZEN, instance_notes=ALL_INSTANCES)
    assert any("取值非法" in p for p in problems), problems


def test_duplicate_row():
    problems = audit_rows(_rows() * 2, frozen=FROZEN, instance_notes=ALL_INSTANCES)
    assert any("重复" in p for p in problems), problems


def test_unlocated_assertion_cannot_pass():
    """20261222 定向补修第三关：断言位置含 :None:（定位缺失）的行不得自动判充分。"""
    rows = _rows({"断言位置": "frontend/验证/x.test.cjs:None::CAP.A/b（表驱动循环生成）::定位失败或无断言"})
    problems = audit_rows(rows, frozen=FROZEN, instance_notes=ALL_INSTANCES)
    assert any("未定位到真实断言行" in p and "CAP.M01/add-item" in p for p in problems), problems
    # 正例：定位到真实行号后同一行通过
    rows2 = _rows({"断言位置": "frontend/验证/x.test.cjs:182::CAP.A/b（断言 3 处）"})
    problems2 = audit_rows(rows2, frozen=FROZEN, instance_notes=ALL_INSTANCES)
    assert not any("未定位" in p_ for p_ in problems2), problems2
