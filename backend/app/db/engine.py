"""SQLAlchemy 数据库引擎、SQLite 高并发 PRAGMA 与事务会话上下文。"""
from __future__ import annotations

from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
import os
from typing import Any
import weakref

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, declarative_base, sessionmaker

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///bili_note.db")
_IS_SQLITE = DATABASE_URL.startswith("sqlite")
_ECHO_SQL = os.getenv("SQLALCHEMY_ECHO", "false").lower() == "true"


def _build_engine_kwargs(url: str) -> dict[str, Any]:
    if url.startswith("sqlite"):
        return {"connect_args": {"check_same_thread": False}}
    return {
        "pool_size": int(os.getenv("DB_POOL_SIZE", "10")),
        "max_overflow": int(os.getenv("DB_MAX_OVERFLOW", "20")),
        "pool_pre_ping": True,
    }


engine: Engine = create_engine(DATABASE_URL, echo=_ECHO_SQL, **_build_engine_kwargs(DATABASE_URL))
_configured_sqlite_engines: weakref.WeakSet[Engine] = weakref.WeakSet()


def _is_memory_sqlite(target_engine: Engine) -> bool:
    db_target = (target_engine.url.database or "").strip()
    return not db_target or db_target == ":memory:" or "mode=memory" in str(target_engine.url)


def apply_sqlite_pragmas(target_engine: Engine) -> None:
    """为 SQLite 连接挂载 busy_timeout / synchronous / WAL，消除多线程并发锁冲突。"""
    if target_engine.dialect.name != "sqlite" or target_engine in _configured_sqlite_engines:
        return

    is_memory = _is_memory_sqlite(target_engine)

    @event.listens_for(target_engine, "connect")
    def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            if not is_memory:
                cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA busy_timeout=15000;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
        finally:
            cursor.close()

    _configured_sqlite_engines.add(target_engine)


apply_sqlite_pragmas(engine)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_engine() -> Engine:
    return engine


def get_db() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def db_session(
    commit: bool = False,
    *,
    session_factory: Callable[[], Session] | None = None,
    session_gen: Callable[[], Iterator[Session]] | None = None,
) -> Iterator[Session]:
    """统一管理 SQLAlchemy Session 生命周期与可选提交/回滚。"""
    if session_gen is not None and session_gen is not get_db:
        gen = session_gen()
        session = next(gen)
        try:
            yield session
            if commit:
                session.commit()
        except Exception:
            if commit:
                session.rollback()
            raise
        finally:
            close_gen = getattr(gen, "close", None)
            if callable(close_gen):
                close_gen()
            else:
                session.close()
        return

    factory = session_factory or SessionLocal
    session = factory()
    try:
        yield session
        if commit:
            session.commit()
    except Exception:
        if commit:
            session.rollback()
        raise
    finally:
        session.close()
