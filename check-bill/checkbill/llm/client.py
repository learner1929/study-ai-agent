"""OpenAI 兼容协议薄客户端: chat() 纯文本, chat_json() 强制 JSON + Pydantic 校验。"""

import json
from typing import TypeVar

from pydantic import BaseModel, ValidationError
from openai import OpenAI

from checkbill.config import get_settings
from checkbill.errors import AppError
from checkbill.log import get_logger

logger = get_logger(__name__)

M = TypeVar("M", bound=BaseModel)


class LLMError(AppError):
    def __init__(self, message: str):
        super().__init__(message, code="LLM_ERROR")


class LLMClient:
    """每次实例化从配置读取(配置项可热改), 内部持有 OpenAI SDK 客户端。"""

    def __init__(self) -> None:
        s = get_settings()
        if not s.llm_ready():
            raise LLMError(
                "LLM 配置不完整, 需要CHECKBILL_LLM_MODEL_ID/CHECKBILL_LLM_API_KEY/CHECKBILL_LLM_BASE_URL"
            )
        self.model = s.llm_model_id
        self._client = OpenAI(
            api_key=s.llm_api_key,
            base_url=s.llm_base_url,
            timeout=s.llm_timeout,
            max_retries=2,
        )

    def chat(self, messages: list[dict], temperature: float = 0.2) -> str:
        """纯文本对话。temperature 默认 0.2: 归因需要稳定输出而非发散。"""
        resp = self._client.chat.completions.create(
            model=self.model, messages=messages, temperature=temperature
        )
        return resp.choices[0].message.content or ""

    def chat_json(self, messages: list[dict], schema: type[M], max_retry: int | None = None) -> M:
        """要求模型输出 JSON 并按 Pydantic 模型强校验, 失败把错误信息回喂重试。

        重试次数计入差错单 retry_count(技术方案 §6.3), 超限抛 LLMError 转人工。
        """
        s = get_settings()
        retries = s.report_max_retry if max_retry is None else max_retry
        convo = list(messages)
        last_err: str = ""
        text = ""
        for attempt in range(1, retries + 1):
            try:
                text = self.chat(convo)
                # 剥掉可能的 markdown 代码围栏再解析
                text = text.strip()
                if text.startswith("```"):
                    text = text[text.find("{"): text.rfind("}") + 1]
                return schema.model_validate_json(text)
            except (json.JSONDecodeError, ValueError, ValidationError) as e:
                last_err = str(e)[:500]
                logger.warning("归因报告校验失败, 回喂重试", extra={"ctx": {"attempt": attempt}})
                convo = convo + [
                    {"role": "assistant", "content": text},
                    {
                        "role": "user",
                        "content": (
                            f"你的输出不是合法 JSON 或未通过 schema 校验: {last_err}\n"
                            f"请严格按 JSON Schema 重新输出, 不要任何解释文字。"
                        ),
                    },
                ]
        raise LLMError(f"归因报告连续 {retries} 次未通过校验, 转人工处理; 最后错误: {last_err}")
