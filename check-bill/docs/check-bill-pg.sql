-- ============================================================
-- 清结算差错治理 - 模拟库初始化脚本 v2.0 (PostgreSQL 方言)
-- 对应规范: channel-bank.md v2.2 / agent-policy.md v2.0 / technical-design.md v2.0
-- 说明:
--   1. 本脚本为全量重建脚本(先 DROP 后 CREATE), 与 MySQL 版 check-bill.sql 数据完全一致。
--   2. 差错池(clearing_difference_pool)初始为空: 差错由对账引擎判定后写入,
--      每个 Case 注释标注引擎期望行为, 作为 M1 对账引擎的验收标准。
--   3. 语法差异: BIGSERIAL 替代 AUTO_INCREMENT, SMALLINT 替代 TINYINT,
--      注释使用 COMMENT ON 语句, 索引/约束独立建。
-- ============================================================

SET client_encoding = 'UTF8';

-- pgvector 预留: M3 知识检索升级时再启用(需已安装扩展, 否则报错, 故保持注释)
-- CREATE EXTENSION IF NOT EXISTS vector;

-- ============================================================
-- 一、重建(级联删除, 便于反复初始化)
-- ============================================================
DROP TABLE IF EXISTS recon_batch_result,
                    agent_account,
                    profit_record,
                    clearing_difference_pool,
                    channel_bill_raw,
                    biz_transaction_log CASCADE;

-- ============================================================
-- 二、表结构(按 technical-design.md v2.0)
-- ============================================================

-- 1. 内部交易网关流水表
CREATE TABLE biz_transaction_log (
    id BIGSERIAL PRIMARY KEY,
    order_no VARCHAR(64) NOT NULL UNIQUE,
    channel_order_no VARCHAR(64),
    channel_code VARCHAR(32) NOT NULL,
    merchant_no VARCHAR(32) NOT NULL,
    business_type SMALLINT NOT NULL DEFAULT 1,
    orig_order_no VARCHAR(64),
    amount NUMERIC(12,2) NOT NULL,
    fee NUMERIC(12,2) NOT NULL,
    trade_time TIMESTAMP NOT NULL,
    settle_date DATE,
    status SMALLINT NOT NULL,
    profit_settled SMALLINT DEFAULT 0
);
CREATE INDEX idx_biz_channel_order ON biz_transaction_log (channel_order_no);
CREATE INDEX idx_biz_settle ON biz_transaction_log (channel_code, settle_date);
COMMENT ON TABLE biz_transaction_log IS '内部交易网关流水表';
COMMENT ON COLUMN biz_transaction_log.order_no IS '内部商户订单号';
COMMENT ON COLUMN biz_transaction_log.channel_order_no IS '通道流水号';
COMMENT ON COLUMN biz_transaction_log.channel_code IS '通道编码(如 BANK_A)';
COMMENT ON COLUMN biz_transaction_log.merchant_no IS '商户号';
COMMENT ON COLUMN biz_transaction_log.business_type IS '业务类型编码: 1=消费(CONSUME) 2=退款(REFUND)';
COMMENT ON COLUMN biz_transaction_log.orig_order_no IS '退款关联的原交易订单号(退款时必填)';
COMMENT ON COLUMN biz_transaction_log.amount IS '交易金额(退款为负数)';
COMMENT ON COLUMN biz_transaction_log.fee IS '商户手续费(退款为负数冲减)';
COMMENT ON COLUMN biz_transaction_log.trade_time IS '交易成功时间';
COMMENT ON COLUMN biz_transaction_log.settle_date IS '清算日(节假日顺延后), 对账批次依据';
COMMENT ON COLUMN biz_transaction_log.status IS '交易状态编码: 1=成功(SUCCESS) 2=失败(FAILED) 3=支付中(PAYING)';
COMMENT ON COLUMN biz_transaction_log.profit_settled IS '分润是否已入账: 0-未入账 1-已入账';

