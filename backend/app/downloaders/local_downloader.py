import hashlib
import logging
import math
import os
import re
import shutil
import subprocess
import sys
from abc import ABC
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse

from app.downloaders.base import Downloader, QUALITY_MAP
from app.enmus.note_enums import DownloadQuality
from app.models.audio_model import AudioDownloadResult
from app.utils.link_router import format_section_tag, parse_section
from app.utils.path_helper import get_data_dir
from app.utils.video_helper import save_cover_to_static

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

VIDEO_SUFFIXES = frozenset({".mp4", ".mkv", ".webm", ".mov", ".flv"})
AUDIO_SUFFIXES = frozenset({".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg"})
IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
GALLERY_MANIFEST_SUFFIXES = frozenset({".json"})
ALLOWED_LOCAL_SUFFIXES = VIDEO_SUFFIXES | AUDIO_SUFFIXES | IMAGE_SUFFIXES | GALLERY_MANIFEST_SUFFIXES

_UPLOAD_PREFIX_RE = re.compile(r"^[0-9a-fA-F]{8}_(.+)$")


def _resolve_media_bin(name: str) -> str:
    """解析 ffmpeg / ffprobe 可执行文件：FFMPEG_BIN_PATH -> 内置 tools/ffmpeg/bin -> shutil.which。"""
    exe_names = (f"{name}.exe", name) if sys.platform == "win32" else (name,)

    env_bin = os.getenv("FFMPEG_BIN_PATH", "").strip()
    if env_bin:
        env_path = Path(env_bin)
        if env_path.is_file():
            if env_path.stem.lower() == name.lower():
                return str(env_path)
            for exe in exe_names:
                sibling = env_path.parent / exe
                if sibling.is_file():
                    return str(sibling)
        elif env_path.is_dir():
            for exe in exe_names:
                candidate = env_path / exe
                if candidate.is_file():
                    return str(candidate)

    project_root = Path(PROJECT_ROOT).resolve()
    for base in (project_root, project_root.parent):
        for exe in exe_names:
            candidate = base / "tools" / "ffmpeg" / "bin" / exe
            if candidate.is_file():
                return str(candidate)

    found = shutil.which(name)
    if found:
        return found

    return name


def _uploads_root() -> Path:
    return (Path(PROJECT_ROOT) / "uploads").resolve()


def _media_root() -> Path:
    return Path(get_data_dir()).resolve()


def _file_fingerprint(path: Path) -> str:
    try:
        stat = path.stat()
        raw = f"{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}"
    except OSError:
        raw = str(path)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def _clean_title(stem: str) -> str:
    match = _UPLOAD_PREFIX_RE.match(stem)
    if match and match.group(1).strip():
        return match.group(1).strip()
    return stem


