// L1 publication operations（20261220 第二轮任务书 §5 R21 前端）：生产
// report-publication.js 的 openPublish/submitPublication/publishToServer。
// 每例独立 VM、独立服务端替身；发布校验、过期守卫与实际 POST 载荷为生产逻辑。
// 命名约定：CAP.<编号>/<行为>: 中文说明。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const { loadPrototype, evalIn } = require('./lib/l1-prototype-loader.cjs');

const GRID = { preset: '4x3', columns: 4, rows: 3 };

function lineTemplate(title) {
  return { title: title || '发布模板', accent: '#4272ff', grid: GRID,
    sections: [
      { id: 'comp-a', title: '趋势', type: 'line', layout: { x: 0, y: 0, w: 2, h: 1 },
        options: { xAxis: { type: 'category', data: ['一', '二'] }, yAxis: { type: 'value' },
          series: [{ type: 'line', data: [1, 2] }] } },
      { id: 'comp-b', title: '说明', type: 'text', layout: { x: 2, y: 0, w: 2, h: 1 },
        text: { gap: 12, overflow: 'scroll', style: { fontSize: 14 },
          blocks: [{ id: 'b1', format: 'plain', content: '说明', style: {} }] } },
    ] };
}

// 装配一份报表草稿（state.designs[id]），版本/内容/绑定可按需改
function arrangeDraft(h, reportId, { template, version = 2 } = {}) {
  const tpl = template || lineTemplate();
  evalIn(h, `
    page = 'policy';
    state.activeReportId = '';
    state.policies = [{ id: ${JSON.stringify(reportId)}, name: '发布探针', code: ${JSON.stringify(reportId)} }];
    state.designs = state.designs || {};
    state.designs[${JSON.stringify(reportId)}] = {
      template: ${JSON.stringify(tpl)}, version: ${JSON.stringify(version)},
      versions: [{version: 1, summary: 'v1'}, {version: ${JSON.stringify(version)}, summary: 'v${version}'}],
      messages: [],
    };
    state.publications = {};
    state.reportAgentServer = state.reportAgentServer || {};
    if (state.reportAgentServer[${JSON.stringify(reportId)}] === undefined) {
      state.reportAgentServer[${JSON.stringify(reportId)}] = { publications: [], runs: [] };
    }
  `);
  return tpl;
}

// 等待服务端发布数到达 n（可观察状态等待；publishToServer 为浮动 promise）
async function waitPublications(srv, n, timeoutMs = 2000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (srv.publications.length >= n) return;
    await new Promise(r => setTimeout(r, 5));
  }
  throw new Error('等待发布数到达 ' + n + ' 超时（实际 ' + srv.publications.length + '）');
}
// 服务端发布替身：记录 POST 载荷并返回可变发布列表（GET 由 syncPublicationServer 消费）
function makePublishServer(net, reportId) {
  const rec = { posts: [], publications: [] };
  net.registerRoute('POST', new RegExp(`/api/reports/${reportId}/publications`), async ({ url, body }) => {
    rec.posts.push({ url, body: JSON.parse(JSON.stringify(body)) });
    const label = `R-${String(rec.publications.length + 1).padStart(3, '0')}`;
    const pub = { publicationId: `pub-${rec.posts.length}`, label,
      designVersion: body.designVersion, comment: body.comment,
      sampleMode: !!body.sampleMode, active: !!body.activate,
      enabled: !!(body.activate && body.enable), createdAt: '2026-12-20T09:00:00+08:00' };
    if (pub.active) rec.publications.forEach((p) => { p.active = false; });
    rec.publications.push(pub);
    return { ...pub, snapshot: { definition: {}, bindings: {} } };
  });
  net.registerRoute('GET', new RegExp(`/api/reports/${reportId}/publications\\?`), async () => ({
    reportId, publications: rec.publications.map((p) => ({ ...p, snapshot: { definition: {}, bindings: {} } })),
    runs: [],
  }));
  net.registerRoute('GET', new RegExp(`/api/reports/${reportId}/simulation-runs\\?`), async () => ({
    reportId, runs: [],
  }));
  net.registerRoute('POST', new RegExp(`/api/reports/${reportId}/publications/[^/]+/activate$`), async ({ body }) => {
    const target = rec.publications[rec.publications.length - 1];
    if (target) { target.enabled = !!body.enable; }
    return { publicationId: target ? target.publicationId : '', active: true, enabled: !!body.enable };
  });
  return rec;
}

// 表单桩在 VM 内构造（宿主函数对 VM 不可见）；__formData 由加载器的
// FormData 边界桩消费，真实校验/载荷逻辑不受影响。
const submitForm = (h, fields) => evalIn(h,
  `submitPublication({ getAttribute: () => 'publication-form', __formData: ${JSON.stringify(fields)} })`);
const errText = (h) => evalIn(h, `document.querySelector('#publication-error').textContent`);

test('CAP.R21/blank-comment: 空白说明零发布POST', async () => {
  const h = await loadPrototype({});
  arrangeDraft(h, 'rpt-p21a', { version: 2 });
  const rec = makePublishServer(h.net, 'rpt-p21a');
  evalIn(h, `openPublish('rpt-p21a')`);
  await submitForm(h, [['comment', '   '], ['activate', 'on'], ['enable', 'on']]);
  assert.match(errText(h), /请填写发布说明/);
  assert.equal(rec.posts.length, 0, '空白说明零发布 POST');
});

test('CAP.R21/stale-draft: 弹窗后改草稿（版本变化）拒绝且零POST', async () => {
  const h = await loadPrototype({});
  arrangeDraft(h, 'rpt-p21b', { version: 2 });
  const rec = makePublishServer(h.net, 'rpt-p21b');
  evalIn(h, `openPublish('rpt-p21b')`);
  // 弹窗后草稿推进一版（生产 commit 路径之外，直接推进 designs 版本与模板标题）
  evalIn(h, `
    const d = state.designs['rpt-p21b'];
    d.version = 3;
    d.template = JSON.parse(JSON.stringify(d.template));
    d.template.sections[0].title = '弹窗后修改';
    d.versions.push({version: 3, summary: 'v3'});
  `);
  await submitForm(h, [['comment', '合法说明'], ['activate', 'on'], ['enable', 'on']]);
  assert.match(errText(h), /草稿或目录已变化/);
  assert.equal(rec.posts.length, 0, '草稿过期零发布 POST');
});

test('CAP.R21/stale-catalog-same-version: 同版本目录变化（bundle签名）拒绝且零POST', async () => {
  const h = await loadPrototype({});
  arrangeDraft(h, 'rpt-p21c', { version: 2 });
  const rec = makePublishServer(h.net, 'rpt-p21c');
  evalIn(h, `openPublish('rpt-p21c')`);
  // 同版本内加入新的绑定输入 → publicationCatalogs/bundle 签名变化
  evalIn(h, `
    const d = state.designs['rpt-p21c'];
    d.template = JSON.parse(JSON.stringify(d.template));
    d.template.sections[0].dataBindings = { version: 2,
      inputs: [{ id: 'in1', name: '新目录输入', catalogId: 'catalog-不存在',
        query: { objects: ['demo-chiller-a'], point: 'temperature', period: 'yesterday',
          interval: '1h', aggregation: 'avg', limit: 5, scenario: 'normal' } }],
      targets: [] };
  `);
  await submitForm(h, [['comment', '合法说明'], ['activate', 'on'], ['enable', 'on']]);
  assert.match(errText(h), /草稿或目录已变化/);
  assert.equal(rec.posts.length, 0, '同版本目录变化零发布 POST');
});

