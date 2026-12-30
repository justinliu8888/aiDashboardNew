'use strict';
// POL-001 报表身份切换回归（G0/G1/G2）。
// 加载真实生产源码（app.js / report-assistant.js / report-agent-api.js 及其依赖），
// 仅以替身控制 DOM / 网络 / 存储边界；身份解析、绑定与发送逻辑全部为生产实现。
// R 编号对应任务书 §4 测试设计与 S1–S10 验收标准。
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const FRONTEND_DIR = path.resolve(__dirname, '..');
const KEY = 'eaas-smart-report-prototype-v1';

const PROTOTYPE_FILES = [
  'data-catalog.js', 'custom-catalog.js', 'data-binding-samples.js', 'data-binding.js',
  'data-slots.js', 'report-agent-api.js', 'report-assistant-planning.js', 'workspace-panels.js', 'report-assistant.js',
  'report-publication.js', 'image-resources.js', 'image-components.js', 'component-background.js',
  'report-components.js', 'text-components.js', 'data-components.js', 'custom-components.js',
  'report-heading.js', 'canvas-layout.js', 'canvas-drag.js', 'component-code.js', 'text-editor.js',
  'data-editor.js', 'report-background.js', 'image-editor.js', 'health-example.js',
  'paper-render.js', 'app.js',
];

// ---------------------------------------------------------------------------
// DOM / 存储边界替身
// ---------------------------------------------------------------------------

