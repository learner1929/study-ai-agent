"""Investigate 节点的查证工具集(技术方案 §6.2, 全部只读, LLM 不碰写路径)。

每个工具返回给 LLM 的是"证据文本", 由 LLM 引用到归因报告的 evidence 字段。
金额计算不依赖 LLM 输出——工具返回的是事实, 分拆公式在执行器里由代码实现。
"""

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from checkbill.db import get_session
from checkbill.dicts import (
    agent_level_label,
    biz_type_label,
    diff_type_label,
    profit_status_label,
    txn_status_label,
)
from checkbill.models import (
    BizTransactionLog,
    ChannelBillRaw,
    ClearingDifferencePool,
    ProfitRecord,
)


def query_biz_log(order_no: str = "", channel_order_no: str = "") -> str:
    """按订单号或通道流水号查内部交易流水。"""
    if not order_no and not channel_order_no:
        return "错误: 必须提供 order_no 或 channel_order_no 之一"
    with get_session() as session:
        stmt = select(BizTransactionLog)
        if order_no:
            stmt = stmt.where(BizTransactionLog.order_no == order_no)
        else:
            stmt = stmt.where(BizTransactionLog.channel_order_no == channel_order_no)
        rows = session.execute(stmt).scalars().all()
    if not rows:
        return f"内部流水无记录(order_no={order_no}, channel_order_no={channel_order_no})"
    return "\n".join(
        f"内部流水 order={r.order_no} chn={r.channel_order_no} type={biz_type_label(r.business_type)} "
        f"orig={r.orig_order_no} amount={r.amount} fee={r.fee} time={r.trade_time} "
        f"settle={r.settle_date} status={txn_status_label(r.status)} profit_settled={r.profit_settled}"
        for r in rows
    )


def query_channel_bill(channel_order_no: str, channel_code: str = "BANK_A") -> str:
    """查通道账单(跨所有清算批次, 用于验证伪短款顺延)。"""
    with get_session() as session:
        rows = session.execute(
            select(ChannelBillRaw).where(
                ChannelBillRaw.channel_code == channel_code,
                ChannelBillRaw.channel_order_no == channel_order_no,
            )
        ).scalars().all()
    if not rows:
        return f"通道账单无记录(channel_order_no={channel_order_no}, 所有批次均未找到)"
    return "\n".join(
        f"通道账单 chn={r.channel_order_no} settle={r.settle_date} type={biz_type_label(r.business_type)} "
        f"amount={r.amount} fee={r.fee} time={r.trade_time} status={txn_status_label(r.status)}"
        for r in rows
    )


# 模拟通道查单接口的响应表(确定性 mock, 是 E9002/E9003 场景的核心证据源)
# 真实系统里这是调通道 HTTP 接口; 模拟环境按"通道侧事实"固化。
MOCK_INQUIRY: dict[str, dict] = {
    "CHK_99902": {"status": "SUCCESS", "settle_date": "2026-06-06", "note": "通道侧交易真实存在, 清算正常"},
    "CHK_99905": {"status": "FAILED", "settle_date": "2026-06-06", "note": "通道侧终态为失败, 不参与清算"},
    "CHK_99904_R1": {"status": "SUCCESS", "settle_date": "2026-06-06", "note": "退款通道侧已成功"},
    "CHK_99909": {"status": "SUCCESS", "settle_date": "2026-06-06", "note": "通道侧交易真实存在"},
}


def query_order_status(channel_order_no: str) -> str:
    """模拟通道查单 API: 返回通道侧权威终态(通道规范 §5 E9002)。"""
    info = MOCK_INQUIRY.get(channel_order_no)
    if info is None:
        return (
            f"查单接口返回: ORDER_NOT_FOUND (channel_order_no={channel_order_no}); "
            f"按通道规范 E9002, 应在 3 个工作日内确认; 连续 3 日查无此单按 E9003 升级人工风控"
        )
    return (
        f"查单接口返回: order={channel_order_no} status={info['status']} "
        f"settle_date={info['settle_date']} note={info['note']}"
    )


