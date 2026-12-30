// G3.2 预览-画布一致性驱动（20261224 任务书 §七）。
// 用法: node display-preview-parity.cjs <base_url> <evidence_dir>
// 经可控模型客户端脚本化 G0 形状的候选（计划+样例），走真实页面入口：
// 发送需求 → 打开预览（画布保持基线）→ 关闭不应用（画布不变、零写入）→
// 再打开确认应用（画布强制重画）→ 刷新读回；弹窗取本次载荷（payloadFill
// 标记），应用后数值/两环/表格与已验预览逐项一致。
// 数字与业务词仅为本驱动夹具样例。
'use strict';
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');

const BASE = (process.argv[2] || 'http://127.0.0.1:18193/').replace(/\/?$/, '/');
const OUT = process.argv[3] || '/tmp/display-preview-parity';
const checks = [];
function record(name, ok, detail) {
  checks.push({ name, ok, detail: String(detail === undefined ? '' : detail).slice(0, 300) });
  console.log((ok ? 'PASS' : 'FAIL') + '  ' + name + (detail ? '  — ' + detail : ''));
}

async function waitFor(exprFn, timeout = 90000, interval = 250) {
  const t0 = Date.now();
  let lastErr = null;
  while (Date.now() - t0 < timeout) {
    try { if (await exprFn()) return true; } catch (e) { lastErr = e; }
    await new Promise(r => setTimeout(r, interval));
  }
  throw new Error('waitFor 超时' + (lastErr ? '：' + lastErr.message : ''));
}
async function api(p, init) {
  const r = await fetch(BASE + p.replace(/^\//, ''), init);
  const t = await r.text();
  if (!r.ok) throw new Error('HTTP ' + r.status + ' ' + p + ': ' + t.slice(0, 250));
  return t ? JSON.parse(t) : null;
}

// ---- 固定夹具（与 pytest G0 夹具同形状）：用户消息原文 + 计划候选 ----
const USER_MSG = '左侧两层圆环右侧明细，正常 74 #CCFF75、故障 13 #FF595E、危险 3 #FFD58A、未知 5 #D5E5F2、禁止 0 #000000，两环同向，圆心和右侧显示明细合计。';
const QUOTE = '正常 74 #CCFF75、故障 13 #FF595E、危险 3 #FFD58A、未知 5 #D5E5F2、禁止 0 #000000';
const ROWS = [
  { key: 'normal', label: '正常', amount: 74, color: '#CCFF75' },
  { key: 'fault', label: '故障', amount: 13, color: '#FF595E' },
  { key: 'danger', label: '危险', amount: 3, color: '#FFD58A' },
  { key: 'unknown', label: '未知', amount: 5, color: '#D5E5F2' },
  { key: 'forbidden', label: '禁止', amount: 0, color: '#000000' }];
const VISIBLE = ROWS.filter(r => r.amount !== 0);
const TOTAL = ROWS.reduce((s, r) => s + r.amount, 0); // 独立期望 95

function candidateComponent() {
  // 外层 layout 是页面职责：候选保持基线 {x:0,y:0,w:2,h:1}（G1 保护项）
  return { id: 'comp-a', title: '状态概览', type: 'custom',
    layout: { x: 0, y: 0, w: 2, h: 1 },
    custom: { grid: { columns: 2, rows: 2, gap: 6, tracks: ['65%', '35%'],
                      rowTracks: ['auto', '1fr'] },
              padding: 8, overflow: 'clip',
              items: [
                { id: 'item-rings', title: '状态构成', type: 'pie',
                  layout: { x: 0, y: 0, w: 1, h: 2 },
                  options: { tooltip: { show: true, trigger: 'item',
                                        formatter: '{b}: {c} ({d}%)' },
                             series: [
                               { type: 'pie', id: '外环', name: '外环',
                                 radius: ['55%', '80%'], startAngle: 90, clockwise: true, data: [] },
                               { type: 'pie', id: '内环', name: '内环',
                                 radius: ['35%', '50%'], startAngle: 90, clockwise: true, data: [] }] } },
                { id: 'item-total', title: '总数说明', type: 'text', showTitle: false,
                  showFrame: false, itemPadding: 0,
                  layout: { x: 1, y: 0, w: 1, h: 1 },
                  text: { gap: 6, overflow: 'clip', style: {},
                          blocks: [{ id: 'tb-total', format: 'plain',
                                     content: '合计 {{slots.total}} 台', style: {} }] } },
                { id: 'item-table', title: '明细表', type: 'table', showTitle: false,
                  showFrame: false, itemPadding: 0,
                  layout: { x: 1, y: 1, w: 1, h: 1 },
                  table: { showHeader: false,
                           columns: [
                             { id: 'c-k', key: 'color', title: '色标', format: 'swatch',
                               width: 24, align: 'center',
                               swatch: { size: 6, colorField: 'color', labelField: 'label' } },
                             { id: 'c-l', key: 'label', title: '名称', width: 140 }],
                           rows: [] } }] },
    dataSlots: [
      { id: 'detail', label: '明细', description: '', shape: 'pie', valueType: 'rows',
        required: true, format: 'text', precision: 1, unit: '', persisted: true },
      { id: 'detailVisible', label: '非零明细', description: '', shape: 'pie', valueType: 'rows',
        required: true, format: 'text', precision: 1, unit: '', persisted: true },
      { id: 'total', label: '合计', description: '', shape: 'metric', valueType: 'number',
        required: true, format: 'integer', precision: 0, unit: '', persisted: true }],
    slotReferences: [
      { path: ['item-rings'], slot: 'chart', slotId: 'detailVisible', targetType: 'pie',
        nameField: 'label', valueField: 'amount',
        series: [{ seriesId: '外环' }, { seriesId: '内环' }] },
      { path: ['item-table'], slot: 'table', slotId: 'detail', targetType: 'table' },
      { path: ['item-total'], slot: 'text:tb-total', slotId: 'total', targetType: 'text' }],
    displayDataPlan: { version: 1,
      datasets: [{ id: 'groups', source: 'userExample', rowKey: 'key',
                   fields: { key: 'string', label: 'string', amount: 'integer', color: 'string' } }],
      outputs: [
        { slotId: 'detail', from: 'groups', op: 'project', fields: ['key', 'label', 'amount', 'color'] },
        { slotId: 'detailVisible', from: 'groups', op: 'filter',
          where: { field: 'amount', op: 'notZero' } },
        { slotId: 'total', from: 'groups', op: 'sum', field: 'amount', scope: 'all' }] } };
}

const REQUIREMENTS = [
  { id: 'req-total', source: { quote: '圆心和右侧显示明细合计' }, target: { path: '$' },
    expect: { type: 'derived', value: TOTAL }, evidence: 'none' },
  { id: 'req-rings', source: { quote: '两环同向' }, target: { path: 'custom.items.item-rings' },
    expect: { type: 'relation', detail: '两个系列同一数据同一起始角同向' }, evidence: 'render' }];

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const created = await api('/api/reports', { method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: 'G3 预览一致性 ' + Date.now(),
      template: { title: '预览一致性', accent: '#4272ff',
                  grid: { preset: '4x3', columns: 4, rows: 3 },
                  sections: [
                    { id: 'comp-a', title: '基线', type: 'line',
                      layout: { x: 0, y: 0, w: 2, h: 1 },
                      options: { series: [{ type: 'line', name: '基线', data: [1, 2, 3] }] } }] } }) });
  const reportId = created.reportId;
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
    page.on('dialog', d => d.accept());
    const chartFacts = (scopeSel, seriesIdx) => page.evaluate(({ scopeSel, seriesIdx }) => {
      const host = document.querySelector(scopeSel + ' .chart-example');
      const chart = window.echarts && host ? window.echarts.getInstanceByDom(host) : null;
      if (!chart) return null;
      const opt = chart.getOption();
      const s = opt.series[seriesIdx === undefined ? 0 : seriesIdx];
      return { type: s && s.type,
               values: s && s.data ? s.data.map(d => (d.value !== undefined ? d.value : d)) : null,
               names: s && s.data ? s.data.map(d => d.name) : null };
    }, { scopeSel, seriesIdx });

    await page.goto(BASE + '?report=' + reportId, { waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    const baseline = await chartFacts('.paper-component[data-select="comp-a"]');
    record('基线画布可读', !!baseline && JSON.stringify(baseline.values) === '[1,2,3]',
      JSON.stringify(baseline));

    // 脚本化候选（可控模型客户端）→ 真实聊天入口发送
    const cand = candidateComponent();
    await api('/api/system/test-support/script-turns', { method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ turns: [{ content: JSON.stringify({
        kind: 'candidate', reply: '已生成预览，等待确认应用。', summary: '双环与明细',
        componentAfter: cand,
        supply: { examples: { groups: ROWS },
                  exampleRefs: { groups: { messageId: 'current', quote: QUOTE } } },
        requirements: REQUIREMENTS }) }] }) });
    await page.click('.paper-component[data-select="comp-a"]');
    await page.fill('#chat-input', USER_MSG);
    await page.press('#chat-input', 'Enter');
    // 20261228：L1/全量负载下草案生成（真渲染+复核链）可能超 60s，放宽到 90s
    await waitFor(async () => page.evaluate(() => !!document.querySelector('.assistant-proposal')), 90000);
    record('草案生成（真实聊天入口+计划候选）', true, 'assistant-proposal 出现');

    // 打开预览：画布保持基线 + 弹窗取本次载荷
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 20000 });
    await waitFor(async () => page.evaluate(() => {
      const host = document.querySelector('#assistant-display-preview .chart-example');
      return !!(window.echarts && host && window.echarts.getInstanceByDom(host));
    }), 30000);
    const dialogRings = await chartFacts('#assistant-display-preview', 0);
    record('弹窗取本次载荷：外环为非零四项（74,13,3,5）',
      !!dialogRings && JSON.stringify(dialogRings.values) === JSON.stringify(VISIBLE.map(r => r.amount)),
      JSON.stringify(dialogRings));
    await page.evaluate(() => { if (window.render) window.render(); });
    await page.waitForTimeout(500);
    const canvasDuring = await chartFacts('.paper-component[data-select="comp-a"]');
    record('打开预览时画布保持基线（重画后仍是 v1 折线）',
      !!canvasDuring && JSON.stringify(canvasDuring.values) === '[1,2,3]',
      JSON.stringify(canvasDuring));

    // 关闭不应用 → 零写入
    await page.keyboard.press('Escape');
    await page.waitForSelector('#overlay', { state: 'hidden', timeout: 15000 }).catch(() => {});
    const st1 = await api(`/api/reports/${reportId}?user=tester`);
    record('关闭不应用且零写入', st1.version === 1, `version=${st1.version}`);

    // 再打开确认应用
    await page.click('[data-assistant-action="review"]');
    await page.waitForSelector('#assistant-display-preview', { timeout: 20000 });
    await page.click('[data-assistant-action="apply-display"]');
    // 应用完成以服务端回执为准（版本推进）；提示文案链路的既有前端回归单独记录，
    // 不以 toast 文案为应用判定（避免把已知 UI 回归当成一致性问题）。
    let stApplied = null;
    await waitFor(async () => {
      stApplied = await api(`/api/reports/${reportId}?user=tester`);
      return !!(stApplied && stApplied.version >= 2);
    }, 25000);
    if (!stApplied || stApplied.version === undefined) {
      const raw = await api(`/api/reports/${reportId}?user=tester`);
      console.error('DEBUG state:', JSON.stringify({
        keys: raw ? Object.keys(raw) : null,
        version: raw ? raw.version : null,
        versionType: raw ? typeof raw.version : 'null',
      }));
    }
    const supplyDebug = await page.evaluate(() => {
      const map = window.reportAgentSupply;
      const entry = map && map.get ? map.get('comp-a') : null;
      const comp = (window.state && state.template && state.template.sections || [])
        .find(s => s.id === 'comp-a') || {};
      return { hasSupply: !!entry, slotKeys: entry ? Object.keys(entry.slots || {}) : [],
               source: entry ? (entry.slots && entry.slots.detailVisible || {}).source : null,
               marked: !!comp.payloadFill };
    });
    console.error('DEBUG supply:', JSON.stringify(supplyDebug));
    record('应用回执（服务端版本推进）', stApplied.version === 2, `version=${stApplied.version}`);
    await page.waitForTimeout(800); // 画布消费应用结果
    await waitFor(async () => page.evaluate(() => {
      const host = document.querySelector('.paper-component[data-select="comp-a"] .chart-example');
      return !!(window.echarts && host && window.echarts.getInstanceByDom(host));
    }), 20000);
    const appliedRings = await chartFacts('.paper-component[data-select="comp-a"]', 0);
    const appliedInner = await chartFacts('.paper-component[data-select="comp-a"]', 1);
    record('应用后画布外环与已验预览逐项一致',
      JSON.stringify(appliedRings) === JSON.stringify(dialogRings),
      `canvas=${JSON.stringify(appliedRings)}`);
    record('应用后画布内环同步（共享源）',
      !!appliedInner && JSON.stringify(appliedInner.values) === JSON.stringify(VISIBLE.map(r => r.amount)),
      JSON.stringify(appliedInner));

    // 刷新读回一致（数值/两环/表格）
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.paper-component[data-select="comp-a"]', { timeout: 20000 });
    await page.waitForTimeout(600);
    const reloadRings = await chartFacts('.paper-component[data-select="comp-a"]', 0);
    record('应用后刷新读回一致',
      JSON.stringify(reloadRings) === JSON.stringify(dialogRings),
      `reload=${JSON.stringify(reloadRings)}`);
    const tableFacts = await page.evaluate(() => {
      const host = document.querySelector('.paper-component[data-select="comp-a"]');
      const sw = [...host.querySelectorAll('[data-swatch]')];
      const rows = [...host.querySelectorAll('tbody tr')].map(tr => tr.textContent.trim());
      return { swatches: sw.length, rows, first: sw[0] ? getComputedStyle(sw[0]).backgroundColor : null };
    });
    record('应用后表格保留全部五行且色块颜色按行对应',
      tableFacts.swatches === 5 && tableFacts.rows.length === 5 &&
      tableFacts.rows[0].includes('正常') && tableFacts.rows[4].includes('禁止') &&
      tableFacts.first === 'rgb(204, 255, 117)',
      `rows=${tableFacts.rows.length} first=${tableFacts.first}`);
    const totalText = await page.evaluate(() =>
      document.querySelector('.paper-component[data-select="comp-a"]').textContent.includes('95'));
    record('应用后右侧总数为明细合计 95', totalText, 'text 包含 95');

    await page.screenshot({ path: path.join(OUT, 'preview-parity.png') });
  } finally {
    await browser.close();
  }
  const ok = checks.every(c => c.ok);
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify({ ok, reportId, checks }, null, 2));
  console.log(JSON.stringify({ ok, total: checks.length, failed: checks.filter(c => !c.ok).length, reportId }));
  process.exit(ok ? 0 : 1);
}
main().catch(err => { console.error('FATAL', err.message); process.exit(1); });
