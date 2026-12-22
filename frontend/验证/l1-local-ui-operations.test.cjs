// L1 local UI operations（复审 F02/F05/F06 修订版）：不再有“找不到函数就正常返回”/
// 恒真断言/测试内重写业务逻辑。所有断言都调用生产函数或生产注册的监听器：
// - D 组：生产 saveCustomCatalog（custom-catalog.js）保存/校验/冲突/多行语义
// - P 组：生产 switchAssistantMode、workspace-panels 尺寸函数与 keydown/dblclick、
//         app.js keydown（Enter/Shift+Enter/isComposing）、Escape、window resize
// - S 组：生产 generateSlotsFromTargets / slotContracts / checkSlotContract
// - B 组：生产 queryBindingInputs（含 error 包装与签名），bindingRows 仅作底座
// 替身只替换 DOM/存储/网络边界；预期值独立给出。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const { loadPrototype, evalIn, dispatch } = require('./lib/l1-prototype-loader.cjs');

let h;
test.before(async () => {
  h = await loadPrototype({});
});

const run = (code) => evalIn(h, code);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function dispatchDoc(type, event) { return dispatch(h.sandbox.document, type, event); }
function dispatchWin(type, event) { return dispatch(h.sandbox, type, event); }
async function until(fn, ms = 8000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    if (fn()) return true;
    await sleep(25);
  }
  return fn();
}

// 播种一个活动本地报表 + 助手路由（sendReportAssistant 全链可到 stream POST）
function seedActiveReport({ localId = 'POL-L1P05', selected = 'comp-a' } = {}) {
  const tpl = {
    title: '机房能耗日报', accent: '#4272ff',
    grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [
      { id: 'comp-a', title: '趋势A', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
        options: { xAxis: { type: 'category', data: ['甲'] }, yAxis: { type: 'value' },
                   series: [{ type: 'line', name: '温度', data: [1] }] } },
      { id: 'comp-b', title: '文本B', type: 'text', layout: { x: 2, y: 0, w: 2, h: 1 } },
    ],
  };
  run(`
    (function(){
      const tpl = ${JSON.stringify(tpl)};
      state.policies = [{ id: ${JSON.stringify(localId)}, code: 'energy_daily', name: tpl.title,
        trigger: '手动', version: 'v2 / 草稿', status: '草稿', result: '--' }];
      state.designs = { ${JSON.stringify(localId)}: {
        template: JSON.parse(JSON.stringify(tpl)),
        versions: [{ version: 1, template: JSON.parse(JSON.stringify(tpl)), summary: 'v1', time: 't' },
                   { version: 2, template: JSON.parse(JSON.stringify(tpl)), summary: 'v2', time: 't' }],
        confirmed: false, version: 2, messages: [], designStep: 4,
        assistant: { activeMode: 'component', selectedId: ${JSON.stringify(selected)},
                     component: null, data: null } }};
      state.activeReportId = ${JSON.stringify(localId)};
      state.template = JSON.parse(JSON.stringify(tpl));
      state.version = 2; state.confirmed = false;
      state.versions = state.designs[${JSON.stringify(localId)}].versions;
      state.messages = [];
      state.reportImportMap = {}; state.serverReportIds = new Set();
      selected = ${JSON.stringify(selected)};
      bootReady = true;
      serverModeInfo = { agentImpl: 'fake', implLabel: '规则演示', modelAvailable: true, missingConfig: [], model: 'fake' };
      resetReportAssistant();
    })()
  `);
}

function routeAssistantChain(serverId) {
  h.net.registerRoute('POST', /\/api\/reports\/import$/, async () => (
    { reportId: serverId, imported: true, version: 1, definitionHash: 'hash-p05' }));
  h.net.registerRoute('GET', new RegExp(`/api/reports/${serverId}(\\?|$)`), async () => ({
    reportId: serverId, name: '机房能耗日报', owner: 'tester', version: 1, confirmed: false,
    template: run(`JSON.parse(JSON.stringify(state.template))`),
    supplies: [], versions: [{ version: 1, summary: '服务端 v1', created_at: '2026-12-16T00:00:00+08:00' }],
    pendingProposal: null,
  }));
  h.net.registerRoute('GET', new RegExp(`/api/reports/${serverId}/component/session(\\?|$)`), async () => (
    { sessionId: 's-p05', reportVersion: 1, messages: [], pendingProposal: null, activeRequest: null }));
  h.net.registerRoute('POST', /\/component\/chat\/stream$/, async ({ url, body }) => {
    const envelopeBase = { traceId: 'trace-p05', clientMessageId: body.clientMessageId,
      requestId: 'req-p05', sessionId: 's-p05', reportId: serverId, targetId: body.targetId, elapsedMs: 5 };
    return { __sse: [
      { event: 'stage', data: { ...envelopeBase, seq: 1, data: { stage: 'request_claimed', status: 'ok', summary: '已认领' } } },
      { event: 'final', data: { ...envelopeBase, seq: 2, data: { requestId: 'req-p05', status: 'COMPLETED',
        reply: '已生成草案，请预览确认。', question: null,
        proposal: { proposalId: 'prop-p05', proposalRevision: 1, targetId: body.targetId,
          targetLabel: body.targetId, baseVersion: 1, summary: '草案', simulated: true },
        traceId: 'trace-p05' } } },
    ] };
  });
}

const streamPosts = () => h.net.requests.filter((r) => r.method === 'POST' && /\/component\/chat\/stream/.test(r.url));

// 合成键盘/指针事件对象（发给生产监听器；target 具备生产代码可能调用的最小面）
function synthTarget(overrides = {}) {
  return { id: '', value: '', dataset: {}, matches: () => false, closest: () => null,
           focus() {}, blur() {}, click() {}, ...overrides };
}
function keyEvent({ target, key, shiftKey = false, isComposing = false } = {}) {
  const prevented = [];
  return { target, key, shiftKey, isComposing,
           preventDefault: () => prevented.push(key), stopImmediatePropagation() {}, __prevented: prevented };
}

// ---------------------------------------------------------------------------
// D 数据目录元数据（生产 data-catalog.js / custom-catalog.js）
// ---------------------------------------------------------------------------
const D_JS = {
  // 生产保存入口：FormData 替身 + customCatalogDraft + 表单错误元素
  prep: (formValues, draft) => `
    (function(){
      globalThis.FormData = function FakeFormData(){ this.get = (k) => (${JSON.stringify(formValues)})[k] ?? null; };
      customCatalogDraft = ${draft};
      const errEl = document.querySelector('#custom-catalog-error');
      errEl.textContent = '';
      const storageBefore = localStorage.getItem(CUSTOM_CATALOG_KEY);
      saveCustomCatalog({ __form: true });
      return JSON.stringify({
        error: errEl.textContent,
        storage: localStorage.getItem(CUSTOM_CATALOG_KEY),
        storageBefore,
        catalog: REPORT_DATA_CATALOG.filter(c => c.root === 'composite').map(c => ({id: c.id, name: c.name, apis: c.apis, fields: c.fields})),
      });
    })()`,
};

