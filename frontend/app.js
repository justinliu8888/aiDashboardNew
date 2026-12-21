'use strict';
// Offline scenario engine. No external LLM or API requests are made.
const KEY='eaas-smart-report-prototype-v1';
const $=s=>document.querySelector(s);
// esc/clone/ico 已由共享 paper-render.js 提供（§3.4-1），此处不再重复声明
// （全局 const 与跨脚本 function 声明会触发重复声明 SyntaxError）。
const btn=(text,action,icon='',primary=false,extra='')=>`<button type="${['query','form-save'].includes(action)?'submit':'button'}" class="btn ${primary?'primary':''}" data-action="${action}" ${extra}>${icon?ico(icon):''}${text}</button>`;
const tag=(s,c='')=>`<span class="badge ${c}">${s}</span>`;
const NAV=[['overview','智能报表概览','layout-dashboard'],['policy','报表设计','list-filter'],['runs','执行记录','history'],['catalog','数据目录','database'],['metrics','指标管理','sigma']];
let page=location.hash.slice(1)||'overview',selected='',busy=false,filter='',statusFilter='',pageNum=1,step=4,timer,sessionEpoch=0;
const STEPS=['目标','结构','布局','样式','预览'];
function fresh(){return {template:null,versions:[],confirmed:false,version:0,messages:[{role:'agent',text:'你好，我是报表设计助手。请描述你想要的报表主题、阅读对象和展示内容。',meta:'等待设计需求'}],policies:[{id:'POL-001',name:'机房能耗日报',trigger:'每天 08:00',version:'v3 / v5',status:'启用',result:'成功'},{id:'POL-002',name:'设备异常周报',trigger:'每周一 09:00',version:'v2 / v2',status:'停用',result:'失败'},{id:'POL-003',name:'冷站运行分析',trigger:'手动',version:'v1 / 草稿',status:'草稿',result:'--'}]};}
let state;try{state=JSON.parse(localStorage.getItem(KEY));if(!state?.policies||!Array.isArray(state.messages))state=fresh();}catch{state=fresh();}
let bootReady=false;let serverModeInfo=null;
state.reportImportMap=state.reportImportMap&&typeof state.reportImportMap==='object'?state.reportImportMap:{};
state.serverReportIds=new Set();
function withoutGlobalScope(record){const {window,scope,project,dynamicScope,...rest}=record;return rest;}
state.policies=state.policies.map(withoutGlobalScope);
function ensureComponentExampleReport(){
 const id='EXAMPLE-ALL-COMPONENTS',name='全部展示内容示例报表',revision=2;
 let record=state.policies.find(p=>p.id===id);
 if(!record){record={id,code:'example_all_components',name,description:'全部展示类型的组件示例',trigger:'手动',version:'v1 / 草稿',status:'草稿',result:'--'};state.policies.push(record);}
 state.designs||={};
 const draft=state.activeReportId===id?state:state.designs[id];
 if(draft&&record.exampleRevision===revision)return false;
 const t=draft?.template?clone(draft.template):{title:name,accent:'#4272ff',sections:[]};
 for(const [type,title] of REPORT_COMPONENT_TYPES)if(!t.sections.some(c=>c.type===type))t.sections.push({id:'example-'+type+(t.sections.some(c=>c.id==='example-'+type)?'-added':''),title:type==='custom'?'多元自定义':title,type});
 t.grid={preset:'custom',columns:3,rows:Math.ceil(t.sections.length/3)};
 t.sections.forEach((c,i)=>c.layout={x:i%3,y:Math.floor(i/3),w:1,h:1});
 const version=(draft?.version||0)+1,summary=draft?'更新全部展示类型及三列单格布局':'创建全部展示内容示例报表';
 const next={template:t,versions:[...(draft?.versions||[]),{version,template:clone(t),summary,time:draft?'示例更新':'初始版本'}],confirmed:false,version,messages:[...(draft?.messages||[]),{role:'agent',text:draft?'已补齐展示类型并更新为三列单格布局。':'已生成全部展示内容示例报表。请告诉我需要调整的组件。',meta:'模板 v'+version+' · 等待反馈'}],designStep:4};
 state.designs[id]=clone(next);if(state.activeReportId===id)Object.assign(state,clone(next));
 record.grid=clone(t.grid);record.version='v'+version+' / 草稿';record.exampleRevision=revision;
 return true;
}
const componentExampleUpdated=ensureComponentExampleReport();
const deviceHealthExampleUpdated=ensureDeviceHealthExampleReport();
const dataSlotsExampleUpdated=ensureDataSlotsExampleReport();
function normalizeComponentConfigs(snapshot){
 for(const t of [snapshot.template,...(snapshot.versions||[]).map(v=>v.template)]){
  normalizeReportBackground(t);
  normalizeReportHeading(t);
  if(t?.sections)t.sections=t.sections.map(({statWindow,objectScope,...component})=>migrateSlotOwner(normalizeReportComponent(component)));
  if(t?.heading)t.heading=migrateSlotOwner(t.heading);
 }
}
[state,...Object.values(state.designs||{})].forEach(normalizeComponentConfigs);
step=Number.isInteger(state.designStep)?state.designStep:state.template?4:0;
restoreReportAssistant();
if(componentExampleUpdated||deviceHealthExampleUpdated||dataSlotsExampleUpdated)save();
function save(){normalizeComponentConfigs(state);state.designStep=step;ensureReportAssistant();state.lastActiveReportId=state.activeReportId||state.lastActiveReportId;state.reportImportMap=state.reportImportMap||{};if(state.activeReportId){state.designs||={};state.designs[state.activeReportId]=clone({template:state.template,versions:state.versions,confirmed:state.confirmed,version:state.version,messages:state.messages,assistant:state.assistant,designStep:step});}try{localStorage.setItem(KEY,JSON.stringify(state));}catch{toast('浏览器存储不可用，草稿仅保留在当前页面');}}
function icons(){if(window.lucide)lucide.createIcons();}
function toast(text){$('#toast').textContent=text;$('#toast').hidden=false;clearTimeout(timer);timer=setTimeout(()=>$('#toast').hidden=true,2800);}
let modalEpoch=0;
function modal(title,body,actions){modalEpoch++;clearComponentCodeEditor();clearTextEditor();clearDataEditor();clearImageEditor();$('#modal-title').textContent=title;$('#modal-body').innerHTML=body;$('#modal-actions').innerHTML=actions||btn('关闭','close');$('#overlay').hidden=false;icons();$('#overlay button').focus();}
let priorFocus;
let canvasFullscreenState=null;
function setCanvasFullscreen(enabled){
 const active=document.body.classList.contains('canvas-full');if(active===enabled)return;
 cancelComponentResize();const host=$('.preview-host');
 if(enabled)canvasFullscreenState={top:host?.scrollTop||0,left:host?.scrollLeft||0,focus:document.activeElement};
 document.body.classList.toggle('canvas-full',enabled);
 document.querySelectorAll('.preview-host .paper-component,.preview-host .report-heading-component').forEach(n=>n.tabIndex=enabled?-1:0);
 if(enabled&&host){host.scrollTop=0;host.scrollLeft=0;}
 if(!enabled&&host&&canvasFullscreenState){host.scrollTop=canvasFullscreenState.top;host.scrollLeft=canvasFullscreenState.left;}
 drawCharts();
 const target=enabled?$('.canvas-exit'):canvasFullscreenState?.focus?.isConnected?canvasFullscreenState.focus:$('.workbar [data-action=fullscreen]');
 target?.focus({preventScroll:true});if(!enabled)canvasFullscreenState=null;
}
function close(){ modalEpoch++;$('#overlay').hidden=true;clearComponentCodeEditor();clearTextEditor();clearDataEditor();clearImageEditor();clearBindingEditor();clearAssistantPreview();clearCustomCatalogEditor();clearPublicationDialog();clearSlotEditor();$('.modal').classList.remove('grid-dialog','component-dialog','code-dialog','text-dialog','data-dialog','image-dialog','report-background-dialog');priorFocus?.focus({preventScroll:true});}
function navigate(next){if(next!=='design')setCanvasFullscreen(false);page=next;filter='';statusFilter='';pageNum=1;location.hash=next;render();window.scrollTo(0,0);}
function dataTable(headers,rows){return `<div class="table-wrap"><table><thead><tr>${headers.map(x=>`<th>${x}</th>`).join('')}</tr></thead><tbody>${rows.length?rows.map(r=>`<tr>${r.map(c=>`<td>${c}</td>`).join('')}</tr>`).join(''):`<tr><td colspan="${headers.length}" class="empty">暂无符合条件的记录</td></tr>`}</tbody></table></div>`;}
function pager(total){return `<div class="pager"><span>共 ${total} 条</span><div class="row">${btn('‹','prev','',false,total<=20?'disabled':'')}<span>${pageNum}</span>${btn('›','next','',false,total<=20?'disabled':'')}<select aria-label="每页条数"><option>20条 / 页</option></select></div></div>`;}
function exampleNotice(){return `<div class="notice">${ico('info')} 后续阶段页面示意 · 以下为静态样例，不执行数据连接、计算或发布。当前可操作范围为模板设计与预览。</div>`;}
function filters(){return `<form id="query-form" class="filters"><label class="field"><span>报表名称 / 编码</span><input id="query" placeholder="搜索名称或编码" value="${esc(filter)}"></label><label class="field"><span>状态</span><select id="status-query"><option value="">全部状态</option>${['启用','停用','草稿'].map(s=>`<option ${statusFilter===s?'selected':''}>${s}</option>`).join('')}</select></label>${btn('查询','query','search',true)}${btn('重置','reset','rotate-ccw')}</form>`;}
function overview(){return `<div class="toolbar"><div class="row"><h2>智能报表运行概况</h2>${tag('演示数据')}</div>${btn('新建报表','create-policy','plus',true)}</div><div class="stats">${[['启用策略','18','较上周新增 2 项','blue'],['今日运行','42','39 项已完成','blue'],['执行成功率','92.9%','较昨日提升 3.1%','green'],['需要关注','3','2 项失败 · 1 项数据异常','amber']].map(([l,n,d,c])=>`<div class="stat"><div class="row"><span class="sub">${l}</span><span style="color:var(--${c==='blue'?'brand':c})">${ico(c==='green'?'circle-check':c==='amber'?'triangle-alert':'chart-no-axes-combined')}</span></div><div class="number">${n}</div><small>${d}</small></div>`).join('')}</div><div class="two"><section class="panel"><div class="row between"><h3>近 7 日运行趋势</h3>${tag('成功 / 失败')}</div><div class="chart">${[50,65,48,85,72,90,82].map((h,i)=>`<div class="bar" style="--h:${h}%"><span>11-${26+i>30?26+i-30:26+i}</span></div>`).join('')}</div></section><section class="panel"><div class="row between"><h3>最近设计</h3>${btn('全部报表','policy','arrow-right')}</div><div class="activity"><div><b>机房能耗日报</b><small>4个章节 · 7个组件 · 定义 v5</small>${btn('查看报表','policy','pencil',false,'style="margin-top:10px"')}</div><div><b>设备异常周报</b><small>3个章节 · 5个组件 · 定义 v2</small></div><div><b>从空白模板开始</b><small>描述主题，生成首版模板</small>${btn('新建报表','create-policy','plus',false,'style="margin-top:10px"')}</div></div></section></div><section class="section"><div class="toolbar"><h3>需要处理的执行记录</h3>${btn('查看全部','runs','arrow-right')}</div>${dataTable(['运行ID','报表名称','阶段','问题描述','时间','操作'],[['RUN-24031','机房能耗日报',tag('数据获取','amber'),'第3页读取失败','08:02:15','<button class="text-btn" data-action="run-detail">查看详情</button>'],['RUN-24027','设备运行周报',tag('计算','red'),'指标依赖版本不可用','07:30:08','<button class="text-btn" data-action="run-detail">查看详情</button>']])}</section>`;}
function policy(){return publicationList();}
let policyDraft=null,policyDraftRoute=null;
// GRID_PRESETS/reportGrid/layoutPlan/renderPaperStatic 已抽取到共享 paper-render.js
// （§3.4-1：工作台与 trial-render.html 使用同一只读渲染实现）。
function validGrid(g){return Number.isInteger(g.columns)&&Number.isInteger(g.rows)&&g.columns>=1&&g.columns<=24&&g.rows>=1&&g.rows<=24;}
function activeGrid(){return reportGrid(state.template?.grid||state.policies.find(p=>p.id===state.activeReportId)?.grid);}
// layoutPlan 见共享 paper-render.js
function gridPreview(g){
 if(!validGrid(g))return '<div class="grid-preview-empty">请填写 1–24 的整数行列数</div>';
 const sections=state.template?.sections||[],plan=layoutPlan(sections,g);
 return `<div class="grid-preview-label"><strong>${g.columns} 列 × ${g.rows} 行</strong><span>共 ${g.columns*g.rows} 格</span></div>
 <div class="grid-preview-board" role="img" aria-label="${g.columns}列${g.rows}行网格，${sections.length}个组件" style="--grid-cols:${g.columns};--grid-rows:${g.rows}">
 ${Array.from({length:g.columns*g.rows},(_,i)=>`<span class="grid-cell" style="grid-column:${i%g.columns+1};grid-row:${Math.floor(i/g.columns)+1}"></span>`).join('')}
 ${sections.filter(c=>plan.positions[c.id]).map((c,i)=>{const l=plan.positions[c.id];return `<div class="grid-component" data-component="${esc(c.id)}" style="grid-column:${l.x+1}/span ${l.w};grid-row:${l.y+1}/span ${l.h};--outline-color:${['#79a0ff','#44d59a','#ffc46b','#baa0ff'][i%4]}" title="${esc(c.title)}：第${l.x+1}列、第${l.y+1}行，跨${l.w}列×${l.h}行"><b>${esc(c.title)}</b><small>${l.w}×${l.h}</small></div>`;}).join('')}</div>
 ${sections.length?'':'<p class="grid-empty-note">暂无组件，仅预览网格</p>'}
 ${plan.overflow.length?'<p class="form-error">当前网格无法容纳全部组件，请增加行列数。</p>':''}`;
}
function gridConfig(value){
 const g=reportGrid(value);
 return `<form id="grid-form"><div class="report-grid-config"><div class="grid-settings"><fieldset class="grid-choices"><legend>网格规格（宽 × 高）</legend>
 ${[...Object.keys(GRID_PRESETS),'custom'].map(p=>`<label class="grid-option"><input type="radio" name="gridPreset" value="${p}" ${g.preset===p?'checked':''}><span>${p==='custom'?'自定义':p.replace('x',' × ')}</span></label>`).join('')}
 </fieldset><div class="grid-custom form-grid">
 <label class="field"><span>宽 · 列数</span><input type="number" name="gridColumns" min="1" max="24" step="1" value="${esc(g.preset==='custom'?g.columns:4)}" ${g.preset==='custom'?'required':'disabled'}></label>
 <label class="field"><span>高 · 行数</span><input type="number" name="gridRows" min="1" max="24" step="1" value="${esc(g.preset==='custom'?g.rows:3)}" ${g.preset==='custom'?'required':'disabled'}></label>
 </div><small>自定义行列数均为 1–24 的整数</small></div>
 <figure class="grid-preview"><figcaption>网格与组件占位预览</figcaption><div id="grid-preview-content" aria-live="polite">${gridPreview(g)}</div></figure></div></form>`;
}
function readFormGrid(form){
 const preset=form.elements.gridPreset.value;
 return preset==='custom'?{preset,columns:Number(form.elements.gridColumns.value),rows:Number(form.elements.gridRows.value)}:reportGrid({preset});
}
function updateGridPreview(){
 const f=$('#grid-form');if(!f)return;
 const custom=f.elements.gridPreset.value==='custom';
 for(const name of ['gridColumns','gridRows']){f.elements[name].disabled=!custom;f.elements[name].required=custom;}
 const g=readFormGrid(f);$('#grid-preview-content').innerHTML=gridPreview(g);
 $('[data-action="grid-apply"]').disabled=!validGrid(g)||layoutPlan(state.template?.sections||[],g).overflow.length>0;
}
function openGrid(){
 modal('报表网格配置',gridConfig(activeGrid()),btn('取消','close')+btn('应用网格','grid-apply','check',true));
 $('.modal').classList.add('grid-dialog');updateGridPreview();
}
function applyGrid(){
 const form=$('#grid-form');if(!form||!form.reportValidity()||state.confirmed)return;
 const g=readFormGrid(form);if(!validGrid(g))return;
 const plan=layoutPlan(state.template?.sections||[],g);if(plan.overflow.length)return;
 if(state.template){const t=clone(state.template);t.grid=g;t.sections.forEach(c=>c.layout=plan.positions[c.id]);commit(t,'调整报表网格 '+g.columns+'×'+g.rows);}
 const record=state.policies.find(p=>p.id===state.activeReportId);if(record)record.grid=g;
 save();close();render();toast('报表网格已更新');
}

