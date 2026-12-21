// A批四项复审（20261217）：一次只执行命令指定的场景。
//   node a-cleanup-guards.cjs conflict-baseline    第2关：过期候选绝不换基线强写
//   node a-cleanup-guards.cjs late-response        第3关：迟到响应只能影响原操作
//   node a-cleanup-guards.cjs publication-restore  第4关：发布历史恢复共用确认流程
// 断言失败退出非零；输出请求摘要、前后修订与证据路径。
const {chromium}=require('playwright');
const fs=require('fs');
const path=require('path');
const BASE=(process.env.REPORT_BASE_URL||'http://127.0.0.1:18193/').replace(/\/?$/,'/');
const OUT=process.env.CLEANUP_GUARDS_OUT||'/tmp/a-cleanup-guards';
const CASE=process.argv[2];
if(!['conflict-baseline','late-response','publication-restore'].includes(CASE)){
 console.error('usage: node a-cleanup-guards.cjs <conflict-baseline|late-response|publication-restore>');
 process.exit(2);
}
const checks=[];
function check(name,ok,detail){checks.push({name,ok,...(!ok?{detail:String(detail).slice(0,600)}:{})});
 if(!ok)throw new Error('FAIL '+name+': '+JSON.stringify(String(detail).slice(0,600)));}

// ---- HTTP 夹具（允许用于准备数据与只读核验；被验收行为一律真实页面点击）----
async function api(p,init){const r=await fetch(BASE+p.slice(1),init);const t=await r.text();
 let j=null;try{j=JSON.parse(t);}catch{}
 if(!r.ok)throw new Error('HTTP '+r.status+' '+p+': '+t.slice(0,300));
 return j;}
function baseTemplate(){
 return {title:'清理守卫夹具',accent:'#4272ff',grid:{preset:'4x3',columns:4,rows:3},sections:[
  {id:'comp-a',title:'Binding A',type:'line',layout:{x:0,y:0,w:2,h:1},
   options:{xAxis:{type:'category',data:['A']},yAxis:{type:'value'},series:[{type:'line',data:[1]}]},
   dataSlots:['s1','s2'].map(id=>({id,label:id,description:'',unit:'',persisted:true,shape:'line',valueType:'rows',required:true,format:'text',precision:1})),
   slotReferences:[{path:[],slot:'chart',slotId:'s1',targetType:'line'}],
   dataBindings:{version:2,inputs:[{id:'inp-shared',catalogId:'numeric-aggr',query:{objects:['demo-chiller-a'],point:'temperature',period:'yesterday',interval:'1h',aggregation:'avg',limit:20,scenario:'normal'}}],
    targets:['s1','s2'].map(id=>({path:[],slot:'data:'+id,slotId:id,targetType:'line',inputId:'inp-shared',mapping:{value:'value',reducer:'first'}}))}},
  {id:'comp-b',title:'Plain B',type:'line',layout:{x:2,y:0,w:2,h:1},
   options:{xAxis:{type:'category',data:['B']},yAxis:{type:'value'},series:[{type:'line',data:[2]}]}}]};}
async function seedReport(name,template){
 const j=await api('/api/reports',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({name,template})});
 return j.reportId;}
async function readState(reportId){
 return api('/api/reports/'+reportId+'?user=tester');}
async function httpSave(reportId,template,baseVersion,requestId,extra={}){
 return api('/api/reports/'+reportId+'/definitions',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({template,baseVersion,summary:'夹具保存',requestId,...extra})});}

// ---- 浏览器驱动：真实 Chrome + POST /definitions 捕获 ----
async function withPage(run){
 const browser=await chromium.launch({channel:'chrome',headless:true});
 const requests=[],responses=[],pageErrors=[];
 try{
  const page=await browser.newPage({viewport:{width:1600,height:1000}});
  page.on('dialog',d=>d.accept());
  page.on('pageerror',e=>pageErrors.push(e.message));
  page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/definitions'))
   requests.push({t:Date.now(),body:r.postDataJSON()});});
  page.on('response',async r=>{if(r.request().method()==='POST'&&r.url().endsWith('/definitions'))
   responses.push({t:Date.now(),status:r.status(),requestId:(r.request().postDataJSON()||{}).requestId,
    baseVersion:(r.request().postDataJSON()||{}).baseVersion,
    hasCleanup:!!((r.request().postDataJSON()||{}).bindingCleanup)});});
  await run(page,{requests,responses,pageErrors});
  check('no uncaught page errors',pageErrors.length===0,pageErrors.join(' | '));
 }finally{
  await browser.close();
 }
 return {requests,responses,pageErrors};
}
async function deleteSlotA(page){ // 真实控件：选中 comp-a → 打开槽位编辑器 → 删除 → 保存
 await page.locator('.paper-component[data-select="comp-a"]').click();
 await page.locator('[data-slot-action="open"]').click();
 await page.locator('[data-slot-action="delete"]').click();
}
const nextDefResponse=page=>page.waitForResponse(
 r=>r.request().method()==='POST'&&r.url().endsWith('/definitions'),{timeout:15000});

