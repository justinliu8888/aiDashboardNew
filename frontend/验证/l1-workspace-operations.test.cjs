// L1 workspace operations（任务书 §5.2 W 组）：直接调用生产画布/布局函数。
// 纯几何函数（cellIsEmpty/boundedResize/layoutIsFree/sameLayout/orderedMoveLayout）
// 与 selectReportComponent/createCellComponent 的状态语义（vm 沙箱）。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const { loadPrototype, evalIn } = require('./lib/l1-prototype-loader.cjs');

let h;
test.before(async () => {
  h = await loadPrototype({});
  evalIn(h, `
    globalThis.__board = function __board() {
      return {
        compA: {x:0, y:0, w:2, h:1},
        compB: {x:2, y:0, w:2, h:1},
        compC: {x:0, y:1, w:1, h:1},
      };
    };
    globalThis.__grid4x3 = {columns:4, rows:3};
  `);
});
const run = (code) => evalIn(h, code);


test('CAP.W06/select-toggle: selectReportComponent 更新 selected/assistant/aria，同名不同ID定位准确', () => {
  const out = run(`
    (function(){
      const comps = [
        {id:'comp-a', title:'文本A', type:'text', layout:{x:0,y:0,w:2,h:1}},
        {id:'comp-b', title:'文本A', type:'text', layout:{x:2,y:0,w:2,h:1}},   // 同名不同ID
      ];
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'W06', accent:'#4272ff', grid, sections:comps}, 'W06基线');
      selectReportComponent('comp-b');
      const selB = selected;
      const asstB = ensureReportAssistant().selectedId;
      selectReportComponent('comp-a');
      const selA = selected;
      selectReportComponent('comp-a');   // 重复选择幂等
      const selAgain = selected;
      return JSON.stringify({selB, asstB, selA, selAgain, ids: state.template.sections.map(s=>s.id)});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.selB, 'comp-b');
  assert.equal(parsed.asstB, 'comp-b');
  assert.equal(parsed.selA, 'comp-a');
  assert.equal(parsed.selAgain, 'comp-a');
  assert.deepEqual(parsed.ids, ['comp-a', 'comp-b']);
});

test('CAP.W08/create-cell: createCellComponent 落 sections（1x1 于指定空格）并持久化', () => {
  const out = run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'W08', accent:'#4272ff', grid, sections:[
        {id:'comp-a', title:'锚点', type:'text', layout:{x:0,y:0,w:1,h:1}},
      ]}, 'W08基线');
      const before = state.template.sections.length;
      const form = {
        dataset: {x:'2', y:'1', version:String(state.version), reportId: state.activeReportId || ''},
        elements: {title: {value: '新折线卡'}, type: {value: 'line'}},
      };
      createCellComponent(form);
      const sections = state.template.sections;
      const created = sections.find(s => s.title === '新折线卡');
      return JSON.stringify({
        before, after: sections.length,
        created: created ? {id: !!created.id, type: created.type, layout: created.layout} : null,
        versionBumped: state.version > 1,
      });
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.before, 1);
  assert.equal(parsed.after, 2);
  assert.equal(parsed.created.type, 'line');
  assert.deepEqual(parsed.created.layout, {x:2, y:1, w:1, h:1});
  assert.equal(parsed.versionBumped, true);
});

test('CAP.W08/occupied-rejected: 占位格创建被拒（画布已更新提示）', () => {
  const out = run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'W08b', accent:'#4272ff', grid, sections:[
        {id:'comp-a', title:'锚点', type:'text', layout:{x:2,y:1,w:1,h:1}},
      ]}, 'W08b基线');
      const before = state.template.sections.length;
      const form = {
        dataset: {x:'2', y:'1', version:String(state.version), reportId: state.activeReportId || ''},
        elements: {title: {value: '不该创建'}, type: {value: 'line'}},
      };
      createCellComponent(form);
      return JSON.stringify({after: state.template.sections.length, unchanged: state.template.sections.length === before});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.unchanged, true);
});

test('CAP.W09/delete: 删除目标卡后 sections 少一且其余保留', () => {
  const out = run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'W09', accent:'#4272ff', grid, sections:[
        {id:'comp-a', title:'A', type:'text', layout:{x:0,y:0,w:1,h:1}},
        {id:'comp-b', title:'B', type:'text', layout:{x:1,y:0,w:1,h:1}},
      ]}, 'W09基线');
      const t = clone(state.template);
      t.sections = t.sections.filter(c => c.id !== 'comp-b');
      commit(t, '删除报表组件：B');
      return JSON.stringify({ids: state.template.sections.map(s=>s.id)});
    })()
  `);
  assert.deepEqual(JSON.parse(out).ids, ['comp-a']);
});

