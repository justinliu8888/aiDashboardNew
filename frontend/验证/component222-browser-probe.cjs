'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

// CSS pixels, 100% zoom, DPR 1 (ECharts backing canvas DPR is measured separately).
// Rounded spec dimensions allow 2 px (borders, line boxes); grouped boxes allow 5 px.
const measurement = { viewport: { width: 960, height: 760 }, deviceScaleFactor: 1,
  zoom: 1, pixelTolerance: 2, groupTolerance: 5, ratioTolerance: 0.02, angleTolerance: 0.001 };

function sample({ targetId, chartPath, tablePath, totalPath, totalBlock }) {
  const host = document.querySelector(`.paper-component[data-component-id="${CSS.escape(targetId)}"]`);
  const item = (ids) => ids.reduce((parent, id) => {
    const matches = [...(parent?.querySelectorAll('.custom-item') ?? [])].filter(el =>
      el.dataset.itemId === id && el.parentElement.closest('.custom-item, .paper-component') === parent);
    return matches.length === 1 ? matches[0] : null;
  }, host);
  const chartItem = item(chartPath);
  const node = chartItem?.querySelector('.chart-example');
  const chart = node && echarts.getInstanceByDom(node);
  const tableItem = item(tablePath);
  const table = tableItem?.querySelector('.data-table');
  const heading = item(totalPath)?.querySelector(`[data-text-block="${CSS.escape(totalBlock)}"]`);
  const box = el => el?.getBoundingClientRect().toJSON() ?? null;
  const rect = box(node);
  const contained = (a, b, eps = 0.5) => a && b && a.left >= b.left - eps && a.top >= b.top - eps &&
    a.right <= b.right + eps && a.bottom <= b.bottom + eps;
  const visible = el => el?.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) ?? false;
  function domVisible(el) {
    const r = box(el);
    if (!visible(el) || !r?.width || !r.height || !contained(r, {left: 0, top: 0, right: innerWidth, bottom: innerHeight})) return false;
    for (let p = el.parentElement; p; p = p.parentElement) {
      const style = getComputedStyle(p), pr = box(p);
      if (style.overflowX !== 'visible' && (r.left < pr.left - .5 || r.right > pr.right + .5)) return false;
      if (style.overflowY !== 'visible' && (r.top < pr.top - .5 || r.bottom > pr.bottom + .5)) return false;
    }
    return el.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
  }
  const display = chart?.getZr().storage.getDisplayList(true) ?? [];
  function graphic(el) {
    if (!el) return null;
    const r = el.getBoundingRect().clone();
    const transform = el.getComputedTransform();
    if (transform) r.applyTransform(transform);
    const bounds = { left: r.x, top: r.y, right: r.x + r.width, bottom: r.y + r.height };
    const leaves = display.filter(leaf => leaf === el || leaf.parent === el);
    const clips = [...new Set(leaves.flatMap(leaf => leaf.__clipPaths ?? []).concat(el.getClipPath?.() ?? []))];
    const inClips = clips.every(clip => [bounds.left, bounds.right].every(x =>
      [bounds.top, bounds.bottom].every(y => clip.contain(x, y))));
    return { ...bounds, text: el.style?.text, drawnText: leaves.map(leaf => leaf.style?.text ?? '').join(''),
      fill: el.style?.fill ?? leaves[0]?.style?.fill, stroke: el.style?.stroke,
      width: el.style?.lineWidth, fontSize: el.style?.fontSize, fontWeight: el.style?.fontWeight,
      points: el.shape?.points, visible: leaves.some(leaf => !leaf.ignore && !leaf.invisible && leaf.style?.opacity !== 0),
      unclipped: !!rect && contained(bounds, {left: 0, top: 0, right: rect.width, bottom: rect.height}) && inClips,
      clipCount: clips.length };
  }
  const series = [];
  chart?.getModel().eachSeries(s => {
    const data = s.getData();
    const items = Array.from({length: data.count()}, (_, i) => {
      const sector = data.getItemGraphicEl(i);
      return { name: data.getName(i), value: data.get('value', i), layout: data.getItemLayout(i),
        shape: sector?.shape, fill: sector?.style?.fill, stroke: sector?.style?.stroke,
        strokeWidth: sector?.style?.lineWidth, visible: display.includes(sector) &&
          !sector.ignore && !sector.invisible && sector.style?.opacity !== 0,
        label: graphic(sector?.getTextContent()), line: graphic(sector?.getTextGuideLine()) };
    });
    series.push({ id: s.id, index: s.seriesIndex, type: s.subType, percentPrecision: s.get('percentPrecision'), items });
  });
  const titleModel = chart?.getModel().getComponent('title');
  const titleGroup = titleModel && chart.getViewOfComponentModel(titleModel)?.group;
  const axis = name => chart?.getOption()[name]?.some(x => x.show !== false) ?? false;
  const color = el => el && getComputedStyle(el).color;
  const rows = [...(table?.tBodies[0]?.rows ?? [])].map(tr => [...tr.cells].map(td => {
    const css = getComputedStyle(td);
    const swatches = [...td.querySelectorAll('[data-swatch]')].map(sw => ({ rect: box(sw),
      visible: domVisible(sw), color: getComputedStyle(sw).backgroundColor }));
    return { rect: box(td), text: td.innerText.trim(), visible: domVisible(td), swatches,
      color: css.color, font: parseFloat(css.fontSize), align: css.textAlign, vertical: css.verticalAlign,
      paddingLeft: parseFloat(css.paddingLeft), background: css.backgroundColor,
      borders: ['Top', 'Right', 'Bottom', 'Left'].map(side => ({
        width: css[`border${side}Width`], style: css[`border${side}Style`], color: css[`border${side}Color`] })) };
  }));
  return { host: box(host), chart: rect, legend: axis('legend'), toolbox: axis('toolbox'),
    axes: axis('xAxis') || axis('yAxis') || axis('radiusAxis') || axis('angleAxis'),
    grid: box(chartItem?.parentElement), left: box(chartItem), right: box(tableItem?.parentElement.closest('.custom-item') ?? tableItem),
    series, centerText: titleGroup?.children().filter(el => el.type === 'text').map(graphic) ?? [],
    table: box(table), rows, hasHeader: !!table?.tHead, tableBackground: table && getComputedStyle(table).backgroundColor,
    heading: { text: heading?.innerText.trim(), rect: box(heading), visible: domVisible(heading),
      color: color(heading), font: heading && parseFloat(getComputedStyle(heading).fontSize),
      align: heading && getComputedStyle(heading).textAlign },
    canvasDpr: chart?.getDevicePixelRatio(), dpr: devicePixelRatio, zoom: visualViewport.scale };
}

