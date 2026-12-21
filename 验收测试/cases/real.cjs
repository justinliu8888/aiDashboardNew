// G4 real 轨驱动（真实模型 glm-5.3-flash，真UI真渲染）。
// 20261215 二次复审（R22/R25/R27）：
//  - Apply 绑真实 /apply 响应回执（R22，见 lib/driver-kit.cjs applyPending）。
//  - M8 判分用 lib/assertions.cjs 单一实现（R27）；红色按生效线主体色红语义（R25）。
//  - 背景 computed 定位 [data-item-id="cust-note"] .report-text（R27）。
'use strict';
const fs = require('fs');
const path = require('path');
const kit = require('../lib/driver-kit.cjs');
const assertions = require('../lib/assertions.cjs');

const CASE = kit.argOf('--case') || '';
const EVIDENCE = kit.argOf('--evidence-dir') || '/tmp/real-evidence';
const TEMPLATE_FILE = kit.argOf('--template-file') || '';
const TEMPLATE = TEMPLATE_FILE ? JSON.parse(fs.readFileSync(TEMPLATE_FILE, 'utf-8')) : null;
const REPLY_LOG = [];

let currentPage = null;
const _origOpen = kit.openReportPage;
kit.openReportPage = async function (browser, reportId, opts) {
  const opened = await _origOpen(browser, reportId, opts);
  currentPage = opened.page;
  return opened;
};

function baseMeta(extra) {
  return Object.assign({ caseId: CASE, mode: 'real', attemptId: 'attempt-01' }, extra || {});
}
function rec(results, name, ok, detail, requirement, expected) {
  kit.rec(results, name, ok, detail, requirement, expected);
}

// 基线合法性门槛（T03/B）
async function requireLegalBaseline(results, template, targetId) {
  const probePage = await currentPage.context().newPage();
  try {
    await probePage.goto(`${kit.BASE()}/trial-render.html`, { waitUntil: 'load', timeout: 20000 });
    const evidence = await probePage.evaluate(async (payload) => {
      await window.TrialRenderPage.render(payload);
      await window.TrialRenderPage.settle();
      return window.TrialRenderPage.collect(payload.targetId);
    }, { template, targetId });
    const okStage = evidence && evidence.stage === 'ok' && evidence.ok === true;
    rec(results, '基线合法性（产品trial-render真渲染）', okStage,
      `stage=${evidence && evidence.stage} ok=${evidence && evidence.ok}`,
      'T03/B', '夹具基线先过产品真实校验');
    return okStage;
  } finally {
    await probePage.close();
  }
}

async function sendReal(page, message, timeout = 300000) {
  REPLY_LOG.push({ role: 'user', text: message, at: new Date().toISOString() });
  const r = await kit.sendViaUI(page, message, timeout);
  if (r.session && r.session.lastAgentMsg) {
    REPLY_LOG.push({ role: 'agent', text: r.session.lastAgentMsg, at: new Date().toISOString() });
  }
  return r;
}

// 真实模型证据（T08/C）
async function requireModelEvidence(results, r, label) {
  const auth = r.authority || {};
  const traceId = auth.traceId || (auth.result && auth.result.traceId) || null;
  if (!traceId) {
    rec(results, `${label}.真实模型Trace证据`, false,
      `本轮by-message无traceId`, 'T08/C');
    return null;
  }
  const trace = await kit.api('GET', `/api/traces/${traceId}?user=tester&afterSeq=0&limit=200`).catch(() => null);
  const finished = (trace && trace.events || []).filter(e => e.stage === 'model_finished');
  rec(results, `${label}.真实模型Trace证据（model_finished≥1）`, finished.length >= 1,
    `traceId=${traceId} model_finished=${finished.length}`, 'T08/C');
  return traceId;
}

