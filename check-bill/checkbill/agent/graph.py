"""LangGraph 归因工作流(技术方案 §6.1)。

图结构:
    START → intake → investigate ⇄(驳回回流) → propose → approval → execute → END
                                            ↑
                            approval 节点内 interrupt() 挂起等待审批

分层红线: LLM 只出现在 investigate/propose 两个节点; approval 判定与 execute
是确定性代码。每个差错单一个 thread_id(= diff-{id}), PostgresSaver 持久化,
进程崩溃后 invoke(None, config) 即可从挂起点恢复。
"""

import json
import operator
from decimal import Decimal
from typing import Annotated, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, START, END
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt
from langgraph.checkpoint.postgres import PostgresSaver  # 持久化到 Postgres

from checkbill.config import get_settings
from checkbill.db import get_session
from checkbill.llm.client import LLMClient
from checkbill.models import ClearingDifferencePool
from checkbill.log import get_logger
from checkbill.agent.executor import run_execute
from checkbill.agent.models import ApprovalDecision, AttributionReport
from checkbill.agent.tools import TOOLS, execute_tool

logger = get_logger(__name__)

# 自动化白名单(处置矩阵): 满足全部条件才免人工审批
AUTO_RISK_LEVELS = {"LOW"}
AUTO_MIN_CONFIDENCE: float = 0.9
AUTO_SUGGESTIONS = {"SETTLE_PROFIT", "CREATE_INTERNAL_ORDER", "FIX_INTERNAL_STATUS",
                    "REVERSE_PROFIT", "DEFER_NEXT_BATCH", "ESCALATE_MANUAL"}


class AttributionState(TypedDict):
    diff_id: int
    thread_id: str
    diff: dict  # 差错单快照(初始输入)
    evidence: Annotated[list[str], operator.add]  # 查证证据(追加式)
    rejection: str | None  # 驳回原因(reset 后回流 Investigate)
    report: dict | None  # 归因报告(Pydantic 校验后序列化)
    approval: dict | None  # 审批决策


# ---------------------------------------------------------------- 节点

def intake_node(state: AttributionState) -> dict:
    """差错单加载: 取最新池内数据作为输入, 并把 thread_id 写回差错池(§7.3 映射)。"""
    with get_session() as session:
        diff = session.get(ClearingDifferencePool, state["diff_id"])
        if diff is None:
            raise ValueError(f"差错单 {state['diff_id']} 不存在")
        diff.thread_id = state["thread_id"]
        snapshot = {
            "diff_id": diff.id,
            "diff_type": diff.diff_type,
            "channel_code": diff.channel_code,
            "settle_date": str(diff.settle_date),
            "order_no": diff.order_no,
            "channel_order_no": diff.channel_order_no,
            "amount": str(diff.amount),
            "description": diff.description,
            "auto_level": diff.auto_level,
            "retry_count": diff.retry_count,
        }
        session.commit()
    return {"diff": snapshot, "rejection": state.get("rejection")}


def investigate_node(state: AttributionState) -> dict:
    """查证循环: LLM 按 JSON 协议选工具(max_steps 内), 观察结果追加进证据。"""
    s = get_settings()
    llm = LLMClient()
    d = state["diff"]

    tool_lines = "\n".join(f"- {name}: {desc}" for name, (_, desc) in TOOLS.items())
    system = (
        "你是支付清结算差错归因专家。你的任务是查证差错单的根本原因。\n"
        "可用工具(JSON 协议调用, 每次只调用一个):\n"
        f"{tool_lines}\n\n"
        "输出协议(只输出 JSON, 不要任何其他文字):\n"
        '  调用工具: {"tool": "工具名", "args": {"参数名": "值"}}\n'
        '  查证完成: {"done": true}\n\n'
        "查证要求:\n"
        "1. 先看差错单描述, 定位需要的关键事实(内部流水? 通道账单? 查单终态? 分润记录?)\n"
        "2. 证据必须覆盖归因结论的每个环节; 政策依据用 read_policy 检索确认条款编号\n"
        f"3. 最多 {s.agent_max_steps} 轮, 优先查关键证据\n"
        "4. 严禁编造数据, 一切结论以工具返回为准"
    )
    rejection = state.get("rejection")
    user = (
        f"差错单:\n{json.dumps(d, ensure_ascii=False, indent=2)}\n\n已收集证据:\n"
        + ("\n".join(state["evidence"]) if state["evidence"] else "(无, 开始查证)")
    )
    if rejection:
        user += f"\n\n注意: 上一轮归因被人工驳回, 驳回原因: {rejection}。请补充查证、修正结论。"

    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    new_evidence: list[str] = list(state["evidence"])
    for step in range(1, s.agent_max_steps + 1):
        out = llm.chat(messages, temperature=0.0)
        try:
            parsed = json.loads(out[out.find("{"): out.rfind("}") + 1])
        except json.JSONDecodeError:
            new_evidence.append(f"[step{step}] LLM 输出非 JSON, 已要求重试")
            messages.append({"role": "user", "content": "输出必须是 JSON 协议格式, 请重试。"})
            continue
        if parsed.get("done"):
            break
        tool, args = parsed.get("tool"), parsed.get("args", {})
        observation = execute_tool(tool, args)
        new_evidence.append(f"[{tool}] {observation}")
        messages.append({"role": "assistant", "content": out})
        messages.append({"role": "user", "content": f"工具返回:\n{observation}\n继续下一查证或输出 done"})

    return {"evidence": new_evidence}


