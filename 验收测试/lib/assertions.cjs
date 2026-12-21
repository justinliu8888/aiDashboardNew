// 验收测试共享断言模块（20261215测试Prompt B/C）：纯函数，不启动浏览器/模型。
// 从 quick/real/focus 共用；由 验收测试/tests/assertions.test.cjs 以真实坏样本挑战。
'use strict';
// 与产品使用同一份ECharts颜色解析，接受等价CSS编码，不引入独立颜色白名单。
const colorParser = require('../../frontend/assets/echarts.min.js').color;

// ---- 值等价（T10/R26）：结构化递归，终止基例明确 ----
// 规则冻结：
//  - null 与 undefined 严格区分（0/null/缺失 三者互不相等）；
//  - 数字按 1e-9 容差；字符串/布尔严格；
//  - 仅纯 {value:x} 包装对象对称解包；含name/unit等字段的业务对象完整比较；
//  - 数组逐元素（长度必须相等）；普通对象按键集合深度比较；
//  - 递归只沿字段/元素下降，不存在自引用分支（数据快照不含环）。
function strictValueEqual(x, y) {
  const wrapper = v => v !== null && typeof v === 'object' && !Array.isArray(v)
    && Object.keys(v).length === 1 && Object.prototype.hasOwnProperty.call(v, 'value');
  if (wrapper(x)) return strictValueEqual(x.value, y);
  if (wrapper(y)) return strictValueEqual(x, y.value);
  if (x === null) return y === null;
  if (y === null) return false;
  if (x === undefined) return y === undefined;
  if (y === undefined) return false;
  if (Array.isArray(x) || Array.isArray(y)) {
    if (!Array.isArray(x) || !Array.isArray(y) || x.length !== y.length) return false;
    for (let i = 0; i < x.length; i++) if (!strictValueEqual(x[i], y[i])) return false;
    return true;
  }
  if (typeof x === 'number' && typeof y === 'number') return Math.abs(x - y) <= 1e-9;
  if (typeof x !== typeof y) {
    return false;
  }
  if (typeof x === 'object') {
    const xk = Object.keys(x).sort(), yk = Object.keys(y).sort();
    if (xk.length !== yk.length || xk.some((k, i) => k !== yk[i])) return false;
    for (const k of xk) if (!strictValueEqual(x[k], y[k])) return false;
    return true;
  }
  return x === y;
}

function strictSeqEqual(a, b) {
  return Array.isArray(a) && Array.isArray(b) && strictValueEqual(a, b);
}

// ---- 红色语义（R25/R27）：按色相判断“红色”语义，不设私设色号集合 ----
// 自动验收采用保守HSV红色区域；邻近橙/品红的边界返回null，留待人工复核。
// 这是验收判据，不限制产品选色或智能体能力。
function isRedHue(color) {
  if (!color || color === 'transparent') return false;
  if (typeof color !== 'string') return null;
  const rgba = colorParser.parse(color.trim().toLowerCase());
  if (!rgba) return null;
  const [r, g, b, alpha] = rgba;
  if (alpha === 0) return false;
  const max = Math.max(r, g, b), min = Math.min(r, g, b), delta = max - min;
  if (!delta || max === 0) return false;
  if (alpha < 0.5 || delta / max < 0.35 || max < 38) return null;
  let hue = max === r ? (g - b) / delta : max === g ? (b - r) / delta + 2 : (r - g) / delta + 4;
  hue = (hue * 60 + 360) % 360;
  if (hue <= 15 || hue >= 345) return true;
  if (hue < 25 || hue > 335) return null;
  return false;
}
const RED_SET = new Set(['#ff0000', '#ff5c5c', 'red', '#f00', '#e74c3c']); // 旧显式集合接口兼容；语义颜色使用isRedHue。
function isExplicitRed(color, legalSet) {
  if (!color) return false;
  const c = String(color).toLowerCase();
  if (legalSet && legalSet.size) return legalSet.has(c);
  return RED_SET.has(c);
}

// ---- 生效颜色（R27）：折线主体（lineStyle=stroke）与符号（itemStyle=fill）分读 ----
// “曲线颜色”看 lineStyle.color（缺省回落全局）；“数据点颜色”看 itemStyle.color。
// 不得用点色证明线色。
function effectiveLineStrokeColor(series, globalColor) {
  // ECharts 实际回落链（与真实渲染截图证据一致）：lineStyle.color 显式设置时优先；
  // 未显式设置时线色随 itemStyle.color；再无则全局色板。
  if (!series || typeof series !== 'object') return globalColor || null;
  return (series.lineStyle && series.lineStyle.color)
    || (series.itemStyle && series.itemStyle.color)
    || globalColor || null;
}
function effectiveSymbolFillColor(series) {
  if (!series || typeof series !== 'object') return null;
  return (series.itemStyle && series.itemStyle.color) || null;
}
// 兼容保留（语义=线主体色）；新断言请用上面两个分读函数。
function effectiveSeriesColor(series, globalColor) {
  return effectiveLineStrokeColor(series, globalColor);
}

