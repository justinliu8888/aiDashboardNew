'use strict';
// 试做渲染 worker（§3.4-2）：stdin 收一份 JSON，stdout 出一份结构化 JSON。
// 输入：{jobId, baseUrl, pageUrl, artifactDir, expectedInputHash, viewport,
//        targetId, payload:{template,targetId}, supplyDigest, rendererVersion}
// 输出：{jobId, status, stage, renderInputHash, target, chartCount,
//        componentCount, charts, targetErrors, otherComponentErrors,
//        infraErrors, resourceFailures, screenshotRef}
// 每次使用独立 browser/context/page，finally 关闭；超时自杀（退出码 3）。
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { chromium } = require('playwright');

const TIMEOUT_MS = Number(process.env.TRIAL_RENDER_WORKER_TIMEOUT_MS || 25000);

function markStage(stage) {
  fs.writeSync(2, `render-stage:${stage}\n`);
}

function readStdin() {
  return new Promise((resolve, reject) => {
    let raw = '';
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (chunk) => { raw += chunk; });
    process.stdin.on('end', () => {
      try { resolve(JSON.parse(raw)); } catch (e) { reject(new Error('stdin 不是合法 JSON：' + e.message)); }
    });
    process.stdin.on('error', reject);
  });
}

// 与服务端 canonical_sha256 同口径：键排序、无空白的 UTF-8 JSON。
function canonicalStringify(value) {
  if (value === null || typeof value !== 'object') return JSON.stringify(value);
  if (Array.isArray(value)) return '[' + value.map(canonicalStringify).join(',') + ']';
  const keys = Object.keys(value).sort();
  return '{' + keys.map((k) => JSON.stringify(k) + ':' + canonicalStringify(value[k])).join(',') + '}';
}

function sha256(text) {
  return crypto.createHash('sha256').update(text, 'utf8').digest('hex');
}

async function main() {
  markStage('input');
  const input = await readStdin();
  const renderInputHash = sha256(canonicalStringify({
    payload: input.payload, targetId: input.targetId,
    rendererVersion: input.rendererVersion, viewport: input.viewport,
    supplyDigest: input.supplyDigest || {},
  }));
  const base = {
    jobId: input.jobId, renderInputHash,
    expectedInputHash: input.expectedInputHash || '',
    hashMatches: !input.expectedInputHash || input.expectedInputHash === renderInputHash,
  };
  const artifactDir = input.artifactDir;
  fs.mkdirSync(artifactDir, { recursive: true });
  markStage('launch');
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  let context = null;
  try {
    markStage('context');
    context = await browser.newContext({
      viewport: input.viewport || { width: 480, height: 270 },
      httpCredentials: process.env.AI_ACCESS_TOKEN ? {
        username: 'demo', password: process.env.AI_ACCESS_TOKEN,
        origin: new URL(input.baseUrl).origin,
      } : undefined,
    });
    const page = await context.newPage();
    const consoleErrors = [];
    page.on('console', (msg) => {
      if (msg.type() === 'error') consoleErrors.push({ kind: 'console-error', message: String(msg.text()).slice(0, 300) });
    });
    const failedUrls = [];
    page.on('requestfailed', (req) => failedUrls.push({ kind: 'request-failed', url: req.url().slice(-160) }));
    if (input.suppressEcharts) {
      // 仅测试注入：拦截 echarts 脚本，验证缺 ECharts 的基础设施错误路径。
      await page.route(/echarts\.min\.js$/, (route) => route.abort());
    }
    markStage('navigate');
    await page.goto(input.pageUrl, { waitUntil: 'load', timeout: 15000 });
    markStage('render');
    const rendered = await page.evaluate((payload) => window.TrialRenderPage.render(payload), input.payload);
    if (!rendered || rendered.ok === false && rendered.stage === 'infra' && rendered.reason === 'BAD_PAYLOAD') {
      output({ ...base, status: 'failed', stage: 'infra', reason: (rendered && rendered.reason) || 'RENDER_FAILED' });
      return;
    }
    markStage('settle');
    await page.evaluate(() => window.TrialRenderPage.settle());
    markStage('collect');
    const evidence = await page.evaluate((targetId) => window.TrialRenderPage.collect(targetId), input.targetId);
    // 截图：目标元素优先，回退整页
    let screenshotRef = '';
    markStage('screenshot');
    try {
      const handle = await page.$(`.paper-component[data-component-id="${cssEscape(String(input.targetId || ''))}"]`);
      const shotPath = path.join(artifactDir, 'target.png');
      if (handle) await handle.screenshot({ path: shotPath });
      else await page.screenshot({ path: shotPath });
      screenshotRef = 'target.png';
    } catch (e) {
      if (e.name === 'TimeoutError') throw e;
      screenshotRef = '';
      evidence.infraErrors = [...(evidence.infraErrors || []), { kind: 'screenshot-failed', message: String(e.message).slice(0, 160) }];
    }
    const infraErrors = [...(evidence.infraErrors || []), ...consoleErrors, ...failedUrls];
    const targetErrors = evidence.targetErrors || [];
    const otherErrors = evidence.otherComponentErrors || [];
    let status = 'ok', stage = 'ok';
    if (!base.hashMatches) { status = 'failed'; stage = 'infra'; }
    else if ((evidence.infraErrors || []).length > 0) { status = 'failed'; stage = 'infra'; }
    else if (!evidence.target || !evidence.target.found) { status = 'failed'; stage = 'config'; }
    else if (targetErrors.length > 0 || !evidence.ok) { status = 'failed'; stage = 'config'; }
    output({
      ...base,
      status, stage,
      reason: status === 'ok' ? undefined
        : (stage === 'infra' ? 'RENDER_INFRA' : 'RENDER_CONFIG'),
      target: evidence.target,
      chartCount: evidence.chartCount || 0,
      componentCount: evidence.componentCount || 0,
      charts: evidence.charts || [],
      targetErrors,
      otherComponentErrors: otherErrors,
      infraErrors,
      resourceFailures: evidence.resourceFailures || [],
      consoleErrors,
      screenshotRef,
      components: evidence.components || {},
    });
  } finally {
    try { if (context) await context.close(); } catch (e) { /* 独立清理 */ }
    try { await browser.close(); } catch (e) { /* 独立清理 */ }
  }
}

function cssEscape(value) {
  return value.replace(/[^a-zA-Z0-9_-]/g, (c) => '\\' + c);
}

function output(result) {
  process.stdout.write(JSON.stringify(result));
  markStage('cleanup');
}

const guard = setTimeout(() => {
  fs.writeSync(2, 'render-error:TimeoutError\n');
  process.exit(3);
}, TIMEOUT_MS);
guard.unref();

main().then(() => process.exit(0)).catch((err) => {
  const type = ['TimeoutError', 'SyntaxError', 'RangeError', 'TypeError'].includes(err?.name) ? err.name : 'Error';
  fs.writeSync(2, `render-error:${type}\n`);
  process.exit(type === 'TimeoutError' ? 3 : 1);
});