test('CAP.W13/auto-reflow: orderedMoveLayout 受影响卡有确定结果（无丢失/重叠）', () => {
  const out = run(`
    (function(){
      const g = {columns:4, rows:3};
      const positions = __board();
      // A 拖到 (1,1)：B/C 依视觉顺序重排
      const placed = orderedMoveLayout('compA', {x:1, y:1, w:2, h:1}, positions, g);
      if (!placed) return 'null';
      const list = Object.entries(placed).map(([id, l]) => ({id, ...l}));
      const overlap = list.some(a => list.some(b => a !== b &&
        a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h));
      return JSON.stringify({list, overlap, count: list.length});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.overlap, false);
  assert.equal(parsed.count, 3);
  assert.deepEqual(parsed.list.filter(x => x.id === 'compA')[0], {id:'compA', x:1, y:1, w:2, h:1});
});

test('CAP.W13/no-fit-null: 放不下时返回 null（不静默丢卡）', () => {
  const out = run(`
    (function(){
      const g = {columns:2, rows:1};
      const positions = {a:{x:0,y:0,w:1,h:1}, b:{x:1,y:0,w:1,h:1}};
      return String(orderedMoveLayout('a', {x:0, y:0, w:2, h:1}, positions, g));
    })()
  `);
  assert.equal(out, 'null');
});

test('CAP.W14/bounded-resize: 八方向缩放各自几何正确（n/ne/e/se/s/sw/w/nw）', () => {
  const out = run(`
    (function(){
      const g = {columns:6, rows:4};
      const start = {x:2, y:1, w:2, h:2};
      const edges = ['n','ne','e','se','s','sw','w','nw'];
      const d = 1;
      const results = {};
      for (const edge of edges) {
        const r = boundedResize(start, edge, edge.includes('w') ? -d : d, edge.includes('n') ? -d : d, g);
        results[edge] = r;
      }
      return JSON.stringify(results);
    })()
  `);
  const r = JSON.parse(out);
  assert.deepEqual(r.e,  {x:2, y:1, w:3, h:2});
  assert.deepEqual(r.w,  {x:1, y:1, w:3, h:2});
  assert.deepEqual(r.s,  {x:2, y:1, w:2, h:3});
  assert.deepEqual(r.n,  {x:2, y:0, w:2, h:3});
  assert.deepEqual(r.se, {x:2, y:1, w:3, h:3});
  assert.deepEqual(r.sw, {x:1, y:1, w:3, h:3});
  assert.deepEqual(r.ne, {x:2, y:0, w:3, h:3});
  assert.deepEqual(r.nw, {x:1, y:0, w:3, h:3});
});

test('CAP.W14/min-size: e边收缩保持1x1；w边负位移到左边界（几何按生产契约）', () => {
  const out = run(`
    (function(){
      const g = {columns:6, rows:4};
      const start = {x:1, y:1, w:1, h:1};
      return JSON.stringify({
        e: boundedResize(start, 'e', -5, 0, g),     // e边左收 → 保持最小 1x1
        w: boundedResize(start, 'w', -5, 0, g),     // w边左移5 → 夹到x=0，宽度=right-left=2（生产契约）
        wShrink: boundedResize(start, 'w', 1, 0, g), // w边右收 → w=0? 契约保持最小1
      });
    })()
  `);
  const parsed = JSON.parse(out);
  assert.deepEqual(parsed.e, {x:1, y:1, w:1, h:1});
  assert.deepEqual(parsed.w, {x:0, y:1, w:2, h:1});   // 事实：w边负位移扩展到边界（不越过左边界）
  assert.deepEqual(parsed.wShrink, {x:1, y:1, w:1, h:1});  // w边右收 → left=right-1=1，保持最小
});

test('CAP.W14/collision: layoutIsFree 与重叠检测', () => {
  const out = run(`
    (function(){
      const positions = __board();
      const free = layoutIsFree({x:2, y:1, w:2, h:1}, 'new', positions);
      const overlapped = layoutIsFree({x:2, y:0, w:1, h:1}, 'new', positions);
      const selfOk = layoutIsFree({x:2, y:0, w:2, h:1}, 'compB', positions);
      return JSON.stringify({free, overlapped, selfOk});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.free, true);
  assert.equal(parsed.overlapped, false);
  assert.equal(parsed.selfOk, true);
});

test('CAP.W10-W11/grid: reportGrid 预设/自定义行列边界', () => {
  const out = run(`
    (function(){
      const presets = ['4x3','6x4','3x3'].map(p => { const g = reportGrid({preset:p}); return {p, c:g.columns, r:g.rows}; });
      const custom = reportGrid({preset:'custom', columns:24, rows:24});
      let customErr = null;
      try { const g = reportGrid({preset:'custom', columns:0, rows:0}); customErr = g.columns; } catch (e) { customErr = e.message.slice(0, 40); }
      return JSON.stringify({presets, custom: {c: custom.columns, r: custom.rows}, customErr});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.deepEqual(parsed.presets, [
    {p:'4x3', c:4, r:3}, {p:'6x4', c:6, r:4}, {p:'3x3', c:3, r:3},
  ]);
  assert.equal(parsed.custom.c, 24);
});

test('CAP.W21/undo-restore: 撤销取倒数第二个版本commit/历史恢复按入口区分', () => {
  const out = run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'v1', accent:'#4272ff', grid, sections:[{id:'a', title:'A', type:'text', layout:{x:0,y:0,w:1,h:1}}]}, 'v1');
      commit({title:'v2', accent:'#4272ff', grid, sections:[{id:'a', title:'A', type:'text', layout:{x:0,y:0,w:1,h:1}},{id:'b', title:'B', type:'text', layout:{x:1,y:0,w:1,h:1}}]}, 'v2');
      const versions = state.versions.length;
      const prev = state.versions[state.versions.length - 2];
      const undoTarget = prev && prev.template ? prev.template.title : null;
      // 服务端恢复入口：restore 走 GET /versions/{v}（后端 R20 节点覆盖），此处核本地撤销语义
      return JSON.stringify({versions, undoTarget, current: state.template.title});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.ok(parsed.versions >= 2);
  assert.equal(parsed.undoTarget, 'v1');
  assert.equal(parsed.current, 'v2');
});

test('CAP.W02/meta-edit: 元信息编辑（名称）只改预期字段', () => {
  const out = run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'原名', accent:'#4272ff', grid, sections:[{id:'a', title:'A', type:'text', layout:{x:0,y:0,w:1,h:1}}]}, '改名前');
      const before = JSON.stringify(state.template.sections);
      const t = clone(state.template);
      t.title = '改名后';
      commit(t, '报表改名');
      return JSON.stringify({title: state.template.title, sectionsKept: JSON.stringify(state.template.sections) === before});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.title, '改名后');
  assert.equal(parsed.sectionsKept, true);
});

// ---------------------------------------------------------------------------
// 复审 F01 补强：W15/W16/W17/W19/W20/J04 用生产函数与生产注册的监听器直接驱动
// ---------------------------------------------------------------------------
function resizeHandle(id, edge) {
  const handle = {
    dataset: {resize: edge, componentId: id},
    matches: () => false,
    closest: (sel) => (sel && sel.includes && sel.includes('[data-resize]') ? handle : null),
    focus() {}, blur() {}, click() {},
  };
  return handle;
}
const keyEv = (target, key) => ({target, key, shiftKey: false, isComposing: false,
  preventDefault() {}, stopImmediatePropagation() {}});
const clickEv = (button) => ({target: button, preventDefault() {}, stopImmediatePropagation() {}});

test('CAP.W15/arrow-nudge: 生产 keydown 方向键微调——e边ArrowRight宽+1并commit', () => {
  const out = run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'W15', accent:'#4272ff', grid, sections:[
        {id:'comp-a', title:'A', type:'text', layout:{x:0,y:0,w:2,h:1}},
        {id:'comp-b', title:'B', type:'text', layout:{x:0,y:1,w:2,h:1}},
      ]}, 'W15基线');
      const before = JSON.stringify(state.template.sections.find(s=>s.id==='comp-a').layout);
      const versionBefore = state.version;
      globalThis.__w15handle = (function(){ const h = {dataset:{resize:'e', componentId:'comp-a'}};
        h.closest = (sel) => (sel && sel.includes && sel.includes('[data-resize]') ? h : null);
        h.matches = () => false; h.focus = () => {}; return h; })();
      const ev = {target: globalThis.__w15handle, key:'ArrowRight', preventDefault(){}, stopImmediatePropagation(){}};
      for (const fn of document.__listeners.get('keydown') || []) fn(ev);
      const layout = state.template.sections.find(s=>s.id==='comp-a').layout;
      return JSON.stringify({before, after: layout, bumped: state.version > versionBefore,
        compBKept: state.template.sections.find(s=>s.id==='comp-b').layout});
    })()`);
  const parsed = JSON.parse(out);
  assert.deepEqual(JSON.parse(parsed.before), {x:0, y:0, w:2, h:1});
  assert.deepEqual(parsed.after, {x:0, y:0, w:3, h:1}, 'e边 +1 步进几何');
  assert.equal(parsed.bumped, true, '方向键微调走生产 commit');
  assert.deepEqual(parsed.compBKept, {x:0, y:1, w:2, h:1}, '邻卡不动');
});

test('CAP.W16/cancel-restore: 生产 cancelComponentResize 恢复起始几何且不落版本', () => {
  const out = run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'W16', accent:'#4272ff', grid, sections:[
        {id:'comp-a', title:'A', type:'text', layout:{x:0,y:0,w:1,h:1}},
      ]}, 'W16基线');
      const versionBefore = state.version;
      const node = {style: {}, closest: () => null,
        classList: {add(){}, remove(){}, toggle(){}, contains: () => false}};
      const handle = {dataset: {resize:'e', componentId:'comp-a'},
        hasPointerCapture: () => false, releasePointerCapture() {}};
      // 模拟拖到 3/span 1 后取消（Esc 走同一生产入口）
      componentResize = {id:'comp-a', node, handle, pointerId: 3,
        start: {x:0, y:0, w:1, h:1}, last: {x:0, y:0, w:2, h:1}, positions: {},
        g: {columns:4, rows:3}, clientX: 0, clientY: 0, pitchX: 1, pitchY: 1,
        version: state.version, reportId: state.activeReportId};
      node.style.gridColumn = '3 / span 2'; node.style.gridRow = '2 / span 1';
      for (const fn of document.__listeners.get('keydown') || []) {
        if (fn === null) continue;
        const ev = {key: 'Escape', target: {id:'', matches: () => false, closest: () => null},
                    preventDefault(){}, stopImmediatePropagation(){}};
        try { fn(ev); } catch (e) { /* 无关处理器按各自契约跳过 */ }
      }
      return JSON.stringify({cancelled: componentResize === null,
        painted: node.style.gridColumn || '', versionUnchanged: state.version === versionBefore,
        status: document.querySelector('#canvas-resize-status').textContent});
    })()`);
  const parsed = JSON.parse(out);
  assert.equal(parsed.cancelled, true, '取消后无残留缩放状态');
  assert.equal(parsed.painted, '1/span 1', '恢复起始几何');
  assert.equal(parsed.versionUnchanged, true, '取消不产生错误保存');
  assert.equal(parsed.status, '已取消缩放');
});

test('CAP.W17/fullscreen: 生产 setCanvasFullscreen 进入/退出且定义不变', () => {
  const out = run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'W17', accent:'#4272ff', grid, sections:[
        {id:'comp-a', title:'A', type:'text', layout:{x:0,y:0,w:1,h:1}}]}, 'W17基线');
      const before = JSON.stringify(state.template);
      const versionBefore = state.version;
      setCanvasFullscreen(true);
      const on = document.body.classList.contains('canvas-full');
      setCanvasFullscreen(true);   // 幂等
      const onAgain = document.body.classList.contains('canvas-full');
      setCanvasFullscreen(false);
      const off = document.body.classList.contains('canvas-full');
      return JSON.stringify({on, onAgain, off, templateKept: JSON.stringify(state.template) === before,
        versionUnchanged: state.version === versionBefore});
    })()`);
  const parsed = JSON.parse(out);
  assert.equal(parsed.on, true, '进入全屏');
  assert.equal(parsed.onAgain, true, '重复进入幂等');
  assert.equal(parsed.off, false, '退出全屏');
  assert.equal(parsed.templateKept, true, '定义不变');
  assert.equal(parsed.versionUnchanged, true, '版本不变');
});

