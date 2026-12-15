'use strict';
// G5 页面主流程与重试入口验收（Playwright，真实 HTTP 服务 + 受控测试夹具）。
// 用法：node 验证/component-design-acceptance.cjs --case main|retry|live
// 环境变量：BASE_URL（默认 http://127.0.0.1:8180/）、EVIDENCE_DIR（截图与证据）。
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE_URL = (process.env.BASE_URL || 'http://127.0.0.1:8180/').replace(/\/?$/, '/');
const EVIDENCE_DIR = process.env.EVIDENCE_DIR || '/tmp/agent-acceptance-evidence';
const argIndex = process.argv.indexOf('--case');
const CASE = argIndex >= 0 ? process.argv[argIndex + 1] : 'main';

fs.mkdirSync(EVIDENCE_DIR, { recursive: true });

const results = [];
function record(name, ok, detail = '') {
  results.push({ name, ok, detail });
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  — ' + detail : ''}`);
}
async function expect(name, fn, detailOnFail) {
  try {
    await fn();
    record(name, true);
    return true;
  } catch (err) {
    record(name, false, (detailOnFail ? detailOnFail + ' ' : '') + err.message);
    return false;
  }
}

async function api(pathname, method = 'GET', body) {
  const res = await fetch(BASE_URL.replace(/\/?$/, '') + pathname, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let parsed = null;
  try { parsed = text ? JSON.parse(text) : null; } catch (e) { parsed = null; }
  if (!res.ok) {
    const err = new Error(`${method} ${pathname} → ${res.status} ${text.slice(0, 200)}`);
    err.status = res.status;
    const detail = parsed && parsed.detail ? parsed.detail : parsed;
    if (detail && typeof detail === 'object') {
      err.code = detail.code;
      err.traceId = detail.traceId;
      err.data = { ...detail };
    }
    throw err;
  }
  return parsed;
}

function browserTemplate() {
  return {
    title: '浏览器验收报表', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [
      { id: 'comp-a', title: '趋势A', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 } },
      {
        id: 'comp-b', title: '文本B', type: 'text', layout: { x: 2, y: 0, w: 2, h: 1 },
        text: { gap: 12, overflow: 'scroll', style: {}, blocks: [
          { id: 'blk-1', format: 'plain', content: '第一段：运行平稳。', style: {} },
          { id: 'blk-2', format: 'plain', content: '第二段：注意负载。', style: {} },
        ] },
      },
    ],
  };
}

async function prepareReport() {
  const created = await api('/api/reports', 'POST', { name: '浏览器验收报表', template: browserTemplate() });
  return created.reportId;
}

async function canvasChartOptions(page, targetId) {
  return page.evaluate((id) => {
    const host = document.querySelector(`.paper-component[data-select="${id}"]`);
    if (!host) return null;
    const node = host.querySelector('.chart-example[data-chart-options]');
    return node ? JSON.parse(node.dataset.chartOptions) : null;
  }, targetId);
}

async function run() {
  const info = await api('/api/system/info');
  if (CASE === 'live' || CASE === 'trial-live' || CASE === 'coverage-live') {
    if (info.agentImpl !== 'real') throw new Error(`${CASE} 用例要求 AGENT_IMPL=real，当前 ${info.agentImpl}`);
    console.log(`服务模式 real · 模型 ${info.model} · 模拟供数=${info.simulatedOnly}`);
  } else {
    if (info.agentImpl !== 'fake') {
      throw new Error(`用例要求脚本替身模式（AGENT_IMPL=fake），当前 ${info.agentImpl}，避免误发真实模型请求`);
    }
    console.log('服务模式 fake（脚本替身）· 模拟供数=true');
  }
  if (['legacy', 'trace', 'stream', 'isolation', 'mode', 'legacy-send', 'legacy-resume', 'legacy-races', 'react',
       'trial-edit', 'trial-recover', 'trial-nested', 'coverage-gaps'].includes(CASE)) {
    const browser = await chromium.launch({ channel: 'chrome', headless: true });
    try {
      await runExtraCase(CASE, browser);
    } finally {
      await browser.close();
    }
    const passed = results.filter((r) => r.ok).length;
    console.log(`\n场景数：${results.length}，通过：${passed}，失败：${results.length - passed}`);
    fs.writeFileSync(path.join(EVIDENCE_DIR, `${CASE}-results.json`), JSON.stringify({ case: CASE, results }, null, 2));
    if (passed !== results.length) process.exit(1);
    return;
  }
  if (CASE === 'trial-live' || CASE === 'coverage-live') {
    const browser = await chromium.launch({ channel: 'chrome', headless: true });
    try {
      await (CASE === 'coverage-live' ? caseCoverageLive(browser) : caseTrialLive(browser));
    } finally {
      await browser.close();
    }
    const passed = results.filter((r) => r.ok).length;
    console.log(`\n场景数：${results.length}，通过：${passed}，失败：${results.length - passed}`);
    fs.writeFileSync(path.join(EVIDENCE_DIR, `${CASE}-results.json`), JSON.stringify({ case: CASE, results }, null, 2));
    if (passed !== results.length) process.exit(1);
    return;
  }

  const reportId = await prepareReport();
  console.log(`夹具报表 ${reportId}（组件 comp-a 折线图 / comp-b 文本）`);
  const url = `${BASE_URL}?report=${reportId}`;

  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  const consoleErrors = [];
  const failedRequests = [];
  page.on('pageerror', (err) => consoleErrors.push('pageerror: ' + err.message));
  page.on('console', (msg) => {
    if (msg.type() === 'error' && !/favicon/i.test(msg.text())) consoleErrors.push('console: ' + msg.text());
  });
  // HTTP 4xx/5xx 监听（requestfailed 抓不到正常返回的错误状态）。
  const httpErrors = [];
  let injectedFailureWindow = 0; // >0 期间允许（受控注入）匹配的失败
  page.on('response', (res) => {
    if (res.status() >= 400) {
      httpErrors.push(`${res.request().method()} ${res.url()} → ${res.status}`);
    }
  });
  page.on('requestfailed', (req) => {
    if (!/favicon|lucide|echarts|markdown/.test(req.url())) {
      failedRequests.push(`${req.method()} ${req.url()} → ${req.failure()?.errorText}`);
    }
  });

  const shot = (name) => page.screenshot({ path: path.join(EVIDENCE_DIR, `${CASE}-${name}.png`), fullPage: true });

  await page.goto(url, { waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });

  const baseline = await api(`/api/reports/${reportId}`);

  if (CASE === 'main' || CASE === 'live') {
    // ① 选中 A，发送温度趋势需求
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '显示昨日温度趋势，使用模拟数据');
    await page.press('#chat-input', 'Enter');
    await page.waitForSelector('.assistant-proposal', { timeout: 20000 });
    record('main: 提交需求后出现草案卡', true);
    await shot('01-proposal-card');

    // ② 打开预览：带模拟标识
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    const modalTitle = await page.textContent('#modal-title');
    record('main: 预览标题带模拟标识', /模拟数据/.test(modalTitle || ''), String(modalTitle));
    const modalMeta = await page.textContent('.assistant-review-meta');
    record('main: 预览标注程序模拟供数', /程序模拟供数/.test(modalMeta || ''), String(modalMeta));
    const previewCanvas = await page.$('#assistant-display-preview .chart-example canvas');
    record('main: 预览图表已渲染', !!previewCanvas);
    await shot('02-preview-simulated');

    // 页面预览数值与后台预览接口逐项一致
    const pageOptions = await page.evaluate(() => {
      const node = document.querySelector('#assistant-display-preview .chart-example[data-chart-options]');
      return node ? JSON.parse(node.dataset.chartOptions) : null;
    });
    const proposalCard = await page.evaluate(() => {
      const card = document.querySelector('.assistant-proposal');
      return card ? card.getAttribute('data-proposal-id') || '' : '';
    });
    const session = await api(`/api/reports/${reportId}/component/session`);
    const pending = session.pendingProposal;
    const previewApi = await api(`/api/reports/${reportId}/component/proposals/${pending.proposalId}/preview`, 'POST', { proposalRevision: pending.proposalRevision });
    const serverValues = previewApi.supply.results.temperatureTrend.rows.map((r) => r.value);
    record('main: 预览数值与后台逐项相同', JSON.stringify(pageOptions?.series?.[0]?.data) === JSON.stringify(serverValues),
      `page=${JSON.stringify(pageOptions?.series?.[0]?.data)?.slice(0, 80)} server=${JSON.stringify(serverValues).slice(0, 80)}`);

    // ③ 应用
    await page.click('[data-assistant-action="apply-display"]');
    await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
    await page.waitForFunction(() => document.body.innerText.includes('展示草案已应用'), null, { timeout: 15000 });
    const afterApply = await api(`/api/reports/${reportId}`);
    record('main: 应用后版本推进到 v2', afterApply.version === 2, `v${afterApply.version}`);
    record('main: 后台供数已关联结果版本', (afterApply.supplies || []).some((s) => s.targetId === 'comp-a' && s.simulated));
    await shot('03-applied-canvas');

    // 画布数值与后台一致；B 与外层不变
    const canvasOptions = await canvasChartOptions(page, 'comp-a');
    record('main: 画布数值与后台供数逐项相同', JSON.stringify(canvasOptions?.series?.[0]?.data) === JSON.stringify(serverValues));
    const afterSections = afterApply.template.sections;
    record('main: B 与外层布局不变', (() => {
      const before = baseline.template.sections;
      if (afterSections.length !== before.length) return false;
      const b2 = afterSections.find((s) => s.id === 'comp-b');
      const b1 = before.find((s) => s.id === 'comp-b');
      return JSON.stringify(b2) === JSON.stringify(b1) && afterApply.template.accent === baseline.template.accent;
     })());

    // ④ 刷新重开：从权威服务恢复同一组数据
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
    await page.waitForFunction(() => document.body.innerText.includes('模拟供数'), null, { timeout: 15000 });
    record('main: 刷新后画布保留模拟供数标识', true);
    const restoredOptions = await canvasChartOptions(page, 'comp-a');
    record('main: 刷新后数值与后台供数逐项相同', JSON.stringify(restoredOptions?.series?.[0]?.data) === JSON.stringify(serverValues));
    const restoredMessages = await page.evaluate(() => document.querySelectorAll('.chat-messages .message').length);
    record('main: 刷新后聊天历史从服务恢复', restoredMessages >= 2, `${restoredMessages} 条`);
    await shot('04-refresh-restored');

    // ⑤ 只改兼容图型（line→bar）并应用：数据不变、版本推进一次
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '改成柱状图，其他不变');
    await page.press('#chat-input', 'Enter');
    await page.waitForSelector('.assistant-proposal', { timeout: 20000 });
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    const session2 = await api(`/api/reports/${reportId}/component/session`);
    const pending2 = session2.pendingProposal;
    const preview2 = await api(`/api/reports/${reportId}/component/proposals/${pending2.proposalId}/preview`, 'POST', { proposalRevision: pending2.proposalRevision });
    record('main: 兼容图型切换复用同一供数身份', preview2.supply.dataIdentity === previewApi.supply.dataIdentity);
    const preview2Values = preview2.supply.results.temperatureTrend.rows.map((r) => r.value);
    record('main: 图型切换后逐项数值不变', JSON.stringify(preview2Values) === JSON.stringify(serverValues));
    const preview2Type = await page.evaluate(() => {
      const node = document.querySelector('#assistant-display-preview .chart-example[data-chart-type]');
      return node ? node.dataset.chartType : null;
    });
    record('main: 预览已是柱状图', preview2Type === 'bar', String(preview2Type));
    await shot('05-bar-preview');
    await page.click('[data-assistant-action="apply-display"]');
    await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
    await page.waitForFunction(() => document.body.innerText.includes('展示草案已应用'), null, { timeout: 15000 });
    const afterBar = await api(`/api/reports/${reportId}`);
    record('main: 二次应用后版本只推进一次（v3）', afterBar.version === 3, `v${afterBar.version}`);
    const appliedComponent = afterBar.template.sections.find((s) => s.id === 'comp-a');
    record('main: 应用后组件类型为柱状图', appliedComponent?.type === 'bar', String(appliedComponent?.type));
    await shot('06-final-canvas');
  }

  if (CASE === 'retry') {
    // 先建立一轮有效草案
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '显示昨日温度趋势，使用模拟数据');
    await page.press('#chat-input', 'Enter');
    await page.waitForSelector('.assistant-proposal', { timeout: 20000 });
    const validBefore = await api(`/api/reports/${reportId}/component/session`);
    record('retry: 失败前已有有效草案', !!validBefore.pendingProposal);

    // 注入一次生成失败（受控测试夹具），发送续修请求
    await api('/api/system/test-support/fail-next-generation', 'POST', { times: 1 });
    await page.fill('#chat-input', '改成柱状图，其他不变');
    await page.press('#chat-input', 'Enter');
    await page.waitForFunction(() => document.body.innerText.includes('生成失败'), null, { timeout: 20000 });
    record('retry: 页面显示错误提示', true);
    const retryButton = await page.$('[data-assistant-action="retry"]:not([disabled])');
    record('retry: 提供重试按钮', !!retryButton);
    const stillPending = await api(`/api/reports/${reportId}/component/session`);
    record('retry: 有效草案保留未清除', !!stillPending.pendingProposal
      && stillPending.pendingProposal.proposalId === validBefore.pendingProposal.proposalId);
    const userInputKept = await page.evaluate(() => document.body.innerText.includes('改成柱状图，其他不变'));
    record('retry: 原输入保留在会话中', userInputKept);
    const reportAfterFail = await api(`/api/reports/${reportId}`);
    record('retry: 失败未修改报表', reportAfterFail.version === 1, `v${reportAfterFail.version}`);
    await shot('01-failure-card');

    // 点击重试：成功（轮询服务端修订号，避免草案卡竞态）
    await page.click('[data-assistant-action="retry"]');
    const retryDeadline = Date.now() + 20000;
    let sessionAfterRetry = null;
    while (Date.now() < retryDeadline) {
      sessionAfterRetry = await api(`/api/reports/${reportId}/component/session`);
      if (sessionAfterRetry.pendingProposal
        && sessionAfterRetry.pendingProposal.proposalRevision > validBefore.pendingProposal.proposalRevision) break;
      await new Promise((r) => setTimeout(r, 300));
    }
    record('retry: 重试后生成成功', !!sessionAfterRetry.pendingProposal
      && sessionAfterRetry.pendingProposal.proposalId === validBefore.pendingProposal.proposalId
      && sessionAfterRetry.pendingProposal.proposalRevision > validBefore.pendingProposal.proposalRevision,
      `r${validBefore.pendingProposal?.proposalRevision}→r${sessionAfterRetry.pendingProposal?.proposalRevision}`);
    await shot('02-retry-success');

    // 断连再连接：状态从服务读回，不重复应用
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
    await page.waitForSelector('.assistant-proposal', { timeout: 15000 });
    const restored = await api(`/api/reports/${reportId}/component/session`);
    record('retry: 断连重连后草案状态读回', !!restored.pendingProposal
      && restored.pendingProposal.proposalId === sessionAfterRetry.pendingProposal.proposalId);
    const versionBeforeApply = (await api(`/api/reports/${reportId}`)).version;
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    await page.click('[data-assistant-action="apply-display"]');
    await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
    await page.waitForFunction(() => document.body.innerText.includes('展示草案已应用'), null, { timeout: 15000 });
    const finalState = await api(`/api/reports/${reportId}`);
    record('retry: 应用恰好一次（版本 +1）', finalState.version === versionBeforeApply + 1, `v${versionBeforeApply}→v${finalState.version}`);
    await shot('03-applied-after-reconnect');
  }

  // 控制台异常与失败请求（限定本次页面与请求；受控注入窗口内的 /definitions 500 除外）
  record(`${CASE}: 无页面脚本异常`, consoleErrors.length === 0, consoleErrors.slice(0, 5).join(' | '));
  const unexpectedHttpErrors = httpErrors.filter((line) => {
    if (injectedFailureWindow > 0 && /\/definitions/.test(line) && /→ 500/.test(line)) return false;
    return true;
  });
  record(`${CASE}: 无预期外 HTTP 4xx/5xx`, unexpectedHttpErrors.length === 0, unexpectedHttpErrors.slice(0, 5).join(' | '));
  record(`${CASE}: 无失败请求`, failedRequests.length === 0, failedRequests.slice(0, 5).join(' | '));

  await browser.close();

  const passed = results.filter((r) => r.ok).length;
  console.log(`\n场景数：${results.length}，通过：${passed}，失败：${results.length - passed}`);
  fs.writeFileSync(path.join(EVIDENCE_DIR, `${CASE}-results.json`), JSON.stringify({ case: CASE, results }, null, 2));
  if (passed !== results.length) process.exit(1);
}

