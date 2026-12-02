"""差错候选入池 + 批次汇总落库。

幂等策略(M1): 同批次重跑时, 仅覆盖"待处理"(status=1)的差错单, 已闭环
(status=2)的差错单保留, 防止人工处理结果被重跑冲掉。

状态/等级均为码表编码(checkbill/dicts.py): 1=待处理 2=已闭环; 1=低 3=中 5=高。
"""

from datetime import date

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from checkbill.dicts import BATCH_OK, BATCH_WARN, POOL_STATUS_PENDING
from checkbill.log import get_logger
from checkbill.models import ClearingDifferencePool, ReconBatchResult
from checkbill.recon.matcher import ReconStats

logger = get_logger(__name__)


def persist_result(
    session: Session,
    channel_code: str,
    settle_date: date,
    stats: ReconStats,
) -> int:
    """差错候选写入差错池 + 更新批次汇总, 返回本次入池笔数。"""
    # 1. 清掉本批次旧的待处理差错单(幂等: 不动已闭环) ，通道和日期相同，状态为待处理
    session.execute(
        delete(ClearingDifferencePool).where(
            ClearingDifferencePool.channel_code == channel_code,
            ClearingDifferencePool.settle_date == settle_date,
            ClearingDifferencePool.status == POOL_STATUS_PENDING,
        )
    )

    # 2. 写入新差错单
    for c in stats.candidates:
        session.add(
            ClearingDifferencePool(
                diff_type=c.diff_type,
                channel_code=channel_code,
                settle_date=settle_date,
                order_no=c.order_no,
                channel_order_no=c.channel_order_no,
                amount=c.amount,
                trade_time=c.trade_time,
                description=c.description,
                auto_level=c.auto_level,
            )
        )

    # 3. 批次汇总(唯一键 channel+settle_date, 先删后插)
    session.execute(
        delete(ReconBatchResult).where(
            ReconBatchResult.channel_code == channel_code,
            ReconBatchResult.settle_date == settle_date,
        )
    )
    session.add(
        ReconBatchResult(
            channel_code=channel_code,
            settle_date=settle_date,
            internal_count=stats.internal_count,
            channel_count=stats.channel_count,
            matched_count=stats.matched_count,
            pool_count=stats.pool_count,
            tail_diff_count=stats.tail_diff_count,
            deferred_count=stats.deferred_count,
            internal_net=stats.internal_net,
            channel_net=stats.channel_net,
            # 有差错单即告警(码表: 2=正常 3=告警), 供日终报表标色
            status=BATCH_WARN if stats.pool_count else BATCH_OK,
        )
    )
    session.commit()

    logger.info(
        "批次对账完成",
        extra={
            "ctx": {
                "channel": channel_code,
                "settle_date": str(settle_date),
                "matched": stats.matched_count,
                "pool": stats.pool_count,
                "tail_diff": stats.tail_diff_count,
                "deferred": stats.deferred_count,
                "skipped_paying": stats.skipped_count,
            }
        },
    )
    return stats.pool_count


def list_pending_diffs(session: Session, channel_code: str | None = None) -> list:
    """查询待处理差错单(供 Agent 归因入口使用)。"""
    stmt = select(ClearingDifferencePool).where(ClearingDifferencePool.status == POOL_STATUS_PENDING)
    if channel_code:
        stmt = stmt.where(ClearingDifferencePool.channel_code == channel_code)
    return list(session.execute(stmt).scalars().all())