function policyForm(){
 const d=policyDraft||{}, options=(items,value)=>items.map(x=>`<option ${value===x?'selected':''}>${esc(x)}</option>`).join('');
 return `<form id="policy-form" class="policy-editor" aria-labelledby="edit-heading">
 <div class="toolbar"><div><h2 id="edit-heading" tabindex="-1">${d.id?'编辑报表设计':'新建报表设计'}</h2><p class="sub editor-subtitle">${esc(d.name||'未命名报表')}</p></div>${btn('返回列表','form-cancel','arrow-left')}</div>
 <section class="editor-section" aria-labelledby="basic-heading"><h3 id="basic-heading">基本信息</h3><div class="form-grid">
 <label class="field"><span>报表名称 *</span><input name="name" required maxlength="60" value="${esc(d.name||'')}" placeholder="例如：机房能耗日报"></label>
 <label class="field"><span>报表编码 *</span><input name="code" required pattern="[A-Za-z0-9_-]+" value="${esc(d.code||d.id||'')}" placeholder="energy_daily"></label>
 <label class="field span2"><span>描述</span><textarea name="description" rows="3">${esc(d.description||'')}</textarea></label></div></section>
 <section class="editor-section" aria-labelledby="time-heading"><h3 id="time-heading">触发与时间</h3><div class="form-grid">
 <label class="field"><span>触发方式</span><select name="mode">${options(['定时','手动','事件（后续阶段）'],d.mode||'定时')}</select></label>
 <label class="field"><span>调度时间</span><input type="time" name="time" value="${esc(d.time||'08:00')}"></label>
 <label class="field"><span>时区</span><select name="timezone"><option>Asia/Shanghai</option></select></label></div></section>
 <section class="editor-section" aria-labelledby="execution-heading"><h3 id="execution-heading">条件与执行</h3><div class="form-grid">
 <label class="field"><span>原始数据过滤</span><select name="quality">${options(['仅有效采样','全部采样'],d.quality||'仅有效采样')}</select></label>
 <label class="field"><span>执行控制</span><select name="timeout">${options(['30分钟 / 最多重试2次','60分钟 / 最多重试3次'],d.timeout||'30分钟 / 最多重试2次')}</select></label></div>
 <div class="notice">执行参数仅保留为报表草稿，模板预览不进行取数或计算。</div></section>
 <div id="form-error" class="form-error" role="alert"></div><div class="editor-actions row end">${btn('取消','form-cancel')}${btn('保存报表','form-save','save',true)}</div>
 </form>`;
}
function editorDraft(record){
 return record?{...withoutGlobalScope(record),code:record.code||record.id,mode:record.mode||(record.trigger==='手动'?'手动':'定时'),time:record.time||record.trigger.match(/\d{2}:\d{2}/)?.[0]||'08:00'}:{};
}
function openPolicyEditor(record){
 const route=record?'form/'+encodeURIComponent(record.id):'form';
 policyDraft=editorDraft(record);policyDraftRoute=route;navigate(route);
 $('#edit-heading').focus({preventScroll:true});
}
function template(title='机房能耗日报'){return {title,accent:'#4272ff',sections:[{id:'summary',title:'能耗概览',type:'metrics'},{id:'trend',title:'分时能耗趋势',type:'line'},{id:'ranking',title:'设备能耗排名',type:'table'},{id:'anomaly',title:'异常设备',type:'text'}]};}
function commit(t,summary){t=clone(t);t.grid=reportGrid(t.grid||activeGrid());const plan=layoutPlan(t.sections,t.grid);t.sections.forEach(c=>{if(plan.positions[c.id])c.layout=plan.positions[c.id];else delete c.layout;});state.template=t;state.version++;state.versions.push({version:state.version,template:clone(t),summary,time:new Date().toLocaleTimeString('zh-CN',{hour12:false})});state.confirmed=false;save();
 if(state.activeReportId&&state.serverReportIds&&state.serverReportIds.has(state.activeReportId)){
  enqueueReportSave(state.activeReportId,t,state.version-1,summary).catch(err=>{
   // A5（20261217）：服务端清理清单已弹窗展示（确认/取消）——不是保存失败 toast，
   // 等待用户确认后按精确计划重发；取消则保留本地编辑现场。
   if(err.code==='BINDING_CLEANUP_REQUIRED'||err.code==='CLEANUP_PENDING')return;
   toast('服务端保存失败：'+err.message+(err.traceId?('（trace '+err.traceId+'）'):''));
  });
 }}
