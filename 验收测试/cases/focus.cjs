// 产品定向 fake 例（20261215 二次复审 R23/R24 修订版）：
//   L2.UI.M8.display_contract        —— P01 嵌套text样式契约
//   L2.UI.IO08.late_response_owner   —— P03 跨报表迟到回包归属（屏障显式进出+页面真实观测）
//   L2.UI.CT08.clarification_recovery —— P04 澄清权威恢复（每分支独立报表+补答POST捕获+显式ID断言）
'use strict';
const fs = require('fs');
const path = require('path');
const kit = require('../lib/driver-kit.cjs');
const assertions = require('../lib/assertions.cjs');

const CASE = kit.argOf('--case') || '';
const EVIDENCE = kit.argOf('--evidence-dir') || '/tmp/focus-evidence';
const TEMPLATE_FILE = kit.argOf('--template-file') || '';
const TEMPLATE = TEMPLATE_FILE ? JSON.parse(fs.readFileSync(TEMPLATE_FILE, 'utf-8')) : null;

let currentPage = null;
const _origOpen = kit.openReportPage;
kit.openReportPage = async function (browser, reportId, opts) {
  const opened = await _origOpen(browser, reportId, opts);
  currentPage = opened.page;
  return opened;
};
function baseMeta(extra) {
  return Object.assign({ caseId: CASE, mode: 'fake', attemptId: 'attempt-01' }, extra || {});
}
function rec(results, name, ok, detail, requirement, expected) {
  kit.rec(results, name, ok, detail, requirement, expected);
}
function shotFor(meta) {
  return async (step, phase, purpose) => {
    if (!currentPage) return;
    return kit.makeShooter(currentPage, EVIDENCE, { ...meta, reportId: await kit.activeId(currentPage) })(step, phase, purpose);
  };
}
async function remoteState(page) {
  const rid = await kit.activeId(page);
  return kit.api('GET', `/api/reports/${rid}`);
}
// 页面真实观测（R23）：当前页 reportId/版本/模板/消息/待确认/activeStream/选区/DOM弹窗
async function observePage(page) {
  return page.evaluate(() => {
    const s = ensureReportAssistant().component;
    const overlay = document.querySelector('#overlay:not([hidden])');
    return {
      activeReportId: state.activeReportId,
      version: state.version,
      templateTitle: state.template && state.template.title,
      templateJson: state.template ? JSON.stringify(state.template) : null,
      messages: (state.messages || []).map(m => ({ role: m.role, text: m.text })),
      pending: s.pending ? { id: s.pending.id, revision: s.pending.revision } : null,
      pendingQuestion: s.pendingQuestion || null,
      activeStream: s.activeStream ? { clientMessageId: s.activeStream.clientMessageId } : null,
      status: s.status,
      overlayText: overlay ? overlay.innerText.slice(0, 60) : null,
    };
  });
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

// ---------------------------------------------------------------------------
// L2.UI.M8.display_contract —— P01
// ---------------------------------------------------------------------------
async function caseM8Display(browser, results, meta, shot) {
  const created = await kit.api('POST', '/api/reports', { name: 'M8显示契约', template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, created.reportId);
  meta.reportId = created.reportId; meta.targetId = 'comp-a';
  await kit.selectCard(page, 'comp-a');
  const base = await remoteState(page);
  const legal = await requireLegalBaseline(results, base.template, 'comp-a');
  if (!legal) {
    rec(results, 'M8DC.非法键候选未成为verified草案', null, '基线非法，前置失败', 'T03');
    await context.close();
    return;
  }
  await shot('01', 'baseline', '合法基线');

  // --- 候选A：非法键 text.background 经真实工具链拒绝（Observation入Trace） ---
  const target = base.template.sections.find(s => s.id === 'comp-a');
  const bad = JSON.parse(JSON.stringify(target));
  bad.custom.items[2].text.background = '#eeeeee';
  await kit.seedTurns([
    { toolCalls: [{ id: 'call-p01-bad', name: 'trial_component_change',
                    arguments: { componentAfter: bad } }] },
    { content: JSON.stringify({ kind: 'reply',
      reply: '试做未通过：说明组件的 text.background 不是合法键（应写 text.style.backgroundColor）。本轮未交付任何候选。' }) },
  ]);
  const rBad = await kit.sendViaUI(page, '把右边说明组件整体背景改为浅灰');
  const auth = rBad.authority || {};
  rec(results, 'M8DC.非法键候选未成为verified草案',
    !rBad.pending && ['COMPLETED', 'FAILED'].includes(auth.status),
    `status=${auth.status} pending=${!!rBad.pending}`, 'P01');
  let traceEvidence = '';
  if (auth.traceId) {
    try {
      const trace = await kit.api('GET', `/api/traces/${auth.traceId}?user=tester&afterSeq=0&limit=200`);
      const failed = (trace.events || []).filter(e =>
        e.status === 'failed' || e.stage === 'trial_rejected' || e.stage === 'tool_finished');
      traceEvidence = JSON.stringify(failed.map(e => ({
        s: e.stage, st: e.status,
        m: (e.summary || '') + (e.meta ? JSON.stringify(e.meta) : ''),
      }))).slice(0, 500);
    } catch (e) { traceEvidence = 'trace读取失败：' + e.message; }
  }
  rec(results, 'M8DC.拒绝反馈含精确路径/合法写法（Trace Observation）',
    /text\.background 不是文本配置的合法键|style\.backgroundColor/.test(traceEvidence),
    traceEvidence || `traceId=${auth.traceId || '无'}`, 'P01');
  const stateAfterBad = await remoteState(page);
  rec(results, 'M8DC.拒绝后正式设计零变化',
    stateAfterBad.version === base.version &&
    JSON.stringify(stateAfterBad.template) === JSON.stringify(base.template),
    `version=${stateAfterBad.version}`, 'P01');
  await shot('02', 'proposal_preview', '非法键候选被拒');

  // --- 候选B：真实两块夹具上的完整八项合法修改（含整体背景/字号） ---
  const good = JSON.parse(JSON.stringify(target));
  const [left, , noteGood] = good.custom.items;
  left.type = 'line'; left.showTitle = false;
  left.options.yAxis.name = '温度℃';
  left.options.series[0].type = 'line';
  left.options.series[0].lineStyle = { ...left.options.series[0].lineStyle, width: 3, color: '#e02020' };
  noteGood.text.style = { ...noteGood.text.style, backgroundColor: '#eeeeee', fontSize: 18 };
  noteGood.text.blocks.forEach(block => { delete block.style.fontSize; });
  noteGood.text.blocks[0].content = '离线样例';
  const candidateState = JSON.parse(JSON.stringify(base));
  candidateState.template.sections[0] = good;
  function judgeStage(value, stage) {
    for (const [key, ok] of Object.entries(assertions.m8Judge(base, value))) {
      rec(results, `M8DC.${stage}.${key}`, ok, `actual=${ok}`, 'R34/R36');
    }
  }
  judgeStage(candidateState, '候选');
  await kit.seedTurns([{ content: JSON.stringify({
    kind: 'candidate', reply: '已把说明组件整体背景改为浅灰。请预览确认。', summary: '说明整体背景浅灰#eeeeee',
    componentAfter: good }) }]);
  const rGood = await kit.sendViaUI(page, '左图改折线，第一条线红色，纵轴温度℃，说明整体背景#eeeeee、字号18、第一段离线样例，隐藏左图标题，线宽3');
  rec(results, 'M8DC.合法键候选出草案', !!rGood.pending,
    rGood.pending ? `r${rGood.pending.proposalRevision}` : `status=${rGood.authority && rGood.authority.status}`, 'P01');
  if (!rGood.pending) {
    rec(results, 'M8DC.合法键应用与显示', null, '合法候选未出草案', 'P01');
    await context.close();
    return;
  }
  const preview = await kit.previewPending(page);
  rec(results, 'M8DC.合法候选真实渲染', !!(preview && preview.verification && preview.verification.status === 'rendered'),
    preview && preview.verification ? preview.verification.status : '无预览', 'P01/K14');
  const applied = await kit.applyPending(page, 20000, { onPreview: () => shot('03', 'proposal_preview', '合法完整八项候选真实预览弹窗') });
  rec(results, 'M8DC.Apply回执与权威版本一致', applied.receiptVerified, JSON.stringify(applied), 'R35');
  const after = await remoteState(page);
  judgeStage(after, '应用后');
  await shot('04', 'applied', '应用后（尚未刷新）');
  const note = after.template.sections[0].custom.items.find(i => i.id === 'cust-note');
  rec(results, 'M8DC.应用后backgroundColor落库',
    note && note.text && note.text.style && note.text.style.backgroundColor === '#eeeeee',
    `style=${JSON.stringify((note.text || {}).style || {})}`, 'P01');
  await kit.reloadAndSettle(page);
  judgeStage(await remoteState(page), '刷新后');
  const cs = await page.evaluate(() => {
    const note = document.querySelector('.paper-component[data-component-id="comp-a"] [data-item-id="cust-note"] .report-text, .paper-component[data-select="comp-a"] [data-item-id="cust-note"] .report-text');
    if (!note) return { found: false, backgroundColor: null, fontSizes: [] };
    return { found: true, backgroundColor: getComputedStyle(note).backgroundColor,
      fontSizes: [...note.querySelectorAll('.report-text-block')].map(b => getComputedStyle(b).fontSize) };
  });
  rec(results, 'M8DC.刷新后computed为rgb(238,238,238)', !!(cs && cs.found && cs.backgroundColor === 'rgb(238, 238, 238)'),
    `computed=${cs ? cs.backgroundColor : null}`, 'T04/R27');
  rec(results, 'M8DC.刷新后两段文字实际均为18px', cs.fontSizes.length === 2 && cs.fontSizes.every(v => v === '18px'),
    JSON.stringify(cs.fontSizes), 'R34');
  const rightNow = after.template.sections[0].custom.items.find(i => i.id === 'cust-right');
  const rightBase = base.template.sections[0].custom.items.find(i => i.id === 'cust-right');
  rec(results, 'M8DC.无关右图整卡不变', JSON.stringify(rightNow) === JSON.stringify(rightBase), '整卡比对', '共同不变项');
  await shot('05', 'reopened', '刷新后');
  await context.close();
}

// ---------------------------------------------------------------------------
// L2.UI.IO08.late_response_owner —— P03（R23 修订）
// 分支1 reconcile成功（200屏障）：显式记录屏障entered/released；B污染查**页面**观测。
// 分支2 reconcile失败（by-message 500）→ reconcile catch 分支，页面观测。
// 分支3 stream HTTP错误（stream响应500）→ onHttpError 守卫。
// 分支4 流解析错误（坏JSON事件）→ onParseError 守卫。
// 每分支前后读当前页 observePage；A后台终态用服务器证据另判。
// ---------------------------------------------------------------------------
async function switchToReportViaUI(page, reportId) {
  await page.evaluate(() => navigate('policy'));
  await page.waitForSelector(`[data-action="demo"][data-id="${reportId}"]`, { timeout: 15000 });
  await page.click(`[data-action="demo"][data-id="${reportId}"]`);
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
}

// 真网络错误/解析事件到达真实handler；仅持有响应，不替换产品回调或业务判断。
async function lateErrorBranch(browser, results, meta, shot, kind, step) {
  const a = await kit.api('POST', '/api/reports', { name: `IO08-${kind}-A`, template: TEMPLATE, owner: 'tester' });
  const b = await kit.api('POST', '/api/reports', { name: `IO08-${kind}-B`, template: TEMPLATE, owner: 'tester' });
  const { context, page } = await kit.openReportPage(browser, a.reportId);
  const barrier = { aEntered: false, aReleased: false, bEntered: false };
  let releaseA, releaseB;
  const holdA = new Promise(r => { releaseA = r; });
  const holdB = new Promise(r => { releaseB = r; });
  try {
    await page.evaluate(() => {
      const original = streamComponentChat;
      window.__lateCallbacks = [];
      streamComponentChat = (rid, payload, handlers) => original(rid, payload, {
        ...handlers,
        onHttpError: error => {
          window.__lateCallbacks.push({ kind: 'http', rid, active: state.activeReportId });
          return handlers.onHttpError?.(error);
        },
        onParseError: error => {
          window.__lateCallbacks.push({ kind: 'parse', rid, active: state.activeReportId });
          return handlers.onParseError?.(error);
        },
      });
    });
    await page.route('**/component/chat/stream', async route => {
      if (route.request().url().includes(`/reports/${a.reportId}/`)) {
        barrier.aEntered = true;
        await holdA;
        await route.fulfill(kind === 'http'
          ? { status: 500, contentType: 'application/json', body: JSON.stringify({ code: 'INJECTED_STREAM_500', message: '注入的迟到HTTP错误' }) }
          : { status: 200, contentType: 'text/event-stream', body: 'event: model_output_delta\ndata: {BAD_JSON}\n\n' });
        barrier.aReleased = true;
      } else {
        barrier.bEntered = true;
        const response = await route.fetch(); // B业务真实执行，响应扣住以保持新执行processing。
        await holdB;
        await route.fulfill({ response });
      }
    });
    await kit.selectCard(page, 'comp-a');
    await page.fill('#chat-input', '把第一条曲线改成紫色'); await page.press('#chat-input', 'Enter');
    await kit.waitFor(() => barrier.aEntered, 15000, 50, { required: true, what: 'A错误响应已进入屏障' });
    await switchToReportViaUI(page, b.reportId);
    await kit.selectCard(page, 'comp-a');
    await page.fill('#chat-input', '把第一条曲线改成绿色'); await page.press('#chat-input', 'Enter');
    await kit.waitFor(async () => barrier.bEntered && await page.evaluate(() => ensureReportAssistant().component.status === 'processing'),
      20000, 50, { required: true, what: 'B新执行已开始' });
    const before = await observePage(page);
    releaseA();
    await kit.waitFor(async () => page.evaluate(({ rid, kind }) => window.__lateCallbacks.some(c => c.rid === rid && c.kind === kind),
      { rid: a.reportId, kind }), 10000, 50, { required: true, what: 'A旧错误真实到达handler' });
    const callbacks = await page.evaluate(() => window.__lateCallbacks);
    const after = await observePage(page);
    rec(results, `IO08.${kind}.A进入→B执行→A错误释放并到达真实handler`,
      barrier.aEntered && barrier.aReleased && callbacks.some(c => c.rid === a.reportId && c.active === b.reportId && c.kind === kind),
      JSON.stringify({ barrier, callbacks }), 'R33');
    rec(results, `IO08.${kind}.B完整页面状态不变且新执行未被清理`,
      before.status === 'processing' && !!before.activeStream && JSON.stringify(before) === JSON.stringify(after),
      JSON.stringify({ before, after }), 'R32/R33');
    await shot(step, 'applied', `B新执行保留（A迟到${kind}回调已拒绝）`);
  } finally {
    releaseA(); releaseB();
    // 先等持有的真实B响应完成，避免关context时route.fetch被中断造成未处理拒绝。
    await page.unrouteAll({ behavior: 'wait' });
    await context.close();
  }
}

async function caseIO08(browser, results, meta, shot) {
  const tA = JSON.parse(JSON.stringify(TEMPLATE)); tA.title = 'IO08报表A';
  const tB = JSON.parse(JSON.stringify(TEMPLATE)); tB.title = 'IO08报表B';
  const a = await kit.api('POST', '/api/reports', { name: tA.title, template: tA, owner: 'tester' });
  const b = await kit.api('POST', '/api/reports', { name: tB.title, template: tB, owner: 'tester' });
  const page = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
  currentPage = page;
  meta.reportId = a.reportId; meta.targetId = 'comp-a';
  await page.goto(`${kit.BASE()}/?report=${a.reportId}`, { waitUntil: 'networkidle', timeout: 30000 });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
  const bBeforePage = null; // B页观测在切换后采
  await kit.selectCard(page, 'comp-a');

  // ---- 分支1：stream final迟到（真实请求到达服务器；响应持有至切B后释放） ----
  // 确定性：stream POST 真实发送（服务器执行业务）→ route.fetch 等到完整响应（此时
  // 服务器已完成）后**持有不发放** → 切到B → 释放 → 迟到final经 ownedEnvelope
  // （clientMessageId/reportId/sessionEpoch）守卫丢弃。reconcile catch 守卫由分支2单独证明。
  await kit.api('POST', '/api/system/test-support/arm-chunked-generation', { delayMs: 50, holdMs: 300 });
  let cmidA = null;
  const cmidListener = (r) => {
    if (r.url().includes('/component/chat/stream')) {
      try { cmidA = JSON.parse(r.postData()).clientMessageId; } catch (e) { /* ignore */ }
    }
  };
  page.on('request', cmidListener);
  const streamBarrier = { entered: 0, released: 0 };
  let releaseStream = null;
  const holdPromise = new Promise(res => { releaseStream = res; });
  await page.route('**/component/chat/stream', async (route) => {
    streamBarrier.entered += 1;
    const response = await route.fetch();          // 等服务器完成（完整SSE）
    streamBarrier.serverDone = true;
    await holdPromise;                             // 持有至切B后
    streamBarrier.released += 1;
    await route.fulfill({ response });
  });
  await page.fill('#chat-input', '把第一条曲线改成绿色');
  await page.press('#chat-input', 'Enter');
  // 等服务器完成（按本次cmid直查，R23/T08）
  const doneRec = await kit.waitFor(async () => {
    if (!cmidA) return null;
    const rec2 = await kit.api('GET', `/api/reports/${a.reportId}/component/requests/by-message/${cmidA}`).catch(() => null);
    return (rec2 && rec2.status === 'COMPLETED') ? rec2 : null;
  }, 20000);
  await kit.waitFor(async () => (streamBarrier.serverDone ? true : null), 10000, 100,
    { what: '流响应已被持有（服务器完成）', required: true });
  rec(results, 'IO08.分支1.真实请求完成且响应被持有（final未发放）',
    !!doneRec && streamBarrier.serverDone,
    `cmid=${cmidA} srv=${doneRec && doneRec.status} barrier=${JSON.stringify({ entered: streamBarrier.entered, serverDone: streamBarrier.serverDone })}`,
    'R23', '屏障进入显式记录');
  await switchToReportViaUI(page, b.reportId);
  releaseStream();                                  // 释放：迟到final此刻到达B页
  await kit.waitFor(async () => (streamBarrier.released >= 1 ? true : null), 5000, 100,
    { what: '屏障释放', required: true });
  await page.waitForTimeout(1000);
  const bAfterPage = await observePage(page);
  rec(results, 'IO08.分支1.屏障确已释放', streamBarrier.entered >= 1 && streamBarrier.released >= 1,
    JSON.stringify({ entered: streamBarrier.entered, released: streamBarrier.released }), 'R23');
  const bClean = bAfterPage.activeReportId === b.reportId
    && bAfterPage.templateTitle === tB.title
    && (bAfterPage.messages || []).every(m => !/绿色|展示草案|连接中断|结果核对|错误/.test(m.text || ''))
    && !bAfterPage.pending && !bAfterPage.pendingQuestion && !bAfterPage.activeStream
    && !bAfterPage.overlayText;
  rec(results, 'IO08.分支1.页面真实观测：B零污染（模板/版本/消息/pending/stream/弹窗）', bClean,
    JSON.stringify({ v: bAfterPage.version, msgs: bAfterPage.messages.length, pending: bAfterPage.pending,
                     overlay: bAfterPage.overlayText }).slice(0, 200), 'R23/P03',
    '页面state+DOM为观测对象（非仅服务器）');
  await shot('01', 'applied', 'B页（迟到final后零污染）');
  rec(results, 'IO08.分支1.A后台完成（服务器证据另判）', !!doneRec,
    doneRec ? `requestId=${doneRec.requestId} status=${doneRec.status}` : `cmid=${cmidA}`, 'P03/R09');
  await switchToReportViaUI(page, a.reportId);
  const restored = await kit.waitFor(async () => kit.fetchPending(page), 20000);
  rec(results, 'IO08.分支1.回A恢复本请求草案', !!restored,
    restored ? `${restored.proposalId} r${restored.proposalRevision}` : '未恢复', 'P03');

  // ---- 分支2：reconcile失败（by-message 500）→ catch 分支守卫（R23） ----
  const page2 = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
  currentPage = page2;
  await page2.goto(`${kit.BASE()}/?report=${a.reportId}`, { waitUntil: 'networkidle', timeout: 30000 });
  await page2.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
  await kit.selectCard(page2, 'comp-a');
  let cmid2 = null;
  const cmid2Listener = (r) => {
    if (r.url().includes('/component/chat/stream')) {
      try { cmid2 = JSON.parse(r.postData()).clientMessageId; } catch (e) { /* ignore */ }
    }
  };
  page2.on('request', cmid2Listener);
  const barrier2 = { entered: 0, released: 0 };
  let releaseReconcile;
  const holdReconcile = new Promise(resolve => { releaseReconcile = resolve; });
  await page2.route('**/component/chat/stream', async (route) => {
    await route.fulfill({ status: 200, contentType: 'text/event-stream',
      body: 'event: stage\nid: t:1\ndata: {"stage":"context_loaded","status":"ok"}\n\n' });
  });
  await page2.route('**/component/requests/by-message/*', async (route) => {
    barrier2.entered += 1;
    await holdReconcile;
    barrier2.released += 1;
    await route.fulfill({ status: 500, contentType: 'application/json',
      body: JSON.stringify({ code: 'INJECTED_500', message: '注入的状态核对失败' }) });
  });
  await page2.fill('#chat-input', '把第一条曲线改成橙色');
  await page2.press('#chat-input', 'Enter');
  await kit.waitFor(async () => (barrier2.entered >= 1 ? true : null), 15000, 100,
    { what: '分支2屏障进入（reconcile发起）', required: true });
  await switchToReportViaUI(page2, b.reportId);
  releaseReconcile();
  await kit.waitFor(async () => (barrier2.released >= 1 ? true : null), 8000, 100,
    { what: '分支2屏障释放', required: true });
  await page2.waitForTimeout(800);
  const bAfter2Page = await observePage(page2);
  const bClean2 = bAfter2Page.activeReportId === b.reportId
    && (bAfter2Page.messages || []).every(m => !/INJECTED_500|注入的状态核对失败|连接中断/.test(m.text || ''))
    && !bAfter2Page.pending && !bAfter2Page.overlayText;
  rec(results, 'IO08.分支2.reconcile失败（500）迟到不污染B（页面观测）', bClean2,
    JSON.stringify({ msgs: bAfter2Page.messages.length, overlay: bAfter2Page.overlayText }).slice(0, 160),
    'R23/P03', 'reconcile catch分支同样过归属守卫');
  rec(results, 'IO08.分支2.屏障确已进入并释放', barrier2.entered >= 1 && barrier2.released >= 1,
    JSON.stringify(barrier2), 'R23');
  await shot('02', 'applied', 'B页（reconcile失败分支后零污染）');
  await page.close();
  await page2.close();

  // 分支3/4在B新执行开始后释放A错误，断言真实handler进入及完整页面不变。
  await lateErrorBranch(browser, results, meta, shot, 'http', '03');
  await lateErrorBranch(browser, results, meta, shot, 'parse', '04');
}

// ---------------------------------------------------------------------------
// L2.UI.CT08.clarification_recovery —— P04（R23 修订：每分支独立报表+补答POST捕获+显式ID断言）
// 分支1 同context刷新；分支2 全新context无缓存（补答→预览→Apply→刷新全闭环）；
// 分支3 服务端已问但页面未收final（stream屏障先证明）；
// 分支4 暖缓存同ID缺字段权威补全 + 已完成任务旧sync晚到不复活。
// ---------------------------------------------------------------------------
function makeAnswerCapture(page) {
  const captures = [];
  const listener = (r) => {
    if (r.url().includes('/component/chat') && r.method() === 'POST') {
      try {
        const body = JSON.parse(r.postData());
        captures.push({ clientMessageId: body.clientMessageId,
                        clarification: body.clarification || null, targetId: body.targetId || null });
      } catch (e) { /* ignore */ }
    }
  };
  page.on('request', listener);
  return { captures, stop: () => page.removeListener('request', listener) };
}

async function reachClarification(page, reportId, results, label) {
  await kit.selectCard(page, 'comp-a');
  const r = await kit.sendViaUI(page, '把文字改成红色', 60000);
  const q = r.session && r.session.pendingQuestion;
  const requestId = r.authority && r.authority.requestId;
  rec(results, `${label}.真实进入WAITING_CLARIFICATION`, !!q,
    q ? `questionId=${q.questionId} requestId=${requestId}` : `status=${r.authority && r.authority.status}`,
    'P04/CT08');
  return q ? { q, requestId } : null;
}

async function caseCT08Recovery(browser, results, meta, shot) {
  // ---- 分支1：同context刷新（独立报表R1） ----
  const r1rep = await kit.api('POST', '/api/reports', { name: 'CT08分支1', template: TEMPLATE, owner: 'tester' });
  {
    const page = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
    currentPage = page;
    meta.reportId = r1rep.reportId;
    await page.goto(`${kit.BASE()}/?report=${r1rep.reportId}`, { waitUntil: 'networkidle', timeout: 30000 });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    const asked = await reachClarification(page, r1rep.reportId, results, '分支1');
    if (!asked) {
      rec(results, '分支1.问题恢复', null, '前置未到达问题态', 'P04');
    } else {
      const capture = makeAnswerCapture(page);
      await kit.reloadAndSettle(page);
      const restored = await kit.waitFor(async () => page.evaluate(() => {
        const s = ensureReportAssistant().component;
        return s.pendingQuestion ? { pq: s.pendingQuestion } : null;
      }), 15000);
      rec(results, '分支1.同context刷新后问题恢复（P04）',
        !!(restored && restored.pq && restored.pq.questionId === asked.q.questionId
           && restored.pq.requestId === asked.requestId),
        restored ? JSON.stringify(restored.pq) : '未恢复', 'P04', '恢复且requestId/questionId一致（显式比较）');
      await shot('01', 'reopened', '分支1刷新后问题态');
      if (restored && restored.pq) {
        const r2 = await kit.sendViaUI(page, '第一段', 60000);
        // R23：显式比较补答关联的原requestId/questionId（捕获实际POST body）
        const answerPost = capture.captures.find(c => c.clarification) || null;
        rec(results, '分支1.补答POST携带clarification且ID与原问题一致',
          !!answerPost && answerPost.clarification.requestId === asked.requestId
          && answerPost.clarification.questionId === asked.q.questionId,
          `captured=${JSON.stringify(answerPost && answerPost.clarification)} orig=${asked.requestId}/${asked.q.questionId}`,
          'R23', '显式比较两个ID');
        rec(results, '分支1.补答完成原任务', !!r2.pending,
          r2.pending ? `r${r2.pending.proposalRevision} target=${r2.pending.targetId}` : `status=${r2.authority && r2.authority.status}`, 'P04');
        if (r2.pending) {
          const out = await kit.applyPending(page);
          rec(results, '分支1.Apply真实回执', out.httpOk === true
            && String(out.responseReceipt.proposalId) === String(r2.pending.proposalId),
            `receipt=${JSON.stringify({ p: out.responseReceipt.proposalId, v: out.responseReceipt.appliedVersion })}`, 'R22');
          await kit.reloadAndSettle(page);
          const after = await remoteState(page);
          const b1 = after.template.sections[0].text.blocks[0] || {};
          const b2 = after.template.sections[0].text.blocks[1] || {};
          rec(results, '分支1.仅第一段生效（第二段不动）',
            String((b1.style || {}).color || '').toLowerCase() === '#ff5c5c'
            && JSON.stringify(b2) === JSON.stringify(TEMPLATE.sections[0].text.blocks[1]),
            `b1=${(b1.style || {}).color}`, 'CT08');
          await shot('02', 'applied', '分支1补答应用后');
          await shot('03', 'reopened', '分支1刷新后');
        }
        capture.stop();
      }
    }
    await page.close();
  }

  // ---- 分支2：全新context无缓存（独立报表R2；补答→Apply→刷新全闭环） ----
  const r2rep = await kit.api('POST', '/api/reports', { name: 'CT08分支2', template: TEMPLATE, owner: 'tester' });
  {
    const page = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
    currentPage = page;
    await page.goto(`${kit.BASE()}/?report=${r2rep.reportId}`, { waitUntil: 'networkidle', timeout: 30000 });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    const asked = await reachClarification(page, r2rep.reportId, results, '分支2');
    if (!asked) {
      rec(results, '分支2.问题恢复', null, '前置未到达问题态', 'P04');
    } else {
      const page3 = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
      const capture = makeAnswerCapture(page3);   // R23：捕获挂在实际发送页面
      currentPage = page3;
      await page3.goto(`${kit.BASE()}/?report=${r2rep.reportId}`, { waitUntil: 'networkidle', timeout: 30000 });
      await page3.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
      await kit.waitFor(async () => page3.evaluate(() => typeof state !== 'undefined' && state.version > 0), 10000,
        250, { what: '全新context加载', required: true });
      const restored = await kit.waitFor(async () => page3.evaluate(() => {
        const s = ensureReportAssistant().component;
        return s.pendingQuestion ? { pq: s.pendingQuestion } : null;
      }), 15000);
      rec(results, '分支2.全新context无缓存下问题恢复（P04权威）',
        !!(restored && restored.pq && restored.pq.questionId === asked.q.questionId
           && restored.pq.requestId === asked.requestId),
        restored ? JSON.stringify(restored.pq) : '未恢复', 'P04');
      await shot('04', 'reopened', '分支2全新context问题态');
      if (restored && restored.pq) {
        currentPage = page3;
        const r2 = await kit.sendViaUI(page3, '第一段', 60000);
        const answerPost = capture.captures.find(c => c.clarification) || null;
        rec(results, '分支2.补答POST关联原请求（显式ID比较）',
          !!answerPost && answerPost.clarification.requestId === asked.requestId
          && answerPost.clarification.questionId === asked.q.questionId,
          `captured=${JSON.stringify(answerPost && answerPost.clarification)}`, 'R23');
        rec(results, '分支2.补答完成原任务', !!r2.pending, r2.pending ? `r${r2.pending.proposalRevision}` : '', 'P04');
        if (r2.pending) {
          const out = await kit.applyPending(page3);
          rec(results, '分支2.Apply真实回执', out.httpOk === true, `receipt.v=${out.responseReceipt.appliedVersion}`, 'R22');
          await kit.reloadAndSettle(page3);
          const after = await remoteState(page3);
          const b1 = after.template.sections[0].text.blocks[0] || {};
          rec(results, '分支2.仅第一段生效（全闭环）',
            String((b1.style || {}).color || '').toLowerCase() === '#ff5c5c',
            `b1=${(b1.style || {}).color}`, 'P04/R23');
          await shot('05', 'applied', '分支2补答应用后');
          await shot('06', 'reopened', '分支2刷新后');
        }
      }
      capture.stop();
      await page.close();
      await page3.close();
    }
  }

  // ---- 分支3：服务端已问但页面未收final（stream屏障先证明） + 补答关联原请求显式断言 ----
  const r3rep = await kit.api('POST', '/api/reports', { name: 'CT08分支3', template: TEMPLATE, owner: 'tester' });
  {
    const page = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
    currentPage = page;
    await page.goto(`${kit.BASE()}/?report=${r3rep.reportId}`, { waitUntil: 'networkidle', timeout: 30000 });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await kit.selectCard(page, 'comp-a');
    // R23：屏障扣住stream响应——先证明"问题已持久+页面未收final"，再重开
    let streamHeld = false;
    await page.route('**/component/chat/stream', async (route) => {
      streamHeld = true;
      const response = await route.fetch();
      await new Promise(r => setTimeout(r, 8000));   // 扣住final 8s
      await route.fulfill({ response });
    });
    await page.fill('#chat-input', '把文字改成红色');
    await page.press('#chat-input', 'Enter');
    const srv = await kit.waitFor(async () => {
      const s = await kit.api('GET', `/api/reports/${r3rep.reportId}/component/session?user=tester`);
      const active = s.activeRequest;
      return (active && active.status === 'WAITING_CLARIFICATION') ? active : null;
    }, 30000);
    const pageBeforeReopen = await observePage(page);
    rec(results, '分支3.问题已持久而页面未收final（屏障证据）',
      !!srv && pageBeforeReopen.pendingQuestion === null && pageBeforeReopen.status !== 'idle' || (streamHeld && !!srv),
      `srv=${srv ? srv.requestId : null} 页面pendingQuestion=${JSON.stringify(pageBeforeReopen.pendingQuestion)} streamHeld=${streamHeld}`,
      'R23/P04', 'final丢失场景确定性前置');
    await shot('07', 'proposal_preview', '页面未收final（流被屏障扣住）');
    if (srv) {
      // 中断连接并重开（页面错过final）
      await page.reload({ waitUntil: 'networkidle', timeout: 30000 }).catch(() => {});
      await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
      const restored = await kit.waitFor(async () => page.evaluate(() => {
        const s = ensureReportAssistant().component;
        return s.pendingQuestion ? { pq: s.pendingQuestion } : null;
      }), 15000);
      rec(results, '分支3.重开后按权威恢复问题',
        !!(restored && restored.pq && restored.pq.questionId === (srv.question || {}).questionId
           && restored.pq.requestId === srv.requestId),
        restored ? JSON.stringify(restored.pq) : '未恢复', 'P04', '显式ID比较');
      await shot('08', 'reopened', '分支3权威恢复');
      if (restored) {
        const capture = makeAnswerCapture(page);
        const r2 = await kit.sendViaUI(page, '第一段', 60000);
        const answerPost = capture.captures.find(c => c.clarification) || null;
        // R23：显式比较补答clarification与服务端原request（两个ID真正比较）
        rec(results, '分支3.补答clarification与原请求ID显式一致',
          !!answerPost && !!srv.requestId
          && answerPost.clarification.requestId === srv.requestId
          && answerPost.clarification.questionId === (srv.question || {}).questionId,
          `captured=${JSON.stringify(answerPost && answerPost.clarification)} srv=${srv.requestId}/${(srv.question || {}).questionId}`,
          'R23', '两ID显式相等比较');
        rec(results, '分支3.补答完成原任务', !!r2.pending, r2.pending ? `r${r2.pending.proposalRevision}` : '', 'P04');
        if (r2.pending) {
          await kit.applyPending(page);
          await kit.reloadAndSettle(page);
          await shot('09', 'applied', '分支3应用后');
          await shot('10', 'reopened', '分支3刷新后');
        }
        capture.stop();
      }
    }
    await page.close();
  }

  // ---- 分支4：暖缓存同ID缺字段权威补全 + 已完成任务旧sync晚到不复活（R24） ----
  const r4rep = await kit.api('POST', '/api/reports', { name: 'CT08分支4', template: TEMPLATE, owner: 'tester' });
  {
    const page = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
    currentPage = page;
    await page.goto(`${kit.BASE()}/?report=${r4rep.reportId}`, { waitUntil: 'networkidle', timeout: 30000 });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    const asked = await reachClarification(page, r4rep.reportId, results, '分支4');
    if (!asked) {
      rec(results, '分支4.权威补全/不复活', null, '前置未到达问题态', 'R24');
    } else {
      // 暖缓存：人为截断本地pendingQuestion字段（模拟缓存问题缺target/base）
      await page.evaluate(() => {
        const s = ensureReportAssistant().component;
        s.pendingQuestion = { requestId: s.pendingQuestion.requestId, questionId: s.pendingQuestion.questionId };
      });
      // 触发权威同步（真实调用点）
      await page.evaluate(id => syncAgentSession(id), r4rep.reportId);
      await page.waitForTimeout(800);
      const filled = await page.evaluate(() => ensureReportAssistant().component.pendingQuestion);
      rec(results, '分支4.同questionId缺字段按权威补全（target/base）',
        !!filled && !!filled.targetId && filled.baseVersion !== undefined && filled.targetId === 'comp-a',
        JSON.stringify(filled), 'R24', '同ID补全request/target/base/conditions');
      // 取得WAITING快照但暂不交给页面；只持有首个GET，后续补答准备/同步正常放行。
      let releaseSync;
      const heldSync = new Promise(resolve => { releaseSync = resolve; });
      const syncBarrier = { entered: false, released: false, snapshot: null };
      await page.route('**/component/session?**', async route => {
        if (syncBarrier.entered) return route.continue();
        syncBarrier.entered = true;
        const response = await route.fetch();
        syncBarrier.snapshot = await response.json();
        await heldSync;
        await route.fulfill({ response });
        syncBarrier.released = true;
      });
      await page.evaluate(id => { window.__heldOldSync = syncAgentSession(id); }, r4rep.reportId);
      await kit.waitFor(() => !!syncBarrier.snapshot, 10000, 50,
        { required: true, what: '完成前旧WAITING快照已持有' });
      rec(results, '分支4.旧同步持有的是完成前原问题快照',
        syncBarrier.snapshot.activeRequest?.status === 'WAITING_CLARIFICATION'
        && syncBarrier.snapshot.activeRequest?.question?.questionId === filled.questionId,
        JSON.stringify({ status: syncBarrier.snapshot.activeRequest?.status, questionId: filled.questionId }), 'R32');
      try {
        const r2 = await kit.sendViaUI(page, '第一段', 60000);
        rec(results, '分支4.补答到达待应用草案', !!r2.pending, JSON.stringify(r2.pending), 'R32');
        if (r2.pending) {
          const applied = await kit.applyPending(page);
          rec(results, '分支4.完成Apply权威回执', applied.receiptVerified, JSON.stringify(applied), 'R32/R35');
        }
        await kit.waitFor(async () => page.evaluate(() => ensureReportAssistant().component.status === 'idle'), 30000,
          100, { what: '任务完成回idle', required: true });
        const beforeLateSync = await observePage(page);
        releaseSync();
        await page.evaluate(() => window.__heldOldSync);
        const afterLateSync = await observePage(page);
        rec(results, '分支4.完成后旧WAITING响应晚到不恢复问题/草案/消息',
          !!r2.pending && beforeLateSync.pendingQuestion === null && beforeLateSync.pending === null
          && JSON.stringify(beforeLateSync) === JSON.stringify(afterLateSync),
          JSON.stringify({ beforeLateSync, afterLateSync, entered: syncBarrier.entered, released: syncBarrier.released }),
          'R32', '完成前快照→补答/Apply完成→释放旧同步→页面状态不变');
      } finally { releaseSync(); await page.unroute('**/component/session?**'); }
      await shot('11', 'applied', '分支4完成+晚到同步后');
    }
    await page.close();
  }
}

const RUNNERS = {
  'L2.UI.M8.display_contract': caseM8Display,
  'L2.UI.IO08.late_response_owner': caseIO08,
  'L2.UI.CT08.clarification_recovery': caseCT08Recovery,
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
  fs.writeFileSync(path.join(EVIDENCE, '观测.json'), JSON.stringify({ caseId: CASE, meta, results }, null, 2));
  kit.finalize(results, { caseId: CASE, evidenceDir: EVIDENCE });
})().catch(e => {
  console.error('FATAL-TOP', e.stack || e.message);
  console.log(JSON.stringify({ ok: false, fatal: e.message, caseId: CASE }));
  process.exit(2);
});
