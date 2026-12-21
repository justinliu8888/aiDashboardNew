# -*- coding: utf-8 -*-
"""L1 覆盖完整性自检（任务书 §4/B 关）：
反例证明（少CAP/少分支/坏节点/空断言/重复分支/假账本）会被拒，恢复有效映射后通过。
直接调用 l1_capabilities / l1_adapter 真实函数，不复制实现。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent       # 验收测试/
REPO = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "backend"))

from lib.l1_capabilities import CAPABILITIES  # noqa: E402
from lib.l1_adapter import resolve_l1_node_ids, verify_l1_nodes_exist, split_node_ids  # noqa: E402


def test_all_270_caps_present():
    assert len(CAPABILITIES) == 270, f"能力数 {len(CAPABILITIES)} ≠ 270"
    expected_groups = {"W", "G", "C", "M", "T", "X", "I", "K", "S", "B", "J", "D", "P", "R"}
    assert {c.group for c in CAPABILITIES.values()} == expected_groups
    counts = {"W": 21, "G": 8, "C": 51, "M": 21, "T": 25, "X": 19, "I": 15,
              "K": 14, "S": 16, "B": 24, "J": 8, "D": 12, "P": 8, "R": 28}
    actual = {}
    for cap in CAPABILITIES.values():
        actual[cap.group] = actual.get(cap.group, 0) + 1
    assert actual == counts, f"分组数量不一致：{actual} vs {counts}"


def test_every_cap_has_branches_and_source():
    for cid, cap in CAPABILITIES.items():
        assert cap.branches, f"{cid} 无分支"
        assert cap.source, f"{cid} 缺 source"
        for b in cap.branches:
            assert b.node, f"{cid}/{b.branch_id} 空节点"
            assert b.requirement, f"{cid}/{b.branch_id} 空断言说明"


def test_no_duplicate_branch_keys():
    seen = set()
    dups = []
    for cid, cap in CAPABILITIES.items():
        for b in cap.branches:
            key = f"{cid}/{b.branch_id}"
            if key in seen:
                dups.append(key)
            seen.add(key)
    assert not dups, f"重复分支：{dups[:5]}"


def test_all_nodes_exist_in_source():
    """映射到的每个节点必须真实存在于源码（收集+grep 测试名），防“声称有节点”。"""
    all_nodes = []
    for cap in CAPABILITIES.values():
        all_nodes.extend(cap.node_ids())
    missing = verify_l1_nodes_exist(all_nodes)
    assert not missing, f"缺失节点 {len(missing)} 个：{missing[:8]}"


def test_resolve_unknown_cap_rejected():
    with pytest.raises(KeyError):
        resolve_l1_node_ids("CAP.不存在")


def test_chart_atomic_param_nodes_collected():
    """C 组参数化节点必须真实可收集（防“映射有节点但pytest没有”）。"""
    chart_nodes = resolve_l1_node_ids("CAP.C25")
    assert chart_nodes, "C25 无节点"
    import subprocess
    files = sorted({nid.partition("::")[0] for nid in chart_nodes})
    collected = set()
    for f in files:
        proc = subprocess.run([str(REPO / "backend" / ".venv" / "bin" / "python"), "-m", "pytest",
                               "--collect-only", "-q", "-p", "no:cacheprovider", f],
                              cwd=str(REPO / "backend"), capture_output=True, text=True, timeout=120)
        collected |= {line.strip() for line in proc.stdout.splitlines() if line.startswith("tests/")}
    for nid in chart_nodes:
        assert nid in collected, f"节点未收集：{nid}"


def test_missing_branch_counterexample(tmp_path):
    """反例：删掉 C25 的 render 分支后，账本必须能发现缺分支（少分支即缺失）。"""
    from lib import l1_capabilities as mod
    saved = mod.CAPABILITIES["CAP.C25"].branches
    try:
        remaining = [b for b in saved if "render" not in b.branch_id]
        assert len(remaining) < len(saved), "反例构造失败"
        removed = [b for b in saved if "render" in b.branch_id]
        mod.CAPABILITIES["CAP.C25"].branches = remaining
        # 从删除后的映射重建节点清单，验证 render 分支不再出现（=可发现缺分支）
        ids_now = mod.CAPABILITIES["CAP.C25"].node_ids()
        for b in removed:
            assert b.node not in ids_now, "缺分支仍出现在账本中"
    finally:
        mod.CAPABILITIES["CAP.C25"].branches = saved


def test_fake_ledger_pass_counterexample():
    """反例：非零退出/未知状态不得写 PASS（直接调 derive_case_status 真实函数）。"""
    from lib.model import derive_case_status, CASE_PASS, CHECK_FAIL, CHECK_EVIDENCE_MISSING, CHECK_NOT_REACHED
    assert derive_case_status([]) == "NOT_RUN"
    assert derive_case_status([{"checkId": "x", "status": CHECK_FAIL}]) == "BUSINESS_FAIL"
    assert derive_case_status([{"checkId": "x", "status": CHECK_EVIDENCE_MISSING}]) == "EVIDENCE_MISSING"
    assert derive_case_status([{"checkId": "x", "status": CHECK_NOT_REACHED}]) == "NOT_REACHED"
    assert derive_case_status([{"checkId": "x", "status": "WEIRD"}]) == "EVIDENCE_MISSING"
    assert derive_case_status([{"checkId": "x", "status": "PASS"}]) == CASE_PASS


def test_node_test_names_match_files():
    """Node 测试名必须能在对应文件里找到（防名字漂移）。"""
    node_ids = []
    for cap in CAPABILITIES.values():
        node_ids.extend(cap.node_ids())
    _, node_tests = split_node_ids(node_ids)
    cache = {}
    for path, name in node_tests:
        if path not in cache:
            cache[path] = (REPO / path).read_text(encoding="utf-8")
        assert name in cache[path], f"Node 测试名不在文件中：{path}::{name[:60]}"


def test_layer2_only_has_reason():
    for cid, cap in CAPABILITIES.items():
        for lid, reason in cap.layer2_only:
            assert reason and len(reason) > 4, f"{cid}/{lid} layer2Only 缺理由"


# ---------------------------------------------------------------------------
# 20261216 复审 F03/F04：正式校验必须以独立冻结需求集为标准，账本必须逐分支
# 关联实际结果；以下反例针对正式入口（validate/annotate/gate），先红后绿。
# ---------------------------------------------------------------------------

def test_missing_required_branch_rejected():
    """反例：删掉 C25 的 set-width 分支后，正式校验必须拒绝（不能只靠映射自查）。"""
    from lib.l1_ledger import validate_l1_strict
    saved = CAPABILITIES["CAP.C25"].branches
    try:
        remaining = [b for b in saved if b.branch_id != "set-width"]
        assert len(remaining) < len(saved), "反例构造失败"
        CAPABILITIES["CAP.C25"].branches = remaining
        problems, _ = validate_l1_strict()
        assert problems, "缺必需分支必须被正式校验拒绝"
        assert any("CAP.C25/set-width" in p for p in problems), \
            f"拒绝信息必须点名缺失分支：{problems[:5]}"
    finally:
        CAPABILITIES["CAP.C25"].branches = saved


def test_wrong_node_substitution_rejected():
    """反例：把 C25 节点换成真实存在但无关的节点（仪表盘渲染串折线测试同类）必须被拒。"""
    from lib.l1_ledger import validate_l1_strict
    branch = CAPABILITIES["CAP.C25"].branches[0]
    assert branch.branch_id == "set-width"
    saved_node = branch.node
    try:
        branch.node = "tests/test_l1_content_operations.py::test_metric_operations_matrix"
        problems, _ = validate_l1_strict()
        assert problems, "节点替换成无关真实节点必须被拒"
        assert any("CAP.C25/set-width" in p for p in problems), \
            f"拒绝信息必须点名被替换分支：{problems[:5]}"
    finally:
        branch.node = saved_node


def test_ledger_missing_result_not_pass():
    """反例：零证据时账本不得判任何能力完整，gate 必须非通过。"""
    from lib.l1_ledger import annotate, gate_problems
    ledger = annotate(CAPABILITIES, {"pytest": {}, "node": {}})
    assert ledger["summary"]["full"] == 0, "零证据不得判完整"
    assert ledger["branchMissing"] == ledger["branchTotal"] > 0
    problems = gate_problems(ledger)
    assert problems, "零证据 gate 必须非通过"


def test_ledger_skip_not_pass():
    """反例：pytest skip / Node skip 不得计入 PASS，gate 必须非通过。"""
    from lib.l1_ledger import annotate, gate_problems, fake_results
    results = fake_results(CAPABILITIES, status="skipped")
    ledger = annotate(CAPABILITIES, results)
    assert ledger["branchSkip"] == ledger["branchTotal"], "SKIP 必须逐分支记账"
    assert ledger["branchPass"] == 0, "SKIP 不得计 PASS"
    assert gate_problems(ledger), "全 SKIP gate 必须非通过"


def test_ledger_single_fail_marks_partial_and_gate_blocks():
    """反例：单分支 FAIL → 该能力=部分，gate 非通过；其余能力不受影响。"""
    from lib.l1_ledger import annotate, gate_problems, fake_results
    results = fake_results(CAPABILITIES, status="passed")
    # 把 C25 set-width 的结果改成 failed
    node = CAPABILITIES["CAP.C25"].branches[0].node
    if node.startswith("frontend/"):
        results["node"][node] = {"status": "failed", "matchedName": node.partition("::")[2]}
    else:
        results["pytest"][node] = {"status": "failed", "conflict": False, "sources": ["fake.xml"]}
    ledger = annotate(CAPABILITIES, results)
    assert ledger["ledger"]["CAP.C25"]["status"] == "部分", "FAIL 能力=部分"
    assert ledger["branchFail"] >= 1
    problems = gate_problems(ledger)
    assert any("CAP.C25" in p for p in problems), "gate 必须点名 FAIL 能力"


def test_ledger_partial_evidence_file_rejected(tmp_path):
    """反例：证据目录只含一个节点的旧 XML（错批次/旧证据）→ 大量分支 MISSING → gate 非通过。"""
    from lib.l1_ledger import collect_results, annotate, gate_problems
    batch = tmp_path / "level01_fake"
    audit = batch / "audit"
    audit.mkdir(parents=True)
    (batch / "批次.json").write_text('{"batch":"level01_fake","layer":1}', encoding="utf-8")
    junit = audit / "backend.xml"
    junit.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="tests.test_l1_chart_operations" name="test_chart_atomic"'
        ' file="tests/test_l1_chart_operations.py"><properties/></testcase>'
        '</testsuite></testsuites>', encoding="utf-8")
    results = collect_results(batch)
    ledger = annotate(CAPABILITIES, results)
    assert ledger["branchMissing"] > ledger["branchTotal"] * 0.9, "单节点旧证据必须造成大量 MISSING"
    assert gate_problems(ledger), "错批次/旧证据 gate 必须非通过"


def test_ledger_node_identity_mismatch_rejected():
    """反例：Node 结果存在但 matchedName 与要求的测试名不符 → 不得计 PASS。"""
    from lib.l1_ledger import annotate, gate_problems
    node_tests = []
    for cap in CAPABILITIES.values():
        node_tests.extend([b.node for b in cap.branches if b.node.startswith("frontend/")])
    assert node_tests, "前提：存在 Node 分支"
    results = {"pytest": {}, "node": {}}
    for nid in node_tests:
        file, _, name = nid.partition("::")
        results["node"][nid] = {"status": "passed", "matchedName": "别的测试名: 不是要求的"}
    ledger = annotate(CAPABILITIES, results)
    mism = [b for cid in ("CAP.B10",) for b in ledger["ledger"][cid]["branches"] if b["result"] != "PASS"]
    assert mism, "matchedName 与要求不符不得计 PASS"
    assert gate_problems(ledger), "身份不符 gate 必须非通过"


def test_ledger_all_pass_contrast():
    """对照：全部分支真实 PASS（受阻项的可测分支也 PASS）→ gate 通过。"""
    from lib.l1_ledger import annotate, gate_problems, fake_results
    results = fake_results(CAPABILITIES, status="passed")
    ledger = annotate(CAPABILITIES, results)
    assert ledger["branchFail"] == 0 and ledger["branchMissing"] == 0
    assert gate_problems(ledger) == [], f"全 PASS 对照必须过 gate：{gate_problems(ledger)[:5]}"


# ---------------------------------------------------------------------------
# 20261216 再验收 F08/F09/F11：正式入口必须先过冻结校验；参数化实例必须冻结逐
# 实例核对；重复证据不得洗掉失败；Node 身份必填；批次身份可离线校验。
# 以下反例先在旧实现上跑红，修复后转绿。
# ---------------------------------------------------------------------------

def test_entry_preflight_rejects_deleted_branch():
    """F08：正式入口使用的冻结校验 preflight 必须检出已删分支。"""
    from lib.l1_ledger import preflight_required_check
    saved = CAPABILITIES["CAP.C25"].branches
    try:
        CAPABILITIES["CAP.C25"].branches = [b for b in saved if b.branch_id != "render-width"]
        problems = preflight_required_check()
        assert any("CAP.C25/render-width" in p for p in problems), \
            f"正式入口 preflight 必须拒绝缺分支：{problems[:5]}"
    finally:
        CAPABILITIES["CAP.C25"].branches = saved


def test_run_layer1_case_refuses_before_subprocess(monkeypatch):
    """F08：缺分支时单能力入口必须在启动任何测试子进程之前非零拒绝。"""
    import types
    import run as run_mod

    def _no_subprocess(*_a, **_k):
        raise AssertionError("校验拒绝后不应启动测试子进程")
    monkeypatch.setattr("lib.l1_adapter.run_pytest_subset", _no_subprocess)
    monkeypatch.setattr("lib.l1_adapter.run_node_subset", _no_subprocess)
    monkeypatch.setenv("REPORT_EVAL_OUTPUT_ROOT", "/tmp")
    saved = CAPABILITIES["CAP.C25"].branches
    try:
        CAPABILITIES["CAP.C25"].branches = [b for b in saved if b.branch_id != "render-width"]
        rc = run_mod.run_layer1_case(types.SimpleNamespace(case="CAP.C25"))
        assert rc != 0, "缺分支时正式单能力入口必须非零"
    finally:
        CAPABILITIES["CAP.C25"].branches = saved


def test_ledger_entry_rejects_mapping_drift():
    """F08/F11：映射漂移时，即使证据齐全，离线账本入口也必须拒绝（不套当前映射算旧账）。"""
    import types
    import run as run_mod
    real_batch = REPO / "智能体设计" / "详细设计" / "09测评章节" / "验收结果" / "l1补齐20261216" / "复审补修20261216" / "level01_20261216_144443"
    if not real_batch.is_dir():
        import tempfile
        import shutil
        import os
        src = Path("/tmp/report-l1-review.5ADt3m/level01_20261216_144443")
        if not src.is_dir():
            import pytest
            pytest.skip("无可用真实批次目录")
        real_batch = Path(tempfile.mkdtemp(prefix="l1-drift-")) / "level01_20261216_144443"
        shutil.copytree(src, real_batch)
    saved = CAPABILITIES["CAP.C25"].branches
    try:
        CAPABILITIES["CAP.C25"].branches = [b for b in saved if b.branch_id != "render-width"]
        rc = run_mod.cmd_ledger(types.SimpleNamespace(run=str(real_batch)))
        assert rc != 0, "映射漂移时 ledger 入口必须拒绝（证据齐全也不得套用漂移映射）"
    finally:
        CAPABILITIES["CAP.C25"].branches = saved


def test_subprocess_exit_code_gates_single_cap(monkeypatch):
    """F08：pytest 进程非 0 退出时，即使映射节点全 PASS，单能力入口也必须非 0（进程替身）。"""
    import types
    import run as run_mod

    def _fake_pytest_subset(audit, node_ids, junit_name="l1-cap"):
        return {"command": "fake", "cwd": "fake", "exitCode": 1, "durationMs": 1,
                "passed": [{"nodeid": n, "status": "passed"} for n in node_ids],
                "failedList": [], "passedCount": len(node_ids), "stdoutTail": "fake"}
    monkeypatch.setattr("lib.l1_adapter.run_pytest_subset", _fake_pytest_subset)
    monkeypatch.setenv("REPORT_EVAL_OUTPUT_ROOT", "/tmp")
    rc = run_mod.run_layer1_case(types.SimpleNamespace(case="CAP.C25"))
    assert rc != 0, "子进程非0退出不得因节点全PASS而放行"


def test_g04_missing_directed_instance_blocks():
    """F09：306 有向矩阵删一格必须记 MISSING 并阻断 G04。"""
    from lib.l1_ledger import annotate, gate_problems, fake_results
    from lib.l1_required import load_required
    req = load_required()
    inst_key = next(k for k in req.get("instances", {})
                    if k.startswith("CAP.G04/") and len(req["instances"][k]) > 100)
    results = fake_results(CAPABILITIES, status="passed")
    node = CAPABILITIES["CAP.G04"].branches[0].node  # directed-306（父函数）
    file_part, _, func = node.partition("::")
    victim = sorted(req["instances"][inst_key])[0]
    results["pytest"].pop(f"{file_part}::{func}[{victim}]", None)
    ledger = annotate(CAPABILITIES, results)
    g04 = ledger["ledger"]["CAP.G04"]
    assert g04["status"] != "完整", f"漏实例仍判完整：{g04['status']}"
    row = next(r for r in g04["branches"] if r["branchId"] == inst_key.partition("/")[2].split("/", 1)[-1]
               or inst_key in f"CAP.G04/{r['branchId']}")
    assert row["result"] == "MISSING", f"漏实例分支必须 MISSING：{row}"
    assert any("CAP.G04" in p for p in gate_problems(ledger)), "gate 必须阻断"


def test_g04_missing_same_instance_blocks():
    """F09：18 同型矩阵删一格同样阻断。"""
    from lib.l1_ledger import annotate, gate_problems, fake_results
    from lib.l1_required import load_required
    req = load_required()
    inst_key = next(k for k in req.get("instances", {})
                    if k.startswith("CAP.G04/") and 1 < len(req["instances"][k]) <= 30)
    results = fake_results(CAPABILITIES, status="passed")
    victim = sorted(req["instances"][inst_key])[0]
    for key in list(results["pytest"]):
        if key.endswith(f"[{victim}]"):
            results["pytest"].pop(key)
    ledger = annotate(CAPABILITIES, results)
    assert ledger["ledger"]["CAP.G04"]["status"] != "完整"
    assert any("CAP.G04" in p for p in gate_problems(ledger))


def test_duplicate_nodeid_conflict_not_overwritten(tmp_path):
    """F11：同一 nodeid 的失败与通过重复记录，任何顺序都不得洗掉失败。"""
    import xml.etree.ElementTree as ET
    from lib.l1_ledger import collect_results, annotate, gate_problems, fake_results
    node = CAPABILITIES["CAP.C25"].branches[0].node
    file_part, _, name = node.partition("::")
    cls = file_part[:-3].replace("/", ".")
    for order in ("fail-first", "pass-first"):
        batch = tmp_path / f"dup-{order}"
        audit = batch / "audit"
        audit.mkdir(parents=True)
        (batch / "批次.json").write_text('{"batch":"x","layer":1}', encoding="utf-8")
        def tc(status):
            s = ET.Element("testsuite", {"tests": "1"})
            t = ET.SubElement(s, "testcase", {"classname": cls, "name": name})
            if status != "passed":
                ET.SubElement(t, "failure", {"message": status})
            return s
        root = ET.Element("testsuites")
        root.append(tc("failed" if order == "fail-first" else "passed"))
        ET.ElementTree(root).write(audit / "backend.xml", encoding="utf-8")
        root2 = ET.Element("testsuites")
        root2.append(tc("passed" if order == "fail-first" else "failed"))
        ET.ElementTree(root2).write(audit / "critical.xml", encoding="utf-8")
        results = collect_results(batch)
        ledger = annotate({cid: CAPABILITIES[cid] for cid in ("CAP.C25",)}, results)
        row = ledger["ledger"]["CAP.C25"]["branches"][0]
        assert row["result"] == "FAIL", f"{order}：重复证据冲突不得洗掉失败（{row}）"
        assert gate_problems(ledger), f"{order}：gate 必须非通过"


def test_node_identity_mandatory():
    """F11：Node 缺 matchedName/空 matchedName 一律不判 PASS。"""
    from lib.l1_ledger import annotate, gate_problems
    node_tests = [b.node for b in CAPABILITIES["CAP.B10"].branches if b.node.startswith("frontend/")]
    assert node_tests, "前提：B10 有 Node 分支"
    for matched in (None, ""):
        results = {"pytest": {}, "node": {}}
        for nid in node_tests:
            file, _, name = nid.partition("::")
            results["node"][nid] = {"status": "passed", "matchedName": matched}
        ledger = annotate({"CAP.B10": CAPABILITIES["CAP.B10"]}, results)
        row = ledger["ledger"]["CAP.B10"]["branches"][0]
        assert row["result"] != "PASS", f"matchedName={matched!r} 不得判 PASS"
        assert gate_problems(ledger), "缺身份 gate 必须非通过"


def test_batch_identity_rejected_for_misplaced_evidence(tmp_path):
    """F11：runId/冻结版本/选集身份不符的证据目录必须被离线重建拒绝。"""
    import json as _json
    import run as run_mod
    from lib.l1_required import frozen_hash, selection_hash
    batch = tmp_path / "level01_new"
    audit = batch / "audit"
    audit.mkdir(parents=True)
    # 目录名 new，身份字段却写着 old（完整旧证据被拷进新目录的形态）
    (batch / "批次.json").write_text(_json.dumps({
        "batch": "level01_old", "layer": 1,
        "frozenHash": frozen_hash(), "selectionHash": selection_hash()}), encoding="utf-8")
    rc = run_mod.cmd_ledger(types_namespace(run= str(batch)))
    assert rc != 0, "runId/身份不符必须拒绝"
    # 身份字段里的冻结哈希过期也拒绝
    (batch / "批次.json").write_text(_json.dumps({
        "batch": "level01_new", "layer": 1,
        "frozenHash": "stale-hash", "selectionHash": selection_hash()}), encoding="utf-8")
    rc = run_mod.cmd_ledger(types_namespace(run=str(batch)))
    assert rc != 0, "冻结版本不符必须拒绝"


def types_namespace(**kw):
    import types
    return types.SimpleNamespace(**kw)


def test_ledger_rebuild_passes_for_current_batch(tmp_path):
    """对照：同批次（新格式：runId/capIds/双哈希/计数/证据清单）、全分支证据 → 离线重建通过。"""
    import hashlib
    import json as _json
    import run as run_mod
    from lib.l1_ledger import fake_results
    from lib.l1_required import frozen_hash, selection_hash
    batch = tmp_path / "level01_now"
    audit = batch / "audit"
    audit.mkdir(parents=True)
    (batch / "批次.json").write_text(_json.dumps({
        "batch": "level01_now", "layer": 1, "runId": "level01_now",
        "capIds": sorted(CAPABILITIES),
        "frozenHash": frozen_hash(), "selectionHash": selection_hash(),
        "selectionCount": sum(len(c.branches) for c in CAPABILITIES.values())}), encoding="utf-8")
    results = fake_results(CAPABILITIES, status="passed")
    import xml.etree.ElementTree as ET
    suites = ET.Element("testsuites")
    for nodeid, v in results["pytest"].items():
        file_part, _, name = nodeid.partition("::")
        ts = ET.SubElement(suites, "testsuite", {"tests": "1"})
        tc_el = ET.SubElement(ts, "testcase", {"classname": file_part[:-3].replace("/", "."), "name": name})
        if v["status"] != "passed":
            ET.SubElement(tc_el, "failure", {"message": v["status"]})
    ET.ElementTree(suites).write(audit / "backend.xml", encoding="utf-8")
    (batch / "node-results.json").write_text(_json.dumps({"results": [
        {"file": k.partition("::")[0], "name": k.partition("::")[2],
         "status": v["status"], "matchedName": v["matchedName"]}
        for k, v in results["node"].items()]}), encoding="utf-8")
    (batch / "证据清单.json").write_text(_json.dumps({
        "runId": "level01_now",
        "files": [{"path": "audit/backend.xml",
                   "sha256": hashlib.sha256((batch / "audit" / "backend.xml").read_bytes()).hexdigest()},
                  {"path": "node-results.json",
                   "sha256": hashlib.sha256((batch / "node-results.json").read_bytes()).hexdigest()}]}),
        encoding="utf-8")
    rc = run_mod.cmd_ledger(types_namespace(run=str(batch)))
    assert rc == 0, "同批次当前身份+全证据重建必须通过"


# ---------------------------------------------------------------------------
# 20261216 F08–F11 复核轮：三处门禁旁路 + K14 归属（先红后绿）
# ---------------------------------------------------------------------------

def test_g04_bare_parent_pass_cannot_bypass_instances():
    """F09 剩余：仅一条裸父函数 PASS、306 实例全缺失 → 必须 MISSING（父汇总不得替代实例）。"""
    from lib.l1_ledger import annotate, gate_problems
    from lib.l1_required import load_required
    req = load_required()
    inst_key = next(k for k in req.get("instances", {})
                    if k.startswith("CAP.G04/") and len(req["instances"][k]) > 100)
    branch = next(b for b in CAPABILITIES["CAP.G04"].branches
                  if f"CAP.G04/{b.branch_id}" == inst_key)
    results = {"pytest": {branch.node: {"status": "passed", "conflict": False,
                                        "sources": ["fake.xml"]}},
               "node": {}, "evidence": {}}
    ledger = annotate({"CAP.G04": CAPABILITIES["CAP.G04"]}, results)
    row = next(r for r in ledger["ledger"]["CAP.G04"]["branches"]
               if r["branchId"] == branch.branch_id)
    assert row["result"] == "MISSING", f"裸父函数 PASS 不得替代冻结实例：{row}"
    assert gate_problems(ledger), "gate 必须阻断"


def test_node_duplicate_fail_pass_conflict_both_orders(tmp_path):
    """F11 剩余：Node 同 file/name 先 FAIL 后 PASS（及反向）都不得判 PASS。"""
    import json as _json
    from lib.l1_ledger import collect_results, annotate, gate_problems
    node_tests = [b.node for b in CAPABILITIES["CAP.B10"].branches if b.node.startswith("frontend/")]
    assert node_tests, "前提：B10 有 Node 分支"
    nid = node_tests[0]
    file, _, name = nid.partition("::")
    for order in ("fail-first", "pass-first"):
        batch = tmp_path / f"nodedup-{order}"
        batch.mkdir(parents=True)
        (batch / "批次.json").write_text(_json.dumps({"batch": batch.name, "layer": 1}), encoding="utf-8")
        rows = ([{"file": file, "name": name, "status": "failed", "matchedName": name},
                 {"file": file, "name": name, "status": "passed", "matchedName": name}]
                if order == "fail-first" else
                [{"file": file, "name": name, "status": "passed", "matchedName": name},
                 {"file": file, "name": name, "status": "failed", "matchedName": name}])
        (batch / "node-results.json").write_text(_json.dumps({"results": rows}), encoding="utf-8")
        results = collect_results(batch)
        entry = results["node"][nid]
        assert entry.get("conflict"), f"{order}：Node 重复结果须记冲突（{entry}）"
        ledger = annotate({"CAP.B10": CAPABILITIES["CAP.B10"]}, results)
        row = ledger["ledger"]["CAP.B10"]["branches"][0]
        assert row["result"] == "FAIL", f"{order}：Node 冲突不得判 PASS（{row}）"
        assert gate_problems(ledger), f"{order}：gate 必须阻断"


def test_batch_identity_checks_runid_and_count():
    """F11 剩余：runId 错误/selectionCount 非法必须拒绝（此前只核对两种 hash）。"""
    import json as _json
    import tempfile
    from lib.l1_ledger import verify_batch_identity
    from lib.l1_required import frozen_hash, selection_hash
    for meta_patch in (
        {"runId": "OTHER-RUN", "selectionCount": 416},
        {"runId": "", "selectionCount": 416},
        {"runId": "level01_x", "selectionCount": -1},
        {"runId": "level01_x", "selectionCount": 999999},
        {"runId": "level01_x"},                 # 缺 selectionCount
    ):
        tmp = Path(tempfile.mkdtemp(prefix="l1-idn-"))
        batch = tmp / "level01_x"
        (batch / "audit").mkdir(parents=True)
        meta = {"batch": "level01_x", "layer": 1,
                "frozenHash": frozen_hash(), "selectionHash": selection_hash()}
        meta.update(meta_patch)
        (batch / "批次.json").write_text(_json.dumps(meta), encoding="utf-8")
        problems = verify_batch_identity(batch)
        assert problems, f"meta_patch={meta_patch} 必须被拒绝"


def test_batch_identity_requires_evidence_run_sidecar(tmp_path):
    """F11 剩余：证据端须带 run 身份；证据清单缺失/runId 不符/文件哈希不符均拒绝。"""
    import hashlib
    import json as _json
    import tempfile
    from lib.l1_ledger import verify_batch_identity
    from lib.l1_required import frozen_hash, selection_hash
    from lib.l1_capabilities import CAPABILITIES
    batch = tmp_path / "level01_side"
    audit = batch / "audit"
    audit.mkdir(parents=True)
    (audit / "backend.xml").write_text("<testsuites/>", encoding="utf-8")
    subset = {"CAP.B10": CAPABILITIES["CAP.B10"]}
    meta = {"batch": "level01_side", "layer": 1, "runId": "level01_side",
            "frozenHash": frozen_hash(),
            "selectionHash": selection_hash(),
            "selectionCount": 416, "capIds": None}
    # 无证据清单 → 拒绝
    (batch / "批次.json").write_text(_json.dumps(meta), encoding="utf-8")
    assert verify_batch_identity(batch), "缺证据清单必须拒绝"
    # 清单 runId 与批次不符 → 拒绝
    manifest = {"runId": "level01_other", "files": [
        {"path": "audit/backend.xml", "sha256": hashlib.sha256(b"<testsuites/>").hexdigest()}]}
    (batch / "证据清单.json").write_text(_json.dumps(manifest), encoding="utf-8")
    assert verify_batch_identity(batch), "证据清单 runId 不符必须拒绝"
    # 文件哈希不符 → 拒绝
    manifest["runId"] = "level01_side"
    manifest["files"][0]["sha256"] = "0" * 64
    (batch / "证据清单.json").write_text(_json.dumps(manifest), encoding="utf-8")
    assert verify_batch_identity(batch), "证据文件哈希不符必须拒绝"
    # 全部正确（含合法范围与范围选集）→ 通过
    meta["capIds"] = ["CAP.B10"]
    meta["selectionHash"] = selection_hash(subset)
    meta["selectionCount"] = sum(len(c.branches) for c in subset.values())
    (batch / "批次.json").write_text(_json.dumps(meta), encoding="utf-8")
    manifest["files"][0]["sha256"] = hashlib.sha256(b"<testsuites/>").hexdigest()
    (batch / "证据清单.json").write_text(_json.dumps(manifest), encoding="utf-8")
    assert verify_batch_identity(batch) == [], f"正确批次必须通过：{verify_batch_identity(batch)}"


def test_single_cap_scoped_batch_rebuild(tmp_path):
    """F11 剩余：单能力批次按 capIds 范围离线重建；缺一条所选证据即拒绝；全量格式不可套。"""
    import hashlib
    import json as _json
    import run as run_mod
    from lib.l1_ledger import fake_results
    from lib.l1_required import frozen_hash, selection_hash
    from lib.l1_capabilities import CAPABILITIES

    def make_batch(name, cap_ids, evidence_status="passed"):
        import xml.etree.ElementTree as ET
        b = tmp_path / name
        (b / "audit").mkdir(parents=True)
        subset = {cid: CAPABILITIES[cid] for cid in cap_ids}
        results = fake_results(subset, status=evidence_status)
        suites = ET.Element("testsuites")
        for nodeid, v in results["pytest"].items():
            fp, _, nm = nodeid.partition("::")
            ts = ET.SubElement(suites, "testsuite", {"tests": "1"})
            tc_el = ET.SubElement(ts, "testcase", {"classname": fp[:-3].replace("/", "."), "name": nm})
            if v["status"] != "passed":
                ET.SubElement(tc_el, "failure", {"message": v["status"]})
        ET.ElementTree(suites).write(b / "audit" / "backend.xml", encoding="utf-8")
        (b / "node-results.json").write_text(_json.dumps({"results": [
            {"file": k.partition("::")[0], "name": k.partition("::")[2],
             "status": v["status"], "matchedName": v["matchedName"]}
            for k, v in results["node"].items()]}), encoding="utf-8")
        count = sum(len(CAPABILITIES[cid].branches) for cid in cap_ids)
        meta = {"batch": name, "layer": 1, "mode": "fake", "runId": name,
                "frozenHash": frozen_hash(), "selectionHash": selection_hash(subset),
                "selectionCount": count, "capIds": cap_ids}
        (b / "批次.json").write_text(_json.dumps(meta), encoding="utf-8")
        files = ["audit/backend.xml", "node-results.json"]
        (b / "证据清单.json").write_text(_json.dumps({
            "runId": name,
            "files": [{"path": f, "sha256": hashlib.sha256((b / f).read_bytes()).hexdigest()}
                      for f in files]}), encoding="utf-8")
        return b

    # 正例：D02 范围完整证据 → 重建通过且只检查 D02 范围
    good = make_batch("level01_scoped_d02", ["CAP.D02"])
    rc = run_mod.cmd_ledger(types_namespace(run=str(good)))
    assert rc == 0, f"单能力范围重建必须通过：见输出"
    # 反例：同一批次删掉一条所选证据 → 拒绝
    missing_one = make_batch("level01_scoped_d03", ["CAP.D03"], evidence_status="passed")
    node_keys = list(fake_results({cid: CAPABILITIES[cid] for cid in ["CAP.D03"]})["node"])
    victim = node_keys[0]
    rows = _json.loads((missing_one / "node-results.json").read_text(encoding="utf-8"))
    rows["results"] = [r for r in rows["results"] if not (r["file"] == victim.partition("::")[0]
                                                          and r["name"].startswith(victim.partition("::")[2]))]
    assert len(rows["results"]) < len(node_keys), "反例构造失败"
    (missing_one / "node-results.json").write_text(_json.dumps(rows), encoding="utf-8")
    manifest = _json.loads((missing_one / "证据清单.json").read_text(encoding="utf-8"))
    manifest["files"] = [f for f in manifest["files"] if f["path"] != "node-results.json"]
    (missing_one / "证据清单.json").write_text(_json.dumps(manifest), encoding="utf-8")
    rc = run_mod.cmd_ledger(types_namespace(run=str(missing_one)))
    assert rc != 0, "单能力范围缺一条所选证据必须拒绝"
    # 反例：单能力批次却写全量 selectionHash/count（范围伪造）→ 拒绝
    forged = make_batch("level01_forged_scope", ["CAP.D02"])
    meta = _json.loads((forged / "批次.json").read_text(encoding="utf-8"))
    meta["selectionHash"] = selection_hash()
    meta["selectionCount"] = 416
    (forged / "批次.json").write_text(_json.dumps(meta), encoding="utf-8")
    rc = run_mod.cmd_ledger(types_namespace(run=str(forged)))
    assert rc != 0, "单能力批次套全量选集必须拒绝"


def _manifest_test_batch(tmp_path):
    """单能力XML使用正式执行器的命名，避免只测backend.xml而漏掉实际路径。"""
    import json
    from lib.l1_required import frozen_hash, selection_hash
    batch = tmp_path / 'level01_manifest-CAP.C25'
    (batch / 'audit').mkdir(parents=True)
    subset = {'CAP.C25': CAPABILITIES['CAP.C25']}
    (batch / '批次.json').write_text(json.dumps({
        'batch': batch.name, 'runId': batch.name, 'capIds': ['CAP.C25'],
        'frozenHash': frozen_hash(), 'selectionHash': selection_hash(subset),
        'selectionCount': len(subset['CAP.C25'].branches),
    }), encoding='utf-8')
    (batch / 'audit' / 'cap-CAP.C25.xml').write_text('<testsuites/>', encoding='utf-8')
    (batch / '能力执行.json').write_text('{}', encoding='utf-8')
    return batch


@pytest.mark.parametrize('kind', ['empty_object', 'missing_files', 'empty_files'])
def test_manifest_empty_rejected(tmp_path, kind):
    import json
    from lib.l1_ledger import verify_batch_identity
    batch = _manifest_test_batch(tmp_path)
    manifest = {} if kind == 'empty_object' else {'runId': batch.name}
    if kind == 'empty_files':
        manifest['files'] = []
    (batch / '证据清单.json').write_text(json.dumps(manifest), encoding='utf-8')
    assert verify_batch_identity(batch), '空清单不能使身份/文件哈希校验被跳过'


def test_manifest_writer_covers_single_cap_xml_and_tamper(tmp_path):
    import json
    import run as entry
    from lib.l1_ledger import verify_batch_identity
    batch = _manifest_test_batch(tmp_path)
    entry._write_evidence_manifest(batch)
    manifest = json.loads((batch / '证据清单.json').read_text(encoding='utf-8'))
    assert 'audit/cap-CAP.C25.xml' in {f['path'] for f in manifest['files']}
    assert verify_batch_identity(batch) == [], '正确生成的清单可通过校验'
    (batch / 'audit' / 'cap-CAP.C25.xml').write_text('<testsuites><changed/></testsuites>', encoding='utf-8')
    assert any('哈希不符' in p for p in verify_batch_identity(batch)), '实际消费XML的变化必须被拒绝'


def test_manifest_unlisted_consumed_xml_rejected(tmp_path):
    import run as entry
    from lib.l1_ledger import verify_batch_identity
    batch = _manifest_test_batch(tmp_path)
    entry._write_evidence_manifest(batch)
    # collect_results会读取新XML，因此它也必须在清单内，不能绕过哈希核验。
    (batch / 'audit' / 'extra.xml').write_text('<testsuites/>', encoding='utf-8')
    assert verify_batch_identity(batch), '不能读取未列入清单的逐节点证据'


# ---------------------------------------------------------------------------
# 20261220 D1.6 反例：错误放行路径封堵（先证旧逻辑放行，再证修后拒绝）
# ---------------------------------------------------------------------------

def test_replaced_requirement_text_rejected():
    """反例：分支节点不变但断言说明被悄悄替换成空泛措辞（节点仍真实存在、
    非空）——旧逻辑只查非空会放行，正式校验必须拒绝并点名需求说明不符。"""
    from lib.l1_ledger import validate_l1_strict
    branch = CAPABILITIES["CAP.W18"].branches[0]
    assert branch.branch_id == "save-persist"
    saved_req = branch.requirement
    try:
        branch.requirement = "（占位说明：已通过——原断言说明被替换）"
        problems, _ = validate_l1_strict()
        assert problems, "替换需求说明必须被正式校验拒绝"
        assert any("CAP.W18/save-persist" in p and "断言" in p for p in problems), \
            f"拒绝信息必须点名被替换的需求说明：{problems[:5]}"
    finally:
        branch.requirement = saved_req


def test_unauthorized_blocker_rejected():
    """反例：冻结集未登记受阻的 CAP 擅自新增 blocker（可把可测失败伪装成
    「BLOCKED（部分）」）——旧逻辑只查已有 blocker 变化会放行，必须拒绝。"""
    from lib.l1_ledger import validate_l1_strict
    cap = CAPABILITIES["CAP.C25"]
    saved_blocker = cap.blocker
    assert not saved_blocker, "前置：C25 冻结集无受阻登记"
    try:
        cap.blocker = "擅自登记的产品缺口（未在冻结集）"
        problems, _ = validate_l1_strict()
        assert problems, "擅自新增 blocker 必须被正式校验拒绝"
        assert any("CAP.C25" in p and "受阻" in p for p in problems), \
            f"拒绝信息必须点名擅自受阻项：{problems[:5]}"
    finally:
        cap.blocker = saved_blocker


def test_collect_failure_not_silent_empty(monkeypatch):
    """反例：pytest 收集失败（非0退出）或空收集时，collect_nodeids 不得静默
    返回空列表（否则 K 未映射=0 会错误放行）——必须抛出带退出码的诊断。"""
    import subprocess as _subprocess
    import lib.l1_adapter as adapter

    class _FakeProc:
        def __init__(self, rc, out):
            self.returncode = rc
            self.stdout = out
            self.stderr = "boom"

    def _fail_run(*a, **kw):
        return _FakeProc(2, "")

    monkeypatch.setattr(_subprocess, "run", _fail_run)
    try:
        adapter.collect_nodeids(None)
    except RuntimeError as exc:
        assert "2" in str(exc), f"诊断必须带退出码：{exc}"
    else:
        raise AssertionError("收集失败（非0）被静默吞掉，未抛诊断")

    def _empty_run(*a, **kw):
        return _FakeProc(0, "")

    monkeypatch.setattr(_subprocess, "run", _empty_run)
    try:
        adapter.collect_nodeids(None)
    except RuntimeError as exc:
        assert "0 个" in str(exc) or "空" in str(exc), f"空收集诊断说明：{exc}"
    else:
        raise AssertionError("空收集被静默吞掉，未抛诊断")


def test_new_negative_node_swapped_to_detail_rejected():
    """20261220 第二轮反例：把本轮新增的负例节点（R26 失败归档）错换成正常
    详情节点（sim-publish-detail）——严格校验必须拒绝（节点与冻结集不符），
    不得让"正常路径绿"顶替"负例归档"的证据。"""
    from lib.l1_ledger import validate_l1_strict
    cap = CAPABILITIES["CAP.R26"]
    branch = next(b for b in cap.branches if b.branch_id == "failure-archive")
    saved_node = branch.node
    try:
        branch.node = "tests/test_report_architecture_closure.py::test_simulation_publish_run_detail_snapshot"
        problems, _ = validate_l1_strict()
        assert problems, "负例节点被错换成正常详情节点必须被拒"
        assert any("CAP.R26/failure-archive" in p for p in problems), \
            f"拒绝信息必须点名被替换分支：{problems[:5]}"
    finally:
        branch.node = saved_node