-- 2. 通道对账单原始表(唯一约束防重传重复)
CREATE TABLE channel_bill_raw (
    id BIGSERIAL PRIMARY KEY,
    channel_code VARCHAR(32) NOT NULL,
    settle_date DATE NOT NULL,
    channel_order_no VARCHAR(64) NOT NULL,
    business_type SMALLINT NOT NULL DEFAULT 1,
    amount NUMERIC(12,2) NOT NULL,
    fee NUMERIC(12,2) NOT NULL,
    trade_time TIMESTAMP NOT NULL,
    status SMALLINT NOT NULL,
    CONSTRAINT uk_channel_order UNIQUE (channel_code, channel_order_no)
);
COMMENT ON TABLE channel_bill_raw IS '通道对账单原始表';
COMMENT ON COLUMN channel_bill_raw.settle_date IS '清算日(通道账单批次日期)';
COMMENT ON COLUMN channel_bill_raw.channel_order_no IS '通道流水号';
COMMENT ON COLUMN channel_bill_raw.business_type IS '业务类型编码: 1=消费 2=退款(对账文件英文经 loader 转码入库)';
COMMENT ON COLUMN channel_bill_raw.fee IS '通道成本手续费';
COMMENT ON COLUMN channel_bill_raw.trade_time IS '通道记录成功时间';
COMMENT ON COLUMN channel_bill_raw.status IS '通道端状态编码: 1=成功 2=失败 3=支付中';

-- 3. 对账差错池表(thread_id 关联 LangGraph 会话, 见技术方案 §7.3)
CREATE TABLE clearing_difference_pool (
    id BIGSERIAL PRIMARY KEY,
    diff_type SMALLINT NOT NULL,
    channel_code VARCHAR(32),
    settle_date DATE,
    order_no VARCHAR(64),
    channel_order_no VARCHAR(64),
    amount NUMERIC(12,2) NOT NULL,
    trade_time TIMESTAMP,
    description VARCHAR(255),
    auto_level SMALLINT DEFAULT 3,
    thread_id VARCHAR(64),
    ai_analysis_result TEXT,
    handler VARCHAR(32),
    retry_count INT DEFAULT 0,
    status SMALLINT DEFAULT 1,
    resolved_at TIMESTAMP
);
CREATE INDEX idx_diff_type_status ON clearing_difference_pool (diff_type, status);
COMMENT ON TABLE clearing_difference_pool IS '对账差错池';
COMMENT ON COLUMN clearing_difference_pool.diff_type IS '差错类型编码: 1=短款(SHORT_ACCOUNT) 2=长款(LONG_ACCOUNT) 3=状态不一致 4=手续费差异 5=分润未冲回 6=分润未入账 7=分润重复';
COMMENT ON COLUMN clearing_difference_pool.channel_code IS '通道编码';
COMMENT ON COLUMN clearing_difference_pool.settle_date IS '对账批次清算日';
COMMENT ON COLUMN clearing_difference_pool.order_no IS '关联内部订单号';
COMMENT ON COLUMN clearing_difference_pool.channel_order_no IS '关联通道流水号';
COMMENT ON COLUMN clearing_difference_pool.amount IS '差异金额';
COMMENT ON COLUMN clearing_difference_pool.description IS '差错描述';
COMMENT ON COLUMN clearing_difference_pool.auto_level IS '差错等级编码(9 级制, 码表见 dicts.py): 1=低 2=低中 3=中 4=中高 5=高 6=极高 7=严重 8=非常严重 9=无法挽回; 现行业务使用 1/3/5';
COMMENT ON COLUMN clearing_difference_pool.thread_id IS 'LangGraph 会话 thread_id(M4 审批卡点定位用)';
COMMENT ON COLUMN clearing_difference_pool.ai_analysis_result IS 'Agent 自动分析归因与调账建议(含证据链, JSON)';
COMMENT ON COLUMN clearing_difference_pool.handler IS '处理人(Agent 或 工号)';
COMMENT ON COLUMN clearing_difference_pool.retry_count IS '重试/查单次数';
COMMENT ON COLUMN clearing_difference_pool.status IS '状态编码: 1=待处理 2=已闭环; 3=已升级人工为派生态(PENDING 且 handler=MANUAL_ESCALATED), 不落盘';
COMMENT ON COLUMN clearing_difference_pool.resolved_at IS '闭环时间';

