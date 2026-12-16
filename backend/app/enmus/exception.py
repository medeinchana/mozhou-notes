"""业务错误码枚举定义。"""
from __future__ import annotations

from enum import Enum


class _CodedErrorEnum(Enum):
    """统一携带数字错误码与可读文案的错误枚举基类。"""

    code: int
    message: str

    def __init__(self, code: int, message: str) -> None:
        self.code = code
        self.message = message


class ProviderErrorEnum(_CodedErrorEnum):
    CONNECTION_TEST_FAILED = (200101, "供应商连接测试失败")
    SAVE_FAILED = (200102, "供应商保存失败")
    CREATE_FAILED = (200103, "供应商创建失败")
    NOT_FOUND = (200104, "供应商不存在/未保存")
    WRONG_PARAMETER = (200105, "API / API 地址不正确")
    UNKNOW_ERROR = (200106, "未知错误")
    UNKNOWN_ERROR = (200106, "未知错误")


class NoteErrorEnum(_CodedErrorEnum):
    PLATFORM_NOT_SUPPORTED = (300101, "选择的平台不受支持")
