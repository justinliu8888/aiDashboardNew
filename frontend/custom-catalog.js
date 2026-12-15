'use strict';
let customCatalogDraft=null;
const CUSTOM_CATALOG_TYPES=['string','number','integer','boolean','datetime','timestamp','array','object','json','mixed','text','reference','record','decimal'];
function catalogEditButton(){return `<button type="button" class="btn small" data-catalog-action="edit">${ico('pencil')}修改</button>`;}
function customFieldRows(){
 const fields=customCatalogDraft.fields;
 return fields.map((f,index)=>`<div class="custom-catalog-field" data-field-index="${index}"><label>字段 / 指标<input data-custom-field="name" maxlength="100" value="${esc(f.name)}"></label><label>类型<select data-custom-field="type">${CUSTOM_CATALOG_TYPES.map(t=>`<option value="${t}" ${t===f.type?'selected':''}>${t}</option>`).join('')}</select></label><label>单位<input data-custom-field="unit" maxlength="30" value="${esc(f.unit)}"></label><label>业务语义<input data-custom-field="meaning" maxlength="300" value="${esc(f.meaning)}"></label><button type="button" class="icon" data-catalog-action="remove-field" data-index="${index}" title="删除字段" aria-label="删除第${index+1}个字段" ${fields.length===1?'disabled':''}>${ico('trash-2')}</button></div>`).join('');
}
function catalogTextarea(name,label,value,placeholder=''){
 return `<label>${label}<textarea name="${name}" rows="2" maxlength="4000" placeholder="${esc(placeholder)}">${esc(value.join('\n'))}</textarea></label>`;
}
function customCatalogForm(edit=false){
 const d=customCatalogDraft;
 return `<form id="custom-catalog-form"><div class="custom-catalog-basics"><label>业务名称<input name="name" required maxlength="60" value="${esc(d.name)}" placeholder="如：设备能效汇总"></label><label>目录标识<input name="id" required maxlength="80" pattern="[a-zA-Z][a-zA-Z0-9_-]*" ${edit?'readonly':''} value="${esc(d.id)}" placeholder="如：custom_efficiency"></label><label>业务分类<input name="category" required maxlength="60" value="${esc(d.category)}"></label><label>业务描述<textarea name="description" required rows="2" maxlength="1000">${esc(d.description)}</textarea></label></div><div class="custom-catalog-basics">${catalogTextarea('apis','来源接口（每行一项）',d.apis,'GET /your-api/summary')}${catalogTextarea('dimensions','查询维度（每行一项）',d.dimensions,'设备\n时间范围')}${catalogTextarea('usage','适用报表（每行一项）',d.usage,'设备运行日报')}${catalogTextarea('limits','口径与限制（每行一项）',d.limits,'指标计算口径、缺失值处理等')}</div><section class="custom-catalog-fields"><div class="row between"><h3>字段与指标</h3><button type="button" class="btn small" data-catalog-action="add-field">${ico('plus')}添加字段</button></div><div id="custom-catalog-fields">${customFieldRows()}</div></section><div id="custom-catalog-error" class="binding-error" role="alert"></div></form>`;
}
function openCustomCatalogEditor(edit=false){
 const item=edit?REPORT_DATA_CATALOG.find(c=>c.id===reportCatalogSelected&&c.root==='composite'):null;
 if(edit&&!item)return;
 customCatalogDraft=item?clone(item):reportCatalogItem('','composite','','自定义业务','',[],[],[],[],[catalogField('value','number','统计结果')]);
 const d=customCatalogDraft;d.originalId=item?.id||'';d.baseSignature=item?JSON.stringify(item):'';
 if(edit){
  d.inline=true;d.dirty=false;
  document.querySelector('#catalog-detail').innerHTML=`<div class="catalog-detail-head"><div><div class="sub">自定义业务 / ${esc(d.category)}</div><h2>修改 · ${esc(d.name)}</h2></div><div class="catalog-detail-actions"><button type="button" class="btn small" data-catalog-action="cancel-edit">取消</button><button type="submit" form="custom-catalog-form" class="btn small primary">${ico('save')}保存</button></div></div><div class="custom-catalog-inline">${customCatalogForm(true)}</div>`;
  icons();document.querySelector('#custom-catalog-form [name=name]').focus({preventScroll:true});return;
 }
 modal('添加自定义业务',customCatalogForm(false),btn('取消','close')+'<button type="submit" form="custom-catalog-form" class="btn primary">'+ico('save')+'保存业务</button>');
 document.querySelector('.modal').classList.add('custom-catalog-dialog');document.querySelector('#custom-catalog-form [name=name]').focus();
}
function clearCustomCatalogEditor(){if(!customCatalogDraft?.inline)customCatalogDraft=null;document.querySelector('.modal #custom-catalog-form')?.remove();document.querySelector('.modal button[form="custom-catalog-form"]')?.remove();document.querySelector('.modal')?.classList.remove('custom-catalog-dialog');}
function cancelInlineCatalogEdit(){customCatalogDraft=null;document.querySelector('#catalog-detail').innerHTML=catalogDetailMarkup(REPORT_DATA_CATALOG.find(c=>c.id===reportCatalogSelected));icons();document.querySelector('[data-catalog-action=edit]')?.focus({preventScroll:true});}
function saveCustomCatalog(form){
 const d=customCatalogDraft;if(!d)return;
 const error=text=>document.querySelector('#custom-catalog-error').textContent=text;
 const data=new FormData(form),lines=key=>[...new Set(String(data.get(key)||'').split(/\r?\n/).map(v=>v.trim()).filter(Boolean))];
 const item={id:String(data.get('id')||'').trim(),root:'composite',name:String(data.get('name')||'').trim(),category:String(data.get('category')||'').trim(),description:String(data.get('description')||'').trim(),apis:lines('apis'),dimensions:lines('dimensions'),usage:lines('usage'),limits:lines('limits'),fields:d.fields.map(f=>Object.fromEntries(Object.entries(f).map(([k,v])=>[k,String(v).trim()]))) };
 if(!validCustomCatalog(item)||!item.category.trim()||!item.description.trim())return error('请填写业务名称、合法目录标识、分类、描述和至少一个字段');
 if(d.originalId&&item.id!==d.originalId)return error('已有目录标识不可修改');
 const index=REPORT_DATA_CATALOG.findIndex(c=>c.id===item.id);
 if(index>=0&&item.id!==d.originalId)return error('目录标识已存在，请使用其他标识');
 if(REPORT_DATA_CATALOG.some(c=>c.root==='composite'&&c.id!==d.originalId&&c.name===item.name))return error('自定义业务名称已存在');
 if(item.fields.some(f=>!f.name||!f.meaning||!CUSTOM_CATALOG_TYPES.includes(f.type)))return error('字段名称、类型和业务语义必须填写完整');
 if(new Set(item.fields.map(f=>f.name)).size!==item.fields.length)return error('字段名称不可重复');
 if(d.originalId&&JSON.stringify(REPORT_DATA_CATALOG[index])!==d.baseSignature)return error('目录已发生变化，请重新打开后修改');
 item.userDefined=!!d.userDefined||!CATALOG_BASE_IDS.has(item.id);
 const next=REPORT_DATA_CATALOG.map(c=>c.id===item.id?item:c);if(index<0)next.push(item);
 try{localStorage.setItem(CUSTOM_CATALOG_KEY,JSON.stringify(next.filter(c=>c.root==='composite')));}catch{return error('浏览器存储不可用，尚未保存，请检查存储空间后重试');}
 REPORT_DATA_CATALOG.splice(0,REPORT_DATA_CATALOG.length,...next);reportCatalogQuery='';reportCatalogSelected=item.id;reportCatalogExpanded.composite=true;
 if(d.inline){customCatalogDraft=null;render();document.querySelector('[data-catalog-action=edit]')?.focus({preventScroll:true});}else{close();render();}toast(d.originalId?'自定义业务已更新':'自定义业务已添加');
}
document.addEventListener('click',event=>{
 const button=event.target.closest('[data-catalog-action]');if(!button||button.disabled)return;
 const action=button.dataset.catalogAction;
 if(action==='cancel-edit')return cancelInlineCatalogEdit();
 if(action==='add')return openCustomCatalogEditor();
 if(action==='edit')return openCustomCatalogEditor(true);
 if(!customCatalogDraft)return;
 if(action==='add-field'){
  if(customCatalogDraft.fields.length>=50){document.querySelector('#custom-catalog-error').textContent='最多添加 50 个字段';return;}
  customCatalogDraft.fields.push(catalogField('','number',''));
 }else if(action==='remove-field'&&customCatalogDraft.fields.length>1)customCatalogDraft.fields.splice(Number(button.dataset.index),1);else return;
 customCatalogDraft.dirty=true;
 document.querySelector('#custom-catalog-fields').innerHTML=customFieldRows();icons();
});
document.addEventListener('input',event=>{
 const input=event.target;if(!customCatalogDraft)return;
 if(input.closest('#custom-catalog-form')){customCatalogDraft.dirty=true;document.querySelector('#custom-catalog-error').textContent='';}
 if(!input.dataset.customField)return;
 const index=Number(input.closest('[data-field-index]').dataset.fieldIndex);customCatalogDraft.fields[index][input.dataset.customField]=input.value;
});
document.addEventListener('submit',event=>{if(event.target.getAttribute('id')!=='custom-catalog-form')return;event.preventDefault();saveCustomCatalog(event.target);});

document.addEventListener('click',event=>{
 const d=customCatalogDraft;if(!d?.inline)return;
 const leave=event.target.closest('[data-catalog-item],[data-nav],[data-catalog-action=add]');
 if(!leave)return;
 if(leave.dataset.catalogItem===d.originalId){event.preventDefault();event.stopImmediatePropagation();return;}
 if(d.dirty&&!window.confirm('当前修改尚未保存，确定放弃并离开？')){event.preventDefault();event.stopImmediatePropagation();return;}
 customCatalogDraft=null;
},true);
document.addEventListener('input',event=>{
 if(event.target.id!=='catalog-search'||!customCatalogDraft?.inline)return;
 if(customCatalogDraft.dirty&&!window.confirm('当前修改尚未保存，确定放弃并搜索？')){event.target.value=reportCatalogQuery;event.stopImmediatePropagation();return;}
 customCatalogDraft=null;
},true);
