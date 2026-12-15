'use strict';

function displayDraftFromText(text,context,previous){
 const dataIntent=/绑定|数据源|测点|统计|查询|取数|温度|压力|功率|告警数量|运维概况|在线数/.test(text),visualIntent=/柱状|折线|饼图|环图|标题|颜色|背景|布局|添加|删除|移除|字号|放到/.test(text);
 if(dataIntent&&!visualIntent)return {reply:'这属于数据来源或统计口径配置，请转到数据设计继续。展示配置未修改。',handoff:{mode:'data',text,reason:'数据需求应在数据设计会话处理'}};
 if(/区别|为什么|解释|你好|天气|如何理解/.test(text))return {reply:/图/.test(text)?'折线图适合连续变化，柱状图便于分组比较。数据来源与统计口径由数据设计会话维护。':'可以继续讨论展示结构和样式，当前报表未修改。'};
 if(/差不多|还行|先这样/.test(text))return {reply:'可以先预览草案；确认后再应用。完成全部设计后，可使用“确认模板”锁定共享报表。'};
 if(/回到|返回|退回/.test(text))return {reply:'已切换设计位置，可继续描述展示调整。',step:/结构/.test(text)?1:/布局/.test(text)?2:/目标/.test(text)?0:3};
 if(/^(确认|没问题|结束设计|进入下一步)[。！!]?\s*$/.test(text))return {reply:context.step<4?'当前设计位置已确认，继续下一环节。':'请先应用需要的草案，再通过“确认模板”锁定报表。',step:Math.min(4,context.step+1)};
 const base=previous?.template??context.template,t=base?clone(base):null;
 if(!t){if(!/生成|设计|创建|报表|模板/.test(text))return {reply:'请描述报表主题与展示内容，例如“生成设备异常周报”。'};return {template:template(/周报/.test(text)?'设备异常周报':/月报/.test(text)?'设备运行月报':'机房能耗日报'),summary:'生成报表展示初版',reply:'展示初版草案已生成，尚未修改报表。请预览后确认应用。'};}
 const target=t.sections.find(c=>c.id===context.targetId)||(!context.targetId?t.sections.find(c=>isChartComponent(c.type)):null);
 if(/标题|名称/.test(text)){
  const name=text.replace(/^.*?(?:改成|改为|叫做|标题[:：])/,'').replace(/[“”"。]/g,'').trim();
  if(name&&name!==text){const old=t.title;t.title=name.slice(0,60);if(t.heading?.text?.blocks?.[0]?.content===old)t.heading.text.blocks[0].content=t.title;}
 }
 if(/柱状|折线|饼图|环图/.test(text)&&target)changeComponentType(target,/柱状/.test(text)?'bar':/折线/.test(text)?'line':/环图/.test(text)?'donut':'pie');
 if(/绿/.test(text))t.accent='#178666';if(/蓝/.test(text))t.accent='#4272ff';
 if(/添加|增加/.test(text))t.sections.push({id:'custom-'+crypto.randomUUID(),title:/同比/.test(text)?'同比分析':'补充说明',type:'text'});
 if(/删除|移除/.test(text)&&context.targetId&&context.targetId!==REPORT_HEADING_ID){const removed=t.sections.find(c=>c.id===context.targetId);if(removed?.dataBindings){t.detachedBindings||=[];t.detachedBindings.push({ownerId:removed.id,ownerTitle:removed.title,dataBindings:clone(removed.dataBindings),reason:'展示组件删除，待人工处理'});}t.sections=t.sections.filter(c=>c.id!==context.targetId);}
 if(/放到.*下面/.test(text)){const trend=t.sections.find(c=>c.id==='trend');if(trend){t.sections=t.sections.filter(c=>c.id!=='trend');t.sections.splice(t.sections.findIndex(c=>c.id==='ranking')+1,0,trend);}}
 if(JSON.stringify(t)===JSON.stringify(base))return {reply:'请明确组件、标题、图表类型或样式调整。数据条件请转到数据设计。'};
 t.grid=reportGrid(t.grid||context.grid);const plan=layoutPlan(t.sections,t.grid);if(plan.overflow.length)return {reply:'当前网格无法容纳本次展示调整，请先调整网格或减少组件。草案未应用。'};
 return {template:t,summary:text,reply:'展示调整草案已生成，请预览后应用；数据查询条件不会随之修改。',warning:t.detachedBindings?.length?'被删除组件的绑定已保留为待处理记录，可通过版本历史恢复。':'组件类型或结构变化后，原数据绑定可能需要重新校验。',handoff:dataIntent?{mode:'data',text,reason:'请先应用展示草案，再到数据设计处理统计部分'}:null};
}
function dataDraftFromText(text,context,previous){
 if(/颜色|字号|布局|背景|柱状|折线|饼图|标题/.test(text)&&!/绑定|数据|统计|温度|压力|功率|告警|运维|在线数/.test(text))return {reply:'这属于展示设计。我不会修改组件样式，请转到展示设计会话。',handoff:{mode:'component',text,reason:'展示需求应在展示设计会话处理'}};
 if(!context.component)return {reply:'请先选择需要绑定数据的组件。'};
 const owner=migrateSlotOwner(normalizeReportComponent(clone(context.component))),targets=bindingTargets(owner);if(!targets.length)return {reply:'请先在组件配置中声明数据槽位并引用展示位置，再配置数据。图片继续使用资源配置。'};
 const config=previous?.config?clone(previous.config):ownerBindings(owner);
 if(!config.inputs.length)config.inputs.push({id:crypto.randomUUID(),name:'数据输入 1',catalogId:'numeric-aggr',query:defaultBindingQuery()});
 const meta=targets.find(t=>config.targets.some(v=>bindingKey(v.path,v.slot)===t.key))||targets[0],view=config.targets.find(v=>bindingKey(v.path,v.slot)===meta.key),input=config.inputs.find(i=>i.id===view?.inputId)||config.inputs[0];
 const error=updateBindingInputFromText(input,text);if(error)return {reply:error};
 const mapping=defaultBindingMapping(meta,bindingRows(input).schema),next={path:[...meta.path],slot:meta.slot,slotId:meta.slotId,targetType:meta.type,inputId:input.id,mapping};
 config.targets=config.targets.filter(v=>bindingKey(v.path,v.slot)!==meta.key);config.targets.push(next);
 return {config,targetKey:meta.key,inputId:input.id,summary:REPORT_DATA_CATALOG.find(c=>c.id===input.catalogId)?.name+' · '+({'yesterday':'前一自然日','last7days':'最近7天','last30days':'最近30天',custom:'自定义时间'})[input.query.period]+' · '+input.query.aggregation,reply:'数据绑定草案已生成，组件样式保持不变。请预览草案，完成字段映射与样例查询，再确认应用。'};
}
