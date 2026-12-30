'use strict';
// 试做渲染页控制器（§3.4）：只读渲染 + 结构化取证。
// - 不执行 app.js 的业务启动流程，不读写用户 localStorage，不加载用户报表 API。
// - renderPaperStatic 与工作台共享（paper-render.js，§3.4-1）。
// - 取证口径（§3.4-5）：目标出现且尺寸非零、图表实例存在且完成 setOption、
//   收集目标内 chart-render-error / custom-config-error / 页面异常 / 资源失败。
// §3.3：试做载荷已由服务端物化（预览载荷与定义分开）。
// 页面侧关闭二次物化：componentExample→materializeBoundComponent 直通，
// 避免空供数把已填充的 series/文本覆盖回空值。
function materializeSlotComponent(component){return component;}

window.TrialRenderPage = (() => {
  const infraErrors = [];       // 页面异常与公共初始化失败
  const resourceFailures = [];  // 必要资源加载失败
  window.addEventListener('error', (event) => {
    const el = event.target;
    if (el && el.tagName && el.tagName !== 'WINDOW' && (el.src || el.href)) {
      resourceFailures.push({ kind: 'resource', tag: el.tagName, url: String(el.src || el.href).slice(-160) });
      return;
    }
    infraErrors.push({ kind: 'page-error', message: String(event.message || '').slice(0, 300) });
  }, true);
  window.addEventListener('unhandledrejection', (event) => {
    infraErrors.push({ kind: 'unhandled-rejection', message: String(event.reason || '').slice(0, 300) });
  });

  function render(payload) {
    const root = document.getElementById('trial-root');
    root.innerHTML = '';
    const t = payload && payload.template ? payload.template : payload;
    if (!t || !Array.isArray(t.sections)) {
      return { ok: false, stage: 'infra', reason: 'BAD_PAYLOAD', targetId: payload && payload.targetId };
    }
    const g = reportGrid(t.grid), plan = layoutPlan(t.sections || [], g);
    root.innerHTML = renderPaperStatic(t, g, plan);
    if (!window.echarts) {
      infraErrors.push({ kind: 'echarts-missing', message: 'ECharts 未加载' });
    } else {
      drawComponentCharts(root);
    }
    return collect(payload.targetId, false);
  }

  function twoFrames() {
    return new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  }

  async function settle() {
    try { if (document.fonts && document.fonts.ready) await document.fonts.ready; } catch (e) { /* 字体就绪探测失败不阻塞 */ }
    const images = Array.from(document.images || []);
    await Promise.all(images.map((img) => img.complete ? Promise.resolve() : new Promise((res) => {
      img.addEventListener('load', res, { once: true });
      img.addEventListener('error', res, { once: true });
    })));
    await twoFrames();
    const deadline = performance.now() + 1500;
    while (performance.now() < deadline && Array.from(document.querySelectorAll('#trial-root .chart-example'))
      .some(node => window.echarts?.getInstanceByDom(node)?.getZr().animation.isFinished() === false)) {
      await twoFrames();
    }
  }

  const EVIDENCE_VERSION = 1;
  const LIMIT = 64;
  const round = n => Number.isFinite(n) ? Math.round(n * 1000) / 1000 : null;
  const box = r => Object.fromEntries(['left', 'top', 'right', 'bottom', 'width', 'height']
    .map(k => [k, round(r[k])]));
  const rectOf = el => el.getBoundingClientRect();
  const visible = el => !el.ignore && !el.invisible && el.style?.opacity !== 0;
  const within = (a, b, x = true, y = true) => (!x || a.left >= b.left - .5 && a.right <= b.right + .5)
    && (!y || a.top >= b.top - .5 && a.bottom <= b.bottom + .5);

  function itemPath(node, host) {
    const path = [];
    for (let ancestor = node.closest('.custom-item'); ancestor && host.contains(ancestor);
      ancestor = ancestor.parentElement.closest('.custom-item')) path.unshift(ancestor.dataset.itemId);
    return path;
  }

  function inDomClips(rect, node) {
    for (let p = node; p; p = p.parentElement) {
      const { overflowX, overflowY } = getComputedStyle(p);
      if (!within(rect, rectOf(p), overflowX !== 'visible', overflowY !== 'visible')) return false;
    }
    return true;
  }

  function graphicEvidence(el, leaves, node, sx, sy) {
    if (!el) return null;
    const painted = (leaves.get(el) || []).filter(visible);
    const r = el.getBoundingRect().clone();
    const transform = el.getComputedTransform();
    if (transform) r.applyTransform(transform);
    const chart = rectOf(node);
    const bounds = { left: chart.left + r.x * sx, top: chart.top + r.y * sy,
      right: chart.left + (r.x + r.width) * sx, bottom: chart.top + (r.y + r.height) * sy,
      width: r.width * sx, height: r.height * sy };
    const clips = new Set(painted.flatMap(leaf => leaf.__clipPaths || []).concat(el.getClipPath?.() || []));
    const unclipped = within(bounds, chart) && inDomClips(bounds, node)
      && [...clips].every(clip => [r.x, r.x + r.width].every(x =>
        [r.y, r.y + r.height].every(y => clip.contain(x, y))));
    const drawn = painted.map(leaf => leaf.style?.text || '').join('');
    return { bounds: box(bounds), visible: painted.length > 0, unclipped,
      drawnText: drawn.length <= 512 ? drawn : null,
      fullText: typeof el.style?.text === 'string' && el.style.text.length <= 512 ? el.style.text : null,
      fill: el.style?.fill ?? painted[0]?.style?.fill, fontSize: round(el.style?.fontSize),
      fontWeight: el.style?.fontWeight, stroke: el.style?.stroke, lineWidth: el.style?.lineWidth,
      points: el.shape?.points?.map(([x, y]) => [round(x), round(y)]) };
  }

  // ECharts layout angles use screen coordinates: right = 0, clockwise positive.
  function pieLayouts(instance, node, host, measure) {
    const facts = [];
    const zr = instance.getZr();
    const chart = rectOf(node), component = rectOf(host);
    const sx = chart.width / instance.getWidth(), sy = chart.height / instance.getHeight();
    const stable = measure && zr.animation.isFinished() && Number.isFinite(sx) && Number.isFinite(sy);
    const leaves = new Map();
    if (stable) for (const leaf of zr.storage.getDisplayList(true)) {
      for (const owner of [leaf, leaf.parent]) {
        if (!owner) continue;
        if (!leaves.has(owner)) leaves.set(owner, []);
        leaves.get(owner).push(leaf);
      }
    }
    const degrees = radians => round(radians * 180 / Math.PI);
    instance.getModel().eachSeriesByType('pie', (series) => {
      const data = series.getData();
      let zeroCount = 0, first = null;
      const items = [];
      for (let i = 0; i < data.count(); i++) {
        const value = data.get('value', i);
        if (value === 0) zeroCount++;
        const layout = data.getItemLayout(i);
        const graphic = data.getItemGraphicEl(i);
        const sweep = layout && Math.abs(layout.endAngle - layout.startAngle);
        const shape = graphic?.shape;
        const drawnSweep = shape && Math.abs(shape.endAngle - shape.startAngle);
        const painted = stable && leaves.has(graphic) && visible(graphic) && drawnSweep > 1e-9 && shape.r > shape.r0;
        const x = shape && chart.left - component.left + shape.cx * sx;
        const y = shape && chart.top - component.top + shape.cy * sy;
        const radius = r => Math.abs(r * (sx - sy)) <= .5 ? round(r * (sx + sy) / 2) : null;
        items.push({ name: data.getName(i), value, color: (data.getItemVisual(i, 'style') || {}).fill,
          visibleSector: !!(graphic && !graphic.ignore && !graphic.invisible && Number.isFinite(sweep)
            && sweep > 1e-9 && layout.r > layout.r0 && graphic.style?.opacity !== 0),
          ...(stable && i < LIMIT ? {
            rowIndex: data.getRawIndex(i), dataId: data.getId(i), painted: !!painted,
            sector: painted ? { centerX: round(x), centerY: round(y),
              centerXPct: round(100 * x / component.width), centerYPct: round(100 * y / component.height),
              innerRadius: radius(shape.r0), outerRadius: radius(shape.r),
              innerRadiusXY: [round(shape.r0 * sx), round(shape.r0 * sy)],
              outerRadiusXY: [round(shape.r * sx), round(shape.r * sy)],
              startDeg: degrees(shape.startAngle), endDeg: degrees(shape.endAngle), clockwise: shape.clockwise,
              fill: graphic.style?.fill, opacity: graphic.style?.opacity ?? 1, stroke: graphic.style?.stroke,
              lineWidth: graphic.style?.lineWidth ?? 0, cornerRadius: shape.cornerRadius ?? 0 } : null,
            label: graphicEvidence(graphic?.getTextContent(), leaves, node, sx, sy),
            guideLine: graphicEvidence(graphic?.getTextGuideLine(), leaves, node, sx, sy),
          } : {}) });
        if (!first && layout && Number.isFinite(layout.startAngle) && Number.isFinite(layout.endAngle)
            && layout.startAngle !== layout.endAngle) first = layout;
      }
      facts.push({ seriesIndex: series.seriesIndex, seriesId: series.option.id ?? null,
        dataCount: data.count(), zeroCount, items, measurementsComplete: stable && data.count() <= LIMIT,
        firstStartDeg: first && first.startAngle * 180 / Math.PI,
        firstSweepDeg: first && (first.endAngle - first.startAngle) * 180 / Math.PI });
    });
    const titles = [];
    if (stable) instance.getModel().eachComponent('title', model => {
      instance.getViewOfComponentModel(model)?.group.eachChild(el => {
        if (el.type === 'text' && titles.length < LIMIT) titles.push(graphicEvidence(el, leaves, node, sx, sy));
      });
    });
    return { pieLayouts: facts, centerText: stable ? titles : null };
  }

  function componentEvidence(host, useEcharts, measure) {
    const nodes = Array.from(host.querySelectorAll('.chart-example[data-chart-type]'));
    const charts = [];
    for (const node of nodes) {
      const path = itemPath(node, host);
      const rect = node.getBoundingClientRect();
      const instance = useEcharts ? window.echarts.getInstanceByDom(node) : null;
      let seriesTypes = [], seriesCount = 0, option = null;
      if (instance) {
        option = instance.getOption();
        const series = Array.isArray(option.series) ? option.series : (option.series ? [option.series] : []);
        seriesCount = series.length;
        seriesTypes = series.map((s) => s.type).filter(Boolean);
      }
      charts.push({
        path,
        chartType: node.dataset.chartType,
        width: Math.round(rect.width), height: Math.round(rect.height),
        hasInstance: !!instance,
        seriesCount, seriesTypes,
        ...(measure ? { bounds: box(rect), canvasDpr: instance?.getDevicePixelRatio(),
          canvasSize: instance ? { width: instance.getWidth(), height: instance.getHeight() } : null } : {}),
        ...(seriesTypes.includes('pie') ? pieLayouts(instance, node, host, measure) : {}),
        option: option ? { series: seriesTypes.map((type, i) => ({ type, data: seriesOf(option, i) })) } : null,
      });
    }
    return charts;
  }

  function seriesOf(option, index) {
    const series = Array.isArray(option.series) ? option.series : (option.series ? [option.series] : []);
    const s = series[index] || {};
    return Array.isArray(s.data) ? s.data.slice(0, 64) : s.data;
  }

  function domEvidence(host) {
    const bordersOf = css => ['Top', 'Right', 'Bottom', 'Left'].map(side => ({
      width: parseFloat(css[`border${side}Width`]), style: css[`border${side}Style`],
      color: css[`border${side}Color`],
    }));
    const hasColor = color => color !== 'transparent' && !/^rgba\([^)]*,\s*0\)$/.test(color);
    const paintedBorder = border => border.width > 0 && !['none', 'hidden'].includes(border.style)
      && hasColor(border.color);
    const borderScopeOf = (tableBorders, rows) => {
      if (!rows.length || rows.some(row => !row.length || row.length !== rows[0].length)) return null;
      const last = rows.length - 1, end = rows[0].length - 1;
      const outer = [], inner = [];
      rows.forEach((row, i) => row.forEach((cell, j) => {
        if (i === 0) outer.push(paintedBorder(cell[0]) || paintedBorder(tableBorders[0]));
        if (j === end) outer.push(paintedBorder(cell[1]) || paintedBorder(tableBorders[1]));
        if (i === last) outer.push(paintedBorder(cell[2]) || paintedBorder(tableBorders[2]));
        if (j === 0) outer.push(paintedBorder(cell[3]) || paintedBorder(tableBorders[3]));
        if (j < end) inner.push(paintedBorder(cell[1]) || paintedBorder(row[j + 1][3]));
        if (i < last) inner.push(paintedBorder(cell[2]) || paintedBorder(rows[i + 1][j][0]));
      }));
      if (outer.every(Boolean) && inner.length && inner.every(Boolean)) return 'all';
      if (outer.every(Boolean) && !inner.some(Boolean)) return 'outer';
      if (!outer.some(Boolean) && inner.length && inner.every(Boolean)) return 'inner';
      return outer.some(Boolean) || inner.some(Boolean) ? 'partial' : 'none';
    };
    const text = el => {
      const content = el.innerText.trim();
      const css = getComputedStyle(el);
      const range = document.createRange();
      range.selectNodeContents(el);
      return { text: content.length <= 512 ? content : null, bounds: box(rectOf(el)),
        fontSize: parseFloat(css.fontSize), color: css.color, align: css.textAlign,
        visible: el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }),
        unclipped: [...range.getClientRects()].every(r => inDomClips(r, el)) };
    };
    const tables = [...host.querySelectorAll('.data-table')];
    const blocks = [...host.querySelectorAll('.report-text-block')];
    return {
      tables: tables.slice(0, LIMIT).map(table => {
        const css = getComputedStyle(table);
        const tableBorders = bordersOf(css);
        const domRows = [...table.rows];
        const edges = domRows.slice(0, LIMIT).map(row => [...row.cells].slice(0, 16).map(cell => bordersOf(getComputedStyle(cell))));
        const complete = domRows.length <= LIMIT && domRows.every(row => [...row.cells].every(cell =>
          cell.colSpan === 1 && cell.rowSpan === 1) && row.cells.length <= 16);
        const hasPaint = tableBorders.some(paintedBorder) || edges.some(row => row.some(cell => cell.some(paintedBorder)));
        return { path: itemPath(table, host), bounds: box(rectOf(table)),
        bordered: hasPaint || (complete ? false : null), borderScope: complete ? borderScopeOf(tableBorders, edges) : null,
        visible: table.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }),
        background: css.backgroundColor, borders: tableBorders,
        hasHeader: !!table.tHead?.rows.length,
        rowCount: [...table.tBodies].reduce((n, body) => n + [...body.rows]
          .filter(row => !row.querySelector('.data-table-empty')).length, 0),
        rows: [...table.tBodies].flatMap(body => [...body.rows]).filter(row =>
          !row.querySelector('.data-table-empty')).slice(0, LIMIT).map(row => ({
          bounds: box(rectOf(row)), columnCount: row.cells.length,
          cells: [...row.cells].slice(0, 16).map(cell => {
            const css = getComputedStyle(cell);
            return { ...text(cell), verticalAlign: css.verticalAlign, background: css.backgroundColor,
              borders: bordersOf(css), swatches: [...cell.querySelectorAll('[data-swatch]')].slice(0, 4).map(el => {
                const color = getComputedStyle(el).backgroundColor;
                const rect = rectOf(el);
                return { bounds: box(rect), color, visible: hasColor(color) && rect.width > 0 && rect.height > 0
                  && el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) && inDomClips(rect, el) };
              }) };
          }),
        })),
      }; }),
      textBlocks: blocks.slice(0, LIMIT).map(el => ({ path: itemPath(el, host), blockId: el.dataset.textBlock, ...text(el) })),
      tableCount: tables.length, textBlockCount: blocks.length,
    };
  }

  function collect(targetId, measure = true) {
    const host = document.querySelector(`.paper-component[data-component-id="${CSS.escape(String(targetId || ''))}"]`);
    if (!host) {
      return { ok: false, stage: 'config', reason: 'TARGET_NOT_FOUND', targetId,
               target: null, infraErrors, resourceFailures };
    }
    const rect = host.getBoundingClientRect();
    const useEcharts = !!window.echarts && !infraErrors.some((e) => e.kind === 'echarts-missing');
    const charts = componentEvidence(host, useEcharts, measure);
    const configErrors = [];
    // P02：沿目标子树收集所有渲染器明确的配置/资源错误——历史仅收
    // chart-render-error/custom-config-error，text/data/image 配置错误与图片
    // 加载失败被静默放过，错误占位曾被判 status=ok。
    const errorSelectors = [
      ['.chart-render-error', 'chart-render-error'],
      ['.custom-config-error', 'custom-config-error'],
      ['.text-config-error', 'text-config-error'],
      ['.data-config-error', 'data-config-error'],
      ['.image-config-error', 'image-config-error'],
    ];
    for (const [sel, kind] of errorSelectors) {
      for (const node of host.querySelectorAll(sel)) {
        configErrors.push({ kind, message: String(node.textContent || '').slice(0, 200) });
      }
    }
    // P02：图片必须真实 ready 才算渲染成功；缺资源（IndexedDB 跨context等）如实报错。
    for (const img of host.querySelectorAll('.report-image[data-image-state]')) {
      const state = img.dataset.imageState;
      if (state !== 'ready') {
        configErrors.push({ kind: 'image-state', state: state || 'unknown',
                            resourceId: img.dataset.imageResource || '',
                            message: `图片未就绪（state=${state}）——资源缺失或解码失败时不判渲染成功` });
      }
    }
    const isChartType = charts.length > 0;
    const chartsOk = !isChartType || charts.every((c) => c.hasInstance && c.width > 0 && c.height > 0 && c.seriesCount > 0);
    const sizeOk = rect.width > 8 && rect.height > 8;
    const ok = sizeOk && chartsOk && configErrors.length === 0
      && infraErrors.length === 0 && resourceFailures.length === 0;
    const title = host.querySelector('.section-title');
    return {
      ok, stage: ok ? 'ok' : 'config',
      targetId,
      target: {
        found: true,
        width: Math.round(rect.width), height: Math.round(rect.height),
        title: title ? title.textContent : '',
        showFrame: host.dataset.showFrame !== 'false',
        ...(measure ? { measurementVersion: EVIDENCE_VERSION, bounds: box(rect),
          viewport: { width: innerWidth, height: innerHeight }, dpr: devicePixelRatio,
          ...domEvidence(host) } : {}),
      },
      chartCount: charts.filter((c) => c.hasInstance).length,
      componentCount: host.querySelectorAll('.chart-example, .text-component, .metrics-component, .table-component, .custom-component, .image-component').length || 1,
      charts,
      targetErrors: configErrors,
      otherComponentErrors: collectOtherErrors(targetId),
      infraErrors,
      resourceFailures,
      components: collectAllComponents(),
    };
  }

  function collectOtherErrors(targetId) {
    const others = [];
    const errorSelectors = ['.chart-render-error', '.custom-config-error', '.text-config-error',
                            '.data-config-error', '.image-config-error'];
    for (const node of document.querySelectorAll('.paper-component')) {
      if (node.dataset.componentId === String(targetId)) continue;
      for (const sel of errorSelectors) {
        for (const bad of node.querySelectorAll(sel)) {
          others.push({ componentId: node.dataset.componentId, kind: sel.slice(1),
                        message: String(bad.textContent || '').slice(0, 160) });
        }
      }
    }
    return others;
  }

  function collectAllComponents() {
    const result = {};
    for (const node of document.querySelectorAll('.paper-component')) {
      const rect = node.getBoundingClientRect();
      const chartNodes = node.querySelectorAll('.chart-example[data-chart-type]');
      const charts = [];
      for (const cn of chartNodes) {
        const inst = window.echarts ? window.echarts.getInstanceByDom(cn) : null;
        const opt = inst ? inst.getOption() : null;
        const series = opt ? (Array.isArray(opt.series) ? opt.series : [opt.series]) : [];
        charts.push({
          hasInstance: !!inst,
          seriesCount: series.filter(Boolean).length,
          seriesTypes: series.filter(Boolean).map((s) => s.type),
          seriesData: series.filter(Boolean).map((s) => Array.isArray(s.data) ? s.data.slice(0, 64) : s.data),
        });
      }
      result[node.dataset.componentId] = {
        found: true,
        width: Math.round(rect.width), height: Math.round(rect.height),
        chartCount: charts.filter((c) => c.hasInstance).length,
        charts,
        tableRows: node.querySelectorAll('.data-table tbody tr').length,
        metricCount: node.querySelectorAll('.metric-card').length,
        textContent: (node.querySelector('.report-text') || {}).textContent || '',
        textBlocks: Array.from(node.querySelectorAll('.report-text-block')).map((b) => b.textContent),
      };
    }
    return result;
  }

  return { render, settle, collect };
})();
