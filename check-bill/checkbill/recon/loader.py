"""对账文件接入层: 模拟 SFTP 下发文件的解析、MD5 与汇总三项校验、标准化入库。

文件规范(channel-bank.md §2):
- 明细: BILL_{channel_code}_{settle_date}_{seq}.csv, 表头 channel_order_no,amount,fee,trade_time,status,business_type
- 汇总: BILL_{channel_code}_{settle_date}_SUM.csv, 表头 total_count,total_amount,total_fee
- 校验: 同名 .md5 文件存放明细文件 MD5 十六进制摘要

工程约定: 全链路流式处理(分块 MD5 / 逐行解析 / 分批入库),
内存占用与文件大小无关, 支持千万行级大文件。
"""

import csv
import hashlib
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast

from sqlalchemy import delete
from sqlalchemy.orm import Session

from checkbill.config import get_settings
from checkbill.dicts import biz_type_code, txn_status_code
from checkbill.errors import BillValidationError
from checkbill.log import get_logger
from checkbill.models import ChannelBillRaw

logger = get_logger(__name__)

DETAIL_HEADER = ["channel_order_no", "amount", "fee", "trade_time", "status", "business_type"]

_MD5_CHUNK = 1 << 20  # 1MB/块
_INSERT_BATCH = 5000  # 每批入库行数


def _verify_md5(detail_path: Path) -> None:
    """校验明细文件 MD5
    默认通道推送后会生成一个对应的md5文件，
    如果没有则说明文件被篡改，需要删除
    """
    md5_path = detail_path.with_suffix(detail_path.suffix + ".md5")
    if not md5_path.exists():
        raise BillValidationError(f"缺少 MD5 校验文件: {md5_path.name}")
    expected = md5_path.read_text(encoding="utf-8").strip().lower()

    # 分块流式计算文件 MD5: 内存恒定 _MD5_CHUNK, 与文件大小无关(大文件友好)
    digest = hashlib.md5()

    # 读取文件内容，并计算MD5值
    with detail_path.open("rb") as f:
        
        #循环读取文件内容，并计算MD5值，
        # f.read(_MD5_CHUNK)：每次从文件读 1MB（_MD5_CHUNK = 1 << 20），返回最多 1MB 的字节块
        # 外层 iter(函数, 结束标记)：这是 Python 的双参数 iter 语法，平时少见的用法——它反复调用第一个参数（函数），把返回值逐个产出，直到返回值等于第二个参数（哨兵值）才停
        # 调用 f.read(1MB) → 文件读完了, 返回 b""（空字节）→ 停止
        for chunk in iter(lambda: f.read(_MD5_CHUNK), b""):
            # 更新摘要，把循环读出来的这一块字节“喂”给 MD5 计算器
            digest.update(chunk)
    
    # 读取的md5文件内容与计算的md5值进行比较，如果不一致则抛出异常
    # digest.hexdigest()   # 最后一次性取出 32 位十六进制指纹
    if expected != digest.hexdigest():
        raise BillValidationError(f"MD5 校验失败: {detail_path.name}")


def _iter_detail_rows(detail_path: Path) -> Iterator[dict[str, object]]:
    """流式逐行解析明细 CSV, 逐条校验并转编码, 返回生成器(不整文件载入内存)。

    表头/字段错误在迭代时抛 BillValidationError; 调用方分两遍迭代:
    第一遍校验+统计, 第二遍入库(文件解析是纯函数, 两遍结果一致)。
    """
    # 读取文件内容
    with detail_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header is None:
            raise BillValidationError(f"明细文件为空: {detail_path.name}")
        if [c.strip() for c in header] != DETAIL_HEADER:
            raise BillValidationError(f"明细表头不符合规范: {detail_path.name} -> {header}")
        for lineno, parts in enumerate(reader, start=2):
            # 跳过空行
            if not parts or all(not c.strip() for c in parts):
                continue
            parts = [c.strip() for c in parts]
            if len(parts) != len(DETAIL_HEADER):
                raise BillValidationError(f"明细第 {lineno} 列数错误: {detail_path.name}")
            try:
                # 通道文件保留规范英文(外部接口), 入库统一转数字编码(码表 dicts.py)
                status_code = txn_status_code(parts[4])
                biz_code = biz_type_code(parts[5])
                if not status_code or not biz_code:
                    raise BillValidationError(
                        f"明细第 {lineno} 状态/业务类型非法: {detail_path.name} "
                        f"-> status={parts[4]}, business_type={parts[5]}"
                    )
                yield {
                    "channel_order_no": parts[0],
                    "amount": Decimal(parts[1]),
                    "fee": Decimal(parts[2]),
                    "trade_time": datetime.fromisoformat(parts[3]),
                    "status": status_code,
                    "business_type": biz_code,
                }
            except BillValidationError:
                raise
            except (ValueError, ArithmeticError) as e:
                raise BillValidationError(f"明细第 {lineno} 字段非法: {detail_path.name} -> {e}") from e


