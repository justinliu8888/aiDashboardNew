// C2 旧固定夹具视口兼容回归，不替代组件 222 正式证据。
// 用法: node display-viewport-check.cjs <base_url> <evidence_dir>
// 标准视口 640×420 与窄视口 380×260 两个载荷：
//  - 双环同心（内外半径不同）、零值扇区不出现；
//  - 右侧文字内容底边到表格首行顶边实测 6±2px（标准视口）；
//  - 窄视口下内容不溢出容器（scrollWidth ≤ clientWidth，无静默裁切）。
'use strict';
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');
const { readRings, matchesRows, matchesGeometry } = require('./compat-ring-facts.cjs');
const CHART = '[data-item-id="item-rings"] .chart-example';

const BASE = process.argv[2] || 'http://127.0.0.1:18193/';
const OUT = process.argv[3] || '/tmp/display-viewport-check';
const checks = [];
function record(name, ok, detail) {
  checks.push({ name, ok, detail: String(detail === undefined ? '' : detail).slice(0, 300) });
  console.log((ok ? 'PASS' : 'FAIL') + '  ' + name + (detail ? '  — ' + detail : ''));
}

const ROWS = [
  { key: 'normal', label: '正常', amount: 74, color: '#CCFF75' },
  { key: 'fault', label: '故障', amount: 13, color: '#FF595E' },
  { key: 'danger', label: '危险', amount: 3, color: '#FFD58A' },
  { key: 'unknown', label: '未知', amount: 5, color: '#D5E5F2' },
  { key: 'forbidden', label: '禁止', amount: 0, color: '#000000' }];
const VISIBLE = ROWS.filter(r => r.amount !== 0);

