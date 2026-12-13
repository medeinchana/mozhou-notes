"""多平台图文帖子与长文抓取引擎（小红书无水印原图+实况图 / 抖音无水印图集 / 微信公众号·X·通用网页长文）。

融合开源社区验证规则与工程防呆设计：
1. 二进制文件头（Magic Bytes）真格式识别（JPG / PNG / GIF / WebP / HEIC / AVIF / MP4），拒绝 HTTP 200 HTML 假图片；
2. 小红书 `sns-webpic*.xhscdn.com/...!nd_dft_...` -> `sns-img-qc.xhscdn.com/<fileId>` 无损原图还原 + 七牛云同尺寸 JPEG 兜底 + LivePhoto 实况视频流提取；
3. 抖音图集 `images[].url_list` 无水印 JPEG 优选（主动避开带水印的 `download_url_list`）+ 实况短视频提取；
4. 微信公众号 `#js_content`（`data-src` 懒加载大图）、X 长文（`.x-article-body` + 雪花 ID 日期推算）及通用 `<article>` 网页 DOM -> 结构化 Markdown 转换与插图本地化。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urljoin, urlparse

from bs4 import BeautifulSoup, NavigableString, Tag
import requests

from app.utils.path_helper import get_data_dir

logger = logging.getLogger(__name__)

_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

MAX_GALLERY_ITEM_BYTES = 120 * 1024 * 1024  # 单张原图或实况视频上限 120 MB
MAX_GALLERY_ITEMS = 60  # 单帖最多抓取 60 张图，防止异常大页面打爆磁盘
GALLERY_PARALLEL = 3
GALLERY_TRIES = 3

_SKIP_TAGS = frozenset({
    "script", "style", "noscript", "template", "button", "input", "select",
    "textarea", "form", "nav", "svg", "canvas", "object", "mpvoice",
    "mp-common-profile", "mp-miniprogram", "qqmusic", "iframe",
})
_BLOCK_TAGS = frozenset({
    "p", "div", "section", "article", "header", "footer", "aside",
    "figure", "main", "center", "dl", "dt", "dd", "address", "details", "summary",
})
_VALID_IMAGE_EXTS = frozenset({"jpg", "jpeg", "png", "gif", "webp", "heic", "avif"})


@dataclass
class GalleryItem:
    """图集或长文中的单张图片（及可选实况小视频）。"""

    url: str
    alt_url: Optional[str] = None
    live_url: Optional[str] = None
    caption: str = ""


@dataclass
class GalleryPost:
    """统一的多图帖子 / 图文长文结构。"""

    post_id: str
    platform: str
    title: str
    page_url: str
    referer: str
    items: List[GalleryItem] = field(default_factory=list)
    author: Optional[str] = None
    published_at: Optional[str] = None
    post_text: str = ""
    article_markdown: str = ""
    tags: List[str] = field(default_factory=list)
    media_kind: str = "gallery"  # "gallery" | "article"


@dataclass
class DownloadedGalleryItem:
    index: int
    image_path: Path
    live_path: Optional[Path] = None
    caption: str = ""


@dataclass
class DownloadedGallery:
    post: GalleryPost
    gallery_dir: Path
    items: List[DownloadedGalleryItem]
    total_bytes: int
    manifest_path: Path


# ======================================================================
# 1. Magic-Bytes 文件头格式校验与命名工具
# ======================================================================


def gallery_stem(index_zero_based: int, total: int) -> str:
    """第 k 张（0 起）文件名主干：01、02……超过 99 张时 001。"""
    width = max(2, len(str(max(1, total))))
    return f"{index_zero_based + 1:0{width}d}"


def detect_image_ext(head: bytes) -> Optional[str]:
    """按二进制文件头识别真实图片格式（免疫 `application/octet-stream` 与假 200 HTML 页）。"""
    if not head or len(head) < 6:
        return None
    if head[:3] == b"\xff\xd8\xff":
        return "jpg"
    if head[:4] == b"\x89PNG":
        return "png"
    if head[:4] == b"GIF8":
        return "gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        box_size = int.from_bytes(head[:4], "big")
        end = min(max(box_size, 12), len(head))
        major = head[8:12]
        compat_bytes = head[16:end] if end > 16 else b""
        compat_brands = {
            compat_bytes[i : i + 4]
            for i in range(0, len(compat_bytes) - 3, 4)
        }
        if major in (b"avif", b"avis"):
            return "avif"
        if major in (b"mif1", b"msf1") and (b"avif" in compat_brands or b"avis" in compat_brands):
            return "avif"
        if major in (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1"):
            return "heic"
    return None


def detect_video_ext(head: bytes) -> Optional[str]:
    """按二进制文件头识别 MP4 / MOV 实况视频。"""
    if head and len(head) >= 12 and head[4:8] == b"ftyp":
        # 排除同样基于 ISO BMFF ftyp 的静态图格式
        if detect_image_ext(head[:64]) is not None:
            return None
        return "mp4"
    return None


def existing_gallery_image(directory: Path, stem: str) -> Optional[Path]:
    """检查目标目录是否已存在同编号的非空完整图片（支持断点续下）。"""
    if not directory.is_dir():
        return None
    want_num = int(stem) if stem.isdigit() else None
    for entry in sorted(directory.iterdir()):
        if not entry.is_file():
            continue
        ext = entry.suffix.lower().lstrip(".")
        if ext not in _VALID_IMAGE_EXTS:
            continue
        entry_stem = entry.stem
        same = entry_stem == stem or (
            want_num is not None and entry_stem.isdigit() and int(entry_stem) == want_num
        )
        if same and entry.stat().st_size > 0:
            return entry
    return None


# ======================================================================
# 2. 小红书无水印原图、实况图与正文提取
# ======================================================================


def _host_ok(host: str, domain: str) -> bool:
    h = (host or "").lower().strip(".")
    d = domain.lower().strip(".")
    return h == d or h.endswith(f".{d}")


def xhs_original_image_url(shown_url: str) -> str:
    """将小红书展示缩略图（`sns-webpic-qc.xhscdn.com/<日期>/<签名>/<fileId>!nd_dft_...`）还原为无水印原图直链。"""
    raw = (shown_url or "").strip()
    if not raw:
        return raw
    try:
        parsed = urlparse(raw)
    except ValueError:
        return raw
    host = (parsed.hostname or "").lower()
    if not (_host_ok(host, "xhscdn.com") or _host_ok(host, "rednotecdn.com")):
        return raw
    parts = [seg for seg in (parsed.path or "").split("/") if seg]
    if len(parts) < 3 or not (8 <= len(parts[0]) <= 14) or not parts[0].isdigit():
        return raw
    tail = "/".join(parts[2:])
    file_id = tail.split("!", 1)[0].strip("/")
    if not file_id:
        return raw
    return f"https://sns-img-qc.xhscdn.com/{file_id}"


def _pick_xhs_live_stream(img_obj: Dict[str, Any]) -> Optional[str]:
    if not img_obj.get("livePhoto"):
        return None
    stream = img_obj.get("stream")
    if not isinstance(stream, dict):
        return None
    for codec in ("h264", "h265", "av1"):
        entries = stream.get(codec)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            master = entry.get("masterUrl")
            if isinstance(master, str) and master.startswith(("http://", "https://")):
                return master
            backups = entry.get("backupUrls")
            if isinstance(backups, list):
                for b_url in backups:
                    if isinstance(b_url, str) and b_url.startswith(("http://", "https://")):
                        return b_url
    return None


def extract_xhs_gallery_from_state(
    state: Dict[str, Any],
    note_id: Optional[str] = None,
    webpage_url: str = "",
) -> Optional[GalleryPost]:
    """从小红书 `window.__INITIAL_STATE__` 提取图文笔记无水印图集、实况流与完整正文。"""
    note_map = (state.get("note") or {}).get("noteDetailMap")
    if not isinstance(note_map, dict) or not note_map:
        return None

    entry: Optional[Dict[str, Any]] = None
    if note_id and isinstance(note_map.get(note_id), dict):
        entry = note_map[note_id]
    elif note_id:
        for val in note_map.values():
            if isinstance(val, dict) and isinstance(val.get("note"), dict):
                if str(val["note"].get("noteId") or "") == note_id:
                    entry = val
                    break
    else:
        for val in note_map.values():
            if isinstance(val, dict) and isinstance(val.get("note"), dict) and val["note"]:
                entry = val
                break

    if not entry or not isinstance(entry.get("note"), dict):
        return None

    note = entry["note"]
    if str(note.get("type") or "").lower() == "video":
        return None

    image_list = note.get("imageList")
    if not isinstance(image_list, list) or not image_list:
        return None

    items: List[GalleryItem] = []
    for idx, img in enumerate(image_list[:MAX_GALLERY_ITEMS], start=1):
        if not isinstance(img, dict):
            continue
        shown = (img.get("urlDefault") or "").strip()
        if not shown and isinstance(img.get("infoList"), list):
            for info in img["infoList"]:
                if isinstance(info, dict) and info.get("imageScene") == "WB_DFT" and info.get("url"):
                    shown = str(info["url"]).strip()
                    break
            if not shown:
                for info in img["infoList"]:
                    if isinstance(info, dict) and info.get("url"):
                        shown = str(info["url"]).strip()
                        break
        if not shown:
            shown = str(img.get("url") or "").strip()
        if not shown.startswith(("http://", "https://")):
            continue

        orig_url = xhs_original_image_url(shown)
        alt_url = f"{orig_url}?imageView2/2/format/jpg/q/95" if orig_url != shown else None
        live_url = _pick_xhs_live_stream(img)
        items.append(
            GalleryItem(
                url=orig_url,
                alt_url=alt_url,
                live_url=live_url,
                caption=f"图{idx:02d}",
            )
        )

    if not items:
        return None

    resolved_id = str(note.get("noteId") or note_id or hashlib.sha1(webpage_url.encode("utf-8")).hexdigest()[:12])
    raw_title = str(note.get("title") or "").strip()
    raw_desc = str(note.get("desc") or "").strip()
    if not raw_title:
        first_line = raw_desc.splitlines()[0].strip() if raw_desc else ""
        raw_title = first_line[:60] if first_line else f"小红书图文_{resolved_id[:8]}"

    user_obj = note.get("user") if isinstance(note.get("user"), dict) else {}
    author = user_obj.get("nickname") or user_obj.get("nickName")

    tags: List[str] = []
    for tag_item in note.get("tagList") or []:
        if isinstance(tag_item, dict):
            tname = str(tag_item.get("name") or "").strip()
            if tname and tname not in tags:
                tags.append(tname)

    published_at: Optional[str] = None
    raw_time = note.get("time") or note.get("lastUpdateTime")
    if isinstance(raw_time, (int, float)) and raw_time > 0:
        ts_sec = raw_time / 1000.0 if raw_time > 1e11 else float(raw_time)
        try:
            published_at = datetime.fromtimestamp(ts_sec, tz=timezone.utc).strftime("%Y-%m-%d")
        except (OSError, ValueError):
            published_at = None

    body_parts = []
    if raw_title:
        body_parts.append(f"# {raw_title}")
    if raw_desc:
        body_parts.append(raw_desc)
    if tags:
        body_parts.append("话题标签：" + " ".join(f"#{t}" for t in tags))

    return GalleryPost(
        post_id=resolved_id,
        platform="xiaohongshu",
        title=raw_title,
        page_url=webpage_url,
        referer="https://www.xiaohongshu.com/",
        items=items,
        author=str(author).strip() if author else None,
        published_at=published_at,
        post_text="\n\n".join(body_parts).strip(),
        tags=tags,
        media_kind="gallery",
    )


def extract_xhs_gallery_from_html_meta(
    html: str,
    note_id: Optional[str] = None,
    webpage_url: str = "",
) -> Optional[GalleryPost]:
    """小红书 SSR 页面未注入完整 `noteDetailMap` 时的 `<meta name="og:image">` 多图兜底提取。"""
    if not html or ("og:image" not in html and "xhscdn.com" not in html):
        return None
    soup = BeautifulSoup(html, "html.parser")
    if soup.find("meta", attrs={"name": "og:video"}) or soup.find("meta", attrs={"property": "og:video"}):
        return None
    og_type_tag = soup.find("meta", attrs={"name": "og:type"}) or soup.find("meta", attrs={"property": "og:type"})
    og_type = str((og_type_tag.get("content") if og_type_tag else "") or "").lower()
    if "video" in og_type:
        return None

    img_urls: List[str] = []
    for meta in soup.find_all("meta"):
        key = str(meta.get("name") or meta.get("property") or "").lower()
        if key == "og:image":
            content = str(meta.get("content") or "").strip()
            if content.startswith(("http://", "https://")) and content not in img_urls:
                img_urls.append(content)

    if not img_urls:
        return None

    items: List[GalleryItem] = []
    for idx, shown in enumerate(img_urls[:MAX_GALLERY_ITEMS], start=1):
        orig = xhs_original_image_url(shown)
        alt = f"{orig}?imageView2/2/format/jpg/q/95" if orig != shown else None
        items.append(GalleryItem(url=orig, alt_url=alt, caption=f"图{idx:02d}"))

    title_meta = soup.find("meta", attrs={"name": "og:title"}) or soup.find("meta", attrs={"property": "og:title"})
    raw_title = str((title_meta.get("content") if title_meta else "") or "").strip()
    raw_title = re.sub(r"\s*-\s*小红书\s*$", "", raw_title).strip()
    desc_meta = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
    raw_desc = str((desc_meta.get("content") if desc_meta else "") or "").strip()

    resolved_id = note_id or hashlib.sha1((webpage_url or raw_title).encode("utf-8")).hexdigest()[:12]
    if not raw_title:
        raw_title = (raw_desc.splitlines()[0][:60].strip() if raw_desc else "") or f"小红书图文_{resolved_id[:8]}"

    keywords_meta = soup.find("meta", attrs={"name": "keywords"})
    raw_kw = str((keywords_meta.get("content") if keywords_meta else "") or "")
    tags = [k.strip() for k in raw_kw.split(",") if k.strip() and k.strip() not in ("小红书", "RED")][:10]

    body_parts = [f"# {raw_title}"]
    if raw_desc:
        body_parts.append(raw_desc)
    return GalleryPost(
        post_id=resolved_id,
        platform="xiaohongshu",
        title=raw_title,
        page_url=webpage_url,
        referer="https://www.xiaohongshu.com/",
        items=items,
        post_text="\n\n".join(body_parts).strip(),
        tags=tags,
        media_kind="gallery",
    )


# ======================================================================
# 3. 抖音无水印图集（/note/<id> 或 aweme_detail.images）提取
# ======================================================================


def pick_douyin_gallery_image_url(img_obj: Dict[str, Any]) -> Optional[str]:
    """从抖音 `images[i].url_list` 挑选无水印 JPEG 原图（坚决不用带水印的 `download_url_list`）。"""
    url_list = img_obj.get("url_list")
    if not isinstance(url_list, list):
        return None
    valid = [str(u).strip() for u in url_list if isinstance(u, str) and u.strip().startswith(("http://", "https://"))]
    if not valid:
        return None
    for candidate in valid:
        path_part = candidate.split("?", 1)[0].lower()
        if "jpeg" in path_part or path_part.endswith(".jpg"):
            return candidate
    return valid[0]


def _pick_douyin_live_url(img_obj: Dict[str, Any]) -> Optional[str]:
    video_obj = img_obj.get("video")
    if not isinstance(video_obj, dict):
        return None
    play_addr = video_obj.get("play_addr")
    if not isinstance(play_addr, dict):
        return None
    url_list = play_addr.get("url_list")
    if not isinstance(url_list, list):
        return None
    valid = [str(u).strip() for u in url_list if isinstance(u, str) and u.strip().startswith(("http://", "https://"))]
    for candidate in valid:
        if "aweme/v1" not in candidate:
            return candidate
    return valid[0] if valid else None


def extract_douyin_gallery_from_detail(
    detail: Dict[str, Any],
    webpage_url: str,
    clean_title_fn: Optional[Callable[[str, str], str]] = None,
) -> Optional[GalleryPost]:
    """从抖音 `aweme_detail` / `item_list[0]` 提取无水印图集与文案。"""
    if not isinstance(detail, dict):
        return None
    aweme = detail.get("aweme_detail") if isinstance(detail.get("aweme_detail"), dict) else detail
    images = aweme.get("images")
    if not isinstance(images, list) or not images:
        images = aweme.get("image_infos")
    if not isinstance(images, list) or not images:
        return None

    items: List[GalleryItem] = []
    for idx, img in enumerate(images[:MAX_GALLERY_ITEMS], start=1):
        if not isinstance(img, dict):
            continue
        url = pick_douyin_gallery_image_url(img)
        if not url:
            continue
        # 若挑出的是 webp，额外提供首个备选地址
        url_list = [u for u in (img.get("url_list") or []) if isinstance(u, str) and u.startswith(("http://", "https://"))]
        alt_url = next((u for u in url_list if u != url), None)
        live_url = _pick_douyin_live_url(img)
        items.append(GalleryItem(url=url, alt_url=alt_url, live_url=live_url, caption=f"图{idx:02d}"))

    if not items:
        return None

    aweme_id = str(aweme.get("aweme_id") or "").strip()
    if not aweme_id:
        m = re.search(r"/(?:video|note|slides)/(\d+)", webpage_url or "")
        aweme_id = m.group(1) if m else hashlib.sha1((webpage_url or "dy").encode("utf-8")).hexdigest()[:12]

    raw_desc = str(aweme.get("desc") or "").strip()
    if clean_title_fn is not None:
        title = clean_title_fn(raw_desc, aweme_id)
    else:
        title = (raw_desc.splitlines()[0][:68].strip() if raw_desc else "") or f"抖音图文_{aweme_id}"

    author_obj = aweme.get("author") if isinstance(aweme.get("author"), dict) else {}
    author = author_obj.get("nickname")

    tags = re.findall(r"#([^\s#@]+)", raw_desc)
    dedup_tags: List[str] = []
    for t in tags:
        if t not in dedup_tags:
            dedup_tags.append(t)

    published_at: Optional[str] = None
    ctime = aweme.get("create_time")
    if isinstance(ctime, (int, float)) and ctime > 0:
        try:
            published_at = datetime.fromtimestamp(float(ctime), tz=timezone.utc).strftime("%Y-%m-%d")
        except (OSError, ValueError):
            published_at = None

    body_parts = [f"# {title}"]
    if raw_desc and raw_desc != title:
        body_parts.append(raw_desc)

    return GalleryPost(
        post_id=aweme_id,
        platform="douyin",
        title=title,
        page_url=webpage_url or f"https://www.douyin.com/note/{aweme_id}",
        referer="https://www.douyin.com/",
        items=items,
        author=str(author).strip() if author else None,
        published_at=published_at,
        post_text="\n\n".join(body_parts).strip(),
        tags=dedup_tags[:12],
        media_kind="gallery",
    )


# ======================================================================
# 4. 微信公众号 / X 长文 / 通用网页文章 DOM -> Markdown + 配图提取
# ======================================================================


def x_big_image_url(raw_url: str) -> str:
    """将 X / Twitter `pbs.twimg.com/media/` 图片提升为 `large` 大图规格。"""
    if "pbs.twimg.com/media/" not in (raw_url or ""):
        return raw_url
    base_path = raw_url.split("?", 1)[0]
    if re.search(r"\.[A-Za-z0-9]{2,5}$", base_path):
        return f"{base_path}?name=large"
    # 尝试从 query 读取 format=jpg/png
    parsed = urlparse(raw_url)
    fmt = dict(parse_qsl(parsed.query)).get("format") or "jpg"
    return f"{base_path}?format={fmt}&name=large"


def x_snowflake_date(url_or_path: str) -> str:
    """从 X / Twitter status 或 article 雪花 ID 推算发布日期（2010-11-04 纪元）。"""
    m = re.search(r"/(?:status|article)/(\d{15,})", url_or_path or "")
    if not m:
        return ""
    try:
        snowflake = int(m.group(1))
        ms = (snowflake >> 22) + 1288834974657
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
    except (ValueError, OSError):
        return ""


def _apply_draftjs_inline_styles(text: str, style_ranges: Any, entity_ranges: Any, entity_lookup: Dict[str, Dict[str, Any]]) -> str:
    """对 X Article Draft.js 单段文本应用粗体、斜体、行内代码与超链接样式。"""
    if not text:
        return ""
    raw_styles = style_ranges if isinstance(style_ranges, list) else []
    raw_entities = entity_ranges if isinstance(entity_ranges, list) else []
    if not raw_styles and not raw_entities:
        return text

    # 若整段都是 Bold（X 长文极其常见），直接整段加粗最稳妥干净
    stripped = text.strip()
    if stripped and not raw_entities:
        for sr in raw_styles:
            if (
                isinstance(sr, dict)
                and str(sr.get("style") or "").lower() == "bold"
                and int(sr.get("offset") or 0) <= text.find(stripped)
                and int(sr.get("offset") or 0) + int(sr.get("length") or 0) >= text.find(stripped) + len(stripped)
            ):
                return f"**{stripped}**"

    # 处理超链接实体（按偏移从后往前替换，避免索引漂移）
    chars = list(text)
    spans: List[Tuple[int, int, str]] = []
    for er in raw_entities:
        if not isinstance(er, dict):
            continue
        ent = entity_lookup.get(str(er.get("key")))
        if not isinstance(ent, dict):
            continue
        etype = str(ent.get("type") or "").upper()
        edata = ent.get("data") if isinstance(ent.get("data"), dict) else {}
        url = str(edata.get("url") or edata.get("href") or "").strip()
        if etype == "LINK" and url.startswith(("http://", "https://")):
            off = max(0, int(er.get("offset") or 0))
            ln = max(0, int(er.get("length") or 0))
            if ln > 0 and off < len(chars):
                label = "".join(chars[off : off + ln]).strip()
                if label:
                    spans.append((off, min(len(chars), off + ln), f"[{label}]({url})"))

    if spans:
        spans.sort(key=lambda x: x[0], reverse=True)
        last_start = len(chars) + 1
        for start, end, rep in spans:
            if end <= last_start:
                chars[start:end] = list(rep)
                last_start = start
    return "".join(chars)


def extract_x_from_fxtwitter_payload(
    payload: Dict[str, Any],
    webpage_url: str,
) -> Tuple[Optional[GalleryPost], Optional[Dict[str, Any]]]:
    """解析 `api.fxtwitter.com` 返回的推文 JSON：
    - 若包含 X 长文 (`tweet.article`)、多图 (`tweet.media.photos`) 或长推文且无视频，返回 `(GalleryPost, None)`；
    - 若为视频推文 (`tweet.media.videos`)，返回 `(None, video_meta_dict)` 供视频下载器直拉 `video.twimg.com`。
    """
    if not isinstance(payload, dict):
        return None, None
    tweet = payload.get("tweet")
    if not isinstance(tweet, dict):
        return None, None

    tweet_id = str(tweet.get("id") or "").strip()
    author_obj = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
    screen_name = str(author_obj.get("screen_name") or "").strip()
    display_name = str(author_obj.get("name") or "").strip()
    author = f"{display_name} (@{screen_name})" if display_name and screen_name else (display_name or (f"@{screen_name}" if screen_name else None))

    created_ts = tweet.get("created_timestamp")
    published_at = ""
    if isinstance(created_ts, (int, float)) and created_ts > 0:
        try:
            published_at = datetime.fromtimestamp(float(created_ts), tz=timezone.utc).strftime("%Y-%m-%d")
        except (OSError, ValueError):
            published_at = ""
    if not published_at:
        published_at = x_snowflake_date(webpage_url)

    # 1. X 长文章 (`tweet.article` Draft.js 完整富文本 + MARKDOWN 指令块 + MEDIA 原图)
    article = tweet.get("article")
    if isinstance(article, dict) and isinstance(article.get("content"), dict):
        art_title = str(article.get("title") or "").strip() or f"X长文_{tweet_id or 'post'}"
        content = article["content"]
        blocks = content.get("blocks") if isinstance(content.get("blocks"), list) else []
        raw_emap = content.get("entityMap")
        entity_lookup: Dict[str, Dict[str, Any]] = {}
        if isinstance(raw_emap, list):
            for entry in raw_emap:
                if isinstance(entry, dict) and "key" in entry and isinstance(entry.get("value"), dict):
                    entity_lookup[str(entry["key"])] = entry["value"]
        elif isinstance(raw_emap, dict):
            for k, val in raw_emap.items():
                if isinstance(val, dict):
                    entity_lookup[str(k)] = val.get("value") if isinstance(val.get("value"), dict) else val

        media_by_id: Dict[str, str] = {}
        for me in article.get("media_entities") or []:
            if not isinstance(me, dict):
                continue
            mid = str(me.get("media_id") or "").strip()
            minfo = me.get("media_info") if isinstance(me.get("media_info"), dict) else {}
            orig_url = str(minfo.get("original_img_url") or "").strip()
            if mid and orig_url.startswith(("http://", "https://")):
                media_by_id[mid] = x_big_image_url(orig_url)

        items: List[GalleryItem] = []
        img_url_to_idx: Dict[str, int] = {}

        def _reg_img(u: str, cap: str) -> int:
            clean_u = x_big_image_url(u)
            if clean_u not in img_url_to_idx:
                idx = len(items)
                img_url_to_idx[clean_u] = idx
                items.append(GalleryItem(url=clean_u, caption=cap or f"配图{idx + 1:02d}"))
            return img_url_to_idx[clean_u]

        cover_media = article.get("cover_media") if isinstance(article.get("cover_media"), dict) else {}
        cover_info = cover_media.get("media_info") if isinstance(cover_media.get("media_info"), dict) else {}
        cover_orig = str(cover_info.get("original_img_url") or "").strip()
        md_lines: List[str] = []
        if cover_orig.startswith(("http://", "https://")):
            c_idx = _reg_img(cover_orig, "文章封面图")
            md_lines.append(f"![文章封面图](__MOZHOU_IMG_{c_idx}__)")

        ordered_counter = 0
        for blk in blocks:
            if not isinstance(blk, dict):
                continue
            btype = str(blk.get("type") or "unstyled")
            btext = str(blk.get("text") or "")
            if btype != "ordered-list-item":
                ordered_counter = 0

            if btype == "atomic":
                for er in blk.get("entityRanges") or []:
                    if not isinstance(er, dict):
                        continue
                    ent = entity_lookup.get(str(er.get("key")))
                    if not isinstance(ent, dict):
                        continue
                    etype = str(ent.get("type") or "").upper()
                    edata = ent.get("data") if isinstance(ent.get("data"), dict) else {}
                    if etype == "MARKDOWN":
                        md_snippet = str(edata.get("markdown") or "").strip()
                        if md_snippet:
                            md_lines.append(md_snippet)
                    elif etype == "MEDIA":
                        for mitem in edata.get("mediaItems") or []:
                            if not isinstance(mitem, dict):
                                continue
                            mid = str(mitem.get("mediaId") or "").strip()
                            murl = media_by_id.get(mid)
                            if murl and len(items) < MAX_GALLERY_ITEMS:
                                i_idx = _reg_img(murl, f"正文插图{len(items) + 1:02d}")
                                md_lines.append(f"![正文插图{i_idx + 1:02d}](__MOZHOU_IMG_{i_idx}__)")
                    elif etype == "TWEET":
                        ref_tid = str(edata.get("tweetId") or "").strip()
                        if ref_tid:
                            md_lines.append(f"> 引用推文：https://x.com/i/status/{ref_tid}")
                    elif etype == "DIVIDER":
                        md_lines.append("---")
                continue

            styled_txt = _apply_draftjs_inline_styles(
                btext,
                blk.get("inlineStyleRanges"),
                blk.get("entityRanges"),
                entity_lookup,
            ).strip()
            if not styled_txt:
                continue

            if btype == "header-one":
                md_lines.append(f"## {styled_txt.strip('*')}")
            elif btype == "header-two":
                md_lines.append(f"### {styled_txt.strip('*')}")
            elif btype == "header-three":
                md_lines.append(f"#### {styled_txt.strip('*')}")
            elif btype == "blockquote":
                md_lines.append("\n".join(f"> {ln}" for ln in styled_txt.splitlines()))
            elif btype == "unordered-list-item":
                md_lines.append(f"- {styled_txt}")
            elif btype == "ordered-list-item":
                ordered_counter += 1
                md_lines.append(f"{ordered_counter}. {styled_txt}")
            elif btype == "code-block":
                md_lines.append(f"```\n{btext.rstrip()}\n```")
            else:
                md_lines.append(styled_txt)

        # 将未被 atomic 引用到的剩余 media_entities 也纳入下载列表，防止漏图
        for mid, murl in media_by_id.items():
            if murl not in img_url_to_idx and len(items) < MAX_GALLERY_ITEMS:
                _reg_img(murl, f"附图{len(items) + 1:02d}")

        article_md = "\n\n".join(md_lines).strip()
        readable_md = re.sub(
            r"!\[([^\]]*)\]\(__MOZHOU_IMG_(\d+)__\)",
            lambda m: f"[配图 {int(m.group(2)) + 1:02d}：{m.group(1) or '正文插图'}]",
            article_md,
        )
        tweet_intro = str(tweet.get("text") or "").strip()
        tweet_intro = re.sub(r"https?://(?:x|twitter)\.com/\S*article/\S+", "", tweet_intro).strip()

        meta_bits = [x for x in (f"作者：{author}" if author else "", f"发布日期：{published_at}" if published_at else "") if x]
        meta_str = f"（{' · '.join(meta_bits)}）" if meta_bits else ""
        intro_block = f"> 推文导语：{tweet_intro}\n\n" if tweet_intro else ""
        post_text = f"# {art_title}{meta_str}\n\n{intro_block}{readable_md}".strip()

        return (
            GalleryPost(
                post_id=tweet_id or str(article.get("id") or "x_article"),
                platform="x",
                title=art_title,
                page_url=tweet.get("url") or webpage_url,
                referer="https://x.com/",
                items=items,
                author=author,
                published_at=published_at or None,
                post_text=post_text,
                article_markdown=article_md,
                media_kind="article",
            ),
            None,
        )

    # 2. 检查是否包含视频流 (`tweet.media.videos`)
    media_obj = tweet.get("media") if isinstance(tweet.get("media"), dict) else {}
    videos = media_obj.get("videos") if isinstance(media_obj.get("videos"), list) else []
    if videos:
        v0 = videos[0] if isinstance(videos[0], dict) else {}
        v_url = str(v0.get("url") or "").strip()
        if v_url.startswith(("http://", "https://")):
            raw_txt = str(tweet.get("text") or "").strip()
            clean_t = (raw_txt.splitlines()[0][:68].strip() if raw_txt else "") or f"X视频_{tweet_id}"
            return (
                None,
                {
                    "id": tweet_id or hashlib.sha1(webpage_url.encode("utf-8")).hexdigest()[:12],
                    "title": clean_t,
                    "description": raw_txt,
                    "video_url": v_url,
                    "duration": float(v0.get("duration") or 0.0),
                    "thumbnail": v0.get("thumbnail_url"),
                    "uploader": author,
                    "webpage_url": tweet.get("url") or webpage_url,
                },
            )

    # 3. 多图推文 (`tweet.media.photos`) 或纯文字长推文
    photos = media_obj.get("photos") if isinstance(media_obj.get("photos"), list) else []
    raw_txt = str(tweet.get("text") or "").strip()
    if not photos and len(raw_txt) < 20:
        return None, None

    items = []
    for idx, ph in enumerate(photos[:MAX_GALLERY_ITEMS], start=1):
        if isinstance(ph, dict) and str(ph.get("url") or "").startswith(("http://", "https://")):
            items.append(GalleryItem(url=x_big_image_url(str(ph["url"])), caption=f"图{idx:02d}"))

    first_line = raw_txt.splitlines()[0].strip() if raw_txt else ""
    first_line = re.sub(r"https?://t\.co/\S+", "", first_line).strip()
    title = first_line[:68] or f"X推文_{tweet_id or 'post'}"
    tags = re.findall(r"#([^\s#@]+)", raw_txt)

    return (
        GalleryPost(
            post_id=tweet_id or hashlib.sha1(webpage_url.encode("utf-8")).hexdigest()[:12],
            platform="x",
            title=title,
            page_url=tweet.get("url") or webpage_url,
            referer="https://x.com/",
            items=items,
            author=author,
            published_at=published_at or None,
            post_text=f"# {title}\n\n{raw_txt}".strip(),
            tags=list(dict.fromkeys(tags))[:10],
            media_kind="gallery" if items else "article",
        ),
        None,
    )


def fetch_x_via_fxtwitter(
    url: str,
    *,
    proxy: Optional[str] = None,
) -> Tuple[Optional[GalleryPost], Optional[Dict[str, Any]]]:
    """通过公开 `api.fxtwitter.com` 免登录、免代理高速提取 X 长文、多图推文或视频直链。"""
    parsed = urlparse(url.strip())
    m = re.search(r"/(?:status|article)/(\d{12,})", parsed.path or "")
    if not m:
        return None, None
    status_id = m.group(1)
    api_url = f"https://api.fxtwitter.com/status/{status_id}"
    proxies = {"http": proxy, "https": proxy} if proxy else None
    resp = requests.get(
        api_url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; MozhouNotes/1.1)"},
        proxies=proxies,
        timeout=(8, 20),
    )
    if resp.status_code != 200:
        return None, None
    payload = resp.json()
    return extract_x_from_fxtwitter_payload(payload, url)


def _is_hidden_tag(tag: Tag) -> bool:
    if tag.has_attr("hidden") or str(tag.get("aria-hidden") or "").lower() == "true":
        return True
    style = str(tag.get("style") or "").lower().replace(" ", "")
    if "display:none" in style or "visibility:hidden" in style:
        # 注意：微信公众号正文 `#js_content` 初始常带 `visibility: hidden` 防闪烁，根节点本身在外部豁免
        return True
    return False


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\u00a0", " ")).strip()


def _escape_md_inline(text: str) -> str:
    return re.sub(r"([\\`*_\[\]])", r"\\\1", text)


class _DomMarkdownConverter:
    """将微信公众号 / X 长文 / 通用网页正文 DOM 转换为结构化 Markdown 并收集正文大图。"""

    def __init__(self, base_url: str, skip_node: Optional[Tag] = None):
        self.base_url = base_url
        self.skip_node = skip_node
        self.images: List[GalleryItem] = []
        self._img_index: Dict[str, int] = {}

    def convert(self, root: Tag) -> str:
        raw_md = self._blocks(root, root_exempt=True)
        cleaned = raw_md.replace("\u00a0", " ")
        cleaned = re.sub(r"^[ \t]+$", "", cleaned, flags=re.MULTILINE)
        cleaned = re.sub(r" {2}\n(?=\n)", "\n", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        cleaned = re.sub(r"\*\*\s*\*\*", "", cleaned)
        return cleaned.strip()

    def _register_image(self, el: Tag) -> str:
        raw = (
            el.get("data-src")
            or el.get("data-original")
            or el.get("data-actualsrc")
            or el.get("data-lazy-src")
            or el.get("src")
            or ""
        )
        raw = str(raw).strip()
        if not raw or raw.startswith("data:"):
            return ""

        # 过滤小于 40px 的表情/小图标/1px 占位图（公众号懒加载真实宽度在 data-w）
        for attr in ("data-w", "width", "height"):
            val = str(el.get(attr) or "").strip().rstrip("px")
            if val.isdigit() and 0 < int(val) < 40:
                return ""

        full_url = x_big_image_url(urljoin(self.base_url, raw))
        if not full_url.startswith(("http://", "https://")):
            return ""

        alt = _clean_text(str(el.get("alt") or el.get("data-caption") or ""))
        if full_url not in self._img_index:
            if len(self.images) >= MAX_GALLERY_ITEMS:
                return ""
            idx = len(self.images)
            self._img_index[full_url] = idx
            self.images.append(GalleryItem(url=full_url, caption=alt or f"配图{idx + 1:02d}"))
        idx = self._img_index[full_url]
        safe_alt = _escape_md_inline(alt or f"配图{idx + 1:02d}")
        return f"\n\n![{safe_alt}](__MOZHOU_IMG_{idx}__)\n\n"

    def _inline(self, node: Tag, *, bold: bool = False, em: bool = False, code: bool = False) -> str:
        out: List[str] = []
        for child in node.children:
            if isinstance(child, NavigableString):
                s = str(child)
                if code:
                    out.append(s)
                else:
                    out.append(_escape_md_inline(re.sub(r"\s+", " ", s)))
                continue
            if not isinstance(child, Tag):
                continue
            name = (child.name or "").lower()
            if name in _SKIP_TAGS or child is self.skip_node or _is_hidden_tag(child):
                continue
            if name == "br":
                out.append("  \n")
                continue
            if name == "img":
                out.append(self._register_image(child))
                continue
            if name in _BLOCK_TAGS or re.fullmatch(r"h[1-6]|ul|ol|li|blockquote|pre|table|hr", name):
                blk = self._blocks(child).strip()
                if blk:
                    out.append(f"\n\n{blk}\n\n")
                continue

            style_attr = str(child.get("style") or "").lower()
            is_bold_style = bool(re.search(r"font-weight\s*:\s*(bold|[6-9]00)", style_attr))
            if (name in ("strong", "b") or is_bold_style) and not bold:
                inner = self._inline(child, bold=True, em=em, code=code)
                out.append(self._wrap("**", inner))
                continue
            if name in ("em", "i") and not em:
                inner = self._inline(child, bold=bold, em=True, code=code)
                out.append(self._wrap("*", inner))
                continue
            if name in ("del", "s", "strike"):
                inner = self._inline(child, bold=bold, em=em, code=code)
                out.append(self._wrap("~~", inner))
                continue
            if name in ("code", "kbd"):
                inner = self._inline(child, bold=bold, em=em, code=True).strip()
                if not inner:
                    continue
                out.append(f"`` {inner} ``" if "`" in inner else f"`{inner}`")
                continue
            if name == "a":
                href = urljoin(self.base_url, str(child.get("href") or "").strip())
                inner = self._inline(child, bold=bold, em=em, code=code)
                if not inner.strip():
                    continue
                if not href.startswith(("http://", "https://")) or "![" in inner or "__MOZHOU_IMG_" in inner:
                    out.append(inner)
                else:
                    safe_href = href.replace(")", "%29")
                    out.append(f"[{inner.strip()}]({safe_href})")
                continue
            out.append(self._inline(child, bold=bold, em=em, code=code))
        return "".join(out)

    @staticmethod
    def _wrap(marker: str, text: str) -> str:
        stripped = text.strip()
        if not stripped or "__MOZHOU_IMG_" in stripped:
            return text
        lead = text[: len(text) - len(text.lstrip())]
        tail = text[len(text.rstrip()) :]
        return f"{lead}{marker}{stripped}{marker}{tail}"

    def _blocks(self, node: Tag, *, root_exempt: bool = False) -> str:
        parts: List[str] = []
        buf: List[str] = []

        def flush() -> None:
            if not buf:
                return
            joined = "".join(buf)
            joined = re.sub(r"[ \t]+\n", lambda m: m.group(0) if m.group(0).endswith("  \n") else "\n", joined).strip()
            if joined:
                parts.append(joined)
            buf.clear()

        for child in node.children:
            if isinstance(child, NavigableString):
                s = _escape_md_inline(re.sub(r"\s+", " ", str(child)))
                if s.strip() or (buf and s == " "):
                    buf.append(s)
                continue
            if not isinstance(child, Tag):
                continue
            name = (child.name or "").lower()
            if name in _SKIP_TAGS or child is self.skip_node:
                continue
            if not root_exempt and _is_hidden_tag(child):
                continue
            if name == "img":
                flush()
                img_md = self._register_image(child).strip()
                if img_md:
                    parts.append(img_md)
                continue
            h_match = re.fullmatch(r"h([1-6])", name)
            if h_match:
                flush()
                level = min(4, max(2, int(h_match.group(1))))
                heading_txt = re.sub(r"\s*\n\s*", " ", self._inline(child)).strip()
                if heading_txt:
                    parts.append(f"{'#' * level} {heading_txt}")
                continue
            if name in ("ul", "ol"):
                flush()
                lst = self._list(child, ordered=(name == "ol"))
                if lst:
                    parts.append(lst)
                continue
            if name == "blockquote":
                flush()
                quote_body = self._blocks(child).strip()
                if quote_body:
                    quoted = "\n".join(f"> {ln}" if ln.strip() else ">" for ln in quote_body.splitlines())
                    parts.append(quoted)
                continue
            if name == "pre":
                flush()
                code_el = child.find("code")
                lang = ""
                for cls in (code_el.get("class") if code_el else child.get("class")) or []:
                    m = re.search(r"language-([\w+-]+)", str(cls))
                    if m:
                        lang = m.group(1)
                        break
                code_text = child.get_text().rstrip("\n")
                if code_text.strip():
                    fence = "~~~" if "```" in code_text else "```"
                    parts.append(f"{fence}{lang}\n{code_text}\n{fence}")
                continue
            if name == "hr":
                flush()
                parts.append("---")
                continue
            if name == "table":
                flush()
                tbl = self._table(child)
                if tbl:
                    parts.append(tbl)
                continue
            if name == "figcaption":
                flush()
                cap = self._inline(child).strip().replace("*", "")
                if cap:
                    parts.append(f"*{cap}*")
                continue
            if name in _BLOCK_TAGS or name == "li":
                flush()
                sub = self._blocks(child).strip()
                if sub:
                    parts.append(sub)
                continue
            buf.append(self._inline(child))

        flush()
        return "\n\n".join(parts)

    def _list(self, el: Tag, *, ordered: bool) -> str:
        try:
            idx = int(el.get("start") or 1)
        except (TypeError, ValueError):
            idx = 1
        rows: List[str] = []
        for li in el.find_all("li", recursive=False):
            if _is_hidden_tag(li):
                continue
            mark = f"{idx}. " if ordered else "- "
            if ordered:
                idx += 1
            body = self._blocks(li).strip()
            body = re.sub(r"\n\n(?=(?:- |\d+\. ))", "\n", body)
            if not body:
                continue
            lines = body.splitlines()
            indented = [mark + lines[0]] + [f"   {ln}" if ln.strip() else "" for ln in lines[1:]]
            rows.append("\n".join(indented))
        return "\n".join(rows)

    def _table(self, el: Tag) -> str:
        rows: List[List[str]] = []
        for tr in el.find_all("tr"):
            cells = [
                re.sub(r"\s*\n\s*", " ", self._inline(cell)).replace("|", "\\|").strip()
                for cell in tr.find_all(["th", "td"], recursive=False)
            ]
            if any(cells):
                rows.append(cells)
        if not rows:
            return ""
        col_count = max(len(r) for r in rows)
        if col_count == 0:
            return ""

        def fmt_row(r: List[str]) -> str:
            padded = [r[i] if i < len(r) else "" for i in range(col_count)]
            return "| " + " | ".join(padded) + " |"

        sep = "| " + " | ".join(["---"] * col_count) + " |"
        return "\n".join([fmt_row(rows[0]), sep, *(fmt_row(r) for r in rows[1:])])


def extract_article_from_html(
    html: str,
    url: str,
    *,
    platform_hint: str = "generic",
) -> Optional[GalleryPost]:
    """解析微信公众号长文、X 长文或通用 `<article>` 图文网页，转换为 `GalleryPost`。"""
    if not html or not html.strip():
        return None
    soup = BeautifulSoup(html, "html.parser")
    parsed_url = urlparse(url)
    host = (parsed_url.hostname or "").lower()

    is_wechat = _host_ok(host, "mp.weixin.qq.com") or platform_hint == "wechat"
    is_x = _host_ok(host, "x.com") or _host_ok(host, "twitter.com") or platform_hint == "x"

    root: Optional[Tag] = None
    skip_title_node: Optional[Tag] = None
    title = ""
    author = ""
    published_at = ""
    cover_url = ""
    platform = platform_hint or "generic"
    referer = f"{parsed_url.scheme or 'https'}://{parsed_url.netloc}/" if parsed_url.netloc else url

    if is_wechat:
        platform = "wechat"
        referer = "https://mp.weixin.qq.com/"
        root = soup.select_one("#js_content")
        if root is None:
            # 检测公众号验证或文章删除页
            page_text = _clean_text(soup.get_text(" ", strip=True))
            if any(k in page_text for k in ("环境异常", "完成验证后即可继续访问", "访问过于频繁")):
                raise RuntimeError("Captcha: 微信公众号触发环境验证，请在浏览器打开确认或稍后重试")
            if any(k in page_text for k in ("该内容已被发布者删除", "此内容因违规无法查看", "内容不存在")):
                raise RuntimeError("HTTP Error 404: 微信公众号文章已被删除或暂不可访问")
            return None
        title = (
            _clean_text(soup.select_one("#activity-name").get_text() if soup.select_one("#activity-name") else "")
            or str((soup.find("meta", property="og:title") or {}).get("content") or "").strip()
            or _clean_text(soup.title.get_text() if soup.title else "")
        )
        author = (
            _clean_text(soup.select_one("#js_name").get_text() if soup.select_one("#js_name") else "")
            or _clean_text(
                soup.select_one(".rich_media_meta_nickname").get_text()
                if soup.select_one(".rich_media_meta_nickname")
                else ""
            )
            or str((soup.find("meta", attrs={"name": "author"}) or {}).get("content") or "").strip()
        )
        published_at = _clean_text(
            soup.select_one("#publish_time").get_text() if soup.select_one("#publish_time") else ""
        )
        if not published_at:
            m_ct = re.search(r'\bcreateTime\s*=\s*[\'"](\d{4}-\d{2}-\d{2})', html)
            if m_ct:
                published_at = m_ct.group(1)
        cover_url = str((soup.find("meta", property="og:image") or {}).get("content") or "").strip()

    elif is_x:
        platform = "x"
        referer = "https://x.com/"
        root = soup.select_one(".x-article-body")
        if root is not None:
            h1 = soup.find("h1")
            title = _clean_text(h1.get_text() if h1 else "") or str(
                (soup.find("meta", property="og:title") or {}).get("content") or ""
            ).strip()
            user_match = re.match(r"^/([A-Za-z0-9_]{1,15})/(?:article|status)/", parsed_url.path or "")
            author = f"@{user_match.group(1)}" if user_match else ""
            time_el = soup.find("time")
            dt = str(time_el.get("datetime") or "") if time_el else ""
            published_at = dt[:10] if len(dt) >= 10 else x_snowflake_date(parsed_url.path or "")
            cover_url = x_big_image_url(
                str((soup.find("meta", property="og:image") or {}).get("content") or "").strip()
            )

    if root is None:
        # 通用图文文章提取：<article> / <main> / [role="main"] / .post / .entry-content / .article / #content
        candidates = soup.select('article, main, [role="main"], .post, .entry-content, .article, .markdown-body, #content')
        best_node: Optional[Tag] = None
        best_score = 0
        for cand in candidates:
            p_len = sum(len(_clean_text(p.get_text())) for p in cand.find_all(["p", "li"]))
            txt_len = len(_clean_text(cand.get_text()))
            score = p_len if p_len >= 120 else (txt_len // 2)
            if score > best_score:
                best_score = score
                best_node = cand

        if best_node is None or best_score < 100:
            # 再检查是否为多张 og:image 的轻量图文帖
            og_imgs = [
                x_big_image_url(str(m.get("content") or "").strip())
                for m in soup.find_all("meta")
                if str(m.get("property") or m.get("name") or "").lower() == "og:image"
                and str(m.get("content") or "").strip().startswith(("http://", "https://"))
            ]
            og_desc = str(
                (
                    soup.find("meta", property="og:description")
                    or soup.find("meta", attrs={"name": "description"})
                    or {}
                ).get("content")
                or ""
            ).strip()
            og_title = str((soup.find("meta", property="og:title") or {}).get("content") or "").strip()
            if og_imgs and (len(og_imgs) >= 2 or len(og_desc) >= 60):
                post_id = hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
                dedup_imgs = list(dict.fromkeys(og_imgs))[:MAX_GALLERY_ITEMS]
                items = [GalleryItem(url=u, caption=f"图{i + 1:02d}") for i, u in enumerate(dedup_imgs)]
                final_title = og_title or (og_desc.splitlines()[0][:60] if og_desc else f"网页图文_{post_id[:8]}")
                return GalleryPost(
                    post_id=post_id,
                    platform=platform,
                    title=final_title,
                    page_url=url,
                    referer=referer,
                    items=items,
                    published_at=x_snowflake_date(parsed_url.path or "") if is_x else None,
                    post_text=f"# {final_title}\n\n{og_desc}".strip(),
                    media_kind="gallery",
                )
            return None

        root = best_node
        h1 = best_node.find("h1") or soup.find("h1")
        if h1 and h1 in best_node.descendants:
            skip_title_node = h1
        title = (
            str((soup.find("meta", property="og:title") or {}).get("content") or "").strip()
            or _clean_text(h1.get_text() if h1 else "")
            or _clean_text(soup.title.get_text() if soup.title else "")
        )
        author = str((soup.find("meta", attrs={"name": "author"}) or {}).get("content") or "").strip()
        pub_meta = soup.find("meta", property="article:published_time")
        time_tag = soup.find("time", attrs={"datetime": True})
        raw_dt = str((pub_meta.get("content") if pub_meta else (time_tag.get("datetime") if time_tag else "")) or "")
        published_at = raw_dt[:10] if len(raw_dt) >= 10 else ""
        cover_url = str((soup.find("meta", property="og:image") or {}).get("content") or "").strip()

    converter = _DomMarkdownConverter(base_url=url, skip_node=skip_title_node)
    md_body = converter.convert(root)
    items = list(converter.images)

    # 若正文没有内联大图但页面有 og:image 封面图，加入首图以支持图文卡片与视觉识别
    if not items and cover_url.startswith(("http://", "https://")):
        items.append(GalleryItem(url=cover_url, caption="封面配图"))

    plain_without_placeholders = re.sub(r"!\[[^\]]*\]\(__MOZHOU_IMG_\d+__\)", "", md_body).strip()
    if len(plain_without_placeholders) < 40 and not items:
        return None

    post_id = hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
    if is_x:
        m_x = re.search(r"/(?:status|article)/(\d+)", parsed_url.path or "")
        if m_x:
            post_id = m_x.group(1)
    elif is_wechat:
        q_dict = dict(parse_qsl(parsed_url.query))
        if q_dict.get("sn"):
            post_id = f"wx_{q_dict['sn'][:16]}"
        else:
            last_seg = (parsed_url.path or "").rstrip("/").rsplit("/", 1)[-1]
            if last_seg and last_seg != "s":
                post_id = f"wx_{re.sub(r'[^A-Za-z0-9_-]', '', last_seg)[:20]}"

    final_title = title or f"{'公众号图文' if is_wechat else '网页图文'}_{post_id[:8]}"
    # 将占位符同时渲染出一份可读的原文文本（供转写栏与 LLM 总结直接阅读图文位置关系）
    readable_md = re.sub(
        r"!\[([^\]]*)\]\(__MOZHOU_IMG_(\d+)__\)",
        lambda m: f"[配图 {int(m.group(2)) + 1:02d}：{m.group(1) or '正文插图'}]",
        md_body,
    )
    header_meta = []
    if author:
        header_meta.append(f"作者：{author}")
    if published_at:
        header_meta.append(f"发布日期：{published_at}")
    meta_line = ("（" + " · ".join(header_meta) + "）") if header_meta else ""
    post_text = f"# {final_title}{meta_line}\n\n{readable_md}".strip()

    return GalleryPost(
        post_id=post_id,
        platform=platform,
        title=final_title,
        page_url=url,
        referer=referer,
        items=items,
        author=author or None,
        published_at=published_at or None,
        post_text=post_text,
        article_markdown=md_body,
        media_kind="article",
    )


# ======================================================================
# 5. 并发图集下载器（断点续下 + Magic-Bytes 校验 + HEIC->JPEG 自动优选）
# ======================================================================


def _fetch_binary_to_file(
    url: str,
    dest_dir: Path,
    stem: str,
    *,
    referer: str,
    cookie: Optional[str],
    proxy: Optional[str],
    ext_detector: Callable[[bytes], Optional[str]],
) -> Tuple[Path, int]:
    headers: Dict[str, str] = {
        "User-Agent": _DESKTOP_UA,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    if referer:
        headers["Referer"] = referer
    if cookie:
        headers["Cookie"] = cookie
    proxies = {"http": proxy, "https": proxy} if proxy else None

    with requests.get(
        url,
        headers=headers,
        proxies=proxies,
        stream=True,
        timeout=(15, 60),
    ) as resp:
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP Error {resp.status_code}")
        cl = resp.headers.get("Content-Length")
        if cl and cl.isdigit() and int(cl) > MAX_GALLERY_ITEM_BYTES:
            raise RuntimeError(f"文件过大 ({cl} bytes)")

        chunks: List[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=1024 * 128):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_GALLERY_ITEM_BYTES:
                raise RuntimeError(f"文件超出大小限制 ({total} bytes)")
            chunks.append(chunk)

    payload = b"".join(chunks)
    if not payload:
        raise RuntimeError("响应内容为空")

    ext = ext_detector(payload[:128])
    if not ext:
        preview = payload[:48].decode("utf-8", errors="replace")
        raise RuntimeError(f"非有效媒体文件头: {preview!r}")

    part_path = dest_dir / f".{stem}.{ext}.{os.getpid()}.{threading_ident()}.part"
    final_path = dest_dir / f"{stem}.{ext}"
    try:
        part_path.write_bytes(payload)
        os.replace(part_path, final_path)
    except Exception:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return final_path, len(payload)


def threading_ident() -> int:
    import threading

    return threading.get_ident()


def _download_single_gallery_item(
    post: GalleryPost,
    index_zero: int,
    dest_dir: Path,
    *,
    cookie: Optional[str],
    proxy: Optional[str],
) -> Tuple[Optional[DownloadedGalleryItem], int]:
    item = post.items[index_zero]
    stem = gallery_stem(index_zero, len(post.items))
    downloaded_bytes = 0

    cached_img = existing_gallery_image(dest_dir, stem)
    image_path: Optional[Path] = cached_img

    if image_path is None:
        heic_backup: Optional[Tuple[Path, int]] = None
        candidates = [u for u in (item.url, item.alt_url) if u]
        for attempt in range(GALLERY_TRIES):
            done = False
            for cand_url in candidates:
                if heic_backup is not None and cand_url == item.url:
                    continue
                try:
                    path, size = _fetch_binary_to_file(
                        cand_url,
                        dest_dir,
                        stem,
                        referer=post.referer,
                        cookie=cookie,
                        proxy=proxy,
                        ext_detector=detect_image_ext,
                    )
                    # 原图是 HEIC 且存在 JPEG 备用直链时，暂存 HEIC 继续拉同尺寸 JPEG，确保 Windows / 浏览器 / 视觉模型 100% 兼容
                    if path.suffix.lower() == ".heic" and item.alt_url and cand_url == item.url:
                        heic_backup = (path, size)
                        continue
                    if heic_backup is not None and heic_backup[0] != path:
                        try:
                            heic_backup[0].unlink(missing_ok=True)
                        except OSError:
                            pass
                        heic_backup = None
                    downloaded_bytes += size
                    image_path = path
                    done = True
                    break
                except Exception as exc:
                    logger.info("图集第 %d 张（第 %d 次）下载未成功 (%s): %s", index_zero + 1, attempt + 1, cand_url, exc)
            if done:
                break
            if attempt + 1 < GALLERY_TRIES:
                time.sleep(0.5 * (attempt + 1))

        if image_path is None and heic_backup is not None:
            image_path, extra_bytes = heic_backup
            downloaded_bytes += extra_bytes

    if image_path is None:
        return None, downloaded_bytes

    live_path: Optional[Path] = None
    if item.live_url:
        existing_mp4 = dest_dir / f"{stem}_live.mp4"
        if existing_mp4.is_file() and existing_mp4.stat().st_size > 0:
            live_path = existing_mp4
        else:
            for attempt in range(GALLERY_TRIES):
                try:
                    p, b = _fetch_binary_to_file(
                        item.live_url,
                        dest_dir,
                        f"{stem}_live",
                        referer=post.referer,
                        cookie=cookie,
                        proxy=proxy,
                        ext_detector=detect_video_ext,
                    )
                    downloaded_bytes += b
                    live_path = p
                    break
                except Exception as exc:
                    logger.info("图集第 %d 张实况视频（第 %d 次）下载跳过: %s", index_zero + 1, attempt + 1, exc)
                    if attempt + 1 < GALLERY_TRIES:
                        time.sleep(0.4 * (attempt + 1))

    return (
        DownloadedGalleryItem(
            index=index_zero + 1,
            image_path=image_path,
            live_path=live_path,
            caption=item.caption or f"图{index_zero + 1:02d}",
        ),
        downloaded_bytes,
    )


def default_gallery_storage_dir(platform: str, post_id: str, base_dir: Optional[str | Path] = None) -> Path:
    safe_plat = re.sub(r"[^A-Za-z0-9_-]", "", (platform or "generic").lower()) or "generic"
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", (post_id or "post"))[:64] or "post"
    root = Path(base_dir).resolve() if base_dir else Path(get_data_dir()).resolve()
    target = root / "galleries" / f"{safe_plat}_{safe_id}"
    target.mkdir(parents=True, exist_ok=True)
    return target


def compute_media_url_for_file(file_path: Path) -> Optional[str]:
    """将位于 `get_data_dir()` 内部的图片文件转换为前端可直读的 `/media/...` URL。"""
    try:
        data_root = Path(get_data_dir()).resolve()
        rel = file_path.resolve().relative_to(data_root)
        return f"/media/{rel.as_posix()}"
    except ValueError:
        return None


def download_gallery_post(
    post: GalleryPost,
    dest_dir: Optional[Path] = None,
    *,
    cookie: Optional[str] = None,
    proxy: Optional[str] = None,
    require_images: bool = True,
) -> DownloadedGallery:
    """并发下载整组图文帖子或长文插图，并写入 `gallery_manifest.json` 供后续分析与复用。"""
    target_dir = Path(dest_dir).resolve() if dest_dir else default_gallery_storage_dir(post.platform, post.post_id)
    target_dir.mkdir(parents=True, exist_ok=True)

    downloaded_items: List[DownloadedGalleryItem] = []
    total_bytes = 0

    if post.items:
        workers = max(1, min(GALLERY_PARALLEL, len(post.items)))
        if workers == 1:
            results = [
                _download_single_gallery_item(post, idx, target_dir, cookie=cookie, proxy=proxy)
                for idx in range(len(post.items))
            ]
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="gallery-dl") as pool:
                futures = [
                    pool.submit(_download_single_gallery_item, post, idx, target_dir, cookie=cookie, proxy=proxy)
                    for idx in range(len(post.items))
                ]
                results = [f.result() for f in futures]

        for got, size in results:
            total_bytes += size
            if got is not None:
                downloaded_items.append(got)

    if require_images and post.media_kind == "gallery" and not downloaded_items:
        raise RuntimeError(f"未能下载到任何有效的图文原图（共尝试 {len(post.items)} 张）")

    downloaded_items.sort(key=lambda it: it.index)
    manifest_path = target_dir / "gallery_manifest.json"
    manifest_payload = {
        "post_id": post.post_id,
        "platform": post.platform,
        "media_kind": post.media_kind,
        "title": post.title,
        "author": post.author,
        "published_at": post.published_at,
        "page_url": post.page_url,
        "post_text": post.post_text,
        "article_markdown": post.article_markdown,
        "tags": post.tags,
        "images": [
            {
                "index": item.index,
                "path": str(item.image_path),
                "live_path": str(item.live_path) if item.live_path else None,
                "caption": item.caption,
            }
            for item in downloaded_items
        ],
    }
    manifest_path.write_text(json.dumps(manifest_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return DownloadedGallery(
        post=post,
        gallery_dir=target_dir,
        items=downloaded_items,
        total_bytes=total_bytes,
        manifest_path=manifest_path,
    )
