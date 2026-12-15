# 智能报表新版后台（展示设计首版）

从零创建的独立后台：单组件展示智能体（读取现场 → 生成/续修候选 → 自动模拟供数 →
用户确认应用 → 刷新恢复 → 再次修改）。旧工程 `task - 智能报表 旧` 全程只读，
本工程的实现均为「复制可独立使用的函数/模式后在新工程内适配」，不 import 旧模块、
不连旧库、不代理旧服务。

## 目录

```
新版后台/
├── backend/                 # 新版后端（独立 venv：.venv）
│   ├── app/
│   │   ├── main.py          # FastAPI 入口（端口 8180；静态挂载 ../frontend）
│   │   ├── config.py        # 全部配置读本工程环境变量（REPORT_*）
│   │   ├── model_client.py  # 真实模型客户端（复制旧 report_design_model_client 的 __call__/_complete 后适配）
│   │   ├── fake_model.py    # 可控模型替身（规则模式 + 测试脚本模式）与输出契约解析
│   │   ├── storage/sqlite_store.py   # 新版表结构 + 共享事务（复制旧连接/事务模式，表全新）
│   │   ├── services/
│   │   │   ├── clock.py               # 可注入时钟（测试固定时钟推进租约/时间窗）
│   │   │   ├── component_contract.py  # 组件契约：展示位置/槽位校验/编辑白名单（移植原型 checkSlotContract）
│   │   │   ├── component_workspace.py # 权威工作区：一致读回/乐观锁版本/确认应用事务/预览/放弃
│   │   │   ├── simulated_data.py      # 程序模拟供数（签名不含定义版本；样式改版复用同数据）
│   │   │   ├── execution_guard.py     # 执行编号/令牌/租约/恢复（复制旧 execution_guard 思想）
│   │   │   └── report_agent.py        # 编排：请求归属→模型→校验→供数→原子发布→快照
│   │   └── tools/registry.py          # 工具登记与 manifest 导出（复制 export_manifest 组织方式）
│   └── tests/               # G1–G4 验收测试（conftest：临时库/固定时钟/替身）
├── frontend/                # 新版前端（复制自 智能报表原型 后接线；原型目录不动）
│   ├── report-agent-api.js  # 新增：API 客户端 + 服务端供数物化
│   ├── report-assistant.js  # 修改：发送/预览/应用/放弃/重试/恢复全部走后端
│   ├── app.js               # 修改：报表状态服务端权威（commit→乐观锁保存、?report= 直达、beginNew→建报表）
│   ├── data-slots.js        # 修改：materializeSlotComponent 增加服务端供数兜底
│   └── 验证/component-design-acceptance.cjs  # 新增：G5/G6 Playwright 验收
└── README.md
```

## 启动

```bash
cd backend
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8180
# 打开 http://127.0.0.1:8180/ （报表设计页；?report=<id> 直达）
```

- 用户服务默认调用智谱 glm-5.3-flash。通过环境或 `backend/.env` 配置
  `REPORT_LLM_API_KEY`，示例见 `backend/.env.example`。报表继续使用程序模拟供数。
- 隔离测试须同时显式设置 `AGENT_IMPL=fake` 和 `REPORT_TEST_SUPPORT=1`，并使用独立数据库。
- 普通本地 HTTP 启动会按实际监听地址自动启用同源 Chrome 试渲染，换端口无需另填
  `REPORT_RENDER_BASE_URL`。需要已有 Node、Playwright 与 Chrome。HTTPS/代理部署请显式
  设置后台可访问的 `REPORT_RENDER_BASE_URL`；`REPORT_RENDER_AUTO=0` 可关闭自动配置。
- `/api/system/info` 的 `renderConfigured/renderBaseUrl` 可检查是否接通渲染器配置。
  旧的未验证草案在重启后台后重新打开预览，会对原修订补做验证；验证通过前不能应用。

## API 契约（前后端同源，身份与状态语义见详细设计 02–04/05）