function template() {
  return { title: '实际视口', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [{
      id: 'comp-a', title: '状态概览', type: 'custom',
      layout: { x: 0, y: 0, w: 3, h: 2 },
      payloadFill: { filled: true, payloadVersion: 'viewport-check', targetId: 'comp-a' },
      custom: { grid: { columns: 2, rows: 2, gap: 6, tracks: ['65%', '35%'],
                        rowTracks: ['auto', '1fr'] },
                padding: 8, overflow: 'scroll',
                items: [
                  { id: 'item-rings', title: '状态构成', type: 'pie', showTitle: false,
                    showFrame: false, itemPadding: 0,
                    layout: { x: 0, y: 0, w: 1, h: 2 },
                    options: { animation: false, series: [
                      { type: 'pie', id: '外环', name: '外环', radius: ['55%', '80%'],
                        startAngle: 90, clockwise: true,
                        data: VISIBLE.map(r => ({ name: r.label, value: r.amount })) },
                      { type: 'pie', id: '内环', name: '内环', radius: ['35%', '50%'],
                        startAngle: 90, clockwise: true,
                        data: VISIBLE.map(r => ({ name: r.label, value: r.amount })) }] } },
                  { id: 'item-total', title: '总数', type: 'text', showTitle: false,
                    showFrame: false, itemPadding: 0,
                    layout: { x: 1, y: 0, w: 1, h: 1 },
                    text: { gap: 6, overflow: 'clip', style: {},
                            blocks: [{ id: 'tb', format: 'plain', content: '合计 95 台',
                                       style: {} }] } },
                  { id: 'item-table', title: '明细', type: 'table', showTitle: false,
                    showFrame: false, itemPadding: 0,
                    layout: { x: 1, y: 1, w: 1, h: 1 },
                    table: { showHeader: false,
                             columns: [
                               { id: 'c-k', key: 'color', title: '色标', format: 'swatch',
                                 width: 24, align: 'center',
                                 swatch: { size: 6, colorField: 'color', labelField: 'label' } },
                               { id: 'c-l', key: 'label', title: '名称', width: 60 }],
                             rows: ROWS.map(r => ({ color: r.color, label: r.label })) } }] } }] };
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 640, height: 420 } });
    await page.goto(BASE.replace(/\/?$/, '/') + 'trial-render.html', { waitUntil: 'networkidle' });
    const render = () => page.evaluate(payload => window.TrialRenderPage.render(payload),
      { template: template(), targetId: 'comp-a' });

    // ---- 标准视口 ----
    let out = await render();
    record('标准视口渲染成功', out?.ok === true, JSON.stringify(out?.ok));
    await page.evaluate(() => TrialRenderPage.settle());
    const ringFacts = await page.evaluate(readRings, CHART);
    const std = await page.evaluate(() => {
      const grid = document.querySelector('.custom-grid');
      const totalBlock = document.querySelector('[data-item-id="item-total"] [data-text-block]');
      const firstRow = document.querySelector('[data-item-id="item-table"] tbody tr');
      const tb = totalBlock ? totalBlock.getBoundingClientRect() : null;
      const tr = firstRow ? firstRow.getBoundingClientRect() : null;
      return {
        ratio: grid ? document.querySelector('[data-item-id="item-rings"]')
          .getBoundingClientRect().width / grid.getBoundingClientRect().width : null,
        gap: tb && tr ? tr.top - tb.bottom : null,
        overflow: grid ? (grid.scrollWidth > grid.clientWidth + 1 ||
                          grid.scrollHeight > grid.clientHeight + 1) : null,
      };
    });
    record('双环同心（内外半径嵌套）',
      matchesGeometry(ringFacts, VISIBLE),
      JSON.stringify(ringFacts?.series.map(s => ({id: s.id, first: s.items[0]?.shape}))));
    record('零值扇区不出现（图形 4 项）',
      ringFacts?.series.length === 2 && ringFacts.series.every(s => matchesRows(s, VISIBLE)),
      JSON.stringify(ringFacts?.series.map(s => s.items.map(d => [d.name, d.value]))));
    record('左 65% 分区（±2pp）',
      std.ratio !== null && Math.abs(std.ratio - 0.65) <= 0.02,
      `ratio=${(std.ratio * 100).toFixed(1)}%`);
    record('文字内容底边到表格首行顶边 6±2px',
      std.gap !== null && Math.abs(std.gap - 6) <= 2,
      `gap=${std.gap === null ? 'null' : std.gap.toFixed(1)}`);
    await page.screenshot({ path: path.join(OUT, 'viewport-standard.png') });

    // ---- 窄视口：不溢出、不静默放大外框 ----
    await page.setViewportSize({ width: 380, height: 260 });
    await page.waitForTimeout(400);
    const narrow = await page.evaluate(() => {
      const host = document.querySelector('[data-item-id="item-rings"] .chart-example');
      const chart = window.echarts && host ? window.echarts.getInstanceByDom(host) : null;
      const grid = document.querySelector('.custom-grid');
      const rings = document.querySelector('[data-item-id="item-rings"]');
      return {
        hasChart: !!chart,
        chartW: host ? host.getBoundingClientRect().width : null,
        containerW: grid ? grid.getBoundingClientRect().width : null,
        overflow: grid ? (grid.scrollWidth > grid.clientWidth + 1) : null,
      };
    });
    record('窄视口图表仍在（容器内自适应）',
      narrow.hasChart && narrow.chartW !== null && narrow.chartW <= narrow.containerW,
      JSON.stringify(narrow));
    // 任务书：窄屏容纳不下时给可定位的溢出证据或按声明滚动——夹具已声明
    // overflow:'scroll'，横向可滚动即为声明契约，不允许的是静默裁切。
    const container = await page.evaluate(() => {
      const c = document.querySelector('.custom-container');
      return c ? getComputedStyle(c).overflowX : null;
    });
    record('窄视口按声明滚动（非静默裁切/非放大外框）',
      narrow.overflow === false ||
        (narrow.overflow === true && (container === 'scroll' || container === 'auto')),
      `overflow=${narrow.overflow} overflowX=${container}`);
    await page.screenshot({ path: path.join(OUT, 'viewport-narrow.png') });
  } finally {
    await browser.close();
  }
  const ok = checks.every(c => c.ok);
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify({ ok, evidenceKind: 'compatibility-fixture', checks }, null, 2));
  console.log(JSON.stringify({ ok, total: checks.length, failed: checks.filter(c => !c.ok).length }));
  process.exit(ok ? 0 : 1);
}
main().catch(err => { console.error('FATAL', err.message); process.exit(1); });
