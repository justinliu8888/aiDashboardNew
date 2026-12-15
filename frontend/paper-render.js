'use strict';
// 共享只读渲染（§3.4-1）：从 app.js 抽取的纸面静态渲染能力，
// 工作台 paper(t,false) 与 trial-render.html 使用同一实现。
// 本文件不读 state、不执行任何业务启动流程。
function esc(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
// 与 app.js 的 const clone/ico 同实现（共享模块在试做页运行时的最小依赖）。
function clone(v){return JSON.parse(JSON.stringify(v));}
function ico(name){return `<i data-lucide="${name}"></i>`;}
const GRID_PRESETS={'4x3':{columns:4,rows:3},'6x4':{columns:6,rows:4},'3x3':{columns:3,rows:3}};
function reportGrid(value){
 const preset=value?.preset==='custom'?'custom':Object.hasOwn(GRID_PRESETS,value?.preset)?value.preset:'4x3';
 return {preset,columns:preset==='custom'?(value?.columns??4):GRID_PRESETS[preset].columns,rows:preset==='custom'?(value?.rows??3):GRID_PRESETS[preset].rows};
}
function layoutPlan(sections,g){
 const used=new Set(),positions={},overflow=[];
 const fits=(l)=>Number.isInteger(l.x)&&Number.isInteger(l.y)&&Number.isInteger(l.w)&&Number.isInteger(l.h)&&l.x>=0&&l.y>=0&&l.w>0&&l.h>0&&l.x+l.w<=g.columns&&l.y+l.h<=g.rows&&Array.from({length:l.h},(_,y)=>Array.from({length:l.w},(_,x)=>(y+l.y)*g.columns+x+l.x)).flat().every(n=>!used.has(n));
 const place=(id,l)=>{positions[id]=l;for(let y=l.y;y<l.y+l.h;y++)for(let x=l.x;x<l.x+l.w;x++)used.add(y*g.columns+x);};
 const find=(w,h)=>{for(let y=0;y<g.rows;y++)for(let x=0;x<g.columns;x++){const l={x,y,w,h};if(fits(l))return l;}return null;};
 for(const c of sections){
  const saved=c.layout,desired=saved&&fits(saved)?saved:find(saved?Math.min(saved.w||1,g.columns):c.type==='metrics'?g.columns:Math.max(1,Math.floor(g.columns/2)),saved?Math.min(saved.h||1,g.rows):1)||find(1,1);
  if(desired)place(c.id,desired);else overflow.push(c.id);
 }
 return {positions,overflow};
}
// paper(t,false) 的静态分支（与 app.js 中交互分支共享同一标记契约；
// data-component-id 供试做渲染与预览取证定位目标子树）。
function renderPaperStatic(t,g,plan){
 return `<div class="paper" style="--paper-accent:${t.accent};${reportBackgroundStyle(t)}" data-background-type="${esc(getReportBackground(t).type)}">${renderReportBackground(t)}${getReportHeading(t).position==='top'?renderReportHeading(t,false):''}<div class="report-component-grid" style="--report-cols:${g.columns};--report-rows:${g.rows}">${t.sections.map(s=>`<div class="paper-component " data-component-id="${esc(s.id)}" data-show-frame="${s.showFrame!==false}" style="${plan.positions[s.id]?`grid-column:${plan.positions[s.id].x+1}/span ${plan.positions[s.id].w};grid-row:${plan.positions[s.id].y+1}/span ${plan.positions[s.id].h}`:'grid-column:1/-1'}">${renderComponentBackground(s)}<div class="component-content">${s.showTitle===false?'':`<div class="section-title">${esc(s.title)}</div>`}${componentExample(s)}</div></div>`).join('')}</div>${getReportHeading(t).position==='bottom'?renderReportHeading(t,false):''}<div class="report-foot">Eaas · 报表模板 &nbsp; | &nbsp; ${reportBindingLabel(t)}${reportSupplyLabel(t)}</div></div>`;
}
