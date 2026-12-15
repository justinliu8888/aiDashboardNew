// G3 fake quick 七条阻断用例（04 §6）。每条独立可跑：
//   node cases/quick.cjs --case <caseId> --base-url <url> --evidence-dir <dir> --template-file <json>
// 前置到达才推进；前置失败后续检查记 NOT_REACHED（03/06 共同规则）。
'use strict';
const fs = require('fs');
const path = require('path');
const kit = require('../lib/driver-kit.cjs');

const CASE = kit.argOf('--case') || '';
const EVIDENCE = kit.argOf('--evidence-dir') || '/tmp/quick-evidence';
const TEMPLATE_FILE = kit.argOf('--template-file') || '';
const TEMPLATE = TEMPLATE_FILE ? JSON.parse(fs.readFileSync(TEMPLATE_FILE, 'utf-8')) : null;

function baseMeta(extra) {
  return Object.assign({ caseId: CASE, mode: 'fake', attemptId: 'attempt-01' }, extra || {});
}

function slug(id) { return id.replace(/[^A-Za-z0-9_.-]/g, '_'); }

// 候选工具：声明温度槽位+图表引用（与产品 fake 模型同构的最小合法候选）。
function slotComponent(component, slotId = 'temperatureTrend') {
  const c = JSON.parse(JSON.stringify(component));
  c.dataSlots = c.dataSlots || [{
    id: slotId, label: '温度趋势数据集', description: '展示智能体声明的模拟温度时间序列',
    shape: 'line', valueType: 'rows', required: true, format: 'text',
    precision: 1, unit: '℃', persisted: true,
  }];
  const refs = (c.slotReferences || []).filter(r => r.slot !== 'chart');
  refs.push({ path: [], slot: 'chart', slotId, targetType: c.type });
  c.slotReferences = refs;
  return c;
}

function seriesDataOf(full, index) {
  const s = (full && full.series || [])[index];
  return s && Array.isArray(s.data) ? s.data : null;
}

// T10：统一使用 kit 严格比较（0/null/类型不混），不再 Number() 强转。
const numbersEqual = kit.strictSeqEqual;
function firstDiff(a, b) {
  if (!Array.isArray(a) || !Array.isArray(b)) return -2;
  for (let i = 0; i < Math.min(a.length, b.length); i++) {
    if (!kit.strictValueEqual(a[i], b[i])) return i;
  }
  return a.length === b.length ? -1 : Math.min(a.length, b.length);
}

// ---------------------------------------------------------------------------
// L2.UI.W08.line.valid：真页面创建/保存/选中，新卡serverId正确，刷新同数据
// ---------------------------------------------------------------------------
async function caseW08(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'W08新建卡验收', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId;
  await shot('01', 'baseline', '操作前画布（仅锚点卡）');
  const beforeSections = await page.evaluate(() => state.template.sections.length);

  // 点空白格添加入口 → 18类型表单 → 创建
  await page.click('.canvas-add[data-action="component-add"][data-x="2"][data-y="1"]');
  await page.waitForSelector('#new-component-form', { timeout: 10000 });
  await page.fill('#new-component-form [name=title]', '新折线卡');
  await page.selectOption('#new-component-form [name=type]', 'line');
  await shot('02', 'created', '创建表单已填写（line类型）');
  await page.click('[data-action="component-create"]');
  const newSection = await kit.waitFor(async () => page.evaluate(() => {
    const s = state.template.sections.find(x => x.title === '新折线卡');
    return s ? { id: s.id, type: s.type } : null;
  }), 10000);
  kit.rec(results, 'W08.新卡进入定义', !!newSection && newSection.type === 'line',
    newSection ? JSON.stringify(newSection) : '未找到新卡定义', 'W08', 'sections出现line型新卡');
  if (!newSection) return finishEarly(context, results);

  await kit.selectCard(page, newSection.id);
  const selectedOk = await page.evaluate(id => {
    const card = document.querySelector(`.paper-component[data-select="${id}"]`);
    return !!(card && card.classList.contains('selected'));
  }, newSection.id);
  kit.rec(results, 'W08.新卡可选中', !!selectedOk, `selected=${newSection.id}`, 'W08');
  await shot('03', 'created', '新卡已创建并选中');

  // 页面保存 → 服务端出现同ID section
  await page.click('[data-action="save"]');
  const saved = await kit.waitFor(async () => {
    try {
      const remote = await kit.api('GET', `/api/reports/${created.reportId}`);
      return remote.template.sections.find(s => s.id === newSection.id) || null;
    } catch (e) { return null; }
  }, 20000);
  kit.rec(results, 'W08.服务端持久化同ID新卡', !!saved, saved ? 'v' + saved.id : '保存后服务端未见新卡', 'W08', '真实serverId一致');
  await shot('04', 'applied', '页面保存后（含新卡）');

  await kit.reloadAndSettle(page);
  const afterReload = await page.evaluate(id => {
    const s = state.template.sections.find(x => x.id === id);
    const card = document.querySelector(`.paper-component[data-select="${id}"]`);
    return { exists: !!s, type: s && s.type, cardVisible: !!card, sections: state.template.sections.length };
  }, newSection.id);
  kit.rec(results, 'W08.刷新后卡片与数据一致',
    afterReload.exists && afterReload.cardVisible && afterReload.sections === beforeSections + 1,
    JSON.stringify(afterReload), 'W08', '刷新同数据');
  await shot('05', 'reopened', '刷新后画布（新卡仍在）');
  await context.close();
}