function makeElementStub() {
  return {
    innerHTML: '', textContent: '', value: '', hidden: false, disabled: false,
    type: 'text', src: '', href: '', download: '',
    style: {}, dataset: {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    addEventListener() {}, removeEventListener() {},
    querySelector: () => makeElementStub(), querySelectorAll: () => [],
    setAttribute() {}, getAttribute: () => null, removeAttribute() {},
    focus() {}, blur() {}, click() {}, select() {},
    setSelectionRange() {}, scrollIntoView() {}, scrollBy() {},
    appendChild() {}, replaceChildren() {}, remove() {},
    insertAdjacentHTML() {},
    getBoundingClientRect: () => ({ top: 0, left: 0, width: 100, height: 40 }),
    contains: () => false, closest: () => null,
    reportValidity: () => true, requestSubmit() {},
    elements: { length: 0 },
    scrollTop: 0, scrollHeight: 200,
    offsetWidth: 100, offsetHeight: 40, clientWidth: 100, clientHeight: 40,
    isConnected: true,
  };
}

function makeDocumentStub() {
  const cache = new Map();
  const bySelector = (sel) => {
    if (!cache.has(sel)) cache.set(sel, makeElementStub());
    return cache.get(sel);
  };
  return {
    querySelector: bySelector,
    querySelectorAll: () => [],
    getElementById: bySelector,
    addEventListener() {}, removeEventListener() {},
    createElement: () => makeElementStub(),
    createTextNode: () => ({ textContent: '' }),
    body: Object.assign(makeElementStub(), {
      classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    }),
    documentElement: makeElementStub(),
    hidden: false, activeElement: null,
    execCommand() { return true; },
  };
}

// ---------------------------------------------------------------------------
// 网络替身：处理器抛错 → 转成 HTTP 错误响应（apiFetch 按 detail 抛出）
// ---------------------------------------------------------------------------

function errorResponse(status, payload) {
  return {
    ok: false, status,
    headers: { get: (k) => (k.toLowerCase() === 'content-type' ? 'application/json' : null) },
    text: async () => JSON.stringify({ detail: payload }),
    json: async () => ({ detail: payload }),
  };
}

function jsonResponse(payload) {
  return {
    ok: true, status: 200,
    headers: { get: (k) => (k.toLowerCase() === 'content-type' ? 'application/json' : null) },
    text: async () => JSON.stringify(payload),
    json: async () => payload,
  };
}

function sseResponse(events) {
  const chunks = events.map((e) => `event: ${e.event}\ndata: ${JSON.stringify(e.data)}\n\n`);
  let i = 0;
  return {
    ok: true, status: 200,
    headers: { get: (k) => (k.toLowerCase() === 'content-type' ? 'text/event-stream' : null) },
    body: { getReader: () => ({ read: async () => (i < chunks.length ? { done: false, value: new TextEncoder().encode(chunks[i++]) } : { done: true, value: null }) }) },
  };
}

function makeNetwork() {
  const requests = [];
  const routes = [];
  const routeFetch = async (url, init) => {
    const method = (init && init.method) || 'GET';
    let body = null;
    if (init && typeof init.body === 'string') { try { body = JSON.parse(init.body); } catch { body = init.body; } }
    requests.push({ method, url, body });
    const hit = routes.find((r) => r.method === method && r.pattern.test(url));
    if (!hit) {
      return errorResponse(404, { code: 'REPORT_NOT_FOUND', message: '报表不存在（替身 404）: ' + url });
    }
    try {
      const result = await hit.handler({ url, body });
      if (result && result.__sse) return sseResponse(result.__sse);
      return jsonResponse(result === undefined ? {} : result);
    } catch (err) {
      const payload = { code: err.code || 'ERROR', message: String(err.message || err) };
      if (err.existingReportId) payload.existingReportId = err.existingReportId;
      if (err.data) Object.assign(payload, err.data);
      return errorResponse(err.status || 400, payload);
    }
  };
  return {
    requests, routes,
    registerRoute: (m, p, h) => routes.push({ method: m, pattern: p instanceof RegExp ? p : new RegExp(p), handler: h }),
    routeFetch,
  };
}

// ---------------------------------------------------------------------------
// 原型加载：async；返回前 settle bootServerReports 的异步尾巴
// ---------------------------------------------------------------------------

async function loadPrototype({ localStorageSeed = {} } = {}) {
  const storage = new Map(Object.entries(localStorageSeed));
  const localStorage = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => { storage.set(String(k), String(v)); },
    removeItem: (k) => { storage.delete(k); },
    clear: () => storage.clear(),
  };
  const net = makeNetwork();
  const sandbox = {
    console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
    setTimeout, clearTimeout, setInterval, clearInterval,
    crypto: globalThis.crypto, TextEncoder, TextDecoder, URL: globalThis.URL,
    URLSearchParams: globalThis.URLSearchParams,
    AbortController: globalThis.AbortController, FormData: globalThis.FormData,
    Blob: globalThis.Blob, File: globalThis.File,
    localStorage,
    navigator: { userAgent: 'node-vm' },
    location: { hash: '', replace() {}, reload() {}, assign() {} },
    history: { replaceState() {}, pushState() {} },
    document: makeDocumentStub(),
    ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    requestAnimationFrame: (cb) => setTimeout(cb, 0),
    CSS: { escape: (s) => String(s) },
    fetch: (input, init) => net.routeFetch(String(input), init),
    addEventListener() {}, removeEventListener() {}, dispatchEvent: () => true,
    innerWidth: 1600, innerHeight: 1000, devicePixelRatio: 1,
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }),
    Image: class { set src(_) {} addEventListener() {} },
    alert() {}, confirm: () => false, prompt: () => null,
    btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
    atob: (s) => Buffer.from(s, 'base64').toString('binary'),
  };
  sandbox.window = sandbox;
  sandbox.self = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  for (const file of PROTOTYPE_FILES) {
    const source = fs.readFileSync(path.join(FRONTEND_DIR, file), 'utf8');
    try {
      vm.runInContext(source, sandbox, { filename: file });
    } catch (err) {
      throw new Error(`生产源码加载失败：${file} → ${err.message}（提取边界或依赖变化，须显式修复加载器）`);
    }
  }
  const required = ['sendReportAssistant', 'ensureServerReportFor', 'prepareReportForAssistant',
    'openServerReport', 'applyServerReportState', 'syncAgentSession', 'syncAgentSessionFor', 'loadDemo',
    'enqueueReportSave', 'awaitPendingReportSave', 'resetReportAssistant',
    'restoreReportAssistant', 'handleStreamEvent',
    'reconcileAfterStreamLost', 'streamComponentChat', 'createSseParser', 'importReport'];
  for (const name of required) {
    if (typeof sandbox[name] !== 'function') {
      throw new Error(`生产入口缺失：${name}（源码边界变化，测试无效）`);
    }
  }
  // settle：等 bootServerReports 的异步尾巴（列表/模式拉取 404）落定
  for (let i = 0; i < 8; i++) {
    await new Promise((r) => setTimeout(r, 5));
    vm.runInContext('void 0', sandbox, { filename: 'settle.js' });
  }
  return { sandbox, net, storage, localStorage };
}

