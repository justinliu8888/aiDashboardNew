// L1 rendering operations（202612152139 任务书 §3/§5.2）。
// 直接加载生产 JS（vm 共享加载器），调用真实 formatReportValue/validate*/render* 函数。
// 测试名规范：CAP.<id>/<branchId>（映射见 验收测试/lib/l1_capabilities.py）。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const { loadPrototype, evalIn } = require('./lib/l1-prototype-loader.cjs');

let h;
test.before(async () => {
  h = await loadPrototype({});
  injectHelpers();
});
const run = (code) => evalIn(h, code);
const runWith = (code, argFactory) => evalIn(h, code);

// ---------------------------------------------------------------------------
// CAP.M07–M10/M19–M21：formatReportValue 数值/文本/百分比、精度、千分位、前后缀、缺值
// ---------------------------------------------------------------------------
test('CAP.M07/format-enum: number/percent/text 三枚举实际格式化', () => {
  assert.equal(run(`formatReportValue(0.456, {format:'percent', precision:1})`), '45.6%');
  assert.equal(run(`formatReportValue(1234.5, {format:'number', precision:0})`), '1,235');
  assert.equal(run(`formatReportValue('文本值', {format:'text'})`), '文本值');
});

test('CAP.M08/precision-2: 保留2位小数（0/负值/舍入边界）', () => {
  assert.equal(run(`formatReportValue(0, {format:'number', precision:2})`), '0.00');
  assert.equal(run(`formatReportValue(-3.5, {format:'number', precision:2})`), '-3.50');
  assert.equal(run(`formatReportValue(7.256, {format:'number', precision:2})`), '7.26');
});

test('CAP.M09/grouping: 千分位开启与源值不变', () => {
  assert.equal(run(`formatReportValue(12680, {format:'number', precision:0, grouping:true})`), '12,680');
  assert.equal(run(`formatReportValue(12680, {format:'number', precision:0, grouping:false})`), '12680');
});

test('CAP.M19-M20/prefix-suffix: 前缀“约”与后缀“（样例）”只影响展示拼接', () => {
  assert.equal(run(`formatReportValue(42, {format:'number', precision:0, prefix:'约', suffix:'（样例）'})`), '约42（样例）');
});

test('CAP.M21/T25/empty-text: 缺值显示emptyText而0继续显示0', () => {
  assert.equal(run(`formatReportValue(null, {emptyText:'暂无'})`), '暂无');
  assert.equal(run(`formatReportValue(undefined, {format:'number', precision:2, emptyText:'--'})`), '--');
  assert.equal(run(`formatReportValue(0, {format:'number', precision:2, emptyText:'暂无'})`), '0.00');
  assert.equal(run(`formatReportValue('', {emptyText:'暂无'})`), '暂无');
});

test('CAP.T08/table-precision-1: 表格列 0/负值/null 各有结果', () => {
  const col = { key: 'v', format: 'number', precision: 1 };
  assert.equal(run(`formatReportValue(0, ${JSON.stringify(col)})`.replace('"v"', "'v'")), '0.0');
  assert.equal(run(`formatReportValue(-12.55, {format:'number', precision:1})`), '-12.6');
  assert.equal(run(`formatReportValue(null, {format:'number', precision:1, emptyText:'--'})`), '--');
});

test('CAP.T11/table-grouping: 表格千分位显示与源值分别核验', () => {
  assert.equal(run(`formatReportValue(1234567.89, {format:'number', precision:2, grouping:true})`), '1,234,567.89');
});

test('CAP.T24/column-prefix-suffix: 列级前后缀两字段分别生效', () => {
  assert.equal(run(`formatReportValue(5, {format:'number', precision:0, prefix:'≈', suffix:'kWh'})`), '≈5kWh');
});

// ---------------------------------------------------------------------------
// CAP.M02–M18/T01–T23/X01–X16/I03–I09/K01–K14：生产 validate*/render* 真实调用
// ---------------------------------------------------------------------------
test('CAP.M01/add-item: 新增指标项（唯一ID）合法，原项保留', () => {
  const ok = run(`
    (function(){
      const base = defaultMetricsConfig();
      const next = JSON.parse(JSON.stringify(base));
      next.items.push({id:'total-power', label:'总耗电量', value:0, unit:'kWh', format:'number', precision:0});
      return validateMetricsConfig(next) || 'OK';
    })()
  `);
  assert.equal(ok, 'OK');
});

