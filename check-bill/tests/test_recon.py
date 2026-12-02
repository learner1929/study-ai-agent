"""M1 对账引擎验收测试: 9 个 Case 的期望行为(docs/check-bill-pg.sql 尾部清单)。

前置: 数据库可用且已执行 seed.py + make_bills.py。
数据库不可用时自动跳过(纯单元环境不依赖 DB)。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from checkbill.db import get_engine, get_session  # noqa: E402
from checkbill.dicts import (  # noqa: E402
    BATCH_WARN,
    DIFF_LONG,
    DIFF_PROFIT_ERROR,
    DIFF_PROFIT_NOT_SETTLED,
    DIFF_SHORT,
    DIFF_STATUS,
    POOL_STATUS_PENDING,
    RISK_HIGH,
    RISK_LOW,
)
from checkbill.models import ClearingDifferencePool, ReconBatchResult  # noqa: E402
from checkbill.recon import classifier, loader, matcher  # noqa: E402


def _db_ready() -> bool:
    try:
        with get_engine().connect() as conn:
            conn.exec_driver_sql("SELECT 1")
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _db_ready(), reason="数据库不可用, 跳过集成测试")


@pytest.fixture(scope="module")
def pending_diffs():
    """跑一遍 06-06 批次对账, 返回入池差错。"""
    with get_session() as session:
        loader.load_all_bills(session)
        stats = matcher.reconcile(session, "BANK_A", __import__("datetime").date(2026, 6, 6))
        classifier.persist_result(session, "BANK_A", __import__("datetime").date(2026, 6, 6), stats)
        rows = list(
            session.execute(
                select(ClearingDifferencePool).where(
                    ClearingDifferencePool.channel_code == "BANK_A",
                    ClearingDifferencePool.settle_date == __import__("datetime").date(2026, 6, 6),
                    ClearingDifferencePool.status == POOL_STATUS_PENDING,
                )
            ).scalars()
        )
    return stats, rows


def test_pool_types(pending_diffs):
    """入池 5 笔且类型编码精确匹配验收清单(码表: 1=短款 2=长款 3=状态不一致 5=分润未冲回 6=分润未入账)。"""
    stats, rows = pending_diffs
    assert sorted(r.diff_type for r in rows) == sorted(
        [DIFF_LONG, DIFF_PROFIT_ERROR, DIFF_STATUS, DIFF_SHORT, DIFF_PROFIT_NOT_SETTLED]
    )
    assert stats.pool_count == 5


def test_case1_deferred_not_pooled(pending_diffs):
    """Case 1 伪短款: 顺延 06-07 批次, 不入池。"""
    stats, rows = pending_diffs
    assert stats.deferred_count == 1
    assert not any(r.order_no == "ORD_2026_001" for r in rows)


def test_case3_tail_diff_filtered(pending_diffs):
    """Case 3 尾差: 被容差过滤, 不入池。"""
    stats, rows = pending_diffs
    assert stats.tail_diff_count == 1
    assert not any(r.order_no == "ORD_2026_003" for r in rows)


def test_case2_long_account(pending_diffs):
    """Case 2 长款 1000 元 → 等级 1(低, 码表), 自动补单。"""
    _, rows = pending_diffs
    row = next(r for r in rows if r.diff_type == DIFF_LONG)
    assert row.channel_order_no == "CHK_99902"
    assert row.auto_level == RISK_LOW


def test_case4_profit_error(pending_diffs):
    """Case 4 退款分润未冲回 → PROFIT_ERROR, 金额为退款绝对值。"""
    _, rows = pending_diffs
    row = next(r for r in rows if r.diff_type == DIFF_PROFIT_ERROR)
    assert row.order_no == "ORD_2026_004_R1"
    assert str(row.amount) == "200.00"


def test_case6_short_high_level(pending_diffs):
    """Case 6 真短款 12000 元 → 等级 5(高, 码表), 转人工。"""
    _, rows = pending_diffs
    row = next(r for r in rows if r.diff_type == DIFF_SHORT)
    assert row.order_no == "ORD_2026_006"
    assert row.auto_level == RISK_HIGH


def test_case9_profit_not_settled(pending_diffs):
    """Case 9 分润未入账 → 代理链应补 0.30(费率级差: SERV=(0.33%-0.28%)×300=0.15, AGT1=(0.38%-0.33%)×300=0.15)。

    净利差 0.54 = 代理链 0.30 + 平台留存 (0.28%-0.20%)×300=0.24(自留, 不入代理流水)。
    """
    _, rows = pending_diffs
    row = next(r for r in rows if r.diff_type == DIFF_PROFIT_NOT_SETTLED)
    assert row.order_no == "ORD_2026_009"
    assert str(row.amount) == "0.30"


def test_batch_result(pending_diffs):
    """批次汇总: 匹配 3 / 入池 5 / 尾差 1 / 顺延 1 / 状态 WARN。"""
    stats, _ = pending_diffs
    with get_session() as session:
        batch = session.execute(
            select(ReconBatchResult).where(
                ReconBatchResult.channel_code == "BANK_A",
                ReconBatchResult.settle_date == __import__("datetime").date(2026, 6, 6),
            )
        ).scalar_one()
    assert stats.matched_count == 4
    assert batch.tail_diff_count == 1
    assert batch.deferred_count == 1
    assert batch.status == BATCH_WARN


def _cleanup_test_window(session) -> None:
    """清理回归测试遗留数据(幂等), 防止台账/账单唯一约束冲突。"""
    from sqlalchemy import delete  # noqa: E402

    from checkbill.models import BizTransactionLog, ChannelBillRaw, DeferredLog  # noqa: E402

    session.execute(delete(DeferredLog).where(DeferredLog.order_no == "ORD_TEST_W"))
    session.execute(delete(ChannelBillRaw).where(ChannelBillRaw.channel_order_no == "CHK_TEST_W"))
    session.execute(delete(BizTransactionLog).where(BizTransactionLog.order_no == "ORD_TEST_W"))
    session.commit()
    session.expunge_all()  # 脱离全部对象, 避免后续复用已删除实例


def test_cutoff_window_miss_defers_to_ledger():
    """生产时序(T+1): 窗口内缺单且次日账单未生成 → 挂顺延台账待核销, 不误报短款。"""
    from datetime import date, datetime, timedelta  # noqa: E402
    from decimal import Decimal  # noqa: E402

    from checkbill.dicts import DEFER_PENDING  # noqa: E402
    from checkbill.models import BizTransactionLog, DeferredLog  # noqa: E402

    d = date(2026, 6, 8)  # 无种子数据的独立批次, 避免污染 9 Case 断言
    biz = BizTransactionLog(
        order_no="ORD_TEST_W", channel_order_no="CHK_TEST_W",
        channel_code="BANK_A", merchant_no="SERV_888", business_type=1,
        amount=Decimal("800.00"), fee=Decimal("1.60"),
        trade_time=datetime(2026, 6, 8, 23, 10),  # 落在日切容差窗口 [23:00, 23:30]
        settle_date=d, status=1, profit_settled=0,
    )
    with get_session() as session:
        _cleanup_test_window(session)
        session.add(biz)
        session.commit()
        try:
            stats = matcher.reconcile(session, "BANK_A", d)
            assert stats.candidates == []  # 不得误报短款
            assert stats.deferred_count == 1
            log = session.execute(
                select(DeferredLog).where(DeferredLog.order_no == "ORD_TEST_W")
            ).scalar_one()
            assert log.status == DEFER_PENDING
            assert log.defer_to_date == d + timedelta(days=1)
        finally:
            _cleanup_test_window(session)


def test_ledger_resolved_or_escalated_next_batch():
    """台账核销(严格 T+1 时序): D 批次挂台账 → D+1 账单入库后核销;
    未命中 → 转真短款入池且不误报长款。"""
    from datetime import date, datetime  # noqa: E402
    from decimal import Decimal  # noqa: E402

    from checkbill.dicts import DEFER_PENDING, DEFER_RESOLVED, DEFER_SHORT  # noqa: E402
    from checkbill.models import BizTransactionLog, ChannelBillRaw, DeferredLog  # noqa: E402

    d, d1 = date(2026, 6, 8), date(2026, 6, 9)
    biz = BizTransactionLog(
        order_no="ORD_TEST_W", channel_order_no="CHK_TEST_W",
        channel_code="BANK_A", merchant_no="SERV_888", business_type=1,
        amount=Decimal("800.00"), fee=Decimal("1.60"),
        trade_time=datetime(2026, 6, 8, 23, 10),
        settle_date=d, status=1, profit_settled=0,
    )
    bill = ChannelBillRaw(
        channel_code="BANK_A", settle_date=d1, channel_order_no="CHK_TEST_W",
        business_type=1, amount=Decimal("800.00"), fee=Decimal("1.60"),
        trade_time=datetime(2026, 6, 8, 23, 10), status=1,
    )

    # ---- 场景 A: D 批次挂台账(此刻 D+1 账单"尚未生成") → D+1 账单到达 → 核销 ----
    with get_session() as session:
        _cleanup_test_window(session)
        session.add(biz)
        session.commit()
        try:
            stats0 = matcher.reconcile(session, "BANK_A", d)
            assert stats0.candidates == [] and stats0.deferred_count == 1
            log = session.execute(
                select(DeferredLog).where(DeferredLog.order_no == "ORD_TEST_W")
            ).scalar_one()
            assert log.status == DEFER_PENDING

            session.add(bill)  # D+1 文件此时才"生成并入库"
            session.commit()
            stats1 = matcher.reconcile(session, "BANK_A", d1)
            session.commit()  # 生产路径由 classifier.persist_result 统一提交, 测试手动补
            assert log.status == DEFER_RESOLVED
            assert stats1.candidates == []  # 不得误报长款
            assert stats1.deferred_count == 1
        finally:
            _cleanup_test_window(session)

    # ---- 场景 B: 挂台账后 D+1 批次账单仍缺失 → 转真短款入池 ----
    biz2 = BizTransactionLog(  # 全新实例, 避免复用已脱离(detached)的 ORM 对象
        order_no="ORD_TEST_W", channel_order_no="CHK_TEST_W",
        channel_code="BANK_A", merchant_no="SERV_888", business_type=1,
        amount=Decimal("800.00"), fee=Decimal("1.60"),
        trade_time=datetime(2026, 6, 8, 23, 10),
        settle_date=d, status=1, profit_settled=0,
    )
    with get_session() as session:
        session.add(biz2)
        session.commit()
        try:
            matcher.reconcile(session, "BANK_A", d)
            stats2 = matcher.reconcile(session, "BANK_A", d1)
            session.commit()  # 台账状态转出依赖调用方提交(生产由 persist_result 提交)
            log = session.execute(
                select(DeferredLog).where(DeferredLog.order_no == "ORD_TEST_W")
            ).scalar_one()
            assert log.status == DEFER_SHORT
            assert [c.diff_type for c in stats2.candidates] == [DIFF_SHORT]
        finally:
            _cleanup_test_window(session)