def propose_node(state: AttributionState) -> dict:
    """生成归因报告: Pydantic 强校验, 写入差错单 ai_analysis_result + thread_id。"""
    llm = LLMClient()
    d = state["diff"]

    system = (
        "你是支付清结算差错归因专家。基于已收集的证据输出归因报告。\n"
        "只输出符合以下 JSON Schema 的 JSON, 不要任何解释文字:\n"
        '{"root_cause": "CUT_OFF_TIME_OFFSET|CHANNEL_MISSING|ORDER_NOT_FOUND|'
        'INTERNAL_MISSING_ORDER|NOTIFY_LOST|PROFIT_JOB_MISSED|PROFIT_REVERSAL_FAILED|OTHER",\n'
        ' "evidence": ["证据1(含数据出处)", "..."],\n'
        ' "policy_ref": "如 channel-bank.md v2.2 §1 或 agent-policy.md v2.0 §5",\n'
        ' "suggestion": "SETTLE_PROFIT|CREATE_INTERNAL_ORDER|FIX_INTERNAL_STATUS|'
        'REVERSE_PROFIT|DEFER_NEXT_BATCH|ESCALATE_MANUAL",\n'
        ' "confidence": 0.0~1.0, "risk_level": "LOW|MEDIUM|HIGH", "summary": "给人工的归因说明"}\n\n'
        "处置动作与差错类型的常见对应(处置矩阵):\n"
        "- SHORT_ACCOUNT + 查单无此单 → ESCALATE_MANUAL (E9003, 禁止直接冲正)\n"
        "- LONG_ACCOUNT + 查单存在 → CREATE_INTERNAL_ORDER (补单+补分润)\n"
        "- STATUS_MISMATCH + 查单终态 → FIX_INTERNAL_STATUS\n"
        "- PROFIT_NOT_SETTLED → SETTLE_PROFIT\n"
        "- PROFIT_ERROR → REVERSE_PROFIT\n"
        "- 伪短款顺延 → DEFER_NEXT_BATCH\n"
        "金额计算不需要你给出, 执行器按政策公式计算。"
    )
    user = (
        f"差错单:\n{json.dumps(d, ensure_ascii=False)}\n\n全部证据:\n"
        + "\n".join(state["evidence"])
        + (f"\n\n驳回原因(上轮结论被人工否决, 请修正): {state['rejection']}" if state.get("rejection") else "")
    )

    report = llm.chat_json(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        schema=AttributionReport,
    )
    report_dict = report.model_dump()

    with get_session() as session:
        diff = session.get(ClearingDifferencePool, d["diff_id"])
        assert diff is not None, f"差错单 {d['diff_id']} 不存在"
        diff.ai_analysis_result = json.dumps({"report": report_dict}, ensure_ascii=False)
        diff.thread_id = state["thread_id"]
        if state.get("rejection"):
            diff.retry_count += 1
        session.commit()

    return {"report": report_dict}


