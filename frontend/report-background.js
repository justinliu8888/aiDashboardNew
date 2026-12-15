'use strict';
let reportBackgroundPreviewObserver;
function defaultReportBackground(){return {type:'color',color:'#131f4a',image:defaultComponentBackground()};}
function normalizeReportBackground(t){if(t&&!Object.hasOwn(t,'background'))t.background=defaultReportBackground();}
function getReportBackground(t=state.template){return t?.background||defaultReportBackground();}
function validateReportBackground(background,requireResource=true){
 if(!background||typeof background!=='object'||Array.isArray(background)||Object.keys(background).some(k=>!['type','color','image'].includes(k)))return '报表背景必须是 type、color、image 配置对象';
 if(!['color','image'].includes(background.type))return '背景类型必须为 color 或 image';
 if(typeof background.color!=='string'||!/^#[0-9a-f]{6}$/i.test(background.color))return '背景颜色须为 #RRGGBB 格式';
 const error=validateImageConfig(background.image);if(error)return error;
 if(requireResource&&background.type==='image'&&!background.image.source.resourceId)return '请选择或上传背景图片';
 return '';
}
function reportBackgroundStyle(t){const background=getReportBackground(t);return '--report-paper-background:'+(typeof background.color==='string'&&/^#[0-9a-f]{6}$/i.test(background.color)?background.color:'#131f4a');}
function renderReportBackground(t){
 const background=getReportBackground(t);
 if(background.type!=='image'||validateReportBackground(background,false)||!background.image.source.resourceId)return '';
 return `<div class="report-background-layer" aria-hidden="true">${renderImageComponent({type:'image',image:background.image})}</div>`;
}
function clearReportBackgroundPreview(){reportBackgroundPreviewObserver?.disconnect();reportBackgroundPreviewObserver=null;}
function renderReportBackgroundPreview(background){
 clearReportBackgroundPreview();const root=document.querySelector('#image-editor-preview');if(!root)return;
 const t=editableReportTemplate();t.background=clone(background);
 disposeReportCharts(root);root.innerHTML=`<div class="report-background-preview-stage"><div class="report-background-preview-inner">${paper(t,false)}</div></div>`;icons();drawComponentCharts(root);
 const stage=root.firstElementChild,inner=stage.firstElementChild;
 const resize=()=>{if(!root.isConnected||imageEditorDraft?.kind!=='report-background')return;const scale=Math.min(1,root.clientWidth/760);inner.style.transform=`scale(${scale})`;stage.style.height=Math.ceil(inner.offsetHeight*scale)+'px';};
 reportBackgroundPreviewObserver=new ResizeObserver(resize);reportBackgroundPreviewObserver.observe(root);reportBackgroundPreviewObserver.observe(inner);resize();
}
function renderReportBackgroundMode(){
 const draft=imageEditorDraft;if(draft?.kind!=='report-background')return;
 document.querySelector('#report-background-color-controls').hidden=draft.background.type!=='color';
 document.querySelector('#report-background-image-controls').hidden=draft.background.type!=='image';
}
async function openReportBackgroundEditor(){
 if(page!=='design'||state.confirmed||busy||document.body.classList.contains('canvas-full'))return;
 const background=clone(getReportBackground()),error=validateReportBackground(background,false);if(error){toast(error);return;}
 const colors=['#131f4a','#0b1324','#ffffff','#e5e7eb','#0b3430','#163d67'];
 modal('报表背景设置',`<div class="image-editor-content"><div class="report-background-settings"><fieldset class="report-background-modes"><legend>背景类型</legend><label><input type="radio" name="reportBackgroundType" value="color" ${background.type==='color'?'checked':''}>背景颜色</label><label><input type="radio" name="reportBackgroundType" value="image" ${background.type==='image'?'checked':''}>背景图片</label></fieldset><div id="report-background-color-controls"><label class="report-background-color-label">背景颜色</label><div class="report-background-color-inputs"><input type="color" id="report-background-color" aria-label="背景颜色" value="${esc(background.color)}"><input id="report-background-color-value" aria-label="背景颜色值" maxlength="7" value="${esc(background.color)}" spellcheck="false"></div><div class="report-background-swatches">${colors.map(color=>`<button type="button" data-report-background-color="${color}" style="background:${color}" title="${color}" aria-label="使用背景颜色 ${color}"></button>`).join('')}</div></div><div id="report-background-image-controls"><div id="image-editor-fields" class="image-editor-fields"></div></div></div><aside class="image-editor-preview report-result report-background-preview"><h3>报表预览</h3><div id="image-editor-preview"></div></aside></div><div id="image-editor-error" role="alert"></div>`,btn('取消','close')+btn('应用背景','image-editor-save','check',true));
 const draft={kind:'report-background',background,reportId:state.activeReportId,version:state.version,resources:[],uploading:false};imageEditorDraft=draft;
 document.querySelector('.modal').classList.add('image-dialog','report-background-dialog');renderImageEditorFields();renderReportBackgroundMode();renderImageEditorPreview();
 try{const resources=await reportImageResources.list();if(imageEditorDraft!==draft)return;draft.resources=resources;document.querySelector('#image-resource-select').innerHTML=imageResourceOptions();}
 catch(error){if(imageEditorDraft===draft)imageEditorError(error.message);}
}
function saveReportBackgroundEditor(){
 const draft=imageEditorDraft;if(draft?.kind!=='report-background')return;
 if(state.confirmed||busy||draft.uploading){imageEditorError('当前报表背景不可保存');return;}
 if(page!=='design'||state.activeReportId!==draft.reportId||state.version!==draft.version){imageEditorError('报表已更新，请关闭后重新打开背景设置');return;}
 const error=validateReportBackground(draft.background);if(error){imageEditorError(error);return;}
 if(JSON.stringify(getReportBackground())===JSON.stringify(draft.background)){close();toast('报表背景未修改');return;}
 const t=editableReportTemplate();t.background=clone(draft.background);commit(t,'修改报表背景：'+(draft.background.type==='color'?'背景颜色':'背景图片'));close();render();document.querySelector('[data-action=report-background]')?.focus({preventScroll:true});
}
function updateReportBackgroundColor(value){
 const draft=imageEditorDraft;if(draft?.kind!=='report-background')return;
 draft.background.color=value;document.querySelector('#report-background-color-value').value=value;
 if(/^#[0-9a-f]{6}$/i.test(value))document.querySelector('#report-background-color').value=value;
 clearTimeout(imageEditorTimer);imageEditorTimer=setTimeout(renderImageEditorPreview,120);
}
document.addEventListener('click',event=>{
 if(event.target.closest('[data-action=report-background]'))openReportBackgroundEditor();
 const swatch=event.target.closest('[data-report-background-color]');if(swatch)updateReportBackgroundColor(swatch.dataset.reportBackgroundColor);
});
document.addEventListener('input',event=>{if(['report-background-color','report-background-color-value'].includes(event.target.id))updateReportBackgroundColor(event.target.value);});
document.addEventListener('change',event=>{
 if(event.target.name==='reportBackgroundType'&&imageEditorDraft?.kind==='report-background'){imageEditorDraft.background.type=event.target.value;renderReportBackgroundMode();renderImageEditorPreview();}
});