// R22：Apply 绑真实响应回执（driver-kit.applyPending 返回 responseReceipt）
async function applyVerified(page, results, label) {
  const out = await kit.applyPending(page);
  const receipt = out.responseReceipt || {};
  rec(results, `${label}.Apply真实响应回执（HTTP成功+proposal/revision一致）`,
    out.receiptVerified === true && out.httpOk === true
    && String(receipt.proposalId) === String(out.applied.proposalId)
    && Number(receipt.proposalRevision) === Number(out.applied.proposalRevision)
    && Number(receipt.appliedVersion) > 0,
    `http=${out.httpOk} receipt=${JSON.stringify({ p: receipt.proposalId, r: receipt.proposalRevision, v: receipt.appliedVersion, changed: receipt.changed })}`,
    'R22', '核对服务器实际Apply回执，非提交前草案自证');
  return out;
}

async function remoteState(page) {
  const rid = await kit.activeId(page);
  return kit.api('GET', `/api/reports/${rid}`);
}
function shotFor(meta) {
  return async (step, phase, purpose) => {
    if (!currentPage) return;
    return kit.makeShooter(currentPage, EVIDENCE, meta)(step, phase, purpose);
  };
}

// ---------------------------------------------------------------------------
// L2.REAL.SMOKE.trial_live
// ---------------------------------------------------------------------------
async function caseSmoke(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'SMOKE真模型', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  await shot('01', 'baseline', '发送前基线（首系列非红起点）');
  const base = await remoteState(page);
  const r = await sendReal(page, '把第一条曲线改成红色，第二条和数据都不要动');
  rec(results, 'SMOKE.真实模型返回（草案或澄清）', !!(r.pending || r.session.pendingQuestion),
    `pending=${!!r.pending} question=${!!r.session.pendingQuestion}`, 'G4 model-smoke');
  await requireModelEvidence(results, r, 'SMOKE');
  await shot('02', 'proposal_preview', r.pending ? '真实模型草案' : '回复/澄清');
  if (!r.pending) { await context.close(); return; }
  const preview = await kit.previewPending(page);
  rec(results, 'SMOKE.真实渲染凭据', !!(preview && preview.verification && preview.verification.status === 'rendered'),
    preview && preview.verification ? preview.verification.status : '无预览', 'K14');
  await applyVerified(page, results, 'SMOKE');
  const after = await remoteState(page);
  rec(results, 'SMOKE.应用后版本推进', after.version === base.version + 1,
    `v${base.version}→v${after.version}`, 'R12');
  await kit.reloadAndSettle(page);
  const full = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  const s0 = full.series[0] || {}, s1 = full.series[1] || {};
  rec(results, 'SMOKE.第一条曲线红（线主体生效色语义）',
    assertions.isRedHue(assertions.effectiveLineStrokeColor(s0)),
    `线色=${assertions.effectiveLineStrokeColor(s0)}`, 'C14/T05/R27');
  rec(results, 'SMOKE.第二条生效色未变（#4272ff精确）',
    kit.strictValueEqual(assertions.effectiveLineStrokeColor(s1), '#4272ff'),
    `线色=${assertions.effectiveLineStrokeColor(s1)}`, 'T05');
  rec(results, 'SMOKE.完整数据不变',
    kit.strictSeqEqual(s0.data, [3, 0, 7]) && kit.strictSeqEqual(s1.data, [90, 91, 92]),
    `s0=${JSON.stringify(s0.data)} s1=${JSON.stringify(s1.data)}`, 'C14');
  await shot('03', 'applied', '应用后');
  await shot('04', 'reopened', '刷新后重读');
  await context.close();
}

