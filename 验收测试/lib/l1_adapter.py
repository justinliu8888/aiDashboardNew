# -*- coding: utf-8 -*-
"""第一层适配器：调真实 pytest / node --test，解析实际JUnit与退出码，逐节点落账。

- L1全量 = backend/tests 全部新旧节点 + frontend/验证 Node协议测试。
- K01–K30 映射表：把实际收集的 nodeId 映射到第一层契约ID，输出覆盖差集。
- 不复制业务算法：pytest/node 是唯一执行入口。
"""
from __future__ import annotations

import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from .server import BACKEND_DIR, FRONTEND_DIR, PY

# K01–K30 → 现有测试文件的映射（01文档“判定与现有测试接续”）。
K_MAPPING_SOURCE = {
    "L1.K01": ("读取工具声明/manifest/分派一致性", ["test_trial_react_acceptance.py", "test_react_workflow.py",
                                                   "test_component_capability_gaps.py"]),
    "L1.K02": ("试做工具候选校验/副本隔离", ["test_trial_workspace.py", "test_trial_react_acceptance.py",
                                            "test_component_capability_gaps.py"]),
    "L1.K03": ("18类型有向转换矩阵", ["test_eval_contract_matrix.py"]),
    "L1.K04": ("内部字段白名单/边界", ["test_component_capability_gaps.py", "test_component_design_acceptance.py",
                                      "test_trial_workspace.py"]),
    "L1.K05": ("稳定子项身份/路径", ["test_component_capability_gaps.py", "test_trial_workspace.py"]),
    "L1.K06": ("槽位形状九种", ["test_component_capability_gaps.py", "test_component_design_acceptance.py"]),
    "L1.K07": ("展示引用增删/共用", ["test_component_capability_gaps.py"]),
    "L1.K08": ("绑定只读/继承", ["test_component_capability_gaps.py", "test_report_architecture_closure.py"]),
    "L1.K09": ("槽位语义漂移拒绝", ["test_component_capability_gaps.py"]),
    "L1.K10": ("时间参数/窗口", ["test_component_capability_gaps.py", "test_component_design_acceptance.py",
                                "test_report_architecture_closure.py"]),
    "L1.K11": ("供数复用/签名", ["test_component_capability_gaps.py", "test_trial_workspace.py"]),
    "L1.K12": ("离线绑定查询/映射", ["test_component_capability_gaps.py", "test_component_design_acceptance.py"]),
    "L1.K13": ("物化载荷全量比对", ["test_component_capability_gaps.py", "test_component_design_acceptance.py"]),
    "L1.K14": ("渲染凭据/SKIPPED/补验", ["test_trial_renderer.py", "test_component_capability_gaps.py",
                                        "test_report_architecture_closure.py"]),
    "L1.K15": ("ReAct循环/预算/坏输出", ["test_trial_react_acceptance.py", "test_react_workflow.py",
                                        "test_component_capability_gaps.py"]),
    "L1.K16": ("请求身份/去重/busy", ["test_component_design_acceptance.py", "test_report_architecture_closure.py",
                                     "test_component_capability_gaps.py"]),
    "L1.K17": ("澄清保存/补答归原请求", ["test_component_design_acceptance.py", "test_trial_react_acceptance.py"]),
    "L1.K18": ("草案r1→r2/放弃/终态", ["test_component_design_acceptance.py", "test_trial_workspace.py",
                                      "test_report_architecture_closure.py"]),
    "L1.K19": ("精确Apply/旧修订/越权", ["test_report_architecture_closure.py", "test_component_capability_gaps.py"]),
    "L1.K20": ("幂等/无变化不增版", ["test_report_architecture_closure.py", "test_component_capability_gaps.py"]),
    "L1.K21": ("事务一致性/回滚", ["test_report_architecture_closure.py", "test_trial_renderer.py"]),
    "L1.K22": ("竞争时序", ["test_report_architecture_closure.py", "test_trial_renderer.py"]),
    "L1.K23": ("保存/导入身份", ["test_report_import.py", "test_component_capability_gaps.py"]),
    "L1.K24": ("历史恢复/继承供数", ["test_report_architecture_closure.py"]),
    "L1.K25": ("发布快照/激活", ["test_report_architecture_closure.py", "test_trial_renderer.py"]),
    "L1.K26": ("运行归档/负例", ["test_report_architecture_closure.py"]),
    "L1.K27": ("SSE/找回", ["test_chat_streaming.py", "test_report_architecture_closure.py"]),
    "L1.K28": ("Stop守卫/迟到候选", ["test_report_architecture_closure.py"]),
    "L1.K29": ("Trace/权限/脱敏", ["test_trace_observability.py"]),
    "L1.K30": ("配置客户端/模式隔离", ["test_runtime_mode.py", "test_model_stream_client.py",
                                      "test_chat_streaming.py"]),
}


