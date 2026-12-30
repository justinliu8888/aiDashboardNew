'use strict';
// 新版后台 API 客户端：候选、预览、应用、恢复全部走真实 HTTP 接口。
// 数据仍带明确模拟标识；服务端是权威来源，localStorage 只留界面偏好。
const AGENT_USER='tester';
function apiBase(){return '';}
async function apiFetch(path,opts={}){
 const {timeoutMs=15000,...requestOpts}=opts;
 const controller=new AbortController();
 const timer=setTimeout(()=>controller.abort(),timeoutMs);
 try{
 const signal=requestOpts.signal?AbortSignal.any([requestOpts.signal,controller.signal]):controller.signal;
 const res=await fetch(apiBase()+path,{headers:{'Content-Type':'application/json','X-User':AGENT_USER},...requestOpts,signal});
 const text=await res.text();
 let body=null;try{body=text?JSON.parse(text):null;}catch{
  if(res.ok){const err=new Error('服务响应无法解析，请核对后台结果后重试');err.code='RESPONSE_INVALID';throw err;}
 }
 if(!res.ok){
  const detail=body&&body.detail?body.detail:body;
  const err=new Error((detail&&detail.message)||('请求失败 '+res.status));
  err.code=(detail&&detail.code)||String(res.status);
  err.status=res.status;
  err.traceId=(detail&&detail.traceId)||(body&&body.traceId)||'';
  const extra={...(detail&&typeof detail==='object'?detail:{})};
  delete extra.code;delete extra.message;delete extra.traceId;
  err.data=extra;
  throw err;
 }
 return body;
 }catch(err){
  if(controller.signal.aborted){const timeout=new Error('请求超时，请核对后台结果后重试');timeout.code='REQUEST_TIMEOUT';throw timeout;}
  throw err;
 }finally{clearTimeout(timer);}
}
async function fetchSystemInfo(){return apiFetch('/api/system/info');}
async function fetchServerReports(){const r=await apiFetch('/api/reports?user='+encodeURIComponent(AGENT_USER));return r.reports||[];}
async function fetchReportState(reportId,options={}){return apiFetch('/api/reports/'+encodeURIComponent(reportId)+'?user='+encodeURIComponent(AGENT_USER),options);}
async function fetchReportVersion(reportId,version){
 return apiFetch('/api/reports/'+encodeURIComponent(reportId)+'/versions/'+encodeURIComponent(version)+'?user='+encodeURIComponent(AGENT_USER));
}
async function createServerReport(name,template){return apiFetch('/api/reports',{method:'POST',body:JSON.stringify({name,template,owner:AGENT_USER})});}
async function saveReportDefinition(reportId,template,baseVersion,summary,bindingCleanup,options={}){
 // A5（20261217）：bindingCleanup 为服务端清理计划的确认提交（可选）。
 return apiFetch('/api/reports/'+encodeURIComponent(reportId)+'/definitions',{method:'POST',body:JSON.stringify({template,baseVersion,summary,
  ...(bindingCleanup?{bindingCleanup}:{}),...(options.requestId?{requestId:options.requestId}:{}),
  ...(options.restoreOfVersion!=null?{restoreOfVersion:options.restoreOfVersion}:{})})});
}
// W20 复审补修（20261220）：服务端报表确认锁定/另开草稿走权威状态接口。
// 复用 apiFetch（身份=现有 AGENT_USER 查询参数）；返回完整响应并校验
// success、data.reportId、data.state、data.rowVersion。接口没有完整模板，
// 不能把 data 当完整报表。
async function setReportDraftState(reportId,confirm,expectedRowVersion,requestId){
 const resp=await apiFetch('/smartReport/design/'+(confirm?'confirm':'reopen')+'?user='+encodeURIComponent(AGENT_USER),{method:'POST',body:JSON.stringify({requestId,reportId,expectedRowVersion})});
 // 三次复审 §3.2：success、code、ID、目标状态与有效行版本；禁 null/空串当 0
 if(!resp||resp.success!==true||resp.code!==200){const err=new Error((resp&&resp.message)||'后台未确认本次状态变更');err.code=(resp&&resp.code)||'STATE_FAILED';err.status=(resp&&resp.status);throw err;}
 const data=resp.data||{};
 if(data.reportId!==reportId){const err=new Error('状态回包与原报表不一致');err.code='STATE_MISMATCH';throw err;}
 if(data.state!==(confirm?'CONFIRMED':'EDITABLE')){const err=new Error('状态回包缺少目标锁态');err.code='STATE_INVALID';throw err;}
 const rv=Number(data.rowVersion);
 if(data.rowVersion===null||data.rowVersion===''||!Number.isInteger(rv)||rv<1){const err=new Error('状态回包行版本无效');err.code='ROW_VERSION_INVALID';throw err;}
 return resp;
}
async function confirmReportDraft(reportId,expectedRowVersion,requestId){return setReportDraftState(reportId,true,expectedRowVersion,requestId);}
async function reopenReportDraft(reportId,expectedRowVersion,requestId){return setReportDraftState(reportId,false,expectedRowVersion,requestId);}
async function fetchDefinitionReceipt(reportId,requestId,restoreOfVersion){
 const query=restoreOfVersion!=null?'?restore_of_version='+encodeURIComponent(restoreOfVersion):'';
 return apiFetch('/api/reports/'+encodeURIComponent(reportId)+'/definitions/by-request/'+encodeURIComponent(requestId)+query,{timeoutMs:5000});
}
async function fetchAgentSession(reportId,targetId){return apiFetch('/api/reports/'+encodeURIComponent(reportId)+'/component/session?user='+encodeURIComponent(AGENT_USER)+(targetId?'&targetId='+encodeURIComponent(targetId):''));}
async function sendComponentChat(reportId,payload){
 return apiFetch('/api/reports/'+encodeURIComponent(reportId)+'/component/chat',{method:'POST',body:JSON.stringify({...payload,user:AGENT_USER})});
}
async function previewProposal(reportId,proposalId,revision){
 return apiFetch('/api/reports/'+encodeURIComponent(reportId)+'/component/proposals/'+encodeURIComponent(proposalId)+'/preview',{method:'POST',body:JSON.stringify({proposalRevision:revision})});
}
async function applyProposalDraft(reportId,proposalId,body){
 return apiFetch('/api/reports/'+encodeURIComponent(reportId)+'/component/proposals/'+encodeURIComponent(proposalId)+'/apply',{method:'POST',body:JSON.stringify(body)});
}
async function discardProposalDraft(reportId,proposalId,expectedRevision){
 return apiFetch('/api/reports/'+encodeURIComponent(reportId)+'/component/proposals/'+encodeURIComponent(proposalId)+'/discard',{method:'POST',body:JSON.stringify({expectedRevision:expectedRevision??null})});
}

