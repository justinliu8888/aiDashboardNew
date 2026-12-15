'use strict';

// Catalog metadata only. No requests or report calculations run in this prototype.
const REPORT_DATA_ROOTS=[{id:'general',name:'通用业务'},{id:'composite',name:'自定义业务'}];
const catalogField=(name,type,meaning,unit='--')=>({name,type,meaning,unit});
const reportCatalogItem=(id,root,name,category,description,apis,dimensions,usage,limits,fields)=>({id,root,name,category,description,apis,dimensions,usage,limits,fields});
const REPORT_DATA_CATALOG=[
 reportCatalogItem('project','general','项目档案','基础档案','项目基本信息与项目范围。',
  ['POST /project/list','GET /project/get'],['项目'],['项目概况','项目间对比'],['项目统计需关联对象档案；列表查询使用分页。'],[
   catalogField('id','string','项目标识'),catalogField('name','string','项目名称')]),
 reportCatalogItem('object','general','对象档案与层级','基础档案','站点、系统、空间、设备和虚拟对象及其归属关系。',
  ['POST /instobject/list','GET /instobject/get','GET /instobject/tree/getChildren','GET /instobject/getDescendant'],['项目','对象分类','对象模板','层级关系'],['设备台账','站点分布','分类统计'],['分类、模板、项目和关系需按实际配置解析；数量统计不是独立汇总接口。'],[
   catalogField('id','string','对象标识'),catalogField('name','string','对象名称'),catalogField('code','string','对象编码'),catalogField('group','integer','对象分组类型'),catalogField('cateId / modelId / projId','string','分类、模板和项目标识'),catalogField('relas','array','对象关系')]),
 reportCatalogItem('point','general','属性与测点目录','基础档案','测点名称、编码、类型、单位、枚举及数据来源。',
  ['POST /instproperty/list','GET /instproperty/get'],['对象','属性模板','指标类型','数据来源'],['测点清单','指标选择','单位与状态解释'],['source 区分输入、采集和计算；数据类型与指标类型不可混用。'],[
   catalogField('instId / code','string','所属对象与测点编码'),catalogField('name','string','测点名称'),catalogField('dataType','string','D 数值、E 枚举、T 文本等'),catalogField('propTypeBasic / propType','string','指标大类和小类'),catalogField('unit','string','测点单位'),catalogField('valueMap / range / source','mixed','枚举、范围和数据来源')]),
 reportCatalogItem('realtime','general','实时测点数据','运行数据','按指定对象和测点获取当前值、时间和告警信息。',
  ['POST /realD/get'],['对象','测点'],['实时指标卡','仪表盘','实时数据表'],['优先指定当前组件需要的测点，避免读取整个对象的全部实时值；缺失值不能按 0 处理。'],[
   catalogField('对象 / 测点','string','数据所属对象和指标'),catalogField('当前值','mixed','当前采样值','随测点'),catalogField('采样时间','timestamp','最近采样时间'),catalogField('告警状态','integer','测点当前告警标识')]),
 reportCatalogItem('object-status','general','当前对象状态','运行数据','实时对象缓存中的当前状态。',
  ['POST /realD/status'],['对象'],['在线状态概览','当前状态分布'],['当前快照不是历史状态占比；正常、故障、危险等业务分类需统一映射，不能直接推导健康评分。'],[
   catalogField('objects[].id','string','对象标识'),catalogField('objects[].status','integer','对象实时状态')]),
 reportCatalogItem('history','general','历史测点数据','运行数据','指定时间范围内的测点历史序列。',
  ['POST /his/query/history','POST /his/query/history/forTool'],['对象','测点','开始时间','结束时间'],['趋势曲线','历史明细','周期对比'],['支持时间对齐；补值必须与原始采样区分。MCP getDevHis 单次最大时间范围为 24 小时，不能视作 HTTP 历史接口的统一限制。'],[
   catalogField('测点标识','string','oid.code 或查询解析后的点位'),catalogField('采样时间','timestamp','历史采样时间'),catalogField('采样值','mixed','历史测点值','随测点')]),
 reportCatalogItem('numeric-aggr','general','数值聚合数据','运行数据','按时间窗口进行数值聚合。',
  ['POST /his/query/aggr'],['对象','测点','时间范围','聚合周期'],['日周月趋势','峰谷分析','统计表'],['diff 实际是窗口最大值减最小值，不是尾值减首值；times 是采样数，不是启停次数。MCP getDevAggr 最大时间范围为 365 天。'],[
   catalogField('tm','datetime','聚合窗口时间'),catalogField('v / x / n','number','均值 / 最大值 / 最小值','随测点'),catalogField('f / l','number','首值 / 尾值','随测点'),catalogField('d','number','极差（MAX - MIN）','随测点'),catalogField('t','integer','采样数量','次')]),
 reportCatalogItem('state-window','general','枚举状态区间','运行数据','枚举类型按状态窗口返回状态及持续时间。',
  ['POST /his/query/aggr'],['对象','枚举测点','时间范围','状态值'],['启停时段','运行时长','历史状态占比'],['仅枚举类型走状态窗口；统计时需处理时间范围边界和缺失区间；启停次数需按状态迁移判定。'],[
   catalogField('v','number','枚举状态值'),catalogField('tm','datetime','状态区间开始时间'),catalogField('e','timestamp','状态区间结束时间','ms'),catalogField('dr','integer','状态持续时长','ms'),catalogField('t','integer','窗口采样数量','次')]),
 reportCatalogItem('active-alarm','general','当前告警','事件记录','当前告警及其关联对象、等级、状态和确认信息。',
  ['POST /alarmactive/list','GET /alarmactive/get'],['对象','告警类型','告警等级','状态'],['当前告警清单','告警等级分布'],['列表统计应遍历完整分页；MCP getRealtimeAlarm 最多返回 100 条明细，不能据此计算全量分布。'],[
   catalogField('objectId / instId','string','关联对象和实例'),catalogField('title / content','string','告警标题与描述'),catalogField('typeId / rankId','string','类型和等级'),catalogField('occTime / status','mixed','发生时间和状态'),catalogField('cfmTime / cfmUser','mixed','确认时间与确认人')]),
 reportCatalogItem('alarm-history','general','历史告警与处理记录','事件记录','告警发生、恢复、持续和确认的历史记录及处理日志。',
  ['POST /alarmhistory/list','GET /alarmhistory/get','POST /alarmlog/list'],['对象','时间范围','类型','等级'],['告警明细','故障分析','告警排行'],['告警次数、恢复耗时和排行需要汇总计算；MTBF、MTTR 需定义故障与维修口径，不能直接用所有告警代替。'],[
   catalogField('objectId / title','string','告警对象与标题'),catalogField('occTime / deTime','timestamp','发生与恢复时间'),catalogField('durTime','integer','告警持续时长'),catalogField('occValue / deValue','string','发生与恢复值'),catalogField('cfmTime / cfmUser / cfmRemark','mixed','确认时间、人员和备注')]),
 reportCatalogItem('control-log','general','控制执行记录','事件记录','控制发送内容及执行响应。',
  ['POST /ctrllog/list','GET /ctrllog/get'],['控制对象','操作用户','时间'],['控制审计','执行结果分析','控制耗时分析'],['成功率、失败率及平均耗时需要根据完整记录汇总；只读报表不调用控制下发接口。'],[
   catalogField('instId / user','string','控制对象和操作用户'),catalogField('ctx','string','控制内容'),catalogField('ctrlTime','timestamp','控制时间'),catalogField('result','boolean','控制结果'),catalogField('during','integer','控制耗时','ms'),catalogField('response','string','控制响应')]),
 reportCatalogItem('connection-log','general','连接状态记录','事件记录','网关、设备和用户的连接、断开、注册事件。',
  ['POST /connectlog/list','GET /connectlog/get'],['实例','实例类型','连接类型','时间'],['掉线分析','连接稳定性'],['在线率与离线时长需重建完整时间区间并补齐周期起始状态；事件次数不等于持续时长。'],[
   catalogField('instId / instType','mixed','实例标识和类型'),catalogField('protId','string','协议对象标识'),catalogField('recordTime','datetime','状态切换时间'),catalogField('connectType','integer','0 断开 / 1 连接 / 2 注册')]),
 reportCatalogItem('object-log','general','对象配置变更记录','事件记录','对象相关配置变更日志。',
  ['POST /objlog/list'],['对象','时间'],['变更审计','配置变更追溯'],['配置变更不能直接证明设备运行异常的因果关系。'],[
   catalogField('对象关联','reference','变更涉及的对象'),catalogField('变更记录','record','变更内容及对应时间')]),
 reportCatalogItem('notice','general','通知与发送记录','平台运营','通知和告警消息发送记录。',
  ['POST /noticerecord/list','POST /sendlog/list'],['通知渠道','时间','发送结果'],['通知追溯','消息发送统计'],['不同通知渠道的成功语义可能不同；发送成功不等于用户已阅读。'],[
   catalogField('通知记录','record','通知内容及关联业务'),catalogField('发送记录','record','发送对象、时间及接口实际记录的结果')]),
 reportCatalogItem('operation-log','general','平台操作日志','平台运营','Eaas 平台业务操作审计记录。',
  ['POST /logoperation/list'],['用户','操作时间','业务行为'],['操作审计','平台使用情况'],['仅使用可访问的业务操作记录；IAM 鉴权日志属于独立来源，不混作 Eaas 本地数据。'],[
   catalogField('操作记录','record','操作人员、业务行为、时间及日志内容')]),
 reportCatalogItem('performance','general','平台性能快照','平台运营','处理器、内存、网络和目录空间的当前监控信息。',
  ['GET /performance/snapshot'],['服务器','采集时间'],['运行概况','资源使用快照'],['此入口是当前快照，不代表已有完整历史性能序列。'],[
   catalogField('CPU / 内存','object','处理器与内存状态'),catalogField('网络','object','网络监控信息'),catalogField('目录空间','object','系统目录空间信息')]),
 reportCatalogItem('upload-task','general','数据上传任务','平台运营','数据接入任务、状态汇总和查询日志。',
  ['POST /dataUpload/task/list','GET /dataUpload/task/status-summary','GET /dataUpload/task/query-log/list'],['任务','状态','时间'],['数据接入运行报告','任务状态统计'],['任务状态不代表每个测点的数据完整率；数据质量需另外核验。'],[
   catalogField('任务信息','record','任务标识及任务详情'),catalogField('状态汇总','object','接口返回的任务状态统计'),catalogField('查询日志','array','任务查询过程记录')]),
 reportCatalogItem('ai-call','general','AI 调用记录','平台运营','模型调用的 Token、耗时、状态和错误。',
  ['POST /ai/callRecord/list'],['会话','调用类型','时间','状态'],['AI 使用分析','Token 统计','调用性能'],['Token 不等于费用；费用需要模型价格及计费口径。提示词和响应内容应受权限控制。'],[
   catalogField('sessionId / requestNo','string','会话与请求追踪号'),catalogField('promptTokens / completionTokens / totalTokens','integer','输入、输出和总 Token','token'),catalogField('latencyMs','integer','调用总耗时','ms'),catalogField('callStatus / errorMessage','string','调用状态与错误')]),
 reportCatalogItem('ai-tool','general','AI 工具调用统计','平台运营','工具调用记录及现有按工具、近七日统计。',
  ['POST /ai/toolCall/list','GET /ai/toolCall/stats/byTool','GET /ai/toolCall/stats/daily'],['工具','时间','执行结果'],['工具使用分析','工具调用趋势'],['现有日统计是近七日口径；不要假定支持任意时间粒度。'],[
   catalogField('调用记录','record','工具和调用结果'),catalogField('按工具统计','array','工具调用汇总'),catalogField('近七日统计','array','每日调用统计')]),
 reportCatalogItem('report-flow','general','报表流程与分发记录','平台运营','报表审批流转、订阅发送及导出记录。',
  ['POST /reportTable/list','GET /reportFlowLog/listByTable','POST /reportSubscribeRecord/list','POST /reportExportTask/list'],['报表','时间','流程状态','发送结果'],['报表运行管理','发布审批追溯','分发统计'],['报表内容数据与流程审计是不同数据集；只读取数不触发生成、审批或重发。'],[
   catalogField('reportType / period','string','报表类型和周期'),catalogField('status / approvalStatus / publishStatus','string','流程、审批与发布状态'),catalogField('流转 / 发送 / 导出记录','array','对应过程的审计记录')]),
 reportCatalogItem('knowledge','general','知识与文档','辅助资料','用于报表说明、依据和分析文字的知识及文档。',
  ['知识文档、版本、章节与附件查询接口'],['文档','版本','发布范围'],['分析依据','文字说明','引用资料'],['属于补充叙述来源，不应直接视作可信数值指标；需保留版本、引用及访问权限。'],[
   catalogField('文档 / 版本','reference','资料标识与版本'),catalogField('章节 / 内容','text','可引用的知识内容'),catalogField('附件','reference','关联文件资源')]),
 reportCatalogItem('operation-overview','composite','机组运维概况','运维汇总','已有报表中的机组、站点、在线、离线与故障统计。',
  ['GET /reportTable/previousSummary','GET /reportTable/dailyOperationSummary','GET /reportTable/monthlyOperationSummary'],['报表','周期','站点'],['运维总览','设备概况','周期对比'],['基于已有报表数据，不等同于此刻实时快照；缺报时需关注 hasReport，不能把占位 0 当作真实值。'],[
   catalogField('unitCount / siteCount','integer','机组数量 / 站点数量','个'),catalogField('onlineCount / offlineCount / faultCount','integer','在线 / 离线 / 故障数量','个'),catalogField('hasReport','boolean','是否存在对应周期报表')]),
 reportCatalogItem('charging','composite','充电运行数据','充电业务','已有报表中的充电次数、时长、最近充电时间与高峰期。',
  ['GET /reportTable/get','GET /reportTable/monthlyOperationSummary'],['机组','报表周期'],['充电日报','利用情况','充电时长分析'],['依赖现有云平台与 CSV 会话数据；周期充电次数和累计次数需区分。'],[
   catalogField('本周期充电次数','integer','周期内充电会话数量','次'),catalogField('本周期充电时长(H)','number','周期内充电时长','h'),catalogField('最近充电时间','datetime','最近一次充电时间'),catalogField('高峰期','string','充电高峰时段'),catalogField('chargeCount / chargeHours','number','月度汇总充电次数 / 小时')]),
 reportCatalogItem('device-runtime','composite','设备运行数据','充电业务','压缩机累计运行时间与常用机组标识。',
  ['GET /reportTable/get'],['机组','报表周期'],['机组使用分析','运行时间统计'],['当前为特定设备业务字段，累计运行时间不直接等于本周期运行时间。'],[
   catalogField('压缩机1累积运行时间 / 压缩机2累积运行时间','number','对应压缩机累计运行时间','h'),catalogField('累计运行时间(H)','mixed','现有业务口径的累计时间','h'),catalogField('常用机组','string','现有规则识别的常用标识')]),
 reportCatalogItem('liquid-parameters','composite','液冷运行参数','液冷业务','PH、电导率、供液压力和水箱液位的已有报表数据。',
  ['GET /reportTable/get'],['机组','报表周期','采样条件'],['液冷运行日报','水质与压力分析'],['依赖设备与测点编码映射，稳态采样和当前值不是同一语义；离线与缺失值需单独展示。'],[
   catalogField('PH检测仪值','mixed','报表采用的 PH 值'),catalogField('水箱电导率','mixed','报表采用的电导率','随测点'),catalogField('供液压力','mixed','报表采用的供液压力','随测点'),catalogField('水箱液位高度','mixed','报表采用的液位','随测点')]),
 reportCatalogItem('conditional-statistics','composite','条件窗口统计','液冷业务','水泵运行条件下的 PH、电导率及稳态压力统计。',
  ['GET /reportTable/get'],['机组','时间范围','水泵运行窗口'],['稳态水质统计','供液压力分析'],['由本地历史增强服务计算；依赖泵状态、流量、转速、启动延时和采样对齐容差。日报默认启用，周报/月报默认不启用。'],[
   catalogField('PH最大值 / PH最小值 / PH平均值','mixed','条件窗口中的 PH 统计'),catalogField('电导率最大值 / 电导率最小值 / 电导率平均值','mixed','条件窗口中的电导率统计','随测点'),catalogField('供液压力最大值(水泵稳态)','mixed','满足稳态条件的最大压力','随测点')]),
 reportCatalogItem('abnormal-events','composite','异常事件','液冷业务','液位减少、PH 无变化、电导率无变化及参数异常标识。',
  ['GET /reportTable/get'],['机组','周期','事件类型'],['异常巡检','异常原因说明'],['业务规则识别结果，不代表通用故障诊断；缺少有效样本不能判为正常。'],[
   catalogField('液位减少事件触发','boolean','是否触发液位减少规则'),catalogField('液位减少事件最大减少量(L)','number','最大减少量','L'),catalogField('液位减少事件起止时间','string','事件时段'),catalogField('PH无变化事件触发 / 电导率无变化事件触发','boolean','有效样本无变化事件'),catalogField('PH异常 / 电导率异常 / 供液压力异常 / 液位高度异常 / 液位传感器异常','string','现有规则的参数异常标识')]),
 reportCatalogItem('period-summary','composite','跨周期运维汇总','运维汇总','周期内日报摘要、最近六个月运维摘要、分省故障分布及充电时长 Top10。',
  ['GET /reportTable/dailyOperationSummary','GET /reportTable/monthlyOperationSummary','GET /reportTable/previousSummary'],['日期','月份','省份','机组'],['运维趋势','跨周期对比','区域分布','Top10 排名'],['现有月度接口采用最近六个月口径；基于已存报表与充电 CSV，不是任意维度的通用 OLAP 接口。'],[
   catalogField('date / month / label','string','日期与月份标签'),catalogField('unitCount / onlineCount / offlineCount / faultCount','integer','各期机组状态数量','个'),catalogField('chargeCount / chargeHours','number','充电次数与时长'),catalogField('faultByProvince','array','省份故障分布'),catalogField('chargeTop10','array','充电时长 Top10')]),
 reportCatalogItem('saved-reports','composite','已有日报、周报与月报','报表成果','复用已生成的报表数据、原始取数结果与扩展信息。',
  ['POST /reportTable/list','GET /reportTable/get'],['报表类型','周期','模板','版本'],['历史报表复用','周期对比','综合报告'],['reportData、rawData、reportExpend 为 JSON 内容；需解析实际报表版本及业务字段，不能把该目录编码当作后端已登记数据源编码。'],[
   catalogField('reportType / period / version','string','类型、周期和版本'),catalogField('reportStart / reportEnd','datetime','报表数据时间范围'),catalogField('reportData','json','已保存的业务报表数据'),catalogField('rawData','json','原始取数结果'),catalogField('reportExpend','json','报表扩展信息')])
];

