from typing import Optional
from urllib.parse import urlparse

from pydantic import BaseModel, field_validator, model_validator

from app.utils.douyin_url import normalize_douyin_url
from app.utils.link_router import resolve_link
from app.utils.url_parser import normalize_video_url

SUPPORTED_PLATFORMS = (
    "bilibili",
    "douyin",
    "xiaohongshu",
    "wechat",
    "youtube",
    "kuaishou",
    "x",
    "tiktok",
    "hls",
    "direct",
    "generic",
)


def _has_traversal(url: str) -> bool:
    if "\\" in url or "\x00" in url:
        return True
    parsed = urlparse(url)
    segments = [seg for seg in (parsed.path or "").split("/") if seg]
    return any(seg == ".." for seg in segments)


def is_supported_video_url(url: str, platform: Optional[str] = None) -> bool:
    """校验任意合法 HTTP(S) 链接或包含有效链接的分享文案；拒绝非 HTTP 协议、路径穿越和空输入。"""
    if not url or not isinstance(url, str):
        return False
    raw = url.strip()
    if not raw:
        return False

    try:
        resolved = resolve_link(raw)
    except ValueError:
        return False

    canonical = resolved["canonical_url"]
    if _has_traversal(canonical):
        return False

    parsed = urlparse(canonical)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return False

    if platform == "bilibili":
        if resolved["platform"] != "bilibili":
            return False
        if parsed.hostname.lower() == "b23.tv":
            return True
        return bool(resolved.get("video_id"))

    if platform == "douyin":
        try:
            normalize_douyin_url(raw)
            return True
        except ValueError:
            return False

    return True


class VideoRequest(BaseModel):
    url: str
    platform: str = "generic"

    @model_validator(mode="before")
    @classmethod
    def normalize_url(cls, data):
        if not isinstance(data, dict) or not data.get("url"):
            return data
        raw_url = str(data["url"]).strip()
        platform = str(data.get("platform") or "").strip().lower()

        resolved = resolve_link(raw_url)
        canonical = resolved["canonical_url"]

        if platform == "bilibili":
            data["url"] = normalize_video_url(canonical)
        elif platform == "douyin":
            data["url"] = normalize_douyin_url(raw_url)
        else:
            data["url"] = canonical
            if not platform:
                data["platform"] = resolved["platform"]
        return data

    @model_validator(mode="after")
    def validate_video_url(self):
        if not is_supported_video_url(self.url, platform=self.platform):
            raise ValueError("暂不支持该视频平台或链接格式无效")
        return self
