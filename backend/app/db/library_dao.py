"""墨舟笔记库与自定义分组数据访问层。"""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
import os
from pathlib import Path
import re
from typing import Any
import uuid

from pydantic_core import from_json
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.db.engine import SessionLocal, db_session
from app.db.models.note_groups import NoteGroup
from app.db.models.video_tasks import VideoTask
from app.utils.logger import get_logger
from app.utils.note_helper import parse_for_response
from app.utils.task_locks import task_submission_lock

logger = get_logger(__name__)

NOTE_OUTPUT_DIR = Path(os.getenv("NOTE_OUTPUT_DIR", "note_results"))
GROUP_NAME_LIMIT = 20
_VALID_TASK_ID_RE = re.compile(r"[\w-]+")
_TERMINAL_STATUSES = ("SUCCESS", "FAILED", "PREPARED")
_NOTE_FILE_SUFFIXES = (
    ".json",
    ".request.json",
    ".status.json",
    ".prepared.json",
    ".asr.json",
    "_audio.json",
    "_transcript.json",
    "_transcript.txt",
    "_markdown.md",
)


def _session(commit: bool = False):
    """绑定模块级 `SessionLocal`，兼容测试期 monkeypatch 并统一管理提交/关闭。"""
    return db_session(commit=commit, session_factory=SessionLocal)


def _format_iso(value: Any) -> str | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    return str(value)


def _note_dict(task: VideoTask) -> dict[str, Any]:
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
        "created_at": _format_iso(task.created_at),
        "updated_at": _format_iso(task.updated_at),
    }


_serialize_task = _note_dict


@lru_cache(maxsize=2)
def _scan_unpublished_requests(root: Path, modified_ns: int) -> frozenset[str]:
    """按目录 mtime 缓存只有 `.request.json` 却无 `.json` 成稿的任务集合。"""
    _ = modified_ns
    entries = set(os.listdir(root))
    request_ids = (name.removesuffix(".request.json") for name in entries if name.endswith(".request.json"))
    return frozenset(tid for tid in request_ids if f"{tid}.json" not in entries)


def _missing_results() -> frozenset[str]:
    try:
        return _scan_unpublished_requests(NOTE_OUTPUT_DIR, NOTE_OUTPUT_DIR.stat().st_mtime_ns)
    except OSError:
        return frozenset()


def list_groups() -> list[dict[str, Any]]:
    with _session() as db:
        groups = db.query(NoteGroup).order_by(NoteGroup.sort_order, NoteGroup.created_at).all()
        counts = dict(
            db.query(VideoTask.group_id, func.count(VideoTask.id))
            .filter(VideoTask.group_id.isnot(None))
            .group_by(VideoTask.group_id)
            .all()
        )
        return [
            {
                "id": grp.id,
                "name": grp.name,
                "order": grp.sort_order,
                "count": counts.get(grp.id, 0),
            }
            for grp in groups
        ]


def existing_video_ids() -> set[str]:
    """返回已完成（且成稿未丢失）或队列中的 B 站视频 ID 集合。"""
    with _session() as db:
        rows = db.query(VideoTask.video_id, VideoTask.task_id, VideoTask.status).filter(
            VideoTask.platform == "bilibili",
            VideoTask.status != "FAILED",
        )
        missing = _missing_results()
        return {
            vid
            for vid, tid, status in rows
            if vid and not (status == "SUCCESS" and tid in missing)
        }


def create_group(name: str) -> dict[str, Any]:
    cleaned = (name or "").strip()
    if not cleaned:
        raise ValueError("分组名不能为空")
    if len(cleaned) > GROUP_NAME_LIMIT:
        raise ValueError(f"分组名最多 {GROUP_NAME_LIMIT} 个字符")

    with _session(commit=True) as db:
        if db.query(NoteGroup.id).filter(NoteGroup.name == cleaned).first():
            raise ValueError("已有同名分组")
        next_order = (db.query(func.max(NoteGroup.sort_order)).scalar() or 0) + 1
        group = NoteGroup(id=uuid.uuid4().hex, name=cleaned, sort_order=next_order)
        db.add(group)
        db.flush()
        return {"id": group.id, "name": group.name, "order": group.sort_order, "count": 0}


