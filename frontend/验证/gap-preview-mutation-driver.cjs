'use strict';
// 定向复验 3（preview_does_not_mutate_canvas_supply）浏览器驱动：
// 页面入口生成不同数据的草案 → 打开预览 → 关闭（不应用）→ 断言画布数据身份与
// 逐项值不变 → 应用 → 刷新 → 画布与已验证预览逐项一致。
// 用法：node gap-preview-mutation-driver.cjs <baseUrl> <evidenceDir>
// 输出：单行 JSON {"ok":true/false,"checks":[{name,ok,detail}...]}，退出码 0/1。
const { chromium } = require('playwright');

const BASE = (process.argv[2] || 'http://127.0.0.1:18184/').replace(/\/?$/, '/');
const EVIDENCE_DIR = process.argv[3] || '/tmp';
const fs = require('fs');

const checks = [];
function record(name, ok, detail = '') {
  checks.push({ name, ok, detail });
  console.error(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  — ' + detail : ''}`);
}
async function waitFor(exprFn, timeout = 20000, interval = 250) {
  const deadline = Date.now() + timeout;
  let lastErr = null;
  while (Date.now() < deadline) {
    try { const v = await exprFn(); if (v) return v; } catch (e) { lastErr = e; }
    await new Promise((r) => setTimeout(r, interval));
  }
  throw new Error('waitFor 超时' + (lastErr ? '：' + lastErr.message : ''));
}
async function api(pathname, method = 'GET', body) {
  const res = await fetch(BASE + pathname.replace(/^\//, ''), {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let parsed = null;
  try { parsed = text ? JSON.parse(text) : null; } catch (e) { /* ignore */ }
  if (!res.ok) throw new Error(`${method} ${pathname} → ${res.status} ${text.slice(0, 200)}`);
  return parsed;
}

function gapTemplate() {
  return {
    title: '预览不污染验收', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [
      { id: 'comp-a', title: '趋势A', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
        dataSlots: [{ id: 'temperatureTrend', label: '温度趋势', description: '',
                      shape: 'line', valueType: 'rows', required: true,
                      format: 'text', precision: 1, unit: '℃', persisted: true }],
        slotReferences: [{ path: [], slot: 'chart', slotId: 'temperatureTrend', targetType: 'line' }] },
      { id: 'comp-b', title: '七天图', type: 'line', layout: { x: 2, y: 0, w: 2, h: 1 },
        dataSlots: [{ id: 'weekTrend', label: '周趋势', description: '',
                      shape: 'line', valueType: 'rows', required: true,
                      format: 'text', precision: 1, unit: '℃', persisted: true }],
        slotReferences: [{ path: [], slot: 'chart', slotId: 'weekTrend', targetType: 'line' }] },
    ],
  };
}

function lineCompClone(comp, title) {
  const c = JSON.parse(JSON.stringify(comp));
  c.title = title;
  return c;
}

async function canvasData(page, targetId = 'comp-a', slotId = 'temperatureTrend') {
  return page.evaluate(({ id, slot }) => {
    const host = document.querySelector(`.paper-component[data-select="${id}"], .paper-component[data-component-id="${id}"]`);
    if (!host) return null;
    const node = host.querySelector('.chart-example[data-chart-options]');
    const supply = window.reportAgentSupply instanceof Map ? window.reportAgentSupply.get(id) : null;
    const rows = supply && supply.slots && supply.slots[slot] ? (supply.slots[slot].rows || []) : [];
    const dataset = node ? JSON.parse(node.dataset.chartOptions || 'null') : null;
    const datasetValues = dataset && dataset.series && dataset.series[0]
      ? (dataset.series[0].data || []).map((d) => (d.value !== undefined ? d.value : d)) : [];
    return {
      dataset: node ? node.dataset.chartOptions || null : null,
      seriesValues: datasetValues,
      dataIdentity: supply && supply.dataIdentity ? supply.dataIdentity : null,
      firstRow: rows[0] ? JSON.stringify(rows[0]) : null,
      rowCount: rows.length,
    };
  }, { id: targetId, slot: slotId });
}

async function run() {
  const created = await api('/api/reports', 'POST', { name: '预览不污染验收', template: gapTemplate() });
  const reportId = created.reportId;
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  try {
    await page.goto(`${BASE}?report=${reportId}`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });

    const pending = () => page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()))
      .then((s) => s.pendingProposal);

    // ---- 基线草案：comp-a 昨日窗口（建立画布供数）----
    const baseCand = lineCompClone(gapTemplate().sections[0], '基线温度趋势'); // 实质变化 → 增版并固化供数
    await api('/api/system/test-support/script-turns', 'POST', { turns: [
      { content: JSON.stringify({ kind: 'candidate', reply: '昨日温度。', summary: '昨日窗口',
                                  componentAfter: baseCand, supply: { period: 'yesterday' } }) } ] });
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '显示昨日温度趋势');
    await page.getByRole('button', { name: '发送消息', exact: true }).click();
    await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 90000);
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    await page.click('[data-assistant-action="apply-display"]');
    await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
    const baseline = await canvasData(page);
    record('复验·同组件: 基线画布完整序列可读（24 点）', !!baseline.dataIdentity && baseline.rowCount === 24,
      `identity=${baseline.dataIdentity} rows=${baseline.rowCount} points=${(baseline.seriesValues || []).length}`);

    // ---- 第二草案：comp-b 显式绝对窗口（数据与基线不同）----
    const candB = lineCompClone(gapTemplate().sections[0], '基线温度趋势');
    await api('/api/system/test-support/script-turns', 'POST', { turns: [
      { content: JSON.stringify({
        kind: 'candidate', reply: '绝对窗口两天。', summary: '绝对窗口两天',
        componentAfter: candB,
        supply: { window: { start: '2026-12-01T00:00:00+08:00', end: '2026-12-03T00:00:00+08:00' } } }) } ] });
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '显示 12-01 到 12-03 的温度趋势');
    await page.getByRole('button', { name: '发送消息', exact: true }).click();
    await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 90000);
    const pendingB = await pending();
    const preview = await api(`/api/reports/${reportId}/component/proposals/${pendingB.proposalId}/preview`,
      'POST', { proposalRevision: pendingB.proposalRevision });
    const previewRows = ((preview.supply || {}).results || {}).temperatureTrend
      ? preview.supply.results.temperatureTrend.rows : [];
    const previewValues = JSON.stringify(previewRows.map((r) => r.value));
    record('复验·同组件: 草案预览为不同数据且已验证（48 点/rendered）',
      previewRows.length === 48 && (preview.verification || {}).status === 'rendered',
      `rows=${previewRows.length} v=${(preview.verification || {}).status}`);

    // ---- 打开预览弹窗后关闭（不点应用）----
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    const inPreview = await page.evaluate(() => {
      const host = document.querySelector('#assistant-display-preview');
      const node = host ? host.querySelector('.chart-example[data-chart-options]') : null;
      const dataset = node ? JSON.parse(node.dataset.chartOptions) : null;
      const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
      const opt = inst ? inst.getOption() : null;
      const s = opt ? (opt.series || [])[0] || {} : {};
      return { datasetValues: dataset && dataset.series && dataset.series[0] ? (dataset.series[0].data || []).map((d) => (d.value !== undefined ? d.value : d)) : [],
               instanceValues: Array.isArray(s.data) ? s.data.map((d) => (d.value !== undefined ? d.value : d)) : [],
               instanceType: s.type };
    });
    record('复验·同组件: 打开时弹窗渲染草案完整序列',
      previewValues === JSON.stringify(inPreview.datasetValues)
      && inPreview.instanceValues.length === previewRows.length
      && JSON.stringify(inPreview.instanceValues) === previewValues,
      `dataset=${inPreview.datasetValues.length} instance=${inPreview.instanceValues.length} type=${inPreview.instanceType}`);

    // ---- 弹窗打开期间强制正式画布重画（render()）——画布必须仍是基线 24 点 ----
    await page.evaluate(() => render());
    await new Promise((r) => setTimeout(r, 700));
    const canvasDuringPreview = await page.evaluate(() => {
      const host = document.querySelector('.paper-component[data-select="comp-a"]');
      const node = host && host.querySelector('.chart-example');
      const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
      if (!inst) return { hasInstance: false };
      const s0 = (inst.getOption().series || [])[0] || {};
      return { hasInstance: true, type: s0.type,
               values: Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [] };
    });
    record('复验·同组件: 弹窗打开期间画布重画仍读正式供数（24 点基线）',
      canvasDuringPreview.hasInstance
      && JSON.stringify(canvasDuringPreview.values) === JSON.stringify(baseline.seriesValues),
      `画布 points=${(canvasDuringPreview.values || []).length} 首点=${(canvasDuringPreview.values || [])[0]}`);
    record('复验·同组件: 弹窗与画布数据互不串扰',
      JSON.stringify(inPreview.instanceValues) !== JSON.stringify(canvasDuringPreview.values),
      `弹窗=${inPreview.instanceValues.length}点 画布=${(canvasDuringPreview.values || []).length}点`);
    await page.click('[data-action="close"]');
    await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
    await new Promise((r) => setTimeout(r, 500));

    const afterClose = await canvasData(page, 'comp-a');
    record('复验·同组件: 关闭后画布身份回到基线',
      afterClose.dataIdentity === baseline.dataIdentity,
      `after=${afterClose.dataIdentity} baseline=${baseline.dataIdentity}`);
    record('复验·同组件: 关闭后画布完整序列回到基线（逐项）',
      JSON.stringify(afterClose.seriesValues) === JSON.stringify(baseline.seriesValues)
      && afterClose.dataset === baseline.dataset,
      `points=${(afterClose.seriesValues || []).length}`);
    record('复验·同组件: 草案仍是待确认且不增版',
      (await pending()) !== null && (await api(`/api/reports/${reportId}`)).version === 2, '');

    // ---- 应用 → 刷新 → 画布与已验证预览一致 ----
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    await page.click('[data-assistant-action="apply-display"]');
    await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
    // 20261227：toast 生命周期 2.8s，遮罩关闭动画较慢时轮询起步即已消失，
    // 等不到文案会误报超时。应用是否成功由后续画布身份/序列逐项核对判定，
    // 这里仅尽力等待提示，超时不判失败。
    try {
      await waitFor(async () => page.evaluate(() => document.body.innerText.includes('展示草案已应用')), 3000);
    } catch (e) { /* toast 已消隐；应用结果以逐项核对为准 */ }
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
    await new Promise((r) => setTimeout(r, 600));
    const afterApply = await canvasData(page, 'comp-a');
    const liveSeries = await page.evaluate(() => {
      const host = document.querySelector('.paper-component[data-select="comp-a"]');
      const node = host && host.querySelector('.chart-example');
      const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
      if (!inst) return null;
      const s0 = (inst.getOption().series || [])[0] || {};
      return { type: s0.type,
               values: Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [] };
    });
    record('复验·同组件: 应用后刷新画布身份与预览一致',
      afterApply.dataIdentity === preview.supply.dataIdentity,
      `canvas=${afterApply.dataIdentity} preview=${preview.supply.dataIdentity}`);
    record('复验·同组件: 应用后刷新实际图表序列与预览逐项一致',
      liveSeries && liveSeries.type === 'line'
      && JSON.stringify(liveSeries.values) === previewValues,
      `instance points=${liveSeries ? liveSeries.values.length : null}`);
    if (process.env.EVIDENCE_DIR) {
      await page.screenshot({ path: `${process.env.EVIDENCE_DIR}/preview-same-component-final.png`, fullPage: false });
    }
  } finally {
    await context.close();
    await browser.close();
  }
  const ok = checks.every((c) => c.ok);
  fs.writeFileSync(`${EVIDENCE_DIR}/preview-no-mutate-results.json`,
    JSON.stringify({ ok, checks }, null, 2));
  return ok;
}

run().then((ok) => {
  console.log(JSON.stringify({ ok, total: checks.length, failed: checks.filter((c) => !c.ok).length }));
  process.exit(ok ? 0 : 1);
}).catch((err) => {
  console.error('FATAL', err.message);
  console.log(JSON.stringify({ ok: false, fatal: err.message, checks }));
  process.exit(1);
});