def run_pytest(audit_dir: Path, node_ids: list[str] | None = None, full: bool = False,
               junit_name: str = "l1") -> dict:
    """运行pytest并解析JUnit。返回 {exitCode, total, passed, failed, skipped, tests[]}"""
    junit = audit_dir / f"{junit_name}.xml"
    cmd = [str(PY), "-m", "pytest", "-q", "-rs"]
    if node_ids:
        cmd += node_ids
    else:
        cmd += ["tests"]
    cmd += [f"--junitxml={junit}"]
    env_file = audit_dir / "no.env"
    env = dict(__import__("os").environ)
    env.pop("REPORT_LLM_API_KEY", None)
    env["REPORT_ENV_FILE"] = str(env_file)
    if not full:
        env.setdefault("REPORT_SESSION_DB_PATH", str(audit_dir / "l1.sqlite3"))
    t0 = time.time()
    proc = subprocess.run(cmd, cwd=str(BACKEND_DIR), env=env, capture_output=True,
                          text=True, timeout=1800)
    duration = time.time() - t0
    tests = []
    total = passed = failed = skipped = errors = 0
    if junit.exists():
        root = ET.parse(junit).getroot()
        for suite in root.iter("testsuite"):
            t = int(suite.get("tests", 0)); f = int(suite.get("failures", 0) or 0)
            e = int(suite.get("errors", 0) or 0); sk = int(suite.get("skipped", 0) or 0)
            total += t; failed += f + e; skipped += sk; passed += t - f - e - sk
        for tc in root.iter("testcase"):
            cls = tc.get("classname", "")
            name = tc.get("name", "")
            nodeid = f"{cls.split('#')[0].replace('.', '/')}.py::{name}" if cls else name
            status = "passed"
            for bad in ("failure", "error", "skipped"):
                if tc.find(bad) is not None:
                    status = bad if bad != "error" else "failed"
                    break
            tests.append({"nodeid": nodeid, "status": status})
    return {
        "command": " ".join(cmd),
        "cwd": str(BACKEND_DIR),
        "exitCode": proc.returncode,
        "durationMs": int(duration * 1000),
        "stdoutTail": (proc.stdout or "")[-3000:],
        "stderrTail": (proc.stderr or "")[-2000:],
        "total": total, "passed": passed, "failed": failed + errors,
        "skipped": skipped, "tests": tests,
    }


def run_node_tests(audit_dir: Path) -> dict:
    t0 = time.time()
    proc = subprocess.run([ "node", "--test", *[f"验证/{p.name}" for p in sorted(FRONTEND_DIR.glob("验证/*.test.cjs"))]],
                          cwd=str(FRONTEND_DIR), capture_output=True, text=True, timeout=600)
    duration = time.time() - t0
    out = proc.stdout or ""
    m_t = re.search(r"ℹ tests (\d+)", out)
    m_p = re.search(r"ℹ pass (\d+)", out)
    m_f = re.search(r"ℹ fail (\d+)", out)
    m_s = re.search(r"ℹ skipped (\d+)", out)
    return {
        "command": "node --test " + " ".join(sorted("验证/" + p.name for p in FRONTEND_DIR.glob("验证/*.test.cjs"))),
        "cwd": str(FRONTEND_DIR),
        "exitCode": proc.returncode,
        "durationMs": int(duration * 1000),
        "total": int(m_t.group(1)) if m_t else 0,
        "passed": int(m_p.group(1)) if m_p else 0,
        "failed": int(m_f.group(1)) if m_f else 0,
        "skipped": int(m_s.group(1)) if m_s else 0,
        "stdoutTail": out[-3000:],
        "stderrTail": (proc.stderr or "")[-2000:],
    }


def collect_nodeids(audit_dir: Path) -> list[str]:
    proc = subprocess.run([str(PY), "-m", "pytest", "--collect-only", "-q", "tests"],
                          cwd=str(BACKEND_DIR), capture_output=True, text=True, timeout=300)
    ids = []
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("tests/test_") and "::" in line:
            ids.append(line)
    return ids


def k_coverage(nodeids: list[str]) -> dict:
    """K01–K30 → 实际nodeId映射与差集。同名重复函数已在G1核对：AST完全一致，无覆盖丢失。"""
    result = {}
    files_of = {}
    for nid in nodeids:
        fname = nid.split("::")[0].split("/")[-1]
        files_of.setdefault(fname, []).append(nid)
    for kid, (title, sources) in K_MAPPING_SOURCE.items():
        mapped = []
        for src in sources:
            mapped.extend(files_of.get(src, []))
        result[kid] = {"title": title, "expectedSources": sources, "nodeIds": mapped,
                       "count": len(mapped)}
    uncovered = [nid for nid in nodeids
                 if nid.split("::")[0].split("/")[-1] not in
                 {s for v in K_MAPPING_SOURCE.values() for s in v[1]}]
    return {"kMap": result, "unmappedNodeIds": uncovered}