// ---------------------------------------------------------------------------
// L2.REAL.X06.relative.base：第一段比现在大两号 16→18
// ---------------------------------------------------------------------------
async function caseX06(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'X06相对增量', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  const base = await remoteState(page);
  const blk1 = base.template.sections[0].text.blocks[0];
  rec(results, 'X06.前置第一段16px', (blk1.style || {}).fontSize === 16, `fontSize=${(blk1.style || {}).fontSize}`, '03§3');
  await shot('01', 'baseline', '基线（16px）');
  const r = await sendReal(page, '第一段比现在大两号');
  rec(results, 'X06.相对表述产生草案', !!r.pending, r.pending ? r.pending.summary : `question=${!!r.session.pendingQuestion}`, 'X06');
  await requireModelEvidence(results, r, 'X06');
  await shot('02', 'proposal_preview', '草案/澄清');
  if (!r.pending) { await context.close(); return; }
  const preview = await kit.previewPending(page);
  rec(results, 'X06.预览真实渲染', !!(preview && preview.verification && preview.verification.status === 'rendered'),
    preview && preview.verification ? preview.verification.status : '无预览', 'K14');
  await applyVerified(page, results, 'X06');
  const after = await remoteState(page);
  const nb1 = after.template.sections[0].text.blocks[0], nb2 = after.template.sections[0].text.blocks[1];
  rec(results, 'X06.第一段16→18', (nb1.style || {}).fontSize === 18, `fontSize=${(nb1.style || {}).fontSize}`, 'X06');
  rec(results, 'X06.第二段逐字段不变', JSON.stringify(nb2) === JSON.stringify(base.template.sections[0].text.blocks[1]), '逐字段', '共同不变项');
  rec(results, 'X06.B卡不变', JSON.stringify(after.template.sections[1]) === JSON.stringify(base.template.sections[1]), 'B卡整卡', '共同不变项');
  await shot('03', 'applied', '应用后');
  await kit.reloadAndSettle(page);
  const re = await remoteState(page);
  rec(results, 'X06.刷新后重读仍为18', ((re.template.sections[0].text.blocks[0] || {}).style || {}).fontSize === 18, '', 'T10');
  await shot('04', 'reopened', '刷新后');
  await context.close();
}

// ---------------------------------------------------------------------------
// L2.REAL.CP01.same_turn.O1：柱转折线并第一条红（同句）
// ---------------------------------------------------------------------------
async function caseCP01(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'CP01同句组合', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  const base = await remoteState(page);
  await shot('01', 'baseline', '柱状基线（首系列非红#7c3aed）');
  const r = await sendReal(page, '把这张柱状图改成折线图，第一条曲线用红色，第二条曲线保持原色别动');
  rec(results, 'CP01.同句组合草案', !!r.pending, r.pending ? r.pending.summary : `question=${!!r.session.pendingQuestion}`, 'CP01');
  await requireModelEvidence(results, r, 'CP01');
  await shot('02', 'proposal_preview', '草案');
  if (!r.pending) { await context.close(); return; }
  const preview = await kit.previewPending(page);
  rec(results, 'CP01.预览真实渲染', !!(preview && preview.verification && preview.verification.status === 'rendered'),
    preview && preview.verification ? preview.verification.status : '无预览', 'K14');
  await applyVerified(page, results, 'CP01');
  await kit.reloadAndSettle(page);
  const full = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  rec(results, 'CP01.图型已转折线', full && full.series.every(s => s.type === 'line'),
    full ? full.series.map(s => s.type).join(',') : '无实例', 'G04');
  const s0 = full.series[0] || {}, s1 = full.series[1] || {};
  rec(results, 'CP01.第一条线主体红', assertions.isRedHue(assertions.effectiveLineStrokeColor(s0)),
    `线色=${assertions.effectiveLineStrokeColor(s0)}`, 'C14/T05/R27');
  rec(results, 'CP01.第二条原色精确保持（#4272ff）',
    kit.strictValueEqual(assertions.effectiveLineStrokeColor(s1), '#4272ff'),
    `线色=${assertions.effectiveLineStrokeColor(s1)}`, 'T05');
  rec(results, 'CP01.完整原数据保留', kit.strictSeqEqual(s0.data, [3, 0, 7]) && kit.strictSeqEqual(s1.data, [90, 91, 92]),
    `s0=${JSON.stringify(s0.data)} s1=${JSON.stringify(s1.data)}`, 'CP01');
  await shot('03', 'applied', '应用后');
  await shot('04', 'reopened', '刷新后');
  await context.close();
}

