"""支持平台与媒体下载器实例映射表。"""
from __future__ import annotations

from app.downloaders.base import Downloader
from app.downloaders.bilibili_downloader import BilibiliDownloader
from app.downloaders.douyin_downloader import DouyinDownloader
from app.downloaders.kuaishou_downloader import KuaiShouDownloader
from app.downloaders.local_downloader import LocalDownloader
from app.downloaders.universal_downloader import UniversalDownloader
from app.downloaders.youtube_downloader import YoutubeDownloader

_universal_downloader = UniversalDownloader()

SUPPORT_PLATFORM_MAP: dict[str, Downloader] = {
    "bilibili": BilibiliDownloader(),
    "douyin": DouyinDownloader(),
    "youtube": YoutubeDownloader(),
    "kuaishou": KuaiShouDownloader(),
    "xiaohongshu": _universal_downloader,
    "wechat": _universal_downloader,
    "x": _universal_downloader,
    "tiktok": _universal_downloader,
    "hls": _universal_downloader,
    "direct": _universal_downloader,
    "generic": _universal_downloader,
    "local": LocalDownloader(),
}