function evalIn(h, code) {
  return vm.runInContext(code, h.sandbox, { filename: 'identity-test-driver.js' });
}

// ---------------------------------------------------------------------------
// 夹具
// ---------------------------------------------------------------------------

function localTemplate(title = '机房能耗日报') {
  return {
    title, accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [
      { id: 'comp-a', title: '趋势A', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 } },
      { id: 'comp-b', title: '文本B', type: 'text', layout: { x: 2, y: 0, w: 2, h: 1 },
        text: { gap: 12, overflow: 'scroll', style: {}, blocks: [
          { id: 'blk-1', format: 'plain', content: '第一段：运行平稳。', style: {} },
          { id: 'blk-2', format: 'plain', content: '第二段：注意负载。', style: {} },
        ] } },
    ],
  };
}

function seedLocalReport(h, { localId = 'POL-001', version = 2, active = true, serverId = null, selected = 'comp-a' } = {}) {
  const tpl = localTemplate();
  const design = {
    template: JSON.parse(JSON.stringify(tpl)),
    versions: [
      { version: 1, template: JSON.parse(JSON.stringify(tpl)), summary: '本地 v1', time: '本地' },
      { version, template: JSON.parse(JSON.stringify(tpl)), summary: '本地最新', time: '本地' },
    ].filter((v) => v.version <= version),
    confirmed: false, version,
    messages: [{ role: 'agent', text: '本地历史消息', meta: '来源历史' }],
    assistant: { activeMode: 'component', selectedId: 'comp-a' },
    designStep: 4,
  };
  evalIn(h, `
    state.policies = [{ id: ${JSON.stringify(localId)}, code: 'energy_daily', name: '机房能耗日报', trigger: '手动', version: 'v${version} / 草稿', status: '草稿', result: '--' }];
    state.designs = { ${JSON.stringify(localId)}: ${JSON.stringify(design)} };
    state.activeReportId = ${JSON.stringify(active ? localId : '')};
    state.template = ${JSON.stringify(active ? tpl : null)};
    state.version = ${active ? version : 0};
    state.confirmed = false;
    state.versions = state.designs[${JSON.stringify(localId)}].versions;
    state.messages = [{ role: 'agent', text: '本地历史消息', meta: '' }];
    state.reportImportMap = {};
    state.serverReportIds = new Set();
    state.lastActiveReportId = ${JSON.stringify(active ? localId : '')};
    selected = ${JSON.stringify(selected)};
    sessionEpoch = 1;
    bootReady = true;
    serverModeInfo = { agentImpl: 'fake', implLabel: '规则演示', modelAvailable: true, missingConfig: [], model: 'glm-5.3-flash' };
    ensureReportAssistant();
    if (${serverId ? JSON.stringify(serverId) : 'null'}) {
      state.reportImportMap[${JSON.stringify(localId)}] = ${JSON.stringify(serverId)};
      state.serverReportIds.add(${JSON.stringify(serverId)});
    }
  `);
}

