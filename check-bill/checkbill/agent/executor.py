"""处置执行器(技术方案 §6.4): 图外确定性代码, 只接受白名单动作。

安全红线:
1. 金额全部由代码按政策公式计算, LLM 只引用结果, 传进来的 report.summary 仅作留痕;
2. 每次执行在差错单 ai_analysis_result 里固化 {归因报告, 审批人, 执行动作, 时间戳};
3. 幂等: 差错单 RESOLVED 后不再重复执行, 分润入账前检查是否已有 SETTLED 流水。
"""

import json
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select

from checkbill.config import get_settings
from checkbill.db import get_session
from checkbill.dicts import (
    POOL_STATUS_RESOLVED,
    PROFIT_FROZEN,
    PROFIT_REVERSED,
    PROFIT_SETTLED,
    TXN_FAILED,
    TXN_SUCCESS,
    txn_status_label,
)
from checkbill.errors import AppError
from checkbill.log import get_logger
from checkbill.models import (
    AgentAccount,
    BizTransactionLog,
    ChannelBillRaw,
    ClearingDifferencePool,
    ProfitRecord,
)
from checkbill.profit import compute_profit_chain, load_agent_chain
from checkbill.agent.models import AttributionReport

logger = get_logger(__name__)


def _settle_profit(session, biz: BizTransactionLog) -> list[str]:
    """分润补入账(生产形态): 按 agent_account 代理链逐级计算并入账, 层级不写死。

    每级收益由费率级差模型计算(profit.py): 代理表配置 cost_rate/parent, 链可任意层。
    """
    actions = []
    for agent, amt in compute_profit_chain(session, biz.amount):
        if amt == 0:
            # 成本费率与下级相同 → 上级不吃差价, 全让下级
            actions.append(f"{agent.agent_no} 差价为 0(成本费率与下级一致, 全让下级), 跳过入账")
            continue
        session.add(
            ProfitRecord(
                order_no=biz.order_no, agent_no=agent.agent_no, agent_level=agent.agent_level,
                profit_amount=amt, status=PROFIT_SETTLED, settle_date=biz.settle_date,
            )
        )
        acct = session.get(AgentAccount, agent.agent_no)
        acct.available_balance += amt
        actions.append(f"分润补入账 {agent.agent_no} +{amt}")
    biz.profit_settled = 1
    return actions


