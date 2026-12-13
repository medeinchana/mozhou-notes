import os
import json
import re
from pathlib import Path
from http.cookies import SimpleCookie
from typing import Any, Dict, List, Optional

import requests
import yt_dlp
from requests.cookies import create_cookie
from yt_dlp.utils import DownloadError

from app.downloaders.base import Downloader, YDL_RETRY_OPTS, QUALITY_MAP
from app.enmus.note_enums import DownloadQuality
from app.models.audio_model import AudioDownloadResult
from app.services.cookie_manager import CookieConfigManager
from app.services.task_recovery import is_temporary_failure
from app.utils.douyin_url import normalize_douyin_url
from app.utils.download_errors import classify_download_error, format_download_error
from app.utils.link_router import format_section_tag, ytdlp_download_ranges
from app.utils.path_helper import get_data_dir

MOBILE_UA = (
    'Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) '
    'AppleWebKit/605.1.15 Version/16.0 Mobile/15E148 Safari/604.1'
)
TITLE_MAX_CHARS = 72


def clean_douyin_title(desc: str, video_id: str = "") -> str:
    """从第一个独立话题(#)或提及(@)处截断抖音文案作为干净标题，保留 C#、邮箱等紧挨字母数字的符号。"""
    text = desc or ""
    cut = len(text)
    prev: Optional[str] = None
    for idx, ch in enumerate(text):
        if ch in ("#", "@") and not (prev is not None and prev.isascii() and prev.isalnum()):
            cut = idx
            break
        prev = ch

    cleaned = " ".join(text[:cut].split()).strip()
    if not cleaned:
        cleaned = " ".join(text.split()).strip()
    if not cleaned:
        cleaned = video_id or "抖音视频"
    if len(cleaned) > TITLE_MAX_CHARS:
        return cleaned[: TITLE_MAX_CHARS - 3] + "..."
    return cleaned


def pick_douyin_url(url_list: Optional[List[Any]]) -> Optional[str]:
    """优先挑选 CDN 直链，将容易被限流的 aweme/v1/play/ 接口地址留作兜底。"""
    if not isinstance(url_list, list):
        return None
    valid = [u for u in url_list if isinstance(u, str) and u.startswith(("http://", "https://"))]
    if not valid:
        return None
    for candidate in valid:
        if "aweme/v1" not in candidate:
            return candidate
    return valid[0]


