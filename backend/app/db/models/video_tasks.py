"""视频/媒体笔记任务表 ORM 定义。"""
from __future__ import annotations

from sqlalchemy import Column, DateTime, Index, Integer, String, func

from app.db.engine import Base


class VideoTask(Base):
    __tablename__ = "video_tasks"
    __table_args__ = (
        Index("ix_video_tasks_recent", "created_at", "id"),
        Index("ix_video_tasks_status_recent", "status", "created_at", "id"),
        Index("ix_video_tasks_group_recent", "group_id", "created_at", "id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    video_id = Column(String, nullable=False)
    platform = Column(String, nullable=False)
    task_id = Column(String, unique=True, nullable=False)
    group_id = Column(String, nullable=True, index=True)
    title = Column(String, nullable=True)
    duration = Column(Integer, default=0)
    cover_url = Column(String, nullable=True)
    status = Column(String, default="SUCCESS")
    version_count = Column(Integer, default=1)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
