"""多平台链接识别、分享文案提取、跳转拆包与时间段解析。"""
from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests

logger = logging.getLogger(__name__)

_ALLOWED_URL_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    "-._~:/?#[]@!$&'()*+,;=%"
)
_TRAILING_TRIM_CHARS = ".,;:!?'\"])}>"

_VIDEO_EXTS = frozenset({
    "mp4", "mov", "webm", "mkv", "m4v", "flv", "ts", "ogv",
    "avi", "wmv", "mpg", "mpeg", "3gp", "mts", "m2ts",
})
_AUDIO_EXTS = frozenset({
    "mp3", "m4a", "flac", "wav", "aac", "ogg", "opus", "oga",
    "aif", "aiff", "wma",
})
_IMAGE_EXTS = frozenset({
    "png", "jpg", "jpeg", "webp", "avif", "gif", "heic", "heif", "tif", "tiff", "bmp",
})
_DIRECT_MEDIA_EXTS = _VIDEO_EXTS | _AUDIO_EXTS

BILIBILI_SHORT_HOSTS = frozenset({"b23.tv", "bili2233.cn"})
_BILI_LOCALE_RE = re.compile(r"^/[a-z]{2}(?:-[A-Za-z]{2,4})?(/(?:video|bangumi)/)")
_BILI_BV_RE = re.compile(r"(BV[0-9A-Za-z]{10,12})")
_BILI_AV_RE = re.compile(r"\b(av\d+)\b", re.IGNORECASE)
_BILI_EP_RE = re.compile(r"/(?:bangumi/play/)((?:ep|ss)\d+)")
_XHS_HEX_RE = re.compile(r"^[0-9a-fA-F]{24}$")
_YT_ID_RE = re.compile(r"^[0-9A-Za-z_-]{11}$")

_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def _is_cjk_or_fullwidth_punct(ch: str) -> bool:
    code = ord(ch)
    return (
        0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFF65
        or 0x2018 <= code <= 0x201F
        or code == 0x2026
    )


def _host_matches(host: str, domain: str) -> bool:
    host = host.lower().strip(".")
    domain = domain.lower().strip(".")
    return host == domain or host.endswith(f".{domain}")


def _is_valid_http_url(candidate: str) -> bool:
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    try:
        _ = parsed.port
    except ValueError:
        return False
    host = parsed.hostname
    if not host or "." not in host:
        return False
    if any(ch.isspace() for ch in candidate):
        return False
    return True


def extract_urls(text: str) -> List[str]:
    """从任意分享文案或文本中提取所有去重后的 HTTP(S) URL。"""
    if not text or not isinstance(text, str):
        return []
    stripped = text.strip()
    if not stripped:
        return []

    # 整段就是一条干净的 URL（无空白、无全角标点，支持路径内含中文）
    lower_stripped = stripped.lower()
    if (
        (lower_stripped.startswith("http://") or lower_stripped.startswith("https://"))
        and stripped[-1] not in _TRAILING_TRIM_CHARS
        and not any(ch.isspace() for ch in stripped)
        and not any(_is_cjk_or_fullwidth_punct(ch) for ch in stripped)
    ):
        if _is_valid_http_url(stripped):
            return [stripped]

    results: List[str] = []
    lower = stripped.lower()
    idx = 0
    length = len(stripped)
    while idx < length:
        pos_http = lower.find("http://", idx)
        pos_https = lower.find("https://", idx)
        candidates = [p for p in (pos_http, pos_https) if p != -1]
        if not candidates:
            break
        start = min(candidates)
        end = start
        while end < length:
            ch = stripped[end]
            if ch not in _ALLOWED_URL_CHARS and (ch.isascii() or ch.isspace() or _is_cjk_or_fullwidth_punct(ch)):
                break
            end += 1
        raw = stripped[start:end]
        url = raw.rstrip(_TRAILING_TRIM_CHARS)

        # 括号配对时归还末尾右括号（例如 Wikipedia 的 ..._(film)）
        while (
            url.count("(") > url.count(")")
            and len(url) < len(raw)
            and raw[len(url)] == ")"
        ):
            url += ")"

        if _is_valid_http_url(url) and url not in results:
            results.append(url)
        idx = max(end, start + 1)

    return results


