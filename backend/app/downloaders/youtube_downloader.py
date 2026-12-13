import os
import logging
from abc import ABC
from typing import Union, Optional, List

import requests
import yt_dlp

from app.downloaders.base import Downloader, DownloadQuality, YDL_RETRY_OPTS
from app.downloaders.youtube_subtitle import YouTubeSubtitleFetcher
from app.models.notes_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult
from app.services.proxy_config_manager import ProxyConfigManager
from app.utils.path_helper import get_data_dir
from app.utils.url_parser import extract_video_id

try:
    from app.utils.link_router import (
        canonicalize_url,
        extract_first_url,
        format_section_tag,
        ytdlp_download_ranges,
    )
    from app.utils.download_errors import classify_download_error, format_download_error
except ImportError:  # pragma: no cover - isolated stub tests
    def extract_first_url(text: str) -> str:
        return (text or "").strip()

    def canonicalize_url(url: str) -> str:
        return (url or "").strip()

    def format_section_tag(section: Optional[str]) -> str:
        return ""

    def ytdlp_download_ranges(section: Optional[str]):
        return None

    def classify_download_error(exc, url: str = "") -> dict:
        return {"code": "unknown", "message": str(exc), "hint": "", "action": "copy_error", "raw": str(exc)}

    def format_download_error(exc, url: str = "") -> str:
        return str(exc)

try:
    from app.services.task_recovery import is_temporary_failure
except ImportError:  # pragma: no cover - isolated stub tests
    def is_temporary_failure(exc: Exception) -> bool:
        return isinstance(exc, (TimeoutError, ConnectionError))

logger = logging.getLogger(__name__)

YT_ALT_PLAYER_CLIENTS = ["tv_simply", "web_embedded"]
_YT_FLAKY_MARKERS = (
    "this video is not available",
    "requested format is not available",
    "no video formats found",
    "page needs to be reloaded",
    "video unavailable",
    "http error 403",
    "403 forbidden",
    "not a bot",
    "sign in to confirm",
)


def _apply_proxy(ydl_opts: dict) -> dict:
    """YouTube 在国内需要代理。配置了全局代理就塞进 yt-dlp opts。"""
    proxy = ProxyConfigManager().get_proxy_url()
    if proxy:
        ydl_opts['proxy'] = proxy
        logger.info(f"yt-dlp 走代理: {proxy}")
    return ydl_opts


def _prepare_yt_url(video_url: str) -> str:
    extracted = extract_first_url(video_url) or (video_url or "").strip()
    return canonicalize_url(extracted)


def _is_youtube_flaky(exc: Exception, url: str = "") -> bool:
    diag = classify_download_error(exc, url)
    if diag.get("code") == "tool":
        return False
    lower = str(exc).lower()
    return any(marker in lower for marker in _YT_FLAKY_MARKERS)


def _probe_youtube_oembed(
    video_url: str,
    proxy: Optional[str] = None,
    timeout: float = 10.0,
) -> Optional[bool]:
    """通过 YouTube oEmbed 检测视频是否公开：True=公开，False=不可访问/私密，None=网络未知。"""
    video_id = extract_video_id(video_url, "youtube")
    if not video_id:
        return None
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    proxies = {"http": proxy, "https": proxy} if proxy else None
    try:
        resp = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": watch_url, "format": "json"},
            proxies=proxies,
            timeout=timeout,
        )
        if resp.status_code == 200:
            return True
        if resp.status_code in (400, 401, 403, 404):
            return False
        return None
    except requests.RequestException as exc:
        logger.warning("YouTube oEmbed 探测失败: %s", exc)
        return None


def _with_alt_clients(ydl_opts: dict) -> dict:
    retry_opts = dict(ydl_opts)
    ext_args = dict(retry_opts.get("extractor_args") or {})
    yt_args = dict(ext_args.get("youtube") or {})
    yt_args["player_client"] = list(YT_ALT_PLAYER_CLIENTS)
    ext_args["youtube"] = yt_args
    retry_opts["extractor_args"] = ext_args
    return retry_opts


def _raise_yt_error(exc: Exception, url: str) -> None:
    if isinstance(exc, FileNotFoundError):
        raise exc
    diag = classify_download_error(exc, url)
    formatted = format_download_error(exc, url)
    if diag.get("code") in ("network", "rate_limited") or is_temporary_failure(exc):
        raise ConnectionError(formatted) from exc
    raise ValueError(formatted) from exc