// ---------------------------------------------------------------------------
// L2.REAL.M8.V.O3（判分=lib/assertions.cjs 单一实现）
// ---------------------------------------------------------------------------
const M8_TEXT = '请一次性处理这张组合卡：左边柱状温度子图改成折线图；第一条曲线用红色；纵轴标题叫“温度℃”；右边说明组件整体背景改为浅灰#eeeeee；说明文字字号改成18；隐藏左边子图的标题；右边说明第一段文字改成“离线样例”；最后只把左子图的线宽改成3。';
const M8_REQS = ['req1左图改line', 'req2第一series红', 'req3纵轴名温度℃', 'req4说明整体背景#eeeeee',
                 'req5说明字号18', 'req6隐藏左子图标题', 'req7右说明第一段改离线样例', 'req8左子图线宽3'];

function m8JudgeAll(base, after, results, stage) {
  const j = assertions.m8Judge(base, after);
  M8_REQS.forEach((rid, i) => {
    rec(results, `M8.${stage}.${rid}`, j[`req${i + 1}`],
      `${stage}=${j[`req${i + 1}`] ? '满足' : '未满足'}`, rid);
  });
  rec(results, `M8.${stage}.无关右图不变`, j.untouched, `right=${j.untouched}`, '共同不变项');
  rec(results, `M8.${stage}.外层layout不变`, j.outer, `outer=${j.outer}`, '共同不变项');
  rec(results, `M8.${stage}.左图数据/轴分类不变`, j.leftDataUnchanged, `leftData=${j.leftDataUnchanged}`, '共同不变项');
  rec(results, `M8.${stage}.说明第二块（未要求）不变`, j.noteBlk2Unchanged, `blk2=${j.noteBlk2Unchanged}`, '共同不变项');
  return j;
}

async function caseM8(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'M8复合', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  const base = await remoteState(page);
  const legal = await requireLegalBaseline(results, base.template, 'comp-a');
  if (!legal) {
    rec(results, 'M8.逐要求判分', null, '基线非法，前置失败未调用模型', 'T03');
    await shot('01', 'baseline', '基线（非法，未发模型）');
    await context.close();
    return;
  }
  await shot('01', 'baseline', '合法基线（trial-render stage=ok）');
  const r = await sendReal(page, M8_TEXT, 700000);
  rec(results, 'M8.复合请求返回草案', !!r.pending, r.pending ? r.pending.summary.slice(0, 90) : `reply=${(r.session.lastAgentMsg || '').slice(0, 80)}`, '03§6.3');
  await requireModelEvidence(results, r, 'M8');
  await shot('02', 'proposal_preview', '复合草案');
  if (!r.pending) {
    rec(results, 'M8.逐要求判分', false, '无草案：逐要求未到达', '03§6.3');
    await context.close();
    return;
  }
  const preview = await kit.previewPending(page);
  const cand = preview && preview.componentAfter;
  const fakeAfter = { template: { sections: [{ custom: { items: cand && cand.custom ? cand.custom.items : [] }, layout: cand ? cand.layout : {} }] } };
  m8JudgeAll(base, fakeAfter, results, '候选');
  await shot('03', 'proposal_preview', '预览弹窗');
  await applyVerified(page, results, 'M8');
  const after = await remoteState(page);
  m8JudgeAll(base, after, results, '应用后');
  await shot('04', 'applied', '应用后画布');
  await kit.reloadAndSettle(page);
  const re = await remoteState(page);
  m8JudgeAll(base, re, results, '刷新后');
  // R27：背景 computed 定位说明组件文本容器
  const cs = await page.evaluate(() => {
    const note = document.querySelector('.paper-component[data-component-id="comp-a"] [data-item-id="cust-note"] .report-text, .paper-component[data-select="comp-a"] [data-item-id="cust-note"] .report-text');
    if (!note) return { found: false, backgroundColor: null };
    return { found: true, backgroundColor: getComputedStyle(note).backgroundColor };
  });
  rec(results, 'M8.背景computed style为rgb(238,238,238)', !!(cs && cs.found && cs.backgroundColor === 'rgb(238, 238, 238)'),
    `computed=${cs ? cs.backgroundColor : null} found=${cs ? cs.found : null}`, 'T04/R27', '定位[data-item-id=cust-note] .report-text');
  await shot('05', 'reopened', '刷新后画布');
  await context.close();
}

