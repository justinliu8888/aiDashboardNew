# -*- coding: utf-8 -*-
"""离线HTML报告生成（05规格）：总入口→批次→详情，主区直显对话/复现/预期实际/截图。

- 纯静态、相对链接、无CDN、file:// 可开；数据不fetch。
- 主区不折叠：测试内容、实际对话、复现步骤、逐要求预期/实际、关键截图。
- 技术证据（命令/退出码/逐检查/网络）放 details 折叠。
- --check-assets：核对截图存在/非0/PNG头/尺寸，相对链接可达；零用例批失败。
"""
from __future__ import annotations

import html
import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

CSS = """
body{font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;margin:0;background:#f5f6f8;color:#1c1d21}
header{background:#1f2937;color:#fff;padding:14px 20px}header h1{margin:0;font-size:18px}
header .sub{color:#9ca3af;font-size:12px;margin-top:4px}
main{padding:16px 20px;max-width:1280px;margin:0 auto}
.badge{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600}
.badge.PASS{background:#dcfce7;color:#15803d}.badge.FAIL,.badge.BUSINESS_FAIL{background:#fee2e2;color:#b91c1c}
.badge.NOT_REACHED,.badge.NOT_RUN{background:#e5e7eb;color:#4b5563}
.badge.EVIDENCE_MISSING{background:#fef3c7;color:#a16207}
.badge.PRODUCT_GAP,.badge.SPEC_GAP{background:#fce7f3;color:#be185d}
.badge.ENV_BLOCKED,.badge.BUDGET_EXHAUSTED{background:#e0e7ff;color:#4338ca}
table{border-collapse:collapse;width:100%;background:#fff;font-size:13px}
th,td{border:1px solid #e5e7eb;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#f9fafb}
.card{background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:14px 16px;margin-bottom:14px}
.card h2{margin:0 0 8px;font-size:15px}.card h3{font-size:13px;margin:10px 0 4px}
.shots{display:flex;flex-wrap:wrap;gap:10px}
.shot{width:320px}.shot img{width:100%;border:1px solid #d1d5db;border-radius:4px}
.shot .cap{font-size:11px;color:#6b7280;margin-top:2px}
.bubble{padding:6px 10px;border-radius:8px;margin:4px 0;max-width:70%;font-size:13px}
.bubble.user{background:#dbeafe;margin-left:0}.bubble.agent{background:#f3f4f6;margin-left:40px}
details{margin-top:8px}summary{cursor:pointer;color:#2563eb;font-size:13px}
pre{background:#0f172a;color:#e2e8f0;padding:10px;border-radius:6px;overflow:auto;font-size:12px}
.kv{font-size:12px;color:#6b7280}
a{color:#2563eb;text-decoration:none}a:hover{text-decoration:underline}
.ok{color:#15803d}.bad{color:#b91c1c}.warn{color:#a16207}
"""


def esc(s) -> str:
    return html.escape(str(s if s is not None else ""))


def batch_summary(batch_dir: Path, meta: dict) -> dict:
    summary = meta.get("summary") or {}
    if meta["layer"] == 1 and all(k in summary for k in ("executed", "passed", "unverified")):
        # 第一层 results.jsonl 只包含有详情页的执行项，正式关卡总数以批次元数据为准。
        executed, passed, unverified = (summary[k] for k in ("executed", "passed", "unverified"))
        failed = summary.get("failed", summary.get("businessFailed", 0))
    else:
        statuses = [r.get("status") for r in _load_rows(batch_dir / "results.jsonl")]
        executed, passed = len(statuses), statuses.count("PASS")
        failed = statuses.count("BUSINESS_FAIL") + statuses.count("FAIL")
        unverified = executed - passed - failed
    return {
        "batch": meta.get("batch") or batch_dir.name,
        "dir": batch_dir,
        "layer": meta.get("layer"),
        "mode": meta.get("mode"),
        "startedAt": meta.get("startedAt"),
        "status": meta.get("status", "unknown"),
        "selected": summary.get("selected", meta.get("selected")),
        "executed": executed,
        "passed": passed,
        "failed": failed,
        "unverified": unverified,
        "capability": meta.get("capability"),
        "capId": meta.get("capId"),
        "hasReport": (batch_dir / "查看报告.html").exists(),
    }