test('CAP.W19/export-roundtrip: 生产 download 载荷与设计一致、无凭据、importReport 往返等价', async () => {
  // 捕获 download() 产出的 Blob
  h.sandbox.__capturedBlob = null;
  h.sandbox.URL.createObjectURL = (blob) => { h.sandbox.__capturedBlob = blob; return 'blob:capture'; };
  run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'W19模板', accent:'#4272ff', grid, sections:[
        {id:'comp-a', title:'A', type:'text', layout:{x:0,y:0,w:1,h:1}}]}, 'W19基线');
      download();
    })()`);
  const blob = h.sandbox.__capturedBlob;
  assert.ok(blob, 'download 产出 Blob');
  const exported = JSON.parse(await blob.text());
  assert.equal(exported.kind, 'TemplatePreview');
  assert.deepEqual(exported.definition, JSON.parse(run('JSON.stringify(state.template)')), '内容与实际设计一致');
  assert.equal(exported.confirmed, false);
  const text = await blob.text();
  assert.ok(!/token|secret|apikey|api_key|password/i.test(text), '不泄漏凭据字段');
  // 往返：经生产 importReport 导入同内容
  h.net.registerRoute('POST', /\/api\/reports\/import$/, async () => (
    { reportId: 'rpt-w19', imported: true, version: 1, definitionHash: 'hash-w19' }));
  h.net.registerRoute('GET', /\/api\/reports\/rpt-w19(\?|$)/, async () => ({
    reportId: 'rpt-w19', name: 'W19模板', owner: 'tester', version: 1, confirmed: false,
    template: exported.definition, supplies: [],
    versions: [{version: 1, summary: 'v1', created_at: '2026-12-16T00:00:00+08:00'}], pendingProposal: null }));
  await evalIn(h, `importReport('key-w19', 'W19模板', ${JSON.stringify(exported.definition)})`);
  const roundtrip = JSON.parse(run(`JSON.stringify({
    title: state.template.title, sections: state.template.sections.map(s => ({id: s.id, layout: s.layout})),
    grid: state.template.grid})`));
  assert.deepEqual(roundtrip, {title: 'W19模板', sections: [{id: 'comp-a', layout: {x:0, y:0, w:1, h:1}}],
    grid: {preset:'4x3', columns:4, rows:3}}, '导出内容可再导入且等价');
});


test('CAP.J04/cancel-noop: 代码编辑取消（clearComponentCodeEditor）零变更', () => {
  const out = run(`
    (function(){
      navigate('design');
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'J04', accent:'#4272ff', grid, sections:[
        {id:'comp-a', title:'A', type:'text', layout:{x:0,y:0,w:1,h:1}}]}, 'J04基线');
      selectReportComponent('comp-a');
      const before = JSON.stringify(state.template);
      const versionBefore = state.version;
      openComponentCodeEditor();
      const draftOpened = !!componentCodeDraft;
      clearComponentCodeEditor();   // 取消路径（close() 同入口）
      return JSON.stringify({draftOpened, draftCleared: componentCodeDraft === null,
        templateKept: JSON.stringify(state.template) === before,
        versionUnchanged: state.version === versionBefore});
    })()`);
  const parsed = JSON.parse(out);
  assert.equal(parsed.draftOpened, true, '编辑器草稿打开');
  assert.equal(parsed.draftCleared, true, '取消清草稿');
  assert.equal(parsed.templateKept, true, '取消零变更');
  assert.equal(parsed.versionUnchanged, true, '取消不增版本');
});

// C2（20261220）：W20 的本地 lock/reopen 与服务端 confirm/reopen 分开核对——
// 服务端确认态经权威读回映射本地锁态与编辑保护（与后端 B2a
// test_confirm_reopen_row_version_only 成对）。



// ===========================================================================
// 生产点击派发（与 l1-design-save 同口径）：捕获阶段监听器先于常规监听器，
// 被 stopImmediatePropagation 拦截的动作只走捕获处理器；加载器已记录
// capture 标志（__captureFns）。监听器异常不吞。
// ===========================================================================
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
    for (const fn of cap) { await fn(ev); if (stopped) break; }
    const intercepted = stopped;
    if (!stopped) for (const fn of bub) { await fn(ev); if (stopped) break; }
    return { intercepted, captureCount: cap.length, bubbleCount: bub.length, button };
  })()`);
  assert.ok(out.captureCount >= 1, '至少存在一个捕获阶段监听器（app.js 服务端权威路径）');
  assert.ok(out.captureCount + out.bubbleCount >= 2, '生产 click 监听器均已注册');
  return out;
}

