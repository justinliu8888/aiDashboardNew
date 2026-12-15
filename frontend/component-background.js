'use strict';
function defaultComponentBackground(){return {...defaultImageConfig(),fit:'cover'};}
function withComponentBackground(component){return !Object.hasOwn(component,'backgroundImage')?{...component,backgroundImage:defaultComponentBackground()}:component;}
function validateComponentBackground(component){const error=component.backgroundImage!==undefined?validateImageConfig(component.backgroundImage):'';return error?'backgroundImage: '+error:'';}
function componentAtPath(component,path){let current=component;for(const id of path){current=current?.custom?.items?.find(item=>item.id===id);if(!current)return null;}return current;}
function componentBackgroundTargets(component,path=[],parent=''){
 if(!component||path.length>3)return [];
 const label=(parent?parent+' / ':'')+component.title,result=[{path,label}];
 if(component.type==='custom'&&Array.isArray(component.custom?.items))for(const child of component.custom.items)result.push(...componentBackgroundTargets(child,[...path,child.id],label));
 return result;
}
function renderComponentBackground(component){
 if(!component.backgroundImage?.source?.resourceId)return '';
 return `<div class="component-background" aria-hidden="true">${renderImageComponent({type:'image',image:component.backgroundImage})}</div>`;
}
function renderComponentEditorPreview(component){
 if(isReportHeading(component))return `<div class="heading-text-preview">${renderReportHeadingBody(component)}</div>`;
 return `<div class="paper-component component-preview-surface" data-show-frame="${component.showFrame!==false}">${renderComponentBackground(component)}${component.showTitle===false?'':`<div class="section-title">${esc(component.title)}</div>`}${componentExample(component)}</div>`;
}
