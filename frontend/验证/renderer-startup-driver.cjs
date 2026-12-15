'use strict';
// 仅验证启动/补验/应用，无聊天或模型请求。由 test_render_bootstrap.py 启动隔离服务。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const [base, reportId, phase, evidence] = process.argv.slice(2);

(async () => {
  fs.mkdirSync(evidence, { recursive: true });
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1400, height: 1000 } });
    let chats = 0;
    let applies = 0;
    page.on('request', req => {
      if (req.url().includes('/component/chat')) chats++;
      if (req.method() === 'POST' && req.url().endsWith('/apply')) applies++;
    });
    await page.goto(`${base}/?report=${reportId}`, { waitUntil: 'networkidle' });
    const review = page.locator('[data-assistant-action="review"]');
    await review.waitFor();
    const previewResponse = page.waitForResponse(r =>
      r.request().method() === 'POST' && r.url().endsWith('/preview'));
    await review.click();
    const preview = await (await previewResponse).json();
    const button = page.locator('[data-assistant-action="apply-display"]');
    await button.waitFor();
    if (phase === 'unverified') {
      assert.equal(preview.verification.status, 'skipped');
      assert.equal(await button.isDisabled(), true);
      // 即使绕过 disabled 调用处理器，也不允许发送 Apply。
      await page.evaluate(id => applyDisplayAssistantDraft(id), preview.proposalId);
      assert.equal(applies, 0);
      assert.match(await page.locator('#assistant-review-error').innerText(), /尚未通过渲染验证/);
      const response = await page.request.get(`${base}/api/reports/${reportId}`);
      assert.equal((await response.json()).version, 1);
    } else {
      assert.equal(preview.verification.status, 'rendered');
      assert.equal(preview.verification.verified, true);
      assert.equal(preview.trialReceipt.revalidated, true);
      assert.equal(await button.isEnabled(), true);
      const appliedResponse = page.waitForResponse(r =>
        r.request().method() === 'POST' && r.url().endsWith('/apply'));
      await button.click();
      const response = await appliedResponse;
      assert.equal(response.status(), 200);
      const receipt = await response.json();
      assert.equal(receipt.proposalId, preview.proposalId);
      assert.equal(receipt.proposalRevision, preview.proposalRevision);
      assert.equal(receipt.appliedVersion, 2);
      await page.waitForSelector('#overlay', { state: 'hidden' });
      await page.reload({ waitUntil: 'networkidle' });
      await page.waitForFunction(() => {
        const node = document.querySelector('.paper-component[data-select="comp-a"] .chart-example');
        return node && window.echarts?.getInstanceByDom(node);
      });
      const series = await page.evaluate(() => {
        const node = document.querySelector('.paper-component[data-select="comp-a"] .chart-example');
        return echarts.getInstanceByDom(node).getOption().series[0];
      });
      assert.deepEqual(series.data, [3, 0, 7]);
      assert.equal(series.lineStyle.color, '#ff0000');
      assert.equal(applies, 1);
    }
    assert.equal(chats, 0, '启动/补验不应重新请求模型');
    await page.screenshot({ path: path.join(evidence, `${phase}.png`) });
    console.log(JSON.stringify({ phase, ok: true, applies, modelRequests: chats }));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.stack); process.exitCode = 1; });
