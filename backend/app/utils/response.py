"""墨舟笔记统一 JSON API 响应封装与大负载线程池 GZip 压缩。"""
from __future__ import annotations

import gzip
import re
from functools import lru_cache
from typing import Any

import orjson
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

_ZERO_Q_RE = re.compile(r"\s*q\s*=\s*0(?:\.0*)?\s*")
_GZIP_MIN_BYTES = 128 * 1024
_GZIP_CACHE_MAX_BYTES = 2 * 1024 * 1024
_COMPRESSIBLE_PREFIXES = ("/api/notes/", "/api/task_status/")


def accepts_gzip(scope: dict[str, Any]) -> bool:
    """判断客户端请求头 `Accept-Encoding` 是否允许 `gzip` 编码（排除 `q=0`）。"""
    raw_header = Headers(scope=scope).get("accept-encoding", "").lower()
    if not raw_header:
        return False
    for item in raw_header.split(","):
        codec, _, params = item.partition(";")
        if codec.strip() == "gzip":
            return _ZERO_Q_RE.fullmatch(params) is None
    return False


def _gzip_encode(payload: bytes) -> bytes:
    return gzip.compress(payload, compresslevel=3, mtime=0)


@lru_cache(maxsize=8)
def _gzip_encode_cached(payload: bytes) -> bytes:
    return _gzip_encode(payload)


class _MozhouJsonResponse(JSONResponse):
    """基于 `orjson` 加速序列化，并对详情/轮询大包在线程池内执行内容指纹缓存压缩。"""

    def render(self, content: Any) -> bytes:
        try:
            return orjson.dumps(content, option=orjson.OPT_NON_STR_KEYS)
        except orjson.JSONEncodeError:
            # 兼容超出 64 位整型的第三方平台 ID
            return super().render(content)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        payload_len = len(self.body)
        if (
            payload_len >= _GZIP_MIN_BYTES
            and scope.get("method") == "GET"
            and str(scope.get("path", "")).startswith(_COMPRESSIBLE_PREFIXES)
            and "range" not in Headers(scope=scope)
            and accepts_gzip(scope)
        ):
            encoder = _gzip_encode_cached if payload_len <= _GZIP_CACHE_MAX_BYTES else _gzip_encode
            compressed = await run_in_threadpool(encoder, self.body)
            merged_headers = {
                **dict(self.headers),
                "content-encoding": "gzip",
                "content-length": str(len(compressed)),
                "vary": "Accept-Encoding",
            }
            delegated = Response(
                content=compressed,
                status_code=self.status_code,
                headers=merged_headers,
                background=self.background,
            )
            await delegated(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


class ResponseWrapper:
    """对外 `{ code, msg, data }` 协议响应构造器。"""

    @staticmethod
    def success(data: Any = None, msg: str = "success", code: int = 0) -> JSONResponse:
        return _MozhouJsonResponse(content={"code": code, "msg": msg, "data": data})

    @staticmethod
    def error(msg: Any = "error", code: int = 500, data: Any = None) -> JSONResponse:
        return _MozhouJsonResponse(content={"code": code, "msg": str(msg), "data": data})


__all__ = ["ResponseWrapper", "accepts_gzip"]
