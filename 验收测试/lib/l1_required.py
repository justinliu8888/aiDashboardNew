# -*- coding: utf-8 -*-
"""第一层独立冻结需求集（复审 F04）：覆盖映射不得兼任自身完整性标准。

- l1_required_checkpoints.json 是提交入库的**冻结需求快照**（270 CAP × 每项必需
  分支、节点、layer2Only、受阻项），来源=02-01 清单逐行要求 + 已修正确的映射。
- 正式校验（l1_ledger.validate_l1_strict）拿代码内 CAPABILITIES 与本冻结集对比：
  少 CAP、少分支、换节点、空断言都被拒。
- 变更映射必须显式再生成（本模块 CLI），不允许测试代码悄悄跟着映射走。

再生成（映射修订后人工执行，会打印差异供核对）：
    python3 验收测试/lib/l1_required.py regen
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REQUIRED_PATH = HERE / "l1_required_checkpoints.json"
BACKEND_DIR = HERE.parent.parent / "backend"


def load_required() -> dict:
    """读冻结需求集。缺失/损坏必须抛错（不得静默空集放过）。"""
    if not REQUIRED_PATH.exists():
        raise FileNotFoundError(
            f"冻结需求集缺失：{REQUIRED_PATH}（正式校验拒绝运行，不得以代码映射自证完整）")
    data = json.loads(REQUIRED_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("caps") != 270 or not data.get("requirements"):
        raise ValueError("冻结需求集格式非法（caps≠270 或缺 requirements）")
    return data


def frozen_hash() -> str:
    """冻结需求集文件哈希（批次身份校验用）。"""
    if not REQUIRED_PATH.exists():
        raise FileNotFoundError(f"冻结需求集缺失：{REQUIRED_PATH}")
    return hashlib.sha256(REQUIRED_PATH.read_bytes()).hexdigest()


def selection_hash(capabilities: dict | None = None) -> str:
    """选集哈希（branchKey→node 的规范 JSON）；批次身份校验用。"""
    if capabilities is None:
        sys.path.insert(0, str(HERE.parent))
        from lib.l1_capabilities import CAPABILITIES
        capabilities = CAPABILITIES
    selection = {f"{cap.cap_id}/{b.branch_id}": b.node
                 for cap in capabilities.values() for b in cap.branches}
    canonical = json.dumps(selection, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def expected_instances(required: dict | None = None) -> dict:
    """冻结的参数化实例清单：{f"CAP/branch": [实例后缀...]}。"""
    if required is None:
        required = load_required()
    return required.get("instances", {})


_COLLECT_CACHE: dict[str, list[str]] = {}


def _collect_file_nodeids(file_part: str) -> list[str]:
    """收集一个测试文件的全部 nodeid（regen 内按文件缓存）。"""
    if file_part in _COLLECT_CACHE:
        return _COLLECT_CACHE[file_part]
    proc = subprocess.run(
        [str(BACKEND_DIR / ".venv" / "bin" / "python"), "-m", "pytest",
         "--collect-only", "-q", "-p", "no:cacheprovider", file_part],
        cwd=str(BACKEND_DIR), capture_output=True, text=True, timeout=300)
    ids = [line.strip() for line in (proc.stdout or "").splitlines()
           if line.strip().startswith(file_part + "::")]
    _COLLECT_CACHE[file_part] = ids
    return ids


def _collect_param_instances(node: str) -> list[str]:
    """对无 [参数] 的映射节点查询其参数化实例名（regen 时显式运行收集）。"""
    file_part, _, func = node.partition("::")
    suffixes = []
    for line in _collect_file_nodeids(file_part):
        m = re.match(r"^.+::(.+?)\[(.+)\]$", line)
        if m and m.group(1) == func:
            suffixes.append(m.group(2))
    return sorted(set(suffixes))


def snapshot_from_capabilities(capabilities: dict) -> dict:
    """从代码映射生成快照结构（仅供 regen CLI 使用，测试/校验不得调用）。

    无 [参数] 的映射节点若实际是参数化用例，将其实例清单一并冻结（F09）：
    聚合时逐实例核对，漏一格即 MISSING。
    """
    requirements = {}
    instances = {}
    for cid, cap in capabilities.items():
        requirements[cid] = {
            "group": cap.group,
            "source": cap.source,
            "branches": {b.branch_id: b.node for b in cap.branches},
            "requirements": {b.branch_id: b.requirement for b in cap.branches},
            "layer2Only": {lid: reason for lid, reason in cap.layer2_only},
            "blocker": cap.blocker,
        }
        for b in cap.branches:
            if "[" not in b.node:
                suffixes = _collect_param_instances(b.node)
                if suffixes:
                    instances[f"{cid}/{b.branch_id}"] = suffixes
    return {"caps": len(requirements), "frozenAt": "regen",
            "requirements": requirements, "instances": instances}


def diff_vs_capabilities(required: dict, capabilities: dict) -> list[str]:
    """冻结集 vs 代码映射 的差异（validate 用；返回可读问题列表）。"""
    problems = []
    req = required["requirements"]
    for cid in sorted(set(req) - set(capabilities)):
        problems.append(f"缺少必需能力：{cid}")
    for cid in sorted(set(capabilities) - set(req)):
        problems.append(f"超出冻结需求集的能力（须先 regen 冻结集）：{cid}")
    for cid in sorted(set(req) & set(capabilities)):
        want = req[cid]
        got = capabilities[cid]
        got_branches = {b.branch_id: b.node for b in got.branches}
        got_reqs = {b.branch_id: b.requirement for b in got.branches}
        for bid in sorted(set(want["branches"]) - set(got_branches)):
            problems.append(f"{cid}/{bid} 缺少必需分支")
        for bid in sorted(set(got_branches) - set(want["branches"])):
            problems.append(f"{cid}/{bid} 超出冻结需求集的分支（须先 regen）")
        for bid in sorted(set(want["branches"]) & set(got_branches)):
            if got_branches[bid] != want["branches"][bid]:
                problems.append(
                    f"{cid}/{bid} 节点与必需检查点不符：要求 {want['branches'][bid]}，实际 {got_branches[bid]}")
            if not got_reqs.get(bid):
                problems.append(f"{cid}/{bid} 空断言说明")
            elif got_reqs[bid] != want.get("requirements", {}).get(bid):
                problems.append(f"{cid}/{bid} 断言说明与冻结集不符（擅自替换须先 regen）")
        got_l2 = dict(got.layer2_only)
        for lid in sorted(set(want["layer2Only"]) - set(got_l2)):
            problems.append(f"{cid}/{lid} 缺少已登记 layer2Only 项")
        if got.blocker != (want.get("blocker") or ""):
            problems.append(f"{cid} 受阻项登记与冻结集不符（{'擅自新增受阻' if got.blocker else '受阻登记被移除/修改'}须先 regen）")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] != "regen":
        print(__doc__, file=sys.stderr)
        return 2
    sys.path.insert(0, str(HERE.parent))
    from lib.l1_capabilities import CAPABILITIES
    old = load_required()["requirements"] if REQUIRED_PATH.exists() else {}
    snap = snapshot_from_capabilities(CAPABILITIES)
    if old:
        old_caps = type("C", (), {})()  # 占位：diff 需要对象态，这里直接字段级对比
        added = {c: set(snap["requirements"][c]["branches"]) - set(old.get(c, {}).get("branches", {}))
                 for c in snap["requirements"]}
        removed = {c: set(old.get(c, {}).get("branches", {})) - set(snap["requirements"][c]["branches"])
                   for c in old}
        added = {c: sorted(v) for c, v in added.items() if v}
        removed = {c: sorted(v) for c, v in removed.items() if v}
        print(f"分支新增：{added or '无'}")
        print(f"分支移除：{removed or '无'}")
    REQUIRED_PATH.write_text(json.dumps(snap, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"已写入冻结需求集：{REQUIRED_PATH}（caps={snap['caps']}, "
          f"branches={sum(len(r['branches']) for r in snap['requirements'].values())}）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