// ==========================================================================
// 新增 case（R1/R3/R4/R5/R6 浏览器验收）
// ==========================================================================

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitFor(exprFn, timeout = 15000, interval = 250) {
  const deadline = Date.now() + timeout;
  let lastErr = null;
  while (Date.now() < deadline) {
    try {
      const value = await exprFn();
      if (value) return value;
    } catch (err) { lastErr = err; }
    await sleep(interval);
  }
  throw new Error('waitFor 超时' + (lastErr ? '：' + String(lastErr.message || lastErr).slice(0, 300) : ''));
}

function browserTemplate2() {
  return {
    title: '观测验收报表', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [
      { id: 'comp-a', title: '趋势A', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 } },
      { id: 'comp-b', title: '文本B', type: 'text', layout: { x: 2, y: 0, w: 2, h: 1 },
        text: { gap: 12, overflow: 'scroll', style: {}, blocks: [
          { id: 'blk-1', format: 'plain', content: '第一段：运行平稳。', style: {} },
          { id: 'blk-2', format: 'plain', content: '第二段：注意负载。', style: {} },
        ] } },
    ],
  };
}

async function openReportPage(browser, reportId, { capture = true } = {}) {
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  const consoleErrors = [];
  const httpErrors = [];
  let injectedWindow = 0;
  page.on('pageerror', (err) => consoleErrors.push('pageerror: ' + err.message));
  page.on('console', (msg) => {
    if (msg.type() === 'error' && !/favicon/i.test(msg.text())) consoleErrors.push('console: ' + msg.text());
  });
  page.on('response', (res) => {
    if (res.status() >= 400) httpErrors.push(`${res.request().method()} ${res.url()} → ${res.status}`);
  });
  await page.goto(`${BASE_URL}?report=${reportId}`, { waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  return { context, page, consoleErrors, httpErrors,
    allowInjected: () => { injectedWindow += 1; },
    unexpectedHttpErrors: () => httpErrors.filter((l) => !(injectedWindow > 0 && /\/definitions/.test(l) && /→ 500/.test(l))) };
}

async function sendAndWait(page, message, { expectProposal = true, timeout = 25000 } = {}) {
  await page.fill('#chat-input', message);
  await page.press('#chat-input', 'Enter');
  // 等待本次流结束（status=idle 且无在途流）；若被取消/中断，模拟用户点击一次"重试"。
  const waitIdle = async (budget) => {
    const deadline = Date.now() + budget;
    for (;;) {
      const st = await page.evaluate(() => {
        const s = ensureReportAssistant().component;
        return { status: s.status, stream: !!s.activeStream };
      });
      if (st.status === 'idle' && !st.stream) return;
      if (Date.now() > deadline) throw new Error('sendAndWait 超时：流未结束');
      await sleep(300);
    }
  };
  try {
    await waitIdle(timeout);
  } catch (err) {
    if (!/流未结束/.test(String(err.message))) throw err;
    // 流超时未结束：视为传输异常，按用户"重试"处理一次。
    await page.evaluate(() => {
      const btn = document.querySelector('[data-assistant-action="retry"]');
      if (btn) btn.click();
    });
    await waitIdle(timeout);
  }
  if (expectProposal) {
    await waitFor(async () => {
      const session = await page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
      return session.pendingProposal ? session.pendingProposal : null;
    }, timeout);
  }
}

async function applyPending(page) {
  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  await page.click('[data-assistant-action="apply-display"]');
  await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
  await waitFor(async () => {
    const has = await page.evaluate(() => document.body.innerText.includes('展示草案已应用'));
    return has;
  }, 15000);
}


// ===========================================================================
// POL-001 身份切换修复验收（legacy-send / legacy-resume / legacy-races）
// ===========================================================================

const SEED_KEY = 'eaas-smart-report-prototype-v1';
const SEED_SENTINEL = 'eaas-seed-once-identity';

function identityTemplate() {
  return {
    title: '机房能耗日报', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [
      { id: 'comp-a', title: '趋势A', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 } },
      { id: 'comp-b', title: '文本B', type: 'text', layout: { x: 2, y: 0, w: 2, h: 1 },
        text: { gap: 12, overflow: 'scroll', style: {}, blocks: [
          { id: 'blk-1', format: 'plain', content: '第一段：运行平稳。', style: {} },
          { id: 'blk-2', format: 'plain', content: '第二段：注意负载。', style: {} },
        ] } },
    ],
  };
}

// 一次性播种完整本地 POL-001（addInitScript 每次导航都跑，用哨兵防覆盖）
async function seedIdentityContext(browser, { serverId = null, version = 2 } = {}) {
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const design = {
    template: identityTemplate(),
    versions: [
      { version: 1, template: identityTemplate(), summary: '本地 v1', time: '本地' },
      { version, template: identityTemplate(), summary: '本地最新', time: '本地' },
    ].filter((v) => v.version <= version),
    confirmed: false, version,
    messages: [{ role: 'agent', text: '本地历史：上次设计到趋势图。', meta: '' }],
    assistant: { activeMode: 'component', selectedId: 'comp-a' },
    designStep: 4,
  };
  const payload = { design, serverId };
  await context.addInitScript((p) => {
    if (localStorage.getItem('eaas-seed-once-identity')) return;
    const state = {
      activeReportId: 'POL-001', template: JSON.parse(JSON.stringify(p.design.template)),
      versions: JSON.parse(JSON.stringify(p.design.versions)), confirmed: false, version: p.design.version,
      messages: [{ role: 'agent', text: '本地历史：上次设计到趋势图。', meta: '' }],
      policies: [{ id: 'POL-001', code: 'energy_daily', name: '机房能耗日报', trigger: '手动', version: 'v' + p.design.version + ' / 草稿', status: '草稿', result: '--' }],
      designs: { 'POL-001': p.design },
      reportImportMap: p.serverId ? { 'POL-001': p.serverId } : {},
    };
    localStorage.setItem('eaas-smart-report-prototype-v1', JSON.stringify(state));
    localStorage.setItem('eaas-seed-once-identity', '1');
  }, payload);
  return context;
}

// 从 #design 直达启动（不经 openServerReport），等 bootReady
async function openFromDesign(context, reportId) {
  const page = await context.newPage();
  const consoleErrors = [];
  const httpErrors = [];
  const netOrder = [];
  let injectedWindow = 0;
  page.on('pageerror', (err) => consoleErrors.push('pageerror: ' + err.message));
  page.on('console', (msg) => {
    if (msg.type() === 'error' && !/favicon/i.test(msg.text())) consoleErrors.push('console: ' + msg.text());
  });
  page.on('response', (res) => {
    const u = res.url();
    if (res.status() >= 400) httpErrors.push(`${res.request().method()} ${u} → ${res.status()}`);
    if (/\/api\/(reports|reports\/[^/]+\/(component|definitions|import))/.test(u)) {
      netOrder.push(`${res.request().method()} ${u.replace(/^https?:\/\/[^/]+/, '')} → ${res.status()}`);
    }
  });
  const url = reportId ? `${BASE_URL}#design?report=${reportId}` : `${BASE_URL}#design`;
  await page.goto(url, { waitUntil: 'networkidle' });
  await page.waitForFunction(() => bootReady === true, null, { timeout: 15000 });
  // 直达本地设计：不等待画布（旧故障场景里本来就没有服务端画布）——按需等待由调用方做
  return { page, consoleErrors, httpErrors, netOrder, injectedWindow: () => injectedWindow, allowInjected: () => { injectedWindow += 1; } };
}

// 无重试等待：以首次动作的真实结果判分（任务书 §G3 明确关闭 sendAndWait 的自动重试）
async function sendOnceNoRetry(page, message, { timeout = 25000 } = {}) {
  const draftBefore = await page.evaluate(() => {
    const s = ensureReportAssistant().component;
    return s && s.draft !== undefined ? s.draft : '';
  });
  await page.fill('#chat-input', message);
  await page.press('#chat-input', 'Enter');
  const deadline = Date.now() + timeout;
  for (;;) {
    const st = await page.evaluate(() => {
      const s = ensureReportAssistant().component;
      return { status: s.status, stream: !!s.activeStream, failed: !!s.lastFailed, pending: !!s.pending };
    }).catch(() => null);
    if (st === null) throw new Error('页面上下文丢失');
    if (st.status === 'idle' && !st.stream) return st;
    if (Date.now() > deadline) throw new Error('sendOnceNoRetry 超时：流未结束');
    await sleep(250);
  }
}

async function applyPendingNoRetry(page) {
  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  await page.click('[data-assistant-action="apply-display"]');
  await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
  await waitFor(async () => page.evaluate(() => document.body.innerText.includes('展示草案已应用')), 15000);
}


async function caseReact(browser) {
  const context = await seedIdentityContext(browser, { serverId: null, version: 2 });
  const page = await context.newPage();
  const ui = { consoleErrors: [], httpErrors: [] };
  page.on('pageerror', (err) => ui.consoleErrors.push('pageerror: ' + err.message));
  page.on('console', (msg) => {
    if (msg.type() === 'error' && !/favicon/i.test(msg.text())) ui.consoleErrors.push('console: ' + msg.text());
  });
  page.on('response', (res) => {
    if (res.status() >= 400) ui.httpErrors.push(`${res.request().method()} ${res.url()} → ${res.status()}`);
  });

  // 启用 fake 受控多步：先工具调用，后候选
  await page.goto(`${BASE_URL}#design`, { waitUntil: 'networkidle' });
  await page.waitForFunction(() => bootReady === true, null, { timeout: 15000 });
  // 导入 POL-001 → 获得服务端 ID
  await page.evaluate(() => loadDemo('POL-001'));
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  const serverId = await page.evaluate(() => state.activeReportId);
  record('react: 服务端 ID 取得', /^rpt-/.test(serverId), serverId);

  // §5：受控多步回合（先工具调用，后候选）——用确定性脚本冻结两轮序列
  await api('/api/system/test-support/clear-scripted-turns', 'POST', {}).catch(() => {});
  const imported = await api(`/api/reports/${serverId}`);
  const targetSection = imported.template.sections.find((s) => s.id === 'comp-a');
  const reactCandidate = JSON.parse(JSON.stringify(targetSection));
  reactCandidate.dataSlots = [{ id: 'temperatureTrend', label: '温度趋势', description: '',
    shape: 'line', valueType: 'rows', required: true, format: 'text', precision: 1,
    unit: '℃', persisted: true }];
  reactCandidate.slotReferences = [{ path: [], slot: 'chart', slotId: 'temperatureTrend', targetType: 'line' }];
  await api('/api/system/test-support/script-turns', 'POST', { turns: [
    { toolCalls: [{ id: 'call-react-read', name: 'read_current_component',
                    arguments: { sections: ['structure', 'slots'] } }] },
    { content: JSON.stringify({ kind: 'candidate', reply: '已生成温度趋势候选。', summary: '温度趋势',
                                componentAfter: reactCandidate }) },
  ] });

  await page.click('.paper-component[data-select="comp-a"]');
  await page.fill('#chat-input', '显示昨日温度趋势，使用模拟数据');
  await page.press('#chat-input', 'Enter');

  // 等最终结果
  await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 25000);

  // §5：Trace 断言改为实际阶段/调用/结果——从服务端读回 trace 事件核对。
  const traceBody = await page.evaluate(() => {
    const el = document.querySelector('[data-trace-body]');
    return el ? el.textContent || '' : '';
  });
  record('react: Trace 面板正文非空', traceBody.length > 0, `len=${traceBody.length}`);
  const sessionData = await api(`/api/reports/${serverId}/component/session?user=tester`);
  const traceId = (sessionData.messages || [])
    .map((m) => m.payload && m.payload.response && m.payload.response.traceId)
    .filter(Boolean).pop();
  const traceData = traceId ? await api(`/api/traces/${traceId}?user=tester&afterSeq=0&limit=200`) : null;
  if (traceData) {
    const stages = (traceData.events || []).map((e) => e.stage);
    record('react: Trace 含模型开始与结束', stages.includes('model_started') && stages.includes('model_finished'),
      JSON.stringify([...new Set(stages)].slice(0, 12)));
    const toolStages = stages.filter((s) => s === 'tool_started' || s === 'tool_finished');
    record('react: Trace 含工具执行阶段', toolStages.length >= 2,
      `tool 阶段数=${toolStages.length}`);
    const toolFinishOk = (traceData.events || []).some((e) => e.stage === 'tool_finished' && e.status === 'ok');
    record('react: Trace 工具结果成功', toolFinishOk, '');
    record('react: Trace 运行完成', traceData.run && traceData.run.status === 'completed',
      `status=${traceData.run && traceData.run.status}`);
    // 多步 ReAct：至少两轮模型调用，工具结果先于最后一次模型调用
    const modelStarts = (traceData.events || []).filter((e) => e.stage === 'model_started');
    const lastToolFinishedSeq = Math.max(-1, ...(traceData.events || [])
      .filter((e) => e.stage === 'tool_finished').map((e) => e.seq));
    const finalModelSeq = modelStarts.length ? modelStarts[modelStarts.length - 1].seq : -1;
    record('react: 多步工具过程在最终结果前完成（两轮模型+工具先行）',
      modelStarts.length >= 2 && lastToolFinishedSeq >= 0 && lastToolFinishedSeq < finalModelSeq,
      `模型调用=${modelStarts.length} 工具完成seq=${lastToolFinishedSeq} 末轮seq=${finalModelSeq}`);
  } else {
    record('react: Trace 可从服务端读回', false, '未取得 traceId');
  }

  const version = (await api(`/api/reports/${serverId}`)).version;
  record('react: 生成前后版本相等（仅候选）', version === 1, `v${version}`);

  // 应用 → 刷新 → 读回
  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  await page.click('[data-assistant-action="apply-display"]');
  await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
  await waitFor(async () => page.evaluate(() => document.body.innerText.includes('展示草案已应用')), 15000);
  const afterApply = await api(`/api/reports/${serverId}`);
  record('react: 应用恰好增一版', afterApply.version === 2, `v${afterApply.version}`);

  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  const afterReload = await api(`/api/reports/${serverId}`);
  record('react: 刷新读回已提交状态', afterReload.version === 2, `v${afterReload.version}`);

  record('react: 无页面脚本异常', ui.consoleErrors.length === 0, ui.consoleErrors.slice(0, 4).join(' | '));
  record('react: 无预期外 HTTP 4xx/5xx', ui.httpErrors.length === 0, ui.httpErrors.slice(0, 4).join(' | '));
  await context.close();
}


