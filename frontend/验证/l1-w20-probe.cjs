// W20 浏览器定向集成探针（被 backend/tests/test_l1_w20_browser.py 子进程调用）。
// 用法：node l1-w20-probe.cjs --base-url <url> --report-id <id> --out-dir <dir>
// 只覆盖 W20：真实打开已登记服务端报表→可见按钮确认锁定→重开（刷新）核对
// 禁编辑→另开草稿→重开核对可编辑。被动记录 /smartReport/design/* 请求
// （不拦截业务 HTTP）；不通过脚本改 state 完成动作（只读轮询等待）。
// 输出：<out-dir>/w20-results.json + 截图。
'use strict';
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');

const argOf = (name, def) => {
  const i = process.argv.indexOf(name);
  return i >= 0 ? process.argv[i + 1] : def;
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const srvLast = (gets, field) => { for (let i = gets.length - 1; i >= 0; i--) {
  if (gets[i] && gets[i].body && gets[i].body[field] !== undefined) return gets[i].body[field]; } return null; };

async function waitFor(page, expr, want, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  let last;
  while (Date.now() < deadline) {
    try {
      last = await page.evaluate(expr);
      if (last === want) return last;
    } catch { /* 页面导航中，继续轮询 */ }
    await sleep(120);
  }
  throw new Error(`等待 ${expr}===${JSON.stringify(want)} 超时（最后值 ${JSON.stringify(last)}）`);
}

(async () => {
  const baseUrl = (argOf('--base-url') || 'http://127.0.0.1:8180').replace(/\/?$/, '/');
  const reportId = argOf('--report-id');
  const outDir = argOf('--out-dir') || '.';
  fs.mkdirSync(outDir, { recursive: true });
  if (!reportId) { console.error('缺 --report-id'); process.exit(2); }

  // 三次复审 §3：被动采集完整网络身份——POST 请求体、HTTP 状态、响应载荷，
  // 以及相应 GET 的真实 version/rowVersion/confirmed/reportId（不从空页面字段推断）。
  const designPosts = [];
  const designGets = [];
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  page.on('request', (req) => {
    const url = req.url();
    if (url.includes('/smartReport/design/confirm')) designPosts.push({ kind: 'confirm', url, method: req.method(),
      body: safeJson(req.postData()) });
    if (url.includes('/smartReport/design/reopen')) designPosts.push({ kind: 'reopen', url, method: req.method(),
      body: safeJson(req.postData()) });
    if (url.match(/\/api\/reports\/[^/]+\?user=/) && !url.includes('/publications') && !url.includes('/simulation-runs')) {
      designGets.push({ url });
    }
  });
  page.on('response', async (resp) => {
    const url = resp.url();
    const hit = designPosts.find((p) => p.url === url && p.status === undefined);
    if (hit) {
      hit.status = resp.status();
      try { hit.response = await resp.json(); } catch { hit.response = null; }
    }
    const g = designGets.find((p) => p.url === url && p.status === undefined);
    if (g) {
      g.status = resp.status();
      try { g.body = await resp.json(); } catch { g.body = null; }
    }
  });
  const safeJson = (text) => { try { return text ? JSON.parse(text) : null; } catch { return text; } };

  const openReport = async () => {
    await page.goto(baseUrl + '#policy', { waitUntil: 'load', timeout: 20000 });
    await waitFor(page, `document.querySelectorAll('[data-action="demo"]').length > 0`, true);
    await page.click(`[data-action="demo"][data-id="${reportId}"]`);
    await waitFor(page, `(function(){ try { return state.activeReportId; } catch(e) { return null; } })()`, reportId);
    await waitFor(page, `(function(){ try { return page; } catch(e) { return ''; } })()`, 'design');
  };

  // 1) 打开服务端报表（未锁定）
  await openReport();
  const before = await page.evaluate(`(function(){ return {version: state.version, confirmed: state.confirmed}; })()`);

  // 2) 确认模板 → 确认并锁定（真实可见按钮，真实 POST）
  await page.click('button[data-action="confirm"]');
  await waitFor(page, `document.querySelector('#overlay') && !document.querySelector('#overlay').hidden`, true);
  await page.click('#modal-actions button[data-action="lock"]');
  try {
    await waitFor(page, `(function(){ try { return state.confirmed; } catch(e) { return null; } })()`, true);
  } catch (e) {
    const toast = await page.evaluate(`(function(){ try { return document.querySelector('#toast').textContent; } catch (err) { return ''; } })()`);
    throw new Error('锁定未完成：toast=' + JSON.stringify(toast) + '；networks=' + JSON.stringify(designPosts).slice(0, 400));
  }
  await page.evaluate(`(function(){ return state.version; })()`);
  const afterLock = { version: srvLast(designGets, 'version'), rowVersion: srvLast(designGets, 'rowVersion'),
    confirmed: srvLast(designGets, 'confirmed'), reportId: srvLast(designGets, 'reportId') };
  await page.screenshot({ path: path.join(outDir, 'w20-after-lock-click.png'), fullPage: false });

  // 3) 刷新重开（状态来自后台 GET）：禁编辑
  await openReport();
  await waitFor(page, `(function(){ try { return state.confirmed; } catch(e) { return null; } })()`, true);
  const lockReopen = await page.evaluate(`(function(){
    const gridBtn = document.querySelector('button[data-action="grid-open"]');
    return { confirmed: state.confirmed, version: state.version,
      gridDisabled: gridBtn ? gridBtn.disabled : null,
      heading: document.querySelector('.workbar h2') ? document.querySelector('.workbar h2').textContent : '' };
  })()`);
  await page.screenshot({ path: path.join(outDir, 'w20-lock-reopen.png'), fullPage: false });

  // 4) 另开草稿（真实可见按钮，真实 POST reopen）
  await page.click('button[data-action="reopen"]');
  await waitFor(page, `(function(){ try { return state.confirmed; } catch(e) { return null; } })()`, false);
  await page.screenshot({ path: path.join(outDir, 'w20-after-reopen-click.png'), fullPage: false });

  // 5) 刷新重开：可编辑
  await openReport();
  await waitFor(page, `(function(){ try { return state.confirmed; } catch(e) { return null; } })()`, false);
  const unlockReopen = await page.evaluate(`(function(){
    const gridBtn = document.querySelector('button[data-action="grid-open"]');
    return { confirmed: state.confirmed, version: state.version,
      gridDisabled: gridBtn ? gridBtn.disabled : null };
  })()`);
  await page.screenshot({ path: path.join(outDir, 'w20-unlock-reopen.png'), fullPage: false });

  await browser.close();
  const confirmNet = designPosts.filter((r) => r.kind === 'confirm');
  const reopenNet = designPosts.filter((r) => r.kind === 'reopen');
  const result = {
    reportId,
    before,
    afterLock,
    lockReopen,
    unlockReopen,
    designRequests: designPosts,
    designGetSnapshots: designGets.filter((g) => g.body).map((g) => ({
      version: g.body.version, rowVersion: g.body.rowVersion,
      confirmed: g.body.confirmed, reportId: g.body.reportId })),
    confirmPostCount: confirmNet.length,
    reopenPostCount: reopenNet.length,
    confirmNetwork: confirmNet.map((r) => ({ url: r.url, status: r.status,
      requestBody: r.body, responseBody: r.response })),
    reopenNetwork: reopenNet.map((r) => ({ url: r.url, status: r.status,
      requestBody: r.body, responseBody: r.response })),
  };
  fs.writeFileSync(path.join(outDir, 'w20-results.json'), JSON.stringify(result, null, 1));
  console.log(JSON.stringify({ ok: true, confirmPostCount: result.confirmPostCount,
    reopenPostCount: result.reopenPostCount }));
})().catch((err) => {
  console.error('W20-PROBE-FAILED: ' + (err && err.message));
  process.exit(1);
});
