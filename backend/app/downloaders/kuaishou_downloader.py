import os
import shutil
import subprocess
from abc import ABC
from typing import Union, Optional

import requests

from app.downloaders.base import Downloader
from app.downloaders.kuaishou_helper.kuaishou import KuaiShou
from app.enmus.note_enums import DownloadQuality
from app.models.audio_model import AudioDownloadResult
from app.utils.download_errors import classify_download_error, format_download_error
from app.utils.link_router import extract_first_url, format_section_tag, parse_section
from app.utils.path_helper import get_data_dir


def _ffmpeg_bin() -> str:
    custom = os.getenv("FFMPEG_BIN_PATH")
    if custom:
        candidate = os.path.join(custom, "ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        if os.path.isfile(candidate):
            return candidate
        if os.path.isfile(custom):
            return custom
    return shutil.which("ffmpeg") or "ffmpeg"


class KuaiShouDownloader(Downloader, ABC):
    def __init__(self):
        super().__init__()

    def download(
        self,
        video_url: str,
        output_dir: Union[str, None] = None,
        quality: str = "fast",
        need_video: Optional[bool] = False,
        skip_download: bool = False,
        section: Optional[str] = None,
    ) -> AudioDownloadResult:
        section_bounds = parse_section(section)
        section_tag = format_section_tag(section)
        clean_url = extract_first_url(video_url) or video_url

        if output_dir is None:
            output_dir = get_data_dir()
        if not output_dir:
            output_dir = self.cache_data
        os.makedirs(output_dir, exist_ok=True)

        try:
            ks = KuaiShou()
            video_raw_info = ks.run(clean_url)
            photo_info = video_raw_info['visionVideoDetail']['photo']
            video_id = photo_info['id']
            title = photo_info['caption'].strip().replace('\n', '').replace(' ', '_')[:50]
            suffix = f"_{section_tag}" if section_tag else ""
            raw_mp4_path = os.path.join(output_dir, f"{video_id}.mp4")
            mp4_path = os.path.join(output_dir, f"{video_id}{suffix}.mp4")
            mp3_path = os.path.join(output_dir, f"{video_id}{suffix}.mp3")
            tags = ','.join(tag['name'] for tag in video_raw_info.get('tags', []) if tag.get('name'))

            if skip_download or os.path.exists(mp3_path):
                return AudioDownloadResult(
                    file_path=mp3_path,
                    title=title,
                    duration=photo_info['duration'],
                    cover_url=photo_info['coverUrl'],
                    platform="kuaishou",
                    video_id=video_id,
                    raw_info={'tags': tags},
                    video_path=mp4_path if not skip_download and os.path.exists(mp4_path) else None,
                )

            # 下载原始 mp4 视频
            if not os.path.exists(raw_mp4_path):
                resp = requests.get(photo_info['photoUrl'], stream=True, timeout=(15, 60))
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP Error {resp.status_code}")
                with open(raw_mp4_path, "wb") as f:
                    for chunk in resp.iter_content(1024 * 1024):
                        if chunk:
                            f.write(chunk)

            ffmpeg = _ffmpeg_bin()
            if section_bounds is not None:
                start_sec, end_sec = section_bounds
                trim_cmd = [ffmpeg, "-y", "-ss", str(start_sec), "-i", raw_mp4_path]
                if end_sec is not None:
                    trim_cmd.extend(["-t", str(end_sec - start_sec)])
                trim_cmd.extend(["-c", "copy", mp4_path])
                subprocess.run(trim_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                mp4_path = raw_mp4_path

            # 使用 ffmpeg 转换为 mp3
            audio_cmd = [ffmpeg, "-y", "-i", mp4_path, "-vn", "-acodec", "libmp3lame", mp3_path]
            subprocess.run(audio_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            return AudioDownloadResult(
                file_path=mp3_path,
                title=photo_info['caption'],
                duration=photo_info['duration'],
                cover_url=photo_info['coverUrl'],
                platform="kuaishou",
                video_id=video_id,
                raw_info={'tags': tags},
                video_path=mp4_path,
            )
        except Exception as exc:
            diag = classify_download_error(exc, clean_url)
            formatted = format_download_error(exc, clean_url)
            if diag["code"] in ("network", "rate_limited"):
                raise ConnectionError(formatted) from exc
            raise ValueError(formatted) from exc

    def download_video(
        self,
        video_url: str,
        output_dir: Union[str, None] = None,
        section: Optional[str] = None,
    ) -> str:
        return self.download(video_url, output_dir, need_video=True, section=section).video_path
