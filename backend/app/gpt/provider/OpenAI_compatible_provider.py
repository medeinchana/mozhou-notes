from typing import Optional, Union

from app.utils.logger import get_logger
from app.utils.openai_client import build_openai_client
from app.enmus.exception import ProviderErrorEnum
from app.exceptions.provider import ProviderError

logging= get_logger(__name__)
class OpenAICompatibleProvider:
    def __init__(self, api_key: str, base_url: str, model: Union[str, None]=None):
        # build_openai_client：注入全局代理 + 校验 api_key 非空
        self.client = build_openai_client(api_key, base_url, key_label="模型供应商的 API Key")
        self.model = model

    @property
    def get_client(self):
        return self.client

    @staticmethod
    def test_connection(api_key: str, base_url: str, model: str) -> bool:
        """发一条最小化 chat completion 验证 key / base_url / model 三方都通。

        为什么不用 client.models.list()：
          - 部分代理 / 自建供应商不实现 /v1/models（如某些 OpenAI 兼容网关）
          - 部分供应商 key 在没有 inference 权限时 /v1/models 仍返回 200
        最终用户跑的就是 chat.completions.create，所以直接测它最忠实。
        收到有效流式数据后关闭连接，避免等待完整回答。
        """
        try:
            with build_openai_client(
                api_key, base_url, key_label="模型供应商的 API Key", timeout=15.0,
            ) as client:
                with client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": "You are a helpful assistant."},
                        {"role": "user", "content": "Reply only OK."},
                    ],
                    stream=True,
                    max_tokens=32,
                ) as stream:
                    for chunk in stream:
                        if chunk.choices:
                            logging.info(f"Chat 流式连接测试成功（model={model}）")
                            return True
            raise ValueError("接口未返回有效的 Chat 数据流")
        except Exception as e:
            detail = str(e)
            if api_key and api_key.strip():
                detail = detail.replace(api_key, '[已隐藏]').replace(api_key.strip(), '[已隐藏]')
            detail = detail[:1000]
            logging.warning(f"连通性测试失败（model={model}）：{detail}")
            raise ProviderError(
                code=ProviderErrorEnum.CONNECTION_TEST_FAILED.code,
                message=f"Chat 连接测试失败：{detail}",
            ) from e
