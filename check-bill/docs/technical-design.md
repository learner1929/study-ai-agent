# 清结算差错智能治理 Agent - 技术方案 v2.0

> 前置声明：本文档只做方案设计，不含业务代码。
> 知识库依赖：`channel-bank.md` v2.2（通道政策）、`agent-policy.md` v2.0（分润政策）、`check-bill.sql` v2.0（数据模型 + 9 个测试 Case）。
> v2.0 变更：技术栈升级为 FastAPI + LangGraph + Pydantic + PostgreSQL；新增人机协同工作台设计；测试数据从 4 个 Case 扩充到 9 个。

## 1. 背景与目标

传统收单机构日终长短款排查的痛点：耗时长（人工逐笔比对）、跨通道规则复杂（每家通道日切/费率/文件格式不同）、差错归因依赖老员工经验。

本项目的目标不是"替代对账系统"，而是：

1. **对账引擎**（确定性代码）：把"比对、分类、入池"这类规则明确的活做准、做稳，不允许 LLM 参与。
2. **治理 Agent**（LLM 增强）：对入池差错做**归因分析、证据收集、处置建议**，把人从"查原因"中解放出来。
3. **闭环执行**：低风险差错自动处置，高风险差错经人机协同工作台审批后执行，全程留痕可审计。

## 2. 技术栈选型

| 层 | 选型 | 引入阶段 | 选型理由 |
|---|---|---|---|
| 后端/API | FastAPI + Pydantic v2 | 第 1 天搭骨架 | 差错池查询、审批接口、SSE 推理流推送；Pydantic 强制所有 AI 产出过 JSON Schema 校验 |
| Agent 工作流 | LangGraph + PostgresSaver | M3/M4 | 状态机同构（Intake→Investigate→Propose→Interrupt→Execute）、Checkpointer 崩溃恢复、`interrupt()` 原生人工卡点 |
| 数据库 | PostgreSQL（预装 pgvector，暂不启用向量检索） | 全程 | 一库承载业务数据 + Agent 状态 + 未来 RAG；`advisory lock` 做审批并发控制 |
| 前端 | React 18 + Ant Design 5 | M4 | 左侧 ProTable（差错池）、右侧 Timeline（推理轨迹）组件现成 |
| LLM 客户端 | 自封装薄客户端（OpenAI 兼容协议） | 全程 | LangGraph 不管 prompt 组织与重试细节，此层需自持 |
| 政策知识检索 | 文档结构化切片 + SQL 全文检索 | M3 | 文档仅两份 ~200 行，精确命中优先于语义检索；文档规模扩大后再启用 pgvector |
| ORM | SQLAlchemy 2.0 | 全程 | 配合 Pydantic 定义数据契约 |

**分层红线**：对账引擎与处置执行是确定性代码，**不进 LangGraph 图**；只有"归因 + 审批"工作流是图。LLM 只做"归因与建议"，不做"记账动作的最终决策"。

## 3. 总体架构

```
┌────────────────────────────────────────────────────────────┐
│  日终调度 (T+1 01:30)  /  工作台手动触发 (POST /api/recon/run) │
└────────────────────────────────────────────────────────────┘
          │
          ▼
┌──────────────┐   ┌──────────────┐   ┌──────────────┐
│ 1.数据接入层  │ → │ 2.对账引擎    │ → │ 3.差错池      │
│ 文件解析/校验 │   │ 逐笔三方对账  │   │ 分类入池      │
└──────────────┘   └──────────────┘   └──────┬───────┘
                                             ▼
                     ┌───────────────────────────────────┐
                     │ 4.治理 Agent (LangGraph 图)        │
                     │ Intake→Investigate→Propose        │
                     │   →interrupt(审批卡点)→Execute    │
                     │ Checkpointer: PostgresSaver       │
                     └──────────────┬────────────────────┘
                                    ▼
                     ┌───────────────────────────────────┐
                     │ 5.处置执行层 (确定性代码)           │
                     │ 补单/调账/冻结/分润入账/冲正        │
                     └──────────────┬────────────────────┘
                                    ▼
                     ┌───────────────────────────────────┐
                     │ 6.人机协同工作台 (React + Antd)     │
                     │ 左:差错池结构化数据                │
                     │ 右:Agent 推理轨迹 + 审批卡点        │
                     └───────────────────────────────────┘
```

