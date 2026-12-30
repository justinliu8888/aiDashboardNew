'use strict';

// Rendered geometry for the historical display fixtures, not the component 222 oracle.
function readRings(selector) {
  const host = document.querySelector(selector);
  const chart = host && window.echarts?.getInstanceByDom(host);
  if (!chart) return null;
  const display = new Set(chart.getZr().storage.getDisplayList(true));
  const box = host.getBoundingClientRect();
  return { left: box.left, top: box.top, series: chart.getModel().getSeries().map(s => {
    const data = s.getData();
    return { id: s.id, type: s.subType, items: Array.from({ length: data.count() }, (_, i) => {
      const sector = data.getItemGraphicEl(i);
      const shape = sector?.shape;
      const visible = display.has(sector) && !sector.ignore && !sector.invisible &&
        sector.style?.opacity !== 0 && shape.r > shape.r0 &&
        Math.abs(shape.endAngle - shape.startAngle) > 1e-9;
      return { name: data.getName(i), value: data.get('value', i), shape, visible };
    }) };
  }) };
}

function matchesRows(ring, rows) {
  return ring?.items.length === rows.length && ring.items.every((d, i) =>
    d.name === rows[i].label && d.value === rows[i].amount);
}

function matchesGeometry(rings, rows) {
  const series = rings?.series;
  if (!series || series.length !== 2 || series[0].id === series[1].id || rows.length === 0) return false;
  const [outer, inner] = series.map(s => s.items[0]?.shape);
  if (!outer || !inner || !(outer.r0 > inner.r)) return false;
  const near = (a, b, eps = 0.01) => Math.abs(a - b) <= eps;
  const total = rows.reduce((sum, row) => sum + row.amount, 0);
  return series.every((s, ix) => {
    const ring = [outer, inner][ix];
    let start = -Math.PI / 2;
    return s.type === 'pie' && s.items.length === rows.length && s.items.every(({ shape, visible }, i) => {
      const end = start + rows[i].amount / total * 2 * Math.PI;
      const ok = visible && shape && near(shape.cx, outer.cx) && near(shape.cy, outer.cy) &&
        near(shape.r, ring.r) && near(shape.r0, ring.r0) && shape.clockwise === true &&
        near(Math.sin(shape.startAngle - start), 0, 1e-5) &&
        near(Math.cos(shape.startAngle - start), 1, 1e-5) &&
        near(shape.endAngle - shape.startAngle, end - start, 1e-5);
      start = end;
      return ok;
    });
  });
}

module.exports = { readRings, matchesRows, matchesGeometry };
