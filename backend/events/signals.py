"""墨舟笔记进程内领域事件定义。"""
from __future__ import annotations

from blinker import Namespace

_MOZHOU_EVENTS = Namespace()

# 转写完成后触发临时音轨清理，载荷兼容 {"file_path": "..."}
transcription_finished = _MOZHOU_EVENTS.signal("mozhou.transcription.finished")

__all__ = ["transcription_finished"]