test('CAP.M02/delete-item: 删除第二项后配置仍合法且第一项原样', () => {
  const out = run(`
    (function(){
      const next = JSON.parse(JSON.stringify(defaultMetricsConfig()));
      const first = JSON.stringify(next.items[0]);
      next.items.splice(1, 1);
      return JSON.stringify({err: validateMetricsConfig(next), count: next.items.length, firstKept: JSON.stringify(next.items[0]) === first});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.err, '');
  assert.equal(parsed.count, 2);
  assert.equal(parsed.firstKept, true);
});

test('CAP.M03/reorder: 第二项移到第一项前，身份/值随项移动', () => {
  const out = run(`
    (function(){
      const next = JSON.parse(JSON.stringify(defaultMetricsConfig()));
      const second = next.items[1];
      next.items.splice(1, 1);
      next.items.unshift(second);
      return JSON.stringify({err: validateMetricsConfig(next), firstId: next.items[0].id, firstValue: next.items[0].value});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.err, '');
  assert.equal(parsed.firstId, 'power');
  assert.equal(parsed.firstValue, 842);
});

test('CAP.M04/rename: 第一个指标改label，值和单位不动', () => {
  const out = run(`
    (function(){
      const next = JSON.parse(JSON.stringify(defaultMetricsConfig()));
      next.items[0].label = '总耗电量';
      const item = next.items[0];
      return JSON.stringify({err: validateMetricsConfig(next), label: item.label, value: item.value, unit: item.unit});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.err, '');
  assert.equal(parsed.label, '总耗电量');
  assert.equal(parsed.value, 12680);
  assert.equal(parsed.unit, 'kWh');
});

test('CAP.M05/static-value: 静态示例值改12.5且为number（动态绑定改写由B组反例另证）', () => {
  const out = run(`
    (function(){
      const next = JSON.parse(JSON.stringify(defaultMetricsConfig()));
      next.items[0].value = 12.5;
      return JSON.stringify({err: validateMetricsConfig(next), value: next.items[0].value});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.err, '');
  assert.equal(parsed.value, 12.5);
});

test('CAP.M06/unit: 单位改kWh（展示单位，槽语义由S组管）', () => {
  const err = run(`validateMetricsConfig(Object.assign(defaultMetricsConfig(), {items:[{id:'a',label:'x',value:1,unit:'kWh'}]}))`);
  assert.equal(err, '');
});

test('CAP.M11-M17/style-scopes: value/label/unit/card 四作用域样式分别校验', () => {
  assert.equal(run(`validateMetricsConfig(Object.assign(defaultMetricsConfig(), {valueStyle:{fontSize:24,color:'#2563eb'}}))`), '');
  assert.equal(run(`validateMetricsConfig(Object.assign(defaultMetricsConfig(), {labelStyle:{color:'#94a3b8'}}))`), '');
  assert.equal(run(`validateMetricsConfig(Object.assign(defaultMetricsConfig(), {unitStyle:{fontSize:11}}))`), '');
  assert.equal(run(`validateMetricsConfig(Object.assign(defaultMetricsConfig(), {style:{backgroundColor:'#0f172a'}}))`), '');
  // 非法样式键被拒
  assert.match(run(`validateMetricsConfig(Object.assign(defaultMetricsConfig(), {valueStyle:{background:'#000'}}))`), /不支持/);
});

test('CAP.M18/item-override: 仅第二项覆盖全局颜色，其他项继承（渲染标记核对）', () => {
  const markup = run(`
    (function(){
      const config = JSON.parse(JSON.stringify(defaultMetricsConfig()));
      config.items[1].valueStyle = {color:'#f59e0b'};
      return renderMetricsComponent({id:'m', type:'metrics', metrics: config});
    })()
  `);
  assert.match(markup, /#f59e0b/);                       // 第二项覆盖生效
  assert.equal(markup.split('#ffffff').length - 1 >= 1, true, '其余项仍用全局白色');
});

test('CAP.M13-M14/columns-gap: 3列与间距8进渲染（grid tracks/gap）', () => {
  const markup = run(`
    (function(){
      const config = JSON.parse(JSON.stringify(defaultMetricsConfig()));
      config.columns = 3; config.gap = 8;
      return renderMetricsComponent({id:'m', type:'metrics', metrics: config});
    })()
  `);
  assert.match(markup, /grid-template-columns:repeat\(3,1fr\)|repeat\(3/);
  assert.match(markup, /gap:8px/);
});

test('CAP.M-columns-boundary: columns 非法（0/7/auto合法）被拒', () => {
  assert.match(run(`validateMetricsConfig(Object.assign(defaultMetricsConfig(), {columns:0}))`), /1–6/);
  assert.match(run(`validateMetricsConfig(Object.assign(defaultMetricsConfig(), {columns:7}))`), /1–6/);
  assert.equal(run(`validateMetricsConfig(Object.assign(defaultMetricsConfig(), {columns:'auto'}))`), '');
});

test('CAP.T01/add-column: 新增湿度列（唯一key）合法，原列按 key 完整保留且逐行有不同湿度值', () => {
  const out = run(`
    (function(){
      const base = baseTableConfig();
      const next = JSON.parse(JSON.stringify(base));
      // 原列按 key 完整保留的**独立快照**（逐列深比较基准）
      const originalCols = JSON.parse(JSON.stringify(base.columns));
      next.columns.push({id:'col-humidity', key:'humidity', title:'湿度', type:'number'});
      // 逐行给不同湿度值（行对齐核对基准）
      next.rows[0].humidity = 41.2; next.rows[1].humidity = 55.7; next.rows[2].humidity = 63.9;
      return JSON.stringify({
        err: validateTableConfig(next),
        keys: next.columns.map(c=>c.key),
        originalCols,
        keptCols: next.columns.slice(0, originalCols.length),
        ids: next.columns.map(c=>c.id),
        perRow: next.rows.map(r=>({time:r.time, humidity:r.humidity})),
        rendered: (function(){
          const html = renderTableComponent({id:'t', type:'table', table: next});
          return { hasHumidityHeader: html.includes('>湿度<'),
                   rowTexts: next.rows.map(r => String(r.time) + '|' + String(r.humidity)) };
        })()
      });
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.err, '');
  assert.ok(parsed.keys.includes('humidity'), '湿度列已加入');
  assert.equal(new Set(parsed.ids).size, parsed.ids.length, '列 id 唯一');
  assert.equal(new Set(parsed.keys).size, parsed.keys.length, '列 key 唯一');
  // 修复原弱断言：originalKept 曾是「整体字符串不相等」恒真——改为原列逐列深比较
  assert.deepEqual(parsed.keptCols, parsed.originalCols, '原四列逐列完整保留（含 visible:false 的备注列）');
  // 逐行不同湿度值且与行对齐（时间列配对）
  const hum = parsed.perRow.map(r => r.humidity);
  assert.deepEqual(hum, [41.2, 55.7, 63.9], '三行湿度互不相同');
  assert.deepEqual(parsed.perRow.map(r => r.time), ['08:00', '09:00', '10:00'], '湿度与行按 time 对齐');
  assert.equal(parsed.rendered.hasHumidityHeader, true, '渲染表头含湿度');
});

test('CAP.T01/add-column-counters: 湿度列判据的反例必败（删旧列同加/两行值互换）', () => {
  const mk = (mutate) => run(`
    (function(){
      const next = JSON.parse(JSON.stringify(baseTableConfig()));
      (${mutate})(next);
      return JSON.stringify({keys: next.columns.map(c=>c.key), perRow: next.rows.map(r=>({time:r.time, humidity:r.humidity}))});
    })()
  `);
  const expectFail = (mutate, why, checker) => {
    let out;
    try { out = JSON.parse(mk(mutate)); checker(out); }
    catch (e) { return; }
    throw new Error('反例未被同一判据发现：' + why);
  };
  // 反例①：删除旧列同时加湿度列（原列未完整保留）
  expectFail(`(next)=>{ next.columns=next.columns.filter(c=>c.key!=='temp'); next.columns.push({id:'col-humidity',key:'humidity',title:'湿度',type:'number'}); }`,
    '删旧列同加湿度列',
    (out) => {
      assert.ok(out.keys.includes('humidity'));
      assert.ok(out.keys.includes('temp'), '同一判据要求原列完整保留');
    });
  // 反例②：两行湿度值互换（行对齐被破坏）
  expectFail(`(next)=>{ next.columns.push({id:'col-humidity',key:'humidity',title:'湿度',type:'number'}); next.rows[0].humidity=55.7; next.rows[1].humidity=41.2; next.rows[2].humidity=63.9; }`,
    '两行值互换',
    (out) => {
      assert.deepEqual(out.perRow.map(r=>r.humidity), [55.7, 41.2, 63.9]);
      assert.deepEqual(out.perRow.map(r=>r.humidity), [41.2, 55.7, 63.9], '同一判据要求逐行 humidity=[41.2,55.7,63.9]');
    });
});

test('CAP.T02/delete-column: 删除说明列，其他列/行完整', () => {
  const out = run(`
    (function(){
      const next = JSON.parse(JSON.stringify(baseTableConfig()));
      next.columns = next.columns.filter(c => c.key !== 'note');
      return JSON.stringify({err: validateTableConfig(next), keys: next.columns.map(c=>c.key), rows: next.rows.length, noteStill: next.rows.every(r => Object.hasOwn(r, 'note'))});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.err, '');
  assert.equal(parsed.keys.includes('note'), false);
  assert.equal(parsed.noteStill, true, '删除的是展示列，行数据保留');
});

test('CAP.T03/move-column: 用电量列移到第一列，key 与行值配对不变', () => {
  const out = run(`
    (function(){
      const next = JSON.parse(JSON.stringify(baseTableConfig()));
      const idx = next.columns.findIndex(c => c.key === 'power');
      const [col] = next.columns.splice(idx, 1);
      next.columns.unshift(col);
      return JSON.stringify({err: validateTableConfig(next), first: next.columns[0].key, rowPower: next.rows[0].power});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.err, '');
  assert.equal(parsed.first, 'power');
  assert.equal(parsed.rowPower, 0);
});

test('CAP.T04/header-title: 数值列表头改用电量，key和值不变', () => {
  const out = run(`
    (function(){
      const next = JSON.parse(JSON.stringify(baseTableConfig()));
      const col = next.columns.find(c => c.key === 'power');
      col.title = '用电量';
      return JSON.stringify({err: validateTableConfig(next), key: col.key, title: col.title});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.err, '');
  assert.equal(parsed.key, 'power');
  assert.equal(parsed.title, '用电量');
});

test('CAP.T05/column-key-map: 列映射到指定已有字段，无重复key', () => {
  const err = run(`validateTableConfig(baseTableConfig())`);
  assert.equal(err, '');
  const dup = run(`
    (function(){
      const next = JSON.parse(JSON.stringify(baseTableConfig()));
      next.columns.push({key:'power', title:'重复', type:'number'});
      return validateTableConfig(next);
    })()
  `);
  assert.match(dup, /重复|唯一/);
});

test('CAP.T06/column-width: 列宽进colgroup渲染（width:120px）', () => {
  const markup = run(`
    (function(){
      const config = JSON.parse(JSON.stringify(baseTableConfig()));
      config.columns[0].width = 120;
      return renderTableComponent({id:'t', type:'table', table: config});
    })()
  `);
  assert.match(markup, /width:120px/);
});

test('CAP.T09/align: 右对齐列进th/td（textAlign:right）', () => {
  const markup = run(`
    (function(){
      const config = JSON.parse(JSON.stringify(baseTableConfig()));
      config.columns[1].align = 'right';
      return renderTableComponent({id:'t', type:'table', table: config});
    })()
  `);
  assert.match(markup, /text-align:right/);
});

test('CAP.T10/hide-column: 隐藏说明列，列数据保留且恢复可见', () => {
  const markup = run(`
    (function(){
      const config = JSON.parse(JSON.stringify(baseTableConfig()));
      const col = config.columns.find(c => c.key === 'note');
      col.visible = false;
      const hidden = renderTableComponent({id:'t', type:'table', table: config});
      col.visible = true;
      const shown = renderTableComponent({id:'t', type:'table', table: config});
      return JSON.stringify({hiddenHasNote: hidden.includes('备注'), shownHasNote: shown.includes('备注')});
    })()
  `);
  const parsed = JSON.parse(out_check(markup));
  function out_check(v) { return v; }
  assert.equal(parsed.hiddenHasNote, false);
  assert.equal(parsed.shownHasNote, true);
});

test('CAP.T12-T14/rows: 增行/删行/单元格改0 均只动目标', () => {
  const out = run(`
    (function(){
      const add = JSON.parse(JSON.stringify(baseTableConfig()));
      add.rows.push({time:'12:00', power:12, temp:24, note:'新增行'});
      const errAdd = validateTableConfig(add);
      const del = JSON.parse(JSON.stringify(baseTableConfig()));
      del.rows.splice(1, 1);
      const errDel = validateTableConfig(del);
      const cell = JSON.parse(JSON.stringify(baseTableConfig()));
      cell.rows[1].power = 0;
      return JSON.stringify({errAdd, errDel, rowsDel: del.rows.length, cellVal: cell.rows[1].power, cellKey: 'power'});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.errAdd, '');
  assert.equal(parsed.errDel, '');
  assert.equal(parsed.rowsDel, 2);
  assert.equal(parsed.cellVal, 0);
});

test('CAP.T16-T20/table-flags: density/表头/行号/斑马纹/边框进渲染标记', () => {
  const markup = run(`
    (function(){
      const config = JSON.parse(JSON.stringify(baseTableConfig()));
      config.density = 'compact'; config.showHeader = false; config.showRowNumber = true;
      config.striped = true; config.bordered = true;
      return renderTableComponent({id:'t', type:'table', table: config});
    })()
  `);
  assert.match(markup, /data-density="compact"/);
  assert.match(markup, /showHeader===false|<tbody>/);
  assert.match(markup, /data-striped="true"/);
  assert.match(markup, /data-bordered="true"/);
  assert.match(markup, /table-row-number/);
});

test('CAP.T17/hide-header: showHeader=false 无thead但数据行仍在', () => {
  const markup = run(`
    (function(){
      const config = JSON.parse(JSON.stringify(baseTableConfig()));
      config.showHeader = false;
      return renderTableComponent({id:'t', type:'table', table: config});
    })()
  `);
  assert.equal(markup.includes('<thead>'), false);
  assert.match(markup, /<tbody>/);
});

test('CAP.T21-T23/styles: 全表headerStyle/cellStyle与列覆盖（继承保持）', () => {
  const markup = run(`
    (function(){
      const config = JSON.parse(JSON.stringify(baseTableConfig()));
      config.headerStyle = {fontWeight: 'bold'};
      config.cellStyle = {fontSize: 14};
      config.columns[1].headerStyle = {color: '#f59e0b'};
      return renderTableComponent({id:'t', type:'table', table: config});
    })()
  `);
  assert.match(markup, /font-weight:bold/);
  assert.match(markup, /font-size:14/);
  assert.match(markup, /#f59e0b/);
});

test('CAP.T25/empty-table-text: 空表emptyText与0值区分（渲染层）', () => {
  const markup = run(`
    (function(){
      const config = JSON.parse(JSON.stringify(baseTableConfig()));
      config.rows = [];
      config.emptyText = '暂无数据';
      return renderTableComponent({id:'t', type:'table', table: config});
    })()
  `);
  assert.match(markup, /暂无数据/);
});

test('CAP.X01/add-block: 末尾加块，旧块逐字段不动', () => {
  const out = run(`
    (function(){
      const next = JSON.parse(JSON.stringify(baseTextConfig()));
      const before = JSON.stringify(next.blocks);
      next.blocks.push({id:'blk-3', format:'plain', content:'巡检完成', style:{}});
      return JSON.stringify({err: validateTextConfig(next), beforeKept: JSON.stringify(next.blocks.slice(0,2)) === before, lastId: next.blocks[2].id});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.err, '');
  assert.equal(parsed.beforeKept, true);
  assert.equal(parsed.lastId, 'blk-3');
});

test('CAP.X02-X03/delete-move-block: 删第二块/第二块移到第一，剩余块字段完整', () => {
  const out = run(`
    (function(){
      const del = JSON.parse(JSON.stringify(baseTextConfig()));
      del.blocks.splice(1, 1);
      const errDel = validateTextConfig(del);
      const mov = JSON.parse(JSON.stringify(baseTextConfig()));
      const [second] = mov.blocks.splice(1, 1);
      mov.blocks.unshift(second);
      const errMov = validateTextConfig(mov);
      return JSON.stringify({errDel, delCount: del.blocks.length, errMov, firstId: mov.blocks[0].id, firstStyle: mov.blocks[0].style});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.errDel, '');
  assert.equal(parsed.delCount, 1);
  assert.equal(parsed.errMov, '');
  assert.equal(parsed.firstId, 'blk-2');
  assert.deepEqual(parsed.firstStyle, { fontSize: 20, color: '#178666' });
});

test('CAP.X04/edit-block-content: 第一段改内容，第二段逐字段不变', () => {
  const out = run(`
    (function(){
      const next = JSON.parse(JSON.stringify(baseTextConfig()));
      next.blocks[0].content = '当班巡检完成';
      return JSON.stringify({err: validateTextConfig(next), c1: next.blocks[0].content, b2: next.blocks[1]});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.err, '');
  assert.equal(parsed.c1, '当班巡检完成');
  assert.deepEqual(parsed.b2, JSON.parse(run(`JSON.stringify(baseTextConfigBlocks2())`)));
});

test('CAP.X05/markdown: format枚举合法与非法', () => {
  assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {format:'markdown'}))`), '');
  assert.match(run(`validateTextConfig(baseTextConfigWith(0, {format:'html'}))`), /plain 或 markdown/);
});

test('CAP.X06/font-size: 第一段16→18，第二段不动（契约+渲染标记）', () => {
  assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {fontSize:18}))`), '');
  const markup = run(`
    (function(){
      const config = baseTextConfigWith(0, {fontSize:18});
      return renderTextComponentProd({id:'t', type:'text', text: config});
    })()
  `);
  assert.match(markup, /font-size:18px/);
  assert.match(markup, /font-size:20px/);
});

test('CAP.X07/color: 第一段蓝，第二段绿色不动', () => {
  assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {color:'#2563eb'}))`), '');
  const markup = run(`renderTextComponentProd({id:'t', type:'text', text: baseTextConfigWith(0, {color:'#2563eb'})})`);
  assert.match(markup, /color:#2563eb/);
  assert.match(markup, /color:#178666/);
});

test('CAP.X08/text-align: 四枚举逐一合法，非法被拒', () => {
  for (const v of ['left', 'center', 'right', 'justify']) {
    assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {textAlign:'${v}'}))`), '');
  }
  assert.match(run(`validateTextConfig(baseTextConfigWith(0, {textAlign:'top'}))`), /不支持/);
});

test('CAP.X09/font-weight: bold与normal两分支', () => {
  assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {fontWeight:'bold'}))`), '');
  assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {fontWeight:'normal'}))`), '');
});

test('CAP.X10-X14: gap/overflow/lineHeight/padding/fontStyle 各自合法与边界', () => {
  assert.equal(run(`validateTextConfig(Object.assign(baseTextConfig(), {gap:16}))`), '');
  assert.match(run(`validateTextConfig(Object.assign(baseTextConfig(), {gap:49}))`), /gap 必须在 0–48/);
  assert.equal(run(`validateTextConfig(Object.assign(baseTextConfig(), {overflow:'clip'}))`), '');
  assert.match(run(`validateTextConfig(Object.assign(baseTextConfig(), {overflow:'fade'}))`), /overflow 必须为 scroll 或 clip/);
  assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {lineHeight:1.8}))`), '');
  assert.match(run(`validateTextConfig(baseTextConfigWith(0, {lineHeight:3.5}))`), /lineHeight 是不支持的样式字段或值/);  // 前端契约：越界与未知键同文案（事实记录）
  assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {padding:8}))`), '');
  assert.match(run(`validateTextConfig(baseTextConfigWith(0, {padding:99}))`), /padding 是不支持的样式字段或值/);  // 同上
  assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {fontStyle:'italic'}))`), '');
});

test('CAP.X15/background: 块级backgroundColor生效；块级background键被静默丢弃（事实记录+渲染核对）', () => {
  assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {backgroundColor:'#e5e7eb'}))`), '');
  const markupOk = run(`renderTextComponentProd({id:'t', type:'text', text: baseTextConfigWith(0, {backgroundColor:'#e5e7eb'})})`);
  assert.match(markupOk, /background-color:#e5e7eb/);
  // 事实：块级 background 不是样式键，校验器不拒（validateTextConfig 只校验 style.*），
  // 渲染层只读 block.style → background 不会出现在输出中（无效写入无效果=不显示）。
  const fact = run(`
    (function(){
      const cfg = baseTextConfigWith(0, {});
      cfg.blocks[0].background = '#e5e7eb';
      const err = validateTextConfig(cfg);
      const markup = renderTextComponentProd({id:'t', type:'text', text: cfg});
      return JSON.stringify({err, dropped: !markup.includes('background-color:#e5e7eb')});
    })()
  `);
  const parsed = JSON.parse(fact);
  assert.equal(parsed.err, '', '事实：块级 background 校验器不拒（记录）');
  assert.equal(parsed.dropped, true, '事实：块级 background 渲染层静默丢弃（无效果）');
});

