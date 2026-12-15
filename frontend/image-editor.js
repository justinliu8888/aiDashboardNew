'use strict';
let imageEditorDraft=null,imageEditorTimer;
function clearImageEditor(){clearTimeout(imageEditorTimer);clearReportBackgroundPreview();imageEditorDraft=null;const root=document.querySelector('#image-editor-preview');if(root){disposeReportCharts(root);root.replaceChildren();}}
function imageEditorError(message){const node=document.querySelector('#image-editor-error');if(node)node.textContent=message;}
function currentImageEditorTarget(){
 const d=imageEditorDraft;if(!d)return null;
 if(d.kind==='report-background')return {image:d.background.image};
 if(d.kind==='heading-background')return {image:d.component.backgroundImage};
 if(d.kind==='component-background')return {image:componentAtPath(d.component,d.targets[d.targetIndex].path).backgroundImage};
 return imageTargetAt(d.component,d.targets[d.targetIndex].path);
}
function imageResourceOptions(){
 const d=imageEditorDraft,id=currentImageEditorTarget().image.source.resourceId,resources=d.resources||[];
 return '<option value="">不使用图片资源</option>'+resources.map(r=>`<option value="${esc(r.id)}" ${r.id===id?'selected':''}>${esc(r.name)} · ${r.width}×${r.height}</option>`).join('')+(id&&!resources.some(r=>r.id===id)?`<option value="${esc(id)}" selected>${esc(id)}（当前资源库中未找到）</option>`:'');
}
function renderImageEditorFields(){
 const d=imageEditorDraft,target=currentImageEditorTarget(),image=target.image,root=document.querySelector('#image-editor-fields');if(!root)return;
 root.innerHTML=`<label>图片资源<select id="image-resource-select">${imageResourceOptions()}</select></label><div class="image-editor-resource-actions"><button type="button" class="btn small" data-action="image-upload" ${d.uploading?'disabled':''}>${ico('upload')}${d.uploading?'正在保存资源':'上传图片'}</button><small>PNG / JPEG / WebP / GIF · ≤10MB</small><input id="image-upload-file" type="file" accept="image/png,image/jpeg,image/webp,image/gif" hidden></div><label>资源标识<input id="image-resource-id" maxlength="200" value="${esc(image.source.resourceId)}"></label><label>替代文本<input id="image-alt" maxlength="1000" value="${esc(image.alt||'')}"></label><label>适配方式<select id="image-fit">${[['contain','完整显示'],['cover','填满并裁切'],['fill','拉伸']].map(([v,label])=>`<option value="${v}" ${(image.fit||'contain')===v?'selected':''}>${label}</option>`).join('')}</select></label><div class="image-editor-pair"><label>水平位置（%）<input id="image-position-x" type="number" min="0" max="100" value="${image.position?.x??50}"></label><label>垂直位置（%）<input id="image-position-y" type="number" min="0" max="100" value="${image.position?.y??50}"></label></div><label>透明度 <output id="image-opacity-value">${image.style?.opacity??1}</output><input id="image-opacity" type="range" min="0" max="1" step="0.01" value="${image.style?.opacity??1}"></label><label>圆角（px）<input id="image-radius" type="number" min="0" max="96" value="${image.style?.borderRadius??0}"></label>`;
 const selector=document.querySelector('#image-editor-target');if(selector)selector.disabled=!!d.uploading;
 document.querySelector('[data-action=image-editor-save]').disabled=!!d.uploading;icons();
}
function renderImageEditorPreview(){
 const d=imageEditorDraft,target=currentImageEditorTarget();if(!target)return;
 if(d.kind==='report-background'){const error=validateReportBackground(d.background);imageEditorError(error);if(!error)renderReportBackgroundPreview(d.background);return;}
 const error=validateImageConfig(target.image);imageEditorError(error);if(error)return;
 const root=document.querySelector('#image-editor-preview');disposeReportCharts(root);
 root.innerHTML=d.kind==='heading-background'?renderReportHeadingBody(d.component):d.kind==='component-background'?renderComponentEditorPreview(componentAtPath(d.component,d.targets[d.targetIndex].path)):renderComponentEditorPreview({...target,showTitle:false});
 icons();drawComponentCharts(root);
}
async function openImageEditor(mode='image'){
 if(page!=='design'||state.confirmed||busy||document.body.classList.contains('canvas-full'))return;
 const current=getDesignComponent(),headingBackground=mode==='heading-background',componentBackground=mode==='component-background';
 if(headingBackground&&!isReportHeading(current))return;
 if(!current)return;
 const component=headingBackground?clone(current):normalizeReportComponent(clone(current));
 if(headingBackground&&!Object.hasOwn(component,'backgroundImage'))component.backgroundImage=defaultHeadingBackground();
 const targets=headingBackground?[{path:[],label:'标题背景'}]:componentBackground?componentBackgroundTargets(component):imageComponentTargets(component);if(!targets.length)return;
 const error=isReportHeading(component)?validateReportHeading(component):validateComponentCode(component,current);
 if(error){toast(error+'，请通过代码编辑修正');return;}
 modal(headingBackground?'标题背景图片配置':componentBackground?'组件背景图片配置':'图片配置',`${targets.length>1||component.type==='custom'?`<label class="image-editor-target">${componentBackground?'配置对象':'图片块'}<select id="image-editor-target">${targets.map((t,i)=>`<option value="${i}">${esc(t.label)}</option>`).join('')}</select></label>`:''}<div class="image-editor-content"><div id="image-editor-fields" class="image-editor-fields"></div><aside class="image-editor-preview report-result"><h3>预览</h3><div id="image-editor-preview"></div></aside></div><div id="image-editor-error" role="alert"></div>`,btn('取消','close')+btn('保存配置','image-editor-save','check',true));
 const draft={kind:mode,component,targets,targetIndex:0,reportId:state.activeReportId,version:state.version,resources:[],uploading:false};imageEditorDraft=draft;
 document.querySelector('.modal').classList.add('image-dialog');document.querySelector('.image-editor-preview').classList.toggle('heading-background-preview',headingBackground);document.querySelector('.image-editor-preview').classList.toggle('component-background-preview',!headingBackground);renderImageEditorFields();renderImageEditorPreview();
 try{const resources=await reportImageResources.list();if(imageEditorDraft!==draft)return;draft.resources=resources;document.querySelector('#image-resource-select').innerHTML=imageResourceOptions();}
 catch(error){if(imageEditorDraft===draft)imageEditorError(error.message);}
}
async function uploadImageEditorResource(file){
 const draft=imageEditorDraft,target=currentImageEditorTarget();if(!draft||!target||!file||draft.uploading)return;
 draft.uploading=true;renderImageEditorFields();imageEditorError('');
 try{
  const resource=await reportImageResources.upload(file);if(imageEditorDraft!==draft)return;
  draft.resources=[resource,...draft.resources];target.image.source={type:'resource',resourceId:resource.id};if(!target.image.alt)target.image.alt=resource.name;
 }catch(error){if(imageEditorDraft===draft)imageEditorError(error.message);}
 finally{if(imageEditorDraft===draft){draft.uploading=false;const error=document.querySelector('#image-editor-error').textContent;renderImageEditorFields();renderImageEditorPreview();if(error)imageEditorError(error);}}
}
function saveImageEditor(){
 clearTimeout(imageEditorTimer);const draft=imageEditorDraft;if(!draft)return;
 if(draft.kind==='report-background'){saveReportBackgroundEditor();return;}
 if(state.confirmed||busy||draft.uploading){imageEditorError('当前配置不可保存');return;}
 if(page!=='design'||state.activeReportId!==draft.reportId||state.version!==draft.version){imageEditorError('报表已更新，请关闭后重新打开图片配置');return;}
 const current=getDesignComponent(draft.component.id);if(!current||current.type!==draft.component.type){imageEditorError('目标组件已不存在或类型已改变');return;}
 const error=isReportHeading(draft.component)?validateReportHeading(draft.component):validateComponentCode(draft.component,current);if(error){imageEditorError(error);return;}
 if(JSON.stringify(current)===JSON.stringify(draft.component)){close();toast('图片配置未修改');return;}
 const t=editableReportTemplate();replaceDesignComponent(t,clone(draft.component));commit(t,(draft.kind==='heading-background'?'编辑标题背景：':draft.kind==='component-background'?'编辑组件背景：':'编辑图片配置：')+current.title);selected=current.id;close();render();document.querySelector(draft.kind==='heading-background'?'[data-action=heading-background]':draft.kind==='component-background'?'[data-action=component-background]':'[data-action=image-editor]')?.focus({preventScroll:true});
}
document.addEventListener('click',event=>{
 const action=event.target.closest('[data-action]')?.dataset.action;
 if(action==='image-editor')openImageEditor();
 if(action==='heading-background')openImageEditor('heading-background');
 if(action==='component-background')openImageEditor('component-background');
 if(action==='image-editor-save')saveImageEditor();
 if(action==='image-upload'&&imageEditorDraft&&!imageEditorDraft.uploading)document.querySelector('#image-upload-file')?.click();
});
document.addEventListener('change',event=>{
 if(event.target.id==='image-upload-file')uploadImageEditorResource(event.target.files[0]);
 if(event.target.id==='image-editor-target'&&imageEditorDraft&&!imageEditorDraft.uploading){imageEditorDraft.targetIndex=Number(event.target.value);renderImageEditorFields();renderImageEditorPreview();}
});
document.addEventListener('input',event=>{
 const node=event.target,target=currentImageEditorTarget();if(!target)return;
 const image=target.image,numeric=()=>node.value===''?NaN:Number(node.value);
 if(node.id==='image-resource-select'){image.source.resourceId=node.value;document.querySelector('#image-resource-id').value=node.value;}
 else if(node.id==='image-resource-id')image.source.resourceId=node.value;
 else if(node.id==='image-alt')image.alt=node.value;
 else if(node.id==='image-fit')image.fit=node.value;
 else if(node.id==='image-position-x'||node.id==='image-position-y'){image.position||={x:50,y:50};image.position[node.id.endsWith('-x')?'x':'y']=numeric();}
 else if(node.id==='image-opacity'||node.id==='image-radius'){image.style||={};image.style[node.id==='image-opacity'?'opacity':'borderRadius']=numeric();if(node.id==='image-opacity')document.querySelector('#image-opacity-value').value=node.value;}
 else return;
 clearTimeout(imageEditorTimer);imageEditorTimer=setTimeout(renderImageEditorPreview,120);
});
