'use strict';
let componentResize=null;
function cellIsEmpty(x,y,positions){return Object.values(positions).every(l=>x<l.x||x>=l.x+l.w||y<l.y||y>=l.y+l.h);}
function canvasCells(g,positions={}){
 return Array.from({length:g.columns*g.rows},(_,i)=>{
  const x=i%g.columns,y=Math.floor(i/g.columns),occupied=!cellIsEmpty(x,y,positions),available=!occupied&&!state.confirmed&&!busy;
  return `<div class="canvas-cell" data-occupied="${occupied}" style="grid-column:${x+1};grid-row:${y+1}"><button type="button" class="canvas-add icon" data-action="component-add" data-x="${x}" data-y="${y}" title="新增组件" aria-label="在第${y+1}行第${x+1}列新增组件" ${available?'':'hidden'}>${ico('plus')}</button></div>`;
 }).join('');
}
function selectReportComponent(id){
 if(!getDesignComponent(id)||selected===id)return;
 rememberAssistantUI();cancelComponentResize();selected=id;ensureReportAssistant().selectedId=id;save();
 // G4-T3（20261223）：切组件即切聊天线程——先存旧线程 UI/输入，再绑新线程并
 // 异步拉取该目标的历史（GET 带 targetId；只读，不创建不写入）。
 if(typeof switchComponentThread==='function')switchComponentThread(id);
 // Keep the canvas and its focused nodes intact when changing selection.
 document.querySelectorAll('.paper-component[data-select],.report-heading-component[data-select]').forEach(node=>{
  const active=node.dataset.select===id;node.classList.toggle('selected',active);
  node.querySelectorAll('.selected-tag,.resize-handle').forEach(n=>n.remove());
  if(active){node.querySelector('.component-content').insertAdjacentHTML('afterbegin','<span class="selected-tag">已选中</span>');if(id!==REPORT_HEADING_ID)node.insertAdjacentHTML('beforeend',resizeHandles(id));}
 });
 document.querySelectorAll('.component-choice[data-select],.report-heading-choice[data-select]').forEach(node=>{
  const active=node.dataset.select===id;node.setAttribute('aria-pressed',String(active));node.closest('.component-entry').classList.toggle('active',active);
 });
 refreshComponentInspector();refreshReportAssistant();
}
function openCellComponent(x,y){
 if(state.confirmed||busy||page!=='design')return;
 const g=activeGrid(),positions=layoutPlan(state.template?.sections||[],g).positions;
 if(!Number.isInteger(x)||!Number.isInteger(y)||x<0||y<0||x>=g.columns||y>=g.rows||!cellIsEmpty(x,y,positions)){toast('请选择空白网格');return;}
 modal('新增组件',`<form id="new-component-form" class="new-component-form" data-x="${x}" data-y="${y}" data-version="${state.version}" data-report-id="${esc(state.activeReportId||'')}"><label class="field"><span>标题</span><input name="title" required maxlength="60" placeholder="请输入组件标题"></label><label class="field"><span>展示内容</span><select name="type">${componentTypeOptions()}</select><small class="custom-type-note" hidden>多元自定义</small></label><small>第 ${y+1} 行 · 第 ${x+1} 列</small></form>`,btn('取消','close')+btn('新增组件','component-create','plus',true));
 document.querySelector('.modal').classList.add('component-dialog');
 document.querySelector('#new-component-form input').focus({preventScroll:true});
}
function createCellComponent(form){
 if(state.confirmed||busy)return;
 const x=Number(form.dataset.x),y=Number(form.dataset.y),g=activeGrid(),plan=layoutPlan(state.template?.sections||[],g);
 if(form.dataset.reportId!==(state.activeReportId||'')||Number(form.dataset.version)!==state.version||x<0||y<0||x>=g.columns||y>=g.rows||!cellIsEmpty(x,y,plan.positions)){toast('画布已更新，请重新选择空白网格');close();return;}
 const title=form.elements.title.value.trim(),type=form.elements.type.value;
 if(!title){toast('组件标题不能为空');form.elements.title.focus();return;}
 if(!validComponentType(type))return;
 const t=state.template?clone(state.template):{title:state.policies.find(p=>p.id===state.activeReportId)?.name||'新建报表模板',accent:'#4272ff',grid:g,sections:[]};
 t.sections.forEach(c=>{if(plan.positions[c.id])c.layout={...plan.positions[c.id]};});
 const id='custom-'+crypto.randomUUID();t.sections.push({id,title,type,layout:{x,y,w:1,h:1}});
 commit(t,'新增报表组件：'+title);selected=id;close();render();
 document.querySelector(`.paper-component[data-select="${CSS.escape(id)}"]`)?.focus({preventScroll:true});
 toast('组件已新增');
}
function resizeHandles(id){return !state.confirmed&&!busy&&selected===id?['n','ne','e','se','s','sw','w','nw'].map(edge=>`<button type="button" class="resize-handle handle-${edge}" data-resize="${edge}" data-component-id="${esc(id)}" aria-label="${({n:'上',ne:'右上',e:'右',se:'右下',s:'下',sw:'左下',w:'左',nw:'左上'})[edge]}侧缩放组件" title="拖拽缩放，吸附到网格；方向键微调"></button>`).join(''):'';}
function sameLayout(a,b){return a.x===b.x&&a.y===b.y&&a.w===b.w&&a.h===b.h;}
function boundedResize(start,edge,dx,dy,g){
 let left=start.x,right=start.x+start.w,top=start.y,bottom=start.y+start.h;
 if(edge.includes('e'))right=Math.max(left+1,Math.min(g.columns,right+dx));
 if(edge.includes('w'))left=Math.max(0,Math.min(right-1,left+dx));
 if(edge.includes('s'))bottom=Math.max(top+1,Math.min(g.rows,bottom+dy));
 if(edge.includes('n'))top=Math.max(0,Math.min(bottom-1,top+dy));
 return {x:left,y:top,w:right-left,h:bottom-top};
}
function layoutIsFree(candidate,id,positions){return Object.entries(positions).every(([other,l])=>other===id||candidate.x+candidate.w<=l.x||l.x+l.w<=candidate.x||candidate.y+candidate.h<=l.y||l.y+l.h<=candidate.y);}
function refreshCanvasCellOccupancy(board){
 if(!board)return;const positions={};
 board.querySelectorAll(':scope>.paper-component').forEach(node=>{positions[node.dataset.select]={x:Number(node.style.gridColumnStart)-1,y:Number(node.style.gridRowStart)-1,w:parseInt(node.style.gridColumnEnd.replace('span',''))||1,h:parseInt(node.style.gridRowEnd.replace('span',''))||1};});
 board.querySelectorAll('.canvas-add').forEach(button=>{const occupied=!cellIsEmpty(Number(button.dataset.x),Number(button.dataset.y),positions);button.parentElement.dataset.occupied=String(occupied);button.hidden=occupied||state.confirmed||busy;});
}
function paintResize(node,l,refresh=true){node.style.gridColumn=`${l.x+1}/span ${l.w}`;node.style.gridRow=`${l.y+1}/span ${l.h}`;if(refresh)refreshCanvasCellOccupancy(node.closest('.report-component-grid'));}
function resizeStatus(text){const el=document.querySelector('#canvas-resize-status');if(el)el.textContent=text;}
function cancelComponentResize(){
 cancelComponentDrag();
 const r=componentResize;if(!r)return;componentResize=null;
 paintResize(r.node,r.start);r.node.classList.remove('is-resizing','is-resize-blocked');document.body.classList.remove('resizing-component');
 if(r.handle.hasPointerCapture?.(r.pointerId))r.handle.releasePointerCapture(r.pointerId);
 resizeStatus('已取消缩放');drawCharts();
}
document.addEventListener('pointerdown',event=>{
 const handle=event.target.closest('[data-resize]');if(!handle||event.button!==0||state.confirmed||busy||componentResize)return;
 const id=handle.dataset.componentId,node=handle.closest('.paper-component'),board=node.closest('.report-component-grid'),g=activeGrid();
 const positions=layoutPlan(state.template.sections,g).positions,start=positions[id];if(!start)return;
 const style=getComputedStyle(board),rect=board.getBoundingClientRect();
 componentResize={id,node,handle,pointerId:event.pointerId,start:{...start},last:{...start},positions,g,clientX:event.clientX,clientY:event.clientY,pitchX:(rect.width+parseFloat(style.columnGap))/g.columns,pitchY:(rect.height+parseFloat(style.rowGap))/g.rows,version:state.version,reportId:state.activeReportId};
 event.preventDefault();event.stopPropagation();handle.setPointerCapture(event.pointerId);node.classList.add('is-resizing');document.body.classList.add('resizing-component');resizeStatus(`${start.w}列 × ${start.h}行`);
});
window.addEventListener('pointermove',event=>{
 const r=componentResize;if(!r||r.pointerId!==event.pointerId)return;
 const candidate=boundedResize(r.start,r.handle.dataset.resize,Math.round((event.clientX-r.clientX)/r.pitchX),Math.round((event.clientY-r.clientY)/r.pitchY),r.g);
 const free=layoutIsFree(candidate,r.id,r.positions);r.node.classList.toggle('is-resize-blocked',!free);
 if(free){r.last=candidate;paintResize(r.node,candidate);resizeStatus(`${candidate.w}列 × ${candidate.h}行`);drawCharts();}
 else resizeStatus('与其他组件重叠，已保留最后一个可用尺寸');
});
window.addEventListener('pointerup',event=>{
 const r=componentResize;if(!r||r.pointerId!==event.pointerId)return;
 componentResize=null;r.node.classList.remove('is-resizing','is-resize-blocked');document.body.classList.remove('resizing-component');
 if(r.handle.hasPointerCapture(event.pointerId))r.handle.releasePointerCapture(event.pointerId);
 if(r.version!==state.version||r.reportId!==state.activeReportId||state.confirmed){render();return;}
 if(sameLayout(r.start,r.last)){paintResize(r.node,r.start);resizeStatus('尺寸未改变');return;}
 const t=clone(state.template);t.sections.forEach(c=>{if(r.positions[c.id])c.layout={...r.positions[c.id]};});t.sections.find(c=>c.id===r.id).layout=r.last;
 commit(t,'缩放组件：'+r.last.w+'列 × '+r.last.h+'行');render();resizeStatus('组件尺寸已保存');
});
window.addEventListener('pointercancel',event=>{if(componentResize?.pointerId===event.pointerId)cancelComponentResize();});
window.addEventListener('blur',cancelComponentResize);
document.addEventListener('keydown',event=>{
 if(event.key==='Escape'){cancelComponentResize();return;}
 const handle=event.target.closest('[data-resize]');if(!handle||state.confirmed||busy||!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key))return;
 event.preventDefault();const edge=handle.dataset.resize,id=handle.dataset.componentId,g=activeGrid(),positions=layoutPlan(state.template.sections,g).positions,start=positions[id];
 const dx=event.key==='ArrowLeft'?-1:event.key==='ArrowRight'?1:0,dy=event.key==='ArrowUp'?-1:event.key==='ArrowDown'?1:0;
 const candidate=boundedResize(start,edge,dx,dy,g);if(sameLayout(start,candidate))return;
 if(!layoutIsFree(candidate,id,positions)){resizeStatus('与其他组件重叠，无法调整');return;}
 const t=clone(state.template);t.sections.forEach(c=>{if(positions[c.id])c.layout={...positions[c.id]};});t.sections.find(c=>c.id===id).layout=candidate;commit(t,'键盘缩放组件');render();
 document.querySelector(`[data-resize="${edge}"][data-component-id="${CSS.escape(id)}"]`)?.focus();
});