function restoreCatalog(snapshot) {
  run(`
    (function(){
      REPORT_DATA_CATALOG.splice(0, REPORT_DATA_CATALOG.length, ...${JSON.stringify(snapshot)});
      localStorage.removeItem(CUSTOM_CATALOG_KEY);
      customCatalogDraft = null;
    })()`);
}
const catalogSnapshot = () => JSON.parse(run('JSON.stringify(REPORT_DATA_CATALOG)'));

test('CAP.D01-D03/catalog-read: 生产目录可读、分类/详情字段完整', () => {
  const parsed = JSON.parse(run(`
    (function(){
      const catalog = REPORT_DATA_CATALOG;
      const numeric = catalog.find(c => c.id === 'numeric-aggr');
      return JSON.stringify({
        count: catalog.length,
        numeric: !!numeric,
        numericFields: numeric ? Object.keys(numeric) : [],
        hasName: numeric && typeof numeric.name === 'string',
      });
    })()`));
  assert.ok(parsed.count >= 6, '内置目录多项');
  assert.ok(parsed.numeric, 'numeric-aggr 存在');
  assert.equal(parsed.hasName, true);
});

test('CAP.D04/custom-save: 生产 saveCustomCatalog 合法新增真实保存并可读回', () => {
  const snapshot = catalogSnapshot();
  try {
    const draft = `reportCatalogItem('','composite','自定义业务X','custom','业务说明',[],[],[],[],[{name:'v',type:'number',unit:'',meaning:'统计值'}])`;
    const parsed = JSON.parse(run(D_JS.prep({
      id: 'biz-x', name: '自定义业务X', category: 'custom', description: '业务说明',
      apis: 'GET /a', dimensions: '设备', usage: '日报', limits: '口径',
    }, draft)));
    assert.equal(parsed.error, '', '合法新增无错误');
    const stored = JSON.parse(parsed.storage);
    assert.ok(stored.some((c) => c.id === 'biz-x'), '保存真实落到存储');
    assert.ok(parsed.catalog.some((c) => c.id === 'biz-x'), '内存目录已更新');
    assert.equal(stored.find((c) => c.id === 'biz-x').apis[0], 'GET /a');
  } finally { restoreCatalog(snapshot); }
});

test('CAP.D05/custom-edit: 编辑保留ID只改目标；改ID与基线漂移被生产拒绝', () => {
  const snapshot = catalogSnapshot();
  try {
    // 先合法新增 biz-1，再走编辑路径（草稿只建一次，baseSignature 冻结在打开时点）
    run(D_JS.prep({ id: 'biz-1', name: '业务一', category: 'custom', description: '说明',
      apis: '', dimensions: '', usage: '', limits: '' },
      `reportCatalogItem('','composite','业务一','custom','说明',[],[],[],[],[{name:'v',type:'number',unit:'',meaning:'统计'}])`));
    run(`globalThis.__d05draft = (function(){ const item=REPORT_DATA_CATALOG.find(c=>c.id==='biz-1');
      const d=reportCatalogItem('biz-1',item.root,item.name,item.category,item.description,item.apis,item.dimensions,item.usage,item.limits,JSON.parse(JSON.stringify(item.fields)));
      d.originalId='biz-1'; d.baseSignature=JSON.stringify(item); return d; })()`);
    const edit = JSON.parse(run(D_JS.prep({ id: 'biz-1', name: '业务一改', category: 'custom',
      description: '说明', apis: '', dimensions: '', usage: '', limits: '' }, 'globalThis.__d05draft')));
    assert.equal(edit.error, '', '合法编辑无错误');
    assert.equal(JSON.parse(edit.storage).find((c) => c.id === 'biz-1').name, '业务一改', '只改目标名称');
    // 编辑态改 ID → 生产拒绝
    const idChanged = JSON.parse(run(D_JS.prep({ id: 'biz-2', name: '业务一改', category: 'custom',
      description: '说明', apis: '', dimensions: '', usage: '', limits: '' }, 'globalThis.__d05draft')));
    assert.match(idChanged.error, /已有目录标识不可修改/);
    // 基线漂移（目录被并发改动）→ 生产拒绝
    run(`(function(){ const c=REPORT_DATA_CATALOG.find(x=>x.id==='biz-1'); c.name='被人改动'; })()`);
    const drift = JSON.parse(run(D_JS.prep({ id: 'biz-1', name: '业务一改', category: 'custom',
      description: '说明', apis: '', dimensions: '', usage: '', limits: '' }, 'globalThis.__d05draft')));
    assert.match(drift.error, /目录已发生变化/);
  } finally { restoreCatalog(snapshot); run('globalThis.__d05draft = null'); }
});

test('CAP.D06/fields-edit: 生产 lines() 多行语义——去重/去空白/保序', () => {
  const snapshot = catalogSnapshot();
  try {
    const parsed = JSON.parse(run(D_JS.prep({ id: 'biz-lines', name: '多行业务', category: 'custom',
      description: '说明',
      apis: 'GET /a\nGET /b\n\n GET /a  \nGET /c', dimensions: '设备\n\n设备', usage: '', limits: '' },
      `reportCatalogItem('','composite','多行业务','custom','说明',[],[],[],[],[{name:'v',type:'number',unit:'',meaning:'统计'}])`)));
    assert.equal(parsed.error, '');
    const item = JSON.parse(parsed.storage).find((c) => c.id === 'biz-lines');
    assert.deepEqual(item.apis, ['GET /a', 'GET /b', 'GET /c'], '去重去空白保序');
    assert.deepEqual(item.dimensions, ['设备'], '维度同样多行语义');
    assert.deepEqual(item.usage, []);
  } finally { restoreCatalog(snapshot); }
});

