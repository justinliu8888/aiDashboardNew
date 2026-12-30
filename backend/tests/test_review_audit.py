"""Exercise the audit CLI with isolated evidence, not a live model or browser."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from scripts import audit_component222_assertions as audit


SCRIPT = Path(audit.__file__).resolve()
NODE = "tests/test_contract.py::test_contract"
BATCH = "0123456789abcdef0123456789abcdef"
FOCUS = "terminal-once"


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def reference(path):
    return {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def invoke(root, work):
    return subprocess.run([sys.executable, "-B", str(SCRIPT), "verify", "--root", str(root),
                           "--work", str(work), "--run", str(work / "mutations"),
                           "--review", str(work / "assertion-review.json")],
                          capture_output=True, text=True, timeout=15, check=False)


def test_rejects_original_empty_evidence_claim(tmp_path):
    (tmp_path / "mutations").mkdir()
    write_json(tmp_path / "assertion-review.json", {"approved": True, "weakAssertionsReviewed": True})
    result = invoke(tmp_path, tmp_path)
    assert result.returncode == 1 and "VERIFY FAILED" in result.stdout
    assert "VERIFY OK" not in result.stdout and result.stderr == ""


def make_junit(path, stamp, red, message):
    xml = ET.Element("testsuites")
    suite = ET.SubElement(xml, "testsuite", tests="1", errors="0", skipped="0", failures=str(int(red)))
    props = ET.SubElement(suite, "properties")
    for key, value in stamp.items():
        ET.SubElement(props, "property", name=key, value=value)
    test = ET.SubElement(suite, "testcase", classname="tests.test_contract", name="test_contract")
    if red:
        ET.SubElement(test, "failure", message=message).text = message
    ET.ElementTree(xml).write(path, encoding="utf-8")


@pytest.fixture
def evidence(tmp_path):
    root, work = tmp_path / "project", tmp_path / "work"
    work.mkdir()
    files = {
        "backend/tests/test_contract.py": "def test_contract():\n    assert True\n",
        "backend/scripts/runner.py": "LIMIT = 0\n",
        "backend/gate.sh": "exit 0\n",
        "frontend/probe.cjs": "module.exports = true;\n",
        "backend/app/not_generation.py": "PAGE_SIZE = 1\n",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    scan = work / "scan"
    result = subprocess.run([sys.executable, "-B", str(SCRIPT), "scan", "--root", str(root), "--out", str(scan)],
                            capture_output=True, text=True, timeout=15, check=False)
    assert result.returncode == 0, result.stderr
    current = json.loads((scan / "scan.json").read_text())
    assert {entry["path"] for entry in current["files"]} == files.keys()
    risks = sorted(audit.REQUIRED_RISKS | audit.BROWSER_RISKS.keys())
    inventory = {name: {"risks": risks} if not name.startswith("backend/app/") else
                 {"reason": "Generic pagination only; not used by generation."} for name in files}
    manifest = dict(schemaVersion=1, approved=True, weakAssertionsReviewed=True, batchId=BATCH,
                    sourceDigest=current["sourceDigest"], inventory=inventory, cases={})
    for number, risk in enumerate(risks, start=1):
        folder = work / "mutations" / risk
        folder.mkdir(parents=True)
        mutation = folder / "mutation.json"
        write_json(mutation, dict(source="backend/scripts/runner.py", line=1, before="LIMIT = 0",
                                  after=f"LIMIT = {number}"))
        primary = audit.BROWSER_RISKS.get(risk, set())
        check = min(primary) if primary else "CONTRACT"
        reason = "the exact invariant changed"
        case = dict(node=NODE, failedCheck=check, reason=reason, mutation=reference(mutation))
        manifest["cases"][risk] = case
        for phase in ("baseline", "mutated", "restored"):
            phase_dir = folder / phase
            phase_dir.mkdir()
            red = phase == "mutated"
            stamp = dict(batchId=BATCH, sourceDigest=current["sourceDigest"], risk=risk, phase=phase,
                         mutationDigest=case["mutation"]["sha256"] if red else "none")
            info = dict(exitCode=int(red))
            if primary:
                path = phase_dir / "result.json"
                write_json(path, dict(chrome="142.0.0.0", measurement={"viewport": {"width": 800}},
                                      expected={"rows": [{"label": "row", "value": 1}]}, render={"ok": True},
                                      errors=[], facts={"series": [{"id": "ring"}], "rows": [["row"]]},
                                      hover={"items": [{"text": "row"}]},
                                      checks={k: not (red and k in primary) for k in audit.BROWSER_CHECKS}))
                info["browser"] = reference(path)
                stamp["browserDigest"] = info["browser"]["sha256"]
            path = phase_dir / "results.xml"
            make_junit(path, stamp, red, f"AssertionError: [{check}] {reason}")
            info["junit"] = reference(path)
            case[phase] = info
    return root, work, manifest


def verify_evidence(evidence):
    root, work, manifest = evidence
    write_json(work / "assertion-review.json", manifest)
    return invoke(root, work)


def test_full_matrix_with_real_pytest_junit(evidence):
    root, work, manifest = evidence
    case = manifest["cases"][FOCUS]
    sandbox = work / "execution"
    test = sandbox / "tests/test_contract.py"
    test.parent.mkdir(parents=True)
    runner = sandbox / "scripts/runner.py"
    runner.parent.mkdir()
    test.write_text(
        "from pathlib import Path\n"
        "import json\n"
        "def test_contract(record_testsuite_property):\n"
        "    stamp = json.loads(Path('run.json').read_text())\n"
        "    for key, value in stamp.items():\n"
        "        record_testsuite_property(key, value)\n"
        "    values = {}\n"
        "    exec(Path('scripts/runner.py').read_text(), values)\n"
        f"    assert values['LIMIT'] == 0, '[CONTRACT] {case['reason']}'\n"
    )
    (root / "backend" / NODE.partition("::")[0]).write_bytes(test.read_bytes())
    scan = work / "scan-with-executed-source"
    audit.main(["scan", "--root", str(root), "--out", str(scan)])
    digest = json.loads((scan / "scan.json").read_text())["sourceDigest"]
    manifest["sourceDigest"] = digest
    env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTEST_ADDOPTS": ""}
    change = json.loads((work / "mutations" / FOCUS / case["mutation"]["path"]).read_text())
    healthy = (root / change["source"]).read_text()
    for risk, item in manifest["cases"].items():
        for phase in ("baseline", "mutated", "restored"):
            path = work / "mutations" / risk / phase / "results.xml"
            old = ET.parse(path)
            stamp = {p.get("name"): p.get("value") for p in old.findall(".//property")}
            stamp["sourceDigest"] = digest
            red = phase == "mutated"
            if risk == FOCUS:
                runner.write_text(healthy.replace(change["before"], change["after"], 1) if red else healthy)
                write_json(sandbox / "run.json", stamp)
                result = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                         NODE, f"--junitxml={path}"], cwd=sandbox, env=env,
                                        capture_output=True, text=True, timeout=15, check=False)
                assert result.returncode == int(red), result.stdout + result.stderr
            else:
                make_junit(path, stamp, red, f"AssertionError: [{item['failedCheck']}] {item['reason']}")
            item[phase]["junit"] = reference(path)
    result = verify_evidence(evidence)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.startswith("VERIFY OK:"), result.stdout


@pytest.mark.parametrize(("fault", "message"), [
    ("truthy", "未批准"), ("source", "源码摘要"), ("omitted-file", "源码清单"),
    ("exclusion", "排除项"), ("omitted-risk", "缺少关键风险"), ("bad-hash", "证据摘要"),
    ("batch", "身份不符"), ("phase", "身份不符"), ("zero-tests", "唯一预期节点"),
    ("wrong-node", "唯一预期节点"), ("skip", "跳过"), ("unrelated-failure", "预期断言"),
    ("no-restore", "文件不存在"), ("no-mutation", "单行变异"), ("no-op-input", "字段值"),
    ("browser-empty", "实际测量"), ("wrong-browser-check", "指定检查项"),
    ("cache-browser", "身份不符"), ("traversal", "非法相对路径"), ("symlink", "符号链接"),
])
def test_rejects_corrupt_or_false_green_evidence(evidence, fault, message):
    root, work, manifest = evidence
    risk = "g7-label-clip" if fault in {"browser-empty", "wrong-browser-check", "cache-browser"} else FOCUS
    case = manifest["cases"][risk]
    folder = work / "mutations" / risk
    red = folder / "mutated/results.xml"
    if fault == "truthy":
        manifest["approved"] = "true"
    elif fault == "source":
        (root / "frontend/probe.cjs").write_text("module.exports = false;\n")
    elif fault == "omitted-file":
        del manifest["inventory"]["backend/gate.sh"]
    elif fault == "exclusion":
        manifest["inventory"]["backend/app/not_generation.py"]["reason"] = " "
    elif fault == "omitted-risk":
        del manifest["cases"][risk]
    elif fault == "bad-hash":
        red.write_bytes(red.read_bytes() + b"\n")
    elif fault == "no-restore":
        (folder / "restored/results.xml").unlink()
    elif fault in {"no-mutation", "no-op-input"}:
        path = folder / "mutation.json"
        if fault == "no-mutation":
            mutation = json.loads(path.read_text())
            mutation["after"] = mutation["before"]
        else:
            healthy = folder / "healthy.json"
            write_json(healthy, {"rows": [{"visible": False}]})
            mutation = dict(input=reference(healthy), pointer=["rows", 0, "visible"], replacement=False)
        write_json(path, mutation)
        case["mutation"] = reference(path)
    elif fault == "traversal":
        case["mutated"]["junit"]["path"] = "../restored/results.xml"
    elif fault == "symlink":
        link = red.with_name("linked.xml")
        link.symlink_to(red)
        case["mutated"]["junit"] = reference(link)
    else:
        tree = ET.parse(red)
        suite = tree.getroot()[0]
        test = suite.find("testcase")
        if fault == "batch":
            suite.find("./properties/property[@name='batchId']").set("value", "f" * 32)
        elif fault == "phase":
            suite.find("./properties/property[@name='phase']").set("value", "baseline")
        elif fault == "zero-tests":
            suite.remove(test)
        elif fault == "wrong-node":
            test.set("name", "test_other")
        elif fault == "skip":
            ET.SubElement(test, "skipped")
        elif fault == "unrelated-failure":
            test.find("failure").set("message", "RuntimeError: Chrome failed to launch")
        else:
            path = red.with_name("result.json")
            browser = json.loads(path.read_text())
            if fault == "browser-empty":
                browser["facts"]["series"] = []
            elif fault == "wrong-browser-check":
                browser["checks"]["LABEL_VISIBILITY"] = True
                browser["checks"]["TOOLTIP_EXIT"] = False
            else:
                browser = json.loads((folder / "baseline/result.json").read_text())
            write_json(path, browser)
            case["mutated"]["browser"] = reference(path)
            if fault != "cache-browser":
                suite.find("./properties/property[@name='browserDigest']").set("value", reference(path)["sha256"])
        tree.write(red, encoding="utf-8")
        case["mutated"]["junit"] = reference(red)
    result = verify_evidence(evidence)
    assert result.returncode == 1, result.stdout + result.stderr
    assert message in result.stdout and "VERIFY OK" not in result.stdout and result.stderr == ""
