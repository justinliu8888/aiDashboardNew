'use strict';
function customPresetConfig(name='pie-table'){
 if(name==='device-health')return deviceHealthExampleComponent().custom;
 const config={grid:{columns:12,rows:1,gap:12},padding:8,overflow:'scroll',items:[]};
 const item=(id,title,type,x,w)=>({id,title,type,showTitle:true,layout:{x,y:0,w,h:1}});
 if(name==='two-lines')config.items=[item('line-a','趋势图一','line',0,6),item('line-b','趋势图二','line',6,6)];
 else if(name==='three-gauges')config.items=[item('load','负载率','gauge',0,4),item('online','在线率','gauge',4,4),item('completion','完成率','gauge',8,4)];
 else if(name==='pie-table')config.items=[item('energy-pie','能耗占比','pie',0,6),item('energy-table','能耗明细','table',6,6)];
 config.items=config.items.map(c=>normalizeReportComponent(c));
 if(name==='two-lines'){config.items[0].options.series[0].name='趋势一';config.items[1].options.series[0].name='趋势二';config.items[1].options.series[0].data=[90,130,110,170,155,190,175];}
 if(name==='three-gauges')config.items.forEach((c,i)=>{const s=c.options.series[0];s.data=[{value:[72,91,65][i],name:c.title}];s.center=['50%','52%'];s.radius='85%';s.axisLine.lineStyle.width=8;s.progress.width=8;s.detail.fontSize=16;s.detail.offsetCenter=[0,'48%'];s.title.fontSize=9;s.title.offsetCenter=[0,'80%'];});
 return config;
}
function withComponentCustomConfig(component,depth=1,budget={count:0}){
 if(component?.type!=='custom'||depth>3)return component;
 const custom=Object.hasOwn(component,'custom')?component.custom:customPresetConfig();
 if(!custom||typeof custom!=='object'||Array.isArray(custom)||!Array.isArray(custom.items)||custom.items.length>50)return {...component,custom};
 return {...component,custom:{...custom,items:custom.items.map(item=>{
  if(!item||typeof item!=='object'||Array.isArray(item)||++budget.count>100)return item;
  return normalizeReportComponent(item,depth+1,budget);
 })}};
}
function prepareEditedCustom(value,current,depth){
 if(depth>3)return value;
 if(!Object.hasOwn(value,'custom'))value.custom=customPresetConfig();
 const config=value.custom;
 if(!config||typeof config!=='object'||!Array.isArray(config.items)||config.items.length>50)return value;
 const previous=Array.isArray(current.custom?.items)?current.custom.items:[];
 config.items=config.items.map(item=>editedComponent(item,previous.find(c=>c?.id===item?.id)||{},depth));
 return value;
}
function validateCustomConfig(config,depth=1,path='custom',checkCharts=false,budget={count:0}){
 if(depth>3)return path+' 超过最多 3 层自定义容器';
 if(!config||typeof config!=='object'||Array.isArray(config))return path+' 必须是自定义容器对象';
 const grid=config.grid;
 if(!grid||typeof grid!=='object'||!['columns','rows'].every(k=>Number.isInteger(grid[k])&&grid[k]>=1&&grid[k]<=24))return path+'.grid.columns/rows 必须为 1–24 的整数';
 for(const [key,value] of [['grid.gap',grid.gap],['padding',config.padding]])if(value!==undefined&&(!Number.isFinite(value)||value<0||value>48))return path+'.'+key+' 必须在 0–48 之间';
 if(config.overflow!==undefined&&!['scroll','clip'].includes(config.overflow))return path+'.overflow 必须为 scroll 或 clip';
 // G3（20261224）：受控轨道——columns/rows 缺省仍等分；tracks/rowTracks 声明
 // 内容自适应(auto)、固定(px)、百分比(%)或剩余空间(1fr)，数量须与网格一致。
 for(const [key,count] of [['grid.tracks',grid.columns],['grid.rowTracks',grid.rows]]){
  const list=grid[key.split('.')[1]];
  if(list===undefined)continue;
  if(!Array.isArray(list)||list.length!==count||
     list.some(t=>!['auto','1fr'].includes(t)&&!/^\d+(\.\d+)?(px|%)$/.test(String(t))))
   return path+'.'+key+' 必须是数量与网格一致的轨道数组（auto/1fr/px/%）';
 }
 if(!Array.isArray(config.items)||config.items.length>50)return path+'.items 必须是最多 50 项的子组件数组';
 const ids=new Set(),placed=[];
 for(let i=0;i<config.items.length;i++){
  const item=config.items[i],p=path+'.items['+i+']';if(++budget.count>100)return path+' 子组件总数超过 100';
  if(!item||typeof item!=='object'||Array.isArray(item))return p+' 必须是子组件对象';
  if(typeof item.id!=='string'||!item.id.trim()||item.id.length>80||ids.has(item.id))return p+'.id 必须在同一容器中唯一且非空，最多 80 字符';ids.add(item.id);
  if(typeof item.title!=='string'||!item.title.trim()||item.title.length>60)return p+'.title 必须为 1–60 字符的标题';
  if(!validComponentType(item.type))return p+'.type 不是支持的展示类型';
  if(item.showTitle!==undefined&&typeof item.showTitle!=='boolean')return p+'.showTitle 必须是布尔值';
  if(item.showFrame!==undefined&&typeof item.showFrame!=='boolean')return p+'.showFrame 必须是布尔值';
  if(Object.hasOwn(item,'statWindow')||Object.hasOwn(item,'objectScope'))return p+' 的统计窗口和对象范围应配置在数据或指标绑定中';
  // G3：item 级受控内边距（0–48px）——内容间距由声明控制（缺省保持 8px 旧观感）
  if(item.itemPadding!==undefined&&(!Number.isFinite(item.itemPadding)||item.itemPadding<0||item.itemPadding>48))return p+'.itemPadding 必须在 0–48 之间';
  const l=item.layout;
  if(!l||!['x','y','w','h'].every(k=>Number.isInteger(l[k]))||l.x<0||l.y<0||l.w<1||l.h<1||l.x+l.w>grid.columns||l.y+l.h>grid.rows)return p+'.layout 超出当前容器网格或尺寸无效';
  if(placed.some(a=>l.x<a.x+a.w&&a.x<l.x+l.w&&l.y<a.y+a.h&&a.y<l.y+l.h))return p+'.layout 与同一容器中的其他子组件重叠';placed.push(l);
  let error=validateComponentBackground(item);if(error)return p+': '+error;
  if(item.type==='custom')error=validateCustomConfig(item.custom,depth+1,p+'.custom',checkCharts,budget);
  else if(item.type==='text')error=validateTextConfig(item.text);
  else if(item.type==='metrics')error=validateMetricsConfig(item.metrics);
  else if(item.type==='table')error=validateTableConfig(item.table);
  else if(item.type==='image')error=validateImageConfig(item.image);
  else if(isChartComponent(item.type)){
   const options=item.options,series=Array.isArray(options?.series)?options.series:[options?.series];
   if(!options||typeof options!=='object'||Array.isArray(options)||!series.length||series.some(s=>!s||typeof s.type!=='string'))error='options.series 必须包含有效图表系列';
   else if(checkCharts)error=validateEChartsOptions(options);
  }
  if(error)return p+': '+error;
 }
 return '';
}
function renderCustomComponent(component,path,depth=1){
 const config=Object.hasOwn(component,'custom')?component.custom:customPresetConfig(),error=validateCustomConfig(config,depth);
 if(error)return '<div class="custom-config-error">'+esc(error)+'</div>';
 const g=config.grid,gap=g.gap??12,minHeight=g.rows*140+(g.rows-1)*gap;
 // G3：受控轨道渲染——声明 tracks/rowTracks 时按轨道（auto/px/%/1fr），
 // 缺省保持等分网格（旧定义行为不变）。
 const colTracks=Array.isArray(g.tracks)&&g.tracks.length===g.columns
  ?g.tracks.join(' '):`repeat(${g.columns},minmax(0,1fr))`;
 const rowTracks=Array.isArray(g.rowTracks)&&g.rowTracks.length===g.rows
  ?g.rowTracks.join(' '):`repeat(${g.rows},minmax(0,1fr))`;
 return `<div class="custom-container" data-custom-path="${esc(path)}" data-overflow="${config.overflow||'scroll'}" style="padding:${config.padding??8}px"><div class="custom-grid" style="grid-template-columns:${colTracks};grid-template-rows:${rowTracks};gap:${gap}px;min-height:${minHeight}px">${config.items.map(item=>{
  const childPath=path+'/'+encodeURIComponent(item.id),l=item.layout;
  return `<section class="custom-item" data-show-frame="${item.showFrame!==false}" data-item-id="${esc(item.id)}" data-component-path="${esc(childPath)}" style="grid-column:${l.x+1}/span ${l.w};grid-row:${l.y+1}/span ${l.h};padding:${Number.isFinite(item.itemPadding)?item.itemPadding:8}px">${renderComponentBackground(item)}${item.showTitle===false?'':`<div class="custom-item-title">${esc(item.title)}</div>`}<div class="custom-item-content">${componentExample(item,childPath,depth)}</div></section>`;
 }).join('')}</div></div>`;
}
document.addEventListener('change',event=>{
 if(event.target.id!=='custom-preset'||!event.target.value)return;
 const preset=event.target.value;event.target.value='';if(!componentCodeDraft)return;
 const editor=document.querySelector('#component-json');let value;
 try{value=JSON.parse(editor.value);}catch{componentCodeError('请先修正当前 JSON 再选择组合示例');return;}
 if(!value||typeof value!=='object'||Array.isArray(value)||value.type!=='custom'){componentCodeError('组合示例仅适用于自定义组件');return;}
 value.custom=customPresetConfig(preset);if(preset==='device-health')value.showTitle=false;editor.value=JSON.stringify(value,null,2);updateComponentCodePreview();
});
