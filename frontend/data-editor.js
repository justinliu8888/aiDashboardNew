'use strict';
let dataEditorDraft=null,dataEditorTimer;
function clearDataEditor(){clearTimeout(dataEditorTimer);dataEditorDraft=null;document.querySelector('#data-editor-preview')?.replaceChildren();}
function dataEditorError(message){const el=document.querySelector('#data-editor-error');if(el)el.textContent=message;}
function dataFormatOptions(value){return [['text','文本'],['number','数字'],['percent','百分比']].map(([v,label])=>`<option value="${v}" ${value===v?'selected':''}>${label}</option>`).join('');}
function dataEntryButtons(i,length){return `<div class="row"><button type="button" class="icon" data-action="data-entry-up" title="前移" aria-label="前移配置项" ${i===0?'disabled':''}>${ico('arrow-up')}</button><button type="button" class="icon" data-action="data-entry-down" title="后移" aria-label="后移配置项" ${i===length-1?'disabled':''}>${ico('arrow-down')}</button><button type="button" class="icon" data-action="data-entry-delete" title="删除配置项" aria-label="删除配置项">${ico('trash-2')}</button></div>`;}
function metricEntryForms(){
 const config=dataEditorDraft.config;
 return config.items.map((item,i)=>`<section class="data-entry" data-entry-id="${esc(item.id)}"><div class="data-entry-head"><strong>指标 ${i+1}</strong>${dataEntryButtons(i,config.items.length)}</div><div class="data-field-grid"><label>名称<input data-item-field="label" maxlength="100" value="${esc(item.label)}"></label><label>示例值<input data-item-field="value" value="${esc(item.value??'')}"></label><label>单位<input data-item-field="unit" value="${esc(item.unit||'')}"></label><label>格式<select data-item-field="format">${dataFormatOptions(item.format||'text')}</select></label><label>小数位<input type="number" min="0" max="6" data-item-field="precision" value="${item.precision??0}"></label><label>数值字号<input type="number" min="8" max="72" data-item-field="valueSize" value="${item.valueStyle?.fontSize??config.valueStyle?.fontSize??22}"></label><label>数值颜色<input type="color" data-item-field="valueColor" value="${textEditorColor(item.valueStyle?.color||config.valueStyle?.color||'#ffffff')}"></label><label class="data-check"><input type="checkbox" data-item-field="grouping" ${item.grouping!==false?'checked':''}>千分位</label><label class="data-span">说明<input data-item-field="description" maxlength="1000" value="${esc(item.description||'')}"></label></div></section>`).join('')||'<div class="data-editor-empty">暂无指标</div>';
}
function tableColumnForms(){
 const columns=dataEditorDraft.config.columns;
 return columns.map((col,i)=>`<section class="data-entry" data-entry-id="${esc(col.id)}"><div class="data-entry-head"><strong>列 ${i+1}</strong>${dataEntryButtons(i,columns.length)}</div><div class="data-field-grid"><label>列标题<input data-column-field="title" maxlength="100" value="${esc(col.title)}"></label><label>字段<input data-column-field="key" maxlength="80" value="${esc(col.key)}"></label><label>宽度<input type="number" min="40" max="600" data-column-field="width" value="${col.width??''}" placeholder="自动"></label><label>格式<select data-column-field="format">${dataFormatOptions(col.format||'text')}</select></label><label>小数位<input type="number" min="0" max="6" data-column-field="precision" value="${col.precision??0}"></label><label>对齐<select data-column-field="align">${[['left','左对齐'],['center','居中'],['right','右对齐']].map(([v,label])=>`<option value="${v}" ${(col.align||'left')===v?'selected':''}>${label}</option>`).join('')}</select></label><label class="data-check"><input type="checkbox" data-column-field="visible" ${col.visible!==false?'checked':''}>显示此列</label><label class="data-check"><input type="checkbox" data-column-field="grouping" ${col.grouping!==false?'checked':''}>千分位</label></div></section>`).join('')||'<div class="data-editor-empty">暂无列配置</div>';
}
function tableRowForms(){
 const draft=dataEditorDraft,rows=draft.config.rows||[],cols=draft.config.columns,maxPage=Math.max(0,Math.ceil(rows.length/10)-1);draft.dataPage=Math.max(0,Math.min(draft.dataPage,maxPage));
 const start=draft.dataPage*10;
 return `<div class="data-rows-scroll"><table class="data-edit-rows"><thead><tr><th>#</th>${cols.map(c=>`<th>${esc(c.title)}</th>`).join('')}<th></th></tr></thead><tbody>${rows.slice(start,start+10).map((row,i)=>`<tr data-row-index="${start+i}"><td>${start+i+1}</td>${cols.map(c=>{const value=Object.hasOwn(row,c.key)?row[c.key]:null;return `<td><input data-row-key="${esc(c.key)}" aria-label="第${start+i+1}行 ${esc(c.title)}" value="${esc(value===null?'':typeof value==='object'?JSON.stringify(value):value)}"></td>`;}).join('')}<td><button type="button" class="icon" data-action="data-row-delete" title="删除行" aria-label="删除行">${ico('trash-2')}</button></td></tr>`).join('')}</tbody></table></div><div class="data-rows-pager"><span>共 ${rows.length} 行 · ${draft.dataPage+1} / ${maxPage+1} 页</span><div class="row"><button type="button" class="icon" data-action="data-row-prev" title="上一页" aria-label="上一页示例数据" ${draft.dataPage===0?'disabled':''}>${ico('chevron-left')}</button><button type="button" class="icon" data-action="data-row-next" title="下一页" aria-label="下一页示例数据" ${draft.dataPage===maxPage?'disabled':''}>${ico('chevron-right')}</button></div></div>`;
}
function renderDataEditorList(){
 const draft=dataEditorDraft,list=document.querySelector('#data-editor-list');if(!draft||!list)return;
 const scroll=list.scrollTop;
 if(draft.kind==='metrics')list.innerHTML=metricEntryForms();
 else list.innerHTML=`<div class="data-list-toolbar">${draft.tab==='columns'?btn('添加列','data-entry-add','plus',false,draft.config.columns.length>=50?'disabled':''):btn('添加行','data-row-add','plus',false,(draft.config.rows?.length||0)>=1000?'disabled':'')}</div>${draft.tab==='columns'?tableColumnForms():tableRowForms()}`;
 list.scrollTop=scroll;
 document.querySelectorAll('[data-data-tab]').forEach(n=>{const active=n.dataset.dataTab===draft.tab;n.classList.toggle('active',active);n.setAttribute('aria-selected',String(active));});
 const add=document.querySelector('[data-action=data-entry-add]');if(add)add.disabled=(draft.kind==='metrics'?draft.config.items.length>=100:draft.config.columns.length>=50);icons();
}
function renderDataEditorPreview(){
 const draft=dataEditorDraft;if(!draft)return;
 const error=draft.kind==='metrics'?validateMetricsConfig(draft.config):validateTableConfig(draft.config);dataEditorError(error);if(error)return;
 const root=document.querySelector('#data-editor-preview');if(root)root.innerHTML=renderComponentEditorPreview({...draft.component,[draft.kind]:draft.config});
}
function tableBorderControls(config){
 const border=config.borderStyle||{},rules=TABLE_BORDER_STYLE;
 return `<div class="row">
  <label>边框色<input type="color" data-table-border="color" value="${esc(border.color??rules.color.default)}"></label>
  <label>边框透明度<input type="number" min="0" max="1" step="0.05" data-table-border="opacity" value="${border.opacity??rules.opacity.default}"></label>
  <label>边框宽度<input type="number" min="0" max="48" step="0.5" data-table-border="width" value="${border.width??rules.width.default}"></label>
  <label>边框范围<select data-table-border="scope">
   ${[['all','全部'],['outer','仅外框'],['inner','仅内部线']].map(([value,label])=>`<option value="${value}" ${(border.scope??rules.scope.default)===value?'selected':''}>${label}</option>`).join('')}
  </select></label>
 </div>`;
}
function openDataEditor(){
 if(page!=='design'||state.confirmed||busy||document.body.classList.contains('canvas-full'))return;
 const component=state.template?.sections.find(c=>c.id===selected);if(!['metrics','table'].includes(component?.type))return;
 const kind=component.type,config=withComponentDataConfig(component)[kind],error=kind==='metrics'?validateMetricsConfig(config):validateTableConfig(config);if(error){toast(error+'，请通过代码编辑修正');return;}
 const settings=kind==='metrics'?`<div class="row"><label>排列<select data-data-root="columns"><option value="auto" ${config.columns==='auto'||config.columns===undefined?'selected':''}>自动</option>${[1,2,3,4,5,6].map(n=>`<option value="${n}" ${config.columns===n?'selected':''}>${n} 列</option>`).join('')}</select></label><label>间距<input type="number" min="0" max="48" data-data-root="gap" value="${config.gap??8}"></label></div>${btn('添加指标','data-entry-add','plus',true)}`:`<div class="row"><label>密度<select data-data-root="density">${[['compact','紧凑'],['normal','标准'],['comfortable','宽松']].map(([v,label])=>`<option value="${v}" ${(config.density||'compact')===v?'selected':''}>${label}</option>`).join('')}</select></label>${[['showHeader','表头',config.showHeader!==false],['showRowNumber','行号',config.showRowNumber===true],['striped','斑马纹',config.striped!==false],['bordered','边框',config.bordered!==false]].map(([key,label,checked])=>`<label class="data-check"><input type="checkbox" data-data-root="${key}" ${checked?'checked':''}>${label}</label>`).join('')}</div>`;
 modal(kind==='metrics'?'指标卡配置':'数据表配置',`<div class="data-editor-tools">${settings}${kind==='table'?tableBorderControls(config):''}</div><div class="data-editor-content"><div class="data-editor-left">${kind==='table'?'<div class="data-editor-tabs" role="tablist"><button type="button" role="tab" data-data-tab="columns" data-action="data-tab">列配置</button><button type="button" role="tab" data-data-tab="rows" data-action="data-tab">示例数据</button></div>':''}<div id="data-editor-list"></div></div><aside class="data-editor-preview report-result"><h3>预览</h3><div id="data-editor-preview"></div></aside></div><div id="data-editor-error" role="alert"></div>`,btn('取消','close')+btn('保存配置','data-editor-save','check',true));
 dataEditorDraft={component:clone(component),kind,config:clone(config),reportId:state.activeReportId,version:state.version,tab:'columns',dataPage:0};
 document.querySelector('.modal').classList.add('data-dialog');renderDataEditorList();renderDataEditorPreview();
 document.querySelector('#data-editor-list input')?.focus({preventScroll:true});
}
function editDataEntry(action,node){
 const draft=dataEditorDraft;if(!draft)return;
 const entries=draft.kind==='metrics'?draft.config.items:draft.config.columns,id=node.closest('[data-entry-id]')?.dataset.entryId,index=entries.findIndex(e=>e.id===id);
 if(action==='add'){
  if(entries.length>=(draft.kind==='metrics'?100:50))return;
  const id=crypto.randomUUID();entries.push(draft.kind==='metrics'?{id:'metric-'+id,label:'新指标',value:0,unit:'',format:'number',precision:0,grouping:true}:{id:'column-'+id,key:'field_'+id.slice(0,8),title:'新列',format:'text',align:'left'});
 }else if(index>=0){
  if(action==='delete')entries.splice(index,1);
  const next=action==='up'?index-1:action==='down'?index+1:-1;if(next>=0&&next<entries.length)[entries[index],entries[next]]=[entries[next],entries[index]];
 }
 renderDataEditorList();renderDataEditorPreview();
 const list=document.querySelector('#data-editor-list'),targetId=action==='add'?entries.at(-1)?.id:action==='delete'?entries[Math.min(index,entries.length-1)]?.id:id;
 if(action==='add')list.scrollTop=list.scrollHeight;
 ([...list.querySelectorAll('[data-entry-id]')].find(n=>n.dataset.entryId===targetId)?.querySelector('input')||document.querySelector('[data-action=data-entry-add]'))?.focus({preventScroll:true});
}
function editDataRows(action,node){
 const draft=dataEditorDraft;if(draft?.kind!=='table')return;draft.config.rows||=[];
 const rows=draft.config.rows,index=Number(node.closest('[data-row-index]')?.dataset.rowIndex);
 if(action==='add'){if(rows.length>=1000)return;rows.push(Object.fromEntries(draft.config.columns.map(c=>[c.key,null])));draft.dataPage=Math.floor((rows.length-1)/10);}
 if(action==='delete'&&Number.isInteger(index)&&index>=0&&index<rows.length)rows.splice(index,1);
 if(action==='next')draft.dataPage++;if(action==='prev')draft.dataPage--;
 renderDataEditorList();renderDataEditorPreview();
 const target=action==='add'?document.querySelector(`[data-row-index="${rows.length-1}"] input`):document.querySelector('#data-editor-list input');target?.focus({preventScroll:true});
}
function saveDataEditor(){
 clearTimeout(dataEditorTimer);const draft=dataEditorDraft;if(!draft)return;
 if(state.confirmed||busy){dataEditorError('当前模板不可编辑');return;}
 if(page!=='design'||state.activeReportId!==draft.reportId||state.version!==draft.version){dataEditorError('报表已更新，请关闭后重新打开配置');return;}
 const current=state.template?.sections.find(c=>c.id===draft.component.id);if(current?.type!==draft.kind){dataEditorError('组件已不存在或展示类型已变化');return;}
 const error=draft.kind==='metrics'?validateMetricsConfig(draft.config):validateTableConfig(draft.config);if(error){dataEditorError(error);return;}
 if(JSON.stringify(current[draft.kind])===JSON.stringify(draft.config)){close();toast('组件配置未修改');return;}
 const t=clone(state.template);t.sections.find(c=>c.id===current.id)[draft.kind]=clone(draft.config);commit(t,(draft.kind==='metrics'?'编辑指标卡：':'编辑数据表：')+current.title);selected=current.id;close();render();
 document.querySelector('[data-action=data-editor]')?.focus({preventScroll:true});toast('组件配置已更新');
}
function coerceDataInput(value,format){if(format==='text')return value;if(value==='')return null;const number=Number(value);return Number.isFinite(number)?number:value;}
document.addEventListener('input',event=>{
 const node=event.target,draft=dataEditorDraft;if(!draft)return;
 if(node.dataset.tableBorder){
  const key=node.dataset.tableBorder;
  if(!Object.hasOwn(TABLE_BORDER_STYLE,key))return;
  draft.config.borderStyle||={};
  draft.config.borderStyle[key]=node.type==='number'?node.valueAsNumber:node.value;
 }
 else if(node.dataset.dataRoot){const key=node.dataset.dataRoot;draft.config[key]=node.type==='checkbox'?node.checked:key==='gap'?(node.value===''?NaN:Number(node.value)):key==='columns'&&node.value!=='auto'?Number(node.value):node.value;}
 else if(node.dataset.itemField){
  const item=draft.config.items?.find(e=>e.id===node.closest('[data-entry-id]')?.dataset.entryId);if(!item)return;
  const key=node.dataset.itemField;
  if(key==='valueSize'||key==='valueColor'){item.valueStyle||={};item.valueStyle[key==='valueSize'?'fontSize':'color']=key==='valueSize'?(node.value===''?NaN:Number(node.value)):node.value;}
  else if(key==='value')item.value=coerceDataInput(node.value,item.format||'text');
  else if(key==='grouping')item.grouping=node.checked;
  else if(key==='precision')item.precision=node.value===''?NaN:Number(node.value);
  else{item[key]=node.value;if(key==='format')item.value=coerceDataInput(String(item.value??''),item.format);}
 }else if(node.dataset.columnField){
  const col=draft.config.columns.find(e=>e.id===node.closest('[data-entry-id]')?.dataset.entryId);if(!col)return;
  const key=node.dataset.columnField;
  if(key==='width'&&node.value==='')delete col.width;
  else col[key]=node.type==='checkbox'?node.checked:['width','precision'].includes(key)?(node.value===''?NaN:Number(node.value)):node.value;
 }else if(node.dataset.rowKey){
  const row=draft.config.rows[Number(node.closest('[data-row-index]').dataset.rowIndex)],col=draft.config.columns.find(c=>c.key===node.dataset.rowKey);if(!row||!col)return;
  Object.defineProperty(row,col.key,{value:coerceDataInput(node.value,col.format||'text'),writable:true,enumerable:true,configurable:true});
 }else return;
 clearTimeout(dataEditorTimer);dataEditorTimer=setTimeout(renderDataEditorPreview,150);
});
