"""结构化 JSON 日志: 禁止散落 print, 统一经此模块输出。"""

import json
import logging
import sys
from datetime import datetime, timezone

from checkbill.config import get_settings


class JsonFormatter(logging.Formatter):
    """把日志记录序列化为单行 JSON, 便于采集与检索。"""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # 附加额外上下文字段(调用方用 extra={...} 传入)
        for key, value in getattr(record, "ctx", {}).items():
            payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logging() -> None:
    """初始化根日志器(幂等, 可重复调用)。"""
    level = getattr(logging, get_settings().log_level.upper(), logging.INFO)
    root = logging.getLogger()
    if any(isinstance(h.formatter, JsonFormatter) for h in root.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.handlers = [handler]
    root.setLevel(level)


def get_logger(name: str) -> logging.Logger:
    """获取带 JSON 格式的日志器。上下文字段用 logger.info('...', extra={'ctx': {...}})。"""
    return logging.getLogger(name)