def extract_first_url(text: str) -> str:
    """从移动 App 分享文案或原始输入中提取首条有效 HTTP(S) 链接；无有效链接返回空串。"""
    urls = extract_urls(text)
    return urls[0] if urls else ""


def _unwrap_redirect_once(url: str) -> Optional[str]:
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None

    host = parsed.hostname.lower()
    bare = host
    if bare.startswith("www."):
        bare = bare[4:]
    if bare.startswith("m."):
        bare = bare[2:]
    path = parsed.path or ""
    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)

    def _pick_param(names: Tuple[str, ...]) -> Optional[str]:
        for key, value in query_pairs:
            if key in names:
                target = value.strip()
                if _is_valid_http_url(target):
                    return target
        return None

    is_google = bare == "google.com" or bare.startswith("google.")
    if (bare == "youtube.com" and path == "/redirect") or (is_google and path == "/url"):
        return _pick_param(("q", "url"))
    if host in ("l.facebook.com", "lm.facebook.com", "l.messenger.com") and path == "/l.php":
        return _pick_param(("u",))
    if host == "l.instagram.com":
        return _pick_param(("u",))
    if host == "out.reddit.com":
        return _pick_param(("url",))
    if bare == "steamcommunity.com" and path.startswith("/linkfilter"):
        return _pick_param(("url", "u"))
    if host == "t.umblr.com" and path == "/redirect":
        return _pick_param(("z",))
    return None


def canonicalize_url(url: str) -> str:
    """离线规范化链接：拆解常见跳转包装、去除 B 站语言前缀、统一 RedNote/Dropbox/Wikimedia。"""
    if not url or not isinstance(url, str):
        return ""
    cur = url.strip()
    if not cur:
        return ""

    # 跳转包装可能嵌套多层，最多拆 3 层
    for _ in range(3):
        unwrapped = _unwrap_redirect_once(cur)
        if unwrapped and unwrapped != cur:
            cur = unwrapped
        else:
            break

    try:
        parsed = urlparse(cur)
    except ValueError:
        return cur
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return cur

    host = parsed.hostname.lower()
    path = parsed.path or ""

    # B 站语言前缀（海外打开常出现 /zh-Hans/video/BV... 或 /en/video/BV...）及稍后再看/收藏夹列表链接
    if _host_matches(host, "bilibili.com"):
        new_path = _BILI_LOCALE_RE.sub(r"\1", path)
        if new_path != path:
            return urlunparse(parsed._replace(path=new_path))
        if path.startswith("/list/"):
            q = dict(parse_qsl(parsed.query))
            bvid = q.get("bvid", "")
            bv_match = _BILI_BV_RE.fullmatch(bvid)
            if bv_match:
                p_val = q.get("p")
                query = f"p={p_val}" if p_val and p_val.isdigit() and int(p_val) >= 1 else ""
                return urlunparse(
                    parsed._replace(
                        scheme="https",
                        netloc="www.bilibili.com",
                        path=f"/video/{bv_match.group(1)}",
                        query=query,
                        fragment="",
                    )
                )

    # 小红书海外域名 rednote.com -> www.xiaohongshu.com（保留 xsec_token 等参数）
    if _host_matches(host, "rednote.com") and (
        path.startswith("/explore/")
        or path.startswith("/discovery/item/")
        or (path.startswith("/user/profile/") and len([s for s in path.split("/") if s]) >= 4)
    ):
        return urlunparse(parsed._replace(scheme="https", netloc="www.xiaohongshu.com"))

    # Dropbox 文件分享页 ?dl=0 -> ?dl=1（文件夹 /scl/fo/ 不动）
    if _host_matches(host, "dropbox.com") and (
        path.startswith("/s/") or path.startswith("/scl/fi/")
    ):
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        has_dl_1 = any(k == "dl" and v == "1" for k, v in pairs)
        if not has_dl_1:
            updated: List[Tuple[str, str]] = []
            replaced = False
            for k, v in pairs:
                if k == "dl":
                    if not replaced:
                        updated.append(("dl", "1"))
                        replaced = True
                else:
                    updated.append((k, v))
            if not replaced:
                updated.append(("dl", "1"))
            return urlunparse(parsed._replace(query=urlencode(updated)))

    # Wikimedia Commons 文件页 -> 直链
    if host in ("commons.wikimedia.org", "commons.m.wikimedia.org") and path.startswith("/wiki/File:"):
        filename = path[len("/wiki/File:"):]
        if "." in filename:
            ext = filename.rsplit(".", 1)[-1].lower()
            if ext in _VIDEO_EXTS or ext in _AUDIO_EXTS or ext in _IMAGE_EXTS:
                return f"https://commons.wikimedia.org/wiki/Special:FilePath/{filename}"

    return cur