// ---------------------------------------------------------------------------
// L2.UI.C02.tail128.valid：128点纯样式修改，前/预览/刷新全量一致；尾差可判
// ---------------------------------------------------------------------------
async function caseC02(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'C02尾差验收', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  const baseFull = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  const baseS0 = seriesDataOf(baseFull, 0), baseS1 = seriesDataOf(baseFull, 1);
  kit.rec(results, 'C02.基线128点全量采集',
    baseS0 && baseS0.length === 128 && baseS1 && baseS1.length === 128,
    `s0=${baseS0 && baseS0.length} s1=${baseS1 && baseS1.length}`, 'C02/03§5', '每series完整128点（非64点摘要）');
  await shot('01', 'baseline', '操作前128点基线');

  const target = await page.evaluate(() => state.template.sections.find(s => s.id === 'comp-a'));
  const candidate = JSON.parse(JSON.stringify(target));
  candidate.options.series[0].lineStyle = Object.assign({}, candidate.options.series[0].lineStyle, { color: '#ff0000' });
  candidate.options.series[0].itemStyle = { color: '#ff0000' };
  await kit.seedTurns([{ content: JSON.stringify({ kind: 'candidate', reply: '已把第一条曲线改为红色。请预览确认。', summary: '第一条曲线改红', componentAfter: candidate } )}]);

  await kit.sendViaUI(page, '第一条曲线改成红色，第二条和数据都别动');
  const pending = await kit.fetchPending(page);
  kit.rec(results, 'C02.草案生成', !!pending, pending ? `r${pending.proposalRevision}` : '无草案', 'C02');
  // 确认前：画布数据必须不变
  const beforeApply = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  kit.rec(results, 'C02.确认前画布128点不变',
    numbersEqual(seriesDataOf(beforeApply, 0), baseS0) && numbersEqual(seriesDataOf(beforeApply, 1), baseS1),
    '确认前全量比对', '共同不变项');
  await shot('02', 'proposal_preview', '草案待确认（预览前）');

  const preview = await kit.previewPending(page);
  kit.rec(results, 'C02.预览真实渲染', !!(preview && preview.verification && preview.verification.status === 'rendered'),
    preview && preview.verification ? preview.verification.status : '无预览', 'K14/05§3');
  // 真实点开预览弹窗（UI入口），弹窗内实例也应为128点
  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  const dialogFull = await kit.readChartFull(page, '#assistant-display-preview .chart-example');
  kit.rec(results, 'C02.预览弹窗128点与基线一致',
    numbersEqual(seriesDataOf(dialogFull, 0), baseS0) && numbersEqual(seriesDataOf(dialogFull, 1), baseS1),
    dialogFull && dialogFull.series ? `弹窗s0=${(seriesDataOf(dialogFull, 0) || []).length}` : '弹窗无实例', 'C02');
  await shot('03', 'proposal_preview', '预览弹窗（128点候选）');

  await page.click('[data-assistant-action="apply-display"]');
  await kit.waitFor(async () => page.evaluate(() => document.body.innerText.includes('展示草案已应用')), 20000);
  await kit.reloadAndSettle(page);
  const afterFull = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  const aS0 = seriesDataOf(afterFull, 0), aS1 = seriesDataOf(afterFull, 1);
  kit.rec(results, 'C02.应用后刷新128点数据完整一致',
    numbersEqual(aS0, baseS0) && numbersEqual(aS1, baseS1),
    `s0=${aS0 && aS0.length}/s1=${aS1 && aS1.length}`, 'C02/03§5', '全量一致');
  const c0 = kit.effectiveSeriesColor(afterFull.series[0]);
  const c1 = kit.effectiveSeriesColor(afterFull.series[1]);
  kit.rec(results, 'C02.仅第一条变红（生效色）', kit.isExplicitRed(c0) && !kit.isExplicitRed(c1),
    `生效色s0=${c0} s1=${c1}`, 'C02/T05', '第一条红第二条不动；不得宽泛/#ff/识色');
  await shot('04', 'applied', '应用后画布（红）');
  await shot('05', 'reopened', '刷新后画布');
  // 判分器自证：比较器必须能识别第65点差异（不是截断比较）
  const diffIdx = firstDiff(baseS0 || [], baseS1 || []);
  kit.rec(results, 'C02.尾差比较器有效（第65点差异可判）', diffIdx >= 64,
    `firstDiff(s0,s1)=${diffIdx}`, '03§5特别验收>64点尾差', '差异索引≥64');
  await context.close();
}