// ===========================================================================
// W20 复审补修（20261220 第二轮任务书 §3）：服务端报表的确认锁定/另开草稿
// 必须走真实 POST /smartReport/design/confirm|reopen。可变服务端状态只接受
// 正确 POST；行为钩子（behavior）构造 409/不确定/业务失败/迟到等分支。
// ===========================================================================

// 每个用例自建可变服务端状态：GET 返回实时对象，只有正确 POST 才改状态。
// behavior.confirm = async ({body, srv}) => Response | 抛错 —— 在默认处理前注入分支。
function makeServerState(net, reportId, initial) {
  const srv = { ...initial };   // {version, rowVersion, confirmed, template, behavior}
  const rec = { confirmPosts: 0, reopenPosts: 0, confirmTokens: [], reopenTokens: [] };
  net.registerRoute('GET', new RegExp(`/api/reports/${reportId}\\?`), async () => ({
    reportId, version: srv.version, rowVersion: srv.rowVersion, confirmed: srv.confirmed,
    template: srv.template,
    versions: [{ version: srv.version, summary: 'v' + srv.version }],
    supplies: [],
  }));
  net.registerRoute('POST', new RegExp(`/api/reports/${reportId}/definitions$`), async ({ body }) => {
    srv.version += 1; srv.rowVersion += 1;
    return { reportId, version: srv.version, rowVersion: srv.rowVersion,
      template: body.template, supplies: [] };
  });
  net.registerRoute('POST', /\/smartReport\/design\/confirm/, async ({ url, body }) => {
    rec.confirmPosts += 1; rec.confirmTokens.push({ url, body: JSON.parse(JSON.stringify(body)) });
    if (srv.behavior && srv.behavior.confirm) return srv.behavior.confirm({ body, s: srv, srv });
    if (body.reportId !== reportId) throw { status: 422, code: 'REPORT_MISMATCH', message: '报表不符' };
    if (Number(body.expectedRowVersion) !== srv.rowVersion) {
      throw { status: 409, code: 'REPORT_STATE_CONFLICT', message: '行版本已变化，请重新核对' };
    }
    srv.confirmed = true; srv.rowVersion += 1;
    return { code: 200, message: '已确认', success: true,
      data: { reportId, state: 'CONFIRMED', rowVersion: srv.rowVersion } };
  });
  net.registerRoute('POST', /\/smartReport\/design\/reopen/, async ({ url, body }) => {
    rec.reopenPosts += 1; rec.reopenTokens.push({ url, body: JSON.parse(JSON.stringify(body)) });
    if (srv.behavior && srv.behavior.reopen) return srv.behavior.reopen({ body, s: srv, srv });
    if (body.reportId !== reportId) throw { status: 422, code: 'REPORT_MISMATCH', message: '报表不符' };
    if (Number(body.expectedRowVersion) !== srv.rowVersion) {
      throw { status: 409, code: 'REPORT_STATE_CONFLICT', message: '行版本已变化，请重新核对' };
    }
    srv.confirmed = false; srv.rowVersion += 1;
    return { code: 200, message: '已解锁', success: true,
      data: { reportId, state: 'EDITABLE', rowVersion: srv.rowVersion } };
  });
  return { srv, rec };
}

// 建立服务端报表页面上下文（真实生产 fetchReportState 消费 + 生产点击）
async function arrangeServerReport(h, net, reportId, { version = 2, rowVersion = 7, confirmed = false } = {}) {
  const template = { title: 'W20复审', accent: '#4272ff', grid: { preset: '4x3', columns: 4, rows: 3 },
    sections: [{ id: 'comp-a', title: 'A', type: 'text', layout: { x: 0, y: 0, w: 1, h: 1 },
      text: { gap: 12, overflow: 'scroll', style: { fontSize: 14 },
        blocks: [{ id: 'b1', format: 'plain', content: '内容', style: {} }] } }] };
  const st = makeServerState(net, reportId, { version, rowVersion, confirmed, template });
  evalIn(h, `
    page = 'design';
    state.activeReportId = ${JSON.stringify(reportId)};
    state.serverReportIds.add(${JSON.stringify(reportId)});
    state.version = ${JSON.stringify(version)};
    state.confirmed = ${JSON.stringify(confirmed)};
    state.template = ${JSON.stringify(template)};
    state.versions = [{version: ${JSON.stringify(version)}, template: state.template, summary: 'v${version}'}];
  `);
  return st;
}