const near = (a, b, tol = measurement.pixelTolerance) => Number.isFinite(a) && Math.abs(a - b) <= tol;
const overlaps = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
const rgb = hex => hex.slice(1).match(/../g).map(c => parseInt(c, 16));
const sameColor = (actual, hex, allowAlpha = false) => {
  if (typeof actual !== 'string') return false;
  if (actual.startsWith('#')) return actual.toUpperCase() === hex;
  const numbers = actual.match(/[\d.]+/g)?.map(Number) ?? [];
  return numbers.length >= 3 && rgb(hex).every((n, i) => n === numbers[i]) &&
    (numbers.length === 3 || (allowAlpha ? numbers[3] > 0 : numbers[3] === 1));
};
const middle = b => (b.top + b.bottom) / 2;
const midX = b => (b.left + b.right) / 2;

function ringRoles(series, selectors) {
  const selected = selectors.map(selector => series.find(s =>
    typeof selector === 'number' ? s.index === selector : s.id === selector));
  if (series.length !== 2 || selected.length !== 2 || new Set(selected).size !== 2 ||
      !selected.every(s => s?.type === 'pie')) return {};
  const [a, b] = selected.map(s => s.items.find(item => item.visible && item.shape)?.shape?.r);
  let outer, inner;
  if (Number.isFinite(a) && Number.isFinite(b) && a !== b) {
    [outer, inner] = a > b ? selected : [...selected].reverse();
  } else if (Number.isFinite(a) !== Number.isFinite(b)) {
    // Name the empty ring only when the surviving geometry unambiguously identifies its peer.
    const [measured, empty] = Number.isFinite(a) ? selected : [...selected].reverse();
    const r = a ?? b;
    if (near(r, 80)) [outer, inner] = [measured, empty];
    if (near(r, 66)) [outer, inner] = [empty, measured];
  }
  return { selected, outer, inner };
}