test('CAP.D07/add-field: 生产 add-field/remove-field 数量边界与至少一字段', () => {
  // 50 上限
  run(`customCatalogDraft = reportCatalogItem('','composite','边界','custom','说明',[],[],[],[],
    Array.from({length: 50}, (_, i) => ({name: 'f'+i, type: 'number', unit: '', meaning: 'm'})))`);
  const mkButton = (action) => ({ dataset: { catalogAction: action },
    closest: (s) => (s.includes('data-catalog-action') ? mkButton(action) : null) });
  dispatchDoc('click', { target: mkButton('add-field') });
  const atCap = JSON.parse(run(`JSON.stringify({n: customCatalogDraft.fields.length,
    err: document.querySelector('#custom-catalog-error').textContent})`));
  assert.equal(atCap.n, 50, '到达 50 上限');
  assert.match(atCap.err, /最多添加 50 个字段/);
  // 至少一字段：remove-field 在 1 个时不动
  run(`customCatalogDraft.fields = customCatalogDraft.fields.slice(0, 1);
      document.querySelector('#custom-catalog-error').textContent = '';`);
  dispatchDoc('click', { target: mkButton('remove-field') });
  const one = JSON.parse(run(`JSON.stringify({n: customCatalogDraft.fields.length})`));
  assert.equal(one.n, 1, '至少保留一个字段');
  // 2 个时 remove-field 生效
  run(`customCatalogDraft.fields.push({name:'g', type:'text', unit:'', meaning:'m'})`);
  dispatchDoc('click', { target: mkButton('remove-field') });
  assert.equal(JSON.parse(run(`JSON.stringify({n: customCatalogDraft.fields.length})`)).n, 1, '正常移除一个字段');
  run('customCatalogDraft = null');
  // 空字段保存被拒
  const snapshot = catalogSnapshot();
  try {
    const parsed = JSON.parse(run(D_JS.prep({ id: 'biz-nof', name: '无字段', category: 'custom',
      description: '说明', apis: '', dimensions: '', usage: '', limits: '' },
      `reportCatalogItem('','composite','无字段','custom','说明',[],[],[],[],[])`)));
    assert.match(parsed.error, /请填写业务名称|至少/);
    assert.equal(JSON.parse(parsed.storage || '[]').filter((c) => c.id === 'biz-nof').length, 0, '未保存');
  } finally { restoreCatalog(snapshot); }
});

test('CAP.D08/field-types: 生产逐字段独立检查（类型枚举/语义缺失/字段重名）', () => {
  const snapshot = catalogSnapshot();
  const cases = [
    [{ name: 'v', type: 'float', unit: '', meaning: 'm' }, /字段名称、类型和业务语义必须填写完整/],
    [{ name: 'v', type: 'number', unit: '', meaning: '' }, /字段名称、类型和业务语义必须填写完整/],
    [null, /字段名称不可重复/], // 重名字段单独构造
  ];
  try {
    for (const [field, pattern] of cases) {
      const draft = field === null
        ? `reportCatalogItem('','composite','重名','custom','说明',[],[],[],[],[{name:'v',type:'number',unit:'',meaning:'m'},{name:'v',type:'text',unit:'',meaning:'m'}])`
        : `reportCatalogItem('','composite','字段检查','custom','说明',[],[],[],[],[${JSON.stringify(field)}])`;
      const parsed = JSON.parse(run(D_JS.prep({ id: 'biz-ft', name: '字段检查', category: 'custom',
        description: '说明', apis: '', dimensions: '', usage: '', limits: '' }, draft)));
      assert.match(parsed.error, pattern, `字段 ${JSON.stringify(field)} 应被拒`);
    }
  } finally { restoreCatalog(snapshot); }
});

test('CAP.D09/duplicate-id: 重复ID/重名被生产拒绝且不覆盖原件（存储不变）', () => {
  const snapshot = catalogSnapshot();
  try {
    run(D_JS.prep({ id: 'biz-9', name: '原件', category: 'custom', description: '说明',
      apis: '', dimensions: '', usage: '', limits: '' },
      `reportCatalogItem('','composite','原件','custom','说明',[],[],[],[],[{name:'v',type:'number',unit:'',meaning:'m'}])`));
    const before = run('localStorage.getItem(CUSTOM_CATALOG_KEY)');
    const dupId = JSON.parse(run(D_JS.prep({ id: 'biz-9', name: '另一个名字', category: 'custom',
      description: '说明', apis: '', dimensions: '', usage: '', limits: '' },
      `reportCatalogItem('','composite','另一个名字','custom','说明',[],[],[],[],[{name:'v',type:'number',unit:'',meaning:'m'}])`)));
    assert.match(dupId.error, /目录标识已存在/);
    assert.equal(dupId.storage, before, '存储未被覆盖');
    const dupName = JSON.parse(run(D_JS.prep({ id: 'biz-10', name: '原件', category: 'custom',
      description: '说明', apis: '', dimensions: '', usage: '', limits: '' },
      `reportCatalogItem('','composite','重名尝试','custom','说明',[],[],[],[],[{name:'v',type:'number',unit:'',meaning:'m'}])`)));
    assert.match(dupName.error, /自定义业务名称已存在/);
    assert.equal(dupName.storage, before, '存储未被覆盖');
    // 与内置目录撞 ID 同样拒绝
    const dupBuiltin = JSON.parse(run(D_JS.prep({ id: 'numeric-aggr', name: '撞内置', category: 'custom',
      description: '说明', apis: '', dimensions: '', usage: '', limits: '' },
      `reportCatalogItem('','composite','撞内置','custom','说明',[],[],[],[],[{name:'v',type:'number',unit:'',meaning:'m'}])`)));
    assert.match(dupBuiltin.error, /目录标识已存在/);
  } finally { restoreCatalog(snapshot); }
});

test('CAP.D10/unsaved-confirm: 未保存离开需确认；取消则保留草稿不暗写', () => {
  run(`
    (function(){
      const item = {id:'biz-d10', root:'composite', name:'草稿件', category:'custom', description:'d',
        apis:[],dimensions:[],usage:[],limits:[],fields:[{name:'v',type:'number',unit:'',meaning:'m'}]};
      customCatalogDraft = JSON.parse(JSON.stringify(item));
      customCatalogDraft.inline = true;
      customCatalogDraft.dirty = true;
      customCatalogDraft.originalId = 'biz-d10';
      customCatalogDraft.baseSignature = JSON.stringify(item);
    })()`);
  const before = run('localStorage.getItem(CUSTOM_CATALOG_KEY)');
  const target = synthTarget({ dataset: { catalogItem: 'biz-d10' },
    closest: (sel) => (sel.includes('[data-catalog-item]') ? target : null) });
  run(`globalThis.confirm = () => false;`);   // 用户取消
  dispatchDoc('click', { target, preventDefault() {}, stopImmediatePropagation() {} });
  const kept = run(`JSON.stringify({kept: !!customCatalogDraft, dirty: customCatalogDraft && customCatalogDraft.dirty})`);
  assert.deepEqual(JSON.parse(kept), { kept: true, dirty: true }, '取消后草稿与脏标记保留');
  assert.equal(run('localStorage.getItem(CUSTOM_CATALOG_KEY)'), before, '未暗写存储');
  run(`globalThis.confirm = () => true;`);    // 用户确认放弃（点击别的目录项触发离开）
  const navTarget = synthTarget({ dataset: { nav: 'catalog' },
    closest: (sel) => (sel.includes('[data-nav]') ? navTarget : null) });
  dispatchDoc('click', { target: navTarget, preventDefault() {}, stopImmediatePropagation() {} });
  assert.equal(run('customCatalogDraft === null'), true, '确认后草稿清空');
});

