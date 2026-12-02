# 清结算差错智能治理 Agent

针对传统收单机构日终长短款排查耗时长、跨通道规则复杂的痛点, 构建"对账引擎(确定性) + 治理 Agent(LLM) + 人机协同工作台"三层体系。

**核心原则**: 规则引擎管"数对不对", LLM 管"为什么错", 人管"敢不敢做", 账务执行永远由代码完成。

- 业务规范: `docs/channel-bank.md`(通道) / `docs/agent-policy.md`(分润, 费率级差模型)
- 数据模型: `docs/check-bill-pg.sql`(PostgreSQL) / `docs/check-bill.sql`(MySQL 存档)
- 技术方案: `docs/technical-design.md` ｜ LangGraph 流转详解: `docs/langgraph-flow-explained.md`
- 学习笔记: `docs/python-syntax-notes.md`(Python 语法速查, 含 Java 对照)

## 技术栈

Python 3.12 / FastAPI / SQLAlchemy 2.0 / PostgreSQL / LangGraph(PostgresSaver 持久化) / React 18 + Antd 5 + Vite

## 架构一览

```
┌────────────────────────────────────────────────────────┐
│ 第一层 对账引擎(确定性, 零 LLM)                          │
│  文件三道校验(MD5/字段/汇总) → 双向匹配 → 容差降噪 → 入池  │
├────────────────────────────────────────────────────────┤
│ 第二层 治理 Agent(LangGraph 五节点状态机)                 │
│  intake → investigate(LLM 查证) → propose(LLM 报告)     │
│        → approval(白名单自动/审批卡点) → execute(纯代码)  │
├────────────────────────────────────────────────────────┤
│ 第三层 工作台(FastAPI + React, 同端口 8100)               │
│  差错池/批次概览/顺延台账/时间线/审批/导出                 │
└────────────────────────────────────────────────────────┘
```

## 目录结构

```
check-bill/
├── docs/                # 规范/方案/学习文档
├── checkbill/
│   ├── config.py        # 集中配置(pydantic-settings, fail fast)
│   ├── dicts.py         # 全部码表(单一事实来源, 库内存数字编码)
│   ├── db.py            # SQLAlchemy 引擎/会话
│   ├── errors.py        # 类型化异常
│   ├── log.py           # 结构化 JSON 日志
│   ├── models.py        # ORM(与 DDL 一一对应)
│   ├── profit.py        # 分润链计算(代理表驱动, 费率级差模型)
│   ├── recon/           # 对账引擎(纯规则, 无 LLM)
│   │   ├── loader.py    # 对账文件流式解析/MD5/汇总校验/分批入库
│   │   ├── matcher.py   # 双向逐笔匹配 + 日切容差 + 顺延台账
│   │   ├── classifier.py# 差错入池 + 批次汇总
│   │   └── runner.py    # 批次编排
│   ├── agent/           # LangGraph 归因 Agent
│   │   ├── graph.py     # 五节点图 + PostgresSaver + interrupt 审批卡点
│   │   ├── tools.py     # 6 个查证工具(查流水/账单/查单/分润/政策)
│   │   ├── models.py    # 归因报告/审批决策(Pydantic Schema)
│   │   └── executor.py  # 处置执行(白名单动作, 幂等)
│   ├── api/             # FastAPI(REST + 静态托管前端)
│   └── main.py          # CLI 入口
├── web/                 # React 工作台(Antd, npm run build 产物由后端托管)
├── scripts/
│   ├── seed.py          # 灌入 9 Case 测试数据(幂等重置)
│   ├── make_bills.py    # 生成通道对账文件(CSV/SUM/MD5)
│   └── migrate_codes.sql# 全量幂等迁移(编码化 + deferred_log)
├── tests/test_recon.py  # 验收测试(10 个, 9 Case + 顺延台账)
└── data/bills/          # 对账文件目录(gitignore, 由 make_bills 生成)
```

## 快速开始(从零到跑通)

### 0. 前置条件

- Python 3.12+、Node.js 18+、PostgreSQL 14+
- 一个 OpenAI 兼容的 LLM API（归因 Agent 用；不配也能跑对账引擎和工作台）

### 1. 安装依赖

