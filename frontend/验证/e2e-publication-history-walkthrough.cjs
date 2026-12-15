'use strict';
// 复审第九轮（E）：真实页面发布两个不同快照并各运行一次 → **新浏览器**打开
// 报表 → 查看旧发布详情（按原快照整版渲染）与旧运行图表（读回已物化结果，
// 不再把单组件传给整版渲染器）→ 回滚到旧发布（弹窗显示选中的目标发布）→
// 恢复旧设计为新草稿（服务端按历史版本读取定义并核对弹窗打开时版本）。
// 核对：发布 ID、两次运行 ID、完整图表数据、新设计版本。
// 用法：node e2e-publication-history-walkthrough.cjs <baseUrl> <evidenceDir>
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

function template(title, seriesData) {
  return {
    title: '双快照历史验收', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [{
      id: 'comp-a', title, type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
      options: { xAxis: { type: 'category', data: ['一', '二', '三'] },
                 yAxis: { type: 'value' },
                 series: [{ type: 'line', data: seriesData,
                            lineStyle: { color: '#4272ff', width: 2 } }] },
      dataSlots: [{ id: 'temperatureTrend', label: '温度趋势', description: '', shape: 'line',
        valueType: 'rows', required: true, format: 'text', precision: 1, unit: '℃', persisted: true }],
      slotReferences: [{ path: [], slot: 'chart', slotId: 'temperatureTrend', targetType: 'line' }],
    }, {
      // 复审第十一轮：已绑定组件（合法绑定夹具）——验证历史运行详情直接显示归档值
      id: 'comp-c', title: '绑定C', type: 'line', layout: { x: 0, y: 1, w: 2, h: 1 },
      options: { xAxis: { type: 'category', data: ['一', '二', '三'] },
                 yAxis: { type: 'value' },
                 series: [{ type: 'line', data: [9, 8, 7],
                            lineStyle: { color: '#4272ff', width: 2 } }] },
      dataSlots: [{ id: 'chillerTrend', label: '机组温度', description: '', shape: 'line',
        valueType: 'rows', required: true, format: 'text', precision: 1, unit: '℃', persisted: true }],
      slotReferences: [{ path: [], slot: 'chart', slotId: 'chillerTrend', targetType: 'line' }],
      dataBindings: { version: 2,
        inputs: [{ id: 'inp-c', name: '机组输入', catalogId: 'numeric-aggr',
                   query: { objects: ['demo-chiller-a'], point: 'temperature',
                            period: 'custom', start: '2026-12-01T00:00',
                            end: '2026-12-02T00:00', interval: '1h', aggregation: 'avg',
                            status: 'all', groupBy: 'none', limit: 50,
                            reportType: 'daily', reportVersion: 'latest',
                            scenario: 'normal' } }],
        targets: [{ path: [], slot: 'data:chillerTrend', slotId: 'chillerTrend',
                    targetType: 'line', inputId: 'inp-c',
                    mapping: { category: 'time', value: 'value', x: 'time', y: 'value',
                               size: '', source: 'time', target: '', series: 'objectName',
                               unit: '', reducer: 'first',
                               columns: ['objectId', 'objectName', 'status', 'time', 'name',
                                         'code', 'value', 'unit', 'v', 'xMax', 'n', 'f', 'l',
                                         'd', 't'],
                               template: '{{value}}' } }] },
    }],
  };
}

async function previewInstanceSeries(page) {
  // 复审第九轮：close() 后弹窗 DOM 残留（隐藏）——只读**可见**弹窗内的预览节点
  return page.evaluate(() => {
    const host = document.querySelector('#overlay:not([hidden]) #publication-preview');
    const node = host ? host.querySelector('.chart-example') : null;
    const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
    const opt = inst ? inst.getOption() : null;
    const s0 = opt ? (opt.series || [])[0] || {} : {};
    return { values: Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [],
             title: (opt && opt.title && (Array.isArray(opt.title) ? opt.title[0] : opt.title).text) || null };
  });
}

