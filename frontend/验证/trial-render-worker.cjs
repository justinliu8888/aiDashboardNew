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
const { performance } = require('node:perf_hooks');
const { chromium } = require('playwright');

const TIMEOUT_MS = Number(process.env.TRIAL_RENDER_WORKER_TIMEOUT_MS || 25000);
let activeStage = null, stageStarted = 0, guard;

function finishStage() {
  if (!activeStage) return;
  fs.writeSync(2, `render-timing:${activeStage}:${Math.floor(performance.now() - stageStarted)}\n`);
  activeStage = null;
}

function markStage(stage) {
  finishStage();
  stageStarted = performance.now();
  activeStage = stage;
  fs.writeSync(2, `render-stage:${stage}\n`);
}

function budget(requested, ceiling) {
  return Number.isSafeInteger(requested) && requested > 0 ? Math.min(requested, ceiling) : ceiling;
}

function armGuard(ms) {
  clearTimeout(guard);
  guard = setTimeout(() => {
    finishStage();
    fs.writeSync(2, 'render-error:TimeoutError\n');
    // Playwright's exit handler force-cleans its own browser process group.
    process.exit(3);
  }, ms);
  guard.unref();
}

process.on('SIGTERM', () => {
  finishStage();
  process.exit(143);
});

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
  const totalBudget = budget(input.budgetMs, TIMEOUT_MS);
  armGuard(totalBudget);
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
  let browser = null, context = null, primaryError = false;
  try {
    markStage('launch');
    // The channel launch resolves and checks the installed Chrome executable.
    browser = await chromium.launch({ channel: 'chrome', headless: true,
      timeout: budget(input.launchBudgetMs, totalBudget), handleSIGTERM: false });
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
    const response = await page.goto(input.pageUrl, { waitUntil: 'load', timeout: 15000 });
    if (input.probe === true) {
      if (!response?.ok() || !await page.evaluate(() => {
        const api = window.TrialRenderPage;
        return ['render', 'settle', 'collect'].every((name) => typeof api?.[name] === 'function');
      })) throw new Error('Trial render page is not ready');
      return { ...base, status: 'ok', stage: 'ok', probe: { browserReady: true, httpStatus: response.status() } };
    }
    markStage('render');
    const rendered = await page.evaluate((payload) => window.TrialRenderPage.render(payload), input.payload);
    if (!rendered || rendered.ok === false && rendered.stage === 'infra' && rendered.reason === 'BAD_PAYLOAD') {
      return { ...base, status: 'failed', stage: 'infra', reason: (rendered && rendered.reason) || 'RENDER_FAILED' };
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
    return {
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
    };
  } catch (err) {
    primaryError = true;
    fs.writeSync(2, `render-failure-stage:${activeStage}\n`);
    throw err;
  } finally {
    markStage('cleanup');
    try {
      try { if (context) await context.close(); }
      finally { if (browser) await browser.close(); }
    } catch (err) {
      if (!primaryError) throw err;
    } finally {
      finishStage();
    }
  }
}

function cssEscape(value) {
  return value.replace(/[^a-zA-Z0-9_-]/g, (c) => '\\' + c);
}

armGuard(TIMEOUT_MS);
main().then((result) => {
  clearTimeout(guard);
  process.stdout.write(JSON.stringify(result));
}).catch((err) => {
  finishStage();
  const type = ['TimeoutError', 'SyntaxError', 'RangeError', 'TypeError'].includes(err?.name) ? err.name : 'Error';
  fs.writeSync(2, `render-error:${type}\n`);
  process.exit(type === 'TimeoutError' ? 3 : 1);
});
