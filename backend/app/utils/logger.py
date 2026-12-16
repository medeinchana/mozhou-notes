"""墨舟笔记统一日志工厂（控制台 + 轮转日志文件）。"""
from __future__ import annotations

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_DIR = Path("logs")
_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s - %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_MAX_LOG_BYTES = 10 * 1024 * 1024
_BACKUP_COUNT = 3

_INIT_LOCK = threading.Lock()
_SHARED_HANDLERS: list[logging.Handler] | None = None


def _build_shared_handlers() -> list[logging.Handler]:
    formatter = logging.Formatter(fmt=_LOG_FORMAT, datefmt=_DATE_FORMAT)

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    handlers: list[logging.Handler] = [stream_handler]

    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        rotating_handler = RotatingFileHandler(
            LOG_DIR / "app.log",
            maxBytes=_MAX_LOG_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
        rotating_handler.setFormatter(formatter)
        handlers.append(rotating_handler)
    except OSError:
        # 只读工作目录下退化为仅标准输出，不阻塞业务启动
        pass

    return handlers


def get_logger(name: str) -> logging.Logger:
    """获取或初始化指定模块名的墨舟日志器。"""
    global _SHARED_HANDLERS
    log = logging.getLogger(name)
    if log.handlers:
        return log

    with _INIT_LOCK:
        if _SHARED_HANDLERS is None:
            _SHARED_HANDLERS = _build_shared_handlers()
        if not log.handlers:
            log.setLevel(logging.INFO)
            for handler in _SHARED_HANDLERS:
                log.addHandler(handler)
            log.propagate = False
    return log


__all__ = ["LOG_DIR", "get_logger"]
