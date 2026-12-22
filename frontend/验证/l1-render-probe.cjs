// L1 渲染探针（被 backend/tests/test_l1_real_render_operations.py 以子进程调用）。
// 用法：node l1-render-probe.cjs --base-url <url> --template-file <json> --target-id <id>
//        [--out <json>] [--cells 1] [--image-probe 1]
// 输出：单行 JSON {charts:[{option}], texts:[…], noteBg, noteFont, cells?, images?}
// 复审 F06/F07：--image-probe 用生产 reportImageResources（真实 IndexedDB + createImageBitmap）
// 完成 PNG/JPEG/WebP/GIF 合法上传→真实解码→刷新后同源读取；--out 落到调用方给的唯一目录。
'use strict';
const fs = require('fs');
const { chromium } = require('playwright');

const argOf = (name, def) => {
  const i = process.argv.indexOf(name);
  return i >= 0 ? process.argv[i + 1] : def;
};

// 最小合法 GIF89a（1×1，透明），createImageBitmap 可解码
const MINIMAL_GIF = Buffer.from(
  'R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', 'base64');

(async () => {
  const baseUrl = (argOf('--base-url') || 'http://127.0.0.1:8180').replace(/\/?$/, '/');
  const imageProbe = argOf('--image-probe') === '1';
  const wantCells = argOf('--cells') === '1';
  let template = null;
  let targetId = argOf('--target-id') || 'comp-a';
  if (!imageProbe) {
    template = JSON.parse(fs.readFileSync(argOf('--template-file'), 'utf-8'));
  }

  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  await page.goto(baseUrl + 'trial-render.html', { waitUntil: 'load', timeout: 20000 });

  let evidence;
  if (imageProbe) {
    // 图片资源正例：上传（真实解码）→ 元数据 → 刷新（新 JS context、新缓存）→ 读取
    evidence = await page.evaluate(async (gifB64) => {
      const canvas = document.createElement('canvas');
      canvas.width = 4; canvas.height = 3;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#4272ff'; ctx.fillRect(0, 0, 4, 3);
      const toBlob = (type) => new Promise((resolve, reject) =>
        canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('toBlob failed: ' + type))), type));
      const files = [
        { name: 'probe.png', blob: await toBlob('image/png') },
        { name: 'probe.jpg', blob: await toBlob('image/jpeg') },
        { name: 'probe.webp', blob: await toBlob('image/webp') },
        { name: 'probe.gif', blob: new Blob([Uint8Array.from(atob(gifB64), (c) => c.charCodeAt(0))], { type: 'image/gif' }) },
      ];
      const uploaded = [];
      for (const f of files) {
        const file = new File([f.blob], f.name, { type: f.blob.type });
        const meta = await reportImageResources.upload(file);   // 内部 createImageBitmap 真实解码
        uploaded.push(meta);
      }
      return { uploaded };
    }, MINIMAL_GIF.toString('base64'));
    // 同源刷新（新 JS context、新内存缓存）后再读取
    await page.reload({ waitUntil: 'load', timeout: 20000 });
    const afterReload = await page.evaluate(async (uploaded) => {
      const readBack = [];
      for (const meta of uploaded) {
        const raw = await reportImageResources.get(meta.id);
        readBack.push({ id: meta.id, type: meta.type, width: meta.width, height: meta.height,
                        persisted: !!raw && raw.blob instanceof Blob && raw.blob.type === meta.type });
      }
      const first = await resolveReportImage(uploaded[0].id);   // 走生产缓存+createObjectURL
      const list = await reportImageResources.list();
      return { readBack,
               resolved: { urlIsBlob: String(first.url).startsWith('blob:'),
                           width: first.width, height: first.height },
               listCount: list.length, listHasBlob: list.some((r) => 'blob' in r) };
    }, evidence.uploaded);
    evidence = { images: { ...evidence, ...afterReload } };
  } else {
    const payload = { template, targetId };
    evidence = await page.evaluate(async (p) => {
      // 祖先 data-item-id 链（由近到远），用于嵌套归属断言（F11 复核）
      const ancestorItems = (el) => {
        const chain = [];
        let node = el.parentElement;
        while (node) {
          if (node.matches && node.matches('[data-item-id]')) chain.push(node.getAttribute('data-item-id'));
          node = node.parentElement;
        }
        return chain;
      };
      await window.TrialRenderPage.render(p);
      await window.TrialRenderPage.settle();
      const host = document.querySelector(
        `.paper-component[data-component-id="${CSS.escape(p.targetId)}"]`);
      const charts = [];
      if (host) {
        for (const node of host.querySelectorAll('.chart-example[data-chart-type]')) {
          const inst = window.echarts.getInstanceByDom(node);
          charts.push({ option: inst ? inst.getOption() : null, itemPath: ancestorItems(node) });
        }
      }
      const texts = Array.from(host ? host.querySelectorAll('.report-text-block') : [])
        .map(el => ({ text: el.textContent, fontSize: getComputedStyle(el).fontSize,
                      backgroundColor: getComputedStyle(el).backgroundColor,
                      itemPath: ancestorItems(el) }));
      const noteText = host ? host.querySelector('[data-item-id="cust-note"] .report-text') : null;
      const textWrapper = host ? host.querySelector('.report-text') : null;
      const metrics = Array.from(host ? host.querySelectorAll('.metric-card') : [])
        .map(el => ({ id: el.dataset.metricId,
                      label: el.querySelector('.metric-label')?.textContent || null,
                      value: el.querySelector('.metric-value')?.textContent || null,
                      unit: el.querySelector('.metric-unit')?.textContent || null,
                      visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length) }));
      const out = { charts, texts, metrics,
                    noteBg: noteText ? getComputedStyle(noteText).backgroundColor : null,
                    noteFont: noteText ? getComputedStyle(noteText).fontSize : null,
                    wrapperBg: textWrapper ? getComputedStyle(textWrapper).backgroundColor : null };
      if (p.wantCells) {
        out.cells = Array.from(document.querySelectorAll('.data-table tbody td')).map(td => td.textContent);
      }
      return out;
    }, { ...payload, wantCells });
  }

  const outPath = argOf('--out') || '/tmp/l1-render-probe.json';
  fs.mkdirSync(require('path').dirname(outPath), { recursive: true });
  fs.writeFileSync(outPath, JSON.stringify(evidence));
  console.log(JSON.stringify({ ok: true, out: outPath }));
  await browser.close();
})().catch(e => { console.error('PROBE-ERR', e.message); process.exit(1); });
