// assertions.test.cjs（20261215测试Prompt A/B）：以真实坏样本挑战共享断言模块。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const A = require('../lib/assertions.cjs');

test('strictValueEqual: null≠0', () => {
  assert.equal(A.strictValueEqual(null, 0), false);
  assert.equal(A.strictValueEqual(0, null), false);
  assert.equal(A.strictValueEqual(null, null), true);
});

test("strictValueEqual: '1'≠1（字符串与数值不混）", () => {
  assert.equal(A.strictValueEqual('1', 1), false);
  assert.equal(A.strictValueEqual(1, 1.0), true);
});

test('strictSeqEqual: 第65点差异必须被定位', () => {
  // 前64点（index0-63）相同，第65点（index64）为哨兵
  const a = Array(64).fill(10.0).concat([99.5]);
  const b = Array(64).fill(10.0).concat([11.0]);
  assert.equal(a.length, 65);
  assert.equal(A.tailDiffFailIndex(a, b), 64);
  assert.equal(A.tailDiffFailIndex(a, a), -1);
});

test('tailDiff: 末点差异被定位', () => {
  const a = [1, 2, 3], b = [1, 2, 4];
  assert.equal(A.tailDiffFailIndex(a, b), 2);
});

// R27/R36：曲线主体取stroke，不能用点的fill证明曲线颜色。
test('effectiveSeriesColor: lineStyle优先于itemStyle', () => {
  const s = { itemStyle: { color: '#111111' }, lineStyle: { color: '#222222' } };
  assert.equal(A.effectiveSeriesColor(s), '#222222');
  assert.equal(A.effectiveSeriesColor({ lineStyle: { color: '#222222' } }), '#222222');
  assert.equal(A.effectiveSeriesColor({}, '#global'), '#global');
});

test('isExplicitRed: 黄/白/紫不得匹配红', () => {
  assert.equal(A.isExplicitRed('#ffc46b'), false);
  assert.equal(A.isExplicitRed('#ffffff'), false);
  assert.equal(A.isExplicitRed('#7c3aed'), false);
  assert.equal(A.isExplicitRed(undefined), false);
});

test('isExplicitRed: 合法集合内才算红；明确#ff0000精确', () => {
  assert.equal(A.isExplicitRed('#ff0000'), true);
  assert.equal(A.isExplicitRed('#FF0000'), true);
  assert.equal(A.isExplicitRed('#ff5c5c', new Set(['#ff0000'])), false);   // 集合外不算
  assert.equal(A.isExplicitRed('#ff5c5c'), true);
});

test('m8Judge: 非法键 text.background 不得满足req4（T04）', () => {
  const base = { template: { sections: [{ layout: {}, custom: { items: [
    { id: 'cust-left', type: 'bar', options: { yAxis: { name: '' }, series: [{ lineStyle: { width: 2 } }] }, showTitle: true },
    { id: 'cust-right', type: 'line', options: {} },
    { id: 'cust-note', type: 'text', text: { style: {}, blocks: [{ content: '原' }] } },
  ] } }] } };
  const bad = JSON.parse(JSON.stringify(base));
  bad.template.sections[0].custom.items[2].text.background = '#eeeeee';  // 非法键
  const j = A.m8Judge(base, bad);
  assert.equal(j.req4, false, 'text.background不得算背景满足');
});

test('m8Judge: 合法键 backgroundColor 满足req4', () => {
  const base = { template: { sections: [{ layout: {}, custom: { items: [
    { id: 'cust-left', type: 'bar', options: { yAxis: { name: '' }, series: [{ lineStyle: { width: 2 } }] }, showTitle: true },
    { id: 'cust-right', type: 'line', options: {} },
    { id: 'cust-note', type: 'text', text: { style: {}, blocks: [{ content: '原' }] } },
  ] } }] } };
  const good = JSON.parse(JSON.stringify(base));
  good.template.sections[0].custom.items[2].text.style.backgroundColor = '#EEEEEE';
  const j = A.m8Judge(base, good);
  assert.equal(j.req4, true);
});

test('m8Judge: 全八项+不变项完整通过样例', () => {
  const base = { template: { sections: [{ layout: { x: 0, y: 0, w: 4, h: 2 }, custom: { items: [
    { id: 'cust-left', type: 'bar', showTitle: true,
      options: { yAxis: { name: '负荷' }, series: [{ lineStyle: { width: 2 }, itemStyle: { color: '#7c3aed' } }] } },
    { id: 'cust-right', type: 'line', options: { series: [{ data: [1] }] } },
    { id: 'cust-note', type: 'text', text: { style: {}, blocks: [{ content: '原', style: {} }] } },
  ] } }] } };
  const good = JSON.parse(JSON.stringify(base));
  const items = good.template.sections[0].custom.items;
  items[0].type = 'line';
  items[0].showTitle = false;
  items[0].options.yAxis.name = '温度℃';
  items[0].options.series[0].itemStyle.color = '#ff0000';
  items[0].options.series[0].lineStyle.width = 3;
  items[2].text.style.backgroundColor = '#eeeeee';
  items[2].text.blocks[0].content = '离线样例';
  items[2].text.blocks[0].style.fontSize = 18;
  const j = A.m8Judge(base, good);
  for (const k of ['req1', 'req2', 'req3', 'req4', 'req5', 'req6', 'req7', 'req8', 'untouched', 'outer']) {
    assert.equal(j[k], true, `${k} 应满足：${JSON.stringify(j)}`);
  }
});

