#!/usr/bin/env python
"""组件222断言审查。scan 是源码清点，不是断言强度证明。

verify v1 evidence layout (all artifact references are {path, sha256}):
  WORK/assertion-review.json: schemaVersion, approved, weakAssertionsReviewed,
    batchId (unique per collection), sourceDigest, inventory (source path ->
    {reason} for exclusions or {risks: [...]}), cases (risk -> case).
  RUN/<risk>/mutation.json (referenced as case.mutation): either
    {source, line, before, after} (one source line), or {input, pointer, replacement}
    (one existing field in a digest-checked healthy JSON input under the risk dir;
    pointer is an array of keys/indices). No-op mutations are rejected.
  Each case declares node (pytest node ID relative to ROOT/backend), failedCheck,
    reason, and baseline/mutated/restored (each has exitCode, junit and, for browser
    risks, browser, referencing the raw component222 browser probe result).
    Artifacts go under RUN/<risk>/<phase>/. The single-case pytest JUnit suite
    records properties batchId/sourceDigest/risk/phase/mutationDigest using
    record_testsuite_property; mutationDigest is 'none' for baseline/restored.
    A red must be AssertionError: [<failedCheck>] <reason>, not an infra error.

Hashes/IDs correlate evidence from a trusted collector; they are not signatures.
This verifier does not execute mutations or determine the semantics of patches.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

SOURCE_PATTERNS = (
    "backend/tests/**/*.py", "backend/scripts/**/*.py", "backend/**/*.sh",
    "backend/app/**/*.py", "backend/pyproject.toml", "backend/pytest.ini",
    "frontend/**/*.cjs", "frontend/**/*.mjs", "frontend/**/*.js", "frontend/**/*.html",
    "frontend/package*.json", "验收测试/**/*.py", "验收测试/**/*.sh",
)
EXCLUDED_DIRS = {"__pycache__", "node_modules", ".venv", ".git", "vendor", "验收证据"}

# Independent minimum coverage: latest taskbook §2/§3 and prior G7 controls.
REQUIRED_RISKS = frozenset("""
    edit-routing target-isolation invalid-types timeout layout capability
    false-success clarification source-lineage source-value row-identity
    source-ambiguity zero-row explicit-null slot-mapping plan-contract
    review-trace requirement-retention requirement-normalization requirement-omission
    review-stale review-revoke review-noop review-adjudication review-evidence
    repair-atomicity repair-progress repair-budget last-valid terminal-once
    terminal-consistency worker-retry missing-await sse-disconnect replay-matrix
    archive-integrity cli-exit gate-exit gate-lock
""".split())
BROWSER_RISKS = {
    "g7-both-empty": {"OUTER_ROWS", "INNER_ROWS"},
    "g7-inner-empty": {"INNER_ROWS"},
    "g7-zero-label": {"OUTER_ROWS"},
    "g7-inner-static": {"INNER_ROWS"},
    "g7-row-order": {"TABLE_ROWS"},
    "g7-color-order": {"OUTER_COLOR"},
    "g7-center-static": {"CENTER_TOTAL"},
    "g7-right-static": {"RIGHT_TOTAL"},
    "g7-hex-swatch": {"TABLE_SWATCH"},
    "g7-tooltip-residual": {"TOOLTIP_EXIT"},
    "g7-label-clip": {"LABEL_VISIBILITY"},
    "g7-missing-zero-row": {"TABLE_ROWS"},
    "browser-geometry": {"OUTER_GEOMETRY"},
    "browser-table-layout": {"TABLE_STYLE"},
    "browser-title-placeholder": {"RIGHT_TOTAL"},
}
BROWSER_CHECKS = frozenset("""
    RENDER CHART_IDENTITY OUTER_ROWS OUTER_COLOR OUTER_GEOMETRY INNER_ROWS
    INNER_COLOR INNER_GEOMETRY RING_GAP LABEL_CONTENT LABEL_VISIBILITY LABEL_STYLE
    CENTER_TOTAL RIGHT_TOTAL TABLE_ROWS TABLE_SWATCH TABLE_STYLE LAYOUT
    CHROME_SETTINGS NO_DECORATIONS TOOLTIP_DEFAULT TOOLTIP_CONTENT TOOLTIP_EXIT