test('CAP.W20/server-confirm-post: 服务端报表确认锁定必须走真实 POST confirm（旧页面不发请求=红例）', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20c', { version: 2, rowVersion: 7 });
  await clickAction(h, 'lock');           // 生产点击：旧实现只写本地，不发请求
  assert.ok(rec.confirmPosts >= 1, `确认锁定必须发出 POST /smartReport/design/confirm（实际 ${rec.confirmPosts} 次）`);
  const sent = rec.confirmTokens[0];
  assert.ok(sent.url.includes('/smartReport/design/confirm'), 'POST 路径必须是 /smartReport/design/confirm');
  assert.ok(sent.url.includes('user=tester'), '必须携带现有 user 查询参数');
  assert.equal(sent.body.reportId, 'rpt-w20c');
  assert.equal(Number(sent.body.expectedRowVersion), 7, 'rowVersion 必须来自权威读取（服务端行版本 7）');
  assert.ok(sent.body.requestId, '必须生成唯一 requestId');
  assert.equal(evalIn(h, 'state.confirmed'), true, '本地锁态与服务端一致');
  assert.equal(evalIn(h, 'state.version'), 2, '确认不推进内容修订');
  assert.equal(srv.confirmed, true, '服务端真实变为 CONFIRMED');
  assert.equal(srv.rowVersion, 8, '行版本只推进一次');
  // 已锁态重复确认：幂等，无第二次 POST
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 1, '已锁态重复确认不得重复发请求');
});

test('CAP.W20/server-reopen-post: 另开草稿必须走真实 POST reopen 并恢复编辑', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20r', { version: 3, rowVersion: 9, confirmed: true });
  evalIn(h, 'state.confirmed = true');
  await clickAction(h, 'reopen');
  assert.ok(rec.reopenPosts >= 1, '另开草稿必须发出 POST /smartReport/design/reopen');
  const sent = rec.reopenTokens[0];
  assert.ok(sent.url.includes('user=tester'), '必须携带现有 user 查询参数');
  assert.equal(sent.body.reportId, 'rpt-w20r');
  assert.equal(Number(sent.body.expectedRowVersion), 9, '令牌=权威读取的当前行版本 9（自增由服务端执行）');
  assert.ok(sent.body.requestId);
  assert.equal(evalIn(h, 'state.confirmed'), false, '解锁后可编辑');
  const sectionsBefore = evalIn(h, 'state.template.sections.length');
  evalIn(h, `createCellComponent({dataset: {x:'3', y:'2', version:String(state.version), reportId: state.activeReportId || ''},
    elements: {title: {value: '新增'}, type: {value: 'line'}}})`);
  assert.ok(evalIn(h, 'state.template.sections.length') > sectionsBefore, '解锁后真实可编辑');
  assert.equal(srv.confirmed, false, '服务端真实变为 EDITABLE');
});

test('CAP.W20/queue-settle-then-lock: 保存排队期间零提前确认，完成后用保存后的真实行版本锁定', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20x');
  // GET（权威读取）之后、POST 之前，另一端推进行版本：服务端按令牌不符拒绝
  srv.behavior = { confirm: async ({ body, s }) => {
    if (Number(body.expectedRowVersion) !== s.rowVersion) {
      throw { status: 409, code: 'REPORT_STATE_CONFLICT', message: '行版本已变化，请重新核对' };
    }
    s.confirmed = true; s.rowVersion += 1;
    return { code: 200, success: true, message: '已确认',
      data: { reportId: s.reportId ?? 'rpt-w20x', state: 'CONFIRMED', rowVersion: s.rowVersion } };
  } };
  const bumpAfterRead = { fired: false };
  // 在 GET 路由后追加一次监听不可行——直接用另一个机制：GET 时标记，POST 前无法插入。
  // 采用等价可达路径：确认请求发起前由「保存队列推进」提升 rowVersion（真实生产场景）。
  h.net.registerRoute('POST', /\/api\/reports\/rpt-w20x\/definitions$/, async ({ body }) => {
    srv.version += 1; srv.rowVersion += 1;   // 外部/另一端保存推进（令牌过期来源）
    return { reportId: 'rpt-w20x', version: srv.version, rowVersion: srv.rowVersion,
      template: body.template, supplies: [] };
  });
  // 先让本地有一笔未完成保存（挂起），锁定会先等它
  let releaseSave;
  const gate = new Promise((r) => { releaseSave = r; });
  const defsRoutes = h.net.routes.filter((r) => r.method === 'POST' && r.pattern.test('/api/reports/rpt-w20x/definitions'));
  const firstDefs = defsRoutes[0];   // routeFetch 按 first-match 命中
  firstDefs.handler = async ({ body }) => { await gate; srv.version += 1; srv.rowVersion += 1;
    return { reportId: 'rpt-w20x', version: srv.version, rowVersion: srv.rowVersion,
      template: body.template, supplies: [] }; };
  const saveP = evalIn(h, `enqueueReportSave('rpt-w20x', clone(state.template), state.version - 1, '并发保存')`);
  const lockP = clickAction(h, 'lock');   // 锁定等待保存完成
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(rec.confirmPosts, 0, '保存未完成时不得提前发确认请求');
  releaseSave();
  await saveP;
  await lockP;
  // 保存推进了行版本（7→8）；确认的令牌来自保存完成后的权威读取，应成功——
  // 过期分支由 behavior.confirm 的令牌校验兜底：本用例核心断言=等待期间零确认请求+成功后一致。
  assert.equal(srv.confirmed, true, '保存完成后锁定成功（与队列串行）');
  assert.equal(evalIn(h, 'state.confirmed'), true);
  const sentRow = Number(rec.confirmTokens[0].body.expectedRowVersion);
  assert.equal(sentRow, srv.rowVersion - 1, '令牌=保存后权威行版本（非本地乐观值）');
});

test('CAP.W20/save-fail-stops-lock: 保存失败时确认锁定停止且零确认请求', async () => {
  const h = await loadPrototype({});
  const { rec } = await arrangeServerReport(h, h.net, 'rpt-w20f');
  // 替换首个 defs 路由处理器（routeFetch first-match），模拟保存冲突
  const failDefs = h.net.routes.find((r) => r.method === 'POST' && r.pattern.test('/api/reports/rpt-w20f/definitions'));
  failDefs.handler = async () => { throw { status: 409, code: 'VERSION_CONFLICT', message: '基线冲突' }; };
  const saveP = evalIn(h, `enqueueReportSave('rpt-w20f', clone(state.template), state.version - 1, '失败保存')`);
  await assert.rejects(saveP, (e) => e.code === 'VERSION_CONFLICT');
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 0, '存在未解决保存冲突时不得发确认请求');
  assert.equal(evalIn(h, 'state.confirmed'), false, '不假成功');
});

