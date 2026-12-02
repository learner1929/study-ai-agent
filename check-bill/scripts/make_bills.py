"""生成模拟通道对账文件(明细 CSV + 汇总 SUM + MD5), 模拟 SFTP 下发。

用法: python scripts/make_bills.py
输出: data/bills/BILL_BANK_A_{settle_date}_001.csv 及配套文件
"""

import hashlib
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

D = Decimal
OUT_DIR = Path(__file__).resolve().parents[1] / "data" / "bills"

HEADER = "channel_order_no,amount,fee,trade_time,status,business_type"


def f(x: Decimal) -> str:
    """金额格式化为两位小数。"""
    return f"{x:.2f}"


# 各清算日批次的通道侧明细(与 check-bill-pg.sql 注释中的通道数据一致)
BILLS: dict[date, list[tuple]] = {
    date(2026, 6, 5): [
        ("CHK_99904", D("200.00"), D("0.40"), datetime(2026, 6, 5, 16, 0), "SUCCESS", "CONSUME"),
    ],
    date(2026, 6, 6): [
        # Case 2 长款: 内部无此单
        ("CHK_99902", D("1000.00"), D("2.00"), datetime(2026, 6, 6, 14, 0), "SUCCESS", "CONSUME"),
        # Case 3 尾差: 手续费 0.14 vs 内部 0.13, 差 0.01
        ("CHK_99903", D("33.33"), D("0.14"), datetime(2026, 6, 6, 15, 0), "SUCCESS", "CONSUME"),
        # Case 4 退款(负数 + 手续费冲减)
        ("CHK_99904_R1", D("-200.00"), D("-0.40"), datetime(2026, 6, 6, 16, 0), "SUCCESS", "REFUND"),
        # Case 5 状态不一致: 通道 FAILED
        ("CHK_99905", D("88.00"), D("0.18"), datetime(2026, 6, 6, 10, 0), "FAILED", "CONSUME"),
        # Case 8 双方 PAYING
        ("CHK_99908", D("99.00"), D("0.20"), datetime(2026, 6, 6, 18, 0), "PAYING", "CONSUME"),
        # Case 9 分润未入账: 双侧对账完全匹配
        ("CHK_99909", D("300.00"), D("0.60"), datetime(2026, 6, 6, 11, 0), "SUCCESS", "CONSUME"),
        # 注意: 故意不放 CHK_99901(伪短款, 顺延 06-07)与 CHK_99906(真短款)
    ],
    date(2026, 6, 7): [
        # Case 1 伪短款: 顺延至此批次
        ("CHK_99901", D("500.00"), D("1.00"), datetime(2026, 6, 6, 23, 15), "SUCCESS", "CONSUME"),
    ],
    date(2026, 6, 22): [
        # Case 7 节假日顺延批次
        ("CHK_99907", D("66.00"), D("0.13"), datetime(2026, 6, 19, 12, 0), "SUCCESS", "CONSUME"),
    ],
}


def make_bill(channel: str, settle: date, rows: list[tuple]) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    base = f"BILL_{channel}_{settle.strftime('%Y%m%d')}"
    detail = OUT_DIR / f"{base}_001.csv"
    summary = OUT_DIR / f"{base}_SUM.csv"
    md5 = OUT_DIR / f"{base}_001.csv.md5"

    lines = [HEADER] + [
        f"{chn},{f(amount)},{f(fee)},{trade.isoformat(sep=' ')},{status},{btype}"
        for chn, amount, fee, trade, status, btype in rows
    ]
    detail.write_text("\n".join(lines) + "\n", encoding="utf-8")

    total_amount = sum((r[1] for r in rows), Decimal("0"))
    total_fee = sum((r[2] for r in rows), Decimal("0"))
    summary.write_text(
        f"total_count,total_amount,total_fee\n{len(rows)},{f(total_amount)},{f(total_fee)}\n",
        encoding="utf-8",
    )
    md5.write_text(hashlib.md5(detail.read_bytes()).hexdigest() + "\n", encoding="utf-8")
    print(f"生成 {detail.name}({len(rows)} 笔) + SUM + MD5")


def main() -> None:
    for settle, rows in sorted(BILLS.items()):
        make_bill("BANK_A", settle, rows)
    print(f"全部对账文件已生成到 {OUT_DIR}")


if __name__ == "__main__":
    main()
