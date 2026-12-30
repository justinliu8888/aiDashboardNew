// G4 组件线程切换 · 真实浏览器专项（20261223）。
// 自启隔离 FastAPI（AGENT_IMPL=fake + REPORT_TEST_SUPPORT=1 + 独立 DB/日志/渲染目录
// + 空闲 loopback 端口），结束清理；不使用 8182/云端库。
// 从新版后台运行：node frontend/验证/component-thread-switch.cjs --case combined-repair-thread --out-dir <out>
// 输出：<out>/thread-results.json + 截图；失败退出 1，后续独立断言仍会执行。
'use strict';
const fs = require('fs');
const path = require('path');
const { spawn } = require('child_process');
const http = require('http');
const { chromium } = require('playwright');
const assert = require('node:assert/strict');

const argOf = (n, d) => { const i = process.argv.indexOf(n); return i >= 0 ? process.argv[i + 1] : d; };
const CASE = argOf('--case', 'default');
const OUT = argOf('--out-dir', path.join(__dirname, '..', '..', 'backend', '.thread-focus-out'));
const BACKEND = path.join(__dirname, '..', '..', 'backend');
const PY = process.env.PY || path.join(BACKEND, '.venv', 'bin', 'python');
const PYABS = require('path').resolve(PY);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function freePort() {
  return new Promise((resolve) => {
    const srv = require('net').createServer();
    srv.listen(0, '127.0.0.1', () => { const p = srv.address().port; srv.close(() => resolve(p)); });
  });
}
const api = (base, pathname, method = 'GET', body) => new Promise((resolve, reject) => {
  const req = http.request(base.replace(/\/?$/, '') + pathname, {
    method, headers: { 'Content-Type': 'application/json' },
  }, (res) => {
    let buf = '';
    res.on('data', (c) => (buf += c));
    res.on('error', reject);
    res.on('end', () => {
      if (res.statusCode >= 400) return reject(new Error(`${method} ${pathname}: ${res.statusCode} ${buf}`));
      try { resolve(JSON.parse(buf)); } catch (err) { reject(err); }
    });
  });
  req.on('error', reject);
  req.setTimeout(5000, () => req.destroy(new Error(`${method} ${pathname} 超时`)));
  if (body) req.write(JSON.stringify(body));
  req.end();
});

async function startServer(tmp) {
  const port = await freePort();
  const env = { ...process.env,
    REPORT_SESSION_DB_PATH: path.join(tmp, 'thread.db'),
    REPORT_LOG_DIR: path.join(tmp, 'logs'),
    REPORT_ENV_FILE: path.join(tmp, 'no.env'),
    REPORT_RENDER_ARTIFACT_DIR: path.join(tmp, 'render'),
    REPORT_TEST_SUPPORT: '1', AGENT_IMPL: 'fake',
    REPORT_LLM_API_KEY: '', OPENAI_API_KEY: '', ZHIPU_API_KEY: '',
  };
  delete env.PYTEST_ADDOPTS;
  fs.mkdirSync(path.join(tmp, 'logs'), { recursive: true });
  fs.mkdirSync(path.join(tmp, 'render'), { recursive: true });
  const proc = spawn(PYABS, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1',
                          '--port', String(port), '--log-level', 'warning'],
                      { cwd: BACKEND, env, stdio: 'ignore' });
  const base = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 60; i++) {
    try { const info = await api(base, '/api/system/info');
      if (info && info.agentImpl === 'fake' && info.testSupport === true) return { proc, base };
    } catch {}
    await sleep(300);
  }
  proc.kill();
  throw new Error('隔离服务未在时限内就绪');
}

