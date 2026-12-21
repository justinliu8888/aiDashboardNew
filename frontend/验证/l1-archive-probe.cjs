// R27 归档首次打开探针（被 backend/tests/test_l1_publication_operations.py::test_r27_archive_chart_first_open 子进程调用）。
// 用法：node l1-archive-probe.cjs --base-url <url> --report-id <id> --out-dir <dir>
// 20261221 补修 T03：真实 Chrome + 生产 HTML/JS/CSS/ECharts，从报表列表真实点击
// 「设计」打开报表 → 「版本历史」（触发发布/运行只读同步）→ 关闭 → 运行记录页
// → 真实点击「查看快照」。首开（未触发任何 resize、无任何手动 draw/resize 调用）
// 即捕获：echarts.getInstanceByDom、真实 canvas、完整 x 轴与每条 series 顺序及数值。
// 被动收集 pageerror/console.error，不拦截任何业务 HTTP。
// 输出：<out-dir>/first-open.json + opened.png。
'use strict';
const fs = require('fs');
const { chromium } = require('playwright');

const argOf = (name, def) => {
  const i = process.argv.indexOf(name);
  return i >= 0 ? process.argv[i + 1] : def;
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const baseUrl = (argOf('--base-url') || 'http://127.0.0.1:8180').replace(/\/?$/, '/');
  const reportId = argOf('--report-id');
  const outDir = argOf('--out-dir') || '.';
  fs.mkdirSync(outDir, { recursive: true });
  if (!reportId) { console.error('缺 --report-id'); process.exit(2); }

  const pageErrors = [];
  const consoleErrors = [];
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  page.on('pageerror', (err) => pageErrors.push(String((err && err.message) || err)));
  page.on('console', (msg) => { if (msg.type() === 'error') consoleErrors.push(msg.text()); });

  const waitFor = async (expr, timeoutMs = 20000) => {
    const deadline = Date.now() + timeoutMs;
    let last;
    while (Date.now() < deadline) {
      try { last = await page.evaluate(expr); if (last) return last; } catch { /* 导航中 */ }
      await sleep(120);
    }
    throw new Error(`等待超时：${expr}（最后值 ${JSON.stringify(last)}）`);
  };

  // ① 报表列表 → 真实点击「设计」打开目标报表（activeReportId=目标，运行列表按它取数）
  await page.goto(baseUrl + '#policy', { waitUntil: 'load', timeout: 20000 });
  await waitFor(`document.querySelectorAll('[data-action="demo"]').length > 0`);
  await page.click(`[data-action="demo"][data-id="${reportId}"]`);
  await waitFor(`(function(){try{return state.activeReportId==='${reportId}'&&page==='design';}catch(e){return false;}})()`);

  // ② 回报表列表 → 真实点击「版本历史」（触发 syncPublicationServer 只读同步发布+运行）
  await page.click('[data-nav="policy"]');
  await waitFor(`(function(){try{return page==='policy';}catch(e){return false;}})()`);
  const histBtn = `[data-publication-action="history"][data-report="${reportId}"]`;
  await waitFor(`document.querySelectorAll("${histBtn.replace(/"/g, '\\"')}").length > 0`);
  await page.click(histBtn);
  await waitFor(`(function(){try{return !!(state.publicationServer['${reportId}']&&state.publicationServer['${reportId}'].loaded&&state.publicationServer['${reportId}'].runs.length);}catch(e){return false;}})()`);
  await page.click('.modal [data-action="close"]');
  await waitFor(`document.querySelector('#overlay').hidden === true`);

  // ③ 运行记录页 → 真实「查看快照」点击（首开；此后不 resize、不触发任何补绘）
  await page.click('[data-nav="runs"]');
  const viewBtn = `[data-publication-action="run-view"][data-report="${reportId}"]`;
  await waitFor(`document.querySelectorAll("${viewBtn.replace(/"/g, '\\"')}").length > 0`);
  await page.click(viewBtn);
  // 首开捕获：预览节点 + 每个 .chart-example 的 echarts 实例 + 真实 canvas +
  // 完整 x 轴与每条 series（顺序/数值）。等待的可观察状态=全部实例就绪，
  // 从不调用 drawComponentCharts/resize（生产代码自行绘图）。
  const firstOpen = await waitFor(`(function(){
    try{
      const preview=document.querySelector('#publication-preview');
      if(!preview) return null;
      const nodes=[...preview.querySelectorAll('.chart-example[data-chart-type]')];
      if(!nodes.length) return null;
      const charts=nodes.map((n)=>{
        const inst=(typeof echarts!=='undefined')&&echarts.getInstanceByDom(n);
        if(!inst) return null;
        const canvas=n.querySelector('canvas');
        const opt=inst.getOption();
        return { componentPath:n.dataset.componentPath, chartType:n.dataset.chartType,
          hasInstance:true, hasCanvas:!!canvas,
          canvasWidth:canvas?canvas.width:0, canvasHeight:canvas?canvas.height:0,
          clientWidth:n.clientWidth,
          xAxis:(opt.xAxis||[]).map((a)=>a.data),
          series:(opt.series||[]).map((s)=>({type:s.type,data:s.data})) };
      });
      if(charts.some((c)=>!c)) return null;
      if(charts.some((c)=>!c.hasCanvas||!(c.canvasWidth>0))) return null;
      return { previewNodeFound:true, charts,
        modalTitle:(document.querySelector('#modal-title')||{}).textContent||'',
        modalText:(document.querySelector('#modal-body')||{}).textContent||'' };
    }catch(e){ return { evalError:String(e&&e.message||e) }; }
  })()`);
  // 首开截图：立即捕获，无窗口调整、无滚动触发 resize
  await page.screenshot({ path: `${outDir}/opened.png` });

  fs.writeFileSync(`${outDir}/first-open.json`, JSON.stringify({
    reportId, url: page.url(), pageErrors, consoleErrors, firstOpen,
    capturedAt: new Date().toISOString(),
    probe: 'l1-archive-probe.cjs（无手动 draw/resize；被动收集 pageerror）',
  }, null, 2));
  await browser.close();
  if (firstOpen && firstOpen.evalError) { console.error('PROBE_PARTIAL', firstOpen.evalError); process.exit(3); }
  console.log('PROBE_OK');
})().catch((err) => { console.error('PROBE_FAIL', err); process.exit(1); });
