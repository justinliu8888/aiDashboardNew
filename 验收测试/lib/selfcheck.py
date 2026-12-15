# -*- coding: utf-8 -*-
"""selfcheck（T09 修订版）：以真实坏样本挑战真实判分/比较/报告函数，逐样本断言。

不代替业务测试；不把预填布尔喂给聚合器。每种坏样本各自必须被对应真实函数发现。
"""
from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

from . import model, report
from .model import check, not_reached, missing_evidence, derive_case_status, tail_diff_fail_index
from .runner import utc_now, derive_record_from_attempt

SELF_DIR_NAME = "自检与复判"


def _png_bytes(w: int = 320, h: int = 200, corrupt: str | None = None) -> bytes:
    """正确RGB PNG生成（T09）：每行 = filter字节 + 3*w 字节。corrupt注入指定缺陷。"""
    sig = b"\x89PNG\r\n\x1a\n"

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    row = b"\x00" + b"\xff\x00\x00" * w          # RGB: 每行 3*w 字节 + 1 filter
    idat = zlib.compress(row * h)
    blob = sig + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
    if corrupt == "zlib":
        # 破坏IDAT压缩数据区（sig8+IHDR25=33，IDAT长度4+类型4 → 数据从41起）
        blob = blob[:50] + bytes([(blob[50] + 0xFF) % 256]) + blob[51:]
    elif corrupt == "short":
        ihdr_bad = struct.pack(">IIBBBBB", w, h * 2, 8, 2, 0, 0, 0)
        blob = sig + chunk(b"IHDR", ihdr_bad) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
    return blob


def _attempt_checks(kind: str) -> tuple[list[dict], str]:
    """返回（检查清单, 该样本必须产生的用例级状态）。"""
    if kind == "clean_pass":
        return ([check("目标正确", True, "comp-a", "comp-a", "R12"),
                 check("全量数据", True, "128/128", "128/128", "K13")], model.CASE_PASS)
    if kind == "not_reached_only":
        # T01核心反例：仅含NOT_REACHED的非空清单——历史误判PASS，必须为NOT_REACHED
        return ([not_reached("后续Apply", "PV01", "前置失败未点Apply")], model.CASE_NOT_REACHED)
    if kind == "required_not_reached_with_pass":
        return ([check("前置", True, "x", "x", "X"),
                 not_reached("尾项", "M8.O3", "前置未到")], model.CASE_NOT_REACHED)
    if kind == "unknown_status":
        return ([{"checkId": "x", "status": "SKIPPED_OK", "expected": "", "actual": ""}],
                model.CASE_EVIDENCE_MISSING)   # 未知状态不得PASS
    if kind == "zero_checks":
        return ([], model.CASE_NOT_RUN)
    if kind == "biz_fail_first":
        return ([check("业务", False, "一致", "漂移", "K13")], model.CASE_BUSINESS_FAIL)
    if kind == "fail_priority_over_em":
        return ([check("业务", False, "一致", "漂移", "K13"),
                 missing_evidence("截图", "05§3", "采图失败")], model.CASE_BUSINESS_FAIL)
    return ([], model.CASE_NOT_RUN)


