"""SQLite 表结构初始化与幂等增量列/索引迁移。"""
from __future__ import annotations

from sqlalchemy import Engine

from app.db.engine import Base, apply_sqlite_pragmas, get_engine
from app.db.models.models import Model  # noqa: F401
from app.db.models.note_groups import NoteGroup  # noqa: F401
from app.db.models.providers import Provider  # noqa: F401
from app.db.models.video_tasks import VideoTask

_VIDEO_TASK_MIGRATION_COLUMNS: dict[str, str] = {
    "group_id": "VARCHAR",
    "title": "VARCHAR",
    "duration": "INTEGER DEFAULT 0",
    "cover_url": "VARCHAR",
    "status": "VARCHAR DEFAULT 'SUCCESS'",
    "version_count": "INTEGER DEFAULT 1",
    "updated_at": "DATETIME",
}


def _ensure_video_task_columns(target_engine: Engine) -> None:
    """为旧版 SQLite `video_tasks` 表幂等补齐扩展列与复合排序索引。"""
    if target_engine.dialect.name != "sqlite":
        return

    with target_engine.begin() as conn:
        existing_cols = {
            row[1]
            for row in conn.exec_driver_sql("PRAGMA table_info(video_tasks)").fetchall()
        }
        for col_name, col_ddl in _VIDEO_TASK_MIGRATION_COLUMNS.items():
            if col_name not in existing_cols:
                conn.exec_driver_sql(f"ALTER TABLE video_tasks ADD COLUMN {col_name} {col_ddl}")

        for index in VideoTask.__table__.indexes:
            index.create(bind=conn, checkfirst=True)


def init_db() -> None:
    """创建全部 ORM 表并执行轻量兼容迁移。"""
    target_engine = get_engine()
    apply_sqlite_pragmas(target_engine)
    Base.metadata.create_all(bind=target_engine)
    _ensure_video_task_columns(target_engine)