def approval_node(state: AttributionState) -> dict:
    """审批卡点: 白名单自动通过, 否则 interrupt() 挂起等待工作台/CLI 审批。"""
    report = AttributionReport.model_validate(state["report"])
    amount = abs(Decimal(state["diff"]["amount"]))
    auto = (
        report.risk_level in AUTO_RISK_LEVELS
        and report.confidence >= AUTO_MIN_CONFIDENCE
        and amount <= get_settings().long_auto_amount
        and report.suggestion in AUTO_SUGGESTIONS
    )
    if auto:
        decision = ApprovalDecision(action="AUTO", operator="whitelist", reason="自动化白名单通过")
        return {"approval": decision.model_dump()}

    # 挂起点: 图状态持久化到 checkpoint, 审批结果经 Command(resume=...) 回来
    raw = interrupt(
        {
            "type": "APPROVAL_REQUIRED",
            "diff_id": state["diff_id"],
            "report": state["report"],
            "amount": state["diff"]["amount"],
        }
    )
    decision = ApprovalDecision.model_validate(raw)
    update: dict = {"approval": decision.model_dump()}
    if decision.action == "REJECT":
        # 驳回原因写入 state, 供 Investigate 带因重查(§6.1 驳回回流)
        update["rejection"] = decision.reason or "人工驳回, 原因未说明"
    return update


def execute_node(state: AttributionState) -> dict:
    """处置执行: 图外确定性代码, 白名单动作落地并留痕。"""
    report = AttributionReport.model_validate(state["report"])
    approval = ApprovalDecision.model_validate(state["approval"])
    actions = run_execute(state["diff_id"], report, approval.operator)
    return {"evidence": [f"[EXECUTE] 动作={report.suggestion} 审批人={approval.operator} 结果={actions}"]}


def route_after_approval(state: AttributionState) -> str:
    """审批后路由: 通过(含自动) → 执行; 驳回 → 带原因回到查证。"""
    action = (state.get("approval") or {}).get("action")
    return "execute" if action in ("APPROVE", "AUTO") else "investigate"


# ---------------------------------------------------------------- 组装

def build_graph(checkpointer: PostgresSaver):
    """编译归因图。checkpointer 由调用方管理生命周期。"""
    g = StateGraph(AttributionState)
    g.add_node("intake", intake_node)
    g.add_node("investigate", investigate_node)
    g.add_node("propose", propose_node)
    g.add_node("approval", approval_node)
    g.add_node("execute", execute_node)

    g.add_edge(START, "intake")
    g.add_edge("intake", "investigate")
    g.add_edge("investigate", "propose")
    g.add_edge("propose", "approval")
    g.add_conditional_edges("approval", route_after_approval,
                            {"execute": "execute", "investigate": "investigate"})
    g.add_edge("execute", END)
    return g.compile(checkpointer=checkpointer)


def get_checkpointer():
    """PostgresSaver 连接(SQLAlchemy URL 转 psycopg URI)。

    v3.x 的 from_conn_string 返回上下文管理器, 调用方须 `with get_checkpointer() as cp:` 使用。
    """
    uri = get_settings().database_url.replace("postgresql+psycopg://", "postgresql://")
    return PostgresSaver.from_conn_string(uri)


def thread_config(diff_id: int) -> RunnableConfig:
    return {"configurable": {"thread_id": f"diff-{diff_id}"}}  # type: ignore[return-value]


def start_or_resume(graph: CompiledStateGraph, diff_id: int, resume: dict | None) -> dict:
    """启动或恢复图, 返回最终状态快照。resume=None 表示新会话/继续非挂起流程。"""
    config = thread_config(diff_id)
    if resume is not None:
        from langgraph.types import Command

        result = graph.invoke(Command(resume=resume), config)
    else:
        result = graph.invoke({"diff_id": diff_id, "thread_id": f"diff-{diff_id}"}, config)
    return result


def is_interrupted(graph: CompiledStateGraph, diff_id: int) -> bool:
    """判断该 thread 是否停在审批挂起点。"""
    state = graph.get_state(thread_config(diff_id))
    return bool(state.next) and any(
        getattr(t, "interrupts", ()) for t in state.tasks
    )


def state_summary(graph: CompiledStateGraph, diff_id: int) -> dict:
    """从 checkpoint 读取状态摘要(工作台时间线/审批卡点展示用)。"""
    # 生成钥匙 diff-{id} → 查 checkpoint 表
    state = graph.get_state(thread_config(diff_id))

    # 取出图的白板(State)当前内容
    vals = state.values or {}

    # 返回摘要
    # 挂起点: 返回 next_nodes 列表(即挂起点后所有节点名称)
    # 非挂起点: 返回 report/approval/evidence 等内容
    return {
        "pending": bool(state.next), #右侧显示金色“待审批”标签 + 通过/驳回按钮
        "next_nodes": list(state.next or []), #调试用（当前停在哪一步）
        "report": vals.get("report"), #	归因报告卡片（根因/置信度/建议动作）
        "approval": vals.get("approval"), #审批记录展示
        "evidence": list(vals.get("evidence") or []), # 证据链 Timeline 组件逐条渲染（每条带 [工具名] 前缀）
    }
