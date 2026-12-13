import os
import json
import logging
import tempfile
from abc import ABC
from http.cookies import SimpleCookie
from typing import Union, Optional, List

import yt_dlp
from requests.cookies import create_cookie

from app.downloaders.base import Downloader, DownloadQuality, QUALITY_MAP, YDL_RETRY_OPTS
from app.downloaders.bilibili_dm_patch import apply_bilibili_dm_img_patch
from app.downloaders.bilibili_subtitle import BilibiliSubtitleFetcher
from app.models.notes_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.utils.path_helper import get_data_dir
from app.utils.url_parser import extract_video_id
from app.services.cookie_manager import CookieConfigManager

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

# 部分 B 站 CDN 要求媒体请求带 Range（yt-dlp #17847），使用 8 MiB 分块确保首请求即带 Range。
BILI_HTTP_CHUNK_SIZE = 8 * 1024 * 1024  # 8388608

# Inject the dm_img_* / web_location risk-control params Bilibili's wbi/playurl
# gateway now requires; without them the API path returns HTTP 412. See
# app/downloaders/bilibili_dm_patch.py for details.
apply_bilibili_dm_img_patch()


def _prepare_bili_url(video_url: str) -> str:
    extracted = extract_first_url(video_url) or (video_url or "").strip()
    return canonicalize_url(extracted)


def _raise_bili_error(exc: Exception, url: str) -> None:
    if isinstance(exc, FileNotFoundError):
        raise exc
    diag = classify_download_error(exc, url)
    formatted = format_download_error(exc, url)
    if diag.get("code") in ("network", "rate_limited") or is_temporary_failure(exc):
        raise ConnectionError(formatted) from exc
    raise ValueError(formatted) from exc


