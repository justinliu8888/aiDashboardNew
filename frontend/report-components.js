'use strict';
const REPORT_COMPONENT_TYPES=[['metrics','指标卡'],['gauge','仪表盘'],['line','折线图/面积图'],['bar','柱状图'],['bar-horizontal','条形图'],['pie','饼图'],['donut','环图'],['scatter','散点图/气泡图'],['stacked','堆叠柱图'],['heatmap','热力图'],['sankey','桑基图'],['rose','玫瑰图'],['radar','雷达图'],['funnel','漏斗图'],['table','数据表'],['text','文本'],['image','图片'],['custom','自定义']];
function componentTypeOptions(value='metrics'){return REPORT_COMPONENT_TYPES.map(([v,label])=>`<option value="${v}" ${v===value?'selected':''}>${label}</option>`).join('');}
function validComponentType(type){return REPORT_COMPONENT_TYPES.some(([v])=>v===type);}
function isChartComponent(type){return validComponentType(type)&&!['metrics','table','text','image','custom'].includes(type);}
function withComponentChartOptions(component){
 if(!isChartComponent(component.type))return component;
 const existing=component.options;
 let options=existing&&typeof existing==='object'&&!Array.isArray(existing)?Object.hasOwn(existing,'series')?existing:{...exampleChartOption(component.type),...existing}:exampleChartOption(component.type);
 // §3.3/§3.4：候选只带 series（缺坐标轴）时按图型补默认轴——确定性默认补齐，
 // 试做渲染与画布共享同一行为，避免「series 有了、轴没了」的不可渲染配置。
 if(['line','bar','bar-horizontal','stacked','scatter','heatmap'].includes(component.type)){
  const sample=exampleChartOption(component.type);
  if(!options.xAxis&&sample.xAxis)options={...options,xAxis:sample.xAxis};
  if(!options.yAxis&&sample.yAxis)options={...options,yAxis:sample.yAxis};
 }
 const transparent=JSON.parse(JSON.stringify(options));transparent.backgroundColor='transparent';if(transparent.baseOption&&typeof transparent.baseOption==='object')transparent.baseOption.backgroundColor='transparent';for(const media of Array.isArray(transparent.media)?transparent.media:[])if(media.option&&typeof media.option==='object')media.option.backgroundColor='transparent';
 return {...component,options:transparent};
}
function changeComponentType(component,type){
 if(component.type===type)return;
 for(const view of component.dataBindings?.targets||[])if(!view.path?.length)view.targetType||=component.type;
 component.type=type;delete component.options;delete component.text;delete component.metrics;delete component.table;delete component.custom;delete component.image;
}
function componentExample(s,path=encodeURIComponent(s.id||'component'),depth=0){
 s=materializeBoundComponent(s);
 if(s.type==='custom')return renderCustomComponent(s,path,depth+1);
 if(s.type==='image')return renderImageComponent(s);
 if(s.type==='metrics')return renderMetricsComponent(s);
 if(s.type==='table')return renderTableComponent(s);
 if(s.type==='text')return renderTextComponent(s);
 const name=REPORT_COMPONENT_TYPES.find(([v])=>v===s.type)?.[1]||'图表';
 return `<div class="chart-example" data-chart-type="${esc(s.type)}" data-component-path="${esc(path)}" data-chart-options="${esc(JSON.stringify(s.options||exampleChartOption(s.type)))}" role="img" aria-label="${esc(name)}示例"></div><small class="example-caption">示例数据</small>`;
}
function exampleChartOption(type){
 const colors=['#5b8cff','#44d59a','#ffc46b','#f47e9b','#8ac9fa'],text='#b8c8ef',base={animation:false,backgroundColor:'transparent',color:colors,textStyle:{color:text,fontSize:10},tooltip:{show:false},aria:{enabled:true}};
 const axis={axisLine:{lineStyle:{color:'#354d8b'}},axisTick:{show:false},axisLabel:{color:text,fontSize:9,hideOverlap:true},splitLine:{lineStyle:{color:'#2a417a'}}};
 const cartesian={grid:{left:30,right:12,top:15,bottom:26},xAxis:{...axis,type:'category',data:['周一','周二','周三','周四','周五','周六','周日'],boundaryGap:type!=='line'},yAxis:{...axis,type:'value',splitNumber:3}};
 if(type==='line')return {...base,...cartesian,series:[{type:'line',data:[120,165,140,210,180,245,225],smooth:true,symbolSize:4,lineStyle:{width:2},areaStyle:{opacity:.2}}]};
 if(type==='radar')return {...base,radar:{center:['50%','53%'],radius:'58%',axisName:{color:text,fontSize:9},nameGap:5,indicator:['能效','稳定','负载','可靠','节能'].map(name=>({name,max:100})),splitNumber:3,splitLine:{lineStyle:{color:'#354d8b'}},splitArea:{areaStyle:{color:['#182957','#1b3064']}},axisLine:{lineStyle:{color:'#354d8b'}}},series:[{type:'radar',symbolSize:4,lineStyle:{width:2},areaStyle:{opacity:.3},data:[{name:'运行评分',value:[88,92,72,85,80]}]}]};
 if(type==='funnel')return {...base,series:[{type:'funnel',left:'12%',width:'76%',top:6,bottom:6,minSize:'30%',maxSize:'100%',sort:'descending',gap:3,label:{show:true,position:'inside',color:'#fff',fontSize:9},itemStyle:{borderColor:'#131f4a',borderWidth:1},data:[{name:'接入',value:100},{name:'在线',value:82},{name:'采集',value:65},{name:'分析',value:46},{name:'优化',value:28}]}]};
 if(type==='bar')return {...base,...cartesian,series:[{type:'bar',data:[120,165,140,210,180,245,225],barMaxWidth:22,itemStyle:{borderRadius:[3,3,0,0]}}]};
 if(type==='bar-horizontal')return {...base,grid:{left:35,right:14,top:10,bottom:24},xAxis:{...axis,type:'value',splitNumber:3},yAxis:{...axis,type:'category',data:['冷机 A','冷机 B','冷机 C','水泵 A','风机 A'],axisLabel:{...axis.axisLabel,fontSize:8}},series:[{type:'bar',data:[210,180,245,165,120],barMaxWidth:18,itemStyle:{borderRadius:[0,3,3,0]}}]};
 if(type==='stacked')return {...base,...cartesian,series:[{name:'冷机',type:'bar',stack:'energy',data:[80,100,90,130,110,145,135],barMaxWidth:22},{name:'水泵',type:'bar',stack:'energy',data:[25,40,30,45,40,60,50]},{name:'风机',type:'bar',stack:'energy',data:[15,25,20,35,30,40,40]}]};
 if(type==='gauge')return {...base,series:[{type:'gauge',center:['50%','58%'],radius:'88%',startAngle:210,endAngle:-30,min:0,max:100,splitNumber:4,progress:{show:true,width:12},axisLine:{lineStyle:{width:12,color:[[1,'#2a417a']]}},axisTick:{show:false},splitLine:{length:5,lineStyle:{color:text}},axisLabel:{show:false},pointer:{width:3,length:'52%'},detail:{valueAnimation:false,offsetCenter:[0,'36%'],formatter:'{value}%',color:'#fff',fontSize:20},title:{offsetCenter:[0,'66%'],color:text,fontSize:10},data:[{value:72,name:'负载率'}]}]};
 if(type==='pie'||type==='donut'||type==='rose')return {...base,series:[{type:'pie',radius:type==='rose'?['16%','80%']:type==='donut'?['43%','78%']:['0%','78%'],center:['50%','50%'],roseType:type==='rose'?'area':undefined,label:{show:false},itemStyle:{borderColor:'#131f4a',borderWidth:2},data:[{name:'冷机',value:42},{name:'水泵',value:26},{name:'风机',value:18},{name:'照明',value:9},{name:'其他',value:5}]}]};
 if(type==='scatter')return {...base,grid:cartesian.grid,xAxis:{...axis,type:'value',splitNumber:3},yAxis:{...axis,type:'value',splitNumber:3},series:[{type:'scatter',itemStyle:{opacity:.8},data:[[12,28,10],[23,40,16],[35,32,12],[42,61,24],[51,49,15],[62,78,22],[73,65,14],[85,88,28]].map(([x,y,size])=>({value:[x,y],symbolSize:size}))}]};
 if(type==='heatmap')return {...base,grid:{left:34,right:10,top:8,bottom:26},xAxis:{...axis,type:'category',data:['一','二','三','四','五','六','日'],splitArea:{show:false}},yAxis:{...axis,type:'category',data:['00时','06时','12时','18时']},visualMap:{show:false,min:0,max:100,inRange:{color:['#203574','#3c70d9','#44d59a','#ffc46b']}},series:[{type:'heatmap',data:Array.from({length:28},(_,i)=>[i%7,Math.floor(i/7),(i*37+23)%100]),itemStyle:{borderWidth:2,borderColor:'#131f4a'},label:{show:false}}]};
 if(type==='sankey')return {...base,series:[{type:'sankey',left:8,right:8,top:10,bottom:10,nodeWidth:10,nodeGap:14,draggable:false,emphasis:{disabled:true},label:{color:text,fontSize:9,position:'inside'},lineStyle:{color:'source',opacity:.35,curveness:.5},data:[{name:'市电'},{name:'光伏'},{name:'冷机'},{name:'水泵'},{name:'风机'}],links:[{source:'市电',target:'冷机',value:52},{source:'市电',target:'水泵',value:25},{source:'市电',target:'风机',value:18},{source:'光伏',target:'冷机',value:12},{source:'光伏',target:'水泵',value:8},{source:'光伏',target:'风机',value:6}]}]};
 return base;
}
function drawComponentCharts(root=document){
 if(!window.echarts)return;
 root.querySelectorAll('.chart-example[data-chart-type]').forEach(node=>{
  if(!node.clientWidth||!node.clientHeight)return;
  let chart=echarts.getInstanceByDom(node);
  if(chart){
   // A3/R9：画布可能在供数灌入前后各渲染一次——已有实例时用最新
   // dataset 重设 option（notMerge），保证实例与物化配置一致。
   try{chart.setOption(JSON.parse(node.dataset.chartOptions),{notMerge:true});}catch(error){chart?.dispose();node.textContent='图表配置错误：'+error.message;node.classList.add('chart-render-error');return;}
   chart.resize();return;
  }
  try{chart=echarts.init(node,null,{renderer:'canvas',devicePixelRatio:2});chart.setOption(JSON.parse(node.dataset.chartOptions),{notMerge:true});chartObserver.observe(node);}
  catch(error){chart?.dispose();node.textContent='图表配置错误：'+error.message;node.classList.add('chart-render-error');}
 });
}
function disposeReportCharts(root=document){
 root.querySelectorAll('.chart-example[data-chart-type]').forEach(node=>{chartObserver.unobserve(node);window.echarts?.getInstanceByDom(node)?.dispose();});
}
const chartObserver=new ResizeObserver(entries=>{for(const {target} of entries)if(target.isConnected&&target.clientWidth&&target.clientHeight)window.echarts?.getInstanceByDom(target)?.resize();});
