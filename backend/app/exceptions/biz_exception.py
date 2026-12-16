"""通用业务异常定义。"""
from __future__ import annotations

from typing import Any


class BizException(Exception):
    """携带统一数值错误码与前端可读消息的业务异常。"""

    def __init__(self, code: int | Any, message: str = "业务异常") -> None:
        resolved_code = int(getattr(code, "code", code))
        super().__init__(message)
        self.code: int = resolved_code
        self.message: str = message
