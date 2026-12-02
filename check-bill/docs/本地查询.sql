select * from agent_account; -- 服务商账户

select * from biz_transaction_log;  -- 内部交易网关流水表。

select * from profit_record; -- 分润流水表
 
select * from channel_bill_raw;  -- 通道对账单原始表。

select * from recon_batch_result;  -- 对账汇总表

select * from deferred_log; -- 顺延台账: 日切容差窗口缺单的暂挂与核销(生产 T+1 时序)

select * from clearing_difference_pool; -- 对账差错池子


 