function routeImport(h, { serverId = 'rpt-identity-test', delay = 0, failWith = null, conflictWith = null, onCall = null } = {}) {
  h.net.registerRoute('POST', /\/api\/reports\/import$/, async () => {
    if (delay) await sleep(delay);
    if (onCall) onCall();
    if (failWith) {
      const err = new Error(failWith); err.code = 'ERROR'; err.status = 500;
      throw err;
    }
    if (conflictWith) {
      const err = new Error('同一 importKey 首次导入的是另一份定义');
      err.code = 'IMPORT_CONFLICT'; err.status = 409; err.existingReportId = conflictWith;
      throw err;
    }
    return { reportId: serverId, imported: true, version: 1, definitionHash: 'hash-x' };
  });
}

function routeServerReport(h, { serverId = 'rpt-identity-test', version = 1, confirmed = false, failWith = null, delay = 0, template = null } = {}) {
  h.net.registerRoute('GET', new RegExp(`/api/reports/${serverId}(\\?|$)`), async () => {
    if (delay) await sleep(delay);
    if (failWith === 404) {
      const err = new Error('报表不存在：' + serverId);
      err.code = 'REPORT_NOT_FOUND'; err.status = 404;
      throw err;
    }
    if (failWith === 410) {
      const err = new Error('该来源的服务端报表记录已不可用');
      err.code = 'REPORT_RECORD_MISSING'; err.status = 410;
      throw err;
    }
    return {
      reportId: serverId, name: '机房能耗日报', owner: 'tester', version,
      confirmed, template: template || localTemplate(),
      supplies: [], versions: [{ version, summary: '服务端 v' + version, created_at: '2026-12-10T00:00:00+08:00' }],
      pendingProposal: null,
    };
  });
}

function routeSession(h, { serverId = 'rpt-identity-test', onReturn = null } = {}) {
  h.net.registerRoute('GET', new RegExp(`/api/reports/${serverId}/component/session(\\?|$)`), async () => {
    if (onReturn) onReturn();
    return { sessionId: 's-' + serverId, reportVersion: 1, messages: [], pendingProposal: null, activeRequest: null };
  });
}

