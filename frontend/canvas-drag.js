'use strict';
let componentDrag=null,ignoreDragClick=false;
function orderedMoveLayout(id,target,positions,g){
 const placed={[id]:{...target}},order=Object.keys(positions).filter(key=>key!==id).sort((a,b)=>positions[a].y-positions[b].y||positions[a].x-positions[b].x);
 let cursor=0;
 // Reserve the dragged footprint, then pack others in their original visual order.
 for(const key of order){
  const size=positions[key];let found=null;
  for(let i=cursor;i<g.columns*g.rows;i++){
   const l={x:i%g.columns,y:Math.floor(i/g.columns),w:size.w,h:size.h};
   if(l.x+l.w<=g.columns&&l.y+l.h<=g.rows&&layoutIsFree(l,key,placed)){found=l;cursor=i+1;break;}
  }
  if(!found)return null;placed[key]=found;
 }
 return placed;
}
function paintMoveLayout(r,positions){for(const [id,node] of Object.entries(r.nodes))if(positions[id])paintResize(node,positions[id],false);refreshCanvasCellOccupancy(r.node.closest('.report-component-grid'));}
function releaseComponentDrag(r){
 componentDrag=null;cancelAnimationFrame(r.frame);r.node.classList.remove('is-dragging','is-drag-blocked');document.body.classList.remove('dragging-component');
 if(r.node.hasPointerCapture?.(r.pointerId))r.node.releasePointerCapture(r.pointerId);
 if(r.started){ignoreDragClick=true;setTimeout(()=>ignoreDragClick=false,0);}
}
function cancelComponentDrag(){
 const r=componentDrag;if(!r)return;
 paintMoveLayout(r,r.positions);releaseComponentDrag(r);
 if(r.started)resizeStatus('已取消移动');
}
function updateComponentDrag(r){
 const candidate={...r.start,x:Math.max(0,Math.min(r.g.columns-r.start.w,r.start.x+Math.round((r.clientX-r.originX+r.host.scrollLeft-r.scrollLeft)/r.pitchX))),y:Math.max(0,Math.min(r.g.rows-r.start.h,r.start.y+Math.round((r.clientY-r.originY+r.host.scrollTop-r.scrollTop)/r.pitchY)))};
 if(r.candidate&&sameLayout(r.candidate,candidate))return;r.candidate=candidate;
 const plan=sameLayout(candidate,r.start)?r.positions:orderedMoveLayout(r.id,candidate,r.positions,r.g);
 r.valid=!!plan;r.node.classList.toggle('is-drag-blocked',!plan);
 if(plan){r.plan=plan;paintMoveLayout(r,plan);resizeStatus(`第 ${candidate.y+1} 行 · 第 ${candidate.x+1} 列`);}
 else resizeStatus('当前位置无法容纳全部组件');
}
function scrollComponentDrag(){
 const r=componentDrag;if(!r?.started)return;
 const b=r.host.getBoundingClientRect(),speed=(p,min,max)=>p<min+30?-Math.min(16,(min+30-p)/2):p>max-30?Math.min(16,(p-max+30)/2):0;
 r.host.scrollBy(speed(r.clientX,b.left,b.right),speed(r.clientY,b.top,b.bottom));updateComponentDrag(r);
 r.frame=requestAnimationFrame(scrollComponentDrag);
}
document.addEventListener('pointerdown',event=>{
 const node=event.target.closest('.paper-component.selected');
 if(!node||event.button!==0||event.pointerType!=='mouse'||state.confirmed||busy||componentResize||componentDrag||event.target.closest('button,input,select,textarea,a,[data-resize],.custom-item'))return;
 const id=node.dataset.select,g=activeGrid(),positions=layoutPlan(state.template.sections,g).positions,start=positions[id];if(!start||Object.keys(positions).length!==state.template.sections.length)return;
 const board=node.closest('.report-component-grid'),style=getComputedStyle(board),rect=board.getBoundingClientRect(),host=node.closest('.preview-host');if(!host)return;
 const nodes=Object.fromEntries([...board.querySelectorAll('.paper-component')].map(n=>[n.dataset.select,n]));
 componentDrag={id,node,nodes,g,positions,start:{...start},plan:positions,valid:true,started:false,pointerId:event.pointerId,originX:event.clientX,originY:event.clientY,clientX:event.clientX,clientY:event.clientY,host,scrollLeft:host.scrollLeft,scrollTop:host.scrollTop,pitchX:(rect.width+parseFloat(style.columnGap))/g.columns,pitchY:(rect.height+parseFloat(style.rowGap))/g.rows,version:state.version,reportId:state.activeReportId};
 node.focus({preventScroll:true});event.preventDefault();
});
window.addEventListener('pointermove',event=>{
 const r=componentDrag;if(!r||r.pointerId!==event.pointerId)return;r.clientX=event.clientX;r.clientY=event.clientY;
 if(!r.started){
  if(Math.hypot(r.clientX-r.originX,r.clientY-r.originY)<5)return;
  r.started=true;r.node.setPointerCapture(r.pointerId);r.node.classList.add('is-dragging');document.body.classList.add('dragging-component');r.frame=requestAnimationFrame(scrollComponentDrag);
 }
 event.preventDefault();updateComponentDrag(r);
});
window.addEventListener('pointerup',event=>{
 const r=componentDrag;if(!r||r.pointerId!==event.pointerId)return;
 if(!r.started){releaseComponentDrag(r);return;}
 if(!r.valid||sameLayout(r.start,r.candidate)||state.confirmed||busy||state.version!==r.version||state.activeReportId!==r.reportId){cancelComponentDrag();return;}
 const t=clone(state.template);t.sections.forEach(c=>c.layout={...r.plan[c.id]});t.sections.sort((a,b)=>a.layout.y-b.layout.y||a.layout.x-b.layout.x);
 releaseComponentDrag(r);commit(t,'移动组件并自动重排');render();
 document.querySelector(`.paper-component[data-select="${CSS.escape(r.id)}"]`)?.focus({preventScroll:true});resizeStatus('组件位置已保存');
});
window.addEventListener('pointercancel',event=>{if(componentDrag?.pointerId===event.pointerId)cancelComponentDrag();});
window.addEventListener('blur',cancelComponentDrag);
document.addEventListener('keydown',event=>{if(event.key==='Escape')cancelComponentDrag();});
document.addEventListener('click',event=>{if(ignoreDragClick){ignoreDragClick=false;event.preventDefault();event.stopImmediatePropagation();}},true);
document.addEventListener('dragstart',event=>{if(event.target.closest('.paper-component.selected'))event.preventDefault();});
