"""墨舟笔记业务状态码枚举定义。"""
from __future__ import annotations

from enum import IntEnum


class StatusCode(IntEnum):
    """对外 HTTP / 任务管线统一错误与成功状态码。"""

    SUCCESS = 0
    FAIL = 1

    DOWNLOAD_ERROR = 1001
    TRANSCRIBE_ERROR = 1002
    GENERATE_ERROR = 1003

    INVALID_URL = 2001
    PARAM_ERROR = 2002

    @property
    def is_ok(self) -> bool:
        return self is StatusCode.SUCCESS


__all__ = ["StatusCode"]