def drop_weak_h265(formats: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """过滤掉码率低于最优 h264 的低码率 h265 格式（常见于伪 4K adapt_lowest），无 h264 时全部保留。"""
    h264_bitrates = [
        float(fmt.get("tbr") or 0.0)
        for fmt in formats
        if fmt.get("vcodec") == "h264" and float(fmt.get("tbr") or 0.0) > 0
    ]
    if not h264_bitrates:
        return formats
    best_h264 = max(h264_bitrates)
    return [
        fmt
        for fmt in formats
        if fmt.get("vcodec") == "h264" or float(fmt.get("tbr") or 0.0) > best_h264
    ]


def _safe_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = int(value)
        return num if num > 0 else None
    except (TypeError, ValueError):
        return None


def _build_douyin_formats(video: Dict[str, Any], headers: Dict[str, str]) -> List[Dict[str, Any]]:
    formats: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()

    def _add_addr(
        format_id: str,
        addr: Any,
        *,
        is_h265: bool,
        tbr_kbps: Optional[float] = None,
        fps: Optional[int] = None,
    ) -> None:
        if not isinstance(addr, dict):
            return
        url_key = str(addr.get("url_key") or format_id)
        key_lower = f"{url_key} {format_id}".lower()
        # 丢弃兼容性极差的 bytevc2 (H.266) 格式
        if "bytevc2" in key_lower or "h266" in key_lower:
            return
        if url_key in seen_keys:
            return
        picked_url = pick_douyin_url(addr.get("url_list"))
        if not picked_url:
            return
        seen_keys.add(url_key)
        entry: Dict[str, Any] = {
            "format_id": format_id,
            "url": picked_url,
            "ext": "mp4",
            "protocol": "https",
            "vcodec": "h265" if is_h265 else "h264",
            "acodec": "aac",
            "http_headers": headers,
        }
        for key, raw_val in (
            ("width", addr.get("width")),
            ("height", addr.get("height")),
            ("filesize", addr.get("data_size")),
            ("fps", fps),
        ):
            num = _safe_int(raw_val)
            if num is not None:
                entry[key] = num
        if tbr_kbps is not None and tbr_kbps > 0:
            entry["tbr"] = tbr_kbps
        formats.append(entry)

    bit_rates = video.get("bit_rate")
    if isinstance(bit_rates, list):
        for idx, br in enumerate(bit_rates):
            if not isinstance(br, dict):
                continue
            addr = br.get("play_addr")
            gear = br.get("gear_name") or f"br{br.get('bit_rate') or idx}"
            url_key = str((addr or {}).get("url_key") or "") if isinstance(addr, dict) else ""
            is_h265 = bool(
                (br.get("is_h265") or 0) != 0
                or (br.get("is_bytevc1") or 0) != 0
                or "bytevc1" in url_key.lower()
                or "h265" in url_key.lower()
            )
            raw_rate = _safe_int(br.get("bit_rate"))
            tbr_kbps = (raw_rate / 1000.0) if raw_rate else None
            _add_addr(
                str(gear),
                addr,
                is_h265=is_h265,
                tbr_kbps=tbr_kbps,
                fps=_safe_int(br.get("FPS") or br.get("fps")),
            )

    if not formats and isinstance(video.get("play_addr"), dict):
        is_h265 = bool((video.get("is_h265") or 0) != 0 or (video.get("is_bytevc1") or 0) != 0)
        _add_addr("share-0", video["play_addr"], is_h265=is_h265)

    return drop_weak_h265(formats)


class DouyinDownloader(Downloader):
    def __init__(self, cookie=None):
        super().__init__()
        self.cookie = cookie

    def _resolve_url(self, text: str) -> str:
        url = normalize_douyin_url(text)
        if url.startswith('https://v.douyin.com/'):
            # 抖音短链的桌面 HEAD 与移动端 GET 跳转并不一致。
            with requests.get(url, headers={
                'User-Agent': MOBILE_UA,
            }, allow_redirects=True, stream=True, timeout=(10, 30)) as response:
                response.raise_for_status()
                url = normalize_douyin_url(response.url)
            if url.startswith('https://v.douyin.com/'):
                raise ValueError('抖音短链接未能解析，请重新复制分享链接。')
        return url

    def _share_info(self, url: str, cookies: SimpleCookie) -> dict | None:
        # 移动分享页携带视频数据，避免只依赖需要额外签名的桌面详情 API。
        with requests.Session() as session:
            session.headers.update({'User-Agent': MOBILE_UA, 'Referer': 'https://www.douyin.com/'})
            for name, value in cookies.items():
                session.cookies.set(name, value.value, domain='.douyin.com', path='/')
            response = session.get(url, timeout=(10, 30))
            response.raise_for_status()
            match = re.search(r'window\._ROUTER_DATA\s*=\s*(.*?)</script>', response.text, re.S)
            if not match:
                return None
            try:
                state = json.loads(match.group(1).strip().rstrip(';'))
            except ValueError:
                return None
        items = state.get('loaderData', {}).get('video_(id)/page', {}).get('videoInfoRes', {}).get('item_list') or []
        video_id = url.rsplit('/', 1)[-1]
        detail = next((item for item in items if str(item.get('aweme_id')) == video_id), None)
        if not detail:
            return None
        video = detail.get('video') or {}
        headers = {'User-Agent': MOBILE_UA, 'Referer': 'https://www.douyin.com/'}
        formats = _build_douyin_formats(video, headers)
        if not formats:
            return None
        cover = (
            pick_douyin_url((video.get('origin_cover') or {}).get('url_list'))
            or pick_douyin_url((video.get('cover') or {}).get('url_list'))
        )
        raw_desc = detail.get('desc') or ''
        return {
            'id': video_id,
            'title': clean_douyin_title(raw_desc, video_id),
            'description': raw_desc,
            'duration': (video.get('duration') or 0) / 1000,
            'thumbnail': cover,
            'uploader': (detail.get('author') or {}).get('nickname'),
            'webpage_url': url,
            'formats': formats,
            'http_headers': headers,
        }

    def _extract(
        self,
        text,
        output_dir,
        quality='medium',
        *,
        video=False,
        skip_download=False,
        section: Optional[str] = None,
    ):
        ranges = ytdlp_download_ranges(section)
        section_tag = format_section_tag(section)
        url = self._resolve_url(text)
        template = f'%(id)s_{section_tag}.%(ext)s' if section_tag else '%(id)s.%(ext)s'
        options = {
            **YDL_RETRY_OPTS,
            'outtmpl': os.path.join(output_dir, template),
            'format': 'best[ext=mp4]/best',
            'noplaylist': True,
            'quiet': True,
            'noprogress': True,
            'ffmpeg_location': os.getenv('FFMPEG_BIN_PATH') or None,
        }
        if ranges is not None:
            options['download_ranges'] = ranges
        if not video:
            # 必须提取完整视频音轨；music.play_url 只是配乐，可能完全没有讲话。
            options['postprocessors'] = [{
                'key': 'FFmpegExtractAudio', 'preferredcodec': 'mp3',
                'preferredquality': QUALITY_MAP.get(quality, '64'),
            }]
            options['keepvideo'] = True
        cookie = self.cookie if self.cookie is not None else CookieConfigManager().get('douyin')
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                jar = SimpleCookie()
                if cookie:
                    # 浏览器可能带有无等号的扩展字段；整段 load 会静默丢弃全部 Cookie。
                    for field in cookie.split(';'):
                        jar.load(field.strip())
                    if not jar:
                        raise ValueError('未能识别 Cookie，请仅复制请求标头中 Cookie 的值后保存。')
                for name, morsel in jar.items():
                    ydl.cookiejar.set_cookie(create_cookie(
                        name, morsel.value, domain='.douyin.com', path='/', secure=True,
                    ))
                share_info = self._share_info(url, jar)
                info = (
                    ydl.process_ie_result(share_info, download=not skip_download)
                    if share_info
                    else ydl.extract_info(url, download=not skip_download)
                )
                media_path = ydl.prepare_filename(info)
                path = media_path if video or skip_download else str(Path(media_path).with_suffix('.mp3'))
                if not skip_download and (not Path(path).is_file() or Path(path).stat().st_size == 0):
                    raise RuntimeError('抖音媒体下载未完成，请重新尝试。')
                return info, path, media_path
        except DownloadError as exc:
            diag = classify_download_error(exc, url)
            formatted = format_download_error(exc, url)
            if is_temporary_failure(exc) or diag['code'] in ('network', 'rate_limited'):
                raise ConnectionError(formatted) from exc
            raise ValueError(formatted) from None

    def download(
        self,
        video_url: str,
        output_dir=None,
        quality: DownloadQuality = 'fast',
        need_video=False,
        skip_download=False,
        section: Optional[str] = None,
    ) -> AudioDownloadResult:
        output_dir = output_dir or get_data_dir()
        os.makedirs(output_dir, exist_ok=True)
        info, path, media_path = self._extract(
            video_url,
            output_dir,
            quality,
            skip_download=skip_download,
            section=section,
        )
        return AudioDownloadResult(
            file_path=path,
            title=info.get('title') or '抖音视频',
            duration=info.get('duration') or 0,
            cover_url=info.get('thumbnail'),
            platform='douyin',
            video_id=info['id'],
            raw_info={
                'tags': info.get('tags') or [],
                'source_url': info.get('webpage_url'),
                'uploader': info.get('uploader'),
            },
            video_path=media_path if need_video and not skip_download else None,
        )

    def download_video(
        self,
        video_url: str,
        output_dir=None,
        section: Optional[str] = None,
    ) -> str:
        output_dir = output_dir or get_data_dir()
        os.makedirs(output_dir, exist_ok=True)
        return self._extract(video_url, output_dir, video=True, section=section)[1]
