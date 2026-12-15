'use strict';
// 关卡 C（复审第八轮）：**同槽 ID** 改绑为非默认聚合（avg→max）后，
// 后台试渲染（preview API）→ 确认弹窗 ECharts 实例 → 应用刷新画布
// 三方完整时间轴+序列逐项一致；候选省略绑定时服务端继承新绑定（A3）。
// 用法：node rebind-sameslot-parity-driver.cjs <baseUrl> <evidenceDir>
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const BASE = (process.argv[2] || 'http://127.0.0.1:18184/').replace(/\/?$/, '/');
const EVIDENCE_DIR = process.argv[3] || '/tmp';
const checks = [];
function record(name, ok, detail = '') {
  checks.push({ name, ok, detail });
  console.error(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  — ' + detail : ''}`);
}
async function waitFor(exprFn, timeout = 30000, interval = 250) {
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
    method, headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let parsed = null;
  try { parsed = text ? JSON.parse(text) : null; } catch (e) { /* ignore */ }
  if (!res.ok) throw new Error(`${method} ${pathname} → ${res.status} ${text.slice(0, 200)}`);
  return parsed;
}

const MAPPING = { category: 'time', value: 'value', x: 'time', y: 'value', size: '',
  source: 'time', target: '', series: 'objectName', unit: '', reducer: 'first',
  columns: ['objectId', 'objectName', 'status', 'time', 'name', 'code', 'value', 'unit',
            'v', 'xMax', 'n', 'f', 'l', 'd', 't'], template: '{{value}}' };

function boundTemplate(query, mapping) {
  return {
    title: '同槽改绑验收', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [{
      id: 'comp-a', title: '趋势A', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
      dataSlots: [{ id: 'temperatureTrend', label: '温度趋势', description: '', shape: 'line',
        valueType: 'rows', required: true, format: 'text', precision: 1, unit: '℃', persisted: true }],
      slotReferences: [{ path: [], slot: 'chart', slotId: 'temperatureTrend', targetType: 'line' }],
      dataBindings: { version: 2,
        inputs: [{ id: 'inp-temp', name: '运行温度输入', catalogId: 'numeric-aggr', query }],
        targets: [{ path: [], slot: 'data:temperatureTrend', slotId: 'temperatureTrend',
                    targetType: 'line', inputId: 'inp-temp', mapping }] },
      options: { xAxis: { type: 'category', data: ['一', '二', '三'] }, yAxis: { type: 'value' },
                 series: [{ type: 'line', data: [1, 2, 3],
                            lineStyle: { color: '#4272ff', width: 2 } }] },
    }],
  };
}
const BASE_QUERY = { objects: ['demo-chiller-a'], point: 'temperature', period: 'yesterday',
  start: '2026-12-01T00:00', end: '2026-12-02T00:00', interval: '1h', aggregation: 'avg',
  status: 'all', groupBy: 'none', limit: 20, reportType: 'daily', reportVersion: 'latest',
  scenario: 'normal' };

async function canvasSeries(page) {
  return page.evaluate(() => {
    const host = document.querySelector('.paper-component[data-select="comp-a"]');
    const node = host && host.querySelector('.chart-example');
    const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
    const opt = inst ? inst.getOption() : null;
    const s0 = opt ? (opt.series || [])[0] || {} : {};
    const x0 = opt && opt.xAxis ? (Array.isArray(opt.xAxis) ? opt.xAxis[0] : opt.xAxis) : {};
    return { values: Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [],
             times: Array.isArray(x0.data) ? x0.data.map(String) : [] };
  });
}
async function popupSeries(page) {
  return page.evaluate(() => {
    const host = document.querySelector('#assistant-display-preview');
    const node = host ? host.querySelector('.chart-example[data-chart-options]') : null;
    const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
    const opt = inst ? inst.getOption() : null;
    const s0 = opt ? (opt.series || [])[0] || {} : {};
    const x0 = opt && opt.xAxis ? (Array.isArray(opt.xAxis) ? opt.xAxis[0] : opt.xAxis) : {};
    return { values: Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [],
             times: Array.isArray(x0.data) ? x0.data.map(String) : [] };
  });
}

async function run() {
  // v1：avg 绑定基线
  const created = await api('/api/reports', 'POST',
    { name: '同槽改绑三方一致', template: boundTemplate(BASE_QUERY, MAPPING) });
  const reportId = created.reportId;
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  try {
    await page.goto(`${BASE}?report=${reportId}`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await new Promise((r) => setTimeout(r, 600));
    const baseline = await canvasSeries(page);
    record('C: 同槽改绑基线（avg 绑定）画布有序列', baseline.values.length === 20, // limit=20 截断
      `points=${baseline.values.length}`);

    // ---- 同槽 ID 改绑：换对象 + 非默认聚合 max（query 与 mapping.reducer 同步）----
    const report = await api(`/api/reports/${reportId}`);
    const rebound = JSON.parse(JSON.stringify(report.template));
    const compA = rebound.sections.find((s) => s.id === 'comp-a');
    compA.dataBindings.inputs[0].query = { ...BASE_QUERY, objects: ['demo-chiller-b'],
      period: 'last7days', aggregation: 'max', limit: 50 };
    compA.dataBindings.targets[0].mapping = { ...MAPPING, reducer: 'max' };
    const saved = await api(`/api/reports/${reportId}/definitions`, 'POST',
      { template: rebound, baseVersion: report.version, summary: '同槽改绑 avg→max' });
    record('C: 同槽 ID 改绑保存为 v2', saved.version === 2, `v${saved.version}`);

    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await new Promise((r) => setTimeout(r, 600));
    const reboundCanvas = await canvasSeries(page);
    record('C: 改绑后画布数据随新绑定变化（max/换对象/7天）',
      reboundCanvas.values.length > 0 &&
      (reboundCanvas.values.length !== baseline.values.length ||
       JSON.stringify(reboundCanvas.values) !== JSON.stringify(baseline.values)),
      `points=${reboundCanvas.values.length}（基线 ${baseline.values.length}）`);

    // ---- 候选省略绑定（继承）→ 后台试渲染（真实渲染）----
    const candidate = JSON.parse(JSON.stringify(compA));
    delete candidate.dataBindings; // 省略 → 服务端继承改绑后的绑定（A3）
    candidate.title = '趋势A·改色';
    candidate.options.series[0].lineStyle = { ...(candidate.options.series[0].lineStyle || {}),
      color: '#00cc66' };
    await api('/api/system/test-support/script-turns', 'POST', { turns: [
      { content: JSON.stringify({ kind: 'candidate', reply: '已改色。', summary: '改色',
                                  componentAfter: candidate }) }] });
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '把折线改成绿色');
    await page.press('#chat-input', 'Enter');
    await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 40000);
    const session = await page.evaluate(() =>
      fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
    const pending = session.pendingProposal;
    record('C: 候选出草案（省略绑定）', !!pending, pending ? `r${pending.proposalRevision}` : 'none');

    const preview = await api(
      `/api/reports/${reportId}/component/proposals/${pending.proposalId}/preview`,
      'POST', { proposalRevision: pending.proposalRevision });
    const rows = (((preview.supply || {}).results || {}).temperatureTrend || {}).rows || [];
    const previewValues = JSON.stringify(rows.map((r) => r.value));
    const previewTimes = JSON.stringify(rows.map((r) => r.time));
    record('C: 后台试渲染已验证（rendered）且继承 max 绑定',
      (preview.verification || {}).status === 'rendered' && rows.length === reboundCanvas.values.length,
      `rows=${rows.length} v=${(preview.verification || {}).status}`);
    record('C: 试渲染序列=画布改绑数据（继承生效）',
      previewValues === JSON.stringify(reboundCanvas.values),
      `首点 试=${rows[0] && rows[0].value} 画布=${reboundCanvas.values[0]}`);

    // ---- 弹窗实例 ----
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    const popup = await popupSeries(page);
    record('C: 弹窗实例序列与试渲染逐项一致',
      JSON.stringify(popup.values) === previewValues,
      `弹窗=${popup.values.length} 试=${rows.length}`);
    record('C: 弹窗时间轴与试渲染逐项一致',
      JSON.stringify(popup.times) === previewTimes, `轴=${popup.times.length}`);

    // ---- 应用 → 刷新 → 画布三方闭环 ----
    await page.click('[data-assistant-action="apply-display"]');
    await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
    await waitFor(async () => page.evaluate(() =>
      document.body.innerText.includes('展示草案已应用')), 15000);
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await new Promise((r) => setTimeout(r, 600));
    const applied = await canvasSeries(page);
    record('C: 应用刷新后画布与试渲染/弹窗三方一致',
      JSON.stringify(applied.values) === previewValues
      && JSON.stringify(applied.times) === previewTimes,
      `画布=${applied.values.length} 差异位=${applied.values
        .map((v, i) => (v !== rows[i]?.value ? i : -1)).filter((i) => i >= 0).slice(0, 6)}`);
    const finalComp = (await api(`/api/reports/${reportId}`)).template.sections
      .find((s) => s.id === 'comp-a');
    record('C: 同槽 ID 保持，绑定查询为 max/换对象',
      finalComp.dataBindings.targets[0].slotId === 'temperatureTrend'
      && finalComp.dataBindings.inputs[0].query.aggregation === 'max'
      && finalComp.dataBindings.inputs[0].query.objects[0] === 'demo-chiller-b'
      && finalComp.dataBindings.targets[0].mapping.reducer === 'max', '');
    if (process.env.EVIDENCE_DIR) {
      await page.screenshot({ path: path.join(process.env.EVIDENCE_DIR, 'rebind-sameslot-final.png'),
        fullPage: false });
    }
  } finally {
    await context.close();
    await browser.close();
  }
  const ok = checks.every((c) => c.ok);
  fs.writeFileSync(path.join(EVIDENCE_DIR, 'rebind-sameslot-results.json'),
    JSON.stringify({ ok, reportId, checks }, null, 2));
  return { ok, reportId };
}

run().then(({ ok, reportId }) => {
  console.log(JSON.stringify({ ok, reportId, total: checks.length,
    failed: checks.filter((c) => !c.ok).length }));
  process.exit(ok ? 0 : 1);
}).catch((err) => {
  console.error('FATAL', err.message);
  console.log(JSON.stringify({ ok: false, fatal: err.message, checks }));
  process.exit(1);
});
