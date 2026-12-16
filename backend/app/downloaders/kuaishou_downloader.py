"""墨舟笔记快手音视频下载器（流式落盘 + 时间区间无损裁剪 + 音轨提取）。"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import requests

from app.downloaders.base import Downloader, build_http_session
from app.downloaders.kuaishou_helper.kuaishou import KuaiShou
from app.enmus.note_enums import DownloadQuality
from app.models.audio_model import AudioDownloadResult
from app.utils.download_errors import classify_download_error, format_download_error
from app.utils.link_router import extract_first_url, format_section_tag, parse_section
from app.utils.path_helper import get_data_dir
from ffmpeg_helper import get_ffmpeg_bin

_ORIG_REQUESTS_GET = requests.get
_STREAM_SESSION = build_http_session(pool_connections=2, pool_maxsize=4)
_STREAM_CHUNK_BYTES = 1024 * 1024


def _resolve_ffmpeg_exec() -> str:
    resolved = get_ffmpeg_bin()
    if resolved and resolved != "ffmpeg":
        return resolved
    return shutil.which("ffmpeg") or "ffmpeg"


def _clean_caption(raw_caption: str | None) -> str:
    text = (raw_caption or "").strip().replace("\r", " ").replace("\n", " ")
    return "_".join(text.split())[:50] or "kuaishou_video"


def _stream_to_file(media_url: str, target_path: str) -> None:
    part_path = f"{target_path}.part"
    getter = requests.get if requests.get is not _ORIG_REQUESTS_GET else _STREAM_SESSION.get
    resp = getter(media_url, stream=True, timeout=(15, 60))
    try:
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP Error {resp.status_code}")
        with open(part_path, "wb") as out_fp:
            for block in resp.iter_content(_STREAM_CHUNK_BYTES):
                if block:
                    out_fp.write(block)
        os.replace(part_path, target_path)
    except Exception:
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
        raise
    finally:
        close_fn = getattr(resp, "close", None)
        if callable(close_fn):
            close_fn()


class KuaiShouDownloader(Downloader):
    """墨舟快手视频与伴音下载实现。"""

    def __init__(self) -> None:
        super().__init__()

    def download(
        self,
        video_url: str,
        output_dir: str | None = None,
        quality: DownloadQuality | str = "fast",
        need_video: bool | None = False,
        skip_download: bool = False,
        section: str | None = None,
    ) -> AudioDownloadResult:
        _ = (quality, need_video)
        bounds = parse_section(section)
        section_tag = format_section_tag(section)
        clean_url = extract_first_url(video_url) or video_url

        dest_dir = output_dir if output_dir is not None else get_data_dir()
        if not dest_dir:
            dest_dir = getattr(self, "cache_data", None) or get_data_dir()
        Path(dest_dir).mkdir(parents=True, exist_ok=True)

        try:
            detail_payload = KuaiShou().run(clean_url)
            photo = detail_payload["visionVideoDetail"]["photo"]
            vid = str(photo["id"])
            raw_caption = str(photo.get("caption") or "")
            short_title = _clean_caption(raw_caption)
            tag_names = ",".join(
                str(item["name"])
                for item in (detail_payload.get("tags") or [])
                if isinstance(item, dict) and item.get("name")
            )

            suffix = f"_{section_tag}" if section_tag else ""
            source_mp4 = os.path.join(dest_dir, f"{vid}.mp4")
            clipped_mp4 = os.path.join(dest_dir, f"{vid}{suffix}.mp4")
            target_mp3 = os.path.join(dest_dir, f"{vid}{suffix}.mp3")

            if skip_download or os.path.exists(target_mp3):
                existing_video = (
                    clipped_mp4 if (not skip_download and os.path.exists(clipped_mp4)) else None
                )
                return AudioDownloadResult(
                    file_path=target_mp3,
                    title=short_title,
                    duration=photo.get("duration", 0),
                    cover_url=photo.get("coverUrl"),
                    platform="kuaishou",
                    video_id=vid,
                    raw_info={"tags": tag_names},
                    video_path=existing_video,
                )

            if not os.path.exists(source_mp4):
                media_url = photo.get("photoUrl")
                if not media_url:
                    raise ValueError(f"快手作品未返回可用视频直链: {vid}")
                _stream_to_file(str(media_url), source_mp4)

            ffmpeg_exec = _resolve_ffmpeg_exec()
            active_mp4 = source_mp4
            if bounds is not None:
                start_sec, end_sec = bounds
                trim_cmd = [ffmpeg_exec, "-y", "-ss", str(start_sec), "-i", source_mp4]
                if end_sec is not None:
                    trim_cmd.extend(["-t", str(end_sec - start_sec)])
                trim_cmd.extend(["-c", "copy", clipped_mp4])
                subprocess.run(
                    trim_cmd,
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                active_mp4 = clipped_mp4

            extract_cmd = [
                ffmpeg_exec,
                "-y",
                "-i",
                active_mp4,
                "-vn",
                "-acodec",
                "libmp3lame",
                target_mp3,
            ]
            subprocess.run(
                extract_cmd,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            return AudioDownloadResult(
                file_path=target_mp3,
                title=raw_caption or short_title,
                duration=photo.get("duration", 0),
                cover_url=photo.get("coverUrl"),
                platform="kuaishou",
                video_id=vid,
                raw_info={"tags": tag_names},
                video_path=active_mp4,
            )
        except Exception as exc:
            diagnosis = classify_download_error(exc, clean_url)
            readable = format_download_error(exc, clean_url)
            if diagnosis["code"] in ("network", "rate_limited"):
                raise ConnectionError(readable) from exc
            raise ValueError(readable) from exc

    def download_video(
        self,
        video_url: str,
        output_dir: str | None = None,
        section: str | None = None,
    ) -> str:
        result = self.download(video_url, output_dir, need_video=True, section=section)
        if not result.video_path:
            raise FileNotFoundError(f"快手视频下载失败: {video_url}")
        return result.video_path


__all__ = ["KuaiShouDownloader"]