test('CAP.D11/stale-storage: 陈旧存储写入不会静默合并（保存以内存目录为准整体覆盖）', () => {
  const snapshot = catalogSnapshot();
  try {
    // 模拟另一窗口留下的陈旧存储（缺 biz-9、含已删除项）
    run(`
      localStorage.setItem(CUSTOM_CATALOG_KEY, JSON.stringify([
        {id:'biz-stale', root:'composite', name:'陈旧项', category:'custom', description:'d',
         apis:[],dimensions:[],usage:[],limits:[],fields:[{name:'v',type:'number',unit:'',meaning:'m'}]}
      ]));`);
    // 内存目录当前不含 biz-stale；新增 biz-live 后保存 → 存储整体为内存目录+新项
    const parsed = JSON.parse(run(D_JS.prep({ id: 'biz-live', name: '在册项', category: 'custom',
      description: '说明', apis: '', dimensions: '', usage: '', limits: '' },
      `reportCatalogItem('','composite','在册项','custom','说明',[],[],[],[],[{name:'v',type:'number',unit:'',meaning:'m'}])`)));
    assert.equal(parsed.error, '');
    const stored = JSON.parse(parsed.storage).map((c) => c.id);
    assert.ok(stored.includes('biz-live'), '新项在册');
    assert.ok(!stored.includes('biz-stale'), '陈旧项未复活（无静默合并）');
  } finally { restoreCatalog(snapshot); }
});

test('CAP.D12/local-boundary: localStorage 元数据边界（非服务器归档）', () => {
  const parsed = JSON.parse(run(`
    (function(){
      localStorage.setItem(CUSTOM_CATALOG_KEY, JSON.stringify([{id:'biz-1', root:'composite', name:'本地', category:'custom', description:'d', apis:[],dimensions:[],usage:[],limits:[],fields:[{name:'v',type:'number',unit:'',meaning:'m'}]}]));
      const local = JSON.parse(localStorage.getItem(CUSTOM_CATALOG_KEY));
      const serverIds = REPORT_DATA_CATALOG.filter(c => c.root !== 'composite').map(c => c.id);
      return JSON.stringify({localCount: local.length, serverHasBiz1: serverIds.includes('biz-1')});
    })()`));
  assert.equal(parsed.localCount, 1);
  assert.equal(parsed.serverHasBiz1, false, '本地自定义条目不是服务器归档');
  run('localStorage.removeItem(CUSTOM_CATALOG_KEY)');
});

// ---------------------------------------------------------------------------
// P 面板/输入（生产 workspace-panels.js / data-binding.js / app.js 真实函数与监听器）
// ---------------------------------------------------------------------------
test('CAP.P01/mode-tabs: 生产 switchAssistantMode 组件/数据页签状态与会话隔离', () => {
  seedActiveReport({});
  const out = run(`
    (function(){
      const a = ensureReportAssistant();
      appendAssistantMessage('component', '组件会话消息', '');
      const before = {tab: inspectorActiveTab, active: a.activeMode, compMsgs: assistantMessages('component').length};
      switchAssistantMode('data');
      const afterData = {tab: inspectorActiveTab, active: a.activeMode, dataMsgs: assistantMessages('data').length};
      const compMsgsKept = assistantMessages('component').length;
      // 数据模式下改选组件：选择更新，页签不回跳
      selectReportComponent('comp-b');
      const selInData = {selected, selectedId: ensureReportAssistant().selectedId, tab: inspectorActiveTab};
      switchAssistantMode('component');
      const back = {tab: inspectorActiveTab, active: ensureReportAssistant().activeMode};
      return JSON.stringify({before, afterData, compMsgsKept, selInData, back});
    })()`);
  const parsed = JSON.parse(out);
  assert.deepEqual(parsed.before, {tab: 'component', active: 'component', compMsgs: 1});
  assert.deepEqual(parsed.afterData, {tab: 'data', active: 'data', dataMsgs: 1}, '数据模式切换且数据会话独立（仅出厂引导，未被组件会话污染）');
  assert.equal(parsed.compMsgsKept, 1, '组件会话消息不丢');
  assert.deepEqual(parsed.selInData, {selected: 'comp-b', selectedId: 'comp-b', tab: 'data'}, '数据模式下选择照常更新');
  assert.deepEqual(parsed.back, {tab: 'component', active: 'component'}, '切回组件模式');
});

test('CAP.P02/collapse: 生产 setInspectorCollapsed 折叠/展开并持久化', () => {
  const out = run(`
    (function(){
      setInspectorCollapsed(true);
      const collapsed = {flag: inspectorCollapsed, stored: localStorage.getItem(inspectorCollapsedKey),
                         panelHidden: document.getElementById('inspector-panel').hidden};
      setInspectorCollapsed(false);
      const expanded = {flag: inspectorCollapsed, stored: localStorage.getItem(inspectorCollapsedKey),
                        panelHidden: document.getElementById('inspector-panel').hidden};
      localStorage.removeItem(inspectorCollapsedKey);
      return JSON.stringify({collapsed, expanded});
    })()`);
  const parsed = JSON.parse(out);
  assert.deepEqual(parsed.collapsed, {flag: true, stored: 'true', panelHidden: true});
  assert.deepEqual(parsed.expanded, {flag: false, stored: 'false', panelHidden: false});
});

