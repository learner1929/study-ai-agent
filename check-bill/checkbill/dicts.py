"""码表(单一事实来源): 等级与状态的数字编码 ↔ 中文标签映射。

约定(v2.1 起库内直接存编码):
1. 数据库 auto_level/status 列均为 SMALLINT 编码(等级 1-9, 状态 1-3);
2. 对外(API/前端)输出 "编码 + 中文标签", 编码在本模块定义, 前端同构映射;
3. 等级采用 9 级制, 当前业务规则只产生 1/3/5 三档, 其余档位为多通道扩展预留;
4. LLM 归因报告内部仍用英文(LOW/MEDIUM/HIGH), 由本模块 risk_code() 转码。
"""

# ---- 差错等级(9 级制, 值越大风险越高) ----
# 现行映射: LOW(引擎/LLM) → 1; MEDIUM → 3; HIGH → 5
RISK_LEVEL_TABLE: dict[int, tuple[str, str]] = {
    1: ("LOW", "低"),
    2: ("LOW_MEDIUM", "低中"),
    3: ("MEDIUM", "中"),
    4: ("MEDIUM_HIGH", "中高"),
    5: ("HIGH", "高"),
    6: ("EXTREME_HIGH", "极高"),
    7: ("SEVERE", "严重"),
    8: ("VERY_SEVERE", "非常严重"),
    9: ("IRREVERSIBLE", "无法挽回"),
}

# 库内常用等级编码(引擎直接引用这些常量, 不再写英文)
RISK_LOW = 1
RISK_MEDIUM = 3
RISK_HIGH = 5

_EN_TO_RISK_CODE = {en: code for code, (en, _cn) in RISK_LEVEL_TABLE.items()}


def risk_code(level_en: str | None) -> int:
    """英文等级(LLM 报告) → 数字编码; 未知值返回 3(中)。"""
    return _EN_TO_RISK_CODE.get((level_en or "").upper(), 3)


def risk_label(code: int) -> str:
    return RISK_LEVEL_TABLE.get(code, (None, "未知"))[1]


# ---- 差错单状态(3 级; 3 为派生态, 落库为 1 + handler 标记) ----
DIFF_STATUS_TABLE: dict[int, tuple[str, str]] = {
    1: ("PENDING", "待处理"),
    2: ("RESOLVED", "已闭环"),
    3: ("ESCALATED", "已升级人工"),  # 派生: 状态 1 且 handler=MANUAL_ESCALATED
}

# 库内常用状态编码
POOL_STATUS_PENDING = 1
POOL_STATUS_RESOLVED = 2
POOL_STATUS_ESCALATED = 3


def status_code_and_label(status: int | None, handler: str | None = None) -> tuple[int, str]:
    """库内状态编码(+处理人标记) → (展示编码, 中文标签)。"""
    status = status if status is not None else 0
    if status == POOL_STATUS_PENDING and handler == "MANUAL_ESCALATED":
        return POOL_STATUS_ESCALATED, DIFF_STATUS_TABLE[3][1]
    return status, DIFF_STATUS_TABLE.get(status, (None, "未知"))[1]


# ---- 差错类型(7 类) ----
DIFF_TYPE_TABLE: dict[int, tuple[str, str]] = {
    1: ("SHORT_ACCOUNT", "短款"),
    2: ("LONG_ACCOUNT", "长款"),
    3: ("STATUS_MISMATCH", "状态不一致"),
    4: ("FEE_MISMATCH", "手续费差异"),
    5: ("PROFIT_ERROR", "分润未冲回"),
    6: ("PROFIT_NOT_SETTLED", "分润未入账"),
    7: ("PROFIT_REPEAT", "分润重复"),
}

# 库内常用差错类型编码(引擎直接引用)
DIFF_SHORT = 1
DIFF_LONG = 2
DIFF_STATUS = 3
DIFF_FEE = 4
DIFF_PROFIT_ERROR = 5
DIFF_PROFIT_NOT_SETTLED = 6
DIFF_PROFIT_REPEAT = 7

_EN_TO_DIFF_TYPE = {en: code for code, (en, _cn) in DIFF_TYPE_TABLE.items()}


def diff_type_code(type_en: str | None) -> int:
    return _EN_TO_DIFF_TYPE.get((type_en or "").upper(), 0)


