"""笔记库 / 自定义分组的数据访问层。"""
import os
import re
import uuid
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic_core import from_json
from sqlalchemy import func, or_

from app.db.engine import SessionLocal
from app.db.models.note_groups import NoteGroup
from app.db.models.video_tasks import VideoTask
from app.utils.logger import get_logger
from app.utils.note_helper import parse_for_response
from app.utils.task_locks import task_submission_lock

logger = get_logger(__name__)

NOTE_OUTPUT_DIR = Path(os.getenv("NOTE_OUTPUT_DIR", "note_results"))
GROUP_NAME_LIMIT = 20


def _iso(value) -> Optional[str]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    return str(value)


def _note_dict(task: VideoTask) -> Dict[str, Any]:
    return {
        "id": task.task_id,
        "video_id": task.video_id,
        "platform": task.platform,
        "title": task.title or "未命名笔记",
        "duration": task.duration or 0,
        "cover_url": task.cover_url,
        "group_id": task.group_id,
        "status": task.status or "SUCCESS",
        "version_count": task.version_count or 1,
        "created_at": _iso(task.created_at),
        "updated_at": _iso(task.updated_at),
    }


def list_groups() -> List[Dict[str, Any]]:
    db = SessionLocal()
    try:
        groups = db.query(NoteGroup).order_by(NoteGroup.sort_order, NoteGroup.created_at).all()
        counts = {
            group_id: count
            for group_id, count in db.query(VideoTask.group_id, func.count(VideoTask.id))
            .filter(VideoTask.group_id.isnot(None))
            .group_by(VideoTask.group_id)
            .all()
        }
        return [
            {
                "id": group.id,
                "name": group.name,
                "order": group.sort_order,
                "count": counts.get(group.id, 0),
            }
            for group in groups
        ]
    finally:
        db.close()


def existing_video_ids() -> set:
    """已完成和仍在队列中的分集跳过，失败或缺失结果的分集允许重新选择。"""
    db = SessionLocal()
    try:
        rows = db.query(VideoTask.video_id, VideoTask.task_id, VideoTask.status).filter(
            VideoTask.platform == "bilibili", VideoTask.status != "FAILED",
        )
        missing = _missing_results()
        return {vid for vid, tid, status in rows if vid and not (status == "SUCCESS" and tid in missing)}
    finally:
        db.close()


def create_group(name: str) -> Dict[str, Any]:
    name = (name or "").strip()
    if not name:
        raise ValueError("分组名不能为空")
    if len(name) > GROUP_NAME_LIMIT:
        raise ValueError(f"分组名最多 {GROUP_NAME_LIMIT} 个字符")

    db = SessionLocal()
    try:
        if db.query(NoteGroup).filter(NoteGroup.name == name).first():
            raise ValueError("已有同名分组")
        max_order = db.query(func.max(NoteGroup.sort_order)).scalar() or 0
        group = NoteGroup(id=uuid.uuid4().hex, name=name, sort_order=max_order + 1)
        db.add(group)
        db.commit()
        db.refresh(group)
        return {"id": group.id, "name": group.name, "order": group.sort_order, "count": 0}
    finally:
        db.close()


def update_group(group_id: str, name: Optional[str] = None, order: Optional[int] = None) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        group = db.query(NoteGroup).filter(NoteGroup.id == group_id).first()
        if not group:
            raise LookupError("分组不存在")
        if name is not None:
            name = name.strip()
            if not name:
                raise ValueError("分组名不能为空")
            duplicate = db.query(NoteGroup).filter(NoteGroup.name == name, NoteGroup.id != group_id).first()
            if duplicate:
                raise ValueError("已有同名分组")
            group.name = name
        if order is not None:
            group.sort_order = order
        db.commit()
        db.refresh(group)
        count = db.query(VideoTask).filter(VideoTask.group_id == group.id).count()
        return {"id": group.id, "name": group.name, "order": group.sort_order, "count": count}
    finally:
        db.close()


def delete_group(group_id: str) -> None:
    db = SessionLocal()
    try:
        group = db.query(NoteGroup).filter(NoteGroup.id == group_id).first()
        if not group:
            raise LookupError("分组不存在")
        db.query(VideoTask).filter(VideoTask.group_id == group_id).update({VideoTask.group_id: None})
        db.delete(group)
        db.commit()
    finally:
        db.close()


@lru_cache(maxsize=2)
def _unpublished_requests(root: Path, modified_ns: int) -> frozenset[str]:
    """目录增删时只枚举一次。无请求文件的旧版纯元数据导入不受影响。"""
    names = set(os.listdir(root))
    requests = (name.removesuffix(".request.json") for name in names if name.endswith(".request.json"))
    return frozenset(key for key in requests if f"{key}.json" not in names)


def _missing_results() -> frozenset[str]:
    try:
        return _unpublished_requests(NOTE_OUTPUT_DIR, NOTE_OUTPUT_DIR.stat().st_mtime_ns)
    except OSError:
        return frozenset()


