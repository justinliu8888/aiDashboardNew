'use strict';
// 关卡 D（复审第八轮）：旧草案（无渲染器时代的 SKIPPED，无已验证凭据）
// → 渲染器就绪后补做渲染（preview 回填分支）→ 弹窗应用 → 刷新画布
// 全链恢复。两阶段：--phase create 在无渲染器服务上生成待确认草案；
// --phase recover 在带渲染器服务上补渲染并应用。两阶段共用同一数据库。
// 用法：node legacy-recovery-driver.cjs <baseUrl> <evidenceDir> --phase create|recover
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const BASE = (process.argv[2] || 'http://127.0.0.1:18184/').replace(/\/?$/, '/');
const EVIDENCE_DIR = process.argv[3] || '/tmp';
const PHASE = ((process.argv[4] || '').split('=')[1]) || (process.argv[4] === '--phase' ? (process.argv[5] || 'create') : 'create');
const STATE_FILE = path.join(EVIDENCE_DIR, 'legacy-recovery-state.json');
const checks = [];
function record(name, ok, detail = '') {
  checks.push({ name, ok, detail });
  console.error(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  — ' + detail : ''}`);
}
async function waitFor(exprFn, timeout = 30000) {
  const deadline = Date.now() + timeout;
  let lastErr = null;
  while (Date.now() < deadline) {
    try { const v = await exprFn(); if (v) return v; } catch (e) { lastErr = e; }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error('waitFor 超时' + (lastErr ? '：' + lastErr.message : ''));
}
async function api(pathname, method = 'GET', body) {
  const res = await fetch(BASE + pathname.replace(/^\//, ''), {
    method, headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let parsed = null;
  try { parsed = text ? JSON.parse(text) : null; } catch (e) { /* ignore */ }
  if (!res.ok) throw new Error(`${method} ${pathname} → ${res.status} ${text.slice(0, 200)}`);
  return parsed;
}

function template() {
  return {
    title: '旧草案恢复验收', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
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

async function phaseCreate() {
  const created = await api('/api/reports', 'POST', { name: '旧草案恢复验收', template: template() });
  const reportId = created.reportId;
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const page = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
  page.on('pageerror', (e) => console.log('PAGE-ERROR:', String(e).slice(0, 200)));
  try {
    await page.goto(`${BASE}?report=${reportId}`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    const report = await api(`/api/reports/${reportId}`);
    const comp = report.template.sections.find((s) => s.id === 'comp-a');
    const cand = JSON.parse(JSON.stringify(comp));
    cand.options.series[0].lineStyle = { color: '#00ff00', width: 2 };
    await api('/api/system/test-support/script-turns', 'POST', { turns: [
      { content: JSON.stringify({ kind: 'candidate', reply: '改色。', summary: '改色',
                                  componentAfter: cand, supply: { period: 'yesterday' } }) }] });
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '把折线改成绿色');
    await page.press('#chat-input', 'Enter');
    await waitFor(() => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 40000);
    const session = await page.evaluate(() =>
      fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
    const pending = session.pendingProposal;
    record('legacy: 无渲染器时代草案已产生（待确认）', !!pending,
      pending ? `r${pending.proposalRevision}` : 'none');
    const preview = await api(
      `/api/reports/${reportId}/component/proposals/${pending.proposalId}/preview`,
      'POST', { proposalRevision: pending.proposalRevision });
    record('legacy: 该草案预览为 SKIPPED（无渲染器，载荷已固化）',
      (preview.verification || {}).status === 'skipped' &&
      (((preview.supply || {}).results || {}).temperatureTrend || {}).rows?.length > 0,
      `v=${(preview.verification || {}).status} rows=${(((preview.supply || {}).results || {}).temperatureTrend || {}).rows?.length}`);
    fs.writeFileSync(STATE_FILE, JSON.stringify({
      reportId, proposalId: pending.proposalId, proposalRevision: pending.proposalRevision,
      rows: (((preview.supply || {}).results || {}).temperatureTrend || {}).rows?.length || 0,
    }));
  } finally {
    await browser.close();
  }
}

async function phaseRecover() {
  const state = JSON.parse(fs.readFileSync(STATE_FILE, 'utf8'));
  const reportId = state.reportId;
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const page = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
  page.on('pageerror', (e) => console.log('PAGE-ERROR:', String(e).slice(0, 200)));
  try {
    // ---- 补做渲染：渲染器就绪后 preview 回填（原 payload+supply，不重跑试做）----
    const preview = await api(
      `/api/reports/${reportId}/component/proposals/${state.proposalId}/preview`,
      'POST', { proposalRevision: state.proposalRevision });
    const rows = (((preview.supply || {}).results || {}).temperatureTrend || {}).rows || [];
    const previewValues = JSON.stringify(rows.map((r) => r.value));
    record('legacy: 旧 SKIPPED 草案补做渲染为已验证（rendered）',
      (preview.verification || {}).status === 'rendered' && rows.length === state.rows,
      `v=${(preview.verification || {}).status} rows=${rows.length}（原 ${state.rows}）`);

    // ---- 弹窗打开（读回原草案）并真实点击应用 ----
    await page.goto(`${BASE}?report=${reportId}`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await page.click('.paper-component[data-select="comp-a"]');
    await page.waitForSelector('.assistant-proposal', { timeout: 20000 });
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    const popupValues = await page.evaluate(() => {
      const host = document.querySelector('#assistant-display-preview');
      const node = host ? host.querySelector('.chart-example[data-chart-options]') : null;
      const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
      const opt = inst ? inst.getOption() : null;
      const s0 = opt ? (opt.series || [])[0] || {} : {};
      return Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [];
    });
    record('legacy: 补渲染后弹窗读回原载荷序列（逐项一致）',
      JSON.stringify(popupValues) === previewValues,
      `弹窗=${popupValues.length}`);
    record('legacy: 弹窗展示候选改色（原候选不因补渲染漂移）',
      await page.evaluate(() => {
        const node = document.querySelector('#assistant-display-preview .chart-example[data-chart-options]');
        const ds = node ? JSON.parse(node.dataset.chartOptions) : null;
        const c = ds && ds.series && ds.series[0] && ds.series[0].lineStyle
          ? ds.series[0].lineStyle.color : null;
        return String(c).toLowerCase() === '#00ff00';
      }), '');
    await page.click('[data-assistant-action="apply-display"]');
    await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
    await waitFor(() => page.evaluate(() =>
      document.body.innerText.includes('展示草案已应用')), 15000);
    const afterApply = await api(`/api/reports/${reportId}`);
    record('legacy: 补渲染后应用成功（v1→v2）', afterApply.version === 2, `v${afterApply.version}`);

    // ---- 刷新读回：画布为候选（改色+供数），无缺供数/空关联 ----
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await new Promise((r) => setTimeout(r, 600));
    const canvas = await page.evaluate(() => {
      const host = document.querySelector('.paper-component[data-select="comp-a"]');
      const node = host && host.querySelector('.chart-example');
      const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
      const opt = inst ? inst.getOption() : null;
      const s0 = opt ? (opt.series || [])[0] || {} : {};
      return { values: Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [],
               color: ((s0.lineStyle || {}).color) || null };
    });
    record('legacy: 刷新后画布序列=已验证预览（全链恢复）',
      JSON.stringify(canvas.values) === previewValues,
      `画布=${canvas.values.length} 首点=${canvas.values[0]}`);
    record('legacy: 刷新后画布保留候选改色',
      String(canvas.color).toLowerCase() === '#00ff00', `color=${canvas.color}`);
    if (process.env.EVIDENCE_DIR) {
      await page.screenshot({ path: path.join(EVIDENCE_DIR, 'legacy-recovery-final.png'), fullPage: false });
    }
  } finally {
    await browser.close();
  }
}

(async () => {
  try {
    if (PHASE === 'create') await phaseCreate();
    else if (PHASE === 'recover') await phaseRecover();
    else throw new Error('未知阶段：' + PHASE);
    const ok = checks.every((c) => c.ok);
    fs.writeFileSync(path.join(EVIDENCE_DIR, `legacy-recovery-${PHASE}-results.json`),
      JSON.stringify({ ok, phase: PHASE, checks }, null, 2));
    console.log(JSON.stringify({ ok, phase: PHASE, total: checks.length,
      failed: checks.filter((c) => !c.ok).length }));
    process.exit(ok ? 0 : 1);
  } catch (err) {
    console.error('FATAL', err.message);
    console.log(JSON.stringify({ ok: false, fatal: err.message, checks }));
    process.exit(1);
  }
})();