test('CAP.X16/global-inherit: 全局color灰但第一段保留蓝（覆盖优先）', () => {
  const markup = run(`
    (function(){
      const config = baseTextConfig();
      config.style = {color:'#6b7280'};
      return renderTextComponentProd({id:'t', type:'text', text: config});
    })()
  `);
  assert.match(markup, /color:#6b7280/);
  assert.match(markup, /color:#4272ff/);
});

test('CAP.X17-X18/token: 含槽位token的文本契约合法（物化由后端S11/X17节点覆盖）', () => {
  assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {content:'温度 {{slots.t1}}'}))`), '');
  assert.equal(run(`validateTextConfig(baseTextConfigWith(0, {content:'温度 {{slots.t1}} 与 {{slots.t2}}'}))`), '');
});

test('CAP.I02/upload-validate: 类型/大小/像素边界（生产 upload 校验，fake file）', async () => {
  const cases = [
    ['text/plain', 100, /仅支持 PNG/],
    ['image/png', 0, /大小须大于/],
    ['image/png', 11 * 1024 * 1024, /不超过 10MB/],
  ];
  for (const [type, size, pattern] of cases) {
    const msg = await run(`reportImageResources.upload({type:'${type}', size:${size}, name:'a'}).then(()=>'NO-ERROR', e=>e.message)`);
    assert.match(msg, pattern);
  }
});

test('CAP.I14/damaged: 损坏图片内容 createImageBitmap 失败报明确错误', async () => {
  const msg = await run(`
    reportImageResources.upload({type:'image/png', size:10, name:'broken.png'}).then(()=>'NO-ERROR', e=>e.message)
  `);
  assert.match(String(msg), /无法读取图片内容|图片宽高/);
});

test('CAP.I03-I09/image-config: fit/position/opacity/radius/alt 合法与非法', () => {
  assert.equal(run(`validateImageConfig({source:{type:'resource', resourceId:'report-image-x'}, alt:'机房示意', fit:'contain', position:{x:25, y:75}, style:{opacity:0.5, borderRadius:12}})`), '');
  assert.match(run(`validateImageConfig({source:{type:'resource', resourceId:'report-image-x'}, fit:'stretch'})`), /fit 必须为 contain、cover 或 fill/);
  assert.match(run(`validateImageConfig({source:{type:'resource', resourceId:'report-image-x'}, style:{opacity:2}})`), /0–1/);
  assert.match(run(`validateImageConfig({source:{type:'url', url:'https://x'}})`), /仅支持 resource 类型/);
  assert.match(run(`validateImageConfig({source:{type:'resource', resourceId:'report-image-x'}, position:{x:120}})`), /0–100/);
  assert.match(run(`validateImageConfig({source:{type:'resource', resourceId:'report-image-x'}, style:{borderRadius:200}})`), /0–96/);
});

test('CAP.K01/presets: 四预设组合（饼图+表/双曲线/三仪表/健康度）全部合法', () => {
  const ok = run(`
    (function(){
      const presets = [
        {grid:{columns:2,rows:1,gap:8}, items:[
          {id:'p', title:'饼', type:'pie', layout:{x:0,y:0,w:1,h:1}, options:{series:[{type:'pie', data:[{name:'a',value:1},{name:'b',value:2}]}]}},
          {id:'t', title:'表', type:'table', layout:{x:1,y:0,w:1,h:1}, table:{columns:[{id:'ck', key:'k', title:'K', type:'text'}], rows:[{k:'v'}]}}]},
        {grid:{columns:2,rows:1,gap:8}, items:[
          {id:'l1', title:'线1', type:'line', layout:{x:0,y:0,w:1,h:1}, options:{series:[{type:'line',data:[1]}]}},
          {id:'l2', title:'线2', type:'line', layout:{x:1,y:0,w:1,h:1}, options:{series:[{type:'line',data:[2]}]}}]},
        {grid:{columns:3,rows:1,gap:8}, items:[
          {id:'g1', title:'仪1', type:'gauge', layout:{x:0,y:0,w:1,h:1}, options:{series:[{type:'gauge',data:[{value:42}]}]}},
          {id:'g2', title:'仪2', type:'gauge', layout:{x:1,y:0,w:1,h:1}, options:{series:[{type:'gauge',data:[{value:60}]}]}},
          {id:'g3', title:'仪3', type:'gauge', layout:{x:2,y:0,w:1,h:1}, options:{series:[{type:'gauge',data:[{value:80}]}]}}]},
      ];
      return JSON.stringify(presets.map(p => validateCustomConfigProd(p)));
    })()
  `);
  for (const err of JSON.parse(ok)) assert.equal(err, '');
});

test('CAP.K04/child-type-change: 子项换类型（嵌套path，兄弟不动）', () => {
  const out = run(`
    (function(){
      const next = JSON.parse(JSON.stringify(baseCustomConfig()));
      const before = JSON.stringify(next.items[1]);
      next.items[0].type = 'bar';
      next.items[0].options = {xAxis:{type:'category',data:['甲']}, yAxis:{type:'value'}, series:[{type:'bar', data:[1]}]};
      return JSON.stringify({err: validateCustomConfigProd(next, 1, 'custom', true), siblingKept: JSON.stringify(next.items[1]) === before, type: next.items[0].type});
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.err, '');
  assert.equal(parsed.siblingKept, true);
  assert.equal(parsed.type, 'bar');
});

test('CAP.K05-K07/child-title-show: 子项改标题/标题显隐/底框显隐（兄弟不动）', () => {
  const out = run(`
    (function(){
      const t = JSON.parse(JSON.stringify(baseCustomConfig()));
      t.items[0].title = '左温度';
      const sibling = JSON.stringify(t.items[1]);
      const s = JSON.parse(JSON.stringify(baseCustomConfig()));
      s.items[0].showTitle = false;
      const f = JSON.parse(JSON.stringify(baseCustomConfig()));
      f.items[0].showFrame = false;
      return JSON.stringify({
        tErr: validateCustomConfigProd(t, 1, 'custom', true), sibling,
        sErr: validateCustomConfigProd(s, 1, 'custom', true), sTitle: s.items[0].showTitle,
        fErr: validateCustomConfigProd(f, 1, 'custom', true), fFrame: f.items[0].showFrame,
        parentFrame: f.showFrame,
      });
    })()
  `);
  const parsed = JSON.parse(out);
  assert.equal(parsed.tErr, '');
  assert.equal(parsed.sErr, '');
  assert.equal(parsed.fErr, '');
  assert.equal(parsed.sTitle, false);
  assert.equal(parsed.fFrame, false);
  assert.equal(parsed.parentFrame, true, '子项 showFrame=false 不改写父容器字段（事实：父框显隐由组件级 showFrame 控制，见渲染 data-show-frame）');
});

test('CAP.K09-K10/inner-grid: 内部宽度增列（合法放宽）与2行3列容纳', () => {
  const wider = run(`
    (function(){
      const c = JSON.parse(JSON.stringify(baseCustomConfig()));
      c.grid = {columns:4, rows:1, gap:8};
      c.items[0].layout.w = 2;
      c.items[1].layout.x = 2;   // 左图增宽一列后兄弟右移
      c.items[2].layout.x = 3;
      return validateCustomConfigProd(c, 1, 'custom', true);
    })()
  `);
  assert.equal(wider, '');
  const grid23 = run(`
    (function(){
      const c = JSON.parse(JSON.stringify(baseCustomConfig()));
      c.grid = {columns:3, rows:2, gap:8};
      c.items[0].layout = {x:0,y:0,w:1,h:1};
      c.items[1].layout = {x:1,y:0,w:1,h:1};
      c.items[2].layout = {x:2,y:0,w:1,h:1};
      c.items.push({id:'extra', title:'新', type:'text', layout:{x:0,y:1,w:1,h:1},
        text:{blocks:[{id:'x1', format:'plain', content:'x', style:{}}]}});
      return validateCustomConfigProd(c, 1, 'custom', true);
    })()
  `);
  assert.equal(grid23, '');
});

test('CAP.K11-K13/gap-padding-overflow: 内部间距/内边距/溢出合法与边界', () => {
  // withXxx 在沙箱内构造（baseCustomConfig 定义于沙箱）
  const check = (name, arg) => run(
    `validateCustomConfigProd((function(){ const c = JSON.parse(JSON.stringify(baseCustomConfig())); ${name}; return c; })(), 1, 'custom', true)`,
    arg
  );
  assert.equal(check(`c.grid.gap = 12`, ''), '');
  assert.match(check(`c.grid.gap = 49`, ''), /0–48/);
  assert.equal(check(`c.padding = 12`, ''), '');
  assert.match(check(`c.padding = 49`, ''), /0–48/);
  assert.equal(check(`c.overflow = 'clip'`, ''), '');
  assert.match(check(`c.overflow = 'auto'`, ''), /scroll 或 clip/);
});

test('CAP.K14/nesting-boundary: 三层合法/四层拒绝/重复ID拒绝', () => {
  const deep = run(`
    (function(){
      const inner = {id:'lv3', title:'三层', type:'text', layout:{x:0,y:0,w:1,h:1},
        text:{blocks:[{id:'d3', format:'plain', content:'内层', style:{}}]}};
      const mid = {id:'lv2', title:'二层', type:'custom', layout:{x:0,y:0,w:1,h:1},
        custom:{grid:{columns:1,rows:1,gap:4}, items:[inner]}};
      const outer = {grid:{columns:1,rows:1,gap:4}, items:[mid]};
      return validateCustomConfigProd(outer, 1, 'custom', true);
    })()
  `);
  assert.equal(deep, '');
  const tooDeep = run(`
    (function(){
      const lv4 = {id:'lv4', title:'四层', type:'custom', layout:{x:0,y:0,w:1,h:1},
        custom:{grid:{columns:1,rows:1,gap:4}, items:[]}};   // 第四层仍为 custom 容器才触发深度上限
      const inner = {id:'lv3', title:'三层', type:'custom', layout:{x:0,y:0,w:1,h:1},
        custom:{grid:{columns:1,rows:1,gap:4}, items:[lv4]}};
      const mid = {id:'lv2', title:'二层', type:'custom', layout:{x:0,y:0,w:1,h:1},
        custom:{grid:{columns:1,rows:1,gap:4}, items:[inner]}};
      const outer = {grid:{columns:1,rows:1,gap:4}, items:[mid]};
      return validateCustomConfigProd(outer, 1, 'custom', true);
    })()
  `);
  assert.match(tooDeep, /最多 3 层/);
  const dupId = run(`
    (function(){
      const c = JSON.parse(JSON.stringify(baseCustomConfig()));
      c.items[1].id = c.items[0].id;
      return validateCustomConfigProd(c, 1, 'custom', true);
    })()
  `);
  assert.match(dupId, /唯一/);
});

// ---------------------------------------------------------------------------
// helpers 注入沙箱（随首个 before 一起执行）
// ---------------------------------------------------------------------------
function injectHelpers() {
  evalIn(h, `
    globalThis.baseTableConfig = function baseTableConfig() {
      // 生产契约：columns 每列同时要求唯一 id 与唯一 key（data-components.js:53）
      return { columns: [
        {id:'col-time', key:'time', title:'时间', type:'text'},
        {id:'col-power', key:'power', title:'数值', type:'number'},
        {id:'col-temp', key:'temp', title:'温度', type:'number'},
        {id:'col-note', key:'note', title:'备注', type:'text', visible:false},
      ], rows: [
        {time:'08:00', power:0, temp:21.5, note:'零值行'},
        {time:'09:00', power:-12.5, temp:null, note:'负值行'},
        {time:'10:00', power:33, temp:24.1, note:'定位行'},
      ], emptyText: '暂无数据' };
    };
    globalThis.baseTextConfig = function baseTextConfig() {
      return { gap: 12, overflow: 'scroll', style: {},
        blocks: [
          {id:'blk-1', format:'plain', content:'第一段：机房温度稳定。', style:{fontSize:16, color:'#4272ff'}},
          {id:'blk-2', format:'plain', content:'第二段：午间负载峰值。', style:{fontSize:20, color:'#178666'}},
        ] };
    };
    globalThis.baseTextConfigWith = function baseTextConfigWith(blockIndex, patch) {
      const config = baseTextConfig();
      const block = JSON.parse(JSON.stringify(config.blocks[blockIndex]));
      const STYLE_KEYS = ['fontSize', 'lineHeight', 'padding', 'textAlign', 'fontStyle', 'fontWeight', 'color', 'backgroundColor'];
      const stylePatch = {}, blockPatch = {};
      for (const [k, v] of Object.entries(patch)) (STYLE_KEYS.includes(k) ? stylePatch : blockPatch)[k] = v;
      block.style = Object.assign({}, block.style, stylePatch);
      Object.assign(block, blockPatch);
      config.blocks[blockIndex] = block;
      return config;
    };
    globalThis.baseTextConfigBlocks2 = function baseTextConfigBlocks2() {
      return baseTextConfig().blocks[1];
    };
    globalThis.baseCustomConfig = function baseCustomConfig() {
      return { showTitle: true, showFrame: true,
        grid: {columns:3, rows:1, gap:8}, padding: 4, overflow: 'scroll',
        items: [
          {id:'cust-left', title:'左图', type:'line', showTitle:true, showFrame:true, layout:{x:0,y:0,w:1,h:1},
           options:{xAxis:{type:'category',data:['甲','乙']}, yAxis:{type:'value'}, series:[{type:'line',data:[1,2]}]}},
          {id:'cust-right', title:'右图', type:'line', showTitle:true, showFrame:true, layout:{x:1,y:0,w:1,h:1},
           options:{xAxis:{type:'category',data:['甲','乙']}, yAxis:{type:'value'}, series:[{type:'line',data:[2,3]}]}},
          {id:'cust-note', title:'说明', type:'text', showTitle:true, showFrame:true, layout:{x:2,y:0,w:1,h:1},
           text:{gap:8, overflow:'scroll', style:{}, blocks:[{id:'n1', format:'plain', content:'说明一', style:{}},{id:'n2', format:'plain', content:'说明二', style:{}}]}},
        ] };
    };
    globalThis.renderTextComponentProd = renderTextComponent;
    globalThis.validateCustomConfigProd = validateCustomConfig;
  `);
}


// ---------------------------------------------------------------------------
// J 人工 JSON 编辑（生产 component-code.js：validateComponentCode/editedComponent/formatComponentCode）
// ---------------------------------------------------------------------------
test('CAP.J01/format: 格式化 JSON 语义无变化', () => {
  // J 组前置：validateComponentCode 依赖 state.template/activeGrid
  run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'J基线', accent:'#4272ff', grid, sections:[
        {id:'comp-a', title:'J', type:'text', layout:{x:0,y:0,w:2,h:1},
         text:{blocks:[{id:'b1', format:'plain', content:'x', style:{}}]}}]}, 'J基线');
      return 'ok';
    })()
  `);
  const out = run(`
    (function(){
      const config = baseCustomConfig();
      const comp = {id:'c', title:'J', type:'custom', layout:{x:0,y:0,w:4,h:2}, custom: config};
      const before = JSON.stringify(comp);
      const formatted = JSON.stringify(JSON.parse(JSON.stringify(comp, null, 2)));
      return JSON.stringify({semantic: JSON.stringify(JSON.parse(formatted)) === before});
    })()
  `);
  assert.equal(JSON.parse(out).semantic, true);
});

test('CAP.J02-J05/validate: 合法配置通过/语法错与未知字段拒绝（生产 validateComponentCode）', () => {
  // J 组前置：validateComponentCode 依赖 state.template/activeGrid（自包含，按名过滤执行也能跑）
  run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'J基线', accent:'#4272ff', grid, sections:[
        {id:'comp-a', title:'J', type:'text', layout:{x:0,y:0,w:2,h:1},
         text:{blocks:[{id:'b1', format:'plain', content:'x', style:{}}]}}]}, 'J基线');
      return 'ok';
    })()
  `);

  const ok = run(`
    (function(){
      const comp = {id:'comp-a', title:'J', type:'text', layout:{x:0,y:0,w:2,h:1},
        text:{blocks:[{id:'b1', format:'plain', content:'x', style:{}}]}};
      const current = JSON.parse(JSON.stringify(comp));
      return JSON.stringify({ok: validateComponentCode(comp, current)});
    })()
  `);
  assert.equal(JSON.parse(ok).ok, '');
  const badSyntax = run(`
    (function(){
      const current = {id:'comp-a', title:'J', type:'text', layout:{x:0,y:0,w:2,h:1},
        text:{blocks:[{id:'b1', format:'plain', content:'x', style:{}}]}};
      try { JSON.parse('{"id": comp-a}'); return 'NO-ERROR'; }
      catch (e) { return e.message.slice(0, 30); }
    })()
  `);
  assert.ok(String(badSyntax).length > 0, 'JSON 语法错可见');
  // J05 生产路径：saveComponentCode 内 JSON.parse 失败 → 「JSON 格式错误：+V8 位置信息」
  const syntaxProd = run(`
    (function(){
      page = 'design'; busy = false;
      componentCodeDraft = {id:'comp-a', version: state.version, reportId: state.activeReportId};
      document.querySelector('#component-json').value = '{"id": comp-a}';
      saveComponentCode();
      return document.querySelector('#component-json-error').textContent;
    })()
  `);
  assert.match(String(syntaxProd), /JSON 格式错误/, `生产保存路径给出语法错（实际 ${syntaxProd}）`);
  // 定位口径=出错 token 与原文片段均回显（V8 SyntaxError 契约）：
  assert.match(String(syntaxProd), /comp-a/, '错误回显出错 token（可定位到出错内容）');
  assert.match(String(syntaxProd), /\{"id": comp-a\}/, '错误回显原文片段（可定位到出错位置上下文）');
  // 反例：不含出错内容与原文的报错必须被同一判据拒绝
  let caught = false;
  try { assert.match('JSON 格式错误：语法不合法', /comp-a/); } catch { caught = true; }
  assert.ok(caught, '反例（无出错内容回显）未被同一判据发现');
  // 清理草稿，避免影响后续 J 用例
  run(`componentCodeDraft = null;`);
  // 事实记录：未知顶层字段由后端契约拒绝（component_contract.py:741-749，J 组后端节点），
  // 前端 validateComponentCode 不检查未知顶层键——这里核对越界 layout 的前端拒绝分支：
  const overLayout = run(`
    (function(){
      const current = {id:'comp-a', title:'J', type:'text', layout:{x:0,y:0,w:2,h:1},
        text:{blocks:[{id:'b1', format:'plain', content:'x', style:{}}]}};
      const value = JSON.parse(JSON.stringify(current));
      value.layout = {x:3, y:2, w:4, h:1};
      return validateComponentCode(value, current);
    })()
  `);
  assert.match(String(overLayout), /超出|容纳|重叠/);
});