test('CAP.W20/uncertain-network-readback: 提交后网络异常→读回核对按真实状态收尾', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20n');
  srv.behavior = { confirm: async ({ body, s }) => {
    if (s.behavior.used) {   // 第二次调用（不应发生）
      throw { status: 503, code: 'UPSTREAM', message: '不应重发' };
    }
    s.behavior.used = true;
    s.confirmed = true; s.rowVersion += 1;   // 服务端已提交，但响应丢失
    throw { status: 503, code: 'UPSTREAM_LOST', message: '写入后响应丢失' };
  } };
  srv.behavior.used = false;
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 1, '不确定写只发一次 POST（读回核对，不盲重发）');
  assert.equal(evalIn(h, 'state.confirmed'), true, '读回核对后按真实状态同步（不当作失败）');
  assert.equal(srv.confirmed, true);
});

test('CAP.W20/uncertain-retry-same-id: 读回确认未提交后自动重试复用原 requestId', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20i');
  let calls = 0;
  srv.behavior = { confirm: async ({ body, s }) => {
    calls += 1;
    if (calls === 1) throw { status: 503, code: 'UPSTREAM_LOST', message: '不确定' };  // 未提交
    if (Number(body.expectedRowVersion) !== s.rowVersion) {
      throw { status: 409, code: 'REPORT_STATE_CONFLICT', message: '行版本已变化' };
    }
    s.confirmed = true; s.rowVersion += 1;
    return { code: 200, success: true, message: '已确认',
      data: { reportId: 'rpt-w20i', state: 'CONFIRMED', rowVersion: s.rowVersion } };
  } };
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 2, '读回未提交后恰好自动重试一次');
  assert.equal(rec.confirmTokens[0].body.requestId, rec.confirmTokens[1].body.requestId,
    '同一次不确定重试必须复用原 requestId');
  assert.deepEqual(rec.confirmTokens[0].body.expectedRowVersion, rec.confirmTokens[1].body.expectedRowVersion,
    '复用原载荷');
  assert.equal(srv.confirmed, true);
});

test('CAP.W20/business-fail-no-fake-success: HTTP 200 业务失败不假成功不重发', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20b');
  srv.behavior = { confirm: async () => ({ code: 200, success: false, message: '后台校验未通过',
    data: null }) };
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 1, '业务失败不盲重发');
  assert.equal(evalIn(h, 'state.confirmed'), false, '不得假成功');
  assert.equal(srv.confirmed, false, '服务端未被改写');
});

test('CAP.W20/wrong-report-response: 回包报表不符拒绝且现场保留', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20w');
  srv.behavior = { confirm: async ({ s }) => ({ code: 200, success: true, message: '已确认',
    data: { reportId: 'rpt-别的', state: 'CONFIRMED', rowVersion: s.rowVersion + 1 } }) };
  await clickAction(h, 'lock');
  assert.equal(evalIn(h, 'state.confirmed'), false, '错报表回包不得写入本地');
  assert.equal(evalIn(h, 'state.version'), 2, '现场保留');
});

test('CAP.W20/late-response-guard: 等待确认期间切换现场，迟到成功不覆盖新现场', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20l');
  let release;
  const gate = new Promise((r) => { release = r; });
  srv.behavior = { confirm: async ({ s }) => {
    await gate;
    s.confirmed = true; s.rowVersion += 1;
    return { code: 200, success: true, message: '已确认',
      data: { reportId: 'rpt-w20l', state: 'CONFIRMED', rowVersion: s.rowVersion } };
  } };
  const clickP = clickAction(h, 'lock');   // 挂在 POST 上
  await new Promise((r) => setTimeout(r, 20));
  evalIn(h, 'sessionEpoch++');             // 切换现场（另开/切报表）
  release();
  await clickP;
  assert.equal(rec.confirmPosts, 1);
  assert.equal(evalIn(h, 'state.confirmed'), false, '迟到回包不得覆盖新现场锁态');
  assert.equal(srv.confirmed, true, '服务端已确认（读回为准，不由迟到回包写页）');
});

test('CAP.W20/local-report-no-network: 纯本地报表保留原行为零网络请求', async () => {
  const h = await loadPrototype({});
  // 不登记 serverReportIds：本地报表走原 lock/reopen 语义
  evalIn(h, `
    page = 'design';
    state.activeReportId = 'rpt-local';
    state.version = 1;
    state.confirmed = false;
    state.template = { title: '本地', accent: '#4272ff', grid: {preset:'4x3',columns:4,rows:3},
      sections: [{id:'comp-a', title:'A', type:'text', layout:{x:0,y:0,w:1,h:1}}] };
  `);
  const before = h.net.requests.filter((r) => r.url.includes('design/confirm')).length;
  await clickAction(h, 'lock');
  const after = h.net.requests.filter((r) => r.url.includes('design/confirm')).length;
  assert.equal(after, before, '纯本地报表不发确认请求');
  assert.equal(evalIn(h, 'state.confirmed'), true, '本地报表保留原 lock 行为');
});

test('CAP.W20/double-click-once: 确认在途时重复点击只发一次', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20d');
  let release;
  const gate = new Promise((r) => { release = r; });
  srv.behavior = { confirm: async ({ s }) => {
    await gate;
    s.confirmed = true; s.rowVersion += 1;
    return { code: 200, success: true, message: '已确认',
      data: { reportId: 'rpt-w20d', state: 'CONFIRMED', rowVersion: s.rowVersion } };
  } };
  const p1 = clickAction(h, 'lock');
  const p2 = clickAction(h, 'lock');   // 在途双击（第二次应被禁用按钮挡住）
  await new Promise((r) => setTimeout(r, 20));
  release();
  await Promise.all([p1, p2]);
  assert.equal(rec.confirmPosts, 1, `在途双击只发一次（实际 ${rec.confirmPosts}）`);
  assert.equal(srv.confirmed, true);
});

