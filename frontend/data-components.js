'use strict';
function defaultMetricsConfig(){return {columns:'auto',gap:8,style:{padding:12,backgroundColor:'transparent'},labelStyle:{fontSize:12,color:'#9fb7f5'},valueStyle:{fontSize:22,color:'#ffffff'},unitStyle:{fontSize:11,color:'#9fb7f5'},items:[{id:'energy',label:'总耗电量',value:12680,unit:'kWh',format:'number',precision:0,grouping:true},{id:'power',label:'峰值功率',value:842,unit:'kW',format:'number',precision:0,grouping:true},{id:'devices',label:'运行设备',value:24,unit:'台',format:'number',precision:0,grouping:true}]};}
function defaultTableConfig(){return {showHeader:true,showRowNumber:false,striped:true,bordered:true,density:'compact',emptyText:'暂无数据',headerStyle:{fontSize:11,color:'#9fb7f5',backgroundColor:'transparent'},cellStyle:{fontSize:12,color:'#c5d4fb'},columns:[{id:'device',key:'device',title:'设备名称',format:'text',align:'left',width:100},{id:'energy',key:'energy',title:'耗电量 / kWh',format:'number',precision:0,grouping:true,align:'right',width:100},{id:'rank',key:'rank',title:'排名',format:'number',precision:0,align:'center',width:50}],rows:[{device:'冷机 A',energy:4280,rank:1},{device:'冷机 B',energy:3760,rank:2},{device:'冷机 C',energy:2940,rank:3}]};}
function withComponentDataConfig(component){
 const key=component.type==='metrics'?'metrics':component.type==='table'?'table':null,config=key&&component[key];
 if(config&&typeof config==='object'&&!Array.isArray(config)){
  const styleKey=key==='metrics'?'style':'headerStyle',style=config[styleKey];
  if(typeof style?.backgroundColor==='string'&&['#131f4a','#1e3270'].includes(style.backgroundColor.toLowerCase()))component={...component,[key]:{...config,[styleKey]:{...style,backgroundColor:'transparent'}}};
 }
 if(component.type==='metrics'&&!Object.hasOwn(component,'metrics'))return {...component,metrics:defaultMetricsConfig()};
 if(component.type==='table'&&!Object.hasOwn(component,'table'))return {...component,table:defaultTableConfig()};
 return component;
}
function validateDataFormat(config,path){
 if(!['text','number','percent'].includes(config.format||'text'))return path+'.format 必须为 text、number 或 percent';
 if(config.precision!==undefined&&(!Number.isInteger(config.precision)||config.precision<0||config.precision>6))return path+'.precision 必须为 0–6 的整数';
 if(config.grouping!==undefined&&typeof config.grouping!=='boolean')return path+'.grouping 必须是布尔值';
 for(const key of ['prefix','suffix','emptyText'])if(config[key]!==undefined&&(typeof config[key]!=='string'||config[key].length>100))return path+'.'+key+' 必须是最多 100 字符的文本';
 return '';
}
function validateMetricsConfig(config){
 if(!config||typeof config!=='object'||Array.isArray(config))return 'metrics 必须是独立的指标卡配置对象';
 if(!Array.isArray(config.items)||config.items.length>100)return 'metrics.items 必须是最多 100 项的指标数组';
 if(config.columns!==undefined&&config.columns!=='auto'&&(!Number.isInteger(config.columns)||config.columns<1||config.columns>6))return 'metrics.columns 必须为 auto 或 1–6 的整数';
 if(config.gap!==undefined&&(!Number.isFinite(config.gap)||config.gap<0||config.gap>48))return 'metrics.gap 必须在 0–48 之间';
 for(const key of ['style','labelStyle','valueStyle','unitStyle']){const e=validateTextStyle(config[key],'metrics.'+key);if(e)return e;}
 const ids=new Set();
 for(let i=0;i<config.items.length;i++){
  const item=config.items[i],path='metrics.items['+i+']';
  if(!item||typeof item!=='object'||Array.isArray(item))return path+' 必须是指标对象';
  if(typeof item.id!=='string'||!item.id.trim()||item.id.length>80||ids.has(item.id))return path+'.id 必须是唯一的非空标识，最多 80 字符';ids.add(item.id);
  if(typeof item.label!=='string'||!item.label.trim()||item.label.length>100)return path+'.label 必须是 1–100 字符的名称';
  if(item.value!==undefined&&item.value!==null&&!['string','number','boolean'].includes(typeof item.value))return path+'.value 必须是数字、文本、布尔值或 null';
  for(const key of ['unit','description'])if(item[key]!==undefined&&(typeof item[key]!=='string'||item[key].length>1000))return path+'.'+key+' 必须是最多 1000 字符的文本';
  let error=validateDataFormat(item,path);if(error)return error;
  for(const key of ['style','labelStyle','valueStyle','unitStyle']){error=validateTextStyle(item[key],path+'.'+key);if(error)return error;}
 }
 return '';
}
function validateTableConfig(config){
 if(!config||typeof config!=='object'||Array.isArray(config))return 'table 必须是独立的数据表配置对象';
 if(!Array.isArray(config.columns)||config.columns.length>50)return 'table.columns 必须是最多 50 项的列数组';
 if(config.rows!==undefined&&(!Array.isArray(config.rows)||config.rows.length>1000))return 'table.rows 必须是最多 1000 行的数据数组';
 if((config.rows||[]).some(row=>!row||typeof row!=='object'||Array.isArray(row)))return 'table.rows 每一行必须是 JSON 对象';
 for(const key of ['showHeader','showRowNumber','striped','bordered'])if(config[key]!==undefined&&typeof config[key]!=='boolean')return 'table.'+key+' 必须是布尔值';
 if(config.density!==undefined&&!['compact','normal','comfortable'].includes(config.density))return 'table.density 必须为 compact、normal 或 comfortable';
 if(config.emptyText!==undefined&&(typeof config.emptyText!=='string'||config.emptyText.length>200))return 'table.emptyText 必须是最多 200 字符的文本';
 for(const key of ['headerStyle','cellStyle']){const e=validateTextStyle(config[key],'table.'+key);if(e)return e;}
 const ids=new Set(),keys=new Set();
 for(let i=0;i<config.columns.length;i++){
  const col=config.columns[i],path='table.columns['+i+']';
  if(!col||typeof col!=='object'||Array.isArray(col))return path+' 必须是列配置对象';
  for(const [key,set] of [['id',ids],['key',keys]]){if(typeof col[key]!=='string'||!col[key].trim()||col[key].length>80||set.has(col[key]))return path+'.'+key+' 必须是唯一的非空标识，最多 80 字符';set.add(col[key]);}
  if(typeof col.title!=='string'||!col.title.trim()||col.title.length>100)return path+'.title 必须是 1–100 字符的标题';
  if(col.width!==undefined&&(!Number.isInteger(col.width)||col.width<40||col.width>600))return path+'.width 必须为 40–600 的整数';
  if(col.align!==undefined&&!['left','center','right'].includes(col.align))return path+'.align 必须为 left、center 或 right';
  if(col.visible!==undefined&&typeof col.visible!=='boolean')return path+'.visible 必须是布尔值';
  let error=validateDataFormat(col,path);if(error)return error;
  for(const key of ['style','headerStyle']){error=validateTextStyle(col[key],path+'.'+key);if(error)return error;}
 }
 return '';
}
function formatReportValue(value,config){
 const missing=config.emptyText??'--';if(value===undefined||value===null||value==='')return missing;
 let formatted;
 if((config.format||'text')==='text')formatted=typeof value==='object'?JSON.stringify(value):String(value);
 else{
  const number=typeof value==='number'?value:typeof value==='string'&&value.trim()?Number(value):NaN;
  if(!Number.isFinite(number))return missing;
  formatted=new Intl.NumberFormat('zh-CN',{style:config.format==='percent'?'percent':'decimal',minimumFractionDigits:config.precision??0,maximumFractionDigits:config.precision??0,useGrouping:config.grouping??true}).format(number);
 }
 return (config.prefix||'')+formatted+(config.suffix||'');
}
function renderMetricsComponent(component){
 const config=withComponentDataConfig(component).metrics,error=validateMetricsConfig(config);if(error)return '<div class="data-config-error">'+esc(error)+'</div>';
 const columns=config.columns??'auto',tracks=columns==='auto'?'repeat(auto-fit,minmax(min(100%,120px),1fr))':`repeat(${columns},minmax(0,1fr))`;
 return `<div class="metric-cards" style="grid-template-columns:${tracks};gap:${config.gap??8}px">${config.items.map(item=>`<div class="paper-metric metric-card" data-metric-id="${esc(item.id)}" style="${esc(textStyleAttribute({...config.style,...item.style}))}"><div class="metric-label" style="${esc(textStyleAttribute({...config.labelStyle,...item.labelStyle}))}">${esc(item.label)}</div><div class="metric-value" style="${esc(textStyleAttribute({...config.valueStyle,...item.valueStyle}))}">${esc(formatReportValue(item.value,item))}</div>${item.unit?`<div class="metric-unit" style="${esc(textStyleAttribute({...config.unitStyle,...item.unitStyle}))}">${esc(item.unit)}</div>`:''}${item.description?`<div class="metric-description">${esc(item.description)}</div>`:''}</div>`).join('')}</div><small class="example-caption">示例数据</small>`;
}
function renderTableComponent(component){
 const config=withComponentDataConfig(component).table,error=validateTableConfig(config);if(error)return '<div class="data-config-error">'+esc(error)+'</div>';
 const cols=config.columns.filter(c=>c.visible!==false),rows=config.rows||[],numbers=config.showRowNumber===true,width=cols.reduce((sum,c)=>sum+(c.width||80),numbers?44:0);
 if(!cols.length)return '<div class="data-table-empty">暂无列配置</div>';
 return `<div class="configured-table"><table class="data-table" data-density="${config.density||'compact'}" data-striped="${config.striped!==false}" data-bordered="${config.bordered!==false}" style="min-width:${width}px"><colgroup>${numbers?'<col style="width:44px">':''}${cols.map(c=>`<col${c.width?` style="width:${c.width}px"`:''}>`).join('')}</colgroup>${config.showHeader===false?'':`<thead><tr>${numbers?`<th style="${esc(textStyleAttribute({...config.headerStyle,textAlign:'center'}))}">#</th>`:''}${cols.map(c=>`<th style="${esc(textStyleAttribute({...config.headerStyle,...c.headerStyle,textAlign:c.align||'left'}))}">${esc(c.title)}</th>`).join('')}</tr></thead>`}<tbody>${rows.length?rows.map((row,i)=>`<tr>${numbers?`<td class="table-row-number" style="${esc(textStyleAttribute({...config.cellStyle,textAlign:'center'}))}">${i+1}</td>`:''}${cols.map(c=>`<td style="${esc(textStyleAttribute({...config.cellStyle,...c.style,textAlign:c.align||'left'}))}">${esc(formatReportValue(Object.hasOwn(row,c.key)?row[c.key]:null,c))}</td>`).join('')}</tr>`).join(''):`<tr><td colspan="${cols.length+(numbers?1:0)}" class="data-table-empty">${esc(config.emptyText??'暂无数据')}</td></tr>`}</tbody></table></div><small class="example-caption">示例数据</small>`;
}
