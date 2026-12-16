"""墨舟笔记 FastAPI 应用工厂。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI


def create_app(lifespan: Any = None) -> FastAPI:
    """按需装配核心 API 路由，避免 CLI 或独立工具导入时加载完整 Web 依赖。"""
    from fastapi import FastAPI

    from .routers import chat, collection, config, library, media, model, note, provider

    application = FastAPI(
        title="墨舟笔记 API",
        version="1.4.6",
        lifespan=lifespan,
    )
    for router_module in (note, provider, model, config, chat, library, media, collection):
        application.include_router(router_module.router, prefix="/api")
    return application
