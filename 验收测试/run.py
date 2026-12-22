#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""两层验收统一入口（04 §2）。在新版后台根运行：

    python3 验收测试/run.py validate --strict
    python3 验收测试/run.py list --layer 2 --mode real --suite all --format json
    python3 验收测试/run.py selfcheck
    python3 验收测试/run.py run --layer 2 --mode fake --suite quick [--case <id>] [--repeat N]
    python3 验收测试/run.py run --layer 1 --mode fake --suite all        # 全量+能力账本门禁
    python3 验收测试/run.py run --layer 1 --mode fake --case CAP.C25     # 单能力逐分支判账
    python3 验收测试/run.py ledger --run <batchDir>                      # 离线重建/校验账本
    python3 验收测试/run.py report --run <batchDir> --check-assets
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from lib import catalog, model, registry, report as report_mod          # noqa: E402
from lib.l1_adapter import run_pytest, run_node_tests, collect_nodeids, k_coverage  # noqa: E402
from lib.runner import BatchRunner, default_output_root, output_root, utc_now  # noqa: E402
from lib import model as _model  # noqa: E402
from lib.validate import validate_strict                                 # noqa: E402
from lib.selfcheck import run as selfcheck_run                           # noqa: E402


def refresh_batch_navigation(batch_dir: Path) -> Path:
    local_root = batch_dir.parent.resolve()
    main_root = default_output_root().resolve()
    local_page = report_mod.render_root(local_root)
    if main_root in local_root.parents:
        return report_mod.render_root(main_root)
    return local_page


def validate_l1_strict() -> tuple[list[str], dict]:
    """第一层独立严格校验（复审 F04）：冻结需求集对比 + 分支字段 + 节点真实存在。"""
    from lib.l1_ledger import validate_l1_strict as _impl
    return _impl()