const CUSTOM_CATALOG_KEY='eaas-report-custom-catalog-v1';
const CATALOG_BASE_IDS=new Set(REPORT_DATA_CATALOG.map(item=>item.id));
function validCustomCatalog(item){
 return item&&item.root==='composite'&&typeof item.id==='string'&&/^[a-zA-Z][a-zA-Z0-9_-]{0,79}$/.test(item.id)&&typeof item.name==='string'&&item.name.trim().length>0&&item.name.length<=60&&typeof item.category==='string'&&typeof item.description==='string'&&['apis','dimensions','usage','limits'].every(key=>Array.isArray(item[key])&&item[key].every(v=>typeof v==='string'))&&Array.isArray(item.fields)&&item.fields.length>0&&item.fields.length<=50&&item.fields.every(f=>f&&['name','type','unit','meaning'].every(k=>typeof f[k]==='string'));
}
try{
 const saved=JSON.parse(localStorage.getItem(CUSTOM_CATALOG_KEY)||'[]');
 if(Array.isArray(saved))for(const item of saved){
  if(!validCustomCatalog(item))continue;
  const index=REPORT_DATA_CATALOG.findIndex(c=>c.id===item.id);
  if(index>=0&&REPORT_DATA_CATALOG[index].root!=='composite')continue;
  if(index>=0)REPORT_DATA_CATALOG[index]=item;else REPORT_DATA_CATALOG.push({...item,userDefined:true});
 }
}catch{/* Invalid stored metadata must not prevent offline browsing. */}

