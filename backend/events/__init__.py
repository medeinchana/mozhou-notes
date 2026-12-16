"""墨舟笔记后台事件监听器注册入口。"""
from __future__ import annotations

import threading

from app.utils.logger import get_logger
from events.handlers import cleanup_temp_files, is_matching_media_artifact
from events.signals import transcription_finished

logger = get_logger(__name__)

_REGISTER_LOCK = threading.Lock()
_REGISTERED = False


def register_handler() -> bool:
    """幂等注册转写完成后的临时文件回收监听器。"""
    global _REGISTERED
    with _REGISTER_LOCK:
        if _REGISTERED and bool(transcription_finished.receivers):
            return True
        try:
            transcription_finished.connect(cleanup_temp_files, weak=False)
            _REGISTERED = True
            logger.info("墨舟转写临时文件回收监听器已就绪")
            return True
        except Exception as exc:
            logger.error("注册转写事件监听器异常: %s", exc)
            return False


__all__ = [
    "cleanup_temp_files",
    "is_matching_media_artifact",
    "register_handler",
    "transcription_finished",
]
