# -*- coding: utf-8 -*-
"""批次执行编排：隔离服务、逐case驱动子进程、证据落账、attempt追加、实时进度。"""
from __future__ import annotations

import copy
import datetime
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import catalog, model, registry
from .fixtures import fixture_template, fixture_hash
from .server import ServerHandle

REPO_ROOT = Path(__file__).resolve().parents[2]           # 新版后台
FRONTEND_DIR = REPO_ROOT / "frontend"
HERE = Path(__file__).resolve().parent.parent


def now_str() -> str:
    return datetime.datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def default_output_root() -> Path:
    return REPO_ROOT.parent / "智能体设计" / "详细设计" / "09测评章节" / "验收结果"


def output_root() -> Path:
    return Path(os.environ.get("REPORT_EVAL_OUTPUT_ROOT", default_output_root()))


def new_batch_dir(layer: int, mode: str) -> Path:
    root = output_root()
    root.mkdir(parents=True, exist_ok=True)
    serial = f"{int(time.time()) % 100000:05d}"
    d = root / f"level0{layer}_{now_str()}_{serial}"
    d.mkdir(parents=True, exist_ok=False)
    return d


# FX-C01BAR/FX-CUSTOM-M8 为real组合用例的冻结变体（基于FX-CHART/FX-CUSTOM修改，此处固化）。
def fixture_template_variant(fid: str) -> dict:
    if fid == "FX-C01BAR":
        t = fixture_template("FX-CHART")
        t["sections"][0]["type"] = "bar"
        # T05：首系列起点非红（历史#ff5c5c），第二系列固定另一非红
        t["sections"][0]["options"] = {
            "xAxis": {"type": "category", "data": ["甲", "乙", "丙"], "name": "时间"},
            "yAxis": {"type": "value", "name": "温度℃"},
            "series": [
                {"type": "bar", "name": "温度", "data": [3, 0, 7],
                 "itemStyle": {"color": "#7c3aed"}},
                {"type": "bar", "name": "湿度", "data": [90, 91, 92],
                 "itemStyle": {"color": "#178666"}},
            ]}
        return t
    if fid == "FX-CUSTOM-M8":
        t = fixture_template("FX-CUSTOM")
        left = t["sections"][0]["custom"]["items"][0]
        left["type"] = "bar"
        # T05：M8 首系列起点非红；线宽2为线宽增量的冻结起点
        left["options"] = {"xAxis": {"type": "category", "data": ["甲", "乙", "丙"], "name": "时间"},
                           "yAxis": {"type": "value", "name": "负荷"},
                           "series": [{"type": "bar", "name": "左温度", "data": [18, 19, 20],
                                       "lineStyle": {"width": 2, "color": "#7c3aed"}}]}
        note = t["sections"][0]["custom"]["items"][2]
        note["text"]["blocks"][0]["content"] = "第一段：样例原文说明。"
        return t
    return fixture_template(fid)