// ---- 第2关：过期候选绝不换基线强写 ----
async function caseConflictBaseline(){
 fs.mkdirSync(OUT,{recursive:true});
 const template=baseTemplate();
 const reportId=await seedReport('G2-冲突基线-'+Date.now(),template);
 let state=await readState(reportId);
 const v0=state.version;
 const cap=await withPage(async(page,{requests,responses})=>{
  await page.goto(BASE+'?report='+reportId,{waitUntil:'networkidle'});

  // ① 甲基于 v1 删除已绑定槽位 → 422 清单弹窗
  let wait=nextDefResponse(page);
  await deleteSlotA(page);await page.locator('[data-slot-action="save"]').click();
  const planResp=await wait;
  check('step1 delete gets 422 plan',(await planResp.status())===422,await planResp.text());
  await page.screenshot({path:path.join(OUT,'g2-1-plan.png')});
  const planPosts=responses.filter(r=>r.status===422);
  check('step1 exactly one 422 plan request',planPosts.length===1,responses);

  // ② 乙（同一 demo 身份的另一编辑器，经 HTTP）改 comp-b 标题 → 实际保存 v2
  const bState=await readState(reportId);
  const bTemplate=JSON.parse(JSON.stringify(bState.template));
  bTemplate.sections.find(s=>s.id==='comp-b').title='乙的新标题B';
  await httpSave(reportId,bTemplate,bState.version,'g2-eth-b-'+Date.now());
  state=await readState(reportId);
  check('step2 editor B committed v2',state.version===v0+1&&
   state.template.sections.find(s=>s.id==='comp-b').title==='乙的新标题B',state.version);
  const postsBeforeConfirm=responses.length;

  // ③ 甲点击确认旧计划：基线保持 v1 固定值 → 409；绝不出现 v1 候选 + v2 基线的写入
  wait=nextDefResponse(page);
  await page.locator('[data-action="cleanup-confirm"]').click();
  const staleResp=await wait;
  const staleBody=staleResp.request().postDataJSON();
  check('step3 stale confirm keeps fixed v1 baseline',staleBody.baseVersion===v0,staleBody.baseVersion);
  check('step3 stale confirm rejected 409',(await staleResp.status())===409,await staleResp.text());
  await page.waitForFunction(()=>[...document.querySelectorAll('#modal-title')]
   .some(n=>n.textContent==='候选已过期'),null,{timeout:8000});
  await page.screenshot({path:path.join(OUT,'g2-3-stale-modal.png')});
  // 核对/重试阶段所有 POST：没有任何写入成功，数据库保持 v2
  const phase=responses.slice(postsBeforeConfirm);
  check('step3 no successful write during recheck phase',phase.every(r=>r.status!==200),phase);
  state=await readState(reportId);
  check('step3 db stays v2 before re-edit',state.version===v0+1&&
   JSON.stringify(state.template.sections[0].dataBindings)===JSON.stringify(template.sections[0].dataBindings),
   state.version);

  // ④ 点「查看最新版本并重新编辑」→ 载入 v2；重新删除 → 新计划 → 真实确认 → v3
  await page.locator('[data-action="cleanup-reopen-latest"]').click();
  await page.waitForFunction(()=>document.querySelector('#overlay')?.hidden===true,null,{timeout:8000});
  await page.locator('.paper-component[data-select="comp-a"]').waitFor({timeout:8000});
  let wait2=nextDefResponse(page);
  await deleteSlotA(page);await page.locator('[data-slot-action="save"]').click();
  const plan2Resp=await wait2;
  check('step4 replan on v2 gets 422',(await plan2Resp.status())===422,await plan2Resp.text());
  check('step4 replan request uses v2 baseline',plan2Resp.request().postDataJSON().baseVersion===v0+1,
   plan2Resp.request().postDataJSON().baseVersion);
  await page.screenshot({path:path.join(OUT,'g2-4-newplan.png')});
  let wait3=nextDefResponse(page);
  await page.locator('[data-action="cleanup-confirm"]').click();
  const okResp=await wait3;
  check('step4 confirm on new plan succeeds',(await okResp.status())===200,await okResp.text());
  await page.waitForSelector('[data-action="cleanup-confirm"]',{state:'hidden',timeout:8000});
  await page.screenshot({path:path.join(OUT,'g2-5-v3.png')});

  // ⑤ 权威核验：v3 同时保留乙的新标题、甲的删除、完整 detached 恰一份
  state=await readState(reportId);
  const a=state.template.sections.find(s=>s.id==='comp-a');
  const b=state.template.sections.find(s=>s.id==='comp-b');
  const detached=state.template.detachedBindings||[];
  check('step5 v3 committed',state.version===v0+2,state.version);
  check('step5 B title preserved',b.title==='乙的新标题B',b.title);
  // 页面槽位编辑器只删 s1：共享 input 与 s2 的 target 保留（同既有 T9/smoke 口径）
  check('step5 A deletion preserved (s1 removed, shared input + s2 target kept)',
   a.dataBindings&&a.dataBindings.targets.length===1&&a.dataBindings.targets[0].slotId==='s2'&&
   a.dataBindings.inputs.length===1&&(a.dataSlots||[]).length===1&&a.dataSlots[0].id==='s2',
   JSON.stringify(a.dataBindings||{}).slice(0,200));
  check('step5 detached exactly one complete',detached.length===1&&
   detached[0].target&&detached[0].input&&detached[0].target.slotId==='s1'&&
   JSON.stringify(detached[0].input)===JSON.stringify(template.sections[0].dataBindings.inputs[0])&&
   JSON.stringify(detached[0].target)===JSON.stringify(template.sections[0].dataBindings.targets[0]),
   JSON.stringify(detached).slice(0,300));
 });

 // 轻量对照（confirm/reopen 只推进 rowVersion）：T6 HTTP 节点已覆盖
 // （tests/test_latest_design_save.py::test_a5_binding_cleanup_http），此处不再重复。
 const final=await readState(reportId);
 console.log(JSON.stringify({case:CASE,reportId,revisionBefore:v0,revisionAfter:final.version,
  posts:cap.responses,checks,evidence:OUT},null,2));
}