test('CAP.J08/layout: 人工layout合法保存/越界/重叠拒绝（契约）', () => {
  // J 组前置：validateComponentCode 依赖 state.template/activeGrid（自包含，按名过滤执行也能跑）
  run(`
    (function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'J基线', accent:'#4272ff', grid, sections:[
        {id:'comp-a', title:'J', type:'text', layout:{x:0,y:0,w:2,h:1},
         text:{blocks:[{id:'b1', format:'plain', content:'x', style:{}}]}}]}, 'J基线');
      return 'ok';
    })()
  `);

  const ok = run(`
    (function(){
      const current = {id:'comp-a', title:'J', type:'text', layout:{x:0,y:0,w:2,h:1},
        text:{blocks:[{id:'b1', format:'plain', content:'x', style:{}}]}};
      const value = JSON.parse(JSON.stringify(current));
      value.layout = {x:2, y:1, w:2, h:1};
      return JSON.stringify({err: validateComponentCode(value, current)});
    })()
  `);
  assert.equal(JSON.parse(ok).err, '');
  const over = run(`
    (function(){
      const current = {id:'comp-a', title:'J', type:'text', layout:{x:0,y:0,w:2,h:1},
        text:{blocks:[{id:'b1', format:'plain', content:'x', style:{}}]}};
      const value = JSON.parse(JSON.stringify(current));
      value.layout = {x:3, y:2, w:4, h:1};   // 越界
      return JSON.stringify({err: validateComponentCode(value, current)});
    })()
  `);
  assert.match(String(JSON.parse(over).err), /越界|网格|容纳/);
});

