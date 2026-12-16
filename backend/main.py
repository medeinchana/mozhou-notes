"""墨舟笔记后端服务入口。"""
from __future__ import annotations

from contextlib import asynccontextmanager
import os
from pathlib import Path
from typing import AsyncIterator

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import httpx
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles
import uvicorn

from app import create_app
from app.db.init_db import init_db
from app.db.provider_dao import seed_default_providers
from app.exceptions.exception_handlers import register_exception_handlers
from app.routers import (
    agent as agent_router,
    companion as companion_router,
    obsidian as obsidian_router,
    remote as remote_router,
)
from app.services.companion_manager import CompanionManager, is_loopback_host
from app.services.proxy_config_manager import ProxyConfigManager
from app.services.remote_link import RemoteLink, is_ts_address
from app.services.transcriber_config_manager import TranscriberConfigManager
from app.services.vector_store import background_indexing
from app.utils.logger import get_logger
from app.utils.path_helper import get_data_dir
from app.utils.response import accepts_gzip
from events import register_handler

logger = get_logger(__name__)
load_dotenv()

static_path = os.getenv("STATIC", "/static")
out_dir = os.getenv("OUT_DIR", "./static/screenshots")
static_dir = "static"
uploads_dir = "uploads"

for _folder in (static_dir, uploads_dir, out_dir):
    Path(_folder).mkdir(parents=True, exist_ok=True)

CORS_ORIGIN_REGEX = "|".join(
    (
        r"^chrome-extension://[a-z]+$",
        r"^moz-extension://.+$",
        r"^http://(localhost|127\.0\.0\.1)(:\d+)?$",
        r"^tauri://localhost$",
        r"^https?://tauri\.localhost$",
        r"^https://appassets\.androidplatform\.net$",
    )
)

_GZIP_BYPASS_EXACT = frozenset({"/api/notes/export", "/api/obsidian/bundle"})


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """分阶段初始化事件总线、SQLite、任务恢复、默认供应商与全局代理。"""
    try:
        logger.info("[startup 1/5] 注册转写与任务事件处理器")
        register_handler()

        logger.info("[startup 2/5] 初始化 SQLite 数据库与崩溃恢复")
        init_db()
        from app.db.library_dao import NOTE_OUTPUT_DIR
        from app.services.task_recovery import recover_transcriptions, worker_guard

        recover_transcriptions()

        logger.info("[startup 3/5] 加载音频转写引擎配置")
        asr_cfg = TranscriberConfigManager().get_config()
        logger.info(
            "           当前转写引擎: type=%s, fallback=%s",
            asr_cfg.get("transcriber_type"),
            asr_cfg.get("fallback_type") or "none",
        )

        logger.info("[startup 4/5] 校验并补齐默认模型供应商")
        seed_default_providers()
        if ProxyConfigManager().apply_to_env():
            logger.info("           已同步全局代理配置至进程环境变量")

        logger.info("[startup 5/5] 墨舟笔记后端就绪")
    except Exception:
        logger.exception("[startup FAILED] 墨舟笔记后端启动失败")
        raise

    with worker_guard(NOTE_OUTPUT_DIR), background_indexing():
        async with httpx.AsyncClient(timeout=10.0) as image_client:
            application.state.image_client = image_client
            remote_link = RemoteLink(remote_router.dispatch)
            application.state.remote_link = remote_link
            remote_link.start()
            try:
                yield
            finally:
                await remote_link.stop()


class WorkbenchGZipMiddleware(GZipMiddleware):
    """仅对文本与 JSON 响应启用 GZip，跳过短轮询、Range 流、二进制媒体与归档流。"""

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            path: str = scope["path"]
            bypass_prefixes = ("/media/", "/uploads/", f"{static_path}/", "/api/image_proxy")
            has_range = any(name == b"range" for name, _ in scope["headers"])
            if (
                path.startswith(bypass_prefixes)
                or path in _GZIP_BYPASS_EXACT
                or has_range
                or not accepts_gzip(scope)
            ):
                await self.app(scope, receive, send)
                return
        await super().__call__(scope, receive, send)


app = create_app(lifespan=lifespan)
for _extra_router in (agent_router, companion_router, remote_router, obsidian_router):
    app.include_router(_extra_router.router, prefix="/api")

app.add_middleware(WorkbenchGZipMiddleware, minimum_size=1000, compresslevel=3)


@app.middleware("http")
async def companion_lan_guard(request: Request, call_next):
    """校验局域网伴侣访问令牌与 Tailscale 点对点配对入口。"""
    if request.method == "OPTIONS":
        return await call_next(request)

    client_host = request.client.host if request.client else None
    if is_loopback_host(client_host):
        return await call_next(request)

    if (
        request.method == "POST"
        and request.url.path == "/api/companion/link"
        and is_ts_address(client_host)
    ):
        return await call_next(request)

    allowed, reason = CompanionManager().verify_request(
        client_host=client_host,
        path=request.url.path,
        header_token=request.headers.get("x-mozhou-token"),
        auth_header=request.headers.get("authorization"),
        query_token=request.query_params.get("token"),
    )
    if not allowed:
        return JSONResponse(
            status_code=403,
            content={"code": 403, "msg": reason, "data": None},
        )
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=CORS_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
register_exception_handlers(app)
app.mount(static_path, StaticFiles(directory=static_dir), name="static")
app.mount("/uploads", StaticFiles(directory=uploads_dir), name="uploads")
app.mount("/media", StaticFiles(directory=get_data_dir()), name="media")


if __name__ == "__main__":
    listen_host = os.getenv("BACKEND_HOST", "0.0.0.0")
    listen_port = int(os.getenv("BACKEND_PORT", "8483"))
    logger.info("Starting Mozhou Notes API on %s:%s", listen_host, listen_port)
    uvicorn.run(app, host=listen_host, port=listen_port, reload=False)