// ---- 第3关：迟到响应只能影响原操作 ----
// 用 route.fetch() 截住甲请求已获得的真实 422 回包（不 sleep、不伪造），切页后放行。
async function caseLateResponse(){
 fs.mkdirSync(OUT,{recursive:true});
 const tA=baseTemplate();
 const idA=await seedReport('G3-迟到A-'+Date.now(),tA);
 const tB=baseTemplate();
 tB.title='报表B';tB.sections.find(s=>s.id==='comp-b').title='B原始标题';
 const idB=await seedReport('G3-迟到B-'+Date.now(),tB);
 const st0=await readState(idA);
 const v0=st0.version;
 const cap=await withPage(async(page,{requests,responses})=>{
  // 拦截器：armed 时截住第一个 POST /definitions 的真实回包（不投递），其余放行
  let armed=null;
  await page.route('**/definitions',async route=>{
   const req=route.request();
   if(req.method()==='POST'&&armed){
    const resp=await route.fetch();          // 真实服务端回包（422）
    armed({route,resp});armed=null;          // 扣下回包，等放行指令
    return;
   }
   await route.continue();
  });
  const openReport=async id=>{
   await page.locator('[data-nav="policy"]').click();
   await page.locator(`[data-action="demo"][data-id="${id}"]`).click();
   await page.locator('.paper-component[data-select="comp-a"]').waitFor({timeout:15000});
  };
  const hold=async action=>{ // 触发动作并扣下其真实 422 回包
   const heldP=new Promise(res=>{armed=res;});
   await action();
   return heldP;
  };
  await page.goto(BASE+'?report='+idA,{waitUntil:'networkidle'});

  // —— 分支1：A → B ——
  const held=await hold(async()=>{
   await deleteSlotA(page);
   await page.locator('[data-slot-action="save"]').click();
  });
  check('branch1 dialog withheld while response held',
   !(await page.locator('[data-action="cleanup-confirm"]').isVisible().catch(()=>false)),'dialog visible?');
  await openReport(idB);                     // 页内真实入口：列表卡片切到 B
  const reqsBefore=requests.length;          // 按“请求发出时刻”划窗（放行的旧回包不算 B 的新请求）
  await held.route.fulfill({response:held.resp});   // 放行迟到 422
  await page.waitForTimeout(500);            // 等迟到回调处理完再断言（非时序依赖）
  check('branch1 late 422 does not open dialog on B',
   !(await page.locator('[data-action="cleanup-confirm"]').isVisible().catch(()=>false)),'dialog opened on B');
  check('branch1 B scene intact',
   await page.locator('.paper-component[data-select="comp-b"]').isVisible(),'B scene changed');
  const postsB=requests.slice(reqsBefore);
  check('branch1 no write requests from B',postsB.length===0,
   postsB.map(p=>JSON.stringify(p.body).slice(0,160)).join(' | '));
  await page.screenshot({path:path.join(OUT,'g3-branch1-B.png')});

  // —— 分支2：A → B → A（新代次）——
  await openReport(idA);                     // 旧代次 A：再触发一次删除保存并扣下
  const held2=await hold(async()=>{
   await deleteSlotA(page);
   await page.locator('[data-slot-action="save"]').click();
  });
  await openReport(idB);                     // A → B（代次+1）
  await openReport(idA);                     // B → 新 A（代次再+1：A→B→A 属新代次）
  const stNew=await readState(idA);
  check('branch2 re-opened A at same revision',stNew.version===v0,stNew.version);
  // 在新 A 建立自己的现场：改 comp-b 标题并实际提交（200）
  let waitOk=nextDefResponse(page);
  await page.locator('.paper-component[data-select="comp-b"]').click();
  await page.locator('#component-title').fill('新A现场的标题');
  await page.locator('#property-form button[type="submit"],#property-form button:not([type])').first().click();
  const okScene=await waitOk;
  check('branch2 new-A scene committed (200)',(await okScene.status())===200,await okScene.text());
  const reqsBefore2=requests.length;
  await held2.route.fulfill({response:held2.resp}); // 放行旧代次 422
  await page.waitForTimeout(500);
  check('branch2 old plan must not appear/replace new scene',
   !(await page.locator('[data-action="cleanup-confirm"]').isVisible().catch(()=>false)),'old dialog appeared');
  check('branch2 new scene intact after release',
   (await page.locator('#component-title').inputValue())==='新A现场的标题','scene replaced');
  const posts2=requests.slice(reqsBefore2);
  check('branch2 no writes triggered by late response',posts2.length===0,
   posts2.map(p=>JSON.stringify(p.body).slice(0,160)).join(' | '));
  await page.screenshot({path:path.join(OUT,'g3-branch2-newA.png')});
  // 新 A 的正常操作在放行后仍可提交
  let wait=nextDefResponse(page);
  await page.locator('[data-action="save"]').click();
  const ok=await wait;
  check('branch2 normal save on new A still works',(await ok.status())===200,await ok.text());
 });
 const stFinal=await readState(idA);
 const stBFinal=await readState(idB);
 // 场景提交(v0+1)之后：放行旧回包零写入、收尾 noop 保存不升版
 check('final A revision is scene save only (late release + noop added nothing)',
  stFinal.version===v0+1,stFinal.version);
 check('final A keeps new scene title',stFinal.template.sections.find(s=>s.id==='comp-b').title==='新A现场的标题',
  stFinal.template.sections.find(s=>s.id==='comp-b').title);
 check('final A keeps original bindings (held deletion discarded)',
  JSON.stringify(stFinal.template.sections[0].dataBindings)===JSON.stringify(tA.sections[0].dataBindings),
  JSON.stringify(stFinal.template.sections[0].dataBindings).slice(0,200));
 check('final B untouched',stBFinal.version===1&&stBFinal.template.sections.find(s=>s.id==='comp-b').title==='B原始标题',
  stBFinal.version);
 console.log(JSON.stringify({case:CASE,reportA:idA,reportB:idB,revisionBefore:v0,
  revisionAfterA:stFinal.version,posts:cap.responses,checks,evidence:OUT},null,2));
}
// ---- 第4关：发布历史恢复共用确认流程 ----
async function casePublicationRestore(){
 fs.mkdirSync(OUT,{recursive:true});
 // 夹具：v1=源版（无绑定）→ v2=当前版（有绑定）→ HTTP 发布 v2（激活+启用）
 const t1=baseTemplate();
 delete t1.sections[0].dataSlots;delete t1.sections[0].slotReferences;delete t1.sections[0].dataBindings;
 const id=await seedReport('G4-发布恢复-'+Date.now(),t1);
 const st1=await readState(id);
 const t2=JSON.parse(JSON.stringify(st1.template));
 t2.sections[0].dataSlots=['s1','s2'].map(x=>({id:x,label:x,description:'',unit:'',persisted:true,shape:'line',valueType:'rows',required:true,format:'text',precision:1}));
 t2.sections[0].slotReferences=[{path:[],slot:'chart',slotId:'s1',targetType:'line'}];
 t2.sections[0].dataBindings={version:2,inputs:[{id:'inp-shared',catalogId:'numeric-aggr',query:{objects:['demo-chiller-a'],point:'temperature',period:'yesterday',interval:'1h',aggregation:'avg',limit:20,scenario:'normal'}}],
  targets:['s1','s2'].map(x=>({path:[],slot:'data:'+x,slotId:x,targetType:'line',inputId:'inp-shared',mapping:{value:'value',reducer:'first'}}))};
 await httpSave(id,t2,st1.version,'g4-bind-'+Date.now());
 const st2=await readState(id);
 const v2=st2.version;
 const pub=await api('/api/reports/'+id+'/publications?user=tester',{method:'POST',
  headers:{'Content-Type':'application/json'},
  body:JSON.stringify({designVersion:v2,comment:'G4夹具发布',activate:true,enable:true,sampleMode:false})});
 check('fixture published v2 activated',pub.designVersion===v2&&pub.active===true,pub);
 const pointerBefore=await api('/api/reports/'+id+'/publications?user=tester');
 const cap=await withPage(async(page,{requests,responses})=>{
  await page.goto(BASE+'?report='+id,{waitUntil:'networkidle'});
  const openHistory=async()=>{ // 真实入口：列表行「版本历史」→ 设计历史 tab
   await page.locator('[data-nav="policy"]').click();
   await page.locator(`[data-publication-action="history"][data-report="${id}"]`).click();
   await page.locator('[data-publication-action="restore"][data-report="'+id+'"][data-version="1"]')
    .waitFor({timeout:10000});
  };
  const clickRestoreV1=async()=>{ // 恢复弹窗（确认对话框）
   await page.locator(`[data-publication-action="restore"][data-report="${id}"][data-version="1"]`).click();
   await page.locator('[data-publication-action="confirm"]').waitFor({timeout:8000});
  };

  // ① 面板点恢复 v1 → 确认 → 服务端清理清单弹窗出现
  await openHistory();
  await clickRestoreV1();
  let wait=nextDefResponse(page);
  await page.locator('[data-publication-action="confirm"]').click();
  const planResp=await wait;
  check('step1 restore triggers 422 cleanup plan',(await planResp.status())===422,
   await planResp.text());
  check('step1 restore request carries restoreOfVersion=1 & fixed baseline',
   planResp.request().postDataJSON().restoreOfVersion===1&&
   planResp.request().postDataJSON().baseVersion===v2,planResp.request().postDataJSON());
  await page.waitForFunction(()=>!!document.querySelector('[data-action="cleanup-confirm"]'),null,{timeout:8000});
  await page.screenshot({path:path.join(OUT,'g4-1-plan.png')});

  // ② 取消 → 无写入：版本与绑定不变
  await page.locator('[data-action="cleanup-cancel"]').click();
  await page.waitForFunction(()=>document.querySelector('#overlay')?.hidden===true,null,{timeout:8000});
  let st=await readState(id);
  check('step2 cancel keeps version & bindings',st.version===v2&&
   JSON.stringify(st.template.sections[0].dataBindings)===JSON.stringify(t2.sections[0].dataBindings),st.version);

  // ③ 再发起并真实点击确认 → 200：restored_from=源版；发布指针与开关前后相同
  await page.locator(`[data-publication-action="history"][data-report="${id}"]`).click();
  await page.locator(`[data-publication-action="restore"][data-report="${id}"][data-version="1"]`).waitFor({timeout:8000});
  await clickRestoreV1();
  wait=nextDefResponse(page);
  await page.locator('[data-publication-action="confirm"]').click();
  await page.waitForFunction(()=>!!document.querySelector('[data-action="cleanup-confirm"]'),null,{timeout:8000});
  wait=nextDefResponse(page);
  await page.locator('[data-action="cleanup-confirm"]').click();
  const okResp=await wait;
  const okBody=await okResp.json();
  check('step3 confirm resend succeeds',(await okResp.status())===200,JSON.stringify(okBody).slice(0,200));
  check('step3 confirm resend keeps restoreOfVersion=1',
   okResp.request().postDataJSON().restoreOfVersion===1&&
   okResp.request().postDataJSON().bindingCleanup?.confirmed===true,okResp.request().postDataJSON());
  await page.waitForTimeout(500);
  st=await readState(id);
  const v3=st.version;
  // 权威核对：新增修订的 restoredFrom 等于源版 v1
  const rev=await api('/smartReport/design/revision/get?report_id='+id+'&revision='+v3+'&user=tester');
  check('step3 new revision restoredFrom=source v1',v3===v2+1&&rev.data&&rev.data.restoredFrom===1,
   JSON.stringify({version:v3,restoredFrom:rev.data&&rev.data.restoredFrom}));
  // 恢复后绑定实质移除：targets/inputs 清空、无槽位/引用，detached 两份完整
  // （容器保留与既有 T9/smoke 契约一致）
  const ra=st.template.sections[0];
  const det=st.template.detachedBindings||[];
  check('step3 source bindings removed after restore',
   (!ra.dataBindings||((ra.dataBindings.targets||[]).length===0&&(ra.dataBindings.inputs||[]).length===0))
   &&(ra.dataSlots||[]).length===0&&(ra.slotReferences||[]).length===0
   &&det.length===2&&det.every(d=>d.input&&d.target),
   JSON.stringify({db:ra.dataBindings,det:det.length}).slice(0,200));
  const pointerAfter=await api('/api/reports/'+id+'/publications?user=tester');
  check('step3 publication pointer & enabled unchanged',
   JSON.stringify(pointerBefore)===JSON.stringify(pointerAfter),
   JSON.stringify({before:pointerBefore,after:pointerAfter}).slice(0,300));
  await page.screenshot({path:path.join(OUT,'g4-3-restored.png')});

  // ④ 打开恢复弹窗后另一客户端推进版本：旧弹窗必须拒绝、无额外修订
  await page.locator(`[data-publication-action="history"][data-report="${id}"]`).click();
  await page.locator(`[data-publication-action="restore"][data-report="${id}"][data-version="1"]`).waitFor({timeout:8000});
  await clickRestoreV1(); // ctx.version=v3 固化
  const st3=await readState(id);
  const t4=JSON.parse(JSON.stringify(st3.template));
  t4.sections[1].title='另一客户端推进';
  await httpSave(id,t4,st3.version,'g4-race-'+Date.now());   // 并发推进到 v4
  wait=nextDefResponse(page);
  await page.locator('[data-publication-action="confirm"]').click();
  const stale=await wait;
  check('step4 stale restore rejected',(await stale.status())===409,await stale.text());
  await page.waitForFunction(()=>/设计历史已变化/.test(
   document.querySelector('#publication-error')?.textContent||''),null,{timeout:8000});
  const errText=await page.locator('#publication-error').textContent();
  check('step4 error shown in original dialog',/设计历史已变化/.test(errText),errText);
  st=await readState(id);
  check('step4 no extra revision (stays v4)',st.version===v3+1,st.version);
  const pointerFinal=await api('/api/reports/'+id+'/publications?user=tester');
  check('step4 pointer still unchanged',JSON.stringify(pointerBefore)===JSON.stringify(pointerFinal),
   JSON.stringify(pointerFinal).slice(0,200));
  await page.screenshot({path:path.join(OUT,'g4-4-stale.png')});
 });
 const stFinal=await readState(id);
 console.log(JSON.stringify({case:CASE,reportId:id,v2,v3:stFinal.version,
  posts:cap.responses,checks,evidence:OUT},null,2));
}

(async()=>{
 try{
  if(CASE==='conflict-baseline')await caseConflictBaseline();
  else if(CASE==='late-response')await caseLateResponse();
  else await casePublicationRestore();
 }catch(e){
  fs.mkdirSync(OUT,{recursive:true});
  fs.writeFileSync(path.join(OUT,`results-${CASE}.json`),JSON.stringify({case:CASE,checks,error:e.message},null,2));
  console.error(e.message);console.error(JSON.stringify(checks,null,2));process.exitCode=1;
 }
})();
