"""通用多平台下载引擎（小红书 / X / TikTok / HLS / 媒体直链 / 通用网页）及独立下载任务队列。"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
from urllib.parse import unquote, urlparse

import requests
import yt_dlp

from app.downloaders.base import Downloader, QUALITY_MAP, YDL_RETRY_OPTS
from app.downloaders.gallery_extractor import (
    DownloadedGallery,
    GalleryItem,
    GalleryPost,
    compute_media_url_for_file,
    default_gallery_storage_dir,
    download_gallery_post,
    extract_article_from_html,
    extract_xhs_gallery_from_html_meta,
    extract_xhs_gallery_from_state,
    fetch_x_via_fxtwitter,
)
from app.enmus.note_enums import DownloadQuality
from app.models.audio_model import AudioDownloadResult
from app.services.cookie_manager import CookieConfigManager
from app.services.proxy_config_manager import ProxyConfigManager
from app.services.task_recovery import is_temporary_failure
from app.utils.download_errors import classify_download_error, format_download_error
from app.utils.link_router import (
    canonicalize_url,
    extract_first_url,
    extract_xhs_target,
    format_section_tag,
    parse_section,
    resolve_link,
    unwrap_short_url,
    ytdlp_download_ranges,
)
from app.utils.path_helper import get_data_dir

logger = logging.getLogger(__name__)

_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_AUDIO_EXTS = frozenset({".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".opus", ".wma"})
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif", ".heic", ".heif"})
_COOKIE_DOMAINS: Dict[str, str] = {
    "xiaohongshu": ".xiaohongshu.com",
    "wechat": ".qq.com",
    "x": ".x.com",
    "tiktok": ".tiktok.com",
    "bilibili": ".bilibili.com",
    "douyin": ".douyin.com",
    "youtube": ".youtube.com",
}


def _ffmpeg_bin() -> str:
    custom = os.getenv("FFMPEG_BIN_PATH")
    if custom:
        candidate = os.path.join(custom, "ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        if os.path.isfile(candidate):
            return candidate
        if os.path.isfile(custom):
            return custom
    return shutil.which("ffmpeg") or "ffmpeg"


def _ffprobe_bin() -> str:
    custom = os.getenv("FFMPEG_BIN_PATH")
    if custom:
        base_dir = custom if os.path.isdir(custom) else os.path.dirname(custom)
        candidate = os.path.join(base_dir, "ffprobe.exe" if os.name == "nt" else "ffprobe")
        if os.path.isfile(candidate):
            return candidate
    return shutil.which("ffprobe") or "ffprobe"


def _probe_duration(file_path: str) -> float:
    try:
        proc = subprocess.run(
            [
                _ffprobe_bin(),
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                file_path,
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            val = float(proc.stdout.strip())
            if val > 0:
                return val
    except Exception:
        pass
    return 0.0


def _sanitize_filename_stem(raw: str, fallback: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (raw or "").strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip(" ._")
    return cleaned[:80] if cleaned else fallback


def _url_hash(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def _write_netscape_cookie_file(cookie_header: Optional[str], domain: str) -> Optional[str]:
    if not cookie_header or not cookie_header.strip():
        return None
    lines = ["# Netscape HTTP Cookie File\n"]
    count = 0
    for item in cookie_header.split(";"):
        part = item.strip()
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        lines.append(f"{domain}\tTRUE\t/\tFALSE\t0\t{key}\t{value}\n")
        count += 1
    if count == 0:
        return None
    tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False, encoding="utf-8")
    tmp.writelines(lines)
    tmp.close()
    return tmp.name


def _remove_file_quietly(path: Optional[str]) -> None:
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def _sanitize_js_undefined(js_text: str) -> str:
    """将 JS 对象字面量中位于字符串外部的独立标识符 `undefined` 替换为 `null`。"""
    out: List[str] = []
    in_str = False
    quote_char = ""
    escaped = False
    idx = 0
    length = len(js_text)
    token = "undefined"
    token_len = len(token)

    while idx < length:
        ch = js_text[idx]
        if in_str:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote_char:
                in_str = False
                quote_char = ""
            idx += 1
            continue

        if ch in ('"', "'"):
            in_str = True
            quote_char = ch
            out.append(ch)
            idx += 1
            continue

        if js_text.startswith(token, idx):
            prev_char = js_text[idx - 1] if idx > 0 else ""
            next_char = js_text[idx + token_len] if idx + token_len < length else ""
            prev_is_ident = bool(prev_char) and (prev_char.isalnum() or prev_char in ("_", "$"))
            next_is_ident = bool(next_char) and (next_char.isalnum() or next_char in ("_", "$"))
            if not prev_is_ident and not next_is_ident:
                out.append("null")
                idx += token_len
                continue

        out.append(ch)
        idx += 1

    return "".join(out)


def parse_xhs_initial_state(html: str) -> Optional[Dict[str, Any]]:
    """从小红书网页 HTML 中提取并安全解析 `window.__INITIAL_STATE__` JSON。"""
    if not html:
        return None
    key = "window.__INITIAL_STATE__"
    search_from = 0
    body: Optional[str] = None
    while True:
        pos = html.find(key, search_from)
        if pos == -1:
            return None
        after_key = pos + len(key)
        rest = html[after_key:].lstrip()
        if rest.startswith("=") and not rest.startswith("=="):
            body = rest[1:]
            break
        search_from = after_key

    end_idx = body.find("</script>")
    if end_idx == -1:
        return None
    raw_js = body[:end_idx].strip().rstrip(";")
    if not raw_js:
        return None

    sanitized = _sanitize_js_undefined(raw_js)
    try:
        parsed = json.loads(sanitized)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def _pick_xhs_stream_url(stream_dict: Any) -> Optional[str]:
    if not isinstance(stream_dict, dict):
        return None
    for codec in ("h264", "h265", "av1"):
        entries = stream_dict.get(codec)
        if not isinstance(entries, list):
            continue
        for item in entries:
            if not isinstance(item, dict):
                continue
            master = item.get("masterUrl")
            if isinstance(master, str) and master.startswith(("http://", "https://")):
                return master
            backups = item.get("backupUrls")
            if isinstance(backups, list):
                for b_url in backups:
                    if isinstance(b_url, str) and b_url.startswith(("http://", "https://")):
                        return b_url
    return None


def extract_xhs_video_from_state(
    state: Dict[str, Any],
    note_id: Optional[str] = None,
    webpage_url: str = "",
) -> Optional[Dict[str, Any]]:
    """从小红书 `__INITIAL_STATE__` 字典中提取视频笔记元信息与直链。

    若检测到纯图文笔记，返回 `{"is_image_post": True, ...}` 供上层给出明确提示。
    """
    note_map = (state.get("note") or {}).get("noteDetailMap")
    if not isinstance(note_map, dict) or not note_map:
        return None

    entry: Optional[Dict[str, Any]] = None
    if note_id and isinstance(note_map.get(note_id), dict):
        entry = note_map[note_id]
    elif note_id:
        for val in note_map.values():
            if isinstance(val, dict) and isinstance(val.get("note"), dict):
                if val["note"].get("noteId") == note_id:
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
    resolved_id = str(note.get("noteId") or note_id or _url_hash(webpage_url or "xhs"))
    video_obj = note.get("video") if isinstance(note.get("video"), dict) else {}
    media_obj = video_obj.get("media") if isinstance(video_obj.get("media"), dict) else {}
    stream_url = _pick_xhs_stream_url(media_obj.get("stream"))

    if not stream_url:
        consumer = video_obj.get("consumer") if isinstance(video_obj.get("consumer"), dict) else {}
        origin_key = consumer.get("originVideoKey")
        if isinstance(origin_key, str) and origin_key.strip():
            stream_url = f"https://sns-video-bd.xhscdn.com/{origin_key.lstrip('/')}"

    raw_title = (note.get("title") or "").strip()
    if not raw_title:
        desc = (note.get("desc") or "").strip()
        raw_title = desc.splitlines()[0][:60].strip() if desc else f"小红书笔记_{resolved_id}"

    user_obj = note.get("user") if isinstance(note.get("user"), dict) else {}
    uploader = user_obj.get("nickname") or user_obj.get("nickName")

    cover_url: Optional[str] = None
    image_list = note.get("imageList")
    if isinstance(image_list, list) and image_list:
        first_img = image_list[0] if isinstance(image_list[0], dict) else {}
        cover_url = first_img.get("urlDefault") or first_img.get("url")
        if not cover_url and isinstance(first_img.get("infoList"), list):
            for info_item in first_img["infoList"]:
                if isinstance(info_item, dict) and info_item.get("url"):
                    cover_url = info_item["url"]
                    break

    if not stream_url:
        if note.get("type") == "normal" or (isinstance(image_list, list) and len(image_list) > 0):
            return {
                "is_image_post": True,
                "id": resolved_id,
                "title": raw_title,
                "uploader": uploader,
                "thumbnail": cover_url,
                "webpage_url": webpage_url,
            }
        return None

    capa = video_obj.get("capa") if isinstance(video_obj.get("capa"), dict) else {}
    media_video = media_obj.get("video") if isinstance(media_obj.get("video"), dict) else {}
    raw_duration = capa.get("duration") or media_video.get("duration") or 0
    try:
        duration = float(raw_duration)
        if duration > 10000:
            duration = duration / 1000.0
    except (TypeError, ValueError):
        duration = 0.0

    return {
        "is_image_post": False,
        "id": resolved_id,
        "title": raw_title,
        "duration": duration,
        "thumbnail": cover_url,
        "uploader": uploader,
        "video_url": stream_url,
        "webpage_url": webpage_url,
    }


def _raise_classified(exc: Exception, url: str) -> None:
    if isinstance(exc, FileNotFoundError):
        raise exc
    diag = classify_download_error(exc, url)
    formatted = format_download_error(exc, url)
    if diag["code"] in ("network", "rate_limited") or is_temporary_failure(exc):
        raise ConnectionError(formatted) from exc
    raise ValueError(formatted) from exc


class UniversalDownloader(Downloader):
    """支持小红书、X/Twitter、TikTok、HLS(.m3u8)、媒体直链及任意 yt-dlp 兼容网页的通用下载器。"""

    def __init__(self, cookie: Optional[str] = None):
        super().__init__()
        self.cookie = cookie

    def _get_proxy(self) -> Optional[str]:
        try:
            return ProxyConfigManager().get_proxy_url()
        except Exception:
            return None

    def _get_cookie(self, platform: str) -> Optional[str]:
        if self.cookie is not None:
            return self.cookie
        try:
            return CookieConfigManager().get(platform)
        except Exception:
            return None

    def _stream_download_file(
        self,
        url: str,
        dest_path: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        progress_cb: Optional[Callable[[int], None]] = None,
    ) -> str:
        proxy = self._get_proxy()
        proxies = {"http": proxy, "https": proxy} if proxy else None
        req_headers = {"User-Agent": _DESKTOP_UA}
        if headers:
            req_headers.update(headers)

        with requests.get(
            url,
            headers=req_headers,
            proxies=proxies,
            stream=True,
            timeout=(15, 60),
        ) as resp:
            if resp.status_code >= 400:
                raise RuntimeError(f"HTTP Error {resp.status_code}")
            content_type = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in content_type or "application/xhtml" in content_type:
                raise RuntimeError("Invalid data found when processing input (HTML page instead of media)")
            total = 0
            try:
                total = int(resp.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total = 0
            downloaded = 0
            tmp_path = f"{dest_path}.part"
            try:
                with open(tmp_path, "wb") as fp:
                    for chunk in resp.iter_content(chunk_size=1024 * 256):
                        if not chunk:
                            continue
                        fp.write(chunk)
                        downloaded += len(chunk)
                        if progress_cb and total > 0:
                            pct = min(95, max(10, int(downloaded * 100 / total)))
                            progress_cb(pct)
                if downloaded == 0:
                    raise RuntimeError("下载到的媒体文件为空")
                os.replace(tmp_path, dest_path)
            except Exception:
                _remove_file_quietly(tmp_path)
                raise
        return dest_path

    def _trim_media_ffmpeg(
        self,
        src_path: str,
        dst_path: str,
        section_bounds: Tuple[float, Optional[float]],
        *,
        audio_only: bool = False,
        quality: str = "medium",
    ) -> str:
        start_sec, end_sec = section_bounds
        cmd = [_ffmpeg_bin(), "-y", "-ss", str(start_sec), "-i", src_path]
        if end_sec is not None:
            cmd.extend(["-t", str(end_sec - start_sec)])
        if audio_only:
            bitrate = QUALITY_MAP.get(str(quality), "64")
            cmd.extend(["-vn", "-acodec", "libmp3lame", "-b:a", f"{bitrate}k", dst_path])
        else:
            cmd.extend(["-c", "copy", dst_path])
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="ignore")
            raise RuntimeError(f"FFmpeg 截取失败 (exit {proc.returncode}): {stderr[-400:]}")
        return dst_path

    def _extract_audio_ffmpeg(
        self,
        video_path: str,
        audio_path: str,
        quality: str = "medium",
        section_bounds: Optional[Tuple[float, Optional[float]]] = None,
    ) -> str:
        bitrate = QUALITY_MAP.get(str(quality), "64")
        cmd = [_ffmpeg_bin(), "-y"]
        if section_bounds is not None:
            cmd.extend(["-ss", str(section_bounds[0])])
        cmd.extend(["-i", video_path])
        if section_bounds is not None and section_bounds[1] is not None:
            cmd.extend(["-t", str(section_bounds[1] - section_bounds[0])])
        cmd.extend(["-vn", "-acodec", "libmp3lame", "-b:a", f"{bitrate}k", audio_path])
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="ignore")
            raise RuntimeError(f"FFmpeg 提取音频失败 (exit {proc.returncode}): {stderr[-400:]}")
        return audio_path

    def _download_hls_ffmpeg(
        self,
        url: str,
        output_dir: str,
        video_id: str,
        *,
        audio_only: bool,
        quality: str,
        section_bounds: Optional[Tuple[float, Optional[float]]],
        section_tag: str,
    ) -> Tuple[str, Optional[str]]:
        suffix = f"_{section_tag}" if section_tag else ""
        cmd = [_ffmpeg_bin(), "-y"]
        if section_bounds is not None:
            cmd.extend(["-ss", str(section_bounds[0])])
        cmd.extend(["-i", url])
        if section_bounds is not None and section_bounds[1] is not None:
            cmd.extend(["-t", str(section_bounds[1] - section_bounds[0])])
        if audio_only:
            out_path = os.path.join(output_dir, f"{video_id}{suffix}.mp3")
            bitrate = QUALITY_MAP.get(str(quality), "64")
            cmd.extend(["-vn", "-acodec", "libmp3lame", "-b:a", f"{bitrate}k", out_path])
            video_out = None
        else:
            out_path = os.path.join(output_dir, f"{video_id}{suffix}.mp4")
            cmd.extend(["-c", "copy", "-bsf:a", "aac_adtstoasc", out_path])
            video_out = out_path
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="ignore")
            raise RuntimeError(f"ffmpeg exited with code {proc.returncode}: {stderr[-400:]}")
        return out_path, video_out

    def _download_via_ytdlp(
        self,
        url: str,
        platform: str,
        output_dir: str,
        *,
        quality: str = "medium",
        want_video: bool = False,
        need_video: bool = False,
        skip_download: bool = False,
        section: Optional[str] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> AudioDownloadResult:
        ranges = ytdlp_download_ranges(section)
        section_tag = format_section_tag(section)
        template = f"%(id)s_{section_tag}.%(ext)s" if section_tag else "%(id)s.%(ext)s"
        output_path = os.path.join(output_dir, template)
        max_height = int(os.getenv("VIDEO_MAX_HEIGHT", "1080"))
        quality_value = str(getattr(quality, "value", quality))

        if want_video or need_video:
            fmt = (
                f"bv*[height<={max_height}][ext=mp4]+ba[ext=m4a]/"
                f"b[height<={max_height}][ext=mp4]/bv*+ba/best"
            )
        else:
            audio_map = {
                "fast": "bestaudio[abr<=96]/bestaudio[ext=m4a]/bestaudio/best",
                "medium": "bestaudio[abr<=160]/bestaudio[ext=m4a]/bestaudio/best",
                "slow": "bestaudio[ext=m4a]/bestaudio/best",
            }
            fmt = audio_map.get(quality_value, audio_map["medium"])

        ydl_opts: Dict[str, Any] = {
            **YDL_RETRY_OPTS,
            "concurrent_fragment_downloads": int(os.getenv("YDL_CONCURRENT_FRAGMENTS", "8")),
            "format": fmt,
            "outtmpl": output_path,
            "noplaylist": True,
            "quiet": True,
            "noprogress": True,
        }
        if want_video or need_video:
            ydl_opts["merge_output_format"] = "mp4"
        if extra_headers:
            ydl_opts["http_headers"] = dict(extra_headers)
        if os.getenv("FFMPEG_BIN_PATH"):
            ydl_opts["ffmpeg_location"] = os.getenv("FFMPEG_BIN_PATH")
        if ranges is not None:
            ydl_opts["download_ranges"] = ranges
        if skip_download:
            ydl_opts["skip_download"] = True
            ydl_opts["ignore_no_formats_error"] = True

        proxy = self._get_proxy()
        if proxy:
            ydl_opts["proxy"] = proxy

        cookie_str = self._get_cookie(platform)
        cookiefile = _write_netscape_cookie_file(
            cookie_str,
            _COOKIE_DOMAINS.get(platform, f".{urlparse(url).hostname or 'localhost'}"),
        )
        if cookiefile:
            ydl_opts["cookiefile"] = cookiefile

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=not skip_download)
                video_id = str(info.get("id") or _url_hash(url))
                title = info.get("title") or video_id
                duration = float(info.get("duration") or 0)
                cover_url = info.get("thumbnail")
                ext = info.get("ext") or ("mp4" if want_video else "m4a")
                requested = info.get("requested_downloads") or []
                default_name = (
                    f"{video_id}_{section_tag}.{ext}" if section_tag else f"{video_id}.{ext}"
                )
                file_path = (
                    requested[0].get("filepath")
                    if requested and requested[0].get("filepath")
                    else os.path.join(output_dir, default_name)
                )
                if want_video and not skip_download and not os.path.exists(file_path):
                    mp4_candidate = str(Path(file_path).with_suffix(".mp4"))
                    if os.path.exists(mp4_candidate):
                        file_path = mp4_candidate
        finally:
            _remove_file_quietly(cookiefile)

        return AudioDownloadResult(
            file_path=file_path,
            title=title,
            duration=duration,
            cover_url=cover_url,
            platform=platform,
            video_id=video_id,
            raw_info={
                "source_url": info.get("webpage_url") or url,
                "uploader": info.get("uploader"),
                "tags": info.get("tags") or [],
            },
            video_path=file_path if (want_video or need_video) and not skip_download else None,
        )

    def _gallery_to_result(
        self,
        post: GalleryPost,
        output_dir: str,
        *,
        platform: str,
        cookie: Optional[str] = None,
        skip_download: bool = False,
        require_images: bool = True,
    ) -> AudioDownloadResult:
        gallery_dir = default_gallery_storage_dir(platform, post.post_id, base_dir=output_dir)
        fallback_cover = post.items[0].url if post.items else None
        if skip_download:
            return AudioDownloadResult(
                file_path=str(gallery_dir / "gallery_manifest.json"),
                title=post.title,
                duration=0.0,
                cover_url=fallback_cover,
                platform=platform,
                video_id=post.post_id,
                raw_info={
                    "is_image_post": True,
                    "media_kind": post.media_kind,
                    "has_audio": False,
                    "post_text": post.post_text,
                    "article_markdown": post.article_markdown,
                    "gallery_dir": str(gallery_dir),
                    "gallery_images": [],
                    "gallery_captions": [it.caption for it in post.items],
                    "live_videos": [],
                    "tags": post.tags,
                    "source_url": post.page_url,
                    "uploader": post.author,
                    "published_at": post.published_at,
                },
                video_path=None,
            )

        downloaded: DownloadedGallery = download_gallery_post(
            post,
            dest_dir=gallery_dir,
            cookie=cookie,
            proxy=self._get_proxy(),
            require_images=require_images,
        )
        first_file = downloaded.items[0].image_path if downloaded.items else downloaded.manifest_path
        local_cover = (
            compute_media_url_for_file(downloaded.items[0].image_path)
            if downloaded.items
            else None
        ) or fallback_cover

        return AudioDownloadResult(
            file_path=str(first_file),
            title=post.title,
            duration=0.0,
            cover_url=local_cover,
            platform=platform,
            video_id=post.post_id,
            raw_info={
                "is_image_post": True,
                "media_kind": post.media_kind,
                "has_audio": False,
                "post_text": post.post_text,
                "article_markdown": post.article_markdown,
                "gallery_dir": str(downloaded.gallery_dir),
                "gallery_images": [str(it.image_path) for it in downloaded.items],
                "gallery_captions": [it.caption for it in downloaded.items],
                "live_videos": [str(it.live_path) for it in downloaded.items if it.live_path],
                "tags": post.tags,
                "source_url": post.page_url,
                "uploader": post.author,
                "published_at": post.published_at,
            },
            video_path=None,
        )

    def _download_article_page(
        self,
        url: str,
        platform: str,
        output_dir: str,
        *,
        skip_download: bool = False,
    ) -> Optional[AudioDownloadResult]:
        cookie_str = self._get_cookie(platform)
        proxy = self._get_proxy()
        proxies = {"http": proxy, "https": proxy} if proxy else None
        headers = {
            "User-Agent": _DESKTOP_UA,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        if platform == "wechat":
            headers["Referer"] = "https://mp.weixin.qq.com/"
        if cookie_str:
            headers["Cookie"] = cookie_str

        resp = requests.get(
            url,
            headers=headers,
            proxies=proxies,
            allow_redirects=True,
            timeout=(12, 25),
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP Error {resp.status_code}")
        content_type = (resp.headers.get("Content-Type") or "").lower()
        if content_type and "html" not in content_type and "xml" not in content_type and "text/" not in content_type:
            return None
        resp.encoding = resp.apparent_encoding or resp.encoding or "utf-8"
        post = extract_article_from_html(resp.text, resp.url or url, platform_hint=platform)
        if post is None:
            return None
        return self._gallery_to_result(
            post,
            output_dir,
            platform=post.platform or platform,
            cookie=cookie_str,
            skip_download=skip_download,
            require_images=False,
        )

    def _download_xiaohongshu(
        self,
        url: str,
        output_dir: str,
        *,
        quality: str = "medium",
        want_video: bool = False,
        need_video: bool = False,
        skip_download: bool = False,
        section: Optional[str] = None,
    ) -> AudioDownloadResult:
        unwrapped = unwrap_short_url(url)
        resolved = resolve_link(unwrapped)
        target_url = resolved["canonical_url"]
        note_id = resolved["video_id"]
        section_bounds = parse_section(section)
        section_tag = format_section_tag(section)
        cookie_str = self._get_cookie("xiaohongshu")
        proxy = self._get_proxy()
        proxies = {"http": proxy, "https": proxy} if proxy else None
        xhs_headers = {
            "User-Agent": _DESKTOP_UA,
            "Referer": "https://www.xiaohongshu.com/",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        if cookie_str:
            xhs_headers["Cookie"] = cookie_str

        saw_login_bounce = False
        try:
            resp = requests.get(
                target_url,
                headers=xhs_headers,
                proxies=proxies,
                allow_redirects=True,
                timeout=(10, 20),
            )
            landed = resp.url or target_url
            # 处理 xiaohongshu.com <-> rednote.com 跨域名重定向丢失 Cookie 的情况
            if cookie_str and (urlparse(landed).hostname or "").lower() != (urlparse(target_url).hostname or "").lower():
                recovered = extract_xhs_target(landed)
                if recovered and recovered != landed:
                    resp = requests.get(
                        recovered,
                        headers=xhs_headers,
                        proxies=proxies,
                        allow_redirects=True,
                        timeout=(10, 20),
                    )
                    landed = resp.url or recovered

            if "/404" in landed or "error_code=300031" in landed:
                raise RuntimeError(f"HTTP Error 404: 小红书笔记暂不可浏览 (error_code=300031): {landed}")
            if "/login" in landed:
                saw_login_bounce = True
            else:
                state = parse_xhs_initial_state(resp.text)
                if state:
                    extracted = extract_xhs_video_from_state(state, note_id=note_id, webpage_url=target_url)
                    if extracted and extracted.get("is_image_post"):
                        gallery_post = extract_xhs_gallery_from_state(state, note_id=note_id, webpage_url=target_url)
                        if gallery_post is not None:
                            return self._gallery_to_result(
                                gallery_post,
                                output_dir,
                                platform="xiaohongshu",
                                cookie=cookie_str,
                                skip_download=skip_download,
                                require_images=True,
                            )
                    if extracted and extracted.get("video_url"):
                        vid = extracted["id"]
                        suffix = f"_{section_tag}" if section_tag else ""
                        raw_mp4 = os.path.join(output_dir, f"{vid}.mp4")
                        final_mp4 = os.path.join(output_dir, f"{vid}{suffix}.mp4")
                        final_mp3 = os.path.join(output_dir, f"{vid}{suffix}.mp3")

                        if skip_download:
                            return AudioDownloadResult(
                                file_path=final_mp4 if want_video else final_mp3,
                                title=extracted["title"],
                                duration=extracted["duration"],
                                cover_url=extracted["thumbnail"],
                                platform="xiaohongshu",
                                video_id=vid,
                                raw_info={
                                    "source_url": target_url,
                                    "uploader": extracted.get("uploader"),
                                    "extractor": "xhs_initial_state",
                                },
                                video_path=None,
                            )

                        self._stream_download_file(
                            extracted["video_url"],
                            raw_mp4,
                            headers={"Referer": "https://www.xiaohongshu.com/"},
                        )

                        if section_bounds is not None:
                            self._trim_media_ffmpeg(raw_mp4, final_mp4, section_bounds, audio_only=False)
                        else:
                            final_mp4 = raw_mp4

                        if want_video:
                            return AudioDownloadResult(
                                file_path=final_mp4,
                                title=extracted["title"],
                                duration=extracted["duration"] or _probe_duration(final_mp4),
                                cover_url=extracted["thumbnail"],
                                platform="xiaohongshu",
                                video_id=vid,
                                raw_info={
                                    "source_url": target_url,
                                    "uploader": extracted.get("uploader"),
                                    "extractor": "xhs_initial_state",
                                },
                                video_path=final_mp4,
                            )

                        self._extract_audio_ffmpeg(final_mp4, final_mp3, quality=quality)
                        return AudioDownloadResult(
                            file_path=final_mp3,
                            title=extracted["title"],
                            duration=extracted["duration"] or _probe_duration(final_mp4),
                            cover_url=extracted["thumbnail"],
                            platform="xiaohongshu",
                            video_id=vid,
                            raw_info={
                                "source_url": target_url,
                                "uploader": extracted.get("uploader"),
                                "extractor": "xhs_initial_state",
                            },
                            video_path=final_mp4 if need_video else None,
                        )

                # SSR <meta name="og:image"> 多图兜底（部分公开图文页未水合 noteDetailMap 但带完整 og:image）
                meta_gallery = extract_xhs_gallery_from_html_meta(resp.text, note_id=note_id, webpage_url=target_url)
                if meta_gallery is not None:
                    return self._gallery_to_result(
                        meta_gallery,
                        output_dir,
                        platform="xiaohongshu",
                        cookie=cookie_str,
                        skip_download=skip_download,
                        require_images=True,
                    )
        except RuntimeError as exc:
            _raise_classified(exc, target_url)
        except requests.RequestException as exc:
            logger.warning("小红书直连 HTML 解析失败，回退到 yt-dlp: %s", exc)

        # 回退到 yt-dlp
        try:
            return self._download_via_ytdlp(
                target_url,
                "xiaohongshu",
                output_dir,
                quality=quality,
                want_video=want_video,
                need_video=need_video,
                skip_download=skip_download,
                section=section,
                extra_headers={"Referer": "https://www.xiaohongshu.com/"},
            )
        except Exception as exc:
            if saw_login_bounce:
                _raise_classified(RuntimeError(f"Login required: 小红书跳转到登录页 ({exc})"), target_url)
            _raise_classified(exc, target_url)
            raise  # unreachable

    def _download_hls(
        self,
        url: str,
        output_dir: str,
        *,
        quality: str = "medium",
        want_video: bool = False,
        need_video: bool = False,
        skip_download: bool = False,
        section: Optional[str] = None,
    ) -> AudioDownloadResult:
        section_bounds = parse_section(section)
        section_tag = format_section_tag(section)
        parsed = urlparse(url)
        stem = _sanitize_filename_stem(
            unquote(Path(parsed.path).stem),
            f"hls_{_url_hash(url)}",
        )
        video_id = f"{stem}_{_url_hash(url)[:6]}"

        try:
            return self._download_via_ytdlp(
                url,
                "hls",
                output_dir,
                quality=quality,
                want_video=want_video,
                need_video=need_video,
                skip_download=skip_download,
                section=section,
            )
        except Exception as ydl_exc:
            if skip_download:
                return AudioDownloadResult(
                    file_path=os.path.join(output_dir, f"{video_id}.mp4" if want_video else f"{video_id}.mp3"),
                    title=stem,
                    duration=0.0,
                    cover_url=None,
                    platform="hls",
                    video_id=video_id,
                    raw_info={"source_url": url, "fallback": "hls_meta"},
                    video_path=None,
                )
            logger.warning("HLS 经 yt-dlp 下载失败，回退 FFmpeg 直拉 (%s): %s", url, ydl_exc)
            try:
                out_path, video_out = self._download_hls_ffmpeg(
                    url,
                    output_dir,
                    video_id,
                    audio_only=not (want_video or need_video),
                    quality=quality,
                    section_bounds=section_bounds,
                    section_tag=section_tag,
                )
                return AudioDownloadResult(
                    file_path=out_path,
                    title=stem,
                    duration=_probe_duration(out_path),
                    cover_url=None,
                    platform="hls",
                    video_id=video_id,
                    raw_info={"source_url": url, "engine": "ffmpeg_hls"},
                    video_path=video_out if (want_video or need_video) else None,
                )
            except Exception as ff_exc:
                _raise_classified(ff_exc, url)
                raise  # unreachable

    def _download_direct(
        self,
        url: str,
        output_dir: str,
        *,
        quality: str = "medium",
        want_video: bool = False,
        need_video: bool = False,
        skip_download: bool = False,
        section: Optional[str] = None,
    ) -> AudioDownloadResult:
        section_bounds = parse_section(section)
        section_tag = format_section_tag(section)
        parsed = urlparse(url)
        filename = unquote(Path(parsed.path).name)
        ext = Path(filename).suffix.lower() or ".mp4"
        stem = _sanitize_filename_stem(Path(filename).stem, f"media_{_url_hash(url)}")
        video_id = f"{stem}_{_url_hash(url)[:6]}"
        suffix = f"_{section_tag}" if section_tag else ""
        is_audio_src = ext in _AUDIO_EXTS
        is_image_src = ext in _IMAGE_EXTS

        if is_image_src:
            try:
                post = GalleryPost(
                    post_id=video_id,
                    platform="direct",
                    title=stem,
                    page_url=url,
                    referer=f"{parsed.scheme or 'https'}://{parsed.netloc}/" if parsed.netloc else url,
                    items=[GalleryItem(url=url, caption=stem)],
                    post_text=f"# {stem}",
                    media_kind="gallery",
                )
                return self._gallery_to_result(
                    post,
                    output_dir,
                    platform="direct",
                    skip_download=skip_download,
                    require_images=True,
                )
            except Exception as exc:
                _raise_classified(exc, url)
                raise  # unreachable

        raw_path = os.path.join(output_dir, f"{video_id}{ext}")
        if skip_download:
            return AudioDownloadResult(
                file_path=raw_path,
                title=stem,
                duration=0.0,
                cover_url=None,
                platform="direct",
                video_id=video_id,
                raw_info={"source_url": url, "ext": ext.lstrip(".")},
                video_path=None,
            )

        try:
            self._stream_download_file(url, raw_path)
            if want_video:
                if section_bounds is not None:
                    trimmed_path = os.path.join(output_dir, f"{video_id}{suffix}{ext}")
                    self._trim_media_ffmpeg(raw_path, trimmed_path, section_bounds, audio_only=False)
                    final_video = trimmed_path
                else:
                    final_video = raw_path
                return AudioDownloadResult(
                    file_path=final_video,
                    title=stem,
                    duration=_probe_duration(final_video),
                    cover_url=None,
                    platform="direct",
                    video_id=video_id,
                    raw_info={"source_url": url, "ext": ext.lstrip(".")},
                    video_path=final_video,
                )

            # 请求音频
            if is_audio_src and section_bounds is None:
                return AudioDownloadResult(
                    file_path=raw_path,
                    title=stem,
                    duration=_probe_duration(raw_path),
                    cover_url=None,
                    platform="direct",
                    video_id=video_id,
                    raw_info={"source_url": url, "ext": ext.lstrip(".")},
                    video_path=None,
                )

            audio_path = os.path.join(output_dir, f"{video_id}{suffix}.mp3")
            self._extract_audio_ffmpeg(
                raw_path,
                audio_path,
                quality=quality,
                section_bounds=section_bounds,
            )
            video_out: Optional[str] = None
            if need_video and not is_audio_src:
                if section_bounds is not None:
                    trimmed_video = os.path.join(output_dir, f"{video_id}{suffix}{ext}")
                    self._trim_media_ffmpeg(raw_path, trimmed_video, section_bounds, audio_only=False)
                    video_out = trimmed_video
                else:
                    video_out = raw_path
            return AudioDownloadResult(
                file_path=audio_path,
                title=stem,
                duration=_probe_duration(audio_path),
                cover_url=None,
                platform="direct",
                video_id=video_id,
                raw_info={"source_url": url, "ext": ext.lstrip(".")},
                video_path=video_out,
            )
        except Exception as exc:
            _raise_classified(exc, url)
            raise  # unreachable

    def _dispatch(
        self,
        video_url: str,
        output_dir: Union[str, None],
        *,
        quality: DownloadQuality = "medium",
        want_video: bool = False,
        need_video: bool = False,
        skip_download: bool = False,
        section: Optional[str] = None,
    ) -> AudioDownloadResult:
        # 优先校验 section，非法时间段立刻抛出 ValueError
        parse_section(section)
        resolved = resolve_link(video_url)
        canonical_url = resolved["canonical_url"]
        platform = resolved["platform"]

        target_dir = output_dir or get_data_dir() or self.cache_data
        os.makedirs(target_dir, exist_ok=True)

        if platform == "xiaohongshu":
            return self._download_xiaohongshu(
                canonical_url,
                target_dir,
                quality=str(getattr(quality, "value", quality)),
                want_video=want_video,
                need_video=need_video,
                skip_download=skip_download,
                section=section,
            )
        if platform == "wechat":
            try:
                article_res = self._download_article_page(
                    canonical_url,
                    "wechat",
                    target_dir,
                    skip_download=skip_download,
                )
                if article_res is not None:
                    return article_res
                raise RuntimeError("未能解析微信公众号图文正文，请检查链接是否为有效公众号文章")
            except Exception as exc:
                _raise_classified(exc, canonical_url)
                raise  # unreachable
        if platform == "hls":
            return self._download_hls(
                canonical_url,
                target_dir,
                quality=str(getattr(quality, "value", quality)),
                want_video=want_video,
                need_video=need_video,
                skip_download=skip_download,
                section=section,
            )
        if platform == "direct":
            return self._download_direct(
                canonical_url,
                target_dir,
                quality=str(getattr(quality, "value", quality)),
                want_video=want_video,
                need_video=need_video,
                skip_download=skip_download,
                section=section,
            )

        # X / Twitter：当 yt-dlp 未被测试桩替换时，优先用 api.fxtwitter.com 高速探测 X 长文（article）、多图帖或 video.twimg.com 直链，避免直连 x.com 超时
        ydl_is_real = getattr(yt_dlp.YoutubeDL, "__module__", "").startswith("yt_dlp")
        x_direct_video: Optional[Dict[str, Any]] = None
        if platform == "x" and ydl_is_real:
            try:
                x_post, x_video_meta = fetch_x_via_fxtwitter(canonical_url, proxy=self._get_proxy())
                if x_post is not None:
                    return self._gallery_to_result(
                        x_post,
                        target_dir,
                        platform="x",
                        cookie=self._get_cookie("x"),
                        skip_download=skip_download,
                        require_images=False,
                    )
                x_direct_video = x_video_meta
            except Exception as exc:
                logger.info("FxTwitter 探测未命中，继续常规提取 (%s): %s", canonical_url, exc)

        if platform == "x" and "/article/" in (urlparse(canonical_url).path or "").lower():
            try:
                x_article = self._download_article_page(
                    canonical_url,
                    "x",
                    target_dir,
                    skip_download=skip_download,
                )
                if x_article is not None:
                    return x_article
            except Exception as exc:
                logger.info("X 长文直连提取未命中，回退 yt-dlp (%s): %s", canonical_url, exc)

        try:
            return self._download_via_ytdlp(
                canonical_url,
                platform,
                target_dir,
                quality=str(getattr(quality, "value", quality)),
                want_video=want_video,
                need_video=need_video,
                skip_download=skip_download,
                section=section,
            )
        except Exception as exc:
            # X 视频推文在无代理直连 x.com 超时时，自动使用已探明的 video.twimg.com CDN 直链下载
            if platform == "x" and x_direct_video and x_direct_video.get("video_url"):
                try:
                    vid = str(x_direct_video["id"])
                    section_bounds = parse_section(section)
                    section_tag = format_section_tag(section)
                    suffix = f"_{section_tag}" if section_tag else ""
                    raw_mp4 = os.path.join(target_dir, f"{vid}.mp4")
                    final_mp4 = os.path.join(target_dir, f"{vid}{suffix}.mp4")
                    final_mp3 = os.path.join(target_dir, f"{vid}{suffix}.mp3")
                    if not skip_download:
                        self._stream_download_file(x_direct_video["video_url"], raw_mp4)
                        if section_bounds is not None:
                            self._trim_media_ffmpeg(raw_mp4, final_mp4, section_bounds, audio_only=False)
                        else:
                            final_mp4 = raw_mp4
                        if not want_video:
                            self._extract_audio_ffmpeg(final_mp4, final_mp3, quality=str(getattr(quality, "value", quality)))
                    dur = float(x_direct_video.get("duration") or 0.0) or (0.0 if skip_download else _probe_duration(final_mp4))
                    return AudioDownloadResult(
                        file_path=final_mp4 if want_video else final_mp3,
                        title=x_direct_video["title"],
                        duration=dur,
                        cover_url=x_direct_video.get("thumbnail"),
                        platform="x",
                        video_id=vid,
                        raw_info={
                            "source_url": x_direct_video.get("webpage_url") or canonical_url,
                            "uploader": x_direct_video.get("uploader"),
                        },
                        video_path=(final_mp4 if (want_video or need_video) and not skip_download else None),
                    )
                except Exception as v_exc:
                    logger.warning("X 视频 CDN 直链回退失败 (%s): %s", canonical_url, v_exc)
            # 当网页不含视频流（如 X 图文帖、技术博客、通用专栏长文）时，自动回退尝试 DOM 图文长文提取
            if platform in ("x", "generic"):
                diag = classify_download_error(exc, canonical_url)
                if diag["code"] in ("unsupported", "no_media"):
                    try:
                        fallback_article = self._download_article_page(
                            canonical_url,
                            platform,
                            target_dir,
                            skip_download=skip_download,
                        )
                        if fallback_article is not None:
                            return fallback_article
                    except Exception as art_exc:
                        logger.debug("网页图文回退提取未命中 (%s): %s", canonical_url, art_exc)
            _raise_classified(exc, canonical_url)
            raise  # unreachable

    def download(
        self,
        video_url: str,
        output_dir: str = None,
        quality: DownloadQuality = "fast",
        need_video: Optional[bool] = False,
        skip_download: bool = False,
        section: Optional[str] = None,
    ) -> AudioDownloadResult:
        return self._dispatch(
            video_url,
            output_dir,
            quality=quality,
            want_video=False,
            need_video=bool(need_video),
            skip_download=skip_download,
            section=section,
        )

    def download_video(
        self,
        video_url: str,
        output_dir: Union[str, None] = None,
        section: Optional[str] = None,
    ) -> str:
        result = self._dispatch(
            video_url,
            output_dir,
            quality="medium",
            want_video=True,
            need_video=True,
            skip_download=False,
            section=section,
        )
        video_path = result.video_path or result.file_path
        if not video_path or not os.path.exists(video_path):
            raise FileNotFoundError(f"视频文件未找到: {video_path}")
        return video_path

    def download_media_bundle(
        self,
        video_url: str,
        output_dir: Union[str, None] = None,
        *,
        audio_only: bool = False,
        quality: str = "medium",
        section: Optional[str] = None,
    ) -> Dict[str, Any]:
        result = self._dispatch(
            video_url,
            output_dir,
            quality=quality,
            want_video=not audio_only,
            need_video=not audio_only,
            skip_download=False,
            section=section,
        )
        raw_info = result.raw_info or {}
        if raw_info.get("is_image_post"):
            images = [Path(p) for p in (raw_info.get("gallery_images") or []) if p and Path(p).is_file()]
            lives = [Path(p) for p in (raw_info.get("live_videos") or []) if p and Path(p).is_file()]
            target_root = Path(output_dir) if output_dir else Path(get_data_dir()) / "downloads"
            safe_stem = _sanitize_filename_stem(result.title, result.video_id)[:48]
            bundle_dir = target_root / f"{safe_stem}_{result.video_id[:16]}"
            bundle_dir.mkdir(parents=True, exist_ok=True)
            copied_first: Optional[Path] = None
            for img in images:
                dst = bundle_dir / img.name
                if img.resolve() != dst.resolve():
                    shutil.copy2(img, dst)
                if copied_first is None:
                    copied_first = dst
            for lv in lives:
                dst = bundle_dir / lv.name
                if lv.resolve() != dst.resolve():
                    shutil.copy2(lv, dst)
            if raw_info.get("post_text"):
                (bundle_dir / "post.md").write_text(str(raw_info["post_text"]), encoding="utf-8")
            first_path = copied_first or Path(result.file_path)
            return {
                "media_kind": raw_info.get("media_kind") or "gallery",
                "title": result.title,
                "file_path": str(first_path),
                "file_count": len(images),
            }
        saved = Path(result.file_path if audio_only else (result.video_path or result.file_path))
        return {
            "media_kind": "audio" if audio_only else "video",
            "title": result.title or saved.stem,
            "file_path": str(saved),
            "file_count": 1,
        }


class MediaDownloadManager:
    """独立媒体下载后台队列（仅下载视频/音频，不生成笔记），文件直接落盘至视频区可见目录。"""

    def __init__(
        self,
        max_workers: int = 2,
        max_history: int = 100,
        output_dir: Optional[Union[str, Path]] = None,
        downloader_resolver: Optional[Callable[[str], Downloader]] = None,
    ):
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="media-dl")
        self._lock = threading.Lock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._futures: Dict[str, Future] = {}
        self._max_history = max_history
        self._custom_output_dir = Path(output_dir) if output_dir else None
        self._downloader_resolver = downloader_resolver

    def _download_dir(self) -> Path:
        if self._custom_output_dir is not None:
            target = self._custom_output_dir
        else:
            target = Path(get_data_dir()).resolve() / "downloads"
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _resolve_downloader(self, platform: str) -> Downloader:
        if self._downloader_resolver is not None:
            return self._downloader_resolver(platform)
        from app.services.constant import SUPPORT_PLATFORM_MAP

        return SUPPORT_PLATFORM_MAP.get(platform) or UniversalDownloader()

    def _compute_media_url(self, file_path: Path) -> str:
        try:
            data_root = Path(get_data_dir()).resolve()
            rel = file_path.resolve().relative_to(data_root)
            return f"/media/{rel.as_posix()}"
        except ValueError:
            return f"/media/downloads/{file_path.name}"

    def _prune_locked(self) -> None:
        if len(self._jobs) <= self._max_history:
            return
        ordered = sorted(self._jobs.values(), key=lambda j: j["created_at"])
        for job in ordered[: len(self._jobs) - self._max_history]:
            jid = job["job_id"]
            if job["status"] in ("done", "failed"):
                self._jobs.pop(jid, None)
                self._futures.pop(jid, None)

    def _update_job(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.update(fields)

    def _run_job(
        self,
        job_id: str,
        canonical_url: str,
        platform: str,
        label: str,
        audio_only: bool,
        quality: str,
        section: Optional[str],
    ) -> None:
        self._update_job(
            job_id,
            status="downloading",
            progress=15,
            message=f"正在下载{label}...",
        )
        try:
            downloader = self._resolve_downloader(platform)
            dl_dir = str(self._download_dir())

            if hasattr(downloader, "download_media_bundle"):
                bundle = downloader.download_media_bundle(
                    canonical_url,
                    output_dir=dl_dir,
                    audio_only=audio_only,
                    quality=quality,
                    section=section,
                )
                saved_path = Path(bundle["file_path"])
                title = bundle.get("title") or saved_path.stem
                media_kind = bundle.get("media_kind") or ("audio" if audio_only else "video")
                file_count = int(bundle.get("file_count") or 1)
                done_msg = (
                    f"图文下载完成（共 {file_count} 张原图），已存入媒体库"
                    if media_kind in ("gallery", "article")
                    else "下载完成，已存入视频区"
                )
            elif audio_only:
                result = downloader.download(
                    canonical_url,
                    output_dir=dl_dir,
                    quality=quality,
                    need_video=False,
                    skip_download=False,
                    section=section,
                )
                saved_path = Path(result.file_path)
                title = result.title or saved_path.stem
                media_kind = "audio"
                file_count = 1
                done_msg = "下载完成，已存入视频区"
            else:
                video_path = downloader.download_video(
                    canonical_url,
                    output_dir=dl_dir,
                    section=section,
                )
                saved_path = Path(video_path)
                title = saved_path.stem
                media_kind = "video"
                file_count = 1
                done_msg = "下载完成，已存入视频区"

            self._update_job(
                job_id,
                title=title,
                status="done",
                progress=100,
                message=done_msg,
                hint="",
                file_path=str(saved_path),
                media_url=self._compute_media_url(saved_path),
                media_kind=media_kind,
                file_count=file_count,
            )
        except Exception as exc:
            diag = classify_download_error(exc, canonical_url)
            logger.warning("独立下载任务失败 (job_id=%s, url=%s): %s", job_id, canonical_url, exc)
            self._update_job(
                job_id,
                status="failed",
                progress=0,
                message=diag["message"],
                hint=diag["hint"],
            )

    def start_download(
        self,
        url: str,
        *,
        audio_only: bool = False,
        quality: str = "medium",
        section: Optional[str] = None,
    ) -> Dict[str, Any]:
        resolved = resolve_link(url)
        # 同步校验 section 格式，无效直接抛出 ValueError 给 API 层返回 400
        parse_section(section)

        job_id = uuid.uuid4().hex[:12]
        canonical_url = resolved["canonical_url"]
        platform = resolved["platform"]
        label = resolved["label"]
        record: Dict[str, Any] = {
            "job_id": job_id,
            "url": canonical_url,
            "platform": platform,
            "label": label,
            "title": "",
            "status": "pending",
            "progress": 0,
            "message": "已加入下载队列",
            "hint": "",
            "file_path": "",
            "media_url": "",
            "audio_only": bool(audio_only),
            "section": section or "",
            "created_at": time.time(),
        }
        with self._lock:
            self._jobs[job_id] = record
            self._prune_locked()
            future = self._executor.submit(
                self._run_job,
                job_id,
                canonical_url,
                platform,
                label,
                bool(audio_only),
                quality,
                section,
            )
            self._futures[job_id] = future

        return {
            "job_id": job_id,
            "status": "pending",
            "platform": platform,
            "label": label,
            "url": canonical_url,
        }

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self._lock:
            items = [dict(job) for job in self._jobs.values()]
        items.sort(key=lambda item: item["created_at"], reverse=True)
        return items

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job is not None else None

    def wait(self, job_id: str, timeout: float = 10.0) -> Optional[Dict[str, Any]]:
        with self._lock:
            future = self._futures.get(job_id)
        if future is not None:
            future.result(timeout=timeout)
        return self.get_job(job_id)


media_download_manager = MediaDownloadManager()