## 4. 对账引擎流程（第 1-2 层，纯规则代码）

T+1 日终任务时序：

1. **文件获取**（01:30 后）：SFTP 拉取 `BILL_BANK_A_{settle_date}_001.csv` + 汇总文件 + MD5 → 验签 → 汇总三项校验（笔数/金额/手续费）→ 不通过则整批拒收告警。
2. **标准化入库**：解析为 `channel_bill_raw`；同批次重传按 `channel_code + settle_date` 先删后插（防重复）。
3. **批次组装**：按通道政策的**清算日**（而非自然日）组织对账批次，节假日顺延场景用 `settle_date` 对齐。
4. **逐笔匹配**（双向）：内部 → 通道以 `channel_order_no` 为 join 键；通道 → 内部反向再扫一遍，抓掉单（长款）。
5. **字段级比对**：对已匹配记录比对 `amount / fee / status`。
6. **容差过滤**（进差错池前的降噪）：
   - 手续费差异 ≤0.01 → 记"合理尾差科目"，不入池；
   - 伪短款：内部 23:00-23:30 成功且通道缺失 → 先查下一批次账单（T+2 复核视角命中即闭环），
     未命中/未生成则挂**顺延台账** `deferred_log`（状态 1=待核销），不误报短款（见 §4.1）；
   - `PAYING` 流水：双方均未终态 → 本批次跳过，等终态后重对。
7. **台账核销**（D+1 批次）：对账前先核销上一批次挂起的台账——通道账单出现 → `2=已核销`（伪短款闭环，
   并从长款反向扫描中排除）；仍缺失 → `3=已转真短款`，生成差错候选入池。
8. **分类入池**：剩下的差异按第 5 节矩阵写入 `clearing_difference_pool`，并写入 `recon_batch_result` 批次汇总。

### 4.1 顺延台账与生产 T+1 时序（v2.2）

对账文件 T+1 生成，跑 D 批次时 D+1 账单尚不存在，日切窗口内缺单无法当场定性。方案：**顺延台账**（`deferred_log`）——

1. D 批次：窗口内缺单 → 挂台账（`status=1 待核销`），不入差错池、不误报短款（若 D+1 文件已预置入库则当场闭环，兼容 T+2 复核视角）；
2. D+1 批次：对账引擎优先核销台账——通道账单出现 → `2=已核销`（伪短款闭环，且从长款反向扫描中排除）；仍缺失 → `3=已转真短款`，生成差错候选入池；
3. 幂等：`(channel_code, channel_order_no, settle_date)` 唯一约束，重跑不重复挂台账。

## 5. 差错分类与处置矩阵

| 差错类型 | 判定条件 | 归因方向 | Agent 处置建议 | 自动化等级 |
|---|---|---|---|---|
| `SHORT_ACCOUNT` 短款 | 内部 SUCCESS，通道缺失 | 伪短款（日切）/ 真短款 / 通道漏发文件 | 查单 → 有效则顺延批次或补记；无效按 E9003 升级人工 | 伪短款自动；真短款>5000 元人工 |
| `LONG_ACCOUNT` 长款 | 通道 SUCCESS，内部无/PAYING | 内部掉单 / 非本机构交易 | 查单 → 掉单补单+补分润；否则退汇建议 | ≤1000 元自动补单；超过人工 |
| `STATUS_MISMATCH` | 双方流水状态不同 | 通知丢失 / 时序差 | 以查单终态修正内部状态，联动分润冻结/解冻 | 自动 |
| `FEE_MISMATCH` | 手续费差 >0.01 | 费率配置错误 / 商户费率调整未同步 | 输出费率差异报告，转人工核对费率配置 | 全部人工 |
| `PROFIT_NOT_SETTLED` | 对账通过但 profit_settled=0 | 分润任务漏跑 / 冻结未解 | 按分润政策补入账（含层级拆分） | 自动 |
| `PROFIT_ERROR` | 已退款但分润未冲正 | 冲正任务失败 / 幂等冲突 | 按比例逐级扣回，余额不足挂账 | 自动 |
| `PROFIT_REPEAT` | 同单重复入账 | 幂等失效 | 冲销多余入账 | 自动 |