function tooltipMatches(text, row, rows, total, precision) {
  const normalized = text.normalize('NFKC').trim();
  const name = row.label.normalize('NFKC');
  if (!normalized.startsWith(name)) return false;
  const rest = normalized.slice(name.length).replace(/[\s:;,·、【】()[\]{}]+/gu, ' ');
  const m = rest.trim().match(/^(\d+)\s*个?\s+(\d+(?:\.\d+)?)\s*%$/u);
  if (!m || +m[1] !== row.value) return false;
  const digits = m[2].split('.')[1]?.length ?? 0;
  const expected = 100 * row.value / total;
  if (Number(expected.toFixed(digits)) === +m[2]) return true;
  if (!Number.isInteger(precision) || precision < digits || precision > 10) return false;
  // ECharts allocates leftover units by largest remainder so displayed shares sum to 100%.
  const units = 100 * 10 ** precision;
  const shares = rows.map(r => {
    const numerator = r.value * units;
    return { row: r, floor: Math.floor(numerator / total), remainder: numerator % total };
  });
  const left = units - shares.reduce((sum, s) => sum + s.floor, 0);
  shares.sort((a, b) => b.remainder - a.remainder);
  const i = shares.findIndex(s => s.row === row);
  return (shares[i].floor + Number(i < left)) / 10 ** precision === +m[2];
}