def query_profit_record(order_no: str) -> str:
    """查订单的分润入账/冻结/冲正记录(分润手册 §3-5)。"""
    with get_session() as session:
        rows = session.execute(
            select(ProfitRecord).where(ProfitRecord.order_no == order_no)
        ).scalars().all()
    if not rows:
        return f"分润记录无(order_no={order_no}, 无任何入账/冻结/冲正流水)"
    return "\n".join(
        f"分润记录 order={r.order_no} agent={r.agent_no}({agent_level_label(r.agent_level)}) "
        f"amount={r.profit_amount} status={profit_status_label(r.status)} settle={r.settle_date}"
        for r in rows
    )


def query_diff_history(channel_code: str, diff_id: int = 0) -> str:
    """查该通道的历史差错分布(排除当前单), 辅助经验归因。"""
    with get_session() as session:
        stmt = select(ClearingDifferencePool).where(
            ClearingDifferencePool.channel_code == channel_code,
            ClearingDifferencePool.id != diff_id,
        )
        rows = session.execute(stmt).scalars().all()
    if not rows:
        return f"通道 {channel_code} 无历史差错记录(当前为首单)"
    stat: dict[str, int] = {}
    for r in rows:
        label = diff_type_label(r.diff_type)
        stat[label] = stat.get(label, 0) + 1
    detail = ", ".join(f"{k}×{v}" for k, v in sorted(stat.items()))
    return f"通道 {channel_code} 历史差错 {len(rows)} 笔: {detail}"


# ---- 政策检索(结构化切片 + 关键词匹配, 技术方案 §2: 精确命中优先于向量检索) ----

from pathlib import Path  # noqa: E402

POLICY_DIR = Path(__file__).resolve().parents[2] / "docs"
POLICY_FILES = ["channel-bank.md", "agent-policy.md"]


def _load_policy_sections() -> list[tuple[str, str, str]]:
    """把政策文档按 '## 标题' 切成节, 返回 (文件名, 节标题, 节内容)。"""
    sections: list[tuple[str, str, str]] = []
    for name in POLICY_FILES:
        path = POLICY_DIR / name
        if not path.exists():
            continue
        current_head, buf = "文档头", []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                if buf:
                    sections.append((name, current_head, "\n".join(buf)))
                current_head, buf = line.strip("# ").strip(), [line]
            else:
                buf.append(line)
        if buf:
            sections.append((name, current_head, "\n".join(buf)))
    return sections


def read_policy(keyword: str) -> str:
    """按关键词检索政策条款, 返回命中的节(标题 + 全文)。"""
    if not keyword.strip():
        return "错误: 请提供检索关键词, 如: 日切 / 尾差 / 分润 / 冲正 / 退款"
    hits = [
        (f, h, body)
        for f, h, body in _load_policy_sections()
        if keyword in h or keyword in body
    ]
    if not hits:
        return f"政策文档未命中关键词 '{keyword}'"
    out = []
    for f, h, body in hits[:3]:  # 最多返回 3 节, 控制 context 长度
        out.append(f"[{f} §{h}]\n{body.strip()[:800]}")
    return "\n\n---\n\n".join(out)


# 工具注册表: 名称 → (函数, 一句话说明), 喂给 LLM 的工具说明由此生成, 与实现不会脱节
TOOLS: dict[str, tuple] = {
    "query_biz_log": (query_biz_log, "按订单号(order_no)或通道流水号(channel_order_no)查内部交易流水"),
    "query_channel_bill": (query_channel_bill, "查通道账单原始表, 跨所有清算批次, 可验证伪短款顺延"),
    "query_order_status": (query_order_status, "模拟通道查单API, 返回通道侧权威终态; 查无此单返回 ORDER_NOT_FOUND"),
    "query_profit_record": (query_profit_record, "查订单的分润入账/冻结/冲正记录"),
    "query_diff_history": (query_diff_history, "查该通道历史差错分布, 参数 channel_code 与 diff_id"),
    "read_policy": (read_policy, "检索通道/分润政策文档条款, 参数 keyword"),
}


def execute_tool(name: str, args: dict) -> str:
    """统一工具执行入口: 白名单校验 + 参数透传, 任何异常转成错误证据文本。"""
    entry = TOOLS.get(name)
    if entry is None:
        return f"错误: 未注册的工具 '{name}', 可用: {', '.join(TOOLS)}"
    func, _ = entry
    try:
        return str(func(**args))
    except TypeError as e:
        return f"错误: 工具 {name} 参数不匹配: {e}"
    except Exception as e:  # noqa: BLE001 工具异常不终止图, 转成证据文本让 LLM 感知
        return f"错误: 工具 {name} 执行失败: {e}"
