'use strict';
const BINDING_OBJECTS=[{id:'demo-chiller-a',name:'冷水机组 A'},{id:'demo-chiller-b',name:'冷水机组 B'},{id:'demo-pump-a',name:'循环水泵 A'}];
const BINDING_POINTS=[{code:'temperature',name:'运行温度',unit:'℃'},{code:'pressure',name:'供液压力',unit:'MPa'},{code:'power',name:'运行功率',unit:'kW'},{code:'state',name:'运行状态',unit:''}];
const BINDING_FIELD_LABELS={id:'标识',name:'名称',objectId:'对象标识',objectName:'对象名称',code:'编码',time:'时间',value:'数值',unit:'单位',status:'状态',x:'横坐标',y:'纵坐标',size:'气泡大小',source:'流向来源',target:'流向目标',category:'分类',v:'均值 / 状态值',xMax:'最大值',n:'最小值',f:'首值',l:'尾值',d:'极差',t:'采样数',dr:'持续时长(ms)',title:'标题',rank:'等级',result:'结果',during:'耗时(ms)',response:'响应',occTime:'发生时间',deTime:'恢复时间',durTime:'持续时长(ms)',unitCount:'机组数',siteCount:'站点数',onlineCount:'在线数',offlineCount:'离线数',faultCount:'故障数',chargeCount:'充电次数',chargeHours:'充电时长(h)',runtimeHours:'累计运行时长(h)',ph:'PH 值',conductivity:'电导率',pressure:'供液压力',tankLevel:'液位高度',phMax:'PH 最大值',phMin:'PH 最小值',phAvg:'PH 平均值',conductivityAvg:'电导率平均值',pressureMax:'稳态压力最大值',event:'事件类型',triggered:'是否触发',dropLiters:'最大减少量(L)',month:'月份',province:'省份',promptTokens:'输入 Token',completionTokens:'输出 Token',totalTokens:'总 Token',latencyMs:'调用耗时(ms)',callStatus:'调用状态',count:'数量',content:'内容',version:'版本',period:'周期',reportType:'报表类型',connectType:'连接类型',recordTime:'记录时间'};

