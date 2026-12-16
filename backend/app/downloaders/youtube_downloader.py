"""墨舟笔记 YouTube 音视频与字幕下载器（支持仅元数据安全提取与 oEmbed 公开性回退重试）。"""
from __future__ import annotations

import logging
import os
from typing import Any

import requests
from requests.adapters import HTTPAdapter
import yt_dlp

from app.downloaders.base import Downloader, DownloadQuality, YDL_RETRY_OPTS
from app.downloaders.youtube_subtitle import YouTubeSubtitleFetcher
from app.models.notes_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult
from app.services.proxy_config_manager import ProxyConfigManager
from app.utils.path_helper import get_data_dir
from app.utils.url_parser import extract_video_id

try:
    from app.utils.download_errors import classify_download_error, format_download_error
    from app.utils.link_router import (
        canonicalize_url,
        extract_first_url,
        format_section_tag,
        ytdlp_download_ranges,
    )
except ImportError:  # pragma: no cover - 兼容隔离单测桩环境
    def extract_first_url(text: str) -> str:
        return (text or "").strip()

    def canonicalize_url(url: str) -> str:
        return (url or "").strip()

    def format_section_tag(section: str | None) -> str:
        return ""

    def ytdlp_download_ranges(section: str | None) -> Any:
        return None

    def classify_download_error(exc: Exception, url: str = "") -> dict[str, str]:
        msg = str(exc)
        return {"code": "unknown", "message": msg, "hint": "", "action": "copy_error", "raw": msg}

    def format_download_error(exc: Exception, url: str = "") -> str:
        return str(exc)

try:
    from app.services.task_recovery import is_temporary_failure
except ImportError:  # pragma: no cover - 兼容隔离单测桩环境
    def is_temporary_failure(exc: Exception) -> bool:
        return isinstance(exc, (TimeoutError, ConnectionError))

logger = logging.getLogger(__name__)

YT_ALT_PLAYER_CLIENTS = ["tv_simply", "web_embedded"]
_DEFAULT_YT_LANGS = ["zh-Hans", "zh", "zh-CN", "zh-TW", "en", "en-US", "ja"]
_OEMBED_ENDPOINT = "https://www.youtube.com/oembed"
_ORIG_REQUESTS_GET = requests.get

_TRANSIENT_CLIENT_MARKERS = (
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


def _create_probe_session() -> requests.Session:
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=2, pool_maxsize=4)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


_PROBE_SESSION = _create_probe_session()


def _normalize_yt_target(raw_url: str) -> str:
    candidate = extract_first_url(raw_url) or (raw_url or "").strip()
    return canonicalize_url(candidate)


def _inject_global_proxy(opts: dict[str, Any]) -> dict[str, Any]:
    proxy_url = ProxyConfigManager().get_proxy_url()
    if proxy_url:
        opts["proxy"] = proxy_url
        logger.info("YouTube yt-dlp 已挂载代理: %s", proxy_url)
    return opts


def _resolve_output_folder(explicit_dir: str | None, fallback_dir: str | None) -> str:
    folder = explicit_dir if explicit_dir is not None else get_data_dir()
    if not folder:
        folder = fallback_dir or get_data_dir()
    os.makedirs(folder, exist_ok=True)
    return folder


def _should_probe_alternate_client(exc: Exception, url: str = "") -> bool:
    if classify_download_error(exc, url).get("code") == "tool":
        return False
    detail = str(exc).lower()
    return any(token in detail for token in _TRANSIENT_CLIENT_MARKERS)


def _probe_youtube_oembed(
    video_url: str,
    proxy: str | None = None,
    timeout: float = 10.0,
) -> bool | None:
    """利用轻量 oEmbed 端点核实视频是否公开可访问（True=公开，False=不可见，None=探测异常）。"""
    vid = extract_video_id(video_url, "youtube")
    if not vid:
        return None
    params = {"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"}
    proxies = {"http": proxy, "https": proxy} if proxy else None
    try:
        getter = requests.get if requests.get is not _ORIG_REQUESTS_GET else _PROBE_SESSION.get
        resp = getter(_OEMBED_ENDPOINT, params=params, proxies=proxies, timeout=timeout)
        if resp.status_code == 200:
            return True
        if resp.status_code in (400, 401, 403, 404):
            return False
        return None
    except requests.RequestException as exc:
        logger.warning("YouTube oEmbed 公开性探测异常: %s", exc)
        return None


def _clone_opts_with_alt_clients(base_opts: dict[str, Any]) -> dict[str, Any]:
    cloned = dict(base_opts)
    extractor_args = dict(cloned.get("extractor_args") or {})
    yt_cfg = dict(extractor_args.get("youtube") or {})
    yt_cfg["player_client"] = list(YT_ALT_PLAYER_CLIENTS)
    extractor_args["youtube"] = yt_cfg
    cloned["extractor_args"] = extractor_args
    return cloned


def _escalate_yt_error(exc: Exception, url: str) -> None:
    if isinstance(exc, FileNotFoundError):
        raise exc
    diagnosis = classify_download_error(exc, url)
    readable = format_download_error(exc, url)
    if diagnosis.get("code") in ("network", "rate_limited") or is_temporary_failure(exc):
        raise ConnectionError(readable) from exc
    raise ValueError(readable) from exc