def run_execute(diff_id: int, report: AttributionReport, operator: str) -> list[str]:
    """按白名单动作执行处置, 返回动作清单(已固化到差错单留痕)。"""
    with get_session() as session:
        diff = session.get(ClearingDifferencePool, diff_id)
        if diff is None:
            raise AppError(f"差错单 {diff_id} 不存在", code="NOT_FOUND", status_code=404)
        if diff.status == POOL_STATUS_RESOLVED:
            return ["幂等跳过: 差错单已闭环, 不重复执行"]

        actions: list[str] = []

        if report.suggestion == "SETTLE_PROFIT":
            biz = session.execute(
                select(BizTransactionLog).where(BizTransactionLog.order_no == diff.order_no)
            ).scalar_one()
            existing = session.execute(
                select(ProfitRecord).where(
                    ProfitRecord.order_no == biz.order_no,
                    ProfitRecord.status == PROFIT_SETTLED,
                )
            ).first()
            if existing:
                actions.append("幂等跳过: 该订单已存在已入账分润流水")
            else:
                actions += _settle_profit(session, biz)

        elif report.suggestion == "CREATE_INTERNAL_ORDER":
            # 掉单补单: 以通道账单为准补内部流水, 再补分润
            bill = session.execute(
                select(ChannelBillRaw).where(
                    ChannelBillRaw.channel_order_no == diff.channel_order_no
                )
            ).scalar_one()
            exists = session.execute(
                select(BizTransactionLog).where(
                    BizTransactionLog.channel_order_no == bill.channel_order_no
                )
            ).first()
            if exists:
                actions.append("幂等跳过: 内部已存在该通道流水")
            else:
                biz = BizTransactionLog(
                    order_no=f"RECOV_{bill.channel_order_no}",
                    channel_order_no=bill.channel_order_no,
                    channel_code=bill.channel_code,
                    merchant_no="SERV_888",
                    business_type=bill.business_type,
                    amount=bill.amount,
                    fee=bill.fee,
                    trade_time=bill.trade_time,
                    settle_date=bill.settle_date,
                    status=TXN_SUCCESS,
                    profit_settled=0,
                )
                session.add(biz)
                session.flush()
                actions.append(f"补单 {biz.order_no} 金额 {bill.amount}")
                actions += _settle_profit(session, biz)

        elif report.suggestion == "FIX_INTERNAL_STATUS":
            # 以查单终态为准修正内部状态(查单结果由 Investigate 阶段固化在证据里,
            # 此处从通道账单取权威状态——通道账单即查单证据的落库形态)
            biz = session.execute(
                select(BizTransactionLog).where(BizTransactionLog.channel_order_no == diff.channel_order_no)
            ).scalar_one()
            bill = session.execute(
                select(ChannelBillRaw).where(ChannelBillRaw.channel_order_no == diff.channel_order_no)
            ).scalar_one()
            old = biz.status
            biz.status = bill.status
            if biz.status == TXN_FAILED and biz.profit_settled == 1:
                actions.append("状态修正为失败, 关联分润待冲回(生成 PROFIT_ERROR 差错)")
            actions.append(
                f"内部状态 {txn_status_label(old)} → {txn_status_label(biz.status)}(以查单/账单终态为准)"
            )

        elif report.suggestion == "REVERSE_PROFIT":
            actions += _reverse_profit(session, diff)

        elif report.suggestion in ("DEFER_NEXT_BATCH", "ESCALATE_MANUAL"):
            actions.append(
                "顺延下一清算批次处理" if report.suggestion == "DEFER_NEXT_BATCH"
                else "升级人工处置: 保持 PENDING 状态并标记处理人"
            )
            if report.suggestion == "ESCALATE_MANUAL":
                diff.handler = "MANUAL_ESCALATED"

        else:
            raise AppError(f"未授权的处置动作: {report.suggestion}", code="UNAUTHORIZED_ACTION", status_code=400)

        # 留痕 + 闭环(ESCALATE_MANUAL 保持待处理由人工继续)
        diff.ai_analysis_result = json.dumps(
            {
                "report": report.model_dump(),
                "approval_operator": operator,
                "actions": actions,
                "executed_at": datetime.now().isoformat(timespec="seconds"),
            },
            ensure_ascii=False,
        )
        if report.suggestion != "ESCALATE_MANUAL":
            diff.status = POOL_STATUS_RESOLVED
            diff.handler = operator
            diff.resolved_at = datetime.now()
        session.commit()
        logger.info("差错处置执行完成", extra={"ctx": {"diff_id": diff_id, "actions": actions}})
        return actions


def _reverse_profit(session, diff: ClearingDifferencePool) -> list[str]:
    """退款分润冲回(生产形态): 遍历代理链逐级扣回, 任一级余额不足挂账(agent-policy.md §5)。

    链从 agent_account 库表驱动; 联动冲正方向: 先扣链末(直接服务商户的代理)、再扣上级。
    """
    refund = session.execute(
        select(BizTransactionLog).where(BizTransactionLog.order_no == diff.order_no)
    ).scalar_one()
    orig = session.execute(
        select(BizTransactionLog).where(BizTransactionLog.order_no == refund.orig_order_no)
    ).scalar_one()
    ratio = abs(refund.amount) / orig.amount  # 冲回比例 = 退款金额 / 原交易金额
    chain = load_agent_chain(session)  # 升序(一级→末级), 冲回反序执行
    actions = []
    for agent in reversed(chain):
        base = session.execute(
            select(ProfitRecord).where(
                ProfitRecord.order_no == orig.order_no,
                ProfitRecord.agent_no == agent.agent_no,
                ProfitRecord.status.in_([PROFIT_SETTLED, PROFIT_FROZEN]),
            )
        ).scalars().first()
        if base is None:
            continue
        claw = (base.profit_amount * ratio).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        if claw == 0:
            continue
        session.add(
            ProfitRecord(
                order_no=refund.order_no, agent_no=agent.agent_no, agent_level=agent.agent_level,
                profit_amount=-claw, status=PROFIT_REVERSED, settle_date=refund.settle_date,
            )
        )
        acct = session.get(AgentAccount, agent.agent_no)
        deducted = min(claw, acct.available_balance)
        owed = claw - deducted
        acct.available_balance -= deducted
        if owed > 0:
            acct.owed_amount += owed
            acct.withdraw_blocked = 1
            actions.append(f"{agent.agent_no} 冲回 {claw}: 余额仅扣 {deducted}, 挂账 {owed} 并限制提现")
        else:
            actions.append(f"{agent.agent_no} 冲回 -{claw}")
    return actions