let reportCatalogSelected=REPORT_DATA_CATALOG[0].id;
let reportCatalogQuery='';
const reportCatalogExpanded={general:true,composite:true};

function filteredReportCatalog(){
 const q=reportCatalogQuery.trim().toLocaleLowerCase();
 return REPORT_DATA_CATALOG.filter(item=>!q||[REPORT_DATA_ROOTS.find(root=>root.id===item.root).name,item.name,item.category,item.description,...item.apis,...item.usage,...item.fields.map(f=>f.name+' '+f.meaning)].join(' ').toLocaleLowerCase().includes(q));
}
function catalogTreeMarkup(items){
 return REPORT_DATA_ROOTS.map(root=>{
  const children=items.filter(item=>item.root===root.id);
  return `<details class="catalog-root" data-catalog-root="${root.id}" ${reportCatalogExpanded[root.id]||reportCatalogQuery?'open':''}><summary>${ico('folder')}<span>${root.name}</span><small>${children.length}</small>${ico('chevron-down')}</summary><div class="catalog-children">${children.length?children.map(item=>`<button type="button" class="catalog-item ${item.id===reportCatalogSelected?'active':''}" data-catalog-item="${item.id}" ${item.id===reportCatalogSelected?'aria-current="true"':''}>${ico('database')}<span>${esc(item.name)}</span></button>`).join(''):'<p class="catalog-no-match">无匹配条目</p>'}</div></details>`;
 }).join('');
}
function catalogDetailMarkup(item){
 if(!item)return `<div class="catalog-empty">${ico('search')}<h3>暂无匹配的数据项</h3></div>`;
 const root=REPORT_DATA_ROOTS.find(root=>root.id===item.root);
 return `<div class="catalog-detail-head"><div><div class="sub">${root.name} / ${item.category}</div><h2>${esc(item.name)}</h2><p>${esc(item.description)}</p></div><div class="catalog-detail-actions">${tag(item.root==='general'?'基础查询':'自定义业务',item.root==='general'?'':'green')}${item.root==='composite'?catalogEditButton():''}</div></div><dl class="catalog-metadata"><div><dt>目录标识</dt><dd><code>${esc(item.id)}</code></dd></div><div><dt>查询维度</dt><dd>${item.dimensions.map(esc).join('、')}</dd></div><div><dt>适用报表</dt><dd>${item.usage.map(esc).join('、')}</dd></div></dl><section class="catalog-detail-section"><h3>来源接口</h3><ul class="catalog-api-list">${item.apis.map(api=>`<li><code>${esc(api)}</code></li>`).join('')}</ul></section><section class="catalog-detail-section"><h3>字段与指标</h3>${dataTable(['字段 / 指标','类型','单位','业务语义'],item.fields.map(f=>[esc(f.name),esc(f.type),esc(f.unit),esc(f.meaning)]))}</section><section class="catalog-detail-section catalog-limits"><h3>${ico('circle-alert')}口径与限制</h3><ul>${item.limits.map(limit=>`<li>${esc(limit)}</li>`).join('')}</ul></section>`;
}
function renderDataCatalog(){
 const items=filteredReportCatalog();
 if(!items.some(item=>item.id===reportCatalogSelected))reportCatalogSelected=items[0]?.id||'';
 return `${exampleNotice()}<div class="toolbar"><h2>数据目录</h2><div class="row">${tag(REPORT_DATA_CATALOG.length+' 项目录')}<button type="button" class="btn primary" data-catalog-action="add">${ico('plus')}添加自定义业务</button></div></div><div class="catalog-layout report-data-catalog"><aside class="catalog-browser" aria-label="业务数据目录"><label class="catalog-search">${ico('search')}<input id="catalog-search" type="search" value="${esc(reportCatalogQuery)}" placeholder="搜索目录、字段或接口" aria-label="搜索数据目录"></label><div class="catalog-match-count" aria-live="polite">${items.length} / ${REPORT_DATA_CATALOG.length} 项</div><nav class="catalog-tree" aria-label="数据目录分类">${catalogTreeMarkup(items)}</nav></aside><section id="catalog-detail" class="catalog-detail" aria-label="数据目录详情">${catalogDetailMarkup(items.find(item=>item.id===reportCatalogSelected))}</section></div>`;
}
document.addEventListener('click',event=>{
 const summary=event.target.closest('.catalog-root > summary');
 if(summary&&!reportCatalogQuery){
  const root=summary.parentElement;
  reportCatalogExpanded[root.dataset.catalogRoot]=!root.open;
 }
 const button=event.target.closest('[data-catalog-item]');
 if(!button)return;
 reportCatalogSelected=button.dataset.catalogItem;
 document.querySelectorAll('[data-catalog-item]').forEach(node=>{
  const active=node.dataset.catalogItem===reportCatalogSelected;
  node.classList.toggle('active',active);
  if(active)node.setAttribute('aria-current','true');else node.removeAttribute('aria-current');
 });
 document.querySelector('#catalog-detail').innerHTML=catalogDetailMarkup(REPORT_DATA_CATALOG.find(item=>item.id===reportCatalogSelected));
 icons();
});
document.addEventListener('input',event=>{
 if(event.target.id!=='catalog-search')return;
 reportCatalogQuery=event.target.value;
 const items=filteredReportCatalog();
 if(!items.some(item=>item.id===reportCatalogSelected))reportCatalogSelected=items[0]?.id||'';
 document.querySelector('.catalog-tree').innerHTML=catalogTreeMarkup(items);
 document.querySelector('.catalog-match-count').textContent=items.length+' / '+REPORT_DATA_CATALOG.length+' 项';
 document.querySelector('#catalog-detail').innerHTML=catalogDetailMarkup(items.find(item=>item.id===reportCatalogSelected));
 icons();
});