function routeStream(h) {
  const record = { url: null, body: null, count: 0 };
  h.net.registerRoute('POST', /\/component\/chat\/stream$/, async ({ url, body }) => {
    record.url = url; record.body = body; record.count += 1;
    const urlId = (url.match(/\/api\/reports\/([^/]+)\//) || [])[1];
    const envelopeBase = {
      traceId: 'trace-test', clientMessageId: body.clientMessageId,
      requestId: 'req-test-1', sessionId: 's-x', reportId: urlId,
      targetId: body.targetId, elapsedMs: 5,
    };
    const result = {
      requestId: 'req-test-1', status: 'COMPLETED',
      reply: '已为组件生成温度趋势展示与模拟数据槽位，数据为模拟来源。请预览确认。',
      question: null,
      proposal: { proposalId: 'prop-test-' + record.count, proposalRevision: record.count, targetId: body.targetId,
        targetLabel: body.targetId, baseVersion: 1, summary: '昨日温度趋势', simulated: true },
      traceId: 'trace-test',
    };
    return { __sse: [
      { event: 'stage', data: { ...envelopeBase, seq: 1, data: { stage: 'request_claimed', status: 'ok', summary: '消息已认领' } } },
      { event: 'final', data: { ...envelopeBase, seq: 2, data: { result } } },
    ] };
  });
  return record;
}

function countRequests(net, method, pattern) {
  const re = pattern instanceof RegExp ? pattern : new RegExp(pattern);
  return net.requests.filter((r) => r.method === method && re.test(r.url)).length;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ===========================================================================
// R01 fresh_import
// ===========================================================================

test('R01 fresh_import: 导入后直接发送使用真实服务端 ID 并绑定服务端 v1', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: null });
  routeImport(h, { serverId: 'rpt-identity-test' });
  routeServerReport(h, { serverId: 'rpt-identity-test', version: 1, template: localTemplate() });
  routeSession(h, { serverId: 'rpt-identity-test' });
  const stream = routeStream(h);

  await evalIn(h, `sendReportAssistant('显示昨日温度趋势，使用模拟数据')`);

  const attempted = h.net.requests.filter((r) => r.method === 'POST' && /\/component\/chat\/stream/.test(r.url));
  assert.equal(attempted.length, 1, '聊天恰好发送一次：' + JSON.stringify(h.net.requests.map((r) => r.method + ' ' + r.url)));
  const urlId = (attempted[0].url.match(/\/api\/reports\/([^/]+)\/component\/chat\/stream/) || [])[1];
  assert.equal(urlId, 'rpt-identity-test', `stream URL 应使用服务端 ID，实际：${attempted[0].url}`);
  assert.equal(stream.body.targetId, 'comp-a', '原目标 A 保持不变');
  const page = evalIn(h, `({active: state.activeReportId, version: state.version, map: state.reportImportMap})`);
  assert.equal(page.active, 'rpt-identity-test');
  assert.equal(page.version, 1, '页面采用服务端 v1');
  assert.equal(page.map['POL-001'], 'rpt-identity-test');
  assert.equal(countRequests(h.net, 'POST', /\/api\/reports\/import$/), 1);
  // 20261227 断言位置修正：草案自 G4-T3 起按选中组件线程存取
  // （threadsByTarget），session 级字段仅作旧缓存回退。
  const session = evalIn(h, `(() => {
    const a = ensureReportAssistant();
    const thread = (a.threadsByTarget||{})[selected];
    return { pending: (thread && thread.pending) || a.component.pending };
  })()`);
  assert.ok(session.pending, '当前有效 session 收到草案');
  assert.equal(session.pending.baseVersion, 1, '草案基线为服务端 v1');
  const backup = evalIn(h, `state.designs['POL-001']`);
  assert.ok(backup, '来源备份存在');
  assert.equal(backup.version, 2, '来源备份保留本地 v2');
  assert.equal(evalIn(h, 'selected'), 'comp-a');
});

// ===========================================================================
// R02 mapped_resume
// ===========================================================================

test('R02 mapped_resume: 已有映射直接绑定服务端权威状态，导入次数为 0', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: 'rpt-mapped' });
  let reportGets = 0;
  h.net.registerRoute('GET', /\/api\/reports\/rpt-mapped(\?|$)/, async () => {
    reportGets += 1;
    return { reportId: 'rpt-mapped', name: '服务端权威版', owner: 'tester', version: 5,
      confirmed: false, template: localTemplate('服务端权威版'), supplies: [],
      versions: [{ version: 5, summary: 'v5', created_at: 'x' }], pendingProposal: null };
  });
  routeSession(h, { serverId: 'rpt-mapped' });
  const stream = routeStream(h);

  await evalIn(h, `sendReportAssistant('把第一段文字改成蓝色')`);

  assert.equal(countRequests(h.net, 'POST', /\/api\/reports\/import$/), 0, '已有映射不得重复导入');
  assert.ok(reportGets >= 1, '服务端存在性由实际读取确认');
  const page = evalIn(h, `({active: state.activeReportId, version: state.version})`);
  assert.equal(page.active, 'rpt-mapped');
  assert.equal(page.version, 5, '绑定服务端权威版本');
  const urlId = (stream.url.match(/\/api\/reports\/([^/]+)\/component\/chat\/stream/) || [])[1];
  assert.equal(urlId, 'rpt-mapped');
  assert.equal(stream.count, 1);
});

// ===========================================================================
// R03 session_target
// ===========================================================================