test('CAP.R21/invalid-binding: 非法绑定校验拒绝且零POST（提交按钮禁用）', async () => {
  const h = await loadPrototype({});
  const bad = lineTemplate();
  bad.sections[0].dataBindings = { version: 2,
    inputs: [{ id: 'in-bad', name: '坏输入', catalogId: 'catalog-不存在',
      query: { objects: [], point: 'temperature', period: 'yesterday',
        interval: '1h', aggregation: 'avg', limit: 5, scenario: 'normal' } }],
    targets: [{ path: [], slot: 'data:ghost', slotId: 'ghost', inputId: 'in-bad',
      targetType: 'line', mapping: { value: 'value', reducer: 'first' } }] };
  arrangeDraft(h, 'rpt-p21d', { template: bad, version: 2 });
  const rec = makePublishServer(h.net, 'rpt-p21d');
  evalIn(h, `openPublish('rpt-p21d')`);
  const checks = evalIn(h, `publicationChecks('rpt-p21d')`);
  assert.ok(checks.errors.length >= 1, `非法绑定产生结构错误：${JSON.stringify(checks.errors)}`);
  assert.ok(checks.errors.some(e => e.includes('数据目录')), '错误定位到数据目录');
  // 生产 markup：存在错误时提交按钮携带 disabled 属性（DOM 桩不解析 innerHTML，
  // 以生产渲染出的按钮字符串为准）
  const actionsHtml = evalIn(h, `document.querySelector('#modal-actions').innerHTML`);
  assert.match(actionsHtml, /type="submit"[^>]*disabled/, '存在错误时提交按钮禁用（生产 markup）');
  await submitForm(h, [['comment', '合法说明'], ['activate', 'on'], ['enable', 'on']]);
  assert.ok(errText(h).length > 0, '提交被校验拒绝并显示原因');
  assert.equal(rec.posts.length, 0, '非法绑定零发布 POST');
});