test('CAP.P03/panel-sizes: 生产 setWorkspacePanelSize/save 持久化尺寸', () => {
  const out = run(`
    (function(){
      localStorage.removeItem(workspacePanelStorageKey);
      const target = document.getElementById('design-inspector');
      setWorkspacePanelSize('sidebar', target, 320);
      const prop = document.documentElement.style.getPropertyValue('--report-panel-sidebar');
      saveWorkspacePanelSizes();
      const stored = JSON.parse(localStorage.getItem(workspacePanelStorageKey) || '{}');
      return JSON.stringify({prop, stored, finite: Number.isFinite(stored.sidebar) && stored.sidebar > 0});
    })()`);
  const parsed = JSON.parse(out);
  assert.equal(parsed.finite, true, '尺寸有限且>0 才入账');
  assert.equal(parsed.prop.endsWith('px'), true);
  run('localStorage.removeItem(workspacePanelStorageKey)');
});

test('CAP.P04/panel-keys: 生产 keydown 16px 步进、Enter/dblclick 复位', () => {
  const out = run(`
    (function(){
      localStorage.removeItem(workspacePanelStorageKey);
      const handle = {
        dataset: {panelResize: 'sidebar'},
        matches: () => false,
        closest: (sel) => (sel.includes('data-panel-resize') ? handle : null),
        focus() {}, setPointerCapture() {}, classList: {add(){}, remove(){}, toggle(){}, contains: () => false},
        addEventListener() {},
      };
      // 处理器按 id 自查目标元素：改写缓存元素的 rect，使其反映当前面板属性
      const target = document.getElementById('design-inspector');
      target.getBoundingClientRect = () => ({
        width: parseFloat(document.documentElement.style.getPropertyValue('--report-panel-sidebar')) || 100,
        height: 40 });
      const ev = (key) => ({target: handle, key, preventDefault() {}, pointerId: 1, isPrimary: true, button: 0});
      // 方向键：x 轴 Right = +16*direction(-1) → 100-16=84
      document.dispatchEvent ? null : null;
      const listeners = document.__listeners.get('keydown') || [];
      for (const fn of listeners) fn(ev('ArrowRight'));
      saveWorkspacePanelSizes();
      const afterKey = JSON.parse(localStorage.getItem(workspacePanelStorageKey));
      for (const fn of document.__listeners.get('keydown') || []) fn(ev('Enter'));   // Enter 复位
      const afterEnter = localStorage.getItem(workspacePanelStorageKey);
      // 双击复位路径
      setWorkspacePanelSize('sidebar', target, 200);
      for (const fn of document.__listeners.get('dblclick') || []) fn({target: handle});
      const afterDbl = document.documentElement.style.getPropertyValue('--report-panel-sidebar');
      localStorage.removeItem(workspacePanelStorageKey);
      return JSON.stringify({afterKey, afterEnter, afterDbl});
    })()`);
  const parsed = JSON.parse(out);
  assert.deepEqual(parsed.afterKey, {sidebar: 84}, 'ArrowRight 16px 步进（方向系数 -1）');
  assert.equal(parsed.afterEnter, '{}', 'Enter 复位后保存的尺寸为空对象（属性已清）');
  assert.equal(parsed.afterDbl, '', '双击复位清样式');
});

test('CAP.P05/enter-send: 生产 keydown——普通 Enter 恰好发送一次且换行完整', async () => {
  seedActiveReport({});
  routeAssistantChain('rpt-l1-p05');
  const textWithNewline = '第一行需求\n第二行补充';
  const chatTarget = synthTarget({ id: 'chat-input', value: textWithNewline });
  assert.equal(streamPosts().length, 0, '前置：未发送');
  // Shift+Enter：不发送
  dispatchDoc('keydown', keyEvent({target: chatTarget, key: 'Enter', shiftKey: true}));
  await sleep(120);
  assert.equal(streamPosts().length, 0, 'Shift+Enter 不发送');
  // 普通 Enter：发送一次
  dispatchDoc('keydown', keyEvent({target: chatTarget, key: 'Enter'}));
  assert.ok(await until(() => streamPosts().length === 1), '普通 Enter 恰好触发一次发送');
  await until(() => run('Boolean(ensureReportAssistant().component.lastFailed) || assistantMessages("component").length > 0'), 8000);
  assert.equal(streamPosts().length, 1, '无重复发送');
  assert.equal(streamPosts()[0].body.message, textWithNewline, '原换行完整送达');
});

test('CAP.P06/composing: 输入法组合态 Enter 不误发送', async () => {
  seedActiveReport({});
  routeAssistantChain('rpt-l1-p06');
  const chatTarget = synthTarget({ id: 'chat-input', value: '候选未确认的温度' });
  const baselineP06 = streamPosts().length;
  dispatchDoc('keydown', keyEvent({target: chatTarget, key: 'Enter', isComposing: true}));
  await sleep(150);
  assert.equal(streamPosts().length, baselineP06, 'isComposing=true 的 Enter 不发送');
  dispatchDoc('keydown', keyEvent({target: chatTarget, key: 'Enter'}));
  assert.ok(await until(() => streamPosts().length === baselineP06 + 1), '候选确认后普通 Enter 正常发送');
});

test('CAP.P07/modal-esc: 生产 modal/close/Escape——打开、Esc 关闭、可重开', () => {
  run(`modal('测试弹窗', '<p>内容</p>', btn('关闭','close'))`);
  const opened = JSON.parse(run(`JSON.stringify({
    title: document.querySelector('#modal-title').textContent,
    overlayShown: !document.querySelector('#overlay').hidden})`));
  dispatchDoc('keydown', keyEvent({target: synthTarget({}), key: 'Escape'}));
  const afterEsc = JSON.parse(run(`JSON.stringify(!document.querySelector('#overlay').hidden)`));
  run(`modal('第二个弹窗', '<p>再开</p>', '')`);
  const reopened = JSON.parse(run(`JSON.stringify(!document.querySelector('#overlay').hidden &&
    document.querySelector('#modal-title').textContent === '第二个弹窗')`));
  dispatchDoc('keydown', keyEvent({target: synthTarget({}), key: 'Escape'}));
  assert.deepEqual(opened, {title: '测试弹窗', overlayShown: true});
  assert.equal(afterEsc, false, 'Esc 关闭弹窗');
  assert.equal(reopened, true, '关闭后可再次打开（状态未坏）');
});