test('m8Judge: 漏第8要求必须FAIL', () => {
  const base = { template: { sections: [{ layout: {}, custom: { items: [
    { id: 'cust-left', type: 'bar', showTitle: true,
      options: { yAxis: { name: '负荷' }, series: [{ lineStyle: { width: 2 }, itemStyle: { color: '#7c3aed' } }] } },
    { id: 'cust-right', type: 'line', options: {} },
    { id: 'cust-note', type: 'text', text: { style: {}, blocks: [{ content: '原', style: {} }] } },
  ] } }] } };
  const partial = JSON.parse(JSON.stringify(base));
  const items = partial.template.sections[0].custom.items;
  items[0].type = 'line';
  items[0].options.series[0].lineStyle.width = 2;   // 线宽未改（漏req8）
  const j = A.m8Judge(base, partial);
  assert.equal(j.req8, false, '漏第8要求必须被发现');
});

// ---- R26 反例（真实调用点：strictValueEqual 本体） ----
test('R26: 二维数组（scatter/heatmap点）深度比较', () => {
  assert.equal(A.strictValueEqual([[1, 2], [3, 4]], [[1, 2], [3, 4]]), true);
  assert.equal(A.strictValueEqual([[1, 2]], [[1, 3]]), false);
  assert.equal(A.strictValueEqual([[1, 2], [3, 4]], [[1, 2], [3, 4], [5, 6]]), false);
});

test('R26: 普通对象深度比较（radar/普通配置）', () => {
  assert.equal(A.strictValueEqual({ a: 1, b: { c: 2 } }, { a: 1, b: { c: 2 } }), true);
  assert.equal(A.strictValueEqual({ a: 1 }, { a: 2 }), false);
  assert.equal(A.strictValueEqual({ a: 1 }, { a: 1, b: 2 }), false);
});

test('R26: null/undefined/0 三者互不相等', () => {
  assert.equal(A.strictValueEqual(null, undefined), false);
  assert.equal(A.strictValueEqual(null, 0), false);
  assert.equal(A.strictValueEqual(undefined, 0), false);
  assert.equal(A.strictValueEqual(null, null), true);
  assert.equal(A.strictValueEqual(undefined, undefined), true);
});

test('R26: {value}包装对称解包（series data兼容形态）', () => {
  assert.equal(A.strictValueEqual({ value: 1 }, { value: 1 }), true);
  assert.equal(A.strictValueEqual({ value: 1 }, 1), true);
  assert.equal(A.strictValueEqual(1, { value: 1.0 }), true);
  assert.equal(A.strictValueEqual({ value: 1 }, { value: 2 }), false);
});

test('R26: 无限递归回归——此前数组/对象自引用分支会RangeError', () => {
  // 二维与对象此前走 xv=x 自递归；此用例在旧实现下必然栈溢出
  const pts = [[0, 0, 5], [1, 0, 2]];
  assert.doesNotThrow(() => A.strictValueEqual(pts, pts.map(p => [...p])));
});

test('R27: 线主体色与符号色分读——点红不证明线红', () => {
  const s = { lineStyle: { color: '#4272ff' }, itemStyle: { color: '#ff0000' } };
  assert.equal(A.isRedHue(A.effectiveLineStrokeColor(s)), false, '线为蓝不得判红');
  assert.equal(A.isRedHue(A.effectiveSymbolFillColor(s)), true, '点为红');
  const s2 = { lineStyle: { color: '#ff0000' }, itemStyle: { color: '#4272ff' } };
  assert.equal(A.isRedHue(A.effectiveLineStrokeColor(s2)), true, '线为红');
  assert.equal(A.isRedHue(A.effectiveSymbolFillColor(s2)), false);
});

test('R25: 红色语义（无限定色号）——#e02020属红，紫/白/灰不属', () => {
  assert.equal(A.isRedHue('#e02020'), true);
  assert.equal(A.isRedHue('#ff0000'), true);
  assert.equal(A.isRedHue('#ff5c5c'), true);
  assert.equal(A.isRedHue('#7c3aed'), false);
  assert.equal(A.isRedHue('#ffffff'), false);
  assert.equal(A.isRedHue('#111111'), false);
  assert.equal(A.isRedHue(''), false);
});

test('R25: m8Judge req2 按线主体红语义（#e02020满足）', () => {
  const base = { template: { sections: [{ layout: {}, custom: { items: [
    { id: 'cust-left', type: 'bar', showTitle: true,
      options: { yAxis: { name: '' }, series: [{ lineStyle: { width: 2 }, itemStyle: { color: '#7c3aed' } }] } },
    { id: 'cust-right', type: 'line', options: {} },
    { id: 'cust-note', type: 'text', text: { style: {}, blocks: [{ content: '原', style: {} }] } },
  ] } }] } };
  const after = JSON.parse(JSON.stringify(base));
  const items = after.template.sections[0].custom.items;
  items[0].type = 'line';
  items[0].options.series[0].itemStyle.color = '#e02020';   // 模型本轮实际选择
  items[0].options.series[0].lineStyle = { width: 3 };       // 无显式线色
  const j = A.m8Judge(base, after);
  assert.equal(j.req2, true, '线主体无显式色时回落全局/默认，此处lineStyle无色——需按实际契约');
});
