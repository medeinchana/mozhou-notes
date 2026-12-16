"""音视频下载与本地媒体元数据模型。"""

from dataclasses import dataclass
from typing import Any


@dataclass
class AudioDownloadResult:
    """统一描述下载/缓存后的音频、可选视频及平台原始元信息。"""

    file_path: str
    title: str
    duration: float
    cover_url: str | None
    platform: str
    video_id: str
    raw_info: dict[str, Any]
    video_path: str | None = None
