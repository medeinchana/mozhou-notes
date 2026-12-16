"""笔记与媒体源解析异常。"""
from __future__ import annotations

from typing import Any

from app.enmus.exception import NoteErrorEnum, ProviderErrorEnum


class NoteError(Exception):
    """笔记生成链路中的业务错误。"""

    def __init__(
        self,
        message: str = "",
        code: int | NoteErrorEnum | ProviderErrorEnum | Any = NoteErrorEnum.PLATFORM_NOT_SUPPORTED.code,
    ) -> None:
        resolved_code = int(getattr(code, "code", code))
        resolved_msg = message or str(getattr(code, "message", "笔记处理异常"))
        super().__init__(resolved_msg)
        self.code: int = resolved_code
        self.message: str = resolved_msg