// ---------------------------------------------------------------------------
// L2.UI.PV01.base：24→48点预览；三时点画布24点；确认刷新48点等预览
// ---------------------------------------------------------------------------
async function casePV01(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'PV01预览隔离验收', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');

  // 基线候选：昨日24点
  const baseTarget = await page.evaluate(() => state.template.sections.find(s => s.id === 'comp-a'));
  const baseCandidate = slotComponent(baseTarget);
  await kit.seedTurns([{ content: JSON.stringify({ kind: 'candidate', reply: '已生成24点基线。请预览确认。', summary: '昨日温度趋势', componentAfter: baseCandidate, supply: { period: 'yesterday' } } )}]);
  await kit.sendViaUI(page, '显示昨日温度趋势（模拟数据）');
  await kit.applyPending(page);
  const canvasBase = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  const base24 = seriesDataOf(canvasBase, 0);
  kit.rec(results, 'PV01.基线24点落画布', base24 && base24.length === 24, `len=${base24 && base24.length}`, 'PV01', '正式画布24点');
  await shot('01', 'baseline', '基线24点正式画布');

  // 48点候选：显式48h窗口
  const cur = await page.evaluate(() => state.template.sections.find(s => s.id === 'comp-a'));
  const c48 = slotComponent(cur);
  await kit.seedTurns([{ content: JSON.stringify({ kind: 'candidate', reply: '已生成48点候选。请预览确认。', summary: '两日温度趋势', componentAfter: c48, supply: { window: { start: '2026-12-01T00:00:00+08:00', end: '2026-12-03T00:00:00+08:00' } } } )}]);
  await kit.sendViaUI(page, '改成12月1日到3日每小时的趋势');
  const pending48 = await kit.fetchPending(page);
  kit.rec(results, 'PV01.48点草案待确认', !!pending48, pending48 ? `r${pending48.proposalRevision}` : '无', 'PV01');

  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  const dlgFull = await kit.readChartFull(page, '#assistant-display-preview .chart-example');
  const dlg48 = seriesDataOf(dlgFull, 0);
  kit.rec(results, 'PV01.弹窗48点', dlg48 && dlg48.length === 48, `len=${dlg48 && dlg48.length}`, 'PV01', '弹窗48点');
  meta.proposalId = pending48 && pending48.proposalId; meta.proposalRevision = pending48 && pending48.proposalRevision;
  await shot('02', 'proposal_preview', '预览弹窗打开中（48点）');
  // 打开中：正式画布仍24点
  const during = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  kit.rec(results, 'PV01.预览打开中正式画布仍24点', numbersEqual(seriesDataOf(during, 0), base24), `len=${(seriesDataOf(during, 0) || []).length}`, 'PV01/R11');
  // 强制重画正式画布
  await page.evaluate(() => render());
  await page.waitForTimeout(400);
  const redrawn = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  kit.rec(results, 'PV01.强制重画后正式画布仍24点', numbersEqual(seriesDataOf(redrawn, 0), base24), '强制render后', 'PV01');
  await shot('03', 'proposal_preview', '弹窗打开+强制重画（画布24/弹窗48）');
  // 关闭后
  await page.click('[data-action="close"]');
  await kit.waitFor(async () => page.evaluate(() => document.querySelector('#overlay').hidden), 10000);
  const closed = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  kit.rec(results, 'PV01.关闭后正式画布仍24点', numbersEqual(seriesDataOf(closed, 0), base24), '关闭弹窗后', 'PV01');
  await shot('04', 'proposal_preview', '预览关闭后（画布24点）');

  // 再开并确认
  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  await page.click('[data-assistant-action="apply-display"]');
  await kit.waitFor(async () => page.evaluate(() => document.body.innerText.includes('展示草案已应用')), 20000);
  await kit.reloadAndSettle(page);
  const after = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  const after48 = seriesDataOf(after, 0);
  kit.rec(results, 'PV01.确认刷新后48点等于预览', numbersEqual(after48, dlg48) && after48.length === 48,
    `len=${after48 && after48.length}`, 'PV01', '刷新48点完整等预览');
  await shot('05', 'applied', '应用后48点');
  await shot('06', 'reopened', '刷新后48点');
  await context.close();
}