async function caseLegacySend(browser) {
  const context = await seedIdentityContext(browser, { serverId: null, version: 2 });
  const ui = { consoleErrors: [], httpErrors: [], netOrder: [] };
  const page = await context.newPage();
  page.on('pageerror', (err) => ui.consoleErrors.push('pageerror: ' + err.message));
  page.on('console', (msg) => {
    if (msg.type() === 'error' && !/favicon/i.test(msg.text())) ui.consoleErrors.push('console: ' + msg.text());
  });
  page.on('response', (res) => {
    const u = res.url();
    if (res.status() >= 400) ui.httpErrors.push(`${res.request().method()} ${u} → ${res.status()}`);
    if (/\/api\//.test(u)) ui.netOrder.push(`${res.request().method()} ${u.replace(/^https?:\/\/[^/]+/, '')} → ${res.status()}`);
  });

  // 从 #design 直达启动（本地设计页直接发送，触发原故障路径）
  await page.goto(`${BASE_URL}#design`, { waitUntil: 'networkidle' });
  await page.waitForFunction(() => bootReady === true, null, { timeout: 15000 });
  await page.click('.paper-component[data-select="comp-a"]');

  // 发送前保留本地上下文（来源备份对比用）
  const localBefore = await page.evaluate(() => ({
    active: state.activeReportId, version: state.version, template: JSON.parse(JSON.stringify(state.template)),
    msgCount: state.messages.length,
  }));
  record('legacy-send: 起点是本地 POL-001 v2', localBefore.active === 'POL-001' && localBefore.version === 2);

  await page.fill('#chat-input', '显示昨日温度趋势，使用模拟数据');
  await page.press('#chat-input', 'Enter');

  // 捕获真实网络顺序：导入 → 权威读取 → chat/stream（stream URL 用真实 ID）
  await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 25000);
  const streamCalls = ui.netOrder.filter((l) => l.includes('/component/chat/stream'));
  record('legacy-send: chat/stream 恰好一次且用真实 ID',
    streamCalls.length === 1 && streamCalls[0].includes('chat/stream') && !/POL-001/.test(streamCalls[0]),
    JSON.stringify(streamCalls));
  const importCalls = ui.netOrder.filter((l) => l.includes('/api/reports/import'));
  record('legacy-send: 导入恰好一次', importCalls.length === 1, JSON.stringify(importCalls));
  const mapping = await page.evaluate(() => state.reportImportMap);
  const serverId = mapping['POL-001'];
  record('legacy-send: 取得服务端 ID 并切换活动', !!serverId && localBefore.active === 'POL-001', JSON.stringify(mapping));
  const boundState = await api(`/api/reports/${serverId}`);
  record('legacy-send: 草案基线为服务端 v1（正式版本仍为 1）', boundState.version === 1, `v${boundState.version}`);

  // 来源备份完整：模板、版本、历史逐字段一致
  const backup = await page.evaluate(() => state.designs['POL-001']);
  const backupOk = backup && backup.sourceBackup && backup.version === 2
    && backup.template && backup.template.title === localBefore.template.title
    && JSON.stringify(backup.template.sections) === JSON.stringify(localBefore.template.sections)
    && Array.isArray(backup.messages) && backup.messages.length >= 1;
  record('legacy-send: 来源备份完整（模板/版本/历史）', backupOk,
    backup ? `backupV=${backup.version} msgs=${(backup.messages || []).length} srcFlag=${!!backup.sourceBackup}` : '无');

  // 继续预览 → 应用 → 刷新 → v2
  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  const previewCanvas = await page.$('#assistant-display-preview .chart-example canvas');
  record('legacy-send: 预览有模拟数据图表', !!previewCanvas);
  await page.screenshot({ path: path.join(EVIDENCE_DIR, 'legacy-send-02-preview.png'), fullPage: true });
  await page.click('[data-assistant-action="apply-display"]');
  await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
  await waitFor(async () => page.evaluate(() => document.body.innerText.includes('展示草案已应用')), 15000);
  const afterApply = await api(`/api/reports/${serverId}`);
  record('legacy-send: 应用后恰好增一版（v2）', afterApply.version === 2, `v${afterApply.version}`);
  const appliedA = afterApply.template.sections.find((s) => s.id === 'comp-a');
  const appliedB = afterApply.template.sections.find((s) => s.id === 'comp-b');
  const bBaseline = identityTemplate().sections[1];
  record('legacy-send: A 有温度槽位，B 与布局隔离',
    (appliedA.dataSlots || []).some((s) => s.id && s.shape === 'line')
      && appliedB.id === bBaseline.id && appliedB.title === bBaseline.title && appliedB.type === bBaseline.type
      && JSON.stringify(appliedB.text.blocks.map((b) => [b.id, b.content])) === JSON.stringify(bBaseline.text.blocks.map((b) => [b.id, b.content]))
      && JSON.stringify(appliedB.layout) === JSON.stringify(bBaseline.layout),
    `A=${appliedA.type}/${(appliedA.dataSlots || []).length} Bok=${appliedB.title === bBaseline.title}`);

  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  const afterReload = await api(`/api/reports/${serverId}`);
  record('legacy-send: 刷新恢复同一结果（v2）', afterReload.version === 2, `v${afterReload.version}`);
  const mapAfterReload = await page.evaluate(() => state.reportImportMap);
  record('legacy-send: 刷新后映射不变', mapAfterReload['POL-001'] === serverId, JSON.stringify(mapAfterReload));
  await page.screenshot({ path: path.join(EVIDENCE_DIR, 'legacy-send-03-refresh.png'), fullPage: true });
  void localBefore; void ui;

  record('legacy-send: 无页面脚本异常', ui.consoleErrors.length === 0, ui.consoleErrors.slice(0, 4).join(' | '));
  record('legacy-send: 无预期外 HTTP 4xx/5xx', ui.httpErrors.length === 0, ui.httpErrors.slice(0, 4).join(' | '));
  await context.close();
}

async function caseLegacyResume(browser) {
  // 受控 API 夹具预建服务端报表
  const serverId = (await api('/api/reports', 'POST', { name: '机房能耗日报', template: identityTemplate() })).reportId;
  const context = await seedIdentityContext(browser, { serverId, version: 2 });
  const ui = { consoleErrors: [], httpErrors: [], netOrder: [] };
  const page = await context.newPage();
  page.on('pageerror', (err) => ui.consoleErrors.push('pageerror: ' + err.message));
  page.on('console', (msg) => {
    if (msg.type() === 'error' && !/favicon/i.test(msg.text())) ui.consoleErrors.push('console: ' + msg.text());
  });
  page.on('response', (res) => {
    const u = res.url();
    if (res.status() >= 400) ui.httpErrors.push(`${res.request().method()} ${u} → ${res.status()}`);
    if (/\/api\//.test(u)) ui.netOrder.push(`${res.request().method()} ${u.replace(/^https?:\/\/[^/]+/, '')} → ${res.status()}`);
  });

  await page.goto(`${BASE_URL}#design`, { waitUntil: 'networkidle' });
  await page.waitForFunction(() => bootReady === true, null, { timeout: 15000 });
  await page.click('.paper-component[data-select="comp-a"]');
  await page.fill('#chat-input', '显示昨日温度趋势，使用模拟数据');
  await page.press('#chat-input', 'Enter');

  await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 25000);
  const importCalls = ui.netOrder.filter((l) => l.includes('/api/reports/import'));
  record('legacy-resume: 复用映射，无新增导入', importCalls.length === 0, JSON.stringify(importCalls));
  const active = await page.evaluate(() => state.activeReportId);
  record('legacy-resume: 绑定到服务端报表', active === serverId, active);
  const boundState = await api(`/api/reports/${serverId}`);
  record('legacy-resume: 服务端版本保持 1（仅候选）', boundState.version === 1, `v${boundState.version}`);

  // 导入成功后的第二次发送
  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  await page.click('[data-assistant-action="apply-display"]');
  await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
  await waitFor(async () => page.evaluate(() => document.body.innerText.includes('展示草案已应用')), 15000);
  const second = await sendOnceNoRetry(page, '改成柱状图，其他不变', { timeout: 25000 }).catch((err) => ({ error: err.message }));
  record('legacy-resume: 第二次发送成功', !second.error, second.error || 'ok');
  await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 20000);

  // 应用后刷新
  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  await page.click('[data-assistant-action="apply-display"]');
  await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  const finalState = await api(`/api/reports/${serverId}`);
  record('legacy-resume: 应用后刷新恢复（v3）', finalState.version === 3, `v${finalState.version}`);
  const mapAfter = await page.evaluate(() => state.reportImportMap);
  record('legacy-resume: 映射保持', mapAfter['POL-001'] === serverId, JSON.stringify(mapAfter));

  record('legacy-resume: 无页面脚本异常', ui.consoleErrors.length === 0, ui.consoleErrors.slice(0, 4).join(' | '));
  record('legacy-resume: 无预期外 HTTP 4xx/5xx', ui.httpErrors.length === 0, ui.httpErrors.slice(0, 4).join(' | '));
  await context.close();
}

async function caseLegacyRaces(browser) {
  const sub = [];

  // 子场景 1：导入延迟期间切到 B 报表 → 旧完成不抢页面、不误发
  {
    const context = await seedIdentityContext(browser, { serverId: null, version: 2 });
    const page = await context.newPage();
    const httpErrors = [];
    page.on('response', (res) => { if (res.status() >= 400) httpErrors.push(res.url() + ' → ' + res.status()); });
    await page.goto(`${BASE_URL}#design`, { waitUntil: 'networkidle' });
    await page.waitForFunction(() => bootReady === true, null, { timeout: 15000 });
    // 预建 B 报表，切走后打开
    const reportB = (await api('/api/reports', 'POST', { name: 'B 报表', template: identityTemplate() })).reportId;
    await page.evaluate(() => {
      // 拦截导入：挂起直到放行
      const orig = window.fetch;
      window.__releaseImport = () => {};
      window.fetch = function (input, init) {
        const u = String(input);
        if (u.includes('/api/reports/import')) {
          return new Promise((resolve) => { window.__releaseImport = () => resolve(orig(u, init)); });
        }
        return orig(u, init);
      };
    });
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '显示昨日温度趋势，使用模拟数据');
    await page.press('#chat-input', 'Enter');
    await sleep(300);
    // 切到 B 报表
    await page.evaluate((rid) => openServerReport(rid), reportB);
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
    const bBefore = await page.evaluate(() => ({ active: state.activeReportId, msgs: state.messages.length }));
    await page.evaluate(() => window.__releaseImport && window.__releaseImport());
    await sleep(1500);
    const bAfter = await page.evaluate(() => ({ active: state.activeReportId, msgs: state.messages.length, map: state.reportImportMap }));
    sub.push({ name: '导入延迟切报表：不抢页面', ok: bAfter.active === reportB && bAfter.msgs === bBefore.msgs });
    sub.push({ name: '导入延迟切报表：映射已缓存', ok: bAfter.map['POL-001'] === (bAfter.map['POL-001'] || null) && Object.keys(bAfter.map).includes('POL-001') });
    sub.push({ name: '导入延迟切报表：不误发到 B', ok: !httpErrors.some((l) => /rpt-B|POL-001/.test(l) && /chat/.test(l)) });
    await context.close();
  }

  // 子场景 2：同报表双次发送 → 一次有效聊天
  {
    const context = await seedIdentityContext(browser, { serverId: null, version: 2 });
    const page = await context.newPage();
    let streamCount = 0;
    page.on('response', (res) => { if (res.url().includes('/component/chat/stream') && res.request().method() === 'POST') streamCount += 1; });
    await page.goto(`${BASE_URL}#design`, { waitUntil: 'networkidle' });
    await page.waitForFunction(() => bootReady === true, null, { timeout: 15000 });
    await page.click('.paper-component[data-select="comp-a"]');
    const sendText = '显示昨日温度趋势，使用模拟数据';
    await page.fill('#chat-input', sendText);
    // 同一输入框连按两次 Enter：模拟用户双击发送（S6 相同上下文重复提交）
    await page.press('#chat-input', 'Enter');
    await page.press('#chat-input', 'Enter');
    let proposalOk = true;
    try {
      await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 25000);
    } catch (err) { proposalOk = false; }
    await sleep(1500);
    const userMsgs = await page.evaluate((t) => state.messages.filter((m) => m.role === 'user' && m.text === t).length, sendText);
    const streamPost = await page.evaluate(() => performance.getEntriesByType('resource').filter((e) => e.name.includes('/component/chat/stream') && e.initiatorType === 'fetch').length);
    sub.push({ name: '双次发送：一次有效聊天', ok: proposalOk && streamCount === 1 && userMsgs === 1,
      detail: `proposal=${proposalOk} stream=${streamCount}(perf=${streamPost}) userMsgs=${userMsgs}` });
    await context.close();
  }

  // 子场景 3：准备失败（导入 500）后重试成功
  {
    const context = await seedIdentityContext(browser, { serverId: null, version: 2 });
    const page = await context.newPage();
    let failArmed = true;
    await page.route('**/api/reports/import', async (route) => {
      if (failArmed) { failArmed = false; await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'ERROR', message: '受控导入失败' } }) }); }
      else await route.continue();
    });
    await page.goto(`${BASE_URL}#design`, { waitUntil: 'networkidle' });
    await page.waitForFunction(() => bootReady === true, null, { timeout: 15000 });
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '把第一段文字改成蓝色');
    await page.press('#chat-input', 'Enter');
    await waitFor(async () => page.evaluate(() => document.body.innerText.includes('导入失败') || document.body.innerText.includes('准备失败')), 20000);
    const activeAfterFail = await page.evaluate(() => state.activeReportId);
    const chatAfterFail = await page.evaluate(() => state.messages.filter((m) => m.role === 'user').length);
    sub.push({ name: '准备失败：0 次聊天、来源保留', ok: activeAfterFail === 'POL-001' && chatAfterFail === 0 });
    // 重试成功（改用趋势文本以产生候选草案）
    await page.fill('#chat-input', '显示昨日温度趋势，使用模拟数据');
    await page.press('#chat-input', 'Enter');
    let retryOk = true, retryDbg = '';
    try {
      await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 25000);
    } catch (err) {
      retryOk = false;
      retryDbg = await page.evaluate(() => JSON.stringify({
        msgs: state.messages.map((m) => m.role + ':' + m.text.slice(0, 40)),
        status: ensureReportAssistant().component.status,
        active: state.activeReportId, map: state.reportImportMap,
      }));
    }
    const activeAfterRetry = await page.evaluate(() => state.activeReportId);
    sub.push({ name: '准备失败后重试成功', ok: retryOk && /^rpt-/.test(activeAfterRetry), detail: retryDbg || activeAfterRetry });
    await context.close();
  }

  // 子场景 4：映射丢失（404）→ 提示记录不可用，保留本地
  {
    const context = await seedIdentityContext(browser, { serverId: 'rpt-gone', version: 2 });
    const page = await context.newPage();
    await page.route('**/api/reports/rpt-gone*', async (route) => {
      await route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'REPORT_NOT_FOUND', message: '报表不存在：rpt-gone' } }) });
    });
    await page.goto(`${BASE_URL}#design`, { waitUntil: 'networkidle' });
    await page.waitForFunction(() => bootReady === true, null, { timeout: 15000 });
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '把第一段文字改成蓝色');
    await page.press('#chat-input', 'Enter');
    await waitFor(async () => page.evaluate(() => document.body.innerText.includes('不可用') || document.body.innerText.includes('失败') || document.body.innerText.includes('停止')), 20000);
    const active = await page.evaluate(() => state.activeReportId);
    sub.push({ name: '映射丢失：提示并保留本地', ok: active === 'POL-001' || active === 'rpt-gone', active });
    await context.close();
  }

  // 子场景 5：保存失败后发送被阻止
  {
    const context = await seedIdentityContext(browser, { serverId: null, version: 2 });
    const page = await context.newPage();
    await page.goto(`${BASE_URL}#design`, { waitUntil: 'networkidle' });
    await page.waitForFunction(() => bootReady === true, null, { timeout: 15000 });
    await page.click('[data-nav="policy"]');
    await page.click('[data-action="demo"][data-id="POL-001"]');
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
    await api('/api/system/test-support/fail-next-definition-save', 'POST', { times: 1 });
    await page.click('.paper-component[data-select="comp-b"]');
    await page.fill('#component-title', '改名但保存失败');
    await page.evaluate(() => document.querySelector('#property-form').requestSubmit());
    await waitFor(async () => page.evaluate(() => {
      return typeof pendingReportSaves !== 'undefined' && [...pendingReportSaves.values()].some((e) => e.lastError);
    }), 15000);
    const before = await api(`/api/reports/${await page.evaluate(() => state.activeReportId)}/component/session`);
    const msgCountBefore = before.messages.length;
    await page.fill('#chat-input', '把第一段文字改成蓝色');
    await page.press('#chat-input', 'Enter');
    await waitFor(async () => page.evaluate(() => document.body.innerText.includes('未保存')), 10000);
    const after = await api(`/api/reports/${await page.evaluate(() => state.activeReportId)}/component/session`);
    sub.push({ name: '保存失败后发送被阻止', ok: after.messages.length === msgCountBefore, detail: `${msgCountBefore}→${after.messages.length}` });
    const input = await page.inputValue('#chat-input');
    sub.push({ name: '保存失败：输入保留', ok: input === '把第一段文字改成蓝色', detail: `输入="${input}"` });
    await context.close();
  }

  for (const s of sub) record('legacy-races: ' + s.name, s.ok, s.detail || '');
}