def update_group(group_id: str, name: str | None = None, order: int | None = None) -> dict[str, Any]:
    with _session(commit=True) as db:
        group = db.query(NoteGroup).filter(NoteGroup.id == group_id).first()
        if not group:
            raise LookupError("分组不存在")
        if name is not None:
            cleaned = name.strip()
            if not cleaned:
                raise ValueError("分组名不能为空")
            if len(cleaned) > GROUP_NAME_LIMIT:
                raise ValueError(f"分组名最多 {GROUP_NAME_LIMIT} 个字符")
            conflict = (
                db.query(NoteGroup.id)
                .filter(NoteGroup.name == cleaned, NoteGroup.id != group_id)
                .first()
            )
            if conflict:
                raise ValueError("已有同名分组")
            group.name = cleaned
        if order is not None:
            group.sort_order = order
        db.flush()
        count = db.query(func.count(VideoTask.id)).filter(VideoTask.group_id == group.id).scalar() or 0
        return {"id": group.id, "name": group.name, "order": group.sort_order, "count": count}


def delete_group(group_id: str) -> None:
    with _session(commit=True) as db:
        group = db.query(NoteGroup).filter(NoteGroup.id == group_id).first()
        if not group:
            raise LookupError("分组不存在")
        db.query(VideoTask).filter(VideoTask.group_id == group_id).update(
            {VideoTask.group_id: None},
            synchronize_session=False,
        )
        db.delete(group)


