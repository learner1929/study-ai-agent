import os
from typing import cast

from dotenv import load_dotenv

from openai import OpenAI, Stream
from openai.types.chat import ChatCompletionChunk, ChatCompletionMessageParam

  

class helloAgentsLLM:
    '''
    定制的LLM客户端。
    它用于调用任何兼容OpenAI接口的服务，并默认使用流式响应。

    '''

    def __init__(
        self,
        model: str | None = None,
        apikey: str | None = None,
        baseUrl: str | None = None,
        timeout: int | None = None,
    ):

        """
        初始化客户端。优先使用传入参数，如果未提供，则从环境变量加载。
        """
        # 加载 .env 文件中的环境变量
        load_dotenv()

        self.model: str | None = model or os.getenv("LLM_MODEL_ID")
        self.apikey: str | None = apikey or os.getenv("LLM_API_KEY")
        self.baseUrl: str | None = baseUrl or os.getenv("LLM_BASE_URL")
        self.timeout: int = timeout or int(os.getenv("LLM_TIMEOUT", 60))

        # 显式判断 None，既便于类型检查器收窄类型，也能给出清晰报错
        if self.model is None or self.apikey is None or self.baseUrl is None:
            raise ValueError("模型ID、API密钥和服务地址必须被提供或在.env文件中定义。")
        self.client: OpenAI = OpenAI(
            api_key=self.apikey, base_url=self.baseUrl, timeout=self.timeout
        )

    def think(self, message: list[dict[str, str]], temperature: float = 0.7, stream: bool = True) -> str | None:
        '''
        调用大语言模型进行思考，并返回其响应。
        '''

        # 初始化时已保证 model 非空，这里断言便于类型检查器收窄
        assert self.model is not None
        print(f'正在使用{self.model}模型...')
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=cast(list[ChatCompletionMessageParam], message),
                temperature=temperature,
                stream=stream,
            )

            print('大模型响应成功...')

            collected_content: list[str] = []
            # 流式响应返回 Stream[ChatCompletionChunk]，断言便于类型检查器识别
            for chunk in cast("Stream[ChatCompletionChunk]", response):
                if not chunk.choices:
                    continue
                content = chunk.choices[0].delta.content or ""
                print(content, end="", flush=True)
                collected_content.append(content)
            print()  # 在流式输出结束后换行
            return ''.join(collected_content)
        except Exception as e:
            print(f'调用大语言模型失败: {e}')
            return None



if __name__ == "__main__":
    try:

        llm = helloAgentsLLM()

        exampleMessages = [
            {"role": "system", "content": "你是一个python开发助手"},
            {"role": "user", "content": "写一个快速排序算法"}
        ]
        print("--- 调用LLM ---")
        responseText = llm.think(exampleMessages)
        if responseText:
            print("\n\n--- 完整模型响应 ---")
            print(responseText)

    except ValueError as e:
        print(e)