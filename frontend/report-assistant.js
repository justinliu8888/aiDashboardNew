'use strict';
const REPORT_ASSISTANT_MODES={component:{name:'展示设计',prompt:'描述布局、图表、文字或样式调整…'},data:{name:'数据设计',prompt:'描述数据来源、对象、测点或统计口径…'}};
let assistantScrollSaveTimer;
// 页面运行时的同步/交互代次不写入持久缓存，避免历史快照带回旧所有权。
const assistantRuntimeStates=new WeakMap();
function assistantRuntime(session){
 if(!assistantRuntimeStates.has(session))assistantRuntimeStates.set(session,{generation:0,syncSequence:0});
 return assistantRuntimeStates.get(session);
}
function assistantSessionChanged(session){assistantRuntime(session).generation++;}
function newAssistantSession(mode){return {id:crypto.randomUUID(),draft:'',scrollTop:0,pending:null,status:'idle',messages:mode==='data'?[{role:'agent',text:'请选择组件，再描述需要的数据、对象和统计范围。我会生成数据绑定草案，预览与校验后再应用。',meta:'数据设计 · 离线规则示例'}]:[]};}
function ensureReportAssistant(snapshot=state){
 snapshot.assistant||={activeMode:'component',selectedId:''};
 for(const mode of ['component','data']){
  snapshot.assistant[mode]||=newAssistantSession(mode);
  snapshot.assistant[mode].id||=crypto.randomUUID();
  if(mode==='data'&&!Array.isArray(snapshot.assistant[mode].messages))snapshot.assistant[mode].messages=newAssistantSession(mode).messages;
  if(typeof snapshot.assistant[mode].draft!=='string')snapshot.assistant[mode].draft='';
 }
 return snapshot.assistant;
}
function restoreReportAssistant(){
 const a=ensureReportAssistant();
 for(const mode of ['component','data'])if(a[mode].status==='processing'){a[mode].status='idle';if(mode==='data')a[mode].messages.push({role:'agent',text:'上次数据设计请求已中断，未自动应用任何修改。',meta:'可重新提交'});else state.messages.push({role:'agent',text:'上次展示设计请求已中断，未自动应用任何修改。',meta:'可重新提交'});}
 inspectorActiveTab=a.activeMode==='data'?'data':'component';
 selected=a.selectedId&&getDesignComponent(a.selectedId)?a.selectedId:'';
}
function resetReportAssistant(){state.assistant={activeMode:'component',selectedId:'',component:newAssistantSession('component'),data:newAssistantSession('data')};inspectorActiveTab='component';}
function cancelReportAssistantRequests(){
 const a=ensureReportAssistant();for(const mode of ['component','data']){
  assistantSessionChanged(a[mode]);
  if(a[mode].status==='processing'){a[mode].status='idle';assistantMessages(mode).push({role:'agent',text:'已切换报表，本次请求未应用。',meta:REPORT_ASSISTANT_MODES[mode].name+' · 请求已取消'});}
  a[mode].activeStream=null;
 }
}
function activeAssistantMode(){return selected&&getDesignComponent()?inspectorActiveTab:'component';}
function assistantMessages(mode){return mode==='component'?state.messages:ensureReportAssistant().data.messages;}
function assistantContext(mode=activeAssistantMode(),targetId=selected){
 const component=targetId&&getDesignComponent(targetId);
 return {
  mode,
  reportId:state.activeReportId||'',
  version:state.version,
  targetId:component?.id||'',
  targetLabel:component?.title||'整份报表'
 };
}
function appendAssistantMessage(mode,text,meta='',role='agent',context=assistantContext(mode)){
 assistantMessages(mode).push({id:crypto.randomUUID(),role,text,meta,context:{mode,reportId:context.reportId,version:context.version,targetId:context.targetId,targetLabel:context.targetLabel}});
}
function rememberAssistantUI(){
 const mode=activeAssistantMode(),a=ensureReportAssistant(),input=document.querySelector('#chat-input'),messages=document.querySelector('.chat-messages');
 if(input&&input.dataset.mode===mode)a[mode].draft=input.value;
 if(messages?.dataset.mode===mode)a[mode].scrollTop=messages.scrollTop;
 a.activeMode=inspectorActiveTab;a.selectedId=selected;
}
function switchAssistantMode(mode){
 rememberAssistantUI();inspectorActiveTab=mode;ensureReportAssistant().activeMode=mode;save();refreshComponentInspector();refreshReportAssistant();
}
function pendingAssistantStale(pending){return !pending||pending.reportId!==(state.activeReportId||'')||pending.baseVersion!==state.version||(pending.targetId&&!getDesignComponent(pending.targetId));}
function assistantProposalReviewError(mode,proposalId){
 const session=ensureReportAssistant()[mode],proposal=session.pending;
 if(!proposal||proposal.id!==proposalId||pendingAssistantStale(proposal)){
  return '草案或报表版本已变化，请重新打开草案预览。';
 }
 if(session.status==='processing')return '正在生成新草案，请等待完成后再预览。';
 return '';
}
function assistantDetachedNotice(mode){const records=state.template?.detachedBindings||[];return mode==='data'&&records.length?`<div class="assistant-warning">${records.length} 项已删除组件的绑定待处理：${records.map(r=>esc(r.ownerTitle)).join('、')}。可在版本历史中恢复组件。</div>`:'';}
function reportAssistantMarkup(){
 const mode=activeAssistantMode(),a=ensureReportAssistant(),session=a[mode],context=assistantContext(mode),processing=session.status==='processing',pending=session.pending,stale=pending&&pendingAssistantStale(pending);
 const bootPending=!bootReady;
 const modeBlocked=mode==='component'&&modeUnavailable();
 const blocked=state.confirmed||processing||bootPending||modeBlocked;
 const prompts=mode==='data'?['昨天运行温度平均值','最近7天运行压力最大值','告警数量按状态统计']:state.template?['改成柱状图','回到结构设计','解释图表区别']:['生成机房能耗日报','生成设备异常周报'];
 const modeTag=serverModeInfo
   ?(modeUnavailable()
     ?tag('真实模型未配置','amber')
     :tag((serverModeInfo.agentImpl==='real'?'真实模型 · ':'规则演示 · ')+(serverModeInfo.agentImpl==='real'?serverModeInfo.model:'模拟供数'),serverModeInfo.agentImpl==='real'?'green':''))
   :tag('连接后台中…','');
 return `<div class="chat-head"><div class="agent-name"><span class="agent-mark">${ico(mode==='data'?'database':'sparkles')}</span>报表设计助手 ${modeTag}<button type="button" class="icon" data-assistant-action="mode-refresh" title="重新检查运行模式" aria-label="重新检查运行模式">${ico('refresh-cw')}</button></div><div class="assistant-mode-line"><strong data-assistant-mode="${mode}">${REPORT_ASSISTANT_MODES[mode].name}会话</strong><span>${state.confirmed?'已锁定':processing?'正在生成草案':'等待输入'}</span></div><div class="assistant-target">${ico('crosshair')}<span>当前目标：${esc(context.targetLabel)}</span></div></div><div class="chat-messages" data-mode="${mode}" aria-live="polite">${assistantDetachedNotice(mode)}${assistantMessages(mode).map(m=>`<div class="message ${m.role}"><div class="speaker">${m.role==='user'?'你':REPORT_ASSISTANT_MODES[mode].name+'智能体'}${m.context?`<small>${esc(m.context.targetLabel)} · v${m.context.version}</small>`:''}</div>${esc(m.text)}${m.meta?`<div class="message-meta">${esc(m.meta)}</div>`:''}</div>`).join('')}${pending?`<div class="assistant-proposal ${stale?'stale':''}"><div class="row between"><strong>${mode==='data'?'数据绑定草案':'展示设计草案'}</strong>${tag(stale?'已过期':'待确认',stale?'amber':'green')}</div><p>${esc(pending.summary)}</p><small>目标：${esc(pending.targetLabel)} · 基于 v${pending.baseVersion}</small>${pending.warning?`<p class="assistant-warning">${esc(pending.warning)}</p>`:''}${stale?'<p class="assistant-warning">报表或目标已变化，请重新生成草案。</p>':''}<div class="assistant-proposal-actions"><button type="button" class="btn small" data-assistant-action="review" data-mode="${mode}" ${stale||processing||state.confirmed?'disabled':''}>${ico('eye')}预览草案</button><button type="button" class="icon" data-assistant-action="regenerate" data-mode="${mode}" title="重新生成草案" aria-label="重新生成${REPORT_ASSISTANT_MODES[mode].name}草案" ${processing||state.confirmed?'disabled':''}>${ico('refresh-cw')}</button><button type="button" class="icon" data-assistant-action="discard" data-mode="${mode}" title="放弃草案" aria-label="放弃${REPORT_ASSISTANT_MODES[mode].name}草案" ${processing||state.confirmed?'disabled':''}>${ico('trash-2')}</button></div></div>`:''}${session.lastFailed&&!processing?`<div class="assistant-proposal stale"><div class="row between"><strong>生成失败</strong>${tag('可重试','amber')}</div><p>${esc(session.lastFailed.error||'本轮生成失败，报表未修改。')}</p>${session.lastFailed.reason?`<p class="assistant-warning">${esc(session.lastFailed.reason)}</p>`:''}<div class="assistant-proposal-actions"><button type="button" class="btn small" data-assistant-action="retry" data-mode="${mode}">${ico('refresh-cw')}重试</button></div></div>`:''}${session.handoff?`<div class="assistant-handoff"><span>${esc(session.handoff.reason)}</span><button type="button" class="btn small" data-assistant-action="handoff" data-mode="${mode}">${ico('arrow-right-left')}转到${REPORT_ASSISTANT_MODES[session.handoff.mode].name}</button></div>`:''}</div>${renderAgentDebugPanels(mode,session)}<div class="chat-compose"><div class="quick-prompts">${prompts.map(text=>`<button data-action="prompt" data-prompt="${esc(text)}" ${blocked?'disabled':''}>${esc(text)}</button>`).join('')}</div>${modeBlocked?`<div class="assistant-warning">真实模型缺少配置：${esc((serverModeInfo.missingConfig||[]).join('、')||'REPORT_LLM_API_KEY')} 未设置，已暂停生成；页面设计与已有草案保留。</div>`:''}${bootPending?'<div class="assistant-warning">正在初始化后台连接，请稍候…</div>':''}<form id="chat-form" class="compose-box"><textarea id="chat-input" data-mode="${mode}" aria-label="向报表助手输入需求" placeholder="${modeBlocked?'真实模型缺少配置':state.confirmed?'当前模板已确认':REPORT_ASSISTANT_MODES[mode].prompt}" ${blocked?'disabled':''}>${esc(session.draft)}</textarea><div class="compose-foot"><span>Enter 发送 · Shift+Enter 换行</span><button class="btn small primary" aria-label="发送消息" ${blocked?'disabled':''}>${ico('arrow-up')}</button></div></form></div>`;
}
// Live events use camelCase; stored events keep their SQL fields and tool metadata.
function agentTraceStep(e,elapsedMs){
 const meta=e.meta||{},code=e.errorCode||e.error_code||meta.errorCode,message=e.errorMessage||e.error_message||meta.errorMessage;
 const stage=e.renderStage||meta.renderStage,type=e.exceptionType||meta.exceptionType,reason=e.reason||meta.reason;
 const duration=e.durationMs??e.duration_ms;
 const parts=[e.summary,code,message,stage&&`渲染阶段：${stage}`,stage&&Number.isFinite(duration)&&`渲染耗时：${duration}ms`,type,reason];
 return {stage:e.stage,status:e.status||'ok',summary:[...new Set(parts.filter(Boolean))].join(' · '),elapsedMs};
}
function renderAgentDebugPanels(mode,session){
 if(mode!=='component')return '';
 const active=session.activeStream;
 const trace=active?active:session.lastTrace;
 const stages=trace&&trace.stages?trace.stages:[];
 const label=active?'进行中':(trace&&trace.traceId?'已结束':'待发送');
 const traceIdLine=trace&&trace.traceId?`<div class="agent-trace-id">traceId：<code>${esc(trace.traceId)}</code>${!active?'<button type="button" class="btn small" data-assistant-action="trace-reload">从服务载入</button>':''}</div>`:'';
 const traceRows=stages.length
  ?stages.map(s=>`<div class="agent-trace-row"><span class="agent-trace-stage">${esc(s.stage)}</span><span class="agent-trace-status ${esc(s.status)}">${esc(s.status)}</span><span class="agent-trace-summary">${esc(s.summary||'')}</span><span class="agent-trace-ms">${Number.isFinite(s.elapsedMs)?s.elapsedMs+'ms':''}</span></div>`).join('')
  :'<div class="agent-trace-empty">暂无阶段记录</div>';
 const outputText=active?active.output:(session.lastOutput||'');
 const outputStatus=agentOutputStatus(active,outputText);
 return `${renderWorkspaceSplitter("diagnostics")}<div class="agent-debug-panels" id="design-diagnostics" data-streaming="${Boolean(active)}"><details class="agent-panel" data-panel="trace"><summary>Debug Trace ${tag(label,stages.length&&!active?'green':'')}</summary><div class="agent-panel-body" data-trace-body>${traceIdLine}${traceRows}</div></details><details class="agent-panel" data-panel="output" ${active?'open':''}><summary>模型输出 <span class="agent-panel-output-status" data-output-status>${esc(outputStatus)}</span></summary><pre class="agent-panel-body" data-output-body>${esc(outputText)}</pre></details></div>`;
}
function agentOutputStatus(active,outputText){
 if(!active)return outputText?'本轮输出':'等待模型输出';
 return active.stages.at(-1)?.summary||'正在连接后台…';
}
function updateAgentPanels(session){
 const root=document.querySelector('.design-inspector .chat-panel');
 if(!root)return;
 const traceBody=root.querySelector('[data-trace-body]'),outputBody=root.querySelector('[data-output-body]'),outputStatus=root.querySelector('[data-output-status]');
 const active=session.activeStream;
 const trace=active?active:session.lastTrace;
 if(traceBody&&trace){
  const stages=trace.stages||[];
  const traceIdLine=trace.traceId?`<div class="agent-trace-id">traceId：<code>${esc(trace.traceId)}</code></div>`:'';
  traceBody.innerHTML=traceIdLine+(stages.length?stages.map(s=>`<div class="agent-trace-row"><span class="agent-trace-stage">${esc(s.stage)}</span><span class="agent-trace-status ${esc(s.status)}">${esc(s.status)}</span><span class="agent-trace-summary">${esc(s.summary||'')}</span><span class="agent-trace-ms">${Number.isFinite(s.elapsedMs)?s.elapsedMs+'ms':''}</span></div>`).join(''):'<div class="agent-trace-empty">暂无阶段记录</div>');
 }
 if(outputBody)outputBody.textContent=active?active.output:(session.lastOutput||'');
 if(outputStatus)outputStatus.textContent=agentOutputStatus(active,session.lastOutput);
}
function ownedEnvelope(ctx,envelope){
 // 归属核对（R4.2/4.3）：clientMessageId 与 reportId 必须匹配；
 // sessionEpoch 由服务端信封携带时才参与判定（切报表后旧流不得写入）。
 if(!envelope||!ctx)return false;
 if(envelope.clientMessageId!==ctx.clientMessageId)return false;
 if(envelope.reportId&&envelope.reportId!==ctx.reportId)return false;
 if(envelope.sessionEpoch!==undefined&&envelope.sessionEpoch!==ctx.sessionEpoch)return false;
 return true;
}
function handleStreamEvent(mode,session,envelope,event,ctx){
 if(event==='final'||event==='error'){
  if(!ownedEnvelope(ctx,envelope))return;
 }else if(!ownedEnvelope(ctx,envelope))return;
 if(ctx.traceId&&envelope.traceId&&envelope.traceId!==ctx.traceId)return;
 // 页面所有权（S6/S9）：切报表后旧 SSE 不得写入当前页面；
 // session 对象被更换（reset/恢复）时同样丢弃，写入只认当前有效 session。
 if(!assistantCtxOwned(ctx))return;
 if(session!==ensureReportAssistant()[ctx.mode])return;
 assistantSessionChanged(session);
 if(!ctx.traceId)ctx.traceId=envelope.traceId;
 if(event==='stage'){
  ctx.stages.push(agentTraceStep(envelope.data,envelope.elapsedMs));
  if(envelope.requestId)ctx.requestId=envelope.requestId;
  updateAgentPanels(session);
 }else if(event==='model_output_delta'){
  ctx.output+=(envelope.data&&envelope.data.text)||'';
  updateAgentPanels(session);
 }else if(event==='final'){
  if(ctx.finalApplied)return;
  ctx.finalApplied=true;
  session.lastTrace={traceId:envelope.traceId||ctx.traceId,stages:ctx.stages.slice()};
  session.lastOutput=ctx.output;
  const result=envelope.data.result;
  session.status='idle';session.activeStream=null;
  if(result&&result.status==='FAILED'){
   session.lastFailed={text:ctx.text,mode:ctx.mode,targetId:ctx.targetId,
    error:result.reply||'本轮生成失败',reason:(result.failure&&result.failure.reason)||'',
    code:(result.failure&&result.failure.code)||'',traceId:result.traceId||ctx.traceId};
   appendAssistantMessage(mode,result.reply||'本轮生成失败，报表未修改。','失败 · 可重试','agent');
  }else{
   applyChatResponse(mode,session,result,ctx.text,ctx.targetId);
  }
  save();refreshReportAssistant(true);
 }else if(event==='error'){
  session.status='idle';session.activeStream=null;
  session.lastTrace={traceId:envelope.traceId||ctx.traceId,stages:ctx.stages.slice()};
  session.lastOutput=ctx.output;
  session.lastFailed={text:ctx.text,mode:ctx.mode,targetId:ctx.targetId,
   error:(envelope.data&&envelope.data.message)||'流式请求失败',code:(envelope.data&&envelope.data.code)||'',traceId:envelope.traceId||ctx.traceId};
  appendAssistantMessage(mode,(envelope.data&&envelope.data.message)||'流式请求失败','错误 '+((envelope.data&&envelope.data.code)||''),'agent');
  save();refreshReportAssistant(true);
 }
}
// P03（20261215复审）：统一的「该回包是否仍属于当前页面执行」检查。
// 核对 reportId + sessionEpoch（A→B→A 靠 sessionEpoch 区分，不能只比 reportId）。
// 在每个 await 返回后及 catch/error 分支、写当前页面状态前调用。
function assistantCtxOwned(ctx){
 return !!(ctx&&state.activeReportId===ctx.reportId&&sessionEpoch===ctx.sessionEpoch
  &&ensureReportAssistant()[ctx.mode]?.activeStream===ctx);
}
// 过期ctx只收尾自己的引用，不清新请求的activeStream/status
function assistantReleaseStaleCtx(session,ctx){
 if(session.activeStream===ctx)session.activeStream=null;
}
async function reconcileAfterStreamLost(mode,session,ctx){
 // EOF 无 final / 传输中断：先按本次固定身份查权威状态，不盲目重发（R5.11/S9）。
 if(!assistantCtxOwned(ctx)){
  // R24：过期执行只清自己的引用，不改写当前执行的 status（只清自身目标）
  assistantReleaseStaleCtx(session,ctx);
  return;
 }
 let record=null;
 try{
  record=await fetchRequestByMessage(ctx.reportId,ctx.clientMessageId);
 }catch(err){
  // P03：await后（及错误分支）写页面前必须复核归属；过期只收尾自己
  if(!assistantCtxOwned(ctx)){assistantReleaseStaleCtx(session,ctx);return;}
  assistantSessionChanged(session);
  session.status='idle';session.activeStream=null;
  session.lastFailed={text:ctx.text,mode:ctx.mode,targetId:ctx.targetId,
   error:'连接中断且状态核对失败：'+err.message,code:'',traceId:err.traceId||''};
  appendAssistantMessage(mode,'连接中断且状态核对失败：'+err.message,'结果核对失败','agent');
  save();
  if(activeAssistantMode()===mode)refreshReportAssistant(true);
  return;
 }
 // P03：await fetchRequestByMessage 返回后复核归属（此前仅await前查一次）
 if(!assistantCtxOwned(ctx)){assistantReleaseStaleCtx(session,ctx);return;}
 assistantSessionChanged(session);
 if(record.status==='COMPLETED'||record.status==='WAITING_CLARIFICATION'){
   const result=record.result||{status:record.status,reply:'（结果已恢复）',requestId:record.requestId};
   if(record.question&&!result.question)result.question=record.question;
   result.traceId=record.traceId;
   session.status='idle';session.activeStream=null;
   session.lastTrace={traceId:record.traceId,stages:ctx.stages.slice()};
   session.lastOutput=ctx.output;
   applyChatResponse(mode,session,result,ctx.text,ctx.targetId);
  }else if(record.status==='PROCESSING'){
   session.status='idle';session.activeStream=null;
   appendAssistantMessage(mode,'连接中断，该请求仍在后台处理中；可稍后用"重试"核对结果。','结果核对 · 处理中','agent');
  }else{
   session.status='idle';session.activeStream=null;
   session.lastFailed={text:ctx.text,mode:ctx.mode,targetId:ctx.targetId,
    error:'连接中断，后台已停止该请求（'+record.status+'）；可重新生成。',code:record.status,traceId:record.traceId};
   appendAssistantMessage(mode,'连接中断，后台已停止该请求；可重新生成。','结果核对 · '+record.status,'agent');
  }
 save();
 if(activeAssistantMode()===mode)refreshReportAssistant(true);
}
function refreshReportAssistant(scrollEnd=false){
 const root=document.querySelector('.design-inspector .chat-panel');if(!root)return;
 const previousPanels=root.querySelector('.agent-debug-panels');
 root.innerHTML=reportAssistantMarkup();icons();
 const panels=root.querySelector('.agent-debug-panels');
 if(previousPanels&&panels){
  const startedStreaming=panels.dataset.streaming==='true'&&previousPanels.dataset.streaming==='false';
  for(const panel of panels.querySelectorAll('details')){
   if(startedStreaming&&panel.dataset.panel==='output')continue;
   panel.open=previousPanels.querySelector(`[data-panel="${panel.dataset.panel}"]`).open;
  }
 }
 const node=root.querySelector('.chat-messages'),session=ensureReportAssistant()[activeAssistantMode()];
 node.scrollTop=scrollEnd?node.scrollHeight:session.scrollTop;
}
async function sendReportAssistant(text,{mode=activeAssistantMode(),targetId=selected}={}){
 text=text.trim();
 // 发起时捕获：来源报表、页面代次、目标与原文（§3.3-1，第一个 await 之前）。
 const sourceReportId=state.activeReportId;
 const epochAtStart=sessionEpoch;
 const targetAtStart=targetId;
 if(!text)return;
 if(!bootReady){toast('正在初始化后台连接，请稍候');return;}
 if(mode!=='component'){appendAssistantMessage(mode,'首版仅启用展示设计会话；数据设计将在接入真实数据时上线。','阶段说明');save();refreshReportAssistant(true);return;}
 if(modeUnavailable()){appendAssistantMessage(mode,'真实模型缺少配置：'+((serverModeInfo.missingConfig||[]).join('、')||'REPORT_LLM_API_KEY')+' 未设置，已暂停生成。','模式检查');save();refreshReportAssistant(true);return;}
 if(state.confirmed){return;}
 // P04：待答问题已恢复原目标时，补答按问题归属发送（不改当前选区归属，
 // 也不因刷新后选区未恢复而拦截补答）；非补答场景仍要求先选目标。
 // 注意：此处位于函数内 const session 声明之前，必须走 ensureReportAssistant() 取实时会话（TDZ）
 if(mode==='component'&&(!targetId||!getDesignComponent(targetId))){
  const pendingNow=ensureReportAssistant()[mode]&&ensureReportAssistant()[mode].pendingQuestion;
  if(pendingNow&&pendingNow.targetId&&getDesignComponent(pendingNow.targetId)){
   targetId=pendingNow.targetId;
  }
 }
 if(!targetId||!getDesignComponent(targetId)){appendAssistantMessage(mode,'请先在画布上选中一个组件，再描述展示需求。','需要目标');save();refreshReportAssistant(true);return;}
 // R06：同来源准备未完成时，相同上下文的重复发送直接忽略（只接受一次操作）。
 if(assistantPrepareBusy(sourceReportId,text))return;
 assistantSessionChanged(ensureReportAssistant()[mode]);

 // §3.1：统一「取得服务端身份并就绪」——导入/映射解析、保存屏障、权威绑定、会话恢复。
 const prepared=await prepareReportForAssistant(sourceReportId,{epoch:epochAtStart});
 // 页面所有权：准备期间切报表/刷新代次 → 本次发送结束（旧操作不写当前页面）。
 if(sessionEpoch!==epochAtStart)return;
 if(!prepared.ok){
  // S5/S8：0 次聊天；输入与来源保留；原因明确展示。
  const session=ensureReportAssistant()[mode];
  const reasonLabel={unsaved:'未保存屏障','source-conflict':'导入冲突','local-changed':'本地内容有新修改','page-left':'已切换页面'}[prepared.reason]||'准备失败';
  const detail=prepared.message||reasonLabel;
  if(prepared.reason!=='page-left'){
   appendAssistantMessage(mode,detail,reasonLabel+(prepared.code?(' · '+prepared.code):''),'agent');
   if(mode==='component'){
    const compose=document.querySelector('#chat-input');
    if(compose&&!compose.value)compose.value=text;
    session.draft=session.draft||text;
   }
   save();
   if(activeAssistantMode()===mode)refreshReportAssistant(true);
  }
  return;
 }
 // 所有权复核：仅当当前页面仍持有准备结果身份与代次时才发送（S6）。
 if(state.activeReportId!==prepared.reportId||sessionEpoch!==prepared.epoch)return;
 // §3.1：准备成功后重新取得当前 session，避免持有已过期的对象。
 const session=ensureReportAssistant()[mode];
 if(session.status==='processing')return;
 // S3：绑定后核对目标仍存在、模式可用、设计可编辑。
 if(state.confirmed){
  appendAssistantMessage(mode,'当前模板已确认锁定，不能继续生成草案；如需修改请先解锁。','已锁定','agent');
  save();if(activeAssistantMode()===mode)refreshReportAssistant(true);
  return;
 }
 if(!targetId||!getDesignComponent(targetId)){
  appendAssistantMessage(mode,'服务端最新定义中已找不到所选组件，请重新选择组件后再发送。','目标已变化','agent');
  session.draft=session.draft||text;
  save();if(activeAssistantMode()===mode)refreshReportAssistant(true);
  return;
 }

 const context=assistantContext(mode,targetId);
 const clientMessageId='msg-'+crypto.randomUUID();
 const pendingQuestion=session.pendingQuestion;
 // 消息身份在上下文就绪后创建一次（S9）；此时才清空输入。
 assistantSessionChanged(session);
 session.draft='';session.status='processing';session.handoff=null;session.lastFailed=null;
 const ctx={reportId:prepared.reportId,targetId,targetLabel:context.targetLabel,
  clientMessageId,sessionEpoch:prepared.epoch,mode,text,stages:[],output:'',traceId:null,finalApplied:false};
 session.activeStream=ctx;
 appendAssistantMessage(mode,text,pendingQuestion?'回复澄清':'','user',context);
 save();refreshReportAssistant(true);
 await streamComponentChat(prepared.reportId,
  pendingQuestion
   ?{message:text,clientMessageId,clarification:{requestId:pendingQuestion.requestId,questionId:pendingQuestion.questionId,field:pendingQuestion.field||'answer',value:text}}
   :{message:text,clientMessageId,targetId},
  {
   onEvent:(envelope,event)=>handleStreamEvent(mode,session,envelope,event,ctx),
   onHttpError:(err)=>{
    // P03：HTTP错误分支写页面前核对归属；过期ctx只收尾自己的引用
    if(!assistantCtxOwned(ctx)){assistantReleaseStaleCtx(session,ctx);return;}
    assistantSessionChanged(session);
    session.status='idle';session.activeStream=null;
    session.lastFailed={text,mode,targetId,error:err.message,code:err.code,traceId:err.traceId};
    appendAssistantMessage(mode,err.message,'错误 '+err.code+(err.traceId?(' · trace '+err.traceId):''),'agent');
    save();refreshReportAssistant(true);
   },
   onNetworkError:()=>{
    if(ctx.finalApplied)return;
    reconcileAfterStreamLost(mode,session,ctx);
   },
   onComplete:()=>{
    if(!ctx.finalApplied&&!session.activeStream)return; // 已由其他分支收尾
    if(!ctx.finalApplied){
     // EOF 仍无 final/error：按本次固定身份进入结果核对（S9）。
     reconcileAfterStreamLost(mode,session,ctx);
    }
   },
   onParseError:(evt)=>{
    // P03：解析错误分支同样核对归属，旧请求的解析错误不得写入新页面
    if(!assistantCtxOwned(ctx)){assistantReleaseStaleCtx(session,ctx);return;}
    assistantSessionChanged(session);
    appendAssistantMessage(mode,'收到无法解析的流事件，已进入结果核对。','流解析错误','agent');
   },
  });
}
function assistantPrepareBusy(sourceReportId,text){
 return prepareInFlight.has(sourceReportId);
}
function applyChatResponse(mode,session,result,requestText,fallbackTarget){
 assistantSessionChanged(session);
 const targetId=result.proposal?result.proposal.targetId:fallbackTarget;
 const context=assistantContext(mode,targetId);
 session.status='idle';
 session.pendingQuestion=null;
 if(result.reply)appendAssistantMessage(mode,result.reply,result.status==='WAITING_CLARIFICATION'?'需要补充信息':result.proposal?'展示设计草案 · 模拟数据':'服务端回复','agent',context);
 if(result.traceId)session.lastTraceId=result.traceId;
 if(result.question)session.pendingQuestion={requestId:result.requestId,...result.question};
 if(result.proposal){
  session.pending={id:result.proposal.proposalId,revision:result.proposal.proposalRevision,mode,reportId:state.activeReportId,baseVersion:result.proposal.baseVersion,targetId:result.proposal.targetId,targetLabel:result.proposal.targetLabel,summary:result.proposal.summary,requestText,simulated:true,idempotencyKey:'idem-'+crypto.randomUUID()};
 }
 if(result.status==='FAILED'){
  session.lastFailed={text:requestText,mode,targetId,error:result.reply||'本轮生成失败，报表未修改。'};
 }
}
async function applyDisplayAssistantDraft(proposalId){
 const session=ensureReportAssistant().component,p=session.pending;
 if(state.confirmed)return;
 const error=assistantProposalReviewError('component',proposalId);
 if(error){
  const notice=document.querySelector('#assistant-review-error');
  if(notice)notice.textContent=error;
  return;
 }
 // 关卡 D：使用弹窗打开时固化的确认上下文（不取会话里的当前修订）。
 // 复审第九轮（D）：Apply 回包绑定原报表及页面代次——等待期间切报表则丢弃，
 // 不改动新页面（服务端应用本身不受影响，可从原报表刷新读回）。
 const ridAtApply=state.activeReportId,epochAtApply=sessionEpoch;
 const ctx=window.__assistantApplyContext||{};
 if(ctx.proposalId!==proposalId||ctx.verified!==true){
  const notice=document.querySelector('#assistant-review-error');
  if(notice)notice.textContent='预览尚未通过渲染验证，请重新打开预览完成验证后再应用。';
  return;
 }
 const applyRevision=ctx.proposalId===proposalId?ctx.revision:p.revision;
 const applyBase=ctx.proposalId===proposalId?ctx.baseVersion:p.baseVersion;
 const applyKey=ctx.proposalId===proposalId?ctx.idempotencyKey:('apply-'+proposalId+'-r'+p.revision+'-'+p.baseVersion);
 assistantSessionChanged(session);
 try{
  const receipt=await applyProposalDraft(ridAtApply,p.id,{proposalRevision:applyRevision,baseVersion:applyBase,idempotencyKey:applyKey});
  if(state.activeReportId!==ridAtApply||sessionEpoch!==epochAtApply)return;
  const server=await fetchReportState(ridAtApply);
  // 复审第十轮（D）：Apply 正常成功后，**其后的报表 GET 回包期间**切报表——
  // A 的定义回包不得写入 B 的页面/会话（否则旧报表内容覆盖新页面）。
  if(state.activeReportId!==ridAtApply||sessionEpoch!==epochAtApply)return;
  assistantSessionChanged(session);
  applyServerReportState(server);
  if(ensureReportAssistant().component!==session)assistantSessionChanged(ensureReportAssistant().component);
  session.pending=null;session.pendingQuestion=null;step=4;
  if(selected&&!getDesignComponent(selected))selected='';
  appendAssistantMessage('component',receipt.changed?('展示草案已应用，生成 v'+receipt.appliedVersion+'。'):'候选与当前版本一致，未生成新版本。',receipt.changed?'共享报表版本已更新 · 模拟供数已关联':'无实质变化','agent',{...assistantContext('component'),targetId:p.targetId,targetLabel:p.targetLabel});
  save();close();render();
 }catch(err){
  const notice=document.querySelector('#assistant-review-error');
  if(notice)notice.textContent=err.message;else toast(err.message);
  if(['STALE_REVISION','BASELINE_CONFLICT','PROPOSAL_NOT_FOUND','REVISION_NOT_FOUND'].includes(err.code))await syncAgentSession();
  if(activeAssistantMode()==='component')refreshReportAssistant(true);
 }
}
async function reviewAssistantProposal(mode){
 const p=ensureReportAssistant()[mode].pending;if(!p||state.confirmed||assistantProposalReviewError(mode,p.id))return;
 if(mode!=='component'){openBindingEditor({proposal:p});return;}
 // 复审第九轮（D）：预览回包绑定原报表及页面代次——等待期间切报表则丢弃。
 const ridAtPreview=state.activeReportId,epochAtPreview=sessionEpoch;
 let preview;
 try{preview=await previewProposal(state.activeReportId,p.id,p.revision);}
 catch(err){toast(err.message);return;}
 if(state.activeReportId!==ridAtPreview||sessionEpoch!==epochAtPreview)return;
 // P1（第三轮复审）：弹窗渲染用**局部** supply map（拷贝正式条目+覆盖本目标），
 // 绝不写入正式画布共用的 window.reportAgentSupply——弹窗打开期间画布一旦
 // 重画仍读正式供数；确认成功后由 applyServerReportState 从服务器刷新。
 const _prevMap=window.reportAgentSupply instanceof Map?window.reportAgentSupply:new Map();
 const _localMap=new Map(_prevMap);
 _localMap.set(preview.targetId,{slots:(preview.supply&&preview.supply.results)||{},window:preview.supply&&preview.supply.window,dataIdentity:preview.supply&&preview.supply.dataIdentity,generatorVersion:preview.supply&&preview.supply.generatorVersion,simulated:true});
 window.__previewSupplyBackup={prevMap:_prevMap,localMap:_localMap,applied:false};
 // 关卡 D（复审第七轮）：确认上下文在弹窗打开时固化——r2 后到时按钮仍提交
 // r1 并被服务端以 STALE_REVISION 拒绝，而不是静默改提交 r2。
 const verified=preview.verification?.status==='rendered'&&preview.verification?.verified===true;
 window.__assistantApplyContext={proposalId:preview.proposalId,revision:preview.proposalRevision,baseVersion:preview.baseVersion,targetId:preview.targetId,verified,idempotencyKey:'apply-'+preview.proposalId+'-r'+preview.proposalRevision+'-'+preview.baseVersion};
 window.reportAgentSupply=_localMap;
 const t=clone(state.template);
 const idx=t.sections.findIndex(c=>c.id===preview.targetId);
 if(idx>=0)t.sections[idx]=preview.componentAfter;
 const _v=preview.verification||{};const _vTag=_v.status==='rendered'?'<span class="badge green">真实渲染已验证</span>':_v.status==='skipped'?'<span class="badge amber">渲染未验证（未配置渲染器）</span>':_v.status==='failed'?'<span class="badge red">渲染验证失败</span>':'';
 const warnings=(preview.warnings||[]).map(w=>w==='RENDERER_NOT_CONFIGURED'?'后台渲染验证尚未启用，请启用后重新打开预览。':w);
 modal('展示设计草案 · 模拟数据',`<div class="assistant-review-meta">${_vTag}${esc(preview.summary||p.summary)} · 基于 v${preview.baseVersion} · 修订 r${preview.proposalRevision} · 数据来源：${preview.supply&&preview.supply.simulated?'程序模拟供数':'无供数'}${preview.dependencyImpacts&&preview.dependencyImpacts.length?` · 绑定影响 ${preview.dependencyImpacts.length} 项`:''}</div>${warnings.length?`<p class="assistant-warning">${esc(warnings.join('；'))}</p>`:''}<div id="assistant-display-preview" class="report-result">${paper(t,false)}</div><div id="assistant-review-error" class="binding-error" role="alert">${verified?'':'预览尚未通过渲染验证，暂不能应用。请重新打开预览完成验证。'}</div>`,btn('取消','close')+`<button type="button" class="btn primary" data-assistant-action="apply-display" data-proposal-id="${esc(p.id)}" ${verified?'':'disabled title="通过渲染验证后才能应用"'}>${ico('check')}应用展示草案</button>`);
 document.querySelector('.modal').classList.add('assistant-review-dialog');drawComponentCharts(document.querySelector('#assistant-display-preview'));
 window.reportAgentSupply=_prevMap;
}
async function syncAgentSession(reportId){
 reportId=reportId||state.activeReportId;
 if(!reportId)return;
 // R24：捕获页面代次——await返回后复核；旧同步（A→B→A）不得覆盖新页面状态。
 const epochAtSync=sessionEpoch;
 const sessionAtSync=ensureReportAssistant().component;
 const runtime=assistantRuntime(sessionAtSync);
 const sequence=++runtime.syncSequence,generation=runtime.generation;
 try{
  const view=await fetchAgentSession(reportId);
  // R24：await后复核 reportId+sessionEpoch（此前只比reportId）。
  if(state.activeReportId!==reportId||sessionEpoch!==epochAtSync
    ||ensureReportAssistant().component!==sessionAtSync
    ||runtime.syncSequence!==sequence||runtime.generation!==generation)return;
  state.messages=view.messages.filter(m=>m.role==='user'||m.role==='agent').map(m=>({role:m.role,text:m.content,meta:'',context:null}));
  const session=ensureReportAssistant().component;
  const pendingView=view.pendingProposal;
  if(pendingView&&pendingView.status==='WAITING_CONFIRMATION'){
   if(!session.pending||session.pending.id!==pendingView.proposalId||session.pending.revision!==pendingView.proposalRevision){
    session.pending={id:pendingView.proposalId,revision:pendingView.proposalRevision,mode:'component',reportId,baseVersion:pendingView.baseVersion,targetId:pendingView.targetId,targetLabel:(getDesignComponent(pendingView.targetId)?.title)||pendingView.targetId,summary:pendingView.summary||'',requestText:pendingView.summary||'',simulated:true,idempotencyKey:'idem-'+crypto.randomUUID()};
   }
  }else if(session.pending){session.pending=null;}
  // P04（20261215复审）：当前澄清问题的权威恢复/清理。
  // - 服务端 activeRequest=WAITING_CLARIFICATION：按权威恢复 request/question/target/base
  //   （本地缓存可能已有同一问题：以权威questionId为准补全，不覆盖用户已答状态之外的字段）；
  // - 权威任务已完成/过期/无活动请求：清理本地旧pendingQuestion（已终态问题不复活，
  //   不从最后聊天文本猜questionId）。
  const activeView=view.activeRequest;
  if(activeView&&activeView.status==='WAITING_CLARIFICATION'&&activeView.question){
   const q=activeView.question;
   // R24：同questionId也按权威补全字段（缓存问题常缺target/base/conditions）；
   // 不覆盖用户输入（草稿在session.draft，独立存储）。
   const authoritative={requestId:activeView.requestId,questionId:q.questionId,
    field:'answer',text:q.text||'',conditions:q.conditions||{},
    targetId:activeView.targetId||'',baseVersion:activeView.baseVersion??null};
   if(!session.pendingQuestion||session.pendingQuestion.questionId!==q.questionId){
    session.pendingQuestion=authoritative;
   }else{
    // 同ID：仅补全缺失/权威字段，不清空既有引用
    session.pendingQuestion.requestId=authoritative.requestId;
    session.pendingQuestion.targetId=authoritative.targetId||session.pendingQuestion.targetId;
    session.pendingQuestion.baseVersion=authoritative.baseVersion??session.pendingQuestion.baseVersion;
    session.pendingQuestion.text=authoritative.text||session.pendingQuestion.text;
    session.pendingQuestion.conditions=authoritative.conditions||session.pendingQuestion.conditions;
   }
  }else if(session.pendingQuestion){
   // 权威无等待中的问题：本地旧问题清理（终态/被替代不复活）
   session.pendingQuestion=null;
  }
  // 刷新恢复：最后一条助手消息携带 traceId → 历史面板可回看（R4）。
  const traceMessages=view.messages.filter(m=>m.payload&&m.payload.response&&m.payload.response.traceId);
  if(traceMessages.length&&!session.lastTrace){
   session.lastTrace={traceId:traceMessages[traceMessages.length-1].payload.response.traceId,stages:[]};
  }
 }catch{/* 服务不可达时保留本地现场 */}
}
function syncAgentSessionFor(reportId){return syncAgentSession(reportId);}
function clearAssistantPreview(){
 // P1（第三轮复审）：局部 map 在渲染后立即还原（见 reviewAssistantProposal），
 // 此处只清理弹窗 DOM；正式画布供数全程未被改动。
 const backup=window.__previewSupplyBackup;
 if(backup&&!backup.applied&&window.reportAgentSupply===backup.localMap){
  window.reportAgentSupply=backup.prevMap;
 }
 window.__previewSupplyBackup=null;
 const node=document.querySelector('#assistant-display-preview');if(node){disposeReportCharts(node);node.replaceChildren();}document.querySelector('.modal')?.classList.remove('assistant-review-dialog');
}
function onAssistantBindingApplied(editor,noChange=false){
 const session=ensureReportAssistant().data;if(editor.proposalId&&session.pending?.id===editor.proposalId)session.pending=null;
 appendAssistantMessage('data',noChange?'绑定与当前配置一致，未生成新版本。':'数据绑定已应用到“'+editor.owner.title+'”，生成 v'+state.version+'。','组件样式未修改','agent',{...assistantContext('data'),targetId:editor.owner.id,targetLabel:editor.owner.title});save();
}
function generateReportExample(){
 if(state.confirmed||busy)return;rememberAssistantUI();const t=template('机房能耗日报');commit(t,'生成离线展示示例');step=4;appendAssistantMessage('component','已通过画布示例入口创建展示模板，可分别进入展示设计和数据设计会话继续调整。','离线示例');save();render();
}
document.addEventListener('input',event=>{if(event.target.id==='chat-input'){const mode=event.target.dataset.mode||activeAssistantMode();ensureReportAssistant()[mode].draft=event.target.value;save();}});
document.addEventListener('scroll',event=>{if(event.target.matches?.('.chat-messages[data-mode]')){ensureReportAssistant()[event.target.dataset.mode].scrollTop=event.target.scrollTop;const reportId=state.activeReportId;clearTimeout(assistantScrollSaveTimer);assistantScrollSaveTimer=setTimeout(()=>{if(state.activeReportId===reportId)save();},100);}},true);
document.addEventListener('click',event=>{
 const button=event.target.closest('[data-assistant-action]');if(!button||button.disabled)return;const mode=button.dataset.mode||activeAssistantMode(),session=ensureReportAssistant()[mode],action=button.dataset.assistantAction;
 if(action==='review')reviewAssistantProposal(mode);
 else if(action==='apply-display')applyDisplayAssistantDraft(button.dataset.proposalId);
 else if(action==='discard'){
  const target=session.pending;
  const discardReport=state.activeReportId,discardEpoch=sessionEpoch;
  assistantSessionChanged(session);const discardGeneration=assistantRuntime(session).generation;
  (async()=>{try{if(target)await discardProposalDraft(discardReport,target.id,target.revision);}catch(err){if(!['STALE_REVISION','PROPOSAL_NOT_FOUND'].includes(err.code)){toast('放弃失败：'+err.message);return;}}
   if(state.activeReportId!==discardReport||sessionEpoch!==discardEpoch||ensureReportAssistant()[mode]!==session||assistantRuntime(session).generation!==discardGeneration)return;
   assistantSessionChanged(session);
   session.pending=null;session.pendingQuestion=null;appendAssistantMessage(mode,'草案已放弃，报表未修改。','草案已清除');save();refreshReportAssistant(true);})();
 }
 else if(action==='retry'){
  const lf=session.lastFailed;if(!lf)return;
  (async()=>{
   // 确认中断/失败后再重发；核对仅在拥有原消息身份时进行（R5.11）。
   const knownMsgId=session.activeStream?session.activeStream.clientMessageId:null;
   if(state.activeReportId&&knownMsgId){
    try{
     const record=await fetchRequestByMessage(state.activeReportId,knownMsgId);
     if(record.status==='PROCESSING'){toast('上一请求仍在处理中，请稍后再试');return;}
    }catch{/* 无记录则直接重发 */}
   }
   session.lastFailed=null;
   if(lf.targetId&&lf.targetId!==selected)selectReportComponent(lf.targetId);
   sendReportAssistant(lf.text,{mode:lf.mode,targetId:lf.targetId});
  })();
 }
 else if(action==='trace-reload'){
  (async()=>{
   const traceId=session.lastTrace&&session.lastTrace.traceId;
   if(!traceId)return;
   const epoch=sessionEpoch,owns=()=>epoch===sessionEpoch&&session===ensureReportAssistant()[mode]&&!session.activeStream&&session.lastTrace?.traceId===traceId;
   try{
    const data=await fetchTrace(traceId);
    if(!owns())return;
    session.lastTrace={traceId,server:true,stages:data.events.map(e=>agentTraceStep(e))};
    save();refreshReportAssistant();
   }catch(err){if(owns())toast('载入历史 Trace 失败：'+err.message);}
  })();
 }
 else if(action==='mode-refresh'){
  (async()=>{await refreshModeInfo();toast('运行模式：'+(serverModeInfo?(serverModeInfo.implLabel+(serverModeInfo.modelAvailable?'（可用）':'（缺配置）')):'未知'));})();
 }
 else if(action==='regenerate'){
  const p=session.pending;if(!p)return;if(p.targetId&&!getDesignComponent(p.targetId)){toast('原组件已删除，请选择新目标并重新描述需求');return;}
  if(p.targetId!==selected&&p.targetId)selectReportComponent(p.targetId);switchAssistantMode(mode);sendReportAssistant(p.requestText,{mode,targetId:p.targetId});
 }else if(action==='handoff'){
  const handoff=session.handoff;if(!handoff)return;if(!selected&&handoff.mode==='data'){toast('请先选择组件，再转到数据设计');return;}
  switchAssistantMode(handoff.mode);const target=ensureReportAssistant()[handoff.mode];target.draft=handoff.text;save();refreshReportAssistant();document.querySelector('#chat-input')?.focus({preventScroll:true});
 }
});