async function waitFor(page, expr, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try { if (await page.evaluate(expr)) return true; } catch {}
    await sleep(120);
  }
  return false;
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const tmp = fs.mkdtempSync(path.join(OUT, 'service-tmp-'));
  const { proc, base } = await startServer(tmp);
  const results = { case: CASE, events: [], modelInputs: [], checks: [], pageErrors: [], ok: false };
  let browser;
  try {
    browser = await chromium.launch({ channel: 'chrome', headless: true });
    const created = await api(base, '/api/reports', 'POST', { name: '线程切换验收', template: {
      title: '线程切换', accent: '#4272ff', grid: { preset: '4x3', columns: 4, rows: 3 },
      sections: [
        { id: 'ringA', title: '同名图表', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
          options: { xAxis: { type: 'category', 'data': [] }, yAxis: { type: 'value' },
                     series: [{ type: 'line', name: 'A基线', data: [] }] },
          dataSlots: [{ id: 'slotringA', label: '数据', description: '', shape: 'line',
                        valueType: 'rows', required: false, format: 'number', precision: 1,
                        unit: '', persisted: true }],
          slotReferences: [{ path: [], slot: 'chart', slotId: 'slotringA', targetType: 'line' }] },
        { id: 'ringB', title: '同名图表', type: 'line', layout: { x: 2, y: 0, w: 2, h: 1 },
          options: { xAxis: { type: 'category', 'data': [] }, yAxis: { type: 'value' },
                     series: [{ type: 'line', name: 'B基线', data: [] }] },
          dataSlots: [{ id: 'slotringB', label: '数据', description: '', shape: 'line',
                        valueType: 'rows', required: false, format: 'number', precision: 1,
                        unit: '', persisted: true }],
          slotReferences: [{ path: [], slot: 'chart', slotId: 'slotringB', targetType: 'line' }] },
      ] } });
    const reportId = created.reportId;
    results.reportId = reportId;

    const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    const observeErrors = on => {
      on.on('pageerror', err => results.pageErrors.push(err.message));
      on.on('console', message => {
        const injected = message.text() === 'Failed to load resource: net::ERR_FAILED' && message.location().url.includes('/component/session?') && message.location().url.includes('targetId=ringB');
        if (message.type() === 'error' && !injected) results.pageErrors.push(message.text());
      });
    };
    observeErrors(page);
    const shot = (name, on = page) => on.screenshot({ path: path.join(OUT, `${name}.png`), timeout: 5000 });
    const check = async (name, run, on = page) => {
      try {
        results.checks.push({ name, ok: true, evidence: await run() });
        return true;
      } catch (err) {
        results.checks.push({ name, ok: false, error: err.message });
        await shot(`failed-${name}`, on).catch(() => {});
        return false;
      }
    };
    // 被动记录：模型实际收到的输入（读 test-support 端点）与页面事件时间线
    const timeline = (msg) => { results.events.push({ t: new Date().toISOString(), msg }); };

    // boot 异步渲染可能重建列表按钮：等按钮出现后再用 evaluate 直呼 loadDemo，避开 detach 竞态
    await page.goto(base + '/#policy', { waitUntil: 'load', timeout: 30000 });
    assert(await waitFor(page, `document.querySelectorAll('[data-action="demo"]').length > 0 && bootReady === true`), '页面未初始化');
    await page.evaluate((rid) => { loadDemo(rid); }, reportId);
    await page.locator('.paper-component[data-select="ringA"]').waitFor();
    timeline('报表打开，画布就绪');

    const clickComp = async (id) => { await page.click(`.paper-component[data-select="${id}"]`); timeline(`点击 ${id}`); };
    const typeDraft = async (id, text) => {
      await clickComp(id);
      const input = page.locator('#chat-input');
      await input.fill(text);
      await sleep(150);
    };
    const draftOf = () => page.evaluate(() => document.querySelector('#chat-input')?.value ?? null);
    const chatText = () => page.evaluate(() => document.querySelector('.chat-messages')?.textContent ?? '');

    // ---- 场景1：A→B→A 未发送输入按组件保留 ----
    await typeDraft('ringA', 'A-草稿-未发送-AONLY');
    await typeDraft('ringB', 'B-草稿-未发送-BONLY');
    await clickComp('ringA');
    const aDraftBack = await draftOf();
    if (aDraftBack !== 'A-草稿-未发送-AONLY') {
      const dump = await page.evaluate(() => ({
        input: document.querySelector('#chat-input')?.value,
        selected,
        A: (ensureReportAssistant().threadsByTarget || {}).ringA,
        B: (ensureReportAssistant().threadsByTarget || {}).ringB,
        sessionDraft: ensureReportAssistant().component.draft,
      }));
      throw new Error(`回 A 未恢复未发送输入：${aDraftBack}；现场 ${JSON.stringify(dump, null, 1).slice(0, 900)}`);
    }
    timeline('A→B→A：A 未发送输入恢复');
    const bChatBefore = await page.evaluate(() => {
      const th = (ensureReportAssistant().threadsByTarget || {})['ringB'];
      return th ? th.messages.length : -1;
    });
    if (bChatBefore !== 0) throw new Error(`B 空会话应为 0 条，实际 ${bChatBefore}`);
    await page.screenshot({ path: path.join(OUT, 'opened-drafts.png') });
    results.drafts = { aDraftBack };

    // ---- 场景2：A 发送（唯一标记 A_ONLY），期间切 B——B 不见 A 的流/错误/草案 ----
    const aCandidate = { id: 'ringA', title: '同名图表', type: 'line',
      layout: { x: 0, y: 0, w: 2, h: 1 },
      options: { xAxis: { type: 'category', data: [] }, yAxis: { type: 'value' },
                 series: [{ type: 'line', name: 'A_ONLY', data: [3, 1] }] },
      dataSlots: [{ id: 'slotringA', label: '数据', description: '', shape: 'line',
                    valueType: 'rows', required: false, format: 'number', precision: 1,
                    unit: '', persisted: true }],
      slotReferences: [{ path: [], slot: 'chart', slotId: 'slotringA', targetType: 'line' }] };
    await api(base, '/api/system/test-support/script-turns', 'POST', { turns: [
      { content: JSON.stringify({ kind: 'candidate', reply: '已生成预览，等待确认应用。',
        summary: 'A_ONLY', componentAfter: aCandidate }) }] });
    await typeDraft('ringA', 'A-正式-序列名 A_ONLY');
    const testSupport = (endpoint, body) => api(base, `/api/system/test-support/${endpoint}`, 'POST', body);
    await testSupport('arm-chunked-generation', { holdMs: 2500, delayMs: 0 });
    await page.click('#chat-form button');
    await page.locator('#design-diagnostics[data-streaming="true"]').waitFor();
    timeline('A 消息已发送，生成中');  // clientMessageId 由前端生成，经线程/权威状态等待收尾
    // 生成期间切 B：B 面板不得出现 A 的错误/Trace/草案/消息
    await clickComp('ringB');
    const bChat = await chatText();
    if (bChat.includes('A_ONLY') || bChat.includes('A-正式')) throw new Error('B 面板出现 A 的消息/草案');
    const bPending = await page.evaluate(() => {
      const th = (ensureReportAssistant().threadsByTarget || {})['ringB'];
      return th ? (th.pending ? th.pending.summary : null) : 'no-thread';
    });
    if (bPending) throw new Error(`B 出现草案：${bPending}`);
    timeline('生成期间切 B：B 面板无 A 内容');
    assert(await waitFor(page, `(ensureReportAssistant().threadsByTarget||{})['ringA']?.pending?.summary === 'A_ONLY'`, 30000), 'A 流结束未恢复草案');
    await testSupport('clear-chunked-generation');
    // A final 已到达（即使 B 打开）：A 线程应有完整收尾
    const aThread = await page.evaluate(() => {
      const th = (ensureReportAssistant().threadsByTarget || {})['ringA'];
      return { len: th ? th.messages.length : -1,
               pending: th && th.pending ? th.pending.summary : null };
    });
    if (aThread.pending !== 'A_ONLY') throw new Error(`A final 后草案缺失：${JSON.stringify(aThread)}`);
    results.aDuringB = { bPending, aThread };
    // 记录模型输入证据（A_ONLY 应出现在发给模型的输入里）
    const inputs = await api(base, '/api/system/test-support/model-inputs', 'POST', { tail: 3 });
    results.modelInputs.push({ stage: 'A-round', turns: inputs.turns.map(t => t.map(m => ({ role: m.role, has: /A_ONLY/.test(m.content || '') }))) });

    // ---- 场景3：刷新重开 → A 历史从后台恢复 ----
    const page2 = await context.newPage();
    await page2.goto(base + '/#policy', { waitUntil: 'load', timeout: 30000 });
    await waitFor(page2, `document.querySelectorAll('[data-action="demo"]').length > 0 && bootReady === true`);
    await page2.evaluate((rid) => { loadDemo(rid); }, reportId);
    await waitFor(page2, `document.querySelectorAll('[data-select="ringA"]').length > 0`);
    results.runtime = await page2.evaluate(() => ({
      hasSwitch: typeof switchComponentThread === 'function',
      switchSrcHead: String(switchComponentThread).slice(0, 120),
      hasSyncTid: String(syncAgentSessionFor).includes('targetId'),
    }));
    // G4 诊断：记录页面内 scoped 同步的调用/守卫/写入
    await page2.evaluate(() => {
      window.__syncLog = []; window.__g4dbg = [];
      const orig = window.fetchAgentSession;
      window.fetchAgentSession = async (rid, tid) => {
        const view = await orig(rid, tid);
        window.__syncLog.push({ rid, tid, count: (view.messages || []).length });
        return view;
      };
    });
    await page2.click(`.paper-component[data-select="ringA"]`);
    await page2.click(`.paper-component[data-select="ringA"]`);   // 再触发一次 scoped GET（幂等）
    await waitFor(page2, `(ensureReportAssistant().threadsByTarget||{})['ringA'] && (ensureReportAssistant().threadsByTarget||{})['ringA'].loaded === true`, 15000);
    const aHistory = await page2.evaluate(() => {
      const th = (ensureReportAssistant().threadsByTarget || {})['ringA'];
      return { texts: th.messages.map(m => m.text), pending: th.pending ? th.pending.summary : null };
    });
    if (!aHistory.texts.some(t => t.includes('A_ONLY') || t.includes('A-正式'))) {
      const dbg = await page2.evaluate(async (rid) => {
        const s = await fetch(`/api/reports/${rid}/component/session?user=tester&targetId=ringA`).then(r => r.json());
        const all = await fetch(`/api/reports/${rid}/component/session?user=tester`).then(r => r.json());
        return { scopedCount: (s.messages || []).length, allCount: all.messages.length,
                 scopedPending: s.pendingProposal, threads: Object.keys(ensureReportAssistant().threadsByTarget || {}),
                 threadA: (ensureReportAssistant().threadsByTarget || {}).ringA || null,
                 activeId: state.activeReportId, importMap: state.reportImportMap };
      }, reportId);
      const syncLog = await page2.evaluate(() => ({ log: window.__syncLog || [], g4: window.__g4dbg || [] }));
      throw new Error(`刷新后 A 历史未恢复：${JSON.stringify(aHistory)}；syncLog=${JSON.stringify(syncLog)}；服务端 ${JSON.stringify(dbg).slice(0, 400)}`);
    }
    if (aHistory.pending !== 'A_ONLY') {
      const dbg = await page2.evaluate(async (rid) => {
        const s = await fetch(`/api/reports/${rid}/component/session?user=tester&targetId=ringA`).then(r => r.json());
        const a = ensureReportAssistant();
        return { g4: window.__g4dbg || [], scopedPending: s.pendingProposal,
                 threads: Object.keys(a.threadsByTarget || {}),
                 threadA: (a.threadsByTarget || {}).ringA || null,
                 activeId: state.activeReportId };
      }, reportId);
      throw new Error(`刷新后 A 草案未恢复：${JSON.stringify(aHistory)}；诊断 ${JSON.stringify(dbg, null, 1).slice(0, 700)}`);
    }
    await page2.screenshot({ path: path.join(OUT, 'reopen-a-history.png') });
    results.reopenA = aHistory;
    await page2.close();

    const componentPath = `/api/reports/${reportId}/component`;
    const isBRead = (req) => {
      const url = new URL(req.url());
      return req.method() === 'GET' && url.pathname === `${componentPath}/session` && url.searchParams.get('targetId') === 'ringB';
    };
    await check('thread-retry', async () => {
      const pattern = '**/component/session?*targetId=ringB*';
      const abort = route => route.abort();
      await page.route(pattern, abort);
      try {
        await clickComp('ringA');
        const failed = page.waitForEvent('requestfailed', { predicate: isBRead });
        await clickComp('ringB');
        await failed;
        assert(await waitFor(page, `ensureReportAssistant().threadsByTarget.ringB?.loadFailed === true`, 5000), 'B GET 未进入读取失败态');
        await shot('b-loadfailed');
      } finally {
        await page.unroute(pattern, abort);
      }
      const retry = page.locator('[data-assistant-action="thread-retry"][data-target="ringB"]');
      assert(await retry.isVisible(), 'B GET 失败后页面没有可见的线程重试按钮');
      const draft = await draftOf();
      const writes = [];
      const observe = req => { if (new URL(req.url()).pathname.startsWith(componentPath) && req.method() !== 'GET') writes.push(req.method() + ' ' + req.url()); };
      page.on('request', observe);
      try {
        const [response] = await Promise.all([page.waitForResponse(res => isBRead(res.request())), retry.click()]);
        assert(response.ok(), `重试 GET 返回 ${response.status()}`);
        assert(await waitFor(page, `ensureReportAssistant().threadsByTarget.ringB?.loaded && !ensureReportAssistant().threadsByTarget.ringB?.loadFailed`, 5000), 'B 重试未恢复');
        await retry.waitFor({ state: 'hidden' });
        assert.equal(await draftOf(), draft, '重试必须保留未发送输入');
        assert.doesNotMatch(await chatText(), /A_ONLY|A-正式/);
        assert.deepEqual(writes, [], '只读重试不得发送写请求');
        return { status: response.status(), draft, writes };
      } finally {
        page.off('request', observe);
      }
    });

    const review = page.locator('.assistant-proposal', { hasText: 'A_ONLY' }).locator('[data-assistant-action="review"]');
    const modalPreview = page.locator('#assistant-display-preview');
    const closePreview = () => page.locator('.assistant-review-dialog [data-action="close"]').filter({ hasText: '取消' }).click();
    const isPreviewRequest = req => req.method() === 'POST' && new URL(req.url()).pathname.startsWith(`${componentPath}/proposals/`) && new URL(req.url()).pathname.endsWith('/preview');
    const report = () => api(base, `/api/reports/${reportId}?user=tester`);
    const previewPassed = await check('preview', async () => {
      const before = await report();
      await clickComp('ringA');
      const requestOrError = page.waitForRequest(isPreviewRequest, { timeout: 5000 }).catch(err => err);
      const responseOrError = page.waitForResponse(res => isPreviewRequest(res.request()), { timeout: 20000 }).catch(err => err);
      await review.click();
      const request = await requestOrError;
      if (request instanceof Error) {
        const pending = await page.evaluate(() => ({
          sessionHasProposal: !!ensureReportAssistant().component.pending,
          threadHasProposal: !!ensureReportAssistant().threadsByTarget.ringA?.pending,
        }));
        throw new Error(`点击 A 草案的预览按钮后未发起 POST /preview；${JSON.stringify(pending)}`);
      }
      const response = await responseOrError;
      if (response instanceof Error) throw response;
      assert.equal(response.request(), request);
      assert(response.ok(), `预览返回 ${response.status()}`);
      const data = await response.json();
      assert.equal(data.targetId, 'ringA');
      assert.equal(data.summary, 'A_ONLY');
      assert.equal(response.request().postDataJSON().proposalRevision, data.proposalRevision);
      await modalPreview.waitFor();
      assert.match(await page.locator('#modal-title').innerText(), /模拟数据/);
      assert.match(await page.locator('.assistant-review-meta').innerText(), /A_ONLY.*程序模拟供数/);
      await modalPreview.locator('.chart-example canvas').first().waitFor();
      await shot('opened-a-preview');
      await closePreview();
      await modalPreview.waitFor({ state: 'hidden' });
      const after = await report();
      assert.equal(after.version, before.version);
      assert.deepEqual(after.template, before.template, '预览和取消不得改动正式定义');
      return { targetId: data.targetId, proposalId: data.proposalId, revision: data.proposalRevision, version: after.version };
    });

    if (previewPassed) {
      await check('late-preview', async () => {
        const pattern = '**/component/proposals/*/preview';
        let signalReady, release;
        const ready = new Promise(resolve => { signalReady = resolve; });
        const gate = new Promise(resolve => { release = resolve; });
        const hold = async route => {
          const upstream = await route.fetch({ timeout: 15000 }).catch(err => err);
          signalReady(upstream);
          await gate;
          if (upstream instanceof Error) await route.abort();
          else await route.fulfill({ response: upstream });
        };
        await page.route(pattern, hold);
        try {
          const before = await report();
          const [request] = await Promise.all([page.waitForRequest(isPreviewRequest), review.click()]);
          const upstream = await ready;
          if (upstream instanceof Error) throw upstream;
          assert(upstream.ok(), `迟到预览上游返回 ${upstream.status()}`);
          assert.equal((await upstream.json()).targetId, 'ringA');
          assert.equal(await modalPreview.isVisible(), false, '放行前不应打开预览');
          await clickComp('ringB');
          assert.equal(await page.evaluate(() => selected), 'ringB');
          const draft = await draftOf();
          const arrived = page.waitForResponse(res => res.request() === request);
          release();
          const response = await arrived;
          assert.equal(await response.finished(), null);
          const opened = await modalPreview.waitFor({ state: 'visible', timeout: 1500 }).then(() => true, err => {
            if (err.name !== 'TimeoutError') throw err;
            return false;
          });
          assert.equal(await page.evaluate(() => selected), 'ringB');
          assert.equal(await draftOf(), draft);
          assert.doesNotMatch(await chatText(), /A_ONLY|A-正式/);
          const after = await report();
          assert.equal(after.version, before.version);
          assert.deepEqual(after.template, before.template);
          assert.equal(opened, false, '选中 B 后收到 A 预览响应，仍打开了 A 预览弹窗');
          return { targetId: 'ringA', selected: 'ringB', status: response.status(), version: after.version };
        } finally {
          release();
          await page.unroute(pattern, hold);
        }
      });
      if (await modalPreview.isVisible()) await closePreview();
    } else {
      results.checks.push({ name: 'late-preview', skipped: true, reason: '正常预览未通过，无法验证迟到响应' });
      if (await modalPreview.isVisible()) await closePreview();
    }

    if (CASE === 'combined-repair-thread') {
      // ---- 联合验收：A 试做失败 → 按反馈修正；期间切 B 不串；回 A 恢复；版本不变 ----
      const before = await report();
      const combinedMarker = 'A_REPAIRED_ONLY';
      const badCandidate = JSON.parse(JSON.stringify(aCandidate));
      badCandidate.slotReferences = [{ path: ['missing'], slot: 'chart',
                                       slotId: 'slotringA', targetType: 'line' }];
      const fixedCandidate = JSON.parse(JSON.stringify(aCandidate));
      await api(base, '/api/system/test-support/script-turns', 'POST', { turns: [
        { toolCalls: [{ id: 'call-combined', name: 'trial_component_change',
                        arguments: { componentAfter: badCandidate } }] },
        { repairFromFeedback: { requireText: 'POSITION_INVALID', slotId: 'slotringA',
                                componentAfter: fixedCandidate,
                                reply: '已生成预览，等待确认应用。', summary: combinedMarker } },
      ] });
      await testSupport('arm-chunked-generation', { holdMs: 8000, delayMs: 0 });
      const trace = on => on.locator('details[data-panel="trace"]');
      const openTrace = async on => {
        if ((await trace(on).getAttribute('open')) === null) await trace(on).locator('summary').click();
        assert.notEqual(await trace(on).getAttribute('open'), null, 'Trace 未通过点击展开');
      };
      const failedRow = on => trace(on).locator('.agent-trace-row')
        .filter({ has: on.locator('.agent-trace-stage', { hasText: /^tool_finished$/ }) })
        .filter({ has: on.locator('.agent-trace-status.failed') })
        .filter({ hasText: 'trial_component_change' });
      const readDiagnostic = async on => {
        const row = failedRow(on);
        await row.waitFor();
        const summary = await row.locator('.agent-trace-summary').innerText();
        assert.match(summary, /CANDIDATE_INVALID.*槽位展示位置已失效：slotringA/);
        const traceId = await trace(on).locator('.agent-trace-id code').innerText();
        assert(traceId, '缺少 traceId');
        return { traceId, summary };
      };
      let live;
      await clickComp('ringA');
      await page.fill('#chat-input', '修一下引用 A_REPAIR_REQUEST');
      await page.click('#chat-form button');
      timeline('A 联合轮：坏引用已发送，等待反馈');
      await check('live-trace', async () => {
        const streaming = page.locator('#design-diagnostics[data-streaming="true"]');
        await streaming.waitFor();
        await openTrace(page);
        live = await readDiagnostic(page);
        assert(await streaming.isVisible(), '诊断显示时本轮流已结束，不算实时');
        await failedRow(page).scrollIntoViewIfNeeded();
        await shot('opened-live-trace');
        return live;
      });
      await check('b-trace-isolation', async () => {
        assert(await page.locator('#design-diagnostics[data-streaming="true"]').isVisible(), '切换前 A 流已结束');
        await clickComp('ringB');
        assert.equal(await page.evaluate(() => selected), 'ringB');
        await openTrace(page);
        assert.doesNotMatch(await chatText(), /A_REPAIR_REQUEST|A_REPAIRED_ONLY|slotringA/);
        const bTrace = await trace(page).innerText();
        if (live) assert(!bTrace.includes(live.traceId), 'B Trace 出现 A 的 traceId');
        assert.doesNotMatch(bTrace, /slotringA|槽位展示位置已失效/);
        return { selected: 'ringB', trace: bTrace };
      });
      await check('repaired-draft', async () => {
        assert(await waitFor(page, `ensureReportAssistant().threadsByTarget.ringA?.pending?.summary === ${JSON.stringify(combinedMarker)}`, 30000), '本轮修复草案未生成（不能用旧草案顶替）');
        await clickComp('ringA');
        await page.locator('.assistant-proposal', { hasText: combinedMarker }).waitFor();
        const after = await report();
        assert.equal(after.version, before.version);
        assert.deepEqual(after.template, before.template);
        const inputs = await testSupport('model-inputs', { tail: 2 });
        assert(inputs.turns.flat().some(m => m.role === 'tool' && /POSITION_INVALID/.test(m.content) && /slotReferences\[0\]/.test(m.content) && /"suggestions"/.test(m.content)), '修复模型未收到本轮位置诊断及建议');
        await shot('combined-a-restored');
        return { summary: combinedMarker, version: after.version };
      });
      await testSupport('clear-chunked-generation');

      const historyContext = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
      const history = await historyContext.newPage();
      history.setDefaultTimeout(8000);
      observeErrors(history);
      try {
        await check('history-trace', async () => {
          await history.goto(base + '/#policy', { waitUntil: 'load', timeout: 30000 });
          assert(await waitFor(history, `document.querySelectorAll('[data-action="demo"]').length > 0 && bootReady === true`), '历史页未初始化');
          await history.evaluate(rid => { loadDemo(rid); }, reportId);
          await history.locator('.paper-component[data-select="ringA"]').click();
          await history.locator('.assistant-proposal', { hasText: combinedMarker }).waitFor();
          await openTrace(history);
          const traceId = await trace(history).locator('.agent-trace-id code').innerText();
          if (live) assert.equal(traceId, live.traceId);
          const [response] = await Promise.all([
            history.waitForResponse(res => res.request().method() === 'GET' && new URL(res.url()).pathname === `/api/traces/${encodeURIComponent(traceId)}`),
            trace(history).locator('[data-assistant-action="trace-reload"]').click(),
          ]);
          assert(response.ok(), `历史 Trace 返回 ${response.status()}`);
          const stored = await response.json();
          const issue = stored.events.find(e => e.stage === 'tool_finished' && e.status === 'failed')?.meta?.diagnostics?.issues?.[0];
          assert.equal(issue?.path, 'slotReferences[0]');
          assert.equal(issue.code, 'POSITION_INVALID');
          assert.equal(issue.slotId, 'slotringA');
          const diagnostic = await readDiagnostic(history);
          if (live) assert.deepEqual(diagnostic, live, '实时与历史可见诊断不一致');
          await failedRow(history).scrollIntoViewIfNeeded();
          await shot('opened-history-trace', history);
          return { ...diagnostic, issue };
        }, history);
      } finally {
        await historyContext.close();
      }
    }

    const failures = results.checks.filter(c => c.ok === false).map(c => c.name);
    if (results.pageErrors.length) failures.push('pageerror');
    assert.deepEqual(failures, [], `浏览器专项未通过：${failures.join('、')}`);
    results.ok = true;
  } catch (err) {
    results.error = String((err && err.message) || err);
    fs.writeFileSync(path.join(OUT, 'thread-results.json'), JSON.stringify(results, null, 2));
    throw err;
  } finally {
    await browser?.close().catch(() => {});
    proc.kill();
  }
  fs.writeFileSync(path.join(OUT, 'thread-results.json'), JSON.stringify(results, null, 2));
  console.log('THREAD-OK');
}
main().catch((err) => { console.error('THREAD-FAIL', err && err.message || err); process.exit(1); });