test('R03 session_target: 准备期间 session 更换且切选 B → 目标仍归 A，页面选区保留 B', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: null });
  h.net.registerRoute('POST', /\/api\/reports\/import$/, async () => {
    await sleep(30);
    evalIn(h, `resetReportAssistant(); selected = 'comp-b'; ensureReportAssistant().selectedId = 'comp-b';`);
    return { reportId: 'rpt-identity-test', imported: true, version: 1 };
  });
  routeServerReport(h, { serverId: 'rpt-identity-test', version: 1, template: localTemplate() });
  routeSession(h, { serverId: 'rpt-identity-test' });
  const stream = routeStream(h);

  await evalIn(h, `sendReportAssistant('显示昨日温度趋势，使用模拟数据')`);

  assert.equal(stream.count, 1);
  assert.equal(stream.body.targetId, 'comp-a', '发送仍归原目标 A');
  const after = evalIn(h, `({selected, selId: ensureReportAssistant().selectedId, active: state.activeReportId})`);
  assert.equal(after.selected, 'comp-b', '页面选区保留最新有效 B');
  assert.equal(after.selId, 'comp-b', 'assistant.selectedId 保留 B');
  const session = evalIn(h, `ensureReportAssistant().component`);
  // 20261227：同上——读按组件线程存取的草案。
  assert.ok(session.pending, '结果写入当前有效 session');
  assert.equal(session.pending.targetId, 'comp-a');
});

// ===========================================================================
// R04 preparation_errors
// ===========================================================================

test('R04 preparation_errors: 导入失败 0 次聊天，输入保留，恢复后重试成功', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: null });
  routeImport(h, { serverId: 'rpt-identity-test', failWith: '受控导入失败' });
  routeServerReport(h, { serverId: 'rpt-identity-test', version: 1, template: localTemplate() });
  routeSession(h, { serverId: 'rpt-identity-test' });
  const stream = routeStream(h);

  await evalIn(h, `sendReportAssistant('把第一段文字改成蓝色')`);
  assert.equal(stream.count, 0, '导入失败：聊天 0 次');
  const st = evalIn(h, `({active: state.activeReportId, status: ensureReportAssistant().component.status})`);
  assert.equal(st.active, 'POL-001', '来源保留');
  assert.equal(st.status, 'idle', '占用已释放');

  h.net.routes.length = 0;
  routeImport(h, { serverId: 'rpt-identity-test' });
  routeServerReport(h, { serverId: 'rpt-identity-test', version: 1, template: localTemplate() });
  routeSession(h, { serverId: 'rpt-identity-test' });
  const stream2 = routeStream(h);
  await evalIn(h, `sendReportAssistant('把第一段文字改成蓝色')`);
  assert.equal(stream2.count, 1, '恢复后重试成功');
  const st2 = evalIn(h, `({active: state.activeReportId, version: state.version})`);
  assert.equal(st2.active, 'rpt-identity-test');
  assert.equal(st2.version, 1);
});

test('R04 preparation_errors: 报表 GET 失败（404 记录不可用）0 次聊天', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: 'rpt-mapped' });
  routeServerReport(h, { serverId: 'rpt-mapped', failWith: 404 });
  const stream = routeStream(h);

  await evalIn(h, `sendReportAssistant('把第一段文字改成蓝色')`);
  assert.equal(stream.count, 0, '映射报表不可用：聊天 0 次');
  const st = evalIn(h, `({active: state.activeReportId, map: state.reportImportMap})`);
  assert.equal(st.active, 'POL-001', '保留本地现场');
  assert.equal(st.map['POL-001'], 'rpt-mapped', '映射保留待处理');
});

// ===========================================================================
// R05 switch_report
// ===========================================================================

