#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第一层交付工具（20261220 第二轮任务书 §6.4）。

build：从当批冻结集、正式账本与当前源码位置生成本轮交付——
  02 分支索引（02分支索引.md）+ 能力与分支明细.csv + 新增节点归属.csv。
  只生成本轮文件，不改人工文档；重复执行覆盖本轮产物、保留历史目录。
check：只读独立解析落盘结果，逐项核对 capId、branchId、节点、状态、实际
  位置与完整实例集合；问题列表非空即退出非零。

用法（新版后台根目录）：
  python3 验收测试/lib/l1_delivery.py build --run <批次目录> --out <交付目录> \
      --before <旧冻结集.json>
  python3 验收测试/lib/l1_delivery.py check --run <批次目录> --out <交付目录> \
      --before <旧冻结集.json>
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent          # 新版后台
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
sys.path.insert(0, str(HERE.parent))

from lib.l1_required import load_required, expected_instances  # noqa: E402


def _capab():
    from lib.l1_capabilities import CAPABILITIES
    return CAPABILITIES


def _load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _diff_vs_before(before_path: Path, current_requirements: dict | None = None):
    """与旧冻结集比较：返回 (新增{(cap,branch):node}, 移除, 换绑{(cap,branch):(old,new)})。"""
    before = _load_json(before_path)["requirements"]
    current = current_requirements if current_requirements is not None else \
        _load_json(HERE / "l1_required_checkpoints.json")["requirements"]
    added, removed, rebound = {}, {}, {}
    for cid in set(before) | set(current):
        ob = before.get(cid, {}).get("branches", {})
        nb = current.get(cid, {}).get("branches", {})
        for bid, node in nb.items():
            if bid not in ob:
                added[(cid, bid)] = node
            elif ob[bid] != node:
                rebound[(cid, bid)] = (ob[bid], node)
        for bid, node in ob.items():
            if bid not in nb:
                removed[(cid, bid)] = node
    return added, removed, rebound


def _node_in_source(node: str, backend: Path = BACKEND, frontend: Path = FRONTEND) -> str | None:
    """只读源码定位：pytest 依函数名、Node 依 CAP 唯一前缀。返回缺失原因或 None。"""
    if node.startswith("frontend/"):
        path, _, name = node.partition("::")
        fp = frontend / path.replace("frontend/", "", 1)   # 节点含前缀，勿重复拼接
        if not fp.is_file():
            return f"源文件不存在：{path}"
        want = name.split(":")[0].strip()
        if want not in fp.read_text(encoding="utf-8"):
            return f"测试名前缀不在源文件：{want[:40]}"
        return None
    path, _, func = node.partition("::")
    fp = backend / path
    if not fp.is_file():
        return f"源文件不存在：{path}"
    if "[" in func:
        func = func.split("[")[0]
    if f"def {func}" not in fp.read_text(encoding="utf-8"):
        return f"测试函数不在源文件：{func}"
    return None


def _audit_param_suffixes(batch: Path) -> set:
    """从批次 audit/backend.xml 收集全部参数化实例名（func[后缀]）。"""
    xml = batch / "audit" / "backend.xml"
    names = set()
    if xml.is_file():
        for tc in ET.parse(xml).getroot().iter("testcase"):
            names.add(tc.get("name", ""))
    return names


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------

