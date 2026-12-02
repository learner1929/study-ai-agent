"""归因报告的数据契约(Pydantic 强校验, 技术方案 §6.3)。

suggestion 是"工单", 只能取预定义处置动作枚举, Execute 节点由确定性代码落地,
LLM 无法发明新的账务动作(安全红线 §6.5)。
"""

from typing import Literal

from pydantic import BaseModel, Field

# LLM 可建议的全部处置动作(白名单枚举)
Suggestion = Literal[
    "SETTLE_PROFIT",        # 分润补入账(含层级拆分, 金额由代码按费率卡算)
    "CREATE_INTERNAL_ORDER",  # 掉单补单 + 补分润
    "FIX_INTERNAL_STATUS",  # 以查单终态修正内部状态
    "REVERSE_PROFIT",       # 退款分润逐级冲回(余额不足挂账)
    "DEFER_NEXT_BATCH",     # 伪短款顺延下一清算日
    "ESCALATE_MANUAL",      # 升级人工(风控/E9003/超限)
]

RootCause = Literal[
    "CUT_OFF_TIME_OFFSET",      # 日切时点差(伪短款)
    "CHANNEL_MISSING",          # 通道账单缺失/漏发
    "ORDER_NOT_FOUND",          # 查单无此单(疑似异常交易, E9003)
    "INTERNAL_MISSING_ORDER",   # 内部掉单
    "NOTIFY_LOST",              # 状态通知丢失
    "PROFIT_JOB_MISSED",        # 分润任务漏跑
    "PROFIT_REVERSAL_FAILED",   # 冲正任务失败
    "OTHER",
]

RiskLevel = Literal["LOW", "MEDIUM", "HIGH"]


class AttributionReport(BaseModel):
    """归因报告: 写入差错池 ai_analysis_result 的结构化产出。"""

    root_cause: RootCause = Field(description="根本原因代码")
    evidence: list[str] = Field(min_length=1, description="证据链, 每条含数据出处")
    policy_ref: str = Field(description="政策文档条款引用, 如 channel-bank.md §1")
    suggestion: Suggestion = Field(description="处置动作(白名单枚举)")
    confidence: float = Field(ge=0.0, le=1.0, description="归因置信度")
    risk_level: RiskLevel = Field(description="风险等级")
    summary: str = Field(description="给人工看的归因说明, 200 字内")


class ApprovalDecision(BaseModel):
    """审批卡点的决策载体(interrupt 的 resume 值)。"""

    action: Literal["APPROVE", "REJECT", "AUTO"]
    operator: str = "specialist"
    reason: str = ""
