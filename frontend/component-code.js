'use strict';
let componentCodeDraft=null,componentCodePreviewTimer;
function clearComponentCodeEditor(){
 clearTimeout(componentCodePreviewTimer);componentCodeDraft=null;
 const preview=document.querySelector('#component-code-preview');if(preview){disposeReportCharts(preview);preview.replaceChildren();}
}
function componentCodeError(message){
 const error=document.querySelector('#component-json-error');if(error)error.textContent=message;
}
function openComponentCodeEditor(){
 if(page!=='design'||state.confirmed||busy||document.body.classList.contains('canvas-full'))return;
 const component=getDesignComponent(selected);if(!component)return;
 modal('组件代码编辑',`<form id="component-json-form"><div class="code-editor-toolbar"><span>${esc(component.title)}</span><div class="code-toolbar-actions">${component.type==='custom'?'<select id="custom-preset" aria-label="组合示例"><option value="">组合示例</option><option value="pie-table">饼图＋数据表</option><option value="two-lines">两个曲线图</option><option value="three-gauges">三个仪表盘</option><option value="device-health">设备健康度</option></select>':''}<button type="button" class="icon" data-action="component-code-format" title="格式化 JSON" aria-label="格式化 JSON">${ico('braces')}</button></div></div><div class="component-code-content"><textarea id="component-json" aria-label="组件 JSON 配置" spellcheck="false" autocapitalize="off" wrap="off"></textarea><aside class="component-json-preview report-result"><h3>预览</h3><div id="component-code-preview"></div></aside></div><div id="component-json-error" role="alert"></div></form>`,btn('取消','close')+btn('保存配置','component-code-save','check',true));
 componentCodeDraft={id:component.id,reportId:state.activeReportId,version:state.version};
 document.querySelector('.modal').classList.add('code-dialog');
 const editor=document.querySelector('#component-json');editor.value=JSON.stringify(component,null,2);editor.focus({preventScroll:true});editor.setSelectionRange(0,0);renderComponentCodePreview(component);
}
function editedComponent(value,current={},depth=0){
 if(!value||typeof value!=='object'||Array.isArray(value))return value;
 if(value.type!==current.type&&JSON.stringify(value.options)===JSON.stringify(current.options))delete value.options;
 if(value.type!==current.type&&JSON.stringify(value.text)===JSON.stringify(current.text))delete value.text;
 for(const key of ['metrics','table','custom','image'])if(value.type!==current.type&&JSON.stringify(value[key])===JSON.stringify(current[key]))delete value[key];
 if(isChartComponent(value.type)&&!Object.hasOwn(value,'options'))return withComponentChartOptions(value);
 if(value.type==='text'&&!Object.hasOwn(value,'text'))return withComponentTextConfig(value);
 if(['metrics','table'].includes(value.type)&&!Object.hasOwn(value,value.type))return withComponentDataConfig(value);
 if(value.type==='image'&&!Object.hasOwn(value,'image'))return withComponentImageConfig(value);
 if(value.type==='custom')return prepareEditedCustom(value,current,depth+1);
 return value;
}
function formatComponentCode(){
 const editor=document.querySelector('#component-json');if(!editor)return;
 try{editor.value=JSON.stringify(JSON.parse(editor.value),null,2);updateComponentCodePreview();}
 catch(error){componentCodeError('JSON 格式错误：'+error.message);}
}
function validateEChartsOptions(options){
 if(!options||typeof options!=='object'||Array.isArray(options))return 'options 必须是 ECharts 配置对象';
 const backgrounds=[options.backgroundColor,options.baseOption?.backgroundColor,...(Array.isArray(options.media)?options.media.map(m=>m.option?.backgroundColor):[])];
 if(backgrounds.some(value=>value!==undefined&&value!=='transparent'))return '图表背景必须为 transparent，请通过组件的背景图片配置设置底图';
 const series=Array.isArray(options.series)?options.series:[options.series];
 if(!series.length||series.some(s=>!s||typeof s!=='object'||Array.isArray(s)||typeof s.type!=='string'||!s.type))return 'options.series 必须包含有效的图表系列和 type';
 const host=document.createElement('div');host.style.cssText='position:fixed;left:-10000px;top:0;width:360px;height:180px;visibility:hidden';document.body.append(host);
 let chart;
 try{
  chart=echarts.init(host,null,{renderer:'canvas'});chart.setOption(clone(options),{notMerge:true});
  const applied=chart.getOption().series||[];
  if(applied.filter(Boolean).length!==series.length)return 'options.series 包含不支持的图表类型';
  return '';
 }catch(error){return 'ECharts 配置错误：'+error.message;}
 finally{chart?.dispose();host.remove();}
}
function validateComponentCode(value,current){
 if(!value||typeof value!=='object'||Array.isArray(value))return '组件配置必须是 JSON 对象';
 if(isReportHeading(current))return validateReportHeading(value);
 if(value.id!==current.id)return 'id 是组件标识，不能修改或删除';
 if(typeof value.title!=='string'||!value.title.trim()||value.title.trim().length>60)return 'title 必须是 1–60 个字符的非空标题';
 if(!validComponentType(value.type))return 'type 必须是当前支持的展示类型';
 const slotError=validateSlotContract(value);if(slotError)return slotError;
 const backgroundError=validateComponentBackground(value);if(backgroundError)return backgroundError;
 if(value.showTitle!==undefined&&typeof value.showTitle!=='boolean')return 'showTitle 必须是布尔值';
 if(value.showFrame!==undefined&&typeof value.showFrame!=='boolean')return 'showFrame 必须是布尔值';
 if(Object.hasOwn(value,'statWindow')||Object.hasOwn(value,'objectScope'))return '统计窗口和对象范围属于数据与指标配置，不能作为组件顶层属性';
 const l=value.layout,g=activeGrid();
 if(!l||typeof l!=='object'||Array.isArray(l)||!['x','y','w','h'].every(k=>Number.isInteger(l[k])))return 'layout.x、y、w、h 必须为整数';
 if(l.x<0||l.y<0||l.w<1||l.h<1||l.x+l.w>g.columns||l.y+l.h>g.rows)return 'layout 超出当前网格范围或组件尺寸无效';
 const plan=layoutPlan(state.template.sections,g);
 if(plan.overflow.length||!layoutIsFree(l,current.id,plan.positions))return 'layout 与其他组件重叠或当前网格无法容纳组件';
 if(value.dataBindings){const error=validateBindingDefinition(value,value.dataBindings);if(error)return error;}
 return isChartComponent(value.type)?validateEChartsOptions(value.options):value.type==='text'?validateTextConfig(value.text):value.type==='metrics'?validateMetricsConfig(value.metrics):value.type==='table'?validateTableConfig(value.table):value.type==='image'?validateImageConfig(value.image):value.type==='custom'?validateCustomConfig(value.custom,1,'custom',true):'';
}
function renderComponentCodePreview(component){
 const root=document.querySelector('#component-code-preview');if(!root)return;
 disposeReportCharts(root);root.innerHTML=renderComponentEditorPreview(component);icons();drawComponentCharts(root);
}
function updateComponentCodePreview(){
 const draft=componentCodeDraft,editor=document.querySelector('#component-json');if(!draft||!editor)return;
 if(state.version!==draft.version||state.activeReportId!==draft.reportId){componentCodeError('报表已更新，请关闭后重新打开代码编辑');return;}
 const current=getDesignComponent(draft.id);if(!current)return;
 let value;try{value=editedComponent(JSON.parse(editor.value),current);}catch(error){componentCodeError('JSON 格式错误：'+error.message);return;}
 const error=validateComponentCode(value,current);componentCodeError(error);if(!error)renderComponentCodePreview(value);
}
function saveComponentCode(){
 clearTimeout(componentCodePreviewTimer);
 const draft=componentCodeDraft,editor=document.querySelector('#component-json');if(!draft||!editor)return;
 if(state.confirmed||busy){componentCodeError('当前模板不可编辑');return;}
 if(page!=='design'||state.activeReportId!==draft.reportId||state.version!==draft.version){componentCodeError('报表已更新，请关闭后重新打开代码编辑');return;}
 const current=getDesignComponent(draft.id);if(!current){componentCodeError('组件已不存在');return;}
 let value;try{value=editedComponent(JSON.parse(editor.value),current);}catch(error){componentCodeError('JSON 格式错误：'+error.message);return;}
 const error=validateComponentCode(value,current);if(error){componentCodeError(error);return;}
 value.title=value.title.trim();
 if(JSON.stringify(value)===JSON.stringify(current)){close();toast('组件配置未修改');return;}
 const t=editableReportTemplate();
 if(isReportHeading(value))t.heading=value;
 else{const positions=layoutPlan(t.sections,activeGrid()).positions;t.sections=t.sections.map(c=>c.id===draft.id?value:{...c,layout:{...positions[c.id]}});}
 commit(t,'代码编辑组件：'+value.title);selected=draft.id;close();render();
 document.querySelector('[data-action=component-code]')?.focus({preventScroll:true});toast('组件配置已更新');
}
document.addEventListener('input',event=>{
 if(event.target.id!=='component-json')return;
 componentCodeError('');clearTimeout(componentCodePreviewTimer);componentCodePreviewTimer=setTimeout(updateComponentCodePreview,250);
});