class YoutubeDownloader(Downloader, ABC):
    def __init__(self):
        super().__init__()

    def _extract_info_with_fallback(self, video_url: str, ydl_opts: dict, *, download: bool) -> dict:
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                return ydl.extract_info(video_url, download=download)
        except Exception as first_exc:
            if _is_youtube_flaky(first_exc, video_url):
                is_public = _probe_youtube_oembed(video_url, proxy=ydl_opts.get("proxy"))
                if is_public is True:
                    logger.info(
                        "YouTube 默认客户端解析受阻，但 oEmbed 确认视频公开，切换 %s 重试",
                        YT_ALT_PLAYER_CLIENTS,
                    )
                    retry_opts = _with_alt_clients(ydl_opts)
                    try:
                        with yt_dlp.YoutubeDL(retry_opts) as ydl:
                            return ydl.extract_info(video_url, download=download)
                    except Exception as retry_exc:
                        _raise_yt_error(retry_exc, video_url)
            _raise_yt_error(first_exc, video_url)
            raise  # unreachable

    def download(
        self,
        video_url: str,
        output_dir: Union[str, None] = None,
        quality: DownloadQuality = "fast",
        need_video: Optional[bool] = False,
        skip_download: bool = False,
        section: Optional[str] = None,
    ) -> AudioDownloadResult:
        clean_url = _prepare_yt_url(video_url)
        ranges = ytdlp_download_ranges(section)
        section_tag = format_section_tag(section)

        if output_dir is None:
            output_dir = get_data_dir()
        if not output_dir:
            output_dir = self.cache_data
        os.makedirs(output_dir, exist_ok=True)

        template = f"%(id)s_{section_tag}.%(ext)s" if section_tag else "%(id)s.%(ext)s"
        output_path = os.path.join(output_dir, template)

        ydl_opts = {
            **YDL_RETRY_OPTS,
            'format': 'bestaudio[ext=m4a]/bestaudio/best',
            'outtmpl': output_path,
            'noplaylist': True,
            'quiet': False,
        }

        if os.getenv('FFMPEG_BIN_PATH'):
            ydl_opts['ffmpeg_location'] = os.getenv('FFMPEG_BIN_PATH')
        if ranges is not None:
            ydl_opts['download_ranges'] = ranges

        if skip_download:
            ydl_opts['skip_download'] = True
            # 只取元信息时并不需要媒体流。yt-dlp 版本落后于 YouTube player 时，
            # nsig 解析失败会导致所有音视频格式被丢弃，此时格式选择会抛
            # "Requested format is not available"，把一个已经拿到字幕的任务带崩。
            ydl_opts['ignore_no_formats_error'] = True

        _apply_proxy(ydl_opts)
        info = self._extract_info_with_fallback(clean_url, ydl_opts, download=not skip_download)
        video_id = info.get("id")
        title = info.get("title")
        duration = info.get("duration", 0)
        cover_url = info.get("thumbnail")
        # skip_download 时 yt-dlp 返回 ext=None，默认值不会生效，避免拼出 "xxx.None"
        ext = info.get("ext") or "m4a"
        requested = info.get("requested_downloads") or []
        default_name = f"{video_id}_{section_tag}.{ext}" if section_tag else f"{video_id}.{ext}"
        audio_path = (
            requested[0].get("filepath")
            if requested and requested[0].get("filepath")
            else os.path.join(output_dir, default_name)
        )

        return AudioDownloadResult(
            file_path=audio_path,
            title=title,
            duration=duration,
            cover_url=cover_url,
            platform="youtube",
            video_id=video_id,
            raw_info={'tags': info.get('tags')},
            video_path=None,
        )

    def download_video(
        self,
        video_url: str,
        output_dir: Union[str, None] = None,
        section: Optional[str] = None,
    ) -> str:
        """
        下载视频，返回视频文件路径
        """
        clean_url = _prepare_yt_url(video_url)
        ranges = ytdlp_download_ranges(section)
        section_tag = format_section_tag(section)

        if output_dir is None:
            output_dir = get_data_dir()
        video_id = extract_video_id(clean_url, "youtube")
        cached_name = f"{video_id}_{section_tag}.mp4" if section_tag else f"{video_id}.mp4"
        video_path = os.path.join(output_dir, cached_name)
        if video_id and os.path.exists(video_path):
            return video_path
        os.makedirs(output_dir, exist_ok=True)
        template = f"%(id)s_{section_tag}.%(ext)s" if section_tag else "%(id)s.%(ext)s"
        output_path = os.path.join(output_dir, template)

        ydl_opts = {
            **YDL_RETRY_OPTS,
            'format': 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best',
            'outtmpl': output_path,
            'noplaylist': True,
            'quiet': False,
            'merge_output_format': 'mp4',  # 确保合并成 mp4
        }
        if os.getenv('FFMPEG_BIN_PATH'):
            ydl_opts['ffmpeg_location'] = os.getenv('FFMPEG_BIN_PATH')
        if ranges is not None:
            ydl_opts['download_ranges'] = ranges

        _apply_proxy(ydl_opts)
        info = self._extract_info_with_fallback(clean_url, ydl_opts, download=True)
        video_id = info.get("id")
        requested = info.get("requested_downloads") or []
        default_name = f"{video_id}_{section_tag}.mp4" if section_tag else f"{video_id}.mp4"
        video_path = (
            requested[0].get("filepath")
            if requested and requested[0].get("filepath")
            else os.path.join(output_dir, default_name)
        )

        if not os.path.exists(video_path):
            raise FileNotFoundError(f"视频文件未找到: {video_path}")

        return video_path

    def download_subtitles(
        self,
        video_url: str,
        output_dir: str = None,
        langs: List[str] = None,
    ) -> Optional[TranscriptResult]:
        """
        通过 YouTube InnerTube API 直接获取字幕（优先人工字幕，其次自动生成）。
        比 yt_dlp 方式更轻量，无需写临时文件到磁盘。
        """
        if langs is None:
            langs = ['zh-Hans', 'zh', 'zh-CN', 'zh-TW', 'en', 'en-US', 'ja']

        clean_url = _prepare_yt_url(video_url)
        video_id = extract_video_id(clean_url, "youtube")
        fetcher = YouTubeSubtitleFetcher()
        print(f"尝试获取字幕，video_id={video_id}, langs={langs}")
        return fetcher.fetch_subtitles(video_id, langs)