// ---- 服务端模拟供数在画布/预览的物化 --------------------------------------
// window.reportAgentSupply: Map<targetId, {slots:{slotId:payload}, window, dataIdentity, generatorVersion, simulated:true}>
function ensureAgentSupply(){if(!(window.reportAgentSupply instanceof Map))window.reportAgentSupply=new Map();return window.reportAgentSupply;}
function setAgentSupplyFor(targetId,supply){
 const map=ensureAgentSupply();
 if(!supply){map.delete(targetId);return;}
 map.set(targetId,{slots:supply.results||{},window:supply.window,dataIdentity:supply.dataIdentity,generatorVersion:supply.generatorVersion,simulated:true});
}
function syncAgentSupplyFromReport(state){
 ensureAgentSupply().clear();
 for(const item of state.supplies||[])setAgentSupplyFor(item.targetId,item);
}
function reportSupplyLabel(t=state.template){
 const map=ensureAgentSupply();let count=0;
 for(const s of t?.sections||[])if(map.has(s.id))count++;
 return count?` · 模拟供数 ${count} 个组件`:'';
}
// 兼容图型切换后的渲染配置（与服务端 _chart_options_for 同口径的必要子集）
function agentChartOptions(type,rows,categoryKey,seriesName){
 const colors=['#5b8cff','#44d59a','#ffc46b','#f47e9b','#8ac9fa'],text='#b8c8ef';
 const base={animation:false,backgroundColor:'transparent',color:colors,textStyle:{color:text,fontSize:10},tooltip:{show:false},aria:{enabled:true}};
 const categories=rows.map(r=>String(r[categoryKey]??'')),values=rows.map(r=>r.value);
 if(['pie','donut','rose'].includes(type)){
  const radius=type==='rose'?['16%','80%']:type==='donut'?['43%','78%']:['0%','78%'];
  return {...base,series:[{type:'pie',radius,label:{show:false},data:categories.map((c,i)=>({name:c,value:values[i]}))}]};
 }
 const axis={axisLine:{lineStyle:{color:'#354d8b'}},axisTick:{show:false},axisLabel:{color:text,fontSize:9,hideOverlap:true},splitLine:{lineStyle:{color:'#2a417a'}}};
 return {...base,grid:{left:30,right:12,top:15,bottom:26},
  xAxis:{...axis,type:'category',data:categories,boundaryGap:type!=='line'},
  yAxis:{...axis,type:'value',splitNumber:3},
  series:[{type:type==='line'?'line':'bar',name:seriesName||'',data:values,smooth:type==='line',symbolSize:4,lineStyle:{width:2},areaStyle:type==='line'?{opacity:.2}:null,barMaxWidth:22}]};
}


// ---- R1：本地报表导入 ------------------------------------------------------
async function importReport(importKey,name,template){
 return apiFetch('/api/reports/import',{method:'POST',body:JSON.stringify({importKey,name,template,owner:AGENT_USER})});
}