""".split())


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _hash(path):
    return _sha(path.read_bytes())


def _source_files(root):
    return sorted({p for pattern in SOURCE_PATTERNS for p in root.glob(pattern)
                   if p.is_file() and not EXCLUDED_DIRS.intersection(p.relative_to(root).parts)})


def _source_hashes(root):
    return {p.relative_to(root).as_posix(): _hash(_local(root, p.relative_to(root).as_posix()))
            for p in _source_files(root)}


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()

def _py_checks(path):
    """AST 提取断言、测试函数、set 操作、except 块。"""
    try: tree = ast.parse(Path(path).read_text(), filename=str(path))
    except SyntaxError: return {}
    checks = {"asserts": 0, "functions": 0, "params": 0, "returns": 0,
              "excepts": 0, "sets": 0, "bare_excepts": 0, "empty_asserts": 0,
              "or_asserts": 0, "skips": 0, "xfails": 0}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            checks["asserts"] += 1
            if isinstance(node.test, ast.BoolOp) and isinstance(node.test.op, ast.Or):
                checks["or_asserts"] += 1
            if isinstance(node.test, ast.Constant) and node.test.value is True:
                checks["empty_asserts"] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_"):
                checks["functions"] += 1
                checks["params"] += len([a for a in node.args.args if a.arg not in ("self",)])
        elif isinstance(node, ast.Return):
            checks["returns"] += 1
        elif isinstance(node, ast.ExceptHandler):
            checks["excepts"] += 1
            if node.type is None:
                checks["bare_excepts"] += 1
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in ("add", "update"):
                checks["sets"] += 1
    return checks

def cmd_scan(args):
    root = Path(args.root)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    hashes = _source_hashes(root.resolve())
    results = {"files": [], "totalChecks": 0, "totalFunctions": 0, "totalFiles": len(hashes),
               "sourceDigest": _sha(_canonical(hashes))}
    for rel, digest in hashes.items():
        fp = root / rel
        entry = {"path": rel, "sha256": digest}
        if fp.suffix == ".py":
            entry.update(_py_checks(fp))
            results["totalChecks"] += entry.get("asserts", 0)
            results["totalFunctions"] += entry.get("functions", 0)
        files_entry = {**entry, "type": fp.suffix.lstrip(".")}
        results["files"].append(files_entry)
    (out / "scan.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
    (out / "scan.tsv").write_text("\n".join(
        f"{f['path']}\t{f.get('asserts',0)}\t{f.get('functions',0)}" for f in results["files"]))
    print(f"SCAN: {results['totalFiles']} files, {results['totalChecks']} asserts, "
          f"{results['totalFunctions']} test functions → {out}")

def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _local(base, relative):
    _require(isinstance(relative, str) and all(part not in {"", ".", ".."}
             for part in relative.split("/")), f"非法相对路径: {relative!r}")
    path = base
    for part in relative.split("/"):
        path /= part
        _require(not path.is_symlink(), f"不接受符号链接: {path}")
    return path


def _read(path):
    _require(path.is_file(), f"文件不存在: {path}")
    data = path.read_bytes()
    _require(bool(data), f"文件为空: {path}")
    return data


def _unique_object(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs), "JSON 包含重复键")
    return obj


def _json(data):
    def bad_constant(name):
        raise ValueError(f"非法 JSON 常量: {name}")

    return json.loads(data, object_pairs_hook=_unique_object, parse_constant=bad_constant)


def _artifact(base, ref):
    data = _read(_local(base, ref["path"]))
    _require(_sha(data) == ref["sha256"], f"证据摘要不符: {ref['path']}")
    return data


def _mutation(root, folder, sources, ref):
    data = _artifact(folder, ref)
    edit = _json(data)
    if set(edit) == {"source", "line", "before", "after"}:
        path = edit["source"]
        _require(path in sources, "变异文件不在本轮纳入的源码清单中")
        index = edit["line"]
        before, after = edit["before"], edit["after"]
        lines = _read(_local(root, path)).decode().splitlines()
        _require(type(index) is int and 1 <= index <= len(lines) and lines[index - 1] == before,
                 "变异锚点与当前源码不符")
        _require(isinstance(after, str) and '\n' not in after and '\r' not in after and before != after,
                 "必须是非空效应的单行变异")
    else:
        _require(set(edit) == {"input", "pointer", "replacement"}, "不支持的单故障描述")
        value = _json(_artifact(folder, edit["input"]))
        pointer = edit["pointer"]
        _require(isinstance(pointer, list) and pointer, "变异需要唯一的现有字段路径")
        for part in pointer:
            _require((isinstance(value, dict) and isinstance(part, str)) or
                     (isinstance(value, list) and type(part) is int and part >= 0), "非法变异字段路径")
            value = value[part]
        _require(_canonical(value) != _canonical(edit["replacement"]), "变异没有改变字段值")
    semantic_edit = edit if "source" in edit else {**edit, "input": edit["input"]["sha256"]}
    return _sha(data), _sha(_canonical(semantic_edit))


def _node_parts(root, included, node):
    file, sep, target = node.partition("::")
    _require(sep and file.startswith("tests/") and file.endswith(".py") and
             f"backend/{file}" in included, f"节点不在本轮纳入的测试源码中: {node}")
    name, bracket, parameter = target.partition("[")
    *classes, function = name.split("::")
    _require(function.startswith("test_") and all(p.isidentifier() for p in [*classes, function])
             and (not bracket or parameter.endswith("]")), f"非法 pytest 节点: {node}")
    body = ast.parse(_read(_local(root, f"backend/{file}"))).body
    for cls in classes:
        match = next((n for n in body if isinstance(n, ast.ClassDef) and n.name == cls), None)
        _require(match is not None, f"当前源码无此测试类: {node}")
        body = match.body
    _require(any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function for n in body),
             f"当前源码无此测试节点: {node}")
    return ".".join([file[:-3].replace("/", "."), *classes]), function + bracket + parameter


def _junit(data, identity, node, red, expected):
    xml = ET.fromstring(data)
    suite = xml if xml.tag == "testsuite" else None
    if xml.tag == "testsuites" and len(xml) == 1 and xml[0].tag == "testsuite":
        suite = xml[0]
    _require(suite is not None, "JUnit 必须包含唯一套件")
    properties = [(p.get("name"), p.get("value")) for p in suite.findall("./properties/property")]
    _require(all([value for key, value in properties if key == name] == [expected_value]
                 for name, expected_value in identity.items()), "JUnit 批次/源码/故障/阶段身份不符")
    tests = suite.findall("testcase")
    _require(len(tests) == 1 and len(list(suite.iter("testcase"))) == 1 and
             (tests[0].get("classname"), tests[0].get("name")) == node, "JUnit 未执行唯一预期节点")
    for attr, count in {"tests": 1, "failures": int(red), "errors": 0, "skipped": 0}.items():
        _require(suite.get(attr) == str(count), f"JUnit {attr} 计数不符")
    _require(not list(suite.iter("skipped")) and not list(suite.iter("error")), "JUnit 包含跳过或执行异常")
    failures = list(suite.iter("failure"))
    _require(len(failures) == int(red), "JUnit 结果与阶段不符")
    if red:
        failure = failures[0]
        message = failure.get("message", "").splitlines()
        _require(failure in tests[0] and message and message[0] == expected and
                 expected in (failure.text or ""), "JUnit 红灯未命中预期断言和原因")


def _browser(data, primary, red, secondary):
    result = _json(data)
    _require(re.fullmatch(r"\d+(?:\.\d+){3}", result["chrome"]) and
             result["render"]["ok"] is True and result["errors"] == [], "浏览器渲染未成功或有异常")
    _require(isinstance(result["measurement"], dict) and result["measurement"] and
             isinstance(result["expected"]["rows"], list) and result["expected"]["rows"] and
             isinstance(result["facts"]["series"], list) and result["facts"]["series"] and
             isinstance(result["facts"]["rows"], list) and result["facts"]["rows"] and
             isinstance(result["hover"]["items"], list) and (red or result["hover"]["items"]),
             "浏览器缺少实际测量、数据或交互")
    checks = result["checks"]
    _require(set(checks) >= BROWSER_CHECKS and all(type(v) is bool for v in checks.values()) and
             checks["RENDER"] and checks["CHROME_SETTINGS"], "浏览器缺少必要检查项或前置未通过")
    failed = {key for key, passed in checks.items() if not passed}
    _require(failed == ((primary | secondary) if red else set()), "浏览器未命中指定检查项或有额外失败")
    return result


def _verify_case(root, folder, included, risk, case, identity):
    check, reason = case["failedCheck"], case["reason"]
    _require(isinstance(check, str) and re.fullmatch(r"[A-Za-z0-9_-]+", check) and
             isinstance(reason, str) and reason.strip() == reason and reason and len(reason.splitlines()) == 1,
             "缺少具体断言 ID 和单行预期原因")
    node = _node_parts(root, included, case["node"])
    mutation_digest, semantic_digest = _mutation(root, folder, included, case["mutation"])
    primary = BROWSER_RISKS.get(risk)
    secondary = case.get("secondaryChecks", [])
    _require(isinstance(secondary, list) and set(secondary) <= BROWSER_CHECKS - {"RENDER", "CHROME_SETTINGS"},
             "非法附带浏览器检查项")
    if primary:
        _require(check in primary, "浏览器故障不是规定的目标检查项")
    baseline = None
    for phase in ("baseline", "mutated", "restored"):
        try:
            info = case[phase]
            red = phase == "mutated"
            phase_dir = _local(folder, phase)
            _require(type(info["exitCode"]) is int and info["exitCode"] == int(red), "阶段退出码不符")
            stamp = dict(identity, risk=risk, phase=phase, mutationDigest=mutation_digest if red else "none")
            if primary:
                ref = info["browser"]
                # Browser bytes are bound to the emitted suite, not only to the review file.
                stamp["browserDigest"] = ref["sha256"]
            _junit(_artifact(phase_dir, info["junit"]), stamp, node, red, f"AssertionError: [{check}] {reason}")
            if primary:
                result = _browser(_artifact(phase_dir, ref), primary, red, set(secondary))
                if baseline is None:
                    baseline = result["expected"]
                _require(_canonical(baseline) == _canonical(result["expected"]), "浏览器各阶段预期基准不一致")
        except (ValueError, KeyError, TypeError, OSError, ET.ParseError) as exc:
            raise ValueError(f"{phase}: {exc}") from exc
    return semantic_digest


def _verify(args):
    root, work = Path(args.root).resolve(strict=True), Path(args.work).resolve(strict=True)
    review = _local(work, Path(os.path.abspath(args.review)).relative_to(work).as_posix())
    run = _local(work, Path(os.path.abspath(args.run)).relative_to(work).as_posix())
    _require(run.is_dir() and any(run.iterdir()), "运行目录不存在或没有证据")
    manifest = _json(_read(review))
    _require(type(manifest["schemaVersion"]) is int and manifest["schemaVersion"] == 1 and
             manifest["approved"] is True and manifest["weakAssertionsReviewed"] is True, "未批准的审查清单或版本不符")
    batch = manifest["batchId"]
    _require(isinstance(batch, str) and re.fullmatch(r"[a-f0-9]{32}", batch), "缺少唯一批次标识")
    hashes = _source_hashes(root)
    source_digest = _sha(_canonical(hashes))
    _require(bool(hashes) and manifest["sourceDigest"] == source_digest, "本轮源码摘要不符")
    inventory, cases = manifest["inventory"], manifest["cases"]
    _require(set(inventory) == set(hashes), "源码清单有遗漏或多余文件")
    missing = (REQUIRED_RISKS | BROWSER_RISKS.keys()) - cases.keys()
    _require(not missing, f"缺少关键风险证据: {', '.join(sorted(missing))}")
    included, linked = {}, set()
    for path, entry in inventory.items():
        if set(entry) == {"reason"}:
            _require(isinstance(entry["reason"], str) and entry["reason"].strip(), f"排除项缺少依据: {path}")
        else:
            risks = entry["risks"]
            _require(set(entry) == {"risks"} and isinstance(risks, list) and risks and
                     len(set(risks)) == len(risks) and set(risks) <= cases.keys(), f"无效的风险映射: {path}")
            included[path] = hashes[path]
            linked.update(risks)
    _require(linked == cases.keys(), "存在未关联源码/断言的故障")
    for suffix in (".py", ".js", ".sh"):
        _require(any(path.endswith(suffix) or (suffix == ".js" and path.endswith((".cjs", ".mjs")))
                     for path in included), f"审查范围缺少 {suffix} 路径")
    _require(any(path.startswith("backend/scripts/") for path in included), "审查范围缺少 CLI")
    seen = set()
    for risk, case in cases.items():
        _require(re.fullmatch(r"[a-z][a-z0-9-]*", risk), f"非法风险 ID: {risk}")
        node_file = "backend/" + case["node"].partition("::")[0]
        _require(risk in inventory.get(node_file, {}).get("risks", []), f"{risk}: 节点未关联该风险")
        try:
            digest = _verify_case(root, _local(run, risk), included, risk, case,
                                  dict(batchId=batch, sourceDigest=source_digest))
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise ValueError(f"{risk}: {exc}") from exc
        _require(digest not in seen, f"{risk}: 不得复用同一故障作为独立证据")
        seen.add(digest)
    _require(_source_hashes(root) == hashes, "核验期间源码发生变化")
    return len(cases)


def cmd_verify(args):
    try:
        count = _verify(args)
    except (ValueError, KeyError, IndexError, AttributeError, TypeError, OSError, SyntaxError, ET.ParseError) as exc:
        print(f"VERIFY FAILED: {exc}")
        return 1
    print(f"VERIFY OK: {count} risks")
    return 0

def main(argv=None):
    parser = argparse.ArgumentParser(description="组件222弱断言审查")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan"); s.add_argument("--root", required=True); s.add_argument("--out", required=True)
    v = sub.add_parser("verify"); v.add_argument("--root", required=True)
    v.add_argument("--work", required=True); v.add_argument("--run", required=True)
    v.add_argument("--review", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "scan": cmd_scan(args)
    return cmd_verify(args) if args.cmd == "verify" else 0

if __name__ == "__main__":
    raise SystemExit(main())
