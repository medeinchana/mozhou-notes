"""视频来源与任务映射数据访问层。"""
from __future__ import annotations

from app.db.engine import db_session, get_db
from app.db.models.video_tasks import VideoTask
from app.utils.logger import get_logger

logger = get_logger(__name__)


def insert_video_task(video_id: str, platform: str, task_id: str) -> None:
    try:
        with db_session(commit=True, session_gen=get_db) as db:
            db.add(VideoTask(video_id=video_id, platform=platform, task_id=task_id))
        logger.info("Recorded video task: video_id=%s, platform=%s, task_id=%s", video_id, platform, task_id)
    except Exception as exc:
        logger.error("Failed to insert video task (%s/%s): %s", platform, video_id, exc)


def get_task_by_video(video_id: str, platform: str) -> str | None:
    try:
        with db_session(session_gen=get_db) as db:
            row = (
                db.query(VideoTask.task_id)
                .filter(VideoTask.video_id == video_id, VideoTask.platform == platform)
                .order_by(VideoTask.created_at.desc())
                .first()
            )
            return row[0] if row else None
    except Exception as exc:
        logger.error("Failed to query task by video (%s/%s): %s", platform, video_id, exc)
        return None


def delete_task_by_video(video_id: str, platform: str) -> None:
    try:
        with db_session(commit=True, session_gen=get_db) as db:
            deleted = (
                db.query(VideoTask)
                .filter(VideoTask.video_id == video_id, VideoTask.platform == platform)
                .delete(synchronize_session=False)
            )
        logger.info("Deleted %d task row(s) for %s/%s", deleted, platform, video_id)
    except Exception as exc:
        logger.error("Failed to delete task by video (%s/%s): %s", platform, video_id, exc)