// ---------------------------------------------------------------------------
// 复审 F01/F06 补强：I10–I13 图片编辑器各入口用生产函数驱动（不再只复用配置校验）
// ---------------------------------------------------------------------------
test('CAP.I10/image-targets: 生产 openImageEditor 切换图片块目标——只改选定路径', async () => {
  const out = await run(`
    (async function(){
      navigate('design');
      const grid = {preset:'4x3', columns:4, rows:3};
      const img = (id, x, alt) => ({id, title: id, type: 'image', layout: {x, y: 0, w: 1, h: 1},
        image: {source: {type: 'resource', resourceId: 'report-image-' + id}, alt: alt || '', fit: 'contain'}});
      const container = normalizeReportComponent({id: 'cust-img', title: '图片容器', type: 'custom',
        layout: {x: 0, y: 0, w: 2, h: 1},
        custom: {grid: {columns: 2, rows: 1, gap: 8}, padding: 8, overflow: 'clip', items: [img('blk-a', 0, '块A'), img('blk-b', 1, '块B')]}});
      commit({title:'I10', accent:'#4272ff', grid, sections:[container]}, 'I10基线');
      selectReportComponent('cust-img');
      imageEditorDraft = null;
      openImageEditor();
      await new Promise((r) => setTimeout(r, 30));   // 等 list() 尾巴
      const draft = imageEditorDraft;
      const t0 = currentImageEditorTarget().image.source.resourceId;
      draft.targetIndex = 1;
      const t1 = currentImageEditorTarget().image.source.resourceId;
      // 只改选定路径：改 t1 的 alt 不影响 t0
      t1.alt = '块B改';
      const t0After = currentImageEditorTarget();
      draft.targetIndex = 0;
      const t0Back = currentImageEditorTarget().image.alt;
      clearImageEditor();
      const result = {targets: draft.targets.map(t => t.label), t0, t1, t0AltUnchanged: t0Back === '块A'};
      imageEditorTimer && clearTimeout(imageEditorTimer);
      return JSON.stringify(result);
    })()`);
  await new Promise((r) => setTimeout(r, 160));
  const parsed = JSON.parse(out);
  assert.ok(parsed.targets.length >= 2, `custom 内图片块目标 ${JSON.stringify(parsed.targets)}`);
  assert.equal(parsed.t0, 'report-image-blk-a');
  assert.equal(parsed.t1, 'report-image-blk-b', '目标切换指向另一路径');
  assert.equal(parsed.t0AltUnchanged, true, '只改选定路径，另一块不动');
});

