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

# 20261216 新增原子测试文件并入既有契约键（追加而非同键覆盖）：
K_MAPPING_SOURCE["L1.K04"] = ("L1.K04 内部字段白名单/边界 + 20261216 内容·图表·槽位·契约原子操作",
                              sorted(set(K_MAPPING_SOURCE["L1.K04"][1]) | {
                                  "test_l1_chart_operations.py", "test_l1_content_operations.py",
                                  "test_l1_slot_binding_operations.py", "test_eval_review_regressions.py"}))
K_MAPPING_SOURCE["L1.K14"] = ("L1.K14 渲染凭据/SKIPPED/补验 + 20261216 真实渲染原子效果",
                              sorted(set(K_MAPPING_SOURCE["L1.K14"][1]) | {
                                  "test_l1_real_render_operations.py", "test_render_bootstrap.py"}))

# 20261220 A 批新增测试文件并入既有契约键（保存/回执/CAS/恢复/Schema/权限/清理）：
for _kid, _files in {
    "L1.K25": {"test_l1_publication_operations.py", "l1-publication-operations.test.cjs",
               "test_l1_w20_browser.py"},
    "L1.K26": {"test_l1_publication_operations.py"},
    "L1.K04": {"test_latest_design_save.py"},                      # Schema 18类矩阵/结构拒绝
    "L1.K07": {"test_latest_design_save.py"},                      # 残留引用/最终引用/清理影响
    "L1.K08": {"test_latest_design_save.py", "test_a_cleanup_guards.py",
               "test_l1_slot_binding_operations.py", "l1-design-save.test.cjs"},  # 绑定继承/清理确认
    "L1.K20": {"test_latest_design_save.py", "l1-design-save.test.cjs"},           # 幂等/回执/重放
    "L1.K21": {"test_latest_design_save.py", "l1-design-save.test.cjs"},           # 事务/丢响应恢复
    "L1.K22": {"test_latest_design_save.py"},                      # 并发 CAS/同键竞争
    "L1.K23": {"test_latest_design_save.py"},                      # 旧协议指纹/迁移身份
    "L1.K24": {"test_latest_design_save.py"},                      # 恢复/继承供数/一致读
    "L1.K29": {"test_latest_design_save.py"},                      # 身份与读权限守卫
}.items():
    _title, _srcs = K_MAPPING_SOURCE[_kid]
    K_MAPPING_SOURCE[_kid] = (f"{_title} + 20261220 A批设计保存链",
                              sorted(set(_srcs) | _files))

# 20261222：并行会话新增 BasicAuth 部署鉴权文件并入既有契约键（权限/脱敏）：
K_MAPPING_SOURCE["L1.K29"] = (f"{K_MAPPING_SOURCE["L1.K29"][0]} + 20261222 部署鉴权",
                              sorted(set(K_MAPPING_SOURCE["L1.K29"][1]) | {"test_deployment.py"}))

