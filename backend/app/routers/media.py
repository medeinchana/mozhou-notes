"""媒体文件管理：列出下载的视频/音频/截图、支持独立媒体下载队列及清理释放磁盘。"""
import os
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional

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
VIDEO_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".flv"}
AUDIO_SUFFIXES = {".m4a", ".mp3", ".wav", ".flac", ".aac", ".ogg"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


class MediaDownloadRequest(BaseModel):
    url: str
    audio_only: bool = False
    quality: str = "medium"
    section: Optional[str] = None


class MediaDeleteRequest(BaseModel):
    tokens: List[str] = Field(min_length=1)


def _roots() -> List[Path]:
    return [
        Path(get_data_dir()).resolve(),
        (PROJECT_ROOT / "uploads").resolve(),
        (PROJECT_ROOT / "static" / "screenshots").resolve(),
    ]


def _kind(suffix: str) -> str | None:
    suffix = suffix.lower()
    if suffix in VIDEO_SUFFIXES:
        return "video"
    if suffix in AUDIO_SUFFIXES:
        return "audio"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    return None


def _media_files(root: Path):
    # Windows 的目录项已包含大小与修改时间，无需再为每个文件解析根目录或单独 stat。
    pending = [root]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if os.name == "nt" and entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                                continue
                            pending.append(entry.path)
                            continue
                        kind = _kind(os.path.splitext(entry.name)[1])
                        if kind and entry.is_file(follow_symlinks=False):
                            yield entry.path, entry.name, kind, entry.stat(follow_symlinks=False)
                    except OSError:
                        continue  # 下载器或清理操作可能已移动文件
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue


def _scan() -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    seen = set()
    for root, prefix in zip(_roots(), ("/media/", "/uploads/", "/static/screenshots/")):
        # scandir 使用传入的根路径构建绝对路径，只需为每个根目录计算一次相对前缀。
        root_prefix = os.path.join(os.fspath(root), "")
        try:
            base = root.relative_to(PROJECT_ROOT)
        except ValueError:
            base = root
        base_prefix = base.as_posix().rstrip("/") + "/" if base.parts else ""
        for path, name, kind, info in _media_files(root):
            if path in seen:
                continue
            seen.add(path)
            relative = path.removeprefix(root_prefix).replace(os.sep, "/")
            items.append(
                {
                    "path": base_prefix + relative,
                    "name": name,
                    "kind": kind,
                    "size": info.st_size,
                    "modified": info.st_mtime,
                    "url": prefix + relative,
                }
            )
    items.sort(key=lambda item: item["modified"], reverse=True)
    return items


@router.post("/media/download")
def start_media_download(req: MediaDownloadRequest):
    try:
        result = media_download_manager.start_download(
            url=req.url,
            audio_only=req.audio_only,
            quality=req.quality,
            section=req.section,
        )
        return R.success(data=result, msg="已开始下载")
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


def _catalog():
    items = _scan()
    downloading = any(job["status"] in ("pending", "downloading") for job in media_download_manager.list_jobs())
    folders = organize(items, PROJECT_ROOT, active_visual_tasks(), downloading)
    return items, folders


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
    """从当前扫描结果取路径，不接受客户端拼接的文件夹路径或递归删除目录。"""
    try:
        requested = set(req.tokens)
        deleted = freed = 0
        with task_submission_lock:
            items, _ = _catalog()
            targets = [item for item in items if item["token"] in requested]
            if len(targets) != len(requested):
                return R.error(msg="文件或所属文件夹已变化，请刷新后重新确认。", code=409)
            for item in targets:
                if item["busy"]:
                    continue
                path = PROJECT_ROOT / item["path"]
                try:
                    info = path.lstat()
                    if (not stat.S_ISREG(info.st_mode) or info.st_size != item["size"]
                            or info.st_mtime != item["modified"] or path.resolve() != path):
                        continue
                    path.unlink()
                    deleted += 1
                    freed += info.st_size
                except OSError:
                    continue
        return R.success(data={"deleted": deleted, "freed": freed, "skipped": len(targets) - deleted})
    except Exception as exc:
        return R.error(msg=exc)


@router.delete("/media")
def clean_all_media():
    try:
        deleted = 0
        freed = 0
        for root in _roots():
            for path, _, _, info in _media_files(root):
                try:
                    os.unlink(path)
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
        allowed = False
        for root in _roots():
            try:
                target.relative_to(root)
                allowed = True
                break
            except ValueError:
                continue
        if not allowed or not _kind(target.suffix) or not target.is_file():
            return R.error(msg="文件不存在或不允许删除", code=404)
        size = target.stat().st_size
        target.unlink()
        return R.success(data={"freed": size}, msg="已删除")
    except Exception as exc:
        return R.error(msg=exc)