class BilibiliDownloader(Downloader, ABC):
    def __init__(self):
        super().__init__()
        self._cookie_mgr = CookieConfigManager()

    def _apply_login(self, ydl):
        """下载器会被复用，每次请求只在当前会话中使用最新的可选登录信息。"""
        cookie = self._cookie_mgr.get("bilibili")
        if not cookie:
            return
        jar = SimpleCookie()
        for field in cookie.split(";"):
            jar.load(field.strip())
        for name, morsel in jar.items():
            ydl.cookiejar.set_cookie(create_cookie(
                name, morsel.value, domain=".bilibili.com", path="/", secure=True,
            ))

    def download(
        self,
        video_url: str,
        output_dir: Union[str, None] = None,
        quality: DownloadQuality = "fast",
        need_video: Optional[bool] = False,
        skip_download: bool = False,
        section: Optional[str] = None,
    ) -> AudioDownloadResult:
        clean_url = _prepare_bili_url(video_url)
        ranges = ytdlp_download_ranges(section)
        section_tag = format_section_tag(section)

        if output_dir is None:
            output_dir = get_data_dir()
        if not output_dir:
            output_dir = self.cache_data
        os.makedirs(output_dir, exist_ok=True)

        template = f"%(id)s_{section_tag}.%(ext)s" if section_tag else "%(id)s.%(ext)s"
        output_path = os.path.join(output_dir, template)

        quality_value = str(getattr(quality, "value", quality))
        format_map = {
            # B 站音频码率档位：64k 左右 / 128k 左右 / 最佳
            "fast": "bestaudio[abr<=80]/bestaudio[ext=m4a]/bestaudio/best",
            "medium": "bestaudio[abr<=140]/bestaudio[ext=m4a]/bestaudio/best",
            "slow": "bestaudio[ext=m4a]/bestaudio/best",
        }
        ydl_opts = {
            **YDL_RETRY_OPTS,
            'http_chunk_size': BILI_HTTP_CHUNK_SIZE,
            'format': format_map.get(quality_value, format_map["medium"]),
            'outtmpl': output_path,
            'http_headers': {'Referer': 'https://www.bilibili.com'},
            'noplaylist': True,
            'quiet': False,
        }
        if os.getenv('FFMPEG_BIN_PATH'):
            ydl_opts['ffmpeg_location'] = os.getenv('FFMPEG_BIN_PATH')
        if ranges is not None:
            ydl_opts['download_ranges'] = ranges
        if skip_download:
            ydl_opts['skip_download'] = True
            ydl_opts['ignore_no_formats_error'] = True

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                self._apply_login(ydl)
                info = ydl.extract_info(clean_url, download=not skip_download)
                video_id = info.get("id")
                title = info.get("title")
                duration = info.get("duration", 0)
                cover_url = info.get("thumbnail")
                requested = info.get("requested_downloads") or []
                default_name = (
                    f"{video_id}_{section_tag}.{info.get('ext') or 'm4a'}"
                    if section_tag
                    else f"{video_id}.{info.get('ext') or 'm4a'}"
                )
                audio_path = (
                    requested[0].get("filepath")
                    if requested and requested[0].get("filepath")
                    else os.path.join(output_dir, default_name)
                )
        except Exception as exc:
            _raise_bili_error(exc, clean_url)

        return AudioDownloadResult(
            file_path=audio_path,
            title=title,
            duration=duration,
            cover_url=cover_url,
            platform="bilibili",
            video_id=video_id,
            raw_info=info,
            video_path=None  # ❗音频下载不包含视频路径
        )

    def download_video(
        self,
        video_url: str,
        output_dir: Union[str, None] = None,
        section: Optional[str] = None,
        high_detail: bool = False,
    ) -> str:
        """
        下载视频，返回视频文件路径
        """
        clean_url = _prepare_bili_url(video_url)
        ranges = ytdlp_download_ranges(section)
        section_tag = format_section_tag(section)

        if output_dir is None:
            output_dir = get_data_dir()
        os.makedirs(output_dir, exist_ok=True)
        print("video_url", clean_url)
        # Let yt-dlp resolve the exact part ID before reusing an existing file.

        template = f"%(id)s_{section_tag}.%(ext)s" if section_tag else "%(id)s.%(ext)s"
        output_path = os.path.join(output_dir, template)

        max_height = int(os.getenv("VIDEO_MAX_HEIGHT", "1080" if high_detail else "720"))
        ydl_opts = {
            **YDL_RETRY_OPTS,
            'http_chunk_size': BILI_HTTP_CHUNK_SIZE,
            'format': (
                f'bv*[height<={max_height}][ext=mp4]+ba[ext=m4a]/'
                f'b[height<={max_height}][ext=mp4]/'
                f'best[height<={max_height}]/best'
            ),
            'outtmpl': output_path,
            'http_headers': {'Referer': 'https://www.bilibili.com'},
            'noplaylist': True,
            'quiet': False,
            'merge_output_format': 'mp4',  # 确保合并成 mp4
        }
        if os.getenv('FFMPEG_BIN_PATH'):
            ydl_opts['ffmpeg_location'] = os.getenv('FFMPEG_BIN_PATH')
        if ranges is not None:
            ydl_opts['download_ranges'] = ranges

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                self._apply_login(ydl)
                info = ydl.extract_info(clean_url, download=True)
                video_id = info.get("id")
                requested = info.get("requested_downloads") or []
                default_name = f"{video_id}_{section_tag}.mp4" if section_tag else f"{video_id}.mp4"
                video_path = (
                    requested[0].get("filepath")
                    if requested and requested[0].get("filepath")
                    else os.path.join(output_dir, default_name)
                )
        except Exception as exc:
            _raise_bili_error(exc, clean_url)

        if not os.path.exists(video_path):
            raise FileNotFoundError(f"视频文件未找到: {video_path}")

        return video_path

    def delete_video(self, video_path: str) -> str:
        """
        删除视频文件
        """
        if os.path.exists(video_path):
            os.remove(video_path)
            return f"视频文件已删除: {video_path}"
        else:
            return f"视频文件未找到: {video_path}"

    def download_subtitles(
        self,
        video_url: str,
        output_dir: str = None,
        langs: List[str] = None,
    ) -> Optional[TranscriptResult]:
        """
        尝试获取B站视频字幕

        :param video_url: 视频链接
        :param output_dir: 输出路径
        :param langs: 优先语言列表
        :return: TranscriptResult 或 None
        """
        clean_url = _prepare_bili_url(video_url)
        # 1) 优先走 B 站官方 player API（直拉，无需下视频；AI 字幕需 SESSDATA cookie）
        try:
            result = BilibiliSubtitleFetcher().fetch_subtitles(clean_url)
            if result and result.segments:
                return result
        except Exception as e:
            logger.warning(f"player API 直拉字幕异常，回退到 yt-dlp: {e}")

        # 2) Fallback：原 yt-dlp 路径（更脆弱，遇到签名/Cookie 问题失败概率较高）
        if output_dir is None:
            output_dir = get_data_dir()
        if not output_dir:
            output_dir = self.cache_data
        os.makedirs(output_dir, exist_ok=True)

        if langs is None:
            langs = ['zh-Hans', 'zh', 'zh-CN', 'ai-zh', 'en', 'en-US']

        # 同一 BV 的不同分集、同一集的并行任务都不能共用 yt-dlp 的字幕文件。
        with tempfile.TemporaryDirectory(dir=output_dir, prefix="bili-sub-") as folder:
            return self._download_fallback_subtitles(clean_url, folder, langs)

    def _download_fallback_subtitles(self, clean_url: str, output_dir: str, langs: List[str]) -> Optional[TranscriptResult]:
        video_id = extract_video_id(clean_url, "bilibili")

        ydl_opts = {
            **YDL_RETRY_OPTS,
            'writesubtitles': True,
            'writeautomaticsub': True,
            'subtitleslangs': langs,
            'subtitlesformat': 'srt/json3/best',  # 支持多种格式
            'skip_download': True,
            'noplaylist': True,
            'outtmpl': os.path.join(output_dir, f'{video_id}.%(ext)s'),
            'quiet': True,
        }

        ydl_opts['http_headers'] = {'Referer': 'https://www.bilibili.com'}

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                self._apply_login(ydl)
                info = ydl.extract_info(clean_url, download=True)

                # 查找下载的字幕文件
                subtitles = info.get('requested_subtitles') or {}
                if not subtitles:
                    logger.info(f"B站视频 {video_id} 没有可用字幕")
                    return None

                # 按优先级查找字幕
                detected_lang = None
                sub_info = None
                for lang in langs:
                    if lang in subtitles:
                        detected_lang = lang
                        sub_info = subtitles[lang]
                        break

                # 如果按优先级没找到，取第一个可用的（排除弹幕）
                if not detected_lang:
                    for lang, info_item in subtitles.items():
                        if lang != 'danmaku':  # 排除弹幕
                            detected_lang = lang
                            sub_info = info_item
                            break

                if not sub_info:
                    logger.info(f"B站视频 {video_id} 没有可用字幕（排除弹幕）")
                    return None

                # 检查是否有内嵌数据（yt-dlp 有时直接返回字幕内容）
                if 'data' in sub_info and sub_info['data']:
                    logger.info(f"直接从返回数据解析字幕: {detected_lang}")
                    return self._parse_srt_content(sub_info['data'], detected_lang)

                # 查找字幕文件
                ext = sub_info.get('ext', 'srt')
                subtitle_file = os.path.join(output_dir, f"{video_id}.{detected_lang}.{ext}")

                if not os.path.exists(subtitle_file):
                    logger.info(f"字幕文件不存在: {subtitle_file}")
                    return None

                # 根据格式解析字幕文件
                if ext == 'json3':
                    return self._parse_json3_subtitle(subtitle_file, detected_lang)
                else:
                    with open(subtitle_file, 'r', encoding='utf-8') as f:
                        return self._parse_srt_content(f.read(), detected_lang)

        except Exception as e:
            logger.warning(f"获取B站字幕失败: {e}")
            return None

    def _parse_srt_content(self, srt_content: str, language: str) -> Optional[TranscriptResult]:
        """解析 SRT 格式字幕内容"""
        import re
        try:
            segments = []
            pattern = r'(\d+)\n(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})\n(.*?)(?=\n\n|\n\d+\n|$)'
            matches = re.findall(pattern, srt_content, re.DOTALL)

            for match in matches:
                idx, start_time, end_time, text = match
                text = text.strip()
                if not text:
                    continue

                def time_to_seconds(t):
                    parts = t.replace(',', '.').split(':')
                    return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])

                segments.append(TranscriptSegment(
                    start=time_to_seconds(start_time),
                    end=time_to_seconds(end_time),
                    text=text
                ))

            if not segments:
                return None

            full_text = ' '.join(seg.text for seg in segments)
            logger.info(f"成功解析B站SRT字幕，共 {len(segments)} 段")
            return TranscriptResult(
                language=language,
                full_text=full_text,
                segments=segments,
                raw={'source': 'bilibili_subtitle', 'format': 'srt'}
            )

        except Exception as e:
            logger.warning(f"解析SRT字幕失败: {e}")
            return None

    def _parse_json3_subtitle(self, subtitle_file: str, language: str) -> Optional[TranscriptResult]:
        """解析 json3 格式字幕文件"""
        try:
            with open(subtitle_file, 'r', encoding='utf-8') as f:
                data = json.load(f)

            segments = []
            events = data.get('events', [])

            for event in events:
                start_ms = event.get('tStartMs', 0)
                duration_ms = event.get('dDurationMs', 0)
                segs = event.get('segs', [])
                text = ''.join(seg.get('utf8', '') for seg in segs).strip()

                if text:
                    segments.append(TranscriptSegment(
                        start=start_ms / 1000.0,
                        end=(start_ms + duration_ms) / 1000.0,
                        text=text
                    ))

            if not segments:
                return None

            full_text = ' '.join(seg.text for seg in segments)

            logger.info(f"成功解析B站字幕，共 {len(segments)} 段")
            return TranscriptResult(
                language=language,
                full_text=full_text,
                segments=segments,
                raw={'source': 'bilibili_subtitle', 'format': 'json3'}
            )

        except Exception as e:
            logger.warning(f"解析字幕文件失败: {e}")
            return None
