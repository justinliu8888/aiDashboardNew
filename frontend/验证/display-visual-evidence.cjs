// 历史固定夹具的兼容视觉回归；组件 222 正式证据走 component222-browser-probe.cjs。
// 用法: node display-visual-evidence.cjs <base_url> <evidence_dir>
// 输出 results.json {ok, checks:[{name,ok,detail}]}，断言失败退出非零。
// 数字与业务词仅为本驱动夹具样例。
'use strict';
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');
const { readRings, matchesRows, matchesGeometry } = require('./compat-ring-facts.cjs');

const BASE = process.argv[2] || 'http://127.0.0.1:18193/';
const OUT = process.argv[3] || '/tmp/display-visual-evidence';
const checks = [];
function record(name, ok, detail) {
  checks.push({ name, ok, detail: String(detail === undefined ? '' : detail).slice(0, 400) });
  console.log((ok ? 'PASS' : 'FAIL') + '  ' + name + (detail ? '  — ' + detail : ''));
  if (!ok) process.exitCode = 1;
}

// ---- 固定夹具：服务端物化后的带数载荷（与 pytest G0 夹具同一形状）----
const ROWS = [
  { key: 'normal', label: '正常', amount: 74, color: '#CCFF75' },
  { key: 'fault', label: '故障', amount: 13, color: '#FF595E' },
  { key: 'danger', label: '危险', amount: 3, color: '#FFD58A' },
  { key: 'unknown', label: '未知', amount: 5, color: '#D5E5F2' },
  { key: 'forbidden', label: '禁止', amount: 0, color: '#000000' }];
const VISIBLE = ROWS.filter(r => r.amount !== 0); // 图形只读非零项（表格保留全量）
const TOTAL = ROWS.reduce((s, r) => s + r.amount, 0); // 独立期望 95
const source = '固定渲染夹具，非真实模型输出';
const KIND = 'compatibility-fixture';
const CHART = '.custom-item[data-item-id="item-rings"] .chart-example';
const save = (name, facts) => fs.writeFileSync(path.join(OUT, name), JSON.stringify({source, ...facts}, null, 2));