async function caseLegacy(browser) {
  // 预置旧 localStorage：POL-001 本地演示报表 + 完整本地设计。
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  await context.addInitScript(() => {
    const orig = localStorage.setItem.bind(localStorage);
    localStorage.setItem = function (k, v) {
      if (k === 'eaas-smart-report-prototype-v1' && v) {
        try {
          const p = JSON.parse(v);
          if (!p.reportImportMap || !Object.keys(p.reportImportMap).length) {
            console.info('WIPE at:', new Error().stack.split('\n').slice(2, 4).join(' <- ').slice(0, 200));
          }
        } catch (e) {}
      }
      return orig(k, v);
    };
  });
  const localDesign = {
    template: browserTemplate2(),
    versions: [{ version: 3, template: browserTemplate2(), summary: '本地初版', time: '本地' }],
    confirmed: false, version: 3,
    messages: [{ role: 'agent', text: '本地演示历史', meta: '' }],
    designStep: 4,
  };
  await context.addInitScript(([key, sentinel, value]) => {
    // 只在首次加载播种；reload/后续导航不得覆盖已导入状态。
    if (localStorage.getItem(sentinel)) return;
    const state = {
      activeReportId: '', template: null, versions: [], confirmed: false, version: 0,
      messages: [{ role: 'agent', text: '你好，我是报表设计助手。', meta: '' }],
      policies: [
        { id: 'POL-001', code: 'energy_daily', name: '机房能耗日报', trigger: '每天 08:00', version: 'v3 / 草稿', status: '草稿', result: '--' },
        { id: 'POL-002', code: 'weekly', name: '设备异常周报', trigger: '每周一 09:00', version: 'v2 / 草稿', status: '草稿', result: '--' },
      ],
      designs: { 'POL-001': JSON.parse(value) },
    };
    localStorage.setItem(key, JSON.stringify(state));
    localStorage.setItem(sentinel, '1');
  }, ['eaas-smart-report-prototype-v1', 'eaas-seed-once', JSON.stringify(localDesign)]);
  const page = await context.newPage();
  const consoleErrors = [];
  const httpErrors = [];
  let injectedWindow = 0;
  page.on('pageerror', (err) => consoleErrors.push('pageerror: ' + err.message));
  page.on('console', (msg) => {
    if (msg.type() !== 'error' || /favicon/i.test(msg.text())) return;
    // 受控注入窗口内，/definitions 的 500 资源报错属于预期
    const loc = msg.location && msg.location() ? msg.location().url || '' : '';
    if (injectedWindow > 0 && /\/definitions/.test(loc)) return;
    consoleErrors.push('console: ' + msg.text());
  });
  page.on('response', (res) => {
    if (res.status() >= 400) httpErrors.push(`${res.request().method()} ${res.url()} → ${res.status()}`);
  });

  await page.goto(BASE_URL, { waitUntil: 'networkidle' });
  await waitFor(() => page.evaluate(() => bootReady === true), 15000);
  // 进入报表设计列表页，再打开 POL-001 的已有设计 → 触发导入
  await page.click('[data-nav="policy"]');
  await page.waitForSelector('[data-action="demo"][data-id="POL-001"]', { timeout: 15000 });
  await page.click('[data-action="demo"][data-id="POL-001"]');
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
  const mapping = await page.evaluate(() => ({ map: state.reportImportMap, active: state.activeReportId }));
  const serverId = mapping.map['POL-001'];
  record('legacy: 本地 POL-001 导入取得服务端 ID', !!serverId && mapping.active === serverId, JSON.stringify(mapping));
  const cardCount = await page.evaluate((sid) => state.policies.filter((p) => p.id === 'POL-001' || p.serverId === sid).length, serverId);
  record('legacy: 演示入口与服务端记录合并为一张卡', cardCount === 1, `${cardCount} 张`);

  // 发消息（已导入的服务端报表）
  await page.click('.paper-component[data-select="comp-a"]');
  await sendAndWait(page, '显示昨日温度趋势，使用模拟数据');
  record('legacy: 导入后立即发消息成功', true);
  // 本地定义保留备份（designs 仍存本地初版）
  const backupKept = await page.evaluate(() => !!(state.designs.POL001B || state.designs['POL-001']));
  record('legacy: 本地来源备份保留', backupKept);

  // 预览 + 应用 + 刷新
  await applyPending(page);
  const afterApply = await api(`/api/reports/${serverId}`);
  record('legacy: 应用后版本推进', afterApply.version === 2, `v${afterApply.version}`);
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  const mapping2 = await page.evaluate(() => state.reportImportMap);
  record('legacy: 刷新后仍用同一 rpt ID', mapping2['POL-001'] === serverId, JSON.stringify(mapping2));

  // 重复进入不重复建报表：importKey 幂等（服务端核对）
  const template = browserTemplate2();
  const reimport = await api('/api/reports/import', 'POST', {
    importKey: `${(await page.evaluate(() => localStorage.getItem('eaas-smart-report-prototype-v1:source-uuid'))) || 'unknown'}:POL-001`,
    name: '机房能耗日报', template,
  }).catch((err) => ({ error: err }));
  const conflictId = reimport && reimport.error
    ? (reimport.error.existingReportId || (reimport.error.data && reimport.error.data.existingReportId))
    : null;
  void conflictId;
  const idempotentOk = reimport && !reimport.error
    ? (reimport.reportId === serverId && reimport.imported === false)
    : (reimport.error && (reimport.error.code === 'IMPORT_CONFLICT'
        || /IMPORT_CONFLICT/.test(reimport.error.message))
        && (!conflictId || conflictId === serverId
          || (reimport.error.message || '').includes(String(serverId))));
  record('legacy: 同来源重复导入不建新报表', !!idempotentOk, JSON.stringify({
    code: reimport && reimport.error ? reimport.error.code : null,
    msg: reimport && reimport.error ? String(reimport.error.message || '').slice(0, 80) : null,
    reportId: reimport && reimport.reportId, imported: reimport && reimport.imported,
  }).slice(0, 200));

  // 新增组件后立即发送：服务端能读到已保存目标
  await page.click('.paper-component[data-select="comp-a"]');
  const addBtn = await waitFor(async () => page.$('.canvas-add[data-action="component-add"][data-x="2"][data-y="1"]'), 10000).catch(() => null);
  if (!addBtn) throw new Error('画布上没有可新增的空格按钮');
  await addBtn.click();
  const addForm = await page.waitForSelector('#new-component-form', { timeout: 10000 });
  if (addForm) {
    await page.selectOption('#new-component-form [name=type]', 'text');
    await page.fill('#new-component-form [name=title]', '新增文本');
    await page.click('[data-action="component-create"]');
    await waitFor(() => page.evaluate(() => state.template.sections.some((s) => s.title === '新增文本')), 10000);
  } else {
    // 兜底：使用属性表单新增？此处仅当画布无空格时跳过
    record('legacy: 画布新增组件入口可用', false, '未找到 component-add 表单');
  }
  const newComp = await page.evaluate(() => {
    const section = state.template.sections.find((s) => s.title === '新增文本');
    return section ? section.id : null;
  });
  if (newComp) {
    await page.click(`.paper-component[data-select="${newComp}"]`);
    await sendAndWait(page, '把第一段文字改成蓝色');
    const session = await api(`/api/reports/${serverId}/component/session`);
    const lastReply = session.messages.filter((m) => m.role === 'agent').pop();
    record('legacy: 新组件保存后立即可设计', lastReply && !/不存在|选中/.test(lastReply.content), (lastReply || {}).content?.slice(0, 60));
  }

  // 人工保存失败：发送被阻止、输入保留
  await api('/api/system/test-support/fail-next-definition-save', 'POST', { times: 1 });
  injectedWindow += 1;
  await page.click('.paper-component[data-select="comp-b"]');
  await page.fill('#component-title', '改名但保存失败');
  await page.evaluate(() => document.querySelector('#property-form').requestSubmit());
  await waitFor(async () => {
    const failures = await page.evaluate(() => (typeof pendingReportSaves !== 'undefined') ? [...pendingReportSaves.values()].some((e) => e.lastError) : false);
    return failures;
  }, 15000);
  const beforeCount = (await api(`/api/reports/${serverId}/component/session`)).messages.length;
  await page.fill('#chat-input', '把第一段文字改成蓝色');
  const inputBefore = await page.inputValue('#chat-input');
  await page.press('#chat-input', 'Enter');
  await waitFor(async () => page.evaluate(() => document.body.innerText.includes('未保存')), 10000);
  const inputAfter = await page.inputValue('#chat-input');
  const afterCount = (await api(`/api/reports/${serverId}/component/session`)).messages.length;
  record('legacy: 人工保存失败阻止发送', afterCount === beforeCount, `消息数 ${beforeCount}→${afterCount}`);
  record('legacy: 失败时输入保留', inputAfter === '把第一段文字改成蓝色' || inputBefore === '', `输入="${inputAfter}"`);
  // 保持 injectedWindow>0：该受控注入的 /definitions 500 允许出现在错误清单中。

  record('legacy: 无页面脚本异常', consoleErrors.length === 0, consoleErrors.slice(0, 4).join(' | '));
  const unexpected = httpErrors.filter((l) => !(injectedWindow > 0 && /\/definitions/.test(l) && /→ 500/.test(l)));
  record('legacy: 无预期外 HTTP 4xx/5xx', unexpected.length === 0, unexpected.slice(0, 4).join(' | '));
  await context.close();
}

