"""墨舟笔记 Markdown 截图时间标记提取器。"""
from __future__ import annotations

from app.utils.note_helper import time_markers


def extract_screenshot_timestamps(markdown: str) -> list[tuple[str, int]]:
    """提取正文中所有 `Screenshot-...` 占位标记及其对应的秒级时间戳（自动忽略围栏代码块）。"""
    return [(hit.group(0), total_sec) for hit, total_sec in time_markers(markdown, "Screenshot")]


__all__ = ["extract_screenshot_timestamps"]