function payloadTemplate() {
  return { title: '展示取证', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [
      { id: 'comp-a', title: '状态概览', type: 'custom',
        layout: { x: 0, y: 0, w: 3, h: 2 },
        payloadFill: { filled: true, payloadVersion: 'visual-evidence', targetId: 'comp-a' },
        custom: { grid: { columns: 2, rows: 2, gap: 6, tracks: ['65%', '35%'],
                          rowTracks: ['auto', '1fr'] },
                  padding: 8, overflow: 'clip',
                  items: [
                    { id: 'item-rings', title: '状态构成', type: 'pie',
                      layout: { x: 0, y: 0, w: 1, h: 2 },
                      options: { animation: false, color: VISIBLE.map(r => r.color), tooltip: { show: true, trigger: 'item',
                                            formatter: '{b}: {c} ({d}%)' },
                                 series: [
                                   { type: 'pie', id: '外环', name: '外环',
                                     radius: ['55%', '80%'], startAngle: 90,
                                     clockwise: true,
                                     data: VISIBLE.map(r => ({ name: r.label, value: r.amount })) },
                                   { type: 'pie', id: '内环', name: '内环',
                                     radius: ['35%', '50%'], startAngle: 90,
                                     clockwise: true,
                                     data: VISIBLE.map(r => ({ name: r.label, value: r.amount })) }] } },
                    { id: 'item-total', title: '总数说明', type: 'text', showTitle: false, showFrame: false, itemPadding: 0,
                      layout: { x: 1, y: 0, w: 1, h: 1 },
                      text: { gap: 6, overflow: 'clip', style: { fontSize: 14 },
                              blocks: [{ id: 'tb-total', format: 'plain',
                                         content: '合计 ' + TOTAL + ' 台', style: {} }] } },
                    { id: 'item-table', title: '明细表', type: 'table', showTitle: false, showFrame: false, itemPadding: 0,
                      layout: { x: 1, y: 1, w: 1, h: 1 },
                      table: { showHeader: false, bordered: true,
                               columns: [
                                 { id: 'c-k', key: 'color', title: '色标', format: 'swatch',
                                   width: 24, align: 'center',
                                   swatch: { size: 6, colorField: 'color', labelField: 'label' } },
                                 { id: 'c-l', key: 'text', title: '名称与数量' }],
                               rows: ROWS.map(r => ({ color: r.color, text: r.label + ' ' + r.amount,
                                                      label: r.label })) } }] } },
      { id: 'comp-b', title: '对照B', type: 'line', layout: { x: 3, y: 0, w: 1, h: 1 },
        options: { xAxis: { type: 'category', data: ['A','B','C'] }, yAxis: { type: 'value' },
                   series: [{ type: 'line', data: [1, 2, 3] }] } }] };
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 960, height: 640 } });
    await page.goto(BASE.replace(/\/?$/, '/') + 'trial-render.html', { waitUntil: 'networkidle' });

    const renderOnce = async (tpl) => await page.evaluate((payload) => {
      return window.TrialRenderPage ? window.TrialRenderPage.render(payload) : null;
    }, { template: tpl, targetId: 'comp-a' });

    let result = await renderOnce(payloadTemplate());
    record('trial 渲染成功', result?.ok === true, JSON.stringify(result?.ok));
    await page.evaluate(() => TrialRenderPage.settle());

    // ---- ① 左右分区 65/35（±2pp）----
    const split = await page.evaluate(() => {
      const grid = document.querySelector('.custom-grid');
      const items = [...document.querySelectorAll('.custom-item')];
      const gw = grid.getBoundingClientRect().width;
      const left = items.find(i => i.dataset.itemId === 'item-rings').getBoundingClientRect();
      return { gw, lw: left.width, ratio: left.width / gw };
    });
    record('左右分区 65/35 容差',
      Math.abs(split.ratio - 0.65) <= 0.02,
      `left=${split.lw.toFixed(1)}px grid=${split.gw.toFixed(1)}px ratio=${(split.ratio * 100).toFixed(1)}%`);

    // ---- ② 检查实际扇区，而非 getOption() 中未必画出来的配置 ----
    const rings = await page.evaluate(readRings, CHART);
    record('双环同心且同向',
      matchesGeometry(rings, VISIBLE),
      JSON.stringify(rings?.series.map(s => ({id: s.id, first: s.items[0]?.shape}))));
    record('零值项仅保留在表格（图形 4 项）',
      rings?.series.length === 2 && rings.series.every(s => matchesRows(s, VISIBLE)),
      JSON.stringify(rings?.series.map(s => s.items.map(d => [d.name, d.value]))));

    // ---- ③ 色块列 24px 首列 / 6×6 色块 / 文本到表格实测间隔 6±2px ----
    const tableFacts = await page.evaluate(() => {
      const host = document.querySelector('.custom-item[data-item-id="item-table"]');
      const swatches = [...host.querySelectorAll('[data-swatch]')];
      const rows = [...host.querySelectorAll('tbody tr')].map(tr => {
        const [first, text] = tr.cells;
        const dots = [...first.querySelectorAll('[data-swatch]')];
        const dot = dots[0];
        const rect = dot?.getBoundingClientRect();
        return {text: text?.innerText.trim(), firstText: first.innerText.trim(), count: dots.length,
          visible: dot?.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) &&
            dot.contains(document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2)),
          color: dot && getComputedStyle(dot).backgroundColor, width: rect?.width, height: rect?.height,
          colWidth: first.getBoundingClientRect().width,
          borders: [...tr.cells].map(td => {
            const css = getComputedStyle(td);
            return ['Top','Right','Bottom','Left'].map(side => css['border'+side]);
          })};
      });
      const totalBlock = document.querySelector(
        '.custom-item[data-item-id="item-total"] [data-text-block="tb-total"]')
        || document.querySelector(
          '.custom-item[data-item-id="item-total"] .custom-item-content');
      const totalText = totalBlock;
      const totalBox = totalText ? totalText.getBoundingClientRect()
        : (totalBlock ? totalBlock.getBoundingClientRect() : null);
      // 任务书口径：文字内容底边 → 表格首行顶边（tr 边界，非 td 内边距）
      const firstRow = host.querySelector('table tbody tr');
      const tableBox = firstRow ? firstRow.getBoundingClientRect()
        : (swatches[0] ? swatches[0].getBoundingClientRect() : null);
      return {
        swatchCount: swatches.length,
        rows,
        gap: totalBox && tableBox ? tableBox.top - totalBox.bottom : null,
        gapParts: { totalBottom: totalBox && totalBox.bottom, rowTop: tableBox && tableBox.top },
      };
    });
    record('表格色块列 24px/6px 与 6px 实测间隔',
      tableFacts.swatchCount === 5 &&
      tableFacts.rows.every(r => r.count === 1 && Math.abs(r.width - 6) <= 1 &&
        Math.abs(r.height - 6) <= 1 && Math.abs(r.colWidth - 24) <= 1) &&
      tableFacts.gap !== null && Math.abs(tableFacts.gap - 6) <= 2,
      `gap=${tableFacts.gap}`);
    record('表格保留全部 5 行且色块颜色按行对应（无色号文字）',
      tableFacts.rows.length === ROWS.length && tableFacts.rows.every((r,i) => {
        const {label,amount,color} = ROWS[i];
        const rgb = color.slice(1).match(/../g).map(v => parseInt(v,16)).join(', ');
        return r.visible && r.firstText === '' && r.text === `${label} ${amount}` && r.color === `rgb(${rgb})`;
      }), tableFacts.rows.map(r => `${r.text}:${r.color}`).join('; '));
    record('单元格外沿与分隔线 computed style', tableFacts.rows.length === 5 && tableFacts.rows.every(r =>
      r.borders.length === 2 && r.borders.flat().every(b => b === '1px solid rgb(53, 77, 139)')),
      '检查默认边框，不代表已满足半透明参考色');

    // ---- ④ 右侧总数 95 ----
    const totalBlock = page.locator('[data-item-id="item-total"] [data-text-block="tb-total"]');
    const totalText = (await totalBlock.innerText()).trim();
    record('右侧总数为明细合计 95', await totalBlock.isVisible() && totalText === `合计 ${TOTAL} 台`, totalText);

    // ---- ⑤ 悬停显示类别/数量/占比，移开隐藏（真实 tooltip DOM）----
    const readTip = () => page.locator(CHART).evaluate(node => {
      const chart = echarts.getInstanceByDom(node);
      const model = chart.getModel().getComponent('tooltip');
      const tip = model && chart.getViewOfComponentModel(model)?._tooltipContent?.el;
      return tip?.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) ? tip.innerText.trim() : '';
    });
    const hover = {before: await readTip(), shown: '', after: ''};
    const first = rings?.series[0]?.items[0];
    if (first?.visible) {
      const {cx, cy, r, r0, startAngle, endAngle} = first.shape;
      const mid = (startAngle + endAngle) / 2, radius = (r + r0) / 2;
      await page.mouse.move(rings.left + cx + radius * Math.cos(mid), rings.top + cy + radius * Math.sin(mid));
      await page.waitForTimeout(100);
      hover.shown = await readTip();
      await page.mouse.move(1, 1);
      await page.waitForTimeout(550); // 默认 hideDelay 与过渡结束后检查实际 DOM
      hover.after = await readTip();
    }
    const tip = /^正常: 74 \((\d+(?:\.\d+)?)%\)$/.exec(hover.shown);
    record('悬停显示类别数量占比且移开隐藏',
      hover.before === '' && !!tip && Math.abs(Number(tip[1]) - 100 * VISIBLE[0].amount / TOTAL) < .01 &&
      hover.after === '', JSON.stringify(hover));

    // ---- ⑥ 反例：交换内环顺序 → 浏览器事实暴露差异（与期望序列不符）----
    record('截图页面没有图表配置错误', !(await page.locator('body').innerText()).includes('图表配置错误'));
    save('positive-dom.json', {split, rings, tableFacts, totalText, hover});
    await page.screenshot({ path: path.join(OUT, 'positive.png'), fullPage: true });
    const badTpl = payloadTemplate();
    const inner = badTpl.sections[0].custom.items[0].options.series[1];
    inner.data = [...inner.data].reverse();
    result = await renderOnce(badTpl);
    await page.evaluate(() => TrialRenderPage.settle());
    const badFacts = await page.evaluate(readRings, CHART);
    record('反例:交换内环数据被比较器拒绝',
      result?.ok === true && badFacts?.series.length === 2 && matchesRows(badFacts.series[0], VISIBLE) &&
      !matchesRows(badFacts.series[1], VISIBLE) && matchesRows(badFacts.series[1], [...VISIBLE].reverse()),
      JSON.stringify(badFacts?.series.map(s => s.items.map(d => [d.name, d.value]))));

    save('negative-dom.json', {mutation: 'reverse inner ring only', rings: badFacts});
    await page.screenshot({ path: path.join(OUT, 'negative.png'), fullPage: true });
  } finally {
    await browser.close();
  }
  const ok = checks.every(c => c.ok);
  fs.writeFileSync(path.join(OUT, 'results.json'),
    JSON.stringify({ ok, evidenceKind: KIND, checks }, null, 2));
  console.log(JSON.stringify({ ok, total: checks.length, failed: checks.filter(c => !c.ok).length }));
  process.exit(ok ? 0 : 1);
}
main().catch(err => { console.error('FATAL', err.message); process.exit(1); });
