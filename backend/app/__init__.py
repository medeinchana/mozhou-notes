from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI


def create_app(lifespan) -> FastAPI:
    # CLI、抽帧与提示词工具不需要启动整套 Web 路由和模型依赖。
    from fastapi import FastAPI
    from .routers import note, provider, model, config, chat, library, media, collection

    app = FastAPI(title="哔站拾课", lifespan=lifespan)
    app.include_router(note.router, prefix="/api")
    app.include_router(provider.router, prefix="/api")
    app.include_router(model.router,prefix="/api")
    app.include_router(config.router,  prefix="/api")
    app.include_router(chat.router, prefix="/api")
    app.include_router(library.router, prefix="/api")
    app.include_router(media.router, prefix="/api")
    app.include_router(collection.router, prefix="/api")

    return app