def list_notes(
    q: Optional[str] = None,
    group_id: Optional[str] = None,
    status: str | tuple[str, ...] | None = None,
    page: int = 1,
    page_size: int = 50,
) -> Tuple[List[Dict[str, Any]], int]:
    db = SessionLocal()
    try:
        query = db.query(VideoTask)
        if q:
            like = f"%{q.strip()}%"
            query = query.filter(VideoTask.title.ilike(like))
        if group_id == "ungrouped":
            query = query.filter(VideoTask.group_id.is_(None))
        elif group_id:
            query = query.filter(VideoTask.group_id == group_id)
        missing = _missing_results() if not status or status in ("SUCCESS", "FAILED") else frozenset()
        if missing and status == "SUCCESS":
            query = query.filter(VideoTask.status == status, VideoTask.task_id.notin_(missing))
        elif missing and status == "FAILED":
            query = query.filter(or_(
                VideoTask.status == status, (VideoTask.status == "SUCCESS") & VideoTask.task_id.in_(missing),
            ))
        elif isinstance(status, tuple):
            query = query.filter(VideoTask.status.in_(status))
        elif status:
            query = query.filter(VideoTask.status == status)

        page_size = max(1, min(page_size, 200))
        total = query.with_entities(func.count(VideoTask.id)).scalar()
        rows = (
            query.order_by(VideoTask.created_at.desc(), VideoTask.id.desc())
            .offset(max(0, (page - 1) * page_size))
            .limit(page_size)
            .all()
        )
        items = [_note_dict(row) for row in rows]
        for item in items:
            if item["status"] == "SUCCESS" and item["id"] in missing:
                item["status"] = "FAILED"
        return items, total
    finally:
        db.close()


def get_note_metadata(task_id: str) -> Optional[Dict[str, Any]]:
    db = SessionLocal()
    try:
        task = db.query(VideoTask).filter(VideoTask.task_id == task_id).first()
        return _note_dict(task) if task else None
    finally:
        db.close()


