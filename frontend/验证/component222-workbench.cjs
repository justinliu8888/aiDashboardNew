'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const [input, output] = process.argv.slice(2);
const { baseUrl, reportId, targetId, proposalId, version, revision, view, checkApply } = JSON.parse(fs.readFileSync(input));

async function main() {
  const base = new URL(baseUrl);
  assert.equal(base.protocol, 'http:');
  assert.equal(base.hostname, '127.0.0.1');
  const browser = await chromium.launch({ channel: 'chrome', headless: true, timeout: 15000 });
  let page;
  const errors = [], previews = [], observations = [];
  const total = String(view.rows.reduce((sum, row) => sum + row.value, 0));
  try {
    page = await browser.newPage({ viewport: { width: 1600, height: 1000 }, deviceScaleFactor: 1 });
    page.setDefaultTimeout(12000);
    page.on('pageerror', err => errors.push(err.message));
    page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()); });
    page.on('response', res => { if (res.status() >= 400) errors.push(`${res.status()} ${res.url()}`); });
    page.on('requestfailed', req => {
      if (new URL(req.url()).origin === base.origin) errors.push(`${req.failure()?.errorText} ${req.url()}`);
    });
    await page.route('**/*', route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort());
    const entry = page.locator(`[data-action="demo"][data-id="${reportId}"]`);
    const component = page.locator(`.component-choice[data-select="${targetId}"]`);
    const card = page.locator('.assistant-proposal').filter({ has: page.locator('[data-assistant-action="review"]') });
    const modal = page.locator('#assistant-display-preview');
    const endpoint = `/api/reports/${reportId}/component/proposals/${proposalId}/preview`;
    async function select() {
      await component.click();
      await card.waitFor();
      assert.equal(await card.count(), 1);
    }
    const canvas = page.locator(`.paper-component[data-select="${targetId}"]`).filter({
      has: page.locator('[data-item-id="rings"]'),
    });
    async function currentVersion() {
      const response = await page.request.get(new URL(`/api/reports/${reportId}`, base).href);
      assert(response.ok());
      return (await response.json()).version;
    }
    async function display(root) {
      const side = root.getByText(`设备总数：${total}`, { exact: true });
      await side.waitFor();
      const chart = root.locator(`[data-item-id="${view.chartPath.at(-1)}"] .chart-example`);
      await chart.locator('canvas').first().waitFor();
      const facts = await chart.evaluate(node => {
        const chart = echarts.getInstanceByDom(node);
        return {
          rings: chart.getModel().getSeries().map(series => {
            const data = series.getData();
            return Array.from({length: data.count()}, (_, i) => [data.getName(i), data.get('value', i)]);
          }),
          center: chart.getOption().title[0].text,
        };
      });
      const rings = view.rows.filter(row => row.value > 0).map(row => [row.label, row.value]);
      assert.deepEqual(facts.rings, [rings, rings]);
      assert.equal(String(facts.center), total);
      const rows = (await root.locator('.data-table tbody tr').allTextContents()).map(row => row.trim());
      assert.deepEqual(rows, view.rows.map(row => `${row.label}：${row.value}`));
      if (checkApply) {
        assert.equal(await root.locator('.data-table thead').count(), 0);
        const tableFits = await root.locator('.configured-table').evaluate(box =>
          box.scrollHeight <= box.clientHeight && box.scrollWidth <= box.clientWidth);
        assert(tableFits, 'The stat table should show its complete frame without scrolling');
        const swatches = await root.locator('[data-swatch]').evaluateAll(nodes => nodes.map(node =>
          '#' + getComputedStyle(node).backgroundColor.match(/\d+/g).slice(0, 3)
            .map(n => Number(n).toString(16).padStart(2, '0')).join('').toUpperCase()));
        assert.deepEqual(swatches, view.rows.map(row => row.color));
      }
      return { chart, facts: { ...facts, rows, side: await side.innerText() } };
    }
    async function hoverRings(chart, name) {
      const tip = () => chart.evaluate(node => {
        const ec = echarts.getInstanceByDom(node);
        const el = ec.getViewOfComponentModel(ec.getModel().getComponent('tooltip'))?._tooltipContent?.el;
        return el?.isConnected && el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) ? el.innerText.trim() : '';
      });
      const hover = [];
      await page.mouse.move(1, 1);
      await expectTip('');
      async function expectTip(expected) {
        let actual;
        for (let i = 0; i < 30; i++) {
          actual = await tip();
          if (actual === expected) return;
          await page.waitForTimeout(50);
        }
        assert.equal(actual, expected);
      }
      const points = await chart.evaluate(node => echarts.getInstanceByDom(node).getModel().getSeries().map(series => {
        const data = series.getData();
        return Array.from({length: data.count()}, (_, i) => {
          const shape = data.getItemGraphicEl(i).shape;
          const angle = (shape.startAngle + shape.endAngle) / 2;
          const radius = (shape.r + shape.r0) / 2;
          return {name: data.getName(i), value: data.get('value', i), percent: series.getDataParams(i).percent,
            x: shape.cx + radius * Math.cos(angle), y: shape.cy + radius * Math.sin(angle)};
        });
      }));
      const box = await chart.boundingBox();
      for (const [series, slices] of points.entries()) for (const slice of slices) {
        assert(Math.abs(slice.percent - 100 * slice.value / Number(total)) <= 0.01);
        await page.mouse.move(box.x + slice.x, box.y + slice.y);
        const text = `${slice.name}：${slice.value}（${slice.percent}%）`;
        await expectTip(text);
        if (slice === slices[0]) await page.screenshot({path: path.join(output, `${name}-hover-${series}.png`)});
        await page.mouse.move(1, 1);
        await expectTip('');
        hover.push({series, text, cleared: true});
      }
      await page.screenshot({path: path.join(output, `${name}-mouse-out.png`)});
      return hover;
    }
    async function preview(name, keepOpen = false) {
      const [response] = await Promise.all([
        page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === endpoint),
        card.locator('[data-assistant-action="review"]').click(),
      ]);
      assert(response.ok(), `preview HTTP ${response.status()}`);
      const request = {method: response.request().method(), path: new URL(response.url()).pathname,
        proposalRevision: response.request().postDataJSON().proposalRevision, status: response.status()};
      assert.equal(request.proposalRevision, revision);
      const result = await response.json();
      assert.deepEqual([result.proposalId, result.proposalRevision, result.targetId, result.baseVersion, result.status],
        [proposalId, revision, targetId, version, 'WAITING_CONFIRMATION']);
      assert.equal(result.verification.status, 'rendered');
      assert.equal(result.verification.verified, true);
      if (checkApply) {
        assert.equal(await currentVersion(), version);
        assert.equal(result.supply.results.total.value, Number(total));
        assert.deepEqual(result.supply.results.detail.rows, view.rows.map(row =>
          ({status: row.label, units: row.value, tint: row.color})));
        if (previews.length) {
          assert.deepEqual(result.supply, previews[0].supply);
          assert.deepEqual(result.componentAfter, previews[0].componentAfter);
        }
      }
      previews.push(result);
      const {chart, facts} = await display(modal);
      await chart.scrollIntoViewIfNeeded();
      await chart.locator('xpath=ancestor::*[contains(concat(" ", normalize-space(@class), " "), " paper-component ")][1]')
        .screenshot({ path: path.join(output, `${name}-target.png`) });
      await page.locator('.assistant-review-dialog').screenshot({ path: path.join(output, `${name}.png`) });
      observations.push({ name, request, ...facts,
        ...(checkApply && name === 'opened' ? { hover: await hoverRings(chart, name) } : {}) });
      if (keepOpen) return;
      await page.locator('.assistant-review-dialog [data-action="close"]').filter({ hasText: '取消' }).click();
      await modal.waitFor({ state: 'hidden' });
    }
    await page.goto(new URL('#policy', base).href);
    await entry.click();
    await select();
    await preview('opened');
    await preview('reopened');
    await page.reload();
    await select();
    await preview('refreshed', checkApply);
    if (checkApply) {
      const [response] = await Promise.all([
        page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === endpoint.replace(/preview$/, 'apply')),
        page.locator('[data-assistant-action="apply-display"]').click(),
      ]);
      assert(response.ok(), `apply HTTP ${response.status()}`);
      const body = response.request().postDataJSON();
      assert.equal(body.proposalRevision, revision);
      assert.equal(body.baseVersion, version);
      const receipt = await response.json();
      assert.deepEqual([receipt.proposalId, receipt.proposalRevision, receipt.targetId, receipt.baseVersion,
        receipt.appliedVersion, receipt.changed], [proposalId, revision, targetId, version, version + 1, true]);
      await modal.waitFor({state: 'hidden'});
      const applied = await display(canvas);
      assert.deepEqual(applied.facts, (await displayAfterReload()).facts);
      assert.equal(await currentVersion(), version + 1);
      observations.push({name: 'applied', receipt, ...applied.facts});
    }
    async function displayAfterReload() {
      await canvas.screenshot({path: path.join(output, 'applied-target.png')});
      await page.reload();
      const result = await display(canvas);
      await canvas.screenshot({path: path.join(output, 'applied-reloaded-target.png')});
      return result;
    }
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(output, 'workbench-previews.json'), JSON.stringify(previews, null, 2));
    fs.writeFileSync(path.join(output, 'workbench-observations.json'), JSON.stringify({chrome: browser.version(), observations, errors}, null, 2));
  } catch (err) {
    if (page) await page.screenshot({path: path.join(output, 'workbench-failure.png'), timeout: 5000}).catch(() => {});
    fs.writeFileSync(path.join(output, 'workbench-errors.json'), JSON.stringify({errors, message: err.message, previews, observations}, null, 2));
    throw err;
  } finally {
    await browser.close();
  }
}

main().catch(err => { console.error(err); process.exitCode = 1; });
