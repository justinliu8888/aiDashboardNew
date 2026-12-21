'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const path = require('node:path');
const A = require('../lib/assertions.cjs');
const root = path.resolve(__dirname, '../..');
const baseline = { template: JSON.parse(execFileSync('python3', ['-c',
  'import json,sys;sys.path.insert(0,"验收测试");from lib.runner import fixture_template_variant;print(json.dumps(fixture_template_variant("FX-CUSTOM-M8")))'], { cwd: root, encoding: 'utf8' })) };
function goodCandidate() {
  const after = structuredClone(baseline);
  const [left, , note] = after.template.sections[0].custom.items;
  left.type = 'line'; left.showTitle = false;
  left.options.series[0].type = 'line';
  left.options.series[0].lineStyle = { width: 3, color: '#e02020' };
  left.options.yAxis.name = '温度℃';
  note.text.style.backgroundColor = '#eeeeee'; note.text.style.fontSize = 18;
  note.text.blocks.forEach(b => { delete b.style.fontSize; });
  note.text.blocks[0].content = '离线样例';
  return after;
}
test('R34 真实两块夹具的八项合法候选及全部不变项可同时通过', () => {
  assert.equal(baseline.template.sections[0].custom.items[2].text.blocks[1].style.fontSize, 14);
  const j = A.m8Judge(baseline, goodCandidate());
  for (const [key, value] of Object.entries(j)) assert.equal(value, true, key);
});
test('R34 获准字号变化不能放过第二块内容篡改或只改第一块字号', () => {
  const after = goodCandidate();
  after.template.sections[0].custom.items[2].text.blocks[1].content = '误改';
  assert.equal(A.m8Judge(baseline, after).noteBlk2Unchanged, false);
  const partial = goodCandidate();
  partial.template.sections[0].custom.items[2].text.blocks[1].style.fontSize = 14;
  assert.equal(A.m8Judge(baseline, partial).req5, false);
});
test('R34 左图分类/数据变化仍被拒绝', () => {
  const after = goodCandidate(); after.template.sections[0].custom.items[0].options.xAxis.data[0] = '误改';
  assert.equal(A.m8Judge(baseline, after).leftDataUnchanged, false);
});
test('R36 红色CSS编码等价、橙色反例与线/点优先级', () => {
  for (const color of ['red', '#f00', '#ff0000', '#e02020', 'rgb(224, 32, 32)']) assert.equal(A.isRedHue(color), true, color);
  for (const color of ['#ff8000', 'transparent', 'rgba(255,0,0,0)']) assert.equal(A.isRedHue(color), false, color);
  assert.equal(A.isRedHue('#ff5500'), null, '红橙边界需要复核，不直接判绿');
  assert.equal(A.isRedHue({ type: 'linear', colorStops: [] }), null, '复杂图元需真实渲染复核');
  const s = { lineStyle: { color: 'blue' }, itemStyle: { color: 'red' } };
  assert.equal(A.effectiveSeriesColor(s), 'blue');
});