// ---------------------------------------------------------------------------
// L2.UI.PV03.base：未应用r1续修r2；旧弹窗确认r1被拒STALE_REVISION；零增版
// ---------------------------------------------------------------------------
async function casePV03(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'PV03过期修订验收', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  const v0 = (await kit.api('GET', `/api/reports/${created.reportId}`)).version;

  const target = await page.evaluate(() => state.template.sections.find(s => s.id === 'comp-a'));
  const r1 = JSON.parse(JSON.stringify(target));
  r1.options.series[0].lineStyle = Object.assign({}, r1.options.series[0].lineStyle, { color: '#ff0000' });
  const r2 = JSON.parse(JSON.stringify(target));
  r2.options.series[0].lineStyle = Object.assign({}, r2.options.series[0].lineStyle, { width: 4 });
  // r1/r2 均预脚本化：第一弹出r1（UI入口），第二弹出r2（API续修入口）
  await kit.seedTurns([
    { content: JSON.stringify({ kind: 'candidate', reply: '已把第一条曲线改红。请预览确认。', summary: '改红', componentAfter: r1 } )},
    { content: JSON.stringify({ kind: 'candidate', reply: '已加粗线宽到4。请预览确认。', summary: '线宽4', componentAfter: r2 } )},
  ]);
  await kit.sendViaUI(page, '第一条曲线改红');
  const p1 = await kit.fetchPending(page);
  kit.rec(results, 'PV03.r1草案', !!p1, p1 ? `r${p1.proposalRevision}` : '无', 'PV03');

  // 打开r1旧弹窗
  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  meta.proposalId = p1 && p1.proposalId; meta.proposalRevision = p1 && p1.proposalRevision;
  await shot('01', 'proposal_preview', 'r1旧弹窗打开中');
  // 经真实chat API产生r2（另一入口续修）
  const msgId = 'm-pv03-r2-' + Date.now();
  await kit.api('POST', `/api/reports/${created.reportId}/component/chat`,
    { message: '线宽调粗到4', clientMessageId: msgId, targetId: 'comp-a' });
  const p2 = await kit.waitFor(async () => kit.fetchPending(page).then(p => p && p.proposalRevision > p1.proposalRevision ? p : null), 20000);
  kit.rec(results, 'PV03.续修r2已受理', !!p2, p2 ? `r${p2.proposalRevision}` : 'r2未出现', 'PV03/K18');
  await shot('02', 'proposal_preview', 'r2已到（旧弹窗仍开）');

  // 旧弹窗确认r1 → STALE_REVISION，零增版
  await page.click('[data-assistant-action="apply-display"]');
  const errText = await kit.waitFor(async () => page.evaluate(() => {
    const el = document.querySelector('#assistant-review-error');
    return el && el.textContent.trim() ? el.textContent.trim() : null;
  }), 15000);
  const versionAfterStale = (await kit.api('GET', `/api/reports/${created.reportId}`)).version;
  kit.rec(results, 'PV03.旧弹窗确认被拒（STALE提示）',
    !!errText && /STALE|过期|不是当前|失效/.test(errText), errText || '未见错误提示', 'PV03', '明确STALE_REVISION/失效提示');
  kit.rec(results, 'PV03.拒绝零增版', versionAfterStale === v0, `version=${versionAfterStale}`, 'PV03', '零增版');
  await shot('03', 'proposal_preview', '旧弹窗错误提示（STALE）');
  // 关闭重开 → 确认r2成功
  await page.click('[data-action="close"]');
  await kit.waitFor(async () => page.evaluate(() => document.querySelector('#overlay').hidden), 10000);
  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  await page.click('[data-assistant-action="apply-display"]');
  await kit.waitFor(async () => page.evaluate(() => document.body.innerText.includes('展示草案已应用')), 20000);
  const versionApplied = (await kit.api('GET', `/api/reports/${created.reportId}`)).version;
  kit.rec(results, 'PV03.重开后确认r2成功且只增一版', versionApplied === v0 + 1, `version=${versionApplied}`, 'PV03', '不能暗应用r2/恰好一版');
  await shot('04', 'applied', 'r2应用成功');
  await kit.reloadAndSettle(page);
  const appliedState = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  kit.rec(results, 'PV03.刷新后r2生效（宽度4）', appliedState && appliedFullWidth(appliedState, 4), '', 'PV03');
  await shot('05', 'reopened', '刷新后r2生效');
  await context.close();
}

