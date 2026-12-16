"""墨舟笔记多平台视频 URL 规范化、短链展开与分集标识解析器。"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from app.utils.douyin_url import douyin_video_id
from app.utils.link_router import (
    BILIBILI_SHORT_HOSTS,
    extract_first_url,
    resolve_link,
    unwrap_short_url,
)

_BILI_BVID_RE = re.compile(r"BV([0-9A-Za-z]+)")
_BILI_QUERY_PAGE_RE = re.compile(r"[?&]p=(\d+)")
_BILI_PATH_PAGE_RE = re.compile(r"/p(\d+)(?:/?$|\?|&)")
_YOUTUBE_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([0-9A-Za-z_-]{11})")
_ROUTER_BACKED_PLATFORMS = frozenset({"xiaohongshu", "wechat", "x", "tiktok", "kuaishou"})


def is_bilibili_short_url(url: str) -> bool:
    """判断链接域名是否属于 B 站官方短链（如 `b23.tv` / `bili2233.cn`）。"""
    if not url:
        return False
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in BILIBILI_SHORT_HOSTS


def resolve_bilibili_short_url(short_url: str) -> str | None:
    """单跳展开 B 站短链为真实落地地址；若非短链或展开失败则返回 `None`。"""
    if not is_bilibili_short_url(short_url):
        return None
    landed = unwrap_short_url(short_url, timeout=8.0)
    return None if is_bilibili_short_url(landed) else landed


def extract_bilibili_p_number(url: str) -> int | None:
    """从 B 站分 P 视频链接中提取大于等于 1 的分集序号 `p`。"""
    target_url = (resolve_bilibili_short_url(url) or url) if is_bilibili_short_url(url) else url
    for pattern in (_BILI_QUERY_PAGE_RE, _BILI_PATH_PAGE_RE):
        hit = pattern.search(target_url)
        if hit:
            page_no = int(hit.group(1))
            if page_no >= 1:
                return page_no
    return None


def extract_video_id(url: str, platform: str) -> str | None:
    """按目标平台规则从链接中提取标准媒体 ID。"""
    if not url:
        return None

    if platform == "bilibili":
        target = (resolve_bilibili_short_url(url) or "") if is_bilibili_short_url(url) else url
        hit = _BILI_BVID_RE.search(target)
        return f"BV{hit.group(1)}" if hit else None

    if platform == "youtube":
        hit = _YOUTUBE_ID_RE.search(url)
        return hit.group(1) if hit else None

    if platform == "douyin":
        try:
            return douyin_video_id(url)
        except ValueError:
            return None

    if platform in _ROUTER_BACKED_PLATFORMS:
        try:
            return resolve_link(url).get("video_id")
        except Exception:
            return None

    return None


def normalize_video_url(url: str) -> str:
    """将携带 BV 号的各类 B 站链接（稍后再看、收藏夹、追踪参数）统一收拢为标准视频页地址。"""
    if not url or is_bilibili_short_url(url):
        return url

    hit = _BILI_BVID_RE.search(url)
    if not hit:
        return url

    base = f"https://www.bilibili.com/video/BV{hit.group(1)}"
    page_no = extract_bilibili_p_number(url)
    return f"{base}?p={page_no}" if page_no else base


def resolve_video_source(url: str, platform: str) -> tuple[str, str | None]:
    """入队阶段一次性展开短链并绑定分集 `video_id`（如 `BVxxx_p3`），避免多处重复请求。"""
    resolved_url = url
    if platform == "bilibili" and is_bilibili_short_url(resolved_url):
        expanded = resolve_bilibili_short_url(resolved_url)
        if not expanded:
            raise ValueError("电脑未能展开 B 站短链，请重试或粘贴视频页地址。")
        resolved_url = normalize_video_url(expanded)

    vid = extract_video_id(resolved_url, platform)
    if platform == "bilibili" and vid:
        page_no = extract_bilibili_p_number(resolved_url)
        if page_no:
            vid = f"{vid}_p{page_no}"
    return resolved_url, vid


__all__ = [
    "extract_bilibili_p_number",
    "extract_first_url",
    "extract_video_id",
    "is_bilibili_short_url",
    "normalize_video_url",
    "resolve_bilibili_short_url",
    "resolve_video_source",
]
