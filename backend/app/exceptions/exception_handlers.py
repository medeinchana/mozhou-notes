"""FastAPI 全局异常处理器注册。"""
from __future__ import annotations

from fastapi import FastAPI, Request

from app.exceptions.biz_exception import BizException
from app.exceptions.note import NoteError
from app.exceptions.provider import ProviderError
from app.utils.logger import get_logger
from app.utils.response import ResponseWrapper as R

logger = get_logger(__name__)


def register_exception_handlers(app: FastAPI) -> None:
    """将业务异常与未捕获异常统一封装为 `{code, msg, data}` JSON 响应。"""

    @app.exception_handler(BizException)
    async def _handle_biz_error(_request: Request, exc: BizException):
        logger.warning("BizException [%s]: %s", exc.code, exc.message)
        return R.error(code=exc.code, msg=str(exc.message))

    @app.exception_handler(NoteError)
    async def _handle_note_error(_request: Request, exc: NoteError):
        logger.warning("NoteError [%s]: %s", exc.code, exc.message)
        return R.error(code=exc.code, msg=str(exc.message))

    @app.exception_handler(ProviderError)
    async def _handle_provider_error(_request: Request, exc: ProviderError):
        logger.warning("ProviderError [%s]: %s", exc.code, exc.message)
        return R.error(code=exc.code, msg=str(exc.message))

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(_request: Request, exc: Exception):
        logger.exception("Unhandled server exception: %s", exc)
        return R.error(code=500000, msg="系统异常")