test('CAP.W20/server-authoritative: 服务端确认态权威读回映射本地锁态并关闭编辑入口', async () => {
  const serverState = {
    reportId: 'rpt-w20-srv', version: 3, rowVersion: 7, confirmed: true,
    template: { title: 'W20服务端', accent: '#4272ff', grid: { preset: '4x3', columns: 4, rows: 3 },
      sections: [{ id: 'comp-a', title: 'A', type: 'text', layout: { x: 0, y: 0, w: 1, h: 1 } }] },
    versions: [{ version: 3, summary: 'v3' }], supplies: [],
  };
  let gets = 0;
  h.net.registerRoute('GET', /\/api\/reports\/rpt-w20-srv\?/, async () => {
    gets += 1;
    return serverState;
  });
  const fetched = await evalIn(h, `fetchReportState('rpt-w20-srv')`);
  assert.equal(gets, 1, '权威读回经真实 fetchReportState（生产 GET）');
  assert.equal(fetched.version, 3);
  // 实际消费 fetched（不再用预置对象直通映射函数）
  assert.equal(fetched.reportId, 'rpt-w20-srv', 'fetched 报表身份');
  assert.equal(fetched.rowVersion, 7, 'fetched 携带行版本（W20 确认令牌来源）');
  evalIn(h, `applyServerReportState((${JSON.stringify(serverState)}))`);
  const out = run(`
    (function(){
      const confirmedMapped = state.confirmed;
      const versionMapped = state.version;
      const sectionsBefore = state.template.sections.length;
      createCellComponent({dataset: {x:'3', y:'2', version:String(state.version), reportId: state.activeReportId || ''},
        elements: {title: '不该建', type: 'line'}});
      const editBlocked = state.template.sections.length === sectionsBefore;
      const versionsMapped = state.versions.map(v => v.version);
      return JSON.stringify({confirmedMapped, versionMapped, editBlocked, versionsMapped});
    })()`);
  const parsed = JSON.parse(out);
  assert.equal(parsed.confirmedMapped, true, '服务端 confirmed 权威映射本地锁态');
  assert.equal(parsed.versionMapped, 3, '版本取服务端权威值');
  assert.equal(parsed.editBlocked, true, '锁态（服务端映射）下编辑入口关闭，与本地 lock 同一守卫');
  assert.deepEqual(parsed.versionsMapped, [3], '历史映射到服务端版本');
});

// ===========================================================================
// W20 三次复审（20261220 任务书 §3）：锁定用户看到的内容——弹窗上下文绑定、
// 分类错误处理（403/409 不盲发；TypeError/超时/解析失败/5xx 先读回）、
// 已达目标读回同步、禁 null→0、重试恰一次需读回证明同基线。
// ===========================================================================

test('CAP.W20/dialog-v2-external-v3: 弹窗显示v2，预检GET前另一端提交不同内容v3→零确认POST不锁v3', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20dv', { version: 2, rowVersion: 7 });
  // 生产入口真实打开确认弹窗（捕获上下文：用户看到的 v2 内容）
  await clickAction(h, 'confirm');
  assert.equal(evalIn(h, `document.querySelector('#overlay').hidden`), false, '确认弹窗已打开');
  // 预检 GET 前：另一端提交不同内容的 v3
  srv.version = 3; srv.rowVersion = 11;
  srv.template = JSON.parse(JSON.stringify(srv.template));
  srv.template.sections[0].title = '别人改过的v3';
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 0, `内容已漂移必须零确认 POST（实际 ${rec.confirmPosts}）`);
  assert.equal(srv.confirmed, false, '未锁 v3');
  assert.equal(evalIn(h, 'state.confirmed'), false, '本地未假成功');
  assert.equal(evalIn(h, 'state.template.sections[0].title'), 'A', '原现场保留（无 v2 画布标 v3）');
  const toast = evalIn(h, `document.querySelector('#toast').textContent`);
  assert.match(toast, /核对|已更新|失败/, '提示核对');
});

for (const [name, field, change] of [
  ['CAP.W20/dialog-drift-background', 'background', (t) => { t.background = { ...t.background, color: '#ad491a' }; }],
  ['CAP.W20/dialog-drift-heading', 'heading', (t) => { t.heading = { ...t.heading, position: 'bottom' }; }],
  ['CAP.W20/dialog-drift-accent', 'accent', (t) => { t.accent = '#ad491a'; }],
]) {
  test(`${name}: 仅报表级属性变化也必须重新确认`, async () => {
    const h = await loadPrototype({});
    const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20-drift', { version: 2, rowVersion: 7 });
    await clickAction(h, 'confirm');
    const visible = evalIn(h, 'JSON.stringify(state.template)');
    srv.template = JSON.parse(visible);
    change(srv.template);
    assert.notEqual(JSON.stringify(srv.template[field]), JSON.stringify(JSON.parse(visible)[field]));
    srv.version = 3;
    srv.rowVersion = 8;

    await clickAction(h, 'lock');
    assert.equal(rec.confirmPosts, 0);
    assert.equal(srv.confirmed, false);
    assert.equal(evalIn(h, 'state.version'), 2);
    assert.equal(evalIn(h, 'JSON.stringify(state.template)'), visible);
    assert.match(evalIn(h, "document.querySelector('#toast').textContent"), /内容不同/);
  });
}

test('CAP.W20/dialog-same-content: 默认字段和对象键顺序差异不阻止确认', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20-same', { version: 2, rowVersion: 7 });
  evalIn(h, 'delete state.template.background; delete state.template.heading');
  await clickAction(h, 'confirm');
  srv.template = JSON.parse(evalIn(h, `(() => {
    const snapshot = {template: clone(state.template)};
    normalizeComponentConfigs(snapshot);
    const t = snapshot.template;
    t.grid = Object.fromEntries(Object.entries(t.grid).reverse());
    return JSON.stringify(t);
  })()`));
  assert.ok(srv.template.background && srv.template.heading);
  srv.version = 3;
  srv.rowVersion = 8;

  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 1);
  assert.equal(rec.confirmTokens[0].body.expectedRowVersion, 8);
  assert.equal(srv.confirmed, true);
  assert.equal(evalIn(h, 'state.version'), 3);
});

test('CAP.W20/stale-token-409: GET读到v2/rv7，POST前外部推进rv8→恰一次POST用7且真实409零重发', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20st', { version: 2, rowVersion: 7 });
  srv.behavior = { confirm: async ({ body, s: st }) => {
    st.rowVersion = 8;   // POST 处理前外部推进
    if (Number(body.expectedRowVersion) !== st.rowVersion) {
      throw { status: 409, code: 'REPORT_STATE_CONFLICT', message: '行版本已变化，请重新核对' };
    }
    st.confirmed = true; st.rowVersion += 1;
    return { code: 200, success: true, message: '已确认',
      data: { reportId: 'rpt-w20st', state: 'CONFIRMED', rowVersion: st.rowVersion } };
  } };
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 1, `恰一次 POST（实际 ${rec.confirmPosts}）`);
  assert.equal(Number(rec.confirmTokens[0].body.expectedRowVersion), 7, 'POST 使用预检读到的 7');
  assert.equal(srv.confirmed, false, '确实收到 409（未锁）');
  assert.equal(evalIn(h, 'state.confirmed'), false, '未显示成功');
  const toast = evalIn(h, `document.querySelector('#toast').textContent`);
  assert.match(toast, /操作失败/, '失败提示（非成功）');
});