def run(output_root: Path) -> Path:
    batch_dir = output_root / SELF_DIR_NAME / f"selfcheck-{utc_now().replace(':', '').replace('-', '')[:15]}"
    batch_dir.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    results: list[dict] = []

    def expect(name: str, cond: bool, detail) -> None:
        results.append({"sample": name, "ok": bool(cond), "detail": str(detail)})
        if not cond:
            problems.append(f"selfcheck {name}: {detail}")

    # ---------- A. derive_case_status 真实函数逐样本挑战 ----------
    for kind in ("clean_pass", "not_reached_only", "required_not_reached_with_pass",
                 "unknown_status", "zero_checks", "biz_fail_first", "fail_priority_over_em"):
        checks, expected = _attempt_checks(kind)
        got = derive_case_status(checks)
        expect(f"derive:{kind}", got == expected, f"期望{expected}实得{got}")

    # ---------- B. tail_diff 真实比较器 ----------
    same = [10.0] * 128
    tail_a = [10.0] * 64 + [99.5] + [20.0 + (i % 7) for i in range(65, 128)]
    tail_b = [10.0] * 64 + [11.0] + [20.0 + (i % 5) for i in range(65, 128)]
    expect("tail:相同返回None", tail_diff_fail_index(same, same) is None, "全等序列")
    d = tail_diff_fail_index(tail_a, tail_b)
    expect("tail:第65点差异被定位", d == 64, f"firstDiff={d}")
    expect("tail:长度不等", tail_diff_fail_index([1], [1, 2]) == 1, "长度差异")
    expect("tail:null≠0", tail_diff_fail_index([None, 1], [0, 1]) == 0, "null与0不得等")
    expect("tail:'1'≠1", tail_diff_fail_index(["1", 1], [1, 1]) == 0, "字符串与数值不混")

    # ---------- C. PNG解码真实函数：逐坏样本 ----------
    att = batch_dir / "cases" / "L2.SELFCHECK.shots" / "attempt-01"
    shots_dir = att / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    (shots_dir / "good.png").write_bytes(_png_bytes(320, 200))
    (shots_dir / "corrupt-zlib.png").write_bytes(_png_bytes(320, 200, corrupt="zlib"))
    (shots_dir / "short-pixels.png").write_bytes(_png_bytes(320, 200, corrupt="short"))
    (shots_dir / "tiny.png").write_bytes(_png_bytes(1, 1))
    (att / "命令.log").write_text("$ selfcheck\n exit=0 duration=1ms\n", encoding="utf-8")
    model.write_json(att / "检查结果.json", [check("自检", True, "x", "x", "selfcheck")])
    for fname, must_fail in (("good.png", False), ("corrupt-zlib.png", True),
                             ("short-pixels.png", True)):
        ok, why, (w, h) = report.decode_png((shots_dir / fname).read_bytes())
        expect(f"png:{fname}", ok != must_fail,
               f"解码ok={ok} why={why}（期望{'通过' if not must_fail else '拒绝'}）")
    # tiny合法PNG由runner的文件尺寸门槛拒收（decode本身合法）
    ok, why, (w, h) = report.decode_png((shots_dir / "tiny.png").read_bytes())
    expect("png:tiny解码合法", ok and (w, h) == (1, 1), f"ok={ok} why={why}")
    from lib.runner import BatchRunner
    runner_like = BatchRunner.__new__(BatchRunner)
    runner_like.batch_dir = batch_dir
    rec_tiny = {"caseId": "L2.SELFCHECK.shots", "attempt": "attempt-01", "checks": [],
                "status": model.CASE_PASS, "exitCode": 0, "command": "selfcheck", "workDir": ""}
    runner_like.validate_screenshots(att, rec_tiny)
    bad_names = [b["file"] for b in rec_tiny.get("screenshotsBad", [])]
    expect("runner:tiny被尺寸门槛拒收", any("tiny.png" in n for n in bad_names), f"bad={bad_names}")
    good_names = [g["file"] for g in rec_tiny.get("screenshots", [])]
    expect("runner:good被接受", any("good.png" in n for n in good_names), f"good={good_names}")

    # ---------- D. check_assets 真实调用（坏截图/缺详情页/坏相对链接逐项发现） ----------
    rec_all = {"caseId": "L2.SELFCHECK.shots", "attempt": "attempt-01", "status": "PASS",
               "workDir": "", "command": "selfcheck",
               "checks": [check("自检", True, "x", "x", "selfcheck")],
               "screenshots": [{"file": f"screenshots/{n}"} for n in
                               ("good.png", "corrupt-zlib.png", "short-pixels.png", "tiny.png")]}
    (batch_dir / "results.jsonl").write_text(json.dumps(rec_all, ensure_ascii=False) + "\n", encoding="utf-8")
    probs = report.check_assets(batch_dir)
    joined = "；".join(probs)
    for fname in ("corrupt-zlib.png", "short-pixels.png"):
        expect(f"checkassets发现:{fname}", fname in joined, f"问题清单={joined[:220]}")
    expect("checkassets不冤枉good/tiny", "good.png" not in joined and "tiny.png" not in joined,
           f"问题清单={joined[:220]}")
    expect("checkassets发现缺详情页", "查看详情.html" in joined, f"问题清单={joined[:220]}")
    # 相对链接：写详情页（一个好链接+一个坏链接）
    case_dir = batch_dir / "cases" / "L2.SELFCHECK.shots"
    detail = case_dir / "查看详情.html"
    detail.write_text("<html><body><img class='shot' src='attempt-01/screenshots/good.png'>"
                      "<a href='attempt-01/命令.log'>log</a>"
                      "<img src='attempt-01/screenshots/missing.png'></body></html>", encoding="utf-8")
    probs2 = report.check_assets(batch_dir)
    joined2 = "；".join(probs2)
    expect("checkassets发现坏相对链接", "missing.png" in joined2, f"清单={joined2[:220]}")
    expect("checkassets好链接不报", "good.png" not in joined2.replace("missing.png", ""), f"清单={joined2[:220]}")

    # ---------- E. rederive 新旧格式（真实 derive_record_from_attempt） ----------
    case = {"caseId": "L2.SELFCHECK.rederive", "fixtureId": None,
            "driverScript": "cases/quick.cjs", "driverArgs": []}
    att_new = batch_dir / "cases" / "L2.SELFCHECK.rederive" / "attempt-new"
    att_new.mkdir(parents=True, exist_ok=True)
    (att_new / "命令.log").write_text("$ x\n exit=0 duration=5ms\n", encoding="utf-8")
    model.write_json(att_new / "检查结果.json", [check("新格式项", True, "期望A", "实际A", "R12")])
    rec_new = derive_record_from_attempt(case, att_new, "attempt-new")
    expect("rederive:新格式逐检查保留",
           len(rec_new["checks"]) == 1 and rec_new["checks"][0]["checkId"] == "新格式项"
           and rec_new["checks"][0]["status"] == "PASS",
           json.dumps(rec_new["checks"], ensure_ascii=False)[:160])
    att_old = batch_dir / "cases" / "L2.SELFCHECK.rederive" / "attempt-old"
    att_old.mkdir(parents=True, exist_ok=True)
    (att_old / "命令.log").write_text("$ x\n exit=0 duration=5ms\n", encoding="utf-8")
    (att_old / "旧驱动-results.json").write_text(json.dumps(
        {"ok": True, "checks": [{"name": "旧格式项", "ok": True, "detail": "细节"}]}, ensure_ascii=False),
        encoding="utf-8")
    rec_old = derive_record_from_attempt(case, att_old, "attempt-old")
    expect("rederive:旧格式name/ok映射",
           len(rec_old["checks"]) == 1 and rec_old["checks"][0]["checkId"] == "旧格式项"
           and rec_old["checks"][0]["status"] == "PASS",
           json.dumps(rec_old["checks"], ensure_ascii=False)[:160])
    att_none = batch_dir / "cases" / "L2.SELFCHECK.rederive" / "attempt-none"
    att_none.mkdir(parents=True, exist_ok=True)
    (att_none / "命令.log").write_text("$ x\n exit=0 duration=5ms\n", encoding="utf-8")
    rec_none = derive_record_from_attempt(case, att_none, "attempt-none")
    expect("rederive:exit0无证据不得PASS", rec_none["status"] != model.CASE_PASS,
           f"status={rec_none['status']}")

    # ---------- F. 全NOT_REACHED / 非0退出检查阻止PASS ----------
    expect("derive:全NOT_REACHED", derive_case_status(
        [not_reached("a", "r", "w"), not_reached("b", "r", "w")]) == model.CASE_NOT_REACHED, "必需未到达")
    mixed = [check("a", True, "1", "1", "r"),
             {"checkId": "exit", "status": "EVIDENCE_MISSING", "expected": "exit=0", "actual": "exit=1"}]
    expect("derive:非0退出检查阻止PASS", derive_case_status(mixed) == model.CASE_EVIDENCE_MISSING,
           "退出完整性问题不得PASS")

    model.write_json(batch_dir / "selfcheck.json", {"results": results, "problems": problems})
    model.write_json(batch_dir / "批次.json", {
        "batch": batch_dir.name, "layer": 0, "mode": "selfcheck",
        "startedAt": utc_now(), "status": "completed" if not problems else "failed",
        "summary": {"selected": len(results), "executed": len(results),
                    "passed": len([r for r in results if r.get("ok")]),
                    "failed": len(problems), "unverified": 0, "notReached": 0},
        "note": "自检批：真实坏样本挑战真实函数，显式标注，不混入正式实测结果"})
    md = ["# selfcheck 结果", ""] + [f"- {r}" for r in results] + \
        (["", "## 问题"] + [f"- {p}" for p in problems] if problems else ["", "全部通过"])
    (batch_dir / "selfcheck.md").write_text("\n".join(md), encoding="utf-8")
    if problems:
        raise AssertionError("；".join(problems))
    return batch_dir
