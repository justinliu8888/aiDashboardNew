// One real-page chain: cancel, network failure, retry, edit, restore, reload.
const {chromium}=require('playwright');
const fs=require('fs');
const path=require('path');
const BASE=(process.env.REPORT_BASE_URL||'http://127.0.0.1:18193/').replace(/\/?$/,'/');
const OUT=process.env.REPORT_SMOKE_OUT||'/tmp/smart-report-a-fix-smoke';
const checks=[];
function check(name,ok,detail){checks.push({name,ok,...(!ok?{detail}:{})});if(!ok)throw new Error(name+': '+JSON.stringify(detail));}
async function read(reportId){return fetch(BASE+'api/reports/'+reportId).then(r=>r.json());}
async function main(){
 fs.mkdirSync(OUT,{recursive:true});
 const template={title:'A repair smoke',accent:'#4272ff',grid:{preset:'4x3',columns:4,rows:3},sections:[{
  id:'comp-a',title:'Binding A',type:'line',layout:{x:0,y:0,w:2,h:1},
  options:{xAxis:{type:'category',data:['A']},yAxis:{type:'value'},series:[{type:'line',data:[1]}]},
  dataSlots:['s1','s2'].map(id=>({id,label:id,description:'',unit:'',persisted:true,shape:'line',valueType:'rows',required:true,format:'text',precision:1})),
  slotReferences:[{path:[],slot:'chart',slotId:'s1',targetType:'line'}],
  dataBindings:{version:2,inputs:[{id:'inp-shared',catalogId:'numeric-aggr',query:{objects:['demo-chiller-a'],point:'temperature',period:'yesterday',interval:'1h',aggregation:'avg',limit:20,scenario:'normal'}}],
   targets:['s1','s2'].map(id=>({path:[],slot:'data:'+id,slotId:id,targetType:'line',inputId:'inp-shared',mapping:{value:'value',reducer:'first'}}))}
 }]};
 const response=await fetch(BASE+'api/reports',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:'A repair smoke',template})});
 if(!response.ok)throw new Error(await response.text());
 const reportId=(await response.json()).reportId;
 const browser=await chromium.launch({channel:'chrome',headless:true});
 const requests=[],pageErrors=[];
 try{
  const page=await browser.newPage({viewport:{width:1600,height:1000}});
  page.on('dialog',d=>d.accept());page.on('pageerror',e=>pageErrors.push(e.message));
  page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/definitions'))requests.push(r.postDataJSON());});
  const nextSave=()=>page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/definitions'),{timeout:10000});
  await page.goto(BASE+'?report='+reportId,{waitUntil:'networkidle'});
  await page.locator('.paper-component[data-select="comp-a"]').click();
  await page.locator('[data-slot-action="open"]').click();
  await page.locator('[data-slot-action="delete"]').click();
  let wait=nextSave();await page.locator('[data-slot-action="save"]').click();
  check('delete requests cleanup', (await wait).status()===422);
  await page.locator('[data-action="cleanup-cancel"]').click();
  let state=await read(reportId);
  check('cancel preserves original bindings',state.version===1&&JSON.stringify(state.template.sections[0].dataBindings)===JSON.stringify(template.sections[0].dataBindings));
  wait=nextSave();await page.locator('[data-action="save"]').click();
  check('save after cancel gets a fresh plan',(await wait).status()===422);
  let failOnce=true;
  const route=async r=>{if(failOnce&&r.request().method()==='POST'){failOnce=false;await r.abort('failed');}else await r.continue();};
  await page.route('**/definitions',route);
  await page.locator('[data-action="cleanup-confirm"]').click();
  await page.waitForFunction(()=>document.querySelector('[data-action="cleanup-confirm"]')?.disabled===false);
  state=await read(reportId);
  check('network failure keeps draft, controls and uncommitted authority',!failOnce&&state.version===1&&await page.locator('[data-action="cleanup-confirm"]').isVisible());
  await page.unroute('**/definitions',route);
  const failedKey=requests.at(-1).requestId;
  wait=nextSave();await page.locator('[data-action="cleanup-confirm"]').click();
  const confirmed=await wait;
  check('real confirm succeeds with the same retry key',confirmed.status()===200&&requests.at(-1).requestId===failedKey,{status:confirmed.status(),body:await confirmed.json()});
  await page.waitForSelector('[data-action="cleanup-confirm"]',{state:'hidden'});
  state=await read(reportId);
  const owner=state.template.sections[0],detached=state.template.detachedBindings||[];
  check('shared input survives and detached material is exact',state.version===2&&owner.dataBindings.targets.length===1&&owner.dataBindings.inputs.length===1&&detached.length===1&&JSON.stringify(detached[0].input)===JSON.stringify(template.sections[0].dataBindings.inputs[0])&&JSON.stringify(detached[0].target)===JSON.stringify(template.sections[0].dataBindings.targets[0]),state);
  await page.screenshot({path:path.join(OUT,'confirmed.png')});
  await page.locator('.paper-component[data-select="comp-a"]').click();
  await page.locator('#component-title').fill('Edited after cleanup');
  wait=nextSave();await page.locator('#property-form button[type="submit"],#property-form button:not([type])').click();
  check('next edit uses committed server baseline',(await wait).status()===200);
  state=await read(reportId);check('next edit is committed',state.version===3&&state.template.sections[0].title==='Edited after cleanup',state.version);
  await page.locator('[data-action="history"]').click();
  wait=nextSave();await page.locator('[data-action="restore"][data-version="1"]').click();
  check('history uses explicit server restore',(await wait).status()===200&&requests.at(-1).restoreOfVersion===1,requests.at(-1));
  await page.waitForSelector('[data-action="restore"]',{state:'hidden'});
  await page.reload({waitUntil:'networkidle'});
  state=await read(reportId);
  check('reload preserves restored source and no detached duplication',state.version===4&&JSON.stringify(state.template.sections[0].dataBindings)===JSON.stringify(template.sections[0].dataBindings)&&(state.template.detachedBindings||[]).length===0,state.version);
  check('no uncaught page errors',pageErrors.length===0,pageErrors);
  await page.screenshot({path:path.join(OUT,'restored.png')});
 }finally{
  await browser.close();
  fs.writeFileSync(path.join(OUT,'results.json'),JSON.stringify({reportId,checks,pageErrors,requests},null,2));
  console.log(JSON.stringify({reportId,checks,pageErrors,outDir:OUT},null,2));
 }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
