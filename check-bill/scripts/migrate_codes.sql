-- 全量迁移脚本(v2.2, 幂等可重复执行):
-- 1) 状态/类型/层级列 英文枚举 → SMALLINT 编码(码表 checkbill/dicts.py)
-- 2) 新建顺延台账表 deferred_log(日切容差缺单的暂挂与核销)
DO $$
BEGIN
    -- clearing_difference_pool: auto_level / status / diff_type
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'clearing_difference_pool' AND column_name = 'auto_level' AND data_type = 'character varying') THEN
        ALTER TABLE clearing_difference_pool ALTER COLUMN auto_level DROP DEFAULT;
        ALTER TABLE clearing_difference_pool ALTER COLUMN status DROP DEFAULT;
        ALTER TABLE clearing_difference_pool ALTER COLUMN auto_level TYPE SMALLINT
            USING (CASE auto_level WHEN 'LOW' THEN 1 WHEN 'MEDIUM' THEN 3 WHEN 'HIGH' THEN 5 ELSE 3 END);
        ALTER TABLE clearing_difference_pool ALTER COLUMN status TYPE SMALLINT
            USING (CASE status WHEN 'RESOLVED' THEN 2 ELSE 1 END);
        ALTER TABLE clearing_difference_pool ALTER COLUMN auto_level SET DEFAULT 3;
        ALTER TABLE clearing_difference_pool ALTER COLUMN status SET DEFAULT 1;
        RAISE NOTICE 'pool migrated';
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'clearing_difference_pool' AND column_name = 'diff_type' AND data_type = 'character varying') THEN
        ALTER TABLE clearing_difference_pool ALTER COLUMN diff_type TYPE SMALLINT
            USING (CASE diff_type
                WHEN 'SHORT_ACCOUNT' THEN 1 WHEN 'LONG_ACCOUNT' THEN 2 WHEN 'STATUS_MISMATCH' THEN 3
                WHEN 'FEE_MISMATCH' THEN 4 WHEN 'PROFIT_ERROR' THEN 5 WHEN 'PROFIT_NOT_SETTLED' THEN 6
                ELSE 0 END);
        RAISE NOTICE 'pool.diff_type migrated';
    END IF;

    -- biz_transaction_log: status / business_type
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'biz_transaction_log' AND column_name = 'status' AND data_type = 'character varying') THEN
        ALTER TABLE biz_transaction_log ALTER COLUMN status TYPE SMALLINT
            USING (CASE status WHEN 'SUCCESS' THEN 1 WHEN 'FAILED' THEN 2 WHEN 'PAYING' THEN 3 ELSE 0 END);
        ALTER TABLE biz_transaction_log ALTER COLUMN business_type DROP DEFAULT;
        ALTER TABLE biz_transaction_log ALTER COLUMN business_type TYPE SMALLINT
            USING (CASE business_type WHEN 'CONSUME' THEN 1 WHEN 'REFUND' THEN 2 ELSE 0 END);
        ALTER TABLE biz_transaction_log ALTER COLUMN business_type SET DEFAULT 1;
        RAISE NOTICE 'biz migrated';
    END IF;

    -- channel_bill_raw: status / business_type
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'channel_bill_raw' AND column_name = 'status' AND data_type = 'character varying') THEN
        ALTER TABLE channel_bill_raw ALTER COLUMN status TYPE SMALLINT
            USING (CASE status WHEN 'SUCCESS' THEN 1 WHEN 'FAILED' THEN 2 WHEN 'PAYING' THEN 3 ELSE 0 END);
        ALTER TABLE channel_bill_raw ALTER COLUMN business_type DROP DEFAULT;
        ALTER TABLE channel_bill_raw ALTER COLUMN business_type TYPE SMALLINT
            USING (CASE business_type WHEN 'CONSUME' THEN 1 WHEN 'REFUND' THEN 2 ELSE 0 END);
        ALTER TABLE channel_bill_raw ALTER COLUMN business_type SET DEFAULT 1;
        RAISE NOTICE 'channel migrated';
    END IF;

    -- profit_record.status
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'profit_record' AND column_name = 'status' AND data_type = 'character varying') THEN
        ALTER TABLE profit_record ALTER COLUMN status TYPE SMALLINT
            USING (CASE status WHEN 'SETTLED' THEN 1 WHEN 'FROZEN' THEN 2 WHEN 'REVERSED' THEN 3 WHEN 'OWED' THEN 4 ELSE 0 END);
        RAISE NOTICE 'profit migrated';
    END IF;

    -- recon_batch_result.status
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'recon_batch_result' AND column_name = 'status' AND data_type = 'character varying') THEN
        ALTER TABLE recon_batch_result ALTER COLUMN status DROP DEFAULT;
        ALTER TABLE recon_batch_result ALTER COLUMN status TYPE SMALLINT
            USING (CASE status WHEN 'INIT' THEN 1 WHEN 'OK' THEN 2 WHEN 'WARN' THEN 3 ELSE 0 END);
        ALTER TABLE recon_batch_result ALTER COLUMN status SET DEFAULT 1;
        RAISE NOTICE 'batch migrated';
    END IF;

    -- agent_level: profit_record / agent_account
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'profit_record' AND column_name = 'agent_level' AND data_type = 'character varying') THEN
        ALTER TABLE profit_record ALTER COLUMN agent_level TYPE SMALLINT
            USING (CASE agent_level WHEN 'SERV' THEN 1 WHEN 'AGT1' THEN 2 ELSE 0 END);
        ALTER TABLE agent_account ALTER COLUMN agent_level TYPE SMALLINT
            USING (CASE agent_level WHEN 'SERV' THEN 1 WHEN 'AGT1' THEN 2 ELSE 0 END);
        RAISE NOTICE 'agent_level migrated';
    END IF;