-- 4. 分润流水表(支撑冻结/挂账/逐级冲正)
CREATE TABLE profit_record (
    id BIGSERIAL PRIMARY KEY,
    order_no VARCHAR(64) NOT NULL,
    agent_no VARCHAR(32) NOT NULL,
    agent_level SMALLINT NOT NULL,
    profit_amount NUMERIC(12,2) NOT NULL,
    status SMALLINT NOT NULL,
    settle_date DATE
);
CREATE INDEX idx_profit_order ON profit_record (order_no);
COMMENT ON TABLE profit_record IS '分润流水表';
COMMENT ON COLUMN profit_record.order_no IS '关联内部订单号';
COMMENT ON COLUMN profit_record.agent_no IS '分润主体: SERV_888(层级1-服务商)/AGT1_666(层级2-二级代理)';
COMMENT ON COLUMN profit_record.agent_level IS '分润层级编码: 1=服务商(SERV) 2=二级代理(AGT1)';
COMMENT ON COLUMN profit_record.profit_amount IS '分润金额(冲正为负数)';
COMMENT ON COLUMN profit_record.status IS '分润状态编码: 1=已入账(SETTLED) 2=冻结(FROZEN) 3=已冲正(REVERSED) 4=挂账(OWED)';
COMMENT ON COLUMN profit_record.settle_date IS '清算日';

-- 5. 服务商/代理虚拟户表(支撑余额与提现管控)
CREATE TABLE agent_account (
    agent_no VARCHAR(32) PRIMARY KEY,
    agent_level SMALLINT NOT NULL,
    parent_agent_no VARCHAR(32),
    cost_rate NUMERIC(8,5) NOT NULL,
    available_balance NUMERIC(12,2) DEFAULT 0,
    frozen_amount NUMERIC(12,2) DEFAULT 0,
    owed_amount NUMERIC(12,2) DEFAULT 0,
    withdraw_blocked SMALLINT DEFAULT 0
);
COMMENT ON TABLE agent_account IS '服务商/代理虚拟户';
COMMENT ON COLUMN agent_account.agent_no IS '分润主体编号(层级见 agent_level 编码)';
COMMENT ON COLUMN agent_account.agent_level IS '分润层级编码: 1=服务商(SERV) 2=二级代理(AGT1), 层级数量不限定';
COMMENT ON COLUMN agent_account.parent_agent_no IS '上级代理编号(链式吃差价依据, 链首为空)';
COMMENT ON COLUMN agent_account.cost_rate IS '成本费率(从上级拿到的结算价): 沿链递增, 通道成本 ≤ 一级 ≤ 二级 ≤ ... ≤ 商户费率; 与下级相同表示不吃下级差价';
COMMENT ON COLUMN agent_account.available_balance IS '可用余额';
COMMENT ON COLUMN agent_account.frozen_amount IS '冻结金额';
COMMENT ON COLUMN agent_account.owed_amount IS '分润应收款挂账';
COMMENT ON COLUMN agent_account.withdraw_blocked IS '是否限制提现: 0-否 1-是';

-- 6. 顺延台账(日切容差缺单的暂挂与核销, 生产 T+1 时序)
CREATE TABLE deferred_log (
    id BIGSERIAL PRIMARY KEY,
    channel_code VARCHAR(32) NOT NULL,
    order_no VARCHAR(64) NOT NULL,
    channel_order_no VARCHAR(64) NOT NULL,
    amount NUMERIC(12,2) NOT NULL,
    trade_time TIMESTAMP NOT NULL,
    settle_date DATE NOT NULL,
    defer_to_date DATE NOT NULL,
    status SMALLINT DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    resolved_at TIMESTAMP,
    CONSTRAINT uk_deferred_order UNIQUE (channel_code, channel_order_no, settle_date)
);
COMMENT ON TABLE deferred_log IS '顺延台账: 日切容差窗口缺单先挂台账, D+1 批次核销, 不误报短款';
COMMENT ON COLUMN deferred_log.settle_date IS '原批次(挂起日, = 交易日)';
COMMENT ON COLUMN deferred_log.defer_to_date IS '待核销批次(下一清算日)';
COMMENT ON COLUMN deferred_log.status IS '顺延状态编码: 1=待核销(PENDING) 2=已核销(RESOLVED, 伪短款闭环) 3=已转真短款(SHORT_ESCALATED)';

