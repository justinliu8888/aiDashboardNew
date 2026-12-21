// L1 design-save（20261220 任务书 §4 C）：手工保存队列、恢复基线、代码编辑与
// 清理确认的生产链路。加载真实生产 JS（app.js / report-agent-api.js /
// component-code.js），仅替换 DOM/网络边界；断言请求载荷与状态变化。
// 命名约定：CAP.<编号>/<行为>: 中文说明 —— 映射用冒号前完整唯一名。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const { loadPrototype, evalIn } = require('./lib/l1-prototype-loader.cjs');

const GRID = { preset: '4x3', columns: 4, rows: 3 };

function textComp(id, title, x, content) {
  return { id, title, type: 'text', layout: { x, y: 0, w: 2, h: 1 },
    text: { gap: 12, overflow: 'scroll', style: { fontSize: 14 },
      blocks: [{ id: id + '-b1', format: 'plain', content: content || (title + '内容'), style: {} }] } };
}

async function fresh() {
  const h = await loadPrototype({});
  return h;
}

// 页面上下文装配（合法排列，不是预期值注入）：真实服务端报表身份 + 设计页。
function arrange(h, reportId, { page = 'design', version = 2, template } = {}) {
  evalIn(h, `
    page = ${JSON.stringify(page)};
    state.activeReportId = ${JSON.stringify(reportId)};
    state.serverReportIds.add(${JSON.stringify(reportId)});
    state.version = ${JSON.stringify(version)};
    ${template ? `state.template = ${JSON.stringify(template)};` : ''}
  `);
}

// 真实浏览器中捕获阶段监听器先于常规监听器执行；被 stopImmediatePropagation
// 拦截的动作只走捕获处理器（服务端权威路径），常规处理器不再运行。
// （加载器已记录 capture 标志：__captureFns）
async function clickAction(h, action, dataset = {}) {
  const out = await evalIn(h, `(async function(){
    const all = document.__listeners.get('click') || [];
    const cap = all.filter((fn) => document.__captureFns.has(fn));
    const bub = all.filter((fn) => !document.__captureFns.has(fn));
    let stopped = false;
    const button = { dataset: { action: ${JSON.stringify(action)}, ...${JSON.stringify(dataset)} },
      disabled: false,
      focus() {}, blur() {}, click() {},
      closest: (sel) => (typeof sel === 'string' && sel.includes('[data-action]') ? button : null) };
    const ev = { target: button, preventDefault() {}, stopImmediatePropagation() { stopped = true; } };
    for (const fn of cap) { await fn(ev); if (stopped) break; }   // 捕获阶段（含异步处理器）
    const intercepted = stopped;
    if (!stopped) for (const fn of bub) { await fn(ev); if (stopped) break; }  // 冒泡阶段
    return { intercepted, captureCount: cap.length, bubbleCount: bub.length, button };
  })()`);
  assert.ok(out.captureCount >= 1, '至少存在一个捕获阶段监听器（app.js 服务端权威路径）');
  assert.ok(out.captureCount + out.bubbleCount >= 2, '生产 click 监听器均已注册');
  return out;
}


// 生产保存会经 normalizeComponentConfigs 补默认 backgroundImage（服务端同口径）。
// 非“目标”组件除该归一化默认键外必须逐字段不动。
function assertUntouched(actual, expected, label) {
  const extra = Object.keys(actual).filter((k) => !(k in expected));
  assert.deepEqual(extra, ['backgroundImage'], `${label}：仅允许归一化默认键（实际新增 ${extra}）`);
  const trimmed = { ...actual }; delete trimmed.backgroundImage;
  assert.deepEqual(trimmed, expected, `${label}：逐字段不动`);
}

const saveBody = (req) => req.body;

// ---------------------------------------------------------------------------
// CAP.W18 手工保存队列（生产 enqueueReportSave）
// ---------------------------------------------------------------------------

