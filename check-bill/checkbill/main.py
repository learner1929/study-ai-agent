"""CLI 入口: python -m checkbill.main <command>

命令:
- load-bills                       仅加载对账文件
- recon --channel BANK_A --settle-date 2026-06-06   仅对账
- run    --channel BANK_A --settle-date 2026-06-06   加载+对账(日终标准动作)
"""

import argparse
import sys
from datetime import date

from checkbill.db import get_session
from checkbill.dicts import diff_type_label, risk_label
from checkbill.errors import AppError
from checkbill.log import get_logger, setup_logging
from checkbill.recon import classifier, loader, matcher

logger = get_logger(__name__)


def cmd_load_bills(args: argparse.Namespace) -> int:
    with get_session() as session:
        loaded = loader.load_all_bills(session)
    for name, count in loaded.items():
        print(f"{name}: {count} 笔入库")
    return 0


def cmd_recon(args: argparse.Namespace) -> int:
    settle = date.fromisoformat(args.settle_date)
    with get_session() as session:
        stats = matcher.reconcile(session, args.channel, settle)
        pool = classifier.persist_result(session, args.channel, settle, stats)
        pending = classifier.list_pending_diffs(session, args.channel)
    print(f"--- 批次 {args.channel} {settle} 对账完成 ---")
    print(f"内部终态 {stats.internal_count} 笔 / 通道 {stats.channel_count} 笔 / 匹配 {stats.matched_count} 笔")
    print(f"尾差过滤 {stats.tail_diff_count} / 伪短款顺延 {stats.deferred_count} / PAYING 跳过 {stats.skipped_count}")
    print(f"本次入池 {pool} 笔, 当前待处理 {len(pending)} 笔")
    for d in pending:
        print(f"  [{d.auto_level}-{risk_label(d.auto_level)}] {diff_type_label(d.diff_type)} "
              f"{d.order_no or d.channel_order_no} 金额={d.amount}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cmd_load_bills(args)
    return cmd_recon(args)


def cmd_agent(args: argparse.Namespace) -> int:
    """启动或恢复单个差错单的归因工作流。

    无参数  : 从头跑 Intake→Investigate→Propose→审批卡点(挂起则提示)
    --auto  : 挂起时模拟专员自动审批(演示/压测用)
    --approve / --reject --reason : 恢复挂起的图
    """
    from checkbill.agent import graph as gmod

    with gmod.get_checkpointer() as checkpointer:
        checkpointer.setup()  # 首次运行时建 langgraph 的 checkpoint 表, 幂等
        app = gmod.build_graph(checkpointer)

        diff_id = args.diff_id
        resume = None
        if args.approve:
            resume = {"action": "APPROVE", "operator": args.operator, "reason": ""}
        elif args.reject:
            resume = {"action": "REJECT", "operator": args.operator, "reason": args.reason or "未说明"}

        if resume is None and gmod.is_interrupted(app, diff_id) and args.auto:
            resume = {"action": "APPROVE", "operator": "auto-specialist", "reason": "CLI 自动审批(演示)"}

        result = gmod.start_or_resume(app, diff_id, resume)
        # get_state 必须在 with 块内: checkpointer 连接随上下文管理器关闭
        pending_next = list(app.get_state(gmod.thread_config(diff_id)).next or [])

    report = result.get("report") or {}
    approval = result.get("approval") or {}
    print(f"--- 差错单 {diff_id} 归因流程 ---")
    if report:
        print(f"根因: {report.get('root_cause')}  建议: {report.get('suggestion')}  "
              f"置信度: {report.get('confidence')}  风险: {report.get('risk_level')}")
        print(f"政策依据: {report.get('policy_ref')}")
        print(f"说明: {report.get('summary')}")
    if approval:
        print(f"审批: {approval.get('action')} by {approval.get('operator')}")
    for e in result.get("evidence", []):
        if e.startswith("[EXECUTE]"):
            print(e)
    if pending_next:
        print(f"状态: 挂起于 {pending_next}, 等待审批(用 --approve 或 --reject 恢复)")
    else:
        print("状态: 流程结束")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="checkbill", description="清结算差错治理 Agent(M1 对账引擎)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("load-bills", help="加载 data/bills 下对账文件")

    p_recon = sub.add_parser("recon", help="执行批次对账")
    p_recon.add_argument("--channel", default="BANK_A")
    p_recon.add_argument("--settle-date", required=True)

    p_run = sub.add_parser("run", help="加载文件并执行对账(日终标准动作)")
    p_run.add_argument("--channel", default="BANK_A")
    p_run.add_argument("--settle-date", required=True)

    p_agent = sub.add_parser("agent", help="对差错单启动/恢复 LangGraph 归因工作流")
    p_agent.add_argument("--diff-id", type=int, required=True)
    p_agent.add_argument("--auto", action="store_true", help="挂起时自动审批(演示用)")
    p_agent.add_argument("--approve", action="store_true", help="人工审批: 通过")
    p_agent.add_argument("--reject", action="store_true", help="人工审批: 驳回(回流重新归因)")
    p_agent.add_argument("--reason", default="", help="驳回原因")
    p_agent.add_argument("--operator", default="specialist", help="审批人标识")

    return parser


def main() -> int:
    setup_logging()
    args = build_parser().parse_args()
    handlers = {"load-bills": cmd_load_bills, "recon": cmd_recon, "run": cmd_run, "agent": cmd_agent}
    try:
        return handlers[args.command](args)
    except AppError as e:
        logger.error("业务执行失败", extra={"ctx": {"code": e.code, "detail": e.message}})
        print(f"[{e.code}] {e.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
