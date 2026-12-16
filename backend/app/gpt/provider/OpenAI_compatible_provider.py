"""OpenAI 兼容 HTTP 供应商客户端封装与最小化流式连通性探测。"""
from __future__ import annotations

from typing import Any

from app.enmus.exception import ProviderErrorEnum
from app.exceptions.provider import ProviderError
from app.utils.logger import get_logger
from app.utils.openai_client import build_openai_client

logger = get_logger(__name__)

_PROBE_MESSAGES: list[dict[str, str]] = [
    {"role": "system", "content": "You are a helpful assistant."},
    {"role": "user", "content": "Reply only OK."},
]


def _redact_secret(message: str, secret: str | None) -> str:
    if not secret:
        return message
    cleaned = secret.strip()
    redacted = message.replace(secret, "[已隐藏]")
    return redacted.replace(cleaned, "[已隐藏]") if cleaned else redacted


class OpenAICompatibleProvider:
    """封装兼容 OpenAI Chat Completions 协议的模型客户端。"""

    def __init__(self, api_key: str, base_url: str, model: str | None = None) -> None:
        self.client = build_openai_client(api_key, base_url, key_label="模型供应商的 API Key")
        self.model = model

    @property
    def get_client(self) -> Any:
        return self.client

    @staticmethod
    def test_connection(api_key: str, base_url: str, model: str) -> bool:
        """通过最小流式 Chat Completion 请求验证密钥、网关地址与模型名称均可用。"""
        try:
            with build_openai_client(
                api_key,
                base_url,
                key_label="模型供应商的 API Key",
                timeout=15.0,
            ) as client:
                with client.chat.completions.create(
                    model=model,
                    messages=_PROBE_MESSAGES,
                    stream=True,
                    max_tokens=32,
                ) as stream:
                    for chunk in stream:
                        if getattr(chunk, "choices", None):
                            logger.info("Chat stream probe succeeded (model=%s)", model)
                            return True
            raise ValueError("接口未返回有效的 Chat 数据流")
        except Exception as exc:
            detail = _redact_secret(str(exc), api_key)[:1000]
            logger.warning("Chat connectivity probe failed (model=%s): %s", model, detail)
            raise ProviderError(
                code=ProviderErrorEnum.CONNECTION_TEST_FAILED.code,
                message=f"Chat 连接测试失败：{detail}",
            ) from exc
