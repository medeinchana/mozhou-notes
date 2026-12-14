import re
from typing import Optional
from urllib.parse import urlparse

from app.utils.douyin_url import douyin_video_id
from app.utils.link_router import BILIBILI_SHORT_HOSTS, unwrap_short_url


def is_bilibili_short_url(url: str) -> bool:
    return urlparse(url).hostname in BILIBILI_SHORT_HOSTS


def extract_video_id(url: str, platform: str) -> Optional[str]:
    """
    从视频链接中提取视频 ID

    :param url: 视频链接
    :param platform: 平台名（bilibili / youtube / douyin）
    :return: 提取到的视频 ID 或 None
    """
    if platform == "bilibili":
        # 如果是短链接，则解析真实链接
        if is_bilibili_short_url(url):
            url = resolve_bilibili_short_url(url) or ""

        # 匹配 BV号（如 BV1vc411b7Wa）
        match = re.search(r"BV([0-9A-Za-z]+)", url)
        return f"BV{match.group(1)}" if match else None

    elif platform == "youtube":
        # 匹配 v=xxxxx、youtu.be/xxxxx 或 shorts/xxxxx，ID 长度通常为 11
        match = re.search(r"(?:v=|youtu\.be/|shorts/)([0-9A-Za-z_-]{11})", url)
        return match.group(1) if match else None

    elif platform == "douyin":
        try:
            return douyin_video_id(url)
        except ValueError:
            return None

    elif platform in ("xiaohongshu", "wechat", "x", "tiktok", "kuaishou"):
        try:
            from app.utils.link_router import resolve_link

            return resolve_link(url).get("video_id")
        except Exception:
            return None

    return None


def normalize_video_url(url: str) -> str:
    """
    将任意包含 BV 号的 B 站链接规范化为标准视频链接。

    支持稍后再看（/list/watchlater/?bvid=BV...）、收藏夹播放页（/list/mlXXX?bvid=BV...）、
    带追踪参数的分享链接等。保留分 P 参数，丢弃其余查询参数。

    B 站短链与无 BV 号的链接原样返回（后者交由校验器拒绝）。
    """
    if is_bilibili_short_url(url):
        return url

    match = re.search(r"BV([0-9A-Za-z]+)", url)
    if not match:
        return url

    normalized = f"https://www.bilibili.com/video/BV{match.group(1)}"
    p = extract_bilibili_p_number(url)
    if p:
        normalized += f"?p={p}"
    return normalized


def resolve_bilibili_short_url(short_url: str) -> Optional[str]:
    """
    解析哔哩哔哩短链接以获取真实视频链接

    :param short_url: Bilibili短链接（如"https://b23.tv/xxxxxx"）
    :return: 真实的视频链接或None
    """
    if not is_bilibili_short_url(short_url):
        return None
    resolved = unwrap_short_url(short_url, timeout=8.0)
    return None if is_bilibili_short_url(resolved) else resolved


def resolve_video_source(url: str, platform: str) -> tuple[str, Optional[str]]:
    """入队时只展开一次 B 站短链，转写、字幕和画面识别复用同一个分集地址。"""
    if platform == "bilibili" and is_bilibili_short_url(url):
        target = resolve_bilibili_short_url(url)
        if not target:
            raise ValueError("电脑未能展开 B 站短链，请重试或粘贴视频页地址。")
        url = normalize_video_url(target)
    video_id = extract_video_id(url, platform)
    # 合集、单条及手机投递都按具体分集占位，不能把整套课程标成已添加。
    if platform == "bilibili" and video_id and (page := extract_bilibili_p_number(url)):
        video_id = f"{video_id}_p{page}"
    return url, video_id


def extract_bilibili_p_number(url: str) -> Optional[int]:
    """
    从 B 站分 P 视频 URL 中提取 p 参数（分 P 序号）。

    支持格式：
      - https://www.bilibili.com/video/BVxxx/?p=36
      - https://www.bilibili.com/video/BVxxx?p=5
      - https://b23.tv/xxxxx?p=10
      - https://www.bilibili.com/video/BVxxx/pN (尾缀形式)

    :param url: B 站视频链接
    :return: 分 P 序号（从 1 开始），非分 P 视频返回 None
    """
    if is_bilibili_short_url(url):
        url = resolve_bilibili_short_url(url) or url

    # 匹配 ?p=NNN 或 &p=NNN
    match = re.search(r'[?&]p=(\d+)', url)
    if match:
        p = int(match.group(1))
        if p >= 1:
            return p

    # 匹配 /pN 尾缀形式（较少见）
    match = re.search(r'/p(\d+)(?:/?$|\?|&)', url)
    if match:
        p_val = int(match.group(1))
        if p_val >= 1:
            return p_val

    return None
