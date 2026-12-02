"""对账批次编排: 文件接入 → 逐笔对账 → 入池汇总。"""

from datetime import date

from sqlalchemy.orm import Session

from checkbill.log import get_logger
from checkbill.recon import classifier, loader, matcher

logger = get_logger(__name__)


def run_batch(session: Session, channel_code: str, settle_date: date) -> int:
    """执行单个清算日批次对账, 返回入池笔数。

    步骤(technical-design.md §4):
    1. load_all_bills : 拉取并校验本批次对账文件(MD5/汇总三项)
    2. reconcile      : 双向逐笔匹配 + 容差降噪
    3. persist_result : 差错候选入池 + 批次汇总
    """
    # 1. load_all_bills : 拉取并校验本批次对账文件(MD5/汇总三项)
    loader.load_all_bills(session, settle_date)


    # 2. reconcile      : 双向逐笔匹配 + 容差降噪，本地程序对账，并获取对账统计信息
    stats = matcher.reconcile(session, channel_code, settle_date)

    # 3. persist_result : 差错候选入池 + 批次汇总
    return classifier.persist_result(session, channel_code, settle_date, stats)
