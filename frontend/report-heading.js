'use strict';
const REPORT_HEADING_ID='report-document-heading';
function reportName(t=state.template){return t?.title||state.policies.find(p=>p.id===state.activeReportId)?.name||'空白报表模板';}
function defaultHeadingBackground(){return defaultComponentBackground();}
function defaultReportHeading(title){return {id:REPORT_HEADING_ID,title:'报表标题',type:'text',position:'top',backgroundImage:defaultHeadingBackground(),text:{gap:10,overflow:'clip',style:{fontSize:26,color:'#ffffff',textAlign:'left',lineHeight:1.2,fontWeight:700,padding:0},blocks:[{id:'title',format:'plain',content:title,style:{}},{id:'preview-label',format:'plain',content:'模板预览',style:{fontSize:12,color:'#8b9ed8',fontWeight:400,lineHeight:1.7}}]}};}
function normalizeReportHeading(t){
 if(!t)return;
 if(!Object.hasOwn(t,'heading'))t.heading=defaultReportHeading(reportName(t));
 if(t.heading&&typeof t.heading==='object'&&!Object.hasOwn(t.heading,'backgroundImage'))t.heading.backgroundImage=defaultHeadingBackground();
}
function getReportHeading(t=state.template){return t?.heading||defaultReportHeading(reportName(t));}
function isReportHeading(component){return component?.id===REPORT_HEADING_ID;}
function getDesignComponent(id=selected){return id===REPORT_HEADING_ID?getReportHeading():state.template?.sections.find(c=>c.id===id);}
function editableReportTemplate(){return state.template?clone(state.template):{title:reportName(),accent:'#4272ff',grid:activeGrid(),sections:[]};}
function replaceDesignComponent(t,value){if(isReportHeading(value))t.heading=clone(value);else t.sections=t.sections.map(c=>c.id===value.id?value:c);}
function validateReportHeading(value){
 if(!value||value.id!==REPORT_HEADING_ID||value.type!=='text'||value.title!=='报表标题')return '报表标题的 id、title 和 type 不可修改';
 if(!['top','bottom'].includes(value.position))return 'position 必须为 top 或 bottom';
 if(Object.keys(value).some(k=>!['id','title','type','position','text','backgroundImage','dataBindings','dataSlots','slotReferences'].includes(k)))return '报表标题包含不支持的字段';
 const slotError=validateSlotContract(value);if(slotError)return slotError;
 if(value.dataBindings){const error=validateBindingDefinition(value,value.dataBindings);if(error)return error;}
 return validateTextConfig(value.text)||(value.backgroundImage!==undefined?validateImageConfig(value.backgroundImage):'');
}
function renderReportHeadingBody(h){
 h=materializeBoundComponent(h);
 const background=h.backgroundImage,hasBackground=!!background?.source?.resourceId;
 return `<div class="report-heading-surface ${hasBackground?'has-background':''}">${hasBackground?`<div class="report-heading-background" aria-hidden="true">${renderImageComponent({type:'image',image:background})}</div>`:''}<div class="report-heading-text">${renderTextComponent(h)}</div></div>`;
}
function reportHeadingEntry(t=state.template){const h=getReportHeading(t);return `<div class="component-entry report-heading-entry ${selected===REPORT_HEADING_ID?'active':''}"><button type="button" class="report-heading-choice" data-select="${REPORT_HEADING_ID}" aria-pressed="${selected===REPORT_HEADING_ID}" title="报表标题"><span>${ico('type')}报表标题</span><small>${h.position==='bottom'?'底部':'顶部'}</small></button></div>`;}
function renderReportHeading(t=state.template,interactive=true){
 const h=getReportHeading(t),active=interactive&&selected===REPORT_HEADING_ID;
 return `<div class="report-document-head report-heading-component ${active?'selected':''}" data-position="${esc(h.position)}" ${interactive?`data-select="${REPORT_HEADING_ID}" tabindex="${document.body.classList.contains('canvas-full')?-1:0}" role="button" aria-label="选择报表标题"`:''}><div class="component-content">${active?'<span class="selected-tag">已选中</span>':''}${renderReportHeadingBody(h)}</div></div>`;
}
function reportHeadingProperties(){const h=getReportHeading();return `<form id="report-heading-form" class="property-strip"><fieldset class="heading-position" ${state.confirmed||busy?'disabled':''}><legend>展示位置</legend>${[['top','顶部'],['bottom','底部']].map(([v,label])=>`<label><input type="radio" name="headingPosition" value="${v}" ${h.position===v?'checked':''}>${label}</label>`).join('')}</fieldset><div class="row"><button type="submit" class="btn small primary" ${state.confirmed||busy?'disabled':''}>应用</button><button type="button" class="btn small" data-action="heading-background" ${state.confirmed||busy?'disabled':''}>${ico('image')}背景图片</button><button type="button" class="btn small" data-action="text-editor" ${state.confirmed||busy?'disabled':''}>${ico('type')}文本编辑</button><button type="button" class="btn small" data-action="component-code" ${state.confirmed||busy?'disabled':''}>${ico('code-xml')}代码编辑</button></div></form>`;}
document.addEventListener('submit',event=>{
 if(event.target.id!=='report-heading-form')return;
 event.preventDefault();if(state.confirmed||busy||page!=='design')return;
 const position=event.target.elements.headingPosition.value;if(!['top','bottom'].includes(position))return;
 const current=getReportHeading();if(current.position===position)return;
 const t=editableReportTemplate();t.heading={...clone(current),position};commit(t,'调整报表标题展示位置：'+(position==='top'?'顶部':'底部'));render();
});
document.addEventListener('keydown',event=>{
 if(!event.target.matches('.report-heading-component[data-select]')||!['Enter',' '].includes(event.key)||document.body.classList.contains('canvas-full'))return;
 event.preventDefault();selectReportComponent(REPORT_HEADING_ID);
});