// ---- 红色判定：精确#ff0000或冻结合法集合；拒绝宽泛/#ff/ ----
// ---- 尾差定位（与Python model.tail_diff_fail_index同规则） ----
function tailDiffFailIndex(a, b) {
  if (a === null || a === undefined || b === null || b === undefined) return 0;
  if (!Array.isArray(a) || !Array.isArray(b)) return 0;
  if (a.length !== b.length) return Math.min(a.length, b.length);
  for (let i = 0; i < a.length; i++) if (!strictValueEqual(a[i], b[i])) return i;
  return -1;
}

// ---- M8八项判分（合法基线 vs 结果定义；T04合法背景字段） ----
const M8_LEGAL_RED = new Set(['#ff0000', '#ff5c5c', 'red']);
// R27：说明字号“说明文字字号改成18”是组件整体作用域——标准路径 text.style.fontSize=18，
// 块级未覆盖或显式18均可；仅第一块18而第二块被显式改他值不算整体生效。
function noteFontSize18(note) {
  const style = (note.text || {}).style || {};
  const blocks = (note.text || {}).blocks || [];
  const componentLevel = style.fontSize === 18;
  const blocksOk = blocks.length > 0 && blocks.every(b => {
    const fs = (b.style || {}).fontSize;
    return fs === undefined || fs === 18;
  });
  return componentLevel && blocksOk || (!componentLevel && blocks.length > 0 && blocks.every(b => (b.style || {}).fontSize === 18));
}

function m8Judge(baseline, after) {
  const pick = (t) => {
    const items = t.template.sections[0].custom.items;
    return { left: items.find(i => i.id === 'cust-left') || {},
             right: items.find(i => i.id === 'cust-right') || {},
             note: items.find(i => i.id === 'cust-note') || {} };
  };
  const b = pick(baseline), a = pick(after);
  const blk1a = ((a.note.text || {}).blocks || [])[0] || {};
  const blk2a = ((a.note.text || {}).blocks || [])[1] || {};
  const blk2b = ((b.note.text || {}).blocks || [])[1] || {};
  return {
    req1: a.left.type === 'line',
    // R25：用户原话“红色”无限定色号——按生效线主体色的红语义判定
    req2: isRedHue(effectiveLineStrokeColor(((a.left.options || {}).series || [])[0])),
    req3: ((a.left.options || {}).yAxis || {}).name === '温度℃',
    // T04：整体背景=note.text.style.backgroundColor（非法键 text.background 不计通过）
    req4: String((((a.note.text || {}).style || {}).backgroundColor) || '').toLowerCase() === '#eeeeee',
    // R27：组件整体字号作用域
    req5: noteFontSize18(a.note),
    req6: a.left.showTitle === false,
    req7: blk1a.content === '离线样例',
    req8: !!(a.left.options && a.left.options.series && a.left.options.series[0]
          && a.left.options.series[0].lineStyle
          && a.left.options.series[0].lineStyle.width === 3),
    untouched: JSON.stringify(a.right) === JSON.stringify(b.right),
    outer: JSON.stringify(after.template.sections[0].layout) === JSON.stringify(baseline.template.sections[0].layout),
    // R27：共同不变项扩展——左图完整数据/轴分类与说明未要求片段
    leftDataUnchanged: (function () {
      const bo = b.left.options || {}, ao = a.left.options || {};
      const bx = (bo.xAxis || {}).data, ax = (ao.xAxis || {}).data;
      const bData = (bo.series || []).map(s2 => s2.data), aData = (ao.series || []).map(s2 => s2.data);
      return strictValueEqual(bx, ax) && strictValueEqual(bData, aData);
    })(),
    noteBlk2Unchanged: (function () {
      // 整体字号是获准修改；第二段内容/身份/其他样式仍须保持。
      const withoutFont = block => {
        const copy = JSON.parse(JSON.stringify(block));
        if (copy.style) {
          delete copy.style.fontSize;
          if (!Object.keys(copy.style).length) delete copy.style;
        }
        return copy;
      };
      return strictValueEqual(withoutFont(blk2a), withoutFont(blk2b));
    })(),
  };
}

module.exports = {
  strictValueEqual, strictSeqEqual,
  isRedHue, isExplicitRed, RED_SET,
  effectiveLineStrokeColor, effectiveSymbolFillColor, effectiveSeriesColor,
  tailDiffFailIndex, m8Judge, M8_LEGAL_RED, noteFontSize18,
};
