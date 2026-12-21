'use strict';
let publicationDialog=null;
let runViewSeq=0;   // 20261221：运行详情回包归属令牌
let pendingRefreshReportId=null;   // 20261221 P1：待刷新状态对应的报表
function publicationServerState(id){state.publicationServer||={};return state.publicationServer[id]||={publications:[],runs:[],loaded:false};}
async function syncPublicationServer(id,{strict=false,owns=()=>true}={}){
 // 关卡 E（复审第七轮）：页面统一读服务端状态——发布/历史/运行不再读浏览器旧状态。
 try{
  const root=`/api/reports/${encodeURIComponent(id)}`;
  const [pubs,runs]=await Promise.all([
   apiFetch(root+'/publications?user=tester',{timeoutMs:5000}),
   apiFetch(root+'/simulation-runs?user=tester',{timeoutMs:5000})]);
  if(!Array.isArray(pubs?.publications)||!Array.isArray(runs?.runs))throw new Error('发布记录响应不完整');
  if(!owns())return;
  const s=publicationServerState(id);
  s.publications=pubs.publications||[];s.runs=runs.runs||[];s.loaded=true;
  state.publicationRuns=(s.runs||[]).map(r=>({id:r.run_id,reportId:id,name:publicationRecord(id)?.name||'',releaseId:r.snapshot_id,releaseLabel:r.label||'',designVersion:r.design_version,createdAt:r.created_at,status:r.status==='completed_with_failures'?'离线完成(含失败)':r.status==='completed'?'离线完成':r.status}));
  save();
 }catch(e){if(strict)throw e;/* 演示后端不可用时维持本地视图 */}
}
function publicationState(id){state.publications||={};return state.publications[id]||={releases:[],activeId:null,enabled:false,events:[]};}
// 关卡 E（复审第八轮）：页面统一读服务端状态——publicationState 仅做本地回退，
// 列表/详情/按钮启用条件优先用 publicationServerState（sync 后加载）。
function serverPub(id){const s=publicationServerState(id);return s.publications.find(p=>p.active)||null;}
function serverPubs(id){return publicationServerState(id).publications||[];}
function serverRuns(id){return publicationServerState(id).runs||[];}
function serverEnabled(id){const a=serverPub(id);return a?a.enabled:false;}
function publicationDraft(id){
 if(state.activeReportId===id)return state;
 if(state.designs?.[id])return state.designs[id];
 if(!state.activeReportId&&state.policies[0]?.id===id)return state;
 return {template:null,version:0,versions:[],messages:[]};
}
function publicationRecord(id){return state.policies.find(p=>p.id===id);}
function currentPublication(id){const s=serverPub(id);if(s)return {id:s.publicationId,label:s.label,designVersion:s.designVersion,bundle:null};const p=publicationState(id);return p.releases.find(r=>r.id===p.activeId);}
function publicationSettings(id){const p=publicationRecord(id)||{};return {name:p.name,code:p.code||p.id,description:p.description||'',trigger:p.trigger,mode:p.mode||'',time:p.time||''};}
function publicationCatalogs(t){
 const ids=new Set();const visit=c=>{for(const i of c?.dataBindings?.inputs||[])ids.add(i.catalogId);for(const child of c?.custom?.items||[])visit(child);};
 for(const c of [...(t?.sections||[]),...(t?.heading?[t.heading]:[])])visit(c);
 return [...ids].sort().map(id=>clone(REPORT_DATA_CATALOG.find(c=>c.id===id)||{id,missing:true}));
}
function publicationBundle(id){const d=publicationDraft(id);return {definition:clone(d.template),settings:publicationSettings(id),catalogs:publicationCatalogs(d.template)};}
function publicationPaper(bundle){
 const original=REPORT_DATA_CATALOG.slice();
 try{for(const c of bundle.catalogs||[]){const index=REPORT_DATA_CATALOG.findIndex(item=>item.id===c.id);if(index<0)REPORT_DATA_CATALOG.push(clone(c));else REPORT_DATA_CATALOG[index]=clone(c);}return paper(bundle.definition,false);}
 finally{REPORT_DATA_CATALOG.splice(0,REPORT_DATA_CATALOG.length,...original);}
}
function publicationStatus(id){
 const pubs=serverPubs(id);if(pubs.length){const act=pubs.find(p=>p.active);if(!act)return '未设当前版本';return act.designVersion===publicationDraft(id).version?'已发布':'有未发布修改';}
 const p=publicationState(id),r=currentPublication(id);if(!p.releases.length)return '未发布';if(!r)return '未设当前版本';return '已发布';}
