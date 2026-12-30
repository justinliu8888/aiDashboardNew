'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

async function main() {
  const [, , base, out, fixture] = process.argv;
  const cases = JSON.parse(fs.readFileSync(fixture, 'utf8'));
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const evidence = [];
  const errors = [];
  const page = await browser.newPage({ viewport: { width: 960, height: 650 } });
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  page.on('requestfailed', req => errors.push(req.url() + ': ' + req.failure()?.errorText));
  page.on('response', res => { if (res.status() >= 400) errors.push(res.status() + ': ' + res.url()); });
  try {
    await page.goto(new URL('trial-render.html', base).href, { waitUntil: 'networkidle' });
    for (const { payload, rows, total } of cases) {
      const result = await page.evaluate(payload => window.TrialRenderPage.render(payload), payload);
      assert.equal(result.ok, true, JSON.stringify(result));
      await page.evaluate(() => document.fonts.ready.then(() => true));
      const facts = await page.evaluate(() => {
        const host = document.querySelector('[data-item-id="item-rings"] .chart-example');
        const chart = window.echarts.getInstanceByDom(host);
        const canvas = host.querySelector('canvas');
        const series = chart.getOption().series.map((s, i) => {
          const data = chart.getModel().getSeriesByIndex(i).getData();
          return { id: s.id, values: s.data.map((row, j) => [row.name, row.value,
            data.getItemVisual(j, 'style').fill, Boolean(data.getItemGraphicEl(j))]),
          startAngle: s.startAngle, clockwise: s.clockwise };
        });
        const outer = chart.getModel().getSeriesByIndex(0).getData().getItemLayout(0);
        const inner = chart.getModel().getSeriesByIndex(1).getData().getItemLayout(0);
        const center = chart.getZr().storage.getDisplayList(true).filter(element => {
          const rect = element.getBoundingRect().clone();
          rect.applyTransform(element.transform);
          return element.type === 'tspan' && !element.ignore && !element.invisible &&
            typeof element.style.text === 'string' && Math.abs(rect.x + rect.width / 2 - inner.cx) < 5 &&
            Math.abs(rect.y + rect.height / 2 - inner.cy) < 5;
        }).map(element => element.style.text);
        const right = document.querySelector('[data-item-id="item-total"] [data-text-block]');
        const rows = Array.from(document.querySelectorAll('[data-item-id="item-table"] tbody tr'), tr =>
          [tr.cells[1].innerText, Number(tr.cells[2].innerText),
            getComputedStyle(tr.querySelector('[data-swatch]')).backgroundColor]);
        return { series, center, right: right.innerText.trim(), rows, canvas: !!canvas?.offsetWidth,
          concentric: outer.cx === inner.cx && outer.cy === inner.cy && inner.r < outer.r0 };
      });
      const screenshot = `total-${total}.png`;
      await page.screenshot({ path: path.join(out, screenshot) });
      evidence.push({ total, screenshot, ...facts });
      assert.equal(facts.canvas, true);
      assert.deepEqual(facts.center, [String(total)], 'visible ECharts center');
      assert.equal(facts.right, `合计 ${total} 台`);
      assert.equal(facts.concentric, true);
      const expectedRing = rows.filter(row => row.amount !== 0)
        .map(row => [row.label, row.amount, row.color, true]);
      assert.deepEqual(facts.series, ['外环', '内环'].map(id =>
        ({ id, values: expectedRing, startAngle: 90, clockwise: true })));
      assert.deepEqual(facts.rows, rows.map(row => [row.label, row.amount,
        'rgb(' + row.color.slice(1).match(/../g).map(part => parseInt(part, 16)).join(', ') + ')']));
    }
    assert.deepEqual(errors, []);
  } catch (error) {
    await page.screenshot({ path: path.join(out, 'failure.png') });
    throw error;
  } finally {
    fs.writeFileSync(path.join(out, 'results.json'), JSON.stringify({ cases: evidence, errors }, null, 2));
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
