"""媒体下载质量档位枚举。"""
from __future__ import annotations

from enum import StrEnum


class DownloadQuality(StrEnum):
    fast = "fast"
    medium = "medium"
    slow = "slow"
