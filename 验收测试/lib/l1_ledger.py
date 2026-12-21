# -*- coding: utf-8 -*-
"""第一层能力账本聚合与正式校验（复审 F03/F04/F05 修订）。

- validate_l1_strict：代码映射 vs 冻结需求集（l1_required.py）+ 节点真实存在。
- collect_results(batch_dir)：从批次 audit 的 JUnit XML + node-results.json 读
  **本轮**逐节点实际结果；不读批外证据。
- annotate(capabilities, results)：逐分支关联结果 → PASS/FAIL/SKIP/MISSING，
  逐能力 → 完整/BLOCKED（部分）/部分/缺失。SKIP/MISSING 一律不计 PASS。
- gate_problems(ledger)：验收门禁问题清单；空列表=通过。
- fake_results：测试辅助（构造全 pass/skipped 结果集），生产入口不得使用。

入口（run.py）：validate --strict --layer 1 / ledger --run <批次目录> /
run --layer 1（全量或单能力）在结束时写 覆盖账本.json 并按 gate 定退出码。
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

from .l1_adapter import split_node_ids, verify_l1_nodes_exist
from .l1_required import diff_vs_capabilities, expected_instances, load_required

BRANCH_PASS, BRANCH_FAIL, BRANCH_SKIP, BRANCH_MISSING = "PASS", "FAIL", "SKIP", "MISSING"


# ---------------------------------------------------------------------------
# 静态校验（F04：独立冻结需求集）与正式入口 preflight（F08）
# ---------------------------------------------------------------------------

def validate_l1_strict() -> tuple[list[str], dict]:
    """第一层严格校验：冻结需求集对比 + 分支字段 + 节点真实存在。"""
    from .l1_capabilities import CAPABILITIES
    required = load_required()
    problems = list(diff_vs_capabilities(required, CAPABILITIES))
    if len(CAPABILITIES) != 270:
        problems.append(f"第一层能力数 {len(CAPABILITIES)} ≠ 270")
    seen_branches = set()
    all_nodes = []
    for cid, cap in sorted(CAPABILITIES.items()):
        if not cap.branches:
            problems.append(f"{cid} 无任何分支节点")
        if not cap.source:
            problems.append(f"{cid} 缺 source 依据")
        for b in cap.branches:
            key = f"{cid}/{b.branch_id}"
            if key in seen_branches:
                problems.append(f"重复分支：{key}")
            seen_branches.add(key)
            if not b.requirement:
                problems.append(f"{key} 空断言说明")
            all_nodes.append(b.node)
        for lid, reason in cap.layer2_only:
            if not reason or len(reason) <= 4:
                problems.append(f"{cid}/{lid} layer2Only 缺理由")
    missing = verify_l1_nodes_exist(all_nodes)
    for m in missing:
        problems.append(f"节点不存在：{m}")
    detail = {"layer": 1, "caps": len(CAPABILITIES), "branches": len(seen_branches),
              "missingNodes": missing[:20]}
    return problems, detail


def preflight_required_check() -> list[str]:
    """正式入口（run/ledger）启动任何测试子进程前必须先过本校验（F08）。

    只做冻结需求集对比（不做节点存在性收集，秒级返回）；任一问题即拒绝执行。
    """
    from .l1_capabilities import CAPABILITIES
    required = load_required()
    return list(diff_vs_capabilities(required, CAPABILITIES))


# ---------------------------------------------------------------------------
# 结果收集（F05：只认本轮批次证据）
# ---------------------------------------------------------------------------

def _junit_nodeid(tc, default_file: str) -> str:
    name = tc.get("name", "")
    file_attr = tc.get("file")
    if not file_attr:
        # classname 无 file 属性时重建路径；类包裹段（TestXxx 大写）不算路径段
        parts = [p for p in default_file.split("/") if p]
        if len(parts) > 1 and parts[-1][:1].isupper():
            parts = parts[:-1]
        file_attr = "/".join(parts) + (".py" if parts else "")
    return f"{file_attr}::{name}"


def result_evidence_files(batch_dir: Path) -> list[Path]:
    """实际消费的逐节点原始证据；收集、清单生成与身份核验共用此入口。"""
    batch_dir = Path(batch_dir)
    audit = batch_dir / "audit"
    files = sorted(p for p in audit.glob("*.xml") if p.is_file()) if audit.is_dir() else []
    node_results = batch_dir / "node-results.json"
    if not node_results.is_file():
        node_results = audit / "node-results.json"
    if node_results.is_file():
        files.append(node_results)
    return files


def collect_results(batch_dir: Path) -> dict:
    """从批次目录读本轮逐节点结果。证据缺失/批次目录非法 → 异常（不得当零结果）。

    F11：同一 nodeid 出现多次（如 backend.xml 与 critical.xml）按来源保留——
    状态冲突记 conflict=True（聚合为 FAIL），不得按文件顺序互相覆盖。
    """
    batch_dir = Path(batch_dir)
    if not (batch_dir / "批次.json").exists():
        raise FileNotFoundError(f"非批次目录（缺批次.json）：{batch_dir}")
    pytest_results: dict[str, dict] = {}
    node_results: dict[str, dict] = {}
    evidence_files = result_evidence_files(batch_dir)
    xml_files = [p for p in evidence_files if p.suffix == ".xml"]
    node_results_file = next((p for p in evidence_files if p.name == "node-results.json"),
                             batch_dir / "node-results.json")
    if not evidence_files:
        raise FileNotFoundError(f"批次目录无逐节点证据（audit/*.xml 与 node-results.json 均缺）：{batch_dir}")
    for xml in xml_files:
        try:
            root = ET.parse(xml).getroot()
        except ET.ParseError as exc:
            raise ValueError(f"JUnit XML 解析失败：{xml} → {exc}") from exc
        for tc in root.iter("testcase"):
            nid = _junit_nodeid(tc, tc.get("classname", "").split("#")[0].replace(".", "/"))
            status = "passed"
            for bad in ("failure", "error", "skipped"):
                if tc.find(bad) is not None:
                    status = "failed" if bad in ("failure", "error") else "skipped"
                    break
            prev = pytest_results.get(nid)
            if prev is None:
                pytest_results[nid] = {"status": status, "conflict": False, "sources": [xml.name]}
            elif prev["status"] != status:
                prev["conflict"] = True
                prev["status"] = "failed"          # 冲突按失败保留，不再覆盖
                prev["sources"].append(xml.name)
            else:
                prev["sources"].append(xml.name)
    nr = node_results_file
    if nr.exists():
        data = json.loads(nr.read_text(encoding="utf-8"))
        rows = data.get("results", []) if isinstance(data, dict) else data
        for row in rows:
            status = row.get("status")
            status = {"passed": "passed", "skipped": "skipped"}.get(status, "failed")
            key = f"{row.get('file')}::{row.get('name')}"
            prev = node_results.get(key)
            if prev is None:
                node_results[key] = {"status": status, "matchedName": row.get("matchedName"),
                                     "conflict": False, "sources": [1]}
            elif prev["status"] != status or (
                    prev.get("matchedName") and row.get("matchedName")
                    and prev["matchedName"] != row["matchedName"]):
                prev["conflict"] = True
                prev["status"] = "failed"      # 冲突按失败保留（F11：后写不得洗绿）
                prev["sources"].append(len(prev["sources"]) + 1)
            else:
                prev["sources"].append(len(prev["sources"]) + 1)
    return {"pytest": pytest_results, "node": node_results,
            "evidence": {"pytestXml": [p.name for p in xml_files],
                         "nodeResults": nr.name if nr.exists() else None}}


# ---------------------------------------------------------------------------
# 账本聚合（F03/F05：逐分支身份关联）
# ---------------------------------------------------------------------------

def _branch_result(branch_node: str, results: dict,
                   instance_expectation: list | None = None) -> tuple[str, str]:
    """单分支 → (result, 说明)。

    pytest：无参数映射节点若有冻结实例清单（F09），**优先逐实例核对**，父函数
    汇总结果不得提前返回；仅无冻结实例要求的普通节点才直接消费父函数结果。
    有 [参数] 的映射精确匹配；FAIL/SKIP/冲突分别保留。
    Node：身份必填（matchedName 为空=FAIL），全名须等于映射名或以「映射名:」开头；
    重复证据冲突=FAIL（F11：后写不得洗绿）。
    """
    expected = list(instance_expectation or [])
    if branch_node.startswith("frontend/"):
        want_file, _, want_name = branch_node.partition("::")
        hit = None
        for key, v in results["node"].items():
            if key.partition("::")[0] != want_file:
                continue
            nm = key.partition("::")[2]
            if nm == want_name or nm.startswith(want_name + ":"):
                hit = v
                break
        if hit is None:
            return BRANCH_MISSING, "本轮证据中无该 Node 测试结果"
        if hit.get("conflict"):
            return BRANCH_FAIL, f"Node 重复证据冲突（{len(hit.get('sources', []))} 条）"
        matched = hit.get("matchedName")
        # F11：身份必填——缺失/空/不符一律 FAIL
        if not matched or not (matched == want_name or matched.startswith(want_name + ":")):
            return BRANCH_FAIL, f"Node 结果身份缺失或不符：matchedName={matched!r}"
        if hit["status"] == "passed":
            return BRANCH_PASS, ""
        return (BRANCH_SKIP if hit["status"] == "skipped" else BRANCH_FAIL), \
            f"Node 测试状态={hit['status']}"
    # pytest：冻结实例优先（F09 复核：父函数汇总不得绕过实例核对）
    if expected:
        func = branch_node.partition("::")[2]
        file_part = branch_node.partition("::")[0]
        prefix_hits = {k: v for k, v in results["pytest"].items()
                       if k.partition("::")[0] == file_part
                       and k.partition("::")[2].startswith(func + "[")}
        seen_suffixes = {k.partition("::")[2][len(func) + 1:-1] for k in prefix_hits}
        missing_expected = [s for s in expected if s not in seen_suffixes]
        if missing_expected:
            return BRANCH_MISSING, f"冻结实例缺 {len(missing_expected)} 格（前几：{missing_expected[:3]}）"
        if any(v.get("conflict") for v in prefix_hits.values()):
            return BRANCH_FAIL, "参数化实例存在重复证据冲突"
        statuses = {v["status"] for v in prefix_hits.values()}
        if "failed" in statuses:
            return BRANCH_FAIL, f"参数化实例存在失败：{sorted(k for k, v in prefix_hits.items() if v['status'] == 'failed')[:3]}"
        if "skipped" in statuses:
            return BRANCH_SKIP, "参数化实例存在 skip"
        return BRANCH_PASS, ""
    # 无冻结实例的普通节点：直接消费该节点结果
    entry = results["pytest"].get(branch_node)
    if entry is not None:
        if entry.get("conflict"):
            return BRANCH_FAIL, f"重复证据冲突（{','.join(map(str, entry['sources']))}）"
        status = entry["status"]
        return {"passed": BRANCH_PASS, "skipped": BRANCH_SKIP}.get(status, BRANCH_FAIL), \
            ("" if status == "passed" else f"pytest 状态={status}")
    if "[" in branch_node:
        return BRANCH_MISSING, "本轮证据中无该 pytest 节点"
    func = branch_node.partition("::")[2]
    file_part = branch_node.partition("::")[0]
    prefix_hits = {k: v for k, v in results["pytest"].items()
                   if k.partition("::")[0] == file_part
                   and k.partition("::")[2].startswith(func + "[")}
    if not prefix_hits:
        return BRANCH_MISSING, "本轮证据中无该 pytest 节点（含参数化实例）"
    if any(v.get("conflict") for v in prefix_hits.values()):
        return BRANCH_FAIL, "参数化实例存在重复证据冲突"
    statuses = {v["status"] for v in prefix_hits.values()}
    if "failed" in statuses:
        return BRANCH_FAIL, f"参数化实例存在失败：{sorted(k for k, v in prefix_hits.items() if v['status'] == 'failed')[:3]}"
    if "skipped" in statuses:
        return BRANCH_SKIP, "参数化实例存在 skip"
    return BRANCH_PASS, ""


def annotate(capabilities: dict, results: dict) -> dict:
    """逐分支关联本轮结果，产出覆盖账本结构（instances=冻结参数实例清单）。"""
    instances = expected_instances()
    ledger = {}
    branch_pass = branch_fail = branch_skip = branch_missing = 0
    for cid, cap in capabilities.items():
        rows = []
        for b in cap.branches:
            result, note = _branch_result(b.node, results,
                                          instances.get(f"{cid}/{b.branch_id}"))
            rows.append({"branchId": b.branch_id, "node": b.node,
                         "requirement": b.requirement, "result": result, "note": note})
            if result == BRANCH_PASS:
                branch_pass += 1
            elif result == BRANCH_FAIL:
                branch_fail += 1
            elif result == BRANCH_SKIP:
                branch_skip += 1
            else:
                branch_missing += 1
        testable = [r for r in rows if r["result"] != BRANCH_MISSING]
        all_pass = all(r["result"] == BRANCH_PASS for r in rows)
        no_fail_skip = not any(r["result"] in (BRANCH_FAIL, BRANCH_SKIP) for r in rows)
        if cap.blocker and no_fail_skip and all(r["result"] == BRANCH_PASS for r in testable):
            # 受阻项：可测分支全 PASS，不可测正例为登记的产品缺口（不冒充完整）
            status = "BLOCKED（部分）"
        elif all_pass and not cap.blocker:
            status = "完整"
        elif any(r["result"] == BRANCH_PASS for r in testable):
            status = "部分"
        else:
            status = "缺失"
        ledger[cid] = {"group": cap.group, "source": cap.source, "branches": rows,
                       "layer2Only": [[lid, reason] for lid, reason in cap.layer2_only],
                       "blocker": cap.blocker, "status": status}
    full = sum(1 for v in ledger.values() if v["status"] == "完整")
    blocked = sum(1 for v in ledger.values() if v["status"] == "BLOCKED（部分）")
    partial = sum(1 for v in ledger.values() if v["status"] == "部分")
    missing = sum(1 for v in ledger.values() if v["status"] == "缺失")
    return {
        "summary": {"caps": len(capabilities), "full": full, "partial": partial,
                    "missing": missing, "blocked": blocked},
        "branchTotal": branch_pass + branch_fail + branch_skip + branch_missing,
        "branchPass": branch_pass, "branchFail": branch_fail,
        "branchSkip": branch_skip, "branchMissing": branch_missing,
        "evidence": results.get("evidence", {}),
        "ledger": ledger,
    }


def gate_problems(ledger: dict) -> list[str]:
    """验收门禁：任何分支 FAIL/SKIP/MISSING、任何能力非完整且非受阻 → 问题。"""
    problems = []
    for cid in sorted(ledger["ledger"]):
        cap = ledger["ledger"][cid]
        for row in cap["branches"]:
            if row["result"] == BRANCH_FAIL:
                problems.append(f"{cid}/{row['branchId']} FAIL：{row.get('note') or row['node']}")
            elif row["result"] == BRANCH_SKIP:
                problems.append(f"{cid}/{row['branchId']} SKIP（不计完成）：{row['node']}")
            elif row["result"] == BRANCH_MISSING:
                problems.append(f"{cid}/{row['branchId']} MISSING（本轮无结果）：{row['node']}")
        if cap["status"] == "部分":
            problems.append(f"{cid} 非完整（部分分支未过）")
        elif cap["status"] == "缺失":
            problems.append(f"{cid} 缺失（无可过分支）")
        elif cap["status"] == "BLOCKED（部分）" and not cap.get("blocker"):
            problems.append(f"{cid} 受阻状态缺 blocker 登记")
    return problems


# ---------------------------------------------------------------------------
# 批次身份（F11：runId/冻结版本/选集身份可离线校验）
# ---------------------------------------------------------------------------

def verify_batch_identity(batch_dir: Path) -> list[str]:
    """批次身份校验（F11 复核收紧）：
    - 目录名 == batch == runId（非空）；
    - frozenHash 匹配当前冻结需求集；
    - capIds 范围必填（全量=全部270；单能力=所选子集），selectionHash/selectionCount
      按**该范围子集**计算并核对（单能力批次不得套全量选集）；
    - 证据清单（证据清单.json）必填：runId 与批次一致、所列文件哈希与实际文件一致。
    """
    import hashlib
    from .l1_capabilities import CAPABILITIES
    from .l1_required import frozen_hash, selection_hash
    problems = []
    batch_dir = Path(batch_dir)
    meta_path = batch_dir / "批次.json"
    if not meta_path.exists():
        return [f"缺批次.json：{batch_dir}"]
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"批次.json 解析失败：{exc}"]
    dir_name = batch_dir.name
    recorded_batch = meta.get("batch")
    run_id = meta.get("runId")
    if recorded_batch != dir_name:
        problems.append(f"批次身份不符：目录={dir_name}，记录={recorded_batch}（旧证据不得挪用）")
    if not run_id or not isinstance(run_id, str):
        problems.append("批次缺 runId 或为空")
    elif run_id != dir_name:
        problems.append(f"runId 与目录不符：runId={run_id}，目录={dir_name}")
    fh = meta.get("frozenHash")
    current_frozen = frozen_hash()
    if not fh:
        problems.append("批次缺 frozenHash（冻结需求集版本身份），拒绝离线重建")
    elif fh != current_frozen:
        problems.append(f"冻结需求集版本不符：批次={fh[:12]}…，当前={current_frozen[:12]}…（须用批次自己的快照）")
    # 范围与选集
    cap_ids = meta.get("capIds")
    if cap_ids is None:
        problems.append("批次缺 capIds（能力范围），拒绝离线重建")
        cap_ids = []
    unknown = [cid for cid in cap_ids if cid not in CAPABILITIES]
    if unknown:
        problems.append(f"capIds 含未知能力：{unknown[:5]}")
        cap_ids = [cid for cid in cap_ids if cid in CAPABILITIES]
    subset = {cid: CAPABILITIES[cid] for cid in cap_ids}
    sh = meta.get("selectionHash")
    scoped_hash = selection_hash(subset)
    if not sh:
        problems.append("批次缺 selectionHash（选集身份），拒绝离线重建")
    elif sh != scoped_hash:
        problems.append(f"选集身份不符（按范围{len(cap_ids)}项）：批次={sh[:12]}…，当前范围={scoped_hash[:12]}…")
    count = meta.get("selectionCount")
    scoped_count = sum(len(c.branches) for c in subset.values())
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        problems.append(f"selectionCount 非法：{count!r}")
    elif count != scoped_count:
        problems.append(f"selectionCount 与范围不符：记录={count}，范围实际={scoped_count}")
    # 证据清单（run 身份落到证据端）
    manifest_path = batch_dir / "证据清单.json"
    if not manifest_path.exists():
        problems.append("缺证据清单.json（证据端 run 身份），拒绝离线重建")
    else:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            problems.append(f"证据清单.json 解析失败：{exc}")
            manifest = None
        if not isinstance(manifest, dict) or not manifest:
            problems.append("证据清单必须为非空对象")
            return problems
        if manifest.get("runId") != run_id:
            problems.append(f"证据清单 runId 与批次不符：清单={manifest.get('runId')}，批次={run_id}")
        files = manifest.get("files")
        if not isinstance(files, list) or not files:
            problems.append("证据清单 files 必须为非空列表")
            return problems
        listed = set()
        for item in files:
            rel = item.get("path") if isinstance(item, dict) else None
            if not isinstance(rel, str) or not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
                problems.append(f"证据清单路径非法：{rel!r}")
                continue
            if rel in listed:
                problems.append(f"证据清单路径重复：{rel}")
            listed.add(rel)
            fp = batch_dir / rel
            if not fp.is_file():
                problems.append(f"证据清单所列文件缺失：{rel}")
                continue
            actual = hashlib.sha256(fp.read_bytes()).hexdigest()
            if item.get("sha256") != actual:
                problems.append(f"证据文件哈希不符：{rel}")
        consumed = {p.relative_to(batch_dir).as_posix() for p in result_evidence_files(batch_dir)}
        if not consumed:
            problems.append("批次无逐节点原始证据")
        for rel in sorted(consumed - listed):
            problems.append(f"逐节点证据未列入清单：{rel}")
    return problems


# ---------------------------------------------------------------------------
# 测试辅助（仅供 test_l1_coverage_integrity.py 使用）
# ---------------------------------------------------------------------------

def fake_results(capabilities: dict, status: str = "passed") -> dict:
    """构造覆盖全部分支的结果集（status: passed/skipped/failed）。

    无参数的映射节点按冻结实例清单展开全部实例（F09 聚合口径）。
    """
    from .l1_required import expected_instances
    instances = expected_instances()
    branch_nodes = {f"{cap.cap_id}/{b.branch_id}": b.node
                    for cap in capabilities.values() for b in cap.branches}
    pytest_ids = [n for n in branch_nodes.values() if not n.startswith("frontend/")]
    pytest_results = {}
    emitted_prefix = set()
    for key, node in branch_nodes.items():
        if node.startswith("frontend/"):
            continue
        if "[" in node:
            pytest_results[node] = {"status": status, "conflict": False, "sources": ["fake.xml"]}
            continue
        if key in emitted_prefix:
            continue
        for suffix in instances.get(key, []):
            file_part, _, func = node.partition("::")
            pytest_results[f"{file_part}::{func}[{suffix}]"] = {
                "status": status, "conflict": False, "sources": ["fake.xml"]}
        if not instances.get(key):
            # 无冻结实例的非参数化函数：直出该节点
            pytest_results[node] = {"status": status, "conflict": False, "sources": ["fake.xml"]}
        emitted_prefix.add(key)
    node_results = {}
    for key, node in branch_nodes.items():
        if node.startswith("frontend/"):
            file, _, name = node.partition("::")
            node_results[node] = {"status": status, "matchedName": name}
    return {"pytest": pytest_results, "node": node_results,
            "evidence": {"pytestXml": ["fake.xml"], "nodeResults": "fake.json"}}
