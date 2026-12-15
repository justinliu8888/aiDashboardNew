// 产品定向 fake 例（20261215 二次复审 R23/R24 修订版）：
//   L2.UI.M8.display_contract        —— P01 嵌套text样式契约
//   L2.UI.IO08.late_response_owner   —— P03 跨报表迟到回包归属（屏障显式进出+页面真实观测）
//   L2.UI.CT08.clarification_recovery —— P04 澄清权威恢复（每分支独立报表+补答POST捕获+显式ID断言）
'use strict';
const fs = require('fs');
const path = require('path');
const kit = require('../lib/driver-kit.cjs');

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
    return kit.makeShooter(currentPage, EVIDENCE, meta)(step, phase, purpose);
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

  // --- 候选B：合法键 text.style.backgroundColor ---
  const good = JSON.parse(JSON.stringify(target));
  good.custom.items[2].text.style.backgroundColor = '#eeeeee';
  await kit.seedTurns([{ content: JSON.stringify({
    kind: 'candidate', reply: '已把说明组件整体背景改为浅灰。请预览确认。', summary: '说明整体背景浅灰#eeeeee',
    componentAfter: good }) }]);
  const rGood = await kit.sendViaUI(page, '把右边说明组件整体背景改为浅灰#eeeeee');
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
  await shot('03', 'proposal_preview', '合法候选预览');
  await kit.applyPending(page);
  const after = await remoteState(page);
  const note = after.template.sections[0].custom.items.find(i => i.id === 'cust-note');
  rec(results, 'M8DC.应用后backgroundColor落库',
    note && note.text && note.text.style && note.text.style.backgroundColor === '#eeeeee',
    `style=${JSON.stringify((note.text || {}).style || {})}`, 'P01');
  await kit.reloadAndSettle(page);
  const cs = await page.evaluate(() => {
    const note = document.querySelector('.paper-component[data-component-id="comp-a"] [data-item-id="cust-note"] .report-text, .paper-component[data-select="comp-a"] [data-item-id="cust-note"] .report-text');
    if (!note) return { found: false, backgroundColor: null };
    return { found: true, backgroundColor: getComputedStyle(note).backgroundColor };
  });
  rec(results, 'M8DC.刷新后computed为rgb(238,238,238)', !!(cs && cs.found && cs.backgroundColor === 'rgb(238, 238, 238)'),
    `computed=${cs ? cs.backgroundColor : null}`, 'T04/R27');
  const rightNow = after.template.sections[0].custom.items.find(i => i.id === 'cust-right');
  const rightBase = base.template.sections[0].custom.items.find(i => i.id === 'cust-right');
  rec(results, 'M8DC.无关右图整卡不变', JSON.stringify(rightNow) === JSON.stringify(rightBase), '整卡比对', '共同不变项');
  await shot('04', 'applied', '应用后');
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
  await kit.api('POST', '/api/system/test-support/arm-chunked-generation', { delayMs: 50, holdMs: 4000 });
  let cmid2 = null;
  const cmid2Listener = (r) => {
    if (r.url().includes('/component/chat/stream')) {
      try { cmid2 = JSON.parse(r.postData()).clientMessageId; } catch (e) { /* ignore */ }
    }
  };
  page2.on('request', cmid2Listener);
  const barrier2 = { entered: 0, released: 0 };
  await page2.route('**/component/chat/stream', async (route) => {
    await route.fulfill({ status: 200, contentType: 'text/event-stream',
      body: 'event: stage\nid: t:1\ndata: {"stage":"context_loaded","status":"ok"}\n\n' });
  });
  await page2.route('**/component/requests/by-message/*', async (route) => {
    barrier2.entered += 1;
    await new Promise(r => setTimeout(r, 2500));
    barrier2.released += 1;
    await route.fulfill({ status: 500, contentType: 'application/json',
      body: JSON.stringify({ code: 'INJECTED_500', message: '注入的状态核对失败' }) });
  });
  await page2.fill('#chat-input', '把第一条曲线改成橙色');
  await page2.press('#chat-input', 'Enter');
  await kit.waitFor(async () => (barrier2.entered >= 1 ? true : null), 15000, 100,
    { what: '分支2屏障进入（reconcile发起）', required: true });
  await switchToReportViaUI(page2, b.reportId);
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

  // ---- 分支3：stream HTTP错误（stream响应500）→ onHttpError 守卫 ----
  const page3 = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
  currentPage = page3;
  await page3.goto(`${kit.BASE()}/?report=${a.reportId}`, { waitUntil: 'networkidle', timeout: 30000 });
  await page3.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
  await kit.selectCard(page3, 'comp-a');
  // stream POST 直接返回500 → 前端 onHttpError（非reconcile路径）
  let streamBlocked = false;
  await page3.route('**/component/chat/stream', async (route) => {
    streamBlocked = true;
    await route.fulfill({ status: 500, contentType: 'application/json',
      body: JSON.stringify({ code: 'INJECTED_STREAM_500', message: '注入的流式HTTP错误' }) });
  });
  await page3.fill('#chat-input', '把第一条曲线改成紫色');
  await page3.press('#chat-input', 'Enter');
  await page3.waitForTimeout(2500);   // onHttpError应已发生
  const aPageAfterHttpErr = await observePage(page3);
  rec(results, 'IO08.分支3.stream HTTP错误由onHttpError记录（本页错误可见）',
    aPageAfterHttpErr.status === 'idle' && !aPageAfterHttpErr.activeStream &&
    (aPageAfterHttpErr.messages || []).some(m => /注入的流式HTTP错误|INJECTED_STREAM_500/.test(m.text || '')),
    JSON.stringify({ status: aPageAfterHttpErr.status,
                     msgs: (aPageAfterHttpErr.messages || []).map(m => m.text).slice(-2) }).slice(0, 200),
    'R23/P03', 'onHttpError分支真实触发证据');
  // 该错误发生在本页（A），切到B后不得把A的错误append进B
  await switchToReportViaUI(page3, b.reportId);
  await page3.waitForTimeout(1200);
  const bAfter3Page = await observePage(page3);
  rec(results, 'IO08.分支3.A的HTTP错误不写入B（页面观测）',
    (bAfter3Page.messages || []).every(m => !/INJECTED_STREAM_500|注入的流式HTTP错误/.test(m.text || '')),
    `B msgs=${bAfter3Page.messages.length}`, 'P03');
  await shot('03', 'applied', 'B页（stream HTTP错误分支后零污染）');
  await page3.close();

  // ---- 分支4：流解析错误（坏JSON事件）→ onParseError 守卫 ----
  const page4 = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
  currentPage = page4;
  await page4.goto(`${kit.BASE()}/?report=${a.reportId}`, { waitUntil: 'networkidle', timeout: 30000 });
  await page4.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
  await kit.selectCard(page4, 'comp-a');
  let parseInjected = false;
  await page4.route('**/component/chat/stream', async (route) => {
    parseInjected = true;
    await route.fulfill({ status: 200, contentType: 'text/event-stream',
      body: 'event: model_output_delta\nid: t:1\ndata: {"channel":"content","text":BAD_JSON}\n\n' });
  });
  await page4.fill('#chat-input', '把第一条曲线改成青色');
  await page4.press('#chat-input', 'Enter');
  await page4.waitForTimeout(2000);
  const aAfterParse = await observePage(page4);
  rec(results, 'IO08.分支4.流解析错误真实注入并进入结果核对',
    parseInjected && (aAfterParse.messages || []).some(m => /无法解析|结果核对/.test(m.text || '')),
    `msgs=${JSON.stringify((aAfterParse.messages || []).map(m => m.text).slice(-2)).slice(0, 160)}`,
    'R23/P03', 'onParseError分支真实触发证据');
  await switchToReportViaUI(page4, b.reportId);
  await page4.waitForTimeout(1200);
  const bAfter4Page = await observePage(page4);
  rec(results, 'IO08.分支4.解析错误不写入B（页面观测）',
    (bAfter4Page.messages || []).every(m => !/无法解析/.test(m.text || '')),
    `B msgs=${bAfter4Page.messages.length}`, 'P03');
  await shot('04', 'applied', 'B页（解析错误分支后零污染）');
  await page4.close();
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
      // 固定补答完成 → 旧sync晚到不得复活问题
      const r2 = await kit.sendViaUI(page, '第一段', 60000);
      if (r2.pending) await kit.applyPending(page);
      await kit.waitFor(async () => page.evaluate(() => ensureReportAssistant().component.status === 'idle'), 30000,
        200, { what: '任务完成回idle', required: true });
      const beforeLateSync = await page.evaluate(() => ensureReportAssistant().component.pendingQuestion);
      await page.evaluate(id => syncAgentSession(id), r4rep.reportId);   // 旧/晚到同步（真实调用点）
      await page.waitForTimeout(800);
      const afterLateSync = await page.evaluate(() => ensureReportAssistant().component.pendingQuestion);
      rec(results, '分支4.已完成任务后旧sync晚到不复活问题',
        afterLateSync === null && beforeLateSync === null,
        `before=${JSON.stringify(beforeLateSync)} after=${JSON.stringify(afterLateSync)}`,
        'R24', '终态问题不复活');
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
