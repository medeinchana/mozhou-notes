import gzip
import re
from functools import lru_cache

import orjson
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers


def accepts_gzip(scope) -> bool:
    encodings = Headers(scope=scope).get("accept-encoding", "").lower()
    for token in encodings.split(","):
        name, _, quality = token.partition(";")
        if name.strip() == "gzip":
            return not re.fullmatch(r"\s*q\s*=\s*0(?:\.0*)?\s*", quality)
    return False


def _compress(body: bytes) -> bytes:
    return gzip.compress(body, compresslevel=3, mtime=0)


# 以实际响应字节为键，改写、改分组、进度变化后自动失效。
_compress_recent = lru_cache(maxsize=8)(_compress)


class _ApiResponse(JSONResponse):
    async def __call__(self, scope, receive, send):
        if (len(self.body) >= 128 * 1024 and scope.get("method") == "GET"
                and scope["path"].startswith(("/api/notes/", "/api/task_status/"))
                and "range" not in Headers(scope=scope) and accepts_gzip(scope)):
            compress = _compress_recent if len(self.body) <= 2 * 1024 * 1024 else _compress
            body = await run_in_threadpool(compress, self.body)
            headers = dict(self.headers)
            headers.update({"content-encoding": "gzip", "content-length": str(len(body)), "vary": "Accept-Encoding"})
            return await Response(body, self.status_code, headers, background=self.background)(scope, receive, send)
        return await super().__call__(scope, receive, send)

    def render(self, content) -> bytes:
        try:
            return orjson.dumps(content, option=orjson.OPT_NON_STR_KEYS)
        except orjson.JSONEncodeError:
            # 兼容含超长整型 ID 的下载器元信息。
            return super().render(content)


class ResponseWrapper:
    @staticmethod
    def success(data=None, msg="success", code=0):
        return _ApiResponse(content={
            "code": code,
            "msg": msg,
            "data": data
        })

    @staticmethod
    def error(msg="error", code=500, data=None):
        return _ApiResponse(content={
            "code": code,
            "msg": str(msg),
            "data": data
        })
