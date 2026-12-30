'use strict';
let slotEditor=null;
const SLOT_SHAPES=[['metric','数值'],['text','文本'],['line','时间 / 分类序列'],['pie','分类占比'],['table','数据表行集'],['scatter','散点 X/Y'],['heatmap','热力分类'],['sankey','流向权重'],['radar','雷达指标']];
function slotShape(type){return ['metrics','metric','gauge'].includes(type)?'metric':type==='text'?'text':['pie','donut','rose','funnel'].includes(type)?'pie':['line','bar','bar-horizontal','stacked'].includes(type)?'line':type;}
function slotValueType(shape){return shape==='metric'?'number':shape==='text'?'string':'rows';}
function slotCompatible(targetType,slot){const shape=slotShape(targetType);return targetType==='text'?slot.valueType!=='rows':targetType==='table'?slot.valueType==='rows':shape===slot.shape||['line','pie','radar'].includes(shape)&&['line','pie','radar'].includes(slot.shape);}
function slotMeta(slot){return {key:bindingKey([],'data:'+slot.id),path:[],slot:'data:'+slot.id,slotId:slot.id,label:slot.label,type:slot.shape};}
function slotContracts(component){return component.dataSlots||[];}
function slotTextBlocks(component,path=[]){
 const blocks=component.type==='text'?(component.text?.blocks||[]).map(block=>({path,block,label:component.title+' / '+block.id})):[];
 for(const child of component.custom?.items||[])blocks.push(...slotTextBlocks(child,[...path,child.id]));return blocks;
}
function slotReferences(component){
 const refs=clone(component.slotReferences||[]);
 for(const item of slotTextBlocks(component))for(const match of item.block.content.matchAll(/\{\{slots\.([A-Za-z][A-Za-z0-9_]*)\}\}/g)){
  if(!refs.some(r=>r.slotId===match[1]&&r.textToken&&bindingKey(r.path,r.slot)===bindingKey(item.path,'text:'+item.block.id)))refs.push({path:item.path,slot:'text:'+item.block.id,slotId:match[1],textToken:true});
 }return refs;
}
function migrateSlotOwner(component){
 const c=component;if(!c.dataBindings||c.dataBindings.version!==1||!c.dataBindings.targets?.length)return c;
 const targets=displayBindingTargets(c);if(c.dataBindings.targets.some(v=>!targets.some(t=>t.key===bindingKey(v.path,v.slot))))return c;
 c.dataSlots||=[];c.slotReferences||=[];
 for(const [index,view] of c.dataBindings.targets.entries()){
  const meta=displayBindingTargets(c).find(t=>bindingKey(t.path,t.slot)===bindingKey(view.path,view.slot));
  if(!meta)continue;
  let id='legacy_'+(index+1);while(c.dataSlots.some(s=>s.id===id))id+='_copy';
  const shape=slotShape(meta.type),item=meta.slot.startsWith('metric:')?componentAtPath(c,meta.path)?.metrics?.items.find(i=>i.id===meta.slot.slice(7)):null;
  c.dataSlots.push({id,label:meta.label,description:'由原直接绑定迁移',shape,valueType:slotValueType(shape),required:true,format:item?.format||(shape==='text'?'text':'number'),precision:item?.precision??1,unit:view.mapping.unit||'',persisted:true});
  c.slotReferences.push({path:[...view.path],slot:view.slot,slotId:id,targetType:meta.type});
  Object.assign(view,{slotId:id,path:[],slot:'data:'+id,targetType:shape});
 }
 if(c.dataBindings.targets.some(v=>!v.slotId))return c;
 c.dataBindings.version=2;return c;
}
function slotDisplayValue(value,s){
 if(value===null||value===undefined)return '--';
 if(s.valueType==='string')return String(value);
 return formatReportValue(value,{format:s.format==='integer'?'number':s.format,precision:s.format==='integer'?0:s.precision,grouping:true,emptyText:'--'});
}
function textSlotInsertControls(block){
 const slots=slotContracts(textEditorDraft.component).filter(s=>s.valueType!=='rows');
 return `<div class="text-slot-insert"><select aria-label="文本块数据槽位" data-text-slot-select><option value="">选择已有数据槽位</option>${slots.map(s=>`<option value="${esc(s.id)}">${esc(s.label)} · ${esc(s.id)}</option>`).join('')}</select><button type="button" class="btn small" data-slot-text-insert ${!slots.length?'disabled':''}>${ico('braces')}插入数据槽位</button></div>`;
}
document.addEventListener('click',event=>{
 const b=event.target.closest('[data-slot-text-insert]');if(!b||b.disabled||!textEditorDraft)return;
 const root=b.closest('[data-block-id]'),id=root.querySelector('[data-text-slot-select]').value;if(!id){textEditorError('请先选择一个已声明槽位');return;}
 const node=root.querySelector('textarea'),token='{{slots.'+id+'}}',start=node.selectionStart,content=node.value.slice(0,start)+token+node.value.slice(node.selectionEnd);
 textEditorDraft.component.slotReferences=(textEditorDraft.component.slotReferences||[]).filter(r=>r.path.length||r.slot!=='text:'+root.dataset.blockId);
 node.value=content;textEditorDraft.text.blocks.find(block=>block.id===root.dataset.blockId).content=content;renderTextEditorPreview();node.focus();node.setSelectionRange(start+token.length,start+token.length);
});
function materializeSlotComponent(component){
 // G3（20261224）：已填充目标直通——带数载荷由服务端物化并带 payloadFill
 // 标记（仅载荷携带，正式定义不带）。跳过绑定取数/重复归约/全局供数缓存，
 // 避免预览值被二次填充覆盖（历史「预览与保存值不一致」故障形态）。
 if(component&&component.payloadFill&&component.payloadFill.filled===true)return component;
 if(!component.dataSlots?.length&&!component.dataBindings?.targets?.length&&!slotTextBlocks(component).some(({block})=>block.content.includes('{{slots.')))return component;
 const c=migrateSlotOwner(normalizeReportComponent(clone(component))),values=new Map(),data=ownerBindings(c);
 const error=validateSlotContract(c)||(data.targets.length?validateBindingDefinition(c,data):'');
 const supply=window.reportAgentSupply instanceof Map?window.reportAgentSupply.get(component.id):null;
 for(const s of slotContracts(c)){
  const view=data.targets.find(v=>v.slotId===s.id),input=data.inputs.find(i=>i.id===view?.inputId);
  const supplyPayload=supply&&supply.slots?supply.slots[s.id]:null;
  // 复审第十一轮（E）：冻结供数（运行归档/发布快照渲染）——绑定不重取数、
  // 不按映射重算归约，只消费冻结载荷里**已归档**的行/值。
  const frozen=!!(supply&&supply.frozen);
  const effView=frozen?null:view,effInput=frozen?null:input;
  // 供数取值规则（复审定稿）：**当前有效绑定决定显示值**——有绑定的槽位
  // 按其查询与映射取数（含用户人工改绑后的新绑定）；模拟供数只填充**未
  // 绑定**的槽位，不得覆盖已保存的绑定。展示候选只改颜色/样式时不改数据。
  let rows=[];if(!frozen&&!error&&effInput&&effInput.query.scenario==='normal')rows=bindingRows(effInput).rows;
  if(!rows.length&&supplyPayload&&s.valueType==='rows')rows=supplyPayload.rows||[];
  const unbound=!effView||!effInput||!rows.length;
  const value=unbound?(supplyPayload?(s.valueType==='rows'?supplyPayload.rows:supplyPayload.value):null):s.shape==='text'?effView.mapping.template.replace(/\{\{\s*([^{}]+?)\s*\}\}/g,(_,key)=>String(bindingReduce(rows,key.trim(),effView.mapping.reducer)??'--')):s.shape==='metric'?bindingReduce(rows,effView.mapping.value,effView.mapping.reducer):rows;
  values.set(s.id,value);
  for(const ref of slotReferences(c).filter(r=>r.slotId===s.id&&!r.textToken)){
   const target=componentAtPath(c,ref.path);if(!target)continue;
   if(ref.slot==='title'){
    // C2（20261225）：图表标题标量位——画布侧同样解析 {{slots.x}} 为同源值
    const opts=target.options&&typeof target.options==='object'?target.options:null;
    const titleCfg=opts&&typeof opts.title==='object'?opts.title:null;
    if(titleCfg&&typeof titleCfg.text==='string'&&titleCfg.text.includes('{{slots.'))
     titleCfg.text=titleCfg.text.replace(/\{\{slots\.([A-Za-z][A-Za-z0-9_]*)\}\}/g,(_,id)=>{
      const v=values.get(id);return v===undefined?'--':slotDisplayValue(v,s);});
   }
   else if(ref.slot.startsWith('text:')){const block=target.text?.blocks.find(b=>b.id===ref.slot.slice(5));if(block)block.content=slotDisplayValue(value,s);}
   else if(s.valueType==='rows'){
    // G3（20261224）：计划驱动槽位按引用声明的字段/系列映射填充（与后端
    // apply_supply_to_component 同语义）——nameField/valueField 取列，
    // series 数组按稳定系列 ID 逐系列填充；未声明的系列保留原数据。
    const planRows=supplyPayload&&supplyPayload.source==='displayPlan'
      &&Array.isArray(supplyPayload.rows)?supplyPayload.rows:null;
    // 计划驱动的表格：行集按声明源直填，不扩列、不截断（与后端同语义）
    if(planRows&&target&&target.type==='table'&&target.table&&typeof target.table==='object'){
     target.table.rows=planRows.map(row=>({...row}));
     continue;
    }
    const planOptions=target&&target.options&&typeof target.options==='object'
      &&Array.isArray(target.options.series)?target.options:null;
    if(planRows&&planOptions&&(ref.nameField||ref.series)){
     const nf=String(ref.nameField||'name'),vf=String(ref.valueField||'value');
     const mapped=(ref.series&&ref.series.length)?ref.series.map(entry=>{
      const sid=String((entry&&entry.seriesId)||'');
      const dest=planOptions.series.find(x=>x&&(x.id===sid||x.name===sid));
      if(!dest)return null;
      const enf=String((entry&&entry.nameField)||nf),evf=String((entry&&entry.valueField)||vf);
      dest.data=planRows.map(row=>({name:row[enf],value:row[evf]}));
      return true;
     }).filter(Boolean):[];
     const noSeriesList=!(ref.series&&ref.series.length);
     let planMapped=false;
     if(mapped.length||(noSeriesList&&planOptions.series[0])){
      const dest=noSeriesList?planOptions.series[0]:null;
      if(dest)dest.data=planRows.map(row=>({name:row[nf],value:row[vf]}));
      if(planOptions.tooltip===undefined)
       planOptions.tooltip={show:true,trigger:'item',formatter:'{b}: {c} ({d}%)'};
      planMapped=true;
     }
     if(planMapped)continue; // 已按声明映射填充，跳过通用绑定视图覆盖
    }
    const mapping=effView?.mapping||defaultBindingMapping(slotMeta(s),bindingRows({catalogId:'numeric-aggr',query:defaultBindingQuery()}).schema);
    // 复审第九轮（E）：未绑定且无供数时保留定义自带的静态示例数据（发布快照
    // 详情/画布示例可见）；已绑定（view 存在）但空仍清空，空态可见不伪装。
    const chartRows=(Array.isArray(value)&&value.length)?value:[];
    if(effView||chartRows.length)applyBindingView(c,ref,effInput||{catalogId:'numeric-aggr'},chartRows,mapping);
   }else{
    const item=ref.slot.startsWith('metric:')?target.metrics?.items.find(i=>i.id===ref.slot.slice(7)):null;
    if(item){item.value=value;item.format=s.format==='integer'?'number':s.format;item.precision=s.format==='integer'?0:s.precision;item.emptyText='--';item.unit=s.unit||(effInput&&effView?bindingValueUnit(effView.mapping.value,effInput,rows,effView.mapping.reducer):'');}
    else if(target.type==='gauge'){target.options.series=Array.isArray(target.options.series)?target.options.series:[target.options.series];target.options.series[0].data=[{name:s.label,value}];}
   }
  }
 }
 for(const {block}of slotTextBlocks(c))block.content=block.content.replace(/\{\{slots\.([A-Za-z][A-Za-z0-9_]*)\}\}/g,(_,id)=>{const s=slotContracts(c).find(s=>s.id===id);return s?slotDisplayValue(values.get(id),s):'[失效槽位:'+id+']';});
 // The canvas can receive the definition plus archived supply instead of a filled preview.
 function fillChartTitles(node){
  const title=node.options?.title;
  if(!['custom','table','metrics','text','image'].includes(node.type)){
   for(const entry of Array.isArray(title)?title:[title])for(const field of ['text','subtext']){
    if(typeof entry?.[field]!=='string')continue;
    entry[field]=entry[field].replace(/(?<!\\)\{\{slots\.([A-Za-z][A-Za-z0-9_]*)\}\}/g,(_,id)=>{
     const slot=slotContracts(c).find(s=>s.id===id);
     if(!slot||slot.valueType==='rows')return '[失效槽位:'+id+']';
     const value=values.get(id);
     return slot.valueType==='number'&&typeof value==='number'&&Number.isInteger(value)
      ?value.toLocaleString('en-US'):slotDisplayValue(value,slot);
    });
   }
  }
  for(const child of node.custom?.items||[])fillChartTitles(child);
 }
 fillChartTitles(c);
 return c;
}
function generateSlotsFromTargets(component){
 const c=component;c.dataSlots||=[];c.slotReferences||=[];
 for(const target of displayBindingTargets(c)){
  if(slotReferences(c).some(r=>bindingKey(r.path,r.slot)===target.key))continue;
  let id='slot_'+(c.dataSlots.length+1);while(c.dataSlots.some(s=>s.id===id))id+='_new';
  const shape=slotShape(target.type),item=target.slot.startsWith('metric:')?componentAtPath(c,target.path)?.metrics?.items.find(i=>i.id===target.slot.slice(7)):null;c.dataSlots.push({id,label:target.label,description:'',shape,valueType:slotValueType(shape),required:true,format:item?.format||(shape==='metric'?'number':'text'),precision:item?.precision??1,unit:''});
  c.slotReferences.push({path:target.path,slot:target.slot,slotId:id,targetType:target.type});
 }return c;
}
function validateSlotContract(c){try{return checkSlotContract(c);}catch{return '槽位或展示结构无效，请检查组件配置';}}
function checkSlotContract(c){
 const slots=c.dataSlots||[];if(!Array.isArray(slots)||slots.length>100)return '数据槽位必须为最多 100 项的数组';
 const ids=new Set();for(const s of slots){
  if(!s||typeof s.id!=='string'||!/^[A-Za-z][A-Za-z0-9_]{0,79}$/.test(s.id)||ids.has(s.id))return '槽位 ID 必须唯一，使用字母开头的字母、数字或下划线';ids.add(s.id);
  if(typeof s.label!=='string'||!s.label.trim()||!SLOT_SHAPES.some(([shape])=>shape===s.shape)||s.valueType!==slotValueType(s.shape))return '槽位名称、类型或数据角色无效';
  if(!['text','number','integer','percent'].includes(s.format)||!Number.isInteger(s.precision)||s.precision<0||s.precision>6||typeof s.unit!=='string'||typeof s.required!=='boolean')return '槽位格式、精度、单位或必填标记无效';
 }
 if(c.slotReferences!==undefined&&!Array.isArray(c.slotReferences))return '展示引用必须为数组';
 const targets=displayBindingTargets(c),positions=new Set();
 for(const ref of slotReferences(c)){
  const s=slots.find(s=>s.id===ref.slotId),target=targets.find(t=>t.key===bindingKey(ref.path,ref.slot));
  if(!s)return '展示引用了不存在的槽位：'+ref.slotId;if(!target)return '槽位展示位置已失效：'+ref.slotId;
  if(target.type==='text'){if(s.valueType==='rows')return '文本只能引用数值或文本槽位';}
  else if(!slotCompatible(target.type,s))return '槽位与展示位置的数据类型或角色不兼容：'+s.label;
  if(!ref.textToken){if(positions.has(target.key))return '同一展示位置不能重复绑定多个槽位';positions.add(target.key);}
  if(target.type==='text'&&!ref.textToken&&slotReferences(c).some(r=>r.textToken&&bindingKey(r.path,r.slot)===target.key))return '文本块不能同时使用整块绑定与内嵌槽位标记，请移除整块引用';
 }
 return '';
}
function renderSlotInspector(component){
 const c=migrateSlotOwner(clone(component)),slots=slotContracts(c),error=validateSlotContract(c),locked=state.confirmed||busy;
 return `<section class="slot-inspector"><div class="row between"><h3>数据槽位</h3>${tag(slots.length+' 项')}</div>${slots.slice(0,4).map(s=>`<div class="slot-summary"><strong>${esc(s.label)}</strong><small>${esc(s.id)} · ${slotReferences(c).filter(r=>r.slotId===s.id).length} 处引用</small></div>`).join('')}${error?`<div class="binding-error">${esc(error)}</div>`:''}<button type="button" class="btn small" data-slot-action="open" ${locked?'disabled':''}>${ico('tags')}${slots.length?'管理槽位与展示引用':'声明数据槽位'}</button></section>`;
}
function openSlotEditor(){
 if(state.confirmed||busy)return;const c=getDesignComponent();if(!c)return;
 slotEditor={component:migrateSlotOwner(normalizeReportComponent(clone(c))),version:state.version,reportId:state.activeReportId,selectedId:null};
 modal('声明数据槽位','<div class="slot-editor-layout"><section id="slot-editor-list"></section><section id="slot-editor-form"></section></div><div id="slot-editor-error" class="binding-error" role="alert"></div>',btn('取消','close')+'<button type="button" class="btn primary" data-slot-action="save">'+ico('save')+'应用槽位配置</button>');
 document.querySelector('.modal').classList.add('slot-dialog');slotEditor.selectedId=slotEditor.component.dataSlots?.[0]?.id;renderSlotEditor();
}
function clearSlotEditor(){slotEditor=null;document.querySelector('.modal')?.classList.remove('slot-dialog');document.querySelector('#slot-editor-list')?.replaceChildren();document.querySelector('#slot-editor-form')?.replaceChildren();}
function slotError(text){document.querySelector('#slot-editor-error').textContent=text;}
function renderSlotEditor(){
 const d=slotEditor;if(!d)return;const previousTarget=document.querySelector('#slot-reference-target')?.value,c=d.component,slots=slotContracts(c),s=slots.find(s=>s.id===d.selectedId),targets=displayBindingTargets(c);
 document.querySelector('#slot-editor-list').innerHTML=`<h3>${esc(c.title)}</h3><div class="slot-editor-tools"><button type="button" class="btn small" data-slot-action="add">${ico('plus')}添加槽位</button><button type="button" class="btn small slot-agent-action" data-slot-action="generate" aria-label="自动生成数据槽位" title="根据当前展示目标自动生成槽位（离线规则）"><span class="agent-mark" aria-hidden="true">${ico('sparkles')}</span><span>自动生成</span></button></div>${slots.map(s=>`<button type="button" class="slot-list-item ${s.id===d.selectedId?'active':''}" data-slot-action="select" data-slot-id="${esc(s.id)}"><strong>${esc(s.label)}</strong><small>${esc(s.id)} · ${s.valueType}${s.required?' · 必填':''}</small></button>`).join('')||'<p class="binding-note">尚未声明数据槽位</p>'}`;
 document.querySelector('#slot-editor-form').innerHTML=s?`<div class="row between"><h3>槽位定义</h3><button type="button" class="icon" data-slot-action="delete" title="删除槽位" aria-label="删除槽位">${ico('trash-2')}</button></div><div class="slot-form-grid"><label>稳定 ID<input data-slot-field="id" value="${esc(s.id)}" maxlength="80" ${s.persisted?'readonly':''}></label><label>槽位名称<input data-slot-field="label" value="${esc(s.label)}" maxlength="100"></label><label>类型与数据角色<select data-slot-field="shape">${SLOT_SHAPES.map(([v,l])=>`<option value="${v}" ${s.shape===v?'selected':''}>${l}</option>`).join('')}</select></label><label>单位<input data-slot-field="unit" maxlength="30" value="${esc(s.unit)}"></label><label>显示格式<select data-slot-field="format">${[['text','文本'],['number','数值'],['integer','整数'],['percent','百分比（比例值）']].map(([v,l])=>`<option value="${v}" ${s.format===v?'selected':''}>${l}</option>`).join('')}</select></label><label>小数位<input type="number" min="0" max="6" data-slot-field="precision" value="${s.precision}"></label><label class="slot-checkbox"><input type="checkbox" data-slot-field="required" ${s.required?'checked':''}>必填槽位</label><label class="slot-wide">业务说明<textarea data-slot-field="description" rows="2">${esc(s.description||'')}</textarea></label></div><section class="slot-reference-section"><h3>展示引用</h3><label>展示位置<select id="slot-reference-target">${targets.map(t=>`<option value="${esc(t.key)}">${esc(t.label)}</option>`).join('')}</select></label><div class="row"><button type="button" class="btn small" data-slot-action="reference">${ico('link')}引用到此位置</button><button type="button" class="btn small" data-slot-action="insert">${ico('braces')}插入文本标记</button></div><label>文本内容（选中文本位置时可插入）<textarea id="slot-text-content" rows="3"></textarea></label><div class="slot-reference-list">${slotReferences(c).filter(r=>r.slotId===s.id).map((r,i)=>`<div><span>${esc(targets.find(t=>t.key===bindingKey(r.path,r.slot))?.label||'失效位置')} ${r.textToken?'· 文本标记':''}</span><button type="button" class="icon" data-slot-action="unreference" data-ref-index="${i}" title="移除此引用" aria-label="移除此引用">${ico('unlink')}</button></div>`).join('')||'<p class="binding-note">未引用 · 可复用到多个兼容位置</p>'}</div><small>文本标记：<code>{{slots.${esc(s.id)}}}</code>；不执行表达式或脚本。</small></section>`:'<div class="properties-empty">添加或选择一个槽位</div>';
 if(s){if(targets.some(t=>t.key===previousTarget))document.querySelector('#slot-reference-target').value=previousTarget;updateSlotTextTarget();}icons();slotError('');
}
function slotSelectedTarget(){return displayBindingTargets(slotEditor.component).find(t=>t.key===document.querySelector('#slot-reference-target')?.value);}
function updateSlotTextTarget(){const t=slotSelectedTarget(),node=document.querySelector('#slot-text-content'),block=t?.slot.startsWith('text:')?componentAtPath(slotEditor.component,t.path)?.text.blocks.find(b=>b.id===t.slot.slice(5)):null;node.disabled=!block;node.value=block?.content||'';document.querySelector('[data-slot-action=insert]').disabled=!block;}
function saveSlotEditor(){
 const d=slotEditor;if(!d||state.confirmed||busy)return;
 if(d.version!==state.version||d.reportId!==state.activeReportId||getDesignComponent()?.id!==d.component.id)return slotError('报表或目标已变化，请重新打开配置');
 const error=validateSlotContract(d.component);if(error)return slotError(error);
 for(const s of d.component.dataSlots||[])s.persisted=true;
 if(JSON.stringify(d.component)===JSON.stringify(getDesignComponent())){close();return;}
 const t=editableReportTemplate();replaceDesignComponent(t,d.component);commit(t,'配置数据槽位与展示引用');close();render();toast('槽位配置已保存，可在数据配置中完成绑定');
}
document.addEventListener('click',event=>{
 const b=event.target.closest('[data-slot-action]');if(!b||b.disabled)return;const action=b.dataset.slotAction;if(action==='open')return openSlotEditor();
 const d=slotEditor;if(!d)return;const c=d.component,s=c.dataSlots?.find(s=>s.id===d.selectedId);
 if(action==='save')return saveSlotEditor();
 if(action==='select')d.selectedId=b.dataset.slotId;
 else if(action==='add'){c.dataSlots||=[];const id='slot_'+crypto.randomUUID().replace(/-/g,'').slice(0,8);c.dataSlots.push({id,label:'新槽位',description:'',shape:'metric',valueType:'number',required:true,format:'number',precision:0,unit:''});d.selectedId=id;}
 else if(action==='generate'){generateSlotsFromTargets(c);d.selectedId||=c.dataSlots[0]?.id;}
 else if(action==='delete'&&s){
  const refs=slotReferences(c).filter(r=>r.slotId===s.id),bindings=c.dataBindings?.targets?.filter(v=>v.slotId===s.id)||[];
  if(!confirm(`删除槽位“${s.label}”？将同时移除 ${refs.length} 处展示引用和 ${bindings.length} 项绑定。`))return;
  for(const {block} of slotTextBlocks(c))block.content=block.content.split('{{slots.'+s.id+'}}').join('');
  c.slotReferences=(c.slotReferences||[]).filter(r=>r.slotId!==s.id);if(c.dataBindings)c.dataBindings.targets=c.dataBindings.targets.filter(v=>v.slotId!==s.id);
  c.dataSlots=c.dataSlots.filter(v=>v.id!==s.id);d.selectedId=c.dataSlots[0]?.id;
 }else if(['reference','insert'].includes(action)&&s){
  const target=slotSelectedTarget();if(!target)return;
  if(target.type==='text'&&s.valueType==='rows')return slotError('文本不能引用数据集槽位');
  if(!slotCompatible(target.type,s))return slotError('该展示位置与槽位的数据角色不兼容');
  if(action==='insert'){
   const node=document.querySelector('#slot-text-content'),block=componentAtPath(c,target.path).text.blocks.find(b=>b.id===target.slot.slice(5)),token='{{slots.'+s.id+'}}';
   block.content=node.value.slice(0,node.selectionStart)+token+node.value.slice(node.selectionEnd);c.slotReferences=(c.slotReferences||[]).filter(r=>bindingKey(r.path,r.slot)!==target.key);
  }else{c.slotReferences=(c.slotReferences||[]).filter(r=>bindingKey(r.path,r.slot)!==target.key);c.slotReferences.push({path:target.path,slot:target.slot,slotId:s.id,targetType:target.type});}
 }else if(action==='unreference'&&s){const ref=slotReferences(c).filter(r=>r.slotId===s.id)[Number(b.dataset.refIndex)];if(ref?.textToken){const block=componentAtPath(c,ref.path).text.blocks.find(b=>b.id===ref.slot.slice(5));block.content=block.content.split('{{slots.'+s.id+'}}').join('');}else c.slotReferences=(c.slotReferences||[]).filter(r=>JSON.stringify(r)!==JSON.stringify(ref));}
 renderSlotEditor();
});
document.addEventListener('input',event=>{
 const d=slotEditor;if(!d)return;const n=event.target,s=d.component.dataSlots?.find(s=>s.id===d.selectedId);if(!s)return;
 if(n.dataset.slotField){const key=n.dataset.slotField,old=s.id;s[key]=n.type==='checkbox'?n.checked:key==='precision'?Number(n.value):n.value;if(key==='shape'){s.valueType=slotValueType(s.shape);renderSlotEditor();}if(key==='id'){d.selectedId=s.id;for(const r of d.component.slotReferences||[])if(r.slotId===old)r.slotId=s.id;for(const v of d.component.dataBindings?.targets||[])if(v.slotId===old){v.slotId=s.id;v.slot='data:'+s.id;}for(const {block}of slotTextBlocks(d.component))block.content=block.content.split('{{slots.'+old+'}}').join('{{slots.'+s.id+'}}');}}
 if(n.id==='slot-text-content'){const t=slotSelectedTarget();if(t?.type==='text')componentAtPath(d.component,t.path).text.blocks.find(b=>b.id===t.slot.slice(5)).content=n.value;}
});
document.addEventListener('change',event=>{if(slotEditor&&event.target.id==='slot-reference-target')updateSlotTextTarget();});