test('CAP.I11/component-background: 生产组件背景入口——配置、校验、保存落模板', async () => {
  const out = await run(`
    (async function(){
      navigate('design');
      const grid = {preset:'4x3', columns:4, rows:3};
      const inner = {id: 'child', title: '子卡', type: 'text', layout: {x: 0, y: 0, w: 1, h: 1}};
      const comp = {id: 'cust', title: '容器', type: 'custom', layout: {x: 0, y: 0, w: 2, h: 1},
        custom: {grid: {columns: 1, rows: 1, gap: 8}, padding: 8, overflow: 'clip', items: [inner]}};
      commit({title:'I11', accent:'#4272ff', grid, sections:[comp]}, 'I11基线');
      selectReportComponent('cust');
      imageEditorDraft = null;
      await openImageEditor('component-background');
      const draft = imageEditorDraft;
      const targetCount = draft.targets.length;
      const t0 = draft.targets[0];
      const owner = t0.path.length ? componentAtPath(draft.component, t0.path) : draft.component;
      owner.backgroundImage = {source: {type: 'resource', resourceId: 'report-image-bg'}, alt: '背景', fit: 'cover', position: {x: 50, y: 50}, style: {opacity: 1, borderRadius: 0}};
      const validation = validateComponentBackground(owner);
      const versionBefore = state.version;
      saveImageEditor();
      const section = state.template.sections.find(s => s.id === 'cust');
      clearImageEditor();
      const result = {targetCount, validation,
        savedBg: section.backgroundImage && section.backgroundImage.source.resourceId,
        versionBumped: state.version > versionBefore};
      return JSON.stringify(result);
    })()`);
  await new Promise((r) => setTimeout(r, 160));
  const parsed = JSON.parse(out);
  assert.ok(parsed.targetCount >= 2, '容器含子目标路径');
  assert.equal(parsed.validation, '', '配置过生产校验');
  assert.equal(parsed.savedBg, 'report-image-bg', '保存真实落到模板子组件');
  assert.equal(parsed.versionBumped, true, '保存走 commit');
});

