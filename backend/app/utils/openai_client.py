"""墨舟笔记 OpenAI 兼容 SDK 客户端统一构造器（凭证前置校验与代理注入）。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.services.proxy_config_manager import ProxyConfigManager
from app.utils.logger import get_logger

if TYPE_CHECKING:
    from openai import OpenAI

logger = get_logger(__name__)

_DEFAULT_PROXY_TIMEOUT = 600.0


def build_openai_client(
    api_key: str | None,
    base_url: str | None,
    *,
    key_label: str = "API Key",
    timeout: float | None = None,
    max_retries: int | None = None,
) -> OpenAI:
    """构造注入了全局代理并完成非空凭证检查的 `OpenAI` 客户端。"""
    cleaned_key = str(api_key or "").strip()
    if not cleaned_key:
        raise ValueError(f"{key_label} 未配置，请先在「设置」里填写后再使用")

    from openai import OpenAI

    client_opts: dict[str, Any] = {
        "api_key": cleaned_key,
        "base_url": base_url,
    }
    if timeout is not None:
        client_opts["timeout"] = timeout
    if max_retries is not None:
        client_opts["max_retries"] = max_retries

    proxy_url = ProxyConfigManager().get_proxy_url()
    if proxy_url:
        import httpx

        client_opts["http_client"] = httpx.Client(
            proxy=proxy_url,
            timeout=timeout if timeout is not None else _DEFAULT_PROXY_TIMEOUT,
        )
        logger.info("OpenAI 兼容客户端已挂载全局代理")

    return OpenAI(**client_opts)


__all__ = ["build_openai_client"]