// ---- R3：历史 Trace 查询 ---------------------------------------------------
async function fetchTrace(traceId,afterSeq=0,limit=100){
 return apiFetch(`/api/traces/${encodeURIComponent(traceId)}?user=${encodeURIComponent(AGENT_USER)}&afterSeq=${afterSeq}&limit=${limit}`);
}

// ---- R5：SSE 解析（可独立验证；浏览器与 Node 测试共用同一实现） -------------
// 处理：UTF-8 跨字节分片（TextDecoder stream）、CRLF、一 chunk 多事件、
// 多行 data、`: keep-alive` 注释、空行分帧、EOF 收尾。
function createSseParser(onEvent){
 const decoder=new TextDecoder('utf-8');
 let buffer='';
 function feed(chunk){
  const text=typeof chunk==='string'?chunk:decoder.decode(chunk,{stream:true});
  buffer+=text;
  process();
 }
 function process(){
  for(;;){
   const match=buffer.match(/\r?\n\r?\n/);
   if(!match)break;
   const block=buffer.slice(0,match.index);
   buffer=buffer.slice(match.index+match[0].length);
   handleBlock(block);
  }
 }
 function handleBlock(block){
  const lines=block.replace(/\r\n/g,'\n').split('\n');
  let event='message';const dataLines=[];let id='';
  for(const line of lines){
   if(line.startsWith(':'))continue;
   if(line.startsWith('event:'))event=line.slice(6).trim();
   else if(line.startsWith('data:'))dataLines.push(line.slice(5).replace(/^ /,''));
   else if(line.startsWith('id:'))id=line.slice(3).trim();
  }
  if(!dataLines.length)return;
  const raw=dataLines.join('\n');
  let data;
  try{data=JSON.parse(raw);}
  catch(err){onEvent({type:'parse_error',raw,error:String(err)});return;}
  onEvent({type:'event',event,id,data});
 }
 function flush(){
  buffer+=decoder.decode();
  process();
  if(buffer.trim())handleBlock(buffer);
  buffer='';
 }
 return {feed,flush};
}

// ---- R5：流式消息客户端 ----------------------------------------------------
// handlers: onEvent(envelope,event) / onHttpError({status,code,message,traceId})
// / onNetworkError(err) / onParseError(evt) / onComplete() / onAbortRegister(ctrl)
async function streamComponentChat(reportId,payload,handlers={}){
 const controller=new AbortController();
 if(handlers.onAbortRegister)handlers.onAbortRegister(controller);
 let response;
 try{
  response=await fetch(`/api/reports/${encodeURIComponent(reportId)}/component/chat/stream`,{
   method:'POST',headers:{'Content-Type':'application/json','X-User':AGENT_USER},
   body:JSON.stringify({...payload,user:AGENT_USER}),signal:controller.signal});
 }catch(err){
  if(handlers.onNetworkError)handlers.onNetworkError(err);
  return;
 }
 const contentType=response.headers.get('content-type')||'';
 if(!response.ok||!contentType.includes('text/event-stream')){
  let body=null;try{body=await response.json();}catch{body=null;}
  const detail=body&&body.detail?body.detail:body;
  if(handlers.onHttpError)handlers.onHttpError({
   status:response.status,
   code:(detail&&detail.code)||('HTTP_'+response.status),
   message:(detail&&detail.message)||('请求失败 '+response.status),
   traceId:(detail&&detail.traceId)||(body&&body.traceId)||''});
  return;
 }
 const parser=createSseParser(evt=>{
  if(evt.type==='parse_error'){if(handlers.onParseError)handlers.onParseError(evt);return;}
  if(handlers.onEvent)handlers.onEvent(evt.data,evt.event);
 });
 const reader=response.body.getReader();
 try{
  for(;;){
   const {done,value}=await reader.read();
   if(done)break;
   parser.feed(value);
  }
  parser.flush();
  if(handlers.onComplete)handlers.onComplete();
 }catch(err){
  if(handlers.onNetworkError)handlers.onNetworkError(err);
 }
}

// ---- R5：状态读回（断流核对；不调用模型） ----------------------------------
async function fetchRequestByMessage(reportId,clientMessageId){
 return apiFetch(`/api/reports/${encodeURIComponent(reportId)}/component/requests/by-message/${encodeURIComponent(clientMessageId)}?user=${encodeURIComponent(AGENT_USER)}`);
}
async function fetchRequestById(reportId,requestId){
 return apiFetch(`/api/reports/${encodeURIComponent(reportId)}/component/requests/${encodeURIComponent(requestId)}?user=${encodeURIComponent(AGENT_USER)}`);
}

if(typeof module!=='undefined'&&module.exports){
 module.exports={createSseParser};
}
