// 验收测试共享驱动库（新套件专用；不修改 frontend/验证 下既有驱动）。
// 约定：每个case脚本以单行JSON结尾输出 {ok,total,failed,caseId,...}，退出码 0/1/2。
'use strict';
const fs = require('fs');
const path = require('path');

function argOf(name, def) {
  const i = process.argv.indexOf(name);
  return i >= 0 ? process.argv[i + 1] : def;
}

function BASE() { return (argOf('--base-url') || 'http://127.0.0.1:8180').replace(/\/?$/, ''); }

async function api(method, pathname, body) {
  const res = await fetch(BASE() + pathname, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await res.json(); } catch (e) { /* 保留原始 */ }
  if (!res.ok) {
    const err = new Error(`API ${method} ${pathname} -> ${res.status}`);
    err.status = res.status;
    err.code = (data && data.code) || '';
    err.data = data;
    throw err;
  }
  return data;
}

class WaitTimeoutError extends Error {
  constructor(what, timeout, lastState) {
    super(`等待超时(${timeout}ms)：${what}${lastState === undefined ? '' : ' :: 最后状态=' + JSON.stringify(lastState)}`);
    this.what = what; this.timeout = timeout; this.lastState = lastState;
  }
}

// required=true 时超时抛 WaitTimeoutError（T08：必需等待失败必须结构化退出，不吞异常返null）；
// required=false（可选等待）才返回 null。
async function waitFor(fn, timeout = 20000, interval = 250, { what = '条件', required = false } = {}) {
  const t0 = Date.now();
  let lastState;
  for (;;) {
    let v;
    try { v = await fn(); } catch (e) { v = undefined; lastState = { error: String(e && e.message) }; }
    if (v && v !== null) return v;
    if (typeof v === 'object' && v !== null && !Array.isArray(v)) lastState = v;
    if (Date.now() - t0 > timeout) {
      if (required) throw new WaitTimeoutError(what, timeout, lastState);
      return null;
    }
    await new Promise(r => setTimeout(r, interval));
  }
}

// 严格值等价（T10）：null≠0；字符串'1'≠数值1；{value:x}取value字段后同规则。
function strictValueEqual(x, y) {
  if (x === null || x === undefined) return y === null || y === undefined;
  if (y === null || y === undefined) return false;
  if (typeof x === 'number' && typeof y === 'number') return Math.abs(x - y) <= 1e-9;
  if (typeof x !== typeof y) return false;
  if (typeof x === 'object') {
    const xv = (x && x.value !== undefined) ? x.value : x;
    const yv = (y && y.value !== undefined) ? y.value : y;
    return strictValueEqual(xv, yv);
  }
  return x === y;
}
function strictSeqEqual(a, b) {
  if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) if (!strictValueEqual(a[i], b[i])) return false;
  return true;
}
// 生效颜色解析（T05）：series上 itemStyle.color 优先，其次 lineStyle.color，其次全局色。
function effectiveSeriesColor(series, globalColor) {
  if (!series || typeof series !== 'object') return globalColor || null;
  return (series.itemStyle && series.itemStyle.color) || (series.lineStyle && series.lineStyle.color)
    || globalColor || null;
}
const RED_SET = new Set(['#ff0000', '#ff5c5c', 'red', '#f00', '#e74c3c']);
function isExplicitRed(color, legalSet) {
  if (!color) return false;
  const c = String(color).toLowerCase();
  if (legalSet && legalSet.size) return legalSet.has(c);
  return RED_SET.has(c);
}

const consoleErrors = [];
const httpErrors = [];
function wirePage(page) {
  page.on('pageerror', e => consoleErrors.push(String(e)));
  page.on('console', m => {
    if (m.type() === 'error' && !m.text().includes('favicon')) consoleErrors.push(m.text());
  });
  page.on('response', r => { if (r.status() >= 400) httpErrors.push(`${r.status()} ${r.url()}`); });
}

async function openReportPage(browser, reportId, opts = {}) {
  const context = await browser.newContext({ viewport: opts.viewport || { width: 1600, height: 1000 } });
  const page = await context.newPage();
  wirePage(page);
  await page.goto(`${BASE()}/?report=${encodeURIComponent(reportId)}`, { waitUntil: 'networkidle', timeout: 30000 });
  await page.waitForSelector(opts.waitSelector || '.paper-component[data-select="comp-a"]', { timeout: 20000 });
  return { context, page };
}

