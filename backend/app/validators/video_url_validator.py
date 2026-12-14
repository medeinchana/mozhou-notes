import ipaddress
import socket
from typing import Optional
from urllib.parse import urlparse

from pydantic import BaseModel, field_validator, model_validator

from app.utils.douyin_url import normalize_douyin_url
from app.utils.link_router import BILIBILI_SHORT_HOSTS, resolve_link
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


_PROXY_FAKE_IPS = ipaddress.ip_network("198.18.0.0/15")


def remote_submission_url(text: str) -> str:
    """沿用工作台的链接解析，远程设备只能提交公网资源，不能指定电脑路径。"""
    try:
        link = resolve_link(text)
    except ValueError as exc:
        raise ValueError("请粘贴包含 http:// 或 https:// 的链接或完整分享文案。") from exc

    invalid = "远程投递请使用公网网页或媒体链接。本地文件请在局域网内上传。"
    for address in (link["url"], link["canonical_url"]):
        parsed = urlparse(address)
        host = (parsed.hostname or "").rstrip(".")
        if (not host or parsed.username is not None or parsed.port == 0 or "%" in host
                or _has_traversal(address) or host.endswith((".localhost", ".lan", ".local", ".internal", ".test", ".invalid"))):
            raise ValueError(invalid)

    # 只对拆开分享包装后实际要访问的域名做一次解析。任一结果指向内网都拒绝。
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        try:
            records = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError) as exc:
            raise ValueError("电脑无法解析链接域名，请检查网址或电脑网络后重试。") from exc
        ips = {ipaddress.ip_address(record[4][0]) for record in records}
        # 本机代理的 Fake-IP 仅接受域名解析结果，不接受用户直接填写的保留地址。
        if ips and all(ip in _PROXY_FAKE_IPS for ip in ips):
            return link["canonical_url"]
    else:
        ips = {literal}
    if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
        raise ValueError(invalid)
    return link["canonical_url"]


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
        if parsed.hostname.lower() in BILIBILI_SHORT_HOSTS:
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