function message(text,meta='',role='agent'){state.messages.push({role,text,meta});save();}
function paper(t=state.template,interactive=true){const g=reportGrid(t?.grid||activeGrid()),plan=layoutPlan(t?.sections||[],g);if(!t)return `<div class="paper" style="${reportBackgroundStyle(t)}" data-background-type="${esc(getReportBackground(t).type)}">${renderReportBackground(t)}${renderReportHeading(null,interactive)}${interactive?'<div class="empty-report-actions">'+btn('生成能耗日报示例','generate','sparkles',true)+'</div>':''}<div class="report-component-grid" style="--report-cols:${g.columns};--report-rows:${g.rows}">${interactive?canvasCells(g):''}</div></div>`;if(!interactive)return renderPaperStatic(t,g,plan);return `<div class="paper" style="--paper-accent:${t.accent};${reportBackgroundStyle(t)}" data-background-type="${esc(getReportBackground(t).type)}">${renderReportBackground(t)}${getReportHeading(t).position==='top'?renderReportHeading(t,interactive):''}<div class="report-component-grid" style="--report-cols:${g.columns};--report-rows:${g.rows}">${interactive?canvasCells(g,plan.positions):''}${t.sections.map(s=>`<div class="paper-component ${selected===s.id&&interactive?'selected':''}" data-show-frame="${s.showFrame!==false}" style="${plan.positions[s.id]?`grid-column:${plan.positions[s.id].x+1}/span ${plan.positions[s.id].w};grid-row:${plan.positions[s.id].y+1}/span ${plan.positions[s.id].h}`:'grid-column:1/-1'}" ${interactive?`data-select="${s.id}" tabindex="${document.body.classList.contains('canvas-full')?-1:0}" role="button" aria-label="选择${esc(s.title)}"`:''}>${renderComponentBackground(s)}<div class="component-content">${selected===s.id&&interactive?'<span class="selected-tag">已选中</span>':''}${s.showTitle===false?'':`<div class="section-title">${esc(s.title)}</div>`}${componentExample(s)}</div>${interactive?resizeHandles(s.id):''}</div>`).join('')}</div>${getReportHeading(t).position==='bottom'?renderReportHeading(t,interactive):''}<div class="report-foot">Eaas · 报表模板 &nbsp; | &nbsp; ${reportBindingLabel(t)}${reportSupplyLabel(t)}</div></div>`;}
function drawCharts(){drawComponentCharts();}
function design(){const t=state.template;return `<div class="workbar"><div class="row">${btn('返回列表','policy','arrow-left')}${btn('返回详情','design-details','file-text',false,!state.activeReportId?'disabled':'')}<h2>${esc(t?.title||state.policies.find(p=>p.id===state.activeReportId)?.name||'新建报表模板')}</h2>${tag('v'+state.version)}${tag(state.confirmed?'预览已确认':t?'草稿':'空白模板',state.confirmed?'green':'')}</div><div class="row">${btn('网格','grid-open','grid-3x3',false,state.confirmed?'disabled':'')}${btn('背景设置','report-background','palette',false,state.confirmed||busy?'disabled':'')}<button class="icon" data-action="undo" title="撤销最近修改" ${state.version<2||state.confirmed?'disabled':''}>${ico('undo-2')}</button><button class="icon" data-action="history" title="版本历史">${ico('history')}</button><button class="icon" data-action="fullscreen" title="全屏画布" aria-label="全屏画布">${ico('maximize')}</button>${btn('保存','save','save',false,!t?'disabled':'')}${btn('确认模板','confirm','check',true,!t||state.confirmed?'disabled':'')}</div></div><div class="workspace"><aside class="component-rail"><div class="rail-heading">报表组件</div><div class="component-list" aria-label="报表组件列表">${getReportHeading(t).position==='top'?reportHeadingEntry(t):''}${(t?.sections||[]).map(s=>`<div class="component-entry ${selected===s.id?'active':''}"><button type="button" class="component-choice" data-select="${esc(s.id)}" aria-pressed="${selected===s.id}" title="${esc(s.title)}"><span>${esc(s.title)}</span></button><button type="button" class="component-delete icon" data-action="remove" data-id="${esc(s.id)}" aria-label="删除${esc(s.title)}" title="删除组件" ${state.confirmed||busy?'disabled':''}>${ico('trash-2')}</button></div>`).join('')||'<small class="component-list-empty">暂无正文组件</small>'}${getReportHeading(t).position==='bottom'?reportHeadingEntry(t):''}</div><div class="rail-heading">当前阶段</div><small>模板设计与预览<br>${reportBindingLabel(t)}</small></aside><section class="preview-host"><button type="button" class="canvas-exit icon" data-action="fullscreen" title="退出全屏" aria-label="退出画布全屏">${ico('minimize')}</button><div class="preview-caption"><span>模板预览 · ${activeGrid().columns}列 × ${activeGrid().rows}行</span><span>100% &nbsp; · &nbsp; 适应画布</span></div>${paper()}<div id="canvas-resize-status" class="canvas-resize-status" aria-live="polite"></div></section>${renderWorkspaceSplitter("sidebar")}<aside class="design-inspector" id="design-inspector"><section class="component-properties" id="design-properties">${componentInspector()}</section>${renderWorkspaceSplitter("configuration")}<section class="chat-panel">${reportAssistantMarkup()}</section></aside></div><div class="work-footer"><span><span class="live-dot"></span> ${state.confirmed?'模板预览阶段已完成':busy?'正在更新预览':t?'等待你的反馈':'等待设计需求'} · ${STEPS[step]}</span><div class="row">${state.confirmed?btn('另开草稿继续修改','reopen','pencil'):''}${btn('查看作业流','flow','git-branch')}${btn('重置演示','reset-demo','rotate-ccw')}</div></div>`;}
function properties(){if(selected===REPORT_HEADING_ID)return reportHeadingProperties();let s=state.template.sections.find(x=>x.id===selected);if(!s)return '';return `<form id="property-form" class="property-strip"><label>标题 <input id="component-title" value="${esc(s.title)}" ${state.confirmed?'disabled':''}></label><label>展示内容<select id="component-type" aria-label="组件类型" ${state.confirmed?'disabled':''}>${componentTypeOptions(s.type)}</select><small class="custom-type-note" ${s.type==='custom'?'':'hidden'}>多元自定义</small></label><div class="component-visibility-options"><label class="component-title-visibility"><input id="component-show-title" type="checkbox" ${s.showTitle!==false?'checked':''} ${state.confirmed||busy?'disabled':''}>显示标题</label><label class="component-frame-visibility"><input id="component-show-frame" type="checkbox" ${s.showFrame!==false?'checked':''} ${state.confirmed||busy?'disabled':''}>显示底框</label></div><div class="row"><button class="btn small primary" ${state.confirmed?'disabled':''}>应用</button><button type="button" class="btn small" data-action="component-background" ${state.confirmed||busy?'disabled':''}>${ico('image')}背景图片</button><button type="button" class="btn small" data-action="component-code" ${state.confirmed||busy?'disabled':''}>${ico('code-xml')}代码编辑</button>${imageComponentTargets(s).length?`<button type="button" class="btn small" data-action="image-editor" ${state.confirmed||busy?'disabled':''}>${ico('image')}图片配置</button>`:''}${s.type==='text'?`<button type="button" class="btn small" data-action="text-editor" ${state.confirmed||busy?'disabled':''}>${ico('type')}文本编辑</button>`:''}${['metrics','table'].includes(s.type)?`<button type="button" class="btn small" data-action="data-editor" ${state.confirmed||busy?'disabled':''}>${ico(s.type==='metrics'?'square-activity':'table-2')}${s.type==='metrics'?'指标配置':'表格配置'}</button>`:''}</div></form>`;}
function releases(){return publicationList();}
function runs(){return `${exampleNotice()}<div class="toolbar"><h2>执行记录</h2>${btn('运行参数示意','run-params','play')}</div>${dataTable(['运行ID','报表名称','发布号','触发来源','统计窗口','状态','耗时','操作'],[...publicationRunRows(),['RUN-24031','机房能耗日报','R-008','定时','11-28 全天',tag('成功','green'),'82s','<button class="text-btn" data-action="result">查看结果</button>'],['RUN-24030','机房能耗日报','R-008','手动','最近7天',tag('失败','red'),'31s','<button class="text-btn" data-action="run-detail">详情</button>'],['RUN-24029','设备异常周报','R-006','事件','事件上下文',tag('跳过','amber'),'1s','<button class="text-btn" data-action="run-detail">查看原因</button>']])}${pager(3+(state.publicationRuns?.length||0))}`;}
function runDetail(){return `${exampleNotice()}<div class="toolbar"><div class="row"><h2>RUN-24030</h2>${tag('失败','red')}</div>${btn('返回记录','runs','arrow-left')}</div><section class="panel"><h3>机房能耗日报</h3><div class="form-grid"><div class="kv"><span>发布版本</span><b>R-008</b></div><div class="kv"><span>触发方式</span><b>手动</b></div><div class="kv"><span>统计范围</span><b>A机房 / 26台设备</b></div><div class="kv"><span>执行耗时</span><b>31秒</b></div></div><div class="path-steps"><span>上下文 ✓</span><span style="color:var(--red)">数据获取 ×</span><span>指标计算 --</span><span>报表渲染 --</span><span>归档 --</span></div></section><section class="section"><h3 style="margin-bottom:15px">节点日志</h3>${dataTable(['节点','状态','记录数','耗时','说明'],[['resolve_context',tag('成功','green'),'26','0.4s','权限交集 26/30'],['energy_history',tag('失败','red'),'12,000','30.6s','第3页请求失败，未产出完整结果'],['render_layout',tag('未执行'),'--','--','等待上游完成']])}</section>`;}
function result(){return `${exampleNotice()}<div class="toolbar"><h2>报表结果示意</h2>${btn('返回记录','runs','arrow-left')}</div><div class="report-result">${paper(template(),false)}</div>`;}
function catalog(){return renderDataCatalog();}
function metrics(){return `${exampleNotice()}<div class="toolbar"><h2>指标口径管理</h2>${tag('公共指标')}</div>${dataTable(['指标名称','编码','单位','聚合方式','版本','状态','操作'],[['总耗电量','total_energy','kWh','SUM','v3',tag('启用','green'),'<button class="text-btn" data-action="metric-detail">详情</button>'],['设备在线率','device_online_rate','%','加权比率','v2',tag('启用','green'),'<button class="text-btn" data-action="metric-detail">详情</button>'],['单位运行耗电','energy_per_hour','kWh/h','受限公式','v1',tag('草稿','amber'),'<button class="text-btn" data-action="metric-detail">详情</button>']])}${pager(3)}`;}
function render(){if(page==='release'){page='policy';location.replace('#policy');}if(page!=='design')setCanvasFullscreen(false);document.body.classList.toggle('design-view',page==='design');cancelComponentResize();const preview=$('.preview-host'),previewScroll=preview?{top:preview.scrollTop,left:preview.scrollLeft}:null;const formPage=page==='form'||page.startsWith('form/');if(formPage&&policyDraftRoute!==page){const id=page.startsWith('form/')?decodeURIComponent(page.slice(5)):null;const record=id?state.policies.find(x=>x.id===id):null;if(id&&!record){navigate('policy');toast('报表不存在，请从列表选择');return;}policyDraft=editorDraft(record);policyDraftRoute=page;}let navPage=formPage||page==='design'?'policy':['run-detail','result'].includes(page)?'runs':page;$('#nav').innerHTML=NAV.map(([id,n,i])=>`<button class="nav-item ${navPage===id?'active':''}" data-nav="${id}" ${navPage===id?'aria-current="page"':''}>${ico(i)}<span>${n}</span></button>`).join('');let title=NAV.find(x=>x[0]===navPage)?.[1]||'智能报表';$('#page-title').textContent=formPage?(policyDraft.id?'编辑报表设计':'新建报表设计'):title;$('#crumb').textContent=page==='design'?title+' / 模板设计':formPage?title+' / '+(policyDraft.id?'编辑':'新建'):title;const views={overview,policy,design,release:releases,runs,catalog,metrics,form:policyForm,'run-detail':runDetail,result};disposeReportCharts();$('#content').innerHTML=(views[formPage?'form':page]||overview)();icons();drawCharts();if(previewScroll&&page==='design'){const host=$('.preview-host');if(host){host.scrollTop=previewScroll.top;host.scrollLeft=previewScroll.left;}}let m=$('.chat-messages');if(m)m.scrollTop=ensureReportAssistant()[activeAssistantMode()].scrollTop||0;}
async function beginNew(){cancelReportAssistantRequests();sessionEpoch++;busy=false;
 try{
  const created=await createServerReport('未命名报表',{title:'未命名报表',accent:'#4272ff',grid:{preset:'4x3',columns:4,rows:3},sections:[]});
  state.activeReportId=created.reportId;
  state.serverReportIds.add(created.reportId);
  state.template=clone({title:'未命名报表',accent:'#4272ff',grid:{preset:'4x3',columns:4,rows:3},sections:[]});
  state.version=1;state.versions=[{version:1,template:clone(state.template),summary:'初始版本',time:new Date().toLocaleTimeString('zh-CN',{hour12:false})}];
  state.confirmed=false;selected='';state.messages=fresh().messages;resetReportAssistant();step=0;save();navigate('design');render();refreshModeInfo();
 }catch(err){toast('创建报表失败：'+err.message);}}
