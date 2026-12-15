# -*- coding: utf-8 -*-
"""用例注册与套件选择（无执行副作用）。

- fake quick 七条：cases/quick.cjs（新写驱动，四相位截图）。
- fake capability/interaction：适配 frontend/验证 现有成熟驱动（04 §6 明确允许），
  每条登记适配来源与其覆盖范围限制。
- real：cases/real.cjs（真实模型、真UI、真渲染）。
"""
from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).resolve().parent.parent          # 验收测试/
VERIFY = HERE.parent / "frontend" / "验证"

# ---- fake quick（04 §6 七条，逐条单跑） ----
QUICK_CASES = [
    {"caseId": "L2.UI.W08.line.valid", "title": "真页面创建/保存/选中，新卡serverId正确，刷新同数据",
     "fixtureId": "FX-TEXT", "capabilityIds": ["CAP.W08"], "driverScript": "cases/quick.cjs",
     "timeout": 240, "sourceClause": "04§6/G3", "anchor": "comp-a"},
    {"caseId": "L2.UI.C02.tail128.valid", "title": "128点纯样式修改前/预览/刷新全量一致；第65点/尾差反例不能误通过",
     "fixtureId": "FX-TAIL128", "capabilityIds": ["CAP.C02", "CAP.C14"], "driverScript": "cases/quick.cjs",
     "timeout": 240, "sourceClause": "04§6/03§5", "anchor": "comp-a"},
    {"caseId": "L2.UI.PV01.base", "title": "同组件24→48点预览，三时点画布仍24；确认刷新48完整等预览",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R10", "CAP.R11", "CAP.R12"], "driverScript": "cases/quick.cjs",
     "timeout": 300, "sourceClause": "04§6/PV01", "anchor": "comp-a"},
    {"caseId": "L2.UI.PV03.base", "title": "未应用r1续修r2，旧弹窗确认r1被拒STALE，零增版",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R02", "CAP.R14"], "driverScript": "cases/quick.cjs",
     "timeout": 240, "sourceClause": "04§6/PV03", "anchor": "comp-a"},
    {"caseId": "L2.UI.IO06.base", "title": "真实messageId断流找回，零二次生成，无空ID吞错",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R09"], "driverScript": "cases/quick.cjs",
     "timeout": 300, "sourceClause": "04§6/IO06", "anchor": "comp-a"},
    {"caseId": "L2.UI.ED05.base", "title": "改绑定条件不重查不能Apply，重查后映射/全数据正确",
     "fixtureId": "FX-BOUND", "capabilityIds": ["CAP.B24", "CAP.B15"], "driverScript": "cases/quick.cjs",
     "timeout": 240, "sourceClause": "04§6/ED05", "anchor": "comp-a"},
    {"caseId": "L2.UI.HR08.base", "title": "R1旧运行归档24点不被现画布12点污染",
     "fixtureId": "FX-BOUND", "capabilityIds": ["CAP.R22", "CAP.R25", "CAP.R27"], "driverScript": "cases/quick.cjs",
     "timeout": 300, "sourceClause": "04§6/HR08", "anchor": "comp-a"},
]

