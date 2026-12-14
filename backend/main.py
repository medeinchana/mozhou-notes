import os
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles
from dotenv import load_dotenv

from app.db.init_db import init_db
from app.db.provider_dao import seed_default_providers
from app.exceptions.exception_handlers import register_exception_handlers
# from app.db.model_dao import init_model_table
# from app.db.provider_dao import init_provider_table
from app.utils.logger import get_logger
from app.utils.response import accepts_gzip
from app.utils.path_helper import get_data_dir
from app import create_app
from app.routers import agent as agent_router
from app.routers import companion as companion_router
from app.routers import remote as remote_router
from app.services.remote_link import RemoteLink, is_ts_address
from app.routers import obsidian as obsidian_router
from app.services.companion_manager import CompanionManager, is_loopback_host
from app.services.transcriber_config_manager import TranscriberConfigManager
from app.services.vector_store import background_indexing
from events import register_handler
from ffmpeg_helper import ensure_ffmpeg_or_raise

logger = get_logger(__name__)
load_dotenv()

# 读取 .env 中的路径
static_path = os.getenv('STATIC', '/static')
out_dir = os.getenv('OUT_DIR', './static/screenshots')

# 自动创建本地目录（static 和 static/screenshots）
static_dir = "static"
uploads_dir = "uploads"
if not os.path.exists(static_dir):
    os.makedirs(static_dir)
if not os.path.exists(uploads_dir):
    os.makedirs(uploads_dir)

if not os.path.exists(out_dir):
    os.makedirs(out_dir)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动序列拆成 5 步、每步独立日志 + 异常时打明确的 [startup N/5 FAILED] 标记。
    # 目的：用户 docker logs 一眼能看出后端死在哪一步，避免「容器一直重启但看不出原因」。
    try:
        logger.info("[startup 1/5] register_handler() — 注册事件处理器")
        register_handler()

        logger.info("[startup 2/5] init_db() — 初始化 SQLite 数据库")
        init_db()
        from app.db.library_dao import NOTE_OUTPUT_DIR
        from app.services.task_recovery import recover_transcriptions, worker_guard
        recover_transcriptions()

        logger.info("[startup 3/5] TranscriberConfigManager — 读取转写器配置")
        # 转写器不再在启动时强制初始化，而是在首次生成笔记时按需创建。
        # 如果配置了不可用的类型（如 mlx-whisper 未安装），会在使用时报错而非静默回退。
        _cfg = TranscriberConfigManager().get_config()
        logger.info(
            f"           当前转写器: type={_cfg['transcriber_type']}, "
            f"model_size={_cfg['whisper_model_size']}"
        )

        logger.info("[startup 4/5] seed_default_providers() — 初始化默认 LLM 供应商")
        seed_default_providers()

        # 把已配置的代理 export 到环境变量，让 huggingface_hub（whisper 模型下载）
        # 也能走代理——含转写时的按需下载（issue #417）。
        from app.services.proxy_config_manager import ProxyConfigManager
        _proxy = ProxyConfigManager().apply_to_env()
        if _proxy:
            logger.info("           已应用全局代理到环境变量")

        logger.info("[startup 5/5] 启动完成，等待请求")
    except Exception:
        logger.exception("[startup FAILED] 后端启动期异常，详见堆栈；容器会退出并由 restart 策略决定是否重试")
        raise

    with worker_guard(NOTE_OUTPUT_DIR), background_indexing():
        async with httpx.AsyncClient(timeout=10.0) as image_client:
            app.state.image_client = image_client
            app.state.remote_link = RemoteLink(remote_router.dispatch)
            app.state.remote_link.start()
            try:
                yield
            finally:
                await app.state.remote_link.stop()

app = create_app(lifespan=lifespan)
app.include_router(agent_router.router, prefix="/api")
app.include_router(companion_router.router, prefix="/api")
app.include_router(remote_router.router, prefix="/api")
app.include_router(obsidian_router.router, prefix="/api")

# 允许的源：本地 web 端 + Tauri 桌面端 + 安卓 WebView 资源域 + 浏览器扩展（chrome/edge/firefox）
CORS_ORIGIN_REGEX = (
    r"^chrome-extension://[a-z]+$"
    r"|^moz-extension://.+$"
    r"|^http://(localhost|127\.0\.0\.1)(:\d+)?$"
    r"|^tauri://localhost$"
    r"|^https?://tauri\.localhost$"
    r"|^https://appassets\.androidplatform\.net$"
)


class WorkbenchGZipMiddleware(GZipMiddleware):
    """对 JSON 和文本压缩，视频拖动、已压缩图片与 ZIP 保留原始字节。"""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and (
            scope["path"].startswith(("/media/", "/uploads/", static_path + "/", "/api/image_proxy"))
            or scope["path"] in ("/api/notes/export", "/api/obsidian/bundle")
            or any(name == b"range" for name, _ in scope["headers"])
            or not accepts_gzip(scope)
        ):
            return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)


# 在 HTTP 包装器将响应转为流之前判断体积，短轮询无需压缩。
app.add_middleware(WorkbenchGZipMiddleware, minimum_size=1000, compresslevel=3)


@app.middleware("http")
async def companion_lan_guard(request: Request, call_next):
    if request.method == "OPTIONS":
        return await call_next(request)
    client_host = request.client.host if request.client else None
    if is_loopback_host(client_host):
        return await call_next(request)
    if request.method == "POST" and request.url.path == "/api/companion/link" and is_ts_address(client_host):
        # Tailscale 仅可访问这一个加密入口，设备校验由 direct 完成。
        return await call_next(request)
    ok, reason = CompanionManager().verify_request(
        client_host=client_host,
        path=request.url.path,
        header_token=request.headers.get("x-mozhou-token"),
        auth_header=request.headers.get("authorization"),
        query_token=request.query_params.get("token"),
    )
    if not ok:
        return JSONResponse(status_code=403, content={"code": 403, "msg": reason, "data": None})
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
    port = int(os.getenv("BACKEND_PORT", 8483))
    host = os.getenv("BACKEND_HOST", "0.0.0.0")
    logger.info(f"Starting server on {host}:{port}")
    uvicorn.run(app, host=host, port=port, reload=False)