def cmd_validate(args) -> int:
    if getattr(args, "layer", None) == 1:
        problems, detail = validate_l1_strict()
        print(json.dumps({"layer": 1, "problems": problems,
                          "detail": {k: v for k, v in detail.items() if k != "missingNodes"},
                          "missingNodes": detail["missingNodes"][:10]},
                         ensure_ascii=False, indent=1))
        if problems:
            print(f"validate --strict --layer 1 非零：{len(problems)} 项", file=sys.stderr)
            for p in problems[:10]:
                print(f"  - {p}", file=sys.stderr)
            return 1
        print("validate --strict --layer 1 通过：270 CAP/分支/节点/断言 全部核对一致")
        return 0
    problems, detail = validate_strict()
    root = output_root()
    root.mkdir(parents=True, exist_ok=True)
    model.write_json(root / "覆盖差集.json", detail["coverageDiff"])
    print(json.dumps({
        "strict": True,
        "planTotals": detail["planTotals"],
        "transitions": detail["transitions"],
        "registeredCases": detail["registeredCases"],
        "problems": problems,
        "coverageDiffWritten": str(root / "覆盖差集.json"),
    }, ensure_ascii=False, indent=1))
    if problems:
        print(f"validate --strict 失败：{len(problems)} 项问题", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print("validate --strict 通过：能力目录/计划矩阵/组合/乱序/夹具/选择器/差集 全部核对一致")
    return 0


def cmd_list(args) -> int:
    if args.layer == 1:
        from lib.l1_capabilities import CAPABILITIES
        entries = []
        for cid in sorted(CAPABILITIES):
            cap = CAPABILITIES[cid]
            for b in cap.branches:
                entries.append({"capId": cid, "group": cap.group, "branchId": b.branch_id,
                                "node": b.node, "requirement": b.requirement})
            for lid, reason in cap.layer2_only:
                entries.append({"capId": cid, "group": cap.group, "branchId": lid,
                                "node": None, "requirement": f"[layer2Only] {reason}"})
            if cap.blocker:
                entries.append({"capId": cid, "group": cap.group, "branchId": "[blocker]",
                                "node": None, "requirement": cap.blocker})
        if not entries:
            print("空选择集（非0退出）", file=sys.stderr)
            return 3
        if args.format == "json":
            print(json.dumps({"layer": 1, "selected": len(entries), "entries": entries,
                              "caps": len(CAPABILITIES)}, ensure_ascii=False, indent=1))
        else:
            for e in entries:
                print(f"{e['capId']:9s}/{e['branchId']:28s} → {e['node'] or '[layer2/blocker]'}")
        return 0
    cases = registry.all_registered(layer=args.layer, mode=args.mode)
    if args.suite and args.suite != "all":
        cases = [c for c in cases if c.get("suite") == args.suite]
    if not cases:
        print("空选择集（非0退出）：没有匹配的case", file=sys.stderr)
        return 3
    manifest = catalog.build_manifest()
    if args.format == "json":
        print(json.dumps({
            "layer": args.layer, "mode": args.mode, "suite": args.suite,
            "selected": len(cases),
            "cases": [{"caseId": c["caseId"], "suite": c.get("suite"), "mode": c.get("mode"),
                       "capabilityIds": c.get("capabilityIds"), "fixtureId": c.get("fixtureId")}
                      for c in cases],
            "planTotals": manifest["planTotals"],
        }, ensure_ascii=False, indent=1))
    else:
        for c in cases:
            print(f"{c['caseId']:36s} suite={c.get('suite'):12s} mode={c.get('mode')}")
    return 0


def cmd_selfcheck(args) -> int:
    root = output_root()
    root.mkdir(parents=True, exist_ok=True)
    batch = selfcheck_run(root)
    print(f"selfcheck 通过：合成样本判分/截图校验/零用例拒绝 全部符合预期")
    print(f"自检批（不混入正式结果）：{batch}")
    return 0


def run_layer1_case(args) -> int:
    """CAP 单能力执行（复审 F05/F08）：preflight 冻结校验 → 唯一audit → 分执行 →
    逐分支身份关联 + 子进程退出码独立门禁 → gate 定退出码。"""
    from lib.l1_adapter import (resolve_l1_node_ids, split_node_ids,
                                run_pytest_subset, run_node_subset, verify_l1_nodes_exist)
    from lib.l1_capabilities import CAPABILITIES
    from lib.l1_ledger import annotate, gate_problems, preflight_required_check
    # F08：冻结需求集校验必须在启动任何测试子进程之前
    preflight = preflight_required_check()
    if preflight:
        print(f"冻结需求集校验拒绝执行（{len(preflight)} 项，未启动任何子进程）：", file=sys.stderr)
        for p in preflight[:10]:
            print(f"  - {p}", file=sys.stderr)
        return 4
    cap_id = args.case
    try:
        node_ids = resolve_l1_node_ids(cap_id)
    except KeyError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    missing = verify_l1_nodes_exist(node_ids)
    if missing:
        print(f"映射到不存在节点（非0）：{missing[:5]}", file=sys.stderr)
        return 3
    pytest_ids, node_tests = split_node_ids(node_ids)
    # F05/F11：唯一 audit 目录（mkdtemp，重复调用不共用）
    out_dir = Path(os.environ.get("REPORT_EVAL_OUTPUT_ROOT", "/tmp"))
    out_dir.mkdir(parents=True, exist_ok=True)
    import tempfile as _tempfile
    audit = Path(_tempfile.mkdtemp(prefix=f"l1-audit-{cap_id.replace('.', '_')}-", dir=str(out_dir)))
    (audit / "no.env").write_text("# L1 isolated\n", encoding="utf-8")
    cap = CAPABILITIES[cap_id]
    print(f"实际选集：{cap_id}（{cap.group}组）分支 {len(node_ids)} 个")
    for b in cap.branches:
        print(f"  - {b.branch_id} → {b.node}")
    pytest_results: dict[str, dict] = {}
    node_results: dict[str, dict] = {}
    node_rows: list[dict] = []
    run_meta = {}
    exec_problems: list[str] = []
    if pytest_ids:
        r = run_pytest_subset(audit, pytest_ids, junit_name=f"cap-{cap_id}")
        run_meta["pytest"] = {k: v for k, v in r.items() if k not in ("stdoutTail", "passed", "failedList")}
        run_meta["pytest"]["skipped"] = sum(1 for i in r["passed"] + r["failedList"] if i["status"] == "skipped")
        if r["exitCode"] != 0:
            exec_problems.append(f"pytest 子进程非0退出 exit={r['exitCode']}")
        for item in r["passed"] + r["failedList"]:
            pytest_results[item["nodeid"]] = {"status": item["status"], "conflict": False,
                                              "sources": ["cap-run"]}
    if node_tests:
        rn = run_node_subset(node_tests, audit)
        run_meta["node"] = {k: v for k, v in rn.items() if k != "results"}
        if rn["failed"]:
            exec_problems.append(f"Node 子进程存在失败/零匹配 {rn['failed']} 项")
        for item in rn["results"]:
            node_results[f"{item['file']}::{item['name']}"] = {
                "status": item["status"], "matchedName": item["matchedName"]}
            node_rows.append({"file": item["file"], "name": item["name"],
                              "status": item["status"], "matchedName": item["matchedName"]})
    results = {"pytest": pytest_results, "node": node_results,
               "evidence": {"auditDir": str(audit)}}
    model.write_json(audit / "node-results.json", {"results": node_rows})
    ledger = annotate({cap_id: cap}, results)
    cap_ledger = ledger["ledger"][cap_id]
    problems = [p for p in gate_problems(ledger) if p.startswith(cap_id)] + exec_problems
    executed = ledger["branchTotal"] - ledger["branchMissing"]
    batch = out_dir / f"level01_{time.strftime('%Y%m%d_%H%M%S')}-{cap_id}"
    batch.mkdir(parents=True, exist_ok=True)
    import shutil as _shutil
    _shutil.copytree(audit, batch / "audit", dirs_exist_ok=True)
    model.write_json(batch / "能力执行.json", {
        "capId": cap_id, "group": cap.group, "branches": cap_ledger["branches"],
        "runs": run_meta, "evidence": {"auditDir": str(audit)}})
    # F11 复核：批次身份（范围=单能力）+ 证据清单（run 身份落到证据端）
    from lib.l1_required import frozen_hash, selection_hash
    model.write_json(batch / "批次.json", {
        "batch": batch.name, "layer": 1, "mode": "fake", "capId": cap_id,
        "capIds": [cap_id], "runId": batch.name,
        "frozenHash": frozen_hash(), "selectionHash": selection_hash({cap_id: cap}),
        "selectionCount": len(cap.branches),
        "startedAt": utc_now(), "status": "completed", "summary": {
            "selected": ledger["branchTotal"], "executed": executed,
            "passed": ledger["branchPass"], "businessFailed": ledger["branchFail"],
            "skipped": ledger["branchSkip"], "missingResults": ledger["branchMissing"],
            "unverified": ledger["branchSkip"] + ledger["branchMissing"], "notReached": 0,
            "capStatus": cap_ledger["status"], "executionFailures": len(exec_problems)},
        "note": f"CAP 单能力执行：{ledger['branchPass']}/{ledger['branchTotal']} 分支通过"
                + ("；全部必需分支须 PASS 且子进程正常退出才计完成" if problems else "")})
    _write_evidence_manifest(batch)
    report_mod.render_all(batch)
    navigation = refresh_batch_navigation(batch)
    print(f"批次目录：{batch}")
    print(f"批次导航：{navigation}")
    print(f"分支账：{ledger['branchPass']}/{ledger['branchTotal']} PASS，"
          f"skip={ledger['branchSkip']}，缺证据={ledger['branchMissing']}，"
          f"执行失败={len(exec_problems)} → 能力状态={cap_ledger['status']}")
    for p in problems:
        print(f"  - {p}", file=sys.stderr)
    return 0 if not problems and cap_ledger["status"] in ("完整", "BLOCKED（部分）") else 1


def _write_evidence_manifest(batch_dir: Path) -> None:
    """写证据清单（runId + 文件哈希），供 cmd_ledger 离线核验证据与 run 的对应关系。"""
    import hashlib
    from lib.l1_ledger import result_evidence_files
    evidence = result_evidence_files(batch_dir)
    if not evidence:
        raise ValueError("无逐节点原始证据，不能生成证据清单")
    if (batch_dir / "能力执行.json").is_file():
        evidence.append(batch_dir / "能力执行.json")
    files = [{"path": fp.relative_to(batch_dir).as_posix(),
              "sha256": hashlib.sha256(fp.read_bytes()).hexdigest()} for fp in evidence]
    meta = json.loads((batch_dir / "批次.json").read_text(encoding="utf-8"))
    model.write_json(batch_dir / "证据清单.json",
                     {"runId": meta.get("runId") or meta.get("batch"), "files": files})


def cmd_run(args) -> int:
    if args.layer == 1 and args.case:
        return run_layer1_case(args)
    if args.layer == 1:
        return run_layer1(args)
    cases = registry.select_cases(args.layer, args.mode, args.suite, args.case)
    if not cases:
        print("空选择集（非0退出）：没有匹配的case", file=sys.stderr)
        return 3
    print(f"实际选集 {len(cases)} 条：")
    for c in cases:
        print(f"  - {c['caseId']} (fixture={c.get('fixtureId')})")
    resume = Path(args.resume) if args.resume else None
    if resume is not None and not resume.is_dir():
        print(f"--resume 目录不存在：{resume}", file=sys.stderr)
        return 3
    server_env = {}
    for kv in args.server_env:
        k, _, v = kv.partition("=")
        if not k:
            print(f"--server-env 需要 KEY=VALUE：{kv}", file=sys.stderr)
            return 3
        server_env[k] = v
    runner = BatchRunner(args.layer, args.mode, cases, resume_dir=resume, repeat=args.repeat,
                         server_env=server_env)
    print(f"命令env（{args.mode}）：{runner.mode}；隔离服务将自动启动并在结束清理")
    t0 = time.time()
    batch_dir = runner.run()
    detail = json.loads((batch_dir / "批次.json").read_text(encoding="utf-8"))
    print(f"批次目录：{batch_dir}")
    print(f"结果分账：{json.dumps(detail.get('summary'), ensure_ascii=False)}")
    report_mod.render_all(batch_dir)
    navigation = refresh_batch_navigation(batch_dir)
    print(f"报告：{batch_dir / '查看报告.html'}")
    print(f"批次导航：{navigation}")
    problems = report_mod.check_assets(batch_dir)
    if problems:
        print(f"--check-assets 发现 {len(problems)} 个问题：", file=sys.stderr)
        for p in problems[:20]:
            print(f"  - {p}", file=sys.stderr)
        return 1 if detail.get("summary", {}).get("failed", 0) == 0 and not _all_pass(detail) else 1
    statuses = [r["status"] for r in _rows(batch_dir)]
    if all(s == "PASS" for s in statuses):
        print(f"全部通过（{len(statuses)}条，耗时{int(time.time()-t0)}s）")
        return 0
    return 1


def _rows(batch_dir: Path) -> list[dict]:
    out = []
    p = batch_dir / "results.jsonl"
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


def _all_pass(detail) -> bool:
    s = detail.get("summary") or {}
    return s.get("failed", 1) == 0 and s.get("unverified", 1) == 0


def run_layer1(args) -> int:
    """L1全量（复审 F03/F08）：preflight 冻结校验 → 全量执行 → 逐分支账本门禁定退出码。"""
    from lib.l1_adapter import run_node_file
    from lib.l1_capabilities import CAPABILITIES
    from lib.l1_ledger import collect_results, annotate, gate_problems, preflight_required_check
    from lib.l1_required import frozen_hash, selection_hash
    # F08：冻结需求集校验必须在启动任何测试子进程之前
    preflight = preflight_required_check()
    if preflight:
        print(f"冻结需求集校验拒绝执行（{len(preflight)} 项，未启动任何子进程）：", file=sys.stderr)
        for p in preflight[:10]:
            print(f"  - {p}", file=sys.stderr)
        return 4
    root = output_root()
    batch_dir = root / f"level01_{time.strftime('%Y%m%d_%H%M%S')}"
    batch_dir.mkdir(parents=True, exist_ok=True)
    model.write_json(batch_dir / "批次.json", {"batch": batch_dir.name, "layer": 1, "mode": "fake",
                                               "startedAt": utc_now(), "status": "running",
                                               "runId": batch_dir.name,
                                               "capIds": sorted(CAPABILITIES),
                                               "frozenHash": frozen_hash(),
                                               "selectionHash": selection_hash(),
                                               "selectionCount": sum(len(c.branches) for c in CAPABILITIES.values())})
    audit = batch_dir / "audit"
    audit.mkdir()
    (audit / "no.env").write_text("# L1隔离\n", encoding="utf-8")
    nodeids = collect_nodeids(audit)
    kc = k_coverage(nodeids)
    print(f"实际收集 {len(nodeids)} 个pytest节点；K映射差集 {len(kc['unmappedNodeIds'])} 个未映射")
    full = run_pytest(audit, full=True, junit_name="backend")
    node_files = sorted(f"验证/{p.name}" for p in FRONTEND_GLOB())
    node_runs = [run_node_file(audit, rel) for rel in node_files]
    node = {
        "command": " ; ".join(r["command"] for r in node_runs),
        "cwd": node_runs[0]["cwd"] if node_runs else "",
        "exitCode": max([r["exitCode"] for r in node_runs], default=1),
        "durationMs": sum(r["durationMs"] for r in node_runs),
        "total": sum(r["total"] for r in node_runs),
        "passed": sum(r["passed"] for r in node_runs),
        "failed": sum(r["failed"] for r in node_runs),
        "skipped": sum(r["skipped"] for r in node_runs),
        "stdoutTail": "\n".join(r["stdoutTail"][-800:] for r in node_runs)[-3000:],
    }
    # 逐测试结果落 node-results.json（collect_results 的 Node 证据源）
    node_rows = []
    for rel, r in zip(node_files, node_runs):
        for t in r["tests"]:
            node_rows.append({"file": f"frontend/{rel}", "name": t["name"], "status": t["status"],
                              "matchedName": t["name"]})
    model.write_json(batch_dir / "node-results.json", {"results": node_rows})
    critical_ids = [
        "tests/test_report_architecture_closure.py::test_bound_render_parity_restore_source_supply",
        "tests/test_report_architecture_closure.py::test_legacy_proof_recovery_supply_lost",
        "tests/test_report_architecture_closure.py::test_apply_exact_revision_idempotent_race_and_cross_user",
        "tests/test_report_architecture_closure.py::test_request_recovery_stop_before_candidate_write",
        "tests/test_component_capability_gaps.py::test_preview_same_component",
        "tests/test_component_capability_gaps.py::test_revalidate_failure_keeps_receipt",
    ]
    critical = run_pytest(audit, node_ids=critical_ids, junit_name="critical")
    # 逐分支能力账本（F03）：只读本批次 audit 证据
    results = collect_results(batch_dir)
    ledger = annotate(CAPABILITIES, results)
    cap_problems = gate_problems(ledger)
    model.write_json(batch_dir / "覆盖账本.json", ledger)
    checks = []
    checks.append(model.check("L1.能力账本门禁", not cap_problems,
                              "270 CAP 全部完整或受阻（受阻=既有产品缺口）且每分支本轮 PASS",
                              f"完整={ledger['summary']['full']} 受阻={ledger['summary']['blocked']} "
                              f"部分={ledger['summary']['partial']} 缺失={ledger['summary']['missing']} "
                              f"分支P/F/S/M={ledger['branchPass']}/{ledger['branchFail']}/"
                              f"{ledger['branchSkip']}/{ledger['branchMissing']}"
                              + (f"；问题{len(cap_problems)}项" if cap_problems else ""),
                              "01§判定"))
    checks.append(model.check("L1.六关键节点", critical["exitCode"] == 0 and critical["passed"] == 6,
                              "6/6通过", f"{critical['passed']}/{critical['total']} exit={critical['exitCode']}", "G1"))
    checks.append(model.check("L1.pytest全量", full["exitCode"] == 0 and full["failed"] == 0 and full["total"] > 0,
                              f"全量{full['total']}且0失败", f"passed={full['passed']} failed={full['failed']} skipped={full['skipped']}", "G1"))
    checks.append(model.check("L1.Node协议测试", node["exitCode"] == 0 and node["failed"] == 0 and node["total"] > 0,
                              f">{0}失败", f"{node['passed']}/{node['total']} exit={node['exitCode']}", "G1"))
    checks.append(model.check("L1.K30覆盖映射", len(kc["unmappedNodeIds"]) == 0,
                              "所有节点映射到K契约", f"未映射 {len(kc['unmappedNodeIds'])}: {kc['unmappedNodeIds'][:5]}", "01§判定"))
    statuses = [c["status"] for c in checks]
    meta = {
        "batch": batch_dir.name, "layer": 1, "mode": "fake", "startedAt": utc_now(),
        "status": "completed", "runId": batch_dir.name,
        "capIds": sorted(CAPABILITIES),
        "frozenHash": frozen_hash(), "selectionHash": selection_hash(),
        "selectionCount": sum(len(c.branches) for c in CAPABILITIES.values()),
        "summary": {"selected": len(checks), "executed": len(checks),
                    "passed": statuses.count("PASS"),
                    "failed": statuses.count("FAIL"),
                    "unverified": statuses.count("EVIDENCE_MISSING"), "notReached": 0,
                    "gate": "能力账本门禁", "supportRegressions": 4},
        "capability": {"caps": ledger["summary"]["caps"], "full": ledger["summary"]["full"],
                       "partial": ledger["summary"]["partial"], "missing": ledger["summary"]["missing"],
                       "blocked": ledger["summary"]["blocked"],
                       "branchTotal": ledger["branchTotal"], "branchPass": ledger["branchPass"],
                       "branchFail": ledger["branchFail"], "branchSkip": ledger["branchSkip"],
                       "branchMissing": ledger["branchMissing"],
                       "gateProblems": cap_problems[:20], "gateProblemCount": len(cap_problems)},
        "collect": {"pytestNodes": len(nodeids)},
        "kCoverage": {"unmappedCount": len(kc["unmappedNodeIds"]),
                      "kMapCounts": {k: v["count"] for k, v in kc["kMap"].items()}},
        "runs": {"critical": {k: v for k, v in critical.items() if k != "tests"},
                 "full": {k: v for k, v in full.items() if k != "tests"},
                 "node": {k: v for k, v in node.items() if k != "stdoutTail"}},
    }
    model.write_json(batch_dir / "批次.json", meta)
    model.write_json(batch_dir / "检查结果.json", checks)
    model.write_json(batch_dir / "节点映射.json", kc)
    # 逐case attempt目录落盘 命令.log/检查结果.json（check-assets要求）
    per_case = [("L1.pytest.full", full), ("L1.node.protocol", node), ("L1.pytest.critical6", critical)]
    for cid, run in per_case:
        att = batch_dir / "cases" / cid / "attempt-01"
        att.mkdir(parents=True, exist_ok=True)
        (att / "命令.log").write_text(
            f"$ {run['command']}\n cwd={run['cwd']}\n exit={run['exitCode']} duration={run['durationMs']}ms\n"
            f"--- stdout tail ---\n{run.get('stdoutTail','')}", encoding="utf-8")
    for cid, ch in [("L1.pytest.full", checks[2]), ("L1.node.protocol", checks[3]),
                    ("L1.pytest.critical6", checks[1]), ("L1.capability.gate", checks[0])]:
        att = batch_dir / "cases" / cid / "attempt-01"
        att.mkdir(parents=True, exist_ok=True)
        model.write_json(att / "检查结果.json", [ch])
    with open(batch_dir / "results.jsonl", "w", encoding="utf-8") as f:
        f.write(json.dumps({"caseId": "L1.capability.gate", "attempt": "attempt-01",
                            "status": checks[0]["status"], "exitCode": 0 if checks[0]["status"] == "PASS" else 1,
                            "durationMs": 0, "checks": [checks[0]], "screenshots": []}, ensure_ascii=False) + "\n")
        f.write(json.dumps({"caseId": "L1.pytest.full", "attempt": "attempt-01",
                            "status": "PASS" if full["exitCode"] == 0 else "BUSINESS_FAIL",
                            "exitCode": full["exitCode"], "durationMs": full["durationMs"],
                            "checks": [checks[2]], "screenshots": []}, ensure_ascii=False) + "\n")
        f.write(json.dumps({"caseId": "L1.node.protocol", "attempt": "attempt-01",
                            "status": "PASS" if node["exitCode"] == 0 else "BUSINESS_FAIL",
                            "exitCode": node["exitCode"], "durationMs": node["durationMs"],
                            "checks": [checks[3]], "screenshots": []}, ensure_ascii=False) + "\n")
        f.write(json.dumps({"caseId": "L1.pytest.critical6", "attempt": "attempt-01",
                            "status": checks[1]["status"], "exitCode": critical["exitCode"],
                            "durationMs": critical["durationMs"], "checks": [checks[1]],
                            "screenshots": []}, ensure_ascii=False) + "\n")
    report_mod.render_all(batch_dir)
    navigation = refresh_batch_navigation(batch_dir)
    print(f"批次导航：{navigation}")
    _write_evidence_manifest(batch_dir)
    print(f"L1批次：{batch_dir}")
    print(json.dumps({c["checkId"]: c["status"] for c in checks}, ensure_ascii=False))
    if cap_problems:
        print(f"能力账本门禁问题 {len(cap_problems)} 项（前10）：", file=sys.stderr)
        for p in cap_problems[:10]:
            print(f"  - {p}", file=sys.stderr)
    return 0 if all(c["status"] == "PASS" for c in checks) else 1


def FRONTEND_GLOB():
    from lib.server import FRONTEND_DIR
    return list((FRONTEND_DIR / "验证").glob("*.test.cjs"))


def cmd_ledger(args) -> int:
    """离线账本重建/校验（复审 F03/F08/F11）：先 preflight 冻结校验 + 批次身份校验。"""
    from lib.l1_capabilities import CAPABILITIES
    from lib.l1_ledger import collect_results, annotate, gate_problems, preflight_required_check, verify_batch_identity
    # F08：映射漂移即拒绝（证据齐全也不得套漂移映射算账）
    preflight = preflight_required_check()
    if preflight:
        print(f"冻结需求集校验拒绝重建（{len(preflight)} 项）：", file=sys.stderr)
        for p in preflight[:10]:
            print(f"  - {p}", file=sys.stderr)
        return 4
    batch_dir = Path(args.run)
    identity_problems = verify_batch_identity(batch_dir)
    if identity_problems:
        print(f"批次身份校验拒绝（{len(identity_problems)} 项）：", file=sys.stderr)
        for p in identity_problems:
            print(f"  - {p}", file=sys.stderr)
        return 3
    try:
        results = collect_results(batch_dir)
    except (FileNotFoundError, ValueError) as exc:
        print(f"证据不可用（非0）：{exc}", file=sys.stderr)
        return 3
    # F11 复核：按批次 capIds 范围重建（单能力批次不套全 270 项）
    meta = json.loads((batch_dir / "批次.json").read_text(encoding="utf-8"))
    cap_ids = meta.get("capIds")
    if not cap_ids:
        print("批次缺 capIds（能力范围），拒绝重建", file=sys.stderr)
        return 3
    subset = {cid: CAPABILITIES[cid] for cid in cap_ids if cid in CAPABILITIES}
    if not subset:
        print(f"capIds 无有效能力：{cap_ids}", file=sys.stderr)
        return 3
    ledger = annotate(subset, results)
    model.write_json(batch_dir / "覆盖账本.json", ledger)
    problems = gate_problems(ledger)
    s = ledger["summary"]
    print(json.dumps({
        "caps": s["caps"], "full": s["full"], "partial": s["partial"],
        "missing": s["missing"], "blocked": s["blocked"],
        "branches": {"total": ledger["branchTotal"], "pass": ledger["branchPass"],
                     "fail": ledger["branchFail"], "skip": ledger["branchSkip"],
                     "missing": ledger["branchMissing"]},
        "evidence": results.get("evidence"),
        "gateProblems": len(problems),
        "账本": str(batch_dir / "覆盖账本.json"),
    }, ensure_ascii=False, indent=1))
    if problems:
        print(f"gate 非通过：{len(problems)} 项（前10）", file=sys.stderr)
        for p in problems[:10]:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print("ledger gate 通过：每条必需分支本轮均有真实 PASS")
    return 0


def cmd_report(args) -> int:
    batch_dir = Path(args.run)
    if not (batch_dir / "批次.json").exists():
        print(f"--run 必须是实际批次目录（缺批次.json）：{batch_dir}", file=sys.stderr)
        return 3
    if getattr(args, "rederive", False):
        # 复判是独立审阅版本（T01）：写 复判说明/results复判.jsonl/批次复判.json，不覆盖原判
        from lib.runner import derive_record_from_attempt
        inputs = json.loads((batch_dir / "用例清单.json").read_text(encoding="utf-8"))
        rows = []
        for case in inputs.get("cases", []):
            cdir = batch_dir / "cases" / case["caseId"]
            if not cdir.is_dir():
                continue
            for att in sorted(cdir.glob("attempt-*")):
                rows.append(derive_record_from_attempt(case, att, att.name))
        meta = json.loads((batch_dir / "批次.json").read_text(encoding="utf-8"))
        statuses = [r["status"] for r in rows]
        meta["summary"] = {"selected": len(inputs.get("cases", [])), "executed": len(rows),
                           "passed": statuses.count("PASS"),
                           "businessFailed": statuses.count("BUSINESS_FAIL"),
                           "driverFailed": statuses.count("DRIVER_FAIL"),
                           "evidenceMissing": statuses.count("EVIDENCE_MISSING"),
                           "notReached": statuses.count("NOT_REACHED"),
                           "unverified": len([x for x in statuses if x not in {"PASS", "BUSINESS_FAIL"}]),
                           "rederived": True}
        model.write_json(batch_dir / "复判说明.json", {
            "依据": "按20261215测试修复Prompt T01重新解析既有落盘证据；不重跑业务，不覆盖原判",
            "原判保留": "results.jsonl 与 批次.json 未改动",
            "rows": [{k: r.get(k) for k in ("caseId", "attempt", "status", "exitCode")} for r in rows]})
        with open(batch_dir / "results复判.jsonl", "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        model.write_json(batch_dir / "批次复判.json", meta)
        print(f"已生成独立复判：{len(rows)} 条（results复判.jsonl；原判results.jsonl未改动）")
    report_mod.render_all(batch_dir)
    if (batch_dir / "results复判.jsonl").exists():
        report_mod.render_rejudge(batch_dir)
    navigation = refresh_batch_navigation(batch_dir)
    if args.check_assets:
        problems = report_mod.check_assets(batch_dir)
        if problems:
            print(f"资产核对失败 {len(problems)} 项：", file=sys.stderr)
            for p in problems:
                print(f"  - {p}", file=sys.stderr)
            return 1
        print("资产核对通过：截图存在/非0/PNG头/尺寸合法，JSON与详情链接齐全，非零用例")
    print(f"报告已生成：{batch_dir / '查看报告.html'}")
    print(f"总入口：{navigation}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="run.py", description="两层验收统一入口")
    sub = ap.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate")
    v.add_argument("--strict", action="store_true")
    v.add_argument("--layer", type=int, default=None, choices=[1, 2])
    v.set_defaults(fn=cmd_validate)

    l = sub.add_parser("list")
    l.add_argument("--layer", type=int, default=None)
    l.add_argument("--mode", choices=["fake", "real"], default=None)
    l.add_argument("--suite", default="all")
    l.add_argument("--format", choices=["json", "text"], default="text")
    l.set_defaults(fn=cmd_list)

    s = sub.add_parser("selfcheck")
    s.set_defaults(fn=cmd_selfcheck)

    r = sub.add_parser("run")
    r.add_argument("--layer", type=int, required=True, choices=[1, 2])
    r.add_argument("--mode", choices=["fake", "real"], default="fake")
    r.add_argument("--suite", default="quick")
    r.add_argument("--case", default=None)
    r.add_argument("--resume", default=None, help="原批次目录（追加attempt-02，不覆盖首试）")
    r.add_argument("--repeat", type=int, default=1)
    r.add_argument("--server-env", action="append", default=[],
                   help="追加隔离服务环境变量 KEY=VALUE（如 REPORT_ROUND_DEADLINE_SECONDS=600），留证于批次.json")
    r.set_defaults(fn=cmd_run)

    rp = sub.add_parser("report")
    rp.add_argument("--run", required=True)
    rp.add_argument("--check-assets", action="store_true")
    rp.add_argument("--rederive", action="store_true",
                    help="从落盘证据重建results.jsonl账目（不重跑浏览器）")
    rp.set_defaults(fn=cmd_report)

    lg = sub.add_parser("ledger", help="从既有批次证据离线重建/校验逐分支能力账本（F03）")
    lg.add_argument("--run", required=True, help="批次目录（含audit/*.xml与node-results.json）")
    lg.set_defaults(fn=cmd_ledger)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
