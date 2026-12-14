"""根据当前笔记分组和任务记录归类媒体，保留原文件路径与笔记链接。"""
import hashlib
import os
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote

import orjson

from app.db import library_dao
from app.db.models.note_groups import NoteGroup
from app.db.models.video_tasks import VideoTask
from app.utils.task_locks import has_active_analysis


def _tasks():
    with library_dao.SessionLocal() as db:
        return db.query(
            VideoTask.task_id, NoteGroup.id, NoteGroup.name, VideoTask.title, VideoTask.status,
        ).outerjoin(NoteGroup, VideoTask.group_id == NoteGroup.id).all()


def _metadata(path: Path) -> dict:
    try:
        data = orjson.loads(path.read_bytes())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _sources(task_id: str):
    root = Path(library_dao.NOTE_OUTPUT_DIR)
    audio = _metadata(root / f"{task_id}_audio.json")
    raw = audio.get("raw_info") or {}
    yield audio.get("video_path")
    yield audio.get("file_path")
    # 下载器可能只保存音轨路径，同目录的同名 MP4 也是该任务的原片。
    file = audio.get("file_path")
    if isinstance(file, str) and Path(file).suffix.lower() in {".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg"}:
        yield str(Path(file).with_suffix(".mp4"))
    if isinstance(raw, dict):
        for key in ("gallery_images", "live_videos"):
            if isinstance(raw.get(key), list):
                yield from raw[key]
    request = _metadata(root / f"{task_id}.request.json")
    yield request.get("video_url")


def _other(url: str) -> tuple[str, str, str]:
    if url.startswith("/media/vision/"):
        return "history", "历史任务缓存", "other"
    if url.startswith("/uploads/"):
        return "uploads", "本地上传", "other"
    if url.startswith("/static/screenshots/"):
        return "screenshots", "其他截图", "other"
    return "downloads", "其他下载", "other"


def organize(items: list[dict], project: Path, active: set[str], downloading: bool) -> list[dict]:
    by_path = {os.path.normcase(project / item["path"]): item["url"] for item in items}
    owners = defaultdict(set)
    tasks = {}
    busy = set(active)
    for task, group, name, title, status in _tasks():
        tasks[task] = (f"topic:{group}", name, "topic") if group else (f"note:{task}", title or "未命名笔记", "note")
        if status not in ("SUCCESS", "FAILED") or has_active_analysis({task}):
            busy.add(task)
        for source in _sources(task):
            if not isinstance(source, str) or not source:
                continue
            if source.startswith(("/media/", "/uploads/", "/static/screenshots/")):
                owners[unquote(source)].add(task)
            elif "://" not in source:
                url = by_path.get(os.path.normcase(project / source))
                if url:
                    owners[url].add(task)

    folders = {}
    for item in items:
        url = item["url"]
        ids = owners[url]
        if url.startswith("/media/vision/"):
            task = url.split("/", 4)[3]
            if task in tasks:
                ids.add(task)
        groups = {tasks[t] for t in ids}
        if len(groups) > 1:
            folder, name, kind = "shared", "共享素材", "other"
        else:
            folder, name, kind = next(iter(groups), _other(url))
        folders[folder] = {"id": folder, "name": name, "kind": kind}
        item["folder_id"] = folder
        item["busy"] = bool(ids & busy) or (not ids and downloading)
        # 仅接受确认时看到的那一版文件，换组或被替换后旧凭据失效。
        version = [folder, item["path"], item["size"], item["modified"], sorted(ids)]
        item["token"] = hashlib.sha256(orjson.dumps(version)).hexdigest()
    return list(folders.values())