END $$;

-- 顺延台账表(v2.2 新增): 幂等建表
CREATE TABLE IF NOT EXISTS deferred_log (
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

-- 列注释(码表即文档)
COMMENT ON COLUMN clearing_difference_pool.auto_level IS '差错等级编码(9 级制, 码表见 dicts.py): 1=低 2=低中 3=中 4=中高 5=高 6=极高 7=严重 8=非常严重 9=无法挽回; 现行业务使用 1/3/5';
COMMENT ON COLUMN clearing_difference_pool.status IS '状态编码: 1=待处理 2=已闭环; 3=已升级人工为派生态(PENDING 且 handler=MANUAL_ESCALATED), 不落盘';
COMMENT ON COLUMN clearing_difference_pool.diff_type IS '差错类型编码: 1=短款(SHORT_ACCOUNT) 2=长款(LONG_ACCOUNT) 3=状态不一致 4=手续费差异 5=分润未冲回 6=分润未入账 7=分润重复';
COMMENT ON COLUMN biz_transaction_log.status IS '交易状态编码: 1=成功(SUCCESS) 2=失败(FAILED) 3=支付中(PAYING)';
COMMENT ON COLUMN biz_transaction_log.business_type IS '业务类型编码: 1=消费(CONSUME) 2=退款(REFUND)';
COMMENT ON COLUMN channel_bill_raw.status IS '通道端状态编码: 1=成功 2=失败 3=支付中(对账文件英文经 loader 转码入库)';
COMMENT ON COLUMN channel_bill_raw.business_type IS '业务类型编码: 1=消费 2=退款';
COMMENT ON COLUMN profit_record.status IS '分润状态编码: 1=已入账(SETTLED) 2=冻结(FROZEN) 3=已冲正(REVERSED) 4=挂账(OWED)';
COMMENT ON COLUMN profit_record.agent_level IS '分润层级编码: 1=服务商(SERV) 2=二级代理(AGT1)';
COMMENT ON COLUMN agent_account.agent_level IS '分润层级编码: 1=服务商(SERV) 2=二级代理(AGT1)';
COMMENT ON COLUMN recon_batch_result.status IS '批次状态编码: 1=初始化(INIT) 2=正常(OK) 3=告警(WARN)';