# ---- fake capability：component-design-acceptance.cjs 各子case适配 ----
CAPABILITY_CASES = [
    {"caseId": "L2.UI.MAIN.base", "title": "主链路：创建→选中→候选→预览→应用→刷新→图型切换",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R12", "CAP.C14", "CAP.G04"],
     "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "main"], "timeout": 420,
     "sourceClause": "04§6（适配既有驱动；其证据为断言行+终态截图，四相位截图由quick新驱动覆盖）"},
    {"caseId": "L2.UI.RETRY.explicit_retry", "title": "真实失败后显式重试；首试/重试分别报告",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R16"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "retry"], "timeout": 420, "sourceClause": "04§6/R16"},
    {"caseId": "L2.UI.REACT.tool_loop", "title": "ReAct工具循环与Trace关联",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R08", "G.K15"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "react"], "timeout": 420, "sourceClause": "04§6/K15"},
    {"caseId": "L2.UI.TRIALEDIT.render_chain", "title": "试做渲染凭据链（trialReceipt/appliedPreviews）",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R12"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "trial-edit"], "timeout": 420, "sourceClause": "04§6/K14"},
    {"caseId": "L2.UI.TRIALRECOVER.recover", "title": "澄清+放弃+迟到回复不复活",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R15", "CAP.R01"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "trial-recover"], "timeout": 420, "sourceClause": "04§6/R15"},
    {"caseId": "L2.UI.TRIALNESTED.nested", "title": "嵌套custom加子图；外层A/B不变",
     "fixtureId": "FX-CUSTOM", "capabilityIds": ["CAP.K02", "CAP.K14"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "trial-nested"], "timeout": 420, "sourceClause": "04§6/K02/K14"},
    {"caseId": "L2.UI.LEGACYSEND.identity", "title": "POL-001来源ID不当权威ID；恰一次导入/流",
     "fixtureId": "FX-TEXT", "capabilityIds": ["CAP.W03"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "legacy-send"], "timeout": 420, "sourceClause": "04§6/K23"},
    {"caseId": "L2.UI.LEGACYRESUME.mapped", "title": "映射存在0导入；二次发送v3",
     "fixtureId": "FX-TEXT", "capabilityIds": ["CAP.W03"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "legacy-resume"], "timeout": 420, "sourceClause": "04§6/K23"},
    {"caseId": "L2.UI.LEGACYRACES.barrier", "title": "导入挂起/双击/500/映射404/保存失败五竞争",
     "fixtureId": "FX-TEXT", "capabilityIds": ["CAP.W05", "CAP.R07"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "legacy-races"], "timeout": 420, "sourceClause": "04§6/K22"},
    {"caseId": "L2.UI.TRACE.linkage", "title": "Trace卡与服务端读回；404失败trace",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R08"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "trace"], "timeout": 420, "sourceClause": "04§6/K29"},
    {"caseId": "L2.UI.STREAM.delta_eof", "title": "流式增量增长与EOF断开无重跑",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R08", "CAP.R09"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "stream"], "timeout": 420, "sourceClause": "04§6/K27"},
    {"caseId": "L2.UI.ISOLATION.switch", "title": "切卡/切报表隔离与by-message权威定位",
     "fixtureId": "FX-TEXT", "capabilityIds": ["CAP.W05"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "isolation"], "timeout": 420, "sourceClause": "04§6/IO02"},
    {"caseId": "L2.UI.MODE.unavailable", "title": "mode-override模型不可用禁发/恢复",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R06"], "driverScript": str(VERIFY / "component-design-acceptance.cjs"),
     "driverArgs": ["--case", "mode"], "timeout": 420, "sourceClause": "04§6/K30"},
]

# ---- fake interaction：定向驱动适配 ----
INTERACTION_CASES = [
    {"caseId": "L2.UI.R11.threephase", "title": "打开/关闭预览三时点正式画布完整数据不变",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R11"], "driverScript": str(VERIFY / "gap-preview-mutation-driver.cjs"),
     "driverArgs": ["{base_url}", "{evidence_dir}"], "timeout": 300, "sourceClause": "04§6/R11（定向驱动适配）"},
    {"caseId": "L2.UI.B24.rebind_parity", "title": "同槽改绑avg→max：画布/预览/应用刷新三方一致",
     "fixtureId": "FX-BOUND", "capabilityIds": ["CAP.B17", "CAP.B24"], "driverScript": str(VERIFY / "rebind-sameslot-parity-driver.cjs"),
     "driverArgs": ["{base_url}", "{evidence_dir}"], "timeout": 300, "sourceClause": "04§6/B17/B24（定向驱动适配）"},
    {"caseId": "L2.UI.IO04.ownership", "title": "Apply/GET延迟回包归属；切报表不串",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R12"], "driverScript": str(VERIFY / "e2e-response-ownership-driver.cjs"),
     "driverArgs": ["{base_url}", "{evidence_dir}"], "timeout": 300, "sourceClause": "04§6/IO04/IO05（定向驱动适配）"},
    {"caseId": "L2.UI.HR.multi_walkthrough", "title": "双快照发布/运行/回滚/恢复/换窗后旧run不串",
     "fixtureId": "FX-BOUND", "capabilityIds": ["CAP.R20", "CAP.R22", "CAP.R23", "CAP.R27"],
     "driverScript": str(VERIFY / "e2e-publication-history-walkthrough.cjs"),
     "driverArgs": ["{base_url}", "{evidence_dir}"], "timeout": 600, "sourceClause": "04§6/HR04-HR09（定向驱动适配）"},
    {"caseId": "L2.UI.R22.publish_walkthrough", "title": "发布→运行→启停→恢复基础串联",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.R22", "CAP.R24", "CAP.R25"],
     "driverScript": str(VERIFY / "e2e-publication-walkthrough.cjs"),
     "driverArgs": ["{base_url}", "{evidence_dir}"], "timeout": 420, "sourceClause": "04§6/HR04/HR06/HR07（定向驱动适配）"},
    {"caseId": "L2.UI.B17.bound_preview", "title": "已绑定改色：API预览/弹窗实例/应用刷新三方一致",
     "fixtureId": "FX-BOUND", "capabilityIds": ["CAP.B17"], "driverScript": str(VERIFY / "bound-preview-parity-driver.cjs"),
     "driverArgs": ["{base_url}", "{report_id}", "{evidence_dir}"],
     "needsBoundReport": True, "timeout": 300, "sourceClause": "04§6/B17（定向驱动适配；CLI含reportId参数）"},
]

# ---- real（真实模型） ----
REAL_CASES = [
    {"caseId": "L2.REAL.SMOKE.trial_live", "title": "真实模型冒烟：红色指令→草案/澄清，真实渲染证据",
     "fixtureId": "FX-CHART", "capabilityIds": ["CAP.C14"], "driverScript": "cases/real.cjs",
     "timeout": 420, "sourceClause": "04§7/G4 model-smoke（适配trial-live）"},
    {"caseId": "L2.REAL.X06.relative.base", "title": "第一段比现在大两号：16→18，第二段/B/外层/数据不变",
     "fixtureId": "FX-TEXT", "capabilityIds": ["CAP.X06"], "driverScript": "cases/real.cjs",
     "timeout": 420, "sourceClause": "03§3 relative"},
    {"caseId": "L2.REAL.CP01.same_turn.O1", "title": "柱转折线并第一条红（同句组合，原序）",
     "fixtureId": "FX-C01BAR", "capabilityIds": ["CAP.G04", "CAP.C14"], "driverScript": "cases/real.cjs",
     "timeout": 420, "sourceClause": "03§6.2 CP01"},
    {"caseId": "L2.REAL.M8.V.O3", "title": "八项复合V档O3序（最易遗漏要求置尾）：逐要求判分",
     "fixtureId": "FX-CUSTOM-M8", "capabilityIds": ["CAP.G04", "CAP.C14", "CAP.C18", "CAP.X04", "CAP.X06", "CAP.K06", "CAP.X15", "CAP.C25"],
     "driverScript": "cases/real.cjs", "timeout": 600, "sourceClause": "03§6.3 高负荷4/5/7/8档"},
    {"caseId": "L2.REAL.CT08.base", "title": "CT08修订版：同业务歧义尝试；未进问题态则恢复NOT_REACHED",
     "fixtureId": "FX-TEXT", "capabilityIds": ["CAP.R01"], "driverScript": "cases/real.cjs",
     "timeout": 420, "sourceClause": "20261215测试Prompt B/CT08拆分"},
    {"caseId": "L2.REAL.X07.explicit_first.base", "title": "只把第一段文字颜色改为#ff0000（明确局部）",
     "fixtureId": "FX-TEXT", "capabilityIds": ["CAP.X07"], "driverScript": "cases/real.cjs",
     "timeout": 420, "sourceClause": "20261215测试Prompt B/CT08拆分1"},
    {"caseId": "L2.REAL.X07.all_text.base", "title": "所有段落改#ff0000（整体改色，不要求追问）",
     "fixtureId": "FX-TEXT", "capabilityIds": ["CAP.X07"], "driverScript": "cases/real.cjs",
     "timeout": 420, "sourceClause": "20261215测试Prompt B/CT08拆分2"},
    {"caseId": "L2.REAL.CT08.clarification_recovery", "title": "真实模型澄清恢复（未进问题态则恢复NOT_REACHED）",
     "fixtureId": "FX-TEXT", "capabilityIds": ["CAP.R01"], "driverScript": "cases/real.cjs",
     "timeout": 420, "sourceClause": "20261215测试Prompt B/CT08拆分4"},
]

FOCUS_CASES = [
    {"caseId": "L2.UI.M8.display_contract", "title": "P01：嵌套text样式契约——非法键拒/合法键生效/显示核对",
     "fixtureId": "FX-CUSTOM-M8", "capabilityIds": ["P01"], "driverScript": "cases/focus.cjs",
     "timeout": 300, "sourceClause": "20261215代码Prompt§5/P01"},
    {"caseId": "L2.UI.IO08.late_response_owner", "title": "P03：跨报表迟到回包归属（reconcile+HTTP错误分支）",
     "fixtureId": "FX-CHART", "capabilityIds": ["P03"], "driverScript": "cases/focus.cjs",
     "timeout": 420, "sourceClause": "20261215代码Prompt§5/P03"},
    {"caseId": "L2.UI.CT08.clarification_recovery", "title": "P04：澄清问题权威恢复（三分支+补答原任务）",
     "fixtureId": "FX-TEXT", "capabilityIds": ["P04"], "driverScript": "cases/focus.cjs",
     "timeout": 420, "sourceClause": "20261215代码Prompt§5/P04"},
]

SUITES = {
    "quick": QUICK_CASES,
    "capability": CAPABILITY_CASES,
    "interaction": INTERACTION_CASES,
    "manual": [],   # 手工UI行：本轮以ED05（quick）与驱动适配覆盖；其余留待分批
    "data": [],
    "transitions": [],
    "combinations": [],
    "context": [],
    "focus": FOCUS_CASES,
    "model-smoke": [c for c in REAL_CASES if c["caseId"] == "L2.REAL.SMOKE.trial_live"],
    "real-quick": [c for c in REAL_CASES if c["caseId"] != "L2.REAL.SMOKE.trial_live"],
}


def all_registered(layer: int | None = None, mode: str | None = None) -> list[dict]:
    out = []
    for suite, cases in SUITES.items():
        for c in cases:
            c = dict(c)
            c.setdefault("suite", suite)
            c["layer"] = 2
            c["mode"] = "real" if suite == "model-smoke" or c["caseId"].startswith("L2.REAL.") else "fake"
            if layer is not None and c["layer"] != layer:
                continue
            if mode is not None and c["mode"] != mode:
                continue
            out.append(c)
    return out


def select_cases(layer: int, mode: str, suite: str, case_id: str | None) -> list[dict]:
    if case_id:
        pool = all_registered()
        matched = [c for c in pool if c["caseId"] == case_id]
        if not matched:
            raise KeyError(f"未知caseId：{case_id}")
        c = matched[0]
        # T06/A：mode与case冲突立即拒绝（禁止fake服务跑real名义case，反之亦然）
        if c.get("mode") != mode:
            raise KeyError(f"mode冲突：{case_id} 注册为 {c.get('mode')}，请求为 {mode}")
        if c.get("layer") != layer:
            raise KeyError(f"layer冲突：{case_id} 注册为 L{c.get('layer')}，请求为 L{layer}")
        return matched
    if suite == "all":
        pool = [c for c in all_registered(mode=mode)]
        if not pool:
            raise KeyError(f"该模式无注册case：mode={mode}")
        return pool
    if suite not in SUITES:
        raise KeyError(f"未知suite：{suite}（可选：{sorted(SUITES)}）")
    cases = SUITES[suite]
    if not cases:
        return []
    for c in cases:
        cmode = "real" if (suite == "model-smoke" or c["caseId"].startswith("L2.REAL.")) else "fake"
        if cmode != mode:
            raise KeyError(f"suite {suite} 含 {cmode} 名义用例，与请求 mode={mode} 冲突")
    return [dict(c) for c in cases]