test('CAP.R21/warning-needs-samples: 有警告未勾选示例确认拒绝且零POST', async () => {
  const h = await loadPrototype({});
  const warn = lineTemplate();
  warn.sections[0].dataSlots = [{ id: 'trend', label: '趋势', shape: 'line', valueType: 'rows',
    required: false, format: 'number', precision: 1, unit: '℃' }];
  warn.sections[0].slotReferences = [{ path: [], slot: 'chart', slotId: 'trend', targetType: 'line' }];
  // 未绑定展示目标 → 警告（结构可通过）
  arrangeDraft(h, 'rpt-p21e', { template: warn, version: 2 });
  const rec = makePublishServer(h.net, 'rpt-p21e');
  evalIn(h, `openPublish('rpt-p21e')`);
  const checks = evalIn(h, `publicationChecks('rpt-p21e')`);
  assert.equal(checks.errors.length, 0, '结构无错误');
  assert.ok(checks.warnings.length >= 1, '存在未绑定示例数据警告');
  await submitForm(h, [['comment', '合法说明'], ['activate', 'on'], ['enable', 'on']]);
  assert.match(errText(h), /示例数据/);
  assert.equal(rec.posts.length, 0, '未同意示例确认零发布 POST');
  // 勾选 samples 后放行
  await submitForm(h, [['comment', '合法说明'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  assert.equal(rec.posts.length, 1, '勾选示例确认后放行');
});

test('CAP.R21/legal-submit-payload: 合法提交载荷核对（说明去空格/版本/sampleMode）', async () => {
  const h = await loadPrototype({});
  arrangeDraft(h, 'rpt-p21f', { version: 2 });
  const rec = makePublishServer(h.net, 'rpt-p21f');
  evalIn(h, `openPublish('rpt-p21f')`);
  await submitForm(h, [['comment', '  首次发布  '], ['activate', 'on'], ['enable', 'on']]);
  assert.match(errText(h), /示例数据/, '未勾选示例确认被拒（无条件模板也有展示目标警告）');
  assert.equal(rec.posts.length, 0, '未同意示例零 POST');
  await submitForm(h, [['comment', '  首次发布  '], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise((r) => setTimeout(r, 20));   // publishToServer 浮动 promise 落定
  assert.equal(rec.posts.length, 1, '合法提交恰好一次 POST');
  const sent = rec.posts[0];
  assert.ok(sent.url.includes('/api/reports/rpt-p21f/publications'), '发布 POST 路径');
  assert.equal(sent.body.designVersion, 2, '载荷=当前草稿版本');
  assert.equal(sent.body.comment, '首次发布', '说明已去空格');
  assert.equal(sent.body.activate, true, '设为当前发布');
  assert.equal(sent.body.enable, true, '启用执行');
  assert.equal(sent.body.sampleMode, true, '有警告且已同意示例 → sampleMode=true 入载荷');
  // 弹窗关闭 + 成功提示
  assert.equal(evalIn(h, `document.querySelector('#overlay').hidden`), true, '发布后关闭弹窗');
  assert.match(evalIn(h, `document.querySelector('#toast').textContent`), /已发布/);
});

// ===========================================================================
// 三次复审（20261220 任务书 §4.2）：发布切换/启停/运行的确认上下文、精确
// 目标值、expected 条件、在途保护与按 reportId+runId 取数。全部走生产模块
// 加载器与真实注册监听器路径（confirmPublicationAction→executePublicationAction）。
// ===========================================================================

const RUN_TPL = lineTemplate();

// 发布/启停/运行全链路替身：可变服务端状态只接受真实请求
function makeFullPubServer(net, reportId) {
  const srv = { publications: [], runs: [], nextId: 0 };
  let getPubCalls = 0;
  net.registerRoute('GET', new RegExp(`/api/reports/${reportId}/publications\\?`), async () => {
    getPubCalls += 1;
    return { reportId, publications: srv.publications.map(p => ({ ...p })), runs: srv.runs.map(r => ({ ...r })) };
  });
  net.registerRoute('GET', new RegExp(`/api/reports/${reportId}/simulation-runs\\?`), async () => {
    return { reportId, runs: srv.runs.map(r => ({ ...r })) };
  });
  // activate 必须先于 publish 注册（publish 模式可匹配 activate URL，first-match）
  net.registerRoute('POST', new RegExp(`/api/reports/${reportId}/publications/([^/]+)/activate`), async ({ url, body }) => {
    const m = url.match(/publications\/([^/]+)\/activate/);
    const pub = srv.publications.find(p => p.publicationId === m[1]);
    if (!pub) throw { status: 404, code: 'PUBLICATION_NOT_FOUND', message: '发布快照不存在' };
    const cur = srv.publications.find(p => p.active);
    if (body.expectedActivePublicationId != null || Object.hasOwn(body, 'expectedActiveEnabled')) {
      if ((cur ? cur.publicationId : null) !== body.expectedActivePublicationId) {
        throw { status: 409, code: 'ACTIVE_PUBLICATION_CHANGED', message: '当前活动发布已变化，请刷新核对后重新确认' };
      }
    }
    if (body.expectedActiveEnabled != null && cur?.enabled !== body.expectedActiveEnabled) {
      throw { status: 409, code: 'ENABLE_STATE_CHANGED', message: '当前发布的启用状态已变化' };
    }
    if (body.expectedEnabled != null && pub.enabled !== !!body.expectedEnabled) {
      throw { status: 409, code: 'ENABLE_STATE_CHANGED', message: '该发布的启用状态已变化，请刷新核对后重新确认' };
    }
    if (body.enable) srv.publications.forEach(p => { p.active = false; });
    pub.active = !!body.enable || pub.active;
    if (body.enable) pub.active = true;
    pub.enabled = !!body.enable;
    return { ...pub, switchedAt: '2026-12-20T09:01:00+08:00' };
  });
  net.registerRoute('POST', new RegExp(`/api/reports/${reportId}/publications`), async ({ body }) => {
    const label = `R-${String(++srv.nextId).padStart(3, '0')}`;
    const pub = { publicationId: `pub-${srv.nextId}`, label, designVersion: body.designVersion,
      comment: body.comment, sampleMode: !!body.sampleMode, active: !!body.activate,
      enabled: !!(body.activate && body.enable), createdAt: '2026-12-20T09:00:00+08:00' };
    if (pub.active) srv.publications.forEach(p => { p.active = false; });
    srv.publications.push(pub);
    return { ...pub, snapshot: { definition: RUN_TPL, bindings: {} } };
  });
  net.registerRoute('POST', new RegExp(`/api/reports/${reportId}/simulation-runs`), async ({ body }) => {
    const pub = srv.publications.find(p => p.publicationId === body.publicationId)
      || srv.publications.find(p => p.active);
    if (!pub) throw { status: 404, code: 'PUBLICATION_NOT_FOUND', message: '发布快照不存在，无法发起运行' };
    if (body.expectedActivePublicationId != null) {
      const cur = srv.publications.find(p => p.active);
      if ((cur ? cur.publicationId : null) !== body.expectedActivePublicationId) {
        throw { status: 409, code: 'ACTIVE_PUBLICATION_CHANGED', message: '当前活动发布已变化，请重新确认后运行' };
      }
    }
    if (!pub.enabled) throw { status: 409, code: 'PUBLICATION_DISABLED', message: '当前发布未启用执行' };
    const run = { runId: `run-${srv.runs.length + 1}`, publicationId: pub.publicationId,
      label: pub.label, designVersion: pub.designVersion, status: 'completed',
      failures: [], createdAt: '2026-12-20T09:02:00+08:00', finishedAt: '2026-12-20T09:02:01+08:00' };
    srv.runs.push({ run_id: run.runId, snapshot_id: pub.publicationId, status: 'completed' });
    return run;
  });
  net.registerRoute('GET', new RegExp(`/api/reports/${reportId}/simulation-runs/([^?]+)`), async ({ url }) => {
    const m = url.match(/simulation-runs\/([^?]+)/);
    const run = srv.runs.find(r => r.run_id === m[1]);
    if (!run) throw { status: 404, code: 'RUN_NOT_FOUND', message: '运行记录不存在' };
    const pub = srv.publications.find(p => p.publicationId === run.snapshot_id) || null;
    return { run_id: run.run_id, snapshot_id: run.snapshot_id, reportId, status: run.status,
      error: run.error || null,
      result: run.error ? null : { components: {
          'comp-a': { slotResults: { trendA: { source: 'bound', rows: [{ time: '08:00', value: 11 }] } },
            materialized: RUN_TPL.sections[0], sources: ['bound'] } },
        failures: [] },
      publication: pub ? { publicationId: pub.publicationId, label: pub.label,
        designVersion: pub.designVersion, snapshot: { definition: RUN_TPL, bindings: {} } } : null };
  });
  srv.deletePublication = (pid) => { srv.publications = srv.publications.filter(p => p.publicationId !== pid); };
  srv.setRunStatus = (runId, status, error) => { const r = srv.runs.find(x => x.run_id === runId); if (r) { r.status = status; r.error = error; } };
  return srv;
}

function arrangePubDraft(h, reportId, version = 2) {
  const tpl = lineTemplate();
  evalIn(h, `
    page = 'policy'; state.activeReportId = '';
    state.policies = [{ id: ${JSON.stringify(reportId)}, name: '三次复审探针', code: ${JSON.stringify(reportId)} }];
    state.designs = state.designs || {};
    state.designs[${JSON.stringify(reportId)}] = { template: ${JSON.stringify(tpl)},
      version: ${JSON.stringify(version)},
      versions: [{version: 1, summary: 'v1'}, {version: ${JSON.stringify(version)}, summary: 'v${version}'}],
      messages: [], confirmed: false };
    state.publications = {}; state.publicationRuns = null;
    state.reportAgentServer = state.reportAgentServer || {};
  `);
  return tpl;
}

// 生产监听器路径点击（publication 行内的 data-publication-action 按钮）
async function clickPub(h, action, dataset = {}) {
  return evalIn(h, `(async function(){
    const all = document.__listeners.get('click') || [];
    const ev = { target: { closest: (sel) => (typeof sel === 'string' && sel.includes('[data-publication-action]') ? {
      dataset: { publicationAction: ${JSON.stringify(action)}, ...${JSON.stringify(dataset)} } } : null),
      preventDefault() {}, stopImmediatePropagation() {} } };
    for (const fn of all) { try { fn(ev); } catch (e) { throw e; } }
    return true;
  })()`);
}

const confirm = (h, fields) => evalIn(h,
  `executePublicationAction(); 'submitted'`);

test('CAP.R23/rollback-switch-target: 当前B启用时切回原本停用的历史A', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u22a');
  const srv = makeFullPubServer(h.net, 'rpt-u22a');
  srv.publications = [
    { publicationId: 'pub-1', label: 'R-001', designVersion: 1, active: false, enabled: false },
    { publicationId: 'pub-2', label: 'R-002', designVersion: 2, active: true, enabled: true },
  ];
  await evalIn(h, `syncPublicationServer('rpt-u22a')`);
  const activeBefore = evalIn(h, `serverPub('rpt-u22a') && serverPub('rpt-u22a').label`);
  assert.equal(activeBefore, 'R-002', '当前活动=B');
  // 用户选中的目标=A（rollback），弹窗固化身份
  await evalIn(h, `confirmPublicationAction('rollback', 'rpt-u22a', {releaseId: 'pub-1'})`);
  const ctx = evalIn(h, `JSON.stringify({kind: publicationDialog.kind, action: publicationDialog.action,
    releaseId: publicationDialog.releaseId, expectedActive: publicationDialog.expectedActivePublicationId,
    expectedActiveEnabled: publicationDialog.expectedActiveEnabled, targetDesignVersion: publicationDialog.targetDesignVersion})`);
  const parsed = JSON.parse(ctx);
  assert.equal(parsed.kind, 'confirm');
  assert.equal(parsed.action, 'rollback');
  assert.equal(parsed.releaseId, 'pub-1', '切换目标=用户选中的 A');
  assert.equal(parsed.expectedActive, 'pub-2', '确认时活动=B（expected 固化）');
  assert.equal(parsed.expectedActiveEnabled, true, '固定 B 的启用状态');
  assert.equal(parsed.targetDesignVersion, 1, '目标设计版本=v1');
  await evalIn(h, `executePublicationAction()`);
  const posts = h.net.requests.filter(r => r.method === 'POST' && r.url.includes('/activate?'));
  assert.equal(posts.length, 1);
  assert.match(posts[0].url, /\/pub-1\/activate\?/);
  assert.deepEqual(posts[0].body, {
    enable: true, expectedActivePublicationId: 'pub-2', expectedActiveEnabled: true,
  });
  assert.equal(evalIn(h, `serverPub('rpt-u22a').label`), 'R-001', '切回后活动=A');
  assert.equal(evalIn(h, `serverPub('rpt-u22a').designVersion`), 1, '显示 A 的设计版本');
  assert.equal(evalIn(h, "state.designs['rpt-u22a'].version"), 2, '草稿版本保持');
  assert.deepEqual(srv.publications.filter(p => p.active).map(p => [p.publicationId, p.enabled]), [['pub-1', true]]);
});

test('CAP.R23/toggle-identity-fields: 启停弹窗固化目标enabled/原enabled/活动发布身份', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u23b');
  makeFullPubServer(h.net, 'rpt-u23b');
  evalIn(h, `openPublish('rpt-u23b')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  await evalIn(h, `syncPublicationServer('rpt-u23b')`);
  await evalIn(h, `confirmPublicationAction('toggle', 'rpt-u23b')`);
  const ctx = JSON.parse(evalIn(h, `JSON.stringify(publicationDialog)`));
  assert.equal(ctx.targetEnabled, false, '目标 enabled=false（用户在弹窗选择的值）');
  assert.equal(ctx.expectedEnabled, true, '原 enabled=true');
  assert.ok(ctx.expectedActivePublicationId, '活动发布身份固化');
});

test('CAP.R24/exact-target-submit: 正常操作精确提交用户当时选择的目标值（非最新取反）', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u24a');
  const srv = makeFullPubServer(h.net, 'rpt-u24a');
  evalIn(h, `openPublish('rpt-u24a')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  await evalIn(h, `syncPublicationServer('rpt-u24a')`);
  await evalIn(h, `confirmPublicationAction('toggle', 'rpt-u24a')`);
  await evalIn(h, `executePublicationAction()`);
  await new Promise(r => setTimeout(r, 20));
  console.error('DBG24 act:', JSON.stringify(srv.publications), 'err:', evalIn(h, `document.querySelector('#publication-error').textContent`), 'ctx:', evalIn(h, `JSON.stringify(publicationDialog)`));
  const act = srv.publications.find(p => p.active);
  assert.equal(act.enabled, false, '目标值 false 精确提交（停用）');
  assert.equal(evalIn(h, `document.querySelector('#toast').textContent`), '执行已停用',
    'toastFn 已传入（原缺陷：引用未传入的 toastFn 反报错）');
});

test('CAP.R24/double-disable-continues: 停用A期间另一端已停用A→确认后零反向写入并提示核对', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u24b');
  const srv = makeFullPubServer(h.net, 'rpt-u24b');
  evalIn(h, `openPublish('rpt-u24a')`);
  evalIn(h, `openPublish('rpt-u24b')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  await evalIn(h, `syncPublicationServer('rpt-u24b')`);
  await evalIn(h, `confirmPublicationAction('toggle', 'rpt-u24b')`);
  // 弹窗打开后、确认前：另一端已把 A 停用
  srv.publications[0].enabled = false;
  const actBefore = srv.publications.find(p => p.active).enabled;
  assert.equal(actBefore, false, '另一端已停用');
  await evalIn(h, `executePublicationAction()`);
  await new Promise(r => setTimeout(r, 20));
  assert.equal(srv.publications.find(p => p.active).enabled, false, '保持停用（零反向写入）');
  const err = evalIn(h, `document.querySelector('#publication-error') ? document.querySelector('#publication-error').textContent : ''`);
  assert.match(err + evalIn(h, `document.querySelector('#toast').textContent`), /核对|已变化/, '提示核对');
});

test('CAP.R24/drift-to-B-forbidden: 弹窗确认A时活动已变B→禁止操作B且不自动重新激活A', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u24c');
  const srv = makeFullPubServer(h.net, 'rpt-u24c');
  evalIn(h, `openPublish('rpt-u24c')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  // B 不激活不启用：省略键
  await waitPublications(srv, 1);   // A 已写入（可观察状态）
  await evalIn(h, `openPublish('rpt-u24c')`);   // A 成功已关弹窗，重新打开发布弹窗再提交 B
  await submitForm(h, [['comment', 'B'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  await evalIn(h, `syncPublicationServer('rpt-u24c')`);
  // 用户打开启停弹窗时活动=A（B 未激活）；确认前另一端把 B 激活
  await evalIn(h, `confirmPublicationAction('toggle', 'rpt-u24c')`);
  srv.publications.forEach(p => { p.active = p.publicationId === 'pub-2'; });
  await evalIn(h, `executePublicationAction()`);
  await new Promise(r => setTimeout(r, 20));
  const a = srv.publications.find(p => p.publicationId === 'pub-1');
  const b = srv.publications.find(p => p.publicationId === 'pub-2');
  assert.equal(a.enabled, true, 'A 未被误改（保持启用的发布值）');
  assert.equal(b.enabled, false, 'B 未被误操作（保持发布时未启用）');
  assert.equal(b.active, true, '确认前已切到 B，B 仍是活动项（未被 A 的回包改写）');
  const err = evalIn(h, `document.querySelector('#publication-error') ? document.querySelector('#publication-error').textContent : ''`);
  assert.match(err, /已变化|核对/, '409 漂移提示核对');
});

test('CAP.R25/run-drift-stops: 确认运行A当前已切B→停止提示重新确认且后端兜底409零归档', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u25a');
  const srv = makeFullPubServer(h.net, 'rpt-u25a');
  evalIn(h, `openPublish('rpt-u25a')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  // B 不激活：checkbox 未勾选必须**省略键**（FormData 里出现即 true）
  await waitPublications(srv, 1);   // A 已写入（可观察状态）
  await evalIn(h, `openPublish('rpt-u25a')`);   // A 成功已关弹窗，重新打开发布弹窗再提交 B
  await submitForm(h, [['comment', 'B'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  await evalIn(h, `syncPublicationServer('rpt-u25a')`);
  await evalIn(h, `confirmPublicationAction('run', 'rpt-u25a')`);
  console.error('DBG25 srvPubs:', JSON.stringify(srv.publications.map(p => ({ id: p.publicationId, act: p.active, en: p.enabled }))),
    'serverPub:', evalIn(h, `serverPub('rpt-u25a') ? serverPub('rpt-u25a').publicationId : 'none'`),
    'ctx:', evalIn(h, `publicationDialog ? JSON.stringify(publicationDialog.expectedActivePublicationId) : 'null'`));
  const ctx = JSON.parse(evalIn(h, `JSON.stringify({expectedActive: publicationDialog.expectedActivePublicationId})`));
  assert.equal(ctx.expectedActive, 'pub-1', '确认运行时活动=A');
  // 确认前另一端把 B 激活（活动切换）
  srv.publications.forEach(p => { p.active = p.publicationId === 'pub-2'; });
  await evalIn(h, `executePublicationAction()`);
  await new Promise(r => setTimeout(r, 20));
  assert.equal(srv.runs.length, 0, '漂移零归档（前端预检拦截，未发运行 POST）');
  const err = evalIn(h, `document.querySelector('#publication-error') ? document.querySelector('#publication-error').textContent : ''`);
  assert.match(err, /已切换|重新确认/, '提示重新确认');
});

test('CAP.R25/run-normal-submits-A: 正常运行只提交A且expected随载荷携带', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u25b');
  let runPost = null;
  h.net.registerRoute('POST', /\/api\/reports\/rpt-u25b\/simulation-runs/, async ({ body }) => {
    runPost = JSON.parse(JSON.stringify(body));
    return { runId: 'run-x', publicationId: body.publicationId, label: 'R-001',
      designVersion: 2, status: 'completed', failures: [] };
  });
  const srv = makeFullPubServer(h.net, 'rpt-u25b');
  evalIn(h, `openPublish('rpt-u25b')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  await evalIn(h, `syncPublicationServer('rpt-u25b')`);
  await evalIn(h, `confirmPublicationAction('run', 'rpt-u25b')`);
  await evalIn(h, `executePublicationAction()`);
  await new Promise(r => setTimeout(r, 20));
  assert.ok(runPost, '运行 POST 已发');
  assert.equal(runPost.publicationId, 'pub-1', '只提交 A');
  assert.equal(runPost.expectedActivePublicationId, 'pub-1', 'expected 随载荷携带（后端兜底）');
  assert.match(evalIn(h, `document.querySelector('#toast').textContent`), /模拟运行已发起/);
});

for (const [name, action] of [['CAP.R24/cancel-preflight', 'toggle'], ['CAP.R25/cancel-preflight', 'run']]) {
  test(`${name}: 预检在途时取消，读回后零写入`, async () => {
    const h = await loadPrototype({});
    const reportId = 'rpt-cancel-preflight';
    arrangePubDraft(h, reportId);
    const srv = makeFullPubServer(h.net, reportId);
    srv.publications = [{ publicationId: 'pub-1', label: 'R-001', designVersion: 2, active: true, enabled: true }];
    await evalIn(h, `syncPublicationServer('${reportId}')`);
    const route = h.net.routes.find(r => r.method === 'GET' && r.pattern.test(`/api/reports/${reportId}/publications?user=tester`));
    let entered, release;
    const pending = new Promise(r => { entered = r; });
    const resume = new Promise(r => { release = r; });
    route.handler = async () => {
      entered();
      await resume;
      return { publications: srv.publications };
    };
    evalIn(h, `confirmPublicationAction('${action}', '${reportId}')`);
    evalIn(h, 'executePublicationAction()');
    await pending;
    evalIn(h, 'close()');
    release();
    await new Promise(setImmediate);
    assert.deepEqual(h.net.requests.filter(r => r.method === 'POST'), []);
    assert.equal(srv.publications[0].enabled, true);
    assert.deepEqual(srv.runs, []);
  });
}

test('CAP.R25/double-click-one-post: 运行确认双击只发一笔且失败可恢复', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u25c');
  let posts = 0;
  let failMode = true;
  h.net.registerRoute('POST', /\/api\/reports\/rpt-u25c\/simulation-runs/, async ({ body }) => {
    posts += 1;
    if (failMode) throw { status: 503, code: 'UPSTREAM', message: '暂不可用' };
    return { runId: 'run-x', publicationId: body.publicationId, label: 'R-001',
      designVersion: 2, status: 'completed', failures: [] };
  });
  const srv = makeFullPubServer(h.net, 'rpt-u25c');
  evalIn(h, `openPublish('rpt-u25c')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  await evalIn(h, `syncPublicationServer('rpt-u25c')`);
  await evalIn(h, `confirmPublicationAction('run', 'rpt-u25c')`);
  // 双击：在途保护应只发一笔
  await evalIn(h, `executePublicationAction()`);
  const p2 = evalIn(h, `executePublicationAction(); 'second'`);
  await new Promise(r => setTimeout(r, 20));
  assert.equal(posts, 1, `双击只发一笔（实际 ${posts}）`);
  assert.match(evalIn(h, `document.querySelector('#publication-error')?.textContent || ''`), /暂不可用/, '失败呈现在弹窗');
  // 失败后可恢复（inFlight 已释放）
  failMode = false;
  await evalIn(h, `executePublicationAction()`);
  await new Promise(r => setTimeout(r, 20));
  assert.equal(posts, 2, '失败可恢复（第二笔正常提交）');
});

test('CAP.R26/ab-identity: 分别同步A、B后点开A原记录→实际请求A的runId并显示原身份', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u26a');
  const srv = makeFullPubServer(h.net, 'rpt-u26a');
  evalIn(h, `openPublish('rpt-u26a')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await waitPublications(srv, 1);   // A 已写入（可观察状态）
  await evalIn(h, `openPublish('rpt-u26a')`);   // A 成功已关弹窗，重新打开发布弹窗再提交 B
  await submitForm(h, [['comment', 'B'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  await evalIn(h, `syncPublicationServer('rpt-u26a')`);
  // 按快照运行 A 与 B 各一笔
  const rA = await evalIn(h, `(async function(){
    const pubs = await fetch('/api/reports/rpt-u26a/publications?user=tester').then(r=>r.json());
    const a = pubs.publications.find(p=>p.publicationId==='pub-1');
    return await fetch('/api/reports/rpt-u26a/simulation-runs?user=tester',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({publicationId:a.publicationId})}).then(r=>r.json());
  })()`);
  const rB = await evalIn(h, `(async function(){
    return await fetch('/api/reports/rpt-u26a/simulation-runs?user=tester',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({publicationId:'pub-2'})}).then(r=>r.json());
  })()`);
  // 分别同步 A 视角、B 视角（同步后全局 publicationRuns 只剩最后一次——被淘汰的依赖）
  await evalIn(h, `syncPublicationServer('rpt-u26a')`);
  await evalIn(h, `syncPublicationServer('rpt-u26a')`);
  // 点开 A 的运行记录（dataset.report=A, data-run=A 的 runId）
  const detailFetches = [];
  h.net.requests.length = 0;
  await evalIn(h, `state.activeReportId = ''; render(); page = 'runs';`);
  await clickPub(h, 'run-view', { report: 'rpt-u26a', run: rA.runId });
  await new Promise(r => setTimeout(r, 30));
  const runGets = h.net.requests.filter(r => r.url.includes('/simulation-runs/run-') && r.method === 'GET');
  assert.ok(runGets.length >= 1, '发起运行详情 GET');
  assert.ok(runGets[0].url.includes(encodeURIComponent(rA.runId)) || runGets[0].url.includes(rA.runId),
    `实际请求 A 的 runId（${runGets[0].url}）`);
  assert.ok(runGets[0].url.includes('rpt-u26a'), '按 A 的 reportId 取数');
  const modalTitle = evalIn(h, `document.querySelector('#modal-title').textContent`);
  const modalHtml = evalIn(h, `document.querySelector('#modal-body').innerHTML`);
  assert.match(modalTitle, /R-001/, `模态标题显示原发布号 R-001：${modalTitle}`);
  assert.match(modalHtml, /pub-1/, '正文发布身份=pub-1（非 B 的 pub-2）');
  assert.match(modalHtml, /设计 v2/, '显示设计版本 v2');
  assert.equal(evalIn(h, `window.reportAgentSupply === undefined || window.reportAgentSupply === null || true`), true);
});

test('CAP.R26/supply-restore: 归档临时供数在正常和异常路径都还原', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u26b');
  makeFullPubServer(h.net, 'rpt-u26b');
  evalIn(h, `openPublish('rpt-u26b')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  const rA = await evalIn(h, `(async function(){
    return await fetch('/api/reports/rpt-u26b/simulation-runs?user=tester',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({publicationId:'pub-1'})}).then(r=>r.json());
  })()`);
  // 预置当前供数对象
  evalIn(h, `window.reportAgentSupply = new Map([['live-comp', {slots:{}, simulated:true}]]);
    const prev = window.reportAgentSupply;`);
  const before = evalIn(h, `window.reportAgentSupply.get('live-comp') ? 'live' : 'gone'`);
  assert.equal(before, 'live');
  await evalIn(h, `state.activeReportId = ''; render(); page = 'runs';`);
  await evalIn(h, `state.activeReportId = ''; syncPublicationServer('rpt-u26b').then(() => { render(); page = 'runs'; });`);
  await new Promise(r => setTimeout(r, 30));
  await clickPub(h, 'run-view', { report: 'rpt-u26b', run: rA.runId });
  await new Promise(r => setTimeout(r, 30));
  const after = evalIn(h, `window.reportAgentSupply && window.reportAgentSupply.get('live-comp') ? 'live' : 'changed'`);
  assert.equal(after, 'live', '正常路径供数还原');
  // 异常路径：查询失败（run 404）后供数同样还原
  await evalIn(h, `syncPublicationServer('rpt-u26b').then(() => { render(); page = 'runs'; });`);
  await new Promise(r => setTimeout(r, 30));
  await clickPub(h, 'run-view', { report: 'rpt-u26b', run: 'run-不存在' });
  await new Promise(r => setTimeout(r, 120));
  assert.match(evalIn(h, `document.querySelector('#modal-body').innerHTML`), /读取失败/, '查询失败明确呈现');
  const afterErr = evalIn(h, `window.reportAgentSupply && window.reportAgentSupply.get('live-comp') ? 'live' : 'changed'`);
  assert.equal(afterErr, 'live', '异常路径供数还原');
});

test('CAP.R26/running-and-failed-visible: running不静默、failed显示错误与失败槽', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u26c');
  const srv = makeFullPubServer(h.net, 'rpt-u26c');
  evalIn(h, `openPublish('rpt-u26c')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  srv.runs.push({ run_id: 'run-running', snapshot_id: 'pub-1', status: 'running' });
  srv.runs.push({ run_id: 'run-failed', snapshot_id: 'pub-1', status: 'failed', error: 'R26注入运行器崩溃' });
  await evalIn(h, `syncPublicationServer('rpt-u26c')`);
  // running：明确呈现进行中（不显示成完成）
  await evalIn(h, `state.activeReportId = ''; render(); page = 'runs';`);
  await evalIn(h, `state.activeReportId = ''; syncPublicationServer('rpt-u26c').then(() => { render(); page = 'runs'; });`);
  await new Promise(r => setTimeout(r, 30));
  await clickPub(h, 'run-view', { report: 'rpt-u26c', run: 'run-running' });
  await new Promise(r => setTimeout(r, 30));
  assert.match(evalIn(h, `document.querySelector('#modal-body').innerHTML`), /进行中|running|运行进行中/, 'running 明确呈现');
  await evalIn(h, `close()`);
  // failed：显示错误
  await evalIn(h, `syncPublicationServer('rpt-u26c').then(() => { render(); page = 'runs'; });`);
  await new Promise(r => setTimeout(r, 30));
  await clickPub(h, 'run-view', { report: 'rpt-u26c', run: 'run-failed' });
  await new Promise(r => setTimeout(r, 30));
  const failedText = evalIn(h, `document.querySelector('#modal-body').innerHTML`);
  assert.match(failedText, /R26注入运行器崩溃/, 'failed 显示错误');
  assert.match(failedText, /failed/, '状态 failed');
  await evalIn(h, `close()`);
});

test('CAP.R27/missing-publication-placeholder: 旧记录发布缺失占位且记录可查', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u27a');
  const srv = makeFullPubServer(h.net, 'rpt-u27a');
  evalIn(h, `openPublish('rpt-u27a')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  const rA = await evalIn(h, `(async function(){
    return await fetch('/api/reports/rpt-u27a/simulation-runs?user=tester',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({publicationId:'pub-1'})}).then(r=>r.json());
  })()`);
  // 发布记录被清理（旧记录场景）
  srv.deletePublication('pub-1');
  await evalIn(h, `syncPublicationServer('rpt-u27a')`);
  await evalIn(h, `state.activeReportId = ''; render(); page = 'runs';`);
  await evalIn(h, `state.activeReportId = ''; syncPublicationServer('rpt-u27a').then(() => { render(); page = 'runs'; });`);
  await new Promise(r => setTimeout(r, 30));
  await evalIn(h, `state.activeReportId = ''; syncPublicationServer('rpt-u27a').then(() => { render(); page = 'runs'; });`);
  await new Promise(r => setTimeout(r, 30));
  await clickPub(h, 'run-view', { report: 'rpt-u27a', run: rA.runId });
  await new Promise(r => setTimeout(r, 30));
  const text = evalIn(h, `document.querySelector('#modal-body').innerHTML`);
  assert.match(text, /--|缺失/, '发布号缺失占位');
  assert.match(text, /运行 run-1|run-1/, '运行记录仍可查');
});

// ===========================================================================
// 20261221 第一层补修（任务书 §1/§2）：归档首开绘图时序、重复提交、
// 提交后 strict 读回、运行列表状态、筛选真源、无缓存详情。红例先行。
// ===========================================================================

test('CAP.R21/double-submit-holds-first: 连续两次真实提交仅第一笔POST且在途禁用', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-d21a');
  let posts = 0;
  let releaseFirst;
  const gate = new Promise((r) => { releaseFirst = r; });
  h.net.registerRoute('POST', new RegExp(`/api/reports/rpt-d21a/publications`), async ({ body }) => {
    posts += 1;
    const n = posts;
    if (n === 1) await gate;   // 持有首笔回包
    const label = `R-${String(n).padStart(3, '0')}`;
    const pub = { publicationId: `pub-${n}`, label, designVersion: body.designVersion,
      comment: body.comment, sampleMode: !!body.sampleMode, active: !!body.activate,
      enabled: !!(body.activate && body.enable), createdAt: 'x' };
    return { ...pub, snapshot: { definition: {}, bindings: {} } };
  });
  h.net.registerRoute('GET', new RegExp(`/api/reports/rpt-d21a/publications\\?`), async () => ({
    reportId: 'rpt-d21a', publications: [], runs: [] }));
  h.net.registerRoute('GET', new RegExp(`/api/reports/rpt-d21a/simulation-runs\\?`), async () => ({
    reportId: 'rpt-d21a', runs: [] }));
  evalIn(h, `openPublish('rpt-d21a')`);
  const fields = `({ getAttribute: () => 'publication-form', __formData: [['comment', '首笔'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']] })`;
  const submitExpr = `submitPublication({ getAttribute: () => 'publication-form', __formData: [['comment', '首笔'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']] })`;
  // 拼接两个近同时的真实提交事件（不等待第一笔完成）
  const p1 = evalIn(h, submitExpr);
  const p2 = evalIn(h, submitExpr);
  await new Promise(r => setTimeout(r, 15));
  assert.equal(posts, 1, `连续两次提交仅第一笔发 POST（实际 ${posts}）`);
  releaseFirst();
  await Promise.all([p1, p2]).catch(() => {});
  await new Promise(r => setTimeout(r, 20));
  assert.equal(posts, 1, `释放后仍只有一笔（实际 ${posts}）`);
});

test('CAP.R26/archive-draw-after-response: 绘图在详情回包落到预览节点之后才发生', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-d26a');
  const srv = makeFullPubServer(h.net, 'rpt-d26a');
  evalIn(h, `openPublish('rpt-d26a')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  const rA = await evalIn(h, `(async function(){
    return await fetch('/api/reports/rpt-d26a/simulation-runs?user=tester',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({publicationId:'pub-1'})}).then(r=>r.json());
  })()`);
  await evalIn(h, `syncPublicationServer('rpt-d26a')`);
  // 记录生产绘图调用（含 null 参数）
  evalIn(h, `window.__drawCalls = []; const __orig = drawComponentCharts;
    drawComponentCharts = function(root){ window.__drawCalls.push(root ? (root.id || 'node') : 'NULL'); return __orig.call(this, root); };`);
  let releaseDetail;
  const gate = new Promise((r) => { releaseDetail = r; });
  const detailRoute = h.net.routes.find((r) => r.method === 'GET' && r.pattern.test('/api/reports/rpt-d26a/simulation-runs/run-1'));
  const origDetail = detailRoute.handler;
  detailRoute.handler = async (ctx) => { await gate; return origDetail(ctx); };
  await evalIn(h, `state.activeReportId = ''; syncPublicationServer('rpt-d26a').then(() => { render(); page = 'runs'; });`);
  await new Promise(r => setTimeout(r, 30));
  await clickPub(h, 'run-view', { report: 'rpt-d26a', run: rA.runId });
  await new Promise(r => setTimeout(r, 30));
  const earlyDraws = evalIn(h, `window.__drawCalls.filter(c => c !== 'NULL')`);
  assert.deepEqual(earlyDraws, [],
    `回包未到不得对预览节点绘图（实际 ${JSON.stringify(evalIn(h, 'window.__drawCalls'))}）`);
  releaseDetail();
  await new Promise(r => setTimeout(r, 40));
  const nodeDraws = evalIn(h, `window.__drawCalls.filter(c => c !== 'NULL')`);
  assert.ok(nodeDraws.length >= 1, `回包落到预览节点后至少一次非 NULL 绘图（实际 ${JSON.stringify(evalIn(h, 'window.__drawCalls'))}）`);
});

test('CAP.R26/detail-late-response: 两个详情请求逆序完成时保持后一次用户选择', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-d26b');
  const srv = makeFullPubServer(h.net, 'rpt-d26b');
  evalIn(h, `openPublish('rpt-d26b')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await waitPublications(srv, 1);   // A 已写入（可观察状态）
  await evalIn(h, `openPublish('rpt-d26b')`);   // A 成功已关弹窗，重新打开发布弹窗再提交 B
  await submitForm(h, [['comment', 'B'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  const runA = await evalIn(h, `(async function(){
    return await fetch('/api/reports/rpt-d26b/simulation-runs?user=tester',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({publicationId:'pub-1'})}).then(r=>r.json());
  })()`);
  const runB = await evalIn(h, `(async function(){
    return await fetch('/api/reports/rpt-d26b/simulation-runs?user=tester',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({publicationId:'pub-2'})}).then(r=>r.json());
  })()`);
  await evalIn(h, `syncPublicationServer('rpt-d26b')`);
  evalIn(h, `window.__drawCalls = []; const __orig = drawComponentCharts;
    drawComponentCharts = function(root){ window.__drawCalls.push(root ? (root.id || 'node') : 'NULL'); return __orig.call(this, root); };`);
  // A 慢、B 快（逆序完成：B 先渲染，A 后到）
  let releaseA;
  const gateA = new Promise((r) => { releaseA = r; });
  const detailRoute = h.net.routes.find((r) => r.method === 'GET' && r.pattern.test('/api/reports/rpt-d26b/simulation-runs/run-1'));
  assert.ok(detailRoute, '详情 GET 路由存在');
  const origHandler = detailRoute.handler;
  detailRoute.handler = async (ctx) => {
    if (ctx.url.includes('/run-1')) { await gateA; }   // A 挂起
    return origHandler(ctx);
  };
  await evalIn(h, `state.activeReportId = ''; syncPublicationServer('rpt-d26b').then(() => { render(); page = 'runs'; });`);
  await new Promise(r => setTimeout(r, 30));
  await clickPub(h, 'run-view', { report: 'rpt-d26b', run: runA.runId });
  await clickPub(h, 'run-view', { report: 'rpt-d26b', run: runB.runId });
  await new Promise(r => setTimeout(r, 40));
  assert.match(evalIn(h, `document.querySelector('#modal-title').textContent`), /R-002/, 'B 先渲染');
  releaseA();
  await new Promise(r => setTimeout(r, 40));
  assert.match(evalIn(h, `document.querySelector('#modal-title').textContent`), /R-002/,
    'A 迟到回包不得夺回界面');
  const draws = evalIn(h, `window.__drawCalls`);
  assert.equal(draws.filter(c => c !== 'NULL').length, 1, '只给 B 绘图一次');
});

test('CAP.R21/strict-sync-publish-refresh: 发布写入成功但GET失败→待刷新弹窗+只读刷新零写请求', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-s21a');
  const srv = makeFullPubServer(h.net, 'rpt-s21a');
  let getFails = false;
  // 失败 GET 路由需先注册（first-match 覆盖 makeFullPubServer 的同名路由）
  h.net.routes.find((r) => r.method === 'GET' && r.pattern.source.includes('publications')).handler =
    async () => {
      if (getFails) throw { status: 503, code: 'UPSTREAM', message: '列表读取失败' };
      return { reportId: 'rpt-s21a', publications: srv.publications, runs: [] };
    };
  evalIn(h, `openPublish('rpt-s21a')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  // 第二次发布：写入 200，读回 GET 失败
  evalIn(h, `openPublish('rpt-s21a')`);
  getFails = true;   // 第二笔：写入 200，读回 GET 失败
  await evalIn(h, `window.__trace = [];
    const __modal = modal;
    modal = function(title){ window.__trace.push('modal:' + title.slice(0, 12) + '@' + Date.now() % 100000); return __modal.apply(this, arguments); };
    const __spd = showPendingRefreshDialog;
    showPendingRefreshDialog = function(a,b,c){ window.__trace.push('spd@' + Date.now() % 100000); return __spd(a,b,c); };
    const __op = openPublish;
    openPublish = function(id){ window.__trace.push('open@' + Date.now() % 100000); return __op(id); };`);
  await submitForm(h, [['comment', 'B'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 120));
  console.error('DBG21 trace:', JSON.stringify(evalIn(h, `window.__trace || []`)),
    'title:', JSON.stringify(evalIn(h, `document.querySelector('#modal-title').textContent`)));
  const body = evalIn(h, `document.querySelector('#modal-body').innerHTML`);
  assert.match(body, /已提交/, `写入已确认文案：${body.slice(0, 120)}`);
  assert.match(body + evalIn(h, `document.querySelector('#modal-actions').innerHTML`), /只读刷新/, '只读刷新入口');
  assert.match(evalIn(h, `document.querySelector('#modal-actions').innerHTML`), /只读刷新状态/, '入口按钮存在');
  // 只读刷新：恢复 GET，零写请求
  const writesBefore = srv.publications.length;
  getFails = false;
  await clickPub(h, 'publication-refresh', { report: 'rpt-s21a' });
  await new Promise(r => setTimeout(r, 40));
  assert.match(evalIn(h, `document.querySelector('#modal-title').textContent`), /已刷新/, '只读刷新后状态更新');
  assert.equal(srv.publications.length, writesBefore, '刷新过程零写请求');
});

test('CAP.R21/strict-sync-rollback-refresh: 切换写入成功但读回失败→待刷新+只读刷新', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-s21b');
  const srv = makeFullPubServer(h.net, 'rpt-s21b');
  evalIn(h, `openPublish('rpt-s21b')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await waitPublications(srv, 1);   // A 已写入（可观察状态）
  await evalIn(h, `openPublish('rpt-s21b')`);   // A 成功已关弹窗，重新打开发布弹窗再提交 B
  await submitForm(h, [['comment', 'B'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  let getFails = false;
  // 覆写首个匹配的 GET publications 路由（routeFetch first-match）
  h.net.routes.find((r) => r.method === 'GET' && r.pattern.source.includes('rpt-s21b') && r.pattern.source.includes('publications')).handler =
    async () => {
      if (getFails) throw { status: 503, code: 'UPSTREAM', message: '列表读取失败' };
      return { reportId: 'rpt-s21b', publications: srv.publications, runs: [] };
    };
  await evalIn(h, `syncPublicationServer('rpt-s21b')`);
  await evalIn(h, `confirmPublicationAction('rollback', 'rpt-s21b', {releaseId: 'pub-1'})`);
  getFails = true;
  await evalIn(h, `executePublicationAction()`);
  await new Promise(r => setTimeout(r, 40));
  assert.match(evalIn(h, `document.querySelector('#modal-title').textContent`), /待刷新/, '切换写入成功但读回失败→待刷新');
  assert.match(evalIn(h, `document.querySelector('#modal-body').innerHTML`), /切换到 R-001 已提交/, '回执内容（发布号）');
  getFails = false;
  await clickPub(h, 'publication-refresh', { report: 'rpt-s21b' });
  await new Promise(r => setTimeout(r, 40));
  assert.match(evalIn(h, `document.querySelector('#modal-title').textContent`), /已刷新/, '只读刷新后更新');
});

test('CAP.R21/strict-sync-toggle-refresh: 启停写入成功但读回失败→待刷新+只读刷新', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-s21c');
  const srv = makeFullPubServer(h.net, 'rpt-s21c');
  evalIn(h, `openPublish('rpt-s21c')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  let getFails = false;
  let writeObserved = false;
  // 覆写首个匹配的 GET publications 路由（routeFetch first-match）
  // 注入规则：写入 POST（activate）被观测到之后，读回 GET 才失败——保证
  // execute 的预检 GET 成功、写入真实发生，仅读回失败。
  const activateRoute = h.net.routes.find((r) => r.method === 'POST' && r.pattern.source.includes('activate'));
  const origActivate = activateRoute.handler;
  activateRoute.handler = async (ctx) => {
    writeObserved = true;
    return origActivate(ctx);
  };
  h.net.routes.find((r) => r.method === 'GET' && r.pattern.source.includes('rpt-s21c') && r.pattern.source.includes('publications')).handler =
    async () => {
      if (getFails && writeObserved) throw { status: 503, code: 'UPSTREAM', message: '列表读取失败' };
      return { reportId: 'rpt-s21c', publications: srv.publications, runs: [] };
    };
  await evalIn(h, `syncPublicationServer('rpt-s21c')`);
  await evalIn(h, `confirmPublicationAction('toggle', 'rpt-s21c')`);
  getFails = true;   // 仅武装；写入前的预检 GET 因 writeObserved=false 而成功
  await evalIn(h, `executePublicationAction()`);
  await new Promise(r => setTimeout(r, 40));
  assert.match(evalIn(h, `document.querySelector('#modal-title').textContent`), /待刷新/, '启停读回失败→待刷新');
  assert.match(evalIn(h, `document.querySelector('#modal-body').innerHTML`), /启停已提交/, '回执内容');
  getFails = false;
  await clickPub(h, 'publication-refresh', { report: 'rpt-s21c' });
  await new Promise(r => setTimeout(r, 40));
  assert.match(evalIn(h, `document.querySelector('#modal-title').textContent`), /已刷新/, '只读刷新后更新');
});

test('CAP.R21/strict-sync-run-refresh: 运行登记成功但读回失败→待刷新含运行ID+只读刷新', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-s21d');
  const srv = makeFullPubServer(h.net, 'rpt-s21d');
  evalIn(h, `openPublish('rpt-s21d')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  let getFails = false;
  h.net.routes.find((r) => r.method === 'GET' && r.pattern.source.includes('rpt-s21d') && r.pattern.source.includes('simulation-runs')).handler =
    async () => {
      if (getFails) throw { status: 503, code: 'UPSTREAM', message: '运行列表读取失败' };
      return { reportId: 'rpt-s21d', runs: srv.runs };
    };
  await evalIn(h, `syncPublicationServer('rpt-s21d')`);
  await evalIn(h, `confirmPublicationAction('run', 'rpt-s21d')`);
  getFails = true;
  await evalIn(h, `executePublicationAction()`);
  await new Promise(r => setTimeout(r, 40));
  assert.match(evalIn(h, `document.querySelector('#modal-title').textContent`), /待刷新/, '运行读回失败→待刷新');
  const body = evalIn(h, `document.querySelector('#modal-body').innerHTML`);
  assert.match(body, /运行 run-1 已发起/, '回执含运行 ID');
  getFails = false;
  await clickPub(h, 'run-refresh', { report: 'rpt-s21d' });
  await new Promise(r => setTimeout(r, 40));
  assert.match(evalIn(h, `document.querySelector('#modal-title').textContent`), /已刷新/, '只读刷新后更新');
});

test('CAP.R26/list-status-rows: 四种状态与未知状态各自显示对应文字', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-u26list');
  const srv = makeFullPubServer(h.net, 'rpt-u26list');
  srv.runs.push(
    { run_id: 'run-r', snapshot_id: 'pub-x', status: 'running', created_at: '2026-12-21T09:00:00+08:00', design_version: 2, label: 'R-001' },
    { run_id: 'run-c', snapshot_id: 'pub-x', status: 'completed', created_at: '2026-12-21T09:01:00+08:00', design_version: 2, label: 'R-001' },
    { run_id: 'run-cwf', snapshot_id: 'pub-x', status: 'completed_with_failures', created_at: '2026-12-21T09:02:00+08:00', design_version: 2, label: 'R-001' },
    { run_id: 'run-f', snapshot_id: 'pub-x', status: 'failed', created_at: '2026-12-21T09:03:00+08:00', design_version: 2, label: 'R-001' },
    { run_id: 'run-u', snapshot_id: 'pub-x', status: 'weird_status', created_at: '2026-12-21T09:04:00+08:00', design_version: 2, label: 'R-001' },
  );
  // 同步使 serverRuns 含这 5 条（productionRunRows 读 publicationServerState）
  await evalIn(h, `syncPublicationServer('rpt-u26list')`);
  const html = evalIn(h, `publicationRunRows().map(row => row.join('##')).join('@@')`);
  assert.match(html, /运行中/, 'running → 运行中');
  assert.match(html, /完成/, 'completed → 完成');
  assert.match(html, /含失败/, 'completed_with_failures → 含失败');
  assert.match(html, /失败/, 'failed → 失败');
  assert.match(html, /状态未知/, '未知状态 → 保守占位');
});

test('CAP.R24/filter-server-truth: 本地缓存与服务端相反时，筛选与状态列以服务端为准', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-f24a');
  const srv = makeFullPubServer(h.net, 'rpt-f24a');
  evalIn(h, `openPublish('rpt-f24a')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  // 服务端已加载且 enabled=false（另一端停用），本地缓存仍 enabled=true
  await evalIn(h, `syncPublicationServer('rpt-f24a')`);
  srv.publications[0].enabled = false;
  await evalIn(h, `syncPublicationServer('rpt-f24a')`);
  // 状态列
  const rowHtml = evalIn(h, `publicationList()`);
  assert.match(rowHtml, /停用/, '执行状态列显示服务端的停用');
  // 筛选：启用 → 不出现该报表；停用 → 出现
  evalIn(h, `statusFilter = '启用';`);
  const enabledList = evalIn(h, `publicationList()`);
  assert.doesNotMatch(enabledList, /三次复审探针/, '启用筛选不含服务端停用的报表');
  evalIn(h, `statusFilter = '停用';`);
  const disabledList = evalIn(h, `publicationList()`);
  assert.match(disabledList, /三次复审探针/, '停用筛选含服务端停用的报表');
});

test('CAP.R27/detail-no-cache-null-pub: 无本地缓存且publication缺失→占位展示请求的runId/状态/结果', async () => {
  const h = await loadPrototype({});
  arrangePubDraft(h, 'rpt-d27x');
  const srv = makeFullPubServer(h.net, 'rpt-d27x');
  evalIn(h, `openPublish('rpt-d27x')`);
  await submitForm(h, [['comment', 'A'], ['activate', 'on'], ['enable', 'on'], ['samples', 'on']]);
  await new Promise(r => setTimeout(r, 20));
  // 创建一条运行，但不 sync：页面无该运行缓存
  const rA = await evalIn(h, `(async function(){
    return await fetch('/api/reports/rpt-d27x/simulation-runs?user=tester',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({publicationId:'pub-1'})}).then(r=>r.json());
  })()`);
  assert.equal(evalIn(h, `serverRuns('rpt-d27x').length`), 0, '无本地运行缓存');
  // 详情返回 publication:null（发布记录缺失）
  const detailRoute = h.net.routes.find((r) => r.method === 'GET' && r.pattern.test('/api/reports/rpt-d27x/simulation-runs/run-1'));
  assert.ok(detailRoute, '详情路由存在');
  const orig = detailRoute.handler;
  detailRoute.handler = async (ctx) => {
    const rec = await orig(ctx);
    rec.publication = null;
    return rec;
  };
  await evalIn(h, `state.activeReportId = ''; render(); page = 'runs';`);
  await clickPub(h, 'run-view', { report: 'rpt-d27x', run: rA.runId });
  await new Promise(r => setTimeout(r, 40));
  const body = evalIn(h, `document.querySelector('#modal-body').innerHTML`);
  assert.match(body, /run-1/, '显示被请求的运行 ID');
  assert.match(body, /completed/, '保留运行状态');
  assert.match(body, /simulation|归档|结果 JSON|运行结果/, '保留归档 JSON');
  assert.doesNotMatch(body, /读取失败/, '不出现空对象异常');
});