def build(batch_dir: Path, out_dir: Path, before_path: Path, *,
          caps=None, frozen=None, instances=None, requirements=None,
          backend: Path = BACKEND, frontend: Path = FRONTEND) -> list[str]:
    problems = []
    caps = caps if caps is not None else _capab()
    ledger = _load_json(batch_dir / "覆盖账本.json")
    frozen = frozen if frozen is not None else load_required()
    inst_expect = instances if instances is not None else expected_instances()
    current_req = requirements if requirements is not None else \
        {cid: {"branches": {b.branch_id: b.node for b in cap.branches}}
         for cid, cap in caps.items()}
    added, removed, rebound = _diff_vs_before(before_path, current_req)
    if removed:
        problems.append(f"冻结集存在分支移除（禁止降级取得绿色）：{sorted(removed)[:5]}")
    out_dir.mkdir(parents=True, exist_ok=True)
    rel_batch = os.path.relpath(batch_dir, out_dir)

    # ---- CSV1：能力与分支明细（每分支一行） ----
    csv1 = out_dir / "能力与分支明细.csv"
    with open(csv1, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["CAP", "branchId", "需求依据(requirement)", "生产入口(source)",
                    "测试节点", "本轮实测", "说明", "相对旧冻结集", "证据路径"])
        rows1 = 0
        for cid in sorted(caps):
            cap = caps[cid]
            lrows = {r["branchId"]: r for r in ledger["ledger"][cid]["branches"]}
            for b in cap.branches:
                row = lrows.get(b.branch_id, {})
                tag = "新增分支" if (cid, b.branch_id) in added else \
                    ("换绑节点" if (cid, b.branch_id) in rebound else "")
                w.writerow([cid, b.branch_id, b.requirement, cap.source, b.node,
                            row.get("result", ""), row.get("note", ""), tag,
                            f"{rel_batch}/覆盖账本.json#{cid}/{b.branch_id}"])
                rows1 += 1
    if rows1 != sum(len(c.branches) for c in caps.values()):
        problems.append("明细CSV行数与冻结分支数不符")

    # ---- CSV2：新增节点归属（每个新增/换绑实例一行） ----
    csv2 = out_dir / "新增节点归属.csv"
    kmap = _load_json(batch_dir / "节点映射.json")["kMap"]

    def k_of(nodefile: str) -> str:
        fname = Path(nodefile.split("::")[0]).name
        hits = [k for k, v in kmap.items() if fname in v.get("expectedSources", [])]
        return "+".join(hits)

    with open(csv2, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["新增/换绑测试实例", "类型", "K分类", "CAP/branchId 或支持性归属",
                    "本轮实测", "证据路径"])
        rows2 = 0
        for cid in sorted(caps):
            cap = caps[cid]
            lrows = {r["branchId"]: r for r in ledger["ledger"][cid]["branches"]}
            for b in cap.branches:
                if (cid, b.branch_id) in added or (cid, b.branch_id) in rebound:
                    kind = "新增" if (cid, b.branch_id) in added else "换绑"
                    # 换绑/新增带参数化实例的分支逐实例展开（G04 等既有实例不在此列）
                    suffixes = inst_expect.get(f"{cid}/{b.branch_id}")
                    if suffixes:
                        func = b.node.partition("::")[2].split("[")[0]
                        for suf in suffixes:
                            node = f"{b.node.partition('::')[0]}::{func}[{suf}]"
                            w.writerow([node, kind, k_of(b.node),
                                        f"{cid}/{b.branch_id}：{b.requirement}",
                                        lrows.get(b.branch_id, {}).get("result", ""),
                                        f"{rel_batch}/audit/backend.xml#{func}[{suf}]"])
                            rows2 += 1
                    else:
                        w.writerow([b.node, kind, k_of(b.node),
                                    f"{cid}/{b.branch_id}：{b.requirement}",
                                    lrows.get(b.branch_id, {}).get("result", ""),
                                    f"{rel_batch}/覆盖账本.json#{cid}/{b.branch_id}"])
                        rows2 += 1
    expect_rows2 = sum(
        len(inst_expect.get(f"{key[0]}/{key[1]}")) if inst_expect.get(f"{key[0]}/{key[1]}") else 1
        for key in list(added) + list(rebound))
    if rows2 != expect_rows2:
        problems.append(f"归属CSV行数({rows2})≠新增/换绑展开({expect_rows2})")

    # ---- 02 分支索引（生成物，不改人工文档） ----
    index = out_dir / "02分支索引.md"
    lines = ["# 02 分支索引（本轮生成物；逐 CAP×分支，来源=当批冻结集+正式账本）", ""]
    groups = {}
    for cid, cap in caps.items():
        groups.setdefault(cap.group, []).append(cid)
    for g in sorted(groups):
        g_branches = sum(len(caps[c].branches) for c in groups[g])
        lines.append(f"## {g} 组（{len(groups[g])} 项能力 / {g_branches} 条分支）")
        lines.append("")
        for cid in sorted(groups[g]):
            cap = caps[cid]
            status = ledger["ledger"][cid]["status"]
            lines.append(f"- **{cid}**（{cap.source}）—— {status}"
                         + (f"；受阻：{cap.blocker}" if cap.blocker else ""))
            for b in cap.branches:
                row = next((r for r in ledger["ledger"][cid]["branches"]
                            if r["branchId"] == b.branch_id), {})
                lines.append(f"  - `{cid}/{b.branch_id}` → {b.node}｜{row.get('result','')}"
                             f"｜{b.requirement}")
        lines.append("")
    index.write_text("\n".join(lines), encoding="utf-8")
    return problems