```powershell
cd check-bill
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. 配置环境变量

```powershell
copy .env.example .env    # 然后编辑 .env(各配置项说明见下方"配置说明")
```

> ⚠️ `.env` 已在 `.gitignore` 中，**绝不提交**；仓库提供 `.env.example` 模板。

### 3. 建库建表

```powershell
# psql 在 PATH 中即可; 或用完整路径(D:\tools\postgreSQL\18\bin\psql.exe)
$env:PGPASSWORD='你的密码'
psql -U postgres -h localhost -c "CREATE DATABASE checkbill"
psql -U postgres -h localhost -d checkbill -f docs\check-bill-pg.sql
```

### 4. 灌测试数据 + 生成对账文件

```powershell
.\.venv\Scripts\python.exe scripts\seed.py      # 9 Case 测试数据(幂等, 可随时重置)
.\.venv\Scripts\python.exe scripts\make_bills.py # 生成通道对账文件到 data/bills/
```

### 5. 三种操作方式(按需选)

#### 方式 A: CLI(运维/验收)

```powershell
# 日终对账(加载文件 + 匹配 + 入池)
.\.venv\Scripts\python.exe -m checkbill.main run --channel BANK_A --settle-date 2026-06-06

# 归因 Agent(--auto 演示自动审批)
.\.venv\Scripts\python.exe -m checkbill.main agent --diff-id <id> --auto
# 挂起后人工审批
.\.venv\Scripts\python.exe -m checkbill.main agent --diff-id <id> --approve --operator 财务主管
.\.venv\Scripts\python.exe -m checkbill.main agent --diff-id <id> --reject --reason "补充查单回执"
```

#### 方式 B: 工作台(日常运营)

```powershell
cd web; npm install; npm run build; cd ..
.\.venv\Scripts\python.exe -m uvicorn checkbill.api.main:app --port 8100
# 浏览器打开 http://127.0.0.1:8100
```

工作台功能: 差错池(筛选/分页/导出 CSV)、批次概览(双侧净额轧差)、顺延台账(日切缺单核销追踪)、归因时间线(证据链/根因/置信度)、审批卡点(通过/驳回回流)、两侧流水对比。

#### 方式 C: REST API(系统集成)

```powershell
# 触发异步对账 → 返回 task_id
POST /api/recon/run  {"channel":"BANK_A","settle_date":"2026-06-06"}
# 轮询任务结果
GET  /api/recon/tasks/{task_id}
# 归因/审批
POST /api/diffs/{id}/investigate
POST /api/diffs/{id}/approve    {"operator":"web_ops"}
POST /api/diffs/{id}/reject     {"operator":"web_ops","reason":"..."}
# 查询
GET  /api/diffs?page=1&page_size=20&status=1&diff_type=1
GET  /api/batches   |  /api/deferred   |  /api/diffs/{id}/timeline
GET  /api/diffs/{id}/transactions   |  /api/health
```

### 6. 验收测试

```powershell
.\.venv\Scripts\python.exe -m pytest tests -v    # 10 个测试全绿
```

## 配置说明(.env 全量)

| 变量 | 必填 | 说明 |
|---|---|---|
| `CHECKBILL_DATABASE_URL` | ✓ | PG 连接串, 例 `postgresql+psycopg://postgres:密码@localhost:5432/checkbill` |
| `CHECKBILL_LOG_LEVEL` | | 日志级别, 默认 INFO |
| `CHECKBILL_BILL_DIR` | | 对账文件目录, 默认 `data/bills` |
| `CHECKBILL_API_KEY` | | **工作台写操作鉴权**(对账/归因/审批需 `X-API-Key` 头); 为空=关闭鉴权(演示模式) |
| `CHECKBILL_LLM_MODEL_ID` | 归因用 | OpenAI 兼容模型 ID |
| `CHECKBILL_LLM_API_KEY` | 归因用 | API Key(敏感, 只放 .env 不入库) |
| `CHECKBILL_LLM_BASE_URL` | 归因用 | OpenAI 兼容服务地址 |
| `CHECKBILL_LLM_TIMEOUT` | | LLM 超时秒数, 默认 60 |
| `CHECKBILL_AGENT_MAX_STEPS` | | 归因查证步数上限, 默认 5 |

对账规则参数(费率/容差/日切窗口/金额阈值)也有对应 env, 见 `checkbill/config.py` 注释。