test('CAP.P08/resize: 生产 window resize——取消进行中缩放且输入仍可发送', async () => {
  seedActiveReport({});
  routeAssistantChain('rpt-l1-p08');
  const out = run(`
    (function(){
      try {
      const node = {style: {}, closest: () => null,
        classList: {add(){}, remove(){}, toggle(){}, contains: () => false}};
      const handle = {dataset: {resize: 'e'}, hasPointerCapture: () => false, releasePointerCapture() {}};
      componentResize = {id: 'comp-a', node, handle, pointerId: 7,
        start: {x: 0, y: 0, w: 1, h: 1}, last: {x: 0, y: 0, w: 2, h: 1},
        positions: {}, g: {columns: 4, rows: 3}, clientX: 0, clientY: 0,
        pitchX: 1, pitchY: 1, version: state.version, reportId: state.activeReportId};
      for (const fn of globalThis.__winListeners.get('resize') || []) fn({});
      return JSON.stringify({cancelled: componentResize === null,
        status: document.querySelector('#canvas-resize-status').textContent,
        painted: node.style.gridColumn || ''});
      } catch (e) { return JSON.stringify({err: e.message}); }
    })()`);
  const parsed = JSON.parse(out);
  assert.equal(parsed.cancelled, true, 'resize 取消进行中缩放');
  assert.equal(parsed.painted, '1/span 1', '恢复起始几何（生产格式无空格）');
  const baselineP08 = streamPosts().length;
  const chatTarget = synthTarget({ id: 'chat-input', value: 'resize 后仍可发送' });
  dispatchDoc('keydown', keyEvent({target: chatTarget, key: 'Enter'}));
  assert.ok(await until(() => streamPosts().length === baselineP08 + 1), 'resize 后输入/发送链路仍可达');
});

// ---------------------------------------------------------------------------
// S14–S15（生产 data-slots.js generateSlotsFromTargets / slotContracts / checkSlotContract）
// ---------------------------------------------------------------------------
test('CAP.S15/auto-slots: 生产 generateSlotsFromTargets 按展示目标生成槽与引用', () => {
  const out = run(`
    (function(){
      let comp = normalizeReportComponent({id: 'gen', title: '指标卡', type: 'metrics',
        layout: {x: 0, y: 0, w: 2, h: 1}});
      comp.metrics.items = [
        {id: 'm1', label: '设备总数', value: 1, format: 'number', precision: 0},
        {id: 'm2', label: '运行时长', value: 2, format: 'number', precision: 1},
      ];
      const targetsBefore = displayBindingTargets(comp).map(t => t.key);
      const out1 = generateSlotsFromTargets(comp);
      const slots = out1.dataSlots, refs = out1.slotReferences;
      const shapesOk = slots.every(s => s.shape === 'metric' && s.valueType === 'number' && s.required === true);
      const labels = slots.map(s => s.label);
      const refKeys = refs.map(r => bindingKey(r.path, r.slot));
      const again = generateSlotsFromTargets(out1);
      return JSON.stringify({targetsBefore, slots: slots.map(s => ({id: s.id, shape: s.shape, valueType: s.valueType})),
        shapesOk, labels, refKeys, contractError: validateSlotContract(again),
        noDupAfterRegen: again.dataSlots.length === slots.length && again.slotReferences.length === refs.length});
    })()`);
  const parsed = JSON.parse(out);
  assert.equal(parsed.targetsBefore.length, 2, '两个指标展示目标');
  assert.equal(parsed.slots.length, 2, '每个目标生成一个槽');
  assert.equal(parsed.shapesOk, true, '形状/数据角色/必填正确');
  assert.deepEqual(parsed.labels, ['指标卡 / 设备总数', '指标卡 / 运行时长'], '槽名取展示目标标签（组件标题 / 项目）');
  assert.equal(parsed.contractError, '', '生成结果通过生产槽契约校验');
  assert.equal(parsed.noDupAfterRegen, true, '重复调用不重复生成（已有引用跳过）');
});

test('CAP.S04/format-enum: 生产槽位格式枚举合法值全过、越界/精度错误被拒', () => {
  const out = run(`
    (function(){
      const mk = (slot) => {
        const comp = {id: 'c', title: 't', type: 'metrics', layout: {x:0,y:0,w:1,h:1},
                      metrics: {items: [{id: 'm1', label: 'A', value: 1}]}, dataSlots: [slot], slotReferences: []};
        return validateSlotContract(comp);
      };
      const legal = ['text', 'number', 'integer', 'percent'].map((format) => (
        {format, err: mk({id: 's_' + format, label: '槽', shape: 'metric', valueType: 'number',
                          required: true, format, precision: 0, unit: ''})}));
      const badPrecision = mk({id: 's_p', label: '槽', shape: 'metric', valueType: 'number',
                               required: true, format: 'number', precision: 7, unit: ''});
      const badFormat = mk({id: 's_f', label: '槽', shape: 'metric', valueType: 'number',
                            required: true, format: 'currency', unit: ''});
      return JSON.stringify({legal, badPrecision, badFormat});
    })()`);
  const parsed = JSON.parse(out);
  for (const item of parsed.legal) assert.equal(item.err, '', `格式 ${item.format} 合法`);
  assert.ok(parsed.badPrecision, 'precision 7 被拒');
  assert.ok(parsed.badFormat, '非法格式 currency 被拒');
});

test('CAP.S14/slot-contracts: 生产 slotContracts 返回已声明槽并过契约校验', () => {
  const out = run(`
    (function(){
      let comp = normalizeReportComponent({id: 's14', title: '共享槽', type: 'metrics',
        layout: {x: 0, y: 0, w: 2, h: 1}});
      comp.metrics.items = [{id: 'm1', label: '设备总数', value: 1, format: 'number', precision: 0}];
      generateSlotsFromTargets(comp);
      const contracts = slotContracts(comp);
      return JSON.stringify({count: contracts.length,
        first: contracts[0] && {id: contracts[0].id, label: contracts[0].label, shape: contracts[0].shape},
        error: validateSlotContract(comp)});
    })()`);
  const parsed = JSON.parse(out);
  assert.equal(parsed.count, 1);
  assert.equal(parsed.first.shape, 'metric');
  assert.equal(parsed.error, '');
});

