'use strict';
let inspectorActiveTab='component',bindingEditor=null,bindingQueryEpoch=0;
const inspectorCollapsedKey='report-inspector-collapsed-v1';
let inspectorCollapsed=false;
try{inspectorCollapsed=localStorage.getItem(inspectorCollapsedKey)==='true';}catch{}
const bindingButton=(text,action,icon='',extra='')=>`<button type="button" class="btn small" data-binding-action="${action}" ${extra}>${icon?ico(icon):''}${text}</button>`;
const bindingKey=(path,slot)=>JSON.stringify([path,slot]);
function displayBindingTargets(component,path=[],parent=''){
 const c=normalizeReportComponent(clone(component)),name=(parent?parent+' / ':'')+c.title;
 if(c.type==='custom')return c.custom.items.flatMap(child=>displayBindingTargets(child,[...path,child.id],name));
 const add=(slot,label,type)=>({path,slot,label:name+(label?' / '+label:''),type,key:bindingKey(path,slot)});
 if(c.type==='metrics')return c.metrics.items.map(item=>add('metric:'+item.id,item.label,'metric'));
 if(c.type==='text')return c.text.blocks.map(block=>add('text:'+block.id,block.id,'text'));
 if(c.type==='image')return [];
 return [add(c.type==='table'?'table':'chart','',c.type)];
}
function bindingTargets(component){return slotContracts(migrateSlotOwner(clone(component))).map(slotMeta);}
function ownerBindings(component){const d=migrateSlotOwner(clone(component))?.dataBindings;return clone(d&&Array.isArray(d.inputs)&&Array.isArray(d.targets)?d:{version:2,inputs:[],targets:[]});}
function bindingTargetMeta(component,target){return (target.slotId?bindingTargets(component):displayBindingTargets(component)).find(t=>t.key===bindingKey(target.path,target.slot));}
function bindingHealth(component){
 const slotError=validateSlotContract(component);if(slotError)return {label:'待校验',color:'amber',count:0,error:slotError};
 const data=component?.dataBindings;
 if(!data?.targets?.length)return {label:'未绑定',color:'',count:0};
 const error=validateBindingDefinition(component,data);
 return {label:error?'待校验':'离线已绑定',color:error?'amber':'green',count:data.targets.length,error};
}
function componentInspector(){
 const component=selected&&getDesignComponent(),tab=component?inspectorActiveTab:'component';
 const toggleLabel=inspectorCollapsed?'展开':'收起';
 return `<div class="inspector-header">
  <div class="inspector-tabs" role="tablist" aria-label="组件配置页签">
   <button type="button" id="inspector-component-tab" role="tab" aria-controls="inspector-panel" aria-selected="${tab==='component'}" data-inspector-tab="component">组件配置</button>
   <button type="button" id="inspector-data-tab" role="tab" aria-controls="inspector-panel" aria-selected="${tab==='data'}" data-inspector-tab="data" ${!component?'disabled':''}>数据配置</button>
  </div>
  <button type="button" class="inspector-toggle" data-inspector-toggle aria-controls="inspector-panel" aria-expanded="${!inspectorCollapsed}" aria-label="${toggleLabel}配置区">${toggleLabel}</button>
 </div>
 <div id="inspector-panel" class="properties-body" role="tabpanel" aria-labelledby="inspector-${tab}-tab" ${inspectorCollapsed?'hidden':''}>${!component?'<div class="properties-empty">选择组件后配置</div>':tab==='component'?(properties()+renderSlotInspector(component)):bindingInspector(component)}</div>`;
}
function refreshComponentInspector(){const node=document.querySelector('.component-properties');if(node){node.innerHTML=componentInspector();icons();}}
function setInspectorCollapsed(collapsed){
 inspectorCollapsed=collapsed;
 try{localStorage.setItem(inspectorCollapsedKey,String(collapsed));}catch{}
 const panel=document.getElementById('inspector-panel');
 const button=document.querySelector('[data-inspector-toggle]');
 const label=collapsed?'展开':'收起';
 if(panel)panel.hidden=collapsed;
 if(button){
  button.textContent=label;
  button.setAttribute('aria-expanded',String(!collapsed));
  button.setAttribute('aria-label',label+'配置区');
 }
}
function bindingInspector(component){
 const health=bindingHealth(component),data=ownerBindings(component),targets=bindingTargets(component),locked=state.confirmed||busy;
 return `<div class="binding-inspector"><div class="row between"><strong>${esc(component.title)}</strong>${tag(health.label,health.color)}</div><div class="binding-note">离线样例 · 未连接真实数据</div>${targets.length?`<div class="binding-overview">${targets.length} 个数据槽位 · ${data.inputs.length} 项数据输入</div>${targets.map(meta=>{const target=data.targets.find(v=>v.slotId===meta.slotId),input=data.inputs.find(i=>i.id===target?.inputId);return `<div class="binding-summary"><strong>${esc(meta?.label||'槽位已变化')}</strong><span>${esc(input?.name||(target?'输入已删除':'未绑定'))} · ${esc(REPORT_DATA_CATALOG.find(c=>c.id===input?.catalogId)?.name||'目录已变化')}</span></div>`;}).join('')}${health.error?`<div class="binding-error">${esc(health.error)}</div>`:''}<div class="binding-panel-actions">${bindingButton(data.targets.length?'配置数据':'添加数据绑定','open','database',locked?'disabled':'')}${data.targets.length?bindingButton('清除绑定','clear','unlink',locked?'disabled':''):''}</div>`:`<div class="binding-note">尚未声明数据槽位。请先在组件配置中创建槽位并引用展示位置。</div><button type="button" class="btn small" data-slot-action="open" ${locked?'disabled':''}>${ico('tags')}声明数据槽位</button>`}</div>`;
}
function currentBindingInput(){return bindingEditor?.config.inputs.find(i=>i.id===bindingEditor.inputId);}
function currentBindingMeta(){return bindingEditor?.targets.find(t=>t.key===bindingEditor.targetKey);}
function currentBindingView(){const d=bindingEditor,meta=currentBindingMeta();return d?.config.targets.find(t=>bindingKey(t.path,t.slot)===meta?.key);}
function bindingQuerySignature(input){return JSON.stringify(input);}
function bindingFieldOptions(schema,value,numeric=false,optional=false){
 return (optional?'<option value="">不设置</option>':'<option value="">请选择字段</option>')+schema.filter(f=>!numeric||f.type==='number').map(f=>`<option value="${esc(f.key)}" ${value===f.key?'selected':''}>${esc(f.label)} · ${esc(f.key)}</option>`).join('');
}
function defaultBindingMapping(meta,schema){
 const numeric=schema.find(f=>f.type==='number'&&!['id','objectId'].includes(f.key))?.key||'',trend=['line','bar','stacked'].includes(meta?.type),order=trend?['time','month','name','objectName','title','category']:['name','objectName','month','time','title','category'];
 const category=order.find(key=>schema.some(f=>f.key===key))||schema.find(f=>f.type==='string')?.key||'';
 return {category,value:schema.some(f=>f.key==='value')?'value':numeric,x:meta?.type==='scatter'?numeric:category,y:numeric,size:'',source:category,target:'',series:trend&&category==='time'&&schema.some(f=>f.key==='objectName')?'objectName':'',unit:'',reducer:'first',columns:schema.map(f=>f.key),template:'{{'+(numeric||category||'value')+'}}'};
}
function ensureBindingView(){
 const d=bindingEditor,meta=currentBindingMeta(),input=currentBindingInput();if(!meta||!input)return null;
 let view=currentBindingView();
 if(!view){view={path:[...meta.path],slot:meta.slot,slotId:meta.slotId,targetType:meta.type,inputId:input.id,mapping:defaultBindingMapping(meta,bindingRows(input).schema)};d.config.targets.push(view);}
 else view.targetType=meta.type;
 return view;
}
function openBindingEditor({proposal=null}={}){
 if(state.confirmed||busy)return;
 document.querySelector('#toast').hidden=true;
 const component=getDesignComponent();if(!component||!bindingTargets(component).length)return;
 const owner=migrateSlotOwner(normalizeReportComponent(clone(component))),config=proposal?clone(proposal.config):ownerBindings(owner);
 if(!config.inputs.length)config.inputs.push({id:crypto.randomUUID(),name:'数据输入 1',catalogId:'numeric-aggr',query:defaultBindingQuery()});
 const targets=bindingTargets(owner),first=targets.find(t=>config.targets.some(v=>bindingKey(v.path,v.slot)===t.key))||targets[0],existing=config.targets.find(t=>bindingKey(t.path,t.slot)===first.key);
 bindingEditor={owner,config,targets,targetKey:proposal?.targetKey||first.key,inputId:proposal?.inputId||existing?.inputId||config.inputs[0].id,version:proposal?.baseVersion??state.version,reportId:state.activeReportId,results:new Map(),querying:false,queryText:proposal?.requestText||'',dirty:false,proposalId:proposal?.id};
 modal('组件数据配置',`<div class="binding-modal-head"><span>${esc(component.title)}</span>${tag('离线样例','amber')}</div><div class="binding-workspace"><aside id="binding-targets"></aside><section id="binding-config"></section><aside class="binding-preview"><div class="binding-preview-title"><h3>数据与组件预览</h3>${bindingButton('查询全部输入','query-all','refresh-cw')}</div><div id="binding-query-status" role="status"></div><div id="binding-data-preview"></div><div id="binding-component-preview" class="report-result"></div></aside></div><div id="binding-error" class="binding-error" role="alert"></div>`,btn('取消','close')+bindingButton('应用到组件','apply','check'));
 document.querySelector('.modal').classList.add('binding-dialog');
 ensureBindingView();renderBindingEditor();
}
function clearBindingEditor(){bindingQueryEpoch++;bindingEditor=null;document.querySelector('.modal')?.classList.remove('binding-dialog');const p=document.querySelector('#binding-component-preview');if(p){disposeReportCharts(p);p.replaceChildren();}}
function bindingEditorError(message){const n=document.querySelector('#binding-error');if(n)n.textContent=message;}
function bindingQueryForm(input){
 const q=input.query,id=input.catalogId,item=REPORT_DATA_CATALOG.find(c=>c.id===id),composite=item?.root==='composite',numeric=id==='numeric-aggr',temporal=['history','numeric-aggr','state-window','alarm-history','control-log','connection-log','ai-call'].includes(id)||composite;
 return `<section class="binding-form-section"><h3>查询条件</h3><fieldset class="binding-objects"><legend>对象范围</legend>${BINDING_OBJECTS.map(o=>`<label><input type="checkbox" data-binding-object="${o.id}" ${(q.objects||[]).includes(o.id)?'checked':''}>${o.name}</label>`).join('')}</fieldset>${['point','realtime','history','numeric-aggr','state-window'].includes(id)?`<label>测点<select data-binding-query="point">${BINDING_POINTS.map(p=>`<option value="${p.code}" ${q.point===p.code?'selected':''}>${p.name}${p.unit?' / '+p.unit:''}</option>`).join('')}</select></label>`:''}${temporal?`<label>时间范围<select data-binding-query="period">${[['yesterday','前一自然日'],['last7days','最近 7 天'],['last30days','最近 30 天'],['custom','自定义']].map(([v,l])=>`<option value="${v}" ${q.period===v?'selected':''}>${l}</option>`).join('')}</select></label>${q.period==='custom'?`<label>开始时间<input type="datetime-local" data-binding-query="start" value="${esc(q.start)}"></label><label>结束时间<input type="datetime-local" data-binding-query="end" value="${esc(q.end)}"></label>`:''}<small>离线时间基准：2026-12-07 00:00（北京时间）</small>`:''}${numeric||id==='history'?`<div class="binding-pair"><label>时间粒度<select data-binding-query="interval">${[['10m','10 分钟'],['1h','1 小时'],['1d','1 天']].map(([v,l])=>`<option value="${v}" ${q.interval===v?'selected':''}>${l}</option>`).join('')}</select></label>${numeric?`<label>聚合方式<select data-binding-query="aggregation">${[['avg','均值'],['max','最大值'],['min','最小值'],['first','首值'],['last','尾值'],['diff','极差'],['times','采样数']].map(([v,l])=>`<option value="${v}" ${q.aggregation===v?'selected':''}>${l}</option>`).join('')}</select></label>`:''}</div>`:''}${composite?`<div class="binding-pair"><label>报表类型<select data-binding-query="reportType">${[['daily','日报'],['weekly','周报'],['monthly','月报']].map(([v,l])=>`<option value="${v}" ${q.reportType===v?'selected':''}>${l}</option>`).join('')}</select></label><label>报表版本<select data-binding-query="reportVersion">${['latest','v1','v2','v3'].map(v=>`<option ${q.reportVersion===v?'selected':''} value="${v}">${v==='latest'?'最新已发布':v}</option>`).join('')}</select></label></div>`:''}<div class="binding-pair"><label>状态过滤<select data-binding-query="status">${[['all','全部'],['在线','在线'],['离线','离线'],['发生','告警发生'],['恢复','告警恢复'],['成功','成功'],['失败','失败']].map(([v,l])=>`<option value="${v}" ${q.status===v?'selected':''}>${l}</option>`).join('')}</select></label><label>分组计数<select data-binding-query="groupBy">${[['none','不分组'],['objectName','按对象'],['status','按状态'],['name','按名称'],['rank','按等级'],['province','按省份']].map(([v,l])=>`<option value="${v}" ${q.groupBy===v?'selected':''}>${l}</option>`).join('')}</select></label></div><div class="binding-pair"><label>预览行数<input type="number" min="1" max="100" data-binding-query="limit" value="${q.limit}"></label><label>样例场景<select data-binding-query="scenario">${[['normal','正常数据'],['empty','无数据'],['error','请求失败']].map(([v,l])=>`<option value="${v}" ${q.scenario===v?'selected':''}>${l}</option>`).join('')}</select></label></div>${bindingButton('查询预览','query','play',bindingEditor.querying?'disabled':'')}</section>`;
}
function mappingForm(meta,view,input){
 const schema=bindingRows(input).schema,m=view.mapping||{},field=(key,label,numeric=false,optional=false)=>`<label>${label}<select data-binding-map="${key}">${bindingFieldOptions(schema,m[key],numeric,optional)}</select></label>`;
 let html='';
 if(meta.type==='table')html=`<fieldset class="binding-columns"><legend>显示列</legend>${schema.map(f=>`<label><input type="checkbox" data-binding-column="${esc(f.key)}" ${m.columns?.includes(f.key)?'checked':''}>${esc(f.label)} <small>${esc(f.key)}</small></label>`).join('')}</fieldset>`;
 else if(meta.type==='text')html=`<label>文本模板<textarea data-binding-map="template" rows="3">${esc(m.template||'')}</textarea></label><div class="binding-token-list">${schema.map(f=>bindingButton(f.label,'insert-token','',`data-field="${esc(f.key)}"`)).join('')}</div>`;
 else if(meta.type==='scatter')html=field('x','X 数值',true)+field('y','Y 数值',true)+field('size','气泡大小',true,true);
 else if(meta.type==='heatmap')html=field('x','横向分类')+field('y','纵向分类')+field('value','热力值',true);
 else if(meta.type==='sankey')html=field('source','来源节点')+field('target','目标节点')+field('value','流量 / 权重',true);
 else if(['metric','gauge'].includes(meta.type))html=field('value','数值字段',true);
 else html=field('category','分类 / 时间字段')+field('value','数值字段',true)+(['line','bar','bar-horizontal','stacked'].includes(meta.type)?field('series','系列分组',false,true):'');
 if(['metric','gauge','text'].includes(meta.type))html+=`<label>多行取值<select data-binding-map="reducer">${[['first','第一行'],['last','最后一行'],['sum','求和'],['avg','平均'],['max','最大值'],['min','最小值'],['count','记录数']].map(([v,l])=>`<option value="${v}" ${m.reducer===v?'selected':''}>${l}</option>`).join('')}</select></label>`;
 if(meta.type==='metric')html+=`<label>单位<input data-binding-map="unit" maxlength="30" value="${esc(m.unit||'')}" placeholder="自动随字段"></label>`;
 return `<section class="binding-form-section"><h3>展示字段映射</h3>${html}</section>`;
}
function renderBindingEditor(){
 const d=bindingEditor;if(!d)return;const meta=currentBindingMeta(),input=currentBindingInput();if(!meta||!input)return;
 const view=currentBindingView(),item=REPORT_DATA_CATALOG.find(c=>c.id===input.catalogId);if(view)view.targetType=meta.type;
 document.querySelector('#binding-targets').innerHTML=`<h3>数据槽位</h3><div class="binding-target-list">${d.targets.map(t=>`<button type="button" class="binding-target ${t.key===d.targetKey?'active':''}" data-binding-action="target" data-key="${esc(t.key)}">${ico('square-dashed')}<span>${esc(t.label)}<small>${esc(t.slotId)} · ${slotReferences(d.owner).filter(r=>r.slotId===t.slotId).length} 处引用</small></span>${d.config.targets.some(v=>bindingKey(v.path,v.slot)===t.key)?ico('link'):''}</button>`).join('')}</div><div class="binding-form-section"><h3>数据输入</h3>${d.config.inputs.map(i=>`<div class="binding-input-row"><button type="button" data-binding-action="input" data-id="${i.id}" class="binding-input ${i.id===d.inputId?'active':''}">${ico('database')}<span>${esc(i.name)}</span></button><button type="button" class="icon" data-binding-action="remove-input" data-id="${i.id}" title="删除数据输入" aria-label="删除${esc(i.name)}">${ico('trash-2')}</button></div>`).join('')}${bindingButton('添加数据输入','add-input','plus')}</div>`;
 document.querySelector('#binding-config').innerHTML=`<section class="binding-form-section"><h3>数据需求</h3><label>智能体草案（离线规则示例）<textarea id="binding-demand" rows="2" placeholder="例如：最近7天的运行温度趋势">${esc(d.queryText)}</textarea></label>${bindingButton('生成绑定草案','suggest','sparkles')}</section><section class="binding-form-section"><h3>数据来源</h3><label>输入名称<input data-binding-name maxlength="60" value="${esc(input.name)}"></label><label>数据目录<select id="binding-catalog">${REPORT_DATA_ROOTS.map(root=>`<optgroup label="${root.name}">${REPORT_DATA_CATALOG.filter(c=>c.root===root.id).map(c=>`<option value="${c.id}" ${c.id===input.catalogId?'selected':''}>${esc(c.name)}</option>`).join('')}</optgroup>`).join('')}</select></label><div class="binding-source-description">${esc(item?.description||'目录已变化')}</div><details class="binding-source-limits"><summary>来源与口径</summary><ul>${[...(item?.apis||[]),...(item?.limits||[])].map(t=>`<li>${esc(t)}</li>`).join('')}</ul></details>${view?`<label>槽位引用的数据输入<select id="binding-view-input">${d.config.inputs.map(i=>`<option value="${i.id}" ${view.inputId===i.id?'selected':''}>${esc(i.name)}</option>`).join('')}</select></label>${bindingButton('解除此槽位绑定','unbind','unlink')}`:bindingButton('绑定当前槽位','bind-target','link')}</section>${bindingQueryForm(input)}${view?.inputId===input.id?mappingForm(meta,view,input):'<div class="binding-note">当前输入未绑定到所选槽位。</div>'}`;
 refreshBindingPreview();icons();
}
function validateBindingInput(input){
 if(!input||typeof input.id!=='string'||!/^[a-zA-Z0-9._:-]{1,100}$/.test(input.id)||typeof input.name!=='string'||input.name.length>60)return '数据输入标识或名称无效';
 if(!REPORT_DATA_CATALOG.some(c=>c.id===input.catalogId))return '请选择有效的数据目录';
 if(!input.name?.trim())return '数据输入名称不能为空';
 const q=input.query;if(!q||!Array.isArray(q.objects)||!q.objects.length||q.objects.some(id=>!BINDING_OBJECTS.some(o=>o.id===id)))return '至少选择一个示例对象';
 if(!Number.isInteger(q.limit)||q.limit<1||q.limit>100)return '预览行数必须为 1–100 的整数';
 const [start,end]=bindingPeriodRange(q);if(!Number.isFinite(start)||!Number.isFinite(end)||start>=end)return '开始时间必须早于结束时间';
 if(!['yesterday','last7days','last30days','custom'].includes(q.period))return '时间范围无效';
 if(!['normal','empty','error'].includes(q.scenario)||!['avg','max','min','first','last','diff','times'].includes(q.aggregation))return '查询参数无效';
 if(q.groupBy!=='none'&&!bindingRows({...input,query:{...q,groupBy:'none'}}).schema.some(f=>f.key===q.groupBy))return '当前数据目录不支持所选分组字段';
 return '';
}
function validateBindingDefinition(component,data){try{return checkBindingDefinition(component,data);}catch{return '数据绑定结构无效，请重新配置';}}
function checkBindingDefinition(component,data){
 if(!data||![1,2].includes(data.version)||!Array.isArray(data.inputs)||!Array.isArray(data.targets)||data.inputs.length>20)return '数据绑定结构无效或输入超过 20 项';
 if(data.version===2){const error=validateSlotContract(component);if(error)return error;if(data.targets.some(v=>!v.slotId||v.slot!=='data:'+v.slotId||v.path?.length))return '绑定必须指向有效数据槽位';}
 if(new Set(data.inputs.map(i=>i.id)).size!==data.inputs.length)return '数据输入标识重复';
 const keys=new Set();
 for(const input of data.inputs){const error=validateBindingInput(input);if(error)return error;}
 for(const view of data.targets){
  const key=bindingKey(view.path,view.slot),meta=bindingTargetMeta(component,view),input=data.inputs.find(i=>i.id===view.inputId),m=view.mapping;
  if(keys.has(key))return '同一展示目标存在重复绑定';keys.add(key);
  if(!meta)return '展示目标已变化，请重新绑定';if(!input||!m)return '数据输入或映射缺失';
  if(view.targetType&&view.targetType!==meta.type)return '组件类型已变化，请重新校验数据映射';
  const schema=bindingRows(input).schema,has=k=>schema.some(f=>f.key===m[k]),number=k=>schema.some(f=>f.key===m[k]&&f.type==='number');
  if(meta.type==='table'){if(!Array.isArray(m.columns)||!m.columns.length||m.columns.some(k=>!schema.some(f=>f.key===k)))return '至少选择一个有效表格字段';}
  else if(meta.type==='text'){
   if(typeof m.template!=='string'||!m.template.trim())return '文本模板不能为空';
   const tokens=[...m.template.matchAll(/\{\{\s*([^{}]+?)\s*\}\}/g)].map(x=>x[1].trim());
   if(tokens.some(k=>!schema.some(f=>f.key===k)))return '文本引用了不存在的字段';
  }else if(meta.type==='scatter'){if(!number('x')||!number('y')||(m.size&&!number('size')))return '散点图需映射有效的数值 X / Y 字段';}
  else if(meta.type==='heatmap'){if(!has('x')||!has('y')||!number('value'))return '热力图需映射横向、纵向分类和数值字段';}
  else if(meta.type==='sankey'){if(!has('source')||!has('target')||m.source===m.target||!number('value'))return '桑基图需映射不同来源、目标字段与数值权重';}
  else if(!number('value')||(!['metric','gauge'].includes(meta.type)&&!has('category')))return '请选择有效的分类和数值字段';
  if(m.series&&!has('series'))return '系列分组字段无效';
  if(['line','bar','bar-horizontal','stacked','pie','donut','rose','radar','funnel'].includes(meta.type)){
   const keys=new Set();for(const row of bindingRows(input).rows){const key=JSON.stringify([row[m.category],m.series?row[m.series]:null]);if(keys.has(key))return '分类与系列存在重复组合，请先分组或调整映射，避免遗漏数据';keys.add(key);}
  }
  if(!['first','last','sum','avg','max','min','count'].includes(m.reducer))return '多行取值方式无效';
  if(data.version===2){const contract=slotContracts(component).find(s=>s.id===view.slotId),unit=meta.type==='metric'?bindingValueUnit(m.value,input,bindingRows(input).rows,m.reducer):'';if(contract?.unit&&unit&&contract.unit!==unit)return '槽位单位与数据字段不一致，请调整来源或单位：'+contract.label;}
 }
 return '';
}
function bindingReduce(rows,key,reducer){
 if(!rows.length)return null;
 if(reducer==='count')return rows.length;
 if(reducer==='first'||reducer==='last')return rows[reducer==='last'?rows.length-1:0][key]??null;
 const values=rows.map(r=>r[key]).filter(v=>typeof v==='number'&&Number.isFinite(v));if(!values.length)return null;
 const sum=values.reduce((a,b)=>a+b,0);return reducer==='sum'?sum:reducer==='avg'?sum/values.length:reducer==='max'?Math.max(...values):Math.min(...values);
}
function bindingValueUnit(field,input,rows,reducer){
 if(reducer==='count')return '条';
 const custom=REPORT_DATA_CATALOG.find(c=>c.id===input.catalogId&&c.userDefined),unit=custom?.fields.find(f=>f.name===field)?.unit;if(custom)return unit&&unit!=='--'?unit:'';
 const units={unitCount:'台',siteCount:'个',onlineCount:'台',offlineCount:'台',faultCount:'台',count:'条',chargeCount:'次',chargeHours:'h',runtimeHours:'h',pressure:'MPa',pressureMax:'MPa',tankLevel:'mm',dropLiters:'L',latencyMs:'ms',during:'ms',durTime:'ms',dr:'ms',promptTokens:'token',completionTokens:'token',totalTokens:'token'};
 return units[field]||(field==='value'?rows[0]?.unit||'':'');
}
function applyBindingView(component,view,input,rows,mappingOverride){
 const c=componentAtPath(component,view.path),m=mappingOverride||view.mapping;if(!c)return;
 if(view.slot.startsWith('metric:')){const item=c.metrics?.items.find(i=>i.id===view.slot.slice(7));if(item){item.value=bindingReduce(rows,m.value,m.reducer);item.unit=m.unit||bindingValueUnit(m.value,input,rows,m.reducer);}}
 else if(view.slot.startsWith('text:')){const block=c.text?.blocks.find(b=>b.id===view.slot.slice(5));if(block)block.content=m.template.replace(/\{\{\s*([^{}]+?)\s*\}\}/g,(_,key)=>String(bindingReduce(rows,key.trim(),m.reducer)??'--'));}
 else if(view.slot==='table'){
  const selected=c.table.columns.filter(col=>m.columns.includes(col.key)||(Array.isArray(col.cellParts)&&col.cellParts.filter(p=>Object.hasOwn(p,TABLE_CELL_PARTS.field)).every(p=>m.columns.includes(p[TABLE_CELL_PARTS.field]))));
  const columns=selected.length?selected.map(col=>col.key):m.columns;
  c.table.columns=columns.map(key=>{
   const col=c.table.columns.find(col=>col.key===key);
   if(col?.cellParts)return {...col};
   return {...col,id:'bound-'+key,key,title:col?.title||BINDING_FIELD_LABELS[key]||key,format:rows.some(r=>typeof r[key]==='number')?'number':'text'};
  });
  c.table.rows=rows;
 }else{
  const options=c.options;options.series=Array.isArray(options.series)?options.series:[options.series].filter(Boolean);const series=options.series[0]||{};
  if(['pie','donut','rose','funnel'].includes(c.type)){options.series=[{...series,data:rows.map(r=>({name:String(r[m.category]??'--'),value:r[m.value]}))}];}
  else if(c.type==='gauge')options.series=[{...series,data:[{name:c.title,value:bindingReduce(rows,m.value,m.reducer)}]}];
  else if(c.type==='scatter')options.series=[{...series,data:rows.map(r=>({value:[r[m.x]??r.x??null,r[m.y]??r.y??null],symbolSize:m.size?Math.max(3,Math.min(60,Math.abs(r[m.size]??1))):10}))}];
  else if(c.type==='radar'){
   options.radar.indicator=rows.map(r=>({name:String(r[m.category]),max:Math.max(1,...rows.map(v=>Math.abs(v[m.value])))*1.2}));
   options.series=[{...series,data:[{name:c.title,value:rows.map(r=>r[m.value])}]}];
  }else if(c.type==='heatmap'){
   const xs=[...new Set(rows.map(r=>String(r[m.x])))],ys=[...new Set(rows.map(r=>String(r[m.y])))];options.xAxis.data=xs;options.yAxis.data=ys;options.series=[{...series,data:rows.map(r=>[xs.indexOf(String(r[m.x])),ys.indexOf(String(r[m.y])),r[m.value]])}];options.visualMap.max=Math.max(1,...rows.map(r=>r[m.value]));
  }else if(c.type==='sankey'){
   options.series=[{...series,data:[...new Set(rows.flatMap(r=>[String(r[m.source]),String(r[m.target])]))].map(name=>({name})),links:rows.map(r=>({source:String(r[m.source]),target:String(r[m.target]),value:r[m.value]}))}];
  }else{
   const axis=c.type==='bar-horizontal'?'yAxis':'xAxis',categories=[...new Set(rows.map(r=>String(r[m.category])))];
   options[axis]={...options[axis],type:'category',data:categories};
   const groups=m.series&&rows.length?[...new Set(rows.map(r=>String(r[m.series])))]:[''];
   const updated=groups.map((group,i)=>({...options.series[i]||series,name:group||series.name||c.title,data:categories.map(category=>{const match=rows.find(r=>String(r[m.category])===category&&(!m.series||String(r[m.series])===group));return match?.[m.value]??null;})}));
   // A3：多系列保留——供数只填它声明的系列，其余原系列保留样式并对齐新类目
   for(const extra of options.series.slice(updated.length))updated.push({...extra,data:(extra.data||[]).map(()=>null)});
   options.series=updated;
  }
 }
}
function materializeBoundComponent(component){return materializeSlotComponent(component);}
function refreshBindingPreview(){
 const d=bindingEditor,input=currentBindingInput();if(!d||!input)return;
 const result=d.results.get(input.id),fresh=result?.signature===bindingQuerySignature(input),status=document.querySelector('#binding-query-status'),data=document.querySelector('#binding-data-preview'),preview=document.querySelector('#binding-component-preview');
 status.textContent=d.querying?'正在执行样例查询…':fresh?result.error||`样例查询完成 · ${result.rows.length} / ${result.total} 行 · ${result.duration} ms${result.total>result.rows.length?' · 仅前 '+input.query.limit+' 行样例':''}`:'待查询 · 配置变更后需要重新预览';
 status.className=fresh&&result.error?'binding-error':'binding-note';
 data.innerHTML=fresh&&!result.error?dataTable(result.schema.map(f=>esc(f.label)),result.rows.slice(0,10).map(row=>result.schema.map(f=>esc(row[f.key]??'--')))):'<div class="binding-preview-empty">尚无有效查询结果</div>';
 disposeReportCharts(preview);preview.innerHTML='';
 const error=validateBindingDefinition(d.owner,d.config);bindingEditorError(error);
 if(!error&&d.config.targets.length&&d.config.targets.every(v=>{const i=d.config.inputs.find(i=>i.id===v.inputId),r=d.results.get(i?.id);return r&&!r.error&&r.signature===bindingQuerySignature(i)&&r.rows.length;})){
  const candidate=clone(d.owner);candidate.dataBindings=clone(d.config);preview.innerHTML=renderComponentEditorPreview(candidate);drawComponentCharts(preview);
 }
 document.querySelector('[data-binding-action=apply]').disabled=d.querying;
 document.querySelectorAll('#binding-config input,#binding-config select,#binding-config textarea,[data-binding-action]:not([data-binding-action=apply])').forEach(n=>n.disabled=d.querying);
}
async function queryBindingInputs(all=false){
 const d=bindingEditor;if(!d||d.querying)return;
 const inputs=all?d.config.inputs:[currentBindingInput()];
 for(const input of inputs){const error=validateBindingInput(input);if(error){bindingEditorError(error);return;}}
 const epoch=++bindingQueryEpoch;d.querying=true;refreshBindingPreview();const started=performance.now();
 await new Promise(resolve=>setTimeout(resolve,180));
 if(bindingEditor!==d||epoch!==bindingQueryEpoch)return;
 for(const input of inputs){const result=bindingRows(input);d.results.set(input.id,{...result,error:input.query.scenario==='error'?'样例请求失败，请调整场景后重试':'',signature:bindingQuerySignature(input),duration:Math.round(performance.now()-started)});}
 d.querying=false;refreshBindingPreview();
}
function applyBindingEditor(){
 const d=bindingEditor;if(!d||state.confirmed||busy||d.querying)return;
 if(d.version!==state.version||d.reportId!==state.activeReportId||getDesignComponent()?.id!==d.owner.id){bindingEditorError('报表版本或组件已变化，请关闭后重新配置');return;}
 const proposalError=d.proposalId&&assistantProposalReviewError('data',d.proposalId);
 if(proposalError){bindingEditorError(proposalError);return;}
 const error=validateBindingDefinition(d.owner,d.config);if(error){bindingEditorError(error);return;}
 if(JSON.stringify(ownerBindings(d.owner))===JSON.stringify(d.config)){if(d.proposalId)onAssistantBindingApplied(d,true);close();refreshReportAssistant();return;}
 for(const view of d.config.targets){const input=d.config.inputs.find(i=>i.id===view.inputId),r=d.results.get(input.id);if(!r||r.signature!==bindingQuerySignature(input)||r.error||!r.rows.length){bindingEditorError('请先成功查询所有已引用的数据输入；空结果不能替代有效数据');return;}}
 const t=editableReportTemplate(),next=clone(d.owner);next.dataBindings=clone(d.config);replaceDesignComponent(t,next);commit(t,'配置组件数据：'+next.title);onAssistantBindingApplied(d);close();render();toast('数据绑定已应用，画布使用离线样例');
}
function updateBindingInputFromText(input,text){
 if(!/温度|压力|功率|告警|运维|在线数|昨天|前一天|7天|一周|30天|一月|平均|最大|最小/.test(text))return '请明确数据主题或调整条件，例如“最近7天运行温度最大值”';
 if(/告警/.test(text)){input.catalogId='active-alarm';input.query.groupBy='status';}
 else if(/运维|在线数/.test(text)){input.catalogId='operation-overview';input.query.groupBy='none';}
 else if(/温度|压力|功率/.test(text)){input.catalogId='numeric-aggr';input.query.groupBy='none';input.query.point=/压力/.test(text)?'pressure':/功率/.test(text)?'power':'temperature';}
 if(/昨天|前一天/.test(text))input.query.period='yesterday';
 if(/7天|一周/.test(text))input.query.period='last7days';
 if(/30天|一月/.test(text))input.query.period='last30days';
 if(/最大/.test(text))input.query.aggregation='max';else if(/最小/.test(text))input.query.aggregation='min';else if(/平均/.test(text))input.query.aggregation='avg';
 return '';
}
function suggestBindingDraft(){
 const d=bindingEditor,input=currentBindingInput(),text=d.queryText.trim(),error=updateBindingInputFromText(input,text);if(error){bindingEditorError(error);return;}
 const view=ensureBindingView();view.inputId=input.id;view.mapping=defaultBindingMapping(currentBindingMeta(),bindingRows(input).schema);
 renderBindingEditor();toast('离线绑定草案已生成，请查询预览后应用');
}
function reportBindingLabel(t=state.template){const owners=[...(t?.sections||[]),...(t?.heading?[t.heading]:[])],count=owners.reduce((n,c)=>n+(c.dataBindings?.targets?.length||0),0),invalid=owners.filter(c=>bindingHealth(c).error).length,detached=t?.detachedBindings?.length||0;return (count?'离线样例绑定 '+count+' 项':'尚未绑定数据')+(invalid?' · '+invalid+' 项待校验':'')+(detached?' · '+detached+' 项待处理':'');}
document.addEventListener('click',event=>{
 if(event.target.closest('[data-inspector-toggle]')){
  setInspectorCollapsed(!inspectorCollapsed);
  return;
 }
 const tab=event.target.closest('[data-inspector-tab]');
 if(tab&&!tab.disabled){
  if(inspectorCollapsed){
   setInspectorCollapsed(false);
   if(tab.dataset.inspectorTab===inspectorActiveTab)return;
  }
  switchAssistantMode(tab.dataset.inspectorTab);
  document.querySelector(`[data-inspector-tab="${inspectorActiveTab}"]`)?.focus({preventScroll:true});
  return;
 }
 const button=event.target.closest('[data-binding-action]');if(!button||button.disabled)return;
 const action=button.dataset.bindingAction,d=bindingEditor;
 if(action==='open'){priorFocus=button;openBindingEditor();return;}
 if(action==='clear'){
  if(state.confirmed||busy)return;const component=getDesignComponent();if(!component?.dataBindings)return;
  modal('清除数据绑定',`<p>清除“${esc(component.title)}”的数据输入与映射？槽位与展示引用将保留，未绑定位置显示占位或空图表。</p>`,btn('取消','close')+bindingButton('确认清除','clear-confirm','unlink'));return;
 }
 if(action==='clear-confirm'){if(!state.confirmed&&!busy){const component=clone(getDesignComponent()),t=editableReportTemplate();delete component.dataBindings;replaceDesignComponent(t,component);commit(t,'清除组件数据绑定');close();render();}return;}
 if(!d||d.querying)return;
 if(action==='target'){d.targetKey=button.dataset.key;const view=currentBindingView();d.inputId=view?.inputId||d.inputId;renderBindingEditor();}
 else if(action==='bind-target'){ensureBindingView();renderBindingEditor();}
 else if(action==='unbind'){d.config.targets=d.config.targets.filter(v=>bindingKey(v.path,v.slot)!==d.targetKey);renderBindingEditor();}
 else if(action==='suggest')suggestBindingDraft();
 else if(action==='input'){d.inputId=button.dataset.id;renderBindingEditor();}
 else if(action==='add-input'){if(d.config.inputs.length>=20){bindingEditorError('最多添加 20 项数据输入');return;}const input={id:crypto.randomUUID(),name:'数据输入 '+(d.config.inputs.length+1),catalogId:'numeric-aggr',query:defaultBindingQuery()};d.config.inputs.push(input);d.inputId=input.id;renderBindingEditor();}
 else if(action==='remove-input'){
  if(d.config.inputs.length<=1){bindingEditorError('至少保留一项数据输入');return;}
  if(d.config.targets.some(v=>v.inputId===button.dataset.id)){bindingEditorError('此输入仍被展示目标引用，请先切换引用或解除目标绑定');return;}
  d.config.inputs=d.config.inputs.filter(i=>i.id!==button.dataset.id);d.inputId=d.config.inputs[0].id;renderBindingEditor();
 }else if(action==='query')queryBindingInputs();else if(action==='query-all')queryBindingInputs(true);else if(action==='apply')applyBindingEditor();
 else if(action==='insert-token'){const view=ensureBindingView();view.mapping.template=(view.mapping.template||'')+'{{'+button.dataset.field+'}}';renderBindingEditor();}
});
document.addEventListener('change',event=>{
 const n=event.target,d=bindingEditor;if(!d||d.querying)return;const input=currentBindingInput(),view=currentBindingView();if(!input)return;
 if(n.id==='binding-catalog'){
  input.catalogId=n.value;input.query=defaultBindingQuery(n.value);
  for(const target of d.config.targets.filter(v=>v.inputId===input.id))target.mapping=defaultBindingMapping(bindingTargetMeta(d.owner,target),bindingRows(input).schema);
  renderBindingEditor();
 }else if(n.id==='binding-view-input'){view.inputId=n.value;d.inputId=n.value;view.mapping=defaultBindingMapping(currentBindingMeta(),bindingRows(currentBindingInput()).schema);renderBindingEditor();}
 else if(n.dataset.bindingObject){input.query.objects=n.checked?[...new Set([...input.query.objects,n.dataset.bindingObject])]:input.query.objects.filter(id=>id!==n.dataset.bindingObject);refreshBindingPreview();}
 else if(n.dataset.bindingQuery){
  input.query[n.dataset.bindingQuery]=n.dataset.bindingQuery==='limit'?Number(n.value):n.value;
  if(n.dataset.bindingQuery==='groupBy')for(const target of d.config.targets.filter(v=>v.inputId===input.id))target.mapping=defaultBindingMapping(bindingTargetMeta(d.owner,target),bindingRows(input).schema);
  if(['period','groupBy'].includes(n.dataset.bindingQuery))renderBindingEditor();else refreshBindingPreview();
 }
 else if(n.dataset.bindingMap){view.mapping[n.dataset.bindingMap]=n.value;refreshBindingPreview();}
 else if(n.dataset.bindingColumn){const fields=view.mapping.columns||[];view.mapping.columns=n.checked?[...new Set([...fields,n.dataset.bindingColumn])]:fields.filter(f=>f!==n.dataset.bindingColumn);refreshBindingPreview();}
});
document.addEventListener('input',event=>{
 if(!bindingEditor||bindingEditor.querying)return;const n=event.target;
 if(n.hasAttribute('data-binding-name')){currentBindingInput().name=n.value;refreshBindingPreview();}
 if(n.id==='binding-demand')bindingEditor.queryText=n.value;
 if(n.matches('textarea[data-binding-map]')){currentBindingView().mapping[n.dataset.bindingMap]=n.value;refreshBindingPreview();}
});
document.addEventListener('keydown',event=>{
 const tab=event.target.closest('[data-inspector-tab]');if(!tab||!['ArrowLeft','ArrowRight'].includes(event.key))return;
 event.preventDefault();const next=tab.dataset.inspectorTab==='component'?'data':'component',button=document.querySelector(`[data-inspector-tab="${next}"]`);if(button&&!button.disabled)button.click();
});