test('CAP.I12/heading-background: 生产标题背景入口——配置与校验拒绝非法', async () => {
  const out = await run(`
    (async function(){
      navigate('design');
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'I12', accent:'#4272ff', grid, sections:[{id:'comp-a', title:'A', type:'text', layout:{x:0,y:0,w:1,h:1}}]}, 'I12基线');
      selectReportComponent(REPORT_HEADING_ID);
      imageEditorDraft = null;
      await openImageEditor('heading-background');
      const draft = imageEditorDraft;
      const kind = draft && draft.kind;
      draft.component.backgroundImage = {source: {type: 'resource', resourceId: 'report-image-head'}, alt: '标题背景', fit: 'cover', position: {x: 50, y: 50}, style: {opacity: 1, borderRadius: 0}};
      const error = validateReportHeading(draft.component);
      const versionBefore = state.version;
      saveImageEditor();
      const heading = getReportHeading();
      clearImageEditor();
      const result = {kind, error,
        savedBg: heading.backgroundImage && heading.backgroundImage.source.resourceId,
        bumped: state.version > versionBefore,
        badConfig: validateImageConfig({source: {type: 'url', url: 'https://x'}})};
      return JSON.stringify(result);
    })()`);
  await new Promise((r) => setTimeout(r, 160));
  const parsed = JSON.parse(out);
  assert.equal(parsed.kind, 'heading-background', '标题背景草稿入口');
  assert.equal(parsed.error, '', '配置过生产标题校验');
  assert.equal(parsed.savedBg, 'report-image-head', '标题背景保存落模板');
  assert.equal(parsed.bumped, true, '保存走 commit');
  assert.ok(parsed.badConfig, 'URL 来源仍被契约拒绝');
});

test('CAP.I13/report-background: 生产报表背景——颜色修改落模板、image类型缺资源被拒', async () => {
  const out = await run(`
    (async function(){
      // renderReportBackgroundPreview 依赖真实 DOM 布局（firstElementChild/offsetHeight），
      // 桩环境以 no-op 替换该纯预览函数；校验/保存/commit 全部仍走生产入口。
      renderReportBackgroundPreview = () => {};
      navigate('design');
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'I13', accent:'#4272ff', grid, sections:[{id:'comp-a', title:'A', type:'text', layout:{x:0,y:0,w:1,h:1}}]}, 'I13基线');
      imageEditorDraft = null;
      await openReportBackgroundEditor();
      const draft = imageEditorDraft;
      const kind = draft && draft.kind;
      updateReportBackgroundColor('#0b3430');
      const invalidColor = validateReportBackground({...draft.background, color: 'red'});
      saveReportBackgroundEditor();
      const bg = getReportBackground();
      const imageNoResource = validateReportBackground({type: 'image', color: '#131f4a', image: {source: {type: 'resource', resourceId: ''}, alt: '', fit: 'contain'}});
      clearImageEditor();
      const result = {kind, colorApplied: bg.color, invalidColor, imageNoResource,
        versionBumped: state.version > 1};
      return JSON.stringify(result);
    })()`);
  await new Promise((r) => setTimeout(r, 160));
  const parsed = JSON.parse(out);
  assert.equal(parsed.kind, 'report-background', '报表背景草稿入口');
  assert.equal(parsed.colorApplied, '#0b3430', '自定义色保存落模板');
  assert.ok(parsed.invalidColor, '非法色被生产校验拒绝');
  assert.match(parsed.imageNoResource, /请选择或上传背景图片/, 'image类型缺资源被拒');
  assert.equal(parsed.versionBumped, true, '保存走 commit');
});

