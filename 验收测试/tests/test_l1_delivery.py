# -*- coding: utf-8 -*-
"""l1_delivery 生成与核对逻辑的单测（20261220 第二轮任务书 §6.5）。

先在临时小样本上测 build/check 往返，再逐项注入反例：错误相对路径、
错 CAP、漏一分支、错误测试定位、漏一参数实例。全部离线、只读真实源码。
"""
from __future__ import annotations

import json
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import pytest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import l1_delivery  # noqa: E402


# ---------------------------------------------------------------------------
# 小样本装配：2 CAP × 分支（含一个 2 实例参数化分支）
# ---------------------------------------------------------------------------

@dataclass
class _Branch:
    branch_id: str
    node: str
    requirement: str


@dataclass
class _Cap:
    cap_id: str
    group: str
    source: str
    branches: list = field(default_factory=list)
    blocker: str = ""


CAPS = {
    "CAP.T1": _Cap("CAP.T1", "T", "测试源A", [
        _Branch("b1", "tests/test_l1_delivery_sample.py::test_sample_one", "样例一"),
        _Branch("b2", "tests/test_l1_delivery_sample.py::test_sample_matrix", "样例矩阵（2实例）"),
    ]),
    "CAP.T2": _Cap("CAP.T2", "T", "测试源B", [
        _Branch("b1", "tests/test_l1_delivery_sample.py::test_sample_two", "样例二"),
    ]),
}
INSTANCES = {"CAP.T1/b2": ["alpha", "beta"]}
CURRENT_REQ = {cid: {"branches": {b.branch_id: b.node for b in cap.branches}}
               for cid, cap in CAPS.items()}
BEFORE_REQ = {  # 旧冻结集：T1.b1 为换绑，其余缺失（新增）
    "CAP.T1": {"branches": {"b1": "tests/test_l1_delivery_sample.py::test_sample_one_old"}},
}


@pytest.fixture()
def sample(tmp_path, monkeypatch):
    """小样本：源文件、冻结集、批次（账本+audit 实例）与交付目录。"""
    backend = tmp_path / "backend"
    (backend / "tests").mkdir(parents=True)
    src = backend / "tests" / "test_l1_delivery_sample.py"
    src.write_text(
        "def test_sample_one():\n    assert True\n\n\n"
        "def test_sample_one_old():\n    assert True\n\n\n"
        "def test_sample_matrix():\n    assert True\n\n\n"
        "def test_sample_two():\n    assert True\n", encoding="utf-8")

    out = tmp_path / "交付"
    out.mkdir()

    def _write_frozen(path: Path, requirements):
        path.write_text(json.dumps({
            "caps": len(requirements), "frozenAt": "sample",
            "requirements": {cid: {**req, "layer2Only": {}, "blocker": ""}
                             for cid, req in requirements.items()},
            "instances": INSTANCES if requirements is CURRENT_REQ else {},
        }, ensure_ascii=False), encoding="utf-8")

    current_frozen = tmp_path / "current-frozen.json"
    _write_frozen(current_frozen, CURRENT_REQ)
    before = tmp_path / "before.json"
    _write_frozen(before, BEFORE_REQ)
    monkeypatch.setattr(l1_delivery, "load_required", lambda: _load_frozen(current_frozen))
    monkeypatch.setattr(l1_delivery, "expected_instances", lambda: INSTANCES)

    batch = tmp_path / "batch"
    (batch / "audit").mkdir(parents=True)
    # audit：两个普通节点 + 两个参数化实例
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", {"name": "s", "tests": "4"})
    for name in ("test_sample_one", "test_sample_matrix[alpha]", "test_sample_matrix[beta]",
                 "test_sample_two"):
        ET.SubElement(suite, "testcase", {"classname": "tests.test_l1_delivery_sample",
                                          "name": name})
    ET.ElementTree(root).write(batch / "audit" / "backend.xml", encoding="utf-8")
    ledger = {"summary": {"caps": 2}, "branchTotal": 3, "branchPass": 3,
              "branchFail": 0, "branchSkip": 0, "branchMissing": 0,
              "ledger": {
                  "CAP.T1": {"group": "T", "source": "测试源A", "blocker": "",
                             "layer2Only": [], "status": "完整",
                             "branches": [
                                 {"branchId": "b1", "node": CURRENT_REQ["CAP.T1"]["branches"]["b1"],
                                  "requirement": "样例一", "result": "PASS", "note": ""},
                                 {"branchId": "b2", "node": CURRENT_REQ["CAP.T1"]["branches"]["b2"],
                                  "requirement": "样例矩阵（2实例）", "result": "PASS", "note": ""}]},
                  "CAP.T2": {"group": "T", "source": "测试源B", "blocker": "",
                             "layer2Only": [], "status": "完整",
                             "branches": [
                                 {"branchId": "b1", "node": CURRENT_REQ["CAP.T2"]["branches"]["b1"],
                                  "requirement": "样例二", "result": "PASS", "note": ""}]}}}
    (batch / "覆盖账本.json").write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
    (batch / "节点映射.json").write_text(json.dumps(
        {"kMap": {"L1.K99": {"expectedSources": ["test_l1_delivery_sample.py"]}}}), encoding="utf-8")
    return {"backend": backend, "out": out, "batch": batch, "before": before,
            "current_frozen": current_frozen}