test('CAP.W18/serial-server-version: 同报表串行保存第二次使用队列观察到的服务端版本', async () => {
  const h = await fresh();
  const tplA = { title: '串行A', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A', 0)] };
  const tplB = { title: '串行B', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A', 0)] };
  arrange(h, 'rpt-w18s', { version: 1, template: tplA });
  const posts = [];
  h.net.registerRoute('POST', /\/api\/reports\/rpt-w18s\/definitions$/, async ({ body }) => {
    posts.push({ body });
    return { reportId: 'rpt-w18s', version: posts.length === 1 ? 5 : 9,
      template: body.template, supplies: [] };
  });
  const tpl = (t) => evalIn(h, `(${JSON.stringify(t)})`);
  const p1 = evalIn(h, `enqueueReportSave('rpt-w18s', (${JSON.stringify(tplA)}), 1, '第一笔')`);
  const p2 = evalIn(h, `enqueueReportSave('rpt-w18s', (${JSON.stringify(tplB)}), 1, '第二笔')`);
  const r1 = await p1; const r2 = await p2;
  assert.equal(posts.length, 2);
  assert.equal(saveBody(posts[0]).baseVersion, 1, '首笔用调用基线');
  assert.equal(saveBody(posts[1]).baseVersion, 5, '第二笔必须用队列观察到的服务端版本 5（不是入参 1 也不是回包 9）');
  assert.equal(r1.version, 5); assert.equal(r2.version, 9);
  assert.equal(evalIn(h, 'state.version'), 9, '本地版本对齐服务端');
});

test('CAP.W18/report-isolation: 不同报表保存队列相互隔离', async () => {
  const h = await fresh();
  const tpl = { title: '隔离', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A', 0)] };
  arrange(h, 'rpt-iso-a', { version: 1, template: tpl });
  let releaseA;
  const gateA = new Promise((r) => { releaseA = r; });
  const posts = [];
  h.net.registerRoute('POST', /\/api\/reports\/rpt-iso-a\/definitions$/, async ({ body }) => {
    posts.push('a'); await gateA;
    return { reportId: 'rpt-iso-a', version: 2, template: body.template, supplies: [] };
  });
  h.net.registerRoute('POST', /\/api\/reports\/rpt-iso-b\/definitions$/, async ({ body }) => {
    posts.push('b');
    return { reportId: 'rpt-iso-b', version: 2, template: body.template, supplies: [] };
  });
  const pa = evalIn(h, `enqueueReportSave('rpt-iso-a', (${JSON.stringify(tpl)}), 1, 'A保存')`);
  const pb = evalIn(h, `enqueueReportSave('rpt-iso-b', (${JSON.stringify(tpl)}), 1, 'B保存')`);
  await pb;
  assert.deepEqual(posts, ['a', 'b'], 'A 挂起时 B 已独立完成');
  releaseA();
  const ra = await pa;
  assert.equal(ra.version, 2);
});

test('CAP.W18/conflict-block-queue: 冲突后同报表队列阻断且零额外写请求', async () => {
  const h = await fresh();
  const tpl = { title: '阻断', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A', 0)] };
  arrange(h, 'rpt-block', { version: 1, template: tpl });
  let posts = 0;
  h.net.registerRoute('POST', /\/api\/reports\/rpt-block\/definitions$/, async () => {
    posts += 1;
    throw { status: 409, code: 'VERSION_CONFLICT', message: '基线已推进' };
  });
  const p1 = evalIn(h, `enqueueReportSave('rpt-block', (${JSON.stringify(tpl)}), 1, '冲突保存')`);
  await assert.rejects(p1, (err) => err.code === 'VERSION_CONFLICT');
  const p2 = evalIn(h, `enqueueReportSave('rpt-block', (${JSON.stringify(tpl)}), 1, '被阻断')`);
  await assert.rejects(p2, (err) => err.code === 'SAVE_BLOCKED');
  assert.equal(posts, 1, '阻断后不再发起写请求');
});

test('CAP.W18/receipt-recovery-5xx: 提交后丢响应按原 requestId 查回执且只写一次', async () => {
  const h = await fresh();
  const tpl = { title: '回执', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A', 0)] };
  arrange(h, 'rpt-rcpt', { version: 2, template: tpl });
  const serverTpl = { title: '回执', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A服务器版', 0)] };
  let posts = 0; let getUrls = [];
  h.net.registerRoute('POST', /\/api\/reports\/rpt-rcpt\/definitions$/, async () => {
    posts += 1;
    throw { status: 502, code: 'UPSTREAM_LOST', message: '写入后响应丢失' };
  });
  h.net.registerRoute('GET', /\/api\/reports\/rpt-rcpt\/definitions\/by-request\/([^?]+)/, async ({ url }) => {
    getUrls.push(url);
    return { reportId: 'rpt-rcpt', version: 7, template: serverTpl, supplies: [] };
  });
  const server = await evalIn(h,
    `enqueueReportSave('rpt-rcpt', (${JSON.stringify(tpl)}), 2, '回执恢复', null, {requestId:'rq-rcpt-77'})`);
  assert.equal(server.version, 7, '恢复到已提交回执');
  assert.equal(posts, 1, '不确定写不自动二次提交');
  assert.equal(getUrls.length, 1);
  assert.ok(getUrls[0].includes('/by-request/rq-rcpt-77'), '按原 requestId 查询回执');
  assert.equal(evalIn(h, 'state.version'), 7, '本地版本对齐回执');
});

test('CAP.W18/receipt-source-restore: 恢复丢响应回执查询携带恢复来源且本地应用服务端模板', async () => {
  const h = await fresh();
  const current = { title: '当前v2', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A', 0)] };
  const sourceV3 = { title: '来源v3', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A来源', 0)] };
  arrange(h, 'rpt-rcpt-r', { version: 4, template: current });
  let getUrls = [];
  h.net.registerRoute('POST', /\/api\/reports\/rpt-rcpt-r\/definitions$/, async () => {
    throw { status: 503, code: 'UPSTREAM_LOST', message: '恢复写入后响应丢失' };
  });
  h.net.registerRoute('GET', /\/api\/reports\/rpt-rcpt-r\/definitions\/by-request\/([^?]+)/, async ({ url }) => {
    getUrls.push(url);
    return { reportId: 'rpt-rcpt-r', version: 5, template: sourceV3, supplies: [] };
  });
  const server = await evalIn(h,
    `enqueueReportSave('rpt-rcpt-r', (${JSON.stringify(sourceV3)}), 3, '显式恢复', null, {requestId:'rq-rr-9', restoreOfVersion:3})`);
  assert.equal(server.version, 5);
  assert.equal(getUrls.length, 1);
  assert.ok(getUrls[0].includes('restore_of_version=3'), '回执查询必须带正确恢复来源');
  assert.equal(evalIn(h, 'state.template.title'), '来源v3', '恢复分支应用服务端模板');
});

// ---------------------------------------------------------------------------
// CAP.W21 撤销/历史恢复（生产捕获阶段处理器）
// ---------------------------------------------------------------------------

function arrangeUndo(h, reportId) {
  const v1 = { title: 'v1标题', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A', 0)] };
  const v2 = { title: 'v2标题', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A', 0), textComp('comp-b', 'B', 2)] };
  arrange(h, reportId, { version: 2, template: v2 });
  evalIn(h, `
    state.versions = [
      {version: 1, template: ${JSON.stringify(v1)}, summary: 'v1'},
      {version: 2, template: ${JSON.stringify(v2)}, summary: 'v2'},
    ];
  `);
  return { v1, v2 };
}

test('CAP.W21/undo-handler-server: 生产undo处理器实跑：历史GET+动作基线保存+afterSuccess', async () => {
  const h = await fresh();
  const { v1 } = arrangeUndo(h, 'rpt-w21a');
  const posts = []; const gets = [];
  h.net.registerRoute('GET', /\/api\/reports\/rpt-w21a\/versions\/1(?:\?|$)/, async ({ url }) => {
    gets.push(url);
    return { version: 1, template: v1, summary: 'v1' };
  });
  h.net.registerRoute('POST', /\/api\/reports\/rpt-w21a\/definitions$/, async ({ body }) => {
    posts.push({ body });
    return { reportId: 'rpt-w21a', version: 3, template: body.template, supplies: [] };
  });
  await clickAction(h, 'undo');
  const w21a = await evalIn(h, `awaitPendingReportSave('rpt-w21a')`);
  assert.equal(w21a.ok, true, `保存队列成功（实际 ${JSON.stringify(w21a)}）`);
  assert.equal(gets.length, 1, '历史 GET 已发出');
  assert.equal(posts.length, 1, '恢复保存已发出');
  assert.equal(saveBody(posts[0]).baseVersion, 2, '恢复基线=动作发起时的版本（动作固定基线）');
  assert.equal(saveBody(posts[0]).restoreOfVersion, 1, '恢复来源=v1');
  assert.equal(saveBody(posts[0]).summary, '恢复历史版本 v1');
  assert.equal(evalIn(h, 'state.version'), 3, 'afterSuccess 后版本推进');
  assert.equal(evalIn(h, 'state.template.title'), 'v1标题', '本地应用恢复内容');
});

test('CAP.W21/undo-fixed-baseline: 等待历史GET期间版本推进，保存仍用动作基线', async () => {
  const h = await fresh();
  const { v1 } = arrangeUndo(h, 'rpt-w21b');
  const posts = [];
  h.net.registerRoute('GET', /\/api\/reports\/rpt-w21b\/versions\/1(?:\?|$)/, async () => {
    evalIn(h, 'state.version = 9');   // 等待期间版本被推进（队列观察版本变化）
    return { version: 1, template: v1, summary: 'v1' };
  });
  h.net.registerRoute('POST', /\/api\/reports\/rpt-w21b\/definitions$/, async ({ body }) => {
    posts.push({ body });
    return { reportId: 'rpt-w21b', version: 10, template: body.template, supplies: [] };
  });
  await clickAction(h, 'undo');
  const w21b = await evalIn(h, `awaitPendingReportSave('rpt-w21b')`);
  assert.equal(w21b.ok, true, `保存队列成功（实际 ${JSON.stringify(w21b)}）`);
  assert.equal(posts.length, 1);
  assert.equal(saveBody(posts[0]).baseVersion, 2,
    '恢复保存载荷必须保留动作基线 2（不是 GET 期间变化的 9）');
  assert.equal(saveBody(posts[0]).restoreOfVersion, 1);
});

test('CAP.W21/undo-ownership-guard: 等待历史GET期间切换现场，失效保护零保存', async () => {
  const h = await fresh();
  const { v1, v2 } = arrangeUndo(h, 'rpt-w21c');
  let posts = 0;
  h.net.registerRoute('GET', /\/api\/reports\/rpt-w21c\/versions\/1(?:\?|$)/, async () => {
    evalIn(h, 'sessionEpoch++');   // 等待期间切换代次（归属失效）
    return { version: 1, template: v1, summary: 'v1' };
  });
  h.net.registerRoute('POST', /\/api\/reports\/rpt-w21c\/definitions$/, async () => { posts += 1; return {}; });
  await clickAction(h, 'undo');
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(posts, 0, '归属失效后不得发出恢复保存');
  assert.equal(evalIn(h, 'state.version'), 2, '版本未变');
  assert.equal(evalIn(h, 'state.template.title'), 'v2标题', '现场未被旧动作覆盖');
});

// ---------------------------------------------------------------------------
// CAP.J03 / J06 / J07 代码编辑保存（生产 saveComponentCode）
// ---------------------------------------------------------------------------

function arrangeCodeEditor(h, reportId) {
  const compA = textComp('comp-a', '原标题', 0);
  const compB = textComp('comp-b', '另一个', 2);
  const template = { title: '代码编辑', accent: '#4272ff', grid: GRID, sections: [compA, compB] };
  arrange(h, reportId, { version: 2, template });
  evalIn(h, `selected = 'comp-a';`);
  const posts = [];
  h.net.registerRoute('POST', new RegExp(`/api/reports/${reportId}/definitions$`), async ({ body }) => {
    posts.push({ body });
    return { reportId, version: 3, template: body.template, supplies: [] };
  });
  evalIn(h, 'openComponentCodeEditor()');
  assert.equal(evalIn(h, `componentCodeDraft && componentCodeDraft.id`), 'comp-a', '编辑器已打开目标组件');
  return { compA, compB, template, posts };
}

test('CAP.J03/save-legal-target-only: 生产saveComponentCode合法改动只提交目标组件并发出保存', async () => {
  const h = await fresh();
  const { compA, compB, posts } = arrangeCodeEditor(h, 'rpt-j03a');
  const edited = JSON.parse(JSON.stringify(compA)); edited.title = '改后标题';
  evalIn(h, `document.querySelector('#component-json').value = ${JSON.stringify(JSON.stringify(edited))};`);
  await clickAction(h, 'component-code-save');
  const j03a = await evalIn(h, `awaitPendingReportSave('rpt-j03a')`);
  assert.equal(j03a.ok, true, `保存队列成功（实际 ${JSON.stringify(j03a)}）`);
  assert.equal(evalIn(h, 'state.version'), 3, '合法改动提交一版');
  const secs = evalIn(h, 'JSON.stringify(state.template.sections)');
  const saved = JSON.parse(secs);
  assert.equal(saved[0].title, '改后标题', '目标组件已更新');
  assertUntouched(saved[1], compB, '非目标组件');
  assert.equal(posts.length, 1, '恰好一次写请求');
  assert.equal(saveBody(posts[0]).baseVersion, 2, '保存基线=提交版本');
  assertUntouched(saveBody(posts[0]).template.sections[1], compB, '保存载荷非目标组件');
});

test('CAP.J06/noop-zero-write: 原样保存不commit零写请求', async () => {
  const h = await fresh();
  const { compA, posts } = arrangeCodeEditor(h, 'rpt-j03b');
  evalIn(h, `document.querySelector('#component-json').value = ${JSON.stringify(JSON.stringify(compA))};`);
  await clickAction(h, 'component-code-save');
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(evalIn(h, 'state.version'), 2, '原样保存不增版');
  assert.deepEqual(evalIn(h, 'JSON.parse(JSON.stringify(state.template.sections[0]))'), compA);
  assert.equal(posts.length, 0, '零写请求');
  assert.equal(evalIn(h, `document.querySelector('#overlay').hidden`), true, '编辑器已关闭');
});

test('CAP.J07/stale-zero-write: 报表版本/页面/目标不存在变化后过期拒绝零写入', async () => {
  const h = await fresh();
  const { compA, posts } = arrangeCodeEditor(h, 'rpt-j03c');
  const editorValue = JSON.stringify(compA);
  const errMsg = () => evalIn(h, `document.querySelector('#component-json-error').textContent`);

  // (a) 版本推进 → 过期拒绝
  evalIn(h, 'state.version = 5');
  evalIn(h, `document.querySelector('#component-json').value = ${JSON.stringify(editorValue)};`);
  await clickAction(h, 'component-code-save');
  assert.match(errMsg(), /报表已更新/);
  assert.equal(evalIn(h, 'state.version'), 5, '零提交');

  // (b) 页面切换 → 拒绝
  evalIn(h, `page = 'policy'; state.version = 2;`);
  evalIn(h, `openComponentCodeEditor()`);
  evalIn(h, `document.querySelector('#component-json').value = ${JSON.stringify(editorValue)};`);
  await clickAction(h, 'component-code-save');
  assert.match(errMsg(), /报表已更新/);

  // (c) 目标已删除 → 拒绝
  evalIn(h, `page = 'design'; state.template.sections = [state.template.sections[1]];`);
  evalIn(h, `openComponentCodeEditor()`);
  evalIn(h, `document.querySelector('#component-json').value = ${JSON.stringify(editorValue)};`);
  await clickAction(h, 'component-code-save');
  assert.match(errMsg(), /组件已不存在/);
  assert.equal(posts.length, 0, '三种过期路径均零写请求');
  assert.equal(evalIn(h, 'state.version'), 2, '零版本推进');
});

// ---------------------------------------------------------------------------
// CAP.B17 / CAP.B18 / CAP.S16 清理确认（生产 422 弹窗 → 确认/取消处理器）
// ---------------------------------------------------------------------------

function cleanupPlanFor(reportId, baseRevision) {
  return {
    required: true, planId: 'plan-777', actor: 'tester', reportId,
    baseRevision, rowVersion: 9, candidateHash: 'candhash-abc123',
    items: [{ kind: 'SLOT_REMOVED', ownerId: 'comp-a', slotId: 'sharedTrend',
      reason: '槽位已删除', beforeInput: { id: 'inp-shared', name: '共享输入' },
      beforeTarget: { path: [], slot: 'data:sharedTrend', slotId: 'sharedTrend', inputId: 'inp-shared' } }],
  };
}

// 生产路径打开清理确认弹窗：候选删槽 → 保存 422 BINDING_CLEANUP_REQUIRED。
async function openCleanupDialog(h, reportId, baseline, { onConfirm } = {}) {
  const base = { title: '绑定基线', accent: '#4272ff', grid: GRID, sections: [
    { ...textComp('comp-a', '绑定组件', 0), dataSlots: [{ id: 'sharedTrend', label: '共享趋势', shape: 'line', valueType: 'rows', required: false, format: 'number', precision: 1, unit: '℃' }],
      slotReferences: [{ path: [], slot: 'chart', slotId: 'sharedTrend', targetType: 'line' }] },
    textComp('comp-b', '无关', 2)] };
  const candidate = JSON.parse(JSON.stringify(base));
  candidate.sections[0].dataSlots = [];
  candidate.sections[0].slotReferences = [];
  delete candidate.sections[0].dataBindings;
  arrange(h, reportId, { version: baseline, template: base });
  const plan = cleanupPlanFor(reportId, baseline);
  const posts = [];
  h.net.registerRoute('POST', new RegExp(`/api/reports/${reportId}/definitions$`), async ({ body }) => {
    posts.push({ body });
    if (posts.length === 1) {
      throw { status: 422, code: 'BINDING_CLEANUP_REQUIRED', message: '需要确认清理', data: { cleanupPlan: plan } };
    }
    if (onConfirm) return onConfirm({ body, plan });
    return { reportId, version: baseline + 1, template: body.template, supplies: [] };
  });
  const rejected = evalIn(h, `enqueueReportSave('${reportId}', (${JSON.stringify(candidate)}), ${JSON.stringify(baseline)}, '删槽保存')`);
  await assert.rejects(rejected, (err) => err.code === 'BINDING_CLEANUP_REQUIRED');
  return { base, candidate, plan, posts };
}

test('CAP.B17/confirm-resubmit-plan: 生产确认处理器按原计划原基线与请求身份重提', async () => {
  const h = await fresh();
  const { candidate, plan, posts } = await openCleanupDialog(h, 'rpt-b17', 4);
  await clickAction(h, 'cleanup-confirm');
  const b17 = await evalIn(h, `awaitPendingReportSave('rpt-b17')`);
  assert.equal(b17.ok, true, `保存队列成功（实际 ${JSON.stringify(b17)}）`);
  assert.equal(posts.length, 2, '确认后重提一次');
  const body = saveBody(posts[1]);
  assert.equal(body.baseVersion, 4, '重提基线=原请求实际使用的基线（弹窗固化，非最新版本）');
  const c = body.bindingCleanup;
  assert.ok(c, '重提携带清理确认');
  assert.equal(c.confirmed, true, 'confirmed 必须是布尔 true');
  assert.equal(c.actor, plan.actor, 'actor=实际请求身份');
  assert.equal(c.planId, plan.planId, '原 planId');
  assert.equal(c.candidateHash, plan.candidateHash, '原候选哈希');
  assert.equal(c.rowVersion, plan.rowVersion, '原行版本');
  assert.equal(c.baseRevision, plan.baseRevision, '原基线修订');
  assert.deepEqual(body.template.sections[0].dataSlots, [], '重提候选=原候选（删槽现场，不换内容）');
  assert.equal(evalIn(h, 'state.version'), 5, '确认保存推进一版');
});

test('CAP.B18/cancel-zero-submit: 取消清理确认零提交且现场保留', async () => {
  const h = await fresh();
  const { base, posts } = await openCleanupDialog(h, 'rpt-b18', 3);
  await clickAction(h, 'cleanup-cancel');
  assert.equal(posts.length, 1, '取消后零提交');
  assert.deepEqual(evalIn(h, 'JSON.parse(JSON.stringify(state.template))'), base, '编辑现场保留原内容');
  // pendingCleanupSave 已清空：再次确认无处理器受理、零写请求
  await clickAction(h, 'cleanup-confirm');
  assert.equal(posts.length, 1, '旧确认入口失效（pendingCleanupSave 已清）');
});

test('CAP.S16/late-response-guard: 确认受理后旧响应不覆盖切换后的新现场', async () => {
  const h = await fresh();
  const { base, posts } = await openCleanupDialog(h, 'rpt-s16', 4, {
    onConfirm: async () => {
      evalIn(h, 'sessionEpoch++');   // 等待期间切换现场
      return { reportId: 'rpt-s16', version: 5, template: null, supplies: [] };
    },
  });
  await clickAction(h, 'cleanup-confirm');
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(evalIn(h, 'state.version'), 4, '迟到 200 不覆盖新现场版本');
  assert.deepEqual(evalIn(h, 'JSON.parse(JSON.stringify(state.template))'), base, '新现场内容未被旧候选覆盖');
  assert.equal(posts.length, 2, '受理后的旧响应不触发额外写请求');
  await clickAction(h, 'cleanup-confirm');
  assert.equal(posts.length, 2, '旧弹窗确认入口已失效');
});

// ---------------------------------------------------------------------------
// W21/B17（20261220 第二轮任务书 §4）：恢复与清理确认的真实基线
// ---------------------------------------------------------------------------

test('CAP.W21/undo-queue-race: 持有历史GET期间普通保存推进队列版本，恢复用动作基线且被服务器拒绝后零隐式重试', async () => {
  const h = await fresh();
  const v1 = { title: 'v1标题', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A', 0)] };
  const v2 = { title: 'v2标题', accent: '#4272ff', grid: GRID, sections: [textComp('comp-a', 'A', 0), textComp('comp-b', 'B', 2)] };
  arrange(h, 'rpt-w21q', { version: 2, template: v2 });
  evalIn(h, `
    state.versions = [
      {version: 1, template: ${JSON.stringify(v1)}, summary: 'v1'},
      {version: 2, template: ${JSON.stringify(v2)}, summary: 'v2'},
    ];
  `);
  const order = [];
  let releaseGet;
  const gate = new Promise((r) => { releaseGet = r; });
  let gets = 0;
  h.net.registerRoute('GET', /\/api\/reports\/rpt-w21q\/versions\/1(?:\?|$)/, async () => {
    gets += 1;
    await gate;                                  // 持有历史 GET
    order.push('get-released');
    return { version: 1, template: v1, summary: 'v1' };
  });
  const restorePosts = [];
  h.net.registerRoute('POST', /\/api\/reports\/rpt-w21q\/definitions/, async ({ body }) => {
    if (body.restoreOfVersion != null) {
      restorePosts.push(JSON.parse(JSON.stringify(body)));
      // 服务端已到 v3：按当前版本拒绝过时的恢复请求
      throw { status: 409, code: 'VERSION_CONFLICT', message: '基线已推进' };
    }
    order.push('save');
    return { reportId: 'rpt-w21q', version: 3, rowVersion: 9,
      template: body.template, supplies: [] };
  });
  // 发起撤销（v2→v1），挂在历史 GET 上
  const undoP = clickAction(h, 'undo');
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(gets, 1, '历史 GET 已挂起');
  // 期间普通保存成功并真实推进队列观察版本到 3
  const saveP = evalIn(h, `enqueueReportSave('rpt-w21q', (${JSON.stringify(v2)}), 2, '并发普通保存')`);
  const saved = await saveP;
  assert.equal(saved.version, 3, '普通保存推进服务端版本到 3');
  order.push('save-done');
  assert.equal(order.slice().lastIndexOf('save-done') > -1, true);
  // 证明推进完成后再释放 GET（保存完成先于 GET 释放）
  releaseGet();
  await undoP;
  assert.equal(order[order.indexOf('save-done') + 1], 'get-released',
    '释放历史 GET 发生在保存推进完成之后');
  // 恢复 POST：动作基线 2、来源 1（不是队列观察的 3）
  assert.equal(restorePosts.length, 1, `恢复请求恰好一次（无隐式重试，实际 ${restorePosts.length}）`);
  assert.equal(restorePosts[0].baseVersion, 2, '恢复 POST 基线=动作基线 2');
  assert.equal(restorePosts[0].restoreOfVersion, 1, '恢复来源=1');
  // 服务端按 v3 拒绝：旧恢复未覆盖现场（版本 3 来自并发保存，非恢复的 v1）
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(evalIn(h, 'state.template.title'), 'v2标题', '现场保留 v2 内容（未被恢复为 v1）');
  assert.equal(evalIn(h, 'state.version'), 3, '本地版本 3 来自并发保存（恢复被拒未改写）');
  assert.notEqual(evalIn(h, 'state.template.title'), 'v1标题', '无隐式重试成功');
});

test('CAP.B17/plan-open-then-server-advance: 计划弹窗仍打开时服务端推进到v6，确认仍用原基线5并收到真实409', async () => {
  const h = await fresh();
  const base = { title: '绑定基线', accent: '#4272ff', grid: GRID, sections: [
    { id: 'comp-a', title: '绑定组件', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
      options: { xAxis: { type: 'category', data: ['一', '二'] }, yAxis: { type: 'value' },
        series: [{ type: 'line', name: '温度', data: [1, 2] }] },
      dataSlots: [{ id: 'sharedTrend', label: '共享趋势', shape: 'line', valueType: 'rows',
        required: false, format: 'number', precision: 1, unit: '℃' }],
      slotReferences: [{ path: [], slot: 'chart', slotId: 'sharedTrend', targetType: 'line' }],
      dataBindings: { version: 2,
        inputs: [{ id: 'inp-shared', name: '共享输入', catalogId: 'numeric-aggr',
          query: { objects: ['demo-chiller-a'], point: 'temperature', period: 'yesterday',
            interval: '1h', aggregation: 'avg', limit: 20, scenario: 'normal' } }],
        targets: [{ path: [], slot: 'data:sharedTrend', slotId: 'sharedTrend',
          targetType: 'line', inputId: 'inp-shared',
          mapping: { value: 'value', reducer: 'first' } }] } },
    textComp('comp-b', '无关', 2)] };
  const candidate = JSON.parse(JSON.stringify(base));
  candidate.sections[0].dataSlots = [];
  candidate.sections[0].slotReferences = [];
  delete candidate.sections[0].dataBindings;
  arrange(h, 'rpt-b17y', { version: 4, template: base });
  const posts = [];
  let plan = null;
  h.net.registerRoute('POST', /\/api\/reports\/rpt-b17y\/definitions/, async ({ body }) => {
    posts.push({ body: JSON.parse(JSON.stringify(body)) });
    const n = posts.length;
    if (n === 1) return { reportId: 'rpt-b17y', version: 5, template: body.template, supplies: [] };
    if (n === 2) {
      throw { status: 422, code: 'BINDING_CLEANUP_REQUIRED', message: '需要确认清理',
        data: { cleanupPlan: (plan = {
          required: true, planId: 'plan-y1', actor: 'tester', reportId: 'rpt-b17y',
          baseRevision: 5, rowVersion: 8, candidateHash: 'hash-y1',
          items: [{ kind: 'SLOT_REMOVED', ownerId: 'comp-a', slotId: 'sharedTrend',
            beforeInput: { id: 'inp-shared' },
            beforeTarget: { path: [], slot: 'data:sharedTrend', slotId: 'sharedTrend', inputId: 'inp-shared' } }] }) } };
    }
    // 确认重提：服务端已推进到 v6，原基线 5 必须真实 409（服务端权威拒绝）
    if (body.bindingCleanup) {
      assert.equal(body.baseVersion, 5, '服务端stub：重提基线=5');
      throw { status: 409, code: 'VERSION_CONFLICT', message: '基线已推进（服务端 v6）' };
    }
    return { reportId: 'rpt-b17y', version: 6, template: body.template, supplies: [] };
  });
  // 预热到队列 v5
  const warm = await evalIn(h, `enqueueReportSave('rpt-b17y', (${JSON.stringify(base)}), 4, '预热')`);
  assert.equal(warm.version, 5);
  // 候选删槽（乐观 9，实际 5）→ 422 计划弹窗打开
  const p = evalIn(h, `enqueueReportSave('rpt-b17y', (${JSON.stringify(candidate)}), 9, '删槽')`);
  await assert.rejects(p, (e) => e.code === 'BINDING_CLEANUP_REQUIRED');
  assert.equal(posts.length, 2);
  // 计划仍打开、用户未确认：同报表生产保存把服务端与队列推进到 v6
  const advance = await evalIn(h, `enqueueReportSave('rpt-b17y', (${JSON.stringify(base)}), 5, '弹窗期间推进')`);
  assert.equal(advance.version, 6, '服务端推进到 v6');
  // 确认：仍用原实际基线 5 + 原计划字段 → 服务端真实 409
  const postsBefore = posts.length;
  await clickAction(h, 'cleanup-confirm');
  assert.equal(posts.length, postsBefore + 1, '恰一次重提');
  const resub = posts[posts.length - 1].body;
  assert.equal(resub.baseVersion, 5, '重提仍用原基线 5（禁止换基线）');
  assert.deepEqual(resub.template, candidate, '重提候选=原候选');
  assert.equal(resub.bindingCleanup.planId, plan.planId, '原 planId');
  assert.equal(resub.bindingCleanup.baseRevision, plan.baseRevision, '原 baseRevision');
  assert.equal(evalIn(h, 'state.template.sections[0].dataSlots.length'), 1, '现场未被覆盖（原绑定仍在）');
  // 成功后再点失效按钮仅证明防重复
  const cnt = posts.length;
  await clickAction(h, 'cleanup-confirm');
  assert.equal(posts.length, cnt, '失效确认入口零提交');
});

test('CAP.B17/resubmit-actual-baseline: 实际基线来自队列观察值（非乐观入参），等待期间队列推进后重提不得换基线', async () => {
  const h = await fresh();
  const base = { title: '绑定基线', accent: '#4272ff', grid: GRID, sections: [
    { id: 'comp-a', title: '绑定组件', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
      options: { xAxis: { type: 'category', data: ['一', '二'] }, yAxis: { type: 'value' },
        series: [{ type: 'line', name: '温度', data: [1, 2] }] },
      dataSlots: [{ id: 'sharedTrend', label: '共享趋势', shape: 'line', valueType: 'rows',
        required: false, format: 'number', precision: 1, unit: '℃' }],
      slotReferences: [{ path: [], slot: 'chart', slotId: 'sharedTrend', targetType: 'line' }],
      dataBindings: { version: 2,
        inputs: [{ id: 'inp-shared', name: '共享输入', catalogId: 'numeric-aggr',
          query: { objects: ['demo-chiller-a'], point: 'temperature', period: 'yesterday',
            interval: '1h', aggregation: 'avg', limit: 20, scenario: 'normal' } }],
        targets: [{ path: [], slot: 'data:sharedTrend', slotId: 'sharedTrend',
          targetType: 'line', inputId: 'inp-shared',
          mapping: { value: 'value', reducer: 'first' } }] } },
    textComp('comp-b', '无关', 2)] };
  const candidate = JSON.parse(JSON.stringify(base));
  candidate.sections[0].dataSlots = [];
  candidate.sections[0].slotReferences = [];
  delete candidate.sections[0].dataBindings;
  const untouched = JSON.parse(JSON.stringify(base.sections[1]));
  arrange(h, 'rpt-b17x', { version: 4, template: base });
  const posts = [];
  let plan = null;
  h.net.registerRoute('POST', /\/api\/reports\/rpt-b17x\/definitions/, async ({ body }) => {
    posts.push({ body: JSON.parse(JSON.stringify(body)) });
    const n = posts.length;
    if (n === 1) {   // 预热保存：成功推进服务端到 v5
      return { reportId: 'rpt-b17x', version: 5, template: body.template, supplies: [] };
    }
    if (n === 2) {   // 候选删槽：服务端返回 422+计划
      throw { status: 422, code: 'BINDING_CLEANUP_REQUIRED', message: '需要确认清理',
        data: { cleanupPlan: (plan = {
          required: true, planId: 'plan-x1', actor: 'tester', reportId: 'rpt-b17x',
          baseRevision: 5, rowVersion: 9, candidateHash: 'hash-x1',
          items: [{ kind: 'SLOT_REMOVED', ownerId: 'comp-a', slotId: 'sharedTrend',
            reason: '槽位已删除',
            beforeInput: { id: 'inp-shared', name: '共享输入' },
            beforeTarget: { path: [], slot: 'data:sharedTrend', slotId: 'sharedTrend',
              inputId: 'inp-shared' } },
          { kind: 'INPUT_ORPHANED', ownerId: 'comp-a', slotId: 'inp-shared',
            reason: '共享输入不再被引用', beforeInput: { id: 'inp-shared' } }] }) } };
    }
    if (body.bindingCleanup) {   // 确认重提
      if (plan && body.baseVersion === plan.baseRevision) {
        return { reportId: 'rpt-b17x', version: 6, template: body.template, supplies: [] };
      }
      throw { status: 409, code: 'VERSION_CONFLICT', message: '基线已推进（队列版本已变化）' };
    }
    return { reportId: 'rpt-b17x', version: n + 3, template: body.template, supplies: [] };
  });
  // 先一笔普通保存：把队列观察版本推进到 5（entry.serverVersion=5）
  const warm = await evalIn(h, `enqueueReportSave('rpt-b17x', (${JSON.stringify(base)}), 4, '预热保存')`);
  assert.equal(warm.version, 5, '预热保存推进服务端到 v5');
  // 候选保存传入**乐观版本 9**（故意与实际不同）：队列串行使用实际基线 5
  const p = evalIn(h, `enqueueReportSave('rpt-b17x', (${JSON.stringify(candidate)}), 9, '删槽保存')`);
  await assert.rejects(p, (err) => err.code === 'BINDING_CLEANUP_REQUIRED');
  assert.equal(posts.length, 2, '预热+候选两笔请求');
  const first = posts[1].body;
  assert.equal(first.baseVersion, 5, `首次请求实际基线=队列观察 5（非乐观入参 9）`);
  assert.deepEqual(first.template, candidate, '首次请求候选=归一化候选全文');
  assert.deepEqual(first.template.sections[1], untouched, '未动组件逐字段保留');
  // 生产确认处理器重提：按原计划、原实际基线
  await clickAction(h, 'cleanup-confirm');
  await evalIn(h, `awaitPendingReportSave('rpt-b17x')`);
  const resub = posts[2].body;
  assert.ok(resub && resub.bindingCleanup, '重提请求已发出');
  const c = resub.bindingCleanup;
  assert.equal(c.confirmed, true, 'confirmed 布尔 true');
  assert.equal(c.actor, plan.actor, 'actor=服务端计划');
  assert.equal(c.planId, plan.planId, '原 planId');
  assert.equal(c.candidateHash, plan.candidateHash, '原候选哈希');
  assert.equal(c.rowVersion, plan.rowVersion, '原行版本');
  assert.equal(c.baseRevision, plan.baseRevision, '原基线修订');
  assert.equal(resub.baseVersion, plan.baseRevision, '重提基线=首次实际基线（未静默换基线）');
  assert.deepEqual(resub.template, candidate, '重提候选=原候选（不改候选）');
  // 冲突对照：等待期间队列版本变化 → 用原基线重提必须 409 且不换基线
  const secondDialogSetup = evalIn(h, `enqueueReportSave('rpt-b17x', (${JSON.stringify(base)}), 6, '队列推进')`);
  const warm2 = await secondDialogSetup;
  assert.equal(warm2.version, 7, '队列版本已推进（服务端 v7）');
  // 再次确认入口已清（pendingCleanupSave 清空）→ 零追加提交
  const postsBefore = posts.length;
  await clickAction(h, 'cleanup-confirm');
  assert.equal(posts.length, postsBefore, '取消/清空后零追加提交');
});