# 20261227 登记：12-24~12-27 展示生成系列测试文件按内容归入对应 K 契约
# （K 为能力契约号；登记规则=文件所测能力归 K，多文件可共用一个 K）。
_K_DISPLAY_FILES = {
    "test_generation_preflight.py": ["L1.K15", "L1.K16"],
    "test_display_generation_repair.py": ["L1.K02", "L1.K13", "L1.K15"],
    "test_capability_clarification.py": ["L1.K17"],
    "test_clarification_table_border.py": ["L1.K17"],
    "test_display_review.py": ["L1.K17"],
    "test_layout_clarification_replay.py": ["L1.K17", "L1.K27"],
    "test_generation_retry_contract.py": ["L1.K15"],
    "test_component_generation_followup.py": ["L1.K15"],
    "test_display_lifecycle.py": ["L1.K18"],
    "test_display_projection_g3.py": ["L1.K13"],
    "test_display_projection.py": ["L1.K13"],
    "test_ring_facts.py": ["L1.K13"],
    "test_component222_sample_integrity.py": ["L1.K17", "L1.K11"],
    "test_example_evidence_and_outcome.py": ["L1.K11"],
    "test_source_provenance_contract.py": ["L1.K11"],
    "test_display_data_plan.py": ["L1.K12"],
    "test_generation_cost_and_evidence.py": ["L1.K29"],
    "test_report_failed_traces.py": ["L1.K29"],
    "test_component222_audit_contract.py": ["L1.K13", "L1.K18", "L1.K26"],
    "test_replay_component_protocol.py": ["L1.K16", "L1.K26", "L1.K27"],
    "test_component222_ring_closure.py": ["L1.K05", "L1.K11", "L1.K12", "L1.K13", "L1.K14", "L1.K15", "L1.K16", "L1.K27"],
    "test_component222_browser_probe.py": ["L1.K13", "L1.K14"],
    "test_real_run_gate.py": ["L1.K16", "L1.K26", "L1.K30"],
    "test_review_convergence.py": ["L1.K15", "L1.K17"],
    "test_structured_requirement_trace.py": ["L1.K15", "L1.K27"],
    "test_display_metric_contract.py": ["L1.K13", "L1.K15"],
    "test_omission_quote_patch.py": ["L1.K15", "L1.K17"],
    "test_agent_tool_receipts.py": ["L1.K15", "L1.K17"],
    "test_trial_table_pie_repair.py": ["L1.K13", "L1.K14", "L1.K15"],
    "test_natural_display_measurements.py": ["L1.K13", "L1.K15"],
    "test_compact_program_review.py": ["L1.K15", "L1.K17"],
    "test_review_render_evidence.py": ["L1.K13", "L1.K14"],
    "test_generation_terminal.py": ["L1.K16", "L1.K27"],
    "test_generation_replay_matrix.py": ["L1.K13", "L1.K15", "L1.K17", "L1.K27"],
    "test_review_audit.py": ["L1.K26", "L1.K30"],
    "test_l1_trial_thread_atoms.py": ["L1.K02"],
    "test_table_cell_parts.py": ["L1.K13"],
}
for _fname, _kids in _K_DISPLAY_FILES.items():
    for _kid in _kids:
        _title, _srcs = K_MAPPING_SOURCE[_kid]
        if _fname not in _srcs:
            K_MAPPING_SOURCE[_kid] = (_title, sorted(set(_srcs) | {_fname}))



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
    # 20261220 D1.6：收集失败/空收集不得静默返回空列表（否则 K 未映射=0 会错误放行）
    if proc.returncode != 0:
        raise RuntimeError(
            f"pytest 收集失败 exit={proc.returncode}：{(proc.stderr or proc.stdout or '')[-400:]}")
    if not ids:
        raise RuntimeError("pytest 收集到 0 个节点（空收集不得冒充 K 全映射）")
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

def resolve_l1_node_ids(cap_id: str | None) -> list[str]:
    """CAP → 实际 pytest/Node nodeIds（相对各自根）。未知 CAP 非零退出由调用方处理。"""
    from .l1_capabilities import CAPABILITIES
    if cap_id is not None and cap_id not in CAPABILITIES:
        raise KeyError(f"未知第一层能力：{cap_id}")
    out = []
    for cid, cap in CAPABILITIES.items():
        if cap_id is not None and cid != cap_id:
            continue
        for branch in cap.branches:
            out.append(branch.node)
    return out


