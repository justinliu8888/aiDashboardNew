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

const FRONTEND_DIR = path.resolve(__dirname, '..', '..');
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

function makeClassList() {
  const set = new Set();
  return {
    add: (...names) => names.forEach((n) => set.add(n)),
    remove: (...names) => names.forEach((n) => set.delete(n)),
    toggle: (n, force) => {
      const target = force === undefined ? !set.has(n) : !!force;
      if (target) set.add(n); else set.delete(n);
      return target;
    },
    contains: (n) => set.has(n),
  };
}

// CSSStyleDeclaration 形替身：workspace-panels 的 setProperty/getPropertyValue/removeProperty
function makeStyleDecl() {
  const props = new Map();
  return {
    getPropertyValue: (k) => (props.has(k) ? props.get(k) : ''),
    setProperty: (k, v) => props.set(String(k), String(v)),
    removeProperty: (k) => props.delete(String(k)),
    getPropertyPriority: () => '',
  };
}

function makeElementStub() {
  const listeners = new Map();
  return {
    innerHTML: '', textContent: '', value: '', hidden: false, disabled: false,
    type: 'text', src: '', href: '', download: '',
    style: makeStyleDecl(), dataset: {},
    classList: makeClassList(),
    addEventListener(type, fn) { (listeners.get(type) || listeners.set(type, []).get(type)).push(fn); },
    removeEventListener(type, fn) { const l = listeners.get(type); if (l) listeners.set(type, l.filter((f) => f !== fn)); },
    __listeners: listeners,
    querySelector: () => makeElementStub(), querySelectorAll: () => [],
    setAttribute() {}, getAttribute: () => null, removeAttribute() {},
    focus() {}, blur() {}, click() {}, select() {},
    setSelectionRange() {}, scrollIntoView() {}, scrollBy() {},
    appendChild() {}, append() {}, replaceChildren() {}, remove() {},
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
  const listeners = new Map();
  const captureFns = new Set();
  const bySelector = (sel) => {
    if (!cache.has(sel)) cache.set(sel, makeElementStub());
    return cache.get(sel);
  };
  const doc = {
    querySelector: bySelector,
    querySelectorAll: () => [],
    getElementById: bySelector,
    addEventListener(type, fn, options) {
      // 记录 capture 标志：真实浏览器中 capture 监听器先于 bubble 执行
      if (options && (options === true || options.capture)) captureFns.add(fn);
      (listeners.get(type) || listeners.set(type, []).get(type)).push(fn);
    },
    removeEventListener(type, fn) { const l = listeners.get(type); if (l) listeners.set(type, l.filter((f) => f !== fn)); },
    __listeners: listeners,
    __captureFns: captureFns,
    createElement: () => makeElementStub(),
    createTextNode: () => ({ textContent: '' }),
    body: Object.assign(makeElementStub(), {}),
    documentElement: makeElementStub(),
    hidden: false, activeElement: null,
    execCommand() { return true; },
  };
  return doc;
}

// 触发生产监听器：capture 先行，其后 bubble；任一监听器调用
// event.stopImmediatePropagation() 即停止后续派发（与浏览器一致）。
function dispatch(domStub, type, event) {
  const list = (domStub.__listeners && domStub.__listeners.get(type)) || [];
  const capture = domStub.__captureFns ? list.filter((fn) => domStub.__captureFns.has(fn)) : [];
  const bubble = domStub.__captureFns ? list.filter((fn) => !domStub.__captureFns.has(fn)) : list;
  let count = 0;
  for (const fn of [...capture, ...bubble]) {
    count += 1;
    fn(event);
    if (event && typeof event.stopImmediatePropagationInvoked === 'function'
        && event.stopImmediatePropagationInvoked()) break;
  }
  return count;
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
      if (result && result.__rawResponse) return result.__rawResponse;   // 网络边界桩：原始响应（如 200 无法解析体）
      return jsonResponse(result === undefined ? {} : result);
    } catch (err) {
      if (err && err.__network) throw err;   // 网络边界桩：真实 TypeError 等原样抛出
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
// IndexedDB 最小替身（image-resources.js 的存储边界；仅 open/transaction/仓库读写。
// 完成/成功回调走宏任务，保证仓库操作先于 transaction.oncomplete 落定。）
// ---------------------------------------------------------------------------

function makeIndexedDB() {
  const databases = new Map();
  return {
    open(name) {
      if (!databases.has(name)) databases.set(name, new Map());
      const stores = databases.get(name);
      const firstOpen = !stores.has('#opened');
      stores.set('#opened', true);
      const request = { result: null, error: null, onsuccess: null, onerror: null, onupgradeneeded: null, onblocked: null };
      setTimeout(() => {
        request.result = dbHandle(stores);
        if (firstOpen && request.onupgradeneeded) request.onupgradeneeded({ target: request });
        if (request.onsuccess) request.onsuccess({ target: request });
      }, 0);
      return request;
    },
  };
}

function dbHandle(stores) {
  return {
    createObjectStore(name) { stores.set(name, new Map()); return { name }; },
    transaction(_name, _mode) {
      const store = stores.get('images') || stores.set('images', new Map()).get('images');
      const objectStore = {
        get(id) { const req = { result: undefined, onsuccess: null, onerror: null }; setTimeout(() => { req.result = store.get(id); }, 0); return req; },
        getAll() { const req = { result: undefined, onsuccess: null, onerror: null }; setTimeout(() => { req.result = [...store.values()]; }, 0); return req; },
        put(value) { const req = { result: undefined, onsuccess: null, onerror: null }; setTimeout(() => { store.set(value.id, value); req.result = value.id; }, 0); return req; },
      };
      const tx = { objectStore: () => objectStore, oncomplete: null, onerror: null, onabort: null };
      // complete 必须晚于请求回调：真实 IDB 中请求结果先于事务 complete 就绪。
      // 此前 1ms 与请求回调（setTimeout 0 在 Node 按 1ms 执行）同档且注册更早，会先触发 → resolve(undefined)。
      setTimeout(() => { if (tx.oncomplete) tx.oncomplete(); }, 5);
      return tx;
    },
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
    AbortController: globalThis.AbortController,
    // FormData 边界桩：生产 submitPublication 用 new FormData(form) 读表单；
    // Node 的 FormData 无法从 DOM 桩构造。测试经 form.__formData 预填字段，
    // 其余（append/get/has/迭代）沿用 Node 原生实现，真实校验/载荷逻辑不受影响。
    FormData: class FormDataStub extends globalThis.FormData {
      constructor(source) {
        if (source && source.__formData) {
          super();
          for (const [k, v] of source.__formData) this.append(k, v);
        } else if (source === undefined || source === null) {
          super();
        } else {
          try { super(source); } catch { super(); }
        }
      }
    },
    Blob: globalThis.Blob, File: globalThis.File,
    localStorage,
    indexedDB: makeIndexedDB(),
    performance: globalThis.performance,
    navigator: { userAgent: 'node-vm' },
    location: { hash: '', replace() {}, reload() {}, assign() {} },
    scrollTo() {}, scrollBy() {}, scroll() {},
    history: { replaceState() {}, pushState() {} },
    document: makeDocumentStub(),
    __winListeners: new Map(),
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
    echarts: { init: () => { const inst = { _o: null, setOption(o) { this._o = o; }, getOption() { return this._o || {}; }, dispose() {} }; return inst; } },
    alert() {}, confirm: () => false, prompt: () => null,
    btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
    atob: (s) => Buffer.from(s, 'base64').toString('binary'),
  };
  sandbox.window = sandbox;
  sandbox.self = sandbox;
  sandbox.globalThis = sandbox;
  // window 级监听器记录（canvas-layout 的 pointermove/resize、image-resources 的 pagehide 等）
  sandbox.addEventListener = (type, fn) => { const l = sandbox.__winListeners; (l.get(type) || l.set(type, []).get(type)).push(fn); };
  sandbox.removeEventListener = (type, fn) => { const l = sandbox.__winListeners.get(type); if (l) sandbox.__winListeners.set(type, l.filter((f) => f !== fn)); };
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

module.exports = { PROTOTYPE_FILES, loadPrototype, evalIn, makeElementStub, makeDocumentStub,
  makeNetwork, makeIndexedDB, dispatch };

function evalIn(h, code) {
  return vm.runInContext(code, h.sandbox, { filename: 'l1-driver.js' });
}
