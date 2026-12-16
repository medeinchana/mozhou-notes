"""本地媒体资产目录扫描、独立下载队列与磁盘释放路由。"""
from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
import stat
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.downloaders.universal_downloader import media_download_manager
from app.routers.library import active_visual_tasks
from app.services.media_folders import organize
from app.utils.path_helper import get_data_dir
from app.utils.response import ResponseWrapper as R
from app.utils.task_locks import task_submission_lock

router = APIRouter()

PROJECT_ROOT = Path(__file__).resolve().parents[2]
VIDEO_SUFFIXES = frozenset({".mp4", ".mkv", ".webm", ".mov", ".flv"})
AUDIO_SUFFIXES = frozenset({".m4a", ".mp3", ".wav", ".flac", ".aac", ".ogg"})
IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
_URL_PREFIXES = ("/media/", "/uploads/", "/static/screenshots/")


class MediaDownloadRequest(BaseModel):
    url: str
    audio_only: bool = False
    quality: str = "medium"
    section: str | None = None


class MediaDeleteRequest(BaseModel):
    tokens: list[str] = Field(min_length=1)


def _roots() -> list[Path]:
    return [
        Path(get_data_dir()).resolve(),
        (PROJECT_ROOT / "uploads").resolve(),
        (PROJECT_ROOT / "static" / "screenshots").resolve(),
    ]


def _kind(suffix: str) -> str | None:
    ext = suffix.lower()
    if ext in VIDEO_SUFFIXES:
        return "video"
    if ext in AUDIO_SUFFIXES:
        return "audio"
    if ext in IMAGE_SUFFIXES:
        return "image"
    return None


def _media_files(root: Path) -> Iterator[tuple[str, str, str, os.stat_result]]:
    """基于 `os.scandir` 高速迭代根目录下的常规媒体文件，跳过符号链接与重解析点。"""
    stack = [root]
    is_windows = os.name == "nt"

    while stack:
        current_dir = stack.pop()
        try:
            with os.scandir(current_dir) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if is_windows and (
                                entry.stat(follow_symlinks=False).st_file_attributes
                                & stat.FILE_ATTRIBUTE_REPARSE_POINT
                            ):
                                continue
                            stack.append(Path(entry.path))
                            continue
                        media_kind = _kind(os.path.splitext(entry.name)[1])
                        if media_kind and entry.is_file(follow_symlinks=False):
                            yield entry.path, entry.name, media_kind, entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue


def _scan() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for root, url_prefix in zip(_roots(), _URL_PREFIXES):
        root_prefix = os.path.join(os.fspath(root), "")
        try:
            rel_base = root.relative_to(PROJECT_ROOT)
        except ValueError:
            rel_base = root
        base_prefix = f"{rel_base.as_posix().rstrip('/')}/" if rel_base.parts else ""

        for raw_path, filename, media_kind, info in _media_files(root):
            if raw_path in seen_paths:
                continue
            seen_paths.add(raw_path)
            rel_posix = raw_path.removeprefix(root_prefix).replace(os.sep, "/")
            items.append(
                {
                    "path": f"{base_prefix}{rel_posix}",
                    "name": filename,
                    "kind": media_kind,
                    "size": info.st_size,
                    "modified": info.st_mtime,
                    "url": f"{url_prefix}{rel_posix}",
                }
            )

    items.sort(key=lambda entry: entry["modified"], reverse=True)
    return items


def _catalog() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    items = _scan()
    has_active_downloads = any(
        job["status"] in ("pending", "downloading")
        for job in media_download_manager.list_jobs()
    )
    folders = organize(items, PROJECT_ROOT, active_visual_tasks(), has_active_downloads)
    return items, folders


@router.post("/media/download")
def start_media_download(req: MediaDownloadRequest):
    try:
        job = media_download_manager.start_download(
            url=req.url,
            audio_only=req.audio_only,
            quality=req.quality,
            section=req.section,
        )
        return R.success(data=job, msg="已开始下载")
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    except Exception as exc:
        return R.error(msg=exc)


@router.get("/media/downloads")
def list_media_downloads():
    try:
        return R.success(data=media_download_manager.list_jobs())
    except Exception as exc:
        return R.error(msg=exc)


@router.get("/media/download/{job_id}")
def get_media_download(job_id: str):
    try:
        job = media_download_manager.get_job(job_id)
        if job is None:
            return R.error(msg="下载任务不存在", code=404)
        return R.success(data=job)
    except Exception as exc:
        return R.error(msg=exc)


@router.get("/media")
def list_media():
    try:
        items, folders = _catalog()
        return R.success(
            data={
                "items": items,
                "folders": folders,
                "count": len(items),
                "total_size": sum(item["size"] for item in items),
            }
        )
    except Exception as exc:
        return R.error(msg=exc)


@router.post("/media/batch-delete")
def batch_delete_media(req: MediaDeleteRequest):
    """基于实时扫描快照与文件指纹令牌安全删除非忙碌媒体文件。"""
    try:
        requested = set(req.tokens)
        deleted = 0
        freed = 0

        with task_submission_lock:
            items, _ = _catalog()
            targets = [item for item in items if item["token"] in requested]
            if len(targets) != len(requested):
                return R.error(msg="文件或所属文件夹已变化，请刷新后重新确认。", code=409)

            for item in targets:
                if item["busy"]:
                    continue
                target_path = PROJECT_ROOT / item["path"]
                try:
                    info = target_path.lstat()
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_size != item["size"]
                        or info.st_mtime != item["modified"]
                        or target_path.resolve() != target_path
                    ):
                        continue
                    target_path.unlink()
                    deleted += 1
                    freed += info.st_size
                except OSError:
                    continue

        return R.success(
            data={"deleted": deleted, "freed": freed, "skipped": len(targets) - deleted}
        )
    except Exception as exc:
        return R.error(msg=exc)


@router.delete("/media")
def clean_all_media():
    try:
        deleted = 0
        freed = 0
        for root in _roots():
            for file_path, _, _, info in _media_files(root):
                try:
                    os.unlink(file_path)
                    deleted += 1
                    freed += info.st_size
                except OSError:
                    continue
        return R.success(data={"deleted": deleted, "freed": freed}, msg="已清理媒体文件")
    except Exception as exc:
        return R.error(msg=exc)


@router.delete("/media/{file_path:path}")
def delete_media(file_path: str):
    try:
        target = (PROJECT_ROOT / file_path).resolve()
        in_allowed_root = any(target.is_relative_to(root) for root in _roots())
        if not in_allowed_root or not _kind(target.suffix) or not target.is_file():
            return R.error(msg="文件不存在或不允许删除", code=404)

        size = target.stat().st_size
        target.unlink()
        return R.success(data={"freed": size}, msg="已删除")
    except Exception as exc:
        return R.error(msg=exc)
