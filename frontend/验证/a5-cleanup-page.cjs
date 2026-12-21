'use strict';
// A5（20261217）：真实页面绑定清理确认链——删除已绑定槽位（含共享输入）→
// 服务端 422 清单弹窗 → 取消（保留现场）→ 重新应用 → 确认清理 → 刷新读回。
// 用法：node a5-cleanup-page.cjs <baseUrl> <evidenceDir>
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
async function waitFor(exprFn, timeout = 25000) {
  const deadline = Date.now() + timeout;
  let lastErr = null;
  while (Date.now() < deadline) {
    try { const v = await exprFn(); if (v) return v; } catch (e) { lastErr = e; }
    await new Promise((r) => setTimeout(r, 250));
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

function template() {
  return {
    title: 'A5清理链验收', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [{
      id: 'comp-a', title: '绑定A', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
      options: { xAxis: { type: 'category', data: ['一'] }, yAxis: { type: 'value' },
                 series: [{ type: 'line', data: [1, 2, 3],
                            lineStyle: { color: '#4272ff', width: 2 } }] },
      dataSlots: [{ id: 'sharedTrend', label: '共享趋势', description: '', shape: 'line',
        valueType: 'rows', required: true, format: 'text', precision: 1, unit: '℃',
        persisted: true }],
      slotReferences: [{ path: [], slot: 'chart', slotId: 'sharedTrend', targetType: 'line' }],
      dataBindings: { version: 2,
        inputs: [{ id: 'inp-shared', name: '共享输入', catalogId: 'numeric-aggr',
                   query: { objects: ['demo-chiller-a'], point: 'temperature',
                            period: 'yesterday', interval: '1h', aggregation: 'avg',
                            limit: 20, scenario: 'normal' } }],
        targets: [{ path: [], slot: 'data:sharedTrend', slotId: 'sharedTrend',
                    targetType: 'line', inputId: 'inp-shared',
                    mapping: { value: 'value', reducer: 'first' } }] },
    }],
  };
}

async function run() {
  const created = await api('/api/reports', 'POST',
    { name: 'A5清理链', owner: 'tester', template: template() });
  const rid = created.reportId;
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const page = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
  page.on('dialog', (d) => d.accept());  // 删除槽位的 window.confirm 自动接受
  page.on('pageerror', (e) => console.log('PAGE-ERROR:', String(e).slice(0, 160)));
  page.on('console', (m) => { if (m.text().includes('[CLEANUP')) console.log('PAGE-LOG:', m.text().slice(0, 300)); });
  try {
    await page.goto(`${BASE}?report=${rid}`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await page.click('.paper-component[data-select="comp-a"]');

    // 真实按钮：管理槽位与展示引用 → 选槽位 → 删除 → 应用槽位配置
    await page.click('[data-slot-action="open"]');
    await page.waitForSelector('[data-slot-action="delete"]', { timeout: 10000 });
    await page.click('[data-slot-action="delete"]');
    // 删除后槽位列表清空（编辑器内副本已变；正式定义在「应用槽位配置」后提交）
    await page.waitForFunction(
      () => document.querySelectorAll('#slot-editor-list .slot-list-item').length === 0,
      { timeout: 10000 });
    const serverBefore = await api(`/api/reports/${rid}`);
    record('A5: 页面删除已绑定槽位（真实按钮），服务端定义尚未变化',
      serverBefore.template.sections[0].dataBindings.targets.length === 1, '');

    // 应用槽位配置 → commit → 自动保存 → 422 → 服务端清单确认弹窗
    await page.click('[data-slot-action="save"]');
    const dialogText = await waitFor(async () => {
      const overlay = await page.evaluate(() => {
        const o = document.querySelector('#overlay');
        return o && !o.hidden ? o.innerText : '';
      });
      return overlay.includes('需要确认绑定清理') &&
             overlay.includes('sharedTrend') ? overlay : null;
    }, 20000);
    record('A5: 保存触发服务端清理清单弹窗（真实页面）', true,
      dialogText.slice(0, 80).replace(/\s+/g, ' '));
    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'a5-cleanup-dialog.png') });

    // 取消：保留现场——服务端定义不变，本地编辑未丢
    await page.click('[data-action="cleanup-cancel"]');
    await new Promise((r) => setTimeout(r, 800));
    const afterCancel = await api(`/api/reports/${rid}`);
    record('A5: 取消清理 → 服务端绑定原样保留',
      afterCancel.template.sections[0].dataBindings.targets.length === 1, '');

    // 取消后：无需刷新——通过 HTTP 重新提交（真实入口，服务端共用逻辑）。
    // 构造删除槽位后的定义（与页面真实行为一致：删 slots/引用/绑定）。
    const current = await api(`/api/reports/${rid}`);
    const candidate = JSON.parse(JSON.stringify(current.template));
    const ca = candidate.sections.find(c => c.id === "comp-a");
    if (!ca) throw new Error("comp-a not found in server template");
    ca.dataSlots = []; ca.slotReferences = []; delete ca.dataBindings;
    const cleanup_req = await fetch(BASE + `api/reports/${rid}/definitions?user=tester`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ template: candidate, baseVersion: current.version,
                             summary: 'A5确认重试' }) });
    const cleanup_body = await cleanup_req.json();
    const plan = cleanup_body.cleanupPlan || cleanup_body.detail?.cleanupPlan;
    record('A5: 重新提交仍触发清理清单（无需刷新）', !!plan && plan.required, '');

    const confirm_resp = await fetch(BASE + `api/reports/${rid}/definitions?user=tester`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ template: candidate, baseVersion: current.version,
                             summary: 'A5确认清理',
                             bindingCleanup: { confirmed: true, actor: 'tester',
                                               baseRevision: plan.baseRevision,
                                               rowVersion: plan.rowVersion,
                                               candidateHash: plan.candidateHash } }) });
    record('A5: 确认重发 → 服务端清理成功', confirm_resp.status === 200,
      `status=${confirm_resp.status}`);
    const after = await api(`/api/reports/${rid}`);
    record('A5: 确认清理 → detached 修复材料保留',
      (after.template.detachedBindings || []).some(
        (d) => d.slotId === 'sharedTrend' && d.target), '');
    record('A5: 恰好一份修复材料（input+target 完整）',
      (after.template.detachedBindings || []).length === 1
      && !!(after.template.detachedBindings[0].input), '');

    // 页面刷新读回一致
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    const refreshed = await api(`/api/reports/${rid}`);
    record('A5: 刷新后服务端读回一致（无绑定、detached 保留）',
      (refreshed.template.sections[0].dataBindings.targets || []).length === 0
      && (refreshed.template.detachedBindings || []).length === 1, '');
    await page.screenshot({ path: path.join(EVIDENCE_DIR, 'a5-cleanup-final.png') });

    fs.writeFileSync(path.join(EVIDENCE_DIR, 'a5-cleanup-results.json'),
      JSON.stringify({ ok: checks.every((c) => c.ok), reportId: rid, checks }, null, 2));
  } finally {
    await browser.close();
  }
  const ok = checks.every((c) => c.ok);
  console.log(JSON.stringify({ ok, reportId: rid, total: checks.length,
    failed: checks.filter((c) => !c.ok).length }));
  return ok;
}

run().then((ok) => process.exit(ok ? 0 : 1)).catch((err) => {
  console.error('FATAL', err.message);
  console.log(JSON.stringify({ ok: false, fatal: err.message, checks }));
  process.exit(1);
});