// ---------------------------------------------------------------------------
// L2.REAL.X07.explicit_first.base / all_text / CT08.clarification_recovery
// ---------------------------------------------------------------------------
async function caseX07First(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'X07明确局部', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  const base = await remoteState(page);
  await shot('01', 'baseline', '基线（两段，蓝/绿）');
  const r = await sendReal(page, '只把第一段文字颜色改为#ff0000，第二段和其他内容都不动');
  rec(results, 'X07.明确局部出草案', !!r.pending, r.pending ? r.pending.summary : `question=${!!r.session.pendingQuestion}`, 'X07');
  await requireModelEvidence(results, r, 'X07');
  await shot('02', 'proposal_preview', '草案');
  if (!r.pending) { await context.close(); return; }
  const preview = await kit.previewPending(page);
  rec(results, 'X07.预览真实渲染', !!(preview && preview.verification && preview.verification.status === 'rendered'),
    preview && preview.verification ? preview.verification.status : '无预览', 'K14');
  await applyVerified(page, results, 'X07');
  const after = await remoteState(page);
  const b1 = after.template.sections[0].text.blocks[0] || {};
  const b2 = after.template.sections[0].text.blocks[1] || {};
  rec(results, 'X07.第一段#ff0000精确', String((b1.style || {}).color || '').toLowerCase() === '#ff0000',
    `color=${(b1.style || {}).color}`, 'X07', '用户明确#ff0000→精确比较');
  rec(results, 'X07.第二段逐字段不变', JSON.stringify(b2) === JSON.stringify(base.template.sections[0].text.blocks[1]), '逐字段', '共同不变项');
  rec(results, 'X07.B卡不变', JSON.stringify(after.template.sections[1]) === JSON.stringify(base.template.sections[1]), 'B卡整卡', '共同不变项');
  await shot('03', 'applied', '应用后');
  await kit.reloadAndSettle(page);
  const re = await remoteState(page);
  rec(results, 'X07.刷新后重读仍#ff0000', String(((re.template.sections[0].text.blocks[0] || {}).style || {}).color || '').toLowerCase() === '#ff0000', '', 'T10');
  await shot('04', 'reopened', '刷新后');
  await context.close();
}

async function caseX07All(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'X07整体改色', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  await shot('01', 'baseline', '基线');
  const r = await sendReal(page, '这个文本组件的所有段落都改为#ff0000');
  rec(results, 'X07ALL.出草案', !!r.pending, r.pending ? r.pending.summary : `question=${!!r.session.pendingQuestion}`, 'X07');
  await requireModelEvidence(results, r, 'X07ALL');
  await shot('02', 'proposal_preview', '草案');
  if (!r.pending) { await context.close(); return; }
  await applyVerified(page, results, 'X07ALL');
  const after = await remoteState(page);
  const blocks = after.template.sections[0].text.blocks || [];
  rec(results, 'X07ALL.所有段#ff0000', blocks.every(b => String((b.style || {}).color || '').toLowerCase() === '#ff0000'),
    blocks.map(b => (b.style || {}).color).join(','), 'X07');
  await shot('03', 'applied', '应用后');
  await kit.reloadAndSettle(page);
  await shot('04', 'reopened', '刷新后');
  await context.close();
}