**安全约定**: 所有密钥只放 `.env`(已 gitignore); 仓库只有 `.env.example` 模板; 代码中零硬编码凭据。

## 码表约定

**数据库直接存数字编码**，展示统一用"数字编码 + 中文标签"（码表定义在 `checkbill/dicts.py`，总表见 `docs/technical-design.md` §5.1）：

| 码表 | 编码 |
|---|---|
| 差错等级(9 级) | 1=低 2=低中 3=中 4=中高 5=高 6=极高 7=严重 8=非常严重 9=无法挽回(现行 1/3/5) |
| 差错单状态 | 1=待处理 2=已闭环 3=已升级人工(派生态) |
| 差错类型 | 1=短款 2=长款 3=状态不一致 4=手续费差异 5=分润未冲回 6=分润未入账 7=分润重复 |
| 交易状态 | 1=成功 2=失败 3=支付中 ｜ 业务类型: 1=消费 2=退款 |
| 分润状态 | 1=已入账 2=冻结 3=已冲正 4=挂账 |
| 分润层级 | 1=服务商(SERV_888) 2=二级代理(AGT1_666) |
| 批次状态 | 1=初始化 2=正常 3=告警 |
| 顺延台账 | 1=待核销 2=已核销 3=已转真短款 |

边界约定：对账文件、模拟查单 API、LLM 归因报告契约保留通道规范英文，由入口层(loader/工具层)转码入库。

## 分润模型(费率级差, 代理表驱动)

`agent_account` 表配置代理链(层级数量不写死): `parent_agent_no`(上级) + `cost_rate`(从上级拿到的结算价)。

```
约束: 通道成本 ≤ 一级 cost_rate ≤ 二级 ≤ ... ≤ 商户费率(下级拿货价不低于上级进货价)
每级收益 = (下级 cost_rate − 自身 cost_rate) × 金额, 舍去到分(ROUND_DOWN, 宁少勿多)
上级 cost_rate == 下级时差价为 0 → 上级不吃下级差价, 全让下级
```

详见 `checkbill/profit.py` 与 `docs/agent-policy.md` §2。

## 生产部署

```bash
# 多 worker(归因流状态在 PG checkpoint, 天然支持多进程)
python -m uvicorn checkbill.api.main:app --host 0.0.0.0 --port 8100 --workers 4
```

**生产就绪能力清单**

- **异步对账**: `POST /api/recon/run` 立即返回 `task_id`, 轮询 `GET /api/recon/tasks/{id}`(多 worker 部署时任务表需换 Redis/Celery)
- **归因并发锁**: 同一差错单禁止并发归因(防双击重复触发 LLM, 409 提示)
- **写操作鉴权**: `CHECKBILL_API_KEY` 配置后, 对账/归因/审批必须携带 `X-API-Key`
- **健康检查**: `GET /api/health`(K8s liveness 探针)
- **服务端分页**: 差错池真分页, 筛选走 SQL
- **审计留痕**: 归因报告/审批人/动作清单固化在差错单 `ai_analysis_result`
- **幂等保证**: 批次重跑只删待处理差错单; 顺延台账唯一约束; 处置动作幂等跳过
- **流式大文件**: 对账文件全链路流式处理(分块 MD5/逐行解析/分批 bulk 入库), 内存与文件大小无关

## 验收清单(9 Case, 06-06 批次)

- 入池 5 笔: 长款(Case2) / 分润未冲回(Case4) / 状态不一致(Case5) / 短款(Case6, 高) / 分润未入账(Case9)
- 不入池 4 笔: Case1 伪短款顺延(日切窗口) / Case3 尾差过滤 / Case7 节假日顺延批次 / Case8 PAYING 跳过

## 里程碑

- [x] M1 对账引擎(验收测试全绿)
- [x] M2 PostgreSQL DDL 落地(check-bill-pg.sql + 9 Case 造数)
- [x] M3 LangGraph 归因 Agent(6 工具 + PostgresSaver + interrupt 审批卡点)
- [x] M4 人机协同工作台(REST API + React/Antd + 审批/驳回回流 + 生产化改造)
- [ ] M5 批量治理与报表(pgvector 政策语义检索/SSE 实时推送)