class LocalDownloader(Downloader, ABC):
    def __init__(self):
        super().__init__()

    @staticmethod
    def _ensure_safe_subpath(root: Path, rel_path: str) -> Path:
        if not rel_path or "\x00" in rel_path or "\\" in rel_path:
            raise ValueError("非法的本地文件路径")
        rel_clean = rel_path.lstrip("/")
        if not rel_clean:
            raise ValueError("本地文件路径不能为空")
        parts = [part for part in rel_clean.split("/") if part]
        if not parts or any(part == ".." for part in parts):
            raise ValueError("不允许访问目录之外的本地文件路径")
        resolved_root = root.resolve()
        candidate = (resolved_root / Path(*parts)).resolve()
        if not candidate.is_relative_to(resolved_root):
            raise ValueError("不允许访问目录之外的本地文件路径")
        return candidate

    def resolve_local_path(self, video_url: str) -> Path:
        """安全解析 /uploads/<rel>、/media/<rel> 或受控根目录内的直接文件路径。"""
        if not video_url or not isinstance(video_url, str):
            raise ValueError("本地文件路径不能为空")
        raw = video_url.strip()
        if not raw or "\x00" in raw:
            raise ValueError("非法的本地文件路径")

        uploads_root = _uploads_root()
        media_root = _media_root()

        if raw.startswith("/uploads/") or raw == "/uploads":
            if "\\" in raw:
                raise ValueError("不允许访问目录之外的本地文件路径")
            parsed_path = unquote(urlparse(raw).path)
            if "\\" in parsed_path or "\x00" in parsed_path:
                raise ValueError("不允许访问目录之外的本地文件路径")
            rel = parsed_path[len("/uploads/"):] if parsed_path.startswith("/uploads/") else ""
            candidate = self._ensure_safe_subpath(uploads_root, rel)
        elif raw.startswith("/media/") or raw == "/media":
            if "\\" in raw:
                raise ValueError("不允许访问目录之外的本地文件路径")
            parsed_path = unquote(urlparse(raw).path)
            if "\\" in parsed_path or "\x00" in parsed_path:
                raise ValueError("不允许访问目录之外的本地文件路径")
            rel = parsed_path[len("/media/"):] if parsed_path.startswith("/media/") else ""
            candidate = self._ensure_safe_subpath(media_root, rel)
        else:
            lowered = raw.lower()
            if lowered.startswith(("http://", "https://")):
                raise ValueError("本地模式仅支持本地文件路径或 /uploads、/media 路径")
            if any(part == ".." for part in re.split(r"[/\\]", unquote(raw))):
                raise ValueError("不允许访问目录之外的本地文件路径")
            path_obj = Path(raw)
            if not path_obj.is_absolute():
                candidate = (Path(PROJECT_ROOT).resolve() / path_obj).resolve()
            else:
                candidate = path_obj.resolve()
            allowed_roots = [uploads_root, media_root]
            if not any(candidate.is_relative_to(root) for root in allowed_roots):
                raise ValueError("本地文件路径不在允许的媒体目录内")

        if not candidate.is_file():
            raise FileNotFoundError(f"本地文件不存在: {candidate}")

        if candidate.suffix.lower() not in ALLOWED_LOCAL_SUFFIXES:
            raise ValueError(f"不支持的本地媒体格式: {candidate.suffix or '无后缀'}")
        if candidate.suffix.lower() == ".json" and not candidate.name.endswith(".gallery.json"):
            raise ValueError(f"不支持的本地媒体格式: {candidate.suffix}")

        return candidate

    def probe_duration(self, input_path: str | Path) -> float:
        """使用 ffprobe 探测本地媒体真实时长（秒），失败回退 0。"""
        ffprobe = _resolve_media_bin("ffprobe")
        try:
            proc = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(input_path),
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                value = float(proc.stdout.strip())
                if math.isfinite(value) and value > 0:
                    return round(value, 3)
        except Exception as exc:
            logger.warning(f"ffprobe 探测媒体时长失败 ({input_path}): {exc}")
        return 0

    def extract_cover(self, input_path: str, output_dir: Optional[str] = None) -> str:
        """
        从本地视频文件中提取一张封面图（优先第 1 秒，短片回退第 0 秒）
        :param input_path: 输入视频路径
        :param output_dir: 输出目录，默认和视频同目录
        :return: 提取出的封面图片路径
        """
        if not os.path.exists(input_path):
            raise FileNotFoundError(f"输入文件不存在: {input_path}")

        if output_dir is None:
            output_dir = os.path.dirname(input_path)
        os.makedirs(output_dir, exist_ok=True)

        base_name = os.path.splitext(os.path.basename(input_path))[0]
        output_path = os.path.join(output_dir, f"{base_name}_cover.jpg")
        ffmpeg = _resolve_media_bin("ffmpeg")

        last_err: Optional[Exception] = None
        for seek_ts in ("00:00:01", "00:00:00"):
            command = [
                ffmpeg,
                "-ss",
                seek_ts,
                "-i",
                str(input_path),
                "-vframes",
                "1",
                "-q:v",
                "2",
                "-y",
                output_path,
            ]
            try:
                proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
                if proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                    return output_path
                last_err = RuntimeError(proc.stderr.decode("utf-8", errors="ignore")[-300:])
            except Exception as exc:
                last_err = exc

        raise RuntimeError(f"提取封面失败: {output_path}") from last_err

    def convert_to_mp3(
        self,
        input_path: str,
        output_path: Optional[str] = None,
        quality: Optional[DownloadQuality] = None,
    ) -> str:
        """
        将本地视频/音频文件转为 MP3 音频文件
        :param input_path: 输入文件路径（如 .mp4）
        :param output_path: 输出文件路径（可选，默认同目录同名 .mp3）
        :param quality: 音频质量（fast / medium / slow，可选）
        :return: 生成的 mp3 文件路径
        """
        if not os.path.exists(input_path):
            raise FileNotFoundError(f"输入文件不存在: {input_path}")

        if output_path is None:
            base, _ = os.path.splitext(input_path)
            output_path = base + ".mp3"
        out_parent = os.path.dirname(output_path)
        if out_parent:
            os.makedirs(out_parent, exist_ok=True)

        ffmpeg = _resolve_media_bin("ffmpeg")
        command = [
            ffmpeg,
            "-y",
            "-i",
            str(input_path),
            "-vn",
            "-acodec",
            "libmp3lame",
        ]
        if quality is not None:
            q_key = quality.value if hasattr(quality, "value") else str(quality)
            bitrate = QUALITY_MAP.get(q_key)
            if bitrate:
                command.extend(["-b:a", f"{bitrate}k"])
        command.append(str(output_path))

        try:
            subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            if not os.path.exists(output_path):
                raise RuntimeError(f"mp3 文件生成失败: {output_path}")
            return output_path
        except subprocess.CalledProcessError as e:
            stderr = e.stderr.decode("utf-8", errors="ignore")[-400:] if e.stderr else ""
            raise RuntimeError(f"mp3 文件生成失败: {output_path} ({stderr})") from e

    def _trim_media(
        self,
        input_path: Path,
        output_dir: Path,
        section: str,
        *,
        is_audio: bool,
        quality: DownloadQuality = "fast",
    ) -> Path:
        bounds = parse_section(section)
        if bounds is None:
            return input_path

        start_sec, end_sec = bounds
        output_dir.mkdir(parents=True, exist_ok=True)
        sec_tag = format_section_tag(section)
        fp = _file_fingerprint(input_path)
        ffmpeg = _resolve_media_bin("ffmpeg")

        if is_audio:
            out_path = output_dir / f"{input_path.stem}_{fp}_{sec_tag}.mp3"
            if out_path.is_file() and out_path.stat().st_size > 0:
                return out_path
            q_key = quality.value if hasattr(quality, "value") else str(quality)
            bitrate = QUALITY_MAP.get(q_key, "64")
            cmd = [ffmpeg, "-y", "-ss", str(start_sec)]
            if end_sec is not None:
                cmd.extend(["-to", str(end_sec)])
            cmd.extend([
                "-i",
                str(input_path),
                "-vn",
                "-acodec",
                "libmp3lame",
                "-b:a",
                f"{bitrate}k",
                str(out_path),
            ])
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
            if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
                stderr = proc.stderr.decode("utf-8", errors="ignore")[-400:]
                raise RuntimeError(f"FFmpeg 截取音频失败 (exit {proc.returncode}): {stderr}")
            return out_path

        out_path = output_dir / f"{input_path.stem}_{fp}_{sec_tag}{input_path.suffix.lower()}"
        if out_path.is_file() and out_path.stat().st_size > 0:
            return out_path

        base_prefix = [ffmpeg, "-y", "-ss", str(start_sec)]
        if end_sec is not None:
            base_prefix.extend(["-to", str(end_sec)])
        base_prefix.extend(["-i", str(input_path)])

        copy_cmd = [*base_prefix, "-c", "copy", str(out_path)]
        proc = subprocess.run(copy_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0:
            return out_path

        # 若流拷贝不兼容目标封装，回退重编码保证截取可用
        reencode_cmd = [
            *base_prefix,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-c:a",
            "aac",
            str(out_path),
        ]
        proc2 = subprocess.run(reencode_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if proc2.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            stderr = proc2.stderr.decode("utf-8", errors="ignore")[-400:]
            raise RuntimeError(f"FFmpeg 截取视频失败 (exit {proc2.returncode}): {stderr}")
        return out_path

    def download_video(
        self,
        video_url: str,
        output_dir: Optional[str] = None,
        skip_download: bool = False,
        section: Optional[str] = None,
    ) -> str:
        """
        处理本地文件路径，支持时间段截取并返回视频文件路径
        """
        source_path = self.resolve_local_path(video_url)
        if source_path.suffix.lower() not in VIDEO_SUFFIXES:
            raise ValueError(f"当前本地文件为纯音频（{source_path.suffix}），不包含视频画面")

        if section and not skip_download:
            bounds = parse_section(section)
            if bounds is not None:
                out_dir = Path(output_dir) if output_dir else Path(get_data_dir())
                trimmed = self._trim_media(source_path, out_dir, section, is_audio=False)
                return str(trimmed)

        return str(source_path)

    def download(
        self,
        video_url: str,
        output_dir: Optional[str] = None,
        quality: DownloadQuality = "fast",
        need_video: Optional[bool] = False,
        skip_download: bool = False,
        section: Optional[str] = None,
        direct_video: bool = False,
    ) -> AudioDownloadResult:
        """
        处理本地视频或音频文件，提取音频/封面并探测时长，返回 AudioDownloadResult。
        """
        source_path = self.resolve_local_path(video_url)
        suffix = source_path.suffix.lower()
        is_audio = suffix in AUDIO_SUFFIXES
        is_video = suffix in VIDEO_SUFFIXES
        is_image = suffix in IMAGE_SUFFIXES
        is_gallery_manifest = source_path.name.lower().endswith(".gallery.json")

        out_dir = Path(output_dir) if output_dir else Path(get_data_dir())
        out_dir.mkdir(parents=True, exist_ok=True)

        if is_image or is_gallery_manifest:
            import json as _json

            gallery_images: list[str] = []
            gallery_captions: list[str] = []
            title = _clean_title(source_path.stem.removesuffix(".gallery"))
            post_text = ""
            if is_gallery_manifest:
                payload = _json.loads(source_path.read_text(encoding="utf-8"))
                title = str(payload.get("title") or title).strip() or "本地图文素材"
                post_text = str(payload.get("post_text") or "").strip()
                for idx, rel_or_path in enumerate(payload.get("images") or [], start=1):
                    resolved_img = self.resolve_local_path(str(rel_or_path))
                    if resolved_img.suffix.lower() in IMAGE_SUFFIXES:
                        gallery_images.append(str(resolved_img))
                        gallery_captions.append(f"图{idx:02d}")
                if not gallery_images:
                    raise ValueError("本地图集清单中未找到有效的图片文件")
            else:
                gallery_images = [str(source_path)]
                gallery_captions = [title or "图01"]

            first_img = Path(gallery_images[0])
            cover_url = None
            try:
                uploads_root = _uploads_root()
                media_root = _media_root()
                if first_img.is_relative_to(uploads_root):
                    cover_url = "/uploads/" + first_img.relative_to(uploads_root).as_posix()
                elif first_img.is_relative_to(media_root):
                    cover_url = "/media/" + first_img.relative_to(media_root).as_posix()
            except ValueError:
                cover_url = None

            return AudioDownloadResult(
                file_path=str(source_path),
                title=title,
                duration=0.0,
                cover_url=cover_url,
                platform="local",
                video_id=source_path.stem,
                raw_info={
                    "path": str(source_path),
                    "source_url": video_url,
                    "is_audio": False,
                    "is_image_post": True,
                    "media_kind": "gallery",
                    "has_audio": False,
                    "post_text": post_text or f"# {title}",
                    "gallery_dir": str(first_img.parent),
                    "gallery_images": gallery_images,
                    "gallery_captions": gallery_captions,
                },
                video_path=None,
            )

        stem = source_path.stem
        title = _clean_title(stem)
        video_id = stem
        section_bounds = parse_section(section) if section else None
        section_tag = format_section_tag(section) if section_bounds else ""

        if skip_download:
            duration = self.probe_duration(source_path)
            return AudioDownloadResult(
                file_path=str(source_path),
                title=title,
                duration=duration,
                cover_url=None,
                platform="local",
                video_id=video_id,
                raw_info={
                    "path": str(source_path),
                    "source_url": video_url,
                    "is_audio": is_audio,
                },
                video_path=str(source_path) if is_video else None,
            )

        if is_audio:
            if section_bounds is not None:
                audio_path = self._trim_media(
                    source_path,
                    out_dir,
                    section,
                    is_audio=True,
                    quality=quality,
                )
            else:
                audio_path = source_path

            duration = self.probe_duration(audio_path)
            return AudioDownloadResult(
                file_path=str(audio_path),
                title=title,
                duration=duration,
                cover_url=None,
                platform="local",
                video_id=video_id,
                raw_info={
                    "path": str(audio_path),
                    "source_url": video_url,
                    "is_audio": True,
                },
                video_path=None,
            )

        # 视频文件：如有 section 则先截取到 output_dir，再提取音频到 output_dir 并优雅提封面
        effective_video = (
            self._trim_media(source_path, out_dir, section, is_audio=False, quality=quality)
            if section_bounds is not None
            else source_path
        )

        fp = _file_fingerprint(effective_video)
        mp3_filename = f"{stem}_{fp}_{section_tag}.mp3" if section_tag else f"{stem}_{fp}.mp3"
        mp3_path = out_dir / mp3_filename
        media_info = {}
        if need_video:
            from app.services.visual_scout import probe_video_info
            media_info = probe_video_info(effective_video, ffprobe_bin=_resolve_media_bin("ffprobe"))
        # Each transcriber can extract its own audio track. Avoid encoding twice.
        no_audio = bool(media_info.get("duration_seconds")) and not media_info["has_audio"]
        if direct_video or no_audio:
            audio_file = str(effective_video)
        else:
            audio_file = self.convert_to_mp3(str(effective_video), str(mp3_path), quality=quality)

        cover_url: Optional[str] = None
        try:
            cover_path = self.extract_cover(str(effective_video), output_dir=str(out_dir))
            cover_url = save_cover_to_static(cover_path)
            try:
                Path(cover_path).unlink(missing_ok=True)
            except OSError:
                pass
        except Exception as exc:
            logger.warning(f"本地视频提取封面失败（已忽略，继续流程）: {exc}")
            cover_url = None

        duration = media_info.get("duration_seconds") or self.probe_duration(effective_video)
        if not duration:
            duration = self.probe_duration(audio_file)

        return AudioDownloadResult(
            file_path=audio_file,
            title=title,
            duration=duration,
            cover_url=cover_url,
            platform="local",
            video_id=video_id,
            raw_info={
                "path": audio_file,
                "source_url": video_url,
                "video_path": str(effective_video),
                "is_audio": False,
                **({"has_audio": False} if no_audio else {}),
            },
            video_path=str(effective_video),
        )
