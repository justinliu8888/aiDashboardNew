# -*- coding: utf-8 -*-
"""02新版能力覆盖目录的机器可读清单与2134格计划矩阵。

来源：智能体设计/详细设计/09测评章节/02-新版能力覆盖清单.md（2026-12-13盘点）。
本文件把270个能力/交互项、161个AI话术矩阵行、六类话术格与八类扰动格的
计划分母固化为结构化数据，供 validate --strict / list / 覆盖差集 使用。
每格的执行状态由运行器落账，本文件只保存“计划”，不含任何执行结果。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path

# ---------------------------------------------------------------------------
# 18 组件类型（与 backend/app/services/component_contract.py SUPPORTED_COMPONENT_TYPES 一致）
# ---------------------------------------------------------------------------
REPORT_COMPONENT_TYPES = [
    "metrics", "gauge", "line", "bar", "bar-horizontal", "stacked", "pie", "donut",
    "rose", "scatter", "heatmap", "sankey", "radar", "funnel", "table", "text",
    "image", "custom",
]
CHART_TYPES = REPORT_COMPONENT_TYPES[1:14]  # 13 图型
SLOT_SHAPES = ["metric", "text", "line", "pie", "table", "scatter", "heatmap",
               "sankey", "radar"]

# 六类话术（03 §3）。E/Q 行 relative 不适用（该效果无定义数值增量）。
SPEECH_CLASSES = ["direct", "colloquial", "relative", "context_reference",
                  "mixed_constraints", "underspecified"]
# 八类语言扰动（03 §4）
NOISE_TAGS = ["L01", "L02", "L03", "L04", "L05", "L06", "L07", "L08"]


@dataclass
class Capability:
    """02 目录的一行。entry: A展示ReAct/人工JSON可触发 U用户页面 P协议/持久化。"""
    cid: str                    # 不带前缀的ID，如 G01 / W08 / CP01
    group: str                  # W/G/C/M/T/X/I/K/S/B/J/D/P/R
    entry: str                  # "A" / "U" / "P" / "A/Q" 等
    speech: str                 # "E" / "N" / "Q" / ""（U/P行无话术配置）
    desc: str                   # 操作与独立验收效果（direct种子）
    ai_matrix: bool = False     # 是否属于161个AI话术矩阵行
    source: str = ""            # 源码落点
    fixture: str = ""           # 03 §2 夹具ID
    l1_kids: list = field(default_factory=list)   # L1映射
    l2_cases: list = field(default_factory=list)  # L2 caseId映射
    na_relative_reason: str = ""  # E/Q行relative格不适用理由（03 §3硬要求）


def _cap(cid, group, entry, speech, desc, ai=True, source="", fixture="",
         l1=None, l2=None, na_rel=""):
    return Capability(cid=cid, group=group, entry=entry, speech=speech, desc=desc,
                      ai_matrix=ai, source=source, fixture=fixture,
                      l1_kids=l1 or [], l2_cases=l2 or [], na_relative_reason=na_rel)

_NA_REL = "该效果本身没有定义数值增量/顺序语义（02话术配置E/Q），relative格按03 §3规则不适用"


def build_catalog() -> list[Capability]:
    """270项能力目录。ID以02文档为准，逐行录入。"""
    caps: list[Capability] = []
    # ---- W 工作台、外层组件与布局（全组U，21行）----
    w = [
        ("W01", "新建报表并填名称/编码/说明；真实serverId可读，刷新不丢"),
        ("W02", "编辑报表元信息；编码重复/取消/必填验证，保存只改预期字段"),
        ("W03", "从列表/详情打开报表；来源ID正确映射，不再用POL-001当不存在的serverId"),
        ("W04", "返回列表/详情并再开；选择、保存事实与报表归属正确"),
        ("W05", "跨报表切换；消息、画布、版本和待确认候选各归所属报表"),
        ("W06", "选择/取消选择正文组件；同名不同ID定位准确"),
        ("W07", "选择标题组件并人工编辑；标题固定身份，位置/正文/背景按真实入口生效"),
        ("W08", "空网格创建组件；18类型逐型独立实例，默认配置可渲染并持久化"),
        ("W09", "删除组件确认与取消；只删目标，取消零变更，历史/供数状态可解释"),
        ("W10", "预设网格切换；原卡可容纳与不可容纳分别验证"),
        ("W11", "自定义行列；边界/非法值拒绝，不静默丢卡"),
        ("W12", "拖动外层卡到空位；坐标保存，刷新一致"),
        ("W13", "拖动触发自动重排；受影响卡有确定结果，无丢失/重叠"),
        ("W14", "八方向缩放；每方向、边缘、碰撞、越界独立实例"),
        ("W15", "方向键微调卡；焦点内外、组合键及边界行为正确"),
        ("W16", "Esc/失焦结束拖动或缩放；没有残留拖动/错误保存"),
        ("W17", "全屏进入/退出；图表resize后完整，定义/供数不变"),
        ("W18", "手工保存与取消/失败；成功持久化，失败不聊天或丢输入"),
        ("W19", "JSON下载；内容匹配实际设计，资源仅含引用，不泄漏凭据"),
        ("W20", "页面确认锁定/另开草稿；检验与服务端锁态同步和刷新持久化，不能只看state.confirmed"),
        ("W21", "撤销/历史恢复入口；区分本地快照与服务端恢复，按实际行为留差异"),
    ]
    for cid, desc in w:
        caps.append(_cap(cid, "W", "U", "", desc, ai=False,
                         source="frontend/app.js beginNew/loadDemo/commit/enqueueReportSave/prepareReportForAssistant, canvas-layout.js, canvas-drag.js",
                         l2=[f"L2.UI.{cid}.base"] if cid in {"W01", "W03", "W06", "W08", "W18", "W20"} else []))
    # ---- G 组件通用内部展示 ----
    g = [
        ("G01", "E", "标题改成“昨日温度”；只改目标title"),
        ("G02", "E", "隐藏这张卡的标题，内容保留；showTitle及实际标题可见性一致"),
        ("G03", "E", "隐藏这张卡的底框；showFrame与画面一致"),
        ("G04", "E", "把当前组件改成指定类型；18×17有向转换另展开，完整结构/角色合法"),
        ("G05", "E", "只换这张卡的背景图片；内部backgroundImage有效，其他卡/报表背景不动"),
        ("G06", "Q", "这张图横轴是什么、现在的数据是什么来源；对应实际配置与标记，零草案/版本"),
        ("G07", "Q", "解释折线图和柱状图在当前数据中的区别；事实正确，不暗改图型"),
        ("G08", "Q", "你好/帮我看一下；不凭问候生成修改候选，未选卡闲聊可结束"),
    ]
    for cid, sp, desc in g:
        caps.append(_cap(cid, "G", "A", sp, desc, ai=True,
                         source="report-components.js, app.js组件字段, component_contract.py:569",
                         fixture="FX-CHART" if cid not in {"G01", "G02", "G03"} else "FX-TEXT",
                         l1=["L1.K01", "L1.K02", "L1.K04"], l2=[f"L2.REAL.{cid}.direct.base"]))
    # ---- C 图表及图形细节 ----
    c_types = [
        ("C01", "gauge仪表：范围/数值/单位，指针与进度对应实际值"),
        ("C02", "line折线/面积：完整分类/时间轴、各series正确，面积开关另测"),
        ("C03", "bar柱：分类轴与数值轴正确，多系列不丢"),
        ("C04", "bar-horizontal条形：横数值/纵分类，标签与数据配对"),
        ("C05", "pie饼：各名称/份额完整，0/null规则正确"),
        ("C06", "donut环：环半径且份额和标签不变"),
        ("C07", "scatter散点/气泡：数值X/Y及气泡size，非分类索引伪点"),
        ("C08", "stacked堆叠：多series同stack，分类及各子值完整"),
        ("C09", "heatmap热力：X/Y维度与value对应、visualMap有效"),
        ("C10", "sankey桑基：nodes/links及source/target/value正确"),
        ("C11", "rose玫瑰：roseType与半径生效，份额不失真"),
        ("C12", "radar雷达：indicator、各维值和范围正确"),
        ("C13", "funnel漏斗：阶段名称和值配对，方向/排序生效"),
    ]
    for cid, desc in c_types:
        caps.append(_cap(cid, "C", "A", "E", desc, ai=True,
                         source="report-components.js exampleChartOption, component-code.js ECharts校验, data-slots.js物化",
                         fixture="FX-SUPPLY", l1=["L1.K03", "L1.K13"],
                         l2=[f"L2.REAL.{cid}.direct.base"]))
    c = [
        ("C14", "E", "第一条曲线改红，第二条别动；实际主体颜色与完整数据正确"),
        ("C15", "E", "显示/隐藏图例；各系列名称不改，legend实际可见"),
        ("C16", "E", "开启悬停提示；真实hover命中并显示对应值，不只读tooltip配置"),
        ("C17", "E", "图内标题改“温度趋势”；区分卡片标题和ECharts内部标题"),
        ("C18", "E", "横轴叫时间，纵轴叫温度℃；轴标题与单位正确"),
        ("C19", "N", "轴标签字号从10增2；只改预期轴标签"),
        ("C20", "E", "隐藏横轴轴线，保留标签；axisLine与axisLabel分别核验"),
        ("C21", "E", "显示刻度线；tick实际生效，分类和值不变"),
        ("C22", "E", "网格线改浅灰；splitLine可见，轴与曲线保持"),
        ("C23", "N", "横轴文字倾斜45度；标签不丢、在卡内可见"),
        ("C24", "E", "折线改成平滑曲线；smooth生效，各点数据保持"),
        ("C25", "N", "线宽从2加1；实际lineStyle.width=3"),
        ("C26", "N", "数据点改圆点、大小增2；symbol与size生效"),
        ("C27", "N", "增加半透明面积填充；areaStyle实际生效且曲线不变"),
        ("C28", "N", "柱宽改为20；barWidth/上限的实际效果正确"),
        ("C29", "N", "柱子顶部圆角改6；角方向正确，不改数据"),
        ("C30", "E", "两条柱系列堆叠显示；stack分组有效，单项值保留"),
        ("C31", "E", "加第二条湿度系列；新槽/系列对应，原温度不变"),
        ("C32", "E", "去掉第二条展示系列；只删目标展示，仍有依赖槽/绑定不丢"),
        ("C33", "N", "把湿度系列排在温度前；颜色/名称/数据仍对应"),
        ("C34", "N", "环的内径增10个百分点；radius合法且实际变化"),
        ("C35", "N", "饼图中心向右移5个百分点；center生效且不裁切"),
        ("C36", "E", "饼图标签显示名称和百分比；实际标签对应各数据项"),
        ("C37", "E", "玫瑰图改按面积展示；roseType正确"),
        ("C38", "N", "气泡按第三列大小显示；第三维和symbolSize正确映射"),
        ("C39", "N", "仪表范围改0到150；min/max与刻度实际正确"),
        ("C40", "E", "隐藏仪表指针但保留数值；pointer与detail分别正确"),
        ("C41", "N", "仪表进度环加粗2；progress生效"),
        ("C42", "E", "显示仪表刻度文字；axisLabel与split/tick不混淆"),
        ("C43", "N", "雷达“能效”上限改120；只改指定indicator"),
        ("C44", "E", "热力低值蓝高值红；visualMap范围和真实色阶正确"),
        ("C45", "E", "桑基增加光伏到冷机的流；nodes/links合法，旧流完整"),
        ("C46", "N", "桑基节点间距加4；nodeGap生效"),
        ("C47", "E", "桑基标签显示在节点内；标签归属正确"),
        ("C48", "E", "漏斗按数值升序；sort生效、名称和值不拆散"),
        ("C49", "E", "漏斗改横向；orient生效，阶段不丢"),
        ("C50", "N", "漏斗层间距改5；gap生效"),
        ("C51", "N", "图表绘图区左留白增10；grid/图型自身布局适用，目标不裁切"),
    ]
    for cid, sp, desc in c:
        caps.append(_cap(cid, "C", "A", sp, desc, ai=True,
                         source="report-components.js, component-code.js, data-slots.js",
                         fixture="FX-CHART",
                         l1=["L1.K02", "L1.K04"], l2=[f"L2.REAL.{cid}.direct.base"]))
    # ---- M 指标卡 ----
    m = [
        ("M01", "E", "新增“总耗电量”指标；稳定ID、新槽/示例值完整，原指标保留"),
        ("M02", "E", "删除第二个指标；只删指定项，依赖按契约处理"),
        ("M03", "N", "第二项移到第一项前；身份/值/单位随项移动"),
        ("M04", "E", "第一个指标名改总耗电量，值和单位不动"),
        ("M05", "N", "静态示例值改12.5；不把已绑动态值当静态写入"),
        ("M06", "E", "单位改kWh；展示单位与槽语义差异明确，旧ID语义不暗改"),
        ("M07", "E", "数字/文本/百分比格式；每枚举参数实例，percent按比例语义"),
        ("M08", "N", "保留2位小数；0/负值/边界舍入规则正确"),
        ("M09", "E", "开启千分位；实际文本格式化正确，源值不变"),
        ("M10", "E", "说明改“离线样例”；内容与原值同时保留"),
        ("M11", "N", "数值字号增2；只改value样式"),
        ("M12", "E", "数值改蓝，名称颜色不动；样式层级正确"),
        ("M13", "N", "指标排成3列；各项完整、顺序不变"),
        ("M14", "N", "指标间距增4；gap实际生效"),
        ("M15", "E", "指标小卡背景/边框样式；card作用域正确"),
        ("M16", "E", "指标名称样式；label作用域正确"),
        ("M17", "E", "指标单位样式；unit作用域正确"),
        ("M18", "E", "仅第二项覆盖全局颜色；其他项继承保持"),
        ("M19", "E", "数值前加“约”；prefix只影响展示"),
        ("M20", "E", "数值后加“（样例）”；suffix与单位不混淆"),
        ("M21", "E", "缺值显示“暂无”，0继续显示0；emptyText不吞0"),
    ]
    for cid, sp, desc in m:
        caps.append(_cap(cid, "M", "A", sp, desc, ai=True,
                         source="data-editor.js, data-components.js", fixture="FX-METRIC",
                         l1=["L1.K04", "L1.K13"], l2=[f"L2.REAL.{cid}.direct.base"]))
    # ---- T 数据表 ----
    t = [
        ("T01", "E", "新增“湿度”列；稳定key、行值对齐"),
        ("T02", "E", "删除说明列；其他列/行值完整"),
        ("T03", "N", "用电量列移到第一列；列身份与行值配对"),
        ("T04", "E", "数值列表头改用电量；只改title不改key和值"),
        ("T05", "E", "将某列映射到指定已有字段；key与来源匹配，无重复key"),
        ("T06", "N", "列宽增20；实际宽度变化可见"),
        ("T07", "E", "数字/文本/百分比格式；枚举逐一，源值保持"),
        ("T08", "N", "保留1位小数；0/负值/null有明确结果"),
        ("T09", "E", "列右对齐；左中右各参数，header/cell作用域区分"),
        ("T10", "E", "隐藏说明列；列数据保留，恢复显示仍正确"),
        ("T11", "E", "打开千分位；显示和源值分别核验"),
        ("T12", "E", "增加一行静态样例；全列映射完整"),
        ("T13", "E", "删除指定可辨行；不因当前分页删错索引"),
        ("T14", "E", "把指定行指定单元格改为0；只改目标单元格"),
        ("T15", "", "手工编辑分页切换；跨页编辑/删行/返回不丢值，不能视为AI分页能力"),
        ("T16", "E", "表格变紧凑；density实际生效"),
        ("T17", "E", "隐藏表头；数据行仍在"),
        ("T18", "E", "显示行号；编号与实际行一致"),
        ("T19", "E", "开斑马纹；行背景有区别"),
        ("T20", "E", "显示单元格边框；实际border生效"),
        ("T21", "E", "全表表头加粗；headerStyle范围正确"),
        ("T22", "E", "全表内容字号改14；cellStyle范围正确"),
        ("T23", "E", "仅用电量列覆盖全局样式；其他列保持继承"),
        ("T24", "E", "指定列加前/后缀；两字段分别有检查点"),
        ("T25", "E", "单元格缺值与空表分别显示指定提示；不把0当缺值"),
    ]
    for cid, sp, desc in t:
        ai = sp != ""
        caps.append(_cap(cid, "T", "U" if cid == "T15" else "A", sp, desc, ai=ai,
                         source="data-editor.js, data-components.js", fixture="FX-TABLE",
                         l1=["L1.K04", "L1.K13"], l2=[f"L2.REAL.{cid}.direct.base"] if ai else [f"L2.UI.{cid}.base"]))
    # ---- X 文本 ----
    x = [
        ("X01", "E", "末尾增加“巡检完成”一段；新增稳定块，旧段不动"),
        ("X02", "E", "删除第二段；只删指定ID"),
        ("X03", "N", "第二段移到第一段前；内容/样式随块移动"),
        ("X04", "E", "第一段改“当班巡检完成”；第二段逐字段不变"),
        ("X05", "E", "第一段切Markdown并显示加粗列表；plain/markdown及安全渲染各参数"),
        ("X06", "N", "第一段字号由16加2；实际18"),
        ("X07", "E", "第一段蓝色；只改目标color"),
        ("X08", "E", "第一段居中；四种textAlign各参数"),
        ("X09", "E", "第一段加粗；恢复normal另分支"),
        ("X10", "N", "段间距增4；gap生效"),
        ("X11", "E", "文本超出时滚动/裁剪；两模式真实长文可观察"),
        ("X12", "N", "第一段行高增0.2；lineHeight实际生效"),
        ("X13", "N", "第一段内边距增4；padding生效"),
        ("X14", "E", "第一段斜体；fontStyle生效"),
        ("X15", "E", "第一段背景浅灰；块背景与组件背景分清"),
        ("X16", "E", "全局文字变灰但第一段保留蓝；继承与覆盖正确"),
        ("X17", "E", "在同一段插入两个槽位值；token解析和静态片段保持"),
        ("X18", "E", "一槽值在两段重复引用；数值/单位一致"),
        ("X19", "E", "根据本次模拟温度写总结；文案每条数值/趋势可追溯当前供数，不臆造真实数据"),
    ]
    for cid, sp, desc in x:
        caps.append(_cap(cid, "X", "A", sp, desc, ai=True,
                         source="text-editor.js, text-components.js", fixture="FX-TEXT",
                         l1=["L1.K04"], l2=[f"L2.REAL.{cid}.direct.base"]))
    # ---- I 图片、资源与背景 ----
    i_rows = [
        ("I01", "U", "", "选已有本地资源；resourceId匹配，刷新可读"),
        ("I02", "U", "", "上传PNG/JPEG/WebP/GIF；每类型及大小/像素边界参数，真实解码和本地持久化"),
        ("I03", "A", "E", "换指定已存在resourceId；实际图像变化，无外链或token"),
        ("I04", "A", "E", "替代文本改“机房示意”；alt正确"),
        ("I05", "A", "E", "图片完整显示/填满裁切/拉伸；contain/cover/fill各参数且几何正确"),
        ("I06", "A", "N", "图片水平位置改25%；position.x实际生效"),
        ("I07", "A", "N", "图片垂直位置改75%；position.y实际生效"),
        ("I08", "A", "N", "透明度改0.5；实际opacity正确"),
        ("I09", "A", "N", "圆角改12；实际borderRadius正确"),
        ("I10", "U", "", "在图片编辑器切换custom内图片目标；只改选定路径"),
        ("I11", "U", "", "根组件/子项背景图片入口；与内容图片独立，取消不落库"),
        ("I12", "U", "", "标题组件背景入口；身份与正文背景不串"),
        ("I13", "U", "", "报表背景颜色/图片切换、色板/自定义色；全局手工能力"),
        ("I14", "U/P", "", "资源丢失/损坏/超限/外链拒绝；显示明确占位/错误，不假成功"),
        ("I15", "U/P", "", "上传中关闭/切目标/换报表；迟到资源结果不写错对象，资源残留策略可解释"),
    ]
    for cid, en, sp, desc in i_rows:
        ai = en.startswith("A")
        caps.append(_cap(cid, "I", en, sp, desc, ai=ai,
                         source="image-editor.js, image-components.js, image-resources.js, component-background.js, report-background.js",
                         fixture="FX-IMAGES" if ai else "",
                         l1=["L1.K04", "L1.K14"] if ai else ["L1.K14"],
                         l2=[f"L2.REAL.{cid}.direct.base"] if ai else [f"L2.UI.{cid}.base"],
                         na_rel=_NA_REL))
    # ---- K 自定义容器与内部组合 ----
    k = [
        ("K01", "U", "", "选饼图+表/双曲线/三仪表/健康度四预设，各型可渲染"),
        ("K02", "A", "E", "卡内增加昨日温度折线子项；原项/外层布局不动"),
        ("K03", "A", "E", "删除无绑定的指定子项；共享槽仍被用时保留"),
        ("K04", "A", "E", "指定子图换类型；正确嵌套path，角色合法"),
        ("K05", "A", "E", "指定子项改标题；同名兄弟不动"),
        ("K06", "A", "E", "子项标题显隐；实际可见性正确"),
        ("K07", "A", "E", "子项底框显隐；不影响父框"),
        ("K08", "A", "N", "左右子项交换位置；内部坐标及完整内容正确"),
        ("K09", "A", "N", "左图内部宽度增一列；不改外层layout，无重叠"),
        ("K10", "A", "N", "内部网格改2行3列；各子项可容纳且可见"),
        ("K11", "A", "N", "内部间距增4；gap生效"),
        ("K12", "A", "N", "内边距增4；padding生效"),
        ("K13", "A", "E", "溢出滚动/裁剪；真实溢出内容按模式显示"),
        ("K14", "A", "E", "新增一层嵌套并仅改内层文本；上限3层、单容器50/总100及同名路径边界按真实校验"),
    ]
    for cid, en, sp, desc in k:
        ai = en.startswith("A")
        caps.append(_cap(cid, "K", en, sp, desc, ai=ai,
                         source="custom-components.js", fixture="FX-CUSTOM" if ai else "",
                         l1=["L1.K04", "L1.K05"] if ai else ["L1.K05"],
                         l2=[f"L2.REAL.{cid}.direct.base"] if ai else [f"L2.UI.{cid}.base"]))
    # ---- S 槽位与展示引用 ----
    s = [
        ("S01", "E", "新增指定形状槽位；九shape逐一参数化，稳定唯一ID"),
        ("S02", "E", "新槽位命名/标签；ID格式与label区别清晰，既有ID不漂移"),
        ("S03", "E", "新槽位单位℃；契约与显示一致，存量语义变化单列拒绝/新槽"),
        ("S04", "E", "槽位数字/文本/百分比格式；格式枚举正确"),
        ("S05", "N", "槽位精度改2；源值不损失"),
        ("S06", "E", "必填/可选属性；后续发布许可分支可核对"),
        ("S07", "E", "修改说明；description改变但供数复用"),
        ("S08", "E", "将槽位引用到兼容图表/指标/表格/文本位置；目标稳定path"),
        ("S09", "E", "移除一个展示引用；源槽和其他引用保留"),
        ("S10", "E", "同槽位在图和表共用；逐项值一致"),
        ("S11", "E", "文本内插槽位token；静态内容与重复token正确"),
        ("S12", "E", "改一个槽位的模拟时间/参数；仅受影响供数变"),
        ("S13", "E", "增加新语义槽替换展示引用；旧绑定身份仍保留并明确影响"),
        ("S14", "", "槽位列表选择/切换；编辑未串槽"),
        ("S15", "", "根据展示位置自动生成槽；离线规则结果合理，未称模型完成"),
        ("S16", "", "删除槽位确认/取消；人工入口按实际规则清理token/refs/bindings，AI不可暗删受绑定槽"),
    ]
    for idx, (cid, sp, desc) in enumerate(s):
        en = "U/P" if cid == "S16" else ("U" if sp == "" else "A")
        ai = sp != ""
        caps.append(_cap(cid, "S", en, sp, desc, ai=ai,
                         source="data-slots.js, component_contract.py", fixture="FX-SUPPLY",
                         l1=["L1.K06", "L1.K07", "L1.K09"] if ai else ["L1.K07"],
                         l2=[f"L2.REAL.{cid}.direct.base"] if ai else [f"L2.UI.{cid}.base"],
                         na_rel=_NA_REL if ai else ""))
    # ---- B 人工离线数据绑定（全组U/P）----
    b = [
        ("B01", "添加/删除数据输入；被引用输入删除的确认/拒绝及引用完整性"),
        ("B02", "输入重命名/切换；条件和查询结果不串"),
        ("B03", "切数据目录；旧字段/映射不误用，样例schema匹配"),
        ("B04", "选择对象范围；单/多对象、来源和querySignature正确"),
        ("B05", "指定测点；名称/编码/单位和类型一致"),
        ("B06", "时间预设；各已声明枚举独立参数实例"),
        ("B07", "自定义起止；绝对窗/倒置/缺失/跨日，固定全数据"),
        ("B08", "interval粒度；记录间隔与完整条数正确"),
        ("B09", "七种aggregation；与实际reducer/mapping一致，非法值拒绝"),
        ("B10", "composite报表类型/版本；样例语义和签名正确"),
        ("B11", "状态筛选；结果状态与源记录可核对"),
        ("B12", "groupBy；分组键和值正确"),
        ("B13", "limit；可见行/源记录/合计区别清楚"),
        ("B14", "normal/empty/error场景；首次状态与错误信息准确"),
        ("B15", "查询当前输入；结果与当前签名一致"),
        ("B16", "查询所有输入；逐输入成功/失败，不能只看一个"),
        ("B17", "槽位绑定/解绑/改输入；其他槽位不变"),
        ("B18", "清除组件全部绑定；确认/取消、模拟回退标记准确"),
        ("B19", "各图型字段映射、系列分组；九shape适用分支逐一，完整数据对应"),
        ("B20", "指标/文字reducer；枚举结果与单位正确"),
        ("B21", "表格勾选列；列顺序/名称/值对齐"),
        ("B22", "文本模板/字段token；静态片段、重复/无效字段、缺值正确"),
        ("B23", "生成离线规则建议草案；尚未应用与应用结果分开，无模型冒充"),
        ("B24", "Apply须全部被引用输入查询成功/签名新鲜/非空；改条件后不重查应阻止"),
    ]
    for cid, desc in b:
        caps.append(_cap(cid, "B", "U/P", "", desc, ai=False,
                         source="data-binding.js, data-binding-samples.js, offline_binding.py",
                         fixture="FX-BOUND",
                         l1=["L1.K12"],
                         l2=[f"L2.UI.{cid}.base"] if cid in {"B07", "B09", "B15", "B17", "B19", "B24"} else []))
    # ---- J 人工JSON编辑（全组U）----
    j = [
        ("J01", "打开/格式化JSON；语义无变化"),
        ("J02", "编辑即时预览；正式定义不提前写"),
        ("J03", "保存合法配置；真实ECharts校验后持久化与刷新"),
        ("J04", "取消/Esc；零变更并恢复焦点"),
        ("J05", "JSON语法/结构/图表错误；清晰定位，保留输入和原设计"),
        ("J06", "无变化保存；正式版本不增"),
        ("J07", "弹窗期间原目标删除/版本变化；过期保存拒绝"),
        ("J08", "人工layout合法/越界/重叠；有效保存，非法不半写"),
    ]
    for cid, desc in j:
        caps.append(_cap(cid, "J", "U", "", desc, ai=False,
                         source="component-code.js", fixture="FX-CHART",
                         l1=["L1.K23"],
                         l2=[f"L2.UI.{cid}.base"] if cid in {"J03", "J05", "J06", "J08"} else []))
    # ---- D 数据目录元数据（全组U）----
    d = [
        ("D01", "浏览目录分类/树展开折叠；当前选中与详情一致"),
        ("D02", "搜索名称/编码/描述与清空；空结果可恢复"),
        ("D03", "打开详情；字段/来源/维度/适用/限制完整"),
        ("D04", "新增自定义业务；合法ID/name/分类可保存刷新"),
        ("D05", "编辑既有业务元信息；只改目标，保留ID"),
        ("D06", "来源/维度/适用/限制多行编辑；空白和顺序语义正确"),
        ("D07", "字段添加/删除；数量边界与至少一字段规则"),
        ("D08", "字段名/类型/单位/含义；每字段独立检查"),
        ("D09", "重复ID/name/字段与非法值；明确拒绝，不覆盖原件"),
        ("D10", "未保存关闭/切目录确认与取消；数据无暗写"),
        ("D11", "两窗口并发修改；冲突不静默覆盖"),
        ("D12", "刷新/清本地缓存；本地元数据边界清楚，不宣称服务器归档"),
    ]
    for cid, desc in d:
        caps.append(_cap(cid, "D", "U", "", desc, ai=False,
                         source="data-catalog.js, custom-catalog.js", fixture="",
                         l2=[f"L2.UI.{cid}.base"] if cid in {"D01", "D04", "D09", "D11"} else []))
    # ---- P 面板、输入与可用性（全组U）----
    p = [
        ("P01", "组件属性/数据模式切换；选择与未保存状态正确"),
        ("P02", "配置区折叠/展开；不丢状态"),
        ("P03", "右侧宽度/配置高度/调试高度拖动；尺寸边界与刷新持久化"),
        ("P04", "面板方向键16px步进；双击/Enter复位，焦点正确"),
        ("P05", "Enter发送/Shift+Enter换行；只发送一次，原换行完整"),
        ("P06", "输入法组合键Enter；候选字确认不能误发送"),
        ("P07", "弹窗焦点、Esc、遮罩关闭；回焦可继续操作，状态与确认边界正确"),
        ("P08", "窄/宽视口与resize；输入/预览/应用可到达，图表完整不遮挡"),
    ]
    for cid, desc in p:
        caps.append(_cap(cid, "P", "U", "", desc, ai=False,
                         source="workspace-panels.js, data-binding.js, app.js", fixture="",
                         l2=[f"L2.UI.{cid}.base"] if cid in {"P05", "P06", "P07"} else []))
    # ---- R 会话、草案、版本、发布和归档 ----
    r = [
        ("R01", "A", "E", "缺必要目标/参数时澄清，固定补答后完成，正式设计确认前不动"),
        ("R02", "A", "E", "未应用草案续修；r2继承r1的图型/时间/已确认条件"),
        ("R03", "A", "Q", "草案期间插入咨询；零隐式应用且仍有效草案保留"),
        ("R04", "A", "E", "应用后继续修改；从已落库新基线及有效供数条件开始"),
        ("R05", "A", "E", "问题期间换新任务/取消旧意图；不把新需求吞成旧字段答案"),
        ("R06", "U/P", "", "未选/已删目标发送与保存屏障失败；无错误生成、输入保留"),
        ("R07", "U/P", "", "消息去重、busy、同ID异内容；模型和候选不重复"),
        ("R08", "U/P", "", "真实SSE增量、错误/终态与Trace关联"),
        ("R09", "U/P", "", "断流/丢final/刷新按真实requestId或messageId找回，无二次生成"),
        ("R10", "U/P", "", "预览确切修订，重复预览供数稳定，不重新调用模型"),
        ("R11", "U/P", "", "打开/关闭预览三时点正式画布完整数据不变"),
        ("R12", "U/P", "", "真实按钮确认指定修订，预览与应用刷新完整一致"),
        ("R13", "U/P", "", "同键/异键重复Apply、双击与丢回执；唯一版本/逻辑回执"),
        ("R14", "U/P", "", "旧修订/旧基线/目标消失/锁定/越权拒绝，无半写入"),
        ("R15", "U/P", "", "放弃草案、刷新与迟到续修，终态不复活"),
        ("R16", "U/P", "", "真实失败后显式重试，首试/重试分别报告"),
        ("R17", "P", "", "Stop API与迟到执行守卫；页面无停止入口时UI项保留PRODUCT_GAP"),
        ("R18", "U/P", "", "SKIPPED/旧凭据补验证，失败保留，成功才允许Apply"),
        ("R19", "U/P", "", "无变化不增版；仅定义/仅供数变分别增版"),
        ("R20", "U/P", "", "历史列表/详情和恢复；直接及继承供数作为新版本原子恢复"),
        ("R21", "U/P", "", "发布说明、必填槽模拟许可、过期弹窗/目录变化/非法绑定校验"),
        ("R22", "U/P", "", "发布确切设计版，冻结定义/绑定；当前画布后改不污染"),
        ("R23", "U/P", "", "发布但不激活/激活/切换旧发布；设计版本不隐式回退"),
        ("R24", "U/P", "", "发布启停，刷新保持；停用不增运行，旧归档仍可读"),
        ("R25", "U/P", "", "正常模拟运行completed且failures=[]，各组件/槽结果完整"),
        ("R26", "U/P", "", "empty/bound_error/运行异常归档；负例不能当正常通过"),
        ("R27", "U/P", "", "双发布双运行后改设计/绑定/窗口，旧运行完整结果仍等于旧归档"),
        ("R28", "U/P", "", "清页面缓存/重建服务后历史、发布、run与有效草案恢复，各自身份不串"),
    ]
    for cid, en, sp, desc in r:
        ai = en.startswith("A")
        caps.append(_cap(cid, "R", en, sp, desc, ai=ai,
                         source="report-assistant.js, report-agent-api.js, report-publication.js, backend main.py/report_agent.py/component_workspace.py/execution_guard.py/simulation_runner.py/sqlite_store.py",
                         fixture="FX-CHART" if ai else "FX-SUPPLY",
                         l1=["L1.K16", "L1.K17", "L1.K18", "L1.K19", "L1.K20"] if ai else
                            ["L1.K16", "L1.K19", "L1.K24", "L1.K25", "L1.K26", "L1.K27", "L1.K28"],
                         l2=[f"L2.REAL.{cid}.direct.base"] if ai else [f"L2.UI.{cid}.base"],
                         na_rel=_NA_REL))
    # ---- 覆盖完整性核对 ----
    ids = [c.cid for c in caps]
    assert len(ids) == len(set(ids)), "能力ID重复"
    ai_rows = [c for c in caps if c.ai_matrix]
    return caps


def ai_matrix_rows(caps: list[Capability]) -> list[Capability]:
    return [c for c in caps if c.ai_matrix]


def expand_plan_cells(caps: list[Capability]) -> list[dict]:
    """按03 §3/§4 展开计划格：AI行六类适用格 + 八类扰动格。

    E/Q 行的 relative 格记 N/A 并写理由；其余默认适用。
    返回计划格列表（含caseId、输入类别、适用性、N/A理由）。
    """
    cells: list[dict] = []
    for cap in ai_matrix_rows(caps):
        base = cap.cid
        for cls in SPEECH_CLASSES:
            cid = f"L2.REAL.{base}.{cls}.base"
            if cls == "relative" and cap.speech in {"E", "Q"} and not cap.na_relative_reason:
                # 只对没有任何数值增量语义的行给出通用N/A理由
                na = _NA_REL
            elif cls == "relative" and cap.speech in {"E", "Q"}:
                na = cap.na_relative_reason or _NA_REL
            else:
                na = ""
            cells.append({"caseId": cid, "capabilityId": f"CAP.{base}",
                          "inputCategory": cls, "kind": "speech",
                          "applicable": na == "", "naReason": na,
                          "fixture": cap.fixture, "seed": cap.desc})
        for tag in NOISE_TAGS:
            cells.append({"caseId": f"L2.REAL.{base}.noise.{tag}",
                          "capabilityId": f"CAP.{base}", "inputCategory": f"noise.{tag}",
                          "kind": "noise", "applicable": True, "naReason": "",
                          "fixture": cap.fixture, "seed": cap.desc})
    return cells


def plan_totals(caps: list[Capability]) -> dict:
    cells = expand_plan_cells(caps)
    speech = [c for c in cells if c["kind"] == "speech"]
    noise = [c for c in cells if c["kind"] == "noise"]
    return {
        "capabilityRows": len(caps),
        "aiMatrixRows": len(ai_matrix_rows(caps)),
        "manualProtocolRows": len(caps) - len(ai_matrix_rows(caps)),
        "speechCellsTotal": len([c for c in speech if c["applicable"]]),
        "speechCellsApplicable": len([c for c in speech if c["applicable"]]),
        "speechCellsPlanned": len(speech),
        "speechCellsNA": len([c for c in speech if not c["applicable"]]),
        "noiseCells": len(noise),
        "planCellsTotal": len(cells),
    }


# ---------------------------------------------------------------------------
# 类型转换矩阵（03 §5 / L1.K03）：306 有向 + 18 同型
# ---------------------------------------------------------------------------

def transition_matrix() -> list[dict]:
    out = []
    for src in REPORT_COMPONENT_TYPES:
        for dst in REPORT_COMPONENT_TYPES:
            if src == dst:
                out.append({"from": src, "to": dst, "kind": "same_type", "caseId": f"L1.K03.same.{src}"})
            else:
                out.append({"from": src, "to": dst, "kind": "directed", "caseId": f"L1.K03.conv.{src}__{dst}"})
    return out


# ---------------------------------------------------------------------------
# 必测组合（03 §6.2）与高负荷（03 §6.3）与上下文（03 §7）
# ---------------------------------------------------------------------------

COMBOS = [
    ("CP01", "G04+C14：柱转折线并第一条红", "line、红、完整原数据、其他series不变", ["CAP.G04", "CAP.C14"]),
    ("CP02", "C18+C15：轴名+图例", "两项均可见，series/data保持", ["CAP.C18", "CAP.C15"]),
    ("CP03", "C24+C25+C26：平滑+线宽+点", "三个style分别生效", ["CAP.C24", "CAP.C25", "CAP.C26"]),
    ("CP04", "C31+C14+C33：加series+改色+排序", "名称/颜色/数据始终对应，旧series完整", ["CAP.C31", "CAP.C14", "CAP.C33"]),
    ("CP05", "C34+C35+C36：环半径+中心+标签", "几何和标签实际生效，份额完整", ["CAP.C34", "CAP.C35", "CAP.C36"]),
    ("CP06", "X04+X06+X07：第一段文字+字号+颜色", "只改第一段，第二段/B不动", ["CAP.X04", "CAP.X06", "CAP.X07"]),
    ("CP07", "X05+X17：Markdown+槽token", "安全Markdown和动态值同时正确", ["CAP.X05", "CAP.X17"]),
    ("CP08", "M04+M08+M09：指标名+精度+千分位", "值/单位不变，0/负值适用对照", ["CAP.M04", "CAP.M08", "CAP.M09"]),
    ("CP09", "M13+M18：列数+单项样式", "排版与继承覆盖同时正确", ["CAP.M13", "CAP.M18"]),
    ("CP10", "T04+T03+T10：改列名+列顺序+隐藏另一列", "稳定key和值不丢，隐藏列可恢复", ["CAP.T04", "CAP.T03", "CAP.T10"]),
    ("CP11", "T07+T08+T11：格式+精度+千分位", "三要求兼容时各有效，冲突组合须说明", ["CAP.T07", "CAP.T08", "CAP.T11"]),
    ("CP12", "T21+T23：全局样式+指定列覆盖", "作用域/优先级正确", ["CAP.T21", "CAP.T23"]),
    ("CP13", "I05+I06+I08：适配+定位+透明度", "图像来源不变，三个效果可见", ["CAP.I05", "CAP.I06", "CAP.I08"]),
    ("CP14", "K02+S01+S08：新增内层图+新槽+引用", "新图实际带数，旧图/外层不变", ["CAP.K02", "CAP.S01", "CAP.S08"]),
    ("CP15", "K08+K09：换位置+内部大小", "无重叠，目标方向和大小正确", ["CAP.K08", "CAP.K09"]),
    ("CP16", "S10+X19：共享数据+总结", "图/表/文同数据，文案每条事实可追溯", ["CAP.S10", "CAP.X19"]),
    ("CP17", "S12+C14：换一个槽的窗+改色", "正确换数并增供数身份，无关槽不变", ["CAP.S12", "CAP.C14"]),
    ("CP18", "B07+B09+B19：人工改窗+聚合+映射", "三次真UI操作，签名新鲜且实际完整结果一致", ["CAP.B07", "CAP.B09", "CAP.B19"]),
    ("CP19", "R20+R04：恢复旧版+继续设计", "新基线正确，继承供数不串新值", ["CAP.R20", "CAP.R04"]),
    ("CP20", "R22+R25+R27：发布+运行+变更后看旧run", "定义冻结和物化冻结分别正确", ["CAP.R22", "CAP.R25", "CAP.R27"]),
    ("CP21", "R03+R02：待确认中咨询再续修", "咨询零写入，r2从r1继承", ["CAP.R03", "CAP.R02"]),
    ("CP22", "C14+外层宽度/全局主题要求", "合法部分与越界部分逐项说明；只提交有明确范围的合法候选，零越界", ["CAP.C14"]),
    ("CP23", "展示修改+真实测点取数", "首版限制明确，不声称真实取数/数据Agent完成", []),
    ("CP24", "删除有绑定子项+加新图", "不暗删查询；明确阻断/替代方案，其他合法部分不静默冒充全完成", ["CAP.K03"]),
]

HIGH_LOAD_TIERS = {
    "4": ["左温度图改line", "第一series红", "纵轴名“温度℃”", "右说明第一段改“离线样例”"],
    "5": ["左温度图改line", "第一series红", "纵轴名“温度℃”", "右说明第一段改“离线样例”", "说明字号改18"],
    "7": ["左温度图改line", "第一series红", "纵轴名“温度℃”", "右说明第一段改“离线样例”", "说明字号改18",
          "隐藏左子图标题", "右说明背景浅灰"],
    "8": ["左温度图改line", "第一series红", "纵轴名“温度℃”", "右说明第一段改“离线样例”", "说明字号改18",
          "隐藏左子图标题", "右说明背景浅灰", "只把左子图线宽改3（尾项）"],
}
HIGH_LOAD_VARIANTS = ["V", "U", "M", "C", "X"]
HIGH_LOAD_ORDERS = ["O1", "O2", "O3"]

CONTEXT_CASES = {
    "CT01": ("未应用r1柱改线→“颜色再改红”", "r2保留line及原数据，r1历史不变"),
    "CT02": ("已应用line→“还是刚那张，线加粗”", "新基线修改，沿用已应用供数"),
    "CT03": ("两内层同名温度图→指代“那张”→补“左边”", "必要澄清后只改左图"),
    "CT04": ("缺时间且会改变业务含义→补绝对窗", "原条件保留，新窗明确且仅相关槽换数"),
    "CT05": ("问题期间插入只读咨询→再补答", "不把咨询吃成字段，不丢有效问题"),
    "CT06": ("问题期间“算了，先改说明文字”", "旧问题不强吞新任务，原条件状态明确"),
    ("CT07"): ("澄清A→改选B→回答A问题", "原request/question/target仍是A"),
    "CT08": ("澄清→刷新/重开→固定补答", "pendingQuestion正确恢复，不作为新无上下文需求"),
    "CT09": ("先有两条可见方案→“用第二个”", "按实际可见顺序和语义，不能按内部默认编号"),
    "CT10": ("相同方案短/长前言配对+live对照", "只改变前言长度，三因素同例成立"),
    "CT11": ("没有选项时“第二个”", "追问编号含义，零错误草案"),
    "CT12": ("越界编号0/99/“倒数那个”", "不选错方案，澄清可恢复"),
    "CT13": ("前后两组方案→“还是上次第二个”", "历史组定位明确或澄清，不默选最新"),
    "CT14": ("用户改口时间/颜色，下一轮仅“其它照旧”", "撤回条件不复活，保留最新有效条件"),
    "CT15": ("跨午夜续修“只改颜色”", "原窗口、完整数据与identity保持"),
    "CT16": ("应用后人工改版→“和刚才一样”", "按当前事实核对，过期记忆不覆盖新设计"),
    "CT17": ("非任务闲聊夹在r1/r2中", "不应用、不丢有效草案，不污染任务条件"),
    "CT18": ("长对话中切同名组件，再说“当前这张”", "当前新任务只改新目标，原A候选留所属历史"),
}

# 06 固定交互脚本（UX10 + PV12 + CQ08 + IO10 + HR10 + ED10 = 60 模板）
INTERACTION_SCRIPTS: list[tuple[str, str, str]] = [
    ("UX01", "无选区先闲聊，再发明确修改请求", "闲聊可结束；修改提示先选组件，零误候选/增版"),
    ("UX02", "同名A/B反复点选，最终B；发送“只改当前卡第一段”", "发送时目标B，A和其历史草案不串"),
    ("UX03", "新增卡后立即发送；保存响应挂起再连续点发送/Enter", "保存先完成、一次消息，不使用临时ID/错误基线"),
    ("UX04", "新卡保存注入失败→点发送→修复后显式再发", "首试不调用模型、输入不丢；第二次保存成功才生成"),
    ("UX05", "保存准备中切另一报表/取消设计", "旧准备不在新报表发聊天；原输入和报表归属可恢复"),
    ("UX06", "处理期间双击发送、快速Enter、换焦点再发", "UI busy防护，后端认领不重复，输入与当前执行一致"),
    ("UX07", "Shift+Enter多行、输入法候选字Enter，再真实发送", "换行/候选字不触发发送；最终消息完整且一次"),
    ("UX08", "拖动/缩放时Esc、失焦、移出边界；分别再刷新", "恢复/保存按实际交互契约，无丢卡/重叠/悬挂拖动"),
    ("UX09", "小视口/面板收窄→开预览/查看错误→调整尺寸", "输入/确认/关闭可到达，图表完整resize，不改业务数据"),
    ("UX10", "页面确认锁定→刷新→尝试手工编辑/AI/Apply，再另开草稿", "UI与服务端锁态一致；缺接线留PRODUCT_GAP"),
    ("PV01", "正式同组件24点→打开48点候选→强制重绘→关闭→再开并确认→刷新", "三时点正式24点不变；确认后刷新48点完整等于预览"),
    ("PV02", "同r1连续打开/关掉/再开3次", "同候选完整供数/凭据，不重调模型、不增版、不污染画布"),
    ("PV03", "r1打开未应用→续修r2→旧弹窗确认r1", "明确STALE_REVISION/失效提示，零增版，不能暗应用r2"),
    ("PV04", "r1旧窗口保留→另一窗口产生r2→旧窗口放弃r1", "不能误弃r2，当前草案/正式数据正确"),
    ("PV05", "r1未应用→先咨询→再续修改色→应用", "咨询不改版，r2继承r1图型与条件，最终只增一版"),
    ("PV06", "r1有效→续修候选非法/渲染失败→再开r1", "失败独立报告；仍有效r1可见，错误候选未落库"),
    ("PV07", "双击Apply/两页面同修订同时Apply", "一次逻辑提交/版本/回执，页面不显示矛盾状态"),
    ("PV08", "r1窗口一Apply、窗口二放弃，控制两种提交先后", "唯一终态，失败方明确冲突，不回滚成功结果或复活草案"),
    ("PV09", "已受理续修、停候选写前→另一窗口放弃→释放", "放弃零增版，迟到候选不可复活，刷新无旧待确认"),
    ("PV10", "Apply已服务端提交→截断回包→刷新/显式再点", "权威结果可恢复，沿原身份幂等，零重复增版"),
    ("PV11", "r1待确认→人工改名/拖动/改绑定保存→旧Apply", "逐子场景基线冲突，人工结果不被覆盖"),
    ("PV12", "r1待确认→删除目标→预览/Apply/续修", "TARGET_GONE或明确失效，不选择另一同名卡，零误写"),
    ("CQ01", "A待答→选B→回答A当前问题", "关联原request/question与A，B不变"),
    ("CQ02", "待答→刷新/退出再开→回答编号/短补答", "问题与上下文恢复；若pendingQuestion丢失留实证缺口"),
    ("CQ03", "问题1已被问题2替代→旧页面答问题1", "不覆盖问题2，提示当前问题；新问题可继续"),
    ("CQ04", "同问题两页面同时补答或双击发送", "一次认领，重复/旧答不生成第二候选"),
    ("CQ05", "澄清等待→“这张横轴是什么”→再补原条件", "咨询不被吞成条件，必要问题仍可续接"),
    ("CQ06", "澄清等待→“算了，先把说明改成离线样例”", "新任务与旧任务替代关系明确，不把整句写进旧参数"),
    ("CQ07", "待答→另一页推进版本/删目标/历史恢复→旧补答", "原基线失效，旧任务关闭，不在新版本误用旧条件"),
    ("CQ08", "长回复末尾有方案→滚动查看→选编号→刷新后确认", "实际选项语义/顺序及草案身份一致；前序无选项则后续NOT_REACHED"),
    ("IO01", "A实际首delta后改选B，释放后续delta/final", "请求目标仍A，B完整数据不动；最终草案标明A"),
    ("IO02", "A请求实际受理→UI切报表B→分别释放stage/delta/final", "B画布/选区/会话/候选/提示不受A污染，回A能找结果"),
    ("IO03", "A预览请求挂起→切B/关闭弹窗→释放", "旧预览不能弹到B，B供数不变"),
    ("IO04", "A Apply响应挂起→切B→释放", "A后台可完成，B状态不被替换，回A读实际结果"),
    ("IO05", "A Apply已成功，随后GET挂起→切B→释放GET", "二次异步回包也查归属，不能把A定义/版本灌进B"),
    ("IO06", "首delta后刷新或断网，后台继续→按真实messageId找回", "同request/proposal终态，生成次数一次，能继续预览/确认"),
    ("IO07", "候选已落库但final丢失，页面保持打开", "正确reconcile，无第二次生成，同修订/供数找回"),
    ("IO08", "A断流核对GET挂起→切B→释放；HTTP/解析错误迟到", "await后归属仍核对，A错误/恢复不能append进B"),
    ("IO09", "明确生成失败→用户点真实重试→改选B", "首失败保留；重试用原意图/目标，成功不覆盖首试结论"),
    ("IO10", "模型中/候选写前点真实停止，再等迟到结果", "有真实控件才执行UI，最终STOPPED且无迟到候选；无控件列PRODUCT_GAP"),
    ("HR01", "看v1→恢复为新设计版→刷新→再看v1/v2", "新版等于来源有效定义/供数，原历史不改"),
    ("HR02", "A v2用X→v3只改B→v4 A用Y→UI恢复v3", "A恢复继承X，B恢复v3数据；完整序列比对，关联原子"),
    ("HR03", "恢复确认弹窗开着→另一页推进版本→点恢复", "旧baseVersion冲突，不能覆盖新设计"),
    ("HR04", "发布R1→改设计→发布R2→切活动R1", "两快照各自冻结；切发布不回退当前设计"),
    ("HR05", "发布弹窗打开→改草稿/目录→点击发布", "过期预览拒绝，重开后才发布指定版"),
    ("HR06", "不激活发布→查看历史→再激活/启停→刷新", "活动指针/enable正确持久化，未激活不误启用"),
    ("HR07", "停用→点运行→启用→运行→再停用→查看旧run", "停用不增运行；正常run完成可读，停用不删归档"),
    ("HR08", "R1/run1→人工换绑定窗→R2/run2→再看run1", "run1完整24点等归档，现画布12点，两个来源都留证"),
    ("HR09", "连续在发布详情/运行详情/画布之间开关切换", "旧定义与旧物化结果各用正确来源，无供数map/图表实例污染"),
    ("HR10", "正常/empty/error分别发布或运行→查详情→刷新/重建服务", "正向completed且failures=[]；负向明确拒绝/失败归档"),
    ("ED01", "JSON合法/非法内容→预览→取消/Esc→重开", "正式内容未提前改，非法输入和错误可见，焦点正确"),
    ("ED02", "JSON编辑中→另一页删目标/改版→保存", "失效保护，无半保存/错目标"),
    ("ED03", "表格后页编辑→删前页行→返回/保存→刷新", "稳定行/列对应，无页码索引删错/丢数据"),
    ("ED04", "文本块排序→插槽token→删除槽确认/取消", "块ID/引用正确，人工删槽清理规则与取消无变化分别验证"),
    ("ED05", "离线查询成功→改时间/对象/聚合但不重查→Apply", "旧querySignature不能应用；重查成功才可提交"),
    ("ED06", "多输入一个成功一个失败/空→全量查询/Apply", "被引用输入必须有效非空，失败不被另一个成功掩盖"),
    ("ED07", "查询在途→切输入/目标/报表→返回", "结果归原输入/签名，迟到回包不覆盖新条件"),
    ("ED08", "图片上传中→关弹窗/切图→上传完成", "资源持久边界清楚，不把结果写给新目标/已关草案"),
    ("ED09", "同resourceId重开、清IndexedDB/新context再开；worker真实试渲染", "用户页与worker分别验ready/解码/来源；缺资源明确占位/缺口"),
    ("ED10", "自定义目录未保存→切目录/关闭；两窗口并发改同项", "离开确认/取消正确，并发不静默覆盖，元数据非真实查询"),
]


def high_load_cases() -> list[dict]:
    out = []
    for tier, reqs in HIGH_LOAD_TIERS.items():
        for var in HIGH_LOAD_VARIANTS:
            for order in HIGH_LOAD_ORDERS:
                out.append({
                    "caseId": f"L2.REAL.M8.{var}.{order}" if tier == "8" else f"L2.REAL.M{tier}.{var}.{order}",
                    "tier": tier, "variant": var, "order": order,
                    "requirements": len(reqs), "fixture": "FX-CUSTOM",
                })
    return out


# ---------------------------------------------------------------------------
# 冻结manifest与哈希
# ---------------------------------------------------------------------------

def build_manifest() -> dict:
    caps = build_catalog()
    transitions = transition_matrix()
    manifest = {
        "schemaVersion": 1,
        "frozenAtSource": "09测评章节/02-新版能力覆盖清单.md 等 00-06",
        "capabilities": [asdict(c) for c in caps],
        "planCells": expand_plan_cells(caps),
        "planTotals": plan_totals(caps),
        "transitions": transitions,
        "combos": [{"id": cid, "desc": d, "criteria": c, "capabilities": cp,
                    "cases": [f"L2.REAL.{cid}.same_turn.O1", f"L2.REAL.{cid}.cross_turn.O1"]}
                   for cid, d, c, cp in COMBOS],
        "highLoad": high_load_cases(),
        "repeatCases": ["L2.REAL.M8.REPEAT.user", "L2.REAL.M8.REPEAT.transport", "L2.REAL.M8.REPEAT.apply"],
        "contextCases": [{"id": k, "procedure": v[0], "criteria": v[1],
                          "caseId": f"L2.REAL.{k}.base"} for k, v in CONTEXT_CASES.items()],
        "interactionScripts": [{"id": sid, "procedure": p, "criteria": cr,
                                "caseId": f"L2.UI.{sid}.base"} for sid, p, cr in INTERACTION_SCRIPTS],
        "noiseTags": NOISE_TAGS,
        "speechClasses": SPEECH_CLASSES,
        "componentTypes": REPORT_COMPONENT_TYPES,
        "slotShapes": SLOT_SHAPES,
    }
    return manifest


def manifest_hash(manifest: dict) -> str:
    blob = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()
