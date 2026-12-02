"""API 数据契约(Pydantic v2): 差错池/批次/审批/时间线。"""

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field


class DiffOut(BaseModel):
    """差错池单条记录(工作台左侧列表/详情)。

    码表约定(dicts.py): 等级 1-9(1=低...9=无法挽回, 现行用 1/3/5),
    状态 1=待处理 2=已闭环 3=已升级人工(派生)。
    """

    id: int
    diff_type: int  # 库内类型编码(1=短款...7=分润重复, 码表 dicts.py)
    diff_type_label: str  # 中文标签
    channel_code: str | None
    settle_date: date | None
    order_no: str | None
    channel_order_no: str | None
    amount: str
    trade_time: datetime | None = None  # 交易成功时间(冗余自流水)
    description: str | None
    auto_level: int  # 库内等级编码(码表 9 级制, 现行 1=低 3=中 5=高)
    risk_code: int  # 等级编码(= auto_level, 供前端展示)
    risk_label: str  # 中文标签
    status: int  # 库内状态编码(1=待处理 2=已闭环)
    status_code: int  # 展示用状态编码(含派生 3=已升级人工)
    status_label: str
    handler: str | None
    retry_count: int
    thread_id: str | None
    resolved_at: datetime | None
    ai_analysis_result: dict[str, Any] | None = None  # {report, approval_operator, actions, executed_at}


class DiffPage(BaseModel):
    items: list[DiffOut]
    total: int
    page: int
    page_size: int


class ReconRunIn(BaseModel):
    channel: str = "BANK_A"
    settle_date: date


class BatchSummaryOut(BaseModel):
    channel_code: str
    settle_date: date
    internal_count: int
    channel_count: int
    matched_count: int
    pool_count: int
    tail_diff_count: int
    deferred_count: int
    internal_net: str
    channel_net: str
    status: int  # 码表: 1=初始化 2=正常 3=告警
    status_label: str


class ApproveIn(BaseModel):
    operator: str = Field(default="specialist", description="审批人标识")


class RejectIn(BaseModel):
    operator: str = Field(default="specialist")
    reason: str = Field(min_length=1, description="驳回原因, 回流给 Investigate 重新归因")


class DeferredOut(BaseModel):
    """顺延台账单条(批次概览/台账页签)。"""

    id: int
    channel_code: str
    order_no: str
    channel_order_no: str
    amount: str
    trade_time: datetime
    settle_date: date
    defer_to_date: date
    status: int  # 码表: 1=待核销 2=已核销 3=已转真短款
    status_label: str
    created_at: datetime
    resolved_at: datetime | None = None


class TxnRow(BaseModel):
    """流水对比行(内部/通道通用, 状态与业务类型输出中文标签)。"""

    order_no: str | None = None
    channel_order_no: str | None = None
    business_type: str
    amount: str
    fee: str
    trade_time: datetime
    status: str
    settle_date: date | None = None


class DiffTransactions(BaseModel):
    """差错单关联的两侧原始流水(人工复核用)。"""

    internal: list[TxnRow]
    channel: list[TxnRow]


class ReconTaskOut(BaseModel):
    """异步对账任务状态(生产: 任务化 + 轮询, 避免大批次 HTTP 超时)。"""

    task_id: str
    status: str  # running / done / failed
    result: dict[str, Any] | None = None
    error: str | None = None


class TimelineOut(BaseModel):
    """右侧推理时间线: checkpoint 状态 + DB 留痕合并视图。"""

    diff_id: int
    pending: bool = Field(description="图是否挂起等待审批")
    next_nodes: list[str]
    status: int | None  # 库内状态编码
    status_code: int = Field(description="展示用状态编码: 1=待处理 2=已闭环 3=已升级人工")
    status_label: str
    report: dict[str, Any] | None
    approval: dict[str, Any] | None
    evidence: list[str]
    execution_record: dict[str, Any] | None = None
