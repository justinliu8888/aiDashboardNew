#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""两层验收统一入口（04 §2）。在新版后台根运行：

    python3 验收测试/run.py validate --strict
    python3 验收测试/run.py list --layer 2 --mode real --suite all --format json
    python3 验收测试/run.py selfcheck
    python3 验收测试/run.py run --layer 2 --mode fake --suite quick [--case <id>] [--repeat N]
    python3 验收测试/run.py run --layer 1 --mode fake --suite all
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
from lib.runner import BatchRunner, output_root, utc_now                 # noqa: E402
from lib.validate import validate_strict                                 # noqa: E402
from lib.selfcheck import run as selfcheck_run                           # noqa: E402


def cmd_validate(args) -> int:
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
    cases = registry.all_registered(layer=args.layer, mode=args.mode)
    if args.suite and args.suite != "all":
        cases = [c for c in cases if c.get("suite") == args.suite]
    if not cases:
        print("空选择集（不允许）：请检查 layer/mode/suite 组合", file=sys.stderr)
        return 3
    manifest = catalog.build_manifest()
    if args.format == "json":
        print(json.dumps({
            "selected": len(cases),
            "cases": [{"caseId": c["caseId"], "suite": c.get("suite"), "mode": c.get("mode"),
                       "capabilityIds": c.get("capabilityIds"), "fixtureId": c.get("fixtureId"),
                       "timeout": c.get("timeout"), "sourceClause": c.get("sourceClause")}
                      for c in cases],
            "planTotals": manifest["planTotals"],
        }, ensure_ascii=False, indent=1))
    else:
        for c in cases:
            print(f"{c['caseId']:36s} suite={c.get('suite'):12s} mode={c.get('mode')} "
                  f"fixture={c.get('fixtureId')}")
    return 0


def cmd_selfcheck(args) -> int:
    root = output_root()
    root.mkdir(parents=True, exist_ok=True)
    batch = selfcheck_run(root)
    print(f"selfcheck 通过：合成样本判分/截图校验/零用例拒绝 全部符合预期")
    print(f"自检批（不混入正式结果）：{batch}")
    return 0


def cmd_run(args) -> int:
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
    report_mod.render_root(output_root())
    print(f"报告：{batch_dir / '查看报告.html'}")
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
    """L1全量 = backend/tests 全部新旧节点（含K03转换矩阵）+ Node协议测试，JUnit逐节点落账。"""
    root = output_root()
    batch_dir = root / f"level01_{time.strftime('%Y%m%d_%H%M%S')}"
    batch_dir.mkdir(parents=True, exist_ok=True)
    audit = batch_dir / "audit"
    audit.mkdir()
    (audit / "no.env").write_text("# L1隔离\n", encoding="utf-8")
    nodeids = collect_nodeids(audit)
    kc = k_coverage(nodeids)
    print(f"实际收集 {len(nodeids)} 个pytest节点；K01–K30映射差集 {len(kc['unmappedNodeIds'])} 个未映射")
    full = run_pytest(audit, full=True, junit_name="backend")
    node = run_node_tests(audit)
    critical_ids = [
        "tests/test_report_architecture_closure.py::test_bound_render_parity_restore_source_supply",
        "tests/test_report_architecture_closure.py::test_legacy_proof_recovery_supply_lost",
        "tests/test_report_architecture_closure.py::test_apply_exact_revision_idempotent_race_and_cross_user",
        "tests/test_report_architecture_closure.py::test_request_recovery_stop_before_candidate_write",
        "tests/test_component_capability_gaps.py::test_preview_same_component",
        "tests/test_component_capability_gaps.py::test_revalidate_failure_keeps_receipt",
    ]
    critical = run_pytest(audit, node_ids=critical_ids, junit_name="critical")
    checks = []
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
        "status": "completed",
        "summary": {"selected": 4, "executed": 4,
                    "passed": statuses.count("PASS"),
                    "failed": statuses.count("FAIL"),
                    "unverified": statuses.count("EVIDENCE_MISSING"), "notReached": 0},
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
    for cid, ch in [("L1.pytest.full", checks[1]), ("L1.node.protocol", checks[2]),
                    ("L1.pytest.critical6", checks[0])]:
        att = batch_dir / "cases" / cid / "attempt-01"
        model.write_json(att / "检查结果.json", [ch])
    with open(batch_dir / "results.jsonl", "w", encoding="utf-8") as f:
        f.write(json.dumps({"caseId": "L1.pytest.full", "attempt": "attempt-01",
                            "status": "PASS" if full["exitCode"] == 0 else "BUSINESS_FAIL",
                            "exitCode": full["exitCode"], "durationMs": full["durationMs"],
                            "checks": [checks[1]], "screenshots": []}, ensure_ascii=False) + "\n")
        f.write(json.dumps({"caseId": "L1.node.protocol", "attempt": "attempt-01",
                            "status": "PASS" if node["exitCode"] == 0 else "BUSINESS_FAIL",
                            "exitCode": node["exitCode"], "durationMs": node["durationMs"],
                            "checks": [checks[2]], "screenshots": []}, ensure_ascii=False) + "\n")
        f.write(json.dumps({"caseId": "L1.pytest.critical6", "attempt": "attempt-01",
                            "status": checks[0]["status"], "exitCode": critical["exitCode"],
                            "durationMs": critical["durationMs"], "checks": [checks[0]],
                            "screenshots": []}, ensure_ascii=False) + "\n")
    report_mod.render_all(batch_dir)
    report_mod.render_root(output_root())
    print(f"L1批次：{batch_dir}")
    print(json.dumps({c["checkId"]: c["status"] for c in checks}, ensure_ascii=False))
    return 0 if all(c["status"] == "PASS" for c in checks) else 1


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
    report_mod.render_root(output_root())
    if args.check_assets:
        problems = report_mod.check_assets(batch_dir)
        if problems:
            print(f"资产核对失败 {len(problems)} 项：", file=sys.stderr)
            for p in problems:
                print(f"  - {p}", file=sys.stderr)
            return 1
        print("资产核对通过：截图存在/非0/PNG头/尺寸合法，JSON与详情链接齐全，非零用例")
    print(f"报告已生成：{batch_dir / '查看报告.html'}")
    print(f"总入口：{output_root() / '查看报告.html'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="run.py", description="两层验收统一入口")
    sub = ap.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate")
    v.add_argument("--strict", action="store_true")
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

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