def list_notes(
    q: str | None = None,
    group_id: str | None = None,
    status: str | tuple[str, ...] | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    with _session() as db:
        query = db.query(VideoTask)
        if q and q.strip():
            query = query.filter(VideoTask.title.ilike(f"%{q.strip()}%"))

        if group_id == "ungrouped":
            query = query.filter(VideoTask.group_id.is_(None))
        elif group_id:
            query = query.filter(VideoTask.group_id == group_id)

        missing = _missing_results() if (not status or status in ("SUCCESS", "FAILED")) else frozenset()
        if missing and status == "SUCCESS":
            query = query.filter(VideoTask.status == "SUCCESS", VideoTask.task_id.notin_(missing))
        elif missing and status == "FAILED":
            query = query.filter(
                or_(
                    VideoTask.status == "FAILED",
                    (VideoTask.status == "SUCCESS") & VideoTask.task_id.in_(missing),
                )
            )
        elif isinstance(status, tuple):
            query = query.filter(VideoTask.status.in_(status))
        elif status:
            query = query.filter(VideoTask.status == status)

        clamped_size = max(1, min(page_size, 200))
        total = int(query.with_entities(func.count(VideoTask.id)).scalar() or 0)
        rows = (
            query.order_by(VideoTask.created_at.desc(), VideoTask.id.desc())
            .offset(max(0, (page - 1) * clamped_size))
            .limit(clamped_size)
            .all()
        )
        items = [_serialize_task(row) for row in rows]
        if missing:
            for item in items:
                if item["status"] == "SUCCESS" and item["id"] in missing:
                    item["status"] = "FAILED"
        return items, total


def get_note_metadata(task_id: str) -> dict[str, Any] | None:
    with _session() as db:
        task = db.query(VideoTask).filter(VideoTask.task_id == task_id).first()
        return _serialize_task(task) if task else None


def get_batch_metadata(task_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not task_ids:
        return {}
    with _session() as db:
        rows = db.query(VideoTask).filter(VideoTask.task_id.in_(task_ids))
        return {row.task_id: _serialize_task(row) for row in rows}


def read_result(task_id: str, *, for_response: bool = False) -> dict[str, Any]:
    result_path = NOTE_OUTPUT_DIR / f"{task_id}.json"
    try:
        raw_bytes = result_path.read_bytes()
        parsed = parse_for_response(raw_bytes) if for_response else from_json(raw_bytes)
        return parsed if isinstance(parsed, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("读取笔记成稿失败 (%s): %s", result_path, exc)
        return {}


def get_note(task_id: str, *, for_response: bool = False) -> dict[str, Any] | None:
    metadata = get_note_metadata(task_id)
    if not metadata:
        return None

    content = read_result(task_id, for_response=for_response)
    if content:
        from app.services.note_versions import version_info

        metadata.update(
            **version_info(NOTE_OUTPUT_DIR / f"{task_id}.json", content),
            transcript=content.get("transcript", {}),
            audio_meta=content.get("audio_meta", {}),
        )
        if not for_response and isinstance(content.get("markdown"), list):
            metadata["markdown"] = content["markdown"]
    elif metadata["status"] == "SUCCESS" and (NOTE_OUTPUT_DIR / f"{task_id}.request.json").is_file():
        metadata["status"] = "FAILED"

    return metadata


def set_version_count(task_id: str, count: int) -> None:
    with _session(commit=True) as db:
        db.query(VideoTask).filter(VideoTask.task_id == task_id).update(
            {VideoTask.version_count: count},
            synchronize_session=False,
        )


def update_note_media(task_id: str, fields: dict[str, Any]) -> None:
    """仅回填媒体解析出的元信息，不覆盖用户分组与当前任务状态。"""
    allowed_keys = ("video_id", "platform", "title", "duration", "cover_url")
    updates = {k: fields[k] for k in allowed_keys if fields.get(k)}
    if updates:
        with _session(commit=True) as db:
            db.query(VideoTask).filter(VideoTask.task_id == task_id).update(
                updates,
                synchronize_session=False,
            )


def set_note_status(task_id: str, status: str) -> bool:
    """仅更新已入库任务状态，避免内部临时缓存键误建新行。"""
    with _session(commit=True) as db:
        updated = (
            db.query(VideoTask)
            .filter(VideoTask.task_id == task_id)
            .update({VideoTask.status: status}, synchronize_session=False)
        )
        return bool(updated)


def update_note_group(task_id: str, group_id: str | None) -> dict[str, Any]:
    with _session(commit=True) as db:
        task = db.query(VideoTask).filter(VideoTask.task_id == task_id).first()
        if not task:
            raise LookupError("笔记不存在")
        if group_id and not db.query(NoteGroup.id).filter(NoteGroup.id == group_id).first():
            raise ValueError("分组不存在")
        task.group_id = group_id or None
        db.flush()
        db.refresh(task)
        return _serialize_task(task)


def delete_by_source(video_id: str, platform: str) -> None:
    """按来源唯一删除：若同一来源存在多份笔记则拒绝盲删。"""
    with _session() as db:
        matches = (
            db.query(VideoTask.task_id)
            .filter(VideoTask.video_id == video_id, VideoTask.platform == platform)
            .limit(2)
            .all()
        )
    if not matches:
        raise LookupError("笔记不存在")
    if len(matches) > 1:
        raise ValueError("该来源有多份笔记，请在笔记库中选择具体笔记。")
    delete_note(matches[0][0])


def delete_note(task_id: str) -> None:
    delete_notes([task_id])


def _delete_task_rows(db: Session, ids: list[str], group_id: str | None = None) -> None:
    if any(not _VALID_TASK_ID_RE.fullmatch(key) for key in ids):
        raise ValueError("任务编号无效。")

    for offset in range(0, len(ids), 400):
        batch = ids[offset : offset + 400]
        query = db.query(VideoTask).filter(
            VideoTask.task_id.in_(batch),
            VideoTask.status.in_(_TERMINAL_STATUSES),
        )
        if group_id is not None:
            query = query.filter(VideoTask.group_id == group_id)

        if query.delete(synchronize_session=False) == len(batch):
            continue

        if len(ids) == 1 and group_id is None:
            exists = db.query(VideoTask.id).filter(VideoTask.task_id == ids[0]).first()
            if not exists:
                raise LookupError("笔记不存在")
            raise ValueError("该任务正在处理，完成后再删除。")
        raise ValueError("所选任务正在处理或已发生变化，本次未删除。请刷新后重试。")


def delete_notes(
    task_ids: list[str],
    *,
    delete_groups: dict[str, list[str]] | None = None,
) -> int:
    """事务化批量删除笔记与整组文件夹，数据库提交成功后再清理本地产物。"""
    if not task_ids and not delete_groups:
        raise ValueError("请先选择要删除的任务。")

    standalone = list(dict.fromkeys(task_ids))
    removed_ids = standalone.copy()

    with task_submission_lock, _session(commit=True) as db:
        for gid, members in (delete_groups or {}).items():
            expected = list(dict.fromkeys(members))
            _delete_task_rows(db, expected, gid)
            removed_ids.extend(expected)
            still_has_members = db.query(VideoTask).filter(VideoTask.group_id == gid).exists()
            deleted_folder = (
                db.query(NoteGroup)
                .filter(NoteGroup.id == gid, ~still_has_members)
                .delete(synchronize_session=False)
            )
            if not deleted_folder:
                raise ValueError("文件夹内容已变化，本次未删除。请刷新后重试。")
        _delete_task_rows(db, standalone)

    for tid in removed_ids:
        _purge_note_artifacts(tid)
    return len(removed_ids)


def _purge_note_artifacts(task_id: str) -> None:
    had_result = (NOTE_OUTPUT_DIR / f"{task_id}.json").is_file()
    for suffix in _NOTE_FILE_SUFFIXES:
        target = NOTE_OUTPUT_DIR / f"{task_id}{suffix}"
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("清理笔记本地文件失败 (%s): %s", target, exc)

    if had_result:
        from app.services.vector_store import VECTOR_DB_DIR, VectorStoreManager

        if (Path(VECTOR_DB_DIR) / "chroma.sqlite3").is_file():
            try:
                VectorStoreManager().delete_index(task_id)
            except Exception as exc:
                logger.warning("清理笔记向量索引失败 (task_id=%s): %s", task_id, exc)


def _apply_note_fields(task: VideoTask, payload: dict[str, Any]) -> None:
    task.video_id = payload.get("video_id") or task.video_id or task.task_id
    task.platform = payload.get("platform") or task.platform or "bilibili"
    task.title = payload.get("title") or task.title
    task.duration = int(payload.get("duration") or task.duration or 0)
    task.cover_url = payload.get("cover_url") or task.cover_url
    task.status = payload.get("status") or task.status or "SUCCESS"
    if "group_id" in payload:
        task.group_id = payload.get("group_id")


def upsert_notes(records: list[tuple[str, dict[str, Any]]]) -> None:
    """分批预取已有任务并在单次事务内完成批量导入或更新。"""
    if not records:
        return
    with _session(commit=True) as db:
        for offset in range(0, len(records), 400):
            batch = records[offset : offset + 400]
            keys = [tid for tid, _ in batch]
            existing = {
                row.task_id: row
                for row in db.query(VideoTask).filter(VideoTask.task_id.in_(keys))
            }
            for tid, payload in batch:
                task = existing.get(tid)
                if task is None:
                    task = VideoTask(task_id=tid)
                    db.add(task)
                    existing[tid] = task
                _apply_note_fields(task, payload)
            db.flush()


def upsert_note(task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with _session(commit=True) as db:
        task = db.query(VideoTask).filter(VideoTask.task_id == task_id).first()
        if task is None:
            task = VideoTask(task_id=task_id)
            db.add(task)
        _apply_note_fields(task, payload)
        db.flush()
        return _serialize_task(task)
