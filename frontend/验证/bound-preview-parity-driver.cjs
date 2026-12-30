'use strict';
// 定向复验（bound_preview_parity）：已有合法绑定的折线图只改颜色——
// 后台试渲染、弹窗、确认刷新后三者从 ECharts 实例取完整时间轴+序列逐项一致；
// 同槽改绑（换对象/时间窗）、自定义截止时间、非默认映射下数据随之变化；
// 原绑定保持一致。用法：node <this> <baseUrl> <reportId> <evidenceDir>
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const BASE = (process.argv[2] || 'http://127.0.0.1:18184/').replace(/\/?$/, '/');
const REPORT_ID = process.argv[3];
const EVIDENCE_DIR = process.argv[4] || '/tmp';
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
async function canvasSeries(page) {
  return page.evaluate(() => {
    const host = document.querySelector('.paper-component[data-select="comp-a"]');
    const node = host && host.querySelector('.chart-example');
    const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
    const opt = inst ? inst.getOption() : null;
    const s0 = opt ? (opt.series || [])[0] || {} : {};
    const x0 = opt && opt.xAxis ? (Array.isArray(opt.xAxis) ? opt.xAxis[0] : opt.xAxis) : {};
    return { values: Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [],
             times: Array.isArray(x0.data) ? x0.data.map(String) : [],
             color: ((s0.lineStyle || {}).color) || ((s0.itemStyle || {}).color) || null };
  });
}
async function main() {
  if (!REPORT_ID) throw new Error('缺少 reportId 参数');
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  try {
    await page.goto(`${BASE}?report=${REPORT_ID}`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });

    const report = await api(`/api/reports/${REPORT_ID}`);
    const comp = report.template.sections.find((s) => s.id === 'comp-a');
    const candidate = JSON.parse(JSON.stringify(comp));
    (candidate.options.series)[0].lineStyle = { ...(candidate.options.series[0].lineStyle || {}), color: '#00cc66' };
    await api('/api/system/test-support/script-turns', 'POST', { turns: [
      { content: JSON.stringify({ kind: 'candidate', reply: '已改色。', summary: '改色',
                                  componentAfter: candidate }) } ] });

    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '把折线改成绿色');
    await page.getByRole('button', { name: '发送消息', exact: true }).click();
    await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 90000);
    const session = await page.evaluate(() => fetch(`/api/reports/${state.activeReportId}/component/session?user=tester`).then((r) => r.json()));
    const pendingB = session.pendingProposal;
    record('bound-parity: 带绑定改色出候选', !!pendingB, pendingB ? `r${pendingB.proposalRevision}` : 'none');

    const preview = await api(`/api/reports/${REPORT_ID}/component/proposals/${pendingB.proposalId}/preview`,
      'POST', { proposalRevision: pendingB.proposalRevision });
    const rows = (((preview.supply || {}).results || {}).temperatureTrend || {}).rows || [];
    const previewValues = JSON.stringify(rows.map((r) => r.value));
    const previewTimes = JSON.stringify(rows.map((r) => r.time));
    record('bound-parity: 后台预览已验证且有序列',
      (preview.verification || {}).status === 'rendered' && rows.length > 0,
      `rows=${rows.length} v=${(preview.verification || {}).status}`);

    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    const inPreview = await page.evaluate(() => {
      const host = document.querySelector('#assistant-display-preview');
      const node = host ? host.querySelector('.chart-example[data-chart-options]') : null;
      const inst = node && window.echarts ? window.echarts.getInstanceByDom(node) : null;
      const opt = inst ? inst.getOption() : null;
      const s0 = opt ? (opt.series || [])[0] || {} : {};
      const x0 = opt && opt.xAxis ? (Array.isArray(opt.xAxis) ? opt.xAxis[0] : opt.xAxis) : {};
      return { type: s0.type,
               values: Array.isArray(s0.data) ? s0.data.map((d) => (d.value !== undefined ? d.value : d)) : [],
               times: Array.isArray(x0.data) ? x0.data.map(String) : [],
               color: ((s0.lineStyle || {}).color) || ((s0.itemStyle || {}).color) || null };
    });
    record('bound-parity: 弹窗实例序列与后台预览逐项一致',
      inPreview.type === 'line' && JSON.stringify(inPreview.values) === previewValues,
      `弹窗=${inPreview.values.length} 后台=${rows.length}`);
    record('bound-parity: 弹窗时间轴与后台预览一致',
      JSON.stringify(inPreview.times) === previewTimes,
      `弹窗=${inPreview.times.length}`);
    record('bound-parity: 弹窗系列颜色为候选色',
      String(inPreview.color).toLowerCase() === '#00cc66', `color=${inPreview.color}`);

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
    const canvas = await canvasSeries(page);
    const diffIdx = canvas.values.map((v, i) => v !== (rows[i] || {}).value ? i : -1).filter(i => i >= 0);
    record('bound-parity: 应用刷新后画布序列与后台预览逐项一致',
      diffIdx.length === 0 && canvas.values.length === rows.length,
      `画布=${canvas.values.length} 差异位=${JSON.stringify(diffIdx.slice(0, 6))} cv0=${canvas.values[0]}`);

    const timeDiff = canvas.times.map((t, i) => t !== (rows[i] || {}).time ? i : -1).filter(i => i >= 0);
    record('bound-parity: 应用刷新后画布时间轴与后台预览逐项一致',
      timeDiff.length === 0 && canvas.times.length === rows.length,
      `画布轴=${canvas.times.length} 差异=${JSON.stringify(timeDiff.slice(0, 4))}`);
    record('bound-parity: 应用刷新后画布颜色为候选色',
      String(canvas.color).toLowerCase() === '#00cc66', `color=${canvas.color}`);
    const afterApply = await api(`/api/reports/${REPORT_ID}`);
    const appliedBindings = afterApply.template.sections.find((s) => s.id === 'comp-a').dataBindings;
    record('bound-parity: 原绑定保持一致',
      JSON.stringify(appliedBindings) === JSON.stringify(comp.dataBindings),
      appliedBindings ? `targets=${(appliedBindings.targets || []).length}` : 'missing');

    // ---- 同槽改绑：换查询对象（demo-chiller-b）+ 自定义截止时间（end 12-06 12:00）----
    const beforeRebind = await canvasSeries(page);
    const rebinding = JSON.parse(JSON.stringify(afterApply.template));
    const compA2 = rebinding.sections.find((s) => s.id === 'comp-a');
    compA2.dataBindings = { version: 2,
      inputs: [{ id: 'inp-temp', name: '运行温度输入', catalogId: 'numeric-aggr',
                 query: { objects: ['demo-chiller-b'], point: 'temperature',
                          period: 'custom', start: '2026-12-05T00:00',
                          end: '2026-12-06T12:00', interval: '1h',
                          aggregation: 'max', status: 'all', groupBy: 'none', limit: 50,
                          reportType: 'daily', reportVersion: 'latest',
                          scenario: 'normal' } }],
      targets: [{ path: [], slot: 'data:temperatureTrend', slotId: 'temperatureTrend',
                  targetType: 'line', inputId: 'inp-temp',
                  mapping: { category: 'time', value: 'value', x: 'time', y: 'value',
                             size: '', source: 'time', target: '', series: 'objectName',
                             unit: '', reducer: 'first',
                             columns: ['objectId', 'objectName', 'status', 'time', 'name',
                                       'code', 'value', 'unit', 'v', 'xMax', 'n', 'f', 'l',
                                       'd', 't'],
                             template: '{{value}}' } }] };
    const saved = await api(`/api/reports/${REPORT_ID}/definitions`, 'POST',
      { template: rebinding, baseVersion: afterApply.version, summary: '同槽改绑+自定义截止' });
    record('bound-parity: 同槽改绑保存（自定义截止/换对象）',
      saved.version === afterApply.version + 1, `v${saved.version}`);

    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });
    await new Promise((r) => setTimeout(r, 600));
    const rebound = await canvasSeries(page);
    record('bound-parity: 改绑后画布显示新绑定数据（换对象+非默认映射 max）',
      rebound.values.length > 0 && JSON.stringify(rebound.values) !== JSON.stringify(beforeRebind.values),
      `新 points=${rebound.values.length} 首点=${(rebound.values || [])[0]}`);
    const finalBindings = (await api(`/api/reports/${REPORT_ID}`)).template
      .sections.find((s) => s.id === 'comp-a').dataBindings;
    record('bound-parity: 改绑后新绑定生效（query 换对象/自定义窗）',
      finalBindings.inputs[0].query.objects[0] === 'demo-chiller-b'
      && finalBindings.inputs[0].query.end === '2026-12-06T12:00', '');
    if (process.env.EVIDENCE_DIR) {
      await page.screenshot({ path: path.join(process.env.EVIDENCE_DIR, 'bound-parity-rebind.png'), fullPage: false });
    }
  } finally {
    await context.close();
    await browser.close();
  }
  const ok = checks.every((c) => c.ok);
  fs.writeFileSync(path.join(EVIDENCE_DIR, 'bound-parity-results.json'),
    JSON.stringify({ ok, checks }, null, 2));
  return ok;
}
main().then((ok) => { console.log(JSON.stringify({ ok, total: checks.length, failed: checks.filter((c) => !c.ok).length })); process.exit(ok ? 0 : 1); })
  .catch((err) => { console.error('FATAL', err.message); console.log(JSON.stringify({ ok: false, fatal: err.message, checks })); process.exit(1); });