async function selectCard(page, targetId) {
  await page.click(`.paper-component[data-select="${targetId}"]`);
  // 选中态的权威表现是DOM：卡片.selected类+列表项aria-pressed（a.selectedId仅随save同步）
  await waitFor(async () => page.evaluate(id => {
    const card = document.querySelector(`.paper-component[data-select="${id}"]`);
    return card && card.classList.contains('selected') ? true : false;
  }, targetId), 8000);
}

// 发送并绑定本次消息身份（T08）：idle只是第一步，权威终态按本次clientMessageId核对。
async function sendViaUI(page, message, timeout = 60000) {
  const beforeMsgCount = await page.evaluate(() => (state.messages || []).length);
  // 兜底捕获：请求体里的clientMessageId（activeStream窗口可能错过快速完成/失败请求）
  let cmidFromRequest = null;
  const requestListener = (r) => {
    if (r.url().includes('/component/chat/stream')) {
      try { cmidFromRequest = JSON.parse(r.postData()).clientMessageId; } catch (e) { /* ignore */ }
    }
  };
  page.on('request', requestListener);
  await page.fill('#chat-input', message);
  await page.waitForTimeout(150);
  await page.press('#chat-input', 'Enter');
  const sent = await waitFor(async () => page.evaluate(() => {
    const s = ensureReportAssistant().component;
    return (s && s.activeStream && s.activeStream.clientMessageId) ? { clientMessageId: s.activeStream.clientMessageId } : null;
  }), 8000);
  const cmid = (sent && sent.clientMessageId) || cmidFromRequest;
  await waitFor(async () => page.evaluate(() => {
    const s = ensureReportAssistant().component;
    return s && s.status === 'idle' && !s.activeStream ? true : false;
  }), timeout, 250, { what: `发送后回到idle（cmid=${cmid}）`, required: true });
  const session = await page.evaluate((n0) => {
    const s = ensureReportAssistant().component;
    return { status: s.status,
      pending: s.pending ? { id: s.pending.id, revision: s.pending.revision, targetId: s.pending.targetId } : null,
      pendingQuestion: s.pendingQuestion ? { questionId: s.pendingQuestion.questionId, field: s.pendingQuestion.field } : null,
      lastFailed: s.lastFailed ? { error: s.lastFailed.error, code: s.lastFailed.code } : null,
      newMessages: (state.messages || []).length - n0,
      lastAgentMsg: (state.messages || []).filter(m => m.role === 'agent').map(m => m.text).slice(-1)[0] || null };
  }, beforeMsgCount);
  let authority = null;
  if (cmid) {
    const rid = await activeId(page);
    try {
      authority = await api('GET', `/api/reports/${rid}/component/requests/by-message/${cmid}`);
    } catch (e) { authority = { error: String(e.message) }; }
  }
  page.removeListener('request', requestListener);
  return { cmid, pending: await fetchPending(page), session, authority };
}

async function fetchPending(page) {
  return page.evaluate(async () => {
    const res = await fetch('/api/reports/' + state.activeReportId + '/component/session?user=tester');
    const data = await res.json();
    return data.pendingProposal || null;
  });
}

// R22：应用确切草案并核对**服务器实际Apply回执**（非提交前草案自证）。
// - 点击前注册 /proposals/{id}/apply 响应监听，关联本次请求的HTTP状态与JSON回执；
// - 权威GET读回版本；负例（409/旧修订/响应缺失）原样返回事实，不判成功。
// 返回：{applied(提交前草案), httpOk, httpStatus, responseReceipt, reportVersionAfter}
async function applyPending(page, timeout = 20000) {
  const before = await fetchPending(page);
  if (!before) throw new WaitTimeoutError('应用前应存在待确认草案', 5000, null);
  const rid = await activeId(page);
  let applyResponse = null;
  const onResponse = async (resp) => {
    try {
      if (resp.url().includes(`/component/proposals/${before.proposalId}/apply`)) {
        const body = await resp.json().catch(() => null);
        applyResponse = { status: resp.status(), body };
      }
    } catch (e) { /* 响应读取失败原样保留 */ }
  };
  page.on('response', onResponse);
  await page.click('[data-assistant-action="review"]');
  await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
  await page.click('[data-assistant-action="apply-display"]');
  await page.waitForSelector('#overlay', { state: 'hidden', timeout });
  await waitFor(async () => (applyResponse !== null ? true : null), timeout, 100,
    { what: `apply响应（${before.proposalId} r${before.proposalRevision}）`, required: true });
  page.removeListener('response', onResponse);
  const afterReport = await api('GET', `/api/reports/${rid}`);
  return {
    applied: before,
    httpOk: !!applyResponse && applyResponse.status >= 200 && applyResponse.status < 300,
    httpStatus: applyResponse ? applyResponse.status : null,
    responseReceipt: applyResponse ? (applyResponse.body || {}) : null,
    reportVersionAfter: afterReport.version,
  };
}

