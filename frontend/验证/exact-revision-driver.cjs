'use strict';
// 定向复验（apply_exact_revision 弹窗段）：r1 打开弹窗后 r2 后到——
// 确认按钮提交打开时的 r1 → 服务端 STALE_REVISION 拒绝并在弹窗可见；
// 重开弹窗提交 r2 → 成功。用法：node <this> <baseUrl> <evidenceDir>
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
async function main() {
  const created = await api('/api/reports', 'POST', { name: '精确修订弹窗验收', template: {
    title: '精确修订弹窗验收', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [
      { id: 'comp-a', title: '趋势A', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
        options: { xAxis: { type: 'category', data: ['一'] }, yAxis: { type: 'value' },
                   series: [{ type: 'line', data: [1, 2, 3],
                              lineStyle: { color: '#4272ff', width: 2 } }] },
        dataSlots: [{ id: 'temperatureTrend', label: '温度趋势', description: '',
                      shape: 'line', valueType: 'rows', required: true,
                      format: 'text', precision: 1, unit: '℃', persisted: true }],
        slotReferences: [{ path: [], slot: 'chart', slotId: 'temperatureTrend', targetType: 'line' }] } ] } });
  const reportId = created.reportId;
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  try {
    await page.goto(`${BASE}?report=${reportId}`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 15000 });

    const report = await api(`/api/reports/${reportId}`);
    const comp = report.template.sections.find((s) => s.id === 'comp-a');
    if (!comp || !comp.options || !comp.options.series) {
      throw new Error('夹具异常：comp-a 缺 options.series ' + JSON.stringify(comp).slice(0, 200));
    }
    // r1：改红
    const r1 = JSON.parse(JSON.stringify(comp));
    r1.options.series[0].lineStyle = { color: '#ff0000', width: 2 };
    await api('/api/system/test-support/script-turns', 'POST', { turns: [
      { content: JSON.stringify({ kind: 'candidate', reply: 'r1 改红', summary: 'r1 改红',
                                  componentAfter: r1 }) } ] });
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', '改成红色');
    await page.getByRole('button', { name: '发送消息', exact: true }).click();
    await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 40000);
    record('exact-r2: r1 草案已出', true, '');

    // 打开 r1 弹窗（固化确认上下文）
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    record('exact-r2: r1 弹窗已打开', true, '');

    // r2 后到（改宽度，走 API 发送——与服务端递增修订语义一致）
    const r2 = JSON.parse(JSON.stringify(comp));
    r2.options.series[0].lineStyle = { color: '#ff0000', width: 5 };
    await api('/api/system/test-support/script-turns', 'POST', { turns: [
      { content: JSON.stringify({ kind: 'candidate', reply: 'r2 改宽', summary: 'r2 改宽',
                                  componentAfter: r2 }) } ] });
    await api(`/api/reports/${reportId}/component/chat`, 'POST', {
      message: '线宽调粗', clientMessageId: 'm-exact-r2', targetId: 'comp-a' });

    // 点击确认按钮：前端提交打开时固化的 r1 → 服务端 STALE_REVISION 拒绝
    await page.click('[data-assistant-action="apply-display"]');
    await waitFor(async () => page.evaluate(() => {
      const n = document.querySelector('#assistant-review-error');
      return n && n.textContent && n.textContent.length > 0;
    }), 20000);
    const errText = await page.evaluate(() => document.querySelector('#assistant-review-error').textContent);
    record('exact-r2: 确认 r1 被服务端拒绝且弹窗可见',
      errText.includes('STALE') || errText.includes('过期') || errText.includes('不是当前'),
      `弹窗错误=${errText.slice(0, 120)}`);
    const versionMid = (await api(`/api/reports/${reportId}`)).version;
    record('exact-r2: r1 提交不增版', versionMid === 1, `v${versionMid}`);
    await page.click('[data-action="close"]');
    await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });

    // 重开弹窗（现 pending=r2）→ 应用成功
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 15000 });
    await page.click('[data-assistant-action="apply-display"]');
    await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 });
    await waitFor(async () => page.evaluate(() => document.body.innerText.includes('展示草案已应用')), 15000);
    const final = await api(`/api/reports/${reportId}`);
    record('exact-r2: 重开弹窗提交 r2 成功', final.version === 2, `v${final.version}`);
    if (process.env.EVIDENCE_DIR) {
      await page.screenshot({ path: path.join(process.env.EVIDENCE_DIR, 'exact-r2-final.png'), fullPage: false });
    }
  } finally {
    await context.close();
    await browser.close();
  }
  const ok = checks.every((c) => c.ok);
  fs.writeFileSync(path.join(EVIDENCE_DIR, 'exact-r2-results.json'),
    JSON.stringify({ ok, checks }, null, 2));
  return ok;
}
main().then((ok) => { console.log(JSON.stringify({ ok, total: checks.length, failed: checks.filter((c) => !c.ok).length })); process.exit(ok ? 0 : 1); })
  .catch((err) => { console.error('FATAL', err.message); console.log(JSON.stringify({ ok: false, fatal: err.message, checks })); process.exit(1); });
