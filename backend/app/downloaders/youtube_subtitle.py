"""墨舟笔记 YouTube InnerTube 字幕提取器（复用 Keep-Alive 连接池与全局代理）。"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from youtube_transcript_api import YouTubeTranscriptApi

from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services.proxy_config_manager import ProxyConfigManager
from app.utils.logger import get_logger

logger = get_logger(__name__)

_DEFAULT_YT_LANGS = ["zh-Hans", "zh", "zh-CN", "zh-TW", "en", "en-US", "ja"]


def _build_transcript_api(proxy_url: str | None) -> YouTubeTranscriptApi:
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    if proxy_url:
        session.proxies.update({"http": proxy_url, "https": proxy_url})
    try:
        api = YouTubeTranscriptApi(http_client=session)
        if proxy_url:
            logger.info("YouTube 字幕请求已挂载全局代理: %s", proxy_url)
        return api
    except Exception as exc:
        logger.warning("初始化代理版 YouTubeTranscriptApi 失败，回退默认实例: %s", exc)
        return YouTubeTranscriptApi()


def _select_best_transcript(transcript_list: Any, langs: list[str]) -> Any:
    try:
        return transcript_list.find_manually_created_transcript(langs)
    except Exception:
        pass
    try:
        return transcript_list.find_generated_transcript(langs)
    except Exception:
        pass
    for candidate in transcript_list:
        return candidate
    return None


def _snippet_to_segment(item: Any) -> TranscriptSegment | None:
    if isinstance(item, Mapping):
        raw_text = item.get("text", "")
        start_val = item.get("start", 0.0)
        dur_val = item.get("duration", 0.0)
    else:
        raw_text = getattr(item, "text", None)
        if raw_text is None:
            raw_text = str(item)
        start_val = getattr(item, "start", 0.0)
        dur_val = getattr(item, "duration", 0.0)

    cleaned = str(raw_text or "").strip()
    if not cleaned:
        return None
    start_sec = float(start_val or 0.0)
    end_sec = start_sec + float(dur_val or 0.0)
    return TranscriptSegment(start=start_sec, end=end_sec, text=cleaned)


class YouTubeSubtitleFetcher:
    """不依赖 `yt-dlp` 或写盘，直接拉取 YouTube 人工或自动生成字幕。"""

    def __init__(self) -> None:
        proxy = ProxyConfigManager().get_proxy_url()
        self._api = _build_transcript_api(proxy)

    def fetch_subtitles(
        self,
        video_id: str | None,
        langs: list[str] | None = None,
    ) -> TranscriptResult | None:
        if not video_id:
            return None
        preferred = list(langs) if langs is not None else list(_DEFAULT_YT_LANGS)

        try:
            catalog = self._api.list(video_id)
            chosen = _select_best_transcript(catalog, preferred)
            if chosen is None:
                logger.info("YouTube 视频无可用字幕轨: %s", video_id)
                return None

            raw_items = chosen.fetch()
            segments = [
                seg
                for item in raw_items
                if (seg := _snippet_to_segment(item)) is not None
            ]
            if not segments:
                logger.warning("YouTube 字幕轨内容为空: %s", video_id)
                return None

            logger.info(
                "YouTube 字幕拉取成功: video_id=%s lang=%s auto=%s 段数=%d",
                video_id,
                chosen.language_code,
                chosen.is_generated,
                len(segments),
            )
            return TranscriptResult(
                language=chosen.language_code,
                full_text=" ".join(seg.text for seg in segments),
                segments=segments,
                raw={
                    "source": "youtube_transcript_api",
                    "language": chosen.language,
                    "language_code": chosen.language_code,
                    "is_generated": chosen.is_generated,
                },
            )
        except Exception as exc:
            logger.warning("获取 YouTube 字幕失败 (%s): %s", video_id, exc)
            return None


__all__ = ["YouTubeSubtitleFetcher"]