// ---------------------------------------------------------------------------
// B10/B11/B12/B16/B23（生产 bindingRows / queryBindingInputs / updateBindingInputFromText）
// ---------------------------------------------------------------------------
test('CAP.B16/query-all: 生产 queryBindingInputs 逐输入独立查询与 error 包装', async () => {
  seedActiveReport({});
  const out = await run(`
    (async function(){
      const inputs = [
        {id: 'in-ok', name: '正常', catalogId: 'numeric-aggr', query: {objects: ['demo-chiller-a'], point: 'temperature', period: 'yesterday', interval: '1h', aggregation: 'avg', status: 'all', groupBy: 'none', limit: 5, scenario: 'normal'}},
        {id: 'in-empty', name: '空场景', catalogId: 'numeric-aggr', query: {objects: ['demo-chiller-a'], point: 'temperature', period: 'yesterday', interval: '1h', aggregation: 'avg', status: 'all', groupBy: 'none', limit: 5, scenario: 'empty'}},
        {id: 'in-err', name: '错误场景', catalogId: 'numeric-aggr', query: {objects: ['demo-chiller-a'], point: 'temperature', period: 'yesterday', interval: '1h', aggregation: 'avg', status: 'all', groupBy: 'none', limit: 5, scenario: 'error'}},
      ];
      const owner = clone(state.template.sections[0]);
      bindingEditor = {owner, config: {inputs, targets: []}, inputId: 'in-ok',
        results: new Map(), querying: false, targetKey: '', version: state.version,
        reportId: state.activeReportId, proposalId: ''};
      await queryBindingInputs(true);
      const rows = [...bindingEditor.results.entries()].map(([id, r]) => ({
        id, rows: r.rows.length, error: r.error,
        signature: r.signature === bindingQuerySignature(inputs.find(i => i.id === id)),
        duration: typeof r.duration === 'number',
      }));
      bindingEditor = null;
      return JSON.stringify(rows);
    })()`);
  const parsed = JSON.parse(out);
  const ok = parsed.find((x) => x.id === 'in-ok');
  const empty = parsed.find((x) => x.id === 'in-empty');
  const err = parsed.find((x) => x.id === 'in-err');
  assert.ok(ok.rows > 0, '正常输入有数据');
  assert.equal(ok.error, '', '正常输入无错误');
  assert.equal(ok.signature, true, '结果携带该输入的查询签名');
  assert.equal(empty.rows, 0, 'empty 场景 0 行');
  assert.equal(err.error, '样例请求失败，请调整场景后重试', 'error 场景使用生产包装文案');
  assert.equal(err.signature, true, '错误结果同样带签名');
  assert.ok(parsed.every((x) => x.duration), '逐输入记录耗时');
});

test('CAP.B11/status-filter: 生产 bindingRows 状态筛选与源记录可核对', () => {
  const out = run(`
    (function(){
      const input = {id: 'in1', catalogId: 'object-status', query: {objects: ['demo-chiller-a', 'demo-chiller-b'], status: '在线'}};
      const r = bindingRows(input);
      return JSON.stringify({rows: r.rows.map((x) => x.status)});
    })()`);
  const rows = JSON.parse(out).rows;
  assert.ok(rows.length > 0);
  assert.ok(rows.every((s) => s === '在线'), '筛选后全部在线');
});

test('CAP.B12/groupBy: 生产 bindingRows 分组键和值正确（组值=源行真实计数）', () => {
  const parsed = JSON.parse(run(`
    (function(){
      const grouped = bindingRows({id: 'in1', catalogId: 'object-status', query: {objects: ['demo-chiller-a', 'demo-chiller-b'], status: 'all', groupBy: 'status'}});
      // 独立期望：与同输入 groupBy:'none' 的源行逐条聚合（不读取被测实现内部）
      const source = bindingRows({id: 'in1', catalogId: 'object-status', query: {objects: ['demo-chiller-a', 'demo-chiller-b'], status: 'all', groupBy: 'none'}});
      const expect = {};
      for (const r of source.rows) expect[r.status] = (expect[r.status] || 0) + 1;
      return JSON.stringify({rows: grouped.rows, schema: grouped.schema.map(f => f.key), expect});
    })()`));
  assert.ok(parsed.rows.length >= 1, '按 status 分组产出');
  assert.ok(parsed.schema.includes('name') && parsed.schema.includes('count'), '分组键为 name/count');
  const got = {};
  for (const r of parsed.rows) got[r.name] = (got[r.name] || 0) + r.count;
  assert.deepEqual(got, parsed.expect, `每组计数=源行真实计数（组 ${JSON.stringify(got)} vs 期望 ${JSON.stringify(parsed.expect)}）`);
  assert.ok(parsed.rows.every((r) => Number.isInteger(r.count) && r.count >= 1), '计数为正整数');
  // 反例：某组计数被写错（少 1）必须被同一判据发现
  const tampered = {...got};
  const firstKey = Object.keys(tampered)[0];
  tampered[firstKey] = tampered[firstKey] - 1;
  let caught = false;
  try { assert.deepEqual(tampered, parsed.expect); } catch { caught = true; }
  assert.ok(caught, '反例（计数少 1）未被同一判据发现');
});

test('CAP.B10/composite: 生产 bindingRows+签名（composite 目录、确定性）', () => {
  const parsed = JSON.parse(run(`
    (function(){
      const input = {id: 'in1', catalogId: 'charging', query: {objects: ['demo-chiller-a'], status: 'all', groupBy: 'none', limit: 10, scenario: 'normal'}};
      const r = bindingRows(input);
      const sig = bindingQuerySignature(input);
      return JSON.stringify({rows: r.rows.length, sigLen: sig.length, deterministic: sig === bindingQuerySignature(input)});
    })()`));
  assert.ok(parsed.rows > 0);
  assert.equal(parsed.deterministic, true);
});

test('CAP.B23/suggest-draft: 生产 updateBindingInputFromText 建议解析', () => {
  const parsed = JSON.parse(run(`
    (function(){
      const input = {catalogId: 'numeric-aggr', query: defaultBindingQuery('numeric-aggr')};
      const err = updateBindingInputFromText(input, '最近7天运行温度最大值');
      return JSON.stringify({err, period: input.query.period, aggregation: input.query.aggregation, point: input.query.point});
    })()`));
  assert.equal(parsed.err, '');
  assert.equal(parsed.period, 'last7days');
  assert.equal(parsed.aggregation, 'max');
  assert.equal(parsed.point, 'temperature');
});

test('CAP.B23/suggest-invalid: 无关文本建议被生产拒绝并给出示例', () => {
  assert.match(JSON.parse(run(`
    (function(){
      const input = {catalogId: 'numeric-aggr', query: defaultBindingQuery('numeric-aggr')};
      return JSON.stringify({err: updateBindingInputFromText(input, '帮我订机票').slice(0, 30)});
    })()`)).err, /请明确数据主题/);
});

