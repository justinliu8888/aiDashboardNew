'use strict';
const TEXT_BASE_STYLE={fontSize:14,color:'#c5d4fb',textAlign:'left',lineHeight:1.7,padding:0};
function defaultTextConfig(){return {gap:12,overflow:'scroll',style:{...TEXT_BASE_STYLE},blocks:[{id:'overview',format:'markdown',content:'**运行情况**\n\n本期设备整体运行平稳，总耗电量较上期下降 **5.2%**。',style:{}},{id:'advice',format:'plain',content:'建议：持续关注午后高负荷设备，结合运行计划优化负载。',style:{fontSize:12,color:'#9fb7f5'}}]};}
function withComponentTextConfig(component){
 if(component.type!=='text')return component;
 if(!Object.hasOwn(component,'text'))return {...component,text:defaultTextConfig()};
 if(component.text&&typeof component.text==='object'&&!Array.isArray(component.text)&&!Object.hasOwn(component.text,'blocks')&&typeof component.text.content==='string'){
  const {content,format,...settings}=component.text;
  return {...component,text:{...settings,blocks:[{id:'content',format:format||'plain',content,style:{}}]}};
 }
 return component;
}
function normalizeReportComponent(component,depth=1,budget={count:0}){return withComponentCustomConfig(withComponentBackground(withComponentImageConfig(withComponentDataConfig(withComponentTextConfig(withComponentChartOptions(component))))),depth,budget);}
// Keep this JSON literal readable by the server's table preflight.
const TEXT_STYLE_CONTRACT = {
 "fontSize":{"range":[8,72]},"lineHeight":{"range":[1,3]},"padding":{"range":[0,48]},
 "textAlign":{"enum":["left","center","right","justify"]},"fontStyle":{"enum":["normal","italic"]},
 "fontWeight":{"enum":["normal","bold",100,200,300,400,500,600,700,800,900]},
 "color":{"pattern":"^(?:transparent|#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8}))(?![\\s\\S])"},
 "backgroundColor":{"sameAs":"color"}
};
function validateTextStyle(style,path){
 if(style===undefined)return '';
 if(!style||typeof style!=='object'||Array.isArray(style))return path+' 必须是样式对象';
 for(const [key,value] of Object.entries(style)){
  const spec=Object.hasOwn(TEXT_STYLE_CONTRACT,key)?TEXT_STYLE_CONTRACT[key]:null;
  const rule=spec?.sameAs?TEXT_STYLE_CONTRACT[spec.sameAs]:spec;
  const valid=rule&&(rule.range?Number.isFinite(value)&&value>=rule.range[0]&&value<=rule.range[1]:
   rule.enum?rule.enum.includes(value):typeof value==='string'&&new RegExp(rule.pattern).test(value));
  if(!valid)return path+'.'+key+' 是不支持的样式字段或值';
 }
 return '';
}
function validateTextConfig(text){
 if(!text||typeof text!=='object'||Array.isArray(text))return 'text 必须是独立的文本配置对象';
 if(!Array.isArray(text.blocks)||text.blocks.length>100)return 'text.blocks 必须是最多 100 项的文本块数组';
 if(text.gap!==undefined&&(!Number.isFinite(text.gap)||text.gap<0||text.gap>48))return 'text.gap 必须在 0–48 之间';
 if(text.overflow!==undefined&&!['scroll','clip'].includes(text.overflow))return 'text.overflow 必须为 scroll 或 clip';
 let error=validateTextStyle(text.style,'text.style');if(error)return error;
 const ids=new Set();
 for(let i=0;i<text.blocks.length;i++){
  const b=text.blocks[i],path='text.blocks['+i+']';
  if(!b||typeof b!=='object'||Array.isArray(b))return path+' 必须是文本块对象';
  if(typeof b.id!=='string'||!b.id.trim()||b.id.length>80||ids.has(b.id))return path+'.id 必须是唯一的非空标识，最多 80 个字符';
  ids.add(b.id);
  if(!['plain','markdown'].includes(b.format))return path+'.format 必须为 plain 或 markdown';
  if(typeof b.content!=='string'||b.content.length>100000)return path+'.content 必须是最多 100000 字符的文本';
  error=validateTextStyle(b.style,path+'.style');if(error)return error;
 }
 return '';
}
function textStyleAttribute(style={}){
 const keys={fontSize:'font-size',color:'color',textAlign:'text-align',lineHeight:'line-height',padding:'padding',fontWeight:'font-weight',fontStyle:'font-style',backgroundColor:'background-color'};
 return Object.entries(style).filter(([key])=>Object.hasOwn(keys,key)).map(([key,value])=>keys[key]+':'+value+(['fontSize','padding'].includes(key)?'px':'')).join(';');
}
function safeTextMarkdown(source){
 if(!window.ReportMarkdown)return esc(source);
 const template=document.createElement('template');template.innerHTML=ReportMarkdown.render(source);
 const allowed=new Set(['P','H1','H2','H3','H4','H5','H6','UL','OL','LI','STRONG','EM','DEL','CODE','PRE','BLOCKQUOTE','A','BR','HR','TABLE','THEAD','TBODY','TR','TH','TD']);
 for(const node of [...template.content.querySelectorAll('*')]){
  if(!allowed.has(node.tagName)){node.replaceWith(...node.childNodes);continue;}
  const href=node.tagName==='A'?node.getAttribute('href'):null;
  for(const attr of [...node.attributes])node.removeAttribute(attr.name);
  if(href){try{const url=new URL(href,location.href);if(['https:','http:','mailto:'].includes(url.protocol)||href.startsWith('#')){node.setAttribute('href',href);node.setAttribute('target','_blank');node.setAttribute('rel','noopener noreferrer');}}catch{}}
 }
 return template.innerHTML;
}
function renderTextComponent(component){
 const text=withComponentTextConfig(component).text,error=validateTextConfig(text);
 if(error)return '<div class="text-config-error">'+esc(error)+'</div>';
 return `<div class="report-text" data-overflow="${text.overflow||'scroll'}" style="${esc(textStyleAttribute({...TEXT_BASE_STYLE,...text.style}))};gap:${text.gap??12}px">${text.blocks.map(b=>`<div class="report-text-block ${b.format}" data-text-block="${esc(b.id)}" style="${esc(textStyleAttribute(b.style))}">${b.format==='markdown'?safeTextMarkdown(b.content):esc(b.content)}</div>`).join('')}</div>`;
}