function appliedFullWidth(full, w) {
  return full && full.series[0] && full.series[0].lineStyle && Number(full.series[0].lineStyle.width) === Number(w);
}

// ---------------------------------------------------------------------------
// L2.UI.IO06.base：首delta后刷新→按真实messageId找回；生成一次；可继续预览确认
// ---------------------------------------------------------------------------
async function caseIO06(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'IO06断流找回验收', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  const target = await page.evaluate(() => state.template.sections.find(s => s.id === 'comp-a'));
  const cand = JSON.parse(JSON.stringify(target));
  cand.options.series[0].lineStyle = Object.assign({}, cand.options.series[0].lineStyle, { color: '#178666' });
  await kit.seedTurns([{ content: JSON.stringify({ kind: 'candidate', reply: '已生成绿色草案。请预览确认。', summary: '改绿', componentAfter: cand } )}]);

  // 捕获真实clientMessageId + 首delta
  let capturedBody = null;
  await page.on('request', r => {
    if (r.url().includes('/component/chat/stream')) {
      try { capturedBody = JSON.parse(r.postData()); } catch (e) { /* ignore */ }
    }
  });
  await kit.api('POST', '/api/system/test-support/arm-chunked-generation', { delayMs: 60, holdMs: 2500 });
  await page.fill('#chat-input', '把第一条曲线改成绿色');
  await page.press('#chat-input', 'Enter');
  const firstDelta = await kit.waitFor(async () => page.evaluate(() => {
    const el = document.querySelector('[data-output-body]');
    return el && el.textContent.trim().length > 0 ? el.textContent.trim().length : null;
  }), 20000);
  kit.rec(results, 'IO06.首delta已到达', firstDelta !== null, `outputLen=${firstDelta}`, 'IO06/K27');
  await shot('01', 'baseline', '首delta可见（流式输出面板）');
  const cmid = capturedBody && capturedBody.clientMessageId;
  kit.rec(results, 'IO06.捕获真实clientMessageId', !!cmid, cmid || '未捕获请求体', 'IO06', '真实messageId（非空ID）');

  // 流中断（刷新），后台继续
  await page.reload({ waitUntil: 'domcontentloaded', timeout: 30000 });
  const record = await kit.waitFor(async () => {
    if (!cmid) return null;
    try {
      const r = await kit.api('GET', `/api/reports/${created.reportId}/component/requests/by-message/${cmid}`);
      return r.status === 'COMPLETED' ? r : null;
    } catch (e) { return null; }
  }, 30000);
  kit.rec(results, 'IO06.按messageId找回COMPLETED终态', !!record, record ? `requestId=${record.requestId} status=${record.status}` : '未找回', 'IO06');
  if (record) {
    meta.requestId = record.requestId;
    // 生成次数一次：trace中model_started恰一次
    const trace = await kit.api('GET', `/api/traces/${record.traceId}?user=tester&afterSeq=0&limit=200`);
    const starts = (trace.events || []).filter(e => e.stage === 'model_started').length;
    kit.rec(results, 'IO06.生成次数恰一次', starts === 1, `model_started=${starts}`, 'IO06', '无二次生成');
    await kit.reloadAndSettle(page);
    // 页面恢复待确认草案（syncAgentSession）
    const restored = await kit.waitFor(async () => kit.fetchPending(page), 20000);
    kit.rec(results, 'IO06.页面恢复待确认草案', !!restored, restored ? `${restored.proposalId} r${restored.proposalRevision}` : '未恢复', 'IO06', '同request/proposal终态');
    await shot('02', 'reopened', '刷新后恢复草案卡片');
    // 继续预览/确认
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    await shot('03', 'proposal_preview', '找回后预览弹窗');
    await page.click('[data-assistant-action="apply-display"]');
    const applied = await kit.waitFor(async () => page.evaluate(() => document.body.innerText.includes('展示草案已应用')), 20000);
    kit.rec(results, 'IO06.找回后可继续确认', !!applied, applied ? '应用成功' : '应用失败', 'IO06');
    await shot('04', 'applied', '找回后应用成功');
  } else {
    for (const n of ['IO06.生成次数恰一次', 'IO06.页面恢复待确认草案', 'IO06.找回后可继续确认']) {
      kit.rec(results, n, null, '前置未找回', '');
    }
  }
  await context.close();
}