// ---------------------------------------------------------------------------
// 再验收 F10：D02/D03 用生产搜索谓词与详情输出做可区分断言（不再只查目录常量）
// ---------------------------------------------------------------------------
test('CAP.D02/search-predicate: 生产 filteredReportCatalog 按名称/描述/字段命中、空结果与清空恢复', () => {
  const parsed = JSON.parse(run(`
    (function(){
      const probe = REPORT_DATA_CATALOG.find(c => c.fields.length && c.fields[0].meaning) ||
                    REPORT_DATA_CATALOG[0];
      const fieldHit = probe.fields[0].meaning.trim().split(/[，,、;；\s]/)[0];
      const out = {};
      reportCatalogQuery = probe.name.slice(0, 2);            // 名称命中
      out.nameIds = filteredReportCatalog().map(c => c.id);
      reportCatalogQuery = probe.description.slice(0, 4);     // 描述命中
      out.descIds = filteredReportCatalog().map(c => c.id);
      reportCatalogQuery = fieldHit;                          // 字段语义命中
      out.fieldIds = filteredReportCatalog().map(c => c.id);
      reportCatalogQuery = '绝不存在的查询词xyzzy';           // 空结果
      out.emptyIds = filteredReportCatalog().map(c => c.id);
      reportCatalogQuery = '';                                // 清空恢复
      out.restored = filteredReportCatalog().length;
      out.total = REPORT_DATA_CATALOG.length;
      out.probe = {id: probe.id, fieldHit};
      return JSON.stringify(out);
    })()`));
  assert.ok(parsed.nameIds.includes(parsed.probe.id), '名称查询命中目标项');
  assert.ok(parsed.descIds.length >= 1, '描述查询有命中');
  assert.ok(parsed.fieldIds.length >= 1, `字段语义「${parsed.probe.fieldHit}」查询有命中`);
  assert.equal(parsed.emptyIds.length, 0, '无关词零命中');
  assert.equal(parsed.restored, parsed.total, '清空后恢复全目录');
  run(`reportCatalogQuery = ''`);
});

test('CAP.D03/detail-fields: 生产 catalogDetailMarkup 输出规定字段且不串项', () => {
  const parsed = JSON.parse(run(`
    (function(){
      const item = REPORT_DATA_CATALOG.find(c => c.apis.length && c.fields.length &&
        c.dimensions.length && c.usage.length && c.limits.length);
      if (!item) return JSON.stringify({skip: true});
      const markup = catalogDetailMarkup(item);
      const other = REPORT_DATA_CATALOG.find(c => c.id !== item.id && c.apis.length);
      const otherMarkup = catalogDetailMarkup(other);
      return JSON.stringify({
        id: item.id, name: item.name,
        hasId: markup.includes(item.id),
        hasName: markup.includes(item.name),
        hasApi: item.apis.every(a => markup.includes(a)),
        hasDimension: item.dimensions.every(d => markup.includes(d)),
        hasUsage: item.usage.some(u => markup.includes(u)),
        hasField: item.fields.every(f => markup.includes(f.name)),
        hasLimit: item.limits.some(l => markup.includes(l)),
        emptyMarkup: catalogDetailMarkup(null).includes('暂无匹配的数据项'),
        noCross: !otherMarkup.includes(item.apis[0]),
      });
    })()`));
  assert.notEqual(parsed.skip, true, '存在字段齐全的目录项');
  assert.equal(parsed.hasId, true, '目录标识输出');
  assert.equal(parsed.hasName, true, '名称输出');
  assert.equal(parsed.hasApi, true, '来源接口逐条输出');
  assert.equal(parsed.hasDimension, true, '查询维度输出');
  assert.equal(parsed.hasUsage, true, '适用报表输出');
  assert.equal(parsed.hasField, true, '字段与指标逐条输出');
  assert.equal(parsed.hasLimit, true, '口径与限制输出');
  assert.equal(parsed.emptyMarkup, true, '空项占位');
  assert.equal(parsed.noCross, true, '详情不串其它目录项的接口');
});

test('CAP.B24/stale-signature-blocks-apply: 旧签名/失败/空结果不得提交（生产 applyBindingEditor 闸门）', async () => {
  // 场景构造：先经生产 queryBindingInputs 真实查询（签名由生产路径附着），
  // 再按场景扰动该输入的结果；生产闸门决定能否提交。
  seedActiveReport({});
  const scenario = async (patchResult) => JSON.parse(await run(`
    (async function(){
      const owner = clone(state.template.sections[0]);
      owner.dataSlots = [{id:'powerV', label:'功率', shape:'metric', valueType:'number',
        required:false, format:'number', precision:1, unit:'kW', persisted:true}];
      const input = {id:'in1', name:'功率', catalogId:'numeric-aggr',
        query:{objects:['demo-chiller-a'], point:'power', period:'yesterday', interval:'1h',
               aggregation:'avg', status:'all', groupBy:'none', limit:5, scenario:'normal'}};
      const config = {version:2, inputs:[input], targets:[
        {path:[], slot:'data:powerV', slotId:'powerV', inputId:'in1', catalogId:'numeric-aggr',
         mapping:{value:'v', category:'name', reducer:'avg'}}]};
      bindingEditor = {owner, config, inputId:'in1', results:new Map(),
        querying:false, targetKey:'', version:state.version, reportId:state.activeReportId,
        proposalId:''};
      await queryBindingInputs(true);   // 生产查询路径：结果带当次签名
      const fresh = JSON.parse(JSON.stringify(bindingEditor.results.get('in1')));
      const stale = JSON.parse(JSON.stringify(fresh));
      stale.signature = 'sig-stale-000000';
      const r = (${patchResult})(fresh, stale);
      bindingEditor.results.set('in1', r);
      const versionBefore = state.version;
      applyBindingEditor();
      const stillOpen = bindingEditor !== null;
      bindingEditor = null;
      return JSON.stringify({applied: state.version !== versionBefore, stillOpen});
    })()
  `));
  const expectBlocked = async (why, patch) => {
    const out = await scenario(patch);
    assert.equal(out.applied, false, `${why}：不得提交（实际 ${JSON.stringify(out)}）`);
    assert.equal(out.stillOpen, true, `${why}：编辑器保持打开等待重新查询`);
  };
  // ① 旧签名（改条件后不重查）→ 拦截
  await expectBlocked('旧签名结果', (fresh, stale) => stale);
  // ② 失败结果（error 包装）→ 拦截
  await expectBlocked('失败结果', (fresh) => ({...fresh, error: '样例请求失败，请调整场景后重试', rows: []}));
  // ③ 空结果 → 拦截（空结果不能替代有效数据）
  await expectBlocked('空结果', (fresh) => ({...fresh, rows: []}));
  // ④ 新鲜+非空+无错误 → 放行（版本 +1 = commit 真实发生）
  const ok = await scenario((fresh) => fresh);
  assert.equal(ok.applied, true, `新鲜结果应放行（实际 ${JSON.stringify(ok)}）`);
  assert.equal(ok.stillOpen, false, '提交后编辑器关闭');
});
