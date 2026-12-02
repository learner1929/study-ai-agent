"""集中式配置: 全部来自环境变量, 启动时校验, 缺失即失败(fail fast)。"""

from decimal import Decimal
from functools import lru_cache
from datetime import time

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """应用配置。环境变量前缀 CHECKBILL_, 支持 .env 文件。"""

    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="CHECKBILL_", extra="ignore"
    )

    # ---- 连接(必填, 缺失则启动报错) ----
    database_url: str  # 例: postgresql+psycopg://postgres:pwd@localhost:5432/checkbill

    # ---- 运行 ----
    log_level: str = "INFO"
    bill_dir: str = "data/bills"  # 模拟 SFTP 下发的对账文件目录

    # ---- 对账规则参数(默认值来自 channel-bank.md v2.2) ----
    fee_tail_tolerance: Decimal = Decimal("0.01")  # 手续费尾差容差(§5)
    cutoff_window_start: str = "23:00"  # 日切容差窗口起(§1)
    cutoff_window_end: str = "23:30"  # 日切容差窗口止(§1)
    long_auto_amount: Decimal = Decimal("1000")  # 长款自动补单金额上限(§4 处置矩阵)
    short_manual_amount: Decimal = Decimal("5000")  # 短款转人工金额下限(§4 处置矩阵)

    # ---- 费率卡(agent-policy.md §1, BANK_A 借记卡) ----
    # 口径约定: 两表 fee 字段统一存"应付通道手续费";
    # 商户费率 - 通道成本 = 净利差, 分润按净利差计算, 不做字段差比对
    merchant_fee_rate: Decimal = Decimal("0.0038")
    channel_cost_rate: Decimal = Decimal("0.0020")
    # 分润链已由 agent_account 库表驱动(每代理 cost_rate/parent_agent_no, profit.py 费率级差模型),
    # 不再使用固定分润比例配置

    # ---- 生产运维 ----
    api_key: str = ""  # 工作台写操作鉴权(CHECKBILL_API_KEY); 为空=关闭鉴权(演示模式)

    # ---- LLM(OpenAI 兼容协议, M3 归因 Agent) ----
    llm_model_id: str = ""
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_timeout: int = 60
    agent_max_steps: int = 5  # Investigate 循环步数上限(technical-design.md §9)
    report_max_retry: int = 3  # 归因报告 JSON 校验失败重试上限

    def llm_ready(self) -> bool:
        return bool(self.llm_model_id and self.llm_api_key and self.llm_base_url)

    def cutoff_window(self) -> tuple[time, time]:
        """解析日切容差窗口为 time 元组。23:00 - 23:30 ，解析成日期对象 """
        return (
            time.fromisoformat(self.cutoff_window_start),
            time.fromisoformat(self.cutoff_window_end),
        )


@lru_cache
def get_settings() -> Settings:
    """全局单例配置。缺少必填项时在此处抛错(fail fast)。"""
    return Settings()