def extract_xhs_target(landed_url: str) -> Optional[str]:
    """将小红书短链落地页（含 rednote.com 或 /login?redirectPath=...）还原为 www.xiaohongshu.com 笔记链接。"""
    try:
        parsed = urlparse(landed_url.strip())
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if not (_host_matches(host, "xiaohongshu.com") or _host_matches(host, "rednote.com")):
        return None

    target = parsed
    if (parsed.path or "").startswith("/login"):
        redirect_path = dict(parse_qsl(parsed.query, keep_blank_values=True)).get("redirectPath")
        if not redirect_path:
            return None
        resolved = redirect_path if redirect_path.startswith(("http://", "https://")) else urljoin(landed_url, redirect_path)
        target = urlparse(resolved)

    target_host = (target.hostname or "").lower()
    target_path = target.path or ""
    if not (_host_matches(target_host, "xiaohongshu.com") or _host_matches(target_host, "rednote.com")):
        return None

    is_note_path = (
        target_path.startswith("/explore/")
        or target_path.startswith("/discovery/item/")
        or (target_path.startswith("/user/profile/") and len([s for s in target_path.split("/") if s]) >= 4)
    )
    if not is_note_path:
        return None

    kept_pairs = [
        (k, v)
        for k, v in parse_qsl(target.query, keep_blank_values=True)
        if k != "exSource"
    ]
    return urlunparse(
        target._replace(
            scheme="https",
            netloc="www.xiaohongshu.com",
            query=urlencode(kept_pairs),
        )
    )


