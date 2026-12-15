'use strict';
function defaultImageConfig(){return {source:{type:'resource',resourceId:''},alt:'',fit:'contain',position:{x:50,y:50},style:{opacity:1,borderRadius:0}};}
function withComponentImageConfig(component){return component?.type==='image'&&!Object.hasOwn(component,'image')?{...component,image:defaultImageConfig()}:component;}
function validateImageConfig(image){
 if(!image||typeof image!=='object'||Array.isArray(image))return 'image 必须是独立的图片配置对象';
 if(Object.keys(image).some(k=>!['source','alt','fit','position','style'].includes(k)))return 'image 包含不支持的字段';
 const source=image.source;
 if(!source||typeof source!=='object'||Array.isArray(source)||source.type!=='resource'||Object.keys(source).some(k=>!['type','resourceId'].includes(k)))return 'image.source 仅支持 resource 类型与 resourceId，不允许 URL 或 Token';
 if(typeof source.resourceId!=='string'||(source.resourceId!==''&&!/^[a-z0-9][a-z0-9._:-]{0,199}$/i.test(source.resourceId)))return 'image.source.resourceId 必须为空或最多 200 字符的资源标识';
 if(image.alt!==undefined&&(typeof image.alt!=='string'||image.alt.length>1000))return 'image.alt 必须是最多 1000 字符的文本';
 if(image.fit!==undefined&&!['contain','cover','fill'].includes(image.fit))return 'image.fit 必须为 contain、cover 或 fill';
 if(image.position!==undefined){
  const position=image.position;
  if(!position||typeof position!=='object'||Array.isArray(position)||Object.keys(position).some(k=>!['x','y'].includes(k))||!['x','y'].every(k=>Number.isFinite(position[k])&&position[k]>=0&&position[k]<=100))return 'image.position.x/y 必须为 0–100 的数字';
 }
 if(image.style!==undefined){
  const style=image.style;
  if(!style||typeof style!=='object'||Array.isArray(style)||Object.keys(style).some(k=>!['opacity','borderRadius'].includes(k)))return 'image.style 仅支持 opacity 和 borderRadius';
  if(style.opacity!==undefined&&(!Number.isFinite(style.opacity)||style.opacity<0||style.opacity>1))return 'image.style.opacity 必须为 0–1 的数字';
  if(style.borderRadius!==undefined&&(!Number.isFinite(style.borderRadius)||style.borderRadius<0||style.borderRadius>96))return 'image.style.borderRadius 必须为 0–96 的数字';
 }
 return '';
}
function renderImageComponent(component){
 const image=withComponentImageConfig(component).image,error=validateImageConfig(image);if(error)return '<div class="image-config-error">'+esc(error)+'</div>';
 const id=image.source.resourceId;
 if(!id)return `<div class="report-image image-example" role="img" aria-label="${esc(image.alt||'图片')}">${ico('image')}</div>`;
 return `<div class="report-image" data-image-resource="${esc(id)}" data-image-state="loading" aria-busy="true" style="border-radius:${image.style?.borderRadius??0}px"><div class="image-placeholder">${ico('image')}<span class="image-load-status">图片加载中</span></div><img hidden draggable="false" alt="${esc(image.alt||'图片')}" style="object-fit:${image.fit||'contain'};object-position:${image.position?.x??50}% ${image.position?.y??50}%;opacity:${image.style?.opacity??1}"></div>`;
}
function imageComponentTargets(component,path=[],label=''){
 if(component?.type==='image')return [{path,label:(label?label+' / ':'')+component.title}];
 if(component?.type!=='custom'||path.length>=3||!Array.isArray(component.custom?.items))return [];
 return component.custom.items.flatMap(item=>imageComponentTargets(item,[...path,item.id],label?label+' / '+component.title:component.title));
}
function imageTargetAt(component,path){let target=component;for(const id of path){target=target?.custom?.items?.find(item=>item.id===id);if(!target)return null;}return target?.type==='image'?target:null;}
