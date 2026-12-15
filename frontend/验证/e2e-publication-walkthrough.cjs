'use strict';
// 关卡 E（复审第八轮）：发布 → 手动运行 → 启停执行 → 刷新读回 → 历史恢复，
// 全部走页面真实按钮；服务端状态以 HTTP 读回核对（页面不再独立决定结果）。
// 用法：node e2e-publication-walkthrough.cjs <baseUrl> <evidenceDir>
// 输出：单行 JSON {"ok":..,"total":..,"failed":..}，退出码 0/1。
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

function walkthroughTemplate() {
  return {
    title: '发布 walkthrough 验收', accent: '#4272ff',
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

async function openPolicyRow(page, reportId) {
  // 真按钮：导航到「报表设计」页签，找到本报表行的发布按钮
  await page.click('[data-nav="policy"]');
  await page.waitForSelector(`[data-publication-action="publish"][data-report="${reportId}"]`,
    { timeout: 15000 });
}

async function moreAction(page, reportId, action) {
  // 「更多操作」折叠菜单里的启停/运行按钮；确认动作后整表重渲染会合上
  // details，这里带重试地展开
  const btn = page.locator(`[data-publication-action="${action}"][data-report="${reportId}"]`).first();
  for (let i = 0; i < 6; i++) {
    const row = page.locator(`details.publication-more:has([data-publication-action="${action}"][data-report="${reportId}"])`);
    await row.locator('summary').first().click();
    try {
      await btn.waitFor({ state: 'visible', timeout: 1500 });
      return btn;
    } catch (e) { /* 整表重渲染导致菜单合上，重试 */ }
  }
  throw new Error(`更多操作菜单无法展开：${action}`);
}

async function run() {
  const created = await api('/api/reports', 'POST', { name: '发布walkthrough', template: walkthroughTemplate() });
  const reportId = created.reportId;
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  try {
    await page.goto(`${BASE}?report=${reportId}`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await openPolicyRow(page, reportId);

    // ---- 1. 真按钮发布（带必填说明 + 示例数据确认）----
    await page.click(`[data-publication-action="publish"][data-report="${reportId}"]`);
    await page.waitForSelector('#publication-form', { timeout: 10000 });
    await page.fill('#publication-form textarea[name="comment"]', '首版发布 walkthrough');
    const samples = page.locator('#publication-form input[name="samples"]');
    if (await samples.count()) await samples.check();
    await page.click('button[form="publication-form"]');
    const pubs = await waitFor(async () => {
      const list = await api(`/api/reports/${reportId}/publications`);
      return list.publications && list.publications.length === 1 &&
        list.publications[0].active && list.publications[0].enabled
        ? list.publications[0] : null;
    }, 15000);
    record('E: 真按钮发布 → 服务端快照 active+enabled',
      pubs.publicationId && pubs.designVersion === 1 && pubs.sampleMode === true,
      `pub=${pubs.publicationId} v${pubs.designVersion} sample=${pubs.sampleMode}`);
    const rowTextAfterPublish = await waitFor(async () => {
      const t = await page.locator(
        `[data-publication-action="publish"][data-report="${reportId}"]`).evaluate(
        (b) => b.closest('tr')?.innerText || '').catch(() => '');
      return t.includes('已发布') && t.includes('启用') ? t : null;
    }, 15000).catch(() => '');
    record('E: 发布后行内状态读回「已发布/启用」',
      rowTextAfterPublish.includes('已发布') && rowTextAfterPublish.includes('启用'),
      rowTextAfterPublish.slice(0, 80).replace(/\s+/g, ' '));

    // ---- 2. 真按钮手动运行（更多操作菜单）----
    const runBtn = await moreAction(page, reportId, 'run');
    await runBtn.click();
    await page.waitForSelector('[data-publication-action="confirm"]', { timeout: 10000 });
    await page.click('[data-publication-action="confirm"]');
    const runs = await waitFor(async () => {
      const r = await api(`/api/reports/${reportId}/simulation-runs`);
      return r.runs && r.runs.length >= 1 && r.runs[0].status &&
        r.runs[0].status !== 'running' ? r.runs : null;
    }, 30000);
    record('E: 真按钮手动运行 → 服务端运行记录终态',
      ['completed', 'completed_with_failures', 'failed'].includes(runs[0].status)
      && !!runs[0].snapshot_id,
      `run=${runs[0].run_id} status=${runs[0].status}`);
    // 运行结果带演示标识（未绑定槽位使用模拟供数），且运行绑定发布快照版本
    const runDetail = await api(`/api/reports/${reportId}/simulation-runs/${runs[0].run_id}`);
    const resultText = JSON.stringify(runDetail.result || runDetail);
    const pub = runDetail.publication || {};
    const runDesignVersion = pub.designVersion ?? pub.design_version;
    record('E: 运行结果含演示标识（demo/simulated）',
      resultText.includes('"demo"') || resultText.includes('simulated') || resultText.includes('演示'),
      `bytes=${resultText.length}`);
    record('E: 运行固定在发布快照（设计 v1）', runDesignVersion === 1,
      `designVersion=${runDesignVersion}`);

    // ---- 3. 真按钮停用执行 → 再启用 ----
    const toggleBtn = await moreAction(page, reportId, 'toggle');
    await toggleBtn.click();
    await page.waitForSelector('[data-publication-action="confirm"]', { timeout: 10000 });
    await page.click('[data-publication-action="confirm"]');
    const disabled = await waitFor(async () => {
      const list = await api(`/api/reports/${reportId}/publications`);
      const act = (list.publications || []).find((p) => p.active);
      return act && act.enabled === false ? act : null;
    }, 15000);
    record('E: 真按钮停用执行 → 服务端 enabled=false', !!disabled, `enabled=false`);
    const runBtnAfter = await (await moreAction(page, reportId, 'run')).isDisabled().catch(() => null);
    record('E: 停用后「手动运行」按钮禁用', runBtnAfter === true, `disabled=${runBtnAfter}`);
    const toggleBtn2 = await moreAction(page, reportId, 'toggle');
    await toggleBtn2.click();
    await page.waitForSelector('[data-publication-action="confirm"]', { timeout: 10000 });
    await page.click('[data-publication-action="confirm"]');
    await waitFor(async () => {
      const list = await api(`/api/reports/${reportId}/publications`);
      const act = (list.publications || []).find((p) => p.active);
      return act && act.enabled === true;
    }, 15000);
    record('E: 真按钮再启用 → 服务端 enabled=true', true, '');

    // ---- 4. 刷新页面 → 服务端状态读回（发布/运行均可见）----
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await openPolicyRow(page, reportId);
    const rowText = await page.locator(
      `[data-publication-action="publish"][data-report="${reportId}"]`).evaluate(
      (b) => b.closest('tr')?.innerText || '');
    record('E: 刷新后发布状态读回「已发布/启用」',
      rowText.includes('已发布') && rowText.includes('启用'), rowText.slice(0, 80).replace(/\s+/g, ' '));
    await page.click('[data-nav="runs"]');
    await waitFor(async () => page.evaluate(
      (name) => document.body.innerText.includes('手动（模拟）') &&
                document.body.innerText.includes(name), '发布walkthrough'), 15000);
    const runRow = await page.evaluate(() => {
      const t = document.body.innerText;
      const m = t.match(/run-[a-z0-9]+/);
      return { runId: m && m[0], hasManual: t.includes('手动（模拟）') };
    });
    record('E: 刷新后执行记录页读回服务端运行（手动（模拟））',
      runRow.hasManual && !!runRow.runId && runRow.runId === runs[0].run_id,
      `runRow=${JSON.stringify(runRow)}`);

    // ---- 5. 真按钮历史恢复（设计历史 → 恢复为新草稿）----
    await page.click('[data-nav="policy"]');
    await page.click(`[data-publication-action="history"][data-report="${reportId}"]`);
    await page.waitForSelector('[data-publication-action="restore"]', { timeout: 10000 });
    await page.click(`[data-publication-action="restore"][data-version="1"][data-report="${reportId}"]`);
    await page.waitForSelector('[data-publication-action="confirm"]', { timeout: 10000 });
    await page.click('[data-publication-action="confirm"]');
    await waitFor(async () => (await api(`/api/reports/${reportId}`)).version === 2, 15000);
    record('E: 真按钮恢复设计 v1 → 服务端生成新版本 v2',
      (await api(`/api/reports/${reportId}`)).version === 2, 'v2');
    // 快照与运行不受恢复影响
    const pubsAfter = await api(`/api/reports/${reportId}/publications`);
    const runsAfter = await api(`/api/reports/${reportId}/simulation-runs`);
    record('E: 恢复后发布快照与运行证据仍在',
      pubsAfter.publications.length === 1 && runsAfter.runs.length === 1,
      `pubs=${pubsAfter.publications.length} runs=${runsAfter.runs.length}`);
    if (process.env.EVIDENCE_DIR) {
      await page.screenshot({ path: `${process.env.EVIDENCE_DIR}/e-walkthrough-final.png`, fullPage: false });
    }
  } finally {
    await context.close();
    await browser.close();
  }
  const ok = checks.every((c) => c.ok);
  fs.writeFileSync(`${EVIDENCE_DIR}/e-walkthrough-results.json`,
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