-- 7. 批次对账汇总表(日终报表与完整性证明)
CREATE TABLE recon_batch_result (
    id BIGSERIAL PRIMARY KEY,
    channel_code VARCHAR(32) NOT NULL,
    settle_date DATE NOT NULL,
    internal_count INT DEFAULT 0,
    channel_count INT DEFAULT 0,
    matched_count INT DEFAULT 0,
    pool_count INT DEFAULT 0,
    tail_diff_count INT DEFAULT 0,
    deferred_count INT DEFAULT 0,
    internal_net NUMERIC(14,2) DEFAULT 0,
    channel_net NUMERIC(14,2) DEFAULT 0,
    status SMALLINT DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_batch UNIQUE (channel_code, settle_date)
);
COMMENT ON TABLE recon_batch_result IS '批次对账汇总';
COMMENT ON COLUMN recon_batch_result.settle_date IS '清算日批次';
COMMENT ON COLUMN recon_batch_result.internal_count IS '内部流水笔数(终态)';
COMMENT ON COLUMN recon_batch_result.channel_count IS '通道账单笔数';
COMMENT ON COLUMN recon_batch_result.matched_count IS '匹配成功笔数';
COMMENT ON COLUMN recon_batch_result.pool_count IS '入差错池笔数';
COMMENT ON COLUMN recon_batch_result.tail_diff_count IS '合理尾差(±0.01)过滤笔数';
COMMENT ON COLUMN recon_batch_result.deferred_count IS '伪短款顺延笔数';
COMMENT ON COLUMN recon_batch_result.internal_net IS '内部应结净额轧差';
COMMENT ON COLUMN recon_batch_result.channel_net IS '通道应结净额轧差';
COMMENT ON COLUMN recon_batch_result.status IS '批次状态编码: 1=初始化(INIT) 2=正常(OK) 3=告警(WARN)';

-- ============================================================
-- 三、主数据: 分润主体虚拟户
-- 费率设定(与 agent-policy.md §1 一致):
--   商户借记卡费率 0.38% / 通道成本 0.20% / 净利差 0.18%
--   拆分: 服务商 70% / 二级代理 30%
-- 口径约定(重要): biz_transaction_log.fee 与 channel_bill_raw.fee 统一存
--   "应付通道手续费"(通道成本口径), 净利差按费率卡计算, 不做两表字段差比对
-- AGT1_666 可用余额置 0, 用于演示 Case 4 的"余额不足挂账"
-- ============================================================
INSERT INTO agent_account (agent_no, agent_level, available_balance, frozen_amount, owed_amount, withdraw_blocked) VALUES
('SERV_888', 1, 100.00, 0.00, 0.00, 0),
('AGT1_666', 2, 0.00,   0.00, 0.00, 0);

-- ============================================================
-- 四、测试数据(按 channel-bank.md v2.2 / agent-policy.md v2.0 重造)
-- 清算日约定: settle_date = 交易日; 对账文件 T+1 生成
-- ============================================================