function checks(f, { rows, seriesIds }, hover) {
  const results = {};
  const check = (id, condition) => { results[id] = Boolean(condition); };
  const visible = rows.filter(r => r.value > 0);
  const total = rows.reduce((sum, r) => sum + r.value, 0);
  const { selected, outer, inner } = ringRoles(f.series, seriesIds);
  check('CHART_IDENTITY', selected);
  for (const [ring, series, radii] of [['OUTER', outer, [70, 80]], ['INNER', inner, [46, 66]]]) {
    const items = series?.items ?? [];
    check(`${ring}_ROWS`, items.length === visible.length && items.every((d, i) =>
      d.name === visible[i].label && d.value === visible[i].value));
    check(`${ring}_COLOR`, items.length === visible.length && items.every((d, i) => sameColor(d.fill, visible[i].color)));
    let angle = 3 * Math.PI / 2;
    check(`${ring}_GEOMETRY`, items.length === visible.length && items.every((d, i) => {
      const s = d.shape;
      const end = angle + visible[i].value / total * 2 * Math.PI;
      const good = s && d.visible && near(s.startAngle, angle, measurement.angleTolerance) &&
        near(s.endAngle, end, measurement.angleTolerance) && s.clockwise && near(s.r0, radii[0]) &&
        near(s.r, radii[1]) && ![s.cornerRadius].flat().some(Boolean) && (!d.stroke || !d.strokeWidth) &&
        f.host && near((s.cx + f.chart.left - f.host.left) / f.host.width, .30, .02) &&
        near((s.cy + f.chart.top - f.host.top) / f.host.height, .50, .02);
      angle = end;
      return good;
    }));
  }
  const a = outer?.items[0]?.shape, b = inner?.items[0]?.shape;
  check('RING_GAP', a && b && near(a.r0 - b.r, 4) && near(a.cx, b.cx, .01) && near(a.cy, b.cy, .01));
  const labels = (outer?.items ?? []).filter(d => d.label?.visible);
  check('LABEL_CONTENT', labels.length === visible.length && !inner?.items.some(d => d.label?.visible) &&
    labels.every((d, i) => d.label.text === `${visible[i].label}：${visible[i].value} 个`));
  check('LABEL_VISIBILITY', labels.length === visible.length && labels.every(({label}, i) => label.unclipped && label.drawnText === label.text &&
    labels.every(({label: other}, j) => i === j || !overlaps(label, other)) && (!a ||
      Math.hypot(Math.max(label.left - a.cx, 0, a.cx - label.right),
        Math.max(label.top - a.cy, 0, a.cy - label.bottom)) >= a.r - .5)));
  check('LABEL_STYLE', labels.length === visible.length && labels.every(({label, line}, i) =>
    sameColor(label.fill, visible[i].color) && near(label.fontSize, 9.5, .5) && line?.visible && line.unclipped &&
    sameColor(line.stroke, visible[i].color, true) && line.width === 1 && line.points?.length === 3 &&
    near(line.points[1][1], line.points[2][1], .5)));
  const [number, unit] = f.centerText;
  check('CENTER_TOTAL', f.centerText.length === 2 && number?.text === String(total) &&
    unit?.text === '设备' && [number, unit].every(t => t.visible && t.unclipped && sameColor(t.fill, '#FFFFFF')) &&
    number.fontWeight === 'bold' && near(number.fontSize, 19, 1) && near(unit.fontSize, 10, 0) &&
    a && near(midX(number), a.cx) && near(midX(unit), a.cx) && unit.top >= number.bottom - 1 &&
    near((number.top + unit.bottom) / 2, a.cy, 4));
  check('RIGHT_TOTAL', f.heading.visible && f.heading.text === `设备总数：${total}` &&
    sameColor(f.heading.color, '#FFFFFF') && near(f.heading.font, 11.5, .5) && f.heading.align === 'left');
  check('TABLE_ROWS', !f.hasHeader && f.rows.length === rows.length && f.rows.every((cells, i) =>
    cells.length === 2 && cells[1].visible && cells[1].text === `${rows[i].label}：${rows[i].value}`));
  check('TABLE_SWATCH', f.rows.length === rows.length && f.rows.every(([cell], i) => {
    const sw = cell?.swatches[0];
    return cell?.text === '' && cell.swatches.length === 1 && sw.visible && sameColor(sw.color, rows[i].color) &&
      near(sw.rect.width, 6, 1) && near(sw.rect.height, 6, 1) && near(midX(sw.rect), midX(cell.rect)) &&
      near(middle(sw.rect), middle(cell.rect));
  }));
  check('TABLE_STYLE', f.tableBackground === 'rgba(0, 0, 0, 0)' && f.rows.length === rows.length &&
    f.rows.every(cells => cells.length === 2 && cells.every(c => c.visible && near(c.rect.height, 26) &&
      c.background === 'rgba(0, 0, 0, 0)' && c.borders.every(bd => bd.width === '1px' && bd.style === 'solid' &&
        /^rgba\(/.test(bd.color) && sameColor(bd.color, '#7894AA', true) && Number(bd.color.split(',').at(-1).replace(')', '')) < 1)) &&
      near(cells[0].rect.width, 24) && near(cells[1].rect.width, 74) && cells[1].align === 'left' &&
      cells[1].vertical === 'middle' && cells[1].paddingLeft > 0 && near(cells[1].font, 11, 1) &&
      sameColor(cells[1].color, '#FFFFFF')));
  check('LAYOUT', f.left && f.grid && f.right && f.table && f.heading.rect && a &&
    near(f.left.width / f.grid.width, .65, .02) && near(f.right.width / f.grid.width, .35, .02) &&
    near(f.table.width, 98) && near(f.table.height, 130, 5) &&
    near(f.table.bottom - f.heading.rect.top, 150, 5) && near(f.table.top - f.heading.rect.bottom, 6) &&
    near((f.table.bottom + f.heading.rect.top) / 2, a.cy + f.chart.top, 5));
  check('CHROME_SETTINGS', f.dpr === 1 && f.zoom === 1 && f.canvasDpr > 0);
  check('NO_DECORATIONS', !f.legend && !f.toolbox && !f.axes);
  check('TOOLTIP_DEFAULT', hover.before === '');
  check('TOOLTIP_CONTENT', hover.items.length === 2 * visible.length && selected?.every(s =>
    visible.every(row => hover.items.some(t => t.id === s.id && t.name === row.label &&
      tooltipMatches(t.text, row, rows, total, s.percentPrecision)))));
  check('TOOLTIP_EXIT', hover.items.length > 0 && hover.items.every(t => t.after === ''));
  return results;
}

async function main(inputPath, output) {
  const input = JSON.parse(fs.readFileSync(inputPath, 'utf8'));
  const base = new URL(input.baseUrl);
  if (base.protocol !== 'http:' || base.hostname !== '127.0.0.1') throw new Error('Expected isolated HTTP server');
  const browser = await chromium.launch({channel: 'chrome', headless: true, timeout: 15000});
  try {
    const page = await browser.newPage({viewport: measurement.viewport, deviceScaleFactor: 1});
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('requestfailed', r => errors.push(`${r.failure()?.errorText || 'request failed'} ${r.url()}`));
    page.on('response', r => { if (r.status() >= 400) errors.push(`${r.status()} ${r.url()}`); });
    await page.route('**/*', route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort());
    await page.goto(new URL('trial-render.html', base).href);
    const render = await page.evaluate(p => TrialRenderPage.render(p), input.payload);
    await page.evaluate(() => TrialRenderPage.settle());
    const target = page.locator('.paper-component').and(page.locator(`[data-component-id=${JSON.stringify(input.payload.targetId)}]`));
    await target.scrollIntoViewIfNeeded();
    if (!render.ok) {
      await target.screenshot({path: path.join(output, 'rest.png')});
      fs.writeFileSync(path.join(output, 'result.json'), JSON.stringify({render, errors, checks: {RENDER: false}}, null, 2));
      return 1;
    }
    const view = { ...input.view, targetId: input.payload.targetId };
    const chartNode = target.locator(`[data-item-id=${JSON.stringify(view.chartPath.at(-1))}] .chart-example`);
    if (input.browserFault === 'label-clip') {
      // Clip the actual ZRender text without changing its content, position, or data.
      const { outer } = ringRoles((await page.evaluate(sample, view)).series, view.seriesIds);
      await chartNode.evaluate((node, id) => {
        const chart = echarts.getInstanceByDom(node);
        const series = chart.getModel().getSeries().find(s => s.id === id);
        const data = series.getData();
        const index = Array.from({length: data.count()}, (_, i) => i).find(i => data.getName(i) === '故障');
        const text = data.getItemGraphicEl(index).getTextContent();
        const rect = text.getBoundingRect();
        text.setClipPath(new echarts.graphic.Rect({shape: {x: rect.x, y: rect.y, width: rect.width / 2, height: rect.height}}));
        chart.getZr().flush();
      }, outer.id);
    } else if (input.browserFault === 'swatch-as-hex') {
      // Keep the live cell geometry; replace just the painted marker with visible text.
      const tableItem = target.locator(`[data-item-id=${JSON.stringify(view.tablePath.at(-1))}]`);
      await tableItem.locator('[data-swatch]').first().evaluate(marker => {
        const color = getComputedStyle(marker).backgroundColor.match(/\d+/g).slice(0, 3);
        const text = document.createElement('span');
        text.textContent = '#' + color.map(x => Number(x).toString(16).padStart(2, '0')).join('').toUpperCase();
        text.style.cssText = 'position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);font-size:5px;white-space:nowrap';
        marker.parentElement.style.position = 'relative';
        marker.replaceWith(text);
      });
    }
    const facts = await page.evaluate(sample, view);
    await target.screenshot({path: path.join(output, 'rest.png')});
    const readTip = () => chartNode.evaluate(node => {
      const chart = echarts.getInstanceByDom(node);
      const model = chart.getModel().getComponent('tooltip');
      const tip = model && chart.getViewOfComponentModel(model)?._tooltipContent?.el;
      return tip?.isConnected && tip.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) ? tip.innerText.trim() : '';
    });
    const hover = {before: await readTip(), items: []};
    for (const s of facts.series) for (const d of s.items) {
      if (!d.visible || !(d.value > 0) || !d.shape) continue;
      const {cx, cy, r, r0, startAngle, endAngle} = d.shape;
      const angle = (startAngle + endAngle) / 2, radius = (r + r0) / 2;
      const x = facts.chart.left + cx + radius * Math.cos(angle), y = facts.chart.top + cy + radius * Math.sin(angle);
      await page.mouse.move(x, y);
      await page.waitForTimeout(90);
      const text = await readTip();
      const shot = `hover-${hover.items.length}.png`;
      await page.screenshot({path: path.join(output, shot)});
      await page.mouse.move(1, 1);
      await page.waitForTimeout(330); // fixture hideDelay=0; allow tooltip transition to finish
      const after = await readTip();
      if (hover.items.length === 0) await page.screenshot({path: path.join(output, 'mouse-out.png')});
      hover.items.push({id: s.id, name: d.name, x, y, text, after, shot});
    }
    const results = { RENDER: render.ok === true && !errors.length,
      ...checks(facts, view, hover) };
    fs.writeFileSync(path.join(output, 'result.json'), JSON.stringify({chrome: browser.version(), measurement,
      expected: view, render, errors, facts, hover, checks: results}, null, 2));
    return Object.values(results).every(Boolean) ? 0 : 1;
  } finally {
    await browser.close();
  }
}

main(...process.argv.slice(2)).then(code => { process.exitCode = code; }).catch(error => {
  console.error(error);
  process.exitCode = 2;
});