async function publishViaPage(page, reportId, comment) {
  await page.click(`[data-publication-action="publish"][data-report="${reportId}"]`);
  await page.waitForSelector('#publication-form', { timeout: 10000 });
  await page.fill('#publication-form textarea[name="comment"]', comment);
  const samples = page.locator('#publication-form input[name="samples"]');
  if (await samples.count()) await samples.check();
  await page.click('button[form="publication-form"]');
  await waitFor(async () => {
    const t = await page.locator(`[data-publication-action="publish"][data-report="${reportId}"]`)
      .evaluate((b) => b.closest('tr')?.innerText || '').catch(() => '');
    return t.includes('已发布') && t.includes('启用');
  }, 15000);
}

async function waitPreviewReady(page, minPoints = 1) {
  try {
    await waitFor(async () => {
      const v = await previewInstanceSeries(page);
      return v.values.length >= minPoints ? v : null;
    }, 15000);
  } catch (e) {
    const diag = await page.evaluate(() => {
      const overlay = document.querySelector('#overlay');
      const host = document.querySelector('#overlay:not([hidden]) #publication-preview');
      const anyPreview = document.querySelectorAll('#publication-preview').length;
      const node = host ? host.querySelector('.chart-example') : null;
      const ds = node ? (node.dataset.chartOptions || '').slice(0, 120) : null;
      return { overlayHidden: overlay ? overlay.hidden : null, anyPreview,
               hostFound: !!host, nodeFound: !!node, ds,
               hostHtml: host ? host.innerHTML.slice(0, 200) : null };
    });
    throw new Error('预览实例未就绪：' + JSON.stringify(diag));
  }
  return previewInstanceSeries(page);
}

async function runViaPage(page, reportId, minRuns = 1) {
  const btn = page.locator(`[data-publication-action="run"][data-report="${reportId}"]`).first();
  for (let i = 0; i < 6; i++) {
    await page.locator(`details.publication-more:has([data-publication-action="run"][data-report="${reportId}"]) summary`)
      .first().click();
    try { await btn.waitFor({ state: 'visible', timeout: 1500 }); break; } catch (e) { /* 重试 */ }
  }
  await btn.click();
  await page.waitForSelector('[data-publication-action="confirm"]', { timeout: 10000 });
  await page.click('[data-publication-action="confirm"]');
  const runs = await waitFor(async () => {
    const r = await api(`/api/reports/${reportId}/simulation-runs`);
    return r.runs && r.runs.length >= minRuns &&
      r.runs.every((x) => x.status !== 'running') ? r.runs : null;
  }, 30000);
  return runs;
}