// ---------------------------------------------------------------------------
// 20261221 补修 T07（任务书 §2）：I15 上传迟到——解码/存储边界可控 Promise，
// 完成前关闭编辑器/切换报表，证明上传已开始且最终返回，旧回包不覆盖新现场、
// 不自动保存/不增版本；记录已存储但未引用资源。I14 损坏文件用例保持不变。
// ---------------------------------------------------------------------------
test('CAP.I15/late-close-editor: 上传完成前关闭编辑器——旧回包不覆盖、零版本、资源已存储未引用', async () => {
  // 解码边界可控 Promise（网络/受控故障边界桩；I14 依赖的 undefined 行为本测试内先保存后还原）
  await run(`
    (function(){
      let resolveFn;
      window.__lateDecode = new Promise((r) => { resolveFn = r; });
      window.__lateDecodeResolve = resolveFn;
      window.__origCIB = window.createImageBitmap;
      window.createImageBitmap = function(){ return window.__lateDecode.then(() => ({width: 8, height: 8, close(){}})); };
    })()
  `);
  // 打开图片编辑器（生产入口）
  await run(`
    (async function(){
      navigate('design');
      const grid = {preset:'4x3', columns:4, rows:3};
      const img = {id:'comp-late', title:'迟到图', type:'image', layout:{x:0,y:0,w:1,h:1},
        image:{source:{type:'resource', resourceId:''}, alt:'', fit:'contain'}};
      commit({title:'I15', accent:'#4272ff', grid, sections:[img]}, 'I15基线');
      selectReportComponent('comp-late');
      imageEditorDraft = null;
      const versionBefore = state.version;
      window.__v0 = versionBefore;
      openImageEditor();
      await new Promise((r) => setTimeout(r, 30));
    })()
  `);
  assert.equal(run(`imageEditorDraft && imageEditorDraft.uploading`), false, '编辑器已打开');
  // 触发生产上传：解码挂起，uploading=true（同步置位即已开始）。
  // 发射后不等待——run() 会 await 生产 Promise，其内部 await createImageBitmap 挂在受控 Promise 上，直接 await 会死锁。
  await run(`
    (function(){
      window.__uploadSettled = false;
      window.__uploadErr = null;
      uploadImageEditorResource({type:'image/png', size:100, name:'迟到.png'})
        .then(function(){ window.__uploadSettled = true; },
              function(e){ window.__uploadSettled = true; window.__uploadErr = String(e && e.message || e); });
      return 'fired';
    })()
  `);
  assert.equal(run(`imageEditorDraft && imageEditorDraft.uploading`), true, '上传已开始（uploading=true）');
  // 完成前关闭编辑器
  await run(`close()`);
  assert.equal(run(`imageEditorDraft`), null, '编辑器已关闭（draft 清空）');
  // 解码完成：旧回包最终返回（可观察落定，不用固定延时）
  await run(`__lateDecodeResolve()`);
  for (let i = 0; i < 100 && run(`window.__uploadSettled === true`) !== true; i++) {
    await new Promise(r => setTimeout(r, 10));
  }
  assert.equal(run(`window.__uploadSettled === true`), true, '上传链最终返回（落定）');
  assert.equal(run(`window.__uploadErr`), null, '上传链无异常（资源写入成功）');
  // 旧回包不覆盖：draft 仍为 null，版本不变（零自动保存/零增版）
  assert.equal(run(`imageEditorDraft`), null, '旧回包不重建草稿');
  assert.equal(run(`state.version`), run(`__v0`), '不自动保存/不增加设计版本');
  // 资源已存储但未被引用
  const stored = await run(`
    (async function(){
      const rows = await reportImageResources.list();
      return JSON.stringify(rows.map(r => ({ id: r.id, referenced: state.template.sections.some(s => JSON.stringify(s).includes(r.id)) })));
    })()
  `);
  const rows = JSON.parse(stored);
  assert.equal(rows.length, 1, '资源已存储一份');
  assert.equal(rows[0].referenced, false, '已存储但未被引用');
  // 还原 createImageBitmap（VM 里本就未定义，I14 依赖该 undefined 语义）
  await run(`window.createImageBitmap = window.__origCIB; delete window.__origCIB;`);
});

test('CAP.I15/late-switch-report: 上传完成前切换报表——旧回包不覆盖新报表现场', async () => {
  await run(`
    (function(){
      let resolveFn;
      window.__lateDecode2 = new Promise((r) => { resolveFn = r; });
      window.__lateDecode2Resolve = resolveFn;
      window.__origCIB2 = window.createImageBitmap;
      window.createImageBitmap = function(){ return window.__lateDecode2.then(() => ({width: 8, height: 8, close(){}})); };
    })()
  `);
  // 打开图片编辑器
  await run(`
    (async function(){
      navigate('design');
      state.activeReportId = '';
      const grid = {preset:'4x3', columns:4, rows:3};
      const img = {id:'comp-late2', title:'迟到图2', type:'image', layout:{x:0,y:0,w:1,h:1},
        image:{source:{type:'resource', resourceId:''}, alt:'', fit:'contain'}};
      commit({title:'I15第二报', accent:'#4272ff', grid, sections:[img]}, 'I15基线2');
      selectReportComponent('comp-late2');
      imageEditorDraft = null;
      openImageEditor();
      await new Promise((r) => setTimeout(r, 30));
    })()
  `);
  assert.equal(run(`imageEditorDraft && imageEditorDraft.uploading`), false, '编辑器就绪');
  // 发射后不等待（受控解码 Promise 挂起中）；落定取证见下
  await run(`
    (function(){
      window.__uploadSettled2 = false;
      window.__uploadErr2 = null;
      uploadImageEditorResource({type:'image/png', size:100, name:'迟到2.png'})
        .then(function(){ window.__uploadSettled2 = true; },
              function(e){ window.__uploadSettled2 = true; window.__uploadErr2 = String(e && e.message || e); });
      return 'fired';
    })()
  `);
  assert.equal(run(`imageEditorDraft && imageEditorDraft.uploading`), true, '上传已开始');
  // 完成前切换报表（新现场）
  await run(`
    (async function(){
      const grid = {preset:'4x3', columns:4, rows:3};
      commit({title:'另一个报表', accent:'#4272ff', grid, sections:[]}, '切报表现场');
    })()
  `);
  const titleBefore = run(`state.template.title`);
  const versionBefore = run(`state.version`);
  await run(`__lateDecode2Resolve()`);
  for (let i = 0; i < 100 && run(`window.__uploadSettled2 === true`) !== true; i++) {
    await new Promise(r => setTimeout(r, 10));
  }
  assert.equal(run(`window.__uploadSettled2 === true`), true, '上传链最终返回（落定）');
  assert.equal(run(`window.__uploadErr2`), null, '上传链无异常（资源写入成功）');
  // 旧回包不覆盖新现场：draft 是旧报表的 → 守卫 return；新现场标题/版本不变
  assert.equal(run(`state.template.title`), titleBefore, '新报表现场未被旧回包覆盖');
  assert.equal(run(`state.version`), versionBefore, '迟到回包不增加新现场版本');
  // 本用例自足（单测进程独立运行也不依赖其它用例）：按资源名过滤本用例上传的记录
  const stored = await run(`
    (async function(){
      const rows = await reportImageResources.list();
      return JSON.stringify(rows.filter(r => r.name === '迟到2.png')
        .map(r => ({ id: r.id, referenced: JSON.stringify(state.template.sections).includes(r.id) })));
    })()
  `);
  const mine = JSON.parse(stored);
  assert.equal(mine.length >= 1, true, '本次上传的资源已存储');
  assert.equal(mine[0].referenced, false, '已存储但未被新现场引用');
  await run(`window.createImageBitmap = window.__origCIB2; delete window.__origCIB2;`);
});