def _verify_summary(detail_path: Path, count: int, amount: Decimal, fee: Decimal) -> None:
    """汇总三项校验: 笔数/金额/手续费 与明细流式统计结果逐项一致(通道规范 §2)。"""
    sum_path = detail_path.parent / detail_path.name.replace("_001.csv", "_SUM.csv")
    if not sum_path.exists():
        raise BillValidationError(f"缺少汇总文件: {sum_path.name}")
    lines = sum_path.read_text(encoding="utf-8").strip().splitlines()
    header = [c.strip() for c in lines[0].split(",")]
    values = [c.strip() for c in lines[1].split(",")]
    # 将表头和值进行zip，然后转换为字典
    summary = dict(zip(header, values))
    if int(summary["total_count"]) != count:
        raise BillValidationError(f"汇总笔数不一致: {sum_path.name}")
    if Decimal(summary["total_amount"]) != amount:
        raise BillValidationError(f"汇总金额不一致: {sum_path.name}")
    if Decimal(summary["total_fee"]) != fee:
        raise BillValidationError(f"汇总手续费不一致: {sum_path.name}")


def load_bill_file(session: Session, detail_path: Path) -> int:
    """加载单个对账文件: 验签 → 汇总校验 → 先删后插 → 返回入库笔数。"""
    # 文件名解析: BILL_{channel_code}_{settle_date}_{seq}.csv
    # channel_code 本身可能含下划线(如 BANK_A), 从右往左切: 最后一段是序号, 倒数第二段是日期
    parts = detail_path.stem.split("_")
    if len(parts) < 4 or parts[0] != "BILL":
        raise BillValidationError(f"文件名不符合规范: {detail_path.name}")
    channel_code, date_str = "_".join(parts[1:-2]), parts[-2]
    settle_date = date.fromisoformat(f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}")

    # 验签(分块流式)
    _verify_md5(detail_path)

    # 第一遍流式迭代: 逐行校验 + 汇总三项统计(不落任何中间列表)
    count, amount_sum, fee_sum = 0, Decimal("0"), Decimal("0")
    for r in _iter_detail_rows(detail_path):
        count += 1
        amount_sum += cast(Decimal, r["amount"])  # 生成器已保证 amount/fee 为 Decimal
        fee_sum += cast(Decimal, r["fee"])
    _verify_summary(detail_path, count, amount_sum, fee_sum)

    # 同批次重传以最新文件全量覆盖(先删后插, 通道规范 §2)
    session.execute(
        delete(ChannelBillRaw).where(
            ChannelBillRaw.channel_code == channel_code,
            ChannelBillRaw.settle_date == settle_date,
        )
    )
    # 第二遍流式迭代: 分批 bulk 入库(绕过 ORM identity map, 内存只持有单批)
    buffer: list[dict[str, object]] = []
    for r in _iter_detail_rows(detail_path):
        # 将 channel_code 和 settle_date 添加到 r 中,并且添加到 列表中
        buffer.append({"channel_code": channel_code, "settle_date": settle_date, **r})

        # 如果 buffer 的长度大于 _INSERT_BATCH 则进行 bulk_insert_mappings 操作（批量添加到数据库中）
        if len(buffer) >= _INSERT_BATCH:
            session.bulk_insert_mappings(ChannelBillRaw, buffer)
            buffer.clear() # 清空 buffer

    # 循环出来后，如果 buffer 的长度大于 0 小于_INSERT_BATCH ，则将剩余的数据进行 bulk_insert_mappings 操作（批量添加到数据库中）      
    if buffer:
        session.bulk_insert_mappings(ChannelBillRaw, buffer)

    # 提交事务    
    session.commit()
    logger.info("对账文件入库", extra={"ctx": {"file": detail_path.name, "rows": count}})
    return count # 返回入库笔数


def load_all_bills(session: Session, settle_date: date | None = None) -> dict[str, int]:
    """加载 bill_dir 下对账文件, 返回 {文件名: 笔数}。

    settle_date 为空时加载全部批次(全量导入); 传入日期则只加载该清算日的文件,
    避免日终对账时无关批次文件损坏拖累当前批次(BILL_*_{YYYYMMDD}_001.csv)。
    """
    bill_dir = Path(get_settings().bill_dir) #获取对账文件目录
    if not bill_dir.exists():
        raise BillValidationError(f"对账文件目录不存在: {bill_dir}")
    
    # 获取对账文件名称，如果 settle_date 为空，则获取所有文件名称，否则获取指定 settle_date 的文件名称
    pattern = "BILL_*_001.csv" if settle_date is None else f"BILL_*_{settle_date:%Y%m%d}_001.csv"
    loaded: dict[str, int] = {}

    #开始遍历对账文件
    for path in sorted(bill_dir.glob(pattern)):
        loaded[path.name] = load_bill_file(session, path)
    return loaded