def _load_frozen(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _build_and_check(s, expect_problems=0):
    problems = l1_delivery.build(s["batch"], s["out"], s["before"], caps=CAPS,
                                 frozen=_load_frozen(s["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=s["backend"])
    assert problems == [], f"build 问题：{problems}"
    problems = l1_delivery.check(s["batch"], s["out"], s["before"], caps=CAPS,
                                 frozen=_load_frozen(s["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=s["backend"])
    assert len(problems) == expect_problems, f"check 问题：{problems}"
    return problems


def test_build_check_roundtrip_small_sample(sample):
    """小样本往返：build 生成三件交付物；check 逐项一致零问题。"""
    _build_and_check(sample)
    assert (sample["out"] / "能力与分支明细.csv").is_file()
    assert (sample["out"] / "新增节点归属.csv").is_file()
    assert (sample["out"] / "02分支索引.md").is_file()
    import csv
    rows1 = list(csv.DictReader(open(sample["out"] / "能力与分支明细.csv", encoding="utf-8-sig")))
    assert len(rows1) == 3, "明细CSV=3 分支（每分支一行，无重复统计）"
    tags = {r["CAP"] + "/" + r["branchId"]: r["相对旧冻结集"] for r in rows1}
    assert tags["CAP.T1/b1"] == "换绑节点" and tags["CAP.T1/b2"] == "新增分支"
    rows2 = list(csv.DictReader(open(sample["out"] / "新增节点归属.csv", encoding="utf-8-sig")))
    # 新增 T1/b2（参数化展开 2 实例）+ 新增 T2/b1 + 换绑 T1/b1 = 4 行（逐实例）
    assert len(rows2) == 4, f"归属CSV逐实例行数（实际 {len(rows2)}）"
    assert any("test_sample_matrix[alpha]" in r["新增/换绑测试实例"] for r in rows2)


def test_check_rejects_wrong_evidence_relpath(sample):
    """反例：证据相对路径错误必须被拒。"""
    _build_and_check(sample)
    csv1 = sample["out"] / "能力与分支明细.csv"
    text = csv1.read_text(encoding="utf-8-sig")
    csv1.write_text(text.replace("../batch/覆盖账本.json", "../别处/覆盖账本.json"),
                    encoding="utf-8-sig")
    problems = l1_delivery.check(sample["batch"], sample["out"], sample["before"],
                                 caps=CAPS, frozen=_load_frozen(sample["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=sample["backend"])
    assert any("证据路径不可解析" in p for p in problems), problems


def test_check_rejects_wrong_cap_row(sample):
    """反例：CSV 出现错 CAP/多余行必须被拒。"""
    _build_and_check(sample)
    csv1 = sample["out"] / "能力与分支明细.csv"
    text = csv1.read_text(encoding="utf-8-sig")
    csv1.write_text(text.replace("CAP.T2", "CAP.错"), encoding="utf-8-sig")
    problems = l1_delivery.check(sample["batch"], sample["out"], sample["before"],
                                 caps=CAPS, frozen=_load_frozen(sample["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=sample["backend"])
    assert any("错CAP" in p or "多余" in p for p in problems), problems


def test_check_rejects_missing_branch_row(sample):
    """反例：CSV 漏一分支必须被拒。"""
    _build_and_check(sample)
    csv1 = sample["out"] / "能力与分支明细.csv"
    lines = csv1.read_text(encoding="utf-8-sig").splitlines()
    csv1.write_text("\n".join(l for l in lines if "CAP.T2,b1" not in l),
                    encoding="utf-8-sig")
    problems = l1_delivery.check(sample["batch"], sample["out"], sample["before"],
                                 caps=CAPS, frozen=_load_frozen(sample["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=sample["backend"])
    assert any("缺 1 分支" in p or "行数≠" in p for p in problems), problems


def test_check_rejects_wrong_test_location(sample):
    """反例：归属CSV测试定位错误（函数不在源文件）必须被拒。"""
    _build_and_check(sample)
    csv2 = sample["out"] / "新增节点归属.csv"
    text = csv2.read_text(encoding="utf-8-sig")
    csv2.write_text(text.replace("test_sample_one", "test_sample_不存在"),
                    encoding="utf-8-sig")
    problems = l1_delivery.check(sample["batch"], sample["out"], sample["before"],
                                 caps=CAPS, frozen=_load_frozen(sample["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=sample["backend"])
    assert any("定位失败" in p or "源文件" in p for p in problems), problems


def test_check_rejects_missing_param_instance(sample):
    """反例：audit 少一个参数实例（冻结实例缺格）必须被拒。"""
    _build_and_check(sample)
    xml = sample["batch"] / "audit" / "backend.xml"
    tree = ET.parse(xml)
    root = tree.getroot()
    for tc in list(root.iter("testcase")):
        if tc.get("name") == "test_sample_matrix[beta]":
            tc.getparent().remove(tc) if hasattr(tc, "getparent") else None
    # ElementTree 无 getparent：重建
    suite = root.find("testsuite")
    for tc in list(suite):
        if tc.get("name") == "test_sample_matrix[beta]":
            suite.remove(tc)
    tree.write(xml, encoding="utf-8")
    problems = l1_delivery.check(sample["batch"], sample["out"], sample["before"],
                                 caps=CAPS, frozen=_load_frozen(sample["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=sample["backend"])
    assert any("缺 1 格" in p for p in problems), problems


def test_check_portable_after_move(sample, tmp_path):
    """可移植性：交付目录与批次一起复制到另一位置后 check 仍通过（相对路径同构）。"""
    _build_and_check(sample)
    moved = tmp_path / "moved"
    (moved).mkdir()
    shutil.copytree(sample["out"], moved / "交付")
    shutil.copytree(sample["batch"], moved / "batch")
    problems = l1_delivery.check(moved / "batch", moved / "交付", sample["before"],
                                 caps=CAPS, frozen=_load_frozen(sample["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=sample["backend"])
    assert problems == [], problems


# ---------------------------------------------------------------------------
# 20261220 三次复审 §6.2 反例：索引明细被删但标题保留 / 两条有效节点错换 /
# 只改证据键 / 错指另一批次 / 重复一行掩盖缺失——check 必须拒绝
# ---------------------------------------------------------------------------

def _tamper_csv1(sample, old, new):
    csv1 = sample["out"] / "能力与分支明细.csv"
    text = csv1.read_text(encoding="utf-8-sig")
    assert old in text, f"待篡改片段不存在：{old[:60]}"
    csv1.write_text(text.replace(old, new, 1), encoding="utf-8-sig")


def test_check_rejects_deleted_row_with_header_kept(sample):
    """删一条明细行但保留标题行 → check 必须以缺分支拒绝。"""
    _build_and_check(sample)
    csv1 = sample["out"] / "能力与分支明细.csv"
    lines = csv1.read_text(encoding="utf-8-sig").splitlines()
    kept_header, body = lines[0], lines[1:]
    assert len(body) == 3
    csv1.write_text(kept_header + "\n" + "\n".join(body[:2]) + "\n", encoding="utf-8-sig")
    problems = l1_delivery.check(sample["batch"], sample["out"], sample["before"],
                                 caps=CAPS, frozen=_load_frozen(sample["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=sample["backend"])
    assert any("缺 1 分支" in p for p in problems), problems


def test_check_rejects_two_nodes_swapped(sample):
    """两条有效分支的节点互相错换 → 节点与冻结集不符必须被拒。"""
    _build_and_check(sample)
    csv1 = sample["out"] / "能力与分支明细.csv"
    text = csv1.read_text(encoding="utf-8-sig")
    text = text.replace("tests/test_l1_delivery_sample.py::test_sample_one",
                        "@@TMP@@").replace(
        "tests/test_l1_delivery_sample.py::test_sample_two",
        "tests/test_l1_delivery_sample.py::test_sample_one").replace(
        "@@TMP@@", "tests/test_l1_delivery_sample.py::test_sample_two")
    csv1.write_text(text, encoding="utf-8-sig")
    problems = l1_delivery.check(sample["batch"], sample["out"], sample["before"],
                                 caps=CAPS, frozen=_load_frozen(sample["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=sample["backend"])
    assert sum("节点与冻结集不符" in p for p in problems) >= 2, problems


def test_check_rejects_evidence_key_only_change(sample):
    """只改证据路径的 # 键（记录身份）→ 键必须能定位真实记录，须被拒。"""
    _build_and_check(sample)
    csv2 = sample["out"] / "新增节点归属.csv"
    text = csv2.read_text(encoding="utf-8-sig")
    csv2.write_text(text.replace("#test_sample_matrix[alpha]", "#test_sample_matrix[不存在]"),
                    encoding="utf-8-sig")
    problems = l1_delivery.check(sample["batch"], sample["out"], sample["before"],
                                 caps=CAPS, frozen=_load_frozen(sample["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=sample["backend"])
    # 键只出现在审计 XML 身份核对：实例行键错 → 该实例不在当批 audit
    assert any("证据键未定位到真实实例" in p for p in problems), problems


def test_check_rejects_wrong_batch_evidence(sample, tmp_path):
    """证据路径错指另一批次 → 文件不存在必须被拒。"""
    _build_and_check(sample)
    other_batch = tmp_path / "别的批次"
    other_batch.mkdir()
    (other_batch / "覆盖账本.json").write_text("{}", encoding="utf-8")
    csv1 = sample["out"] / "能力与分支明细.csv"
    text = csv1.read_text(encoding="utf-8-sig")
    csv1.write_text(text.replace("../batch/覆盖账本.json", "../别的批次/覆盖账本.json"),
                    encoding="utf-8-sig")
    # 清理伪装文件让路径不可解析？不——文件存在但不在指定批次 → 必须报"不在指定批次内"
    problems = l1_delivery.check(sample["batch"], sample["out"], sample["before"],
                                 caps=CAPS, frozen=_load_frozen(sample["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=sample["backend"])
    assert any("不在指定批次内" in p for p in problems), problems


def test_check_rejects_duplicate_row_masking_missing(sample):
    """重复一行掩盖另一行缺失：行数减少 + 集合缺失双重拒绝。"""
    _build_and_check(sample)
    csv1 = sample["out"] / "能力与分支明细.csv"
    lines = csv1.read_text(encoding="utf-8-sig").splitlines()
    body = lines[1:]
    # 用第一行复制顶替第三行（总数不变但第二分支缺失+第一分支重复）
    new_body = [body[0], body[1], body[0]]
    csv1.write_text(lines[0] + "\n" + "\n".join(new_body) + "\n", encoding="utf-8-sig")
    problems = l1_delivery.check(sample["batch"], sample["out"], sample["before"],
                                 caps=CAPS, frozen=_load_frozen(sample["current_frozen"]),
                                 instances=INSTANCES, requirements=CURRENT_REQ,
                                 backend=sample["backend"])
    assert any("重复行" in p for p in problems), problems
    assert any("缺 1 分支" in p for p in problems), problems
