"""墨舟笔记 B 站音视频与字幕下载器（8 MiB Range 分块 + 动态登录态注入 + 双通道字幕）。"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from http.cookies import SimpleCookie
from typing import Any

import yt_dlp
from requests.cookies import create_cookie

from app.downloaders.base import Downloader, DownloadQuality, QUALITY_MAP, YDL_RETRY_OPTS
from app.downloaders.bilibili_dm_patch import apply_bilibili_dm_img_patch
from app.downloaders.bilibili_subtitle import BilibiliSubtitleFetcher
from app.models.notes_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services.cookie_manager import CookieConfigManager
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

# B 站部分镜像节点要求首个请求即携带 Range 头（8 MiB 分块可稳定触发 Range 请求）
BILI_HTTP_CHUNK_SIZE = 8 * 1024 * 1024

_BILI_HEADERS = {"Referer": "https://www.bilibili.com"}
_AUDIO_SELECTORS: dict[str, str] = {
    "fast": "bestaudio[abr<=80]/bestaudio[ext=m4a]/bestaudio/best",
    "medium": "bestaudio[abr<=140]/bestaudio[ext=m4a]/bestaudio/best",
    "slow": "bestaudio[ext=m4a]/bestaudio/best",
}
_DEFAULT_SUBTITLE_LANGS = ["zh-Hans", "zh", "zh-CN", "ai-zh", "en", "en-US"]
_SRT_BLOCK_RE = re.compile(
    r"\d+\s*\n(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*\n(.*?)(?=\n\s*\n|\n\d+\s*\n|\Z)",
    re.DOTALL,
)

# 导入时确保 yt-dlp 的 B 站 playurl WBI 风控参数补丁已就绪
apply_bilibili_dm_img_patch()


def _normalize_bili_target(raw_url: str) -> str:
    candidate = extract_first_url(raw_url) or (raw_url or "").strip()
    return canonicalize_url(candidate)


def _escalate_bili_error(exc: Exception, url: str) -> None:
    if isinstance(exc, FileNotFoundError):
        raise exc
    diagnosis = classify_download_error(exc, url)
    readable = format_download_error(exc, url)
    if diagnosis.get("code") in ("network", "rate_limited") or is_temporary_failure(exc):
        raise ConnectionError(readable) from exc
    raise ValueError(readable) from exc


def _resolve_output_folder(explicit_dir: str | None, fallback_dir: str | None) -> str:
    folder = explicit_dir if explicit_dir is not None else get_data_dir()
    if not folder:
        folder = fallback_dir or get_data_dir()
    os.makedirs(folder, exist_ok=True)
    return folder


def _attach_optional_runtime_opts(
    opts: dict[str, Any],
    *,
    ranges: Any = None,
    skip_download: bool = False,
) -> dict[str, Any]:
    ffmpeg_hint = os.getenv("FFMPEG_BIN_PATH")
    if ffmpeg_hint:
        opts["ffmpeg_location"] = ffmpeg_hint
    if ranges is not None:
        opts["download_ranges"] = ranges
    if skip_download:
        opts["skip_download"] = True
        opts["ignore_no_formats_error"] = True
    return opts


def _resolve_extracted_path(
    info: dict[str, Any],
    output_dir: str,
    *,
    section_tag: str,
    fallback_ext: str,
) -> str:
    downloads = info.get("requested_downloads") or []
    if downloads and downloads[0].get("filepath"):
        return str(downloads[0]["filepath"])
    vid = info.get("id")
    stem = f"{vid}_{section_tag}" if section_tag else str(vid)
    return os.path.join(output_dir, f"{stem}.{fallback_ext}")


def _srt_timestamp_to_sec(clock: str) -> float:
    hrs, mins, secs = clock.replace(",", ".").split(":")
    return float(hrs) * 3600.0 + float(mins) * 60.0 + float(secs)


class BilibiliDownloader(Downloader):
    """墨舟 B 站音视频与双路字幕下载实现。"""

    def __init__(self) -> None:
        super().__init__()
        self._cookie_mgr = CookieConfigManager()

    def _apply_login(self, ydl: Any) -> None:
        """按每次请求即时读取最新的可选 B 站 Cookie，注入当前 `YoutubeDL` 会话。"""
        mgr = getattr(self, "_cookie_mgr", None) or CookieConfigManager()
        raw_cookie = mgr.get("bilibili")
        if not raw_cookie:
            return
        parsed = SimpleCookie()
        for pair in raw_cookie.split(";"):
            stripped = pair.strip()
            if stripped:
                parsed.load(stripped)
        for key, morsel in parsed.items():
            ydl.cookiejar.set_cookie(
                create_cookie(
                    key,
                    morsel.value,
                    domain=".bilibili.com",
                    path="/",
                    secure=True,
                )
            )

    def download(
        self,
        video_url: str,
        output_dir: str | None = None,
        quality: DownloadQuality = "fast",
        need_video: bool | None = False,
        skip_download: bool = False,
        section: str | None = None,
    ) -> AudioDownloadResult:
        _ = need_video
        clean_url = _normalize_bili_target(video_url)
        ranges = ytdlp_download_ranges(section)
        section_tag = format_section_tag(section)
        target_dir = _resolve_output_folder(output_dir, getattr(self, "cache_data", None))

        name_tpl = f"%(id)s_{section_tag}.%(ext)s" if section_tag else "%(id)s.%(ext)s"
        tier = str(getattr(quality, "value", quality))
        ydl_opts = {
            **YDL_RETRY_OPTS,
            "http_chunk_size": BILI_HTTP_CHUNK_SIZE,
            "format": _AUDIO_SELECTORS.get(tier, _AUDIO_SELECTORS["medium"]),
            "outtmpl": os.path.join(target_dir, name_tpl),
            "http_headers": dict(_BILI_HEADERS),
            "noplaylist": True,
            "quiet": False,
        }
        _attach_optional_runtime_opts(ydl_opts, ranges=ranges, skip_download=skip_download)

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                self._apply_login(ydl)
                info = ydl.extract_info(clean_url, download=not skip_download)
                ext = info.get("ext") or "m4a"
                audio_file = _resolve_extracted_path(
                    info,
                    target_dir,
                    section_tag=section_tag,
                    fallback_ext=ext,
                )
        except Exception as exc:
            _escalate_bili_error(exc, clean_url)
            raise  # unreachable

        return AudioDownloadResult(
            file_path=audio_file,
            title=info.get("title"),
            duration=info.get("duration", 0),
            cover_url=info.get("thumbnail"),
            platform="bilibili",
            video_id=info.get("id"),
            raw_info=info,
            video_path=None,
        )

    def download_video(
        self,
        video_url: str,
        output_dir: str | None = None,
        section: str | None = None,
        high_detail: bool = False,
    ) -> str:
        """下载 B 站视频流（截图默认限高 720p，精细视觉识别支持 1080p 或自定义 `VIDEO_MAX_HEIGHT`）。"""
        clean_url = _normalize_bili_target(video_url)
        ranges = ytdlp_download_ranges(section)
        section_tag = format_section_tag(section)
        target_dir = _resolve_output_folder(output_dir, getattr(self, "cache_data", None))

        name_tpl = f"%(id)s_{section_tag}.%(ext)s" if section_tag else "%(id)s.%(ext)s"
        height_cap = int(os.getenv("VIDEO_MAX_HEIGHT", "1080" if high_detail else "720"))
        video_selector = (
            f"bv*[height<={height_cap}][ext=mp4]+ba[ext=m4a]/"
            f"b[height<={height_cap}][ext=mp4]/"
            f"best[height<={height_cap}]/best"
        )
        ydl_opts = {
            **YDL_RETRY_OPTS,
            "http_chunk_size": BILI_HTTP_CHUNK_SIZE,
            "format": video_selector,
            "outtmpl": os.path.join(target_dir, name_tpl),
            "http_headers": dict(_BILI_HEADERS),
            "noplaylist": True,
            "quiet": False,
            "merge_output_format": "mp4",
        }
        _attach_optional_runtime_opts(ydl_opts, ranges=ranges)

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                self._apply_login(ydl)
                info = ydl.extract_info(clean_url, download=True)
                video_file = _resolve_extracted_path(
                    info,
                    target_dir,
                    section_tag=section_tag,
                    fallback_ext="mp4",
                )
        except Exception as exc:
            _escalate_bili_error(exc, clean_url)
            raise  # unreachable

        if not os.path.exists(video_file):
            raise FileNotFoundError(f"视频文件未找到: {video_file}")
        return video_file

    def delete_video(self, video_path: str) -> str:
        if os.path.exists(video_path):
            os.remove(video_path)
            return f"视频文件已删除: {video_path}"
        return f"视频文件未找到: {video_path}"

    def download_subtitles(
        self,
        video_url: str,
        output_dir: str | None = None,
        langs: list[str] | None = None,
    ) -> TranscriptResult | None:
        """优先通过官方 Player API 直连拉取字幕，失败时在独立临时目录内回退 `yt-dlp`。"""
        clean_url = _normalize_bili_target(video_url)
        try:
            direct = BilibiliSubtitleFetcher().fetch_subtitles(clean_url)
            if direct and direct.segments:
                return direct
        except Exception as exc:
            logger.warning("B 站 Player API 字幕直连异常，回退 yt-dlp 通道: %s", exc)

        target_dir = _resolve_output_folder(output_dir, getattr(self, "cache_data", None))
        preferred_langs = list(langs) if langs is not None else list(_DEFAULT_SUBTITLE_LANGS)

        with tempfile.TemporaryDirectory(dir=target_dir, prefix="bili-sub-") as scratch_dir:
            return self._download_fallback_subtitles(clean_url, scratch_dir, preferred_langs)

    def _download_fallback_subtitles(
        self,
        clean_url: str,
        output_dir: str,
        langs: list[str],
    ) -> TranscriptResult | None:
        vid = extract_video_id(clean_url, "bilibili")
        ydl_opts = {
            **YDL_RETRY_OPTS,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": langs,
            "subtitlesformat": "srt/json3/best",
            "skip_download": True,
            "noplaylist": True,
            "outtmpl": os.path.join(output_dir, f"{vid}.%(ext)s"),
            "http_headers": dict(_BILI_HEADERS),
            "quiet": True,
        }

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                self._apply_login(ydl)
                info = ydl.extract_info(clean_url, download=True)

            sub_map = info.get("requested_subtitles") or {}
            if not sub_map:
                return None

            chosen_lang: str | None = next((lang for lang in langs if lang in sub_map), None)
            if chosen_lang is None:
                chosen_lang = next((lang for lang in sub_map if lang != "danmaku"), None)
            if chosen_lang is None:
                return None

            sub_entry = sub_map[chosen_lang]
            inline_data = sub_entry.get("data")
            if inline_data:
                return self._parse_srt_content(str(inline_data), chosen_lang)

            ext = sub_entry.get("ext") or "srt"
            sub_path = os.path.join(output_dir, f"{vid}.{chosen_lang}.{ext}")
            if not os.path.exists(sub_path):
                return None

            if ext == "json3":
                return self._parse_json3_subtitle(sub_path, chosen_lang)
            with open(sub_path, encoding="utf-8") as fp:
                return self._parse_srt_content(fp.read(), chosen_lang)
        except Exception as exc:
            logger.warning("yt-dlp 回退通道获取 B 站字幕失败: %s", exc)
            return None

    def _parse_srt_content(self, srt_content: str, language: str) -> TranscriptResult | None:
        try:
            segments = [
                TranscriptSegment(
                    start=_srt_timestamp_to_sec(start_raw),
                    end=_srt_timestamp_to_sec(end_raw),
                    text=cleaned,
                )
                for start_raw, end_raw, raw_body in _SRT_BLOCK_RE.findall(srt_content or "")
                if (cleaned := raw_body.strip())
            ]
            if not segments:
                return None
            return TranscriptResult(
                language=language,
                full_text=" ".join(seg.text for seg in segments),
                segments=segments,
                raw={"source": "bilibili_subtitle", "format": "srt"},
            )
        except Exception as exc:
            logger.warning("解析 B 站 SRT 字幕失败: %s", exc)
            return None

    def _parse_json3_subtitle(self, subtitle_file: str, language: str) -> TranscriptResult | None:
        try:
            with open(subtitle_file, encoding="utf-8") as fp:
                payload = json.load(fp)

            segments: list[TranscriptSegment] = []
            for event in payload.get("events") or []:
                pieces = event.get("segs") or []
                text = "".join(part.get("utf8", "") for part in pieces).strip()
                if not text:
                    continue
                start_sec = float(event.get("tStartMs", 0)) / 1000.0
                dur_sec = float(event.get("dDurationMs", 0)) / 1000.0
                segments.append(TranscriptSegment(start=start_sec, end=start_sec + dur_sec, text=text))

            if not segments:
                return None
            return TranscriptResult(
                language=language,
                full_text=" ".join(seg.text for seg in segments),
                segments=segments,
                raw={"source": "bilibili_subtitle", "format": "json3"},
            )
        except Exception as exc:
            logger.warning("解析 B 站 json3 字幕失败: %s", exc)
            return None


__all__ = ["BILI_HTTP_CHUNK_SIZE", "BilibiliDownloader", "QUALITY_MAP"]
