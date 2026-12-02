"""ORM 模型: 与 docs/check-bill-pg.sql v2.1 的表结构一一对应。

金额字段一律用 Numeric(映射为 Decimal), 禁止 float 参与账务计算。
状态/类型字段一律存数字编码(码表 checkbill/dicts.py), 对外展示由 API/前端转中文。
"""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, Numeric, SmallInteger, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class BizTransactionLog(Base):
    """内部交易网关流水表。"""

    __tablename__ = "biz_transaction_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_no: Mapped[str] = mapped_column(String(64), unique=True)
    channel_order_no: Mapped[str | None] = mapped_column(String(64))
    channel_code: Mapped[str] = mapped_column(String(32))
    merchant_no: Mapped[str] = mapped_column(String(32))
    business_type: Mapped[int] = mapped_column(SmallInteger, default=1)  # 码表: 1=消费 2=退款
    orig_order_no: Mapped[str | None] = mapped_column(String(64))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    fee: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    trade_time: Mapped[datetime] = mapped_column(DateTime)
    settle_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[int] = mapped_column(SmallInteger)  # 码表: 1=成功 2=失败 3=支付中
    profit_settled: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (
        Index("idx_biz_channel_order", "channel_order_no"),
        Index("idx_biz_settle", "channel_code", "settle_date"),
    )


class ChannelBillRaw(Base):
    """通道对账单原始表。"""

    __tablename__ = "channel_bill_raw"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel_code: Mapped[str] = mapped_column(String(32))
    settle_date: Mapped[date] = mapped_column(Date)
    channel_order_no: Mapped[str] = mapped_column(String(64))
    business_type: Mapped[int] = mapped_column(SmallInteger, default=1)  # 码表: 1=消费 2=退款
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    fee: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    trade_time: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[int] = mapped_column(SmallInteger)  # 码表: 1=成功 2=失败 3=支付中

    __table_args__ = (
        # 唯一约束防重传文件产生重复流水(channel-bank.md §2)
        Index(
            "uk_channel_order",
            "channel_code",
            "channel_order_no",
            unique=True,
        ),
    )


class ClearingDifferencePool(Base):
    """对账差错池表。"""

    __tablename__ = "clearing_difference_pool"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    diff_type: Mapped[int] = mapped_column(SmallInteger)  # 码表: 1=短款...7=分润重复
    channel_code: Mapped[str | None] = mapped_column(String(32))
    settle_date: Mapped[date | None] = mapped_column(Date)
    order_no: Mapped[str | None] = mapped_column(String(64))
    channel_order_no: Mapped[str | None] = mapped_column(String(64))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    trade_time: Mapped[datetime | None] = mapped_column(DateTime)  # 交易成功时间(冗余自流水, 便于查看)
    description: Mapped[str | None] = mapped_column(String(255))
    # 码表编码(checkbill/dicts.py): 等级 1=低 3=中 5=高(9 级制); 状态 1=待处理 2=已闭环
    auto_level: Mapped[int] = mapped_column(SmallInteger, default=3)
    thread_id: Mapped[str | None] = mapped_column(String(64))
    ai_analysis_result: Mapped[str | None] = mapped_column(Text)
    handler: Mapped[str | None] = mapped_column(String(32))
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[int] = mapped_column(SmallInteger, default=1)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)

    __table_args__ = (Index("idx_diff_type_status", "diff_type", "status"),)


class ProfitRecord(Base):
    """分润流水表。"""

    __tablename__ = "profit_record"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_no: Mapped[str] = mapped_column(String(64))
    agent_no: Mapped[str] = mapped_column(String(32))
    agent_level: Mapped[int] = mapped_column(SmallInteger)  # 码表: 1=服务商(SERV) 2=二级代理(AGT1)
    profit_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[int] = mapped_column(SmallInteger)  # 码表: 1=已入账 2=冻结 3=已冲正 4=挂账
    settle_date: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (Index("idx_profit_order", "order_no"),)


class AgentAccount(Base):
    """服务商/代理虚拟户表(生产: 代理层级与成本费率配置驱动分润链)。"""

    __tablename__ = "agent_account"

    agent_no: Mapped[str] = mapped_column(String(32), primary_key=True)
    agent_level: Mapped[int] = mapped_column(SmallInteger)  # 码表: 1=服务商(SERV) 2=二级代理(AGT1), 可扩展
    parent_agent_no: Mapped[str | None] = mapped_column(String(32))  # 上级代理(链式吃差价依据)
    cost_rate: Mapped[Decimal] = mapped_column(Numeric(8, 5))  # 成本费率(从上级拿到的结算价, 沿链递增)
    available_balance: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0"))
    frozen_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0"))
    owed_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0"))
    withdraw_blocked: Mapped[int] = mapped_column(Integer, default=0)


class DeferredLog(Base):
    """顺延台账: 日切容差窗口缺单的暂挂与核销(生产 T+1 时序)。

    T+1 跑 D 批次对账时, D+1 的通道账单尚未生成, 窗口内缺单无法当场定性:
    - 挂台账(状态 1=待核销), 不入差错池、不误报短款;
    - D+1 批次对账时反向核销: 通道账单出现 → 2=已核销(伪短款闭环);
      仍未出现 → 3=已转真短款, 生成差错候选入池。
    """

    __tablename__ = "deferred_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel_code: Mapped[str] = mapped_column(String(32))
    order_no: Mapped[str] = mapped_column(String(64))
    channel_order_no: Mapped[str] = mapped_column(String(64))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    trade_time: Mapped[datetime] = mapped_column(DateTime)
    settle_date: Mapped[date] = mapped_column(Date)      # 原批次(挂起日)
    defer_to_date: Mapped[date] = mapped_column(Date)    # 待核销批次(下一清算日)
    status: Mapped[int] = mapped_column(SmallInteger, default=1)  # 码表: 1=待核销 2=已核销 3=已转真短款
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)

    __table_args__ = (
        # 同通道同流水号同批次唯一: 重跑对账幂等, 不重复挂台账
        Index("uk_deferred_order", "channel_code", "channel_order_no", "settle_date", unique=True),
    )


class ReconBatchResult(Base):
    """批次对账汇总表。"""

    __tablename__ = "recon_batch_result"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel_code: Mapped[str] = mapped_column(String(32))
    settle_date: Mapped[date] = mapped_column(Date)
    internal_count: Mapped[int] = mapped_column(Integer, default=0)
    channel_count: Mapped[int] = mapped_column(Integer, default=0)
    matched_count: Mapped[int] = mapped_column(Integer, default=0)
    pool_count: Mapped[int] = mapped_column(Integer, default=0)
    tail_diff_count: Mapped[int] = mapped_column(Integer, default=0)
    deferred_count: Mapped[int] = mapped_column(Integer, default=0)
    internal_net: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0"))
    channel_net: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0"))
    status: Mapped[int] = mapped_column(SmallInteger, default=1)  # 码表: 1=初始化 2=正常 3=告警
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    __table_args__ = (Index("uk_batch", "channel_code", "settle_date", unique=True),)


# 外键说明: PROFIT_ERROR 差错通过 order_no 逻辑关联 ProfitRecord, 不建物理外键,
# 保证差错池可独立于分润表存在(差错单是"工单", 不是账务)。
_ = ForeignKey  # 保留导入以防后续建模需要