async function run() {
  const created = await api('/api/reports', 'POST',
    { name: '双快照历史验收', template: template('首版趋势', [1, 2, 3]) });
  const reportId = created.reportId;
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const page = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
  page.on('pageerror', (e) => console.log('PAGE-ERROR:', String(e).slice(0, 200)));
  let pub1 = null, pub2 = null;
  try {
    await page.goto(`${BASE}?report=${reportId}`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await page.click('[data-nav="policy"]');
    await page.waitForSelector(`[data-publication-action="publish"][data-report="${reportId}"]`,
      { timeout: 15000 });

    // ---- 快照1：真实按钮发布 → 手动运行 ----
    await publishViaPage(page, reportId, '首版发布');
    pub1 = await waitFor(async () => {
      const l = await api(`/api/reports/${reportId}/publications`);
      const act = (l.publications || []).find((p) => p.active);
      return act || null;
    }, 15000);
    record('E2: 快照1 发布（真实按钮）→ active', !!pub1.publicationId && pub1.designVersion === 1,
      `pub1=${pub1.publicationId}`);
    const runs1 = await runViaPage(page, reportId);
    const run1 = runs1[0];
    record('E2: 快照1 手动运行（真实按钮）', ['completed', 'completed_with_failures'].includes(run1.status),
      `run1=${run1.run_id} status=${run1.status}`);

    // ---- 快照2：页面人工保存出 v2（标题+数据不同）→ 发布 → 运行 ----
    await page.click(`[data-action="edit-policy"][data-id="${reportId}"]`).catch(() => {});
    await page.goto(`${BASE}?report=${reportId}`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    // 真按钮：组件代码编辑器改标题不可行，用画布文本组件路径不可行——改为设计页保存：
    // 通过页面 API 层（页面自身的 fetch）提交 v2，等同人工保存入口
    const v2Saved = await page.evaluate(async () => {
      const cur = await fetch(`/api/reports/${state.activeReportId}?user=tester`).then((r) => r.json());
      const t = cur.template; t.sections[0].title = '二版趋势';
      t.sections[0].options.series[0].data = [4, 5, 6, 7];
      const res = await fetch(`/api/reports/${state.activeReportId}/definitions?user=tester`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ template: t, baseVersion: cur.version, summary: '第二版设计' }) });
      return res.json();
    });
    record('E2: 人工保存出 v2', v2Saved.version === 2, `v${v2Saved.version}`);
    await page.click('[data-nav="policy"]');
    await page.waitForSelector(`[data-publication-action="publish"][data-report="${reportId}"]`,
      { timeout: 15000 });
    await publishViaPage(page, reportId, '第二版发布');
    pub2 = await waitFor(async () => {
      const l = await api(`/api/reports/${reportId}/publications`);
      const act = (l.publications || []).find((p) => p.active);
      return act && act.publicationId !== pub1.publicationId ? act : null;
    }, 15000);
    const runs2 = await runViaPage(page, reportId, runs1.length + 1);
    const run2 = runs2.find((r) => r.run_id !== run1.run_id);
    record('E2: 快照2 发布并运行（真实按钮）', !!pub2 && !!run2,
      `pub2=${pub2 && pub2.publicationId} run2=${run2 && run2.run_id}`);

    // ---- 新浏览器（无本地状态）打开报表 ----
    const ctx2 = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
    const page2 = await ctx2.newPage();
    page2.on('pageerror', (e) => console.log('PAGE-ERROR-2:', String(e).slice(0, 200)));
    await page2.goto(`${BASE}?report=${reportId}`, { waitUntil: 'networkidle' });
    await page2.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await page2.click('[data-nav="policy"]');
    await page2.waitForSelector(`[data-publication-action="history"][data-report="${reportId}"]`,
      { timeout: 15000 });

    // ---- 旧发布详情：按原快照整版渲染（含完整静态序列 [1,2,3]）----
    await page2.click(`[data-publication-action="history"][data-report="${reportId}"]`);
    await page2.waitForSelector('[data-publication-action="history-tab"]', { timeout: 15000 });
    await page2.click('[data-publication-action="history-tab"][data-tab="release"]');
    await page2.waitForSelector(`[data-publication-action="release-view"][data-release="${pub1.publicationId}"]`,
      { timeout: 15000 });
    await page2.click(`[data-publication-action="release-view"][data-release="${pub1.publicationId}"]`);
    const oldDetail = await waitPreviewReady(page2, 3);
    record('E2: 旧发布详情按原快照渲染（完整序列 1,2,3）',
      JSON.stringify(oldDetail.values) === JSON.stringify([1, 2, 3]),
      `values=${JSON.stringify(oldDetail.values)}`);
    await page2.click('[data-action="close"]');

    // ---- 旧运行详情：读回已物化结果（不再把单组件传给整版渲染器）----
    await page2.click('[data-nav="runs"]');
    await page2.waitForSelector(`[data-publication-action="run-view"][data-run="${run1.run_id}"]`,
      { timeout: 15000 });
    await page2.click(`[data-publication-action="run-view"][data-run="${run1.run_id}"]`);
    const run1Detail = await api(`/api/reports/${reportId}/simulation-runs/${run1.run_id}`);
    const materialized = run1Detail.result.components['comp-a'].materialized;
    const expectValues = (materialized.options.series[0].data || [])
      .map((d) => (d.value !== undefined ? d.value : d));
    const oldRun = await waitPreviewReady(page2, expectValues.length);
    record('E2: 旧运行详情整版渲染不报错且读回已物化序列（逐项）',
      JSON.stringify(oldRun.values) === JSON.stringify(expectValues) && oldRun.values.length > 0,
      `实例=${oldRun.values.length} 期望=${expectValues.length} 首点=${oldRun.values[0]}`);
    const runModalText = await page2.evaluate(() =>
      document.querySelector('#overlay:not([hidden]) .modal')?.innerText || '');
    record('E2: 运行详情显示发布 ID 与运行 ID',
      runModalText.includes(pub1.publicationId) && runModalText.includes(run1.run_id),
      `含pub=${runModalText.includes(pub1.publicationId)} 含run=${runModalText.includes(run1.run_id)}`);
    await page2.screenshot({ path: path.join(EVIDENCE_DIR, 'e2-history-run-view.png') });
    await page2.click('[data-action="close"]');

    // ---- 回滚到旧发布：弹窗显示**选中的**目标发布 R-001 ----
    await page2.click('[data-nav="policy"]');
    await page2.click(`[data-publication-action="history"][data-report="${reportId}"]`);
    await page2.waitForSelector('[data-publication-action="history-tab"][data-tab="release"]',
      { timeout: 15000 });
    await page2.click('[data-publication-action="history-tab"][data-tab="release"]');
    await page2.waitForSelector(`[data-publication-action="rollback"][data-release="${pub1.publicationId}"]`,
      { timeout: 15000 });
    await page2.click(`[data-publication-action="rollback"][data-release="${pub1.publicationId}"]`);
    await page2.waitForSelector('[data-publication-action="confirm"]', { timeout: 10000 });
    const modalText = await page2.evaluate(() =>
      document.querySelector('#overlay:not([hidden]) .modal')?.innerText || '');
    const label1 = pub1.label, label2 = pub2.label;
    record('E2: 回滚弹窗显示选中的目标发布（非当前发布）',
      modalText.includes(label1) && !modalText.includes(`切换为 ${label2}`),
      `弹窗含 ${label1}=${modalText.includes(label1)} 误含当前 ${label2}=${modalText.includes('切换为 ' + label2)}`);
    await page2.click('[data-publication-action="confirm"]');
    await waitFor(async () => {
      const l = await api(`/api/reports/${reportId}/publications`);
      const act = (l.publications || []).find((p) => p.active);
      return act && act.publicationId === pub1.publicationId;
    }, 15000);
    record('E2: 回滚后服务端当前发布切回 R-001', true, '');
    await page2.click('[data-action="close"]').catch(() => {});

    // ---- 恢复旧设计为新草稿：服务端按历史版本读定义，核对弹窗打开时版本 ----
    await page2.click(`[data-publication-action="history"][data-report="${reportId}"]`);
    await page2.waitForSelector('[data-publication-action="restore"]', { timeout: 15000 });
    await page2.click('[data-publication-action="restore"][data-version="1"]');
    await page2.waitForSelector('[data-publication-action="confirm"]', { timeout: 10000 });
    await page2.click('[data-publication-action="confirm"]');
    await waitFor(async () => (await api(`/api/reports/${reportId}`)).version === 3, 15000);
    const finalReport = await api(`/api/reports/${reportId}`);
    record('E2: 恢复旧设计为新版本 v3', finalReport.version === 3, `v${finalReport.version}`);
    record('E2: 恢复内容为 v1 定义（标题/序列回旧版）',
      finalReport.template.sections[0].title === '首版趋势'
      && JSON.stringify(finalReport.template.sections[0].options.series[0].data) === JSON.stringify([1, 2, 3]),
      `title=${finalReport.template.sections[0].title}`);
    record('E2: 发布 ID/两次运行 ID 可核对（互不相同）',
      pub1.publicationId !== pub2.publicationId && run1.run_id !== run2.run_id,
      `${pub1.publicationId}/${pub2.publicationId} ${run1.run_id}/${run2.run_id}`);

    // ---- 复审第十轮：当前画布同组件应用不同窗口 → 打开旧运行，
    //      实际图表必须仍是归档序列（运行固定旧快照，不被新窗口覆盖）----
    const run1Archived = await api(`/api/reports/${reportId}/simulation-runs/${run1.run_id}`);
    const archivedValues = ((run1Archived.result.components['comp-a'].materialized.options
      .series[0].data) || []).map((d) => (d.value !== undefined ? d.value : d));
    // 真实助手流：脚本候选（绝对窗 12-01~12-03，与 run1 的昨日窗不同）→ 发送 → 审查 → 应用
    const curTemplate = await api(`/api/reports/${reportId}`);
    await api('/api/system/test-support/script-turns', 'POST', { turns: [
      { content: JSON.stringify({ kind: 'candidate', reply: '换窗口。', summary: '换窗口',
        componentAfter: curTemplate.template.sections[0],
        supply: { window: { start: '2026-12-01T00:00:00+08:00',
                            end: '2026-12-03T00:00:00+08:00' } } }) }] });
    // 恢复后停在报表列表页：先真按钮进入设计画布再跑助手流
    await page2.click('[data-nav="policy"]').catch(() => {});
    await page2.waitForSelector(`[data-action="demo"][data-id="${reportId}"]`, { timeout: 15000 });
    await page2.click(`[data-action="demo"][data-id="${reportId}"]`);
    await page2.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await page2.click('.paper-component[data-select="comp-a"]');
    await page2.fill('#chat-input', '显示12月1日到3日的温度趋势');
    await page2.press('#chat-input', 'Enter');
    await waitFor(() => page2.evaluate(() => !!document.querySelector('.assistant-proposal')), 40000);
    await page2.click('[data-assistant-action="review"]');
    await page2.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    await page2.click('[data-assistant-action="apply-display"]');
    await page2.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
    await waitFor(() => page2.evaluate(() =>
      document.body.innerText.includes('展示草案已应用')), 15000);
    await waitFor(async () => (await api(`/api/reports/${reportId}`)).version === 4, 15000);
    const canvasAfter = await page2.evaluate(() => {
      const host = document.querySelector('.paper-component[data-select="comp-a"]');
      const node = host && host.querySelector('.chart-example');
      const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
      const opt = inst ? inst.getOption() : null;
      const s0 = opt ? (opt.series || [])[0] || {} : {};
      return Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [];
    });
    record('E2: 同组件应用新窗口成功（画布换数、版本 v4）',
      canvasAfter.length > 0 && canvasAfter.length !== archivedValues.length
      && (await api(`/api/reports/${reportId}`)).version === 4,
      `画布=${canvasAfter.length}点 归档=${archivedValues.length}点`);
    // 打开旧运行详情：实际图表 == 归档序列（逐项），且 != 当前画布
    await page2.click('[data-nav="runs"]');
    await page2.waitForSelector(`[data-publication-action="run-view"][data-run="${run1.run_id}"]`,
      { timeout: 15000 });
    await page2.click(`[data-publication-action="run-view"][data-run="${run1.run_id}"]`);
    const oldRunAgain = await waitPreviewReady(page2, archivedValues.length);
    record('E2: 应用新窗口后旧运行图表仍为归档序列（逐项一致）',
      JSON.stringify(oldRunAgain.values) === JSON.stringify(archivedValues),
      `实例=${oldRunAgain.values.length} 归档=${archivedValues.length} 首点=${oldRunAgain.values[0]}/${archivedValues[0]}`);
    record('E2: 旧运行图表与换窗后的当前画布不同（未被覆盖）',
      JSON.stringify(oldRunAgain.values) !== JSON.stringify(canvasAfter),
      `实例首点=${oldRunAgain.values[0]} 画布首点=${canvasAfter[0]}`);

    // ---- 复审第十一轮：已绑定组件（comp-c）的历史运行详情直接显示归档值 ----
    // 当前查询值与归档值有明确差异：换窗口（截止 12:00）+ 聚合 avg→max
    // （夹具数值种子按对象位置计算，仅换对象不产生数值差异）
    const run1Now = await api(`/api/reports/${reportId}/simulation-runs/${run1.run_id}`);
    const archivedC = ((run1Now.result.components['comp-c'].materialized.options
      .series[0].data) || []).map((d) => (d.value !== undefined ? d.value : d));
    const reboundC = await page2.evaluate(async () => {
      const cur = await fetch(`/api/reports/${state.activeReportId}?user=tester`).then((r) => r.json());
      const t = cur.template;
      const cc = t.sections.find((x) => x.id === 'comp-c');
      cc.dataBindings.inputs[0].query.end = '2026-12-01T12:00';
      cc.dataBindings.inputs[0].query.aggregation = 'max';
      const res = await fetch(`/api/reports/${state.activeReportId}/definitions?user=tester`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ template: t, baseVersion: cur.version, summary: '改绑C换窗口与聚合' }) });
      return res.json();
    });
    record('E2: 已绑定组件改绑保存（当前查询值与归档产生明确差异）',
      reboundC.version === 5, `v${reboundC.version}`);
    await page2.goto(`${BASE}?report=${reportId}`, { waitUntil: 'networkidle' });
    await page2.waitForSelector('.paper-component[data-select="comp-c"]', { timeout: 20000 });
    await new Promise((r) => setTimeout(r, 600));
    const canvasC = await page2.evaluate(() => {
      const host = document.querySelector('.paper-component[data-select="comp-c"]');
      const node = host && host.querySelector('.chart-example');
      const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
      const opt = inst ? inst.getOption() : null;
      const s0 = opt ? (opt.series || [])[0] || {} : {};
      return Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [];
    });
    record('E2: 改绑后当前画布 comp-c 显示新查询值（与归档明确不同）',
      canvasC.length > 0 && JSON.stringify(canvasC) !== JSON.stringify(archivedC),
      `画布首点=${canvasC[0]} 归档首点=${archivedC[0]} 点数=${canvasC.length}/${archivedC.length}`);
    // 打开旧运行详情：comp-c 实际图表必须逐项等于归档序列（绑定不重新取数）
    await page2.click('[data-nav="runs"]');
    await page2.waitForSelector(`[data-publication-action="run-view"][data-run="${run1.run_id}"]`,
      { timeout: 15000 });
    await page2.click(`[data-publication-action="run-view"][data-run="${run1.run_id}"]`);
    let archivedCModal = null;
    try {
      archivedCModal = await waitFor(async () => {
        const v = await page2.evaluate(() => {
          const host = document.querySelector('#overlay:not([hidden]) #publication-preview');
          const node = host && host.querySelector(
            '.paper-component[data-select="comp-c"] .chart-example,'
            + ' .paper-component[data-component-id="comp-c"] .chart-example');
          const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
          const opt = inst ? inst.getOption() : null;
          const s0 = opt ? (opt.series || [])[0] || {} : {};
          return Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [];
        });
        return v.length >= archivedC.length ? v : null;
      }, 15000);
    } catch (e) {
      const diag = await page2.evaluate(() => {
        const host = document.querySelector('#overlay:not([hidden]) #publication-preview');
        return {
          comps: host ? [...host.querySelectorAll('.paper-component')].map((n) => n.dataset.select) : null,
          cNode: !!host?.querySelector('.paper-component[data-select="comp-c"] .chart-example'),
          cDataset: (() => {
            const node = host?.querySelector('.paper-component[data-select="comp-c"] .chart-example,'
              + ' .paper-component[data-component-id="comp-c"] .chart-example');
            if (!node) return null;
            try { const ds = JSON.parse(node.dataset.chartOptions || 'null');
              return ds && ds.series ? ds.series[0].data.length : null; } catch (err) { return 'parse-err'; }
          })(),
        };
      });
      throw new Error('comp-c 归档实例未就绪：' + JSON.stringify(diag));
    }
    record('E2: 旧运行详情已绑定图表直接显示归档值（逐项一致，不重新取数）',
      JSON.stringify(archivedCModal) === JSON.stringify(archivedC),
      `实例=${archivedCModal.length} 归档=${archivedC.length} 首点=${archivedCModal[0]}/${archivedC[0]}`);
    record('E2: 已绑定归档图表与改绑后的当前画布不同（未被当前查询覆盖）',
      JSON.stringify(archivedCModal) !== JSON.stringify(canvasC),
      `实例首点=${archivedCModal[0]} 画布首点=${canvasC[0]}`);
    await page2.screenshot({ path: path.join(EVIDENCE_DIR, 'e2-history-final.png') });
    await ctx2.close();

    fs.writeFileSync(path.join(EVIDENCE_DIR, 'e2-history-results.json'),
      JSON.stringify({ ok: checks.every((c) => c.ok), reportId,
        pub1: pub1.publicationId, pub2: pub2.publicationId,
        run1: run1.run_id, run2: run2.run_id, checks }, null, 2));
  } finally {
    await browser.close();
  }
  const ok = checks.every((c) => c.ok);
  console.log(JSON.stringify({ ok, reportId, total: checks.length,
    failed: checks.filter((c) => !c.ok).length }));
  return ok;
}

run().then((ok) => process.exit(ok ? 0 : 1)).catch((err) => {
  console.error('FATAL', err.message);
  console.log(JSON.stringify({ ok: false, fatal: err.message, checks }));
  process.exit(1);
});