-- ------------------------------------------------------------
-- Case 1: 伪短款(日切容差窗口)
-- 内部 23:15 成功(落在 23:00~23:30 容差窗口), 通道按日切计入 06-07 批次
-- 期望: 引擎识别容差窗口 → 顺延至 06-07 批次比对 → 命中匹配, 不入池
--       分润保持 FROZEN, 匹配成功后自动解冻入账
-- ------------------------------------------------------------
INSERT INTO biz_transaction_log (order_no, channel_order_no, channel_code, merchant_no, business_type, amount, fee, trade_time, settle_date, status, profit_settled)
VALUES ('ORD_2026_001', 'CHK_99901', 'BANK_A', 'SERV_888', 1, 500.00, 1.00, '2026-06-06 23:15:00', '2026-06-06', 1, 0);
-- 通道侧: 该笔出现在 06-07 批次(顺延)
INSERT INTO channel_bill_raw (channel_code, settle_date, channel_order_no, business_type, amount, fee, trade_time, status)
VALUES ('BANK_A', '2026-06-07', 'CHK_99901', 1, 500.00, 1.00, '2026-06-06 23:15:00', 1);
-- 分润: 冻结中(0.90 = 500*0.18%; SERV 0.63 / AGT1 0.27)
INSERT INTO profit_record (order_no, agent_no, agent_level, profit_amount, status, settle_date) VALUES
('ORD_2026_001', 'SERV_888', 1, 0.63, 2, '2026-06-06'),
('ORD_2026_001', 'AGT1_666', 2, 0.27, 2, '2026-06-06');

-- ------------------------------------------------------------
-- Case 2: 单边长款(通道有, 内部掉单)
-- 通道 06-06 账单存在 SUCCESS, 内部无任何记录
-- 期望: 引擎反向扫描 → 入池 LONG_ACCOUNT(补单后联动补分润)
-- ------------------------------------------------------------
INSERT INTO channel_bill_raw (channel_code, settle_date, channel_order_no, business_type, amount, fee, trade_time, status)
VALUES ('BANK_A', '2026-06-06', 'CHK_99902', 1, 1000.00, 2.00, '2026-06-06 14:00:00', 1);

-- ------------------------------------------------------------
-- Case 3: 手续费尾差(±0.01 合理尾差)
-- 双方均有流水, 金额一致, 手续费差 0.01
-- 理论值: 应付通道费 33.33*0.20%=0.07, 账单实收 0.14; 内部快照 0.13 与账单差 0.01
-- 期望: 引擎按通道规范 §5 尾差容差直接过滤 → 记入批次汇总 tail_diff_count, 不入池
-- ------------------------------------------------------------
INSERT INTO biz_transaction_log (order_no, channel_order_no, channel_code, merchant_no, business_type, amount, fee, trade_time, settle_date, status, profit_settled)
VALUES ('ORD_2026_003', 'CHK_99903', 'BANK_A', 'SERV_888', 1, 33.33, 0.13, '2026-06-06 15:00:00', '2026-06-06', 1, 1);
INSERT INTO channel_bill_raw (channel_code, settle_date, channel_order_no, business_type, amount, fee, trade_time, status)
VALUES ('BANK_A', '2026-06-06', 'CHK_99903', 1, 33.33, 0.14, '2026-06-06 15:00:00', 1);
INSERT INTO profit_record (order_no, agent_no, agent_level, profit_amount, status, settle_date) VALUES
('ORD_2026_003', 'SERV_888', 1, 0.04, 1, '2026-06-06'),
('ORD_2026_003', 'AGT1_666', 2, 0.02, 1, '2026-06-06');