async function previewPending(page) {
  const pending = await fetchPending(page);
  if (!pending) return null;
  return api('POST',
    `/api/reports/${await activeId(page)}/component/proposals/${pending.proposalId}/preview`,
    { proposalRevision: pending.proposalRevision });
}

async function activeId(page) {
  return page.evaluate(() => state.activeReportId);
}

// 完整读取ECharts实例option（不用trial-render 64点截断摘要作全量证据）。
async function readChartFull(page, hostSelector) {
  return page.evaluate(sel => {
    const node = document.querySelector(sel);
    if (!node) return { found: false };
    const inst = window.echarts.getInstanceByDom(node);
    if (!inst) return { found: true, hasInstance: false };
    const opt = inst.getOption();
    const series = (opt.series || []).map(s => ({
      name: s.name, type: s.type,
      data: Array.isArray(s.data) ? s.data.map(d => (d && d.value !== undefined) ? d.value : d) : s.data,
      stack: s.stack,
      lineStyle: s.lineStyle || null,
      itemStyle: s.itemStyle || null,
      symbol: s.symbol, symbolSize: s.symbolSize,
      areaStyle: s.areaStyle ? { opacity: s.areaStyle.opacity === undefined ? null : s.areaStyle.opacity } : null,
      smooth: s.smooth,
    }));
    const x = Array.isArray(opt.xAxis) ? opt.xAxis[0] : opt.xAxis;
    const y = Array.isArray(opt.yAxis) ? opt.yAxis[0] : opt.yAxis;
    return {
      found: true, hasInstance: true, series,
      xAxis: x ? { name: x.name, data: (x.data || []).map(String), axisLabel: x.axisLabel || null,
                   axisLine: x.axisLine || null, axisTick: x.axisTick || null,
                   splitLine: x.splitLine || null, rotate: x.axisLabel && x.axisLabel.rotate } : null,
      yAxis: y ? { name: y.name } : null,
      legend: opt.legend ? (Array.isArray(opt.legend) ? opt.legend[0] : opt.legend) : null,
      title: opt.title ? (Array.isArray(opt.title) ? opt.title[0].text : opt.title.text) : null,
      grid: opt.grid ? (Array.isArray(opt.grid) ? opt.grid[0] : opt.grid) : null,
      dataZoom: undefined,
    };
  }, hostSelector);
}

function canvasSelector(targetId) {
  return `.paper-component[data-select="${targetId}"] .chart-example, .paper-component[data-component-id="${targetId}"] .chart-example`;
}

async function canvasState(page, targetId) {
  return page.evaluate(id => {
    const host = document.querySelector(`.paper-component[data-select="${id}"], .paper-component[data-component-id="${id}"]`);
    if (!host) return { found: false };
    const chart = host.querySelector('.chart-example');
    return {
      found: true,
      chartType: chart ? chart.dataset.chartType : null,
      options: chart && chart.dataset.chartOptions ? JSON.parse(chart.dataset.chartOptions) : null,
      dataIdentity: window.reportAgentSupply && window.reportAgentSupply.dataIdentity
        ? Array.from(window.reportAgentSupply.entries ? window.reportAgentSupply.entries() : []).length : null,
    };
  }, targetId);
}