def unwrap_short_url(url: str, timeout: float = 15.0) -> str:
    """联网展开小红书、B 站、抖音和快手短链。失败时安全回退到规范化链接。"""
    cleaned = canonicalize_url(extract_first_url(url) or url)
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return cleaned
    host = (parsed.hostname or "").lower()

    if _host_matches(host, "xhslink.com"):
        try:
            with requests.get(
                cleaned,
                headers={"User-Agent": _DESKTOP_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
                allow_redirects=True,
                stream=True,
                timeout=timeout,
            ) as resp:
                landed = resp.url or cleaned
            extracted = extract_xhs_target(landed)
            return extracted or canonicalize_url(landed)
        except requests.RequestException as exc:
            logger.warning("展开小红书短链失败 (%s): %s", cleaned, exc)
            return cleaned

    if host in BILIBILI_SHORT_HOSTS:
        # 只读取短链的跳转目标，无需再请求视频页。
        try:
            if parsed.username is not None or parsed.port not in (None, 80, 443):
                return cleaned
            with requests.get(
                cleaned, headers={"User-Agent": _DESKTOP_UA},
                allow_redirects=False, stream=True, timeout=timeout,
            ) as resp:
                target = urljoin(cleaned, resp.headers["Location"]) if resp.is_redirect is True else resp.url
            dest = urlparse(target)
            if (dest.scheme in ("http", "https") and _host_matches(dest.hostname or "", "bilibili.com")
                    and dest.username is None and dest.port in (None, 80, 443)):
                return canonicalize_url(target)
        except (requests.RequestException, ValueError):
            logger.warning("展开 B 站短链失败")
        return cleaned

    if host in ("v.douyin.com", "v.kuaishou.com"):
        try:
            with requests.get(
                cleaned,
                headers={"User-Agent": _MOBILE_UA},
                allow_redirects=True,
                stream=True,
                timeout=timeout,
            ) as resp:
                return canonicalize_url(resp.url or cleaned)
        except requests.RequestException as exc:
            logger.warning("展开短视频短链失败 (%s): %s", cleaned, exc)
            return cleaned

    return cleaned


def _extract_youtube_id(parsed) -> Optional[str]:
    host = (parsed.hostname or "").lower()
    if host == "youtu.be":
        segs = [s for s in (parsed.path or "").split("/") if s]
        if segs and _YT_ID_RE.match(segs[0]):
            return segs[0]
        return None
    q = dict(parse_qsl(parsed.query))
    v = q.get("v")
    if v and _YT_ID_RE.match(v):
        return v
    segs = [s for s in (parsed.path or "").split("/") if s]
    if len(segs) >= 2 and segs[0] in ("shorts", "live", "embed", "v") and _YT_ID_RE.match(segs[1]):
        return segs[1]
    return None


def _extract_bilibili_id(parsed, full_url: str) -> Optional[str]:
    bv = _BILI_BV_RE.search(full_url)
    if bv:
        return bv.group(1)
    av = _BILI_AV_RE.search(parsed.path or "")
    if av:
        return av.group(1)
    ep = _BILI_EP_RE.search(parsed.path or "")
    if ep:
        return ep.group(1)
    return None


def _extract_douyin_id(parsed) -> Optional[str]:
    segs = [s for s in (parsed.path or "").split("/") if s]
    if len(segs) >= 2 and segs[0] in ("video", "note") and segs[1].isdigit():
        return segs[1]
    if len(segs) >= 3 and segs[0] == "share" and segs[1] in ("video", "note", "slides") and segs[2].isdigit():
        return segs[2]
    q = dict(parse_qsl(parsed.query))
    modal_id = q.get("modal_id")
    if modal_id and modal_id.isdigit():
        return modal_id
    return None


def _extract_xhs_id(parsed) -> Optional[str]:
    segs = [s for s in (parsed.path or "").split("/") if s]
    if not segs:
        return None
    if segs[0] == "explore" and len(segs) >= 2 and _XHS_HEX_RE.match(segs[1]):
        return segs[1]
    if segs[0] == "discovery" and len(segs) >= 3 and segs[1] == "item" and _XHS_HEX_RE.match(segs[2]):
        return segs[2]
    if segs[0] == "user" and len(segs) >= 4 and segs[1] == "profile" and _XHS_HEX_RE.match(segs[3]):
        return segs[3]
    return None


def _extract_kuaishou_id(parsed) -> Optional[str]:
    segs = [s for s in (parsed.path or "").split("/") if s]
    if len(segs) >= 2 and segs[0] in ("short-video", "photo"):
        return segs[1]
    if len(segs) >= 3 and segs[0] == "fw" and segs[1] == "photo":
        return segs[2]
    q = dict(parse_qsl(parsed.query))
    if q.get("photoId"):
        return q["photoId"]
    return None


def _extract_x_id(parsed) -> Optional[str]:
    segs = [s for s in (parsed.path or "").split("/") if s]
    for idx, seg in enumerate(segs):
        if seg in ("status", "article") and idx + 1 < len(segs) and segs[idx + 1].isdigit():
            return segs[idx + 1]
    return None


def _extract_wechat_id(parsed) -> Optional[str]:
    q = dict(parse_qsl(parsed.query))
    if q.get("sn"):
        return f"wx_{q['sn'][:16]}"
    segs = [s for s in (parsed.path or "").split("/") if s]
    if len(segs) >= 2 and segs[0] == "s":
        return f"wx_{segs[1][:24]}"
    return None


def _extract_tiktok_id(parsed) -> Optional[str]:
    segs = [s for s in (parsed.path or "").split("/") if s]
    for idx, seg in enumerate(segs):
        if seg in ("video", "photo") and idx + 1 < len(segs) and segs[idx + 1].isdigit():
            return segs[idx + 1]
    return None


def resolve_link(raw_text: str) -> Dict[str, Any]:
    """解析任意输入（纯链接或分享文案），返回统一路由结构。

    返回字段：{url, canonical_url, platform, kind, label, video_id}
    platform: bilibili | douyin | xiaohongshu | youtube | kuaishou | x | tiktok | hls | direct | generic
    kind: page | hls | file
    """
    extracted = extract_first_url(raw_text)
    if not extracted:
        raise ValueError("未检测到有效的 HTTP(S) 链接，请粘贴完整网址或 App 分享文案。")

    canonical_url = canonicalize_url(extracted)
    parsed = urlparse(canonical_url)
    if not _is_valid_http_url(canonical_url):
        raise ValueError("链接格式无效，请提供合法的 HTTP(S) 网址。")

    host = (parsed.hostname or "").lower()
    path_lower = (parsed.path or "").lower()

    platform = "generic"
    kind = "page"
    label = "通用网页视频"
    video_id: Optional[str] = None

    # 与工作台预览一致，明确的流或文件链接优先于网站名称。
    name = parsed.path.rsplit("/", 1)[-1]
    stem, dot, ext = name.rpartition(".")
    ext = ext.lower()
    if path_lower.endswith(".m3u8") or re.search(r"\.m3u8(?:$|[?&#])", parsed.query, re.I):
        platform, kind, label = "hls", "hls", "HLS 流媒体 (M3U8)"
        video_id = stem or name or None
    elif dot and (ext in _DIRECT_MEDIA_EXTS or ext in _IMAGE_EXTS):
        platform = "direct"
        kind = "image" if ext in _IMAGE_EXTS else "file"
        label = f"{ext.upper()} 图片直链" if kind == "image" else f"{ext.upper()} 媒体直链"
        video_id = stem or None
    elif _host_matches(host, "bilibili.com") or host in BILIBILI_SHORT_HOSTS:
        platform = "bilibili"
        label = "哔哩哔哩视频"
        video_id = _extract_bilibili_id(parsed, canonical_url)
    elif _host_matches(host, "douyin.com") or _host_matches(host, "iesdouyin.com"):
        platform = "douyin"
        is_dy_note = any(seg in ("note", "slides") for seg in (parsed.path or "").split("/"))
        label = "抖音图文" if is_dy_note else "抖音视频"
        video_id = _extract_douyin_id(parsed)
    elif _host_matches(host, "mp.weixin.qq.com"):
        platform = "wechat"
        label = "微信公众号图文"
        video_id = _extract_wechat_id(parsed)
    elif (
        _host_matches(host, "xiaohongshu.com")
        or _host_matches(host, "xhslink.com")
        or _host_matches(host, "rednote.com")
    ):
        platform = "xiaohongshu"
        label = "小红书笔记"
        video_id = _extract_xhs_id(parsed)
    elif (
        _host_matches(host, "youtube.com")
        or host == "youtu.be"
        or _host_matches(host, "youtube-nocookie.com")
    ):
        platform = "youtube"
        label = "YouTube 视频"
        video_id = _extract_youtube_id(parsed)
    elif _host_matches(host, "kuaishou.com") or _host_matches(host, "chenzhongtech.com"):
        platform = "kuaishou"
        label = "快手视频"
        video_id = _extract_kuaishou_id(parsed)
    elif any(_host_matches(host, domain) for domain in ("x.com", "twitter.com", "vxtwitter.com", "fxtwitter.com")):
        platform = "x"
        label = "X 视频"
        video_id = _extract_x_id(parsed)
    elif _host_matches(host, "tiktok.com"):
        platform = "tiktok"
        label = "TikTok 视频"
        video_id = _extract_tiktok_id(parsed)

    return {
        "url": extracted,
        "canonical_url": canonical_url,
        "platform": platform,
        "kind": kind,
        "label": label,
        "video_id": video_id,
    }


def _parse_timestamp(raw: str) -> float:
    text = raw.strip()
    if not text:
        raise ValueError("时间点不能为空")
    if text.startswith("-") or text.startswith("+"):
        raise ValueError(f"时间点不能带正负号: {raw}")

    parts = text.split(":")
    if len(parts) == 1:
        try:
            value = float(parts[0])
        except ValueError as exc:
            raise ValueError(f"无效的秒数格式: {raw}") from exc
        if value < 0 or value != value or value == float("inf"):
            raise ValueError(f"时间点必须为非负有限数值: {raw}")
        return value

    if len(parts) == 2:
        try:
            minutes = int(parts[0])
            seconds = float(parts[1])
        except ValueError as exc:
            raise ValueError(f"无效的 MM:SS 时间格式: {raw}") from exc
        if minutes < 0 or seconds < 0 or seconds >= 60 or seconds != seconds:
            raise ValueError(f"无效的 MM:SS 时间值: {raw}")
        return minutes * 60.0 + seconds

    if len(parts) == 3:
        try:
            hours = int(parts[0])
            minutes = int(parts[1])
            seconds = float(parts[2])
        except ValueError as exc:
            raise ValueError(f"无效的 HH:MM:SS 时间格式: {raw}") from exc
        if (
            hours < 0
            or minutes < 0
            or minutes >= 60
            or seconds < 0
            or seconds >= 60
            or seconds != seconds
        ):
            raise ValueError(f"无效的 HH:MM:SS 时间值: {raw}")
        return hours * 3600.0 + minutes * 60.0 + seconds

    raise ValueError(f"时间格式仅支持 秒 / MM:SS / HH:MM:SS: {raw}")


def parse_section(section: Optional[str]) -> Optional[Tuple[float, Optional[float]]]:
    """解析时间段字符串，如 '10:00-25:00'、'1:02:30-1:15:00'、'60-180'、'10:00-'。

    返回 (start_sec, end_sec)（end_sec 可为 None 表示到结尾）；空输入返回 None；非法输入抛 ValueError。
    """
    if section is None:
        return None
    text = str(section).strip()
    if not text:
        return None
    if text.startswith("*"):
        text = text[1:].strip()

    # 统一常见横杠/波浪分隔符
    normalized = re.sub(r"[–—~～]", "-", text)
    if normalized.startswith("-"):
        raise ValueError(f"时间段必须包含有效的起始时间: {section}")

    parts = normalized.split("-")
    if len(parts) != 2:
        raise ValueError(f"时间段格式无效（示例：10:00-25:00 或 10:00-）: {section}")

    start_raw, end_raw = parts[0].strip(), parts[1].strip()
    if not start_raw:
        raise ValueError(f"时间段缺少起始时间: {section}")

    start_sec = _parse_timestamp(start_raw)
    if start_sec < 0:
        raise ValueError(f"起始时间不能为负数: {section}")

    if not end_raw:
        return (start_sec, None)

    end_sec = _parse_timestamp(end_raw)
    if end_sec <= start_sec:
        raise ValueError(f"结束时间必须大于开始时间: {section}")

    return (start_sec, end_sec)


def format_section_tag(section: Optional[str]) -> str:
    """将时间段转换为安全的文件名后缀标签（无时间段时返回空串）。"""
    parsed = parse_section(section)
    if not parsed:
        return ""
    start, end = parsed
    start_s = f"{start:g}".replace(".", "p")
    end_s = f"{end:g}".replace(".", "p") if end is not None else "end"
    return f"sec_{start_s}_{end_s}"


def ytdlp_download_ranges(section: Optional[str]) -> Optional[Callable[..., Any]]:
    """构造 yt-dlp `download_ranges` 回调；无时间段时返回 None。"""
    parsed = parse_section(section)
    if parsed is None:
        return None
    start, end = parsed
    end_val = end if end is not None else float("inf")
    try:
        from yt_dlp.utils import download_range_func

        return download_range_func(None, [(start, end_val)])
    except Exception:
        def _fallback_ranges(_info_dict: Any, _ydl: Any):
            return [{"start_time": start, "end_time": end_val}]

        return _fallback_ranges
