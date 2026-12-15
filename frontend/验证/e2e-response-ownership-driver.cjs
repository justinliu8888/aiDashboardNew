'use strict';
// 复审第九轮（D）：延迟的预览/Apply 回包期间切换报表——回包不得改动新页面。
// 预览：审查请求被拦截延迟 2.5s，期间真实点击切换到报表 B；回包到达后不得
// 打开旧组件弹窗、不得改动 B。应用：同法延迟 /apply，应用确认后立即切 B，
// 回包后 B 页面零改动（服务端 A 的应用本身完成，可回 A 读回 v2）。
// 用法：node e2e-response-ownership-driver.cjs <baseUrl> <evidenceDir>
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const BASE = (process.argv[2] || 'http://127.0.0.1:18191/').replace(/\/?$/, '/');
const EVIDENCE_DIR = process.argv[3] || '/tmp';
const checks = [];
function record(name, ok, detail = '') {
  checks.push({ name, ok, detail });
  console.error(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  — ' + detail : ''}`);
}
async function waitFor(exprFn, timeout = 25000, interval = 250) {
  const deadline = Date.now() + timeout;
  let lastErr = null;
  while (Date.now() < deadline) {
    try { const v = await exprFn(); if (v) return v; } catch (e) { lastErr = e; }
    await new Promise((r) => setTimeout(r, interval));
  }
  throw new Error('waitFor 超时' + (lastErr ? '：' + lastErr.message : ''));
}
async function api(p, m = 'GET', b) {
  const res = await fetch(BASE + p.replace(/^\//, ''), {
    method: m, headers: { 'Content-Type': 'application/json' },
    body: b === undefined ? undefined : JSON.stringify(b) });
  const text = await res.text();
  let parsed = null;
  try { parsed = text ? JSON.parse(text) : null; } catch (e) { /* ignore */ }
  if (!res.ok) throw new Error(`${m} ${p} → ${res.status} ${text.slice(0, 200)}`);
  return parsed;
}

function template(title) {
  return {
    title, accent: '#4272ff', grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [{
      id: 'comp-a', title: '趋势A', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
      options: { xAxis: { type: 'category', data: ['一'] }, yAxis: { type: 'value' },
                 series: [{ type: 'line', data: [1, 2, 3],
                            lineStyle: { color: '#4272ff', width: 2 } }] },
      dataSlots: [{ id: 'temperatureTrend', label: '温度趋势', description: '', shape: 'line',
        valueType: 'rows', required: true, format: 'text', precision: 1, unit: '℃', persisted: true }],
      slotReferences: [{ path: [], slot: 'chart', slotId: 'temperatureTrend', targetType: 'line' }],
    }],
  };
}

async function openReport(page, reportId) {
  await page.goto(`${BASE}?report=${reportId}`, { waitUntil: 'networkidle' });
  await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
}

async function switchTo(page, reportId) {
  // 真实点击路径：报表设计列表 → 目标行的「设计」按钮
  await page.evaluate(() => navigate('policy'));
  await page.waitForSelector(`[data-action="demo"][data-id="${reportId}"]`, { timeout: 15000 });
  await page.click(`[data-action="demo"][data-id="${reportId}"]`);
  await waitFor(async () => page.evaluate(
    (rid) => state.activeReportId === rid, reportId), 15000);
}

async function run() {
  const reportA = (await api('/api/reports', 'POST',
    { name: '回包归属A', template: template('报表A') })).reportId;
  const reportB = (await api('/api/reports', 'POST',
    { name: '回包归属B', template: template('报表B') })).reportId;
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const page = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
  const pageErrors = [];
  page.on('pageerror', (e) => pageErrors.push(String(e).slice(0, 160)));
  try {
    await openReport(page, reportA);
    // 出候选
    const report = await api(`/api/reports/${reportA}`);
    const cand = JSON.parse(JSON.stringify(report.template.sections[0]));
    cand.options.series[0].lineStyle = { color: '#00cc66', width: 2 };
    await api('/api/system/test-support/script-turns', 'POST', { turns: [
      { content: JSON.stringify({ kind: 'candidate', reply: '改色', summary: '改色',
                                  componentAfter: cand }) }] });
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '把折线改成绿色');
    await page.press('#chat-input', 'Enter');
    await waitFor(() => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 40000);

    // ---- 场景1：延迟预览回包期间切报表 ----
    await page.route('**/component/proposals/*/preview*', async (route) => {
      await new Promise((r) => setTimeout(r, 2500));
      return route.continue();
    });
    await page.click('[data-assistant-action="review"]');
    await switchTo(page, reportB);
    const bVersionBefore = (await api(`/api/reports/${reportB}`)).version;
    await new Promise((r) => setTimeout(r, 4000)); // 等延迟回包到达
    const previewModalOpen = await page.evaluate(() =>
      !!document.querySelector('#overlay:not([hidden]) #assistant-display-preview'));
    record('D2: 延迟预览回包期间切报表 → 弹窗不在新页面打开', previewModalOpen === false, '');
    const bState = await page.evaluate((rid) => ({
      active: state.activeReportId, title: state.template?.title }), reportB);
    record('D2: 新页面仍为报表 B 且模板未被改动',
      bState.active === reportB && bState.title === '报表B', JSON.stringify(bState));
    await page.unroute('**/component/proposals/*/preview*');

    // ---- 场景2（复审第十轮）：Apply 正常成功，只延迟**其后的报表 GET**，再切 B ----
    await switchTo(page, reportA);
    await page.click('.paper-component[data-select="comp-a"]');
    await page.waitForSelector('.assistant-proposal', { timeout: 20000 });
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    // 只拦 A 的整份报表 GET（apply 成功后 fetchReportState 的回包），B 的加载不受影响
    await page.route(`**/api/reports/${reportA}?*`, async (route) => {
      await new Promise((r) => setTimeout(r, 2500));
      return route.continue();
    });
    await page.click('[data-assistant-action="apply-display"]');
    await switchTo(page, reportB); // GET(A) 在途期间切到 B
    await new Promise((r) => setTimeout(r, 4000)); // 等延迟的 GET(A) 回包到达
    const bVersionAfter = (await api(`/api/reports/${reportB}`)).version;
    const bStateAfter = await page.evaluate((rid) => ({
      active: state.activeReportId, title: state.template?.title,
      firstComp: state.template?.sections?.[0]?.title }), reportB);
    const bChatText = await page.evaluate(() =>
      document.querySelector('.chat-messages')?.innerText || '');
    record('D2: Apply 正常成功后，延迟的报表 GET 回包不改 B（页面/模板/版本）',
      bVersionAfter === bVersionBefore && bStateAfter.title === '报表B'
      && bStateAfter.firstComp === '趋势A' && bStateAfter.active === reportB,
      `B v${bVersionBefore}→${bVersionAfter} title=${bStateAfter.title} active=${bStateAfter.active}`);
    record('D2: B 的会话与提示未被 A 回包改动（无应用提示、无 A 标题）',
      !bChatText.includes('展示草案已应用') && !bChatText.includes('报表A')
      && !(await page.evaluate(() => document.body.innerText.includes('展示草案已应用'))),
      `会话含A内容=${bChatText.includes('报表A')} 应用提示=${bChatText.includes('展示草案已应用')}`);
    await page.unroute(`**/api/reports/${reportA}?*`);
    // 服务端：A 的应用本身照常完成（可从 A 读回 v2）
    const aVersion = (await api(`/api/reports/${reportA}`)).version;
    record('D2: A 的应用在服务端照常完成（v2）', aVersion === 2, `A v${aVersion}`);
    // 回到 A 可正常读回应用后的状态（GET 守卫只丢弃越权写入，不破坏原报表）
    await switchTo(page, reportA);
    const aBackState = await page.evaluate((rid) => ({
      active: state.activeReportId, title: state.template?.title }), reportA);
    record('D2: 回到 A 读回应用后状态正常',
      aBackState.active === reportA && aBackState.title === '报表A', JSON.stringify(aBackState));
    record('D2: 无页面 JS 异常', pageErrors.length === 0, pageErrors.slice(0, 3).join(' | '));
    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'd2-ownership-final.png') });
    fs.writeFileSync(path.join(EVIDENCE_DIR, 'd2-ownership-results.json'),
      JSON.stringify({ ok: checks.every((c) => c.ok), reportA, reportB, checks }, null, 2));
  } finally {
    await browser.close();
  }
  const ok = checks.every((c) => c.ok);
  console.log(JSON.stringify({ ok, reportA, reportB, total: checks.length,
    failed: checks.filter((c) => !c.ok).length }));
  return ok;
}

run().then((ok) => process.exit(ok ? 0 : 1)).catch((err) => {
  console.error('FATAL', err.message);
  console.log(JSON.stringify({ ok: false, fatal: err.message, checks }));
  process.exit(1);
});