**测试数据映射**（check-bill.sql v2.0 的 9 个 Case，06-06 批次）：

| Case | 数据 | 期望行为 |
|---|---|---|
| 1 | `ORD_2026_001` 23:15 伪短款 | 命中日切容差窗口 → 顺延 06-07 批次匹配，**不入池**；分润 FROZEN→解冻 |
| 2 | `CHK_99902` 单边长款 | 反向扫描入池 LONG_ACCOUNT → 查单 → 补单+补分润 |
| 3 | `CHK_99903` 0.01 尾差 | **引擎直接过滤**，tail_diff_count+1，不入池 |
| 4 | `ORD_2026_004_R1` 退款分润未冲回 | 入池 PROFIT_ERROR → SERV 扣 0.25 / AGT1 余额 0 → 挂账 0.11 |
| 5 | `CHK_99905` 状态不一致 | 入池 STATUS_MISMATCH → 查单终态为准修正 |
| 6 | `CHK_99906` 真短款 12000 元 | 入池 SHORT_ACCOUNT，auto_level=HIGH 转人工（E9003） |
| 7 | `CHK_99907` 端午节顺延 | 按 settle_date=06-22 批次对齐，正常匹配 |
| 8 | `CHK_99908` 双方 PAYING | 跳过本批次，待终态重对 |
| 9 | `ORD_2026_009` 分润未入账 | 入池 PROFIT_NOT_SETTLED → 补入账 0.54（SERV 0.38/AGT1 0.16） |

### 5.1 码表体系（v2.1：全库编码化）

**分层约定：**
1. **数据库**：所有状态/类型/等级列一律 `SMALLINT` 存数字编码，码表由 `checkbill/dicts.py` 单点定义，列 COMMENT 即文档；
2. **对外展示**(API/前端)：输出"编码 + 中文标签"，前端 `web/src/App.jsx` 同构镜像码表；
3. **外部接口边界保留英文**：对账文件(通道规范)、模拟查单 API 返回值、LLM 归因报告契约(LOW/MEDIUM/HIGH 等枚举)是"外部接口"，原样保留英文，由入口层(loader/工具层)转码入库。

**码表总览（6 张）：**

| 码表 | 编码 → 中文 |
|---|---|
| 差错等级(9 级) | 1=低 2=低中 3=中 4=中高 5=高 6=极高 7=严重 8=非常严重 9=无法挽回（现行 1/3/5） |
| 差错单状态 | 1=待处理 2=已闭环 3=已升级人工(派生) |
| 差错类型 | 1=短款 2=长款 3=状态不一致 4=手续费差异 5=分润未冲回 6=分润未入账 7=分润重复 |
| 交易状态 | 1=成功 2=失败 3=支付中 |
| 业务类型 | 1=消费 2=退款 |
| 分润状态 | 1=已入账 2=冻结 3=已冲正 4=挂账 |
| 分润层级 | 1=服务商(SERV_888) 2=二级代理(AGT1_666)，预留扩展层级 |
| 批次状态 | 1=初始化 2=正常 3=告警 |
| 顺延台账状态 | 1=待核销 2=已核销 3=已转真短款（`deferred_log` 表，生产 T+1 时序见 §4.2） |

**差错等级详细（9 级制，值越大风险越高）：**

| 编码 | 英文 | 中文 | 说明 |
|---|---|---|---|
| 1 | LOW | 低 | 现行使用（规则引擎 LOW 级） |
| 2 | LOW_MEDIUM | 低中 | 预留 |
| 3 | MEDIUM | 中 | 现行使用（LLM 归因 risk_level=MEDIUM） |
| 4 | MEDIUM_HIGH | 中高 | 预留 |
| 5 | HIGH | 高 | 现行使用（规则引擎 HIGH 级 / 超 5000 元短款） |
| 6 | EXTREME_HIGH | 极高 | 预留（多通道扩展） |
| 7 | SEVERE | 严重 | 预留 |
| 8 | VERY_SEVERE | 非常严重 | 预留 |
| 9 | IRREVERSIBLE | 无法挽回 | 预留（如已造成资金损失且不可追回） |