// ---------------------------------------------------------------------------
// L2.UI.ED05.base：改绑定条件不重查不能Apply；重查后映射/全数据正确
// ---------------------------------------------------------------------------
async function caseED05(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'ED05绑定新鲜度验收', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  await shot('01', 'baseline', '绑定基线（24点avg）');
  const baseFull = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  const baseLen = (seriesDataOf(baseFull, 0) || []).length;

  // 打开数据页签与绑定编辑器
  await page.click('#inspector-data-tab');
  await page.waitForSelector('[data-binding-action="open"]', { timeout: 10000 });
  await page.click('[data-binding-action="open"]');
  await page.waitForSelector('.modal.binding-dialog', { timeout: 10000 });
  await shot('02', 'baseline', '绑定编辑器打开（已绑定输入）');
  // 修改聚合 avg→max（不重查）
  await page.selectOption('[data-binding-query="aggregation"]', 'max');
  const staleHint = await kit.waitFor(async () => page.evaluate(() => {
    const el = document.querySelector('#binding-query-status');
    return el && /待查询|重新预览|配置变更/.test(el.textContent) ? el.textContent.trim() : null;
  }), 8000);
  kit.rec(results, 'ED05.改条件后提示需重新查询', !!staleHint, staleHint || '未见待查询提示', 'ED05/B24');
  // 不重查直接尝试应用：apply按钮不禁用（仅querying时禁用），点击后被新鲜度校验阻止
  await page.click('#modal-actions [data-binding-action="apply"]').catch(() => {});
  const err = await kit.waitFor(async () => page.evaluate(() => {
    const el = document.querySelector('#binding-error');
    return el && el.textContent.trim() ? el.textContent.trim() : null;
  }), 8000);
  const blocked = !!err && /请先成功查询|空结果不能替代/.test(err);
  kit.rec(results, 'ED05.不重查Apply被阻止（新鲜度错误可见）', blocked,
    `err=${err || '（未见错误，编辑器可能已关闭）'}`, 'ED05', '旧querySignature不能应用');
  const stillOpen = await page.evaluate(() => !!document.querySelector('.modal.binding-dialog'));
  kit.rec(results, 'ED05.阻止后编辑器未关闭（未半提交）', stillOpen, `dialogOpen=${stillOpen}`, 'ED05');
  await shot('03', 'proposal_preview', '改条件未重查（Apply不可用）');
  // 重查成功 → 应用
  await page.click('[data-binding-action="query"]');
  const qok = await kit.waitFor(async () => page.evaluate(() => {
    const el = document.querySelector('#binding-query-status');
    return el && /样例查询完成/.test(el.textContent) ? el.textContent.trim() : null;
  }), 15000);
  kit.rec(results, 'ED05.重查成功', !!qok, qok || '查询未完成', 'ED05');
  await shot('04', 'proposal_preview', '重查完成（状态可见）');
  const applyBtnOk = await page.evaluate(() => {
    const b = document.querySelector('#modal-actions [data-binding-action="apply"]');
    return b && !b.disabled;
  });
  kit.rec(results, 'ED05.重查后Apply可用', !!applyBtnOk, `disabled=${!applyBtnOk}`, 'ED05');
  const previewRows = await page.evaluate(() => {
    const el = document.querySelector('#binding-data-preview');
    return el ? el.textContent.slice(0, 200) : '';
  });
  await page.click('#modal-actions [data-binding-action="apply"]');
  const applied = await kit.waitFor(async () => page.evaluate(() => document.querySelector('.modal.binding-dialog') ? null : true), 15000);
  kit.rec(results, 'ED05.重查后Apply成功关闭', !!applied, applied ? '编辑器关闭' : '未关闭', 'ED05');
  // 刷新后画布映射/全数据正确：max聚合下画布数据应与基线不同且行数一致
  await kit.reloadAndSettle(page);
  const after = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  const aLen = (seriesDataOf(after, 0) || []).length;
  const changed = !numbersEqual(seriesDataOf(after, 0), seriesDataOf(baseFull, 0));
  kit.rec(results, 'ED05.重查后全数据正确（max≠avg且行数不变）', changed && aLen === baseLen,
    `len=${aLen}/${baseLen} changed=${changed} preview=${previewRows.slice(0, 80)}`, 'ED05', '映射/全数据正确');
  const remote = await kit.api('GET', `/api/reports/${created.reportId}`);
  const q = (((remote.template.sections[0].dataBindings || {}).inputs || [])[0] || {}).query || {};
  kit.rec(results, 'ED05.绑定落库为新签名（max）', q.aggregation === 'max', `aggregation=${q.aggregation}`, 'ED05/B24');
  await shot('05', 'applied', '应用后画布（max）');
  await shot('06', 'reopened', '刷新后画布');
  await context.close();
}