def get_batch_metadata(task_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    with SessionLocal() as db:
        rows = db.query(VideoTask).filter(VideoTask.task_id.in_(task_ids))
        return {row.task_id: _note_dict(row) for row in rows}


def read_result(task_id: str, *, for_response: bool = False) -> dict:
    result_path = NOTE_OUTPUT_DIR / f"{task_id}.json"
    try:
        raw = result_path.read_bytes()
        content = parse_for_response(raw) if for_response else from_json(raw)
        return content if isinstance(content, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning(f"读取笔记内容失败 {result_path}: {exc}")
        return {}


def get_note(task_id: str, *, for_response: bool = False) -> Optional[Dict[str, Any]]:
    data = get_note_metadata(task_id)
    if data and (content := read_result(task_id, for_response=for_response)):
        from app.services.note_versions import version_info
        data.update(
            **version_info(NOTE_OUTPUT_DIR / f"{task_id}.json", content),
            transcript=content.get("transcript", {}),
            audio_meta=content.get("audio_meta", {}),
        )
        if not for_response and isinstance(content.get("markdown"), list):
            data["markdown"] = content["markdown"]
    elif data and data["status"] == "SUCCESS" and (NOTE_OUTPUT_DIR / f"{task_id}.request.json").is_file():
        data["status"] = "FAILED"
    return data


def set_version_count(task_id: str, count: int) -> None:
    with SessionLocal.begin() as db:
        db.query(VideoTask).filter_by(task_id=task_id).update({VideoTask.version_count: count})


def update_note_media(task_id: str, fields: Dict[str, Any]) -> None:
    """只更新下载得到的元数据，保留生成期间的状态与分组变更。"""
    values = {key: fields[key] for key in ("video_id", "platform", "title", "duration", "cover_url") if fields.get(key)}
    if values:
        with SessionLocal.begin() as db:
            db.query(VideoTask).filter(VideoTask.task_id == task_id).update(values, synchronize_session=False)


def set_note_status(task_id: str, status: str) -> bool:
    """只更新已存在的任务状态，避免内部缓存 ID（xxx_markdown）生成记录。"""
    with SessionLocal.begin() as db:
        return bool(db.query(VideoTask).filter(VideoTask.task_id == task_id).update(
            {VideoTask.status: status}, synchronize_session=False
        ))


def update_note_group(task_id: str, group_id: Optional[str]) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        task = db.query(VideoTask).filter(VideoTask.task_id == task_id).first()
        if not task:
            raise LookupError("笔记不存在")
        if group_id and not db.query(NoteGroup).filter(NoteGroup.id == group_id).first():
            raise ValueError("分组不存在")
        task.group_id = group_id or None
        db.commit()
        db.refresh(task)
        return _note_dict(task)
    finally:
        db.close()


def delete_by_source(video_id: str, platform: str) -> None:
    """兼容旧接口。不同分 P 或不同风格可能共享来源，不能批量误删。"""
    with SessionLocal() as db:
        matches = db.query(VideoTask.task_id).filter_by(video_id=video_id, platform=platform).limit(2).all()
    if not matches:
        raise LookupError("笔记不存在")
    if len(matches) > 1:
        raise ValueError("该来源有多份笔记，请在笔记库中选择具体笔记。")
    delete_note(matches[0][0])


def delete_note(task_id: str) -> None:
    delete_notes([task_id])


def _delete_task_rows(db, ids: List[str], group_id: Optional[str] = None) -> None:
    if any(not re.fullmatch(r"[\w-]+", key) for key in ids):
        raise ValueError("任务编号无效。")
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        query = db.query(VideoTask).filter(
            VideoTask.task_id.in_(batch),
            VideoTask.status.in_(("SUCCESS", "FAILED", "PREPARED")),
        )
        if group_id is not None:
            query = query.filter(VideoTask.group_id == group_id)
        if query.delete(synchronize_session=False) == len(batch):
            continue
        if len(ids) == 1 and group_id is None:
            if not db.query(VideoTask.id).filter_by(task_id=ids[0]).first():
                raise LookupError("笔记不存在")
            raise ValueError("该任务正在处理，完成后再删除。")
        raise ValueError("所选任务正在处理或已发生变化，本次未删除。请刷新后重试。")


def delete_notes(task_ids: List[str], *, delete_groups: Optional[Dict[str, List[str]]] = None) -> int:
    """单选和整组任务分别传入。整组按确认时的成员删除，任一组发生变化就回滚。"""
    if not task_ids and not delete_groups:
        raise ValueError("请先选择要删除的任务。")
    standalone = list(dict.fromkeys(task_ids))
    ids = standalone.copy()
    with task_submission_lock, SessionLocal.begin() as db:
        for group_id, members in (delete_groups or {}).items():
            expected = list(dict.fromkeys(members))
            _delete_task_rows(db, expected, group_id)
            ids.extend(expected)
            remaining = db.query(VideoTask).filter_by(group_id=group_id).exists()
            folder = db.query(NoteGroup).filter(NoteGroup.id == group_id, ~remaining)
            if not folder.delete(synchronize_session=False):
                raise ValueError("文件夹内容已变化，本次未删除。请刷新后重试。")
        _delete_task_rows(db, standalone)

    # 事务提交后才清理对应文件，不碰同一来源的其他任务和共享媒体。
    for task_id in ids:
        _delete_note_files(task_id)
    return len(ids)


def _delete_note_files(task_id: str) -> None:
    had_result = (NOTE_OUTPUT_DIR / f"{task_id}.json").is_file()
    for suffix in (".json", ".request.json", ".status.json", ".prepared.json", ".asr.json", "_audio.json", "_transcript.json", "_transcript.txt", "_markdown.md"):
        path = NOTE_OUTPUT_DIR / f"{task_id}{suffix}"
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(f"删除笔记文件失败 {path}: {exc}")
    if had_result:
        from app.services.vector_store import VECTOR_DB_DIR, VectorStoreManager
        if (Path(VECTOR_DB_DIR) / "chroma.sqlite3").is_file():
            try:
                VectorStoreManager().delete_index(task_id)
            except Exception as exc:
                logger.warning("清理已删除笔记的索引失败 (task_id=%s): %s", task_id, exc)


def _apply_note(task: VideoTask, payload: Dict[str, Any]) -> None:
    task.video_id = payload.get("video_id") or task.video_id or task.task_id
    task.platform = payload.get("platform") or task.platform or "bilibili"
    task.title = payload.get("title") or task.title
    task.duration = int(payload.get("duration") or task.duration or 0)
    task.cover_url = payload.get("cover_url") or task.cover_url
    task.status = payload.get("status") or task.status or "SUCCESS"
    if "group_id" in payload:
        task.group_id = payload.get("group_id")


def upsert_notes(records: List[Tuple[str, Dict[str, Any]]]) -> None:
    """批量导入时分批查询已存在的任务，整批只提交一次。"""
    with SessionLocal.begin() as db:
        for start in range(0, len(records), 400):
            batch = records[start:start + 400]
            rows = db.query(VideoTask).filter(VideoTask.task_id.in_([key for key, _ in batch]))
            tasks = {task.task_id: task for task in rows}
            for key, payload in batch:
                if key not in tasks:
                    tasks[key] = VideoTask(task_id=key)
                    db.add(tasks[key])
                _apply_note(tasks[key], payload)
            db.flush()


def upsert_note(task_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    with SessionLocal.begin() as db:
        task = db.query(VideoTask).filter(VideoTask.task_id == task_id).first()
        if not task:
            task = VideoTask(task_id=task_id)
            db.add(task)
        _apply_note(task, payload)
        db.flush()
        return _note_dict(task)
