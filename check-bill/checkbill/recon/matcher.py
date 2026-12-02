"""对账核心: 双向逐笔匹配 + 字段级比对 + 容差降噪 → 差错候选。

规则出处:
- 双向匹配/掉单抓取     -> technical-design.md §4 第 4 步
- 尾差容差 ±0.01       -> channel-bank.md §5
- 日切容差窗口 23:00-23:30 -> channel-bank.md §1
- PAYING 非终态跳过     -> channel-bank.md §3
- 分润校验             -> agent-policy.md §3/§5

本模块只产出"差错候选", 不直接写库(入库由 classifier 负责), 便于单元测试。
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from checkbill.config import get_settings
from checkbill.dicts import (
    BIZ_CONSUME,
    BIZ_REFUND,
    DEFER_PENDING,
    DEFER_RESOLVED,
    DEFER_SHORT,
    DIFF_FEE,
    DIFF_LONG,
    DIFF_PROFIT_ERROR,
    DIFF_PROFIT_NOT_SETTLED,
    DIFF_SHORT,
    DIFF_STATUS,
    PROFIT_FROZEN,
    PROFIT_REVERSED,
    PROFIT_SETTLED,
    RISK_HIGH,
    RISK_LOW,
    RISK_MEDIUM,
    TXN_PAYING,
    TXN_SUCCESS,
    biz_type_label,
    txn_status_label,
)
from checkbill.log import get_logger
from checkbill.models import BizTransactionLog, ChannelBillRaw, DeferredLog, ProfitRecord
from checkbill.profit import compute_profit_chain

logger = get_logger(__name__)

# 自动化等级 = 码表编码(checkbill/dicts.py, 1=低 3=中 5=高)
LEVEL_LOW = RISK_LOW
LEVEL_MEDIUM = RISK_MEDIUM
LEVEL_HIGH = RISK_HIGH

#dataclass和pydantic的区别
# pydantic 是 schema 层面的，dataclass 是数据层面的
# @dataclass 不是强制运行时类型检查器, 而 pydantic 是强制的
# pydantic “运行时数据校验与解析引擎”。它把类型注解当成真正的规则来执行，负责校验类型、自动类型转换、解析嵌套结构、报错提示，
# 非常适合接收外部不可信数据（如 API 请求、环境变量、LLM JSON 输出）
@dataclass
class DiffCandidate:
    """差错候选: classifier 据此写差错池。diff_type/auto_level 均为码表编码(dicts.py)。"""

    diff_type: int  # 1=短款 2=长款 3=状态不一致 4=手续费差异 5=分润未冲回 6=分润未入账
    order_no: str | None
    channel_order_no: str | None
    amount: Decimal
    description: str
    trade_time: datetime | None = None  # 交易成功时间(冗余, 供工作台展示)
    auto_level: int = LEVEL_MEDIUM


@dataclass
class ReconStats:
    """批次统计(写入 recon_batch_result)。"""

    internal_count: int = 0  # 内部终态笔数
    channel_count: int = 0  # 通道账单笔数(终态)
    matched_count: int = 0  # 双侧匹配笔数
    tail_diff_count: int = 0  # 尾差过滤笔数
    deferred_count: int = 0  # 伪短款顺延笔数
    skipped_count: int = 0  # PAYING 跳过笔数
    internal_net: Decimal = Decimal("0")  # 内部应结净额 Σ(amount-fee)
    channel_net: Decimal = Decimal("0")
    candidates: list[DiffCandidate] = field(default_factory=list) # 差错候选,发现的所有差错后保存在这里

    @property #将方法变成属性，外部写 stats.pool_count（不带括号），实际执行的是 len(self.candidates)。
    def pool_count(self) -> int:
        return len(self.candidates)


def _in_cutoff_window(trade_time, settle_d: date) -> bool:
    """是否落在日切容差窗口 [23:00, 23:30](channel-bank.md §1)。"""
    start, end = get_settings().cutoff_window()
    if trade_time.date() != settle_d:
        return False
    return start <= trade_time.time() <= end


def _has_active_profit(session: Session, order_no: str) -> bool:
    """该订单是否存在有效分润流水(已入账/冻结)。"""
    stmt = select(ProfitRecord).where(
        ProfitRecord.order_no == order_no,
        ProfitRecord.status.in_([PROFIT_SETTLED, PROFIT_FROZEN]),
    )
    return session.execute(stmt).first() is not None


def _has_reversal_profit(session: Session, refund_order_no: str) -> bool:
    """退款订单是否已存在冲正分润(负数/已冲正)。"""
    stmt = select(ProfitRecord).where(
        ProfitRecord.order_no == refund_order_no,
        ProfitRecord.status.in_([PROFIT_REVERSED, PROFIT_SETTLED]),
        ProfitRecord.profit_amount < 0,
    )
    return session.execute(stmt).first() is not None


def reconcile(session: Session, channel_code: str, settle_date: date) -> ReconStats:
    """执行单批次对账, 返回统计与差错候选。纯函数式流程, 不写库。"""

    # 0. 取配置
    s = get_settings()

    # 1. 统计
    stats = ReconStats()

    # 1. 取数: 双侧均只取终态(支付中非终态不参与清算, channel-bank.md §3)

    # 内部流水
    internal_rows = session.execute(
        select(BizTransactionLog).where(
            BizTransactionLog.channel_code == channel_code,
            BizTransactionLog.settle_date == settle_date,
            BizTransactionLog.status != TXN_PAYING,
        )
    ).scalars().all() # .scalars() → 把每行的第一个元素（也就是 ORM 对象本身）抽出来 .all() → 收成 Python 列表

    # 通道账单
    channel_rows = session.execute(
        select(ChannelBillRaw).where(
            ChannelBillRaw.channel_code == channel_code,
            ChannelBillRaw.settle_date == settle_date,
            ChannelBillRaw.status != TXN_PAYING,
        )
    ).scalars().all()

    # 内部支付中跳过笔数(仅统计, 不影响对账)
    paying_internal = session.execute(
        select(BizTransactionLog).where(
            BizTransactionLog.channel_code == channel_code,
            BizTransactionLog.settle_date == settle_date,
            BizTransactionLog.status == TXN_PAYING,
        )
    ).scalars().all()

    # 通道支付中跳过笔数(仅统计, 不影响对账)
    paying_channel = session.execute(
        select(ChannelBillRaw).where(
            ChannelBillRaw.channel_code == channel_code,
            ChannelBillRaw.settle_date == settle_date,
            ChannelBillRaw.status == TXN_PAYING,
        )
    ).scalars().all()

    # 统计需要跳过的笔数（状态=支付中的）
    stats.skipped_count = len(paying_internal) + len(paying_channel)

    # 统计内部终态笔数
    stats.internal_count = len(internal_rows)

    # 统计通道终态笔数
    stats.channel_count = len(channel_rows)

    # 统计内部应结净额 Σ(amount-fee)= 结算金额
    stats.internal_net = sum((r.amount - r.fee for r in internal_rows), Decimal("0"))

    # 统计外部应结净额 Σ(amount-fee)= 结算金额
    stats.channel_net = sum((r.amount - r.fee for r in channel_rows), Decimal("0"))

    #将列表转换为字典，相当于将列表转成map，相当于java的 Map<String, BizTransactionLog>，if 是过滤 channel_order_no 为空的
    internal_by_chn = {r.channel_order_no: r for r in internal_rows if r.channel_order_no}

    #将列表转换为字典，相当于将列表转成map，相当于java的 Map<String, ChannelBillRaw>，if 是过滤 channel_order_no 为空的
    channel_by_chn = {r.channel_order_no: r for r in channel_rows if r.channel_order_no}

    # 1.5 顺延台账核销: 上一批次(D)挂起的窗口缺单, 在本批次(D+1)通道账单里找结论。
    #     命中 → 已核销(伪短款闭环); 未命中 → 转真短款入池。核销后从长款反向扫描中排除。
    #     注意: 台账状态修改随 classifier.persist_result 的 commit 一并持久化。
    resolved_chn: set[str] = set()

    # 1.5.1 获取挂起的顺延台账列表
    pending_defers = session.execute(
        select(DeferredLog).where(
            DeferredLog.channel_code == channel_code,
            DeferredLog.defer_to_date == settle_date,
            DeferredLog.status == DEFER_PENDING,
        )
    ).scalars().all()

    # 1.5.2 顺延台账核销，判断前一天本地存在的流水在第二天通道订单是否存在，存在则伪短款闭环，否则转真短款入池
    for dlog in pending_defers:
        now = datetime.now()

        # 判断：通道账单存在 → 伪短款闭环
        if dlog.channel_order_no in channel_by_chn:
            # 通道账单出现 → 伪短款闭环
            dlog.status, dlog.resolved_at = DEFER_RESOLVED, now
            resolved_chn.add(dlog.channel_order_no) # 记录已核销的通道流水号
            stats.deferred_count += 1 # 统计已核销的伪短款笔数
            logger.info("顺延台账核销(伪短款闭环)", extra={"ctx": {"order": dlog.order_no}})
        
        # 第二天在通道账单不存在 → 转真短款入池
        else:
            # 顺延批次仍缺失 → 转真短款入池(差错池 settle_date 记当前核算批次)
            dlog.status, dlog.resolved_at = DEFER_SHORT, now

            # 根据配置获取 短款级别: 金额大于短款阈值 → 高级别, 否则 中级别
            level = LEVEL_HIGH if dlog.amount >= s.short_manual_amount else LEVEL_MEDIUM

            # 短款添加至差错列表
            stats.candidates.append(
                DiffCandidate(
                    diff_type=DIFF_SHORT,
                    order_no=dlog.order_no,
                    channel_order_no=dlog.channel_order_no,
                    amount=dlog.amount,
                    trade_time=dlog.trade_time,
                    description=(
                        f"日切容差窗口缺单, 顺延批次 {settle_date} 账单仍缺失, "
                        f"由顺延台账转真短款; 需查单确认最终状态, 严禁直接按失败冲正(E9002)"
                    ),
                    auto_level=level,
                )
            )
            logger.info("顺延台账转真短款", extra={"ctx": {"order": dlog.order_no}})

    # 2. 正向: 内部 → 通道
    for chn_no, biz in internal_by_chn.items():
        bill = channel_by_chn.get(chn_no)  # 用通道流水号去通道侧索引里查(键即通道流水号)

        # 2a. 双侧匹配: 通道流水不存在的情况，不存在则内部有，通道没=====> 短款(账面>实际)
        if bill is None:
            _handle_missing_channel(session, biz, settle_date, channel_code, stats)
            continue

        # 2a. 双侧匹配: 状态比对(编码直接比较) 
        # 双侧匹配笔数+1
        stats.matched_count += 1

        # 内部流水状态比对通道流水状态(编码直接比较)
        if biz.status != bill.status:

            # 添加状态不一致的差错
            stats.candidates.append(
                DiffCandidate(
                    diff_type=DIFF_STATUS,
                    order_no=biz.order_no,
                    channel_order_no=chn_no,
                    amount=abs(biz.amount),
                    trade_time=biz.trade_time,
                    description=(
                        f"状态不一致: 内部={txn_status_label(biz.status)}, "
                        f"通道={txn_status_label(bill.status)}; "
                        f"以查单接口终态为准修正内部状态(通道规范§5)"
                    ),
                    auto_level=LEVEL_LOW,
                )
            )
            continue  # 状态未确认前不做分润校验

        # 2b. 手续费比对(尾差容差 ±0.01, channel-bank.md §5)
        # 手续费差异 = 内部手续费 - 通道手续费
        fee_diff = abs(biz.fee - bill.fee)

        # 手续费差异绝对值 > 尾差容差 → 尾差
        if fee_diff > s.fee_tail_tolerance:
            # 添加手续费差异的差错
            stats.candidates.append(
                DiffCandidate(
                    diff_type=DIFF_FEE,
                    order_no=biz.order_no,
                    channel_order_no=chn_no,
                    amount=fee_diff,
                    trade_time=biz.trade_time,
                    description=(
                        f"手续费差异 {fee_diff} 元超过尾差容差: "
                        f"内部={biz.fee}, 通道={bill.fee}; 疑似费率配置错误, 转人工核对"
                    ),
                    auto_level=LEVEL_HIGH,
                )
            )
        elif fee_diff > 0:
            # 合理尾差: 记入批次尾差科目, 不入池
            stats.tail_diff_count += 1

        # 2c. 分润校验(仅双侧成功才校验, agent-policy.md §3/§5)
        if biz.status == TXN_SUCCESS:
            _check_profit(session, biz, bill, stats)

    # 3. 反向: 通道 → 内部, 抓掉单(长款); 台账已核销的顺延交易不算长款
    for chn, bill in channel_by_chn.items():

        # 3a. 通道流水已存在（在上一步已存在），已核销的顺延交易不算长款
        if chn in internal_by_chn or chn in resolved_chn:
            continue

        # 3b. 通道流水不存在（在上一步不存在），通道流水为成功状态，内部流水不存在，则为长款
        if bill.status == TXN_SUCCESS:
            level = LEVEL_LOW if abs(bill.amount) <= s.long_auto_amount else LEVEL_MEDIUM
            stats.candidates.append(
                DiffCandidate(
                    diff_type=DIFF_LONG,
                    order_no=None,
                    channel_order_no=chn,
                    amount=abs(bill.amount),
                    trade_time=bill.trade_time,
                    description=(
                        f"通道对账单存在成功流水({biz_type_label(bill.business_type)}), "
                        f"内部系统无记录或状态滞后; 查单确认后补单并补分润"
                    ),
                    auto_level=level,
                )
            )
        # 通道单独 FAILED 的流水不产生长款(非本机构资金)

    return stats


def _handle_missing_channel(
    session: Session,
    biz: BizTransactionLog,
    settle_date: date,
    channel_code: str,
    stats: ReconStats,
) -> None:
    """内部有、通道缺失: 先判伪短款(容差窗口), 再判真短款。账面金额（内部）有，实际金额（通道）没有 = 短款"""
    # 0. 取配置
    s = get_settings()

    # 1. 伪短款: 日切容差窗口内的缺单, 先查下一清算日批次是否命中(channel-bank.md §1)
    if _in_cutoff_window(biz.trade_time, settle_date):
        # 1.1 查询下一日账单是否存在(主要针对非当前最新日期，比如跑前些天的流水)
        # 1.2 存在 → 伪短款闭环(伪短款当场闭环)
        next_day = settle_date + timedelta(days=1)

        # 查询下一日账单流水是否存在
        hit = session.execute(
            select(ChannelBillRaw).where(
                ChannelBillRaw.channel_code == channel_code,
                ChannelBillRaw.channel_order_no == biz.channel_order_no,
                ChannelBillRaw.settle_date == next_day,
            )
        ).first()

        # 存在 → 伪短款闭环(伪短款当场闭环)
        if hit is not None:
            # 顺延批次命中(T+2 复核视角, 次日文件已入库) → 伪短款当场闭环
            stats.deferred_count += 1
            logger.info(
                "伪短款顺延命中",
                extra={"ctx": {"order": biz.order_no, "next_day": str(next_day)}},
            )
            return
        # 生产 T+1 时序: 次日账单尚未生成/未入库, 无法当场定性
        # → 挂顺延台账待 D+1 批次核销, 不误报短款(台账唯一约束保证重跑幂等)
        exists = session.execute(
            select(DeferredLog).where(
                DeferredLog.channel_code == channel_code,
                DeferredLog.channel_order_no == biz.channel_order_no,
                DeferredLog.settle_date == settle_date,
                DeferredLog.status == DEFER_PENDING,
            )
        ).first()
        if not exists:
            session.add(
                DeferredLog(
                    channel_code=channel_code,
                    order_no=biz.order_no,
                    channel_order_no=biz.channel_order_no,
                    amount=abs(biz.amount),
                    trade_time=biz.trade_time,
                    settle_date=settle_date,
                    defer_to_date=next_day,
                    status=DEFER_PENDING,
                )
            )
        stats.deferred_count += 1
        logger.info(
            "日切窗口缺单, 挂顺延台账待次日核销",
            extra={"ctx": {"order": biz.order_no, "defer_to": str(next_day)}},
        )
        return

    # 真短款: 入池, 金额超阈值转人工(处置矩阵)
    level = LEVEL_HIGH if biz.amount >= s.short_manual_amount else LEVEL_MEDIUM

    # 短款添加至差错列表
    stats.candidates.append(
        DiffCandidate(
            diff_type=DIFF_SHORT,
            order_no=biz.order_no,
            channel_order_no=biz.channel_order_no,
            amount=abs(biz.amount),
            trade_time=biz.trade_time,
            description=(
                f"内部已成功但通道 {settle_date} 及顺延批次账单缺失, "
                f"需查单确认最终状态, 严禁直接按失败冲正(E9002)"
            ),
            auto_level=level,
        )
    )


def _check_profit(
    session: Session,
    biz: BizTransactionLog,
    bill: ChannelBillRaw,
    stats: ReconStats,
) -> None:
    """双侧 SUCCESS 的分润校验(agent-policy.md §3/§5)。"""

    # 如果是消费交易
    if biz.business_type == BIZ_CONSUME:
        # 分润未入账: profit_settled=0 且无有效分润流水
        if biz.profit_settled == 0 and not _has_active_profit(session, biz.order_no):
            # 代理链与各代理成本费率从 agent_account 库表驱动(profit.py 费率级差模型),
            # 层级数量不写死; 付给下级的份额一律 ROUND_DOWN 舍去到分(宁少勿多)
            chain_profits = compute_profit_chain(session, biz.amount)
            # 代理链应补入账金额
            due = sum((p for _, p in chain_profits), Decimal("0"))
            split_desc = " / ".join(
                f"{a.agent_no}(层级{a.agent_level}, 成本费率 {a.cost_rate}) 应得 {p}"
                for a, p in chain_profits
            )
            stats.candidates.append(
                DiffCandidate(
                    diff_type=DIFF_PROFIT_NOT_SETTLED,
                    order_no=biz.order_no,
                    channel_order_no=biz.channel_order_no,
                    amount=due,
                    trade_time=biz.trade_time,
                    description=(
                        f"交易对账通过但分润未入账, 代理链应补入账 {due} 元"
                        f"(费率级差: 商户费率 {get_settings().merchant_fee_rate} − 通道成本 "
                        f"{get_settings().channel_cost_rate}; 逐级差价拆分: {split_desc})"
                    ),
                    auto_level=LEVEL_LOW,
                )
            )
    elif biz.business_type == BIZ_REFUND:
        # 分润未冲回: 原交易分润已入账, 但退款无冲正记录
        orig = None
        # 原订单号存在则找到原订单流水
        if biz.orig_order_no:
            orig = session.execute(
                select(BizTransactionLog).where(BizTransactionLog.order_no == biz.orig_order_no)
            ).scalar_one_or_none()
        
        # 原订单存在且分润已入账，并且入账金额大于0
        if (
            orig is not None
            and _has_active_profit(session, orig.order_no)
            and not _has_reversal_profit(session, biz.order_no)
        ):
            stats.candidates.append(
                DiffCandidate(
                    diff_type=DIFF_PROFIT_ERROR,
                    order_no=biz.order_no,
                    channel_order_no=biz.channel_order_no,
                    amount=abs(biz.amount),
                    trade_time=biz.trade_time,
                    description=(
                        f"交易已退款但原单分润未冲正扣回: 原单 {orig.order_no} "
                        f"分润比例 = 退款 {abs(biz.amount)} / 原交易 {orig.amount}, 需逐级冲回"
                    ),
                    auto_level=LEVEL_LOW,
                )
            )
