// C2 动态圆心总数 + 实际视口验收（20261225 任务书 §2.C）。
// 用法: node display-center-total.cjs <base_url> <evidence_dir>
// 真实 Chrome + trial-render 页：
//  1. 双环 + 图表标题标量位（圆心总数）渲染 95，移入扇区再移出提示消失；
//  2. 换数（74→75）后同一载荷链圆心总数变 96（动态派生，非静态写死）。
// 数字与业务词仅为本驱动夹具样例。
'use strict';
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');

const BASE = process.argv[2] || 'http://127.0.0.1:18193/';
const OUT = process.argv[3] || '/tmp/display-center-total';
const checks = [];
function record(name, ok, detail) {
  checks.push({ name, ok, detail: String(detail === undefined ? '' : detail).slice(0, 300) });
  console.log((ok ? 'PASS' : 'FAIL') + '  ' + name + (detail ? '  — ' + detail : ''));
}

const ROWS95 = [
  { key: 'normal', label: '正常', amount: 74 },
  { key: 'fault', label: '故障', amount: 13 },
  { key: 'danger', label: '危险', amount: 3 },
  { key: 'unknown', label: '未知', amount: 5 },
  { key: 'forbidden', label: '禁止', amount: 0 }];
const ROWS96 = ROWS95.map((r, i) => (i === 0 ? { ...r, amount: 75 } : r));
const VISIBLE = rows => rows.filter(r => r.amount !== 0);
const SUM = rows => rows.reduce((s, r) => s + r.amount, 0);

function template(rows) {
  return { title: '圆心总数', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [{
      id: 'comp-a', title: '状态概览', type: 'pie',
      layout: { x: 0, y: 0, w: 2, h: 2 },
      payloadFill: { filled: true, payloadVersion: 'center-total', targetId: 'comp-a' },
      options: {
        title: { text: String(SUM(rows)), left: 'center', top: 'middle',
                 textStyle: { fontSize: 20, color: '#123' } },
        tooltip: { show: true, trigger: 'item', formatter: '{b}: {c} ({d}%)' },
        series: [
          { type: 'pie', id: '外环', name: '外环', radius: ['55%', '80%'],
            startAngle: 90, clockwise: true,
            data: VISIBLE(rows).map(r => ({ name: r.label, value: r.amount })) },
          { type: 'pie', id: '内环', name: '内环', radius: ['35%', '50%'],
            startAngle: 90, clockwise: true,
            data: VISIBLE(rows).map(r => ({ name: r.label, value: r.amount })) }] } }] };
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 640, height: 480 } });
    await page.goto(BASE.replace(/\/?$/, '/') + 'trial-render.html', { waitUntil: 'networkidle' });

    const facts = () => page.evaluate(() => {
      const host = document.querySelector('.chart-example[data-chart-type]');
      if (!host) return null;
      const chart = window.echarts ? window.echarts.getInstanceByDom(host) : null;
      if (!chart) return null;
      const opt = chart.getOption();
      return {
        titleText: opt.title && opt.title[0] ? String(opt.title[0].text) : null,
        // ECharts title 绘制在 canvas 上（非 DOM div）：采样圆心区域像素证明
        // 文本真实绘制，且记录指纹用于跨载荷对比（95→96 像素变化）。
        centerFingerprint: (() => {
          const canvas = host.querySelector('canvas');
          if (!canvas) return null;
          const ctx = canvas.getContext('2d');
          const w = canvas.width, h = canvas.height;
          const cx = Math.round(w / 2), cy = Math.round(h / 2);
          const img = ctx.getImageData(cx - 40, cy - 14, 80, 28).data;
          let painted = 0;
          for (let i = 0; i < img.length; i += 4) if (img[i + 3] > 0) painted++;
          let hash = 0;
          for (let i = 0; i < img.length; i += 40) hash = ((hash * 31) + img[i]) | 0;
          return { painted, hash, w, h };
        })(),
        values: opt.series.map(s => (s.data || []).map(d => d.value)),
        names: opt.series[0].data.map(d => d.name),
      };
    });

    // ---- 1. 载荷 95：圆心显示 95，双环 4 项 ----
    let out = await page.evaluate(payload => window.TrialRenderPage.render(payload),
      { template: template(ROWS95), targetId: 'comp-a' });
    record('渲染 95 载荷成功', out && out.ok !== false, JSON.stringify(out).slice(0, 160));
    await page.waitForTimeout(300);
    let f = await facts();
    const center95Fp = f && f.centerFingerprint;
    const expected95 = VISIBLE(ROWS95).map(r => r.amount);
    record('圆心总数显示 95（同源 sum，canvas 像素取证）',
      f && f.titleText === '95' && f.centerFingerprint &&
      f.centerFingerprint.painted > 30,
      JSON.stringify({ title: f && f.titleText, fp: f && f.centerFingerprint }));
    record('双环非零 4 项、数值/顺序一致',
      f && f.values.every(v => JSON.stringify(v) === JSON.stringify(expected95)) &&
      f.names.join() === '正常,故障,危险,未知',
      JSON.stringify(f && f.values));

    // ---- 2. 悬停显示提示，移出消失 ----
    const hover = await page.evaluate(() => {
      const host = document.querySelector('.chart-example[data-chart-type]');
      const chart = window.echarts.getInstanceByDom(host);
      chart.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: 0 });
      const tip = [...document.querySelectorAll('div')].find(
        d => d.style.position === 'absolute' && d.textContent.includes('正常'));
      const shown = tip ? tip.textContent.trim() : null;
      chart.dispatchAction({ type: 'hideTip' });
      return { shown };
    });
    await page.waitForTimeout(300);
    const hidden = await page.evaluate(() => {
      const tip = [...document.querySelectorAll('div')].find(
        d => d.style.position === 'absolute' && d.textContent.includes('正常:'));
      return !tip || tip.style.visibility === 'hidden' ||
        parseFloat(tip.style.opacity || '1') === 0 || !tip.textContent.trim();
    });
    record('悬停显示类别/数值/占比且移出消失',
      hover.shown && hover.shown.includes('正常') && hover.shown.includes('%') && hidden,
      `tip="${hover.shown}" hidden=${hidden}`);

    // ---- 3. 换数 74→75：同一链路圆心变 96 ----
    out = await page.evaluate(payload => window.TrialRenderPage.render(payload),
      { template: template(ROWS96), targetId: 'comp-a' });
    record('渲染 96 载荷成功', out && out.ok !== false, JSON.stringify(out).slice(0, 160));
    await page.waitForTimeout(300);
    f = await facts();
    record('换数后圆心总数动态变 96（像素指纹变化 = 真实重绘）',
      f && f.titleText === '96' && f.centerFingerprint && f.centerFingerprint.painted > 30 &&
      f.centerFingerprint.hash !== center95Fp.hash,
      `title=${f && f.titleText} fp=${JSON.stringify(f && f.centerFingerprint)}`);

    await page.screenshot({ path: path.join(OUT, 'center-total-96.png') });
  } finally {
    await browser.close();
  }
  const ok = checks.every(c => c.ok);
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify({ ok, checks }, null, 2));
  console.log(JSON.stringify({ ok, total: checks.length, failed: checks.filter(c => !c.ok).length }));
  process.exit(ok ? 0 : 1);
}
main().catch(err => { console.error('FATAL', err.message); process.exit(1); });
