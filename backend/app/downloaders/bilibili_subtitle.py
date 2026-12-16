"""墨舟笔记 B 站官方 Player API 直连字幕提取器（基于连接池复用）。"""
from __future__ import annotations

from typing import Any

import requests
from requests.adapters import HTTPAdapter

from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services.cookie_manager import CookieConfigManager
from app.utils.logger import get_logger
from app.utils.url_parser import (
    extract_bilibili_p_number,
    extract_video_id,
    is_bilibili_short_url,
    resolve_bilibili_short_url,
)

logger = get_logger(__name__)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_VIEW_ENDPOINT = "https://api.bilibili.com/x/web-interface/view"
_PLAYER_WBI_ENDPOINT = "https://api.bilibili.com/x/player/wbi/v2"
_ORIG_REQUESTS_GET = requests.get


def _create_pooled_session() -> requests.Session:
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


_SHARED_SESSION = _create_pooled_session()


def _is_chinese_track(track: dict[str, Any]) -> bool:
    code = str(track.get("lan") or "").lower()
    return code.startswith("zh") or code == "ai-zh"


class BilibiliSubtitleFetcher:
    """绕过媒体下载，通过 B 站 `view` + `player/wbi/v2` 接口快速拉取人工或 AI 字幕。"""

    def __init__(self, session: requests.Session | None = None) -> None:
        self._cookie: str = CookieConfigManager().get("bilibili") or ""
        self._session: requests.Session = session or _SHARED_SESSION

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": UA,
            "Referer": "https://www.bilibili.com",
        }
        cookie_val = getattr(self, "_cookie", "")
        if cookie_val:
            headers["Cookie"] = cookie_val
        return headers

    def _http_get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        headers = self._build_headers()
        if requests.get is not _ORIG_REQUESTS_GET:
            resp = requests.get(url, params=params, headers=headers, timeout=timeout)
        else:
            client = getattr(self, "_session", None) or _SHARED_SESSION
            resp = client.get(url, params=params, headers=headers, timeout=timeout)
        return resp.json()

    def _get_cid(self, bvid: str, p: int | None = None) -> int | None:
        """查询指定 BV 与分集序号 `p` 对应的 `cid`（显式越界分集绝不错误回退到 P1）。"""
        query: dict[str, Any] = {"bvid": bvid}
        if p is not None and p >= 1:
            query["p"] = p

        try:
            payload = self._http_get_json(_VIEW_ENDPOINT, params=query, timeout=10.0)
        except Exception as exc:
            logger.warning("B 站 view 接口获取 cid 异常 (%s): %s", bvid, exc)
            return None

        if payload.get("code") != 0:
            logger.warning(
                "B 站 view 接口返回非零状态: bvid=%s code=%s msg=%s",
                bvid,
                payload.get("code"),
                payload.get("message"),
            )
            return None

        info = payload.get("data") or {}
        pages = info.get("pages") or []
        if p is not None and not (1 <= p <= max(1, len(pages)) and (pages or p == 1)):
            logger.warning("B 站视频分集越界，跳过字幕直拉: bvid=%s p=%s total=%d", bvid, p, len(pages))
            return None

        if pages:
            idx = (p or 1) - 1
            if not (0 <= idx < len(pages)):
                return None
            raw_cid = pages[idx].get("cid")
            return int(raw_cid) if raw_cid else None

        if p is not None and p > 1:
            return None
        raw_cid = info.get("cid")
        return int(raw_cid) if raw_cid else None

    def _list_subtitles(self, bvid: str, cid: int) -> list[dict[str, Any]]:
        try:
            payload = self._http_get_json(
                _PLAYER_WBI_ENDPOINT,
                params={"bvid": bvid, "cid": cid},
                timeout=10.0,
            )
        except Exception as exc:
            logger.warning("B 站 player 接口获取字幕轨失败 (%s/%s): %s", bvid, cid, exc)
            return []

        if payload.get("code") != 0:
            logger.warning(
                "B 站 player 接口返回错误: code=%s msg=%s",
                payload.get("code"),
                payload.get("message"),
            )
            return []

        subtitle_box = (payload.get("data") or {}).get("subtitle") or {}
        tracks = subtitle_box.get("subtitles") or []
        return list(tracks)

    @staticmethod
    def _select_preferred_track(tracks: list[dict[str, Any]]) -> dict[str, Any] | None:
        """按「人工中文字幕 > AI 中文字幕 > 首条非空轨道」顺序择优。"""
        if not tracks:
            return None
        for track in tracks:
            if _is_chinese_track(track) and not track.get("ai_type"):
                return track
        for track in tracks:
            if _is_chinese_track(track):
                return track
        return tracks[0]

    @staticmethod
    def _ensure_https_url(raw_url: str) -> str:
        return f"https:{raw_url}" if raw_url.startswith("//") else raw_url

    def _download_track_items(self, subtitle_url: str) -> list[dict[str, Any]] | None:
        target = self._ensure_https_url(subtitle_url)
        try:
            payload = self._http_get_json(target, timeout=15.0)
            body = payload.get("body")
            return list(body) if isinstance(body, list) else []
        except Exception as exc:
            logger.warning("下载 B 站字幕正文 JSON 失败: %s", exc)
            return None

    def fetch_subtitles(self, video_url: str) -> TranscriptResult | None:
        """根据 B 站视频地址（支持短链与多 P）直连拉取并解析字幕。"""
        target_url = video_url
        if is_bilibili_short_url(target_url):
            expanded = resolve_bilibili_short_url(target_url)
            if not expanded:
                return None
            target_url = expanded

        bvid = extract_video_id(target_url, "bilibili")
        if not bvid:
            logger.info("未能从链接提取 B 站 BV 号: %s", target_url)
            return None

        page_no = extract_bilibili_p_number(target_url)
        cid = self._get_cid(bvid, page_no)
        if not cid:
            logger.info("未能解析 B 站视频 cid: bvid=%s p=%s", bvid, page_no)
            return None

        tracks = self._list_subtitles(bvid, cid)
        if not tracks:
            logger.info("B 站视频无可用官方字幕轨: bvid=%s cid=%s", bvid, cid)
            return None

        chosen = self._select_preferred_track(tracks)
        sub_url = (chosen or {}).get("subtitle_url")
        if not chosen or not sub_url:
            logger.info("B 站字幕轨缺少可访问地址（可能需要配置登录 SESSDATA）: %s", bvid)
            return None

        items = self._download_track_items(str(sub_url))
        if not items:
            return None

        segments = [
            TranscriptSegment(
                start=float(entry.get("from", 0.0)),
                end=float(entry.get("to", 0.0)),
                text=text,
            )
            for entry in items
            if (text := str(entry.get("content") or "").strip())
        ]
        if not segments:
            return None

        lang_code = str(chosen.get("lan") or "zh")
        logger.info("B 站官方 API 字幕拉取完成: bvid=%s p=%s lan=%s 段数=%d", bvid, page_no, lang_code, len(segments))
        return TranscriptResult(
            language=lang_code,
            full_text=" ".join(seg.text for seg in segments),
            segments=segments,
            raw={
                "source": "bilibili_player_api",
                "bvid": bvid,
                "cid": cid,
                "p": page_no,
                "lan": lang_code,
                "ai_type": chosen.get("ai_type"),
            },
        )


__all__ = ["BilibiliSubtitleFetcher", "UA"]