**差错单状态（3 级）：**

| 编码 | 英文 | 中文 | 说明 |
|---|---|---|---|
| 1 | PENDING | 待处理 | 含"挂起等审批"子态（图 pending=true） |
| 2 | RESOLVED | 已闭环 | Execute 已执行且留痕 |
| 3 | ESCALATED | 已升级人工 | 派生态：PENDING 且 handler=MANUAL_ESCALATED，库中不落盘 |

## 6. 治理 Agent 设计（LangGraph 工作流）

### 6.1 归因工作流图

```
START → Intake(差错单加载) → Investigate(查证循环) → Propose(生成工单)
      → interrupt[自动化白名单判定]
           ├─ 白名单通过(confidence≥0.9 且 LOW 且金额≤阈值) → Execute(自动处置) → END
           └─ 不满足 → interrupt(工作台审批)
                    ├─ approve  → Execute → END
                    └─ reject(reason) → Investigate(带驳回原因重新查证, retry_count+1, 超限转人工)
```

- **Checkpointer**：`PostgresSaver`，每个差错单一个 `thread_id`（映射关系存差错池表新列），服务崩溃后可从任意节点恢复。
- **金额分级审批**：≤1000 元专员单人 interrupt；>1000 元串联两个 interrupt（专员 → 财务主管）。
- **并发恢复保护**：resume 前取 `pg_advisory_xact_lock(thread_id)`，防止双人同时审批。

### 6.2 工具集（Investigate 节点内循环调用，全部只读）

| 工具名 | 职责 | 对应政策依据 |
|---|---|---|
| `query_biz_log` | 按订单号/通道流水号查内部流水 | — |
| `query_channel_bill` | 查通道账单原始表（含相邻批次，验证伪短款顺延） | 通道规范 §1 |
| `query_order_status` | **模拟通道查单 API**（E9002/E9003 场景的核心证据源） | 通道规范 §5 |
| `query_profit_record` | 查该订单的分润入账/冻结/冲正记录 | 分润手册 §3-5 |
| `query_diff_history` | 查该通道/商户的历史差错，辅助归因 | 经验规则 |
| `read_policy` | 检索政策文档相关条款（结构化切片 + SQL 检索） | — |

### 6.3 结构化产出（Pydantic 强校验）

Investigate 的产出是一张归因报告（Pydantic model 校验后写入 `ai_analysis_result`）：

```json
{
  "root_cause": "CUT_OFF_TIME_OFFSET",
  "evidence": ["内部流水 23:15:00 成功", "本批次账单缺失", "查单接口返回 SUCCESS 且清算日为 T+2"],
  "policy_ref": "channel-bank.md v2.2 §1 日切容差窗口",
  "suggestion": "DEFER_NEXT_BATCH",
  "confidence": 0.92,
  "risk_level": "LOW"
}
```

校验失败自动重试，重试次数计入差错单 `retry_count`；超过 3 次转人工。

### 6.4 处置执行器（图外确定性代码）

Agent 的 `suggestion` 只是一张"工单"，Execute 节点内由独立执行器校验后落地。每一次执行写操作流水（谁/何时/依据哪条政策/哪个差错单/审批人），满足审计要求。

### 6.5 与 LLM 的边界（安全红线）

1. LLM 不直接生成 SQL / 不直接改账；所有账务动作是预定义工具函数。
2. 金额计算（分润拆分、冲正金额）由代码按政策公式算，LLM 只引用结果。
3. `ai_analysis_result` 保留完整证据链 + 政策条款引用，可人工复核。
4. 同一差错单的处理具备幂等性，图重跑不产生二次调账。

## 7. 人机协同工作台设计（Human-in-the-Loop Ops Dashboard）

前端 React 18 + Ant Design 5，核心形态：**左侧确定性数据，右侧 Agent 推理过程，中间审批卡点**。

### 7.1 页面区块 → 技术组件映射

