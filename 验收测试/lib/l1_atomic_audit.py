# -*- coding: utf-8 -*-
"""20261222 弱断言审查 · 底表自洽审计工具。

核对回填后的《02-第一层逐条审查底表》与冻结集/账本/参数实例的一致性：
每条冻结分支必须有审查行、判定必须取值合法、非充分判定必须有反例或阻塞
说明、共用节点必须逐条定位断言、参数化实例必须覆盖、新增/换绑检查的证据
必须来自本轮批次、账本失败分支不得被记为通过。

仅供本单审查与自测使用；小样本可注入（同 l1_delivery 测试法）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: 完整判定允许取值 → 是否需要反例/阻塞说明
VERDICTS_NEED_EVIDENCE = {
    "弱断言已补强", "漏测已补", "错绑已改", "规格未决", "环境阻塞", "受阻保留",
    "未验证", "部分验证",
}
VERDICTS_OK = {"充分", *VERDICTS_NEED_EVIDENCE}

#: 期望实例登记（与 l1_required.expected_instances 同源的展示键）
INSTANCE_KEYS = {"CAP.G04/directed-306", "CAP.G04/same-18", "CAP.W07/schema-18"}


def load_rows(path: Path) -> list[dict]:
    import csv
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def frozen_branches(frozen: dict) -> dict[str, dict]:
    """branchKey(CAPID/branchId) → {node, requirement}。"""
    out = {}
    for cid, cap in frozen["requirements"].items():
        for bid, node in cap["branches"].items():
            out[f"{cid}/{bid}"] = {"node": node, "requirement": cap.get("requirement") or ""}
    return out


def audit_rows(rows: list[dict], *, frozen: dict,
               ledger: dict | None = None,
               current_batch_id: str | None = None,
               instance_notes: dict[str, bool] | None = None) -> list[str]:
    """审计回填底表；返回问题列表（空=通过）。

    rows：底表行（字段同 02 CSV 列名）。``ledger``：覆盖账本（可选，提供时
    核对"账本失败但审查记为通过"）。``instance_notes``：参数实例键 → 是否
    已在底表标注覆盖（缺省视为未标注）。
    """
    problems: list[str] = []
    branches = frozen_branches(frozen)
    by_key: dict[str, dict] = {}
    instance_notes = instance_notes or {}

    for i, row in enumerate(rows):
        cap = (row.get("能力ID") or "").strip()
        bid = (row.get("检查ID") or "").strip()
        key = f"{cap}/{bid}"
        if key in by_key:
            problems.append(f"第{i + 2}行：审查行重复 {key}")
        by_key[key] = row
        start = (row.get("审查起点") or "").strip()
        if not start:
            problems.append(f"{key}：缺初始值（审查起点为空）")
        verdict = (row.get("完整判定（回填）") or "").strip()
        if not verdict:
            continue  # 未回填的行在"缺审查行"口径之外单独统计（允许未判定？不允许——下方核对缺失）
        if verdict not in VERDICTS_OK:
            problems.append(f"{key}：完整判定取值非法：{verdict}")
        counter = (row.get("反例失败证据（回填）") or "").strip()
        blocker = (row.get("漏检反例与补法") or "").strip()
        if verdict in VERDICTS_NEED_EVIDENCE and not counter and not blocker:
            problems.append(f"{key}：判定={verdict} 但缺反例失败证据/阻塞说明")
        assertion = (row.get("断言位置") or "").strip()
        if verdict == "充分" and not assertion:
            problems.append(f"{key}：判定=充分 但缺断言位置")
        # 20261222 定向补修：定位缺失（:None: / 定位失败 / 无断言行号）不得判充分。
        # 断言位置必须含真实行号且带行为判据（断言计数），否则该行只能标
        # 弱断言/未验证，或修复定位后重判。
        if verdict == "充分" and assertion:
            weak_loc = ":None:" in assertion or "定位失败" in assertion or "无断言" in assertion
            has_line = bool(re.search(r":\d+", assertion))
            if weak_loc or not has_line:
                problems.append(
                    f"{key}：断言位置未定位到真实断言行（{assertion[:80]}）却判充分")
        # 共用节点必须逐条定位：同节点映射数>1 时须给出行级定位或分支专属判据
        shared = row.get("同节点映射数") or ""
        if verdict == "充分" and shared.isdigit() and int(shared) > 1:
            content = (row.get("实际检查内容") or "").strip()
            if not assertion and not content:
                problems.append(f"{key}：单个旧节点冒认多项（共用 {shared} 映射）但未逐条定位断言")
        # 新增/换绑检查的证据须来自本轮批次
        if current_batch_id:
            evidence = counter
            for field in ("反例失败证据（回填）", "修后通过证据（回填）"):
                text = (row.get(field) or "").strip()
                if text:
                    evidence = text
                    break
            if evidence and ("level01_" in evidence) and (current_batch_id not in evidence) \
                    and verdict in VERDICTS_NEED_EVIDENCE:
                problems.append(f"{key}：历史批次冒认——证据 {evidence[:60]} 不含本轮批次 {current_batch_id}")

    # 缺审查行：冻结分支必须有对应审查行
    for key in branches:
        if key not in by_key:
            problems.append(f"缺审查行：{key}")

    # 参数实例覆盖登记
    for inst in INSTANCE_KEYS:
        if not instance_notes.get(inst):
            problems.append(f"漏参数实例：{inst} 未在底表登记逐实例覆盖")

    # 错误结果被接受：账本 FAIL/SKIP 分支不得记为充分
    if ledger is not None:
        lrows = ledger.get("ledger") or {}
        for cid, cap_row in lrows.items():
            for b in cap_row.get("branches") or []:
                key = f"{cid}/{b.get('branchId')}"
                result = (b.get("result") or "").upper()
                row = by_key.get(key)
                if row is None:
                    continue
                verdict = (row.get("完整判定（回填）") or "").strip()
                if result in {"FAIL", "FAILED"} and verdict == "充分":
                    problems.append(f"{key}：错误结果被接受——账本 FAIL 但审查记为充分")
                if result in {"SKIP", "SKIPPED"} and verdict == "充分":
                    problems.append(f"{key}：账本 SKIP 但审查记为充分")
    return problems