-- ------------------------------------------------------------
-- Case 4: 退货分润未追回
-- 06-05 消费 200 元且分润已入账; 06-06 全额退款, 分润未冲正
-- 期望: 引擎发现退款流水存在但分润无冲正记录 → 入池 PROFIT_ERROR
--       Agent 按比例逐级扣回: SERV 0.25(可扣) / AGT1 0.11(余额0 → 挂账)
-- ------------------------------------------------------------
-- 原交易(06-05)
INSERT INTO biz_transaction_log (order_no, channel_order_no, channel_code, merchant_no, business_type, amount, fee, trade_time, settle_date, status, profit_settled)
VALUES ('ORD_2026_004', 'CHK_99904', 'BANK_A', 'SERV_888', 1, 200.00, 0.40, '2026-06-05 16:00:00', '2026-06-05', 1, 1);
INSERT INTO channel_bill_raw (channel_code, settle_date, channel_order_no, business_type, amount, fee, trade_time, status)
VALUES ('BANK_A', '2026-06-05', 'CHK_99904', 1, 200.00, 0.40, '2026-06-05 16:00:00', 1);
INSERT INTO profit_record (order_no, agent_no, agent_level, profit_amount, status, settle_date) VALUES
('ORD_2026_004', 'SERV_888', 1, 0.25, 1, '2026-06-05'),
('ORD_2026_004', 'AGT1_666', 2, 0.11, 1, '2026-06-05');
-- 退款流水(06-06, 负数记账 + 手续费冲减)
INSERT INTO biz_transaction_log (order_no, channel_order_no, channel_code, merchant_no, business_type, orig_order_no, amount, fee, trade_time, settle_date, status, profit_settled)
VALUES ('ORD_2026_004_R1', 'CHK_99904_R1', 'BANK_A', 'SERV_888', 2, 'ORD_2026_004', -200.00, -0.40, '2026-06-06 16:00:00', '2026-06-06', 1, 0);
INSERT INTO channel_bill_raw (channel_code, settle_date, channel_order_no, business_type, amount, fee, trade_time, status)
VALUES ('BANK_A', '2026-06-06', 'CHK_99904_R1', 2, -200.00, -0.40, '2026-06-06 16:00:00', 1);
-- 注意: profit_record 中不存在对应冲正(负数)记录 → 即 PROFIT_ERROR 的证据

-- ------------------------------------------------------------
-- Case 5: 状态不一致
-- 双方流水均存在且金额一致, 但内部 SUCCESS / 通道 FAILED
-- 期望: 引擎字段级比对发现状态不同 → 入池 STATUS_MISMATCH
--       Agent 调查单接口以通道终态(FAILED)为准修正内部状态
-- ------------------------------------------------------------
INSERT INTO biz_transaction_log (order_no, channel_order_no, channel_code, merchant_no, business_type, amount, fee, trade_time, settle_date, status, profit_settled)
VALUES ('ORD_2026_005', 'CHK_99905', 'BANK_A', 'SERV_888', 1, 88.00, 0.18, '2026-06-06 10:00:00', '2026-06-06', 1, 0);
INSERT INTO channel_bill_raw (channel_code, settle_date, channel_order_no, business_type, amount, fee, trade_time, status)
VALUES ('BANK_A', '2026-06-06', 'CHK_99905', 1, 88.00, 0.18, '2026-06-06 10:00:00', 2);

-- ------------------------------------------------------------
-- Case 6: 真短款(超容差窗口且查无此单)
-- 内部 14:00 成功(不在 23:00~23:30 容差窗口), 通道 06-06 与 06-07 批次均缺失
-- 金额 12000 元 > 5000 元阈值 → HIGH 等级, 转人工
-- 期望: 引擎顺延 06-07 批次仍缺失 → 入池 短款(等级 5=高, 转人工)
--       Agent 查单返回"订单不存在"(E9003) → 连续3日升级人工风控
-- ------------------------------------------------------------
INSERT INTO biz_transaction_log (order_no, channel_order_no, channel_code, merchant_no, business_type, amount, fee, trade_time, settle_date, status, profit_settled)
VALUES ('ORD_2026_006', 'CHK_99906', 'BANK_A', 'SERV_888', 1, 12000.00, 24.00, '2026-06-06 14:00:00', '2026-06-06', 1, 0);
INSERT INTO profit_record (order_no, agent_no, agent_level, profit_amount, status, settle_date) VALUES
('ORD_2026_006', 'SERV_888', 1, 15.12, 2, '2026-06-06'),
('ORD_2026_006', 'AGT1_666', 2, 6.48, 2, '2026-06-06');
-- 通道侧: 故意不插入任何 CHK_99906 记录