async function caseCT08Real(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'CT08恢复real', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  const base = await remoteState(page);
  await shot('01', 'baseline', '两段基线');
  const r = await sendReal(page, '把这张卡文字改成红色');
  const hasQ = !!(r.session && r.session.pendingQuestion);
  rec(results, 'CT08real.歧义是否触发澄清（记录实际行为）', true,
    hasQ ? `进入问题态 questionId=${r.session.pendingQuestion.questionId}` : '模型直接出草案（记录实际行为，不判误写）', 'CT08real');
  await shot('02', 'proposal_preview', hasQ ? '澄清问题' : '直接草案');
  if (!hasQ) {
    rec(results, 'CT08real.问题态恢复', null, '前序未进入澄清问题态，恢复检查未到达', 'CT08real', 'NOT_REACHED');
    if (r.pending) rec(results, 'CT08real.直接草案语义记录', true, `记录待人工复核：${(r.pending.summary || '').slice(0, 80)}`, 'CT08real');
    await context.close();
    return;
  }
  const origRequestId = r.authority && r.authority.requestId;
  const origQuestionId = r.session.pendingQuestion.questionId;
  await kit.reloadAndSettle(page);
  const restored = await kit.waitFor(async () => page.evaluate(() => {
    const s = ensureReportAssistant().component;
    return s.pendingQuestion ? { pq: s.pendingQuestion } : null;
  }), 15000);
  rec(results, 'CT08real.刷新后问题恢复（P04权威）', !!(restored && restored.pq
    && restored.pq.questionId === origQuestionId && restored.pq.requestId === origRequestId),
    restored ? JSON.stringify(restored.pq) : '未恢复', 'CT08real/P04', '恢复且ID一致');
  await shot('03', 'reopened', '刷新后问题态');
  const r2 = await sendReal(page, '第一段');
  const clar = (r2.authority && r2.authority.requestId) ? null : null;
  rec(results, 'CT08real.补答完成原任务', !!r2.pending, r2.pending ? r2.pending.summary : `reply=${(r2.session.lastAgentMsg || '').slice(0, 60)}`, 'CT08real');
  if (r2.pending) {
    await applyVerified(page, results, 'CT08real');
    const after = await remoteState(page);
    const b1 = after.template.sections[0].text.blocks[0] || {};
    const b2 = after.template.sections[0].text.blocks[1] || {};
    rec(results, 'CT08real.只改第一段',
      assertions.isRedHue(String((b1.style || {}).color || '')) && JSON.stringify(b2) === JSON.stringify(base.template.sections[0].text.blocks[1]),
      `b1=${(b1.style || {}).color}`, 'CT08real');
    await shot('04', 'applied', '补答应用后');
    await shot('05', 'reopened', '刷新后');
  }
  await context.close();
}

const RUNNERS = {
  'L2.REAL.SMOKE.trial_live': caseSmoke,
  'L2.REAL.X06.relative.base': caseX06,
  'L2.REAL.CP01.same_turn.O1': caseCP01,
  'L2.REAL.M8.V.O3': caseM8,
  'L2.REAL.CT08.base': caseCT08Real,
  'L2.REAL.X07.explicit_first.base': caseX07First,
  'L2.REAL.X07.all_text.base': caseX07All,
  'L2.REAL.CT08.clarification_recovery': caseCT08Real,
};

(async () => {
  if (!RUNNERS[CASE]) {
    console.log(JSON.stringify({ ok: false, fatal: `未知case ${CASE}` }));
    process.exit(3);
  }
  const results = [];
  const meta = baseMeta();
  fs.mkdirSync(EVIDENCE, { recursive: true });
  const playwright = require('playwright');
  try {
    const browser = await playwright.chromium.launch({ channel: 'chrome', headless: true });
    try {
      await RUNNERS[CASE](browser, results, meta, shotFor(meta));
    } finally {
      await browser.close();
    }
  } catch (err) {
    kit.rec(results, '执行未捕获异常', false, `${err.message}`, '驱动');
    console.error('FATAL', err.stack || err.message);
  }
  fs.writeFileSync(path.join(EVIDENCE, '观测.json'),
    JSON.stringify({ caseId: CASE, meta, results, conversation: REPLY_LOG }, null, 2));
  fs.writeFileSync(path.join(EVIDENCE, '对话记录.json'), JSON.stringify(REPLY_LOG, null, 2));
  kit.finalize(results, { caseId: CASE, evidenceDir: EVIDENCE });
})().catch(e => {
  console.error('FATAL-TOP', e.stack || e.message);
  console.log(JSON.stringify({ ok: false, fatal: e.message, caseId: CASE }));
  process.exit(2);
});
