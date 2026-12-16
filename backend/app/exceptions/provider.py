"""模型供应商配置与连通性异常。"""
from __future__ import annotations

from typing import Any

from app.enmus.exception import ProviderErrorEnum


class ProviderError(Exception):
    """供应商配置校验或模型连通性异常。"""

    def __init__(
        self,
        message: str = "",
        code: int | ProviderErrorEnum | Any = ProviderErrorEnum.UNKNOWN_ERROR.code,
    ) -> None:
        resolved_code = int(getattr(code, "code", code))
        resolved_msg = message or str(getattr(code, "message", "模型供应商异常"))
        super().__init__(resolved_msg)
        self.code: int = resolved_code
        self.message: str = resolved_msg
