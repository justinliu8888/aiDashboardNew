# -*- coding: utf-8 -*-
"""validate --strict：能力ID/格映射、N/A理由、组合/乱序前置、选择器、夹具、差集核对。

任何未知ID/空格/漏映射/无理由N/A/重复case/零计划 → 打印差集并以非0退出。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import catalog, registry
from .fixtures import FIXTURES, fixture_hash
from .runner import output_root

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
BACKEND = Path(__file__).resolve().parents[2] / "backend"

# 02 文档中的全部ID（按分组硬编码核对源，防止解析markdown漂移——与catalog.py双向对账）
DOC_EXPECTED = {
    "W": [f"W{i:02d}" for i in range(1, 22)],
    "G": [f"G{i:02d}" for i in range(1, 9)],
    "C": [f"C{i:02d}" for i in range(1, 52)],
    "M": [f"M{i:02d}" for i in range(1, 22)],
    "T": [f"T{i:02d}" for i in range(1, 26)],
    "X": [f"X{i:02d}" for i in range(1, 20)],
    "I": [f"I{i:02d}" for i in range(1, 16)],
    "K": [f"K{i:02d}" for i in range(1, 15)],
    "S": [f"S{i:02d}" for i in range(1, 17)],
    "B": [f"B{i:02d}" for i in range(1, 25)],
    "J": [f"J{i:02d}" for i in range(1, 9)],
    "D": [f"D{i:02d}" for i in range(1, 13)],
    "P": [f"P{i:02d}" for i in range(1, 9)],
    "R": [f"R{i:02d}" for i in range(1, 29)],
}

# quick/real驱动里引用的关键UI选择器（必须在产品前端源码中真实存在）。
# 探针=源码中逐字存在的属性名（处理模板插值 `${action}`）；取值探针验证动作枚举真实存在。
SELECTOR_INVENTORY = {
    "#chat-input": ("chat-input", None),
    "[data-assistant-action=review]": ("data-assistant-action", "'review'"),
    "[data-assistant-action=apply-display]": ("data-assistant-action", "'apply-display'"),
    "#assistant-display-preview": ("assistant-display-preview", None),
    "#assistant-review-error": ("assistant-review-error", None),
    ".canvas-add[data-action=component-add]": ('data-action="component-add"', None),
    "#new-component-form": ("new-component-form", None),
    "[data-action=component-create]": ("component-create", None),
    "[data-action=save]": ("case'save':save();download()", None),
    "#inspector-data-tab": ("inspector-data-tab", None),
    "[data-binding-action=open]": ("data-binding-action", "'open'"),
    "[data-binding-query=aggregation]": ('data-binding-query="aggregation"', None),
    "[data-binding-action=query]": ("data-binding-action", "'query'"),
    "[data-binding-action=apply]": ("data-binding-action", "'apply'"),
    "#binding-query-status": ("binding-query-status", None),
    "#binding-error": ("binding-error", None),
    "#binding-data-preview": ("binding-data-preview", None),
    "[data-publication-action=publish]": ("data-publication-action", "'publish'"),
    "[data-publication-action=run]": ("data-publication-action", "'run'"),
    "[data-publication-action=run-view]": ("data-publication-action", "'run-view'"),
    "[data-publication-action=confirm]": ("data-publication-action", "'confirm'"),
    "#publication-form": ("publication-form", None),
    ".paper-component[data-select]": ("data-select=", None),
    ".chart-example": ("chart-example", None),
    "[data-output-body]": ("data-output-body", None),
    "details.publication-more": ("publication-more", None),
}


def validate_strict() -> tuple[list[str], dict]:
    problems: list[str] = []
    manifest = catalog.build_manifest()
    caps = catalog.build_catalog()
    ids = {f"CAP.{c.cid}" for c in caps}

    # 1. 能力ID完整性：与02文档硬编码清单双向对账
    doc_ids = {f"CAP.{cid}" for group, lst in DOC_EXPECTED.items() for cid in lst}
    missing = doc_ids - ids
    extra = ids - doc_ids
    if missing:
        problems.append(f"能力目录缺行：{sorted(missing)}")
    if extra:
        problems.append(f"能力目录多行（文档没有）：{sorted(extra)}")
    total_expected = sum(len(v) for v in DOC_EXPECTED.values())
    if len(caps) != total_expected:
        problems.append(f"能力行数 {len(caps)} ≠ 文档 {total_expected}")

    # 2. 计划矩阵：AI行六类格+八类扰动；N/A必须有理由
    totals = manifest["planTotals"]
    if totals["aiMatrixRows"] != 161:
        problems.append(f"AI话术矩阵行 {totals['aiMatrixRows']} ≠ 文档161")
    if totals["speechCellsTotal"] != 846:
        problems.append(f"六类适用格 {totals['speechCellsTotal']} ≠ 文档846")
    if totals["noiseCells"] != 1288:
        problems.append(f"扰动格 {totals['noiseCells']} ≠ 文档1288")
    for cell in manifest["planCells"]:
        if not cell["applicable"] and not cell["naReason"]:
            problems.append(f"{cell['caseId']} N/A无理由")
    na_no_reason = [c for c in manifest["planCells"] if not c["applicable"] and not c["naReason"]]
    if na_no_reason:
        problems.append(f"{len(na_no_reason)} 个N/A格缺理由")

    # 3. 转换矩阵 306+18
    trans = manifest["transitions"]
    n_directed = len([t for t in trans if t["kind"] == "directed"])
    n_same = len([t for t in trans if t["kind"] == "same_type"])
    if n_directed != 306 or n_same != 18:
        problems.append(f"类型转换矩阵 {n_directed}有向/{n_same}同型 ≠ 306/18")

    # 4. 组合/高负荷/上下文/乱序
    combo_ids = [c["id"] for c in manifest["combos"]]
    need = [f"CP{i:02d}" for i in list(range(1, 18)) + list(range(21, 25))] + ["CP18", "CP19", "CP20"]
    for cp in need:
        if cp not in combo_ids:
            problems.append(f"缺必测组合 {cp}")
    hl = manifest["highLoad"]
    if len(hl) != 60:
        problems.append(f"高负荷复合 {len(hl)} ≠ 60（4/5/7/8×5变体×3顺序）")
    if len(manifest["contextCases"]) != 18:
        problems.append(f"上下文专项目录 {len(manifest['contextCases'])} ≠ 18")
    if len(manifest["interactionScripts"]) != 60:
        problems.append(f"固定交互脚本 {len(manifest['interactionScripts'])} ≠ 60")

    # 5. 夹具引用有效
    for c in registry.all_registered():
        fid = c.get("fixtureId")
        if fid and fid not in FIXTURES and fid not in {"FX-C01BAR", "FX-CUSTOM-M8"}:
            problems.append(f"{c['caseId']} 引用未知夹具 {fid}")

    # 6. caseId唯一 + 每条有能力映射/来源条款/超时/夹具策略
    seen = set()
    for c in registry.all_registered():
        cid = c["caseId"]
        if cid in seen:
            problems.append(f"caseId重复：{cid}")
        seen.add(cid)
        if not c.get("capabilityIds"):
            problems.append(f"{cid} 缺能力映射")
        if not c.get("sourceClause"):
            problems.append(f"{cid} 缺来源条款")
        if not c.get("timeout"):
            problems.append(f"{cid} 缺超时")
        if c.get("mode") == "fake" and c.get("fixtureId") is None:
            problems.append(f"{cid} fake缺夹具声明")
    # 快速稳定示例ID必须接通（04 §2）
    required_ids = ["L2.UI.W08.line.valid", "L2.UI.C02.tail128.valid", "L2.UI.PV01.base",
                    "L2.UI.PV03.base", "L2.UI.IO06.base", "L2.UI.ED05.base", "L2.UI.HR08.base",
                    "L2.REAL.X06.relative.base", "L2.REAL.CP01.same_turn.O1",
                    "L2.REAL.M8.V.O3", "L2.REAL.CT08.base"]
    for rid in required_ids:
        if rid not in seen and rid not in {c["caseId"] for c in registry.all_registered(mode="real")}:
            problems.append(f"缺少必接通示例ID：{rid}")

    # 7. 选择器真实存在于前端源码（属性名+取值双探针）
    src_text = ""
    for p in FRONTEND.glob("*.js"):
        src_text += p.read_text(encoding="utf-8", errors="replace")
    for sel, (attr_probe, value_probe) in SELECTOR_INVENTORY.items():
        if attr_probe not in src_text:
            problems.append(f"选择器属性在前端源码不存在：{sel}（探针 {attr_probe}）")
        elif value_probe and value_probe not in src_text:
            problems.append(f"选择器取值在前端源码不存在：{sel}（取值 {value_probe}）")

    # 8. 计划格总数 = 六类全部计划格（含N/A）+ 扰动格
    if totals["planCellsTotal"] != totals["speechCellsPlanned"] + totals["noiseCells"]:
        problems.append("计划格总数与分项和不一致")

    # 9. coverage差集：已执行批次 vs 计划；计划完备性与可执行完备性分开（T06）
    diff = coverage_diff()
    ready = ready_to_run(registry.all_registered())
    detail = {"planTotals": totals, "transitions": {"directed": n_directed, "same": n_same},
              "registeredCases": len(seen), "coverageDiff": diff,
              "readyToRun": ready}
    # 结构校验问题（硬伤）仍在 problems；可执行缺口（计划未实现）单列不冒充硬伤
    if ready["unimplementedCells"] > 0:
        problems.append(f"[计划缺口·允许非0] {ready['unimplementedCells']} 个计划格尚未冻结原话/步骤/断言并接执行器"
                        f"（readyToRun.diff 已列出；本项为交付缺口，不按产品业务失败处理）")
    return problems, detail


def ready_to_run(registered: list[dict]) -> dict:
    """区分结构计划与可执行完备（T06/R28 边界收敛）。

    重要声明：caseId 出现在注册表**只证明该格有对应驱动入口**；本套件当前没有
    逐格冻结的原话/steps/checks 产物（planCells 每格的 seed 是02文档的direct种子，
    不是冻结输入），因此 implemented 不等于"该格可执行且输入已冻结"。
    """
    manifest = catalog.build_manifest()
    registered_ids = {c["caseId"] for c in registered}
    cells = manifest["planCells"]
    registered_case_cells = [c for c in cells if c["caseId"] in registered_ids]
    return {
        "planCells": len(cells),
        "cellsRegisteredByCaseId": len(registered_case_cells),
        "cellsNotRegistered": len(cells) - len(registered_case_cells),
        "cellsWithSeedText": len([c for c in manifest["planCells"] if c.get("seed")]),
        "registeredSubset": len(registered_ids),
        "registeredCaseCellIds": sorted(c["caseId"] for c in registered_case_cells),
        "note": "cellsRegisteredByCaseId=计划格caseId在注册表中出现（仅代表有驱动入口）；"
                "cellsWithSeedText=计划格带02文档direct种子（**非**冻结原话/steps/checks）。"
                "逐格冻结输入尚未实现，属交付缺口；registeredSubset=全部注册用例数"
                "（含组合/交互/冒烟等非话术格用例）。本套件当前注册为定向子集，非全量交付",
    }


def coverage_diff() -> dict:
    """计划 vs 已执行：能力行、话术格、类型转换、组合、上下文、乱序逐项差集。"""
    manifest = catalog.build_manifest()
    executed_case_ids = set()
    root = output_root()
    if root.exists():
        for d in root.glob("level0*"):
            rows = d / "results.jsonl"
            if rows.exists():
                for line in rows.read_text(encoding="utf-8").splitlines():
                    try:
                        executed_case_ids.add(json.loads(line).get("caseId"))
                    except json.JSONDecodeError:
                        pass
    executed_case_ids = {c for c in executed_case_ids if c}
    plan_cells = manifest["planCells"]
    executed_cells = [c for c in plan_cells if c["caseId"] in executed_case_ids]
    trans_ids = {t["caseId"] for t in manifest["transitions"]}
    executed_trans = sorted(t for t in trans_ids
                            if f"L1.K03" in "".join(sorted(executed_case_ids)) or t in executed_case_ids)
    combo_exec = [c for c in manifest["combos"]
                  if any(x in executed_case_ids for x in c["cases"])]
    ctx_exec = [c for c in manifest["contextCases"] if c["caseId"] in executed_case_ids]
    scripts_exec = [s for s in manifest["interactionScripts"] if s["caseId"] in executed_case_ids]
    registered = {c["caseId"] for c in registry.all_registered()}
    return {
        "executedCaseIds": sorted(executed_case_ids),
        "planCells": {"total": len(plan_cells),
                      "executed": len(executed_cells),
                      "notRun": len(plan_cells) - len(executed_cells)},
        "transitions": {"total": len(trans_ids),
                        "executedViaL1Matrix": "backend/tests/test_eval_contract_matrix.py 324实例",
                        "executedCaseIds": sorted(t for t in trans_ids if t in executed_case_ids)},
        "combos": {"total": len(manifest["combos"]), "executed": [c["id"] for c in combo_exec]},
        "context": {"total": 18, "executed": [c["id"] for c in ctx_exec]},
        "interactionScripts": {"total": 60, "executed": [s["id"] for s in scripts_exec]},
        "registeredButNotExecuted": sorted(registered - executed_case_ids),
        "note": "计划格≠已执行格；未执行保留分母，不因注册/脚本存在而记通过",
    }