| 页面区块 | 数据来源 | 技术组件 |
|---|---|---|
| 左：差错池列表/详情（结构化） | `clearing_difference_pool` + `recon_batch_result` | FastAPI REST + Pydantic 响应模型 + ProTable |
| 右：Agent 推理轨迹（Thought/Action/Observation/证据） | LangGraph `astream_events` 按节点推送 | **SSE**（追加型文本，比 WebSocket 简单） |
| 右：审批卡点（调账工单确认） | `interrupt()` 挂起点 checkpoint | FastAPI POST → `Command(resume)` 恢复 |

**单一事实来源原则**：审批卡点状态以 LangGraph Checkpoint 为准，前端读 checkpoint 的 `next` 节点判断卡在哪个环节；差错池 `status` 字段由 Execute 节点在图内更新，不自建第二套审批状态表。

### 7.2 API 契约

```
POST /api/recon/run?settle_date=          # 手动触发日终对账批次
GET  /api/batches/{settle_date}/summary   # 批次汇总(笔数/入池数/尾差/顺延/轧差)
GET  /api/diffs?status=&diff_type=&page=  # 差错池分页(左侧列表)
GET  /api/diffs/{id}                      # 差错详情(含 ai_analysis_result 证据链)
GET  /api/runs/{thread_id}/events         # SSE: 推理轨迹流(右侧时间线)
POST /api/runs/{thread_id}/approve        # 审批通过 → Command(resume)
POST /api/runs/{thread_id}/reject         # 驳回 → resume 携带原因,回到 Investigate
```

### 7.3 工程细节与安全增强

1. **thread_id 映射**：差错池表新增 `thread_id` 列，创建图会话时写入，审批请求据此定位 checkpoint。
2. **SSE 断线重连**：事件带序号，前端断线后以 `Last-Event-ID` 补拉，避免丢失中间证据。
3. **金额分级审批**：≤1000 元专员一人通过；>1000 元需财务主管二审（两个串联 interrupt 节点）。
4. **审批留痕**：approve/reject 的操作人、时间、意见与当时的建议内容一起固化到操作流水——审计要求"谁在什么证据面前批的"，而不只是"批了"。
5. **超时升级**：interrupt 挂起超过 N 个工作日未处理，日终任务自动提醒并升级主管。

## 8. 里程碑

| 阶段 | 内容 | 验收标准 |
|---|---|---|
| M1 对账引擎 | 文件解析、汇总校验、双向逐笔对账、容差降噪、分类入池（纯规则，无 LLM/Web） | 9 个 Case：Case 1/7/8 不入池、Case 3 被尾差过滤、Case 2/4/5/6/9 正确入池且类型正确 |
| M2 数据库落地 | PostgreSQL 版 DDL 重写（MySQL 方言迁移）+ 造数脚本 | check-bill.sql v2.0 全部 9 个 Case 可在 PG 重建 |
| M3 归因 Agent | LangGraph 归因图 + 6 个工具 + Pydantic 校验 + Checkpointer | 9 个 Case 的 root_cause 与第 5 节矩阵一致；kill 进程后图可恢复 |
| M4 工作台 | FastAPI 全量接口 + 审批 interrupt + React 前端 + 操作流水 | 双人审批并发不重复执行；驳回后 retry_count+1 且重新归因 |
| M5 批量治理与报表 | 按通道×类型×金额聚类的批量治理 + 批次报表 | 模拟 50 笔差错场景下自动闭环率 ≥80% |

## 9. 风险与边界

- **LangGraph 学习曲线与 API 演进**：首个图从最小闭环起步（Intake → Investigate → interrupt → Execute），跑通 Checkpointer 后再扩展；锁定版本，升级前跑回归。
- **通道扩展性**：对账引擎的文件解析和容差规则按通道隔离（策略模式思路），新增通道只加配置和解析器，不动对账主流程。
- **LLM 成本**：规则引擎能确定的（纯尾差、明确幂等冲突）不进 LLM；归因图 Investigate 循环 max_steps ≤5；批量治理先聚类再逐单。
- **知识检索升级路径**：M3 用结构化切片 + SQL 检索；当通道文档扩展到几十份、出现跨机构语义漂移时再启用 pgvector 向量检索。
- **合规提醒**：模拟环境的数据均为虚构（BANK_A、SERV_888、AGT1_666 等），不得使用真实商户号/卡号/流水号。
