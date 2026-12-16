"""墨舟笔记多平台媒体下载器抽象基类与共享传输参数配置。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from os import getenv

import requests
from requests.adapters import HTTPAdapter

from app.enmus.note_enums import DownloadQuality
from app.models.notes_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult

QUALITY_MAP: dict[str, str] = {
    "fast": "32",
    "medium": "64",
    "slow": "128",
}

# yt-dlp Python API 默认不套用 CLI 的 retries=10，不显式传入时任何单次连接抖动都会立即失败；
# 同时开启分片并发与 10 MiB 分块，显著改善 B 站 / YouTube DASH 流吞吐。
YDL_RETRY_OPTS: dict[str, int] = {
    "retries": 3,
    "fragment_retries": 3,
    "socket_timeout": 30,
    "concurrent_fragment_downloads": max(2, int(getenv("YDL_CONCURRENT_FRAGMENTS", "4"))),
    "http_chunk_size": max(1024 * 1024, int(getenv("YDL_HTTP_CHUNK_SIZE", str(10 * 1024 * 1024)))),
}


def build_http_session(
    *,
    pool_connections: int = 4,
    pool_maxsize: int = 8,
    headers: dict[str, str] | None = None,
    proxy_url: str | None = None,
) -> requests.Session:
    """构造启用了 HTTP Keep-Alive 连接池的 `requests.Session`。"""
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=pool_connections, pool_maxsize=pool_maxsize)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    if headers:
        session.headers.update(headers)
    if proxy_url:
        session.proxies.update({"http": proxy_url, "https": proxy_url})
    return session


class Downloader(ABC):
    """媒体与字幕下载器统一抽象接口。"""

    def __init__(self) -> None:
        self.quality: str | None = QUALITY_MAP.get("fast")
        self.cache_data: str | None = getenv("DATA_DIR")

    @abstractmethod
    def download(
        self,
        video_url: str,
        output_dir: str | None = None,
        quality: DownloadQuality = "fast",
        need_video: bool | None = False,
        skip_download: bool = False,
        section: str | None = None,
    ) -> AudioDownloadResult:
        """抓取平台音频（或仅探测元信息）并返回标准化 `AudioDownloadResult`。"""
        raise NotImplementedError

    def download_video(
        self,
        video_url: str,
        output_dir: str | None = None,
        section: str | None = None,
    ) -> str:
        """按需抓取完整或区间裁剪后的视频文件并返回本地路径。"""
        raise NotImplementedError

    def download_subtitles(
        self,
        video_url: str,
        output_dir: str | None = None,
        langs: list[str] | None = None,
    ) -> TranscriptResult | None:
        """尝试拉取平台原生人工或 AI 字幕；平台不支持或无字幕时返回 `None`。"""
        return None


__all__ = [
    "Downloader",
    "DownloadQuality",
    "QUALITY_MAP",
    "YDL_RETRY_OPTS",
    "build_http_session",
]
