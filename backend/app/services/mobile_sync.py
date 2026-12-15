"""同步已配对手机的 Markdown、标题和专题。原媒体与转写由来源端持有。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid

from pydantic import BaseModel, Field
from sqlalchemy import func

from app.db import library_dao
from app.db.models.note_groups import NoteGroup
from app.db.models.video_tasks import VideoTask
from app.services.companion_manager import CompanionManager
from app.services.note_versions import reading_versions
from app.utils.atomic_file import atomic_json, atomic_text
from app.utils.note_helper import latest_markdown
from app.utils.task_locks import has_active_analysis, task_submission_lock


class SyncNote(BaseModel):
    workspace: str = Field(min_length=32, max_length=32)
    local_id: uuid.UUID
    task_id: str | None = Field(None, pattern=r"^[\w-]{1,128}$")
    revision: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    title: str = Field(max_length=120)
    topic: str = Field("", max_length=48)
    markdown: str = Field(max_length=1_000_000)


def workspace_id() -> str:
    return CompanionManager().get_config()["workspace"]


def _stamp(stat) -> str:
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def catalog_version(workspace: str) -> str:
    """前台轮询只比较队列状态、最近变动和专题，不读取每篇笔记。"""
    with library_dao.SessionLocal() as db:
        tasks = (
            db.query(VideoTask.status, func.count(), func.max(VideoTask.id), func.max(VideoTask.updated_at))
            .group_by(VideoTask.status).order_by(VideoTask.status).all()
        )
        groups = db.query(NoteGroup.id, NoteGroup.name, NoteGroup.sort_order).order_by(NoteGroup.id).all()
    try:
        changed = library_dao.NOTE_OUTPUT_DIR.stat().st_mtime_ns
    except OSError:
        changed = 0
    return hashlib.sha256(repr((workspace, tasks, groups, changed)).encode()).hexdigest()[:24]


def add_stamps(items: list[dict]) -> None:
    for row in items:
        row.pop("cover_url", None)
        if row["status"] == "SUCCESS" and re.fullmatch(r"[\w-]+", row["id"]):
            try:
                row["stamp"] = _stamp((library_dao.NOTE_OUTPUT_DIR / (row["id"] + ".json")).stat())
            except OSError:
                continue


def _revision(task, topic: str, raw: bytes) -> str:
    meta = json.dumps([task.title, task.group_id, topic], ensure_ascii=False).encode()
    return hashlib.sha256(meta + b"\0" + raw).hexdigest()


def _topic(db, task) -> str:
    group = db.get(NoteGroup, task.group_id) if task.group_id else None
    return group.name if group else ""


def read_note(task_id: str) -> dict:
    if not re.fullmatch(r"[\w-]{1,128}", task_id):
        raise ValueError("任务编号无效")
    with task_submission_lock, library_dao.SessionLocal() as db:
        task = db.query(VideoTask).filter_by(task_id=task_id).first()
        if not task:
            raise LookupError("电脑上的笔记已删除")
        path = library_dao.NOTE_OUTPUT_DIR / f"{task_id}.json"
        with path.open("rb") as stream:
            raw = stream.read()
            stamp = _stamp(os.fstat(stream.fileno()))
        content = json.loads(raw)
        topic = _topic(db, task)
        info = library_dao._note_dict(task)
        info.pop("cover_url", None)
        if task.status == "SUCCESS":
            rows = reading_versions(path, content)
            info.update(active_version_id=content.get("active_version_id", "original"),
                        versions=rows, version_count=len(rows))
        return dict(info, topic=topic, stamp=stamp,
                    revision=_revision(task, topic, raw), markdown=latest_markdown(content.get("markdown")),
                    transcript={"segments": (content.get("transcript") or {}).get("segments", [])})


def sync_note(data: SyncNote) -> dict:
    if workspace_id() != data.workspace:
        raise PermissionError("配对已变化，请重新开启同步")
    if bool(data.task_id) != bool(data.revision) or not data.title.strip() or not data.markdown.strip():
        raise ValueError("缺少笔记内容或原版本，请刷新后重试")
    if re.search(r"data:image/[^;,]+;base64,", data.markdown, re.I):
        raise ValueError("同步只传文字，请先移除正文内嵌的图片数据")
    title, topic = data.title.strip(), data.topic.strip()
    key = data.task_id or str(uuid.uuid5(uuid.NAMESPACE_URL, f"mozhou:{data.workspace}:{data.local_id}"))
    path = library_dao.NOTE_OUTPUT_DIR / f"{key}.json"
    md = path.with_name(f"{key}_markdown.md")
    with task_submission_lock:
        if has_active_analysis({key}):
            raise RuntimeError("电脑正在识别画面，请稍后同步")
        written = False
        try:
            with library_dao.SessionLocal.begin() as db:
                task = db.query(VideoTask).filter_by(task_id=key).first()
                if task is None:
                    if data.task_id:
                        raise LookupError("电脑上的笔记已删除，手机副本已保留")
                    if path.exists() or md.exists():
                        raise RuntimeError("已有同名文件，请检查电脑笔记库")
                    task = VideoTask(task_id=key, video_id=key, platform="mobile", status="SUCCESS")
                    db.add(task)
                    original, before, content = None, "", {}
                else:
                    if task.status != "SUCCESS":
                        raise RuntimeError("电脑任务尚未完成，请稍后同步")
                    original = path.read_bytes()
                    content = json.loads(original)
                    before = _topic(db, task)
                    revision = _revision(task, before, original)
                    if (title, topic, data.markdown) == (task.title, before, latest_markdown(content.get("markdown"))):
                        return dict(id=key, revision=revision, stamp=_stamp(path.stat()), changed=False)
                    if not data.task_id or revision != data.revision:
                        raise RuntimeError("两端都已修改，已保留手机版本，请核对电脑笔记")
                if topic != before:
                    group = db.query(NoteGroup).filter_by(name=topic).first() if topic else None
                    if topic and not group:
                        group = NoteGroup(id=uuid.uuid4().hex, name=topic)
                        db.add(group)
                    task.group_id = group.id if group else None
                task.title = title
                task.updated_at = func.now()
                db.flush()
                old_md = md.read_text(encoding="utf-8") if md.exists() else None
                if original is not None and path.read_bytes() != original:
                    raise RuntimeError("电脑笔记刚刚更新，请重新同步")
                if isinstance(content.get("markdown"), list) and content["markdown"] and isinstance(content["markdown"][-1], dict):
                    content["markdown"].append({"content": data.markdown})
                else:
                    content["markdown"] = data.markdown
                if not data.task_id:
                    content["audio_meta"] = {"title": title, "platform": "mobile", "video_id": key}
                elif task.platform == "mobile" and isinstance(content.get("audio_meta"), dict):
                    content["audio_meta"]["title"] = title
                atomic_json(path, content)
                written = True
                if old_md is not None:
                    atomic_text(md, data.markdown)
                result = dict(id=key, revision=_revision(task, topic, path.read_bytes()),
                              stamp=_stamp(path.stat()), changed=True)
            return result
        except Exception:
            # 文件与数据库的提交边界不同，事务失败时恢复原正文。
            if written:
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_text(path, original.decode("utf-8"))
                if old_md is not None:
                    atomic_text(md, old_md)
            raise