class YoutubeDownloader(Downloader):
    """墨舟 YouTube 音视频与 InnerTube 字幕下载器。"""

    def __init__(self) -> None:
        super().__init__()

    def _run_ydl_extract(self, clean_url: str, ydl_opts: dict[str, Any], *, download: bool) -> dict[str, Any]:
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                return ydl.extract_info(clean_url, download=download)
        except Exception as primary_exc:
            if _should_probe_alternate_client(primary_exc, clean_url):
                if _probe_youtube_oembed(clean_url, proxy=ydl_opts.get("proxy")) is True:
                    logger.info("YouTube 默认客户端受阻但 oEmbed 确认视频公开，切换备用客户端 %s 重试", YT_ALT_PLAYER_CLIENTS)
                    fallback_opts = _clone_opts_with_alt_clients(ydl_opts)
                    try:
                        with yt_dlp.YoutubeDL(fallback_opts) as ydl:
                            return ydl.extract_info(clean_url, download=download)
                    except Exception as fallback_exc:
                        _escalate_yt_error(fallback_exc, clean_url)
            _escalate_yt_error(primary_exc, clean_url)
            raise  # unreachable

    def download(
        self,
        video_url: str,
        output_dir: str | None = None,
        quality: DownloadQuality = "fast",
        need_video: bool | None = False,
        skip_download: bool = False,
        section: str | None = None,
    ) -> AudioDownloadResult:
        _ = (quality, need_video)
        clean_url = _normalize_yt_target(video_url)
        ranges = ytdlp_download_ranges(section)
        section_tag = format_section_tag(section)
        target_dir = _resolve_output_folder(output_dir, getattr(self, "cache_data", None))

        name_tpl = f"%(id)s_{section_tag}.%(ext)s" if section_tag else "%(id)s.%(ext)s"
        ydl_opts = {
            **YDL_RETRY_OPTS,
            "format": "bestaudio[ext=m4a]/bestaudio/best",
            "outtmpl": os.path.join(target_dir, name_tpl),
            "noplaylist": True,
            "quiet": False,
        }
        ffmpeg_hint = os.getenv("FFMPEG_BIN_PATH")
        if ffmpeg_hint:
            ydl_opts["ffmpeg_location"] = ffmpeg_hint
        if ranges is not None:
            ydl_opts["download_ranges"] = ranges
        if skip_download:
            ydl_opts["skip_download"] = True
            # 仅抓取标题/时长等元信息时，忽略 nsig 落后导致的无可用音视频格式错误
            ydl_opts["ignore_no_formats_error"] = True

        _inject_global_proxy(ydl_opts)
        info = self._run_ydl_extract(clean_url, ydl_opts, download=not skip_download)

        vid = info.get("id")
        # skip_download 模式下 yt-dlp 可能返回 ext=None，显式兜底 m4a 防止拼出 "xxx.None"
        ext = info.get("ext") or "m4a"
        downloads = info.get("requested_downloads") or []
        fallback_name = f"{vid}_{section_tag}.{ext}" if section_tag else f"{vid}.{ext}"
        audio_file = (
            str(downloads[0]["filepath"])
            if downloads and downloads[0].get("filepath")
            else os.path.join(target_dir, fallback_name)
        )

        return AudioDownloadResult(
            file_path=audio_file,
            title=info.get("title"),
            duration=info.get("duration", 0),
            cover_url=info.get("thumbnail"),
            platform="youtube",
            video_id=vid,
            raw_info={"tags": info.get("tags")},
            video_path=None,
        )

    def download_video(
        self,
        video_url: str,
        output_dir: str | None = None,
        section: str | None = None,
    ) -> str:
        clean_url = _normalize_yt_target(video_url)
        ranges = ytdlp_download_ranges(section)
        section_tag = format_section_tag(section)
        base_dir = output_dir if output_dir is not None else get_data_dir()

        pre_vid = extract_video_id(clean_url, "youtube")
        expected_name = f"{pre_vid}_{section_tag}.mp4" if section_tag else f"{pre_vid}.mp4"
        cached_path = os.path.join(base_dir, expected_name)
        if pre_vid and os.path.exists(cached_path):
            return cached_path

        os.makedirs(base_dir, exist_ok=True)
        name_tpl = f"%(id)s_{section_tag}.%(ext)s" if section_tag else "%(id)s.%(ext)s"
        ydl_opts = {
            **YDL_RETRY_OPTS,
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "outtmpl": os.path.join(base_dir, name_tpl),
            "noplaylist": True,
            "quiet": False,
            "merge_output_format": "mp4",
        }
        ffmpeg_hint = os.getenv("FFMPEG_BIN_PATH")
        if ffmpeg_hint:
            ydl_opts["ffmpeg_location"] = ffmpeg_hint
        if ranges is not None:
            ydl_opts["download_ranges"] = ranges

        _inject_global_proxy(ydl_opts)
        info = self._run_ydl_extract(clean_url, ydl_opts, download=True)

        vid = info.get("id")
        downloads = info.get("requested_downloads") or []
        fallback_name = f"{vid}_{section_tag}.mp4" if section_tag else f"{vid}.mp4"
        video_file = (
            str(downloads[0]["filepath"])
            if downloads and downloads[0].get("filepath")
            else os.path.join(base_dir, fallback_name)
        )
        if not os.path.exists(video_file):
            raise FileNotFoundError(f"视频文件未找到: {video_file}")
        return video_file

    def download_subtitles(
        self,
        video_url: str,
        output_dir: str | None = None,
        langs: list[str] | None = None,
    ) -> TranscriptResult | None:
        _ = output_dir
        preferred = list(langs) if langs is not None else list(_DEFAULT_YT_LANGS)
        clean_url = _normalize_yt_target(video_url)
        vid = extract_video_id(clean_url, "youtube")
        logger.info("尝试通过 InnerTube 拉取 YouTube 字幕: video_id=%s", vid)
        return YouTubeSubtitleFetcher().fetch_subtitles(vid, preferred)


__all__ = ["YT_ALT_PLAYER_CLIENTS", "YoutubeDownloader"]