function defaultBindingQuery(catalogId='numeric-aggr'){
 return {objects:[BINDING_OBJECTS[0].id],point:catalogId==='state-window'?'state':'temperature',period:'yesterday',start:'2026-12-01T00:00',end:'2026-12-02T00:00',interval:'1h',aggregation:'avg',status:'all',groupBy:'none',limit:20,reportType:'daily',reportVersion:'latest',scenario:'normal'};
}
function bindingPeriodRange(query){
 // Fixed reference time keeps offline previews reproducible across reloads and exports.
 const end=new Date('2026-12-07T00:00:00+08:00').getTime();
 const days={yesterday:1,last7days:7,last30days:30};
 if(query.period==='custom'){const parse=value=>typeof value==='string'&&/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$/.test(value)?new Date(value+'+08:00').getTime():NaN;return [parse(query.start),parse(query.end)];}
 return [end-(days[query.period]||1)*86400000,end];
}
function bindingTime(ms){return new Date(ms+8*3600000).toISOString().slice(0,19).replace('T',' ');}
function bindingRows(input){
 const q=input.query||{},id=input.catalogId,objects=BINDING_OBJECTS.filter(o=>(q.objects||[]).includes(o.id)),point=BINDING_POINTS.find(p=>p.code===q.point)||BINDING_POINTS[0];
 const [start,end]=bindingPeriodRange(q),stamp=bindingTime(start),period=stamp.slice(0,10),base=objects.map((o,i)=>({objectId:o.id,objectName:o.name,status:i%2===0?'在线':'离线'}));
 const custom=REPORT_DATA_CATALOG.find(c=>c.id===id&&c.userDefined);
 if(custom){
  const schema=custom.fields.map(f=>({key:f.name,label:f.meaning||f.name,type:['number','decimal','integer'].includes(f.type)?'number':f.type==='boolean'?'boolean':'string'}));
  const rows=Array.from({length:3},(_,i)=>Object.fromEntries(custom.fields.map(f=>[f.name,['number','decimal','integer'].includes(f.type)?(i+1)*10:f.type==='boolean'?i%2===0:['datetime','timestamp'].includes(f.type)?stamp:f.type==='array'?'[]':['object','json'].includes(f.type)?'{}':f.meaning+'（样例'+(i+1)+'）'])));
  if(q.groupBy!=='none'&&schema.some(f=>f.key===q.groupBy))return {schema:[{key:'name',label:'分组',type:'string'},{key:'count',label:'记录数量',type:'number'}],rows:q.scenario==='empty'?[]:rows.map(r=>({name:String(r[q.groupBy]),count:1})).slice(0,q.limit),total:3};
  return {schema,rows:q.scenario==='empty'?[]:rows.slice(0,q.limit),total:rows.length};
 }
 let rows=[];
 if(id==='project')rows=[{id:'demo-project-1',name:'华南示例项目'},{id:'demo-project-2',name:'华东示例项目'}];
 else if(id==='object')rows=base.map((r,i)=>({...r,id:r.objectId,name:r.objectName,code:'DEV-'+(i+1),group:1,projId:'demo-project-1'}));
 else if(id==='point')rows=base.flatMap(r=>BINDING_POINTS.map(p=>({...r,code:p.code,name:p.name,unit:p.unit,dataType:p.code==='state'?'E':'D'})));
 else if(['realtime','history','numeric-aggr','state-window'].includes(id)){
  const step=q.interval==='1d'?86400000:q.interval==='10m'?600000:3600000,buckets=id==='realtime'?1:Math.min(48,Math.max(1,Math.ceil((end-start)/step)));
  rows=base.flatMap((r,i)=>Array.from({length:buckets},(_,j)=>{
   const samples=[0,1,2,3].map(k=>Number(((point.code==='pressure'?1.2:point.code==='power'?40:20)+i*2+j*.6+k*.3).toFixed(2)));
   const avg=Number((samples.reduce((a,b)=>a+b,0)/samples.length).toFixed(3)),values={avg,max:Math.max(...samples),min:Math.min(...samples),first:samples[0],last:samples[3],diff:Math.max(...samples)-Math.min(...samples),times:samples.length};
   const stateValue=j%2,value=id==='state-window'||point.code==='state'?stateValue:Number((id==='numeric-aggr'?values[q.aggregation]??avg:avg).toFixed(2));
   const row={...r,time:bindingTime(start+j*step),name:point.name,code:point.code,value,unit:q.aggregation==='times'?'次':point.unit};
   if(id==='numeric-aggr')Object.assign(row,{v:avg,xMax:values.max,n:values.min,f:values.first,l:values.last,d:Number(values.diff.toFixed(2)),t:4});
   if(id==='state-window')Object.assign(row,{v:stateValue,dr:Math.min(step,end-start-j*step),t:1});
   return row;
  }));
 }else if(id==='object-status')rows=base;
 else if(['active-alarm','alarm-history'].includes(id))rows=base.flatMap((r,i)=>[{...r,title:i?'水泵通信异常':'机组温度偏高',rank:i?'一般':'重要',status:q.status==='all'?'发生':q.status,occTime:stamp,deTime:id==='alarm-history'?bindingTime(start+3600000):null,durTime:id==='alarm-history'?3600000:0}]);
 else if(id==='control-log')rows=base.map((r,i)=>({...r,time:stamp,result:i===0,during:120+i*80,response:i===0?'执行成功':'设备未响应'}));
 else if(id==='connection-log')rows=base.map((r,i)=>({...r,recordTime:stamp,connectType:i%2,category:i%2?'连接':'断开'}));
 else if(id==='operation-overview')rows=[{time:stamp,unitCount:95,siteCount:18,onlineCount:74,offlineCount:8,faultCount:13}];
 else if(id==='charging')rows=base.map((r,i)=>({...r,time:stamp,chargeCount:12+i*3,chargeHours:18.5+i*2}));
 else if(id==='device-runtime')rows=base.map((r,i)=>({...r,time:stamp,runtimeHours:680+i*125}));
 else if(id==='liquid-parameters')rows=base.map((r,i)=>({...r,time:stamp,ph:7.1+i*.1,conductivity:260+i*12,pressure:1.3+i*.1,tankLevel:320+i*10}));
 else if(id==='conditional-statistics')rows=base.map((r,i)=>({...r,time:stamp,phMax:7.5+i*.1,phMin:6.8+i*.1,phAvg:7.1+i*.1,conductivityAvg:260+i*12,pressureMax:1.6+i*.1}));
 else if(id==='abnormal-events')rows=base.map((r,i)=>({...r,time:stamp,event:i?'PH 无变化':'液位减少',triggered:true,dropLiters:i?0:4.8}));
 else if(id==='period-summary')rows=Array.from({length:6},(_,i)=>({month:'2026-'+String(i+6).padStart(2,'0'),province:['广东','福建','浙江'][i%3],unitCount:80+i*3,onlineCount:65+i*2,offlineCount:5+i,faultCount:10-i,chargeCount:180+i*15,chargeHours:320+i*20}));
 else if(id==='saved-reports')rows=[{id:'demo-report-1',name:'示例机组运维报表',reportType:q.reportType,period,version:q.reportVersion==='latest'?'v3':q.reportVersion,unitCount:95,onlineCount:74,faultCount:13}];
 else if(id==='ai-call')rows=[{time:stamp,name:'意图识别',promptTokens:620,completionTokens:180,totalTokens:800,latencyMs:1200,callStatus:'success'},{time:stamp,name:'报表设计',promptTokens:1200,completionTokens:560,totalTokens:1760,latencyMs:2400,callStatus:'success'}];
 else if(id==='ai-tool')rows=[{name:'getDevAggr',count:38,result:true},{name:'getRealtimeAlarm',count:16,result:true}];
 else if(id==='performance')rows=[{name:'CPU 使用率',value:38,unit:'%'},{name:'内存使用率',value:62,unit:'%'},{name:'目录空间使用率',value:45,unit:'%'}];
 else if(id==='knowledge')rows=[{id:'demo-doc-1',title:'机组运维规程',version:'v2',content:'定期检查温度、压力与设备告警。'}];
 else rows=base.map((r,i)=>({...r,time:stamp,title:({'object-log':'对象参数变更',notice:'告警通知','operation-log':'参数保存','upload-task':'历史数据导入','report-flow':'报表审批'})[id]||'业务记录',result:i===0,content:i===0?'处理完成':'等待处理',count:i+1}));
 const schema=Object.entries(rows[0]||{}).map(([key,value])=>({key,label:BINDING_FIELD_LABELS[key]||key,type:typeof value==='number'?'number':typeof value==='boolean'?'boolean':'string'}));
 if(q.status!=='all')rows=rows.filter(row=>String(row.status??(row.result?'成功':'失败'))===q.status);
 if(q.groupBy!=='none'&&schema.some(f=>f.key===q.groupBy)){
  const groups=new Map();for(const row of rows){const key=String(row[q.groupBy]??'未知');groups.set(key,(groups.get(key)||0)+1);}
  rows=[...groups].map(([name,count])=>({name,count}));
  return {schema:[{key:'name',label:'分组',type:'string'},{key:'count',label:'记录数量',type:'number'}],rows:q.scenario==='empty'?[]:rows.slice(0,q.limit),total:rows.length};
 }
 const total=rows.length;
 return {schema,rows:q.scenario==='empty'?[]:rows.slice(0,q.limit),total};
}