function loadDemo(id){
 const record=state.policies.find(p=>p.id===id);
 if(!record){toast('报表不存在，请从列表选择');return;}
 if(state.serverReportIds&&state.serverReportIds.has(id)&&!localServerId(id)){openServerReport(id);return;}
 if(localServerId(id)){openServerReport(localServerId(id));return;}
 // 本地演示/旧设计：先同步建立本地活动现场与新的页面代次（§3.3 顺序整理），
 // 再启动该来源的异步准备；准备完成时若页面代次已变化，仅缓存映射、不抢回页面。
 let localEpoch=null;
 if(state.activeReportId!==id){
  rememberAssistantUI();cancelReportAssistantRequests();save();sessionEpoch++;busy=false;selected='';
  const legacy=!state.activeReportId&&id===state.policies[0]?.id?clone({template:state.template,versions:state.versions,confirmed:state.confirmed,version:state.version,messages:state.messages,assistant:state.assistant,designStep:step}):null;
  const draft=state.designs?.[id]||legacy||{template:null,versions:[],confirmed:false,version:0,messages:fresh().messages,designStep:0};
  Object.assign(state,clone(draft),{activeReportId:id,assistant:draft.assistant?clone(draft.assistant):undefined});step=draft.designStep??0;restoreReportAssistant();
 }
 localEpoch=sessionEpoch;
 policyDraft=null;policyDraftRoute=null;save();document.body.classList.remove('canvas-full');navigate('design');
 // 第一次进入可编辑设计即导入当前完整定义（R1.1）；绑定经 prepare 复用入口完成。
 (async()=>{
  const sid=await ensureServerReportFor(id);
  if(!sid)return;
  if(sessionEpoch!==localEpoch)return; // S6：等待期间已切走，只缓存映射、不抢回页面
  const prepared=await prepareReportForAssistant(id,{epoch:localEpoch});
  if(!prepared.ok||prepared.reason==='page-left')return;
  if(sessionEpoch!==localEpoch)return;
  await openServerReport(prepared.reportId,{keepLocalBackup:true});
 })();
}
function history(){modal('模板版本历史',state.versions.length?state.versions.slice().reverse().map(v=>`<div class="version-row"><div><b>v${v.version} ${v.version===state.version?'· 当前版本':''}</b><small>${esc(v.summary)} · ${v.time}</small></div>${btn('恢复为新版本','restore','rotate-ccw',false,`data-version="${v.version}" ${state.confirmed||!v.template?'disabled':''}`)}</div>`).join(''):'尚未生成模板版本。');}
async function send(text){return sendReportAssistant(text);}
function confirmTemplate(){
 if(!state.template)return;
 modal('确认模板预览',`<p>确认当前模板后，将锁定此版本并结束本次设计会话。</p><div class="kv"><span>模板名称</span><b>${esc(state.template.title)}</b></div><div class="kv"><span>确认版本</span><b>v${state.version}</b></div><div class="kv"><span>章节数量</span><b>${state.template.sections.length}</b></div><div class="notice" style="margin-top:15px">模板尚未绑定数据。确认仅完成模板预览阶段。</div>`,btn('继续修改','close')+btn('确认并锁定','lock','check',true));
 confirmDialogCtx={reportId:state.activeReportId,seenTemplate:clone(state.template),page,modalEpoch};
}
function normalizedTemplateContent(template){
 const snapshot={template:template==null?null:clone(template)};
 normalizeComponentConfigs(snapshot);
 // 对象键顺序与内容无关，数组顺序保留布局和组件关系。
 return JSON.stringify(snapshot.template,(_key,value)=>{
  if(!value||typeof value!=='object'||Array.isArray(value))return value;
  return Object.fromEntries(Object.keys(value).sort().map(key=>[key,value[key]]));
 });
}
document.addEventListener('click',e=>{if(e.target.closest('[data-resize]')){e.preventDefault();return;}let n=e.target.closest('[data-nav],[data-action],[data-select]');if(!n||n.disabled)return;if(!n.closest('#overlay'))priorFocus=n;if(n.dataset.nav){navigate(n.dataset.nav);return;}if(n.dataset.select){if(document.body.classList.contains('canvas-full'))return;const fromList=!!n.closest('.component-list');selectReportComponent(n.dataset.select);if(fromList){document.querySelector(`.component-list [data-select="${CSS.escape(selected)}"]`)?.focus({preventScroll:true});document.querySelector(`.preview-host [data-select="${CSS.escape(selected)}"]`)?.scrollIntoView({block:'nearest',inline:'nearest',behavior:'smooth'});}return;}let a=n.dataset.action;if(a==='close'){close();return;}if(['policy','design','runs','catalog','metrics','release','overview','result','run-detail'].includes(a)){navigate(a);return;}switch(a){case'data-editor':openDataEditor();break;case'data-editor-save':saveDataEditor();break;case'data-entry-add':editDataEntry('add',n);break;case'data-entry-delete':editDataEntry('delete',n);break;case'data-entry-up':editDataEntry('up',n);break;case'data-entry-down':editDataEntry('down',n);break;case'data-row-add':editDataRows('add',n);break;case'data-row-delete':editDataRows('delete',n);break;case'data-row-next':editDataRows('next',n);break;case'data-row-prev':editDataRows('prev',n);break;case'data-tab':if(dataEditorDraft){dataEditorDraft.tab=n.dataset.dataTab;renderDataEditorList();}break;case'text-editor':openTextEditor();break;case'text-editor-save':saveTextEditor();break;case'text-block-add':editTextBlock('add',n);break;case'text-block-delete':editTextBlock('delete',n);break;case'text-block-up':editTextBlock('up',n);break;case'text-block-down':editTextBlock('down',n);break;case'component-code':openComponentCodeEditor();break;case'component-code-format':formatComponentCode();break;case'component-code-save':saveComponentCode();break;case'component-add':openCellComponent(Number(n.dataset.x),Number(n.dataset.y));break;case'component-create':$('#new-component-form')?.requestSubmit();break;case'new':if(state.template)modal('创建空白模板','当前草稿将由新的空白会话替代。可先保存模板文件保留当前版本。',btn('取消','close')+btn('创建空白模板','new-confirm','plus',true));else beginNew();break;case'new-confirm':close();beginNew();break;case'grid-open':openGrid();break;case'grid-apply':applyGrid();break;case'demo':loadDemo(n.dataset.id);break;case'save-design-yes':{const id=n.dataset.id;close();loadDemo(id);}break;case'save-design-no':close();navigate('policy');break;case'design-details':{const record=state.policies.find(p=>p.id===state.activeReportId);if(record){save();setCanvasFullscreen(false);openPolicyEditor(record);}else toast('报表不存在，请返回列表');}break;case'generate':generateReportExample();break;case'prompt':send(n.dataset.prompt);break;case'save':save();download();break;case'history':history();break;case'restore':{let v=state.versions.find(v=>v.version===Number(n.dataset.version));if(v&&v.template){commit(v.template,'恢复历史版本 v'+v.version);message('已恢复 v'+v.version+' 的内容，生成新的 v'+state.version+'。','版本恢复');close();render();toast('历史内容已恢复为新版本');}else toast('该版本的本地快照不可用，暂不支持恢复');}break;case'undo':{let prev=state.versions[state.versions.length-2];if(prev&&prev.template){commit(prev.template,'撤销最近修改');render();}}break;case'confirm':confirmTemplate();break;case'lock':state.confirmed=true;message('模板预览已确认，当前版本 v'+state.version+' 已锁定。数据绑定在后续阶段处理。','模板设计阶段完成');save();close();render();break;case'reopen':state.confirmed=false;message('已基于确认版本开启新的编辑草稿。','恢复模板设计');save();render();break;case'fullscreen':setCanvasFullscreen(!document.body.classList.contains('canvas-full'));break;case'color':if(state.template&&!state.confirmed){let t=clone(state.template);t.accent=n.dataset.color;commit(t,'调整报表主题颜色');render();}break;case'add':{if(!state.template){toast('请先描述报表需求生成模板');break;}let t=clone(state.template),id='custom-'+Date.now();t.sections.push({id,title:({metrics:'指标概览',line:'趋势分析',bar:'分类对比',table:'数据明细',text:'补充说明'})[n.dataset.type],type:n.dataset.type});commit(t,'新增展示组件');selected=id;render();}break;case'remove':{if(state.confirmed||busy)break;const c=state.template?.sections.find(x=>x.id===(n.dataset.id||selected));if(c)modal('删除报表组件',`<p>确定删除组件“${esc(c.title)}”吗？</p><p class="sub" style="margin-top:10px">删除后将从画布和组件列表移除，可通过版本历史恢复。</p>`,btn('取消','close')+btn('确认删除','delete-component','trash-2',true,`data-id="${esc(c.id)}"`));}break;case'delete-component':{if(state.confirmed||busy)break;const id=n.dataset.id;if(!state.template?.sections.some(c=>c.id===id)){close();break;}const t=clone(state.template);t.sections=t.sections.filter(c=>c.id!==id);commit(t,'删除报表组件');if(selected===id)selected='';close();render();toast('组件已删除');}break;case'step':{let target=Number(n.dataset.step);modal('返回“'+STEPS[target]+'”步骤',`将当前设计位置切换为“${STEPS[target]}”。当前预览保留，你可以继续输入修改要求。`,btn('取消','close')+btn('返回该步骤','step-go','arrow-left',true,`data-step="${target}"`));}break;case'step-go':step=Number(n.dataset.step);close();message('已返回“'+STEPS[step]+'”步骤。请告诉我你希望调整的内容。','设计步骤已切换');render();break;case'flow':modal('模板设计作业流',`<div class="path-steps"><span>空白模板</span><span>用户输入</span><span>意图识别</span><span>生成模板</span><span>预览反馈</span></div><p>普通聊天：回复后返回当前等待位置，版本不变。</p><p>设计反馈：继续下一步骤 / 当前调整 / 历史回退 / 确认结束。</p><p style="margin-top:15px" class="sub">当前：${busy?'处理输入':state.confirmed?'STAGE_COMPLETED':'WAITING_FEEDBACK'}<br>版本：v${state.version} · 步骤：${STEPS[step]}</p>`);break;case'reset-demo':modal('重置模板演示','将清除当前模板、版本和对话，重新从空白模板开始。',btn('取消','close')+btn('重置','reset-confirm','rotate-ccw',true));break;case'reset-confirm':close();beginNew();break;case'create-policy':openPolicyEditor();break;case'edit-policy':openPolicyEditor(state.policies.find(x=>x.id===n.dataset.id));break;case'form-cancel':policyDraft=null;policyDraftRoute=null;navigate('policy');break;case'form-save':break;case'toggle-policy':{let p=state.policies.find(x=>x.id===n.dataset.id);modal('策略状态示意',`“${esc(p.name)}”当前为${p.status}。该页面只演示管理交互，不注册真实调度任务。`,btn('取消','close')+btn(p.status==='启用'?'停用':'启用','toggle-confirm','check',true,`data-id="${p.id}"`));}break;case'toggle-confirm':{let p=state.policies.find(x=>x.id===n.dataset.id);p.status=p.status==='启用'?'停用':'启用';save();close();render();}break;case'reset':filter='';statusFilter='';render();break;case'query':break;case'release-detail':modal('发布组合 · R-008','<div class="kv"><span>报表名称</span><b>机房能耗日报</b></div><div class="kv"><span>策略 / 定义</span><b>v3 / v5</b></div><div class="kv"><span>上一发布</span><b>R-007 · v2 / v4</b></div><p class="notice">变更示意：新增异常列表，调整趋势图。此页面不执行实际发布。</p>');break;case'metric-detail':modal('指标口径示意','<div class="kv"><span>名称</span><b>单位运行耗电量</b></div><div class="kv"><span>表达式</span><b>total_energy / runtime_hours</b></div><div class="kv"><span>零值处理</span><b>运行时长为0时返回null</b></div><div class="notice">模板设计阶段不执行计算或指标绑定。</div>');break;case'cleanup-confirm':{const p=pendingCleanupSave;pendingCleanupSave=null;if(!p||!p.reportId){close();break;}
 enqueueReportSave(p.reportId,p.template,p.baseVersion,p.summary,
  {confirmed:true,actor:'tester',baseRevision:p.plan.baseRevision,candidateHash:p.plan.candidateHash})
  .then(()=>{close();toast('已按确认清单清理绑定并保存');})
  .catch(err=>{toast('清理保存失败：'+err.message);});
 break;}
case'cleanup-cancel':{pendingCleanupSave=null;close();toast('已保留编辑现场，绑定未清理');break;}
case'run-params':modal('手动运行参数示意','<label class="field"><span>发布版本</span><select><option>R-008 · 机房能耗日报</option></select></label><label class="field" style="margin-top:15px"><span>时间窗口</span><select><option>最近7天</option><option>前一自然日</option></select></label><p class="sub" style="margin-top:15px">此处仅预览参数，不创建实际执行任务。</p>');break;}});
function collectForm(){const f=$('#policy-form');if(f&&policyDraft)Object.assign(policyDraft,Object.fromEntries(new FormData(f)));}
function persistPolicy(){
 collectForm();
 if(!policyDraft?.name?.trim()||!policyDraft.code?.trim()){$('#form-error').textContent='请填写报表名称和编码';return;}
 if(state.policies.some(x=>x.id!==policyDraft.id&&(x.code||x.id)===policyDraft.code.trim())){$('#form-error').textContent='报表编码已存在';return;}
 const i=state.policies.findIndex(x=>x.id===policyDraft.id),old=i>=0?state.policies[i]:{};
 const p={...withoutGlobalScope(old),...withoutGlobalScope(policyDraft),id:old.id||policyDraft.code.trim(),code:policyDraft.code.trim(),name:policyDraft.name.trim(),trigger:policyDraft.mode==='手动'?'手动':policyDraft.mode==='事件（后续阶段）'?'事件（后续阶段）':old.trigger?.startsWith('每周')?old.trigger.replace(/\d{2}:\d{2}/,policyDraft.time||'08:00'):'每天 '+(policyDraft.time||'08:00'),version:old.version||'v1 / 草稿',status:old.status||'草稿',result:old.result||'--'};
 i<0?state.policies.push(p):state.policies.splice(i,1,p);policyDraft=null;policyDraftRoute=null;save();navigate('form/'+encodeURIComponent(p.id));modal('是否进入报表设计',`<p>报表“${esc(p.name)}”已保存。是否现在进入报表设计？</p>`,btn('否，返回列表','save-design-no')+btn('是，进入报表设计','save-design-yes','arrow-right',true,`data-id="${esc(p.id)}"`));
}
document.addEventListener('submit',e=>{e.preventDefault();if(e.target.id==='new-component-form'){createCellComponent(e.target);return;}if(e.target.id==='grid-form')applyGrid();if(e.target.id==='chat-form'){send($('#chat-input').value);}if(e.target.id==='query-form'){filter=$('#query').value;statusFilter=$('#status-query').value;render();}if(e.target.id==='property-form'){if(state.confirmed||busy)return;let title=$('#component-title').value.trim();if(!title){toast('组件标题不能为空');return;}let t=clone(state.template),s=t.sections.find(x=>x.id===selected);s.title=title.slice(0,60);s.showTitle=$('#component-show-title').checked;s.showFrame=$('#component-show-frame').checked;if(!validComponentType($('#component-type').value))return;changeComponentType(s,$('#component-type').value);commit(t,'修改组件属性');render();}if(e.target.id==='policy-form'){if(!e.target.reportValidity())return;persistPolicy();}});
document.addEventListener('input',e=>{if(e.target.matches('[name=gridColumns],[name=gridRows]'))updateGridPreview();});
document.addEventListener('change',e=>{if(e.target.matches('#component-type,#new-component-form [name=type]')){const note=e.target.closest('label').querySelector('.custom-type-note');if(note)note.hidden=e.target.value!=='custom';}if(e.target.matches('[name=gridPreset]'))updateGridPreview();});
document.addEventListener('keydown',e=>{if(e.key==='Escape'){if(document.body.classList.contains('canvas-full')){e.preventDefault();setCanvasFullscreen(false);return;}close();}if(e.target.id==='chat-input'&&e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();send(e.target.value);}if(e.key==='Tab'&&!$('#overlay').hidden){const els=[...$('#overlay').querySelectorAll('button,input,select,textarea,a[href]')].filter(x=>!x.disabled);if(e.shiftKey&&document.activeElement===els[0]){e.preventDefault();els.at(-1).focus();}else if(!e.shiftKey&&document.activeElement===els.at(-1)){e.preventDefault();els[0].focus();}}});
function download(){const blob=new Blob([JSON.stringify({kind:'TemplatePreview',version:state.version,confirmed:state.confirmed,definition:state.template},null,2)],{type:'application/json'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='报表模板-v'+state.version+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);toast('模板已保存，JSON 文件已导出');}
window.addEventListener('hashchange',()=>{let next=location.hash.slice(1);if(next!==page){page=next;render();}});window.addEventListener('resize',()=>{cancelComponentResize();drawCharts();});render();

// ---- R1：每份报表的人工保存队列 --------------------------------------------
// 同一报表按顺序提交服务端基线；发送/预览/应用前 await 等待待保存项。
// 保存回包只更新其原报表；基线冲突时停止该报表后续保存（R1.8）。
const pendingReportSaves=new Map();
// A5（20261217）：绑定清理确认上下文——服务端 422 清单 → 用户确认 → 精确计划重发。
let pendingCleanupSave=null;
const inFlightStateOps=new Map();   // W20：确认/解锁在途守卫（报表+动作），防双击与重复请求
let confirmDialogCtx=null;   // 三次复审 §3.1：确认弹窗上下文（用户看到的内容身份）   // W20：确认/解锁在途守卫（报表+动作），防双击与重复请求
// Server-backed actions must await authority instead of using the legacy optimistic switch.
document.addEventListener('click',async e=>{
 const n=e.target.closest('[data-action]');
 if(!n||n.disabled)return;
 const action=n.dataset.action;
 const cleanupAction=action==='cleanup-confirm'||action==='cleanup-cancel'||action==='cleanup-reopen-latest';
 const reportId=cleanupAction?(pendingCleanupSave?.reportId||n.dataset.report):state.activeReportId;
 if(!['cleanup-confirm','cleanup-cancel','cleanup-reopen-latest','restore','undo','save','lock','reopen'].includes(action)
    ||!reportId||!state.serverReportIds?.has(reportId))return;
 e.preventDefault();e.stopImmediatePropagation();
 if(cleanupAction&&pendingCleanupSave&&!pendingCleanupSave.stillOwns())return;
 if(action==='cleanup-cancel'){
  pendingCleanupSave=null;close();toast('已保留编辑现场，绑定未清理');return;
 }
 const p=cleanupAction?pendingCleanupSave:null;
 const actEpoch=sessionEpoch,actModal=modalEpoch,actPage=page;
 const pageOwns=()=>sessionEpoch===actEpoch&&state.activeReportId===reportId&&page===actPage;
 const ownsAction=()=>pageOwns()&&modalEpoch===actModal;
 if(action==='cleanup-confirm'&&!p)return;
 if(action==='cleanup-confirm'&&p.inFlight)return;
 n.disabled=true;
 try{
  if(action==='cleanup-reopen-latest'){
   // 第2关：内容修订已变化——载入最新版本让用户重新编辑（不自动合并、不换基线强写旧候选）。
   const target=n.dataset.report;
   const clickEpoch=sessionEpoch; // 第3关：等待期间页面切换则只收尾，不抢页面
   close();
   const fresh=await fetchReportState(target,{timeoutMs:5000});
   if(sessionEpoch!==clickEpoch)return;
   if(state.activeReportId===target){applyServerReportState(fresh);render();}
   else await openServerReport(target);
   toast('已载入最新版本 v'+fresh.version+'；请重新编辑并生成新的清理计划');
  }else if(action==='cleanup-confirm'){
   p.inFlight=true;
   await enqueueReportSave(p.reportId,p.template,p.baseVersion,p.summary,
    p.plan?{confirmed:true,actor:p.plan.actor,baseRevision:p.plan.baseRevision,
     rowVersion:p.plan.rowVersion,candidateHash:p.plan.candidateHash,planId:p.plan.planId}:null,
    {...p.options,stillOwns:p.stillOwns,fixedBaseline:true});
   if(p.stillOwns()){
    pendingCleanupSave=null;close();toast('已按确认清单清理绑定并保存');
   }
  }else if(action==='restore'||action==='undo'){
   const source=action==='restore'?Number(n.dataset.version):state.versions[state.versions.length-2]?.version;
   if(!source)throw new Error('没有可恢复的历史版本');
   const baseline=state.version;
   const history=await fetchReportVersion(reportId,source);
   if(!ownsAction())return;
   await enqueueReportSave(reportId,history.template,baseline,'恢复历史版本 v'+source,null,
    {restoreOfVersion:source,stillOwns:ownsAction,cleanupOwner:pageOwns,afterSuccess:server=>{
     close();message('已恢复 v'+source+' 的内容，生成 v'+server.version+'。','版本恢复');save();render();
    }});
  }else if(action==='lock'||action==='reopen'){
   // W20 复审补修（20261220）+ 三次复审（§3）：服务端报表确认锁定/另开草稿走
   // POST /smartReport/design/confirm|reopen。三次复审新增：弹窗上下文绑定
   // 用户看到的内容身份（另一端换内容即停）；已达目标读回同步；不确定类
   // （5xx/超时/解析失败/断网 TypeError）先读回，重试恰一次且须读回证明同
   // 基线；403/409/业务失败不重发；行版本禁 null/空串当 0；成功后用既有
   // applyServerReportState 同步模板/历史/队列/供数。纯本地报表不进本分支。
   const wantConfirmed=action==='lock';
   const opKey=reportId+':'+action;
   if(inFlightStateOps.get(opKey))return;   // 在途：同步阻止重复提交
   const dialog=wantConfirmed?confirmDialogCtx:null;
   const dialogHere=dialog&&dialog.reportId===reportId&&dialog.page===page&&dialog.modalEpoch===modalEpoch;
   const seenContent=normalizedTemplateContent(dialogHere?dialog.seenTemplate:state.template);
   inFlightStateOps.set(opKey,true);
   n.disabled=true;   // 同步禁用冲突操作：防双击/重复请求
   const stEpoch=sessionEpoch,stModal=modalEpoch,stPage=page;
   const stillHere=()=>sessionEpoch===stEpoch&&state.activeReportId===reportId&&page===stPage&&modalEpoch===stModal;
   try{
    // 与该报表保存队列串行：存在未完成保存/待清理确认/冲突时停止
    const pendingSave=await awaitPendingReportSave(reportId);
    if(pendingSave&&!pendingSave.ok)throw {code:'SAVE_PENDING',message:'存在未完成的保存或冲突，请先处理后'+(wantConfirmed?'再确认锁定':'再另开草稿')};
    if(!stillHere())return;
    // rowVersion 必须来自同一报表的权威读取（不能用 version/乐观值/常量/自行加一）
    const fresh=await fetchReportState(reportId,{timeoutMs:5000});
    if(!stillHere())return;
    if(!fresh||fresh.reportId!==reportId)throw {code:'STATE_MISMATCH',message:'读取到的不是当前报表，请刷新核对'};
    const freshContent=normalizedTemplateContent(fresh.template);
    if(Boolean(fresh.confirmed)!==wantConfirmed){
     // 三次复审 §3.1：内容身份核对——锁定须为弹窗展示的那份；另开草稿须与
     // 当前现场一致。内容相同的版本推进不算他人修改，可继续。
     if(wantConfirmed&&freshContent!==seenContent){
      throw {code:'DIALOG_STALE',message:'弹窗中的版本已更新（后台已是 v'+(Number(fresh.version)||'?')+'，内容不同），请核对新内容后重新确认'};
     }
     if(!wantConfirmed&&freshContent!==seenContent){
      throw {code:'SCENE_CHANGED',message:'后台内容与当前现场不一致，请核对后再另开草稿'};
     }
    }else{
     // 已达目标状态：读回同步（§3.2），不发 POST
     applyServerReportState(fresh);
     if(stillHere()){render();toast(wantConfirmed?'当前已是确认锁定状态（已同步后台）':'当前已是可编辑草稿（已同步后台）');}
     return;
    }
    const expectedRowVersion=Number(fresh.rowVersion);
    if(!Number.isInteger(expectedRowVersion)||expectedRowVersion<1)throw {code:'ROW_VERSION_MISSING',message:'后台未返回有效行版本，请刷新后重试'};
    const requestId=crypto.randomUUID();   // 动作唯一；同一次不确定重试复用原 ID 与载荷
    const send=()=>wantConfirmed?confirmReportDraft(reportId,expectedRowVersion,requestId):reopenReportDraft(reportId,expectedRowVersion,requestId);
    const uncertain=(e)=>!!e&&(e instanceof TypeError||e.name==='TypeError'
      ||e.code==='REQUEST_TIMEOUT'||e.code==='RESPONSE_INVALID'
      ||Number(e.status)>=500);
    const okFromReadback=(chk)=>({code:200,success:true,message:wantConfirmed?'已确认（读回核对）':'已解锁（读回核对）',
      data:{reportId,state:wantConfirmed?'CONFIRMED':'EDITABLE',rowVersion:Number(chk.rowVersion)}});
    let resp;
    try{
     resp=await send();
    }catch(err){
     if(!uncertain(err))throw err;   // 403/409/业务失败：不自动重发
     // 写入结果不确定：先按原报表权威读回核对，不当作写入失败直接回滚/盲发
     let check=null;
     try{check=await fetchReportState(reportId,{timeoutMs:5000});}catch{check=null;}
     if(!stillHere())return;
     if(check&&check.reportId===reportId&&Boolean(check.confirmed)===wantConfirmed){
      resp=okFromReadback(check);   // 已提交落库：同步
     }else if(check&&check.reportId===reportId&&Boolean(check.confirmed)===Boolean(fresh.confirmed)
        &&Number(check.rowVersion)===expectedRowVersion&&normalizedTemplateContent(check.template)===freshContent){
      // 读回明确证明仍在同一未提交基线：复用同一 requestId 与完全相同载荷重试一次
      try{
       resp=await send();
      }catch(err2){
       if(!uncertain(err2))throw err2;
       let final=null;
       try{final=await fetchReportState(reportId,{timeoutMs:5000});}catch{final=null;}
       if(!stillHere())return;
       if(final&&final.reportId===reportId&&Boolean(final.confirmed)===wantConfirmed){
        resp=okFromReadback(final);   // 第二次仍不确定：只核对结果
       }else{
        throw {code:'VERIFY_PENDING',message:'结果待核对：无法确认后台状态，请刷新核对后再试'};
       }
      }
     }else{
      // 读回失败、归属错误或版本漂移：提示结果待核对并停止（不重试）
      throw {code:'VERIFY_PENDING',message:'结果待核对：无法确认后台状态，请刷新核对后再试'};
     }
    }
    if(!stillHere())return;   // 迟到回包不得覆盖新现场
    // 成功响应校验：success、code、ID、目标状态和有效行版本（禁 null/空串当 0）
    if(!resp||resp.success!==true||resp.code!==200||!resp.data||resp.data.reportId!==reportId){
     throw {code:'STATE_FAILED',message:(resp&&resp.message)||'后台未确认本次状态变更'};
    }
    if(resp.data.state!==(wantConfirmed?'CONFIRMED':'EDITABLE'))throw {code:'STATE_INVALID',message:'状态回包缺少目标锁态'};
    const receiptRowVersion=Number(resp.data.rowVersion);
    if(resp.data.rowVersion===null||resp.data.rowVersion===''||!Number.isInteger(receiptRowVersion)||receiptRowVersion<1){
     throw {code:'ROW_VERSION_INVALID',message:'状态回包行版本无效，请刷新核对'};
    }
    // POST 成功后权威 GET：核对归属、内容版、锁态与回执行版本，再同步
    const after=await fetchReportState(reportId,{timeoutMs:5000});
    if(!stillHere())return;
    if(!after||after.reportId!==reportId||Boolean(after.confirmed)!==wantConfirmed){
     throw {code:'STATE_VERIFY_FAILED',message:'锁定状态与后台不一致，请刷新核对'};
    }
    if(normalizedTemplateContent(after.template)!==freshContent){
     throw {code:'STATE_VERIFY_FAILED',message:'后台内容版本与本次操作不一致，请刷新核对'};
    }
    if(Number(after.rowVersion)!==receiptRowVersion){
     throw {code:'STATE_VERIFY_FAILED',message:'行版本与回执不一致，请刷新核对'};
    }
    applyServerReportState(after);   // 既有同步机制：模板/历史/保存队列/供数一致
    if(wantConfirmed)message('模板预览已确认，当前版本 v'+state.version+' 已锁定。数据绑定在后续阶段处理。','模板设计阶段完成');
    else message('已基于确认版本开启新的编辑草稿。','恢复模板设计');
    save();close();render();
   }catch(err){
    // 403/409/业务失败/网络异常/错报表/待核对：不假成功、不盲重发、保留编辑现场
    if(stillHere())toast('操作失败：'+((err&&err.message)||err)+'；编辑现场已保留');
   }finally{
    inFlightStateOps.delete(opKey);
    n.disabled=false;   // 所有退出路径恢复按钮状态
   }
  }else{
   save();
   await enqueueReportSave(reportId,clone(state.template),state.version,'页面保存');
   if(ownsAction())toast('已保存到后台');
  }
 }catch(err){
  if(p&&p.stillOwns()&&['REPORT_REVISION_CONFLICT','VERSION_CONFLICT','REPORT_STATE_CONFLICT','BINDING_CLEANUP_STALE'].includes(err.code)){
   // 第2关（20261217 四项复审）：冲突先有界只读核对。基线/候选/计划在动作
   // 发起时固化，绝不静默换成 fresh 版本号——旧候选禁止配新基线提交。
   try{
    const fresh=await fetchReportState(p.reportId,{timeoutMs:5000});
    // 第3关：核对完成后再验归属——已不归属时只收尾原请求，不改当前页 UI。
    if(!p.stillOwns())throw err;
    if(fresh.version===p.baseVersion&&!fresh.confirmed){
     // 内容修订未变、只推进了 rowVersion：旧计划作废，须显式重新取计划（禁止自动确认）。
     p.plan=null;n.textContent='重新获取清理计划';
     $('#modal-body').innerHTML='<p class="binding-note">清理计划已过期（行版本已推进，内容修订未变）。请重新获取清理计划，查看最新影响清单后再确认。</p>';
     $('#modal-actions').innerHTML=btn('取消，保留现场','cleanup-cancel')+
      '<button type="button" class="btn primary" data-action="cleanup-confirm">重新获取清理计划</button>';
    }else{
     // 内容修订已变化（或已锁定）：保留本地候选与输入，停止旧候选及其排队写入，
     // 提示哪一版已变化，并提供「查看最新版本并重新编辑」入口。
     const entry=pendingReportSaves.get(p.reportId);
     if(entry)entry.blocked=true;
     pendingCleanupSave=null;close();
     modal('候选已过期',
      `<p class="binding-note">本次操作基于 v${esc(String(p.baseVersion))}，但报表最新版本已是 v${esc(String(fresh.version))}${fresh.confirmed?'（已锁定）':'（已被保存新版本）'}。旧候选及排队写入已停止；请基于最新版本重新编辑并生成新的清理计划。</p>`,
      `<button type="button" class="btn" data-action="cleanup-cancel" data-report="${esc(p.reportId)}">留在当前现场</button>`+
      `<button type="button" class="btn primary" data-action="cleanup-reopen-latest" data-report="${esc(p.reportId)}">${ico('check')}查看最新版本并重新编辑</button>`);
    }
   }catch{/* 核对失败：保留原候选与现场，可显式重试。 */}
  }
  // 第3关：失败提示只出现在原页面/原代次；迟到失败不惊扰新现场。
  if(err.code!=='BINDING_CLEANUP_REQUIRED'&&(p?p.stillOwns():ownsAction()))
   toast('操作失败：'+err.message+'；编辑现场已保留，可重试');
 }finally{
  if(p)p.inFlight=false;
  n.disabled=false;
 }
},true);
function mergeSavedTemplate(sent,current,server){
 const copy=value=>value===undefined?undefined:clone(value);
 if(JSON.stringify(sent)===JSON.stringify(current))return copy(server);
 if(JSON.stringify(sent)===JSON.stringify(server))return copy(current);
 const key=item=>item&&typeof item==='object'?(item.id||
  (item.slotId?JSON.stringify([item.slotId,item.slot,item.path]):null)):null;
 if(Array.isArray(sent)&&Array.isArray(current)&&Array.isArray(server)
    &&[...sent,...current,...server].every(item=>key(item)!=null)){
  const old=new Map(sent.map(item=>[key(item),item])),remote=new Map(server.map(item=>[key(item),item]));
  const out=[];
  for(const item of current){const id=key(item);
   if(!remote.has(id)&&old.has(id)&&JSON.stringify(item)===JSON.stringify(old.get(id)))continue;
   out.push(old.has(id)&&remote.has(id)?mergeSavedTemplate(old.get(id),item,remote.get(id)):clone(item));
  }
  for(const item of server)if(!old.has(key(item))&&!current.some(local=>key(local)===key(item)))out.push(clone(item));
  return out;
 }
 if(sent&&current&&server&&typeof sent==='object'&&typeof current==='object'&&typeof server==='object'
    &&!Array.isArray(sent)&&!Array.isArray(current)&&!Array.isArray(server)){
  const out={};
  for(const name of new Set([...Object.keys(sent),...Object.keys(current),...Object.keys(server)])){
   const value=mergeSavedTemplate(sent[name],current[name],server[name]);
   if(value!==undefined)out[name]=value;
  }
  return out;
 }
 return current===undefined?undefined:clone(current);
}
function acceptReportSave(reportId,sent,server,entry,epoch,restore){
 entry.serverVersion=server.version;
 if(state.activeReportId!==reportId||sessionEpoch!==epoch)return;
 state.template=restore?clone(server.template):mergeSavedTemplate(sent,state.template,server.template);
 state.version=entry.pending>1?Math.max(state.version,server.version):server.version;
 const row={version:server.version,template:clone(server.template),summary:'已保存',time:'服务端'};
 state.versions=state.versions.filter(v=>v.version!==server.version&&v.version<=state.version);
 state.versions.push(row);syncAgentSupplyFromReport(server);save();render();
}
function enqueueReportSave(reportId,template,baseVersion,summary,bindingCleanup,options={}){
 let entry=pendingReportSaves.get(reportId);
 if(!entry){entry={chain:Promise.resolve(),blocked:false,lastError:null,pending:0,serverVersion:baseVersion};pendingReportSaves.set(reportId,entry);}
 if(entry.blocked){
  return Promise.reject({code:'SAVE_BLOCKED',message:'该报表存在未核对的保存冲突，请刷新核对后再继续'});
 }
 const requestOptions={...options,requestId:options.requestId||crypto.randomUUID()};
 const epoch=sessionEpoch;
 const startPage=page;
 // 第3关（20261217 四项复审）：发起时固化页面/报表/操作归属。默认归属=
 // 同报表且同代次；发布列表等外部入口可用 options.stillOwns 提供自己的
 // 有效性检查（目标可以不是 activeReportId，不强制跳设计页）。
 const owns=options.stillOwns||(()=>state.activeReportId===reportId&&sessionEpoch===epoch&&page===startPage);
 entry.pending++;
 let usedBaseline=null; // 本次请求实际使用的 CAS 基线（弹窗上下文据此固化）
 const run=entry.chain
  .then(async()=>{
   if((options.stillOwns||options.restoreOfVersion!=null)&&!owns())throw {code:'SAVE_CONTEXT_GONE',message:'操作现场已关闭'};
   if(entry.blocked)throw {code:'SAVE_BLOCKED',message:'请刷新核对保存冲突，编辑现场已保留'};
   // 第2关：清理重提与显式恢复的基线在动作发起时固化，不因排队/回包/刷新静默改变；
   // 普通同报表连续编辑仍用队列最近观察到的服务端版本。
   usedBaseline=(bindingCleanup||requestOptions.fixedBaseline||requestOptions.restoreOfVersion!=null)?baseVersion:entry.serverVersion;
   try{return await saveReportDefinition(reportId,template,usedBaseline,summary,bindingCleanup,requestOptions);}
   catch(err){
    if(!err.status||err.status>=500){
     try{return await fetchDefinitionReceipt(reportId,requestOptions.requestId,requestOptions.restoreOfVersion);}
     catch{/* An uncertain write is never automatically submitted twice. */}
    }
    throw err;
   }
  })
  .then(async server=>{
   if(server.reportId!==reportId)throw {code:'SAVE_MISMATCH',message:'保存回包与原报表不一致'};
   entry.lastError=null;
   entry.serverVersion=server.version;
   if(owns()){
    acceptReportSave(reportId,template,server,entry,epoch,requestOptions.restoreOfVersion!=null);
    await requestOptions.afterSuccess?.(server,owns);
   }
   return server;
  })
  .catch(err=>{
   if(err.code==='SAVE_CONTEXT_GONE')throw err;
   entry.lastError=err;
   if(err.code==='VERSION_CONFLICT')entry.blocked=true;
   // A5（20261217）：服务端清理清单 → 展示确认弹窗（确认重发/取消保留现场）。
   // 第2关：弹窗上下文固化**本次请求实际使用的基线**（候选据以编辑的内容修订）
   // ——commit() 乐观本地升版会让 baseVersion 参数带幻影版本，不能直接入上下文。
   // 第3关：迟到 422 只有仍归属原页面/操作时才允许打开或替换弹窗。
   if(err.code==='BINDING_CLEANUP_REQUIRED'&&owns())showBindingCleanupDialog(err,
     {reportId,template,baseVersion:usedBaseline!=null?usedBaseline:baseVersion,
      summary,options:requestOptions,epoch,cleanupOwner:options.cleanupOwner||owns});
   throw err;
  }).finally(()=>{entry.pending--;});
 entry.chain=run.catch(()=>{});
 return run;
}
function showBindingCleanupDialog(err,context){
 // A5：展示服务端清理清单；确认后按精确计划重发，取消保留编辑现场。
 // 上下文（报表/草稿/说明）与计划一起保存——确认重发需要完整请求信息。
 const plan=err.data&&err.data.cleanupPlan;
 if(!plan)return toast('保存被拒绝：'+err.message);
 // 第3关：epoch 用请求发起时的代次（context.epoch），不用弹窗展示时的当前代次——
 // A → B → A 属于新代次，旧回包不得替换新现场。
 const pending={...context,plan};
 const rows=(plan.items||[]).map(i=>`<li><strong>${esc(i.ownerId)}</strong> · ${esc(i.slotId||'整组')}：${esc(i.kind)}${i.reason?` — ${esc(i.reason)}`:''}</li>`).join('');
 modal('需要确认绑定清理',`<p class="binding-note">以下已保存的绑定因本次修改不再兼容，确认后将移除并保留修复记录（可从历史恢复）。</p><ul class="binding-error">${rows}</ul>`,btn('取消，保留现场','cleanup-cancel')+`<button type="button" class="btn primary" data-action="cleanup-confirm">${ico('check')}确认清理并保存</button>`);
 const dialogEpoch=modalEpoch;
 pending.stillOwns=()=>pendingCleanupSave===pending&&modalEpoch===dialogEpoch&&(context?.cleanupOwner?.()??true);
 pendingCleanupSave=pending;
}
async function awaitPendingReportSave(reportId){
 const entry=pendingReportSaves.get(reportId);
 if(!entry)return {ok:true};
 try{await entry.chain;}catch(err){return {ok:false,error:err};}
 if(entry.blocked||entry.lastError)return {ok:false,error:entry.lastError||{code:'SAVE_BLOCKED'}};
 return {ok:true};
}

// ---- R1：本地演示报表导入为服务端报表 --------------------------------------
function sourceUuid(){
 let id=localStorage.getItem(KEY+':source-uuid');
 if(!id){id=crypto.randomUUID();localStorage.setItem(KEY+':source-uuid',id);}
 return id;
}
function localServerId(localId){
 return state.reportImportMap&&state.reportImportMap[localId];
}
async function ensureServerReportFor(localId,{conflictStop=false}={}){
 const mapped=localServerId(localId);
 if(mapped&&state.serverReportIds.has(mapped))return mapped;
 const record=state.policies.find(p=>p.id===localId);
 const design=(state.activeReportId===localId&&state.template)?{template:state.template,version:state.version,messages:state.messages}:state.designs[localId];
 const template=design&&design.template?clone(design.template):null;
 if(!template){return localServerId(localId)||null;}
 try{
  const result=await importReport(sourceUuid()+':'+localId,record?record.name:(template.title||'本地报表'),template);
  state.reportImportMap[localId]=result.reportId;
  state.serverReportIds.add(result.reportId);
  if(record){record.serverId=result.reportId;record.source='本地导入';}
  save();
  return result.reportId;
 }catch(err){
  if(err.code==='IMPORT_CONFLICT'&&err.existingReportId){
   if(conflictStop){
    // S8：发送场景下冲突=停止自动发送，保留输入与来源，由用户经已有入口打开服务端报表。
    return null;
   }
   // 同 key 异定义：采用服务端现有记录；本地内容保留为来源备份。
   state.reportImportMap[localId]=err.existingReportId;
   state.serverReportIds.add(err.existingReportId);
   if(record){record.serverId=err.existingReportId;}
   save();
   return err.existingReportId;
  }
  if(err.code==='REPORT_RECORD_MISSING'){
   toast('服务端记录不可用（'+err.message+'）；已保留本地内容');
   return null;
  }
  toast('报表导入失败：'+err.message);
  return null;
 }
}

// ---- POL-001 修复：统一「取得服务端身份并就绪」入口（S1–S9） ------------------
// 返回 {ok:true, reportId, epoch} 或 {ok:false, reason, message}。
// reason：prepare-failed | source-conflict | page-left | unsaved | local-changed
const prepareInFlight=new Map(); // sourceId -> 正在执行的准备 Promise（R06 复用）
function localTemplateSnapshotHash(){
 // 与 save() 的 normalizeComponentConfigs 同口径规范化后再取哈希：
 // 首次保存带来的默认字段补齐不算「本地修改」，只有用户可感知的
 // 定义/版本变化才让快照失效（S7）。
 try{
  const t=clone(state.template||{});
  const sections=t&&t.sections?t.sections.map(({statWindow,objectScope,...component})=>migrateSlotOwner(normalizeReportComponent(component))):[];
  // 只哈希用户可感知的 sections + 版本；报表级 background 等由 save 归一化补齐的字段不算修改。
  return JSON.stringify({sections,v:state.version});
 }catch(e){return String(Date.now());}
}
function resolveServerIdentity(sourceReportId){
 if(state.serverReportIds.has(sourceReportId))return {serverId:sourceReportId, imported:false};
 const mapped=localServerId(sourceReportId);
 if(mapped&&state.serverReportIds.has(mapped))return {serverId:mapped, imported:false};
 return {serverId:null, imported:true}; // 需要导入
}
async function prepareReportForAssistant(sourceReportId,{epoch}={}){
 const startEpoch=typeof epoch==='number'?epoch:sessionEpoch;
 if(startEpoch!==sessionEpoch)return {ok:false, reason:'page-left', message:'页面已切换，本次操作取消。'};
 const inflight=prepareInFlight.get(sourceReportId);
 if(inflight)return inflight; // 同一来源复用正在执行的准备（R06）
 const task=(async()=>{
  const snapshotHash=localTemplateSnapshotHash(); // S7：发起时本地内容快照
  try{
   // ① 解析或导入身份
   let identity=resolveServerIdentity(sourceReportId);
   let serverId=identity.serverId;
   if(!serverId){
    const sid=await ensureServerReportFor(sourceReportId,{conflictStop:true});
    if(!sid)return {ok:false, reason:'source-conflict', message:'检测到导入冲突：同一 importKey 首次导入的是另一份定义，本次自动发送已停止；请经报表列表打开对应服务端报表，或保留本地内容重新核对。'};
    serverId=sid;
   }
   // 每个 await 返回后核对页面所有权（S6）
   if(sessionEpoch!==startEpoch)return {ok:false, reason:'page-left', message:'页面已切换到其他报表，本次操作取消。'};
   // ② S7 保存屏障：等待该服务端 ID 的保存队列成功
   const gate=await awaitPendingReportSave(serverId);
   if(sessionEpoch!==startEpoch)return {ok:false, reason:'page-left', message:'页面已切换到其他报表，本次操作取消。'};
   if(!gate.ok)return {ok:false, reason:'unsaved', message:'存在未保存的页面修改（'+((gate.error&&gate.error.message)||gate.error&&gate.error.code||'保存失败')+'），已停止本次发送。'};
   // ③ S7 快照复核：准备期间出现新的本地编辑 → 保留修改并结束
   if(localTemplateSnapshotHash()!==snapshotHash){
    return {ok:false, reason:'local-changed', message:'准备期间出现了新的本地修改，已停止本次发送；请核对后重新提交。'};
   }
   // ④ 读取权威报表并绑定（S1/S2：已有映射也完成状态绑定）
   const server=await fetchReportState(serverId);
   if(sessionEpoch!==startEpoch)return {ok:false, reason:'page-left', message:'页面已切换到其他报表，本次操作取消。'};
   // S4：来源是本地 ID 时，在绑定（切换 active）前取得来源备份。
   if(sourceReportId!==serverId)captureSourceBackup(sourceReportId);
   const bound=await bindServerReportState(server,{preserveSelection:true});
   if(!bound.ok)return {ok:false, reason:'prepare-failed', message:'服务端状态绑定失败：'+((bound.error&&bound.error.message)||'未知错误')};
   // 绑定可能因 reset/恢复更新页面代次：写入本次有效准备结果
   const boundEpoch=sessionEpoch;
   // ⑤ 恢复会话消息（增量，不 reset，保留多轮与草案语义）
   await syncAgentSessionFor(serverId);
   if(sessionEpoch!==startEpoch&&sessionEpoch===boundEpoch){
    // 页面代次未变但活动已被他人切换：以当前所有权判定为准
   }
   if(state.activeReportId!==serverId)return {ok:false, reason:'page-left', message:'页面已切换到其他报表，本次操作取消。'};
   return {ok:true, reportId:serverId, epoch:boundEpoch===undefined?sessionEpoch:boundEpoch};
  }catch(err){
   if(err&&err.code==='IMPORT_CONFLICT')return {ok:false, reason:'source-conflict', message:err.message, code:err.code, data:err.data};
   return {ok:false, reason:'prepare-failed', message:(err&&err.message)||'准备失败', code:err&&err.code, data:err&&err.data};
  }finally{
   prepareInFlight.delete(sourceReportId);
  }
 })();
 prepareInFlight.set(sourceReportId,task);
 return task;
}

// ---- R6：运行模式 -----------------------------------------------------------
async function refreshModeInfo(){
 try{serverModeInfo=await fetchSystemInfo();}catch{serverModeInfo=null;}
 if(typeof refreshReportAssistant==='function')refreshReportAssistant();
 return serverModeInfo;
}
function modeUnavailable(){
 return !!(serverModeInfo&&serverModeInfo.agentImpl==='real'&&serverModeInfo.modelAvailable===false);
}

// ---- 新版后台接入：服务端权威状态与启动引导 --------------------------------
function applyServerReportState(server){
 state.activeReportId=server.reportId;
 state.template=server.template;
 state.version=server.version;
 state.confirmed=!!server.confirmed;
 const entry=pendingReportSaves.get(server.reportId);
 if(entry){entry.serverVersion=server.version;entry.blocked=false;entry.lastError=null;}
 else pendingReportSaves.set(server.reportId,{chain:Promise.resolve(),blocked:false,lastError:null,pending:0,serverVersion:server.version});
 state.versions=(server.versions||[]).map(v=>({version:v.version,summary:v.summary,time:(v.created_at||'').slice(11,19)||'服务端',template:v.version===server.version?clone(server.template):null}));
 if(!state.versions.some(v=>v.version===server.version))state.versions.push({version:server.version,template:clone(server.template),summary:'当前版本',time:'服务端'});
 syncAgentSupplyFromReport(server);
}
// S4：以来源 ID 保存导入前定义/版本/历史/输入与 assistant 现场（一次性）。
function captureSourceBackup(localId){
 if(!localId||state.serverReportIds.has(localId))return null;
 if(!state.template)return null;
 const existing=state.designs[localId];
 if(existing&&(existing.sourceBackup||existing.keepLocal))return existing;
 const backup={template:clone(state.template),version:state.version,versions:clone(state.versions||[]),
  messages:clone(state.messages||[]),assistant:state.assistant?clone(state.assistant):undefined,
  confirmed:!!state.confirmed,designStep:step,sourceBackup:true};
 state.designs[localId]=backup;
 return backup;
}
// 共享状态绑定：applyServerReportState + 选区 + 会话恢复；不负责导航/epoch。
// 返回 {ok, error}；openServerReport 与 prepareReportForAssistant 复用。
async function bindServerReportState(server,{preserveSelection=false}={}){
 try{
  const previousSelection=preserveSelection?selected:'';
  applyServerReportState(server);
  selected=previousSelection&&getDesignComponent(previousSelection)?previousSelection:'';
  await syncAgentSessionFor(server.reportId);
  return {ok:true};
 }catch(err){
  console.error('[bindServerReportState] failed:', err && (err.stack||err.message||err));
  return {ok:false, error:err};
 }
}
async function openServerReport(id,{preserveSelection=false,keepLocalBackup=false}={}){
 try{
  const server=await fetchReportState(id);
  cancelReportAssistantRequests();sessionEpoch++;busy=false;
  const previousSelection=preserveSelection?selected:'';
  // S4：临时来源备份必须在 active ID 变化前取得源 ID 与原始快照。
  const sourceLocalId=keepLocalBackup&&state.activeReportId&&!state.serverReportIds.has(state.activeReportId)&&state.template?state.activeReportId:null;
  const sourceSnapshot=sourceLocalId?captureSourceBackup(sourceLocalId):null;
  const bound=await bindServerReportState(server,{preserveSelection:true});
  if(!bound.ok)throw bound.error;
  selected=previousSelection&&getDesignComponent(previousSelection)?previousSelection:'';
  step=4;resetReportAssistant();
  await syncAgentSessionFor(id);
  restoreReportAssistant();
  save();navigate('design');render();
  return {ok:true, reportId:id};
 }catch(err){
  console.error('[openServerReport] failed:', err && (err.stack||err.message||err));
  // R1.5：服务端记录 404 → 提示不可用，保留本地内容，不重建。
  if(err.code==='REPORT_NOT_FOUND'){toast('服务端记录不可用：'+err.message+'；已保留本地内容');render();return {ok:false, error:err};}
  toast('打开报表失败：'+err.message);
  return {ok:false, error:err};
 }
}
(async function bootServerReports(){
 // R1.6：serverReportIds 是运行时 Set；从 localStorage 还原的普通对象重建。
 state.serverReportIds=new Set();
 state.reportImportMap=state.reportImportMap&&typeof state.reportImportMap==='object'?state.reportImportMap:{};
 Object.values(state.reportImportMap).forEach(sid=>state.serverReportIds.add(sid));
 refreshReportAssistant();
 try{
  const reports=await fetchServerReports();
  for(const r of reports){
   state.serverReportIds.add(r.reportId);
   const existing=state.policies.find(p=>p.id===r.reportId||p.serverId===r.reportId);
   if(existing){existing.name=r.name;existing.version='v'+r.version+' / 草稿';existing.serverId=r.reportId;}
   else state.policies.push({id:r.reportId,code:r.reportId,name:r.name,description:'新版后台报表',trigger:'手动',version:'v'+r.version+' / 草稿',status:'草稿',result:'--'});
  }
 }catch{/* 后台不可达时保持离线演示 */}
 await refreshModeInfo();
 const requested=new URLSearchParams(location.search).get('report');
 // R1/S1：启动恢复先把 lastActive 来源 ID 解析到有效映射，再读取服务端状态。
 let savedActive=null;
 if(state.lastActiveReportId){
  if(state.serverReportIds.has(state.lastActiveReportId))savedActive=state.lastActiveReportId;
  else{
   const mapped=localServerId(state.lastActiveReportId);
   if(mapped&&state.serverReportIds.has(mapped))savedActive=mapped;
  }
 }
 if(requested&&state.serverReportIds.has(requested))await openServerReport(requested);
 else if(savedActive)await openServerReport(savedActive,{preserveSelection:true});
 else render();
 bootReady=true;
 refreshReportAssistant();
})();
