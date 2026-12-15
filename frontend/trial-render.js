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
    return collect(payload.targetId);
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
  }

  function componentEvidence(host, useEcharts) {
    const nodes = Array.from(host.querySelectorAll('.chart-example[data-chart-type]'));
    const charts = [];
    for (const node of nodes) {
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
        chartType: node.dataset.chartType,
        width: Math.round(rect.width), height: Math.round(rect.height),
        hasInstance: !!instance,
        seriesCount, seriesTypes,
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

  function collect(targetId) {
    const host = document.querySelector(`.paper-component[data-component-id="${CSS.escape(String(targetId || ''))}"]`);
    if (!host) {
      return { ok: false, stage: 'config', reason: 'TARGET_NOT_FOUND', targetId,
               target: null, infraErrors, resourceFailures };
    }
    const rect = host.getBoundingClientRect();
    const useEcharts = !!window.echarts && !infraErrors.some((e) => e.kind === 'echarts-missing');
    const charts = componentEvidence(host, useEcharts);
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