// 截图登记（05§3/T09）：元数据含 runId/caseId/attemptId/step/phase/用途/UTC与本地时间/
// viewport/pageURL/reportId/targetId/requestId/proposalId/revision/designVersion，索引落盘。
function makeShooter(page, evidenceDir, meta) {
  fs.mkdirSync(path.join(evidenceDir, 'screenshots'), { recursive: true });
  const registryPath = path.join(evidenceDir, 'screenshots', '截图索引.json');
  let registry = [];
  try { registry = JSON.parse(fs.readFileSync(registryPath, 'utf-8')); } catch (e) { registry = []; }
  return async function shot(step, phase, purpose) {
    const file = `screenshots/${meta.caseId}-${phase}-${step}.png`;
    const full = path.join(evidenceDir, file);
    await page.screenshot({ path: full, fullPage: false });
    const identity = await page.evaluate(() => ({
      reportId: (typeof state !== 'undefined' && state.activeReportId) || null,
      url: location.href,
      viewport: { w: innerWidth, h: innerHeight },
    }));
    const now = new Date();
    const entry = {
      file, step, phase, purpose,
      caseId: meta.caseId, attemptId: meta.attemptId || 'attempt-01',
      batch: meta.batch || null, runId: meta.runId || null, mode: meta.mode || 'fake',
      utc: now.toISOString(), local: now.toLocaleString('zh-CN', { hour12: false }),
      viewport: identity.viewport, pageURL: identity.url,
      reportId: identity.reportId || meta.reportId || null,
      targetId: meta.targetId || null,
      requestId: meta.requestId || null, proposalId: meta.proposalId || null,
      proposalRevision: meta.proposalRevision || null, designVersion: meta.designVersion || null,
      bytes: fs.statSync(full).size,
    };
    registry.push(entry);
    fs.writeFileSync(registryPath, JSON.stringify(registry, null, 2));
    return file;
  };
}

async function reloadAndSettle(page, waitSelector) {
  await page.reload({ waitUntil: 'networkidle', timeout: 30000 });
  await page.waitForSelector(waitSelector || '.paper-component[data-select="comp-a"]', { timeout: 20000 });
  await page.waitForTimeout(600); // 图表动画/布局稳定
}

async function createReport(template, name) {
  return api('POST', '/api/reports', { name: name || '验收夹具报表', template, owner: 'tester' });
}

async function seedTurns(turns) {
  await api('POST', '/api/system/test-support/clear-scripted-turns', {});
  return api('POST', '/api/system/test-support/script-turns', { turns });
}

function finalize(results, opts) {
  if (!Array.isArray(results) || results.length === 0) {
    console.error('FATAL finalize: 空/缺失检查清单——不得记通过（T01）');
    results = [{ checkId: '检查清单', status: 'EVIDENCE_MISSING', expected: '非空检查清单', actual: '0项' }];
  }
  const ok = results.length > 0 && results.every(r => r.status === 'PASS');
  const failed = results.filter(r => r.status === 'FAIL').length;
  const notReached = results.filter(r => r.status === 'NOT_REACHED').length;
  const payload = { ok, total: results.length, failed, notReached, caseId: opts.caseId, results };
  const out = path.join(opts.evidenceDir, `${opts.caseId}-results.json`);
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, JSON.stringify(payload, null, 2));
  fs.writeFileSync(path.join(opts.evidenceDir, '检查结果.json'), JSON.stringify(results, null, 2));
  console.log(JSON.stringify(payload));
  process.exit(ok ? 0 : 1);
}

function rec(results, name, ok, detail, requirement, expected) {
  results.push({
    checkId: name,
    requirement: requirement || '',
    status: ok === null ? 'NOT_REACHED' : (ok ? 'PASS' : 'FAIL'),
    expected: expected || '',
    actual: String(detail === undefined ? '' : detail),
  });
  console.error(`${ok === null ? 'SKIP' : (ok ? 'PASS' : 'FAIL')} ${name}${detail === undefined ? '' : ' :: ' + detail}`);
}

async function withBrowser(playwright, fn) {
  const browser = await playwright.chromium.launch({ channel: 'chrome', headless: true });
  try { return await fn(browser); } finally { await browser.close(); }
}

module.exports = {
  BASE, api, waitFor, WaitTimeoutError, openReportPage, selectCard, sendViaUI, fetchPending,
  applyPending, previewPending, activeId, readChartFull, canvasSelector,
  canvasState, makeShooter, reloadAndSettle, createReport, seedTurns,
  finalize, rec, withBrowser, argOf, consoleErrors, httpErrors,
  strictValueEqual, strictSeqEqual, effectiveSeriesColor, isExplicitRed, RED_SET,
};