def _load(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _load_rows(p: Path) -> list[dict]:
    rows = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return rows


# ---------------------------------------------------------------------------
def render_root(root_dir: Path) -> Path:
    indexed = {}
    for manifest in root_dir.rglob("批次.json"):
        batch_dir = manifest.parent
        if not batch_dir.name.startswith(("level01_", "level02_")):
            continue
        meta = _load(manifest)
        if not isinstance(meta, dict) or meta.get("layer") not in (1, 2):
            continue
        entry = batch_summary(batch_dir, meta)
        relative_dir = batch_dir.relative_to(root_dir)
        key = (entry["layer"], entry["mode"], entry["batch"])
        # 同一批次的证据副本只占一行，优先选有报告且目录更浅的存档。
        rank = (not entry["hasReport"], len(relative_dir.parts), relative_dir.as_posix())
        if key not in indexed or rank < indexed[key][0]:
            indexed[key] = (rank, entry)
    entries = sorted((entry for _, entry in indexed.values()),
                     key=lambda e: (e["startedAt"] or "", e["batch"]), reverse=True)
    out = []
    out.append("<!doctype html><meta charset='utf-8'><title>两层验收报告入口</title>")
    out.append(f"<style>{CSS}</style>")
    out.append("<header><h1>智能报表首版两层验收 · 报告入口</h1>"
               "<div class='sub'>总入口 → 独立批次 → 用例详情 → 原图/原始证据；全目录可复制离线打开</div></header><main>")
    out.append("<div class='card' id='batches'><h2>批次导航</h2><table><tr><th>批次</th><th>层/模式</th>"
               "<th>开始（UTC）</th><th>选中/执行</th><th>通过</th><th>失败</th><th>未验证</th><th>入口</th></tr>")
    if not entries:
        out.append("<tr><td colspan='8'>暂无批次</td></tr>")
    for e in entries:
        rel = esc(_urlparse.quote(e["dir"].relative_to(root_dir).as_posix()))
        links = []
        if (e["dir"] / "查看报告.html").exists():
            links.append(f"<a href='{rel}/查看报告.html'>查看报告</a>")
        if (e["dir"] / "实时进度.html").exists():
            links.append(f"<a href='{rel}/实时进度.html'>实时进度</a>")
        if (e["dir"] / "能力账本.html").exists():
            links.append(f"<a href='{rel}/能力账本.html'>能力账本</a>")
        scope = ""
        if cap := e["capability"]:
            scope = (f"<div class='kv'>全量 · 分支通过 {esc(cap.get('branchPass'))}/{esc(cap.get('branchTotal'))}"
                     f" · 受阻能力 {esc(cap.get('blocked'))}</div>")
        elif e["capId"]:
            scope = f"<div class='kv'>单能力 · {esc(e['capId'])}</div>"
        out.append(f"<tr><td>{esc(e['batch'])}{scope}</td><td>L{e['layer']}/{esc(e['mode'])}</td>"
                   f"<td>{esc((e['startedAt'] or '')[:19])}</td><td>{e['selected']}/{e['executed']}</td>"
                   f"<td class='ok'>{e['passed']}</td><td class='bad'>{e['failed']}</td>"
                   f"<td class='warn'>{e['unverified']}</td><td>{' · '.join(links) or '—'}</td></tr>")
    out.append("</table></div>")
    out.append("<div class='card'><h2>能力覆盖摘要</h2><p class='kv'>各批次的能力/话术格覆盖与差集见批次页与 覆盖差集.json；"
               "fake不能覆盖real空格，历史批次/定向批/真实全量分列。</p></div>")
    out.append("</main>")
    p = root_dir / "查看报告.html"
    p.write_text("\n".join(out), encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
def render_batch(batch_dir: Path) -> Path:
    meta = _load(batch_dir / "批次.json") or {}
    rows = _load_rows(batch_dir / "results.jsonl")
    summary = meta.get("summary") or {}
    is_l1 = meta.get("layer") == 1
    out = []
    out.append("<!doctype html><meta charset='utf-8'><title>批次报告</title>")
    out.append(f"<style>{CSS}</style><script>"
               "function flt(sel){document.querySelectorAll('tr[data-status]').forEach(tr=>{"
               "tr.style.display=(sel==='all'||tr.dataset.status===sel)?'':'none';});}"
               "function fltText(q){document.querySelectorAll('tr[data-caseid]').forEach(tr=>{"
               "tr.style.display=tr.dataset.caseid.toLowerCase().includes(q.toLowerCase())?'':'none';});}"
               "</script>")
    out.append(f"<header><h1>批次 {esc(meta.get('batch', batch_dir.name))}</h1>"
               f"<div class='sub'>L{esc(meta.get('layer'))} · {esc(meta.get('mode'))} · 开始 {esc((meta.get('startedAt') or '')[:19])} · "
               f"服务 {esc(((meta.get('server') or {}).get('baseUrl') or ''))} · 模式核对 {esc(json.dumps(((meta.get('server') or {}).get('modeProbe') or {}).get('info', {}), ensure_ascii=False)[:120])}</div></header><main>")
    s = summary
    if is_l1:
        checks = _load(batch_dir / "检查结果.json") or []
        out.append("<div class='card'><h2>第一层验收结果</h2>")
        if (batch_dir / "逐测试结果.html").is_file():
            out.append("<p><a href='逐测试结果.html'>查看逐测试结果</a> · 按测试名称、状态或执行组查找。</p>")
        if (batch_dir / "能力账本.html").is_file():
            out.append("<p><a href='能力账本.html'>查看逐能力和逐分支结果</a></p>")
        if checks:
            cases_by_check: dict[str, set[str]] = {}
            for row in rows:
                for check in row.get("checks", []):
                    check_id, case_id = check.get("checkId"), row.get("caseId")
                    if check_id and case_id:
                        cases_by_check.setdefault(check_id, set()).add(case_id)
            out.append("<h3>正式关卡</h3><table><tr><th>关卡</th><th>Case ID</th><th>结果</th><th>实测</th></tr>")
            for check in checks:
                check_id = check.get("checkId")
                case_links = [
                    f"<a href='cases/{esc(_urlparse.quote(case_id, safe=''))}/查看详情.html'>{esc(case_id)}</a>"
                    for case_id in sorted(cases_by_check.get(check_id, ()))
                ]
                case_cell = " · ".join(case_links) or "无独立执行组"
                if not case_links and check_id == "L1.K30覆盖映射" and (batch_dir / "节点映射.json").is_file():
                    case_cell += " · <a href='节点映射.json'>查看节点映射</a>"
                status = esc(check.get("status"))
                out.append(f"<tr><td>{esc(check_id)}</td><td>{case_cell}</td>"
                           f"<td><span class='badge {status}'>{status}</span></td>"
                           f"<td>{esc(check.get('actual'))}</td></tr>")
            out.append("</table>")
        elif meta.get("capId"):
            out.append(f"<p>{esc(meta['capId'])} · 分支通过 {esc(s.get('passed'))}/{esc(s.get('selected'))}"
                       f" · 未验证 {esc(s.get('unverified'))}</p>")
        out.append("</div>")
    else:
        out.append("<div class='card'><h2>数量分账（选择 = 通过 + 失败 + 未验证）</h2>"
                   f"<p>选中 {s.get('selected')} · 有效执行 {s.get('executed')} · "
                   f"<span class='ok'>通过 {s.get('passed')}</span> · "
                   f"<span class='bad'>业务失败 {s.get('failed')}</span> · "
                   f"<span class='warn'>未验证(缺证等) {s.get('unverified')}</span> · "
                   f"含NOT_REACHED检查的用例 {s.get('notReached')}</p>"
                   "<p class='kv'>skip/xfail/空用例/collect-only不计通过；跑完与业务全通过分列。</p></div>")
        out.append("<div class='card'><h2>测试范围与未测范围</h2>"
                   f"<p>本批选中 {s.get('selected')} 条（见 用例清单.json 冻结清单）；"
                   "未在本批的计划格/组合/上下文/固定脚本见覆盖差集.json 与 09测评章节计划矩阵，保留分母不计通过。</p>"
                   f"<p class='kv'>代码指纹 {esc(json.dumps(meta.get('sourceFingerprint') or {}, ensure_ascii=False)[:200])}</p></div>")
    out.append(("<div class='card'><h2>执行组日志</h2>" if is_l1 else "<div class='card'><h2>用例列表</h2>") +
               "<p>筛选：<a href=\"javascript:flt('all')\">全部</a> · "
               "<a href=\"javascript:flt('PASS')\">通过</a> · "
               "<a href=\"javascript:flt('BUSINESS_FAIL')\">业务失败</a> · "
               "<a href=\"javascript:flt('EVIDENCE_MISSING')\">缺证</a> · "
               "<input placeholder='caseId' oninput=\"fltText(this.value)\"></p>")
    out.append("<table><tr><th>caseId</th><th>attempt</th><th>状态</th><th>退出码/耗时</th>"
               "<th>检查</th><th>截图</th><th>详情</th></tr>")
    for r in rows:
        rel_detail = f"cases/{r['caseId']}/查看详情.html"
        n_pass = len([c for c in r.get("checks", []) if c.get("status") == "PASS"])
        n_fail = len([c for c in r.get("checks", []) if c.get("status") == "FAIL"])
        n_nr = len([c for c in r.get("checks", []) if c.get("status") == "NOT_REACHED"])
        n_em = len([c for c in r.get("checks", []) if c.get("status") == "EVIDENCE_MISSING"])
        shots = r.get("screenshots") or []
        out.append(f"<tr data-status='{esc(r.get('status'))}' data-caseid='{esc(r['caseId'])}'>"
                   f"<td>{esc(r['caseId'])}</td><td>{esc(r.get('attempt'))}</td>"
                   f"<td><span class='badge {esc(r.get('status'))}'>{esc(r.get('status'))}</span></td>"
                   f"<td>{r.get('exitCode')} / {r.get('durationMs')}ms</td>"
                   f"<td>✔{n_pass} ✘{n_fail} ⏸{n_nr} ？{n_em}</td>"
                   f"<td>{len(shots)}</td>"
                   f"<td><a href='{esc(rel_detail)}'>查看详情</a></td></tr>")
    out.append("</table></div>")
    out.append("<div class='card'><h2>首偏差/关键结果缩略图</h2><div class='shots'>")
    for r in rows:
        shots = r.get("screenshots") or []
        if not shots:
            continue
        pick = shots[len(shots) // 2]
        rel = f"cases/{r['caseId']}/{r.get('attempt')}/{pick['file']}"
        out.append(f"<div class='shot'><a href='{esc(rel)}'><img src='{esc(rel)}'></a>"
                   f"<div class='cap'>{esc(r['caseId'])} · {esc(pick['file'])}</div></div>")
    out.append("</div></div></main>")
    p = batch_dir / "查看报告.html"
    p.write_text("\n".join(out), encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
def render_case(batch_dir: Path, case_id: str) -> Path:
    case_dir = batch_dir / "cases" / case_id
    rows = [r for r in _load_rows(batch_dir / "results.jsonl") if r.get("caseId") == case_id]
    if not rows:
        return None
    primary = rows[-1]
    attempts = {r.get("attempt") for r in rows}
    inputs = _load(batch_dir / "用例清单.json") or {}
    case_input = next((c for c in inputs.get("cases", []) if c.get("caseId") == case_id), {})
    obs = _load(case_dir / primary.get("attempt", "attempt-01") / "观测.json") or {}
    out = []
    out.append("<!doctype html><meta charset='utf-8'><title>详情</title>")
    out.append(f"<style>{CSS}</style>")
    out.append(f"<header><h1>{esc(case_id)}</h1><div class='sub'>{esc(case_input.get('title',''))} · "
               f"能力 {esc(','.join(case_input.get('capabilityIds',[])))} · 夹具 {esc(case_input.get('fixtureId',''))} · "
               f"状态 <span class='badge {esc(primary.get('status'))}'>{esc(primary.get('status'))}</span></div></header><main>")

    # ① 测试内容与前置
    out.append("<div class='card'><h2>① 测试内容与前置</h2>"
               f"<p>{esc(case_input.get('title', ''))}</p>"
               f"<p class='kv'>来源条款：{esc(case_input.get('sourceClause',''))} · "
               f"命令：{esc(primary.get('command',''))} · 工作目录：{esc(primary.get('workDir',''))} · "
               f"退出码 {esc(primary.get('exitCode'))} · 耗时 {esc(primary.get('durationMs'))}ms</p>"
               f"<p class='kv'>夹具冻结文件：{esc('夹具.json')}（见 attempt 目录）</p></div>")

    # ② 逐要求预期/实际
    out.append("<div class='card'><h2>② 逐要求预期与实际（检查点）</h2><table>"
               "<tr><th>检查</th><th>状态</th><th>预期</th><th>实际</th><th>要求</th></tr>")
    for c in primary.get("checks", []):
        out.append(f"<tr><td>{esc(c.get('checkId'))}</td>"
                   f"<td><span class='badge {esc(c.get('status'))}'>{esc(c.get('status'))}</span></td>"
                   f"<td>{esc(c.get('expected'))}</td><td>{esc(c.get('actual'))[:400]}</td>"
                   f"<td>{esc(c.get('requirementId') or c.get('requirement'))}</td></tr>")
    out.append("</table></div>")

    # ③ 关键页面截图（主区不折叠）
    out.append("<div class='card'><h2>③ 关键页面截图（点击开原图）</h2><div class='shots'>")
    att = primary.get("attempt", "attempt-01")
    shots = primary.get("screenshots") or []
    if shots:
        for s in shots:
            rel = f"{att}/{s['file']}"   # 详情页位于cases/<id>/内，用case目录相对路径
            cap = s.get("file", "").replace(".png", "")
            out.append(f"<div class='shot'><a href='{esc(rel)}'><img src='{esc(rel)}'></a>"
                       f"<div class='cap'>{esc(cap)} · {s.get('bytes', 0)}B</div></div>")
    else:
        out.append("<p class='warn'>本attempt无有效截图（见技术区截图校验）。</p>")
    out.append("</div></div>")

    # ④ 实际对话/复现（驱动观测）
    out.append("<div class='card'><h2>④ 实际执行观测与复现步骤</h2>")
    if obs:
        out.append("<pre style='max-height:320px'>" + esc(json.dumps(obs, ensure_ascii=False, indent=1)[:4000]) + "</pre>")
    else:
        out.append("<p class='kv'>旧驱动适配：过程记录见 命令.log 与驱动自落 results JSON。</p>")
    out.append("</div>")

    # 技术折叠区
    out.append("<details><summary>技术证据：全部attempt / 命令日志 / 截图校验</summary><div class='card'>")
    out.append("<h3>全部执行记录</h3><table><tr><th>attempt</th><th>状态</th><th>退出码</th><th>耗时</th><th>截图数</th></tr>")
    for r in rows:
        out.append(f"<tr><td>{esc(r.get('attempt'))}</td><td>{esc(r.get('status'))}</td>"
                   f"<td>{esc(r.get('exitCode'))}</td><td>{esc(r.get('durationMs'))}ms</td>"
                   f"<td>{len(r.get('screenshots') or [])}</td></tr>")
    out.append("</table>")
    bad = primary.get("screenshotsBad") or []
    if bad:
        out.append(f"<p class='bad'>无效截图：{esc(json.dumps(bad, ensure_ascii=False))}</p>")
    att_rel = f"{att}"   # 同上：case目录相对路径
    att_path = case_dir / att
    links = []
    for name in ("命令.log", "检查结果.json", "观测.json", "夹具.json"):
        if (att_path / name).exists():
            links.append(f"<a href='{esc(att_rel)}/{name}'>{name}</a>")
    out.append("<p>" + " · ".join(links) + "</p>")
    out.append("</div></details></main>")
    case_dir.mkdir(parents=True, exist_ok=True)
    p = case_dir / "查看详情.html"
    p.write_text("\n".join(out), encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
def render_l1_test_results(batch_dir: Path) -> None:
    from .l1_ledger import _junit_nodeid, result_evidence_files

    page = batch_dir / "逐测试结果.html"
    evidence = result_evidence_files(batch_dir)
    if not evidence:
        page.unlink(missing_ok=True)
        return
    out = [
        "<!doctype html><meta charset='utf-8'><title>第一层逐测试结果</title>",
        f"<style>{CSS}td code{{overflow-wrap:anywhere}} input{{width:min(420px, 100%)}}</style>",
        "<header><h1>第一层逐测试结果</h1>"
        f"<div class='sub'>{esc(batch_dir.name)}</div></header><main>",
        "<div class='card'><p><a href='查看报告.html'>返回批次报告</a></p>"
        "<p>按执行证据逐条列出。关键回归中的测试会单独再执行一次。</p>"
        "<label>查找测试 <input id='query' type='search' placeholder='测试名、路径或 CAP 编号'></label> "
        "<label>状态 <select id='status'><option value=''>全部</option><option>PASS</option>"
        "<option>FAIL</option><option>SKIP</option><option>EVIDENCE_MISSING</option></select></label></div>",
    ]
    titles = {"backend.xml": "后端全量（pytest）", "critical.xml": "关键回归重复核验",
              "node-results.json": "前端协议测试（Node）"}
    out.append("<div class='card'>" + " · ".join(
        f"<a href='#group-{idx}'>{esc(titles.get(file.name, file.name))}</a>"
        for idx, file in enumerate(evidence)) + "</div>")
    for idx, file in enumerate(evidence):
        source = esc(_urlparse.quote(file.relative_to(batch_dir).as_posix()))
        out.append(f"<section class='card' id='group-{idx}'><h2>{esc(titles.get(file.name, file.name))}</h2>"
                   f"<p><a href='{source}'>原始证据 {esc(file.name)}</a></p>")
        tests = []
        try:
            if file.suffix == ".xml":
                for tc in ET.parse(file).iter("testcase"):
                    node_id = _junit_nodeid(tc, tc.get("classname", "").split("#")[0].replace(".", "/"))
                    failure = next((item for item in tc if item.tag in {"failure", "error"}), None)
                    skipped = tc.find("skipped")
                    issue = failure if failure is not None else skipped
                    status = "FAIL" if failure is not None else "SKIP" if skipped is not None else "PASS"
                    note = ((issue.get("message") or issue.text or "").strip() if issue is not None else "")
                    duration = tc.get("time")
                    tests.append((node_id, status, f"{duration} s" if duration else "—", note))
            else:
                payload = json.loads(file.read_text(encoding="utf-8"))
                rows = payload.get("results", []) if isinstance(payload, dict) else payload
                for row in rows:
                    status = {"passed": "PASS", "failed": "FAIL", "skipped": "SKIP"}.get(
                        row.get("status"), "EVIDENCE_MISSING")
                    if status == "PASS" and not row.get("matchedName"):
                        status = "EVIDENCE_MISSING"
                    duration = row.get("durationMs")
                    note = row.get("reason") or row.get("matchedName") or ""
                    tests.append((f"{row.get('file', '')}::{row.get('name', '')}",
                                  status, f"{duration} ms" if duration is not None else "—", note))
        except (ValueError, ET.ParseError, OSError):
            out.append("<p class='warn'>无法读取逐条执行证据。</p></section>")
            continue
        out.append(f"<p>{len(tests)} 条执行记录</p>"
                   "<table><tr><th>测试节点</th><th>结果</th><th>耗时</th><th>证据说明</th></tr>")
        for node_id, status, duration, note in tests:
            badge = "NOT_RUN" if status == "SKIP" else status
            out.append(f"<tr data-result='{status}'><td><code>{esc(node_id)}</code></td>"
                       f"<td><span class='badge {badge}'>{status}</span></td>"
                       f"<td>{esc(duration)}</td><td>{esc(note)}</td></tr>")
        out.append("</table></section>")
    out.append("""</main><script>
const query = document.querySelector('#query');
const status = document.querySelector('#status');
function filterTests() {
    const needle = query.value.trim().toLowerCase();
    for (const row of document.querySelectorAll('tr[data-result]')) {
        row.hidden = !row.cells[0].textContent.toLowerCase().includes(needle)
                  || (status.value !== '' && row.dataset.result !== status.value);
    }
}
query.addEventListener('input', filterTests);
status.addEventListener('change', filterTests);
</script>""")
    page.write_text("\n".join(out), encoding="utf-8")


def render_l1_ledger(batch_dir: Path) -> Path | None:
    """L1 批次能力账本页：逐能力/逐分支结果 + 受阻明细 + 身份信息（封账交付）。"""
    ledger_path = batch_dir / "覆盖账本.json"
    if not ledger_path.exists():
        return None
    book = _load(ledger_path) or {}
    meta = _load(batch_dir / "批次.json") or {}
    ledger = book.get("ledger") or {}
    summary = book.get("summary") or {}
    out = []
    out.append("<!doctype html><meta charset='utf-8'><title>能力账本</title>")
    out.append(f"<style>{CSS}</style>")
    out.append(f"<header><h1>第一层能力账本 · {esc(meta.get('batch', batch_dir.name))}</h1>"
               f"<div class='sub'>runId {esc(meta.get('runId'))} · frozenHash {esc((meta.get('frozenHash') or '')[:16])}… "
               f"· selectionHash {esc((meta.get('selectionHash') or '')[:16])}… · capIds {esc(len(meta.get('capIds') or []))} 项 "
               f"· selectionCount {esc(meta.get('selectionCount'))}</div></header><main>")
    out.append("<div class='card'><h2>汇总</h2>"
               f"<p>能力 {summary.get('caps')} = <span class='ok'>完整 {summary.get('full')}</span> · "
               f"<span class='warn'>部分 {summary.get('partial')}</span> · "
               f"<span class='bad'>缺失 {summary.get('missing')}</span> · "
               f"<span class='badge PRODUCT_GAP'>受阻 {summary.get('blocked')}</span></p>"
               f"<p>分支 PASS/FAIL/SKIP/MISSING = {book.get('branchPass')}/{book.get('branchFail')}/"
               f"{book.get('branchSkip')}/{book.get('branchMissing')}（证据：audit/backend.xml + node-results.json）</p></div>")
    STATUS_BADGE = {"完整": "PASS", "BLOCKED（部分）": "PRODUCT_GAP",
                    "部分": "EVIDENCE_MISSING", "缺失": "FAIL"}
    out.append("<div class='card'><h2>逐能力状态（按账本范围）</h2><table>"
               "<tr><th>CAP</th><th>状态</th><th>分支 PASS/总数</th><th>layer2Only</th><th>blocker/备注</th></tr>")
    for cid in sorted(ledger):
        cap = ledger[cid]
        total = len(cap.get("branches") or [])
        passed = len([b for b in cap.get("branches", []) if b.get("result") == "PASS"])
        badge = STATUS_BADGE.get(cap.get("status"), "NOT_RUN")
        note = esc(cap.get("blocker") or "")
        out.append(f"<tr data-status='{badge}'><td>{esc(cid)}</td>"
                   f"<td><span class='badge {badge}'>{esc(cap.get('status'))}</span></td>"
                   f"<td>{passed}/{total}</td><td>{len(cap.get('layer2Only') or [])}</td><td>{note}</td></tr>")
    out.append("</table></div>")
    out.append("<div class='card'><h2>逐分支明细</h2><table>"
               "<tr><th>CAP/分支</th><th>结果</th><th>测试节点</th><th>断言要求</th><th>备注</th></tr>")
    for cid in sorted(ledger):
        for br in ledger[cid].get("branches", []):
            badge = {"PASS": "PASS", "FAIL": "FAIL", "SKIP": "NOT_RUN",
                     "MISSING": "EVIDENCE_MISSING"}.get(br.get("result"), "NOT_RUN")
            out.append(f"<tr data-status='{badge}'><td>{esc(cid)}/{esc(br.get('branchId'))}</td>"
                       f"<td><span class='badge {badge}'>{esc(br.get('result'))}</span></td>"
                       f"<td><code>{esc(br.get('node'))}</code></td>"
                       f"<td>{esc(br.get('requirement'))}</td><td>{esc(br.get('note') or '')}</td></tr>")
        for lid, reason in ledger[cid].get("layer2Only", []):
            out.append(f"<tr data-status='NOT_RUN'><td>{esc(cid)}/{esc(lid)}</td>"
                       f"<td><span class='badge NOT_RUN'>layer2Only</span></td><td>—</td>"
                       f"<td>{esc(reason)}</td><td>第二层交互分支（登记理由）</td></tr>")
    out.append("</table></div></main>")
    p = batch_dir / "能力账本.html"
    p.write_text("\n".join(out), encoding="utf-8")
    return p


def render_all(batch_dir: Path) -> None:
    if (_load(batch_dir / "批次.json") or {}).get("layer") == 1:
        render_l1_test_results(batch_dir)
        render_l1_ledger(batch_dir)
    render_batch(batch_dir)
    rows = _load_rows(batch_dir / "results.jsonl")
    seen = []
    for r in rows:
        if r.get("caseId") not in seen:
            seen.append(r.get("caseId"))
    for cid in seen:
        render_case(batch_dir, cid)


def decode_png(data: bytes) -> tuple[bool, str, tuple[int, int]]:
    """PNG校验（唯一实现；R28收敛）：签名+chunk遍历+IDAT zlib解压+RGB行长核对。

    边界声明：本函数**不**校验CRC、IHDR位深/颜色类型合法性、filter字节合法性与
    IEND位置——能拦截头伪造/压缩损坏/像素截断，不能宣称覆盖所有图片损坏；
    需要完整图像验证时用真实解码器/浏览器 img.decode（见复审R28）。
    本套件唯一使用此实现（runner截图校验/check_assets/selfcheck 均引用此处）。
    """
    import struct as _s
    import zlib as _z
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False, "非PNG签名", (0, 0)
    if len(data) < 33:
        return False, "文件过短", (0, 0)
    w, h = _s.unpack(">II", data[16:24])
    pos, idat = 8, b""
    while pos + 8 <= len(data):
        length = _s.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        if ctype == b"IDAT":
            idat += chunk
        elif ctype == b"IEND":
            break
        pos += 12 + length
    if not idat:
        return False, "无IDAT", (w, h)
    try:
        raw = _z.decompress(idat)
    except Exception as exc:
        return False, f"压缩数据损坏：{exc}", (w, h)
    expected = h * (1 + w * 3)
    if len(raw) < expected:
        return False, f"像素数据不足 {len(raw)}<{expected}", (w, h)
    return True, "", (w, h)


import re as _re_mod
import urllib.parse as _urlparse


def _html_asset_links(html_path: Path) -> tuple[list[str], list[str]]:
    """解析HTML中的img src与a href相对链接（T09）。"""
    text = html_path.read_text(encoding="utf-8", errors="replace")
    imgs = [m.group(1) for m in _re_mod.finditer(r"<img[^>]+src='([^']+)'", text)]
    hrefs = [m.group(1) for m in _re_mod.finditer(r"<a[^>]+href='([^']+)'", text)]
    return imgs, hrefs


def check_assets(batch_dir: Path) -> list[str]:
    """G5/T09：截图文件完整解码 + HTML内img/a相对链接逐页核对（按HTML父目录解析）。"""
    global _LAST_LIMITATIONS
    problems = []
    limitations = []
    _LAST_LIMITATIONS = []
    rows = _load_rows(batch_dir / "results.jsonl")
    if not rows:
        problems.append("批次零用例（零用例不能绿）")
    for r in rows:
        if r.get("status") in {"EVIDENCE_MISSING", "NOT_RUN"}:
            # 已在账面记为未验证/缺证的行：证据缺失正是记录内容，不再重复索证
            continue
        att_dir = batch_dir / "cases" / r["caseId"] / r.get("attempt", "attempt-01")
        shots = r.get("screenshots") or []
        if not shots:
            if str(r.get("caseId", "")).startswith("L1."):
                limitations.append(f"{r['caseId']}: 第一层后端/协议节点无UI截图（以JUnit逐节点结果为证据）")
                continue
            adapted = "/验证/" in str(r.get("workDir") or "") or "验证/" in str(r.get("command") or "")
            if adapted:
                limitations.append(f"{r['caseId']}: 适配旧驱动无四相位截图（其逐检查断言+退出码为本attempt证据；限制已在case登记）")
            else:
                problems.append(f"{r['caseId']}: 无有效截图登记")
        for shot in shots:
            pp = att_dir / shot["file"]
            if not pp.exists():
                problems.append(f"{r['caseId']}: 截图缺失 {shot['file']}")
                continue
            ok, why, (w, h) = decode_png(pp.read_bytes())
            if not ok:
                problems.append(f"{r['caseId']}: PNG解码失败 {shot['file']}：{why}")
            elif w <= 0 or h <= 0:
                problems.append(f"{r['caseId']}: 尺寸异常 {shot['file']} {w}x{h}")
        log = att_dir / "命令.log"
        budget_killed = log.exists() and ("exit=124" in log.read_text(encoding="utf-8", errors="replace"))
        for name in ("命令.log", "检查结果.json"):
            if not (att_dir / name).exists():
                if budget_killed and name == "检查结果.json":
                    limitations.append(f"{r['caseId']}/{r.get('attempt')}: 预算中断（exit=124），无逐检查文件")
                else:
                    problems.append(f"{r['caseId']}: 缺 {name}")
        if budget_killed and not shots:
            limitations.append(f"{r['caseId']}/{r.get('attempt')}: 预算中断attempt无截图（保留失败记录）")
    # 每个详情页/批次页/总入口的HTML链接逐页核对
    pages = [batch_dir / "查看报告.html", batch_dir / "实时进度.html",
             batch_dir.parent / "查看报告.html"]
    test_results_page = batch_dir / "逐测试结果.html"
    if test_results_page.exists():
        pages.append(test_results_page)
    for cid in {r["caseId"] for r in rows}:
        pages.append(batch_dir / "cases" / cid / "查看详情.html")
    for page in pages:
        if not page.exists():
            if page.name == "查看详情.html":
                problems.append(f"{page.parent.name}: 缺 查看详情.html")
            elif page.name == "查看报告.html" and page.parent.name.startswith("level0"):
                limitations.append(f"{page.parent.name}: 缺 查看报告.html（report命令渲染后生成）")
            continue
        imgs, hrefs = _html_asset_links(page)
        base = page.parent
        for link in imgs + hrefs:
            if link.startswith(("http://", "https://", "javascript:", "#", "data:")):
                continue
            target = _urlparse.unquote(link).split("#")[0]
            if not target:
                continue
            resolved = (base / target).resolve()
            if not resolved.exists():
                problems.append(f"{page.parent.name}/{page.name}: 相对链接不可达 {link}")

    _LAST_LIMITATIONS = limitations
    return problems


_LAST_LIMITATIONS: list[str] = []


def last_limitations() -> list[str]:
    return _LAST_LIMITATIONS


def copy_offline(batch_dir: Path, dest: Path) -> Path:
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(batch_dir, dest)
    return dest


def render_rejudge(batch_dir: Path) -> Path:
    """复判审阅版报告：数据来自 results复判.jsonl；与原判页并列，不覆盖。"""
    meta = _load(batch_dir / "批次复判.json") or {}
    rows = _load_rows(batch_dir / "results复判.jsonl")
    explain = _load(batch_dir / "复判说明.json") or {}
    out = ["<!doctype html><meta charset='utf-8'><title>复判报告</title>", f"<style>{CSS}</style>",
           "<header><h1>复判审阅版（不覆盖原判）</h1>"
           f"<div class='sub'>{esc(explain.get('依据',''))} · 原判保留：{esc(explain.get('原判保留',''))}</div></header><main>"]
    summary = meta.get("summary") or {}
    out.append("<div class='card'><h2>复判分账（原判在 查看报告.html）</h2>"
               f"<p>执行attempt {summary.get('executed')} · 通过 {summary.get('passed')} · "
               f"业务失败 {summary.get('businessFailed')} · 驱动失败 {summary.get('driverFailed')} · "
               f"缺证 {summary.get('evidenceMissing')} · 未到达 {summary.get('notReached')}</p></div>")
    out.append("<div class='card'><h2>复判明细（原判 → 复判）</h2><table><tr><th>case/attempt</th>"
               "<th>原判</th><th>复判</th><th>退出码</th><th>逐检查(✔/✘/⏸/？)</th></tr>")
    original = {}
    for r in _load_rows(batch_dir / "results.jsonl"):
        original[(r.get("caseId"), r.get("attempt"))] = r.get("status")
    for r in rows:
        key = (r.get("caseId"), r.get("attempt"))
        n_pass = len([c for c in r.get("checks", []) if c.get("status") == "PASS"])
        n_fail = len([c for c in r.get("checks", []) if c.get("status") == "FAIL"])
        n_nr = len([c for c in r.get("checks", []) if c.get("status") == "NOT_REACHED"])
        n_em = len([c for c in r.get("checks", []) if c.get("status") == "EVIDENCE_MISSING"])
        out.append(f"<tr><td>{esc(r['caseId'])} / {esc(r.get('attempt'))}</td>"
                   f"<td>{esc(original.get(key, '—'))}</td>"
                   f"<td><span class='badge {esc(r.get('status'))}'>{esc(r.get('status'))}</span></td>"
                   f"<td>{esc(r.get('exitCode'))}</td>"
                   f"<td>✔{n_pass} ✘{n_fail} ⏸{n_nr} ？{n_em}</td></tr>")
    out.append("</table></div></main>")
    pp = batch_dir / "查看报告复判.html"
    pp.write_text("\n".join(out), encoding="utf-8")
    return pp
