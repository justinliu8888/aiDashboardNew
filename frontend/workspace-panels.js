const workspacePanelStorageKey = 'report-workspace-panel-sizes-v1';
const workspacePanels = {
 sidebar: {label: '调整右侧栏宽度', target: 'design-inspector', axis: 'x', direction: -1},
 configuration: {label: '调整组件配置区高度', target: 'design-properties', axis: 'y', direction: 1},
 diagnostics: {label: '调整调试区高度', target: 'design-diagnostics', axis: 'y', direction: -1},
};

function workspacePanelProperty(name){
 return '--report-panel-' + name;
}

function renderWorkspaceSplitter(name){
 const {label,target,axis}=workspacePanels[name];
 return `<div class="workspace-splitter" data-panel-resize="${name}" tabindex="0"
  role="separator" aria-orientation="${axis==='x'?'vertical':'horizontal'}"
  aria-controls="${target}" aria-label="${label}" title="${label}，双击恢复默认"></div>`;
}

function workspacePanelSize(target,axis){
 const rect=target.getBoundingClientRect();
 return axis==='x'?rect.width:rect.height;
}

function saveWorkspacePanelSizes(){
 const sizes={};
 for(const name of Object.keys(workspacePanels)){
  const size=parseFloat(document.documentElement.style.getPropertyValue(workspacePanelProperty(name)));
  if(Number.isFinite(size))sizes[name]=size;
 }
 try{localStorage.setItem(workspacePanelStorageKey,JSON.stringify(sizes));}catch{}
}

try{
 const saved=JSON.parse(localStorage.getItem(workspacePanelStorageKey)||'{}');
 for(const name of Object.keys(workspacePanels)){
  if(Number.isFinite(saved[name])&&saved[name]>0){
   document.documentElement.style.setProperty(workspacePanelProperty(name),saved[name]+'px');
  }
 }
}catch{}

function setWorkspacePanelSize(name,target,size){
 const property=workspacePanelProperty(name);
 const style=document.documentElement.style;
 style.setProperty(property,Math.max(1,Math.round(size))+'px');
 const actual=Math.round(workspacePanelSize(target,workspacePanels[name].axis));
 if(actual>0)style.setProperty(property,actual+'px');
}

document.addEventListener('pointerdown',event=>{
 const handle=event.target.closest('[data-panel-resize]');
 if(!handle||event.button!==0||!event.isPrimary)return;
 const name=handle.dataset.panelResize;
 const {target:id,axis,direction}=workspacePanels[name];
 const target=document.getElementById(id);
 const startSize=workspacePanelSize(target,axis);
 const coordinate=e=>axis==='x'?e.clientX:e.clientY;
 const start=coordinate(event);
 event.preventDefault();
 handle.focus({preventScroll:true});
 handle.setPointerCapture(event.pointerId);
 handle.classList.add('is-dragging');
 const listeners=new AbortController();
 let moved=false;
 handle.addEventListener('pointermove',e=>{
  if(e.pointerId!==event.pointerId||!target.isConnected)return;
  const distance=coordinate(e)-start;
  if(!moved&&distance===0)return;
  moved=true;
  setWorkspacePanelSize(name,target,startSize+distance*direction);
 },{signal:listeners.signal});
 handle.addEventListener('lostpointercapture',()=>{
  listeners.abort();
  handle.classList.remove('is-dragging');
  saveWorkspacePanelSizes();
 },{once:true});
});

function resetWorkspacePanel(handle){
 document.documentElement.style.removeProperty(workspacePanelProperty(handle.dataset.panelResize));
 saveWorkspacePanelSizes();
}

document.addEventListener('dblclick',event=>{
 const handle=event.target.closest('[data-panel-resize]');
 if(handle)resetWorkspacePanel(handle);
});

document.addEventListener('keydown',event=>{
 const handle=event.target.closest('[data-panel-resize]');
 if(!handle)return;
 if(event.key==='Enter'){
  event.preventDefault();
  resetWorkspacePanel(handle);
  return;
 }
 const name=handle.dataset.panelResize;
 const {target:id,axis,direction}=workspacePanels[name];
 const keys=axis==='x'?['ArrowLeft','ArrowRight']:['ArrowUp','ArrowDown'];
 const index=keys.indexOf(event.key);
 if(index<0)return;
 event.preventDefault();
 const target=document.getElementById(id);
 setWorkspacePanelSize(name,target,workspacePanelSize(target,axis)+(index===0?-1:1)*16*direction);
 saveWorkspacePanelSizes();
});