| 方法与路径 | 请求 | 响应/状态码 | 权威字段来源 |
| --- | --- | --- | --- |
| `POST /api/reports` | `{name, template, owner}` | `200 {reportId, version:1}` | reports/report_versions 表 |
| `GET /api/reports?user=` | — | `200 {reports:[…]}`；403 无权 | reports 表（owner 过滤） |
| `GET /api/reports/{id}?user=` | — | `200 {reportId,name,version,confirmed,template,supplies[],versions[],pendingProposal}`；404/403 | 版本指针 + supply_records |
| `POST /api/reports/{id}/definitions` | `{template, baseVersion, summary}` | `200 {reportId, version, template}`；409 VERSION_CONFLICT（乐观锁） | 人工保存推进版本；顺带把旧基线等待草案置 STALE |
| `GET /api/reports/{id}/component/session?user=` | — | `200 {sessionId, messages[], pendingProposal}` | sessions/messages/proposals |
| `POST /api/reports/{id}/component/chat` | `{message, clientMessageId, targetId?, clarification?{requestId,questionId,field,value}}` | `200 {requestId, status: COMPLETED/WAITING_CLARIFICATION/FAILED/NEED_TARGET, reply, question?, proposal?{proposalId,proposalRevision,targetId,baseVersion,summary}, inherited?}`；400 BAD_REQUEST；409 BUSY/EXECUTION_SUPERSEDED；404/403 | 同消息去重（session+clientMessageId）；请求固定 target/base 于认领时 |
| `POST …/component/proposals/{pid}/preview` | `{proposalRevision}` | `200 {componentAfter(带数), diff[], warnings[], supply{results,window,dataIdentity,generatorVersion,simulated}, status}`；409 | proposal_revisions + supply_records（只读不改状态） |
| `POST …/component/proposals/{pid}/apply` | `{proposalRevision, baseVersion, idempotencyKey}` | `200 receipt{receiptId, appliedVersion, changed, …}`；409 IDEMPOTENCY_CONFLICT/BASELINE_CONFLICT/STALE_REVISION/REVISION_NOT_FOUND/TARGET_GONE/LOCKED/CANDIDATE_REJECTED | 事务内：幂等回执→权限/锁定/基线/当前修订→白名单合入→版本+供数关联+草案状态+会话回执消息 |
| `POST …/component/proposals/{pid}/discard` | `{expectedRevision?}` | `200 {status:'DISCARDED'}`；409 STALE_REVISION | 条件更新（原子） |
| `GET /api/system/info` | — | `{agentImpl, model, mode, simulatedOnly, testSupport}` | config |
| `GET /api/system/manifest` | — | 工具能力清单（registry.export_manifest） | tools/registry |
| `POST /api/system/test-support/fail-next-generation` | `{times}` | `{armed}`；403 未启用 | 仅 `AGENT_IMPL=fake` 且 `REPORT_TEST_SUPPORT=1` |

## 持久字段（权威来源）

- **报表定义与版本**：`report_versions.definition_json`；当前指针 `reports.current_version`。
  版本只在「应用候选有实质变化」或「页面人工保存有变化」时递增。
- **请求现场**：`design_requests`（targetId/baseVersion 认领时固定；conditions/question；
  execution_no/execution_token/lease_expires_at；result/failure_reason）。
- **草案**：`proposals` + `proposal_revisions`（proposalId+proposalRevision 精确标识候选；
  状态机 DRAFT→WAITING_CONFIRMATION→APPLIED/DISCARDED/STALE，原子条件更新）。
- **应用回执**：`apply_receipts`（幂等键唯一；同键同内容返回原回执，同键异内容拒绝）。
- **模拟供数**：`supply_records`（签名=槽位身份+时间窗+参数+生成器版本，**不含定义版本**；
  首次预览持久化，应用时原地关联 result_version；纯样式/兼容图型复用同一记录）。
- **工作记忆快照**：`memory_snapshots`（session+request 一行；派生缓存不覆盖权威记录）。
- **消息**：`messages`（session+seq 唯一、client_msg_id 去重；用户消息在认领时落库，
  回复/失败在同一收尾事务补齐并把响应写回 payload 供去重回放）。