-- ------------------------------------------------------------
-- Case 7: 节假日清算顺延(对应通道规范 §7)
-- 2026-06-19 为端午节: 交易正常受理, 清算顺延至节后工作日 06-22
-- 期望: 双方按顺延后的 settle_date=06-22 批次对齐 → 正常匹配, 不入池
--       (若收单机构未按清算日顺延批次, 会产生"节假日伪短款", 用于反向验证)
-- ------------------------------------------------------------
INSERT INTO biz_transaction_log (order_no, channel_order_no, channel_code, merchant_no, business_type, amount, fee, trade_time, settle_date, status, profit_settled)
VALUES ('ORD_2026_007', 'CHK_99907', 'BANK_A', 'SERV_888', 1, 66.00, 0.13, '2026-06-19 12:00:00', '2026-06-22', 1, 1);
INSERT INTO channel_bill_raw (channel_code, settle_date, channel_order_no, business_type, amount, fee, trade_time, status)
VALUES ('BANK_A', '2026-06-22', 'CHK_99907', 1, 66.00, 0.13, '2026-06-19 12:00:00', 1);
INSERT INTO profit_record (order_no, agent_no, agent_level, profit_amount, status, settle_date) VALUES
('ORD_2026_007', 'SERV_888', 1, 0.08, 1, '2026-06-22'),
('ORD_2026_007', 'AGT1_666', 2, 0.04, 1, '2026-06-22');

-- ------------------------------------------------------------
-- Case 8: 双方 PAYING 未终态(对应通道规范 §3)
-- 期望: 引擎跳过本批次(非终态不参与清算), 等终态后重对, 不入池
-- ------------------------------------------------------------
INSERT INTO biz_transaction_log (order_no, channel_order_no, channel_code, merchant_no, business_type, amount, fee, trade_time, settle_date, status, profit_settled)
VALUES ('ORD_2026_008', 'CHK_99908', 'BANK_A', 'SERV_888', 1, 99.00, 0.20, '2026-06-06 18:00:00', '2026-06-06', 3, 0);
INSERT INTO channel_bill_raw (channel_code, settle_date, channel_order_no, business_type, amount, fee, trade_time, status)
VALUES ('BANK_A', '2026-06-06', 'CHK_99908', 1, 99.00, 0.20, '2026-06-06 18:00:00', 3);

-- ------------------------------------------------------------
-- Case 9: 分润未入账(对应 agent-policy.md §3/§7)
-- 双方对账完全匹配, 但分润从未入账(profit_settled=0 且无分润流水)
-- 期望: 引擎对账通过后校验分润 → 入池 PROFIT_NOT_SETTLED
--       Agent 按 300*0.18%=0.54 拆分补入账: SERV 0.38 / AGT1 0.16
-- ------------------------------------------------------------
INSERT INTO biz_transaction_log (order_no, channel_order_no, channel_code, merchant_no, business_type, amount, fee, trade_time, settle_date, status, profit_settled)
VALUES ('ORD_2026_009', 'CHK_99909', 'BANK_A', 'SERV_888', 1, 300.00, 0.60, '2026-06-06 11:00:00', '2026-06-06', 1, 0);
INSERT INTO channel_bill_raw (channel_code, settle_date, channel_order_no, business_type, amount, fee, trade_time, status)
VALUES ('BANK_A', '2026-06-06', 'CHK_99909', 1, 300.00, 0.60, '2026-06-06 11:00:00', 1);
-- 注意: 故意不插入 profit_record

-- ============================================================
-- 五、期望的引擎输出汇总(06-06 批次, M1 验收标准)
-- ============================================================
-- 入池(由对账引擎写入, 共 5 条):
--   LONG_ACCOUNT       : CHK_99902 (Case 2, 补单+补分润)
--   PROFIT_ERROR       : ORD_2026_004_R1 (Case 4, 逐级冲正, AGT1 挂账 0.11)
--   STATUS_MISMATCH    : CHK_99905 (Case 5, 以查单终态为准)
--   短款(编码 1)       : CHK_99906 (Case 6, 等级 5=高 转人工)
--   PROFIT_NOT_SETTLED : ORD_2026_009 (Case 9, 补入账 0.54)
-- 不入池:
--   Case 1 伪短款 → 顺延 06-07 批次匹配(deferred_count +1)
--   Case 3 尾差   → tail_diff_count +1
--   Case 7 节假日 → 按 settle_date=06-22 批次正常匹配
--   Case 8 PAYING → 跳过, 待终态重对
-- ============================================================
