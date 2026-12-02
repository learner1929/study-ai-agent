"""分润链计算(生产形态): 代理层级与成本费率全部由库表驱动, 不写死层级数量。

费率级差模型(agent-policy.md §2):
- `agent_account` 每个代理配置 `cost_rate`(成本费率 = 其从上级拿到的结算价)与
  `parent_agent_no`(上级), 链条可任意层数(一级/二级/三级...), 按层级排序即链;
- 费率沿链递增: 通道成本 ≤ 一级 cost_rate ≤ 二级 cost_rate ≤ ... ≤ 商户费率
  (下级拿货价不得低于上级进货价, 否则上级每笔倒贴);
- 每级收益 = (下级 cost_rate − 自身 cost_rate) × 金额, 链末级用商户费率, ROUND_DOWN 到分;
- 上级 cost_rate == 下级 cost_rate 时上级差价为 0 —— 即"上级不吃下级差价, 全给下级";
- 平台留存 = (链首 cost_rate − 通道成本) × 金额, 属平台自留, 不入代理分润流水。
"""

from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from checkbill.config import get_settings
from checkbill.errors import AppError
from checkbill.models import AgentAccount


def load_agent_chain(session: Session) -> list[AgentAccount]:
    """按层级升序读代理链(生产按商户归属过滤, 演示库单链全量)。"""
    return list(
        session.execute(select(AgentAccount).order_by(AgentAccount.agent_level)).scalars().all()
    )


def validate_agent_chain(session: Session) -> None:
    """校验代理费率配置: 费率沿链递增且不越界(生产可挂到代理管理接口)。"""
    s = get_settings()
    prev_rate = s.channel_cost_rate
    for agent in load_agent_chain(session):
        if agent.cost_rate is None:
            raise AppError(f"代理 {agent.agent_no} 未配置成本费率", code="BAD_RATE_CONFIG", status_code=500)
        if agent.cost_rate < prev_rate:
            raise AppError(
                f"代理费率配置非法: {agent.agent_no} cost_rate {agent.cost_rate} "
                f"低于上级/通道成本 {prev_rate}(下级拿货价不得低于上级进货价)",
                code="BAD_RATE_CONFIG",
                status_code=500,
            )
        prev_rate = agent.cost_rate
    if prev_rate > s.merchant_fee_rate:
        raise AppError(
            f"代理链末成本费率 {prev_rate} 高于商户费率 {s.merchant_fee_rate}, 链条无利可分",
            code="BAD_RATE_CONFIG",
            status_code=500,
        )


def compute_profit_chain(session: Session, amount: Decimal) -> list[tuple[AgentAccount, Decimal]]:
    """按费率级差逐级计算分润, 返回 [(代理, 应得分润)](ROUND_DOWN 到分)。

    平台留存不在返回值中: 留存 = (链首 cost_rate − 通道成本) × 金额。
    """
    # 校验成本费率等
    validate_agent_chain(session)
    s = get_settings()
    amt = abs(amount)
    chain = load_agent_chain(session)
    result: list[tuple[AgentAccount, Decimal]] = []
    for i, agent in enumerate(chain):
        # 本级收益 = (下级拿货价 − 自身拿货价) × 金额; 链末级直接用商户费率，以免越界！！！
        next_rate = chain[i + 1].cost_rate if i + 1 < len(chain) else s.merchant_fee_rate
        
        profit = (amt * (next_rate - agent.cost_rate)).quantize(
            Decimal("0.01"), rounding=ROUND_DOWN
        )
        result.append((agent, profit))
    return result


def chain_due_total(session: Session, amount: Decimal) -> Decimal:
    """代理链应补总额(差错池差错金额口径) = Σ各代理应得分润。"""
    return sum((p for _, p in compute_profit_chain(session, amount)), Decimal("0"))
