"""模型供应商表数据访问层与默认供应商初始化。"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import json
from pathlib import Path
import sys
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db.engine import Base, db_session, get_db, get_engine  # noqa: F401
from app.db.models.providers import Provider
from app.utils.logger import get_logger

logger = get_logger(__name__)

_FALLBACK_CLI_PROVIDERS: tuple[dict[str, Any], ...] = (
    {
        "id": "agy",
        "name": "Antigravity (AGY)",
        "type": "cli-agent",
        "logo": "Antigravity",
        "api_key": "",
        "base_url": "cli://agy",
        "enabled": 1,
    },
    {
        "id": "codex",
        "name": "Codex CLI",
        "type": "cli-agent",
        "logo": "Codex",
        "api_key": "",
        "base_url": "cli://codex",
        "enabled": 1,
    },
)


@contextmanager
def _provider_session(db: Session | None = None, *, commit: bool = False) -> Iterator[Session]:
    if db is not None:
        yield db
        return
    with db_session(commit=commit, session_gen=get_db) as session:
        yield session


def get_builtin_providers_path() -> str:
    base_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return str(base_dir / "builtin_providers.json")


def _load_builtin_providers() -> list[dict[str, Any]]:
    path = Path(get_builtin_providers_path())
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return [item for item in payload if isinstance(item, dict)] if isinstance(payload, list) else []
    except Exception as exc:
        logger.error("Failed to load builtin_providers.json (%s): %s", path, exc)
        return []


def _new_provider_row(entry: dict[str, Any]) -> Provider:
    return Provider(
        id=str(entry["id"]),
        name=str(entry["name"]),
        api_key=str(entry.get("api_key", "")),
        base_url=str(entry["base_url"]),
        logo=str(entry["logo"]),
        type=str(entry["type"]),
        enabled=int(entry.get("enabled", 1)),
    )


def ensure_cli_agent_providers(db: Session | None = None) -> None:
    """幂等补齐本地免 Key CLI Agent 供应商（`agy` / `codex`）及已安装二进制的初始模型。"""
    try:
        from app.db.models.models import Model
        from app.gpt.cli_agent_provider import (
            CLI_AGENT_PROVIDER_IDS,
            CLI_AGENT_PROVIDER_TYPE,
            get_starter_cli_models,
            resolve_cli_binary,
        )

        with _provider_session(db) as session:
            builtins = _load_builtin_providers()
            cli_entries = [
                entry
                for entry in builtins
                if entry.get("type") == CLI_AGENT_PROVIDER_TYPE or entry.get("id") in CLI_AGENT_PROVIDER_IDS
            ] or list(_FALLBACK_CLI_PROVIDERS)

            existing_ids = {
                pid
                for (pid,) in session.query(Provider.id)
                .filter(Provider.id.in_([str(item["id"]) for item in cli_entries]))
                .all()
            }

            added = False
            for entry in cli_entries:
                pid = str(entry["id"])
                if pid not in existing_ids:
                    session.add(_new_provider_row(entry))
                    added = True
                    logger.info("Ensured CLI agent provider: %s", pid)
            if added:
                session.commit()

            for entry in cli_entries:
                pid = str(entry["id"])
                try:
                    if not resolve_cli_binary(pid):
                        continue
                    has_models = (
                        session.query(func.count(Model.id))
                        .filter(Model.provider_id == pid)
                        .scalar()
                        or 0
                    )
                    if has_models > 0:
                        continue
                    starters = get_starter_cli_models(pid)
                    if starters:
                        session.add_all([Model(provider_id=pid, model_name=m) for m in starters])
                        session.commit()
                        logger.info("Auto-seeded %d starter models for CLI provider '%s'", len(starters), pid)
                except Exception as exc:
                    session.rollback()
                    logger.warning("Skipped starter model seed for CLI provider '%s': %s", pid, exc)
    except Exception as exc:
        logger.error("Failed to ensure CLI agent providers: %s", exc)


def seed_default_providers() -> None:
    """空库首次初始化全部内置供应商，并始终幂等补齐 CLI Agent 供应商。"""
    try:
        with _provider_session() as session:
            total = session.query(func.count(Provider.id)).scalar() or 0
            if total == 0:
                builtins = _load_builtin_providers()
                if builtins:
                    session.add_all([_new_provider_row(entry) for entry in builtins])
                    session.commit()
                    logger.info("Default providers seeded (%d entries).", len(builtins))
            ensure_cli_agent_providers(db=session)
    except Exception as exc:
        logger.error("Failed to seed default providers: %s", exc)


def insert_provider(
    id: str,
    name: str,
    api_key: str,
    base_url: str,
    logo: str,
    type_: str,
    enabled: int = 1,
) -> str | None:
    try:
        with _provider_session(commit=True) as session:
            session.add(
                Provider(
                    id=id,
                    name=name,
                    api_key=api_key,
                    base_url=base_url,
                    logo=logo,
                    type=type_,
                    enabled=enabled,
                )
            )
        logger.info("Inserted provider: id=%s, name=%s, type=%s", id, name, type_)
        return id
    except Exception as exc:
        logger.error("Failed to insert provider (%s): %s", id, exc)
        return None


def get_enabled_providers() -> list[Provider]:
    with _provider_session() as session:
        return session.query(Provider).filter(Provider.enabled == 1).all()


def get_provider_by_name(name: str) -> Provider | None:
    with _provider_session() as session:
        return session.query(Provider).filter(Provider.name == name).first()


def get_provider_by_id(id: str) -> Provider | None:
    with _provider_session() as session:
        return session.query(Provider).filter(Provider.id == id).first()


def get_all_providers() -> list[Provider]:
    with _provider_session() as session:
        return session.query(Provider).all()


def update_provider(id: str, **kwargs: Any) -> None:
    try:
        with _provider_session(commit=True) as session:
            provider = session.query(Provider).filter(Provider.id == id).first()
            if not provider:
                logger.warning("Provider '%s' not found for update.", id)
                return
            for field, value in kwargs.items():
                if hasattr(provider, field):
                    setattr(provider, field, value)
        logger.info("Updated provider '%s': fields=%s", id, list(kwargs))
    except Exception as exc:
        logger.error("Failed to update provider '%s': %s", id, exc)


def delete_provider(id: str) -> None:
    try:
        with _provider_session(commit=True) as session:
            deleted = session.query(Provider).filter(Provider.id == id).delete(synchronize_session=False)
        if deleted:
            logger.info("Deleted provider '%s'", id)
    except Exception as exc:
        logger.error("Failed to delete provider '%s': %s", id, exc)