test('R05 switch_report: 导入延迟期间切报表，旧完成不抢页面、不误发', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: null });
  h.net.registerRoute('POST', /\/api\/reports\/import$/, async () => {
    await sleep(120);
    return { reportId: 'rpt-A-server', imported: true, version: 1 };
  });
  routeServerReport(h, { serverId: 'rpt-A-server', version: 1, template: localTemplate() });
  routeSession(h, { serverId: 'rpt-A-server' });
  const streamA = routeStream(h);

  const sendPromise = evalIn(h, `sendReportAssistant('显示昨日温度趋势，使用模拟数据')`);
  await sleep(20);
  evalIn(h, `
    sessionEpoch += 1;
    state.activeReportId = 'rpt-B';
    state.template = { title: 'B 报表', accent: '#178666', grid: { preset: '4x3', columns: 4, rows: 3 }, sections: [{ id: 'comp-b1', title: 'B1', type: 'line' }] };
    state.version = 3;
    selected = 'comp-b1';
    state.messages = [];
    resetReportAssistant();
  `);
  await sendPromise;

  const page = evalIn(h, `({active: state.activeReportId, msgs: state.messages.length, selected})`);
  assert.equal(page.active, 'rpt-B', '不抢回原页面');
  assert.equal(page.msgs, 0, '旧发送不得写入 B 会话');
  assert.equal(page.selected, 'comp-b1');
  const map = evalIn(h, `state.reportImportMap`);
  assert.equal(map['POL-001'], 'rpt-A-server');
  const chatToB = h.net.requests.filter((r) => r.method === 'POST' && /rpt-B[/.]/.test(r.url) && /chat/.test(r.url));
  assert.equal(chatToB.length, 0, '不得在新报表发送原消息');
  if (streamA.url) {
    assert.ok(/rpt-A-server/.test(streamA.url), '旧流若发出，使用 A 服务端 ID');
  }
});

// ===========================================================================
// R06 duplicate_submit
// ===========================================================================

test('R06 duplicate_submit: 并发两次发送只产生一次导入与一次聊天', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: null });
  h.net.registerRoute('POST', /\/api\/reports\/import$/, async () => {
    await sleep(80);
    return { reportId: 'rpt-identity-test', imported: true, version: 1 };
  });
  routeServerReport(h, { serverId: 'rpt-identity-test', version: 1, template: localTemplate() });
  routeSession(h, { serverId: 'rpt-identity-test' });
  const stream = routeStream(h);

  const p1 = evalIn(h, `sendReportAssistant('把第一段文字改成蓝色')`);
  const p2 = evalIn(h, `sendReportAssistant('把第一段文字改成蓝色')`);
  await Promise.all([p1, p2]);

  assert.equal(countRequests(h.net, 'POST', /\/api\/reports\/import$/), 1, '准备复用：导入恰好一次');
  assert.equal(stream.count, 1, '一次有效聊天');
  const session = evalIn(h, `(() => {
    const a = ensureReportAssistant();
    const thread = (a.threadsByTarget||{})[selected];
    return { pending: !!((thread && thread.pending) || a.component.pending),
            userMsgs: state.messages.filter(m=>m.role==='user').length };
  })()`);
  assert.ok(session.pending);
  assert.equal(session.userMsgs, 1, '用户消息只追加一次');
});

// ===========================================================================
// R07 save_barrier
// ===========================================================================

test('R07 save_barrier: 保存失败时发送 0 次，输入保留', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: 'rpt-mapped' });
  routeServerReport(h, { serverId: 'rpt-mapped', version: 2, template: localTemplate() });
  routeSession(h, { serverId: 'rpt-mapped' });
  const stream = routeStream(h);
  evalIn(h, `enqueueReportSave('rpt-mapped', state.template, 99, '注定失败的保存').catch(()=>{});`);

  await evalIn(h, `sendReportAssistant('把第一段文字改成蓝色')`);
  assert.equal(stream.count, 0, '保存失败：聊天 0 次');
});

