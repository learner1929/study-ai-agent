"""工作台 REST 路由(技术方案 §7.2 API 契约)。

图会话管理: 每个请求独立 `with get_checkpointer()` 上下文(连接随请求关闭),
PostgresSaver 状态存 PG, 跨请求/跨进程恢复无碍。
"""

import json
import threading
import uuid
from datetime import date, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query
from sqlalchemy import func, select

from checkbill.agent import graph as gmod
from checkbill.agent.models import ApprovalDecision
from checkbill.config import get_settings
from checkbill.db import get_session
from checkbill.dicts import (
    POOL_STATUS_RESOLVED,
    batch_status_label,
    biz_type_label,
    diff_type_label,
    risk_label,
    status_code_and_label,
    txn_status_label,
)
from checkbill.errors import AppError
from checkbill.log import get_logger
from checkbill.models import (
    BizTransactionLog,
    ChannelBillRaw,
    ClearingDifferencePool,
    DeferredLog,
    ReconBatchResult,
)
from checkbill.recon import runner
from checkbill.api.schemas import (
    ApproveIn,
    BatchSummaryOut,
    DeferredOut,
    DiffOut,
    DiffPage,
    DiffTransactions,
    ReconRunIn,
    ReconTaskOut,
    RejectIn,
    TimelineOut,
    TxnRow,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/api")

# ---- 生产: 写操作 API Key 鉴权(env 门控, 未配置即演示模式放行) ----


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """写操作鉴权: 配置 CHECKBILL_API_KEY 后, 请求必须携带同值 X-API-Key 头。"""
    key = get_settings().api_key
    if key and x_api_key != key:
        raise HTTPException(status_code=401, detail="缺少或错误的 X-API-Key 请求头")


# ---- 生产: 归因并发锁(同一差错单禁止并发归因, 防双击重复触发 LLM) ----

_diff_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def _diff_lock(diff_id: int) -> threading.Lock:
    with _locks_guard:
        return _diff_locks.setdefault(diff_id, threading.Lock())


# ---- 生产: 对账异步任务注册表(单进程内存版; 多 worker 部署时替换为 Redis/Celery) ----

_recon_tasks: dict[str, dict] = {}
_tasks_guard = threading.Lock()


def _recon_task_state(task_id: str) -> dict | None:
    with _tasks_guard:
        return _recon_tasks.get(task_id)


def _execute_recon_task(task_id: str, channel: str, settle_d: date) -> None:
    try:
        with get_session() as session:
            pool = runner.run_batch(session, channel, settle_d)
        state = {"status": "done", "result": {"channel": channel, "settle_date": str(settle_d), "pool_count": pool}, "error": None}
    except Exception as e:  # noqa: BLE001  任务失败要落状态而非抛出
        state = {"status": "failed", "result": None, "error": str(e)}
        logger.error("异步对账任务失败", extra={"ctx": {"task_id": task_id, "error": str(e)}})
    with _tasks_guard:
        _recon_tasks[task_id] = state


def _diff_out(row: ClearingDifferencePool) -> DiffOut:
    parsed = None
    if row.ai_analysis_result:
        try:
            parsed = json.loads(row.ai_analysis_result)
        except json.JSONDecodeError:
            parsed = {"raw": row.ai_analysis_result}
    scode, slabel = status_code_and_label(row.status, row.handler)
    rcode = row.auto_level  # 库内已是码表编码(dicts.py)
    return DiffOut(
        id=row.id, diff_type=row.diff_type, diff_type_label=diff_type_label(row.diff_type),
        channel_code=row.channel_code,
        settle_date=row.settle_date, order_no=row.order_no,
        channel_order_no=row.channel_order_no, amount=str(row.amount),
        trade_time=row.trade_time,
        description=row.description, auto_level=row.auto_level,
        risk_code=rcode, risk_label=risk_label(rcode),
        status=row.status, status_code=scode, status_label=slabel,
        handler=row.handler, retry_count=row.retry_count, thread_id=row.thread_id,
        resolved_at=row.resolved_at, ai_analysis_result=parsed,
    )


def _get_diff_or_404(session, diff_id: int) -> ClearingDifferencePool:
    row = session.get(ClearingDifferencePool, diff_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"差错单 {diff_id} 不存在")
    return row


# ---- 左侧: 结构化数据 ----

@router.get("/health")
def health():
    """存活探针(K8s liveness / 负载均衡健康检查)。"""
    return {"status": "ok"}


@router.get("/diffs", response_model=DiffPage)
def list_diffs(
    status: int | None = Query(default=None, description="状态编码: 1=待处理 2=已闭环"),
    diff_type: int | None = Query(default=None, description="类型编码: 1=短款...7=分润重复"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """差错单列表(分页)"""
    with get_session() as session:
        stmt = select(ClearingDifferencePool)
        count_stmt = select(func.count()).select_from(ClearingDifferencePool)
        if status is not None:
            stmt = stmt.where(ClearingDifferencePool.status == status)
            count_stmt = count_stmt.where(ClearingDifferencePool.status == status)
        if diff_type is not None:
            stmt = stmt.where(ClearingDifferencePool.diff_type == diff_type)
            count_stmt = count_stmt.where(ClearingDifferencePool.diff_type == diff_type)
        total = session.execute(count_stmt).scalar_one()
        rows = session.execute(
            stmt.order_by(ClearingDifferencePool.id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
        return DiffPage(items=[_diff_out(r) for r in rows], total=total, page=page, page_size=page_size)


@router.get("/diffs/{diff_id}", response_model=DiffOut)
def get_diff(diff_id: int):
    """差错单详情"""
    with get_session() as session:
        return _diff_out(_get_diff_or_404(session, diff_id))


@router.get("/batches/{settle_date}/summary", response_model=list[BatchSummaryOut])
def batch_summary(settle_date: date, channel: str | None = None):
    with get_session() as session:
        stmt = select(ReconBatchResult).where(ReconBatchResult.settle_date == settle_date)
        if channel:
            stmt = stmt.where(ReconBatchResult.channel_code == channel)
        rows = session.execute(stmt).scalars().all()
        return [
            BatchSummaryOut(
                channel_code=r.channel_code, settle_date=r.settle_date,
                internal_count=r.internal_count, channel_count=r.channel_count,
                matched_count=r.matched_count, pool_count=r.pool_count,
                tail_diff_count=r.tail_diff_count, deferred_count=r.deferred_count,
                internal_net=str(r.internal_net), channel_net=str(r.channel_net),
                status=r.status, status_label=batch_status_label(r.status),
            )
            for r in rows
        ]


@router.get("/batches", response_model=list[BatchSummaryOut])
def list_batches(limit: int = Query(default=30, ge=1, le=200)):
    """最近批次概览(清结算流程视图): 每批次的双侧笔数/匹配/尾差/顺延/入池与状态。初始化列表之一"""
    with get_session() as session:
        rows = session.execute(
            select(ReconBatchResult)
            .order_by(ReconBatchResult.settle_date.desc(), ReconBatchResult.channel_code)
            .limit(limit)
        ).scalars().all()
        return [
            BatchSummaryOut(
                channel_code=r.channel_code, settle_date=r.settle_date,
                internal_count=r.internal_count, channel_count=r.channel_count,
                matched_count=r.matched_count, pool_count=r.pool_count,
                tail_diff_count=r.tail_diff_count, deferred_count=r.deferred_count,
                internal_net=str(r.internal_net), channel_net=str(r.channel_net),
                status=r.status, status_label=batch_status_label(r.status),
            )
            for r in rows
        ]


@router.get("/deferred", response_model=list[DeferredOut])
def list_deferred(
    status: int | None = Query(default=None, description="顺延状态: 1=待核销 2=已核销 3=已转真短款"),
    limit: int = Query(default=50, ge=1, le=200),
):
    """顺延台账明细列表(日切容差缺单的暂挂与核销全记录)。"""
    from checkbill.dicts import DEFERRED_STATUS_TABLE

    with get_session() as session:
        stmt = select(DeferredLog)
        if status is not None:
            stmt = stmt.where(DeferredLog.status == status)
        rows = session.execute(
            stmt.order_by(DeferredLog.id.desc()).limit(limit)
        ).scalars().all()
        return [
            DeferredOut(
                id=r.id, channel_code=r.channel_code, order_no=r.order_no,
                channel_order_no=r.channel_order_no, amount=str(r.amount),
                trade_time=r.trade_time, settle_date=r.settle_date,
                defer_to_date=r.defer_to_date, status=r.status,
                status_label=DEFERRED_STATUS_TABLE.get(r.status, (None, "未知"))[1],
                created_at=r.created_at, resolved_at=r.resolved_at,
            )
            for r in rows
        ]


@router.get("/diffs/{diff_id}/transactions", response_model=DiffTransactions)
def diff_transactions(diff_id: int):
    """差错单关联的两侧原始流水(人工复核: 内部账面 vs 通道实际, 并排对比)。"""
    with get_session() as session:
        row = _get_diff_or_404(session, diff_id)
        internal: list[TxnRow] = []
        if row.order_no:
            bizs = session.execute(
                select(BizTransactionLog).where(BizTransactionLog.order_no == row.order_no)
            ).scalars().all()
            internal = [
                TxnRow(
                    order_no=b.order_no, channel_order_no=b.channel_order_no,
                    business_type=biz_type_label(b.business_type), amount=str(b.amount),
                    fee=str(b.fee), trade_time=b.trade_time,
                    status=txn_status_label(b.status), settle_date=b.settle_date,
                )
                for b in bizs
            ]
        channel: list[TxnRow] = []
        if row.channel_order_no:
            bills = session.execute(
                select(ChannelBillRaw).where(
                    ChannelBillRaw.channel_order_no == row.channel_order_no
                )
            ).scalars().all()
            channel = [
                TxnRow(
                    channel_order_no=c.channel_order_no,
                    business_type=biz_type_label(c.business_type), amount=str(c.amount),
                    fee=str(c.fee), trade_time=c.trade_time,
                    status=txn_status_label(c.status), settle_date=c.settle_date,
                )
                for c in bills
            ]
        return DiffTransactions(internal=internal, channel=channel)


# ---- 日终触发 ----

@router.post("/recon/run", response_model=ReconTaskOut, dependencies=[Depends(require_api_key)])
def run_recon(body: ReconRunIn, background_tasks: BackgroundTasks):
    """异步触发批次对账: 立即返回任务号, 前端轮询 /recon/tasks/{task_id}(生产要求, 避免大批次超时)。"""
    try:
        date.fromisoformat(str(body.settle_date))
    except ValueError as e:
        raise HTTPException(status_code=422, detail="settle_date 非法") from e
    task_id = uuid.uuid4().hex
    with _tasks_guard:
        _recon_tasks[task_id] = {"status": "running", "result": None, "error": None}
    background_tasks.add_task(_execute_recon_task, task_id, body.channel, body.settle_date)
    logger.info("异步对账任务已提交", extra={"ctx": {"task_id": task_id, "channel": body.channel, "settle_date": str(body.settle_date)}})
    return ReconTaskOut(task_id=task_id, status="running")


@router.get("/recon/tasks/{task_id}", response_model=ReconTaskOut)
def recon_task_status(task_id: str):
    state = _recon_task_state(task_id)
    if state is None:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return ReconTaskOut(task_id=task_id, status=state["status"], result=state["result"], error=state["error"])


# ---- 右侧: Agent 归因流 + 审批卡点 ----

def _timeline(diff_id: int, row: ClearingDifferencePool, state: dict | None) -> TimelineOut:
    execution = None

    # 如果ai_analysis_result不为空，则将ai_analysis_result转换为dict
    if row.ai_analysis_result:
        try:
            execution = json.loads(row.ai_analysis_result)
        except json.JSONDecodeError:
            execution = None
    scode, slabel = status_code_and_label(row.status, row.handler)
    return TimelineOut(
        diff_id=diff_id,
        pending=bool(state and state.get("pending")),
        next_nodes=state.get("next_nodes", []) if state else [],
        status=row.status, status_code=scode, status_label=slabel,
        report=state.get("report") if state else None,
        approval=state.get("approval") if state else None,
        evidence=state.get("evidence", []) if state else [],
        execution_record=execution,
    )


@router.get("/diffs/{diff_id}/timeline", response_model=TimelineOut)
def get_timeline(diff_id: int):
    """归因报告的推理时间线: DB 留痕为主, 有活跃 thread 时叠加 checkpoint 状态。"""
    with get_session() as session:
        row = _get_diff_or_404(session, diff_id)
    state = None

    # 判断是否有活跃 会话id ,并且状态是没有闭环的
    if row.thread_id and row.status != POOL_STATUS_RESOLVED:
        with gmod.get_checkpointer() as cp:
            app = gmod.build_graph(cp) # 构建图
            state = gmod.state_summary(app, diff_id) # 根据diff_id获取状态
    return _timeline(diff_id, row, state)


@router.post("/diffs/{diff_id}/investigate", response_model=TimelineOut, dependencies=[Depends(require_api_key)])
def investigate(diff_id: int) -> TimelineOut:
    """启动/继续归因流程: 运行到审批卡点或流程结束(阻塞, LLM 调用约 30-60s)。"""
    # 获取锁
    lock = _diff_lock(diff_id)

    # 如果锁已经被占用，则抛出409异常
    if not lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="该差错单正在归因中, 请勿重复触发")
    try:
        # 获取差错单状态
        with get_session() as session:
            row = _get_diff_or_404(session, diff_id)
            if row.status == POOL_STATUS_RESOLVED:
                raise HTTPException(status_code=409, detail="差错单已闭环, 不可重复归因")
        
        # 构建图和获取状态
        with gmod.get_checkpointer() as cp:
            app = gmod.build_graph(cp)
            interrupted = gmod.is_interrupted(app, diff_id)
            if not interrupted:
                # 如果没有被中断，则启动流程
                gmod.start_or_resume(app, diff_id, None)
            state = gmod.state_summary(app, diff_id)
        with get_session() as session:
            row = _get_diff_or_404(session, diff_id)
            return _timeline(diff_id, row, state)
    finally:
        lock.release()


def _resume(diff_id: int, decision: dict) -> TimelineOut:
    with get_session() as session:
        row = _get_diff_or_404(session, diff_id)
        if row.status == POOL_STATUS_RESOLVED:
            raise HTTPException(status_code=409, detail="差错单已闭环")
    with gmod.get_checkpointer() as cp:
        app = gmod.build_graph(cp)
        if not gmod.is_interrupted(app, diff_id):
            raise HTTPException(status_code=409, detail="图不在审批挂起点, 无可恢复流程")
        gmod.start_or_resume(app, diff_id, decision)
        state = gmod.state_summary(app, diff_id)
    with get_session() as session:
        row = _get_diff_or_404(session, diff_id)
        return _timeline(diff_id, row, state)


@router.post("/diffs/{diff_id}/approve", response_model=TimelineOut, dependencies=[Depends(require_api_key)])
def approve(diff_id: int, body: ApproveIn):
    """审批通过 → Command(resume) 恢复执行。"""
    return _resume(diff_id, ApprovalDecision(action="APPROVE", operator=body.operator).model_dump())


@router.post("/diffs/{diff_id}/reject", response_model=TimelineOut, dependencies=[Depends(require_api_key)])
def reject(diff_id: int, body: RejectIn):
    """驳回 → 回流 Investigate 带原因重新归因, retry_count+1。"""
    return _resume(
        diff_id,
        ApprovalDecision(action="REJECT", operator=body.operator, reason=body.reason).model_dump(),
    )