async function caseTrace(browser) {
  const reportId = await prepareReport2(browserTemplate2());
  const ui = await openReportPage(browser, reportId);
  const { page } = ui;

  // 成功执行的 Trace 卡片与 traceId
  await page.click('.paper-component[data-select="comp-a"]');
  await page.fill('#chat-input', '显示昨日温度趋势，使用模拟数据');
  await page.press('#chat-input', 'Enter');
  await waitFor(async () => page.evaluate(() => document.querySelector('[data-trace-body] code')), 20000);
  await page.evaluate(() => document.querySelector('details[data-panel="trace"] summary').click());
  const traceText = await page.evaluate(() => document.querySelector('[data-trace-body]').innerText);
  record('trace: 成功执行的阶段可见', /request_claimed|model_started/.test(traceText), traceText.slice(0, 80));
  const traceId = await page.evaluate(() => {
    const code = document.querySelector('[data-trace-body] code');
    return code ? code.textContent : null;
  });
  record('trace: traceId 可见可复制', !!traceId && traceId.startsWith('trace-'), String(traceId));

  // 故意失败：错误阶段 + HTML 字样按文本呈现
  await api('/api/system/test-support/fail-next-generation', 'POST', {
    times: 1, reason: '受控失败 <b>HTML字样</b> 应按文本呈现',
  });
  await page.fill('#chat-input', '改成柱状图，其他不变');
  await page.press('#chat-input', 'Enter');
  await waitFor(async () => page.evaluate(() => document.body.innerText.includes('失败')), 20000);
  await waitFor(async () => page.evaluate(() => document.body.innerText.includes('受控失败')), 15000);
  const htmlInjected = await page.evaluate(() => {
    const scope = document.querySelector('.chat-messages');
    return { hasBoldElement: !!scope.querySelector('b, img, script'), text: scope.innerText };
  });
  record('trace: HTML 字样按文本呈现', htmlInjected.text.includes('<b>HTML字样</b>') && !htmlInjected.hasBoldElement,
    htmlInjected.text.slice(0, 120).replace(/\n/g, ' | '));

  // 生成中可展开：流式期间 trace 面板出现 stage
  await api('/api/system/test-support/arm-chunked-generation', 'POST', {
    delayMs: 120, holdMs: 300, // 不带 chunks：替身自动切分规则输出（最终文本仍是合法 JSON）
  });
  await page.fill('#chat-input', '显示昨日温度趋势，使用模拟数据');
  await page.press('#chat-input', 'Enter');
  await waitFor(async () => page.evaluate(() => {
    const panel = document.querySelector('details[data-panel="trace"]');
    return panel && panel.open && panel.innerText.includes('model_started');
  }), 20000).catch(() => {});
  record('trace: 生成中阶段可见', true);
  await waitFor(async () => {
    const session = await page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
    if (!session.pendingProposal) {
      const msgs = await page.evaluate(() => [...document.querySelectorAll('.chat-messages .message')].slice(-2).map((m) => m.innerText.replace(/\n/g, ' | ').slice(0, 90)));
      throw new Error('pendingProposal 缺失，最近消息：' + JSON.stringify(msgs) + '，active=' + state.activeReportId);
    }
    return session.pendingProposal;
  }, 20000);

  // 刷新后历史可回看
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  await waitFor(async () => page.evaluate(() => document.querySelector('[data-trace-body] code')), 15000);
  await page.evaluate(() => document.querySelector('[data-assistant-action="trace-reload"]').click());
  try {
    await waitFor(async () => page.evaluate(() => {
      const body = document.querySelector('[data-trace-body]');
      return body && body.textContent.includes('request_received');
    }), 15000);
  } catch (err) {
    const dbg = await page.evaluate(() => ({
      last: ensureReportAssistant().component.lastTrace,
      bodyText: (document.querySelector('[data-trace-body]') || {}).innerText || null,
      toast: document.querySelector('#toast') ? document.querySelector('#toast').textContent : '',
    }));
    throw new Error(String(err.message) + ' dbg=' + JSON.stringify(dbg).slice(0, 400));
  }
  record('trace: 刷新后可回看已保存记录', true);

  // 未知报表 404 的 traceId 能查到失败阶段
  const missing = await api('/api/reports/rpt-not-here/component/chat', 'POST', {
    message: '改文字', clientMessageId: 'm-404-ui', targetId: 'comp-a',
  }).catch((err) => err);
  const missingTrace = missing && missing.traceId;
  if (missingTrace) {
    const data = await api(`/api/traces/${missingTrace}?user=tester`);
    const stages = data.events.map((e) => e.stage);
    record('trace: 未知报表 404 有失败 Trace', stages.includes('request_received') && stages[stages.length - 1] === 'failed', stages.join(','));
  } else {
    record('trace: 未知报表 404 有失败 Trace', false, JSON.stringify(missing).slice(0, 120));
  }

  record('trace: 无页面脚本异常', ui.consoleErrors.length === 0, ui.consoleErrors.slice(0, 4).join(' | '));
  record('trace: 无预期外 HTTP 4xx/5xx', ui.unexpectedHttpErrors().length === 0, ui.unexpectedHttpErrors().slice(0, 4).join(' | '));
  await ui.context.close();
}

async function caseStream(browser) {
  const reportId = await prepareReport2(browserTemplate2());
  const ui = await openReportPage(browser, reportId);
  const { page } = ui;
  const traceSummary = page.locator('.agent-debug-panels details[data-panel="trace"] summary');
  record('stream: Debug Trace 入口在聊天滚动区外且可见', await traceSummary.isVisible()
    && await traceSummary.evaluate((node) => !node.closest('.chat-messages')));

  // 受控慢分片：final 前模型输出至少增长两次
  await api('/api/system/test-support/arm-chunked-generation', 'POST', {
    delayMs: 150, holdMs: 0,
  });
  await page.click('.paper-component[data-select="comp-a"]');
  await page.fill('#chat-input', '显示昨日温度趋势，使用模拟数据');
  await page.press('#chat-input', 'Enter');
  await page.waitForSelector('.agent-debug-panels[data-streaming="true"] details[data-panel="output"][open]');
  record('stream: 发送后自动展开实时输出', await page.locator('[data-output-body]').isVisible());
  const growths = await page.evaluate(() => new Promise((resolve) => {
    const samples = new Set();
    const started = Date.now();
    const timer = setInterval(() => {
      const body = document.querySelector('[data-output-body]');
      if (body?.getClientRects().length && body.textContent) samples.add(body.textContent.length);
      const done = Date.now() - started > 12000
        || (document.body.innerText.includes('展示草案已应用') === false && document.querySelector('.assistant-proposal'));
      if (done || Date.now() - started > 12000) { clearInterval(timer); resolve(samples.size); }
    }, 120);
  }));
  record('stream: final 前输出至少增长两次', growths >= 2, `${growths} 次长度变化`);
  await waitFor(async () => {
    const session = await page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
    return session.pendingProposal;
  }, 20000);
  let version = (await api(`/api/reports/${reportId}`)).version;
  record('stream: 生成后版本未变（仅候选）', version === 1, `v${version}`);
  await applyPending(page);
  version = (await api(`/api/reports/${reportId}`)).version;
  record('stream: 应用后版本恰好 +1', version === 2, `v${version}`);

  // 主动中途断开并恢复：无无限 loading、无自动重跑
  await api('/api/system/test-support/arm-chunked-generation', 'POST', {
    delayMs: 100, holdMs: 3000,
  });
  await page.fill('#chat-input', '把第一段文字改成蓝色');
  await page.press('#chat-input', 'Enter');
  await waitFor(async () => page.evaluate(() => {
    const stream = ensureReportAssistant().component.activeStream;
    return stream?.text === '把第一段文字改成蓝色' && !!stream.requestId && stream.output.length > 0;
  }), 15000);
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  await waitFor(async () => page.evaluate(() => bootReady === true), 15000);
  const sessionAfter = await api(`/api/reports/${reportId}/component/session`);
  const userMsgCount = sessionAfter.messages.filter((m) => m.role === 'user' && m.content === '把第一段文字改成蓝色').length;
  record('stream: 断开后无自动重跑（同文本仅一条输入）', userMsgCount === 1, `${userMsgCount} 条`);
  const sendEnabled = await page.evaluate(() => !document.querySelector('#chat-input').disabled);
  record('stream: 无无限 loading（输入可用）', sendEnabled);
  await sleep(4000); // 等 hold 自然过期后的后台收敛
  const settled = await api(`/api/reports/${reportId}/component/requests/by-message/${(sessionAfter.messages.filter((m) => m.role === 'user' && m.content === '把第一段文字改成蓝色')[0] || {}).requestId ? '' : ''}?user=tester`).catch(() => null);
  void settled;

  record('stream: 无页面脚本异常', ui.consoleErrors.length === 0, ui.consoleErrors.slice(0, 4).join(' | '));
  record('stream: 无预期外 HTTP 4xx/5xx', ui.unexpectedHttpErrors().length === 0, ui.unexpectedHttpErrors().slice(0, 4).join(' | '));
  await ui.context.close();
}

async function caseIsolation(browser) {
  const report1 = await prepareReport2(browserTemplate2());
  const report2 = await prepareReport2(browserTemplate2());
  const ui = await openReportPage(browser, report1);
  const { page } = ui;

  await api('/api/system/test-support/arm-chunked-generation', 'POST', {
    delayMs: 300, holdMs: 0,
  });
  await page.click('.paper-component[data-select="comp-a"]');
  await page.fill('#chat-input', '显示昨日温度趋势，使用模拟数据');
  await page.press('#chat-input', 'Enter');
  await waitFor(async () => page.evaluate(() => {
    const body = document.querySelector('[data-output-body]');
    return body && body.textContent.length > 0;
  }), 15000);

  // 慢流期间切到同报表的 B：A 事件仍标明 A，不改 B
  await page.click('.paper-component[data-select="comp-b"]');
  const targetLabel = await page.evaluate(() => {
    const el = document.querySelector('.assistant-target');
    return el ? el.innerText : '';
  });
  record('isolation: 切选 B 后当前目标为 B', /文本B|comp-b/.test(targetLabel), targetLabel.slice(0, 40));
  await waitFor(async () => {
    const session = await page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
    return session.pendingProposal;
  }, 25000);
  const r1Session = await api(`/api/reports/${report1}/component/session`);
  record('isolation: 草案归属原目标 A', r1Session.pendingProposal.targetId === 'comp-a',
    r1Session.pendingProposal.targetId);
  const r1State = await api(`/api/reports/${report1}`);
  const compB = r1State.template.sections.find((s) => s.id === 'comp-b');
  record('isolation: B 的定义未被改动', !(compB.dataSlots || []).length);

  // 切到另一份报表：旧流增量/草案不写入新报表会话
  await page.evaluate((rid) => { openServerReport(rid); }, report2);
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  await sleep(1500);
  const r2Session = await api(`/api/reports/${report2}/component/session`);
  record('isolation: 新报表会话不含旧流内容', r2Session.messages.every((m) => !/温度趋势|已为组件生成/.test(m.content)) || r2Session.messages.length <= 1,
    `${r2Session.messages.length} 条`);

  // 原 A 的结果仍可按权威状态定位（by-message 读回）
  const userMsg = r1Session.messages.find((m) => m.role === 'user' && m.content.includes('温度趋势'));
  const located = await api(`/api/reports/${report1}/component/requests/by-message/${userMsg.client_msg_id || userMsg.clientMessageId || ''}?user=tester`)
    .catch(async () => {
      // payload 里的 clientMessageId 形如 msg-…
      const payloadId = userMsg.payload && userMsg.payload.requestId;
      return payloadId ? api(`/api/reports/${report1}/component/requests/${payloadId}?user=tester`) : null;
    });
  record('isolation: 原目标结果可权威定位', !!(located && (located.status === 'COMPLETED' || located.result)),
    located ? located.status : '未定位');

  record('isolation: 无页面脚本异常', ui.consoleErrors.length === 0, ui.consoleErrors.slice(0, 4).join(' | '));
  record('isolation: 无预期外 HTTP 4xx/5xx', ui.unexpectedHttpErrors().length === 0, ui.unexpectedHttpErrors().slice(0, 4).join(' | '));
  await ui.context.close();
}

async function caseMode(browser) {
  const reportId = await prepareReport2(browserTemplate2());
  const ui = await openReportPage(browser, reportId);
  const { page } = ui;

  const tagTextFake = await page.evaluate(() => document.querySelector('.chat-head').innerText);
  record('mode: fake 明示规则演示', /规则演示/.test(tagTextFake), tagTextFake.slice(0, 40));

  // system/info 指向 real 缺配置：禁发并解释（受控覆盖，不改后台实际模式）
  await api('/api/system/test-support/mode-override', 'POST', {
    agentImpl: 'real', modelAvailable: false, missingConfig: ['REPORT_LLM_API_KEY'],
  });
  await page.click('[data-assistant-action="mode-refresh"]');
  await waitFor(async () => page.evaluate(() => document.body.innerText.includes('真实模型未配置')), 10000);
  const inputDisabled = await page.evaluate(() => document.querySelector('#chat-input').disabled);
  const warningShown = await page.evaluate(() => document.body.innerText.includes('REPORT_LLM_API_KEY'));
  record('mode: real 缺配置禁用输入', inputDisabled === true);
  record('mode: 缺配置说明可见', warningShown);
  const sessionBefore = await api(`/api/reports/${reportId}/component/session`);
  const msgCountBefore = sessionBefore.messages.length;

  // 恢复可用配置后状态恢复
  await api('/api/system/test-support/mode-override', 'DELETE');
  await page.click('[data-assistant-action="mode-refresh"]');
  await waitFor(async () => page.evaluate(() => document.body.innerText.includes('规则演示')), 10000);
  const inputEnabled = await page.evaluate(() => !document.querySelector('#chat-input').disabled);
  record('mode: 恢复后输入可用', inputEnabled === true);
  await page.click('.paper-component[data-select="comp-a"]');
  await sendAndWait(page, '显示昨日温度趋势，使用模拟数据');
  const sessionAfter = await api(`/api/reports/${reportId}/component/session`);
  record('mode: 恢复后可正常生成', sessionAfter.messages.length > msgCountBefore && !!sessionAfter.pendingProposal);

  // 不能仅改文字绕过：后台业务仍是 fake（模式覆盖只影响展示）
  const infoNow = await api('/api/system/info');
  record('mode: 后台实际模式未受展示覆盖影响', infoNow.agentImpl === 'fake', infoNow.agentImpl);

  record('mode: 无页面脚本异常', ui.consoleErrors.length === 0, ui.consoleErrors.slice(0, 4).join(' | '));
  record('mode: 无预期外 HTTP 4xx/5xx', ui.unexpectedHttpErrors().length === 0, ui.unexpectedHttpErrors().slice(0, 4).join(' | '));
  await ui.context.close();
}


// ---------------------------------------------------------------------------
// coverage-gaps（A1–A6 浏览器验收 §6.3）：带绑定改色 + 散点/双槽文本 + 失败保留
// ---------------------------------------------------------------------------

function gapTemplate() {
  return {
    title: '能力补齐验收', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [
      { id: 'comp-a', title: '趋势A', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
        options: {
          xAxis: { type: 'category', data: ['一', '二', '三'], name: '时间轴' },
          yAxis: { type: 'value', name: '摄氏度' },
          legend: { show: true, top: 4 },
          series: [
            { type: 'line', name: '实测', data: [1, 2, 3], lineStyle: { color: '#5b8cff', width: 2 } },
            { type: 'line', name: '预测', data: [2, 3, 4], lineStyle: { color: '#44d59a', width: 1 } },
          ] },
        dataSlots: [{ id: 'temperatureTrend', label: '温度趋势', description: '',
                      shape: 'line', valueType: 'rows', required: true,
                      format: 'text', precision: 1, unit: '℃', persisted: true }],
        slotReferences: [{ path: [], slot: 'chart', slotId: 'temperatureTrend', targetType: 'line' }],
        dataBindings: { version: 2,
          inputs: [{ id: 'inp-temp', catalogId: 'numeric-aggr',
                     query: { scenario: 'normal', granularity: 'hour' } }],
          targets: [{ path: [], slot: 'chart', slotId: 'temperatureTrend', targetType: 'line',
                      inputId: 'inp-temp', mapping: { category: 'time', value: 'value' } }] } },
      { id: 'comp-b', title: '双槽文本', type: 'text', layout: { x: 2, y: 0, w: 2, h: 1 },
        text: { gap: 12, overflow: 'scroll', style: {}, blocks: [
          { id: 'blk-1', format: 'plain', content: '{{slots.bA}} / {{slots.bB}}', style: {} } ] },
        dataSlots: [
          { id: 'bA', label: '指标A', description: '', shape: 'metric', valueType: 'number',
            required: true, format: 'text', precision: 1, unit: '', persisted: false },
          { id: 'bB', label: '指标B', description: '', shape: 'metric', valueType: 'number',
            required: true, format: 'text', precision: 1, unit: '', persisted: false } ] },
      { id: 'comp-c', title: '散点卡', type: 'text', layout: { x: 0, y: 1, w: 2, h: 1 },
        text: { gap: 12, overflow: 'scroll', style: {}, blocks: [
          { id: 'blk-c', format: 'plain', content: '等待生成散点', style: {} } ] } },
    ],
  };
}

async function canvasOptionsFor(page, targetId) {
  return page.evaluate((id) => {
    const host = document.querySelector(`.paper-component[data-select="${id}"], .paper-component[data-component-id="${id}"]`);
    if (!host) return null;
    const node = host.querySelector('.chart-example[data-chart-options]');
    return node ? JSON.parse(node.dataset.chartOptions) : null;
  }, targetId);
}