function ensureDataSlotsExampleReport(){
 const id='EXAMPLE-DATA-SLOTS';if(state.policies.some(p=>p.id===id))return false;
 const metric=normalizeReportComponent({id:'total',title:'设备总数',type:'metrics',layout:{x:0,y:0,w:4,h:1}});metric.metrics.items=metric.metrics.items.slice(0,1);metric.metrics.items[0].id='count';metric.metrics.items[0].label='设备总数';
 const text=normalizeReportComponent({id:'sentence',title:'运行说明',type:'text',layout:{x:4,y:0,w:8,h:1}});text.text.blocks=[{id:'summary',format:'plain',content:'本期设备总数 {{slots.deviceCount}} 台。\n指标卡与本段文字共用同一个数据槽位。',style:{}}];
 const chart=normalizeReportComponent({id:'trend',title:'运行温度趋势',type:'line',layout:{x:0,y:1,w:8,h:1}}),table=normalizeReportComponent({id:'details',title:'温度采样明细',type:'table',layout:{x:8,y:1,w:4,h:1}});
 table.table.columns=[{id:'time',key:'time',title:'采样时间',format:'text',width:120},{id:'value',key:'value',title:'温度',format:'number',precision:1,width:70},{id:'unit',key:'unit',title:'单位',format:'text',width:50}];
 const count={id:'deviceCount',label:'设备总数',shape:'metric',valueType:'number',description:'共享给指标卡和文本的设备总数',unit:'台',format:'integer',precision:0,required:true,persisted:true},trend={id:'temperatureTrend',label:'温度趋势数据集',shape:'line',valueType:'rows',description:'时间、温度值与设备系列；图表和明细表共享',unit:'',format:'text',precision:1,required:true,persisted:true};
 const inputs=[{id:'count-input',name:'机组概况',catalogId:'operation-overview',query:defaultBindingQuery()},{id:'trend-input',name:'温度小时聚合',catalogId:'numeric-aggr',query:defaultBindingQuery()}];
 const c=normalizeReportComponent({id:'slot-overview',title:'槽位绑定演示',type:'custom',layout:{x:0,y:0,w:3,h:2},custom:{grid:{columns:12,rows:2,gap:12},padding:8,overflow:'scroll',items:[metric,text,chart,table]}});
 c.dataSlots=[count,trend];c.slotReferences=[{path:['total'],slot:'metric:count',slotId:count.id},{path:['trend'],slot:'chart',slotId:trend.id},{path:['details'],slot:'table',slotId:trend.id}];
 c.dataBindings={version:2,inputs,targets:[{...slotMeta(count),targetType:'metric',inputId:inputs[0].id,mapping:{...defaultBindingMapping(slotMeta(count),bindingRows(inputs[0]).schema),value:'unitCount'}},{...slotMeta(trend),targetType:'line',inputId:inputs[1].id,mapping:defaultBindingMapping(slotMeta(trend),bindingRows(inputs[1]).schema)}]};
 const t={title:'数据槽位绑定示例',accent:'#4272ff',grid:{preset:'3x3',columns:3,rows:3},sections:[c]};normalizeReportHeading(t);normalizeReportBackground(t);
 state.policies.push({id,code:'example_data_slots',name:t.title,description:'人工声明、共享引用与数据绑定的离线示例',trigger:'手动',version:'v1 / 草稿',status:'草稿',result:'--'});
 state.designs||={};state.designs[id]={template:t,version:1,versions:[{version:1,template:clone(t),summary:'创建数据槽位离线示例',time:'初始版本'}],confirmed:false,messages:[{role:'agent',text:'这是离线槽位示例：设备总数由指标卡与文本共享，温度数据集由折线图和明细表共享。可选中组件后分别管理槽位和数据绑定。',meta:'数据来自离线样例，不是真实设备统计'}],designStep:4};return true;
}