def split_node_ids(node_ids: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """拆 pytest / Node 两类：pytest 相对 backend/，Node 相对 frontend/。"""
    pytest_ids, node_tests = [], []
    for nid in node_ids:
        if nid.startswith("tests/"):
            pytest_ids.append(nid)
        elif nid.startswith("frontend/"):
            node_tests.append((nid.partition("::")[0], nid.partition("::")[2]))
    return pytest_ids, node_tests


def name_of(node_or_path: str) -> str:
    """Node 用例名（::后段）；无 :: 时返回路径本身。"""
    return node_or_path.partition("::")[2] or node_or_path


def _qualify_class_nodes(node_ids: list[str]) -> list[str]:
    """把「裸函数名」node id 解析为类限定形式（TestXxx::test_x）。

    20261223：R01 等映射使用裸函数名，但这些函数在测试文件内包在类里——
    pytest 直呼裸函数 id 会 not found（收集 0）。按文件预收集一次，用函数名
    尾部匹配替换为真实收集 id（含参数化实例）；找不到则原样保留。
    """
    import collections as _collections
    by_file = _collections.defaultdict(list)
    resolved: list[str] = []
    need = {}
    for nid in node_ids:
        file_part, _, name_part = nid.partition("::")
        func = name_part.split("::")[-1]
        need[nid] = (file_part, func)
        by_file[file_part].append(nid)
    cache: dict[str, list[str]] = {}
    for file_part in by_file:
        proc = subprocess.run(
            [str(PY), "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", file_part],
            cwd=str(BACKEND_DIR), capture_output=True, text=True, timeout=300)
        cache[file_part] = [l.strip() for l in (proc.stdout or "").splitlines()
                            if l.strip().startswith(file_part) and "::" in l]
    for nid in node_ids:
        file_part, func = need[nid]
        hit = next((c for c in cache.get(file_part, [])
                    if c.split("::")[-1] == func or c.split("::")[-1].startswith(func + "[")), None)
        resolved.append(hit if hit else nid)
    return resolved


def run_pytest_subset(audit_dir: Path, node_ids: list[str], junit_name: str = "l1-cap") -> dict:
    """按显式节点执行并解析实际结果（不存在节点=收集失败→非零）。"""
    env_file = audit_dir / "no.env"
    env = dict(__import__("os").environ)
    env.pop("REPORT_LLM_API_KEY", None)
    env["REPORT_ENV_FILE"] = str(env_file)
    env["REPORT_SESSION_DB_PATH"] = str(audit_dir / "l1-cap.sqlite3")
    junit = audit_dir / f"{junit_name}.xml"
    node_ids = _qualify_class_nodes(node_ids)   # 20261223：类包裹方法补类限定
    cmd = [str(PY), "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider",
           "--junitxml=" + str(junit)] + node_ids
    t0 = time.time()
    proc = subprocess.run(cmd, cwd=str(BACKEND_DIR), env=env, capture_output=True,
                          text=True, timeout=3600)
    duration = time.time() - t0
    passed, failed = [], []
    if junit.exists():
        root = ET.parse(junit).getroot()
        for tc in root.iter("testcase"):
            name = tc.get("name", "")
            file_attr = tc.get("file")   # pytest JUnit 提供相对 cwd 的源文件路径
            cls = tc.get("classname", "")
            parts = [p for p in cls.split(".") if p]
            if parts and parts[-1][:1].isupper() and len(parts) > 1:
                parts = parts[:-1]           # 类包裹（TestXxx）不算路径段
            nid = (("/".join(parts) + ".py") if parts else "") + "::" + name
            if file_attr:
                nid = f"{file_attr}::{name}"
            status = "passed"
            for bad in ("failure", "error", "skipped"):
                if tc.find(bad) is not None:
                    status = bad if bad != "error" else "failed"
                    break
            (passed if status == "passed" else failed).append({"nodeid": nid, "status": status})
    return {
        "command": " ".join(cmd),
        "cwd": str(BACKEND_DIR),
        "exitCode": proc.returncode,
        "durationMs": int(duration * 1000),
        "total": len(passed) + len(failed),
        "passed": passed,          # 列表：[{nodeid, status}]
        "failedList": failed,
        "passedCount": len(passed),
        "stdoutTail": (proc.stdout or "")[-2000:],
    }


def run_node_subset(node_tests: list[tuple[str, str]], audit_dir: Path) -> dict:
    """按 Node 测试名过滤执行（node --test --test-name-pattern），逐名核对真实结果身份。"""
    import os as _os
    results = []
    frontend = BACKEND_DIR.parent / "frontend"
    env = dict(_os.environ)
    env["NODE_PATH"] = str(frontend / "node_modules")
    env["REPORT_ENV_FILE"] = str(audit_dir / "no.env")
    for path, name in sorted(set(node_tests)):
        t0 = time.time()
        rel = path.replace("frontend/", "", 1)   # cwd 已是 frontend/
        proc = subprocess.run(
            ["node", "--test", "--test-name-pattern", re.escape(name), "--test-reporter=tap", rel],
            cwd=str(frontend), env=env, capture_output=True, text=True, timeout=600)
        duration = time.time() - t0
        # 只认输出中与本分支测试名身份一致的那条结果（全名=映射名，或以「映射名:」开头）；
        # 零匹配/名字漂移都算失败
        matched = None
        for m in re.finditer(r"^(not )?ok \d+ - (.+?)((?: # (SKIP|TODO).*)?)$", proc.stdout, re.M):
            tap_name = m.group(2).strip()
            if tap_name == name or tap_name.startswith(name + ":"):
                matched = {"ok": m.group(1) != "not ", "directive": (m.group(4) or "").strip(),
                           "tapName": tap_name}
                break
        skipped = bool(matched and matched["directive"] in ("SKIP", "TODO")) or "# SKIP" in proc.stdout
        status = "failed"
        if matched is None:
            reason = "输出中无与要求测试名一致的结果（零匹配或名字漂移）"
        elif not matched["ok"]:
            reason = "TAP not ok"
        elif skipped:
            status, reason = "skipped", "TAP skip/TODO"
        elif proc.returncode != 0:
            reason = f"exit={proc.returncode}"
        else:
            status, reason = "passed", ""
        results.append({
            "file": path, "name": name,
            "exitCode": proc.returncode,
            "durationMs": int(duration * 1000),
            "status": status,
            "matchedName": (matched and matched["tapName"]) or None,
            "reason": reason,
            "stdoutTail": proc.stdout[-800:],
        })
    return {"results": results,
            "passed": len([r for r in results if r["status"] == "passed"]),
            "failed": len([r for r in results if r["status"] != "passed"])}


def run_node_file(audit_dir: Path, rel_path: str) -> dict:
    """整文件运行一个 frontend/验证/*.test.cjs 并解析 TAP 逐测试结果（F03 逐分支账本用）。"""
    import os as _os
    frontend = BACKEND_DIR.parent / "frontend"
    env = dict(_os.environ)
    env["NODE_PATH"] = str(frontend / "node_modules")
    env["REPORT_ENV_FILE"] = str(audit_dir / "no.env")
    t0 = time.time()
    proc = subprocess.run(["node", "--test", "--test-reporter=tap", rel_path],
                          cwd=str(frontend), env=env, capture_output=True, text=True, timeout=600)
    duration = time.time() - t0
    tests = []
    for m in re.finditer(r"^(not )?ok \d+ - (.+?)((?: # (SKIP|TODO).*)?)$", proc.stdout, re.M):
        failed = m.group(1) == "not "
        directive = (m.group(4) or "").strip()
        status = "failed" if failed else ("skipped" if directive in ("SKIP", "TODO") else "passed")
        tests.append({"name": m.group(2).strip(), "status": status})
    passed = len([t for t in tests if t["status"] == "passed"])
    skipped = len([t for t in tests if t["status"] == "skipped"])
    failed = len([t for t in tests if t["status"] == "failed"])
    return {
        "command": f"node --test --test-reporter=tap {rel_path}",
        "cwd": str(frontend),
        "exitCode": proc.returncode,
        "durationMs": int(duration * 1000),
        "file": rel_path,
        "total": len(tests), "passed": passed, "failed": failed, "skipped": skipped,
        "tests": tests,
        "stdoutTail": proc.stdout[-2000:],
    }


def verify_l1_nodes_exist(node_ids: list[str]) -> list[str]:
    """核对节点真实存在：pytest 后缀匹配实际收集（类包裹节点也命中）；Node 名 grep 源文件。"""
    pytest_ids, node_tests = split_node_ids(node_ids)
    missing = []
    all_py = set(collect_nodeids(BACKEND_DIR.parent / "验收结果"))  # 收集一次
    for nid in pytest_ids:
        file_part, _, name_part = nid.partition("::")
        name_tail = name_part.split("::")[-1]
        hit = any(collected.split("::")[0] == file_part
                  and (collected.split("::")[-1] == name_tail
                       or collected.split("::")[-1].startswith(name_tail + "["))
                  for collected in all_py)
        if not hit:
            missing.append(nid)
    for path, name in {t for t in node_tests}:
        f = BACKEND_DIR.parent / path
        if not f.exists() or name not in f.read_text(encoding="utf-8"):
            missing.append(f"{path}::{name}")
    return missing