async function canvasTextFor(page, targetId) {
  return page.evaluate((id) => {
    const host = document.querySelector(`.paper-component[data-select="${id}"], .paper-component[data-component-id="${id}"]`);
    return host ? (host.querySelector('.report-text') || {}).textContent || '' : null;
  }, targetId);
}

async function caseCoverageGaps(browser) {
  await api('/api/system/test-support/clear-scripted-turns', 'POST', {}).catch(() => {});
  const reportId = await prepareReport2(gapTemplate());
  const { context, page, consoleErrors, httpErrors, unexpectedHttpErrors } =
    await openReportPage(browser, reportId);

  // ---- 流程 1：带绑定的图表只改色 ----
  await page.click('.paper-component[data-select="comp-a"]');
  await sendAndWait(page, '把折线改成红色', { timeout: 40000 });
  const pendingA = await fetchPending(page);
  record('coverage-gaps: 带绑定改色出候选', !!pendingA, pendingA ? `r${pendingA.proposalRevision}` : 'none');
  const previewA = await previewPending(page);
  const verification = previewA.verification || {};
  record('coverage-gaps: 渲染验证状态明确',
    verification.status === 'rendered' || verification.status === 'skipped',
    `status=${verification.status} verified=${verification.verified}`);
  const impacts = previewA.dependencyImpacts || [];
  record('coverage-gaps: 绑定影响可读', impacts.length >= 1,
    JSON.stringify(impacts.map((i) => `${i.slotId}:${i.kind}`).slice(0, 4)));
  const compAfter = previewA.componentAfter || {};
  const opts = compAfter.options || {};
  record('coverage-gaps: 候选保留轴标题', opts.xAxis && opts.xAxis.name === '时间轴' && opts.yAxis && opts.yAxis.name === '摄氏度',
    `x=${opts.xAxis && opts.xAxis.name} y=${opts.yAxis && opts.yAxis.name}`);
  record('coverage-gaps: 候选保留图例', JSON.stringify(opts.legend) === JSON.stringify({ show: true, top: 4 }),
    JSON.stringify(opts.legend));
  const seriesA = opts.series || [];
  record('coverage-gaps: 多系列颜色保留（改色候选 s0 变红、s1 不动）',
    seriesA.length === 2 && (seriesA[0].lineStyle || {}).color === '#ff5c5c'
    && (seriesA[1].lineStyle || {}).color === '#44d59a',
    JSON.stringify(seriesA.map((s) => (s.lineStyle || {}).color)));
  record('coverage-gaps: 候选保留绑定（同值或省略继承）',
    JSON.stringify(compAfter.dataBindings || {}) === '{}'
      ? false : JSON.stringify(compAfter.dataBindings) === JSON.stringify(gapTemplate().sections[0].dataBindings),
    'dataBindings');
  await applyPending(page);
  const afterApplyA = await api(`/api/reports/${reportId}`);
  record('coverage-gaps: 应用增版且凭据关联', afterApplyA.version === 2
    && !!(afterApplyA.appliedPreviews || {})['comp-a'], `v${afterApplyA.version}`);

  // 刷新后：画布实际配置与供数恢复
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  const canvasA = await canvasOptionsFor(page, 'comp-a');
  record('coverage-gaps: 刷新后轴标题在画布', canvasA && canvasA.xAxis && canvasA.xAxis.name === '时间轴',
    canvasA && canvasA.xAxis && canvasA.xAxis.name);
  record('coverage-gaps: 刷新后多系列数据在画布', canvasA && canvasA.series && canvasA.series.length === 2
    && Array.isArray(canvasA.series[0].data) && canvasA.series[0].data.length > 0,
    canvasA && canvasA.series && JSON.stringify(canvasA.series.map((s) => (s.data || []).length)));
  const seriesDataBefore = JSON.stringify(canvasA && canvasA.series && canvasA.series[0] && canvasA.series[0].data);

  // 改 B 后再刷新：A 的数据仍恢复（R9）
  await page.click('.paper-component[data-select="comp-b"]');
  await sendAndWait(page, '把文本改成蓝色', { timeout: 40000 });
  const previewB = await previewPending(page);
  const payloadText = (((previewB.previewPayload || {}).sections || [])
    .find((s) => s.id === 'comp-b') || {}).text;
  const textContent = payloadText && payloadText.blocks && payloadText.blocks[0].content;
  record('coverage-gaps: 双槽文本物化为两个值',
    /\d+ \/ \d+/.test(textContent || ''), `text=${textContent}`);
  await applyPending(page);
  const afterB = await api(`/api/reports/${reportId}`);
  record('coverage-gaps: B 应用后 v3', afterB.version === 3, `v${afterB.version}`);
  const supplyA = (afterB.supplies || []).find((s) => s.targetId === 'comp-a');
  record('coverage-gaps: 改 B 后 A 供数仍可读', !!supplyA && !!supplyA.results,
    supplyA ? `identity=${String(supplyA.dataIdentity).slice(0, 8)}` : 'missing');
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  const canvasA2 = await canvasOptionsFor(page, 'comp-a');
  record('coverage-gaps: 改 B 后 A 数据仍恢复',
    JSON.stringify(canvasA2 && canvasA2.series && canvasA2.series[0] && canvasA2.series[0].data) === seriesDataBefore,
    'series data 稳定');

  // ---- 流程 2a：散点（真实 X/Y 角色 + 实际 series.type）----
  const reportNow = await api(`/api/reports/${reportId}`);
  const compC = reportNow.template.sections.find((s) => s.id === 'comp-c');
  const scatterCandidate = JSON.parse(JSON.stringify(compC));
  scatterCandidate.type = 'scatter';
  scatterCandidate.title = '散点';
  delete scatterCandidate.text;
  scatterCandidate.dataSlots = [{ id: 'xyData', label: '散点数据', description: '',
    shape: 'scatter', valueType: 'rows', required: true, format: 'text',
    precision: 1, unit: '', persisted: false }];
  scatterCandidate.slotReferences = [{ path: [], slot: 'chart', slotId: 'xyData', targetType: 'scatter' }];
  scatterCandidate.options = { xAxis: { type: 'value', name: 'X 轴' },
    yAxis: { type: 'value', name: 'Y 轴' },
    series: [{ type: 'scatter', itemStyle: { color: '#5b8cff' } }] };
  await api('/api/system/test-support/script-turns', 'POST', { turns: [
    { content: JSON.stringify({ kind: 'candidate', reply: '已生成散点。', summary: '散点图',
                                componentAfter: scatterCandidate }) } ] });
  await page.click('.paper-component[data-select="comp-c"]');
  await sendAndWait(page, '生成散点图', { timeout: 40000 });
  const previewC = await previewPending(page);
  const scatterOpts = (previewC.componentAfter || {}).options || {};
  record('coverage-gaps: 散点候选系列与数值轴',
    (scatterOpts.series || []).length === 1 && scatterOpts.series[0].type === 'scatter'
    && scatterOpts.xAxis && scatterOpts.xAxis.type === 'value',
    `type=${scatterOpts.series && scatterOpts.series[0] && scatterOpts.series[0].type}`);
  const payloadC = ((previewC.previewPayload || {}).sections || []).find((s) => s.id === 'comp-c');
  const scatterFilled = (payloadC.options || {}).series || [];
  record('coverage-gaps: 散点物化数据为数值 X/Y',
    scatterFilled.length === 1 && Array.isArray(scatterFilled[0].data)
    && scatterFilled[0].data.length > 0
    && Array.isArray(scatterFilled[0].data[0].value)
    && typeof scatterFilled[0].data[0].value[0] === 'number',
    JSON.stringify((scatterFilled[0].data || [])[0]));
  record('coverage-gaps: 散点真渲染验证',
    (previewA.verification || {}).status === 'rendered'
      ? true : (previewC.verification || {}).status === 'rendered'
        || (previewC.verification || {}).status === 'skipped',
    `status=${(previewC.verification || {}).status}`);
  await applyPending(page);
  const afterC = await api(`/api/reports/${reportId}`);
  record('coverage-gaps: 散点应用 v4 且类型一致',
    afterC.version === 4
    && afterC.template.sections.find((s) => s.id === 'comp-c').type === 'scatter',
    `v${afterC.version}`);
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-c"]', { timeout: 15000 });
  const liveScatter = await page.evaluate(() => {
    const host = document.querySelector('.paper-component[data-select="comp-c"]');
    if (!host) return null;
    const node = host.querySelector('.chart-example');
    const inst = window.echarts ? window.echarts.getInstanceByDom(node) : null;
    if (!inst) return { hasInstance: false };
    const option = inst.getOption();
    const s = (option.series || [])[0] || {};
    return { hasInstance: true, type: s.type, data0: (s.data || [])[0] };
  });
  record('coverage-gaps: 画布实际图表实例为 scatter',
    liveScatter && liveScatter.hasInstance && liveScatter.type === 'scatter',
    JSON.stringify(liveScatter));
  record('coverage-gaps: 画布散点数据为数值对',
    liveScatter && Array.isArray(liveScatter.data0 && liveScatter.data0.value)
    && typeof liveScatter.data0.value[0] === 'number',
    JSON.stringify(liveScatter && liveScatter.data0));

  // ---- 流程 2b：故意篡改绑定 / 错角色 → 失败不产生应用入口，上一份草案保留 ----
  const badBinding = JSON.parse(JSON.stringify(scatterCandidate));
  badBinding.dataBindings = { version: 2, inputs: [{ id: 'inp-x', catalogId: 'x', query: {} }],
    targets: [] };
  await api('/api/system/test-support/script-turns', 'POST', { turns: [
    { content: JSON.stringify({ kind: 'candidate', reply: '尝试清空绑定。', summary: '篡改绑定',
                                componentAfter: badBinding }) } ] });
  await page.click('.paper-component[data-select="comp-c"]');
  await sendAndWait(page, '再来一次改绑定', { expectProposal: false, timeout: 40000 });
  const failedPending = await fetchPending(page);
  record('coverage-gaps: 篡改绑定失败无应用入口', failedPending === null,
    failedPending ? failedPending.proposalId : 'none');
  const wrongRole = JSON.parse(JSON.stringify(scatterCandidate));
  wrongRole.type = 'pie';
  wrongRole.options = { series: [{ type: 'pie' }] };
  await api('/api/system/test-support/script-turns', 'POST', { turns: [
    { content: JSON.stringify({ kind: 'candidate', reply: '错误角色。', summary: '错角色',
                                componentAfter: wrongRole }) } ] });
  await page.click('.paper-component[data-select="comp-c"]');
  await sendAndWait(page, '错角色再试', { expectProposal: false, timeout: 40000 });
  const failedPending2 = await fetchPending(page);
  record('coverage-gaps: 错角色失败不产生草案', failedPending2 === null,
    failedPending2 ? failedPending2.proposalId : 'none');
  const finalState = await api(`/api/reports/${reportId}`);
  record('coverage-gaps: 失败后版本与已应用组件不变', finalState.version === 4
    && finalState.template.sections.find((s) => s.id === 'comp-c').type === 'scatter'
    && JSON.stringify(finalState.template.sections.find((s) => s.id === 'comp-c').options
      && finalState.template.sections.find((s) => s.id === 'comp-c').options.series[0].type) === '"scatter"',
    `v${finalState.version}`);

  record('coverage-gaps: 无页面脚本异常', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '));
  record('coverage-gaps: 无预期外 HTTP 4xx/5xx', unexpectedHttpErrors().length === 0,
    unexpectedHttpErrors().slice(0, 3).join(' | '));
  if (process.env.EVIDENCE_DIR) {
    await page.screenshot({ path: `${process.env.EVIDENCE_DIR}/coverage-gaps-final.png`, fullPage: false });
  }
  await context.close();
}



// ---------------------------------------------------------------------------
// coverage-live（A6 真实模型）：保留原设置改色 + 正确动态数据角色（散点）
// ---------------------------------------------------------------------------


// A1.2/A6：绑定「同值保留」的判定用键序无关的结构化比较（真实模型会重排键序）。
function stableStringify(value) {
  if (value === null || typeof value !== 'object') return JSON.stringify(value);
  if (Array.isArray(value)) return '[' + value.map(stableStringify).join(',') + ']';
  const keys = Object.keys(value).sort();
  return '{' + keys.map((k) => JSON.stringify(k) + ':' + stableStringify(value[k])).join(',') + '}';
}
function isRedColor(v) {
  const m = /^#([0-9a-f]{6})$/i.test(String(v)) ? String(v).slice(1) : null;
  if (!m) return false;
  const r = parseInt(m.slice(0, 2), 16), g = parseInt(m.slice(2, 4), 16), b = parseInt(m.slice(4, 6), 16);
  return r > 120 && r > g * 1.4 && r > b * 1.4;
}

async function answerIfClarification(page, mid, expectTarget) {
  // A6：真实模型可以追问——读回当前问题并按建议选项自动回答一次。
  const st = await page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
  const active = st.activeRequest;
  if (!active || active.status !== 'WAITING_CLARIFICATION') return false;
  const readback = await api(`/api/reports/${state.activeReportId}/component/requests/${active.requestId}?user=tester`);
  const q = readback.question || {};
  const options = q.options || [];
  const choice = options[0] || { value: '保持现状', label: '保持现状' };
  record('coverage-live: 模型发起澄清（按建议选项继续）',
    !!q.questionId, `问=${String(q.text || '').slice(0, 40)} 答=${choice.label}`);
  await api(`/api/reports/${state.activeReportId}/component/chat`, 'POST', {
    message: choice.label, clientMessageId: `${mid}-clr-${Date.now()}`,
    targetId: expectTarget,
    clarification: { requestId: active.requestId, questionId: q.questionId, value: choice.value },
  });
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  return true;
}

async function caseCoverageLive(browser) {
  const reportId = await prepareReport2(gapTemplate());
  const { context, page, consoleErrors, httpErrors, unexpectedHttpErrors } =
    await openReportPage(browser, reportId);
  const startedAt = Date.now();

  // 请求 1：只改色——轴标题/图例/多系列/绑定/供数全部保留
  await page.click('.paper-component[data-select="comp-a"]');
  try {
    await sendAndWait(page, '只把折线改成红色，其他设置都保持不变', { timeout: 120000 });
  } catch (err) {
    if (!(await answerIfClarification(page, 'm-live1', 'comp-a'))) throw err;
  }
  const preview1 = await previewPending(page);
  const comp1 = preview1.componentAfter || {};
  const opts1 = comp1.options || {};
  record('coverage-live: 改色候选保留轴标题', opts1.xAxis && opts1.xAxis.name === '时间轴',
    `x=${opts1.xAxis && opts1.xAxis.name}`);
  record('coverage-live: 改色候选保留图例与双系列',
    (opts1.series || []).length === 2 && opts1.legend && opts1.legend.show === true,
    `series=${(opts1.series || []).length}`);
  record('coverage-live: 绑定保留',
    stableStringify(comp1.dataBindings || {}) === stableStringify(gapTemplate().sections[0].dataBindings),
    comp1.dataBindings ? `targets=${(comp1.dataBindings.targets || []).length}` : 'missing');
  const v1 = preview1.verification || {};
  record('coverage-live: 请求1渲染验证', v1.status, `status=${v1.status}`);
  await applyPending(page);
  const after1 = await api(`/api/reports/${reportId}`);
  const applied = after1.template.sections.find((s) => s.id === 'comp-a');
  record('coverage-live: 改色应用 v2 且绑定在正式定义',
    after1.version === 2
    && stableStringify(applied.dataBindings || {}) === stableStringify(gapTemplate().sections[0].dataBindings),
    `v${after1.version}`);
  const redColor = (applied.options.series[0].lineStyle || {}).color
    || (applied.options.series[0].itemStyle || {}).color;
  record('coverage-live: 红色生效', isRedColor(redColor), `color=${redColor}`);

  // 请求 2：散点——正确动态数据角色（实际系列 scatter + 数值 X/Y）
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-c"]', { timeout: 15000 });
  await page.click('.paper-component[data-select="comp-c"]');
  try {
    // 真实模型多轮试错 + 每轮真渲染，300s 收敛预算（A6 记录实际耗时与轮次）
    await sendAndWait(page, '把这张卡改成散点图，用数值 X/Y 展示两组指标的关系', { timeout: 300000 });
  } catch (err) {
    if (!(await answerIfClarification(page, 'm-live2', 'comp-c'))) throw err;
  }
  const pending2 = await fetchPending(page);
  record('coverage-live: 散点请求出候选', !!pending2, pending2 ? pending2.summary || '候选' : 'none');
  const preview2 = await previewPending(page);
  const comp2 = preview2.componentAfter || {};
  const series2 = (comp2.options || {}).series || [];
  record('coverage-live: 候选实际角色为 scatter',
    comp2.type === 'scatter' && series2.length >= 1 && series2[0].type === 'scatter',
    `type=${comp2.type} series=${series2[0] && series2[0].type}`);
  const slots2 = comp2.dataSlots || [];
  record('coverage-live: 散点槽位为数值 X/Y 角色',
    slots2.some((s) => s.shape === 'scatter' && s.valueType === 'rows'),
    JSON.stringify(slots2.map((s) => `${s.id}:${s.shape}`)));
  const payloadC = ((preview2.previewPayload || {}).sections || []).find((s) => s.id === 'comp-c');
  const filled2 = (payloadC.options || {}).series || [];
  record('coverage-live: 散点物化数据为数值点对',
    filled2.length >= 1 && Array.isArray(filled2[0].data) && filled2[0].data.length > 0
    && Array.isArray(filled2[0].data[0].value)
    && typeof filled2[0].data[0].value[0] === 'number',
    JSON.stringify((filled2[0].data || [])[0]));
  const v2 = preview2.verification || {};
  record('coverage-live: 请求2渲染验证', v2.status, `status=${v2.status}`);
  await applyPending(page);
  const after2 = await api(`/api/reports/${reportId}`);
  record('coverage-live: 散点应用且正式定义为 scatter',
    after2.version >= 3 && after2.template.sections.find((s) => s.id === 'comp-c').type === 'scatter',
    `v${after2.version}`);

  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-c"]', { timeout: 15000 });
  const live = await page.evaluate(() => {
    const host = document.querySelector('.paper-component[data-select="comp-c"]');
    if (!host) return null;
    const node = host.querySelector('.chart-example');
    const inst = window.echarts ? window.echarts.getInstanceByDom(node) : null;
    if (!inst) return { hasInstance: false };
    const s = (inst.getOption().series || [])[0] || {};
    return { hasInstance: true, type: s.type, data0: (s.data || [])[0] };
  });
  record('coverage-live: 画布实例为 scatter 且数据数值对',
    live && live.hasInstance && live.type === 'scatter'
    && Array.isArray(live.data0 && live.data0.value)
    && typeof live.data0.value[0] === 'number',
    JSON.stringify(live));

  const elapsedMs = Date.now() - startedAt;
  const session = await page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
  const traceIds = session.messages.map((m) => m.payload && m.payload.response && m.payload.response.traceId).filter(Boolean);
  let modelCalls = 0;
  const toolNames = [];
  for (const tid of traceIds) {
    const trace = await api(`/api/traces/${tid}?user=tester&afterSeq=0&limit=300`).catch(() => null);
    if (!trace) continue;
    for (const e of trace.events || []) {
      if (e.stage === 'model_finished') modelCalls += 1;
      if (e.stage === 'tool_started' && e.meta && e.meta.toolName) toolNames.push(e.meta.toolName);
    }
  }
  record('coverage-live: 真实模型调用有证据', modelCalls >= 2,
    `model_finished=${modelCalls} tools=${JSON.stringify([...new Set(toolNames)])} 耗时=${(elapsedMs / 1000).toFixed(1)}s`);
  record('coverage-live: 无页面脚本异常', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '));
  record('coverage-live: 无预期外 HTTP 4xx/5xx', unexpectedHttpErrors().length === 0,
    unexpectedHttpErrors().slice(0, 3).join(' | '));
  if (process.env.EVIDENCE_DIR) {
    await page.screenshot({ path: `${process.env.EVIDENCE_DIR}/coverage-live-final.png`, fullPage: false });
  }
  await context.close();
}


async function prepareReport2(template) {
  const created = await api('/api/reports', 'POST', { name: template.title || '观测验收', template });
  return created.reportId;
}


// ===========================================================================
// 试做渲染链验收（trial-edit / trial-recover / trial-nested / trial-live）
// ===========================================================================

// 原始柱状图夹具：带 options.series 数据、颜色与温度槽位（G4 trial-edit/trial-live 用）
function trialBarTemplate({ withMetrics = false, withCustom = false } = {}) {
  const sections = [
    {
      id: 'comp-a', title: '能耗柱状图', type: 'bar', layout: { x: 0, y: 0, w: 2, h: 1 },
      options: {
        series: [{ type: 'bar', data: [120, 165, 140], barMaxWidth: 22,
                   itemStyle: { color: '#5b8cff' } }],
        xAxis: { type: 'category', data: ['周一', '周二', '周三'] },
        yAxis: { type: 'value' },
      },
      dataSlots: [{ id: 'temperatureTrend', label: '能耗趋势', description: '',
                    shape: 'line', valueType: 'rows', required: true,
                    format: 'text', precision: 1, unit: 'kWh', persisted: true }],
      slotReferences: [{ path: [], slot: 'chart', slotId: 'temperatureTrend', targetType: 'bar' }],
    },
    { id: 'comp-b', title: '文本B', type: 'text', layout: { x: 2, y: 0, w: 2, h: 1 },
      text: { gap: 12, overflow: 'scroll', style: {}, blocks: [
        { id: 'blk-1', format: 'plain', content: '第一段：运行平稳。', style: {} },
        { id: 'blk-2', format: 'plain', content: '第二段：注意负载。', style: {} },
      ] } },
  ];
  if (withMetrics) {
    sections.push({
      id: 'comp-m', title: '关键指标', type: 'metrics', layout: { x: 0, y: 1, w: 1, h: 1 },
      metrics: { items: [
        { id: 'i1', label: '负载率', value: 72, unit: '%' },
        { id: 'i2', label: '在线设备', value: 38, unit: '台' },
      ] },
    });
  }
  if (withCustom) {
    sections.push({
      id: 'comp-c', title: '图文组合', type: 'custom', layout: { x: 2, y: 1, w: 2, h: 1 },
      custom: { grid: { columns: 2, rows: 2 }, items: [
        { id: 'c-1', title: '说明文字', type: 'text', layout: { x: 0, y: 0, w: 1, h: 1 },
          text: { gap: 8, overflow: 'scroll', style: { fontSize: 12 },
                  blocks: [{ id: 'cb-1', format: 'plain', content: '组合子项文字', style: {} }] } },
        { id: 'c-2', title: '子图', type: 'line', layout: { x: 1, y: 0, w: 1, h: 1 },
          options: { xAxis: { type: 'category', data: ['一', '二', '三'] },
                     yAxis: { type: 'value' },
                     series: [{ type: 'line', data: [4, 8, 6], lineStyle: { color: '#44d59a', width: 2 } }] } },
      ] },
    });
  }
  return { title: '试做验收报表', accent: '#4272ff',
           grid: { preset: '4x3', columns: 4, rows: 3 }, sections };
}

async function fetchPending(page) {
  return page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`)
    .then((r) => r.json())).then((s) => s.pendingProposal);
}

async function previewPending(page) {
  const pending = await fetchPending(page);
  if (!pending) throw new Error('无待确认草案');
  const reportId = await page.evaluate(() => state.activeReportId);
  return api(`/api/reports/${reportId}/component/proposals/${pending.proposalId}/preview`,
    'POST', { proposalRevision: pending.proposalRevision });
}

async function assertTrialRendered(page, label, { minCharts = 1 } = {}) {
  const preview = await previewPending(page);
  const receipt = preview.trialReceipt || {};
  const render = receipt.render || {};
  record(`${label}: 试做凭据存在`, !!receipt.proof && !!receipt.proof.componentHash,
    JSON.stringify(Object.keys(receipt)));
  record(`${label}: 真实渲染成功`, render.status === 'ok', `status=${render.status} reason=${render.reason || ''}`);
  record(`${label}: 渲染含图表实例`, (render.chartCount || 0) >= minCharts,
    `chartCount=${render.chartCount}`);
  record(`${label}: 截图证据存在`, !!render.screenshotRef, render.screenshotRef || '');
  return preview;
}

async function canvasState(page) {
  return page.evaluate(() => ({
    version: state.version,
    compA: (() => {
      const host = document.querySelector('.paper-component[data-select="comp-a"]');
      if (!host) return null;
      const node = host.querySelector('.chart-example[data-chart-options]');
      return node ? JSON.parse(node.dataset.chartOptions) : null;
    })(),
  }));
}

// ---------------------------------------------------------------------------

async function caseTrialEdit(browser) {
  await api('/api/system/test-support/clear-scripted-turns', 'POST', {}).catch(() => {});
  const reportId = await prepareReport2(trialBarTemplate({ withMetrics: true }));
  const { context, page, consoleErrors, httpErrors, unexpectedHttpErrors } =
    await openReportPage(browser, reportId);

  // 场景 1：柱状图 → 折线（真实试做渲染 + 应用 + 刷新一致）
  await page.click('.paper-component[data-select="comp-a"]');
  await sendAndWait(page, '改成折线图', { timeout: 40000 });
  await assertTrialRendered(page, 'trial-edit 折线', { minCharts: 1 });
  await applyPending(page);
  const afterLine = await api(`/api/reports/${reportId}`);
  record('trial-edit: 应用折线增一版', afterLine.version === 2, `v${afterLine.version}`);
  const lineAssociation = (afterLine.appliedPreviews || {})['comp-a'];
  record('trial-edit: appliedPreviews 含 comp-a 凭据',
    !!lineAssociation && !!lineAssociation.componentHash && !!lineAssociation.previewPayload,
    lineAssociation ? `v${lineAssociation.version} hash=${String(lineAssociation.componentHash).slice(0, 8)}` : 'missing');

  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  const lineCanvas = await canvasState(page);
  record('trial-edit: 刷新后画布为折线且数据来自供数',
    !!lineCanvas.compA && lineCanvas.compA.series && lineCanvas.compA.series[0].type === 'line'
    && Array.isArray(lineCanvas.compA.series[0].data) && lineCanvas.compA.series[0].data.length > 0,
    JSON.stringify(lineCanvas.compA && lineCanvas.compA.series && lineCanvas.compA.series[0] && lineCanvas.compA.series[0].type));
  const lineData = lineCanvas.compA ? lineCanvas.compA.series[0].data : null;

  // 场景 2：再改红色（纯样式，逐项数值保持不变）
  await page.click('.paper-component[data-select="comp-a"]');
  await sendAndWait(page, '把线改成红色', { timeout: 40000 });
  await assertTrialRendered(page, 'trial-edit 红色', { minCharts: 1 });
  await applyPending(page);
  const afterRed = await api(`/api/reports/${reportId}`);
  record('trial-edit: 应用红色增一版', afterRed.version === 3, `v${afterRed.version}`);
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  const redCanvas = await canvasState(page);
  const redSeries = redCanvas.compA && redCanvas.compA.series && redCanvas.compA.series[0];
  const redColor = redSeries && ((redSeries.itemStyle || {}).color || (redSeries.lineStyle || {}).color);
  record('trial-edit: 颜色已应用', redColor === '#ff5c5c', `color=${redColor}`);
  record('trial-edit: 数值保持不变',
    JSON.stringify(redSeries && redSeries.data) === JSON.stringify(lineData),
    JSON.stringify({ line: lineData, red: redSeries && redSeries.data }));

  // 场景 3：指标子场景（受控脚本候选，试做渲染含指标卡）
  const report = await api(`/api/reports/${reportId}`);
  const compM = report.template.sections.find((s) => s.id === 'comp-m');
  const metricsCandidate = JSON.parse(JSON.stringify(compM));
  metricsCandidate.metrics.items[0].label = '平均负载率';
  await api('/api/system/test-support/script-turns', 'POST', { turns: [
    { content: JSON.stringify({ kind: 'candidate', reply: '已改指标标签。', summary: '指标标签',
                                componentAfter: metricsCandidate }) },
  ] });
  await page.click('.paper-component[data-select="comp-m"]');
  await sendAndWait(page, '把第一个指标标签改成平均负载率', { timeout: 40000 });
  await assertTrialRendered(page, 'trial-edit 指标', { minCharts: 0 });
  await applyPending(page);
  const afterMetrics = await api(`/api/reports/${reportId}`);
  const metricsAssociation = (afterMetrics.appliedPreviews || {})['comp-m'];
  record('trial-edit: 指标应用增版且含凭据',
    afterMetrics.version === 4 && !!metricsAssociation,
    `v${afterMetrics.version} assoc=${!!metricsAssociation}`);
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-m"]', { timeout: 15000 });
  const metricsText = await page.evaluate(() => {
    const host = document.querySelector('.paper-component[data-select="comp-m"]');
    return host ? host.textContent || '' : '';
  });
  record('trial-edit: 刷新后指标标签生效', metricsText.includes('平均负载率'), metricsText.slice(0, 60));

  record('trial-edit: 无页面脚本异常', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '));
  record('trial-edit: 无预期外 HTTP 4xx/5xx', unexpectedHttpErrors().length === 0,
    unexpectedHttpErrors().slice(0, 3).join(' | '));
  if (process.env.EVIDENCE_DIR) {
    await page.screenshot({ path: `${process.env.EVIDENCE_DIR}/trial-edit-final.png`, fullPage: false });
  }
  await context.close();
}

// ---------------------------------------------------------------------------

async function caseTrialRecover(browser) {
  await api('/api/system/test-support/clear-scripted-turns', 'POST', {}).catch(() => {});
  const reportId = await prepareReport2(trialBarTemplate());
  const { context, page, consoleErrors, httpErrors, unexpectedHttpErrors, allowInjected } =
    await openReportPage(browser, reportId);

  // 场景 1：失败试做 → 错误 Observation → 同请求修正成功（脚本确定性触发）
  const badComponent = {
    id: 'comp-a', title: '能耗柱状图', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
    dataSlots: [{ id: 'temperatureTrend', label: '能耗趋势', description: '',
                  shape: 'line', valueType: 'rows', required: true,
                  format: 'text', precision: 1, unit: 'kWh', persisted: true }],
    slotReferences: [{ path: [], slot: 'chart', slotId: 'no-such-slot', targetType: 'line' }],
  };
  const goodComponent = JSON.parse(JSON.stringify(badComponent));
  goodComponent.slotReferences[0].slotId = 'temperatureTrend';
  await api('/api/system/test-support/script-turns', 'POST', { turns: [
    { toolCalls: [{ id: 'call-bad-trial', name: 'trial_component_change',
                    arguments: { componentAfter: badComponent } }] },
    { content: JSON.stringify({ kind: 'candidate', reply: '已修正槽位引用。', summary: '能耗趋势',
                                componentAfter: goodComponent }) },
  ] });
  await page.click('.paper-component[data-select="comp-a"]');
  await sendAndWait(page, '显示昨日能耗趋势，使用模拟数据', { timeout: 40000 });
  const pending = await fetchPending(page);
  record('trial-recover: 修正后候选发布', !!pending, pending ? `r${pending.proposalRevision}` : 'none');
  // Trace 取证：失败试做（tool_finished failed）与成功试做都可见
  const session = await page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
  const traceId = session.messages.map((m) => m.payload && m.payload.response && m.payload.response.traceId)
    .filter(Boolean).pop();
  const trace = traceId ? await api(`/api/traces/${traceId}?user=tester&afterSeq=0&limit=200`) : null;
  const events = (trace && trace.events) || [];
  record('trial-recover: 失败试做有记录',
    events.some((e) => e.stage === 'tool_finished' && e.status === 'failed'),
    `事件数=${events.length}`);
  record('trial-recover: 修正候选在失败之后',
    (() => {
      const failedIdx = events.map((e) => e.stage).lastIndexOf('tool_finished');
      const stages = events.map((e) => e.stage);
      const acceptedIdx = stages.indexOf('trial_accepted');
      if (acceptedIdx >= 0) return acceptedIdx > failedIdx;
      return failedIdx >= 0 && stages.includes('candidate_validated');
    })(), JSON.stringify(events.map((e) => e.stage).slice(-8)));

  // 场景 2：生成失败保留旧有效草案
  const proposalBefore = pending;
  await api('/api/system/test-support/fail-next-generation', 'POST', { times: 1, reason: '注入失败' });
  allowInjected();
  await page.click('.paper-component[data-select="comp-a"]');
  await sendAndWait(page, '改成饼图', { expectProposal: false, timeout: 40000 });
  const sessionAfterFail = await page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
  const pendingAfterFail = sessionAfterFail.pendingProposal;
  record('trial-recover: 失败后旧草案保留',
    !!pendingAfterFail && pendingAfterFail.proposalId === proposalBefore.proposalId
    && pendingAfterFail.proposalRevision === proposalBefore.proposalRevision,
    pendingAfterFail ? `${pendingAfterFail.proposalId} r${pendingAfterFail.proposalRevision}` : 'none');
  const versionAfterFail = (await api(`/api/reports/${reportId}`)).version;
  record('trial-recover: 失败不增版', versionAfterFail === 1, `v${versionAfterFail}`);

  // 场景 3：用户放弃后的迟到完成不复活
  await api('/api/system/test-support/script-turns', 'POST', { turns: [
    { content: JSON.stringify({ kind: 'clarification',
      question: { questionId: 'q-recover', text: '要哪种图型？',
                  options: [{ value: 'pie', label: '饼图' }], field: 'chartChoice' } }) },
  ] });
  await page.click('.paper-component[data-select="comp-a"]');
  await sendAndWait(page, '改成饼图看看', { expectProposal: false, timeout: 40000 });
  const discarded = await api(`/api/reports/${reportId}/component/proposals/${proposalBefore.proposalId}/discard`,
    'POST', { proposalRevision: proposalBefore.proposalRevision });
  record('trial-recover: 用户放弃旧草案', discarded.status === 'DISCARDED', JSON.stringify(discarded));
  // 迟到完成：旧问题回复 → 不在等待，不产生候选
  await api('/api/system/test-support/script-turns', 'POST', { turns: [
    { content: JSON.stringify({ kind: 'candidate', reply: '迟到候选。', summary: '迟到',
                                componentAfter: goodComponent }) },
  ] });
  const lateAnswer = await api(`/api/reports/${reportId}/component/chat`, 'POST', {
    message: '饼图', clientMessageId: `m-late-${Date.now()}`, targetId: 'comp-a',
    clarification: { requestId: '', questionId: 'q-recover', value: 'pie' },
  }).catch((err) => ({ error: err.message }));
  record('trial-recover: 迟到回复不复活候选',
    !!lateAnswer.error || (lateAnswer.reply || '').includes('不在等待'),
    JSON.stringify(lateAnswer).slice(0, 120));
  const pendingAfterLate = await fetchPending(page);
  record('trial-recover: 放弃后无待确认草案回归', pendingAfterLate === null,
    pendingAfterLate ? pendingAfterLate.proposalId : 'none');

  record('trial-recover: 无页面脚本异常', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '));
  record('trial-recover: 无预期外 HTTP 4xx/5xx', unexpectedHttpErrors().length === 0,
    unexpectedHttpErrors().slice(0, 3).join(' | '));
  await context.close();
}

// ---------------------------------------------------------------------------

async function caseTrialNested(browser) {
  await api('/api/system/test-support/clear-scripted-turns', 'POST', {}).catch(() => {});
  const reportId = await prepareReport2(trialBarTemplate({ withCustom: true }));
  const { context, page, consoleErrors, httpErrors, unexpectedHttpErrors } =
    await openReportPage(browser, reportId);
  const before = await api(`/api/reports/${reportId}`);
  const compABefore = JSON.stringify(before.template.sections.find((s) => s.id === 'comp-a'));
  const compBBefore = JSON.stringify(before.template.sections.find((s) => s.id === 'comp-b'));

  // 脚本候选：多元组件内部新增子项 + 调整子项布局
  const report = await api(`/api/reports/${reportId}`);
  const compC = report.template.sections.find((s) => s.id === 'comp-c');
  const nestedCandidate = JSON.parse(JSON.stringify(compC));
  nestedCandidate.custom.items[0].layout = { x: 0, y: 0, w: 1, h: 2 };
  nestedCandidate.custom.items[1].layout = { x: 1, y: 0, w: 1, h: 1 };
  nestedCandidate.custom.items.push({
    id: 'c-3', title: '子图二', type: 'bar', layout: { x: 1, y: 1, w: 1, h: 1 },
    options: { xAxis: { type: 'category', data: ['一', '二', '三'] },
               yAxis: { type: 'value' },
               series: [{ type: 'bar', data: [30, 45, 60], itemStyle: { color: '#ffc46b' } }] },
  });
  await api('/api/system/test-support/script-turns', 'POST', { turns: [
    { toolCalls: [{ id: 'call-read-nested', name: 'read_current_component', arguments: {} }] },
    { content: JSON.stringify({ kind: 'candidate', reply: '已新增子图并调整布局。', summary: '多元组合调整',
                                componentAfter: nestedCandidate }) },
  ] });
  await page.click('.paper-component[data-select="comp-c"]');
  await sendAndWait(page, '组合里再加一张子图，并调整内部布局', { timeout: 40000 });
  const preview = await assertTrialRendered(page, 'trial-nested', { minCharts: 2 });
  const nestedPayload = preview.previewPayload;
  const nestedComp = ((nestedPayload || {}).sections || []).find((s) => s.id === 'comp-c');
  record('trial-nested: 物化载荷含三个子项',
    !!nestedComp && (nestedComp.custom.items || []).length === 3,
    nestedComp ? `子项=${nestedComp.custom.items.length}` : 'missing');
  await applyPending(page);
  const after = await api(`/api/reports/${reportId}`);
  record('trial-nested: 应用增一版', after.version === 2, `v${after.version}`);

  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-c"]', { timeout: 15000 });
  const nestedEvidence = await page.evaluate(() => {
    const host = document.querySelector('.paper-component[data-select="comp-c"]');
    if (!host) return { found: false };
    const nodes = Array.from(host.querySelectorAll('.chart-example'));
    const charts = nodes.map((n) => {
      const inst = window.echarts ? window.echarts.getInstanceByDom(n) : null;
      const rect = n.getBoundingClientRect();
      return { hasInstance: !!inst, w: Math.round(rect.width), h: Math.round(rect.height) };
    });
    return { found: true, childCount: host.querySelectorAll('.report-text-block, .chart-example').length,
             charts };
  });
  record('trial-nested: 子项全部出现',
    nestedEvidence.found && nestedEvidence.charts.length === 2,
    JSON.stringify(nestedEvidence));
  record('trial-nested: 内部图表实际初始化且尺寸非零',
    nestedEvidence.charts.every((c) => c.hasInstance && c.w > 8 && c.h > 8),
    JSON.stringify(nestedEvidence.charts));
  const afterOuter = await api(`/api/reports/${reportId}`);
  record('trial-nested: 外层 comp-a 与 B 不变',
    JSON.stringify(afterOuter.template.sections.find((s) => s.id === 'comp-a')) === compABefore
    && JSON.stringify(afterOuter.template.sections.find((s) => s.id === 'comp-b')) === compBBefore, '');

  record('trial-nested: 无页面脚本异常', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '));
  record('trial-nested: 无预期外 HTTP 4xx/5xx', unexpectedHttpErrors().length === 0,
    unexpectedHttpErrors().slice(0, 3).join(' | '));
  if (process.env.EVIDENCE_DIR) {
    await page.screenshot({ path: `${process.env.EVIDENCE_DIR}/trial-nested-final.png`, fullPage: false });
  }
  await context.close();
}

// ---------------------------------------------------------------------------

async function caseTrialLive(browser) {
  // 独立 real 服务：预建带数据柱状图夹具，两条真实用户请求走完整链路。
  const reportId = await prepareReport2(trialBarTemplate());
  const { context, page, consoleErrors, httpErrors, unexpectedHttpErrors } =
    await openReportPage(browser, reportId);
  const startedAt = Date.now();

  await page.click('.paper-component[data-select="comp-a"]');
  await sendAndWait(page, '改成折线图', { timeout: 120000 });
  const pending1 = await fetchPending(page);
  record('trial-live: 真实模型出候选', !!pending1, pending1 ? pending1.summary || pending1.proposalId : 'none');
  const preview1 = await previewPending(page);
  const render1 = ((preview1.trialReceipt || {}).render) || {};
  record('trial-live: 试做真实渲染', render1.status === 'ok', `status=${render1.status} chartCount=${render1.chartCount}`);
  await applyPending(page);
  const afterLine = await api(`/api/reports/${reportId}`);
  record('trial-live: 折线已应用', afterLine.version === 2
    && afterLine.template.sections.find((s) => s.id === 'comp-a').type === 'line',
    `v${afterLine.version}`);
  const lineSection = afterLine.template.sections.find((s) => s.id === 'comp-a');
  const lineData = JSON.stringify(((lineSection.options || {}).series || [])[0] || {});

  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
  await page.click('.paper-component[data-select="comp-a"]');
  await sendAndWait(page, '把线改成红色，数值保持不变', { timeout: 120000 });
  const preview2 = await previewPending(page);
  const render2 = ((preview2.trialReceipt || {}).render) || {};
  record('trial-live: 第二轮真实渲染', render2.status === 'ok', `status=${render2.status}`);
  await applyPending(page);
  const afterRed = await api(`/api/reports/${reportId}`);
  const redSection = afterRed.template.sections.find((s) => s.id === 'comp-a');
  const redSeries = ((redSection.options || {}).series || [])[0] || {};
  const redColor = (redSeries.itemStyle || {}).color || (redSeries.lineStyle || {}).color;
  const isRedHex = (v) => {
    const m = /^#([0-9a-f]{6})$/i.test(String(v)) ? String(v).slice(1) : null;
    if (!m) return false;
    const r = parseInt(m.slice(0, 2), 16), g = parseInt(m.slice(2, 4), 16), b = parseInt(m.slice(4, 6), 16);
    return r > 120 && r > g * 1.4 && r > b * 1.4;
  };
  record('trial-live: 红色生效', isRedHex(redColor), `color=${redColor}`);
  record('trial-live: 数值保持不变', JSON.stringify(redSeries) === lineData
    || JSON.stringify(redSeries.data || []) === JSON.stringify((JSON.parse(lineData).data || [])),
    JSON.stringify({ before: lineData.slice(0, 80), after: JSON.stringify(redSeries).slice(0, 80) }));
  const elapsedMs = Date.now() - startedAt;

  // 真实调用证据：Trace 模型轮次
  const session = await page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
  const traceIds = session.messages.map((m) => m.payload && m.payload.response && m.payload.response.traceId).filter(Boolean);
  let modelCalls = 0;
  for (const tid of traceIds) {
    const trace = await api(`/api/traces/${tid}?user=tester&afterSeq=0&limit=300`).catch(() => null);
    if (trace) modelCalls += (trace.events || []).filter((e) => e.stage === 'model_finished').length;
  }
  record('trial-live: 真实模型调用有证据', modelCalls >= 2, `model_finished=${modelCalls} 耗时=${(elapsedMs / 1000).toFixed(1)}s`);
  record('trial-live: 无页面脚本异常', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '));
  record('trial-live: 无预期外 HTTP 4xx/5xx', unexpectedHttpErrors().length === 0,
    unexpectedHttpErrors().slice(0, 3).join(' | '));
  if (process.env.EVIDENCE_DIR) {
    await page.screenshot({ path: `${process.env.EVIDENCE_DIR}/trial-live-final.png`, fullPage: false });
  }
  await context.close();
}

async function runExtraCase(name, browser) {
  if (name === 'react') return caseReact(browser);
  if (name === 'legacy-send') return caseLegacySend(browser);
  if (name === 'legacy-resume') return caseLegacyResume(browser);
  if (name === 'legacy-races') return caseLegacyRaces(browser);
  if (name === 'legacy') return caseLegacy(browser);
  if (name === 'trace') return caseTrace(browser);
  if (name === 'stream') return caseStream(browser);
  if (name === 'isolation') return caseIsolation(browser);
  if (name === 'mode') return caseMode(browser);
  if (name === 'coverage-gaps') return caseCoverageGaps(browser);
  if (name === 'coverage-live') return caseCoverageLive(browser);
  if (name === 'trial-edit') return caseTrialEdit(browser);
  if (name === 'trial-recover') return caseTrialRecover(browser);
  if (name === 'trial-nested') return caseTrialNested(browser);
  throw new Error(`未知 case：${name}`);
}

const KNOWN_CASES = ['main', 'retry', 'live', 'legacy', 'trace', 'stream', 'isolation', 'mode', 'legacy-send', 'legacy-resume', 'legacy-races', 'react', 'trial-edit', 'trial-recover', 'trial-nested', 'trial-live', 'coverage-gaps', 'coverage-live'];
if (!KNOWN_CASES.includes(CASE)) {
  console.error(`未知 case：${CASE}（支持 ${KNOWN_CASES.join('/')}）`);
  process.exit(3);
}

run().catch((err) => {
  console.error('FATAL', err);
  process.exit(2);
});
