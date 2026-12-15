'use strict';
let textEditorDraft=null,textEditorTimer;
function clearTextEditor(){clearTimeout(textEditorTimer);textEditorDraft=null;}
function textEditorError(message){const node=document.querySelector('#text-editor-error');if(node)node.textContent=message;}
function textEditorColor(color){
 if(typeof color!=='string')return '#c5d4fb';
 if(/^#[0-9a-f]{3,4}$/i.test(color))return '#'+color.slice(1,4).split('').map(c=>c+c).join('');
 return /^#(?:[0-9a-f]{6}|[0-9a-f]{8})$/i.test(color)?color.slice(0,7):'#c5d4fb';
}
function textBlockForms(){
 const text=textEditorDraft.text;
 return text.blocks.map((b,i)=>`<section class="text-block-form" data-block-id="${esc(b.id)}"><div class="text-block-head"><strong>文本块 ${i+1}</strong><div class="row"><button type="button" class="icon" data-action="text-block-up" title="前移文本块" aria-label="前移文本块" ${i===0?'disabled':''}>${ico('arrow-up')}</button><button type="button" class="icon" data-action="text-block-down" title="后移文本块" aria-label="后移文本块" ${i===text.blocks.length-1?'disabled':''}>${ico('arrow-down')}</button><button type="button" class="icon" data-action="text-block-delete" title="删除文本块" aria-label="删除文本块">${ico('trash-2')}</button></div></div><div class="text-block-fields"><label>格式<select data-text-field="format"><option value="plain" ${b.format==='plain'?'selected':''}>纯文本</option><option value="markdown" ${b.format==='markdown'?'selected':''}>Markdown</option></select></label><label>字号<input type="number" min="8" max="72" data-text-field="fontSize" value="${b.style?.fontSize??text.style?.fontSize??14}"></label><label>颜色<input type="color" data-text-field="color" value="${textEditorColor(b.style?.color||text.style?.color)}"></label><label>对齐<select data-text-field="textAlign">${[['left','左对齐'],['center','居中'],['right','右对齐'],['justify','两端对齐']].map(([v,label])=>`<option value="${v}" ${(b.style?.textAlign||text.style?.textAlign||'left')===v?'selected':''}>${label}</option>`).join('')}</select></label><label class="text-bold" title="加粗"><input type="checkbox" data-text-field="fontWeight" aria-label="加粗" ${['bold',600,700,800,900].includes(b.style?.fontWeight??text.style?.fontWeight)?'checked':''}>${ico('bold')}</label></div>${textSlotInsertControls(b)}<textarea data-text-field="content" aria-label="文本块 ${i+1} 内容" maxlength="100000">${esc(b.content)}</textarea></section>`).join('');
}
function renderTextBlockForms(){
 const list=document.querySelector('#text-block-list');if(!list||!textEditorDraft)return;
 const scroll=list.scrollTop;list.innerHTML=textBlockForms();list.scrollTop=scroll;
 document.querySelector('[data-action=text-block-add]').disabled=textEditorDraft.text.blocks.length>=100;icons();
}
function renderTextEditorPreview(){
 if(!textEditorDraft)return;
 const error=validateTextConfig(textEditorDraft.text);textEditorError(error);if(error)return;
 const root=document.querySelector('#text-editor-preview');if(root)root.innerHTML=renderComponentEditorPreview({...textEditorDraft.component,text:textEditorDraft.text});
}
function openTextEditor(){
 if(page!=='design'||state.confirmed||busy||document.body.classList.contains('canvas-full'))return;
 const component=getDesignComponent(selected);if(component?.type!=='text')return;
 const config=withComponentTextConfig(component).text,error=validateTextConfig(config);if(error){toast(error+'，请通过代码编辑修正');return;}
 modal('文本内容编辑',`<div class="text-editor-tools"><div class="row"><label>块间距<input id="text-block-gap" type="number" min="0" max="48" value="${config.gap??12}"></label><label>溢出<select id="text-overflow"><option value="scroll" ${config.overflow!=='clip'?'selected':''}>内部滚动</option><option value="clip" ${config.overflow==='clip'?'selected':''}>裁剪</option></select></label></div>${btn('添加文本块','text-block-add','plus',true)}</div><div class="text-editor-content"><div id="text-block-list"></div><aside class="text-editor-preview report-result"><h3>预览</h3><div id="text-editor-preview"></div></aside></div><div id="text-editor-error" role="alert"></div>`,btn('取消','close')+btn('保存文本','text-editor-save','check',true));
 textEditorDraft={component:clone(component),text:clone(config),reportId:state.activeReportId,version:state.version};
 document.querySelector('.modal').classList.add('text-dialog');renderTextBlockForms();renderTextEditorPreview();
 document.querySelector('#text-block-list textarea')?.focus({preventScroll:true});
}
function editTextBlock(action,node){
 const draft=textEditorDraft;if(!draft)return;
 const id=node.closest('[data-block-id]')?.dataset.blockId,index=draft.text.blocks.findIndex(b=>b.id===id);
 if(action==='add'){
  if(draft.text.blocks.length>=100)return;
  draft.text.blocks.push({id:'block-'+crypto.randomUUID(),format:'plain',content:'',style:{}});
 }else if(index>=0){
  if(action==='delete')draft.text.blocks.splice(index,1);
  const next=action==='up'?index-1:action==='down'?index+1:-1;
  if(next>=0&&next<draft.text.blocks.length)[draft.text.blocks[index],draft.text.blocks[next]]=[draft.text.blocks[next],draft.text.blocks[index]];
 }
 renderTextBlockForms();renderTextEditorPreview();
 const list=document.querySelector('#text-block-list'),targetId=action==='add'?draft.text.blocks.at(-1)?.id:action==='delete'?draft.text.blocks[Math.min(index,draft.text.blocks.length-1)]?.id:id;
 if(action==='add')list.scrollTop=list.scrollHeight;
 const target=[...list.querySelectorAll('[data-block-id]')].find(n=>n.dataset.blockId===targetId)?.querySelector('textarea')||document.querySelector('[data-action=text-block-add]');target?.focus({preventScroll:true});
}
function saveTextEditor(){
 clearTimeout(textEditorTimer);const draft=textEditorDraft;if(!draft)return;
 if(state.confirmed||busy){textEditorError('当前模板不可编辑');return;}
 if(page!=='design'||state.activeReportId!==draft.reportId||state.version!==draft.version){textEditorError('报表已更新，请关闭后重新打开文本编辑');return;}
 const current=getDesignComponent(draft.component.id);if(current?.type!=='text'){textEditorError('文本组件已不存在');return;}
 const error=validateTextConfig(draft.text)||validateSlotContract({...current,text:draft.text,slotReferences:draft.component.slotReferences});if(error){textEditorError(error);return;}
 if(JSON.stringify(current.text)===JSON.stringify(draft.text)){close();toast('文本配置未修改');return;}
 const next={...clone(current),text:clone(draft.text)};if(draft.component.slotReferences)next.slotReferences=clone(draft.component.slotReferences);
 const t=editableReportTemplate();replaceDesignComponent(t,next);commit(t,'编辑文本组件：'+current.title);selected=current.id;close();render();
 document.querySelector('[data-action=text-editor]')?.focus({preventScroll:true});toast('文本已更新');
}
document.addEventListener('input',event=>{
 const node=event.target,draft=textEditorDraft;if(!draft)return;
 if(node.id==='text-block-gap')draft.text.gap=node.value===''?NaN:Number(node.value);
 else if(node.id==='text-overflow')draft.text.overflow=node.value;
 else if(node.dataset.textField){
  const block=draft.text.blocks.find(b=>b.id===node.closest('[data-block-id]')?.dataset.blockId);if(!block)return;
  const field=node.dataset.textField;
  if(['content','format'].includes(field))block[field]=node.value;
  else{block.style||={};block.style[field]=field==='fontWeight'?(node.checked?700:400):field==='fontSize'?(node.value===''?NaN:Number(node.value)):node.value;}
 }else return;
 clearTimeout(textEditorTimer);textEditorTimer=setTimeout(renderTextEditorPreview,150);
});
