# -*- coding: utf-8 -*-
"""检查点/用例状态模型与判分规则（T01 复审修订版）。

检查点：PASS/FAIL/NOT_REACHED/EVIDENCE_MISSING（未知状态一律非法，不得当 PASS）
用例：  PASS/BUSINESS_FAIL/DRIVER_FAIL/EVIDENCE_MISSING/NOT_REACHED/NOT_RUN/
        PRODUCT_GAP/SPEC_GAP/ENV_BLOCKED/BUDGET_EXHAUSTED

契约（20261215 测试修复Prompt A节）：
- 统一解析新旧两种检查结构（checkId/status 或 name/ok/detail），逐检查保留全部字段。
- PASS 必须是非空清单且全部检查实际到达并通过；含 FAIL→业务失败优先保留；
  含 EVIDENCE_MISSING→缺证；含 NOT_REACHED→未到达；未知状态→非法判分。
- 驱动/环境失败（无结构化输出、退出码非0且无逐检查证据）不得硬塞成 BUSINESS_FAIL。
- 退出码 0 不是业务断言；空 checks 永不为 PASS。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path

CHECK_PASS = "PASS"
CHECK_FAIL = "FAIL"
CHECK_NOT_REACHED = "NOT_REACHED"
CHECK_EVIDENCE_MISSING = "EVIDENCE_MISSING"
CHECK_UNKNOWN = "UNKNOWN"

KNOWN_CHECK_STATUSES = {CHECK_PASS, CHECK_FAIL, CHECK_NOT_REACHED, CHECK_EVIDENCE_MISSING}

CASE_PASS = "PASS"
CASE_BUSINESS_FAIL = "BUSINESS_FAIL"
CASE_DRIVER_FAIL = "DRIVER_FAIL"          # 驱动/环境/超时/崩溃——非产品业务结论
CASE_EVIDENCE_MISSING = "EVIDENCE_MISSING"
CASE_NOT_REACHED = "NOT_REACHED"
CASE_PRODUCT_GAP = "PRODUCT_GAP"
CASE_SPEC_GAP = "SPEC_GAP"
CASE_ENV_BLOCKED = "ENV_BLOCKED"
CASE_BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
CASE_NOT_RUN = "NOT_RUN"

ARRIVED = {CASE_PASS, CASE_BUSINESS_FAIL}


@dataclass
class CheckResult:
    checkId: str
    requirementId: str = ""
    status: str = CHECK_EVIDENCE_MISSING
    expected: str = ""
    actual: str = ""
    evidenceRefs: list = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def normalize_checks(raw: list | None, default_requirement: str = "") -> tuple[list[dict], list[str]]:
    """统一解析新旧检查结构。返回 (规范化checks, 解析问题列表)。

    - 新格式：{checkId, status, expected, actual, requirementId?, evidenceRefs?, reason?}
    - 旧格式：{name, ok(bool), detail}
    - status 缺失/非法 → 记 UNKNOWN 问题，落 EVIDENCE_MISSING（绝不猜 PASS）。
    """
    problems: list[str] = []
    out: list[dict] = []
    if raw is None:
        return out, ["检查清单缺失"]
    if not isinstance(raw, list):
        return out, ["检查清单不是数组"]
    for i, c in enumerate(raw):
        if not isinstance(c, dict):
            problems.append(f"checks[{i}] 不是对象")
            out.append(CheckResult(checkId=f"checks[{i}]", status=CHECK_EVIDENCE_MISSING,
                                   reason="检查项不是对象").to_dict())
            continue
        cid = str(c.get("checkId") or c.get("name") or f"checks[{i}]")
        status = c.get("status")
        if status is None and "ok" in c:
            ok = c.get("ok")
            status = CHECK_PASS if ok is True else (CHECK_FAIL if ok is False else None)
        status = str(status).upper() if isinstance(status, str) and status else None
        if status == "SKIP":
            status = CHECK_NOT_REACHED
        if status not in KNOWN_CHECK_STATUSES:
            problems.append(f"checks[{i}]({cid}) 状态非法或缺失：{c.get('status')!r}")
            status = CHECK_EVIDENCE_MISSING
        out.append({
            "checkId": cid,
            "requirementId": str(c.get("requirementId") or c.get("requirement") or default_requirement),
            "status": status,
            "expected": str(c.get("expected", "")),
            "actual": str(c.get("actual", c.get("detail", ""))),
            "evidenceRefs": list(c.get("evidenceRefs") or []),
            "reason": str(c.get("reason", "")),
            "sourceFormat": "new" if c.get("checkId") else "old",
        })
    return out, problems


def derive_case_status(checks: list[dict]) -> str:
    """严格判分（T01）：
    - 空清单 → NOT_RUN（永不为 PASS）；
    - 任一 FAIL → BUSINESS_FAIL（业务失败优先保留）；
    - 任一 EVIDENCE_MISSING → EVIDENCE_MISSING；
    - 任一 NOT_REACHED → NOT_REACHED（必需未到达不得 PASS）；
    - 未知状态在 normalize 后不可能出现；非空且全 PASS → 才 PASS。
    驱动/环境失败由调用方在无结构化检查时直接给 DRIVER_FAIL，不经本函数洗白。
    """
    if not checks:
        return CASE_NOT_RUN
    statuses = [str(c.get("status")) for c in checks]
    if CHECK_FAIL in statuses:
        return CASE_BUSINESS_FAIL
    if CHECK_EVIDENCE_MISSING in statuses:
        return CASE_EVIDENCE_MISSING
    if CHECK_NOT_REACHED in statuses:
        return CASE_NOT_REACHED
    if all(s == CHECK_PASS for s in statuses):
        return CASE_PASS
    return CASE_EVIDENCE_MISSING


def driver_fail_check(case_id: str, reason: str, exit_code: int | None = None) -> dict:
    """驱动/环境级失败检查项（不冒充业务失败）。"""
    return CheckResult(
        checkId="驱动执行", requirementId="测试基建",
        status=CHECK_EVIDENCE_MISSING,
        expected="驱动结构化输出完整结果",
        actual=f"驱动失败：{reason}" + (f"（exit={exit_code}）" if exit_code is not None else ""),
        reason="驱动/环境失败——非产品业务结论").to_dict()


def check(cid: str, ok: bool | None, expected: str, actual: str,
          requirement: str = "", reason: str = "", refs: list | None = None) -> dict:
    if ok is None:
        status = CHECK_NOT_REACHED
    elif ok is True:
        status = CHECK_PASS
    else:
        status = CHECK_FAIL
    return CheckResult(checkId=cid, requirementId=requirement, status=status,
                       expected=expected, actual=actual, reason=reason,
                       evidenceRefs=refs or []).to_dict()


def not_reached(cid: str, requirement: str, why: str) -> dict:
    return CheckResult(checkId=cid, requirementId=requirement,
                       status=CHECK_NOT_REACHED, reason=why).to_dict()


def missing_evidence(cid: str, requirement: str, why: str) -> dict:
    return CheckResult(checkId=cid, requirementId=requirement,
                       status=CHECK_EVIDENCE_MISSING, reason=why).to_dict()


def value_equal(a, b) -> bool:
    """共享等价比较公开入口（R26 口径：null≠0、类型严格、{value:x} 对称解包、
    数组等长逐元素、对象按键集合、数值 1e-9 容差）。F07 起渲染全序列比对使用。"""
    return _value_equal(a, b)


def tail_diff_fail_index(a: list, b: list) -> int | None:
    """128点尾差检测：返回第一个不同索引；完全相同返回None。拒绝截断摘要。

    严格值语义：数值按浮点比较；None 与任何数值不等（0≠null）；类型不同不等。
    """
    if a is None or b is None:
        return 0
    if len(a) != len(b):
        return min(len(a), len(b))
    for i, (x, y) in enumerate(zip(a, b)):
        if _value_equal(x, y):
            continue
        return i
    return None


def _value_equal(x, y) -> bool:
    """产品契约冻结的等价规则（R26与JS strictValueEqual 同口径）：
    - None 严格等于 None（对应 JS null；缺失键在调用侧区分）；
    - 布尔严格；数值按 1e-9 容差；字符串严格；
    - {value:x} 包装对称解包（单侧包装 vs 标量按解包后比较）；
    - 数组逐元素且长度相等；普通对象按键集合深度比较；
    - 递归只沿字段/元素下降，无自引用分支。
    """
    # 仅纯包装可归一化；name/unit等业务字段必须参与完整比较。
    if isinstance(x, dict) and set(x) == {"value"}:
        return _value_equal(x["value"], y)
    if isinstance(y, dict) and set(y) == {"value"}:
        return _value_equal(x, y["value"])
    if x is None or y is None:
        return x is None and y is None
    if isinstance(x, bool) or isinstance(y, bool):
        return x is y
    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
        return abs(float(x) - float(y)) <= 1e-9
    if isinstance(x, dict) and isinstance(y, dict):
        if set(x.keys()) != set(y.keys()):
            return False
        return all(_value_equal(x[k], y[k]) for k in x)
    if isinstance(x, list) and isinstance(y, list):
        return len(x) == len(y) and all(_value_equal(a, b) for a, b in zip(x, y))
    return x == y


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