def fixture_hash_of(fid: str) -> str:
    import hashlib
    blob = json.dumps(fixture_template_variant(fid), ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def write_progress(batch_dir: Path, data: dict) -> None:
    total = data.get("total", 0)
    done = data.get("done", 0)
    passed = data.get("passed", 0)
    failed = data.get("failed", 0)
    lines = [f"# 实时进度 {data.get('batch', '')}", "",
             f"- 状态：{data.get('state', 'running')}", f"- 已出结果 {done}/{total}",
             f"- 通过 {passed} · 失败 {failed}", ""]
    for row in data.get("rows", []):
        lines.append(f"- {row.get('caseId')} → {row.get('status')} ({row.get('durationMs', 0)}ms)")
    (batch_dir / "progress.md").write_text("\n".join(lines), encoding="utf-8")
    html = [
        "<!doctype html><meta charset='utf-8'>",
        "<meta http-equiv='refresh' content='5'>",
        "<title>实时进度</title><h1>实时进度</h1><ul>"]
    for ln in lines[2:]:
        html.append(f"<li>{ln}</li>")
    html.append("</ul>")
    (batch_dir / "实时进度.html").write_text("\n".join(html), encoding="utf-8")



def derive_record_from_attempt(case: dict, att_dir: Path, attempt: str) -> dict:
    """从已落盘attempt目录重建case记录（复判版；不重跑浏览器，证据同一份）。

    T01契约：统一解析新旧格式逐检查保留；exit=0且无任何逐检查/截图证据→缺证，
    不得PASS；驱动级失败（崩溃/预算）不硬塞成业务失败。
    """
    log = att_dir / "命令.log"
    exit_code = 1
    m = re.search(r"exit=(-?\d+)", log.read_text(encoding="utf-8")) if log.exists() else None
    if m:
        exit_code = int(m.group(1))
    raw_checks = None
    for rf in sorted(att_dir.glob("*-results.json")):
        try:
            data = json.loads(rf.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            for key in ("checks", "results"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
        if isinstance(data, list) and data:
            raw_checks = data
            break
    if raw_checks is None and (att_dir / "检查结果.json").exists():
        try:
            data = json.loads((att_dir / "检查结果.json").read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                raw_checks = data
        except json.JSONDecodeError:
            pass
    checks, problems = model.normalize_checks(raw_checks, default_requirement=case["caseId"])
    for prob in problems:
        checks.append(model.missing_evidence("检查解析", "T01", prob))
    has_shots = bool(list(att_dir.glob("screenshots/*.png")) or list(att_dir.glob("*.png")))
    if raw_checks is None:
        if exit_code == 0 and not has_shots:
            checks.append(model.missing_evidence("逐检查证据", "T01/A",
                                                 "exit=0但无逐检查/截图证据——覆盖仍未验证，不得PASS"))
        elif exit_code != 0 and not has_shots:
            checks.append(model.driver_fail_check(case["caseId"], "无逐检查与截图证据", exit_code))
    record = {"caseId": case["caseId"], "attempt": attempt,
              "command": (case.get("driverArgs") or []) and " ".join(map(str, case["driverArgs"])) or case["driverScript"],
              "workDir": case.get("driverScript"), "exitCode": exit_code,
              "durationMs": 0, "status": model.derive_case_status(checks),
              "checks": checks, "evidenceDir": str(att_dir), "driverPayload": None,
              "rederived": True}
    runner_like = BatchRunner.__new__(BatchRunner)
    runner_like.batch_dir = att_dir.parent.parent
    runner_like.validate_screenshots(att_dir, record)
    record["status"] = model.derive_case_status(record["checks"])  # 截图校验后重算
    if checks and raw_checks is not None:
        model.write_json(att_dir / "检查结果.json", checks)
    return record


class BatchRunner:
    def __init__(self, layer: int, mode: str, cases: list[dict], resume_dir: Path | None = None,
                 repeat: int = 1, server_env: dict | None = None):
        self.layer = layer
        self.mode = mode
        self.cases = cases
        self.resume_dir = resume_dir
        self.repeat = max(1, int(repeat))
        self.server_env = dict(server_env or {})
        self.batch_dir = resume_dir or new_batch_dir(layer, mode)
        self.audit_dir = Path(os.environ.get("REPORT_AUDIT", "/tmp")) / f"eval-audit-{self.batch_dir.name}"
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        self.rows: list[dict] = []

    # ------------------------------------------------------------------
    def freeze_inputs(self) -> Path:
        manifest = catalog.build_manifest()
        mhash = catalog.manifest_hash(manifest)
        inputs = {
            "schemaVersion": 1,
            "manifestHash": mhash,
            "planTotals": manifest["planTotals"],
            "cases": self.cases,
            "fixtures": {c["fixtureId"]: fixture_hash_of(c["fixtureId"]) for c in self.cases
                         if c.get("fixtureId")},
            "commandEnv": {"fake": "AGENT_IMPL=fake REPORT_TEST_SUPPORT=1 REPORT_IDENTITY_MODE=demo "
                                    "REPORT_ENV_FILE=<audit>/no.env（无Key）",
                           "real": "AGENT_IMPL=real REPORT_TEST_SUPPORT=0 REPORT_ENV_FILE=<audit>/real.env"
                                   "（工作区既有安全配置，glm-5.3-flash）"},
            "frozenAt": utc_now(),
        }
        p = self.batch_dir / "用例清单.json"
        model.write_json(p, inputs)
        model.write_json(self.batch_dir / "manifest冻结.json",
                         {"manifestHash": mhash, "planTotals": manifest["planTotals"]})
        return p

    # ------------------------------------------------------------------
    def run_case_once(self, case: dict, attempt: str, server: ServerHandle) -> dict:
        case_dir = self.batch_dir / "cases" / case["caseId"]
        att_dir = case_dir / attempt
        att_dir.mkdir(parents=True, exist_ok=True)
        fid = case.get("fixtureId")
        template_file = ""
        if fid:
            template = fixture_template_variant(fid)
            template_file = (att_dir / "夹具.json").resolve()
            model.write_json(template_file, template)
        evidence_dir = att_dir
        legacy = not str(case["driverScript"]).startswith("cases/")
        bound_report_id = ""
        if case.get("needsBoundReport"):
            # bound-preview-parity-driver 需要外部传入已绑定报表（其CLI契约）
            tpl = fixture_template_variant(case["fixtureId"])
            created = server.api("POST", "/api/reports",
                                 {"name": "B17绑定预览夹具", "template": tpl, "owner": "tester"})
            bound_report_id = created["reportId"]
        if legacy:
            # 适配既有驱动：CLI为位置参数（baseUrl[, reportId,] evidenceDir）或子命令式，
            # 占位符在此替换为隔离服务实际地址/证据目录/预置报表ID。
            args = [str(a).replace("{base_url}", server.base_url + "/")
                          .replace("{evidence_dir}", str(Path(evidence_dir).resolve()))
                          .replace("{report_id}", bound_report_id)
                    for a in (case.get("driverArgs") or [])]
            cmd = ["node", str(case["driverScript"])] + args
        else:
            cmd = ["node", str(HERE / case["driverScript"]), "--case", case["caseId"],
                   "--base-url", server.base_url,
                   "--evidence-dir", str(Path(evidence_dir).resolve())]
            if template_file:
                cmd += ["--template-file", str(template_file)]
            # template_file 已为绝对路径：node 子进程 cwd=frontend 也能读取
            if case.get("driverArgs"):
                cmd += case["driverArgs"]
        env = dict(os.environ)
        env["NODE_PATH"] = str(FRONTEND_DIR / "node_modules")
        env["BASE_URL"] = server.base_url + "/"
        env["EVIDENCE_DIR"] = str(evidence_dir)
        env.pop("REPORT_LLM_API_KEY", None)
        t0 = time.time()
        try:
            proc = subprocess.run(cmd, cwd=str(FRONTEND_DIR), env=env, capture_output=True,
                                  text=True, timeout=case.get("timeout", 300))
            stdout, stderr, exit_code = proc.stdout, proc.stderr, proc.returncode
        except subprocess.TimeoutExpired as e:
            stdout = e.stdout or ""
            stderr = (e.stderr or "") + "\n[驱动超时被终止]"
            exit_code = 124
        duration_ms = int((time.time() - t0) * 1000)
        payload = None
        for line in reversed((stdout or "").strip().splitlines()):
            line = line.strip()
            if line.startswith("{") and '"ok"' in line:
                try:
                    payload = json.loads(line)
                    break
                except json.JSONDecodeError:
                    continue
        (att_dir / "命令.log").write_text(
            f"$ {' '.join(cmd)}\n cwd={FRONTEND_DIR}\n exit={exit_code} duration={duration_ms}ms\n"
            f"--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}", encoding="utf-8")
        model.write_json(att_dir / "浏览器日志.json", {"httpErrors": [], "note": "驱动内collect；详见命令.log stderr"})
        # 统一检查解析（T01）：新/旧格式逐检查保留，未知状态/空清单绝不 PASS。
        raw_checks = (payload or {}).get("results")
        if raw_checks is None and payload is not None:
            # 旧驱动stdout单行JSON无results键：逐检查明细在其自落的 *-results.json
            for rf in sorted(att_dir.glob("*-results.json")):
                try:
                    data = json.loads(rf.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    continue
                if isinstance(data, dict):
                    for key in ("checks", "results"):
                        if isinstance(data.get(key), list):
                            data = data[key]
                            break
                if isinstance(data, list) and data:
                    raw_checks = data
                    break
        checks, parse_problems = model.normalize_checks(raw_checks, default_requirement=case["caseId"])
        for prob in parse_problems:
            checks.append(model.missing_evidence("检查解析", "T01", prob))
        if payload is None:
            # 无结构化输出：驱动/环境级失败——非产品业务结论，不得记 BUSINESS_FAIL
            checks.append(model.driver_fail_check(case["caseId"],
                                                  "驱动未输出单行JSON（崩溃/超时/被终止）", exit_code))
        elif not raw_checks and not checks:
            # 退出0也不是业务断言：旧驱动无逐检查证据→覆盖仍未验证
            checks.append(model.missing_evidence("逐检查证据", "T01/A",
                                                 "旧驱动适配仅证明执行成功，无逐检查证据，覆盖仍未验证"))
        if exit_code != 0 and payload is not None:
            # 有结构化输出但退出非0：执行完整性问题，不得整体PASS
            checks.append(dict(checkId="执行退出码", requirementId="T01/A", status="EVIDENCE_MISSING",
                               expected="exit=0", actual=f"exit={exit_code}",
                               reason="退出码非0——执行完整性存疑，不得PASS"))
        checks = model.normalize_checks(checks, default_requirement=case["caseId"])[0]
        record = {
            "caseId": case["caseId"], "attempt": attempt,
            "command": " ".join(cmd), "workDir": str(FRONTEND_DIR),
            "exitCode": exit_code, "durationMs": duration_ms,
            "status": model.derive_case_status(checks),
            "checks": checks,
            "evidenceDir": str(att_dir),
            "driverPayload": payload,
        }
        self.validate_screenshots(att_dir, record)
        # 截图/资源校验可能追加缺证检查——统一重算最终状态（T01）
        record["status"] = model.derive_case_status(record["checks"])
        return record

    def _screenshot_metadata_from_driver(self, att_dir: Path) -> list[dict]:
        """读取驱动落盘的截图索引（含相位/身份元数据）；缺失时仅以文件扫描兜底。"""
        reg = att_dir / "screenshots" / "截图索引.json"
        if reg.exists():
            try:
                data = json.loads(reg.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
            except json.JSONDecodeError:
                pass
        return []

    def validate_screenshots(self, att_dir: Path, record: dict) -> None:
        """扫描attempt截图：文件存在/完整解码/尺寸，合并驱动索引元数据（T09/T08）。"""
        shots_dir = att_dir / "screenshots"
        found = []
        bad = []
        seen = set()
        driver_index = self._screenshot_metadata_from_driver(att_dir)
        by_file = {}
        for m in driver_index:
            f = str(m.get("file") or "")
            f = f[len("screenshots/"):] if f.startswith("screenshots/") else f.split("/")[-1]
            by_file[f] = m

        # R28：解码单一实现——引用 lib/report.decode_png（结构+zlib+行长校验；
        # 不覆盖CRC/IHDR全量/filter合法性，声明见该函数docstring）
        from .report import decode_png as _decode_png

        def _scan_dir(directory: Path, prefix: str) -> None:
            if not directory.is_dir():
                return
            for pp in sorted(directory.glob("*.png")):
                rel = f"{prefix}{pp.name}"
                seen.add(rel)
                meta = by_file.get(pp.name, {})
                data = pp.read_bytes()
                ok, why, (w, h) = _decode_png(data)
                entry = {"file": rel, "bytes": pp.stat().st_size, "width": w, "height": h,
                         "phase": meta.get("phase"), "step": meta.get("step"),
                         "purpose": meta.get("purpose"), "utc": meta.get("utc"),
                         "requestId": meta.get("requestId"), "proposalId": meta.get("proposalId"),
                         "proposalRevision": meta.get("proposalRevision"),
                         "designVersion": meta.get("designVersion"),
                         "targetId": meta.get("targetId"), "reportId": meta.get("reportId"),
                         "attemptId": meta.get("attemptId", record.get("attempt"))}
                if ok and pp.stat().st_size > 200:
                    found.append(entry)
                else:
                    entry["why"] = why
                    bad.append(entry)

        _scan_dir(shots_dir, "screenshots/")
        # 适配旧驱动：终态PNG直接落在attempt根目录（相位限制已登记在case说明）
        _scan_dir(att_dir, "")
        record["screenshots"] = found
        record["screenshotsBad"] = bad
        if bad:
            record["checks"].append(model.missing_evidence(
                "截图有效性", "05§3", f"无效截图：{[b.get('file') + ':' + b.get('why', '') for b in bad]}"))

    # ------------------------------------------------------------------
    def _existing_rows(self) -> list[dict]:
        p = self.batch_dir / "results.jsonl"
        rows = []
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        return rows

    def _start_rep(self) -> int:
        start = 1
        cases_dir = self.batch_dir / "cases"
        if cases_dir.is_dir():
            for d in cases_dir.iterdir():
                for a in d.glob("attempt-*"):
                    try:
                        start = max(start, int(a.name.split("-")[1]) + 1)
                    except (IndexError, ValueError):
                        pass
        return start

    def run(self) -> Path:
        self.freeze_inputs()
        if self.resume_dir:
            self._verify_resume_consistency()
        server = ServerHandle(self.mode, self.audit_dir / f"server-{self.mode}",
                              extra_env=self.server_env)
        server.start()
        try:
            return self._run_with_server(server)
        finally:
            server.stop()   # T11：本轮进程在finally清理

    def _verify_resume_consistency(self) -> None:
        """resume核对原冻结manifest/fixture哈希（T11）：不一致立即拒绝。"""
        manifest_file = self.batch_dir / "manifest冻结.json"
        inputs_file = self.batch_dir / "用例清单.json"
        if not manifest_file.exists() or not inputs_file.exists():
            raise RuntimeError(f"resume 目标批次缺冻结文件：{self.batch_dir}")
        frozen = json.loads(manifest_file.read_text(encoding="utf-8"))
        old_inputs = json.loads(inputs_file.read_text(encoding="utf-8"))
        mhash = catalog.manifest_hash(catalog.build_manifest())
        if frozen.get("manifestHash") != mhash:
            raise RuntimeError("resume 拒绝：计划manifest与原批次冻结hash不一致（应另开新批次）")
        old_fx = old_inputs.get("fixtures") or {}
        new_fx = {c["fixtureId"]: fixture_hash_of(c["fixtureId"]) for c in self.cases if c.get("fixtureId")}
        for fid, h in new_fx.items():
            if old_fx.get(fid) not in (None, h):
                raise RuntimeError(f"resume 拒绝：夹具 {fid} 与原批次冻结hash不一致")

    def _run_with_server(self, server) -> Path:
        mode_probe = server.verify_mode()   # T11：模式核对失败不继续执行依赖例
        meta = {
            "schemaVersion": 1, "layer": self.layer, "mode": self.mode,
            "startedAt": utc_now(), "batch": self.batch_dir.name,
            "selected": len(self.cases), "repeat": self.repeat,
            "commandEnv": ("fake=no.env(无Key) real=real.env(既有安全配置)" if self.mode == "real" else "no.env(无Key)")
                          + (f" serverEnv={self.server_env}" if self.server_env else ""),
            "server": {"baseUrl": server.base_url, "pid": server.pid(),
                       "db": str(server.db_path), "modeProbe": mode_probe},
            "sourceFingerprint": self.fingerprint(),
        }
        rows = self._existing_rows() if self.resume_dir else []
        for rep in range(self._start_rep(), self._start_rep() + self.repeat):
            for case in self.cases:
                attempt = f"attempt-{rep:02d}"
                rec = self.run_case_once(case, attempt, server)
                rec["repeat"] = rep
                rows.append(rec)
                write_progress(self.batch_dir, {
                    "batch": self.batch_dir.name, "state": "running",
                    "total": len(self.cases) * self.repeat,
                    "done": len(rows), "passed": len([r for r in rows if r["status"] == "PASS"]),
                    "failed": len([r for r in rows if r["status"] != "PASS"]),
                    "rows": [{"caseId": r["caseId"], "status": r["status"],
                              "durationMs": r["durationMs"]} for r in rows],
                })
                self.write_batch_json(meta, rows)
        server.stop()
        meta["finishedAt"] = utc_now()
        meta["rows"] = [{"caseId": r["caseId"], "attempt": r["attempt"], "status": r["status"],
                         "exitCode": r["exitCode"], "durationMs": r["durationMs"]} for r in rows]
        summary = self.summarize(rows)
        meta["summary"] = summary
        meta["status"] = "completed"
        self.write_batch_json(meta, rows)
        write_progress(self.batch_dir, {
            "batch": self.batch_dir.name, "state": "done",
            "total": len(rows), "done": len(rows),
            "passed": summary["passed"], "failed": summary["businessFailed"] + summary["unverified"],
            "rows": meta["rows"]})
        return self.batch_dir

    def summarize(self, rows: list[dict]) -> dict:
        """case/attempt/checks 分别分账（T11）；驱动失败单列，不混入业务失败。"""
        statuses = [r["status"] for r in rows]
        check_total = sum(len(r.get("checks") or []) for r in rows)
        check_pass = sum(1 for r in rows for c in (r.get("checks") or []) if c.get("status") == "PASS")
        check_fail = sum(1 for r in rows for c in (r.get("checks") or []) if c.get("status") == "FAIL")
        check_nr = sum(1 for r in rows for c in (r.get("checks") or []) if c.get("status") == "NOT_REACHED")
        check_em = sum(1 for r in rows for c in (r.get("checks") or []) if c.get("status") == "EVIDENCE_MISSING")
        distinct_cases = len({r["caseId"] for r in rows})
        return {
            "selected": distinct_cases, "executed": len(rows), "executedCases": distinct_cases,
            "attempts": len(rows),
            "checks": {"total": check_total, "pass": check_pass, "fail": check_fail,
                       "notReached": check_nr, "evidenceMissing": check_em},
            "passed": statuses.count("PASS"),
            "businessFailed": statuses.count("BUSINESS_FAIL"),
            "driverFailed": statuses.count("DRIVER_FAIL"),
            "evidenceMissing": statuses.count("EVIDENCE_MISSING"),
            "notReached": statuses.count("NOT_REACHED"),
            "unverified": len([x for x in statuses if x not in {"PASS", "BUSINESS_FAIL"}]),
            "note": "selected为去重case数；executed为attempt数；业务失败与驱动失败分列",
        }

    def write_batch_json(self, meta: dict, rows: list[dict]) -> None:
        model.write_json(self.batch_dir / "批次.json", meta)
        with open(self.batch_dir / "results.jsonl", "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def fingerprint(self) -> dict:
        def head(p, n=64):
            try:
                return p.read_text(encoding="utf-8", errors="replace").encode("utf-8")[:n].hex()
            except Exception:
                return ""
        import hashlib
        def fhash(p):
            try:
                return hashlib.sha256(Path(p).read_bytes()).hexdigest()[:16]
            except Exception:
                return ""
        files = [REPO_ROOT / "backend" / "app" / "main.py",
                 REPO_ROOT / "backend" / "app" / "services" / "trial_service.py",
                 REPO_ROOT / "backend" / "app" / "services" / "report_agent.py",
                 REPO_ROOT / "frontend" / "app.js",
                 REPO_ROOT / "frontend" / "report-assistant.js",
                 HERE / "run.py"]
        return {str(p.relative_to(REPO_ROOT)): fhash(p) for p in files}