function publicationAction(label,action,id,icon,extra=''){return `<button type="button" class="text-btn publication-command" data-publication-action="${action}" data-report="${esc(id)}" ${extra}>${icon?ico(icon):''}${label}</button>`;}
function publicationList(){
 const enabledOf=(id)=>serverPubs(id).length>0?serverEnabled(id):publicationState(id).enabled;
 const rows=state.policies.filter(p=>(p.name+p.id).includes(filter)&&(!statusFilter||(statusFilter==='草稿'?publicationStatus(p.id)!=='已发布':enabledOf(p.id)===(statusFilter==='启用'))));
 return `<div class="toolbar"><div class="row"><h2>报表设计</h2>${tag(state.policies.length+' 项报表')}</div>${btn('新建报表','create-policy','plus',true)}</div>${filters()}${dataTable(['报表名称 / 编码','草稿版本','当前发布版本','发布状态','执行状态','最近执行结果','操作'],rows.map(p=>{
  const d=publicationDraft(p.id),r=currentPublication(p.id),ps=publicationState(p.id),status=publicationStatus(p.id);
  const srvEnabled=serverEnabled(p.id),srvPub=serverPub(p.id);
  const srvLabel=srvPub?srvPub.label:null,srvVersion=srvPub?srvPub.designVersion:null;
  const runDisabled=!srvPub||!srvEnabled;
  return [`<strong>${esc(p.name)}</strong><small>${esc(p.code||p.id)}</small>`,d.template?'v'+d.version:'未设计',srvLabel?`${esc(srvLabel)}<small>设计 v${srvVersion}</small>`:(r?`${esc(r.label)}<small>设计 v${r.designVersion}</small>`:'未发布'),tag(status,status==='已发布'?'green':status==='有未发布修改'?'amber':''),tag(srvEnabled?'启用':'停用',srvEnabled?'green':''),esc(ps.lastResult||p.result||'--'),`<div class="publication-row-actions"><button class="text-btn" data-action="edit-policy" data-id="${esc(p.id)}">编辑</button><button class="text-btn" data-action="demo" data-id="${esc(p.id)}">设计</button>${publicationAction('发布','publish',p.id,'upload')}${publicationAction('版本历史','history',p.id,'history')}<details class="publication-more"><summary title="更多操作" aria-label="${esc(p.name)}更多操作">${ico('ellipsis')}</summary><div>${publicationAction(srvEnabled?'停用执行':'启用执行','toggle',p.id,srvEnabled?'pause':'play',!srvPub?'disabled':'')}${publicationAction('手动运行','run',p.id,'play',runDisabled?'disabled':'')}</div></details></div>`];
 }))}${pager(rows.length)}`;
}
function publicationChecks(id){
 const d=publicationDraft(id),t=d.template,errors=[],warnings=[];
 if(!t)return {errors:['尚未创建报表设计'],warnings};
 if(!t.title?.trim()||!t.sections?.length)errors.push('报表标题或正文组件为空');
 const plan=layoutPlan(t.sections,reportGrid(t.grid));if(plan.overflow.length)errors.push('网格无法容纳全部组件');
 if(t.detachedBindings?.length)errors.push('存在 '+t.detachedBindings.length+' 项未处理的组件绑定');
 for(const c of t.sections){
  try{
   const normalized=normalizeReportComponent(clone(c));
   const error=c.type==='custom'?validateCustomConfig(normalized.custom,1,'custom',true):isChartComponent(c.type)?validateEChartsOptions(normalized.options):c.type==='metrics'?validateMetricsConfig(normalized.metrics):c.type==='table'?validateTableConfig(normalized.table):c.type==='text'?validateTextConfig(normalized.text):c.type==='image'?validateImageConfig(normalized.image):'不支持的组件类型';
   if(error)errors.push(c.title+'：'+error);
   const slotError=validateSlotContract(normalized);if(slotError)errors.push(c.title+'：'+slotError);
   const refs=slotReferences(normalized),targets=displayBindingTargets(normalized),unbound=targets.filter(t=>!refs.some(r=>bindingKey(r.path,r.slot)===t.key)).length;
   if(unbound)warnings.push(c.title+'：'+unbound+' 个静态展示目标仍使用示例内容');
  }catch{errors.push(c.title+'：组件结构不完整');}
 }
 if(t.heading){const error=validateSlotContract(t.heading);if(error)errors.push('报表标题：'+error);}
 for(const c of [...t.sections,...(t.heading?[t.heading]:[])])for(const s of slotContracts(c))if(s.required&&!c.dataBindings?.targets?.some(v=>v.slotId===s.id))warnings.push(c.title+'：必填槽位“'+s.label+'”未绑定');
 for(const c of [...t.sections,...(t.heading?[t.heading]:[])])if(c.dataBindings){
  const error=validateBindingDefinition(c,c.dataBindings);if(error)errors.push(c.title+'：'+error);
  for(const input of c.dataBindings.inputs||[])if(input.query?.scenario!=='normal')errors.push(c.title+'：数据输入处于空数据或失败样例场景');
 }
 if(state.activeReportId===id&&Object.values(ensureReportAssistant()).some(s=>s?.status==='processing'))errors.push('智能体正在生成草案，请等待完成');
 if(publicationCatalogs(t).some(c=>c.missing))errors.push('引用的数据目录不存在');
 return {errors,warnings};
}
function publicationChanges(oldBundle,bundle){
 if(!oldBundle)return ['首次发布'];const changes=[];
 if(JSON.stringify(oldBundle.settings)!==JSON.stringify(bundle.settings))changes.push('报表基本信息或触发设置');
 const old=oldBundle.definition||{},next=bundle.definition||{};
 for(const [key,label] of [['title','标题'],['grid','网格'],['background','背景'],['heading','标题组件'],['accent','主题色']])if(JSON.stringify(old[key])!==JSON.stringify(next[key]))changes.push(label);
 const ids=new Set([...(old.sections||[]).map(c=>c.id),...(next.sections||[]).map(c=>c.id)]);
 for(const id of ids){const a=old.sections?.find(c=>c.id===id),b=next.sections?.find(c=>c.id===id);if(JSON.stringify(a)!==JSON.stringify(b))changes.push((!a?'新增组件：':!b?'移除组件：':'调整组件：')+(b?.title||a.title));}
 if(JSON.stringify(oldBundle.catalogs)!==JSON.stringify(bundle.catalogs))changes.push('数据目录口径快照');
 return changes.length?changes:['定义无变化'];
}
// 20261221 P1：写入已确认、随后状态读回失败——持续可见的待刷新提示与只读刷新入口
function showPendingRefreshDialog(reportId,summary,refreshAction){
 pendingRefreshReportId=reportId;
 publicationModal('已提交，状态待刷新',`<p class="publication-ok">${ico('circle-check')}${esc(summary)}。后台写入已确认，但状态刷新失败。</p><p class="publication-section">以下刷新只读取状态，不会再次写入。</p><div id="publication-error" class="binding-error" role="alert"></div>`,btn('稍后再说','close')+`<button type="button" class="btn primary" data-publication-action="publication-refresh" data-report="${esc(reportId)}">${ico('refresh-cw')}只读刷新状态</button>`);
}
function publicationModal(title,body,actions){modal(title,body,actions);document.querySelector('.modal').classList.add('publication-dialog');}
function clearPublicationDialog(){const preview=document.querySelector('#publication-preview');if(preview){disposeReportCharts(preview);preview.replaceChildren();}publicationDialog=null;document.querySelector('.modal')?.classList.remove('publication-dialog','publication-drawer');}
function openPublish(id){
 const record=publicationRecord(id);if(!record)return;
 const d=publicationDraft(id),bundle=publicationBundle(id),checks=publicationChecks(id),current=currentPublication(id),changes=publicationChanges(current?.bundle,bundle);
 publicationModal('发布报表',`<div class="publication-heading"><h3>${esc(record.name)}</h3>${tag('设计 v'+d.version)}</div><div class="publication-offline">离线发布 · 不连接生产数据，不注册真实调度任务</div><section class="publication-section"><h3>发布校验</h3>${checks.errors.length?checks.errors.map(e=>`<p class="publication-error">${ico('circle-x')}${esc(e)}</p>`).join(''):'<p class="publication-ok">'+ico('circle-check')+'结构及现有绑定校验通过</p>'}${checks.warnings.map(w=>`<p class="publication-warning">${ico('triangle-alert')}${esc(w)}</p>`).join('')}</section><section class="publication-section"><h3>变更摘要${current?' · 相对 '+esc(current.label):''}</h3><ul>${changes.map(c=>`<li>${esc(c)}</li>`).join('')}</ul></section><form id="publication-form"><label>发布说明<textarea name="comment" required maxlength="1000" rows="3" placeholder="填写本次发布目的与主要变化"></textarea></label><label class="publication-check"><input type="checkbox" name="activate" checked>设为当前发布版本</label><label class="publication-check"><input type="checkbox" name="enable" checked>启用执行（离线模拟）</label>${checks.warnings.length?'<label class="publication-check"><input type="checkbox" name="samples">确认未绑定目标继续使用示例数据，仅用于离线演示</label>':''}<div id="publication-error" class="binding-error" role="alert"></div></form>`,btn('取消','close')+`<button type="submit" form="publication-form" class="btn primary" ${checks.errors.length?'disabled':''}>${ico('upload')}确认发布</button>`);
 publicationDialog={kind:'publish',reportId:id,version:d.version,signature:JSON.stringify(bundle)};
}
function submitPublication(form){
 const ctx=publicationDialog;if(ctx?.kind!=='publish')return;
 // 20261221 P1：在途守卫最先判断——写入期间到达的提交直接忽略
 if(ctx.inFlight)return;
 const id=ctx.reportId;
 const error=msg=>{const n=document.querySelector('#publication-error');if(n)n.textContent=msg;};
 const checks=publicationChecks(id),bundle=publicationBundle(id),data=new FormData(form);
 if(ctx.version!==publicationDraft(id).version||ctx.signature!==JSON.stringify(bundle))return error('草稿或目录已变化，请重新打开发布窗口');
 if(checks.errors.length)return error(checks.errors.join('；'));
 const comment=String(data.get('comment')||'').trim();if(!comment)return error('请填写发布说明');
 if(checks.warnings.length&&!data.has('samples'))return error('请明确确认示例数据使用范围，或先完成全部数据绑定');
 // 校验全部通过后才置在途标记并禁用提交按钮（早退错误不卡死提交）
 ctx.inFlight=true;
 const submitBtn=document.querySelector('#modal-actions button[type=submit]');
 if(submitBtn)submitBtn.disabled=true;
 publishToServer(id,publicationDraft(id).version,comment,data.has('activate'),data.has('enable'),checks.warnings.length>0,close,render,error,toast,ctx);
}
async function publishToServer(reportId,designVersion,comment,activate,enable,sampleMode,closeFn,renderFn,errorFn,toastFn,ctx){
 const myDialog=ctx||null;   // 20261221：迟到回包只更新归属正确的数据
 let written=null;            // 已确认写入的回执（发布号）
 try{
  const res=await fetch(`/api/reports/${encodeURIComponent(reportId)}/publications?user=tester`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({designVersion,comment,activate,enable,sampleMode})});
  const text=await res.text();let body=null;try{body=text?JSON.parse(text):null;}catch(e){}
  if(!res.ok){const d=body&&body.detail?body.detail:body;throw new Error((d&&d.message)||text.slice(0,160));}
  written=body;
  toastFn('已发布 '+body.label+'（设计 v'+body.designVersion+'），草稿与会话保持不变');
  // 20261221 P1：严格读回——已写入但 GET 失败时给持续可见的待刷新提示+只读刷新
  try{
   if(typeof syncPublicationServer==='function')await syncPublicationServer(reportId,{strict:true,owns:()=>publicationDialog===myDialog});
  }catch(syncErr){
   if(myDialog&&publicationDialog===myDialog){
    showPendingRefreshDialog(reportId,'发布 '+written.label+' 已提交','publication-refresh');
   }
   return;   // 写入成功但状态待刷新：不误报失败，不再走 error 路径
  }
  if(myDialog&&publicationDialog!==myDialog)return;   // 迟到成功回包不关新弹窗
  closeFn();renderFn();
 }catch(err){
  if(ctx)ctx.inFlight=false;   // 明确业务失败：恢复按钮允许重试
  const submitBtn=document.querySelector('#modal-actions button[type=submit]');
  if(submitBtn)submitBtn.disabled=false;
  errorFn(err.message);
 }finally{
  if(ctx)ctx.inFlight=false;
 }
}
function historyButtons(id,tab){return `<div class="publication-history-tabs" role="tablist">${[['design','设计历史'],['release','发布历史']].map(([key,label])=>`<button type="button" role="tab" aria-selected="${tab===key}" data-publication-action="history-tab" data-report="${esc(id)}" data-tab="${key}">${label}</button>`).join('')}</div>`;}
async function openPublicationHistory(id,tab='design'){
 const record=publicationRecord(id);if(!record)return;const d=publicationDraft(id),ps=publicationState(id);
 // 关卡 E：先取服务端状态再渲染弹窗；避免「sync 完成→重开弹窗→再 sync」循环重建
 await syncPublicationServer(id);
 const srv=publicationServerState(id);
 const releases=srv.publications.length?srv.publications.map(r=>({id:r.publicationId,label:r.label,designVersion:r.designVersion,createdAt:r.createdAt,author:r.author||'tester',comment:r.comment||'',sampleMode:r.sampleMode,active:r.active})):[];
 const activeId=srv.publications.find(p=>p.active)?.publicationId||null;
 const enabled=srv.publications.find(p=>p.active)?.enabled||false;
 const body=tab==='design'?(d.versions||[]).slice().reverse().map(v=>`<article class="publication-version"><div><strong>v${v.version} ${v.version===d.version?'· 当前草稿':''}</strong><small>${esc(v.time)} · ${esc(v.summary)}</small></div><div class="publication-version-actions">${publicationAction('查看','design-view',id,'eye',`data-version="${v.version}"`)}${publicationAction('恢复为新草稿','restore',id,'rotate-ccw',`data-version="${v.version}"`)}</div></article>`).join(''):releases.slice().reverse().map(r=>`<article class="publication-version"><div><strong>${esc(r.label)} ${r.id===activeId?'· 当前发布':''}</strong><small>设计 v${r.designVersion} · ${esc(r.author)} · ${new Date(r.createdAt).toLocaleString('zh-CN')}</small><p>${esc(r.comment)}</p>${r.sampleMode?tag('含示例数据','amber'):tag('离线定义')}</div><div class="publication-version-actions">${publicationAction('查看 / 对比','release-view',id,'eye',`data-release="${r.id}"`)}${publicationAction('设为当前版本','rollback',id,'rotate-ccw',`data-release="${r.id}" ${r.id===activeId?'disabled':''}`)}</div></article>`).join('');
 publicationModal('版本历史 · '+record.name,`${historyButtons(id,tab)}<div class="publication-history-summary">草稿 ${d.template?'v'+d.version:'未设计'} · 当前发布 ${esc(releases.find(r=>r.id===activeId)?.label||'无')} · ${enabled?'执行启用':'执行停用'}</div>${body||'<div class="empty">暂无'+(tab==='design'?'设计':'发布')+'历史</div>'}`,btn('关闭','close'));
 document.querySelector('.modal').classList.add('publication-drawer');publicationDialog={kind:'history',reportId:id,tab};
}
function showPublicationVersion(id,version,releaseId){
 // 复审第九轮（E）：发布详情按服务端记录展示（serverPubs 携带冻结快照；
 // 本地缓存缺失时回源单条发布接口），不再读页面本地 releases。
 const d=publicationDraft(id);
 const sr=(serverPubs(id)||[]).find(v=>v.publicationId===releaseId);
 const r=sr?(()=>{const snap=sr.snapshot||{};return {id:sr.publicationId,label:sr.label,designVersion:sr.designVersion,comment:sr.comment,sampleMode:sr.sampleMode,
   bundle:{definition:snap.definition||null,settings:publicationSettings(id),catalogs:publicationCatalogs(snap.definition)}};})()
   :publicationState(id).releases.find(v=>v.id===releaseId);
 const v=d.versions?.find(v=>v.version===Number(version));
 const definition=r?.bundle?.definition||r?.snapshot?.definition||v?.template;if(!definition)return;
 const changes=r?publicationChanges(r.bundle,publicationBundle(id)):[];
 // 复审第十轮（E）：快照详情按**冻结定义**渲染——临时置空页面当前供数，
 // 渲染完还原（运行归档数据看运行详情，不串到发布详情）。
 const prevSupply=window.reportAgentSupply;
 if(r)window.reportAgentSupply=new Map(((r.bundle.definition.sections)||[]).map(c=>[c.id,{frozen:true,slots:{}}]));
 publicationModal((r?r.label:'设计 v'+v.version)+' · '+publicationRecord(id).name,`${r?`<p>${esc(r.comment)}</p><section class="publication-section"><h3>当前草稿相对此发布的差异</h3><ul>${changes.map(c=>`<li>${esc(c)}</li>`).join('')}</ul></section>`:`<p>${esc(v.summary)}</p>`}<div id="publication-preview" class="report-result">${r?publicationPaper(r.bundle):paper(definition,false)}</div><details class="publication-json"><summary>定义快照 JSON</summary><pre>${esc(JSON.stringify(r?.bundle||definition,null,2))}</pre></details>`,publicationAction('返回历史','history',id,'arrow-left',`data-tab="${r?'release':'design'}"`)+btn('关闭','close'));
 if(r)window.reportAgentSupply=prevSupply;
 drawComponentCharts(document.querySelector('#publication-preview'));publicationDialog={kind:'view',reportId:id};
}
function confirmPublicationAction(action,id,extra={}){
 const p=publicationRecord(id),d=publicationDraft(id),ps=publicationState(id);if(!p)return;
 const srvPub=serverPub(id);
 // 复审第九轮（E）：回滚弹窗显示**用户选中的目标发布**（按服务端记录查找），
 // 不再误显示当前发布；其余动作仍对当前发布。
 const selected=(serverPubs(id)||[]).find(v=>v.publicationId===extra.releaseId);
 const r=action==='rollback'
   ?(selected?{id:selected.publicationId,label:selected.label,designVersion:selected.designVersion}:null)
   :(srvPub?{id:srvPub.publicationId,label:srvPub.label,designVersion:srvPub.designVersion}:null);
 const v=d.versions?.find(v=>v.version===Number(extra.version));
 const srvEnabled=serverEnabled(id);
 const text=action==='restore'?`将设计 v${v?.version} 恢复为 v${d.version+1}。当前发布版本和两类会话不会被覆盖。`:action==='rollback'?`将当前发布切换为 ${r?.label}。仅影响后续离线运行，草稿与已生成结果保持不变。`:action==='toggle'?`${srvEnabled?'停用':'启用'}当前发布版本的执行。发布历史和报表结果仍会保留。`:`使用 ${serverPub(id)?.label||'当前发布'} 的固定快照创建一次离线运行记录。`;
 if(action==='restore'&&!v||action==='rollback'&&!r)return;
 publicationModal({restore:'恢复设计版本',rollback:'切换发布版本',toggle:srvEnabled?'停用执行':'启用执行',run:'手动运行'}[action],`<h3>${esc(p.name)}</h3><p class="publication-section">${esc(text)}</p><div id="publication-error" class="binding-error" role="alert"></div>`,btn('取消','close')+`<button type="button" class="btn primary" data-publication-action="confirm">${ico('check')}确认</button>`);
 publicationDialog={kind:'confirm',action,reportId:id,...extra,version:d.version};
 // 三次复审 §4.2：弹窗固化 reportId、目标发布、原 enabled、目标 enabled、
 // 设计版本与弹窗身份（对象引用），确认后按用户当时选择精确提交。
 if(action==='toggle'){
  publicationDialog.targetEnabled=!srvEnabled;
  publicationDialog.expectedActivePublicationId=srvPub?srvPub.publicationId:null;
  publicationDialog.expectedEnabled=!!srvEnabled;
 }else if(action==='rollback'){
  publicationDialog.expectedActivePublicationId=srvPub?srvPub.publicationId:null;
  publicationDialog.expectedActiveEnabled=srvPub?!!srvEnabled:null;
  publicationDialog.targetDesignVersion=r?r.designVersion:null;
 }else if(action==='run'){
  publicationDialog.expectedActivePublicationId=srvPub?srvPub.publicationId:null;
 }
}
function executePublicationAction(){
 const ctx=publicationDialog;if(ctx?.kind!=='confirm')return;
 if(ctx.inFlight)return;   // 三次复审 R24/R25：在途保护，双击只发一笔
 const closeFn=()=>close(),renderFn=()=>render(),toastFn=t=>toast(t);
 const error=msg=>document.querySelector('#publication-error')?.textContent!==undefined
   ? (()=>{const n=document.querySelector('#publication-error');if(n)n.textContent=msg;})()
   : toast(msg);
 const {reportId:id,action}=ctx,d=publicationDraft(id),ps=publicationState(id);
 if(ctx.version!==d.version)return error('草稿或发布状态已变化，请重新操作');
 if(action==='restore'){
  if(d.confirmed)return error('草稿已锁定，请先在设计页面开启新的编辑草稿');
  if(d.assistant&&Object.values(d.assistant).some(s=>s?.status==='processing'))return error('智能体正在处理请求，请稍后恢复');
  const v=d.versions.find(v=>v.version===Number(ctx.versionToRestore));if(!v)return error('设计版本不存在');
  // 关卡 D：历史恢复走服务端人工保存（生成新版本，旧待确认草案过期）。
  // 复审第九轮（E）：baseVersion 用**弹窗打开时**固化的版本（ctx.version），
  // 服务端按 VERSION_CONFLICT 拒绝过期恢复，而非静默按当前版本提交。
  restoreDesignFromHistory(ctx,v,error);
  return;
 }else if(action==='rollback'){return rollbackPublication(id,ctx,closeFn,renderFn,error);}
 else if(action==='toggle'){togglePublication(id,ctx,closeFn,renderFn,error,toastFn);return;}
 else if(action==='run'){runPublication(id,ctx,closeFn,renderFn,error,toastFn);return;}
 toast('操作已保存');closeFn();renderFn();
}
async function restoreDesignFromHistory(ctx,v,errorFn){
 if(ctx.inFlight)return;
 ctx.inFlight=true;
 const {reportId,versionToRestore:fromVersion,version:baseVersionAtOpen}=ctx;
 const startEpoch=sessionEpoch,startPage=page,startModal=modalEpoch;
 const cleanupOwner=()=>publicationDialog===ctx&&sessionEpoch===startEpoch&&page===startPage;
 const stillOwns=()=>cleanupOwner()&&modalEpoch===startModal;
 let template=v.template;
 try{
  if(!template){
   // 获取来源：历史 GET 只取定义，基线仍是打开弹窗时的 ctx.version（GET 不改基线）。
   const hist=await fetchReportVersion(reportId,fromVersion);
   template=hist&&hist.template;
   if(!template)throw new Error('服务端没有该历史版本的定义');
  }
  if(!stillOwns())return;
  await enqueueReportSave(reportId,template,baseVersionAtOpen,'恢复设计 v'+v.version,null,{
   restoreOfVersion:Number(fromVersion),stillOwns,cleanupOwner,
   afterSuccess:(server,owns)=>refreshRestoredPublication(reportId,server.version,owns)});
 }catch(err){
  // 服务端清理清单已由共用确认弹窗接管（取消无写入/确认重发原恢复）；
  // 冲突与失败在原弹窗以文案呈现，旧弹窗被拒绝且无额外修订。
  if(err.code==='BINDING_CLEANUP_REQUIRED'||!stillOwns())return;
  errorFn(err.code==='VERSION_CONFLICT'||err.code==='REPORT_REVISION_CONFLICT'
   ?'设计历史已变化（当前版本已推进），请重新打开发布历史再恢复':'操作失败：'+(err.message||String(err)));
 }finally{ctx.inFlight=false;}
}
async function refreshRestoredPublication(reportId,revision,owns){
 try{
  const [fresh]=await Promise.all([
   fetchReportState(reportId,{timeoutMs:5000}),
   syncPublicationServer(reportId,{strict:true,owns})]);
  if(!owns())return;
  if(fresh?.reportId!==reportId||fresh.version<revision||!Array.isArray(fresh.versions))throw new Error('草稿刷新结果不完整');
  if(state.activeReportId!==reportId){
   state.designs||={};
   Object.assign(state.designs[reportId]||={}, {template:fresh.template,version:fresh.version,
    confirmed:!!fresh.confirmed,versions:fresh.versions.map(v=>({...v,template:v.version===fresh.version?fresh.template:null}))});
   save();
  }
  close();render();toast('已恢复设计，生成 v'+revision);
 }catch{
  if(!owns())return;
  modal('恢复已提交',`<p>已生成 v${esc(String(revision))}，但刷新失败。重试只读取，不会再次恢复。</p>`,
   btn('关闭','close')+'<button type="button" id="retry-restored-publication" class="btn primary">重试刷新</button>');
  const retryEpoch=sessionEpoch,retryModal=modalEpoch,retryPage=page;
  const retryOwns=()=>sessionEpoch===retryEpoch&&modalEpoch===retryModal&&page===retryPage;
  $('#retry-restored-publication').onclick=async e=>{
   const button=e.currentTarget;button.disabled=true;
   try{await refreshRestoredPublication(reportId,revision,retryOwns);}
   finally{button.disabled=false;}
  };
 }
}
async function rollbackPublication(reportId,ctx,closeFn,renderFn,errorFn){
 ctx.inFlight=true;
 try{
  // 三次复审 R24：携带用户确认时的活动发布与启用状态；漂移由后台 409 兜底
  const res=await fetch(`/api/reports/${encodeURIComponent(reportId)}/publications/${encodeURIComponent(ctx.releaseId)}/activate?user=tester`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({enable:true,expectedActivePublicationId:ctx.expectedActivePublicationId,expectedActiveEnabled:ctx.expectedActiveEnabled})});
  const t=await res.text();let body=null;try{body=t?JSON.parse(t):null;}catch(e){}
  if(!res.ok){const d=body&&body.detail?body.detail:body;throw new Error((d&&d.message)||t.slice(0,160));}
  // 20261221 P1：严格读回；已写入但刷新失败→持续待刷新弹窗+只读刷新
  try{await syncPublicationServer(reportId,{strict:true});}
  catch(syncErr){
   if(publicationDialog===ctx){showPendingRefreshDialog(reportId,'切换到 '+body.label+' 已提交','publication-refresh');}
   return;
  }
  if(publicationDialog!==ctx)return;   // 迟到回包不得关闭新弹窗
  closeFn();renderFn();toast('已切换到 '+body.label+'（设计 v'+body.designVersion+'）');
 }catch(err){errorFn(err.message+'；请刷新核对后再试');}
 finally{ctx.inFlight=false;}
}
async function togglePublication(reportId,ctx,closeFn,renderFn,errorFn,toastFn){
 // 关卡 E + 三次复审 R24：启停走服务端 enable 字段；**精确提交用户在弹窗
 // 确认时的目标值**（不按最新状态直接取反）；携带 expected 条件由后台
 // 同事务核验（漂移 409 零落库）。toastFn 由调用方传入（原缺陷：引用未传
 // 入的 toastFn 导致停用成功反报错）。
 ctx.inFlight=true;
 try{
  const pubs=await fetch(`/api/reports/${encodeURIComponent(reportId)}/publications?user=tester`).then(r=>r.json());
  if(publicationDialog!==ctx)return;
  const act=(pubs.publications||[]).find(p=>p.active);
  if(!act)throw new Error('请先发布报表');
  if(act.publicationId!==ctx.expectedActivePublicationId){
   throw new Error('当前活动发布已变化，请刷新核对后重新确认');
  }
  const targetEnabled=!!ctx.targetEnabled;
  const res=await fetch(`/api/reports/${encodeURIComponent(reportId)}/publications/${encodeURIComponent(act.publicationId)}/activate?user=tester`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({enable:targetEnabled,expectedActivePublicationId:ctx.expectedActivePublicationId,expectedEnabled:ctx.expectedEnabled})});
  const t=await res.text();let body=null;try{body=t?JSON.parse(t):null;}catch(e){}
  if(!res.ok){const d=body&&body.detail?body.detail:body;throw new Error((d&&d.message)||t.slice(0,160));}
  // 20261221 P1：严格读回；已写入但刷新失败→待刷新弹窗+只读刷新
  try{await syncPublicationServer(reportId,{strict:true});}
  catch(syncErr){
   if(publicationDialog===ctx){showPendingRefreshDialog(reportId,'启停已提交（目标 '+(targetEnabled?'启用':'停用')+'）','publication-refresh');}
   return;
  }
  toastFn(targetEnabled?'执行已启用':'执行已停用');

 }catch(err){errorFn(err.message+'；请刷新核对后再试');}
 finally{ctx.inFlight=false;}
}
async function runPublication(reportId,ctx,closeFn,renderFn,errorFn,toastFn){
 // 三次复审 R25：用户确认运行 A、当前已切 B 时停止并提示重新确认（前端
 // 预检 + expected 字段由 T2 后端条件兜底）；正常运行只提交 A。
 ctx.inFlight=true;
 try{
  const active=await fetch(`/api/reports/${encodeURIComponent(reportId)}/publications?user=tester`).then(r=>r.json());
  if(publicationDialog!==ctx)return;
  const act=(active.publications||[]).find(p=>p.active);
  if(!act)throw new Error('请先发布报表');
  if(act.publicationId!==ctx.expectedActivePublicationId){
   throw new Error('当前活动发布已切换，请重新确认后再运行');
  }
  if(!act.enabled)throw new Error('当前发布未启用执行');
  const res=await fetch(`/api/reports/${encodeURIComponent(reportId)}/simulation-runs?user=tester`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({publicationId:act.publicationId,expectedActivePublicationId:ctx.expectedActivePublicationId})});
  const text=await res.text();let body=null;try{body=text?JSON.parse(text):null;}catch(e){}
  if(!res.ok){const d=body&&body.detail?body.detail:body;throw new Error((d&&d.message)||text.slice(0,160));}
  // 20261221 P1：严格读回；已写入但刷新失败→待刷新弹窗+只读刷新
  try{await syncPublicationServer(reportId,{strict:true});}
  catch(syncErr){
   if(publicationDialog===ctx){showPendingRefreshDialog(reportId,'运行 '+body.runId+' 已发起','run-refresh');}
   return;
  }
  toastFn('模拟运行已发起：'+body.runId+'（'+body.status+'）');
  closeFn();renderFn();
 }catch(err){errorFn(err.message);}
 finally{ctx.inFlight=false;}
}
// 20261221 P1：运行状态→展示文字/颜色；未知状态给保守占位
function runStatusTag(status){
 const map={'running':['运行中','amber'],'completed':['完成','green'],'completed_with_failures':['含失败','red'],'failed':['失败','red']};
 const pair=map[status]||['状态未知（'+String(status||'--')+'）','amber'];
 return tag(pair[0],pair[1]);
}
function publicationRunRows(){
 const id=state.activeReportId||state.policies[0]?.id;if(!id)return [];
 return serverRuns(id).slice().reverse().map(r=>[esc(r.run_id),esc(publicationRecord(id)?.name||''),'v'+(r.design_version||''),'手动（模拟）',new Date(r.created_at).toLocaleString('zh-CN'),runStatusTag(r.status),'--',publicationAction('查看快照','run-view',id,'eye',`data-run="${r.run_id}"`)]);}
