"""初始化测试数据(内部侧): 对应 check-bill-pg.sql 的 9 个 Case。

通道侧数据不在此灌入 —— 由 make_bills.py 生成对账文件, 经 loader 走真实解析链路。
用法: python scripts/seed.py
"""

import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

# 保证 scripts 目录下可直接运行
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete  # noqa: E402

from checkbill.db import get_session  # noqa: E402
from checkbill.dicts import (  # noqa: E402
    AGENT_AGT1,
    AGENT_SERV,
    BIZ_REFUND,
    PROFIT_FROZEN,
    PROFIT_SETTLED,
    TXN_PAYING,
    TXN_SUCCESS,
)
from checkbill.log import setup_logging  # noqa: E402
from checkbill.models import (  # noqa: E402
    AgentAccount,
    BizTransactionLog,
    ChannelBillRaw,
    ClearingDifferencePool,
    DeferredLog,
    ProfitRecord,
    ReconBatchResult,
)

D = Decimal


def seed() -> None:
    with get_session() as session:
        # 幂等: 全量清空业务表(注意顺序, 差错池/汇总无外键约束可任意序)
        # 删除顺序有讲究：循环按“子表在前、被引用的主表在后”排列。AgentAccount 可能被其他表外键引用，所以放最后删。
        # 如果顺序反了会报外键约束错误。注释里补充说明：差错池和汇总表没有外键约束，它们的位置随意。
        for model in (
            ClearingDifferencePool,
            DeferredLog,
            ReconBatchResult,
            ProfitRecord,
            ChannelBillRaw,
            BizTransactionLog,
            AgentAccount,
        ):
            session.execute(delete(model))

        # ---- 主数据: 虚拟户(AGT1 零余额用于演示挂账) ----
        session.add_all(
            [
                # 代理链配置(生产形态): cost_rate=从上级拿到的结算价, 沿链递增;
                # 平台成本 0.0020 < SERV 0.0028 < AGT1 0.0033 ≤ 商户费率 0.0038
                AgentAccount(agent_no="SERV_888", agent_level=AGENT_SERV, parent_agent_no=None,
                             cost_rate=D("0.0028"), available_balance=D("100.00")),
                AgentAccount(agent_no="AGT1_666", agent_level=AGENT_AGT1, parent_agent_no="SERV_888",
                             cost_rate=D("0.0033"), available_balance=D("0.00")),
            ]
        )

        # ---- 内部流水(9 个 Case) ----
        def biz(**kw) -> BizTransactionLog:
            kw.setdefault("channel_code", "BANK_A")
            kw.setdefault("merchant_no", "SERV_888")
            kw.setdefault("business_type", 1)  # 码表: 1=消费 2=退款
            kw.setdefault("profit_settled", 0)
            return BizTransactionLog(**kw)

        session.add_all(
            [
                # Case 1 伪短款: 23:15 落在容差窗口, 通道计入 06-07 批次
                biz(order_no="ORD_2026_001", channel_order_no="CHK_99901", amount=D("500.00"),
                    fee=D("1.00"), trade_time=datetime(2026, 6, 6, 23, 15), settle_date=date(2026, 6, 6),
                    status=TXN_SUCCESS),
                # Case 3 尾差: 双侧手续费差 0.01
                biz(order_no="ORD_2026_003", channel_order_no="CHK_99903", amount=D("33.33"),
                    fee=D("0.13"), trade_time=datetime(2026, 6, 6, 15, 0), settle_date=date(2026, 6, 6),
                    status=TXN_SUCCESS, profit_settled=1),
                # Case 4 原交易(06-05) + 退款(06-06, 分润未冲回)
                biz(order_no="ORD_2026_004", channel_order_no="CHK_99904", amount=D("200.00"),
                    fee=D("0.40"), trade_time=datetime(2026, 6, 5, 16, 0), settle_date=date(2026, 6, 5),
                    status=TXN_SUCCESS, profit_settled=1),
                biz(order_no="ORD_2026_004_R1", channel_order_no="CHK_99904_R1", business_type=BIZ_REFUND,
                    orig_order_no="ORD_2026_004", amount=D("-200.00"), fee=D("-0.40"),
                    trade_time=datetime(2026, 6, 6, 16, 0), settle_date=date(2026, 6, 6), status=TXN_SUCCESS),
                # Case 5 状态不一致: 内部成功 / 通道失败
                biz(order_no="ORD_2026_005", channel_order_no="CHK_99905", amount=D("88.00"),
                    fee=D("0.18"), trade_time=datetime(2026, 6, 6, 10, 0), settle_date=date(2026, 6, 6),
                    status=TXN_SUCCESS),
                # Case 6 真短款: 12000 元, 通道两个批次均缺失
                biz(order_no="ORD_2026_006", channel_order_no="CHK_99906", amount=D("12000.00"),
                    fee=D("24.00"), trade_time=datetime(2026, 6, 6, 14, 0), settle_date=date(2026, 6, 6),
                    status=TXN_SUCCESS),
                # Case 7 节假日顺延: 端午 06-19, 清算日 06-22
                biz(order_no="ORD_2026_007", channel_order_no="CHK_99907", amount=D("66.00"),
                    fee=D("0.13"), trade_time=datetime(2026, 6, 19, 12, 0), settle_date=date(2026, 6, 22),
                    status=TXN_SUCCESS, profit_settled=1),
                # Case 8 双侧支付中: 跳过本批次
                biz(order_no="ORD_2026_008", channel_order_no="CHK_99908", amount=D("99.00"),
                    fee=D("0.20"), trade_time=datetime(2026, 6, 6, 18, 0), settle_date=date(2026, 6, 6),
                    status=TXN_PAYING),
                # Case 9 分润未入账: 对账匹配但无分润流水
                biz(order_no="ORD_2026_009", channel_order_no="CHK_99909", amount=D("300.00"),
                    fee=D("0.60"), trade_time=datetime(2026, 6, 6, 11, 0), settle_date=date(2026, 6, 6),
                    status=TXN_SUCCESS),
            ]
        )

        # ---- 分润流水 ----
        def profit(order, agent, level, amount, status, settle) -> ProfitRecord:
            return ProfitRecord(order_no=order, agent_no=agent, agent_level=level,
                                profit_amount=D(amount), status=status, settle_date=settle)

        session.add_all(
            [
                profit("ORD_2026_001", "SERV_888", AGENT_SERV,"0.63", PROFIT_FROZEN, date(2026, 6, 6)),
                profit("ORD_2026_001", "AGT1_666", AGENT_AGT1,"0.27", PROFIT_FROZEN, date(2026, 6, 6)),
                profit("ORD_2026_003", "SERV_888", AGENT_SERV,"0.04", PROFIT_SETTLED, date(2026, 6, 6)),
                profit("ORD_2026_003", "AGT1_666", AGENT_AGT1,"0.02", PROFIT_SETTLED, date(2026, 6, 6)),
                profit("ORD_2026_004", "SERV_888", AGENT_SERV,"0.25", PROFIT_SETTLED, date(2026, 6, 5)),
                profit("ORD_2026_004", "AGT1_666", AGENT_AGT1,"0.11", PROFIT_SETTLED, date(2026, 6, 5)),
                profit("ORD_2026_006", "SERV_888", AGENT_SERV,"15.12", PROFIT_FROZEN, date(2026, 6, 6)),
                profit("ORD_2026_006", "AGT1_666", AGENT_AGT1,"6.48", PROFIT_FROZEN, date(2026, 6, 6)),
                profit("ORD_2026_007", "SERV_888", AGENT_SERV,"0.08", PROFIT_SETTLED, date(2026, 6, 22)),
                profit("ORD_2026_007", "AGT1_666", AGENT_AGT1,"0.04", PROFIT_SETTLED, date(2026, 6, 22)),
                # Case 9 故意不插入分润流水
                # Case 4 退款故意不插入冲正(负数)流水
            ]
        )

        session.commit()
    print("内部侧测试数据灌入完成(9 Case, 通道侧请执行 make_bills.py + load-bills)")


if __name__ == "__main__":
    setup_logging()
    seed()
