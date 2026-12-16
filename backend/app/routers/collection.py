"""B 站多 P 视频、合集与 UP 主系列列表解析路由。"""
from __future__ import annotations

import re
import time
from typing import Any

from fastapi import APIRouter
import requests

from app.db.library_dao import existing_video_ids
from app.services.cookie_manager import CookieConfigManager
from app.services.proxy_config_manager import ProxyConfigManager
from app.utils.logger import get_logger
from app.utils.response import ResponseWrapper as R
from app.utils.url_parser import (
    extract_video_id,
    is_bilibili_short_url,
    resolve_bilibili_short_url,
)

logger = get_logger(__name__)
router = APIRouter()

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_SERIES_URL_RE = re.compile(r"space\.bilibili\.com/(\d+)/lists/(\d+)")


def _headers() -> dict[str, str]:
    headers = {"User-Agent": UA, "Referer": "https://www.bilibili.com"}
    cookie = CookieConfigManager().get("bilibili")
    if cookie:
        headers["Cookie"] = cookie
    return headers


def _get(url: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
    proxies = ProxyConfigManager().get_proxies_dict()
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            resp = requests.get(
                url,
                params=params,
                headers=_headers(),
                proxies=proxies,
                timeout=15,
            )
            payload = resp.json()
            if payload.get("code") != 0:
                logger.warning(
                    "B 站接口返回非零状态 (%s): code=%s, msg=%s",
                    url,
                    payload.get("code"),
                    payload.get("message"),
                )
                return None
            return payload.get("data")
        except Exception as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.6 * (attempt + 1))
    logger.warning("B 站接口请求失败 (%s): %s", url, last_exc)
    return None


def _video_item(
    bvid: str,
    title: str,
    duration: float | int,
    url: str,
    *,
    page: int | None = None,
    video_id: str | None = None,
    existing: set[str] | None = None,
) -> dict[str, Any]:
    resolved_id = video_id or bvid
    already_done = bool(
        existing and (resolved_id in existing or (page == 1 and bvid in existing))
    )
    return {
        "video_id": resolved_id,
        "bvid": bvid,
        "page": page,
        "title": title,
        "duration": int(duration or 0),
        "url": url,
        "generated": already_done,
    }


def _from_pages(bvid: str, data: dict[str, Any], existing: set[str]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for entry in data.get("pages") or ():
        page_no = int(entry.get("page") or 0)
        result.append(
            _video_item(
                bvid,
                entry.get("part") or f"P{page_no}",
                entry.get("duration") or 0,
                f"https://www.bilibili.com/video/{bvid}?p={page_no}",
                page=page_no,
                video_id=f"{bvid}_p{page_no}",
                existing=existing,
            )
        )
    return result


def _from_season(data: dict[str, Any], existing: set[str]) -> list[dict[str, Any]]:
    season = data.get("ugc_season") or {}
    items: list[dict[str, Any]] = []
    for section in season.get("sections") or ():
        for ep in section.get("episodes") or ():
            bvid = ep.get("bvid")
            if not bvid:
                continue
            arc = ep.get("arc") or {}
            items.append(
                _video_item(
                    bvid,
                    ep.get("title") or arc.get("title") or bvid,
                    arc.get("duration") or 0,
                    f"https://www.bilibili.com/video/{bvid}",
                    existing=existing,
                )
            )
    return items


def _from_series(mid: str, series_id: str, existing: set[str]) -> list[dict[str, Any]]:
    collected: dict[str, dict[str, Any]] = {}
    page_no = 1
    expected_total: int | None = None

    while True:
        payload = _get(
            "https://api.bilibili.com/x/series/archives",
            {"mid": mid, "series_id": series_id, "only_unum": 1, "pn": page_no, "ps": 100},
        )
        if not payload and page_no == 1:
            return []

        archives = (payload or {}).get("archives") or []
        if expected_total is None:
            page_meta = (payload or {}).get("page") or {}
            expected_total = int(page_meta.get("total") or len(archives))

        prev_count = len(collected)
        for archive in archives:
            bvid = archive.get("bvid")
            if not bvid or bvid in collected:
                continue
            collected[bvid] = _video_item(
                bvid,
                archive.get("title") or bvid,
                archive.get("duration") or 0,
                f"https://www.bilibili.com/video/{bvid}",
                existing=existing,
            )

        if len(collected) >= expected_total:
            return list(collected.values())
        if len(collected) == prev_count:
            raise ValueError(
                f"系列列表不完整，已读取 {len(collected)}/{expected_total} 条，请稍后重试。"
            )
        page_no += 1


@router.get("/bilibili/collection")
def get_collection(url: str):
    try:
        target_url = url
        if is_bilibili_short_url(target_url):
            target_url = resolve_bilibili_short_url(target_url)
            if not target_url:
                return R.error(msg="未能展开 B 站短链，请重试或粘贴视频页地址")

        existing = existing_video_ids()

        series_match = _SERIES_URL_RE.search(target_url)
        if series_match:
            items = _from_series(series_match.group(1), series_match.group(2), existing)
            if not items:
                return R.error(msg="没有读取到该系列的视频，请确认链接或 Cookie")
            return R.success(
                {"kind": "series", "title": "UP 主系列", "total": len(items), "items": items}
            )

        bvid = extract_video_id(target_url, "bilibili")
        if not bvid:
            return R.error(msg="没有识别到 BV 号")

        view_data = _get("https://api.bilibili.com/x/web-interface/view", {"bvid": bvid})
        if not view_data:
            return R.error(msg="B 站视频信息读取失败")

        title = view_data.get("title") or bvid
        pages = view_data.get("pages") or []
        if len(pages) > 1:
            items = _from_pages(bvid, view_data, existing)
            return R.success({"kind": "pages", "title": title, "total": len(items), "items": items})

        if view_data.get("ugc_season"):
            items = _from_season(view_data, existing)
            if items:
                season_title = view_data["ugc_season"].get("title") or title
                return R.success(
                    {"kind": "season", "title": season_title, "total": len(items), "items": items}
                )

        single = _video_item(
            bvid,
            title,
            view_data.get("duration") or 0,
            f"https://www.bilibili.com/video/{bvid}",
            existing=existing,
        )
        return R.success({"kind": "single", "title": title, "total": 1, "items": [single]})
    except Exception as exc:
        logger.error("B 站合集解析失败: %s", exc, exc_info=True)
        return R.error(msg=f"合集识别失败: {exc}")