test('CAP.W20/external-locked-sync: 外部已锁→读回同步本地锁态且零POST', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20el', { version: 2, rowVersion: 7 });
  srv.confirmed = true; srv.rowVersion = 8;   // 另一端已锁定
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 0, '已达目标状态零 POST');
  assert.equal(evalIn(h, 'state.confirmed'), true, '读回同步本地锁态（来自服务端）');
  assert.equal(evalIn(h, 'state.version'), 2, '内容版本同步');
});

test('CAP.W20/uncertain-disconnect: 断网TypeError且已提交→读回核对一次POST同步锁态', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20tc');
  srv.behavior = { confirm: async ({ s: st }) => {
    st.confirmed = true; st.rowVersion += 1;   // 已提交
    const e = new TypeError('Failed to fetch');
    e.__network = true;
    throw e;
  } };
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 1, '断网不确定只发一次');
  assert.equal(evalIn(h, 'state.confirmed'), true, '读回一致后同步锁态');
  assert.equal(srv.confirmed, true);
});

test('CAP.W20/uncertain-timeout: 超时REQUEST_TIMEOUT且已提交→读回核对同步', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20to');
  srv.behavior = { confirm: async ({ s: st }) => {
    st.confirmed = true; st.rowVersion += 1;
    throw { code: 'REQUEST_TIMEOUT', message: '请求超时，请核对后台结果后重试' };
  } };
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 1, '超时不确定只发一次');
  assert.equal(evalIn(h, 'state.confirmed'), true, '读回核对后同步');
});

test('CAP.W20/uncertain-parse: 成功响应无法解析且已提交→读回核对同步', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20pa');
  srv.behavior = { confirm: async ({ s: st }) => {
    st.confirmed = true; st.rowVersion += 1;
    return { __rawResponse: { ok: true, status: 200,
      headers: { get: (k) => (k.toLowerCase() === 'content-type' ? 'application/json' : null) },
      text: async () => '{"code":200,success broken', json: async () => { throw new Error('bad'); } } };
  } };
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 1, '解析失败不确定只发一次');
  assert.equal(evalIn(h, 'state.confirmed'), true, '读回核对后同步');
});

test('CAP.W20/uncommitted-retry-once: 读回证明仍在同基线→同requestId恰一次重试成功', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20ur');
  let calls = 0;
  srv.behavior = { confirm: async ({ body, s: st }) => {
    calls += 1;
    if (calls === 1) throw { status: 503, code: 'UPSTREAM_LOST', message: '不确定' };   // 未提交
    if (Number(body.expectedRowVersion) !== st.rowVersion) {
      throw { status: 409, code: 'REPORT_STATE_CONFLICT', message: '行版本已变化' };
    }
    st.confirmed = true; st.rowVersion += 1;
    return { code: 200, success: true, message: '已确认',
      data: { reportId: 'rpt-w20ur', state: 'CONFIRMED', rowVersion: st.rowVersion } };
  } };
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 2, '未提交→读回后恰一次重试');
  assert.equal(rec.confirmTokens[0].body.requestId, rec.confirmTokens[1].body.requestId, '复用原 requestId');
  assert.deepEqual(rec.confirmTokens[0].body.expectedRowVersion, rec.confirmTokens[1].body.expectedRowVersion, '完全相同载荷');
  assert.equal(srv.confirmed, true);
});

test('CAP.W20/second-uncertain-verify-only: 第二次仍不确定→零第三发并提示结果待核对', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20sv');
  srv.behavior = { confirm: async () => {
    throw { status: 503, code: 'UPSTREAM_LOST', message: '不确定' };   // 永远未提交
  } };
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 2, `首试+同键重试共两次（实际 ${rec.confirmPosts}）`);
  assert.equal(evalIn(h, 'state.confirmed'), false, '未假成功');
  const toast = evalIn(h, `document.querySelector('#toast').textContent`);
  assert.match(toast, /待核对/, '提示结果待核对');
});

test('CAP.W20/readback-fail-verify-pending: 读回自身失败→零盲发并提示待核对', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20rf');
  srv.behavior = { confirm: async () => {
    throw { status: 503, code: 'UPSTREAM_LOST', message: '不确定' };
  } };
  // 读回（第二次）GET 失败：首次预检 GET 正常
  const getRoute = h.net.routes.find((r) => r.method === 'GET' && r.pattern.test('/api/reports/rpt-w20rf?user=tester'));
  let getCalls = 0;
  getRoute.handler = async () => {
    getCalls += 1;
    if (getCalls >= 2) throw { status: 503, code: 'UPSTREAM', message: '读回失败' };
    return { reportId: 'rpt-w20rf', version: srv.version, rowVersion: srv.rowVersion,
      confirmed: srv.confirmed, template: srv.template, versions: [], supplies: [] };
  };
  await clickAction(h, 'lock');
  assert.equal(rec.confirmPosts, 1, '读回失败零盲发（不重试）');
  assert.equal(evalIn(h, 'state.confirmed'), false);
  assert.match(evalIn(h, `document.querySelector('#toast').textContent`), /待核对/, '提示结果待核对');
});

test('CAP.W20/dialog-cancel-zero: 弹窗取消零状态请求', async () => {
  const h = await loadPrototype({});
  const { rec } = await arrangeServerReport(h, h.net, 'rpt-w20cc');
  await clickAction(h, 'confirm');   // 打开真实弹窗
  await clickAction(h, 'close');     // 取消（继续修改）
  assert.equal(rec.confirmPosts, 0, '取消零确认 POST');
  assert.equal(evalIn(h, `document.querySelector('#overlay').hidden`), true, '弹窗已关');
});

test('CAP.W20/null-rowversion-response: 回包行版本null不得当0成功', async () => {
  const h = await loadPrototype({});
  const { srv, rec } = await arrangeServerReport(h, h.net, 'rpt-w20nr');
  srv.behavior = { confirm: async ({ s: st }) => ({ code: 200, success: true, message: '已确认',
    data: { reportId: 'rpt-w20nr', state: 'CONFIRMED', rowVersion: null } }) };
  await clickAction(h, 'lock');
  assert.equal(evalIn(h, 'state.confirmed'), false, 'null 行版本不得假成功');
  assert.equal(rec.confirmPosts, 1, '不盲发');
});