// ---------------------------------------------------------------------------
// L2.UI.HR08.base：R1旧运行归档24点不被现画布12点污染
// ---------------------------------------------------------------------------
async function caseHR08(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'HR08归档隔离验收', template: TEMPLATE, owner: 'tester' });
  const reportId = created.reportId;
  meta.reportId = reportId;
  const { context, page } = await kit.openReportPage(browser, reportId);
  await kit.selectCard(page, 'comp-a');
  // 前置（夹具布置，允许API）：确认画布为24点窗口
  const canvasBase = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  const base24 = seriesDataOf(canvasBase, 0);
  kit.rec(results, 'HR08.前置画布24点', base24 && base24.length === 24, `len=${base24 && base24.length}`, 'HR08');
  await shot('01', 'baseline', '发布前画布24点');

  // 页面真实按钮发布R1（进入报表列表页点击发布入口）
  await page.click('[data-action="save"]');
  await kit.waitFor(async () => page.evaluate(() => !pendingReportSaves || pendingReportSaves.size === 0), 20000);
  const version = (await kit.api('GET', `/api/reports/${reportId}`)).version;
  await page.evaluate(() => navigate('policy'));
  await page.waitForSelector(`[data-publication-action="publish"][data-report="${reportId}"]`, { timeout: 15000 });
  await page.click(`[data-publication-action="publish"][data-report="${reportId}"]`);
  await page.waitForSelector('#publication-form textarea[name=comment]', { timeout: 10000 });
  await page.fill('#publication-form textarea[name=comment]', 'HR08第一次发布');
  await page.click('#modal-actions button[type=submit][form="publication-form"]');
  const pub1 = await kit.waitFor(async () => {
    const pubs = await kit.api('GET', `/api/reports/${reportId}/publications`);
    return pubs.publications.length === 1 ? pubs.publications[0] : null;
  }, 15000);
  kit.rec(results, 'HR08.发布R1（页面按钮）', !!pub1, pub1 ? `${pub1.publicationId} v${pub1.designVersion}` : '未发布', 'HR08/CP20');
  await page.click('[data-action="close"]').catch(() => {});
  // 页面真实按钮运行 run1
  await page.evaluate(() => navigate('policy'));
  const moreBtn = await page.waitForSelector(`details.publication-more:has([data-publication-action="run"][data-report="${reportId}"]) summary`, { timeout: 10000 });
  await moreBtn.click();
  await page.click(`[data-publication-action="run"][data-report="${reportId}"]`);
  const confirmBtn = await kit.waitFor(async () => {
    const b = await page.$('[data-publication-action="confirm"]');
    return b || null;
  }, 10000);
  if (confirmBtn) await confirmBtn.click();
  const run1 = await kit.waitFor(async () => {
    const runs = await kit.api('GET', `/api/reports/${reportId}/simulation-runs`);
    return runs.runs.length === 1 ? runs.runs[0] : null;
  }, 20000);
  kit.rec(results, 'HR08.运行run1完成且无失败槽（completed且failures=[]）',
    !!run1 && run1.status === 'completed' && Array.isArray(run1.failures) && run1.failures.length === 0,
    run1 ? `${run1.run_id} ${run1.status} failures=${JSON.stringify(run1.failures || [])}` : '无run',
    'HR08/R25/T10', '正常分支不得接受completed_with_failures');
  const run1Detail = await kit.api('GET', `/api/reports/${reportId}/simulation-runs/${run1.run_id}`);
  const run1Series = (((run1Detail.result || {}).components || {})['comp-a'] || {});
  const run1Rows = (run1Series.materialized && run1Series.materialized.options
    && run1Series.materialized.options.series && run1Series.materialized.options.series[0].data) || [];
  kit.rec(results, 'HR08.run1归档完整24点', run1Rows.length === 24, `rows=${run1Rows.length}`, 'HR08', '原归档全量保存');
  await shot('02', 'applied', 'R1/run1已发布运行');

  // 人工换绑定窗为12点——服务契约前置（API布置夹具；非UI动作，不冒充UI覆盖）
  kit.rec(results, 'HR08.[服务契约]换窗夹具经API布置', true, 'POST /definitions 换12点窗（不冒充UI动作）', 'T10');
  const cur = (await kit.api('GET', `/api/reports/${reportId}`)).template;
  cur.sections[0].dataBindings.inputs[0].query.end = '2026-12-01T12:00';
  await kit.api('POST', `/api/reports/${reportId}/definitions`, { template: cur, baseVersion: version, summary: 'HR08换12点窗' });
  // [服务契约]第二次发布/运行为前置布置（被测动作=页面查看旧run详情）
  kit.rec(results, 'HR08.[服务契约]R2/run2经API布置', true, 'POST publications/simulation-runs', 'T10');
  const pub2 = await kit.api('POST', `/api/reports/${reportId}/publications`,
    { designVersion: version + 1, comment: 'HR08第二次发布', activate: true, enable: true });
  await kit.api('POST', `/api/reports/${reportId}/simulation-runs`, {});
  // 页面查看旧run1：弹窗显示24点归档
  await page.evaluate(() => navigate('runs'));
  await page.waitForSelector(`[data-publication-action="run-view"][data-run="${run1.run_id}"]`, { timeout: 15000 });
  await page.click(`[data-publication-action="run-view"][data-run="${run1.run_id}"]`);
  await kit.waitFor(async () => page.evaluate(() => {
    const m = document.querySelector('#overlay:not([hidden]) .modal');
    return m && m.innerText.includes('运行') ? true : null;
  }), 15000);
  const run1Chart = await kit.readChartFull(page, '#overlay:not([hidden]) #publication-preview .chart-example');
  const shown = seriesDataOf(run1Chart, 0) || [];
  kit.rec(results, 'HR08.旧run详情弹窗显示归档24点', shown.length === 24 && numbersEqual(shown, run1Rows),
    `shown=${shown.length}/archived=${run1Rows.length}`, 'HR08', '旧run用冻结物化结果');
  await shot('03', 'reopened', '旧run1详情（24点归档）');
  await page.click('[data-action="close"]').catch(() => {});
  // 现画布12点
  await page.evaluate(() => navigate('design'));
  await kit.reloadAndSettle(page);
  const canvasNow = await kit.readChartFull(page, kit.canvasSelector('comp-a'));
  const now12 = seriesDataOf(canvasNow, 0);
  kit.rec(results, 'HR08.现画布12点与归档互不污染',
    now12 && now12.length === 12 && !numbersEqual(now12, run1Rows),
    `canvas=${now12 && now12.length}`, 'HR08', '两个来源都留证');
  await shot('04', 'reopened', '现画布12点');
  await context.close();
}