def diff_type_label(code: int) -> str:
    return DIFF_TYPE_TABLE.get(code, (None, "未知"))[1]


# ---- 交易状态(3 级, 内部流水与通道账单通用) ----
TXN_STATUS_TABLE: dict[int, tuple[str, str]] = {
    1: ("SUCCESS", "成功"),
    2: ("FAILED", "失败"),
    3: ("PAYING", "支付中"),
}

_TXN_EN_TO_CODE = {en: code for code, (en, _cn) in TXN_STATUS_TABLE.items()}

# 库内常用交易状态编码
TXN_SUCCESS = 1
TXN_FAILED = 2
TXN_PAYING = 3


def txn_status_code(status_en: str | None) -> int:
    """英文交易状态(通道文件/LLM 报告) → 编码; 未知返回 0(未知)。"""
    return _TXN_EN_TO_CODE.get((status_en or "").upper(), 0)


def txn_status_label(code: int | None) -> str:
    return TXN_STATUS_TABLE.get(code, (None, "未知"))[1]


# ---- 业务类型(2 类) ----
BIZ_TYPE_TABLE: dict[int, tuple[str, str]] = {
    1: ("CONSUME", "消费"),
    2: ("REFUND", "退款"),
}

_BIZ_EN_TO_CODE = {en: code for code, (en, _cn) in BIZ_TYPE_TABLE.items()}

BIZ_CONSUME = 1
BIZ_REFUND = 2


def biz_type_code(type_en: str | None) -> int:
    return _BIZ_EN_TO_CODE.get((type_en or "").upper(), 0)


def biz_type_label(code: int | None) -> str:
    return BIZ_TYPE_TABLE.get(code, (None, "未知"))[1]


# ---- 分润流水状态(4 级) ----
PROFIT_STATUS_TABLE: dict[int, tuple[str, str]] = {
    1: ("SETTLED", "已入账"),
    2: ("FROZEN", "冻结"),
    3: ("REVERSED", "已冲正"),
    4: ("OWED", "挂账"),
}

PROFIT_SETTLED = 1
PROFIT_FROZEN = 2
PROFIT_REVERSED = 3
PROFIT_OWED = 4

_EN_TO_PROFIT_STATUS = {en: code for code, (en, _cn) in PROFIT_STATUS_TABLE.items()}


def profit_status_code(status_en: str | None) -> int:
    return _EN_TO_PROFIT_STATUS.get((status_en or "").upper(), 0)


def profit_status_label(code: int | None) -> str:
    return PROFIT_STATUS_TABLE.get(code, (None, "未知"))[1]


# ---- 分润层级(码表) ----
AGENT_LEVEL_TABLE: dict[int, tuple[str, str]] = {
    1: ("SERV", "服务商"),
    2: ("AGT1", "二级代理"),
}

AGENT_SERV = 1
AGENT_AGT1 = 2

_EN_TO_AGENT_LEVEL = {en: code for code, (en, _cn) in AGENT_LEVEL_TABLE.items()}


def agent_level_code(level_en: str | None) -> int:
    return _EN_TO_AGENT_LEVEL.get((level_en or "").upper(), 0)


def agent_level_label(code: int | None) -> str:
    return AGENT_LEVEL_TABLE.get(code, (None, "未知层级"))[1]


# ---- 顺延台账状态(3 级) ----
DEFERRED_STATUS_TABLE: dict[int, tuple[str, str]] = {
    1: ("PENDING", "待核销"),
    2: ("RESOLVED", "已核销"),
    3: ("SHORT_ESCALATED", "已转真短款"),
}

DEFER_PENDING = 1
DEFER_RESOLVED = 2
DEFER_SHORT = 3

# ---- 批次状态(3 级) ----
BATCH_STATUS_TABLE: dict[int, tuple[str, str]] = {
    1: ("INIT", "初始化"),
    2: ("OK", "正常"),
    3: ("WARN", "告警"),
}

BATCH_INIT = 1
BATCH_OK = 2
BATCH_WARN = 3

_EN_TO_BATCH_STATUS = {en: code for code, (en, _cn) in BATCH_STATUS_TABLE.items()}


def batch_status_code(status_en: str | None) -> int:
    return _EN_TO_BATCH_STATUS.get((status_en or "").upper(), 0)


def batch_status_label(code: int | None) -> str:
    return BATCH_STATUS_TABLE.get(code, (None, "未知"))[1]