## 测试命令（分阶段验收）

```bash
cd backend
export REPORT_SESSION_DB_PATH=/tmp/report-agent-acceptance.db
# G1–G4（pytest，服务层真实入口；替身只替换模型调用）
.venv/bin/python -m pytest -q -rs tests/test_component_design_acceptance.py
# G5/G6（Playwright；先启动 8180/8181 测试服务）
cd ../frontend
BASE_URL='http://127.0.0.1:8181/' EVIDENCE_DIR=/tmp/g5-evidence \
  NODE_PATH=<playwright 安装目录>/node_modules \
  node 验证/component-design-acceptance.cjs --case main   # 或 retry / live
```

## 首版边界（与详细设计对应）

- 只启用 `component`（展示设计）模式与程序模拟供数；数据智能体、真实目录/测点、
  多模型切换、跨报表长期记忆、轮内断点续跑均不在本版范围（01/02–04 §2.3）。
- 编辑白名单：目标组件内部文字/块样式、兼容图型切换（line↔bar、pie↔donut）、
  dataSlots/slotReferences；外层卡片 ID/数量/位置/大小/顺序、报表主题、其他组件
  一律拒绝（服务端校验，非仅前端）。
- 页面的确认模板锁定仍为本地演示，未接后端；版本历史的跨会话快照恢复未提供端点
  （撤销/恢复使用本地快照）。已知限制详见交付报告。

---

## 环境与排查

### 环境（R6）
- 配置来源优先级：**环境变量 > `backend/.env`**（python-dotenv，`override=False`）。
  参见 `backend/.env.example`。`AGENT_IMPL` 默认 `real`，非法值或未启用测试支撑时指定 `fake` 都会在启动时报错。
- 日志（R2）：`REPORT_LOG_DIR`（默认 `backend/data/logs/backend.log`），RotatingFileHandler
  10 MiB × 5 备份，自动脱敏凭据。
- 数据库：`REPORT_SESSION_DB_PATH`（默认 `backend/data/report_agent.db`）。

### 隔离测试（模型替身）
```bash
cd backend
REPORT_SESSION_DB_PATH=/tmp/report-agent-acceptance.db AGENT_IMPL=fake REPORT_TEST_SUPPORT=1 \
  .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 18182
```

### real（真实 glm-5.3-flash）
```bash
cd backend
# 方式一：环境变量（优先）
REPORT_LLM_API_KEY='<id>.<secret>' AGENT_IMPL=real \
  .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8180
# 方式二：backend/.env 写 REPORT_LLM_API_KEY 后按默认方式启动
# 缺 Key 时页面显示「真实模型未配置」并暂停生成，说明缺少 REPORT_LLM_API_KEY。
```

### 观测与追踪
- 每次 HTTP 操作（聊天/流式/导入/保存/预览/应用/放弃）服务端生成 `traceId`
  （响应头 `X-Trace-Id`；错误 JSON 体也带）。
- 查询：`GET /api/traces/{traceId}?user=tester&afterSeq=0&limit=100`。
- 文件日志按同一 traceId 记录阶段与异常；日志与 Trace 均不落令牌/密钥/完整提示词。

### 流式
- `POST /api/reports/{id}/component/chat/stream`（请求体同 JSON chat）。
  事件：`stage` / `model_output_delta` / `final` / `error`；空闲 15s 保活注释。
- 断流核对：`GET …/component/requests/{requestId}` 与
  `GET …/component/requests/by-message/{clientMessageId}`（只读，不触发模型）。

### 验收命令（六项改造）
```bash
cd backend
.venv/bin/python -m pytest -q -rs tests                 # 43 passed
cd ../frontend
node --test 验证/report-agent-stream-parser.test.cjs     # 9 pass
NODE_PATH=<playwright 目录>/node_modules BASE_URL=http://127.0.0.1:18182/ \
  EVIDENCE_DIR=/tmp/ev node 验证/component-design-acceptance.cjs --case legacy|main|retry|trace|stream|isolation|mode
```