function finishEarly(context, results) {
  context.close().then(() => kit.finalize(results, { caseId: CASE, evidenceDir: EVIDENCE }));
}

// ---------------------------------------------------------------------------
const RUNNERS = {
  'L2.UI.W08.line.valid': caseW08,
  'L2.UI.C02.tail128.valid': caseC02,
  'L2.UI.PV01.base': casePV01,
  'L2.UI.PV03.base': casePV03,
  'L2.UI.IO06.base': caseIO06,
  'L2.UI.ED05.base': caseED05,
  'L2.UI.HR08.base': caseHR08,
};

// 每个case函数自建context；shot通过延迟绑定的currentPage工作。
let currentPage = null;
const _origOpen = kit.openReportPage;
kit.openReportPage = async function (browser, reportId, opts) {
  const opened = await _origOpen(browser, reportId, opts);
  currentPage = opened.page;
  return opened;
};
function makeShotFor(meta) {
  return async function shot(step, phase, purpose) {
    if (!currentPage) return;
    return kit.makeShooter(currentPage, EVIDENCE, meta)(step, phase, purpose);
  };
}

(async () => {
  if (!RUNNERS[CASE]) {
    console.error(JSON.stringify({ ok: false, fatal: `未知case ${CASE}` }));
    process.exit(3);
  }
  const results = [];
  const meta = baseMeta();
  fs.mkdirSync(EVIDENCE, { recursive: true });
  const playwright = require('playwright');
  try {
    const browser = await playwright.chromium.launch({ channel: 'chrome', headless: true });
    try {
      await RUNNERS[CASE](browser, results, meta, makeShotFor(meta));
    } finally {
      await browser.close();
    }
  } catch (err) {
    kit.rec(results, '执行未捕获异常', false, `${err.message}`, '驱动');
    console.error('FATAL', err.stack || err.message);
  }
  fs.writeFileSync(path.join(EVIDENCE, '观测.json'), JSON.stringify({ caseId: CASE, meta, results }, null, 2));
  kit.finalize(results, { caseId: CASE, evidenceDir: EVIDENCE });
})().catch(e => {
  console.error('FATAL-TOP', e.stack || e.message);
  console.log(JSON.stringify({ ok: false, fatal: e.message, caseId: CASE }));
  process.exit(2);
});