# ---------------------------------------------------------------------------
# check（只读）
# ---------------------------------------------------------------------------

def check(batch_dir: Path, out_dir: Path, before_path: Path, *,
          caps=None, frozen=None, instances=None, requirements=None,
          backend: Path = BACKEND, frontend: Path = FRONTEND) -> list[str]:
    problems = []
    caps = caps if caps is not None else _capab()
    ledger = _load_json(batch_dir / "覆盖账本.json")
    frozen = frozen if frozen is not None else load_required()
    inst_expect = instances if instances is not None else expected_instances()
    current_req = requirements if requirements is not None else \
        {cid: {"branches": {b.branch_id: b.node for b in cap.branches}}
         for cid, cap in caps.items()}
    added, removed, rebound = _diff_vs_before(before_path, current_req)
    if removed:
        problems.append(f"冻结集存在分支移除：{sorted(removed)[:3]}")
    rel_batch = os.path.relpath(batch_dir, out_dir)

    def node_ok(row, key):
        caps_map = caps
        node = caps_map[key[0]].branches
        return any(b.branch_id == key[1] and b.node == row["node"] for b in node)

    # ---- 1) 账本 vs 冻结集：每分支逐项核对 ----
    for cid, cap in caps.items():
        lrows = {r["branchId"]: r for r in ledger["ledger"][cid]["branches"]}
        want = frozen["requirements"][cid]["branches"]
        if set(lrows) != set(want):
            problems.append(f"{cid} 账本分支集合与冻结集不一致：{set(lrows) ^ set(want)}")
            continue
        for bid, node in want.items():
            row = lrows[bid]
            if row["node"] != node:
                problems.append(f"{cid}/{bid} 节点与冻结集不符：{row['node']!r}")
            if row["result"] not in ("PASS",):
                problems.append(f"{cid}/{bid} 非 PASS：{row['result']} {row.get('note','')[:40]}")
            reason = _node_in_source(node, backend=backend, frontend=frontend)
            if reason:
                problems.append(f"{cid}/{bid} {reason}")

    # ---- 2) CSV1：逐行核对（集合相等、无重复、证据路径可解析） ----
    csv1 = out_dir / "能力与分支明细.csv"
    if not csv1.is_file():
        problems.append("缺 能力与分支明细.csv")
    else:
        with open(csv1, encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        seen = set()
        expect_keys = {(cid, b.branch_id) for cid, c in caps.items() for b in c.branches}
        for r in rows:
            key = (r["CAP"], r["branchId"])
            if key in seen:
                problems.append(f"明细CSV重复行：{key}")
            seen.add(key)
            if key not in expect_keys:
                problems.append(f"明细CSV多余/错CAP行：{key}")
                continue
            if r["测试节点"] != dict((b.branch_id, b.node) for b in caps[key[0]].branches)[key[1]]:
                problems.append(f"明细CSV节点与冻结集不符：{key}")
            if r["本轮实测"] != "PASS":
                problems.append(f"明细CSV非 PASS：{key} → {r['本轮实测']}")
            # 三次复审 §6.2：证据文件必须在**指定批次**内，且 # 键定位真实记录
            ev_spec = r["证据路径"]
            ev_path, _, ev_key = ev_spec.partition("#")
            ev = (out_dir / ev_path).resolve()
            ev_file = Path(ev_spec.partition("#")[0])
            ev_name = ev_file.name
            if not ev.is_file():
                problems.append(f"明细CSV证据路径不可解析：{ev_spec}")
            elif ev != (batch_dir / ev_name).resolve():
                problems.append(f"明细CSV证据文件不在指定批次内：{ev_path}")
            elif ev_key and ev_name == "覆盖账本.json":
                ledger_row = ledger["ledger"].get(key[0], {}).get("branches", [])
                if not any(row["branchId"] == key[1] and row["result"] == "PASS"
                           and node_ok(row, key) for row in ledger_row):
                    problems.append(f"明细CSV证据键未定位到真实 PASS 记录：{ev_spec}")
        if seen != expect_keys:
            missing = expect_keys - seen
            problems.append(f"明细CSV缺 {len(missing)} 分支（前3：{sorted(missing)[:3]}）")
        if len(rows) != sum(len(c.branches) for c in caps.values()):
            problems.append("明细CSV行数≠冻结分支数（避免非唯一映射重复统计）")

    # ---- 3) CSV2：新增/换绑逐实例核对 + 源码定位 ----
    csv2 = out_dir / "新增节点归属.csv"
    if not csv2.is_file():
        problems.append("缺 新增节点归属.csv")
    else:
        with open(csv2, encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        # 参数化展开行数：带冻结实例的分支按实例数展开
        expect = sum(
            len(inst_expect.get(f"{key[0]}/{key[1]}")) if inst_expect.get(f"{key[0]}/{key[1]}") else 1
            for key in list(added) + list(rebound))
        # 参数化展开行按分支聚合核对
        branch_keys = []
        for r in rows:
            m = r["CAP/branchId 或支持性归属"].split("：")[0]
            if "/" in m:
                branch_keys.append(tuple(m.split("/", 1)))
        if len(rows) != expect:
            problems.append(f"归属CSV行数({len(rows)})≠新增/换绑展开({expect})")
        if set(branch_keys) != set(added) | set(rebound):
            problems.append("归属CSV的 CAP/branch 集合与差异表不一致")
        for r in rows:
            node = r["新增/换绑测试实例"]
            reason = _node_in_source(node, backend=backend, frontend=frontend)
            # pytest 实例行：函数[后缀] 在源文件与 audit 中都要存在
            if not node.startswith("frontend/") and "[" in node:
                func = node.partition("::")[2]
                if f"def {func.split('[')[0]}" not in (backend / node.partition("::")[0]).read_text(encoding="utf-8"):
                    problems.append(f"归属CSV测试定位失败：{node}")
                if func not in _audit_param_suffixes(batch_dir):
                    problems.append(f"归属CSV实例不在当批 audit：{node}")
            elif reason:
                problems.append(f"归属CSV {reason}：{node[:60]}")
            # 三次复审 §6.2：audit 证据键必须定位真实实例记录
            ev_spec = r["证据路径"]
            ev_path, _, ev_key = ev_spec.partition("#")
            if ev_key and ev_path.endswith("audit/backend.xml"):
                if ev_key not in _audit_param_suffixes(batch_dir):
                    problems.append(f"归属CSV证据键未定位到真实实例：{ev_spec}")

    # ---- 4) 02 分支索引：逐 CAP/分支出现且状态一致 ----
    index = out_dir / "02分支索引.md"
    if not index.is_file():
        problems.append("缺 02分支索引.md")
    else:
        text = index.read_text(encoding="utf-8")
        for cid, cap in caps.items():
            if f"**{cid}**" not in text:
                problems.append(f"02分支索引缺 {cid}")
                continue
            status = ledger["ledger"][cid]["status"]
            head = text.split(f"**{cid}**", 1)[1].splitlines()[0]
            if status not in head:
                problems.append(f"02分支索引 {cid} 状态与账本不符：{head[:40]}")

    # ---- 5) 完整实例集合（冻结实例逐个在当批 audit 中） ----
    audit_names = _audit_param_suffixes(batch_dir)
    for key, suffixes in inst_expect.items():
        func = frozen["requirements"][key.split("/")[0]]["branches"][key.split("/")[1]].partition("::")[2]
        missing = [suf for suf in suffixes if f"{func}[{suf}]" not in audit_names]
        if missing:
            problems.append(f"{key} 冻结实例缺 {len(missing)} 格（前3：{missing[:3]}）")
    return problems


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="l1_delivery.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "check"):
        sp = sub.add_parser(name)
        sp.add_argument("--run", required=True)
        sp.add_argument("--out", required=True)
        sp.add_argument("--before", required=True)
    args = ap.parse_args(argv[1:])
    batch, out, before = Path(args.run), Path(args.out), Path(args.before)
    if not (batch / "覆盖账本.json").is_file():
        print(f"非批次目录（缺覆盖账本.json）：{batch}", file=sys.stderr)
        return 3
    if args.cmd == "build":
        problems = build(batch, out, before)
        print(f"build 完成：{out}（问题 {len(problems)}）")
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1 if problems else 0
    problems = check(batch, out, before)
    if problems:
        print(f"check 未通过（{len(problems)} 项）：", file=sys.stderr)
        for p in problems[:20]:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print("check 通过：账本/冻结集/两份CSV/02索引/源码定位/实例集合 逐项一致")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