document.addEventListener('click',event=>{
 const b=event.target.closest('[data-publication-action]');if(!b||b.disabled)return;const id=b.dataset.report,action=b.dataset.publicationAction;
 if(action==='publish')openPublish(id);else if(action==='history'||action==='history-tab')openPublicationHistory(id,b.dataset.tab||'design');
 else if(action==='design-view'||action==='release-view')showPublicationVersion(id,b.dataset.version,b.dataset.release);
 else if(action==='restore')confirmPublicationAction('restore',id,{version:b.dataset.version,versionToRestore:b.dataset.version});
 else if(action==='rollback')confirmPublicationAction('rollback',id,{releaseId:b.dataset.release});
 else if(action==='toggle'||action==='run')confirmPublicationAction(action,id);
 else if(action==='publication-refresh'||action==='run-refresh'){
  // 20261221 P1：只读刷新入口——零写请求，仅重新同步状态
  const target=action==='publication-refresh'?pendingRefreshReportId:id;
  publicationModal('正在刷新状态','<p class="publication-section">只读刷新中……</p>',btn('关闭','close'));
  syncPublicationServer(target,{strict:true}).then(()=>{
   publicationModal('状态已刷新','<p class="publication-ok">'+ico('circle-check')+'后台状态已读取，页面已更新。</p>',btn('关闭','close'));
   render();
  }).catch(err=>publicationModal('状态刷新仍失败',`<p class="publication-error">${ico('circle-x')}${esc(String(err.message||err))}</p><p class="publication-section">写入已确认；请稍后再试只读刷新。</p>`,btn('关闭','close')));
 }
 else if(action==='confirm')executePublicationAction();
 else if(action==='run-view'){
  // 20261221 补修：回包归属令牌——点击时取号，回包/绘图仅在仍是最新选择时
  // 应用；旧响应不得夺回界面，绘图只能在预览节点插入后发生。
  runViewSeq+=1;const myRunViewSeq=runViewSeq;
  // 三次复审 R26/R27：列表与详情按**同一 reportId+runId** 取数，淘汰对最后
  // 一次同步的全局 state.publicationRuns 的依赖（A、B 分别同步后点开 A 的
  // 记录必须仍取 A 的 runId）。旧记录缺发布走缺失占位。
  const runReportId=b.dataset.report||id;
  const r=(serverRuns(runReportId)||[]).map(x=>({id:x.run_id,reportId:runReportId,
    name:publicationRecord(runReportId)?.name||'',releaseId:x.snapshot_id,
    releaseLabel:x.label||'--（发布记录缺失）',designVersion:x.design_version})).find(x=>x.id===b.dataset.run)||null;
  // 复审第九轮（E）：从运行记录读回**已物化结果**，按原发布快照整版展示。
  // （此前把单个组件传给要求整份报表的 paper()，打开即报错。）
  // 三次复审 R26：run 记录缺失（如同步前点开/旧记录）也按 reportId+runId
  // 取数，404 走明确错误弹窗而非静默返回。
  fetch(`/api/reports/${encodeURIComponent(runReportId)}/simulation-runs/${encodeURIComponent(b.dataset.run)}?user=tester`).then(res=>{
   if(!res.ok)throw new Error('运行记录读取失败（HTTP '+res.status+'）');
   return res.json();}).then(rec=>{
   if(rec.status==='running')throw new Error('运行进行中，请稍后刷新查看结果');
   if(!rec.publication)rec.publication={label:(r&&r.releaseLabel)||'--（发布记录缺失）',
    designVersion:(r&&r.designVersion)||'--',publicationId:'--',snapshot:null};   // 缺失占位
   const comps=(rec.result&&rec.result.components)||{};
   const snapDef=rec.publication&&rec.publication.snapshot&&rec.publication.snapshot.definition;
   let resultHtml;
   if(snapDef&&Object.keys(comps).length){
    const view={...snapDef,sections:(snapDef.sections||[]).map(c=>
      comps[c.id]&&comps[c.id].materialized?comps[c.id].materialized:c)};
    // 复审第十轮（E）：渲染期间以**运行归档的逐槽结果**为临时供数，页面当前
    // 供数不得覆盖归档序列（否则旧运行详情显示当前窗口的数据）。
    const archived=new Map(Object.entries(comps).map(([cid,c])=>[cid,
      {slots:c.slotResults||{},dataIdentity:'archived-run',simulated:true,frozen:true}]));
    const prevSupply=window.reportAgentSupply;
    window.reportAgentSupply=archived;
    try{
     resultHtml=`<div id="publication-preview" class="report-result">${paper(view,false)}</div>`;
    }finally{
     // 三次复审 R26：归档临时供数在正常和异常路径都还原
     window.reportAgentSupply=prevSupply;
    }
   }else{
    resultHtml='<div class="empty">运行记录无已物化结果'+(rec.error?`：${esc(rec.error)}`:'')+'</div>';
   }
   const failures=(rec.result&&rec.result.failures)||[];
   // 三次复审 R26：catch 已在上方挂接（查询失败明确呈现）
   if(myRunViewSeq!==runViewSeq)return;   // 迟到回包：不夺回界面
   publicationModal('模拟运行 · '+(rec.publication&&rec.publication.label||r&&r.releaseLabel||'--'),
    `<p>${esc(r?r.name:'')} · 运行 ${esc(rec.run_id||b.dataset.run||'--')} · 发布 ${(rec.publication&&rec.publication.publicationId)||'--'} · 设计 v${(rec.publication&&rec.publication.designVersion)||'--'} · 状态 ${esc(rec.status)}${rec.error?` · ${esc(rec.error)}`:''}</p>`
    +(failures.length?`<section class="publication-section"><h3>失败归档</h3>${failures.map(f=>`<p class="publication-warning">${ico('triangle-alert')}${esc(f.componentId)} / ${esc(f.slotId||'--')}：${esc(f.message||'')}</p>`).join('')}</section>`:'')
    +resultHtml
    +`<details class="publication-json"><summary>运行结果 JSON</summary><pre>${esc(JSON.stringify(rec.result,null,2))}</pre></details>`,
    btn('关闭','close'));
   const previewNode=document.querySelector('#publication-preview');
   if(previewNode)drawComponentCharts(previewNode);   // 20261221：仅在节点插入后绘图
  }).catch(err=>{
   if(myRunViewSeq!==runViewSeq)return;   // 迟到失败回包不夺回界面
   // 三次复审 R26：查询失败明确呈现，不静默无响应
   publicationModal('模拟运行 · 详情读取失败',`<p class="publication-error">${ico('circle-x')}${esc(String(err.message||err))}</p><p class="publication-section">请刷新后重试；若持续失败请核对后台日志。</p>`,btn('关闭','close'));
  });
  // 20261221 补修：绘图移入回包处理内（预览节点插入后）；此处不再提前调用
 }
});
document.addEventListener('submit',event=>{if(event.target.getAttribute('id')==='publication-form'){event.preventDefault();submitPublication(event.target);}});
document.addEventListener('change',event=>{if(event.target.matches('#publication-form [name=activate]')){const enable=document.querySelector('#publication-form [name=enable]');enable.disabled=!event.target.checked;}});
document.addEventListener('input',event=>{if(event.target.closest('#publication-form'))document.querySelector('#publication-error').textContent='';});