test('R07 save_barrier: 准备期间新增本地修改 → 本次发送结束并保留修改', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: null });
  h.net.registerRoute('POST', /\/api\/reports\/import$/, async () => {
    await sleep(60);
    evalIn(h, `state.template.sections[0].title = '准备期间改过的标题'; state.version += 1;`);
    return { reportId: 'rpt-identity-test', imported: true, version: 1 };
  });
  routeServerReport(h, { serverId: 'rpt-identity-test', version: 1, template: localTemplate() });
  routeSession(h, { serverId: 'rpt-identity-test' });
  const stream = routeStream(h);

  await evalIn(h, `sendReportAssistant('把第一段文字改成蓝色')`);
  assert.equal(stream.count, 0, '快照失效：不发送');
  const st = evalIn(h, `({title: state.template.sections[0].title})`);
  assert.equal(st.title, '准备期间改过的标题', '本地新修改保留');
});

// ===========================================================================
// R08 conflict_missing
// ===========================================================================

test('R08 conflict_missing: 导入冲突停止自动发送，来源与服务端受保护', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: null });
  routeImport(h, { serverId: 'rpt-existing', conflictWith: 'rpt-existing' });
  routeServerReport(h, { serverId: 'rpt-existing', version: 7, template: localTemplate('服务端已有版本') });
  routeSession(h, { serverId: 'rpt-existing' });
  const stream = routeStream(h);

  await evalIn(h, `sendReportAssistant('把第一段文字改成蓝色')`);
  assert.equal(stream.count, 0, '冲突：0 次聊天');
  const st = evalIn(h, `({map: state.reportImportMap, active: state.activeReportId, msgs: state.messages.map(m=>m.role+':'+m.text.slice(0,60)), draft: ensureReportAssistant().component.draft})`);
  if (process.env.IDENTITY_DEBUG) console.log('[R08c]', JSON.stringify(st), JSON.stringify(h.net.log));
  assert.equal(st.active, 'POL-001', '不自动切换页面，保留输入与来源');
  assert.ok(st.msgs.join().includes('冲突') || st.draft === '把第一段文字改成蓝色', '显示冲突提示（或输入保留）');
});

test('R08 conflict_missing: 绑定后报表已锁定 → 0 次聊天并明确提示', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: null });
  routeImport(h, { serverId: 'rpt-locked' });
  routeServerReport(h, { serverId: 'rpt-locked', version: 3, confirmed: true, template: localTemplate() });
  routeSession(h, { serverId: 'rpt-locked' });
  const stream = routeStream(h);

  await evalIn(h, `sendReportAssistant('把第一段文字改成蓝色')`);
  assert.equal(stream.count, 0, '已锁定：0 次聊天');
  const st = evalIn(h, `({active: state.activeReportId, confirmed: state.confirmed, msgTexts: state.messages.map(m=>m.role+':'+m.text.slice(0,30))})`);
  assert.equal(st.active, 'rpt-locked', '已绑定服务端身份');
  assert.equal(st.confirmed, true, '锁定状态随权威状态绑定');
  assert.ok(st.msgTexts.join().includes('锁定'), '给出明确锁定提示');
});

test('R08 conflict_missing: 绑定后目标丢失 → 0 次聊天并提示重新选择', async () => {
  const h = await loadPrototype({});
  seedLocalReport(h, { version: 2, active: true, serverId: null });
  routeImport(h, { serverId: 'rpt-identity-test' });
  const withoutCompA = localTemplate();
  withoutCompA.sections = withoutCompA.sections.filter((s) => s.id !== 'comp-a');
  routeServerReport(h, { serverId: 'rpt-identity-test', version: 1, template: withoutCompA });
  routeSession(h, { serverId: 'rpt-identity-test' });
  const stream = routeStream(h);

  await evalIn(h, `sendReportAssistant('把第一段文字改成蓝色')`);
  assert.equal(stream.count, 0, '目标丢失：0 次聊天');
  const st = evalIn(h, `({active: state.activeReportId, msgTexts: state.messages.map(m=>m.role+':'+m.text.slice(0,30))})`);
  assert.equal(st.active, 'rpt-identity-test');
  assert.ok(st.msgTexts.join().includes('组件'), '给出目标提示');
});
