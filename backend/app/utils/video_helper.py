"""墨舟笔记视频单帧截图提取与静态封面归档工具。"""
from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path

from dotenv import load_dotenv

from app.utils.logger import get_logger
from app.utils.path_helper import PROJECT_ROOT
from ffmpeg_helper import get_ffmpeg_bin

load_dotenv()

logger = get_logger(__name__)

_API_HOST = os.getenv("API_BASE_URL", "http://localhost").rstrip("/")
_API_PORT = os.getenv("BACKEND_PORT", "8483")
BACKEND_BASE_URL = f"{_API_HOST}:{_API_PORT}"


def generate_screenshot(
    video_path: str,
    output_dir: str,
    timestamp: int | float,
    index: int,
) -> str:
    """在指定秒数处快速截取高清视频帧并保存为 JPEG，返回生成文件绝对/相对路径字符串。"""
    dest_dir = Path(output_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    output_file = dest_dir / f"screenshot_{int(index):03d}_{uuid.uuid4().hex}.jpg"
    ffmpeg_exec = get_ffmpeg_bin()
    cmd = [
        ffmpeg_exec,
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        str(timestamp),
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-q:v",
        "2",
        "-y",
        str(output_file),
    ]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    if proc.returncode != 0:
        logger.warning(
            "FFmpeg 截取单帧失败 (ts=%s, code=%s): %s",
            timestamp,
            proc.returncode,
            (proc.stderr or "").strip(),
        )
    return str(output_file)


def save_cover_to_static(local_cover_path: str, subfolder: str | None = "cover") -> str:
    """将本地提取的封面文件复制至 `static/{subfolder}` 并返回完整静态资源 URL。"""
    src = Path(local_cover_path)
    folder_name = (subfolder or "cover").strip("/\\") or "cover"

    cwd_static = Path.cwd() / "static"
    base_static = cwd_static if cwd_static.exists() else Path(PROJECT_ROOT) / "static"
    target_dir = base_static / folder_name
    target_dir.mkdir(parents=True, exist_ok=True)

    dest_file = target_dir / src.name
    if src.resolve() != dest_file.resolve():
        shutil.copy2(src, dest_file)

    rel_url = f"static/{folder_name}/{src.name}"
    return f"{BACKEND_BASE_URL.rstrip('/')}/{rel_url}"


__all__ = ["BACKEND_BASE_URL", "generate_screenshot", "save_cover_to_static"]
